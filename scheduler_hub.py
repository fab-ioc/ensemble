"""The hub's side of the scheduler helper (#499): starts and watches it, and
runs the job it names for the rooms it names (scheduler.py, docs/scheduler.md).

The helper asks over its own pipe, so nobody else can: the hub listens on
nothing for it. While it serves, the hub's own timed loops skip their turn
(``takes``); without it they run as they always did.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path

import app_version
import scheduler
import startup

RETRY_S = (2, 5, 15, 60, 300)       # after a death, then after each one that follows
STEADY_S = 600                      # alive this long: the next death is a first one
SILENT_S = 60                       # no beat for this long: ended and started again
BOOT_S = 180                        # the first beat may take this long (a slow disk)
GRACE_S = 60                        # gone for this long: the hub runs the jobs itself
END_S = 3
LOG_BYTES = 1 << 22
HUB = False                         # a hub's main sets it: a test's hub starts no helper by its settings

_d = None


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


# ---- The jobs, as the helper asks for them ------------------------------------------

def _live(ids, data) -> dict:
    """What a look needs and only this process's memory has (for #498: these
    are the reads a hub without that memory must get from somewhere else)."""
    rot, hooks = _d.rotation, _d.agent_hooks
    with hooks._LOCK:
        states = json.loads(json.dumps(hooks._STATES, default=str))
    keep = ("phase", "sessionId", "firstTokens", "lastAttempt", "askRoom", "askIdentity",
            "noHandoverNoticed", "archiveWarnedSession")

    def brief(states: dict) -> dict:
        return {key: {k: st[k] for k in keep if k in st} for key, st in list(states.items())}
    with rot.GATE:
        rotating = [list(k) for k in rot._ROTATING]
    with _d._RESUMES_LOCK:
        resuming = [rid for rid, r in _d._RESUMES.items() if r.state == "resuming"]
    return {"holding": _d.restart_drain.holding(), "hooks": states, "poRotation": brief(rot._STATE),
            "rotation": brief(rot._TASK_STATE), "rotating": rotating,
            "restoring": bool(_d._ROOMS_RESTORING), "resuming": resuming}


def _quick(ids, data) -> None:
    d = _d
    for what, step in (("digest", d.digest.note_next), ("pacing", d.pacing.maybe_tick),
                       ("due", d.digest.due.maybe_tick), ("issues", d.digest.issues.maybe_tick),
                       ("slack", d.slack_channel.maybe_tick), ("PO messages", d.digest.po_messages.maybe_tick),
                       ("quiet reports", d.digest.quiet_reports.maybe_tick), ("database", d.state_db.maybe_tick)):
        try:
            step()
        except Exception as e:      # noqa: BLE001 — one never stops the rest
            _log(f"{what} check error: {str(e)[:200]}")


def _sends(ids, data) -> None:
    _d.sends.redeliver_tick()


# job -> (its lane, what runs it, whether a draining restart holds it). A lane
# is one thread: its jobs run one after the other, and no job beside itself.
# "quick" types to POs as "digest" does: beside it, a digest would find the PO's
# line taken, and its changes would be noted as told without a wake.
JOBS = {
    "live": ("live", _live, False),
    "digest": ("main", lambda ids, data: _d.digest.run_due(ids[0], data.get("tasks")), True),
    "board": ("main", lambda ids, data: _d.board.settle(ids[0], data["was"], data.get("rec")), True),
    "stall": ("main", lambda ids, data: _d.stall.tick(only=set(ids)), True),
    "idle": ("main", lambda ids, data: _d.idle.tick(only=set(ids)), True),
    "points": ("main", lambda ids, data: _d.points.tick(only=set(ids)), True),
    "plan": ("main", lambda ids, data: _d.plan_picture.maybe_tick(only=set(ids)), True),
    "quick": ("main", _quick, True),
    "rotation": ("rotation", lambda ids, data: _d.rotation.tick_named(ids, data), True),
    "notify": ("notify", lambda ids, data: _d.notify.tick(), False),
    "services": ("services", lambda ids, data: _d.service_hub.tick(), False),
    "sends": ("sends", _sends, True),
    "checkpoints": ("checkpoints", lambda ids, data: _d.checkpoint_tick(), False),
}
# Lanes that read every chat and wait for the first task list of a start
# (startup.lists_first, a minute at most). Never "sends": messages go at once.
AFTER_LISTS = frozenset({"main", "notify"})
_LANES: dict[str, queue.Queue] = {}
_TURNS = {lane: threading.Lock() for lane, _fn, _held in JOBS.values()}
_LANES_LOCK = threading.Lock()
RAN: dict[str, dict] = {}           # job -> {n, at, ms, longest}: for /api/health


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] scheduler: {msg}", flush=True)


def begin(*lanes: str) -> bool:
    """Whether one of the hub's own loops may run its jobs now: not while the
    helper asks for them, nor beside one it asked for that is not over yet.
    True: ``done`` must follow."""
    if takes() or (AFTER_LISTS.intersection(lanes) and startup.lists_first()):
        return False
    got = [n for n in lanes if _TURNS[n].acquire(blocking=False)]
    if len(got) == len(lanes):
        return True
    done(*got)
    return False


def done(*lanes: str) -> None:
    for n in lanes:
        _TURNS[n].release()


def _lane(name: str) -> queue.Queue:
    """Lanes outlive a helper: a job begun for one that died is finished
    before the next one's is begun."""
    with _LANES_LOCK:
        q = _LANES.get(name)
        if q is None:
            q = _LANES[name] = queue.Queue()
            threading.Thread(target=_work, args=(q, _TURNS[name]), name=f"scheduler-{name}", daemon=True).start()
        return q


def _work(q: queue.Queue, turn) -> None:
    while True:
        asked = q.get()
        with turn:                  # the hub's own loop may be at these jobs still
            _run(*asked)


def _run(helper: "_Helper", proc, msg: dict) -> None:
    job = msg.get("job")
    if helper.proc is not proc or helper.stop.is_set():
        return                  # that helper is gone: the next one looks again
    if helper.failing and job != "live":        # the hub's own loops have the jobs
        helper.answer(proc, {"id": msg.get("id"), "ok": False, "held": True})
        return
    lane, fn, held = JOBS[job]
    out = {"id": msg.get("id"), "ok": True}
    began = time.monotonic()
    try:
        if held and _d.restart_drain.holding() or lane in AFTER_LISTS and startup.lists_first():
            out.update(ok=False, held=True)
        else:
            got = fn(msg.get("ids") or [], msg.get("data") or {})
            if job == "live":
                out["data"] = got
    except Exception as e:      # noqa: BLE001 — the lane goes on
        out.update(ok=False, error=repr(e)[:200])
        _log(f"{job} failed: {e!r}"[:300])
    ms = round((time.monotonic() - began) * 1000, 1)
    rec = RAN.setdefault(job, {"n": 0, "at": 0, "ms": 0, "longest": 0})
    rec.update(n=rec["n"] + 1, at=time.time(), ms=ms, longest=max(ms, rec["longest"]))
    helper.answer(proc, out)


# ---- The process ----------------------------------------------------------------------

class _Helper:
    """The one helper of this hub, from switched on to switched off."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.stop = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.serving = False
        self.served_at = 0.0        # when it last served, on the monotonic clock
        self.starts = 0
        self.last_error = ""
        self.failing = ""           # its looks fail: which and why, by its own beat
        self.heard = 0.0
        self.write_lock = threading.Lock()
        self.thread = threading.Thread(target=self.watch, name="scheduler-helper", daemon=True)

    def watch(self) -> None:
        falls = 0
        while not self.stop.is_set():
            began = time.monotonic()
            try:
                code = self.run()
            except Exception as e:      # noqa: BLE001 — the hub does without
                code, self.last_error = None, repr(e)
            if self.stop.is_set():
                break
            if time.monotonic() - began > STEADY_S:
                falls = 0
            wait = RETRY_S[min(falls, len(RETRY_S) - 1)]
            falls += 1
            why = {scheduler.LOCKED: "another hub's scheduler has this state folder",
                   scheduler.NO_TERMINALS: "there is no terminal host for it to look at",
                   scheduler.OTHER_STATE: "it would read another state folder"}.get(code)
            if why:
                self.last_error = why
            _log(f"{why or f'the helper ended ({code})'}; again in {wait} s")
            self.stop.wait(wait)

    def run(self) -> int | None:
        argv = app_version.script_argv("scheduler", Path(scheduler.__file__).resolve())
        if not app_version.packaged():
            argv = [argv[0], "-X", "utf8", *argv[1:]]
        logs = Path(self.cfg["state"]) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        # A new hub has no chats folder: reading them makes it, which the helper may not.
        (Path(self.cfg["state"]) / "rooms").mkdir(parents=True, exist_ok=True)
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=flags)
        self.proc, self.heard = proc, time.monotonic()
        self.starts += 1
        threading.Thread(target=self.guard, args=(proc,), name="scheduler-guard", daemon=True).start()
        logger = threading.Thread(target=keep_log, args=(proc.stderr, logs / "scheduler.log"),
                                  name="scheduler-log", daemon=True)
        logger.start()
        try:
            proc.stdin.write(json.dumps(self.cfg).encode("utf-8") + b"\n")
            proc.stdin.flush()
            for raw in proc.stdout:
                try:
                    msg = json.loads(raw)
                    beat, job, failing = bool(msg.get("beat")), msg.get("job"), str(msg.get("failing") or "")
                except (ValueError, AttributeError):
                    continue
                if beat:
                    self.heard = self.served_at = time.monotonic()
                    if bool(failing) != bool(self.failing):
                        _log(f"its looks fail, the hub runs the jobs itself: {failing}" if failing
                             else "its looks work again, it has the jobs")
                    self.failing = failing
                    if not self.serving:
                        self.serving, self.last_error = True, ""
                elif job in JOBS:
                    _lane(JOBS[job][0]).put((self, proc, msg))
        except OSError as e:            # it ended before it read its settings
            self.last_error = repr(e)
        finally:
            self.serving = False
            with contextlib.suppress(OSError), self.write_lock:
                proc.stdin.close()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(5)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            logger.join(2)
        if proc.returncode:
            self.last_error = f"exit code {proc.returncode}"
        return proc.returncode

    def answer(self, proc, out: dict) -> None:
        with contextlib.suppress(OSError, ValueError), self.write_lock:     # it ended meanwhile
            proc.stdin.write(json.dumps(out, default=str).encode("utf-8") + b"\n")
            proc.stdin.flush()

    def guard(self, proc) -> None:
        """Ends a helper that is asked to end, or hangs; ``run`` sees it end."""
        while proc.poll() is None:
            patience = SILENT_S if self.serving else BOOT_S
            if self.stop.wait(2) or time.monotonic() - self.heard > patience:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    proc.wait(END_S)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError):
                        proc.kill()
                return


def keep_log(stream, path: Path) -> None:
    """What the helper prints, to its log: 4 MB and one older file, also
    while it runs. A log that cannot be written never stops the helper."""
    out = None
    with stream:
        for raw in stream:
            with contextlib.suppress(OSError):
                out = out or _d.RotatingLog(path, max_bytes=LOG_BYTES, backups=1)
                out.write(raw.decode("utf-8", errors="replace"))
    if out is not None and out._stream is not None:
        out._stream.close()


_LOCK = threading.Lock()
_HELPER: _Helper | None = None


def switch(on: bool, cfg: dict) -> None:
    """The helper follows its setting, at once."""
    global _HELPER
    if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        return
    with _LOCK:
        if on and _HELPER is None:
            _HELPER = _Helper(cfg)
            _HELPER.thread.start()
        elif not on and _HELPER is not None:
            h, _HELPER = _HELPER, None
            h.stop.set()
            h.thread.join(10)


def end() -> None:
    switch(False, {})


def takes() -> bool:
    """Whether the hub's own timed loops leave their turn to the helper: while
    it serves, and shortly after it died, for it is back within seconds and
    catches up. Gone for longer, or alive with looks that keep failing, the
    hub runs the jobs itself."""
    h = _HELPER
    return h is not None and not h.failing and (h.serving or (h.served_at > 0 and time.monotonic() - h.served_at < GRACE_S))


def health() -> dict:
    h = _HELPER
    if h is None:
        return {"state": "off"}
    out = {"state": "down" if not h.serving else "failing" if h.failing else "on", "starts": h.starts,
           "jobs": {k: dict(v) for k, v in list(RAN.items())}}
    if h.serving and h.proc is not None:
        out["pid"] = h.proc.pid
    if h.failing or h.last_error:
        out["lastError"] = h.failing or h.last_error
    return out

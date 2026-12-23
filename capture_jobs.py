"""The hub's side of reading video captures (#511, experimental): starts and
watches ``capture_worker.py``, which makes a capture's transcript and pictures,
and ``capture_tools.py``, which makes the environment it needs.

One of them at a time, one capture at a time, oldest first; never inside the hub.
There is no queue to lose: a finished capture that has a video, no transcript and
no failure is waiting, so a hub that restarts goes on by itself. What a capture's
reading is at stands in the capture (``captures.reading``), and nothing is kept
in memory here but the program that runs. docs/captures.md
"""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import app_version
import capture_tools
import captures
import copies
import state_db

HERE = Path(__file__).resolve().parent
WORKER = HERE / "capture_worker.py"
HUB = False                 # a hub's main sets it: a test's hub starts nothing
LOOK_S = 60.0               # nobody woke it: looked at again after this
NOTE_S = 5.0                # how often what a program says is written down
# Shared between copies of the hub: one of them reads, any may be asked to delete.
_WORK = copies.Lock("capture_jobs")
_AWAY: set[str] = set()     # captures being deleted just now
_READING: dict[str, str] = {}   # the copy that reads (copies.me) -> the capture
copies.share("capture_jobs.away", _WORK, _AWAY, own=True)
copies.share("capture_jobs.reading", _WORK, _READING, own=True)
SILENT_S = 1800.0           # a program that says nothing for this long hangs
END_S = 3.0
STARTS_MAX = 6              # so many starts without getting anywhere: it stops trying


def threads() -> int:
    """Half the machine, at most 16: that took half the time of 8, for less work in all."""
    return max(1, min(16, (os.cpu_count() or 2) // 2))


class _Jobs:
    def __init__(self, state_dir):
        self.dir = Path(state_dir)
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.cid = ""                           # the capture being read
        self.thread = threading.Thread(target=self.watch, name="capture-jobs", daemon=True)

    def watch(self) -> None:
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if self.one():
                    continue
            except Exception as e:      # noqa: BLE001 — the hub does without
                print(f"[captures] {e!r}", flush=True)
            self.wake.wait(LOOK_S)

    def one(self) -> bool:
        """Do the next thing there is to do; False when there is nothing."""
        if capture_tools.asked(self.dir):
            work = self.set_up
        elif capture_tools.ready(self.dir):
            cid = next((c for c in captures.unread(self.dir) if c not in _AWAY), "")
            if not cid:
                return False
            work = lambda: self.read(cid)       # noqa: E731
        else:
            return False
        with self.alone() as mine:              # another process of this hub is at it
            # A reading that could not start is looked at again later, not at once.
            return mine and work() is not False

    @contextlib.contextmanager
    def alone(self):
        path = self.dir / "cache" / "capture-jobs.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab+", buffering=0) as f:
            yield state_db._try_lock(f, shared=False)

    # -- the two programs

    def set_up(self) -> None:
        argv = app_version.script_argv("capture_tools", HERE / "capture_tools.py")
        last: dict = {}

        def note(said: dict) -> bool:
            return capture_tools.note_asked(self.dir, state="asked", step=said.get("step"), at=said.get("at"))
        code = self.run([*argv, str(self.dir)], note, last)
        if self.stop.is_set():
            return
        if code == 0 and capture_tools.ready(self.dir):
            capture_tools.forget(self.dir)
        else:
            capture_tools.note_asked(self.dir, state="failed", code=last.get("failed") or "ended",
                                     reason=last.get("reason") or "The setup ended unexpectedly. Details are in "
                                                                  "logs/captures.log.")

    def read(self, cid: str) -> bool:
        """False: it could not start now."""
        try:
            video = captures.video(self.dir, cid)[0].name
            starts = captures.reading_starts(self.dir, cid) + 1
            if starts > STARTS_MAX:
                captures.note_reading(self.dir, cid, state="failed", code="gave_up", reason=(
                    f"It was started {STARTS_MAX} times and never got anywhere, so it is not tried again by itself."))
                return True
            captures.note_reading(self.dir, cid, state="working", step="pictures", at=0, starts=starts)
        except captures.Refused:                # deleted, or being changed: looked at again
            return False
        last: dict = {}

        def note(said: dict) -> bool:
            if cid in _AWAY:
                return False
            try:
                captures.note_reading(self.dir, cid, state="working", step=said.get("step") or "pictures",
                                      at=said.get("at") or 0, starts=0 if said.get("saved") else starts)
            except captures.Refused as e:
                return e.status != 404          # deleted: ended
            return True
        n = threads()
        env = capture_tools.outside_env("PYTHON", "HF_", "CT2_")
        env.update(OMP_NUM_THREADS=str(n), HF_HUB_OFFLINE="1", OMP_WAIT_POLICY="PASSIVE", KMP_BLOCKTIME="0")
        with _WORK:
            if cid in _AWAY:
                return True
            self.cid = _READING[copies.me()] = cid
        try:
            code = self.run([str(capture_tools.python(self.dir)), "-I", "-X", "utf8", str(WORKER),
                             str(self.dir / captures.FOLDER / cid), video, str(capture_tools.model(self.dir)), str(n)],
                            note, last, env)
        finally:
            with _WORK:
                self.cid = ""
                _READING.pop(copies.me(), None)
        if self.stop.is_set() or cid in _AWAY:
            return True
        with contextlib.suppress(captures.Refused):
            # Broken tools are not the recording's failure: it waits for them.
            if captures.has_transcript(self.dir, cid) or (
                    last.get("failed") in (None, "not_started") and capture_tools.broken(self.dir)):
                captures.note_reading(self.dir, cid)
            else:
                captures.note_reading(self.dir, cid, state="failed", code=last.get("failed") or "ended",
                                      reason=last.get("reason") or _ended(code))
        return True

    def run(self, argv: list[str], note, last: dict, env: dict | None = None) -> int | None:
        """One program from start to end. What it says goes to ``note`` every
        few seconds, which answers False to end it; its last words to ``last``."""
        logs = self.dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log = logs / "captures.log"
        with contextlib.suppress(OSError):
            if log.stat().st_size > 1 << 20:
                log.unlink()
        if os.name == "nt":
            apart = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS}
        else:                           # Ctrl+C in the hub's terminal is for the hub, which then ends this one
            apart = {"process_group": 0} if sys.version_info >= (3, 11) else {}     # else they do it themselves
        try:
            with open(log, "ab") as err:
                proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=env,
                                        **apart)
        except OSError as e:
            last.update(failed="not_started", reason=f"The program could not be started ({e.strerror or e}).")
            return None
        self.proc = proc
        heard = [time.monotonic()]
        said: dict = {}
        saved = [False]

        def listen() -> None:
            for line in proc.stdout:
                heard[0] = time.monotonic()
                with contextlib.suppress(ValueError):
                    v = json.loads(line)
                    if isinstance(v, dict):
                        said.update(v)
                        saved[0] = saved[0] or v.get("saved") is True
        ear = threading.Thread(target=listen, name="capture-jobs-ear", daemon=True)
        ear.start()
        noted = 0.0
        try:
            while proc.poll() is None:
                if time.monotonic() - heard[0] > SILENT_S:
                    last.update(failed="hangs", reason="It stopped answering, so it was ended.")
                    break
                if time.monotonic() - noted > NOTE_S:
                    noted = time.monotonic()
                    if not note({**said, "saved": saved[0]}):
                        break
                if self.stop.wait(.25) or self.cid and self.cid in _AWAY:
                    break
        finally:
            _end(proc)
            ear.join(5)
            proc.stdout.close()
            self.proc = None
        for k in ("failed", "reason"):
            if isinstance(said.get(k), str):
                last.setdefault(k, said[k])
        return proc.returncode


def _ended(code: int | None) -> str:
    if code == -9:
        return "The program was ended from outside, most likely because the machine ran out of memory."
    return "The program ended unexpectedly. Details are in logs/captures.log."


def _end(proc: subprocess.Popen) -> None:
    """Its stdin closed it ends by itself; else it is ended, with what it started."""
    with contextlib.suppress(OSError):
        proc.stdin.close()
    for last in (False, True):
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(END_S)
        if proc.poll() is not None:
            return
        with contextlib.suppress(OSError):
            if os.name != "nt":         # each leads a group; the setup's has the installer in it
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL if last else signal.SIGTERM)
                    continue
            proc.kill() if last else proc.terminate()
    proc.wait()


# ---------------------------------------------------------------------------
# For the hub
# ---------------------------------------------------------------------------

_LOCK = threading.Lock()
_JOBS: _Jobs | None = None


def switch(on: bool, state_dir) -> None:
    """Runs while Experimental is on. Off ends what runs; it goes on when on again."""
    global _JOBS
    if on and (not HUB or os.environ.get("ENSEMBLE_PTY_PREFLIGHT")):
        return
    with _LOCK:
        j = _JOBS
        if on and j is None:
            _JOBS = _Jobs(state_dir)
            _JOBS.thread.start()
        elif not on and j is not None:
            _JOBS = None
    if not on and j is not None:
        j.stop.set()
        j.wake.set()
        j.thread.join(10)


def look() -> None:
    """There may be something to do: a capture is finished, or a person asked."""
    j = _JOBS
    if j is not None:
        j.wake.set()


@contextlib.contextmanager
def let_go(cid):
    """Hold the program off one capture while it is deleted: ended first, so no
    file of it is open (Windows would refuse)."""
    j = _JOBS
    if j is None and not copies.on() or not isinstance(cid, str):
        yield
        return
    with _WORK:
        _AWAY.add(cid)
        read = cid in _READING.values()
    try:
        end = time.monotonic() + 2 * NOTE_S + 3 * END_S
        proc = j.proc if j is not None and j.cid == cid else None
        if proc is not None:
            _end(proc)
        while read and time.monotonic() < end:
            with _WORK:
                read = cid in _READING.values()
            if read:
                time.sleep(.05)
        yield
    finally:
        with _WORK:
            _AWAY.discard(cid)
        look()


def shown(state_dir, res, tools: dict | None = None):
    """A capture's row, or rows, with what the tools change about them: without
    them a waiting capture waits for a person."""
    tools = capture_tools.state(state_dir) if tools is None else tools
    if isinstance(res, list):
        return [shown(state_dir, r, tools) for r in res]
    if res["reading"]["state"] == "waiting" and tools["state"] != "ready":
        return {**res, "reading": {"state": "needs_tools", "tools": tools["state"]}}
    return res


def retry(state_dir, cid) -> None:
    """A person asks for a capture's transcript again after a failure."""
    captures.read_again(state_dir, cid)
    look()


def tools_do(state_dir, what) -> dict:
    try:
        return _tools_do(state_dir, what)
    except OSError as e:
        raise captures.Refused(503, "not_saved", f"That could not be saved ({e.strerror or e}). Try again.")


def _tools_do(state_dir, what) -> dict:
    if what == "setup":
        why = capture_tools.unsupported()
        if why:
            raise captures.Refused(409, "unsupported", why)
        if not capture_tools.ready(state_dir) and not capture_tools.asked(state_dir):
            capture_tools.ask(state_dir)
        look()
    elif what == "cancel":
        capture_tools.forget(state_dir)
    else:
        raise captures.Refused(400, "bad_what", "do: setup or cancel")
    return capture_tools.state(state_dir)

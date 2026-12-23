"""The scheduler helper (#499, docs/scheduler.md): a program of its own that
keeps the clock of the hub's timed jobs and does their looking over every chat.

It looks, the hub acts. Each job's own code runs here with every effect
blocked (``rehearse``): where it would type, write or post, the room is named
to the hub, which runs the same code for that room alone. So one process
writes the state files and types into terminals, and this one never does.

It talks to the hub over its own stdin and stdout, a JSON object a line, and
listens on nothing. The hub's side is scheduler_hub.py.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import sqlite3
import sys
import threading
import time
import zlib
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

LOCK_NAME = "scheduler.lock"
LOCKED = 3                  # another hub's helper has this state folder
NO_TERMINALS = 4            # no terminal host to look at: the hub runs its jobs itself
OTHER_STATE = 5             # this program would read another state folder than the hub's
BEAT_S = 5
HUNG_S = 300                # one look this long: no more beats, so the hub ends this process
LIVE_S = 5                  # what only the hub's memory has is asked again after this
FAILS = 3                   # looks failed in a row: the hub is told, and runs the jobs itself
NET = 30                    # every live room is named once in this many minutes, whatever the look says


class Act(BaseException):
    """A rehearsed job came to something only the hub may do. Not an
    Exception: the jobs' own ``except Exception`` must not take it."""


_TL = threading.local()


def _act(what: str):
    if not getattr(_TL, "why", ""):
        _TL.why = what
    raise Act(what)


def rehearse(fn, *args, **kwargs):
    """``(result, why)``: ``why`` says what the job would have done, "" when
    it had nothing to do. The flag counts even where the Act was swallowed."""
    _TL.on, _TL.why = True, ""
    try:
        out = fn(*args, **kwargs)
    except Act:
        out = None
    finally:
        _TL.on = False
    return out, _TL.why


# ---- Every effect, blocked ------------------------------------------------------------

_ROOM_WRITERS = ("_write", "_write_messages", "create_room", "set_agents", "update_room", "set_task_number",
                 "mark_conversation_gone", "change_room", "patch_room", "delete_room", "patch_participant",
                 "record_exit", "post_message", "post_report", "post_po_message", "post_notice", "post_hub_card",
                 "set_status")
_READERS = ("git", "git.exe", "ps", "tasklist", "tasklist.exe")     # programs a look may run


def block(d) -> None:
    """Take from this process everything that changes something outside it.
    By name where a job would first change its own memory; the audit hook
    below stops the rest at the file, the program or the network."""
    import chat_store

    def refuse(owner, name):
        if hasattr(owner, name):
            setattr(owner, name, lambda *a, **k: _act(name))
    for name in _ROOM_WRITERS:
        refuse(d.chatroom, name)

    def patch_room_if(room_id, test, **_fields):
        room = d.chatroom.get_room(room_id, public=False)
        return _act("patch_room_if") if room and test(room) else None
    d.chatroom.patch_room_if = patch_room_if
    for name in ("_type_input", "_patch_task_json", "hub_launcher"):
        refuse(d, name)
    for name in ("save", "set_aside"):
        refuse(chat_store, name)
    for name in ("write_tmp", "write_text"):
        refuse(d.durable, name)
    for name in ("create", "kill", "reap", "forget_death"):
        refuse(d.ptyrun, name)
    for name in ("write", "send_line", "resize"):
        refuse(d.ptyhost.Proxy, name)
    prox = d.ptyhost.Proxy
    prox.last_input = property(prox.last_input.fget, lambda self, value: _act("last_input"))
    d.rotation._log = lambda *a: None               # a line a minute for every PO, of no use twice
    d.turnstore.put = lambda *a, **k: None          # only a cache: the hub fills it
    d.turnstore._open = lambda db: sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True,
                                                   timeout=2, check_same_thread=False)
    # A key that was not sent is not one that was tried: the next look asks again.
    d.first_run._ANSWERED, d.first_run._TRIED = _Forgets(), _Forgets()


class _Forgets(dict):
    def __setitem__(self, key, value) -> None:
        pass


def guard(d, state: Path) -> None:
    sys.addaudithook(watcher(d, state))


def watcher(d, state: Path):
    """What the audit hook of :func:`guard` does with each event."""
    roots = [os.path.realpath(state) + os.sep, os.path.realpath(d.PROJECTS_ROOT) + os.sep]
    cache = os.path.realpath(state / "cache") + os.sep
    writing = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def check(path, what: str) -> None:
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        elif not isinstance(path, (str, os.PathLike)):
            return                                  # an open file's number
        real = os.path.join(os.path.realpath(os.path.dirname(os.path.abspath(path))), os.path.basename(path))
        if real.startswith(cache):
            raise PermissionError(f"the scheduler helper writes no cache: {real}")
        if any(real.startswith(r) for r in roots):
            if getattr(_TL, "on", False):
                _act(f"{what} {os.path.basename(real)}")
            raise PermissionError(f"the scheduler helper writes nothing: {real}")

    def hook(event: str, args) -> None:
        if event == "open":
            path, mode, flags = args
            if (isinstance(mode, str) and set(mode) & set("wax+")) or (flags or 0) & writing:
                check(path, "write")
        elif event in ("os.rename", "os.link", "os.symlink"):
            check(args[1], "write")
        elif event in ("os.remove", "os.rmdir", "os.truncate", "shutil.rmtree"):
            check(args[0], "remove")
        elif event == "os.mkdir":
            if not os.path.isdir(args[0]):          # "make it if it is missing" on one that is there
                check(args[0], "mkdir")
        elif event == "sqlite3.connect":            # its files are opened below what "open" reports
            name = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else ""
            if name in ("", ":memory:") or name.startswith("file:") and "mode=ro" in name.partition("?")[2]:
                return
            if name.startswith("file:"):
                name = url2pathname(urlsplit(name).path)
            check(name, "database")
        elif event == "subprocess.Popen" and getattr(_TL, "on", False):
            argv = args[1]
            exe = argv if isinstance(argv, str) else (argv[0] if argv else args[0])
            if os.path.basename(os.fsdecode(exe)).lower() not in _READERS:
                _act(f"run {os.path.basename(os.fsdecode(exe))}")
        elif event == "socket.connect" and getattr(_TL, "on", False):
            host = args[1][0] if isinstance(args[1], tuple) and args[1] else ""
            if host not in ("127.0.0.1", "::1", "localhost", ""):
                _act("network")
    return hook


# ---- The line to the hub --------------------------------------------------------------

class Line:
    """Requests out on what was stdout, answers in on stdin."""

    def __init__(self, out):
        self.out = out
        self.lock = threading.Lock()
        self.next = 0
        self.waiting: dict[int, dict] = {}      # id -> {job, event, answer}

    def say(self, obj: dict) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"
        with self.lock:
            self.out.write(data)
            self.out.flush()

    def send(self, job: str, ids=None, data=None) -> dict:
        with self.lock:
            self.next += 1
            n = self.next
            slot = self.waiting[n] = {"job": job, "event": threading.Event(), "answer": None}
        try:
            self.say({"id": n, "job": job, "ids": ids, "data": data})
        except BaseException:
            with self.lock:                 # never asked: the job is not busy with it
                self.waiting.pop(n, None)
            raise
        return slot

    def busy(self, job: str) -> bool:
        """Whether the hub is still at something asked of it for ``job``."""
        with self.lock:
            return any(slot["job"] == job for slot in self.waiting.values())

    def ask(self, job: str, timeout: float = 30):
        slot = self.send(job)
        slot["event"].wait(timeout)
        return slot["answer"]

    def heard(self, msg: dict) -> None:
        with self.lock:
            slot = self.waiting.pop(msg.get("id"), None)
        if slot:
            slot["answer"] = msg
            slot["event"].set()


# ---- The jobs --------------------------------------------------------------------------

def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


class Scheduler:
    def __init__(self, d, line: Line, started: float):
        self.d, self.line, self.started = d, line, started
        self.live: dict = {}
        self.live_at = 0.0
        self.looking: dict[str, float] = {}     # thread -> since when it is in one look
        self.digest_sent: dict[str, tuple] = {}     # project -> (when, the hub's answer to come)
        self.sig = None
        self.changed_at = self.notified_at = 0.0
        self.notify_sent: dict | None = None    # the hub's answer to come
        self.late_look = False
        self.said: dict[str, tuple] = {}        # what -> (the line, when)
        self.named_at: dict[tuple, float] = {}  # (job, what) -> when it was last named
        self.fails: dict[str, tuple] = {}       # job -> (how often in a row it failed, the last why)

    def note(self, what: str, line: str) -> None:
        """To the log, the same about the same thing once an hour."""
        old, at = self.said.get(what, ("", 0.0))
        now = time.monotonic()
        if line != old or now - at > 3600:
            self.said[what] = (line, now)
            log(f"{what}: {line}")

    def fared(self, job: str, why: str = "") -> None:
        """``job`` did its look ("") or failed at it."""
        if why:
            self.fails[job] = (self.fails.get(job, (0, ""))[0] + 1, why)
            self.note(job, f"look failed: {why}")
        else:
            self.fails.pop(job, None)

    def failing(self) -> str:
        """The jobs whose looks keep failing. They are still tried: one that
        works again is out of here, and with the last the hub gives its jobs back."""
        return "; ".join(f"{job}: {why}" for job, (n, why) in sorted(self.fails.copy().items()) if n >= FAILS)[:300]

    # -- what only the hub's memory has

    def refresh(self) -> bool:
        """The hub's memory as of now, put where the jobs' code reads it.
        False: the hub holds everything (a restart drains) or did not say."""
        d, now = self.d, time.monotonic()
        if not self.live or now - self.live_at >= LIVE_S:
            ans = self.line.ask("live")
            if not ans or not ans.get("ok"):
                self.fared("live", str((ans or {}).get("error") or "the hub did not answer"))
                return False
            self.fared("live")
            self.live, self.live_at = ans["data"], now
        live = self.live
        if live["holding"]:
            return False
        with d.agent_hooks._LOCK:
            d.agent_hooks._STATES.clear()
            d.agent_hooks._STATES.update(copy.deepcopy(live["hooks"]))
        rot = d.rotation
        with rot.GATE:
            for mine, theirs in ((rot._STATE, live["poRotation"]), (rot._TASK_STATE, live["rotation"])):
                mine.clear()
                mine.update(copy.deepcopy(theirs))
            rot._ROTATING.clear()
            rot._ROTATING.update({tuple(k): {"stopped": False} for k in live["rotating"]})
        d._ROOMS_RESTORING = live["restoring"]
        resuming = set(live["resuming"])
        d.restart_drain._resuming = lambda rid: rid in resuming
        return True

    def rooms(self) -> list[str]:
        return [p.stem for p in self.d.chatroom.ROOMS_DIR.glob("room-*.json")]

    def netted(self, job: str, rid: str, now: float) -> bool:
        """Not named for ``NET`` minutes: named now without a reason, for what
        a look from outside the hub cannot see. The first round is spread."""
        first = now - zlib.crc32(rid.encode()) % NET * 60
        return now - self.named_at.setdefault((job, rid), first) >= NET * 60 - 1

    def name(self, job: str, named: dict[str, str], now: float, data=None) -> None:
        for rid, why in named.items():
            self.named_at[job, rid] = now
            if why != "net":
                self.note(f"{job}: {rid}", why)
        self.line.send(job, sorted(named), data)

    # -- one look each

    def idle(self, now: float) -> None:
        idle = self.d.idle
        state = idle._load()
        board = idle.board_now() if state is not None else None
        if board is None:
            return
        named, rooms = {}, {}
        limit = idle.threshold_s()
        ids = self.rooms()
        for key in ("tasks", "resolved", "stopped"):
            for rid in state[key]:
                if rid not in ids:
                    named[rid] = "gone"
        for rid in ids:
            before = [copy.deepcopy(state[k].get(rid)) for k in ("tasks", "resolved", "stopped")]
            try:
                did, why = rehearse(idle.look_at, rid, state, now, limit, board, rooms)
            except Exception as e:          # noqa: BLE001 — the hub's own look says what is wrong
                did, why = "", f"look failed: {e!r}"[:200]
            if not why and did:
                why = did
            if not why and [state[k].get(rid) for k in ("tasks", "resolved", "stopped")] != before:
                why = "state"
            if not why and (rid in state["resolved"] or idle._due(state["tasks"].get(rid) or {}, now)):
                why = "due"
            if not why and rid in rooms and self.netted("idle", rid, now):
                if self.d._room_is_live(rooms[rid]):
                    why = "net"
                else:
                    self.named_at["idle", rid] = now
            if why:
                named[rid] = why
        self.name("idle", named, now)

    def stall(self, now: float) -> None:
        stall, d = self.d.stall, self.d
        state = stall._load()
        named = {}
        ids = self.rooms()
        for rid in state:
            if rid not in ids:
                named[rid] = "gone"
        try:
            statuses = d.attention._claude_status_by_session()
        except Exception:       # noqa: BLE001
            statuses = {}
        for rid in ids:
            before = copy.deepcopy(state.get(rid))
            try:
                dids, why = rehearse(stall.look_at, rid, state, now, statuses)
            except Exception as e:      # noqa: BLE001
                dids, why = None, f"look failed: {e!r}"[:200]
            if not why and dids:
                why = "; ".join(dids)
            if not why and state.get(rid) != before:
                why = "state"
            if not why and dids is not None and self.netted("stall", rid, now):
                why = "net"             # None: not running
            if why:
                named[rid] = why
        self.name("stall", named, now)

    def points(self, now: float) -> None:
        points = self.d.points
        after, done_after = points.remind_after_s(), points.deliver_after_s()
        if after <= 0 and done_after <= 0:
            return
        named = {}
        for f in points._dir().glob("room-*.json"):
            rid = f.stem
            if rid in points._GONE:
                continue
            try:
                out, why = rehearse(points._tick_room, rid, now, after, done_after)
            except Exception as e:      # noqa: BLE001
                out, why = None, f"look failed: {e!r}"[:200]
            if why or out:
                named[rid] = why or "reminded"
            elif self.netted("points", rid, now):
                named[rid] = "net"
        self.name("points", named, now)

    def board(self, now: float) -> None:
        board, d = self.d.board, self.d
        state = board._load()
        for project in d.load_projects():
            pid = project["id"]
            was = state.get(pid, {}).get("lastCheck", 0)
            if now - was < board.interval_s(project):
                continue
            kept: list[dict] = []
            board._save = lambda st, kept=kept: kept.append(st)     # looked at, not written
            try:
                _, why = rehearse(board.check, project, now)
            except Exception as e:      # noqa: BLE001
                why = f"look failed: {e!r}"[:200]
            # Nothing done: what it would have noted, for the hub to write if
            # its note is still the one this look began from.
            rec = kept[-1].get(pid) if kept and not why else None
            log(f"board: {pid}: {why or 'nothing to do'}")
            self.line.send("board", [pid], {"was": was, "rec": rec})

    def digest(self, now: float) -> None:
        digest = self.d.digest
        base = digest._load_baselines()
        for p in self.d.load_projects():
            pid, mins = p["id"], digest.interval_min(p)
            if not (p.get("poRoomId") or "").strip() or mins <= 0:
                continue
            # Named already and its baseline not moved (no PO to send to): not
            # again before its interval, unless the hub could not take it.
            at, slot = self.digest_sent.get(pid) or (0, None)
            if slot and slot["answer"] and not slot["answer"].get("ok"):
                at = 0
            last = max((base.get(pid) or {}).get("lastCheck") or 0, at)
            if now < max(self.started + 60, last + mins * 60):
                continue
            tasks, why = rehearse(digest.gather, p)
            if why:                     # the look itself is the hub's: it gathers
                tasks = None
            log(f"digest: {pid}: due" + (f" ({why})" if why else ""))
            self.digest_sent[pid] = (now, self.line.send("digest", [pid], {"tasks": tasks}))

    def rotation(self, now: float) -> None:
        rot, d = self.d.rotation, self.d
        try:
            blocked, why = rehearse(rot.usage_blocked)
        except Exception as e:          # noqa: BLE001 — never the end of this look
            blocked, why = None, repr(e)[:200]
        if why:
            self.note("rotation: limits", f"left to the hub: {why}")
            blocked = None
        # Who is at a limit is all that names a PO while PO rotation is off, and
        # this look may miss one: the hub reads it too, every NET minutes.
        limits = blocked is None or self.netted("rotation", "limits", now)
        named, readings, owners = {}, {}, []

        def check(key: str, states: dict, sid_key: str, subject) -> None:
            if (states.get(sid_key) or {}).get("phase", "watching") != "watching":
                return                  # under way: the hub looks at it by itself
            try:
                _, why = rehearse(lambda: rot._check(subject(), False, False))
            except Exception as e:      # noqa: BLE001
                why = f"look failed: {e!r}"[:200]
            if why:
                named[key] = why
                return
            st = states.get(sid_key) or {}
            if self.netted("rotation", key, now):
                named[key] = "net"
            readings[key] = {k: st[k] for k in ("tokens", "firstTokens", "sessionId", "lastResult") if k in st}
        for p in d.load_projects():
            rid = (p.get("poRoomId") or "").strip()
            if rid and rid in (blocked or {}):
                named[f"po:{p['id']}"] = "usage limit"
            elif rid and rot.threshold() > 0:
                check(f"po:{p['id']}", rot._STATE, p["id"], lambda p=p: rot._po_subject(p))
        if rot.task_threshold() > 0:
            try:
                running = rot.running_owners()
            except Exception as e:      # noqa: BLE001 — the hub goes on with those under way
                self.note("rotation: owners", f"look failed: {e!r}"[:200])
                running, owners = [], None
            for rid, ident in running:
                owners.append(f"{rid}/{ident}")
                check(owners[-1], rot._TASK_STATE, owners[-1],
                      lambda rid=rid, ident=ident: rot._owner_subject(rid, ident))
        self.name("rotation", named, now, {"at": now, "owners": owners, "readings": readings,
                                            "limits": limits})
        if limits:
            self.named_at["rotation", "limits"] = now

    def plan(self, now: float) -> None:
        plan = self.d.plan_picture
        if not plan.enabled():
            return
        named = {}
        for pid, rec in plan._load().items():
            project = plan._project(pid) if rec.get("drawnAt") else None
            if not project:
                continue
            before = json.dumps(rec.get("groups") or [])
            try:
                got, why = rehearse(plan._collect, project, rec, now)
            except Exception as e:      # noqa: BLE001
                got, why = None, f"look failed: {e!r}"[:200]
            if why or got[1] != rec.get("sig") or json.dumps(rec.get("groups") or []) != before:
                named[pid] = why or "changed"
        if named:
            self.name("plan", named, now)

    def notify(self, now: float) -> None:
        """The hub looks when the Inbox or a PO chat changed, once more when a
        row has been away long enough to be over, and every five minutes."""
        notify, d = self.d.notify, self.d
        if notify._vapid() is None:
            return
        devs = notify._devices()
        if not devs:
            self.sig = None
            self.line.send("notify")            # it only notes that there is none
            return

        def look():
            snap = d.inbox.snapshot()
            pos = [d.points._session_stat(notify._po_session(p["poRoomId"]))
                   for p in d.load_projects() if p.get("poRoomId")]
            return json.dumps([notify.row_events(snap.get("rows") or []), bool(snap.get("pending")),
                               bool(snap.get("error")), sorted(str(x) for x in devs), pos],
                              sort_keys=True, default=str)
        sig, why = rehearse(look)
        if why or sig != self.sig:
            self.sig, self.changed_at, self.late_look = sig, now, True
        since = now - self.changed_at
        late = self.late_look and since > notify.GONE_S + 10
        if late:
            self.late_look = False
        # Held: the hub was still at the first task list of its start (ED-523).
        held = ((self.notify_sent or {}).get("answer") or {}).get("held")
        if held or since <= notify.PO_REREAD_S + 15 or late or now - self.notified_at >= 300:
            self.notified_at = now
            self.notify_sent = self.line.send("notify")

    # -- the clock

    def run_job(self, job: str, fn, live: bool) -> None:
        if self.line.busy(job):
            return
        who, now = threading.current_thread().name, time.time()
        self.looking[who] = time.monotonic()
        try:
            if live and not self.refresh():
                return
            fn(now)
            self.fared(job)
        except Act as e:
            self.fared(job, f"an effect outside a rehearsal, refused: {e}")
        except Exception as e:      # noqa: BLE001 — the other jobs go on
            self.fared(job, repr(e)[:200])
        finally:
            began = self.looking.pop(who)
        took = time.monotonic() - began
        if took > 20:
            log(f"{job}: a look of {took:.0f} s")

    def loop(self, jobs: list[tuple]) -> None:
        """``jobs``: (name, look, seconds between, seconds after the hub's
        start for the first, needs the hub's memory)."""
        due = {j[0]: self.started + j[3] for j in jobs}
        while True:
            for name, fn, every, _first, live in jobs:
                if time.time() >= due[name]:
                    due[name] = time.time() + every
                    self.run_job(name, fn, live)
            time.sleep(1)

    def looks(self) -> list[tuple]:
        d = self.d
        return [("plan", self.plan, d.plan_picture.TICK_S, 0, True),
                ("digest", self.digest, d.digest.TICK_S, 0, True),
                ("board", self.board, d.digest.TICK_S, 0, True),
                ("rotation", self.rotation, d.rotation.TICK_S, 60, True),
                ("stall", self.stall, d.stall.TICK_S, 60, True),
                ("idle", self.idle, d.idle.TICK_S, 60, True),
                ("points", self.points, d.points.TICK_S, 60, True)]

    def triggers(self) -> list[tuple]:
        """Jobs whose look costs the hub next to nothing: only their clock is here."""
        d = self.d

        def trigger(job):
            return lambda now: self.line.send(job) and None
        return [("services", trigger("services"), d.service_hub.TICK_S, 0, False),
                ("checkpoints", trigger("checkpoints"), d.CHECKPOINT_TICK_S, 0, False),
                ("notify", self.notify, d.notify.TICK_S, 0, False),
                ("quick", trigger("quick"), d.digest.TICK_S, 0, False),
                ("sends", trigger("sends"), d.sends.REDELIVER_EVERY_S, d.sends.REDELIVER_EVERY_S, False)]

    def beat(self) -> None:
        while True:
            now = time.monotonic()
            if all(now - t < HUNG_S for t in list(self.looking.values())):
                self.line.say({"beat": 1, "failing": self.failing()})
            time.sleep(BEAT_S)


# ---- The program -----------------------------------------------------------------------

def attach_terminals(d) -> bool:
    where = d.pty_host_state_dir()
    client = d.ptyhost.connect(where, start=False)
    if client is None:
        return False

    def replaced() -> None:
        while True:                             # the hub started another host: so does this, on it
            time.sleep(BEAT_S)
            if (d.ptyhost.descriptor(where) or {}).get("pid") != client.pid:
                log("the terminal host was replaced")
                os._exit(NO_TERMINALS)
    threading.Thread(target=replaced, name="host-watch", daemon=True).start()
    client.set_death_hook = lambda fn: None     # a terminal's end is written down by the hub
    d.ptyrun.use_host(d.OneProxyPerPty(client))
    return True


def main() -> int:
    first = sys.stdin.buffer.readline()
    if not first.strip():
        return 0
    cfg = json.loads(first.decode("utf-8"))
    # The jobs' code prints: the hub's line is kept apart from it.
    line = Line(os.fdopen(os.dup(1), "wb"))
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def listen() -> None:
        # The hub closed the pipe or ended: so does this, in the middle of
        # anything. Nothing is half done, for nothing is done here.
        with contextlib.suppress(OSError):
            buf = b""
            while chunk := os.read(0, 1 << 16):
                *whole, buf = (buf + chunk).split(b"\n")
                for raw in whole:
                    with contextlib.suppress(ValueError):
                        line.heard(json.loads(raw))
        os._exit(0)
    threading.Thread(target=listen, name="hub-line", daemon=True).start()
    if hasattr(os, "nice"):
        with contextlib.suppress(OSError):
            os.nice(15)                     # the pages and the agents first
    state = Path(cfg["state"])
    import indexer
    lock = indexer.take_lock(state, LOCK_NAME)
    if lock is None:
        return LOCKED
    import dashboard as d
    if Path(d.DASHBOARD_DIR).resolve() != state.resolve():
        log(f"reads {d.DASHBOARD_DIR}, the hub {state}")
        return OTHER_STATE
    d.HUB_PORT = int(cfg["port"])
    d.idle._STARTED = d.digest._STARTED = float(cfg["started"])
    if not attach_terminals(d):
        return NO_TERMINALS
    block(d)
    guard(d, state)
    s = Scheduler(d, line, float(cfg["started"]))
    log(f"started for the hub of {state}")
    threading.Thread(target=s.beat, name="beat", daemon=True).start()
    threading.Thread(target=s.loop, args=(s.triggers(),), name="triggers", daemon=True).start()
    s.loop(s.looks())
    return 0


if __name__ == "__main__":
    sys.exit(main())

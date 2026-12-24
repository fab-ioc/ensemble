"""A hub on a copy of the live state, for the PO chat replay (#265).

    py tools/perf_hub.py --home ~/e265 --port 8798 --out DIR [--live room-…,room-…]

Run by tools/perf_po_chat.py; never on the live home. USERPROFILE/HOME point
at the copy before dashboard is imported, so every path the hub has is the
copy's. What a hub start does beyond serving is left out: no agent is ever
started (launches stay refused), no PTY host (terminals are this process's),
no skills installed, no backup, digest, rotation, history, usage or restart
monitor, no boot restore. The PO chats named by --live get a stand-in agent
(a terminal that takes what is typed and says nothing), so a send to them
is typed in as it is to a running PO.

Every request is timed (from its request line to its answer; with
ENSEMBLE_FRONT_DOOR=1 at the front door, both servers together) and written to
DIR/requests.jsonl; DIR/lag.jsonl has, per second, how late a 2 ms sleep
woke (the interpreter held by something else: what a page waits on too).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--home", required=True)
ap.add_argument("--port", type=int, default=8798)
ap.add_argument("--out", required=True)
ap.add_argument("--live", default="")
ap.add_argument("--from-boot", action="store_true",
                help="the --live and --active chats go on from the hub's first answer, not from its first task list (#523)")
ap.add_argument("--backup", action="store_true", help="the projects folder is a git repository, as on a hub: a backup can be asked")
ap.add_argument("--active", type=float, default=0,
                help="every N s each --live chat's PO writes (a turn in its session, a message in the chat), "
                     "as a PO at work does (#484)")
ap.add_argument("--repo", default="",
                help="the checkout whose dashboard serves (default: this one), e.g. main's for a before run (#485)")
args = ap.parse_args()

home = Path(args.home).resolve()
# A copy of a hub of several (#505) runs this file again with HOME set below.
again = os.environ.get("PERF_HUB_HOME") == str(home)
if (home == Path.home().resolve() and not again) or not (home / ".snapshot").exists():
    sys.exit(f"{home} is not a snapshot (tools/perf_snapshot.py makes one)")
os.environ.update(PERF_HUB_HOME=str(home), USERPROFILE=str(home), HOME=str(home), CODEX_HOME=str(home / ".codex"))
ROOT = Path(args.repo).resolve() if args.repo else Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard as D  # noqa: E402
from backends import ptyrun  # noqa: E402

assert Path(D.DASHBOARD_DIR).resolve() == (home / ".ensemble"), D.DASHBOARD_DIR
OUT = Path(args.out)
OUT.mkdir(parents=True, exist_ok=True)
_wlock = threading.Lock()
_req = open(OUT / "requests.jsonl", "a", encoding="utf-8")
_tl = threading.local()
# A hub of several copies (ENSEMBLE_COPIES, #505): each copy runs this file again.
_CP = getattr(D, "hub_copies", None)
MANY = _CP.wanted(1) if _CP else 1
PARENT = MANY > 1 and _CP.MEMBER not in os.environ
T0 = float(os.environ.setdefault("PERF_T0", str(time.time())))      # one zero for all of them


def _note(rec: dict) -> None:
    with _wlock:
        _req.write(json.dumps(rec) + "\n")
        _req.flush()


_parse = D.Handler.parse_request


def parse_request(self):
    _tl.t = time.perf_counter()
    return _parse(self)


_one = D.Handler.handle_one_request


def _answer_note(method: str, target: str, seconds: float) -> None:
    path, _, query = target.partition("?")
    _note({"at": round(time.time() - T0, 3), "m": method, "p": path, "q": query[:300],
           "ms": round(seconds * 1000, 1)})


def handle_one_request(self):
    if type(self.connection).__name__ == "_Address":
        return _one(self)       # at the front door, which times it (ED-500)
    _tl.t = None
    try:
        _one(self)
    finally:
        t = getattr(_tl, "t", None)
        if t is not None and getattr(self, "path", ""):
            _answer_note(self.command, str(self.path), time.perf_counter() - t)


D.Handler.parse_request = parse_request
D.Handler.handle_one_request = handle_one_request
if hasattr(D, "front_door"):    # the front door's answers, its own time with today's server's
    D.front_door.ON_ANSWER = _answer_note
# Chrome here is a child of this session's agent: not an agent's request.
D.Handler._agent_peer = lambda self, *a, **k: ""
try:
    D.peer_process.from_agent = lambda *a, **k: ""
except AttributeError:
    pass


def _lag() -> None:
    f = open(OUT / "lag.jsonl", "a", encoding="utf-8")
    sec, worst = int(time.time()), 0.0
    while True:
        t = time.perf_counter()
        time.sleep(0.002)
        late = time.perf_counter() - t - 0.002
        now = int(time.time())
        if now != sec:
            f.write(json.dumps({"at": sec - int(T0), "ms": round(worst * 1000, 1)}) + "\n")
            f.flush()
            sec, worst = now, 0.0
        worst = max(worst, late)


def _stand_in(rid: str) -> None:
    """A running PO for the chat: a terminal that reads and discards."""
    room = D.chatroom.get_room(rid, public=False)
    if room is None:
        print(f"perf_hub: no room {rid}", flush=True)
        return
    for part in room.get("participants", []):
        if part.get("kind") != "agent":
            continue
        sess = ptyrun.create([sys.executable, "-c", "import sys\nfor _ in sys.stdin: pass"],
                             cwd=str(home), label="stand-in", meta={"room": rid, "identity": part.get("identity", "")})
        part["ptyId"] = sess.id
    D.chatroom.update_room(room)
    print(f"perf_hub: {rid} has a stand-in agent", flush=True)


# The PO's rotation and its answers (#266). POST /__replay/rotate gives a
# --live chat's PO a fresh session, as the hub's rotation does (its record,
# its notice), in a folder of this run's own (the others are the snapshot's,
# read only). From then on what is typed to its stand-in goes into that
# session as a user turn, and a moment later a reply: "Replay answer <token>"
# (a send whose words hold "Yes, start now" is interrupted instead, as the
# CEO's quick answer was on 10-24). POST /__replay/written: {token: when its
# answer was written}.
_ROT_DIR = Path(D.PROJ_DIR) / "C--replay-rotated"
_ROTATED: dict[str, str] = {}       # room id -> the session it was rotated to
_WRITTEN: dict[str, float] = {}
_TOKEN = __import__("re").compile(r"perf-\d+-\d+-[0-9a-z]+")
_tlock = threading.Lock()
if MANY > 1:                        # asked of one copy, answered by another
    _RLOCK = D.copies.RLock("replay")
    D.copies.share("replay.rotated", _RLOCK, _ROTATED)
    D.copies.share("replay.written", _RLOCK, _WRITTEN)
else:
    _RLOCK = threading.RLock()


def _transcript_line(sid: str, role: str, text: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int(time.time() * 1000) % 1000:03d}Z"
    if role == "user":
        rec = {"type": "user", "timestamp": ts, "sessionId": sid, "message": {"role": "user", "content": text}}
    else:
        rec = {"type": "assistant", "timestamp": ts, "sessionId": sid,
               "message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}
    with _tlock, open(_ROT_DIR / f"{sid}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _rotate(rid: str) -> dict:
    import uuid
    room = D.chatroom.get_room(rid, public=False)
    part = next((p for p in (room or {}).get("participants", []) if p.get("kind") == "agent"), None)
    if part is None:
        return {"ok": False, "error": "no agent in " + rid}
    _ROT_DIR.mkdir(parents=True, exist_ok=True)
    sid = str(uuid.uuid4())
    _transcript_line(sid, "assistant", "I've read the handover and taken over as PO.")
    rec = {"n": len(part.get("rotations") or []) + 1, "at": time.time(), "fromSessionId": part.get("sessionId") or "",
           "toSessionId": sid, "replay": True}
    D.chatroom.patch_participant(rid, part["identity"], {"sessionId": sid}, append={"rotations": rec})
    D.chatroom.post_notice(rid, D.rotation.SENDER, "**New PO session** (the replay's rotation).",
                           {"noticeKind": "rotation", "rotation": rec})
    with _RLOCK:
        _ROTATED[rid] = sid
    print(f"perf_hub: {rid} rotated to {sid}", flush=True)
    return {"ok": True, "sessionId": sid}


def _answer(sid: str, text: str) -> None:
    time.sleep(0.5)
    _transcript_line(sid, "user", text)
    time.sleep(1.5)
    tok = (_TOKEN.findall(text) or [""])[0]
    if "Yes, start now" in text:
        _transcript_line(sid, "user", "[Request interrupted by user]")
        return
    _transcript_line(sid, "assistant", f"Replay answer {tok}: here it is.")
    if tok:
        with _RLOCK:
            _WRITTEN[tok] = time.time()


_typed = D._type_input_reserved


def _type_input_reserved(sess, text, *a, **k):
    ok = _typed(sess, text, *a, **k)
    with _RLOCK:
        sid = _ROTATED.get(str((getattr(sess, "meta", None) or {}).get("room") or ""))
    if ok and sid and not str(text).startswith(("[", "/")):
        threading.Thread(target=_answer, args=(sid, str(text)), daemon=True).start()
    return ok


D._type_input_reserved = _type_input_reserved
_post = D.Handler.do_POST


def do_POST(self):
    path = str(self.path).split("?", 1)[0]
    if path in ("/__replay/rotate", "/__replay/written", "/__replay/report"):
        if self.client_address[0] != "127.0.0.1":
            return self._send_json(403, {"error": "loopback only"})
        if path == "/__replay/written":
            with _RLOCK:
                got = dict(_WRITTEN)
            return self._send_json(200, got)
        if path == "/__replay/report":
            rid = next(filter(None, args.live.split(",")), "").strip()
            with _RLOCK:
                sid = _ROTATED.get(rid)
                n = sum(1 for x in _WRITTEN if x.startswith("overnight-")) + 1
            if not sid:
                return self._send_json(409, {"error": "rotate_first"})
            _transcript_line(sid, "user", f"[report] Overnight report {n} from task #12.")
            _transcript_line(sid, "assistant", f"Overnight report {n} received.")
            with _RLOCK:
                _WRITTEN[f"overnight-{n}"] = time.time()
            return self._send_json(200, {"ok": True, "n": n})
        return self._send_json(200, _rotate(next(filter(None, args.live.split(",")), "").strip()))
    return _post(self)


D.Handler.do_POST = do_POST
_get = D.Handler.do_GET


def do_GET(self):
    if str(self.path).split("?", 1)[0] == "/__replay/memory":
        if self.client_address[0] != "127.0.0.1":
            return self._send_json(403, {"error": "loopback only"})
        return self._send_json(200, _memory())
    return _get(self)


D.Handler.do_GET = do_GET


def _memory() -> dict:
    """/__replay/memory (#485): resident memory, threads, and every
    module-level cache of the hub's own modules (a dict, set, deque or
    lru_cache at module level) with its entries and deep size. The same
    walk on any checkout, so a before run on main is measured as the after
    one is. Slow (seconds on a big hub): asked a few times a run."""
    import collections
    import functools
    import gc
    import types
    skip = (types.ModuleType, types.FunctionType, type, types.BuiltinFunctionType,
            types.MethodType, threading.Thread, types.CodeType, types.FrameType)

    def deep(root) -> int:
        seen, stack, total = set(), [root], 0
        while stack:
            o = stack.pop()
            if id(o) in seen or (o is not root and isinstance(o, skip)):
                continue
            seen.add(id(o))
            total += sys.getsizeof(o, 0)
            stack.extend(gc.get_referents(o))
        return total

    caches = []
    for name, mod in list(sys.modules.items()):
        f = str(getattr(mod, "__file__", "") or "")
        if not f.startswith(str(ROOT)) or "/tools/" in f.replace("\\", "/"):
            continue
        for attr, v in list(vars(mod).items()):
            if isinstance(v, (dict, set, collections.deque)) and not attr.startswith("__"):
                n = len(v)
            elif isinstance(v, functools._lru_cache_wrapper):
                n = v.cache_info().currsize
            else:
                continue
            if n:
                caches.append({"name": f"{name}.{attr}", "entries": n, "bytes": deep(v)})
    caches.sort(key=lambda c: -c["bytes"])
    rss = 0
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1]) * 1024
    except OSError:
        pass
    return {"rssBytes": rss, "threads": threading.active_count(),
            "cachesBytes": sum(c["bytes"] for c in caches), "caches": caches[:60]}

# What main() starts that a replay must not.
if MANY == 1:       # the copies share the terminals of a host of this home, as on a hub; ended below
    D.attach_pty_host = lambda: ptyrun.use_local()
D.agent_launch.allow = lambda: None
D.install_agent_skills = lambda: []
D.start_boot_restore = lambda: None
D.checkpoint_scheduler = lambda: None
D._launch_file_pruner = lambda: None
D._prune_auto_loop = lambda: None
for mod, fn in ((D.backup, "start_scheduler"), (D.file_history, "start_scheduler"),
                (D.usage, "start_scheduler"), (D.digest, "start_scheduler"), (D.rotation, "start_scheduler"),
                (D.restart_drain, "start_monitor")):
    setattr(mod, fn, lambda *a, **k: {})
if not args.backup:
    D.backup.ensure_repo = lambda *a, **k: {}

if not PARENT:      # it serves nothing: its own lateness is no answer's
    threading.Thread(target=_lag, daemon=True).start()

_WAITS = ("wait", "sleep", "select", "accept", "recv", "readinto", "read", "_wait_for_tstate_lock", "get", "poll")


def _sample() -> None:
    """PERF_SAMPLE=1: every 10 ms, where each thread not waiting is (its
    innermost repo frames, 8 in a request), counted; DIR/samples.txt, rewritten each 30 s."""
    import collections
    import traceback
    me, counts, n, last = threading.get_ident(), collections.Counter(), 0, time.time()
    incl = collections.Counter()    # "file:function" -> samples it was on a busy stack
    names = {}
    skip = time.time() + float(os.environ.get("PERF_SAMPLE_SKIP") or 0)   # past a warm-up only
    while True:
        time.sleep(0.01)
        if time.time() < skip:
            continue
        n += 1
        names = {t.ident: t.name for t in threading.enumerate()}    # a thread id is reused
        for tid, fr in sys._current_frames().items():
            if tid == me or fr.f_code.co_name in _WAITS:
                continue
            stack = traceback.extract_stack(fr)
            mine = [f for f in stack if str(ROOT) in f.filename and "tools" not in f.filename]
            if not mine:
                continue
            for key in {f"{Path(f.filename).name}:{f.name}" for f in mine}:
                incl[key] += 1
            depth = 8 if any(f.name in ("do_GET", "do_POST") for f in mine) else 4
            top = " < ".join(f"{Path(f.filename).stem}:{f.name}" for f in reversed(mine[-depth:]))
            counts[(names.get(tid, str(tid)).split("-")[0], top)] += 1
        if time.time() - last > 30:
            last = time.time()
            with open(OUT / (f"samples-{os.getpid()}.txt" if MANY > 1 else "samples.txt"), "w", encoding="utf-8") as f:
                f.write(f"{n} samples of 10 ms\n")
                f.write("on the stack (inclusive), the top 40:\n")
                for key, c in incl.most_common(40):
                    f.write(f"{c:6d}  {key}\n")
                f.write("stacks:\n")
                for (who, top), c in counts.most_common():
                    f.write(f"{c:6d}  {who:12s} {top}\n")


if os.environ.get("PERF_SAMPLE") == "1":
    threading.Thread(target=_sample, daemon=True).start()


def _after_boot() -> None:
    # Started (begin() ran), then ready: the first task list is read, as on
    # a hub the CEO has had open a while. A saved list makes a hub ready
    # before that (#523). --from-boot: as soon as it takes requests.
    up = D.startup.is_booted if args.from_boot else getattr(D.startup, "lists_tried", D.startup.is_ready)
    while not D.startup._state["readyAt"] and up():
        time.sleep(0.05)        # before begin(); a small state can be ready between two looks
    while not up():
        time.sleep(0.2)
    if MANY > 1:                    # one copy plays the agents, once all are up
        if D.copies.on() and not D.copies.lead():
            return
        end = time.time() + 180
        while D.copies.on() and len(D.copies.health()["pids"]) < MANY and time.time() < end:
            time.sleep(0.2)
        print(f"perf_hub: copies {D.copies.health().get('pids')}", flush=True)
    for rid in filter(None, args.live.split(",")):
        _stand_in(rid.strip())
    if args.active > 0:
        for rid in filter(None, args.live.split(",")):
            threading.Thread(target=_active, args=(rid.strip(),), daemon=True).start()
    print("perf_hub: ready", flush=True)


def _active(rid: str) -> None:
    """--active: the chat's PO at work (#484). Its session (a rotated one of
    this run's) grows by a turn and the chat by a message every N s: what
    changes a PO chat's threads on a live hub while the CEO has it open."""
    sid = _rotate(rid).get("sessionId")
    room = D.chatroom.get_room(rid, public=False) or {}
    who = next((p.get("identity") for p in room.get("participants", []) if p.get("kind") == "agent"), "po")
    n = 0
    while sid:
        time.sleep(args.active)
        n += 1
        _transcript_line(sid, "user", f"[report] update {n} from task #12.")
        _transcript_line(sid, "assistant", f"Noted update {n} of #12.")
        D.chatroom.post_message(rid, who, f"Update {n}: #12 goes on.", to="user")


threading.Thread(target=_after_boot, daemon=True).start()
sys.argv = [sys.argv[0], "--port", str(args.port)]
if not PARENT:
    D.main()
else:
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))     # its copies end with it, then the terminals' host
    try:
        D.main()
    finally:
        from backends.ptyhost import connect
        try:
            host = connect(home / ".ensemble", start=False)
            if host:
                host.call("shutdown")
        except (OSError, ConnectionError, RuntimeError):
            pass

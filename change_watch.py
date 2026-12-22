"""What no save tells the change counter (P547 step 3, #488).

The board listens to ``changes`` instead of asking every few seconds, so what
changes without a save of the hub's has to be looked at by somebody: what the
agents write into their transcripts, what Claude says about its sessions, the
states that turn with the clock (a task that has waited too long), a page file
replaced on disk. One thread looks, for every page, and only while a page
listens (:func:`wake`, from ``/api/events``); it ends with the last stream.

The chats need it sooner (P547 step 4, #490): a second thread, ``change-look``,
looks every LOOK_S at the agents that run now and at nothing else. ``said`` is
an agent's transcript that grew, ``turn`` its state (Claude's own word, a
terminal that prints or is quiet). They are kinds of their own, so the board,
which waits for ``work`` and ``sessions``, does not read at this pace. No hook
serves for this: Codex has none, and a hook may be gone or late.

``change-watch`` looks where the board's own requests looked, at their pace, and counts only
what differs from its last look. The first look of a hub's life counts
everything once; a look after a pause counts what changed in the pause.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time

import changes
import chatroom

EVERY_S = 5.0               # as often as one page asked for what needs you
PAGES_EVERY_S = 15.0        # the page files (a stat each)
LOOK_S = 0.3                # the running agents (a stat each): a reply shows within a second
WORKING_S = 2.5             # a terminal quiet this long is idle (ptyState in session.html)
QUIET_S = 60                # ...and this long, though its screen says busy (attention._MIN_QUIET)
FILES_S = 2.0               # where a Codex session writes is looked up again this often
MANY = 50                   # more transcripts than this at one look: one change, of any

_d = sys.modules.get("dashboard") or sys.modules.get("__main__")
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_LOOKER: threading.Thread | None = None
_SAID: dict | None = None       # the running agents' transcripts at the last quick look
_TURNS: dict | None = None      # ...and their states
_CODEX: dict[str, tuple[float, list]] = {}      # Codex session: when looked up, its files
_STATS: dict | None = None      # the transcripts at the last look
_PAGES_AT = 0.0


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


def wake() -> None:
    """A page listens: both threads run, if they do not already. Never raises."""
    global _THREAD, _LOOKER
    with _LOCK:
        if _THREAD is None:
            _THREAD = _start("change-watch", _run)
        if _LOOKER is None:
            _LOOKER = _start("change-look", _run_quick)


def _start(name: str, run) -> threading.Thread | None:
    t = threading.Thread(target=run, name=name, daemon=True)
    try:
        t.start()
    except RuntimeError:        # no thread to be had: the next stream tries again
        return None
    return t


def _run() -> None:
    global _THREAD
    while True:
        look()
        time.sleep(EVERY_S)
        with _LOCK:
            if not changes.stream_count():
                _THREAD = None      # the next stream starts another
                return


def _run_quick() -> None:
    global _LOOKER
    while True:
        quick_look()
        time.sleep(LOOK_S)
        with _LOCK:
            if not changes.stream_count():
                _LOOKER = None
                return


def quick_look() -> None:
    """The agents that run now: what each wrote, and whether it works."""
    global _SAID, _TURNS
    with changes.guarded():
        ptys = [x for x in _d.ptyrun.list_sessions() if x.get("alive")]
        statuses = {sid: st for sid, (st, _since) in _d.attention._claude_status_by_session().items()}
        # The state first, the transcript after it: an agent writes, then rests.
        turns = {**statuses, **{x["id"]: _printing(x.get("idleSeconds")) for x in ptys}}
        was, _TURNS = _TURNS, turns
        _count("turn", was, turns)
    with changes.guarded():
        now = _said_now(ptys, statuses)
        was, _SAID = _SAID, now
        # An agent that stopped is no longer looked at: that is its turn's news.
        _count("said", was, now if was is None else {**was, **now})


def _printing(idle) -> tuple:
    return (True, True) if idle is None else (idle < WORKING_S, idle < QUIET_S)


def _count(kind: str, was: dict | None, now: dict) -> None:
    """What differs, each by its id; the first look counts any once."""
    moved = [""] if was is None else [i for i in now.keys() | was.keys() if now.get(i) != was.get(i)]
    for i in moved if len(moved) <= MANY else [""]:
        changes.note(kind, i)


def _said_now(ptys: list, statuses: dict) -> dict:
    """{session id: [[size, time] of each file]} of every agent that runs."""
    kinds = dict.fromkeys(statuses, "claude")
    live = {x["id"] for x in ptys}
    for rid in {(x.get("meta") or {}).get("room") for x in ptys} - {None, ""}:
        room = chatroom.get_room(rid, public=False, copy_room=False, messages=False)
        parts = chatroom.agent_participants(room or {})
        if any(p.get("agent") == "codex" and p.get("ptyId") in live
               and (not p.get("sessionId") or _d._pending_new(p)) for p in parts):
            # Codex names its session itself: looked for here (every 5 s at
            # most), or its first reply would wait for a page to read the room.
            room = chatroom.get_room(rid, public=False)
            _d._backfill_codex_session_ids(room or {})
            parts = chatroom.agent_participants(room or {})
        for part in parts:
            if part.get("sessionId") and part.get("ptyId") in live:
                kinds[part["sessionId"]] = part.get("agent") or "claude"
    out = {}
    for sid, kind in kinds.items():
        if kind == "codex":
            files = _codex_files(sid)
        else:
            f = _d.find_transcript(sid, immediate=False)
            files = [f] if f else []
        out[sid] = [_size(f) for f in files]
    for sid in _CODEX.keys() - kinds.keys():
        del _CODEX[sid]
    return out


def _codex_files(sid: str) -> list:
    at, files = _CODEX.get(sid, (0.0, []))
    if not at or time.monotonic() - at >= FILES_S:
        files = _d.agents.get_agent("codex").rollouts_for_session(sid)
        _CODEX[sid] = (time.monotonic(), files)
    return files


def _size(path) -> list | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_size, st.st_mtime_ns]


def look() -> None:
    """One look at everything; an error in one part leaves the others."""
    global _PAGES_AT
    for part in (_transcripts, _statuses, _attention):
        with changes.guarded():
            part()
    if time.monotonic() - _PAGES_AT >= PAGES_EVERY_S or not _PAGES_AT:
        _PAGES_AT = time.monotonic()
        changes.note_new("pages", "watch:pages", lambda: _d.page_stamps())


def _transcripts() -> None:
    global _STATS
    now = _d.transcript_stats()
    was, _STATS = _STATS, now
    moved = [""] if was is None else [
        sid for sid in now.keys() | was.keys() if now.get(sid) != was.get(sid)]
    for sid in moved if len(moved) <= MANY else [""]:
        changes.note("work", sid)


def _statuses() -> None:
    """Working or idle, by Claude's own word: also of a session in a terminal
    of the person's own, which no hook of the hub's reports."""
    changes.note_new("sessions", "watch:status", {
        sid: status for sid, (status, _since) in _d.attention._claude_status_by_session().items()})


# What an item says of the clock: its reason's "for 12 minutes" moves by itself.
_TICKS = ("waitedSeconds", "silentSeconds")
_NUMBER = re.compile(r"\d+")


def _attention() -> None:
    """What needs the person, without the ages in it: they would count at
    every look while anything waits. The page reads those by itself."""
    snap = _d.attention.snapshot(EVERY_S / 2)
    items = [{**{k: v for k, v in i.items() if k not in _TICKS},
              "reason": _NUMBER.sub("", str(i.get("reason") or "")) if i.get("state") == "stalled" else i.get("reason")}
             for i in snap.get("items") or []]
    changes.note_new("attention", "watch:attention", [items, snap.get("reported"), snap.get("run")])

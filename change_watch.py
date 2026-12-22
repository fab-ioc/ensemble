"""What no save tells the change counter (P547 step 3, #488).

The board listens to ``changes`` instead of asking every few seconds, so what
changes without a save of the hub's has to be looked at by somebody: what the
agents write into their transcripts, what Claude says about its sessions, the
states that turn with the clock (a task that has waited too long), a page file
replaced on disk. One thread looks, for every page, and only while a page
listens (:func:`wake`, from ``/api/events``); it ends with the last stream.

It looks where the board's own requests looked, at their pace, and counts only
what differs from its last look. The first look of a hub's life counts
everything once; a look after a pause counts what changed in the pause.
"""
from __future__ import annotations

import re
import sys
import threading
import time

import changes

EVERY_S = 5.0               # as often as one page asked for what needs you
PAGES_EVERY_S = 15.0        # the page files (a stat each)
MANY = 50                   # more transcripts than this at one look: one change, of any

_d = sys.modules.get("dashboard") or sys.modules.get("__main__")
_LOCK = threading.Lock()
_THREAD: threading.Thread | None = None
_STATS: dict | None = None      # the transcripts at the last look
_PAGES_AT = 0.0


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


def wake() -> None:
    """A page listens: the thread runs, if it does not already. Never raises."""
    global _THREAD
    with _LOCK:
        if _THREAD is not None:
            return
        t = threading.Thread(target=_run, name="change-watch", daemon=True)
        try:
            t.start()
        except RuntimeError:        # no thread to be had: the next stream tries again
            return
        _THREAD = t


def _run() -> None:
    global _THREAD
    while True:
        look()
        time.sleep(EVERY_S)
        with _LOCK:
            if not changes.stream_count():
                _THREAD = None      # the next stream starts another
                return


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

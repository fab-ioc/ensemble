"""One change counter for the hub (P547 step 2, #487).

Every save calls :func:`note` once it is on the disk: the counter goes up by
one and the change is kept as ``(revision, kind, id)`` in a ring of the last
RING_MAX. ``GET /api/changes?since=N`` answers what changed after revision N,
and ``GET /api/events?since=N`` is the same as a stream that says so as it
happens (docs/changes.md: the kinds, both answers, what is not counted).

The counter starts at the clock (milliseconds) and only goes up, so a number
from the hub before a restart is below everything this hub knows and is
answered "too old, fetch everything" (``reset``).

A stream holds no thread. The request's thread sends the first answer, hands
the socket over (:func:`add_stream`) and ends; one thread for all of them
sleeps until something changes, waits GATHER_S for the rest of a burst, makes
the message once and writes the same bytes to every socket.

With several copies of the hub on one state (copies.py) the numbers are given
out by their shared database, so every copy counts alike. A change is then in
this copy's ring once the follower has read it (:func:`_took`), whichever copy
made it, and never before what it made stale here has been dropped.
"""
from __future__ import annotations

import collections
import contextlib
import hashlib
import json
import threading
import time
import traceback

import copies

KINDS = ("chat", "tasks", "inbox", "settings", "points", "threads", "sessions",
         "work", "attention", "usage", "pages",    # these four: change_watch.py, usage.py
         "said", "turn")    # a running agent wrote, works or rests: change_watch.py, for the chats
RING_MAX = 4096             # changes kept; a reader further behind fetches everything
GATHER_S = 0.1              # changes this close together go out as one message
BEAT_S = 15.0               # a stream with no news says so this often (and a dead one is found)
STREAMS_MAX = 200           # more are refused: the page asks /api/changes instead

_COND = threading.Condition(threading.Lock())
_REV = int(time.time() * 1000)
_FLOOR = _REV               # the oldest revision "since" can be answered from
_RING: collections.deque[tuple[int, str, str]] = collections.deque()
_STREAMS: list["_Stream"] = []
_THREAD: threading.Thread | None = None


class _Stream:
    __slots__ = ("sock", "rev", "sent")

    def __init__(self, sock, rev: int):
        self.sock, self.rev, self.sent = sock, rev, time.monotonic()


_SAID: set[tuple] = set()       # the errors of guarded() already logged


@contextlib.contextmanager
def guarded():
    """Around the counting, never around the save. The state is on the disk by
    then, so an error in here must not make the save or the poll fail: it is
    logged, once for each place, and that change is not counted."""
    try:
        yield
    except Exception as e:      # noqa: BLE001 — see above
        at = traceback.extract_tb(e.__traceback__)
        where = tuple((f.filename, f.lineno) for f in at)
        if where not in _SAID:
            _SAID.add(where)
            print(f"[changes] a change was not counted ({at[-1].filename}:{at[-1].lineno}): {e!r}", flush=True)


def note(kind: str, id: str = "") -> int:
    """Something of ``kind`` was saved: ``id`` names it, "" means any of the
    kind. Called last, once the state is saved and in the hub's memory; an
    answer the hub keeps for a while may still be older (:func:`at_least`).
    Cheap, safe under any of the hub's locks (it takes none of them), and it
    never raises (:func:`guarded`)."""
    global _REV, _FLOOR
    with guarded():
        if kind not in KINDS:
            raise ValueError(f"no such kind of change: {kind!r}")
        id = str(id or "")
        if copies.on():
            return copies.add_change(kind, id)
        with _COND:
            _REV += 1
            _RING.append((_REV, kind, id))
            while len(_RING) > RING_MAX:
                _FLOOR = _RING.popleft()[0]
            if _STREAMS:
                _COND.notify_all()
            return _REV
    return revision()


def _shared_from(floor: int) -> None:
    """The copies share the counter from here on: numbers up to ``floor`` are too old."""
    global _REV, _FLOOR
    with _COND:
        _RING.clear()
        _REV = _FLOOR = floor


def _news(shared) -> list[tuple[int, str, str]]:
    return copies.changes_after(revision(), shared)


def _took(rows: list[tuple[int, str, str]]) -> None:
    global _REV, _FLOOR
    with _COND:
        for row in rows:
            if row[0] > _REV:
                _REV = row[0]
                _RING.append(tuple(row))
        while len(_RING) > RING_MAX:
            _FLOOR = _RING.popleft()[0]
        _COND.notify_all()


copies.CHANGES = (_news, _took, _shared_from)


_LAST: dict[str, bytes | frozenset] = {}    # what each note_new key held: a digest, or the frozenset itself


def note_new(kind: str, key, value, id: str = "") -> None:
    """:func:`note`, but only when ``value`` is another than at the last call
    with this ``key``: for what is written or read on a timer, changed or not,
    so an idle hub's counter stands still. A ``value`` that takes working out
    is given as a function, called in here: an error in it is guarded too. A
    frozenset is compared as it is, anything else by its JSON."""
    with guarded():
        value = value() if callable(value) else value
        now = value if isinstance(value, frozenset) else hashlib.sha1(
            json.dumps(value, sort_keys=True, default=str).encode("utf-8", "replace")).digest()
        key = str(key)
        with _COND:
            if _LAST.get(key) == now:
                return
            _LAST[key] = now
        note(kind, id)


def revision() -> int:
    with _COND:
        return _REV


def _since(rev: int) -> dict:
    """Under _COND."""
    if rev > _REV and copies.has_change(rev):
        # Heard of from another copy, a moment before this one: the page has it.
        return {"rev": rev, "reset": False, "changes": []}
    if rev < _FLOOR or rev > _REV:
        return {"rev": _REV, "reset": True, "changes": []}
    seen: dict[tuple[str, str], None] = {}
    for r, kind, id_ in reversed(_RING):
        if r <= rev:
            break
        seen.setdefault((kind, id_))
    return {"rev": _REV, "reset": False,
            "changes": [{"kind": k, "id": i} for k, i in reversed(seen)]}


def since(rev: int | None) -> dict:
    """What changed after ``rev``, each thing once, oldest first, and the
    revision now. ``reset``: too far back, or not a number of this hub's, so
    fetch everything. None asks only for the revision now."""
    with _COND:
        return _since(_REV if rev is None else rev)


def parse_rev(raw) -> int | None:
    """The revision a request names; None when it names none. A damaged one
    is 0: older than anything, so the answer is ``reset``."""
    raw = str(raw or "").strip()
    if not raw:
        return None
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 20 else 0


def message(answer: dict) -> bytes:
    """An answer as one server-sent event; its id is the revision, which a
    browser names again (Last-Event-ID) when it reconnects."""
    return f"id: {answer['rev']}\ndata: {json.dumps(answer, separators=(',', ':'))}\n\n".encode("ascii")


# ---------------------------------------------------------------------------
# Answers kept for a while (the task list, the attention list, the Inbox)
# ---------------------------------------------------------------------------

_ASK = threading.local()        # .rev: what this thread's request must not be older than


@contextlib.contextmanager
def at_least(rev: int | None):
    """This request heard of ``rev``: a kept answer worked out before it will
    not do (:func:`fresh`). 0 or None: any kept answer will, as ever."""
    was = asked()
    if rev and copies.on() and rev > revision():    # heard of from another copy: this one is a moment behind
        copies.catch_up()
        with _COND:
            _COND.wait_for(lambda: _REV >= rev, 1.0)
    _ASK.rev = min(rev or 0, revision())    # a number ahead of the hub's asks for now
    try:
        yield
    finally:
        _ASK.rev = was


def asked() -> int:
    """The revision this request must be as new as; 0 when it names none."""
    return getattr(_ASK, "rev", 0)


def fresh(built: int) -> bool:
    """Whether an answer marked ``built`` (:func:`building`) will do."""
    return built >= asked()


@contextlib.contextmanager
def building():
    """Around working out an answer that is kept; gives its mark. For a
    request that names a revision the mark is the revision now, and the kept
    answers it is made from must be as new. For any other it is 0: they may
    be older, so it says nothing about how new this one is."""
    if not asked():
        yield 0
        return
    now = revision()
    with at_least(now):
        yield now


# ---------------------------------------------------------------------------
# The streams
# ---------------------------------------------------------------------------

def add_stream(sock, rev: int) -> bool:
    """Take over ``sock``, which was told everything up to ``rev``. False when
    there are STREAMS_MAX already, or no thread to serve it (the caller keeps
    the socket)."""
    global _THREAD
    sock.setblocking(False)
    with _COND:
        if len(_STREAMS) >= STREAMS_MAX:
            return False
        if _THREAD is None:
            t = threading.Thread(target=_serve, name="change-streams", daemon=True)
            try:
                t.start()           # it waits for _COND, held here
            except RuntimeError:    # no thread to be had: the next stream tries again
                return False
            _THREAD = t
        _STREAMS.append(_Stream(sock, rev))
        _COND.notify_all()
    return True


def full() -> bool:
    with _COND:
        return len(_STREAMS) >= STREAMS_MAX


def stream_count() -> int:
    with _COND:
        return len(_STREAMS)


def close_streams() -> None:
    """The server stops: every stream ends."""
    with _COND:
        gone, _STREAMS[:] = list(_STREAMS), []
        _COND.notify_all()
    for s in gone:
        _close(s)


def _close(s: _Stream) -> None:
    try:
        s.sock.close()
    except OSError:
        pass


def _serve() -> None:
    global _THREAD
    while True:
        with _COND:
            while _STREAMS and all(s.rev == _REV for s in _STREAMS):
                left = min(s.sent for s in _STREAMS) + BEAT_S - time.monotonic()
                if left <= 0:
                    break
                _COND.wait(left)
            if not _STREAMS:
                _THREAD = None      # the next stream starts another
                return
            news = any(s.rev != _REV for s in _STREAMS)
        if news:
            time.sleep(GATHER_S)
        now = time.monotonic()
        made: dict[int, bytes] = {}     # one message per revision told, however many streams
        with _COND:
            rev = _REV
            due = [s for s in _STREAMS if s.rev != rev or now - s.sent >= BEAT_S]
            for s in due:
                if s.rev not in made:
                    made[s.rev] = message(_since(s.rev))
        dead = []
        for s in due:
            data = made[s.rev]
            try:
                ok = s.sock.send(data) == len(data)
            except (OSError, ValueError):
                ok = False
            # A reader that takes nothing (its buffer is full) is let go like
            # one that left: it reconnects with the last revision it read.
            if ok:
                s.rev, s.sent = rev, now
            else:
                dead.append(s)
        if dead:
            with _COND:
                _STREAMS[:] = [s for s in _STREAMS if s not in dead]
            for s in dead:
                _close(s)

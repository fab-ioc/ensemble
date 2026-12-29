"""The Inbox and "needs you" read from the database (#495, P547 step 10).

The code that decides what waits for the person (``attention.py``, ``asks.py``,
``inbox.py``) asks here for the three things it reads of the hub's state:

* :func:`room_index`: every room, as ``chatroom.room_index`` gives them;
* :func:`room`: one of them;
* :func:`ledger`: the points, answers and approvals of a chat.

From the files they are what they always were. From the database a room holds
only the messages those rules look at (:class:`Short`, ``inbox_facts.py``),
so the answer is the same and a long chat costs no more than a short one.
Which way is ``Settings > Experimental > Where the hub reads from``, the
Inbox's own row; the switch, its checks and the way back to the files at any
trouble are the lists' (``db_lists.py``). ``docs/database.md`` says more.
"""
from __future__ import annotations

import contextlib
import json
import threading
import time

import chatroom
import db_lists
import inbox_facts
import points
import state_db
from db_lists import NotNow

KEY = "inbox"
LOG_NAME = "inbox-differences.jsonl"
PAUSE_S = 2.0           # after a miss the files answer this long: a build asks hundreds of times
mode = lambda: "files"  # noqa: E731 — where to read from now; the hub sets it (dashboard.inbox_from)

_PAUSED = {"until": 0.0}
_LOOK = threading.local()       # .held: what this thread's build has seen of the settings and the status
COMPARE = None          # the hub's Compare below; it looks while the choice is side by side


@contextlib.contextmanager
def one_look():
    """Around one build of a list, on its thread: where to read from and
    whether the last check trusts the database are looked up once, not again
    for each of its hundred rooms (three file looks each, ED-536). Never what
    the rooms hold: that is asked of the database every time. Looked up again
    as soon as this hub writes the status, a check puts the database right or
    another writer is there."""
    if getattr(_LOOK, "held", None) is not None:
        yield
        return
    _LOOK.held = {}
    try:
        yield
    finally:
        _LOOK.held = None


def _look() -> dict:
    """What this build has looked up so far; outside one, nothing."""
    held = getattr(_LOOK, "held", None)
    if held is None:
        return {}
    of = (state_db.status_writes(), state_db.repairs(), state_db._WRITER)
    if held.get("of") != of:
        held.clear()
        held["of"] = of
    return held


def _mode() -> str:
    look = _look()
    if "mode" not in look:
        look["mode"] = mode()
    return look["mode"]


class Short(list):
    """The messages of a room that the Inbox's rules look at, in their order.
    ``total``: how many the room has; ``holds(mid)``: whether it has that one."""

    def __init__(self, msgs, total: int, room_id: str, inline):
        super().__init__(msgs)
        self.total, self.room_id = total, room_id
        self.inline = {m.get("id") for m in inline if isinstance(m, dict)}

    def holds(self, mid: str) -> bool:
        if mid in self.inline:
            return True
        try:
            got = db_lists._settled(False)
            with db_lists._LOCK:
                h = db_lists._held(got)
                return bool(h.store.conn.execute("SELECT 1 FROM messages WHERE chat=? AND id=?",
                                                 (self.room_id, mid)).fetchone())
        except Exception:       # noqa: BLE001 — any trouble: the files answer
            whole = chatroom.get_room(self.room_id, copy_room=False) or {}
            return any(m.get("id") == mid for m in whole.get("messages") or [])


class _Kept:
    """What was read for the Inbox from the open database (db_lists._Held)."""

    def __init__(self, held):
        self.held, self.repairs = held, None
        self.rooms: dict[str, tuple] = {}       # room id -> (its card in held.cards, its index entry)
        # room id -> {place: (the line, its message)}, of a room read more than once
        self.lines: dict[str, dict[int, tuple[str, object]]] = {}
        self.version = None                     # PRAGMA data_version of the stats below
        self.stats: dict[str, tuple] = {}       # ledger path -> (mtime, size)
        self.ledgers: dict[str, tuple] = {}     # room id -> (that stat, the ledger or None)


_KEPT: _Kept | None = None


def _kept(got: tuple) -> _Kept:
    """Under db_lists._LOCK."""
    global _KEPT
    h = db_lists._held(got)
    if _KEPT is None or _KEPT.held is not h:
        _KEPT = _Kept(h)
    if _KEPT.repairs != state_db.repairs():     # a repair changes no time or size
        _KEPT.repairs = state_db.repairs()
        _KEPT.rooms.clear()
        _KEPT.lines.clear()
        _KEPT.ledgers.clear()
    return _KEPT


def _let_go() -> None:
    global _KEPT
    _KEPT = None


state_db.LET_GO.append(_let_go)


def _messages(conn, room_id: str, facts, lines: dict | None = None) -> Short:
    """The room's messages the rules look at, of the moment of its facts.
    ``lines``: those of the time before, parsed; a line that is still the same
    is not parsed again. It holds this time's afterwards."""
    s = facts.state["inbox"]
    rows = s["n"] - len(facts.inline)           # the first of the messages in the room file
    places = inbox_facts.wanted(s)
    logged = [at for at in places if at < rows]
    found: list = []
    for n in range(0, len(logged), 500):
        some = logged[n:n + 500]
        found += state_db.in_one_step(conn, "seq, body", f"FROM messages WHERE chat=? AND seq IN "
                                      f"({','.join('?' * len(some))}) ORDER BY seq", (room_id, *some))
    before = lines or {}
    now = {at: hit if (hit := before.get(at)) and hit[0] == b else (b, state_db._parsed(b)) for at, b in found}
    if lines is not None:
        lines.clear()
        lines.update(now)
    msgs = [m for _b, m in now.values()]
    msgs += [facts.inline[at - rows] for at in places if at >= rows]
    return Short([m for m in msgs if isinstance(m, dict)], facts.state["turns"], room_id, facts.inline)


def _entry(k: _Kept, room_id: str) -> dict | None:
    """The room as chatroom.room_index has it, its messages the short list."""
    card = k.held.cards.get(room_id)
    if card is None:
        k.rooms.pop(room_id, None)
        k.lines.pop(room_id, None)
        return None
    hit = k.rooms.get(room_id)
    if hit and hit[0] is card:
        return hit[1]
    revision, room, facts = card
    room = {f: v for f, v in room.items() if f != chatroom.CARD_KEY}
    # A chat that changed changes again: only those keep their lines.
    lines = k.lines.setdefault(room_id, {}) if hit else None
    room["messages"] = _messages(k.held.store.conn, room_id, facts, lines)
    entry = {"id": room["id"], "signature": revision, "room": room}
    k.rooms[room_id] = (card, entry)
    return entry


def _read(what, *, trusted: bool = True):
    """``what(kept)`` on the database as it is now. Raises NotNow."""
    look = _look()          # before the status is read: a change meanwhile empties it
    got = db_lists._settled(trusted and not look.get("trusted"))
    if trusted:
        look["trusted"] = True
    with db_lists._LOCK:
        try:
            return what(_kept(got))
        except Exception as e:      # noqa: BLE001 — any trouble: the files answer
            raise db_lists._failed(e) from e


def _index(k: _Kept) -> list[dict]:
    with db_lists.moment(k.held.store.conn):        # the facts of a room and its messages belong together
        db_lists._refresh(k.held)
        for gone in k.rooms.keys() - k.held.cards.keys():
            del k.rooms[gone]
            k.lines.pop(gone, None)
        return [e for e in [_entry(k, rid) for rid in list(k.held.cards)] if e]


def _one(k: _Kept, room_id: str) -> dict | None:
    h = k.held
    card, hit = h.cards.get(room_id), k.rooms.get(room_id)
    # Nothing written since the cards were read: this one is still the room's.
    if card and hit and hit[0] is card and h.repairs == k.repairs and h.version is not None \
            and h.version == h.store.conn.execute("PRAGMA data_version").fetchone()[0]:
        return chatroom._public(hit[1]["room"])
    with db_lists.moment(k.held.store.conn):
        db_lists._refresh(k.held)
        e = _entry(k, room_id)
    return e and chatroom._public(e["room"])


def _ledger(k: _Kept, room_id: str) -> dict | None:
    """The ledger as points.load gives it; None when the database has none
    that can be read as it is (none, damaged, only the version before it)."""
    conn = k.held.store.conn
    version = conn.execute("PRAGMA data_version").fetchone()[0]
    if version != k.version:
        k.stats = {p: (m, s) for p, m, s in state_db.in_one_step(
            conn, "path, mtime, size", "FROM files WHERE area='points'")}
        k.version = version
    path = f"points/{room_id}.json"
    stat, hit = k.stats.get(path), k.ledgers.get(room_id)
    if stat is None:
        k.ledgers.pop(room_id, None)
        return None
    if hit and hit[0] == stat:
        return hit[1]
    conn.execute("BEGIN")
    try:
        if k.held.store.held_one(path) != stat:     # written since: this one is not kept
            k.version = None
            stat = None
        body = k.held.store.content(path)
    finally:
        conn.execute("COMMIT")
    try:
        d = json.loads(body.decode("utf-8")) if body else None
    except (ValueError, RecursionError):
        d = None
    led = points._clean(d, room_id) if points._valid(d) else None
    held = points._CACHE.get(room_id)
    if held and held[1] == led:     # the hub holds the same one: only read, so one is enough (#497)
        led = held[1]
    k.ledgers[room_id] = (stat, led)
    return led


def _file_ledger(room_id: str) -> dict:
    return points.load(room_id, shared=True) if points.exists(room_id) else {}


# ---------------------------------------------------------------------------
# What attention.py, asks.py and inbox.py ask
# ---------------------------------------------------------------------------

def _answer(from_database, from_files):
    if _mode() == "database" and time.monotonic() >= _PAUSED["until"]:
        try:
            return _read(from_database)
        except NotNow as e:
            _PAUSED["until"] = time.monotonic() + PAUSE_S
            db_lists.fell_back(str(e), KEY)
    return from_files()


def room_index() -> list[dict]:
    """Every room: ``id``, ``signature`` (another one when it changed) and
    ``room``, to read and never change."""
    out = _answer(lambda k: [_as_card(e) for e in _index(k)], chatroom.room_index)
    if COMPARE is not None and _mode() == "side":
        COMPARE.soon()
    return out


def heads() -> dict[str, dict]:
    """The database's rooms by id, for one who needs no message of them;
    empty while the Inbox is not read from it."""
    if _mode() != "database":
        return {}
    return _answer(lambda k: {e["id"]: e for e in _index(k)}, dict)


def _as_card(e: dict) -> dict:
    """The files' index holds a finished task without its messages (a card);
    only one whose folder is missing is still looked at then."""
    r = e["room"]
    if r.get("folderMissing") and r["messages"] and chatroom.archivable(r):
        return {**e, "room": {**r, "messages": []}}
    return e


def room(room_id: str) -> dict | None:
    """One room, to read and never change."""
    return _answer(lambda k: _one(k, room_id), lambda: chatroom.get_room_snapshot(room_id, copy_room=False)[0])


def ledger(room_id: str) -> dict:
    """A chat's points ledger, to read and never change; ``{}`` without one."""
    got = _answer(lambda k: _ledger(k, room_id), lambda: _file_ledger(room_id))
    return _file_ledger(room_id) if got is None else got


# ---------------------------------------------------------------------------
# Side by side
# ---------------------------------------------------------------------------

class Compare(db_lists.Compare):
    """What waits for the person in each chat, worked out from the files' room
    and from the database's, and the chat's ledger from both. ``answers(room)``
    works it out from the room alone: what the Inbox keeps between two builds
    would answer for both ways."""

    key = KEY
    log_name = LOG_NAME

    def __init__(self, answers, tell):
        super().__init__(None, None, tell)
        self.answers = answers

    def _look(self) -> tuple[list[dict], int]:
        revs: dict[str, str] = {}
        ours = {r["id"]: r for r in chatroom.list_rooms(copy_rooms=False, revisions=revs)}
        held = {e["id"]: e for e in _read(_index, trusted=False)}
        for gone in [k for k in self.equal if k.split()[0] not in ours]:
            self.equal.pop(gone)
        found, compared = [], 0
        for rid in ours.keys() | held.keys():
            rev, e = revs.get(rid), held.get(rid)
            if rid not in ours or e is None or e["signature"] != rev:
                found.append({"what": "chat", "room": rid, "revision": rev or e["signature"], "field": "(revision)",
                              "files": rev or "(none)", "database": e["signature"] if e else "(none)"})
                continue
            if self.equal.get(rid) != rev:
                room = ours[rid]
                if room.get(chatroom.CARD_KEY) is not None:     # finished: its messages are not in memory
                    room = chatroom.get_room(rid, copy_room=False)
                    if room is None or chatroom.room_revision(rid) != rev:
                        continue                                # changed just now: the next look
                compared += 1
                if d := db_lists.first_difference(self.answers(room), self.answers(e["room"])):
                    found.append({"what": "chat", "room": rid, "revision": rev,
                                  "field": d[0], "files": d[1], "database": d[2]})
                else:
                    self.equal[rid] = rev
            if d := self._ledger_differs(rid):
                found.append(d)
        return found, compared

    def _ledger_differs(self, rid: str) -> dict | None:
        stat = str(state_db._stat(points._path(rid)))
        if self.equal.get(rid + " points") == stat:
            return None
        theirs = _read(lambda k: _ledger(k, rid), trusted=False)
        if theirs is not None:
            d = db_lists.first_difference(_file_ledger(rid), theirs)
        else:       # the files answer for it, whatever is chosen; a sound file the database lacks is a difference
            d = ("(ledger)", "there", "(none)") if points._read_file(points._path(rid)) is not None else None
        if d is None:
            self.equal[rid + " points"] = stat
            return None
        return {"what": "points of", "room": rid, "revision": stat, "field": d[0], "files": d[1], "database": d[2]}

    def _first(self, d: dict, folder) -> str:
        return (f"Reading the Inbox side by side found a first difference: {d['what']} `{d['room']}`, `{d['field']}`: "
                f"the files say {d['files']}, the database {d['database']}. The files are what is shown. "
                f"All differences are in {folder / LOG_NAME}; later ones are only counted in Settings.")

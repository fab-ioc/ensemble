"""A chat's messages and threads read from the database (#496, P547 step 11).

``db_lists.py`` (#494) reads the lists from there; this module does the same
for one chat, under a setting of its own (``readChatsFrom``: files, side by
side, database):

* :func:`messages` gives a chat's messages as :class:`Messages`: they look
  like the list the hub had, and only what is asked for (a page, one message,
  the cards) is read, by a row's place in the chat or by its id.
* :func:`record` gives a file of the chat's threads (their record, the points'
  ledger) as the database holds it.
* :class:`Compare` is side by side for chats.

An answer is taken from here only when it is that of the files this moment:
the room file and its log have the time and size their rows were read from,
and the count is the hub's. Anything else raises :class:`NotNow` and the files
answer. Changes to a chat always read the files.
"""
from __future__ import annotations

import collections.abc
import contextlib
import json
import sqlite3
import threading
from pathlib import Path

import chatroom
import db_lists
import points
import state_db
import threads
from db_lists import NotNow

KEY = "chats"
LOG_NAME = "chats-differences.jsonl"
CHUNK = 200                 # rows read at a time by one who goes through a chat
KEEP_OPEN = 4               # connections kept for the next request

# What may hold the rows asked for: SQL that leaves the rest of a chat unread.
# The hub writes a message with json.dumps, so a quoted word followed by a
# colon is a key (in a text the quotes are escaped).
CARDS = """instr(body, '"asks":')"""
NOTICES = "kind='notice'"
SAID = "kind='pomsg'"


class Moved(NotNow):
    """The chat was saved while it was looked at: worth another try."""


# ---------------------------------------------------------------------------
# Connections: several pages read at once, each on its own
# ---------------------------------------------------------------------------

_LOCK = threading.Lock()
_FREE: list[tuple[object, state_db.Store]] = []     # (the writer whose database it is, the connection)
_ROUND = 0                                          # counts close(): one lent out then is not kept


def close() -> None:
    """Let go of the database (a test's end, the hub's)."""
    global _ROUND
    with _LOCK:
        _ROUND += 1
        free, _FREE[:] = list(_FREE), []
    for _w, store in free:
        store.close()


@contextlib.contextmanager
def _reading(writer, folder: Path):
    """A connection of that writer's database, on one moment of it."""
    store, stale = None, []
    with _LOCK:
        turn = _ROUND
        while _FREE and store is None:
            w, s = _FREE.pop()
            if w is writer:
                store = s
            else:
                stale.append(s)
    for s in stale:
        s.close()
    good = False
    try:
        if state_db._WRITER is not writer:
            raise NotNow("the database is not being written")
        if store is None:
            store = state_db.Store(Path(folder) / state_db.DB_NAME, read_only=True)
        store.conn.execute("BEGIN")
        try:
            yield store
        finally:
            store.conn.execute("COMMIT")
        good = True
    except NotNow:
        good = store is not None and not store.conn.in_transaction
        raise
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as e:
        raise NotNow(f"the database was not read ({type(e).__name__}: {e})") from e
    finally:
        if store is not None:
            with _LOCK:
                keep = good and turn == _ROUND and len(_FREE) < KEEP_OPEN
                if keep:
                    _FREE.append((writer, store))
            if not keep:
                store.close()


# ---------------------------------------------------------------------------
# A chat's messages
# ---------------------------------------------------------------------------

class Messages(collections.abc.Sequence):
    """A chat's messages as they were when it was opened, oldest first, read
    as they are asked for. A message's place in the chat is its row's ``seq``;
    messages are only added, so the rows stay this chat's while its last one
    is where it was. When it is not (a message was taken back), or the
    database cannot be read any more, ``files()`` gives them all instead: one
    who holds this never sees an error."""

    def __init__(self, room_id: str, got: tuple, total: int, last: str, files):
        self.room_id, self.total = room_id, total
        self._got, self._last, self._files = got, last, files
        self._all: list[dict] | None = None

    def _rows(self, where: str = "", args: tuple = (), tail: str = "ORDER BY seq") -> list[dict] | None:
        """The messages ``where`` finds; None when the files gave them all."""
        if self._all is None:
            try:
                with _reading(*self._got) as store:
                    at = store.conn.execute("SELECT id FROM messages WHERE chat=? AND seq=?",
                                            (self.room_id, self.total - 1)).fetchone()
                    if self.total and (at is None or at[0] != self._last):
                        raise NotNow("messages of the chat were taken back while it was read")
                    return [json.loads(b) for b, in store.conn.execute(
                        f"SELECT body FROM messages WHERE chat=? AND seq<? {where and 'AND (' + where + ')'} {tail}",
                        (self.room_id, self.total, *args))]
            except NotNow as e:
                db_lists.fell_back(str(e), KEY)
                self._all = list(self._files())[:self.total]
        return None

    def __len__(self) -> int:
        return self.total

    def __getitem__(self, i):
        if isinstance(i, slice):
            start, stop, step = i.indices(self.total)
            if step != 1:
                return list(self)[i]
            if start >= stop:
                return []
            got = self._rows("seq>=? AND seq<?", (start, stop))
            return self._all[start:stop] if got is None else got
        at = i + self.total if i < 0 else i
        if not 0 <= at < self.total:
            raise IndexError(i)
        return self[at:at + 1][0]

    def __iter__(self):
        got = []
        for start in range(0, self.total, CHUNK):
            if self._all is not None:
                yield from self._all[start:]
                return
            page = self[start:start + CHUNK]
            got += page
            yield from page
        if self._all is None:
            self._all = got             # gone through once: kept for the rest of the request

    def __reversed__(self):
        size, end = 20, self.total      # most look for something near the end
        while end > 0:
            start = max(0, end - size)
            yield from reversed(self[start:end])
            end, size = start, CHUNK

    def index_of(self, mid: str, below: int | None = None) -> int | None:
        """The place of a message, None when it is not in the chat (or not
        above ``below``)."""
        below = self.total if below is None else below
        if self._all is None:
            try:
                with _reading(*self._got) as store:
                    # A few rows at most hold an id, so the index gives them all.
                    at = [s for s, b in store.conn.execute(
                        "SELECT seq, body FROM messages WHERE chat=? AND id=?", (self.room_id, mid))
                        if s < below and json.loads(b).get("id") == mid]
                    return min(at, default=None)
            except NotNow as e:
                db_lists.fell_back(str(e), KEY)
                self._all = list(self._files())[:self.total]
        return next((i for i, m in enumerate(self._all[:below]) if m.get("id") == mid), None)

    def where(self, keep, among: str, args: tuple = ()) -> list[dict]:
        """The messages ``keep`` says yes to, looked for only ``among`` the
        rows this SQL finds."""
        got = self._rows(among, args)
        return [m for m in (self._all if got is None else got) if keep(m)]


def messages(room_id: str, revision: str, count: int, files, *, trusted: bool = True) -> Messages:
    """The chat's messages, when the database holds it as the hub does:
    ``revision`` is the room's (chatroom.room_revision), ``count`` how many
    messages it has there. ``files()`` gives the messages from the files, for
    :class:`Messages`. Raises NotNow."""
    got = db_lists._settled(trusted)
    head, log = (p.format(room_id) for p in state_db.FILES["chat"])
    with _reading(*got) as store:
        conn = store.conn
        st = store.held_one(head)
        if st is None or f":{revision}".endswith(f":{st[1]}:{st[0]}") is False:
            raise Moved("the chat was just saved")
        if store.held_one(log) != state_db._stat(Path(got[1]) / log):
            raise Moved("the chat's messages were just saved")
        if conn.execute("SELECT 1 FROM files WHERE path IN (?, ?) AND raw IS NOT NULL", (head, log)).fetchone() \
                or conn.execute("SELECT 1 FROM messages WHERE chat=? AND id IS NULL LIMIT 1", (room_id,)).fetchone():
            raise NotNow("a line of the chat's messages is damaged")
        seq, last = conn.execute("SELECT seq, id FROM messages WHERE chat=? ORDER BY seq DESC LIMIT 1",
                                 (room_id,)).fetchone() or (-1, "")
    if seq + 1 != count:
        raise Moved(f"the database has {seq + 1} messages of the chat, the hub {count}")
    return Messages(room_id, got, count, last, files)


# ---------------------------------------------------------------------------
# What its threads are made of, beside its messages
# ---------------------------------------------------------------------------

def record(area: str, room_id: str, *, trusted: bool = True) -> dict | None:
    """The chat's ``threads`` record or ``points`` ledger as the database holds
    it, None when there is none. Raises NotNow when it is not the file's."""
    path = state_db.FILES[area][0].format(room_id)
    got = db_lists._settled(trusted)
    with _reading(*got) as store:
        held = store.held_one(path)
        if held != state_db._stat(Path(got[1]) / path):
            raise Moved(f"the chat's {area} were just saved")
        if held is None:
            return None
        d = json.loads(store.content(path).decode("utf-8"))
    if not isinstance(d, dict):
        raise NotNow(f"the chat's {area} file is damaged")
    return d


def thread_records(room_id: str, *, trusted: bool = True) -> tuple[dict, dict]:
    """(ledger, threads' record) as points.load and threads.load_side give
    them. Raises NotNow, also where those would mend a file."""
    led, side = record("points", room_id, trusted=trusted), record("threads", room_id, trusted=trusted)
    if led is None or not points._valid(led):
        raise NotNow("the chat's ledger is missing or damaged")
    return points._clean(led, room_id), threads.clean_side(side)


# ---------------------------------------------------------------------------
# Side by side
# ---------------------------------------------------------------------------

class Compare(db_lists.Compare):
    """The files' chats against the database's: every message, and what the
    threads are made of. ``soon(room id)`` compares a chat that was just
    shown, ``now()`` all of them (before a switch)."""

    key = KEY
    log_name = LOG_NAME

    def __init__(self, tell):
        super().__init__(None, None, tell)
        self.want: set[str] = set()
        self.upto: dict[str, tuple[int, str]] = {}      # room id -> (messages found the same, the last one's id)

    def soon(self, room_id: str = "") -> None:
        if room_id:
            self.want.add(room_id)
        super().soon()

    def now(self) -> list[dict]:
        with self.lock:
            self.equal.clear()
            self.upto.clear()
            self.want.update(r["id"] for r in chatroom.list_rooms(copy_rooms=False))
            return self._once()

    def _once(self) -> list[dict]:
        self.looking = set()
        while self.want:
            self.looking.add(self.want.pop())
        return super()._once()

    def _look(self) -> tuple[list[dict], int]:
        db_lists._settled(False)            # nothing to compare with: said once, not per chat
        found, compared = [], 0
        for rid in sorted(self.looking):
            for look in (self._chat, self._records):
                try:
                    d = look(rid)
                except Moved as e:
                    d = {"what": "chat", "room": rid, "revision": chatroom.room_revision(rid), "field": "(saved)",
                         "files": "as shown", "database": str(e)}
                except NotNow:
                    continue                # the files would answer for it
                if d is None:
                    continue                # seen before, or gone
                compared += look == self._chat
                if d:
                    found.append(d)
        return found, compared

    def _chat(self, rid: str) -> dict | None:
        """What differs in a chat's messages; {} when nothing, None when it
        was compared as it is."""
        room, rev = chatroom.get_room_snapshot(rid)
        if room is None or self.equal.get(rid) == rev:
            return None
        ours = room.get("messages") or []
        held = messages(rid, rev, len(ours), lambda: [], trusted=False)
        n, last = self.upto.get(rid, (0, ""))
        if not (0 < n <= len(ours) and ours[n - 1].get("id") == last):
            n = 0
        for start in range(n, len(ours), CHUNK):
            theirs = held[start:start + CHUNK]
            if held._all is not None:
                raise Moved("messages were taken back meanwhile")
            if d := db_lists.first_difference(ours[start:start + CHUNK], theirs):
                at = d[0].split("]")[0].strip("[")
                mid = ours[start + int(at)].get("id") if at.isdigit() else ""
                return {"what": "chat", "room": rid, "revision": rev, "field": f"message {mid}{d[0].partition(']')[2]}",
                        "files": d[1], "database": d[2]}
        self.equal[rid] = rev
        if ours:
            self.upto[rid] = (len(ours), ours[-1].get("id"))
        return {}

    def _records(self, rid: str) -> dict | None:
        """What differs in the record and the ledger of a chat with threads."""
        if not threads.is_threaded(rid):
            return None
        sig = f"{threads._led_sig(rid)} {threads._side_sig(rid)}"
        if self.equal.get(rid + " threads") == sig:
            return None
        led, side = thread_records(rid, trusted=False)
        d = db_lists.first_difference({"points": points.load(rid), "threads": threads.load_side(rid)},
                                      {"points": led, "threads": side})
        if d:
            return {"what": "chat", "room": rid, "revision": sig, "field": d[0], "files": d[1], "database": d[2]}
        self.equal[rid + " threads"] = sig
        return {}

    def _first(self, d: dict, folder: Path) -> str:
        return (f"Reading the chats side by side found a first difference: chat `{d['room']}`, `{d['field']}`: "
                f"the files say {d['files']}, the database {d['database']}. The files are what is shown. "
                f"All differences are in {folder / LOG_NAME}; later ones are only counted in Settings.")

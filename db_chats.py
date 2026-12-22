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
from db_lists import NotNow, NotRead

KEY = "chats"
LOG_NAME = "chats-differences.jsonl"
CHUNK = 200                 # rows read at a time by one who goes through a chat
KEEP_OPEN = 4               # connections kept for the next request
KNOWN_MAX = 8               # chats known to be the files', the last ones asked for
KNOWN_ASKED = 8             # what was picked out of one: this many answers,
KNOWN_ROWS = 400            # none longer than this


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
        _KNOWN.clear()
    for _w, store in free:
        store.close()


state_db.LET_GO.append(close)


@contextlib.contextmanager
def _reading(writer, folder: Path, moment: bool = True):
    """A connection of that writer's database, on one moment of it; without
    ``moment`` each statement is of its own: enough for one who runs one."""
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
        if moment:
            store.conn.execute("BEGIN")
        try:
            yield store
        finally:
            if moment:
                store.conn.execute("COMMIT")
        good = True
    except NotNow:
        good = store is not None and not store.conn.in_transaction
        raise
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as e:
        raise db_lists.unread(e) from e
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

class _Known:
    """A chat found the same as its files, and the rows picked out of it since
    (``where``). Good while ``key`` is what there is now: the same database,
    no repair since, the room's revision, the log's time and size, the hub's
    count. A page asks for its chat every 2 s: with nothing new in it, SQLite
    is not asked again (each step there waits for Python's lock, up to 5 ms
    beside a busy thread)."""

    __slots__ = ("key", "last", "rows")

    def __init__(self, key: tuple, last: str):
        self.key, self.last = key, last
        self.rows: dict[tuple, list[dict]] = {}

    def keep(self, asked: tuple, rows: list[dict]) -> None:
        if len(rows) <= KNOWN_ROWS:
            with _LOCK:
                while len(self.rows) >= KNOWN_ASKED:
                    del self.rows[next(iter(self.rows))]
                self.rows[asked] = rows


_KNOWN: dict[str, _Known] = {}      # room id -> as last found, the longest not asked for first

LAST = "(SELECT id FROM messages WHERE chat=? AND seq=?)"     # of the last message, as it is where it was


class Messages(collections.abc.Sequence):
    """A chat's messages as they were when it was opened, oldest first, read
    as they are asked for. A message's place in the chat is its row's ``seq``;
    messages are only added, so the rows stay this chat's while its last one
    is where it was. When it is not (a message was taken back), or the
    database cannot be read any more, ``files()`` gives them all from then
    on, and this is that list, its length too. A place found before that may
    be another message's after it: who looks for one and then reads by it does
    both in one :meth:`moment`."""

    def __init__(self, room_id: str, got: tuple, total: int, last: str, files, known: _Known | None = None):
        self.room_id, self.total, self._known = room_id, total, known
        self._got, self._last, self._files = got, last, files
        self._all: list[dict] | None = None
        self._why: Exception | None = None              # why the files gave them
        self._mine = threading.local()      # .store inside a moment(): what this thread reads from (a build may share the list)

    @property
    def _store(self) -> state_db.Store | None:
        return getattr(self._mine, "store", None)

    def _check(self, store) -> None:
        self._same(store.conn.execute(f"SELECT {LAST}", (self.room_id, self.total - 1)).fetchone()[0])

    def _same(self, last: str | None) -> None:
        if self.total and last != self._last:
            raise Moved("messages of the chat were taken back while it was read")

    def _from_files(self, why: Exception) -> None:
        db_lists.fell_back(str(why), KEY)
        self._why = why
        self._all = list(self._files())[:self.total]
        self.total = len(self._all)

    @contextlib.contextmanager
    def moment(self):
        """What is read inside is of one and the same moment of the chat. Only
        a database error halfway breaks that: the files answer from there on,
        and a message taken back in those milliseconds moves a place by one."""
        if self._all is not None or self._store is not None:
            yield
            return
        reading = _reading(*self._got)
        try:
            store = reading.__enter__()
        except NotNow as e:
            self._from_files(e)
            yield
            return
        try:
            try:
                self._check(store)
                self._mine.store = store
            except (NotNow, sqlite3.Error) as e:
                self._from_files(e)
            yield
        finally:
            self._mine.store = None
            with contextlib.suppress(NotNow):       # what was read stays good
                reading.__exit__(None, None, None)

    def _ask(self, read):
        """``read(store)``; None when the files gave the messages (``_all``).
        It runs one statement and looks at the last message's id in it
        (:meth:`_same`): a moment and a check of its own are three more steps."""
        if self._all is None:
            try:
                if self._store is not None:
                    return read(self._store)
                with _reading(*self._got, moment=False) as store:
                    return read(store)
            except (NotNow, sqlite3.Error, ValueError) as e:
                self._from_files(e)
        return None

    def _rows(self, where: str, args: tuple = ()) -> list[dict] | None:
        """The messages ``where`` finds, in their order; None when the files
        gave them all. SQLite hands them over in one step: Python's lock is
        let go and waited for at each, up to 5 ms beside a busy thread, and
        280 rows one by one took a second there. A line of the log holds no
        line break."""
        def read(store):
            bodies, last = store.conn.execute(
                f"SELECT (SELECT group_concat(body, char(10)) FROM (SELECT body FROM messages"
                f" WHERE chat=? AND seq<? AND ({where}) ORDER BY seq)), {LAST}",
                (self.room_id, self.total, *args, self.room_id, self.total - 1)).fetchone()
            self._same(last)
            return [json.loads(b) for b in (bodies or "").split("\n") if b]
        return self._ask(read)

    def __len__(self) -> int:
        return self.total

    def __getitem__(self, i):
        if self._all is not None:
            return self._all[i]
        if isinstance(i, slice):
            start, stop, step = i.indices(self.total)
            if step != 1:
                return list(self)[i]
            if start >= stop:
                return []
            got = self._rows("seq>=? AND seq<?", (start, stop))
            return self._all[i] if got is None else got
        at = i + self.total if i < 0 else i
        if not 0 <= at < self.total:
            raise IndexError(i)
        got = self._rows("seq=?", (at,))
        return self._all[i] if got is None else got[0]

    def _next(self, last: dict | None, start: int) -> int:
        """Where one who goes through the chat goes on in the files' list:
        after ``last``, the message at ``start - 1`` before."""
        if last is None:
            return 0
        at = chatroom.message_index(self._all, last.get("id"))
        return max(0, start - 1) if at is None else at + 1      # it is the one taken back

    def __iter__(self):
        got: list[dict] = []
        for start in range(0, self.total, CHUNK):
            page = self._rows("seq>=? AND seq<?", (start, start + CHUNK)) if self._all is None else None
            if page is None:
                yield from self._all[self._next(got[-1] if got else None, start):]
                return
            got += page
            yield from page
        if self._all is None:
            self._all = got             # gone through once: kept for the rest of the request

    def __reversed__(self):
        size, end, last = 20, self.total, None      # most look for something near the end
        while end > 0:
            start = max(0, end - size)
            page = self._rows("seq>=? AND seq<?", (start, end)) if self._all is None else None
            if page is None:
                at = len(self._all) if last is None else chatroom.message_index(self._all, last.get("id"))
                yield from reversed(self._all[:end if at is None else at])
                return
            yield from reversed(page)
            end, size, last = start, CHUNK, page[0]

    def index_of(self, mid: str, below: int | None = None) -> int | None:
        """The place of a message, None when it is not in the chat (or not
        above ``below``)."""
        def read(store):
            # A few rows at most hold an id, so the index gives them all.
            found, last = store.conn.execute(
                f"SELECT (SELECT json_group_array(json_array(seq, body)) FROM messages WHERE chat=? AND id=?), {LAST}",
                (self.room_id, mid, self.room_id, self.total - 1)).fetchone()
            self._same(last)
            return [seq for seq, b in json.loads(found)
                    if seq < (self.total if below is None else below) and json.loads(b).get("id") == mid]
        got = self._ask(read)
        return chatroom.message_index(self._all, mid, below) if got is None else min(got, default=None)

    def where(self, keep, among: str, args: tuple = (), below: int | None = None) -> list[dict]:
        """The messages ``keep`` says yes to, of the first ``below``, looked
        for only ``among`` the rows this SQL finds."""
        asked = (among, args, below)
        got = self._known.rows.get(asked) if self._known and self._all is None else None
        if got is None:
            got = self._rows(among, args) if below is None else self._rows(f"seq<? AND ({among})", (below, *args))
            if got is not None and self._known:
                self._known.keep(asked, got)
        return [m for m in (self._all[:below] if got is None else got) if keep(m)]


def messages(room_id: str, revision: str, count: int, files, *, trusted: bool = True) -> Messages:
    """The chat's messages, when the database holds it as the hub does:
    ``revision`` is the room's (chatroom.room_revision), ``count`` how many
    messages it has there. ``files()`` gives the messages from the files, for
    :class:`Messages`. Raises NotNow."""
    log = state_db.FILES["chat"][1].format(room_id)
    whose = db_lists.asked(trusted)         # (writer, repairs)
    got = (whose[0], whose[0].dir)
    try:
        on_disk = state_db._stat(Path(got[1]) / log)
    except OSError as e:
        raise NotNow(f"the chat's messages file was not looked at ({type(e).__name__}: {e})") from e
    key = (*whose, revision, on_disk, count)
    with _LOCK:
        known = _KNOWN.get(room_id)
        if known is not None and known.key == key:
            _KNOWN[room_id] = _KNOWN.pop(room_id)
            return Messages(room_id, got, count, known.last, files, known)
    try:
        last = _found(room_id, got, revision, on_disk, count)
    except Moved:                           # what was saved may be on its way there
        got = db_lists._settled(trusted)
        last = _found(room_id, got, revision, on_disk, count)
    known = _Known(key, last)
    with _LOCK:
        _KNOWN.pop(room_id, None)
        while len(_KNOWN) >= KNOWN_MAX:
            del _KNOWN[next(iter(_KNOWN))]
        _KNOWN[room_id] = known
    return Messages(room_id, got, count, last, files, known)


def _found(room_id: str, got: tuple, revision: str, on_disk: tuple | None, count: int) -> str:
    """The id of the chat's last message, when its rows are of those files
    and as many as the hub has. Raises NotNow."""
    head, log = (p.format(room_id) for p in state_db.FILES["chat"])
    with _reading(*got, moment=False) as store:
        # One statement, for the reason in Messages._rows.
        mtime, size, log_mtime, log_size, damaged, seq, last = store.conn.execute(
            """SELECT h.mtime, h.size, l.mtime, l.size,
                      h.raw IS NOT NULL OR l.raw IS NOT NULL
                          OR EXISTS (SELECT 1 FROM messages WHERE chat=? AND id IS NULL),
                      m.seq, m.id
               FROM (SELECT 1) LEFT JOIN files h ON h.path=? LEFT JOIN files l ON l.path=?
                    LEFT JOIN messages m ON m.chat=? AND m.seq=(SELECT max(seq) FROM messages WHERE chat=?)""",
            (room_id, head, log, room_id, room_id)).fetchone()
    if mtime is None or not f":{revision}".endswith(f":{size}:{mtime}"):
        raise Moved("the chat was just saved")
    if (None if log_mtime is None else (log_mtime, log_size)) != on_disk:
        raise Moved("the chat's messages were just saved")
    if damaged:
        raise NotNow("a line of the chat's messages is damaged")
    if seq is None:
        seq, last = -1, ""
    if seq + 1 != count:
        raise Moved(f"the database has {seq + 1} messages of the chat, the hub {count}")
    return last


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
        self.passed: set[str] = set()                   # chats the last look could not compare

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
        try:
            return super()._once()
        except NotNow:
            self.want |= self.looking       # nothing to compare with now: the next time
            raise

    def not_compared(self) -> int:
        """How many chats the last look passed over; the files answer for them."""
        return len(self.passed)

    def _look(self) -> tuple[list[dict], int]:
        db_lists._settled(False)            # nothing to compare with: said once, not per chat
        found, compared = [], 0
        self.passed = set()
        for rid in sorted(self.looking):
            for look in (self._chat, self._records):
                try:
                    d = look(rid)
                except Moved as e:
                    d = {"what": "chat", "room": rid, "revision": chatroom.room_revision(rid), "field": "(saved)",
                         "files": "as shown", "database": str(e)}
                except NotRead:
                    raise                   # the database's own trouble: said, or the count would look clean
                except NotNow:
                    self.passed.add(rid)    # the files would answer for it
                    continue
                if d is None:
                    continue                # seen before, or gone
                compared += look == self._chat
                if d:
                    found.append(d)
        return found, compared

    def _chat(self, rid: str) -> dict | None:
        """What differs in a chat's messages; {} when nothing, None when it
        was compared as it is."""
        rev = chatroom.room_revision(rid)
        if rev and self.equal.get(rid) == rev:
            return None
        room = chatroom.get_room(rid, copy_room=False)      # its messages are read with the index lock free
        if room is None:
            return None
        if chatroom.room_revision(rid) != rev:
            raise Moved("the chat was just saved")
        ours = room.get("messages") or []
        held = messages(rid, rev, len(ours), lambda: [], trusted=False)
        n, last = self.upto.get(rid, (0, ""))
        if not (0 < n <= len(ours) and ours[n - 1].get("id") == last):
            n = 0
        for start in range(n, len(ours), CHUNK):
            theirs = held[start:start + CHUNK]
            if held._all is not None:
                raise held._why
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

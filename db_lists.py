"""The task and project lists read from the database (#494, P547 step 9).

``state_db.py`` writes what the hub's files hold to a database beside them.
This module gives the lists their rooms and their project files from there,
the way ``readListsFrom`` in the settings says (the hub moves it to the
database by itself, :func:`step_by_itself`):

* **files**: as ever; nothing here runs.
* **side by side**: the files answer. A thread compares them with what the
  database would have answered (:class:`Compare`), and every difference is
  logged once and told to the PO the first time.
* **database**: the database answers, while it is written and its last check
  found it the same as the files (``state_db.may_read``); any other moment
  (:class:`NotNow`) that one answer comes from the files.

A task is given as a card (``chatroom.CARD_KEY``): its record without its
messages, with the facts the lists show of them (``list_facts.py``). Changes
to a room or a project always read the files. ``docs/database.md`` says more.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import NamedTuple

import app_version
import chatroom
import copies
import list_facts
import state_db

MODES = ("files", "side", "database")
SETTLE_S = 1.0              # a list waits this long at most for the saves before it
COMPARE_EVERY_S = 5.0
COMPARE_TRIES = 3           # what differs is looked at again: it may be moving
LOG_NAME = "lists-differences.jsonl"
LOG_LINES = 2000            # the log keeps this many at most, the newest
STATUS_EVERY_S = 600.0      # the compared count goes to the status file this often
SAY_EVERY_S = 60.0
REFUSED_S = 86400.0         # the page says this long why the database was refused
ROUNDTRIP_S = 900.0
TRY_AGAIN_S = 3600.0        # the hub's own next try after a refusal; twice as long after each one
TRY_AGAIN_MOST_S = 12 * 3600.0
UNCHECKED = "the last check of the database found differences, or none was made yet"
_SECRET = re.compile(r"token|secret|password|api_?key", re.I)


class NotNow(Exception):
    """The database cannot answer this time; the text says why."""


class NotRead(NotNow):
    """It should have answered, and reading it failed: a damaged or missing row, an error of sqlite."""


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

_LOCK = threading.RLock()       # one reader at a time: one connection, one set of cards


class Facts(NamedTuple):
    """What the database holds of a room's messages (state_db.FACTS)."""

    state: dict
    logged: bool        # its messages are rows of the database
    inline: list        # and these are in the room file, after them


class _Held:
    """The open connection and the rooms read so far."""

    def __init__(self, writer, state_dir: Path):
        self.writer, self.dir = writer, Path(state_dir)
        self.store = state_db.Store(self.dir / state_db.DB_NAME, read_only=True)
        self.version = None                                     # PRAGMA data_version of the cards
        self.repairs = state_db.repairs()                       # when they were read
        self.stats: dict[str, tuple] = {}                       # room id -> (stat of its file, of its log)
        self.cards: dict[str, tuple[str, dict, Facts]] = {}     # room id -> (revision, card, its facts)


_HELD: _Held | None = None


def close() -> None:
    """Let go of the database (a test's end, the hub's)."""
    global _HELD
    with _LOCK:
        h, _HELD = _HELD, None
        if h:
            h.store.close()


state_db.LET_GO.append(close)


def asked(trusted: bool = True) -> tuple:
    """Which database would answer now: its writer, and how often a check put
    it right. What was read from another one is not its answer. Raises NotNow
    when none may be read (``trusted`` as in :func:`_settled`)."""
    w, repairs = state_db._WRITER, state_db.repairs()
    if w is None or not w.ready:
        raise NotNow("the database is not being written")
    if trusted and not state_db.may_read():
        raise NotNow(UNCHECKED)
    return w, repairs


def _settled(trusted: bool) -> tuple:
    """The writer and its folder, everything saved so far in the database.
    ``trusted``: only while its last check found no difference. Called without
    _LOCK: those who wait for a busy writer wait together, not in a row."""
    got = state_db.reader(SETTLE_S)
    if got is None:
        raise NotNow("the database is not being written, or was not up to date in time")
    if trusted and not state_db.may_read():
        raise NotNow(UNCHECKED)
    return got


def _held(got: tuple) -> _Held:
    """The reader of that database. Under _LOCK."""
    global _HELD
    if state_db._WRITER is not got[0]:      # ended since: its database is not opened again
        raise NotNow("the database is not being written")
    if _HELD is None or _HELD.writer is not got[0]:
        close()
        _HELD = _Held(*got)
    return _HELD


def _failed(e: Exception) -> NotNow:
    """Whatever stopped a reading, the files answer. Rows that are not what
    the hub wrote leave the database open: what was read of the others stays."""
    if isinstance(e, NotNow):
        return e
    if isinstance(e, (sqlite3.Error, OSError, RuntimeError)):
        close()
    return unread(e)


def unread(e: Exception) -> NotNow:
    """What an error met while reading is to those who compare."""
    if isinstance(e, sqlite3.OperationalError) and "is locked" in str(e):
        return NotNow(f"the database is busy ({e})")        # it passes: no difference to log or to tell
    return NotRead(f"the database was not read ({type(e).__name__}: {e})")


def _card(store, room_id: str, stat: tuple[int, int], logged: bool) -> tuple[str, dict, Facts] | None:
    """A room as chatroom._read and _make_card give it, with its revision as
    chatroom._entry writes it and the facts of its messages; None where chatroom has no room to give."""
    row = store.conn.execute("SELECT head FROM chats WHERE id=?", (room_id,)).fetchone()
    try:
        room = json.loads(row[0].removeprefix("\ufeff")) if row else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(room, dict) or not room.get("id"):
        return None
    inline = room.pop("messages", None)
    if isinstance(room.get("messageLog"), dict):
        state = None
        if logged:
            state = store.facts_of(room_id)
            if state is None:
                raise NotRead(f"what the lists say from the messages of {room_id} is not in the database")
        elif chatroom._logged_count(room) > 0:
            return None                     # its log is missing: the room is not read
        if isinstance(inline, list):        # an older hub wrote them beside the log
            ids = {i for i, in state_db.in_one_step(
                store.conn, "id", "FROM messages WHERE chat=?", (room_id,))} if logged else set()
            inline = [m for m in inline if isinstance(m, dict) and m.get("id") not in ids]
        else:
            inline = []
        state = state_db.FACTS[1](state, inline)
    else:
        inline = inline if isinstance(inline, list) else []
        logged, state = False, state_db.FACTS[1](None, inline)
    room.pop("messageLog", None)
    room = chatroom.held_once(room)
    signature = f"{stat[1]}:{stat[0]}"
    revision = f'{room["_revision"]}:{signature}' if room.get("_revision") else signature
    room[chatroom.CARD_KEY] = list_facts.facts(state, room)
    return revision, room, Facts(state, logged, inline)


@contextlib.contextmanager
def moment(conn):
    """One moment of the database for all that is read inside."""
    conn.execute("BEGIN")
    try:
        conn.execute("SELECT 1 FROM files LIMIT 1").fetchone()      # it is this one from here
        yield
    finally:
        if conn.in_transaction:
            conn.execute("COMMIT")


def _refresh(h: _Held) -> None:
    """Read the rooms whose file or log changed since the last time; all of
    them after a check put the database right. Inside a :func:`moment`."""
    conn = h.store.conn
    repairs = state_db.repairs()            # before the rows: a later one is seen next time
    if repairs != h.repairs:
        h.repairs, h.version = repairs, None
        h.stats.clear()
        h.cards.clear()
    version = conn.execute("PRAGMA data_version").fetchone()[0]
    if version == h.version:
        return
    stats: dict[str, list] = {}
    # After every write to the database, under _LOCK: never row by row.
    for path, room, mtime, size in state_db.in_one_step(conn, "path, room, mtime, size", "FROM files WHERE area='chat'"):
        stats.setdefault(room, [None, None])[path.endswith(".jsonl")] = (mtime, size)
    for room, (head, log) in stats.items():
        if h.stats.get(room) == (head, log):
            continue
        card = _card(h.store, room, head, log is not None) if head else None
        if card:
            h.cards[room] = card
        else:
            h.cards.pop(room, None)
        h.stats[room] = (head, log)
    for gone in h.stats.keys() - stats.keys():
        h.stats.pop(gone)
        h.cards.pop(gone, None)
    h.version = version


def rooms(revisions: dict | None = None, *, trusted: bool = True) -> list[dict]:
    """Every room as a card, newest first, as chatroom.list_rooms(copy_rooms=
    False) gives them (read them, never change them). Raises NotNow."""
    got = _settled(trusted)
    with _LOCK:
        try:
            h = _held(got)
            with moment(h.store.conn):
                _refresh(h)
        except Exception as e:      # noqa: BLE001 — any trouble: the files answer
            raise _failed(e) from e
        entries = list(h.cards.values())
    if revisions is not None:
        revisions.update((r["id"], rev) for rev, r, _facts in entries)
    out = [chatroom._public(r) for _rev, r, _facts in entries]
    out.sort(key=lambda r: r.get("updatedAt", 0), reverse=True)
    return out


def project_texts(paths: list[Path], records: tuple[str, ...], *, trusted: bool = True) -> dict[str, bytes]:
    """The bytes of the project.json files at ``paths`` and of the state
    folder's ``records`` (projects.json ...), by path; one that is not there
    is left out. Raises NotNow when they are not the files' of this moment."""
    for attempt in range(2):
        got = _settled(trusted)
        with _LOCK:
            try:
                h = _held(got)
                conn = h.store.conn
                conn.execute("BEGIN")
                try:
                    held = {p: (m, s) for p, m, s in state_db.in_one_step(
                        conn, "path, mtime, size", "FROM project_files")}
                    held.update((r, h.store.held_one(r)) for r in records)
                    want = {str(p): state_db._stat(p) for p in paths}
                    want.update((r, state_db._stat(h.dir / r)) for r in records)
                    if all(held.get(p) == st for p, st in want.items()):
                        out = {p: bytes.fromhex(b) for p, b in state_db.in_one_step(
                            conn, "path, hex(body)", "FROM project_files")}
                        out = {p: out[p] for p in map(str, paths) if p in out}
                        out.update((r, h.store.content(r)) for r in records if want[r])
                        return out
                finally:
                    conn.execute("COMMIT")
            except Exception as e:      # noqa: BLE001 — any trouble: the files answer
                raise _failed(e) from e
        if not attempt:                     # written a moment ago, or by another program
            for r in records:
                if held[r] != want[r]:
                    state_db.note(state_db.area_of(r)[0])
            state_db.note_projects()
    raise NotNow("the project files changed while they were read")


# ---------------------------------------------------------------------------
# Side by side
# ---------------------------------------------------------------------------

def first_difference(files, database, at: str = "") -> tuple[str, str, str] | None:
    """Where two JSON values part: (path, the files' value, the database's),
    short, and never a secret's."""
    if isinstance(files, dict) and isinstance(database, dict):
        for k in sorted(files.keys() | database.keys(), key=str):
            where = f"{at}.{k}" if at else str(k)
            if k not in files or k not in database:
                return (where, _short(where, files[k]) if k in files else "(none)",
                        _short(where, database[k]) if k in database else "(none)")
            if d := first_difference(files[k], database[k], where):
                return d
        return None
    if isinstance(files, list) and isinstance(database, list) and len(files) == len(database):
        for n, (a, b) in enumerate(zip(files, database)):
            if d := first_difference(a, b, f"{at}[{n}]"):
                return d
        return None
    return None if files == database else (at, _short(at, files), _short(at, database))


def _short(at: str, value) -> str:
    if _SECRET.search(at):
        return "(hidden)"
    if isinstance(value, (dict, list)):
        return f"{type(value).__name__} of {len(value)}"
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else text[:79] + "…"


class Compare:
    """The files' lists against the database's. ``from_files(revisions)``
    gives the rooms as the hub lists them today, ``projects(database)`` the
    project list from either side, ``tell(text)`` tells the PO (True when told).
    What else is read from the database has its own (``db_inbox.Compare``,
    ``db_chats.Compare``), with its own ``key`` in the status file and its own log."""

    key = "lists"
    log_name = LOG_NAME

    def __init__(self, from_files, projects, tell):
        self.from_files, self.projects, self.tell = from_files, projects, tell
        self.lock = threading.Lock()
        self.equal: dict[str, str] = {}         # room id -> the revision last found the same
        self.logged: set[tuple] = set()
        self.next = 0.0
        self.saved = 0.0
        self.counts = {"compared": 0, "differences": 0}     # since the status file was written

    def soon(self) -> None:
        """Compare in the background, unless one runs or ran just now."""
        if time.monotonic() < self.next or not self.lock.acquire(blocking=False):
            return

        def run():
            try:
                self._in_background()
            except NotNow:
                pass                            # nothing to compare with now
            except Exception as e:              # noqa: BLE001 — the lists never fail for it
                print(f"[{self.key}] not compared: {e!r}", flush=True)
            finally:
                self.next = time.monotonic() + COMPARE_EVERY_S
                self.lock.release()
        threading.Thread(target=run, name=f"{self.key}-compare", daemon=True).start()

    def _in_background(self) -> None:
        """One comparison. A database that cannot be read, twice, compares
        nothing at all: that counts as a difference, or the count would look clean."""
        for last in (False, True):
            try:
                self._once()
                return
            except NotRead as e:
                if not last:
                    time.sleep(0.3)
                    continue
                d = {"what": "database", "revision": str(e), "field": "(not read)", "files": "read", "database": str(e)}
                if (d["what"], None, d["revision"], d["field"]) not in self.logged:
                    print(f"[{self.key}] not compared: {e}", flush=True)
                    self._record([d])

    def now(self) -> list[dict]:
        """Compare in this thread; the differences found (tests, a switch)."""
        with self.lock:
            return self._once()

    def _once(self) -> list[dict]:
        found: list[dict] = []
        for attempt in range(COMPARE_TRIES):
            if attempt:
                time.sleep(0.3)
            before = {(d["what"], d.get("room"), d.get("revision")) for d in found}
            found, compared = self._look()
            self.counts["compared"] += compared
            if attempt:         # saved between two looks: it is moving, and the next time tells
                found = [d for d in found if (d["what"], d.get("room"), d.get("revision")) in before]
            if not found:
                break
        new = [d for d in found if (d["what"], d.get("room"), d.get("revision"), d["field"]) not in self.logged]
        self._record(new)
        return found

    def not_compared(self) -> int:
        """How many the last look could not compare."""
        return 0

    def _look(self) -> tuple[list[dict], int]:
        """What differs now, and how many tasks and project lists were compared."""
        revs: dict[str, str] = {}
        theirs: dict[str, str] = {}
        ours = {r["id"]: r for r in self.from_files(revs)}
        held = {r["id"]: r for r in rooms(theirs, trusted=False)}
        for gone in self.equal.keys() - ours.keys():
            self.equal.pop(gone)
        found, compared = [], 0
        for rid in ours.keys() | held.keys():
            rev = revs.get(rid)
            if rid not in ours or rid not in held:
                found.append({"what": "task", "room": rid, "revision": rev or theirs.get(rid), "field": "(the task)",
                              "files": "listed" if rid in ours else "not listed",
                              "database": "listed" if rid in held else "not listed"})
                continue
            if theirs[rid] != rev:
                found.append({"what": "task", "room": rid, "revision": rev, "field": "(revision)",
                              "files": rev, "database": theirs[rid]})
                continue
            if self.equal.get(rid) == rev:
                continue
            compared += 1
            if d := self._room_differs(ours[rid], held[rid]):
                found.append({"what": "task", "room": rid, "revision": rev,
                              "field": d[0], "files": d[1], "database": d[2]})
            else:
                self.equal[rid] = rev
        a, b = ({p["id"]: p for p in self.projects(side)} for side in (False, True))
        compared += 1
        if d := first_difference(a, b) or (("(order)", str(list(a)), str(list(b))) if list(a) != list(b) else None):
            found.append({"what": "projects", "field": d[0], "files": d[1], "database": d[2]})
        return found, compared

    def _room_differs(self, ours: dict, held: dict):
        key = chatroom.CARD_KEY
        d = first_difference({k: v for k, v in ours.items() if k not in ("messages", key)},
                             {k: v for k, v in held.items() if k not in ("messages", key)})
        if d:
            return d
        facts = ours.get(key) or list_facts.facts(list_facts.fold(None, ours.get("messages") or []), ours)
        return first_difference(facts, held[key], "from the messages")

    # -- what it found

    def _record(self, new: list[dict]) -> None:
        folder, now = state_db.folder(), time.time()
        if folder is None:
            return                          # switched off: the next look finds them again
        if new:
            _log(folder, [{"at": now, **d} for d in new], self.log_name)
            self.logged.update((d["what"], d.get("room"), d.get("revision"), d["field"]) for d in new)
            self.counts["differences"] += len(new)
        if not new and self.saved and time.monotonic() - self.saved < STATUS_EVERY_S:
            return
        self.saved = time.monotonic()
        told = bool((_lists_status(folder, self.key).get("side") or {}).get("told"))
        if new and not told:
            told = bool(self.tell(self._unread(new[0], folder) if new[0]["what"] == "database"
                                  else self._first(new[0], folder)))
        counts, self.counts = self.counts, dict.fromkeys(self.counts, 0)

        def add(d: dict) -> dict:           # to what stands now: a choice made meanwhile stays
            side = d.get("side") or {"since": now, "compared": 0, "differences": 0}
            return {**d, "side": {**side, "at": now, **({"told": True} if told else {}),
                                  **{k: side.get(k, 0) + n for k, n in counts.items()}}}
        state_db.change_status(folder, self.key, add)

    def _first(self, d: dict, folder: Path) -> str:
        """What the PO is told of the first difference."""
        what = f"task `{d['room']}`" if d["what"] == "task" else "the project list"
        return (f"Reading the task and project lists side by side found a first difference: {what}, `{d['field']}`: "
                f"the files say {d['files']}, the database {d['database']}. The files are what is shown. "
                f"All differences are in {folder / LOG_NAME}; later ones are only counted in Settings.")

    def _unread(self, d: dict, folder: Path) -> str:
        return (f"Reading side by side ({self.key}) could not compare: {d['database']}. The files are what is shown. "
                f"Until it can be read nothing is compared; it is in {folder / self.log_name}.")

    def status(self, folder: Path) -> dict:
        """The counts so far, for the setting's line."""
        side = _lists_status(folder, self.key).get("side") or {}
        return {**side, **{k: side.get(k, 0) + n for k, n in self.counts.items()}}


def _log(folder: Path, lines: list[dict], name: str = LOG_NAME) -> None:
    path = folder / name
    try:
        kept = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        kept = []
    kept = (kept + [json.dumps(d, ensure_ascii=False) for d in lines])[-LOG_LINES:]
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    tmp.replace(path)


def differences_text(folder: Path, name: str = LOG_NAME, of: str = "task and project lists") -> str:
    """The log as a person reads it, newest first: what the page's link opens."""
    try:
        kept = (folder / name).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        kept = []
    out = []
    for raw in reversed(kept):
        try:
            d = json.loads(raw)
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(d["at"]))
            what = f"{d['what']} {d['room']}" if d.get("room") else "database" if d["what"] == "database" else "project list"
            out.append(f"{when}  {what}, {d['field'] or 'all of it'}\n    files:    {d['files']}\n    database: {d['database']}\n")
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            continue                        # a line cut short
    head = f"Differences between the files and the database in the {of}, newest first.\n"
    return head + "\n" + ("\n".join(out) if out else "None.\n")


# ---------------------------------------------------------------------------
# The switch to the database, and how it stands
# ---------------------------------------------------------------------------

_SWITCH_LOCK = copies.Lock("database switch")
_CHECKS = copies.Lock("database switch checks", long=True)     # one switch at a time makes its copy and its checks
# key -> {"step": ..., "id": ...} while the checks before its switch run, in whichever copy of the hub.
_SWITCHING: dict[str, dict] = {}
copies.share("database.switching", _SWITCH_LOCK, _SWITCHING, own=True)
_FELL = {"at": 0.0, "why": "", "said": 0.0, "count": 0}
_FELLS: dict[str, dict] = {}        # the same for what is not the lists, by key


def _fell(key: str) -> dict:
    return _FELL if key == "lists" else _FELLS.setdefault(key, {"at": 0.0, "why": "", "said": 0.0, "count": 0})


def fell_back(why: str, key: str = "lists") -> None:
    """One answer came from the files although the setting says the database."""
    now, f = time.time(), _fell(key)
    f.update(at=now, why=why, count=f["count"] + 1)
    if now - f["said"] >= SAY_EVERY_S:
        f["said"] = now
        print(f"[{key}] read from the files: {why}", flush=True)


def _lists_status(folder: Path, key: str = "lists") -> dict:
    return state_db.read_status(folder).get(key) or {}


def _put_status(folder: Path, key: str = "lists", **fields) -> None:
    state_db.change_status(folder, key,
                           lambda d: {k: v for k, v in {**d, **fields}.items() if v is not None})


def switched(folder: Path, key: str = "lists", status: dict | None = None) -> bool:
    """Whether the checks before the switch were passed on this hub.
    ``status``: the database's status, as the caller has just read it."""
    of = _lists_status(folder, key) if status is None else status.get(key) or {}
    return bool(of.get("switched"))


def refusal(folder: Path) -> str:
    """Why the lists may not be read from the database now, "" when they may."""
    h = state_db.health(folder)
    if h["state"] not in ("on", "checking"):
        return ("Saving to the database stopped." if h["state"] == "stopped" else
                "Not everything is in the database yet." if h["state"] != "off" else
                "Saving to a database as well is off.")
    last = h.get("lastCheck")
    if h["state"] == "checking":
        return "The database is being compared with the files. Try again when that is done."
    if not last or last.get("facts") != state_db.FACTS[0]:
        state_db.check_now()
        return "The database was not compared with the files yet. That runs now; try again when it is done."
    if last["differences"]:
        n = last["differences"]
        nightly = time.localtime(last.get("at") or 0).tm_hour == state_db.CHECK_HOUR
        return (f"The {'nightly' if nightly else 'last'} check found {n} difference{'s' * (n != 1)} "
                "between the database and the files.")
    return "" if state_db.may_read() else "The database was not found the same as the files."


class ChosenOtherwise(Exception):
    """A person set what is read to something else while its switch was under way."""


# (folder, key) -> the refusal that could not be written down (a full disk), so that it holds all the same.
_UNWRITTEN: dict[tuple, dict] = {}


def _put_refused(folder: Path, key: str, why: str) -> None:
    held = _UNWRITTEN.pop((str(folder), key), {})
    tries = max(int(_lists_status(folder, key).get("tries") or 0), held.get("tries", 0)) + 1
    refused = {"at": time.time(), "why": why}
    try:
        _put_status(folder, key, refused=refused, tries=tries, switched=None)
    except Exception as e:                  # noqa: BLE001
        _UNWRITTEN[(str(folder), key)] = {"refused": refused, "tries": tries}
        print(f"[{key}] the refusal was not written down: {e!r}", flush=True)


def step_by_itself(folder: Path, todo: list) -> None:
    """The hub's own switches (docs/database.md), one step at a time: called
    every little while with the (compare, done) of what is still to go to the
    database, in order. Starts the first one's switch when nothing is under way
    and everything is in; after a refusal waits, then has the files compared
    again where that was the reason, and tries again."""
    if not todo or _SWITCHING:
        return
    h = state_db.health(folder)
    if h["state"] != "on":
        return                              # copying, filling, checking; or stopped, which says why itself
    compare, done = todo[0]
    d, last = _lists_status(folder, compare.key), h.get("lastCheck")
    d = {**d, **_UNWRITTEN.get((str(folder), compare.key), {})}
    refused = d.get("refused") or {}
    wait = min(TRY_AGAIN_MOST_S, TRY_AGAIN_S * 2 ** min(10, max(0, int(d.get("tries") or 0) - 1)))
    if refused and 0 <= time.time() - refused["at"] < wait:
        return
    if (not last or last.get("facts") != state_db.FACTS[0]
            or refused and not state_db.may_read() and last["at"] <= refused["at"]):
        state_db.check_now()
        return
    switch(folder, compare, done, by_itself=True)


def switch(folder: Path, compare: Compare, done, *, by_itself: bool = False) -> str:
    """Read the lists (what ``compare.key`` names) from the database, once a full copy of the hub's data is
    made, the round trip gives every byte back and side by side finds no
    difference; ``done()`` then changes the setting. Runs in the background;
    returns why it did not begin. ``by_itself``: the hub's own switch, which
    shares one full copy with the others and with its next tries."""
    key = compare.key
    with _SWITCH_LOCK:
        if key in _SWITCHING:
            return ""                       # asked twice: one does it
        why = refusal(folder)
        if why:
            _put_refused(folder, key, why)
            return why
        mark = uuid.uuid4().hex
        try:
            _put_status(folder, key, refused=None)
        except Exception as e:              # noqa: BLE001 — nor could its outcome be written
            why = f"The database's status could not be written ({e})."
            _put_refused(folder, key, why)
            return why
        _SWITCHING[key] = {"step": "copy", "id": mark}
    threading.Thread(target=_switch, args=(folder, compare, done, mark, by_itself), name=f"{key}-switch", daemon=True).start()
    return ""


def _switch(folder: Path, compare: Compare, done, mark: str, by_itself: bool = False) -> None:
    key, passed, theirs = compare.key, 0, False
    try:
        with _CHECKS:
            copy = state_db.switch_copy(folder) if by_itself else state_db.full_copy(folder)
            with _SWITCH_LOCK:
                if _SWITCHING.get(key, {}).get("id") == mark:
                    _SWITCHING[key] = {"step": "check", "id": mark}
            why = _roundtrip(folder)
            if not why and (found := compare.now()):
                d = found[0]
                why = f"Side by side found {len(found)} difference{'s' * (len(found) != 1)} (first: {d['field']})."
            passed = compare.not_compared()
            why = why or refusal(folder)
    except NotNow as e:
        why = f"{e}."
    except Exception as e:                  # noqa: BLE001 — no switch, and the reason on the page
        why = f"The check before the switch failed ({e})."
    with _SWITCH_LOCK:
        if _SWITCHING.get(key, {}).get("id") != mark:
            return                          # the person chose otherwise meanwhile
        try:
            if not why:
                _put_status(folder, key, switched={"at": time.time(), "copy": str(copy), "notCompared": passed})
                done()
                _UNWRITTEN.pop((str(folder), key), None)
                with contextlib.suppress(Exception):    # it is switched: an old count does no harm
                    _put_status(folder, key, tries=None)
        except ChosenOtherwise as e:
            why, theirs = f"{e} was set to something else meanwhile.", True
            with contextlib.suppress(Exception):
                _put_status(folder, key, switched=None, tries=None)
        except Exception as e:              # noqa: BLE001 — refused as by a check, or it would be tried again at once
            why = f"The setting could not be saved ({e})."
        finally:
            if why and not theirs:
                _put_refused(folder, key, why)
            _SWITCHING.pop(key, None)
    print(f"[{key}] not switched to the database: {why}" if why else
          f"[{key}] read from the database now" + (f"; {passed} not compared, read from the files" if passed else ""),
          flush=True)


def _roundtrip(folder: Path) -> str:
    """The round trip in a program of its own, so that the hub goes on
    answering; why it failed, or ""."""
    argv = app_version.script_argv("state_db", Path(state_db.__file__).resolve())
    if not app_version.packaged():
        argv = [argv[0], "-X", "utf8", *argv[1:]]
    if os.name != "nt" and shutil.which("nice"):
        argv = ["nice", "-n", "10", *argv]
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
    p = subprocess.run([*argv, "--state", str(folder), "roundtrip"], stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=ROUNDTRIP_S, creationflags=flags)
    try:
        wrong = json.loads(p.stdout.decode("utf-8", "replace"))["wrong"]
    except (ValueError, KeyError, TypeError):
        text = p.stderr.decode("utf-8", "replace").strip().splitlines()
        return f"The round trip of the files through the database did not run ({text[-1] if text else p.returncode})."
    if wrong:
        return f"The round trip of the files through the database gave {len(wrong)} back changed (first: {wrong[0]})."
    return ""


def leave(folder: Path, *keys: str) -> None:
    """The person chose the files or side by side, or the writing was switched
    off: a switch under way is dropped, and the next one makes its own copy
    and checks. ``keys``: what is read from the files again."""
    with _SWITCH_LOCK:
        for key in keys or ("lists",):
            _SWITCHING.pop(key, None)
            _UNWRITTEN.pop((str(folder), key), None)
            if _lists_status(folder, key):
                _put_status(folder, key, switched=None, refused=None, tries=None)


def health(folder: Path, mode: str, compare: Compare) -> dict:
    """How the lists are read, for /api/health and the setting's line."""
    d, fell = _lists_status(folder, compare.key), _fell(compare.key)
    d = {**d, **_UNWRITTEN.get((str(folder), compare.key), {})}
    out = {"from": mode}
    s = _SWITCHING.get(compare.key)
    if s:
        out["switching"] = s["step"]
    if mode == "side":
        out["side"] = compare.status(folder)
        out["log"] = str(folder / compare.log_name)
    if d.get("refused") and not s and mode != "database" and time.time() - d["refused"]["at"] < REFUSED_S:
        out["refused"] = d["refused"]
    if mode == "database":
        out["switched"] = d.get("switched")
        if not state_db.may_read():
            stop = state_db.health(folder)
            out["filesNow"] = ("saving to the database stopped" if stop["state"] == "stopped" else
                               "the last comparison found differences" if (stop.get("lastCheck") or {}).get("differences")
                               else "the database is not up to date yet")
        out["fellBack"] = fell["count"]
        if fell["why"]:
            out["lastFall"] = {"at": fell["at"], "why": fell["why"]}
    return out

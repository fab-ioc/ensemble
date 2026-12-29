"""The hub's saved state in a database as well (#491, P547 step 6).

One SQLite file, ``~/.ensemble/state.sqlite3``, holds what the chat store's
files hold (``chat_store.py``: rooms and their message logs, points, threads,
sends, the PO queue, the asks' mark) and the project and board lists. The
files stay the master: every save writes them exactly as before. The task and
project lists may be read from it (``db_lists.py``, #494). ``docs/database.md`` has the schema, its migrations
and the way back.

* :func:`note` is called after each save, under the saver's lock. It only puts
  the record's name on a list, and never raises. One thread, the only one that
  writes the database, then reads the file and brings its rows up to date.
* Any failure stops the writing on this hub (the files carry on), keeps the
  reason in ``state-database.json`` and tells the PO once. It stays stopped
  until :func:`start_again`.
* A check (nightly, or :func:`check_now`) makes every file again from the
  database and compares it with the one on the disk, byte for byte, and the
  columns with what the texts say. A later step may read the database only
  while :func:`may_read` says so.
* The way back: :func:`rebuild` writes the files from the database alone.

From a shell: ``python3 state_db.py status | check | rebuild | copy |
roundtrip`` (``ensemble db ...``, or the app with ``--run state_db ...``).
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import errno
import io
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import copies
import durable

DB_NAME = "state.sqlite3"
STATUS_NAME = "state-database.json"
DIFFERENCES_NAME = "state-database-differences.jsonl"
CHECK_HOUR = 3              # the nightly check: the first tick after 03:00
MERGE_S = 0.1               # saves this close together are one write
READ_TRIES = 20             # a file that cannot be read this often stops the writing
SHOWN_DIFFERENCES = 20      # in the status; the log has them all
HUB_ANSWER_S = 5            # a hub that takes longer is taken for a running one
TRACE = "hub.lock"          # a running hub holds this file locked
KEEP_COPIES = 3             # full copies in backups/
DB_PER_BYTE = 2             # the database's size against the files it holds, with its write-ahead log
AGAIN_S = 6 * 3600.0        # after a failure that harmed nothing, the hub starts the writing again
LOST_FILES = 20             # more held files than this gone at once is a loss, not deleted tasks

# Where each area's files are, under the state folder. {} is the room's id.
FILES = {
    "chat": ("rooms/{}.json", "rooms/messages/{}.jsonl"),
    "points": ("points/{}.json",),
    "threads": ("threads/{}.json",),
    "sends": ("sends/{}.json",),
    "po_messages": ("po_messages.json",),
    "asks": ("ask-repeats-since",),
    "projects": ("projects.json",),
    "boards": ("boards.json",),
    "closed": ("closed_projects.json",),
}
HEAD, LOG = FILES["chat"]

# ---------------------------------------------------------------------------
# The schema. A change is a new entry at the end, never an edit of an old one:
# PRAGMA user_version counts the entries a file has had.
# ---------------------------------------------------------------------------

MIGRATIONS = ["""
CREATE TABLE files (            -- one row per file held
    path  TEXT PRIMARY KEY,     -- under the state folder, with "/"
    area  TEXT NOT NULL,
    room  TEXT NOT NULL,
    mtime INTEGER NOT NULL,     -- of the file these rows were read from (ns)
    size  INTEGER NOT NULL,
    raw   BLOB                  -- its bytes, only when the rows cannot give them back
) WITHOUT ROWID;
CREATE TABLE chats (            -- a room file: a task or a PO chat
    id TEXT PRIMARY KEY, project TEXT, no INTEGER, title TEXT, status TEXT, workflow TEXT,
    priority INTEGER, waiting_for TEXT, created REAL, updated REAL, workflow_at REAL, merged_at REAL,
    head TEXT NOT NULL          -- the whole room file
);
CREATE INDEX chats_project ON chats (project, workflow, updated);
CREATE TABLE messages (         -- a room's message log, a row per line
    chat TEXT NOT NULL, seq INTEGER NOT NULL,
    id TEXT, ts REAL, sender TEXT, recipient TEXT, kind TEXT,
    body TEXT NOT NULL,         -- the line
    PRIMARY KEY (chat, seq)
);
CREATE INDEX messages_id ON messages (chat, id);
CREATE TABLE points (           -- the points of a ledger; the rest of it is in records
    chat TEXT NOT NULL, seq INTEGER NOT NULL,
    id TEXT, n INTEGER, state TEXT, owner TEXT, created REAL, state_at REAL, task TEXT,
    body TEXT NOT NULL,         -- its text in the ledger
    PRIMARY KEY (chat, seq)
);
CREATE INDEX points_state ON points (state, chat);
CREATE TABLE projects (
    seq INTEGER PRIMARY KEY, id TEXT, name TEXT, path TEXT, po_chat TEXT, created REAL,
    body TEXT NOT NULL
);
CREATE TABLE records (          -- every other file, whole (a ledger without its points)
    path TEXT PRIMARY KEY, body TEXT NOT NULL,
    tail TEXT                   -- a ledger: what follows its points
);
""", """
CREATE TABLE facts (            -- what the lists say from a chat's messages (list_facts.py)
    chat TEXT PRIMARY KEY, version INTEGER NOT NULL,
    state TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE project_files (    -- the project.json of every project's own folder
    path TEXT PRIMARY KEY,      -- of the file, whole: these lie outside the state folder
    mtime INTEGER NOT NULL, size INTEGER NOT NULL,
    body BLOB NOT NULL          -- its bytes
) WITHOUT ROWID;
"""]

# Set by the hub, so that this module stands alone (#494).
FACTS: tuple | None = None          # (version, fold(state or None, messages) -> state): list_facts.py
PROJECT_FILES = None                # a function answering every project.json there may be now, as Paths
LOOK_S = 60                         # files changed outside the hub (a git pull, by hand) are looked for this often

# Each table's columns read from a record's JSON: (key, type).
COLUMNS = {
    "chats": (("projectId", str), ("no", int), ("title", str), ("status", str), ("workflow", str),
              ("priority", int), ("waitingFor", str), ("createdAt", float), ("updatedAt", float),
              ("workflowAt", float), ("mergedAt", float)),
    "messages": (("id", str), ("ts", float), ("from", str), ("to", str), ("kind", str)),
    "points": (("id", str), ("n", int), ("state", str), ("owner", str), ("createdAt", float),
               ("stateAt", float), ("task", str)),
    "projects": (("id", str), ("name", str), ("path", str), ("poRoomId", str), ("createdAt", float)),
}

# The names of those columns in the two tables with a row per item.
NAMES = {"messages": "id, ts, sender, recipient, kind", "points": "id, n, state, owner, created, state_at, task"}

_LEDGER_POINTS = re.compile(r'\A\{(?=(\r?\n)( +)").*?\1\2"points": \[\1', re.S)


class NewerDatabase(RuntimeError):
    pass


class NoRoom(RuntimeError):
    """Too little free disk space for the import."""


class NoPlace(RuntimeError):
    """The file system of the hub's folder cannot hold the database."""


class Damaged(RuntimeError):
    """The database's own check found it damaged."""


class LostFiles(RuntimeError):
    """The files look lost or damaged: the database is not made to follow them."""


def _value(v, kind):
    """A JSON value as a column of ``kind`` holds it, None when it cannot."""
    if v is None:
        return None
    try:
        if kind is str:
            v = v if isinstance(v, str) else json.dumps(v)
            # A lone surrogate is legal in JSON and not in SQLite.
            return v.encode("utf-8", "surrogatepass").decode("utf-8", "replace")
        if kind is int:
            v = int(v)
            return v if -2 ** 63 <= v < 2 ** 63 else None
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _columns(table: str, d) -> tuple:
    d = d if isinstance(d, dict) else {}
    return tuple(_value(d.get(k), kind) for k, kind in COLUMNS[table])


def _parsed(text: str):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def split_ledger(text: str) -> tuple[str, list[str], str] | None:
    """A points ledger as (what is before its points, each point's text, what
    follows), None when it is not indented JSON. A newline inside a string is
    escaped, so the lines alone tell where a point ends. The indent is the
    file's own: 1 today, 2 in the ledgers of an older hub."""
    begin = _LEDGER_POINTS.search(text)
    if not begin:
        return None
    nl, pad = begin.groups()
    start, end = begin.end(), text.find(f"{nl}{pad}]", begin.end())
    if end < 0:
        return None
    close = f"{nl}{pad * 2}}}"
    parts = text[start:end].split(f"{close},{nl}")
    parts = [p + close for p in parts[:-1]] + parts[-1:]
    head, tail = text[:start], text[end:]
    if join_ledger(head, parts, tail) != text or not all(isinstance(_parsed(p), dict) for p in parts):
        return None
    return head, parts, tail


def join_ledger(head: str, parts: list[str], tail: str) -> str:
    return head + ("," + ("\r\n" if head.endswith("\r\n") else "\n")).join(parts) + tail


def _loose_points(text: str) -> list[str]:
    d = _parsed(text)
    points = d.get("points") if isinstance(d, dict) else None
    return [json.dumps(p) for p in points] if isinstance(points, list) else []


def _inline(d) -> list[str] | None:
    """The messages of a room file from before the message log, None when it has a log."""
    if isinstance(d, dict) and "messageLog" not in d and isinstance(d.get("messages"), list):
        return [json.dumps(m) for m in d["messages"]]
    return None


def area_of(path: str) -> tuple[str, str] | None:
    """(area, room id) of a path under the state folder, None when it is not held."""
    for area, patterns in FILES.items():
        for pat in patterns:
            if "{}" not in pat:
                if path == pat:
                    return area, ""
                continue
            before, after = pat.split("{}")
            room = path[len(before):len(path) - len(after)]
            if path == before + room + after and room.startswith("room-") and "/" not in room and "." not in room:
                return area, room
    return None


def scan(state_dir: Path) -> dict[str, tuple[int, int]]:
    """Every file on the disk the database holds: {path: (mtime, size)}."""
    out = {}
    for patterns in FILES.values():
        for pat in patterns:
            if "{}" not in pat:
                st = _stat(state_dir / pat)
                if st:
                    out[pat] = st
                continue
            folder = pat.rsplit("/", 1)[0]
            try:
                entries = list(os.scandir(state_dir / folder))
            except FileNotFoundError:
                continue
            for e in entries:
                path = f"{folder}/{e.name}"
                if area_of(path) and (st := _stat(Path(e.path))):
                    out[path] = st
    return out


PIECE = 500                 # rows of a chat handed over at once (bodies)


def in_one_step(conn, columns: str, rest: str, args: tuple = ()) -> list[list]:
    """The rows of ``SELECT columns rest``, handed over by SQLite as one value.
    Python lets its lock go at every row and waits for it again, up to 5 ms
    each beside a busy thread: 3,000 rows one by one took 5.5 s there, and
    7 ms like this (ED-535). For whole numbers and text (a blob: ``hex(x)``)."""
    names = ",".join(f"c{i}" for i in range(columns.count(",") + 1))
    return json.loads(conn.execute(f"WITH q({names}) AS (SELECT {columns} {rest})"
                                   f" SELECT json_group_array(json_array({names})) FROM q", args).fetchone()[0])


def bodies(conn, table: str, chat: str) -> list[str]:
    """The ``body`` of a chat's rows in ``messages`` or ``points``, in order,
    PIECE at a time: a whole chat as one value (37 MB) kept every other thread
    out for 0.12 s while it was parsed. One statement: one moment of the
    database, also while another thread writes."""
    out: list[str] = []
    for piece, in conn.execute(
            f"SELECT (SELECT json_group_array(body) FROM (SELECT body FROM {table} WHERE chat=?1 "
            f"AND seq>=s.a AND seq<s.a+{PIECE} ORDER BY seq)) "
            f"FROM (SELECT DISTINCT seq/{PIECE}*{PIECE} AS a FROM {table} WHERE chat=?1 AND seq>=0) AS s "
            "ORDER BY s.a", (chat,)):
        out += json.loads(piece)
    return out


def _stat(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size


def _read(p: Path, start: int = 0) -> tuple[tuple[int, int], bytes] | None:
    """A file's (mtime, size) and its bytes from ``start`` to that size: a log
    appended to while it is read gives what it held when it was opened."""
    try:
        with open(p, "rb") as f:
            st = os.fstat(f.fileno())
            f.seek(start)
            return (st.st_mtime_ns, st.st_size), f.read(max(0, st.st_size - start))
    except FileNotFoundError:
        return None


def lost(store: "Store", state_dir: Path, paths) -> str:
    """Why the files at ``paths``, which differ from their rows, look lost or
    damaged rather than changed; "" when they do not. The rows may then be all
    that is left of them."""
    held, gone = store.held(), []
    for path in sorted(set(paths) & held.keys()):
        try:
            got = _read(Path(state_dir) / path)
        except OSError:
            continue            # held open by another program for a moment
        if got is None:
            gone.append(path)
            if path in ("projects.json", "boards.json"):
                return f"{path} is gone"
            continue
        if path.endswith(".jsonl"):
            if held[path][1] and not got[1].strip(b"\0\r\n "):
                return f"{path} is empty"
        elif path.endswith(".json"):
            had = _parsed((store.content(path) or b"").decode("utf-8", "replace"))
            now = _parsed(got[1].decode("utf-8", "replace"))
            if had is not None and now is None:
                return f"{path} is damaged"
            if had and not now and path in ("projects.json", "boards.json"):
                return f"{path} is empty"
    if len(gone) > LOST_FILES:
        return f"{len(gone)} files are gone (first: {gone[0]})"
    for folder in sorted({p.rsplit("/", 1)[0] for p in gone if "/" in p}):
        n = sum(p.rsplit("/", 1)[0] == folder for p in held)
        if n > 3 and n == sum(p.rsplit("/", 1)[0] == folder for p in gone):
            return f"all {n} files of {folder}/ are gone"
    return ""


# ---------------------------------------------------------------------------
# The database: files in, files out
# ---------------------------------------------------------------------------

class Store:
    """The open database. One thread uses it at a time."""

    def __init__(self, db: Path, *, read_only: bool = False):
        self.db = db
        if read_only:
            self.conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5,
                                        isolation_level=None, check_same_thread=False)
        else:
            db.parent.mkdir(parents=True, exist_ok=True)
            if not db.exists():
                os.close(os.open(db, os.O_CREAT | os.O_WRONLY, 0o600))      # it holds chats and tokens
            self.conn = sqlite3.connect(db, timeout=5, isolation_level=None, check_same_thread=False)
        try:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise NewerDatabase(f"the database is version {version}; this Ensemble knows version {len(MIGRATIONS)}")
            if read_only:
                if version < len(MIGRATIONS):
                    raise RuntimeError(f"the database is version {version}: start the hub once to bring it up to date")
                return
            mode = self.conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":      # sqlite says so and carries on in the mode it had
                raise NoPlace("the file system of the hub's folder does not support the database's write-ahead log")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute(f"PRAGMA journal_size_limit={64 * 2 ** 20}")
            for n in range(version, len(MIGRATIONS)):
                self.conn.executescript(f"BEGIN IMMEDIATE;\n{MIGRATIONS[n]}\nPRAGMA user_version={n + 1};\nCOMMIT;")
        except BaseException:
            self.conn.close()
            raise

    def close(self) -> None:
        self.conn.close()

    def held(self) -> dict[str, tuple[int, int]]:
        return {p: (m, s) for p, m, s in in_one_step(self.conn, "path, mtime, size", "FROM files")}

    def held_one(self, path: str) -> tuple[int, int] | None:
        return self.conn.execute("SELECT mtime, size FROM files WHERE path=?", (path,)).fetchone()

    # -- in

    def take(self, state_dir: Path, path: str, whole: bool = True) -> int:
        """Bring the rows of one file up to date with the disk; the bytes read.
        ``whole`` False: a log that only grew is read from where it ended."""
        area, room = area_of(path)
        full = state_dir / path
        if area == "chat" and path.endswith(".jsonl") and not whole:
            n = self._take_new_lines(full, path, room)
            if n is not None:
                return n
        got = _read(full)
        if got is None:
            self._drop(path, area, room)
            return 0
        st, data = got
        raw = None
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raw, text = data, data.decode("utf-8", "replace")
        if area == "chat" and path.endswith(".jsonl"):
            lines = text.split("\n")
            if lines[-1]:
                raw = data              # its last line was cut off
            else:
                lines.pop()
            self._rows("messages", room, lines)
            self._facts(room, None, lines)
        elif area == "chat":
            d = _parsed(text)
            inline = _inline(d)
            if inline is not None and not self.held_one(LOG.format(room)):
                self._rows("messages", room, inline)
                self._facts(room, None, inline)
            self.conn.execute(
                "INSERT OR REPLACE INTO chats (id, project, no, title, status, workflow, priority, waiting_for,"
                " created, updated, workflow_at, merged_at, head) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (room, *_columns("chats", d), text))
        else:
            tail = None
            if area == "points":
                parts = split_ledger(text)
                if parts:
                    self._rows("points", room, parts[1])
                    text, tail = parts[0], parts[2]
                else:                   # its rows for the lists, the file as it is
                    self._rows("points", room, _loose_points(text))
            elif area == "projects":
                self.conn.execute("DELETE FROM projects")
                self.conn.executemany(
                    "INSERT INTO projects (seq, id, name, path, po_chat, created, body) VALUES (?,?,?,?,?,?,?)",
                    self._projects(text))
            self.conn.execute("INSERT OR REPLACE INTO records (path, body, tail) VALUES (?,?,?)", (path, text, tail))
        self.conn.execute("INSERT OR REPLACE INTO files (path, area, room, mtime, size, raw) VALUES (?,?,?,?,?,?)",
                          (path, area, room, *st, raw))
        return len(data)

    @staticmethod
    def _projects(text: str) -> list[tuple]:
        d = _parsed(text)
        return [(i, *_columns("projects", p), json.dumps(p)) for i, p in enumerate(d if isinstance(d, list) else [])]

    def _take_new_lines(self, full: Path, path: str, room: str) -> int | None:
        """The lines added to a log since it was last read; None when that is
        not all that happened to it."""
        row = self.conn.execute("SELECT size, raw IS NULL FROM files WHERE path=?", (path,)).fetchone()
        if not row or not row[1] or not row[0]:
            return None
        last = self.conn.execute("SELECT seq, body FROM messages WHERE chat=? ORDER BY seq DESC LIMIT 1",
                                 (room,)).fetchone()
        if not last:
            return None
        end = last[1].encode("utf-8") + b"\n"
        got = _read(full, max(0, row[0] - len(end)))
        # The line before must be the one held: a log cut back and appended to
        # again (a room file that could not be written) is another log.
        if got is None or got[0][1] < row[0] or not got[1].startswith(end) or not got[1].endswith(b"\n"):
            return None
        try:
            lines = got[1][len(end):].decode("utf-8").split("\n")[:-1]
        except UnicodeDecodeError:
            return None
        self._insert("messages", room, [(last[0] + 1 + i, b) for i, b in enumerate(lines)])
        state = self.facts_of(room)
        self._facts(room, state, lines if state else self._bodies(room))
        self.conn.execute("UPDATE files SET mtime=?, size=? WHERE path=?", (*got[0], path))
        return len(got[1])

    def _bodies(self, room: str) -> list[str]:
        return bodies(self.conn, "messages", room)

    def facts_of(self, room: str) -> dict | None:
        """What the lists say from the chat's messages, None when not worked out by this version."""
        row = FACTS and self.conn.execute("SELECT state FROM facts WHERE chat=? AND version=?",
                                          (room, FACTS[0])).fetchone()
        return json.loads(row[0]) if row else None

    def _facts(self, room: str, state: dict | None, bodies: list[str]) -> None:
        """The chat's facts are ``state`` worked on over ``bodies``."""
        if FACTS:
            self.conn.execute("INSERT OR REPLACE INTO facts (chat, version, state) VALUES (?,?,?)",
                              (room, FACTS[0], json.dumps(FACTS[1](state, map(_parsed, bodies)))))

    def without_facts(self) -> list[str]:
        """The chats whose messages were read by a version with other facts, or
        none; one with no message too, when ``take`` gives it facts."""
        if not FACTS:
            return []
        out = [c for c, in self.conn.execute(
            "SELECT chat FROM (SELECT DISTINCT chat FROM messages UNION"
            " SELECT room FROM files WHERE area='chat' AND path LIKE '%.jsonl')"
            " WHERE chat NOT IN (SELECT chat FROM facts WHERE version=?)", (FACTS[0],))]
        rest = self.conn.execute("SELECT id, head FROM chats WHERE id NOT IN"
                                 " (SELECT chat FROM facts WHERE version=?)", (FACTS[0],)).fetchall()
        seen = set(out)
        return out + [c for c, head in rest if c not in seen and _inline(_parsed(head)) is not None]

    def take_project_files(self, paths) -> int:
        """The rows of the project.json files are those at ``paths``; how many changed."""
        had = {p: (m, s) for p, m, s in in_one_step(self.conn, "path, mtime, size", "FROM project_files")}
        changed, there = 0, set()
        for p in paths:
            try:
                st = _stat(p)
                got = _read(p) if st and had.get(str(p)) != st else None
            except OSError:                 # not readable now: as if not there
                continue
            if got:
                self.conn.execute("INSERT OR REPLACE INTO project_files (path, mtime, size, body) VALUES (?,?,?,?)",
                                  (str(p), *got[0], got[1]))
                changed += 1
            if st:
                there.add(str(p))
        for p in had.keys() - there:
            self.conn.execute("DELETE FROM project_files WHERE path=?", (p,))
            changed += 1
        return changed

    def _insert(self, table: str, room: str, rows: list[tuple[int, str]]) -> None:
        marks = ",".join("?" * (len(COLUMNS[table]) + 3))
        self.conn.executemany(f"INSERT OR REPLACE INTO {table} (chat, seq, {NAMES[table]}, body) VALUES ({marks})",
                              ((room, seq, *_columns(table, _parsed(b)), b) for seq, b in rows))

    def _rows(self, table: str, room: str, bodies: list[str]) -> None:
        """The room's rows of ``table`` are ``bodies``; only those that differ are written."""
        had = dict(self.conn.execute(f"SELECT seq, body FROM {table} WHERE chat=?", (room,)))
        self._insert(table, room, [(i, b) for i, b in enumerate(bodies) if had.get(i) != b])
        if len(had) > len(bodies):
            self.conn.execute(f"DELETE FROM {table} WHERE chat=? AND seq>=?", (room, len(bodies)))

    def _drop(self, path: str, area: str, room: str) -> None:
        self.conn.execute("DELETE FROM files WHERE path=?", (path,))
        if area == "chat":
            table, key = ("messages", "chat") if path.endswith(".jsonl") else ("chats", "id")
            self.conn.execute(f"DELETE FROM {table} WHERE {key}=?", (room,))
            if table == "messages" or not self.held_one(LOG.format(room)):
                self.conn.execute("DELETE FROM messages WHERE chat=?", (room,))
                self.conn.execute("DELETE FROM facts WHERE chat=?", (room,))
            return
        self.conn.execute("DELETE FROM records WHERE path=?", (path,))
        if area == "points":
            self.conn.execute("DELETE FROM points WHERE chat=?", (room,))
        elif area == "projects":
            self.conn.execute("DELETE FROM projects")

    # -- out

    def content(self, path: str) -> bytes | None:
        """The file as the database alone gives it back, None when it holds none."""
        row = self.conn.execute("SELECT raw FROM files WHERE path=?", (path,)).fetchone()
        if row is None:
            return None
        if row[0] is not None:
            return bytes(row[0])
        area, room = area_of(path)
        if area == "chat" and path.endswith(".jsonl"):
            return "".join(b + "\n" for b in self._bodies(room)).encode("utf-8")
        if area == "chat":
            head = self.conn.execute("SELECT head FROM chats WHERE id=?", (room,)).fetchone()
            return head[0].encode("utf-8") if head else None
        rec = self.conn.execute("SELECT body, tail FROM records WHERE path=?", (path,)).fetchone()
        if rec is None:
            return None
        if rec[1] is None:
            return rec[0].encode("utf-8")
        parts = bodies(self.conn, "points", room)
        return join_ledger(rec[0], parts, rec[1]).encode("utf-8")

    def columns_differ(self, path: str) -> str:
        """What is wrong with the columns a file's rows have, "" when nothing is."""
        area, room = area_of(path)
        if area == "chat" and not path.endswith(".jsonl"):
            row = self.conn.execute(
                "SELECT project, no, title, status, workflow, priority, waiting_for, created, updated,"
                " workflow_at, merged_at, head FROM chats WHERE id=?", (room,)).fetchone()
            ok = row and row[:-1] == _columns("chats", _parsed(row[-1]))
            if not ok:
                return "the chat's columns are not what its text says"
            inline = _inline(_parsed(row[-1]))
            if inline is not None and not self.held_one(LOG.format(room)):
                if inline != [b for b, in self.conn.execute(
                        "SELECT body FROM messages WHERE chat=? ORDER BY seq", (room,))]:
                    return "the messages are not the room file's"
                return self._rows_differ("messages", room) or self._facts_differ(room)
            return ""
        if area == "points":
            text, tail = self.conn.execute("SELECT body, tail FROM records WHERE path=?", (path,)).fetchone()
            if tail is None and _loose_points(text) != [b for b, in self.conn.execute(
                    "SELECT body FROM points WHERE chat=? ORDER BY seq", (room,))]:
                return "the points are not the ledger's"
        if area in ("chat", "points"):
            return self._rows_differ("messages" if area == "chat" else "points", room) or (
                self._facts_differ(room) if area == "chat" else "")
        if area == "projects":
            body = self.conn.execute("SELECT body FROM records WHERE path=?", (path,)).fetchone()
            rows = self.conn.execute("SELECT seq, id, name, path, po_chat, created, body FROM projects ORDER BY seq")
            if not body or list(rows) != self._projects(body[0]):
                return "the project rows are not what the file says"
        return ""

    def _facts_differ(self, room: str) -> str:
        if not FACTS or self.facts_of(room) == json.loads(json.dumps(FACTS[1](None, map(_parsed, self._bodies(room))))):
            return ""
        return "what the lists say from the chat is not what its messages say"

    def _rows_differ(self, table: str, room: str) -> str:
        for n, row in enumerate(self.conn.execute(
                f"SELECT seq, {NAMES[table]}, body FROM {table} WHERE chat=? ORDER BY seq", (room,))):
            if row[0] != n or row[1:-1] != _columns(table, _parsed(row[-1])):
                return f"row {row[0]} of {table} is not what its text says"
        return ""

    def damage(self) -> str:
        """What SQLite's own check finds, "" when the database is whole."""
        said = self.conn.execute("PRAGMA quick_check(1)").fetchone()[0]
        return "" if said == "ok" else str(said)


def compare(store: Store, state_dir: Path, path: str, settle=lambda: None, wait: float = 0.3) -> tuple[str, str]:
    """One file against the database: ("same", ""), ("differs", what) or
    ("moving", "") for one that is written faster than it can be compared.
    ``settle`` brings the database up to date with the saves told so far."""
    full, seen = state_dir / path, set()
    for attempt in range(6):
        if attempt:
            time.sleep(wait)
        settle()
        held = store.held_one(path)
        try:
            disk, got = _stat(full), _read(full)
        except OSError:             # held open by another program for a moment
            disk = object()
            seen |= {disk, None}
            continue
        if disk is None and held is None:
            return "same", ""
        if disk != held:
            seen.add(disk)
            continue
        if got is None or got[0] != held:
            seen.add(got and got[0])
            continue
        ours = store.content(path)
        if ours is None:
            return "differs", "the database lists the file but not what it holds"
        if ours != got[1]:
            at = next((i for i, (a, b) in enumerate(zip(ours, got[1])) if a != b), min(len(ours), len(got[1])))
            return "differs", f"byte {at} is another one ({len(got[1])} bytes in the file, {len(ours)} in the database)"
        said = store.columns_differ(path)
        return ("differs", said) if said else ("same", "")
    if len(seen) > 1:
        return "moving", ""
    if disk is None:
        return "differs", "the file is gone, the database still holds it"
    if held is None:
        return "differs", "the database does not hold the file"
    return "differs", "the file was changed and the database was not told"


# ---------------------------------------------------------------------------
# The writer: one thread, the database's only one
# ---------------------------------------------------------------------------

class Writer:
    def __init__(self, state_dir: Path, tell=None, files_right: bool = False):
        self.dir = Path(state_dir)
        self.after = ""                     # started again by the hub itself: why it had stopped
        self.files_right = files_right      # a person said so: this catch-up follows them whatever is gone
        self.before: threading.Thread | None = None     # the last writer's thread, maybe still ending
        self.tell_person = tell
        self.cond = threading.Condition()
        self.dirty: dict[str, bool] = {}    # path -> read it whole
        self.tries: dict[str, int] = {}
        self.want_check = False
        self.closing = False
        self.told = self.taken = 0          # saves told so far, and those of them that are in
        self.late = 0                       # the saves somebody waited for in vain
        self.want_look = False              # a project.json was written
        self.hurry = False                  # a list waits for what was told (settle)
        self.looked = time.monotonic()
        self.busy = True
        self.ready = False                  # every file is in
        self.phase = "starting"
        self.done = 0                       # files of the import that are in, for the status line
        self.store: Store | None = None
        self.thread = threading.Thread(target=self._run, name="state-database", daemon=True)

    # -- for the savers

    def note(self, area: str, room_id: str, whole: bool) -> None:
        paths = [p.format(room_id) for p in FILES[area]]
        with self.cond:
            for p in paths:
                self.dirty[p] = self.dirty.get(p, False) or whole
            self.told += 1
            self.cond.notify_all()

    def note_projects(self) -> None:
        with self.cond:
            self.want_look = True
            self.told += 1
            self.cond.notify_all()

    def settle(self, timeout: float) -> bool:
        """Wait until every save told before now is in: a list read after a save shows it.
        Once one waited in vain (a long check), nobody waits again until those saves are in."""
        _SAVES.now()
        with self.cond:
            told = self.told
            if self.taken < told:
                self.hurry = True
                self.cond.notify_all()
            if self.taken < self.late:
                return False
            if self.cond.wait_for(lambda: self.taken >= told or self.closing, timeout):
                return not self.closing
            if timeout > 0:
                self.late = max(self.late, told)
            return False

    def _pause(self, seconds: float) -> None:
        """Sleep, unless a list waits for what was told."""
        with self.cond:
            self.cond.wait_for(lambda: self.hurry or self.closing, seconds)

    # -- the thread

    def _run(self) -> None:
        try:
            if self.before:
                self.before.join()          # one writer at a time
                self.before = None
            with _alone(lambda: self.closing):      # a new database is made by one copy of the hub
                self.store = Store(self.dir / DB_NAME)
                if not self.closing:
                    self._catch_up()
            if self._unchecked():
                self.want_check = True      # the past history is in: compare all of it now, not tonight
            while not self.closing:
                with self.cond:
                    self.busy = False
                    self.cond.notify_all()
                    self.cond.wait_for(lambda: self.dirty or self.want_look or self.want_check or self.closing,
                                       max(1.0, self.looked + LOOK_S - time.monotonic()))
                    self.busy = True
                if self.dirty and not self.closing:
                    self._pause(MERGE_S)
                self._drain()
                if not self.closing and time.monotonic() - self.looked >= LOOK_S:
                    self._look()
                if self.want_check and not self.closing:
                    with _alone(lambda: self.closing):
                        if not self.closing:
                            self._check()
                    self.want_check = False
        except Exception as e:      # noqa: BLE001 — whatever it is, the files carry on without the database
            _stopped(self, str(e) if isinstance(e, LostFiles) else f"{type(e).__name__}: {e}",
                     lost=isinstance(e, LostFiles), again=not _damage(e))
        finally:
            with self.cond:
                self.busy, self.phase = False, "ended"
                self.cond.notify_all()
            try:
                if self.store:
                    self.store.close()
            except sqlite3.Error:
                pass

    def _take(self, items: list[tuple[str, bool]]) -> bool:
        """These files into the database, in one transaction; False when one
        could not be read and stays on the list."""
        failed = []
        # A log before its room file, which holds the messages when there is no log.
        items = sorted(items, key=lambda i: not i[0].endswith(".jsonl"))
        self.store.conn.execute("BEGIN IMMEDIATE")
        try:
            for path, whole in items:
                try:
                    self.store.take(self.dir, path, whole)
                    self.tries.pop(path, None)
                except OSError as e:        # held open by another program for a moment
                    self.tries[path] = self.tries.get(path, 0) + 1
                    if self.tries[path] >= READ_TRIES:
                        raise RuntimeError(f"{path} cannot be read: {e}") from e
                    failed.append(path)
            self.store.conn.execute("COMMIT")
        except BaseException:
            if self.store.conn.in_transaction:
                self.store.conn.execute("ROLLBACK")
            raise
        if failed:
            with self.cond:
                for path in failed:
                    self.dirty[path] = True
            time.sleep(0.25)
        return not failed

    def _drain(self) -> None:
        while not self.closing:
            with self.cond:
                items, self.dirty, told = list(self.dirty.items()), {}, self.told
                look, self.want_look = self.want_look, False
            whole = not items or self._take(items)
            if look:
                self._take_projects()
            with self.cond:
                if whole:
                    self.taken = told
                if self.taken >= self.told:
                    self.hurry = False
                self.cond.notify_all()
                if not self.dirty and not self.want_look:
                    return

    def _take_projects(self) -> int:
        if PROJECT_FILES is None:
            return 0
        paths = PROJECT_FILES()
        self.store.conn.execute("BEGIN IMMEDIATE")
        try:
            n = self.store.take_project_files(paths)
            self.store.conn.execute("COMMIT")
            return n
        except BaseException:
            if self.store.conn.in_transaction:
                self.store.conn.execute("ROLLBACK")
            raise

    def _look(self) -> None:
        """Take what was changed outside the hub, which nobody tells. A file
        written this moment is left: its own save tells of it."""
        self.looked = time.monotonic()
        held, disk = self.store.held(), scan(self.dir)
        fresh = time.time_ns() - 2 * 10 ** 9
        todo = sorted(p for p in held.keys() | disk.keys()
                      if held.get(p) != disk.get(p) and disk.get(p, (0, 0))[0] < fresh)
        with self.cond:
            todo = [p for p in todo if p not in self.dirty]
        if todo:
            self._refuse_lost(todo)
            for i in range(0, len(todo), 20):
                self._take([(p, True) for p in todo[i:i + 20]])
                self._drain()
            print(f"[database] {len(todo)} files were changed outside the hub (first: {todo[0]})", flush=True)
        self._take_projects()

    def _catch_up(self) -> None:
        """Read what is not in the database as it is on the disk: all of it the
        first time, else what a crash, a stop or an older version left."""
        held, disk = self.store.held(), scan(self.dir)
        todo = sorted(p for p in held.keys() | disk.keys() if held.get(p) != disk.get(p))
        # The import of the past history: the catch-ups until everything was in
        # once. What is in is told by the rows themselves, so one that was cut
        # off goes on after its last batch.
        imp = read_status(self.dir).get("import") or {}
        if disk and not held:
            imp = {}                        # a new database: all of it again
        first = not imp.get("finished")
        self.phase = "filling" if first else "catching up"
        self._refuse_lost(todo)
        t0 = time.time()
        if first:
            imp = {"began": t0, **imp, "files": len(disk), "runs": imp.get("runs", 0) + 1}
            self.done = sum(held.get(p) == at for p, at in disk.items())
            update_status(self.dir, cleanSince=None, **{"import": imp})
            print(f"[database] copying the past history in: {len(disk)} files, {self.done} of them in already", flush=True)
        for i in range(0, len(todo), 20):
            if self.closing:
                if first:
                    self._import_seconds(imp, t0)
                return
            t = time.monotonic()
            self._take([(p, True) for p in todo[i:i + 20]])
            self.done += sum(p in disk for p in todo[i:i + 20])
            self._drain()
            self._rest(t)
        again = self.store.without_facts()      # read by a version with other facts, or none
        for room in again:
            if self.closing:
                return
            t = time.monotonic()
            self.store._facts(room, None, self.store._bodies(room))
            self._drain()
            self._rest(t)
        self._take_projects()
        if todo:
            update_status(self.dir, catchUp={"at": time.time(), "files": len(todo), "first": first,
                                             "seconds": round(time.time() - t0, 1)})
            print(f"[database] {'filled' if first else 'caught up'}: {len(todo)} files in {time.time() - t0:.1f} s",
                  flush=True)
        if first:
            self._import_seconds({**imp, "finished": time.time()}, t0)
        self.files_right = False            # that word was about this loss, not the next one
        self.ready, self.phase = True, "on"
        if again and not first:             # the last check knew nothing of these facts
            with self.cond:
                self.want_check = True

    def _import_seconds(self, imp: dict, since: float) -> None:
        """Save the import's record with this run's time added."""
        seconds = round(imp.get("seconds", 0) + time.time() - since, 1)
        update_status(self.dir, **{"import": {**imp, "seconds": seconds}})

    def _unchecked(self) -> dict:
        """The import's record while it is finished and not yet compared, else {}."""
        imp = read_status(self.dir).get("import") or {}
        return imp if imp.get("finished") and not imp.get("checked") else {}

    def _refuse_lost(self, paths) -> None:
        why = "" if self.files_right else lost(self.store, self.dir, paths)
        if why:
            raise LostFiles(why)

    def _rest(self, since: float) -> None:
        """Leave the hub half of the time during long work."""
        self._pause(min(1.0, time.monotonic() - since))

    def _check(self) -> None:
        global _REPAIRS
        self.phase = "checking"
        began, t0 = time.time(), time.monotonic()
        damage = self.store.damage()
        if damage:
            raise Damaged(f"the database is damaged: {damage}")
        paths = sorted(self.store.held().keys() | scan(self.dir).keys())
        same, moving, differences = 0, 0, []
        chats = {Path(p).stem for p in paths if p.startswith("rooms/") and p.count("/") == 1}
        for path in paths:
            if self.closing:
                return
            t = time.monotonic()
            how, what = compare(self.store, self.dir, path, self._drain)
            if how == "same":
                same += 1
            elif how == "moving":
                moving += 1
                if path.startswith("rooms/"):
                    chats.discard(Path(path).stem)      # the room or its messages: not a chat compared
            else:
                differences.append({"path": path, "what": what})
            self._rest(t)
        for path, what in self._project_files_differ():
            differences.append({"path": path, "what": what})
        if self.closing:
            return                          # switched off during the last file
        record_check(self.dir, began, same, moving, differences, time.monotonic() - t0, len(chats))
        imp = self._unchecked()
        history = ""
        if imp and imp["files"]:
            took = imp.get("seconds", 0)
            # A run that was killed did not save its time.
            took = f", copied in {'at least ' * (imp['runs'] > 1)}{took:.0f} s" if took >= 1 else ""
            history = (f"All past history is in the database: {imp['files']:,} files{took}"
                       f"{_copy_place(self.dir)}. ")
        if differences:
            ours = [d["path"] for d in differences if area_of(d["path"])]
            self._refuse_lost(ours)
            self._take([(p, True) for p in ours])
            # A row can be wrong while its file's time and size are right.
            self.store.conn.executemany("DELETE FROM project_files WHERE path=?",
                                        [(d["path"],) for d in differences if d["path"] not in ours])
            self._take_projects()
            self._drain()                   # a file held open by another program is taken again here
            if self.closing:
                return                      # maybe not put right
            _REPAIRS += 1
            _REPAIRED.touch("")
            told = _say(self, f"{history}Comparing the database with the files found {len(differences)} "
                       f"difference{'s' * (len(differences) != 1)} (first: `{differences[0]['path']}`, "
                       f"{differences[0]['what']}; all of them are in "
                       f"[{DIFFERENCES_NAME}]({self.dir / DIFFERENCES_NAME})). This hub stays on its files, which are unharmed; the database "
                       "was put right from them, and is compared again tonight.")
            if told:
                _mark_told(self.dir, "lastCheck", began)
        elif history:
            _say(self, f"{history}Compared with the files, byte for byte: {same:,} the same, no differences"
                       + (f"; {moving:,} in use and not compared, the check tonight takes them" if moving else "")
                       + ". The files stay the master.")
        if imp:
            update_status(self.dir, **{"import": {**imp, "checked": began}})
        self.phase = "on"

    def _project_files_differ(self) -> list[tuple[str, str]]:
        """The project.json files that are not as the database holds them."""
        if PROJECT_FILES is None:
            return []
        bad = []
        for attempt in range(3):            # one may be written this moment
            self._take_projects()
            held = dict(self.store.conn.execute("SELECT path, body FROM project_files"))
            now = {}
            for p in PROJECT_FILES():
                with contextlib.suppress(OSError):
                    if got := _read(p):
                        now[str(p)] = got[1]
            bad = [(p, "the database holds other bytes, or it is on one side only")
                   for p in sorted(held.keys() | now.keys()) if held.get(p) != now.get(p)]
            if not bad or self.closing:
                return []
            time.sleep(0.3)
        return bad

    # -- for the hub

    def flush(self, timeout: float = 30) -> bool:
        """Wait until everything told so far is in (tests, a stop)."""
        with self.cond:
            return self.cond.wait_for(lambda: not self.busy and not self.dirty and not self.want_look
                                      and not self.want_check
                                      or self.phase == "ended", timeout)

    def close(self, timeout: float = 5) -> None:
        self.flush(min(timeout, 2))
        with self.cond:
            self.closing = True
            self.cond.notify_all()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(timeout)


# ---------------------------------------------------------------------------
# The status, kept across restarts
# ---------------------------------------------------------------------------

_STATUS_LOCK = copies.Lock("state_db.status")
_STATUS_WRITES = 0


def read_status(state_dir: Path) -> dict:
    path = Path(state_dir) / STATUS_NAME
    try:
        d = json.loads(durable.read_kept(path))
    except (OSError, ValueError):
        d = durable.read_json(path)     # the copy before it
    return d if isinstance(d, dict) else {}


def status_writes() -> int:
    """How often this program wrote a status: what was read of it before is asked again."""
    return _STATUS_WRITES


def _write_status(state_dir: Path, d: dict) -> None:
    global _STATUS_WRITES
    try:
        durable.write_text(Path(state_dir) / STATUS_NAME, json.dumps(d, indent=1))
    finally:
        _STATUS_WRITES += 1         # after the file: under _STATUS_LOCK


def update_status(state_dir: Path, **fields) -> dict:
    """Change fields of the status (None takes one out)."""
    with _STATUS_LOCK:
        d = {**read_status(state_dir), **fields}
        d = {k: v for k, v in d.items() if v is not None}
        _write_status(state_dir, d)
        return d


def change_status(state_dir: Path, key: str, change) -> dict:
    """Change one field of the status as it stands now: ``change(its dict)``
    gives the new one, with nobody writing the status in between."""
    with _STATUS_LOCK:
        d = read_status(state_dir)
        held = d.get(key)
        d[key] = change(held if isinstance(held, dict) else {})
        _write_status(state_dir, d)
        return d[key]


def _mark_told(state_dir: Path, key: str, at: float) -> None:
    """The PO was told of this stop or this check: the setting's status line says so."""
    if key == "stopped" and _STOP and _STOP[1]["at"] == at:
        _STOP[1]["told"] = True
    with _STATUS_LOCK:
        d = read_status(state_dir)
        if (d.get(key) or {}).get("at") == at:      # not switched off, stopped or checked again meanwhile
            d[key]["told"] = True
            _write_status(state_dir, d)


def record_check(state_dir: Path, began: float, same: int, moving: int, differences: list[dict],
                 seconds: float, chats: int = 0) -> None:
    if differences:
        with open(Path(state_dir) / DIFFERENCES_NAME, "a", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps({"at": began, **d}) + "\n" for d in differences)
    clean = None if differences else read_status(state_dir).get("cleanSince") or began
    update_status(state_dir, cleanSince=clean, lastCheck={
        "at": began, "facts": FACTS[0] if FACTS else None, "seconds": round(seconds, 1), "same": same, "notCompared": moving, "chats": chats,
        "differences": len(differences), "shown": differences[:SHOWN_DIFFERENCES]})


# ---------------------------------------------------------------------------
# The hub's side
# ---------------------------------------------------------------------------

_LOCK = threading.RLock()       # switching on and off
_WRITER: Writer | None = None
_LAST: threading.Thread | None = None      # the thread of the writer started last
_COPYING: object | None = None     # one start's own mark, while it makes the copy
_NEXT_CHECK = 0.0
_STOP: tuple[Path, dict] | None = None     # the last stop: a full disk may not take it into the status file


def _stop_of(state_dir: Path) -> dict:
    """The stop that lasts until a person starts the writing again, or {}."""
    held = _STOP
    if held and held[0] == Path(state_dir):
        return dict(held[1])
    return read_status(state_dir).get("stopped") or {}


LET_GO: list = []               # called when the writing ends: those who hold the database open to read it close it


def _let_go() -> None:
    """Every reader closes the database: Windows renames no open file."""
    for close in LET_GO:
        try:
            close()
        except Exception as e:      # noqa: BLE001 — a reader's trouble is not the writing's
            print(f"[database] a reader did not close it: {e!r}", flush=True)


def note(area: str, room_id: str = "", whole: bool = False) -> None:
    """A record was saved or deleted. ``whole``: a log was written again, not
    only added to. Never raises, never waits for the database."""
    starting, w = _COPYING, _WRITER
    if w is None and starting is None:
        return
    try:                        # none yet: it reads every file when it starts, but another copy may write already
        if w is not None:
            w.note(area, room_id, whole)
    except Exception as e:      # noqa: BLE001 — a save never fails for the database
        _stopped(w, f"{type(e).__name__}: {e}")
    _SAVES.touch(f"{area}|{room_id}|{int(whole)}")


def note_projects() -> None:
    """A project.json was written, made or removed (they lie outside the
    state folder). Never raises."""
    starting, w = _COPYING, _WRITER
    if w is not None:
        w.note_projects()
    if w is not None or starting is not None:
        _SAVES.touch("||0")


def reader(settle_s: float = 0.0) -> tuple[object, "Path"] | None:
    """For one who reads the database now: (the writer, the state folder) when
    all told so far is in, waiting ``settle_s`` for it at most; else None."""
    w = _WRITER
    if w is None or not w.ready or not w.settle(settle_s):
        return None
    return w, w.dir


def folder() -> "Path | None":
    """The state folder whose database is written now, up to date or not."""
    w = _WRITER
    return w.dir if w else None


_REPAIRS = 0


def _repaired_elsewhere(_key: str) -> None:
    global _REPAIRS
    _REPAIRS += 1


# What the other copies of the hub on this state tell each other (copies.py).
# Each has its own writer; a record two of them read is the same twice.
_SAVES = copies.Signal("state_db.saves", (), lambda key: _saved_elsewhere(key))
_REPAIRED = copies.Signal("state_db.repaired", (), _repaired_elsewhere)
# One catch-up or check at a time among the copies, and one full copy of the state.
_ALONE = copies.Lock("state_db.alone", long=True)
_COPY_ALONE = copies.Lock("state_db.copy", long=True)


@contextlib.contextmanager
def _alone(over, lock=_ALONE):
    """Holds ``lock``; one told to end meanwhile (``over()``) stops waiting for it."""
    held = False
    while not held and not over():
        held = lock.acquire(timeout=0.5)
    try:
        yield
    finally:
        if held:
            lock.release()


AGAIN: list = []                # called when another copy started the writing again: the hub's own switch


def _state_elsewhere(what: str) -> None:
    """Another copy stopped the writing (its failure is everybody's: the
    database may be put aside), or a person started it again there."""
    global _WRITER, _STOP
    if what == "stopped":
        with _LOCK:
            w = _WRITER
            if w is None or not read_status(w.dir).get("stopped"):
                return
            _WRITER = None
        w.close()
        _let_go()
    else:
        with _LOCK:
            _STOP = None
        for start in AGAIN:
            start()


# On a thread: closing a writer waits for it.
_STATE = copies.Signal("state_db.state", (), lambda what: threading.Thread(
    target=_state_elsewhere, args=(what,), name="state-database-elsewhere", daemon=True).start())


def _saved_elsewhere(key: str) -> None:
    w = _WRITER
    if w is None:
        return
    area, _, rest = key.partition("|")
    room_id, _, whole = rest.rpartition("|")
    if area:
        w.note(area, room_id, whole == "1")
    else:
        w.note_projects()


def repairs() -> int:
    """How often a check put the database right in this program. What was read
    before is read again then: a repair changes no file's time or size."""
    return _REPAIRS


def _say(w: Writer, text: str) -> bool:
    """Tell the PO; whether they were told."""
    print(f"[database] {text}", flush=True)
    if w.tell_person:
        try:
            return bool(w.tell_person(text))
        except Exception as e:      # noqa: BLE001
            print(f"[database] the PO was not told: {e!r}", flush=True)
    return False


def _was_all_in(status: dict) -> bool:
    """Whether the past history was all in once, by the status alone. A hub
    filled before there was a record of the import has only its catch-up,
    which was written when that was done."""
    imp = status.get("import")
    return bool(imp.get("finished") if imp else status.get("catchUp"))


def _all_in(state_dir: Path, status: dict) -> bool:
    """The same, and the database still holds it: not deleted or put aside since."""
    db = Path(state_dir) / DB_NAME
    if not db.exists() or not _was_all_in(status):
        return False
    try:
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            return conn.execute("SELECT 1 FROM files LIMIT 1").fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _copy_place(state_dir: Path) -> str:
    """Where the full copy is, for a sentence to the PO; "" when none was made."""
    path = (read_status(state_dir).get("copy") or {}).get("path")
    if not path or not Path(path).is_file():
        return ""
    return f" (the full copy of the hub's files made before: [{Path(path).name}]({path}))"


def _damage(e: Exception) -> bool:
    """Whether the database itself is broken: starting again would find the same."""
    return (isinstance(e, Damaged) or "malformed" in str(e)
            or type(e) is sqlite3.DatabaseError)        # "file is not a database"


def _stopped(w: Writer, reason: str, lost: bool = False, again: bool = False) -> None:
    """The database failed: this hub writes its files alone from here on.
    ``lost``: the files did, and the database is kept as it is. ``again``:
    nothing is broken, and the hub starts the writing again itself (:func:`again_by_itself`)."""
    global _WRITER, _STOP
    if _WRITER is not w:
        return              # switched off meanwhile, or stopped already
    at = time.time()
    stop = {"at": at, "reason": reason, **({"lost": True} if lost else {"again": True} if again else {})}
    _STOP = (w.dir, dict(stop))
    _WRITER = None
    with w.cond:
        w.closing = True
        w.cond.notify_all()
    try:
        update_status(w.dir, stopped=stop, cleanSince=None)
        _STATE.touch("stopped")
    except OSError as e:
        print(f"[database] the status was not written: {e!r}", flush=True)
    text = (f"The hub's own files look lost or damaged: {reason}. The database still holds them as they were, so "
            "writing to it stopped before it could follow the files. `ensemble db rebuild --to DIR` writes its "
            "files to an empty folder. If the files are right as they are, start the writing again."
            if lost else
            f"Writing to the database stopped: {reason}. The files are written as before and nothing is lost; "
            + ("the hub starts it again by itself in a few hours." if again else
               "the database stays off on this hub until it is started again.")
            + ("" if _was_all_in(read_status(w.dir)) else
               f" The past history is not all in yet{_copy_place(w.dir)}; started again, it goes on where it was."))

    # Started again by the hub and stopped for the same reason: told once is enough.
    same = bool(w.after) and re.sub(r"\d+", "", w.after) == re.sub(r"\d+", "", reason)

    def tell() -> None:
        _let_go()                   # here: a save that finds the failure waits for no reader
        if same:
            print(f"[database] stopped again: {reason}", flush=True)
        elif _say(w, text):
            try:
                _mark_told(w.dir, "stopped", at)
            except OSError as e:
                print(f"[database] the status was not written: {e!r}", flush=True)
    threading.Thread(target=tell, name="state-database-stopped", daemon=True).start()


def switch(on: bool, state_dir: Path, tell=None, *, by_person: bool = False, files_right: bool = False,
           after: str = "") -> None:
    """Database writing on or off, as the setting says. The first time on, a
    full copy of the state is made before anything is written. A stop after
    a failure lasts over restarts, until a person switches it on again, or
    the hub itself (``after``: why it had stopped)."""
    global _WRITER, _COPYING, _STOP
    if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        return
    state_dir = Path(state_dir)
    with _LOCK:
        if not on:
            w, _WRITER, _COPYING = _WRITER, None, None
            if w:
                w.close()
            _let_go()
            _STOP = None
            if read_status(state_dir):
                update_status(state_dir, copy=None, switchCopy=None, stopped=None, cleanSince=None,
                              startedAgain=None)
            return
        if _WRITER or _COPYING:
            return
        if _stop_of(state_dir):
            if not by_person:
                return
            update_status(state_dir, stopped=None, cleanSince=None, startedAgain=time.time())
            _STOP = None
            _STATE.touch("again")
        mark = _COPYING = object()
    threading.Thread(target=_begin, args=(state_dir, tell, mark, files_right, after), name="state-database-start", daemon=True).start()


def _begin(state_dir: Path, tell, mark: object, files_right: bool = False, after: str = "") -> None:
    global _WRITER, _COPYING, _LAST
    w = Writer(state_dir, tell, files_right)
    w.after = after
    try:
        with _alone(lambda: _COPYING is not mark, _COPY_ALONE):      # another copy of the hub may be making it now
            if _COPYING is not mark:
                return
            status = read_status(state_dir)
            copy = status.get("copy")
            if not _all_in(state_dir, status):
                if copy and not Path(copy["path"]).is_file():
                    copy = None             # no import without its full copy
                _room_for_import(state_dir, copying=not copy)
            if not copy:
                made = full_copy(state_dir)
                print(f"[database] full copy of the hub's files: {made}", flush=True)
                with _LOCK:
                    if _COPYING is not mark:
                        return          # switched off meanwhile: the next switch-on makes its own copy
                    update_status(state_dir, copy={"at": time.time(), "path": str(made), "bytes": made.stat().st_size},
                                  switchCopy=None)      # one of an earlier time does not do for the switches after it
        with _LOCK:
            if _COPYING is not mark:
                return
            w.before, _LAST = _LAST, w.thread
            _WRITER, _COPYING = w, None
            w.thread.start()
    except Exception as e:          # noqa: BLE001 — no copy: nothing is written to the database
        with _LOCK:
            if _COPYING is not mark:
                return
            _COPYING, _WRITER = None, w
        _stopped(w, str(e) if isinstance(e, NoRoom) else f"the full copy of the state could not be made ({e})",
                 again=True)


def again_by_itself(state_dir: Path, tell=None, now: float | None = None) -> bool:
    """Start the writing again AGAIN_S after a failure that broke nothing
    (no room, a locked file); whether it was started. The full copy made
    before is still the one: no new one. Lost files and a damaged database
    wait for a person."""
    stop, now = _stop_of(state_dir), time.time() if now is None else now
    if not stop.get("again") or 0 <= now - (stop.get("at") or 0) < AGAIN_S:
        return False
    switch(True, state_dir, tell, by_person=True, after=stop.get("reason") or "?")
    return True


SWITCH_COPY_S = 86400.0


def switch_copy(state_dir: Path) -> Path:
    """The full copy for a switch the hub makes by itself: the one all of them
    share, however often they are tried. The copy from before the import does
    when it is not a day old; else one more is made."""
    status, now = read_status(state_dir), time.time()
    for key, most in (("switchCopy", None), ("copy", SWITCH_COPY_S)):
        c = status.get(key) or {}
        if c.get("path") and Path(c["path"]).is_file() and (most is None or 0 <= now - c.get("at", 0) < most):
            return Path(c["path"])
    with _alone(lambda: False, _COPY_ALONE):
        made = full_copy(state_dir)
    update_status(state_dir, switchCopy={"at": time.time(), "path": str(made), "bytes": made.stat().st_size})
    return made


def start_again(state_dir: Path, tell=None) -> str:
    """After a failure: a damaged database is put aside and filled again from
    the files. After lost files it is the person's word that the files are
    right. Returns why not, "" when it was started."""
    state_dir = Path(state_dir)
    with _LOCK:
        if _WRITER or _COPYING:
            return "It is writing already."
        if _LAST and _LAST.is_alive():
            _LAST.join(5)
            if _LAST.is_alive():
                return "Not started: the last writing is still ending. Try again in a minute."
        files_right = bool(_stop_of(state_dir).get("lost"))
        db = state_dir / DB_NAME
        if db.exists():
            try:
                store = Store(db)
                try:
                    damage = store.damage()
                finally:
                    store.close()
            except NewerDatabase as e:
                return f"Not started: {e}."
            except sqlite3.OperationalError as e:
                if "malformed" not in str(e):
                    return f"Not started: {e}."
                damage = str(e)
            except sqlite3.DatabaseError as e:
                damage = str(e)
            if damage:
                _let_go()
                _put_aside(db)
        try:
            switch(True, state_dir, tell, by_person=True, files_right=files_right)
        except OSError as e:        # the disk is still full
            return f"Not started: {e}."
    return ""


def _put_aside(db: Path) -> None:
    stamp = int(time.time())
    for end in ("", "-wal", "-shm"):
        p = db.with_name(db.name + end)
        if p.exists():
            p.replace(db.with_name(f"{db.name}.damaged-{stamp}{end}"))


def stop() -> None:
    """The hub ends: what was told goes in first (a restart reads the rest)."""
    global _WRITER, _COPYING, _STOP
    with _LOCK:
        w, _WRITER, _COPYING, _STOP = _WRITER, None, None, None
    if w:
        w.close()
    _let_go()


def check_now() -> bool:
    """Compare every file now; False when nothing is being written."""
    w = _WRITER
    if w is None:
        return False
    with w.cond:
        w.want_check = True
        w.cond.notify_all()
    return True


def _next_check(after: float) -> float:
    d = datetime.datetime.fromtimestamp(after)
    at = d.replace(hour=CHECK_HOUR, minute=0, second=0, microsecond=0)
    if at <= d:
        at += datetime.timedelta(days=1)
    return at.timestamp()


def maybe_tick(now: float | None = None) -> None:
    """The nightly check: once a day, the first tick after CHECK_HOUR; a hub
    that was off at that hour makes it up when it is on."""
    global _NEXT_CHECK
    w = _WRITER
    if w is None or not w.ready:
        return
    now = time.time() if now is None else now
    status = read_status(w.dir)
    last = max((status.get("lastCheck") or {}).get("at") or 0, (status.get("copy") or {}).get("at") or 0, _NEXT_CHECK)
    if now >= _next_check(last) and check_now():
        _NEXT_CHECK = now       # asked: not again while it runs


def may_read() -> bool:
    """Whether the database may be read on this hub: it is written,
    every file is in, and the last check found all of it the same."""
    w = _WRITER
    return bool(w and w.ready and read_status(w.dir).get("cleanSince"))


def health(state_dir: Path) -> dict:
    """How it stands, for /api/health and the setting's status line."""
    w, status, stop = _WRITER, read_status(state_dir), _stop_of(state_dir)
    state = "copying" if _COPYING else w.phase if w else "stopped" if stop else "off"
    if state == "on" and w.want_check:
        state = "checking"          # asked for just now, about to begin
    out = {"state": state}
    if state != "off":
        # A check from before the writing was last started says nothing about now.
        began = max((status.get("copy") or {}).get("at") or 0, status.get("startedAgain") or 0)
        if ((status.get("lastCheck") or {}).get("at") or 0) < began:
            status.pop("lastCheck", None)
        out.update({k: status[k] for k in ("lastCheck", "cleanSince", "catchUp", "copy", "import") if k in status})
        if state == "filling" and "import" in out:
            out["import"]["done"] = w.done
        if state == "stopped":
            out["stopped"] = stop
            out.pop("cleanSince", None)
        out["mayRead"] = may_read()
        try:
            out["bytes"] = (Path(state_dir) / DB_NAME).stat().st_size
        except OSError:
            pass
    return out


# ---------------------------------------------------------------------------
# The full copy before a switch
# ---------------------------------------------------------------------------

# Not state: logs, caches, what is made again at a start, the copies
# themselves, and the code of an Ensemble installed in the state folder. Nor the
# video captures (#510): one that is deleted must be nowhere, and each is large; nor what reads them.
# Nor what the copies of the hub share (copies.py): reading its file of locks lets go of every lock this copy holds.
COPY_SKIP = {copies.FOLDER, "captures", "capture-tools", "logs", "backups", "cache", "bin", "rtk", "reader", "_launch", "_mcp", "__pycache__", "_rename_workspace",
             "agents", "backends", "docs", "hooks", "packaging", "relay", "skills", "static", "tests", "tools"}
TURNS = "cache/turns.sqlite3"       # the only text left of deleted transcripts (turnstore.py)


COPY_NAME = re.compile(r"before-database-\d{8}-\d{6}\.tar\.gz")
LEFT_OVER = re.compile(r"(before-database-\d{8}-\d{6}\.tar\.gz)\.(?:part|turns(?:-journal|-wal|-shm)?)")


def _clear_left_over(folder: Path) -> None:
    """Remove what a copy cut off by a stop left in ``backups/``: only files
    with this feature's own names, and none of a copy still being made."""
    left: dict[str, list[Path]] = {}
    for p in folder.iterdir():
        m = LEFT_OVER.fullmatch(p.name)
        if m and stat.S_ISREG(p.lstat().st_mode):
            left.setdefault(m[1], []).append(p)
    for name, files in left.items():
        part = folder / f"{name}.part"
        try:
            with open(part, "rb+") if part in files else contextlib.nullcontext() as f:
                if f and os.name != "nt" and not _try_lock(f, shared=False):
                    continue            # another copy is being made
            for p in sorted(files):     # .part first: Windows removes no open file
                p.unlink(missing_ok=True)
        except OSError as e:
            print(f"[database] {name}: what a stopped copy left was not removed: {e}", flush=True)


def _drop_old_copies(folder: Path, new: Path) -> None:
    """Keep the newest full copies, ``new`` (whole by now) always among them."""
    old = sorted((p for p in folder.iterdir() if COPY_NAME.fullmatch(p.name) and p.name != new.name
                  and stat.S_ISREG(p.lstat().st_mode)), key=lambda p: p.name, reverse=True)
    for p in old[KEEP_COPIES - 1:]:
        try:
            p.unlink(missing_ok=True)
        except OSError as e:
            print(f"[database] the old copy {p.name} was not removed: {e}", flush=True)


def _mode(p: Path) -> int:
    """What ``p`` is (0: deleted meanwhile). Raises when that cannot be seen,
    where ``is_file()`` would say no and the copy leave it out."""
    try:
        return p.stat().st_mode
    except FileNotFoundError:
        if p.is_symlink():
            raise RuntimeError(f"{p} is a link to something that is not there") from None
        return 0


def _copied(state_dir: Path) -> list[Path]:
    """The files of the full copy. A folder that is a link is followed; one
    that cannot be read, and a link to nothing, raise."""
    def fail(e: OSError):
        raise e
    out = []
    for e in sorted(state_dir.iterdir()):
        if e.name in COPY_SKIP or e.name.startswith(("pty-", DB_NAME, TRACE)) or e.suffix == ".tmp":
            continue
        mode = _mode(e)
        if stat.S_ISREG(mode):
            out.append(e)
        elif stat.S_ISDIR(mode):
            for root, dirs, files in os.walk(e, onerror=fail, followlinks=True):
                above = [str(state_dir), *(str(p) for p in Path(root).parents if p.is_relative_to(e))]
                if os.path.realpath(root) in map(os.path.realpath, above):
                    dirs.clear()            # a link back to a folder it is in
                    continue
                out += [Path(root) / f for f in sorted(files) if not f.endswith(".tmp")]
    return [p for p in out if stat.S_ISREG(_mode(p))]


def _copy_bytes(state_dir: Path, files: list[Path]) -> int:
    """What a full copy of ``files`` takes at most: the turn index is there twice for a moment."""
    return sum((_stat(p) or (0, 0))[1] for p in files) + (_stat(state_dir / TURNS) or (0, 0))[1] * 2


def _room_for_import(state_dir: Path, copying: bool) -> None:
    """Raises when the disk has no room for the import: the database, about
    DB_PER_BYTE times the files it holds, and the full copy when it is still to be made."""
    size = (_stat(state_dir / DB_NAME) or (0, 0))[1]
    need = max(0, DB_PER_BYTE * sum(s for _, s in scan(state_dir).values()) - size)
    if copying:
        need += _copy_bytes(state_dir, _copied(state_dir))
    free = shutil.disk_usage(state_dir).free
    if free < need + 2 ** 30:
        raise NoRoom("not enough free space to copy the past history in: "
                     f"{(need + 2 ** 30) / 1e9:.1f} GB needed{', the full copy first included' if copying else ''}, {free / 1e9:.1f} GB free")


def full_copy(state_dir: Path, dest: Path | None = None) -> Path:
    """The hub's whole state in one archive (readable by this user only):
    ``backups/before-database-<time>.tar.gz``, where the newest KEEP_COPIES
    stay. Raises when it is not whole."""
    state_dir, usual = Path(state_dir), dest is None
    dest = Path(dest or state_dir / "backups" / f"before-database-{time.strftime('%Y%m%d-%H%M%S')}.tar.gz")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if usual:
        _clear_left_over(dest.parent)
    must = scan(state_dir)
    files = _copied(state_dir)
    turns = state_dir / TURNS
    need = _copy_bytes(state_dir, files)
    free = shutil.disk_usage(dest.parent).free
    if free < need + 2 ** 30:
        raise RuntimeError(f"not enough free space: {need / 1e9:.1f} GB to copy, {free / 1e9:.1f} GB free")
    part = dest.with_name(dest.name + ".part")
    names, big, mine = [], dest.with_name(dest.name + ".turns"), None
    try:
        with os.fdopen(os.open(part, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600), "wb") as out:
            if os.name != "nt":         # locked until it has its name: no other copy clears it away
                mine = os.fdopen(os.dup(out.fileno()), "wb")
                with contextlib.suppress(OSError):
                    _try_lock(mine, shared=False)
            with tarfile.open(fileobj=out, mode="w:gz", compresslevel=1) as tar:
                def add(p: Path, name: str) -> None:
                    # Its bytes first: a file that changes meanwhile cannot tear the archive.
                    try:
                        data, info = p.read_bytes(), tar.gettarinfo(str(p), name)
                    except FileNotFoundError:
                        return
                    if not info.isreg():        # a second link to a file: stored as a file
                        info.type, info.linkname = tarfile.REGTYPE, ""
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                    names.append(name)
                for p in files:
                    add(p, p.relative_to(state_dir).as_posix())
                if turns.exists():
                    os.close(os.open(big, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600))
                    src = sqlite3.connect(turns.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
                    try:
                        dst = sqlite3.connect(big)
                        try:
                            src.backup(dst)
                        finally:
                            dst.close()
                    finally:
                        src.close()
                    add(big, TURNS)
            out.flush()
            os.fsync(out.fileno())
        with tarfile.open(part, "r:gz") as tar:
            if [m.name for m in tar] != names:
                raise RuntimeError("the archive does not read back whole")
        missing = sorted(p for p in must.keys() - set(names) if _stat(state_dir / p))
        if missing:
            raise RuntimeError(f"{len(missing)} files are not in the archive (first: {missing[0]})")
        part.replace(dest)
    finally:
        if mine:
            mine.close()
        part.unlink(missing_ok=True)
        big.unlink(missing_ok=True)
    if usual:
        _drop_old_copies(dest.parent, dest)
    return dest


# ---------------------------------------------------------------------------
# The way back
# ---------------------------------------------------------------------------

def _folder(path: Path) -> None:
    """``path`` made, with what is missing above it, for this user only."""
    if not path.is_dir():
        _folder(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)


def _put(path: Path, data: bytes, mtime: int) -> None:
    """Readable by this user only, as the database is: chats and tokens."""
    _folder(path.parent)
    tmp = path.with_name(path.name + ".rebuild.tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.utime(tmp, ns=(mtime, mtime))
    os.replace(tmp, path)


def rebuild(db: Path, out_dir: Path) -> dict:
    """Write every file the database holds into ``out_dir``, from the database
    alone: {"files", "bytes"}. ``out_dir`` must be empty or not there."""
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise RuntimeError(f"{out_dir} is not empty")
    store, n, size = Store(Path(db), read_only=True), 0, 0
    try:
        damage = store.damage()
        if damage:
            raise Damaged(f"the database is damaged: {damage}")
        store.conn.execute("BEGIN")         # one moment of a database that is being written
        for path, (mtime, _size) in sorted(store.held().items()):
            data = store.content(path)
            if data is None:
                raise RuntimeError(f"the database lists {path} but not what it holds")
            _put(out_dir / path, data, mtime)
            n, size = n + 1, size + len(data)
    finally:
        store.close()
    return {"files": n, "bytes": size}


def rebuild_in_place(state_dir: Path, *, force: bool = False, hub_stopped: bool = False) -> dict:
    """The state's files from its database, with the hub stopped. A file that
    changes goes to ``backups/before-rebuild-<time>/`` first; one the database
    does not hold is left where it is and named. Refuses when a file is newer
    than its rows, unless ``force``; and unless no hub runs on this folder
    (``hub_stopped``: a person says so, for when the hub's trace is gone)."""
    state_dir = Path(state_dir)
    with _no_hub(state_dir, hub_stopped):
        return _rebuild_in_place(state_dir, force)


def _rebuild_in_place(state_dir: Path, force: bool) -> dict:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    made, kept = state_dir / f"rebuild-{stamp}", state_dir / "backups" / f"before-rebuild-{stamp}"
    try:
        out = rebuild(state_dir / DB_NAME, made)
        new, disk = scan(made), scan(state_dir)
        newer = sorted(p for p, st in disk.items() if p not in new or st[0] > new[p][0])
        change = [p for p in sorted(new) if p not in disk or (made / p).read_bytes() != (state_dir / p).read_bytes()]
        old = [p for p in newer if p in change or p not in new]
        if old and not force:
            raise RuntimeError(f"{len(old)} files are newer than the database or not in it (first: {old[0]}); "
                               "the files were left alone. --force writes the database's over them")
        # Logs before their room files: a stop between the two leaves a room that reads.
        for p in sorted(change, key=lambda p: not p.endswith(".jsonl")):
            if p in disk:
                _folder((kept / p).parent)
                shutil.copy2(state_dir / p, kept / p)
            _put(state_dir / p, (made / p).read_bytes(), new[p][0])
    finally:
        shutil.rmtree(made, ignore_errors=True)
    return {**out, "written": len(change), "kept": str(kept) if kept.exists() else "",
            "notHeld": sorted(p for p in disk if p not in new)}


_RUNNING = None             # this hub's open trace: the lock ends with the process, however it ends
_SLOTS = 64


def _try_lock(f, shared: bool) -> bool:
    """Lock an open file, shared by hubs or for a rebuild alone; False when
    another holds it. OSError where the file system has no locks."""
    if os.name != "nt":
        import fcntl
        try:
            fcntl.flock(f.fileno(), (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
    # Windows has no shared lock here: each hub takes one byte, a rebuild all.
    import msvcrt
    for at in range(_SLOTS) if shared else (0,):
        f.seek(at)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1 if shared else _SLOTS)
            return True
        except OSError as e:
            if e.errno not in (errno.EACCES, errno.EDEADLK):
                raise
    return False


def mark_running(state_dir: Path, wait: float = 15) -> bool:
    """The hub, at its start: hold TRACE locked until this process ends, however
    it was started and on whatever port. Waits for a rebuild that is writing.
    When it cannot, the trace is removed: a rebuild is then unsure, and refuses."""
    global _RUNNING
    if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        return False                # a probe beside the hub: it writes no state
    path = Path(state_dir) / TRACE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        end = time.monotonic() + wait
        while True:
            f = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "rb+", buffering=0)
            try:
                if _try_lock(f, shared=True) and _same_file(f, path):
                    _RUNNING, f = f, None
                    return True
            finally:
                if f:
                    f.close()
            if time.monotonic() >= end:
                raise RuntimeError("a rebuild of the files has not ended")
            time.sleep(0.1)
    except (OSError, RuntimeError) as e:
        print(f"[database] the hub left no trace that it runs ({e}): `ensemble db rebuild --in-place` will refuse",
              flush=True)
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)
        return False


def _same_file(f, path: Path) -> bool:
    try:
        return os.path.samestat(os.fstat(f.fileno()), path.stat())
    except FileNotFoundError:
        return False


@contextlib.contextmanager
def _no_hub(state_dir: Path, said: bool):
    """No hub runs on this state folder, and none starts writing until the end.
    Raises when one runs, or when that cannot be told and no person ``said`` it."""
    running = "the hub is running: stop it first"
    if hub_answers(state_dir):
        raise RuntimeError(f"{running} (something answers on the port in {state_dir / 'server.port'}, or on the usual one)")
    path, made = state_dir / TRACE, False
    unsure = ("it cannot be told whether a hub is running on this folder ({}), so the files were left alone. "
              "`rebuild --to DIR` writes them to an empty folder. When you are sure that no hub runs, add --hub-stopped")
    if not path.exists():
        if not said:
            raise RuntimeError(unsure.format(f"{path} is gone"))
        made = True
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "rb+", buffering=0) as f:
            try:
                free = _try_lock(f, shared=False)
            except OSError as e:
                if not said:
                    raise RuntimeError(unsure.format(e)) from e
                free = True
            if not free:
                raise RuntimeError(f"{running} (it holds {path})")
            yield
    finally:
        if made:                    # not a hub's own: the next rebuild must not trust it
            path.unlink(missing_ok=True)


def hub_answers(state_dir: Path) -> bool:
    """Whether a hub may be running on the port this state folder's hub was last
    on. Only a refused connection says no: a hub that is busy answers late."""
    try:
        port = int((Path(state_dir) / "server.port").read_text().strip())
    except (OSError, ValueError):
        if Path(state_dir).resolve() != (Path.home() / ".ensemble").resolve():
            return False
        port = int(os.environ.get("ENSEMBLE_PORT") or 8765)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=HUB_ANSWER_S) as r:
            return "pid" in json.loads(r.read())
    except OSError as e:
        return not isinstance(getattr(e, "reason", e), ConnectionRefusedError)
    except ValueError:
        return True


def roundtrip(state_dir: Path) -> dict:
    """Files, database, files: a new database from ``state_dir`` (only read),
    files from it, and every byte compared. A running hub writes meanwhile: a
    file that changed since it was read is counted (``moving``), not compared."""
    state_dir = Path(state_dir)
    with tempfile.TemporaryDirectory(prefix="ens-roundtrip-") as tmp:
        t0 = time.monotonic()
        store = Store(Path(tmp) / DB_NAME)
        try:
            paths = sorted(scan(state_dir))
            store.conn.execute("BEGIN")
            for path in paths:
                store.take(state_dir, path)
            store.conn.execute("COMMIT")
            t1 = time.monotonic()
            columns = [f"{p}: {said}" for p in paths if (said := store.columns_differ(p))]
            raw = [p for p, in store.conn.execute("SELECT path FROM files WHERE raw IS NOT NULL")]
            counts = {t: store.conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                      for t in ("chats", "messages", "points", "projects", "records")}
            held = store.held()
        finally:
            store.close()
        t2 = time.monotonic()
        out = rebuild(Path(tmp) / DB_NAME, Path(tmp) / "files")
        t3 = time.monotonic()
        wrong, moving = columns, 0
        for path in paths:
            now, back = _read(state_dir / path), _read(Path(tmp) / "files" / path)
            if now is None or now[0] != held.get(path):
                moving += 1
            elif back is None or now[1] != back[1]:
                wrong.append(f"{path}: other bytes")
        extra = [p.relative_to(Path(tmp) / "files").as_posix() for p in (Path(tmp) / "files").rglob("*") if p.is_file()]
        wrong += [f"{p}: not in the state" for p in sorted(set(extra) - set(paths))]
        return {**out, "moving": moving, "rows": counts, "keptAsBytes": raw, "databaseBytes": (Path(tmp) / DB_NAME).stat().st_size,
                "fillSeconds": round(t1 - t0, 1), "rebuildSeconds": round(t3 - t2, 1), "wrong": wrong}


# ---------------------------------------------------------------------------
# From a shell
# ---------------------------------------------------------------------------

def _check_from_shell(state_dir: Path) -> int:
    store = Store(state_dir / DB_NAME, read_only=True)
    bad = moving = n = 0
    try:
        if store.damage():
            print(f"the database is damaged: {store.damage()}")
            return 1
        for path in sorted(store.held().keys() | scan(state_dir).keys()):
            how, what = compare(store, state_dir, path, wait=1.0 if hub_answers(state_dir) else 0)
            n, moving = n + 1, moving + (how == "moving")
            if how == "differs":
                bad += 1
                print(f"{path}: {what}")
    finally:
        store.close()
    print(f"{n} files, {bad} different, {moving} not compared (being written)")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ensemble db", description="The database beside the hub's files.")
    ap.add_argument("--state", type=Path, default=Path.home() / ".ensemble", help="the state folder (~/.ensemble)")
    sub = ap.add_subparsers(dest="do", required=True)
    sub.add_parser("status", help="how it stands")
    sub.add_parser("check", help="compare every file with the database (reads only)")
    back = sub.add_parser("rebuild", help="the way back: write the files from the database")
    where = back.add_mutually_exclusive_group(required=True)
    where.add_argument("--to", type=Path, help="an empty folder")
    where.add_argument("--in-place", action="store_true", help="the state folder itself, with the hub stopped")
    back.add_argument("--force", action="store_true", help="in place: also over files newer than the database")
    back.add_argument("--hub-stopped", action="store_true",
                      help="in place: you are sure that no hub runs, when that cannot be told")
    copy = sub.add_parser("copy", help="the whole state in one archive")
    copy.add_argument("--to", type=Path)
    sub.add_parser("roundtrip", help="files, database, files: compare every byte (reads only)")
    a = ap.parse_args(argv)
    try:
        if a.do == "status":
            print(json.dumps(read_status(a.state) or {"state": "never on"}, indent=1))
        elif a.do == "check":
            return _check_from_shell(a.state)
        elif a.do == "rebuild":
            print(json.dumps(rebuild_in_place(a.state, force=a.force, hub_stopped=a.hub_stopped) if a.in_place
                             else rebuild(a.state / DB_NAME, a.to), indent=1))
        elif a.do == "copy":
            print(full_copy(a.state, a.to))
        else:
            got = roundtrip(a.state)
            print(json.dumps(got, indent=1))
            return 1 if got["wrong"] else 0
    except (OSError, RuntimeError, sqlite3.Error) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

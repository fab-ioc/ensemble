"""The text turns of each agent transcript, kept on disk across restarts (#247).

A PO's chat spans hundreds of transcripts (374 MB for one, measured
2026-10-19), and a hub that has just started read them all again before it
could show the chat: 2-4 s of parsing per open kind.  This keeps what
``dashboard._claude_text_turns`` made of each file, keyed by its path, size
and modification time, and by the parser's own source so a change to the
parser reads every file afresh.  Derived data while the transcript is there:
every failure reads the transcript instead.  Once a transcript is deleted
(Free disk space takes a PO's past conversations, #260), its row is the only
copy of that chat's text, and the hub reads it from here (#265, :func:`kept`):
a row is never deleted with its file.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import zlib
from pathlib import Path

_LOCK = threading.Lock()
_CONN: dict[str, sqlite3.Connection] = {}
_LAST_PUT: dict[str, float] = {}
# A live transcript grows every few seconds: store it at most this often (a
# cold read then parses that one file again, not all of them).
PUT_EVERY = 30.0
# The rows, listed at once: {db: (connection, its total_changes, listed at,
# {path: (size, mtime)})}. ``has`` is asked of every past session of
# a chat, hundreds in a row from several threads, and a query each (which gives
# the interpreter away, holding _LOCK) made them queue for seconds (ED-535).
# Listed again after any change through this connection, and every PATHS_S for
# another process's.
_PATHS: dict[str, tuple] = {}
PATHS_S = 5.0
_OWN: dict[str, int] = {}       # db -> the changes ``put`` made through its connection
_PUTS: dict[str, int] = {}      # path -> how often ``put`` stored it


def version_of(*sources: str) -> str:
    return hashlib.sha1("\0".join(sources).encode("utf-8")).hexdigest()[:16]


def _conn(db: Path) -> sqlite3.Connection:
    key = str(db)
    conn = _CONN.get(key)
    if conn is None:
        if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
            # The spare-port hub shares the live profile. SQLite's usual
            # open can create the database, WAL or SHM, and its damage path
            # can replace a database that the real hub has open. A read-only
            # immutable view is enough for the preflight's list probes;
            # rows still in the WAL are parsed from their transcripts.
            conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1",
                                   uri=True, timeout=2, check_same_thread=False)
            _CONN[key] = conn
            return conn
        db.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = _open(db)
        except sqlite3.OperationalError:
            raise           # busy or locked (another hub writing): parse this time
        except sqlite3.DatabaseError:
            # Not a database (a torn copy, another program's file): it holds
            # nothing that cannot be read again from the transcripts. A file
            # another process has open is left (Windows refuses the unlink,
            # OSError: parsed this time); its WAL goes only with it.
            if not _corrupt(db):
                raise
            # Kept aside, not deleted: it may hold the only text of a deleted transcript.
            db.replace(db.with_name(f"{db.name}.damaged-{int(time.time())}"))
            for p in (db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
                p.unlink(missing_ok=True)
            conn = _open(db)
        _CONN[key] = conn
    return conn


def _corrupt(db: Path) -> bool:
    """Whether ``db`` is surely no store: not an SQLite file, or one its own
    integrity check fails. A lock or busy error is no proof."""
    try:
        with db.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                return True
    except OSError:
        return False
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            return conn.execute("PRAGMA quick_check").fetchone()[0] != "ok"
        finally:
            conn.close()
    except sqlite3.OperationalError:
        return False
    except sqlite3.DatabaseError:
        return True


def _open(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db, timeout=2, check_same_thread=False)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("CREATE TABLE IF NOT EXISTS turns (path TEXT PRIMARY KEY, size INTEGER, "
                     "mtime INTEGER, ver TEXT, data BLOB)")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def get(db: Path, path: str, sig: tuple[int, int], ver: str) -> list[dict] | None:
    """The turns stored for ``path`` at ``sig`` by parser ``ver``, or None."""
    try:
        with _LOCK:
            row = _conn(db).execute("SELECT size, mtime, ver, data FROM turns WHERE path=?",
                                    (path,)).fetchone()
        if not row or (row[0], row[1]) != tuple(sig) or row[2] != ver:
            return None
        out = json.loads(zlib.decompress(row[3]))
        return out if isinstance(out, list) else None
    except (OSError, sqlite3.Error, zlib.error, ValueError):
        return None


def _listed(db: Path, anew: bool = False) -> tuple:
    """The entry of _PATHS for ``db``, listed again when it is old."""
    key = str(db)

    def holds(hit) -> bool:
        return (hit is not None and _CONN.get(key) is hit[0] and hit[0].total_changes == hit[1]
                and time.monotonic() - hit[2] <= PATHS_S)
    hit = _PATHS.get(key)
    if anew or not holds(hit):
        with _LOCK:
            hit = _PATHS.get(key)           # listed while this one waited for the lock?
            if anew or not holds(hit):
                conn = _conn(db)
                changes, at = conn.total_changes, time.monotonic()
                # One value, not a row at a time (state_db.in_one_step).
                rows = json.loads(conn.execute(
                    "SELECT json_group_array(json_array(path, size, mtime)) FROM turns").fetchone()[0])
                hit = _PATHS[key] = (conn, changes, at, {p: (size, mtime) for p, size, mtime in rows})
    return hit


def kept(db: Path) -> dict[str, tuple[str, int, int]]:
    """Every stored file by its name without ``.jsonl`` (a session id):
    ``{name: (path, size, mtime_ns)}``. A file deleted since (Free disk
    space, #260) keeps its row: its text is read from here (#265)."""
    out: dict[str, tuple[str, int, int]] = {}
    try:
        rows = _listed(db, anew=True)[3].copy()     # ``has`` answers from this listing too
    except (OSError, sqlite3.Error, ValueError):
        return out
    for path, (size, mtime) in rows.items():
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        if name.endswith(".jsonl"):
            out[name[:-6]] = (path, size, mtime)
    return out


def has(db: Path, path: str) -> bool:
    """Whether a row for ``path`` is stored. A "no" is asked of the database
    itself: another process may have stored it since the listing."""
    try:
        if path in _listed(db)[3]:
            return True
        with _LOCK:
            return _conn(db).execute("SELECT 1 FROM turns WHERE path=?", (path,)).fetchone() is not None
    except (OSError, sqlite3.Error, ValueError):
        return False


def state(db: Path, path: str) -> tuple | None:
    """Changes when the row of ``path`` does: ``put`` stored it, anything but
    ``put`` wrote to the store through this connection, or (seen within
    PATHS_S) another process stored another reading of the file. What was read
    from the row holds while this is the same. None: not known."""
    key = str(db)
    try:
        conn, _, _, rows = _listed(db)
        return conn, conn.total_changes - _OWN.get(key, 0), _PUTS.get(path, 0), rows.get(path)
    except (OSError, sqlite3.Error, ValueError):
        return None


def reads(db: Path, path: str) -> bool:
    """Whether the row for ``path`` is there and whole (its checksum), without
    making turns of it."""
    try:
        with _LOCK:
            row = _conn(db).execute("SELECT data FROM turns WHERE path=?", (path,)).fetchone()
        return bool(row) and zlib.decompress(row[0])[:1] == b"["
    except (OSError, sqlite3.Error, zlib.error, TypeError):
        return False


def get_kept(db: Path, path: str) -> list[dict] | None:
    """The turns stored for ``path`` whatever the file and the parser are
    now: for a file that is gone, the best there is."""
    try:
        with _LOCK:
            row = _conn(db).execute("SELECT data FROM turns WHERE path=?", (path,)).fetchone()
        out = json.loads(zlib.decompress(row[0])) if row else None
        return out if isinstance(out, list) else None
    except (OSError, sqlite3.Error, zlib.error, ValueError):
        return None


def put(db: Path, path: str, sig: tuple[int, int], ver: str, turns: list[dict],
        *, force: bool = False) -> bool:
    """Store ``turns``; skipped (False) for a file stored under PUT_EVERY ago."""
    if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        return False
    now = time.monotonic()
    if not force and now - _LAST_PUT.get(path, -PUT_EVERY) < PUT_EVERY:
        return False
    try:
        blob = zlib.compress(json.dumps(turns, ensure_ascii=False, separators=(",", ":"))
                             .encode("utf-8"), 3)
        with _LOCK:
            conn = _conn(db)
            listed, before = _PATHS.get(str(db)), conn.total_changes
            with conn:
                # Two hubs on one home may store one file: an older reading
                # never replaces a newer one of the same parser.
                conn.execute("INSERT INTO turns(path, size, mtime, ver, data) VALUES (?, ?, ?, ?, ?) "
                             "ON CONFLICT(path) DO UPDATE SET size=excluded.size, mtime=excluded.mtime, "
                             "ver=excluded.ver, data=excluded.data WHERE turns.ver != excluded.ver "
                             "OR excluded.mtime > turns.mtime "
                             "OR (excluded.mtime = turns.mtime AND excluded.size >= turns.size)",
                             (path, sig[0], sig[1], ver, blob))
            _PUTS[path] = _PUTS.get(path, 0) + 1
            _OWN[str(db)] = _OWN.get(str(db), 0) + conn.total_changes - before
            if listed is not None and listed[0] is conn and listed[1] == before:
                if conn.total_changes != before:    # else an older reading: not stored
                    listed[3][path] = tuple(sig)
                _PATHS[str(db)] = (conn, conn.total_changes, *listed[2:])
            _LAST_PUT[path] = now
        return True
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return False


def close() -> None:
    with _LOCK:
        for conn in _CONN.values():
            try:
                conn.close()
            except sqlite3.Error:
                pass
        _CONN.clear()
        _PATHS.clear()
        _OWN.clear()
        _LAST_PUT.clear()

"""The hub's expensive first reads, kept for the next hub (ED-227).

The task list rows, the transcript index and the PO thread builds are saved
from memory every few minutes while they change, and when a restart is asked
for. The next hub takes them as a first answer, however old: the rows are
shown at once while the hub reads the list again, a transcript found through
the index is checked to exist, and each thread build carries the signature
of what it was built from, which threads.build compares before using it. So
a hub that crashed, or a machine that lost power, starts from the last save
instead of from nothing.

Most restarts bring new code (ED-523: every one of 25 in a row, each of which
threw the whole file away), so what other Python code made is still a first
answer: ``sameCode`` is then False and the hub makes each part again behind
it. A part whose *shape* changed is refused by its own number below.

The parts lie in a small database of their own, in pieces of some hundred rows
(ED-540: as one file, 84 MB were encoded and written again every five minutes
for a few changed rows, and the hub stood still meanwhile). A save writes the
pieces that changed, in one transaction: a power cut leaves the save before it.
The one file of earlier code is read once, and goes with the first save. After
a return to that code it is newer than the database, and the newer one is read.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

import durable

FORMAT = 4
# Raise one when what the code before saved of that part must not be shown, not
# even until it is made again: this code cannot read it (its shape), or the
# rules it was made by put things where they must no longer be seen. A thread
# build's fields are pinned by tests/test_file_threads.py; a task list row
# is pinned by none: raise ROWS_FORMAT when a reader needs a field it had not.
ROWS_FORMAT = 2         # 2: each list with when it was read (ED-523)
THREADS_FORMAT = 1
_CODE_VERSION = ""


def _code_version() -> str:
    """The Python code this process runs, read once: a merge into the
    checkout under a running hub does not change the code that made its rows."""
    global _CODE_VERSION
    if _CODE_VERSION:
        return _CODE_VERSION
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    paths = sorted(p for p in root.rglob("*.py")
                   if not any(part in {"tests", ".venv", "build", "dist", "__pycache__"}
                              for part in p.relative_to(root).parts))
    for file in paths:
        digest.update(str(file.relative_to(root)).encode("utf-8"))
        digest.update(file.read_bytes().replace(b"\r\n", b"\n"))
    _CODE_VERSION = digest.hexdigest()[:16]
    return _CODE_VERSION


def _codex_home(home: Path) -> Path:
    return Path(os.environ.get("CODEX_HOME") or home / ".codex").resolve()


def _encode(value):
    if isinstance(value, tuple):
        return {"__tuple__": [_encode(x) for x in value]}
    if isinstance(value, set):
        return {"__set__": [_encode(x) for x in sorted(value, key=repr)]}     # the same set, the same bytes
    if isinstance(value, Path):
        return {"__path__": str(value)}
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_encode(x) for x in value]
    return value


def _decode(value):
    if isinstance(value, dict):
        if "__tuple__" in value:
            return tuple(_decode(x) for x in value["__tuple__"])
        if "__set__" in value:
            return set(_decode(x) for x in value["__set__"])
        if "__path__" in value:
            return Path(value["__path__"])
        return {k: _decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode(x) for x in value]
    return value


def path(state: Path) -> Path:
    return state / "cache" / "restart-warm.sqlite3"


def old_path(state: Path) -> Path:
    """The one file of the code before ED-540."""
    return state / "cache" / "restart-warm.json"


BUSY_S = 5              # how long to wait for another hub that has the database
PIECE = 200             # entries of a long list or dict kept in one row
_SIG = "(sig)"          # the field of a chat's build that holds its signature
_ROOM = "room/"
_LOCK = threading.Lock()
# What the database holds, as far as this process knows: ``token`` of the last
# save, each chat's :func:`build_key`, and the balloons of its build, to tell
# the changed ones without encoding them all.
_HELD: dict = {"path": "", "token": "", "keys": {}, "recs": {}}
_ANEW: set[str] = set()         # databases that could not be read: the next save makes them anew

_TABLES = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS piece (part TEXT NOT NULL, field TEXT NOT NULL, n INTEGER NOT NULL,
    kind TEXT NOT NULL, digest BLOB NOT NULL, body TEXT NOT NULL, UNIQUE (part, field, n));
"""


def _open(file: Path) -> sqlite3.Connection:
    # isolation_level None: the transactions are the ones written here.
    return sqlite3.connect(file, timeout=BUSY_S, isolation_level=None)


def _locked(e: Exception) -> bool:
    if not isinstance(e, sqlite3.OperationalError):
        return False
    code = getattr(e, "sqlite_errorcode", None)     # Python 3.11
    if code is None:
        return "is locked" in str(e)
    return code & 0xFF in (5, 6)                    # SQLITE_BUSY, SQLITE_LOCKED


def _remove(file: Path) -> None:
    for f in (file, file.with_name(file.name + "-journal")):
        f.unlink(missing_ok=True)


def _token(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT v FROM meta WHERE k='token'").fetchone()
    return row[0] if row else ""


def build_key(build) -> str:
    """Another one when a chat's build is another, or has other names."""
    if not (isinstance(build, tuple) and len(build) == 2 and isinstance(build[1], dict)):
        return ""
    sig, idx = build
    return repr((sig, idx.get("builtAt"), idx.get("namesSig")))


def unchanged(state: Path, index: dict) -> set[str]:
    """The chats of ``index`` whose build the database holds as it is: a save
    may name them in ``same`` instead of handing their builds over."""
    file = path(state)
    with _LOCK:
        if _HELD["path"] != str(file) or str(file) in _ANEW or not file.exists():
            return set()
        try:
            with closing(_open(file)) as conn:
                if _token(conn) != _HELD["token"]:
                    return set()
        except sqlite3.Error:
            return set()
        return {rid for rid, b in index.items() if (k := build_key(b)) and _HELD["keys"].get(rid) == k}


def _pieces(value):
    """(kind, n, slice) of one field: a long list or dict in several."""
    if isinstance(value, (list, dict)) and len(value) > PIECE:
        whole = value if isinstance(value, list) else list(value.items())
        for n, at in enumerate(range(0, len(whole), PIECE)):
            some = whole[at:at + PIECE]
            yield ("list", n, some) if isinstance(value, list) else ("dict", n, dict(some))
    else:
        yield "value", 0, value


class _Save:
    """One save, inside its transaction."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn, self.bytes, self.seen = conn, 0, set()
        self.held = {(p, f, n): (kind, digest) for p, f, n, kind, digest in
                     conn.execute("SELECT part, field, n, kind, digest FROM piece")}

    def field(self, part: str, name: str, value, before: list | None = None) -> None:
        for kind, n, some in _pieces(value):
            at = (part, name, n)
            self.seen.add(at)
            held = self.held.get(at)
            # Compared with the very objects of the last save: a balloon or
            # its turn changed in place would look unchanged and never be
            # written. A changed one must be a new object.
            if before is not None and held and held[0] == kind and some == (
                    before[n * PIECE:(n + 1) * PIECE] if kind == "list" else before):
                continue
            body = json.dumps(_encode(some), separators=(",", ":"))
            digest = hashlib.blake2b(body.encode("utf-8", "surrogatepass"), digest_size=16).digest()
            if held == (kind, digest):
                continue
            self.conn.execute("INSERT OR REPLACE INTO piece VALUES (?,?,?,?,?,?)", (*at, kind, digest, body))
            self.bytes += len(body)

    def keep(self, part: str) -> None:
        self.seen.update(at for at in self.held if at[0] == part)

    def drop_the_rest(self) -> None:
        self.conn.executemany("DELETE FROM piece WHERE part=? AND field=? AND n=?",
                              [at for at in self.held if at not in self.seen])


def _by_mid(recs) -> dict:
    return {r["mid"]: r for r in recs}


def _is_by_mid(idx: dict) -> bool:
    """Whether ``by_mid`` is the balloons again, by their id: half of all that
    was saved. It is made from them at the load."""
    try:
        return "by_mid" in idx and idx["by_mid"] == _by_mid(idx["recs"])
    except (KeyError, TypeError):
        return False


def save(home: Path, state: Path, sessions: dict, transcript_index: dict,
         thread_indexes: dict) -> int:
    """Write what is not on the disk yet, all or nothing; the characters
    written. ``thread_indexes["same"]``: chats :func:`unchanged` named, whose
    builds stay as they are. What is in none of the parts goes."""
    file = path(state)
    with _LOCK:
        file.parent.mkdir(parents=True, exist_ok=True)
        if str(file) in _ANEW:
            _remove(file)
        try:
            return _save(file, home, state, sessions, transcript_index, thread_indexes)
        except sqlite3.OperationalError:
            raise               # locked, or a full disk: the save before it stands
        except sqlite3.DatabaseError:
            _ANEW.add(str(file))    # damaged: the next save makes it anew
            raise


def _save(file: Path, home: Path, state: Path, sessions: dict, transcripts: dict, threads: dict) -> int:
    index, same = threads.get("index", {}), set(threads.get("same", ()))
    keys, recs, token = {}, {}, uuid.uuid4().hex
    with closing(_open(file)) as conn:
        conn.executescript(_TABLES)
        conn.execute("BEGIN IMMEDIATE")
        try:
            known = _HELD["path"] == str(file) and bool(_HELD["token"]) and _token(conn) == _HELD["token"]
            if same and not known:
                raise RuntimeError("the saved builds are not the ones this hub knows")
            out = _Save(conn)
            for n, rows in sessions.items():
                for name, value in (rows.items() if isinstance(rows, dict) else (("", rows),)):
                    out.field(f"list/{n}", name, value)
            out.field("transcripts", "", transcripts)
            for name, value in threads.items():
                if name not in ("index", "same"):
                    out.field("threads", name, value)
            for rid in same:
                out.keep(_ROOM + rid)
                keys[rid], recs[rid] = _HELD["keys"][rid], _HELD["recs"].get(rid)
            for rid, (sig, idx) in index.items():
                part = _ROOM + rid
                out.field(part, _SIG, sig)
                for name, value in idx.items():
                    if name == "by_mid" and _is_by_mid(idx):
                        out.field(part, name + "(recs)", None)
                    else:
                        out.field(part, name, value,
                                  _HELD["recs"].get(rid) if known and name == "recs" else None)
                keys[rid], recs[rid] = build_key((sig, idx)), idx.get("recs")
            out.drop_the_rest()
            conn.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [
                ("format", str(FORMAT)), ("codexHome", str(_codex_home(home))),
                ("codeVersion", _code_version()), ("rowsFormat", str(ROWS_FORMAT)),
                ("threadsFormat", str(THREADS_FORMAT)), ("token", token)])
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    _ANEW.discard(str(file))
    _HELD.update(path=str(file), token=token, keys=keys, recs=recs)
    for f in (old_path(state), durable.prev_of(old_path(state))):
        try:
            f.unlink(missing_ok=True)
        except OSError:         # held for a moment (Windows): the next save
            pass
    return out.bytes


def load(home: Path, state: Path) -> dict | None:
    """The saved parts, or None. ``sameCode``: whether this very code made them.
    A part of another shape comes back empty; the save counters of ``threads``
    always hold, for the signatures count on from them."""
    file = path(state)
    if not file.exists():
        return _load_old(home, state)
    if _old_is_newer(state):
        got = _load_old(home, state)
        if got is not None:
            return got
    with _LOCK:
        try:
            got = _load(file, home)
            _ANEW.discard(str(file))
            return got
        except (sqlite3.Error, KeyError, TypeError, ValueError, AttributeError) as e:
            if not _locked(e):      # another hub has it: it is not damaged
                _ANEW.add(str(file))
            return None
        except OSError:         # a .py locked while hashed
            return None


def _load(file: Path, home: Path) -> dict | None:
    with closing(_open(file)) as conn:
        conn.execute("BEGIN")       # one save's rows, whoever writes meanwhile
        meta = dict(conn.execute("SELECT k, v FROM meta"))
        if meta.get("format") != str(FORMAT) or meta.get("codexHome") != str(_codex_home(home)):
            return None
        lists_ok = meta.get("rowsFormat") == str(ROWS_FORMAT)
        builds_ok = meta.get("threadsFormat") == str(THREADS_FORMAT)
        parts: dict[str, dict] = {}
        for part, field, kind, body in conn.execute(
                "SELECT part, field, kind, body FROM piece ORDER BY part, field, n"):
            if part.startswith("list/") and not lists_ok or part.startswith(_ROOM) and not builds_ok:
                continue
            some, fields = _decode(json.loads(body)), parts.setdefault(part, {})
            if kind == "value":
                fields[field] = some
            elif kind == "list":
                fields.setdefault(field, []).extend(some)
            else:
                fields.setdefault(field, {}).update(some)
    sessions, index, keys = {}, {}, {}
    for part, fields in parts.items():
        if part.startswith("list/"):
            sessions[part[len("list/"):]] = fields[""] if "" in fields else fields
        elif part.startswith(_ROOM):
            rid, sig = part[len(_ROOM):], fields.pop(_SIG)
            if "by_mid(recs)" in fields:
                del fields["by_mid(recs)"]
                fields["by_mid"] = _by_mid(fields["recs"])
            index[rid] = (sig, fields)
            keys[rid] = build_key(index[rid])
    _HELD.update(path=str(file), token=meta.get("token", ""), keys=keys,
                 recs={rid: idx.get("recs") for rid, (_sig, idx) in index.items()})
    return {"sessions": sessions, "transcripts": parts["transcripts"][""],
            "threads": {**parts.get("threads", {}), "index": index},
            "sameCode": meta.get("codeVersion") == _code_version()}


def _old_is_newer(state: Path) -> bool:
    """Whether the one file of earlier code was written after the database: the
    hub went back to that code for a while (ED-541). A save here removes the
    file, so one a save could not remove is older than what it wrote."""
    try:
        saved = path(state).stat().st_mtime_ns
    except OSError:
        return False
    for f in (old_path(state), durable.prev_of(old_path(state))):
        try:
            if f.stat().st_mtime_ns > saved:
                return True
        except OSError:
            pass
    return False


def _load_old(home: Path, state: Path) -> dict | None:
    data = durable.read_json(old_path(state))
    try:
        if (not isinstance(data, dict) or data.get("format") != FORMAT or
                data.get("codexHome") != str(_codex_home(home))):
            return None
        # A file from before the numbers (ED-523) has the first shape.
        if data.get("rowsFormat", 1) != ROWS_FORMAT:
            data["sessions"] = {}
        if data.get("threadsFormat", 1) != THREADS_FORMAT:
            data["threads"] = {**data["threads"], "index": {}}
        return {**{k: _decode(data[k]) for k in ("sessions", "transcripts", "threads")},
                "sameCode": data.get("codeVersion") == _code_version()}
    except (KeyError, TypeError, ValueError, OSError):   # OSError: a .py locked while hashed
        return None

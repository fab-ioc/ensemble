#!/usr/bin/env python3
"""The indexer helper (#493, P547 step 8): a program of its own, started and
watched by the hub (index_reader.py), that reads the agents' transcripts and
the rooms' chats as they grow and keeps what the session list and the search
need in ``cache/index.sqlite3``. docs/indexer.md has the whole picture.

It only reads the transcripts and rooms, and only it writes its database. That
file is made from other files: deleting it loses nothing.

It lives as long as its hub: its first line of input is its settings, and the
end of its input is the end of the hub. A lock lets one run per state folder.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

import filetable
import global_search
import transcript_facts

# Part of the file's identity: a change to what is kept, here, in
# transcript_facts.py, in codex.Rollout or in global_search's _texts_of_line
# and SKIP_FIELDS, needs the next number (tests/test_indexer.py says when).
VERSION = 2                     # 2: a rollout's own id, its sub-agent and hub-brief marks (ED-524)
DB_NAME = "index.sqlite3"
LOCK_NAME = "index.lock"
LOCKED = 3                      # exit code: another indexer has this state folder

EVERY_S = 1.0                   # between looks at what changed
ROOMS_EVERY_S = 3.0             # and at the rooms, during a long scan
BLOCK = 4 << 20                 # read, parsed and committed at a time
CHUNK = 256 << 10               # characters of words per row of the search index
BLOB = 20_000                   # a word this long is a picture's bytes, not a word
WORDS_MAX = 200                 # as first_last_user's max_len
ORPHANS = 50_000                # index rows of replaced files, before a new start

SCHEMA = """
CREATE TABLE files (
  id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, agent TEXT NOT NULL,
  ident TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  off INTEGER NOT NULL, mark BLOB NOT NULL, ok INTEGER NOT NULL, blob INTEGER NOT NULL,
  facts TEXT NOT NULL, more TEXT NOT NULL);
CREATE TABLE chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, file INTEGER NOT NULL);
CREATE INDEX chunks_file ON chunks(file);
CREATE VIRTUAL TABLE chunk_fts USING fts5(x, content='', detail='none', columnsize=0, tokenize='trigram');
CREATE TABLE rooms (id TEXT PRIMARY KEY, mtime_ns INTEGER NOT NULL, size INTEGER NOT NULL,
  spec TEXT NOT NULL, spec_low TEXT NOT NULL);
CREATE TABLE msgs (id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL, pos INTEGER NOT NULL,
  ts REAL NOT NULL, entry TEXT NOT NULL, text TEXT NOT NULL, low TEXT);
CREATE INDEX msgs_room ON msgs(room);
CREATE VIRTUAL TABLE msg_fts USING fts5(x, content='', detail='none', columnsize=0, tokenize='trigram');
"""

_BLOB_RE = re.compile(r"\S{%d,}" % BLOB)


def clean(text: str) -> str:
    """``text`` as SQLite can hold it: half a surrogate pair cannot be written
    and a NUL would end it."""
    if not text.isascii():
        text = text.encode("utf-8", "replace").decode("utf-8")
    return text.replace("\0", " ")


def ident_of(st) -> str:
    return f"{st.st_dev}:{st.st_ino}"


def jira_key(base: str, prefixes) -> str:
    return base + "|" + ",".join(sorted(prefixes))


# ---- What is taken from a transcript, line by line -------------------------------

class ClaudeFacts:
    """Folder, first and last words, cost and Jira tickets, as the hub's own
    readers find them (cwd_of, first_last_user, compute_session_cost and the
    two scan_jira_…), from one reading of each line."""

    def __init__(self, facts: dict, more: dict, jira_base: str, jira_prefixes):
        self.cwd = facts.get("cwd") or ""
        self.words = [0, *(facts.get("words") or ["", "", 0])]
        self.cost = transcript_facts.Cost(facts.get("by") or {}, facts.get("said") or "", set(more.get("seen") or ()))
        self.key = jira_key(jira_base, jira_prefixes)
        self.urls = transcript_facts.JiraUrls(jira_base, jira_prefixes, facts.get("ju") or ()) if jira_base else None
        self.created = transcript_facts.JiraCreated(jira_base, jira_prefixes, facts.get("jc") or (),
                                                    more.get("calls") or ())

    def take(self, d) -> None:
        if not isinstance(d, dict):
            return
        if not self.cwd and isinstance(d.get("cwd"), str):
            self.cwd = d["cwd"]
        t = transcript_facts.user_turn_of(d)
        if t:
            transcript_facts.words_take(self.words, t, WORDS_MAX)
        self.cost.take(d)
        if self.urls:
            self.urls.take(d)
        self.created.take(d)

    def keep(self) -> tuple[dict, dict]:
        return ({"cwd": self.cwd, "words": self.words[1:4], "by": self.cost.by_model, "said": self.cost.said,
                 "ju": sorted(self.urls.found) if self.urls else [], "jc": sorted(self.created.found), "jk": self.key},
                {"seen": sorted(self.cost.seen), "calls": sorted(self.created.calls)})


class CodexFacts:
    def __init__(self, facts: dict):
        from agents import codex
        self.r = codex.Rollout(facts)

    def take(self, d) -> None:
        self.r.take(d)

    def keep(self) -> tuple[dict, dict]:
        return self.r.keep(), {}


def mark_at(fh, off: int) -> bytes:
    """The bytes just before ``off``: a file cut or written anew, then grown,
    does not have them there any more."""
    n = min(64, off)
    fh.seek(off - n)
    return fh.read(n)


# ---- The database ------------------------------------------------------------------

def open_db(path: Path) -> sqlite3.Connection:
    """The index, made new when there is none, it is another version's or it
    is damaged."""
    for attempt in (0, 1):
        db = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
            db = sqlite3.connect(path, timeout=10, isolation_level=None)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute(f"PRAGMA journal_size_limit={32 << 20}")
            db.execute("PRAGMA cache_size=-16000")
            have = db.execute("PRAGMA user_version").fetchone()[0]
            if have == VERSION:
                db.execute("SELECT count(*) FROM (SELECT 1 FROM files LIMIT 1)").fetchone()
                return db
            if have == 0 and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                db.executescript(f"BEGIN IMMEDIATE;{SCHEMA}PRAGMA user_version={VERSION};COMMIT;")
                return db
        except sqlite3.DatabaseError as e:
            if attempt or not damaged(e):
                raise
            print(f"[indexer] the index is made again: {e}", file=sys.stderr, flush=True)
        if db is not None:
            db.close()
        remove_db(path)
    raise RuntimeError("the index could not be made")


def damaged(e: sqlite3.DatabaseError) -> bool:
    """Whether the file is broken, not only busy or its disk full."""
    return not isinstance(e, sqlite3.OperationalError) or "malformed" in str(e) or "no such table" in str(e)


def remove_db(path: Path) -> None:
    for end in ("", "-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(str(path) + end)


class Indexer:
    def __init__(self, cfg: dict, say=None):
        self.cfg = cfg
        self.say = say or (lambda **kw: None)
        self.state = Path(cfg["state"])
        self.path = self.state / "cache" / DB_NAME
        self.jira = (str(cfg.get("jiraBase") or "").rstrip("/"), frozenset(cfg.get("jiraPrefixes") or ()))
        self.db = open_db(self.path)
        self.claude = filetable.FileTable(lambda: cfg["claude"], 1, lambda n: n.endswith(".jsonl"))
        self.codex = filetable.FileTable(lambda: cfg["codex"], 3,
                                         lambda n: n.startswith("rollout-") and n.endswith(".jsonl"))
        self.rooms_at = 0.0
        # path -> (size, mtime_ns) as last read, so a look at what changed asks the database nothing
        # Not one that an earlier run left half read, or read with other Jira settings.
        self.seen = {p: (s, m) for p, s, m in self.db.execute(
            "SELECT path, size, mtime_ns FROM files WHERE off = size AND "
            "(agent <> 'claude' OR json_extract(facts, '$.jk') = ?)", (jira_key(*self.jira),))}
        self.room_seen = {r: (m, s) for r, m, s in self.db.execute("SELECT id, mtime_ns, size FROM rooms")}
        self.bad: dict[str, tuple] = {}     # what could not be read, until it changes

    # -- transcripts

    def round(self) -> int:
        """One look at everything; how many files and rooms were read."""
        n = self.rooms()
        todo = []
        for agent, table in (("claude", self.claude), ("codex", self.codex)):
            files = table.files()
            todo += [(v[0], p, agent, (v[1], v[2])) for p, v in files.items()
                     if self.seen.get(p) != (v[1], v[2]) and self.bad.get(p) != (v[1], v[2])]
        todo.sort(reverse=True)             # the newest first: the ones on the screen
        for i, (_, p, agent, sig) in enumerate(todo):
            self.say(left=len(todo) - i)
            try:
                self.file(p, agent)
                n += 1
            except (OSError, ValueError):       # ValueError: a name SQLite cannot hold
                self.bad[p] = sig
            if time.monotonic() - self.rooms_at > ROOMS_EVERY_S:
                n += self.rooms()
        self.forget()
        self.say(left=0)
        return n

    def forget(self) -> None:
        """The files that are gone. A folder that cannot be listed says nothing
        about its files."""
        # From the table, not `seen`: that one leaves out what an earlier run read only in part.
        kept = [p for p, in self.db.execute("SELECT path FROM files")]
        for root in (self.cfg["claude"], self.cfg["codex"]):
            if not os.path.isdir(root):
                continue
            there = self.claude.files(fresh_s=60) if root == self.cfg["claude"] else self.codex.files(fresh_s=60)
            under = root.rstrip("/\\") + os.sep
            for p in [p for p in kept if p.startswith(under) and p not in there and not os.path.exists(p)]:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    self.db.execute("DELETE FROM chunks WHERE file IN (SELECT id FROM files WHERE path=?)", (p,))
                    self.db.execute("DELETE FROM files WHERE path=?", (p,))
                self.seen.pop(p, None)

    def file(self, path: str, agent: str) -> None:
        """Read on in one transcript, committed block by block."""
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())
            row = self.db.execute("SELECT id, ident, off, mark, ok, blob, facts, more, size, mtime_ns FROM files "
                                  "WHERE path=?", (path,)).fetchone()
            if row and (row[1] != ident_of(st) or st.st_size < row[2] or mark_at(fh, row[2]) != row[3]
                        or (row[8] == st.st_size and row[9] != st.st_mtime_ns)      # changed in place
                        or (agent == "claude" and json.loads(row[6]).get("jk") != jira_key(*self.jira))):
                row = None
            fid, _, off, _, ok, blob, facts, more = row[:8] if row else (None, "", 0, b"", 1, 0, "{}", "{}")
            facts, more = json.loads(facts), json.loads(more)
            reader = CodexFacts(facts) if agent == "codex" else ClaudeFacts(facts, more, *self.jira)
            while True:
                fh.seek(off)
                data = fh.read(min(BLOCK, st.st_size - off))
                while data and b"\n" not in data and off + len(data) < st.st_size:
                    data += fh.read(min(BLOCK, st.st_size - off - len(data)))      # one very long line
                data = data[:data.rfind(b"\n") + 1]
                chunks: list[str] = []
                words: list[str] = []
                held = 0
                for raw in data.split(b"\n"):
                    if not raw.strip():
                        continue
                    try:
                        d = json.loads(raw.decode("utf-8", "replace"))
                    except (ValueError, RecursionError):
                        continue
                    if ok:
                        try:
                            reader.take(d)
                        except Exception as e:      # noqa: BLE001 — the hub reads this one itself
                            print(f"[indexer] {path}: {e!r}", file=sys.stderr, flush=True)
                            ok = 0
                    if not isinstance(d, dict):
                        continue
                    for text in self.texts(d, agent):
                        if len(text) >= BLOB and _BLOB_RE.search(text):
                            blob = 1
                            text = _BLOB_RE.sub(" ", text)
                        words.append(text.lower())
                        held += len(text)
                    if held >= CHUNK:
                        chunks.append("\n".join(words))
                        words, held = [], 0
                if words:
                    chunks.append("\n".join(words))
                off += len(data)
                done = not data or off >= st.st_size
                facts, more = reader.keep()
                fid = self.put(path, agent, st, off, mark_at(fh, off), ok, blob, facts, more, chunks,
                               fresh=fid is None)
                self.say()
                if done:
                    break
        self.seen[path] = (st.st_size, st.st_mtime_ns)
        self.bad.pop(path, None)

    @staticmethod
    def texts(d: dict, agent: str) -> list[str]:
        try:
            return global_search._texts_of_line(d, agent)
        except RecursionError:
            return []

    def put(self, path, agent, st, off, mark, ok, blob, facts, more, chunks, fresh) -> int:
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            if fresh:
                db.execute("DELETE FROM chunks WHERE file IN (SELECT id FROM files WHERE path=?)", (path,))
                db.execute("DELETE FROM files WHERE path=?", (path,))
            # size and mtime are of the look the reading began with: off says how far it is
            vals = (agent, ident_of(st), st.st_size, st.st_mtime_ns, off, mark, ok, blob,
                    json.dumps(facts), json.dumps(more), path)
            cur = db.execute("UPDATE files SET agent=?, ident=?, size=?, mtime_ns=?, off=?, mark=?, ok=?, blob=?, "
                             "facts=?, more=? WHERE path=?", vals)
            if not cur.rowcount:
                db.execute("INSERT INTO files (agent, ident, size, mtime_ns, off, mark, ok, blob, facts, more, path) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?)", vals)
            fid = db.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()[0]
            for text in chunks:
                rid = db.execute("INSERT INTO chunks (file) VALUES (?)", (fid,)).lastrowid
                db.execute("INSERT INTO chunk_fts (rowid, x) VALUES (?, ?)", (rid, clean(text)))
        return fid

    # -- rooms

    def rooms(self) -> int:
        """The rooms whose file changed, read again; only the messages that
        are new or changed are written."""
        self.rooms_at = time.monotonic()
        n = 0
        there = set()
        try:
            paths = list((self.state / "rooms").glob("room-*.json"))
        except OSError:
            return 0
        for p in paths:
            there.add(p.stem)
            try:
                sig = global_search._room_sig(p)
            except OSError:
                continue
            if self.room_seen.get(p.stem) == sig or self.bad.get(p.stem) == sig:
                continue
            if self.room(p, sig):
                n += 1
        if (self.state / "rooms").is_dir():
            for rid in [r for r in self.room_seen if r not in there]:
                with self.db as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("DELETE FROM msgs WHERE room=?", (rid,))
                    db.execute("DELETE FROM rooms WHERE id=?", (rid,))
                del self.room_seen[rid]
        return n

    def room(self, p: Path, sig) -> bool:
        import chatroom
        entry = global_search._read_entry(p, None, chatroom._read, None)
        try:
            if global_search._room_sig(p) != sig:
                return False                # written meanwhile: the next look reads it
        except OSError:
            return False
        if entry is None:
            self.bad[p.stem] = sig          # the hub leaves it out too
            return False
        new = []
        for m in entry["msgs"]:
            rest = json.dumps({k: v for k, v in m.items() if k not in ("text", "low")})
            text, low = clean(m["text"]), clean(m["low"])
            new.append((m["ts"], rest, text, None if low == text else low))
        with self.db as db:
            db.execute("BEGIN IMMEDIATE")
            old: dict[tuple, list] = {}
            for mid, pos, *key in db.execute("SELECT id, pos, ts, entry, text, low FROM msgs WHERE room=? "
                                             "ORDER BY pos DESC", (p.stem,)):
                old.setdefault(tuple(key), []).append((mid, pos))
            for pos, key in enumerate(new):
                had = old.get(key)
                if had:
                    mid, was = had.pop()
                    if was != pos:
                        db.execute("UPDATE msgs SET pos=? WHERE id=?", (pos, mid))
                    continue
                mid = db.execute("INSERT INTO msgs (room, pos, ts, entry, text, low) VALUES (?,?,?,?,?,?)",
                                 (p.stem, pos, *key)).lastrowid
                db.execute("INSERT INTO msg_fts (rowid, x) VALUES (?, ?)", (mid, key[3] or key[2]))
            db.executemany("DELETE FROM msgs WHERE id=?", [(mid,) for left in old.values() for mid, _ in left])
            db.execute("INSERT OR REPLACE INTO rooms (id, mtime_ns, size, spec, spec_low) VALUES (?,?,?,?,?)",
                       (p.stem, *sig, clean(entry["spec"]), clean(entry["specLow"])))
        self.room_seen[p.stem] = sig
        self.bad.pop(p.stem, None)
        return True

    # -- upkeep

    def tidy(self) -> None:
        """An index row cannot be taken out (it has no text to take it out
        by), only left without its owner. When most are, start again."""
        for table, fts in (("chunks", "chunk_fts"), ("msgs", "msg_fts")):
            top = self.db.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
            live = self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            if not top or top[0] - live < ORPHANS + live:
                continue
            with self.db as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(f"INSERT INTO {fts}({fts}) VALUES('delete-all')")
                db.execute(f"DELETE FROM {table}")
                db.execute(f"DELETE FROM {'files' if table == 'chunks' else 'rooms'}")
                db.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
            (self.seen if table == "chunks" else self.room_seen).clear()


# ---- The program -------------------------------------------------------------------

def take_lock(state: Path, name: str = LOCK_NAME):
    """This state folder's one indexer (or the one helper ``name`` stands
    for), or None. Held until the process ends."""
    path = state / "cache" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    f = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "rb+", buffering=0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main() -> int:
    line = sys.stdin.buffer.readline()
    if not line.strip():
        return 0
    cfg = json.loads(line.decode("utf-8"))

    def gone() -> None:
        # The hub closed the pipe or ended: so does this, in mid-write too
        # (SQLite drops what was not committed). Not through sys.stdin: its
        # lock, held by this thread's read, would abort an end of main's own.
        with contextlib.suppress(OSError):
            while os.read(0, 1024):
                pass
        os._exit(0)
    threading.Thread(target=gone, name="hub-gone", daemon=True).start()
    if hasattr(os, "nice"):
        with contextlib.suppress(OSError):
            os.nice(15)                     # the pages and the agents first
    lock = take_lock(Path(cfg["state"]))
    if lock is None:
        return LOCKED
    said = {"left": 0, "at": 0.0}

    def say(left: int | None = None, force: bool = False) -> None:
        now = time.monotonic()
        changed = left is not None and (left == 0) != (said["left"] == 0)
        if left is not None:
            said["left"] = left
        if force or changed or now - said["at"] >= 5:
            said["at"] = now
            sys.stdout.write(json.dumps({"left": said["left"]}) + "\n")
            sys.stdout.flush()

    ix = Indexer(cfg, say)
    try:
        work(ix, say)
    except sqlite3.DatabaseError as e:
        if damaged(e):
            ix.db.close()
            remove_db(ix.path)              # the next start makes it again
        raise
    return 0


def work(ix: Indexer, say) -> None:
    ix.tidy()
    ix.rooms()
    say(force=True)                         # the hub reads from here on
    tidied = time.monotonic()
    while True:
        ix.round()
        say()
        if time.monotonic() - tidied > 3600:
            tidied = time.monotonic()
            ix.tidy()
        time.sleep(EVERY_S)


if __name__ == "__main__":
    sys.exit(main())

"""The hub's side of the indexer helper (#493): starts and watches it, and
reads its database (indexer.py, docs/indexer.md).

Every answer here is exact or is not given. A transcript that grew since the
helper read it is read on from there by the hub; a room that changed since is
read by the hub; a transcript the helper has not reached is searched as it
always was. None means: do it as without the helper.
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import app_version
import bounded
import changes
import global_search
import indexer

RETRY_S = (2, 5, 15, 60, 300)       # after a death, then after each one that follows
STEADY_S = 600                      # alive this long: the next death is a first one
SILENT_S = 300                      # says nothing for this long: ended and started again
END_S = 3                           # asked to end and still there after this: killed
HUB = False                         # a hub's main sets it: a test's hub starts no helper by its settings
STALE_ROOMS = 40                    # more changed rooms than this: the old way is quicker


class _Helper:
    """The one helper of this hub, from switched on to switched off."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.path = Path(cfg["state"]) / "cache" / indexer.DB_NAME
        self.stop = threading.Event()
        self.proc: subprocess.Popen | None = None
        self.serving = False
        self.left = -1
        self.starts = 0
        self.last_error = ""
        self.heard = 0.0
        self.db: sqlite3.Connection | None = None
        self.db_lock = threading.Lock()
        self.thread = threading.Thread(target=self.watch, name="indexer-helper", daemon=True)

    # -- the process

    def watch(self) -> None:
        falls = 0
        while not self.stop.is_set():
            began = time.monotonic()
            try:
                code = self.run()
            except Exception as e:      # noqa: BLE001 — the hub does without
                code, self.last_error = None, repr(e)
            finally:
                self.down()
            if self.stop.is_set():
                break
            if time.monotonic() - began > STEADY_S:
                falls = 0
            wait = RETRY_S[min(falls, len(RETRY_S) - 1)]
            falls += 1
            why = "another hub's indexer has this state folder" if code == indexer.LOCKED else f"it ended ({code})"
            if code == indexer.LOCKED:
                self.last_error = why
            print(f"[indexer] {why}; again in {wait} s", flush=True)
            self.stop.wait(wait)
        self.down()
        if not self.stop_keeps:
            with contextlib.suppress(OSError):
                indexer.remove_db(self.path)

    stop_keeps = False      # the hub is ending: the index is kept for the next one

    def run(self) -> int | None:
        argv = app_version.script_argv("indexer", Path(indexer.__file__).resolve())
        if not app_version.packaged():
            argv = [argv[0], "-X", "utf8", *argv[1:]]
        logs = Path(self.cfg["state"]) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log = logs / "indexer.log"
        with contextlib.suppress(OSError):
            if log.stat().st_size > 1 << 20:
                log.unlink()
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
        with open(log, "ab") as err:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                    creationflags=flags)
        self.proc, self.heard = proc, time.monotonic()
        self.starts += 1
        threading.Thread(target=self.guard, args=(proc,), name="indexer-guard", daemon=True).start()
        try:
            proc.stdin.write(json.dumps(self.cfg).encode("utf-8") + b"\n")
            proc.stdin.flush()
            for line in proc.stdout:
                self.heard = time.monotonic()
                with contextlib.suppress(ValueError, KeyError, TypeError):
                    self.left = int(json.loads(line)["left"])
                    if not self.serving:
                        self.serving, self.last_error = True, ""
        except OSError as e:            # it ended before it read its settings
            self.last_error = repr(e)
        finally:
            self.serving = False
            with contextlib.suppress(OSError):
                proc.stdin.close()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(5)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        if proc.returncode:
            self.last_error = f"exit code {proc.returncode}"
        return proc.returncode

    def guard(self, proc) -> None:
        """Ends a helper that is asked to end, or hangs; ``run`` sees it end."""
        while proc.poll() is None:
            if self.stop.wait(5) or time.monotonic() - self.heard > SILENT_S:
                with contextlib.suppress(OSError):
                    proc.terminate()
                try:
                    proc.wait(END_S)
                except subprocess.TimeoutExpired:       # stopped, or stuck in a read
                    with contextlib.suppress(OSError):
                        proc.kill()
                return

    def down(self) -> None:
        self.serving, self.left = False, -1
        with self.db_lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    # -- its database

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=2, isolation_level=None,
                             check_same_thread=False)
        db.execute("PRAGMA cache_size=-1000")
        if db.execute("PRAGMA user_version").fetchone()[0] != indexer.VERSION:
            db.close()
            raise sqlite3.OperationalError("another version's index")
        return db

    def row(self, sql: str, args: tuple):
        with self.db_lock:
            if self.db is None:
                self.db = self.connect()
            return self.db.execute(sql, args).fetchone()


_LOCK = threading.Lock()
_HELPER: _Helper | None = None


def switch(on: bool, cfg: dict) -> None:
    """The helper follows its setting. Off removes its database: made from
    other files, it is only a copy nobody reads any more."""
    global _HELPER
    if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        return
    with _LOCK:
        if on and _HELPER is None:
            _HELPER = _Helper(cfg)
            _HELPER.thread.start()
        elif not on and _HELPER is not None:
            h, _HELPER = _HELPER, None
            h.stop.set()
            h.thread.join(10)
            _META.clear()
        elif not on and (Path(cfg["state"]) / "cache" / indexer.DB_NAME).exists():
            # left by a hub that ended before its setting went off
            lock = indexer.take_lock(Path(cfg["state"]))
            if lock:
                with contextlib.suppress(OSError):
                    indexer.remove_db(Path(cfg["state"]) / "cache" / indexer.DB_NAME)
                lock.close()


def end() -> None:
    """The hub is ending: the helper too, its index kept."""
    global _HELPER
    with _LOCK:
        h, _HELPER = _HELPER, None
    if h:
        h.stop_keeps = True
        h.stop.set()
        h.thread.join(5)


def serving() -> _Helper | None:
    h = _HELPER
    return h if h is not None and h.serving else None


def on() -> bool:
    return _HELPER is not None


def health() -> dict:
    h = _HELPER
    if h is None:
        return {"state": "off"}
    out = {"state": "on" if h.serving and h.left == 0 else "reading" if h.serving else "down",
           "starts": h.starts}
    if h.serving:
        out["left"] = h.left
    if h.proc is not None and h.serving:
        out["pid"] = h.proc.pid
    if h.last_error:
        out["lastError"] = h.last_error
    return out


# ---- A list read from the database (#494) ---------------------------------------------

_LIST = threading.local()           # .on: this thread builds a list that reads no whole transcript
_LATER: dict[tuple, object] = {}    # what to read in the background: key -> work
_LATER_LOCK = threading.Lock()
_READING = False                    # a thread reads what is in _LATER


@contextlib.contextmanager
def list_reading():
    """In this thread, a transcript the helper cannot answer for is read in
    the background when an earlier answer for it is known (:func:`later`)."""
    was, _LIST.on = getattr(_LIST, "on", False), True
    try:
        yield
    finally:
        _LIST.on = was


def later(key: tuple, work, had=None, session: str = "") -> bool:
    """Whether ``work`` (a whole read of a transcript, which keeps its answer)
    is done behind the list being built; the caller then answers ``had``, what
    it knew. Another answer is counted: that list is out of date. Asked while
    ``work`` is being done, it is done once more: the file may have grown."""
    global _READING
    if not getattr(_LIST, "on", False):
        return False
    with _LATER_LOCK:
        begin, _READING = not _READING, True
        _LATER.setdefault(key, (work, had, session))
    if begin:
        threading.Thread(target=_read_later, name="transcripts-later", daemon=True).start()
    return True


def _read_later() -> None:
    global _READING
    while True:
        with _LATER_LOCK:
            if not _LATER:          # under the lock: the next one begins a new thread
                _READING = False
                return
            key = next(iter(_LATER))
            work, had, session = _LATER.pop(key)
        try:
            if work() != had:
                changes.note("sessions", session)
        except Exception as e:      # noqa: BLE001 — the earlier answer stays
            print(f"[indexer] {key}: not read: {e!r}", flush=True)


# ---- A transcript's facts ------------------------------------------------------------

class Look:
    """What the helper read of one transcript, and how to read the rest."""

    def __init__(self, h: _Helper, path: str, off: int, size: int, facts: dict):
        self.h, self.path, self.off, self.size, self.facts = h, path, off, size, facts

    def more(self) -> dict | None:
        """What only reading on needs. None when the helper wrote meanwhile:
        its new row does not belong to this look."""
        try:
            row = self.h.row("SELECT more FROM files WHERE path=? AND off=?", (self.path, self.off))
        except sqlite3.Error:
            return None
        return json.loads(row[0]) if row else None

    def tail(self):
        """The lines added since, the last one also when it is not whole yet."""
        if self.size <= self.off:
            return
        with open(self.path, "rb") as fh:
            fh.seek(self.off)
            for raw in fh:
                try:
                    yield json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue


def look(path, stt: os.stat_result) -> Look | None:
    h = serving()
    if h is None:
        return None
    key = str(path)
    try:
        row = h.row("SELECT ident, off, size, mtime_ns, mark, facts FROM files WHERE path=? AND ok=1", (key,))
        if row is None:
            return None
        ident, off, size, mtime_ns, mark, facts = row
        if ident != indexer.ident_of(stt) or stt.st_size < off:
            return None
        if size == stt.st_size and mtime_ns != stt.st_mtime_ns:
            return None                     # changed in place: anywhere in it
        if size != stt.st_size:
            with open(key, "rb") as fh:
                if indexer.mark_at(fh, off) != mark:
                    return None         # changed in place, not only added to
        return Look(h, key, off, stt.st_size, json.loads(facts))
    except (sqlite3.Error, OSError, ValueError):
        return None


# ---- The search --------------------------------------------------------------------

def _match(term: str) -> str | None:
    """The index's own query for text that may hold ``term``: each of its
    three-letter pieces. None for a term too short to have one."""
    t = indexer.clean(term)
    pieces = sorted({t[i:i + 3] for i in range(len(t) - 2)})
    return " AND ".join('"' + p.replace('"', '""') + '"' for p in pieces) or None


def transcripts(files: list[list[str]], groups: list[list[str]]) -> list[list[str]] | None:
    """Of ``files`` ([path, agent]), those that may satisfy the query: the
    search reads only these. A file not read to its end yet is one of them."""
    h = serving()
    if h is None:
        return None
    try:
        with contextlib.closing(h.connect()) as db:
            db.execute("BEGIN")
            known, blobs = {}, set()        # path -> (id, what the file is when it was read to its end)
            for i, p, ident, off, size, mtime_ns, blob in db.execute(
                    "SELECT id, path, ident, off, size, mtime_ns, blob FROM files"):
                known[p] = (i, (ident, size, mtime_ns) if off == size else None)
                if blob:
                    blobs.add(i)
            may: dict[str, set[int] | None] = {}
            for t in global_search.terms_of(groups):
                m = _match(t)
                if m is None:
                    may[t] = None       # any file
                    continue
                # A picture's bytes are not indexed: such a file may hold any
                # word, and any phrase that runs into them.
                may[t] = blobs | {f for f, in db.execute("SELECT DISTINCT file FROM chunks WHERE id IN "
                                                 "(SELECT rowid FROM chunk_fts WHERE chunk_fts MATCH ?)", (m,))}
    except (sqlite3.Error, OSError):
        return None
    out = []
    for f in files:
        k = known.get(f[0])
        if k is not None:
            try:
                st = os.stat(f[0])
            except OSError:
                continue
            whole = k[1] == (indexer.ident_of(st), st.st_size, st.st_mtime_ns)
            if whole and not any(all(may[t] is None or k[0] in may[t] for t in g) for g in groups):
                continue
        out.append(f)
    return out


# room id -> (its file's (mtime_ns, size), what the hub keeps of it: no words)
_META: dict[str, tuple] = bounded.BoundedDict(20_000, name="index_reader.rooms")


def _meta(p: Path, sig, extra) -> dict | None:
    hit = _META.get(p.stem)
    if hit is not None and hit[0] == sig:
        return hit[1]
    entry = None
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        if isinstance(d, dict):
            entry = global_search._room_entry({**d, "messages": [], "spec": ""})
            entry["extra"] = extra(d) if extra else {}
    except Exception:       # noqa: BLE001 — as global_search._read_entry: not listed
        entry = None
    _META[p.stem] = (sig, entry)
    return entry


def search_rooms(rooms_dir: Path, groups: list[list[str]], extra, read, refs_of
                 ) -> tuple[list[dict], dict[str, dict], list[dict]] | None:
    """(rooms, tasks, messages): the rooms without their words, and what
    global_search.search_rooms finds in them. Of the messages past the
    ITEMS_MAX newest only the number matters: those are empty."""
    h = serving()
    if h is None:
        return None
    entries, sigs = [], {}
    for p in Path(rooms_dir).glob("room-*.json"):
        try:
            sig = global_search._room_sig(p)
        except OSError:
            continue
        e = _meta(p, sig, extra)
        if e is not None:
            entries.append(e)
            sigs[e["id"]] = (p, sig)
    refs = refs_of(entries)
    terms = global_search.terms_of(groups)
    try:
        with contextlib.closing(h.connect()) as db:
            db.execute("BEGIN")         # one moment of the index for all of it
            have = {r: (m, s) for r, m, s in db.execute("SELECT id, mtime_ns, size FROM rooms")}
            stale = [e for e in entries if e["id"] != sigs[e["id"]][0].stem
                     or have.get(e["id"]) != sigs[e["id"]][1]]
            if len(stale) > STALE_ROOMS:
                return None
            in_msgs: dict[str, dict[str, set[int]]] = {}     # term -> room -> its messages
            in_spec: dict[str, set[str]] = {}
            for t in terms:
                c, m = indexer.clean(t), _match(t)
                where = "id IN (SELECT rowid FROM msg_fts WHERE msg_fts MATCH ?) AND " if m else ""
                rooms = in_msgs[t] = {}
                for mid, rid in db.execute(f"SELECT id, room FROM msgs WHERE {where}instr(coalesce(low, text), ?) > 0",
                                           (*([m] if m else []), c)):
                    rooms.setdefault(rid, set()).add(mid)
                in_spec[t] = {r for r, in db.execute("SELECT id FROM rooms WHERE instr(spec_low, ?) > 0", (c,))}
            old = {e["id"] for e in stale}
            tasks: dict[str, dict] = {}
            found: list[int] = []
            for e in entries:
                rid = e["id"]
                if rid in old:
                    continue
                names = " ".join([e["titleLow"]] + [r.lower() for r in refs.get(rid, [])])
                own: set[int] = set()
                for g in groups:
                    own |= set.intersection(*(in_msgs[t].get(rid, set()) for t in g))
                found += own
                if any(all(t in names for t in g) for g in groups):
                    tasks[rid] = {"roomId": rid, "where": "title", "snippet": "", "hits": 0}
                elif any(rid in in_spec[t] for t in terms) and any(
                        all(rid in in_spec[t] or t in names for t in g) for g in groups):
                    spec = db.execute("SELECT spec FROM rooms WHERE id=?", (rid,)).fetchone()[0]
                    tasks[rid] = {"roomId": rid, "where": "spec", "snippet": global_search.snippet(spec, terms),
                                  "hits": 0}
                elif any(rid in in_msgs[t] for t in terms) and any(
                        all(t in names or rid in in_spec[t] or rid in in_msgs[t] for t in g) for g in groups):
                    # the last message of its own, else the last with any of the words
                    ids = own or set().union(*(in_msgs[t].get(rid, set()) for t in terms))
                    text = db.execute("SELECT text FROM msgs WHERE room=? AND id IN (SELECT value FROM json_each(?)) "
                                      "ORDER BY pos DESC LIMIT 1", (rid, json.dumps(list(ids)))).fetchone()[0]
                    tasks[rid] = {"roomId": rid, "where": "chat", "hits": len(own),
                                  "snippet": global_search.snippet(text, terms)}
            place = {e["id"]: i for i, e in enumerate(entries)}
            newest, top = [], global_search.ITEMS_MAX
            if found:
                sql = ("SELECT room, ts, pos, entry, text FROM msgs WHERE id IN (SELECT value FROM json_each(?)) "
                       "{} ORDER BY ts DESC {}")
                ids = json.dumps(found)
                newest = db.execute(sql.format("", "LIMIT ?"), (ids, top + 1)).fetchall()
                if len(newest) > top and newest[top][1] == newest[top - 1][1]:
                    # the limit cuts through messages of one time: all of that time
                    newest = db.execute(sql.format("AND ts >= ?", ""), (ids, newest[top][1])).fetchall()
    except (sqlite3.Error, OSError, TypeError):
        return None
    # As search_rooms sorts them: newest first, and of one time in the order of
    # the rooms, then of the chat.
    messages = [(-ts, place[rid], pos, (rid, entry, text)) for rid, ts, pos, entry, text in newest]
    total = len(found)
    if stale:
        whole = [w for w in (global_search._read_entry(sigs[e["id"]][0], None, read, None) for e in stale) if w]
        t2, m2 = global_search.search_rooms(whole, groups, refs)
        tasks.update(t2)
        tasks = {e["id"]: tasks[e["id"]] for e in entries if e["id"] in tasks}
        messages += [(-m["ts"], place[m["roomId"]], i, m) for i, m in enumerate(m2)]
        total += len(m2)
    messages.sort(key=lambda x: x[:3])
    items = []
    for *_, m in messages[:top]:
        if isinstance(m, tuple):
            rid, entry, text = m
            m = json.loads(entry)
            m = {"roomId": rid, "msgId": m.pop("id"), "ts": m.pop("ts"), "from": m.pop("from"), "to": m.pop("to"),
                 "snippet": global_search.snippet(text, terms), **m}
        items.append(m)
    return entries, tasks, items + [{}] * (total - len(items))

"""State that several copies of the hub share (P547 phase 3 B1, #498).

Off by default, and then every lock here is the plain lock of ``threading`` it
stands for and every table a plain dict of this process: one hub works as it
always did. On (:func:`start`), the copies of the hub that run on one state
folder share, in ``<state>/copies/``:

* **locks** (:class:`Lock`): whoever holds one holds it in every copy. The
  lock of this process first, then one byte of the file ``locks``.
* **tables** (:func:`share`): a dict or set of a module that lives in memory
  only. Whoever takes its lock first gets what the others changed; whoever
  lets go of it hands on what it changed. A thread (the *follower*) does both
  every FOLLOW_S as well, for readers that take no lock.
* **signals** (:class:`Signal`): "the file of this key was written", so that
  another copy drops what it remembers of it.
* **the change counter** (:func:`add_change`, used by changes.py).
* **the lead** (:func:`lead`): the one copy that runs what must run once.

The tables are in a small database of their own (``shared.sqlite3``), not in
state.sqlite3: that one is off by default, is put aside when damaged, and its
one writer may hold it for over a second while it fills (docs/copies.md has the
measurement). Nothing here outlives the last copy: the first to start empties it.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import mmap
import os
import secrets
import sqlite3
import struct
import threading
import time
import traceback
import zlib
from pathlib import Path

ENV = "ENSEMBLE_SHARED_STATE"       # 1 / 0, over the setting "sharedState"
FOLDER = "copies"
FOLLOW_S = 0.1                      # what another copy changed is here within this
SWEEP_S = 0.3                       # a table changed without its lock is handed on within this
PEERS_S = 1.0                       # how often a copy that died is looked for
CHANGES_KEPT = 8192
OLD_S = 600.0                       # a row that says "gone" is kept this long, for a copy that was held up
SLOTS = 65536                       # one counter of 8 bytes for each lock and table name

_LEAD, _STARTING, _COPY0 = 1, 2, 1000   # bytes of the lock file; the locks' own are above _NAMES
_NAMES = 1 << 24
_SPAN = ((1 << 31) if os.name == "nt" else (1 << 62)) - _NAMES - 1      # msvcrt.locking takes 2 GB at most

_ON: "_Shared | None" = None
_LOCKS: "list[Lock]" = []               # those with tables or a forget: what the follower looks at
_SIGNALS: "list[Signal]" = []
_ERRORS: set = set()
_GONE: list = []                        # see gone()


def on() -> bool:
    return _ON is not None


def wanted(setting) -> bool:
    env = os.environ.get(ENV, "").strip()
    return env == "1" if env in ("0", "1") else bool(setting)


def _failed(what: str) -> None:
    """An error of the sharing never stops the hub's own work; said once for each place."""
    text = traceback.format_exc()
    if (what, text) not in _ERRORS:
        _ERRORS.add((what, text))
        print(f"[copies] {what}: {text}", flush=True)


# ---------------------------------------------------------------------------
# Values as text
# ---------------------------------------------------------------------------

def _plain(v):
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, tuple):
        return {"~t": [_plain(x) for x in v]}
    if isinstance(v, (set, frozenset)):
        return {"~s": sorted((_plain(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True))}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        if all(isinstance(k, str) and not k.startswith("~") for k in v):
            return {k: _plain(x) for k, x in v.items()}
        return {"~d": [[_plain(k), _plain(x)] for k, x in v.items()]}
    raise TypeError(f"cannot be shared between copies: {type(v).__name__}")


def _real(v):
    if isinstance(v, list):
        return [_real(x) for x in v]
    if isinstance(v, dict):
        if "~t" in v:
            return tuple(_real(x) for x in v["~t"])
        if "~s" in v:
            return {_real(x) for x in v["~s"]}
        if "~d" in v:
            return {_real(k): _real(x) for k, x in v["~d"]}
        return {k: _real(x) for k, x in v.items()}
    return v


def dumps(v) -> str:
    return json.dumps(_plain(v), separators=(",", ":"))


def loads(text: str):
    return _real(json.loads(text))


def merge(old, new):
    """``new``, in the objects of ``old`` where it can be: a thread that holds
    one of them (``head is items[0]``) must still find it. An item of a list
    is the same one when it is equal, or has the same "id"."""
    if isinstance(old, dict) and isinstance(new, dict):
        for k in [k for k in old if k not in new]:
            del old[k]
        for k, v in new.items():
            old[k] = merge(old[k], v) if k in old else v
        return old
    if isinstance(old, set) and isinstance(new, set):
        old.intersection_update(new)
        old.update(new)
        return old
    if isinstance(old, list) and isinstance(new, list):
        left, out = list(old), []
        for v in new:
            at = next((i for i, o in enumerate(left) if type(o) is type(v) and o == v), None)
            if at is None and isinstance(v, dict) and v.get("id"):
                at = next((i for i, o in enumerate(left) if isinstance(o, dict) and o.get("id") == v["id"]), None)
            out.append(v if at is None else merge(left.pop(at), v))
        old[:] = out
        return old
    if isinstance(old, (str, tuple)) and type(old) is type(new) and dumps(old) == dumps(new):
        return old              # who asks "is this still the one I took?" by identity
    return new


# ---------------------------------------------------------------------------
# Locks
# ---------------------------------------------------------------------------

class Lock:
    """``threading.Lock()`` (or ``RLock()``) that holds between copies too.

    ``forget``: called by whoever takes it after another copy held it, before
    anything else is read: drop what this copy remembers of the files it guards.
    ``long``: held for minutes, so a change noted under it is told at once."""

    def __init__(self, name: str, reentrant: bool = False, forget=None, long: bool = False):
        self.name = name
        self.inner = threading.RLock() if reentrant else threading.Lock()
        self.forget = forget
        self.long = long
        self.tables: list = []
        self.holder: _Thread | None = None      # who has it, when the changes noted meanwhile wait for it
        self.depth = 0              # changed by the holder only
        self.filed: _Shared | None = None
        self.seen = 0
        self.at = _NAMES + int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big") % _SPAN
        self.slot = _slot("lock:" + name)
        if forget:
            _LOCKS.append(self)

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if _ON is None:
            if not self.inner.acquire(blocking, timeout):
                return False
            self.depth += 1
            return True
        end = time.monotonic() + timeout if blocking and timeout >= 0 else None
        if not self.inner.acquire(blocking, timeout):
            return False
        if self.depth:              # this thread has it already
            self.depth += 1
            return True
        shared = _ON
        try:
            if shared is not None:
                if not shared.lock(self.at, blocking, end):
                    self.inner.release()
                    return False
                self.filed = shared
        except BaseException:
            self.inner.release()
            raise
        self.depth = 1
        if shared is not None:
            self.catch_up(shared)
            if self.tables and not self.long:
                self.holder = _me()
                self.holder.locks += 1
        return True

    def release(self) -> None:
        notes = ()
        if self.depth == 1 and self.filed is not None:
            shared = self.filed
            for t in self.tables:
                t.publish(shared)
            if self.forget:
                self.seen = shared.bump(self.slot)
            self.filed = None
            shared.unlock(self.at)
            holder, self.holder = self.holder, None
            if holder is not None:
                holder.locks -= 1
                if not holder.locks and holder.notes:
                    notes, holder.notes = holder.notes, []
        self.depth -= 1
        try:
            self.inner.release()
        except RuntimeError:        # not held, or not by this thread
            self.depth += 1
            raise
        if notes:
            _tell(notes)

    __enter__ = acquire

    def __exit__(self, *_exc) -> None:
        self.release()

    def locked(self) -> bool:
        return self.depth > 0

    def _is_owned(self) -> bool:            # as threading.RLock has it, for the tests
        return self.inner._is_owned()

    def catch_up(self, shared: "_Shared") -> None:
        """What the other copies changed since. Holds the inner lock."""
        if self.forget:
            n = shared.count(self.slot)
            if n != self.seen:
                self.seen = n
                try:
                    self.forget()
                except Exception:   # noqa: BLE001
                    _failed(f"forget of {self.name}")
        for t in self.tables:
            t.load(shared)

    def follow(self, shared: "_Shared", sweep: bool) -> None:
        """The follower's look. A lock held in this copy is skipped for loading
        (nobody else can have changed what it guards) and its tables are handed
        on all the same: it may be held for minutes."""
        stale = (self.forget and shared.count(self.slot) != self.seen) or any(t.stale(shared) for t in self.tables)
        if not stale and not sweep:
            return
        if self.inner.acquire(False):
            try:
                if not self.depth:
                    self.catch_up(shared)
                if sweep:
                    for t in self.tables:
                        t.publish(shared)
            finally:
                self.inner.release()
        elif sweep:
            for t in self.tables:
                t.publish(shared, held=True)


def RLock(name: str, forget=None, long: bool = False) -> Lock:  # noqa: N802 — reads like threading.RLock
    return Lock(name, reentrant=True, forget=forget, long=long)


class _Thread:
    """What one thread holds: a change noted under a lock with tables is told
    once the last of them is let go of, when the tables are handed on."""
    __slots__ = ("locks", "notes")

    def __init__(self):
        self.locks, self.notes = 0, []


_LOCAL = threading.local()


def _me() -> _Thread:
    if not hasattr(_LOCAL, "me"):
        _LOCAL.me = _Thread()
    return _LOCAL.me


# ---------------------------------------------------------------------------
# Tables and signals
# ---------------------------------------------------------------------------

class Table:
    """A dict or set of a module, the same in every copy. See :func:`share`."""

    def __init__(self, name, lock, data, encode, decode, own, loaded, quiet):
        self.name, self.lock, self.data = name, lock, data
        self.put, self.drop = (dict.__setitem__, dict.pop) if quiet else (type(data).__setitem__, type(data).pop) \
            if isinstance(data, dict) else (None, None)
        self.encode, self.decode, self.own, self.loaded = encode, decode, own, loaded
        self.base: dict[str, str] = {}      # key -> value as text, as last read or handed on
        self.begun: dict[str, str] = {}     # what the module began with: nobody's change (start)
        self.rev = 0
        self.seen = 0
        self.slot = _slot("table:" + name)
        self.guard = threading.Lock()       # base and rev: a holder and the follower may both hand on

    def stale(self, shared) -> bool:
        return shared.count(self.slot) != self.seen

    def _now(self) -> dict[str, str]:
        if not isinstance(self.data, dict):
            return {dumps(k): "true" for k in list(self.data)}
        return {dumps(k): dumps(self.encode(v) if self.encode else v) for k, v in list(self.data.items())}

    def publish(self, shared, held: bool = False) -> None:
        if self.seen == -1:                 # nothing read yet: what is there counts first
            return
        with self.guard:
            try:
                now = self._now()
            except RuntimeError:            # it changes right now: at the release, or the next sweep
                if not held:
                    _failed(f"table {self.name}")
                return
            except Exception:               # noqa: BLE001
                _failed(f"table {self.name}")
                return
            rows = [(k, v) for k, v in now.items() if self.base.get(k) != v]
            rows += [(k, None) for k in {**self.begun, **self.base} if k not in now]
            # What a module begins with never takes the place of another copy's
            # value that was not read here yet (two copies started at once).
            begun = [r for r in rows if r[0] not in self.base and self.begun.get(r[0]) == r[1]]
            if begun:
                rows = [r for r in rows if r not in begun]
            if (rows or begun) and shared.write(self, rows, begun):
                self.base, self.begun = now, {}     # from here on every value is somebody's change

    def load(self, shared) -> None:
        n = shared.count(self.slot)
        if n == self.seen:
            return
        with self.guard:
            rows = shared.read(self.name, self.rev)
            if rows is None:
                return
            first, self.seen = self.seen == -1, n
            for rev, key, text, copy in rows:
                self.rev = max(self.rev, rev)
                if copy == shared.copy or self.base.get(key) == text and key not in self.begun:
                    continue
                try:
                    self._take(key, text, first)
                except Exception:           # noqa: BLE001
                    _failed(f"table {self.name}")

    def _take(self, key: str, text: str | None, first: bool = False) -> None:
        """``first``: this copy has just started, so what it holds is only what
        the module begins with."""
        k, data = loads(key), self.data
        if not isinstance(data, dict):
            data.discard(k) if text is None else data.add(k)
        else:
            was = self.base.get(key, self.begun.get(key))
            if not first and k in data and dumps(self.encode(data[k]) if self.encode else data[k]) != was:
                return                      # changed here without the lock and not handed on yet: that is newer
            if text is None:
                self.drop(data, k, None)
            elif self.decode:
                self.put(data, k, self.decode(loads(text), data.get(k)))
            else:
                self.put(data, k, merge(data[k], loads(text)) if k in data else loads(text))
        if text is None:
            self.base.pop(key, None)
        else:
            self.base[key] = text
        self.begun.pop(key, None)
        if self.loaded:
            self.loaded(k)


def share(name: str, lock: "Lock | None", data, *, encode=None, decode=None, own=False, loaded=None,
          quiet: bool = False) -> Table:
    """``data`` (a dict or set, changed under ``lock``) is the same in every
    copy. ``lock`` None: it is changed without one, and the follower alone
    hands it on. Values are JSON, tuples and sets; for others ``encode(value)`` and
    ``decode(plain, the value here or None)``. ``own``: a row speaks of work of
    the copy that made it (whoever changed it since) and goes when that copy dies; a function: of the copy
    whose name (:func:`me`) it gives for the value as text holds it ("": nobody's, it stays). ``loaded(key)`` is called after another
    copy's change is in, under the lock. ``quiet``: a dict that does more than keep what it is given does
    not do so for another copy's change."""
    lock = lock or Lock("table:" + name)
    t = Table(name, lock, data, encode, decode, own, loaded, quiet)
    lock.tables.append(t)
    if lock not in _LOCKS:
        _LOCKS.append(lock)
    return t


class Signal:
    """:meth:`touch`, called once a file is saved: ``changed(key)`` is called in
    every other copy, before it next holds ``lock`` and at the latest FOLLOW_S
    later, and before the page of that copy hears of a change noted after it.
    ``changed`` may be called without ``lock``. Several locks: a tuple."""
    own = False

    def __init__(self, name: str, lock: "Lock | tuple", changed):
        """Without a lock (an empty tuple) the follower alone hears of it, or :meth:`now`."""
        self.name, self.changed = name, changed
        self.rev = self.seen = 0
        self.slot = _slot("table:" + name)
        self.guard = threading.Lock()
        for one in lock if isinstance(lock, tuple) else (lock,):
            one.tables.append(self)
        _SIGNALS.append(self)

    def touch(self, key: str) -> None:
        shared = _ON
        if shared is not None:
            # A row for each copy: one row would let this copy's touch take the
            # place of another's that it has not heard of yet.
            shared.write(self, [(f"{shared.copy}:{key}", "true")])

    def now(self) -> None:
        """What the other copies touched so far, before this returns."""
        if _ON is not None:
            self.load(_ON)

    def stale(self, shared) -> bool:
        return shared.count(self.slot) != self.seen

    def publish(self, shared, held: bool = False) -> None:
        pass                                # touch did

    def load(self, shared) -> None:
        if not self.stale(shared):
            return
        with self.guard:
            n = shared.count(self.slot)
            rows = shared.read(self.name, self.rev)
            if rows is None:
                return
            for rev, key, _text, copy in rows:
                self.rev = max(self.rev, rev)
                if copy != shared.copy:
                    try:
                        self.changed(key.partition(":")[2])
                    except Exception:       # noqa: BLE001
                        _failed(f"signal {self.name}")
            self.seen = n


# ---------------------------------------------------------------------------
# What is shared
# ---------------------------------------------------------------------------

def _slot(name: str) -> int:
    return (zlib.crc32(name.encode()) % SLOTS) * 8


_SCHEMA = """
CREATE TABLE IF NOT EXISTS shared(name TEXT, key TEXT, value TEXT, copy INTEGER, owner INTEGER, rev INTEGER,
                                  PRIMARY KEY(name, key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS shared_rev ON shared(name, rev);
CREATE TABLE IF NOT EXISTS seq(n INTEGER);
CREATE TABLE IF NOT EXISTS copies(copy INTEGER PRIMARY KEY AUTOINCREMENT, pid INTEGER, port INTEGER, started REAL, booted INTEGER);
CREATE TABLE IF NOT EXISTS run(id TEXT, started REAL, booted INTEGER);
CREATE TABLE IF NOT EXISTS changes(rev INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, id TEXT);
"""


class _Shared:
    """The files of this state folder, open in this copy."""

    def __init__(self, state_dir: Path, port: int):
        self.dir = Path(state_dir) / FOLDER
        self.dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.dir, 0o700)       # the database's side files too
        # Opened once in a process and never closed: closing any handle of a
        # file drops all the locks the process has on it (POSIX).
        self.file = _lock_file(self.dir / "locks")
        self.io = threading.Lock()          # msvcrt locks at the file's position
        self.db = threading.RLock()         # the innermost lock of all
        self.wake = threading.Event()
        self.closing = False
        self.is_lead = False
        self.copy = 0
        self.conn = None
        self.old: list[tuple[float, int]] = []      # (when, the number then): see _forget_old
        self.lock(_STARTING, True, None)
        try:
            self._open(port)
        except BaseException:
            # This process runs on alone: no copy that starts later may take it for one.
            with contextlib.suppress(sqlite3.Error):
                if self.conn is not None:
                    self.conn.close()       # what was not committed goes with it
            if self.copy:
                _give_back(self)
            raise
        finally:
            self.unlock(_STARTING)
        self.thread = threading.Thread(target=self._follow, name="copies-follow", daemon=True)

    def _open(self, port: int) -> None:
        path = self.dir / "shared.sqlite3"
        for again in (False, True):
            try:
                self.conn = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
                self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.execute("PRAGMA synchronous=OFF")     # nothing here outlives the copies
                self.conn.executescript(_SCHEMA)
                peers = [c for c, in self.conn.execute("SELECT copy FROM copies")]
                break
            except sqlite3.DatabaseError:
                if again or self._alive_any():
                    raise
                with contextlib.suppress(sqlite3.Error):
                    self.conn.close()
                for end in ("", "-wal", "-shm"):
                    Path(f"{path}{end}").unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
        first = not any(self.alive(c) for c in peers)
        c = self.conn
        c.execute("BEGIN IMMEDIATE")
        if first:
            last = c.execute("SELECT seq FROM sqlite_sequence WHERE name='changes'").fetchone()
            for t in ("shared", "seq", "copies", "run", "changes", "sqlite_sequence"):
                c.execute(f"DELETE FROM {t}")
            # From the clock: never a number of the copies before (marks, pages).
            c.execute("INSERT INTO seq VALUES(?)", (int(time.time() * 1000),))
            seed = max(int(time.time() * 1000), last[0] + 1 if last else 0)
            c.execute("INSERT INTO sqlite_sequence VALUES('changes', ?)", (seed,))
            c.execute("INSERT INTO run VALUES(?,?,0)", (secrets.token_hex(8), time.time()))
        self.run = c.execute("SELECT id, started FROM run").fetchone()
        self.copy = c.execute("INSERT INTO copies(pid, port, started, booted) VALUES(?,?,?,0)",
                              (os.getpid(), port, time.time())).lastrowid
        self.lock(_COPY0 + self.copy, True, None)       # before the others can see it and take it for dead
        c.execute("COMMIT")
        # The oldest revision "what changed since" can be answered from here.
        self.floor = c.execute("SELECT coalesce((SELECT min(rev) - 1 FROM changes), "
                               "(SELECT seq FROM sqlite_sequence WHERE name='changes'))").fetchone()[0]
        size = SLOTS * 8
        marks = os.open(self.dir / "marks", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.fstat(marks).st_size < size:
                os.ftruncate(marks, size)
            self.marks = mmap.mmap(marks, size)
        finally:
            os.close(marks)

    def _alive_any(self) -> bool:
        return any(self.alive(c) for c in range(1, 200))

    # -- bytes of the lock file

    def lock(self, at: int, blocking: bool, end: float | None) -> bool:
        """Asks again and again rather than waits in the system: a wait there
        has no time limit, and the system takes threads of two copies that wait
        for each other's locks in turn for a deadlock (EDEADLK)."""
        pause = 0.0002
        while not self._try(at):
            if not blocking or end is not None and time.monotonic() >= end:
                return False
            time.sleep(pause if end is None else max(0.0, min(pause, end - time.monotonic())))
            pause = min(pause * 2, 0.005)
        return True

    if os.name == "nt":
        def _try(self, at: int) -> bool:
            import msvcrt
            with self.io:
                self.file.seek(at)
                try:
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                    return True
                except OSError as e:
                    if e.errno not in (errno.EACCES, errno.EDEADLK):
                        raise
                    return False

        def unlock(self, at: int) -> None:
            import msvcrt
            with self.io:
                self.file.seek(at)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        def _byte(self, kind: str, at: int) -> None:
            """On Linux a lock of the open file, not of the process: it stays
            when something else in this process opens the file and closes it."""
            import fcntl
            if hasattr(fcntl, "F_OFD_SETLK") and struct.calcsize("P") == 8:
                fcntl.fcntl(self.file.fileno(), fcntl.F_OFD_SETLK,
                            struct.pack("hhqqi4x", getattr(fcntl, kind), os.SEEK_SET, at, 1, 0))
            else:
                fcntl.lockf(self.file.fileno(), fcntl.LOCK_UN if kind == "F_UNLCK" else fcntl.LOCK_EX | fcntl.LOCK_NB, 1, at)

        def _try(self, at: int) -> bool:
            try:
                self._byte("F_WRLCK", at)
                return True
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                return False

        def unlock(self, at: int) -> None:
            self._byte("F_UNLCK", at)

    def alive(self, copy: int) -> bool:
        if copy == getattr(self, "copy", None):
            return True
        if self._try(_COPY0 + copy):
            self.unlock(_COPY0 + copy)
            return False
        return True

    # -- counters every copy sees

    def count(self, slot: int) -> int:
        return struct.unpack_from("<Q", self.marks, slot)[0]

    def mark(self, slot: int, rev: int) -> None:
        """Any number not seen before says "look": one from two copies at once
        may land in either order, and the reader looks again for the second."""
        struct.pack_into("<Q", self.marks, slot, rev)

    def bump(self, slot: int) -> int:
        """Under a lock that no other copy holds."""
        n = (self.count(slot) + 1) & 0xFFFFFFFFFFFFFFFF
        struct.pack_into("<Q", self.marks, slot, n)
        return n

    # -- tables

    def _next(self) -> int:
        self.conn.execute("UPDATE seq SET n=n+1")
        return self.conn.execute("SELECT n FROM seq").fetchone()[0]

    @contextlib.contextmanager
    def _change(self):
        with self.db:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise

    def _owner(self, table, text: str | None) -> int:
        if not callable(table.own) or text is None:
            return self.copy if table.own else 0
        name = str(table.own(loads(text)) or "")
        if not name:
            return 0
        run_id, _, n = name.rpartition("-")
        # One that ended is buried already, perhaps: then nobody would take the row away.
        return int(n) if run_id == self.run[0] and n.isdigit() and self.alive(int(n)) else self.copy

    def write(self, table, rows: list[tuple[str, str | None]], begun=()) -> bool:
        """``begun``: rows that count only where no copy wrote one."""
        owner = "excluded.owner" if callable(table.own) else \
            "CASE WHEN value IS NULL THEN excluded.owner ELSE owner END"
        try:
            rows, begun = ([(table.name, k, v, self.copy, self._owner(table, v)) for k, v in some]
                           for some in (rows, begun))
            with self._change() as c:
                rev = self._next()
                c.executemany("INSERT INTO shared VALUES(?,?,?,?,?,?) ON CONFLICT(name, key) DO NOTHING",
                              [(*row, rev) for row in begun])
                c.executemany("INSERT INTO shared VALUES(?,?,?,?,?,?) ON CONFLICT(name, key) DO UPDATE SET "
                              f"owner={owner}, "
                              "value=excluded.value, copy=excluded.copy, rev=excluded.rev",
                              [(*row, rev) for row in rows])
            self.mark(table.slot, rev)      # after the commit: who sees it finds the rows
            return True
        except sqlite3.Error:
            _failed("write")
            return False

    def read(self, name: str, rev: int) -> list | None:
        try:
            with self.db:
                return self.conn.execute("SELECT rev, key, value, copy FROM shared WHERE name=? AND rev>? ORDER BY rev",
                                         (name, rev)).fetchall()
        except sqlite3.Error:
            _failed("read")
            return None

    # -- the follower

    def _follow(self) -> None:
        swept = peers = time.monotonic()
        while not self.closing:
            self.wake.wait(FOLLOW_S)
            self.wake.clear()
            now = time.monotonic()
            sweep = now - swept >= SWEEP_S
            if sweep:
                swept = now
            # Read before the look at the tables and signals, told after it: who
            # hears of a change finds this copy without what it made stale.
            news = None
            try:
                news = CHANGES[0](self) if CHANGES else None
            except Exception:               # noqa: BLE001 — the follower never ends
                _failed("looking for changes")
            for signal in _SIGNALS:
                try:
                    signal.load(self)
                except Exception:           # noqa: BLE001
                    _failed(f"following {signal.name}")
            for lock in list(_LOCKS):
                try:
                    lock.follow(self, sweep)
                except Exception:           # noqa: BLE001
                    _failed(f"following {lock.name}")
            if news:
                try:
                    CHANGES[1](news)
                except Exception:           # noqa: BLE001
                    _failed("following the changes")
            if now - peers >= PEERS_S:
                peers = now
                try:
                    self.bury()
                except Exception:           # noqa: BLE001
                    _failed("looking for copies that ended")

    def bury(self) -> None:
        """Copies that ended: what they said of their own work goes with them."""
        with self.db:
            peers = [c for c, in self.conn.execute("SELECT copy FROM copies WHERE copy<>?", (self.copy,))]
        for copy in peers:
            if self.alive(copy):
                continue
            with self._change() as c:
                rev = self._next()
                names = [n for n, in c.execute("SELECT DISTINCT name FROM shared WHERE owner=? "
                                               "AND value IS NOT NULL", (copy,))]
                c.execute("UPDATE shared SET value=NULL, copy=0, rev=? WHERE owner=? AND value IS NOT NULL",
                          (rev, copy))
                buried = c.execute("DELETE FROM copies WHERE copy=?", (copy,)).rowcount
            for n in names:
                self.mark(_slot("table:" + n), rev)
            if buried and _GONE:            # by this copy, not by another that looked at the same time
                threading.Thread(target=_after_death, name="copies-gone", daemon=True).start()
        with self._change() as c:
            c.execute("DELETE FROM changes WHERE rev < (SELECT max(rev) FROM changes) - ?", (CHANGES_KEPT,))
        self._forget_old()

    def _forget_old(self) -> None:
        """What was taken out of a table, and what a copy told of files before
        it ended, once every copy has long read it (OLD_S): copies replaced one
        after the other for weeks would let these rows grow. A copy that starts
        later has nothing in memory that they speak of."""
        now = time.monotonic()
        if self.old and now - self.old[-1][0] < OLD_S / 2:
            return
        with self.db:
            self.old.append((now, self.conn.execute("SELECT n FROM seq").fetchone()[0]))
            live = [c for c, in self.conn.execute("SELECT copy FROM copies")]
        read = [n for at, n in self.old if now - at >= OLD_S]
        if not read:
            return
        self.old = [o for o in self.old if o[1] >= read[-1]]
        with self._change() as c:
            c.execute("DELETE FROM shared WHERE rev<=? AND value IS NULL", (read[-1],))
            for signal in _SIGNALS:
                c.execute(f"DELETE FROM shared WHERE name=? AND rev<=? AND copy NOT IN ({','.join('?' * len(live))})",
                          (signal.name, read[-1], *live))

    def close(self) -> None:
        self.closing = True
        self.wake.set()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(5)
        with self.db:
            self.conn.close()
        _give_back(self)


CHANGES: tuple = ()                 # changes.py: (what is new, take it in, from this number on)
_FILES: dict[str, object] = {}      # path -> the open lock file: never closed, see _Shared


def _lock_file(path: Path):
    key = os.path.realpath(path)
    if key not in _FILES:
        _FILES[key] = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "rb+", buffering=0)
    return _FILES[key]


def _give_back(shared: _Shared) -> None:
    for at in (_COPY0 + shared.copy, *((_LEAD,) if shared.is_lead else ())):
        with contextlib.suppress(OSError):
            shared.unlock(at)
    shared.is_lead = False


# ---------------------------------------------------------------------------
# For the hub
# ---------------------------------------------------------------------------

def start(state_dir: Path, port: int = 0) -> int:
    """Share from now on; the number of this copy. Before the hub's threads start."""
    global _ON
    if _ON is None:
        shared = _Shared(state_dir, port)
        for lock in _LOCKS:
            lock.seen = shared.count(lock.slot)
            for t in lock.tables:
                t.rev, t.seen = 0, -1       # everything there is
                if isinstance(t, Table):
                    t.base = {}
                    try:
                        t.begun = t._now()
                    except Exception:       # noqa: BLE001 — its first publish says why
                        t.begun = {}
        for t in _SIGNALS:
            t.rev, t.seen = 0, shared.count(t.slot)     # nothing is remembered yet
        if CHANGES:
            CHANGES[2](shared.floor)
        _ON = shared
        shared.thread.start()
    return _ON.copy


def stop() -> None:
    global _ON
    shared, _ON = _ON, None
    if shared is not None:
        shared.close()


def lead() -> bool:
    """Whether this copy runs what must run once (the schedulers, the restore
    after a restart). Alone: always. Else the first to ask, until it ends."""
    shared = _ON
    if shared is None:
        return True
    if not shared.is_lead:
        with shared.db:
            shared.is_lead = shared.is_lead or shared._try(_LEAD)
    return shared.is_lead


def catch_up() -> None:
    """A look of the follower, now (it is told, not waited for)."""
    if _ON is not None:
        _ON.wake.set()


def peers() -> list[dict]:
    """The copies that run, this one among them."""
    shared = _ON
    if shared is None:
        return []
    with shared.db:
        rows = shared.conn.execute("SELECT copy, pid, port, started, booted FROM copies ORDER BY copy").fetchall()
    return [{"copy": c, "pid": pid, "port": port, "startedAt": at, "booted": bool(up), "me": c == shared.copy}
            for c, pid, port, at, up in rows if shared.alive(c)]


def booted() -> None:
    """This copy is through the steps that must run once before any request."""
    shared = _ON
    if shared is not None:
        with shared._change() as c:
            c.execute("UPDATE copies SET booted=1 WHERE copy=?", (shared.copy,))
            c.execute("UPDATE run SET booted=1")


def lead_or_booted() -> bool:
    """At the start: True for the copy that runs those steps. Any other waits
    here until a copy is through them, and gets False. So does a copy that
    starts just when the lead ended: the others serve, so those steps are over
    for good, whoever leads next."""
    while True:
        led, shared = lead(), _ON       # the lead first: nobody else can be at those steps then
        if shared is None:
            return True
        with shared.db:
            if shared.conn.execute("SELECT booted FROM run").fetchone()[0]:
                return False
        if led:
            return True
        time.sleep(0.05)


def run() -> tuple[str, float]:
    """Of all the copies: a name for this run of the hub, and when its first
    copy started. ("", 0.0) alone."""
    return _ON.run if _ON is not None else ("", 0.0)


def number() -> int:
    """Which copy this is, from 1; 0 alone."""
    return _ON.copy if _ON is not None else 0


def me() -> str:
    """A name for this process as a copy, for a file that says who works on
    something ("" alone); :func:`lives` tells whether that one still runs."""
    return f"{_ON.run[0]}-{_ON.copy}" if _ON is not None else ""


def lives(name) -> bool:
    shared, (run_id, _, n) = _ON, str(name or "").rpartition("-")
    return shared is not None and run_id == shared.run[0] and n.isdigit() and shared.alive(int(n))


def gone(fn) -> None:
    """``fn()`` runs in one of the copies left when another ended, after what
    that one said of its own work is taken away."""
    _GONE.append(fn)


def _after_death() -> None:
    for fn in _GONE:
        try:
            fn()
        except Exception:                   # noqa: BLE001
            _failed("after a copy ended")


def floor() -> int:
    """The oldest revision "what changed since" can be answered from here."""
    return _ON.floor if _ON is not None else 0


def health() -> dict:
    """``pids``: of the copies that are up, whichever answers."""
    if _ON is None:
        return {"on": False}
    there = peers()
    return {"on": True, "copy": _ON.copy, "lead": _ON.is_lead, "copies": len(there),
            "pids": sorted(p["pid"] for p in there if p["booted"])}


def add_change(kind: str, id: str) -> int:
    """changes.note when shared. The revision every copy knows it by; 0 when it
    is told later, once this thread lets go of the locks it holds."""
    me = _me()
    if me.locks:
        me.notes.append((kind, id))
        return 0
    return _tell([(kind, id)])


def _tell(notes: list[tuple[str, str]]) -> int:
    shared, rev = _ON, 0
    if shared is None:
        return rev
    try:
        with shared._change() as c:
            for row in dict.fromkeys(notes):
                rev = c.execute("INSERT INTO changes(kind, id) VALUES(?,?)", row).lastrowid
    except sqlite3.Error:
        _failed("noting a change")
    shared.wake.set()
    return rev


def has_change(rev: int) -> bool:
    """Whether some copy has noted a change of this number."""
    shared = _ON
    if shared is None:
        return False
    try:
        with shared.db:
            return shared.conn.execute("SELECT 1 FROM changes WHERE rev=?", (rev,)).fetchone() is not None
    except sqlite3.Error:
        _failed("looking for a change")
        return False


def changes_after(rev: int, shared: "_Shared | None" = None) -> list[tuple[int, str, str]]:
    shared = shared or _ON
    if shared is None:
        return []
    try:
        with shared.db:
            return shared.conn.execute("SELECT rev, kind, id FROM changes WHERE rev>? ORDER BY rev", (rev,)).fetchall()
    except sqlite3.Error:
        _failed("reading the changes")
        return []

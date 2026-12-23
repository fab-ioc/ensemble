"""A chat's messages, left in its log (#497, P547 step 12).

With every read on the database, the hub keeps no whole chat in memory. A
room's ``messages`` is then a :class:`LogMessages`: it looks like the list the
hub had, but holds only where each message's line begins and ends in the log
and when it was sent (24 bytes a message) and reads the lines that are asked for.

It is a chat as it was when it was read, as the list was: later messages go to
the end of the log and are not in it, and before the log is written again (a
message taken back, a pruned task) :func:`replacing` has those who still hold the
old one read it. Read the messages, never change them: others may hold the same
ones. ``append`` keeps the new message until the room is saved; any other
change makes it a plain list, of this one holder.

The messages read of a chat somebody looks at are kept while they do
(:func:`viewed`): each of its polls asks for the same ones. A few chats, up to
KEPT_BYTES of their logs together, however many are opened.

A log that cannot be read just now raises its OSError: it is never read as an
empty chat (#256).

The database is not asked here: a change to a chat needs the chat as the file
has it, and the database may be a moment behind (``docs/database.md``).
"""
from __future__ import annotations

import array
import collections.abc
import contextlib
import copy
import json
import os
import threading
import time
import weakref
from pathlib import Path

import copies

CHUNK = 1 << 18             # bytes read at a time by one who goes through a chat

_LOCK = threading.Lock()
_LIVE: dict[str, weakref.WeakSet] = {}      # log path -> the _Lines of it still held
_SWAP = threading.RLock()   # held while a log becomes another, and while new _Lines are checked against theirs

KEPT_CHATS = 8              # the chats looked at now whose messages are kept
KEPT_BYTES = 64 << 20       # of their logs, all together
KEPT_S = 180.0              # after the last look a chat's are let go
BUSY_S = 30.0               # one looked at this lately does not make room for another
_VIEWED: dict[str, list] = {}               # log path -> [its _Lines, when it was last looked at] (_LOCK)


class _Lines:
    """Where the messages of one log are. ``frozen``: the messages, once the
    log is about to be another. ``kept``: those read so far of a chat looked at
    now, by their place (None: not read yet); None for any other chat.
    ``lost``: the log became another before these could be read (#519)."""

    __slots__ = ("path", "starts", "ends", "sent", "size", "frozen", "lost", "places", "kept", "kept_bytes",
                 "ino", "other", "__weakref__")

    def __init__(self, path: Path):
        self.path = path
        self.starts, self.ends = array.array("Q"), array.array("Q")
        self.sent = array.array("d")        # each message's ``ts``
        self.size = 0                       # the log's, when these were its lines
        self.frozen: list[dict] | None = None
        self.lost = False
        self.places: dict[tuple, tuple] = {}    # words -> (lines looked at, those that hold one)
        self.kept: list[dict | None] | None = None
        self.kept_bytes = 0
        self.ino = 0                        # the file they were read from, and whether
        self.other = False                  # another copy of the hub made it another since

    def register(self) -> None:
        """From now on :func:`replacing` knows of them."""
        with _LOCK:
            for gone in [p for p, held in _LIVE.items() if not held]:
                del _LIVE[gone]
            _LIVE.setdefault(str(self.path), weakref.WeakSet()).add(self)

    def count(self, n: int) -> int:
        """How many of the first ``n`` there are: fewer when another program
        cut the log."""
        return n if self.frozen is None else min(n, len(self.frozen))

    def have(self, a: int, b: int) -> list[dict | None]:
        """The messages a to b as far as they are kept, None for the others."""
        got = (self.kept or [])[a:b]
        return got + [None] * (b - a - len(got))

    def keep(self, at: list[int], msgs: list[dict]) -> None:
        """These messages, at these places, are read: kept if the chat is
        looked at and there is room."""
        if self.kept is None:
            return
        with _LOCK:
            if self.kept is None or self.frozen is not None or not at:
                return
            self.kept += [None] * (max(at) + 1 - len(self.kept))
            new = [(i, m) for i, m in zip(at, msgs) if self.kept[i] is None]
            size = sum(self.ends[i] - self.starts[i] for i, _m in new)
            now = time.monotonic()
            for path, (lines, seen) in sorted(_VIEWED.items(), key=lambda x: x[1][1]):
                if sum(v[0].kept_bytes for v in _VIEWED.values()) + size <= KEPT_BYTES:
                    break
                if lines is not self and now - seen > BUSY_S:
                    _drop(path)
            if sum(v[0].kept_bytes for v in _VIEWED.values()) + size > KEPT_BYTES:
                return
            for i, m in new:
                self.kept[i] = m
            self.kept_bytes += size

    def raw(self, a: int, b: int) -> list[bytes] | None:
        """The lines a to b; None when ``frozen`` has the messages."""
        if a >= b:
            return []
        if self.frozen is not None:
            return None
        first, last = self.starts[a], self.ends[b - 1]

        def read():
            with open(self.path, "rb") as f:
                if copies.on() and os.fstat(f.fileno()).st_ino != self.ino:
                    self.other = True
                f.seek(first)
                return f.read(last - first)
        data = self._tried(read)
        # Looked at after the read: it is set before the log is replaced.
        if self.frozen is not None:
            return None
        if self.lost:
            raise OSError(f"{self.path.name}: written again before its messages were read")
        _REPLACED.now()
        if len(data) != last - first or self.other:
            self._changed()
            return None
        return [data[self.starts[i] - first:self.ends[i] - first] for i in range(a, b)]

    def holding(self, words: tuple, n: int) -> list[int]:
        """The places below ``n`` whose line holds one of ``words``: kept, so
        a line is looked at once (a log only grows; another is other _Lines).
        For words that are always the same, never an id."""
        done, places = self.places.get(words) or (0, array.array("L"))
        if done < n:
            find, more = [w.encode("utf-8") for w in words], array.array("L", places)
            for a, b in parts(self, done, n):
                lines = self.raw(a, b)
                if lines is None:
                    return list(range(n))       # frozen: every message is looked at
                more.extend(i for i, x in enumerate(lines, a) if any(w in x for w in find))
            places = more
            self.places[words] = (n, places)
        return [i for i in places if i < n]

    def such(self, name: str, test, n: int) -> tuple[list[int], set]:
        """The places below ``n`` whose message ``test`` says yes to, and the
        ids of all of those: each message is looked at once, ever. ``test``
        goes by the message alone; ``name`` is its own."""
        done, places, ids = self.places.get((name,)) or (0, array.array("L"), set())
        if done < n:
            places, ids = array.array("L", places), set(ids)
            for a, b in parts(self, done, n):
                got = self.read(a, b)
                if self.frozen is not None:     # another log, maybe: nothing is remembered of it
                    got = self.frozen[:n]
                    return [i for i, m in enumerate(got) if test(m)], {m.get("id") for m in got}
                for i, m in enumerate(got, a):
                    ids.add(m.get("id"))
                    if test(m):
                        places.append(i)
            self.places[(name,)] = (n, places, ids)
        return [i for i in places if i < n], ids

    def some(self, places: list[int]) -> list[dict]:
        """The messages at these places, in order."""
        kept = self.kept
        if kept:
            got = [kept[i] if i < len(kept) else None for i in places]
            miss = [i for i, m in zip(places, got) if m is None]
            if not miss:
                return got
            if len(miss) < len(places):
                more = self.some(miss)
                if self.frozen is None:
                    more = iter(more)
                    return [next(more) if m is None else m for m in got]
        out, at = [], 0
        while at < len(places):         # those near one another are read together
            end, first = at + 1, self.starts[places[at]]
            while end < len(places) and self.ends[places[end]] - first <= CHUNK // 16:
                end += 1
            a = places[at]
            lines = self.raw(a, places[end - 1] + 1)
            try:
                out += ([self.frozen[i] for i in places[at:end] if i < len(self.frozen)] if lines is None
                        else [json.loads(lines[i - a]) for i in places[at:end]])
            except ValueError:
                self._changed()
                out += [self.frozen[i] for i in places[at:end] if i < len(self.frozen)]
            at = end
        if self.frozen is None:
            self.keep(places, out)
        return out

    def read(self, a: int, b: int) -> list[dict]:
        got, first, last = [], a, b
        if self.kept:                       # only what is between those not kept is read
            got = self.have(a, b)
            miss = [i for i, m in enumerate(got, a) if m is None]
            if not miss:
                return got
            first, last = miss[0], miss[-1] + 1
        lines = self.raw(first, last)
        if lines is not None:
            try:
                new = [json.loads(x) for x in lines]
                self.keep(list(range(first, last)), new)
                return got[:first - a] + new + got[last - a:]
            except ValueError:
                self._changed()
        return self.frozen[a:b]

    def _tried(self, read) -> bytes:
        """What ``read`` gives. One that fails is tried again shortly, then
        raises: a log that cannot be read is not an empty one."""
        for wait in (0.02, 0.05, None):
            try:
                return read()
            except OSError as e:
                if self.frozen is not None:
                    return b""              # removed by the hub: its messages are here
                if wait is None:
                    print(f"[rooms] {self.path.stem}: messages not read: {e!r}", flush=True)
                    raise
                time.sleep(wait)

    def _changed(self) -> None:
        """The log is not the one these lines are of, and not by a write of
        the hub's: what it holds now is what there is."""
        out = []
        for line in self._tried(self.path.read_bytes).split(b"\n"):
            try:
                m = json.loads(line) if line.strip() else None
            except ValueError:
                continue
            if isinstance(m, dict):
                out.append(m)
        self._freeze(out)

    def freeze(self) -> None:
        if self.frozen is None:
            self._freeze(self.read(0, len(self.starts)))

    def _freeze(self, messages: list[dict]) -> None:
        """These are the messages from now on, unless there are some already."""
        with _LOCK:                         # nobody keeps one meanwhile
            if self.frozen is None:
                self.frozen, self.places = messages, {}     # the places are of the lines that were
                held = _VIEWED.get(str(self.path))
                if held and held[0] is self:
                    _drop(str(self.path))


def _drop(path: str) -> None:
    """That chat's messages are kept no longer (under _LOCK)."""
    lines, _seen = _VIEWED.pop(path)
    lines.kept, lines.kept_bytes = None, 0


def viewed(messages) -> None:
    """Somebody looks at this chat now: what is read of it is kept, until
    KEPT_S after the last look."""
    if not isinstance(messages, LogMessages) or messages._all is not None:
        return
    lines, now = messages._lines, time.monotonic()
    with _LOCK:
        if lines.frozen is not None:
            return
        path = str(lines.path)
        held = _VIEWED.get(path)
        if held and held[0] is not lines:       # the log was written again since
            _drop(path)
            held = None
        if held:
            held[1] = now
            return
        if len(_VIEWED) >= KEPT_CHATS:
            oldest = min(_VIEWED, key=lambda p: _VIEWED[p][1])
            if now - _VIEWED[oldest][1] <= BUSY_S:
                return                          # else those looked at in turn would push each other out
            _drop(oldest)
        lines.kept, lines.kept_bytes = [], 0
        _VIEWED[path] = [lines, now]


def let_go(all_: bool = False) -> None:
    """The chats nobody looked at for a while are kept no longer."""
    now = time.monotonic()
    with _LOCK:
        for path in [p for p, (_l, seen) in _VIEWED.items() if all_ or now - seen > KEPT_S]:
            _drop(path)


def parts(lines: _Lines, a: int, n: int):
    """(a, b) of the messages from ``a`` to ``n``, about CHUNK bytes at a time."""
    while a < n:
        b, stop = a + 1, lines.starts[a] + CHUNK
        while b < n and lines.ends[b] <= stop:
            b += 1
        yield a, b
        a = b


@contextlib.contextmanager
def replacing(path: Path, must: bool = True, stays: int = 0, known: tuple[_Lines, list[dict]] | None = None):
    """Around a log's replacing, cutting or removing: who holds its messages
    reads them first, and nobody begins to hold them meanwhile. A log that
    cannot be read raises, before anything is replaced; without ``must`` it is
    replaced all the same, and who holds messages after its first ``stays``
    bytes, which stay as they are, has lost them: an error, never other
    messages in their place (#519). ``known``: lines whose messages the caller
    has read already."""
    with _SWAP:
        with _LOCK:
            held = list(_LIVE.get(str(path)) or ())
        for lines in held:
            if lines.lost:
                continue
            try:
                if known and known[0] is lines:
                    lines._freeze(known[1])
                else:
                    lines.freeze()
            except OSError:
                if must:
                    raise
                if lines.size > stays:
                    lines.lost = True
        try:
            yield
        finally:
            _REPLACED.touch(str(path))


def _replaced_elsewhere(path: str) -> None:
    """Another copy of the hub made this log another: who holds messages of it
    here could not be told before, and reads what the log holds now. (The file's
    number alone does not tell: the one after next may have the same.)"""
    with _LOCK:
        for lines in list(_LIVE.get(path) or ()):
            lines.other = True


_REPLACED = copies.Signal("chat_log.replaced", (), _replaced_elsewhere)


def lost(messages) -> bool:
    """Whether these messages can never be read again: the chat is to be read anew."""
    return (isinstance(messages, LogMessages) and messages._all is None
            and messages._lines.lost and messages._lines.frozen is None)


class LogMessages(collections.abc.MutableSequence):
    """The first ``n`` messages of the log, and those appended since."""

    __slots__ = ("_lines", "_n", "_tail", "_all")

    def __init__(self, lines: _Lines, n: int):
        self._lines, self._n = lines, n
        self._tail: list[dict] = []
        self._all: list[dict] | None = None     # a plain list from then on

    # -- reading ---------------------------------------------------------

    def __len__(self) -> int:
        return self._had() + len(self._tail) if self._all is None else len(self._all)

    def _had(self) -> int:
        """How many of its messages are the log's."""
        return self._lines.count(self._n)

    def __getitem__(self, i):
        while True:
            if self._all is not None:
                return self._all[i]
            n = self._had()
            total = n + len(self._tail)
            if isinstance(i, slice):
                a, b, step = i.indices(total)
                if step != 1:
                    return self._whole()[i]
                got = self._lines.read(a, min(b, n)) if a < min(b, n) else []
                out = got + self._tail[max(0, a - n):max(0, b - n)]
            else:
                at = i + total if i < 0 else i
                if not 0 <= at < total:
                    raise IndexError(i)
                out = self._tail[at - n] if at >= n else (self._lines.read(at, at + 1) or [None])[0]
            if self._had() == n:        # else the log was found to be cut: counted again
                return out

    def __iter__(self):
        if self._all is not None:
            yield from self._all
            return
        for a, b in parts(self._lines, 0, self._had()):
            yield from self._lines.read(a, b)
        yield from list(self._tail)

    def __reversed__(self):
        if self._all is not None:
            yield from reversed(self._all)
            return
        yield from reversed(list(self._tail))
        end, size = self._had(), 20                 # most look for something near the end
        while end > 0:
            start = max(0, end - size)
            yield from reversed(self._lines.read(start, end))
            end, size = start, 200

    def _whole(self) -> list[dict]:
        return self._lines.read(0, self._n) + self._tail if self._all is None else self._all

    def picked(self, words: list[str], keep, below: int | None = None) -> list[tuple[int, dict]]:
        """(place, message) of the first ``below`` that ``keep`` says yes to,
        where the line holds one of ``words`` as json.dumps writes them: only
        those are parsed."""
        total = len(self) if below is None else max(0, min(below, len(self)))
        if self._all is not None:
            return [(i, m) for i, m in enumerate(self._all[:total]) if keep(m)]
        out, find = [], [w.encode("utf-8") for w in words]
        for a, b in parts(self._lines, 0, min(total, self._had())):
            have = self._lines.have(a, b) if self._lines.kept else [None]
            if None not in have:
                out += [(i, m) for i, m in enumerate(have, a) if keep(m)]
                continue
            lines = self._lines.raw(a, b)
            if lines is None:
                got = list(enumerate(self._lines.frozen[a:b], a))
            else:
                try:
                    got = [(i, json.loads(x)) for i, x in enumerate(lines, a) if any(w in x for w in find)]
                except ValueError:
                    got = list(enumerate(self._lines.read(a, b), a))
            out += [(i, m) for i, m in got if keep(m)]
        return out + [(i, m) for i, m in enumerate(self._tail, self._had()) if (below is None or i < below) and keep(m)]

    def holding(self, words: tuple, keep, below: int | None = None) -> list[dict]:
        """As :meth:`picked`, without the places, for words that are always the
        same: where they are is remembered, so asking again reads those lines only."""
        total = len(self) if below is None else max(0, min(below, len(self)))
        if self._all is not None:
            return [m for m in self._all[:total] if keep(m)]
        n = min(total, self._had())
        got = self._lines.some(self._lines.holding(words, n)) if n else []
        return [m for m in got + self._tail[:total - n] if keep(m)]

    def since(self, ts: float) -> list[dict]:
        """The messages sent after ``ts``: only those are read."""
        if self._all is None:
            places = [i for i, at in enumerate(self._lines.sent[:self._had()]) if at > ts]
            if places and places[-1] - places[0] == len(places) - 1:        # the end of the chat, as a rule
                got = [m for a, b in parts(self._lines, places[0], places[-1] + 1) for m in self._lines.read(a, b)]
            else:
                got = self._lines.some(places)
            if self._lines.frozen is None:
                return got + [m for m in self._tail if m["ts"] > ts]
        return [m for m in self if m["ts"] > ts]        # another log, maybe: the places are not of it

    def such(self, name: str, test) -> tuple[list[dict], set]:
        """The messages ``test`` says yes to, and every message's id: a chat
        that grew has only its new messages looked at (:meth:`_Lines.such`)."""
        old, new = [], self._tail
        ids: set = set()
        if self._all is not None:
            new = self._all
        elif self._had():
            places, ids = self._lines.such(name, test, self._had())
            old = self._lines.some(places)
        return old + [m for m in new if test(m)], ids | {m.get("id") for m in new}

    def __eq__(self, other):
        if not isinstance(other, (list, LogMessages)):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))

    __hash__ = None

    def __repr__(self) -> str:
        return f"<{len(self)} messages of {self._lines.path.stem}>"

    # -- changing --------------------------------------------------------

    def append(self, m: dict) -> None:
        (self._tail if self._all is None else self._all).append(m)

    def index(self, m: dict, *between) -> int:
        return self._whole().index(m, *between)     # read at once, not a message at a time

    def remove(self, m: dict) -> None:
        self._list().remove(m)

    def _list(self) -> list[dict]:
        if self._all is None:
            self._all = self._whole()
        return self._all

    def __setitem__(self, i, m) -> None:
        self._list()[i] = m

    def __delitem__(self, i) -> None:
        del self._list()[i]

    def insert(self, i: int, m: dict) -> None:
        self._list().insert(i, m)

    def copy(self) -> "LogMessages":
        out = LogMessages(self._lines, self._n)
        out._tail = list(self._tail)
        out._all = None if self._all is None else list(self._all)
        return out

    __copy__ = copy

    def __deepcopy__(self, memo) -> "LogMessages":
        out = self.copy()
        out._tail, out._all = copy.deepcopy(self._tail, memo), copy.deepcopy(self._all, memo)
        return out


def plain(o) -> list[dict]:
    """json.dumps' ``default``: a chat is written as the list it stands for."""
    if isinstance(o, LogMessages):
        return list(o)
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def added(old, new) -> list[dict] | None:
    """What ``new`` has after ``old``, when it is ``old`` with messages
    appended and nothing else; None when that has to be looked at."""
    if (isinstance(old, LogMessages) and isinstance(new, LogMessages) and new._lines is old._lines
            and old._all is None and new._all is None and not old._tail and new._n == old._n):
        return new._tail
    return None


def _sent(m: dict) -> float:
    ts = m.get("ts")
    return float(ts) if isinstance(ts, (int, float)) else 0.0


class Without:
    """A chat with one of its messages taken out, made from the bytes of its
    log: nothing is parsed or written out again, so the hub's lock is not held
    for that (#519). ``data``: the new log. ``messages``: what it holds, to
    read once it is in place. ``known``: the messages as they were, for
    :func:`replacing`."""

    def __init__(self, old: LogMessages, place: int, whole: list[dict]):
        was, raw = old._lines, old._lines._tried(old._lines.path.read_bytes)
        if len(raw) != was.size or raw[was.ends[place]:was.ends[place] + 1] != b"\n":
            raise ValueError("not the log these are the messages of")
        first, after = was.starts[place], was.ends[place] + 1
        self.data = raw[:first] + raw[after:]
        self.known = (was, whole)
        self._lines, cut = _Lines(was.path), after - first
        for name in ("starts", "ends"):
            at = getattr(was, name)
            setattr(self._lines, name, at[:place] + array.array("Q", (x - cut for x in at[place + 1:])))
        self._lines.sent = was.sent[:place] + was.sent[place + 1:]
        self._lines.size = was.size - cut
        self.messages = LogMessages(self._lines, len(self._lines.starts))

    def in_place(self) -> None:
        """The log is this one now (under :func:`replacing`)."""
        self._lines.register()


def without(old, place: int, before, read: list[dict]) -> Without | None:
    """:class:`Without` for a chat as the log has it, None for any other.
    ``read``: the messages of ``before``, the same chat a moment ago, read
    before the caller took its lock; those that came since are read here."""
    if not isinstance(old, LogMessages) or old._all is not None or old._tail:
        return None
    lines = old._lines
    if (not isinstance(before, LogMessages) or before._lines is not lines or lines.frozen is not None
            or lines.lost or old._n != len(lines.starts) or len(read) != before._n or len(read) > old._n):
        return None
    try:
        return Without(old, place, read + lines.read(len(read), old._n))
    except ValueError:
        return None


def scan(path: Path, raw: bytes) -> tuple[LogMessages, int]:
    """The messages of a log whose bytes these are, and how many of its lines
    are damaged. Each line is parsed once, to know that it can be. For
    :func:`load`, which knows that the log is still that one."""
    lines, at, bad = _Lines(path), 0, 0
    while at < len(raw):
        end = raw.find(b"\n", at)
        end = len(raw) if end < 0 else end
        line = raw[at:end]
        if line.strip():
            try:
                m = json.loads(line)
                if isinstance(m, dict):
                    lines.starts.append(at)
                    lines.ends.append(end)
                    lines.sent.append(_sent(m))
            except ValueError:
                bad += 1
        at = end + 1
    lines.size = len(raw)
    return LogMessages(lines, len(lines.starts)), bad


def load(path: Path) -> tuple[LogMessages, int, bytes]:
    """The messages of the log, how many of its lines are damaged, and its
    bytes. A log replaced or cut while it was read is read again: these
    messages would have their places in one and their words in the other."""
    _REPLACED.now()                         # what was replaced so far is not news for these
    for _ in range(20):
        with open(path, "rb") as f:         # open: another file cannot get its number
            raw = path.read_bytes()
            out, bad = scan(path, raw)
            with _SWAP:
                try:
                    now = os.stat(path)
                except FileNotFoundError:
                    continue
                if os.path.samestat(now, os.fstat(f.fileno())) and now.st_size >= len(raw):
                    out._lines.ino = now.st_ino
                    out._lines.register()
                    return out, bad, raw
    raise OSError(f"{path.name}: written again each time it was read")


def saved(old, new, path: Path):
    """The room's messages after its log was written: ``old`` with the lines
    appended to it, or the log read again. ``commit()`` of the pair returned
    gives them, once the room file is written too."""
    tail = added(old, new)
    lines = old._lines if tail is not None else None
    if lines is not None and lines.frozen is None and len(lines.starts) == old._n:
        ends, at = [], lines.size
        for m in tail:
            ends.append((at, at + len(json.dumps(m))))      # ASCII: as many bytes
            at = ends[-1][1] + 1
        try:
            if path.stat().st_size == at:
                def commit():
                    lines.starts.extend(a for a, _b in ends)
                    lines.ends.extend(b for _a, b in ends)
                    lines.sent.extend(_sent(m) for m in tail)
                    lines.size = at
                    return LogMessages(lines, len(lines.starts))
                return commit
        except OSError:
            pass
    got, _bad, _raw = load(path)
    return lambda: got

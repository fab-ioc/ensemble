"""A chat's messages, left in its log (#497, P547 step 12).

With every read on the database, the hub keeps no whole chat in memory. A
room's ``messages`` is then a :class:`LogMessages`: it looks like the list the
hub had, but holds only where each message's line begins and ends in the log
(16 bytes a message) and reads the lines that are asked for.

It is a chat as it was when it was read, as the list was: later messages go to
the end of the log and are not in it, and before the log is written again (a
message taken back, a pruned task) :func:`freeze` has those who still hold the
old one read it. Read the messages, never change them: a message read twice is
two dicts. ``append`` keeps the new message until the room is saved; any other
change makes it a plain list, of this one holder.

The database is not asked here: a change to a chat needs the chat as the file
has it, and the database may be a moment behind (``docs/database.md``).
"""
from __future__ import annotations

import array
import collections.abc
import copy
import json
import threading
import weakref
from pathlib import Path

CHUNK = 1 << 18             # bytes read at a time by one who goes through a chat

_LOCK = threading.Lock()
_LIVE: dict[str, weakref.WeakSet] = {}      # log path -> the _Lines of it still held


class _Lines:
    """Where the messages of one log are. ``frozen``: the messages, once the
    log is about to be another."""

    __slots__ = ("path", "starts", "ends", "size", "frozen", "places", "__weakref__")

    def __init__(self, path: Path):
        self.path = path
        self.starts, self.ends = array.array("Q"), array.array("Q")
        self.size = 0                       # the log's, when these were its lines
        self.frozen: list[dict] | None = None
        self.places: dict[tuple, tuple] = {}    # words -> (lines looked at, those that hold one)
        with _LOCK:
            for gone in [p for p, held in _LIVE.items() if not held]:
                del _LIVE[gone]
            _LIVE.setdefault(str(path), weakref.WeakSet()).add(self)

    def raw(self, a: int, b: int) -> list[bytes] | None:
        """The lines a to b; None when ``frozen`` has the messages."""
        if a >= b:
            return []
        first, last = self.starts[a], self.ends[b - 1]
        try:
            with open(self.path, "rb") as f:
                f.seek(first)
                data = f.read(last - first)
        except OSError:
            data = b""
        # Looked at after the read: it is set before the log is replaced.
        if self.frozen is not None:
            return None
        if len(data) != last - first:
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
        return out

    def read(self, a: int, b: int) -> list[dict]:
        lines = self.raw(a, b)
        if lines is not None:
            try:
                return [json.loads(x) for x in lines]
            except ValueError:
                self._changed()
        return self.frozen[a:b]

    def _changed(self) -> None:
        """The log is not the one these lines are of, and not by a write of
        the hub's: what it holds now is what there is."""
        out = []
        try:
            for line in self.path.read_bytes().split(b"\n"):
                try:
                    m = json.loads(line) if line.strip() else None
                except ValueError:
                    continue
                if isinstance(m, dict):
                    out.append(m)
        except OSError as e:
            print(f"[rooms] {self.path.stem}: messages not read: {e!r}", flush=True)
        if self.frozen is None:
            self.frozen = out

    def freeze(self) -> None:
        if self.frozen is None:
            got = self.read(0, len(self.starts))
            if self.frozen is None:
                self.frozen = got


def parts(lines: _Lines, a: int, n: int):
    """(a, b) of the messages from ``a`` to ``n``, about CHUNK bytes at a time."""
    while a < n:
        b, stop = a + 1, lines.starts[a] + CHUNK
        while b < n and lines.ends[b] <= stop:
            b += 1
        yield a, b
        a = b


def freeze(path: Path) -> None:
    """Before the log is replaced or removed: who holds its messages reads them."""
    with _LOCK:
        held = list(_LIVE.get(str(path)) or ())
    for lines in held:
        lines.freeze()


class LogMessages(collections.abc.MutableSequence):
    """The first ``n`` messages of the log, and those appended since."""

    __slots__ = ("_lines", "_n", "_tail", "_all")

    def __init__(self, lines: _Lines, n: int):
        self._lines, self._n = lines, n
        self._tail: list[dict] = []
        self._all: list[dict] | None = None     # a plain list from then on

    # -- reading ---------------------------------------------------------

    def __len__(self) -> int:
        return self._n + len(self._tail) if self._all is None else len(self._all)

    def __getitem__(self, i):
        if self._all is not None:
            return self._all[i]
        total = len(self)
        if isinstance(i, slice):
            a, b, step = i.indices(total)
            if step != 1:
                return self._whole()[i]
            got = self._lines.read(a, min(b, self._n)) if a < min(b, self._n) else []
            return got + self._tail[max(0, a - self._n):max(0, b - self._n)]
        at = i + total if i < 0 else i
        if not 0 <= at < total:
            raise IndexError(i)
        return self._tail[at - self._n] if at >= self._n else self._lines.read(at, at + 1)[0]

    def __iter__(self):
        if self._all is not None:
            yield from self._all
            return
        for a, b in parts(self._lines, 0, self._n):
            yield from self._lines.read(a, b)
        yield from list(self._tail)

    def __reversed__(self):
        if self._all is not None:
            yield from reversed(self._all)
            return
        yield from reversed(list(self._tail))
        end, size = self._n, 20                 # most look for something near the end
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
        for a, b in parts(self._lines, 0, min(total, self._n)):
            lines = self._lines.raw(a, b)
            if lines is None:
                got = list(enumerate(self._lines.frozen[a:b], a))
            else:
                try:
                    got = [(i, json.loads(x)) for i, x in enumerate(lines, a) if any(w in x for w in find)]
                except ValueError:
                    got = list(enumerate(self._lines.read(a, b), a))
            out += [(i, m) for i, m in got if keep(m)]
        return out + [(i, m) for i, m in enumerate(self._tail, self._n) if i < total and keep(m)]

    def holding(self, words: tuple, keep, below: int | None = None) -> list[dict]:
        """As :meth:`picked`, without the places, for words that are always the
        same: where they are is remembered, so asking again reads those lines only."""
        total = len(self) if below is None else max(0, min(below, len(self)))
        if self._all is not None:
            return [m for m in self._all[:total] if keep(m)]
        n = min(total, self._n)
        got = self._lines.some(self._lines.holding(words, n)) if n else []
        return [m for m in got + self._tail[:total - n] if keep(m)]

    def such(self, name: str, test) -> tuple[list[dict], set]:
        """The messages ``test`` says yes to, and every message's id: a chat
        that grew has only its new messages looked at (:meth:`_Lines.such`)."""
        old, new = [], self._tail
        ids: set = set()
        if self._all is not None:
            new = self._all
        elif self._n:
            places, ids = self._lines.such(name, test, self._n)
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


def scan(path: Path, raw: bytes) -> tuple[LogMessages, int]:
    """The messages of a log whose bytes these are, and how many of its lines
    are damaged. Each line is parsed once, to know that it can be."""
    lines, at, bad = _Lines(path), 0, 0
    while at < len(raw):
        end = raw.find(b"\n", at)
        end = len(raw) if end < 0 else end
        line = raw[at:end]
        if line.strip():
            try:
                if isinstance(json.loads(line), dict):
                    lines.starts.append(at)
                    lines.ends.append(end)
            except ValueError:
                bad += 1
        at = end + 1
    lines.size = len(raw)
    return LogMessages(lines, len(lines.starts)), bad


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
                    lines.size = at
                    return LogMessages(lines, len(lines.starts))
                return commit
        except OSError:
            pass
    got, _bad = scan(path, path.read_bytes())
    return lambda: got

"""Caches with a limit (#485, P547 phase 0).

A hub that ran 2.5 days held 4.7 GB; a restart brought it to 1.4 GB. Its
in-process memos were plain dicts keyed by things that only grow (transcript
paths, sessions, rooms, message texts) and nothing ever let an entry go.

``BoundedDict`` is a dict that keeps at most ``max_entries`` entries, and
optionally at most ``max_weight`` (the sum of ``weigh(value)``: characters,
balloons) and entries no older than ``max_age_s`` (since last written). The
entry written longest ago goes first; that order is kept beside the dict, so a
rewrite replaces the value in place, as a plain dict does, and a reader
without the lock never sees a key that is being rewritten missing. Reads do
not touch the order.

Lock-free readers: ``d.get(k)`` and ``d[k]`` are as safe as on a plain dict,
except that a key the limit or the age sweep let go is gone (``d[k]`` raises
KeyError, as for any key another thread deletes). The sweep thread deletes
without the owner's lock, so a reader that iterates an aged dict (one with
``max_age_s``) iterates ``list(d)``, not ``d``.

``text_memo`` memoises a function of one text by its ``hash()`` and length, so
the memo does not keep the texts alive. A str keeps its own hash, so asking again
of the same str reads none of it: a thread build asks of every message each time
(4,600 lookups a second in a replay, where a blake2b of each text took 3% of the
hub's CPU). The hash is 64 bits and keyed per process: among 32,768 texts a wrong
hit is a chance of about 1 in 30 billion. An ``lru_cache`` keyed by whole
message texts kept one copy of every text it ever saw (#484's two memos).

Every cache made here is named and listed in ``REGISTRY``, which
``/api/metrics`` reads (entries, limit, weight, hits and misses).

A key the limit let go is simply gone: ``del d[k]`` of it does nothing (code
written for a plain dict checks, then deletes; another thread's write may
have let the key go in between). A copy (``copy``, ``copy.copy``,
``copy.deepcopy``, pickle) is a plain dict. Entries past ``max_age_s`` go at
the next write, or within ``SWEEP_S`` when nothing writes.
"""
from __future__ import annotations

import collections
import copy as _copy
import functools
import threading
import time
import weakref

REGISTRY: "weakref.WeakValueDictionary[str, object]" = weakref.WeakValueDictionary()
_EXTRA: dict[str, object] = {}      # name -> a function answering a reading dict
SWEEP_S = 30.0
# The dicts with max_age_s, as weak references: a BoundedDict is unhashable
# (it is a dict), so a WeakSet cannot hold it.
_AGED: "list[weakref.ref]" = []
_SWEEPER: list = []


def _sweep_forever() -> None:
    while True:
        time.sleep(SWEEP_S)
        _sweep_once()


def _sweep_once() -> None:
    """Let the aged entries of every live max_age_s dict go; forget the dead."""
    with _SWEEP_LOCK:
        _AGED[:] = [r for r in _AGED if r() is not None]
        live = [r() for r in _AGED]
    for d in live:
        if d is None:
            continue
        try:
            d.expire()
        except Exception:  # noqa: BLE001 - a sweep never stops the next
            pass


def _start_sweeper() -> None:
    with _SWEEP_LOCK:
        if not _SWEEPER:
            t = threading.Thread(target=_sweep_forever, name="bounded-sweep", daemon=True)
            _SWEEPER.append(t)
            t.start()


_SWEEP_LOCK = threading.Lock()


def register(name: str, reading) -> None:
    """A cache made elsewhere (an ``lru_cache``, a module's own dict) listed
    in /api/metrics: ``reading()`` answers {"entries": n, "limit": n|None}; a None field is left out
    of the answer (no limit: no "limit" key)."""
    _EXTRA[name] = reading


def lru_reading(fn):
    """The reading of a ``functools.lru_cache`` function."""
    def reading() -> dict:
        info = fn.cache_info()
        return {"entries": info.currsize, "limit": info.maxsize, "hits": info.hits, "misses": info.misses}
    return reading


def readings() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name, cache in sorted(list(REGISTRY.items())):
        try:
            out[name] = {k: v for k, v in cache.reading().items() if v is not None}
        except Exception:  # noqa: BLE001 - a reading never breaks /api/metrics
            continue
    for name, reading in sorted(list(_EXTRA.items())):
        try:
            out[name] = {k: v for k, v in reading().items() if v is not None}
        except Exception:  # noqa: BLE001
            continue
    return out


_MISSING = object()


class BoundedDict(dict):
    """A dict with a limit; see the module's docstring. Only ``d[k] = v``,
    ``setdefault`` and ``update`` add entries, and each may let the oldest go.
    """

    def __init__(self, max_entries: int, *, name: str = "", max_age_s: float | None = None,
                 max_weight: int | None = None, weigh=None):
        super().__init__()
        self.max_entries = max(1, int(max_entries))
        self.max_age_s = max_age_s
        self.max_weight = max_weight
        self._weigh = weigh
        self._lock = threading.RLock()
        self._at: dict = {}         # key -> when it was written (only with max_age_s)
        self._w: dict = {}          # key -> its weight (only with max_weight)
        self.weight = 0
        self.evicted = 0
        self._order: collections.OrderedDict = collections.OrderedDict()  # keys, last written last
        self.name = name
        if name:
            REGISTRY[name] = self
        if max_age_s is not None:
            with _SWEEP_LOCK:
                _AGED.append(weakref.ref(self))
            _start_sweeper()

    # -- writes -----------------------------------------------------------
    def __setitem__(self, key, value):
        with self._lock:
            if dict.__contains__(self, key):
                self._forget(key)
            dict.__setitem__(self, key, value)  # in place: the key is never missing
            self._order[key] = None             # last: a rewritten key is the newest now
            if self.max_age_s is not None:
                self._at[key] = time.monotonic()
            if self.max_weight is not None:
                w = self._weight_of(value)
                self._w[key] = w
                self.weight += w
            self._trim(keep=key)

    def setdefault(self, key, default=None):
        with self._lock:
            if dict.__contains__(self, key):
                return dict.__getitem__(self, key)
            self[key] = default
            return default

    def update(self, *args, **kw):
        for k, v in dict(*args, **kw).items():
            self[k] = v

    def __delitem__(self, key):
        with self._lock:
            if dict.pop(self, key, _MISSING) is not _MISSING:
                self._forget(key)

    # -- copies are plain dicts ---------------------------------------------
    def copy(self):
        return dict(self)

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        return _copy.deepcopy(dict(self), memo)

    def __reduce__(self):
        return (dict, (dict(self),))

    def pop(self, key, *default):
        with self._lock:
            if dict.__contains__(self, key):
                self._forget(key)
            return dict.pop(self, key, *default)

    def popitem(self):
        with self._lock:
            k, v = dict.popitem(self)
            self._forget(k)
            return k, v

    def clear(self):
        with self._lock:
            dict.clear(self)
            self._order.clear()
            self._at.clear()
            self._w.clear()
            self.weight = 0

    def __ior__(self, other):
        self.update(other)
        return self

    # -- limits -----------------------------------------------------------
    def _weight_of(self, value) -> int:
        try:
            return max(0, int(self._weigh(value))) if self._weigh else 1
        except Exception:  # noqa: BLE001 - a value it cannot weigh weighs 1
            return 1

    def _forget(self, key) -> None:
        self._order.pop(key, None)
        self._at.pop(key, None)
        w = self._w.pop(key, None)
        if w:
            self.weight -= w

    def _oldest(self):
        for k in self._order:
            return k
        raise KeyError("empty")

    def _drop_oldest(self) -> None:
        k = self._oldest()
        dict.pop(self, k, None)
        self._forget(k)
        self.evicted += 1

    def _trim(self, keep=None) -> None:
        while dict.__len__(self) > self.max_entries:
            self._drop_oldest()
        if self.max_weight is not None:
            # The newest entry stays even when it alone is over the budget.
            while self.weight > self.max_weight and dict.__len__(self) > 1:
                if self._oldest() == keep:
                    break
                self._drop_oldest()
        if self.max_age_s is not None:
            self.expire()

    def expire(self) -> int:
        """Let the entries not written for max_age_s go; how many went."""
        if self.max_age_s is None:
            return 0
        gone = 0
        with self._lock:
            limit = time.monotonic() - self.max_age_s
            while self._order:
                k = self._oldest()
                if self._at.get(k, limit) > limit:
                    break
                self._drop_oldest()
                gone += 1
        return gone

    def reading(self) -> dict:
        out = {"entries": dict.__len__(self), "limit": self.max_entries, "evicted": self.evicted}
        if self.max_weight is not None:
            out["weight"] = self.weight
            out["weightLimit"] = self.max_weight
        if self.max_age_s is not None:
            out["maxAgeS"] = self.max_age_s
        return out

    def __repr__(self):
        return f"BoundedDict({self.name or '?'}, {dict.__len__(self)}/{self.max_entries})"

    __hash__ = None


class BoundedSet:
    """A set that keeps the ``max_entries`` members added last."""

    def __init__(self, max_entries: int, *, name: str = "", max_age_s: float | None = None):
        self._d = BoundedDict(max_entries, max_age_s=max_age_s)
        self.name = name
        if name:
            REGISTRY[name] = self

    def add(self, item) -> None:
        self._d[item] = None

    def discard(self, item) -> None:
        self._d.pop(item, None)

    def remove(self, item) -> None:
        del self._d[item]

    def clear(self) -> None:
        self._d.clear()

    def update(self, items) -> None:
        for i in items:
            self.add(i)

    def __contains__(self, item) -> bool:
        return item in self._d

    def __len__(self) -> int:
        return len(self._d)

    def __iter__(self):
        return iter(list(self._d))

    def reading(self) -> dict:
        return self._d.reading()


def text_memo(maxsize: int, name: str):
    """Memoise ``fn(text)`` by the text's hash and length (see the module's
    docstring). The answer must not be changed by its callers (a tuple)."""
    def deco(fn):
        memo = BoundedDict(maxsize)
        counts = {"hits": 0, "misses": 0}

        @functools.wraps(fn)
        def wrapper(text: str):
            key = (hash(text), len(text))
            try:
                hit = memo[key]
            except KeyError:
                counts["misses"] += 1
                hit = memo[key] = fn(text)
                return hit
            counts["hits"] += 1
            return hit

        def reading() -> dict:
            return {**memo.reading(), **counts}

        def cache_clear() -> None:
            memo.clear()
            counts.update(hits=0, misses=0)

        wrapper.cache_clear = cache_clear
        wrapper.reading = reading
        wrapper.memo = memo
        register(name, reading)
        return wrapper
    return deco

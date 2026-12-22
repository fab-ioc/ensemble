"""ED-485 item 3: the bounded caches (bounded.py), the /api/sessions ?n=
rounding and the cost said-at reuse rule."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import copy
import gc
import json
import pickle
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bounded  # noqa: E402


def test_oldest_goes_first_and_a_rewrite_is_newest():
    d = bounded.BoundedDict(3)
    for k in "abc":
        d[k] = k
    d["a"] = "A"            # rewritten: now the newest
    d["d"] = "d"            # over the limit: b, the oldest, goes
    assert list(d) == ["a", "c", "d"]   # the value was replaced in place
    d["e"] = "e"            # then c
    assert list(d) == ["a", "d", "e"]
    assert d["a"] == "A"
    assert d.reading() == {"entries": 3, "limit": 3, "evicted": 2}


def test_a_rewritten_key_is_never_missing_for_a_reader_without_the_lock():
    d = bounded.BoundedDict(10)
    d["k"] = 0
    stop, misses = threading.Event(), []

    def rewrite():
        i = 0
        while not stop.is_set():
            i += 1
            d["k"] = i

    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)     # switch threads often (the old remove-then-add missed ~10%)
    t = threading.Thread(target=rewrite)
    t.start()
    try:
        for _ in range(300_000):
            if d.get("k") is None:
                misses.append(1)
    finally:
        stop.set()
        t.join()
        sys.setswitchinterval(old)
    assert not misses


def test_setdefault_and_update_respect_the_limit():
    d = bounded.BoundedDict(2)
    assert d.setdefault("x", 1) == 1
    assert d.setdefault("x", 2) == 1
    d.update({"y": 2, "z": 3})
    assert list(d) == ["y", "z"]
    d |= {"w": 4}
    assert list(d) == ["z", "w"]


def test_weight_budget_keeps_the_newest_even_alone_over_it():
    d = bounded.BoundedDict(100, max_weight=10, weigh=len)
    d["a"] = "xxxx"
    d["b"] = "xxxx"
    assert d.weight == 8
    d["c"] = "xxxx"          # 12 > 10: a goes
    assert list(d) == ["b", "c"] and d.weight == 8
    d["big"] = "x" * 50      # alone over the budget: stays, the rest go
    assert list(d) == ["big"] and d.weight == 50
    d.pop("big")
    assert d.weight == 0
    d["e"] = object()        # cannot be weighed (no len): weighs 1
    assert d.weight == 1
    r = d.reading()
    assert r["weight"] == 1 and r["weightLimit"] == 10


def test_age_on_write_and_by_the_sweeper(monkeypatch):
    d = bounded.BoundedDict(10, max_age_s=0.05)
    d["old"] = 1
    time.sleep(0.08)
    d["new"] = 2             # a write lets the aged entries go
    assert list(d) == ["new"]
    assert d.reading()["maxAgeS"] == 0.05
    time.sleep(0.08)
    assert d.expire() == 1 and len(d) == 0
    # The sweeper holds weak references: a dropped dict is pruned, a live one swept.
    gone = bounded.BoundedDict(10, max_age_s=0.01)
    gone_ref = bounded._AGED[-1]
    del gone
    gc.collect()
    live = bounded.BoundedDict(10, max_age_s=0.01)
    live["k"] = 1
    time.sleep(0.03)
    bounded._sweep_once()
    assert not live, "the sweep let the aged entry go with no write"
    assert gone_ref not in bounded._AGED
    assert all(r() is not None for r in bounded._AGED)
    assert bounded._SWEEPER and bounded._SWEEPER[0].daemon


def test_tolerant_delete_and_pop():
    d = bounded.BoundedDict(1)
    d["a"] = 1
    d["b"] = 2               # a went with the limit
    del d["a"]               # a key the limit let go: no error
    assert d.pop("a", None) is None
    with pytest.raises(KeyError):
        d.pop("a")
    assert d.popitem() == ("b", 2)
    d["c"] = 3
    d.clear()
    assert len(d) == 0 and d.weight == 0


def test_copies_are_plain_dicts():
    d = bounded.BoundedDict(5, name="test.copies")
    d["a"] = [1, 2]
    for c in (d.copy(), copy.copy(d), copy.deepcopy(d), pickle.loads(pickle.dumps(d))):
        assert type(c) is dict and c == {"a": [1, 2]}
    deep = copy.deepcopy({"inner": d})
    assert type(deep["inner"]) is dict
    assert deep["inner"]["a"] is not d["a"]
    assert json.loads(json.dumps(d)) == {"a": [1, 2]}


def test_registry_and_readings():
    d = bounded.BoundedDict(7, name="test.registered")
    s = bounded.BoundedSet(3, name="test.set")
    s.update([1, 2, 3, 4])
    bounded.register("test.extra", lambda: {"entries": 42})
    out = bounded.readings()
    assert out["test.registered"]["limit"] == 7
    assert out["test.set"] == {"entries": 3, "limit": 3, "evicted": 1}
    assert out["test.extra"] == {"entries": 42}
    del d
    gc.collect()
    assert "test.registered" not in bounded.readings()


def test_bounded_set():
    s = bounded.BoundedSet(2)
    s.add("a")
    s.add("b")
    s.add("a")               # re-added: newest
    s.add("c")               # b goes
    assert set(s) == {"a", "c"} and "b" not in s and len(s) == 2
    s.discard("zz")
    s.remove("zz")           # tolerant, like the dict
    s.clear()
    assert len(s) == 0


def test_text_memo_does_not_keep_the_text():
    calls = []

    @bounded.text_memo(2, "test.memo")
    def words(text):
        calls.append(text)
        return tuple(text.split())

    big = "word " * 10_000
    assert words(big) == tuple(["word"] * 10_000)
    assert words(big) is words(big)
    assert len(calls) == 1
    assert not any(isinstance(part, str) for k in words.memo for part in k)
    words("a b")
    words("c d")             # big goes (limit 2)
    words(big)
    assert len(calls) == 4
    r = words.reading()
    assert r["hits"] == 2 and r["misses"] == 4 and r["entries"] == 2
    words.cache_clear()
    assert words.reading()["entries"] == 0 and words.reading()["hits"] == 0
    assert words("\ud800 lone") == ("\ud800", "lone")   # a lone surrogate too


def test_text_memo_hit_reads_none_of_the_text():
    """A thread build asks the memos of every message of a chat, every time:
    a hit on the same str uses the hash it already keeps (as lru_cache does),
    so it neither encodes nor walks the text."""
    class Text(str):
        walked = 0

        def encode(self, *a, **k):
            Text.walked += 1
            return str.encode(self, *a, **k)

        def __iter__(self):
            Text.walked += 1
            return str.__iter__(self)

    memo = bounded.text_memo(8, "test.memoHit")(lambda text: (len(text),))
    t = Text("word " * 1000)
    memo(t)
    Text.walked = 0
    for _ in range(50):
        assert memo(t) == (5000,)
    assert Text.walked == 0
    assert memo.reading()["hits"] == 50


def test_text_memo_tells_texts_apart():
    memo = bounded.text_memo(5000, "test.memoApart")(lambda text: (text,))
    texts = [f"P{i} and #{i % 7}" for i in range(4000)] + ["", " ", "a", "A"]
    for _ in range(2):
        assert all(memo(t) == (t,) for t in texts)
    assert memo.reading()["entries"] == len(texts)


def test_sessions_n_rounds_to_six_lists():
    import dashboard
    assert dashboard.SESSIONS_NS == (50, 100, 200, 300, 500, 1000)
    cases = {None: 200, "": 200, "x": 200, "0": 200, "-3": 200, "1": 50, "50": 50,
             "51": 100, "200": 200, "201": 300, "999": 1000, "1000": 1000, "5000": 1000, 7: 50}
    for raw, want in cases.items():
        assert dashboard.sessions_n(raw) == want, raw


def test_cost_refills_said_at_after_the_limit_let_it_go(tmp_path):
    import dashboard
    p = tmp_path / "s.jsonl"
    p.write_text(json.dumps({
        "type": "assistant", "timestamp": "2026-12-21T10:00:00Z",
        "message": {"id": "m1", "model": "claude-opus-5-5",
                    "usage": {"input_tokens": 10, "output_tokens": 5}},
    }) + "\n")
    first = dashboard.compute_session_cost(p)
    assert p in dashboard._SAID_AT
    said = dashboard._SAID_AT[p]
    del dashboard._SAID_AT[p]            # as if the limit let it go
    assert p in dashboard._COST_CACHE
    again = dashboard.compute_session_cost(p)
    assert again == first
    assert dashboard._SAID_AT.get(p) == said, "the said-at was not refilled"

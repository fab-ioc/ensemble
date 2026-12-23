"""The database writing (state_db.py) in two copies of the hub on one state."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import sys

import pytest

from copies_peer import copies_of_hub

SETUP = """
import json, time, sqlite3
from pathlib import Path
import state_db, copies
D = Path.home() / ".ensemble"
(D / "rooms").mkdir(parents=True, exist_ok=True)
copied = []
real_copy = state_db.full_copy
def full_copy(d):
    copied.append(1)
    time.sleep(0.3)
    return real_copy(d)
state_db.full_copy = full_copy
state_db.AGAIN.append(lambda: state_db.switch(True, D))
def room(i, title):
    (D / "rooms" / f"{i}.json").write_text(json.dumps({"id": i, "title": title, "messages": []}))
    state_db.note("chat", i)
def ready():
    w = state_db._WRITER
    return bool(w and w.ready and w.settle(0))
def files():
    c = sqlite3.connect(D / state_db.DB_NAME)
    try:
        return sorted(p for p, in c.execute("SELECT path FROM files") if p.startswith("rooms/"))
    finally:
        c.close()
"""


@pytest.fixture
def two(tmp_path):
    with copies_of_hub(tmp_path, SETUP) as peers:
        yield peers


def test_one_full_copy_then_saves_stop_and_start_again(two):
    a, b = two
    a.run("room('room-00000001', 'one')")
    for p in two:
        p.send("state_db.switch(True, D)", "exec")
    for p in two:
        p.answer()
    for p in two:
        p.soon("ready()", within=20)
    assert a("len(copied)") + b("len(copied)") == 1

    a.run("room('room-00000002', 'two')")
    b.soon("ready() and 'rooms/room-00000002.json' in files()", within=3)

    # A failure in one stops both, and both stay stopped.
    a.run("state_db._stopped(state_db._WRITER, 'a test')")
    b.soon("state_db._WRITER is None", within=2)
    assert b("state_db.health(D)['state']") == "stopped"
    b.run("state_db.switch(True, D)")
    assert b("state_db._WRITER is None")

    # A person starts it again in the other copy: both write.
    assert b("state_db.start_again(D)") == ""
    for p in two:
        p.soon("ready()", within=20)
    assert a("len(copied)") + b("len(copied)") == 1


def test_a_save_in_a_copy_that_still_starts_its_writing(two):
    a, b = two
    a.run("state_db.switch(True, D)")
    a.soon("ready()", within=20)
    a.run("state_db._COPY_ALONE.acquire()")         # the other copy's start waits
    b.run("state_db.switch(True, D); room('room-00000003', 'three')")
    a.soon("ready() and 'rooms/room-00000003.json' in files()", within=3)
    assert b("state_db._WRITER is None")
    a.run("state_db._COPY_ALONE.release()")
    b.soon("ready()", within=20)


@pytest.mark.skipif(sys.platform != "linux", reason="elsewhere a lock is the process's own")
def test_reading_the_file_of_locks_lets_go_of_none(two):
    a, b = two
    a.run("lock = copies.Lock('a test'); lock.acquire(); (D / 'copies' / 'locks').read_bytes()")
    b.run("lock = copies.Lock('a test')")
    assert not b("lock.acquire(timeout=0.2)")
    a.run("lock.release()")
    assert b("lock.acquire(timeout=0.2)")

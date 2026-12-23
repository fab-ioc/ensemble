"""The layer several copies of the hub share (copies.py, #498), between real processes."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import copies                                           # noqa: E402
from copies_peer import Peer, copies_of_hub             # noqa: E402

SETUP = """
import copies, changes, threading, time
lock = copies.RLock("t.lock")
table, group, work, loose, heard, dropped = {}, set(), {}, {}, [], []
copies.share("t.table", lock, table)
copies.share("t.group", lock, group)
copies.share("t.work", lock, work, own=True)
copies.share("t.loose", None, loose)
signal = copies.Signal("t.signal", lock, heard.append)
other = copies.Lock("t.other", forget=lambda: dropped.append(1))
long = copies.RLock("t.long", long=True)
slow = {}
copies.share("t.slow", long, slow)
turns, noted, ended = {}, [], []
class Counted(dict):
    def __setitem__(self, k, v):
        super().__setitem__(k, v); noted.append(k)
    def pop(self, k, *d):
        noted.append("-" + k); return super().pop(k, *d)
counted = Counted()
copies.share("t.turns", lock, turns, own=lambda v: v["by"])
copies.share("t.counted", lock, counted, quiet=True)
copies.gone(lambda: ended.append(1))
def put(d, k, v, by=lock):
    with by:
        d[k] = v
def held(by, s):
    def run():
        with by:
            time.sleep(s)
    t = threading.Thread(target=run); t.start(); time.sleep(0.05)
"""


class TwoCopies(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        cm = copies_of_hub(self.home, SETUP)
        self.a, self.b = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)

    def test_a_lock_holds_in_the_other_copy(self):
        self.a.run("held(lock, 0.6)")
        self.assertFalse(self.b("lock.acquire(False)"))
        self.assertFalse(self.b("lock.acquire(timeout=0.1)"))
        t = time.monotonic()
        self.assertTrue(self.b("lock.acquire()"))
        self.assertGreater(time.monotonic() - t, 0.2)
        self.b.run("lock.release()")

    def test_counting_from_both_loses_nothing(self):
        self.a.run("table['n'] = 0")
        self.b.soon("table.get('n')", 0)
        code = "for _ in range(500):\n    with lock:\n        table['n'] += 1"
        self.a.send(code, "exec"), self.b.send(code, "exec")
        self.a.answer(), self.b.answer()
        with self.subTest("whoever takes the lock has the newest"):
            self.a.run("lock.acquire(); n = table['n']; lock.release()")
            self.assertEqual(self.a("n"), 1000)
        self.b.soon("table['n']", 1000)

    def test_the_lock_of_a_killed_copy_is_free(self):
        self.a.run("lock.acquire()")
        self.assertFalse(self.b("lock.acquire(False)"))
        self.a.kill()
        self.assertTrue(self.b("lock.acquire(timeout=2)"))

    def test_a_table_is_the_same_without_taking_its_lock(self):
        self.a.run("put(table, ('r', 1), {'at': 1.5, 'who': {'x'}, 'items': [{'id': 'i', 'n': 1}]})")
        self.b.soon("('r', 1) in table")
        self.assertTrue(self.b("table[('r', 1)] == {'at': 1.5, 'who': {'x'}, 'items': [{'id': 'i', 'n': 1}]}"))
        self.b.run("item = table[('r', 1)]['items'][0]")
        self.a.run("with lock: table[('r', 1)]['items'][0]['n'] = 2; table[('r', 1)]['items'].insert(0, {'id': 'j'})")
        self.b.soon("item['n']", 2)
        self.assertTrue(self.b("table[('r', 1)]['items'][1] is item"))
        self.b.run("with lock: del table[('r', 1)]")
        self.a.soon("('r', 1) in table", False)
        self.a.run("with lock: group.add('g')")
        self.b.soon("'g' in group")
        self.b.run("with lock: group.discard('g')")
        self.a.soon("'g' in group", False)

    def test_a_table_changed_without_its_lock(self):
        self.a.run("loose['k'] = [1]; table['bare'] = 2")
        self.b.soon("loose.get('k')", [1])
        self.b.soon("table.get('bare')", 2)
        self.a.run("loose['k'].append(2)")
        self.b.soon("loose.get('k')", [1, 2])

    def test_a_table_under_a_lock_held_for_long(self):
        self.a.run("long.acquire(); slow['now'] = 1; changes.note('chat', 'told')")
        self.b.soon("slow.get('now')", 1)
        self.b.soon("[c['id'] for c in changes.since(changes._FLOOR)['changes']]", ["told"])

    def test_own_rows_go_with_the_copy_that_made_them(self):
        self.a.run("put(work, 'run', {'by': 'a'}); put(table, 'stays', 1)")
        self.b.soon("'run' in work")
        self.b.run("put(work, 'mine', 1)\nwith lock: work['run']['stopped'] = True")   # asked to stop, by another
        self.a.soon("work['run'].get('stopped')", True)
        self.a.kill()
        self.b.soon("sorted(work)", ["mine"], within=3)
        self.assertTrue(self.b("'stays' in table"))

    def test_a_row_taken_over_stays_when_its_first_copy_ends(self):
        self.a.run("put(turns, 'x', {'by': copies.me()}); put(turns, 'y', {'by': copies.me()})")
        self.b.soon("len(turns)", 2)
        self.b.run("with lock: turns['x']['by'] = copies.me()")
        self.a.soon("turns['x']['by'] == copies.me()", False)
        self.a.kill()
        self.b.soon("list(turns)", ["x"], within=3)
        self.b.soon("ended", [1])

    def test_another_copys_change_is_not_noted_again(self):
        self.a.run("put(counted, 'k', 1)")
        self.b.soon("counted.get('k')", 1)
        self.a.run("with lock: counted.pop('k')")
        self.b.soon("'k' in counted", False)
        self.assertEqual((self.a("noted"), self.b("noted")), (["k", "-k"], []))

    def test_an_item_that_did_not_change_is_the_same_object(self):
        self.a.run("put(table, 'q', ['first line', ('a', 1), 'last line'])")
        self.b.soon("len(table.get('q', ()))", 3)
        self.b.run("line, pair = table['q'][0], table['q'][1]")
        self.a.run("with lock: table['q'].insert(0, 'new')")
        self.b.soon("table['q'][0]", "new")
        self.assertTrue(self.b("table['q'][1] is line and table['q'][2] is pair"))

    def test_a_signal_and_a_forget(self):
        self.a.run("signal.touch('room-1')")
        self.b.soon("heard", ["room-1"])
        self.assertEqual(self.a("heard"), [])
        self.a.run("with other: pass")
        self.b.run("with other: n = len(dropped)")
        self.assertEqual(self.b("n"), 1)
        self.b.run("with other: n = len(dropped)")
        self.assertEqual(self.b("n"), 1, "nobody else held it since")

    def test_the_change_counter(self):
        first = self.a("changes.revision()")
        self.a.run("rev = changes.note('chat', 'r1')")
        self.assertGreater(self.a("rev"), first)
        self.b.soon("changes.revision() >= %d" % self.a("rev"))
        self.b.run("changes.note('tasks', 'r2')")
        self.a.soon(f"[c['id'] for c in changes.since({first})['changes']]", ["r1", "r2"])
        self.assertEqual(self.a("changes.revision()"), self.b("changes.revision()"))
        self.assertTrue(self.a(f"changes.since({first - 1})['reset']"))

    def test_a_request_waits_for_the_change_it_heard_of(self):
        self.a.run("rev = changes.note('chat', 'r1')")
        self.b.run(f"with changes.at_least({self.a('rev')}): seen = changes.revision()")
        self.assertGreaterEqual(self.b("seen"), self.a("rev"))

    def test_a_change_is_never_told_before_what_it_is_about(self):
        """The page of the other copy fetches as soon as it hears."""
        self.b.run("bad = []\ntook = copies.CHANGES[1]\n"
                   "def look(rows):\n"
                   "    bad.extend(r for r in rows if r[1] == 'chat' and table.get('v', 0) < int(r[2]))\n"
                   "    took(rows)\n"
                   "copies.CHANGES = (copies.CHANGES[0], look, None)")
        self.a.run("for i in range(1, 200):\n    with lock:\n        changes.note('chat', str(i))\n"
                   "        time.sleep(0.001); table['v'] = i")
        self.b.soon("table.get('v')", 199)
        self.b.soon("changes._RING[-1][2]", "199")
        self.assertEqual(self.b("bad"), [])

    def test_the_lead_passes_on(self):
        self.assertTrue(self.a("copies.lead()"))
        self.assertFalse(self.b("copies.lead()"))
        self.assertEqual(self.b("len(copies.peers())"), 2)
        self.a.kill()
        self.b.soon("copies.lead()", within=3)
        self.b.soon("len(copies.peers())", 1, within=3)

    def test_a_copy_that_starts_later_has_it_all(self):
        self.a.run("put(table, 'k', 1); changes.note('chat', 'before')")
        c = Peer(self.home, SETUP)
        self.addCleanup(c.close)
        c.begin()
        c.soon("table.get('k')", 1)
        self.assertEqual(c("copies.run()"), self.a("copies.run()"))


class BothAtOnce(unittest.TestCase):
    def test_what_a_module_begins_with_is_no_change(self):
        """A copy that began when nothing was shared yet hands its start values
        on after the other one's real change: the change stays."""
        with tempfile.TemporaryDirectory() as home:
            begun = """
state = {'last': 0.0, 'same': 1, 'gone': 1}
copies.share('t.state', lock, state)
copies.SWEEP_S = 0.5
"""
            with copies_of_hub(Path(home), SETUP + begun) as (a, b):
                b.soon("[t.seen >= 0 and not t.base for t in lock.tables if t.name == 't.state'][0]")
                a.run("with lock: state['last'] = 5.0; del state['gone']")
                time.sleep(1.2)
                for one in (a, b):
                    self.assertEqual(one("state"), {"last": 5.0, "same": 1})
                b.run("with lock: state['last'] = 0.0")
                a.soon("state['last']", 0.0)
                # A start value that went and came back is a change like any other.
                b.run("with lock: state['gone'] = 1")
                a.soon("state.get('gone')", 1)
                a.run("with lock: del state['same']")
                a.run("with lock: state['same'] = 1")
                time.sleep(1.2)
                for one in (a, b):
                    self.assertEqual(one("state"), {"last": 0.0, "same": 1, "gone": 1})


class SignalsWithoutALock(unittest.TestCase):
    def test_a_touch_of_both_copies_at_once_reaches_both(self):
        """This copy's touch of a key does not take away the other's, which it has not heard of yet."""
        with tempfile.TemporaryDirectory() as home:
            bare = "told = []\nbare = copies.Signal('t.bare', (), told.append)\n"
            with copies_of_hub(Path(home), SETUP + bare) as (a, b):
                for i in range(20):
                    b.run(f"bare.touch('k{i}')")
                    a.run(f"bare.touch('k{i}')")
                for one in (a, b):
                    one.soon("sorted(set(told), key=lambda k: int(k[1:]))", [f"k{i}" for i in range(20)])

    def test_the_follower_outlives_an_error(self):
        with tempfile.TemporaryDirectory() as home:
            with copies_of_hub(Path(home), SETUP) as (a, b):
                b.run("bad = copies.Signal('t.bad', (), None); bad.load = lambda shared: 1 / 0\n"
                      "was = copies.CHANGES; copies.CHANGES = (lambda s: 1 / 0, *was[1:])")
                time.sleep(0.5)
                b.run("copies.CHANGES = was")
                a.run("loose['k'] = 1")
                b.soon("loose.get('k')", 1)


class AStartBesideOthers(unittest.TestCase):
    def test_the_first_steps_are_not_run_again_when_the_lead_just_ended(self):
        with tempfile.TemporaryDirectory() as home:
            with copies_of_hub(Path(home), SETUP) as (a, b):
                self.assertTrue(a("copies.lead_or_booted()"))
                a.run("copies.booted()")
                self.assertFalse(b("copies.lead_or_booted()"))
                b.run("copies.booted()")
                new = Peer(Path(home), SETUP)
                try:
                    new.begin()
                    a.kill()
                    self.assertTrue(new("copies.lead()"), "faster than the copy that serves")
                    self.assertFalse(new("copies.lead_or_booted()"))
                finally:
                    new.close()

    def test_a_lead_that_ends_in_those_steps_leaves_them_to_the_next(self):
        with tempfile.TemporaryDirectory() as home:
            with copies_of_hub(Path(home), SETUP) as (a, b):
                self.assertTrue(a("copies.lead_or_booted()"))
                b.send("copies.lead_or_booted()", "eval")
                time.sleep(0.3)
                a.kill()
                self.assertTrue(b.answer())


class OneAfterAnother(unittest.TestCase):
    def test_nothing_outlives_the_last_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            with copies_of_hub(Path(tmp), SETUP, n=1) as (a,):
                a.run("put(table, 'k', 1); changes.note('chat', 'x')")
                run, floor = a("copies.run()"), a("copies.floor()")
            with copies_of_hub(Path(tmp), SETUP, n=1) as (b,):
                b.run("with lock: pass")
                self.assertEqual(b("table"), {})
                self.assertNotEqual(b("copies.run()"), run)
                self.assertGreater(b("copies.floor()"), floor)

    def test_a_damaged_file_is_made_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            at = Path(tmp) / ".ensemble" / "copies"
            at.mkdir(parents=True)
            (at / "shared.sqlite3").write_bytes(b"no database" * 500)
            with copies_of_hub(Path(tmp), SETUP) as (a, b):
                a.run("put(table, 'k', 1)")
                b.soon("table.get('k')", 1)


class Alone(unittest.TestCase):
    """Off, a lock is the plain lock of threading and nothing is written."""

    def test_as_plain_locks(self):
        for lock, again in ((copies.Lock("alone.l"), False), (copies.RLock("alone.r"), True)):
            with lock:
                self.assertTrue(lock.locked())
                self.assertEqual(lock.acquire(False), again)
                if again:
                    lock.release()
                got = []
                t = threading.Thread(target=lambda: got.append(lock.acquire(timeout=0.05)))
                t.start(), t.join()
                self.assertEqual(got, [False])
            self.assertFalse(lock.locked())
            with self.assertRaises(RuntimeError):
                lock.release()
            self.assertFalse(lock.locked())
        self.assertTrue(copies.lead())
        self.assertEqual(copies.health(), {"on": False})

    def test_values_as_text(self):
        for v in (None, 1, 1.5, "x", [1, "a"], (1, ("a", None)), {"a": {"b": (1,)}}, {1, 2}, {("r", "i"): {"~t": 1}}):
            back = copies.loads(copies.dumps(v))
            self.assertEqual((back, type(back)), (v, type(v)))
        with self.assertRaises(TypeError):
            copies.dumps(object())

    def test_every_name_of_the_hub_has_its_own_place(self):
        import dashboard    # noqa: F401 — with it every module that shares something
        slots: dict[int, set] = {}
        for signal in copies._SIGNALS:
            slots.setdefault(signal.slot, set()).add("table:" + signal.name)
        for lock in copies._LOCKS:
            slots.setdefault(lock.slot, set()).add("lock:" + lock.name)
            for t in lock.tables:
                slots.setdefault(t.slot, set()).add("table:" + t.name)
        self.assertGreater(len(slots), 0)
        self.assertEqual([n for n in slots.values() if len(n) > 1], [])


if __name__ == "__main__":
    unittest.main()

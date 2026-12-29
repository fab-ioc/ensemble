"""What held the hub during a slow moment, said in its log (ED-535)."""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import threading
import time
import unittest
from unittest import mock

import hub_metrics
import slow_watch


class SlowWatch(unittest.TestCase):
    def setUp(self):
        self.open = {}
        for target, name, val in ((hub_metrics, "_OPEN", self.open), (slow_watch, "_HERE", os.path.dirname(__file__)),
                                  (slow_watch, "LOOK_S", 0.4)):
            p = mock.patch.object(target, name, val)
            p.start()
            self.addCleanup(p.stop)

    def busy(self, name):
        stop = threading.Event()

        def spins_here():
            while not stop.is_set():
                sum(range(2000))
        t = threading.Thread(target=spins_here, name=name, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(stop.set)
        return t

    def test_nothing_slow_says_nothing(self):
        self.open[1] = (time.monotonic() - 1, "GET /api/room")
        self.open[2] = (time.monotonic() - 900, "GET /api/pty/stream")
        self.assertIsNone(slow_watch.once(("/api/pty/stream",)))

    def test_the_busy_thread_and_its_function_come_first(self):
        t = self.busy("Thread-7 room-1a2b /home/someone")
        self.open[t.ident] = (time.monotonic() - 3, "GET /api/inbox")
        began = time.monotonic()
        line = slow_watch.once()
        self.assertLess(time.monotonic() - began, slow_watch.OVER_S, "LOOK_S is read when it looks")
        self.assertTrue(line.startswith("[held] 1 open for 2 s or more, the longest GET /api/inbox 3."), line)
        if os.path.isdir(slow_watch._TASKS):
            first = line.split(" s: ", 1)[1]
            self.assertRegex(first, r"^GET /api/inbox 0\.[1-9]\d s in \d+ turns \(test_slow_watch\.spins_here")

    def waiting(self, name, on):
        def waits_here():
            on.wait(20)
        t = threading.Thread(target=waits_here, name=name, daemon=True)
        t.start()
        self.addCleanup(t.join, 5)
        self.addCleanup(on.set)
        return t

    def test_a_request_that_waits_is_said_beside_the_one_that_holds_it(self):
        """More threads than a line holds, idle and busy ones, and a request
        that uses no processor: it waits for a lock."""
        on = threading.Event()
        idle = [self.waiting(f"idle-{'abcdefgh'[n]}", on) for n in range(slow_watch.THREADS_MAX + 2)]
        now = time.monotonic()
        # A stream is open for long by nature: no slow request.
        for t in idle[:slow_watch.THREADS_MAX]:
            self.open[t.ident] = (now - 900, "GET /api/pty/stream")
        for n, ago in enumerate((3, 5)):
            self.open[self.waiting(f"asked-{n}", on).ident] = (now - ago, f"GET /api/room{n}")

        def said():
            line = slow_watch.once(("/api/pty/stream",))
            rows = line.split(" s: ", 1)[1].split("; ")
            self.assertLessEqual(len(rows), slow_watch.THREADS_MAX)
            return [" ".join(r.split(" ")[:2]) for r in rows]
        with mock.patch.object(slow_watch, "_TASKS", "/nowhere"):       # macOS, Windows
            self.assertEqual(said()[:2], ["GET /api/room1", "GET /api/room0"])
        if os.path.isdir(slow_watch._TASKS):
            for n in range(2):
                self.busy(f"busy-{'ab'[n]}")
            rows = said()
            self.assertRegex(rows[0], "^busy-[ab]")
            self.assertEqual(rows[1:3], ["GET /api/room1", "GET /api/room0"])
            self.assertRegex(rows[3], "^busy-[ab]")

    def test_a_thread_that_ends_during_the_look_is_still_counted(self):
        """Even when a new thread gets its Python id at once."""
        def works_first():
            end = time.monotonic() + 0.5
            while time.monotonic() < end:
                sum(range(2000))
        with mock.patch.object(slow_watch, "USED_S", 0.1):
            t = threading.Thread(target=works_first, name="works-first", daemon=True)
            t.start()
            self.addCleanup(threading.Thread.join, t)
            starts = threading.Timer(0.6, self.busy, ("comes-later",))
            starts.start()
            self.addCleanup(starts.join)
            line = slow_watch.look(1.0)
        self.assertFalse(t.is_alive())
        self.assertRegex(line, r"works-first \d.*works_first")
        self.assertRegex(line, r"comes-later \d.*spins_here")
        if os.path.isdir(slow_watch._TASKS):
            self.assertRegex(line, r"works-first 0\.[1-9]")

    def test_no_ids_or_paths_of_a_thread_name(self):
        self.busy("reader room-1a2b3c /home/someone 77")
        words = slow_watch.look(0.3)
        self.assertNotIn("/", words)
        self.assertNotRegex(words, r"1a2b3c|77|someone")
        for name, said in (("cards-room-afa81b2c", "cards"), ("po-digest", "po-digest"), ("Thread-12 (run)", "thread"),
                           ("room-1a2b3c4d", "thread"), ("warm-rooms", "warm-rooms"),
                           ("service-check-acme-web", "service-check")):
            self.assertEqual(slow_watch.kind(name), said)

    def test_a_system_that_does_not_tell_the_processor_time(self):
        self.busy("spinner")
        with mock.patch.object(slow_watch, "_TASKS", "/nowhere"):
            self.assertEqual(slow_watch.used(), {})
            self.assertIn("spins_here", slow_watch.look(0.2))

    def test_it_rests_after_a_line_and_outlives_a_failure(self):
        slept, said = [], []

        def sleep(s):
            slept.append(s)
            if len(slept) == 5:
                raise SystemExit
        lines = iter([None, "[held] x", RuntimeError("room-1 secret")])

        def once(skip):
            v = next(lines)
            if isinstance(v, Exception):
                raise v
            return v
        with mock.patch.object(slow_watch.time, "sleep", sleep), mock.patch.object(slow_watch, "once", once), \
                mock.patch("builtins.print", lambda s, **k: said.append(s)), self.assertRaises(SystemExit):
            slow_watch.run()
        self.assertEqual(slept, [.5, .5, 60.0, .5, 60.0])
        self.assertEqual(said, ["[held] x", "[held] not recorded: RuntimeError"])

    def test_a_print_that_fails_does_not_end_it(self):
        """A log that cannot be written (a full disk) for one line."""
        slept = []

        def sleep(s):
            slept.append(s)
            if len(slept) == 4:
                raise SystemExit
        with mock.patch.object(slow_watch.time, "sleep", sleep), \
                mock.patch.object(slow_watch, "once", lambda skip: "[held] x"), \
                mock.patch("builtins.print", side_effect=OSError("no space")), self.assertRaises(SystemExit):
            slow_watch.run()
        self.assertEqual(slept, [.5, 60.0, .5, 60.0])


if __name__ == "__main__":
    unittest.main()

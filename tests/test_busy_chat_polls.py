"""A big PO chat open while its PO works (#484): the hub's polls stay quick.

* after a build of S seconds the chat's next build waits S more (at most
  REBUILD_GAP_MAX_S); meanwhile a poll is served the last index; a small
  chat's builds (under REBUILD_GAP_FROM_S) are not held back;
* a session with no transcript is looked for again only after MISSING_S, and
  at once when its transcript turns up;
* a room the hub writes or deletes is right in the room-file table at once,
  so _task_index may take a look a second old;
* the per-message regex helpers are memoised and hand out fresh lists.
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import changes  # noqa: E402
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import filetable  # noqa: E402
import points  # noqa: E402
import threads  # noqa: E402
from tests import test_points as tp  # noqa: E402


class RebuildGap(unittest.TestCase):
    def test_the_gap_follows_the_build(self):
        self.assertEqual(threads._rebuild_gap(0.1), 0.0)
        self.assertEqual(threads._rebuild_gap(2.0), 2.0 * threads.REBUILD_GAP)
        self.assertEqual(threads._rebuild_gap(1000.0), threads.REBUILD_GAP_MAX_S)


class _Busy(tp._World):
    def setUp(self):
        super().setUp()
        threads.forget()
        self.addCleanup(threads.forget)
        self.rid = self.solo_room()
        p = mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid == self.rid)
        p.start()
        self.addCleanup(p.stop)
        self.add("sid-1", tp.turn("user", "Make the chart wider", self.t0 + 1),
                 tp.turn("assistant", "Done, it is wider.", self.t0 + 2))
        points.sync(self.rid, force=True)
        threads.build(self.rid)

    def settle(self):
        for _ in range(500):
            with threads._LOCK:
                if self.rid not in threads._BUILDING:
                    return
            time.sleep(0.01)
        self.fail("the build did not end")


class BusyChat(_Busy):
    def test_a_slow_chat_is_built_again_only_after_its_gap(self):
        room = chatroom.get_room(self.rid)
        first = threads.ready(self.rid, room)
        self.assertIsNotNone(first)
        # It took 2 s a moment ago: the next change waits.
        threads._BUILT[self.rid] = (time.time(), 2.0)
        self.add("sid-1", tp.turn("assistant", "One more thing.", time.time()))
        held = threads.ready(self.rid, room)
        self.assertIs(held, first, "within the gap the last index is served")
        with threads._LOCK:
            self.assertNotIn(self.rid, threads._BUILDING, "and no build is started")
        # The gap is over: the next poll builds.
        threads._BUILT[self.rid] = (time.time() - 3.0, 2.0)
        threads.ready(self.rid, room)
        self.settle()
        fresh = threads.ready(self.rid, room)
        self.assertIsNot(fresh, first)
        self.assertIn("sid-1:2", fresh["by_mid"])

    def told(self, since, secs=5.0):
        """The times ``said`` was counted for the room, once there is one."""
        end = time.monotonic() + secs
        while time.monotonic() < end:
            got = [c for c in changes.since(since)["changes"] if (c["kind"], c["id"]) == ("said", self.rid)]
            if got:
                return len(got)
            time.sleep(0.01)
        return 0

    def test_a_page_that_listens_hears_when_the_build_is_done(self):
        # #490: the read that starts the build is served the index before it.
        room = chatroom.get_room(self.rid)
        first = threads.ready(self.rid, room)
        self.add("sid-1", tp.turn("assistant", "One more thing.", time.time()))
        n = changes.revision()
        threads.ready(self.rid, room)
        self.assertEqual(self.told(n), 1)
        n = changes.revision()
        fresh = threads.ready(self.rid, room)
        self.assertIsNot(fresh, first, "what it reads then is the new index")
        self.assertIn("sid-1:2", fresh["by_mid"])
        self.assertEqual(self.told(n, 0.5), 0, "and an index that is current says nothing")

    def test_a_page_that_listens_hears_when_the_gap_is_over(self):
        room = chatroom.get_room(self.rid)
        threads.ready(self.rid, room)
        threads._BUILT[self.rid] = (time.time(), 0.6)
        self.add("sid-1", tp.turn("assistant", "One more thing.", time.time()))
        n, at = changes.revision(), time.monotonic()
        threads.ready(self.rid, room)
        threads.ready(self.rid, room)
        self.assertEqual(self.told(n), 1, "once, however many reads were held")
        self.assertGreaterEqual(time.monotonic() - at, 0.5)
        n = changes.revision()
        threads.ready(self.rid, room)       # the page reads: the build starts now
        self.assertEqual(self.told(n), 1)
        self.assertIn("sid-1:2", threads.ready(self.rid, room)["by_mid"])

    def test_a_quick_chat_is_built_again_at_once(self):
        room = chatroom.get_room(self.rid)
        first = threads.ready(self.rid, room)
        threads._BUILT[self.rid] = (time.time(), 0.05)
        self.add("sid-1", tp.turn("assistant", "One more thing.", time.time()))
        threads.ready(self.rid, room)
        self.settle()
        fresh = threads.ready(self.rid, room)
        self.assertIsNot(fresh, first)
        self.assertIn("sid-1:2", fresh["by_mid"])
        took = threads._BUILT[self.rid]
        self.assertLess(abs(took[0] - time.time()), 5)

    def test_a_tool_is_not_held_by_the_gap_and_a_send_is(self):
        room = chatroom.get_room(self.rid)
        first = threads.ready(self.rid, room)
        threads._BUILT[self.rid] = (time.time(), 10.0)
        self.add("sid-1", tp.turn("assistant", "One more thing.", time.time()))
        self.assertIs(threads.wake_index(self.rid), first, "a send's or a wake's look keeps the gap")
        with threads._LOCK:
            self.assertNotIn(self.rid, threads._BUILDING)
        threads.wake_index(self.rid, hold=False)
        self.settle()
        fresh = threads.ready(self.rid, room)
        self.assertIsNot(fresh, first, "the wake started a build within the gap")
        self.assertIn("sid-1:2", fresh["by_mid"])

    def test_last_is_never_an_older_message(self):
        # review 1: within a gap the index served is from before the PO's
        # latest message; "last" waits for a read begun after the ask.
        room = chatroom.get_room(self.rid)
        threads.ready(self.rid, room)
        threads._BUILT[self.rid] = (time.time(), 10.0)
        asked = time.time()
        self.add("sid-1", tp.turn("assistant", "Move this one.", asked),
                 tp.turn("user", "ok", asked + 1))
        held = threads.ready(self.rid, room)
        self.assertNotIn("sid-1:2", held["by_mid"], "the served index is the older one")
        idx = threads.index_after(self.rid, asked)
        self.assertIsNotNone(idx)
        self.assertEqual(threads.po_messages(self.rid, idx, n=1)[0]["messageRef"], "sid-1:2")

    def test_last_gives_up_rather_than_act_on_an_old_index(self):
        room = chatroom.get_room(self.rid)
        threads.ready(self.rid, room)
        asked = time.time()
        self.add("sid-1", tp.turn("assistant", "Move this one.", asked))
        with mock.patch.object(threads, "ready", return_value=None):
            self.assertIsNone(threads.index_after(self.rid, asked, wait_s=0.3))


class SavedByAnEarlierHub(_Busy):
    """ED-523: just after a start a chat is shown by the threads the last hub
    saved, seconds to a minute before they are read again. What was said since
    is shown at once at the end, as with no saved threads at all."""

    def restart(self):
        """The index as dashboard._load_restart_caches restores one of earlier code."""
        with threads._LOCK:
            sig, idx = threads._INDEX[self.rid]
            sig = ("earlier code", sig)
            threads.forget()
            threads._INDEX[self.rid] = (sig, {**idx, "sig": sig})
            getattr(threads, "_SAVED", {})[self.rid] = True     # absent: the code before it

    def view(self, **kw):
        return threads.channel_view(self.rid, dashboard.chatroom.get_room(self.rid), 40, **kw)

    def no_build(self):
        """The builds do not come to their end till the test lets them."""
        go, real = threading.Event(), threads._build
        self.addCleanup(self.settle)
        self.addCleanup(go.set)
        p = mock.patch.object(threads, "_build", lambda *a: go.wait(20) and real(*a))
        p.start()
        self.addCleanup(p.stop)
        return go

    def texts(self, view):
        return [t["text"] for t in view["items"]]

    def shown_twice_never(self, view):
        mids = [t["mid"] for t in view["items"]]
        steps = [s["mid"] for t in view["items"] for s in t.get("steps") or []]
        self.assertEqual(len(mids + steps), len(set(mids + steps)))
        self.assertEqual((view["n"], view["latestMid"]), (len(mids), mids[-1]))

    def test_new_messages_show_at_once_and_once_and_stay_where_they_are(self):
        before = self.view()
        self.restart()
        go = self.no_build()
        self.assertEqual(self.view()["items"], before["items"], "nothing new: the saved view as it is")
        self.add("sid-1", tp.turn("user", "And the legend?", self.t0 + 5),
                 tp.turn("assistant", "The legend is below now.", self.t0 + 6))
        now = self.view()
        self.assertEqual(self.texts(now), self.texts(before) + ["And the legend?", "The legend is below now."])
        self.shown_twice_never(now)
        self.assertEqual(now["latestAnyMid"], now["latestMid"])
        self.assertEqual(now["threads"], before["threads"], "the thread lines stay")
        self.assertEqual(self.view(frm=before["items"][0]["mid"])["items"], now["items"], "a page's poll")
        self.assertEqual(self.view(upto=now["latestMid"])["uptoAt"], "balloon")
        self.assertNotIn("The legend is below now.", self.texts(self.view(before=before["items"][-1]["mid"])))
        self.assertNotIn("The legend is below now.",
                         self.texts(self.view(frm=before["items"][0]["mid"], to=before["items"][-1]["mid"])))
        go.set()
        self.settle()
        built = self.view()
        self.assertEqual([t["mid"] for t in built["items"]], [t["mid"] for t in now["items"]])
        self.shown_twice_never(built)
        self.settle()
        self.view()
        self.assertNotIn(self.rid, threads._SAVED, "current again: nothing is added any more")

    def test_said_while_the_first_build_reads_it_does_not_go_away_again(self):
        self.restart()
        go, real = threading.Event(), threads.assign
        self.addCleanup(go.set)
        read = threading.Event()

        def assign(*a, **kw):
            read.set()
            go.wait(20)
            return real(*a, **kw)
        with mock.patch.object(threads, "assign", assign), \
                mock.patch.object(threads, "_rebuild_gap", lambda took: 60.0):
            self.view()
            self.assertTrue(read.wait(20))
            self.add("sid-1", tp.turn("assistant", "Said meanwhile.", self.t0 + 7))
            self.assertEqual(self.texts(self.view())[-1], "Said meanwhile.")
            go.set()
            self.settle()
            after = self.view()     # built without it, and the next build held back
        self.assertEqual(self.texts(after)[-1], "Said meanwhile.")
        self.shown_twice_never(after)

    def test_a_mid_turn_line_held_is_a_step_of_the_new_reply_only(self):
        line = {**tp.turn("assistant", "Checking the hub log", self.t0 + 4), "interim": True}
        self.add("sid-1", tp.turn("user", "And the legend?", self.t0 + 3), line)
        threads.build(self.rid)
        self.assertEqual(self.texts(self.view())[-1], "Checking the hub log")
        self.restart()
        go = self.no_build()
        self.add("sid-1", tp.turn("assistant", "The legend is below now.", self.t0 + 6))
        now = self.view()
        self.assertEqual(self.texts(now)[-2:], ["And the legend?", "The legend is below now."])
        self.assertEqual([s["text"] for s in now["items"][-1]["steps"]], ["Checking the hub log"])
        self.shown_twice_never(now)
        go.set()
        self.settle()
        self.assertEqual([t["mid"] for t in self.view()["items"]], [t["mid"] for t in now["items"]])

    def test_the_transcript_is_read_once_for_all_polls(self):
        self.restart()
        self.no_build()
        self.add("sid-1", tp.turn("assistant", "One more.", self.t0 + 6))
        with mock.patch.object(threads, "_quick_read", side_effect=threads._quick_read) as read:
            for _ in range(5):
                view = self.view()
                view["items"][-1]["text"] = "written into by the caller"
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.texts(self.view())[-1], "One more.")

    def test_its_first_build_takes_no_turn(self):
        threads._INDEX[self.rid][1]["took"] = 99.0      # a long one last time
        self.restart()
        threads._GOING[:] = [1, time.monotonic()]       # another chat's has the turn
        self.addCleanup(threads._GOING.__setitem__, slice(None), [0, 0.0])
        me = threading.current_thread()
        with mock.patch.object(dashboard, "answering", lambda: threading.current_thread() is me):
            t = time.monotonic()
            self.view()
            self.settle()
        self.assertLess(time.monotonic() - t, threads.GATE_WAIT_S / 2)
        self.assertIsNot(threads._SAVED.get(self.rid), True)

    def test_a_chat_always_busy_adds_nothing_after_its_second_build(self):
        # Review 6: written to during every build, its index was never current.
        self.restart()
        real, n = threads.assign, [0]

        def assign(*a, **kw):
            n[0] += 1
            self.add("sid-1", tp.turn("assistant", f"Line {n[0]} during a build.", time.time()))
            return real(*a, **kw)
        with mock.patch.object(threads, "assign", assign), \
                mock.patch.object(threads, "_rebuild_gap", lambda took: 60.0):
            threads._BUILT[self.rid] = (time.time(), 1.0)       # the polls start no build of their own
            threads.build(self.rid)
            self.assertIsInstance(threads._SAVED[self.rid], float)
            self.assertEqual(self.texts(self.view())[-1], "Line 1 during a build.", "said while it was read")
            self.add("sid-1", tp.turn("assistant", "Said after it.", time.time() + 2))
            self.assertEqual(self.texts(self.view())[-1], "Line 1 during a build.", "the next build places it")
            time.sleep(0.02)
            threads.build(self.rid)
            self.assertNotIn(self.rid, threads._SAVED)
            view = self.view()
            self.assertEqual(self.texts(view)[-2:], ["Line 1 during a build.", "Said after it."])
            self.shown_twice_never(view)
            self.add("sid-1", tp.turn("assistant", "Later still.", time.time() + 4))
            self.assertEqual(self.view()["items"], view["items"])
        self.assertEqual(n, [2])


class OneBuildAtATime(tp._World):
    """ED-522: whoever asks for a chat's threads while they are built waits and
    shares the result, or its failure; nobody builds the same thing beside it."""

    def setUp(self):
        super().setUp()
        threads.forget()
        self.addCleanup(threads.forget)
        self.rid = self.solo_room()
        p = mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid == self.rid)
        p.start()
        self.addCleanup(p.stop)
        self.add("sid-1", tp.turn("user", "Make the chart wider", self.t0 + 1),
                 tp.turn("assistant", "Done, it is wider.", self.t0 + 2))
        points.sync(self.rid, force=True)
        threads._ensure_since(self.rid)
        self.real, self.keeps, self.together, self.most = threads._build, [], 0, 0
        self.go, self.began = threading.Event(), threading.Event()
        self.addCleanup(self.go.set)
        p = mock.patch.object(threads, "_build", self.held_build)
        p.start()
        self.addCleanup(p.stop)
        self.fail_first = False
        self.lock = threading.Lock()

    def held_build(self, room_id, room, sig, keep, run):
        with self.lock:
            self.keeps.append(keep)
            first = len(self.keeps) == 1
            self.together += 1
            self.most = max(self.most, self.together)
        try:
            self.began.set()
            self.assertTrue(self.go.wait(20))
            if first and self.fail_first:
                raise OSError("disk gone")
            return self.real(room_id, room, sig, keep, run)
        finally:
            with self.lock:
                self.together -= 1

    def ask(self, n=1, **kw):
        """``n`` threads asking; their answers (or errors) in the list given back."""
        out = []

        def one():
            try:
                out.append(threads.build(self.rid, **kw))
            except Exception as e:      # noqa: BLE001 — what the test looks at
                out.append(e)
        ts = [threading.Thread(target=one, daemon=True) for _ in range(n)]
        for t in ts:
            t.start()
        return ts, out

    def waiting(self, ts):
        """Give the askers time to come to their wait; none of them is done."""
        time.sleep(0.3)
        self.assertTrue(all(t.is_alive() for t in ts))

    def end(self, *groups):
        self.go.set()
        for ts in groups:
            for t in ts:
                t.join(20)
                self.assertFalse(t.is_alive(), "nobody hangs")
        self.assertEqual(threads._RUNS, {})
        self.assertEqual(self.most, 1, "never two builds of one chat side by side")

    def test_all_who_ask_during_a_build_share_it(self):
        ts, out = self.ask()
        self.assertTrue(self.began.wait(20))
        more, got = self.ask(6)
        looks, seen = self.ask(2, keep=False)
        self.waiting(more + looks)
        self.end(ts, more, looks)
        self.assertEqual(self.keeps, [True])
        self.assertEqual({id(x) for x in got + seen}, {id(out[0])})

    def another_is_going_on(self):
        """Another chat's long build has the turn until the test ends."""
        threads._GOING[:] = [1, time.monotonic()]
        self.addCleanup(threads._GOING.__setitem__, slice(None), [0, 0.0])

    def test_long_builds_behind_the_pages_take_turns_and_a_page_takes_none(self):
        # ED-523: some ten side by side after a start, each request queueing behind all.
        self.another_is_going_on()
        self.go.set()
        ts, out = self.ask()
        self.waiting(ts)
        self.assertFalse(self.began.is_set())
        with mock.patch.object(dashboard, "answering", lambda: True):
            more, got = self.ask()              # a page asks for this chat: it goes at once
            for t in ts + more:
                t.join(5)
        self.assertIs(got[0], out[0])
        with mock.patch.object(threads, "_signature", lambda *a: ("gone on",)):
            more, got = self.ask()              # it took no time last: it takes no turn
            more[0].join(5)
        self.assertEqual(len(got), 1)

    def test_builds_longer_than_the_wait_never_all_go_together(self):
        going, most, lock, done = [0], [0], threading.Lock(), []

        def one():
            run = threads._Run((), True, False, 0)
            with threads._turn_to_build(None, run):
                with lock:
                    going[0] += 1
                    most[0] = max(most[0], going[0])
                time.sleep(0.3)
                with lock:
                    going[0] -= 1
            done.append(1)
        with mock.patch.object(threads, "GATE_WAIT_S", 0.2):
            ts = [threading.Thread(target=one, daemon=True) for _ in range(10)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        self.assertEqual(len(done), 10, "each has its turn")
        self.assertLessEqual(most[0], 3)
        self.assertEqual((threads._QUEUE, threads._GOING[0]), ([], 0))

    def test_a_build_that_waited_is_made_of_the_chat_as_it_is_then(self):
        self.another_is_going_on()
        self.go.set()
        ts, out = self.ask()
        self.waiting(ts)
        self.add("sid-1", tp.turn("user", "And the legend?", self.t0 + 5))
        with threads._TURNS:
            threads._GOING[0] = 0
        ts[0].join(10)
        self.assertTrue(any("legend" in r["turn"].get("text", "") for r in out[0]["recs"]))
        self.assertIs(threads.build(self.rid), out[0], "and kept as what it is made of")

    def test_a_chat_a_page_shows_goes_before_the_others_and_within_the_wait(self):
        # Review 2: with the turns in order alone, the eighth of eight long builds began after seven waits.
        starts, lock, runs = {}, threading.Lock(), [threads._Run((), True, False, 0) for _ in range(8)]
        def one(i):
            with threads._turn_to_build(None, runs[i]):
                with lock:
                    starts[i] = time.monotonic()
                time.sleep(1.2)
        with mock.patch.object(threads, "GATE_WAIT_S", 0.6):
            ts = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(8)]
            for t in ts:
                t.start()
                time.sleep(0.02)
            t0 = runs[7].asked = time.monotonic()
            runs[6].asked = t0 + 0.001
            for t in ts:
                t.join(20)
        self.assertEqual(len(starts), 8)
        self.assertLess(starts[7] - t0, 0.6 + 0.3)
        self.assertLess(starts[6] - t0, 0.6 + 0.3, "each chat shown, not one more a wait")
        self.assertGreater(starts[1], starts[7], "the others keep their order behind it")
        self.assertEqual((threads._QUEUE, threads._GOING[0]), ([], 0))

    def test_chats_shown_all_the_time_never_keep_the_others_waiting_for_good(self):
        # Review 3: with three that kept coming back, another went only when they stopped.
        stop, starts, lock = threading.Event(), {}, threading.Lock()
        def shown():
            while not stop.is_set():
                run = threads._Run((), True, False, 0)
                run.asked = time.monotonic()
                with threads._turn_to_build(None, run):
                    time.sleep(0.1)
                time.sleep(0.1)
        def other(i):
            with threads._turn_to_build(None, threads._Run((), True, False, 0)):
                with lock:
                    starts[i] = time.monotonic()
                time.sleep(0.1)
        with mock.patch.object(threads, "GATE_WAIT_S", 0.5), mock.patch.object(threads, "GATE_MOST_S", 1.5):
            busy = [threading.Thread(target=shown, daemon=True) for _ in range(4)]
            for t in busy:
                t.start()
            time.sleep(0.3)
            t0 = time.monotonic()
            others = [threading.Thread(target=other, args=(i,), daemon=True) for i in range(3)]
            for t in others:
                t.start()
                time.sleep(0.02)
            for t in others:
                t.join(6)
            stop.set()
            for t in busy:
                t.join(5)
        self.assertEqual(sorted(starts, key=starts.get), [0, 1, 2], "all of them, in their order")
        self.assertLess(starts[0] - t0, 1.5 + 0.5)
        self.assertLess(starts[2] - t0, 1.5 + 2 * 0.5 + 0.8)
        self.assertGreater(starts[2] - starts[1], 0.45, "never all together")
        self.assertEqual((threads._QUEUE, threads._GOING[0]), ([], 0))

    def test_a_pages_read_while_a_look_goes_on_counts_for_the_chats_own_build(self):
        # Review 3: it was noted on the look alone, and the build behind it queued as one no page shows.
        self.go.set()
        threads.build(self.rid)["took"] = 99.0
        self.add("sid-1", tp.turn("user", "And the legend?", self.t0 + 5))
        look = threads._RUNS[self.rid] = threads._Run((), False, False, 0)
        room = lambda: dashboard.chatroom.get_room(self.rid)
        threads.ready(self.rid, room())         # started by no page; it waits for the look
        t = time.monotonic()
        with mock.patch.object(dashboard, "answering", lambda: threading.current_thread() is threading.main_thread()):
            threads.ready(self.rid, room(), shown=True)
        self.assertGreaterEqual(look.asked, t)
        self.another_is_going_on()
        with threads._LOCK:
            threads._RUNS.pop(self.rid)
        look.error = OSError("gone")
        look.done.set()
        while not threads._QUEUE and time.monotonic() < t + 5:
            time.sleep(0.01)
        self.assertEqual([r.asked for r in threads._QUEUE], [look.asked])
        with threads._TURNS:
            threads._GOING[0] = 0
        while self.rid in threads._BUILDING and time.monotonic() < t + 10:
            time.sleep(0.01)
        self.assertEqual(threads._ASKED, {}, "gone with the build")

    def test_a_new_message_in_a_chat_shown_by_an_older_index_does_not_queue_behind_the_others(self):
        self.go.set()
        first = threads.build(self.rid)
        first["took"] = 99.0                    # a long one last time: it takes a turn
        self.add("sid-1", tp.turn("user", "And the legend?", self.t0 + 5))
        self.another_is_going_on()
        others = [threads._Run((), True, False, 0) for _ in range(5)]
        threads._QUEUE.extend(others)           # queued before it, and going nowhere
        self.addCleanup(threads._QUEUE.clear)
        room = lambda: dashboard.chatroom.get_room(self.rid)
        with mock.patch.object(threads, "GATE_WAIT_S", 1.0):
            t, shown = time.monotonic(), False
            threads.ready(self.rid, room())     # started by no page
            while not shown and time.monotonic() < t + 10:
                with mock.patch.object(dashboard, "answering", lambda: threading.current_thread() is threading.main_thread()):
                    idx = threads.ready(self.rid, room(), shown=True)
                shown = any("legend" in r["turn"].get("text", "") for r in idx["recs"])
                time.sleep(0.02)
        self.assertTrue(shown)
        self.assertLess(time.monotonic() - t, 1.0 + 0.7)

    def test_a_build_is_dated_from_the_read_after_its_turn(self):
        self.go.set()
        self.another_is_going_on()
        with mock.patch.object(threads, "GATE_WAIT_S", 0.6):
            t = time.time()
            threads.ready(self.rid, dashboard.chatroom.get_room(self.rid))
            while self.rid in threads._BUILDING and time.time() < t + 10:
                time.sleep(0.01)
        self.assertGreater(threads._KEPT_FROM[self.rid] - t, 0.4)

    def test_one_that_holds_a_lock_hurries_the_build_it_waits_for(self):
        self.go.set()
        self.another_is_going_on()
        ts, out = self.ask()
        self.waiting(ts)
        t = time.monotonic()
        with mock.patch.object(dashboard, "holds_a_lock", lambda: threading.current_thread() is threading.main_thread()):
            threads.build(self.rid)
        self.assertLess(time.monotonic() - t, 2.0)
        ts[0].join(5)

    def test_a_chat_opened_with_nothing_to_show_takes_no_turn(self):
        self.another_is_going_on()
        self.go.set()
        with mock.patch.object(dashboard, "answering", lambda: threading.current_thread() is me):
            me = threading.current_thread()
            self.assertIsNone(threads.ready(self.rid, dashboard.chatroom.get_room(self.rid)))
            self.assertTrue(self.began.wait(5))

    def opened_by_a_page(self):
        me = threading.current_thread()
        with mock.patch.object(dashboard, "answering", lambda: threading.current_thread() is me):
            self.assertIsNone(threads.ready(self.rid, dashboard.chatroom.get_room(self.rid)))

    def test_a_page_that_opens_a_chat_queued_already_ends_its_wait(self):
        # Review 5: the build queued behind the pages, by ready() or by build() alone.
        for by in ("ready", "build"):
            with self.subTest(queued_by=by):
                threads.forget(self.rid)
                self.began.clear()
                self.go.set()
                self.another_is_going_on()
                if by == "ready":
                    self.assertIsNone(threads.ready(self.rid, dashboard.chatroom.get_room(self.rid)))
                else:
                    self.ask()
                self.assertFalse(self.began.wait(0.5), "it waits for its turn")
                self.opened_by_a_page()
                self.assertTrue(self.began.wait(5), "well before GATE_WAIT_S")
                end = time.monotonic() + 5
                while (self.rid in threads._BUILDING or self.rid in threads._RUNS) and time.monotonic() < end:
                    time.sleep(0.01)

    def slow_balloons(self, work=0.004, steps=100):
        real = threads.balloons

        def slow(room, led, on_session=None, on_turn=None):
            for i in range(steps):
                end = time.monotonic() + work
                while time.monotonic() < end:
                    pass
                on_session(i + 1, steps)
            return real(room, led)
        return mock.patch.object(threads, "balloons", slow)

    def test_a_build_does_not_stand_aside_for_the_request_that_waits_for_it(self):
        # Review 1: 2 s of work took a real waiting request 4.9 s.
        self.go.set()
        took = []

        def request():
            dashboard._ANSWERING[threading.get_ident()] = time.monotonic()
            try:
                t = time.monotonic()
                threads.build(self.rid)
                took.append(time.monotonic() - t)
            finally:
                dashboard._ANSWERING.pop(threading.get_ident(), None)
        with self.slow_balloons():
            ts, _out = self.ask()               # built in the background
            self.assertTrue(self.began.wait(5))
            r = threading.Thread(target=request, daemon=True)
            r.start()
            r.join(20)
            ts[0].join(20)
        self.assertLess(took[0], 0.4 + 0.3, "its work, nothing on top")

    def test_a_chat_opened_with_nothing_to_show_stands_aside_for_its_budget_alone(self):
        # The whole suite's find: with no standing aside a task chat opened
        # beside it, the moment the hub listens, took 0.9 s, not 0.3 s.
        self.go.set()
        dashboard._ANSWERING[-523] = time.monotonic() + 3600      # always one being answered
        self.addCleanup(dashboard._ANSWERING.pop, -523, None)
        real, aside = dashboard.yield_to_pages, [0.0]

        def timed(**kw):
            t = time.monotonic()
            real(**kw)
            aside[0] += time.monotonic() - t
        me = threading.current_thread()
        with self.slow_balloons(), mock.patch.object(threads, "YIELD_BUDGET_S", 0.2), \
                mock.patch.object(dashboard, "yield_to_pages", timed), \
                mock.patch.object(dashboard, "answering", lambda: threading.current_thread() is me):
            self.assertIsNone(threads.ready(self.rid, dashboard.chatroom.get_room(self.rid)))
            end = time.monotonic() + 20
            while self.rid in threads._BUILDING and time.monotonic() < end:
                time.sleep(0.01)
        self.assertGreater(aside[0], 0.15, "it stands aside")
        self.assertLess(aside[0], 0.4, "for its budget, not for as long as it works too")

    def test_a_build_ends_under_a_steady_stream_of_requests(self):
        # #266: one that always stood aside left the chat minutes old.
        self.go.set()
        dashboard._ANSWERING[-523] = time.monotonic() + 3600      # always one being answered
        self.addCleanup(dashboard._ANSWERING.pop, -523, None)
        work, steps = 0.004, 100
        slow = self.slow_balloons
        with slow(), mock.patch.object(threads, "YIELD_BUDGET_S", 0.1):
            t = time.monotonic()
            ts, out = self.ask()
            ts[0].join(20)
            took = time.monotonic() - t
        self.assertEqual(len(out), 1)
        self.assertGreater(took, 1.5 * work * steps, "it does stand aside")
        self.assertLess(took, 4 * work * steps + 0.5, "about twice its work, no more")
        with slow(), mock.patch.object(threads, "YIELD_MAX_S", 0.05):
            threads.forget(self.rid)
            t = time.monotonic()
            ts, out = self.ask()
            ts[0].join(20)
        self.assertLess(time.monotonic() - t, 1.5 * work * steps + 0.4, "never more than YIELD_MAX_S in all")

    def test_waiting_and_standing_aside_do_not_put_off_the_next_build(self):
        # The gap before the next build grows with the last one's work (#484), not with its waits.
        self.go.set()
        dashboard._ANSWERING[-523] = time.monotonic() + 3600
        self.addCleanup(dashboard._ANSWERING.pop, -523, None)
        self.another_is_going_on()
        with mock.patch.object(threads, "GATE_WAIT_S", 1.0), mock.patch.object(threads, "YIELD_BUDGET_S", 0.5):
            t = time.monotonic()
            threads.ready(self.rid, dashboard.chatroom.get_room(self.rid))
            while self.rid in threads._BUILDING and time.monotonic() < t + 20:
                time.sleep(0.01)
        self.assertGreater(time.monotonic() - t, 1.4)
        self.assertLess(threads._BUILT[self.rid][1], 0.5)

    def test_a_build_a_page_may_be_locked_out_by_takes_no_turn(self):
        self.go.set()
        self.another_is_going_on()
        with mock.patch.object(dashboard, "holds_a_lock", lambda: True):
            ts, out = self.ask()
            ts[0].join(5)
        self.assertEqual(len(out), 1)

    def test_a_new_message_shows_while_requests_keep_coming(self):
        self.go.set()
        dashboard._ANSWERING[-523] = time.monotonic() + 3600
        self.addCleanup(dashboard._ANSWERING.pop, -523, None)
        threads.build(self.rid)
        self.add("sid-1", tp.turn("user", "And the legend?", self.t0 + 5))
        end, shown = time.monotonic() + 10, False
        while not shown and time.monotonic() < end:
            idx = threads.ready(self.rid, dashboard.chatroom.get_room(self.rid))
            shown = any("legend" in r["turn"].get("text", "") for r in idx["recs"])
            time.sleep(0.02)
        self.assertTrue(shown)

    def test_a_look_only_is_not_taken_for_a_build_to_keep(self):
        ts, out = self.ask(keep=False)
        self.assertTrue(self.began.wait(20))
        more, got = self.ask(4)
        self.waiting(more)
        self.end(ts, more)
        self.assertEqual(self.keeps, [False, True], "one more for the four of them")
        self.assertEqual(len({id(x) for x in got}), 1)
        self.assertIs(threads._INDEX[self.rid][1], got[0])

    def test_a_chat_that_went_on_is_built_once_more_for_all(self):
        ts, out = self.ask()
        self.assertTrue(self.began.wait(20))
        with mock.patch.object(threads, "_signature", lambda *a: ("gone on",)):
            more, got = self.ask(5)
            self.waiting(more)
            self.end(ts, more)
        self.assertEqual(self.keeps, [True, True])
        self.assertEqual(len({id(x) for x in got}), 1)
        self.assertIsNot(got[0], out[0])

    def test_a_build_begun_after_the_ask_from_an_older_room_is_not_shared(self):
        # Review 3: the builder read the room, a row came, someone asked with
        # it, and only then the build began.
        room = threads._d.chatroom.get_room(self.rid)
        newer = {**room, "messages": [*(room.get("messages") or []), {"mid": "m-new", "from": "user", "text": "One more"}]}
        real, asked, held = threads._signature, threading.Event(), threading.Event()
        self.addCleanup(held.set)

        def signature(rid, r, led):
            sig = real(rid, r, led)
            if r is newer and not asked.is_set():
                asked.set()
                self.assertTrue(held.wait(20))
            return sig
        with mock.patch.object(threads, "_signature", signature):
            late, got = self.ask(room=newer)
            self.assertTrue(asked.wait(20))
            ts, out = self.ask(room=room)       # begins after the ask, with the older room
            self.assertTrue(self.began.wait(20))
            held.set()
            self.waiting(late)
            with mock.patch.object(threads._d.chatroom, "get_room", lambda *a, **k: newer):
                self.end(ts, late)
        self.assertEqual(self.keeps, [True, True])
        self.assertIsNot(got[0], out[0])

    def test_a_build_that_fails_fails_for_those_who_wait_and_the_next_ask_builds(self):
        self.fail_first = True
        ts, out = self.ask()
        self.assertTrue(self.began.wait(20))
        more, got = self.ask(6)
        self.waiting(more)
        self.end(ts, more)
        self.assertEqual(self.keeps, [True], "they do not all start again")
        self.assertIsInstance(out[0], OSError)
        self.assertEqual({type(x) for x in got}, {threads.BuildFailed})
        self.assertIsInstance(got[0], OSError, "a rename or a delete answers it as its own")
        self.assertIn("disk gone", str(got[0]))
        self.assertIn("threads", threads.build(self.rid))

    def test_after_a_failed_look_one_of_those_waiting_builds_for_all(self):
        self.fail_first = True
        ts, out = self.ask(keep=False)
        self.assertTrue(self.began.wait(20))
        more, got = self.ask(5)
        self.waiting(more)
        self.end(ts, more)
        self.assertEqual(self.keeps, [False, True])
        self.assertEqual(len({id(x) for x in got}), 1)
        self.assertIn("threads", got[0])

    def test_a_wait_has_an_end(self):
        ts, _out = self.ask()
        self.assertTrue(self.began.wait(20))
        with mock.patch.object(threads, "RUN_WAIT_S", 0.05), self.assertRaises(threads.BuildFailed):
            threads.build(self.rid)
        self.end(ts)

    def test_a_build_that_asks_for_its_own_chat_does_not_wait_on_itself(self):
        real, inner = self.real, []

        def asks_itself(room_id, room, sig, keep, run):
            if not inner:
                inner.append(1)
                inner.append(threads.build(self.rid, keep=False))
            return real(room_id, room, sig, keep, run)
        with mock.patch.object(threads, "_build", asks_itself), mock.patch.object(threads, "RUN_WAIT_S", 5):
            self.assertIn("threads", threads.build(self.rid))
        self.assertIn("threads", inner[1])


class MissingSessions(unittest.TestCase):
    def setUp(self):
        threads.forget()
        self.addCleanup(threads.forget)
        self.stat = None
        self.reads = self.globs = 0
        self.asked = []

        def stat(sid, **kw):
            self.asked.append(kw.get("ended", False))
            return self.stat

        def read(sid, immediate=True):
            self.reads += 1
            self.globs += immediate
            return []
        for p in (mock.patch.object(points, "_session_stat", side_effect=stat),
                  mock.patch.object(dashboard, "read_session_turns", side_effect=read)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_session_with_no_transcript_is_looked_for_once_a_minute(self):
        self.assertEqual(threads._session_balloons("sid-gone"), [])
        self.assertEqual(threads._session_balloons("sid-gone"), [])
        self.assertEqual(self.reads, 1)
        with threads._LOCK:
            st, recs, _at = threads._BAL["sid-gone"]
            threads._BAL["sid-gone"] = (st, recs, time.time() - threads.MISSING_S - 1)
        threads._session_balloons("sid-gone")
        self.assertEqual(self.reads, 2)

    def test_a_rotated_out_one_with_no_transcript_is_not_searched_for_at_all(self):
        """ED-522: its stat has just found none; the read searched every
        conversation folder again, for each of hundreds of them a minute."""
        self.assertEqual(threads._session_balloons("sid-gone", ended=True), [])
        self.assertEqual((self.reads, self.asked), (0, [True]), "nor its Codex rollout looked for as new")
        self.stat = [10, 123.0]
        threads._session_balloons("sid-gone", ended=True)
        self.assertEqual((self.reads, self.globs), (1, 0), "its transcript turned up: read where it was found")

    def test_a_transcript_that_turns_up_is_read_at_once(self):
        threads._session_balloons("sid-late")
        self.stat = [10, 123.0]
        threads._session_balloons("sid-late")
        self.assertEqual(self.reads, 2)
        threads._session_balloons("sid-late")
        self.assertEqual(self.reads, 2, "then kept while it does not change")


class QuickChannel(unittest.TestCase):
    """The first page of a chat not read yet, asked on each poll (#484)."""

    def setUp(self):
        threads.forget()
        self.addCleanup(threads.forget)

    def test_it_is_made_again_only_when_a_live_session_changed(self):
        turns = {s: [{"role": "assistant", "text": f"{s} turn {i}", "timestamp": f"2026-0{d}-01T00:{i:02d}:00Z"}
                     for i in range(5)] for d, s in ((1, "old"), (2, "now"))}
        stat = {"old": [1, 1.0], "now": [1, 2.0]}
        reads, ended = [], {}

        def session_stat(sid, **kw):
            ended[sid] = kw.get("ended", False)
            return stat[sid]
        room = {"participants": [{"identity": "claude", "sessionId": "now"}]}
        with mock.patch.object(threads, "ready", return_value=None), \
                mock.patch.object(threads, "_sessions", return_value=["old", "now"]), \
                mock.patch.object(threads.points, "load", return_value={}), \
                mock.patch.object(threads.points, "_session_stat", side_effect=session_stat), \
                mock.patch.object(dashboard, "read_session_turns",
                                  side_effect=lambda sid: reads.append(sid) or list(turns[sid])):
            first = threads.channel_view("r", room, 40)
            self.assertEqual(len(first["items"]), 10)
            self.assertEqual(ended, {"old": True, "now": False}, "a session its agent left is an ended one")
            self.assertEqual(threads.channel_view("r", room, 40)["items"], first["items"])
            self.assertEqual(sorted(reads), ["now", "old"], "the same page while nothing changed")
            turns["now"].append({"role": "assistant", "text": "now turn 9", "timestamp": "2026-02-01T00:09:00Z"})
            stat["now"] = [2, 3.0]
            again = threads.channel_view("r", room, 40)
        self.assertEqual(again["items"][-1]["text"], "now turn 9")


class RoomFileTable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.table = filetable.FileTable(lambda: self.root, 0, lambda n: n.endswith(".json"))

    def write(self, name):
        p = os.path.join(self.root, name)
        with open(p, "w") as f:
            f.write("{}")
        return p

    def test_a_write_is_in_the_table_at_once(self):
        a = self.write("room-a.json")
        self.assertEqual(set(self.table.files()), {a})
        b = self.write("room-b.json")
        self.assertEqual(set(self.table.files(fresh_s=60)), {a}, "a look a moment old")
        self.table.changed(b)
        self.assertEqual(set(self.table.files(fresh_s=60)), {a, b})
        os.remove(a)
        self.table.changed(a)
        self.assertEqual(set(self.table.files(fresh_s=60)), {b})
        self.assertEqual(set(self.table.files()), {b})

    def test_a_file_it_does_not_list_is_left_out(self):
        self.table.files()
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        outside = os.path.join(other.name, "room-x.json")
        Path(outside).write_text("{}")
        self.table.changed(outside)
        self.table.changed(self.write("notes.txt"))
        self.assertEqual(self.table.files(fresh_s=60), {})


class TaskIndexAfterWrites(tp._World):
    def test_a_room_the_hub_makes_is_in_the_task_index_at_once(self):
        first = self.solo_room()
        self.assertIn(first, [e["id"] for e in dashboard._task_index()])
        second = self.team_room()
        self.assertIn(second, [e["id"] for e in dashboard._task_index()])
        chatroom.delete_room(second)
        self.assertNotIn(second, [e["id"] for e in dashboard._task_index()])


class Memos(unittest.TestCase):
    def test_a_memo_hands_out_a_new_list(self):
        refs = points.task_refs("See #12 and ED-7.")
        self.assertEqual(refs, ["#12", "ED-7"])
        refs.append("#99")
        self.assertEqual(points.task_refs("See #12 and ED-7."), ["#12", "ED-7"])
        found = threads._point_mentions("About P3–P5 and P9.")
        found.clear()
        self.assertEqual(threads._point_mentions("About P3–P5 and P9."), ["P3", "P5", "P9", "P4"])


if __name__ == "__main__":
    unittest.main()

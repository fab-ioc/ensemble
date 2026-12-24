"""ED-523: just after a hub start. The first task index is read once, what the
hub reads behind the pages waits for the first task list (never for good), and
the list the last hub saved is shown meanwhile, to pages alone.
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import threading
import time
import unittest
from unittest import mock

import chatroom
import dashboard
import history
import scheduler_hub
import startup
import threads


class FirstTaskIndex(unittest.TestCase):
    def setUp(self):
        self.room = chatroom.create_room("Index me", [{"agent": "claude"}])["id"]
        self.addCleanup(chatroom.delete_room, self.room)
        for name, new in (("_TASK_INDEX", {}), ("_TASK_INDEX_LIST", [[]]), ("_TASK_INDEX_FIRST", threading.Lock())):
            p = mock.patch.object(dashboard, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.reads, self.go, self.real = [], threading.Event(), dashboard.db_inbox.heads
        self.addCleanup(self.go.set)

    def heads(self):
        self.reads.append(1)
        self.go.wait(10)
        return self.real()

    def ask(self, n):
        out = []
        ts = [threading.Thread(target=lambda: out.append(dashboard._task_index()), daemon=True) for _ in range(n)]
        for t in ts:
            t.start()
        return ts, out

    def test_all_who_ask_for_the_first_index_share_one_read(self):
        with mock.patch.object(dashboard.db_inbox, "heads", self.heads):
            ts, out = self.ask(6)
            time.sleep(0.4)
            self.assertEqual((len(self.reads), out), (1, []))
            self.go.set()
            for t in ts:
                t.join(10)
        self.assertEqual((len(out), len(self.reads)), (6, 1))
        self.assertTrue(all(self.room in [e["id"] for e in got] for got in out))

    def test_a_wait_for_the_first_index_has_an_end(self):
        # The one that waits may hold a lock the reader needs.
        with mock.patch.object(dashboard, "TASK_INDEX_FIRST_WAIT_S", 0.3):
            dashboard._TASK_INDEX_FIRST.acquire()
            ts, out = self.ask(1)
            ts[0].join(10)
        self.assertEqual(len(out), 1, "it read for itself")

    def test_a_read_that_fails_leaves_the_next_one_free(self):
        with mock.patch.object(dashboard.db_inbox, "heads", side_effect=OSError("disk")):
            self.assertRaises(OSError, dashboard._task_index)
        self.assertIn(self.room, [e["id"] for e in dashboard._task_index()])

    def test_the_log_says_how_long_the_first_one_took(self):
        with mock.patch.object(dashboard, "_restart_log") as log:
            dashboard._task_index()
            dashboard._task_index()
        said = [c.args[0] for c in log.call_args_list if "task index" in c.args[0]]
        self.assertEqual(len(said), 1, "the first one alone")
        self.assertRegex(said[0], r"^first task index: \d+ tasks in \d+\.\ds$")


class AfterTheFirstList(unittest.TestCase):
    def setUp(self):
        self.addCleanup(startup.ready)
        self.addCleanup(startup.lists_over)

    def boot(self, most):
        p = mock.patch.object(startup, "FIRST_LISTS_MOST_S", most)
        p.start()
        self.addCleanup(p.stop)
        startup.begin(1)
        startup.booted()

    def waiter(self):
        done = threading.Event()
        threading.Thread(target=lambda: (startup.wait_lists(), done.set()), daemon=True).start()
        return done

    def test_background_work_waits_for_the_list(self):
        self.boot(30)
        startup.ready()         # the saved list is shown: that is not the first list
        done = self.waiter()
        self.assertFalse(done.wait(0.3))
        startup.lists_over()
        self.assertTrue(done.wait(3))

    def test_background_work_runs_when_the_list_never_comes(self):
        self.boot(0.5)
        done = self.waiter()
        self.assertFalse(done.wait(0.2))
        self.assertTrue(done.wait(3))
        self.assertFalse(startup.lists_tried())
        self.assertTrue(scheduler_hub.begin("main", "notify"))
        scheduler_hub.done("main", "notify")

    def test_a_list_that_fails_lets_the_others_go(self):
        self.boot(30)
        with mock.patch.object(dashboard, "load_sessions", side_effect=OSError("disk")), mock.patch("builtins.print"):
            dashboard._warm_first_lists()
        self.assertFalse(startup.lists_first())

    def test_a_process_that_never_starts_as_a_hub_never_waits(self):
        self.assertFalse(startup.lists_first())

    def test_the_hubs_own_loops_wait_and_messages_do_not(self):
        self.boot(30)
        self.assertFalse(scheduler_hub.begin("main"))
        self.assertFalse(scheduler_hub.begin("notify"))
        for lane in ("sends", "checkpoints", "services", "rotation"):
            self.assertTrue(scheduler_hub.begin(lane), lane)
            scheduler_hub.done(lane)
        startup.lists_over()
        self.assertTrue(scheduler_hub.begin("main"))
        scheduler_hub.done("main")

    def test_what_the_helper_asks_for_waits_too_and_messages_do_not(self):
        self.boot(30)
        helper, ran = mock.Mock(failing=False, proc=None, stop=threading.Event()), []
        jobs = {k: (lane, lambda ids, data, k=k: ran.append(k), False)
                for k, (lane, _fn, _held) in scheduler_hub.JOBS.items()}
        with mock.patch.dict(scheduler_hub.JOBS, jobs):
            for job in jobs:
                scheduler_hub._run(helper, None, {"id": 1, "job": job})
            waited = set(jobs) - set(ran)
            self.assertEqual(waited, {k for k, j in jobs.items() if j[0] in ("main", "notify")})
            self.assertIn("sends", ran)
            startup.lists_over()
            scheduler_hub._run(helper, None, {"id": 2, "job": "digest"})
        self.assertEqual(ran[-1], "digest")

    def test_the_history_loop_waits(self):
        self.boot(30)
        looked = threading.Event()

        def homes():
            looked.set()
            return {}
        history.start_scheduler(homes, lambda: {}, first_delay_s=0)
        self.assertFalse(looked.wait(0.4))
        startup.lists_over()
        self.assertTrue(looked.wait(3))

    def build(self, asked):
        run, went = threads._Run((), True, False, 0), threading.Event()
        run.asked = asked

        def one():
            with threads._turn_to_build(None, run):
                went.set()
        threading.Thread(target=one, daemon=True).start()
        return went

    def test_a_chat_no_page_shows_is_built_after_the_list_and_a_shown_one_at_once(self):
        self.boot(30)
        behind = self.build(0.0)
        self.assertFalse(behind.wait(0.3))
        self.assertTrue(self.build(time.monotonic()).wait(3), "not behind the one that waits")
        self.assertFalse(behind.is_set())
        startup.lists_over()
        self.assertTrue(behind.wait(3))

    def test_a_chat_no_page_shows_is_built_when_the_list_never_comes(self):
        self.boot(0.5)
        self.assertTrue(self.build(0.0).wait(3))


class SavedList(unittest.TestCase):
    N = 300

    def setUp(self):
        self.here = chatroom.create_room("Name now", [{"agent": "claude"}])["id"]
        self.addCleanup(chatroom.delete_room, self.here)
        rows = [{"sessionId": "", "roomId": self.here, "label": "Name then", "workflow": "backlog", "status": "busy",
                 "isLive": True, "pid": 7, "runState": "busy", "runSince": 5, "doing": "Editing", "resuming": True,
                 "attention": {"kind": "ask"}, "members": [{"identity": "claude-2", "reviewing": True}]},
                {"sessionId": "", "roomId": "room-0de1e7ed", "label": "Deleted"},
                {"sessionId": "chat-1", "roomId": "", "label": "Chat", "archived": False, "isLive": True,
                 "status": "busy"},
                {"sessionId": "codex-new", "roomId": "", "agent": "codex", "cwd": "/w/one", "updatedAt": 9},
                {"sessionId": "codex-old", "roomId": "", "agent": "codex", "cwd": "/w/one", "updatedAt": 5}]
        self.saved = {self.N: (time.time(), rows), 500: (time.time(), rows)}
        self.claude, self.codex = [], []        # what runs now, by its files
        for name, new in (("_SESS_SAVED", self.saved), ("_SESS_SAVED_AT", [time.monotonic()]), ("_SESS_CACHE", {}),
                          ("_SESS_LOCKS", {}), ("_SESS_FIRST_SAVED", True), ("load_archived", lambda: {"chat-1"}),
                          ("_read_session_files", lambda: self.claude),
                          ("_read_agent_session_files", lambda: self.codex),
                          ("_load_sessions_uncached", mock.Mock(return_value=[{"sessionId": "fresh", "roomId": ""}]))):
            p = mock.patch.object(dashboard, name, new)
            p.start()
            self.addCleanup(p.stop)
        startup.begin(1)        # the first list is still being read
        startup.booted()
        self.addCleanup(startup.ready)
        self.addCleanup(startup.lists_over)

    def loose(self):
        """{conversation no task holds: (runs, its process)} as a page gets it."""
        return {r["sessionId"]: (r["isLive"], r["pid"]) for r in dashboard.saved_sessions(self.N) if not r["roomId"]}

    def test_the_rows_are_true_now_where_that_is_cheap(self):
        room = chatroom.get_room(self.here, public=False)
        chatroom.update_room({**room, "workflow": "inreview"})
        task, chat = dashboard.saved_sessions(self.N)[:2]
        self.assertEqual((task["roomId"], task["label"]), (self.here, "Name now"))
        self.assertEqual(task["workflow"], "inreview", "a card just moved does not jump back")
        self.assertTrue(chat["archived"])
        self.assertEqual(self.saved[self.N][1][0]["label"], "Name then", "the saved rows stay as they are")

    def test_no_agent_is_shown_as_working(self):
        with mock.patch.object(dashboard.ptyrun, "list_sessions",
                               return_value=[{"alive": True, "meta": {"room": self.here}}]):
            task, chat = dashboard.saved_sessions(self.N)[:2]
        self.assertTrue(task["isLive"], "its agent's terminal is open")
        self.assertEqual((task["status"], task["pid"], task["runSince"], task["doing"], task["resuming"]),
                         ("idle", None, None, None, False))
        self.assertNotIn("runState", task)
        self.assertFalse(task["members"][0]["reviewing"])
        self.assertEqual((chat["status"], chat["isLive"]), ("", False))
        with mock.patch.object(dashboard.ptyrun, "list_sessions", side_effect=OSError("away")):
            self.assertFalse(dashboard.saved_sessions(self.N)[0]["isLive"])

    def test_a_persons_own_conversation_says_whether_it_runs_now(self):
        gone = (False, None)
        self.assertEqual(self.loose(), {"chat-1": gone, "codex-new": gone, "codex-old": gone})
        self.claude = [{"sessionId": "chat-1", "pid": 41}]
        self.codex = [{"agent": "codex", "cwd": "/w/one", "pid": 42, "startedAt": 1}]
        self.assertEqual(self.loose(), {"chat-1": (True, 41), "codex-new": (True, 42), "codex-old": gone})

    def test_what_runs_cannot_be_told_counts_as_running(self):
        # static/actions.js offers neither Open nor Delete then (test_session_actions).
        for which in ("_read_session_files", "_read_agent_session_files"):
            with mock.patch.object(dashboard, which, side_effect=OSError("disk")), mock.patch("builtins.print"):
                self.assertEqual(set(self.loose().values()), {(True, None)}, which)

    def test_with_a_task_made_since_the_real_list_is_awaited(self):
        self.assertIsNotNone(dashboard.saved_sessions(self.N))
        new = chatroom.create_room("Made since", [{"agent": "claude"}])["id"]
        self.addCleanup(chatroom.delete_room, new)
        chatroom.ROOM_FILES.files(fresh_s=0)
        self.assertIsNone(dashboard.saved_sessions(self.N))
        self.assertEqual([r["sessionId"] for r in dashboard.shown_sessions(self.N)], ["fresh"])

    def test_an_older_task_not_in_the_list_keeps_nobody_waiting(self):
        # The list has a limit: a task beyond it, changed since, is not a new one.
        old = chatroom.create_room("Long ago", [{"agent": "claude"}])["id"]
        self.addCleanup(chatroom.delete_room, old)
        room = chatroom.get_room(old, public=False)
        chatroom.update_room({**room, "createdAt": time.time() - 9000})
        chatroom.ROOM_FILES.files(fresh_s=0)
        self.assertIsNotNone(dashboard.saved_sessions(self.N))

    def test_a_draft_started_since_is_no_draft(self):
        rows = self.saved[self.N][1]
        rows[0].update(draft=True, roomStatus="draft")
        room = chatroom.get_room(self.here, public=False)
        chatroom.update_room({**room, "launched": True, "status": "active"})
        task = dashboard.saved_sessions(self.N)[0]
        self.assertEqual((task["draft"], task["roomStatus"]), (False, "active"))

    def test_a_conversation_taken_out_of_the_archive_is_out_of_it(self):
        self.saved[self.N][1][1]["archived"] = True
        with mock.patch.object(dashboard, "load_archived", lambda: set()):
            self.assertFalse(dashboard.saved_sessions(self.N)[1]["archived"])

    def test_a_deleted_conversation_is_gone(self):
        dashboard.delete_session("chat-1")
        self.assertEqual(set(self.loose()), {"codex-new", "codex-old"})
        self.assertNotIn("chat-1", str(self.saved[500]))

    def test_a_list_an_hour_old_is_not_shown(self):
        at, rows = self.saved[self.N]
        self.saved[self.N] = (at - dashboard.SAVED_LIST_OLDEST_S + 60, rows)
        self.assertIsNotNone(dashboard.saved_sessions(self.N))
        self.saved[self.N] = (at - dashboard.SAVED_LIST_OLDEST_S, rows)
        self.assertIsNone(dashboard.saved_sessions(self.N))

    def test_what_acts_never_gets_it(self):
        self.assertEqual([r["sessionId"] for r in dashboard.load_sessions(self.N)], ["fresh"])

    def test_the_fresh_list_replaces_it_and_pages_ask_again(self):
        self.assertEqual(len(dashboard.shown_sessions(self.N)), 4)
        with mock.patch.object(dashboard.changes, "note") as note:
            dashboard.load_sessions(self.N)
        note.assert_any_call("tasks")
        self.assertNotIn(self.N, dashboard._SESS_SAVED)
        self.assertEqual([r["sessionId"] for r in dashboard.shown_sessions(self.N)], ["fresh"])

    def test_the_poll_goes_over_to_the_fresh_list(self):
        first = dashboard.sessions_feed_answer(self.N, "")
        self.assertIn("Name now", str(first))
        dashboard.load_sessions(self.N)
        self.assertIn("fresh", str(dashboard.sessions_feed_answer(self.N, "")))

    def test_it_is_given_up_after_its_limit(self):
        dashboard._SESS_SAVED_AT[0] = time.monotonic() - dashboard.SAVED_LIST_MOST_S
        self.assertIsNone(dashboard.saved_sessions(self.N))
        self.assertEqual([r["sessionId"] for r in dashboard.shown_sessions(self.N)], ["fresh"])

    def test_after_a_first_list_that_failed_a_look_reads_it_behind_the_answer(self):
        dashboard.saved_sessions(self.N)
        dashboard._load_sessions_uncached.assert_not_called()       # the start itself reads it
        startup.lists_over()
        self.assertIsNotNone(dashboard.saved_sessions(self.N))
        end = time.monotonic() + 5
        while self.N not in dashboard._SESS_CACHE and time.monotonic() < end:
            time.sleep(0.02)
        self.assertIsNone(dashboard.saved_sessions(self.N))


if __name__ == "__main__":
    unittest.main()

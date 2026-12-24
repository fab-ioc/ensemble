"""A file's comments go to the thread it was opened from (#414, the CEO's
P444): GET /api/file/owner offers, besides the chats, the threads of the PO
chat (the one the file was opened from first, its main chat next, then the
others latest first, then a new thread named after the file); a thread gone
since is said; and a send into a thread from the file view is that thread's
reply, as one typed in the thread's own box."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import threading
import time
from urllib.parse import quote
from unittest import mock

import chatroom
import dashboard
import points
import threads
import warm_cache
from tests import test_points as tp
from tests.test_threads import http_get

# What a chat's build holds, as kept over a restart (warm_cache.THREADS_FORMAT).
IDX_FIELDS = sorted("""also answered builtAt by_mid cards channel checks hidden namesSig notices of openMid order
    outside paired parent placed pointHomes recs sendMids sig slackRows split stepOf taskHomes threads took via
    work""".split())
THREAD_FIELDS = sorted("""autoTitle chosen id lastAt lastMid lastPoAt lastPoMid lastWho members named openPoints
    openQuestions poUnread points replies root rootTs rootWho state task title unread updatedAt who whoLabels
    workCount workLastMid""".split())
REC_FIELDS = {"user": sorted("kind mid pts re role sid ts turn words".split()),
              "agent": sorted("ask live mid re role sid ts turn".split())}


class FileThreads(tp._World):
    def setUp(self):
        super().setUp()
        threads.forget()
        self.addCleanup(threads.forget)
        base = dashboard.DASHBOARD_DIR
        root, code = base / "EnsembleProjects", base / "code"
        home = root / "Motors"
        (home / "Documents").mkdir(parents=True)
        code.mkdir()
        for p in [mock.patch.object(dashboard, "PROJECTS_ROOT", root),
                  mock.patch.object(dashboard, "PROJECTS_FILE", base / "projects.json"),
                  mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", base / "session_projects.json"),
                  mock.patch.object(dashboard, "SETTINGS_FILE", base / "settings.json")]:
            p.start()
            self.addCleanup(p.stop)
        self.rid = self.solo_room()
        p = mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid == self.rid)
        p.start()
        self.addCleanup(p.stop)
        self.task = chatroom.create_room("Gearbox", [{"identity": "claude", "agent": "claude", "cwd": str(code)}])["id"]
        tdir = home / "gearbox"
        (tdir / "repo").mkdir(parents=True)
        chatroom.patch_room(self.task, cwd=str(tdir / "repo"), taskDir=str(tdir))
        dashboard.save_projects([{"id": "proj-m", "name": "Motors", "path": str(code), "poRoomId": self.rid,
                                  "createdAt": 1, "home": str(home)}])
        dashboard.save_session_projects({self.task: "proj-m"})
        self.doc = home / "Documents" / "plan.md"
        self.doc.write_text("# Plan\n\nSeven to one.\n", encoding="utf-8")
        t = self.t0
        self.thread("Make the chart wider", "k1", t)                       # P1
        self.thread("Fix the login page", "k2", t + 100)                   # P2
        self.add("sid-1", tp.turn("assistant", "Re P1: and taller now.", t + 300))  # P1 latest
        self.rebuild()

    def thread(self, text, key, at):
        n = len(self.turns["sid-1"])
        out, ids = self.send(self.rid, text, key=key, at=at)
        threads.note_send(self.rid, "", key, ids, False, out, now=at, new=True)
        self.add("sid-1", tp.turn("user", out, at + 1), tp.turn("assistant", f"Re {ids[0]}: on it.", at + 2))
        return ids[0], n

    def rebuild(self):
        threads.forget()
        points.sync(self.rid, force=True)
        threads.build(self.rid)

    def owner(self, **q):
        extra = "".join(f"&{k}={quote(str(v))}" for k, v in q.items())
        status, j = http_get(f"/api/file/owner?path={quote(str(self.doc))}{extra}")
        self.assertEqual(status, 200, j)
        return j

    @staticmethod
    def places(j):
        return [(c["kind"], c.get("thread", ""), c["why"]) for c in j["choices"]]

    # ---- what is offered -------------------------------------------------

    def test_opened_from_a_thread_it_is_the_default_its_main_chat_next(self):
        j = self.owner(room=self.rid, thread="P2", threadName="Fix the login page")
        self.assertEqual(self.places(j), [("thread", "P2", "opener"), ("po", "", "main"),
                                          ("thread", "P1", "thread"), ("new", "", "new")])
        self.assertEqual((j["room"], j["thread"], j["threadRoom"], j["gone"]), (self.rid, "P2", self.rid, []))
        c = j["choices"][0]
        self.assertEqual((c["room"], c["name"], c["hasPoints"]), (self.rid, "Fix the login page", True))
        self.assertEqual(j["choices"][-1]["name"], "plan.md", "a new thread is named after the file")

    def test_opened_from_the_main_chat_the_threads_follow_latest_first(self):
        j = self.owner(room=self.rid)
        self.assertEqual(self.places(j), [("po", "", "opener"), ("thread", "P1", "thread"),
                                          ("thread", "P2", "thread"), ("new", "", "new")])
        self.assertEqual(j["thread"], "")

    def test_opened_from_a_task_the_task_leads_its_pos_threads_after(self):
        j = self.owner(room=self.task, thread="P2")
        self.assertEqual(self.places(j), [("task", "", "opener"), ("po", "", "owner"),
                                          ("thread", "P1", "thread"), ("thread", "P2", "thread"),
                                          ("new", "", "new")])
        self.assertEqual((j["room"], j["thread"]), (self.task, ""), "a task chat has no threads to open from")

    def test_opened_from_nowhere_the_owner_and_its_threads(self):
        j = self.owner()
        self.assertEqual(self.places(j)[0], ("po", "", "owner"))
        self.assertEqual([c.get("thread") for c in j["choices"] if c["kind"] == "thread"], ["P1", "P2"])
        self.assertEqual(j["threadRoom"], self.rid)

    def test_a_chat_without_threads_offers_none(self):
        with mock.patch.object(threads, "is_threaded", lambda rid, projects=None: False):
            j = self.owner(room=self.rid, thread="P2")
        self.assertEqual(self.places(j), [("po", "", "opener")])
        self.assertEqual((j["thread"], j["threadRoom"]), ("", ""))

    # ---- while the chat's threads are being built (ED-523) ---------------

    def building(self):
        """No build ends until the test does."""
        go, real = threading.Event(), threads._build

        def held(*a, **kw):
            go.wait(20)
            return real(*a, **kw)

        def end():
            go.set()
            for _ in range(200):
                if not threads._RUNS and not threads._BUILDING:
                    return
                time.sleep(0.05)
        for p in (mock.patch.object(threads, "_build", held), mock.patch.object(dashboard, "OWNER_WAIT_S", 0.3)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(end)

    def went_on(self):
        self.add("sid-1", tp.turn("user", "And the colours?", self.t0 + 900))

    def test_a_live_thread_is_answered_from_the_last_index(self):
        self.building()
        self.went_on()
        t = time.monotonic()
        j = self.owner(room=self.rid, thread="P2")
        self.assertLess(time.monotonic() - t, 0.3, "nothing is waited for")
        self.assertEqual(self.places(j)[0], ("thread", "P2", "opener"))

    def test_a_thread_the_last_index_cannot_speak_for_is_not_guessed(self):
        self.building()
        self.went_on()
        threads.archive(self.rid, ["P1"], now=time.time())
        for q in ({"thread": "P9"}, {"pick": "m:new"}):
            status, j = http_get(f"/api/file/owner?path={quote(str(self.doc))}&room={self.rid}"
                                 + "".join(f"&{k}={v}" for k, v in q.items()))
            self.assertEqual((status, j), (409, {"error": "threads_not_read"}), q)
        j = self.owner(room=self.rid)
        self.assertNotIn("P1", [c.get("thread") for c in j["choices"]], "put away since: not offered")

    def test_a_thread_put_away_or_deleted_is_said_while_the_chat_stays_busy(self):
        # Review 1: each ask failed for as long as the chat went on.
        threads.archive(self.rid, ["P1"], now=time.time())
        threads.delete(self.rid, chatroom.get_room(self.rid, public=False), ["P2"], now=time.time())
        self.building()
        self.went_on()
        j = self.owner(room=self.rid, thread="P1", pick="P2")
        self.assertEqual({g["id"]: g["why"] for g in j["gone"]}, {"P1": "closed", "P2": "gone"})
        self.assertEqual((j["room"], j["thread"]), (self.rid, ""), "its main chat stands in")

    def test_a_deleted_thread_a_later_message_started_again_is_offered(self):
        threads.delete(self.rid, chatroom.get_room(self.rid, public=False), ["P2"], now=self.t0 + 600)
        self.add("sid-1", tp.turn("assistant", "Re P2: one more thing.", self.t0 + 700))
        idx = self.rebuild() or threads.build(self.rid)
        self.assertIn("P2", idx["threads"])
        j = self.owner(room=self.rid, thread="P2")
        self.assertEqual(self.places(j)[0], ("thread", "P2", "opener"))
        self.assertIn("P2", [m["id"] for m in threads.file_places(self.rid, None)["listed"]])

    def test_a_message_never_threaded_and_put_away_is_closed(self):
        idx = {"threads": {}, "by_mid": {"s:1": {"ts": 5.0}}, "hidden": set()}
        side = {"deleted": {}, "archived": {}}
        self.assertEqual(threads._place_now(idx, side, "m:s:1"), "live")
        self.assertEqual(threads._place_now(idx, {**side, "archived": {"m:s:1": 9.0}}, "m:s:1"), "closed")

    def test_a_chat_never_read_offers_its_main_chat_and_no_thread(self):
        self.building()
        threads.forget()
        j = self.owner(room=self.rid)
        self.assertEqual(self.places(j), [("po", "", "opener")])
        self.assertEqual(j["threadRoom"], "")
        status, _ = http_get(f"/api/file/owner?path={quote(str(self.doc))}&room={self.rid}&thread=P2")
        self.assertEqual(status, 409)

    def test_a_kept_build_has_the_shape_the_next_code_reads(self):
        """Another set of fields: raise warm_cache.THREADS_FORMAT, and change it here."""
        idx = threads.build(self.rid)
        self.assertEqual(warm_cache.THREADS_FORMAT, 1)
        self.assertEqual(sorted(idx), IDX_FIELDS)
        self.assertEqual(sorted(idx["threads"]["P2"]), THREAD_FIELDS)
        for r in idx["recs"]:
            self.assertEqual(sorted(r), REC_FIELDS[r["role"]])
        self.assertTrue(all(isinstance(m, str) for m in idx["channel"]))

    def test_a_chat_that_cannot_be_read_is_said_at_once(self):
        # Review 2: 26,000 passes and as many log lines in a second.
        room, asked = dashboard.chatroom.get_room(self.rid), []
        def unread(*_a):
            asked.append(1)
            raise OSError("gone")
        with mock.patch.object(threads, "_signature", unread), self.assertRaises(threads.NotRead):
            threads.file_places(self.rid, room, ["P1"], wait_s=2.0)
        self.assertLessEqual(len(asked), 3)
        self.building()
        self.went_on()
        t = time.monotonic()
        with mock.patch.object(dashboard.chatroom, "get_room", lambda *_a, **_k: None), self.assertRaises(threads.NotRead):
            threads.file_places(self.rid, room, ["P9"], wait_s=2.0)
        self.assertLess(time.monotonic() - t, 1.0, "deleted meanwhile")

    # ---- a thread gone since ---------------------------------------------

    def test_a_closed_thread_is_said_and_its_main_chat_stands_in(self):
        threads.archive(self.rid, ["P2"], now=self.t0 + 500)
        self.rebuild()
        j = self.owner(room=self.rid, thread="P2")
        self.assertEqual(self.places(j), [("po", "", "main"), ("thread", "P1", "thread"), ("new", "", "new")])
        self.assertEqual(j["gone"], [{"id": "P2", "title": "Fix the login page", "why": "closed"}])
        self.assertEqual((j["room"], j["thread"]), (self.rid, ""))

    def test_a_deleted_or_unknown_thread_is_gone(self):
        j = self.owner(room=self.rid, thread="P9", pick="m:nope")
        self.assertEqual(sorted((g["id"], g["why"]) for g in j["gone"]), [("P9", "gone"), ("m:nope", "gone")])
        self.assertEqual(self.places(j)[0], ("po", "", "main"))
        self.assertEqual((j["room"], j["thread"]), (self.rid, ""))

    def test_the_thread_last_sent_to_is_offered_beyond_the_five_listed(self):
        for i in range(6):
            self.thread(f"Task number {i}", f"k{10 + i}", self.t0 + 400 + 10 * i)
        self.rebuild()
        j = self.owner(room=self.rid)
        listed = [c["thread"] for c in j["choices"] if c["kind"] == "thread"]
        self.assertEqual(len(listed), threads.FILE_THREADS)
        self.assertNotIn("P2", listed)
        j = self.owner(room=self.rid, pick="P2")
        listed = [c["thread"] for c in j["choices"] if c["kind"] == "thread"]
        self.assertEqual(listed[-1], "P2", "last, after the latest five")
        self.assertEqual(len(listed), threads.FILE_THREADS + 1)
        self.assertEqual(j["gone"], [])

    # ---- sent there ------------------------------------------------------

    def settle(self):
        for _ in range(500):
            with threads._LOCK:
                if self.rid not in threads._BUILDING:
                    return
            time.sleep(0.01)
        self.fail("the build did not end")

    def poll(self):
        dashboard._annotate_room_liveness(chatroom.get_room(self.rid), with_points=True)
        self.settle()
        return dashboard._annotate_room_liveness(chatroom.get_room(self.rid), with_points=True)

    def resume(self, body):
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room",
                               lambda h, room, text="", to="", key="", quiet=False: sent.append(text) or {"delivered": 1}), \
                mock.patch.object(dashboard, "_send_left_behind", return_value=""):
            status, _ = tp.http("/api/room/resume", {"roomId": self.rid, "to": "", **body})
        self.assertEqual(status, 200)
        return sent

    def test_comments_sent_to_a_thread_are_its_reply_not_the_chats(self):
        body = f"## Review comments on [plan.md](<{self.doc}>) (1)\n\n**1.** Seven is too many."
        sent = self.resume({"text": body, "key": "fv:c1", "thread": "P2"})
        self.assertTrue(sent[0].startswith("Re P2:"), sent[0])
        self.assertIn("Seven is too many.", sent[0])
        now = time.time()
        n = len(self.turns["sid-1"])
        self.add("sid-1", tp.turn("user", sent[0], now + 5), tp.turn("assistant", "Re P2: six then.", now + 6))
        self.poll()
        mid = f"sid-1:{n}"
        _, ch = http_get(f"/api/room/channel?id={self.rid}")
        self.assertNotIn(mid, {i["mid"] for i in ch["items"]}, "not in the main chat")
        _, th = http_get(f"/api/room/thread?id={self.rid}&t=P2")
        self.assertIn(mid, [i["mid"] for i in th["items"]])

    def test_comments_sent_to_a_new_thread_start_one_named_after_the_file(self):
        sent = self.resume({"text": "## Review comments on plan.md (1)\n\n**1.** x", "key": "fv:c2",
                            "newThread": True, "threadName": "plan.md"})
        now = time.time()
        self.add("sid-1", tp.turn("user", sent[0], now + 5), tp.turn("assistant", "Looking.", now + 6))
        self.poll()
        j = self.owner(room=self.rid)
        first = next(c for c in j["choices"] if c["kind"] == "thread")
        self.assertEqual(first["name"], "plan.md", "the new thread leads the list, by the file's name")

    # ---- review 1 (#414): checked again at send time ---------------------

    def resume_raw(self, body):
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room",
                               lambda h, room, text="", to="", key="", quiet=False: sent.append(text) or {"delivered": 1}), \
                mock.patch.object(dashboard, "_send_left_behind", return_value=""):
            status, j = tp.http("/api/room/resume", {"roomId": self.rid, "to": "", **body})
        return status, j, sent

    def test_a_thread_closed_after_the_tray_was_filled_is_refused_and_nothing_goes(self):
        self.assertEqual(self.owner(room=self.rid, thread="P2")["thread"], "P2")
        threads.archive(self.rid, ["P2"], now=self.t0 + 500)
        self.rebuild()
        status, j, sent = self.resume_raw({"text": "## Review comments (1)\n\n**1.** x", "key": "fv:c9",
                                           "thread": "P2", "liveThread": True})
        self.assertEqual((status, j.get("threadGone"), sent), (409, "closed", []), j)
        status, j, sent = self.resume_raw({"text": "x", "key": "fv:c10", "thread": "P9", "liveThread": True})
        self.assertEqual((status, j.get("threadGone"), sent), (409, "gone", []), j)

    def test_a_live_thread_goes_and_its_lost_reply_sent_again_after_a_close_counts_once(self):
        status, j, sent = self.resume_raw({"text": "## Review comments (1)\n\n**1.** y", "key": "fv:c11",
                                           "thread": "P2", "liveThread": True})
        self.assertEqual(status, 200, j)
        self.assertTrue(sent and sent[0].startswith("Re P2:"), sent)
        threads.archive(self.rid, ["P2"], now=time.time())
        self.rebuild()
        status, j, sent = self.resume_raw({"text": "## Review comments (1)\n\n**1.** y", "key": "fv:c11",
                                           "thread": "P2", "liveThread": True})
        self.assertEqual((status, j.get("duplicate"), sent), (200, True, []), "already sent: not refused")

    def test_without_the_ask_a_thread_box_send_is_as_before(self):
        threads.archive(self.rid, ["P2"], now=self.t0 + 500)
        self.rebuild()
        status, j, sent = self.resume_raw({"text": "more", "key": "k-box", "thread": "P2"})
        self.assertEqual(status, 200, j)

    # ---- review 1 (#414): another project's file -------------------------

    def other_po(self):
        """A second project, Boats, with its own PO chat: the file stays Motors'."""
        other = self.solo_room(sid="sid-2")
        self.turns["sid-2"] = []
        p = mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid in (self.rid, other))
        p.start()
        self.addCleanup(p.stop)
        ps = dashboard.load_projects()
        ps.append({"id": "proj-b", "name": "Boats", "path": str(dashboard.DASHBOARD_DIR / "boats"),
                   "poRoomId": other, "createdAt": 2})
        dashboard.save_projects(ps)
        return other

    def test_opened_from_another_projects_main_chat_the_owners_threads_are_offered(self):
        other = self.other_po()
        j = self.owner(room=other)
        self.assertEqual(j["threadRoom"], self.rid, "the PO chat that owns the file")
        self.assertEqual(self.places(j)[:2], [("po", "", "opener"), ("po", "", "owner")])
        self.assertEqual([c.get("thread") for c in j["choices"] if c["kind"] == "thread"], ["P1", "P2"])
        self.assertTrue(all(c["room"] == self.rid for c in j["choices"] if c["kind"] in ("thread", "new")))

    def test_opened_from_a_thread_of_another_projects_chat_that_chat_leads(self):
        other = self.other_po()
        j = self.owner(room=other, thread="P9")
        self.assertEqual(j["threadRoom"], other, "the thread it was opened from is that chat's")
        self.assertEqual(j["gone"], [{"id": "P9", "title": "", "why": "gone"}])

"""#443 (GitHub issue 76): Close project.

* POST /api/projects/close {projectId, stopRunning, check}: the project leaves
  this hub's list; no file of it changes (closed_projects.json in the hub's
  own state says so). Only the page closes a project.
* Running tasks and the PO: ``check`` lists them; a close without
  ``stopRunning`` is refused (409 running); with it they are stopped first,
  and one that does not stop keeps the project open (409 not_stopped).
* Its tasks and PO leave the task list, the left list and the Inbox; another
  project is untouched. Nothing of it starts while it is closed.
* New project on its folder (its code folder, its home, or its name in the
  projects root) brings it back under its id, tasks and numbers with it. A
  past conversation made a PO on that folder is refused.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import unittest
from pathlib import Path
from unittest import mock

import attention
import chatroom
import dashboard
from tests.test_make_po import Hub


def tree(folder: Path) -> dict:
    """Every file under ``folder`` by its bytes (git's own files left out:
    git may touch its index on a read)."""
    out = {}
    for dirpath, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            p = Path(dirpath) / f
            out[str(p)] = p.read_bytes()
    return out


class Close(Hub):
    def setUp(self):
        super().setUp()
        self.page_why = ""
        self.live: set[str] = set()
        self.stopped: list[str] = []
        self.stops = True
        for p in (mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: self.page_why),
                  mock.patch.object(dashboard.ptyrun, "list_sessions",
                                    lambda: [{"alive": True, "meta": {"room": r}} for r in sorted(self.live)]),
                  mock.patch.object(dashboard, "stop_task", self.stop)):
            p.start()
            self.addCleanup(p.stop)
        self.a = self.new("Alpha")
        self.b = self.new("Beta")
        self.a_task = self.task(self.a, "Alpha task")
        self.a_po = self.task(self.a, "Alpha PO")
        ok, msg = dashboard.set_project_po(self.a["id"], self.a_po)
        self.assertTrue(ok, msg)
        self.b_task = self.task(self.b, "Beta task")

    def stop(self, rid):
        self.stopped.append(rid)
        if self.stops:
            self.live.discard(rid)
        return True

    def new(self, name, **body):
        status, out = self.call_url("/api/projects/new", {"name": name, "kind": "code", **body})
        self.assertEqual(status, 200, out)
        return out["project"]

    def task(self, proj, title):
        home = dashboard.project_home(dashboard.find_project(proj["id"]), create=False)
        cwd = os.path.join(home, "tasks", title.replace(" ", "-"))
        os.makedirs(cwd, exist_ok=True)
        room = chatroom.create_room(title, [{"identity": "claude", "agent": "claude", "cwd": cwd}])
        dashboard.assign_session_project(room["id"], proj["id"])
        dashboard.assign_task_number(room["id"], proj["id"])
        return room["id"]

    def close(self, pid, **body):
        return self.call_url("/api/projects/close", {"projectId": pid, **body})

    def ids(self):
        return {p["id"] for p in dashboard.load_projects()}

    def test_closing_changes_no_file_of_it(self):
        before = tree(self.root)
        status, out = self.close(self.a["id"])
        self.assertEqual(status, 200, out)
        self.assertEqual(self.ids(), {self.b["id"]})
        self.assertEqual(tree(self.root), before, "no file in the projects root changed")
        self.assertIsNotNone(chatroom.get_room(self.a_task), "its tasks are kept")
        self.assertEqual(dashboard.load_session_projects()[self.a_task], self.a["id"])

    def test_running_tasks_are_listed_refused_or_stopped(self):
        self.live = {self.a_task, self.a_po, self.b_task}
        status, out = self.close(self.a["id"], check=True)
        self.assertEqual(status, 200, out)
        self.assertEqual([(r["roomId"], r["isPo"]) for r in out["running"]],
                         [(self.a_po, True), (self.a_task, False)], "the PO first, the other project's not")
        self.assertEqual(out["running"][1]["ref"], "#1")
        self.assertEqual(self.ids(), {self.a["id"], self.b["id"]}, "a check closes nothing")
        status, out = self.close(self.a["id"])
        self.assertEqual((status, out["error"]), (409, "running"))
        self.assertEqual(self.stopped, [])
        # Stopping needs the list the confirm named (#443 review 1): none, or
        # not a list, and nothing is stopped.
        for shown in ({}, {"shown": "all"}, {"shown": None}):
            status, out = self.close(self.a["id"], stopRunning=True, **shown)
            self.assertEqual((status, out["error"]), (409, "running"), shown)
            self.assertEqual(self.stopped, [], shown)
        status, out = self.close(self.a["id"], stopRunning=True, shown=[self.a_po, self.a_task])
        self.assertEqual(status, 200, out)
        self.assertEqual(sorted(out["stopped"]), sorted([self.a_po, self.a_task]))
        self.assertEqual(self.live, {self.b_task}, "the other project's task runs on")
        self.assertEqual(self.ids(), {self.b["id"]})

    def test_one_started_after_the_confirm_is_not_stopped_unannounced(self):
        self.live = {self.a_task}
        status, out = self.close(self.a["id"], check=True)
        shown = [r["roomId"] for r in out["running"]]
        self.live.add(self.a_po)   # the PO started while the confirm was up
        status, out = self.close(self.a["id"], stopRunning=True, shown=shown)
        self.assertEqual((status, out["error"]), (409, "running"))
        self.assertEqual([r["roomId"] for r in out["running"]], [self.a_po, self.a_task], "the confirm gets the new list")
        self.assertEqual(self.stopped, [], "nothing stopped")
        status, out = self.close(self.a["id"], stopRunning=True, shown=[r["roomId"] for r in out["running"]])
        self.assertEqual(status, 200, out)
        self.assertNotIn(self.a["id"], self.ids())

    def test_a_close_that_cannot_be_saved_changes_nothing(self):
        def full(_):
            raise OSError(28, "No space left on device")
        with mock.patch.object(dashboard, "save_closed_projects", full):
            status, out = self.close(self.a["id"])
        self.assertEqual((status, out["error"], out["reason"]), (500, "not_saved", "No space left on device"))
        self.assertIn(self.a["id"], self.ids())

    def test_a_failed_save_after_a_stop_says_so(self):
        self.live = {self.a_task}
        def full(_):
            raise OSError(28, "No space left on device")
        with mock.patch.object(dashboard, "save_closed_projects", full):
            status, out = self.close(self.a["id"], stopRunning=True, shown=[self.a_task])
        self.assertEqual((status, out["error"]), (500, "not_saved"))
        self.assertEqual((out["stopped"], out["running"]), ([self.a_task], []), "what was stopped, and the list now")
        self.assertIn(self.a["id"], self.ids())

    def test_a_start_under_way_is_named_not_stopped(self):
        # A launch past its check (its terminal not up yet) is running to the close.
        room = chatroom.get_room(self.a_task, public=False)
        with dashboard.closed_launch_gate(room):
            status, out = self.close(self.a["id"], check=True)
            self.assertEqual([(r["roomId"], r.get("starting")) for r in out["running"]], [(self.a_task, True)])
            status, out = self.close(self.a["id"], stopRunning=True, shown=[self.a_task])
            self.assertEqual((status, out["error"]), (409, "running"), "still starting: nothing stopped, not closed")
            self.assertEqual(self.stopped, [])
            self.assertIn(self.a["id"], self.ids())
        self.assertEqual(dashboard._LAUNCHING, {})
        self.assertEqual(self.close(self.a["id"])[0], 200)

    def test_a_start_during_the_close_waits_and_is_refused(self):
        import threading
        room = chatroom.get_room(self.a_task, public=False)
        real_save = dashboard.save_closed_projects
        got = {}

        def start():
            try:
                with dashboard.closed_launch_gate(room):
                    got["launched"] = True
            except dashboard.StartRoomError as e:
                got["refused"] = str(e)

        def save(m):
            t = threading.Thread(target=start)
            t.start()
            t.join(0.3)
            got["waited"] = t.is_alive()      # held at its check until the close is done
            real_save(m)
            got["t"] = t
        with mock.patch.object(dashboard, "save_closed_projects", save):
            status, out = self.close(self.a["id"])
        self.assertEqual(status, 200, out)
        got["t"].join(5)
        self.assertTrue(got["waited"])
        self.assertNotIn("launched", got)
        self.assertIn("is closed", got["refused"])

    def test_a_close_racing_a_launch_does_not_wait_on_its_lock(self):
        # A launcher holds the room's launch lock between two agents; the
        # close's Stop waits for that lock. The stops run outside _CLOSED_LOCK,
        # so the launcher's next agent is refused at once (the project is being
        # closed), it lets go, and the Stop goes on: no 60 s wait. A start in
        # another project meanwhile does not queue behind the close either.
        import threading
        import time
        import rotation
        self.live = {self.a_task}
        room = chatroom.get_room(self.a_task, public=False)
        other = chatroom.get_room(self.b_task, public=False)
        stopping, got = threading.Event(), {}

        def launcher():
            with rotation.launch_lock(self.a_task):
                stopping.wait(5)
                try:
                    with dashboard.closed_launch_gate(room):
                        got["launched"] = True
                except dashboard.StartRoomError as e:
                    got["refused"] = str(e)

        def start_other():
            with dashboard.closed_launch_gate(other):
                got["other"] = True

        def stop(rid):
            o = threading.Thread(target=start_other)
            o.start()
            o.join(2)
            got["other_waited"] = o.is_alive()
            stopping.set()
            t0 = time.monotonic()
            lock = rotation.launch_lock(rid)
            got["locked"] = lock.acquire(timeout=10)
            got["waited"] = time.monotonic() - t0
            if got["locked"]:
                lock.release()
            return self.stop(rid)
        t = threading.Thread(target=launcher)
        t.start()
        with mock.patch.object(dashboard, "stop_task", stop):
            status, out = self.close(self.a["id"], stopRunning=True, shown=[self.a_task])
        t.join(5)
        self.assertEqual(status, 200, out)
        self.assertTrue(got["locked"])
        self.assertLess(got["waited"], 3, "the Stop did not wait out the launcher")
        self.assertNotIn("launched", got)
        self.assertIn("being closed", got["refused"])
        self.assertFalse(got["other_waited"], "another project's start did not queue behind the close")
        self.assertTrue(got["other"])
        self.assertEqual(dashboard._CLOSING, {})

    def test_one_that_does_not_stop_keeps_it_open(self):
        self.live = {self.a_task}
        self.stops = False
        status, out = self.close(self.a["id"], stopRunning=True, shown=[self.a_task])
        self.assertEqual((status, out["error"]), (409, "not_stopped"))
        self.assertEqual([r["roomId"] for r in out["running"]], [self.a_task])
        self.assertIn(self.a["id"], self.ids())

    def test_unknown_and_not_the_page(self):
        self.assertEqual(self.close("proj-nope")[0], 404)
        self.page_why = "Only the dashboard page can do this."
        status, out = self.close(self.a["id"])
        self.assertEqual((status, out["error"]), (403, "page_only"))
        status, out = self.call_url("/api/projects/delete", {"projectId": self.a["id"]})
        self.assertEqual(status, 403, "the old name is the same request")
        self.assertIn(self.a["id"], self.ids())

    def test_its_rows_and_inbox_entries_go(self):
        a_home = dashboard.project_home(dashboard.find_project(self.a["id"]), create=False)
        rows = [{"roomId": self.a_task, "cwd": "/elsewhere"}, {"roomId": self.a_po, "cwd": "/elsewhere"},
                {"roomId": self.b_task, "cwd": "/elsewhere"},
                {"sessionId": "sid-loose", "cwd": os.path.join(a_home, "notes")},
                {"sessionId": "sid-other", "cwd": "/somewhere/else"}]
        self.assertEqual(len(dashboard._without_closed(rows)), 5, "nothing closed: every row")
        self.assertEqual(self.close(self.a["id"])[0], 200)
        left = dashboard._without_closed(rows)
        self.assertEqual([r.get("roomId") or r.get("sessionId") for r in left], [self.b_task, "sid-other"])
        with mock.patch.object(dashboard, "load_sessions", lambda *a, **k: dashboard._without_closed(rows)):
            groups = {g["id"]: g for g in dashboard.build_projects()["projects"]}
        self.assertNotIn(self.a["id"], groups)
        self.assertEqual([s["roomId"] for s in groups[self.b["id"]]["sessions"]], [self.b_task])
        self.assertEqual([s.get("sessionId") for s in groups["__unassigned__"]["sessions"]], ["sid-other"],
                         "its tasks are not loose rows")
        seen = {r.get("id") or r.get("roomId") for r in attention._room_summaries()}
        self.assertNotIn(self.a_task, seen)
        self.assertNotIn(self.a_po, seen)

    def test_nothing_of_it_starts(self):
        self.assertEqual(self.close(self.a["id"])[0], 200)
        room = chatroom.get_room(self.a_task, public=False)
        self.assertIn("is closed", dashboard.closed_start_refusal(room))
        self.assertIn("is closed", dashboard.closed_start_refusal(chatroom.get_room(self.a_po, public=False)))
        self.assertEqual(dashboard.closed_start_refusal(chatroom.get_room(self.b_task, public=False)), "")
        h = dashboard.Handler.__new__(dashboard.Handler)
        ran = []
        with self.assertRaises(dashboard.StartRoomError):
            dashboard.Handler._launch_guarded(h, room, lambda: ran.append(1))
        self.assertEqual(ran, [])
        part = chatroom.agent_participants(room)[0]
        with self.assertRaises(dashboard.StartRoomError):
            h._launch_room_agent_pty(room, part, "go")
        with self.assertRaises(dashboard.StartRoomError):
            h._resume_room_agent_pty(room, part)

    def test_new_project_on_its_name_brings_it_back(self):
        key = dashboard.find_project(self.a["id"])["key"]
        self.assertEqual(self.close(self.a["id"])[0], 200)
        status, out = self.call_url("/api/projects/new", {"name": "Alpha", "kind": "code"})
        self.assertEqual(status, 200, out)
        self.assertTrue(out.get("reopened"))
        self.assertEqual(out["project"]["id"], self.a["id"])
        back = dashboard.find_project(self.a["id"])
        self.assertEqual((back["key"], back["poRoomId"]), (key, self.a_po))
        self.assertEqual(dashboard.closed_start_refusal(chatroom.get_room(self.a_task, public=False)), "")
        self.assertEqual(len(dashboard.load_projects()), 2, "no second project")

    def test_new_project_on_its_code_folder_brings_it_back(self):
        path = dashboard.find_project(self.a["id"])["path"]
        self.assertEqual(self.close(self.a["id"])[0], 200)
        status, out = self.call_url("/api/projects/new", {"name": "Another name", "kind": "code", "path": path})
        self.assertEqual(status, 200, out)
        self.assertEqual((out["project"]["id"], out["project"]["name"]), (self.a["id"], "Alpha"))

    def test_a_shared_code_folder_brings_back_only_the_one_meant(self):
        path = dashboard.find_project(self.a["id"])["path"]
        gamma = self.new("Gamma", path=path)
        self.assertEqual(self.close(self.a["id"])[0], 200)
        status, out = self.call_url("/api/projects/new", {"name": "Gamma", "kind": "code", "path": path})
        self.assertEqual((status, out["project"]["id"], bool(out.get("reopened"))), (200, gamma["id"], False),
                         "the open project of that name, not the closed one")
        self.assertNotIn(self.a["id"], self.ids())
        status, out = self.call_url("/api/projects/new", {"name": "Delta", "kind": "code", "path": path})
        self.assertEqual(status, 200, out)
        self.assertFalse(out.get("reopened"), "another name on a shared folder is a new project")
        self.assertNotIn(out["project"]["id"], (self.a["id"], gamma["id"]))
        self.assertNotIn(self.a["id"], self.ids())
        status, out = self.call_url("/api/projects/new", {"name": "Alpha", "kind": "code", "path": path})
        self.assertEqual((status, out["project"]["id"], out.get("reopened")), (200, self.a["id"], True))

    def test_a_documents_project_too(self):
        status, out = self.call_url("/api/projects/new", {"name": "Papers", "kind": "documents", "path": "Papers"})
        self.assertEqual(status, 200, out)
        pid = out["project"]["id"]
        self.assertEqual(self.close(pid)[0], 200)
        self.assertNotIn(pid, self.ids())
        status, out = self.call_url("/api/projects/new", {"name": "Papers", "kind": "documents", "path": "Papers"})
        self.assertEqual((status, out["project"]["id"], out.get("reopened")), (200, pid, True))
        self.assertEqual(dashboard.find_project(pid).get("kind"), "documents")

    def test_a_past_conversation_is_not_made_its_po(self):
        self.assertEqual(self.close(self.a["id"])[0], 200)
        with self.assertRaises(dashboard.MakePoError) as e:
            dashboard._new_po_project("Alpha", "code", "")
        self.assertIn("closed project", str(e.exception))
        self.assertNotIn(self.a["id"], self.ids())


if __name__ == "__main__":
    unittest.main()

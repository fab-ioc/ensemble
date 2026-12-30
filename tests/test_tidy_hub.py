"""The hub's part of a tidy-up (#539): its facts, the proposal it keeps, the approval."""
import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asks  # noqa: E402
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import ensemble_tools  # noqa: E402
import history  # noqa: E402
import points  # noqa: E402
import tidy  # noqa: E402
import tidy_find  # noqa: E402
import tidy_hub  # noqa: E402
import test_documents_project  # noqa: E402
from test_points import _World  # noqa: E402
from test_tidy_read import Model  # noqa: E402

TASK = [{"id": "room-abc", "title": "Sort the papers"}]


class _Hub(_World):
    KIND = "code"

    def setUp(self):
        super().setUp()
        base = Path(self.temp.name)
        root = base / "EnsembleProjects"
        root.mkdir()
        for p in (mock.patch.object(dashboard, "PROJECTS_ROOT", root),
                  mock.patch.object(dashboard, "PROJECTS_FILE", base / "projects.json"),
                  mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", base / "session_projects.json")):
            p.start()
            self.addCleanup(p.stop)
        ensemble_tools._ASK_RECENT.clear()
        asks.forget()
        ok, proj, why = dashboard.register_project("Motors")
        self.assertTrue(ok, why)
        self.pid = proj["id"]
        dashboard.set_project_kind(self.pid, self.KIND)
        self.home = root / "Motors"
        self.docs = Path(dashboard.project_documents_dir(self.project))
        self.docs.mkdir(parents=True, exist_ok=True)

    @property
    def project(self):
        return dashboard.find_project(self.pid)

    def task(self, no, column):
        rid = self.team_room()
        room = chatroom.get_room(rid, public=False)
        room.update(projectId=self.pid, workflow=column, workflowAt=1500)
        chatroom.update_room(room)
        chatroom.set_task_number(rid, self.pid, no)
        return rid

    def doc(self, name, text="Some words."):
        f = self.docs / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
        return f

    def ask(self, rid, question, context):
        room = chatroom.get_room(rid, public=False)
        ctx = {"room": room, "identity": "claude", "part": room["participants"][0], "projectId": self.pid}
        handler = types.SimpleNamespace(_ring_recipients=lambda *a: [], _ring_report=lambda *a: [])
        with mock.patch.object(ensemble_tools, "_project_po", return_value=None):
            ensemble_tools._ask(ctx, {"questions": [{"question": question, "yesno": True}], "context": context}, handler)
        return asks.open_cards(chatroom.get_room(rid))[-1]

    def prepared(self, model=None):
        self.use(model or Model())
        self.assertTrue(tidy_hub.prepare(self.project))
        return self.ended()

    def use(self, model):
        p = mock.patch.object(tidy_hub, "_ask", model)
        p.start()
        self.addCleanup(p.stop)

    def ended(self):
        tidy_hub.JOB._thread.join(30)
        s = tidy_hub.status(self.pid)
        self.assertEqual(s["running"], "")
        return s["last"]


class Facts(_Hub):
    def test_only_tasks_that_are_not_done_are_open(self):
        self.task(1, "done")
        self.task(2, "inreview")
        self.assertEqual([(t["no"], t["column"]) for t in tidy_hub.open_tasks(self.project)], [(2, "inreview")])

    def test_a_document_an_open_question_links_to_is_held_until_it_is_answered(self):
        f = self.doc("#1 Inbox.md")
        self.doc("#1 Other.md")
        rid = self.task(1, "done")
        card = self.ask(rid, "Is it good?", f"See [the page]({f}) in [Documents]({self.docs}).")
        self.assertEqual({os.path.realpath(k): v for k, v in tidy_hub.held(self.project).items()},
                         {os.path.realpath(f): tidy_hub.CARD_HOLDS})
        points.answer_ask(rid, card["mid"], card["n"], {"option": "Yes", "key": "k1", "question": "Is it good?"})
        asks.forget()
        self.assertEqual(tidy_hub.held(self.project), {})

    def test_a_link_to_a_place_in_a_document_holds_it(self):
        plain, hashed = self.doc("Plain.md"), self.doc("#1 Inbox.md")
        rid = self.task(1, "done")
        self.ask(rid, "Is it good?", f"See [a]({plain}#part) and [b]({hashed}#an-other).")
        self.assertEqual({os.path.basename(k) for k in tidy_hub.held(self.project)}, {"Plain.md", "#1 Inbox.md"})

    def test_decisions_are_what_the_person_said_and_answered(self):
        rid = self.task(1, "done")
        self.send(rid, "Put the list on the left, always.", at=self.t0)
        self.send(rid, "ok", at=self.t0 + 1)
        card = self.ask(rid, "Is it good?", "The page.")
        points.answer_ask(rid, card["mid"], card["n"], {"option": "Yes", "key": "k1", "question": "Is it good?"})
        got = tidy_hub.decisions(self.project)
        self.assertEqual([(d["id"], d["text"], d["label"]) for d in got],
                         [("C1", "Put the list on the left, always.", "said in #1"),
                          ("C2", "Is it good? -> Yes", "answered in #1")])


class Page(_Hub):
    """What the page asks for, over HTTP."""
    call = test_documents_project.Hub.call
    json_call = test_documents_project.Hub.json_call
    page_headers = test_documents_project.Hub.page_headers

    def setUp(self):
        super().setUp()
        p = mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: "")
        p.start()
        self.addCleanup(p.stop)

    def get(self, what="", more=""):
        status, body = self.json_call("GET", f"/api/tidy{what}?project={self.pid}{more}")
        self.assertEqual(status, 200, body)
        return body

    def do(self, what, status=200, **data):
        got, body = self.json_call("POST", f"/api/tidy/{what}", {"projectId": self.pid, **data}, self.page_headers())
        self.assertEqual(got, status, body)
        return body

    def end(self):
        tidy_hub.JOB._thread.join(30)
        return self.get()

    def test_from_the_proposal_to_undo(self):
        self.doc("#1 Inbox.md")
        self.doc("#5 Speed.md", "Ten times faster.")
        self.use(Model())
        s = self.get()
        self.assertEqual((s["new"], s["proposal"], s["run"], s["archived"], s["running"]), (2, None, None, 0, ""))
        self.do("prepare")
        s = self.end()
        self.assertEqual(s["last"]["error"], "")
        p = self.get("/proposal")["proposal"]
        self.assertEqual(s["proposal"]["digest"], p["digest"])
        self.assertEqual({(x["part"], x["text"]) for x in p["lines"]}, {("open", "Which one?"), ("works", "#5 Speed.md Ten times faster.")})
        d = self.get("/document", "&rel=%235%20Speed.md")
        self.assertEqual([x["text"] for x in d["in"]], ["#5 Speed.md Ten times faster."])
        line = next(x["id"] for x in p["lines"] if x["part"] == "works")
        s = self.do("decide", seen=p["digest"], id=line, action="obsolete")
        s = self.do("decide", seen=s["proposal"]["digest"], id=d["in"][0]["id"], action="true")
        p = self.get("/proposal")["proposal"]
        self.assertEqual(len(p["lines"]), 2)
        s = self.do("decide", seen=p["digest"], rel="#5 Speed.md", action="keep")
        self.assertIn("changed", self.do("approve", 409, seen=p["digest"])["message"])
        s = self.do("decide", seen=s["proposal"]["digest"], rel="#5 Speed.md", action="archive")
        self.do("answer", 409, seen=s["proposal"]["digest"], n=True, text="x")
        s = self.do("answer", seen=s["proposal"]["digest"], n=0, text="This one.")
        s = self.end()
        self.assertEqual(self.get("/proposal")["proposal"]["questions"][0]["answer"], "This one.")
        self.do("approve", seen=s["proposal"]["digest"])
        s = self.end()
        self.assertEqual((s["last"]["error"], s["proposal"], s["new"]), ("", None, 0))
        self.assertEqual((s["run"]["archived"], s["run"]["skipped"], s["last"]["run"]["id"]), (2, [], s["run"]["id"]))
        self.assertFalse((self.docs / "#5 Speed.md").exists())
        self.assertEqual([r["rel"] for r in self.get("/archive", "&q=faster")["rows"]], ["#5 Speed.md"])
        back = self.do("restore", run=s["run"]["id"], rel="#5 Speed.md")
        self.assertEqual(back["path"], str(self.docs / "#5 Speed.md"))     # the open file view goes there
        self.assertTrue((self.docs / "#5 Speed.md").exists())
        self.assertIn("not in the archive", self.do("restore", 409, run=s["run"]["id"], rel="#5 Speed.md")["message"])
        self.do("undo")
        s = self.end()
        self.assertEqual((s["last"]["kind"], s["last"]["error"], s["run"], s["archived"]), ("undo", "", None, 0))
        self.assertEqual({f.name for f in self.docs.iterdir()}, {"#1 Inbox.md", "#5 Speed.md"})
        self.do("undo")
        self.assertIn("no tidy-up to undo", self.end()["last"]["error"])

    def test_undo_waits_for_the_proposal_and_discard_takes_it_away(self):
        self.doc("#1 Inbox.md")
        self.prepared()
        self.assertIn("Approve or discard", self.do("undo", 409)["message"])
        self.assertIsNone(self.do("discard")["proposal"])

    def test_the_archive_is_emptied_by_the_person_only_and_undo_goes_with_it(self):
        self.doc("#1 Inbox.md")
        self.doc("#5 Speed.md")
        model = Model()
        model.judge["#5 Speed"] = "out | detail"
        self.prepared(model)
        self.do("approve", seen=self.get()["proposal"]["digest"])
        self.assertEqual(self.end()["archived"], 2)
        self.do("empty")
        s = self.end()
        self.assertEqual((s["last"]["error"], s["last"]["emptied"], s["archived"]), ("", {"deleted": 1, "stayed": 1, "problems": []}, 1))
        self.assertTrue(s["run"]["emptied"])
        self.do("undo")
        self.assertIn("emptied", self.end()["last"]["error"])

    def test_neither_empty_nor_approve_runs_beside_another_job(self):
        self.doc("#1 Inbox.md")
        self.prepared()
        seen = self.get()["proposal"]["digest"]
        with mock.patch.object(tidy_hub, "status", return_value={"running": "answers"}):
            with self.assertRaisesRegex(tidy.Refused, "Wait until"):
                tidy_hub.act(self.project, "empty", {})
            with self.assertRaisesRegex(tidy.Refused, "being changed"):
                tidy_hub._may_approve(self.pid, seen)
        with mock.patch.object(tidy_hub, "status", return_value={"running": ""}):
            tidy_hub._may_approve(self.pid, seen)
            with mock.patch.object(tidy_hub, "_waiting", return_value=True), self.assertRaisesRegex(tidy.Refused, "being changed"):
                tidy_hub._may_approve(self.pid, seen)

    def test_an_answer_is_kept_without_its_password(self):
        self.doc("#1 Inbox.md")
        self.prepared()
        self.do("answer", seen=self.get()["proposal"]["digest"], n=0, text="The password: hunter22x")
        self.end()
        self.assertNotIn("hunter22x", json.dumps(tidy_hub.proposal(self.pid)) + tidy_hub._file(self.pid, "-answers").read_text())

    def test_the_quiet_line_and_not_now(self):
        with mock.patch.object(tidy_hub, "QUIET_FROM", 3):
            for i in range(2):
                self.doc(f"a{i}.md")
            self.assertFalse(self.get()["quiet"])
            self.doc("a2.md")
            self.assertTrue(self.get()["quiet"])
            self.assertFalse(self.do("later")["quiet"])
            self.doc("a3.md")
            self.doc("a4.md")
            self.assertFalse(self.get()["quiet"])
            self.doc("a5.md")
            self.assertTrue(self.get()["quiet"])

    def test_only_the_page_may_act(self):
        for what in ("prepare", "cancel", "decide", "answer", "discard", "approve", "undo", "restore", "later", "empty"):
            got, body = self.json_call("POST", f"/api/tidy/{what}", {"projectId": self.pid})
            self.assertEqual((got, body["error"]), (403, "page_only"), what)
        self.assertEqual(self.json_call("GET", "/api/tidy?project=proj-nope")[0], 404)
        self.assertEqual(self.json_call("POST", "/api/tidy/undo", {"projectId": "x"}, self.page_headers())[0], 404)


class ThePO(_Hub):
    """The PO hears of the questions and answers what it knows."""

    def setUp(self):
        super().setUp()
        self.doc("#1 Inbox.md")
        self.po = self.team_room()
        room = chatroom.get_room(self.po, public=False)
        room.update(projectId=self.pid, participants=room["participants"][:1])
        chatroom.update_room(room)
        dashboard._set_project_meta(self.pid, "poRoomId", self.po)
        self.typed = []
        sess = types.SimpleNamespace(alive=lambda: True)
        for p in (mock.patch.object(dashboard, "_room_is_live", lambda r: True),
                  mock.patch.object(dashboard.ptyrun, "get", lambda i: sess),
                  mock.patch.object(dashboard, "_type_input", lambda s, line: self.typed.append(line) or True)):
            p.start()
            self.addCleanup(p.stop)

    def tool(self, rid=None, **args):
        text, bad = ensemble_tools.call("ensemble_tidy_questions", args, rid or self.po, "claude", None)
        return text if bad else json.loads(text)

    def test_the_po_answers_and_the_person_has_the_last_word(self):
        self.assertEqual(self.tool()["questions"], [])
        self.prepared()
        self.assertEqual(len(self.typed), 1)
        self.assertNotIn("\n", self.typed[0])
        self.assertNotIn("Which one?", self.typed[0])
        self.assertIn("Which one?", chatroom.get_room(self.po)["messages"][-1]["text"])
        got = self.tool()
        self.assertEqual(got["questions"][0], {"n": 1, "question": "Which one?", "documents": ["Inbox"], "theySay": ["#1 Inbox.md Some words."]})
        self.assertIn("gone", self.tool(proposal="t1", answers=[{"n": 1, "answer": "This."}]))
        self.assertIn("no such question", self.tool(proposal=got["proposal"], answers=[{"n": 0, "answer": "This."}]))
        self.assertIn("list of", self.tool(proposal=got["proposal"], answers=[{"n": "1", "answer": "This."}]))
        done = self.tool(proposal=got["proposal"], answers=[{"n": 1, "answer": "This."}])
        self.assertEqual((done["questions"][0]["answer"], done["questions"][0]["answeredBy"]), ("This.", "the PO"))
        self.ended()
        tidy_hub.answer(self.pid, tidy_hub.proposal(self.pid)["digest"], {0: "That."})
        self.ended()
        self.assertIn("answered this one already", self.tool(proposal=got["proposal"], answers=[{"n": 1, "answer": "This."}]))

    def test_links_that_start_from_documents_are_words_in_the_chat(self):
        self.assertEqual(tidy_hub._unlinked("Built [#3](%233%20A.md)(P1)?\nOr\tnot"), "Built #3(P1)? Or not")

    def test_only_the_po_has_the_tool(self):
        task = self.task(1, "inprogress")
        self.assertIn("only for a project's PO", self.tool(task))

    def test_without_a_running_po_the_questions_wait_for_the_person(self):
        with mock.patch.object(dashboard, "_room_is_live", lambda r: False):
            self.prepared()
        self.assertEqual(self.typed, [])
        self.assertTrue(tidy_hub.proposal(self.pid)["questions"])


class DocumentsProject(_Hub):
    KIND = "documents"

    def test_only_files_that_agents_alone_made_may_go(self):
        history.snapshot(str(self.home), None)
        self.doc("#1 Report.md")
        self.doc("Contract.md")
        history.snapshot(str(self.home), TASK)
        made = tidy_hub.made_by_agent(self.project, str(self.home))
        self.assertTrue(made(str(self.docs / "#1 Report.md")))
        self.assertFalse(made(str(self.docs / "Contract.md")))      # no task's number: may be the person's
        self.doc("#1 Report.md", "The person's words.")
        history.snapshot(str(self.home), None)
        self.assertFalse(made(str(self.docs / "#1 Report.md")))
        self.assertFalse(made(str(self.docs / "#9 Never seen.md")))


class Proposal(_Hub):
    def setUp(self):
        super().setUp()
        self.task(1, "done")
        self.task(2, "done")
        self.task(3, "inprogress")
        for name in ("#1 Inbox.md", "#2 Inbox again.md", "#3 Inbox now.md"):
            self.doc(name)

    def test_a_code_project_asks_nobody_who_made_a_file(self):
        self.assertIsNone(tidy_hub.made_by_agent(self.project, str(self.home)))

    def test_preparing_moves_nothing_and_approving_does(self):
        snap = self.prepared()
        self.assertFalse(snap["error"])
        self.assertFalse(snap["nothing"])
        p = tidy_hub.proposal(self.pid)
        self.assertTrue((self.docs / "#1 Inbox.md").exists())
        run = tidy_hub.approve(self.project, p["digest"])
        self.assertFalse((self.docs / "#1 Inbox.md").exists())
        self.assertTrue((self.docs / "#3 Inbox now.md").exists())   # its task is open
        self.assertIn("**Contents:**", (self.home / "ROADMAP.md").read_text())
        self.assertIsNone(tidy_hub.proposal(self.pid))
        self.assertTrue(run["id"])
        tidy.undo(str(self.home), str(self.docs))
        self.assertTrue((self.docs / "#1 Inbox.md").exists())

    def test_a_first_run_says_what_it_costs(self):
        self.docs.mkdir(exist_ok=True)
        for f in self.docs.iterdir():
            f.unlink()
        self.assertEqual(tidy_hub.state(self.project)["cost"], 0)           # nothing to read
        self.doc("#1 Inbox.md", "word " * 100)
        s = tidy_hub.state(self.project)
        self.assertEqual((s["cost"], s["again"]), (1, False))
        for n in range(8):
            self.doc(f"#2{n} Long.md", "word " * 100_000)                   # 4 million characters
        self.assertIn(tidy_hub.state(self.project)["cost"], (20, 25))
        self.doc("data.csv", "1,2," * 200_000)                              # too long to be a document: not read
        self.doc("picture.png", "x" * 3_000_000)
        self.assertIn(tidy_hub.state(self.project)["cost"], (20, 25))
        for n in range(8):
            (self.docs / f"#2{n} Long.md").unlink()
        self.prepared()
        self.assertEqual(tidy_hub.state(self.project)["cost"], 0)           # it has been paid
        tidy_hub.discard(self.pid)
        s = tidy_hub.state(self.project)
        self.assertEqual((s["cost"], s["again"]), (1, True))
        self.prepared()
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        self.assertEqual(tidy_hub.state(self.project)["cost"], 0)           # later only what is new is read

    def test_a_new_agent_is_pointed_to_the_documentation(self):
        self.assertEqual(tidy_hub.start_note(self.project), "")             # none yet
        self.assertEqual(tidy_hub.start_note(None), "")
        self.prepared()
        self.assertEqual(tidy_hub.start_note(self.project), "")             # not approved yet
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        task, po = tidy_hub.start_note(self.project), tidy_hub.start_note(self.project, po=True)
        for note in (task, po):
            self.assertIn(str(self.home / "ROADMAP.md"), note)
            self.assertRegex(note, r"down to “[^”]+” \(about [\d,]+ tokens\)")
            self.assertRegex(note, r"all of it is about [\d,]+ tokens")
        self.assertIn("Do not change it", task)
        self.assertIn("never write it anew", po)
        self.assertIn(po, dashboard.made_po_first_input(self.project))
        tidy.undo(str(self.home), str(self.docs))
        self.assertEqual(tidy_hub.start_note(self.project), "")

    def test_an_archived_document_says_why_it_is_there(self):
        self.prepared()
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        row = next(r for r in tidy.archived(str(self.docs)) if not r["replaced"])
        said = dashboard.tidied_document(row["path"])
        self.assertEqual((said["projectId"], said["run"], said["rel"], said["reason"]), (self.pid, row["run"], row["rel"], row["reason"]))
        self.assertEqual((said["below"], dashboard.tidied_document(row["path"] + "/a/b.md")["below"]), ("", "a/b.md"))
        self.assertIsNone(dashboard.tidied_document(str(self.docs / "#3 Inbox now.md")))
        self.assertIsNone(dashboard.tidied_document(str(self.home / "Archive" / "other" / "x.md")))

    def test_an_approval_of_something_else_than_what_is_kept_is_refused(self):
        self.prepared()
        seen = tidy_hub.proposal(self.pid)["digest"]
        rel = next(i["rel"] for i in tidy_hub.proposal(self.pid)["items"] if i["rel"].startswith("#1"))
        now = tidy_hub.decide(self.pid, seen, "keep", rel)
        self.assertNotEqual(now["digest"], seen)
        for act in (lambda: tidy_hub.approve(self.project, seen),
                    lambda: tidy_hub.decide(self.pid, seen, "archive", rel)):
            with self.assertRaises(tidy.Refused):
                act()
        tidy_hub.approve(self.project, now["digest"])
        self.assertTrue((self.docs / "#1 Inbox.md").exists())
        self.assertFalse((self.docs / "#2 Inbox again.md").exists())

    def test_a_task_opened_again_after_the_proposal_keeps_its_document(self):
        self.prepared()
        rid = next(r["id"] for r in dashboard._task_index() if r.get("no") == 1)
        chatroom.patch_room(rid, workflow="inprogress")
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        self.assertTrue((self.docs / "#1 Inbox.md").exists())
        self.assertFalse((self.docs / "#2 Inbox again.md").exists())

    def test_discard_keeps_the_notes_so_nothing_is_read_twice(self):
        model = Model()
        self.prepared(model)
        read = len(model.of(tidy_hub.tidy_read.READER))
        self.assertGreater(read, 0)
        tidy_hub.discard(self.pid)
        self.assertIsNone(tidy_hub.proposal(self.pid))
        self.prepared(model)
        self.assertEqual(len(model.of(tidy_hub.tidy_read.READER)), read)
        self.assertIsNotNone(tidy_hub.proposal(self.pid))

    def test_the_code_is_looked_in_for_what_the_documents_name(self):
        code = self.home.parent / "code"
        (code / "docs").mkdir(parents=True)
        (code / "README.md").write_text("words")
        (code / "docs" / "a.md").write_text("words")
        with mock.patch.object(tidy_hub.tidy_check, "missing", return_value=set()) as look:
            self.use(Model())
            tidy_hub._prepare({**self.project, "path": str(code)}, lambda: False)
        self.assertEqual(look.call_args.kwargs["code"], str(code))
        self.assertEqual([x["rel"] for x in tidy_hub._more({"path": str(code)}, str(self.home))], ["README.md", "docs/a.md"])

    def test_one_at_a_time_for_a_project(self):
        go = threading.Event()
        inner = Model()

        def slow(*a):
            go.wait(20)
            return inner(*a)
        self.use(slow)
        self.assertTrue(tidy_hub.prepare(self.project))
        self.assertEqual(tidy_hub.status(self.pid)["running"], "prepare")
        self.assertEqual((tidy_hub.status("proj-other")["running"], tidy_hub.status("proj-other")["busy"]), ("", True))
        self.assertFalse(tidy_hub.prepare(self.project))
        go.set()
        self.ended()
        self.assertIsNone(tidy_hub.status("proj-other")["last"])

    def test_an_answer_is_written_into_its_text_and_remembered(self):
        self.prepared()
        p = tidy_hub.proposal(self.pid)
        n = 0
        model = Model()
        self.use(model)
        q = tidy_hub.answer(self.pid, p["digest"], {n: "It is one list."}, by="the PO")
        self.assertEqual(q["questions"][n]["state"], "waits")
        with self.assertRaises(tidy.Refused):
            tidy_hub.approve(self.project, q["digest"])     # its text is being written
        self.ended()
        q = tidy_hub.proposal(self.pid)
        self.assertEqual((q["questions"][n]["answer"], q["questions"][n]["by"], q["questions"][n]["state"]),
                         ("It is one list.", "the PO", "written"))
        self.assertIn("THE ANSWER (the project PO, an agent)", model.calls[-1][1])
        self.assertIn("- It is one list.", q["writes"][0]["text"])
        self.assertIn(("answered by the PO"), [d["label"] for d in tidy_hub.decisions(self.project)])
        self.assertEqual([d["id"] for d in tidy_hub.decisions(self.project)], ["A1"])       # an agent's, not the person's
        q = tidy_hub.answer(self.pid, q["digest"], {n: "Two lists."})      # the person's word wins
        self.ended()
        with self.assertRaises(tidy.Refused):
            tidy_hub.answer(self.pid, tidy_hub.proposal(self.pid)["digest"], {n: "One."}, by="the PO")
        self.assertEqual([d["text"].rpartition("-> ")[2] for d in tidy_hub.decisions(self.project)], ["Two lists."])
        text = tidy_hub.proposal(self.pid)["writes"][0]["text"]
        self.assertIn("- Two lists.", text)
        self.assertNotIn("It is one list.", text)
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])

    def test_the_persons_answer_outlives_a_discarded_proposal(self):
        self.prepared()
        tidy_hub.answer(self.pid, tidy_hub.proposal(self.pid)["digest"], {0: "This one."})
        self.ended()
        tidy_hub.discard(self.pid)
        self.prepared()
        p = tidy_hub.proposal(self.pid)
        self.assertNotIn("answer", p["questions"][0])
        with self.assertRaisesRegex(tidy.Refused, "answered this one already"):
            tidy_hub.answer(self.pid, p["digest"], {0: "The other."}, by="the PO")
        self.assertEqual([(d["id"], d["text"]) for d in tidy_hub.decisions(self.project)], [("C1", "Which one? -> This one.")])

    def test_a_question_asked_while_the_approval_waits_is_seen(self):
        f, real, n = self.docs / "#1 Inbox.md", tidy_hub.held, []

        def held(project):
            n.append(1)
            return real(project) | ({str(f): tidy_hub.CARD_HOLDS} if len(n) > 1 else {})
        self.prepared()
        with mock.patch.object(tidy_hub, "held", held):
            tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        self.assertTrue(f.exists())

    def test_an_answer_that_cannot_be_written_does_not_block_the_approval(self):
        self.prepared()
        p = tidy_hub.proposal(self.pid)
        self.use(lambda *a: {"text": "", "tokens": 0, "costUsd": 0, "error": "limit reached"})
        tidy_hub.answer(self.pid, p["digest"], {0: "This one."})
        self.ended()
        q = tidy_hub.proposal(self.pid)
        self.assertEqual(q["questions"][0]["state"], "failed")
        tidy_hub.approve(self.project, q["digest"])

    def test_the_archive_is_found_by_title_and_by_words(self):
        self.doc("#2 Tints.md", "The accent is a dark teal, for contrast.")
        self.prepared()
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        find = lambda q: [r["rel"] for r in tidy_find.search(str(self.docs), q)]    # noqa: E731
        self.assertEqual(len(find("")), 3)
        self.assertEqual(find("tints"), ["#2 Tints.md"])
        self.assertEqual(find("TEAL contrast"), ["#2 Tints.md"])
        self.assertEqual(find("teal missing"), [])
        self.assertIn("dark teal", tidy_find.search(str(self.docs), "teal")[0]["found"])

    def test_when_the_model_does_not_answer_there_is_a_reason_and_no_proposal(self):
        snap = self.prepared(lambda *a: {"text": "", "tokens": 0, "costUsd": 0, "error": "limit reached"})
        self.assertTrue(snap["error"])
        self.assertIsNone(tidy_hub.proposal(self.pid))

    def test_the_state_of_another_place_is_never_read(self):
        with self.assertRaises(ValueError):
            tidy_hub.proposal("../rooms")


if __name__ == "__main__":
    unittest.main()

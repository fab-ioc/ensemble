"""P552: a task says in its own chat what it plans, does now and does next —
ensemble_report kind progress, where the hub keeps it, who is told to write
it, and that it wakes nobody and asks nothing."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import attention
import chatroom
import dashboard
import ensemble_tools
import lost_sessions
import points
import quiet_reports
import reader_nudge
import stall
import task_brief
from tests.test_task_brief import _Rooms

STEP = {"kind": "progress", "text": "The list is built.", "now": "Running the tests, about 5 minutes.",
        "next": "Ask for a review."}


class _Progress(_Rooms):
    def report(self, project="p1", ident="claude", **args) -> dict:
        ctx = {**self.ctx(ident), "projectId": project}
        return ensemble_tools._report(ctx, args, self.handler)


class Stored(_Progress):
    def test_the_row_and_the_room_carry_plan_now_and_next(self):
        self.report(kind="progress", plan=["1. Read the code", "- Build the list", "  "],
                    now="Reading the code.", next="Building the list.")
        self.report(**STEP)
        note = chatroom.get_room(self.rid)["stateNote"]         # what /api/room sends
        self.assertEqual(note["plan"], ["Read the code", "Build the list"])
        self.assertEqual((note["done"], note["now"], note["next"]),
                         (STEP["text"], STEP["now"], STEP["next"]))
        self.assertLessEqual(note["planAt"], note["stepAt"])
        self.assertEqual(note["by"], "claude")
        row = task_brief.row_brief(self.room(), cold=True)["state"]     # what /api/sessions sends
        self.assertEqual(row, note)
        self.assertTrue(row["text"].startswith("Now: Running the tests"))

    def test_it_survives_a_restart(self):
        self.report(**STEP, plan=["Build the list"])
        before = self.room()["stateNote"]
        out = subprocess.run(
            [sys.executable, "-c", "import sys,json,pathlib,chatroom\n"
             "chatroom.ROOMS_DIR=pathlib.Path(sys.argv[1])\n"
             "r=chatroom.get_room(sys.argv[2])\n"
             "print(json.dumps([r['stateNote'],r['messages'][-1]['reportKind']]))",
             str(chatroom.ROOMS_DIR), self.rid], capture_output=True, text=True, check=True,
            cwd=dashboard.Path(dashboard.__file__).parent)
        self.assertEqual(json.loads(out.stdout), [before, "progress"])

    def test_a_step_left_out_is_gone_and_the_plan_stays(self):
        self.report(kind="progress", plan=["Build"], now="A", next="B")
        self.report(kind="progress", now="C")
        note = self.room()["stateNote"]
        self.assertEqual((note["plan"], note["now"]), (["Build"], "C"))
        self.assertNotIn("next", note)

    def test_finishing_ends_the_step(self):
        self.report(**STEP, plan=["Build"])
        self.report(kind="completed", text="done")
        note = self.room()["stateNote"]
        self.assertEqual(set(note), {"plan", "planAt"})
        self.assertEqual(task_brief.row_brief(self.room(), cold=True)["state"]["text"], "")

    def test_finishing_keeps_a_state_the_owner_wrote_after_the_step(self):
        self.report(**STEP)
        self.report(kind="update", text="half", state="Half way.")
        self.assertEqual(self.room()["stateNote"]["now"], STEP["now"])
        self.report(kind="completed", text="done")
        self.assertEqual(self.room()["stateNote"]["text"], "Half way.")
        self.assertNotIn("now", self.room()["stateNote"])

    def test_a_state_given_with_a_step_outlasts_it(self):
        self.report(**STEP, state="Half way.")
        self.assertEqual(self.room()["stateNote"]["now"], STEP["now"])
        self.report(kind="completed", text="done")
        self.assertEqual(self.room()["stateNote"]["text"], "Half way.")

    def test_a_long_plan_is_cut_and_said_so(self):
        res = self.report(kind="progress", plan=[f"step {i}" for i in range(9)])
        self.assertEqual(len(self.room()["stateNote"]["plan"]), task_brief.PLAN_LINES_MAX)
        self.assertIn("cut", res)

    def test_nothing_said_wrong_shape_and_a_reviewer_are_refused(self):
        for args in ({}, {"plan": 3}, {"now": ["x"]}, {"text": " "}):
            with self.subTest(args=args), self.assertRaises(ensemble_tools.ToolError):
                self.report(kind="progress", **args)
        with mock.patch.object(chatroom, "participant", return_value={"role": "reviewer"}), \
                self.assertRaises(ensemble_tools.ToolError):
            self.report(**STEP)
        self.assertEqual(self.room()["messages"], [])


class Quiet(_Progress):
    """With a PO, and with none: the task's own chat and nobody else."""

    def test_nobody_is_told_and_nothing_is_asked(self):
        for project, po in (("p1", self.po_rid), ("", None)):
            with self.subTest(project=project or "none"):
                n = len(self.room()["messages"])
                res = self.report(project, **STEP, plan=["Build the list"])
                self.assertTrue(res["ok"])
                room = self.room()
                self.assertEqual(len(room["messages"]), n + 1)
                text = room["messages"][-1]["text"]
                for words in ("1. Build the list", STEP["text"], "**Now:** " + STEP["now"],
                              "**Next:** " + STEP["next"]):
                    self.assertIn(words, text)
                self.assertNotIn("asks", room["messages"][-1])
                # The PO: no wake, no message, no line held for its next one.
                self.assertEqual(self.handler.reports, [])
                self.assertEqual(self.room(self.po_rid)["messages"], [])
                self.assertEqual(quiet_reports.pending(self.po_rid), [])
                # No ask, no "ready for your check", no point, no unread dot.
                self.assertIsNone(attention._open_to_human(room, room["messages"], po))
                self.assertIsNone(attention._report_to_check(room, room["messages"], po))
                self.assertFalse(room.get("lastReport"))
                self.assertFalse(room.get("points"))
                self.assertNotEqual(room["status"], "waiting_human")
                self.assertEqual(dashboard._news_in_messages(room), 0.0)

    def asked(self):
        room = self.room()
        return attention._open_to_human(room, room["messages"])

    def test_an_open_question_stays_open(self):
        self.report("", kind="question", text="Red or blue?")
        asked = self.asked()
        self.assertEqual(asked["kind"], "question")
        self.report("", **STEP)
        self.assertEqual(self.asked(), asked)
        self.assertEqual(self.room()["lastReport"]["kind"], "question")


class LastWord(unittest.TestCase):
    """Who spoke last is asked by the stalled and silent alarms, the "waiting
    on your reply" row and the briefs: a progress line is not an answer."""

    PROGRESS = {"id": "p", "from": "claude", "to": "user", "ts": 300.0, "kind": "report",
                "reportKind": "progress", "text": "**Now:** running tests", "rang": []}

    def room(self, *messages, mode="collab", **more):
        return {"id": "room-1", "title": "T", "mode": mode, "status": "active", "createdAt": 100.0,
                "participants": [{"identity": "claude", "kind": "agent", "role": "engineer"},
                                 {"identity": "claude-2", "kind": "agent", "role": "reviewer"}][:1 if mode == "solo" else 2],
                "messages": list(messages), **more}

    def said(self, who, to, text, ts=250.0, rang=()):
        return {"id": f"m{ts}", "from": who, "to": to, "ts": ts, "text": text, "rang": list(rang)}

    def summary(self, room):
        return attention._summarize(room, po="", is_po=False)

    def test_an_owner_that_wrote_progress_and_hangs_still_owes(self):
        asked = self.said("user", "claude", "Do it in blue", rang=["claude"])
        resumed = self.room(mode="solo")
        resumed["participants"][0]["resumedAt"] = 200.0
        for name, room, owes in (("launch", self.room(), (100.0, "launch")),
                                 ("resumed", resumed, (200.0, "message")),
                                 ("asked", self.room(asked), (250.0, "message"))):
            with self.subTest(name):
                room["messages"].append(self.PROGRESS)
                self.assertEqual(attention._owed_since(self.summary(room), "claude"), owes)
                self.assertTrue(stall.silent_owner_owes({**room, "owners": ["claude"]}, "claude"))

    def test_a_question_set_aside_stays_so_and_is_the_one_quoted(self):
        ask = self.said("claude", "user", "Red or blue?")
        view = self.summary(self.room(ask, self.PROGRESS, status="waiting_human"))
        self.assertEqual(attention._room_level(view, ["claude"])[2]["quote"], "Red or blue?")
        with mock.patch.object(attention, "set_aside", side_effect=lambda room, ts: ts <= 260.0):
            self.assertIsNone(attention._room_level(view, ["claude"]))

    def test_a_hand_off_is_still_the_last_word(self):
        room = self.room(self.said("claude", "claude-2", "Please check", rang=["claude-2"]), self.PROGRESS)
        self.assertEqual(stall._last_message(room)["rang"], ["claude-2"])

    def test_a_lost_conversation_is_told_what_was_said(self):
        room = self.room(self.PROGRESS, mode="solo")
        turns = [{"role": "user", "text": "Please use blue"}, {"role": "assistant", "text": "Blue it is"}]
        with mock.patch.object(dashboard, "read_session_turns", return_value=turns):
            out = lost_sessions.chat_lines(room, room["participants"][0], "sid")
        self.assertIn("Please use blue", out)
        self.assertIn("Blue it is", out)
        with mock.patch.object(dashboard, "read_session_turns", return_value=[]):
            self.assertIn("running tests", lost_sessions.chat_lines(room, room["participants"][0], "sid"))

    def test_the_reviewer_and_the_row_get_what_was_said(self):
        ask = self.said("claude", "claude-2", "Review it", ts=400.0)
        room = self.room(self.said("user", "claude", "Do it in blue"),
                         *[{**self.PROGRESS, "id": f"p{i}"} for i in range(8)], ask)
        brief = dashboard.review_brief(room, room["participants"][1], ask, 1, {}, "")
        self.assertIn("Do it in blue", brief)
        self.assertNotIn(self.PROGRESS["text"], brief)
        facts = dashboard._message_facts(self.room(self.PROGRESS, mode="solo"))
        self.assertEqual((facts["first"], facts["last"]), ("", ""))
        done = self.said("claude", "user", "It is blue", ts=200.0)
        facts = dashboard._message_facts(self.room(done, self.PROGRESS))
        self.assertEqual((facts["last"], facts["lastAgent"]), ("It is blue", "It is blue"))

    def test_what_the_person_said_before_it_is_still_taken_in_as_a_point(self):
        task = self.said("user", "claude", "Build the list", ts=150.0)
        asked = self.said("user", "claude", "Do it in blue")
        for name, messages, texts in (("asked", (task, asked, self.PROGRESS), ["Do it in blue"]),
                                      ("progress first", (self.PROGRESS, asked), ["Do it in blue"]),
                                      ("only the task", (task, self.PROGRESS), [])):
            with self.subTest(name):
                led = points._empty("room-1")
                self.assertEqual(points._adopt(led, self.room(*messages)), bool(texts))
                self.assertEqual([p["text"] for p in led["points"]], texts)


class Told(unittest.TestCase):
    """Every owner gets the instruction and the tool, in a project or in none."""

    def room(self, project="", mode="solo"):
        return {"id": "room-1", "projectId": project, "mode": mode}

    def test_owners_are_told_and_reviewers_and_pos_are_not(self):
        with mock.patch.object(dashboard, "load_projects", return_value=[{"id": "p", "poRoomId": "room-po"}]):
            for project in ("p", ""):
                for role in ("", "engineer"):
                    self.assertEqual(dashboard.progress_briefing(self.room(project), {"role": role}),
                                     dashboard.PROGRESS_NOTE)
                self.assertEqual(dashboard.progress_briefing(self.room(project), {"role": "reviewer"}), "")
            self.assertEqual(dashboard.progress_briefing({"id": "room-po"}, {"role": ""}), "")

    def test_nothing_tells_an_owner_to_stay_silent(self):
        for text in (dashboard.SOLO_REPORT_NOTE, *dashboard.RESUME_NOTES,
                     dashboard.collab_briefing("claude", "engineer", [], "T")):
            self.assertNotIn("No progress narration", text)
        for note in dashboard.RESUME_NOTES:
            self.assertIn(dashboard.PROGRESS_NOTE, note)

    def test_the_tool_is_there_for_both(self):
        for project in ("p", ""):
            ctx = {"room": self.room(project), "identity": "claude", "part": {"role": ""}, "projectId": project}
            self.assertIn("ensemble_report", ensemble_tools.COMMON_TOOL_NAMES, ctx)
        tool = next(t for t in ensemble_tools.COMMON_TOOLS if t["name"] == "ensemble_report")
        props = tool["inputSchema"]["properties"]
        self.assertIn("progress", props["kind"]["enum"])
        self.assertLessEqual({"plan", "now", "next"}, set(props))
        self.assertEqual(tool["inputSchema"]["required"], ["kind"])


class Reminder(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.now = d.name, time.time()

    def call(self, minutes, tool="Bash", env=None, event="PostToolUse"):
        with mock.patch.object(reader_nudge.time, "time", return_value=self.now + minutes * 60):
            out = reader_nudge.handle(
                {"hook_event_name": event, "session_id": "s", "tool_name": tool,
                 "tool_input": {"command": "make"}}, self.dir,
                environ={reader_nudge.PROGRESS_ENV: "1"} if env is None else env)
        return out and out["hookSpecificOutput"]["additionalContext"]

    def test_once_after_ten_silent_minutes(self):
        self.assertIsNone(self.call(0))
        self.assertIsNone(self.call(9))
        self.assertEqual(self.call(11), reader_nudge.PROGRESS_LINE)
        self.assertIsNone(self.call(40))

    def test_not_after_a_report(self):
        self.call(0)
        self.call(2, "mcp__ensemble__ensemble_report")
        self.assertIsNone(self.call(30))

    def test_idle_time_does_not_count(self):
        self.call(0)
        self.call(60, event="UserPromptSubmit")
        self.assertIsNone(self.call(61))
        self.assertIsNotNone(self.call(72))

    def test_silent_for_who_does_not_write_progress(self):
        self.call(0, env={reader_nudge.ENV: "1"})
        self.assertIsNone(self.call(30, env={reader_nudge.ENV: "1"}))


if __name__ == "__main__":
    unittest.main()

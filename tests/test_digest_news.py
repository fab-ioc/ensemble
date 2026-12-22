"""The PO's progress digest is sent only for news (digest.diff / digest.check):
a report alone, or "waiting for you" flapping, sends nothing — and since #147
only news that needs the PO rings (a problem, a first wait for the CEO); quiet
news (commits, moves, statuses, merges) waits for the next digest that does."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import chatroom
import dashboard  # noqa: F401  (binds digest to the dashboard module)
import digest

PROJECT = {"id": "p1", "name": "Motors", "poRoomId": "room-po"}


def _task(**kw) -> dict:
    t = {"id": "room-4", "label": "#4", "title": "Motor spec", "status": "running",
         "column": "inprogress", "attention": "", "attentionReason": "", "idleSeconds": 30,
         "branch": "sess/motor", "base": "main", "commits": 1, "merged": False,
         "sha": "abc1234567", "lastCommit": "Draft (1 hour ago)", "head": "abc1234",
         "report": 0.0, "reportKind": "", "reportText": ""}
    t.update(kw)
    return t


class _Checks(unittest.TestCase):
    """Runs digest.check against a task whose facts the test sets, with the
    baseline kept in memory and every digest recorded instead of delivered."""

    def setUp(self):
        self.store: dict = {}
        self.sent: list = []
        self.task = _task()
        self.po_running = True
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        old_rooms = chatroom.ROOMS_DIR
        chatroom.ROOMS_DIR = Path(self.temp.name) / "rooms"
        self.addCleanup(setattr, chatroom, "ROOMS_DIR", old_rooms)
        self.room = chatroom.create_room(
            "Motor spec", [{"identity": "claude", "agent": "claude", "role": "engineer"}])["id"]
        patches = [
            mock.patch.object(digest, "_load_baselines", side_effect=lambda: self.store),
            mock.patch.object(digest, "_save_baseline",
                              side_effect=lambda pid, e: self.store.__setitem__(pid, e)),
            mock.patch.object(digest, "gather", side_effect=lambda p: [dict(self.task)]),
            mock.patch.object(digest, "_settle_merges", return_value=[]),
            mock.patch.object(digest, "_po_target", side_effect=lambda p: (
                ({"id": "room-po"}, "claude", "") if self.po_running
                else (None, "claude", "the PO is not running"))),
            mock.patch.object(digest, "write_up", side_effect=lambda facts: (facts, "plain")),
            mock.patch.object(digest, "_deliver", side_effect=self.deliver),
            mock.patch.object(digest, "_log"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.check()                        # the first check records the baseline
        self.assertEqual(self.sent, [])

    def deliver(self, project, room, ident, text, how, changes):
        self.sent.append({"text": text, "changes": changes})
        return True

    def check(self, force: bool = False, **facts) -> bool:
        """Set the task's facts, run a check; True when a digest went out."""
        self.task.update(facts)
        n = len(self.sent)
        self.last = digest.check(PROJECT, force=force)
        return len(self.sent) > n

    def report(self, kind: str, text: str) -> None:
        """The task reports, as ensemble_report records it; the facts take its
        report the way digest._task_facts reads it."""
        time.sleep(0.002)                   # reports are told apart by their time
        chatroom.record_report(self.room, "claude", kind, text)
        rep = chatroom.last_real_report(chatroom.get_room(self.room, public=False))
        self.task.update(report=float(rep.get("ts") or 0), reportKind=rep.get("kind", ""),
                         reportText=rep.get("text", ""))

    def last_what(self) -> list:
        return self.sent[-1]["changes"][0]["what"]


class ReportsAreNotTriggers(_Checks):
    def test_a_report_alone_sends_nothing(self):
        self.assertFalse(self.check(report=100.0, reportKind="question", reportText="Which motor?"))
        self.assertFalse(self.check(report=200.0, reportKind="update", reportText="Still on it"))
        self.assertFalse(self.check(report=300.0, reportKind="completed", reportText="Done"))

    def test_a_report_is_context_when_a_digest_goes_out_for_another_reason(self):
        self.check(report=100.0, reportKind="completed", reportText="Spec written.")
        self.assertFalse(self.check(column="inreview"))      # quiet: pending
        self.assertTrue(self.check(attention="waiting_for_you"))
        change = self.sent[-1]["changes"][0]
        self.assertIn("moved inprogress → inreview", change["what"])
        self.assertIn("reported completed", change["what"])
        self.assertTrue(change["finished"])
        self.assertIn("report (completed): Spec written.", self.sent[-1]["text"])
        # Told once: the next digest does not repeat it.
        self.assertTrue(self.check(attention="blocked", head="def5678"))
        self.assertIn("new commits", self.last_what())
        self.assertNotIn("reported completed", self.last_what())
        self.assertNotIn("report (completed)", self.sent[-1]["text"])

    def test_an_update_report_is_never_mentioned(self):
        self.report("update", "Handed to a fresh session")
        self.assertFalse(self.check())
        self.assertTrue(self.check(head="def5678", attention="stalled"))
        self.assertEqual(self.last_what(), ["attention none → stalled", "new commits"])
        self.assertNotIn("Handed to a fresh session", self.sent[-1]["text"])

    def test_an_update_does_not_replace_the_last_real_report(self):
        self.report("question", "Which motor?")
        self.report("update", "Working again")
        room = chatroom.get_room(self.room, public=False)
        self.assertEqual(room["lastReport"]["kind"], "update")
        self.assertEqual(chatroom.last_real_report(room)["text"], "Which motor?")
        # A task that reported before lastRealReport was kept: its last report
        # counts unless it is an update.
        del room["lastRealReport"]
        self.assertEqual(chatroom.last_real_report(room), {})
        self.assertEqual(chatroom.last_real_report({"lastReport": {"kind": "question"}}),
                         {"kind": "question"})


class WaitingForYou(_Checks):
    def test_flapping_sends_nothing_after_the_first_time(self):
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertEqual(self.last_what(), ["attention none → waiting_for_you"])
        for _ in range(4):
            # The hub typed into it (a doorbell, the rotation ask): it takes a
            # turn and is waiting again.
            self.assertFalse(self.check(attention=""))
            self.assertFalse(self.check(attention="waiting_for_you"))
        self.assertEqual(len(self.sent), 1)

    def test_a_new_report_followed_by_waiting_sends_once(self):
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(report=100.0, reportKind="question", reportText="Which motor?"))
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertIn("reported question", self.last_what())
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(attention="waiting_for_you"))
        self.assertEqual(len(self.sent), 2)

    def test_an_update_report_does_not_make_waiting_news_again(self):
        self.report("question", "Which motor?")
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertFalse(self.check(attention=""))
        self.report("update", "Rotated")
        self.assertFalse(self.check())
        self.assertFalse(self.check(attention="waiting_for_you"))
        self.assertEqual(len(self.sent), 1)

    def test_a_question_survives_an_update_while_the_po_is_down(self):
        # Already told as waiting; a new question is pending while the PO is
        # not running; the agent then reports an update. The question is still
        # delivered, with its text, once the PO is back.
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.po_running = False
        self.report("question", "Which motor?")
        self.assertFalse(self.check())
        self.report("update", "Working on the other part meanwhile")
        self.assertFalse(self.check(attention=""))
        self.po_running = True
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertIn("reported question", self.last_what())
        self.assertIn("report (question): Which motor?", self.sent[-1]["text"])
        self.assertNotIn("Working on the other part", self.sent[-1]["text"])

    def test_a_completion_survives_an_update_as_context(self):
        self.po_running = False
        self.report("completed", "Spec written.")
        self.report("update", "Tidying up")
        self.assertFalse(self.check(column="inreview"))
        self.po_running = True
        self.assertFalse(self.check())                       # quiet news only
        self.assertTrue(self.check(attention="stalled"))
        change = self.sent[-1]["changes"][0]
        self.assertIn("moved inprogress → inreview", change["what"])
        self.assertIn("reported completed", change["what"])
        self.assertTrue(change["finished"])
        self.assertIn("report (completed): Spec written.", self.sent[-1]["text"])

    def test_waiting_is_news_again_after_a_commit_or_a_move(self):
        self.check(attention="waiting_for_you")
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(head="def5678"))         # quiet on its own
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertEqual(self.last_what(), ["attention waiting_for_you again", "new commits"])
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(column="inreview"))
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertIn("moved inprogress → inreview", self.last_what())
        self.assertEqual(len(self.sent), 3)

    def test_waiting_while_a_digest_goes_out_is_told(self):
        # Waiting at the moment a commit is digested: that digest told it.
        self.assertTrue(self.check(head="def5678", attention="waiting_for_you"))
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(attention="waiting_for_you"))


class Problems(_Checks):
    def test_blocked_then_over_then_not_repeated(self):
        self.assertTrue(self.check(attention="blocked"))
        self.assertEqual(self.last_what(), ["attention none → blocked"])
        self.assertFalse(self.check(attention="blocked"))
        self.assertFalse(self.check(attention="blocked"))
        # Over: quiet (the PO made that happen, or the next digest says so).
        self.assertFalse(self.check(attention=""))
        self.assertIn("1 quiet change(s)", self.last["result"])
        self.assertFalse(self.check(attention=""))
        self.assertIn("1 quiet change(s)", self.last["result"])
        # Blocked again: news again, even though the end was never sent.
        self.assertTrue(self.check(attention="blocked"))
        self.assertEqual(self.last_what(), ["attention blocked again"])
        self.assertFalse(self.check(attention="blocked"))
        self.assertEqual(len(self.sent), 2)

    def test_a_problem_that_is_over_rides_the_next_digest(self):
        self.check(attention="stalled")
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(head="def5678"))
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertEqual(self.last_what(),
                         ["attention stalled → waiting_for_you", "new commits"])
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(attention="waiting_for_you"))

    def test_a_stall_coming_back_is_news(self):
        self.assertTrue(self.check(attention="stalled"))
        self.assertFalse(self.check(attention=""))
        self.assertTrue(self.check(attention="stalled"))
        self.assertEqual(self.last_what(), ["attention stalled again"])
        self.assertFalse(self.check(attention=""))
        self.assertTrue(self.check(attention="agent_gone"))
        self.assertEqual(self.last_what(), ["attention stalled → agent_gone"])

    def test_every_problem_rings(self):
        for problem in ("blocked", "agent_gone", "stalled"):
            with self.subTest(problem=problem):
                self.assertTrue(self.check(attention=problem))
                self.assertTrue(self.sent[-1]["changes"][0]["wakes"])
                self.assertFalse(self.check(attention=""))

    def test_a_problem_that_turns_into_waiting_is_over(self):
        self.check(attention="stalled")
        self.assertTrue(self.check(attention="waiting_for_you"))
        self.assertEqual(self.last_what(), ["attention stalled → waiting_for_you"])
        self.assertFalse(self.check(attention=""))
        self.assertFalse(self.check(attention="waiting_for_you"))

    def test_one_problem_turning_into_another_is_news(self):
        self.check(attention="stalled")
        self.assertTrue(self.check(attention="agent_gone"))
        self.assertEqual(self.last_what(), ["attention stalled → agent_gone"])


class QuietNews(_Checks):
    def test_commits_moves_and_status_wait_for_a_ringing_digest(self):
        self.assertFalse(self.check(head="def5678"))
        self.assertEqual(self.last["result"],
                         "1 quiet change(s) — nothing that needs the PO, kept for the next digest")
        self.assertEqual(self.last["pending"], 1)
        self.assertFalse(self.check(column="inreview"))
        self.assertFalse(self.check(status="stopped"))
        self.assertFalse(self.check())
        self.assertEqual(self.last["pending"], 1)
        self.assertTrue(self.check(attention="blocked"))
        self.assertEqual(self.last_what(), ["status running → stopped", "moved inprogress → inreview",
                                            "attention none → blocked", "new commits"])
        self.assertEqual(self.last["pending"], 0)
        self.assertFalse(self.check())
        self.assertEqual(self.last["result"], "nothing new — skipped, PO not woken")

    def test_a_merge_is_quiet(self):
        self.assertFalse(self.check(merged=True, column="done"))
        self.assertIn("quiet", self.last["result"])

    def test_check_now_sends_quiet_news(self):
        self.assertFalse(self.check(head="def5678"))
        self.assertTrue(self.check(force=True))
        self.assertEqual(self.last_what(), ["new commits"])
        self.assertFalse(self.sent[-1]["changes"][0]["wakes"])
        self.assertFalse(self.check())
        self.assertEqual(self.last["result"], "nothing new — skipped, PO not woken")

    def test_a_new_task_is_quiet(self):
        self.store["p1"]["tasks"] = {}
        self.assertFalse(self.check())
        self.assertIn("1 quiet change(s)", self.last["result"])
        self.assertTrue(self.check(attention="blocked"))
        self.assertEqual(self.last_what(), ["new task"])

    def test_nothing_new_is_logged_as_such(self):
        out = digest.check(PROJECT)
        self.assertEqual(out["result"], "nothing new — skipped, PO not woken")


class OldBaselines(unittest.TestCase):
    """A baseline written before toldAttention / toldWaiting were kept."""

    def test_an_old_waiting_baseline_does_not_retell_waiting(self):
        old = {"status": "running", "column": "inprogress", "attention": "waiting_for_you",
               "report": 100.0, "head": "abc1234", "title": "Motor spec", "merged": False}
        t = _task(attention="waiting_for_you", report=100.0, reportKind="question")
        self.assertEqual(digest.diff({"room-4": old}, [t]), [])
        t2 = _task(attention="waiting_for_you", report=100.0, reportKind="question")
        self.assertEqual(digest.diff({"room-4": dict(old, attention="")}, [t2])[0]["what"],
                         ["attention none → waiting_for_you"])

    def test_an_old_blocked_baseline_does_not_retell_blocked(self):
        old = {"status": "running", "column": "inprogress", "attention": "blocked",
               "report": 0, "head": "abc1234", "title": "Motor spec", "merged": False}
        self.assertEqual(digest.diff({"room-4": old}, [_task(attention="blocked")]), [])


class MergeAndHubStart(unittest.TestCase):
    def facts(self, merged_at, report="", in_hub=True, hub_repo=True):
        t = _task(merged=True, mergedAt=merged_at, commits=0,
                  report=10, reportKind="completed", reportText=report)
        with mock.patch.object(digest, "_STARTED", 200), \
                mock.patch.object(digest, "hub_repo", return_value=hub_repo), \
                mock.patch.object(digest, "in_running_hub", return_value=in_hub):
            return digest.plain_facts(PROJECT, [t],
                                      [{"id": t["id"], "label": t["label"],
                                        "title": t["title"], "what": ["its work merged into main"],
                                        "finished": True}], 0)

    def test_work_in_the_running_hubs_code_is_live(self):
        facts = self.facts(100, "Needs a hub restart")
        self.assertIn("the code the running hub was started from has it, so the work is live", facts)
        self.assertNotIn("Needs a hub restart", facts)
        self.assertNotIn("restart is needed", facts)

    def test_work_not_in_the_running_hubs_code_is_not_live(self):
        # The hub started after the merge (11-18), but from its own folder.
        facts = self.facts(100, in_hub=False)
        self.assertIn("merged, not in the running hub", facts)
        self.assertNotIn("so the work is live", facts)

    def test_unknown_hub_code_is_never_called_live(self):
        facts = self.facts(100, in_hub=None)
        self.assertIn("not known to be in the running hub", facts)
        self.assertNotIn("so the work is live", facts)

    def test_another_projects_merge_keeps_the_hub_start_wording(self):
        # P439: trading or documents projects are not the hub's code; their
        # merged work is told against the hub's start, as before.
        facts = self.facts(100, in_hub=False, hub_repo=False)
        self.assertIn("this hub process started after the merge, so the work is live", facts)
        self.assertNotIn("running hub", facts)
        facts = self.facts(300, in_hub=False, hub_repo=False)
        self.assertIn("merge is newer than this hub process, so a restart is needed", facts)
        self.assertNotIn("running hub", facts)

    def test_git_merge_supersedes_old_not_merged_report(self):
        facts = self.facts(100, "Commits are on main. Not merged. UI ready.")
        self.assertIn("work merged into main", facts)
        self.assertNotIn("Not merged", facts)
        self.assertIn("report (completed): Commits are on main. UI ready.", facts)
        self.assertNotIn("please confirm", facts)

    def test_report_keeps_content_around_obsolete_restart_sentence(self):
        facts = self.facts(100, "Feature works. Needs a hub restart. Tests passed.")
        self.assertIn("report (completed): Feature works. Tests passed.", facts)
        self.assertNotIn("Needs a hub restart", facts)

    def test_unknown_merge_time_is_not_recorded_as_a_new_merge(self):
        # A branch can predate the hub but have no usable base reflog. The
        # first check must not invent a post-start merge time from the clock.
        task = _task(merged=True, commits=0, column="done")
        room = {"id": task["id"], "cwd": "repo", "workflowAt": 50}
        with (mock.patch.object(digest._d.chatroom, "get_room", return_value=room),
              mock.patch.object(digest._d.chatroom, "patch_room", return_value={}) as patch,
              mock.patch.object(digest, "_merged_at", return_value=0),
              mock.patch.object(digest.time, "time", return_value=300)):
            digest._settle_merges([task])
        self.assertEqual(patch.call_args.kwargs["mergedAt"], 0)

    def test_first_check_after_merge_reads_base_reflog(self):
        room = {"id": "room-4", "cwd": "repo"}  # no mergedHead yet
        git = {"merged": True, "sha": "abc1234567", "base": "main",
               "branch": "sess/motor", "commits": 0, "head": "abc1234"}
        report = {"kind": "completed", "ts": 10,
                  "text": "Summary. " + "x" * 260 + ". Needs a hub restart. Useful detail."}
        with (mock.patch.object(digest, "_git_facts", return_value=git),
              mock.patch.object(digest, "_merged_at", return_value=100) as merged_at,
              mock.patch.object(digest._d.chatroom, "last_real_report", return_value=report),
              mock.patch.object(digest._d.attention, "open_ask", return_value={}),
              mock.patch.object(digest._d.ensemble_tools, "_title", return_value="Motor spec"),
              mock.patch.object(digest._d.ensemble_tools, "_status", return_value="stopped"),
              mock.patch.object(digest._d, "workflow_of", return_value="done"),
              mock.patch.object(digest._d, "task_label", return_value="#4"),
              mock.patch.object(digest, "_idle_seconds", return_value=0)):
            facts = digest._task_facts(room, {}, {}, 200)
        self.assertEqual(facts["mergedAt"], 100)
        merged_at.assert_called_once_with("repo", "main", "abc1234567")
        self.assertIn("Useful detail", digest._report_context(facts))
        self.assertNotIn("Needs a hub restart", digest._report_context(facts))

    def test_second_pass_for_unknown_merge_time_runs_no_git(self):
        room = {"id": "room-4", "cwd": "repo"}  # no recorded merge time
        git = {"merged": True, "sha": "abc1234567", "base": "main",
               "branch": "sess/motor", "commits": 0, "head": "abc1234"}
        digest._merged_at.cache_clear()
        self.addCleanup(digest._merged_at.cache_clear)
        with (mock.patch.object(digest, "_git_facts", return_value=git),
              mock.patch.object(digest._d, "_git_out", return_value="") as git_out,
              mock.patch.object(digest._d.chatroom, "last_real_report", return_value={}),
              mock.patch.object(digest._d.attention, "open_ask", return_value={}),
              mock.patch.object(digest._d.ensemble_tools, "_title", return_value="Motor spec"),
              mock.patch.object(digest._d.ensemble_tools, "_status", return_value="stopped"),
              mock.patch.object(digest._d, "workflow_of", return_value="done"),
              mock.patch.object(digest._d, "task_label", return_value="#4"),
              mock.patch.object(digest, "_idle_seconds", return_value=0)):
            self.assertEqual(digest._task_facts(room, {}, {}, 200)["mergedAt"], 0)
            self.assertEqual(git_out.call_count, 2)
            self.assertEqual(digest._task_facts(room, {}, {}, 201)["mergedAt"], 0)
            self.assertEqual(git_out.call_count, 2)


class LiveMeansInTheRunningHub(unittest.TestCase):
    """11-18: the digest called #6..#18 "merged into main and live" because the
    hub started after the merge, but the hub ran from another clone at another
    commit. Live is only work in the code the running hub was started from."""

    def git(self, cwd, *args):
        out = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                             check=True, env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1",
                                              "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                              "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        return out.stdout.strip()

    def commit(self, cwd, name):
        (Path(cwd) / name).write_text(name, encoding="utf-8")
        self.git(cwd, "add", name)
        self.git(cwd, "commit", "-q", "-m", name)
        return self.git(cwd, "rev-parse", "HEAD")

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.top = Path(d.name).resolve()
        for real in (Path("/Users/alex/ensemble"), Path.home() / ".ensemble"):
            self.assertNotIn(real.resolve(), [self.top, *self.top.parents])
        self.hub, self.project = self.top / "hub", self.top / "project"
        self.hub.mkdir()
        self.git(self.hub, "init", "-q", "-b", "main")
        self.hub_head = self.commit(self.hub, "hub.py")
        # The project is a clone of the hub's code (the hub's own project).
        self.git(self.top, "clone", "-q", str(self.hub), str(self.project))
        self.commit(self.project, "base.txt")
        self.git(self.project, "checkout", "-q", "-b", "sess/work")
        self.work = self.commit(self.project, "work.txt")
        self.git(self.project, "checkout", "-q", "main")
        self.git(self.project, "merge", "-q", "--ff-only", "sess/work")
        saved = dict(digest._HUB_CODE)
        self.addCleanup(digest._HUB_CODE.update, saved)
        digest._in_code.cache_clear()
        digest._roots.cache_clear()
        self.addCleanup(digest._roots.cache_clear)

    def facts(self, code=None):
        t = _task(merged=True, mergedAt=100, commits=0, sha=self.work, head=self.work[:7])
        # As load_projects builds it: the code folder is "path" (a project
        # registered from a code folder keeps its own files at "home").
        project = {**PROJECT, "path": str(code or self.project), "home": str(self.top / "home"),
                   "isGit": True, "kind": "code"}
        with mock.patch.object(digest, "_STARTED", 200):      # the hub started after the merge
            return digest.plain_facts(project, [t], [], 0)

    def test_merged_work_in_another_clone_is_never_live(self):
        self.assertEqual(digest.note_hub_code(str(self.hub)),
                         {"root": str(self.hub), "head": self.hub_head})
        self.assertIs(digest.in_running_hub(self.work), False)
        facts = self.facts()
        self.assertIn("work merged into main", facts)
        self.assertIn(f"merged, not in the running hub (the hub runs from {self.hub_head[:7]}", facts)
        self.assertNotIn("is live", facts)

    def test_the_hubs_own_merged_work_is_live_only_once_it_started_from_it(self):
        # The hub's checkout gets the work after the hub started: still not live.
        digest.note_hub_code(str(self.hub))
        self.git(self.hub, "fetch", "-q", str(self.project), "main")
        self.git(self.hub, "merge", "-q", "-m", "m", "FETCH_HEAD")
        self.assertIs(digest.in_running_hub(self.work), False)
        # Started again from that HEAD: live.
        digest.note_hub_code(str(self.hub))
        self.assertIs(digest.in_running_hub(self.work), True)
        self.assertIn("so the work is live", self.facts())

    def test_a_hub_that_is_not_a_checkout_calls_nothing_live(self):
        plain = self.top / "app"
        plain.mkdir()
        self.assertEqual(digest.note_hub_code(str(plain)), {"root": "", "head": ""})
        self.assertIsNone(digest.in_running_hub(self.work))
        # Nothing is known to be the hub's code: today's wording.
        self.assertFalse(digest.hub_repo(str(self.project)))
        self.assertNotIn("running hub", self.facts())

    def test_a_project_that_is_not_the_hubs_code_keeps_todays_wording(self):
        # P439: an unrelated repository (a trading project) is not checked
        # against the running hub.
        other = self.top / "trading"
        other.mkdir()
        self.git(other, "init", "-q", "-b", "main")
        self.commit(other, "algo.py")
        digest.note_hub_code(str(self.hub))
        self.assertTrue(digest.hub_repo(str(self.hub)))
        self.assertTrue(digest.hub_repo(str(self.project)))
        self.assertFalse(digest.hub_repo(str(other)))
        facts = self.facts(other)
        self.assertIn("this hub process started after the merge, so the work is live", facts)
        self.assertNotIn("running hub", facts)

    def test_the_prompt_does_not_tie_live_to_the_hubs_start_time(self):
        self.assertNotIn("live after this hub has started", " ".join(digest._PROMPT.split()))
        self.assertIn("merged, not in the running hub", digest._PROMPT)


if __name__ == "__main__":
    unittest.main()

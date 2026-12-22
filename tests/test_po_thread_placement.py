"""#482: the PO's messages land in the right thread.

* a wake names the thread its talk belongs to: the person's point lines
  (``[point P12 · thread "Name"]``, ``· main chat``), which every parser of a
  point line still reads;
* talk about a task follows the task: a PO message answering no point that
  names tasks (or follows a report) goes to the thread they are in, not to the
  one the last input was in; ``Re Pn`` wins; tasks in several places leave it
  where it landed and the PO is told once;
* the PO moves its own message (``moved``), and puts a card in a thread
  (``ensemble_ask thread``).
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import dashboard        # noqa: E402,F401 — binds threads._d
import ensemble_tools   # noqa: E402
import message_refs     # noqa: E402
import points           # noqa: E402
import sends            # noqa: E402
import threads          # noqa: E402

from test_threads import T0, human, po, report, point, side, new_row, hub   # noqa: E402

FACTS = {"#20": {"title": "Phone tables (P1)"}, "#21": {"title": "Colours (P2)"}}


def run(recs, pts, sd=None, cards=None, facts=FACTS):
    return threads.assign(recs, {"points": pts}, sd or side(), lambda ref: (facts.get(ref) or {}).get("title", ""),
                          task_facts=lambda ref: facts.get(ref), cards=cards or [])


def two_threads():
    """P1 and P2 sent as new threads, then P3 typed in the main chat."""
    recs = [human("s:0", 0, "phone tables"), po("s:1", 5, "Re P1 (planned #20): on it", re_=["P1"]),
            human("s:2", 10, "and the colours"), po("s:3", 15, "Re P2 (planned #21): on it", re_=["P2"]),
            human("s:4", 20, "how is the day going")]
    pts = [point("P1", "s:0", "phone tables"), point("P2", "s:2", "and the colours", 10),
           point("P3", "s:4", "how is the day going", 20)]
    sd = side(sent=[new_row("s:0"), new_row("s:2", key="k2", at=10)])
    return recs, pts, sd


# A report from a task with no thread, in the main chat: the last input
# before the PO's message is the hub's, not the person's words.
OTHER_REPORT = report("s:4r", 22, "#99", "Other work")


def where(out, mid):
    return [t for t in out["of"][mid] if (out["threads"].get(t) or {}).get("chosen")]


class TaskTalkFollowsItsTaskTest(unittest.TestCase):
    def test_a_message_naming_a_task_goes_to_its_thread_not_the_main_chat(self):
        recs, pts, sd = two_threads()
        recs.append(OTHER_REPORT)   # the last input is not the person's words
        recs.append(po("s:5", 25, "#20 is merged; the tables fit the phone now."))
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), ["P1"])
        self.assertEqual(out["checks"]["s:5"]["do"], "placed")
        self.assertEqual(out["placed"].get("s:5"), "P1", "kept there, as a report")
        self.assertEqual(out["taskHomes"]["#20"], "P1")

    def test_a_reply_after_a_report_goes_to_the_reporting_tasks_thread(self):
        # The last input is a report from #21 (thread P2) right after the
        # person wrote in P1's thread: the PO's note on it goes with #21.
        recs, pts, sd = two_threads()
        recs += [human("s:5", 30, "more on the tables"), report("s:6", 40, "#21", "Colours (P2)"),
                 po("s:7", 41, "Good, carrying on.")]
        sd["sent"].append({"thread": "P1", "key": "k3", "mid": "s:5", "at": T0 + 30, "also": False, "pids": []})
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:6"), ["P2"])
        self.assertEqual(where(out, "s:7"), ["P2"])

    def test_tasks_in_two_threads_leave_it_where_it_landed_and_say_mixed(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        out = run(recs, pts, sd)
        c = out["checks"]["s:5"]
        self.assertEqual(c["do"], "mixed")
        self.assertEqual(c["tasks"], {"#20": "P1", "#21": "P2"})
        self.assertNotIn("s:5", out["placed"])
        self.assertEqual(where(out, "s:5"), [], "it stays in the main chat, where the last input was")

    def test_re_pn_wins_over_a_task_named(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "Re P2: the colours wait on #20 first.", re_=["P2"]))
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), ["P2"])
        self.assertEqual(out["checks"]["s:5"]["do"], "kept")
        self.assertEqual(out["checks"]["s:5"]["re"], ["P2"])

    def test_a_task_with_no_thread_is_neutral(self):
        recs, pts, sd = two_threads()
        recs.append(OTHER_REPORT)   # the last input is not the person's words
        recs.append(po("s:5", 25, "#20 is merged, and #99 is drafted."))
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), ["P1"])

    def test_a_message_in_its_tasks_thread_already_is_not_kept_nor_checked(self):
        recs, pts, sd = two_threads()
        recs += [report("s:5", 30, "#20", "Phone tables (P1)"), po("s:6", 31, "#20 is merged.")]
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:6"), ["P1"])
        self.assertNotIn("s:6", out["checks"])
        self.assertNotIn("s:6", out["placed"])


    def test_an_answer_where_the_person_asked_stays_there_and_is_kept(self):
        # Review 1, PO review: the person asks in P2; the PO answers naming
        # #20 (P1's task): it stays in P2, where the question is, and the
        # check logs it "kept" (no notice).
        recs, pts, sd = two_threads()
        recs += [human("s:5", 30, "when do the colours start?"), po("s:6", 31, "After #20 lands, tomorrow.")]
        sd["sent"].append({"thread": "P2", "key": "k3", "mid": "s:5", "at": T0 + 30, "also": False, "pids": []})
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:6"), ["P2"])
        self.assertNotIn("s:6", out["placed"])
        self.assertEqual(out["checks"]["s:6"]["do"], "kept")
        self.assertEqual(out["checks"]["s:6"]["tasks"], {"#20": "P1"})

    def test_an_answer_to_a_main_chat_question_stays_in_the_main_chat(self):
        # PO review: the person asks in the main chat (P3); the PO answers
        # naming #20 alone: not moved into #20's thread, logged "kept", and
        # the PO is not told.
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 is merged; the tables fit the phone now."))
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), [])
        self.assertNotIn("s:5", out["placed"])
        self.assertEqual(out["checks"]["s:5"]["do"], "kept")
        out["by_mid"] = {r["mid"]: r for r in recs}
        typed = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", lambda rid, line: typed.append(line) or True):
            threads._act_on_checks("room-0123abd1", out, now=T0 + 30)
        self.assertEqual(typed, [])

    def test_a_reply_to_a_notice_is_not_checked_again(self):
        # PO review: the [threads] notice is a task line; the PO's reply to it
        # is never checked into a new notice.
        recs, pts, sd = two_threads()
        recs += [po("s:5", 25, "#20 and #21 are both merged."),
                 hub("s:6", 30, "threads", '[threads] your message about #20 and #21 went to the main chat; '
                                            '#20 is in thread "phone tables"; #21 is in thread "and the colours".'),
                 po("s:7", 31, "Right: #20 and #21 each in their own thread now.")]
        out = run(recs, pts, sd)
        self.assertEqual(out["checks"]["s:5"]["do"], "mixed")
        self.assertNotIn("s:7", out["checks"])
        self.assertIn("threads", threads.TASK_LINE_KINDS)

    def test_after_a_report_the_task_rule_still_moves_it(self):
        # Not the person's words before it: a report of #21 in the main chat
        # flow, then the PO names #20 alone: to #20's thread.
        recs, pts, sd = two_threads()
        recs += [report("s:5", 30, "#21", "Colours (P2)"), po("s:6", 31, "Next #20 gets the review.")]
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:6"), ["P1"])


class MovedTest(unittest.TestCase):
    def test_moved_into_a_thread_started_after_it(self):
        # Review 1: the PO said it in the main chat, the person then started a
        # thread about it, and the PO moves its message there.
        recs = [human("s:0", 0, "hello"), po("s:1", 5, "#20 will start tomorrow."),
                human("s:2", 10, "the start of #20"), po("s:3", 15, "Re P1: yes, tomorrow", re_=["P1"])]
        pts = [point("P0", "s:0", "hello"), point("P1", "s:2", "the start of #20", 10)]
        sd = side(sent=[new_row("s:2", at=10)])
        sd["moved"] = {"s:1": "P1"}
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:1"), ["P1"])
        self.assertEqual(out["threads"]["P1"]["members"], ["s:2", "s:1", "s:3"], "in time order, after its root")
        self.assertNotIn("m:s:1", out["threads"], "the thread of its own it had is gone")

    def test_a_late_move_keeps_a_card_and_its_words_together(self):
        # Review 2 (A): a card asked in the main chat and the words written
        # just after it; the person then starts P1. Moving either moves both.
        cid = "c0ffee0000a1"
        recs = [human("s:0", 0, "hello"), po("s:1", 5, "Which colour do you want for the tables?"),
                human("s:2", 10, "the colours of the tables")]
        pts = [point("P0", "s:0", "hello"), point("P1", "s:2", "the colours of the tables", 10)]
        card = {"id": cid, "ts": T0 + 4, "text": "Which colour?", "points": [],
                "questions": ["Which colour?"], "tags": [threads.card_tag(cid, 0)]}
        base = run(recs, pts, side(sent=[new_row("s:2", at=10)]), cards=[card])
        self.assertEqual(where(base, "s:1"), [])
        self.assertIsNone(base["cards"].get(cid), "both in the main chat before any move")
        for moved in ({"s:1": "P1"}, {cid: "P1"}):
            with self.subTest(moved=moved):
                sd = side(sent=[new_row("s:2", at=10)])
                sd["moved"] = dict(moved)
                out = run(recs, pts, sd, cards=[card])
                self.assertEqual(where(out, "s:1"), ["P1"])
                self.assertEqual(out["cards"].get(cid), "P1")

    def test_a_moved_message_stays_where_the_po_put_it(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 is merged."))
        sd["moved"] = {"s:5": "P2"}
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), ["P2"])
        self.assertNotIn("s:5", out["checks"])

    def test_moved_to_the_main_chat(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 is merged."))
        sd["moved"] = {"s:5": ""}
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), [])

    def test_moved_to_a_thread_gone_is_placed_as_any_other(self):
        recs, pts, sd = two_threads()
        recs.append(OTHER_REPORT)   # the last input is not the person's words
        recs.append(po("s:5", 25, "#20 is merged."))
        sd["moved"] = {"s:5": "m:nope"}
        out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:5"), ["P1"])

    def test_a_card_given_a_thread_goes_there(self):
        recs, pts, sd = two_threads()
        card = {"id": "c0ffee000001", "ts": T0 + 22, "text": "Which colour?", "points": [],
                "questions": ["Which colour?"], "tags": [threads.card_tag("c0ffee000001", 0)], "thread": "P2"}
        out = run(recs, pts, sd, cards=[card])
        self.assertEqual(out["cards"].get("c0ffee000001"), "P2")
        sd["moved"] = {"c0ffee000001": "P1"}
        out = run(recs, pts, sd, cards=[card])
        self.assertEqual(out["cards"].get("c0ffee000001"), "P1", "a move wins over the card's thread")

    def test_side_record_keeps_moved_and_warned(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)):
            rid = "room-0123abcd"
            threads.move_message(rid, "s:5", "P2")
            threads.move_message(rid, "s:6", "")
            threads.forget(rid)
            self.assertEqual(threads.load_side(rid)["moved"], {"s:5": "P2", "s:6": ""})


class PointLinesTest(unittest.TestCase):
    TEXT = 'make it wider\n[point P12 · thread "Phone tables"]\n[point P13a · main chat]'

    def test_every_parser_reads_a_point_line_with_its_place(self):
        self.assertEqual(points.point_ids(self.TEXT), ["P12", "P13a"])
        self.assertEqual(points.strip_point_lines(self.TEXT), "make it wider")
        self.assertEqual(sends._POINT_LINE.findall(self.TEXT), ["P12", "P13a"])
        self.assertEqual(message_refs._split_tail(self.TEXT), ("make it wider", self.TEXT.split("\n", 1)[1]))

    def test_tag_point_lines(self):
        text = "wider\n[point P12]\n[point P13 · main chat]"
        self.assertEqual(points.tag_point_lines(text, 'thread "A]b"'),
                         'wider\n[point P12 · thread "A)b"]\n[point P13 · main chat]')
        self.assertEqual(points.tag_point_lines(text, ""), text)

    def test_send_place(self):
        recs, pts, sd = two_threads()
        idx = run(recs, pts, sd)
        with mock.patch.object(threads, "is_threaded", lambda rid: True), \
                mock.patch.object(threads, "wake_index", lambda rid, read_now=True: idx):
            self.assertEqual(threads.send_place("room-1", "P2"), 'thread "and the colours"')
            self.assertEqual(threads.send_place("room-1", ""), "main chat")
            self.assertEqual(threads.send_place("room-1", "", new=True, name="Phone \"x\""), "thread \"Phone 'x'\"")
            self.assertEqual(threads.send_place("room-1", "", new=True, name="Tables (P1) [v2]"),
                             'thread "Tables P1 v2"', "no brackets: they would end the line early")
            self.assertEqual(threads.send_place("room-1", "", new=True, text="fix the tables now\n[point P9]"),
                             'thread "fix the tables now"')
            self.assertEqual(threads.send_place("room-1", "m:unknown"), "", "not known: bare lines")
            self.assertEqual(threads.task_place_words("room-1", "#20", idx), 'thread "phone tables"')
        with mock.patch.object(threads, "is_threaded", lambda rid: False):
            self.assertEqual(threads.send_place("room-1", "P2"), "")


class NoticeTest(unittest.TestCase):
    def test_a_mixed_message_is_told_once_and_only_when_recent(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        typed = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", lambda rid, line: typed.append(line) or True):
            rid = "room-0123abcd"
            threads._CHECKED.pop(rid, None)
            threads._act_on_checks(rid, idx, now=T0 + 30 + threads.CHECK_WINDOW_S)
            self.assertEqual(typed, [], "too old: a restart does not speak of it")
            threads._act_on_checks(rid, idx, now=T0 + 30)
            threads._act_on_checks(rid, idx, now=T0 + 40)
            self.assertEqual(len(typed), 1)
            self.assertTrue(typed[0].startswith("[threads] your message about #20 and #21 went to the main chat; "
                                                '#20 is in thread "phone tables"; #21 is in thread "and the colours".'))
            self.assertIn('ensemble_move_message messageRef="s:5"', typed[0])
            self.assertIn("s:5", threads.load_side(rid)["warned"])

    def test_not_typed_is_tried_again(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        tries = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", lambda rid, line: tries.append(line) and False):
            rid = "room-0123abcd"
            threads._act_on_checks(rid, idx, now=T0 + 30)
            threads._act_on_checks(rid, idx, now=T0 + 31)
            self.assertEqual(len(tries), 2)
            self.assertEqual(threads.load_side(rid)["warned"], {})

    def test_a_notice_refused_is_tried_again_by_the_sweep(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        answers = [False, True]
        tries = []
        rid = "room-0123abce"

        def typing(room, line):
            tries.append(room)
            return answers.pop(0)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", typing), \
                mock.patch.dict(threads._INDEX, {rid: (("sig",), idx)}, clear=True):
            threads._act_on_checks(rid, idx, now=T0 + 30)       # the build: the PO is busy
            self.assertEqual(threads.load_side(rid)["warned"], {})
            threads.retry_notices(now=T0 + 90)                  # the stall sweep: typed now
            threads.retry_notices(now=T0 + 150)                 # and never again
            self.assertEqual(tries, [rid, rid])
            self.assertIn("s:5", threads.load_side(rid)["warned"])

    def test_a_message_the_po_moved_since_the_index_is_not_told(self):
        # Review 2 (C): the kept index is older than the PO's own move.
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        typed = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", lambda rid, line: typed.append(line) or True):
            rid = "room-0123abcf"
            threads.move_message(rid, "s:5", "P2")
            threads._act_on_checks(rid, idx, now=T0 + 30)
            self.assertEqual(typed, [])

    def test_two_sweeps_at_once_type_the_notice_once(self):
        # Review 2 (D): a build and a stall sweep at the same moment.
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        rid = "room-0123abd0"
        typed = []

        def typing(room, line):
            typed.append(line)
            threads._act_on_checks(rid, idx, now=T0 + 31)   # the other one, while this one types
            return True
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", typing):
            threads._act_on_checks(rid, idx, now=T0 + 30)
            threads._act_on_checks(rid, idx, now=T0 + 32)
            self.assertEqual(len(typed), 1)
            self.assertIn("s:5", threads.load_side(rid)["warned"])
            self.assertNotIn((rid, "s:5"), threads._TYPING)

    def test_the_hub_input_kind_is_known(self):
        self.assertIn(("[threads] ", "threads"), dashboard.HUB_INPUT_KINDS)


class WakeLinesTest(unittest.TestCase):
    def test_a_thread_name_with_brackets_and_task_numbers_keeps_the_lines_readable(self):
        # Review 1: a report head with its place still reads as a report, the
        # reporter clean; a task number in a thread's name names no task.
        recs, pts, sd = two_threads()
        idx = run(recs, pts, sd)
        idx["threads"]["P1"]["title"] = 'Fix #21 tables (P1) [phone]'
        at = threads.place_words(idx, "P1")
        self.assertEqual(at, 'thread "Fix #21 tables P1 phone"')
        for place in (at, "main chat"):
            got = dashboard.hub_input_kind(f"[report] completed from task 'Tables (v2)' (#20, claude, {place}): done")
            self.assertEqual((got["kind"], got["taskId"], got["reporter"], got["taskTitle"]),
                             ("report", "#20", "claude", "Tables (v2)"), place)
        self.assertEqual(threads._hub_task_refs("idle", f"[idle] #20 ({at}) idle since 10:00"), ["#20"])
        self.assertEqual(threads._hub_task_refs("digest", f"[digest] - #20 Tables ({at}): merged"), ["#20"])
        # The name as the wake wrote it finds the thread, as its own name does.
        self.assertEqual(threads.find_thread(idx, "Fix #21 tables P1 phone"), "P1")
        self.assertEqual(threads.find_thread(idx, 'Fix #21 tables (P1) [phone]'), "P1")
        # A thread called "Chat" is that thread; "chat" alone the main chat.
        idx["threads"]["P2"]["title"] = "Chat"
        self.assertEqual(threads.find_thread(idx, "chat"), "P2")
        idx["threads"]["P2"]["title"] = "Colours"
        self.assertEqual(threads.find_thread(idx, "chat"), "")

    def test_idle_and_digest_name_a_tasks_thread(self):
        import digest
        import idle
        recs, pts, sd = two_threads()
        idx = run(recs, pts, sd)
        with mock.patch.object(dashboard, "room_po_id", lambda room: "room-po000001"), \
                mock.patch.object(threads, "is_threaded", lambda rid: True), \
                mock.patch.object(threads, "wake_index", lambda rid: idx), \
                mock.patch.object(points, "task_lookup", lambda rid: lambda ref: None):
            line = idle._item({"no": 20, "title": "Phone tables"}, {"since": T0, "why": "merged"})
            self.assertTrue(line.startswith('#20 (thread "phone tables") idle since'), line)
            where = digest._thread_of({"poRoomId": "room-po000001"})
            self.assertEqual((where("#21"), where("#99"), where("")), (' (thread "and the colours")', "", ""))
        with mock.patch.object(dashboard, "room_po_id", lambda room: "room-po000001"), \
                mock.patch.object(threads, "is_threaded", lambda rid: False):
            self.assertTrue(idle._item({"no": 20}, {"since": T0, "why": "merged"}).startswith("#20 idle since"))
            self.assertEqual(digest._thread_of({"poRoomId": "room-po000001"})("#21"), "")

    def test_a_card_line_names_its_thread(self):
        recs, pts, sd = two_threads()
        card = {"id": "c0ffee000001", "ts": T0 + 22, "text": "Which colour?", "points": [],
                "questions": ["Which colour?"], "tags": [threads.card_tag("c0ffee000001", 0)], "thread": "P2"}
        idx = run(recs, pts, sd, cards=[card])
        with mock.patch.object(threads, "wake_index", lambda rid: idx):
            self.assertEqual(threads.card_place_note("room-1", "c0ffee000001"), ' (thread "and the colours")')
            self.assertEqual(threads.card_place_note("room-1", "c0ffee000009"), "")


class ToolsTest(unittest.TestCase):
    PO = "claude"

    def setUp(self):
        recs, pts, sd = two_threads()
        recs.append(OTHER_REPORT)   # the last input is not the person's words
        recs.append(po("s:5", 25, "#20 is merged."))
        self.idx = run(recs, pts, sd)
        self.idx["by_mid"] = {r["mid"]: r for r in recs}
        self.idx["recs"] = recs
        self.room = {"id": "room-0123abcd", "messages": [
            {"id": "c0ffee000001", "from": self.PO, "asks": [{"question": "q"}], "text": "x"},
            {"id": "c0ffee000002", "from": "user", "text": "hi"}]}
        self.moved = []
        self.patches = [
            mock.patch.object(ensemble_tools, "_is_project_po", lambda room, ident: ident == self.PO),
            mock.patch.object(threads, "is_threaded", lambda rid: True),
            mock.patch.object(threads, "wake_index", lambda rid, **kw: self.idx),
            mock.patch.object(threads, "index_after", lambda rid, since, **kw: self.idx),
            mock.patch.object(threads, "move_message", lambda rid, mid, tid: self.moved.append((mid, tid))),
            mock.patch.object(dashboard.chatroom, "get_room", lambda rid, public=True: self.room),
            mock.patch.object(threads, "load_side", lambda rid: self.side),
        ]
        self.side = {"made": {}}
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def ctx(self, ident=None):
        return {"room": self.room, "identity": ident or self.PO}

    def move(self, ref, thread, ident=None):
        return ensemble_tools._move_message(self.ctx(ident), {"messageRef": ref, "thread": thread}, None)

    def test_move_by_id_link_last_and_card(self):
        self.assertEqual(self.move("s:5", "and the colours")["now"], 'thread "and the colours"')
        self.move("http://h/session?room=room-0123abcd&msg=s%3A3", "main")
        self.move("last", "P1")
        self.move("c0ffee000001", "Phone Tables")
        self.assertEqual(self.moved, [("s:5", "P2"), ("s:3", ""), ("s:5", "P1"), ("c0ffee000001", "P1")])

    def test_move_refuses(self):
        for ref, thread, ident, words in (("s:4", "main", None, "not yours"),
                                          ("c0ffee000002", "main", None, "not yours"),
                                          ("s:99", "main", None, "no message"),
                                          ("s:5", "Nope", None, "no thread of your chat"),
                                          ("s:5", "main", "claude-2", "only for a project's PO")):
            with self.subTest(ref=ref, thread=thread):
                with self.assertRaises(ensemble_tools.ToolError) as e:
                    self.move(ref, thread, ident)
                self.assertIn(words, str(e.exception))
        self.assertEqual(self.moved, [])

    def test_last_is_not_the_reply_being_written(self):
        self.idx["openMid"] = "s:5"
        self.move("last", "P1")
        self.assertEqual(self.moved, [("s:3", "P1")])

    def test_last_is_refused_when_no_fresh_read_came(self):
        # #484 review 3: an index from before the ask is never acted on.
        with mock.patch.object(threads, "index_after", lambda rid, since, **kw: None), \
                self.assertRaises(ensemble_tools.ToolError) as e:
            self.move("last", "P1")
        self.assertIn("try again", str(e.exception))
        self.assertEqual(self.moved, [])

    def test_a_message_the_person_placed_with_make_thread_is_not_moved(self):
        self.side = {"made": {"m:s:5": {"mids": ["s:5"], "cards": ["c0ffee000001"], "stay": {"s:3": ""}}}}
        for ref in ("s:5", "c0ffee000001", "s:3"):
            with self.subTest(ref=ref), self.assertRaises(ensemble_tools.ToolError) as e:
                self.move(ref, "P2")
            self.assertIn("Make thread", str(e.exception))
        self.assertEqual(self.moved, [])

    def test_a_move_the_build_would_skip_is_refused(self):
        # Review 2 (B): s:5 began a thread others answer in, and the target
        # thread started after it: never an ok for a move that cannot happen.
        self.idx["threads"]["L"] = {"root": "s:9", "members": ["s:9"], "chosen": True, "title": "later"}
        self.idx["by_mid"]["s:9"] = human("s:9", 40, "later")
        self.idx["threads"]["m:s:5"] = {"root": "s:5", "members": ["s:5", "s:6"], "title": "merged"}
        self.idx["parent"]["s:5"] = ["m:s:5"]
        with self.assertRaises(ensemble_tools.ToolError) as e:
            self.move("s:5", "later")
        self.assertIn("Nothing was moved", str(e.exception))
        self.idx["threads"]["m:s:5"]["members"] = ["s:5"]
        self.move("s:5", "later")
        self.assertEqual(self.moved, [("s:5", "L")], "alone in its thread: it moves")

    def test_list_threads(self):
        got = ensemble_tools._list_threads(self.ctx(), {}, None)
        self.assertEqual({t["name"]: t["tasks"] for t in got["threads"]},
                         {"phone tables": ["#20"], "and the colours": ["#21"]})
        self.assertEqual(got["yourLatestMessages"][0], {"messageRef": "s:5", "where": 'thread "phone tables"',
                                                        "words": threads._words("#20 is merged.")})

    def test_the_tools_are_the_pos(self):
        names = {t["name"] for t in ensemble_tools.THREAD_TOOLS}
        self.assertEqual(names, {"ensemble_list_threads", "ensemble_move_message"})
        self.assertTrue(set(ensemble_tools._IMPL) >= names)


if __name__ == "__main__":
    unittest.main()


class PoReviewTest(unittest.TestCase):
    """#482: the PO's pre-merge read."""
    RID = "room-0123abd2"

    def test_1_a_wake_never_builds_the_index_itself(self):
        def no_build(*a, **kw):
            raise AssertionError("a synchronous build on the wake path")
        with mock.patch.object(threads, "is_threaded", lambda rid: True), \
                mock.patch.object(dashboard.chatroom, "get_room", lambda rid, public=True: {"id": rid}), \
                mock.patch.object(threads, "ready", lambda rid, room, **kw: None), \
                mock.patch.object(threads, "build", no_build):
            self.assertIsNone(threads.wake_index(self.RID))
            self.assertEqual(threads.task_place_words(self.RID, "#20"), "", "no index yet: no place")
            self.assertEqual(threads.card_place_note(self.RID, "c0ffee000001"), "")
            # The report wake goes without its place.
            typed = []
            h = dashboard.Handler.__new__(dashboard.Handler)
            h._ring = lambda room, idents, wake: typed.append(wake) or idents
            with mock.patch.object(dashboard, "task_label", lambda room: "#2"):
                h._ring_report(self.RID, {"recipients": ["claude"]}, "room-0123abd3", "Beta", "codex",
                               "completed", "done")
            self.assertTrue(typed[0].startswith("[report] completed from task 'Beta' (#2, codex): done"), typed[0])

    def test_2_the_idle_line_reads_one_index_for_all_its_tasks(self):
        import idle
        recs, pts, sd = two_threads()
        idx = run(recs, pts, sd)
        reads, typed = [], []
        rooms = {"room-0000aa20": {"no": 20}, "room-0000aa21": {"no": 21}}
        state = {"tasks": {r: {"current": True, "since": T0, "why": "merged"} for r in rooms},
                 "resolved": {}, "projects": {}}
        with mock.patch.object(dashboard, "room_po_id", lambda room: "room-po000001"), \
                mock.patch.object(dashboard, "task_label", lambda room: f"#{room['no']}"), \
                mock.patch.object(threads, "is_threaded", lambda rid: True), \
                mock.patch.object(threads, "wake_index", lambda rid: reads.append(rid) or idx), \
                mock.patch.object(points, "task_lookup", lambda rid: lambda ref: None), \
                mock.patch.object(dashboard.stall, "_type_po", lambda room, line: typed.append(line) or True), \
                mock.patch.object(idle, "_save", lambda st: None):
            idle._wake(state, T0 + 10, rooms)
        self.assertEqual(reads, ["room-po000001"], "one index for the whole line")
        self.assertIn('#20 (thread "phone tables")', typed[0])
        self.assertIn('#21 (thread "and the colours")', typed[0])

    def test_4_a_thread_name_in_a_point_line_is_no_task(self):
        # made_threads reads tasks with points.task_refs, which strips the
        # point lines itself: read raw, this line would name #21.
        import made_threads
        text = 'and the tables\n[point P3 · thread "Fix #21"]'
        self.assertEqual([m.group(0) for m in points._TASK_IN.finditer(text)], ["#21"])
        got = made_threads._facts([{"id": "a", "kind": "human", "rec": human("s:0", 0, text)},
                                   {"id": "b", "kind": "human", "rec": human("s:1", 1, "and #20\n[point P4 · main chat]")}],
                                  {"points": []})
        self.assertEqual([f["tasks"] for f in got.values()], [set(), {"#20"}])

    def test_5_a_late_move_with_a_missing_id_does_not_stop_the_build(self):
        # The thread it started is listed twice: the second removal finds
        # nothing in threads nor order, and must not raise.
        recs = [human("s:0", 0, "hello"), po("s:1", 5, "#20 will start tomorrow."),
                human("s:2", 10, "the start of #20"), po("s:3", 15, "Re P1: yes, tomorrow", re_=["P1"])]
        pts = [point("P0", "s:0", "hello"), point("P1", "s:2", "the start of #20", 10)]
        sd = side(sent=[new_row("s:2", at=10)])
        sd["moved"] = {"s:1": "P1"}

        def twice(ths, parent, mid, chosen):
            parent[mid] = list(parent.get(mid) or []) * 2
            return False
        with mock.patch.object(threads, "_late_blocked", twice):
            out = run(recs, pts, sd)
        self.assertEqual(where(out, "s:1"), ["P1"])
        self.assertNotIn("m:s:1", out["threads"])
        self.assertNotIn("m:s:1", out["order"])

    def test_6_a_thread_that_is_not_the_persons_is_refused_and_not_stored(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 is merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        unchosen = next(t for t, th in idx["threads"].items() if not th.get("chosen") and t != "team:activity")
        idx["threads"][unchosen]["title"] = "loose talk"
        moved = []
        room = {"id": self.RID, "messages": []}
        with mock.patch.object(ensemble_tools, "_is_project_po", lambda r, i: True), \
                mock.patch.object(threads, "is_threaded", lambda rid: True), \
                mock.patch.object(threads, "wake_index", lambda rid, **kw: idx), \
                mock.patch.object(threads, "find_thread", lambda i, w: unchosen), \
                mock.patch.object(threads, "move_message", lambda *a: moved.append(a)), \
                mock.patch.object(threads, "load_side", lambda rid: {"made": {}}), \
                mock.patch.object(dashboard.chatroom, "get_room", lambda rid, public=True: room):
            with self.assertRaises(ensemble_tools.ToolError) as e:
                ensemble_tools._move_message({"room": room, "identity": "claude"},
                                             {"messageRef": "s:5", "thread": "loose talk"}, None)
        self.assertIn("Nothing was moved", str(e.exception))
        self.assertEqual(moved, [])

    def test_7_the_logged_and_refused_records_are_capped(self):
        recs, pts, sd = two_threads()
        recs.append(po("s:5", 25, "#20 and #21 are both merged."))
        idx = run(recs, pts, sd)
        idx["by_mid"] = {r["mid"]: r for r in recs}
        rid = "room-0123abd4"
        with tempfile.TemporaryDirectory() as d, mock.patch.object(threads, "_dir", lambda: Path(d)), \
                mock.patch.object(threads, "_type_notice", lambda r, line: False), \
                mock.patch.object(threads, "WARNED_KEEP", 3), \
                mock.patch.dict(threads._CHECKED, {rid: {(f"x{i}", "kept", ""): None for i in range(10)}}), \
                mock.patch.dict(threads._NOT_TYPED, {(rid, f"y{i}"): None for i in range(10)}, clear=True):
            threads._act_on_checks(rid, idx, now=T0 + 30)
            self.assertEqual(len(threads._CHECKED[rid]), 3)
            self.assertEqual(len(threads._NOT_TYPED), 3)
            self.assertIn(("s:5", "mixed", ""), threads._CHECKED[rid], "the newest kept")
            self.assertIn((rid, "s:5"), threads._NOT_TYPED)

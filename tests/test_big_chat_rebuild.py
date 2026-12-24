"""ED-529: rebuilding a very large chat's threads reads each text once, and
says the same as before. What a text alone says is kept between builds; a
thread's members and the cards asking a question are looked up, not scanned."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import unittest
from unittest import mock

import dashboard
import points
import threads
from tests.test_threads import T0, human, hub, new_row, note, po, point, side

MEMOS = ("_words_of", "_points_named", "_other_refs", "_quiet_refs", "_line_refs", "_line_facts",
         "_card_question_of")


def card(cid, ts, q="Which one?"):
    return {"id": cid, "ts": T0 + ts, "text": q, "points": [], "questions": [q],
            "tags": [threads.card_tag(cid, 0)]}


class KeptTextsTest(unittest.TestCase):
    def test_a_second_build_works_out_no_text_again(self):
        recs = [human("s:0", 0, "make the chart wider"), po("s:1", 5, "Re P1: on it, see #12", re_=["P1"]),
                hub("s:2", 10, "quiet", "[quiet] #12: no word for an hour"), note("s:3", 20),
                human("s:4", 50, "and the colours?"), po("s:5", 55, "For you: a look at ?msg=0123abcd please")]
        pts = [point("P1", "s:0", "make the chart wider"), point("P2", "s:4", "and the colours?", 50)]
        sd = side(sent=[new_row("s:0"), new_row("s:4", key="k2", at=50)])

        def build():
            return threads.assign(recs, {"points": pts}, sd, None, cards=[card("c1", 6)])
        first = build()
        before = {m: getattr(threads, m).reading()["misses"] for m in MEMOS}
        self.assertEqual(build(), first)
        self.assertEqual({m: getattr(threads, m).reading()["misses"] for m in MEMOS}, before)

    def test_a_callers_change_of_an_answer_is_not_kept(self):
        text = "[digest] #12 and #14 moved"
        kind = sorted(threads.TASK_LINE_KINDS - {"quiet"})[0]
        got = threads._hub_task_refs(kind, text)
        want = list(got)
        got.append("#99")
        self.assertEqual(threads._hub_task_refs(kind, text), want)

    def test_the_same_text_in_lines_of_other_kinds_is_told_apart(self):
        text = "[quiet] #12: waits on #14"
        kind = sorted(threads.TASK_LINE_KINDS - {"quiet"})[0]
        self.assertEqual(threads._hub_task_refs("rotation", text), [])
        self.assertEqual(threads._hub_task_refs(kind, text), ["#12", "#14"])
        self.assertEqual(threads._hub_task_refs("rotation", text), [])

    def test_what_a_line_says(self):
        self.assertEqual(threads._line_facts("plain"), (False, False, False, ()))
        self.assertTrue(threads._line_facts("done\n> For you: have a look")[0])
        self.assertTrue(threads._line_facts("Re P3: fixed")[2])
        self.assertEqual(threads._line_facts("a ?msg=0123abcd b &msg=89abcdef0 c")[3], ("0123abcd", "89abcdef0"))

    def test_a_title_is_cut_at_the_asked_number_of_words(self):
        self.assertEqual(threads._words("one two three", 2), "one two…")
        self.assertEqual(threads._words("one two three", 3), "one two three")
        self.assertEqual(threads._words(None), "")


    def test_a_long_texts_kept_answer_is_short_and_its_title_the_same(self):
        words = [f"w{i}" for i in range(5000)]
        text, n = " ".join(words), threads.TITLE_WORDS
        self.assertEqual(threads._words_of(text), tuple(words[:n + 1]))
        self.assertEqual(threads._words(text), " ".join(words[:n]) + "…")
        self.assertEqual(threads._words(" ".join(words[:n])), " ".join(words[:n]))
        self.assertEqual(threads._words(text, 8), " ".join(words[:8]) + "…")
        self.assertEqual(threads._words(text, n + 30), " ".join(words[:n + 30]) + "…", "more than is kept")


class LookedUpTest(unittest.TestCase):
    def run_(self, recs, pts, sd, cards=()):
        return threads.assign(recs, {"points": pts, "asks": {}}, sd, None, claimed=None, cards=list(cards))

    def two(self):
        recs = [human("s:0", 0, "make the chart wider"), po("s:1", 5, "On it."),
                human("s:2", 50, "and the colours?"), po("s:3", 55, "Looking.")]
        pts = [point("P1", "s:0", "make the chart wider"), point("P2", "s:2", "and the colours?", 50)]
        return recs, pts, side(sent=[new_row("s:0"), new_row("s:2", key="k2", at=50)])

    def test_a_balloon_moved_late_is_once_in_its_new_thread_and_gone_from_the_old(self):
        recs, pts, sd = self.two()
        self.assertEqual(self.run_(recs, pts, sd)["threads"]["P1"]["members"], ["s:0", "s:1"])
        out = self.run_(recs, pts, {**sd, "moved": {"s:1": "P2"}})      # P2 started after s:1
        self.assertEqual(out["threads"]["P1"]["members"], ["s:0"])
        self.assertEqual(out["threads"]["P2"]["members"], ["s:2", "s:1", "s:3"], "the root first, then by time")
        self.assertEqual(out["of"]["s:1"], ["P2"])

    def closed(self, mid, ts):
        return hub(mid, ts, "hub", '[asks] The CEO closed your question "Which one?" without an answer.')

    def test_a_notice_without_its_key_goes_by_the_cards_that_asked_so_far(self):
        recs, pts, sd = self.two()
        cards = [card("c1", 6), card("c2", 56)]
        early = self.run_(recs[:2] + [self.closed("s:9", 20)] + recs[2:], pts, sd, cards)
        self.assertIn("s:9", early["threads"]["P1"]["members"], "only the first card was asked by then")
        late = self.run_(recs + [self.closed("s:9", 100)], pts, sd, cards)
        self.assertNotIn("s:9", late["threads"]["P1"]["members"] + late["threads"]["P2"]["members"],
                         "two threads ask it: neither")


class SoloSessionsTest(unittest.TestCase):
    ROT = [{"fromSessionId": "a", "toSessionId": "b"}, {"fromSessionId": "b", "toSessionId": None},
           {"fromSessionId": "x/y", "toSessionId": "x\\y"}]

    def room(self, mode, *agents):
        return {"id": "r", "mode": mode, "participants": list(agents)}

    def test_the_same_sessions_as_solo_owner(self):
        one = {"identity": "claude", "agent": "claude", "sessionId": "c", "rotations": self.ROT}
        two = {"identity": "claude-2", "agent": "claude", "sessionId": "d"}
        asked = [None, "", "a", "b", "c", "d", "x/y", "x\\y", "none"]
        some = set()
        for room in (self.room("solo", one), self.room("collab", one), self.room("collab", one, two),
                     self.room("solo", one, two), self.room("solo")):
            with mock.patch.object(dashboard.chatroom, "agent_participants", lambda r: r["participants"]):
                got = dashboard.solo_sessions(room)
                self.assertEqual(got, {s for s in asked if dashboard._solo_owner(room, s) is not None})
            some |= got
        self.assertEqual(some, {"a", "b", "c", "d"})

    def test_a_chats_sessions_are_asked_for_once(self):
        one = {"identity": "claude", "agent": "claude", "sessionId": "c", "rotations": self.ROT}
        room = self.room("solo", one)
        with mock.patch.object(dashboard.chatroom, "agent_participants", lambda r: r["participants"]), \
                mock.patch.object(points, "_session_ids", lambda r, led: ["a", "b", "zz", "c"]), \
                mock.patch.object(dashboard, "solo_sessions", wraps=dashboard.solo_sessions) as solo:
            self.assertEqual(threads._sessions(room, {}), ["a", "b", "c"])
        self.assertEqual(solo.call_count, 1)


if __name__ == "__main__":
    unittest.main()

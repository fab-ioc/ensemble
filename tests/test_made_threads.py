"""#452 (issue 80): a thread made afterwards from recent messages of the PO
chat. The hub ticks the picked message's conversation, the person's ticks
decide, the ticked messages are in the thread (in order, after a reload and
a restart), the rest stays where it was, points and cards work inside, the
PO's next reply on the subject goes to the thread, and Undo puts it back."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import urllib.parse
from unittest import mock

import chatroom
import made_threads
import points
import threads
from tests import test_points as tp
from tests import test_threads_archive as ta
from tests.test_threads import http_get


class MadeThreads(tp._World):
    def setUp(self):
        super().setUp()
        threads.forget()
        self.addCleanup(threads.forget)
        self.rid = self.solo_room()
        p = mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid == self.rid)
        p.start()
        self.addCleanup(p.stop)
        t = self.t0
        a, _ = self.send(self.rid, "Make the chart wider", key="k1", at=t + 10)
        b, _ = self.send(self.rid, "Fix the login page", key="k2", at=t + 30)
        c, _ = self.send(self.rid, "The chart legend should be wider too", key="k3", at=t + 60)
        self.add("sid-1",
                 tp.turn("user", a, t + 10),
                 tp.turn("assistant", "Re P1: on it, the chart is wider now.", t + 20),
                 tp.turn("user", b, t + 30),
                 tp.turn("assistant", "Re P2: the login page is fixed.", t + 40),
                 tp.turn("assistant", "One choice on the chart layout first.", t + 48),
                 tp.turn("user", c, t + 60),
                 tp.turn("assistant", "Re P3: the legend is wider as well.", t + 70))
        room = chatroom.get_room(self.rid, public=False)
        room["messages"].append({"id": "c0ffee01", "from": "claude", "ts": t + 50, "text": "About the chart",
                                 "asks": [{"question": "Wide or narrow layout?"}], "points": ["P1"]})
        chatroom.update_room(room)
        idx = self.rebuild()
        self.mid = {self.text_of(idx, m): m for m in idx["by_mid"]}

    post = ta.OldThreads.post

    @staticmethod
    def text_of(idx, mid):
        text = idx["by_mid"][mid]["turn"].get("text") or ""
        return text.split("\n")[0]

    def m(self, start):
        return next(v for k, v in self.mid.items() if k.startswith(start))

    def rebuild(self):
        threads.forget()            # memory dropped: what is kept is read from disk
        points.sync(self.rid, force=True)
        return threads.build(self.rid)

    def suggest(self, mid, frm=None):
        q = {"id": self.rid, "mid": mid, **({"from": frm} if frm is not None else {})}
        return http_get("/api/room/thread/suggest?" + urllib.parse.urlencode(q))

    def test_the_suggestion_ticks_the_conversation_and_leaves_the_other(self):
        status, out = self.suggest(self.m("Make the chart"))
        self.assertEqual(status, 200, out)
        why = {r["id"]: r["why"] for r in out["items"] if r["ticked"]}
        self.assertEqual(why, {
            self.m("Make the chart"): "picked",
            self.m("Re P1"): "P1",
            self.m("One choice"): "with card",
            "c0ffee01": "card",
            self.m("The chart legend"): "same words",
            self.m("Re P3"): "P3",
        })
        rows = {r["id"]: r for r in out["items"]}
        self.assertFalse(rows[self.m("Fix the login")]["ticked"])
        self.assertFalse(rows[self.m("Re P2")]["ticked"])
        self.assertEqual(rows["c0ffee01"]["with"], [self.m("One choice")])
        self.assertEqual(rows["c0ffee01"]["text"], "Wide or narrow layout?")
        self.assertEqual(out["title"], "Make the chart wider")
        self.assertEqual(out["earlier"], out["from"] - threads.MADE_WIDEN_S)
        self.assertEqual([r["ts"] for r in out["items"]], sorted(r["ts"] for r in out["items"]))

    def test_a_message_not_in_the_main_chat_is_not_offered(self):
        self.assertEqual(self.suggest("sid-1:999")[0], 404)
        self.assertEqual(self.suggest(self.m("Make the chart"), "soon")[0], 400)

    def make(self, ids, title="Chart width", seed=None):
        return self.post("/api/room/thread/make", {"roomId": self.rid, "mid": seed or self.m("Make the chart"),
                                                   "ids": ids, "title": title})

    def channel(self, idx):
        return [m for m in idx["channel"]]

    def test_the_ticked_messages_are_in_the_thread_and_the_rest_stays(self):
        ticked = [self.m("Make the chart"), self.m("Re P1"), self.m("One choice"), "c0ffee01",
                  self.m("The chart legend")]
        status, out = self.make(ticked)        # Re P3 left in the main chat
        self.assertEqual(status, 200, out)
        tid = "m:" + self.m("Make the chart")
        self.assertEqual((out["thread"], out["n"], out["title"]), (tid, 4, "Chart width"),
                         "the card and the PO's words before it: one message")
        for restart in (False, True):
            idx = self.rebuild() if restart else threads.build(self.rid)
            th = idx["threads"][tid]
            self.assertEqual(th["members"], ticked[:3] + ticked[4:], "in their order")
            self.assertEqual(th["title"], "Chart width")
            self.assertTrue(th["chosen"])
            self.assertEqual(th.get("cards"), ["c0ffee01"])
            self.assertIn("P1", th["points"])
            self.assertIn("P3", th["points"])
            ch = self.channel(idx)
            self.assertIn(self.m("Make the chart"), ch, "the root: the quiet line")
            for m in ticked[1:3] + ticked[4:]:
                self.assertNotIn(m, ch)
            for m in (self.m("Fix the login"), self.m("Re P2"), self.m("Re P3")):
                self.assertIn(m, ch, "not ticked: where it was")
            moved = threads._turn(idx, self.m("Make the chart"))["moved"]
            self.assertEqual((moved["thread"], moved["n"], moved["undoFor"]), (tid, 4, threads.MADE_UNDO_S))
            self.assertNotIn("moved", threads._turn(idx, self.m("Make the chart"), tid))
        status, view = http_get(f"/api/room/thread?id={self.rid}&t={urllib.parse.quote(tid)}")
        self.assertEqual(status, 200, view)
        self.assertEqual([i["mid"] for i in view["items"] if i.get("mid")][:4], ticked[:3] + ticked[4:])

    def test_the_pos_next_reply_on_the_subject_goes_to_the_thread(self):
        self.make([self.m("Make the chart"), self.m("Re P1")])
        tid = "m:" + self.m("Make the chart")
        self.add("sid-1", tp.turn("assistant", "Re P1: one more thing on the chart.", self.t0 + 200),
                 tp.turn("assistant", "Re P2: one more thing on the login.", self.t0 + 210))
        idx = self.rebuild()
        late = {self.text_of(idx, m): m for m in idx["by_mid"]}
        self.assertIn(late["Re P1: one more thing on the chart."], idx["threads"][tid]["members"])
        self.assertIn(late["Re P2: one more thing on the login."], idx["channel"])
        self.assertNotIn(late["Re P1: one more thing on the chart."], idx["channel"])

    def test_undo_puts_everything_back(self):
        before = threads.build(self.rid)["channel"]
        status, out = self.make([self.m("Make the chart"), self.m("Re P1"), "c0ffee01"])
        tid = out["thread"]
        status, out = self.post("/api/room/thread/unmake", {"roomId": self.rid, "thread": tid})
        self.assertEqual((status, out), (200, {"ok": True, "thread": tid}))
        idx = self.rebuild()
        self.assertEqual(idx["channel"], before)
        self.assertFalse((idx["threads"].get(tid) or {}).get("made"))
        self.assertEqual(threads.load_side(self.rid)["made"], {})
        self.assertEqual(self.post("/api/room/thread/unmake", {"roomId": self.rid, "thread": tid})[0], 404)

    def test_undo_is_refused_once_too_late(self):
        out = made_threads.make(self.rid, None, self.m("Make the chart"), None, [self.m("Make the chart")], "",
                                now=self.t0 + 100)
        # Ten minutes as the page says, not a second more (review 3).
        with self.assertRaises(ValueError):
            made_threads.undo(self.rid, out["thread"], now=self.t0 + 100 + threads.MADE_UNDO_S + 1)
        out = made_threads.make(self.rid, None, self.m("Fix the login"), None, [self.m("Fix the login")], "",
                                now=self.t0 + 100)
        self.assertTrue(made_threads.undo(self.rid, out["thread"], now=self.t0 + 100 + threads.MADE_UNDO_S))

    def test_ticks_are_checked(self):
        self.assertEqual(self.make(["sid-1:999"])[0], 404, "a tick the picker did not offer")
        self.assertEqual(self.make([])[0], 400, "nothing ticked")
        self.assertEqual(self.make("x")[0], 400)
        self.assertEqual(threads.load_side(self.rid)["made"], {})
        # Ticking a card ticks the PO's words with it (one balloon on the page).
        self.make([self.m("Make the chart"), "c0ffee01"])
        rec = threads.load_side(self.rid)["made"]["m:" + self.m("Make the chart")]
        self.assertEqual(rec["mids"], [self.m("Make the chart"), self.m("One choice")])
        self.assertEqual(rec["cards"], ["c0ffee01"])
        # A moved message is offered no more.
        self.assertEqual(self.suggest(self.m("Make the chart"))[0], 404)
        self.assertEqual(self.make([self.m("Make the chart")])[0], 404)

    def test_an_hour_earlier_widens_the_window(self):
        t = self.t0 - 3 * 3600
        old, _ = self.send(self.rid, "An old chart question", key="k0", at=t)
        self.turns["sid-1"].insert(0, tp.turn("user", old, t))
        self.gen += 1
        idx = self.rebuild()
        self.mid = {self.text_of(idx, m): m for m in idx["by_mid"]}
        _, out = self.suggest(self.m("Make the chart"))
        self.assertNotIn(self.m("An old chart"), [r["id"] for r in out["items"]])
        _, out = self.suggest(self.m("Make the chart"), out["from"] - 3 * 3600)
        self.assertIn(self.m("An old chart"), [r["id"] for r in out["items"]])

    # Review 1.
    def test_a_make_from_a_stale_index_does_not_take_messages_already_moved(self):
        stale = threads.build(self.rid)
        made_threads.make(self.rid, None, self.m("Make the chart"), None,
                          [self.m("Make the chart"), self.m("Re P1")], "")
        with mock.patch.object(threads, "build", return_value=stale):
            with self.assertRaises(made_threads.NotOffered):
                made_threads.make(self.rid, None, self.m("Re P1"), None, [self.m("Re P1"), self.m("Re P3")], "")
            with self.assertRaises(made_threads.NotOffered):
                made_threads.make(self.rid, None, self.m("Re P1"), None, [self.m("Re P1")], "")
        self.assertEqual(list(threads.load_side(self.rid)["made"]), ["m:" + self.m("Make the chart")])

    def test_an_answer_left_in_the_main_chat_still_answers_its_point_there(self):
        before = threads.build(self.rid)["answered"]
        self.assertEqual(before.get("P1"), [self.m("Re P1")])
        made_threads.make(self.rid, None, self.m("Fix the login"), None,
                          [self.m("Fix the login"), self.m("Re P2")], "")
        idx = self.rebuild()
        self.assertEqual(idx["answered"].get("P1"), [self.m("Re P1")])
        self.assertIn(self.m("Re P1"), idx["channel"])

    def test_a_busy_window_lists_the_picked_message(self):
        with mock.patch.object(threads, "MADE_MAX", 3):
            _, out = self.suggest(self.m("The chart legend"))
            ids = [r["id"] for r in out["items"]]
            self.assertEqual(len(ids), 3)
            self.assertIn(self.m("The chart legend"), ids)
            self.assertEqual(out["cutBefore"] + out["cutAfter"] + 3, 8)
            # A tick of a row not listed is still one the window offers.
            status, made = self.make([self.m("Make the chart"), self.m("The chart legend")],
                                     seed=self.m("The chart legend"))
            self.assertEqual(status, 200, made)

    def test_undo_puts_back_a_name_and_read_mark_the_id_had(self):
        tid = "m:" + self.m("Make the chart")
        threads.rename(self.rid, tid, "Named before")
        threads.mark_seen(self.rid, tid, self.t0 + 15)
        made_threads.make(self.rid, None, self.m("Make the chart"), None, [self.m("Make the chart")], "New")
        side = threads.load_side(self.rid)
        self.assertNotIn(tid, side["names"])
        made_threads.undo(self.rid, tid)
        side = threads.load_side(self.rid)
        self.assertEqual((side["names"].get(tid), side["seen"].get(tid)), ("Named before", self.t0 + 15))

    def test_the_po_words_joined_to_a_card_bring_their_task_and_rows_show_the_words(self):
        t = self.t0
        # The PO's words follow a message on another subject (no "reply"):
        # only their card ticks them.
        self.add("sid-1",
                 tp.turn("user", "Rename the export button", t + 75),
                 tp.turn("assistant", "The chart fix is #453.", t + 80),
                 tp.turn("user", 'Re "Wide or narrow layout?": Wide, as drawn.', t + 90),
                 tp.turn("user", "[report] completed from task 'Chart width' (#453, sam): "
                                 "#453 completed: the chart is wider.", t + 100))
        room = chatroom.get_room(self.rid, public=False)
        room["messages"].append({"id": "c0ffee02", "from": "claude", "ts": t + 82, "text": "Which colour?",
                                 "asks": [{"question": "Blue or green?"}], "points": ["P1"]})
        chatroom.update_room(room)
        self.mid = {self.text_of(idx, m): m for idx in [self.rebuild()] for m in idx["by_mid"]}
        status, out = self.suggest(self.m("Make the chart"))
        self.assertEqual(status, 200, out)
        rows = {r["id"]: r for r in out["items"]}
        self.assertEqual(rows["c0ffee02"]["with"], [self.m("The chart fix")])
        self.assertEqual(rows[self.m("The chart fix")]["why"], "with card")
        # "#453" is in the PO's words before the card, not in the card: the
        # report of #453 is ticked all the same.
        report = rows[self.m("[report]")]
        self.assertEqual((report["ticked"], report["why"]), (True, "#453"))
        # A row shows the words: no report head, no 'Re "question": '.
        self.assertEqual(report["text"], "#453 completed: the chart is wider.")
        self.assertEqual(rows[self.m("Re \"Wide")]["text"], "Wide, as drawn.")

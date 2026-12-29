"""P409 (#398): a message typed in the box answers the open card its chip
names, and pick-any cards (several options ticked, sent together).

Hub side: the marker and ``multiSelect``, the ticks an answer takes, the
box's answer recorded on its card and typed to the agent as the card's
Comment would be, taken back when the send is refused, and Undo."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import asks  # noqa: E402
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import ensemble_tools  # noqa: E402
import points  # noqa: E402
import sends  # noqa: E402
from test_points import _World, http, turn  # noqa: E402
from test_po_chat_clean import NODE, NOUN, SRC, fold_block  # noqa: E402

PICK = "Ask (pick any): Which export formats?\n- CSV\n- JSON\n- XML"

# A card answered through the hub shows the room's points, and that view reads
# the chat's cards in a thread of its own (asks.warm_cards), which lists every
# Claude transcript (dashboard.PROJ_DIR, worked out from HOME when dashboard is
# imported). Unisolated, it listed the person's own ~/.claude/projects, printed
# a line for each session held in two folders, and a thread still printing as
# the run ended aborted it (exit 134). The module gets a home and a transcripts
# folder of its own, and each test waits for its card reads before its files go.
_HOME: tempfile.TemporaryDirectory | None = None
_ENV_BEFORE: dict = {}
_PATCHES: list = []


def _join_cards():
    """The background reads of cards (asks.warm_cards) end before the test's
    files and patches go, as tests/test_needs_you.py does."""
    for t in threading.enumerate():
        if t.name.startswith("cards-"):
            t.join(10)


def setUpModule():
    global _HOME, _ENV_BEFORE
    _HOME = tempfile.TemporaryDirectory()
    _ENV_BEFORE = dict(os.environ)
    os.environ["HOME"] = os.environ["USERPROFILE"] = _HOME.name
    home = Path(_HOME.name)
    (home / ".claude" / "projects").mkdir(parents=True)
    _PATCHES[:] = [mock.patch.object(dashboard, "HOME", home),
                   mock.patch.object(dashboard, "PROJ_DIR", home / ".claude" / "projects")]
    for p in _PATCHES:
        p.start()


def tearDownModule():
    _join_cards()
    for p in reversed(_PATCHES):
        p.stop()
    _PATCHES.clear()
    os.environ.clear()
    os.environ.update(_ENV_BEFORE)
    if _HOME is not None:
        _HOME.cleanup()


class TheMarker(unittest.TestCase):
    def test_pick_any_marks_a_card_of_two_options_or_more(self):
        a = asks.parse(PICK)[0]
        self.assertTrue(a["multi"])
        self.assertEqual([o["label"] for o in a["options"]], ["CSV", "JSON", "XML"])
        self.assertNotIn("multi", asks.parse("Ask (pick any): Which?\n- Only one")[0], "one option: a plain card")
        self.assertNotIn("multi", asks.parse("Ask: Which?\n- A\n- B")[0])

    def test_multiselect_is_validated(self):
        q = asks.validated([{"question": "Which formats?", "multiSelect": True,
                             "options": [{"label": "CSV"}, {"label": "JSON"}]}])[0]
        self.assertTrue(q["multi"])
        self.assertNotIn("multi", asks.validated([{"question": "Which?", "multiSelect": False,
                                                   "options": [{"label": "A"}, {"label": "B"}]}])[0])
        for bad in ({"question": "Ship?", "yesno": True, "multiSelect": True},
                    {"question": "Which?", "multiSelect": True, "options": [{"label": "A"}]},
                    {"question": "Which?", "multiSelect": "yes", "options": [{"label": "A"}, {"label": "B"}]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                asks.validated([bad])

    def test_the_ticks_come_back_in_the_cards_order(self):
        a = asks.parse(PICK)[0]
        self.assertEqual(asks.check_many(a, ["xml", "CSV", "csv"]), ["CSV", "XML"])
        self.assertEqual(asks.check_many(a, []), [])
        self.assertIsNone(asks.check_many(a, ["PDF"]), "not one of its options")
        self.assertIsNone(asks.check_many(a, ["CSV", ""]))
        self.assertIsNone(asks.check_many(a, "CSV"), "a list only")
        self.assertIsNone(asks.check_many(asks.parse("Ask: Which?\n- A\n- B")[0], ["A"]), "not a pick-any card")


class _Cards(_World):
    def setUp(self):
        super().setUp()
        self.addCleanup(_join_cards)

    def _resume(self, sent):
        def resume(h, room, text="", to="", key="", quiet=False):
            sent.append((text, to, key))
            sends.mark(room["id"], [key], "delivered")
            return {"delivered": 1}
        return resume

    def _ask(self, rid, questions):
        room = chatroom.get_room(rid, public=False)
        part = next(p for p in room["participants"] if p["identity"] == "claude")
        ctx = {"room": room, "identity": "claude", "part": part, "projectId": ""}
        handler = types.SimpleNamespace(_ring_recipients=lambda *a: [], _ring_report=lambda *a: [])
        with mock.patch.object(ensemble_tools, "_project_po", return_value=None):
            return ensemble_tools._ask(ctx, {"context": "Why it is asked.", "questions": questions}, handler)["messageId"]


class PickAny(_Cards):
    def test_ticks_are_typed_together_and_kept_as_a_list(self):
        rid = self.solo_room()
        mid = self._ask(rid, [{"question": "Which export formats?", "multiSelect": True,
                               "options": [{"label": "CSV"}, {"label": "JSON"}, {"label": "XML"}]}])
        msg = next(m for m in chatroom.get_room(rid)["messages"] if m["id"] == mid)
        self.assertTrue(msg["asks"][0]["multi"])
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "options": ["PDF"]})[0], 400)
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "options": []})[0], 400,
                             "no tick and no comment")
            status, r = http("/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "options": ["XML", "CSV"],
                                               "comment": "XML for the old reports"})
        self.assertEqual(status, 200, r)
        self.assertEqual([(t.split("\n\n[point")[0], to, k) for t, to, k in sent],
                         [("Re “Which export formats?”: CSV; XML\n\nXML for the old reports", "", f"ask:{mid}:0")])
        got = points.load(rid)["asks"][mid]["0"]
        self.assertEqual((got["option"], got["options"]), ("CSV; XML", ["CSV", "XML"]))
        self.assertEqual(asks.open_in(chatroom.get_room(rid)), [])

    def test_the_po_reads_pick_any_on_the_question(self):
        rid = self.team_room()
        room = chatroom.get_room(rid, public=False)
        ctx = {"room": room, "identity": "claude", "part": room["participants"][0], "projectId": "p"}
        got = {}
        po = {"roomId": "room-po", "identity": "po", "title": "PO"}
        with mock.patch.object(ensemble_tools, "_projects", return_value={"p": {"id": "p"}}), \
                mock.patch.object(ensemble_tools, "_project_po", return_value=po), \
                mock.patch.object(ensemble_tools, "_report", side_effect=lambda c, a, h, **k: got.update(a) or {"messageId": "m1"}):
            ensemble_tools._ask(ctx, {"context": "Why it is asked.", "questions": [{"question": "Which formats?", "multiSelect": True,
                                                     "options": [{"label": "CSV"}, {"label": "JSON"}]}]},
                                types.SimpleNamespace(headers={}))
        self.assertIn("1. Which formats? (pick any)\n   - CSV\n   - JSON", got["text"])

    def test_a_comment_alone_answers_it(self):
        rid = self.solo_room()
        mid = self._ask(rid, [{"question": "Which?", "multiSelect": True, "options": [{"label": "A"}, {"label": "B"}]}])
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            status, r = http("/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "options": [], "comment": "Neither yet"})
        self.assertEqual(status, 200, r)
        self.assertTrue(sent[0][0].startswith("Re “Which?”: Neither yet\n"), sent[0])

    def test_the_open_cards_say_pick_any(self):
        rid = self.solo_room()
        mid = self._ask(rid, [{"question": "Which?", "multiSelect": True, "options": [{"label": "A"}, {"label": "B"}]},
                              {"question": "Ship?", "yesno": True}])
        asks.forget()
        got = {a["n"]: a.get("multi", False) for a in asks.open_in(chatroom.get_room(rid))}
        self.assertEqual(got, {0: True, 1: False})
        self.assertTrue(mid)


class TheBoxAnswers(_Cards):
    def _po(self):
        rid = self.solo_room()
        self.add("sid-1", turn("user", "[rotation] You are the PO.", self.t0))
        mid = self._ask(rid, [{"question": "Ship it tonight?", "yesno": True}, {"question": "Any notes?"}])
        return rid, mid

    def test_the_message_is_the_cards_answer(self):
        rid, mid = self._po()
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            status, r = http("/api/room/resume", {"roomId": rid, "text": "After 22:00, and tell ops", "key": "k1",
                                                  "answers": {"mid": mid, "n": 1}})
        self.assertEqual(status, 200, r)
        self.assertEqual(r["answered"], {"mid": mid, "n": 1})
        self.assertIn(mid, r["points"]["asks"], "the reply carries the answer for the card")
        self.assertEqual(len(sent), 1)
        text, to, key = sent[0]
        self.assertTrue(text.startswith("Re “Any notes?”: After 22:00, and tell ops"), text)
        self.assertEqual((to, key), ("", "k1"), "a single agent's chat: typed in, no addressee")
        got = points.load(rid)["asks"][mid]["1"]
        self.assertEqual((got["option"], got["comment"], got["box"], got["key"]), ("", "After 22:00, and tell ops", True, "k1"))
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [0], "the other card stays open")

    def test_a_reply_from_a_threads_box_answers_the_card(self):
        # #408: Reply aims a thread's box at a card; its answer goes as the
        # card's (``Re “q”:``), never with the thread's ``Re Pn`` before it.
        rid, mid = self._po()
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)), \
                mock.patch.object(dashboard.threads, "is_threaded", lambda r, projects=None: r == rid), \
                mock.patch.object(dashboard.threads, "reply_text", lambda r, room, t, text: f"Re P7: {text}"), \
                mock.patch.object(dashboard.threads, "note_send", lambda *a, **k: None):
            status, r = http("/api/room/resume", {"roomId": rid, "text": "Ship after 22:00", "key": "kt",
                                                  "thread": "P7", "answers": {"mid": mid, "n": 0}})
            self.assertEqual(status, 200, r)
            self.assertEqual(r["answered"], {"mid": mid, "n": 0})
            status, r = http("/api/room/resume", {"roomId": rid, "text": "and a plain line", "key": "kt2",
                                                  "thread": "P7"})
            self.assertEqual(status, 200, r)
            status, r = http("/api/room/resume", {"roomId": rid, "text": "late", "key": "kt3",
                                                  "thread": "P7", "answers": {"mid": mid, "n": 0}})
            self.assertNotIn("answered", r, "answered already: a plain thread reply")
        self.assertTrue(sent[0][0].startswith("Re “Ship it tonight?”: Ship after 22:00"), sent[0])
        self.assertTrue(sent[1][0].startswith("Re P7: and a plain line"), sent[1])
        self.assertTrue(sent[2][0].startswith("Re P7: late"), sent[2])
        self.assertEqual([s["thread"] for s in sends.view(rid)], ["P7", "P7", "P7"], "the replies stay in the thread")

    def test_a_card_answered_meanwhile_leaves_a_plain_message(self):
        rid, mid = self._po()
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "option": "Yes"})[0], 200)
            status, r = http("/api/room/resume", {"roomId": rid, "text": "and one more thing", "key": "k2",
                                                  "answers": {"mid": mid, "n": 0}})
            self.assertEqual(status, 200, r)
            self.assertNotIn("answered", r)
            for bad in ({"mid": mid, "n": 9}, {"mid": "nope", "n": 0}, {"mid": mid, "n": "x"}, "junk"):
                status, r = http("/api/room/resume", {"roomId": rid, "text": "plain", "key": f"k-{bad}", "answers": bad})
                self.assertEqual(status, 200, r)
                self.assertNotIn("answered", r)
        self.assertTrue(sent[1][0].startswith("and one more thing"), sent[1])
        self.assertNotIn("box", points.load(rid)["asks"][mid]["0"])

    def test_a_refused_send_opens_the_card_again(self):
        rid, mid = self._po()
        with mock.patch.object(dashboard.Handler, "_resume_room", side_effect=dashboard.StartRoomError("no")):
            status, r = http("/api/room/resume", {"roomId": rid, "text": "Yes, ship", "key": "k3",
                                                  "answers": {"mid": mid, "n": 0}})
        self.assertEqual(status, 400, r)
        self.assertNotIn(mid, points.load(rid)["asks"], "refused: the card may be answered again")
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [0, 1])

    def test_a_kept_send_discarded_opens_the_card_again(self):
        rid, mid = self._po()

        def fail(h, room, text="", to="", key="", quiet=False):
            sends.mark(room["id"], [key], "failed", "the agent stopped")
            raise dashboard.StartRoomError("the agent stopped")
        with mock.patch.object(dashboard.Handler, "_resume_room", fail):
            status, r = http("/api/room/resume", {"roomId": rid, "text": "Yes, ship", "key": "k6",
                                                  "answers": {"mid": mid, "n": 0}})
        self.assertEqual((status, r.get("kept")), (400, True), r)
        self.assertTrue(points.load(rid)["asks"][mid]["0"]["box"], "kept for Retry: still the card's answer")
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [1])
        # Discarded (as after a hub restart, from the sends the hub keeps): never sent, the card is open again.
        self.assertTrue(dashboard.discard_pending(rid, "k6"))
        self.assertNotIn(mid, points.load(rid)["asks"])
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [0, 1])

    def test_undo_of_a_read_box_answer_says_sent_by_mistake(self):
        rid, mid = self._po()
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            self.assertEqual(http("/api/room/resume", {"roomId": rid, "text": "Yes, ship", "key": "k4",
                                                       "answers": {"mid": mid, "n": 0}})[0], 200)
            status, r = http("/api/room/ask/undo", {"roomId": rid, "mid": mid, "n": 0})
        self.assertEqual((status, r.get("followUp")), (200, True), r)
        self.assertEqual(sent[1][2], "undo:k4", "the box's own send")
        self.assertIn("I sent it by mistake.", sent[1][0])
        self.assertTrue(points.load(rid)["asks"][mid]["0"]["undone"])

    def test_undo_of_an_unread_team_box_answer_gives_its_words_back(self):
        rid = self.team_room()
        mid = self._ask(rid, [{"question": "Ship it tonight?", "yesno": True}])
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            status, r = http("/api/room/resume", {"roomId": rid, "text": "Yes, after 22:00", "key": "k5",
                                                  "answers": {"mid": mid, "n": 0}})
        self.assertEqual(status, 200, r)
        self.assertEqual(sent[0][1], "claude", "a team: to the card's asker")
        with mock.patch.object(dashboard, "withdraw_send", return_value=True):
            status, r = http("/api/room/ask/undo", {"roomId": rid, "mid": mid, "n": 0})
        self.assertEqual((status, r.get("withdrawn"), r.get("text")), (200, True, "Yes, after 22:00"), r)
        self.assertNotIn(mid, points.load(rid)["asks"], "the card is open again")


PAGE_JS = r"""
const vm = require('vm');
const { code, steps, mid, asks } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const plain = s => String(s ?? '');
(async () => {
  const out = [];
  for (const { act, reply, open } of steps) {
    const posted = [], notes = [];
    const ctx = { esc, attSplit: t => ({ paths: [], words: t }), stripRefBlocks: t => t, withPathAbbrevs: (t, f) => f(),
      ROOM: 'room-po', SOLO_MODE: true, URL, replyKey: () => '', setTimeout: () => 0, ptTicket: () => 0,
      cardTextHtml: esc, hubUrlWords: plain, cardText: s => ({ html: esc(s), words: plain(s), links: [] }), cardWords: plain,
      ROOM_OBJ: { openCards: open.map(n => ({ mid, n, question: asks[n].question })) },
      pointsNote: t => notes.push(t), refresh: async () => posted.push('refresh'),
      postOk: async p => { posted.push(p); return JSON.parse(JSON.stringify(reply)); } };
    vm.createContext(ctx);
    vm.runInContext(code + `
      renderBubbles = () => {};
      pointsChanged = p => { POINTS = p; };
      globalThis.t = { askCardHtml, askSend, askUndo, askClose, askReopen, askUndoOffer, pointMaps,
        setItems: v => { LAST_ITEMS = v; }, points: () => POINTS };`, ctx);
    const T = ctx.t, key = mid + ':0';
    const m = { id: mid, from: 'claude', kind: 'human', text: 'Why it is asked.', ts: Date.now() / 1000, asks };
    T.setItems([m]);
    if (act === 'answer') await T.askSend(key, 'Red', ctx.postOk);
    if (act === 'close') await T.askClose(key);
    if (act === 'undo') { T.askUndoOffer(key); await T.askUndo({ dataset: { ask: key } }); }
    if (act === 'reopen') { T.askUndoOffer(key); await T.askReopen(key); }
    out.push({ act, posted, notes, card: T.askCardHtml(m, asks[0], 2, T.pointMaps(T.points())),
      open: ctx.ROOM_OBJ.openCards.map(c => c.n) });
  }
  console.log(JSON.stringify(out));
})();
"""


class SmallAnswers(_Cards):
    """ED-541: the answers to a card's buttons name the chat and leave its
    messages out, as the answer to a send does (ED-540)."""

    def setUp(self):
        super().setUp()
        self.rid = self.solo_room()
        for i in range(60):
            chatroom.post_message(self.rid, "claude", f"{i} " + "x" * 5000)
        two = [{"label": "Red"}, {"label": "Blue"}]
        self.mid = self._ask(self.rid, [{"question": "Which colour for the door?", "options": two},
                                        {"question": "Which size for the lamp?", "options": two}])
        self.assertGreater(len(json.dumps(chatroom.get_room(self.rid))), 300_000)
        for p in (mock.patch.object(dashboard, "_pty_alive", return_value=True),
                  mock.patch.object(dashboard.Handler, "_page_refusal", return_value=""),
                  mock.patch.object(dashboard.Handler, "_resume_room", self._resume([]))):
            p.start()
            self.addCleanup(p.stop)

    def _small(self, path, **body):
        status, r = http(path, body)
        self.assertEqual((status, r["ok"]), (200, True), r)
        self.assertLess(len(json.dumps(r)), 5000, path)
        self.assertEqual(r.get("room", {"id": self.rid}), {"id": self.rid}, path)
        return r

    def _open(self):
        return [c["n"] for c in asks.open_cards(chatroom.get_room(self.rid))]

    def _steps(self):
        """Each button of a card once, as the page presses them: what the hub
        answered and the open cards before."""
        at, steps = {"roomId": self.rid, "mid": self.mid, "n": 0}, []
        for act, path, more, left, state in (
                ("close", "/api/room/ask/close", {}, [1], "closed"),
                ("reopen", "/api/room/ask/reopen", {}, [0, 1], None),
                ("answer", "/api/room/ask", {"option": "Red"}, [1], "option"),
                ("undo", "/api/room/ask/undo", {}, None, "undone")):
            before = self._open()
            r = self._small(path, **at, **more)
            got = (r["points"]["asks"].get(self.mid) or {}).get("0")
            self.assertTrue(got[state] if state else got is None, (act, got))
            self.assertEqual(r["points"], json.loads(json.dumps(points.view(self.rid))), "what the next read of the chat says")
            if left is not None:
                self.assertEqual(self._open(), left, act)
            steps.append({"act": act, "reply": r, "open": before})
        self.assertTrue(steps[-1]["reply"]["followUp"], "read already: the agent is told")
        return steps

    def test_answer_close_and_undo(self):
        steps = {s["act"]: s["reply"] for s in self._steps()}
        for act in ("close", "answer", "undo"):
            self.assertEqual(steps[act]["room"], {"id": self.rid}, "a page from before may read room.id")
            self.assertTrue(steps[act]["send"]["key"], "the message it added")

    def test_a_refused_answer_and_the_clears_of_the_inbox_and_the_chat(self):
        with mock.patch.object(dashboard.Handler, "_resume_room", side_effect=dashboard.StartRoomError("no")):
            status, r = http("/api/room/ask", {"roomId": self.rid, "mid": self.mid, "n": 0, "option": "Red"})
        self.assertEqual((status, r["error"]), (400, "no"))
        self.assertLess(len(json.dumps(r)), 5000)
        self.assertEqual(self._open(), [0, 1])
        item = {"roomId": self.rid, "mid": self.mid, "n": 0}
        many = self._small("/api/room/ask/close-many", items=[item], quiet=True)
        self.assertEqual((many["closed"], self._open()), ([item], [1]))
        back = self._small("/api/room/ask/reopen-many", batch=many["batch"], items=many["closed"])
        self.assertEqual((back["reopened"], self._open()), ([item], [0, 1]))
        cleared = self._small("/api/room/points/decisions", roomId=self.rid, action="clear")
        self.assertEqual(cleared["points"]["needs"]["decisions"], [])
        self._small("/api/room/points/decisions", roomId=self.rid, action="undo", before=cleared["before"])
        self._small("/api/attention/done", roomIds=[self.rid])

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_page_draws_the_same_from_the_small_answer(self):
        """The page's own functions, given the hub's answers and the same with
        the whole chat in them, as they were."""
        msg = next(m for m in chatroom.get_room(self.rid)["messages"] if m["id"] == self.mid)
        small = self._steps()
        whole = [{**s, "reply": {**s["reply"], "room": chatroom.get_room(self.rid)}} for s in small]

        def page(steps):
            r = subprocess.run([NODE, "-e", PAGE_JS], capture_output=True, encoding="utf-8", timeout=60,
                               input=json.dumps({"code": NOUN + "\n" + fold_block(SRC), "steps": steps,
                                                 "mid": self.mid, "asks": msg["asks"]}))
            self.assertEqual(r.returncode, 0, r.stderr[-3000:])
            return json.loads(r.stdout.strip().splitlines()[-1])
        got = page(small)
        self.assertEqual(got, page(whole))
        by = {g["act"]: g for g in got}
        self.assertEqual([g["posted"] for g in got], [["/api/room/ask/close"], ["/api/room/ask/reopen", "refresh"],
                                                      ["/api/room/ask"], ["/api/room/ask/undo"]])
        self.assertIn("Closed by you", by["close"]["card"])
        self.assertEqual(by["close"]["open"], [1])
        self.assertNotIn("Closed by you", by["reopen"]["card"])
        self.assertIn('data-ask', by["reopen"]["card"])
        self.assertIn("<strong>Red</strong>", by["answer"]["card"])
        self.assertIn("told to ignore", by["undo"]["notes"][0])
        self.assertNotEqual(by["undo"]["card"], by["answer"]["card"])


NODE_JS = r"""
const vm = require('vm');
const { code, pick } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ctx = { esc, attSplit: t => ({ paths: [], words: t }), stripRefBlocks: t => t, withPathAbbrevs: (t, f) => f(),
  ROOM: 'room-po', SOLO_MODE: true, pointsChanged: () => {}, pointsNote: () => {}, URL,
  replyKey: () => '',
  refHref: (room, mid, part) => `/session?room=${room}&msg=${mid}${part ? '&part=' + part : ''}` };
ctx.cardTextHtml = esc; ctx.hubUrlWords = s => String(s ?? ''); ctx.cardText = s => ({ html: esc(s), words: String(s ?? ''), links: [] }); ctx.cardWords = s => String(s ?? '');
vm.createContext(ctx);
vm.runInContext(code + `
  globalThis.t = { parseAsks, askCardHtml, pointMaps, CHAT_NAMES, ASK_TICKS, boxAnswerStrip, askBoxMid,
    setItems: v => { LAST_ITEMS = v; }, setPoints: v => { POINTS = v; } };`, ctx);
const T = ctx.t;
Object.assign(T.CHAT_NAMES, { operator: 'sam', po: 'claude', taskNo: () => null });
const m = { id: 's:1', from: 'claude', kind: 'human', text: pick, ts: Date.now() / 1000 };
const a = T.parseAsks(pick)[0];
const none = T.pointMaps(null);
const out = { multi: !!a.multi };
out.fresh = T.askCardHtml(m, a, 1, none);
T.ASK_TICKS.set('s:1:0', new Set(['CSV', 'XML']));
out.ticked = T.askCardHtml(m, a, 1, none);
const led = (got) => T.pointMaps({ open: 0, planned: 0, delivered: 0, items: [], approvals: [], asks: { 's:1': { '0': got } } });
out.picked = T.askCardHtml(m, a, 1, led({ option: 'CSV; XML', options: ['CSV', 'XML'], comment: 'for the old reports', at: 1 }));
const yn = T.parseAsks('Ask (yes/no): Ship it tonight?')[0];
const box = { option: '', comment: 'After 22:00', box: true, key: 'k1', question: 'Ship it tonight?', at: 1 };
const said = { id: 's:2', from: 'user', text: 'Re “Ship it tonight?”: After 22:00\n\n[point P3]' };
T.setItems([m, said]);
T.setPoints({ asks: { 's:1': { '0': box } } });
out.box = T.askCardHtml({ ...m, text: 'Ask (yes/no): Ship it tonight?' }, yn, 1, led(box));
T.setPoints({ asks: { 's:1': { '0': box } } });
out.strip = T.boxAnswerStrip(said);
out.plain = T.boxAnswerStrip({ id: 's:3', from: 'user', text: 'Re “Ship it tonight?”: something else' });
// The same answer to the same question twice, and one answer the start of
// another: each card has its own balloon, each balloon its own card.
const q = 'Ship it tonight?', A = (comment, at, key) => ({ option: '', comment, box: true, key, question: q, at });
T.setPoints({ asks: { 'a:1': { '0': A('After 22:00', 100, 'k1') }, 'a:5': { '0': A('After 22:00', 500, 'k5') },
  'a:7': { '0': A('Yes', 700, 'k7') }, 'a:8': { '0': A('Yes, but later', 800, 'k8') }, 'a:9': { '0': A('Yes', 900, 'k9') } } });
T.setItems([
  { id: 'u:2', from: 'user', ts: 101, text: 'Re “Ship it tonight?”: After 22:00\n\n[point P3]' },
  { id: 'u:6', from: 'user', ts: 501, text: 'Re “Ship it tonight?”: After 22:00\n\n[point P4]' },
  { id: 'u:71', from: 'user', ts: 701, text: 'Re “Ship it tonight?”: Yes' },
  { id: 'u:81', from: 'user', ts: 801, text: 'Re “Ship it tonight?”: Yes, but later' }]);
out.pairs = { a1: T.askBoxMid('a:1', 0), a5: T.askBoxMid('a:5', 0), a7: T.askBoxMid('a:7', 0), a8: T.askBoxMid('a:8', 0), a9: T.askBoxMid('a:9', 0) };
const mid = t => { const r = T.boxAnswerStrip(t); return r ? /data-ref-msg="([^"]*)"/.exec(r.html)[1] : null; };
out.back = { u6: mid({ id: 'u:6', from: 'user', text: 'Re “Ship it tonight?”: After 22:00\n\n[point P4]' }),
  u81: mid({ id: 'u:81', from: 'user', text: 'Re “Ship it tonight?”: Yes, but later' }),
  pending: mid({ from: 'user', text: 'Re “Ship it tonight?”: Yes\n\n[point P9]' }),
  // A send still pending whose balloon is drawn already: its own key's answer.
  keyed: mid({ from: 'user', sendKey: 'k7', text: 'Re “Ship it tonight?”: Yes\n\n[point P7]' }),
  wrongKey: mid({ from: 'user', sendKey: 'k8', text: 'Re “Ship it tonight?”: Yes' }) };
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class TheCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([NODE, "-e", NODE_JS], input=json.dumps({"code": NOUN + "\n" + fold_block(SRC), "pick": PICK}),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        if r.returncode:
            raise AssertionError(r.stderr[-3000:])
        cls.o = json.loads(r.stdout.strip().splitlines()[-1])

    def test_check_boxes_and_send_with_the_count(self):
        o = self.o
        self.assertTrue(o["multi"])
        self.assertIn("Ask · pick any", o["fresh"])
        self.assertEqual(o["fresh"].count('role="checkbox"'), 3)
        self.assertEqual(o["fresh"].count('data-tick="1"'), 3)
        self.assertRegex(o["fresh"], r'<button type="button" class="qa-send"[^>]*data-multi="1" disabled[^>]*>Send</button>')
        # #408: no comment field; the card's Reply sits after its Send.
        self.assertNotIn("<textarea", o["fresh"])
        self.assertNotIn("qa-cm", o["fresh"])
        self.assertRegex(o["fresh"], r'>Send</button><button type="button" class="qa-reply" data-ask="s:1:0" aria-pressed="false"')
        self.assertRegex(o["ticked"], r'class="qa-send primary"[^>]*>Send \(2\)</button>')
        self.assertEqual(o["ticked"].count('aria-checked="true"'), 2)

    def test_answered_it_lists_the_ticks(self):
        p = self.o["picked"]
        self.assertIn('<span class="qa-dw">You picked:</span> <strong>CSV</strong> · <strong>XML</strong>', p)
        self.assertIn("for the old reports", p)
        self.assertNotIn("<textarea", p)

    def test_a_box_answer_shows_on_the_card_and_on_the_message(self):
        b = self.o["box"]
        self.assertIn('You answered in <a class="msg-link"', b)
        self.assertIn('data-ref-msg="s:2">your message ↓</a>', b)
        self.assertIn("After 22:00", b)
        s = self.o["strip"]
        self.assertTrue(s["text"].startswith("After 22:00"), s)
        self.assertIn('Replies to <a class="card-jump"', s["html"])
        self.assertIn("Ship it tonight? ↑", s["html"])
        self.assertIsNone(self.o["plain"], "words of its own: not the box's answer")

    def test_the_same_words_twice_link_each_to_its_own(self):
        self.assertEqual(self.o["pairs"], {"a1": "u:2", "a5": "u:6", "a7": "u:71", "a8": "u:81", "a9": ""},
                         "in turn, by the whole words: a repeat and a prefix each find their own balloon")
        self.assertEqual(self.o["back"], {"u6": "a:5", "u81": "a:8", "pending": "a:9", "keyed": "a:7", "wrongKey": None},
                         "a balloon names its own card; a send not drawn yet the answer still without one")


if __name__ == "__main__":
    unittest.main()

"""A PO message with questions gives the person a quick-answer row per
question (#163, GitHub issue 7).

* the marker: ``asks.parse`` and the page's ``parseAsks`` read the same asks
  from the same messages — Claude's shape (numbered, bold, options indented),
  Codex's (plain ``Ask:`` and a list), ``(yes/no)``, Yes/No with a
  recommendation, an open ask, ``**Ask:**`` with the question on the next
  line, a sibling bullet, a quoted ask; nothing in a fenced block and nothing
  in a marked message; a final plain question gets the safety card;
* the card: a button per option with the recommended one marked, a comment
  box, settled once answered; a balloon with an open ask is the person's (it
  never folds into Team activity);
* the endpoint: one POST sends one tracked answer quoting its ask, a point
  like any other; the same ask again is a duplicate and sends nothing; a
  refused send takes the answer back; answering one ask leaves the others
  open (the Needs you list);
* attention: a room with open asks is waiting for the person;
* the page in headless Chrome at 1280 and 390 px: a three-ask message draws
  three cards with no sideways scroll; a click sends the option with the
  comment typed, and the card settles; another device sees it answered.

Screenshots go to $ENSEMBLE_SHOTS when it is set.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import asks  # noqa: E402
import attention  # noqa: E402
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import points  # noqa: E402
import sends  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests.test_points import _World, http, turn  # noqa: E402
from tests.test_po_chat_clean import NODE, NOUN, SRC, _turn, fold_block  # noqa: E402

CARD_URL = "http://127.0.0.1:8765/session?room=room-8d56cd21&msg=d6801a1e8ab0&part=ask:0"

# As tests/test_p409_cards.py (a4f83ac): an answer through the hub shows the
# room's points, which read the chat's cards in a thread of their own
# (asks.warm_cards) listing every transcript under dashboard.PROJ_DIR, worked
# out from HOME at import. Unisolated, it listed the person's own
# ~/.claude/projects, and a thread still printing as the run ended can abort it
# (exit 134). The module gets a home and a transcripts folder of its own, and
# each endpoint test waits for its card reads before its files go.
_HOME: tempfile.TemporaryDirectory | None = None
_ENV_BEFORE: dict = {}
_PATCHES: list = []


def _join_cards():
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


THREE = """Three things need you before I merge.

1. **Ask:** Which retention for old transcripts?
   - **30 days** — saves about 2 GB (recommended)
   - **90 days** — what we have now
2. **Ask (yes/no):** Turn on the nightly backup?
3. **Ask:** What else should go into this release?

I carry on with the tests meanwhile."""

FIXTURES = {
    "claude": THREE,
    "codex": "Ask: Should the badge be amber?\n- Yes\n- No (recommended)\n\nAsk: Pick a name\n* Alpha: first\n* Beta - second\n\nDone.",
    "next_line": "**Ask:**\nWhich port should the test hub use?\n\n- 8798\n- 8799",
    "fenced": "Write it so:\n\n```\nAsk: example?\n- a\n```\n\nNo questions here?",
    "sibling": "- Ask: Ship it?\n- Another bullet\n  - nested",
    "quoted": "> Ask (yes/no): Restart tonight?",
    "rec_lead": "Ask: Which one?\n1. Recommended: Keep it — less churn\n2. [x] Drop it",
    "plain": "What do you think? Should we ship on Friday?",
    "safety_options": "Options:\nA. Keep it\nB. Drop it\n\nWhich should I use?",
    "reported_question": "The user asked us this: Should we deploy?",
    "emoji_question": chr(0x1f600) * 100 + "?",
    # Where Python and JS regexes differ (review 1): lone CRs and Unicode line
    # breaks, other spaces, non-ASCII digits, a long label with emoji.
    "breaks": "Ask: Q one?" + chr(13) + chr(13) + chr(10) + "- A" + chr(10) + "- B" + chr(0x2028) + "Ask: Q" + chr(0xa0) + "two?" + chr(0x2029) + "- C",
    "spaces": "Ask:" + chr(0x3000) + "Which" + chr(0x1f) + "one" + chr(0xfeff) + "?\n- **Keep" + chr(0x85) + "it** " + chr(0x2003) + "— less churn",
    "digits": "Ask: Which?\n" + chr(0x661) + ". Not an option\n1. Real",
    "emoji": "Ask: Which name?\n- " + ("Name " + chr(0x1f600)) * 16 + " — long\n- Short",
    # P321 (#351): "Ask: <a card's link>" reminds of that card; it asks nothing.
    "reminder": "Still waiting on you: which Ensemble you used.\n\nAsk: " + CARD_URL,
    "reminder_yesno": "**Ask (yes/no):** " + CARD_URL + "\n\nMore below.",
    "reminder_links": "1. **Ask:** [the card](" + CARD_URL + "), and <" + CARD_URL.replace("ask:0", "ask:1") + ">.",
    "reminder_then_real": "Ask: " + CARD_URL + "\n\nAsk: Which hub sent them?\n- **Main** — devbox\n- **Other**",
    "question_with_link": "Ask: Is " + CARD_URL + " still right?",
    # Only a link, but not to a hub message: still a question (review 1).
    "other_link": "Ask: https://example.org/help",
    # A link to a message, not to one of its cards: still a question (review 2).
    "message_link": "Ask: http://127.0.0.1:8765/session?room=room-12345678&msg=abc",
    # P409: a pick-any card; with one option, a plain one.
    "pick_any": "**Ask (pick any):** Which export formats?\n- CSV\n- JSON (recommended)\n- XML",
    "pick_any_one": "Ask (pick any): Which?\n- Only",
}

NODE_JS = r"""
const vm = require('vm');
const { code, fixtures } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ctx = { esc, attSplit: t => ({ paths: [], words: t }), stripRefBlocks: t => t, withPathAbbrevs: (t, f) => f(),
  ROOM: 'room-po', SOLO_MODE: true, pointsChanged: () => {}, pointsNote: () => {}, URL, replyKey: () => '' };
// The card's words (#238, tests/test_card_text.py): plain here.
ctx.cardTextHtml = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); ctx.hubUrlWords = s => String(s ?? ''); ctx.cardText = s => ({ html: ctx.cardTextHtml(s), links: [] }); ctx.cardWords = s => String(s ?? '');
vm.createContext(ctx);
vm.runInContext(code + `
  globalThis.t = { parseAsks, safetyAsk, askCardHtml, askBodyHtml, openAsks, forCeo, pointMaps, CHAT_NAMES };`, ctx);
const T = ctx.t;
Object.assign(T.CHAT_NAMES, { operator: 'sam', po: 'claude', taskNo: () => null });
const out = { parsed: {} };
for (const [k, v] of Object.entries(fixtures)) out.parsed[k] = JSON.parse(JSON.stringify(T.parseAsks(v)));
out.safety = {};
for (const k of ['plain', 'fenced', 'safety_options', 'reported_question', 'emoji_question']) out.safety[k] = JSON.parse(JSON.stringify(T.safetyAsk(fixtures[k])));
const now = Date.now() / 1000;
const m = { id: 's:1', from: 'claude', kind: 'human', text: fixtures.claude, ts: now - 60 };
const plain = { id: 's:2', from: 'claude', kind: 'digest', text: fixtures.plain, ts: 11 };
const none = T.pointMaps(null);
out.body = T.askBodyHtml(m, none, t => '<p>' + esc(t) + '</p>', null);
out.plainBody = T.askBodyHtml(plain, none, t => t, null);
out.forCeo = [T.forCeo({ ...m, kind: 'digest' }), T.forCeo(plain)];
out.open = T.openAsks(m, none).map(a => a.n);
const P = T.pointMaps({ open: 0, planned: 0, delivered: 0, items: [], approvals: [],
  asks: { 's:1': { '0': { option: '30 days', comment: 'and tell me the size', at: 12 } } } });
out.openAfter = T.openAsks(m, P).map(a => a.n);
out.answered = T.askBodyHtml(m, P, t => t, null);
const A = T.pointMaps({ open: 0, planned: 0, delivered: 0, items: [], approvals: ['s:1'] });
out.approvedOpen = T.openAsks(m, A).map(a => a.n);
// Words of the person's in the chat after it: not waiting any more (age alone ends nothing).
const S = T.pointMaps({ open: 0, planned: 0, delivered: 0, items: [], approvals: [], asksSettledAt: now - 30 });
out.settledOpen = T.openAsks(m, S).length;
out.settledBody = T.askBodyHtml(m, S, t => t, null);
out.ages = [T.openAsks({ ...m, ts: now - 6 * 86400 }, none).length, T.openAsks({ ...m, ts: now - 8 * 86400 }, none).length,
  T.openAsks({ ...m, ts: 0 }, S).length];
// Workflow never closes an unanswered card.
ctx.ROOM_OBJ = { workflow: 'done' };
out.doneOpen = T.openAsks(m, none).length;
out.doneBody = T.askBodyHtml(m, none, t => t, null);
delete ctx.ROOM_OBJ;
ctx.ROOM_OBJ = { workflow: 'inprogress', participants: [{ identity: 'claude', kind: 'agent', role: 'engineer', answeredAt: now }] };
const direct = { ...m, asks: T.parseAsks(fixtures.claude), askAudience: 'user' };
out.poAnsweredOpen = T.openAsks(direct, none).length;
ctx.ROOM_OBJ.reportsToRoom = 'room-other'; // `/api/room` resolves linked rooms even before `/api/projects` loads.
out.taskPoAnsweredOpen = T.openAsks(direct, none).length;
ctx.ROOM_OBJ = { workflow: 'inprogress', participants: [{ identity: 'claude', kind: 'agent', role: 'reviewer' }] };
out.reviewerOpen = T.openAsks(direct, none).length;
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class TheMarker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([NODE, "-e", NODE_JS], input=json.dumps({"code": NOUN + "\n" + fold_block(SRC), "fixtures": FIXTURES}),
                           capture_output=True, text=True, encoding="utf-8", timeout=60)
        if r.returncode:
            raise AssertionError(r.stderr[-3000:])
        cls.o = json.loads(r.stdout.strip().splitlines()[-1])

    def test_the_hub_and_the_page_read_the_same_asks(self):
        for k, text in FIXTURES.items():
            with self.subTest(fixture=k):
                self.assertEqual(self.o["parsed"][k], asks.parse(text))

    def test_the_fallback_matches_the_page(self):
        for k in ("plain", "fenced", "safety_options", "reported_question", "emoji_question"):
            with self.subTest(fixture=k):
                self.assertEqual(self.o["safety"][k], asks.safety(FIXTURES[k]))
        self.assertEqual(self.o["safety"]["reported_question"], [])
        self.assertEqual(len(self.o["safety"]["emoji_question"]), 1)

    def test_what_each_shape_reads_as(self):
        c = asks.parse(FIXTURES["claude"])
        self.assertEqual([a["kind"] for a in c], ["decision", "yesno", "open"])
        self.assertEqual([a["question"] for a in c], ["Which retention for old transcripts?",
                                                      "Turn on the nightly backup?",
                                                      "What else should go into this release?"])
        self.assertEqual(c[0]["options"], [{"label": "30 days", "detail": "saves about 2 GB", "recommended": True},
                                           {"label": "90 days", "detail": "what we have now", "recommended": False}])
        self.assertEqual([o["label"] for o in c[1]["options"]], ["Yes", "No"])
        self.assertEqual(c[2]["options"], [])
        x = asks.parse(FIXTURES["codex"])
        self.assertEqual((x[0]["kind"], x[0]["recommended"]), ("yesno", 1))
        self.assertEqual([(o["label"], o["detail"]) for o in x[1]["options"]], [("Alpha", "first"), ("Beta", "second")])
        n = asks.parse(FIXTURES["next_line"])
        self.assertEqual((n[0]["question"], [o["label"] for o in n[0]["options"]]),
                         ("Which port should the test hub use?", ["8798", "8799"]))
        self.assertEqual(asks.parse(FIXTURES["fenced"]), [])
        self.assertEqual(asks.parse(FIXTURES["plain"]), [])
        s = asks.parse(FIXTURES["sibling"])
        self.assertEqual((s[0]["kind"], [o["label"] for o in s[0]["options"]]), ("yesno", ["Yes", "No"]),
                         "a same-indent bullet is a sibling, not an option: the yes/no question gets Yes and No")
        self.assertEqual(asks.parse(FIXTURES["quoted"])[0]["kind"], "yesno")
        r = asks.parse(FIXTURES["rec_lead"])[0]
        self.assertEqual([(o["label"], o["recommended"]) for o in r["options"]], [("Keep it", True), ("Drop it", False)])
        b = asks.parse(FIXTURES["breaks"])
        self.assertEqual([(a["question"], [o["label"] for o in a["options"]]) for a in b],
                         [("Q one?", ["A", "B"]), ("Q two?", ["C"])])
        sp = asks.parse(FIXTURES["spaces"])[0]
        self.assertEqual((sp["question"], sp["options"][0]["label"]), ("Which one ?", "Keep it"))
        self.assertEqual(asks.parse(FIXTURES["digits"])[0]["kind"], "open", "only 0-9 lead a numbered list")
        e = asks.parse(FIXTURES["emoji"])[0]["options"][0]["label"]
        self.assertEqual(len(e), 80)
        self.assertTrue(e.endswith("…"))

    def test_a_link_only_ask_is_a_reminder_not_a_card(self):
        # P321: the PO ended two replies with "Ask: <the open card's link>";
        # each made a card whose question was the URL.
        self.assertEqual(asks.parse(FIXTURES["reminder"]), [])
        self.assertEqual(asks.parse(FIXTURES["reminder_yesno"]), [])
        self.assertEqual(asks.parse(FIXTURES["reminder_links"]), [])
        self.assertEqual(asks.safety(FIXTURES["reminder"]), [])
        self.assertEqual(asks.of_message({"text": FIXTURES["reminder"]}), [])
        r = asks.parse(FIXTURES["reminder_then_real"])
        self.assertEqual([(a["n"], a["question"], a["kind"], [o["label"] for o in a["options"]]) for a in r],
                         [(0, "Which hub sent them?", "decision", ["Main", "Other"])])
        q = asks.parse(FIXTURES["question_with_link"])
        self.assertEqual(len(q), 1, "words around the link are a question")
        self.assertTrue(asks.links_only(CARD_URL) and asks.links_only(f"`{CARD_URL}`"))
        self.assertFalse(asks.links_only("Which one? " + CARD_URL))
        # Only links to hub messages remind; any other link alone is still asked.
        self.assertEqual([a["question"] for a in asks.parse(FIXTURES["other_link"])], ["https://example.org/help"])
        self.assertTrue(asks.reminder(CARD_URL + ", " + CARD_URL + "."))
        self.assertFalse(asks.reminder("https://example.org/help"))
        self.assertFalse(asks.reminder(CARD_URL + " https://example.org/help"))
        self.assertFalse(asks.reminder("http://127.0.0.1:8765/session?room=room-8d56cd21"))
        self.assertEqual(len(asks.parse(FIXTURES["message_link"])), 1)
        self.assertFalse(asks.reminder(CARD_URL.replace("part=ask:0", "part=file")))

    def test_a_bare_link_is_never_an_asks_title(self):
        self.assertEqual(asks.title(CARD_URL, "claude"), "Question from claude")
        self.assertEqual(asks.title("<" + CARD_URL + ">"), "Question")
        self.assertEqual(asks.title("Ship it?", "claude"), "Ship it?")
        # Any link alone, with the punctuation a URL may hold (review 1).
        for u in ("https://example.org/help", "https://example.org/a;b", "https://example.org/a,b",
                  "[help](https://example.org/a;b)"):
            with self.subTest(url=u):
                self.assertEqual(asks.title(u, "claude"), "Question from claude")
        # A long link the question was cut inside (review 2).
        long = asks.parse("Ask: [help](https://example.org/" + "a" * 210 + ")")
        self.assertEqual(len(long), 1)
        self.assertEqual(asks.title(long[0]["question"], "claude"), "Question from claude")
        self.assertEqual(asks.title("Which one? https://example.org/" + "a" * 210, "claude")[:10], "Which one?")
        with self.assertRaises(ValueError) as e:
            asks.validated([{"question": CARD_URL, "yesno": True}])
        self.assertIn("link it by name", str(e.exception))
        self.assertEqual(len(asks.validated([{"question": "Ship it?", "yesno": True}])), 1)

    def test_the_answer_quotes_its_ask(self):
        a = asks.parse(THREE)[0]
        self.assertEqual(asks.answer_text(a, "30 days", "and the size"),
                         "Re “Which retention for old transcripts?”: 30 days\n\nand the size")
        self.assertEqual(asks.answer_text(a, "", "neither"), "Re “Which retention for old transcripts?”: neither")
        self.assertEqual(asks.check(a, "30 DAYS"), "30 days")
        self.assertIsNone(asks.check(a, "7 days"))

    def test_the_cards(self):
        b = self.o["body"]
        self.assertEqual(b.count('class="qa"'), 3)
        self.assertIn("Ask 1 of 3", b)
        self.assertEqual(len(re.findall(r'class="qa-opt[ "]', b)), 4, "two options, then Yes and No; the open ask has none")
        self.assertIn('class="qa-opt rec"', b)
        self.assertIn('<span class="lz lz-neutral">recommended</span>', b)
        self.assertEqual(b.count("<textarea"), 0, "#408: no comment field; Reply aims the send box")
        self.assertEqual(b.count('class="qa-reply"'), 3)
        self.assertIn("Three things need you", b)
        self.assertIn("I carry on with the tests", b)
        self.assertNotIn("**Ask", b, "the ask's own lines are its card")
        self.assertIn('class="qa"', self.o["plainBody"], "a final plain question gets a safety card")
        self.assertEqual(self.o["forCeo"], [True, True], "a balloon with a safety card is also for the person")

    def test_an_answer_settles_its_card_only(self):
        self.assertEqual(self.o["open"], [0, 1, 2])
        self.assertEqual(self.o["openAfter"], [1, 2])
        a = self.o["answered"]
        self.assertIn("You answered:", a)
        self.assertIn("<strong>30 days</strong>", a)
        self.assertIn("and tell me the size", a)
        self.assertEqual(a.count('class="qa-reply"'), 2, "the answered card has no Reply")
        self.assertIn('aria-pressed="true"', a)
        self.assertEqual(self.o["approvedOpen"], [1, 2], "a thumbs up answers the ask that had a recommendation")

    def test_words_and_age_leave_cards_open(self):
        self.assertEqual(self.o["settledOpen"], 3)
        self.assertEqual(self.o["settledBody"].count('class="qa-reply"'), 3, "the cards still answer")
        self.assertEqual(self.o["ages"], [3, 3, 3], "6 days, 8 days, unknown time: open until answered (issue 11)")
        self.assertEqual(self.o["doneOpen"], 3, "workflow does not close a card")

    def test_a_po_reply_does_not_settle_a_task_direct_user_ask(self):
        self.assertEqual(self.o["poAnsweredOpen"], 3)
        self.assertEqual(self.o["taskPoAnsweredOpen"], 3)
        self.assertEqual(self.o["reviewerOpen"], 0)


class TheEndpoint(_World):
    def setUp(self):
        super().setUp()
        self.addCleanup(_join_cards)

    def _room(self):
        rid = self.solo_room()
        self.add("sid-1", turn("user", "[rotation] You are the PO.", self.t0), turn("assistant", THREE, self.t0 + 2))
        return rid

    def _resume(self, sent):
        def resume(h, room, text="", to="", key="", quiet=False):
            sent.append((text, key))
            sends.mark(room["id"], [key], "delivered")
            return {"delivered": 1}
        return resume

    def test_cold_room_poll_warms_cards_without_reading_them_inline(self):
        rid = self._room()
        old = dashboard._LAST_OPEN_CARDS.pop(rid, None)
        self.addCleanup(lambda: dashboard._LAST_OPEN_CARDS.pop(rid, None))
        if old is not None:
            self.addCleanup(lambda: dashboard._LAST_OPEN_CARDS.__setitem__(rid, old))
        room = chatroom.get_room(rid)
        with mock.patch.object(asks, "cards_ready", return_value=False), \
                mock.patch.object(asks, "warm_cards") as warm, \
                mock.patch.object(asks, "open_cards") as read, \
                mock.patch.object(points, "view", return_value={}):
            self.assertEqual(dashboard._annotate_room_liveness(room, with_points=True)["openCards"], [])
            dashboard._LAST_OPEN_CARDS[rid] = [{"mid": "old"}]
            self.assertEqual(dashboard._annotate_room_liveness(room, with_points=True)["openCards"],
                             [{"mid": "old"}])
            self.assertEqual(warm.call_count, 2)
            read.assert_not_called()
        with mock.patch.object(asks, "cards_ready", return_value=True), \
                mock.patch.object(asks, "open_cards", return_value=[{"mid": "new"}]):
            self.assertEqual(dashboard._annotate_room_liveness(room, with_points=True)["openCards"],
                             [{"mid": "new"}])
            self.assertEqual(dashboard._LAST_OPEN_CARDS[rid], [{"mid": "new"}])

    def test_one_answer_sent_once_and_the_others_stay_open(self):
        rid = self._room()
        sent = []
        body = {"roomId": rid, "mid": "sid-1:1", "n": 0, "option": "30 days", "comment": "and the size"}
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            status, r = http("/api/room/ask", body)
            self.assertEqual(status, 200, r)
            status, r2 = http("/api/room/ask", {**body, "option": "90 days"})
        self.assertEqual((status, r2.get("duplicate"), r2["answer"]["option"]), (200, True, "30 days"))
        self.assertEqual(len(sent), 1)
        text, key = sent[0]
        self.assertEqual(key, "ask:sid-1:1:0")
        self.assertIn("Re “Which retention for old transcripts?”: 30 days\n\nand the size", text)
        led = points.load(rid)
        self.assertEqual(led["asks"]["sid-1:1"]["0"]["option"], "30 days")
        self.assertTrue(any(p["text"].startswith("Re “Which retention") for p in led["points"]), "a point like any other")
        self.assertIn("sid-1:1", r["points"]["asks"])
        room = chatroom.get_room(rid)
        self.assertEqual([a["n"] for a in asks.open_in(room)], [1, 2])

    def test_answers_from_before_two_question_asks_move_to_their_ask(self):
        """#195 review 1: an ask of two questions became two asks, so the asks
        after it moved up one; an answer recorded before keeps its ask."""
        rid = self.solo_room()
        self.add("sid-1", turn("user", "[rotation] You are the PO.", self.t0),
                 turn("assistant", "Ask: Start #4 now? And close #2?\nAsk: Ship it?", self.t0 + 2))
        with points._LOCK:
            led = points.load(rid)
            led["asks"]["sid-1:1"] = {"0": {"option": "Yes", "comment": "", "question": "Start #4 now? And close #2?"},
                                      "1": {"option": "No", "comment": "", "question": "Ship it?"}}
            led["asksKeys"] = 1
            points._save(rid, led)
        self.assertEqual(asks.realign(rid), 1)
        got = points.load(rid)
        self.assertEqual({k: v["option"] for k, v in got["asks"]["sid-1:1"].items()}, {"0": "Yes", "2": "No"})
        self.assertEqual(got["asksKeys"], points.ASKS_KEYS)
        self.assertEqual(asks.realign(rid), 0, "once")
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [1])

    def test_realign_places_each_answer_once(self):
        """Review 2: the same question twice, and an answer with no ask."""
        rid = self.solo_room()
        self.add("sid-1", turn("user", "[rotation] You are the PO.", self.t0),
                 turn("assistant", "Ask: Should I deploy? And notify the team?\nAsk: Should I deploy?", self.t0 + 2))

        def old(answers):
            with points._LOCK:
                led = points.load(rid)
                led["asks"]["sid-1:1"] = {k: {"option": o, "comment": "", "question": q} for k, (o, q) in answers.items()}
                led["asksKeys"] = 1
                points._save(rid, led)

        old({"0": ("No", "Should I deploy? And notify the team?"), "1": ("Yes", "Should I deploy?")})
        self.assertEqual(asks.realign(rid), 1)
        self.assertEqual({k: v["option"] for k, v in points.load(rid)["asks"]["sid-1:1"].items()}, {"0": "No", "2": "Yes"})
        old({"0": ("No", "Something else entirely?")})
        self.assertEqual(asks.realign(rid), 0)
        led = points.load(rid)
        self.assertEqual((led["asksKeys"], list(led["asks"]["sid-1:1"])), (1, ["0"]), "left as it was, tried again later")

    def test_realign_keeps_an_answer_with_its_own_line(self):
        """Review 3: the split gives a question the next Ask: line asks too;
        the answer stays with its own line."""
        rid = self.solo_room()
        self.add("sid-1", turn("user", "[rotation] You are the PO.", self.t0),
                 turn("assistant", "Ask: Should I deploy? And should I notify?\nAsk: And should I notify?", self.t0 + 2))
        with points._LOCK:
            led = points.load(rid)
            led["asks"]["sid-1:1"] = {"1": {"option": "Yes", "comment": "", "question": "And should I notify?"}}
            led["asksKeys"] = 1
            points._save(rid, led)
        self.assertEqual(asks.realign(rid), 1)
        self.assertEqual(list(points.load(rid)["asks"]["sid-1:1"]), ["2"])

    def test_a_wrong_answer_and_a_refused_send(self):
        rid = self._room()
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume([])):
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 0, "option": "7 days"})[0], 400)
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 2})[0], 400, "an open ask needs words")
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 5, "option": "Yes"})[0], 404)
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 1, "option": "yes"},
                                  origin="http://elsewhere.example")[0], 403)
        with mock.patch.object(dashboard.Handler, "_resume_room", side_effect=dashboard.StartRoomError("no")):
            status, r = http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 1, "option": "Yes"})
        self.assertEqual(status, 400)
        self.assertNotIn("1", (points.load(rid)["asks"].get("sid-1:1") or {}), "refused: it may be answered again")

    def test_a_kept_answer_discarded_opens_its_ask_again(self):
        rid = self._room()
        # Nothing takes it: the send fails, kept for Retry, and the ask stays answered.
        with mock.patch.object(dashboard.Handler, "_resume_room", lambda h, room, **k: {}):
            status, r = http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 1, "option": "Yes"})
        self.assertEqual((status, r.get("kept")), (400, True), r)
        self.assertIn("1", r["points"]["asks"]["sid-1:1"], "the reply carries the answer it keeps")
        status, r = http("/api/room/resume", {"roomId": rid, "key": "ask:sid-1:1:1", "discard": True})
        self.assertEqual((status, r.get("discarded")), (200, True), r)
        self.assertNotIn("sid-1:1", points.load(rid)["asks"], "discarded: it may be answered again")
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [0, 1, 2])

    def test_undo_of_a_read_answer_tells_the_agent_to_ignore_it(self):
        """#198: typed into a solo agent's terminal, the answer was read; its
        Undo is a follow-up on the answer's point, and the card says taken back."""
        rid = self._room()
        sent = []
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            self.assertEqual(http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 0, "option": "30 days"})[0], 200)
            pid = points.ask_point(rid, "ask:sid-1:1:0")
            self.assertTrue(pid)
            status, r = http("/api/room/ask/undo", {"roomId": rid, "mid": "sid-1:1", "n": 0})
            self.assertEqual((status, r.get("followUp")), (200, True), r)
            status, r2 = http("/api/room/ask/undo", {"roomId": rid, "mid": "sid-1:1", "n": 0})
            self.assertEqual((status, r2.get("duplicate")), (200, True), "taken back once")
            self.assertEqual(http("/api/room/ask/undo", {"roomId": rid, "mid": "sid-1:1", "n": 1})[0], 404)
            self.assertEqual(http("/api/room/ask/undo", {"roomId": rid, "mid": "sid-1:1", "n": 0},
                                  origin="http://elsewhere.example")[0], 403)
        self.assertEqual(len(sent), 2)
        text, key = sent[1]
        self.assertEqual(key, "undo:ask:sid-1:1:0")
        self.assertEqual(text, f"Re {pid}: Ignore my previous answer to {pid}, I clicked it by mistake.\n\n[point {pid}]",
                         "a follow-up on the answer's own point")
        got = points.load(rid)["asks"]["sid-1:1"]["0"]
        self.assertEqual(got["option"], "30 days", "still answered")
        self.assertTrue(got["undone"])
        self.assertTrue(r["points"]["asks"]["sid-1:1"]["0"].get("undone"), "the reply carries it for the card")

    def _team_answer(self, rid, mid="m-ask", n=0):
        """A quick answer posted to a team's chat, confirmed with its message."""
        key = f"ask:{mid}:{n}"
        text = "Re “Ship it?”: Yes"
        posted = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, text, to="claude")
        sends.accept(rid, key, text, to="claude")
        sends.mark(rid, [key], "confirmed", mid=posted["message"]["id"])
        with points._LOCK:
            led = points.load(rid)
            led["asks"].setdefault(mid, {})[str(n)] = {"option": "Yes", "comment": "", "question": "Ship it?"}
            points._save(rid, led)
        return key, posted["message"]["id"]

    def test_undo_of_an_unread_team_answer_takes_it_back(self):
        rid = self.team_room()
        key, msg_id = self._team_answer(rid)
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent := [])):
            status, r = http("/api/room/ask/undo", {"roomId": rid, "mid": "m-ask", "n": 0})
        self.assertEqual((status, r.get("withdrawn")), (200, True), r)
        self.assertEqual(sent, [], "nothing to tell: nobody read it")
        self.assertNotIn(msg_id, [m["id"] for m in chatroom.get_room(rid, public=False)["messages"]])
        self.assertIsNone(sends.get(rid, key))
        self.assertNotIn("m-ask", points.load(rid)["asks"], "the ask is open again")

    def test_a_team_answer_read_by_its_agent_is_not_withdrawn(self):
        rid = self.team_room()
        key, msg_id = self._team_answer(rid)
        chatroom.read_new_for(rid, "codex")
        # The reviewer reading the chat does not count: the answer was to claude.
        self.assertTrue(dashboard.withdraw_send(rid, key))
        key, msg_id = self._team_answer(rid, mid="m-two")
        chatroom.read_new_for(rid, "claude")
        self.assertFalse(dashboard.withdraw_send(rid, key))
        self.assertIn(msg_id, [m["id"] for m in chatroom.get_room(rid, public=False)["messages"]])
        self.assertEqual(sends.get(rid, key)["state"], "confirmed")
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent := [])):
            status, r = http("/api/room/ask/undo", {"roomId": rid, "mid": "m-two", "n": 0})
        self.assertEqual((status, r.get("followUp")), (200, True), r)
        self.assertEqual(len(sent), 1)
        self.assertIn("Ignore my previous answer to “Ship it?”, I clicked it by mistake.", sent[0][0],
                      "no point made here: it quotes the question")
        self.assertTrue(points.load(rid)["asks"]["m-two"]["0"]["undone"])

    def test_an_answer_held_by_a_resume_is_taken_back(self):
        """A stopped task's answer waits in its resume's queue: under way, or
        failed (kept for Retry). Not typed yet, so Undo takes it back."""
        rid = self._room()
        self.addCleanup(dashboard._RESUMES.pop, rid, None)
        for state in ("failed", "resuming"):
            with self.subTest(state=state):
                key = f"ask:sid-1:1:{0 if state == 'failed' else 1}"
                sends.accept(rid, key, "Re “Q”: Yes")
                res = dashboard._Resume(rid)
                res.state = state
                res.queue = [{"text": "Re “Q”: Yes", "key": key, "at": time.time()},
                             {"text": "another", "key": "k-other", "at": time.time()}]
                dashboard._RESUMES[rid] = res
                self.assertTrue(dashboard.withdraw_send(rid, key))
                self.assertEqual([it["key"] for it in res.queue], ["k-other"], "the others stay")
                self.assertIsNone(sends.get(rid, key))
                self.assertFalse(dashboard.withdraw_send(rid, key), "once")
                # The last one taken from a failed resume ends it; one under way goes on.
                res.queue = [{"text": "x", "key": key, "at": time.time()}]
                sends.accept(rid, key, "x")
                self.assertTrue(dashboard.withdraw_send(rid, key))
                self.assertEqual(rid in dashboard._RESUMES, state == "resuming")
                dashboard._RESUMES.pop(rid, None)
        # Typed in already (posted): the queue no longer has it to give back.
        res = dashboard._Resume(rid)
        res.queue = [{"text": "x", "key": "ask:sid-1:1:2", "at": time.time(), "posted": True}]
        dashboard._RESUMES[rid] = res
        sends.accept(rid, "ask:sid-1:1:2", "x")
        self.assertFalse(dashboard.withdraw_send(rid, "ask:sid-1:1:2"))
        self.assertEqual(len(res.queue), 1)

    def test_words_in_the_chat_leave_unanswered_cards_waiting(self):
        rid = self._room()
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume([])):
            http("/api/room/ask", {"roomId": rid, "mid": "sid-1:1", "n": 0, "option": "30 days"})
            self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [1, 2])
            self.assertEqual(http("/api/room/resume", {"roomId": rid, "text": "1. yes 2. nothing else", "key": "k9"})[0], 200)
        self.assertEqual([a["n"] for a in asks.open_cards(chatroom.get_room(rid))], [1, 2])
        # P396: words in the chat answer no card: both still wait on the person.
        self.assertEqual([a["n"] for a in asks.open_in(chatroom.get_room(rid))], [1, 2])
        self.assertGreater(points.view(rid)["asksSettledAt"], self.t0 + 2)

    def test_a_command_or_a_refused_send_does_not_end_the_wait(self):
        rid = self._room()
        with mock.patch.object(dashboard.Handler, "_resume_room", self._resume([])):
            self.assertEqual(http("/api/room/resume", {"roomId": rid, "text": "/compact", "key": "k1"})[0], 200)
        self.assertEqual(len(asks.open_in(chatroom.get_room(rid))), 3, "a command is not words of theirs")
        with mock.patch.object(dashboard.Handler, "_resume_room", lambda h, room, **k: {}):
            status, r = http("/api/room/resume", {"roomId": rid, "text": "not now", "key": "k2"})
        self.assertEqual(status, 400, r)
        self.assertEqual(len(asks.open_in(chatroom.get_room(rid))), 3, "a send that did not go settles nothing")
        self.assertFalse(points.view(rid).get("asksSettledAt"))

    def test_a_done_task_keeps_unanswered_cards_open(self):
        rid = self._room()
        room = chatroom.get_room(rid)
        asks.forget()
        self.assertEqual(list(asks.open_by_room([room])), [rid])
        asks.forget()
        done = {**room, "workflow": "done"}
        self.assertEqual(list(asks.open_by_room([done])), [], "Done leaves Needs you")
        self.assertEqual([a["n"] for a in asks.open_cards(done)], [0, 1, 2])

    def test_close_notifies_asker_and_undo_reopens(self):
        rid = self._room()
        sent = []
        with mock.patch.object(dashboard, "_pty_alive", return_value=True), \
                mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            status, r = http("/api/room/ask/close", {"roomId": rid, "mid": "sid-1:1", "n": 0})
            self.assertEqual(status, 200, r)
            self.assertTrue(points.load(rid)["asks"]["sid-1:1"]["0"]["closed"])
            self.assertEqual([c["n"] for c in asks.open_cards(chatroom.get_room(rid))], [1, 2])
            self.assertEqual(http("/api/room/ask/close", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 409)
            status, r = http("/api/room/ask/reopen", {"roomId": rid, "mid": "sid-1:1", "n": 0})
            self.assertEqual(status, 200, r)
        self.assertIn('[asks] The CEO closed your question "Which retention for old transcripts?" without an answer.', sent[0][0])
        self.assertEqual([c["n"] for c in asks.open_cards(chatroom.get_room(rid))], [0, 1, 2])

    def test_each_close_and_reopen_has_a_new_notice_key(self):
        rid = self._room()
        sent = []
        card = {"roomId": rid, "mid": "sid-1:1", "n": 0}
        with mock.patch.object(dashboard, "_pty_alive", return_value=True), \
                mock.patch.object(dashboard.Handler, "_resume_room", self._resume(sent)):
            for _ in range(2):
                self.assertEqual(http("/api/room/ask/close", card)[0], 200)
                close_key = points.load(rid)["asks"]["sid-1:1"]["0"]["noticeKey"]
                self.assertEqual(sent[-1][1], close_key)
                self.assertEqual(http("/api/room/ask/reopen", card)[0], 200)
                self.assertEqual(sent[-1][1], "reopen:" + close_key)
        self.assertEqual(len(sent), 4)
        self.assertNotEqual(sent[0][1], sent[2][1])
        self.assertNotEqual(sent[1][1], sent[3][1])

    def test_failed_notice_rolls_back_close_after_undo_deadline(self):
        rid = self._room()

        def fail(*args, **kwargs):
            points.refresh_close_ask_time(rid, "sid-1:1", 0, now=100)
            return 500, {"error": "notice_failed"}

        with mock.patch.object(dashboard, "_pty_alive", return_value=True), \
                mock.patch.object(dashboard.Handler, "_room_resume", side_effect=fail):
            self.assertEqual(http("/api/room/ask/close", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 500)
        self.assertNotIn("sid-1:1", points.load(rid)["asks"])
        self.assertEqual([c["n"] for c in asks.open_cards(chatroom.get_room(rid))], [0, 1, 2])

    def test_close_undo_expires(self):
        rid = self._room()
        self.assertIsNone(points.close_ask(rid, "sid-1:1", 0, "Question?", now=100))
        self.assertFalse(points.unclose_ask(rid, "sid-1:1", 0, now=111))
        self.assertTrue(points.load(rid)["asks"]["sid-1:1"]["0"]["closed"])

    def test_the_record_says_who_closed_the_card(self):
        rid = self._room()
        with mock.patch.object(dashboard, "_pty_alive", return_value=False):
            self.assertEqual(http("/api/room/ask/close", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 200)
        points.close_ask(rid, "sid-1:1", 1, "Question?", hub_why="over")
        points.close_asks(rid, [("sid-1:1", 2, "Question?")], "close-many:t")
        got = points.view(rid)["asks"]["sid-1:1"]
        self.assertEqual([(got[n]["closedBy"], got[n].get("closedWhy")) for n in ("0", "1", "2")],
                         [("person", None), ("hub", "over"), ("person", None)])

    def test_undo_never_reopens_a_card_the_hub_closed(self):
        rid = self._room()
        points.close_ask(rid, "sid-1:1", 0, "Question?", hub_why="over")
        self.assertEqual(http("/api/room/ask/reopen", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 409)
        self.assertTrue(points.load(rid)["asks"]["sid-1:1"]["0"]["closed"])

    def test_close_undo_starts_after_notification_finishes(self):
        rid = self._room()
        points.close_ask(rid, "sid-1:1", 0, "Question?", now=100)
        self.assertTrue(points.refresh_close_ask_time(rid, "sid-1:1", 0, now=120))
        self.assertTrue(points.unclose_ask(rid, "sid-1:1", 0, now=129))

    def test_close_of_stopped_task_does_not_start_its_agent(self):
        rid = self._room()
        with mock.patch.object(dashboard, "_hub_task_room", return_value=True), \
                mock.patch.object(dashboard, "_pty_alive", return_value=False), \
                mock.patch.object(dashboard.Handler, "_resume_room", side_effect=AssertionError("started")):
            status, result = http("/api/room/ask/close", {"roomId": rid, "mid": "sid-1:1", "n": 0})
            self.assertEqual(status, 200, result)
            self.assertTrue(result["askerStopped"])
            self.assertEqual(http("/api/room/ask/reopen", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 200)
        self.assertEqual([a["n"] for a in asks.open_cards(chatroom.get_room(rid))], [0, 1, 2])

    def test_close_of_stopped_po_does_not_start_its_agent(self):
        rid = self._room()
        with mock.patch.object(dashboard, "_hub_task_room", return_value=False), \
                mock.patch.object(dashboard, "_pty_alive", return_value=False), \
                mock.patch.object(dashboard.Handler, "_resume_room", side_effect=AssertionError("started")):
            status, result = http("/api/room/ask/close", {"roomId": rid, "mid": "sid-1:1", "n": 0})
            self.assertEqual(status, 200, result)
            self.assertTrue(result["askerStopped"])
            self.assertEqual(http("/api/room/ask/reopen", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 200)
        self.assertEqual([a["n"] for a in asks.open_cards(chatroom.get_room(rid))], [0, 1, 2])

    def test_reopen_expiring_during_request_does_not_notify(self):
        rid = self._room()
        points.close_ask(rid, "sid-1:1", 0, "Question?")
        with mock.patch.object(points, "unclose_ask", return_value=False), \
                mock.patch.object(dashboard.Handler, "_resume_room", side_effect=AssertionError("not reopened")):
            self.assertEqual(http("/api/room/ask/reopen", {"roomId": rid, "mid": "sid-1:1", "n": 0})[0], 409)

    def test_a_room_with_open_asks_waits_for_the_person(self):
        rid = self._room()
        summary = chatroom.get_room(rid)
        asks.forget()
        quiet = lambda *a, **k: None   # noqa: E731
        with mock.patch.object(attention, "_room_summaries", return_value=[summary]), \
                mock.patch.object(attention, "_claude_status_by_session", return_value={}), \
                mock.patch.object(attention, "_stall_seconds", return_value=600), \
                mock.patch.object(attention, "_evidence", return_value={"alive": True}), \
                mock.patch.object(attention, "_classify_agent", quiet), \
                mock.patch.object(attention, "_duplicate_ptys", quiet), \
                mock.patch.object(attention, "_room_level", quiet), \
                mock.patch.object(dashboard, "load_session_projects", return_value={}), \
                mock.patch.object(dashboard, "load_projects", return_value=[]), \
                mock.patch.object(dashboard, "load_labels", return_value={}):
            items = attention._items()
        self.assertEqual(len(items), 1, items)
        it = items[0]
        self.assertEqual((it["state"], it["askKind"], it["openAsks"]), ("waiting_for_you", "asks", 3))
        self.assertEqual(it["reason"], "claude asked you 3 questions: “Which retention for old transcripts?” and more")


# ---- the page in headless Chrome -----------------------------------------------

CDP_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function main() {
  const udd = chromeProfile(A);
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + udd, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--hide-scrollbars', '--window-size=1280,800', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const wsUrl = await new Promise((res, rej) => {
    let buf = ''; ch.stderr.on('data', d => { buf += d; const m = buf.match(/DevTools listening on (ws:\S+)/); if (m) res(m[1]); });
    ch.on('exit', c => rej(new Error('chrome exited ' + c))); setTimeout(() => rej(new Error('no devtools ' + buf)), 20000);
  });
  const ws = new WebSocket(wsUrl); let id = 0; const waits = new Map();
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && waits.has(m.id)) { const w = waits.get(m.id); waits.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } };
  const send = (method, params = {}, sessionId) => { const i = ++id; return new Promise((res, rej) => { waits.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); }); };
  const out = {};
  try {
    for (const [w, h, mob, n, opt] of A.views) {
      const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
      const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
      await send('Page.enable', {}, sessionId);
      await send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: mob }, sessionId);
      if (mob) await send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, sessionId);
      const evalIn = async expr => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
      const until = async (expr, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
      const shot = async name => { if (!A.shots) return; const r = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, sessionId); fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
      await send('Page.navigate', { url: A.base + '/session?room=' + A.po }, sessionId);
      // A PO's asks are in the chat itself (#234: the whole conversation but thread replies).
      await until('document.querySelectorAll("#msgs .qa").length >= ' + A.need);
      await sleep(400);
      const look = () => evalIn(`(() => ({ cards: document.querySelectorAll('#msgs .qa').length, done: [...document.querySelectorAll('#msgs .qa')].map(c => c.classList.contains('done')),
        scrollX: document.documentElement.scrollWidth - innerWidth,
        inside: [...document.querySelectorAll('#msgs .qa, #msgs .qa-opt, #msgs .qa-reply')].every(e => { const r = e.getBoundingClientRect(), b = e.closest('.msg').getBoundingClientRect(); return r.left >= b.left - 1 && r.right <= b.right + 1; }),
        heights: [...document.querySelectorAll('#msgs .qa:not(.done) .qa-opt, #msgs .qa:not(.done) .qa-send')].map(e => Math.round(e.getBoundingClientRect().height)),
        labels: [...document.querySelectorAll('#msgs .qa')].map(c => [...c.querySelectorAll('.qa-opt')].map(b => b.dataset.opt)),
        coarse: matchMedia('(pointer: coarse)').matches }))()`);
      const o = { before: await look() };
      await evalIn(`document.querySelector('#msgs .qa').scrollIntoView({ block: 'start' }); 0`);
      await sleep(200);
      await shot(`asks-${w}-open`);
      // A redraw, then the option: it goes, once.
      await evalIn(`renderBubbles(LAST_ITEMS); 0`);
      await evalIn(`[...document.querySelectorAll('#msgs .qa')[${n}].querySelectorAll('.qa-opt')].find(b => b.dataset.opt === ${JSON.stringify(opt)}).click(); 0`);
      await until(`document.querySelectorAll('#msgs .qa')[${n}].classList.contains('done') && !document.querySelectorAll('#msgs .qa')[${n}].classList.contains('busy')`);
      await sleep(300);
      o.after = await look();
      o.card = await evalIn(`(() => { const c = document.querySelectorAll('#msgs .qa')[${n}]; return { text: c.querySelector('.qa-done').textContent,
        disabled: [...c.querySelectorAll('.qa-opt')].every(b => b.disabled), pressed: [...c.querySelectorAll('.qa-opt[aria-pressed="true"]')].map(b => b.dataset.opt) }; })()`);
      await shot(`asks-${w}-answered`);
      out[w] = o;
      await send('Target.closeTarget', { targetId });
    }
  } finally {
    try { await send('Browser.close'); } catch (e) {}
    ch.kill();
  }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


class ChromePage(unittest.TestCase):
    """A PO message (TEXT) on a throwaway hub, opened in headless Chrome at
    each of VIEWS (width, height, mobile, card, option to click); a class with
    no tests of its own runs nothing."""
    TEXT = THREE
    NEED = 3
    VIEWS = [[1280, 800, False, 0, "30 days"], [390, 844, True, 1, "Yes"]]
    PORT = 0

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-asks-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        root = base / "EnsembleProjects"
        root.mkdir()
        (base / "transcripts" / "C--po").mkdir(parents=True)
        (base / "cs").mkdir()
        cls.sent = []

        def resume(h, room, text="", to="", key="", quiet=False):
            cls.sent.append((text, key))
            sends.mark(room["id"], [key], "delivered")
            return {"delivered": 1}

        for p in [
            mock.patch.object(dashboard, "PROJECTS_ROOT", root),
            mock.patch.object(dashboard, "DASHBOARD_DIR", state),
            mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
            mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
            mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
            mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
            mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
            mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
            mock.patch.object(dashboard, "operator_name", return_value="sam"),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            mock.patch.object(dashboard.Handler, "_resume_room", resume),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]:
            p.start()
            cls.addClassCleanup(p.stop)
        points._CACHE.clear(); points._SYNCED.clear(); points._SCANNED.clear(); points._ADOPT_SEEN.clear()
        ok, proj, _ = dashboard.register_project("Motors")
        assert ok, proj
        po = chatroom.create_room("PO", [{"identity": "claude", "agent": "claude", "role": "Product owner", "sessionId": "po-sid"}])
        cls.po = po["id"]
        room = chatroom.get_room(cls.po, public=False)
        room["mode"] = "solo"
        chatroom.update_room(room)
        dashboard.assign_session_project(cls.po, proj["id"])
        ok, why = dashboard.set_project_po(proj["id"], cls.po)
        assert ok, why
        t0 = time.time() - 600
        texts = cls.TEXT if isinstance(cls.TEXT, list) else [cls.TEXT]
        lines = [_turn("user", "[rotation] You are the PO of Motors. Read PO-HANDOVER.md.", t0)] + \
            [_turn("assistant", t, t0 + 5 + k) for k, t in enumerate(texts)]
        (base / "transcripts" / "C--po" / "po-sid.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        try:
            server = ThreadingHTTPServer(("127.0.0.1", cls.PORT), dashboard.Handler)
        except OSError:     # the port is taken by another test hub: any free one
            server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        server.daemon_threads = True
        server.handle_error = lambda *a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{server.server_address[1]}",
                "po": cls.po, "shots": shots, "need": cls.NEED, "views": cls.VIEWS}
        script = base / "asks_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        cls.led = points.load(cls.po)
        cls.addClassCleanup(cls.tmp.cleanup)


@unittest.skipUnless(NODE and CHROME, "node and Chrome are needed")
class InChrome(ChromePage):

    def test_three_cards_that_fit(self):
        for w in ("1280", "390"):
            with self.subTest(width=w):
                o = self.got[w]
                self.assertEqual(o["before"]["cards"], 3)
                self.assertLessEqual(o["before"]["scrollX"], 1, "nothing wider than the screen")
                self.assertTrue(o["before"]["inside"], "every card inside its balloon")
                self.assertLessEqual(o["after"]["scrollX"], 1)
                if w == "390" and o["before"]["coarse"]:
                    self.assertTrue(all(h >= 44 for h in o["before"]["heights"]), o["before"]["heights"])

    def test_a_click_sends_the_option_once(self):
        self.assertEqual([k for _, k in self.sent], ["ask:po-sid:1:0", "ask:po-sid:1:1"])
        self.assertTrue(self.sent[0][0].startswith("Re “Which retention for old transcripts?”: 30 days"), self.sent[0][0])
        self.assertTrue(self.sent[1][0].startswith("Re “Turn on the nightly backup?”: Yes"), self.sent[1][0])
        self.assertNotIn("page", self.sent[0][0] + self.sent[1][0])
        self.assertEqual(set(self.led["asks"]["po-sid:1"]), {"0", "1"})

    def test_the_card_settles_and_another_device_sees_it(self):
        o = self.got["1280"]
        self.assertEqual(o["after"]["done"], [True, False, False])
        self.assertTrue(o["card"]["disabled"])
        self.assertEqual(o["card"]["pressed"], ["30 days"])
        self.assertIn("Sent: 30 days · Undo", o["card"]["text"], "sent from this page: Undo for 10 s (#198)")
        m = self.got["390"]
        self.assertEqual(m["before"]["done"], [True, False, False], "the second page sees the first answer")
        self.assertEqual(m["after"]["done"], [True, True, False])
        self.assertEqual(m["card"]["pressed"], ["Yes"])


if __name__ == "__main__":
    unittest.main()

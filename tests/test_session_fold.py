"""A long conversation in the chat page (session.html) folds its history.

The folding logic runs in Node, taken from the page, and these check that:

* the latest exchange is drawn in full: at least the last 10 balloons, and back
  to the person's own last message when that is within 25;
* rotation lines are landmarks, never folded and never counted;
* scrolled up, no full balloon folds, whether messages arrive, a long
  transcript's window slides or a comment goes; at the end the fold moves down;
* a balloon the reader opened, or the one balloon holding a comment's passage,
  stays open; scrolling back to the end folds again;
* another solo session's turns are other balloons, even at the same place;
* sending while scrolled up leaves the view where it is;
* reopening a task panel takes its chat to the latest message;
* a folded row's first line is plain text;
* patching the chat keeps every element that did not change, even when it
  moved, so links and selections survive a poll.

Skipped without Node.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "session.html").read_text(encoding="utf-8").replace("\r\n", "\n")
# The word for a board (static/noun.js): the page code below calls noun()/nounText().
NOUN = (Path(__file__).resolve().parent.parent / "static" / "noun.js").read_text(encoding="utf-8")
ATTACH = (ROOT / "static" / "attach.js").read_text(encoding="utf-8").replace("\r\n", "\n")
NODE = shutil.which("node")


def js_function(src: str, name: str) -> str:
    m = re.search(rf"^(?:async )?function {name}\(", src, re.M)
    assert m, f"{name} not found in session.html"
    return src[m.start():src.index("\n}\n", m.start()) + 3]


def js_line(src: str, start: str) -> str:
    at = src.index(start)
    return src[at:src.index("\n", at) + 1]


def fold_block(src: str) -> str:
    return src[src.index("// ---- Folding a long conversation -"):src.index("// ---- Folding a long conversation: end")]


JS = r"""
const vm = require('vm');
const { code, showPending, scrolled } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
class Node {
  constructor(h) { this._html = h; this.parent = null; }
  get nextElementSibling() { const k = this.parent.kids; return k[k.indexOf(this) + 1] || null; }
  remove() { const k = this.parent.kids; k.splice(k.indexOf(this), 1); this.parent = null; }
}
class Box {
  constructor() { this.kids = []; this.created = 0; }
  get children() { return this.kids.slice(); }
  get firstElementChild() { return this.kids[0] || null; }
  insertBefore(n, ref) {
    if (n.parent) n.remove();
    n.parent = this;
    const i = ref ? this.kids.indexOf(ref) : this.kids.length;
    this.kids.splice(i, 0, n);
  }
}
const box = new Box();
const ctx = { document: { createElement: () => ({ set innerHTML(h) { box.created++; this.content = { firstElementChild: new Node(h) }; } }) } };
vm.createContext(ctx);
vm.runInContext(code + `
  globalThis.t = { foldStart, foldPlan, foldLine, foldHeld, foldKey, soloItems, patchChildren };`, ctx);
const { foldStart, foldPlan, foldLine, foldHeld, foldKey, soloItems, patchChildren } = ctx.t;
const msgs = (n, users = []) => Array.from({ length: n }, (_, i) => ({ id: 'm' + i, from: users.includes(i) ? 'user' : 'claude', text: 't' + i }));
const out = {};
out.noUser = foldStart(msgs(30));
out.userWithin = foldStart(msgs(30, [12]));
out.userTooFar = foldStart(msgs(30, [2]));
out.userInLatest = foldStart(msgs(30, [15, 25]));
out.short = foldStart(msgs(5));
out.empty = foldStart([]);
const withLine = msgs(30); withLine.splice(25, 0, { id: 'rot1', divider: { n: 1 } });
out.landmark = foldStart(withLine);
out.landmarkPlan = foldPlan(withLine, { base: null, open: new Set() }, true, null);

const fold = { base: null, open: new Set() };
const count = p => p.filter(x => x === 'full').length;
const firstFull = p => p.indexOf('full');
let p = foldPlan(msgs(30), fold, true, null);
out.first = [count(p), firstFull(p)];
p = foldPlan(msgs(35), fold, false, null);
out.scrolledUp = [count(p), firstFull(p)];
p = foldPlan(msgs(35), fold, true, null);
out.atEnd = [count(p), firstFull(p)];
// A long transcript's window slid while scrolled up: the first full balloon
// (m20) left it, and the full ones that are still there stay full.
const slide = { base: null, open: new Set() };
foldPlan(msgs(30), slide, true, null);
p = foldPlan(msgs(150).slice(25), slide, false, null);
out.slid = [p.slice(0, 5), count(p)];
// Nothing drawn before is still there: worked out again.
out.replaced = count(foldPlan(msgs(300).slice(200), slide, false, null));
fold.open.add('m3');
const opened = foldPlan(msgs(35), fold, true, m => m.id === 'm7');
out.opened = [opened[3], opened[7], opened[8]];
// The comment on m7 went while scrolled up: m7 stays open until the end.
out.heldGoneUp = foldPlan(msgs(35), fold, false, null)[7];
out.heldGoneEnd = foldPlan(msgs(35), fold, true, null)[7];
// Fold pressed on an opened balloon while scrolled up: it folds.
fold.open.delete('m3');
out.foldedAgain = foldPlan(msgs(35), fold, false, null)[3];

// Solo turns: another session's turn at the same place is another balloon.
const turns = (n, tag) => Array.from({ length: n }, (_, i) => ({ role: i % 2 ? 'assistant' : 'user', text: 'the ' + tag + i }));
const sw = { base: null, open: new Set() };
foldPlan(soloItems(turns(20, 'A'), 'A', 'po', 120), sw, true, null);
out.switched = count(foldPlan(soloItems(turns(120, 'B'), 'B', 'po', 120), sw, false, null));
const sw1 = { base: null, open: new Set() };
foldPlan(soloItems(turns(40, 'A'), 'A', 'po', 120), sw1, true, null);
out.switchedToOne = foldPlan(soloItems(turns(1, 'C'), 'C', 'po', 120), sw1, false, null);
// A second rotation: the third balloon is B's now, and the one opened in A's
// window does not open it; B's turns keep their ids above the line.
const rotA = soloItems(turns(80, 'A'), 'A', 'po', 60), curB = soloItems(turns(30, 'B'), 'B', 'po', 120);
const rot = { base: null, open: new Set([foldKey(rotA[3], 3)]) };
const line = n => ({ id: 'rot' + n, divider: { n } });
foldPlan(rotA.concat([line(1)], curB), rot, true, null);
const prevB = soloItems(turns(30, 'B'), 'B', 'po', 60), curC = soloItems(turns(4, 'C'), 'C', 'po', 120);
const second = foldPlan(prevB.concat([line(2)], curC), rot, true, null);
out.secondRotation = { third: second[3], idsKept: prevB.every((m, i) => m.id === curB[i].id) };
// A comment made on A's sixth turn, then A rotates out: B's sixth turn holds
// the same word, and only A's turn is held.
const liveA = soloItems(turns(30, 'A'), 'A', 'po', 120);
const cA = { mid: liveA[5].id, from: liveA[5].from, quote: 'the' };
const afterRot = soloItems(turns(30, 'A'), 'A', 'po', 60).concat([line(1)], soloItems(turns(30, 'B'), 'B', 'po', 120));
out.commentAfterRotation = [...foldHeld(afterRot, [cA])];
// A comment on a common word holds one balloon, not every one holding it.
const common = Array.from({ length: 30 }, (_, i) => ({ id: 'm' + i, from: i % 3 ? 'claude' : 'codex', text: 'the note ' + i }));
out.heldOne = [...foldHeld(common, [{ mid: 'm5', from: 'claude', quote: 'the' }])];
out.heldMoved = [...foldHeld(common, [{ mid: 'm999', from: 'codex', quote: 'the' }])];
out.heldNobody = [...foldHeld(common, [{ mid: '', from: 'ghost', quote: 'note 7' }])];
out.heldNone = [...foldHeld(common, [{ mid: 'm1', from: 'claude', quote: 'absent' }, { quote: '' }])];

// Scrolling back to the end draws the chat again, once.
{
  const sbox = { clientHeight: 500, scrollTop: 0, scrollHeight: 5000, children: [] };
  let renders = 0;
  // The draw waits for the scroll to settle (#387): the settle timer runs by hand.
  let due = null;
  const sctx = { $: () => sbox, renderBubbles: () => { renders++; }, showLatest: () => {}, readTick: () => {}, roomHasOlder: () => false,
    THREADED: false, THR_BEFORE: 0, THR_AFTER: 0, ROOM_WIN: null, SOLO_MODE: false, SOLO_WIN: null, SOLO_MORE: false, DRAW_HELD: false,
    Date, setTimeout: f => { due = f; return 1; }, clearTimeout: () => { due = null; } };
  vm.createContext(sctx);
  vm.runInContext(`var STICK = false, LAST_ITEMS = [1], SEEN = null, NEW_N = 3, USER_SCROLL_T = -Infinity, SCROLL_T = -Infinity, END_DUE = false, SETTLE_TIMER = 0, LAST_TOP = 0;
    const scrollMoving = () => Date.now() - SCROLL_T < 150;
    const nearEnd = box => box.scrollTop + box.clientHeight >= box.scrollHeight - 50;\n` + scrolled, sctx);
  const step = (top, settle = true) => {
    sbox.scrollTop = top; vm.runInContext('msgsScrolled()', sctx);
    const moving = renders;
    if (settle && due) { const f = due; due = null; f(); }
    return [renders, vm.runInContext('STICK', sctx), moving];
  };
  out.scrolled = [step(1000), step(4500), step(4500), step(1000), step(4490)];
  // A reader's wheel scroll still moving at the end: nothing drawn or
  // written until it settles, then one draw at the end.
  vm.runInContext('USER_SCROLL_T = Date.now()', sctx);
  step(1000);
  const w0 = renders;
  const stepMoving = step(4460, false), stepMoving2 = step(4480, false);
  vm.runInContext('SCROLL_T = -Infinity', sctx);
  const f = due; due = null; f();
  out.scrolledMoving = { during: [stepMoving[2] - w0, stepMoving2[2] - w0], after: renders - w0, top: sbox.scrollTop };
  // The chat grows below while that scroll still heads down at the end (a
  // picture loading, a new message): the end is still the one it heads for,
  // and the settle draws once and follows it (#387, review 2).
  vm.runInContext('USER_SCROLL_T = Date.now()', sctx);
  sbox.scrollHeight = 5000; step(1000);
  const g0 = renders;
  const grew1 = step(4460, false);
  sbox.scrollHeight = 5500;
  const grew2 = step(4480, false);
  vm.runInContext('SCROLL_T = -Infinity', sctx);
  { const f = due; due = null; f(); }
  out.scrolledGrew = { stick: [grew1[1], grew2[1]], during: grew2[2] - g0, after: renders - g0, top: sbox.scrollTop, stick2: vm.runInContext('STICK', sctx) };
  // Scrolling up from there leaves the end as before.
  vm.runInContext('USER_SCROLL_T = Date.now()', sctx);
  out.scrolledGrewUp = step(5000, false)[1];
  sbox.scrollHeight = 6000;
  out.scrolledGrewUp = [out.scrolledGrewUp, step(4000, false)[1]];
  vm.runInContext('SCROLL_T = -Infinity', sctx);
  if (due) { const f = due; due = null; f(); }
}

// Sending draws the hub's receipt through the one redraw, which keeps the
// reader's place scrolled up and follows the end at the end (renderBubbles);
// before the chat has drawn at all, nothing (the next poll shows it).
const sent = {};
for (const drawn of [true, false]) {
  let renders = 0;
  const sctx = { renderBubbles: () => { renders++; }, rememberSend: () => {} };
  vm.createContext(sctx);
  vm.runInContext(`var LAST_ITEMS = ${drawn ? '[]' : 'null'}; var SENDS_GEN = 4;
` + showPending
    + `
noteSent({ key: 'send:a', text: 'hello', state: 'delivered', at: 1 }); noteSent(null);`, sctx);
  sent[drawn ? 'drawn' : 'notYet'] = { renders, kept: vm.runInContext("JSON.stringify([...SENT_LOCAL])", sctx) };
}
out.sent = sent;

out.lines = [
  foldLine('## Review 3\n\nAll good'),
  foldLine('```js\nconst x = 1;\n```\nAfter the code'),
  foldLine('**Bold** and [a link](https://x.y/z) with `code`'),
  foldLine('| a | b |\n|---|---|\n| 1 | 2 |'),
  foldLine('- first item\n- second'),
  foldLine('```\nonly code\n```'),
  foldLine('x'.repeat(300)).length,
  foldLine(''),
];

// Patching: same rows draw nothing; a row added at the top and one removed
// keep every other element as it was.
patchChildren(box, ['a', 'b', 'c']);
const [a, b, c] = box.children;
box.created = 0;
patchChildren(box, ['a', 'b', 'c']);
out.samePatch = box.created;
patchChildren(box, ['z', 'a', 'c', 'd']);
const k = box.children;
out.moved = { order: k.map(n => n._html), created: box.created, keptA: k[1] === a, keptC: k[2] === c, bGone: b.parent === null };
patchChildren(box, ['a']);
out.shrunk = { order: box.children.map(n => n._html), keptA: box.children[0] === a };
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class FoldALongConversation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        code = NOUN + ATTACH + fold_block(SRC) + js_function(SRC, "soloItems") + js_function(SRC, "patchChildren")
        payload = {"code": code, "showPending": js_line(SRC, "const SENT_LOCAL = new Map();") + js_function(SRC, "noteSent"),
                   "scrolled": js_function(SRC, "toEnd") + js_function(SRC, "msgsScrolled") + js_function(SRC, "msgsSettle")
                   + "let LAND_KEEP = null;\n" + js_function(SRC, "landKeepScrolled")}   # #394: nothing landed, nothing kept
        out = subprocess.run([NODE, "-e", JS], input=json.dumps(payload), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        if out.returncode != 0:
            raise AssertionError(out.stderr)
        cls.r = json.loads(out.stdout)

    def test_the_latest_ten_are_full(self):
        self.assertEqual(self.r["noUser"], 20)
        self.assertEqual(self.r["short"], 0, "a short conversation folds nothing")
        self.assertEqual(self.r["empty"], 0)

    def test_back_to_the_persons_last_message(self):
        self.assertEqual(self.r["userWithin"], 12)
        self.assertEqual(self.r["userTooFar"], 20, "the fold went back further than 25 balloons")
        self.assertEqual(self.r["userInLatest"], 20, "extended past a message of theirs already shown")

    def test_rotation_lines_are_landmarks(self):
        self.assertEqual(self.r["landmark"], 20, "a rotation line counted as a balloon")
        plan = self.r["landmarkPlan"]
        self.assertEqual(plan[25], "line")
        self.assertEqual(plan.count("full"), 10)
        self.assertEqual(plan.count("row"), 20)

    def test_the_fold_stays_while_scrolled_up(self):
        self.assertEqual(self.r["first"], [10, 20])
        self.assertEqual(self.r["scrolledUp"], [15, 20], "a balloon folded while the reader was scrolled up")
        self.assertEqual(self.r["atEnd"], [10, 25])

    def test_a_sliding_window_folds_nothing_under_the_reader(self):
        survivors, full = self.r["slid"]
        self.assertEqual(survivors, ["full"] * 5, "a full balloon still in the window was folded")
        self.assertEqual(full, 125, "what arrived after the known balloons is drawn in full")
        self.assertEqual(self.r["replaced"], 10, "a wholly new list is folded afresh")

    def test_opened_and_commented_balloons_stay_open(self):
        self.assertEqual(self.r["opened"], ["full", "full", "row"])
        self.assertEqual(self.r["heldGoneUp"], "full", "a commented balloon folded under the reader")
        self.assertEqual(self.r["heldGoneEnd"], "row")
        self.assertEqual(self.r["foldedAgain"], "row", "Fold did not fold while scrolled up")

    def test_another_session_is_other_balloons(self):
        self.assertEqual(self.r["switched"], 10, "a new session's turns took the old session's fold")
        self.assertEqual(self.r["switchedToOne"], ["full"], "a new session's only turn was folded")
        s = self.r["secondRotation"]
        self.assertEqual(s["third"], "row", "a balloon opened in one session opened another's")
        self.assertTrue(s["idsKept"], "a session's turns changed id when they moved above the rotation line")
        self.assertEqual(self.r["commentAfterRotation"], ["A:5"], "a comment moved to another session's balloon")

    def test_a_comment_holds_one_balloon(self):
        self.assertEqual(self.r["heldOne"], ["m5"])
        self.assertEqual(self.r["heldMoved"], ["m0"], "not the same author's first")
        self.assertEqual(self.r["heldNobody"], ["m7"])
        self.assertEqual(self.r["heldNone"], [])

    def test_scrolling_back_to_the_end_folds_again(self):
        # up, to the end (draws), still at the end, up, back to the end (draws)
        self.assertEqual([s[:2] for s in self.r["scrolled"]], [[0, False], [1, True], [1, True], [1, False], [2, True]])
        # each draw comes from the settle, not from the scroll event itself
        self.assertEqual([s[2] for s in self.r["scrolled"]], [0, 0, 1, 1, 1])

    def test_a_moving_scroll_reaching_the_end_waits_for_the_settle(self):
        # #387: the reader's own scroll still moving at the end draws nothing and
        # writes no scrollTop; once settled, one draw, and the end is written once
        m = self.r["scrolledMoving"]
        self.assertEqual(m["during"], [0, 0])
        self.assertEqual(m["after"], 1)
        self.assertEqual(m["top"], 5000)

    def test_a_moving_scroll_at_the_end_follows_what_grew_below(self):
        # #387 review 2: the chat grows 500 px between two wheel events after the
        # first reached the end; the scroll still heads down, so it stays at the
        # end, and the settle draws once and lands at the new end
        g = self.r["scrolledGrew"]
        self.assertEqual(g["stick"], [True, True])
        self.assertEqual(g["during"], 0)
        self.assertEqual(g["after"], 1)
        self.assertEqual(g["top"], 5500)
        self.assertTrue(g["stick2"])
        # scrolling up from the end still leaves it
        self.assertEqual(self.r["scrolledGrewUp"], [True, False])

    def test_a_send_shows_through_the_one_redraw(self):
        kept = '[["send:a",{"s":{"key":"send:a","text":"hello","state":"delivered","at":1},"gen":4}]]'
        self.assertEqual(self.r["sent"]["drawn"], {"renders": 1, "kept": kept})
        self.assertEqual(self.r["sent"]["notYet"], {"renders": 0, "kept": kept})

    def test_first_line_is_plain_text(self):
        lines = self.r["lines"]
        self.assertEqual(lines[0], "Review 3")
        self.assertEqual(lines[1], "After the code")
        self.assertEqual(lines[2], "Bold and a link with code")
        self.assertEqual(lines[3], "| a | b |", "a table's first row")
        self.assertEqual(lines[4], "first item")
        self.assertEqual(lines[5], "```", "a balloon of only code still says something")
        self.assertEqual(lines[6], 241)
        self.assertEqual(lines[7], "")

    def test_a_patch_keeps_what_did_not_change(self):
        self.assertEqual(self.r["samePatch"], 0, "an unchanged poll drew elements again")
        m = self.r["moved"]
        self.assertEqual(m["order"], ["z", "a", "c", "d"])
        self.assertEqual(m["created"], 2, "elements that only moved were drawn again")
        self.assertTrue(m["keptA"] and m["keptC"] and m["bGone"])
        self.assertEqual(self.r["shrunk"], {"order": ["a"], "keptA": True})


HUB_JS = r"""
const vm = require('vm');
const { code } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
class Node {
  constructor(h) { this._html = h; this.parent = null; }
  get nextElementSibling() { const k = this.parent.kids; return k[k.indexOf(this) + 1] || null; }
  remove() { const k = this.parent.kids; k.splice(k.indexOf(this), 1); this.parent = null; }
}
class Box {
  constructor() { this.kids = []; this.created = 0; }
  get children() { return this.kids.slice(); }
  get firstElementChild() { return this.kids[0] || null; }
  insertBefore(n, ref) {
    if (n.parent) n.remove();
    n.parent = this;
    const i = ref ? this.kids.indexOf(ref) : this.kids.length;
    this.kids.splice(i, 0, n);
  }
}
const box = new Box();
const ctx = {
  document: { createElement: () => ({ set innerHTML(h) { box.created++; this.content = { firstElementChild: new Node(h) }; } }) },
  esc: s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
};
vm.createContext(ctx);
vm.runInContext(code + `
  globalThis.t = { foldPlan, foldKey, soloItems, patchChildren, quietItem, answerChip, foldUnanswered,
    foldChips, foldBalloonHtml, isDecision, latestLabel, hubLabel, hubBody, foldUnkeep };`, ctx);
const T = ctx.t;
// Turns as /api/session/<sid>?full=1 serves them.
const rep = { reportKind: 'completed', taskTitle: 'Docs', taskId: 'docs', reporter: 'claude' };
const turns = [
  { role: 'user', kind: 'human', text: 'Where does the docs task stand?' },
  { role: 'assistant', answers: { kind: 'human' }, text: 'In review.' },
  { role: 'user', kind: 'digest', text: '[digest] Ensemble: 1 task moved' },
  { role: 'assistant', answers: { kind: 'digest' }, text: 'Noted.' },
  Object.assign({ role: 'user', kind: 'report', text: "[report] completed from task 'Docs' (docs, claude): merged and tested — read it in full" }, rep),
  { role: 'assistant', answers: Object.assign({ kind: 'report' }, rep), text: 'Merged and live.' },
  { role: 'user', kind: 'human', text: 'Should we ship?' },
  { role: 'user', kind: 'resumed', text: '[resumed] Your task was started again.' },
  { role: 'assistant', answers: { kind: 'resumed' }, text: 'Where we are.\n\n**Decision needed:** ship now or wait?\n- now\n- wait' },
  { role: 'user', kind: 'human', text: 'Now.' },
];
const items = T.soloItems(turns, 'S', 'po', 120);
const out = {};
const fresh = () => ({ base: null, open: new Set() });
const quiet = justUs => (m, i) => T.quietItem(m, justUs);
out.plan = T.foldPlan(items, fresh(), true, null, quiet(false));
out.justUs = T.foldPlan(items, fresh(), true, null, quiet(true));
out.chips = items.map(m => { const a = m.from === 'user' ? null : T.answerChip(m.answers); return a && a.text; });
out.unanswered = [...T.foldUnanswered(items)];
out.lastBusy = T.foldChips(items[9], 'last', false);
out.lastIdle = T.foldChips(items[9], 'last', true);
out.pastBusy = T.foldChips(items[6], 'past', false);
out.decision = [T.isDecision(items[8]), T.foldChips(items[8], undefined, true)];
out.decisionLines = ['- Decision needed: x', '### Decision needed: x', 'Decision needed: x', 'No Decision needed: here', 'decision needed: x']
  .map(text => T.isDecision({ from: 'po', text }));
out.hubRow = T.foldBalloonHtml(items[4], 4, 'row', { md: x => x, open: false });
out.agentRow = T.foldBalloonHtml(items[5], 5, 'row', { md: x => x, open: false });
out.labels = [T.latestLabel(3, 1).label, T.latestLabel(3, 2).label, T.latestLabel(3, 0).label, T.latestLabel(0, 0).label];
out.heldHub = T.foldPlan(items, fresh(), true, (m, i) => i === 2, quiet(false))[2];
// A commented hub input whose comment goes while the reader is scrolled up
// stays open; back at the end, or after a Just us click, it folds again.
const gone = fresh();
T.foldPlan(items, gone, true, (m, i) => i === 2, quiet(false));
out.heldGone = [T.foldPlan(items, gone, false, null, quiet(false))[2], T.foldPlan(items, gone, false, null, quiet(false))[2]];
T.foldUnkeep(gone);
out.heldGone.push(T.foldPlan(items, gone, false, null, quiet(false))[2]);
const gone2 = fresh();
T.foldPlan(items, gone2, true, (m, i) => i === 2, quiet(false));
out.heldGone.push(T.foldPlan(items, gone2, true, null, quiet(false))[2]);
// The same for a reply to the hub under Just us.
const goneUs = fresh();
T.foldPlan(items, goneUs, true, (m, i) => i === 3, quiet(true));
out.heldGone.push(T.foldPlan(items, goneUs, false, null, quiet(true))[3]);
// A report whose task title holds "): ".
const odd = { reportKind: 'completed', taskTitle: 'Docs (v2): projects', taskId: 'room-1', reporter: 'claude' };
out.oddBody = T.hubBody(T.soloItems([Object.assign({ role: 'user', kind: 'report',
  text: "[report] completed from task 'Docs (v2): projects' (room-1, claude): Merged and live." }, odd)], 'O', 'po', 120)[0]);
const opened = fresh(); opened.open.add(T.foldKey(items[4], 4));
out.openedHub = T.foldPlan(items, opened, false, null, quiet(false))[4];
// An older hub without kinds: every turn is the person's, nothing is quiet.
out.oldHub = T.foldPlan(T.soloItems(turns.map(t => ({ role: t.role, text: t.text })), 'S', 'po', 120), fresh(), true, null, quiet(true));
// Hub traffic does not use up the latest ten: 30 checks and 30 replies.
const busy = [];
for (let i = 0; i < 30; i++) busy.push({ role: 'user', kind: 'digest', text: '[digest] n' + i }, { role: 'assistant', answers: { kind: 'digest' }, text: 'r' + i });
const bp = T.foldPlan(T.soloItems(busy, 'B', 'po', 120), fresh(), true, null, quiet(false));
out.busy = [bp.filter(x => x === 'full').length, bp.indexOf('full')];

// Drawing the same items again creates nothing; one new reply creates one.
const draw = (list, idle) => {
  const plan = T.foldPlan(list, fresh(), true, null, quiet(false));
  const un = T.foldUnanswered(list);
  return list.map((m, i) => T.foldBalloonHtml(m, i, plan[i], { md: x => x, open: false, un: un.get(T.foldKey(m, i)), idle }));
};
T.patchChildren(box, draw(items, false));
box.created = 0;
T.patchChildren(box, draw(T.soloItems(turns, 'S', 'po', 120), false));
out.redraw = box.created;
const more = turns.concat([{ role: 'assistant', answers: { kind: 'human' }, text: 'Shipping.' }]);
T.patchChildren(box, draw(T.soloItems(more, 'S', 'po', 120), false));
out.oneMore = box.created;
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class HubTrafficAndAnswers(unittest.TestCase):
    """What the hub typed folds to rows, and every reply says what it answers."""

    @classmethod
    def setUpClass(cls):
        code = NOUN + ATTACH + fold_block(SRC) + js_function(SRC, "soloItems") + js_function(SRC, "patchChildren")
        out = subprocess.run([NODE, "-e", HUB_JS], input=json.dumps({"code": code}), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        if out.returncode != 0:
            raise AssertionError(out.stderr)
        cls.r = json.loads(out.stdout)

    def test_hub_inputs_are_rows_and_replies_stay(self):
        self.assertEqual(self.r["plan"], ["full", "full", "row", "full", "row", "full", "full", "row", "full", "full"])

    def test_every_reply_says_what_it_answers(self):
        self.assertEqual(self.r["chips"], [None, "to you", None, "progress check", None,
                                           "on a report from docs claude", None, None, "after a resume", None])

    def test_just_us_folds_replies_to_the_hub_but_not_a_decision(self):
        self.assertEqual(self.r["justUs"], ["full", "full", "row", "row", "row", "row", "full", "row", "full", "full"])

    def test_no_answer_yet(self):
        self.assertEqual(self.r["unanswered"], [["S:6", "past"], ["S:9", "last"]])
        self.assertNotIn("no answer yet", self.r["lastBusy"], "marked while the agent is still working")
        self.assertIn("no answer yet", self.r["lastIdle"])
        self.assertIn("no answer yet", self.r["pastBusy"], "the hub typed something since: it moved on")

    def test_a_decision_stands_out(self):
        is_decision, chips = self.r["decision"]
        self.assertTrue(is_decision)
        self.assertIn("needs your answer", chips)
        self.assertIn("after a resume", chips)
        self.assertEqual(self.r["decisionLines"], [True, True, True, False, False])
        self.assertEqual(self.r["labels"], ["1 decision waiting · Latest ↓", "2 decisions waiting · Latest ↓",
                                            "3 new · Latest ↓", "Latest ↓"])

    def test_rows_say_what_they_are(self):
        row = self.r["hubRow"]
        self.assertIn('class="msg-fold user hub"', row)
        # #361: a task's report is its engineer's, by role, the task beside it.
        self.assertIn('<span class="who rl engineer">engineer</span><span class="rl-note">docs</span>', row)
        self.assertIn('<span class="hub-kind" title="Docs">Completed</span>', row)
        self.assertIn('<span class="fl">merged and tested — read it in full</span>', row)
        self.assertIn('<span class="answers"', self.r["agentRow"])
        self.assertIn("on a report from docs claude", self.r["agentRow"])

    def test_opened_and_commented_hub_inputs_stay_open(self):
        self.assertEqual(self.r["heldHub"], "full", "a commented hub input folded")
        self.assertEqual(self.r["openedHub"], "full", "a hub row the reader opened folded again")

    def test_a_comment_going_while_scrolled_up_folds_no_hub_input(self):
        # scrolled up twice, after a Just us click, back at the end, a Just us reply scrolled up
        self.assertEqual(self.r["heldGone"], ["full", "full", "row", "row", "full"])

    def test_a_report_title_may_hold_the_header_end(self):
        self.assertEqual(self.r["oddBody"], "Merged and live.")

    def test_without_kinds_nothing_changes(self):
        self.assertEqual(self.r["oldHub"], ["full"] * 10)

    def test_hub_traffic_does_not_use_up_the_latest_ten(self):
        self.assertEqual(self.r["busy"], [10, 41])

    def test_redrawing_keeps_the_elements(self):
        self.assertEqual(self.r["redraw"], 0, "an unchanged poll drew balloons again")
        self.assertEqual(self.r["oneMore"], 1, "a new reply redrew balloons that did not change")


class ThePageUsesIt(unittest.TestCase):
    def test_wired_in(self):
        render = js_function(SRC, "renderBubbles")
        self.assertIn("foldPlan(", render)
        self.assertEqual(render.count("mdToHtml("), 1, "a balloon is drawn around the cache")
        self.assertIn("MD_CACHE.get(", render)
        self.assertIn('id="to-latest"', SRC)
        self.assertRegex(SRC, r"#msgs \{[^}]*overflow-anchor:none")

    def test_reopening_a_task_panel_goes_to_the_latest(self):
        index = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
        self.assertIn("ensemble: 'shown'", js_function(index, "openDetail"))
        # (A link to a balloon in the same gesture wins: no jump to the latest then;
        # #394: nor while the balloon a link landed on is kept where it was.)
        self.assertRegex(SRC, r"d\.ensemble === 'shown' && e\.source === window\.parent\) \{\s*if \(!GOTO && Date\.now\(\) - GOTO_AT > 2000 && !landKeepPut\(\)\) \{ toLatest\(\); if \(CHAT_DRAWN\) catchUpOpen\(\); \}\s*if \(typeof tickNow === 'function'\) tickNow\(\);\s*\}")


if __name__ == "__main__":
    unittest.main()

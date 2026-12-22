"""Coming back to a chat, one line says what changed since the reader last
read (session.html).

The page's own functions run in Node and these check that:

* the read point is the one kept for the room, and without one the person's
  own last message;
* the line names the decisions waiting, each task whose last word is done,
  blocked or a question, the answers to the person, and counts the rest;
* there is no line when nothing came after the point, or when fewer than
  three came and all are for the person;
* Mark read keeps the latest message as the point, and the line goes; it
  keeps when it was read too (the dashboard's unread dot), rewritten only when
  something newer than that is in view;
* a progress check's plain facts name a new or a stopped task;
* another tab that read further moves this tab's line forward, never back;
* in Just us only decisions and answers are named, the rest counted as hidden.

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

SRC = (Path(__file__).resolve().parent.parent / "session.html").read_text(encoding="utf-8").replace("\r\n", "\n")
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
const { code } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const store = new Map();
const ctx = {
  esc: s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
  localStorage: { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)) },
  Date, JSON, console, clearTimeout: () => {},
};
vm.createContext(ctx);
vm.runInContext(code + `
  const ROOM = 'room-po';
  let LAST_ITEMS = null, CU_POINT = null, READ_MEM = null, READ_TIMER = 0, DRAWS = 0;
  const renderBubbles = () => { DRAWS++; };
  globalThis.t = { CHAT_NAMES, readPoint, catchUp, catchUpHtml, markRead, loadRead,
    set: (items, point) => { LAST_ITEMS = items; CU_POINT = point; },
    state: () => ({ point: CU_POINT, draws: DRAWS }) };`, ctx);
const T = ctx.t;
Object.assign(T.CHAT_NAMES, { operator: 'sam', po: 'claude', taskNo: id => ({ 'room-0804cfef': 26, 'room-11112222': 25, 'room-3333aaaa': 24 })[id] || null });
const out = {};

// A PO's transcript as the hub types it: the person's turns, hub inputs and the PO's replies.
const hub = (id, reportKind, taskId, ts, extra) => Object.assign({ id, from: 'user', to: '', kind: reportKind === 'digest' ? 'digest' : 'report',
  reportKind, taskId, reporter: 'claude', text: '[report] …', ts }, extra || {});
const po = (id, kind, text, ts, taskId) => ({ id, from: 'claude', to: '', text, ts, answers: { kind, taskId } });
const items = [
  { id: 's:0', from: 'user', to: '', kind: 'human', text: 'Go on.', ts: 100 },
  po('s:1', 'human', 'On it.', 110),
  hub('s:2', 'digest', '', 120), po('s:3', 'digest', 'Nothing new.', 121),
  hub('s:4', 'update', 'room-0804cfef', 130), po('s:5', 'report', 'Noted.', 131, 'room-0804cfef'),
  hub('s:6', 'completed', 'room-0804cfef', 140), po('s:7', 'report', 'Merged.', 141, 'room-0804cfef'),
  hub('s:8', 'question', 'room-11112222', 150), po('s:9', 'report', 'Decision needed: which layout?', 151, 'room-11112222'),
  hub('s:10', 'blocked', 'room-3333aaaa', 155), hub('s:11', 'update', 'room-3333aaaa', 156),
  po('s:12', 'human', 'The earlier answer, again.', 160),
  hub('s:13', 'digest', '', 170), po('s:14', 'digest', 'Still going.', 171),
];
const strip = cu => cu && Object.assign({}, cu, { ts: undefined });

// The point: kept for the room, else the person's own last message.
out.kept = T.readPoint(items, { id: 's:3', ts: 121 });
out.keptByTime = T.readPoint(items, { id: 'gone:9', ts: 145 });
out.fallback = T.readPoint(items, null);
out.none = T.readPoint(items.slice(1), null);

out.line = strip(T.catchUp(items, T.readPoint(items, { id: 's:3', ts: 121 }), false));
out.html = T.catchUpHtml(T.catchUp(items, { i: 3, ts: 0, mine: false }, false), mid => '/session?room=room-po&msg=' + mid);
out.justUs = strip(T.catchUp(items, { i: 3, ts: 0, mine: false }, true));
out.justUsHtml = T.catchUpHtml(T.catchUp(items, { i: 3, ts: 0, mine: true }, true), mid => '#' + mid);
// Answered: a decision the person replied to after it is an answer, not waiting.
const answered = items.concat([{ id: 's:15', from: 'user', to: '', kind: 'human', text: 'Layout B.', ts: 180 }]);
out.answered = strip(T.catchUp(answered, { i: 3, ts: 0, mine: false }, false));

// No line: nothing after the point; two balloons, both for the person.
out.nothing = T.catchUp(items, { i: items.length - 1, ts: 0, mine: false }, false);
out.fewForYou = T.catchUp([items[0], po('a', 'human', 'Yes.', 1), po('b', 'report', 'Decision needed: ok?', 2)], { i: 0, ts: 0, mine: true }, false);
out.threeForYou = !!T.catchUp([items[0], po('a', 'human', 'Yes.', 1), po('b', 'human', 'And.', 2), po('c', 'human', 'Also.', 3)], { i: 0, ts: 0, mine: true }, false);
out.twoWithTask = !!T.catchUp([items[0], po('a', 'human', 'Yes.', 1), hub('b', 'completed', 'room-0804cfef', 2)], { i: 0, ts: 0, mine: true }, false);

// A room: a PO's unaddressed reply and one to the person are answers; a report is a task's.
const room = [
  { id: 'r0', from: 'user', to: 'all', text: 'Go.', ts: 1 },
  { id: 'r1', from: 'claude@room-0804cfef', to: 'claude', kind: 'report', reportKind: 'completed', taskId: 'room-0804cfef', text: 'Done.', ts: 2 },
  { id: 'r2', from: 'claude', to: '', text: 'Merged it.', ts: 3 },
  { id: 'r3', from: 'claude', to: 'claude@room-0804cfef', text: 'Thanks.', ts: 4 },
];
out.room = strip(T.catchUp(room, T.readPoint(room, null), false));
// A progress check's plain facts: a new task and a stopped one are named, linked to the check.
const digestRoom = room.concat([
  { id: 'r4', from: 'ensemble', to: 'claude', kind: 'report', reportKind: 'digest', ts: 5,
    text: "**Progress digest** — plain facts\n\nProject 'X' — changes since 10:00:\n- Grid (#27): new task\n"
      + "- Layout (room-0804cfef): renamed from 'CEO's old', status running → stopped\n\nTasks now:\n- Grid (#27): running; todo" },
  { id: 'r5', from: 'user', to: '', kind: 'digest', reportKind: 'digest', ts: 6,
    text: "[digest] X: Project 'X' — changes since 10:05: - Plot (room-3333aaaa): status running → stopped — details with ensemble_list_tasks." },
]);
out.digest = strip(T.catchUp(digestRoom, T.readPoint(digestRoom, null), false));
// The same facts as the hub writes them since #202: the number first, the title after it.
const digestRoomNew = room.concat([
  { id: 'r4', from: 'ensemble', to: 'claude', kind: 'report', reportKind: 'digest', ts: 5,
    text: "**Progress digest** — plain facts\n\nProject 'X' — changes since 10:00:\n- #27 Grid: new task\n"
      + "- #26 Layout: renamed from 'CEO's old', status running → stopped\n\nTasks now:\n- #27 Grid: running; todo" },
  { id: 'r5', from: 'user', to: '', kind: 'digest', reportKind: 'digest', ts: 6,
    text: "[digest] X: Project 'X' — changes since 10:05: - #29 Notes: new commits - #24 Plot: status running → stopped — details with ensemble_list_tasks." },
]);
out.digestNew = strip(T.catchUp(digestRoomNew, T.readPoint(digestRoomNew, null), false));

// Mark read: the latest message is the point, kept for the room, and the line goes.
T.set(items, { id: 's:3', ts: 121 });
T.markRead();
out.marked = T.loadRead();
out.markedState = T.state();
T.set(items.concat([{ id: 'rot1', divider: {} }]), null);
T.markRead();
out.markedSkipsLandmark = T.loadRead();
out.store = [...store.keys()];
// Two tabs: one left behind never moves the point back; with the kept point
// not among its messages it goes by time, and at the same time by order.
store.set('cd-chat-read:room-po', JSON.stringify({ id: 's:14', ts: 171 }));
T.set(items.slice(0, 10), null);
T.markRead();
out.stale = T.loadRead();
const same = items.slice(0, 13).concat([Object.assign({}, items[13], { ts: 160 })]);
store.set('cd-chat-read:room-po', JSON.stringify({ id: 's:12', ts: 160 }));
T.set(same, null);
T.markRead();
out.sameTimeLater = T.loadRead();
store.set('cd-chat-read:room-po', JSON.stringify({ id: 's:14', ts: 171 }));
T.set(items.slice(0, 13).concat([Object.assign({}, items[13], { ts: 171 }), items[14]]), null);
T.markRead();
out.sameTimeFound = T.loadRead();
// `at`, when it was read: a reader resting at the end writes nothing more, and
// an `at` older than the last message moves on without moving the point.
T.set(items, null);
T.markRead();
const rested = store.get('cd-chat-read:room-po');
T.markRead();
out.restWritesNothing = rested === store.get('cd-chat-read:room-po');
store.set('cd-chat-read:room-po', JSON.stringify({ id: 's:14', ts: 171, at: 150 }));
T.markRead();
out.atMoves = T.loadRead();

// Opening: on a line the chat scrolls to it; opened on a link, the landing stays.
const box = { clientHeight: 500, scrollTop: 900, scrollHeight: 5000, line: { offsetTop: 300 },
  querySelector: () => box.line };
Object.assign(ctx, { $: () => box, nearEnd: () => false, showLatest: () => {}, withTaskBubble: x => x, ROOM_OBJ: null });
vm.runInContext(`var TEAM_ALL = true, GOTO = '', GOTO_OPEN = false, STICK = true, CU_OPENED = false, CU_SNAP = null;
  globalThis.t.open = (items, link) => { LAST_ITEMS = items; GOTO_OPEN = link; store.clear(); READ_MEM = null; catchUpOpen(); return GOTO_OPEN; };`, Object.assign(ctx, { store }));
T.open(items, false);
out.openNoHistory = box.scrollTop;   // no read point kept: the end, the line stays up the chat (#333)
vm.runInContext(`globalThis.t.openStored = (items, stored) => { LAST_ITEMS = items; GOTO_OPEN = false; store.clear(); READ_MEM = null;
  store.set(READ_KEY(), JSON.stringify(stored)); catchUpOpen(); };`, ctx);
box.scrollTop = 900;
T.openStored(items, { id: 's:7', ts: 141 });
out.openJump = box.scrollTop;
box.scrollTop = 900;
out.openLinkConsumed = T.open(items, true);
out.openLink = box.scrollTop;
box.line = null; box.scrollTop = 900;
T.open(items, false);
out.openNoLine = [box.scrollTop, T.state().point];
// Another tab read further: the line counts from there, goes at the end, and a point behind changes nothing.
vm.runInContext(`globalThis.t.elsewhere = (items, point, stored) => { LAST_ITEMS = items; CU_POINT = point; CU_SNAP = { html: 'old' };
  store.set(READ_KEY(), JSON.stringify(stored)); const d = DRAWS; readElsewhere({ key: READ_KEY() });
  return { point: CU_POINT, snap: CU_SNAP, drew: DRAWS - d }; };`, ctx);
out.elsewherePartial = T.elsewhere(items, { id: 's:3', ts: 121 }, { id: 's:7', ts: 141 });
out.elsewhereEnd = T.elsewhere(items, { id: 's:3', ts: 121 }, { id: 's:14', ts: 171 });
out.elsewhereBehind = T.elsewhere(items, { id: 's:7', ts: 141 }, { id: 's:3', ts: 121 });
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class CatchUpLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        code = (fold_block(SRC) + js_line(SRC, "const READ_KEY = ") + js_function(SRC, "loadRead")
                + "let DRAWN_ROOM_TS = 0, DRAW_HELD = false;\nfunction seenTell() {}\n"   # the hub's read point: not this test's
                + js_function(SRC, "markRead") + js_function(SRC, "catchUpOpen") + js_function(SRC, "readElsewhere"))
        run = subprocess.run([NODE, "-e", JS], input=json.dumps({"code": code}), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        assert run.returncode == 0, run.stderr
        cls.out = json.loads(run.stdout)

    def test_the_read_point(self):
        o = self.out
        self.assertEqual(o["kept"], {"i": 3, "ts": 121, "mine": False})
        # A kept message no longer shown: found by its time.
        self.assertEqual(o["keptByTime"]["i"], 7)
        # None kept: the person's own last message.
        self.assertEqual(o["fallback"], {"i": 0, "ts": 100, "mine": True})
        self.assertIsNone(o["none"])

    def test_the_line_names_what_changed(self):
        line = self.out["line"]
        self.assertEqual(line["first"], 4)
        self.assertEqual(line["parts"], [
            {"text": "1 decision waiting", "mid": "s:9"},
            {"text": "#26 done", "mid": "s:6"},
            {"text": "#25 asks", "mid": "s:8"},
            {"text": "#24 blocked", "mid": "s:10"},
            {"text": "1 answer to you", "mid": "s:12"},
        ])
        # Eleven after the point, five named: s:4 s:5 s:7 s:11 s:13 s:14 are counted.
        self.assertEqual(line["rest"], 6)
        html = self.out["html"]
        self.assertIn("Since you last read", html)
        self.assertIn('<a class="cu-link" href="/session?room=room-po&amp;msg=s:9" data-ref-msg="s:9">1 decision waiting</a>', html)
        self.assertIn("#26 done</a> · <a", html)
        self.assertIn("checks and reports folded.", html)
        self.assertIn('class="cu-read"', html)

    def test_an_answered_decision_is_an_answer(self):
        parts = [p["text"] for p in self.out["answered"]["parts"]]
        self.assertEqual(parts, ["#26 done", "#25 asks", "#24 blocked", "2 answers to you"])

    def test_no_line(self):
        self.assertIsNone(self.out["nothing"])
        self.assertIsNone(self.out["fewForYou"])
        self.assertTrue(self.out["threeForYou"])
        self.assertTrue(self.out["twoWithTask"])

    def test_a_room(self):
        room = self.out["room"]
        self.assertEqual([p["text"] for p in room["parts"]], ["#26 done", "1 answer to you"])
        self.assertEqual(room["rest"], 1)

    def test_a_progress_check_names_new_and_stopped_tasks(self):
        # The old shape ("- Title (#27): new task", "(room-…)"), still in the
        # chats, and the hub's since #202 ("- #27 Title: new task", and the
        # one-line [digest] form, where #29's other news is not #24's).
        for shape in ("digest", "digestNew"):
            with self.subTest(shape=shape):
                d = self.out[shape]
                self.assertEqual(d["parts"], [
                    {"text": "#27 new", "mid": "r4"},
                    {"text": "#26 stopped", "mid": "r4"},
                    {"text": "#24 stopped", "mid": "r5"},
                    {"text": "1 answer to you", "mid": "r2"},
                ])
                # r1 (#26 done, then stopped) and r3 are counted; r4 and r5 once each as named.
                self.assertEqual(d["rest"], 2)

    def test_another_tab_read_further(self):
        o = self.out
        self.assertEqual(o["elsewherePartial"], {"point": {"id": "s:7", "ts": 141}, "snap": None, "drew": 1})
        self.assertEqual(o["elsewhereEnd"], {"point": None, "snap": None, "drew": 1})
        self.assertEqual(o["elsewhereBehind"], {"point": {"id": "s:7", "ts": 141}, "snap": {"html": "old"}, "drew": 0})

    def test_just_us(self):
        ju = self.out["justUs"]
        self.assertEqual([p["text"] for p in ju["parts"]], ["1 decision waiting", "1 answer to you"])
        self.assertEqual(ju["rest"], 9)
        self.assertIn("Since your last message", self.out["justUsHtml"])
        self.assertIn("+ 9 task messages hidden.", self.out["justUsHtml"])

    def test_mark_read(self):
        o = self.out
        # When it was read, for the dashboard's unread dot: now, never before the message.
        self.assertGreater(o["marked"].pop("at"), 1_700_000_000)
        self.assertGreater(o["markedSkipsLandmark"].pop("at"), 1_700_000_000)
        self.assertEqual(o["marked"], {"id": "s:14", "ts": 171})
        self.assertIsNone(o["markedState"]["point"])
        self.assertEqual(o["markedState"]["draws"], 1)
        self.assertEqual(o["markedSkipsLandmark"], {"id": "s:14", "ts": 171})
        self.assertEqual(o["store"], ["cd-chat-read:room-po"])

    def test_the_point_never_moves_back(self):
        o = self.out
        for k in ("stale", "sameTimeLater", "sameTimeFound"):
            self.assertGreater(o[k].pop("at"), 1_700_000_000)
        self.assertEqual(o["stale"], {"id": "s:14", "ts": 171})
        self.assertEqual(o["sameTimeLater"], {"id": "s:13", "ts": 160})
        self.assertEqual(o["sameTimeFound"], {"id": "s:14", "ts": 171})

    def test_when_it_was_read(self):
        o = self.out
        self.assertTrue(o["restWritesNothing"])
        self.assertGreater(o["atMoves"].pop("at"), 171)
        self.assertEqual(o["atMoves"], {"id": "s:14", "ts": 171})

    def test_opening_on_the_line_unless_on_a_link(self):
        o = self.out
        self.assertEqual(o["openNoHistory"], 5000)
        self.assertEqual(o["openJump"], 288)
        self.assertFalse(o["openLinkConsumed"])
        self.assertEqual(o["openLink"], 900)
        self.assertEqual(o["openNoLine"], [900, None])


if __name__ == "__main__":
    unittest.main()

"""A message between two projects' POs draws as a balloon of its own in each
PO's chat (session.html): "opten PO" with a "PO to PO · bug" chip (its own
PO's copy of what it sent reads just "PO", P347),
never folded as hub traffic nor into a task's row, and in a one-agent PO chat
it is taken from the room and put among the transcript's turns by its time.

The page's own functions run in Node. Skipped without Node.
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
# The word for a board (static/noun.js): the page code below calls noun()/nounText().
NOUN = (Path(__file__).resolve().parent.parent / "static" / "noun.js").read_text(encoding="utf-8")
NODE = shutil.which("node")


def js_function(src: str, name: str) -> str:
    m = re.search(rf"^(?:async )?function {name}\(", src, re.M)
    assert m, f"{name} not found in session.html"
    return src[m.start():src.index("\n}\n", m.start()) + 3]


def fold_block(src: str) -> str:
    return src[src.index("// ---- Folding a long conversation -"):src.index("// ---- Folding a long conversation: end")]


def ask_join_block(src: str) -> str:
    # #430 (345fc96, 7410b3a): withHubRows puts the rows in with hubRowsIn and
    # joins a card's words to it (joinAskWords and what it reads).
    i = src.index("// #430 (GitHub issue 73): a question card")
    return src[i:src.index("\n}\n", src.index("\nfunction joinAskWords(", i)) + 3]


JS = r"""
const vm = require('vm');
const { code } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const ctx = { esc: s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),
  attSplit: t => ({ paths: [], words: t }) };
vm.createContext(ctx);
vm.runInContext(code + `
  globalThis.t = { CHAT_NAMES, whoHtml, senderName, recipientName, kindName, foldChips, foldBalloonHtml,
    quietItem, taskOfMsg, chatGroups, withHubRows, withTaskBubble, soloItems, isHubInput, hubLabel, answerChip };`, ctx);
const T = ctx.t;
// The extracted page block compares its active room before adding older rows.
// This fixture passes a different room, so give that comparison a distinct one.
ctx.ROOM_OBJ = {};
ctx.SOLO_MODE = true;
Object.assign(T.CHAT_NAMES, { operator: 'sam', po: 'claude', taskNo: () => null });
const out = {};
const pm = (id, direction, ts, extra) => Object.assign({ id, kind: 'pomsg', direction, ts, rang: [],
  from: direction === 'received' ? 'claude@room-0pten000' : 'claude',
  to: direction === 'received' ? 'claude' : 'claude@room-d0c00000',
  fromProjectName: 'opten', toProjectName: 'Dock', poKind: 'bug', text: '## Splitter jumps\n\nThe whole report.' }, extra || {});
const got = pm('pm-1', 'received', 1010);
const sent = pm('pm-2', 'sent', 1020, { fromProjectName: 'Dock', toProjectName: 'opten', poKind: 'answer', from: 'claude', to: 'claude@room-0pten000' });
out.head = [T.whoHtml(got), T.whoHtml(sent)];
// P347: in X's own chat, X's copy of what it sent reads just PO (in X's colour,
// by its id); Y's message keeps the name Y had when it sent it.
const own = pm('pm-3', 'sent', 1050, { from: 'claude', fromProjectId: 'proj-x', fromProjectName: 'X QA',
  toProjectId: 'proj-y', toProjectName: 'Old Y' });
const theirs = pm('pm-4', 'received', 1060, { fromProjectId: 'proj-y', fromProjectName: 'Old Y',
  toProjectId: 'proj-x', toProjectName: 'X QA' });
out.own = [T.whoHtml(own), T.whoHtml(theirs), T.senderName(own), T.senderName(theirs)];
out.kind = T.kindName(got);
out.chip = T.foldChips(got);
out.full = T.foldBalloonHtml(got, 0, 'full', { md: t => t });
out.row = T.foldBalloonHtml(got, 0, 'row', { md: t => t });
out.ownRow = T.foldBalloonHtml(own, 0, 'row', { md: t => t });
out.ownFull = T.foldBalloonHtml(own, 0, 'full', { md: t => t });
out.quiet = [T.quietItem(got, false), T.quietItem(got, true)];
out.task = T.taskOfMsg(got);
// Among a task's reports it is no part of the task's row.
const R = 'claude@room-aaaa1111';
const rep = (id, ts) => ({ id, from: R, to: 'claude', kind: 'report', reportKind: 'update', taskId: 'room-aaaa1111', text: 'x', ts });
const room = [{ id: 'u', from: 'user', text: 'Go.', ts: 900 }, rep('r1', 1000), got, rep('r2', 1030), rep('r3', 1040)];
out.groups = T.chatGroups(room).map(g => g.hidden);
// A one-agent PO chat: the room's PO messages go among the turns by time.
const turns = [
  { role: 'user', kind: 'human', text: 'Look at Dock.', timestamp: new Date(1000 * 1000).toISOString() },
  { role: 'assistant', text: 'Writing to the Dock PO.', timestamp: new Date(1015 * 1000).toISOString() },
  { role: 'user', kind: 'pomsg', text: '[from the Dock PO] answer: Fixed …', timestamp: new Date(1025 * 1000).toISOString() },
  { role: 'assistant', answers: { kind: 'pomsg' }, text: 'Dock fixed it.', timestamp: new Date(1030 * 1000).toISOString() },
];
const items = T.withHubRows(T.soloItems(turns, 'S', 'claude', 120), { messages: [got, sent, { id: 'x', from: 'user', text: 'not a row', ts: 1012 }] });
out.solo = items.map(m => m.id);
out.typed = [T.isHubInput(items[4]), T.quietItem(items[4], false), T.hubLabel(items[4])];
out.answer = T.answerChip(items[5].answers).text;
// A persisted attribution survives soloItems and drives the sender/header,
// while the synthetic task bubble is Hub/team activity, never the person.
const recorded = T.soloItems([{ role: 'user', kind: 'po', text: 'Use the safe path.', senderType: 'po',
  senderId: 'po', senderLabel: 'PO', provenance: 'record', inputId: 'input-1' }], 'P', 'claude', 10)[0];
out.recorded = [T.senderName(recorded), T.whoHtml(recorded), recorded.senderType,
  recorded.provenance, T.foldBalloonHtml(recorded, 0, 'full', { md: t => t })];
const poReplies = T.soloItems([
  { role: 'user', kind: 'po', text: '[from the PO] recorded', provenance: 'record' },
  { role: 'assistant', text: 'Recorded reply.', answers: { kind: 'po', provenance: 'record' } },
  { role: 'user', kind: 'po', text: '[from the PO] legacy' },
  { role: 'assistant', text: 'Legacy reply.', answers: { kind: 'po' } },
], 'A', 'claude', 10).filter(x => x.answers);
out.poAnswers = poReplies.map(x => T.answerChip(x.answers).text);
const synthetic = T.withTaskBubble([], 'Task words', 'from')[0];
out.synthetic = [synthetic.kind, synthetic.senderLabel, T.isHubInput(synthetic),
  T.quietItem(synthetic, false), T.foldBalloonHtml(synthetic, 0, 'full', { md: t => t })];
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class APoMessageBalloon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        code = (NOUN + fold_block(SRC) + js_function(SRC, "soloItems")
                + js_function(SRC, "withHubRows") + js_function(SRC, "hubRowsIn") + ask_join_block(SRC)
                + js_function(SRC, "withTaskBubble"))
        res = subprocess.run([NODE, "-e", JS], input=json.dumps({"code": code}), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        if res.returncode != 0:
            raise AssertionError(res.stderr)
        cls.r = json.loads(res.stdout)

    def test_it_says_which_po_writes_to_which(self):
        self.assertEqual(self.r["head"], [
            '<span class="who rl po" data-po-name="opten">opten PO</span>',
            '<span class="who rl po" data-po-name="Dock">PO</span> <span class="to">→ <b>opten PO</b></span>'])
        self.assertEqual(self.r["kind"], "PO message")

    def test_its_own_po_is_just_po_and_another_keeps_its_stored_name(self):
        self.assertEqual(self.r["own"], [
            '<span class="who rl po" data-po-project="proj-x">PO</span> <span class="to">→ <b>Old Y PO</b></span>',
            '<span class="who rl po" data-po-project="proj-y">Old Y PO</span>',
            "PO", "Old Y PO"])
        # Folded or open, its own copy says which PO it went to.
        for how in ("ownRow", "ownFull"):
            self.assertIn('>PO</span> <span class="to">→ <b>Old Y PO</b></span>', self.r[how], how)

    def test_it_is_marked_apart_from_a_report(self):
        self.assertIn(">PO to PO · bug</span>", self.r["chip"])
        self.assertIn("not a task’s report", self.r["chip"])
        self.assertIn("opten PO", self.r["full"])
        self.assertIn("PO to PO · bug", self.r["full"])
        self.assertIn("The whole report.", self.r["full"])
        self.assertIn("Splitter jumps", self.r["row"])

    def test_it_is_never_hub_noise_nor_a_tasks(self):
        self.assertEqual(self.r["quiet"], [False, False])
        self.assertEqual(self.r["task"], "")
        self.assertEqual(self.r["groups"], [[1, 3, 4]])

    def test_a_solo_po_chat_shows_both_among_its_turns(self):
        self.assertEqual(self.r["solo"], ["S:0", "pm-1", "S:1", "pm-2", "S:2", "S:3"])
        # The line the hub typed is a quiet row; the balloon holds the words.
        self.assertEqual(self.r["typed"], [True, True, "From another PO"])
        self.assertEqual(self.r["answer"], "on a PO message")

    def test_persisted_and_synthetic_hub_inputs_keep_their_sender_and_style(self):
        recorded = self.r["recorded"]
        self.assertEqual(recorded[:4], ["PO", '<span class="who rl po">PO</span>',
                                        "po", "record"])
        self.assertIn('class="msg user hub"', recorded[4])
        self.assertIn('>PO</span>', recorded[4])
        synthetic = self.r["synthetic"]
        self.assertEqual(synthetic[:4], ["brief", "Hub", True, True])
        self.assertIn('class="msg user hub"', synthetic[4])
        self.assertIn('>Hub</span>', synthetic[4])

    def test_recorded_and_legacy_po_replies_keep_their_answer_chip(self):
        self.assertEqual(self.r["poAnswers"], ["on a PO message", "on a PO message"])


if __name__ == "__main__":
    unittest.main()

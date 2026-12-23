"""What a closed card says (#517): the person's close as always, with Undo for
a while; a card the hub closed says it closed by itself, and why, with no Undo.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import re
import subprocess
import unittest

from tests.test_po_chat_clean import NODE, NOUN, SRC, fold_block

NODE_JS = r"""
const vm = require('vm');
const { code } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ctx = { esc, ROOM: 'room-po', SOLO_MODE: true, replyKey: () => '', LAST_ITEMS: null, setTimeout: () => 0,
  cardTextHtml: esc, hubUrlWords: s => String(s ?? ''), cardText: s => ({ words: String(s ?? ''), links: [] }), cardWords: s => String(s ?? '') };
vm.createContext(ctx);
vm.runInContext(code + '\n  globalThis.t = { askCardHtml, askUndoOffer };', ctx);
const at = new Date(2026, 0, 5, 10, 51).getTime() / 1000;
const m = { id: 'hubcard00001', kind: 'hubcard', from: 'ensemble', healthCard: { subject: 'service:sample', kind: 'down' },
            asks: [{ n: 0, question: 'Sample is down.', recommended: -1, options: [{ label: 'Seen', detail: '' }] }] };
const card = rec => ctx.t.askCardHtml(m, m.asks[0], 1, { asks: { hubcard00001: { 0: { closed: true, at, ...rec } } } });
const all = () => ({ over: card({ closedBy: 'hub', closedWhy: 'over' }), replaced: card({ closedBy: 'hub', closedWhy: 'replaced' }),
  unknown: card({ closedBy: 'hub', closedWhy: 'constructor-like' }), person: card({ closedBy: 'person' }), old: card({}) });
const out = { later: all() };
ctx.t.askUndoOffer('hubcard00001:0');      // this page closed it a moment ago
out.now = all();
console.log(JSON.stringify(out));
"""

WORDS = {"over": "Closed by itself: the problem is over · 10:51",
         "replaced": "Closed by itself: a newer card says the latest · 10:51",
         "unknown": "Closed by itself · 10:51",
         "person": "Closed by you · 10:51",
         "old": "Closed by you · 10:51"}


@unittest.skipUnless(NODE, "node is not installed")
class ClosedCard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        r = subprocess.run([NODE, "-e", NODE_JS], input=json.dumps({"code": NOUN + "\n" + fold_block(SRC)}),
                           capture_output=True, encoding="utf-8", timeout=60)
        assert r.returncode == 0, r.stderr[-3000:]
        cls.got = json.loads(r.stdout.strip().splitlines()[-1])

    def test_it_says_who_closed_it_and_why(self):
        for when in ("later", "now"):
            said = {k: re.search(r'<span class="qa-dw">(.*?)</span>', h).group(1) for k, h in self.got[when].items()}
            self.assertEqual(said, WORDS, when)

    def test_only_the_persons_close_has_undo(self):
        self.assertEqual([k for k, h in self.got["later"].items() if "qa-undo" in h], [])
        self.assertEqual([k for k, h in self.got["now"].items() if "qa-undo" in h], ["person", "old"])


if __name__ == "__main__":
    unittest.main()

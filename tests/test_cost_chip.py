"""A task's cost chip shows tokens when there is no price.

Codex conversations carry tokens and no dollars (dashboard.py's task rows send
them as costTokens), so a Codex task's chip used to show nothing. index.html's
"Cost chip" block runs here in Node; skipped without Node.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
NODE = shutil.which("node")

JS = r"""
%s
const log = {};
log.fmt = [0, 7, 999, 1000, 1049, 12345, 99949, 450000, 999499, 999500, 4500000, 12345678].map(fmtTokens);
const T = (o) => ({ input: 0, output: 0, cacheWrite: 0, cacheRead: 0, ...o });
log.chips = [
  { cost: 0, costTokens: T({ input: 120000, output: 30000, cacheRead: 1200000 }) },   // Codex
  { cost: 1.234, costTokens: T({ input: 5 }) },                                        // priced
  { cost: 0, costTokens: T({}) },                                                      // nothing yet
  { cost: 0, costTokens: null },                                                       // an older hub
  { cost: 0.004, costTokens: T({ output: 950 }) },                                     // under a cent
  { cost: 0, costTokens: { input: -5, output: 'x', cacheRead: Infinity, cacheWrite: 2000 } },
  { cost: null },
].map(r => costChipHtml(r));
// A board card, the rest of it stubbed.
const ATTENTION_BY_ROOM = new Map(), ATTN_LABEL = {}, SELECTED_PROJECT = '';
const prioIcon = () => '<i class="prio-ico"></i>', prioOf = () => 3, taskStateChip = () => '<span class="run">Idle</span>', cardNowHtml = () => '';
const cardAgents = () => '', fmtAgo = () => '1m', taskNoHtml = () => '';
const boardOpenSet = () => new Set(), cardKey = r => r.roomId;   // #316: every card closed
const cexpHtml = () => '', cardBriefHtml = () => '', paceHoldHtml = () => '';
log.card = cardHtml({ roomId: 'room-1', sessionId: 's1', label: 'Codex task', projectName: 'P', updatedAt: 0,
                      cost: 0, costTokens: T({ input: 120000, output: 30000, cacheRead: 1200000 }) }, 60);
log.cardPriced = cardHtml({ roomId: 'room-2', sessionId: 's2', label: 'Claude task', updatedAt: 0, cost: 2.5, costTokens: T({ input: 9 }) }, 60);
log.cardNone = cardHtml({ roomId: 'room-3', sessionId: 's3', label: 'Fresh', updatedAt: 0, cost: 0, costTokens: null }, 60);
log.cardPts = cardHtml({ roomId: 'room-4', sessionId: 's4', label: 'Asked', updatedAt: 0, cost: 0, costTokens: null,
                         points: { open: 1, planned: 1, delivered: 2 } }, 60);
log.pts = [pointsCountText({ open: 0, planned: 0, delivered: 0 }), pointsCountText(null), pointsCountText({ open: 3, delivered: 0 }),
           pointsCountText({ open: 1, answered: 2 }),
           pointsCountText({ open: 4, delivered: 9, decisions: 1, totry: 2, news: 3 })];
console.log(JSON.stringify(log));
"""


def fn(src: str, head: str) -> str:
    i = src.index(head)
    return src[i:src.index("\n}\n", i) + 3]


@unittest.skipUnless(NODE, "node is not installed")
class CostChip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        i = INDEX.index("// ---- Cost chip: begin")
        src = "\n".join([re.search(r"^const esc = .*$", INDEX, re.M).group(0),
                         INDEX[INDEX.index("const fmtCost = "):INDEX.index("const fmtInt = ")],
                         INDEX[i:INDEX.index("// ---- Cost chip: end", i)], fn(INDEX, "function rowTitle("),
                         fn(INDEX, "function poWaitLoz("), fn(INDEX, "function gateChip("), fn(INDEX, "function cardHtml(")])
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "chip.cjs"
            script.write_text(JS % src, encoding="utf-8")
            proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        if proc.returncode:
            raise AssertionError(proc.stderr)
        cls.r = json.loads(proc.stdout)

    def test_tokens_read_as_a_person_reads_them(self):
        self.assertEqual(self.r["fmt"], ["0", "7", "999", "1k", "1k", "12k", "100k", "450k", "999k", "1M", "4.5M", "12M"])

    def test_a_codex_task_shows_its_tokens(self):
        codex, priced, empty, old, cent, junk, none = self.r["chips"]
        self.assertIn(">1.4M tokens</span>", codex)
        self.assertIn("in 120,000 · out 30,000 · cache w 0 · cache r 1,200,000", codex)
        self.assertIn("No price is known", codex)
        self.assertIn(">$1.23</span>", priced, "dollars where they are known")
        self.assertIn("Tokens: in 5", priced)
        self.assertEqual([empty, old, none], ["", "", ""], "nothing used, nothing shown")
        self.assertIn(">950 tokens</span>", cent)
        self.assertIn(">2k tokens</span>", junk, "only real counts are added up")

    def test_a_codex_card_shows_its_tokens(self):
        row1 = lambda html: re.search(r'<div class="crow1">(.*?)</div>', html).group(1)
        card = row1(self.r["card"])
        self.assertRegex(card, r'<span class="run">Idle</span> <span class="ccost" title="Tokens used: in 120,000 · out 30,000 · '
                               r'cache w 0 · cache r 1,200,000\. No price is known[^"]*">1\.4M tokens</span><span class="cproj"',
                         "after the run chip, before the project")
        self.assertIn('<span class="ccost" title="Retail per-token estimate', row1(self.r["cardPriced"]))
        self.assertIn(">$2.50</span>", row1(self.r["cardPriced"]))
        self.assertNotIn("ccost", self.r["cardNone"], "nothing used, nothing shown")

    def test_the_persons_points_are_quiet_words_on_the_card(self):
        # #394: a delivered answer is one "to check" (it was "new").
        self.assertIn('<span class="cpts" title="Needs you: 2 answers to check. '
                      'Open the chat to see them.">2 to check</span>', self.r["cardPts"])
        self.assertNotIn("cpts", self.r["cardNone"])
        self.assertEqual(self.r["pts"], ["", "", "", "2 to check", "1 decision · 2 to try · 3 to check"],
                         "only what waits on the person; a hub from before Needs you: answered is to check")
        self.assertIn(".cpts { font-size: var(--fs-100); color: var(--fg-muted);", INDEX)

    def test_the_row_and_the_card_use_it(self):
        self.assertIn("const costChip = costChipHtml(r);", INDEX)
        self.assertIn("${taskStateChip(r)}${gateChip(r)}${costChipHtml(r, 'ccost')}${changesChipHtml(r, 'ccost cchg')}${pointsCountHtml(r.points, 'cpts')}${proj}", fn(INDEX, "function cardHtml("))
        self.assertIn(".ccost { font-size: var(--fs-100); color: var(--fg-muted);", INDEX, "plain muted text, not a pill")


if __name__ == "__main__":
    unittest.main()

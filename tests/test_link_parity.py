"""#450: the hub reads a message's file links as the page draws them.

link_check.page_links (Python, what the hub checks) and the pages' shared
link block (JavaScript, what the person clicks) run on one made-up text with
every path style (tests/fixtures/link_styles.json): they must find the same
file links, with the same path, line and kind (hard: a link whatever the hub
says; soft: plain text until the hub has the place).
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import link_check  # noqa: E402
from test_links import NODE, PAGES, shared_block  # noqa: E402

CASES = json.loads((ROOT / "tests" / "fixtures" / "link_styles.json").read_text(encoding="utf-8"))

JS = r"""
globalThis.location = new URL('http://127.0.0.1:8765/');
const esc = s => (s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fileHref = (p, line) => '/fileview?path=' + encodeURIComponent(p) + (line ? '&line=' + line : '');
%s
const render = t => {
  // the page's span pass (mdToHtml): code spans first, then the running text
  const codes = [];
  const s = t.replace(/(`+)([^`\n]|[^`\n][^\n]*?[^`\n])\1(?!`)/g, (m, ticks, body) =>
    '\uE005' + (codes.push(codeSpanHtml(ticks.length > 1 ? body.trim() : body)) - 1) + '\uE006');
  const keep = [];
  return codes.join(' ') + ' ' + unlinkify(linkify(esc(s), keep), keep);
};
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(cases.map(render)));
"""


def js_links(html: str) -> list[tuple[str, int, bool]]:
    import re
    out = []
    for a in re.findall(r'<a href="(/fileview\?[^"]*)"[^>]*class="file-link( file-soft)?', html):
        q = parse_qs(urlparse(a[0].replace("&amp;", "&")).query)
        out.append((q["path"][0], int(q.get("line", ["0"])[0]), not a[1]))
    return sorted(out)


@unittest.skipUnless(NODE, "node is not installed")
class SameLinksAsThePage(unittest.TestCase):
    def test_every_path_style(self):
        prog = JS % shared_block(PAGES["index.html"])
        r = subprocess.run([NODE, "-e", prog], input=json.dumps(CASES), capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        pages = json.loads(r.stdout)
        bad = []
        for text, html in zip(CASES, pages):
            mine = sorted((x["path"], x["line"], x["hard"]) for x in link_check.page_links(text))
            if mine != js_links(html):
                bad.append(f"{text!r}\n   page: {js_links(html)}\n   hub:  {mine}")
        self.assertEqual(bad, [], "\n".join(bad))

    def test_a_fenced_block_has_no_links(self):
        self.assertEqual(link_check.page_links("```\n/home/someone/a.md\n```"), [])


if __name__ == "__main__":
    unittest.main()

"""The page's side of readable names (#447, GitHub issue 79 step 2).

index.html keeps the name a person reads for each path (``WS_NAMES``): a
folder's listing fills it, and a path no listing showed is asked of
``/api/files/names``. The block runs here in Node (skipped without it):

* a path with no known name reads as its file name;
* a listing's titles are kept, an entry without one reads as its name, a link
  is left alone, and only a change repaints;
* paths are asked for together, a moment later, at most 200 at a time, never
  twice; a null answer keeps the file name; a failed ask is not retried in a
  loop;
* Recent's first line is the readable name only when it is not the file name.

It also checks the page shows the name where the spec says (tab, panel, its
window, file header) and keeps the real path where it says (tooltip, path bar).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
FILEVIEW = (ROOT / "fileview.html").read_text(encoding="utf-8").replace("\r\n", "\n")
NODE = shutil.which("node")


def line(pat: str) -> str:
    return re.search(pat, INDEX, re.M).group(0)


def block(name: str) -> str:
    i = INDEX.index(f"// ---- {name}: begin")
    return INDEX[i:INDEX.index(f"// ---- {name}: end", i)]


def fn(src: str, head: str) -> str:
    i = src.index(head)
    return src[i:src.index("\n}\n", i) + 3]


JS = r"""
%s
const asked = [], painted = [];
let FAIL = false, ANSWER = null;
const timers = [];
const setTimeout = (f, ms) => { timers.push(f); return timers.length; };
async function run() { while (timers.length) await timers.shift()(); }
async function api(url) {
  const q = JSON.parse(decodeURIComponent(url.split('?q=')[1]));
  asked.push(q.paths.length);
  if (FAIL) throw new Error('500');
  return { names: q.paths.map((p, i) => ANSWER ? ANSWER(p, i) : 'Title of ' + wsTabName(p)) };
}
const WS_VIEWS = new Map([['k', { find: null, frames: new Map(), tabs: [] }]]);
function wsPaintTabs() { painted.push('tabs'); }
function wsfPaint() {}
const out = {};
(async () => {
  out.fallback = [wsReadable('/a/b/notes.md'), wsReadable('C:\\x\\y.md'), wsReadableOnly('/a/b/notes.md')];
  wsNamesFromDir('/d', [{ name: 'plan.md', title: 'The plan' }, { name: 'app.py' }, { name: 'ln.md', link: true, title: 'Linked' }]);
  out.fromDir = [wsReadable('/d/plan.md'), wsReadable('/d/app.py'), WS_NAMES.has(wsNorm('/d/ln.md')), painted.length];
  wsNamesFromDir('/d', [{ name: 'plan.md', title: 'The plan' }, { name: 'app.py' }]);
  out.samePaints = painted.length;
  out.only = [wsReadableOnly('/d/plan.md'), wsReadableOnly('/d/app.py')];
  // Asked together, a moment later, 200 at a time, never twice.
  const many = Array.from({ length: 250 }, (_, i) => '/m/f' + i + '.md');
  wsNamesWant(many.slice(0, 100)); wsNamesWant(many.slice(100)); wsNamesWant(['/d/plan.md', '', null]);
  out.beforeTick = asked.length;
  await run();
  out.asked = asked.slice();
  out.many = [wsReadable('/m/f0.md'), wsReadable('/m/f249.md')];
  wsNamesWant(many); await run();
  out.askedAgain = asked.length;
  // null keeps the file name, and it is not asked again.
  ANSWER = () => null;
  wsNamesWant(['/n/x.md']); await run();
  wsNamesWant(['/n/x.md']); await run();
  out.nulls = [wsReadable('/n/x.md'), asked.length];
  // A failed ask drops the paths: shown by their names, not asked in a loop.
  FAIL = true;
  wsNamesWant(['/f/a.md', '/f/b.md']); await run();
  out.failed = [wsReadable('/f/a.md'), WS_NAMES_ASK.size, timers.length];
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node is not installed")
class TheNames(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = "\n".join([line(r"^const wsNorm = .*$"), fn(INDEX, "function wsJoin("),
                         line(r"^const wsTabName = .*$"), block("Readable names")])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.js"
            p.write_text(JS % src, encoding="utf-8")
            proc = subprocess.run([NODE, str(p)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        if proc.returncode:
            raise AssertionError(proc.stderr)
        cls.o = json.loads(proc.stdout)

    def test_an_unknown_path_reads_as_its_file_name(self):
        self.assertEqual(self.o["fallback"], ["notes.md", "y.md", ""])

    def test_a_listing_fills_the_names(self):
        self.assertEqual(self.o["fromDir"], ["The plan", "app.py", False, 1], "a link is left to /api/files/names")
        self.assertEqual(self.o["samePaints"], 1, "the same listing again repaints nothing")
        self.assertEqual(self.o["only"], ["The plan", ""])

    def test_paths_are_asked_together_and_once(self):
        o = self.o
        self.assertEqual(o["beforeTick"], 0, "not at once: a moment later")
        self.assertEqual(o["asked"], [200, 50], "200 at a time; a known name is not asked")
        self.assertEqual(o["many"], ["Title of f0.md", "Title of f249.md"])
        self.assertEqual(o["askedAgain"], 2)

    def test_no_name_keeps_the_file_name_and_a_failure_is_not_retried(self):
        self.assertEqual(self.o["nulls"], ["x.md", 3])
        self.assertEqual(self.o["failed"], ["a.md", 0, 0])


class TheNameIsShownWhereItShould(unittest.TestCase):
    def test_tab_panel_window_and_header(self):
        tabs = fn(INDEX, "function wsPaintTabs(")
        self.assertIn("name = wsReadable(t.path)", tabs, "the tab")
        self.assertIn("wsNamesWant(", tabs)
        add = fn(INDEX, "function wsPanelAdd(")
        self.assertIn("title: wsReadable(t.path)", add, "the panel")
        self.assertNotIn("f.title = wsTabName(", INDEX, "the file's window")
        self.assertIn("return wsReadable(e.path)", fn(INDEX, "function pdPanelName("))
        self.assertIn("pdFileTitles()", fn(INDEX, "function pdSyncTitles("))
        self.assertIn("wsNamesFromDir(dir, d.entries)", fn(INDEX, "async function wsFetchDir("))
        self.assertIn("j.title", FILEVIEW, "the file header follows a save")
        self.assertIn("function fvNamePaint(", FILEVIEW)

    def test_the_tooltip_keeps_the_real_path(self):
        tabs = fn(INDEX, "function wsPaintTabs(")
        self.assertRegex(tabs, r'title="\$\{esc\([^)]*t\.path')


if __name__ == "__main__":
    unittest.main()

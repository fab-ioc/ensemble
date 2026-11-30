"""Go to file finds a file by its readable name and by its real name (issue 79
step 3). The hub's file list carries each document's readable name
(readable_names.readable_name, #447's cache: a heading is read once per file
version); the page matches a query against both, best of the two, and shows
the readable name over the path, the letters found marked where they were
found (#447's drawing)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard  # noqa: E402
import readable_names  # noqa: E402
from test_workspace_find import find_block  # noqa: E402

NODE = shutil.which("node")
INDEX = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")

# A project's files as the hub lists them, with the readable names it sends.
FILES = [
    "Documents/ED-24-slack-channel-per-shared-initiative.md",
    "Documents/#24 A Slack channel per shared initiative.md",
    "Documents/ED-31-queue-sizing.html",
    "Documents/ED-7-notes.md",
    "Documents/ED-8-notes.md",
    "repo/dashboard.py",
    "repo/slack_router.py",
]
TITLES = {
    "Documents/ED-24-slack-channel-per-shared-initiative.md": "A Slack channel per shared initiative",
    "Documents/ED-31-queue-sizing.html": "How big each queue should be",
    "Documents/ED-7-notes.md": "Meeting notes",
    "Documents/ED-8-notes.md": "Meeting notes",
}

JS = r"""
%s
const files = %s, titles = %s, log = {};
const wsRecentLike = (q, path, title) => { const m = wsFuzzy(q, path); return [{ path, hits: m.hits, title }]; };
const rank = (q, n) => wsFuzzyRank(q, files, n || 10, files.map(wsfLower), titles).items;
const brief = q => rank(q).map(x => [x.path, x.at]);
for (const q of ['slack channel', 'ED-24-slack', 'ED-24', 'queue should', '#24 slack', 'zzqx', 'meeting notes', 'notes'])
  log[q] = brief(q);
log.both = wsFuzzyBoth('ab', 'x/ab.md', undefined, 'ab.md');
log.html = wsGotoHtml('u', [...rank('slack channel', 2), ...rank('ED-24-slack', 1)]);
log.noTitle = wsGotoHtml('u', rank('dash', 1));
// Recent passes a readable name even when it is the file's own name.
log.recentSame = wsGotoHtml('u', wsRecentLike('index', 'repo/index.html', 'index.html'));
// A longer query searches what the shorter one found, titles included.
const wide = wsFuzzyRank('q', files, 50, files.map(wsfLower), titles);
log.narrow = [wsFuzzyRank('queue', wide.pool, 50, wide.poolLower, titles).items.map(x => x.path),
              rank('queue', 50).map(x => x.path)];

// 2,000 files in a documents project, half with a heading: one query, timed.
const big = [], bt = {};
for (let k = 0; k < 2000; k++) {
  const p = `Documents/ED-${k}/ED-${k}-design-note-number-${k}.md`;
  big.push(p);
  if (k %% 2) bt[p] = `Design note ${k}: the queue and its retry policy`;
}
const bl = big.map(wsfLower);
const time = q => { const t = performance.now(); const r = wsFuzzyRank(q, big, WSF_SHOWN, bl, bt); return [r.total, performance.now() - t]; };
for (let i = 0; i < 3; i++) time('retry');
log.big = ['r', 'retry', 'queue retry', 'ED-1999', 'design note 1999'].map(time);
console.log(JSON.stringify(log));
"""


@unittest.skipUnless(NODE, "node is not installed")
class Matching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "goto.cjs"
            script.write_text(JS % (find_block(), json.dumps(FILES), json.dumps(TITLES)), encoding="utf-8")
            proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=120)
        if proc.returncode:
            raise AssertionError(proc.stderr)
        cls.r = json.loads(proc.stdout)

    def test_by_words_of_the_heading(self):
        got = self.r["slack channel"]
        self.assertEqual(got[0], ["Documents/ED-24-slack-channel-per-shared-initiative.md", "title"])
        self.assertIn(["Documents/#24 A Slack channel per shared initiative.md", "path"], got)
        self.assertEqual(self.r["queue should"], [["Documents/ED-31-queue-sizing.html", "title"]],
                         "an HTML page by its title; its real name has no 'should'")

    def test_by_the_real_name(self):
        self.assertEqual(self.r["ED-24-slack"][0], ["Documents/ED-24-slack-channel-per-shared-initiative.md", "path"])

    def test_by_a_task_reference(self):
        got = self.r["ED-24"]
        self.assertEqual(got[0], ["Documents/ED-24-slack-channel-per-shared-initiative.md", "path"])

    def test_an_old_name_with_spaces_and_a_hash(self):
        self.assertEqual(self.r["#24 slack"][0], ["Documents/#24 A Slack channel per shared initiative.md", "path"])

    def test_no_match(self):
        self.assertEqual(self.r["zzqx"], [])

    def test_a_tie_between_two_files_keeps_todays_order(self):
        # Same heading, same score: the shorter path first, then the path A to Z.
        got = self.r["meeting notes"]
        self.assertEqual(got[:2], [["Documents/ED-7-notes.md", "title"], ["Documents/ED-8-notes.md", "title"]])

    def test_a_tie_between_a_files_two_names_marks_the_readable_one(self):
        self.assertEqual(self.r["both"]["at"], "title")

    def test_rows_show_the_readable_name_over_the_path(self):
        html = self.r["html"]
        # Found by the heading: marked in the readable name, the path line plain.
        self.assertIn('<span class="wsr-nm">A <mark class="match">Slack</mark> <mark class="match">channel</mark> per shared initiative</span>'
                      '<span class="wsr-path">Documents/ED-24-slack-channel-per-shared-initiative.md</span>', html)
        # An old name that reads: its own name first, the letters marked there.
        self.assertIn('<span class="wsr-nm">#24 A <mark class="match">Slack</mark> <mark class="match">channel</mark> per shared initiative.md</span>'
                      '<span class="wsr-path">Documents/#24 A Slack channel per shared initiative.md</span>', html)
        # Found by the real name: the readable name plain, marked in the path.
        self.assertIn('<span class="wsr-nm">A Slack channel per shared initiative</span><span class="wsr-path">Documents/'
                      '<mark class="match">ED-24-slack</mark>-channel-per-shared-initiative.md</span>', html)
        self.assertEqual(html.count('class="wsr two"'), 3)
        self.assertIn('<span class="wsr-nm"><mark class="match">dash</mark>board.py</span><span class="wsr-path">repo/dashboard.py</span>',
                      self.r["noTitle"], "a code file: its name, then its path")

    def test_a_recent_row_whose_name_is_its_file_name_marks_the_name(self):
        self.assertIn('<span class="wsr-nm"><mark class="match">index</mark>.html</span><span class="wsr-path">repo/index.html</span>',
                      self.r["recentSame"])

    def test_a_longer_query_narrows_with_titles(self):
        narrowed, full = self.r["narrow"]
        self.assertEqual(narrowed, full)
        self.assertIn("Documents/ED-31-queue-sizing.html", full)

    def test_a_query_over_2000_files_is_fast(self):
        for total, ms in self.r["big"]:
            self.assertLess(ms, 100, f"{total} files ranked in {ms:.1f} ms")
        self.assertEqual(self.r["big"][4][0] >= 1, True)


class HubList(unittest.TestCase):
    def setUp(self):
        readable_names.forget()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "home"
        d = self.root / "Documents"
        d.mkdir(parents=True)
        p = mock.patch.object(dashboard, "workspace_access_ok", lambda path: str(path).startswith(self._tmp.name))
        p.start()
        self.addCleanup(p.stop)
        (d / "ED-24-slack-channel-per-shared-initiative.md").write_text("# A Slack channel per shared initiative\n", encoding="utf-8")
        (d / "#24 A Slack channel per shared initiative.md").write_text("plain\n", encoding="utf-8")
        (d / "ED-31-queue-sizing.html").write_text("<title>How big each queue should be</title>", encoding="utf-8")
        (d / "ED-9-load-test.png").write_bytes(b"\x89PNG\r\n")
        (d / "tool.py").write_text("# x\n", encoding="utf-8")
        repo = self.root / "repo"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        (repo / "README-notes.md").write_text("# Ensemble\n", encoding="utf-8")

    def titles(self):
        code, d = dashboard.ws_files(str(self.root))
        self.assertEqual(code, 200, d)
        return d

    def test_the_list_carries_readable_names_that_differ(self):
        d = self.titles()
        self.assertEqual(d["titles"], {
            "Documents/ED-24-slack-channel-per-shared-initiative.md": "A Slack channel per shared initiative",
            "Documents/ED-31-queue-sizing.html": "How big each queue should be",
            "Documents/ED-9-load-test.png": "ED-9 load test",
        }, "an old name that reads, code and a checkout's files keep their names")
        self.assertFalse(d["titlesPartial"])
        self.assertIn("repo/README-notes.md", d["files"])

    def test_a_second_list_reads_no_file(self):
        self.titles()
        reads = readable_names.stats()["reads"]
        with mock.patch.object(readable_names, "_from_file", side_effect=AssertionError("read")):
            d = self.titles()
        self.assertEqual(readable_names.stats()["reads"], reads)
        self.assertEqual(d["titles"]["Documents/ED-24-slack-channel-per-shared-initiative.md"],
                         "A Slack channel per shared initiative")

    def test_an_edited_heading_is_read_again(self):
        self.titles()
        f = self.root / "Documents" / "ED-24-slack-channel-per-shared-initiative.md"
        f.write_text("# One channel per initiative, shared\n", encoding="utf-8")
        os.utime(f, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
        self.assertEqual(self.titles()["titles"]["Documents/ED-24-slack-channel-per-shared-initiative.md"],
                         "One channel per initiative, shared")

    def test_past_its_time_the_list_reads_nothing_more(self):
        with mock.patch.object(dashboard, "WS_TITLES_READ_S", -1), \
                mock.patch.object(readable_names, "_from_file", side_effect=AssertionError("read")):
            d = self.titles()
        self.assertTrue(d["titlesPartial"])
        self.assertEqual(d["titles"]["Documents/ED-24-slack-channel-per-shared-initiative.md"],
                         "ED-24 slack channel per shared initiative", "its name with spaces, until a later list")
        d = self.titles()
        self.assertFalse(d["titlesPartial"])
        self.assertEqual(d["titles"]["Documents/ED-24-slack-channel-per-shared-initiative.md"],
                         "A Slack channel per shared initiative")


# The page's list (wsfList) over a hub that answers partial names first:
# while Go to file is on screen it reads the list again until all are there.
LIST_JS = r"""
%s
%s
%s
let calls = 0, timers = [], painted = [];
const answers = [
  { root: '/r', files: ['D/ED-1-a.md', 'D/ED-2-b.md'], titles: { 'D/ED-1-a.md': 'First' , 'D/ED-2-b.md': 'ED-2 b' }, titlesPartial: true },
  { root: '/r', files: ['D/ED-1-a.md', 'D/ED-2-b.md'], titles: { 'D/ED-1-a.md': 'First' , 'D/ED-2-b.md': 'ED-2 b' }, titlesPartial: true },
  { root: '/r', files: ['D/ED-1-a.md', 'D/ED-2-b.md'], titles: { 'D/ED-1-a.md': 'First' , 'D/ED-2-b.md': 'Second heading' }, titlesPartial: false },
];
const api = async () => answers[Math.min(calls++, answers.length - 1)];
const wsNorm = p => p, docsFindStale = () => false;
const wsfRoot = v => v.roots[0] || null;
const wsfRank = v => { const r = wsFuzzyRank('second heading', v.find.list.files, 10, null, v.find.list.titles); painted.push(r.items.map(x => x.path)); };
const wsfPaint = () => {};
globalThis.setTimeout = (fn, ms) => { timers.push([fn, ms]); return timers.length; };
globalThis.clearTimeout = () => {};
const v = { find: { mode: 'files', q: 'second heading' }, roots: [{ path: '/r' }], el: { isConnected: true }, ctx: {} };
const log = {};
(async () => {
  await wsfList(v);
  log.first = [calls, timers.length, timers[0] && timers[0][1], painted.slice()];
  for (let i = 0; i < 5 && timers.length; i++) { const [fn] = timers.shift(); fn(); await new Promise(r => setImmediate(r)); await new Promise(r => setImmediate(r)); }
  log.after = [calls, timers.length, painted[painted.length - 1], v.find.list.partial];
  // Off screen: no list is read; the next use of the box reads it.
  answers.push(answers[0]); v.find.list.partial = true; v.el.isConnected = false;
  await wsfList(v); const n = calls, scheduled = timers.length;
  for (const [fn] of timers.splice(0)) fn();
  await new Promise(r => setImmediate(r));
  log.hidden = [n, calls, scheduled];
  console.log(JSON.stringify(log));
})();
"""


@unittest.skipUnless(NODE, "node is not installed")
class PartialList(unittest.TestCase):
    def test_a_partial_list_is_read_again_until_its_names_are_all_there(self):
        def fn(name):
            i = INDEX.index(("async function " if name == "wsfList" else "function ") + name + "(")
            return INDEX[i:INDEX.index("\n}\n", i) + 3]
        js = LIST_JS % (find_block(), fn("wsfList"), fn("wsfTitlesLater"))
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        calls, timers, ms, painted = r["first"]
        self.assertEqual((calls, timers), (1, 1), "a partial list schedules another read")
        self.assertGreater(ms, 0)
        self.assertEqual(painted, [[]], "the later file's heading is not known yet")
        calls, timers, last, partial = r["after"]
        self.assertEqual(calls, 3, "read again while partial, then stopped")
        self.assertEqual(timers, 0)
        self.assertFalse(partial)
        self.assertEqual(last, ["D/ED-2-b.md"], "the later heading is found once read")
        n, after, scheduled = r["hidden"]
        self.assertEqual((n, scheduled), (4, 1), "the next use reads a partial list again")
        self.assertEqual(after, n, "nothing is read for a box not on screen")


class Page(unittest.TestCase):
    def test_go_to_file_ranks_with_the_lists_titles(self):
        self.assertIn("l.lower, l.titles);", INDEX)
        self.assertIn("old.tkey === list.tkey", INDEX, "a list whose names changed repaints")
        self.assertIn("wsFuzzyRank(q, extra.map(e => e.path), WSF_SHOWN, null, titles)", INDEX,
                      "the Documents outside the root are found by their readable names too")


if __name__ == "__main__":
    unittest.main()

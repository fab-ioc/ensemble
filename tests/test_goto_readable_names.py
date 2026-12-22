"""Go to file finds a file by its readable name and by its real name (issue 79
step 3). The hub's file list carries each document's readable name
(readable_names.readable_name, #447's cache: a heading is read once per file
version); the page matches a query against both, best of the two, and shows
the readable name over the path, the letters found marked where they were
found (#447's drawing)."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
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
// A hub that answers `answers` in turn, then the last one for ever; timers
// kept by id, so a cleared one never fires.
const sim = (answers, onScreen) => {
  let calls = 0, id = 0;
  const timers = new Map(), painted = [], delays = [];
  globalThis.api = async () => answers[Math.min(calls++, answers.length - 1)];
  globalThis.setTimeout = (fn, ms) => { timers.set(++id, fn); delays.push(ms); return id; };
  globalThis.clearTimeout = t => { timers.delete(t); };
  globalThis.wsfRank = v => { const r = wsFuzzyRank('second heading', v.find.list.files, 10, null, v.find.list.titles); painted.push(r.items.map(x => x.path)); };
  const v = { find: { mode: 'files', q: 'second heading' }, roots: [{ path: '/r' }], el: { isConnected: onScreen }, ctx: {} };
  const tick = () => new Promise(r => setImmediate(r));
  // Every pending timer fires, one after the other, at most n times.
  const fire = async n => { let k = 0; for (; k < n && timers.size; k++) { const [t, fn] = timers.entries().next().value; timers.delete(t); fn(); await tick(); await tick(); } return k; };
  return { v, fire, tick, s: () => ({ calls, pending: timers.size, painted: painted.slice(), delays: delays.slice() }) };
};
const wsNorm = p => p, docsFindStale = () => false, wsfPaint = () => {};
const wsfRoot = v => v.roots[0] || null;
const files = ['D/ED-1-a.md', 'D/ED-2-b.md'];
const partial = { root: '/r', files, titles: { 'D/ED-1-a.md': 'First', 'D/ED-2-b.md': 'ED-2 b' }, titlesPartial: true };
const full = { root: '/r', files, titles: { 'D/ED-1-a.md': 'First', 'D/ED-2-b.md': 'Second heading' }, titlesPartial: false };
const log = {};
(async () => {
  // Partial twice, then all the names: the later heading is found, and reading stops.
  let h = sim([partial, partial, full], true);
  await wsfList(h.v);
  log.first = h.s();
  // Typing in the box (each change calls wsfList) reads nothing more meanwhile.
  for (let i = 0; i < 5; i++) { await wsfList(h.v); await h.tick(); }
  log.typed = h.s();
  await h.fire(10);
  log.after = { ...h.s(), partial: h.v.find.list.partial };
  // A hub that stays partial: read again later and later, then left to the 30 s rule.
  h = sim([partial], true);
  await wsfList(h.v);
  const fired = await h.fire(20);
  log.stuck = { ...h.s(), fired };
  // Off screen: the timer reads nothing; the next use of the box, once due, does.
  h = sim([partial], false);
  await wsfList(h.v);
  await h.fire(5);
  const hid = h.s();
  await wsfList(h.v); const early = h.s().calls;
  h.v.find.list.at -= h.v.find.list.wait; await wsfList(h.v);
  log.hidden = { ...hid, early, due: h.s().calls };
  // Put back on screen before the wait is over, its timer spent off screen:
  // the next use sets a timer for the rest of the wait, which reads the list.
  h = sim([partial, full], false);
  await wsfList(h.v);
  await h.fire(5);
  h.v.el.isConnected = true;
  const before = h.s();
  await wsfList(h.v);
  const armed = h.s();
  await h.fire(5);
  log.back = { before, armed, after: h.s(), partial: h.v.find.list.partial };
  console.log(JSON.stringify(log));
})();
"""


@unittest.skipUnless(NODE, "node is not installed")
class PartialList(unittest.TestCase):
    """A list whose readable names are not all read yet (titlesPartial)."""

    @classmethod
    def setUpClass(cls):
        def fn(name):
            i = INDEX.index(("async function " if name == "wsfList" else "function ") + name + "(")
            return INDEX[i:INDEX.index("\n}\n", i) + 3]
        js = LIST_JS % (find_block(), fn("wsfList"), fn("wsfTitlesLater"))
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert out.returncode == 0, out.stderr
        cls.r = json.loads(out.stdout)

    def test_it_is_read_again_until_its_names_are_all_there(self):
        first, after = self.r["first"], self.r["after"]
        self.assertEqual((first["calls"], first["pending"]), (1, 1), "a partial list sets one timer")
        self.assertEqual(first["painted"], [[]], "the later file's heading is not known yet")
        self.assertEqual(after["calls"], 3, "read again while partial, then stopped")
        self.assertEqual(after["pending"], 0)
        self.assertFalse(after["partial"])
        self.assertEqual(after["painted"][-1], ["D/ED-2-b.md"], "the later heading is found once read")

    def test_typing_reads_no_list_before_its_time(self):
        self.assertEqual((self.r["typed"]["calls"], self.r["typed"]["pending"]), (1, 1))

    def test_a_hub_that_stays_partial_is_read_later_and_later_then_left(self):
        stuck = self.r["stuck"]
        self.assertEqual(stuck["delays"], [3000, 6000, 12000, 24000], "doubled each time no name came")
        self.assertEqual((stuck["calls"], stuck["pending"], stuck["fired"]), (5, 0, 4),
                         "then no timer: the list is read when the box is used, 30 s on")

    def test_a_box_not_on_screen_reads_nothing(self):
        self.assertEqual(self.r["hidden"]["calls"], 1)
        self.assertEqual(self.r["hidden"]["pending"], 0)
        self.assertEqual(self.r["hidden"]["early"], 1, "a use of the box before its wait reads nothing")
        self.assertEqual(self.r["hidden"]["due"], 2, "a use once it is due reads it")

    def test_a_box_put_back_before_the_wait_reads_the_list_when_it_is_over(self):
        b = self.r["back"]
        self.assertEqual((b["before"]["calls"], b["before"]["pending"]), (1, 0))
        self.assertEqual((b["armed"]["calls"], b["armed"]["pending"]), (1, 1), "no read yet, a timer for the rest of the wait")
        self.assertLessEqual(b["armed"]["delays"][-1], 3000)
        self.assertEqual((b["after"]["calls"], b["after"]["pending"]), (2, 0))
        self.assertFalse(b["partial"])
        self.assertEqual(b["after"]["painted"][-1], ["D/ED-2-b.md"], "the later heading is found")
        self.assertIn("f.list.key !== wsNorm(root.path) || f.list.partial) wsfList(v);", INDEX,
                      "putting the box back with a query asks for the list")


class Page(unittest.TestCase):
    def test_go_to_file_ranks_with_the_lists_titles(self):
        self.assertIn("l.lower, l.titles);", INDEX)
        self.assertIn("old.tkey === list.tkey", INDEX, "a list whose names changed repaints")
        self.assertIn("wsFuzzyRank(q, extra.map(e => e.path), WSF_SHOWN, null, titles)", INDEX,
                      "the Documents outside the root are found by their readable names too")


if __name__ == "__main__":
    unittest.main()

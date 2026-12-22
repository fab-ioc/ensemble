"""Every way that led to Needs you lands on the list's Needs you (#135).

The bell, its tray's Show all, the Needs you page and its `#needs` address are
gone; the list's first group is Needs you. index.html's goHome, swFocusNeeds,
swShowNeeds and the last-conversation helpers run here in Node over a stand-in
list (skipped without Node): on a desktop the list scrolls to Needs you and
focuses its head (by project, the first row that needs you), and an empty
middle opens the last conversation, else the first Needs you entry; on a phone
it lands where #307 says: the PO's conversation, else the last one, else the
list, and what waits is its Inbox pane. A list filter that would hide an entry gives
way, and a PO remembered where the dock failed opens in its drawer. The wiring (the wordmark, `#needs` at load and on
hashchange, a page saved on the old Needs you page) is read from the source.
Since #306 a computer's list is hidden by default; then the wordmark and
`#needs` open the Inbox instead.
The real page is driven in tests/test_middle.py (#needs in Chrome).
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


def fn(src: str, head: str) -> str:
    i = src.index(head)
    return src[i:src.index("\n}\n", i) + 3]


JS = r"""
%s
const log = {};
let PHONE = false, SELECTED_PROJECT = 'p1', SELECTED_SID = null, PH_CARDS = true, ALL_ROWS = [], calls = [];
// A phone's panes (#307): goHome closes the one open and lands on the
// project's PO conversation, else the last conversation (phOpenHome), else
// the list; what waits (#needs, Show all) is the Inbox pane.
let PH_FROM = 'x', PANE = null, PO_ROW = null, HOME_CONV = false;
function phPane(p) { PANE = p; }
const poRowOf = pj => PO_ROW;
const phOpenHome = () => { calls.push('phOpenHome'); return HOME_CONV; };
function phPanesClose() {}
const store = new Map();
const localStorage = { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => { calls.push('save'); store.set(k, String(v)); },
                       removeItem: k => store.delete(k) };
// The list's filter, and the Needs you entries it would show without it.
const SW_KEY = 'cd-switcher';
let SW_SHOWN = 'frozen', NEEDS = [];
const swProject = () => store.get(SW_KEY + '-project') || '';
const swGroups = (rows, items, projects, o) => ({ needs: NEEDS.filter(e => !o.project || e.pid === o.project) });
const attentionItems = () => [], registeredProjects = () => [];
// A PO's conversation: the dock, or where it failed to load, the drawer.
const PD = { failed: '' };
let PO_PEEK = false, PO_PIN = '';
const renderPo = () => {};
const openPoOf = pj => calls.push('drawer:' + pj.id);
const phoneNow = () => PHONE;
const midLeave = () => calls.push('midLeave');
const renderRows = () => calls.push('renderRows');
const swRender = () => calls.push('swRender');
const openDetail = sid => { calls.push('openDetail:' + sid); body.open = true; };
const openProjectPage = pid => calls.push('project:' + pid);
const pdReveal = id => calls.push('reveal:' + id);
// #306: on a computer the list is hidden by default; then home is the Inbox.
let LIST_SHOWN = true;
const ldListShown = () => LIST_SHOWN;
const ibxOpen = () => calls.push('inbox');
const PROJECTS = { p1: { id: 'p1', poRoomId: 'po-1' }, p2: { id: 'p2', poRoomId: '' } };
const projectById = id => PROJECTS[id] || null;
const body = { open: false, classList: { contains: c => c === 'detail-open' && body.open } };
// The list: a Needs you head (grouped by status) or its rows (by project).
let byProject = false, focused = null;
const node = (name, isRow) => ({ name, attrs: {}, clicked: 0,
  matches: s => s === '.sw-row' && isRow,
  setAttribute(k, v) { this.attrs[k] = v; }, scrollIntoView(o) { this.scrolled = o; },
  focus(o) { focused = this.name; this.focusOpts = o; }, click() { this.clicked++; calls.push('click:' + this.name); } });
let head, firstRow;
const reset = () => { head = node('needs-head', false); firstRow = node('needs-row', true); focused = null; calls = []; };
const list = { querySelector: s => s === '[data-group="needs"] > .sw-ghead' ? (byProject ? null : head)
                                   : s === '.sw-row.needs, .sw-row.needs-in' ? firstRow : null };
const document = { body, getElementById: id => id === 'sw-list' ? list : null,
                   querySelector: s => s === '#sw-list .sw-row.needs, #sw-list .sw-row.needs-in' ? firstRow : null };

// The wordmark on a desktop: the middle empties, the list shows Needs you.
reset(); goHome();
log.homeDesk = { calls, focused, tab: head.attrs.tabindex, scrolled: head.scrolled, project: SELECTED_PROJECT, cards: PH_CARDS };
// On a phone (#307), panes closed: no PO and no conversation, the list, nothing to scroll to.
reset(); PHONE = true; SELECTED_PROJECT = 'p1'; PANE = 'inbox'; goHome();
log.homePhone = { calls, focused, project: SELECTED_PROJECT, cards: PH_CARDS, pane: PANE, from: PH_FROM };
// The project's PO: its conversation, the project kept.
reset(); SELECTED_PROJECT = 'p1'; PH_CARDS = true; PO_ROW = {}; goHome();
log.homePhonePo = { calls, project: SELECTED_PROJECT, cards: PH_CARDS };
PO_ROW = null;
// No PO here, a conversation to go back to: that conversation.
reset(); SELECTED_PROJECT = 'p1'; PH_CARDS = true; HOME_CONV = true; goHome();
log.homePhoneConv = { calls, cards: PH_CARDS };
HOME_CONV = false;
// #needs, the old Show all and a page saved on the old Needs you page, on a phone: the Inbox pane.
reset(); SELECTED_PROJECT = 'p1'; PH_CARDS = true; PANE = ''; swShowNeeds();
log.needsPhone = { calls, project: SELECTED_PROJECT, cards: PH_CARDS, focused, pane: PANE };
PHONE = false;
// A desktop with a conversation open keeps it; Needs you comes into view.
reset(); SELECTED_PROJECT = 'p1'; swShowNeeds();
log.needsKeeps = { calls, focused };
// A desktop's empty middle: the last conversation, remembered per browser.
reset(); SELECTED_PROJECT = null; ALL_ROWS = [{ sessionId: 's1' }]; rememberConv({ sid: 's1' }); rememberConv({ sid: 's1' });
log.saves = calls.filter(c => c === 'save').length;
calls = []; swShowNeeds();
log.needsLast = { calls, focused };
// Its task gone: the first Needs you entry.
reset(); body.open = false; ALL_ROWS = []; swShowNeeds();
log.needsFirst = { calls, focused };
// A PO remembered: its project's screen, the PO chat revealed.
reset(); rememberConv({ po: 'p1' }); calls = []; swShowNeeds();
log.needsPo = calls;
// A project whose PO is gone: the first Needs you entry.
reset(); rememberConv({ po: 'p2' }); calls = []; openDefaultConv();
log.poGone = calls;
// Grouped by project: the first row that needs you, focused as it is.
reset(); byProject = true; SELECTED_PROJECT = 'p1'; swShowNeeds();
log.byProject = { focused, tab: firstRow.attrs.tabindex, scrolled: firstRow.scrolled };
// A project chosen in the list's filter that hides a Needs you entry gives way.
byProject = false;
store.set(SW_KEY + '-project', 'p1'); NEEDS = [{ pid: 'p1' }, { pid: 'p2' }]; SW_SHOWN = 'frozen';
reset(); swShowNeeds();
log.filterHides = { project: swProject(), shown: SW_SHOWN, calls };
store.set(SW_KEY + '-project', 'p1'); NEEDS = [{ pid: 'p1' }]; SW_SHOWN = 'frozen';
reset(); goHome();
log.filterFits = { project: swProject(), shown: SW_SHOWN };
PHONE = true; NEEDS = [{ pid: '' }];
reset(); PANE = ''; swShowNeeds();
log.filterPhone = { pane: PANE, calls };
PHONE = false; store.delete(SW_KEY + '-project');
// A PO remembered where the dock failed to load: its drawer.
reset(); PD.failed = 'no dock'; SELECTED_PROJECT = null; body.open = false; rememberConv({ po: 'p1' }); calls = []; swShowNeeds();
log.poFailed = calls; PD.failed = '';
// Nothing remembered, or garbage.
store.set(LAST_CONV_KEY, '{nope'); log.garbage = lastConv();
// #306: the list hidden (a computer's default): the wordmark and #needs open the Inbox.
LIST_SHOWN = false;
reset(); SELECTED_PROJECT = 'p1'; goHome();
log.homeHidden = { calls, focused, project: SELECTED_PROJECT };
reset(); SELECTED_PROJECT = 'p1'; swShowNeeds();
log.needsHidden = { calls, focused };
reset(); PHONE = true; goHome();
log.homeHiddenPhone = calls;   // (#307: no PO row, no conversation: the list)
PHONE = false; LIST_SHOWN = true;
console.log(JSON.stringify(log));
"""


@unittest.skipUnless(NODE, "node is not installed")
class NeedsYouEntryPoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        heads = ("function goHome(", "function swFocusNeeds(", "function swShowNeeds(", "function lastConv(",
                 "function rememberConv(", "function openConv(", "function openPoConv(", "function openDefaultConv(")
        src = "\n".join([re.search(r"^const LAST_CONV_KEY = .*$", INDEX, re.M).group(0)] + [fn(INDEX, h) for h in heads])
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "needs_entry.cjs"
            script.write_text(JS % src, encoding="utf-8")
            proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        if proc.returncode:
            raise AssertionError(proc.stderr)
        cls.r = json.loads(proc.stdout)

    def test_the_wordmark_on_a_desktop_empties_the_middle_and_shows_needs_you(self):
        h = self.r["homeDesk"]
        self.assertEqual(h["calls"][:2], ["midLeave", "renderRows"])
        self.assertEqual((h["project"], h["cards"]), (None, False))
        self.assertEqual(h["focused"], "needs-head")
        self.assertEqual(h["tab"], "-1", "a head takes the focus without joining the Tab order")
        self.assertEqual(h["scrolled"], {"block": "start"})

    def test_on_a_phone_every_way_lands_where_307_says(self):
        # #307 (45838b8): a phone's home is a conversation; the Inbox, the task
        # list and the switcher are panes over it. The wordmark closes the pane.
        self.assertEqual(self.r["homePhone"], {"calls": ["midLeave", "phOpenHome", "renderRows"], "focused": None,
                                               "project": None, "cards": True, "pane": "", "from": ""},
                         "no PO and no conversation: the list")
        self.assertEqual(self.r["homePhonePo"], {"calls": ["midLeave", "renderRows"], "project": "p1", "cards": False},
                         "the project's PO conversation")
        self.assertEqual(self.r["homePhoneConv"], {"calls": ["midLeave", "phOpenHome"], "cards": False},
                         "else the last conversation")
        # What waits (#needs, Show all, a page saved on the old Needs you page) is the Inbox pane, over what shows.
        self.assertEqual(self.r["needsPhone"], {"calls": [], "project": "p1", "cards": True, "focused": None, "pane": "inbox"})

    def test_a_desktop_keeps_what_it_shows(self):
        n = self.r["needsKeeps"]
        self.assertEqual(n["focused"], "needs-head")
        self.assertFalse([c for c in n["calls"] if c.startswith(("openDetail", "project:", "click:", "midLeave"))])

    def test_an_empty_middle_opens_the_last_conversation_else_the_first_needs_you(self):
        self.assertEqual(self.r["saves"], 1, "written only when it changes")
        self.assertIn("openDetail:s1", self.r["needsLast"]["calls"])
        self.assertEqual(self.r["needsLast"]["focused"], "needs-head")
        self.assertIn("click:needs-row", self.r["needsFirst"]["calls"], "its task gone: the first Needs you entry")
        self.assertEqual(self.r["needsPo"][:2], ["project:p1", "reveal:po-chat"])
        self.assertIn("click:needs-row", self.r["poGone"], "a project with no PO any more")
        self.assertEqual(self.r["garbage"], {})

    def test_a_filter_never_hides_what_needs_you(self):
        # #135 review 1: the bell showed every project's.
        self.assertEqual((self.r["filterHides"]["project"], self.r["filterHides"]["shown"]), ("", None),
                         "a project chosen that hides an entry: All projects")
        self.assertEqual(self.r["filterHides"]["calls"][-1], "swRender")
        self.assertEqual((self.r["filterFits"]["project"], self.r["filterFits"]["shown"]), ("p1", "frozen"),
                         "one that hides nothing stays")
        # #307: a phone's way there is its Inbox pane, which the list's filter does not narrow.
        self.assertEqual(self.r["filterPhone"], {"pane": "inbox", "calls": []}, "a phone: the Inbox pane")

    def test_with_the_list_hidden_home_is_the_inbox(self):
        # #306: a computer's list is hidden by default.
        h = self.r["homeHidden"]
        self.assertEqual(h["calls"], ["midLeave", "renderRows", "inbox"])
        self.assertEqual((h["focused"], h["project"]), (None, None))
        self.assertEqual(self.r["needsHidden"], {"calls": ["inbox"], "focused": None})
        self.assertEqual(self.r["homeHiddenPhone"], ["midLeave", "phOpenHome", "renderRows"], "a phone: its list")

    def test_a_po_where_the_dock_failed_opens_in_its_drawer(self):
        self.assertIn("drawer:p1", self.r["poFailed"])
        self.assertNotIn("project:p1", self.r["poFailed"])

    def test_by_project_the_first_row_that_needs_you(self):
        b = self.r["byProject"]
        self.assertEqual(b["focused"], "needs-row")
        self.assertIsNone(b.get("tab"), "a row is focusable already")
        self.assertEqual(b["scrolled"], {"block": "start"})

    def test_every_former_entry_point_is_wired(self):
        home = INDEX[INDEX.index("document.getElementById('bar-home').addEventListener('click'"):]
        self.assertIn("e.preventDefault(); goHome();", home[:400], "the wordmark")
        hc = INDEX[INDEX.index("window.addEventListener('hashchange'"):]
        self.assertIn("if (location.hash !== '#needs') return;", hc[:300], "#needs while the page is open")
        self.assertIn("swShowNeeds();", hc[:300])
        # #308 (107ccf5) skips the restore for its deep links too; the projects are read first.
        boot = INDEX[INDEX.index("const back = deepTask || deepRoom || deepTopic || deepInbox ? null : ensUpd.restore();"):]
        self.assertIn("if (back.sb === 'needsyou') { if (!PROJECTS) await refreshProjects(); swShowNeeds(); }", boot,
                      "a page saved on the old Needs you page")
        self.assertIn("} else if (location.hash === '#needs') {", boot, "#needs at load")
        # #307 (45838b8): a phone opens on its last conversation too, else a PO's; the
        # setup wizard (a733140) opens on none.
        self.assertRegex(boot, r"else if \(!deepTask && !wizardStatus\.show && window\.ensBootOpen !== false\) \{[\s\S]*?"
                               r"if \(!phoneNow\(\)\) openDefaultConv\(\);\n\s*else if \(!phOpenHome\(\)\)",
                         "a desktop opens on the last conversation, a phone on its home")
        # #322 (98e6727): remembered before the list's early return, the list hidden too.
        self.assertIn("if (!phone) rememberConv(swSelection());", fn(INDEX, "function swRender("))
        # Nothing left of the old ways in.
        for gone in ("SB_DEST", "needsYouHtml", "notifItemHtml", "openAttentionItem", "notif-btn", "notif-tray",
                     "po-pill", "poPillClick", "renderPoPill", "PROJ_GROUPBY", "notif-all"):
            self.assertNotIn(gone, INDEX, gone)


if __name__ == "__main__":
    unittest.main()

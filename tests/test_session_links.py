"""A link to a balloon lands on it in the chat page (session.html), and the
hub's write-out of a link is hidden from the balloon without hiding a person's
own words.

The page's landing and solo-transcript code runs in Node against a small
stand-in for the chat and the hub, and checks that:

* a link to a solo turn older than the turns drawn gets a window around it
  and lands, even though the link is found in the middle of the first render;
  scrolling down the window joins it to the latest (#247 review 4);
* the same for a turn of the session a PO was rotated from, and a rotated
  chat scrolled up goes on into the sessions before;
* a turn that does not exist says "not found" once the wider window is drawn;
* a redraw that replaces the landed balloon's node keeps it marked;
* stripRefBlocks removes exactly the hub's blocks.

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
ATTACH = (ROOT / "static" / "attach.js").read_text(encoding="utf-8").replace("\r\n", "\n")
NODE = shutil.which("node")


def js_function(name: str) -> str:
    m = re.search(rf"^(?:async )?function {name}\(", SRC, re.M)
    assert m, f"{name} not found in session.html"
    return SRC[m.start():SRC.index("\n}\n", m.start()) + 3]


# The reader of a message of numbered points (stripRefBlocks strips each item's blocks).
def items_block() -> str:
    return SRC[SRC.index("// ---- Numbered points: begin"):SRC.index("// ---- Numbered points: end")]


def js_const(name: str) -> str:
    m = re.search(rf"^const {name} = .*$", SRC, re.M)
    assert m, f"{name} not found in session.html"
    return m.group(0)


HARNESS = r"""
const out = { fetches: [], notes: [] };
const THREAD_MODE = false, URL_GOTO = '';
let GOTO = '', SOLO_WANT = null, LANDED = null, _landing = false, CHAT_DRAWN = false, SOLO_AGAIN = false, SOLO_FIRST_TRIES = 0;
let SOLO_TURN_COUNT = -1, SOLO_FETCHING = false, SOLO_SID = 's-new', SOLO_AGENT = 'claude', SOLO_ROT = null, SOLO_ROTS = [];
let SOLO_KEEP = 120, SOLO_BYTES = 96000, SOLO_MORE = false, SOLO_UP = false, SOLO_HELD = null;
const SOLO_OVERLAP = 4;
const soloTail = () => '&tail=' + SOLO_KEEP + '&bytes=' + SOLO_BYTES;
const soloUrl = (sid, q) => '/api/session/' + encodeURIComponent(sid) + '?full=1' + q;
const pollFetch = (url, opts) => fetch(url, opts);   // the page's fetch that gives up (#245)
let SOLO_MODE = true;
const roomHasOlder = () => false;
const PREV_TURNS_SHOWN = 60;
let SOLO_ABOVE = [], SOLO_WIN = null, SOLO_DOWN = null, DRAW_HELD = false;
const readingPlace = () => null, keepPlace = () => {};
let _cmtComposerOpen = false, selShown = () => false, STICK = false, LAST_ITEMS = [];
const FOLD = { open: new Set() };
let GROUP_OF_MID = new Map(), GAP_OF_MID = new Map(), GOTO_PART = '';
// These scenarios exercise ordinary links. The Inbox route has its own CDP test.
const ibxPart = () => false, barePart = p => String(p || '');
const landedMs = () => 2600;
function ibxUnmark() {}
// A retry of the transcript runs at once; the landed mark's fade never ends.
const setTimeout = (f, ms, ...a) => { if (f === renderSolo) setImmediate(() => f(...a)); return 0; };
const clearTimeout = () => {};
function showGotoNote(t) { if (t) out.notes.push(t); }
function gotoFail(mid, t) { showGotoNote(t); }   // and tells the dashboard (#394)
function gotoDone() {}
// A PO chat's Hide team activity off (#402, 546fb67): a folded row is opened, not the team shown.
let PO_TEAM = 'shown', TEAM_SHOWN_FOR = '';
// A page of its own, not in the dashboard's frame: no thread in place to leave or to be
// covered by (P417, #396: 963e63c); where the landed balloon sits is kept (#394, not under test).
const window = {}, landKeepSet = () => {};
let THR_ASKED = '';
function nearEnd() { return false; }
function showLatest() {}
function withHubRows(items) { return items; } const roomLatestTs = () => 0; let DRAWN_ROOM_TS = 0;
const ROOM_OBJ = null;
let nodes = new Map(), drawn = [];
function node(id) {
  if (!nodes.has(id)) {
    const s = new Set();
    nodes.set(id, { dataset: { mid: id }, offsetTop: 0, offsetHeight: 20, offsetWidth: 1, style: {},
                    classList: { add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c) } });
  }
  return nodes.get(id);
}
const box = { clientHeight: 400, scrollTop: 0,
              querySelectorAll: sel => sel === '.msg[data-mid]' ? drawn.map(node) : [] };
const $ = s => s === '#msgs' ? box : null;
function seenLink() {}
function renderBubbles(items) { LAST_ITEMS = items; drawn = items.filter(m => !m.divider).map(m => m.id); markLanded(); landPending(); }
const turns = n => Array.from({ length: n }, (_, i) => ({ role: i % 2 ? 'assistant' : 'user', text: 'turn ' + i }));
let TURNS = {};
let FAILS = [];   // {sid, skip, times}: after `skip` good fetches of sid, `times` fail
let _soloStatKey = '';
function fetch(url) {
  // The transcript's size and time never change: a poll never asks for it again.
  if (url.endsWith('?stat=1')) return Promise.resolve({ json: () => Promise.resolve({ size: 1000, mtime: 1 }) });
  out.fetches.push(url);
  const sid = decodeURIComponent(url.split('/api/session/')[1].split('?')[0]);
  const f = FAILS.find(x => x.sid === sid);
  if (f && f.skip) f.skip--;
  else if (f && f.times > 0) { f.times--; return Promise.reject(new Error('network')); }
  // As the hub answers: the turns after those held (&after=), or the last ones (&tail=).
  const all = TURNS[sid] || [], arg = k => { const m = url.match(new RegExp('[?&]' + k + '=([0-9]+)')); return m ? +m[1] : -1; };
  const after = arg('after'), tail = arg('tail'), upto = arg('upto'), around = arg('around'), from = arg('from'), to = arg('to');
  let body = { turns: all };
  // A link's window (&around=, its balloon with 20 before and 40 after) and the pages below it (&from=), up to &to=.
  if (around >= 0) {
    const s = Math.max(0, around - 20), e = Math.max(Math.min(all.length, around + 41, to >= 0 ? to : Infinity), around + 1);
    body = around >= all.length ? { turns: [], total: all.length, missing: true }
      : { turns: all.slice(s, e), total: all.length, end: e, base: { n: s, q: 0, qb: 0, cut: s } };
  } else if (from >= 0) {
    const e = Math.min(all.length, from + arg('n'), to >= 0 ? to : Infinity);
    body = { turns: all.slice(from, e), total: all.length, from, end: e };
  } else if (after >= 0 && after <= all.length) body = { turns: all.slice(after), total: all.length, after };
  else if (upto >= 0 && upto <= all.length) {
    const cut = Math.max(0, upto - tail);
    body = { turns: all.slice(cut, upto), total: all.length, upto, base: { n: cut, q: 0, qb: 0, cut } };
  } else if (tail > 0 && tail < all.length) body = { turns: all.slice(-tail), total: all.length, base: { n: all.length - tail, q: 0, qb: 0, cut: all.length - tail } };
  return Promise.resolve({ json: () => Promise.resolve(body) });
}
const settle = async () => { for (let i = 0; i < 80; i++) await new Promise(r => setImmediate(r)); };
"""

SCENARIOS = {
    "current": r"""
TURNS = { 's-new': turns(300) };
GOTO = 's-new:5';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
    "rotated": r"""
TURNS = { 's-new': turns(4), 's-old': turns(200) };
SOLO_ROT = { toSessionId: 's-new', fromSessionId: 's-old', n: 1 }; SOLO_ROTS = [SOLO_ROT];
GOTO = 's-old:3';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
    "two-rotations": r"""
TURNS = { 's-new': turns(4), 's-mid': turns(200), 's-old': turns(200) };
SOLO_ROTS = [{ toSessionId: 's-mid', fromSessionId: 's-old', n: 1 },
             { toSessionId: 's-new', fromSessionId: 's-mid', n: 2 }];
SOLO_ROT = SOLO_ROTS[1];
GOTO = 's-old:3';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
    "missing": r"""
TURNS = { 's-new': turns(300) };
GOTO = 's-new:999';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
    "fails-once": r"""
TURNS = { 's-new': turns(300) };
FAILS = [{ sid: 's-new', skip: 1, times: 1 }];
GOTO = 's-new:5';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
    "fails-always": r"""
TURNS = { 's-new': turns(300) };
FAILS = [{ sid: 's-new', skip: 1, times: 99 }];
GOTO = 's-new:5';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
    "first-fails-once": r"""
TURNS = { 's-new': turns(300) };
FAILS = [{ sid: 's-new', skip: 0, times: 1 }];
GOTO = 's-new:5';
checkSolo().then(() => checkSolo());
""",
    "first-fails-always": r"""
TURNS = { 's-new': turns(300) };
FAILS = [{ sid: 's-new', skip: 0, times: 99 }];
GOTO = 's-new:5';
checkSolo().then(() => checkSolo());
""",
    "grows-and-scrolls": r"""
TURNS = { 's-new': turns(300) };
(async () => {
  await renderSolo(SOLO_SID, SOLO_AGENT, true);
  out.first = [drawn.length, drawn[0]];
  TURNS['s-new'].push(...turns(305).slice(300));
  await renderSolo(SOLO_SID, SOLO_AGENT, true);
  out.grown = [drawn.length, drawn[0], drawn[drawn.length - 1]];
  await soloLoadUp();
  out.up = [drawn.length, drawn[0], drawn[drawn.length - 1], SOLO_MORE];
  console.log(JSON.stringify(out));
})();
""",
    "window-down": r"""
TURNS = { 's-new': turns(300) };
GOTO = 's-new:5';
(async () => {
  await renderSolo(SOLO_SID, SOLO_AGENT, true);
  await settle();
  out.win = [drawn.length, drawn[0], drawn[drawn.length - 1], LANDED && LANDED.mid];
  for (let i = 0; i < 20 && SOLO_WIN; i++) await soloLoadDown();
  out.joined = [drawn.length, drawn[0], drawn[drawn.length - 1], !!SOLO_WIN, SOLO_MORE, soloCut(SOLO_HELD)];
  out.contiguous = drawn.every((id, i) => +id.split(':')[1] === i);
  console.log(JSON.stringify(out));
})();
""",
    "rotated-scroll-up": r"""
TURNS = { 's-new': turns(4), 's-mid': turns(100), 's-old': turns(100) };
SOLO_ROTS = [{ toSessionId: 's-mid', fromSessionId: 's-old', n: 1 },
             { toSessionId: 's-new', fromSessionId: 's-mid', n: 2 }];
SOLO_ROT = SOLO_ROTS[1];
(async () => {
  await renderSolo(SOLO_SID, SOLO_AGENT, true);
  out.steps = [[drawn.length, drawn[0], SOLO_MORE]];
  for (let i = 0; i < 10 && SOLO_MORE; i++) { await soloLoadUp(); out.steps.push([drawn.length, drawn[0], SOLO_MORE]); }
  out.lines = LAST_ITEMS.filter(m => m.divider).map(m => m.id);
  console.log(JSON.stringify(out));
})();
""",
    "window-across": r"""
TURNS = { 's-new': turns(4), 's-mid': turns(200), 's-old': turns(200) };
SOLO_ROTS = [{ toSessionId: 's-mid', fromSessionId: 's-old', n: 1 },
             { toSessionId: 's-new', fromSessionId: 's-mid', n: 2 }];
SOLO_ROT = SOLO_ROTS[1];
GOTO = 's-old:150';
(async () => {
  await renderSolo(SOLO_SID, SOLO_AGENT, true);
  await settle();
  out.win = [drawn.length, drawn[0], drawn[drawn.length - 1], LANDED && LANDED.mid];
  for (let i = 0; i < 20 && SOLO_WIN; i++) await soloLoadDown();
  out.joined = [drawn.length, drawn[0], drawn[drawn.length - 1], !!SOLO_WIN, SOLO_MORE];
  out.lines = LAST_ITEMS.filter(m => m.divider).map(m => m.id);
  console.log(JSON.stringify(out));
})();
""",
    "prev-fails": r"""
TURNS = { 's-new': turns(4), 's-old': turns(200) };
FAILS = [{ sid: 's-old', skip: 0, times: 99 }];
SOLO_ROT = { toSessionId: 's-new', fromSessionId: 's-old', n: 1 }; SOLO_ROTS = [SOLO_ROT];
GOTO = 's-old:3';
renderSolo(SOLO_SID, SOLO_AGENT, true);
""",
}

TAIL = r"""
(async () => {
  await settle();
  out.drawn = drawn.length;
  out.first = drawn[0];
  out.goto = GOTO;
  out.landed = LANDED && LANDED.mid;
  out.marked = drawn.filter(id => node(id).classList.contains('landed'));
  // A redraw that puts new nodes in place (a chip resolved) keeps the mark.
  LANDED && (LANDED.at -= 500);
  nodes = new Map();
  renderBubbles(LAST_ITEMS);
  out.remarked = drawn.filter(id => node(id).classList.contains('landed'));
  out.delay = out.remarked.length ? node(out.remarked[0]).style.animationDelay : '';
  console.log(JSON.stringify(out));
})();
"""


OWN_END = ("grows-and-scrolls", "window-down", "rotated-scroll-up", "window-across")


def run_scenario(name: str) -> dict:
    code = "\n".join([HARNESS, ATTACH, items_block(), js_const("REF_BLOCK_RE"), js_const("TASK_BLOCK_RE")] + [js_function(n) for n in (
        "stripRefBlocks", "soloItems", "soloPrevSeg", "soloDrawnSeg", "segsItems", "soloJoin", "soloHolds",
        "soloOpenWin", "soloLoadDown", "soloOwns", "soloWantFailed", "checkSolo", "soloTop",
        "renderSolo", "soloLoadUp", "openGroupOf", "partOf", "unwrapMarks", "landPending", "markLanded",
        "poTeamOn", "poTeamHidden", "landOverThread", "landCovered")]
        + [js_const(n) for n in ("SOLO_ZERO", "soloRotFrom", "soloRotTo", "soloCut")]
        + [SCENARIOS[name], "" if name in OWN_END else TAIL])
    res = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


@unittest.skipUnless(NODE, "node is not installed")
class LandOnALinkedBalloon(unittest.TestCase):
    def test_an_older_turn_than_those_drawn_gets_a_window_and_lands(self):
        out = run_scenario("current")
        self.assertEqual(out["notes"], [])
        self.assertEqual(out["landed"], "s-new:5")
        self.assertEqual(out["marked"], ["s-new:5"])
        self.assertEqual((out["drawn"], out["first"]), (46, "s-new:0"), "its balloon and 40 after, not all 300")
        self.assertEqual(out["fetches"], ["/api/session/s-new?full=1&tail=120&bytes=96000",
                                          "/api/session/s-new?full=1&tail=120&bytes=96000&after=296",
                                          "/api/session/s-new?full=1&around=5&to=180&bytes=96000"])

    def test_scrolling_down_a_window_joins_it_to_the_latest(self):
        out = run_scenario("window-down")
        self.assertEqual(out["win"], [46, "s-new:0", "s-new:45", "s-new:5"])
        self.assertEqual(out["joined"], [300, "s-new:0", "s-new:299", False, False, 0])
        self.assertTrue(out["contiguous"], "nothing missing or twice where they met")
        self.assertIn("/api/session/s-new?full=1&from=46&n=100&to=180&bytes=96000", out["fetches"])

    def test_a_rotated_chat_scrolls_up_into_the_sessions_before(self):
        # Review 4: the session before shows its last 60, then its pages above,
        # then the one before that, to the first turn of all.
        out = run_scenario("rotated-scroll-up")
        self.assertEqual(out["steps"], [[64, "s-mid:40", True], [104, "s-mid:0", True], [164, "s-old:40", True],
                                        [204, "s-old:0", False]])
        self.assertEqual(out["lines"], ["rot1", "rot2"])

    def test_a_window_scrolls_down_across_sessions_to_the_latest(self):
        out = run_scenario("window-across")
        self.assertEqual(out["win"], [61, "s-old:130", "s-old:190", "s-old:150"])
        self.assertEqual(out["joined"], [274, "s-old:130", "s-new:3", False, True])
        self.assertEqual(out["lines"], ["rot1", "rot2"])

    def test_a_poll_asks_for_the_new_turns_and_a_scroll_up_for_the_page_above(self):
        # #247: the last 120 first; a poll the turns after those held (the
        # last 4 again); the page above them as the reader scrolls up. The
        # balloons are those of the whole transcript, numbered as it is.
        out = run_scenario("grows-and-scrolls")
        self.assertEqual(out["first"], [120, "s-new:180"])
        self.assertEqual(out["grown"], [125, "s-new:180", "s-new:304"])
        self.assertEqual(out["up"], [305, "s-new:0", "s-new:304", False])
        self.assertEqual(out["fetches"], ["/api/session/s-new?full=1&tail=120&bytes=96000",
                                          "/api/session/s-new?full=1&tail=120&bytes=96000&after=296",
                                          "/api/session/s-new?full=1&tail=200&bytes=96000&upto=180",
                                          "/api/session/s-new?full=1&tail=120&bytes=96000&after=301"])

    def test_an_older_turn_of_the_rotated_session_lands(self):
        out = run_scenario("rotated")
        self.assertEqual(out["notes"], [])
        self.assertEqual(out["marked"], ["s-old:3"])

    def test_a_turn_from_two_rotations_ago_lands(self):
        out = run_scenario("two-rotations")
        self.assertEqual(out["notes"], [])
        self.assertEqual(out["marked"], ["s-old:3"])
        self.assertEqual(out["first"], "s-old:0", "its window: from 20 before it")

    def test_a_failed_fetch_of_the_wider_window_is_tried_again(self):
        out = run_scenario("fails-once")
        self.assertEqual(out["notes"], [])
        self.assertEqual(out["marked"], ["s-new:5"])
        self.assertEqual(len(out["fetches"]), 4, out["fetches"])   # the first read, the window twice, a poll

    def test_a_window_that_never_loads_says_so_and_stops(self):
        for name in ("fails-always", "prev-fails"):
            out = run_scenario(name)
            self.assertEqual(out["notes"], ["The linked message could not be loaded. Reload the page to try again."], name)
            self.assertEqual(out["goto"], "", name)
            self.assertIsNone(out["landed"], name)
            self.assertLessEqual(len(out["fetches"]), 8, (name, out["fetches"]))

    def test_a_chat_whose_first_load_fails_is_loaded_again_for_its_link(self):
        # The chat is opened through the stat poll, twice, with an unchanged
        # transcript: only the page's own retry fetches it again.
        out = run_scenario("first-fails-once")
        self.assertEqual(out["notes"], [])
        self.assertEqual(out["marked"], ["s-new:5"])
        out = run_scenario("first-fails-always")
        self.assertEqual(out["notes"], ["The linked message could not be loaded. Reload the page to try again."])
        self.assertEqual(out["goto"], "")
        self.assertEqual(len(out["fetches"]), 3, out["fetches"])

    def test_a_turn_that_is_not_there_is_not_found_after_widening(self):
        out = run_scenario("missing")
        self.assertEqual(out["notes"], ["The linked message was not found in this conversation."])
        self.assertEqual(out["goto"], "")
        self.assertIsNone(out["landed"])

    def test_a_redraw_keeps_the_landed_mark_where_the_fade_is(self):
        out = run_scenario("current")
        self.assertEqual(out["remarked"], ["s-new:5"])
        self.assertRegex(out["delay"], r"^-\d+ms$")


@unittest.skipUnless(NODE, "node is not installed")
class HideTheHubsWriteOut(unittest.TestCase):
    def strip(self, texts):
        code = "\n".join([ATTACH, items_block(), js_const("REF_BLOCK_RE"), js_const("TASK_BLOCK_RE"), js_function("stripRefBlocks"),
                          f"console.log(JSON.stringify({json.dumps(texts)}.map(stripRefBlocks)));"])
        res = subprocess.run([NODE, "-"], input=code, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_the_blocks_go_and_a_persons_own_lines_stay(self):
        url = "http://hub-host:8765/session?room=room-1a2b3c4d&msg=0123456789ab"
        gone = "http://h/session?room=room-deadbeef&msg=ffffffffffff"
        written = (f"see {url} and {gone}\n\n[ref {url}] from claude in \"Docs\" at 2026-09-14 10:00:\n"
                   f"> Merged.\n> \n> Tests pass.\n\n[ref {gone}] not found: no message ffffffffffff in room-deadbeef on this hub")
        own = [f"My own note\n\n[ref {url}] this is ordinary text\n> keep this",
               f"My own note\n\n[ref {url}] from claude in \"Docs\" at 2026-09-14 10:00:\n> keep this"]
        self.assertEqual(self.strip([written] + own), [f"see {url} and {gone}"] + own)


if __name__ == "__main__":
    unittest.main()

"""Point-link routing and the landing cue's restart and reduced-motion CSS in
session.html.

* a click on a balloon link — a point's "your message ↑" / "answer ↓" chip
  (pt-link) as much as a ref-chip, sup-link or ask-link — lands in this room
  through gotoMsg, asks the host to open another room's link when embedded in
  an iframe, and falls back to a plain navigation on its own; a modifier key
  or a non-primary button leaves it as an ordinary link;
* landing on the same balloon twice in a row (no redraw in between) restarts
  the cue: the class comes off and is re-added after a reflow, not just left
  on, so the CSS animation actually replays;
* the .msg.landed rule and its prefers-reduced-motion override use only the
  existing --selected-bg / --accent design tokens, never a hard-coded colour,
  and reduced motion sets a static look with no @keyframes animation.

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
NODE = shutil.which("node")


def js_function(name: str) -> str:
    m = re.search(rf"^(?:async )?function {name}\(", SRC, re.M)
    assert m, f"{name} not found in session.html"
    return SRC[m.start():SRC.index("\n}\n", m.start()) + 3]


def run_node(script: str) -> dict:
    res = subprocess.run([NODE, "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


@unittest.skipUnless(NODE, "node is not installed")
class PointLinkRouting(unittest.TestCase):
    """refClickHandler is the one delegated click handler behind ref-chip,
    sup-link, cu-link, ask-link and pt-link — the point summary's "your
    message ↑" / "answer ↓" links and the ↑/↓ chips under a balloon."""

    PREAMBLE = r"""
let ROOM = 'room-current';
const out = { prevented: false, goto: null, posted: null };
function gotoMsg(mid) { out.goto = mid; }
let location = { origin: 'http://hub:8765', href: '' };
let window = {};
window.parent = window;   // top-level by default; a scenario may override
"""

    def run_click(self, scenario: str) -> dict:
        script = "\n".join([self.PREAMBLE, js_function("refClickHandler"), scenario,
                             "out.href = location.href; console.log(JSON.stringify(out));"])
        return run_node(script)

    def test_a_same_room_link_lands_without_leaving_the_page(self):
        out = self.run_click(r"""
const a = { dataset: { refMsg: 'P3-answer' }, href: 'https://hub/session?room=room-current&msg=P3-answer' };
const ev = { target: { closest: () => a }, button: 0, preventDefault: () => { out.prevented = true; } };
refClickHandler(ev);
""")
        self.assertTrue(out["prevented"])
        self.assertEqual(out["goto"], "P3-answer")
        self.assertIsNone(out["posted"])
        self.assertEqual(out["href"], "")

    def test_the_question_chip_and_the_answer_chip_route_the_same_way(self):
        # "answer ↓" (on the question) and "your message ↑" (on the answer)
        # are the same pt-link machinery in both directions: only the mid
        # decides where it lands, not which chip it came from.
        for mid in ("P3-question", "P3-answer"):
            out = self.run_click(f"""
const a = {{ dataset: {{ refMsg: '{mid}' }}, href: 'https://hub/session?room=room-current&msg={mid}' }};
const ev = {{ target: {{ closest: () => a }}, button: 0, preventDefault: () => {{ out.prevented = true; }} }};
refClickHandler(ev);
""")
            self.assertEqual(out["goto"], mid)

    def test_a_cross_room_link_inside_an_iframe_asks_the_host_to_open_it(self):
        out = self.run_click(r"""
const host = { postMessage: (msg, origin) => { out.posted = { msg, origin }; },
               location: { origin: 'http://hub:8765' } };
window.parent = host;
const a = { dataset: { refRoom: 'room-other', refMsg: 'm9' }, href: 'https://hub/session?room=room-other&msg=m9' };
const ev = { target: { closest: () => a }, button: 0, preventDefault: () => { out.prevented = true; } };
refClickHandler(ev);
""")
        self.assertIsNone(out["goto"])
        self.assertEqual(out["posted"], {"msg": {"type": "open-msg", "roomId": "room-other", "msg": "m9"},
                                          "origin": "http://hub:8765"})

    def test_a_cross_room_link_on_its_own_page_navigates_there(self):
        out = self.run_click(r"""
const a = { dataset: { refRoom: 'room-other', refMsg: 'm9' }, href: 'https://hub/session?room=room-other&msg=m9' };
const ev = { target: { closest: () => a }, button: 0, preventDefault: () => { out.prevented = true; } };
refClickHandler(ev);
""")
        self.assertIsNone(out["goto"])
        self.assertIsNone(out["posted"])
        self.assertEqual(out["href"], "https://hub/session?room=room-other&msg=m9")

    def test_a_modifier_key_or_a_secondary_button_is_left_as_an_ordinary_link(self):
        for extra in ("button: 1", "ctrlKey: true", "metaKey: true", "shiftKey: true", "altKey: true"):
            out = self.run_click(f"""
const a = {{ dataset: {{ refMsg: 'm1' }}, href: 'https://hub/session?room=room-current&msg=m1' }};
const ev = {{ target: {{ closest: () => a }}, button: 0, {extra}, preventDefault: () => {{ out.prevented = true; }} }};
refClickHandler(ev);
""")
            self.assertFalse(out["prevented"], extra)
            self.assertIsNone(out["goto"], extra)
            self.assertIsNone(out["posted"], extra)


@unittest.skipUnless(NODE, "node is not installed")
class LandingCueRestarts(unittest.TestCase):
    def test_navigating_to_the_same_balloon_again_restarts_the_cue(self):
        script = r"""
let GOTO = '', LANDED = null, _landing = false, CHAT_DRAWN = true, LAST_ITEMS = [];
let _cmtComposerOpen = false, selShown = () => false, STICK = false;
const FOLD = { open: new Set() };
let GROUP_OF_MID = new Map(), GAP_OF_MID = new Map(), GOTO_PART = '';
// This harness exercises an ordinary link; Inbox landings are tested in Chrome.
const ibxPart = () => false, barePart = p => String(p || '');
const landedMs = () => 2600;
function ibxUnmark() {}
// A chat, not a thread (0380333: a thread opens its work log for a link into it).
const THREAD_MODE = false;
// A PO chat's Hide team activity off (#402, 546fb67): a folded row is opened, not the team shown.
let PO_TEAM = 'shown', TEAM_SHOWN_FOR = '';
""" + js_function("poTeamOn") + js_function("poTeamHidden") + r"""
// A page of its own, not in the dashboard's frame: no thread in place to leave or
// to be covered by (P417, #396: 963e63c). The dashboard told how the link went
// (#394, 182ac3b): no host here; where the balloon sits on screen is kept (not under test).
const window = {}, STEP_ASKED = new Map(), embedHost = () => null, landKeepSet = () => {};
let THR_ASKED = '';
""" + "\n".join(js_function(n) for n in ("landOverThread", "landCovered", "gotoFail")) + r"""
const setTimeout = () => 0;
const clearTimeout = () => {};
function showGotoNote() {}
function nearEnd() { return false; }
function showLatest() {}
const drawn = ['m1'];
const ops = [];
let nodes = new Map();
function node(id) {
  if (!nodes.has(id)) {
    nodes.set(id, { dataset: { mid: id }, offsetTop: 0, offsetHeight: 20, offsetWidth: 1, style: {},
                    classList: { add: c => ops.push(['add', c]), remove: c => ops.push(['remove', c]),
                                 contains: c => ops.filter(o => o[1] === c).slice(-1)[0]?.[0] === 'add' } });
  }
  return nodes.get(id);
}
const box = { clientHeight: 400, scrollTop: 0,
              querySelectorAll: sel => sel === '.msg[data-mid]' ? drawn.map(node) : [] };
const $ = s => s === '#msgs' ? box : null;
function seenLink() {}
""" + "\n".join([js_function(n) for n in ("openGroupOf", "partOf", "unwrapMarks", "landPending", "markLanded")]) + r"""
const out = {};
GOTO = 'm1';
landPending();
out.afterFirst = node('m1').classList.contains('landed');
GOTO = 'm1';   // the same link, clicked again
landPending();
out.afterSecond = node('m1').classList.contains('landed');
out.landedAdds = ops.filter(o => o[0] === 'add' && o[1] === 'landed').length;
out.landedRemoves = ops.filter(o => o[0] === 'remove' && o[1] === 'landed').length;
console.log(JSON.stringify(out));
"""
        out = run_node(script)
        self.assertTrue(out["afterFirst"])
        self.assertTrue(out["afterSecond"])
        # Two landings: each one removes the class (so a fresh reflow can
        # replay the CSS animation) before adding it back, not just a single
        # add left in place across both visits.
        self.assertEqual(out["landedAdds"], 2)
        self.assertEqual(out["landedRemoves"], 2)


class LandedCueCss(unittest.TestCase):
    """No Node needed: this checks the stylesheet text itself."""

    def block(self) -> str:
        start = SRC.index("/* Landed on from a link:")
        end = SRC.index("/* A link to another balloon,")
        return SRC[start:end]

    def test_the_cue_uses_only_existing_design_tokens(self):
        block = self.block()
        self.assertNotRegex(block, r"#[0-9a-fA-F]{3,8}\b", "a hard-coded colour crept into the landing cue")
        self.assertIn("var(--selected-bg)", block)
        self.assertIn("var(--accent)", block)

    def test_reduced_motion_is_static_with_no_keyframe_animation(self):
        block = self.block()
        i = block.index("@media (prefers-reduced-motion: reduce)")
        reduced = block[i:]
        self.assertIn("animation:none", reduced)
        self.assertIn("var(--selected-bg)", reduced)
        self.assertIn("var(--accent)", reduced)
        self.assertNotIn("@keyframes", reduced)

    def test_the_animated_rule_still_targets_the_whole_balloon(self):
        block = self.block()
        # ED-146: the same rule marks a passage inside the balloon (a "Re P12:" paragraph).
        self.assertIn(".msg.landed, .msg .landed { animation:landed", block)
        self.assertIn("@keyframes landed", block)


class RoomMessageNotDrawn(unittest.TestCase):
    """#265: a link to a room message the channel does not draw (one filed
    as the CEO's that no transcript holds: a script posted it) said so; it
    opened an empty thread. Only a transcript's balloon ("<session>:<n>")
    is in a thread."""

    def test_a_room_message_gets_the_note_not_a_thread(self):
        body = js_function("landPending")
        branch = body[body.index("Not drawn in the channel after all"):]
        branch = branch[:branch.index("return;\n    }") + 6]
        guard = branch.index("if (!String(mid).includes(':'))")
        # #394: the note goes up and the dashboard is told the link failed (gotoFail).
        self.assertIn("gotoFail(mid, 'The linked message is not shown in this chat.')", branch[guard:])
        self.assertLess(guard, branch.index("openThread('', mid, passage)"))

    @unittest.skipUnless(NODE, "node is not installed")
    def test_a_poll_that_replaced_the_answer_does_not_open_a_thread(self):
        # The after-run (P894): the channel's answer said "room", a later poll
        # without uptoAt replaced it, and the page took that for an older hub.
        def run(target: str, view: str) -> dict:
            return run_node("\n".join([
                f"let GOTO = {json.dumps(target)}, GOTO_PART = '';",
                "const out = { thread: null, note: null };",
                "function openThread(t, m) { out.thread = m; }",
                "function showGotoNote(s) { out.note = s; }",
                # A chat, unfiltered (#304, 24b6405: a filter hiding it shows the whole chat
                # first); the dashboard is told how the link went (#394's gotoFail/gotoDone).
                "const THREAD_MODE = false, chatFiltered = () => false;",
                "const STEP_ASKED = new Map(), embedHost = () => null;",
                js_function("gotoFail"),   # and gotoDone after it, which tells no host here
                js_function("thrNotShown"),
                f"thrNotShown({view});",
                "console.log(JSON.stringify(out));"]))
        for view in ("{}", "{ uptoAt: 'room' }", "null"):
            out = run("8bc0df64c4cd", view)
            self.assertIsNone(out["thread"], view)
            self.assertEqual(out["note"], "The linked message is not shown in this chat.", view)
        self.assertEqual(run("sess-1:12", "{}")["thread"], "sess-1:12", "a transcript's balloon still opens its thread")
        self.assertEqual(run("sess-1:12", "{ uptoAt: 'balloon' }")["thread"], "sess-1:12")
        for target in ("sess-1:12", "8bc0df64c4cd"):
            self.assertEqual(run(target, "{ uptoAt: '' }")["note"], "The linked message was not found in this conversation.")


if __name__ == "__main__":
    unittest.main()

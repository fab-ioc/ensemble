"""What a task does now and next (ED-507, P552): the line under a task's header,
on its board card and in the Projects panel, in every state, on a computer and
on a phone. The rows are given to the page; the page draws them. Set
NOW_LINE_SHOTS to a folder to keep a picture of each state. Skipped without
Node or Chrome."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import chatroom
import dashboard
import ensemble_tools
from tests import live_browser, test_tool_strip
from tests.test_middle import CHROME, NODE

READY = "typeof PD === 'object' && !!PD.dock && document.body.classList.contains('po-dock') && ALL_ROWS.length > 2"
HEAD = "document.querySelector('#detail-panel .dp-summary-phone')"
PLAN = ["Search by any part of the name", "Test it with accents and plurals", "Ask for the review"]


def states(now: float) -> dict:
    """name: (the row's fields, the attention item, what the chip says,
    what the line says, what the card says)."""
    live = {"isLive": True, "status": "busy", "runSince": now - 1500, "attention": None, "waitingOnPo": None,
            "doing": None, "stoppedAt": None, "lastAgent": "The search finds an ingredient.", "newsAt": now - 5000,
            "brief": {}}
    idle = {**live, "status": "idle", "runSince": now - 540}
    note = {"now": "Testing the search with accents", "next": "Ask for the review", "stepAt": now - 120, "at": now - 120}
    ask = {"state": "waiting_for_you", "reason": "It asked a question", "quote": "Should search ignore letter case?",
           "since": now - 720, "askId": "m1", "askKind": "question"}
    return {
        "note": ({**live, "brief": {"state": {**note, "plan": PLAN}}}, None,
                 "working since ", "Now Testing the search with accents|Next Ask for the review|2 min ago",
                 "Now: Testing the search with accents"),
        "old-note": ({**live, "runSince": now - 4000, "brief": {"state": {**note, "stepAt": now - 2880}}}, None,
                     "working since ", "Now Testing the search with accents|Next Ask for the review|48 min ago?",
                     "Now: Testing the search with accents"),
        "todo": ({**live, "doing": {"todo": {"now": "Write the tests", "next": "Ask for the review", "at": now - 95}}}, None,
                 "working since ", "Now Write the tests (from its to-do list)|Next Ask for the review|1 min ago",
                 "Now: Write the tests"),
        "step": ({**live, "doing": {"step": {"words": "edited a file", "at": now - 20}}}, None,
                 "working since ", "Now Last step: edited a file (no note yet)|Next not written yet|20 s ago",
                 "Last step: edited a file"),
        "nothing": (live, None, "working since ", "Now no note yet|Next not written yet|", "Now: no note yet"),
        "you": ({**idle, "brief": {"state": {**note, "next": "Write the tests"}}}, ask,
                "waiting on you since ",
                "Waiting for your answer: Should search ignore letter case?Answer|Next Write the tests|12 min ago",
                "Should search ignore letter case?"),
        "po": ({**idle, "waitingOnPo": {"since": now - 720, "kind": "question", "line": "Which list comes first?", "agent": "claude"},
                "brief": {"state": {**note, "next": "Write the tests"}}}, None,
               "waiting on the PO since ", "Waiting for the PO: Which list comes first?|Next Write the tests|12 min ago",
               "Waiting for the PO: Which list comes first?"),
        "idle": ({**idle, "brief": {"state": {"done": "Tests written, all pass", "next": "Ask for the review",
                                             "stepAt": now - 540, "at": now - 540}}}, None,
                 "idle since ", "Last Tests written, all pass|Next Ask for the review|9 min ago", "Last: Tests written, all pass"),
        "stopped": ({**idle, "isLive": False, "stoppedAt": now - 1320,
                     "brief": {"state": {"done": "Tests written, all pass", "stepAt": now - 1320, "at": now - 1320}}}, None,
                    "stopped ", "Last Tests written, all pass. A reply resumes it||22 min ago", "Last: Tests written, all pass"),
        "finished": ({**idle, "isLive": False, "stoppedAt": now - 3600,
                      "brief": {"report": {"kind": "completed", "at": now - 5500, "msg": "m9", "line": "Search by ingredient is ready to try"}}},
                     None, "finished ", "Result Search by ingredient is ready to try||1 h ago",
                     "Result: Search by ingredient is ready to try"),
    }


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class TheNowLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_tool_strip.start_hub(cls, "ens-now-")
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        ok, room, err = dashboard.create_task("Compare three note apps", "Compare them.", "", [{"agent": "claude"}])
        assert ok, err
        chatroom.update_room({**room, "launched": True})
        cls.loose = room["id"]
        cls.shots = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.shots.cleanup)
        cls.b = live_browser.Browser(cls.shots.name)
        cls.addClassCleanup(cls.b.quit)

    def open(self, room, size=(1440, 900)):
        t = self.b.tab(f"http://127.0.0.1:{self.server.server_address[1]}/?task={room}", size=size)
        self.addCleanup(self.b.close, t)
        self.b.until(t, f"{READY} && (rowBySid(SELECTED_SID) || {{}}).roomId === '{room}'")
        # From here the page draws what the test gives it, not the hub's next answer.
        self.b.ev(t, """(() => {
          const real = window.fetch;
          window.fetch = (u, o) => /\\/api\\/(sessions|attention|changes)\\b/.test(String(u.url || u)) ? new Promise(() => {}) : real(u, o);
        })()""")
        time.sleep(1.0)
        return t

    def give(self, t, room, fields, attn=None):
        """The row and its attention item, drawn as a refresh draws them."""
        self.b.ev(t, f"""(() => {{
          const r = ALL_ROWS.find(x => x.roomId === '{room}');
          Object.assign(r, {json.dumps(fields)});
          const a = {json.dumps(attn)};
          r.attention = a;
          if (a) ATTENTION_BY_ROOM.set('{room}', {{ ...a, roomId: '{room}' }}); else ATTENTION_BY_ROOM.delete('{room}');
          renderDetail(); renderRows(); ldpPaint();
        }})()""")

    def line(self, t):
        return self.b.ev(t, f"""(() => {{ const d = {HEAD}; if (!d) return null;
          const x = s => (d.querySelector('summary ' + s)?.textContent || '').trim();
          return [x('.now-n'), x('.now-x'), x('.now-age')].join('|'); }})()""")

    def keep(self, t, name):
        d = os.environ.get("NOW_LINE_SHOTS")
        if d:
            self.b.shot(t, Path(d) / f"{name}.png")

    def each_state(self, size, tag):
        for where, room in (("project", self.task), ("loose", self.loose)):
            t = self.open(room, size)
            heights = {}
            for name, (fields, attn, chip, line, card) in states(time.time()).items():
                with self.subTest(where=where, state=name, size=size):
                    self.give(t, room, fields, attn)
                    self.assertEqual(self.line(t), line)
                    said = self.b.ev(t, "document.querySelector('#detail-panel .dp-run').textContent.trim()")
                    self.assertTrue(said.startswith(chip), said)
                    if name not in ("nothing",):
                        self.assertRegex(said, r"\d\d:\d\d")
                    self.assertEqual(self.b.ev(t, f"{HEAD}.classList.contains('now-warn')"), name == "you")
                    # Nothing runs out of the header, and the age is on screen.
                    box = self.b.ev(t, f"""(() => {{ const p = document.querySelector('#detail-panel').getBoundingClientRect(),
                      s = {HEAD}.querySelector('summary'), a = s.querySelector('.now-age')?.getBoundingClientRect();
                      return {{ over: s.scrollWidth - s.clientWidth, age: !a || (a.width > 0 && a.right <= p.right + 0.5), h: Math.round(s.getBoundingClientRect().height) }}; }})()""")
                    self.assertLessEqual(box["over"], 1)
                    self.assertTrue(box["age"])
                    heights[name] = box["h"]
                    if where == "project":
                        # The board's own card markup, whether or not the board is on screen.
                        self.assertEqual(self.b.ev(t, f"""(() => {{ const d = document.createElement('div');
                          d.innerHTML = cardNowHtml(ALL_ROWS.find(r => r.roomId === '{room}')); return d.textContent; }})()"""), card)
                    self.keep(t, f"{tag}-{where}-{name}")
            # The same line in each state: a change of state does not move the chat.
            two = {n: h for n, h in heights.items() if n not in ("stopped", "finished")}
            self.assertEqual(len(set(two.values())), 1, heights)

    def test_every_state_on_a_computer(self):
        self.each_state((1440, 900), "desk")

    def test_every_state_on_a_phone(self):
        self.each_state((390, 844), "phone")

    def test_the_line_opened(self):
        t = self.open(self.task)
        st = states(time.time())
        self.give(t, self.task, *st["note"][:2])
        body = f"""(() => {{ const b = {HEAD}.querySelector('.dp-summary-t');
          return {{ heads: [...b.querySelectorAll('.now-h')].map(e => e.textContent), items: [...b.querySelectorAll('.now-plan li')].map(e => [e.className, e.textContent]),
            text: b.textContent }}; }})()"""
        self.assertFalse(self.b.ev(t, f"{HEAD}.open"))
        self.b.ev(t, f"{HEAD}.querySelector('summary').click()")
        got = self.b.ev(t, body)
        self.assertEqual(got["heads"], ["Plan", "What happened"])
        # Its next step is the plan's third: the one before it is where it is now.
        self.assertEqual(got["items"], [["d", PLAN[0]], ["n", PLAN[1] + " now"], ["", PLAN[2]]])
        self.assertIn("The search finds an ingredient.", got["text"])
        self.keep(t, "desk-opened")
        # A refresh keeps it open, the same element, with the new words.
        self.b.ev(t, f"window._was = {HEAD}, 0")
        self.give(t, self.task, *st["you"][:2])
        self.assertTrue(self.b.ev(t, f"{HEAD} === window._was && {HEAD}.open && {HEAD}.classList.contains('now-warn')"))
        self.assertTrue(self.line(t).startswith("Waiting for your answer:"))
        self.assertEqual(self.b.ev(t, body)["heads"], ["What happened"], "no plan, no heading for one")
        # A plan with no line for what it does now: a plain list, nothing guessed.
        note = {"state": {"now": "Reading the search code", "stepAt": time.time(), "at": time.time(), "plan": PLAN}}
        self.give(t, self.task, {**st["note"][0], "brief": note})
        self.assertEqual([c for c, _ in self.b.ev(t, body)["items"]], ["", "", ""])

    def test_an_ask_is_said_once_and_its_link_goes_there(self):
        for size in ((1440, 900), (390, 844)):
            with self.subTest(size=size):
                self.said_once(size)

    def said_once(self, size):
        t = self.open(self.task, size)
        frame = "document.querySelector('#detail-panel iframe.dp-session').contentWindow"
        self.b.until(t, f"{frame}.eval('!!ROOM_OBJ && !REFRESH_BUSY')")
        self.b.ev(t, f"{frame}.eval('tick = () => {{}}; refresh = async () => {{}}'), 0")
        self.b.until(t, f"!{frame}.eval('REFRESH_BUSY')")
        # The ask is the first of a conversation too long for the screen.
        mid, at = "ask-1", time.time() - 720
        items = [{"id": mid, "from": "claude", "to": "user", "ts": at, "text": "Should search ignore letter case?"}] + [
            {"id": f"after-{i}", "from": "claude", "to": "user", "ts": at + 10 + i, "text": f"Later message {i}.\n\nIts second line."}
            for i in range(20)]
        ask = {"id": mid, "ts": at, "line": "Should search ignore letter case?"}
        self.b.ev(t, f"{frame}.eval({json.dumps(f'ROOM_OBJ = {{...ROOM_OBJ, openAsk: {json.dumps(ask)}}}; LAST_ITEMS = {json.dumps(items)}; renderBubbles(LAST_ITEMS); showAskLine(LAST_ITEMS)')}), 0")
        self.assertTrue(self.b.ev(t, f"!!{frame}.document.querySelector('.msg-fold[data-mid=\"{mid}\"]')"), "old, so folded: the link opens it")
        fields, attn = states(time.time())["you"][:2]
        # The chat's own ask reaches the header before the list says so.
        self.b.until(t, f"({HEAD} || {{}}).dataset?.askAt == {at}")
        self.assertTrue(self.b.ev(t, f"{HEAD}.classList.contains('now-warn')"))
        self.give(t, self.task, fields, {**attn, "since": at, "askId": mid})
        self.assertNotEqual(self.b.ev(t, f"getComputedStyle({HEAD}.parentElement).backgroundColor"), "rgba(0, 0, 0, 0)", "the notice's colour")
        self.keep(t, f"{'phone' if size[0] < 700 else 'desk'}-asked")
        hidden = f"{frame}.document.getElementById('ask-line').hidden"
        self.b.until(t, hidden, 5)
        self.b.ev(t, f"{HEAD}.querySelector('.now-link a').click()")
        self.b.until(t, f"""(() => {{ const w = {frame}, m = w.document.querySelector('.msg[data-mid="{mid}"]'), r = m.getBoundingClientRect();
          return r.height > 0 && r.top < w.innerHeight && r.bottom > 0; }})()""")
        self.assertFalse(self.b.ev(t, f"{HEAD}.open"), "the link is not the disclosure")
        # The header not on screen: the chat says it itself.
        self.b.ev(t, f"{HEAD}.style.visibility = 'hidden', {frame}.placeAsk()")
        self.b.until(t, f"!({hidden})", 5)
        self.b.ev(t, f"{HEAD}.style.visibility = '', {frame}.placeAsk()")
        self.b.until(t, hidden, 5)
        # Answered: neither says it.
        self.b.ev(t, f"{frame}.eval('ROOM_OBJ.openAsk = null; showAskLine(LAST_ITEMS)'), 0")
        self.give(t, self.task, states(time.time())["note"][0])
        self.b.until(t, f"{hidden} && !{HEAD}.classList.contains('now-warn')", 5)

    def test_an_ask_closed_while_away_is_not_said_on_return(self):
        """Its chat in the middle (a new frame each time), then in a tab of its own (one frame, lent)."""
        frame = "document.querySelector('#detail-panel iframe.dp-session').contentWindow"
        ready = f"{frame}.eval('typeof ROOM_OBJ === \"object\" && !!ROOM_OBJ && !REFRESH_BUSY')"
        go = lambda room: f"openDetail(ALL_ROWS.find(r => r.roomId === '{room}').sessionId), 0"
        for own_tab in (False, True):
            with self.subTest(own_tab=own_tab):
                t = self.open(self.task)
                if own_tab:
                    self.b.ev(t, f"pdChatOpen('{self.task}'), 0")
                    self.b.until(t, "!!document.querySelector('#detail-panel iframe.dp-session.pd-adopted')")
                    # Pinned: the other task is in no project, and a tab not pinned leaves with its project.
                    self.b.ev(t, f"pdWsPin('chat:{self.task}', true), 0")
                self.b.until(t, ready)
                self.give(t, self.task, states(time.time())["nothing"][0])
                stop = "tick = () => {}; refresh = async () => {};"
                ask = json.dumps({"id": "ask-1", "ts": time.time() - 60, "line": "Which one?"})
                self.b.ev(t, f"window.CHAT = {frame}, {frame}.eval({json.dumps(f'{stop} ROOM_OBJ = {{...ROOM_OBJ, openAsk: {ask}}}; showAskLine(LAST_ITEMS)')}), 0")
                self.b.until(t, f"{HEAD}.textContent.includes('Which one?')", 5)
                self.b.ev(t, go(self.loose))
                self.b.until(t, f"document.querySelector('#detail-panel iframe.dp-session')?.dataset.room === '{self.loose}'")
                if own_tab:
                    self.b.ev(t, "CHAT.eval('ROOM_OBJ.openAsk = null; showAskLine(LAST_ITEMS)'), 0")
                self.b.ev(t, go(self.task))
                self.b.until(t, f"document.querySelector('#detail-panel iframe.dp-session')?.dataset.room === '{self.task}' && {ready}")
                self.assertEqual(self.b.ev(t, f"{frame} === window.CHAT"), own_tab, "the frame this case is about")
                time.sleep(0.5)
                self.assertNotIn("Which one?", self.b.ev(t, f"{HEAD}?.textContent || ''"))
                if own_tab:
                    # Put while away and still open on return: the same frame says it again.
                    self.b.ev(t, go(self.loose))
                    self.b.until(t, f"document.querySelector('#detail-panel iframe.dp-session')?.dataset.room === '{self.loose}'")
                    self.b.ev(t, f"CHAT.eval({json.dumps(f'ROOM_OBJ = {{...ROOM_OBJ, openAsk: {ask}}}; showAskLine(LAST_ITEMS)')}), 0")
                    self.b.ev(t, go(self.task))
                    self.b.until(t, f"{HEAD}?.textContent.includes('Which one?')", 5)

    def test_a_real_progress_report_reaches_the_line(self):
        """Through the hub, nothing given to the page: the fields part 1 (#506) keeps are those the line reads."""
        t = self.b.tab(f"http://127.0.0.1:{self.server.server_address[1]}/?task={self.loose}", size=(1440, 900))
        self.addCleanup(self.b.close, t)
        self.b.until(t, f"{READY} && (rowBySid(SELECTED_SID) || {{}}).roomId === '{self.loose}'")
        room = chatroom.get_room(self.loose, public=False)
        me = room["participants"][0]
        ctx = {"room": room, "identity": me["identity"], "part": me, "projectId": ""}
        ensemble_tools._report(ctx, {"kind": "progress", "text": "Two apps compared.", "now": PLAN[1], "next": PLAN[2], "plan": PLAN}, None)
        # Its agent does not run here: what it did last, from the hub's own change feed.
        self.b.until(t, f"({HEAD}?.textContent || '').includes('Two apps compared')", 30)
        self.assertTrue(self.line(t).startswith("Last Two apps compared. A reply resumes it|"), self.line(t))
        # The same record on a working task: its step, and its place in the plan.
        got = self.b.ev(t, f"""(() => {{ const r = {{...ALL_ROWS.find(x => x.roomId === '{self.loose}'), isLive: true, status: 'busy', runSince: 0}};
          const n = nowLine(r), d = document.createElement('div'); d.innerHTML = nowPlanHtml(r);
          return [n.label, n.text, n.next, n.old, d.querySelector('.n')?.textContent]; }})()""")
        self.assertEqual(got, ["Now", PLAN[1], PLAN[2], False, PLAN[1] + " now"])

    def test_an_old_to_do_item_is_doubted_or_passed_over(self):
        t = self.open(self.task)
        now = time.time()
        row = states(now)["nothing"][0]
        todo = {"now": "Old item", "next": "", "at": now - 18000}
        step = {"words": "edited a file", "at": now - 20}
        for doing, since, want in (
                ({"todo": todo, "step": step}, now - 600, "Now Last step: edited a file (no note yet)|Next not written yet|20 s ago"),
                ({"todo": todo}, now - 600, "Now Old item (from its to-do list)||5 h ago?"),
                ({"todo": todo, "step": step}, now - 20000, "Now Old item (from its to-do list)||5 h ago?")):
            with self.subTest(want=want):
                self.give(t, self.task, {**row, "doing": doing, "runSince": since})
                self.assertEqual(self.line(t), want)

    def test_a_new_step_leaves_what_is_read_alone(self):
        t = self.open(self.task)
        now = time.time()
        row = {**states(now)["step"][0], "lastAgent": "See [the notes](https://example.com/) for more."}
        self.give(t, self.task, row)
        self.b.ev(t, f"""(() => {{ const d = {HEAD}; d.open = true; window.OLD = d;
          const a = d.querySelector('.dp-summary-t a'); a.focus(); getSelection().selectAllChildren(a.parentElement); }})()""")
        kept = f"[{HEAD} === OLD, OLD.open, getSelection().toString().trim(), document.activeElement === OLD.querySelector('.dp-summary-t a')]"
        want = [True, True, "See the notes for more.", True]
        self.assertEqual(self.b.ev(t, kept), want)
        self.give(t, self.task, {"doing": {"step": {"words": "ran a command", "at": now}}})
        self.assertIn("ran a command", self.line(t))
        self.assertEqual(self.b.ev(t, kept), want, "a new step")
        self.give(t, self.task, states(now)["idle"][0] | {"lastAgent": row["lastAgent"]})
        self.assertIn("idle since", self.b.ev(t, "document.querySelector('#detail-panel .dp-meta').textContent"))
        self.assertEqual(self.b.ev(t, kept), want, "another state in the row above")
        self.give(t, self.task, {"lastAgent": "Something else."})
        self.assertIn("Something else.", self.b.ev(t, "OLD.querySelector('.dp-summary-t').textContent"))

    def test_the_projects_panel_and_the_board_card(self):
        t = self.open(self.loose)
        row = f"""(() => {{ const b = document.querySelector('#ld-projs [data-ldp-room="{self.loose}"]');
          return [b.querySelector('.ldp-name').textContent, b.querySelector('.ldp-now').textContent, b.querySelector('.ldp-st .dot').className, Math.round(b.getBoundingClientRect().height)]; }})()"""
        want = {"note": ("Now: Testing the search with accents", "dot working"), "step": ("Last step: edited a file", "dot working"),
                "you": ("Asks: Should search ignore letter case?", "dot warning"), "idle": ("Last: Tests written, all pass, 9 min ago", "dot idle"),
                "stopped": ("Last: Tests written, all pass", "dot off"), "finished": ("Result: Search by ingredient is ready to try", "dot fin")}
        heights = set()
        for name, (words, dot) in want.items():
            with self.subTest(state=name):
                self.give(t, self.loose, *states(time.time())[name][:2])
                got = self.b.ev(t, row)
                self.assertEqual(got[:3], ["Compare three note apps", words, dot])
                heights.add(got[3])
        self.assertEqual(len(heights), 1, "no row jumps when a state changes")
        # The card on the board changes in place.
        t = self.open(self.task)
        self.b.ev(t, "PD.dock.openFly('board'); setViewMode('board')")
        card = f"document.querySelector('.card[data-room=\"{self.task}\"] .cnow')"
        self.b.ev(t, f"Object.assign(ALL_ROWS.find(r => r.roomId === '{self.task}'), {{ workflow: 'inprogress' }}), 0")
        for name, warn in (("note", False), ("you", True), ("idle", False)):
            fields, attn, _, _, words = states(time.time())[name]
            self.give(t, self.task, fields, attn)
            self.b.until(t, f"({card} || {{}}).textContent === {json.dumps(words)}", 5)
            self.assertEqual(self.b.ev(t, f"{card}.classList.contains('w')"), warn)
            self.keep(t, f"desk-board-{name}")


if __name__ == "__main__":
    unittest.main()

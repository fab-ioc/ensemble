"""The Video captures panel and New Video Capture (#512) in a real Chrome, on a
hub in a thread: every state of a row, Unassigned and Assign to..., deleting,
the transcript, Make the page and what comes of it (#513), the recorder's word on the channel, a phone, Experimental off,
and the colours in every theme.

``ENSEMBLE_CAPTURE_SHOTS=<folder>`` keeps a picture of each."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import base64
import json
import os
import re
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

import capture_tools
import captures
import dashboard
import experimental
from tests import live_browser, test_tool_strip
from tests.test_captures import PAGE, transcribed
from tests.test_captures_page import started, takes
from tests.test_middle import CHROME, NODE

SHOTS = os.environ.get("ENSEMBLE_CAPTURE_SHOTS")
READY = ("typeof PD === 'object' && !!PD.dock && document.body.classList.contains('po-dock') && !!window.Captures"
         " && ALL_ROWS.length > 2")
LIST = "[...PD.els.captures.querySelectorAll('.vc-list')]"
# A list's rows: name, label, line, buttons, and the bar's percent.
ROWS = """((n) => [...%s[n].children].map(li => [li.querySelector('b').textContent, li.querySelector('.loz').textContent,
  li.querySelector('.vc-why').textContent, [...li.querySelectorAll('.vc-btn')].map(b => b.textContent).join('|'),
  (li.querySelector('.vc-bar i') || {style: {}}).style.width || '']))""" % LIST
THEMES = ("light", "dark", "dim", "paper", "contrast", "fjord", "intellij-dark")


def contrast(a, b):
    """Of two computed colours; color(srgb ...) counts from 0 to 1."""
    def light(c):
        n = [float(x) for x in re.findall(r"[\d.]+", c)[:3]]
        n = n if c.startswith("color(") else [x / 255 for x in n]
        r, g, b = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in n]
        return .2126 * r + .7152 * g + .0722 * b
    hi, lo = sorted((light(a), light(b)), reverse=True)
    return (hi + .05) / (lo + .05)


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class Panel(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_tool_strip.start_hub(cls, "ens-vc-")
        for p in (mock.patch.object(experimental, "allowed", lambda: True),
                  mock.patch.object(capture_tools, "unsupported", lambda: "")):
            p.start()
            cls.addClassCleanup(p.stop)
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        prof = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(prof.cleanup)
        cls.b = live_browser.Browser(prof.name, ("--disable-popup-blocking",))
        cls.addClassCleanup(cls.b.quit)

    def setUp(self):
        self.state = dashboard.DASHBOARD_DIR
        (self.state / "settings.json").write_text(json.dumps({"experimental": True, "setupWizardDone": True}), encoding="utf-8")
        self.pids = {self.proj, self.plain}
        for r in captures.rows(self.state, self.pids):
            captures.delete(self.state, r["id"])

    def made(self, name, project="", minutes=24, mb=192, ago=0.0, done=True, **reading):
        """A capture as the recorder leaves it: ``mb`` is a sparse file."""
        cid = captures.start(self.state, self.pids, name, project)["id"]
        captures.piece(self.state, cid, 0, 8, lambda n: b"\x1aE\xdf\xa3demo")
        d = captures._folder(self.state, cid)
        if done:
            captures.finish(self.state, cid, self.pids, 1, minutes * 60)
            with open(captures._video(d, captures._known(d)), "r+b") as f:
                f.truncate(int(mb * 1e6))
        captures._save(d, {**captures._known(d), "created": time.time() - ago})
        if reading:
            captures.note_reading(self.state, cid, **reading)
        return cid

    def said(self, cid, *lines):
        (captures._folder(self.state, cid) / "transcript.json").write_text(json.dumps(
            {"version": 1, "language": "en", "lines": [{"start": s, "end": s + 2, "who": w, "text": t} for s, w, t in lines]}),
            encoding="utf-8")

    def open(self, size=(1440, 900), before="", show=True):
        t = self.b.tab(f"http://127.0.0.1:{self.server.server_address[1]}/?task={self.task}", before=before, size=size)
        self.addCleanup(self.b.close, t)
        self.b.until(t, READY)
        if show:
            self.b.until(t, "PD.dock.title('captures') != null")
            self.b.ev(t, "PD.dock.reveal('captures')")
            self.b.until(t, "PD.dock.isShown('captures')")
        return t

    def until(self, t, js):
        try:
            self.b.until(t, js)
        except AssertionError as e:
            raise AssertionError(f"{e}\n{self.b.ev(t, 'PD.els.captures.innerText')}") from None

    def press(self, t, name, words):
        self.until(t, f"[...PD.els.captures.querySelectorAll('.vc-btn')].some(b => b.getAttribute('aria-label') === {f'{words}: {name}'!r})")
        self.b.ev(t, f"[...PD.els.captures.querySelectorAll('.vc-btn')].find(b => b.getAttribute('aria-label') === {f'{words}: {name}'!r}).click()")

    def shot(self, t, name):
        if SHOTS:
            time.sleep(.4)
            self.b.shot(t, Path(SHOTS) / f"{name}.png")

    def seven(self):
        """The list of the approved drawing."""
        day = 86400
        rec = self.made("Garden planning", self.proj, done=False)
        up = self.made("Kite workshop", self.proj, done=False, ago=60)
        self.made("Book club, chapter 4", self.proj, 48, 384, 3 * 3600, state="working", step="transcript", at=.35)
        ready = self.made("Boat trip options", self.proj, 31, 248, 2 * day)
        self.said(ready, (3, "others", "Shall we take <b>the</b> small boat?"), (3725, "me", "Yes, on Sunday."))
        self.made("Choir rehearsal", self.proj, 52, 416, 6 * day, state="failed", code="no_sound", reason="no sound in the file.")
        self.made("Bike route talk", self.proj, 18, 144, 7 * day)
        self.made("Capture of 21 Dec, 16:10", "", ago=2 * day)
        self.made("Capture of 19 Dec, 09:30", "", 48, 384, 4 * day, state="working", step="pictures", at=.5)
        return rec, up

    def speaks(self, t, *said):
        """A recorder's word, once a second, from another page."""
        self.b.ev(t, "clearInterval(window.rec); window.recAir = window.recAir || new BroadcastChannel('ensemble-capture');"
                     f"window.recSays = {json.dumps(said)}; window.recGo = () => recSays.forEach(d => recAir.postMessage(d)); recGo(); window.rec = setInterval(recGo, 500)")

    def test_every_state_and_the_colours_in_every_theme(self):
        rec, up = self.seven()
        other = self.b.tab(f"http://127.0.0.1:{self.server.server_address[1]}/recorder", size=(620, 440))
        self.addCleanup(self.b.close, other)
        self.speaks(other, {"id": rec, "phase": "recording", "seconds": 760, "percent": 0},
                    {"id": up, "phase": "sending", "seconds": 1440, "percent": 62})
        t = self.open()
        self.until(t, f"{ROWS}(0).length === 6 && {ROWS}(0)[1][1] === 'Uploading' && {ROWS}(0)[0][3] !== ''")
        self.assertEqual(self.b.ev(t, f"{ROWS}(0)"), [
            ["Garden planning", "Recording", "", "Show the recorder", ""],
            ["Kite workshop", "Uploading", "62% sent. Keep the recorder open.", "Delete…", "62%"],
            ["Book club, chapter 4", "Making the transcript", "", "Delete…", "42%"],
            ["Boat trip options", "Transcript ready", "", "Make the page|Read transcript|Delete…", ""],
            ["Choir rehearsal", "Failed", "The transcript stopped: no sound in the file.", "Try again|Delete…", ""],
            ["Bike route talk", "Transcript not made", "Transcription is not installed on this machine. The video is kept.",
             "How to install|Delete…", ""]])
        self.assertRegex(self.b.ev(t, f"{LIST}[0].children[0].querySelector('.vc-meta').textContent"), r"^Today \d\d:\d\d · 12:40 so far · \d+ MB$")
        self.assertRegex(self.b.ev(t, f"{LIST}[0].children[3].querySelector('.vc-meta').textContent"), r"^\d+ [A-Z][a-z]{2}( \d{4})? · 31 min · 248 MB$")
        self.assertRegex(self.b.ev(t, "PD.els.captures.querySelector('.vc-sum').textContent"), r"^6 captures · 1\.2 GB on this machine$")
        # Folded at first, with its count.
        fold = "PD.els.captures.querySelector('.vc-fold')"
        self.assertEqual(self.b.ev(t, f"[{fold}.innerText.trim().replace(/\\s+/, ' '), {fold}.getAttribute('aria-expanded'), {LIST}[1].hidden]"),
                         ["Unassigned 2", "false", True])
        self.shot(t, "panel-folded")
        self.b.ev(t, fold + ".click()")
        self.assertEqual([r[3] for r in self.b.ev(t, f"{ROWS}(1)")], ["Assign to…|How to install|Delete…", "Assign to…|Delete…"])
        # The strip: last, in its own colour; every word readable in every theme.
        self.assertEqual(self.b.ev(t, "PD.dock.layout().auto.map(a => a.id)")[-1], "captures")
        for theme in THEMES:
            with self.subTest(theme):
                self.b.ev(t, f"document.documentElement.dataset.theme = {theme!r}")
                time.sleep(.3)
                got = self.b.ev(t, """[...PD.els.captures.querySelectorAll('.vc-top b, .loz, .vc-meta, .vc-why, .vc-btn, .vc-fold b'),
                    document.querySelector('[data-dk-auto=captures] svg')].filter(e => e && (e.textContent || e.tagName === 'svg')).map(e => {
                      let b = e; while (b && /, 0\\)|transparent/.test(getComputedStyle(b).backgroundColor)) b = b.parentElement;
                      return [e.className.baseVal || e.className, getComputedStyle(e).color, getComputedStyle(b || document.body).backgroundColor]; })""")
                self.assertGreater(len(got), 30)
                for what, fg, bg in got:
                    self.assertGreaterEqual(contrast(fg, bg), 4.5, (what, fg, bg))
                self.shot(t, "panel-" + theme)
        # The recorder ends: the rows follow at once.
        self.speaks(other)
        captures.finish(self.state, up, self.pids, 1, 1440)
        self.b.ev(other, f"recAir.postMessage({{id: {up!r}, phase: 'saved', seconds: 1440, percent: 100}})")
        self.until(t, f"{ROWS}(0)[1][1] === 'Transcript not made'")

    def test_assign_and_delete(self):
        self.made("Loose one")
        gone = self.made("Loose two")
        t = self.open()
        self.until(t, "PD.els.captures.querySelector('.vc-fold').textContent.includes('2')")
        self.assertIn("No captures here yet.", self.b.ev(t, "PD.els.captures.querySelector('.vc-note').textContent"))
        self.b.ev(t, "PD.els.captures.querySelector('.vc-fold').click()")
        self.press(t, "Loose one", "Assign to…")
        self.assertEqual(self.b.ev(t, "[...document.querySelectorAll('.vc-menu .dcm-item')].map(b => b.textContent).sort()"), ["Motors", "Plain"])
        self.shot(t, "assign")
        self.b.ev(t, "document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.assertEqual(self.b.ev(t, "[document.querySelectorAll('.vc-menu').length, document.activeElement.dataset.vc]"), [0, "assign"])
        self.press(t, "Loose one", "Assign to…")
        self.b.ev(t, "[...document.querySelectorAll('.vc-menu .dcm-item')].find(b => b.textContent === 'Motors').click()")
        self.until(t, f"{ROWS}(0).length === 1 && {ROWS}(1).length === 1")
        self.assertEqual([r["name"] for r in captures.rows(self.state, self.pids, self.proj)], ["Loose one"])
        # Delete asks once; Cancel keeps it.
        self.press(t, "Loose two", "Delete…")
        self.assertIn("“Loose two”", self.b.ev(t, "document.querySelector('#modal').innerText"))
        self.shot(t, "delete")
        self.b.ev(t, "document.querySelector('#vc-no').click()")
        self.assertTrue(captures._folder(self.state, gone).is_dir())
        # The video alone: only the person can, at any time.
        self.press(t, "Loose two", "Delete…")
        self.assertIn("It has no transcript yet, and none can be made without the video.", self.b.ev(t, "document.querySelector('#modal').innerText"))
        self.b.ev(t, "document.querySelector('#vc-video').click()")
        self.until(t, f"{ROWS}(1)[0][1] === 'No video'")
        self.assertFalse(captures.status(self.state, gone, self.pids)["hasVideo"])
        self.press(t, "Loose two", "Delete…")
        self.assertEqual(self.b.ev(t, "[...document.querySelectorAll('.vc-ask button')].map(b => b.textContent)"), ["Cancel", "Delete"])
        self.b.ev(t, "document.querySelector('#vc-all').click()")
        self.until(t, "PD.els.captures.querySelector('.vc-fold').hidden")
        self.assertEqual([r["name"] for r in captures.rows(self.state, self.pids)], ["Loose one"])

    def test_read_the_transcript(self):
        cid = self.made("Boat trip options", self.proj)
        self.said(cid, (3, "others", "Shall we take <b>the</b> small boat?"), (3725, "me", "Yes, on Sunday."))
        t = self.open()
        self.press(t, "Boat trip options", "Read transcript")
        self.b.until(t, "document.querySelector('#modal').open && !!document.querySelector('.vc-lines')")
        self.assertEqual(self.b.ev(t, "[...document.querySelectorAll('.vc-lines p')].map(p => p.textContent)"),
                         ["0:03Others Shall we take <b>the</b> small boat?", "1:02:05Me Yes, on Sunday."])
        self.shot(t, "transcript")
        self.b.ev(t, "document.querySelector('#vc-close').click()")
        self.assertFalse(self.b.ev(t, "document.querySelector('#modal').open"))

    def test_make_the_page_and_open_it(self):
        docs = Path(dashboard.project_documents_dir(next(p for p in dashboard.load_projects() if p["id"] == self.proj)))
        docs.mkdir(parents=True, exist_ok=True)
        cid = self.made("Capture of 21 Dec, 16:10")
        transcribed(self.state, cid)
        sent = []
        started(self.task, self.plain_task)
        p = takes(sent)
        p.start()
        self.addCleanup(p.stop)
        name = "Capture of 21 Dec, 16:10"
        t = self.open(before="window.opened = []; const o = window.open; window.open = (...a) => a[0] ? (opened.push(a), null) : o(...a);")
        self.until(t, "PD.els.captures.querySelector('.vc-fold').textContent.includes('1')")
        self.b.ev(t, "PD.els.captures.querySelector('.vc-fold').click()")
        self.assertEqual(self.b.ev(t, f"{ROWS}(1)[0][3]"), "Make the page|Assign to…|Read transcript|Delete…")
        self.shot(t, "page-unassigned-row")
        # In no project: it asks which, and then who.
        self.press(t, name, "Make the page")
        dlg = "document.querySelector('#modal')"
        self.assertIn("Which initiative is it for? The page goes into its Documents, and the capture moves there too.",
                      self.b.ev(t, dlg + ".innerText").replace("project", "initiative"))
        self.assertEqual(self.b.ev(t, "[document.querySelector('#vc-go').disabled, document.querySelector('#vc-who').hidden, document.activeElement.id]"),
                         [True, True, "vc-for"])
        self.shot(t, "page-which")
        pick = "(v => { const s = document.querySelector('#vc-for'); s.value = v; s.dispatchEvent(new Event('change')); })"
        self.b.ev(t, f"{pick}({self.plain!r})")
        self.b.until(t, "document.querySelector('#vc-to').textContent.includes('A plain task') && !document.querySelector('#vc-go').disabled")
        self.b.ev(t, f"{pick}('')")
        self.assertTrue(self.b.ev(t, "document.querySelector('#vc-go').disabled"))
        self.b.ev(t, f"{pick}({self.proj!r})")
        self.b.until(t, "document.querySelector('#vc-to').selectedOptions[0]?.textContent === 'The PO' && !document.querySelector('#vc-go').disabled")
        self.assertTrue(self.b.ev(t, "document.querySelector('#vc-to').options.length === 2"))
        self.shot(t, "page-who")
        self.b.ev(t, "document.querySelector('#vc-go').click()")
        self.until(t, f"{ROWS}(0).length === 1 && {ROWS}(0)[0][1] === 'Making the page'")
        self.assertEqual(len(sent), 1)
        row = self.b.ev(t, f"{ROWS}(0)[0]")
        self.assertRegex(row[2], r"^Asked the PO, today \d\d:\d\d\.$")
        self.assertEqual(row[3], "Ask again|Read transcript|Delete…")
        self.shot(t, "page-asked")
        # Not accepted: why, and the video is there.
        (docs / "call.html").write_text("<html><body>Soon</body></html>", encoding="utf-8")
        look = "new BroadcastChannel('ensemble-capture').postMessage({id: 'x', phase: 'saved'})"
        with self.assertRaises(captures.Refused):
            captures.page_made(self.state, cid, self.pids, self.proj, docs, "call.html")
        self.b.ev(t, look)
        self.until(t, f"{ROWS}(0)[0][1] === 'Page not accepted'")
        row = self.b.ev(t, f"{ROWS}(0)[0]")
        self.assertRegex(row[2], r"transcript.* The video is kept\.$")
        self.assertEqual(row[3], "Make the page|Read transcript|Delete…")
        self.shot(t, "page-failed")
        # Asked of a project's own: straight to who.
        self.press(t, name, "Make the page")
        self.b.until(t, "!document.querySelector('#vc-go').disabled")
        self.assertFalse(self.b.ev(t, "!!document.querySelector('#vc-for')"))
        self.b.ev(t, "document.querySelector('#vc-no').click()")
        (docs / "call.html").write_text(PAGE, encoding="utf-8")
        captures.page_made(self.state, cid, self.pids, self.proj, docs, "call.html")
        self.b.ev(t, look)
        self.until(t, f"{ROWS}(0)[0][1] === 'Page made'")
        self.assertEqual(self.b.ev(t, f"{ROWS}(0)[0].slice(2, 4)"), ["", "Open page|Delete…"])
        self.shot(t, "page-made")
        for theme in THEMES:
            self.b.ev(t, f"document.documentElement.dataset.theme = {theme!r}")
            time.sleep(.2)
            fg, bg = self.b.ev(t, f"(s => [s.color, s.backgroundColor])(getComputedStyle({LIST}[0].querySelector('.loz')))")
            self.assertGreaterEqual(contrast(fg, bg), 4.5, theme)
        self.press(t, name, "Open page")
        url = self.b.ev(t, "opened[0][0]")
        self.assertIn("/fileview?path=", url)
        # The page as the file view draws it, larger than the reader's usual 512 KB: its picture shows.
        big = (docs / "call.html").read_text(encoding="utf-8").replace("data:image/jpeg;base64,", "data:image/svg+xml;base64,", 1)
        svg = "<svg xmlns='http://www.w3.org/2000/svg' width='40' height='30'><!--" + "x" * 600_000 + "--></svg>"
        big = re.sub(r"(data:image/svg\+xml;base64,)[^\"']*", lambda m: m[1] + base64.b64encode(svg.encode()).decode(), big)
        (docs / "call.html").write_text(big, encoding="utf-8")
        v = self.b.tab(f"http://127.0.0.1:{self.server.server_address[1]}{url}", size=(900, 700))
        self.addCleanup(self.b.close, v)
        frame = "document.querySelector('iframe')"
        self.b.until(v, f"!!{frame} && {frame}.srcdoc.includes('1:02:05')")
        self.assertGreater(self.b.ev(v, frame + ".srcdoc.length"), 800_000)
        self.assertNotIn("Showing the first", self.b.ev(v, "document.body.innerText"))
        self.shot(v, "page-open")
        # Deleting the capture leaves the page, and says so.
        self.press(t, name, "Delete…")
        self.assertIn("The page call.html stays in Documents.", self.b.ev(t, dlg + ".innerText"))
        self.b.ev(t, "document.querySelector('#vc-all').click()")
        self.until(t, f"{ROWS}(0).length === 0")
        self.assertTrue((docs / "call.html").is_file())

    def test_only_a_pages_source_is_shortened(self):
        """A long data: value stays whole in every file but an HTML one, when it opens and when it reloads."""
        docs = Path(dashboard.project_documents_dir(next(p for p in dashboard.load_projects() if p["id"] == self.proj)))
        docs.mkdir(parents=True, exist_ok=True)
        svg = "<svg xmlns='http://www.w3.org/2000/svg' width='40' height='30'><!--" + "x" * 3000 + "--></svg>"
        data = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()
        main = "document.querySelector('main')"
        for name, text, whole in (("a.md", "# WORD\n\n![kite](DATA)\n", True), ("a.json", '{"WORD": "DATA"}\n', True),
                                  ("a.csv", 'name,picture\nWORD,"DATA"\n', True),
                                  ("a.html", "<html><body><h1>WORD</h1>\n<img src='DATA'></body></html>\n", False)):
            with self.subTest(name):
                f = docs / name
                f.write_text(text.replace("DATA", data).replace("WORD", "before"), encoding="utf-8")
                line = "" if whole else "&line=1"          # the source of a page
                v = self.b.tab(f"http://127.0.0.1:{self.server.server_address[1]}/fileview?path={urllib.parse.quote(str(f))}{line}", size=(900, 700))
                self.addCleanup(self.b.close, v)
                for word in ("before", "after"):
                    if word == "after":
                        f.write_text(text.replace("DATA", data).replace("WORD", word), encoding="utf-8")
                        self.assertIsNot(self.b.ev(v, "FV_RELOAD()"), False)
                    self.b.until(v, f"{main}.textContent.includes('{word}')")
                    if name == "a.md":
                        self.b.until(v, f"{main}.querySelector('img')?.naturalWidth === 40")
                        self.assertEqual(self.b.ev(v, f"{main}.querySelector('img').src"), data)
                    else:
                        self.assertEqual(data in self.b.ev(v, f"{main}.textContent"), whole)

    def test_the_tools_again_and_finish(self):
        self.made("Talk", self.proj)
        bad = self.made("Choir", self.proj, ago=10, state="failed", code="x", reason="no sound.")
        cut = self.made("Cut short", self.proj, done=False, ago=9999)
        old = time.time() - 9999
        for f in (captures._folder(self.state, cut) / "parts").iterdir():
            os.utime(f, (old, old))
        t = self.open()
        self.press(t, "Choir", "Try again")
        self.until(t, f"{ROWS}(0)[1][1] === 'Transcript not made'")
        self.assertEqual(captures._reading(captures._folder(self.state, bad), captures._known(captures._folder(self.state, bad)))["state"], "waiting")
        self.assertEqual(self.b.ev(t, f"{ROWS}(0)[2].slice(1, 4)"),
                         ["Not finished", "Nothing more arrives. If the recorder is still open somewhere, let it send first. Finish keeps what is here.", "Finish|Delete…"])
        self.press(t, "Cut short", "Finish")
        self.until(t, f"{ROWS}(0)[2][1] === 'Transcript not made'")
        # Asked first, with its size; it goes on in the row and can be stopped.
        self.press(t, "Talk", "How to install")
        self.assertRegex(self.b.ev(t, "document.querySelector('#modal').innerText"), r"downloads \d(\.\d)? GB")
        self.shot(t, "install")
        self.b.ev(t, "document.querySelector('#cf-ok').click()")
        self.until(t, f"{ROWS}(0)[0][2] === 'Transcription is being installed.'")
        self.assertTrue(capture_tools.asked(self.state))
        capture_tools.note(self.state, state="asked", step="model", at=.5)
        self.until(t, f"{ROWS}(0)[0][4] === '65%'")
        self.press(t, "Talk", "Stop installing")
        self.until(t, f"{ROWS}(0)[0][3] === 'How to install|Delete…'")

    LEFT = """(async (id, from, to) => { const d = await new Promise((ok, no) => { const r = indexedDB.open('ensemble-captures', 1);
          r.onupgradeneeded = () => { r.result.createObjectStore('pieces', {keyPath: ['id', 'n']}); r.result.createObjectStore('notes', {keyPath: 'id'}); };
          r.onsuccess = () => ok(r.result); r.onerror = no; });
        const t = d.transaction(['pieces', 'notes'], 'readwrite');
        for (let n = from; n < to; n++) t.objectStore('pieces').put({id, n, data: new Uint8Array(8).buffer});
        t.objectStore('notes').put({id, made: to, length: to});
        await new Promise(ok => { t.oncomplete = ok; }); d.close(); })"""

    def cut(self, name):
        cid = self.made(name, self.proj, done=False, ago=9999)
        old = time.time() - 9999
        for f in (captures._folder(self.state, cid) / "parts").iterdir():
            os.utime(f, (old, old))
        return cid

    def test_finish_sends_first_what_this_browser_still_has(self):
        t = self.open()
        time.sleep(1)                               # the look at the page's start is over
        held, left = self.cut("Held"), self.cut("Left")
        for name, cid in (("Held", held), ("Left", left)):
            self.b.ev(t, f"{self.LEFT}('{cid}', 1, 10)")
        self.b.ev(t, f"new Promise(ok => navigator.locks.request('ensemble-capture-{held}', () => {{ ok(); return new Promise(r => {{ window.letGo = r; }}); }}))")
        # A recorder's word about a capture the panel does not know makes it look again.
        self.b.ev(t, "new BroadcastChannel('ensemble-capture').postMessage({id: 'x', phase: 'saved'})")
        # Left with no recorder, it is sent and finished by itself, whole.
        self.until(t, "fetch('/api/captures').then(r => r.json()).then(r => r.captures.some(c => c.name === 'Left' && c.state === 'done'))")
        row = {r["name"]: r for r in captures.rows(self.state, self.pids)}
        self.assertEqual((row["Left"]["lost"], row["Left"]["length"]), (0, 10))
        # Another window has the other one: Finish leaves it alone.
        self.press(t, "Held", "Finish")
        self.b.until(t, "document.body.innerText.includes('Another window of this browser still has this recording')")
        self.assertNotEqual({r["name"]: r for r in captures.rows(self.state, self.pids)}["Held"]["state"], "done")
        self.b.ev(t, "letGo()")
        time.sleep(.3)
        # What this browser kept cannot be read just now: Finish says that, and not that a window has it.
        self.b.ev(t, "window.keysOf = IDBObjectStore.prototype.getAllKeys; IDBObjectStore.prototype.getAllKeys = () => { throw new DOMException('', 'UnknownError'); };"
                     "document.querySelectorAll('.toast').forEach(x => x.remove())")
        self.press(t, "Held", "Finish")
        self.b.until(t, "document.body.innerText.includes('This browser could not look for what it still has of the recording')")
        self.assertNotIn("Another window of this browser", self.b.ev(t, "document.body.innerText"))
        self.assertNotEqual({r["name"]: r for r in captures.rows(self.state, self.pids)}["Held"]["state"], "done")
        self.b.ev(t, "IDBObjectStore.prototype.getAllKeys = keysOf")
        self.b.ev(t, "[...PD.els.captures.querySelectorAll('.vc-btn')].filter(b => b.getAttribute('aria-label') === 'Finish: Held').forEach(b => b.click())")
        self.until(t, "fetch('/api/captures').then(r => r.json()).then(r => r.captures.every(c => c.state === 'done'))")
        got = {r["name"]: r for r in captures.rows(self.state, self.pids)}["Held"]
        self.assertEqual((got["lost"], got["length"]), (0, 10))

    def test_the_minutes_left(self):
        cid = self.made("Book club", self.proj, state="working", step="transcript", at=.1)
        # The page's clock runs 60 times as fast.
        t = self.open(before="const n0 = Date.now(), real = Date.now.bind(Date); Date.now = () => n0 + (real() - n0) * 60;")
        self.until(t, f"{ROWS}(0).length === 1")
        time.sleep(4)
        captures.note_reading(self.state, cid, state="working", step="transcript", at=.3)
        self.until(t, f"/^About \\d+ minutes left\\.$/.test({ROWS}(0)[0][2])")

    def test_the_recorder_opens_from_create_and_shows_again(self):
        t = self.open(before="window.opens = []; const o = window.open; window.open = function (...a) { opens.push(a); return window.rw = o.apply(this, a); };")
        menu = "[...document.querySelectorAll('#create-menu [data-create=capture]')].map(e => e.innerText)"
        self.b.ev(t, "document.querySelector('#new-btn').click()")
        self.assertEqual(self.b.ev(t, menu), ["New Video Capture\nRecord a tab for Motors"])
        self.shot(t, "create-in")
        self.b.ev(t, "document.querySelector('[data-create=capture]').click()")
        self.b.until(t, f"rw.location.search === '?project={self.proj}' && !!rw.captureBusy")
        self.assertEqual(self.b.ev(t, "opens[0].slice(0, 2)"), ["", "ensemble-recorder"])
        # One that records is brought to the front, never loaded anew.
        self.b.ev(t, "rw.captureBusy = () => true; rw.kept = 1; window.focused = 0; rw.focus = () => focused++; Captures.record('')")
        self.assertEqual(self.b.ev(t, "[rw.kept, focused, rw.location.search !== '']"), [1, 1, True])
        self.b.ev(t, "rw.close()")
        # Outside a project it asks nothing first.
        self.b.ev(t, "closeDetail(); SELECTED_PROJECT = null; openCreateMenu()")
        self.assertEqual(self.b.ev(t, menu), ["New Video Capture\nOpens the recorder straight away"])
        self.shot(t, "create-out")
        self.b.ev(t, "document.querySelector('[data-create=capture]').click()")
        self.b.until(t, "rw.location.pathname === '/recorder' && rw.location.search === ''")
        self.b.ev(t, "rw.close()")

    def test_a_phone_has_the_list_only(self):
        self.seven()
        t = self.open((390, 844))
        self.until(t, f"{ROWS}(0).length === 6")
        self.assertEqual(self.b.ev(t, "PD.els.captures.querySelector('.vc-sum').textContent"), "6 captures · recording needs a computer")
        self.assertEqual(self.b.ev(t, "[...document.querySelectorAll('#po-dock [data-dk-tab]')].map(e => e.dataset.dkTab)")[-1], "captures")
        self.assertGreaterEqual(self.b.ev(t, "Math.min(...[...PD.els.captures.querySelectorAll('.vc-btn, .vc-fold')].map(b => b.offsetHeight))"), 44)
        self.assertLessEqual(self.b.ev(t, "PD.els.captures.scrollWidth - PD.els.captures.clientWidth"), 0)
        self.shot(t, "phone")
        self.b.ev(t, "openCreateMenu()")
        self.assertEqual(self.b.ev(t, "document.querySelectorAll('[data-create=capture]').length"), 0)

    def test_only_with_experimental_on(self):
        (self.state / "settings.json").write_text(json.dumps({"experimental": False, "setupWizardDone": True}), encoding="utf-8")
        t = self.open(show=False)
        self.b.until(t, "!!PREFS")
        self.assertIsNone(self.b.ev(t, "PD.dock.title('captures')"))
        self.b.ev(t, "openCreateMenu()")
        self.assertEqual(self.b.ev(t, "document.querySelectorAll('[data-create=capture]').length"), 0)
        self.b.ev(t, "closeCreateMenu(); window.asked = 0; const f = fetch; window.fetch = (u, o) => { asked += /captures/.test(u); return f(u, o); }; PD.dock.openFly('changes')")
        # Switched on: last on the strip, and what was open stays open.
        turn = "PREFS.experimentalOn = %s; renderPrefs()"
        self.b.ev(t, turn % "true")
        self.assertEqual(self.b.ev(t, "[PD.dock.layout().auto.at(-1).id, PD.dock.layout().auto.at(-1).edge, PD.dock.flyOpen(), asked]"),
                         ["captures", "right", "changes", 0])
        # Moved, switched off and on again: where it was.
        self.b.ev(t, "PD.dock.pin('captures')")
        self.b.until(t, "!PD.dock.isAuto('captures')")
        self.b.ev(t, turn % "false")
        self.assertEqual(self.b.ev(t, "[PD.dock.title('captures'), PD.els.captures.parentElement.id]"), [None, "po-dock-panels"])
        self.b.ev(t, turn % "true")
        self.assertFalse(self.b.ev(t, "PD.dock.isAuto('captures')"))


if __name__ == "__main__":
    unittest.main()

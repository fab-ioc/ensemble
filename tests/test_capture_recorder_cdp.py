"""The recorder's window (#512) in a real Chrome with made-up sources, on a real hub: with and
without the microphone, muted, over a hub restart, closed too early, and every refusal.

``ENSEMBLE_CAPTURE_SHOTS=<folder>`` keeps a picture of each state."""
import own_home  # noqa: F401  (first: a throwaway home)

import os
import re
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_captures  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.live_browser import NODE, Browser  # noqa: E402

SHOTS = os.environ.get("ENSEMBLE_CAPTURE_SHOTS")
FLAGS = ("--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
         "--autoplay-policy=no-user-gesture-required")
NOTES = "document.querySelector('#notes').innerText"
# The loudest sample of each side of the file, between two moments (seconds).
SOUND = """(async (id, from, to) => {
  const raw = await (await fetch('/api/captures/video?id=' + id)).arrayBuffer();
  const a = await new AudioContext().decodeAudioData(raw), r = a.sampleRate;
  return [a.duration, ...[0, 1].map(n => a.getChannelData(n).slice(from * r, to * r).reduce((m, x) => Math.max(m, Math.abs(x)), 0))];
})"""


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
class Recorder(test_captures.RealHub):
    test_a_recording_over_a_restart_has_the_same_bytes_and_leaves_nothing = None    # its own file runs it

    def setUp(self):
        super().setUp()
        self.begin()
        self.b = Browser(str(self.home), FLAGS)
        self.addCleanup(self.b.quit)

    def window(self, before="", project="proj-1", ready=True):
        t = self.b.tab(f"http://localhost:{self.port}/recorder" + (f"?project={project}" if project else ""),
                       before=before, size=(620, 440))
        if ready:
            self.b.until(t, "document.querySelector('#project').options.length === 3 && !document.querySelector('#v-ready').hidden")
        return t

    def shot(self, t, name):
        if SHOTS:
            self.b.shot(t, Path(SHOTS) / f"{name}.png")

    def go(self, t):
        self.b.ev(t, "document.querySelector('#go').click()")
        self.b.until(t, "document.title.startsWith('Recording')")

    def end(self, t):
        self.b.ev(t, "document.querySelector('#stop').click()")
        self.b.until(t, "document.title === 'Saved'")

    def only(self):
        rows = self.ask("GET", "/api/captures")[1]["captures"]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def test_with_the_microphone_muted_for_a_while_and_moved(self):
        t = self.window()
        self.assertIn("On the first time", self.b.ev(t, "document.querySelector('#mic-hint').textContent"))
        self.shot(t, "ready")
        self.b.ev(t, "window.top0 = [0, 0]; setInterval(() => ['tab', 'mic'].forEach((k, i) => { top0[i] = Math.max(top0[i], "
                     "100 + parseInt(document.querySelector('#lv-' + k).style.transform.slice(11) || -100)); }), 40)")
        self.go(t)
        time.sleep(3)
        self.assertGreater(min(self.b.ev(t, "top0")), 0)        # both bars moved
        self.b.ev(t, "document.querySelector('#mute').click()")
        self.shot(t, "muted")
        self.assertEqual(self.b.ev(t, "document.querySelector('#mic-name').textContent + document.querySelector('#mute-t').textContent"),
                         "Muted hereUnmute")
        self.b.ev(t, "const s = document.querySelector('#project'); s.value = 'proj-2'; s.dispatchEvent(new Event('change'))")
        self.b.until(t, "document.title === 'Recording · Demo 2'")
        time.sleep(3)
        # Leaving now is asked about first.
        self.assertTrue(self.b.ev(t, "(() => { const e = new Event('beforeunload', {cancelable: true}); dispatchEvent(e); return e.defaultPrevented; })()"))
        self.end(t)
        self.shot(t, "saved")
        c = self.only()
        self.assertEqual((c["state"], c["project"], c["lost"]), ("done", "proj-2", 0), c)
        self.assertRegex(c["name"], r"^Capture of \d+ [A-Z][a-z]{2}, \d\d:\d\d$")
        long, tab, mic = self.b.ev(t, f"{SOUND}('{c['id']}', 0, 3)")
        self.assertGreater(long, 5)
        self.assertGreater(tab, .1)
        self.assertGreater(mic, .001)
        _, tab, mic = self.b.ev(t, f"{SOUND}('{c['id']}', 4, 5.5)")
        self.assertGreater(tab, .1)
        self.assertLess(mic, .001)
        # After it: still movable, and leaving asks nothing.
        self.b.ev(t, "const q = document.querySelector('#project'); q.value = ''; q.dispatchEvent(new Event('change'))")
        self.b.until(t, "fetch('/api/captures?unassigned=1').then(r => r.json()).then(r => r.captures.length === 1)")
        self.assertFalse(self.b.ev(t, "captureBusy()"))

    def test_without_the_microphone_it_is_never_asked_for(self):
        t = self.window("localStorage.setItem('cd-capture-mic', '0'); window.asked = 0;"
                        "const g = navigator.mediaDevices.getUserMedia; navigator.mediaDevices.getUserMedia = "
                        "function (o) { asked++; return g.call(this, o); };", project="")
        self.assertEqual(self.b.ev(t, "document.querySelector('#mic-hint').textContent"), "Off, because it was off last time")
        self.assertEqual(self.b.ev(t, "document.querySelector('#project').selectedOptions[0].text"), "Unassigned")
        self.go(t)
        self.assertTrue(self.b.ev(t, "document.querySelector('#mute').hidden && document.querySelector('#mic-row').hidden"))
        self.shot(t, "no-mic")
        time.sleep(2.5)
        self.end(t)
        c = self.only()
        self.assertEqual((c["state"], c["project"], self.b.ev(t, "asked")), ("done", "", 0), c)
        _, tab, mic = self.b.ev(t, f"{SOUND}('{c['id']}', 0, 2)")
        self.assertGreater(tab, .1)
        self.assertLess(mic, .001)

    def test_a_hub_restart_in_the_middle_loses_nothing(self):
        t = self.window()
        self.go(t)
        time.sleep(1.5)
        self.hub.kill()
        self.hub.wait(30)
        self.b.until(t, NOTES + ".includes('Connection lost. 2 pieces wait here.')")
        self.assertIn("Recording goes on.", self.b.ev(t, NOTES))
        self.shot(t, "lost")
        self.begin()                                # with a new page key
        self.b.until(t, NOTES + " === ''", 40)
        self.assertTrue(self.b.ev(t, "document.title.startsWith('Recording')"))
        time.sleep(1)
        self.end(t)
        c = self.only()
        self.assertEqual((c["state"], c["lost"]), ("done", 0), c)
        long, tab, _ = self.b.ev(t, f"{SOUND}('{c['id']}', 0, 99)")
        self.assertAlmostEqual(long, c["length"], delta=1)
        self.assertGreater(tab, .1)

    def test_a_window_closed_too_early_leaves_its_pieces_to_the_next_one(self):
        t = self.window()
        self.go(t)
        time.sleep(1.5)
        self.hub.kill()
        self.hub.wait(30)
        self.b.until(t, NOTES + ".includes('2 pieces wait here')")
        made = int(re.search(r"(\d+) pieces wait", self.b.ev(t, NOTES))[1])
        self.b.close(t)
        self.begin()
        self.assertNotEqual(self.only()["state"], "done")
        t = self.window(ready=False)
        self.b.until(t, "fetch('/api/captures').then(r => r.json()).then(r => r.captures[0].state === 'done')")
        c = self.only()
        self.assertEqual(c["lost"], 0, c)
        self.assertGreater(self.b.ev(t, f"{SOUND}('{c['id']}', 0, 99)")[0], made - 1)
        self.b.until(t, NOTES + " === '' && !captureBusy()")

    def test_refusals_say_what_to_do(self):
        def room(js):
            return ("const f = window.fetch; window.fetch = (u, o) => String(u).startsWith('/api/captures/room') ? "
                    f"Promise.resolve(new Response(JSON.stringify({js}))) : f(u, o);")
        plain = "Object.defineProperty(window, 'isSecureContext', {value: false});"
        for name, before, words, button in (
            ("address", plain + room("{enough: true, https: 'hub.example:8443'}"), "This address cannot record.", "Open the https address"),
            ("address-local", plain + room("{enough: true, https: ''}"), "http://localhost:", ""),
            ("disk", room("{enough: false, free: 1.2e9, need: 1.94e9, https: ''}"), "The disk is nearly full. 1.2 GB is free", "Check again"),
            ("browser", "Object.defineProperty(navigator, 'userAgent', {value: 'Firefox/140'});", "This browser cannot record.", ""),
        ):
            with self.subTest(name):
                t = self.window(before, ready=False)
                self.b.until(t, f"{NOTES}.includes({words!r})")
                self.assertIn(button, self.b.ev(t, "document.querySelector('#no-btns').innerText"))
                self.assertTrue(self.b.ev(t, "document.querySelector('#v-ready').hidden"))
                if name == "address":
                    self.assertEqual(self.b.ev(t, "document.querySelector('#no-btns a').href"),
                                     "https://hub.example:8443/recorder?project=proj-1")
                self.shot(t, "no-" + name)
                self.b.close(t)
        screen = "navigator.mediaDevices.getDisplayMedia = async () => "
        canvas = "document.createElement('canvas').captureStream()"
        for name, before, words in (
            ("none", screen + "{ throw new DOMException('Permission denied', 'NotAllowedError'); };", "No tab was chosen."),
            ("silent", screen + canvas + ";", "The tab's sound was not shared."),
            ("window", screen + "{ const s = " + canvas + "; s.getVideoTracks()[0].getSettings = () => ({displaySurface: 'window'}); return s; };",
             "That was not a tab."),
            ("mic", "navigator.mediaDevices.getUserMedia = async () => { throw new DOMException('', 'NotAllowedError'); };",
             "Chrome may not use the microphone."),
        ):
            with self.subTest(name):
                t = self.window(before)
                self.b.ev(t, "document.querySelector('#go').click()")
                self.b.until(t, f"{NOTES}.includes({words!r})")
                self.assertFalse(self.b.ev(t, "document.querySelector('#go').disabled || captureBusy()"))
                self.shot(t, "again-" + name)
                self.b.close(t)
        self.assertEqual(self.ask("GET", "/api/captures")[1]["captures"], [])


class Colours(unittest.TestCase):
    def test_the_window_has_the_dashboards_colours_in_every_theme(self):
        def themes(name):
            text = re.sub(r"/\*.*?\*/", "", (ROOT / name).read_text(encoding="utf-8"), flags=re.S)
            got = {}
            for theme in ("", "dark", "dim", "paper", "contrast", "fjord", "intellij-dark"):
                head = "\n  :root {\n" if not theme else f'\n  :root[data-theme="{theme}"] {{\n'
                self.assertIn(head, text, name)
                body = text.split(head, 1)[1].split("\n  }", 1)[0]
                got[theme] = dict(re.findall(r"--([\w-]+):\s*([^;]+);", body))
            return got
        hub, own = themes("index.html"), themes("capture.html")
        used = set(re.findall(r"var\(--([\w-]+)", (ROOT / "capture.html").read_text(encoding="utf-8")))
        self.assertLessEqual(used, set(own[""]))
        for theme, tokens in own.items():
            for k in own[""]:
                if k != "font-sans":
                    self.assertEqual(tokens.get(k), hub[theme].get(k), f"{theme or 'light'} --{k}")


if __name__ == "__main__":
    unittest.main()

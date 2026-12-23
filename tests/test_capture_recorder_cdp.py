"""The recorder's window (#512) in a real Chrome with made-up sources, on a real hub: with and
without the microphone, muted, over a hub restart, closed too early, and every refusal.

``ENSEMBLE_CAPTURE_SHOTS=<folder>`` keeps a picture of each state."""
import own_home  # noqa: F401  (first: a throwaway home)

import json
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

# A made-up call page on a canvas. Its icons are drawn here, not the outlines the reader knows.
CALL = r"""
const THEMES = {older: ['#202124', '#3C4043', '#FFFFFF', '#EA4335', '#FFFFFF', '#EA4335'],
  newer: ['#131314', '#333537', '#E3E3E3', '#F9DEDC', '#601410', '#DC362E'],
  light: ['#FFFFFF', '#E9EEF6', '#1F1F1F', '#F9DEDC', '#8C1D18', '#DC362E']};      // bar, button, icon, off, its icon, leave
function drawIcon(x, kind, left, top, size, ink, under) {
  x.save(); x.translate(left, top); x.scale(size / 24, size / 24);
  x.strokeStyle = x.fillStyle = ink; x.lineWidth = 2;
  const box = (a, b, w, h, r) => { x.beginPath(); x.roundRect(a, b, w, h, r); x.stroke(); };
  if (kind.startsWith('mic')) {
    box(9.5, 3, 5, 10.5, 2.5);
    x.beginPath(); x.arc(12, 11.5, 6, 0, Math.PI); x.moveTo(12, 18); x.lineTo(12, 22); x.stroke();
  } else if (kind.startsWith('cam')) {
    box(4, 7, 11, 10, 1);
    x.beginPath(); x.moveTo(16, 11); x.lineTo(21, 7); x.lineTo(21, 17); x.lineTo(16, 13); x.fill();
  } else if (kind === 'hand') box(8, 5, 8, 15, 3);
  else if (kind === 'dots') for (const y of [6, 12, 18]) { x.beginPath(); x.arc(12, y, 1.6, 0, 7); x.fill(); }
  else { x.lineWidth = 5; x.beginPath(); x.arc(12, 18, 8, Math.PI * 1.15, Math.PI * 1.85); x.stroke(); }
  if (kind.endsWith('_off')) for (const [c, d] of [[under, 1.4], [ink, 0]]) {
    x.strokeStyle = c; x.lineWidth = 2; x.beginPath(); x.moveTo(3 + d, 3 - d); x.lineTo(21 + d, 21 - d); x.stroke();
  }
  x.restore();
}
function drawCall(c, o) {
  const {w = 1280, h = 720, size = 48, theme = 'newer', muted, camOff, bar = true, other, slide, cover} = o, T = THEMES[theme];
  if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
  const x = c.getContext('2d'), foot = h - (bar ? size * 1.7 : 0);
  const rect = (col, a, b, ww, hh, r = 0) => { x.fillStyle = col; x.beginPath(); x.roundRect(a, b, ww, hh, r); x.fill(); };
  rect(T[0], 0, 0, w, h);
  rect('#5A7D6A', 12, 12, w / 2 - 18, foot - 20, 12);
  rect('#7A5F8A', w / 2 + 6, 12, w / 2 - 18, foot - 20, 12);
  if (other) {                 // another person's crossed microphone
    rect(T[1], w - 24 - size, foot - 16 - size, size, size, size / 2);
    drawIcon(x, 'mic_off', w - 24 - size * .75, foot - 16 - size * .75, size / 2, T[2], T[1]);
  }
  if (slide) {                 // a slide with a crossed microphone on it
    rect('#FFFFFF', 40, 40, w / 2 - 60, foot - 70);
    rect(T[3], w / 4, foot - 60 - size, size, size, size / 2);
    drawIcon(x, 'mic_off', w / 4 + size / 4, foot - 60 - size * .75, size / 2, T[4], T[3]);
  }
  if (!bar) return c;
  let left = (w - size * 1.25 * 5) / 2;
  const top = foot + size * .35;
  for (const k of [muted ? 'mic_off' : 'mic', camOff ? 'cam_off' : 'cam', 'hand', 'dots', 'leave']) {
    const off = k.endsWith('_off'), under = k === 'leave' ? T[5] : off ? T[3] : T[1];
    rect(under, left, top, size, size, off && theme !== 'older' ? size / 4 : size / 2);
    drawIcon(x, k, left + size / 4, top + size / 4, size / 2, k === 'leave' ? '#FFFFFF' : off ? T[4] : T[2], under);
    if (cover && k.startsWith('mic')) rect('#E3E3E3', left - 30, top - 8, size + 90, size + 2, 6);
    left += size * 1.25;
  }
  return c;
}
"""
# That page is the tab that is shared; a steady tone is the voice. call({...}) changes the page, as people do.
SHARED = CALL + """
window.call = o => { Object.assign(call.now, o); drawCall(call.page, call.now); };
call.now = {}; call.page = document.createElement('canvas');
const tone = () => { const c = new AudioContext(), o = c.createOscillator(), g = c.createGain(), d = c.createMediaStreamDestination();
  g.gain.value = .1; o.connect(g); g.connect(d); o.start(); return {stream: d.stream, gain: g.gain}; };
navigator.mediaDevices.getDisplayMedia = async () => { call({}); const s = call.page.captureStream(15); s.addTrack(tone().stream.getAudioTracks()[0]); return s; };
navigator.mediaDevices.getUserMedia = async () => { window.voice = tone(); return voice.stream; };
"""


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
class Recorder(test_captures.RealHub):
    test_a_recording_over_a_restart_has_the_same_bytes_and_leaves_nothing = None    # its own file runs it
    test_from_a_recording_to_its_page_and_the_video_is_gone = None    # so does this one: it starts its own hub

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
            time.sleep(.3)                          # the bars are drawn ten times a second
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

    def test_the_reader_is_right_or_says_it_cannot_tell(self):
        t = self.window(CALL, ready=False)
        self.b.ev(t, "new Promise((r, j) => { const s = document.createElement('script'); s.src = '/static/capture-meet.js'; "
                     "s.onload = () => r(1); s.onerror = j; document.head.append(s); })")
        # The page as drawn, and as the recorder gets it: scaled to `to`.
        self.b.ev(t, """window.readCall = o => { const c = drawCall(document.createElement('canvas'), o), k = o.to || 1;
            const s = document.createElement('canvas'); s.width = Math.round(c.width * k); s.height = Math.round(c.height * k);
            const x = s.getContext('2d'); x.imageSmoothingQuality = 'medium'; x.drawImage(c, 0, 0, s.width, s.height);
            const r = readPicture(s, s.width, s.height); return r.state + (r.why ? ': ' + r.why : ''); }; 0""")
        many = """((sizes, more) => { const out = []; for (const theme of Object.keys(THEMES)) for (const size of sizes)
            for (const muted of [false, true]) for (const camOff of [false, true]) {
              const o = {...more, theme, size, muted, camOff}; out.push([JSON.stringify(o), muted ? 'muted' : 'on', readCall(o)]); }
            return out; })"""
        for name, sizes, more in (
            ("usual", [36, 48, 60], {}),
            ("a small window", [36, 48], {"w": 900, "h": 600}),
            ("4K at half size", [48], {"w": 3840, "h": 1986, "to": .5}),
            ("a double-scale screen", [96], {"w": 2880, "h": 1800, "to": 2 / 3}),
            ("another person muted", [48], {"other": True}),
            ("a slide with a crossed microphone", [48], {"slide": True}),
        ):
            with self.subTest(name):
                got = self.b.ev(t, f"{many}({sizes}, {json.dumps(more)})")
                self.assertEqual([g for g in got if g[1] != g[2]], [])
        for name, more in (("bar hidden", {"bar": False}), ("bar hidden, another person muted", {"bar": False, "other": True}),
                           ("bar hidden, a slide", {"bar": False, "slide": True}), ("covered", {"cover": True}), ("tiny", {"to": .25})):
            with self.subTest(name):
                got = self.b.ev(t, f"{many}([48], {json.dumps(more)})")
                self.assertEqual([g for g in got if not g[2].startswith("unknown")], [])

    def test_it_follows_meets_mute_and_the_button_here_wins(self):
        t = self.window(SHARED)
        look = ("[document.querySelector('#mic-name').textContent, document.querySelector('#mute-t').textContent, "
                "!document.querySelector('#follow').hidden, document.querySelector('#meet-note').innerText].join('|')")

        def says(want, name=""):
            try:
                self.b.until(t, f"{look} === {json.dumps(want)}", 8)
            except AssertionError:
                self.assertEqual(self.b.ev(t, look), want)
            if name:
                self.shot(t, "meet-" + name)
        follows, cannot = "Follows the mute button in Meet.", "Cannot see Meet's mute button. Keeping the last answer: "
        self.b.ev(t, "call.now = {bar: false}")
        self.go(t)
        time.sleep(1.5)
        says("My microphone|Mute|false|", "none")                       # not known to be a call
        self.b.ev(t, "call({bar: true})")
        says(f"My microphone|Mute|false|{follows}", "on")
        # From here to the unmute the voice is loud: none of it may be in the file.
        self.b.ev(t, "call({muted: true}); voice.gain.value = .9; window.at = performance.now()")
        says(f"Muted in Meet|Unmute|false|{follows} Your voice is not recorded.", "muted")
        self.b.ev(t, "call({bar: false})")
        says(f"Muted in Meet|Unmute|false|{cannot}muted. Use Unmute here to be sure.", "unseen-muted")
        self.b.ev(t, "call({bar: true, muted: false}); voice.gain.value = .1")
        says(f"My microphone|Mute|false|{follows}")
        time.sleep(1)
        self.b.ev(t, "call({bar: false})")
        says(f"My microphone|Mute|false|{cannot}not muted. Use Mute here to be sure.", "unseen")
        self.b.ev(t, "document.querySelector('#mute').click(); voice.gain.value = .9")
        says("Muted here|Unmute|true|You muted here, so Meet no longer decides.", "here")
        self.b.ev(t, "call({bar: true, muted: true})")
        time.sleep(1.5)
        self.b.ev(t, "call({muted: false})")                            # Meet says not muted: the button here wins
        time.sleep(1.5)
        says("Muted here|Unmute|true|You muted here, so Meet no longer decides.")
        self.b.ev(t, "voice.gain.value = .1; document.querySelector('#follow').click()")
        says(f"My microphone|Mute|false|{follows}")
        self.b.ev(t, "call({muted: true})")
        says(f"Muted in Meet|Unmute|false|{follows} Your voice is not recorded.")
        self.b.ev(t, "document.querySelector('#mute').click()")
        says("My microphone|Mute|true|You unmuted here, so Meet no longer decides.", "here-on")
        time.sleep(1.5)
        self.b.ev(t, "document.querySelector('#follow').click()")
        says(f"Muted in Meet|Unmute|false|{follows} Your voice is not recorded.")
        self.end(t)
        self.assertEqual(self.b.ev(t, "document.querySelector('#meet-note').innerText"), "")
        # Tenths of a second of the voice's side: how many silent, recorded, and loud.
        silent, heard, loud = self.b.ev(t, """(async id => {
            const a = await new AudioContext().decodeAudioData(await (await fetch('/api/captures/video?id=' + id)).arrayBuffer());
            const d = a.getChannelData(1), n = a.sampleRate / 10, out = [0, 0, 0];
            for (let i = 0; i + n <= d.length; i += n) { let m = 0; for (let j = i; j < i + n; j++) m = Math.max(m, Math.abs(d[j | 0])); out[m < .01 ? 0 : m < .3 ? 1 : 2]++; }
            return out; })""" + f"('{self.only()['id']}')")
        self.assertEqual(loud, 0, "voice recorded while muted")
        self.assertGreater(silent, 40)
        self.assertGreater(heard, 25)

    def loudest(self, t, frm, to):
        return self.b.ev(t, f"{SOUND}('{self.only()['id']}', {frm}, {to})")[2]

    def test_a_call_that_is_muted_at_the_start_lets_no_voice_through(self):
        t = self.window(SHARED + "call.now = {muted: true};")
        self.go(t)
        time.sleep(3)
        self.assertEqual(self.b.ev(t, "document.querySelector('#mic-name').textContent"), "Muted in Meet")
        self.end(t)
        self.assertLess(self.loudest(t, 0, 99), .001)

    def test_a_recording_finished_from_elsewhere_stops_and_says_so(self):
        t = self.window()
        self.go(t)
        self.b.until(t, "fetch('/api/captures').then(r => r.json()).then(r => r.captures[0].length >= 1 || r.captures[0].size > 0)")
        time.sleep(1.5)
        self.b.ev(t, "fetch('/api/captures').then(r => r.json()).then(r => CaptureSend.ask('/api/captures/finish', {id: r.captures[0].id, partial: true}, true))")
        self.b.until(t, "document.title === 'Saved'")
        self.assertRegex(self.b.ev(t, NOTES), r"^This recording was finished from another window\. About \d+ seconds? of it (is|are) not in the video\.$")
        self.shot(t, "finished-elsewhere")
        self.assertFalse(self.b.ev(t, "captureBusy()"))

    def test_a_piece_or_a_store_that_cannot_be_read_costs_nothing_else(self):
        t = self.window("const a = Blob.prototype.arrayBuffer; let n = 0; Blob.prototype.arrayBuffer = function () {"
                        "n++; return n >= 3 && n < 6 ? Promise.reject(new DOMException('', 'NotReadableError')) : a.call(this); };")
        self.go(t)
        time.sleep(5)
        self.end(t)
        c = self.only()
        self.assertEqual((c["state"], c["lost"]), ("done", 1), c)
        self.assertEqual(self.b.ev(t, NOTES), "Part of the recording is missing. About 1 second of it is not in the video.")
        self.b.close(t)
        # The pieces of a closed window, and a store that fails twice: all of them arrive.
        t = self.window(ready=False)
        self.b.until(t, "!!window.CaptureSend")
        cid = self.b.ev(t, "CaptureSend.ask('/api/captures/start', {name: 'Left'}, true).then(r => r.body.capture.id)")
        self.b.ev(t, "(async id => { window.piecesOf = await CaptureSend.open(id, 99); const f = window.fetch; "
                     "window.fetch = () => Promise.reject(new TypeError('off')); "
                     "for (let i = 0; i < 3; i++) await piecesOf.add(new Blob([new Uint8Array([26, 69, 223, 163, i])]), i + 1); window.fetch = f; })"
                     f"('{cid}')")
        self.b.close(t)
        t = self.window("const g = IDBObjectStore.prototype.get; let bad = 0; IDBObjectStore.prototype.get = function (k) {"
                        "if (bad++ < 2) throw new DOMException('', 'UnknownError'); return g.call(this, k); };", ready=False)
        self.b.until(t, "fetch('/api/captures').then(r => r.json()).then(r => r.captures.some(c => c.name === 'Left' && c.state === 'done'))")
        got = [c for c in self.ask("GET", "/api/captures")[1]["captures"] if c["name"] == "Left"][0]
        self.assertEqual(got["lost"], 0, got)

    def test_without_the_microphone_meet_is_not_followed(self):
        t = self.window(SHARED + "localStorage.setItem('cd-capture-mic', '0'); call.now = {muted: true};")
        self.go(t)
        time.sleep(2.5)
        self.assertEqual(self.b.ev(t, "document.querySelector('#meet-note').innerText"), "")
        self.assertTrue(self.b.ev(t, "document.querySelector('#follow').hidden"))
        self.end(t)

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

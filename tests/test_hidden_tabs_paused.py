"""#485 item 4: a hidden tab polls the hub at most once a minute, and asks at
once when it is shown again. The dashboard (/) and a chat (/session) run in
Chrome with their clocks ten times fast (Date.now, performance.now and the
timers), so a minute is six seconds; `document.hidden` is switched by the
test; every fetch is counted by its path.

    PYTHONPATH="<repo>;<repo>/tests" py -m unittest test_hidden_tabs_paused
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests import chrome_profile  # noqa: E402
from tests.test_hidden_chat_polling import NODE, page_hub  # noqa: E402

FAST = 10          # the pages' clocks run this many times fast
HIDDEN_S = 15      # real seconds hidden: 150 s of the pages' time

# Before any page script: a fast clock, a switchable document.hidden, and a
# count of every fetch by its path.
PRELUDE = r"""
(() => {
  const F = %d;
  const rN = Date.now.bind(Date), t0 = rN(), pN = performance.now.bind(performance), p0 = pN();
  Date.now = () => Math.round(t0 + (rN() - t0) * F);
  performance.now = () => p0 + (pN() - p0) * F;
  const sT = window.setTimeout.bind(window), sI = window.setInterval.bind(window);
  window.setTimeout = (f, ms, ...a) => sT(f, (Number(ms) || 0) / F, ...a);
  window.setInterval = (f, ms, ...a) => sI(f, (Number(ms) || 0) / F, ...a);
  // No live line: these pages are counted on their own polls, whichever server
  // the hub of the test is (a plain ThreadingHTTPServer has no line to give).
  window.EventSource = window.SharedWorker = undefined;
  let hid = false;
  Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => hid });
  Object.defineProperty(Document.prototype, 'visibilityState', { configurable: true, get: () => hid ? 'hidden' : 'visible' });
  window.__setHidden = h => { hid = !!h; document.dispatchEvent(new Event('visibilitychange')); };
  window.__fetches = {};
  const f0 = window.fetch;
  window.fetch = function (u, ...rest) {
    let k = String((u && u.url) || u);
    try { k = new URL(k, location.href).pathname; } catch (e) {}
    window.__fetches[k] = (window.__fetches[k] || 0) + 1;
    return f0.call(this, u, ...rest);
  };
})();
""" % FAST

CDP_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const A = JSON.parse(process.argv[process.argv.length - 1]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + chromeProfile(A), '--no-first-run',
    '--no-default-browser-check', '--disable-gpu', '--window-size=1200,800', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  try {
    const wsUrl = await new Promise((res, rej) => { let b = ''; ch.stderr.on('data', d => { b += d; const m = b.match(/DevTools listening on (ws:\S+)/); if (m) res(m[1]); });
      setTimeout(() => rej(new Error('no devtools')), 20000); });
    const ws = new WebSocket(wsUrl); await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
    let id = 0; const waits = new Map();
    ws.onmessage = ev => { const m = JSON.parse(ev.data); const w = m.id && waits.get(m.id); if (w) { waits.delete(m.id); m.error ? w.j(new Error(m.error.message)) : w.r(m.result); } };
    const send = (method, params = {}, sessionId) => new Promise((r, j) => { const i = ++id; waits.set(i, { r, j }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); });
    const open = async url => {
      const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
      const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
      await send('Page.enable', {}, sessionId);
      await send('Page.addScriptToEvaluateOnNewDocument', { source: A.prelude }, sessionId);
      const ev = async e => { const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true, returnByValue: true }, sessionId);
        if (r.exceptionDetails) throw new Error(e.slice(0, 100) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 400)); return r.result.value; };
      const until = async (e, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await ev(e); } catch (x) {} if (v) return v; await sleep(100); } throw new Error('timeout: ' + e); };
      await send('Page.navigate', { url: A.base + url }, sessionId);
      await until(`document.readyState === 'complete' && !!window.__fetches`);
      return { ev, until };
    };
    const pages = { index: await open('/'), session: await open('/session?room=' + A.room) };
    await sleep(3000);   // past the first loads
    const out = {};
    const take = async () => { const r = {}; for (const [k, p] of Object.entries(pages)) r[k] = await p.ev('Object.assign({}, window.__fetches)'); return r; };
    const minus = (a, b) => { const r = {}; for (const k of Object.keys(a)) { const o = {}; for (const [p, n] of Object.entries(a[k])) if (n - ((b[k] || {})[p] || 0)) o[p] = n - ((b[k] || {})[p] || 0); r[k] = o; } return r; };
    // Shown, for the same span: what the pages ask while someone looks.
    let t0 = await take(); await sleep(A.hiddenS * 1000);
    out.shown = minus(await take(), t0);
    // Hidden for the span.
    for (const p of Object.values(pages)) await p.ev('window.__setHidden(true), 0');
    await sleep(500);
    t0 = await take(); await sleep(A.hiddenS * 1000);
    out.hidden = minus(await take(), t0);
    // Shown again: they ask at once (within a second of real time).
    t0 = await take();
    for (const p of Object.values(pages)) await p.ev('window.__setHidden(false), 0');
    await sleep(1000);
    out.back = minus(await take(), t0);
    console.log(JSON.stringify(out));
  } finally { ch.kill(); }
})().catch(e => { console.error(e.stack || String(e)); process.exit(1); });
"""


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
class HiddenTabsPaused(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        args = {**page_hub(cls), "prelude": PRELUDE, "hiddenS": HIDDEN_S}
        out = subprocess.run([NODE, "-e", CDP_JS, json.dumps(args)], capture_output=True, encoding="utf-8", timeout=240)
        assert out.returncode == 0, out.stderr[-3000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        print(json.dumps(cls.got, indent=1), file=sys.stderr)

    def test_hidden_pages_ask_at_most_once_a_minute(self):
        minutes = HIDDEN_S * FAST / 60          # 2.5 of the pages' minutes
        for page, asked in self.got["hidden"].items():
            for path, n in asked.items():
                self.assertLessEqual(n, int(minutes) + 1, f"{page} asked {path} {n} times while hidden: {asked}")

    def test_shown_pages_do_poll(self):
        # The test is sensitive: the same span shown asks far more.
        self.assertGreaterEqual(self.got["shown"]["index"].get("/api/config", 0), 3, self.got["shown"])
        self.assertGreaterEqual(self.got["shown"]["session"].get("/api/room", 0), 10, self.got["shown"])
        shown = sum(sum(v.values()) for v in self.got["shown"].values())
        hidden = sum(sum(v.values()) for v in self.got["hidden"].values())
        self.assertLess(hidden * 5, shown, (self.got["shown"], self.got["hidden"]))

    def test_shown_again_they_catch_up_at_once(self):
        back = self.got["back"]
        # (/api/config is asked again only if its last ask is 30 s old.)
        for path in ("/api/sessions", "/api/restart/drain"):
            self.assertIn(path, back["index"], back)
        self.assertIn("/api/room", back["session"], back)


if __name__ == "__main__":
    unittest.main()

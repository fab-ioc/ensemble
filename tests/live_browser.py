"""A headless Chrome driven step by step from Python, over one Node process:
for tests that change the hub and look at several tabs in turn (P547 step 3).

``Browser(tmp)`` (``flags``: more of Chrome's own); ``tab(url, before="")`` opens a tab (``before``: a script run
first in every document of it; ``size``: its width and height, a phone's under
600) and returns its number; ``ev(tab, js)`` evaluates
(a promise is awaited); ``until(tab, js, s)`` waits for a true value and returns
how long it took; ``close(tab)``; ``quit()``."""
from __future__ import annotations

import base64
import json
import shutil
import subprocess
import time
from pathlib import Path

from tests import chrome_profile

NODE = shutil.which("node")

_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const A = JSON.parse(process.argv[process.argv.length - 1]);
(async () => {
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + chromeProfile(A), '--no-first-run',
    '--no-default-browser-check', '--disable-gpu', '--window-size=1400,900', ...(A.flags || []), 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const end = code => { try { ch.kill(); } catch (e) {} process.exit(code); };
  const wsUrl = await new Promise((res, rej) => { let b = ''; ch.stderr.on('data', d => { b += d; const m = b.match(/DevTools listening on (ws:\S+)/); if (m) res(m[1]); });
    setTimeout(() => rej(new Error('no devtools')), 20000); });
  const ws = new WebSocket(wsUrl); await new Promise((r, j) => { ws.onopen = r; ws.onerror = j; });
  let id = 0; const waits = new Map(), tabs = new Map(); let n = 0;
  ws.onmessage = ev => { const m = JSON.parse(ev.data); const w = m.id && waits.get(m.id); if (w) { waits.delete(m.id); m.error ? w.j(new Error(m.error.message)) : w.r(m.result); } };
  const send = (method, params = {}, sessionId) => new Promise((r, j) => { const i = ++id; waits.set(i, { r, j }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); });
  const DO = {
    async tab({ url, before, size }) {
      const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
      const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
      await send('Page.enable', {}, sessionId);
      if (size) await send('Emulation.setDeviceMetricsOverride', { width: size[0], height: size[1], deviceScaleFactor: 1, mobile: size[0] < 600 }, sessionId);
      if (before) await send('Page.addScriptToEvaluateOnNewDocument', { source: before }, sessionId);
      await send('Page.navigate', { url }, sessionId);
      tabs.set(++n, { targetId, sessionId });
      return n;
    },
    async ev({ tab, js }) {
      const r = await send('Runtime.evaluate', { expression: js, awaitPromise: true, returnByValue: true }, tabs.get(tab).sessionId);
      if (r.exceptionDetails) throw new Error(js.slice(0, 200) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 400));
      return r.result.value;
    },
    async shot({ tab }) { return (await send('Page.captureScreenshot', { format: 'png' }, tabs.get(tab).sessionId)).data; },
    async downloads({ folder }) { await send('Browser.setDownloadBehavior', { behavior: 'allow', downloadPath: folder }); return true; },
    async close({ tab }) { await send('Target.closeTarget', { targetId: tabs.get(tab).targetId }); tabs.delete(tab); return true; },
  };
  let buf = '', chain = Promise.resolve();
  process.stdin.on('data', d => {
    buf += d;
    for (let i; (i = buf.indexOf('\n')) >= 0;) {
      const m = JSON.parse(buf.slice(0, i)); buf = buf.slice(i + 1);
      chain = chain.then(() => DO[m.do](m)).then(v => ({ v }), e => ({ error: String(e.message || e) }))
        .then(o => process.stdout.write(JSON.stringify(o) + '\n'));
    }
  });
  process.stdin.on('end', () => end(0));
  process.stdout.write('{"v":"up"}\n');
})().catch(e => { console.error(e.stack || String(e)); process.exit(1); });
"""


class Browser:
    def __init__(self, tmp: str, flags: tuple[str, ...] = ()):
        args = {**chrome_profile.node_args(), "tmp": tmp, "flags": list(flags)}
        self.p = subprocess.Popen([NODE, "-e", _JS, json.dumps(args)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, encoding="utf-8")
        self._answer()

    def _answer(self):
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError("the browser ended")
        a = json.loads(line)
        if "error" in a:
            raise RuntimeError(a["error"])
        return a.get("v")

    def _do(self, what: str, **kw):
        self.p.stdin.write(json.dumps({"do": what, **kw}) + "\n")
        self.p.stdin.flush()
        return self._answer()

    def tab(self, url: str, before: str = "", size: tuple[int, int] | None = None) -> int:
        return self._do("tab", url=url, before=before, size=size)

    def shot(self, tab: int, path) -> None:
        """The tab as it is on screen, as a PNG at ``path``."""
        Path(path).write_bytes(base64.b64decode(self._do("shot", tab=tab)))

    def downloads(self, folder) -> None:
        """What a page downloads from now on is saved in ``folder``."""
        self._do("downloads", folder=str(folder))

    def ev(self, tab: int, js: str):
        return self._do("ev", tab=tab, js=js)

    def until(self, tab: int, js: str, s: float = 20.0) -> float:
        t = time.monotonic()
        last = None
        while time.monotonic() - t < s:
            try:
                if self.ev(tab, js):
                    return time.monotonic() - t
                last = None
            except RuntimeError as e:
                last = e
            time.sleep(0.1)
        raise AssertionError(f"not within {s} s: {js[:200]} ({last})")

    def close(self, tab: int) -> None:
        self._do("close", tab=tab)

    def quit(self) -> None:
        try:
            self.p.stdin.close()
            self.p.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            self.p.kill()
        self.p.stdout.close()

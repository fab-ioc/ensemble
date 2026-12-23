"""P515: a hub has no name of its own; it is shown by its person's name. In
headless Chrome over CDP against a hub in a thread serving the pages, with
the Experimental switch on:

* Hub Settings › Experimental has no Hub name field (nor its hint);
* a project's settings show its collaboration channel's hubs as their
  persons: "Connected with Dana Example, Owner Example · Linux, Owner
  Example · Mac" (the machine only for the person with two hubs), and its
  Leave… dialog names them the same way;
* the project's ⋯ menu says "with" the same names;
* the page threw nothing meanwhile.

Screenshots go to $ENSEMBLE_SHOTS when it is set. Skipped without Node or Chrome.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import experimental  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests import chrome_profile  # noqa: E402

NODE = shutil.which("node")

# This hub's person is Sam; Owner Example has two hubs in the channel, Dana one.
PEERS = [{"name": "Dana Example", "hub": "Mac hub", "label": "Dana Example"},
         {"name": "Owner Example", "hub": "Linux hub", "label": "Owner Example · Linux"},
         {"name": "Owner Example", "hub": "Mac hub", "label": "Owner Example · Mac"}]

CDP_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function launch() {
  const udd = chromeProfile(A);
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + udd, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--hide-scrollbars', '--window-size=1280,1000', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const ws = await new Promise((res, rej) => {
    let buf = ''; ch.stderr.on('data', d => { buf += d; const m = buf.match(/DevTools listening on (ws:\S+)/); if (m) res(m[1]); });
    ch.on('exit', c => rej(new Error('chrome exited ' + c))); setTimeout(() => rej(new Error('no devtools ' + buf)), 20000);
  });
  return { ch, ws };
}
class Cdp {
  constructor(url) { this.url = url; this.id = 0; this.waits = new Map(); this.errors = []; }
  open() { return new Promise((res, rej) => { this.ws = new WebSocket(this.url); this.ws.onopen = () => res(); this.ws.onerror = e => rej(e);
    this.ws.onmessage = ev => { const m = JSON.parse(ev.data);
      if (m.method === 'Runtime.exceptionThrown') this.errors.push(JSON.stringify(m.params.exceptionDetails).slice(0, 600));
      if (m.id && this.waits.has(m.id)) { const w = this.waits.get(m.id); this.waits.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } }; }); }
  send(method, params = {}, sessionId) { const id = ++this.id; return new Promise((res, rej) => { this.waits.set(id, { res, rej }); this.ws.send(JSON.stringify({ id, method, params, sessionId })); }); }
}
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
  await c.send('Page.enable', {}, sessionId);
  await c.send('Runtime.enable', {}, sessionId);
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 1000, deviceScaleFactor: 1, mobile: false }, sessionId);
  const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
  const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
  // A picture of one element (and a margin), when shots are asked for.
  const shot = async (name, sel) => {
    if (!A.shots) return;
    const r = await evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return null; const b = e.getBoundingClientRect(); return { x: Math.max(0, b.left - 8), y: Math.max(0, b.top - 8), width: b.width + 16, height: b.height + 16 }; })()`);
    const p = r ? { format: 'png', clip: { ...r, scale: 1 } } : { format: 'png' };
    const s = await c.send('Page.captureScreenshot', p, sessionId);
    fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(s.data, 'base64'));
  };
  await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;' }, sessionId);
  await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
  await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 0 && window.ensBooted === true', 30000);
  await until('!!PREFS && PREFS.experimentalOn === true');

  // Hub Settings › Experimental.
  await evalIn(`(() => { openSettings('experimental'); return 0; })()`);
  await until(`(() => { const s = document.getElementById('settings-experimental'); return !!s && getComputedStyle(s).display !== 'none' && !document.getElementById('pref-experimental-on').hidden; })()`);
  await sleep(300);
  out.settings = await evalIn(`(() => { const s = document.getElementById('settings-experimental');
    s.scrollIntoView({ block: 'start' });
    return { hubField: !!document.getElementById('pref-hub-name'), text: s.innerText,
             labels: [...s.querySelectorAll('label')].map(l => l.textContent.trim()) }; })()`);
  await sleep(200);
  await shot('settings-experimental', '#settings-experimental');
  await evalIn(`(() => { closeSettings && closeSettings(); return 0; })()`).catch(() => {});

  // A project in a collaboration channel with three other hubs.
  const fake = `(() => { const pj = projectById(${JSON.stringify(A.pid)});
    pj.slackChannel = { id: 'C000TEST01', name: 'made-up', workspace: 'example.slack.com', url: 'https://example.slack.com/archives/C000TEST01', setAt: 1795000000,
      status: { state: 'ok', since: 0, lastOk: Date.now() / 1000, lastTry: Date.now() / 1000, name: 'made-up', peers: ${JSON.stringify(A.peers)} } };
    return 1; })()`;
  await evalIn(fake);
  evalIn(`projSettings(${JSON.stringify(A.pid)})`).catch(() => {});
  await until(`(() => { const d = document.getElementById('modal'); return !!d && d.open && d.classList.contains('ps-dlg') && !!d.querySelector('.ps-peers'); })()`);
  await sleep(300);
  out.connected = await evalIn(`document.querySelector('#modal .ps-peers').textContent.trim()`);
  await evalIn(`(() => { const p = document.querySelector('#modal .ps-peers'); p.closest('.ps-row, div').setAttribute('data-shot', 'conn'); p.scrollIntoView({ block: 'center' }); return 1; })()`);
  await sleep(200);
  await shot('connected-with-row', '[data-shot="conn"]');
  await shot('project-settings', '#modal');
  // Its Leave… names them the same way.
  await evalIn(`(() => { const b = document.querySelector('#modal [data-ps-act="leave"]'); if (b) b.click(); return !!b; })()`);
  out.leave = await until(`(() => { const d = document.getElementById('modal'); return d && d.open && !d.classList.contains('ps-dlg') && d.innerText.includes('Leave') ? d.innerText : null; })()`).catch(e => 'none: ' + e.message);
  await evalIn(`(() => { const d = document.getElementById('modal'); if (d && d.open) d.close(); return 1; })()`);
  await sleep(200);
  // The ⋯ menu's "with" line, drawn by the page's own helper.
  out.menuWith = await evalIn(`(() => { return typeof slackPeersWords === 'function' ? slackPeersWords(${JSON.stringify(A.peers)}) : null; })()`);
  out.errors = c.errors;
  console.log(JSON.stringify(out));
  ch.kill();
  process.stdout.write('', () => process.exit(0));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class NoHubNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-hn-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        root = base / "EnsembleProjects"
        root.mkdir()
        (base / "transcripts").mkdir()
        (base / "cs").mkdir()
        (state / "settings.json").write_text(json.dumps({experimental.SETTING: True, "hubName": "Studio"}))
        cls.patches = [
            mock.patch.object(dashboard, "PROJECTS_ROOT", root),
            mock.patch.object(dashboard, "DASHBOARD_DIR", state),
            mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
            mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
            mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
            mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
            mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
            mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(experimental, "allowed", lambda: True),
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)
        ok, proj, _ = dashboard.register_project("Made-up")
        assert ok, proj
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name,
                "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "pid": proj["id"], "peers": PEERS, "shots": shots}
        script = base / "no_hub_name_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        cls.saved = json.loads((state / "settings.json").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def test_settings_has_no_hub_name(self):
        s = self.got["settings"]
        self.assertFalse(s["hubField"])
        self.assertNotIn("Hub name", s["text"])
        self.assertNotIn("Says which hub sent something", s["text"])
        # the rest of the section is there (#439: the channel-read interval went; Slack Router reads it)
        self.assertIn("Experimental features", s["labels"])
        self.assertNotIn("Read collaboration channels every", s["labels"])
        self.assertNotIn("Hub name", s["labels"])

    def test_a_hub_name_saved_before_stays_on_disk_unread(self):
        self.assertEqual(self.saved.get("hubName"), "Studio")
        self.assertNotIn("hubName", dashboard.settings_for_page())

    def test_connected_with_names_the_persons(self):
        self.assertEqual(self.got["connected"], "Connected with Dana Example, Owner Example · Linux, Owner Example · Mac")
        self.assertNotIn("hub", self.got["connected"].lower().replace("other hub", ""))

    def test_leave_and_the_menu_name_them_the_same_way(self):
        self.assertIn("Dana Example, Owner Example · Linux, Owner Example · Mac", self.got["leave"])
        self.assertNotIn("Mac hub", self.got["leave"])
        self.assertEqual(self.got["menuWith"], "Dana Example, Owner Example · Linux, Owner Example · Mac")

    def test_the_page_threw_nothing(self):
        self.assertEqual(self.got["errors"], [])


if __name__ == "__main__":
    unittest.main()

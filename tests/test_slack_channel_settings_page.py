"""#439: real screenshots of a project's collaboration channel in its settings,
read by Slack Router: the row and the Change dialog while Slack Router reads
well, cannot read Slack, or is off; and Hub Settings › Experimental with no
interval. Run with ENSEMBLE_SHOTS=<folder>."""

from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import experimental  # noqa: E402
import service_hub  # noqa: E402
from tests import chrome_profile
from tests.test_top_bar import CDP_JS as TOP_BAR_JS, CHROME, NODE

SHOTS = os.environ.get("ENSEMBLE_SHOTS", "")
CHAN = "C0123ABCD"
CDP_JS = TOP_BAR_JS[:TOP_BAR_JS.index("// What the bar shows")] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
  await c.send('Page.enable', {}, sessionId);
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 1400, deviceScaleFactor: 1, mobile: false }, sessionId);
  const evaluate = async (expression) => {
    const result = await c.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }, sessionId);
    if (result.exceptionDetails) throw new Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const waitFor = async (expression, ms = 20000) => {
    const end = Date.now() + ms;
    while (Date.now() < end) { if (await evaluate(expression)) return; await sleep(120); }
    throw new Error('Timed out: ' + expression);
  };
  const shot = async (sel, out) => {
    const r = await evaluate(`(() => { const b = document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect();
      return { x: b.x, y: b.y, width: b.width, height: b.height }; })()`);
    const image = await c.send('Page.captureScreenshot', { format: 'png', clip: { ...r, scale: 1 } }, sessionId);
    fs.writeFileSync(out, Buffer.from(image.data, 'base64'));
  };
  await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
  await waitFor('typeof PROJECTS !== "undefined" && !!PROJECTS && !!PREFS && typeof projectById === "function" && !!projectById(' + JSON.stringify(A.pid) + ')', 30000);
  const out = {};
  if (A.hub) {
    await evaluate("openSettings('experimental')");
    await waitFor("!!document.querySelector('#settings-experimental') && document.querySelector('#settings-experimental').offsetHeight > 0");
    out.interval = await evaluate("!!document.querySelector('#pref-slack-poll')");
    await shot('#settings-experimental', A.prefix + '-hub-settings.png');
    ch.kill('SIGTERM');
    return out;
  }
  evaluate('projSettings(' + JSON.stringify(A.pid) + ')');
  await waitFor("!!document.querySelector('[data-ps-act=slack]')");
  await sleep(300);
  out.row = await evaluate("document.querySelector('[data-ps-act=slack]').closest('.ps-row, .ps-set, tr, li, div').textContent.replace(/\\s+/g, ' ').trim()");
  await evaluate(`(() => { const b = document.querySelector('[data-ps-act=slack]');
    let r = b.parentElement; while (r && !r.textContent.includes('Kind')) { r.id = r.id || ''; if (r.parentElement.textContent.includes('Kind')) break; r = r.parentElement; }
    r.id = 'shot-row'; r.scrollIntoView({ block: 'center' }); })()`);
  await sleep(200);
  await shot('#shot-row', A.prefix + '-row.png');
  await evaluate("document.querySelector('[data-ps-act=slack]').click()");
  await waitFor("!!document.querySelector('#slack-channel-in')");
  await sleep(300);
  out.dialog = await evaluate("document.querySelector('#slack-channel-in').closest('dialog').textContent.replace(/\\s+/g, ' ').trim()");
  await shot('dialog[open]:has(#slack-channel-in)', A.prefix + '-dialog.png');
  ch.kill('SIGTERM');
  return out;
}
main().then(x => { console.log(JSON.stringify(x)); process.stdout.write('', () => process.exit(0)); }).catch(e => { console.error(e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME and SHOTS, "set ENSEMBLE_SHOTS and install Node + Chrome")
class SlackChannelSettingsScreenshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ed439-channel-")
        self.addCleanup(tmp.cleanup)
        self.base = base = Path(tmp.name)
        state = base / "state"
        state.mkdir()
        for folder in ("root", "transcripts", "cs", "rooms"):
            (base / folder).mkdir()
        self.out = Path(SHOTS)
        self.out.mkdir(parents=True, exist_ok=True)
        patches = [
            mock.patch.object(dashboard, "PROJECTS_ROOT", base / "root"),
            mock.patch.object(dashboard, "DASHBOARD_DIR", state),
            mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
            mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
            mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
            mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
            mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
            mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard, "load_sessions", lambda *a, **k: []),
            mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            mock.patch.object(experimental, "allowed", lambda: True),
            mock.patch.object(experimental, "enabled", lambda: dashboard.load_settings().get("experimental") is True),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        (state / "settings.json").write_text(json.dumps({"experimental": True}), encoding="utf-8")
        ok, proj, why = dashboard.register_project(str(base / "root" / "acme"), name="Acme")
        self.assertTrue(ok, why)
        self.pid = proj["id"]
        ok, why = dashboard._set_project_metas(self.pid, {"slackChannel": {
            "id": CHAN, "name": "acme-review", "workspace": "acme.slack.com",
            "url": f"https://acme.slack.com/archives/{CHAN}", "setAt": time.time() - 86400}})
        self.assertTrue(ok, why)
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        server.daemon_threads = True
        server.handle_error = lambda *a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}"

    def router(self, state: dict) -> None:
        d = service_hub._hub_dir("slack-router")
        d.mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def run_page(self, prefix: str, hub: bool = False) -> dict:
        args = {**chrome_profile.node_args(), "tmp": str(self.base), "base": self.url, "pid": self.pid,
                "prefix": str(self.out / prefix), "hub": hub}
        script = self.base / "channel_settings_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        r = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def test_the_channel_as_slack_router_reads_it(self):
        now = time.time()
        self.router({"on": True, "lastOkAt": now - 180, "lastCheck": {"at": now - 180}})
        got = self.run_page("ok")
        self.assertIn("#acme-review · read 3 min ago", got["row"])
        self.assertIn("Slack Router reads this channel through your own Claude Slack connector", got["dialog"])
        self.assertNotIn("every", got["dialog"])
        self.router({"on": True, "down": True, "downSince": now - 3600, "lastOkAt": now - 3600,
                     "lastCheck": {"at": now - 60, "error": "Claude's Slack connector needs-auth: sign in again"}})
        got = self.run_page("down")
        self.assertIn("not signed in", got["row"])
        self.assertIn("Sign in again in claude.ai › Settings › Connectors. Slack Router tries again at its next check.",
                      got["dialog"])
        self.router({"on": False})
        got = self.run_page("off")
        self.assertIn("not read", got["row"])
        self.assertIn("Not read: Slack Router is off. Switch it on in Settings › Experimental › Services.", got["dialog"])
        got = self.run_page("hub", hub=True)
        self.assertFalse(got["interval"])


if __name__ == "__main__":
    unittest.main()

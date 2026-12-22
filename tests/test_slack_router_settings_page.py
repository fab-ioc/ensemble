"""Build a real dashboard screenshot showing the shipped Slack Router Service."""

from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import experimental  # noqa: E402
import service_hub  # noqa: E402
from tests import chrome_profile
from tests.test_top_bar import CDP_JS as TOP_BAR_JS, CHROME, NODE

SHOTS = os.environ.get("ENSEMBLE_SHOTS", "")
CDP_JS = TOP_BAR_JS[:TOP_BAR_JS.index("// What the bar shows")] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
  await c.send('Page.enable', {}, sessionId);
  await c.send('Emulation.setDeviceMetricsOverride', { width: 1728, height: 1117, deviceScaleFactor: 1, mobile: false }, sessionId);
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
  await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
  await waitFor('typeof PROJECTS !== "undefined" && !!PROJECTS && !!PREFS', 30000);
  await evaluate("openSettings('experimental')");
  const experimentalOn = await evaluate("document.querySelector('#pref-experimental').checked");
  if (!experimentalOn) await evaluate("document.querySelector('#pref-experimental').click()");
  await waitFor("document.querySelector('#pref-experimental').checked");
  await waitFor("!!document.querySelector('#pref-services .svc-pref[data-svc=slack-router]')");
  const title = await evaluate("document.querySelector('.svc-pref[data-svc=slack-router] .svc-pref-title').textContent.trim()");
  const on = await evaluate("document.querySelector('[data-svc-switch=slack-router]').checked");
  const status = await evaluate("document.querySelector('.svc-pref[data-svc=slack-router] .svc-pref-st').textContent");
  if (title !== 'Slack Router' || on || !status.includes('Off: no checks.')) throw new Error('Expected the shipped Slack Router row off by default');
  const image = await c.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true }, sessionId);
  fs.writeFileSync(A.out, Buffer.from(image.data, 'base64'));
  ch.kill('SIGTERM');
  return { title, on, screenshot: A.out };
}
main().then(x => { console.log(JSON.stringify(x)); process.stdout.write('', () => process.exit(0)); }).catch(e => { console.error(e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME and SHOTS, "set ENSEMBLE_SHOTS and install Node + Chrome")
class SlackRouterSettingsScreenshot(unittest.TestCase):
    def test_settings_experimental_services_shows_slack_router(self):
        tmp = tempfile.TemporaryDirectory(prefix="ed438-slack-router-")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        state = base / "state"
        state.mkdir()
        for folder in ("root", "transcripts", "cs", "rooms"):
            (base / folder).mkdir()
        out_dir = Path(SHOTS)
        out_dir.mkdir(parents=True, exist_ok=True)
        image_path = out_dir / "settings-experimental-services.png"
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
        (state / "settings.json").write_text(json.dumps({"theme": "paper", "experimental": True}), encoding="utf-8")
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        server.daemon_threads = True
        server.handle_error = lambda *a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        args = {
            **chrome_profile.node_args(),
            "tmp": str(base),
            "shots": str(out_dir),
            "base": f"http://127.0.0.1:{server.server_address[1]}",
            "out": str(image_path),
        }
        script = base / "slack_router_settings_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        result = subprocess.run(
            [NODE, str(script), json.dumps(args)], capture_output=True,
            encoding="utf-8", timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertTrue(image_path.is_file())


if __name__ == "__main__":
    unittest.main()

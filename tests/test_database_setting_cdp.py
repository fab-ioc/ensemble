"""#491 (P550): Settings › Experimental › Database in headless Chrome over CDP,
against a hub in a thread. How the writing stands is planted (state_db.health);
the switch, the buttons and their endpoints are the hub's own.

* the four drawn states: off, the same, differences, stopped;
* what they say in the states not drawn, and that nothing false is said;
* the switch on, off and refused; Check now; Start again;
* files that look lost: Start again asks first, and Cancel sends nothing;
* the page fits a phone; it threw nothing.

Screenshots go to $ENSEMBLE_SHOTS when it is set. Skipped without Node or Chrome.
"""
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

import chatroom
import dashboard
import experimental
import state_db
from tests import chrome_profile
from tests.test_no_hub_name_cdp import CDP_JS as BASE_JS, CHROME, NODE

# The launch and the CDP client are that file's; the walk is this one's.
CDP_JS = BASE_JS[:BASE_JS.index("async function main()")] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
  await c.send('Page.enable', {}, sessionId);
  await c.send('Runtime.enable', {}, sessionId);
  const size = (width, height, mobile) => c.send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile }, sessionId);
  await size(1280, 1000, false);
  await c.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'light' }] }, sessionId);
  const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
  const until = async (expr, ms = 15000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(50); } throw new Error('timeout: ' + expr); };
  const shot = async (name) => {
    if (!A.shots) return;
    const clip = await evalIn(`(() => { const b = document.getElementById('settings-experimental').getBoundingClientRect(), l = document.querySelector('#pref-experimental-on h5:nth-of-type(2)').getBoundingClientRect(); return { x: Math.max(0, b.left - 16), y: Math.max(0, b.top - 8), width: b.width + 32, height: l.top - b.top + 4, scale: 1 }; })()`);
    const s = await c.send('Page.captureScreenshot', { format: 'png', clip }, sessionId);
    fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(s.data, 'base64'));
  };
  const plant = st => fetch(A.base + '/test/plant', { method: 'POST', body: JSON.stringify(st) });
  const calls = async () => (await fetch(A.base + '/test/calls')).json();
  const $ = id => `document.getElementById('pref-database${id}')`;
  const look = () => evalIn(`(() => { const st = ${$('-st')}, b = ${$('-do')}; return {
    on: ${$('')}.checked, shown: !st.hidden, warn: st.classList.contains('warn'), text: st.querySelector('p').textContent,
    bold: (st.querySelector('b') || {}).textContent || '', button: b.hidden ? '' : b.textContent, inactive: b.getAttribute('aria-disabled') === 'true',
    ask: !${$('-ask')}.hidden, focus: document.activeElement && document.activeElement.id }; })()`);
  const click = id => evalIn(`(${$(id)}.click(), 1)`);
  // The planted state on the page, by the page's own read.
  const see = async (st) => { await plant(st); await evalIn('dbLoad()'); return look(); };

  await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;' }, sessionId);
  await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
  await until('window.ensBooted === true && !!PREFS && PREFS.experimentalOn === true', 30000);
  await evalIn(`(openSettings('experimental'), 1)`);
  await until(`(() => { const e = ${$('')}; return !!e && e.getClientRects().length > 0; })()`);

  out.off = await look();
  await shot('1-off');
  // On: the first read after the switch shows it, with no other push.
  await plant(A.states.copying);
  await click('');
  await until(`!${$('-st')}.hidden`);
  out.on = { ...await look(), calls: await calls() };
  // It moves on by itself: read again soon while it runs.
  await plant(A.states.same);
  await until(`${$('-st')}.textContent.includes('are the same')`, 5000);
  out.same = await look();
  await shot('2-same');
  out.states = {};
  for (const k of A.plain) out.states[k] = await see(A.states[k]);
  out.differences = await see(A.states.differences);
  await shot('3-differences');

  // Check now: the button keeps its place and the focus, and is inactive meanwhile.
  await evalIn(`(${$('-do')}.focus(), 1)`);
  await click('-do');
  await until(`${$('-do')}.getAttribute('aria-disabled') === 'true' && !DB.busy`);
  out.checking = await look();
  await click('-do');           // inactive: sends nothing
  await sleep(200);
  out.checkCalls = await calls();
  // Refused: said, and the line stays.
  await see(A.states.same);
  await plant({ ...A.states.same, refuse: true });
  await click('-do');
  await until(`document.body.innerText.includes('Not checked: Nothing is being written')`);
  out.refusedCheck = await look();

  out.stopped = await see(A.states.stopped);
  await evalIn('(document.activeElement.blur(), 1)');
  await shot('4-stopped');
  await click('-do');
  await until(`!DB.busy && ${$('-st')}.textContent.includes('Bringing')`);
  out.started = { ...await look(), calls: await calls() };

  // Files that look lost: asked first.
  out.lost = await see(A.states.lost);
  await click('-do');
  out.asked = await look();
  await shot('5-lost-asked');
  await click('-wait');
  out.cancelled = { ...await look(), calls: await calls() };
  await click('-do');
  await click('-right');
  await until(`!DB.busy && ${$('-st')}.textContent.includes('Bringing')`);
  out.right = { ...await look(), calls: await calls() };

  // A phone.
  await size(390, 844, true);
  await sleep(300);
  out.phone = {};
  for (const k of ['same', 'stopped', 'lost']) {
    await see(A.states[k]);
    if (k === 'lost') await click('-do');
    out.phone[k] = await evalIn(`(() => { const all = [${$('-st')}, ${$('-do')}, ${$('-ask')}, ${$('-hint')}, ${$('-right')}].filter(e => e.getClientRects().length);
      return { n: all.length, right: Math.max(...all.map(e => e.getBoundingClientRect().right)), left: Math.min(...all.map(e => e.getBoundingClientRect().left)),
               over: all.some(e => e.scrollWidth > e.clientWidth + 1), wide: innerWidth }; })()`);
    await shot('phone-' + k);
  }
  await size(1280, 1000, false);

  // Off again, then a switch the hub refuses.
  await see(A.states.same);
  await click('');
  await until(`${$('-st')}.hidden`);
  out.offAgain = { ...await look(), saved: await (await fetch(A.base + '/test/saved')).json() };
  await plant({ ...A.states.same, notAllowed: true });
  await click('');
  await until(`!${$('')}.checked`);
  await sleep(200);
  out.refused = await look();
  out.errors = c.errors;
  console.log(JSON.stringify(out));
  ch.kill();
  process.exit(0);
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def states() -> dict:
    """Times are today's, or the day a run just after midnight falls on."""
    now = time.time()
    day = list(time.localtime(now))
    at = lambda h, m: time.mktime((*day[:3], h, m, 0, 0, 0, -1))        # noqa: E731
    copy = {"at": now - 9e5, "file": "x"}
    check = {"at": at(3, 12), "seconds": 9.0, "same": 2762, "notCompared": 0, "chats": 1210, "differences": 0, "shown": []}
    diff = {**check, "differences": 2}
    full = {"at": at(14, 2), "reason": "OSError: [Errno 28] No space left on device", "told": True}
    lost = {"at": at(14, 2), "reason": "projects.json is gone", "lost": True, "told": True}
    return {
        "copying": {"state": "copying"},
        "filling": {"state": "filling", "copy": copy},
        "history": {"state": "filling", "copy": copy, "import": {"files": 2821, "done": 1240}},
        "catching": {"state": "catching up", "copy": copy},
        "fresh": {"state": "on", "copy": copy},
        "in use": {"state": "on", "copy": copy, "lastCheck": {**check, "chats": 1207, "notCompared": 3}, "cleanSince": 1.0},
        "one in use": {"state": "on", "copy": copy, "lastCheck": {**check, "chats": 1, "notCompared": 1}, "cleanSince": 1.0},
        "ended": {"state": "off"},
        "same": {"state": "on", "copy": copy, "lastCheck": check, "cleanSince": check["at"]},
        "differences": {"state": "on", "copy": copy, "lastCheck": {**diff, "told": True}},
        "one, not told": {"state": "on", "copy": copy, "lastCheck": {**diff, "differences": 1}},
        "stopped": {"state": "stopped", "copy": copy, "stopped": full},
        "stopped, not told": {"state": "stopped", "stopped": {
            "at": full["at"], "reason": "sqlite3.OperationalError: <b>disk I/O error</b>"}},
        "lost": {"state": "stopped", "copy": copy, "stopped": lost},
    }


PLAIN = ["filling", "history", "catching", "fresh", "in use", "one in use", "ended", "one, not told", "stopped, not told"]


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class DatabaseSettingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-db-", ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name)
        state = base / "state"
        for d in (state, base / "EnsembleProjects", base / "transcripts", base / "cs"):
            d.mkdir()
        (state / "settings.json").write_text(json.dumps({experimental.SETTING: True}))
        calls: list = []
        now: dict = {"state": "off"}

        def health(_dir):
            return {k: v for k, v in now.items() if k not in ("refuse", "notAllowed")}

        def check():
            if now.get("refuse"):
                return False
            calls.append("check")
            now["state"] = "checking"
            return True

        def start(_dir, _tell):
            calls.append("start")
            now.clear()
            now.update(state="starting")
            return ""

        class Handler(dashboard.Handler):
            """The hub's pages, and three addresses for the walk."""

            def _agent_peer(self):
                return ""

            def log_message(self, *a, **k):
                pass

            def do_GET(self):
                if self.path == "/test/calls":
                    return self._send_json(200, calls)
                if self.path == "/test/saved":
                    return self._send_json(200, dashboard.load_settings()["database"])
                return super().do_GET()

            def do_POST(self):
                if self.path == "/test/plant":
                    st = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    now.clear()
                    now.update(st)
                    return self._send_json(200, {})
                return super().do_POST()

        for p in (
            mock.patch.object(dashboard, "PROJECTS_ROOT", base / "EnsembleProjects"),
            mock.patch.object(dashboard, "DASHBOARD_DIR", state),
            mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
            mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
            mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
            mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
            mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
            mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(experimental, "allowed", lambda: not now.get("notAllowed")),
            mock.patch.object(state_db, "health", health),
            mock.patch.object(state_db, "check_now", check),
            mock.patch.object(state_db, "start_again", start),
            mock.patch.object(state_db, "switch", lambda on, *a, **k: calls.append(f"switch {on}")),
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ):
            p.start()
            cls.addClassCleanup(p.stop)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server.handle_error = lambda *a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "shots": shots, "states": states(), "plain": PLAIN,
                "base": f"http://127.0.0.1:{server.server_address[1]}"}
        script = base / "database_setting_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=120)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    def line(self, got, text, button, warn=False, bold=""):
        self.assertEqual((got["text"], got["button"], got["warn"], got["bold"], got["shown"]),
                         (text, button, warn, bold, True))

    def test_the_drawn_states(self):
        off = self.got["off"]
        self.assertEqual((off["on"], off["shown"]), (False, False))
        self.line(self.got["same"], "The database and the files are the same. Checked today at 03:12: 1,210 chats.", "Check now")
        two = "2 differences between the database and the files."
        self.line(self.got["differences"], f"{two} Checked today at 03:12. The hub keeps using the files, so nothing is "
                  "lost. The PO has the list.", "Check now", True, two)
        head = "Saving to the database stopped today at 14:02: the disk is full."
        self.line(self.got["stopped"], f"{head} Every save still goes to the files, so nothing is lost. The PO has been "
                  "told.", "Start again", True, head)

    def test_the_states_not_drawn(self):
        got = self.got["states"]
        self.line(got["filling"], "Filling the database from the files.", "")
        self.line(got["history"], "Filling the database from the files: 1,240 of 2,821.", "")
        self.line(got["catching"], "Bringing the database up to date with the files.", "")
        self.line(got["fresh"], "Every save goes to the database too. It is compared with the files every night.", "Check now")
        self.line(got["in use"], "No differences found. Checked today at 03:12: 1,207 chats. 3 files were in use and not "
                  "compared.", "Check now")
        self.line(got["one in use"], "No differences found. Checked today at 03:12: 1 chat. 1 file was in use and not "
                  "compared.", "Check now")
        self.line(got["ended"], "Nothing is being saved to the database now.", "")
        # The PO is named only when told; a reason is text, never markup.
        one = "1 difference between the database and the files."
        self.line(got["one, not told"], f"{one} Checked today at 03:12. The hub keeps using the files, so nothing is lost.",
                  "Check now", True, one)
        head = "Saving to the database stopped today at 14:02: <b>disk I/O error</b>."
        self.line(got["stopped, not told"], f"{head} Every save still goes to the files, so nothing is lost.",
                  "Start again", True, head)

    def test_the_switch(self):
        self.assertTrue(self.got["on"]["on"])
        self.assertIn("full copy", self.got["on"]["text"])
        self.assertEqual(self.got["on"]["calls"], ["switch True"])
        off = self.got["offAgain"]
        self.assertEqual((off["on"], off["shown"], off["saved"]), (False, False, False))
        self.assertEqual((self.got["refused"]["on"], self.got["refused"]["shown"]), (False, False))

    def test_check_now(self):
        got = self.got["checking"]
        self.assertEqual((got["inactive"], got["button"], got["focus"]), (True, "Check now", "pref-database-do"))
        self.assertEqual(self.got["checkCalls"].count("check"), 1)
        self.assertIn("are the same", self.got["refusedCheck"]["text"])
        self.assertFalse(self.got["refusedCheck"]["inactive"])

    def test_start_again(self):
        self.assertEqual(self.got["started"]["calls"].count("start"), 1)
        self.assertFalse(self.got["started"]["ask"])

    def test_lost_files_are_asked_about(self):
        lost = self.got["lost"]
        self.assertNotIn("nothing is lost", lost["text"])
        self.assertIn("look lost or damaged (projects.json is gone)", lost["bold"])
        self.assertIn("still holds them", lost["text"])
        self.assertEqual((self.got["asked"]["ask"], self.got["asked"]["focus"]), (True, "pref-database-wait"))
        off = self.got["cancelled"]
        self.assertEqual((off["ask"], off["focus"], off["calls"].count("start")), (False, "pref-database-do", 1))
        self.assertEqual((self.got["right"]["ask"], self.got["right"]["calls"].count("start")), (False, 2))

    def test_it_fits_a_phone(self):
        for k, box in self.got["phone"].items():
            with self.subTest(k):
                self.assertGreaterEqual(box["left"], 0)
                self.assertLessEqual(box["right"], box["wide"])
                self.assertFalse(box["over"])

    def test_the_page_threw_nothing(self):
        self.assertEqual(self.got["errors"], [])


if __name__ == "__main__":
    unittest.main()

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
import db_lists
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

  // #494: where the lists are read from, on a wide page and on two phones.
  const rd = (key = 'lists') => evalIn(`(() => { const s = document.getElementById('pref-read-${key}'), st = document.getElementById('pref-read-${key}-st'),
      a = document.getElementById('pref-read-${key}-log'), all = [s, st, a, document.getElementById('pref-read-hint')].filter(e => e.getClientRects().length), cs = getComputedStyle(s);
    return { value: s.value, disabled: s.disabled, shown: !st.hidden, warn: st.classList.contains('warn'), text: st.querySelector('p').textContent,
      log: a.getClientRects().length > 0, height: s.getBoundingClientRect().height, font: parseFloat(cs.fontSize), focus: document.activeElement === s,
      right: Math.max(...all.map(e => e.getBoundingClientRect().right)), over: all.some(e => e.scrollWidth > e.clientWidth + 1),
      logHeight: a.getBoundingClientRect().height, gap: st.getBoundingClientRect().top - s.getBoundingClientRect().bottom,
      hint: document.getElementById('pref-read-hint').textContent,
      wide: innerWidth, page: document.documentElement.scrollWidth }; })()`);
  const lists = async (k) => { await see({ ...A.states[k === 'stopped' ? k : 'same'], lists: A.lists[k] }); return rd(); };
  out.rd = {};
  for (const k of Object.keys(A.lists)) { out.rd[k] = await lists(k); await shot('read-' + k); }
  await lists('differs');
  for (const theme of ['dark', 'dim', 'paper', 'contrast', 'fjord', 'intellij-dark', 'light']) {
    await evalIn(`(document.documentElement.dataset.theme = '${theme}', 1)`);
    if (A.shots) await sleep(300);
    await shot('read-theme-' + theme);
  }
  out.rdPhone = {};
  for (const w of [360, 390]) {
    await size(w, 844, true);
    await sleep(300);
    for (const k of ['equal', 'differs', 'refused']) { out.rdPhone[w + ' ' + k] = await lists(k); await shot('read-phone-' + w + '-' + k); }
  }
  await size(1280, 1000, false);
  // #495: the Inbox's own row, with its own state and words, beside the lists'.
  const boxes = async (k, l) => { await see({ ...A.states.same, lists: A.lists[l], inbox: A.lists[k] }); return { inbox: await rd('inbox'), lists: await rd() }; };
  out.inbox = {};
  for (const [k, l] of [['files', 'equal'], ['new', 'files'], ['equal', 'files'], ['differs', 'equal'], ['switching', 'database'], ['database', 'differs']]) { out.inbox[k] = await boxes(k, l); await shot('inbox-' + k); }
  out.inboxLog = await evalIn(`fetch(document.getElementById('pref-read-inbox-log').href).then(async r => [r.status, await r.text()])`);
  for (const w of [360, 390]) {
    await size(w, 844, true);
    await sleep(300);
    for (const k of ['equal', 'differs', 'refused']) { out.rdPhone['inbox ' + w + ' ' + k] = (await boxes(k, 'files')).inbox; await shot('inbox-phone-' + w + '-' + k); }
  }
  await size(1280, 1000, false);
  await plant({ ...A.states.same, lists: A.lists.files, inbox: A.lists.equal });
  await evalIn(`(() => { const s = document.getElementById('pref-read-inbox'); s.focus(); s.value = 'side'; s.dispatchEvent(new Event('change', { bubbles: true })); return 1; })()`);
  await until(`!RD_ROWS.some(r => r.choosing) && document.getElementById('pref-read-inbox-st').textContent.includes('The same as the files')`);
  out.inboxPicked = { ...await rd('inbox'), lists: (await rd()).value, saved: await (await fetch(A.base + '/test/reads?inbox')).json() };
  out.log = await evalIn(`fetch(document.getElementById('pref-read-lists-log').href).then(async r => [r.status, r.headers.get('content-type'), await r.text()])`);
  // Chosen: posted as it is picked. Database refused by the hub: the reason is said, the row goes back.
  const pick = v => evalIn(`(() => { const s = document.getElementById('pref-read-lists'); s.focus(); s.value = '${v}'; s.dispatchEvent(new Event('change', { bubbles: true })); return 1; })()`);
  await lists('files');
  await plant({ ...A.states.same, lists: A.lists.equal });
  await pick('side');
  await until(`!RD_ROWS.some(r => r.choosing) && document.getElementById('pref-read-lists-st').textContent.includes('The same as the files')`);
  out.picked = { ...await rd(), calls: await calls(), saved: await (await fetch(A.base + '/test/reads')).json() };
  await plant({ ...A.states.same, lists: A.lists.equal, refuseLists: true });
  await pick('database');
  await until(`!RD_ROWS.some(r => r.choosing) && document.getElementById('pref-read-lists').value === 'side' && document.body.innerText.includes('found 2 differences')`);
  out.refusedPick = await rd();
  await plant({ ...A.states.same, lists: A.lists.switching });
  await pick('database');
  await until(`!RD_ROWS.some(r => r.choosing) && document.getElementById('pref-read-lists-st').textContent.includes('Making a full copy')`);
  out.switchingPick = await rd();
  // It is asked often while it runs, so the end shows by itself.
  await plant({ ...A.states.same, lists: A.lists.database });
  await until(`document.getElementById('pref-read-lists-st').textContent.includes('Read from the database since')`, 5000);
  // Check now keeps the row's line.
  await click('-do');
  await until(`${$('-do')}.getAttribute('aria-disabled') === 'true' && !DB.busy`);
  out.afterCheck = await rd();

  // #496: the chats' row beside it, with a line and a setting of its own.
  out.chats = {};
  for (const k of ['new', 'equal', 'differs', 'database']) {
    await see({ ...A.states.same, lists: A.lists.files, chats: A.lists[k] });
    out.chats[k] = await rd('chats');
    out.chats[k].lists = await rd();
    await shot('read-chats-' + k);
  }
  await size(360, 844, true);
  await sleep(300);
  await see({ ...A.states.same, lists: A.lists.differs, chats: A.lists.differs });
  out.chatsPhone = await rd('chats');
  await shot('read-chats-phone');
  await size(1280, 1000, false);
  out.chatsLog = await evalIn(`(async () => { const a = document.getElementById('pref-read-chats-log'), r = await fetch(a.href);
    return [a.getAttribute('href'), r.status, await r.text()]; })()`);
  await see({ ...A.states.same, chats: A.lists.files });
  await plant({ ...A.states.same, chats: A.lists.equal });
  await evalIn(`(() => { const s = document.getElementById('pref-read-chats'); s.focus(); s.value = 'side'; s.dispatchEvent(new Event('change', { bubbles: true })); return 1; })()`);
  await until(`!RD_ROWS.some(r => r.choosing) && document.getElementById('pref-read-chats-st').textContent.includes('The same as the files')`);
  out.chatsPicked = { ...await rd('chats'), saved: await (await fetch(A.base + '/test/reads?of=chats')).json() };

  // Off again, then a switch the hub refuses.
  await see(A.states.same);
  await click('');
  await until(`${$('-st')}.hidden`);
  out.rdOff = await rd();
  out.offAgain = { ...await look(), saved: await (await fetch(A.base + '/test/saved')).json() };
  await plant({ ...A.states.same, notAllowed: true });
  await click('');
  await until(`!${$('')}.checked`);
  await sleep(200);
  out.refused = await look();
  out.errors = c.errors;
  // Wait for all of it: an exit cuts off what a full pipe has not taken yet.
  await new Promise(done => process.stdout.write(JSON.stringify(out) + "\n", done));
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


def lists() -> dict:
    """What /api/health says of the lists (db_lists.health), by the drawing's states."""
    day = list(time.localtime())[:3]
    at = lambda h, m: time.mktime((*day, h, m, 0, 0, 0, -1))        # noqa: E731
    since = time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
    side = {"since": since, "compared": 4812, "differences": 0, "at": at(9, 0)}
    differs = {**side, "differences": 2, "told": True}
    refused = {"at": at(9, 5), "why": "The nightly check found 2 differences between the database and the files."}
    done = {"at": at(9, 12), "copy": "x"}
    return {
        "files": {"from": "files"},
        "new": {"from": "side", "side": {}},
        "equal": {"from": "side", "side": side},
        "differs": {"from": "side", "side": differs},
        "refused": {"from": "side", "side": side, "refused": refused},
        "refused, differs": {"from": "side", "side": differs, "refused": refused},
        "switching": {"from": "side", "side": side, "switching": "copy"},
        "checking": {"from": "side", "side": side, "switching": "check"},
        "database": {"from": "database", "switched": done, "fellBack": 0},
        "files now": {"from": "database", "switched": done, "fellBack": 3,
                      "filesNow": "the last comparison found differences"},
        "stopped": {"from": "database", "switched": done, "fellBack": 3, "filesNow": "saving to the database stopped"},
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
        (state / "settings.json").write_text(json.dumps({experimental.SETTING: True, "database": False}))      # on by itself: a person switched it off
        calls: list = []
        now: dict = {"state": "off"}

        def health(_dir):
            return {k: v for k, v in now.items() if k not in ("refuse", "notAllowed", "lists", "inbox", "refuseLists")}

        def check():
            if now.get("refuse"):
                return False
            calls.append("check")
            now["state"] = "checking"
            return True

        def switch(_dir, _compare, _done):
            if now.get("refuseLists"):
                return "The nightly check found 2 differences between the database and the files."
            calls.append("lists")
            return ""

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
                if self.path == "/test/reads?inbox":
                    st = dashboard.load_settings()
                    return self._send_json(200, [st["readListsFrom"], st["readInboxFrom"]])
                if self.path == "/test/reads":
                    return self._send_json(200, dashboard.load_settings()["readListsFrom"])
                if self.path == "/test/reads?of=chats":
                    return self._send_json(200, dashboard.load_settings()["readChatsFrom"])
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
            mock.patch.object(db_lists, "health", lambda _dir, mode, c: now.get(c.key) or {"from": mode}),
            mock.patch.object(db_lists, "switch", switch),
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
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "shots": shots, "states": states(), "plain": PLAIN, "lists": lists(),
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

    def test_where_the_lists_are_read_from(self):
        got = self.got["rd"]
        same = "4,812 lists compared since 20 Dec"
        two = "the nightly check found 2 differences between the database and the files"
        for k, value, warn, log, text in (
                ("files", "files", False, False, None),
                ("new", "side", False, False, "Nothing was compared yet. That begins with the next list the hub makes."),
                ("equal", "side", False, False, f"The same as the files: {same}, no differences."),
                ("differs", "side", True, True, f"2 differences in {same}. The hub shows the files' answer, so nothing on "
                 "screen is wrong. The PO has the list."),
                ("refused", "side", True, False, f"Not switched to Database: {two}. The hub stays on Side by side."),
                ("refused, differs", "side", True, True, f"Not switched to Database: {two}. The hub stays on Side by side."),
                ("switching", "database", False, False, "Making a full copy of the hub’s data first. The files are read "
                 "until that is done."),
                ("checking", "database", False, False, "Checking that the database gives everything back as it is in the "
                 "files. The files are read until that is done."),
                ("database", "database", False, False, "Read from the database since today at 09:12. A full copy of the "
                 "hub's data was made first."),
                ("files now", "database", True, False, "Reading from the files for now: the last comparison found "
                 "differences. It goes back to the database by itself when that is right again."),
                ("stopped", "database", True, False, "Reading from the files for now: saving to the database stopped today "
                 "at 14:02. It goes back to the database by itself when that is right again.")):
            with self.subTest(k):
                r = got[k]
                self.assertEqual((r["value"], r["disabled"], r["shown"]), (value, False, text is not None))
                if text:
                    self.assertEqual((r["warn"], r["log"], r["text"], r["gap"]), (warn, log, text, 8))
                self.assertIn("Database is faster, and allowed only when the last check found no differences.", r["hint"])
        self.assertEqual((self.got["rdOff"]["value"], self.got["rdOff"]["disabled"], self.got["rdOff"]["shown"]),
                         ("files", True, False))

    def test_choosing_where(self):
        p = self.got["picked"]
        self.assertEqual((p["value"], p["saved"], p["focus"], p["calls"].count("lists")), ("side", "side", True, 0))
        self.assertEqual((self.got["refusedPick"]["value"], self.got["refusedPick"]["focus"]), ("side", True))
        self.assertEqual(self.got["switchingPick"]["value"], "database")
        self.assertIn("Read from the database since", self.got["afterCheck"]["text"])
        st, kind, text = self.got["log"]
        self.assertEqual((st, kind, text.endswith("None.\n")), (200, "text/plain; charset=utf-8", True))

    def test_the_inbox_has_its_own_row(self):
        got, same = self.got["inbox"], "4,812 chats compared since 20 Dec"
        for k, value, warn, log, text, beside in (
                ("files", "files", False, False, None, "side"),
                ("new", "side", False, False, "Nothing was compared yet. That begins with the next Inbox the hub makes.", "files"),
                ("equal", "side", False, False, f"The same as the files: {same}, no differences.", "files"),
                ("differs", "side", True, True, f"2 differences in {same}. The hub shows the files' answer, so nothing on "
                 "screen is wrong. The PO has the list.", "side"),
                ("switching", "database", False, False, "Making a full copy of the hub’s data first. The files are read "
                 "until that is done.", "database"),
                ("database", "database", False, False, "Read from the database since today at 09:12. A full copy of the "
                 "hub's data was made first.", "side")):
            with self.subTest(k):
                r = got[k]["inbox"]
                self.assertEqual((r["value"], r["disabled"], r["shown"]), (value, False, text is not None))
                if text:
                    self.assertEqual((r["warn"], r["log"], r["text"], r["gap"]), (warn, log, text, 8))
                self.assertEqual(got[k]["lists"]["value"], beside)
        p = self.got["inboxPicked"]
        self.assertEqual((p["value"], p["focus"], p["lists"], p["saved"]), ("side", True, "files", ["files", "side"]))
        st, text = self.got["inboxLog"]
        self.assertEqual((st, "in the Inbox" in text), (200, True))

    def test_the_chats_have_a_row_of_their_own(self):
        same = "4,812 chats compared since 20 Dec"
        for k, value, warn, text in (
                ("new", "side", False, "Nothing was compared yet. That begins with the next chat you open."),
                ("equal", "side", False, f"The same as the files: {same}, no differences."),
                ("differs", "side", True, f"2 differences in {same}. The hub shows the files' answer, so nothing on "
                 "screen is wrong. The PO has the list."),
                ("database", "database", False, "Read from the database since today at 09:12. A full copy of the "
                 "hub's data was made first.")):
            with self.subTest(k):
                r = self.got["chats"][k]
                self.assertEqual((r["value"], r["shown"], r["warn"], r["log"], r["text"]), (value, True, warn, warn, text))
                self.assertEqual((r["lists"]["value"], r["lists"]["shown"]), ("files", False), "the lists' row is its own")
        r = self.got["chatsPhone"]
        self.assertLessEqual(max(r["right"], r["page"]), r["wide"])
        self.assertFalse(r["over"])
        self.assertGreaterEqual(min(r["height"], r["logHeight"]), 44)
        href, status, text = self.got["chatsLog"]
        self.assertEqual((href, status), ("/api/database/differences?of=chats", 200))
        self.assertIn("chats", text)
        self.assertEqual((self.got["chatsPicked"]["value"], self.got["chatsPicked"]["saved"]), ("side", "side"))

    def test_the_row_fits_a_phone(self):
        for k, r in self.got["rdPhone"].items():
            with self.subTest(k):
                self.assertLessEqual(r["right"], r["wide"])
                self.assertLessEqual(r["page"], r["wide"])
                self.assertFalse(r["over"])
                self.assertGreaterEqual(r["height"], 44)
                self.assertGreaterEqual(r["font"], 16)
                self.assertEqual(r["log"], k.endswith("differs"))
                if r["log"]:
                    self.assertGreaterEqual(r["logHeight"], 44)

    def test_the_page_threw_nothing(self):
        self.assertEqual(self.got["errors"], [])


if __name__ == "__main__":
    unittest.main()

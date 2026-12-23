"""#443 (GitHub issue 76): Close project, in headless Chrome over CDP against a
hub in a thread serving the page (as drawn in Documents/#443 Close project).

Four projects: Motors and Wheels (a PO each), Alpha and Beta (none). Wheels'
PO and two of its tasks run (a fake PTY list); one of them stops only at the
second ask. Checked at 1140x1000 and on a phone (390x844):

* a project row's ⋯ menu ends with Close project…, after a rule, in danger text;
* its confirm: the title, what it says is kept and how it comes back, the
  folder; Cancel has the focus; Escape and a click outside are Cancel;
* Close project takes it out of the left list at once; a failed save says so
  and offers Try again, which closes it;
* the bar's menu has it too; for a project with something running the
  confirm lists the PO and the tasks by number and offers Stop N and close;
  one that does not stop is named and the project stays open; again closes it,
  and the page that showed it goes home;
* another page showing a project closed elsewhere goes home at its next poll;
* a phone's bar menu offers it as a 44px row; the confirm fits the width;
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
import points  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_project_settings_cdp import CDP_JS as PS_JS  # noqa: E402

NODE = shutil.which("node")

# The launcher and the CDP client of the settings test; the page helper as there.
CDP_JS = PS_JS.split("async function main() {")[0] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const page = async (w, h, mobile, nproj = 4) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    await c.send('Runtime.enable', {}, sessionId);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: !!mobile }, sessionId);
    if (mobile) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true }, sessionId);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const clickAt = async (x, y) => { for (const type of ['mousePressed', 'mouseReleased']) await c.send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 }, sessionId); };
    const click = async (expr) => {
      const [x, y] = await evalIn(`(() => { const e = (${expr}); if (!e) throw new Error('nothing to click'); e.scrollIntoView({ block: 'nearest' }); const r = e.getBoundingClientRect(); return [r.left + Math.min(40, r.width / 2), r.top + r.height / 2]; })()`);
      await clickAt(x, y);
    };
    const key = async (k) => { for (const type of ['keyDown', 'keyUp']) await c.send('Input.dispatchKeyEvent', { type, key: k, code: k, windowsVirtualKeyCode: k === 'Escape' ? 27 : 0 }, sessionId); };
    const shot = async (name) => { if (!A.shots) return; const r = await c.send('Page.captureScreenshot', { format: 'png' }, sessionId); fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
    const s = { 'cd-list-dock': null, 'cd-ld-sel': null, 'cd-noun': null, 'cd-last-conv': null, 'cd-ld-pins': null };
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false; try { if (!sessionStorage.getItem("seeded")) { sessionStorage.setItem("seeded", "1"); const s = ' + JSON.stringify(s) + '; for (const k in s) s[k] === null ? localStorage.removeItem(k) : localStorage.setItem(k, s[k]); } } catch (e) {}' }, sessionId);
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length >= ' + nproj + ' && typeof ALL_ROWS !== "undefined" && ALL_ROWS.some(r => r.roomId === ' + JSON.stringify(A.po) + ')', 30000);
    await until('window.ensBooted === true', 30000);
    return { evalIn, until, click, clickAt, key, shot, sessionId, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const toPo = async (p, pid) => {
    await p.evalIn(`(() => { SELECTED_PROJECT = ${JSON.stringify(pid)}; PROJECT_TAB = 'tasks'; renderRows(); return 0; })()`);
    await p.until('document.body.classList.contains("po-dock") && !!PD.dock && PD.pid === ' + JSON.stringify(pid), 30000);
    await sleep(500);
  };
  const P = A.ids;
  const R = `(e => { if (!e) return null; const r = e.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) }; })`;
  const DLG = `(() => { const d = document.getElementById('modal'); if (!d || !d.open || !d.classList.contains('cp-dlg')) return null;
    const t = e => (e ? e.textContent : '').replace(/\\s+/g, ' ').trim();
    const go = d.querySelector('#cp-go'), cs = go ? getComputedStyle(go) : {};
    return { title: t(d.querySelector('h3')), paras: [...d.querySelectorAll(':scope > p:not(.cp-err)')].map(t), path: t(d.querySelector('.cp-path')),
      run: [...d.querySelectorAll('.cp-run li')].map(t), runHead: t(d.querySelector('.cp-run b')), err: t(d.querySelector('.cp-err')),
      buttons: [...d.querySelectorAll('.cp-acts button')].map(t), focus: document.activeElement && document.activeElement.id,
      goBg: cs.backgroundColor, goColor: cs.color, goBorder: cs.borderTopColor,
      box: ${R}(d), btnH: [...d.querySelectorAll('.cp-acts button')].map(b => Math.round(b.getBoundingClientRect().height)),
      W: document.documentElement.clientWidth, scrollW: d.scrollWidth, clientW: d.clientWidth }; })()`;
  const projs = `[...document.querySelectorAll('#ld-projs .ldp-row[data-ldp-proj]')].map(e => e.getAttribute('data-ldp-proj'))`;
  const rowMenu = async (p, pid) => {
    await p.evalIn(`(() => { document.querySelector('#ld-projs [data-ldp-pmenu="${pid}"]').click(); return 0; })()`);
    await sleep(200);
  };
  const pick = (p, label) => p.evalIn(`(() => { [...document.querySelectorAll('.dcm .dcm-item')].find(e => e.textContent.trim() === ${JSON.stringify(label)}).click(); return 0; })()`);
  try {
    const q = await page(1140, 1000, false);
    await toPo(q, P.Motors);
    await q.evalIn(`(() => { ldpScope('all'); ibxRepaint(); return 0; })()`);
    await sleep(300);
    out.listBefore = await q.evalIn(projs);
    // ---- the row's menu
    await rowMenu(q, P.Alpha);
    out.menu = await q.evalIn(`[...document.querySelectorAll('.dcm > *')].map(e => e.classList.contains('dcm-rule') ? '—' : e.textContent.trim())`);
    out.menuDanger = await q.evalIn(`(() => { const e = [...document.querySelectorAll('.dcm .dcm-item')].pop(); return { danger: e.classList.contains('danger'), color: getComputedStyle(e).color }; })()`);
    await q.evalIn(`(() => { const e = [...document.querySelectorAll('.dcm .dcm-item')].pop(); e.focus(); e.classList.add('hov'); return 0; })()`);
    await q.shot('menu');
    await pick(q, 'Close project…');
    await q.until(DLG, 8000);
    out.calm = await q.evalIn(DLG);
    await q.shot('confirm-calm');
    await q.key('Escape');
    await sleep(200);
    out.escClosed = await q.evalIn(`!document.getElementById('modal').open`);
    out.escFocus = await q.evalIn(`document.activeElement && document.activeElement.getAttribute('data-ldp-pmenu')`);
    // a click outside it
    await rowMenu(q, P.Alpha); await pick(q, 'Close project…'); await q.until(DLG, 8000);
    await q.clickAt(10, 990);
    await sleep(200);
    out.outsideClosed = await q.evalIn(`!document.getElementById('modal').open`);
    out.listAfterCancel = await q.evalIn(projs);
    // a failed save, then Try again (Beta)
    await rowMenu(q, P.Beta); await pick(q, 'Close project…'); await q.until(DLG, 8000);
    await q.click(`document.querySelector('#modal #cp-go')`);
    await q.until(`(${DLG}) && (${DLG}).err`, 8000);
    out.failed = await q.evalIn(DLG);
    await q.shot('confirm-failed');
    await q.click(`document.querySelector('#modal #cp-go')`);
    await q.until(`!document.getElementById('modal').open`, 8000);
    out.betaGone = await q.evalIn(`!(${projs}).includes(${JSON.stringify(P.Beta)}) && !projectById(${JSON.stringify(P.Beta)})`);
    // Close project (Alpha): out of the list at once
    await rowMenu(q, P.Alpha); await pick(q, 'Close project…'); await q.until(DLG, 8000);
    await q.click(`document.querySelector('#modal #cp-go')`);
    await q.until(`!document.getElementById('modal').open`, 8000);
    out.alphaGone = await q.evalIn(`!(${projs}).includes(${JSON.stringify(P.Alpha)})`);
    out.toast = await q.evalIn(`((document.querySelector('#status .msg') || {}).textContent || '')`);
    // ---- Wheels: something running, from the bar's menu, with a second page on it
    const r2 = await page(1140, 1000, false, 2);
    await toPo(r2, P.Wheels);
    await toPo(q, P.Wheels);
    await q.click(`document.getElementById('proj-switch')`);
    await q.until(`!!document.querySelector('#proj-menu .proj-close-btn')`, 8000);
    out.barItems = await q.evalIn(`[...document.querySelectorAll('#proj-menu .pm-set')].map(e => e.textContent.trim())`);
    out.barDanger = await q.evalIn(`getComputedStyle(document.querySelector('#proj-menu .proj-close-btn')).color`);
    await q.shot('bar-menu');
    await q.click(`document.querySelector('#proj-menu .proj-close-btn')`);
    await q.until(DLG, 8000);
    out.busy = await q.evalIn(DLG);
    await q.shot('confirm-running');
    await q.click(`document.querySelector('#modal #cp-go')`);
    await q.until(`(${DLG}) && (${DLG}).err`, 8000);
    out.notStopped = await q.evalIn(DLG);
    out.stillThere = await q.evalIn(`!!projectById(${JSON.stringify(P.Wheels)})`);
    await q.shot('confirm-not-stopped');
    // #2 stops now, then the save fails: what was stopped is said, not "nothing changed"
    await q.click(`document.querySelector('#modal #cp-go')`);
    await q.until(`(${DLG}) && /stays open/.test((${DLG}).err || '')`, 8000);
    out.failedAfterStop = await q.evalIn(DLG);
    await q.shot('confirm-failed-after-stop');
    await q.click(`document.querySelector('#modal #cp-go')`);
    await q.until(`!document.getElementById('modal').open`, 8000);
    await q.until(`SELECTED_PROJECT === null && !document.body.classList.contains('po-dock')`, 8000);
    out.wheelsHome = true;
    // the other page goes home at its poll
    out.otherHome = await r2.until(`SELECTED_PROJECT === null && !document.body.classList.contains('po-dock') && !projectById(${JSON.stringify(P.Wheels)})`, 25000).then(() => true, () => false);
    await r2.close();
    // ---- a phone
    const m = await page(390, 844, true, 1);
    await toPo(m, P.Motors);
    await m.click(`document.getElementById('proj-switch')`);
    await m.until(`!!document.querySelector('#proj-menu .proj-close-btn')`, 8000);
    out.phoneItems = await m.evalIn(`[...document.querySelectorAll('#proj-menu .pm-set')].filter(e => e.offsetParent !== null).map(e => [e.textContent.trim(), Math.round(e.getBoundingClientRect().height)])`);
    await m.shot('phone-menu');
    await m.click(`document.querySelector('#proj-menu .proj-close-btn')`);
    await m.until(DLG, 8000);
    out.phone = await m.evalIn(DLG);
    await m.shot('phone-confirm');
    await m.key('Escape');
    out.errors = c.errors;
  } catch (e) {
    out.fatal = String(e && e.stack || e);
  }
  console.log(JSON.stringify(out));
  ch.kill();
  process.stdout.write('', () => process.exit(0));
}
main();
"""


@unittest.skipUnless(NODE and CHROME and not os.environ.get("ENSEMBLE_NO_CHROME"), "needs Node and Chrome")
class CloseProjectInChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-cp-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        root = base / "EnsembleProjects"
        root.mkdir()
        (base / "transcripts").mkdir()
        (base / "cs").mkdir()
        cls.live: set[str] = set()
        cls.stubborn: dict[str, int] = {}
        cls.fail_save = {"Beta", "Wheels"}
        real_save = dashboard.save_closed_projects

        def stop(rid):
            if rid in cls.stubborn and cls.stubborn[rid] > 0:
                cls.stubborn[rid] -= 1
                return False
            cls.live.discard(rid)
            return True

        def save(closed):
            names = {r.get("name") for r in closed.values()} & cls.fail_save
            if names:
                cls.fail_save -= names
                raise OSError(28, "No space left on device")
            return real_save(closed)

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
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            mock.patch.object(points, "mark_seen", lambda *a, **k: []),
            mock.patch.object(dashboard, "_room_has_live_pty", lambda rid: rid in cls.live),
            mock.patch.object(dashboard, "stop_task", stop),
            mock.patch.object(dashboard, "save_closed_projects", save),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)
        real_rooms = dashboard.project_running_rooms

        def running(pid, projects=None):
            with mock.patch.object(dashboard.ptyrun, "list_sessions",
                                   lambda: [{"alive": True, "meta": {"room": r}} for r in sorted(cls.live)]):
                return real_rooms(pid, projects)
        p = mock.patch.object(dashboard, "project_running_rooms", running)
        p.start()
        cls.addClassCleanup(p.stop)
        members = lambda home: [{"identity": "claude", "agent": "claude", "cwd": str(home)},
                                {"identity": "codex", "agent": "codex", "cwd": str(home)}]
        cls.ids = {}
        for name in ("Motors", "Wheels", "Alpha", "Beta"):
            ok, proj, _ = dashboard.register_project(name)
            assert ok, proj
            cls.ids[name] = proj["id"]
            if name in ("Motors", "Wheels"):
                home = Path(proj.get("home") or proj["path"])
                po = chatroom.create_room(f"{name} PO", members(home))
                dashboard.assign_session_project(po["id"], proj["id"])
                ok, why = dashboard.set_project_po(proj["id"], po["id"])
                assert ok, why
                if name == "Motors":
                    cls.po = po["id"]
                else:
                    cls.live.add(po["id"])
                    for title in ("Board filters", "Faster Inbox"):
                        t = chatroom.create_room(title, members(home))
                        dashboard.assign_session_project(t["id"], proj["id"])
                        dashboard.assign_task_number(t["id"], proj["id"])
                        cls.live.add(t["id"])
                        if title == "Faster Inbox":
                            cls.stubborn[t["id"]] = 1
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "ids": cls.ids, "po": cls.po, "shots": shots}
        script = base / "project_close_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        cls.home = {n: dashboard.project_home(dashboard.find_project(i) or {"id": i, "name": n}, create=False)
                    for n, i in cls.ids.items() if dashboard.find_project(i)}
        if os.environ.get("ENSEMBLE_CP_DUMP"):
            Path(os.environ["ENSEMBLE_CP_DUMP"]).write_text(json.dumps(cls.got, indent=1), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def g(self, k):
        self.assertNotIn("fatal", self.got, self.got.get("fatal"))
        return self.got[k]

    def test_the_row_menu(self):
        self.assertEqual(self.g("menu")[-2:], ["—", "Close project…"])
        self.assertTrue(self.g("menuDanger")["danger"])
        self.assertEqual(self.g("menuDanger")["color"], "rgb(174, 46, 36)")

    def test_the_confirm(self):
        d = self.g("calm")
        self.assertEqual(d["title"], "Close the project Alpha?")
        self.assertEqual(d["paras"][0], "It leaves this hub's list, the Board and the Inbox. Nothing is deleted: its folders, "
                         "its code, its Documents, its roadmap and its PO's handover stay on disk as they are.")
        self.assertTrue(d["paras"][1].startswith("To bring it back, use New project on the same folder:"), d["paras"][1])
        self.assertTrue(d["path"].endswith("Alpha"), d["path"])
        self.assertEqual(d["paras"][2], "It comes back as it was: its tasks with their numbers and chats, its PO and the PO's chat, "
                         "its key, icon and settings.")
        self.assertEqual(d["run"], [])
        self.assertEqual(d["buttons"], ["Cancel", "Close project"])
        self.assertEqual(d["focus"], "cp-cancel")
        self.assertEqual(d["goBg"], "rgba(0, 0, 0, 0)", "a Danger button is never filled")
        self.assertEqual(d["goBorder"], "rgb(174, 46, 36)")
        self.assertTrue(self.g("escClosed"))
        self.assertEqual(self.g("escFocus"), self.ids["Alpha"], "back on the row's ⋯")
        self.assertTrue(self.g("outsideClosed"))
        self.assertIn(self.ids["Alpha"], self.g("listAfterCancel"))

    def test_a_failed_save_then_try_again(self):
        d = self.g("failed")
        self.assertEqual(d["err"], "The project was not closed: the hub could not save the change (No space left on device). Nothing was changed.")
        self.assertEqual(d["buttons"], ["Cancel", "Try again"])
        self.assertTrue(self.g("betaGone"))

    def test_a_failed_save_after_a_stop(self):
        d = self.g("failedAfterStop")
        self.assertEqual(d["err"], "The project was not closed: the hub could not save the change (No space left on device). "
                                   "The project stays open; what was running is stopped.")
        self.assertEqual(d["buttons"], ["Cancel", "Try again"])
        self.assertEqual((d["run"], d["runHead"]), ([], ""), "the running list is gone: all of it is stopped")

    def test_closed_out_of_the_list(self):
        self.assertIn(self.ids["Alpha"], self.g("listBefore"))
        self.assertTrue(self.g("alphaGone"))
        self.assertEqual(self.g("toast"), "Closed the project Alpha.")
        self.assertIsNone(dashboard.find_project(self.ids["Alpha"]))
        self.assertIsNotNone(dashboard.find_project(self.ids["Motors"]), "another project is untouched")

    def test_running_tasks_stopped_first(self):
        self.assertEqual(self.g("barItems")[-1], "Close project…")
        self.assertEqual(self.g("barDanger"), "rgb(174, 46, 36)")
        d = self.g("busy")
        self.assertEqual(d["title"], "Close the project Wheels?")
        self.assertEqual(d["runHead"], "3 are running and will be stopped first:")
        self.assertEqual(d["run"], ["its PO", "#1 Board filters", "#2 Faster Inbox"])
        self.assertEqual(d["buttons"], ["Cancel", "Stop 3 and close"])
        self.assertTrue(d["paras"][0].endswith("Stopped tasks keep their chats and their work."), d["paras"][0])
        self.assertTrue(d["paras"][2].endswith("Stopped tasks stay stopped until you start them."), d["paras"][2])
        n = self.g("notStopped")
        self.assertEqual(n["err"], "#2 could not be stopped. The project was not closed.")
        self.assertEqual(n["run"], ["#2 Faster Inbox"])
        self.assertEqual(n["buttons"], ["Cancel", "Stop 1 and close"])
        self.assertTrue(self.g("stillThere"))
        self.assertTrue(self.g("wheelsHome"))
        self.assertTrue(self.g("otherHome"), "a page showing it goes home at its poll")
        self.assertEqual(self.live, set(), "nothing of it is left running")

    def test_a_phone(self):
        items = self.g("phoneItems")
        self.assertEqual([t for t, _ in items], ["Project settings…", "Close project…"])
        for t, h in items:
            self.assertGreaterEqual(h, 44, t)
        d = self.g("phone")
        self.assertLessEqual(d["box"]["w"], d["W"] - 16)
        self.assertLessEqual(d["scrollW"], d["clientW"])
        for h in d["btnH"]:
            self.assertGreaterEqual(h, 44)

    def test_no_errors(self):
        self.assertEqual(self.g("errors"), [])


if __name__ == "__main__":
    unittest.main()

"""The top bar (index.html, <header>; #107): one bar at every width.

Checked in headless Chrome over CDP, against a hub in a thread serving the
pages, with a project that has a PO (Motors) and one that has none (Plain):

* left to right: where you are (home, then on a desktop the breadcrumb: the
  project's name and its menu's caret, then PO), what you can do here (a
  phone's PO screen's Panels), then search, the avatar and Create (#135: no
  PO pill, no bell);
* a project page has no status row and no crumbs row; the project's kind and
  key are in its menu; a project without a PO keeps one row of tabs;
* the Workspace and Changes of a project without a PO fit the screen, with no
  page scroll;
* on a phone, home is one row; a project is two: search, avatar and
  Create, then back, the name and Panels; the PO screen's tabs start within
  130px of the top, and nothing is wider than the screen;
* a file opened from the Workspace is a panel of the dock (#150): on a phone
  its tab shows the file alone; Files in its path bar shows the tree and Find
  (the Files tab), and the file's tab goes back to it; its viewer is hidden
  under another panel's tab; on a laptop the tree and the file's panel show
  and no switch does;
* at 768 (a fine pointer) the bar is the laptop's, in one row;
* the wordmark leads the bar and goes home: the whole word at 1440, 1024 and
  a 430 phone (row one, on home and in a project), the icon alone at 768 and
  under 410px; nothing overlaps or runs off the screen at any of them.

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
from tests.test_page_update import CHROME  # noqa: E402
from tests import chrome_profile  # noqa: E402

NODE = shutil.which("node")

CDP_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function launch() {
  const udd = chromeProfile(A);
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + udd, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--hide-scrollbars', '--window-size=1440,900', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const ws = await new Promise((res, rej) => {
    let buf = ''; ch.stderr.on('data', d => { buf += d; const m = buf.match(/DevTools listening on (ws:\S+)/); if (m) res(m[1]); });
    ch.on('exit', c => rej(new Error('chrome exited ' + c))); setTimeout(() => rej(new Error('no devtools ' + buf)), 20000);
  });
  return { ch, ws };
}
class Cdp {
  constructor(url) { this.url = url; this.id = 0; this.waits = new Map(); }
  open() { return new Promise((res, rej) => { this.ws = new WebSocket(this.url); this.ws.onopen = () => res(); this.ws.onerror = e => rej(e);
    this.ws.onmessage = ev => { const m = JSON.parse(ev.data); if (m.id && this.waits.has(m.id)) { const w = this.waits.get(m.id); this.waits.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } }; }); }
  send(method, params = {}, sessionId) { const id = ++this.id; return new Promise((res, rej) => { this.waits.set(id, { res, rej }); this.ws.send(JSON.stringify({ id, method, params, sessionId })); }); }
}
// What the bar shows, left to right, and where.
const BAR = `(() => {
  const ids = ['bar-back', 'bar-home', 'proj-switch', 'bar-here', 'search', 'search-open', 'me-btn', 'new-btn'];
  const on = ids.map(id => document.getElementById(id)).filter(e => { const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 && getComputedStyle(e).visibility !== 'hidden'; });
  const at = e => { const b = e.getBoundingClientRect(); return { id: e.id, x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height) }; };
  const h = document.querySelector('header').getBoundingClientRect();
  return { items: on.map(at), header: Math.round(h.height), crumbs: !!document.querySelector('.crumbs'), statusbar: !!document.querySelector('.statusbar'),
    ptabs: !!document.querySelector('.ptabs'), panels: !!document.querySelector('#bar-here .pd-panels'), here: document.getElementById('bar-here').innerHTML.trim() !== '',
    name: document.getElementById('proj-switch-name').textContent,
    trail: [...document.querySelectorAll('#bar-crumbs [data-crumb]')].map(e => e.textContent), scrollW: document.documentElement.scrollWidth, vw: innerWidth };
})()`;
// The wordmark (#bar-home): which of it shows, where, and whether anything in
// the bar runs off the screen or over another control.
const WM = `(() => {
  const a = document.getElementById('bar-home');
  const vis = e => !!e && e.getBoundingClientRect().width > 0 && getComputedStyle(e).visibility !== 'hidden';
  const box = e => { const b = e.getBoundingClientRect(); return { x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height), r: Math.round(b.right), b: Math.round(b.bottom) }; };
  const ctl = ['bar-back', 'bar-home', 'proj-switch', 'bar-crumbs', 'bar-here', 'search', 'search-open', 'usage-chip', 'me-btn', 'new-btn']
    .map(id => document.getElementById(id)).filter(vis).map(e => ({ id: e.id, ...box(e) }));
  const hit = [];
  for (let i = 0; i < ctl.length; i++) for (let j = i + 1; j < ctl.length; j++) {
    const p = ctl[i], q = ctl[j];
    if (p.x < q.r - 1 && q.x < p.r - 1 && p.y < q.b - 1 && q.y < p.b - 1) hit.push(p.id + '/' + q.id);
  }
  const svg = a.querySelector('svg.bar-word'), img = a.querySelector('.logo'), hd = document.querySelector('header');
  return { word: vis(svg), logo: vis(img), link: box(a), mark: box(vis(svg) ? svg : img), href: a.getAttribute('href'),
    name: a.getAttribute('aria-label') || '', svgHidden: svg ? svg.getAttribute('aria-hidden') : null, imgAlt: img.getAttribute('alt'),
    right: Math.max(...ctl.map(r => r.r)), overlaps: hit, vw: innerWidth, scrollW: document.documentElement.scrollWidth,
    headerOver: hd.scrollWidth - hd.clientWidth };
})()`;
// The Files pane (the tree) and the file's panel (#150: a file opened is a panel of the dock, the one last shown).
const PANE = `(() => { const p = [...document.querySelectorAll('.wsp')].find(e => e.getBoundingClientRect().height) || null;
  const vis = (r, s) => { const e = r && r.querySelector(s); return !!e && getComputedStyle(e).visibility === 'visible' && e.getBoundingClientRect().height > 0; };
  const shown = (r, s) => { const e = r && r.querySelector(s); return !!e && e.getBoundingClientRect().width > 0; };
  const fp = (() => { const d = PD.dock; if (!d || !PD.rt) return null; const on = id => { const e = PD.rt.get(id); return !!e && e.kind === 'file' && !d.popWindow(id); };
    const id = on(PD.rtLast.file) ? PD.rtLast.file : [...PD.rt.keys()].find(on); return id ? PD.rt.get(id).el : null; })();
  return { side: vis(p, '.wsp-side'), view: vis(p, '.wsp-view'), files: shown(fp, '.wsp-files'), panel: !!fp && fp.getBoundingClientRect().width > 0,
    frameShown: vis(fp, '.wsp-frame.on'), tab: !!fp && !!document.querySelector('#po-dock .dk-tab[data-dk-tab="' + PD.rtLast.file.replace(/"/g, '') + '"]') }; })()`;
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const page = async (w, h, mobile) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: mobile ? 3 : 1, mobile: !!mobile }, sessionId);
    if (mobile) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, sessionId);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const shot = async (name) => { if (!A.shots) return; const r = await c.send('Page.captureScreenshot', { format: 'png' }, sessionId); fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensListDocked = true;' }, sessionId);   // the task list docked, as before #306 hid it on a computer
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 1', 30000);
    return { evalIn, until, shot, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const go = (p, proj, tab) => p.evalIn(`(() => { try { localStorage.removeItem('cd-po-dock'); localStorage.removeItem('cd-phone-tabs'); } catch (e) {}
    SELECTED_PROJECT = ${JSON.stringify(proj)}; PROJECT_TAB = ${JSON.stringify(tab || 'tasks')}; renderRows(); return 0; })()`);
  const poReady = p => p.until('document.body.classList.contains("po-dock") && !!PD.dock && [...document.querySelectorAll(".dk-head")].some(e => e.getBoundingClientRect().height)', 30000);
  const openDoc = async (p) => {
    await p.evalIn("pdReveal('workspace'); 0");
    await p.until('[...PD.els.workspace.querySelectorAll(".wse.doc[data-path]")].some(x => x.dataset.path.endsWith("#1 Notes.md"))', 20000);
    await p.evalIn('[...PD.els.workspace.querySelectorAll(".wse.doc[data-path]")].find(x => x.dataset.path.endsWith("#1 Notes.md")).click(); 0');
    await p.until('(() => { const e = PD.rt.get(PD.rtLast.file); const f = e && e.el.querySelector("iframe.wsp-frame.on"); try { return !!f && f.contentDocument.readyState === "complete"; } catch (x) { return false; } })()', 15000);
    await sleep(300);
  };
  // The wordmark where the page is, and its picture in a light and a dark theme.
  out.wm = {};
  const wm = async (p, key) => {
    out.wm[key] = await p.evalIn(WM);
    for (const theme of ['light', 'dark']) {
      await p.evalIn(`document.documentElement.dataset.theme = ${JSON.stringify(theme)}; 0`);
      await sleep(100);
      await p.shot('wordmark-' + key + '-' + theme);
    }
    await p.evalIn('document.documentElement.dataset.theme = "light"; 0');
  };
  try {
    // ---- a laptop
    const p = await page(1440, 900);
    // Home's task-list dock is loaded as a module: wait for it, not a while.
    await p.until('!!document.querySelector("header") && !!window.LD && !!LD.dock');
    out.home = await p.evalIn(BAR);
    await wm(p, '1440-home');
    await go(p, A.proj); await poReady(p); await sleep(400);
    out.po = await p.evalIn(BAR);
    await wm(p, '1440-po');
    await p.shot('top-bar-1440-po');
    await p.evalIn('document.getElementById("proj-switch").click(); 0');
    await p.until('!document.getElementById("proj-menu").hidden');
    out.menu = await p.evalIn('[...document.querySelectorAll("#proj-menu .pm-set")].map(b => b.className.replace("pm-item pm-set ", ""))');
    await p.evalIn('closeProjMenu(); 0');
    await openDoc(p);
    out.wideWs = await p.evalIn(PANE);
    for (const tab of ['workspace', 'changes']) {
      await go(p, A.plain, tab);
      await p.until('!!document.querySelector(".wsp, .chp") && [...document.querySelectorAll(".wsp, .chp")].some(e => e.getBoundingClientRect().height)', 20000);
      await sleep(400);
      out['plain_' + tab] = await p.evalIn(`(() => { const b = [...document.querySelectorAll('.wsp, .chp')].find(e => e.getBoundingClientRect().height).getBoundingClientRect();
        return { ...${BAR}, bottom: Math.round(b.bottom), vh: innerHeight, docH: document.documentElement.scrollHeight }; })()`);
      await p.shot('top-bar-1440-plain-' + tab);
    }
    await p.close();
    // ---- a small laptop: the wordmark goes home
    const s = await page(1024, 768);
    await s.until('!!document.querySelector("header")');
    await wm(s, '1024-home');
    await go(s, A.proj); await poReady(s); await sleep(400);
    await wm(s, '1024-po');
    await s.evalIn('document.getElementById("bar-home").click(); 0');
    await sleep(300);
    out.homeClick = await s.evalIn('({ proj: SELECTED_PROJECT, inProj: document.body.classList.contains("in-proj"), path: location.pathname })');
    await s.close();
    // ---- a tablet's width, with a fine pointer
    const t = await page(768, 1024);
    await t.until('!!document.querySelector("header")');
    await wm(t, '768-home');
    await go(t, A.proj); await poReady(t); await sleep(400);
    out.po768 = await t.evalIn(BAR);
    await wm(t, '768-po');
    await t.close();
    // ---- a phone
    const q = await page(430, 932, true);
    await q.until('!!document.querySelector("header")');
    // A phone's home is a conversation (#307): it opens on the last project's PO
    // within a moment of the list's first read. Before that, "All projects" with
    // its ← row shows for under 250 ms, and a busy run measured it (89 px).
    await q.until('!!SELECTED_PROJECT && document.body.classList.contains("po-dock")');
    out.phoneHome = await q.evalIn(BAR);
    await wm(q, '430-home');
    await go(q, A.proj); await poReady(q); await sleep(400);
    out.phonePo = await q.evalIn(`({ ...${BAR}, tabsTop: Math.round(Math.min(...[...document.querySelectorAll('.dk-head')].map(e => e.getBoundingClientRect()).filter(b => b.height).map(b => b.top))) })`);
    await wm(q, '430-po');
    await q.shot('top-bar-430-po');
    await openDoc(q);
    out.phoneFile = await q.evalIn(PANE);
    await q.evalIn('[...document.querySelectorAll(".wsp-files")].find(e => e.getBoundingClientRect().width).click(); 0');
    await sleep(200);
    out.phoneTree = await q.evalIn(PANE);
    await q.shot('top-bar-430-tree');
    await q.evalIn('PD.dock.activate(PD.rtLast.file); 0');
    await sleep(200);
    out.phoneBack = await q.evalIn(PANE);
    // Another panel's tab: the Workspace's file does not show through it.
    await q.evalIn("pdReveal('po-chat'); 0");
    await sleep(300);
    out.phoneChat = await q.evalIn(PANE);
    await q.close();
    // ---- smaller phones
    for (const w of [390, 360]) {
      const r = await page(w, 800, true);
      await r.until('!!document.querySelector("header")');
      await wm(r, w + '-home');
      await go(r, A.proj); await poReady(r); await sleep(400);
      await wm(r, w + '-po');
      await r.close();
    }
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class TheTopBar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-bar-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        cls.root = base / "EnsembleProjects"
        cls.root.mkdir()
        (base / "transcripts").mkdir()
        (base / "cs").mkdir()
        cls.patches = [
            mock.patch.object(dashboard, "PROJECTS_ROOT", cls.root),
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
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)   # undone even when setUpClass fails
        ok, proj, _ = dashboard.register_project("Motors")
        assert ok, proj
        cls.proj = proj["id"]
        home = Path(proj.get("home") or proj["path"])
        (home / "ROADMAP.md").write_text("# Motors roadmap\n", encoding="utf-8")
        (home / "Documents").mkdir(exist_ok=True)
        (home / "Documents" / "#1 Notes.md").write_text("# Notes\n\nA document.\n", encoding="utf-8")
        members = [{"identity": "claude", "agent": "claude", "cwd": str(home)},
                   {"identity": "codex", "agent": "codex", "cwd": str(home)}]
        po = chatroom.create_room("PO talk", members)
        dashboard.assign_session_project(po["id"], cls.proj)
        ok, why = dashboard.set_project_po(cls.proj, po["id"])
        assert ok, why
        ok, plain, _ = dashboard.register_project("Plain")
        assert ok, plain
        cls.plain = plain["id"]
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None   # a page closed mid-answer
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "proj": cls.proj, "plain": cls.plain, "shots": shots}
        script = base / "top_bar_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        if shots:
            (Path(shots) / "wordmark.json").write_text(json.dumps(cls.got["wm"], indent=1), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def order(self, bar):
        return [i["id"] for i in sorted(bar["items"], key=lambda i: (i["y"] // 20, i["x"]))]

    def test_left_to_right_where_you_are_what_you_can_do_then_the_rest(self):
        # #386: no Panels ▾ on a computer, so nothing between the project and search.
        self.assertEqual(self.order(self.got["po"]),
                         ["bar-home", "proj-switch", "search", "me-btn", "new-btn"])
        self.assertEqual(self.got["po"]["name"], "Motors", "the breadcrumb starts at the project: its name is the switcher (#303)")
        self.assertEqual(self.got["po"]["trail"], [], "no PO crumb: the project is its PO's conversation (#386, P372)")
        self.assertLessEqual(self.got["po"]["header"], 50, "one row on a laptop")
        self.assertEqual(self.order(self.got["po768"]), self.order(self.got["po"]), "the same at 768")
        self.assertLessEqual(self.got["po768"]["header"], 50)
        self.assertLessEqual(self.got["po768"]["scrollW"], self.got["po768"]["vw"])

    def test_a_computer_has_no_panels_menu(self):
        # #386: each panel is reached from its strip and the tail of every ⋯ (shown, closed windows, Inbox,
        # Reset layout); Panels ▾ stays on a phone, where the dock hides panels.
        home = self.got["home"]
        self.assertFalse(home["here"] or home["panels"])
        self.assertNotIn("bar-back", [i["id"] for i in home["items"]])

    def test_a_project_page_has_no_status_row_and_no_crumbs(self):
        for k in ("po", "plain_workspace", "plain_changes", "phonePo"):
            self.assertFalse(self.got[k]["crumbs"], k)
            self.assertFalse(self.got[k]["statusbar"], k)

    def test_a_po_screen_has_panels_on_a_phone_only_and_no_tab_row(self):
        self.assertFalse(self.got["po"]["panels"])
        self.assertTrue(self.got["phonePo"]["panels"])
        self.assertFalse(self.got["po"]["ptabs"])

    def test_the_projects_settings_are_in_its_menu(self):
        self.assertIn("kind-btn", self.got["menu"])
        self.assertIn("key-btn", self.got["menu"])

    def test_a_project_without_a_po_keeps_one_tab_row_and_fits_the_screen(self):
        for tab in ("workspace", "changes"):
            g = self.got["plain_" + tab]
            self.assertTrue(g["ptabs"], tab)
            self.assertFalse(g["panels"], "#386: no Panels ▾ on a computer")
            self.assertLessEqual(g["bottom"], g["vh"], tab)
            self.assertLessEqual(g["docH"], g["vh"], f"{tab}: no page scroll")

    def test_home_on_a_phone_is_one_row(self):
        h = self.got["phoneHome"]
        self.assertLess(h["header"], 60)
        self.assertLessEqual(h["scrollW"], h["vw"])

    def test_a_project_on_a_phone_is_one_row_and_the_panels_start_high(self):
        # #311: the logo, the project's name, search, avatar and Create on one row;
        # no back (the project is home) and no Panels (the panels are the tabs).
        g = self.got["phonePo"]
        at = {i["id"]: i for i in g["items"]}
        row = ["bar-home", "proj-switch", "search-open", "me-btn", "new-btn"]
        self.assertEqual(sorted(at), sorted(row), at)
        for k in row:
            self.assertLessEqual(abs(at[k]["y"] - at["new-btn"]["y"]), 4, f"{k} is on the one row")
            self.assertGreaterEqual(at[k]["h"], 44, f"{k} is finger-sized")
        self.assertEqual([k for k in sorted(row, key=lambda k: at[k]["x"])], row, "left to right")
        self.assertGreater(at["proj-switch"]["w"], 44, "the name shows")
        self.assertLessEqual(g["tabsTop"], 90)
        self.assertLessEqual(g["scrollW"], g["vw"])

    def test_the_workspace_on_a_phone_is_one_pane_at_a_time(self):
        f, t, b = self.got["phoneFile"], self.got["phoneTree"], self.got["phoneBack"]
        self.assertEqual((f["side"], f["panel"], f["files"], f["frameShown"]), (False, True, True, True), "a file open: its panel's tab, the tree behind it")
        self.assertEqual((t["side"], t["frameShown"], t["tab"]), (True, False, True), "Files: the tree and Find; the file keeps its tab, its viewer hidden")
        self.assertEqual((b["side"], b["frameShown"]), (False, True), "the file's tab goes back to it")
        self.assertFalse(self.got["phoneChat"]["frameShown"], "another panel's tab hides the Workspace's file")

    def test_the_wordmark_is_the_way_home_at_every_width(self):
        wm = self.got["wm"]
        # Where the whole word shows, and where the icon alone does (768:
        # a long project name and the plan chip leave it no room; under 410px
        # a phone's row one has none).
        word = {"1440-home", "1440-po", "1024-home", "1024-po", "430-home", "430-po"}
        self.assertEqual(set(wm), word | {"768-home", "768-po", "390-home", "390-po", "360-home", "360-po"})
        for k, g in wm.items():
            with self.subTest(k):
                self.assertEqual((g["word"], g["logo"]), (k in word, k not in word))
                self.assertEqual(g["href"], "/")
                self.assertIn("Ensemble", g["name"], "an accessible name")
                self.assertEqual(g["imgAlt"], "")
                self.assertEqual(g["svgHidden"], "true", "the link's name says it once")
                self.assertEqual(g["mark"]["h"], 22)
                self.assertLessEqual(g["mark"]["y"] + g["mark"]["h"], 49, "on the bar's first row")
                self.assertGreaterEqual(g["mark"]["y"], 0)
                if k[:3] in ("430", "390", "360"):
                    # A phone's bar keeps a 16px gutter (#242).
                    self.assertGreaterEqual(g["mark"]["x"], 16, "inside the gutter")
                    self.assertLess(g["mark"]["x"], 32, "at the bar's left end")
                else:
                    self.assertLess(g["mark"]["x"], 24, "at the bar's left end")
                self.assertEqual(g["overlaps"], [])
                if k[:3] in ("430", "390", "360"):
                    self.assertGreaterEqual(min(g["link"]["w"], g["link"]["h"]), 44, "finger-sized")
                self.assertLessEqual(g["right"], g["vw"], "nothing runs off the screen")
                self.assertLessEqual(g["scrollW"], g["vw"])
                self.assertLessEqual(g["headerOver"], 0)
        self.assertGreater(wm["1440-home"]["mark"]["w"], 120, "the whole word")
        self.assertEqual(self.got["homeClick"], {"proj": None, "inProj": False, "path": "/"}, "a click goes home")

    def test_the_wordmark_leaves_a_phone_project_its_room(self):
        g = self.got["phonePo"]
        at = {i["id"]: i for i in g["items"]}
        self.assertLessEqual(at["bar-home"]["x"] + at["bar-home"]["w"], at["proj-switch"]["x"], "the logo, then the name")
        self.assertLessEqual(g["tabsTop"], 90, "the panel tabs start under the one row")

    def test_the_workspace_on_a_laptop_shows_the_tree_and_the_file_s_panel(self):
        w = self.got["wideWs"]
        self.assertEqual((w["side"], w["view"], w["files"], w["panel"], w["frameShown"]), (True, False, False, True, True), "the tree alone in the pane, the file in its panel, no switch")


if __name__ == "__main__":
    unittest.main()

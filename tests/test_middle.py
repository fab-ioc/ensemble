"""Layout A step 2 (#124): one conversation in the middle, and the breadcrumb.

In Node, the breadcrumb's levels (index.html crumbsOf, crumbsHtml): project,
the conversation (a task, or the PO), the tool and the file, the last one
where you are.

In headless Chrome over CDP, against a hub in a thread serving the pages, with
a project that has a PO (Motors) and a task in it, and one that has none
(Plain):

* at 1280, 1440 and 1728 the PO's conversation and a task's open full height
  in the middle, down to the workspace's one Send box at the window's foot
  (#271), their text in a centred column no wider than --conv-w, with no page
  scroll;
* on a computer with the PO's dock the bar's trail is the project alone
  (#393: the tabs are in the bar, a task, a tool and a file are named on their
  tabs): the task's tool closes by its strip button and the conversation stays,
  a PO screen's tool goes back to the PO chat by the project's tab in the bar
  (#bar-grp), the project's name goes to its PO's conversation and closes the
  task (#396: the name itself, no menu); a
  project without a PO keeps its trail and goes back to its board;
* the PO's row in the list over an open task gives the middle back to the PO;
* #needs lands on the list's Needs you, focused (#135); a phone's on its
  Inbox pane (#307);
* the page reloaded for an update comes back on the same task and tab;
* a phone has no middle; its open task's breadcrumb is in the bar's second
  row (tests/test_phone_layout.py, #129).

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
INDEX = (ROOT / "index.html").read_text(encoding="utf-8")


def crumbs_block() -> str:
    i = INDEX.index("// ---- The breadcrumb: begin")
    return INDEX[i:INDEX.index("// What the page shows now, in crumbsOf's terms.", i)]


NODE_JS = r"""
const esc = s => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
BLOCK
const pj = { name: 'Motors' };
const task = { no: '#18', title: 'Brakes' };
const out = {
  home: crumbsOf({ project: null }),
  po: crumbsOf({ project: pj, po: true }),
  poTool: crumbsOf({ project: pj, po: true, tool: { k: 'board', name: 'Board' } }),
  poFile: crumbsOf({ project: pj, po: true, tool: { k: 'changes', name: 'Changes' }, file: 'src\\app\\main.py' }),
  plain: crumbsOf({ project: pj, po: false }),
  plainWs: crumbsOf({ project: pj, po: false, tool: { k: 'workspace', name: 'Workspace' }, file: 'C:/p/Motors/README.md' }),
  task: crumbsOf({ project: pj, po: true, task }),
  taskTool: crumbsOf({ project: pj, po: true, task, tool: { k: 'changes', name: 'Changes' } }),
  taskFile: crumbsOf({ project: pj, po: true, task, tool: { k: 'changes', name: 'Changes' }, file: 'a/b.py' }),
  loose: crumbsOf({ project: null, task }),
  toolNoFile: crumbsOf({ project: pj, po: false, tool: { k: 'changes', name: 'Changes' }, file: '' }),
};
out.html = crumbsHtml(out.taskFile);
out.htmlEvil = crumbsHtml(crumbsOf({ project: pj, task: { no: '', title: '<b>x</b>' } }));
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "needs Node")
class TheCrumbs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        out = subprocess.run([NODE, "-e", NODE_JS.replace("BLOCK", crumbs_block())],
                             capture_output=True, encoding="utf-8", timeout=60)
        assert out.returncode == 0, out.stderr
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    def levels(self, key):
        return [(c["level"], c["text"], bool(c.get("current"))) for c in self.got[key]]

    def test_home_has_none(self):
        self.assertEqual(self.got["home"], [])

    def test_a_po_screen_is_the_project_no_po_crumb(self):
        # #386 (P372): the project is its PO's conversation; no "› PO".
        self.assertEqual(self.levels("po"), [("project", "Motors", True)])
        self.assertEqual(self.levels("poTool"), [("project", "Motors", False), ("tool", "Board", True)])
        self.assertEqual(self.levels("poFile"), [("project", "Motors", False),
                                                 ("tool", "Changes", False), ("file", "main.py", True)])
        self.assertEqual(self.got["poFile"][-1]["title"], "src\\app\\main.py", "the whole path in the tooltip")
        self.assertIn("Back to the list", self.got["poFile"][1]["title"])

    def test_a_project_without_a_po_is_where_you_are(self):
        self.assertEqual(self.levels("plain"), [("project", "Motors", True)])
        self.assertEqual(self.levels("plainWs"), [("project", "Motors", False), ("tool", "Workspace", False), ("file", "README.md", True)])
        self.assertEqual(self.levels("toolNoFile"), [("project", "Motors", False), ("tool", "Changes", True)])

    def test_a_task_replaces_the_po(self):
        self.assertEqual(self.levels("task"), [("project", "Motors", False), ("task", "#18 Brakes", True)])
        self.assertEqual(self.levels("taskTool"), [("project", "Motors", False), ("task", "#18 Brakes", False), ("tool", "Changes", True)])
        self.assertIn("closes Changes", self.got["taskTool"][1]["title"])
        self.assertEqual(self.levels("taskFile")[-1], ("file", "b.py", True))
        self.assertEqual(self.levels("loose"), [("task", "#18 Brakes", True)], "a task in no project")

    def test_every_level_but_the_last_is_a_button(self):
        h = self.got["html"]
        self.assertNotIn('data-crumb="project"', h, "the project is #proj-switch")
        for level in ("task", "tool"):
            self.assertIn(f'<button type="button" class="bar-btn bar-crumb" data-crumb="{level}"', h)
        self.assertIn('<span class="crumb-here" data-crumb="file" aria-current="location"', h)
        self.assertEqual(h.count("crumb-sep"), 3)
        self.assertNotIn("<b>", self.got["htmlEvil"], "a title is text")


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
// Where the middle is, what is in it and what the bar says.
const MID = `(() => {
  const box = e => { if (!e) return null; const b = e.getBoundingClientRect(); return { x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height), r: Math.round(b.right), b: Math.round(b.bottom) }; };
  const vis = e => !!e && e.getBoundingClientRect().width > 0 && getComputedStyle(e).visibility !== 'hidden';
  const hd = document.querySelector('header').getBoundingClientRect();
  const open = document.body.classList.contains('detail-open');
  const dp = document.getElementById('detail-panel');
  const chat = open ? dp.querySelector('iframe.dp-session') : document.querySelector('#po-panel iframe.po-session:not([hidden])');
  return { mid: document.body.classList.contains('mid'), open, vw: innerWidth, vh: innerHeight, top: Math.round(hd.bottom),
    panel: document.body.classList.contains('po-dock') && document.body.classList.contains('mid') ? box(PD.els['po-chat'].closest('.dk-stack') || PD.els['po-chat'])
      : open ? box(dp) : box(document.getElementById('po-dock-host')), chat: vis(chat) ? box(chat) : null,
    send: (() => { const w = document.getElementById('workspace-compose'); return w && !w.hidden && vis(w) ? box(w) : null; })(),
    sendPad: (() => { const w = document.getElementById('workspace-compose'); return w ? Math.round(parseFloat(getComputedStyle(w).marginBottom)) : 0; })(),
    sendFor: typeof WC !== 'undefined' && WC.target ? WC.target.kind : '',
    dockB: Math.round(document.getElementById('po-dock').getBoundingClientRect().bottom),
    listR: (() => { const l = document.getElementById('switcher'); return l && !l.hidden ? Math.round(l.getBoundingClientRect().right) : 0; })(),
    convW: parseFloat(getComputedStyle(document.body).getPropertyValue('--conv-w')),
    project: vis(document.getElementById('proj-switch')) ? document.getElementById('proj-switch-name').textContent : null,
    trail: [...document.querySelectorAll('#bar-crumbs [data-crumb]')].filter(vis).map(e => [e.dataset.crumb, e.textContent, e.tagName === 'BUTTON']),
    barTabs: document.body.classList.contains('bar-tabs'),
    tabs: [...document.querySelectorAll('.dk-head.bt-head .dk-tab')].filter(vis).map(e => e.textContent.trim()),
    crumbsShown: vis(document.getElementById('bar-crumbs')) || vis(document.getElementById('proj-switch')),
    header: Math.round(hd.height), scrollW: document.documentElement.scrollWidth, scrollH: document.documentElement.scrollHeight,
    itab: SELECTED_SID ? ISSUE_TAB : '', front: PD.dock ? PD.dock.frontOf('po-chat') : '', proj: SELECTED_PROJECT, ptab: PROJECT_TAB,
    fly: PD.dock ? PD.dock.flyOpen() : null,
    flyW: (() => { const f = document.querySelector('#po-dock .dk-flyout.open'); return f && document.body.classList.contains('po-dock') ? Math.round(f.getBoundingClientRect().width) : 0; })(),
    strip: (() => { const s = document.querySelector('#po-dock .dk-strip-right'); return vis(s) && document.body.classList.contains('po-dock') ? Math.round(s.getBoundingClientRect().width) : 0; })() };
})()`;
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const page = async (w, h, mobile, boot) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: mobile ? 3 : 1, mobile: !!mobile }, sessionId);
    if (mobile) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, sessionId);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const shot = async (name) => { if (!A.shots) return; const r = await c.send('Page.captureScreenshot', { format: 'png' }, sessionId); fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
    const ready = () => until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 1 && ALL_ROWS.some(r => r.roomId === ' + JSON.stringify(A.task) + ')', 30000);
    // A desktop opens on the last conversation or the first Needs you entry
    // (#135): each of these pages starts on none, as its checks expect.
    if (!boot) await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;' }, sessionId);
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: "try { localStorage.setItem('cd-switcher-view', 'status'); } catch (e) {}" }, sessionId);   // the grouped list: its rows include a project's tasks (#189)
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensListDocked = true;' }, sessionId);   // the task list docked, as before #306 hid it on a computer
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await ready();
    await until('window.ensBooted === true', 30000);
    return { evalIn, until, shot, ready, sessionId, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const go = (p, proj, tab) => p.evalIn(`(() => { try { ['cd-tool-strip', 'cd-tool-open', 'cd-phone-tabs'].forEach(k => localStorage.removeItem(k)); } catch (e) {}
    SELECTED_PROJECT = ${JSON.stringify(proj)}; PROJECT_TAB = ${JSON.stringify(tab || 'tasks')}; renderRows(); return 0; })()`);
  const poReady = p => p.until('document.body.classList.contains("po-dock") && !!PD.dock && [...document.querySelectorAll(".dk-head, #po-dock .dk-strip-btn")].some(e => e.getBoundingClientRect().height) && !!document.querySelector("#po-panel iframe.po-session:not([hidden])")', 30000);
  const sid = `ALL_ROWS.find(r => r.roomId === ${JSON.stringify(A.task)}).sessionId`;
  const openTask = async (p) => {
    await p.evalIn(`openDetail(${sid}); 0`);
    await p.until('!!document.querySelector("#detail-panel iframe.dp-session")');
    await sleep(400);
  };
  const click = (p, sel) => p.evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) throw new Error('no ' + ${JSON.stringify(sel)}); e.click(); return 0; })()`);
  // A real press and release (#393: the project's tab in the bar, #bar-grp).
  const press = async (p, sel) => {
    const q = await p.evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) throw new Error('no ' + ${JSON.stringify(sel)});
      const r = e.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; })()`);
    for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased'])
      await c.send('Input.dispatchMouseEvent', { type, x: q.x, y: q.y, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: type === 'mouseMoved' ? 0 : 1 }, p.sessionId);
  };
  // Up to the project: its name opens the switcher, where it is the marked one (#303).
  // #396 (a10a4b5): in the bar's group with another tab (a task) in front, the
  // name itself brings the PO's conversation to the front and opens no menu.
  const projUp = async (p) => { await click(p, '#proj-switch');
    if (await p.evalIn("!document.getElementById('proj-menu').hidden")) await click(p, '#proj-menu .pm-any.on'); };
  try {
    for (const [w, h] of [[1280, 800], [1440, 900], [1728, 1117]]) {
      const p = await page(w, h);
      await go(p, A.proj); await poReady(p); await sleep(500);
      out['po' + w] = await p.evalIn(MID);
      await p.shot(`middle-${w}-po`);
      await openTask(p);
      out['task' + w] = await p.evalIn(MID);
      await p.shot(`middle-${w}-task`);
      if (w !== 1440) { await p.close(); continue; }
      // A task's tool, and its strip button again that closes it (#393: no
      // task crumb on a computer; the task is named on its tab in the bar).
      await click(p, '#po-dock .dk-strip-btn[data-dk-auto="changes"]');
      await sleep(300);
      out.taskTool = await p.evalIn(MID);
      await p.shot('middle-1440-task-changes');
      await click(p, '#po-dock .dk-strip-btn[data-dk-auto="changes"]');
      await sleep(300);
      out.taskUp = await p.evalIn(MID);
      // The page reloaded for an update comes back on the task and its tab.
      await click(p, '#po-dock .dk-strip-btn[data-dk-auto="spec"]');
      await sleep(200);
      await p.evalIn('ensUpd.reload(); 0');
      await sleep(1500);
      await p.ready();
      await p.until('document.body.classList.contains("detail-open") && !!SELECTED_SID', 20000);
      await sleep(400);
      out.reloaded = await p.evalIn(MID);
      // The project's crumb: its PO's conversation, the task closed.
      await projUp(p);
      await poReady(p); await sleep(400);
      out.projectUp = await p.evalIn(MID);
      // A PO screen's tool, and the project's tab in the bar that goes back to
      // the chat (#386: no PO crumb; #393: no PO tab, the bar's #bar-grp is it).
      await p.evalIn("pdReveal('board'); 0");
      await sleep(400);
      out.poTool = await p.evalIn(MID);
      await p.shot('middle-1440-po-board');
      await press(p, '#bar-grp .bar-thr-sep');
      await sleep(400);
      out.poUp = await p.evalIn(MID);
      // The PO's row in the list over an open task: the PO's conversation takes the middle.
      await openTask(p);
      await click(p, `#sw-list .sw-row[data-po="${A.proj}"]`);
      await sleep(500);
      out.poRow = await p.evalIn(MID);
      // A project without a PO: Workspace, and back to its board.
      await go(p, A.plain, 'workspace');
      await p.until('!!document.querySelector(".wsp") && document.querySelector(".wsp").getBoundingClientRect().height > 0');
      await sleep(300);
      out.plainWs = await p.evalIn(MID);
      await projUp(p);
      await sleep(300);
      out.plainUp = await p.evalIn(MID);
      // Every theme: the crumbs keep their contrast (colours read from the page).
      out.themes = {};
      // (#393: on a computer the bar holds project ▾ / thread ▾ and the tabs,
      // drawn over the bar: a task's tab in front and the project's behind.)
      await go(p, A.proj); await poReady(p);
      await openTask(p);
      await click(p, '#po-dock .dk-strip-btn[data-dk-auto="changes"]'); await sleep(300);
      for (const t of ['light', 'dark', 'dim', 'paper', 'contrast', 'fjord', 'intellij-dark']) {
        await p.evalIn(`document.documentElement.dataset.theme = ${JSON.stringify(t)}; 0`);
        await sleep(120);
        out.themes[t] = await p.evalIn(`(() => { const hd = getComputedStyle(document.querySelector('header')).backgroundColor;
          return ['#proj-switch', '#thr-switch', '.bar-thr-sep', '.dk-head.bt-head .dk-tab.on'].map(s => [s, document.querySelector(s) ? getComputedStyle(document.querySelector(s)).color : 'missing', hd]); })()`);
      }
      await p.evalIn('document.documentElement.dataset.theme = "light"; 0');
      // Going somewhere else with a task open: the task gives way (R1-F1).
      // #396 (a10a4b5): with a task in front the name brings the PO's chat
      // forward; the ▾ beside it is always the menu.
      await openTask(p);
      await click(p, '#proj-switch .caret');
      await p.until("!document.getElementById('proj-menu').hidden", 5000);
      await click(p, `#proj-menu .pm-item[data-proj="${A.plain}"]`);
      await sleep(400);
      out.menuAway = await p.evalIn(MID);
      await openTask(p);
      await click(p, '#bar-home');
      await sleep(400);
      out.homeAway = await p.evalIn(MID);
      // A task opened from Home: the caret beside its project is that project's.
      await openTask(p);
      await click(p, '#proj-switch .caret');
      out.caretMenu = await p.evalIn(`(() => { const m = document.getElementById('proj-menu');
        return { name: document.getElementById('proj-switch-name').textContent, open: !m.hidden, on: (m.querySelector('.pm-item.on') || { dataset: {} }).dataset.proj || '' }; })()`);
      await click(p, '#proj-switch .caret');
      // The PO's row with a task open, and a PO opened from Needs you (#needs)
      // and from Home: the PO takes the middle, no drawer (R1-F2).
      await click(p, `#sw-list .sw-row[data-po="${A.proj}"]`);
      await poReady(p); await sleep(500);
      out.rowHome = { ...(await p.evalIn(MID)), peek: await p.evalIn('PO_PEEK') };
      await p.evalIn("goHome(); location.hash = '#needs'; 0");
      await sleep(300);
      out.needsHash = await p.evalIn(`({ hash: location.hash, focus: !!document.activeElement.closest('[data-group="needs"]'), mid: document.body.classList.contains('detail-open') })`);
      await click(p, `#sw-list .sw-row[data-po="${A.proj}"]`);
      await poReady(p); await sleep(400);
      out.rowNeeds = { ...(await p.evalIn(MID)), peek: await p.evalIn('PO_PEEK') };
      // Where the dock failed to load, a PO's row opens its drawer (#135 R1-F4).
      await p.evalIn('goHome(); PD.failed = "test"; 0'); await sleep(300);
      await click(p, `#sw-list .sw-row[data-po="${A.proj}"]`);
      await sleep(400);
      out.rowFailed = await p.evalIn(`({ peek: PO_PEEK, drawer: !document.getElementById('po-panel').hidden })`);
      await p.evalIn('PD.failed = ""; PO_PEEK = false; PO_PIN = ""; renderPo(); goHome(); 0'); await sleep(300);
      await p.evalIn('goHome(); 0');
      await sleep(300);
      await p.evalIn(`openPoOf(projectById(${JSON.stringify(A.proj)})); 0`);
      await poReady(p); await sleep(400);
      out.openPoHome = { ...(await p.evalIn(MID)), peek: await p.evalIn('PO_PEEK') };
      // A Workspace's file, searched and in Recent: its tool crumb goes back to
      // the tree, the file shown in it (R1-F3). The project's, then the task's.
      let wsView = '', readme = '';
      const wsUp = async (key, open, kind) => {
        wsView = `[...WS_VIEWS.values()].find(x => x.el && x.el.isConnected && x.ctx.kind === ${JSON.stringify(kind)})`;
        readme = (kind === 'task' ? '.pd-ws > .dp-pane ' : '') + '.wsp .wsp-tree .wse.file[data-path$="README.md"]';
        await open();
        await p.until(`!!document.querySelector(${JSON.stringify(readme)})`);
        await click(p, readme);
        await sleep(500);
        out[key + 'File'] = await p.evalIn(MID);
        for (const mode of ['search', 'recent']) {
          await p.evalIn(`(() => { const v = ${wsView}; wsOpenTab(v, v.sel);
            if (${JSON.stringify(mode)} === 'search') { v.find.q = 'README'; wsfSchedule(v); } else v.find.recent = true;
            wsfPaint(v); return 0; })()`);
          await sleep(500);
          const before = await p.evalIn(`(() => ({ hidden: ${wsView}.el.querySelector('.wsp-tree').hidden,
            trail: [...document.querySelectorAll('#bar-crumbs [data-crumb]')].map(e => e.dataset.crumb) }))()`);
          await click(p, '#bar-crumbs button[data-crumb="tool"]');
          await sleep(700);
          out[key + 'Up' + mode] = { ...(await p.evalIn(MID)), before, ...(await p.evalIn(`(() => { const v = ${wsView};
            const el = v.el.querySelector(${JSON.stringify(readme)});
            return { pane: v.pane, q: v.find.q, recent: v.find.recent, treeHidden: v.el.querySelector('.wsp-tree').hidden,
              mark: v.mark || '', shown: !!el && el.getBoundingClientRect().height > 0 }; })()`)) };
        }
      };
      await wsUp('plainWs', async () => { await go(p, A.plain, 'workspace'); }, 'project');
      // A task's file on a computer (#393): no trail; it is a tab in the bar.
      await go(p, A.proj); await poReady(p); await openTask(p); await click(p, '#po-dock .dk-strip-btn[data-dk-auto="workspace"]');
      await p.until(`!!document.querySelector('.pd-ws > .dp-pane .wsp .wsp-tree .wse.file[data-path$="README.md"]')`);
      await click(p, '.pd-ws > .dp-pane .wsp .wsp-tree .wse.file[data-path$="README.md"]');
      await sleep(500);
      out.taskWsFile = await p.evalIn(MID);
      await p.close();
    }
    // ---- a desktop opens on the last conversation (#135): the task the page
    // before remembered, open in the middle
    {
      const b = await page(1440, 900, false);
      await b.evalIn(`localStorage.setItem('cd-last-conv', JSON.stringify({ sid: ${sid} })); 0`);
      await b.close();
      const q = await page(1440, 900, false, true);
      await q.until('document.body.classList.contains("detail-open")', 20000);
      out.bootLast = { ...(await q.evalIn(MID)), sid: await q.evalIn(`SELECTED_SID === ${sid}`) };
      await q.close();
    }
    // ---- a tool hidden on a phone is a tab again on a desktop, and hidden again on the phone (R1-F4)
    {
      const r = await page(430, 932, true);
      await go(r, A.proj); await poReady(r); await sleep(400);
      await r.evalIn("PD.dock.setVisible('workspace', false); 0");
      await sleep(200);
      // The middle's own title tab (#148) is not a tool tab: leave it out.
      const tabs = `[...document.querySelectorAll('#po-dock .dk-stack .dk-tab')].filter(e => e.getBoundingClientRect().width > 0 && !e.closest('.dk-stack').contains(PD.els['po-chat'])).map(e => e.textContent.trim())`;
      out.bpPhone = { mid: await r.evalIn("document.body.classList.contains('mid')"), ws: await r.evalIn("PD.dock.isVisible('workspace')") };
      await c.send('Emulation.setTouchEmulationEnabled', { enabled: false }, r.sessionId);
      await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, r.sessionId);
      await r.until("document.body.classList.contains('mid')");
      await sleep(500);
      out.bpDesk = { ws: await r.evalIn("PD.dock.isVisible('workspace')"), tabs: await r.evalIn(tabs),
        strip: await r.evalIn("[...document.querySelectorAll('#po-dock .dk-strip-btn')].filter(e => e.getBoundingClientRect().width > 0).map(e => e.dataset.dkAuto)") };
      await c.send('Emulation.setDeviceMetricsOverride', { width: 430, height: 932, deviceScaleFactor: 3, mobile: true }, r.sessionId);
      await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, r.sessionId);
      await r.until("!document.body.classList.contains('mid')");
      await sleep(500);
      out.bpBack = { ws: await r.evalIn("PD.dock.isVisible('workspace')") };
      await r.close();
    }
    // ---- a phone keeps its own layout
    const q = await page(430, 932, true);
    await go(q, A.proj); await poReady(q); await sleep(400);
    await openTask(q);
    out.phone = await q.evalIn(MID);
    // #needs on a phone: what waits is its Inbox pane, over the conversation
    // (#307, 45838b8: a phone's home is a conversation; the list is a pane too).
    await q.evalIn('goHome(); 0'); await sleep(300);
    await go(q, A.proj); await sleep(300);
    await q.evalIn("location.hash = '#needs'; 0"); await sleep(400);
    out.phoneNeeds = await q.evalIn(`(() => { const ib = document.getElementById('ph-inbox');
      return { hash: location.hash, pane: PH_PANE, inbox: !!ib && !ib.hidden && ib.getBoundingClientRect().height > 0,
               list: !document.getElementById('switcher').hidden }; })()`);
    // The rows below are the task list's: a phone opens it from the switcher (#307).
    await q.evalIn("phPane(''); 0"); await sleep(200);
    await click(q, '#proj-switch'); await sleep(200);
    await click(q, '#proj-menu [data-ph-list]');
    await q.until('PH_PANE === "list" && !document.getElementById("switcher").hidden');
    await sleep(300);
    // A Needs you row's reason in full and its last screen, by touch (R1-F3).
    out.phoneDiag = await q.evalIn(`(() => {
      ATTENTION.items = [{ roomId: ${JSON.stringify(A.task)}, state: 'blocked', askKind: 'blocked', since: Date.now() / 1000,
                           reason: 'r'.repeat(120), lastLines: 'last line one\\nlast line two', projectId: ${JSON.stringify(A.proj)} }];
      swRender();
      const btn = document.querySelector('#sw-list .sw-diag-btn');
      if (!btn) return { none: true };
      const h = btn.getBoundingClientRect().height, folded = document.getElementById(btn.getAttribute('aria-controls')).hidden;
      btn.focus(); btn.click();
      const b2 = document.querySelector('#sw-list .sw-diag-btn'), panel = document.getElementById(b2.getAttribute('aria-controls'));
      const out = { h, folded, expanded: b2.getAttribute('aria-expanded'), shown: !panel.hidden && panel.getBoundingClientRect().height > 0,
                    text: panel.textContent, focus: document.activeElement === b2 };
      ATTENTION.items = []; SW_DIAG.clear(); swRender();
      return out; })()`);
    // A reason under 80 characters that two lines still cut at 360px: Details
    // shows because it is measured, not counted (#135 R2); one that fits has none.
    await c.send('Emulation.setDeviceMetricsOverride', { width: 360, height: 780, deviceScaleFactor: 3, mobile: true }, q.sessionId);
    await sleep(400);
    out.phoneClip = await q.evalIn(`(() => {
      const task = ${JSON.stringify(A.task)};
      const it = (roomId, reason) => ({ roomId, state: 'blocked', askKind: 'blocked', since: Date.now() / 1000, reason,
                                        projectId: ${JSON.stringify(A.proj)}, title: roomId });
      ATTENTION.items = [it(task, 'WWW_ADMIN_PASSWORD AND WWW_DATABASE_PASSWORD REQUIRED TO CONTINUE DEPLOYMENT.'), it('fake-short', 'logged out')];
      swRender();
      const N = '#sw-list [data-group="needs"] ';
      const btn = k => document.querySelector(N + '.sw-diag-btn[data-room="' + k + '"]');
      const why = document.querySelector(N + '.sw-row[data-room="' + task + '"] .sw-why');
      const long = btn(task), short = btn('fake-short');
      const r = { width: innerWidth, cut: why.scrollHeight > why.clientHeight, chars: why.textContent.length,
                  longShown: !!long && !long.hidden && long.getBoundingClientRect().height > 0, shortShown: !!short && !short.hidden };
      long.focus(); long.click();
      const l2 = btn(task), panel = document.getElementById(l2.getAttribute('aria-controls'));
      Object.assign(r, { open: !panel.hidden, text: panel.textContent, focus: document.activeElement === l2 });
      l2.click();
      Object.assign(r, { refolded: !btn(task).hidden && btn(task).getAttribute('aria-expanded') === 'false', refocus: document.activeElement === btn(task) });
      ATTENTION.items = []; SW_DIAG.clear(); swRender();
      return r; })()`);
    // Open, then widened until it fits: folding it hides Details, and the focus
    // goes to its row, not to the page (#135 R3).
    await q.evalIn(`(() => {
      ATTENTION.items = [{ roomId: ${JSON.stringify(A.task)}, state: 'blocked', askKind: 'blocked', since: Date.now() / 1000,
                           reason: 'WWW_ADMIN_PASSWORD AND WWW_DATABASE_PASSWORD REQUIRED TO CONTINUE DEPLOYMENT.',
                           projectId: ${JSON.stringify(A.proj)}, title: 'x' }];
      swRender();
      const b = document.querySelector('#sw-list [data-group="needs"] .sw-diag-btn:not([hidden])');
      b.focus(); b.click(); return 0; })()`);
    await c.send('Emulation.setDeviceMetricsOverride', { width: 430, height: 932, deviceScaleFactor: 3, mobile: true }, q.sessionId);
    await sleep(400);
    out.phoneWiden = await q.evalIn(`(() => {
      const task = ${JSON.stringify(A.task)}, N = '#sw-list [data-group="needs"] ';
      const b = document.querySelector(N + '.sw-diag-btn[data-room="' + task + '"]');
      const r = { focusBefore: document.activeElement === b };
      b.click();
      const b2 = document.querySelector(N + '.sw-diag-btn[data-room="' + task + '"]'), a = document.activeElement;
      Object.assign(r, { hidden: b2.hidden, onRow: a.matches(N + '.sw-row[data-room="' + task + '"]') });
      ATTENTION.items = []; SW_DIAG.clear(); swRender();
      return r; })()`);
    await q.close();
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def _rgb(s):
    import re
    m = re.findall(r"[\d.]+", s)
    return tuple(float(x) for x in m[:3])


def _lum(rgb):
    def ch(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = sorted((_lum(_rgb(a)), _lum(_rgb(b))), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class TheMiddle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-mid-", ignore_cleanup_errors=True)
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
        members = [{"identity": "claude", "agent": "claude", "cwd": str(home)},
                   {"identity": "codex", "agent": "codex", "cwd": str(home)}]
        po = chatroom.create_room("PO talk", members)
        dashboard.assign_session_project(po["id"], cls.proj)
        ok, why = dashboard.set_project_po(cls.proj, po["id"])
        assert ok, why
        task = chatroom.create_room("Brakes that squeal on a long descent after rain", [{"identity": "claude", "agent": "claude", "cwd": str(home)}])
        chatroom.post_message(task["id"], "user", "Why do the brakes squeal?")
        dashboard.assign_session_project(task["id"], cls.proj)
        cls.task = task["id"]
        (home / "README.md").write_text("# Motors\n", encoding="utf-8")
        ok, plain, _ = dashboard.register_project("Plain")
        assert ok, plain
        cls.plain = plain["id"]
        (Path(plain.get("home") or plain["path"]) / "README.md").write_text("# Plain\n", encoding="utf-8")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None   # a page closed mid-answer
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "proj": cls.proj, "plain": cls.plain, "task": cls.task, "shots": shots}
        script = base / "middle_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=400)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def full_height(self, g, what, fills=False):
        self.assertTrue(g["mid"], what)
        # The middle is the conversation's Dock stack (#148): its title bar sits right under the page bar.
        self.assertLessEqual(abs(g["panel"]["y"] - g["top"]), 1, f"{what}: starts under the bar")
        # #271 (29df769, f0a5f87): on a computer one Send box serves the workspace, under the
        # Dock: the middle reaches it, and it reaches the window's foot, clear of the edge by
        # its own margin (#333, fbe4ae4).
        self.assertIsNotNone(g["send"], f"{what}: the workspace's Send box is there")
        self.assertEqual(g["sendFor"], "task" if g["open"] else "po", f"{what}: aimed at the chat in the middle")
        self.assertLessEqual(abs(g["panel"]["b"] - g["send"]["y"]), 1, f"{what}: reaches the Send box")
        self.assertLessEqual(abs(g["send"]["b"] + g["sendPad"] - g["vh"]), 1, f"{what}: the Send box reaches the bottom")
        self.assertLessEqual(g["sendPad"], 16, f"{what}: a margin, not a gap")
        # The list is a Dock panel (#137): its splitter (5px) lies between it and the middle.
        self.assertEqual(g["panel"]["x"], g["listR"] + 5, f"{what}: from the list's right edge, past its splitter")
        self.assertGreater(g["listR"], 0, f"{what}: the task list is there")
        self.assertEqual(g["panel"]["r"], g["vw"] - g["strip"] - g["flyW"], f"{what}: to the tool strip (or the tool open beside it)")
        self.assertEqual(g["strip"], 44 if g["open"] or g["front"] else 0, f"{what}: the strip is 44px")
        self.assertIsNotNone(g["chat"], f"{what}: the conversation shows")
        if fills:
            # A chat fills its panel (#236), inside the panel's own padding; only Spec and Details prose keeps the column.
            pw = g["panel"]["r"] - g["panel"]["x"]
            self.assertGreater(g["chat"]["w"], g["convW"] + 1, f"{what}: no column")
            self.assertLessEqual(g["chat"]["w"], pw, f"{what}: inside the panel")
            self.assertGreaterEqual(g["chat"]["w"], pw - 64, f"{what}: the panel's width")
        else:
            self.assertLessEqual(g["chat"]["w"], g["convW"] + 1, f"{what}: a column")
        left, right = g["chat"]["x"] - g["panel"]["x"], g["panel"]["r"] - g["chat"]["r"]
        self.assertLessEqual(abs(left - right), 2, f"{what}: centred")
        self.assertGreater(g["chat"]["h"], g["vh"] * 0.6, f"{what}: the chat takes the height")
        self.assertLessEqual(g["scrollW"], g["vw"], f"{what}: no sideways scroll")
        self.assertLessEqual(g["scrollH"], g["vh"], f"{what}: no page scroll")
        self.assertLessEqual(g["header"], 50, f"{what}: the bar is one row")

    def test_the_po_and_a_task_open_full_height_in_the_middle(self):
        for w in (1280, 1440, 1728):
            with self.subTest(w=w):
                self.full_height(self.got[f"po{w}"], f"PO at {w}", fills=True)
                self.full_height(self.got[f"task{w}"], f"task at {w}", fills=True)

    def test_the_breadcrumb_names_where_you_are(self):
        po, task = self.got["po1440"], self.got["task1440"]
        self.assertEqual(po["project"], "Motors")
        self.assertEqual(po["trail"], [], "#386 (P372): no PO crumb")
        self.assertEqual(task["project"], "Motors")
        # #393: a computer's trail is the project alone; the task is named on its tab in the bar.
        self.assertTrue(po["barTabs"] and task["barTabs"], (po, task))
        self.assertEqual(task["trail"], [])
        self.assertTrue(any("Brakes" in t for t in task["tabs"]), task["tabs"])
        self.assertEqual(self.got["taskTool"]["trail"], [])
        self.assertEqual(self.got["taskTool"]["fly"], "changes")

    def test_the_tools_button_again_closes_it_and_keeps_the_conversation(self):
        self.assertEqual(self.got["taskTool"]["fly"], "changes")
        g = self.got["taskUp"]
        self.assertTrue(g["open"])
        self.assertIsNone(g["fly"], "the tool went back to the strip")
        self.assertEqual(g["trail"], [])

    def test_the_project_crumb_goes_to_its_pos_conversation(self):
        g = self.got["projectUp"]
        self.assertFalse(g["open"], "the task gave the middle back")
        self.assertEqual(g["front"], "po-chat")
        self.assertEqual(g["trail"], [])

    def test_a_po_tool_goes_back_to_the_po_chat(self):
        self.assertEqual(self.got["poTool"]["fly"], "board")
        self.assertEqual(self.got["poTool"]["trail"], [], "#393: no trail on a computer")
        self.assertIsNone(self.got["poUp"]["fly"])
        self.assertEqual(self.got["poUp"]["front"], "po-chat")
        self.assertEqual(self.got["poUp"]["trail"], [])

    def test_the_po_row_over_a_task_gives_the_middle_to_the_po(self):
        g = self.got["poRow"]
        self.assertFalse(g["open"])
        self.assertEqual(g["front"], "po-chat")
        self.full_height(g, "PO from its row", fills=True)

    def test_a_desktop_opens_on_the_last_conversation(self):
        g = self.got["bootLast"]
        self.assertTrue(g["open"] and g["sid"], "the task last open, in the middle")
        self.assertEqual(g["proj"], self.proj)

    def test_needs_lands_on_the_lists_needs_you(self):
        g = self.got["needsHash"]
        self.assertEqual(g["hash"], "", "the address is put back")
        self.assertTrue(g["focus"], "Needs you's head has the focus")

    def test_a_po_row_where_the_dock_failed_opens_its_drawer(self):
        self.assertEqual(self.got["rowFailed"], {"peek": True, "drawer": True})

    def test_a_project_without_a_po(self):
        g = self.got["plainWs"]
        self.assertEqual(g["project"], "Plain")
        self.assertEqual(g["trail"], [["tool", "Workspace", False]])
        u = self.got["plainUp"]
        self.assertEqual((u["ptab"], u["trail"]), ("tasks", []), "back to its board")

    def test_a_reload_comes_back_on_the_task_and_its_tool(self):
        g = self.got["reloaded"]
        self.assertTrue(g["open"])
        self.assertEqual(g["fly"], "spec")
        self.assertEqual(g["proj"], self.proj)

    def test_the_crumbs_are_legible_in_every_theme(self):
        for theme, rows in self.got["themes"].items():
            for sel, fg, bg in rows:
                with self.subTest(theme=theme, sel=sel):
                    self.assertNotEqual(fg, "missing", sel)
                    need = 3.0 if sel.endswith("-sep") else 4.5
                    self.assertGreaterEqual(contrast(fg, bg), need, f"{fg} on {bg}")

    def test_going_elsewhere_with_a_task_open_closes_it(self):
        g = self.got["menuAway"]
        self.assertFalse(g["open"], "the project menu")
        self.assertEqual((g["proj"], g["project"]), (self.plain, "Plain"))
        self.assertFalse(self.got["homeAway"]["open"], "the wordmark")
        self.assertIsNone(self.got["homeAway"]["proj"])

    def test_the_caret_is_the_named_projects(self):
        # #396 (a10a4b5): the ▾ is the menu; the name beside it, a task in front, brings the PO forward.
        self.assertEqual(self.got["caretMenu"], {"name": "Motors", "open": True, "on": self.proj})

    def test_a_po_opens_in_the_middle_from_anywhere(self):
        for key in ("rowHome", "rowNeeds", "openPoHome"):
            with self.subTest(key=key):
                g = self.got[key]
                self.assertFalse(g["open"])
                self.assertFalse(g["peek"], "no drawer")
                self.assertEqual((g["proj"], g["front"]), (self.proj, "po-chat"))
                self.full_height(g, key)

    def test_a_tasks_file_has_no_trail_on_a_computer(self):
        # #393: on a computer the bar names no task, tool or file: the task is its tab, the tool its strip button.
        f = self.got["taskWsFile"]
        self.assertEqual(f["trail"], [])
        self.assertEqual(f["fly"], "workspace")
        self.assertTrue(any("Brakes" in t for t in f["tabs"]), f["tabs"])

    def test_a_workspace_tool_crumb_goes_back_to_the_tree(self):
        # A project without a PO keeps its trail on a computer.
        for key in ("plainWs",):
            f = self.got[key + "File"]
            with self.subTest(key=key):
                self.assertEqual(f["trail"][-1][0], "file", "the file is a crumb")
                self.assertEqual((f["trail"][-2][0], f["trail"][-2][2]), ("tool", True), "its tool goes up")
            for mode in ("search", "recent"):
                g = self.got[key + "Up" + mode]
                with self.subTest(key=key, mode=mode):
                    self.assertTrue(g["before"]["hidden"], "the search hid the tree")
                    self.assertIn("file", g["before"]["trail"])
                    self.assertEqual((g["pane"], g["q"], g["recent"], g["treeHidden"]), ("tree", "", False, False))
                    # A plain project's file is a tab of the pane, so the tree takes its place.
                    self.assertNotIn("file", [t[0] for t in g["trail"]])
                    self.assertTrue(g["shown"], "the file is shown in the tree")
                    self.assertTrue(g["mark"].endswith("README.md"), g["mark"])

    def test_a_tool_hidden_on_a_phone_is_on_the_strip_on_a_desktop(self):
        self.assertEqual(self.got["bpPhone"], {"mid": False, "ws": False})
        self.assertTrue(self.got["bpDesk"]["ws"])
        self.assertEqual(self.got["bpDesk"]["tabs"], [], "no tabs on a desktop")
        # #311 (dfeed89) took the Needs you panel ("points") out of the Dock.
        self.assertEqual(self.got["bpDesk"]["strip"], ["changes", "workspace", "board", "spec"])
        self.assertFalse(self.got["bpBack"]["ws"], "the phone keeps what it hid")

    def test_a_phone_has_no_middle(self):
        g = self.got["phone"]
        self.assertFalse(g["mid"])
        self.assertTrue(g["crumbsShown"], "its breadcrumb is in the bar's second row (#129)")
        self.assertTrue(g["open"])

    def test_needs_on_a_phone_opens_its_inbox_pane(self):
        # #307 (45838b8): on a phone what waits is the Inbox pane, not the list.
        self.assertEqual(self.got["phoneNeeds"], {"hash": "", "pane": "inbox", "inbox": True, "list": False})

    def test_a_needs_you_rows_details_open_by_touch(self):
        g = self.got["phoneDiag"]
        self.assertNotIn("none", g, "a Details line under the row")
        self.assertGreaterEqual(g["h"], 44, "a touch target")
        self.assertTrue(g["folded"])
        self.assertEqual(g["expanded"], "true")
        self.assertTrue(g["shown"])
        self.assertIn("r" * 120, g["text"])
        self.assertIn("last line one\nlast line two", g["text"])
        self.assertTrue(g["focus"], "the focus stays on it across the redraw")

    def test_every_cut_reason_has_its_details(self):
        g = self.got["phoneClip"]
        self.assertEqual(g["width"], 360)
        self.assertTrue(g["cut"] and g["chars"] < 80, f"a short reason two lines cut: {g}")
        self.assertTrue(g["longShown"], "measured, not counted")
        self.assertFalse(g["shortShown"], "a reason that fits has no Details")
        self.assertTrue(g["open"])
        self.assertIn("REQUIRED TO CONTINUE DEPLOYMENT.", g["text"])
        self.assertTrue(g["focus"])
        self.assertTrue(g["refolded"] and g["refocus"], "folded again, it stays (still cut) and keeps the focus")

    def test_a_details_widened_away_hands_the_focus_to_its_row(self):
        g = self.got["phoneWiden"]
        self.assertTrue(g["focusBefore"], g)
        self.assertTrue(g["hidden"], f"it fits at 430px, so folded it has no Details: {g}")
        self.assertTrue(g["onRow"], f"the focus is on its row, not the page: {g}")


if __name__ == "__main__":
    unittest.main()

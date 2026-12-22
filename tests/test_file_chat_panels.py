"""#150: each open file, and as many chats as you like, each a Dock panel of
its own (the CEO's P105 and P110).

On a PO screen a file opened from the Files tree is a closable panel of the
dock (``file:<path>``, titled with the file's name, its path the tooltip, the
path bar over its viewer): the first beside the conversation, the next ones
tabs of the file panel last shown; the Files pane keeps the tree alone. A
task's chat is a panel of its own (``chat:<room>``, "#12 Title"): since #386
a plain click on a task of a project with a PO opens it as a tab of its own
after the PO's (the task panel in it, with the tab's chat page); a Ctrl/⌘
click or a middle click on its row opens it beside; its ⋯ holds the task's
actions. Both kinds survive a reload in their kept places (``cd-ws-panels``,
``cd-chat-panels``), can be split, moved and closed as any panel, and on a
phone are tabs of the one column. A chat panel polls its room every 10 s
while nobody types in it, every 30 s while it is off screen (session.html).

In headless Chrome over CDP, against a hub in a thread serving the pages,
with a project that has a PO (Motors), four tasks and three files in its
folder:

* a desktop (1440×900): three files from the tree → three file panels, the
  first beside the conversation, the others its stack-mates; the Files pane
  has no tab row and no viewer; one split under the conversation stays there
  (the middle keeps only the tools out); × on a tab closes it; a reload
  brings the two back where they were;
* a plain click on a row opens the task as a tab of the PO's stack (#386),
  its ⋯ the task's actions (no Open in new panel: it is one); × closes it and
  the task, a click opens it again with its chat page; the PO's tab in front
  closes the task, its tab stays; Ctrl+click and a middle click on rows open
  two more beside; each frame is its room's chat (a message said in it
  reaches its room and shows in it); a plain click on another row opens it
  in its tab, the panels stay; a plain click on a panelled task opens it there;
* requests per minute (/api/room, /api/ptys, /api/live) with one chat and
  with four: the chat panels nobody types in poll at a fifth of the rate
  (the numbers go in the report);
* a phone (390×844): the panels are tabs of the one column; no sideways scroll.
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
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import changes  # noqa: E402
import dashboard  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests import chrome_profile  # noqa: E402

NODE = shutil.which("node")
INDEX = (ROOT / "index.html").read_text(encoding="utf-8")
SESSION = (ROOT / "session.html").read_text(encoding="utf-8")
ACTIONS = (ROOT / "static" / "actions.js").read_text(encoding="utf-8")

CDP_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function launch() {
  const udd = chromeProfile(A);
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + udd, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--hide-scrollbars', '--disable-popup-blocking', '--window-size=1440,900', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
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
// The runtime panels: each one's kind, place in the layout (the path of
// child indexes down the root to its stack), box and tab; the Files pane;
// the file panels' bars; the middle.
const STATE = `(() => {
  const d = PD.dock, L = d.layout();
  const where = {};
  (function walk(n, p) { if (!n) return; if (n.t === 'stack') { n.panels.forEach(id => { where[id] = p.join('/') || 'root'; }); return; } (n.kids || []).forEach((k, i) => walk(k, p.concat(i))); })(L.root, []);
  const box = e => { if (!e) return null; const b = e.getBoundingClientRect(); return { x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height) }; };
  const rt = [...PD.rt.entries()].map(([id, e]) => ({ id, kind: e.kind, path: e.path || null, room: e.room || null, box: box(e.el), front: d.frontOf(id) === id, visible: d.isVisible(id), where: where[id] || null, mode: d.viewMode(id) }));
  const tabs = [...document.querySelectorAll('#po-dock .dk-tab[data-dk-tab]')].map(t => ({ id: t.dataset.dkTab, text: t.textContent, title: t.title, x: !!t.parentElement.querySelector('.dk-tab-x') }));
  const ws = PD.els.workspace.querySelector('.wsp');
  const files = ws ? { panelsCls: ws.classList.contains('ws-panels'), strip: !!ws.querySelector('.wst') && !ws.querySelector('.wst').hidden, viewers: ws.querySelectorAll('iframe.wsp-frame').length,
    side: box(ws.querySelector('.wsp-side')), wsp: box(ws), tree: ws.querySelectorAll('.wsp-tree .wse.file').length } : null;
  const panels = [...document.querySelectorAll('#po-dock .wfp')].map(el => ({ bar: !!el.querySelector('.wsp-bar'), crumbs: [...el.querySelectorAll('.wsc-list li')].map(li => li.textContent),
    frame: !!el.querySelector('iframe.wsp-frame.on'), note: el.querySelector('.wsp-note').textContent, own: (el.querySelector('.wsp-own') || {}).href || '' }));
  // #386: the open task is in its own tab (pdTabNow): the task panel there, and its chat frame.
  const dp = pdDpEl(), tf = dp && dp.querySelector('iframe.dp-session');
  return { rt, tabs, files, panels, chat: box(PD.els['po-chat']), where, sid: SELECTED_SID || null, task: pdTask(), tabNow: pdTabNow(),
    open: SELECTED_SID ? (rowBySid(SELECTED_SID) || {}).roomId || null : null, taskIn: dp && dp.closest('.pd-chat-x') ? dp.closest('.pd-chat-x').dataset.room : null,
    taskRoom: tf ? tf.dataset.room : null, taskSrc: tf ? tf.getAttribute('src') : null, frames: document.querySelectorAll('iframe.dp-session').length,
    detailFrames: document.querySelectorAll('#detail-panel iframe.dp-session').length, poOff: PO_PANEL.classList.contains('pd-off'),
    poFrame: !!pdChatFrame() && PO_PANEL.parentNode === PD.els['po-chat'], saved: { ws: localStorage.getItem('cd-ws-panels'), chats: localStorage.getItem('cd-chat-panels') },
    vw: innerWidth, scrollW: document.documentElement.scrollWidth, narrow: d.narrow(), fly: d.flyOpen(),
    avail: PD_ROOT.clientWidth - 44, need: pdNeedW(L.root) };
})()`;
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
    // A real click, as a person's: left, with modifier bits (2 = Ctrl), or the middle button.
    const click = async (sel, o = {}) => {
      const [x, y] = await evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) throw new Error('no ' + ${JSON.stringify(sel)}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
      for (const type of ['mousePressed', 'mouseReleased']) await c.send('Input.dispatchMouseEvent', { type, x, y, button: o.button || 'left', clickCount: 1, modifiers: o.modifiers || 0 }, sessionId);
    };
    const ready = () => until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 0 && ALL_ROWS.some(r => r.roomId === ' + JSON.stringify(A.tasks[0]) + ')', 30000);
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: "try { localStorage.setItem('cd-switcher-view', 'status'); } catch (e) {}" }, sessionId);   // the grouped list: its rows include a project's tasks (#189)
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensListDocked = true;' }, sessionId);   // the task list docked, as before #306 hid it on a computer
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await ready();
    return { evalIn, until, shot, click, ready, sessionId, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  // The project's PO screen; `keep`: the browser's layout and panels as saved (a reload).
  const go = (p, proj, keep) => p.evalIn(`(() => { if (!${!!keep}) { try { ['cd-list-dock', 'cd-list-dock-axis', 'cd-tool-strip', 'cd-tool-open', 'cd-phone-tabs', 'cd-ws-panels', 'cd-chat-panels'].forEach(k => localStorage.removeItem(k));
      Object.keys(localStorage).filter(k => k.startsWith('cd-ws:')).forEach(k => localStorage.removeItem(k)); } catch (e) {} }
    SW_DONE_OPEN = true; SELECTED_PROJECT = ${JSON.stringify(proj)}; PROJECT_TAB = 'tasks'; SB_DEST = ''; renderRows(); return 0; })()`);
  // (A phone's list is a pane over the conversation since #307: no rows drawn on a PO's screen.)
  const pdReady = (p, phone) => p.until('!!PD.dock && document.body.classList.contains("po-dock") && ' + (phone ? '' : '!!SW_EL.querySelector(".sw-row") && ') + 'PD.restored && !!PD.els.workspace.querySelector(".wsp-tree .wse.file[data-path]")', 30000);
  const row = r => `.sw-row[data-room="${r}"]`;
  const tool = id => `#po-dock .dk-strip-btn[data-dk-auto="${id}"]`;
  const fid = name => `[...PD.rt.keys()].find(k => k.startsWith('file:') && k.endsWith(${JSON.stringify(name.toLowerCase())}))`;
  // The file's panel, its viewer loaded.
  const FILE_ON = name => `(() => { const id = ${fid(name)}; const e = id && PD.rt.get(id); const f = e && e.el.querySelector('iframe.wsp-frame.on'); try { return !!f && f.contentDocument.readyState === 'complete' && f.contentWindow.location.pathname === '/fileview'; } catch (x) { return false; } })()`;
  const openFile = async (p, name) => {
    await p.evalIn(`[...PD.els.workspace.querySelectorAll('.wsp-tree .wse.file[data-path]')].find(x => x.dataset.path.endsWith(${JSON.stringify(name)})).click(); 0`);
    await p.until(FILE_ON(name), 20000); await sleep(300);
  };
  const HEAD = '#po-dock .dk-stack:has(> .dk-body > .pd-chat:not(.pd-chat-x))';
  const MENU = `(() => { const m = document.querySelector('.dk-menu.dk-options'); if (!m) return null;
    return { app: [...m.querySelectorAll('[data-dk-app]')].map(b => b.textContent), items: [...m.querySelectorAll('[data-dk-menu]')].map(b => b.dataset.dkMenu) }; })()`;
  // Esc in the open menu closes it (Dock listens on the menu; an Esc on the
  // page with a task's tab in front closes the task, #386).
  const MENU_ESC = `(() => { const m = document.querySelector('.dk-menu.dk-options'); if (m) m.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); return 0; })()`;
  const chatFrame = r => `(() => { const e = PD.rt.get('chat:' + ${JSON.stringify(r)}); return e && e.el.querySelector('iframe.dp-session'); })()`;
  const chatDrawn = r => `(() => { const f = ${chatFrame(r)}; try { return !!f && f.contentWindow.eval('typeof CHAT_DRAWN !== typeof void 0 && CHAT_DRAWN') === true; } catch (e) { return false; } })()`;
  const [TA, TB, TC, TD] = A.tasks;
  try {
    const p = await page(1440, 900);
    await go(p, A.proj); await pdReady(p); await sleep(800);
    // One chat (the PO's) for 12 s: the requests it makes.
    out.rate = { one: [Date.now()] };
    await sleep(12000);
    out.rate.one.push(Date.now());
    // Three files from the Files tree.
    await p.click(tool('workspace')); await p.until('PD.dock.flyOpen() === "workspace"', 5000); await sleep(300);
    for (const f of ['a.md', 'b.py', 'c.txt']) await openFile(p, f);
    out.three = await p.evalIn(STATE);
    await p.shot('150-three-files-1440');
    // One split under the conversation: it stays (only the tools are kept out of the middle).
    await p.evalIn(`(() => { const find = n => !n ? null : n.t === 'stack' ? (n.panels.includes('po-chat') ? n : null) : (n.kids || []).map(find).find(Boolean) || null;
      PD.dock.moveTo(${fid('b.py')}, { kind: 'stack', stack: find(PD.dock.layout().root) }, 'bottom'); return 0; })()`); await sleep(500);
    out.split = await p.evalIn(STATE);
    await p.shot('150-split-1440');
    // × on a tab closes the file (a real click on the front tab's ×).
    await p.evalIn(`PD.dock.activate(${fid('c.txt')}); 0`); await sleep(300);
    const cid = await p.evalIn(fid('c.txt'));
    const xSel = `#po-dock .dk-tab-wrap.on > .dk-tab-x[data-dk-close="${cid}"]`;
    // (The × shown: on the front tab, visible, and what a click there lands on.)
    out.xProbe = await p.evalIn(`(() => { const all = document.querySelectorAll('.dk-tab-x[data-dk-close="${cid}"]'), e = document.querySelector(${JSON.stringify(xSel)});
      if (!e) return { n: all.length, found: false };
      const r = e.getBoundingClientRect(), u = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return { n: all.length, found: true, box: [r.left, r.top, r.width, r.height], vis: getComputedStyle(e).visibility, under: u ? (u.closest('[data-dk-close]') === e ? 'x' : u.className) : null }; })()`);
    // (The Files flyout is still out: Dock closes it on the press, the row
    // widens under the pointer, and that click lands on nothing — a person's
    // first click shuts the flyout, the second closes the tab.)
    await p.click(xSel); await sleep(500);
    out.xFirst = await p.evalIn(`({ fly: PD.dock.flyOpen(), still: PD.rt.has(${JSON.stringify(cid)}) })`);
    if (out.xFirst.still) { await p.click(xSel); await sleep(500); }
    out.closed = await p.evalIn(STATE);
    out.closed.wsSaved = await p.evalIn(`(() => { const s = JSON.parse(localStorage.getItem('cd-ws:project:' + ${JSON.stringify(A.proj)}) || '{}'); return (s.tabs || []).map(t => t.path.split(/[\\\\/]/).pop()); })()`);
    // A reload: the two come back where they were.
    try { await p.evalIn('location.reload(); 0'); } catch (e) {}
    await sleep(1500); await p.ready(); await go(p, A.proj, true); await pdReady(p);
    await p.until(FILE_ON('a.md') + ' && ' + FILE_ON('b.py'), 20000); await sleep(800);
    out.reloaded = await p.evalIn(STATE);
    await p.shot('150-reloaded-1440');
    // #386: a plain click on a task of a project with a PO opens it as a tab of
    // its own, after the PO's (a tab of the PO's stack), the task panel in it.
    const TASK_IN = r => `!!SELECTED_SID && pdTabNow() && PD.rt.has('chat:' + ${JSON.stringify(r)}) && (pdDpEl().querySelector('iframe.dp-session') || {}).dataset?.room === ${JSON.stringify(r)}`;
    await p.click(row(TA));
    await p.until(TASK_IN(TA), 15000); await sleep(600);
    out.chatA = await p.evalIn(STATE);
    await p.shot('150-chat-panel-1440');
    // Its ⋯: the task's actions, no Open in new panel (it is one already).
    await p.click(`#po-dock .dk-stack:has(> .dk-body > .pd-chat-x[data-room="${TA}"]) [data-dk-act="menu"]`); await sleep(300);
    out.menu = await p.evalIn(MENU);
    await p.evalIn(MENU_ESC); await sleep(300);
    // × on the tab, then A's row: the tab and the task are back, with A's chat page
    // (the tab's page went with the tab).
    {
      const cidA = 'chat:' + TA, xA = `#po-dock .dk-tab-wrap.on > .dk-tab-x[data-dk-close="${cidA}"]`;
      await p.evalIn(`PD.dock.activate(${JSON.stringify(cidA)}); 0`); await sleep(300);
      await p.click(xA); await sleep(500);
      if (await p.evalIn(`PD.rt.has(${JSON.stringify(cidA)})`)) { await p.click(xA); await sleep(500); }
      out.backA = { gone: !(await p.evalIn(`PD.rt.has(${JSON.stringify(cidA)})`)), closedSid: await p.evalIn('SELECTED_SID || null') };
      await p.click(row(TA));
      await p.until(TASK_IN(TA), 15000); await sleep(600);
      Object.assign(out.backA, await p.evalIn(STATE));
      // The PO's tab in front (Esc): the task closes, its tab stays, a chat panel for the rest.
      await p.evalIn('document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); 0');
      await p.until(`PD.rt.has(${JSON.stringify(cidA)}) && !SELECTED_SID && PD.dock.frontOf('po-chat') === 'po-chat'`, 10000); await sleep(600);
      out.chatA2 = await p.evalIn(STATE);
    }
    // Ctrl+click and a middle click on rows: two more.
    await p.click(row(TB), { modifiers: 2 });
    await p.until(`PD.rt.has('chat:' + ${JSON.stringify(TB)})`, 10000); await sleep(400);
    await p.click(row(TD), { button: 'middle' });
    await p.until(`PD.rt.has('chat:' + ${JSON.stringify(TD)})`, 10000); await sleep(400);
    out.chats = await p.evalIn(STATE);
    // The chat panel's ⋯: the task's actions, no Open in new panel.
    await p.click(`#po-dock .dk-stack:has(> .dk-body > .pd-chat-x[data-room="${TB}"]) [data-dk-act="menu"]`); await sleep(300);
    out.chatMenu = await p.evalIn(MENU);
    await p.evalIn(MENU_ESC); await sleep(200);
    // A plain click on a fourth row opens it in a tab of its own (#386); the panels stay.
    await p.click(row(TC));
    await p.until(TASK_IN(TC), 15000); await sleep(600);
    out.third = await p.evalIn(STATE);
    await p.shot('150-four-chats-1440');
    // Each panel is its room's chat: said in it, a line reaches its room and shows in it.
    for (const r of [TA, TB, TD]) await p.until(chatDrawn(r), 20000);
    out.said = await p.evalIn(`(async () => {
      const sleep = ms => new Promise(r => setTimeout(r, ms)), res = {}, rooms = ${JSON.stringify([TA, TB, TD])};
      const frameOf = r => { const e = PD.rt.get('chat:' + r); return e && e.el.querySelector('iframe.dp-session'); };
      const says = (r, text) => { try { return frameOf(r).contentDocument.body.innerText.includes(text); } catch (e) { return false; } };
      for (const r of rooms) {
        const f = frameOf(r), d = f.contentDocument, text = 'Said in panel ' + rooms.indexOf(r) + ' of three';
        d.querySelector('#input').value = text;
        res[r] = { typed: d.querySelector('#input').value === text };
        // The panel's own Send (the chat page's path: it posts to its room and empties the box).
        d.querySelector('#send').click();
        let sent = false;
        for (let i = 0; i < 80 && !sent; i++) { sent = d.querySelector('#input').value === ''; if (!sent) await sleep(250); }
        res[r].sent = sent;
      }
      for (const r of rooms) {
        const text = 'Said in panel ' + rooms.indexOf(r) + ' of three';   // no room id: that is its chip (#202)
        const room = await fetch('/api/room?id=' + encodeURIComponent(r)).then(x => x.json());
        // (The hub adds its [point Pn] line under what the user says.)
        res[r].inRoom = (room.messages || []).some(m => String(m.text || '').startsWith(text));
        let shown = false;
        for (let i = 0; i < 160 && !shown; i++) { shown = says(r, text); if (!shown) await sleep(250); }
        res[r].shown = shown;
        res[r].others = rooms.filter(o => o !== r).every(o => !says(o, text));
      }
      return res; })()`);
    // Four chats for 12 s: the requests they make.
    out.rate.four = [Date.now()];
    await sleep(12000);
    out.rate.four.push(Date.now());
    // A plain click on a panelled task opens it in its panel, brought to the front (#386); the other tabs stay.
    await p.evalIn(`PD.dock.activate('chat:' + ${JSON.stringify(TB)}); 0`); await sleep(200);
    await p.click(row(TA));
    await p.until(TASK_IN(TA), 15000); await sleep(600);
    out.revealA = await p.evalIn(STATE);
    // Hidden behind a tab: the chat there polls every 30 s (its frame knows from
    // the host's class). D is a tab of B's stack (the row had no room for it).
    await p.evalIn(`PD.dock.activate('chat:' + ${JSON.stringify(TD)}); 0`); await sleep(300);
    out.offScreen = await p.evalIn(`(() => { const f = ${chatFrame(TB)}; try { return { off: f.contentWindow.chatOffScreen(), slow: f.contentWindow.chatSlow(), cls: !!f.closest('.dk-off') }; } catch (e) { return String(e); } })()`);
    out.offScreen.state = await p.evalIn(STATE);
    // The open task's tab in front of the PO's (A again): the PO's chat is off
    // screen, polling every 30 s; Esc brings the PO's tab back (#386): the task
    // closes and the PO's chat, on screen again, polls at once.
    await p.click(row(TA));
    await p.until(TASK_IN(TA) + ` && PD.dock.frontOf('po-chat') === 'chat:' + ${JSON.stringify(TA)}`, 15000); await sleep(600);
    await p.evalIn(`(() => { const w = pdChatFrame().contentWindow; w.__polls = []; const f0 = w.fetch;
      w.fetch = (u, o) => { if (String(u).startsWith('/api/room?')) w.__polls.push(Date.now()); return f0(u, o); };
      w.__shown = 0; w.addEventListener('message', e => { if (e.data && e.data.ensemble === 'shown') w.__shown++; }); return 0; })()`);
    out.poWake = { before: await p.evalIn('({ off: pdChatFrame().contentWindow.chatOffScreen(), task: pdTask(), front: PD.dock.frontOf("po-chat") })') };
    const t0 = Date.now();
    await p.evalIn('document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); 0');
    await p.until('!pdTask() && PD.dock.frontOf("po-chat") === "po-chat"', 10000); await sleep(3000);
    out.poWake.after = await p.evalIn(`({ off: pdChatFrame().contentWindow.chatOffScreen(), polls: pdChatFrame().contentWindow.__polls.map(t => t - ${t0}), shown: pdChatFrame().contentWindow.__shown, tabA: PD.rt.has('chat:' + ${JSON.stringify(TA)}),
      poFrame: !!pdChatFrame() && PO_PANEL.parentNode === PD.els["po-chat"] })`);
    // Show in Workspace on a panelled task (A; the IDE action off the hub):
    // the task opens in its tab (#386: its one chat page), its Files tool
    // comes out — nobody else's; the other chat panels stay.
    await p.evalIn(`openWorkspaceTab(ALL_ROWS.find(r => r.roomId === ${JSON.stringify(TA)}).sessionId); 0`);
    await p.until(TASK_IN(TA) + ` && pdToolOn('workspace')`, 15000); await sleep(600);
    out.showInWs = await p.evalIn(`({ open: (rowBySid(SELECTED_SID) || {}).roomId, taskIn: (pdDpEl().closest('.pd-chat-x') || {}).dataset?.room, frames: document.querySelectorAll('iframe.dp-session[data-room="' + ${JSON.stringify(TA)} + '"]').length,
      files: pdToolOn('workspace'), forTask: PD.els.workspace.classList.contains('pd-for-task'),
      chats: [...PD.rt.values()].filter(e => e.kind === 'chat').map(e => e.room).sort(), saved: localStorage.getItem('cd-chat-panels') })`);
    await p.close();
    // A phone: the panels are tabs of the one column.
    const ph = await page(390, 844, true);
    await go(ph, A.proj, true); await pdReady(ph, true); await sleep(1200);
    out.phone = await ph.evalIn(STATE);
    await ph.shot('150-phone-390');
    // The tab the person left on (Board) is the one a reload opens on; a
    // file or chat tab goes behind the conversation.
    await ph.evalIn('PD.dock.activate("board"); 0'); await sleep(400);
    out.phoneReload = { left: await ph.evalIn('PD.dock.frontOf("po-chat")') };
    try { await ph.evalIn('location.reload(); 0'); } catch (e) {}
    await sleep(1500); await ph.ready(); await go(ph, A.proj, true); await pdReady(ph, true); await sleep(800);
    out.phoneReload.board = await ph.evalIn('PD.dock.frontOf("po-chat")');
    await ph.evalIn(`PD.dock.activate('chat:' + ${JSON.stringify(TB)}); 0`); await sleep(400);
    try { await ph.evalIn('location.reload(); 0'); } catch (e) {}
    await sleep(1500); await ph.ready(); await go(ph, A.proj, true); await pdReady(ph, true); await sleep(800);
    out.phoneReload.chat = await ph.evalIn('PD.dock.frontOf("po-chat")');
    await ph.close();
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""

REQS: list = []


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class FilesAndChatsAsPanels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-fcp-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        cls.root = base / "EnsembleProjects"
        cls.root.mkdir()
        (base / "transcripts").mkdir()
        (base / "cs").mkdir()
        orig_get = dashboard.Handler.do_GET

        def counted(self):
            REQS.append((time.time() * 1000, self.path))
            return orig_get(self)

        def resumed(self, room_full, text="", to="", key="", quiet=False):
            if text:
                chatroom.post_message(room_full["id"], "user", text, to=to or "")
            return {"resumed": False, "queued": 0, "delivered": 1 if text else 0}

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
            mock.patch.object(dashboard.Handler, "do_GET", counted),
            # Send in a stopped room's chat resumes its agents (session.html →
            # /api/room/resume): here the line only lands in the room.
            mock.patch.object(dashboard.Handler, "_resume_room", resumed),
            # No live line, whichever server listens (503 at /api/events): this file measures the
            # pace of asking without one; test_chat_listens_cdp has the chat that listens (#490).
            mock.patch.object(changes, "full", lambda: True),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)
        ok, proj, _ = dashboard.register_project("Motors")
        assert ok, proj
        cls.proj = proj["id"]
        home = Path(proj.get("home") or proj["path"])
        for name, text in (("a.md", "# A\n\nThe first file.\n"), ("b.py", "print('b')\n" * 40), ("c.txt", "c\n" * 10)):
            (home / name).write_text(text, encoding="utf-8")
        members = [{"identity": "claude", "agent": "claude", "cwd": str(home)}]
        po = chatroom.create_room("PO talk", members)
        dashboard.assign_session_project(po["id"], cls.proj)
        ok, why = dashboard.set_project_po(cls.proj, po["id"])
        assert ok, why
        chatroom.post_message(po["id"], "user", "Hello PO", to="claude")
        cls.tasks = []
        # (Two agents: a solo room's chat is its agent's transcript, which these
        # have none of; a team room's chat is the room's messages.)
        team = [{"identity": "claude", "agent": "claude", "cwd": str(home)}, {"identity": "codex", "agent": "codex", "cwd": str(home)}]
        for title in ("Brakes that squeal", "Wipers that smear", "A horn that honks twice", "Lights that flicker"):
            t = chatroom.create_room(title, team)
            chatroom.post_message(t["id"], "user", "About: " + title)
            dashboard.assign_session_project(t["id"], cls.proj)
            cls.tasks.append(t["id"])
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None   # a page closed mid-answer
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "proj": cls.proj, "tasks": cls.tasks, "shots": shots}
        script = base / "fcp_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=600)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    # The requests of a kind within a window, per minute.
    @classmethod
    def per_minute(cls, window, prefix):
        t0, t1 = window
        n = sum(1 for t, p in REQS if t0 <= t <= t1 and p.startswith(prefix))
        return n * 60000 / max(1, t1 - t0)

    def files(self, g):
        return [e for e in g["rt"] if e["kind"] == "file"]

    def test_three_files_are_three_panels_beside_the_conversation(self):
        g = self.got["three"]
        f = self.files(g)
        self.assertEqual([e["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for e in f], ["a.md", "b.py", "c.txt"])
        self.assertTrue(all(e["id"].startswith("file:") and e["visible"] for e in f), f)
        self.assertEqual(len({e["where"] for e in f}), 1, "the later ones are tabs of the first's stack")
        self.assertNotEqual(f[0]["where"], g["where"]["po-chat"], "beside the conversation, not in its stack")
        self.assertGreater(f[0]["box"]["x"], g["chat"]["x"] + g["chat"]["w"] - 1, "at its right")
        self.assertEqual([e["front"] for e in f], [False, False, True], "the last opened in front")
        tabs = {t["id"]: t for t in g["tabs"] if t["id"].startswith("file:")}
        # #447 (3f87bcc): a tab is the file's readable name: a.md's heading ("# A"), else its name.
        self.assertEqual(sorted(t["text"] for t in tabs.values()), ["A", "b.py", "c.txt"], "a tab is the file's readable name")
        for e in f:
            self.assertIn(e["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1], tabs[e["id"]]["title"], "its tooltip is the path")
            self.assertNotEqual(tabs[e["id"]]["title"], tabs[e["id"]]["text"])
        self.assertTrue(tabs[f[2]["id"]]["x"], "the front tab has its ×")
        self.assertEqual(len(g["panels"]), 3)
        for pnl in g["panels"]:
            self.assertTrue(pnl["bar"] and pnl["frame"] and not pnl["note"], pnl)
            self.assertTrue(pnl["crumbs"] and pnl["own"].find("/fileview?") > 0, pnl)
        fs = g["files"]
        self.assertTrue(fs["panelsCls"], "the Files pane is the tree alone")
        self.assertFalse(fs["strip"], "no tab row in Files")
        self.assertEqual(fs["viewers"], 0, "no viewer in Files")
        self.assertGreaterEqual(fs["side"]["w"], fs["wsp"]["w"] - 2, "the tree takes the whole pane")
        self.assertLessEqual(g["scrollW"], g["vw"])
        self.assertIn('"kind":"project"', g["saved"]["ws"] or "", "the Workspace is remembered as having panels")

    def test_a_file_split_under_the_conversation_stays_there(self):
        g = self.got["split"]
        b = next(e for e in self.files(g) if e["path"].endswith("b.py"))
        self.assertNotEqual(b["where"], g["where"]["po-chat"])
        self.assertGreaterEqual(b["box"]["y"], g["chat"]["y"] + g["chat"]["h"] - 6, "under the conversation")
        self.assertLess(abs(b["box"]["x"] - g["chat"]["x"]), 6, "in its column")

    def test_the_tabs_close_closes_the_file_and_a_reload_brings_the_rest_back(self):
        g = self.got["closed"]
        names = [e["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for e in self.files(g)]
        self.assertEqual(sorted(names), ["a.md", "b.py"], "c.txt closed")
        self.assertEqual(sorted(g["wsSaved"]), ["a.md", "b.py"], "its tab went from the Workspace's saved tabs")
        r = self.got["reloaded"]
        back = {e["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1]: e for e in self.files(r)}
        self.assertEqual(sorted(back), ["a.md", "b.py"])
        for e in self.files(g):
            name = e["path"].rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
            self.assertEqual(back[name]["where"], e["where"], f"{name} is back in its place")
            self.assertEqual(back[name]["box"]["y"] > g["chat"]["y"] + 20, e["box"]["y"] > g["chat"]["y"] + 20, name)
        self.assertEqual(len(r["panels"]), 2)
        self.assertTrue(all(pnl["frame"] for pnl in r["panels"]), "each viewer loaded again")

    def test_a_task_opens_as_a_tab_after_the_po(self):
        # #386: a plain click on a task of a project with a PO opens it as a tab
        # of its own in the PO's stack, the task panel in it with the tab's chat.
        g = self.got["chatA"]
        chats = [e for e in g["rt"] if e["kind"] == "chat"]
        self.assertEqual([e["room"] for e in chats], [self.tasks[0]])
        self.assertTrue(g["tabNow"] and g["task"], "the task is open, in its tab")
        self.assertEqual(g["open"], self.tasks[0])
        self.assertEqual(g["taskIn"], self.tasks[0], "the task panel is in the task's tab")
        self.assertEqual(g["taskRoom"], self.tasks[0], "with the task's chat")
        self.assertEqual(g["frames"], 1, "one chat page for the task: the tab's, lent to the task panel")
        self.assertEqual(g["detailFrames"], 1)
        self.assertEqual(chats[0]["where"], g["where"]["po-chat"], "a tab of the PO's stack")
        self.assertTrue(chats[0]["front"], "in front")
        tab_ids = [t["id"] for t in g["tabs"]]
        self.assertEqual(tab_ids[:2], ["po-chat", chats[0]["id"]], "after the PO's tab, which stays first")
        tab = next(t for t in g["tabs"] if t["id"] == chats[0]["id"])
        self.assertEqual(tab["text"], "Brakes that squeal", "named after the task (a numbered task says #12 first)")
        self.assertTrue(tab["x"], "closable")
        m = self.got["menu"]
        self.assertTrue(m and m["app"], m)
        self.assertNotIn("Open in new panel", m["app"], "the task's tab is a panel already")
        self.assertIn("Rename…", m["app"])

    def test_a_tab_closed_and_opened_again_has_its_chat(self):
        # × on the task's tab closes it and the task; the row opens the tab
        # again with a chat page of its own, not the task's header over an
        # empty pane.
        g = self.got["backA"]
        self.assertTrue(g["gone"], "the × closed the tab")
        self.assertIsNone(g["closedSid"], "and the task with it")
        self.assertEqual([e["room"] for e in g["rt"] if e["kind"] == "chat"], [self.tasks[0]], "the tab is back")
        self.assertEqual(g["open"], self.tasks[0])
        self.assertEqual(g["taskRoom"], self.tasks[0], "with its own chat page")
        self.assertIn("/session?id=" + self.tasks[0], g["taskSrc"])
        # The PO's tab in front: the task closes, its tab stays.
        g2 = self.got["chatA2"]
        chats = [e for e in g2["rt"] if e["kind"] == "chat"]
        self.assertEqual([e["room"] for e in chats], [self.tasks[0]])
        self.assertIsNone(g2["sid"])
        self.assertTrue(g2["poFrame"], "the PO's chat is in its tab")

    def test_ctrl_click_and_a_middle_click_open_more_and_their_menu_is_the_tasks(self):
        g = self.got["chats"]
        chats = [e for e in g["rt"] if e["kind"] == "chat"]
        self.assertEqual([e["room"] for e in chats], [self.tasks[0], self.tasks[1], self.tasks[3]])
        self.assertIsNone(g["sid"], "a Ctrl+click and a middle click open no task")
        a, b, d = chats
        # Each new chat goes beside the chat panel last shown while the row has
        # room for one more (its minimum, 360, after what the row needs and a
        # bar), else it is a tab of that panel's stack: the rule, checked
        # against the room there was as each opened. (A is a tab of the PO's
        # stack, #386: B goes beside it, or into that stack.)
        before = self.got["chatA2"]
        self.assertGreater(before["need"], 0)
        fits_b = before["avail"] - before["need"] - 5 >= 360
        if fits_b:
            self.assertGreaterEqual(b["box"]["x"], a["box"]["x"] + a["box"]["w"] - 6, "B beside A: it fit")
            self.assertNotEqual(b["where"], a["where"])
        else:
            self.assertEqual(b["where"], a["where"], f"B a tab of A's stack: no room ({before['avail']} - {before['need']})")
        self.assertEqual(d["where"], b["where"], f"D a tab of B's stack at 1440: no room ({g['avail']} - {g['need']})")
        self.assertLessEqual(g["scrollW"], g["vw"], "nothing pushed off screen")
        self.assertEqual(json.loads(g["saved"]["chats"]), [self.tasks[0], self.tasks[1], self.tasks[3]], "remembered per browser")
        m = self.got["chatMenu"]
        self.assertTrue(m and m["app"], m)
        self.assertNotIn("Open in new panel", m["app"], "a chat panel is one already")
        for label in ("Rename…", "Delete task…", "Agents and models…"):
            self.assertIn(label, m["app"])
        self.assertIn("close", m["items"], "Dock's own Close")

    def test_a_plain_click_opens_a_tab_and_a_panelled_task_opens_in_its_panel(self):
        # #386: a plain click opens the task in a tab of its own; the panels stay.
        g = self.got["third"]
        self.assertEqual((g["open"], g["taskIn"], g["taskRoom"]), (self.tasks[2],) * 3)
        self.assertTrue(g["task"] and g["tabNow"])
        c = next(e for e in g["rt"] if e["room"] == self.tasks[2])
        self.assertEqual(c["where"], g["where"]["po-chat"], "a tab of the PO's stack")
        self.assertEqual(sorted(e["room"] for e in g["rt"] if e["kind"] == "chat"), sorted(self.tasks), "the panels stay")
        r = self.got["revealA"]
        self.assertEqual((r["open"], r["taskIn"]), (self.tasks[0], self.tasks[0]), "the panelled task opens in its panel")
        a = next(e for e in r["rt"] if e["room"] == self.tasks[0])
        self.assertTrue(a["front"] and a["visible"], "the panel came to the front")
        self.assertEqual(sorted(e["room"] for e in r["rt"] if e["kind"] == "chat"), sorted(self.tasks), "the other tabs stay")

    def test_each_panel_is_its_rooms_chat(self):
        s = self.got["said"]
        for r in (self.tasks[0], self.tasks[1], self.tasks[3]):
            self.assertEqual(s[r], {"typed": True, "sent": True, "inRoom": True, "shown": True, "others": True}, r)

    def test_the_po_chat_catches_up_when_its_tab_comes_back(self):
        # #386: the open task's tab in front of the PO's puts the PO's chat out
        # of sight; Esc brings the PO's tab back, the task's tab stays.
        w = self.got["poWake"]
        self.assertEqual(w["before"], {"off": True, "task": True, "front": "chat:" + self.tasks[0]},
                         "with the task's tab in front the PO's chat is out of sight")
        self.assertFalse(w["after"]["off"])
        self.assertTrue(w["after"]["poFrame"], "the PO's chat is in its tab")
        self.assertTrue(w["after"]["tabA"], "the task's tab stays")
        # #456 (PO 5): its tab back in front tells the chat it is shown (as a
        # task tab's is, #150), so it polls at once and opens at its latest
        # message, not at its next tick nor at the off-screen rate.
        self.assertGreaterEqual(w["after"]["shown"], 1, "the PO's chat is told it is shown")
        self.assertTrue([t for t in w["after"]["polls"] if t < 1500], f"it polls now, not in 30 s: {w['after']['polls']}")

    def test_show_in_workspace_on_a_panelled_task_opens_it_in_its_tab(self):
        # #386: the task opens in its tab, which holds its one chat page.
        g = self.got["showInWs"]
        self.assertEqual((g["open"], g["taskIn"]), (self.tasks[0], self.tasks[0]), "the task is open in its tab")
        self.assertEqual(g["frames"], 1, "one chat page for the task")
        self.assertEqual(g["chats"], sorted(self.tasks), "the chat panels stay")
        self.assertEqual(sorted(json.loads(g["saved"])), sorted(self.tasks), "and are remembered")
        self.assertTrue(g["files"], "its Files tool is out")
        self.assertTrue(g["forTask"], "showing the task's files, not the project's")

    def test_a_phone_reload_opens_on_the_tab_left_unless_it_is_a_panel(self):
        r = self.got["phoneReload"]
        self.assertEqual(r["left"], "board")
        self.assertEqual(r["board"], "board", "a tool tab left in front is the one a reload opens on")
        self.assertEqual(r["chat"], "po-chat", "a chat panel's tab goes behind the conversation")

    def test_a_chat_behind_a_tab_knows_it_is_off_screen(self):
        o = dict(self.got["offScreen"])
        st = o.pop("state")
        b = next(e for e in st["rt"] if e["room"] == self.tasks[1])
        d = next(e for e in st["rt"] if e["room"] == self.tasks[3])
        self.assertEqual(b["where"], d["where"], "B and D share a stack")
        self.assertTrue(d["front"] and not b["front"], "D in front, B behind it")
        self.assertEqual(o, {"off": True, "slow": True, "cls": True}, o)

    def test_the_tabs_x_is_the_front_tabs_and_visible(self):
        x = self.got["xProbe"]
        self.assertTrue(x["found"], x)
        self.assertEqual(x["vis"], "visible", x)
        self.assertEqual(x["under"], "x", x)
        # With the Files flyout out, the first click on it shuts the flyout
        # (Dock's: the row widens under the pointer); the file stays.
        self.assertEqual(self.got["xFirst"], {"fly": None, "still": True})

    def test_chat_panels_poll_less(self):
        one, four = self.got["rate"]["one"], self.got["rate"]["four"]
        rooms = lambda w: self.per_minute(w, "/api/room?")
        total = lambda w: sum(self.per_minute(w, p) for p in ("/api/room?", "/api/ptys", "/api/live"))
        self.assertGreater(rooms(one), 15, f"the one chat polls its room every 2 s: {rooms(one):.0f}/min")
        mid = self.per_minute(four, "/api/room?id=" + self.tasks[2])
        self.assertGreater(mid, 15, f"the open task's chat (in its tab, #386) polls every 2 s: {mid:.0f}/min")
        seen = {e["room"]: e for e in self.got["third"]["rt"] if e["kind"] == "chat"}
        for r in (self.tasks[0], self.tasks[1], self.tasks[3]):   # (A behind C's tab in the PO's stack, #386)
            rate = self.per_minute(four, "/api/room?id=" + r)
            self.assertLessEqual(rate, 12, f"a chat panel nobody types in polls every 10 s: {rate:.0f}/min")
            # (One behind a tab polls every 30 s: in a 12 s window maybe not at all.)
            if seen[r]["front"]:
                self.assertGreater(rate, 0, f"but one on screen polls: {rate:.0f}/min")
        self.assertTrue(any(seen[r]["front"] for r in seen), seen)
        self.assertLess(total(four), total(one) * 2.6, f"four chats cost less than twice one: {total(one):.0f} → {total(four):.0f} requests/min")
        print(f"\n[#150] requests/min: one chat {total(one):.0f} (room {rooms(one):.0f}); four chats {total(four):.0f} (rooms {rooms(four):.0f})")

    def test_a_phone_has_the_panels_as_tabs(self):
        g = self.got["phone"]
        self.assertTrue(g["narrow"])
        rt = g["rt"]
        # (#386, 6bb8a5c: the four tasks' chats are kept, a phone keeps the
        # middle: a task it opens there, the one open last (A) when the page
        # restores it, is not a panel; every other is. Two files.)
        self.assertEqual(sorted(e["kind"] for e in rt if e["kind"] != "chat"), ["file"] * 2)
        chats = [e["room"] for e in rt if e["kind"] == "chat"]
        self.assertIn(g["open"], (None, self.tasks[0]))
        self.assertNotIn(g["open"], chats, "the open task is in the middle, not a panel")
        self.assertEqual(sorted(chats + ([g["open"]] if g["open"] else [])), sorted(self.tasks), "every task's chat kept")
        self.assertEqual({e["where"] for e in rt} | {g["where"]["po-chat"]}, {"root"}, "every panel a tab of the one column")
        self.assertEqual(g["scrollW"], g["vw"], "no sideways scroll")

    def test_the_static_wiring(self):
        self.assertIn("closest('.panel-btn')", INDEX)
        self.assertIn("id: 'panel'", ACTIONS)
        self.assertIn("data-chat-slow", SESSION)
        self.assertIn(".dk-off, .dk-parking, .pd-off", SESSION)
        self.assertIn("'file:' + wsNorm(path)", INDEX)
        self.assertIn("dock-removed", INDEX)
        self.assertIn("if (wasOff && !off) pdWakeChat(pdChatFrame());", INDEX)
        self.assertIn("if (f !== 'po-chat' && PD.rt.has(f)) PD.dock.activate(front0 && front0 !== f && PD.els[front0] && !PD.rt.has(front0) ? front0 : 'po-chat');", INDEX)


if __name__ == "__main__":
    unittest.main()

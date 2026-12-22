"""Inbox and Projects on one left strip; the Tasks panel goes (#322, P289).
On a computer the left strip holds two buttons, Inbox and Projects, one panel
open at a time as the tools on the PO dock's right strip. In headless Chrome
over CDP, against a hub in a thread serving the pages.

Three projects: Motors (a PO with an answer to check, so one Inbox row),
Wheels (a PO) and Alpha (none), a task and a session in no project. Checked:

* at 1440x900 and 1728x1117 a fresh browser shows the Inbox pinned at x 0,
  260 wide: open and pinned, it gives back the left strip's width, so no strip
  shows and its heading carries the count (#358); the PO dock has no Inbox;
  the bar's Inbox button gives way;
* − puts the Inbox away: the strip comes back with its icon and the count, the
  same as the heading's; the icon opens it again, without the strip; a reload
  keeps either; floating, in its window or unpinned, the strip stays;
* the Projects button puts the Projects panel in the Inbox's place: All, every
  project with its count, the task in no project as its own row; the Inbox
  button brings the Inbox back;
* a project row: with a PO opens it, without one opens its page (the Board);
  the Board out on the right follows the project picked; All shows every
  project's Inbox; a task in no project opens its conversation; Make PO from
  the row's dots and from a right click;
* the Inbox pinned, on its strip, floating and in its window, back pinned in
  Projects' column; on the other side;
* the ⋯ tail's Inbox (no Panels ▾ on a computer, #386); a reload keeps the layout; Reset layout puts the default
  back;
* a layout saved before (the Inbox in the PO dock, or with the Tasks panel)
  opens with Inbox and Projects on the left strip, the Inbox as the person
  kept it, nothing slid out;
* 800x600 overflows nothing; a phone (390x844) has no list dock and keeps the
  Inbox as a tab of the PO dock;
* the page threw nothing meanwhile.

Screenshots go to $ENSEMBLE_SHOTS when it is set. Skipped without Node or
Chrome.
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

NODE = shutil.which("node")
WIDTHS = [(1440, 900), (1728, 1117)]
# Layouts saved by main at 1bcc2bd (before #322) at 1440x900: the list dock's
# #306 default (the list hidden) and the PO dock with its Inbox docked, on its
# strip and floating.
OLD = {
 "ld": "{\"v\":1,\"root\":{\"t\":\"stack\",\"panels\":[\"page\"],\"active\":\"page\"},\"floats\":[],\"auto\":[],\"hidden\":[{\"id\":\"list\",\"was\":{\"kind\":\"dock\",\"home\":null}}],\"out\":{}}",
 "pinned": "{\"v\":1,\"root\":{\"t\":\"split\",\"dir\":\"row\",\"kids\":[{\"t\":\"stack\",\"panels\":[\"inbox\"],\"active\":\"inbox\",\"size\":280},{\"t\":\"stack\",\"panels\":[\"po-chat\"],\"active\":\"po-chat\"}]},\"floats\":[],\"auto\":[{\"id\":\"changes\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"workspace\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"board\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"spec\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":480}],\"hidden\":[],\"out\":{}}",
 "unpinned": "{\"v\":1,\"root\":{\"t\":\"stack\",\"panels\":[\"po-chat\"],\"active\":\"po-chat\"},\"floats\":[],\"auto\":[{\"id\":\"changes\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"workspace\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"board\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"spec\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":480},{\"id\":\"inbox\",\"edge\":\"left\",\"size\":280,\"home\":{\"peers\":[],\"index\":0,\"near\":\"po-chat\",\"side\":\"left\",\"size\":280}}],\"hidden\":[],\"out\":{}}",
 "float": "{\"v\":1,\"root\":{\"t\":\"stack\",\"panels\":[\"po-chat\"],\"active\":\"po-chat\"},\"floats\":[{\"stack\":{\"t\":\"stack\",\"panels\":[\"inbox\"],\"active\":\"inbox\"},\"x\":460,\"y\":107,\"w\":520,\"h\":420,\"home\":{\"peers\":[],\"index\":0,\"near\":\"po-chat\",\"side\":\"left\",\"size\":280},\"strip\":{\"id\":\"inbox\",\"edge\":\"left\",\"size\":280,\"peers\":[],\"index\":0}}],\"auto\":[{\"id\":\"changes\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"workspace\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"board\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":760},{\"id\":\"spec\",\"edge\":\"right\",\"home\":{\"peers\":[],\"near\":\"po-chat\",\"side\":\"right\"},\"size\":480}],\"hidden\":[],\"out\":{}}"
}

# Layouts holding the Tasks panel (#322, P287 drops it): #322 step 1's default
# (Tasks on the left strip, the Inbox pinned) and the list docked beside a
# floating Inbox.
WITH_LIST = {
 "stripList": "{\"v\":1,\"root\":{\"t\":\"split\",\"dir\":\"row\",\"kids\":[{\"t\":\"stack\",\"panels\":[\"inbox\"],\"active\":\"inbox\",\"size\":280},{\"t\":\"stack\",\"panels\":[\"page\"],\"active\":\"page\"}]},\"floats\":[],\"auto\":[{\"id\":\"list\",\"edge\":\"left\",\"size\":300,\"home\":{\"peers\":[],\"near\":\"page\",\"side\":\"left\"}}],\"hidden\":[],\"out\":{}}",
 "dockedList": "{\"v\":1,\"root\":{\"t\":\"split\",\"dir\":\"row\",\"kids\":[{\"t\":\"stack\",\"panels\":[\"list\"],\"active\":\"list\",\"size\":300},{\"t\":\"stack\",\"panels\":[\"page\"],\"active\":\"page\"}]},\"floats\":[{\"stack\":{\"t\":\"stack\",\"panels\":[\"inbox\"],\"active\":\"inbox\"},\"x\":460,\"y\":107,\"w\":420,\"h\":420,\"home\":{\"peers\":[],\"index\":0,\"near\":\"page\",\"side\":\"left\",\"size\":280},\"strip\":{\"id\":\"inbox\",\"edge\":\"left\",\"size\":280,\"peers\":[],\"index\":1}}],\"auto\":[],\"hidden\":[],\"out\":{}}",
}

# Layouts holding the Projects panel (#322, P289; #328, P294 puts its list on
# top of the Inbox): Projects pinned and the Inbox on the strip; Projects
# floating; Projects in its window; both pinned as one stack (the #322 default).
_IN_AUTO = {"id": "inbox", "edge": "left", "size": 260, "home": {"peers": ["projects"], "index": 0, "near": "page", "side": "left"}}
_PR_AUTO = {"id": "projects", "edge": "left", "size": 260, "home": {"peers": ["inbox"], "index": 1, "near": "page", "side": "left"}}
_PAGE = {"t": "stack", "panels": ["page"], "active": "page"}
# a pinned panel's strip place (Dock's layout.pinned)
_PIN = lambda a: {k: a[k] for k in ("id", "edge", "size")} | {"peers": [p for p in ("inbox", "projects") if p != a["id"]], "index": a["home"]["index"], "home": a["home"]}
WITH_PROJECTS = {k: json.dumps({"v": 1, "floats": [], "hidden": [], **v}) for k, v in {
    "projPinned": {"root": {"t": "split", "dir": "row", "kids": [{"t": "stack", "panels": ["projects"], "active": "projects", "size": 260}, _PAGE]},
                   "auto": [_IN_AUTO], "out": {}, "pinned": {"projects": _PIN(_PR_AUTO)}},
    "projFloat": {"root": _PAGE, "auto": [_IN_AUTO], "out": {},
                  "floats": [{"stack": {"t": "stack", "panels": ["projects"], "active": "projects"}, "x": 460, "y": 107, "w": 300, "h": 420,
                              "home": _PR_AUTO["home"], "strip": {"id": "projects", "edge": "left", "size": 260, "peers": ["inbox"], "index": 1}}]},
    "projWindow": {"root": _PAGE, "auto": [_IN_AUTO], "out": {"projects": {"was": {"kind": "auto", "entry": _PR_AUTO}}}},
    "bothPinned": {"root": {"t": "split", "dir": "row", "kids": [{"t": "stack", "panels": ["inbox"], "active": "projects", "size": 260}, _PAGE]},
                   "auto": [], "out": {}, "pinned": {"inbox": _PIN(_IN_AUTO), "projects": _PIN(_PR_AUTO)}},
}.items()}

CDP_JS = chrome_profile.JS + r"""
const { spawn } = require('child_process');
const fs = require('fs'), path = require('path');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function launch() {
  const udd = chromeProfile(A);
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + udd, '--no-first-run', '--no-default-browser-check',
    '--disable-gpu', '--hide-scrollbars', '--window-size=1728,1117', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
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
      if (m.method === 'Runtime.exceptionThrown') { const d = m.params.exceptionDetails || {}; this.errors.push(((d.exception && d.exception.description) || d.text || '').slice(0, 900) + ' :: ' + JSON.stringify(d).slice(0, 300)); }
      if (m.id && this.waits.has(m.id)) { const w = this.waits.get(m.id); this.waits.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } }; }); }
  send(method, params = {}, sessionId) { const id = ++this.id; return new Promise((res, rej) => { this.waits.set(id, { res, rej }); this.ws.send(JSON.stringify({ id, method, params, sessionId })); }); }
}
// Where things are on the screen.
const GEOM = `(() => {
  const R = e => { if (!e || !e.isConnected || e.ownerDocument !== document) return null; const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== 'hidden' ? { x: Math.round(r.left), r: Math.round(r.right), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) } : null; };
  const d = window.LD && LD.dock;
  const strip = s => [...document.querySelectorAll('#list-dock .dk-strip-' + s + ' .dk-strip-btn[data-dk-auto]')].map(b => b.dataset.dkAuto);
  const sb = id => document.querySelector('#list-dock .dk-strip-btn[data-dk-auto="' + id + '"]');
  const leftHead = document.querySelector('#list-dock .dk-head:has([data-dk-tab="inbox"])');
  // #370: a project's square is a tile with its initials (a span), a task's or session's icon an svg.
  const ico = b => { const t = b.querySelector('.ptile'); if (t) { const r = t.getBoundingClientRect(); return { k: 'swatch', w: Math.round(r.width), h: Math.round(r.height), fill: getComputedStyle(t).backgroundColor, parts: '', rx: '' }; }
    const s = b.querySelector('svg'); if (!s) return null; const r = s.getBoundingClientRect(); return { k: s.getAttribute('aria-label') || 'swatch', w: Math.round(r.width), h: Math.round(r.height), fill: getComputedStyle(s.querySelector('rect, path')).fill, parts: [...s.querySelectorAll('rect, path, circle')].map(e => e.tagName).join(','), rx: (s.querySelector('rect') || { getAttribute: () => '' }).getAttribute('rx') || '' }; };
  const tb = document.querySelector('#list-dock .dk-tab[data-dk-tab="inbox"] .dk-badge');
  const sp = document.getElementById('ld-split');
  const wideEls = [...document.querySelectorAll('body *')].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.right > document.documentElement.clientWidth + 1 && getComputedStyle(e).position !== 'fixed' && !e.closest('[hidden], .dk-off') && !(e.closest('#detail-panel') && !document.body.classList.contains('detail-open')); });
  const wide = wideEls.length, wideWhat = wideEls.slice(0, 4).map(e => e.tagName + '#' + e.id + '.' + String(e.className).slice(0, 40) + '@' + Math.round(e.getBoundingClientRect().right));
  const get = k => { try { return localStorage.getItem(k); } catch (e) { return 'x'; } };
  return { W: document.documentElement.clientWidth, scrollW: document.documentElement.scrollWidth, wide, wideWhat,
    ld: !!d, left: d ? strip('left') : [], right: d ? strip('right') : [],
    leftHeadTabs: leftHead ? [...leftHead.querySelectorAll('[data-dk-tab]')].filter(b => b.getBoundingClientRect().width > 0).map(b => b.dataset.dkTab) : [],
    leftHeadMenu: !!leftHead && !!leftHead.querySelector('[data-dk-act="menu"]'),
    inboxMode: d ? d.viewMode('inbox') : '', fly: d ? d.flyOpen() : null, inboxOn: d ? ldOnScreen('inbox') : false,
    ghost: document.querySelectorAll('#list-dock [data-dk-tab="list"], #list-dock [data-dk-auto="list"], #list-dock [data-dk-panel="list"]').length,
    ldp: [...document.querySelectorAll('#ld-projs .ldp-row')].map(b => ({ t: b.textContent.trim(), name: ((b.querySelector('.ldp-name') || {}).textContent || '').trim(), ico: ico(b), dot: ((b.querySelector('.ldp-st .dot') || {}).getAttribute?.('aria-label')) || '', cur: b.getAttribute('aria-current') === 'true', all: b.dataset.ldp === 'all', proj: b.dataset.ldpProj || '', room: b.dataset.ldpRoom || '', sid: b.dataset.ldpSid || '' })),
    ldpBox: R(document.getElementById('ld-projs')), ibxTitle: ((document.querySelector('#ld-ibx-body .ibx-title') || {}).textContent || '').trim(),
    scopeSw: !!document.querySelector('#ld-inbox .ibx-scope'), detail: document.body.classList.contains('detail-open'), sel: SELECTED_PROJECT || '',
    frames: [...document.querySelectorAll('iframe')].filter(f => f.getBoundingClientRect().width > 0).map(f => f.dataset.room || f.src.slice(-60)),
    list: R(SW_EL), ldInbox: R(document.getElementById('ld-inbox')), inboxOut: !!d && d.isOut('inbox'),
    pdInbox: !!PD.dock && PD.dock.title('inbox') != null, pdInboxEl: R(PD.els.inbox),
    pdInboxTab: !!document.querySelector('#po-dock [data-dk-tab="inbox"], #po-dock .dk-strip-btn[data-dk-auto="inbox"]'),
    bar: R(document.getElementById('inbox-btn')), ldIbx: document.body.classList.contains('ld-ibx'),
    badge: ((sb('inbox') || document).querySelector('.dk-strip-badge') || { textContent: '' }).textContent.trim(),
    rows: document.querySelectorAll('#ld-inbox a.ibx-link[data-room]').length,
    po: document.body.classList.contains('po-dock'), pid: (PD && PD.pid) || '', narrow: !!PD.dock && PD.dock.narrow(),
    chat: R(PD.els['po-chat']), a5: get('cd-list-dock-a5'), a6: get('cd-list-dock-a6'),
    a7: get('cd-list-dock-a7'), ldList: R(document.getElementById('ld-list')), split: R(sp), ibxBody: R(document.getElementById('ld-ibx-body')),
    splitAria: sp ? { now: +sp.getAttribute('aria-valuenow'), min: +sp.getAttribute('aria-valuemin'), max: +sp.getAttribute('aria-valuemax'), role: sp.getAttribute('role') } : null,
    projTitle: ((document.querySelector('#ld-list .ldp-title') || {}).textContent || '').trim(),
    tabBadge: !!tb && tb.getBoundingClientRect().width > 0, ldSel: typeof ibxLdPid === 'function' ? ibxLdPid() : '', selStored: get('cd-ld-sel'), splitStored: get('cd-ld-split'),
    // the Inbox's rows against what the list picked: the scope's rows in IBX.data
    ibxRooms: [...new Set([...document.querySelectorAll('#ld-ibx-body a.ibx-link[data-room]')].map(a => a.dataset.room))].sort(),
    wantRooms: (() => { try { const lp = ibxLdPid(); return [...new Set(ibxRows(IBX.data, IBX.scope === 'all' || !lp ? 'all' : 'project', lp).map(r => r.roomId))].sort(); } catch (e) { return ['x:' + e.message]; } })(),
    scope: (typeof IBX !== 'undefined' && IBX.scope) || '',
    panelText: ((document.getElementById('ld-inbox') || {}).innerText || '') + '|' + ((document.querySelector('#list-dock .dk-strip-left') || {}).innerText || ''),
    strip: R(document.querySelector('#list-dock .dk-strip-left')), ibxOpen: document.body.classList.contains('ld-ibx-open'), stored: get('cd-list-dock'), pdStored: get('cd-tool-strip') };
})()`;
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {}; global.OUT = out;
  // A page; seed: localStorage keys set (a string) or removed (null) before the page's first script, once.
  const page = async (w, h, mobile, seed) => {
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
    const s = Object.assign({ 'cd-list-dock': null, 'cd-list-dock-a4': null, 'cd-list-dock-a5': null, 'cd-list-dock-a6': null, 'cd-list-dock-a7': null, 'cd-ld-sel': null, 'cd-inbox-scope': null, 'cd-ld-split': null, 'cd-noun': null, 'cd-tool-strip': null, 'cd-tool-open': null, 'cd-phone-tabs': null, 'cd-last-conv': null }, seed || {});
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false; try { if (!sessionStorage.getItem("seeded")) { sessionStorage.setItem("seeded", "1"); const s = ' + JSON.stringify(s) + '; for (const k in s) s[k] === null ? localStorage.removeItem(k) : localStorage.setItem(k, s[k]); } } catch (e) {}' }, sessionId);
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 2 && typeof ALL_ROWS !== "undefined" && ALL_ROWS.some(r => r.roomId === ' + JSON.stringify(A.po) + ')', 30000);
    await until('window.ensBooted === true', 30000);
    return { evalIn, until, click, clickAt, key, shot, sessionId, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const toPo = async (p, pid) => {
    await p.evalIn(`(() => { SELECTED_PROJECT = ${JSON.stringify(pid)}; PROJECT_TAB = 'tasks'; renderRows(); return 0; })()`);
    await p.until('document.body.classList.contains("po-dock") && !!PD.dock && !!LD.dock && PD.pid === ' + JSON.stringify(pid), 30000);
    await sleep(500);
  };
  const G = p => p.evalIn(GEOM);
  const P = A.ids;
  const LBTN = id => `document.querySelector('#list-dock .dk-strip-btn[data-dk-auto="${id}"]')`;
  const SHOWN = id => `(() => { const e = document.getElementById('${id}'); const r = e && e.getBoundingClientRect(); return !!r && r.width > 0 && getComputedStyle(e).visibility !== 'hidden'; })()`;
  // A strip button, when its panel is not in front already (a click on the one in front minimises it).
  const front = async (p, id) => { if (!(await p.evalIn(SHOWN('ld-' + id)))) { await p.click(LBTN(id)); await p.until(SHOWN('ld-' + id), 5000).catch(() => null); await sleep(300); } };
  try {
    // ---- the default, at each width, a fresh browser
    out.widths = {};
    for (const [w, h] of A.widths) {
      const p = await page(w, h, false);
      await toPo(p, P.Motors);
      await p.until('document.querySelectorAll("#ld-inbox a.ibx-link[data-room]").length > 0', 15000).catch(() => null);
      out.widths[w] = await G(p);
      await p.shot(`left-strip-${w}x${h}`);
      await p.close();
    }
    // ---- 1140x1000 (at 2x with screenshots, beside the P294 drawing)
    {
      const q = await page(1140, 1000, false);
      await toPo(q, P.Motors);
      await q.until('document.querySelectorAll("#ld-inbox a.ibx-link[data-room]").length > 0', 15000).catch(() => null);
      if (A.shots) { await c.send('Emulation.setDeviceMetricsOverride', { width: 1140, height: 1000, deviceScaleFactor: 2, mobile: false }, q.sessionId); await sleep(500); }
      await q.shot('left-panel-1140x1000');
      out.w1140 = await G(q);
      await q.close();
    }
    const p = await page(1440, 900, false);
    await toPo(p, P.Motors);
    await p.until('document.querySelectorAll("#ld-inbox a.ibx-link[data-room]").length > 0', 15000).catch(() => null);
    out.fresh = await G(p);
    // Clear all from the desktop Inbox keeps the old Needs you confirmation.
    out.clearReady = await p.evalIn(`(() => {
      const r = IBX.data.rows.find(r => r.projectId === ${JSON.stringify(P.Motors)});
      window._clear322 = ATTENTION;
      window._inbox322 = IBX.data;
      ATTENTION = { ...ATTENTION, items: [{ roomId: r.roomId, state: 'waiting_for_you', canDismiss: true }] };
      IBX.data = { ...IBX.data, rows: IBX.data.rows.map(x => x.id === r.id ? { ...x, kind: 'waiting' } : x) };
      ibxRepaint();
      return { keys: SW_CLEAR_KEYS.slice(), button: !!document.querySelector('#ld-inbox [data-clear="ask"]'),
        doneWithThis: !!document.querySelector('#ld-inbox [data-ibx-dismiss]') };
    })()`);
    await p.click('document.querySelector("#ld-inbox [data-clear=ask]")');
    out.clearConfirm = await p.evalIn(`({ confirm: !!document.querySelector('#ld-inbox [data-clear="go"]'), keys: SW_CLEAR_KEYS.slice() })`);
    await p.click('document.querySelector("#ld-inbox [data-clear=cancel]")');
    out.clearCancelled = await p.evalIn(`(() => {
      const back = !!document.querySelector('#ld-inbox [data-clear="ask"]') && !SW_CLEAR;
      ATTENTION = window._clear322; IBX.data = window._inbox322;
      delete window._clear322; delete window._inbox322; ibxRepaint();
      return back;
    })()`);
    // ---- the project list on top of the Inbox (#322, P287)
    const LDP = sel => `document.querySelector('#ld-projs ${sel}')`;
    // ---- #328 (P294): the divider between the list and the Inbox
    {
      const SP = `document.getElementById('ld-split')`;
      const drag = async (dy) => {
        const [sx, sy] = await p.evalIn(`(() => { const r = ${SP}.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
        await c.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: sx, y: sy, button: 'left', clickCount: 1 }, p.sessionId);
        for (let i = 1; i <= 5; i++) await c.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: sx, y: sy + dy * i / 5, button: 'left', buttons: 1 }, p.sessionId);
        await c.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: sx, y: sy + dy, button: 'left', clickCount: 1 }, p.sessionId);
        await sleep(300);
      };
      out.split0 = await G(p);
      await drag(100);
      out.split1 = await G(p);
      await p.evalIn(`${SP}.focus(); 0`);
      await c.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowUp', code: 'ArrowUp', windowsVirtualKeyCode: 38 }, p.sessionId);
      await c.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'ArrowUp', code: 'ArrowUp', windowsVirtualKeyCode: 38 }, p.sessionId);
      await sleep(250);
      out.split2 = await G(p);
      await drag(-2000);
      out.splitMin = await G(p);
      await drag(4000);
      out.splitMax = await G(p);
      await p.evalIn(`localStorage.removeItem('cd-ld-split'); ldSplitApply(); 0`); await sleep(200);
      out.splitNone = await G(p);
      await p.evalIn(`ldSplitSet(200); 0`); await sleep(200);
    }
    // a project with no PO: its page (the Board), the Inbox scoped to it
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Alpha}"]`)); await sleep(700);
    out.alpha = await G(p);
    // ---- the pick and the divider survive a reload
    await p.evalIn('location.reload(); 0'); await sleep(1500);
    await p.until('window.ensBooted === true && !!LD.dock', 30000);
    await sleep(1500);
    out.alphaReloaded = await G(p);
    // a task in no project: its conversation, the Inbox its own
    await front(p, 'inbox'); await p.click(LDP(`.ldp-row[data-ldp-room="${A.loose}"]`)); await sleep(900);
    out.loose = await G(p);
    // its ⋯ and its right click: Open and Make PO
    const MENU = `(() => { const m = document.querySelector('body > .dcm'); return m ? { items: [...m.querySelectorAll('.dcm-item')].map(b => ({ t: b.textContent.trim(), makepo: b.textContent.trim().startsWith('Make PO'), disabled: b.disabled })), expanded: !!document.querySelector('#ld-projs [data-ldp-menu][aria-expanded="true"]') } : null; })()`;
    await p.evalIn(`(() => { const b = ${LDP(`[data-ldp-menu][data-ldp-room="${A.loose}"]`)}; b.click(); return 0; })()`); await sleep(300);
    out.dotsMenu = await p.evalIn(MENU);
    await p.key('Escape'); await sleep(200);
    out.dotsClosed = await p.evalIn(MENU);
    // ED-334: an action picked in the ⋯ menu (Agents and models…) runs the page's own handler for the row
    await p.evalIn(`(() => { const b = ${LDP(`[data-ldp-menu][data-ldp-room="${A.loose}"]`)}; b.click(); return 0; })()`); await sleep(300);
    out.actRun = await p.evalIn(`(async () => { const was = showAgentsModal; let got = null;
      showAgentsModal = (room) => { got = room || ''; };
      try { const it = [...document.querySelectorAll('body > .dcm .dcm-item')].find(e => e.textContent.trim().startsWith('Agents and models'));
        if (!it) return { found: false }; it.click(); await new Promise(r => setTimeout(r, 300));
        return { found: true, room: got, closed: !document.querySelector('body > .dcm') }; } finally { showAgentsModal = was; } })()`);
    // ED-334 review 2: the terminals item of a live loose task acts on that task,
    // not on the one open in the middle: its chat panel's frame when it has one,
    // else the task itself (showCapturedTerminal with its room)
    // (one task, no await: no repaint sees the faked live row or open task)
    out.termsRun = await p.evalIn(`(() => {
      const row = ALL_ROWS.find(x => x.roomId === ${JSON.stringify(A.loose)}), wasLive = row.isLive, wasSel = SELECTED_SID;
      const was = { s: showCapturedTerminal, t: toggleCapturedTerms, f: pdChatFrameOf };
      const calls = [];
      showCapturedTerminal = async (id) => { calls.push('show:' + id); };
      toggleCapturedTerms = (fr) => { calls.push('toggle:' + (fr && fr.dataset ? fr.dataset.room : '')); };
      const pick = (frame) => {
        pdChatFrameOf = (id) => frame && id === row.roomId ? frame : null;
        // (a repaint may have given the row a new object: live again, the open task another)
        ALL_ROWS.find(x => x.roomId === row.roomId).isLive = true; SELECTED_SID = 'some-other-task';
        LDP.sig = ''; ldpPaint();
        ${LDP(`[data-ldp-menu][data-ldp-room="${A.loose}"]`)}.click();
        const it = [...document.querySelectorAll('body > .dcm .dcm-item')].find(e => /^(Show terminals|Terminal)$/.test(e.textContent.trim()));
        if (!it) return 'no item';
        it.click();
        return 'ok';
      };
      try {
        row.isLive = true; SELECTED_SID = 'some-other-task';
        // a: not open in the middle (its frame there, if any, set aside for the pick)
        const aside = [...document.querySelectorAll('#detail-panel iframe.dp-session')].filter(f => f.dataset.room === row.roomId);
        aside.forEach(f => { f.dataset.room = 'aside'; });
        let a;
        try { a = pick(null); } finally { aside.forEach(f => { f.dataset.room = row.roomId; }); }
        const fake = document.createElement('iframe'); fake.dataset.room = row.roomId;
        const b = pick(fake);
        // on the hub, the task open in the middle (no panel of its own): its
        // terminals are toggled there, so a second pick hides them
        // (the test page is on the hub's loopback address: onHubMachine() is true)
        let c = 'not the hub';
        if (onHubMachine()) {
          const dp = document.getElementById('detail-panel'), mid = document.createElement('iframe');
          mid.className = 'dp-session'; mid.dataset.room = row.roomId; mid.hidden = true; dp.appendChild(mid);
          try { c = pick(null); } finally { mid.remove(); }
        }
        return { a, b, c, calls, closed: !document.querySelector('body > .dcm') };
      } finally { (ALL_ROWS.find(x => x.roomId === row.roomId) || row).isLive = wasLive; SELECTED_SID = wasSel; showCapturedTerminal = was.s; toggleCapturedTerms = was.t; pdChatFrameOf = was.f; }
    })()`);
    const [cx, cy] = await p.evalIn(`(() => { const r = ${LDP(`.ldp-row[data-ldp-room="${A.loose}"]`)}.getBoundingClientRect(); return [r.left + 30, r.top + r.height / 2]; })()`);
    await c.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: cx, y: cy, button: 'right', clickCount: 1 }, p.sessionId);
    await c.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: cx, y: cy, button: 'right', clickCount: 1 }, p.sessionId);
    await sleep(300);
    out.ctxMenu = await p.evalIn(MENU);
    await p.clickAt(900, 500); await sleep(200);
    out.ctxClosed = await p.evalIn(MENU);
    // a session in no project (a plain terminal session): a row of its own; a click opens it
    out.session = await p.evalIn(`(() => {
      const un = projectById(UNASSIGNED_ID);
      const r = { sessionId: 'sess-loose-1', label: 'Notes on the trip', headless: false, updatedAt: Date.now() / 1000, isLive: false, agent: 'claude' };
      ALL_ROWS.push(r);
      if (un) un.sessions = (un.sessions || []).concat([{ sessionId: r.sessionId }]);
      const seen = [];
      const od = openDetail; openDetail = sid => { seen.push(sid); };
      LDP.sig = ''; ldpPaint();
      const b = document.querySelector('#ld-projs .ldp-row[data-ldp-sid="sess-loose-1"]');
      const t = b ? b.textContent.trim() : null;
      const sv = b && b.querySelector('svg');
      const parts = sv ? [...sv.querySelectorAll('rect, path, circle')].map(e => e.tagName).join(',') : '';
      const sz = sv ? [Math.round(sv.getBoundingClientRect().width), Math.round(sv.getBoundingClientRect().height)] : null;
      if (b) b.click();
      openDetail = od;
      return { un: !!un, row: t, opened: seen, parts, sz };
    })()`);
    // back to Motors' PO from its row
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Motors}"]`));
    await p.until('PD.pid === ' + JSON.stringify(P.Motors) + ' && document.body.classList.contains("po-dock")', 15000).catch(() => null);
    await sleep(500);
    out.motors = await G(p);
    // ---- the Board out on the right follows the project picked in the list (P287)
    const BOARD = `(() => ({ fly: PD.dock ? PD.dock.flyOpen() : null, sel: SELECTED_PROJECT, pid: PD.pid, gear: !!PD.els.board && PD.els.board.textContent.includes('Gearbox noise'), w: PD.els.board ? Math.round(PD.els.board.getBoundingClientRect().width) : 0 }))()`;
    await p.click(`document.querySelector('#po-dock .dk-strip-btn[data-dk-auto="board"]')`);
    await p.until('PD.dock.flyOpen() === "board"', 5000).catch(() => null); await sleep(600);
    out.boardMotors = await p.evalIn(BOARD);
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Wheels}"]`));
    await p.until('PD.pid === ' + JSON.stringify(P.Wheels), 15000).catch(() => null); await sleep(800);
    out.boardWheels = await p.evalIn(BOARD);
    // Once a click in the left panel (not on a project) has closed the Board, a
    // later project pick must not reopen it through a stale saved flyout.
    await p.click(`document.querySelector('#ld-ibx-body .ibx-title') || document.getElementById('ld-ibx-body')`); await sleep(350);
    out.boardClosedByInbox = await p.evalIn(BOARD);
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Motors}"]`));
    await p.until('PD.pid === ' + JSON.stringify(P.Motors), 15000).catch(() => null); await sleep(600);
    out.boardAfterClosedPick = await p.evalIn(BOARD);
    await p.evalIn('PD.dock.closeFly(); 0'); await sleep(300);
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Motors}"]`));
    await p.until('PD.pid === ' + JSON.stringify(P.Motors), 15000).catch(() => null); await sleep(500);
    // ---- the Inbox on Wheels' PO: All has Motors' row, its click opens Motors
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Wheels}"]`));
    await p.until('PD.pid === ' + JSON.stringify(P.Wheels), 15000).catch(() => null); await sleep(500);
    out.wheels = await G(p);
    await front(p, 'inbox'); await p.click(LDP('[data-ldp="all"]')); await sleep(500);
    out.wheelsAll = await G(p);
    await front(p, 'inbox');
    out.preIbx = await G(p);
    await p.click(`document.querySelector('#ld-inbox a.ibx-link[data-room]')`);
    await p.until('PD.pid === ' + JSON.stringify(P.Motors), 15000).catch(() => null);
    await sleep(500);
    out.ibxOpened = await G(p);
    await front(p, 'inbox'); await p.click(LDP(`[data-ldp-proj="${P.Motors}"]`)); await sleep(500);
    // ---- the modes
    const L = 'LD.dock';
    await p.evalIn(`${L}.setViewMode('inbox', 'unpinned'); 0`); await sleep(400);
    out.unpinned = await G(p);
    await p.click(LBTN('inbox')); await sleep(500);
    out.inboxFly = await G(p);
    await p.shot('left-strip-1440x900-inbox-out');
    await p.key('Escape'); await sleep(300);
    await p.evalIn(`${L}.setViewMode('inbox', 'float'); 0`); await sleep(400);
    out.float = await G(p);
    await p.evalIn(`${L}.setViewMode('inbox', 'pinned'); 0`); await sleep(400);
    out.pinned = await G(p);
    await p.evalIn(`${L}.popOut('inbox'); 0`);
    await p.until(`!!${L}.popWindow('inbox')`, 15000).catch(() => null); await sleep(600);
    out.window = await G(p);
    await p.evalIn(`${L}.popIn('inbox'); 0`); await sleep(500);
    out.popIn = await G(p);
    await p.evalIn(`${L}.setViewMode('inbox', 'unpinned'); ${L}.moveSide('inbox', 'right'); 0`); await sleep(400);
    out.right = await G(p);
    await p.evalIn(`${L}.moveSide('inbox', 'left'); ${L}.moveStrip('inbox', 0, 'left'); 0`); await sleep(400);
    out.first = await G(p);
    // ---- a reload keeps it
    await p.evalIn('location.reload(); 0'); await sleep(1500);
    await p.until('window.ensBooted === true && !!LD.dock', 30000);
    await toPo(p, P.Motors);
    out.reloaded = await G(p);
    // ---- the ⋯ tail's Tasks and Inbox (#386: no Panels ▾ on a computer)
    const menu = async () => { await p.evalIn(DK_MENU_OPEN()); await sleep(250); };
    const rows = async () => (await p.evalIn(DK_MENU_ROWS)).filter(r => r.text === 'Inbox' || r.text === 'Tasks').map(r => ({ id: r.text.toLowerCase(), ...r }));
    await menu(); out.menu1 = await rows();
    await p.evalIn(DK_MENU_PICK('Inbox')); await sleep(500);
    out.menuInbox = await G(p);
    await p.key('Escape'); await sleep(300);
    // the Inbox pinned: its row is checked and kept
    await p.evalIn(`${L}.pin('inbox'); 0`); await sleep(300);
    await menu(); out.menu2 = await rows();
    await p.key('Escape'); await sleep(200);
    // ---- Reset layout
    await p.evalIn(`${L}.setViewMode('inbox', 'float'); 0`); await sleep(300);
    out.beforeReset = await G(p);
    await menu();
    await p.evalIn(DK_MENU_PICK('Reset layout')); await sleep(700);
    out.reset = await G(p);
    // the old layouts, built from this one's own parts
    const L0 = JSON.parse(out.reset.stored || '{}');
    out.layoutSample = L0;
    await p.close();
    // ---- a layout saved before #322: the list hidden (#306), the PO dock's Inbox docked / on its strip
    out.migr = {};
    for (const was of ['pinned', 'unpinned', 'float']) {
      const seeds = { ld: A.old.ld, pd: A.old[was] };
      const m = await page(1440, 900, false, { 'cd-list-dock': seeds.ld, 'cd-list-dock-a4': '1', 'cd-tool-strip': seeds.pd });
      await toPo(m, P.Motors);
      out.migr[was] = await G(m);
      await m.shot(`left-strip-migrated-${was}`);
      await m.close();
    }
    // ---- a layout saved with the Tasks panel (#322 step 1, or the list docked): the list goes, the Inbox stays as kept
    for (const [k, ld] of Object.entries(A.withList)) {
      const m = await page(1440, 900, false, { 'cd-list-dock': ld, 'cd-list-dock-a4': '1', 'cd-list-dock-a5': '1' });
      await toPo(m, P.Motors);
      out.migr[k] = await G(m);
      await m.shot(`left-strip-migrated-${k}`);
      await m.close();
    }
    // ---- #328 (P294): a layout saved with the Projects panel (#322, P289): the Inbox takes its place
    out.a7 = {};
    for (const [k, ld] of Object.entries(A.withProjects)) {
      const m = await page(1440, 900, false, { 'cd-list-dock': ld, 'cd-list-dock-a4': '1', 'cd-list-dock-a5': '1', 'cd-list-dock-a6': '1' });
      await toPo(m, P.Motors);
      out.a7[k] = await G(m);
      await m.shot(`left-panel-migrated-${k}`);
      await m.close();
    }
    // ---- a pick remembered from before: a task in no project, nothing open in the middle
    {
      const m = await page(1440, 900, false, { 'cd-ld-sel': 'room:' + A.loose });
      await sleep(1500);
      out.selSeeded = await G(m);
      await m.close();
    }
    // ---- #328 review 1: a remembered pick that is gone falls back to All, and is forgotten
    out.selGone = {};
    for (const [k, v] of [['proj', 'proj-gone000'], ['room', 'room:room-gone000']]) {
      const m = await page(1440, 900, false, { 'cd-ld-sel': v });
      await sleep(1500);
      out.selGone[k] = await G(m);
      await m.close();
    }
    // ---- #328 review 3: a past conversation opened from its list is a pick that stays
    {
      const m = await page(1440, 900, false, {});
      await sleep(1500);
      out.selPast = await m.evalIn(`(() => {
        PAST_ROWS.set('sid-past000', { sessionId: 'sid-past000', roomId: 'room-past000', headless: true });
        ldSelSet('room:room-past000');
        return { gone: ldSelGone('room:room-past000'), lp: ibxLdPid(), sel: LD_SEL.sel || '' };
      })()`);
      await m.close();
    }
    // ---- #328 review 1, #390: All, then a project opened from the bar: All stays All
    {
      const m = await page(1440, 900, false, {});
      await toPo(m, P.Motors);
      await m.click(`document.querySelector('#ld-projs [data-ldp="all"]')`); await sleep(400);
      out.allPicked = await G(m);
      await m.evalIn(`projPick(${JSON.stringify(P.Wheels)}); 0`); await sleep(1200);
      out.allThenBar = await G(m);
      await m.close();
    }
    // ---- #326 (P292): − on a pinned strip panel puts it away to its strip button
    const AWAY = `(() => {
      const R = e => { if (!e) return null; const r = e.getBoundingClientRect(); return r.width > 0 ? { x: Math.round(r.left), r: Math.round(r.right), w: Math.round(r.width) } : null; };
      const sb = (dk, id) => document.querySelector(dk + ' .dk-strip-btn[data-dk-auto="' + id + '"]');
      const pressed = (dk, id) => { const b = sb(dk, id); return b ? b.getAttribute('aria-pressed') === 'true' : null; };
      return { chat: R(PD.els['po-chat']), ls: R(document.querySelector('#list-dock .dk-strip-left')), rs: R(document.querySelector('#po-dock .dk-strip-right')),
        mins: document.querySelectorAll('#list-dock .dk-stack.dk-min, #po-dock .dk-stack.dk-min').length,
        inbox: LD.dock.viewMode('inbox'), board: PD.dock.viewMode('board'),
        inboxP: pressed('#list-dock', 'inbox'), boardP: pressed('#po-dock', 'board'),
        left: [...document.querySelectorAll('#list-dock .dk-strip-left .dk-strip-btn')].map(b => b.dataset.dkAuto),
        right: [...document.querySelectorAll('#po-dock .dk-strip-right .dk-strip-btn')].map(b => b.dataset.dkAuto),
        fly: LD.dock.flyOpen() || PD.dock.flyOpen(), ldIbx: document.body.classList.contains('ld-ibx'),
        ibxOpen: document.body.classList.contains('ld-ibx-open'), ldInbox: R(document.getElementById('ld-inbox')),
        ibxTitle: ((document.querySelector('#ld-ibx-body .ibx-title') || {}).textContent || '').trim(),
        badge: ((sb('#list-dock', 'inbox') || document).querySelector('.dk-strip-badge') || { textContent: '' }).textContent.trim(),
        icon: R((sb('#list-dock', 'inbox') || document.createElement('i')).querySelector('svg')),
        W: document.documentElement.clientWidth, scrollW: document.documentElement.scrollWidth,
        stored: localStorage.getItem('cd-list-dock') };
    })()`;
    const HIDE = (dk, id) => `document.querySelector('${dk} .dk-stack:has([data-dk-tab="${id}"]) .dk-head [data-dk-act="hide"]')`;
    out.away = {};
    {
      const a = await page(1440, 900, false);
      await toPo(a, P.Motors);
      out.away.open = await a.evalIn(AWAY);
      await a.shot('away-1440-before');
      await a.click(HIDE('#list-dock', 'inbox')); await sleep(500);
      out.away.inboxAway = await a.evalIn(AWAY);
      await a.shot('away-1440-inbox-away');
      await a.click(LBTN('inbox')); await sleep(500);
      out.away.inboxBack = await a.evalIn(AWAY);
      // a right tool pinned: Board
      await a.click(HIDE('#list-dock', 'inbox')); await sleep(400);
      await a.evalIn(`PD.dock.pin('board'); 0`); await sleep(500);
      out.away.boardPinned = await a.evalIn(AWAY);
      await a.click(HIDE('#po-dock', 'board')); await sleep(500);
      out.away.boardAway = await a.evalIn(AWAY);
      await a.shot('away-1440-all-away');
      await a.click(`document.querySelector('#po-dock .dk-strip-btn[data-dk-auto="board"]')`); await sleep(500);
      out.away.boardBack = await a.evalIn(AWAY);
      // a layout saved (before #326) with pinned Board as a tab beside the
      // conversation, that stack minimised: Board goes to its button
      out.away.mixedSeed = await a.evalIn(`(() => {
        const l = JSON.parse(JSON.stringify(PD.dock.layout()));
        const drop = n => { if (n.t === 'stack') { n.panels = n.panels.filter(p => p !== 'board'); if (n.active === 'board') n.active = n.panels[0]; return n.panels.length ? n : null; }
          n.kids = n.kids.map(drop).filter(Boolean); return n.kids.length > 1 ? n : n.kids[0] || null; };
        l.root = drop(l.root);
        const put = n => { if (n.t === 'stack') { if (n.panels.includes('po-chat')) { n.panels.unshift('board'); n.active = 'board'; n.min = true; } } else n.kids.forEach(put); };
        put(l.root); l.hidden = (l.hidden || []).filter(p => (p.id || p) !== 'board');
        return JSON.stringify(l);
      })()`);
      // the strip button of a focused pinned panel puts it away too (it minimised before)
      await a.click(`document.querySelector('#po-dock .dk-strip-btn[data-dk-auto="board"]')`); await sleep(500);
      out.away.boardByButton = await a.evalIn(AWAY);
      // unpinned: slides out, a click elsewhere puts it back, as before
      await a.click(LBTN('inbox')); await sleep(400);
      await a.evalIn(`LD.dock.setViewMode('inbox', 'unpinned'); LD.dock.closeFly(); 0`); await sleep(400);
      out.away.unpinnedIn = await a.evalIn(AWAY);
      await a.click(LBTN('inbox')); await sleep(500);
      out.away.unpinnedOut = await a.evalIn(AWAY);
      await a.clickAt(900, 500); await sleep(500);
      out.away.unpinnedBack = await a.evalIn(AWAY);
      // pinned and put away, then a reload
      await a.evalIn(`LD.dock.setViewMode('inbox', 'pinned'); 0`); await sleep(400);
      await a.click(HIDE('#list-dock', 'inbox')); await sleep(500);
      out.away.beforeReload = await a.evalIn(AWAY);
      const keys = await a.evalIn(`JSON.stringify(Object.fromEntries(Object.keys(localStorage).filter(k => k.startsWith('cd-')).map(k => [k, localStorage.getItem(k)])))`);
      await a.evalIn('location.reload(); 0'); await sleep(1500);
      await a.until('window.ensBooted === true && !!LD.dock', 30000);
      await toPo(a, P.Motors);
      out.away.reloaded = await a.evalIn(AWAY);
      await a.click(LBTN('inbox')); await sleep(500);
      out.away.reloadedBack = await a.evalIn(AWAY);
      // open (no strip), then a reload: still open, still no strip (#358)
      await a.evalIn('location.reload(); 0'); await sleep(1500);
      await a.until('window.ensBooted === true && !!LD.dock', 30000);
      await toPo(a, P.Motors);
      out.away.reopened = await a.evalIn(AWAY);
      // back and forth: away, open, away, open
      out.away.toggle = [];
      for (let i = 0; i < 2; i++) {
        await a.click(HIDE('#list-dock', 'inbox')); await sleep(500);
        out.away.toggle.push(await a.evalIn(AWAY));
        await a.click(LBTN('inbox')); await sleep(500);
        out.away.toggle.push(await a.evalIn(AWAY));
      }
      // 1140 and 800 wide, open and away: nothing overflows
      out.away.narrow = {};
      for (const [w, h] of [[1140, 800], [800, 600]]) {
        await a.evalIn('0'); await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: false }, a.sessionId); await sleep(900);
        out.away.narrow[w + 'open'] = await a.evalIn(AWAY);
        await a.click(HIDE('#list-dock', 'inbox')); await sleep(500);
        out.away.narrow[w + 'away'] = await a.evalIn(AWAY);
        await a.click(LBTN('inbox')); await sleep(500);
      }
      await a.close();
      // a layout saved with the Inbox and Projects minimised (before #326): put away
      const seed = JSON.parse(keys);
      const lay = JSON.parse(seed['cd-list-dock']);
      lay.hidden = [];
      lay.root = { t: 'split', dir: 'row', kids: [{ t: 'stack', panels: ['inbox', 'projects'], active: 'inbox', size: 260, min: true }, { t: 'stack', panels: ['page'], active: 'page' }] };
      seed['cd-list-dock'] = JSON.stringify(lay);
      const m = await page(1440, 900, false, seed);
      await toPo(m, P.Motors);
      out.away.migrated = await m.evalIn(AWAY);
      await m.shot('away-1440-migrated');
      await m.click(LBTN('inbox')); await sleep(500);
      out.away.migratedBack = await m.evalIn(AWAY);
      await m.close();
      seed['cd-tool-strip'] = out.away.mixedSeed;
      const mx = await page(1440, 900, false, seed);
      await toPo(mx, P.Motors);
      const MX = `(() => { const tabs = s => [...document.querySelectorAll('#po-dock .dk-stack' + s + ' [data-dk-tab]')].map(t => t.dataset.dkTab);
        return { board: PD.dock.viewMode('board'), boardP: (document.querySelector('#po-dock .dk-strip-btn[data-dk-auto="board"]') || {}).getAttribute?.('aria-pressed'),
          minTabs: tabs('.dk-min'), right: [...document.querySelectorAll('#po-dock .dk-strip-right .dk-strip-btn')].map(b => b.dataset.dkAuto) }; })()`;
      out.away.mixed = await mx.evalIn(MX);
      await mx.click(`document.querySelector('#po-dock .dk-strip-btn[data-dk-auto="board"]')`); await sleep(500);
      out.away.mixedBack = await mx.evalIn(MX);
      await mx.close();
    }
    // ---- 800x600: nothing wider than the screen
    const sm = await page(800, 600, false);
    await toPo(sm, P.Motors);
    out.small = await G(sm);
    await sm.shot('left-strip-800x600');
    // ---- the board word (Settings › the word for a board): the list's title and every name follow it
    await sm.evalIn(`(() => { setNoun({ one: 'Initiative', many: 'Initiatives' }); window.dispatchEvent(new CustomEvent('cd-noun')); ibxRepaint(); return 0; })()`);
    await sleep(500);
    out.noun = await G(sm);
    out.nounAll = await sm.evalIn(`(document.querySelector('#ld-projs [data-ldp="all"]') || {}).title || ''`);
    await sm.evalIn(`(() => { setNoun(null); window.dispatchEvent(new CustomEvent('cd-noun')); return 0; })()`);
    await sm.close();
    // ---- ED-334: a loose row's ⋯ opens its menu, with a real mouse and the keys,
    // once the Files panel's document listeners are on (they closed every .dcm)
    {
      const q = await page(1440, 900, false);
      await toPo(q, P.Motors);
      await q.until('!!document.querySelector("#ld-projs .ldp-row")', 15000).catch(() => null);
      await q.evalIn('docsDocListen(); 0');
      const SESS = `(() => { if (!ALL_ROWS.some(r => r.sessionId === 'sess-loose-334')) { const un = projectById(UNASSIGNED_ID);
        ALL_ROWS.push({ sessionId: 'sess-loose-334', label: 'Notes on the trip', headless: false, updatedAt: Date.now() / 1000, isLive: false, agent: 'claude' });
        if (un && !(un.sessions || []).some(x => x.sessionId === 'sess-loose-334')) un.sessions = (un.sessions || []).concat([{ sessionId: 'sess-loose-334' }]);
        LDP.sig = ''; ldpPaint(); } return 0; })()`;
      // spies: the row opening (its own click path), counted, not done
      await q.evalIn(`(() => { window.__opened = []; window.__ldpOpenLoose = ldpOpenLoose; ldpOpenLoose = b => { window.__opened.push('ldp'); }; window.__openDetail = openDetail; openDetail = sid => { window.__opened.push('detail:' + sid); }; return 0; })()`);
      const ST = `(() => { const m = [...document.querySelectorAll('body > .dcm')].find(e => !e.hidden && e.getBoundingClientRect().width > 0);
        const b = document.activeElement;
        if (!m) return { open: false, items: [], expanded: !!document.querySelector('#ld-projs [data-ldp-menu][aria-expanded="true"]'), opened: window.__opened.slice(), focusDots: !!(b && b.matches && b.matches('[data-ldp-menu]')) };
        const r = m.getBoundingClientRect();
        return { open: true, items: [...m.querySelectorAll('.dcm-item')].map(e => e.textContent.trim()), rect: { x: r.left, y: r.top, r: r.right, b: r.bottom },
          inside: r.left >= 0 && r.top >= 0 && r.right <= innerWidth && r.bottom <= innerHeight, W: innerWidth, H: innerHeight,
          expanded: !!document.querySelector('#ld-projs [data-ldp-menu][aria-expanded="true"]'), opened: window.__opened.slice() };
      })()`;
      const key = async (k, code, vk, text) => {
        await c.send('Input.dispatchKeyEvent', { type: 'keyDown', key: k, code, windowsVirtualKeyCode: vk, text }, q.sessionId);
        await c.send('Input.dispatchKeyEvent', { type: 'keyUp', key: k, code, windowsVirtualKeyCode: vk }, q.sessionId);
      };
      // the session row is made up here: a read of the hub's list would take it away mid-click
      await q.evalIn(`(() => { window.__refresh = refresh; refresh = async () => false; return 0; })()`);
      out.dots334 = {};
      for (const [kind, sel] of [['task', `[data-ldp-menu][data-ldp-room="${A.loose}"]`], ['session', `[data-ldp-menu][data-ldp-sid="sess-loose-334"]`]]) {
        const o = {};
        await q.evalIn(SESS); await sleep(50);
        const [x, y] = await q.evalIn(`(() => { const b = ${LDP(sel)}; b.scrollIntoView({ block: 'nearest' }); const r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
        await c.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y }, q.sessionId);
        await q.clickAt(x, y); await sleep(300);
        o.click = await q.evalIn(ST);
        await q.shot(`ldp-menu-${kind}-1440x900`);
        await q.key('Escape'); await sleep(200);
        o.esc = await q.evalIn(ST);
        // again, then a click outside (on the Inbox's body) closes it
        await q.evalIn(SESS);
        await q.clickAt(x, y); await sleep(250);
        o.again = await q.evalIn(ST);
        // a click outside: on the Inbox's body, below (or above) the menu, never on it
        const [ox, oy] = await q.evalIn(`(() => { const b = document.getElementById('ld-ibx-body').getBoundingClientRect();
          const m = document.querySelector('body > .dcm:not([hidden])'), r = m ? m.getBoundingClientRect() : { top: b.top, bottom: b.top };
          const y = r.bottom + 12 < b.bottom ? (r.bottom + b.bottom) / 2 : r.top - 12 > b.top ? (b.top + r.top) / 2 : b.top + 4;
          return [b.left + 8, y]; })()`);
        await q.clickAt(ox, oy); await sleep(250);
        o.outside = await q.evalIn(ST);
        // keyboard: focus ⋯, Enter opens; Escape; Space opens
        await q.evalIn(SESS);
        await q.evalIn(`(() => { ${LDP(sel)}.focus(); return 0; })()`);
        await key('Enter', 'Enter', 13, '\r'); await sleep(250);
        o.enter = await q.evalIn(ST);
        await q.key('Escape'); await sleep(200);
        o.enterEsc = await q.evalIn(ST);
        await q.evalIn(SESS);
        await q.evalIn(`(() => { ${LDP(sel)}.focus(); return 0; })()`);
        await key(' ', 'Space', 32, ' '); await sleep(250);
        o.space = await q.evalIn(ST);
        await q.key('Escape'); await sleep(200);
        out.dots334[kind] = o;
      }
      await q.evalIn('(() => { refresh = window.__refresh; ldpOpenLoose = window.__ldpOpenLoose; openDetail = window.__openDetail; return 0; })()');
      await q.close();
      // a phone (390x844): no left panel, so no ⋯ to open there
      const qp = await page(390, 844, true);
      await toPo(qp, P.Motors).catch(() => null); await sleep(600);
      out.dots334.phone = await qp.evalIn(`({ ld: !!LD.dock, dots: document.querySelectorAll('.ldp-dots').length, shown: [...document.querySelectorAll('.ldp-dots')].filter(b => b.getBoundingClientRect().width > 0).length })`);
      await qp.close();
    }
    // ---- ED-334 (from #330): a project's page with no PO and no open task starts beside the left panel
    {
      const MAINGEO = `(() => { const m = document.querySelector('main'), v = document.getElementById('view'), ib = document.getElementById('ld-inbox');
        const vr = v.getBoundingClientRect(), ir = ib && ib.getBoundingClientRect();
        return { po: document.body.classList.contains('po-dock'), detail: document.body.classList.contains('detail-open'), sel: SELECTED_PROJECT || '',
          viewL: Math.round(vr.left), viewR: Math.round(vr.right), viewW: Math.round(vr.width), panelR: ir && ir.width > 0 ? Math.round(ir.right) : null,
          W: document.documentElement.clientWidth, scrollW: document.documentElement.scrollWidth, ld: !!(window.LD && LD.dock) }; })()`;
      // (only once the page has loaded its projects, its rows and its Inbox: a
      // renderRows before that paints an Inbox the page has not set up yet)
      // (PROJECTS, ALL_ROWS and IBX are top-level let/const: not on window)
      const READY = `typeof PROJECTS !== 'undefined' && !!PROJECTS && !!PROJECTS.projects && ALL_ROWS.length > 0 && typeof IBX !== 'undefined' && !!IBX.data && window.ensBooted === true && document.readyState === 'complete'`;
      const q = await page(1440, 900, false);
      const ready = await q.until(READY, 15000).then(() => true, () => false);
      await q.evalIn(`(() => { SELECTED_PROJECT = ${JSON.stringify(P.Alpha)}; PROJECT_TAB = 'tasks'; renderRows(); return 0; })()`);
      await sleep(1200);
      out.inset334 = { ready, wide: await q.evalIn(MAINGEO) };
      await q.shot('ed334-alpha-1440x900');
      await q.close();
      const qp = await page(390, 844, true);
      const readyP = await qp.until(READY, 15000).then(() => true, () => false);
      await qp.evalIn(`(() => { SELECTED_PROJECT = ${JSON.stringify(P.Alpha)}; PROJECT_TAB = 'tasks'; renderRows(); return 0; })()`);
      await sleep(1200);
      out.inset334.phone = await qp.evalIn(MAINGEO); out.inset334.readyP = readyP;
      await qp.shot('ed334-alpha-390x844');
      await qp.close();
    }
    // ---- a phone: no list dock, the PO dock keeps its Inbox tab
    const ph = await page(390, 844, true);
    await toPo(ph, P.Motors).catch(() => null);
    await sleep(600);
    out.phone = await ph.evalIn(`(() => ({ ld: !!LD.dock, narrow: !!PD.dock && PD.dock.narrow(), pdInbox: !!PD.dock && PD.dock.title('inbox') != null, W: document.documentElement.clientWidth, scrollW: document.documentElement.scrollWidth }))()`);
    await ph.shot('left-strip-phone');
    // #335: the phone's list wears the same task and session icons (set B) on its rows in no project
    out.phoneList = await ph.evalIn(`(() => {
      const un = projectById(UNASSIGNED_ID);
      const now = Date.now() / 1000;
      const rs = [{ sessionId: 'ph-sess-1', label: 'Fix my printer driver', headless: false, updatedAt: now, isLive: false, agent: 'claude' },
                  { sessionId: 'ph-task-1', roomId: 'room-phtask1', label: 'Old parts inventory', headless: true, updatedAt: now + 1, isLive: false, agent: 'claude' }];
      for (const r of rs) ALL_ROWS.push(r);
      if (un) un.sessions = (un.sessions || []).concat(rs.map(r => ({ sessionId: r.sessionId })));
      phPane('list'); swSetView('status');
      for (const d of document.querySelectorAll('details.sw-group[data-group="unassigned"]')) d.open = true;
      // each seeded row by its own id, scrolled to as a person would, its icon inside the screen
      const W = document.documentElement.clientWidth, H = document.documentElement.clientHeight;
      return rs.map(x => {
        const row = document.querySelector('[data-group="unassigned"] [data-sid="' + x.sessionId + '"]');
        const s = row && row.querySelector('.sw-kind-ico');
        if (!s) return { sid: x.sessionId, k: null };
        s.scrollIntoView({ block: 'center' });
        const r = s.getBoundingClientRect();
        return { sid: x.sessionId, k: s.getAttribute('aria-label'), w: Math.round(r.width), h: Math.round(r.height),
                 inView: r.left >= 0 && r.top >= 0 && r.right <= W && r.bottom <= H,
                 parts: [...s.querySelectorAll('rect, path, circle')].map(e => e.tagName).join(',') };
      });
    })()`);
    out.phoneListW = await ph.evalIn(`[document.documentElement.clientWidth, document.documentElement.scrollWidth]`);
    await ph.shot('left-strip-phone-list');
    await ph.evalIn(`(swSetView('recent'), phPane(''), 0)`);
    // ---- the same page made a computer's: the Inbox leaves the PO dock, onto the list dock's strip
    const RS = `({ tabs: [...document.querySelectorAll('#po-dock .dk-tab')].map(t => t.dataset.dkTab), narrow: PD.dock.narrow(), pdInbox: PD.dock.title('inbox') != null, lay: JSON.stringify(PD.dock.layout()), left: LD.dock ? [...document.querySelectorAll('#list-dock .dk-strip-left .dk-strip-btn[data-dk-auto]')].map(b => b.dataset.dkAuto) : [] })`;
    await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, ph.sessionId);
    await c.send('Emulation.setTouchEmulationEnabled', { enabled: false }, ph.sessionId);
    await ph.until('!PD.dock.narrow() && !!LD.dock', 10000); await sleep(600);
    out.phoneToWide = await ph.evalIn(RS);
    await ph.close();
    // ---- a computer's PO screen made a phone's and back: the Inbox is a tab there, the wide layout as it was
    const rz = await page(1440, 900, false);
    await toPo(rz, P.Motors);
    out.rzWide = await rz.evalIn(RS);
    await c.send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true }, rz.sessionId);
    await rz.until('PD.dock.narrow()', 10000); await sleep(600);
    out.rzPhone = await rz.evalIn(RS);
    await c.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, rz.sessionId);
    await rz.until('!PD.dock.narrow()', 10000); await sleep(600);
    out.rzBack = await rz.evalIn(RS);
    out.rzStoredWide = await rz.evalIn(`localStorage.getItem('cd-tool-strip')`);
    await rz.close();
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  out.errors = c.errors;
  if (A.shots) fs.writeFileSync(path.join(A.shots, 'left-strip.json'), JSON.stringify(out, null, 1));
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); try { if (process.env.ENSEMBLE_LS_PARTIAL) fs.writeFileSync(process.env.ENSEMBLE_LS_PARTIAL, JSON.stringify(global.OUT || {}, null, 1)); } catch (x) {} process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME, "needs node and Chrome")
class LeftStripInChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-ls-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        root = base / "EnsembleProjects"
        root.mkdir()
        (base / "transcripts").mkdir()
        (base / "cs").mkdir()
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
            # the Inbox row stays for every page: a page in front for a second marks
            # its answer seen, and the 1140 screenshots page lingers that long
            mock.patch.object(points, "mark_seen", lambda *a, **k: []),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)
        members = lambda home: [{"identity": "claude", "agent": "claude", "cwd": str(home)},
                                {"identity": "codex", "agent": "codex", "cwd": str(home)}]
        cls.ids = {}
        cls.rooms = {}
        for name in ("Motors", "Wheels", "Alpha"):
            ok, proj, _ = dashboard.register_project(name)
            assert ok, proj
            cls.ids[name] = proj["id"]
            if name in ("Motors", "Wheels"):
                home = Path(proj.get("home") or proj["path"])
                po = chatroom.create_room(f"{name} PO", members(home))
                dashboard.assign_session_project(po["id"], proj["id"])
                ok, why = dashboard.set_project_po(proj["id"], po["id"])
                assert ok, why
                cls.rooms[name] = po["id"]
                if name == "Motors":
                    cls.po = po["id"]
                    task = chatroom.create_room("Gearbox noise", members(home))
                    dashboard.assign_session_project(task["id"], proj["id"])
                    cls.task = task["id"]
                    text, ids = points.take(chatroom.get_room(po["id"], public=False), "Wider board", to="claude", key="k1")
                    assert ids == ["P1"], ids
                    chatroom.post_message(po["id"], "user", text, to="claude")
                    chatroom.post_message(po["id"], "claude", "Re P1: it is wider now.", to="user")
                    points.sync(po["id"], force=True)
        cls.loose = chatroom.create_room("Loose carriage inspection", members(base))["id"]
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "ids": cls.ids, "po": cls.po, "widths": WIDTHS, "shots": shots, "old": OLD,
                "loose": cls.loose, "withList": WITH_LIST, "withProjects": WITH_PROJECTS}
        script = base / "left_strip_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=480)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        if os.environ.get("ENSEMBLE_LS_DUMP"):
            Path(os.environ["ENSEMBLE_LS_DUMP"]).write_text(json.dumps(cls.got, indent=1), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def g(self, k):
        return self.got[k]

    def assertNoOverflow(self, g):
        self.assertLessEqual(g["scrollW"], g["W"])
        self.assertEqual(g["wide"], 0, g["wideWhat"])

    def assertOnePanel(self, g, x=0):
        """The list on top, the divider, the Inbox under it, all in the one panel."""
        ib, li, sp, bo = g["ldInbox"], g["ldList"], g["split"], g["ibxBody"]
        self.assertEqual(li["x"], ib["x"])
        self.assertEqual(li["y"], ib["y"], "the list at the top")
        self.assertEqual(sp["y"], li["y"] + li["h"], "the divider under the list")
        self.assertEqual(bo["y"], sp["y"] + sp["h"], "the Inbox under the divider")
        self.assertEqual(bo["y"] + bo["h"], ib["y"] + ib["h"], "the Inbox to the bottom")
        self.assertEqual(ib["x"], x)

    def assertRowsMatch(self, g):
        self.assertEqual(g["ibxRooms"], g["wantRooms"], "the Inbox shows what the list picked")

    def test_the_default_one_inbox_panel_on_the_left_strip(self):
        for w, _ in WIDTHS:
            g = self.got["widths"][str(w)]
            with self.subTest(w=w):
                self.assertEqual(g["left"], ["inbox"], "one button: Inbox (#328, P294)")
                self.assertEqual(g["right"], [])
                self.assertEqual(g["ghost"], 0)
                self.assertIsNone(g["list"], "no task list")
                self.assertEqual(g["inboxMode"], "pinned")
                self.assertEqual(g["ldInbox"]["x"], 0, "open and pinned: at the left edge, no strip (#358)")
                self.assertIsNone(g["strip"], "no left strip while the Inbox is open")
                self.assertTrue(g["ibxOpen"])
                self.assertEqual(g["ldInbox"]["w"], 260)
                self.assertOnePanel(g)
                self.assertFalse(g["pdInbox"], "the PO dock has no Inbox on a computer")
                self.assertIsNone(g["pdInboxEl"])
                self.assertFalse(g["pdInboxTab"])
                self.assertIsNone(g["bar"], "the bar's Inbox gives way")
                self.assertTrue(g["ibxTitle"].endswith(" · 1"), "the heading carries the count: " + g["ibxTitle"])
                self.assertFalse(g["tabBadge"], "the panel's head says only Inbox")
                self.assertGreater(g["rows"], 0)
                self.assertGreaterEqual(g["chat"]["x"], g["ldInbox"]["r"])
                self.assertLessEqual(g["chat"]["x"] - g["ldInbox"]["r"], 8)
                self.assertEqual(g["a7"], "1")
                self.assertNoOverflow(g)

    def test_1140_wide(self):
        g = self.g("w1140")
        self.assertEqual(g["left"], ["inbox"])
        self.assertOnePanel(g)
        self.assertGreaterEqual(g["chat"]["w"], 360)
        self.assertNoOverflow(g)

    def test_the_list_above_the_inbox(self):
        g = self.g("fresh")
        self.assertEqual(g["leftHeadTabs"], ["inbox"])
        self.assertTrue(g["leftHeadMenu"], "the panel keeps its Dock menu")
        self.assertOnePanel(g)
        self.assertEqual(g["projTitle"], "Projects")
        box, li = g["ldpBox"], g["ldList"]
        self.assertTrue(li["x"] <= box["x"] and box["r"] <= li["r"], "the rows inside the list")
        self.assertLessEqual(li["h"], g["ldInbox"]["h"] / 2 + 1, "as tall as its rows, up to half the panel")
        rows = g["ldp"]
        self.assertTrue(rows[0]["all"])
        self.assertEqual(rows[0]["t"], "All1")
        self.assertIsNone(rows[0]["ico"], "All has no icon")
        projs = [r["proj"] for r in rows if r["proj"]]
        self.assertEqual(sorted(projs), sorted(self.ids.values()), "every project")
        motors = next(r for r in rows if r["proj"] == self.ids["Motors"])
        self.assertTrue(motors["cur"], "the PO screen's project is selected")
        self.assertEqual(motors["t"], "Motors1", "with its Inbox count")
        self.assertEqual(sum(r["cur"] for r in rows), 1)
        loose = [r for r in rows if r["room"] == self.loose]
        self.assertEqual(len(loose), 1, "the task in no project, a row of its own")
        self.assertEqual(loose[0]["name"], "Loose carriage inspection", "no 'task' word in its name")
        self.assertFalse(g["scopeSw"], "the list chooses: no This/All switch")
        self.assertTrue(g["ibxTitle"].startswith("Inbox · Motors"), g["ibxTitle"])
        self.assertRowsMatch(g)

    def test_the_icons(self):
        rows = self.g("fresh")["ldp"]
        for r in rows[1:]:
            if r["room"]:
                continue   # a task's row says its state with a dot, not an icon (ED-507)
            with self.subTest(r=r["name"]):
                # #370: a project's tile is 22px; a session's icon stays 12px in its column.
                size = 22 if r["proj"] else 12
                self.assertEqual((r["ico"]["w"], r["ico"]["h"]), (size, size))
        self.assertEqual({r["ico"]["k"] for r in rows if r["proj"]}, {"swatch"})
        fills = [r["ico"]["fill"] for r in rows if r["proj"]]
        self.assertEqual(len(set(fills)), len(fills), "three projects, three colours: %s" % fills)

    def test_a_task_in_no_project_says_its_state_with_a_dot(self):
        # ED-507: its state's dot, named for a screen reader, in place of the clipboard
        # (#335), which the phone's list still shows (below).
        row = next(r for r in self.g("fresh")["ldp"] if r["room"] == self.loose)
        self.assertIsNone(row["ico"])
        self.assertTrue(row["dot"], row)

    def test_the_session_icon_is_a_terminal(self):
        # #335: a session the terminal window it runs in (its frame, the prompt >_)
        s = self.g("session")
        self.assertEqual(s["parts"], "rect,path")
        self.assertEqual(s["sz"], [12, 12])

    def test_the_phone_list_wears_the_same_icons(self):
        by = {i["sid"]: i for i in self.got["phoneList"]}
        want = {"ph-task-1": ("task", "rect,rect,path"), "ph-sess-1": ("session", "rect,path")}
        for sid, (k, parts) in want.items():
            with self.subTest(sid=sid):
                i = by[sid]
                self.assertEqual((i["k"], i["parts"], i["w"], i["h"]), (k, parts, 12, 12), i)
                self.assertTrue(i["inView"], "its icon on the screen: %s" % i)
        w, sw = self.got["phoneListW"]
        self.assertEqual((w, sw), (390, 390), "no sideways scroll on a phone")

    def test_the_divider(self):
        g = self.got
        a, b, c = g["split0"], g["split1"], g["split2"]
        self.assertEqual(a["splitAria"]["role"], "separator")
        self.assertIsNone(a["splitStored"])
        self.assertEqual(b["ldList"]["h"], a["ldList"]["h"] + 100, "dragged 100px down")
        self.assertEqual(b["splitStored"], str(b["ldList"]["h"]), "kept")
        self.assertEqual(b["splitAria"]["now"], b["ldList"]["h"])
        self.assertEqual(c["ldList"]["h"], b["ldList"]["h"] - 24, "ArrowUp: 24px")
        self.assertEqual(g["splitMin"]["ldList"]["h"], 60, "no shorter than 60px")
        mx = g["splitMax"]
        self.assertEqual(mx["ldList"]["h"], mx["ldInbox"]["h"] - 120, "the Inbox keeps 120px")
        self.assertEqual(mx["splitAria"]["max"], mx["ldInbox"]["h"] - 120)
        self.assertEqual(g["splitNone"]["ldList"]["h"], a["ldList"]["h"], "forgotten: as tall as its rows")
        for k in ("split1", "split2", "splitMin", "splitMax"):
            with self.subTest(k=k):
                self.assertOnePanel(g[k])
                self.assertEqual(g[k]["ldInbox"]["h"], a["ldInbox"]["h"], "the panel stays as tall")

    def test_the_pick_and_the_divider_survive_a_reload(self):
        r = self.g("alphaReloaded")
        self.assertEqual(r["ldSel"], self.ids["Alpha"])
        self.assertTrue(next(x for x in r["ldp"] if x["proj"] == self.ids["Alpha"])["cur"])
        self.assertTrue(r["ibxTitle"].startswith("Inbox · Alpha"), r["ibxTitle"])
        self.assertEqual(r["ldList"]["h"], 200)
        self.assertEqual(r["splitAria"]["now"], 200)
        s = self.g("selSeeded")
        self.assertEqual(s["ldSel"], "room:" + self.loose, "a pick from before, nothing open")
        self.assertTrue(next(x for x in s["ldp"] if x["room"] == self.loose)["cur"])
        self.assertIn("Loose carriage inspection", s["ibxTitle"])
        self.assertEqual(s["splitAria"]["now"], s["ldList"]["h"])
        self.assertRowsMatch(s)

    def test_a_remembered_pick_that_is_gone_falls_back_to_all(self):
        for k in ("proj", "room"):
            g = self.got["selGone"][k]
            with self.subTest(k=k):
                # a fresh page opens on the PO screen, which picks it; or nothing: All
                self.assertNotIn("gone000", g["ldSel"] or "")
                self.assertNotIn("gone000", g["selStored"] or "")
                self.assertEqual(sum(r["cur"] for r in g["ldp"]), 1, "one row picked")
                self.assertRowsMatch(g)

    def test_a_past_conversation_pick_is_not_gone(self):
        s = self.got["selPast"]
        self.assertFalse(s["gone"])
        self.assertEqual(s["sel"], "room:room-past000")

    def test_all_stays_all_when_a_project_is_opened_from_the_bar(self):
        # #390 (GitHub issue 56) replaces #328 review 1's "All gives way": All
        # stays All; the pick moves on underneath, for a later This project.
        a, b = self.g("allPicked"), self.g("allThenBar")
        self.assertEqual(a["scope"], "all")
        self.assertTrue(a["ldp"][0]["cur"])
        self.assertEqual(b["scope"], "all")
        self.assertEqual(b["ldSel"], self.ids["Wheels"])
        self.assertTrue(b["ldp"][0]["cur"], "All stays")
        self.assertFalse(next(r for r in b["ldp"] if r["proj"] == self.ids["Wheels"])["cur"])
        self.assertRowsMatch(b)

    def test_the_inbox_follows_the_pick(self):
        for k in ("fresh", "alpha", "loose", "motors", "wheels", "wheelsAll"):
            with self.subTest(k=k):
                self.assertRowsMatch(self.g(k))
        self.assertEqual(self.g("alpha")["ldSel"], self.ids["Alpha"])
        self.assertEqual(self.g("loose")["ldSel"], "room:" + self.loose)
        self.assertEqual(self.g("wheels")["selStored"], self.ids["Wheels"])

    def test_the_board_word(self):
        n = self.g("noun")
        self.assertEqual(n["projTitle"], "Initiatives")
        self.assertNotIn("project", n["panelText"].lower())
        self.assertEqual(self.g("nounAll"), "Every initiative's Inbox")

    def test_a_project_row_without_a_po_opens_its_page(self):
        a = self.g("alpha")
        self.assertFalse(a["po"])
        self.assertEqual(a["sel"], self.ids["Alpha"])
        self.assertTrue(next(r for r in a["ldp"] if r["proj"] == self.ids["Alpha"])["cur"])
        self.assertEqual(a["rows"], 0)
        self.assertEqual(a["left"], ["inbox"])
        self.assertTrue(a["ibxTitle"].startswith("Inbox · Alpha"), a["ibxTitle"])

    def test_a_saved_projects_panel_folds_into_the_one_panel(self):
        for k, mode in (("projPinned", "pinned"), ("projFloat", "float"), ("projWindow", "pinned"), ("bothPinned", "pinned")):
            g = self.got["a7"][k]
            with self.subTest(k=k):
                self.assertEqual(g["left"], ["inbox"], "no Projects panel left over")
                self.assertEqual(g["inboxMode"], mode)
                self.assertIsNotNone(g["ldInbox"])
                if mode == "pinned":
                    self.assertEqual(g["ldInbox"]["x"], 0)
                self.assertEqual(g["ibxOpen"], mode == "pinned")
                self.assertNoOverflow(g)

    def test_a_task_in_no_project_opens_its_conversation(self):
        o = self.g("loose")
        self.assertTrue(o["detail"], o)
        self.assertIn(self.loose, o["frames"])
        self.assertTrue(next(r for r in o["ldp"] if r["room"] == self.loose)["cur"])
        self.assertIn("Loose carriage inspection", o["ibxTitle"])

    def test_make_po_from_the_dots_and_the_right_click(self):
        for k in ("dotsMenu", "ctxMenu"):
            m = self.g(k)
            with self.subTest(k=k):
                self.assertIsNotNone(m)
                self.assertEqual(m["items"][0]["t"], "Open")
                mp = [i for i in m["items"] if i["makepo"]]
                self.assertEqual(len(mp), 1)
                self.assertTrue(mp[0]["t"].startswith("Make PO of a new"))
        t = self.g("termsRun")
        self.assertEqual(t, {"a": "ok", "b": "ok", "c": "ok", "calls": ["show:" + self.loose, "toggle:" + self.loose, "toggle:" + self.loose], "closed": True},
                         "the terminals item acts on the row's own task (its panel's frame, else the task), never the open one")
        run = self.g("actRun")
        self.assertEqual(run, {"found": True, "room": self.loose, "closed": True}, "an action runs for the row and the menu closes")
        self.assertTrue(self.g("dotsMenu")["expanded"])
        self.assertIsNone(self.g("dotsClosed"), "Esc closes it")
        self.assertIsNone(self.g("ctxClosed"), "a click elsewhere closes it")

    def test_a_session_in_no_project(self):
        s = self.g("session")
        self.assertTrue(s["un"])
        self.assertIsNotNone(s["row"])
        self.assertIn("Notes on the trip", s["row"])
        self.assertIn("session", s["row"])
        self.assertEqual(s["opened"], ["sess-loose-1"])

    def test_a_project_row_with_a_po_opens_it(self):
        m = self.g("motors")
        self.assertTrue(m["po"])
        self.assertEqual(m["pid"], self.ids["Motors"])
        self.assertGreater(m["rows"], 0)

    def test_the_board_follows_the_project_picked(self):
        m, w = self.g("boardMotors"), self.g("boardWheels")
        self.assertEqual(m["fly"], "board", m)
        self.assertTrue(m["gear"], "Motors' Board shows its task")
        self.assertEqual(w["fly"], "board", "the Board stays out")
        self.assertEqual(w["pid"], self.ids["Wheels"])
        self.assertEqual(w["sel"], self.ids["Wheels"])
        self.assertFalse(w["gear"], "Wheels' Board, not Motors'")
        self.assertGreater(w["w"], 0)

    def test_a_closed_board_does_not_reopen_on_a_later_project_pick(self):
        self.assertIsNone(self.g("boardClosedByInbox")["fly"])
        later = self.g("boardAfterClosedPick")
        self.assertEqual(later["pid"], self.ids["Motors"])
        self.assertIsNone(later["fly"], later)

    def test_clear_all_is_reachable_from_the_desktop_inbox(self):
        ready = self.g("clearReady")
        self.assertTrue(ready["button"])
        self.assertTrue(ready["doneWithThis"])
        self.assertEqual(len(ready["keys"]), 1)
        self.assertTrue(self.g("clearConfirm")["confirm"])
        self.assertEqual(self.g("clearConfirm")["keys"], ready["keys"])
        self.assertTrue(self.g("clearCancelled"))

    def test_the_inbox_on_another_projects_po(self):
        w = self.g("wheels")
        self.assertEqual(w["pid"], self.ids["Wheels"])
        self.assertEqual(w["rows"], 0, "nothing waits in Wheels")
        self.assertEqual(w["badge"], "")
        a = self.g("wheelsAll")
        self.assertGreater(a["rows"], 0, "All: Motors' row")
        self.assertTrue(a["ldp"][0]["cur"], "All selected")
        o = self.g("ibxOpened")
        self.assertEqual(o["pid"], self.ids["Motors"])
        self.assertTrue(o["po"])

    def test_the_modes(self):
        both = ["inbox"]
        u = self.g("unpinned")
        self.assertEqual(u["inboxMode"], "unpinned")
        self.assertEqual(u["left"], both)
        self.assertFalse(u["ibxOpen"])
        self.assertIsNotNone(u["strip"], "unpinned: the strip stays (#358)")
        f = self.g("inboxFly")
        self.assertIsNone(f["ldInbox"], "back on its strip")
        self.assertEqual(f["chat"]["x"], 52, "the conversation takes the column")
        self.assertIsNone(f["bar"], "the strip still has it")
        fl = self.g("float")
        self.assertEqual(fl["inboxMode"], "float")
        self.assertIsNotNone(fl["ldInbox"])
        self.assertFalse(fl["ibxOpen"])
        self.assertIsNotNone(fl["strip"], "floating: the strip stays (#358)")
        pi = self.g("pinned")
        self.assertEqual(pi["inboxMode"], "pinned")
        self.assertEqual(pi["ldInbox"]["x"], 0)
        self.assertTrue(pi["ibxOpen"])
        self.assertIsNone(pi["strip"])
        self.assertEqual(pi["chat"]["x"], self.g("fresh")["chat"]["x"])
        wn = self.g("window")
        self.assertEqual(wn["inboxMode"], "window")
        self.assertTrue(wn["inboxOut"])
        self.assertIsNone(wn["ldInbox"])
        self.assertIsNotNone(wn["bar"], "in its window: the bar's Inbox is back")
        self.assertFalse(wn["ibxOpen"])
        self.assertIsNotNone(wn["strip"], "in its window: the strip stays (#358)")
        self.assertEqual(self.g("popIn")["inboxMode"], "pinned")
        r = self.g("right")
        self.assertEqual((r["left"], r["right"]), ([], ["inbox"]))
        self.assertGreater(r["ldInbox"]["x"], r["chat"]["x"])
        self.assertEqual(self.g("first")["left"], both)
        for k in ("unpinned", "inboxFly", "float", "pinned", "window", "popIn", "right", "first"):
            with self.subTest(k=k):
                self.assertNoOverflow(self.g(k))

    # ---- #326 (P292): − on a pinned strip panel puts it away to its strip button
    def assertAway(self, g, left=True, right=True):
        self.assertEqual(g["mins"], 0)   # no minimised title bar anywhere
        if left:
            self.assertEqual(g["chat"]["x"], g["ls"]["r"])   # the conversation starts at the strip
        if right:
            self.assertEqual(g["chat"]["r"], g["rs"]["x"])
        self.assertEqual(g["left"], ["inbox"])
        self.assertEqual(g["right"], ["changes", "workspace", "board", "spec"])
        self.assertTrue(g["ldIbx"])   # the bar's Inbox still gives way to the strip's
        self.assertFalse(g["ibxOpen"])

    def assertAwayInbox(self, g):
        """#358: the Inbox put away; the strip with its icon and the heading's count."""
        self.assertEqual(g["inbox"], "hidden")
        self.assertIsNotNone(g["ls"])
        self.assertEqual(g["chat"]["x"], g["ls"]["r"])
        self.assertIsNotNone(g["icon"], "the strip shows the Inbox icon")
        self.assertTrue(g["badge"], "the strip shows the count")
        n = self.g("away")["open"]["ibxTitle"].rsplit(" · ", 1)[-1]
        self.assertEqual(g["badge"], n, "the strip's count is the heading's")

    def assertOpenInbox(self, g):
        """#358: the Inbox pinned and open; no strip, the panel at the left edge."""
        self.assertEqual((g["inbox"], g["inboxP"]), ("pinned", True))
        self.assertTrue(g["ibxOpen"])
        self.assertIsNone(g["ls"], "no left strip")
        self.assertEqual(g["ldInbox"]["x"], 0)
        self.assertRegex(g["ibxTitle"], r"^Inbox · Motors · \d+$")
        self.assertEqual(g["chat"]["x"], self.g("away")["open"]["chat"]["x"])

    def test_minimising_a_pinned_left_panel_puts_it_away(self):
        a = self.g("away")
        self.assertEqual((a["open"]["inbox"], a["open"]["inboxP"]), ("pinned", True))
        self.assertIsNone(a["open"]["ls"], "open and pinned: no strip (#358)")
        self.assertGreater(a["open"]["chat"]["x"], 200)
        self.assertOpenInbox(a["open"])
        self.assertAwayInbox(a["inboxAway"])
        self.assertOpenInbox(a["inboxBack"])
        for k, closed in (("inboxAway", ("inbox",)),):
            with self.subTest(k=k):
                g = a[k]
                self.assertAway(g)
                for id in closed:
                    self.assertEqual((g[id], g[id + "P"]), ("hidden", False))
        self.assertEqual((a["inboxBack"]["inbox"], a["inboxBack"]["inboxP"]), ("pinned", True))
        self.assertEqual(a["inboxBack"]["chat"]["x"], a["open"]["chat"]["x"])

    def test_minimising_a_pinned_right_tool_puts_it_away(self):
        a = self.g("away")
        self.assertEqual((a["boardPinned"]["board"], a["boardPinned"]["boardP"]), ("pinned", True))
        self.assertLess(a["boardPinned"]["chat"]["r"], a["boardPinned"]["rs"]["x"] - 200)
        for k in ("boardAway", "boardByButton"):
            with self.subTest(k=k):
                self.assertAway(a[k])
                self.assertEqual((a[k]["board"], a[k]["boardP"]), ("hidden", False))
        self.assertEqual((a["boardBack"]["board"], a["boardBack"]["boardP"]), ("pinned", True))
        self.assertEqual(a["boardBack"]["chat"]["r"], a["boardPinned"]["chat"]["r"])

    def test_an_unpinned_panel_still_slides_and_folds(self):
        a = self.g("away")
        self.assertEqual(a["unpinnedIn"]["inbox"], "unpinned")
        self.assertEqual(a["unpinnedIn"]["chat"]["x"], a["unpinnedIn"]["ls"]["r"])
        self.assertEqual((a["unpinnedOut"]["fly"], a["unpinnedOut"]["inboxP"]), ("inbox", True))
        self.assertEqual((a["unpinnedBack"]["fly"], a["unpinnedBack"]["inbox"], a["unpinnedBack"]["inboxP"]), (None, "unpinned", False))

    def test_a_put_away_panel_stays_away_over_a_reload(self):
        a = self.g("away")
        self.assertAway(a["beforeReload"])
        self.assertAway(a["reloaded"])
        self.assertEqual((a["reloaded"]["inbox"], a["reloaded"]["inboxP"]), ("hidden", False))
        self.assertEqual((a["reloadedBack"]["inbox"], a["reloadedBack"]["inboxP"]), ("pinned", True))
        self.assertAwayInbox(a["reloaded"])
        self.assertOpenInbox(a["reloadedBack"])
        self.assertOpenInbox(a["reopened"])

    def test_the_inbox_goes_away_and_comes_back_without_the_strip(self):
        t = self.g("away")["toggle"]
        self.assertEqual(len(t), 4)
        for i, g in enumerate(t):
            with self.subTest(i=i):
                (self.assertAwayInbox if i % 2 == 0 else self.assertOpenInbox)(g)

    def test_open_or_away_nothing_overflows_narrower(self):
        for k, g in self.g("away")["narrow"].items():
            with self.subTest(k=k):
                self.assertLessEqual(g["scrollW"], g["W"])
                self.assertEqual(g["ibxOpen"], k.endswith("open"))
                if k.endswith("open"):
                    self.assertIsNone(g["ls"])
                    self.assertEqual(g["ldInbox"]["x"], 0)
                else:
                    self.assertIsNotNone(g["icon"])
                    self.assertEqual(g["chat"]["x"], g["ls"]["r"])

    def test_a_saved_minimised_pinned_stack_opens_put_away(self):
        a = self.g("away")
        self.assertAway(a["migrated"])
        self.assertEqual(a["migrated"]["inbox"], "hidden")
        self.assertEqual((a["migratedBack"]["inbox"], a["migratedBack"]["inboxP"]), ("pinned", True))
        self.assertEqual(a["migratedBack"]["mins"], 0)

    def test_a_saved_minimised_mixed_stack_puts_its_strip_panel_away(self):
        a = self.g("away")
        self.assertIn('"board"', a["mixedSeed"])
        m = a["mixed"]
        self.assertEqual((m["board"], m["boardP"]), ("hidden", "false"))
        self.assertNotIn("board", m["minTabs"])   # no minimised Board stub beside the strip
        self.assertEqual(m["right"], ["changes", "workspace", "board", "spec"])
        self.assertEqual(a["mixedBack"]["board"], "pinned")

    def test_a_reload_keeps_the_layout(self):
        r = self.g("reloaded")
        self.assertEqual(r["left"], ["inbox"])
        self.assertEqual(r["inboxMode"], "unpinned")
        self.assertIsNone(r["ldInbox"])
        self.assertEqual(r["chat"]["x"], 52)

    def test_the_menu_tail(self):
        self.assertEqual([(m["id"], m["text"], m["checked"]) for m in self.g("menu1")],
                         [("inbox", "Inbox", False)], "no Panels › Tasks on a computer")
        self.assertEqual(self.g("menuInbox")["fly"], "inbox")
        m2 = {m["id"]: m for m in self.g("menu2")}
        self.assertTrue(m2["inbox"]["checked"] and m2["inbox"]["disabled"], "a docked Inbox stays")

    def test_reset_layout(self):
        b = self.g("beforeReset")
        self.assertEqual((b["left"], b["inboxMode"]), (["inbox"], "float"))
        r = self.g("reset")
        self.assertEqual(r["left"], ["inbox"])
        self.assertEqual(r["inboxMode"], "pinned")
        self.assertEqual(r["ldInbox"]["x"], 0)
        self.assertTrue(r["ibxOpen"])
        self.assertEqual(r["chat"]["x"], self.got["fresh"]["chat"]["x"])

    def test_a_layout_saved_before_moves_onto_the_strip(self):
        want = {"pinned": "pinned", "unpinned": "unpinned", "float": "float"}
        for was, mode in want.items():
            g = self.got["migr"][was]
            with self.subTest(was=was):
                self.assertEqual(g["left"], ["inbox"])
                self.assertIsNone(g["fly"], "nothing slides out by itself")
                self.assertEqual(g["ghost"], 0)
                self.assertEqual(g["inboxMode"], mode, "the Inbox as the PO dock kept it")
                self.assertFalse(g["pdInbox"])
                self.assertEqual((g["a5"], g["a6"]), ("1", "1"))
                self.assertNoOverflow(g)

    def test_a_layout_with_the_tasks_panel_drops_it(self):
        for k, mode, left in (("stripList", "pinned", []), ("dockedList", "float", ["inbox"])):
            g = self.got["migr"][k]
            with self.subTest(k=k):
                self.assertEqual(g["ghost"], 0, "no Tasks anywhere")
                self.assertIsNone(g["list"])
                self.assertEqual(g["left"], left, g["left"])
                self.assertIsNone(g["fly"])
                self.assertEqual(g["inboxMode"], mode, "the Inbox as the person kept it")
                self.assertIsNotNone(g["ldInbox"])
                self.assertLessEqual(g["chat"]["x"], 52 + 280 + 8, "nothing takes the list's place")
                self.assertNoOverflow(g)

    def test_a_resize_moves_the_inbox_between_the_docks(self):
        g = self.got
        wide, phone, back = g["rzWide"], g["rzPhone"], g["rzBack"]
        self.assertFalse(wide["pdInbox"])
        self.assertEqual(wide["left"], ["inbox"])
        self.assertTrue(phone["narrow"])
        self.assertIn("inbox", phone["tabs"], "a phone's PO dock has the Inbox as a tab")
        self.assertEqual(phone["tabs"][0], "po-chat")
        self.assertFalse(back["narrow"])
        self.assertFalse(back["pdInbox"])
        self.assertNotIn("inbox", back["tabs"])
        self.assertEqual(back["left"], ["inbox"])
        self.assertEqual(json.loads(back["lay"]), json.loads(wide["lay"]), "the wide layout as it was")
        self.assertNotIn('"inbox"', g["rzStoredWide"] or "", "the wide layout saved has no Inbox")
        p2w = g["phoneToWide"]
        self.assertFalse(p2w["narrow"])
        self.assertFalse(p2w["pdInbox"])
        self.assertNotIn("inbox", p2w["tabs"])
        self.assertNotIn('"inbox"', p2w["lay"])
        self.assertEqual(p2w["left"], ["inbox"])

    def test_800_wide(self):
        g = self.g("small")
        self.assertEqual(g["left"], ["inbox"])
        self.assertGreaterEqual(g["chat"]["w"], 360)
        self.assertNoOverflow(g)

    def test_a_phone_keeps_the_inbox_tab(self):
        g = self.g("phone")
        self.assertFalse(g["ld"], "no list dock on a phone")
        self.assertTrue(g["narrow"])
        self.assertTrue(g["pdInbox"], "the PO dock's Inbox tab")
        self.assertLessEqual(g["scrollW"], g["W"])

    def test_a_loose_rows_dots_open_its_menu(self):
        """ED-334: with the Files panel's listeners on, a real click on ⋯ (a task
        row and a session row) opens the row's menu inside the window, without
        opening the row; Escape and a click outside close it; Enter and Space
        on the focused ⋯ open it."""
        d = self.g("dots334")
        for kind in ("task", "session"):
            with self.subTest(kind=kind):
                o = d[kind]
                self.assertTrue(o["click"]["open"], o["click"])
                self.assertEqual(o["click"]["items"][0], "Open")
                items = o["click"]["items"]
                self.assertTrue(any(i.startswith("Make PO") for i in items), items)
                # the row's own actions (the same model as its row and task panel menus)
                self.assertIn("Rename…", items)
                self.assertTrue(any(i.startswith("Move to") for i in items), items)
                self.assertIn("Delete task…" if kind == "task" else "Delete session…", items)
                if kind == "session":
                    self.assertIn("Archive", items)
                self.assertTrue(o["click"]["inside"], o["click"])
                self.assertTrue(o["click"]["expanded"])
                self.assertEqual(o["click"]["opened"], [], "the row did not open")
                self.assertFalse(o["esc"]["open"]); self.assertFalse(o["esc"]["expanded"])
                self.assertTrue(o["esc"]["focusDots"], "Escape gives focus back to the ⋯")
                self.assertTrue(o["again"]["open"])
                self.assertFalse(o["outside"]["open"]); self.assertFalse(o["outside"]["expanded"])
                self.assertTrue(o["enter"]["open"], o["enter"]); self.assertTrue(o["enter"]["inside"])
                self.assertFalse(o["enterEsc"]["open"])
                self.assertTrue(o["space"]["open"], o["space"]); self.assertTrue(o["space"]["inside"])
                self.assertEqual(o["space"]["opened"], [], "the row did not open")
        self.assertEqual(d["phone"]["shown"], 0, "a phone has no left panel and no ⋯")

    def test_a_project_page_without_a_po_starts_beside_the_left_panel(self):
        g = self.g("inset334")
        self.assertTrue(g["ready"], "the 1440 page loaded before its Alpha page was painted")
        self.assertTrue(g["readyP"], "the 390 page loaded before its Alpha page was painted")
        w = g["wide"]
        self.assertFalse(w["po"]); self.assertFalse(w["detail"])
        self.assertIsNotNone(w["panelR"], w)
        self.assertGreaterEqual(w["viewL"], w["panelR"], w)
        self.assertLessEqual(w["viewR"], w["W"], w)
        p = g["phone"]
        self.assertFalse(p["ld"])
        self.assertGreaterEqual(p["viewL"], 0, p); self.assertLessEqual(p["viewL"], 24, p)
        self.assertLessEqual(p["scrollW"], p["W"], p)

    def test_the_page_threw_nothing(self):
        self.assertEqual(self.got["errors"], [])


if __name__ == "__main__":
    unittest.main()

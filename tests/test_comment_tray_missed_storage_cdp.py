"""A pending comment reaches the Send box's tray even when the box missed its
storage event (GitHub issue 90, #481).

In the workspace the chat frame draws no tray while the shared Send box
(#workspace-compose-frame) serves its room: the box draws it, and learned of a
new comment only from the `storage` event the chat's write fires. When that
one event did not arrive (seen on a Mac), the comment was highlighted in the
chat but the box showed nothing until a reload. The box now also reads the
stored comments again on the dashboard's 400 ms sync and when it comes back to
the front. The other way round, the chat learned only from a storage event
that the box cleared or sent its comments, and kept their highlights if it
missed it; the 400 ms sync now rechecks the chats too.

Driven in headless Chrome at 1728x1117, as a person does it (select words,
💬 Comment, type, Add), with every storage event to the box's page and to the
chat's swallowed:

  a. the PO's main chat: the tray shows in the box within 1.5 s, in view;
     Clear pressed in the box: the tray goes, and within 1.5 s so does the
     passage's highlight in the chat;
  b. a thread opened from the left panel (in place, the CEO's case): the same.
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
import dashboard  # noqa: E402
import threads  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402

NODE = shutil.which("node")
CDP_JS = chrome_profile.JS + r"""
const A = JSON.parse(process.argv[1]);
const { spawn } = require('child_process');
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function main() {
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + chromeProfile(A), '--no-first-run',
    '--no-default-browser-check', '--app=about:blank', '--disable-gpu', '--hide-scrollbars', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const wsUrl = await new Promise((res, rej) => {
    let buf = ''; ch.stderr.on('data', d => { buf += d; const m = buf.match(/DevTools listening on (ws:\S+)/); if (m) res(m[1]); });
    ch.on('exit', c => rej(new Error('chrome exited ' + c))); setTimeout(() => rej(new Error('no devtools ' + buf)), 20000);
  });
  const ws = new WebSocket(wsUrl); let id = 0; const waits = new Map(); const errs = [];
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });
  ws.onmessage = ev => { const m = JSON.parse(ev.data);
    if (m.method === 'Runtime.exceptionThrown') errs.push(String(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text).slice(0, 300));
    if (m.id && waits.has(m.id)) { const w = waits.get(m.id); waits.delete(m.id); m.error ? w.rej(new Error(m.error.message)) : w.res(m.result); } };
  const send = (method, params = {}, sessionId) => { const i = ++id; return new Promise((res, rej) => { waits.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); }); };
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: s } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, s); await send('Runtime.enable', {}, s);
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false }, s);
  const ev = async expr => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, s);
    if (r.exceptionDetails) throw new Error(expr.slice(0, 160) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
  const until = async (expr, label, ms = 25000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await ev(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + (label || expr)); };
  const press = async (x, y) => {
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y, buttons: 0 }, s);
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', buttons: 1, clickCount: 1 }, s);
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', buttons: 0, clickCount: 1 }, s);
    await sleep(450);
  };
  // `el` (an expression for an element, in any frame of the page): its centre
  // on the top page, and whether a press there reaches it.
  const at = (el, still = false) => ev(`(() => { const e = ${el}; if (!e) return null; ${still ? '' : "e.scrollIntoView({ block: 'nearest' });"}
    let x = 0, y = 0, w = e.ownerDocument.defaultView; const r = e.getBoundingClientRect();
    x = r.left + r.width / 2; y = r.top + r.height / 2;
    const chain = []; for (let f = w.frameElement; f; f = f.ownerDocument.defaultView.frameElement) chain.push(f);
    for (const f of chain) { const b = f.getBoundingClientRect(); x += b.left + f.clientLeft; y += b.top + f.clientTop; }
    let hit = document.elementFromPoint(x, y), lx = x, ly = y;
    for (const f of chain.reverse()) { if (hit !== f) break; const b = f.getBoundingClientRect(); lx -= b.left + f.clientLeft; ly -= b.top + f.clientTop; hit = f.contentDocument.elementFromPoint(lx, ly); }
    return { x, y, hits: !!hit && (hit === e || e.contains(hit)) }; })()`);
  const pressOn = async (el, label) => { const p = await at(el); if (!p) throw new Error('missing: ' + label); await press(p.x, p.y); return p; };

  const PO = `PD.els['po-chat'].querySelector('iframe.po-session:not([hidden])')`;
  const THR = `PD.thrIn?.el.querySelector('iframe')`;
  const WCF = `document.getElementById('workspace-compose-frame')`;
  // Every #cmt-tray on screen: in the top page and every same-origin frame,
  // recursively, through frames that are themselves on screen. Each by the
  // frames it is in (id, else first class), top first.
  const TRAYS = `(() => { const out = [];
    const shown = e => e.getClientRects().length > 0 && !e.hidden && !e.closest('[hidden]');
    const walk = (d, where) => {
      for (const t of d.querySelectorAll('#cmt-tray')) if (shown(t))
        out.push({ where, text: t.querySelector('.cmt-tray-head')?.textContent.replace(/\\s+/g, ' ').trim() || '' });
      for (const f of d.querySelectorAll('iframe')) { if (!shown(f)) continue; let cd = null; try { cd = f.contentDocument; } catch (e) {}
        if (cd) walk(cd, where.concat(f.id || String(f.className).split(' ')[0] || 'iframe')); }
    };
    walk(document, []); return out; })()`;
  // Each of `items` (an expression for {name: element}), as it is now, nothing
  // scrolled: wholly inside its frame's viewport and the top window's at
  // once, and what a press at its centre reaches, through the frames.
  const VIS = items => `(() => { const res = {};
    for (const [k, e] of Object.entries(${items})) {
      if (!e) { res[k] = null; continue; }
      const w = e.ownerDocument.defaultView, r = e.getBoundingClientRect();
      const inFrame = r.width > 0 && r.height > 0 && r.left >= -0.5 && r.top >= -0.5 && r.right <= w.innerWidth + 0.5 && r.bottom <= w.innerHeight + 0.5;
      const chain = []; for (let f = w.frameElement; f; f = f.ownerDocument.defaultView.frameElement) chain.push(f);
      let x = 0, y = 0; for (const f of chain) { const b = f.getBoundingClientRect(); x += b.left + f.clientLeft; y += b.top + f.clientTop; }
      const T = { l: r.left + x, t: r.top + y, r: r.right + x, b: r.bottom + y };
      const inTop = T.l >= -0.5 && T.t >= -0.5 && T.r <= innerWidth + 0.5 && T.b <= innerHeight + 0.5;
      const cx = (T.l + T.r) / 2, cy = (T.t + T.b) / 2;
      let hit = document.elementFromPoint(cx, cy), lx = cx, ly = cy;
      for (const f of [...chain].reverse()) { if (hit !== f) break; const b = f.getBoundingClientRect(); lx -= b.left + f.clientLeft; ly -= b.top + f.clientTop; hit = f.contentDocument.elementFromPoint(lx, ly); }
      res[k] = { inFrame, inTop, hits: !!hit && (hit === e || e.contains(hit)), top: Math.round(T.t), bottom: Math.round(T.b), h: Math.round(r.height),
        hit: hit ? (hit.id || String(hit.className) || hit.tagName).slice(0, 40) : null };
    }
    return res; })()`;
  // The box's tray parts, and the item that holds `words`.
  const ITEMS = words => `(() => { const d = ${WCF}.contentDocument, t = d.getElementById('cmt-tray');
    const item = ${JSON.stringify(words || '')} ? [...(t?.querySelectorAll('.cmt-item') || [])].find(i => i.textContent.includes(${JSON.stringify(words || '')})) : null;
    const o = { head: t?.querySelector('.cmt-tray-head strong') || null, submit: t?.querySelector('.cmt-submit') || null,
      clear: t?.querySelector('.cmt-clear') || null, input: d.getElementById('input') };
    if (${JSON.stringify(words || '')}) o.text = item?.querySelector('.cmt-item-n') || null;
    return o; })()`;
  const boxReady = `!document.getElementById('workspace-compose').hidden && ${WCF}?.contentDocument?.getElementById('send')?.disabled === false`;
  // The words `needle` selected in a balloon of the chat in `frame`.
  const choose = (frame, needle) => `(() => { const d = ${frame}.contentDocument, w = d.defaultView; w.getSelection().removeAllRanges();
    const t = [...d.querySelectorAll('#msgs .msg .text.md')].find(e => e.textContent.includes(${JSON.stringify(needle)}));
    if (!t) return false; t.scrollIntoView({ block: 'center' });
    const wk = d.createTreeWalker(t, NodeFilter.SHOW_TEXT); let x;
    while ((x = wk.nextNode())) { const i = x.nodeValue.indexOf(${JSON.stringify(needle)}); if (i >= 0) { w.getSelection().setBaseAndExtent(x, i, x, i + ${JSON.stringify(needle)}.length); return true; } }
    return false; })()`;
  // A comment as the person makes one: words selected, 💬 Comment, typed, Add.
  async function addComment(frame, needle, words) {
    const r = {};
    r.selected = await ev(choose(frame, needle));
    await until(`!!${frame}.contentDocument.querySelector('.sel-bar:not([hidden]) .sel-cmt:not([hidden])')`, 'selection bar');
    r.commentHit = (await pressOn(`${frame}.contentDocument.querySelector('.sel-bar .sel-cmt')`, 'Comment')).hits;
    await until(`!!${frame}.contentDocument.querySelector('.cmt-composer textarea')`, 'comment box', 5000);
    await send('Input.insertText', { text: words }, s);
    r.addHit = (await pressOn(`${frame}.contentDocument.querySelector('.cmt-composer .cmt-add')`, 'Add')).hits;
    await until(`Object.keys(localStorage).some(k => k.startsWith('cd-comment:'))`, 'stored', 5000).catch(() => null);
    return r;
  }

  const out = {};
  // No page in a frame (the box, the chats) ever hears a storage event: from
  // its first line, every storage listener it adds is swapped for one that
  // only counts the events. (A capture listener that stops them does not: at
  // the target Chrome runs the listeners in the order they were added.)
  const DEAF = `if (window !== window.top) {
    const add = EventTarget.prototype.addEventListener; window.__blocked = 0;
    window.addEventListener = function (t, f, o) { return add.call(this, t, t === 'storage' ? () => { window.__blocked++; } : f, o); };
  }`;
  const HEAD = `(${WCF}.contentDocument.querySelector('#cmt-tray .cmt-tray-head')?.textContent || '').replace(/\\s+/g, ' ').trim()`;
  const MARKS = frame => `${frame}.contentDocument.querySelectorAll('#msgs mark.cmt-hl').length`;
  // Add a comment with the box and the chat deaf to storage: when (ms) its
  // tray shows, in view; then Clear pressed in the box: when the tray and the
  // chat's highlight go.
  async function deaf(frame, needle, words) {
    const c = {};
    c.add = await addComment(frame, needle, words);
    const t0 = Date.now();
    c.shownMs = await until(`${HEAD}.includes('1 comment')`, 'tray', 3000).then(() => Date.now() - t0, () => null);
    c.blocked = await ev(`${WCF}.contentWindow.__blocked`);
    c.trays = await ev(TRAYS);
    c.vis = await ev(VIS(ITEMS(words)));
    c.marks = await ev(MARKS(frame));
    c.chatBlocked = await ev(`${frame}.contentWindow.__blocked`);
    const p = await at(`${WCF}.contentDocument.querySelector('#cmt-tray .cmt-clear')`);
    if (!p) throw new Error('missing: Clear');
    c.clearHit = p.hits;
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: p.x, y: p.y, buttons: 0 }, s);
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: p.x, y: p.y, button: 'left', buttons: 1, clickCount: 1 }, s);
    const t1 = Date.now();
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: p.x, y: p.y, button: 'left', buttons: 0, clickCount: 1 }, s);
    c.goneMs = await until(`!${HEAD} && !Object.keys(localStorage).some(k => k.startsWith('cd-comment:'))`, 'tray gone', 3000).then(() => Date.now() - t1, () => null);
    c.marksGoneMs = await until(`${MARKS(frame)} === 0`, 'highlight gone', 3000).then(() => Date.now() - t1, () => null);
    c.marksAfter = await ev(MARKS(frame));
    c.chatBlockedAfter = await ev(`${frame}.contentWindow.__blocked`);
    c.traysAfter = await ev(TRAYS);
    return c;
  }
  try {
    await send('Emulation.setDeviceMetricsOverride', { width: 1728, height: 1117, deviceScaleFactor: 1, mobile: false }, s);
    await send('Page.navigate', { url: A.base + '/' }, s);
    await until(`typeof ALL_ROWS !== 'undefined'`, 'page', 40000);
    await ev(`localStorage.setItem('cd-ldp-open', JSON.stringify([${JSON.stringify(A.proj)}])), 0`);
    await send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;\n' + DEAF }, s);
    await send('Page.navigate', { url: A.base + '/' }, s);
    await until(`window.ensBooted === true && typeof ALL_ROWS !== 'undefined' && ALL_ROWS.some(r => r.roomId === ${JSON.stringify(A.po)})`, 'rows', 40000);
    await ev(`SELECTED_PROJECT = ${JSON.stringify(A.proj)}; PROJECT_TAB = 'tasks'; renderRows(); 0`);
    await until(`document.body.classList.contains('po-dock') && !!${PO}?.contentDocument?.querySelector('#msgs .msg .text.md')`, 'PO chat', 30000);
    await until(`WC.target?.kind === 'po' && ${boxReady}`, 'box on the PO');
    await sleep(1000);
    const step = async (k, fn) => { try { out[k] = await fn(); } catch (e) { out[k] = { error: String(e && e.message || e).slice(0, 800) }; } };
    await step('po', () => deaf(PO, A.poWords, 'missed on the main chat'));
    await step('thread', async () => {
      const GROUP = `#ld-projs [data-ldp-thr=${JSON.stringify(A.proj)}]`;
      await until(`document.querySelectorAll('${GROUP} .ldp-trow[data-ldp-trow]').length >= 2`, 'thread rows', 40000);
      // The thread whose messages carry the words.
      const key = await ev(`[...document.querySelectorAll('${GROUP} > button, ${GROUP} > .ldp-tline')]
        .find(e => (ldtBtn(e)?.querySelector('.ldp-name')?.textContent || '').includes('board wider'))?.dataset.ldpTkey || ''`);
      if (!key) throw new Error('no thread row');
      const p = await at(`document.querySelector('${GROUP} > [data-ldp-tkey="${key}"]')`);
      if (!p) throw new Error('row not on screen');
      await press(p.x, p.y);
      await until(`!!PD.thrIn && pdThreadInShown() && PD.thrIn.tid === ${JSON.stringify(key.slice(2))} && !!${THR}?.contentDocument?.querySelector('#msgs .msg .text.md') && ${boxReady} && WC.target?.kind === 'thread'`, 'thread in place', 30000);
      await sleep(1500);
      const c = await deaf(THR, A.threadWords, 'missed in the thread');
      c.target = await ev(`WC.target.thread`);
      return c;
    });
    out.errors = errs.slice();
  } finally {
    try { await send('Browser.close'); } catch (e) {}
    ch.kill();
  }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""

PO_WORDS = "I'm the PO for Motors"
THREAD_WORDS = "The board is wider now"


@unittest.skipUnless(NODE and CHROME, "node and Chrome are needed")
class CommentTrayMissedStorage(unittest.TestCase):
    """A hub with one project whose PO chat has two threads. /api/room/resume
    runs as the hub's (the PO's delivery stubbed: the text goes into its
    transcript), and records what it was given; /test/sent lists it."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="ens-cmt-once-", ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        state = base / "state"; state.mkdir()
        root = base / "EnsembleProjects"; root.mkdir()
        (base / "transcripts").mkdir(); (base / "cs").mkdir()
        transcript = base / "transcripts" / "C--po"; transcript.mkdir()
        sid = "once-po"
        path = transcript / f"{sid}.jsonl"
        lock = threading.Lock()

        def turn(role, text, ts):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".%03dZ" % int(ts % 1 * 1000)
            msg = {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]}
            if role == "assistant":
                msg["stop_reason"] = "end_turn"
            return {"type": role, "timestamp": stamp, "sessionId": sid, "message": msg}

        def resume(h, room, text="", to="", key="", quiet=False, **kw):
            # Typed into the PO's conversation at once, as a running PO reads it.
            dashboard._typed_sends(room["id"], [{"key": key, "text": text}])
            with lock, path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(turn("user", text, time.time())) + "\n")
            return {"delivered": 1}
        for patch in [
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
            mock.patch.object(dashboard, "_send_left_behind", lambda *a, **k: ""),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            mock.patch.object(dashboard.Handler, "_resume_room", resume),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]:
            patch.start()
            cls.addClassCleanup(patch.stop)
        ok, proj, _ = dashboard.register_project("Motors")
        assert ok, proj
        cls.proj = proj["id"]
        home = Path(proj.get("home") or proj["path"])
        po = chatroom.create_room("PO talk", [{"identity": "claude", "agent": "claude", "role": "Product owner", "sessionId": sid, "cwd": str(home)}])
        cls.po = po["id"]
        room = chatroom.get_room(cls.po, public=False)
        room["mode"] = "solo"
        chatroom.update_room(room)
        dashboard.assign_session_project(cls.po, cls.proj)
        ok, why = dashboard.set_project_po(cls.proj, cls.po)
        assert ok, why
        t0 = time.time() - 3600
        path.write_text("".join(json.dumps(x) + "\n" for x in [
            turn("assistant", f"{PO_WORDS}: ask me anything about the board.", t0),
            turn("user", "Make the board wider.", t0 + 10),
            turn("assistant", f"{THREAD_WORDS}, and the panels fit.", t0 + 11),
            turn("user", "And the motors faster.", t0 + 20),
            turn("assistant", "The motors are twice as fast.", t0 + 21)]), encoding="utf-8")
        # Each topic sent as a new thread (#367: only the person starts one).
        for text, at in (("Make the board wider.", t0 + 10), ("And the motors faster.", t0 + 20)):
            threads.note_send(cls.po, "", "", [], False, text, now=at, new=True)

        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        server.daemon_threads = True
        server.handle_error = lambda *a: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        args = {**chrome_profile.node_args(), "tmp": str(base), "base": base_url,
                "proj": cls.proj, "po": cls.po, "poWords": PO_WORDS, "threadWords": THREAD_WORDS}
        run = subprocess.run([NODE, "-e", CDP_JS, json.dumps(args)], capture_output=True, encoding="utf-8", timeout=300)
        assert run.returncode == 0, run.stderr[-4000:]
        cls.got = json.loads(run.stdout.strip().splitlines()[-1])
        print(json.dumps(cls.got, indent=1))
        dump = os.environ.get("COMMENT_TRAY_MISSED_DUMP", "")
        if dump:
            Path(dump).write_text(json.dumps(cls.got, indent=1, ensure_ascii=False), encoding="utf-8")

    def check(self, c, words):
        self.assertNotIn("error", c, c.get("error"))
        self.assertEqual(c["add"], {"selected": True, "commentHit": True, "addHit": True}, c)
        self.assertGreater(c["blocked"], 0, "the chat's write fired a storage event the box did not get")
        self.assertIsNotNone(c["shownMs"], f"no tray in the box without a reload: {c['trays']}")
        self.assertLess(c["shownMs"], 1500, c)
        self.assertEqual([t["where"] for t in c["trays"]], [["workspace-compose-frame"]], c["trays"])
        for k in ("head", "submit", "clear", "text"):
            v = c["vis"][k]
            self.assertTrue(v and v["inFrame"] and v["inTop"] and v["hits"], (k, v))
        self.assertEqual(c["marks"], 1, "the passage is highlighted in the chat")
        self.assertTrue(c["clearHit"], c)
        self.assertIsNotNone(c["goneMs"], f"the tray stayed after Clear: {c['traysAfter']}")
        self.assertEqual(c["traysAfter"], [])
        self.assertGreater(c["chatBlockedAfter"], c["chatBlocked"], "Clear fired a storage event the chat did not get")
        self.assertIsNotNone(c["marksGoneMs"], f"the chat kept the highlight after Clear in the box: {c['marksAfter']}")
        self.assertLess(c["marksGoneMs"], 1500, c)

    def test_a_main_chat(self):
        self.check(self.got["po"], "missed on the main chat")

    def test_b_thread_from_left_panel(self):
        c = self.got["thread"]
        self.check(c, "missed in the thread")
        self.assertTrue(c["target"], c)

    def test_no_script_errors(self):
        self.assertEqual(self.got["errors"], [])


if __name__ == "__main__":
    unittest.main()

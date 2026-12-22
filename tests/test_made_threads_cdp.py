"""A thread made afterwards from recent messages of the PO chat (#452,
issue 80), in a real Chrome.

The PO chat's main chat holds a conversation about the export (sam's
question, the PO's answer, the PO's words and a card about it, sam's answer to
the card, a report of the task it names, sam's thanks) mixed with one about
the release notes (sam's question and the PO's answer).

* On a main-chat balloon, on hover: "Make thread…" beside Copy link and Reply
  in thread; clicked, the picker opens beside the chat with the hub's ticks
  and why (the export conversation ticked, the release notes one not), a
  summary of what it ticked, the suggested title, and "Make thread · N
  messages" with the count of the ticks.
* Unticking a row lowers the count, ticking it again raises it.
* Cancel and Esc close the picker: nothing made.
* Make thread: the main chat shows "N messages moved to thread <title>
  Undo" where the first one was, the unticked messages stay where they were;
  the title opens the thread, which starts "Made from N messages of the main
  chat · HH:MM" and holds the moved messages.
* Undo: the messages are back in the main chat, no moved line, nothing in
  the chat's thread record.

Real mouse clicks and keys (CDP Input). MADE_SHOTS=<dir> also saves the four
screenshots of the way it looks (the hovered balloon, the picker, the main
chat after, the thread) in that directory.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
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
import asks  # noqa: E402
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import points  # noqa: E402
import threads  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests.test_thread_panel_cdp import CDP_JS as PANEL_JS, NODE  # noqa: E402

CARD_ID = 'c0ffee452'
ASK = 'Which export goes out this week?'
CARD_TEXT = ASK
PICKED = 'Re P1: CSV is done and tested.'       # the balloon "Make thread…" is clicked on
TITLE = 'Can the export ship this week?'
# The rows the hub ticks (the start of each row's text) and the ones it leaves.
TICKED = ('Can the export ship this week?', 'Re P1: CSV is done', 'The JSON fix is #453.',
          'CSV now, JSON Monday', '#453 completed', 'Thanks, ship the CSV export.')
LEFT = ('Did the release notes for 0.9 go out?', 'Re P2: not yet')

CDP_JS = PANEL_JS[:PANEL_JS.index('  const PO = ')] + r"""
  const fs = require('fs'), path = require('path');
  const out = {};
  const J = JSON.stringify;
  // The chat's thread record as the hub keeps it, read from disk.
  const side = () => { try { return JSON.parse(fs.readFileSync(A.side, 'utf8')); } catch (e) { return {}; } };
  const made = () => side().made || {};
  const holds = async (expression, tries = 80) => { for (let i = 0; i < tries; i++) { try { if (await ev(expression)) return true; } catch (e) {} await sleep(150); } return false; };
  const fileHolds = async (fn, tries = 80) => { for (let i = 0; i < tries; i++) { if (fn()) return true; await sleep(150); } return false; };
  // Where what expr finds is, in the page (scrolled into view first); hit:
  // what is at its middle is the element (nothing covers it).
  const where = async (expr, what, block = 'nearest') => {
    const r = await ev(`(() => { const e=${expr}; if (!e) return null; e.scrollIntoView({block:'${block}'}); const r=e.getBoundingClientRect();
      const at=document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
      return {x:r.x+r.width/2, y:r.y+r.height/2, w:r.width, h:r.height, hit:!!at && (at===e || e.contains(at))}; })()`);
    if (!r || !r.w || !r.h) throw Error('not shown: ' + what + ' ' + J(r));
    return r;
  };
  const hover = async (expr, what) => { const r = await where(expr, what, 'center');
    await send('Input.dispatchMouseEvent', {type:'mouseMoved', x:r.x, y:r.y}, s); await send('Input.dispatchMouseEvent', {type:'mouseMoved', x:r.x + 1, y:r.y}, s); return r; };
  // The page settled: the hub's "Reading conversations" box gone.
  const settle = async () => { await holds(`!document.getElementById('ens-progress') || document.getElementById('ens-progress').hidden`, 60); await sleep(400); };
  const click = async (expr, what) => {
    const r = await where(expr, what);
    await send('Input.dispatchMouseEvent', {type:'mouseMoved', x:r.x, y:r.y}, s);
    await send('Input.dispatchMouseEvent', {type:'mousePressed', x:r.x, y:r.y, button:'left', clickCount:1}, s);
    await send('Input.dispatchMouseEvent', {type:'mouseReleased', x:r.x, y:r.y, button:'left', clickCount:1}, s);
    return r.hit;
  };
  const key = async (k, code) => {
    await send('Input.dispatchKeyEvent', {type:'rawKeyDown', key:k, code:k, windowsVirtualKeyCode:code}, s);
    await send('Input.dispatchKeyEvent', {type:'keyUp', key:k, code:k, windowsVirtualKeyCode:code}, s);
  };
  // Screenshots for the PO (MADE_SHOTS): the part of the page in the box of
  // the elements the expressions find.
  const shot = async (name, exprs) => {
    if (!A.shots) return;
    await settle();
    const box = await ev(`(() => { const rs=[${exprs.join(',')}].filter(Boolean).map(e => e.getBoundingClientRect()).filter(r => r.width && r.height);
      if (!rs.length) return null; const x=Math.min(...rs.map(r=>r.left)), y=Math.min(...rs.map(r=>r.top));
      return {x, y, width:Math.max(...rs.map(r=>r.right))-x, height:Math.max(...rs.map(r=>r.bottom))-y}; })()`);
    const full = await send('Page.captureScreenshot', {format:'png'}, s);
    fs.writeFileSync(path.join(A.shots, name + '-full.png'), Buffer.from(full.data, 'base64'));
    if (box) {
      const r = await send('Page.captureScreenshot', {format:'png', clip:{...box, scale:1}}, s);
      fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64'));
    }
  };
  const errors = [];
  await send('Runtime.enable', {}, s);
  c.addEventListener('message', ev => { const m = JSON.parse(ev.data);
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
    if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push(m.params.args.map(a => a.value ?? a.description).join(' ')); });
  const BAL = tok => `[...document.querySelectorAll('#msgs .msg[data-mid]')].find(m => m.textContent.includes(${J(tok)}))`;
  const BALS = `[...document.querySelectorAll('#msgs .msg[data-mid]')].map(m => m.querySelector('.text, .body, .md')?.textContent?.trim().slice(0, 60) || m.textContent.replace(/\\s+/g,' ').trim().slice(0, 80))`;
  const HAS = tok => `!!(${BAL(tok)})`;
  const MK = `(() => { const sd=document.getElementById('mk-side'), go=document.getElementById('mk-go');
    return {open:!!sd && !sd.hidden, layer:!!sd && sd.classList.contains('layer'), width:sd ? Math.round(sd.getBoundingClientRect().width) : 0,
      note:document.querySelector('#mk-body .mk-note')?.textContent.trim()||'', earlier:document.querySelector('#mk-body .mk-earlier')?.textContent.replace(/\\s+/g,' ').trim()||'',
      go:go?.textContent||'', goDisabled:!!go?.disabled, title:document.getElementById('mk-name')?.value ?? null,
      focus:document.activeElement?.id||'', err:document.getElementById('mk-err')?.hidden ? '' : document.getElementById('mk-err')?.textContent||'',
      rows:[...document.querySelectorAll('#mk-body .mk-pick li')].map(li => ({on:li.classList.contains('on'), checked:!!li.querySelector('input')?.checked,
        k:li.querySelector('input')?.dataset.k||'', who:li.querySelector('.mk-meta .rl')?.textContent.trim()||'',
        meta:li.querySelector('.mk-meta')?.textContent.replace(/\\s+/g,' ').trim()||'',
        why:li.querySelector('.mk-why')?.textContent.trim()||'', here:!!li.querySelector('.mk-here'), text:li.querySelector('.mk-txt')?.textContent.trim()||''}))}; })()`;
  const ROW = tok => `[...document.querySelectorAll('#mk-body .mk-pick li')].find(li => li.querySelector('.mk-txt')?.textContent.trim().startsWith(${J(tok)}))?.querySelector('input')`;
  const MOVED = `(() => { const l=document.querySelector('#msgs .mk-moved'); if (!l) return null;
    return {text:l.textContent.replace(/\\s+/g,' ').trim(), title:l.querySelector('.thr-open')?.textContent||'', tid:l.querySelector('.thr-open')?.dataset.thr||'',
      undo:!!l.querySelector('.mk-undo'), n:document.querySelectorAll('#msgs .mk-moved').length}; })()`;
  try {
    await size(1100, 1200);
    await send('Emulation.setEmulatedMedia', {features:[{name:'prefers-color-scheme', value:'light'}]}, s);
    await send('Emulation.setFocusEmulationEnabled', {enabled:true}, s).catch(() => {});
    await send('Page.navigate', {url:A.base + '/session?id=' + encodeURIComponent(A.po)}, s);
    await until(`typeof THREADED !== 'undefined' && THREADED && ${HAS(A.picked)} && ${HAS('Thanks, ship the CSV')}`, 'PO chat');
    out.before = await ev(BALS);

    // The way in: on hover, beside Copy link and Reply in thread.
    out.btnIdle = await ev(`(() => { const b=(${BAL(A.picked)}).querySelector('.mk-thread'); return b ? getComputedStyle(b).clipPath : null; })()`);
    await settle();
    await hover(BAL(A.picked), 'the PO answer');
    await sleep(200);
    out.btnHover = await ev(`(() => { const m=${BAL(A.picked)}, b=m.querySelector('.mk-thread'); return b ? {clip:getComputedStyle(b).clipPath, text:b.textContent,
      hovered:m.matches(':hover'),
      siblings:[...b.parentElement.querySelectorAll('button')].sort((x, y) => x.getBoundingClientRect().left - y.getBoundingClientRect().left).map(x => x.textContent.trim())} : null; })()`);
    // Which balloons of the main chat offer it (and the other two controls).
    out.offered = await ev(`[...document.querySelectorAll('#msgs .msg[data-mid]')].map(m => ({mid:m.dataset.mid, text:m.textContent.replace(/\\s+/g,' ').trim().slice(0, 50),
      btns:[...m.querySelectorAll('.copy-link, .thr-reply, .mk-thread')].sort((x, y) => x.getBoundingClientRect().left - y.getBoundingClientRect().left).map(b => b.textContent.trim())}))`);
    await shot('1-way-in', [`document.getElementById('msgs')`]);

    // The picker, with the hub's ticks.
    out.openHit = await click(`(${BAL(A.picked)}).querySelector('.mk-thread')`, 'Make thread…');
    await until(`(() => { const sd=document.getElementById('mk-side'); return !!sd && !sd.hidden && !!document.querySelector('#mk-body .mk-pick li'); })()`, 'picker');
    out.picker = await ev(MK);
    await shot('2-picker', [`document.getElementById('mk-side')`]);
    // Untick one, tick it again: the count follows.
    out.untickHit = await click(ROW('Thanks, ship'), 'untick Thanks');
    out.unticked = await ev(MK);
    await click(ROW('Thanks, ship'), 'tick Thanks again');
    out.reticked = await ev(MK);
    // Tick one the hub left: the count follows too; untick it again.
    await click(ROW(A.left[0]), 'tick the release notes');
    out.tickedLeft = await ev(MK);
    await click(ROW(A.left[0]), 'untick the release notes');
    out.untickedLeft = await ev(MK);

    // Cancel: closed, nothing made.
    out.cancelHit = await click(`document.getElementById('mk-cancel')`, 'Cancel');
    await holds(`document.getElementById('mk-side').hidden`, 20);
    out.afterCancel = {picker:await ev(MK), made:made(), moved:await ev(MOVED)};
    // Esc: the same.
    await hover(BAL(A.picked), 'the PO answer');
    await click(`(${BAL(A.picked)}).querySelector('.mk-thread')`, 'Make thread… again');
    await until(`!document.getElementById('mk-side').hidden && !!document.querySelector('#mk-body .mk-pick li')`, 'picker again');
    out.reopened = await ev(MK);
    await key('Escape', 27);
    await holds(`document.getElementById('mk-side').hidden`, 20);
    await sleep(400);
    out.afterEsc = {picker:await ev(MK), made:made(), moved:await ev(MOVED)};

    // Make it.
    await hover(BAL(A.picked), 'the PO answer');
    await click(`(${BAL(A.picked)}).querySelector('.mk-thread')`, 'Make thread… to make');
    await until(`!document.getElementById('mk-side').hidden && !!document.querySelector('#mk-body .mk-pick li')`, 'picker to make');
    out.toMake = await ev(MK);
    out.goHit = await click(`document.getElementById('mk-go')`, 'Make thread · N');
    out.madeFile = await fileHolds(() => Object.keys(made()).length === 1);
    out.made = made();
    await holds(`!!(${MOVED}) && document.getElementById('mk-side').hidden`);
    await holds(`!(${HAS('Thanks, ship the CSV')})`, 40);
    out.moved = await ev(MOVED);
    out.after = await ev(BALS);
    out.pickerAfter = await ev(MK);
    await ev(`document.activeElement && document.activeElement.blur && document.activeElement.blur(), 0`);
    await send('Input.dispatchMouseEvent', {type:'mouseMoved', x:5, y:995}, s);
    await shot('3-main-after', [`document.getElementById('msgs')`]);

    // The title opens the thread: "Made from N messages…" and the moved ones.
    out.titleHit = await click(`document.querySelector('#msgs .mk-moved .thr-open')`, 'the thread title');
    await until(`(() => { const d=document.getElementById('ts-frame')?.contentDocument; return !!d?.querySelector('#msgs .msg[data-mid]') && !!d.querySelector('#msgs .mk-made'); })()`, 'the made thread');
    await sleep(500);
    out.thread = await ev(`(() => { const d=document.getElementById('ts-frame').contentDocument;
      return {title:document.getElementById('ts-title')?.textContent||'', made:d.querySelector('#msgs .mk-made')?.textContent.replace(/\\s+/g,' ').trim()||'',
        madeFirst:d.querySelector('#msgs')?.firstElementChild?.classList.contains('mk-made') || d.querySelector('#msgs .mk-made')?.previousElementSibling === null,
        link:d.querySelector('#msgs .mk-made a')?.getAttribute('href')||'',
        msgs:[...d.querySelectorAll('#msgs .msg[data-mid]')].map(m => m.textContent.replace(/\\s+/g,' ').trim().slice(0, 120)),
        card:!!d.querySelector('#msgs .ask-card, #msgs [data-ask]'), moved:!!d.querySelector('#msgs .mk-moved')}; })()`);
    await shot('4-thread', [`document.getElementById('thr-side')`]);
    await click(`document.getElementById('ts-close')`, 'close the thread');
    await holds(`document.getElementById('thr-side').hidden`, 20);

    // Undo: everything back.
    out.undoHit = await click(`document.querySelector('#msgs .mk-moved .mk-undo')`, 'Undo');
    out.undoFile = await fileHolds(() => Object.keys(made()).length === 0);
    await holds(`!(${MOVED}) && ${HAS('Thanks, ship the CSV')} && ${HAS('The JSON fix is #453.')}`);
    out.afterUndo = {moved:await ev(MOVED), bals:await ev(BALS), made:made()};

    // Review 3: a reply for a picker closed since never lands in the one open
    // now. A's suggestion is slow; A is closed, B opened: B's rows stay.
    const midA = await ev(`${BAL('Re P1: CSV is done')}?.dataset.mid`), midB = await ev(`${BAL('Did the release notes')}?.dataset.mid`);
    await ev(`(() => { const f0 = window.__f0 = window.fetch;
      window.fetch = (u, o) => String(u).includes('/thread/suggest') && String(u).includes('mid=' + encodeURIComponent(${J(midA)}))
        ? new Promise(ok => setTimeout(ok, 1500)).then(() => f0(u, o)) : f0(u, o); return 0; })()`);
    await ev(`(mkOpen(${J(midA)}), mkClose(), mkOpen(${J(midB)}), 0)`);
    await sleep(2500);
    out.race = {midB, mid: await ev('MK && MK.mid'), here: await ev(`document.querySelector('#mk-body .mk-pick li .mk-here')?.closest('li').querySelector('.mk-txt').textContent.trim()||''`),
                picker: await ev(MK)};
    await ev(`(mkClose(), window.fetch = window.__f0, 0)`);

    // Review 3: a busy window lists part of it; "Show an hour earlier" moves
    // the list, and a row ticked before stays ticked, said, and made.
    const row = (id, ts, text, ticked, why) => ({id, kind:'human', who:'sam', ts, where:'main', text, ticked, why});
    const T = Math.floor(Date.now() / 1000) - 600;
    const first = {items:[row('w:1', T + 10, 'First listed', true, 'P1'), row('w:2', T + 20, 'Picked here', true, 'picked'), row('w:3', T + 30, 'Ticked by sam', false, '')],
                   title:'Busy', from:T, earlier:T - 3600, cutBefore:3, cutAfter:0};
    const wider = {items:[row('w:0', T - 100, 'An hour earlier', false, ''), row('w:1', T + 10, 'First listed', true, 'P1'), row('w:2', T + 20, 'Picked here', true, 'picked')],
                   title:'Busy', from:T - 3600, earlier:T - 7200, cutBefore:0, cutAfter:1};
    await ev(`(() => { const f0 = window.__f0 = window.fetch; window.__made = null;
      const json = (d, st) => new Response(JSON.stringify(d), {status: st, headers: {'Content-Type': 'application/json'}});
      window.fetch = (u, o) => { u = String(u);
        if (u.includes('/thread/suggest')) return Promise.resolve(json(u.includes('from=') ? ${J(wider)} : ${J(first)}, 200));
        if (u.includes('/thread/make')) { window.__made = JSON.parse(o.body); return Promise.resolve(json({message: 'stopped by the test'}, 500)); }
        return f0(u, o); }; return 0; })()`);
    await ev(`(mkOpen('w:2'), 0)`);
    await holds(`!!(${ROW('Ticked by sam')})`, 40);
    out.wideTickHit = await click(ROW('Ticked by sam'), 'tick a row');
    out.wideBefore = await ev(MK);
    out.wideHit = await click(`document.querySelector('#mk-body .mk-wider')`, 'Show an hour earlier');
    await holds(`!!(${ROW('An hour earlier')})`, 40);
    out.wideAfter = await ev(MK);
    out.wideAway = await ev(`document.querySelector('#mk-body .mk-away')?.textContent.trim()||''`);
    out.wideGoHit = await click(`document.getElementById('mk-go')`, 'Make thread');
    await holds('!!window.__made', 40);
    out.wideMade = await ev('window.__made');
    await ev(`(mkClose(), window.fetch = window.__f0, 0)`);
    out.errors = errors;
    console.log(JSON.stringify(out));
  } finally { await send('Browser.close').catch(()=>{}); ch.kill(); }
}
main().catch(e=>{console.error(e.stack||String(e));process.exit(1)});
"""


@unittest.skipUnless(NODE and CHROME, 'needs Node and Chrome')
class MadeThreads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ens-made-threads-', ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name)
        cls.world(base)
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        shots = os.environ.get('MADE_SHOTS', '')
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), 'tmp': cls.tmp.name,
                'base': f'http://127.0.0.1:{cls.server.server_address[1]}', 'po': cls.po,
                'side': str(threads._path(cls.po)), 'picked': PICKED, 'left': list(LEFT),
                'shots': str(Path(shots).resolve()) if shots else ''}
        script = base / 'made_threads_cdp.js'; script.write_text(CDP_JS, encoding='utf-8')
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding='utf-8', timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        cls.side = threads.load_side(cls.po)
        assert str(threads._path(cls.po)).startswith(cls.tmp.name), threads._path(cls.po)
        print('\nmade threads CDP: ' + json.dumps(cls.got, indent=1, ensure_ascii=False))

    @classmethod
    def world(cls, base: Path):
        """A temp hub: a project whose PO chat holds the two conversations."""
        state = base / 'state'; state.mkdir()
        cls.root = base / 'EnsembleProjects'; cls.root.mkdir()
        (base / 'transcripts').mkdir(); (base / 'cs').mkdir()
        (state / 'settings.json').write_text(json.dumps({'operatorNickname': 'sam'}), encoding='utf-8')
        cls.patches = [
            mock.patch.object(dashboard, 'PROJECTS_ROOT', cls.root),
            mock.patch.object(dashboard, 'DASHBOARD_DIR', state),
            mock.patch.object(dashboard, 'PROJECTS_FILE', state / 'projects.json'),
            mock.patch.object(dashboard, 'SESSION_PROJECTS_FILE', state / 'session_projects.json'),
            mock.patch.object(dashboard, 'SETTINGS_FILE', state / 'settings.json'),
            mock.patch.object(dashboard, 'LABELS_FILE', state / 'labels.json'),
            mock.patch.object(dashboard, 'PROJ_DIR', base / 'transcripts'),
            mock.patch.object(dashboard, 'CS_ROOT', base / 'cs'),
            mock.patch.object(chatroom, 'ROOMS_DIR', base / 'rooms'),
            mock.patch.object(dashboard, 'load_live', lambda: []),
            mock.patch.object(dashboard, '_read_agent_session_files', lambda *a, **k: []),
            mock.patch.object(dashboard, '_send_left_behind', lambda *a, **k: ''),
            mock.patch.object(dashboard.Handler, '_agent_peer', lambda h: ''),
            mock.patch.object(dashboard.Handler, 'log_message', lambda *a, **k: None),
            mock.patch.object(dashboard.Handler, '_resume_room', lambda *a, **k: {'delivered': 1}),
            mock.patch.dict(os.environ, {'CODEX_HOME': str(base / 'codex')}),
        ]
        for p in cls.patches:
            p.start(); cls.addClassCleanup(p.stop)
        threads.forget()
        cls.addClassCleanup(threads.forget)
        ok, proj, _ = dashboard.register_project('Exports'); assert ok, proj
        cls.proj = proj['id']
        home = Path(proj.get('home') or proj['path'])
        cls.sid = sid = 'made-threads-po'
        po = chatroom.create_room('PO talk', [{'identity': 'claude', 'agent': 'claude', 'role': 'Product owner',
                                               'sessionId': sid, 'cwd': str(home)}])
        po_data = chatroom.get_room(po['id'], public=False)
        po_data['mode'] = 'solo'; chatroom.update_room(po_data)
        dashboard.assign_session_project(po['id'], cls.proj)
        dashboard.set_project_po(cls.proj, po['id'])
        cls.po = po['id']
        assert threads.is_threaded(cls.po)
        (base / 'transcripts' / 'C--po').mkdir()
        cls.transcript = base / 'transcripts' / 'C--po' / f'{sid}.jsonl'
        at = time.time() - 50 * 60
        room = lambda: chatroom.get_room(cls.po, public=False)  # noqa: E731
        q1, (p1,) = points.take(room(), TITLE, '', 'send:export', now=at)
        q2, (p2,) = points.take(room(), 'Did the release notes for 0.9 go out?', '', 'send:notes', now=at + 240)
        assert (p1, p2) == ('P1', 'P2'), (p1, p2)
        cls.write([cls.turn('user', q1, at),
                   cls.turn('assistant', f'Re {p1}: CSV is done and tested. JSON still needs a day: '
                                         'dates come out in two formats.', at + 60),
                   cls.turn('user', q2, at + 240),
                   cls.turn('assistant', f'Re {p2}: not yet, #451 writes them; out by 15:00.', at + 300),
                   cls.turn('assistant', 'The JSON fix is #453.', at + 420)])
        # The PO's card just after its words (one balloon on the page), about P1.
        r = room()
        # The task is named in the PO's words before it ("The JSON fix is
        # #453."), one balloon with the card: the report of #453 is ticked.
        r['messages'].append({'id': CARD_ID, 'from': 'claude', 'to': 'user', 'ts': at + 425, 'text': CARD_TEXT,
                              'asks': [{'n': 0, 'question': ASK, 'kind': 'decision',
                                        'options': [{'label': 'CSV now, JSON Monday', 'detail': '', 'recommended': True},
                                                    {'label': 'Both on Monday', 'detail': '', 'recommended': False}]}],
                              'askAudience': 'user', 'points': [p1]})
        chatroom.update_room(r)
        # sam answers the card (as /api/room/ask/answer does).
        ask = r['messages'][-1]['asks'][0]
        points.answer_ask(cls.po, CARD_ID, 0, {'option': 'CSV now, JSON Monday', 'comment': '', 'question': ASK},
                          now=at + 660)
        a_text, _ = points.take(room(), asks.answer_text(ask, 'CSV now, JSON Monday', ''), '',
                                f'ask:{CARD_ID}:0', now=at + 660)
        cls.write([cls.turn('user', a_text, at + 660),
                   cls.turn('user', "[report] completed from task 'JSON dates in one format' (#453, Sam): "
                                    "#453 completed: JSON dates in one format.", at + 1740)])
        thanks, _ = points.take(room(), 'Thanks, ship the CSV export.', '', 'send:thanks', now=at + 2400)
        cls.write([cls.turn('user', thanks, at + 2400)])
        points.sync(cls.po, force=True)

    @classmethod
    def turn(cls, role, text, ts):
        stamp = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(ts)) + '.%03dZ' % int(ts % 1 * 1000)
        msg = {'role': role, 'content': text if role == 'user' else [{'type': 'text', 'text': text}]}
        if role == 'assistant':
            msg['stop_reason'] = 'end_turn'
        return {'type': role, 'timestamp': stamp, 'sessionId': cls.sid, 'message': msg}

    @classmethod
    def write(cls, turns):
        with cls.transcript.open('a', encoding='utf-8') as f:
            f.write(''.join(json.dumps(x) + '\n' for x in turns))

    # The way in.
    def test_make_thread_shows_on_hover_beside_copy_link_and_reply_in_thread(self):
        g = self.got
        self.assertIn('inset', g['btnIdle'] or '', 'hidden until the balloon is hovered')
        self.assertEqual(g['btnHover']['clip'], 'none')
        self.assertEqual(g['btnHover']['text'], 'Make thread…')
        # Left to right on the page, as drawn.
        self.assertEqual(g['btnHover']['siblings'][-3:], ['Copy link', 'Reply in thread', 'Make thread…'])
        self.assertTrue(g['openHit'], 'nothing covers it')
        # On every balloon of the person's and the PO's (the card's balloon,
        # whose id is the card's, has Copy link alone, as for Reply in thread).
        said = [o for o in g['offered'] if ':' in o['mid']]
        self.assertEqual(len(said), 6, g['offered'])
        for o in said:
            self.assertEqual(o['btns'], ['Copy link', 'Reply in thread', 'Make thread…'], o)

    # The picker.
    def test_the_picker_shows_the_hubs_ticks_and_why(self):
        p = self.got['picker']
        self.assertTrue(p['open'])
        self.assertFalse(p['layer'], 'beside the chat on a computer')
        rows = p['rows']
        self.assertEqual(len(rows), 8, 'the card and the PO words before it: one row')
        ticked = [r for r in rows if r['checked']]
        self.assertEqual(len(ticked), len(TICKED))
        for r, start in zip(ticked, TICKED):
            self.assertTrue(r['text'].startswith(start) or start in r['text'], (r, start))
            self.assertTrue(r['on'], r)
        for start in LEFT:
            r = next(r for r in rows if r['text'].startswith(start))
            self.assertFalse(r['checked'] or r['on'], r)
            self.assertEqual(r['why'], '')
        whys = {r['text'][:12]: ('here' if r['here'] else r['why']) for r in ticked}
        self.assertEqual(list(whys.values()), ['P1', 'here', 'card', 'answer', '#453', 'same words'], whys)
        card = next(r for r in rows if r['text'].startswith('The JSON fix'))
        self.assertIn('Ask: ' + ASK, card['text'])
        self.assertEqual([r['who'] for r in rows], ['sam', 'PO', 'sam', 'PO', 'PO', 'sam', 'Report', 'sam'])
        self.assertEqual(p['note'], 'The hub ticked 6 of 8: the messages about P1, its answers, its card and #453. '
                                    'Tick or untick any.')
        self.assertTrue(p['earlier'].startswith('Show an hour earlier · from '), p['earlier'])
        self.assertEqual(p['title'], TITLE)
        self.assertEqual((p['go'], p['goDisabled']), ('Make thread · 6 messages', False))

    def test_a_tick_changes_the_count(self):
        g = self.got
        self.assertTrue(g['untickHit'])
        self.assertEqual(g['unticked']['go'], 'Make thread · 5 messages')
        self.assertFalse(next(r for r in g['unticked']['rows'] if r['text'].startswith('Thanks'))['on'])
        self.assertEqual(g['reticked']['go'], 'Make thread · 6 messages')
        self.assertEqual(g['tickedLeft']['go'], 'Make thread · 7 messages')
        self.assertEqual(g['untickedLeft']['go'], 'Make thread · 6 messages')

    def test_cancel_and_esc_close_without_making(self):
        g = self.got
        self.assertTrue(g['cancelHit'])
        for k in ('afterCancel', 'afterEsc'):
            self.assertFalse(g[k]['picker']['open'], k)
            self.assertEqual(g[k]['made'], {}, k)
            self.assertIsNone(g[k]['moved'], k)
        self.assertEqual(g['reopened']['focus'], 'mk-name', 'Esc is pressed in the picker')
        self.assertEqual(g['reopened']['go'], 'Make thread · 6 messages', 'the hub ticks again, not the last ticks')

    # Made.
    def test_make_moves_the_ticked_and_leaves_the_rest(self):
        g = self.got
        self.assertTrue(g['goHit'])
        self.assertTrue(g['madeFile'])
        (tid, rec), = g['made'].items()
        self.assertEqual(rec.get('n'), 6, rec)
        self.assertEqual(rec.get('cards'), [CARD_ID])
        m = g['moved']
        self.assertEqual(m['n'], 1, 'one quiet line')
        self.assertEqual(m['tid'], tid)
        self.assertEqual(m['title'], TITLE)
        self.assertEqual(m['text'], f'6 messages moved to thread {TITLE}Undo')
        self.assertTrue(m['undo'])
        self.assertFalse(g['pickerAfter']['open'])
        after = ' | '.join(g['after'])
        for start in LEFT:
            self.assertIn(start, after, 'not ticked: still in the main chat')
        for start in ('Re P1: CSV', 'The JSON fix', 'CSV now, JSON Monday', 'Thanks, ship'):
            self.assertNotIn(start, after)

    def test_the_title_opens_the_made_thread(self):
        g = self.got
        self.assertTrue(g['titleHit'])
        t = g['thread']
        self.assertEqual(t['title'], TITLE)
        self.assertRegex(t['made'], r'^Made from 6 messages of the main chat · \d\d:\d\d$')
        self.assertTrue(t['madeFirst'], 'at the top of the thread')
        msgs = ' | '.join(t['msgs'])
        for start in ('Can the export ship', 'Re P1: CSV', 'The JSON fix', 'CSV now, JSON Monday', 'Thanks, ship'):
            self.assertIn(start, msgs)
        for start in LEFT:
            self.assertNotIn(start, msgs)
        self.assertFalse(t['moved'])

    def test_undo_puts_them_back(self):
        g = self.got
        self.assertTrue(g['undoHit'])
        self.assertTrue(g['undoFile'])
        u = g['afterUndo']
        self.assertIsNone(u['moved'])
        self.assertEqual(u['made'], {})
        self.assertEqual(self.side.get('made'), {})
        self.assertEqual(len(u['bals']), len(g['before']), (u['bals'], g['before']))

    # Review 3.
    def test_a_reply_for_a_closed_picker_is_dropped(self):
        r = self.got['race']
        self.assertTrue(r['midB'])
        self.assertEqual(r['mid'], r['midB'])
        self.assertTrue(r['here'].startswith('Did the release notes'), r)

    def test_widening_keeps_a_ticked_row_the_list_no_longer_shows(self):
        g = self.got
        self.assertTrue(g['wideTickHit'] and g['wideHit'] and g['wideGoHit'])
        self.assertEqual(g['wideBefore']['go'], 'Make thread · 3 messages')
        texts = [r['text'] for r in g['wideAfter']['rows']]
        self.assertEqual(texts, ['An hour earlier', 'First listed', 'Picked here'])
        self.assertEqual(g['wideAfter']['go'], 'Make thread · 3 messages', 'the row out of the list still counts')
        self.assertEqual(g['wideAway'], '1 ticked message not listed now stays ticked: it goes into the thread too.')
        self.assertEqual(sorted(g['wideMade']['ids']), ['w:1', 'w:2', 'w:3'])

    def test_no_page_error(self):
        self.assertEqual(self.got['errors'], [])


if __name__ == '__main__':
    unittest.main()

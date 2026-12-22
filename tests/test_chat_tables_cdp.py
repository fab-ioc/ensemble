"""A Markdown table reads well on a phone (ED-477, P537).

The table of the screenshot the CEO sent, drawn by each page's own renderer and CSS:
the chat (session.html), the file view (fileview.html) and the dashboard
(index.html, its transcript text). At 390 px on an emulated phone every word stays
whole, short cells stay on one line, the table is wider than its box and scrolls
sideways inside it, the page itself does not, and the box is marked `more-r` (the
fade at the right edge); scrolled to the end it is `more-l`, in the middle both.
At 1440 px the table fits: no mark, and every cell on one line as before.

Set ENS_TABLES_SHOT to a folder to keep the 390 px chat as a PNG there.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import base64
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
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402

NODE = shutil.which('node')

TABLE = (
    "Where the entries stand:\n\n"
    "| Entry (E#) | Filled NY | Spread | Lots | Credit | Stop now | P&L paper-1 | P&L paper-3 |\n"
    "|---|---|---|---|---|---|---|---|\n"
    "| C1 (E2) | 10:02 | 7025/7045C | 4 | 0.20 | stop 2.25 on 7025C | +$32.50 | +$32.50 |\n"
    "| P1 (E1) | 10:03 | 6720/6650P | 7 | 0.40 | stop 2.00 + stop-limit 1.50/1.60, see `tests/test_chat_tables_cdp.py` | +$242.50 | +$242.50 |\n"
)

CDP_JS = chrome_profile.JS + r"""
const {spawn} = require('child_process');
const fs = require('fs');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function main() {
  const udd = chromeProfile(A);
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + udd,
    '--no-first-run', '--disable-gpu', '--hide-scrollbars', 'about:blank'], {stdio:['ignore','ignore','pipe']});
  const ws = await new Promise((res,rej) => { let buf=''; ch.stderr.on('data', d => {
    buf += d; const m=buf.match(/DevTools listening on (ws:\S+)/); if(m) res(m[1]);
  }); ch.on('exit', c => rej(new Error('chrome exited '+c))); setTimeout(() => rej(new Error('no CDP '+buf)), 20000); });
  const c = new WebSocket(ws), waits = new Map(); let seq=0;
  await new Promise((res,rej) => { c.onopen=res; c.onerror=rej; });
  c.onmessage = ev => { const m=JSON.parse(ev.data), w=waits.get(m.id); if(w) { waits.delete(m.id); m.error?w[1](Error(m.error.message)):w[0](m.result); } };
  const send=(method,params={},sessionId) => new Promise((res,rej) => { const id=++seq; waits.set(id,[res,rej]); c.send(JSON.stringify({id,method,params,sessionId})); });
  // What a table's box shows: run in the page, on the first .md-tbl.
  const MEASURE = `(async () => {
    const w = document.querySelector('.md-tbl');
    if (!w) return null;
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    // Lines: rects that overlap vertically are one line (code text in a smaller font sits lower).
    const lines = rects => { let n = 0, bottom = -Infinity;
      for (const x of rects.filter(x => x.width > 0).sort((a, b) => a.top - b.top)) {
        if (x.top >= bottom - 1) { n++; bottom = x.bottom; } else bottom = Math.max(bottom, x.bottom); }
      return n; };
    const broken = [], multi = [];
    let words = 0;
    for (const cell of w.querySelectorAll('th, td')) {
      const walk = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT), textRects = [];
      for (let n; (n = walk.nextNode());) {
        const all = document.createRange(); all.selectNodeContents(n); textRects.push(...all.getClientRects());
        for (const m of n.data.matchAll(/\\S+/g)) {
          const r = document.createRange(); r.setStart(n, m.index); r.setEnd(n, m.index + m[0].length);
          words++;
          if (lines([...r.getClientRects()]) > 1) broken.push(m[0]);
        }
      }
      // Text lines only: a range over the cell would add the .tw box, whose top is not the line's.
      if (lines(textRects) > 1) multi.push({ text: cell.textContent, nw: cell.classList.contains('nw') });
    }
    const se = document.scrollingElement;
    const out = { words, broken, multi, sw: w.scrollWidth, cw: w.clientWidth,
      cls: w.className, nw: w.querySelectorAll('.nw').length, tw: w.querySelectorAll('.tw').length,
      mask: getComputedStyle(w).webkitMaskImage || getComputedStyle(w).maskImage,
      pageSW: se.scrollWidth, pageW: innerWidth, coarse: matchMedia('(pointer: coarse)').matches };
    w.scrollLeft = w.scrollWidth;
    await new Promise(r => setTimeout(r, 120));
    out.atEnd = w.className;
    w.scrollLeft = Math.round((w.scrollWidth - w.clientWidth) / 2);
    await new Promise(r => setTimeout(r, 120));
    out.middle = w.className;
    w.scrollLeft = 0;
    await new Promise(r => setTimeout(r, 120));
    out.back = w.className;
    return out;
  })()`;
  const out = {};
  try {
    const open = async (w, h, phone) => {
      const {targetId} = await send('Target.createTarget', {url:'about:blank'});
      const {sessionId:s} = await send('Target.attachToTarget', {targetId, flatten:true});
      await send('Page.enable', {}, s);
      await send('Emulation.setDeviceMetricsOverride', {width:w, height:h, deviceScaleFactor: phone ? 2 : 1, mobile: phone}, s);
      await send('Emulation.setTouchEmulationEnabled', {enabled: phone, maxTouchPoints: 5}, s);
      if (phone) await send('Emulation.setEmitTouchEventsForMouse', {enabled: true, configuration: 'mobile'}, s);
      const ev = async expression => { const r = await send('Runtime.evaluate', {expression, awaitPromise:true, returnByValue:true}, s); if (r.exceptionDetails) throw Error(expression.slice(0,100)+' '+JSON.stringify(r.exceptionDetails).slice(0,600)); return r.result.value; };
      const until = async (ex, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (await ev(ex)) return; } catch (e) {} await sleep(150); } throw Error('timeout ' + ex); };
      return {s, ev, until, close: () => send('Target.closeTarget', {targetId})};
    };
    for (const [name, w, h, phone] of [['phone', 390, 844, true], ['desktop', 1440, 900, false]]) {
      // The chat.
      let p = await open(w, h, phone);
      await send('Page.navigate', {url: A.base + '/session?room=' + A.room}, p.s);
      await p.until(`!!document.querySelector('.md-tbl') && typeof MdTables === 'object'`);
      await sleep(400);
      out['chat-' + name] = await p.ev(MEASURE);
      if (phone && A.shot) {
        await p.ev(`(() => { const w = document.querySelector('.md-tbl'); w.scrollLeft = 0; w.scrollIntoView({block: 'center'}); return 0; })()`);
        await sleep(300);
        const shot = await send('Page.captureScreenshot', {format: 'png'}, p.s);
        fs.writeFileSync(A.shot, Buffer.from(shot.data, 'base64'));
      }
      await p.close();
      // The file view.
      p = await open(w, h, phone);
      await send('Page.navigate', {url: A.base + '/fileview?path=' + encodeURIComponent(A.md)}, p.s);
      await p.until(`!!document.querySelector('.md .md-tbl') && typeof MdTables === 'object'`);
      await sleep(400);
      out['file-' + name] = await p.ev(MEASURE);
      await p.close();
      // The dashboard: its renderer and its transcript text's CSS.
      p = await open(w, h, phone);
      await send('Page.navigate', {url: A.base + '/'}, p.s);
      await p.until(`typeof mdToHtml === 'function' && typeof MdTables === 'object' && document.readyState === 'complete'`);
      await p.ev(`(() => { const box = document.createElement('div');
        box.style.cssText = 'position:fixed;left:16px;right:16px;top:120px;z-index:9999;background:var(--surface)';
        box.innerHTML = '<div class="tx-text md">' + mdToHtml(${JSON.stringify(A.table)}) + '</div>';
        document.body.appendChild(box); return 0; })()`);
      await sleep(400);
      out['dash-' + name] = await p.ev(MEASURE);
      await p.close();
    }
    console.log(JSON.stringify(out));
  } finally { await send('Browser.close').catch(()=>{}); ch.kill(); }
}
main().catch(e=>{console.error(e.stack||String(e));process.exit(1)});
"""


@unittest.skipUnless(NODE and CHROME, 'needs Node and Chrome')
class ChatTables(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ens-chat-tables-', ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / 'state'; state.mkdir()
        cls.root = base / 'EnsembleProjects'; cls.root.mkdir()
        (base / 'transcripts').mkdir(); (base / 'cs').mkdir()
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
            mock.patch.object(dashboard.Handler, '_agent_peer', lambda h: ''),
            mock.patch.object(dashboard.Handler, 'log_message', lambda *a, **k: None),
            mock.patch.dict(os.environ, {'CODEX_HOME': str(base / 'codex')}),
        ]
        for p in cls.patches:
            p.start(); cls.addClassCleanup(p.stop)
        ok, proj, _ = dashboard.register_project('Trading'); assert ok, proj
        home = Path(proj.get('home') or proj['path'])
        # Two agents: a one-agent room draws its transcript, not room messages.
        room = chatroom.create_room('Entries', [{'identity': 'claude', 'agent': 'claude', 'cwd': str(home)},
                                                {'identity': 'claude-2', 'agent': 'claude', 'cwd': str(home)}])
        dashboard.assign_session_project(room['id'], proj['id'])
        chatroom.post_message(room['id'], 'claude', TABLE, to='user')
        md = home / 'entries.md'
        md.write_text('# Entries\n\n' + TABLE, encoding='utf-8')
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shot_dir = os.environ.get('ENS_TABLES_SHOT', '')
        args = {**chrome_profile.node_args(), 'tmp': cls.tmp.name,
                'base': f'http://127.0.0.1:{cls.server.server_address[1]}',
                'room': room['id'], 'md': str(md), 'table': TABLE,
                'shot': str(Path(shot_dir) / 'ED-477-live-390.png') if shot_dir else ''}
        script = base / 'chat_tables_cdp.js'; script.write_text(CDP_JS, encoding='utf-8')
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding='utf-8', timeout=180)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        print('\nchat tables CDP: ' + json.dumps({k: {x: v[x] for x in ('sw', 'cw', 'cls', 'pageSW', 'pageW', 'broken', 'multi')}
                                                  for k, v in cls.got.items() if v}, indent=1))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.tmp.cleanup()

    def pages(self, size):
        for page in ('chat', 'file', 'dash'):
            g = self.got.get(f'{page}-{size}')
            with self.subTest(page=page, size=size):
                self.assertTrue(g, f'{page}: no .md-tbl drawn')
                yield page, g

    def test_cells_keep_their_words_whole(self):
        for size in ('phone', 'desktop'):
            for page, g in self.pages(size):
                self.assertGreater(g['words'], 30, g)
                self.assertEqual(g['broken'], [], 'a word split over two lines')

    def test_short_cells_stay_on_one_line_and_long_text_wraps_in_a_box(self):
        for page, g in self.pages('phone'):
            self.assertEqual((g['nw'], g['tw']), (22, 2), g)
            self.assertEqual([m for m in g['multi'] if m['nw']], [], 'a short cell on two lines')

    def test_on_a_phone_the_table_scrolls_in_its_box_not_the_page(self):
        for page, g in self.pages('phone'):
            self.assertTrue(g['coarse'], 'the phone is emulated')
            self.assertGreater(g['sw'], g['cw'] + 40, g)
            self.assertLessEqual(g['pageSW'], g['pageW'], 'the page scrolls sideways')

    def test_the_fade_is_at_the_edge_with_more_to_see(self):
        for page, g in self.pages('phone'):
            self.assertEqual(g['cls'].split(), ['md-tbl', 'more-r'], g)
            self.assertIn('gradient', g['mask'], g)
            self.assertEqual(g['atEnd'].split(), ['md-tbl', 'more-l'], g)
            self.assertEqual(g['middle'].split(), ['md-tbl', 'more-l', 'more-r'], g)
            self.assertEqual(g['back'].split(), ['md-tbl', 'more-r'], g)

    def test_on_a_computer_the_table_fits_as_before(self):
        for page, g in self.pages('desktop'):
            self.assertEqual(g['broken'], [], g)
            self.assertLessEqual(g['pageSW'], g['pageW'], g)
            if page == 'file':
                # The file view's column is 820 px, narrower than this table with its whole
                # path in code: the box scrolls with the fade, as on a phone, and only the
                # long prose cell (.tw) wraps, at a space. Main wrapped five cells there and
                # broke paper-1 and paper-3 in two.
                self.assertGreater(g['sw'], g['cw'], g)
                self.assertEqual(g['cls'].split(), ['md-tbl', 'more-r'], g)
                self.assertFalse(any(m['nw'] for m in g['multi']), g)
                self.assertLessEqual(len(g['multi']), 1, g)
            else:
                self.assertLessEqual(g['sw'], g['cw'], g)
                self.assertEqual(g['cls'].split(), ['md-tbl'], g)
                self.assertIn(g['mask'], ('none', ''), g)
                self.assertEqual(g['multi'], [], f'{page}: a cell on two lines on a computer {g}')

if __name__ == '__main__':
    unittest.main()

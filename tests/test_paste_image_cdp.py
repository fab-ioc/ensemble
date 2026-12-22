"""A pasted image attaches as on the hub machine (#454), in a real browser:
in a PO chat at 1728x1117 and on a phone at 390x844, the chat box takes a
PNG typed image/png (Mac Safari's screenshot), an untyped PNG, a TIFF (stored
as a file where the browser cannot draw it again), a picture sent only as
HTML, and a paste that says it holds an image but hands none over (the
clipboard is read instead); text pastes as ever. Send delivers an "[image]
<path>.png" line for each picture."""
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
import feedback  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402

NODE = shutil.which('node')
CDP_JS = chrome_profile.JS + r"""
const {spawn} = require('child_process');
const A = JSON.parse(process.argv[2]);
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function main() {
  const ch = spawn(A.chrome, ['--headless=new', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0',
    '--user-data-dir=' + chromeProfile(A), '--no-first-run', '--disable-gpu', 'about:blank'],
    {stdio:['ignore','ignore','pipe']});
  const ws = await new Promise((resolve,reject) => { let buf=''; ch.stderr.on('data', d => {
    buf += d; const m=buf.match(/DevTools listening on (ws:\S+)/); if(m) resolve(m[1]);
  }); ch.on('exit', c => reject(Error('chrome exited '+c))); setTimeout(() => reject(Error('no CDP '+buf)), 20000); });
  const c = new WebSocket(ws), waits = new Map(), chooser = []; let seq=0;
  await new Promise((resolve,reject) => { c.onopen=resolve; c.onerror=reject; });
  c.onmessage = ev => { const m=JSON.parse(ev.data);
    if (m.method === 'Page.fileChooserOpened') { chooser.push(m.params); return; }
    const w=waits.get(m.id); if(w) { waits.delete(m.id); m.error?w[1](Error(m.error.message)):w[0](m.result); } };
  const send=(method,params={},sessionId) => new Promise((resolve,reject) => { const id=++seq; waits.set(id,[resolve,reject]); c.send(JSON.stringify({id,method,params,sessionId})); });
  const {targetId}=await send('Target.createTarget',{url:'about:blank'});
  const {sessionId:s}=await send('Target.attachToTarget',{targetId,flatten:true});
  await send('Page.enable',{},s);
  await send('Page.setInterceptFileChooserDialog',{enabled:true},s);
  const ev=async expression => { const r=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true,userGesture:true},s);
    if(r.exceptionDetails) throw Error(expression.slice(0,120)+' '+JSON.stringify(r.exceptionDetails)); return r.result.value; };
  const until=async (expression,label) => { for(let i=0;i<120;i++){try{if(await ev(expression))return;}catch(e){} await sleep(150);} throw Error('timeout '+label); };
  const snap = async name => { if (!A.shots) return; const r=await send('Page.captureScreenshot',{format:'png'},s);
    require('fs').writeFileSync(A.shots+'/'+name+'.png',Buffer.from(r.data,'base64')); };
  // A 1x1 PNG, a little-endian TIFF header, and an HTML paste of the PNG.
  const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==';
  const bin = `Uint8Array.from(atob('${PNG}'), c => c.charCodeAt(0))`;
  const paste = dtSrc => ev(`(()=>{const dt=${dtSrc};const e=new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true});
    document.getElementById('input').dispatchEvent(e);return e.defaultPrevented})()`);
  const chips = `ATT.list.map(x => ({image: !!x.image, state: x.state, ext: (x.name.match(/\\.[a-z]+$/)||[''])[0]}))`;
  const out = {};
  try {
    for (const [w, h] of [[1728, 1117], [390, 844]]) {
      const tag = w + 'x' + h, phone = w < 720, r = out[tag] = {};
      await send('Emulation.setDeviceMetricsOverride',{width:w,height:h,deviceScaleFactor:1,mobile:phone},s);
      await send('Emulation.setTouchEmulationEnabled',phone?{enabled:true,maxTouchPoints:5}:{enabled:false},s);
      await send('Page.navigate',{url:A.base+'/session?id='+A.po},s);
      await until(`typeof ATT!=='undefined' && !!document.getElementById('input') && document.getElementById('send')`,'page ' + tag);
      await sleep(400);
      r.prevented = [];
      // typed PNG (what Mac Safari gives for a screenshot), untyped PNG, a TIFF typed image/tiff
      r.prevented.push(await paste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));return d})()`));
      r.prevented.push(await paste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image',{type:''}));return d})()`));
      r.prevented.push(await paste(`(()=>{const d=new DataTransfer();d.items.add(new File([new Uint8Array([73,73,42,0,8,0,0,0])],'image.tiff',{type:'image/tiff'}));return d})()`));
      // a picture sent as HTML only
      r.prevented.push(await paste(`(()=>{const d=new DataTransfer();d.setData('text/html','<img src="data:image/png;base64,${PNG}">');return d})()`));
      await until(`ATT.list.length===4 && !ATT.busy()`, 'pastes ' + tag);
      // a paste that says image and hands none over: the clipboard is read
      await ev(`navigator.clipboard.read = async () => [{types:['image/png'], getType: async () => new Blob([${bin}],{type:'image/png'})}], 0`);
      r.prevented.push(await ev(`(()=>{const dt={types:['image/png'],items:[],files:[],getData:()=>''};const e=new ClipboardEvent('paste',{bubbles:true,cancelable:true});
        Object.defineProperty(e,'clipboardData',{value:dt});document.getElementById('input').dispatchEvent(e);return e.defaultPrevented})()`));
      await until(`ATT.list.length===5 && !ATT.busy()`, 'clipboard ' + tag);
      // text pastes as ever
      r.textPrevented = await paste(`(()=>{const d=new DataTransfer();d.setData('text/plain','hello');return d})()`);
      r.chips = await ev(chips);
      r.thumbs = await ev(`document.querySelectorAll('#att-chips .att-chip img').length`);
      await snap('paste-' + tag);
      await ev(`(()=>{const i=document.getElementById('input');i.value='pasted ${tag}';i.dispatchEvent(new Event('input',{bubbles:true}));document.getElementById('send').click();return 0})()`);
      await until(`!document.getElementById('input').value && !ATT.list.length`, 'sent ' + tag);
      // ---- more shapes: a JPEG, a HEIC this browser cannot draw (it goes as it came),
      // files only (no items), and a picture with words (spreadsheet cells: the words paste)
      r.more = [];
      r.more.push(await paste(`(()=>{const d=new DataTransfer();const c=document.createElement('canvas');c.width=c.height=2;
        const u=c.toDataURL('image/jpeg');d.items.add(new File([Uint8Array.from(atob(u.split(',')[1]),x=>x.charCodeAt(0))],'image.jpeg',{type:'image/jpeg'}));return d})()`));
      r.more.push(await paste(`(()=>{const d=new DataTransfer();d.items.add(new File([new Uint8Array([0,0,0,24,102,116,121,112,104,101,105,99,0,0,0,0])],'IMG_1.HEIC',{type:'image/heic'}));return d})()`));
      r.more.push(await ev(`(()=>{const dt={types:['Files'],items:[],files:[new File([${bin}],'image.png',{type:'image/png'})],getData:()=>''};
        const e=new ClipboardEvent('paste',{bubbles:true,cancelable:true});Object.defineProperty(e,'clipboardData',{value:dt});
        document.getElementById('input').dispatchEvent(e);return e.defaultPrevented})()`));
      r.more.push(await paste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));d.setData('text/plain','a\\tb\\n1\\t2');return d})()`));
      // the plain text only the file's name, the caption only in the HTML: the page puts the caption in (review 3)
      r.more.push(await paste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));d.setData('text/plain','image.png');d.setData('text/html','<p>A caption</p><img src="x.png">');return d})()`));
      r.moreText = await ev(`document.getElementById('input').value`);
      await ev(`(()=>{const i=document.getElementById('input');i.value='';i.dispatchEvent(new Event('input',{bubbles:true}));return 0})()`);
      await until(`ATT.list.length===5 && !ATT.busy()`, 'more ' + tag);
      r.moreChips = await ev(chips);
      await ev(`ATT.list.map(x=>x.id).forEach(id=>ATT.remove(id)),0`);
      // ---- a point's box and a comment popup take the same paste
      await ev(`edAddAt(0, ''),0`);
      await until(`ED.points.length===1 && !!document.querySelector('#ed-points textarea.ed-text')`, 'point ' + tag);
      r.point = await ev(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image',{type:''}));
        const e=new ClipboardEvent('paste',{clipboardData:d,bubbles:true,cancelable:true});document.querySelector('#ed-points textarea.ed-text').dispatchEvent(e);return e.defaultPrevented})()`);
      await until(`edBox(ED.points[0]).list.length===1 && !edBox(ED.points[0]).busy()`, 'point upload ' + tag);
      r.pointChip = await ev(`edBox(ED.points[0]).list.map(x=>({image:!!x.image,state:x.state,ext:(x.name.match(/\\.[a-z]+$/)||[''])[0]}))`);
      await ev(`document.querySelector('#ed-points [data-ed="x"]').click(),0`);
      await until(`ED.points.length===0`, 'point removed ' + tag);
      await ev(`openComposer({quote:'a passage'}),0`);
      await until(`!!document.querySelector('.cmt-composer textarea')`, 'popup ' + tag);
      r.popup = await ev(`(()=>{const d=new DataTransfer();d.setData('text/html','<img src="data:image/png;base64,${PNG}">');
        const e=new ClipboardEvent('paste',{clipboardData:d,bubbles:true,cancelable:true});document.querySelector('.cmt-composer textarea').dispatchEvent(e);return e.defaultPrevented})()`);
      await until(`document.querySelectorAll('.cmt-composer .att-chip').length===1 && !document.querySelector('.cmt-composer .att-chip.up')`, 'popup upload ' + tag);
      r.popupChips = await ev(`document.querySelectorAll('.cmt-composer .att-chip img').length`);
      await ev(`document.querySelector('.cmt-composer .cmt-cancel').click(),0`);
      if (!phone) continue;
      // ---- the phone's + menu: Paste an image reads the clipboard (#454, P503)
      await ev(`document.querySelector('.phone-compose-tools').open = true, 0`);
      await sleep(200);
      r.menu = await ev(`[...document.querySelectorAll('.phone-tools-menu button')].filter(b => b.getClientRects().length).map(b => b.textContent)`);
      r.menuHeight = await ev(`document.querySelector('[data-phone-action="paste-image"]').getBoundingClientRect().height`);
      await snap('plus-menu-' + tag);
      await ev(`navigator.clipboard.read = async () => [{types:['text/plain'], getType: async () => new Blob(['x'])}, {types:['image/png'], getType: async () => new Blob([${bin}],{type:'image/png'})}], 0`);
      await ev(`document.querySelector('[data-phone-action="paste-image"]').click(), 0`);
      await until(`ATT.list.length===1 && !ATT.busy()`, 'menu paste ' + tag);
      r.menuChips = await ev(chips);
      r.menuClosed = await ev(`!document.querySelector('.phone-compose-tools').open`);
      await snap('plus-menu-pasted-' + tag);
      await ev(`ATT.list.map(x=>x.id).forEach(id=>ATT.remove(id)),0`);
      // nothing to paste, and a refused read: said under the box
      await ev(`navigator.clipboard.read = async () => [{types:['text/plain'], getType: async () => new Blob(['x'])}], 0`);
      await ev(`document.querySelector('.phone-compose-tools').open = true; document.querySelector('[data-phone-action="paste-image"]').click(), 0`);
      await until(`/No picture on the clipboard/.test(document.getElementById('hint').textContent)`, 'menu empty ' + tag);
      await ev(`navigator.clipboard.read = async () => { throw new DOMException('no', 'NotAllowedError') }, 0`);
      await ev(`document.querySelector('.phone-compose-tools').open = true; document.querySelector('[data-phone-action="paste-image"]').click(), 0`);
      await until(`/not allowed/.test(document.getElementById('hint').textContent)`, 'menu refused ' + tag);
      r.menuHint = await ev(`document.getElementById('hint').textContent`);
      r.menuNone = await ev(`ATT.list.length`);
      // a browser that cannot read the clipboard is not offered the item
      const {identifier} = await send('Page.addScriptToEvaluateOnNewDocument', {source: `Object.defineProperty(Navigator.prototype,'clipboard',{configurable:true,get:()=>undefined})`}, s);
      await send('Page.navigate',{url:A.base+'/session?id='+A.po},s);
      await until(`typeof ATT!=='undefined' && !!document.getElementById('send')`,'page again ' + tag);
      r.noRead = await ev(`document.querySelector('[data-phone-action="paste-image"]').hidden`);
      await send('Page.removeScriptToEvaluateOnNewDocument', {identifier}, s);
    }
    // ---- the feedback form (the hub's page, on a phone)
    {
      const r = out.feedback = {};
      await send('Page.navigate',{url:A.base+'/'},s);
      await until(`typeof feedbackOpen!=='undefined' && !!document.getElementById('me-btn')`, 'hub page');
      await sleep(400);
      await ev(`document.getElementById('me-btn').click(); document.querySelector('[data-me="feedback"]').click(); 0`);
      await until(`document.getElementById('feedback-dialog').open`, 'feedback open');
      const fpaste = dtSrc => ev(`(()=>{const dt=${dtSrc};const e=new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true});
        document.getElementById('feedback-description').dispatchEvent(e);return e.defaultPrevented})()`);
      const figs = `document.querySelectorAll('#feedback-images figure').length`;
      r.prevented = [];
      r.prevented.push(await fpaste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image',{type:''}));return d})()`));
      r.prevented.push(await fpaste(`(()=>{const d=new DataTransfer();d.setData('text/html','<img src="data:image/png;base64,${PNG}">');return d})()`));
      r.prevented.push(await fpaste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));d.setData('text/plain','cells');return d})()`));
      r.prevented.push(await fpaste(`(()=>{const d=new DataTransfer();d.setData('text/html','<p>A caption</p><img src="data:image/png;base64,${PNG}">');return d})()`));
      // A picture file beside a captioned HTML: kept, and the page puts the caption in. A type naming an image beside a caption: the caption pastes, no clipboard read.
      r.prevented.push(await fpaste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));d.setData('text/html','<p>A caption</p><img src="x.png">');return d})()`));
      await ev(`window._reads=0; window._read=navigator.clipboard&&navigator.clipboard.read; Object.defineProperty(navigator,'clipboard',{configurable:true,value:{read:async()=>{_reads++;return []}}}); 0`);
      r.prevented.push(await fpaste(`(()=>{const d=new DataTransfer();d.setData('image/png','x');d.setData('text/html','<p>A caption</p><img src="x.png">');return d})()`));
      r.reads = await ev(`_reads`);
      r.caption = await ev(`document.getElementById('feedback-description').value`);
      await until(`${figs}===4`, 'feedback pictures');
      r.names = await ev(`[...document.querySelectorAll('#feedback-images a[download]')].map(a=>a.getAttribute('download'))`);
      // Clear while a picture is still being got ready: it never comes back.
      await ev(`window._prep = attPrepare; attPrepare = f => new Promise(ok => setTimeout(() => ok(f), 400)); 0`);
      await fpaste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));return d})()`);
      await ev(`document.getElementById('feedback-clear').click(); 0`);
      await sleep(800);
      r.afterClear = await ev(figs);
      // Two quick pastes, the first the slower: Preview waits for both.
      await ev(`document.getElementById('feedback-title').value='Two pictures'; document.getElementById('feedback-description').value='Two pictures pasted'; document.getElementById('feedback-title').dispatchEvent(new Event('input',{bubbles:true}));
        let n = 0; attPrepare = f => new Promise(ok => setTimeout(() => ok(f), n++ ? 100 : 700)); 0`);
      await fpaste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));return d})()`);
      await fpaste(`(()=>{const d=new DataTransfer();d.items.add(new File([${bin}],'image.png',{type:'image/png'}));return d})()`);
      await ev(`document.getElementById('feedback-form').requestSubmit(); 0`);
      await until(`!document.getElementById('feedback-preview').hidden`, 'feedback preview').catch(async e => { throw Error(e.message + ' :: ' + await ev(`document.getElementById('feedback-status').textContent + ' | ' + ${figs}`)); });
      r.preview = await ev(`({figures:${figs}, previewed:!document.getElementById('feedback-preview').hidden})`);
      await ev(`attPrepare = window._prep; 0`);
    }
    console.log(JSON.stringify(out));
  } finally { c.close(); ch.kill(); }
}
main().catch(e=>{console.error(e.stack||String(e));process.exit(1)});
"""


@unittest.skipUnless(NODE and CHROME, 'needs Node and Chrome')
class PasteImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ens-paste-image-', ignore_cleanup_errors=True)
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
            # A Preview never reaches the real feedback relay.
            mock.patch.object(feedback.urllib.request, 'build_opener', side_effect=feedback.urllib.error.URLError('test: no network')),
            mock.patch.object(feedback, 'output', return_value=''),
        ]
        for p in cls.patches:
            p.start(); cls.addClassCleanup(p.stop)
        ok, proj, _ = dashboard.register_project('Motors'); assert ok, proj
        home = Path(proj.get('home') or proj['path'])
        sid = 'attach-po'
        po = chatroom.create_room('PO talk', [{'identity': 'claude', 'agent': 'claude', 'role': 'Product owner', 'sessionId': sid, 'cwd': str(home)}])
        room = chatroom.get_room(po['id'], public=False); room['mode'] = 'solo'; chatroom.update_room(room)
        dashboard.assign_session_project(po['id'], proj['id'])
        dashboard.set_project_po(proj['id'], po['id']); cls.po = po['id']
        transcript = base / 'transcripts' / 'C--attach'; transcript.mkdir()
        stamp = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - 600)) + '.000Z'
        first = [{'type': 'user', 'timestamp': stamp, 'sessionId': sid, 'message': {'role': 'user', 'content': 'Hello.'}},
                 {'type': 'assistant', 'timestamp': stamp, 'sessionId': sid,
                  'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Hi.'}], 'stop_reason': 'end_turn'}}]
        path = transcript / f'{sid}.jsonl'
        path.write_text(''.join(json.dumps(x) + '\n' for x in first), encoding='utf-8')
        cls.sent = []
        lock = threading.Lock()

        def resume(h, room, text='', to='', key='', quiet=False, **kwargs):
            dashboard._typed_sends(room['id'], [{'key': key, 'text': text}])
            cls.sent.append(text)
            item = {'type': 'user', 'timestamp': time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime()) + '.000Z',
                    'sessionId': sid, 'message': {'role': 'user', 'content': text}}
            with lock, path.open('a', encoding='utf-8') as out:
                out.write(json.dumps(item) + '\n')
            return {'delivered': 1}
        patch = mock.patch.object(dashboard.Handler, '_resume_room', resume)
        patch.start(); cls.addClassCleanup(patch.stop)
        pick = base / 'pick'; pick.mkdir()
        (pick / 'Picked plan.pdf').write_bytes(b'%PDF-1.7\n' + b'y' * 5000)
        (pick / 'picked.csv').write_bytes(b'x,y\n3,4\n')
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        cls.server.daemon_threads = True; cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        args = {**chrome_profile.node_args(), 'tmp': cls.tmp.name,
                'base': f'http://127.0.0.1:{cls.server.server_address[1]}', 'po': cls.po,
                'pdf': str(pick / 'Picked plan.pdf'), 'csv': str(pick / 'picked.csv'),
                'shots': os.environ.get('PASTE_SCREENSHOT_DIR', '')}
        script = base / 'paste_image_cdp.js'; script.write_text(CDP_JS, encoding='utf-8')
        result = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding='utf-8', timeout=180)
        assert result.returncode == 0, result.stderr[-5000:]
        cls.got = json.loads(result.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close(); cls.tmp.cleanup()

    def test_pictures_attach(self):
        for tag in ('1728x1117', '390x844'):
            with self.subTest(tag=tag):
                r = self.got[tag]
                self.assertEqual(r['prevented'], [True] * 5)
                self.assertFalse(r['textPrevented'])
                kinds = [(c['image'], c['state'], c['ext']) for c in r['chips']]
                # The TIFF cannot be drawn by headless Chrome: it goes as it came (Safari draws it as a PNG).
                self.assertEqual(kinds, [(True, 'ok', '.png'), (True, 'ok', '.png'), (False, 'ok', ''),
                                         (True, 'ok', '.png'), (True, 'ok', '.png')])
                self.assertEqual(r['thumbs'], 4)
                self.assertEqual(r['more'], [True, True, True, False, True])
                self.assertEqual(r['moreText'], 'A caption')
                self.assertEqual([(c['image'], c['state'], c['ext']) for c in r['moreChips']],
                                 [(True, 'ok', '.jpg'), (False, 'ok', ''), (True, 'ok', '.png'), (True, 'ok', '.png'), (True, 'ok', '.png')])
                # (the HEIC: Chrome cannot draw it, so it is stored as it came, a plain file; Safari draws it as a JPEG)
                self.assertTrue(r['point'])
                self.assertEqual(r['pointChip'], [{'image': True, 'state': 'ok', 'ext': '.png'}])
                self.assertTrue(r['popup'])
                self.assertEqual(r['popupChips'], 1)
        # the phone's + menu: Paste an image after Attach a file, as drawn; it attaches the clipboard's picture
        r = self.got['390x844']
        self.assertEqual(r['menu'][:3], ['Attach a file', 'Paste an image', 'Add an ask'])
        self.assertGreaterEqual(r['menuHeight'], 44)
        self.assertEqual(r['menuChips'], [{'image': True, 'state': 'ok', 'ext': '.png'}])
        self.assertTrue(r['menuClosed'])
        self.assertIn('not allowed', r['menuHint'])
        self.assertEqual(r['menuNone'], 0)
        self.assertTrue(r['noRead'])
        sent = [t for t in self.sent if t.startswith('pasted ')]
        self.assertEqual(len(sent), 2, self.sent)
        for t in sent:
            images = [l for l in t.split('\n') if l.startswith('[image] ')]
            self.assertEqual(len(images), 4, t)
            for l in images:
                p = Path(l[len('[image] '):])
                self.assertTrue(p.is_file() and p.suffix == '.png', l)
                self.assertEqual(p.read_bytes()[:4], b'\x89PNG')

    def test_the_feedback_form(self):
        r = self.got['feedback']
        # An untyped PNG, an HTML picture, a picture with cells (the words paste), a picture with a caption (left to the browser),
        # a picture file beside a caption (kept, the page puts the caption in), a type naming an image beside a caption (no clipboard read).
        self.assertEqual(r['prevented'], [True, True, False, False, True, False])
        self.assertIn('A caption', r['caption'])
        self.assertEqual(r['reads'], 0)
        self.assertEqual(len(r['names']), 4)
        self.assertTrue(all(n.endswith('.png') for n in r['names']), r['names'])
        self.assertEqual(r['afterClear'], 0)
        self.assertEqual(r['preview'], {'figures': 2, 'previewed': True})


if __name__ == '__main__':
    unittest.main()

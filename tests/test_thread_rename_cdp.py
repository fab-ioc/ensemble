"""Rename a thread from the left panel's thread list (#472, GitHub issue 88,
as drawn in Documents/ED-472-thread-rename/). In headless Chrome over CDP, on
the hub of tests/test_left_panel_threads_cdp.py (Motors: a PO chat with seven
threads), the same hub as tests/test_thread_delete_cdp.py.

Checked:

* the row's ⋯ menu has Rename thread… (F2) just above Delete thread…, not red;
* Rename thread… turns the row's name into a field in the row: its name in it,
  selected, the automatic title as placeholder, 80 characters at most, the row
  still 24px, its ⋯ out of the way;
* Enter saves through /api/room/thread/name (the chat's one rename): the row
  shows the new name at once and has the focus back, the hub keeps it, a new
  read of the list keeps it, and the thread shown in the chat (its header and
  thread ▾) reads it;
* Esc leaves the name as it was and posts nothing;
* F2 on a focused row opens the field; an empty name brings the automatic
  title back (the hub stores no name);
* leaving the field (a click elsewhere) saves, as the chat's pencil does;
* a rename the hub refuses puts the old name back and says why;
* the page threw nothing.

ENSEMBLE_SHOTS=<dir> also writes the panel in each state (the built screenshot
next to the drawing).
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import unittest

from tests import test_left_panel_threads_cdp as ldt

_JS = ldt.CDP_JS
STEPS = _JS[:_JS.index('  const out={};')] + r"""
  const out={};
  // The left panel alone, for the built screenshot.
  const panel = async name => { if (!A.shots) return;
    const r = await ev(`(() => { const e=document.getElementById('ld-projs').closest('.dk-panel') || document.getElementById('ld-projs');
      const b=e.getBoundingClientRect(); return {x:b.left, y:b.top, width:b.width, height:Math.min(b.height, 420)}; })()`);
    const g = await send('Page.captureScreenshot',{format:'png', clip:{...r, scale:1}},s);
    fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(g.data, 'base64')); };
  const type = text => send('Input.insertText',{text},s);
  try {
    await size(1728,1117);
    await send('Page.addScriptToEvaluateOnNewDocument',{source:'window.ensBootOpen = false;'},s);
    await send('Page.navigate',{url:A.base+'/'},s);
    await until(`window.ensBooted === true && typeof PROJECTS !== 'undefined' && !!PROJECTS && PROJECTS.projects.length > 1`, 'boot');
    await until(`!!LD.dock && !!document.querySelector('#ld-projs .ldp-row[data-ldp-proj=${P}]')`, 'left panel');
    await ev(`fetch('/api/room/channel?id=${A.po}&threads=1&n=1&lite=1').then(r => r.status)`);
    await until(`projectById(${P}).threads && (refreshProjects ? (refreshProjects(), true) : true) && projectById(${P}).threads.n === 7`, 'hub summary', 200);
    let p = await at(`#ld-projs .ldp-row[data-ldp-proj=${P}]`);
    await click(p.x, p.y);
    await until(`PD.pid === ${P}`, 'picked');
    await ev(`ldtSetOpen(${P}, true); 0`);
    await until(`document.querySelectorAll('${GROUP} > .ldp-tline').length === 5`, 'unfolded');
    await sleep(300);
    const L = tid => `${GROUP} > [data-ldp-tkey="t:${tid}"]`;
    const keys = await ev(`[...document.querySelectorAll('${GROUP} > .ldp-tline')].map(e => e.dataset.ldpTkey.slice(2))`);
    const [k1, k2, k3] = keys;
    out.keys = keys;
    // What the page posts to the rename.
    await ev(`(() => { window.__names = []; const f0 = window.fetch; window.fetch = function (u, o) {
      if (String(u).includes('/api/room/thread/name')) window.__names.push(JSON.parse(o.body)); return f0.apply(this, arguments); }; return 0; })()`);
    const NAME = tid => `ldtBtn(document.querySelector('${L(tid)}')).querySelector('.ldp-name').textContent`;
    const HUB = tid => `fetch('/api/room/channel?id=${A.po}&threads=1&n=1&lite=1').then(r => r.json()).then(d => { const t=(d.threadList || []).find(x => x.id === ${JSON.stringify(tid)}); return {title: t.title, named: !!t.named, auto: t.autoTitle}; })`;
    const FOCUS = `(() => { const a=document.activeElement; return a.classList.contains('ldp-tname') ? 'field' : ((a.closest('.ldp-tline') || a).dataset.ldpTkey || a.tagName); })()`;
    const FIELD = tid => `(() => { const l=document.querySelector('${L(tid)}'), i=l.querySelector('input.ldp-tname'); if (!i) return null;
      const row=ldtBtn(l), m=l.querySelector('.ldp-tmenu'), cs=getComputedStyle(i);
      return {value: i.value, start: i.selectionStart, end: i.selectionEnd, placeholder: i.placeholder, max: i.maxLength, focus: document.activeElement === i,
        lineH: Math.round(l.getBoundingClientRect().height), fieldH: Math.round(i.getBoundingClientRect().height),
        rowShown: row.getClientRects().length > 0, dotsShown: m.getClientRects().length > 0, label: i.getAttribute('aria-label'),
        border: cs.borderTopColor, ring: cs.boxShadow}; })()`;
    out.rowH = await ev(`Math.round(document.querySelector('${L(k2)}').getBoundingClientRect().height)`);
    // (a) The menu: Rename thread… above Delete thread….
    p = await at(L(k2));
    await mouse('mouseMoved', p.x - 60, p.y); await sleep(150);
    p = await at(`${L(k2)} .ldp-tmenu`);
    await click(p.x, p.y);
    await until(`!!LDP_MENU`, 'menu');
    out.menu = await ev(`(() => { const it=[...LDP_MENU.el.querySelectorAll('[role=menuitem]')];
      return {items: it.map(b => b.textContent), danger: it.map(b => b.classList.contains('danger')), keys: it.map(b => b.getAttribute('aria-keyshortcuts') || ''),
        after: LDP_MENU.el.querySelector('[data-act=rename]').previousElementSibling.className}; })()`);
    await ev(`LDP_MENU.el.querySelector('[data-act=rename]').classList.add('hov'); LDP_MENU.el.querySelector('[data-act=rename]').style.background = 'var(--hover)'; 0`);
    await panel('a-menu');
    await shot('ren-menu');
    // The thread shown in the chat first: the rename reaches it.
    await ev(`ldpMenuClose(); 0`);
    p = await at(L(k2)); await click(p.x - 60, p.y);
    await until(`ldtShown(${P}).has(${JSON.stringify(k2)})`, 'shown');
    await sleep(600);
    out.title2 = await ev(`ldtThread(${P}, ${JSON.stringify(k2)}).title`);
    out.hub2 = await ev(HUB(k2));
    p = await at(`${L(k2)} .ldp-tmenu`);
    await mouse('mouseMoved', p.x - 60, p.y); await sleep(100);
    await click(p.x, p.y);
    await until(`!!LDP_MENU`, 'menu again');
    p = await at('.dcm [data-act=rename]'); await click(p.x, p.y);
    await until(`!!document.querySelector('${L(k2)} input.ldp-tname')`, 'field');
    await sleep(100);
    out.field = await ev(FIELD(k2));
    await mouse('mouseMoved', 5, 1000);
    await panel('b-renaming');
    await shot('ren-field');
    // Enter saves: the row at once, the focus back on it, the hub and a new read keep it.
    await ev(`document.querySelector('${L(k2)} input.ldp-tname').select(); 0`);
    await type('Login rework, later');
    await key('Enter', 'Enter', 13);
    out.saved = await ev(`({name: ${NAME(k2)}, field: !!document.querySelector('${L(k2)} input.ldp-tname'), focus: ${FOCUS}})`);
    await until(`window.__names.length === 1`, 'posted');
    await sleep(400);
    out.posted = await ev(`window.__names[0]`);
    out.hubSaved = await ev(HUB(k2));
    await ev(`(async () => { LDT.data.get(${P}).at = 0; LDT.busy.delete(${P}); await ldtFetch(${P}); ldtPaintAll(); return 0; })()`);
    out.reread = await ev(NAME(k2));
    const THR = `(() => { const f=document.querySelector('iframe.po-thread'); const d=f && f.contentDocument;
      return {head: d ? (d.getElementById('title') || {}).textContent || '' : null, bar: (document.getElementById('thr-switch-name') || {}).textContent || ''}; })()`;
    await until(`${THR}.head === 'Login rework, later'`, 'the chat reads it', 80).catch(() => {});
    await sleep(2500);
    out.chat = await ev(THR);
    await panel('d-saved');
    // Esc leaves the name as it was and posts nothing (F2 on a focused row).
    out.title3 = await ev(`ldtThread(${P}, ${JSON.stringify(k3)}).title`);
    await ev(`ldtBtn(document.querySelector('${L(k3)}')).focus(); 0`);
    await key('F2', 'F2', 113);
    await until(`!!document.querySelector('${L(k3)} input.ldp-tname')`, 'F2 field');
    out.f2 = await ev(FIELD(k3));
    await type('Not this');
    await key('Escape', 'Escape', 27);
    await sleep(300);
    out.esc = await ev(`({name: ${NAME(k3)}, field: !!document.querySelector('${L(k3)} input.ldp-tname'), focus: ${FOCUS}, posts: window.__names.length,
      shown: [...ldtShown(${P})]})`);
    // An empty name: the automatic title as placeholder, and back once saved.
    await ev(`ldtBtn(document.querySelector('${L(k2)}')).focus(); 0`);
    await key('F2', 'F2', 113);
    await until(`!!document.querySelector('${L(k2)} input.ldp-tname')`, 'field for empty');
    await key('Backspace', 'Backspace', 8);
    out.empty = await ev(FIELD(k2));
    await panel('c-empty');
    await key('Enter', 'Enter', 13);
    await until(`window.__names.length === 2`, 'posted empty');
    await sleep(400);
    out.emptied = await ev(`({name: ${NAME(k2)}, posted: window.__names[1], focus: ${FOCUS}})`);
    out.hubEmptied = await ev(HUB(k2));
    // Leaving the field saves.
    await ev(`ldtBtn(document.querySelector('${L(k3)}')).focus(); 0`);
    await key('F2', 'F2', 113);
    await until(`!!document.querySelector('${L(k3)} input.ldp-tname')`, 'field for blur');
    await type('Blurred name');
    // A full repaint of the panel while the field is open: it stays, focused, with its text, and nothing is posted.
    await ev(`(() => { LDP.sig = ''; ldpPaint(); ldtPaintAll(); return 0; })()`);
    await sleep(300);
    out.repainted = await ev(`(() => { const i = document.querySelector('${L(k3)} input.ldp-tname');
      return {field: !!i, focused: !!i && document.activeElement === i, value: i ? i.value : null, posts: window.__names.length}; })()`);
    p = await at('#ld-projs .ldp-title') || await at('#ld-projs');
    await click(p.x, p.y);
    await until(`window.__names.length === 3`, 'posted on blur').catch(() => {});
    await sleep(400);
    out.blurred = await ev(`({name: ${NAME(k3)}, field: !!document.querySelector('${L(k3)} input.ldp-tname'), posts: window.__names.length})`);
    out.hubBlurred = await ev(HUB(k3));
    // The hub refuses: the old name comes back and a toast says why.
    await ev(`(() => { const f1 = window.fetch; window.fetch = function (u, o) {
      if (String(u).includes('/api/room/thread/name')) return Promise.resolve(new Response(JSON.stringify({error: 'not_saved', message: 'disk full'}), {status: 400, headers: {'Content-Type': 'application/json'}}));
      return f1.apply(this, arguments); }; return 0; })()`);
    await ev(`ldtBtn(document.querySelector('${L(k3)}')).focus(); 0`);
    await key('F2', 'F2', 113);
    await until(`!!document.querySelector('${L(k3)} input.ldp-tname')`, 'field for refusal');
    await type('Refused name');
    await key('Enter', 'Enter', 13);
    await sleep(500);
    out.refused = await ev(`({name: ${NAME(k3)}, toast: _toastEl().hidden ? '' : _toastEl().querySelector('.msg').textContent})`);
    // The thread went elsewhere while the field was open: the toast says so in words.
    await ev(`(() => { const f2 = window.fetch; window.fetch = function (u, o) {
      if (String(u).includes('/api/room/thread/name')) return Promise.resolve(new Response(JSON.stringify({error: 'no_such_thread'}), {status: 404, headers: {'Content-Type': 'application/json'}}));
      return f2.apply(this, arguments); }; return 0; })()`);
    await ev(`ldtBtn(document.querySelector('${L(k3)}')).focus(); 0`);
    await key('F2', 'F2', 113);
    await until(`!!document.querySelector('${L(k3)} input.ldp-tname')`, 'field for gone');
    await type('Gone name');
    await key('Enter', 'Enter', 13);
    await sleep(500);
    out.gone = await ev(`({name: ${NAME(k3)}, toast: _toastEl().hidden ? '' : _toastEl().querySelector('.msg').textContent})`);
    out.errors = errors;
    console.log(JSON.stringify(out));
  } finally { await send('Browser.close').catch(()=>{}); ch.kill(); }
}
main().catch(e=>{console.error(e.stack||String(e));process.exit(1)});
"""


@unittest.skipUnless(ldt.NODE and ldt.CHROME, 'needs Node and Chrome')
class ThreadRename(unittest.TestCase):
    CDP = STEPS
    setUpClass = classmethod(ldt.LeftPanelThreads.setUpClass.__func__)
    tearDownClass = classmethod(ldt.LeftPanelThreads.tearDownClass.__func__)

    def test_the_menu_has_rename_above_delete(self):
        m = self.got['menu']
        self.assertEqual(m['items'], ['Open', 'Open as a tab Ctrl/⌘-click', 'Rename thread… F2', 'Delete thread…'])
        self.assertEqual(m['danger'], [False, False, False, True])
        self.assertEqual(m['keys'], ['', '', 'F2', ''])
        self.assertEqual(m['after'], 'dcm-rule')

    def test_the_field_in_the_row(self):
        f, t = self.got['field'], self.got['hub2']
        self.assertEqual(f['value'], self.got['title2'])
        self.assertEqual((f['start'], f['end']), (0, len(self.got['title2'])), 'its text selected')
        self.assertEqual(f['placeholder'], t['auto'])
        self.assertEqual(f['max'], 80)
        self.assertTrue(f['focus'])
        self.assertEqual(f['lineH'], self.got['rowH'], 'the row keeps its height')
        self.assertEqual(f['fieldH'], 20)
        self.assertFalse(f['rowShown'])
        self.assertFalse(f['dotsShown'])
        self.assertEqual(f['label'], 'Thread name. Enter saves, Esc cancels; empty: its first words')
        self.assertIn('0px 0px 0px 1px', f['ring'])

    def test_enter_saves_everywhere(self):
        k2 = self.got['keys'][1]
        self.assertEqual(self.got['saved'], {'name': 'Login rework, later', 'field': False, 'focus': 't:' + k2})
        self.assertEqual(self.got['posted']['thread'], k2)
        self.assertEqual(self.got['posted']['name'], 'Login rework, later')
        self.assertEqual(self.got['hubSaved']['title'], 'Login rework, later')
        self.assertTrue(self.got['hubSaved']['named'])
        self.assertEqual(self.got['reread'], 'Login rework, later')
        self.assertEqual(self.got['chat']['head'], 'Login rework, later', 'the thread shown in the chat reads it')
        self.assertEqual(self.got['chat']['bar'], 'Login rework, later', 'thread ▾ reads it')

    def test_f2_and_esc_cancels(self):
        k3 = self.got['keys'][2]
        f = self.got['f2']
        self.assertTrue(f['focus'])
        self.assertEqual(f['value'], self.got['title3'])
        e = self.got['esc']
        self.assertEqual(e['name'], self.got['title3'])
        self.assertFalse(e['field'])
        self.assertEqual(e['focus'], 't:' + k3)
        self.assertEqual(e['posts'], 1, 'Esc posts nothing')
        self.assertEqual(e['shown'], [self.got['keys'][1]], 'Esc closed nothing else')

    def test_an_empty_name_restores_the_automatic_title(self):
        auto = self.got['hub2']['auto']
        self.assertEqual(self.got['empty']['value'], '')
        self.assertEqual(self.got['empty']['placeholder'], auto)
        e = self.got['emptied']
        self.assertEqual(e['name'], auto)
        self.assertEqual(e['posted']['name'], '')
        self.assertEqual(e['focus'], 't:' + self.got['keys'][1])
        self.assertEqual(self.got['hubEmptied'], {'title': auto, 'named': False, 'auto': auto})

    def test_leaving_the_field_saves(self):
        self.assertEqual(self.got['blurred'], {'name': 'Blurred name', 'field': False, 'posts': 3})
        self.assertEqual(self.got['hubBlurred']['title'], 'Blurred name')

    def test_a_refused_rename_puts_the_old_name_back(self):
        self.assertEqual(self.got['refused'], {'name': 'Blurred name', 'toast': 'Not renamed: disk full. Try again.'})

    def test_a_repaint_keeps_the_open_field(self):
        self.assertEqual(self.got['repainted'], {'field': True, 'focused': True, 'value': 'Blurred name', 'posts': 2})

    def test_a_gone_thread_says_so(self):
        self.assertEqual(self.got['gone'], {'name': 'Blurred name', 'toast': 'Not renamed: that thread is gone.'})

    def test_the_page_threw_nothing(self):
        self.assertEqual(self.got['errors'], [])


if __name__ == '__main__':
    unittest.main()

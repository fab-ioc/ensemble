"""Delete a thread from the left panel's thread list (#461, GitHub issue 81,
as drawn). In headless Chrome over CDP, on the hub of
tests/test_left_panel_threads_cdp.py (Motors: a PO chat with seven threads).

Checked:

* each thread row has a ⋯ that takes its age's place on hover; Main chat and
  All 7 threads… have none;
* the ⋯ opens Open · Open as a tab · rule · Delete thread… (last, danger), and
  a second click closes it; a right click on a row opens the same menu;
* the Delete key on a focused row asks: the title names the thread, the text
  gives its messages and says what is kept, the button is Delete thread and
  Cancel has the focus; Cancel keeps the thread and gives the focus back;
* a thread with an open question and a running task gets an amber line for
  each; the task's ref (#27, KEY-27) names this project's task row only;
* Delete on the thread shown in the chat: its row goes, the next row has the
  focus, All 7 threads… and the chat's Threads chip say 6, the chat goes back to Main, a toast says it,
  the hub no longer lists it, and a new read does not bring it back;
* a list read begun before the delete and answered after it does not bring
  the row back (review 1);
* the page threw nothing.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import unittest

from tests import test_left_panel_threads_cdp as ldt

_JS = ldt.CDP_JS
STEPS = _JS[:_JS.index('  const out={};')] + r"""
  const out={};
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
    const vis = sel => `(document.querySelector(${JSON.stringify(sel)})?.getClientRects().length || 0) > 0`;
    const keys = await ev(`[...document.querySelectorAll('${GROUP} > .ldp-tline')].map(e => e.dataset.ldpTkey.slice(2))`);
    const [k1, k2, k3] = keys;
    out.keys = keys;
    out.dotsOn = await ev(`({lines: document.querySelectorAll('${GROUP} > .ldp-tline > .ldp-tmenu').length,
      others: [...document.querySelectorAll('${GROUP} > button')].map(b => b.dataset.ldpTkey + ':' + !!b.querySelector('.ldp-tmenu'))})`);
    const DOTS = tid => `(() => { const l=document.querySelector('${L(tid)}');
      return {dots: getComputedStyle(l.querySelector('.ldp-tmenu')).opacity, age: getComputedStyle(l.querySelector('.ldp-age')).visibility}; })()`;
    out.rest = await ev(DOTS(k2));
    p = await at(L(k2));
    await mouse('mouseMoved', p.x - 60, p.y); await sleep(200);
    out.hover = await ev(DOTS(k2));
    await shot('del-hover');
    // The ⋯: its menu, and a second click closes it.
    p = await at(`${L(k2)} .ldp-tmenu`);
    await click(p.x, p.y);
    await until(`!!LDP_MENU`, 'menu');
    out.menu = await ev(`(() => { const it=[...LDP_MENU.el.querySelectorAll('[role=menuitem]')];
      return {items: it.map(b => b.textContent), danger: it.map(b => b.classList.contains('danger')), rule: !!LDP_MENU.el.querySelector('.dcm-rule'),
        head: LDP_MENU.el.querySelector('.dcm-head')?.textContent || '', expanded: document.querySelector('${L(k2)} .ldp-tmenu').getAttribute('aria-expanded')}; })()`);
    out.title2 = await ev(`ldtThread(${P}, ${JSON.stringify(k2)}).title`);
    await shot('del-menu');
    await click(p.x, p.y); await sleep(150);
    out.toggled = await ev(`!LDP_MENU && document.querySelector('${L(k2)} .ldp-tmenu').getAttribute('aria-expanded') === 'false'`);
    // A right click on a row: the same menu, for that row.
    p = await at(L(k3));
    await mouse('mouseMoved', p.x - 60, p.y);
    await mouse('mousePressed', p.x - 60, p.y, {button: 'right'}); await mouse('mouseReleased', p.x - 60, p.y, {button: 'right'});
    await until(`!!LDP_MENU`, 'right-click menu');
    out.right = await ev(`({label: LDP_MENU.el.getAttribute('aria-label'), n: LDP_MENU.el.querySelectorAll('[role=menuitem]').length, title: ldtThread(${P}, ${JSON.stringify(k3)}).title})`);
    await ev(`ldpMenuClose(); 0`);
    // The Delete key on a focused row asks; Cancel keeps it.
    const CONFIRM = `(() => { const ok=document.getElementById('cf-ok'), box=ok.closest('dialog') || ok.parentElement.parentElement;
      return {title: box.querySelector('h3').textContent, text: box.querySelector('p').textContent, warn: [...box.querySelectorAll('.cf-warn')].map(w => w.textContent),
        bold: [...box.querySelectorAll('.cf-warn strong')].map(w => w.textContent),
        ok: ok.textContent, cancel: document.getElementById('cf-cancel').textContent, focus: document.activeElement && document.activeElement.id}; })()`;
    await ev(`ldtBtn(document.querySelector('${L(k3)}')).focus(); 0`);
    await key('Delete', 'Delete', 46);
    await until(vis('#cf-cancel'), 'confirm');
    out.confirm = await ev(CONFIRM);
    out.thread3 = await ev(`(() => { const t=ldtThread(${P}, ${JSON.stringify(k3)}); return {title: t.title, n: (t.replies || 0) + 1}; })()`);
    out.pname = await ev(`projectById(${P}).name`);
    await shot('del-confirm');
    p = await at('#cf-cancel'); await click(p.x, p.y);
    await until(`!(${vis('#cf-cancel')})`, 'cancelled');
    await sleep(100);
    out.cancelled = await ev(`({kept: !!ldtThread(${P}, ${JSON.stringify(k3)}) && !!document.querySelector('${L(k3)}'),
      focus: (document.activeElement.closest('.ldp-tline') || document.activeElement).dataset.ldpTkey || ''})`);
    // The task ref names this project's task row only.
    out.taskRow = await ev(`(() => { const r={roomId:'room-x27', no:27, projectId:${P}, isLive:true}; ALL_ROWS.push(r);
      try { const key=(projectById(${P}).key || '').toUpperCase();
        return {hash: ldtTaskRow(${P}, '#27') === r, keyed: !key || ldtTaskRow(${P}, key + '-27') === r, other: ldtTaskRow(${P}, 'QQZ-27') === null,
          none: ldtTaskRow(${P}, '#28') === null, junk: ldtTaskRow(${P}, 'twenty') === null}; } finally { ALL_ROWS.pop(); } })()`);
    // A thread in use: an open question in it, a running task reporting in it.
    await ev(`(() => { const t=ldtThread(${P}, ${JSON.stringify(k2)}); t.openQuestions = 1; t.task = '#27';
      ALL_ROWS.push({roomId:'room-x27', no:27, projectId:${P}, isLive:true}); return 0; })()`);
    p = await at(`${L(k2)} .ldp-tmenu`);
    await click(p.x, p.y);
    await until(`!!LDP_MENU`, 'menu again');
    p = await at('.dcm [data-act=delete]');
    await click(p.x, p.y);
    await ev(`ALL_ROWS[ALL_ROWS.length - 1]?.roomId === 'room-x27' && ALL_ROWS.pop(), 0`);
    await until(vis('#cf-cancel'), 'confirm in use');
    out.inUse = await ev(CONFIRM);
    await shot('del-confirm-in-use');
    p = await at('#cf-cancel'); await click(p.x, p.y);
    await until(`!(${vis('#cf-cancel')})`, 'cancelled again');
    // Delete the thread shown in the chat.
    p = await at(L(k2)); await click(p.x - 60, p.y);
    await until(`ldtShown(${P}).has(${JSON.stringify(k2)})`, 'shown');
    await sleep(300);
    const ALL = `document.querySelector('${GROUP} > .ldp-tall .ldp-name').textContent`;
    out.allBefore = await ev(ALL);
    // Review 1: a list read begun before the delete answers after it: held here, let go once the row went.
    await ev(`(() => { const f0 = window.fetch; let held = false; window.__f0 = f0; window.__got = false;
      window.fetch = function (u) { const p = f0.apply(this, arguments); const s = String(u);
        if (held || !s.includes('/api/room/channel') || !s.includes('threads=1') || !s.includes(${JSON.stringify(A.po)})) return p;
        held = true; return p.then(r => { window.__got = true; return new Promise(res => { window.__rel = () => res(r); }); }); };
      LDT.busy.delete(${P}); window.__read = ldtFetch(${P}); return 0; })()`);
    await until(`window.__got`, 'the read before');
    p = await at(`${L(k2)} .ldp-tmenu`);
    await click(p.x, p.y);
    await until(`!!LDP_MENU`, 'menu to delete');
    p = await at('.dcm [data-act=delete]'); await click(p.x, p.y);
    await until(vis('#cf-ok'), 'confirm to delete');
    p = await at('#cf-ok'); await click(p.x, p.y);
    await until(`!document.querySelector('${L(k2)}')`, 'row gone');
    await ev(`(async () => { window.__rel(); await window.__read; window.fetch = window.__f0; return 0; })()`);
    await sleep(300);
    out.after = await ev(`({keys: [...document.querySelectorAll('${GROUP} > .ldp-tline')].map(e => e.dataset.ldpTkey.slice(2)), all: ${ALL},
      focus: (document.activeElement.closest('.ldp-tline') || document.activeElement).dataset.ldpTkey || '',
      hook: typeof ${PO}.contentWindow.threadsChanged,
      toast: _toastEl().hidden ? '' : _toastEl().querySelector('.msg').textContent, shown: [...ldtShown(${P})], data: LDT.data.get(${P}).list.map(t => t.id)})`);
    // The chat's own Threads chip reads its list again.
    await until(`${PO}.contentWindow.eval('CF_COUNTS.threads') === 6`, 'chat chip', 60).catch(() => {});
    out.chip = await ev(`${PO}.contentWindow.eval('CF_COUNTS.threads')`);
    await shot('del-after');
    out.server = await ev(`fetch('/api/room/channel?id=${A.po}&threads=1&n=1&lite=1').then(r => r.json()).then(d => (d.threadList || []).map(t => t.id))`);
    await ev(`(async () => { LDT.data.get(${P}).at = 0; await ldtFetch(${P}); ldtPaintAll(); return 0; })()`);
    await sleep(300);
    out.reread = await ev(`({row: !!document.querySelector('${L(k2)}'), data: LDT.data.get(${P}).list.some(t => t.id === ${JSON.stringify(k2)})})`);
    out.errors = errors;
    console.log(JSON.stringify(out));
  } finally { await send('Browser.close').catch(()=>{}); ch.kill(); }
}
main().catch(e=>{console.error(e.stack||String(e));process.exit(1)});
"""


@unittest.skipUnless(ldt.NODE and ldt.CHROME, 'needs Node and Chrome')
class ThreadDelete(unittest.TestCase):
    CDP = STEPS
    setUpClass = classmethod(ldt.LeftPanelThreads.setUpClass.__func__)
    tearDownClass = classmethod(ldt.LeftPanelThreads.tearDownClass.__func__)

    def test_a_dots_on_each_thread_row_only(self):
        g = self.got
        self.assertEqual(g['dotsOn']['lines'], 5)
        self.assertEqual(sorted(g['dotsOn']['others']), ['all:false', 'main:false'])
        self.assertEqual(g['rest'], {'dots': '0', 'age': 'visible'})
        self.assertEqual(g['hover'], {'dots': '1', 'age': 'hidden'})

    def test_the_menu(self):
        m = self.got['menu']
        self.assertEqual(m['items'], ['Open', 'Open as a tab Ctrl/⌘-click', 'Rename thread… F2', 'Delete thread…'])
        self.assertEqual(m['danger'], [False, False, False, True])
        self.assertTrue(m['rule'])
        self.assertEqual(m['head'], self.got['title2'])
        self.assertEqual(m['expanded'], 'true')
        self.assertTrue(self.got['toggled'])
        r = self.got['right']
        self.assertEqual((r['label'], r['n']), ('Actions for ' + r['title'], 4))

    def test_the_delete_key_asks_and_cancel_keeps(self):
        c, t = self.got['confirm'], self.got['thread3']
        self.assertEqual(c['title'], f'Delete the thread “{t["title"]}”?')
        self.assertTrue(c['text'].startswith(f'Its {t["n"]} messages leave the thread list and the {self.got["pname"]} PO chat. Last message '), c['text'])
        self.assertIn('Kept: the transcript, your points, files and tasks. A new message in it later starts it again.', c['text'])
        self.assertEqual((c['ok'], c['cancel'], c['focus'], c['warn']), ('Delete thread', 'Cancel', 'cf-cancel', []))
        self.assertEqual(self.got['cancelled'], {'kept': True, 'focus': 't:' + self.got['keys'][2]})

    def test_a_thread_in_use_is_offered_with_amber_lines(self):
        self.assertEqual(self.got['taskRow'], {'hash': True, 'keyed': True, 'other': True, 'none': True, 'junk': True})
        self.assertEqual(self.got['inUse']['warn'], [
            '1 open question in it goes back to the main chat and stays in the Inbox until you answer it.',
            '#27 is running and reports here. The task is not touched; its next report starts the thread again.'])
        self.assertEqual(self.got['inUse']['bold'], ['1 open question', '#27 is running'])

    def test_delete_takes_the_thread_away(self):
        k = self.got['keys']
        a = self.got['after']
        self.assertEqual(self.got['allBefore'], 'All 7 threads…')
        self.assertEqual(a['all'], 'All 6 threads…')
        self.assertNotIn(k[1], a['keys'])
        self.assertEqual(a['keys'][:3], [k[0], k[2], k[3]])
        self.assertEqual(len(a['keys']), 5, 'the next thread moves up')
        self.assertEqual(a['focus'], 't:' + k[2])
        self.assertEqual(a['toast'], f'Deleted the thread “{self.got["title2"]}”.')
        self.assertEqual(a['shown'], [''], 'the chat went back to Main')
        self.assertEqual(a['hook'], 'function', 'the PO chat reads its thread lists again')
        self.assertEqual(self.got['chip'], 6, "the chat's Threads chip says 6")
        self.assertNotIn(k[1], a['data'])
        self.assertNotIn(k[1], self.got['server'])
        self.assertEqual(len(self.got['server']), 6)
        self.assertEqual(self.got['reread'], {'row': False, 'data': False})

    def test_the_page_threw_nothing(self):
        self.assertEqual(self.got['errors'], [])


if __name__ == '__main__':
    unittest.main()

"""#451 in a real Chrome: the look the CEO approved (P517).

* The Send feedback dialog on the CEO's hub: no *Send anonymously* box, no
  name field, one grey line saying it goes without a name.
* On anyone else's hub: no box, no name field either, one grey line
  "Sent as <name>" (the hub's name for its user), nothing to type.
* A colleague's issue: one card from the hub in the PO chat with *Plan it* /
  *Not now* and no Reply; a comment on it is a grey note right under the
  card, its Markdown drawn; the Inbox lists the card under "The hub asks",
  with no Reply.

ISSUE_SHOTS=<dir> also saves the screenshots (dialog-ceo, dialog-other,
card, thread, inbox) in that directory: the built look next to the drawing.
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
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import issues  # noqa: E402
import threads  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests.test_thread_panel_cdp import CDP_JS as PANEL_JS, NODE  # noqa: E402

REPO = 'fab-ioc/ensemble'
ISSUE = {'number': 78, 'title': "Show the reviewer's verdict on the board card",
         'body': '### Idea\n\nThe board card says In review but not what codex said. A one-line verdict '
                 'under the title would save opening the task.\n\nSubmitted by: Alex',
         'user': {'login': 'fab-ioc'}, 'author_association': 'OWNER', 'labels': [{'name': 'idea'}],
         'html_url': f'https://github.com/{REPO}/issues/78'}
COMMENT = {'head': 'comment on #78 by Alex', 'text': 'Also for the merged state.',
           'url': f'https://github.com/{REPO}/issues/78#issuecomment-1'}

CDP_JS = PANEL_JS[:PANEL_JS.index('  const PO = ')] + r"""
  const fs = require('fs'), path = require('path');
  const out = {}, J = JSON.stringify, errors = [];
  await send('Runtime.enable', {}, s);
  c.addEventListener('message', ev => { const m = JSON.parse(ev.data);
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text); });
  const holds = async (e, tries = 80) => { for (let i = 0; i < tries; i++) { try { if (await ev(e)) return true; } catch (x) {} await sleep(150); } return false; };
  const settle = async () => { await holds(`!document.getElementById('ens-progress') || document.getElementById('ens-progress').hidden`, 60); await sleep(400); };
  const shot = async (name, expr) => {
    if (!A.shots) return;
    await settle();
    const box = await ev(`(() => { const e=${expr}; if (!e) return null; const r=e.getBoundingClientRect(); return {x:r.x, y:r.y, width:r.width, height:r.height}; })()`);
    const r = await send('Page.captureScreenshot', box ? {format:'png', clip:{...box, scale:1}} : {format:'png'}, s);
    fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64'));
  };
  // The dialog as one hub sees it: /api/feedback/who answers as that hub.
  const dialog = async (who, fill) => {
    await ev(`(() => { if (!window.__realFetch) window.__realFetch = fetch;
      window.fetch = (u, ...a) => String(u).includes('/api/feedback/who')
        ? Promise.resolve(new Response(${J(J(who))}, {headers: {'Content-Type': 'application/json'}})) : window.__realFetch(u, ...a);
      const d = document.getElementById('feedback-dialog'); if (d.open) d.close();
      // No earlier draft: its "Unsent draft from earlier" line is not in the drawing.
      for (const id of ['feedback-title', 'feedback-description']) document.getElementById(id).value = '';
      try { Object.keys(localStorage).filter(k => /feedback/i.test(k)).forEach(k => localStorage.removeItem(k)); } catch (e) {}
      feedbackOpen(); return 0; })()`);
    await until(`!document.getElementById('feedback-who').hidden && document.getElementById('feedback-who').textContent.includes(${J(who.owner ? 'without a name' : who.name || who.login ? 'Sent as ' + (who.name || who.login) : 'own GitHub account')})`, 'who line');
    await ev(`(() => { const $ = id => document.getElementById(id); $('feedback-kind').value = ${J(fill.kind)};
      $('feedback-title').value = ${J(fill.title)}; return 0; })()`);
    return ev(`(() => { const $ = id => document.getElementById(id), w = $('feedback-who'), cs = getComputedStyle(w);
      return {who: w.textContent, images: $('feedback-images-hint').textContent,
        boxes: [...document.querySelectorAll('#feedback-form input[type=checkbox]')].map(i => i.closest('label').textContent.trim()),
        fields: [...document.querySelectorAll('#feedback-form input:not([type=checkbox]), #feedback-form textarea, #feedback-form select')].map(e => e.id),
        whoBg: cs.backgroundColor, dialogBg: getComputedStyle($('feedback-dialog')).backgroundColor,
        whoAfterTechnical: !!($('feedback-technical').closest('label').compareDocumentPosition(w) & Node.DOCUMENT_POSITION_FOLLOWING)}; })()`);
  };
  try {
    await size(1100, 900);
    await send('Emulation.setEmulatedMedia', {features:[{name:'prefers-color-scheme', value:'light'}]}, s);
    await send('Page.addScriptToEvaluateOnNewDocument', {source: 'try { localStorage.setItem("cd-inbox-scope", "all"); } catch (e) {}'}, s);
    await send('Page.navigate', {url: A.base + '/'}, s);
    await until('typeof feedbackOpen === "function" && document.readyState === "complete"', 'hub page');
    await ev(`document.documentElement.dataset.theme = 'light'`);
    out.ceo = await dialog({owner: true, name: '', login: ''}, {kind: 'bug', title: 'Sidebar collapses when the window is resized'});
    await shot('dialog-ceo', `document.getElementById('feedback-dialog')`);
    out.other = await dialog({owner: false, name: 'Alex', login: ''}, {kind: 'idea', title: "Show the reviewer's verdict on the board card"});
    await shot('dialog-other', `document.getElementById('feedback-dialog')`);
    out.login = await dialog({owner: false, name: '', login: 'alex-gh'}, {kind: 'idea', title: 'x'});
    out.none = await dialog({owner: false, name: '', login: ''}, {kind: 'idea', title: 'x'});
    await ev(`document.getElementById('feedback-dialog').close()`);

    // The Inbox: the hub's card, for the CEO.
    await holds(`!!window.IBX && !!IBX.data && !IBX.data.pending`, 120);
    await ev(`(() => { IBX.scope = 'all'; phPane('inbox'); return 0; })()`);
    await holds(`[...document.querySelectorAll('.ibx-row')].some(r => r.textContent.includes('Plan issue #78'))`, 120);
    out.inbox = await ev(`[...document.querySelectorAll('.ibx-row')].filter(r => r.getClientRects().length).map(r => r.textContent.replace(/\\s+/g, ' ').trim())`);
    out.inboxReply = await ev(`[...document.querySelectorAll('.ibx-row')].filter(r => r.textContent.includes('Plan issue #78')).some(r => !!r.querySelector('[data-ibx-reply]'))`);
    await shot('inbox', `[...document.querySelectorAll('.ibx-row')].find(r => r.getClientRects().length && r.textContent.includes('Plan issue #78'))?.closest('.ibx-cards, [id$="inbox-body"]')`);

    // The PO chat: the card, its answers, no Reply; the note right under it.
    await send('Page.navigate', {url: A.base + '/session?id=' + encodeURIComponent(A.po)}, s);
    const CARD = `document.querySelector('#msgs .msg[data-mid="${A.card}"]')`;
    await until(`!!${CARD}`, 'the card');
    await settle();
    out.card = await ev(`(() => { const m = ${CARD};
      return {text: m.textContent.replace(/\\s+/g, ' ').trim(),
        buttons: [...m.querySelectorAll('button')].filter(b => b.getClientRects().length).map(b => b.textContent.trim()).filter(Boolean),
        link: ((m.querySelector('a[href*="/issues/78"]') || {}).textContent || '').replace(/\\u2060/g, ''),
        note: (() => { const n = document.querySelector('#msgs .issue-note');
          if (!n) return null;
          const kids = [...document.getElementById('msgs').children], at = kids.indexOf(n);
          return {text: n.textContent.replace(/\\u2060/g, '').replace(/\\s+/g, ' ').trim(), raw: n.textContent, links: [...n.querySelectorAll('a')].map(a => a.textContent),
            afterCard: at > 0 && !!kids[at - 1].querySelector('[data-mid="${A.card}"]') || (kids[at - 1] || {}).dataset?.mid === ${J(A.card)}}; })()}; })()`);
    await shot('card', CARD);
    await shot('chat', `document.getElementById('msgs')`);
    out.chat = await ev(`[...document.getElementById('msgs').children].map(e => e.className + ' | ' + e.textContent.replace(/\\s+/g, ' ').trim().slice(0, 140))`);
    // Its thread: the note under it.
    await ev(`(() => { const m = ${CARD}; const b = m.querySelector('.thr-open, [data-thr], .thr-count, .msg-thread'); if (b) b.click(); return !!b; })()`);
    out.threadShown = await holds(`[...document.querySelectorAll('#thr-side, .thr-side, #thr-body')].some(e => e.textContent.includes('Also for the merged state'))`, 40);
    if (out.threadShown) await shot('thread', `document.getElementById('thr-side')`);
  } finally {
    out.errors = errors;
    console.log(JSON.stringify(out));
    c.close(); ch.kill();
  }
}
main().then(() => process.stdout.write('', () => process.exit(0)), e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME, 'needs Node and Chrome')
class IssueLook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ens-issue-look-', ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name)
        cls.world(base)
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        shots = os.environ.get('ISSUE_SHOTS', '')
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), 'tmp': cls.tmp.name,
                'base': f'http://127.0.0.1:{cls.server.server_address[1]}', 'po': cls.po, 'card': cls.card,
                'shots': str(Path(shots).resolve()) if shots else ''}
        script = base / 'issue_card_cdp.js'
        script.write_text(CDP_JS, encoding='utf-8')
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding='utf-8', timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        print('\nissue look CDP: ' + json.dumps(cls.got, indent=1, ensure_ascii=False))

    @classmethod
    def world(cls, base: Path):
        """A temp hub: a project whose PO chat holds a colleague's issue card
        and a note of their comment."""
        state = base / 'state'; state.mkdir()
        root = base / 'EnsembleProjects'; root.mkdir()
        (base / 'transcripts').mkdir(); (base / 'cs').mkdir()
        (state / 'settings.json').write_text(json.dumps({'operatorNickname': 'Owner'}), encoding='utf-8')
        patches = [
            mock.patch.object(dashboard, 'PROJECTS_ROOT', root),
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
            mock.patch.object(issues, '_log', lambda *a, **k: None),
            mock.patch.dict(os.environ, {'CODEX_HOME': str(base / 'codex')}),
        ]
        for p in patches:
            p.start(); cls.addClassCleanup(p.stop)
        threads.forget()
        cls.addClassCleanup(threads.forget)
        ok, proj, _ = dashboard.register_project('Ensemble'); assert ok, proj
        home = Path(proj.get('home') or proj['path'])
        po = chatroom.create_room('PO talk', [{'identity': 'claude', 'agent': 'claude', 'role': 'Product owner',
                                               'sessionId': 'issue-look-po', 'cwd': str(home)}])
        data = chatroom.get_room(po['id'], public=False)
        data['mode'] = 'solo'; chatroom.update_room(data)
        dashboard.assign_session_project(po['id'], proj['id'])
        dashboard.set_project_po(proj['id'], po['id'])
        cls.po = po['id']
        # As issues.deliver posts them: the card, then the comment's note under it.
        st = {'repo': REPO, 'cards': {}}
        card = issues.card_data(ISSUE, 'fab-ioc')
        t0 = time.time()
        with mock.patch('time.time', lambda: t0 - 3600):     # the card an hour before the comment
            assert issues._post_other(cls.po, {'key': 'card:78', 'number': 78, 'card': card}, st, t0 - 3600)
        cls.card = st['cards']['78']['mid']
        assert issues._post_other(cls.po, {'key': 'note:1', 'number': 78, 'note': COMMENT}, st, time.time())

    def test_the_ceos_dialog_has_one_line_and_nothing_to_type(self):
        d = self.got['ceo']
        self.assertEqual(d['who'], 'Sent without a name. Your name, paths and links are removed before it is posted.')
        self.assertEqual(d['boxes'], ['Include technical details'])
        self.assertNotIn('feedback-name', d['fields'])
        self.assertEqual(d['images'], 'Images stay in this dialog; anonymous posts omit them.')
        self.assertTrue(d['whoAfterTechnical'])
        self.assertNotEqual(d['whoBg'], d['dialogBg'])      # the grey line of the drawing

    def test_anyone_elses_dialog_says_who_and_asks_nothing(self):
        d = self.got['other']
        self.assertEqual(d['who'], "Sent as Alex. The hub's owner decides whether it is planned.")
        self.assertEqual(d['boxes'], ['Include technical details'])
        self.assertEqual(d['fields'], ['feedback-kind', 'feedback-title', 'feedback-description'])
        self.assertEqual(d['images'], 'Images stay in this dialog. You can attach them on GitHub after sending.')
        self.assertEqual(d['whoBg'], self.got['ceo']['whoBg'])
        self.assertTrue(self.got['login']['who'].startswith('Sent as alex-gh, your GitHub login.'))
        self.assertTrue(self.got['none']['who'].startswith('Sent from your own GitHub account'))

    def test_the_card_takes_plan_it_or_not_now_and_no_reply(self):
        c = self.got['card']
        self.assertIn('Idea from Alex (named, through the relay)', c['text'])
        self.assertEqual(c['link'], "#78 Show the reviewer's verdict on the board card")
        self.assertIn('A one-line verdict under the title', c['text'])
        self.assertIn('Plan issue #78 from Alex?', c['text'])
        self.assertTrue(any(b.startswith('Plan it') for b in c['buttons']), c['buttons'])
        self.assertIn('Not now', c['buttons'])
        self.assertFalse([b for b in c['buttons'] if b.startswith('Reply')], c['buttons'])
        self.assertNotIn('Not from you', c['text'])
        self.assertNotIn('> ', c['text'])

    def test_the_note_sits_under_its_card_drawn(self):
        n = self.got['card']['note']
        self.assertTrue(n, self.got['chat'])
        self.assertTrue(n['afterCard'], self.got['chat'])
        self.assertTrue(n['text'].startswith('Hub · 1h later — comment on #78'), n['text'])
        self.assertIn('by Alex: “Also for the merged state.”', n['text'])
        self.assertNotIn('**', n['text']); self.assertNotIn('\\#', n['text'])
        self.assertEqual(n['links'], ['comment'])

    def test_the_inbox_lists_the_card(self):
        self.assertTrue(any('Plan issue #78 from Alex?' in r for r in self.got['inbox']), self.got['inbox'])
        self.assertFalse(self.got['inboxReply'], 'a hub card takes no Reply')
        row = next(r for r in self.got['inbox'] if 'Plan issue #78' in r)
        self.assertNotIn('not on the board', row)       # GitHub's #78 is no task

    def test_no_page_error(self):
        self.assertEqual(self.got['errors'], [])


if __name__ == '__main__':
    unittest.main()

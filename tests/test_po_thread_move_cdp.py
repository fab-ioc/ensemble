"""A PO message moved to another thread (#482) shows in that thread, in a real
Chrome.

The PO chat holds two threads the person started: one about the colours, one
about the tables. The PO's "MOVE-ME" message landed in the tables thread
(after the second send); the PO moves it with ensemble_move_message to the
colours thread. Each thread's own page (/session?id=<po>&thread=<id>) then
shows it in the colours thread and not in the tables thread.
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
import ensemble_tools  # noqa: E402
import threads  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests.test_thread_panel_cdp import CDP_JS as PANEL_JS, NODE  # noqa: E402

FIRST = 'The colours of the board need more contrast.'
SECOND = 'The tables should sort by date.'
MOVED = 'MOVE-ME note about the colours, sent after the tables question.'
STAYS = 'Sorting by date is in #12.'

CDP_JS = PANEL_JS[:PANEL_JS.index('  const PO = ')] + r"""
  const out = {};
  try {
    await size(1200, 900);
    for (const [key, tid] of Object.entries(A.threads)) {
      await send('Page.navigate', {url: A.base + '/session?id=' + encodeURIComponent(A.po) + '&thread=' + encodeURIComponent(tid)}, s);
      await until(`document.querySelectorAll('#msgs .msg[data-mid]').length > 0`, 'thread ' + key);
      await sleep(600);
      out[key] = await ev(`[...document.querySelectorAll('#msgs .msg[data-mid]')].map(m => m.innerText)`);
    }
    console.log(JSON.stringify(out));
  } finally { await send('Browser.close').catch(()=>{}); ch.kill(); }
}
main().catch(e=>{console.error(e.stack||String(e));process.exit(1)});
"""


@unittest.skipUnless(NODE and CHROME, 'needs Node and Chrome')
class PoThreadMove(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='ens-po-move-', ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        base = Path(cls.tmp.name)
        cls.world(base)
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        args = {**chrome_profile.node_args(), 'tmp': cls.tmp.name,
                'base': f'http://127.0.0.1:{cls.server.server_address[1]}', 'po': cls.po,
                'threads': {'colours': cls.t_colours, 'tables': cls.t_tables}}
        script = base / 'po_thread_move_cdp.js'; script.write_text(CDP_JS, encoding='utf-8')
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding='utf-8', timeout=240)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = {k: [' '.join(t.split()) for t in v] for k, v in json.loads(out.stdout.strip().splitlines()[-1]).items()}
        print('\npo thread move CDP: ' + json.dumps({'was': cls.was, **cls.got}, indent=1, ensure_ascii=False))

    @classmethod
    def world(cls, base: Path):
        state = base / 'state'; state.mkdir()
        root = base / 'EnsembleProjects'; root.mkdir()
        (base / 'transcripts').mkdir(); (base / 'cs').mkdir()
        (state / 'settings.json').write_text(json.dumps({'operatorNickname': 'sam'}), encoding='utf-8')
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
            mock.patch.dict(os.environ, {'CODEX_HOME': str(base / 'codex')}),
        ]
        for p in patches:
            p.start(); cls.addClassCleanup(p.stop)
        threads.forget()
        cls.addClassCleanup(threads.forget)
        ok, proj, _ = dashboard.register_project('Board'); assert ok, proj
        home = Path(proj.get('home') or proj['path'])
        sid = 'po-move-po'
        po = chatroom.create_room('PO talk', [{'identity': 'claude', 'agent': 'claude', 'role': 'Product owner',
                                               'sessionId': sid, 'cwd': str(home)}])
        data = chatroom.get_room(po['id'], public=False)
        data['mode'] = 'solo'; chatroom.update_room(data)
        dashboard.assign_session_project(po['id'], proj['id'])
        dashboard.set_project_po(proj['id'], po['id'])
        cls.po = po['id']
        assert threads.is_threaded(cls.po)
        at = time.time() - 3600

        def turn(role, text, offset):
            stamp = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(at + offset)) + '.000Z'
            msg = {'role': role, 'content': text if role == 'user' else [{'type': 'text', 'text': text}]}
            if role == 'assistant':
                msg['stop_reason'] = 'end_turn'
            return {'type': role, 'timestamp': stamp, 'sessionId': sid, 'message': msg}
        lines = [turn('user', FIRST, 1), turn('assistant', 'Looking at the colours.', 2),
                 turn('user', SECOND, 20), turn('assistant', STAYS, 21), turn('assistant', MOVED, 22)]
        tdir = base / 'transcripts' / 'C--po'; tdir.mkdir()
        (tdir / f'{sid}.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
        for text, offset in ((FIRST, 1), (SECOND, 20)):
            threads.note_send(cls.po, '', '', [], False, text, now=at + offset, new=True)

        # A wake never builds the index (#482 PO review): build it, kept, as
        # the page's first load does.
        idx = threads.build(cls.po, show_progress=False)
        assert idx, 'no index'
        listed = json.loads(ensemble_tools.call('ensemble_list_threads', {}, cls.po, 'claude', None)[0])
        by_name = {t['name']: t['id'] for t in listed['threads']}
        cls.t_colours = next(i for n, i in by_name.items() if n.startswith('The colours'))
        cls.t_tables = next(i for n, i in by_name.items() if n.startswith('The tables'))
        mid = next(m['messageRef'] for m in listed['yourLatestMessages'] if 'MOVE-ME' in json.dumps(m))
        cls.was = next(m for m in listed['yourLatestMessages'] if m['messageRef'] == mid)
        text, err = ensemble_tools.call('ensemble_move_message',
                                        {'messageRef': mid, 'thread': FIRST},
                                        cls.po, 'claude', None)
        assert not err, text
        cls.move_text = text
        cls.side = threads.load_side(cls.po)
        cls.mid = mid

    def test_the_move_is_recorded(self):
        # Before the move the hub had placed it in the tables thread (sent after that question).
        self.assertEqual(self.was['where'], f'thread "{SECOND}"', self.was)
        self.assertEqual(self.side.get('moved', {}).get(self.mid), self.t_colours, self.side)

    def test_the_moved_message_shows_in_its_new_thread(self):
        self.assertTrue(any('MOVE-ME' in t for t in self.got['colours']), self.got)

    def test_it_is_gone_from_the_thread_it_was_in(self):
        self.assertFalse(any('MOVE-ME' in t for t in self.got['tables']), self.got)
        # The rest of the tables thread stays where it was.
        self.assertTrue(any(STAYS in t for t in self.got['tables']), self.got)
        self.assertFalse(any(STAYS in t for t in self.got['colours']), self.got)


if __name__ == '__main__':
    unittest.main()

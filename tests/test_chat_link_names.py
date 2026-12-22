"""Chat links and readable names (GitHub issue 79, step 4).

Pins first: what the pages draw today for a link to an older file whose name
has spaces and a "#", in every path style #433 handles (a Windows, UNC,
macOS/Linux, home, relative path, a bare name, a file:// URL, a hub URL, a
Markdown target, a code span), and, in Chrome on a throwaway hub, that each
such link the hub can reach is found and opens its file. These hold before
and after step 4: only the words a bare path shows change, never where the
link goes.

Then step 4 itself: a link drawn from a bare path shows the file's readable
name (its heading, or its cleaned name; a folder's name with spaces), the
path it opens in its title; [text](path), a code span, a path with a line,
a missing file and a code file keep their words. The names come in the same
one request that asks whether the files are there, and a redraw asks nothing.
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import html
import json
import re
import subprocess
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import chatroom
import dashboard
import file_refs
import readable_names
from tests import chrome_profile
from tests.test_links import JS, NODE as NODE_ONLY, PAGES, shared_block, viewer_path
from tests.test_task_numbers import Hub
from tests.test_task_ref_project_page import CDP_JS as TASK_CDP, NODE, CHROME

FILE_A_RE = re.compile(r'<a href="(/fileview\?[^"]*)"[^>]*class="file-link( file-soft)?[^>]*>(.*?)</a>')

# Each path style #433 handles, written with an older name (spaces and "#"):
# (the agent's text, [(the path the link opens, its text today, soft)]).
OLD_NAME_RENDERS = {
    "Wrote D:\\work\\Ensemble Dashboard\\Documents\\#24 A Slack channel.md today":
        [("D:\\work\\Ensemble Dashboard\\Documents\\#24 A Slack channel.md",
          "D:\\work\\Ensemble Dashboard\\Documents\\#24 A Slack channel.md", True)],
    "Wrote \\\\server\\share\\#9 Plan.md today":
        [("\\\\server\\share\\#9 Plan.md", "\\\\server\\share\\#9 Plan.md", True)],
    "Wrote /home/sam/Ensemble Dashboard/Documents/#24 A Slack channel.md today":
        [("/home/sam/Ensemble Dashboard/Documents/#24 A Slack channel.md",
          "/home/sam/Ensemble Dashboard/Documents/#24 A Slack channel.md", True)],
    "Wrote ~/Documents/#9 Plan.md today":
        [("~/Documents/#9 Plan.md", "~/Documents/#9 Plan.md", True)],
    "Wrote Documents/#24 A Slack channel.md today":
        [("Documents/#24 A Slack channel.md", "Documents/#24 A Slack channel.md", True)],
    "Read #433 Clickable links.md now":
        [("links.md", "links.md", False)],
    "see file:///home/sam/Documents/%2324%20A%20Slack%20channel.md now":
        [("/home/sam/Documents/#24 A Slack channel.md", "file:///home/sam/Documents/%2324%20A%20Slack%20channel.md", False)],
    "Open http://127.0.0.1:8765/fileview?path=%2Fhome%2Fsam%2FDocuments%2F%2324%20A%20Slack%20channel.md now":
        [("/home/sam/Documents/#24 A Slack channel.md", "#24 A Slack channel.md", False)],
    "[the plan](Documents/%2324%20A%20Slack%20channel.md)":
        [("Documents/#24 A Slack channel.md", "the plan", True)],
    "[the plan](</home/sam/Documents/#24 A Slack channel.md>)":
        [("/home/sam/Documents/#24 A Slack channel.md", "the plan", False)],
    "`Documents/#24 A Slack channel.md`":
        [("Documents/#24 A Slack channel.md", '<code class="ic">Documents/#24 A Slack channel.md</code>', False)],
}


def render(cases) -> dict:
    prog = JS % shared_block(PAGES["index.html"])
    out = subprocess.run([NODE_ONLY, "-e", prog, "http://hub-host:8765/"], input=json.dumps(list(cases)),
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE_ONLY, "node is not installed")
class OldNamesRenderAsToday(unittest.TestCase):
    """Pinned before step 4: the link, its target and its drawn text, in each style."""

    def test_each_path_style(self):
        r = render(OLD_NAME_RENDERS)
        for text, want in OLD_NAME_RENDERS.items():
            got = [(viewer_path(h.replace("&amp;", "&"))[0], html.unescape(t) if not t.startswith("<code") else t, bool(soft))
                   for h, soft, t in FILE_A_RE.findall(r[text])]
            self.assertEqual(got, want, f"{text!r} -> {r[text]}")


PIN_CDP = TASK_CDP.split('// The chips in the conversation')[0] + r'''
async function main() {
  const {ch, ws} = await launch(), c = new Cdp(ws); await c.open();
  const out = {};
  try {
    const {targetId} = await c.send('Target.createTarget', {url:'about:blank'});
    const {sessionId} = await c.send('Target.attachToTarget', {targetId, flatten:true});
    const send = (m, p) => c.send(m, p, sessionId);
    await send('Page.enable', {});
    await send('Emulation.setDeviceMetricsOverride', {width:A.width || 1280, height:900, deviceScaleFactor:1, mobile:!!A.mobile});
    const ev = async expression => {
      const r = await send('Runtime.evaluate', {expression, returnByValue:true, awaitPromise:true});
      if (r.exceptionDetails) throw Error(JSON.stringify(r.exceptionDetails)); return r.result.value;
    };
    const until = async (expr, n=160) => { for (let i=0;i<n;i++) { try { if(await ev(expr)) return; } catch (e) {} await sleep(150); } throw Error('timeout '+expr+' '+await ev('document.querySelector("#msgs") && document.querySelector("#msgs").innerHTML.slice(-3000)')); };
    // Every request the page made for file facts (the resource timing buffer holds them all).
    const ASKED = `(performance.setResourceTimingBufferSize(5000), performance.getEntriesByType('resource').map(e => e.name).filter(u => /\\/api\\/files\\//.test(u)))`;
    const links = `[...document.querySelectorAll('#msgs a.file-link')].map(a => ({text:a.textContent, href:a.getAttribute('href'),
      title:a.getAttribute('title') || '', soft:a.classList.contains('file-soft'), found:a.classList.contains('file-found'),
      missing:a.classList.contains('file-missing'), alts:a.dataset.alts || '', written:a.dataset.written || ''}))`;
    await send('Page.navigate', {url:A.base+'/session?room='+A.room});
    await until(`(() => { const l = [...document.querySelectorAll('#msgs a.file-link')];
      return l.length >= ${A.want} && !l.some(a => a.dataset.alts) && ${ASKED}.length > 0; })()`);
    await sleep(1500);      // a link still waiting for the hub, or a loop of redraws, would show in this time
    out.links = await ev(links);
    out.text = await ev(`document.querySelector('#msgs').innerText`);
    out.asked = await ev(ASKED);
    // Each found link opens its file: what the file view reads for it.
    out.opens = await ev(`Promise.all([...document.querySelectorAll('#msgs a.file-link')].map(a =>
      fetch('/api/file?' + a.getAttribute('href').slice('/fileview?'.length), {cache:'no-store'}).then(r => r.status, () => 0)))`);
    if (A.redraw) {
      // The same message drawn again (a chat's redraw): named from what the page knows, nothing asked.
      const before = out.asked.length;
      out.redraw = await ev(`new Promise(res => { const d = document.createElement('div'); d.id = 'again';
        d.innerHTML = mdToHtml(${JSON.stringify(A.message)});
        document.body.appendChild(d);
        requestAnimationFrame(() => res([...d.querySelectorAll('a.file-link')].map(a => a.textContent))); })`);
      await sleep(1500);
      out.askedAfterRedraw = (await ev(ASKED)).length - before;
    }
    if (A.fileview) {
      // A document opened in the file view reads as written: its bare paths keep their words.
      await send('Page.navigate', {url:A.base + '/fileview?path=' + encodeURIComponent(A.cwd + '/' + A.fileview)});
      await until(`document.querySelector('.md a.file-link') && ${ASKED}.length > 0`);
      await sleep(1500);
      out.docLinks = await ev(`[...document.querySelectorAll('.md a.file-link')].map(a => a.textContent)`);
    }
    if (A.shot) {
      await ev(`document.querySelector('#msgs').scrollIntoView({block:'end'})`);
      const r = await send('Page.captureScreenshot', {format:'png'});
      require('fs').writeFileSync(A.shot, Buffer.from(r.data, 'base64'));
    }
  } finally { try {await c.send('Browser.close');} catch(e) {} ch.kill(); }
  console.log(JSON.stringify(out));
}
main().catch(e=>{console.error(e.stack||e);process.exit(1);});
'''


class ChatHub(Hub):
    """A throwaway hub with a task chat whose folder holds the files."""

    def serve(self, files: dict, message: str, want: int, **extra) -> dict:
        base = Path(self.tmp.name)
        for attr, val in [('load_live', lambda: []), ('_read_agent_session_files', lambda *a, **k: [])]:
            p = mock.patch.object(dashboard, attr, val); p.start(); self.addCleanup(p.stop)
        for attr, val in [('_agent_peer', lambda h: ''), ('log_message', lambda *a, **k: None)]:
            p = mock.patch.object(dashboard.Handler, attr, val); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(dashboard, 'SETTINGS_FILE', base / 'settings.json'); p.start(); self.addCleanup(p.stop)
        file_refs.forget_indexes(); self.addCleanup(file_refs.forget_indexes)
        readable_names.forget(); self.addCleanup(readable_names.forget)
        work = Path(dashboard.find_project(self.ed)['path']) / 'task-folder'
        for rel, body in files.items():
            fp = work / rel
            if rel.endswith('/'):
                fp.mkdir(parents=True, exist_ok=True)
                continue
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(body, encoding='utf-8')
        rid = self.room('Task chat', self.ed)
        full = chatroom.get_room(rid, public=False)
        full['cwd'] = str(work)
        chatroom.update_room(full)
        message = message.replace('{work_url}', quote(str(work))).replace('{work}', str(work))
        chatroom.post_message(rid, 'claude', message, to='user')
        server = ThreadingHTTPServer(('127.0.0.1', 0), dashboard.Handler)
        server.daemon_threads = True
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        args = {**chrome_profile.node_args(), 'tmp': str(base), 'base': 'http://127.0.0.1:' + str(server.server_port),
                'room': rid, 'cwd': str(work), 'want': want, 'message': message, **extra}
        script = base / 'chat_names_cdp.js'; script.write_text(PIN_CDP, encoding='utf-8')
        r = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding='utf-8', timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr[-4000:])
        got = json.loads(r.stdout.strip().splitlines()[-1])
        got['work'] = str(work)
        return got


OLD_FILES = {
    'Documents/#24 A Slack channel.md': 'No heading, an older name.\n',
    'Documents/#26 Old plan.md': '# The old plan\n\nText.\n',
    '#433 Clickable links.md': 'no heading\n',
}
OLD_MESSAGE = ('Relative: Documents/#24 A Slack channel.md here. '
               'Absolute: {work}/Documents/#26 Old plan.md here. '
               'Bare: #433 Clickable links.md here. '
               'URL: file://{work_url}/Documents/%2324%20A%20Slack%20channel.md here. '
               'Target: [the old plan](Documents/%2326%20Old%20plan.md) here. '
               'Code: `Documents/#26 Old plan.md` here.')


@unittest.skipUnless(NODE and CHROME, 'node and Chrome required')
class OldNamesOpenInChrome(ChatHub):
    """Pinned before step 4: every link to an older spaced/# name is found and opens its file."""

    def test_old_names_are_found_and_open(self):
        got = self.serve(OLD_FILES, OLD_MESSAGE, 6)
        work = got['work']
        paths = [viewer_path(l['href'])[0] for l in got['links']]
        self.assertEqual(paths, [
            'Documents/#24 A Slack channel.md',
            work + '/Documents/#26 Old plan.md',
            '#433 Clickable links.md',
            work + '/Documents/#24 A Slack channel.md',
            'Documents/#26 Old plan.md',
            'Documents/#26 Old plan.md',
        ], got['links'])
        for l in got['links']:
            self.assertFalse(l['missing'], l)
            self.assertFalse(l['soft'] and not l['found'], l)
        self.assertEqual(got['opens'], [200] * 6, got)
        # what the agent wrote stays readable, word for word, around the links
        for words in ('Relative: ', ' here. Absolute: ', ' here. Bare: ', ' here. Target: the old plan here. Code: '):
            self.assertIn(words, got['text'])


NAMED_FILES = {
    'notes/plan.md': '# The rollout plan\n\nText.\n',
    'notes/ED-25-no-heading-here.md': 'no heading here\n',
    'notes/ED-447-readable-file-names/': '',
    'tools/build.py': '# a comment, not a heading\nprint(1)\n',
    'readme.md': '# Read me\n\nSee notes/plan.md and notes/ED-447-readable-file-names/ first.\n',
    **OLD_FILES,
}
NAMED_MESSAGE = ('Heading: notes/plan.md here. '
                 'Plain: notes/ED-25-no-heading-here.md here. '
                 'Kept: [my words](notes/plan.md) here. '
                 'Missing: notes/not-yet.md here. '
                 'Folder: notes/ED-447-readable-file-names/ here. '
                 'Code: tools/build.py here. '
                 'Line: notes/plan.md:3 here. '
                 'Span: `notes/plan.md` here. '
                 'Abs: {work}/notes/plan.md here. '
                 'Old: Documents/#24 A Slack channel.md here. '
                 'Bare: #433 Clickable links.md here.')


@unittest.skipUnless(NODE and CHROME, 'node and Chrome required')
class BarePathsShowNames(ChatHub):
    """Step 4 in Chrome: the words each link shows, where it goes, and what the page asked."""

    def test_bare_paths_show_readable_names(self):
        got = self.serve(NAMED_FILES, NAMED_MESSAGE, 11, redraw=True, fileview='readme.md')
        work = got['work']
        seen = [(l['text'], viewer_path(l['href'])[0]) for l in got['links']]
        self.assertEqual(seen, [
            ('The rollout plan', 'notes/plan.md'),
            ('ED-25 no heading here', 'notes/ED-25-no-heading-here.md'),
            ('my words', 'notes/plan.md'),
            ('notes/not-yet.md', 'notes/not-yet.md'),
            ('ED-447 readable file names', 'notes/ED-447-readable-file-names/'),
            ('tools/build.py', 'tools/build.py'),
            ('notes/plan.md:3', 'notes/plan.md'),
            ('notes/plan.md', 'notes/plan.md'),
            ('The rollout plan', work + '/notes/plan.md'),
            ('#24 A Slack channel.md', 'Documents/#24 A Slack channel.md'),
            ('#433 Clickable links.md', '#433 Clickable links.md'),
        ], got['links'])
        by = {i: l for i, l in enumerate(got['links'])}
        # a named link's title is the path it opens; a kept one has no such title
        for i in (0, 1, 4, 8, 9, 10):
            self.assertEqual(by[i]['title'].split(' · ')[0], viewer_path(by[i]['href'])[0], by[i])
            self.assertEqual(by[i]['written'] != '', True, by[i])
        for i in (2, 5, 6, 7):
            self.assertFalse(by[i]['title'].startswith('notes/') or by[i]['title'].startswith('tools/'), by[i])
            self.assertEqual(by[i]['written'], '', by[i])
        self.assertTrue(by[3]['missing'], by[3])
        self.assertEqual(by[3]['title'], 'This file does not exist yet', by[3])
        # every file opens (a folder is opened by the file view as a folder, not by /api/file)
        self.assertEqual(got['opens'][:3] + got['opens'][5:], [200] * 9, got)
        # one request for the facts and the names; none for /api/files/names; nothing on a redraw
        self.assertEqual([u for u in got['asked'] if '/api/files/names' in u], [], got['asked'])
        # (a later one with "tail": false is the page's periodic recheck of the missing file)
        first = [u for u in got['asked'] if '/api/files/check' in u and '%22tail%22%3Afalse' not in u]
        self.assertEqual(len(first), 1, got['asked'])
        self.assertIn('%22names%22%3Atrue', first[0])
        self.assertEqual(got['askedAfterRedraw'], 0, got)
        self.assertEqual(got['redraw'], [t for t, _ in seen], got)
        # a document in the file view keeps its paths as written (only chat is named)
        self.assertEqual(got['docLinks'], ['notes/plan.md', 'notes/ED-447-readable-file-names/'], got)
        # the words around the links stay as written
        for words in ('Heading: ', ' here. Plain: ', ' here. Kept: my words here. Missing: ', ' here. Bare: '):
            self.assertIn(words, got['text'])


class FilesCheckNames(Hub):
    """The hub's half: /api/files/check answers names only when asked for them."""

    def test_names_ride_on_the_check(self):
        readable_names.forget(); self.addCleanup(readable_names.forget)
        work = Path(dashboard.find_project(self.ed)['path']) / 'task-folder'
        (work / 'notes' / 'ED-447-readable-file-names').mkdir(parents=True)
        (work / 'notes' / 'plan.md').write_text('# The rollout plan\n', encoding='utf-8')
        (work / 'notes' / 'ED-25-no-heading-here.md').write_text('text\n', encoding='utf-8')
        (work / 'tools').mkdir()
        (work / 'tools' / 'build.py').write_text('# not a heading\n', encoding='utf-8')
        ctx = [['', str(work)]]
        items = [[p, 0] for p in ('notes/plan.md', 'notes/ED-25-no-heading-here.md', 'notes/ED-447-readable-file-names/',
                                  'tools/build.py', 'notes/gone.md', '')]
        plain = dashboard.files_check({'ctx': ctx, 'items': items})
        # "fix" (#450): no link here opens another path
        self.assertEqual(plain, {'there': [True, True, True, True, False, False], 'fix': [''] * 6})
        named = dashboard.files_check({'ctx': ctx, 'items': items, 'names': True})
        self.assertEqual(named['there'], plain['there'])
        self.assertEqual(named['names'], ['The rollout plan', 'ED-25 no heading here', 'ED-447 readable file names',
                                          None, None, None])
        # a path this person may not read is not named, though it is there
        with mock.patch.object(dashboard, 'session_folder_ok', lambda p: False), \
                mock.patch.object(dashboard, 'PROJECTS_ROOT', Path('/nonexistent-root')), \
                mock.patch.object(dashboard, 'load_projects', lambda: []):
            self.assertEqual(dashboard.files_check({'ctx': ctx, 'items': items, 'names': True})['names'], [None] * 6)

    def test_names_cost_no_access_reads_per_link(self):
        # the access roots are read once per batch, names or not (review 1)
        work = Path(dashboard.find_project(self.ed)['path']) / 'task-folder'
        (work / 'notes').mkdir(parents=True)
        for i in range(200):
            (work / 'notes' / f'n{i}.md').write_text(f'# Note {i}\n', encoding='utf-8')
        q = {'ctx': [['', str(work)]], 'items': [[f'notes/n{i}.md', 0] for i in range(200)]}
        calls = []
        real = dashboard.load_projects
        with mock.patch.object(dashboard, 'load_projects', lambda: calls.append(1) or real()):
            dashboard.files_check(q)
            n0 = len(calls)
            named = dashboard.files_check({**q, 'names': True})
        self.assertEqual(len(calls) - n0, n0, 'a named batch reads the projects as often as a plain one')
        self.assertLessEqual(n0, 2)        # once for the access roots, once for the room's places
        self.assertEqual(named['names'], [f'Note {i}' for i in range(200)])


if __name__ == '__main__':
    unittest.main()

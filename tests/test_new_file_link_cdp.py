"""A file written after the page loaded opens at once from its chat link
(#476, P533): never "no longer exists" until the project is switched.

The Workspace keeps each folder's listing; a view nobody is looking at (its
Files tree hidden) is not re-read. A link click opens the file on the hub's
word (/api/file/version), but the tab was then checked against the folder's
old listing, which did not have the file yet, and the panel said the file
was gone. Switching project and back re-read the listings.

In headless Chrome over CDP, against a hub in a thread (test_tool_strip's),
with the project's Files tree off screen (not polled) and its folders read
before the files are written:

* a new file in the project's folder, in its Documents, and in a sub-folder
  that did not exist (its listing said 404), each linked in the PO's chat:
  a click opens a panel that shows the file, not "no longer exists";
* a file written again in place, its panel already open: the click shows the
  new words, not the old copy;
* a new file in a task's folder, from that task's link: the same;
* a link to a file that is truly not there still opens no panel.

Skipped without Node or Chrome.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import subprocess
import time
import unittest
from pathlib import Path

import chatroom
import dashboard
from tests.test_page_update import CHROME
from tests.test_tool_strip import NODE, start_hub
from tests import chrome_profile
from tests.test_chat_file_link_cdp import CDP_JS as _BASE

# The launch and the Cdp class of test_chat_file_link_cdp.py, then this flow.
CDP_JS = _BASE.split("const out = {};")[0] + r"""
const out = {};
const readline = require('readline');
const lines = readline.createInterface({ input: process.stdin });
const queue = [], waiters = [];
lines.on('line', l => { const w = waiters.shift(); if (w) w(l); else queue.push(l); });
const nextLine = () => queue.length ? Promise.resolve(queue.shift()) : new Promise(r => waiters.push(r));
async function step(name) { console.log('STEP ' + name); const l = await nextLine(); if (l.trim() !== 'go') throw new Error('handshake ' + l); }
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  try {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    const S = (m, p) => c.send(m, p, sessionId);
    await S('Page.enable'); await S('Runtime.enable');
    await S('Emulation.setDeviceMetricsOverride', { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    const evalIn = async (expr) => { const r = await S('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const soon = async (expr, ms) => { try { return await until(expr, ms); } catch (e) { return false; } };
    const FR = 'document.querySelector("#po-panel iframe.po-session:not([hidden])")';
    const linkAt = end => evalIn(`(() => { const f = ${FR}, d = f.contentDocument;
      const a = [...d.querySelectorAll('a.file-link:not(.file-missing)')].find(x => x.textContent.trim().endsWith(${JSON.stringify(end)}));
      if (!a) throw new Error('no link ' + ${JSON.stringify(end)});
      a.scrollIntoView({ block: 'center' });
      const r = a.getClientRects()[0], o = f.getBoundingClientRect();   // a long path wraps: its first line
      return [o.left + r.left + Math.min(r.width / 2, 20), o.top + r.top + r.height / 2]; })()`);
    // Where the link is once the chat has stopped moving (a new message scrolls it).
    const still = async end => { let a = await linkAt(end);
      for (let i = 0; i < 30; i++) { await sleep(250); const b = await linkAt(end); if (b[0] === a[0] && b[1] === a[1]) return b; a = b; }
      return a; };
    const click = async end => { const [x, y] = await still(end);
      await S('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y }); await sleep(400);
      for (const type of ['mousePressed', 'mouseReleased']) await S('Input.dispatchMouseEvent', { type, x, y, button: 'left', buttons: 1, clickCount: 1 }); };
    // What the page shows for a file: its tab says missing, its panel says gone,
    // its viewer has the words.
    const VIEW = room => `pdFileLinkView(${JSON.stringify(room || '')})`;
    const state = async (room, path, words) => {
      const P = JSON.stringify(path);
      const opened = await soon(`(() => { const v = ${VIEW(room)}; return !!v && v.tabs.some(x => wsSame(x.path, ${P})); })()`, 8000);
      const shows = opened && await soon(`(() => { const v = ${VIEW(room)}, f = v.frames.get(wsNorm(${P}));
        const d = f && f.contentDocument; return !!d && !!d.body && d.body.innerText.includes(${JSON.stringify(words)}); })()`, 8000);
      const rest = await evalIn(`(() => { const v = ${VIEW(room)}, t = v && v.tabs.find(x => wsSame(x.path, ${P}));
        const P = v && v.panels && v.panels.get(wsNorm(${P}));
        return { missing: t ? !!t.missing : null, gone: !!(P && P.el.querySelector('.wsp-gone')) }; })()`);
      return { opened, shows: !!shows, ...rest };
    };

    await S('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;' });
    await S('Page.navigate', { url: A.base + '/' });
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 1', 30000);
    await until('window.ensBooted === true', 30000);
    await evalIn(`(() => { ['cd-tool-strip', 'cd-tool-open', 'cd-ws-panels', 'cd-chat-panels'].forEach(k => localStorage.removeItem(k));
      SELECTED_PROJECT = ${JSON.stringify(A.proj)}; PROJECT_TAB = 'tasks'; renderRows(); return 0; })()`);
    await until('document.body.classList.contains("po-dock") && !!PD.dock && !!' + FR, 30000);
    await until(`(() => { const d = ${FR}.contentDocument; return !!d && d.querySelectorAll('a.file-link').length >= 1; })()`, 30000);
    await until(`!!${VIEW('')}`, 30000);
    // Nobody looks at the Files tree: its listings are not re-read.
    await evalIn('wsOnScreen = () => false; 0');
    // The folders as the tree read them before the files were written.
    await evalIn(`(async () => { const v = ${VIEW('')};
      for (const d of ${JSON.stringify([A.home, A.docs, A.sub])}) await wsFetchDir(v, d); return 0; })()`);
    out.listed = await evalIn(`(() => { const v = ${VIEW('')}; return ${JSON.stringify([A.home, A.docs, A.sub])}.map(d => { const c = v.dirs.get(d); return c ? (c.error ? 'error:' + c.error.slice(0, 20) : c.entries.length) : null; }); })()`);
    // OLD.md open in its panel, its first words shown.
    await evalIn(`(() => { wsOpenTabAt(${VIEW('')}, ${JSON.stringify(A.old)}, 0); return 0; })()`);
    out.oldBefore = await state('', A.old, 'first words');
    await step('written');   // the hub writes the files and posts the links

    await until(`(() => { const d = ${FR}.contentDocument; return [...d.querySelectorAll('a.file-link:not(.file-missing)')].some(a => a.textContent.trim().endsWith('NEW-SUB.md')); })()`, 30000);
    await sleep(500);
    for (const [k, end, path, words] of [['root', 'NEW-ROOT.md', A.root_file, 'root words'], ['doc', 'NEW-DOC.md', A.doc_file, 'doc words'],
                                          ['sub', 'NEW-SUB.md', A.sub_file, 'sub words'], ['old', 'OLD.md', A.old, 'second words']]) {
      await click(end);
      out[k] = await state('', path, words);
    }
    // Not there at all: no panel.
    const gh = `FileLinks.href(${JSON.stringify(A.home + '/GONE.md')})`;
    await evalIn(`pdFileLinkAsk(${gh})`); await sleep(800);
    out.goneClick = await evalIn(`pdOpenFileLink(${gh})`);
    await sleep(800);
    out.goneOpened = await evalIn(`${VIEW('')}.tabs.some(x => /GONE\\.md$/i.test(x.path))`);

    // A task's chat: its own Files, its folder read before the file is written.
    await evalIn(`(() => { const r = ALL_ROWS.find(x => x.roomId === ${JSON.stringify(A.task)}); openDetail(r.sessionId); return 0; })()`);
    await until(`pdTaskWanted() && !!pdById('detail-panel') && !!pdById('detail-panel')._panes && !!pdById('detail-panel')._panes.workspace`, 20000);
    const th = `FileLinks.href(${JSON.stringify(A.task_file)}, { room: ${JSON.stringify(A.task)} })`;
    await evalIn(`pdOpenFileLink(${th})`);   // mounts the task's Files (hidden); the file is not there yet
    await until(`(() => { const v = ${VIEW(A.task)}; return !!v && v.ctx.kind === 'task'; })()`, 20000);
    await evalIn(`(async () => { await wsFetchDir(${VIEW(A.task)}, ${JSON.stringify(A.task_dir)}); return 0; })()`);
    await step('task-written');
    await evalIn(`(() => { PD_FL.clear(); pdFileLinkAsk(${th}); return 0; })()`);
    await sleep(800);
    out.taskOpened = await evalIn(`pdOpenFileLink(${th})`);
    out.task = await state(A.task, A.task_file, 'task words');
    out.exceptions = c.errors.map(e => (e.exceptionDetails && (e.exceptionDetails.exception && e.exceptionDetails.exception.description || e.exceptionDetails.text)) || '');
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  console.log('OUT ' + JSON.stringify(out));
  lines.close(); process.stdout.write('', () => process.exit(0));   // stdin would keep Node running
}
main().catch(e => { console.error(e && e.stack || e, JSON.stringify(out).slice(0, 3000)); process.exit(1); });
"""


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class NewFileLink(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        start_hub(cls, prefix="ens-nfl-")
        home = next(f.parent for f in cls.root.rglob("README.md") if "Motors" in f.read_text(encoding="utf-8"))
        docs, task_dir = home / "Documents", home / "task-notes"
        docs.mkdir(exist_ok=True)
        task_dir.mkdir()
        old = home / "OLD.md"
        old.write_text("# Old\n\nfirst words\n", encoding="utf-8")
        f = {"root_file": home / "NEW-ROOT.md", "doc_file": docs / "NEW-DOC.md", "sub_file": docs / "new-sub" / "NEW-SUB.md",
             "task_file": task_dir / "NEW-TASK.md"}
        pj = next(p for p in dashboard.load_projects() if p["id"] == cls.proj)
        po = dashboard.project_po_room(pj)
        chatroom.post_message(po["id"], "claude", "Earlier: " + f"`{home / 'README.md'}`", to="user")
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "proj": cls.proj, "task": cls.task, "home": str(home), "docs": str(docs), "sub": str(docs / "new-sub"),
                "task_dir": str(task_dir), "old": str(old), **{k: str(v) for k, v in f.items()}}
        script = Path(cls.tmp.name) / "nfl_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        p = subprocess.Popen([NODE, str(script), json.dumps(args)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, encoding="utf-8")
        got, deadline = None, time.time() + 300
        try:
            for line in p.stdout:
                line = line.strip()
                if line == "STEP written":
                    f["root_file"].write_text("# Root\n\nroot words\n", encoding="utf-8")
                    f["doc_file"].write_text("# Doc\n\ndoc words\n", encoding="utf-8")
                    f["sub_file"].parent.mkdir()
                    f["sub_file"].write_text("# Sub\n\nsub words\n", encoding="utf-8")
                    time.sleep(1.1)   # another second: a version of its own
                    old.write_text("# Old\n\nsecond words, written again\n", encoding="utf-8")
                    chatroom.post_message(po["id"], "claude", "\n".join(
                        f"- `{x}`" for x in (f["root_file"], f["doc_file"], f["sub_file"], old, home / "GONE.md")), to="user")
                    p.stdin.write("go\n"); p.stdin.flush()
                elif line == "STEP task-written":
                    f["task_file"].write_text("# Task\n\ntask words\n", encoding="utf-8")
                    p.stdin.write("go\n"); p.stdin.flush()
                elif line.startswith("OUT "):
                    got = json.loads(line[4:])
                if time.time() > deadline:
                    break
        finally:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()
        err = p.stderr.read()
        assert p.returncode == 0 and got is not None, err[-4000:]
        cls.got = got
        if os.environ.get("ENSEMBLE_NFL_PRINT"):
            print(json.dumps(got, indent=1))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def assertShown(self, key):
        self.assertEqual(self.got[key], {"opened": True, "shows": True, "missing": False, "gone": False}, self.got)

    def test_the_folders_were_read_before_the_files_were_written(self):
        listed = self.got["listed"]
        self.assertIsInstance(listed[0], int, listed)
        self.assertIsInstance(listed[1], int, listed)
        self.assertTrue(str(listed[2]).startswith("error:404"), listed)
        self.assertEqual(self.got["oldBefore"], {"opened": True, "shows": True, "missing": False, "gone": False})

    def test_a_new_file_in_the_project_s_folder_opens(self):
        self.assertShown("root")

    def test_a_new_file_in_documents_opens(self):
        self.assertShown("doc")

    def test_a_new_file_in_a_new_sub_folder_opens(self):
        self.assertShown("sub")

    def test_a_file_written_again_shows_its_new_words(self):
        self.assertShown("old")

    def test_a_new_file_in_a_task_s_folder_opens(self):
        self.assertIs(self.got["taskOpened"], True)
        self.assertShown("task")

    def test_a_file_truly_not_there_opens_no_panel(self):
        self.assertIs(self.got["goneOpened"], False)

    def test_no_exceptions(self):
        self.assertEqual(self.got["exceptions"], [])


if __name__ == "__main__":
    unittest.main()

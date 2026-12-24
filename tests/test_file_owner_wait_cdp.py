"""The file page while the hub has not read a file's chat yet (ED-523), in a
real browser: on 409 ``threads_not_read`` only, it asks again every 2 s for at
most 30 s, one request at a time, with "Finding…" and no Send meanwhile.

* not ready, then ready: the place appears; a comment being typed keeps its
  text, caret and focus;
* never ready: after 30 s the failure of before, and no more asking;
* another file opened: the first is asked for no more, and its answer never
  lands on the second; a tab behind another asks nothing until it is shown;
* asked again for another conversation: no Send to the one before.

Skipped without Node or Chrome.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import dashboard  # noqa: E402
import test_file_owner_cdp as base_cdp  # noqa: E402
from test_page_update import CHROME, NODE  # noqa: E402
from tests import chrome_profile  # noqa: E402

CDP_JS = base_cdp.CDP_JS.split("async function main() {")[0] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {}, set = (p, name, mode) => p.ev(`fetch('/__mode?name=${name}&mode=${mode}').then(r => r.ok)`);
  const asked = async (p, name) => (await p.ev(`fetch('/__asked').then(r => r.json())`))[name] || [];
  const askedFor = (p, name, n) => p.until(`fetch('/__asked').then(r => r.json()).then(a => (a['${name}'] || []).length >= ${n})`);
  const ready = async () => {
    const p = await page(c);
    await p.go(A.url.ready); await p.ev(ADD);
    await askedFor(p, 'ready.md', 2);
    out.waiting = await p.ev(TRAY);
    // Typed in the composer while it waits, the caret in the middle.
    await p.ev(`(() => { openComposer({ start: -1, end: -1, quote: '' }); const t = document.querySelector('.cmt-note'); window.T = t; t.value = 'half a thought'; t.setSelectionRange(4, 6); return 1; })()`);
    await set(p, 'ready.md', 'ok');
    await p.until(`DEST_STATE === 'ok'`);
    out.ready = await p.ev(TRAY);
    out.typed = await p.ev(`(() => { const t = document.querySelector('.cmt-note'); return { same: t === window.T, focus: document.activeElement === t, value: t.value, sel: [t.selectionStart, t.selectionEnd] }; })()`);
    // Another conversation on screen, its chat not read: nothing goes to the one before.
    await set(p, 'ready.md', 'notread');
    await p.ev(`loadDest(), 1`);
    await p.until(`DEST_STATE === 'pending'`);
    out.again = await p.ev(TRAY); out.againRoom = await p.ev(`DEST.room`);
    await set(p, 'ready.md', 'ok');
    await p.until(`DEST_STATE === 'ok'`);
    out.quiet = [(await asked(p, 'ready.md')).length];
    await sleep(5000);
    out.quiet.push((await asked(p, 'ready.md')).length);
    await p.close();
  };
  const never = async () => {
    const p = await page(c);
    const t = Date.now();
    await p.go(A.url.never); await p.ev(ADD);
    await p.until(`DEST_STATE === 'failed'`, 45000);
    out.neverMs = Date.now() - t;
    out.never = await p.ev(TRAY);
    out.neverAsked = await asked(p, 'never.md');
    await sleep(5000);
    out.neverAfter = (await asked(p, 'never.md')).length;
    await p.close();
  };
  const switched = async () => {
    const p = await page(c);
    await p.go(A.url.first);
    await askedFor(p, 'first.md', 1);
    await p.go(A.url.second);        // the same tab, another file, while the first waits
    await p.ev(ADD);
    await p.until(`DEST_STATE === 'ok'`);
    const n = (await asked(p, 'first.md')).length;
    await set(p, 'first.md', 'ok');
    out.second = await p.ev(TRAY);
    await sleep(5000);
    out.secondAfter = await p.ev(TRAY);
    out.firstAsked = [n, (await asked(p, 'first.md')).length];
    // A dashboard tab behind another.
    await p.ev(`(() => { const f = document.createElement('iframe'); f.id = 'tab'; f.src = ${JSON.stringify(A.url.tab)}; document.body.appendChild(f); return 1; })()`);
    await askedFor(p, 'tab.md', 1);
    await p.ev(`document.getElementById('tab').inert = true, 1`);
    await sleep(500);
    const b = (await asked(p, 'tab.md')).length;
    await sleep(5000);
    out.behind = [b, (await asked(p, 'tab.md')).length];
    await set(p, 'tab.md', 'ok');
    await p.ev(`document.getElementById('tab').inert = false, 1`);
    await p.until(`document.getElementById('tab').contentWindow.eval('DEST_STATE') === 'ok'`);
    out.shown = true;
    // Any other failure is said at once, as before.
    await p.go(A.url.boom); await p.ev(ADD);
    await p.until(`DEST_STATE === 'failed'`);
    await sleep(3000);
    out.boom = (await asked(p, 'boom.md')).length;
    await p.close();
  };
  try { await Promise.all([ready(), never(), switched()]); } finally { ch.kill(); }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def answer(name: str) -> dict:
    room = "room-" + name.split(".")[0]
    return {"path": "", "owner": {"room": room}, "opener": None, "room": room, "thread": "", "gone": [], "share": None,
            "choices": [{"room": room, "kind": "po", "name": "PO of " + name, "why": "po"}]}


@unittest.skipUnless(NODE and CHROME, "node and Chrome are needed")
class WaitsForTheChat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-fow-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        names = ["ready.md", "never.md", "first.md", "second.md", "tab.md", "boom.md"]
        for n in names:
            (base / n).write_text("# A file\n\nSome words.\n", encoding="utf-8")
        modes = dict.fromkeys(names, "notread") | {"second.md": "ok", "boom.md": "boom"}
        asked: dict[str, list] = {}
        for p in (mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
                  mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None)):
            p.start()
            cls.addClassCleanup(p.stop)

        class Handler(dashboard.Handler):
            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if u.path == "/__asked":
                    return self._send_json(200, asked)
                if u.path == "/__mode":
                    modes[q["name"]] = q["mode"]
                    return self._send_json(200, {"ok": True})
                if u.path == "/api/file/owner":
                    name = Path(q["path"]).name
                    row = [time.monotonic(), 0.0]
                    asked.setdefault(name, []).append(row)
                    time.sleep(0.4)         # the hub waits a little for the chat itself
                    m = modes[name]
                    row[1] = time.monotonic()
                    if m == "ok":
                        return self._send_json(200, answer(name))
                    if m == "boom":
                        return self._send_json(503, {"error": "starting"})
                    return self._send_json(409, {"error": "threads_not_read"})
                super().do_GET()

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        b = f"http://127.0.0.1:{cls.server.server_address[1]}"
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name,
                "url": {n.split(".")[0]: f"{b}/fileview?path={quote(str(base / n))}" for n in names}}
        with mock.patch.object(dashboard, "workspace_access_ok", lambda *a, **k: True):
            out = subprocess.run([NODE, "-e", CDP_JS, json.dumps(args)], capture_output=True, encoding="utf-8", timeout=200)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def test_not_ready_then_ready(self):
        g = self.got
        self.assertIsNone(g["waiting"]["send"], g["waiting"])
        self.assertIn("Finding", g["waiting"]["none"])
        self.assertEqual(g["ready"]["title"], "Send to “PO of ready.md · main chat”")
        self.assertEqual(g["quiet"][0], g["quiet"][1], "answered: no more asking")

    def test_a_comment_being_typed_keeps_its_text_caret_and_focus(self):
        self.assertEqual(self.got["typed"], {"same": True, "focus": True, "value": "half a thought", "sel": [4, 6]})

    def test_no_send_to_the_conversation_before(self):
        self.assertIsNone(self.got["again"]["send"], self.got["again"])
        self.assertIn("Finding", self.got["again"]["none"])
        self.assertEqual(self.got["againRoom"], "")

    def test_never_ready_is_the_failure_of_before(self):
        g = self.got
        self.assertIsNone(g["never"]["send"])
        self.assertIn("Could not find", g["never"]["none"])
        self.assertTrue(g["never"]["copy"])
        self.assertTrue(25000 < g["neverMs"] < 34000, g["neverMs"])
        rows = g["neverAsked"]
        self.assertGreaterEqual(len(rows), 8)
        for a, b in zip(rows, rows[1:]):
            self.assertGreaterEqual(b[0] - a[1], 1.8, "one at a time, 2 s apart")
        self.assertEqual(g["neverAfter"], len(rows), "given up: no more asking")

    def test_another_file_opened_ends_the_wait_for_the_first(self):
        g = self.got
        self.assertEqual(g["second"]["title"], "Send to “PO of second.md · main chat”")
        self.assertEqual(g["secondAfter"], g["second"])
        self.assertEqual(g["firstAsked"][0], g["firstAsked"][1], "the first is asked for no more")

    def test_a_tab_behind_another_asks_nothing_until_shown(self):
        self.assertEqual(self.got["behind"][0], self.got["behind"][1])
        self.assertTrue(self.got["shown"])

    def test_any_other_failure_is_said_at_once(self):
        self.assertEqual(self.got["boom"], 1)


if __name__ == "__main__":
    unittest.main()

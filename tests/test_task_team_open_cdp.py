"""A task's chat opens with its Team activity shown (#466, GitHub issue 85).

Since #146 the hub's own traffic folds behind one "Team activity" row. That
suits the PO chat, where the person talks to the PO; a task's chat is almost
all that traffic, so there the fold hid the whole conversation. Now:

* a task's chat (a flat room) opens with its team activity in place, in time
  order, at the latest, the bar's Team activity pressed; its answer arrow and
  Latest land as before;
* the PO chat (a threaded room) still opens folded, one row per run;
* the person can fold a task's: the choice is kept for that task in this
  browser (``cd-chat-team:<room>``), over a new message and a reload, and
  showing it again forgets the key; the PO chats' one choice
  (``cd-chat-team``) is not touched.

In headless Chrome over CDP, against a hub in a thread serving a PO room and a
task room whose transcripts are files, at 1728 x 1117 and at 390 x 844 (touch).
Skipped without Node and Chrome.
"""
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
import points  # noqa: E402
import threads  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests.test_po_chat_clean import CDP_JS as _CLEAN_JS  # noqa: E402

NODE = shutil.which("node")

# Chrome's launch and the CDP client of tests/test_po_chat_clean.py.
CDP_JS = _CLEAN_JS[:_CLEAN_JS.index("async function main()")] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const page = async (w, h, mobile) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 1, mobile: !!mobile }, sessionId);
    if (mobile) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, sessionId);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const drawn = 'typeof CHAT_DRAWN !== "undefined" && CHAT_DRAWN && document.querySelectorAll("#msgs .msg[data-mid]").length >= 2';
    const go = async (room) => { await c.send('Page.navigate', { url: A.base + '/session?room=' + room }, sessionId); await sleep(300); await until(drawn, 30000); await sleep(600); };
    const reload = async () => { await c.send('Page.reload', {}, sessionId); await sleep(300); await until(drawn, 30000); await sleep(600); };
    return { evalIn, until, go, reload, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  // What the chat shows, and how much of the scroller's height messages fill.
  const view = p => p.evalIn(`(() => {
    const box = document.getElementById('msgs'), br = box.getBoundingClientRect();
    let fill = 0;
    for (const e of box.children) { const r = e.getBoundingClientRect(); fill += Math.max(0, Math.min(r.bottom, br.bottom) - Math.max(r.top, br.top)); }
    const btn = document.getElementById('team-all'), ph = document.querySelector('[data-phone-action="team-all"]');
    return { gaps: box.querySelectorAll('.msg-fold.gap').length, hubRows: box.querySelectorAll('.msg-fold.user.hub:not(.gap)').length,
      msgs: box.querySelectorAll('.msg[data-mid]').length, items: LAST_ITEMS ? LAST_ITEMS.length : 0,
      pressed: btn && !document.getElementById('chatbar').hidden ? btn.getAttribute('aria-pressed') : null,
      phone: ph ? ph.textContent : null, threaded: THREADED,
      atEnd: box.scrollTop + box.clientHeight >= box.scrollHeight - 50, fill: Math.round(100 * Math.min(fill, br.height) / br.height),
      keys: [localStorage.getItem('cd-chat-team'), localStorage.getItem('cd-chat-team:' + ROOM)] };
  })()`);
  try {
    for (const [w, h, mob] of [[1728, 1117, false], [390, 844, true]]) {
      const p = await page(w, h, mob);
      const o = {};
      // A task's chat, opened for the first time: everything in place.
      await p.go(A.task);
      o.taskOpen = await view(p);
      // The answer arrow lands on its passage; Latest goes back to the end.
      o.land = await p.evalIn(`(async () => {
        const a = document.querySelector('#msgs a.pt-link[data-ref-part="re:P1"]'); if (!a) return null; a.click();
        for (let i = 0; i < 40 && GOTO; i++) await new Promise(r => setTimeout(r, 100));
        await new Promise(r => setTimeout(r, 150));
        const el = document.querySelector('#msgs .landed');
        return { mid: el ? el.closest('.msg').dataset.mid : '', text: el ? el.textContent.slice(0, 20) : '' };
      })()`);
      o.latest = await p.evalIn(`(async () => { const box = document.getElementById('msgs'); box.scrollTop = 0; await new Promise(r => setTimeout(r, 200));
        toLatest(); await new Promise(r => setTimeout(r, 300)); return box.scrollTop + box.clientHeight >= box.scrollHeight - 50; })()`);
      // The PO chat still opens folded.
      await p.go(A.po);
      await p.until('!!document.querySelector("#msgs .msg-fold.gap")');
      o.poOpen = await view(p);
      // The person folds the task's: kept over a new message and a reload.
      await p.go(A.task);
      await p.evalIn('toggleTeam(); 0');
      await sleep(400);
      o.folded = await view(p);
      const n = o.folded.items;
      fs.appendFileSync(A.taskLog, A.more[w]);
      await p.until(`LAST_ITEMS && LAST_ITEMS.length > ${n}`, 30000);
      await sleep(600);
      o.afterNew = await view(p);
      await p.reload();
      o.afterReload = await view(p);
      // Shown again: the key goes, and it opens shown.
      await p.evalIn('toggleTeam(); 0');
      await sleep(400);
      o.shownAgain = await view(p);
      await p.reload();
      o.shownReload = await view(p);
      // The next width starts from an empty store.
      out[w] = o;
      await p.evalIn('localStorage.clear(); 0');
      await p.close();
    }
  } finally {
    try { await c.send('Browser.close'); } catch (e) {}
    ch.kill();
  }
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def _turn(sid: str, role: str, text: str, at: float, stop: str = "end_turn") -> dict:
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".000Z"
    if role == "user":
        return {"type": "user", "timestamp": ts, "sessionId": sid, "message": {"role": "user", "content": text}}
    return {"type": "assistant", "timestamp": ts, "sessionId": sid,
            "message": {"role": "assistant", "stop_reason": stop, "content": [{"type": "text", "text": text}]}}


def _lines(sid: str, t0: float, ask: str) -> list[dict]:
    return [
        _turn(sid, "user", "[rotation] You carry on from the handover. Read TASK-HANDOVER.md.", t0),
        _turn(sid, "assistant", "Read the handover; carrying on with the login fix.", t0 + 5),
        _turn(sid, "user", "[digest] Progress digest\n\n#5 is still running.", t0 + 10),
        _turn(sid, "assistant", "Committed the retry and asked for a review.", t0 + 15),
        _turn(sid, "user", "[report] completed from task 'Review' (room-task9, codex): ## Verdict\n\nApproved.", t0 + 20),
        _turn(sid, "assistant", "The review passed; reporting it.", t0 + 25),
        _turn(sid, "user", ask, t0 + 30),
        _turn(sid, "assistant", "Re P1: yes, the retry is in and tested.", t0 + 40),
        _turn(sid, "user", "[digest] Progress digest\n\nNo change.", t0 + 50),
        _turn(sid, "assistant", "Waiting for the merge.", t0 + 55),
    ]


@unittest.skipUnless(NODE and CHROME, "node and Chrome are needed")
class TaskChatOpensShown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-team-open-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        root = base / "EnsembleProjects"
        root.mkdir()
        tdir = base / "transcripts" / "C--x"
        tdir.mkdir(parents=True)
        (base / "cs").mkdir()
        po_id = {}
        cls.patches = [
            mock.patch.object(dashboard, "PROJECTS_ROOT", root),
            mock.patch.object(dashboard, "DASHBOARD_DIR", state),
            mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
            mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
            mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
            mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
            mock.patch.object(dashboard, "HOME", base),
            mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
            mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
            mock.patch.object(dashboard, "operator_name", return_value="sam"),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            # The PO's room is threaded (a PO chat); the task's is flat.
            mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid == po_id.get("id")),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)
        points._CACHE.clear(); points._SYNCED.clear(); points._SCANNED.clear(); points._ADOPT_SEEN.clear()
        ok, proj, _ = dashboard.register_project("Motors")
        assert ok, proj
        t0 = time.time() - 3600
        rooms = {}
        for name, sid, role in (("po", "po-sid", "Product owner"), ("task", "t-sid", "engineer")):
            r = chatroom.create_room(name, [{"identity": "claude", "agent": "claude", "role": role, "sessionId": sid}])
            r = chatroom.get_room(r["id"], public=False)
            r["mode"] = "solo"
            chatroom.update_room(r)
            dashboard.assign_session_project(r["id"], proj["id"])
            r = chatroom.get_room(r["id"], public=False)
            ask, ids = points.take(r, "Is the retry in?", key="k-" + name, now=t0 + 29, sid=sid)
            assert ids == ["P1"], ids
            log = tdir / f"{sid}.jsonl"
            log.write_text("".join(json.dumps(x) + "\n" for x in _lines(sid, t0, ask)), encoding="utf-8")
            points.sync(r["id"], force=True)
            rooms[name] = (r["id"], log)
        po_id["id"] = rooms["po"][0]
        ok, why = dashboard.set_project_po(proj["id"], rooms["po"][0])
        assert ok, why
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        now = time.time()
        more = {w: "".join(json.dumps(x) + "\n" for x in [
            _turn("t-sid", "user", f"[digest] Progress digest\n\nStill no change ({w}).", now - 60 + k),
            _turn("t-sid", "assistant", f"Still waiting for the merge ({w}).", now - 55 + k)]) for k, w in enumerate((1728, 390))}
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "po": rooms["po"][0], "task": rooms["task"][0], "taskLog": str(rooms["task"][1]), "more": more}
        script = base / "task_team_open_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=300)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _both(self):
        for w in ("1728", "390"):
            yield w, self.got[w]

    def test_a_task_chat_opens_with_its_team_activity_in_place(self):
        for w, o in self._both():
            with self.subTest(width=w):
                v = o["taskOpen"]
                self.assertFalse(v["threaded"])
                self.assertEqual(v["gaps"], 0, "no Team activity row folds the task's conversation")
                self.assertGreaterEqual(v["hubRows"], 3, "the hub's lines show in place")
                self.assertTrue(v["atEnd"], "it opens at the latest")
                self.assertEqual(v["keys"], [None, None], "a first opening stores nothing")
                if w == "1728":
                    self.assertEqual(v["pressed"], "true")
                else:
                    self.assertEqual(v["phone"], "Team activity: shown")

    def test_the_arrows_and_latest_still_land(self):
        for w, o in self._both():
            with self.subTest(width=w):
                self.assertTrue(o["land"] and o["land"]["mid"], o["land"])
                self.assertTrue(o["land"]["text"].startswith("Re P1"), o["land"])
                self.assertTrue(o["latest"])

    def test_the_po_chat_still_opens_folded(self):
        for w, o in self._both():
            with self.subTest(width=w):
                v = o["poOpen"]
                self.assertTrue(v["threaded"])
                self.assertGreater(v["gaps"], 0)
                self.assertEqual(v["hubRows"], 0)
                self.assertEqual(v["keys"][0], None, "the PO chats' choice is untouched")

    def test_a_fold_is_kept_over_a_new_message_and_a_reload(self):
        for w, o in self._both():
            with self.subTest(width=w):
                self.assertGreater(o["folded"]["gaps"], 0)
                self.assertEqual(o["folded"]["hubRows"], 0)
                self.assertEqual(o["folded"]["keys"], [None, "0"])
                self.assertGreater(o["afterNew"]["items"], o["folded"]["items"], "the new message arrived")
                self.assertGreater(o["afterNew"]["gaps"], 0, "a new message does not flip it back")
                self.assertEqual(o["afterNew"]["hubRows"], 0)
                self.assertGreater(o["afterReload"]["gaps"], 0, "a reload keeps it folded")
                self.assertEqual(o["afterReload"]["hubRows"], 0)
                self.assertEqual(o["shownAgain"]["gaps"], 0)
                self.assertEqual(o["shownAgain"]["keys"], [None, None], "shown is the default: no key")
                self.assertEqual(o["shownReload"]["gaps"], 0)

    def test_how_much_of_the_chat_messages_fill(self):
        # Printed for the report: the scroller's height filled, folded and shown.
        for w, o in self._both():
            with self.subTest(width=w):
                print(f"\n[#466] {w}px: shown {o['taskOpen']['fill']}% of the chat's height, "
                      f"folded {o['folded']['fill']}%", file=sys.stderr)
                self.assertGreaterEqual(o["taskOpen"]["fill"], o["folded"]["fill"])


if __name__ == "__main__":
    unittest.main()

"""P547 step 3 (#488): the board listens instead of asking. A copy of the hub
with its real server class, and a real Chrome: an idle board asks almost
nothing, each kind of change shows, ten tabs hold one line, the line lost and
found again, a browser without SharedWorker.

    python3 -m unittest tests.test_live_line_cdp
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import collections
import contextlib
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import change_watch  # noqa: E402
import changes  # noqa: E402
import chatroom  # noqa: E402
import dashboard as d  # noqa: E402
import usage  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.live_browser import NODE, Browser  # noqa: E402
from tests.test_tool_strip import start_hub  # noqa: E402

IDLE_S = 45
NO_WORKER = "delete window.SharedWorker;"
# The tab is shown until the test hides it: headless Chrome shows only the newest.
HIDE = """(() => { let hid = false;
  Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => hid });
  window.__setHidden = h => { hid = !!h; document.dispatchEvent(new Event('visibilitychange')); }; })();"""


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
class LiveLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        start_hub(cls, prefix="ens-488-")
        cls.asked = []              # (time, path, asked by a chat) of every GET
        cls.refuse = False
        get, events = d.Handler.do_GET, d.Handler._handle_events

        def do_GET(h):
            cls.asked.append((time.monotonic(), h.path.split("?")[0], "/session" in (h.headers.get("Referer") or "")))
            return get(h)

        def handle_events(h, told):
            if cls.refuse:
                h._send_json(503, {"error": "too_many_streams"})
                return
            events(h, told)

        # This machine's own Claude sessions are not the copy's.
        for p in (mock.patch.object(d.Handler, "do_GET", do_GET),
                  mock.patch.object(d.Handler, "_handle_events", handle_events),
                  mock.patch.object(d.attention, "_claude_status_by_session", lambda *a, **k: {})):
            p.start()
            cls.addClassCleanup(p.stop)
        cls.hub = d.HubServer(("127.0.0.1", 0), d.Handler)
        threading.Thread(target=cls.hub.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.hub.server_close)
        cls.addClassCleanup(cls.hub.shutdown)
        cls.url = f"http://127.0.0.1:{cls.hub.server_address[1]}/"
        cls.b = Browser(cls.tmp.name)
        cls.addClassCleanup(cls.b.quit)

    def open(self, before=""):
        t = self.b.tab(self.url, before)
        self.addCleanup(self.b.close, t)
        self.b.until(t, "window.ensBooted === true && HubLine.live", 40)
        return t

    def board(self, since):
        """What the boards asked since then, by path."""
        return collections.Counter(p for at, p, chat in self.asked
                                   if at >= since and not chat and p.startswith("/api/") and p != "/api/events")

    @contextlib.contextmanager
    def line_down(self):
        type(self).refuse = True
        changes.close_streams()
        try:
            yield
        finally:
            type(self).refuse = False

    def test_an_idle_board_asks_almost_nothing(self):
        self.open()
        time.sleep(15)                  # past the first reads
        t = time.monotonic()
        time.sleep(IDLE_S)
        got = self.board(t)
        print(f"idle for {IDLE_S} s: {dict(got)}", file=sys.stderr)
        self.assertLessEqual(sum(got.values()), 6, got)

    def test_each_kind_of_change_shows(self):
        t = self.open()
        b = self.b
        self.assertEqual(b.ev(t, "HubLine.via"), "worker")
        time.sleep(6)                   # the first reads: what follows is read because it was told
        row = f"ALL_ROWS.find(r => r.roomId === '{self.task}')"
        took = {}

        def shows(what, do, js, s):
            do()
            took[what] = round(b.until(t, js, s), 1)

        shows("a task renamed", lambda: chatroom.patch_room(self.task, title="Brakes are quiet"),
              f"{row}.title === 'Brakes are quiet' || ({row}.label || '').includes('quiet') "
              "|| document.querySelector('#view').textContent.includes('Brakes are quiet')", 8)
        new = []
        shows("a new task", lambda: new.append(chatroom.create_room("Fresh work", [
            {"identity": "claude", "agent": "claude", "cwd": str(self.root)}])["id"]),
              "ALL_ROWS.some(r => (r.title || r.label || '').includes('Fresh work'))", 8)
        self.addCleanup(chatroom.delete_room, new[0])
        shows("a message", lambda: chatroom.post_message(self.task, "claude", "They are quiet now.", to="user"),
              f"Date.now() / 1000 - {row}.lastActivity < 60 || JSON.stringify({row}).includes('They are quiet now')", 8)
        shows("a project renamed", lambda: d.rename_project(self.plain, "Plainer"),
              f"PROJECTS.projects.some(p => p.id === '{self.plain}' && p.name === 'Plainer')", 10)
        shows("a setting", lambda: d.save_settings({**d.load_settings(), "theme": "dark"}),
              "document.documentElement.dataset.theme === 'dark'", 10)
        with usage._LOCK:
            was = usage._STATE.get("plans")
            usage._STATE["plans"] = {"claude": {"name": "T488"}}
        self.addCleanup(usage._STATE.__setitem__, "plans", was)
        # Its least gap is 30 s, as before.
        shows("a usage reading", lambda: changes.note("usage"), "JSON.stringify(USAGE.plans || {}).includes('T488')", 40)
        b.until(t, "!!ensUpd.pages && !ensUpd.pending", 40)     # its first read is behind it
        with mock.patch.object(d, "page_stamps", lambda: {"index": "another"}):
            # The watcher looks at the page files every 15 s, the page asks at most every 30 s.
            shows("a new page on disk", lambda: None, "ensUpd.pending || ensUpd.pages && ensUpd.pages.index === 'another'", 55)
        print(f"seconds until each change showed: {took}", file=sys.stderr)

    def test_a_change_counted_by_nobody_but_the_watcher(self):
        """An agent's transcript, and what needs the person by the clock."""
        t = self.open()
        time.sleep(6)
        at = time.monotonic()
        stats = d.transcript_stats()
        with mock.patch.object(d, "transcript_stats", lambda *a, **k: {**stats, "s488": (1, 1)}):
            self.wait_for(lambda: self.board(at)["/api/sessions"] >= 1, 20)
        snap = d.attention.snapshot(0)
        item = {"roomId": self.task, "state": "stalled", "reason": "claude has produced nothing for 12 min", "since": 1}
        at = time.monotonic()
        with mock.patch.object(d.attention, "snapshot", lambda *a, **k: {**snap, "items": [item], "count": 1}):
            self.b.until(t, "(ATTENTION.items || []).some(i => i.state === 'stalled')", 15)

    def wait_for(self, f, s):
        end = time.monotonic() + s
        while time.monotonic() < end:
            if f():
                return
            time.sleep(0.1)
        self.fail("not in time")

    def test_heavy_lists_are_read_one_at_a_time(self):
        t = self.open()
        self.b.ev(t, '''(() => {
          window.HT = { out: 0, most: 0, read: [], light: 0 };
          const slow = (name, ms) => async () => { HT.out++; HT.most = Math.max(HT.most, HT.out); HT.read.push(name);
            await new Promise(r => setTimeout(r, ms)); HT.out--; };
          for (const name of ['a', 'b', 'c']) HubLine.list({ name, heavy: true, every: 0, check: 1e9, kinds: ['usage'], fetch: slow(name, 400) });
          HubLine.list({ name: 'l', every: 0, check: 1e9, kinds: ['usage'], fetch: () => { HT.light = HT.read.length; } });
        })()''')
        self.b.until(t, "HT.read.length >= 3 && !HT.out", 20)     # a new list is read once
        self.b.ev(t, "HT.read = []; HT.most = 0; HT.light = 9; true")
        changes.note("usage", "x")
        self.b.until(t, "HT.read.length >= 3 && !HT.out", 20)
        self.assertEqual(self.b.ev(t, "[HT.read.join(''), HT.most]"), ["abc", 1])
        self.assertLessEqual(self.b.ev(t, "HT.light"), 1)        # a light one waits for none
        # One that hangs holds up the others for 3 s, no longer.
        self.b.ev(t, '''HubLine.list({ name: 'hang', heavy: true, every: 0, check: 1e9, kinds: ['pages'], fetch: () => new Promise(() => {}) });
          HT.read = []; true''')
        time.sleep(1)
        changes.note("usage", "y")
        self.assertGreater(self.b.until(t, "HT.read.length >= 3 && !HT.out", 20), 1)

    def test_a_slow_list_always_due_again_keeps_no_other_waiting(self):
        t = self.open()
        self.b.ev(t, '''(() => {
          window.HT = { a: 0, b: 0, c: 0 };
          for (const name of ['a', 'b', 'c']) HubLine.list({ name, heavy: true, every: 100, check: 1e9, kinds: ['usage'],
            fetch: async () => { await new Promise(r => setTimeout(r, 300)); HT[name]++; } });
        })()''')
        self.b.until(t, "HT.a && HT.b && HT.c", 20)               # a new list is read once
        self.b.ev(t, "HT.a = HT.b = HT.c = 0; true")
        end, i = time.monotonic() + 8, 0
        while time.monotonic() < end:
            i += 1
            changes.note("usage", f"s{i}")
            time.sleep(0.1)
        n = self.b.ev(t, "[HT.a, HT.b, HT.c]")
        self.assertGreaterEqual(min(n), 3, n)
        self.assertLessEqual(max(n) - min(n), 2, n)

    def test_ten_tabs_hold_one_line_and_outlive_the_first(self):
        tabs = [self.b.tab(self.url, HIDE) for _ in range(10)]
        self.addCleanup(lambda: [self.b.close(t) for t in tabs])
        for t in tabs:
            self.b.until(t, "window.ensBooted === true && HubLine.live && HubLine.via === 'worker'", 60)
        self.wait_for(lambda: changes.stream_count() == 1, 40)
        # The tab that opened the line closes: the others still hear.
        self.b.close(tabs.pop(0))
        time.sleep(6)
        chatroom.patch_room(self.task, title="Heard by nine")
        for t in tabs:
            self.b.until(t, "JSON.stringify(ALL_ROWS).includes('Heard by nine')", 15)
        self.assertEqual(changes.stream_count(), 1)
        # A hidden one hears too, reads nothing, and reads at once when it is shown.
        self.b.ev(tabs[0], "__setHidden(true), 0")
        time.sleep(3)
        chatroom.patch_room(self.task, title="Hidden from one")
        self.b.until(tabs[1], "JSON.stringify(ALL_ROWS).includes('Hidden from one')", 8)
        time.sleep(3)
        self.assertFalse(self.b.ev(tabs[0], "JSON.stringify(ALL_ROWS).includes('Hidden from one')"))
        self.b.ev(tabs[0], "__setHidden(false), 0")
        self.b.until(tabs[0], "JSON.stringify(ALL_ROWS).includes('Hidden from one')", 2)

    def test_the_line_lost_and_found_again(self):
        t = self.open()
        with self.line_down():
            self.b.until(t, "!HubLine.live", 5)
            at = time.monotonic()
            chatroom.patch_room(self.task, title="Said while deaf")
            self.b.until(t, "JSON.stringify(ALL_ROWS).includes('Said while deaf')", 6)
            time.sleep(max(0, 12 - (time.monotonic() - at)))
            asked = self.board(at)
            self.assertGreaterEqual(asked["/api/sessions"], 3, f"the old pace: {asked}")
        self.b.until(t, "HubLine.live", 35)
        time.sleep(6)
        at = time.monotonic()
        time.sleep(8)
        self.assertLessEqual(self.board(at)["/api/sessions"], 1, "it listens again")

    def test_without_shared_worker_a_line_for_each_shown_tab(self):
        n = changes.stream_count
        self.wait_for(lambda: n() == 0, 40)
        a, b = self.open(NO_WORKER + HIDE), self.open(NO_WORKER + HIDE)
        self.assertEqual(self.b.ev(a, "HubLine.via"), "tab")
        self.wait_for(lambda: n() == 2, 5)
        self.b.ev(a, "__setHidden(true), 0")
        self.wait_for(lambda: (changes.note("work", "x"), n() == 1)[1], 40)      # found at the next write
        chatroom.patch_room(self.task, title="While hidden")
        self.b.until(b, "JSON.stringify(ALL_ROWS).includes('While hidden')", 8)
        self.b.ev(a, "__setHidden(false), 0")
        self.b.until(a, "HubLine.live && JSON.stringify(ALL_ROWS).includes('While hidden')", 5)


class Watcher(unittest.TestCase):
    """change_watch counts what differs, and only that."""

    def counted(self, f):
        rev = changes.revision()
        f()
        return [(c["kind"], c["id"]) for c in changes.since(rev)["changes"]]

    def test_transcripts(self):
        with mock.patch.object(change_watch, "_STATS", {"a": 1, "b": 1}):
            for now, want in (({"a": 1, "b": 1}, []), ({"a": 2, "b": 1}, [("work", "a")]), ({"a": 2}, [("work", "b")]),
                              ({str(i): 1 for i in range(99)}, [("work", "")])):
                with mock.patch.object(d, "transcript_stats", lambda *a, **k: now):
                    self.assertEqual(self.counted(change_watch._transcripts), want)

    def test_an_age_alone_is_no_change(self):
        def look(**kw):
            item = {"roomId": "r", "state": "stalled", "since": 5, "reason": "nothing for 12 min",
                    "waitedSeconds": 720, "silentSeconds": 720, **kw}
            snap = {"items": [item], "reported": {}, "run": {}, "runSince": {"r": time.time()}, "generatedAt": time.time()}
            with mock.patch.object(d.attention, "snapshot", lambda *a, **k: snap):
                return self.counted(change_watch._attention)
        look()
        self.assertEqual(look(), [])
        self.assertEqual(look(reason="nothing for 13 min", waitedSeconds=780, silentSeconds=780), [])
        self.assertEqual(look(state="blocked", reason="no file 3"), [("attention", "")])
        self.assertEqual(look(state="blocked", reason="no file 4"), [("attention", "")])

    def quick(self, ptys, statuses, files):
        """What one quick look counts, with these agents and transcripts."""
        room = {"participants": [{"kind": "agent", "identity": i, "agent": a, "sessionId": s, "ptyId": p}
                                 for i, a, s, p in (("claude", "claude", "s1", "p1"), ("codex", "codex", "s2", "p2"))]}
        codex = mock.Mock(rollouts_for_session=lambda sid: [sid])
        with mock.patch.object(d.ptyrun, "list_sessions", lambda: [
                    {"id": p, "alive": alive, "idleSeconds": idle, "meta": {"room": "r"}} for p, alive, idle in ptys]), \
                mock.patch.object(d.attention, "_claude_status_by_session", lambda *a, **k: statuses), \
                mock.patch.object(change_watch.chatroom, "get_room", lambda *a, **k: room), \
                mock.patch.object(d, "find_transcript", lambda sid, **k: sid), \
                mock.patch.object(d.agents, "get_agent", lambda kind: codex), \
                mock.patch.object(change_watch, "_size", lambda f: files.get(f)):
            return sorted(self.counted(change_watch.quick_look))

    def test_the_quick_look(self):
        with mock.patch.multiple(change_watch, _SAID=None, _TURNS=None, _CODEX={}):
            ptys = [("p1", True, 9), ("p2", True, 9)]
            st, files = {"s1": ("idle", 0)}, {"s1": 1, "s2": 1}
            self.assertEqual(self.quick(ptys, st, files), [("said", ""), ("turn", "")], "the first look: any")
            self.assertEqual(self.quick(ptys, st, files), [])
            self.assertEqual(self.quick(ptys, st, {"s1": 2, "s2": 1}), [("said", "s1")], "Claude wrote")
            self.assertEqual(self.quick(ptys, st, {"s1": 2, "s2": 2}), [("said", "s2")], "Codex wrote")
            files = {"s1": 2, "s2": 2}
            self.assertEqual(self.quick(ptys, {"s1": ("busy", 1)}, files), [("turn", "s1")], "Claude's own word")
            st = {"s1": ("busy", 2)}
            self.assertEqual(self.quick(ptys, st, files), [], "since when is no news")
            ptys = [("p1", True, 9), ("p2", True, 0.1)]
            self.assertEqual(self.quick(ptys, st, files), [("turn", "p2")], "the terminal prints")
            self.assertEqual(self.quick([("p1", True, 9), ("p2", True, 1.9)], st, files), [], "still printing")
            self.assertEqual(self.quick([("p1", True, 9), ("p2", True, 3)], st, files), [("turn", "p2")], "quiet")
            self.assertEqual(self.quick([("p1", True, 9), ("p2", False, 3)], st, files), [("turn", "p2")], "ended")

    def test_an_error_in_one_part_leaves_the_others(self):
        with mock.patch.object(d, "transcript_stats", side_effect=OSError("x")), \
                mock.patch.object(d.attention, "_claude_status_by_session", lambda *a, **k: {"s": (str(time.time()), 0)}), \
                mock.patch.object(d.attention, "snapshot", lambda *a, **k: {"items": []}):
            self.assertIn(("sessions", ""), self.counted(change_watch.look))

    def test_it_ends_with_the_last_stream(self):
        count = [1]
        with mock.patch.object(change_watch, "look", lambda: None), mock.patch.object(change_watch, "EVERY_S", 0.02), \
                mock.patch.object(changes, "stream_count", lambda: count[0]), \
                mock.patch.object(change_watch, "_THREAD", None):
            change_watch.wake()
            t = change_watch._THREAD
            change_watch.wake()
            self.assertIs(change_watch._THREAD, t)
            time.sleep(0.1)
            self.assertTrue(t.is_alive())
            count[0] = 0
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertIsNone(change_watch._THREAD)


if __name__ == "__main__":
    unittest.main()

"""P547 step 4 (#490): a chat listens instead of asking every 2 s. A copy of
the hub with its real server class, agents that are real terminals and real
transcripts, and a real Chrome: a reply shows within a second, an idle chat asks
nothing, a chat in the board shares its line, the line lost and found again.

    python3 -m pytest tests/test_chat_listens_cdp.py
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import collections
import contextlib
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import changes  # noqa: E402
import chatroom  # noqa: E402
import dashboard as d  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.live_browser import NODE, Browser  # noqa: E402
from tests.test_tool_strip import start_hub  # noqa: E402

IDLE_S = 40
SETTLED_S = 14                  # past the two late reads after a change
SHOWS_S = 1.5                   # the goal is a second; the browser is asked every 0.1 s
NO_WORKER = "delete window.SharedWorker;"
CLAUDE = "49000000-0000-4000-8000-000000000001"
CODEX = "49000000-0000-4000-8000-000000000002"
PO_CLAUDE = "49000000-0000-4000-8000-000000000003"


def stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000Z"


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
class ChatListens(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        start_hub(cls, prefix="ens-490-")
        cls.asked = []              # (time, path, asked by a chat) of every GET
        cls.refuse = False
        get, events = d.Handler.do_GET, d.Handler._handle_events

        def do_GET(h):
            cls.asked.append((time.monotonic(), h.path, "/session" in (h.headers.get("Referer") or "")))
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
        base = Path(cls.tmp.name)
        cls.files = {}
        folder = base / "transcripts" / "C--work"
        folder.mkdir(parents=True)
        for sid in (CLAUDE, PO_CLAUDE):
            cls.files[sid] = folder / f"{sid}.jsonl"
        day = base / "codex" / "sessions" / time.strftime("%Y") / time.strftime("%m") / time.strftime("%d")
        day.mkdir(parents=True)
        cls.files[CODEX] = day / f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S')}-{CODEX}.jsonl"
        cls.files[CODEX].write_text(json.dumps({"timestamp": stamp(), "type": "session_meta",
                                                "payload": {"id": CODEX, "cwd": str(base)}}) + "\n", encoding="utf-8")
        cls.terms = {}
        for sid in cls.files:
            cls.says(sid, "Hello from the start.")
        # Motors' PO chat is a channel of two agents; Plain's, one agent's, is threaded.
        cls.pair = d.project_po_room(next(p for p in d.load_projects() if p["id"] == cls.proj))["id"]
        cls.claude_room = cls.solo("Claude alone", "claude", CLAUDE)
        cls.codex_room = cls.solo("Codex alone", "codex", CODEX)
        cls.po = cls.solo("Plain's PO", "claude", PO_CLAUDE)
        d.assign_session_project(cls.po, cls.plain)
        ok, why = d.set_project_po(cls.plain, cls.po)
        assert ok, why
        cls.printed = time.monotonic()
        cls.hub = d.HubServer(("127.0.0.1", 0), d.Handler)
        threading.Thread(target=cls.hub.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.hub.server_close)
        cls.addClassCleanup(cls.hub.shutdown)
        cls.url = f"http://127.0.0.1:{cls.hub.server_address[1]}/"
        cls.b = Browser(cls.tmp.name)
        cls.addClassCleanup(cls.b.quit)

    @classmethod
    def solo(cls, title, agent, sid):
        rid = chatroom.create_room(title, [{"identity": agent, "agent": agent, "cwd": str(cls.root)}],
                                   fields={"mode": "solo"})["id"]
        d.assign_session_project(rid, cls.proj)
        cls.seat(rid, agent, sid)
        return rid

    @classmethod
    def seat(cls, rid, identity, sid):
        """A terminal that prints what is typed into it, as the agent's."""
        term = d.ptyrun.create(["cat"], str(cls.root), None, 24, 80, identity, {"room": rid, "identity": identity})
        cls.addClassCleanup(d.ptyrun.kill, term.id)
        room = chatroom.get_room(rid, public=False)
        for part in room["participants"]:
            if part.get("identity") == identity:
                part.update(ptyId=term.id, sessionId=sid)
        chatroom.update_room(room)
        cls.terms[sid] = term

    @classmethod
    def says(cls, sid, text):
        if sid == CODEX:
            rec = {"timestamp": stamp(), "type": "response_item",
                   "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}}
        else:
            rec = {"type": "assistant", "timestamp": stamp(), "sessionId": sid, "uuid": f"u{time.monotonic_ns()}",
                   "message": {"role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}
        with cls.files[sid].open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def chat(self, rid, before=""):
        t = self.b.tab(f"{self.url}session?room={rid}", before)
        self.addCleanup(self.b.close, t)
        self.b.until(t, "typeof HubLine === 'object' && HubLine.live && CHAT_DRAWN", 40)
        return t

    def chats(self, since):
        """What the chats asked since then, by path."""
        return collections.Counter(p.split("?")[0] for at, p, chat in list(self.asked)
                                   if at >= since and chat and "/api/" in p and not p.startswith("/api/events"))

    @contextlib.contextmanager
    def line_down(self):
        type(self).refuse = True
        changes.close_streams()
        try:
            yield
        finally:
            type(self).refuse = False

    def replies(self, t, sid, js="document.body.innerText"):
        """Single replies: each after a quiet time, the turn's end included."""
        took = []
        for i in range(3):
            text = f"Reply {i} {time.monotonic_ns()}"
            self.says(sid, text)
            took.append(round(self.b.until(t, f"{js}.includes({json.dumps(text)})", 20), 2))
            time.sleep(5)
        return took

    def test_a_reply_shows_within_a_second(self):
        for name, rid, sid in (("claude", self.claude_room, CLAUDE), ("codex", self.codex_room, CODEX),
                               ("po, threaded", self.po, PO_CLAUDE)):
            with self.subTest(name):
                t = self.chat(rid)
                self.assertEqual(self.b.ev(t, "THREADED"), rid == self.po)
                time.sleep(3)
                took = self.replies(t, sid)
                print(f"{name}: a reply shows after {took} s", file=sys.stderr)
                self.assertLessEqual(max(took), SHOWS_S, took)

    def test_an_agent_that_writes_on_costs_one_reading_a_second(self):
        """Busy agents change their chat many times a second; the chat reads it
        once a second at most, and what is said in between shows with the next.
        Only the first reading after the quiet has one more half a second later."""
        for name, rid, sid in (("claude", self.claude_room, CLAUDE), ("po, threaded", self.po, PO_CLAUDE)):
            with self.subTest(name):
                t = self.chat(rid)
                time.sleep(SETTLED_S)
                stop = threading.Event()

                def write(sid=sid, stop=stop):
                    while not stop.wait(0.2):
                        self.says(sid, f"Step {time.monotonic_ns()}")
                writer = threading.Thread(target=write, daemon=True)
                at = time.monotonic()
                writer.start()
                took = []
                try:
                    for i in range(6):
                        time.sleep(1.3)
                        text = f"Midway {i} {time.monotonic_ns()}"
                        self.says(sid, text)
                        took.append(round(self.b.until(t, f"document.body.innerText.includes({json.dumps(text)})", 20), 2))
                finally:
                    stop.set()
                    writer.join()
                end = time.monotonic()
                read = [x for x, p, chat in list(self.asked) if chat and at <= x <= end and p.startswith("/api/room?")]
                gaps = [b - a for a, b in zip(read, read[1:])]
                print(f"{name}, writing on: {len(read)} readings in {end - at:.1f} s, first gap {gaps[0]:.2f} s, "
                      f"least gap after it {min(gaps[1:]):.2f} s, "
                      f"a reply shows after {took} s", file=sys.stderr)
                self.assertGreaterEqual(len(read), 5)
                self.assertGreaterEqual(gaps[0], 0.4, gaps)
                self.assertLess(gaps[0], 0.8, gaps)
                self.assertGreaterEqual(min(gaps[1:]), 0.8, gaps)
                self.assertLessEqual(max(took), SHOWS_S + 1, took)

    def test_threads_worked_out_late_show_at_once(self):
        """The read after a reply starts the build and gets the threads before
        it: the page must hear when it is done, not wait for a late reading."""
        build = d.threads.build

        def slow(*a, **k):
            time.sleep(0.8)
            return build(*a, **k)
        with mock.patch.object(d.threads, "build", slow), mock.patch.object(d.threads, "REBUILD_GAP", 0.0):
            t = self.chat(self.po)
            time.sleep(3)
            took = self.replies(t, PO_CLAUDE)
        print(f"po, its threads 0.8 s late: a reply shows after {took} s", file=sys.stderr)
        self.assertLessEqual(max(took), SHOWS_S + 0.8, took)

    def test_an_unnamed_change_holds_up_no_late_reading(self):
        """Review 1: any Claude session's change of state on this machine counts
        `sessions` with no id; the readings after a reply come all the same."""
        t = self.chat(self.claude_room)
        time.sleep(SETTLED_S)
        self.says(CLAUDE, "Then others change.")
        at = time.monotonic()
        while time.monotonic() - at < SETTLED_S:
            time.sleep(1)
            changes.note("sessions")
        late = [round(x - at, 1) for x, p, chat in list(self.asked)
                if chat and x > at + 2 and p.startswith("/api/room?")]
        print(f"late readings after {late} s", file=sys.stderr)
        # More than two when the message's read mark, a change too, starts them again.
        self.assertGreaterEqual(len(late), 2, late)

    def test_a_failed_reading_is_tried_again_every_two_seconds(self):
        t = self.chat(self.claude_room)
        self.b.ev(t, "window.TRIED = 0, refresh = async () => { TRIED++; CHAT_RETRY = true; }, 0")
        changes.note("chat", self.claude_room)
        time.sleep(10)
        tried = self.b.ev(t, "TRIED")
        self.assertTrue(4 <= tried <= 7, tried)

    def test_a_change_that_can_wait_keeps_the_least_pace(self):
        t = self.chat(self.claude_room)
        self.b.ev(t, """window.READ = [], HubLine.list({ name: 'x', every: 4000, check: Infinity, slow: { any: 500 },
          match: c => c.kind === 'usage' ? 1 : 0, fetch: () => { READ.push(Date.now()); } }), 0""")
        for _ in range(22):
            changes.note("usage")
            time.sleep(0.5)
        read = self.b.ev(t, "READ")
        self.assertGreaterEqual(len(read), 2)
        self.assertGreaterEqual(min(b - a for a, b in zip(read, read[1:])), 4000)

    def rollout(self, sid, cwd):
        cwd.mkdir(exist_ok=True)
        f = self.files[CODEX].parent / f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S')}-{sid}.jsonl"
        f.write_text(json.dumps({"timestamp": stamp(), "type": "session_meta",
                                 "payload": {"id": sid, "cwd": str(cwd)}}) + "\n", encoding="utf-8")
        return f

    def codex_says(self, f, text):
        with f.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"timestamp": stamp(), "type": "response_item", "payload": {
                "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}}) + "\n")

    def test_a_codex_outside_the_hub_is_heard(self):
        sid, cwd = "49000000-0000-4000-8000-000000000004", Path(self.tmp.name) / "outside"
        f = self.rollout(sid, cwd)
        self.codex_says(f, "Hello from outside.")
        rid = chatroom.create_room("Codex outside", [{"identity": "codex", "agent": "codex", "cwd": str(cwd),
                                                      "sessionId": sid}], fields={"mode": "solo"})["id"]
        t = self.chat(rid)
        time.sleep(SETTLED_S)
        self.codex_says(f, "Written by nobody's terminal.")
        took = self.b.until(t, "document.body.innerText.includes('Written by nobody')", 20)
        print(f"a Codex outside the hub shows after {took:.1f} s", file=sys.stderr)
        self.assertLess(took, 7)

    def test_the_first_reply_of_a_new_codex(self):
        sid, cwd = "49000000-0000-4000-8000-000000000005", Path(self.tmp.name) / "fresh"
        cwd.mkdir()
        rid = chatroom.create_room("Codex new", [{"identity": "codex", "agent": "codex", "cwd": str(cwd)}],
                                   fields={"mode": "solo"})["id"]
        self.seat(rid, "codex", "")
        t = self.chat(rid)
        time.sleep(SETTLED_S)
        f = self.rollout(sid, cwd)
        time.sleep(1)
        self.codex_says(f, "The very first reply.")
        took = self.b.until(t, "document.body.innerText.includes('The very first reply')", 20)
        print(f"a new Codex's first reply shows after {took:.1f} s", file=sys.stderr)
        self.assertLess(took, 7)

    def test_an_idle_chat_asks_nothing(self):
        for name, rid, sid in (("claude", self.claude_room, CLAUDE), ("po", self.po, PO_CLAUDE)):
            with self.subTest(name):
                self.chat(rid)
                self.says(sid, "One more, then quiet.")
                # A terminal quiet for 60 s is told once: before the count starts.
                time.sleep(max(SETTLED_S + 6, self.printed + 62 + SETTLED_S - time.monotonic()))
                at, rev = time.monotonic(), changes.revision()
                time.sleep(IDLE_S)
                got, said = self.chats(at), changes.since(rev)["changes"]
                print(f"{name}, idle for {IDLE_S} s: {dict(got)}, told {said}", file=sys.stderr)
                self.assertLessEqual(sum(got.values()), 2, got)

    def test_working_and_idle_show(self):
        t = self.chat(self.claude_room)
        dot = "ROOM_AGENTS.map(a => agentState(a, AGENTS_READ.map, AGENTS_READ.lmap).cls).join()"
        self.b.until(t, f"AGENTS_READ && {dot} === 'idle'", 15)
        self.terms[CLAUDE].write("busy\n")
        up = self.b.until(t, f"{dot} === 'working'", 10)
        down = self.b.until(t, f"{dot} === 'idle'", 10)
        print(f"working after {up:.1f} s, idle again after {down:.1f} s", file=sys.stderr)
        self.assertLess(up, SHOWS_S)
        self.assertLess(down, 5)

    def in_board(self, before=""):
        t = self.b.tab(self.url, before)
        self.addCleanup(self.b.close, t)
        self.b.until(t, f"window.ensBooted === true && HubLine.live && ALL_ROWS.some(r => r.roomId === '{self.claude_room}')", 40)
        self.b.ev(t, f"openDetail('{self.claude_room}'), 0")
        self.b.ev(t, f"""window.inChat = js => {{ const f = document.querySelector('iframe.dp-session[data-room="{self.claude_room}"]');
          return f && f.contentWindow.eval(js); }}, 0""")
        self.b.until(t, "inChat('typeof HubLine === \"object\" && HubLine.live && CHAT_DRAWN')", 30)
        return t

    def test_a_chat_in_the_board_shares_its_line(self):
        self.wait_for(lambda: (changes.note("work", "x"), changes.stream_count() == 0)[1], 40)
        t = self.in_board()
        self.assertEqual(self.b.ev(t, "inChat('HubLine.via')"), "worker")
        self.assertEqual(changes.stream_count(), 1)
        self.assertLessEqual(max(self.replies(t, CLAUDE, "inChat('document.body.innerText')")), SHOWS_S + 1.5)

    def test_without_shared_worker_the_chat_hears_by_the_page_around_it(self):
        self.wait_for(lambda: (changes.note("work", "x"), changes.stream_count() == 0)[1], 40)
        t = self.in_board(NO_WORKER)
        self.assertEqual(self.b.ev(t, "[HubLine.via, inChat('HubLine.via')]"), ["tab", "host"])
        self.assertEqual(changes.stream_count(), 1)
        self.assertLessEqual(max(self.replies(t, CLAUDE, "inChat('document.body.innerText')")), SHOWS_S + 1.5)

    def test_the_line_lost_and_found_again(self):
        t = self.chat(self.claude_room)
        with self.line_down():
            self.b.until(t, "!HubLine.live", 5)
            at = time.monotonic()
            self.says(CLAUDE, "Said while deaf.")
            self.b.until(t, "document.body.innerText.includes('Said while deaf.')", 6)
            time.sleep(max(0, 12 - (time.monotonic() - at)))
            asked = self.chats(at)
            self.assertGreaterEqual(asked["/api/room"], 4, f"the old pace: {asked}")
        self.b.until(t, "HubLine.live", 35)
        # Past the terminals' quiet minute too, as in the idle test.
        time.sleep(max(SETTLED_S, self.printed + 62 + SETTLED_S - time.monotonic()))
        at = time.monotonic()
        time.sleep(10)
        self.assertLessEqual(self.chats(at)["/api/room"], 1, "it listens again")

    def test_a_message_in_the_room_shows(self):
        t = self.chat(self.pair)
        time.sleep(3)
        chatroom.post_message(self.pair, "claude", "Posted by the tool.", to="user")
        took = self.b.until(t, "document.body.innerText.includes('Posted by the tool.')", 10)
        self.assertLess(took, SHOWS_S)

    def test_a_hidden_chat_reads_when_it_is_shown(self):
        hide = """(() => { let hid = false;
          Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => hid });
          window.__setHidden = h => { hid = !!h; document.dispatchEvent(new Event('visibilitychange')); }; })();"""
        t = self.chat(self.claude_room, hide)
        time.sleep(SETTLED_S)
        self.b.ev(t, "__setHidden(true), 0")
        at = time.monotonic()
        self.says(CLAUDE, "Said while hidden.")
        time.sleep(8)
        self.assertLessEqual(self.chats(at)["/api/room"], 1)
        self.b.ev(t, "__setHidden(false), 0")
        self.assertLess(self.b.until(t, "document.body.innerText.includes('Said while hidden.')", 5), 2)

    def wait_for(self, f, s):
        end = time.monotonic() + s
        while time.monotonic() < end:
            if f():
                return
            time.sleep(0.1)
        self.fail("not in time")


if __name__ == "__main__":
    unittest.main()

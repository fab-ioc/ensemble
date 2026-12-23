"""P547 phase 3 B7 (ED-504): a real Chrome through the front door, with today's
server made to fail on every connection: the pages, a chat that updates by
itself, a terminal, the file view and a download.

    python3 -m pytest -q tests/test_front_door_cdp.py

ENSEMBLE_PROOF_HUB=http://127.0.0.1:PORT/ asks a hub that already runs, on a copy
of the live state (never the live hub: it makes a room and a terminal), and
ENSEMBLE_PROOF_ROOM names a chat of it to open too.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard as d  # noqa: E402
import front_door  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.live_browser import NODE, Browser  # noqa: E402
from tests.test_tool_strip import start_hub  # noqa: E402

HUB = os.environ.get("ENSEMBLE_PROOF_HUB", "")
BOARD = "window.ensBooted === true && HubLine.live"
CHAT = "typeof HubLine === 'object' && HubLine.live && CHAT_DRAWN"


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
@unittest.skipIf(front_door.missing(), "the front door's packages are needed")
class ThroughTheFrontDoor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="ens-504-", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.dir = Path(folder.name).resolve()
        cls.room = os.environ.get("ENSEMBLE_PROOF_ROOM", "")
        cls.url = HUB or cls.own_hub()
        cls.b = Browser(folder.name)
        cls.addClassCleanup(cls.b.quit)

    @classmethod
    def own_hub(cls) -> str:
        start_hub(cls, prefix="ens-504-hub-")
        cls.room = next(p["poRoomId"] for p in d.load_projects() if p["id"] == cls.proj)
        base = d.HubServer
        if os.environ.get("ENSEMBLE_FRONT_DOOR") != "1":       # else conftest has chosen it already
            with mock.patch.dict(os.environ, {"ENSEMBLE_FRONT_DOOR": "1"}):
                base = front_door.choose(base)
        assert base.__name__ == "FrontDoor", base

        class NoFallback(base):
            def process_request(self, request, client_address):
                raise AssertionError("today's server got a connection")
            finish_request = process_request

        hub = NoFallback(("127.0.0.1", 0), d.Handler)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        cls.addClassCleanup(hub.server_close)
        cls.addClassCleanup(hub.shutdown)
        return f"http://127.0.0.1:{hub.server_address[1]}/"

    def open(self, path, ready, s=40):
        t = self.b.tab(self.url + path)
        self.addCleanup(self.b.close, t)
        self.b.until(t, ready, s)
        return t

    def post(self, path, body):
        r = urllib.request.Request(self.url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=30) as got:
            return json.load(got)

    def test_the_board_and_a_chat_open(self):
        t = self.open("", BOARD)
        self.assertGreater(self.b.ev(t, "ALL_ROWS.length"), 0)
        if self.room:
            t = self.open(f"session?room={self.room}", CHAT)
            self.b.until(t, "document.querySelectorAll('#msgs .msg[data-mid]').length > 0", 20)

    def test_a_chat_updates_by_itself(self):
        room = self.post("api/room/create", {"title": "Front door proof", "members": [
            {"identity": "a", "agent": "claude"}, {"identity": "b", "agent": "claude"}]})["room"]["id"]
        self.addCleanup(self.post, "api/room/delete", {"roomId": room})
        t = self.open(f"session?room={room}", CHAT)
        for n in range(3):
            said = f"Live line {n} of {time.time_ns()}"
            self.post("api/room/say", {"roomId": room, "text": said})
            took = self.b.until(t, f"document.getElementById('msgs').textContent.includes({json.dumps(said)})", 10)
            print(f"a message showed after {took:.1f} s", file=sys.stderr)

    def test_a_terminal_shows_what_it_prints_and_takes_what_is_typed(self):
        t = self.open("pty-test", "typeof term === 'object'")
        self.b.ev(t, "document.getElementById('cmd').value = 'cat'; document.getElementById('start').click(); 0")
        self.b.until(t, "!!PTY && es.readyState === 1", 20)
        self.addCleanup(self.post, "api/pty/kill", {"id": self.b.ev(t, "PTY")})
        text = ("(() => { const b = term.buffer.active, l = []; for (let i = 0; i < b.length; i++) "
                "l.push(b.getLine(i).translateToString(true)); return l.join('\\n'); })()")
        for word in ("bicycle", "brakes"):
            self.b.ev(t, f"post('/api/pty/input', {{ id: PTY, data: '{word}\\r' }}).then(() => 0)")
            # The terminal's own echo, then cat's line.
            took = self.b.until(t, f"{text}.split('{word}').length === 3", 10)
            print(f"typed and shown after {took:.1f} s", file=sys.stderr)

    def test_the_file_view_and_its_download(self):
        # Only a project's files are given out.
        made = self.post("api/projects/new", {"name": f"Front door proof {time.time_ns()}"})["project"]
        f, saved = Path(made["path"]) / "notes.md", self.dir / "saved"
        f.write_text("# Brakes\n\nQuiet now.\n" + "A line of it.\n" * 100_000, encoding="utf-8")
        saved.mkdir()
        self.b.downloads(saved)
        t = self.open("fileview?path=" + quote(str(f)),
                      "document.getElementById('main').textContent.includes('Quiet now.')")
        self.b.until(t, "!document.getElementById('out-download').hidden", 10)
        self.b.ev(t, "document.getElementById('out-download').click(), 0")
        end, got = time.monotonic() + 20, saved / f.name
        while time.monotonic() < end and not (got.exists() and got.stat().st_size == f.stat().st_size):
            time.sleep(0.1)
        self.assertEqual(got.read_bytes(), f.read_bytes())


if __name__ == "__main__":
    unittest.main()

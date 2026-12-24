"""The front door (ED-500): the same answers and the same rights as today's
server, whichever of the two listens on the port."""
import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import http.client
import io
import json
import os
import queue
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import changes  # noqa: E402
import dashboard  # noqa: E402
import experimental  # noqa: E402
import front_door  # noqa: E402
import request_kinds  # noqa: E402
import startup  # noqa: E402

try:
    import front_door_app
except ImportError:
    front_door_app = None

PLAIN = next(c for c in dashboard.HubServer.__mro__ if c.__name__ == "HubServer")
TOKEN = "t0ken-for-the-front-door-test"
TAILNET = ("100.64.7.7", 40123)
LOOPBACK_HOST = "127.0.0.1"


class Echo(dashboard.Handler):
    """Today's Handler, and what it saw of a request."""

    def do_GET(self):
        if self.path.startswith("/t/seen"):
            return self._send_json(200, {
                "client": list(self.client_address[:2]), "server": list(self._server_end()),
                "local": self._is_local(), "path": self.path, "headers": self.headers.items(),
                "here": list(self.connection.getsockname()[:2])})
        if self.path == "/t/broken":
            self.send_response(200)
            self.send_header("Content-Length", "10")
            self.end_headers()
            self.wfile.write(b"abc")
            self.close_connection = True
            return None
        if self.path == "/t/not-http":
            self.wfile.write(b"lost\r\n\r\n")
            self.close_connection = True
            return None
        if self.path == "/t/dropped":
            self.close_connection = True
            return None
        if self.path == "/t/stream":
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            with contextlib.suppress(OSError):
                for i in range(400):
                    self.wfile.write(b"data: %d\n\n" % i)
                    time.sleep(0.02)
            self.server.streams_ended.append(self.path)
            return None
        return super().do_GET()

    def do_POST(self):
        if self.path == "/t/refuse":
            return self._send_json(413, {"error": "too_large"})
        if self.path.startswith("/t/post"):
            time.sleep(1 if self.path.endswith("slow") else 0)
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.server.posted.append(body)
            return self._send_json(200, {"n": len(body), "sum": sum(body) % 65521})
        return super().do_POST()

    def log_message(self, *a):
        pass


@contextlib.contextmanager
def serving(cls, peer=None, handler=Echo):
    server = cls(("127.0.0.1", 0), handler)
    server.posted, server.streams_ended = [], []
    patches = []
    if peer and cls is PLAIN:
        real = server.get_request
        server.get_request = lambda: (real()[0], peer)
    elif peer:
        made = front_door_app.Connection.connection_made

        def connection_made(self, transport):
            made(self, transport)
            self.peer = peer
        patches.append(mock.patch.object(front_door_app.Connection, "connection_made", connection_made))
    for p in patches:
        p.start()
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        t.join(5)
        for p in patches:
            p.stop()
        assert not t.is_alive(), "the server did not stop"


def ask(server, method, path, headers=None, body=None, conn=None):
    c = conn or http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, dict((k.lower(), v) for k, v in r.getheaders()), r.read()
    finally:
        if conn is None:
            c.close()


def wait(what, s=5):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


class ChooseTests(unittest.TestCase):
    def test_off_is_todays_server_itself(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(front_door.ENV, None)
            for setting in (False, None, "", "yes", 1):
                self.assertIs(front_door.choose(PLAIN, setting), PLAIN)
            os.environ[front_door.ENV] = "0"
            self.assertIs(front_door.choose(PLAIN, True), PLAIN)
        self.assertIs(dashboard._SETTINGS_DEFAULTS["frontDoor"], False)

    def test_off_loads_none_of_it(self):
        out = subprocess.run(
            [sys.executable, "-c", "import sys, dashboard, front_door\n"
             "front_door.choose(dashboard.HubServer, False)\n"
             "print([m for m in ('starlette', 'uvicorn', 'front_door_app') if m in sys.modules])"],
            cwd=ROOT, capture_output=True, text=True, env={**os.environ, front_door.ENV: ""}, timeout=60)
        self.assertEqual(out.stdout.strip(), "[]", out.stderr)

    def test_packages_missing_says_what_to_install_and_starts_todays(self):
        said = io.StringIO()
        with mock.patch.dict(sys.modules, {"front_door_app": None}), \
                mock.patch.dict(os.environ, {front_door.ENV: "1"}), contextlib.redirect_stdout(said):
            self.assertIs(front_door.choose(PLAIN), PLAIN)
        self.assertIn("requirements-front-door.txt", said.getvalue())
        self.assertIn("pip install", said.getvalue())
        self.assertEqual(said.getvalue().count("[front door]"), 1)

    def _choose_without(self, *names, packaged=False) -> str:
        said = io.StringIO()
        gone = dict.fromkeys((*names, "front_door_app"))
        with mock.patch.dict(sys.modules, gone), mock.patch.dict(os.environ, {front_door.ENV: ""}), \
                mock.patch.dict(front_door._STATE), mock.patch.object(front_door.app_version, "packaged", lambda: packaged), \
                mock.patch.object(front_door, "PACKAGES", ("json", *names)), contextlib.redirect_stdout(said):
            self.assertIs(front_door.choose(PLAIN, True), PLAIN)
            self.state = dashboard.health_payload()["frontDoor"]
        return said.getvalue()

    def test_health_and_log_name_what_is_missing(self):
        said = self._choose_without("starlette", "uvicorn")
        self.assertIn("missing starlette, uvicorn", said)
        self.assertEqual(self.state, {"wanted": True, "on": False, "missing": ["starlette", "uvicorn"],
                                      "error": "missing starlette, uvicorn"})

    def test_the_command_quotes_a_path_with_a_space(self):
        with mock.patch.object(front_door, "REQUIREMENTS", Path("/a b/r.txt")):
            self.assertIn('-r "/a b/r.txt"\n', self._choose_without("starlette"))

    def test_a_built_app_is_not_told_to_use_pip(self):
        said = self._choose_without("starlette", packaged=True)
        self.assertNotIn("pip", said)
        self.assertIn("latest release", said)

    def test_a_broken_package_does_not_stop_the_hub(self):
        class Broken:
            def over(self, base):
                raise AttributeError("no such protocol")
        with mock.patch.dict(sys.modules, {"front_door_app": Broken()}), mock.patch.dict(front_door._STATE), \
                mock.patch.dict(os.environ, {front_door.ENV: "1"}), contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(front_door.choose(PLAIN), PLAIN)
            self.assertEqual(front_door.health()["error"], "AttributeError: no such protocol")
            self.assertFalse(front_door.health()["on"])

    def test_the_names_are_the_pinned_packages(self):
        pinned = {x.split("==")[0] for x in front_door.REQUIREMENTS.read_text().splitlines() if "==" in x}
        self.assertEqual(set(front_door.PACKAGES) | {"colorama"}, pinned)

    def test_every_pinned_package_has_hashes(self):
        lines = front_door.REQUIREMENTS.read_text().replace("\\\n", " ").splitlines()
        pins = [x for x in lines if x and not x.startswith("#")]
        self.assertGreaterEqual(len(pins), 7)
        for line in pins:
            self.assertRegex(line, r"^[a-z0-9_]+==[0-9.]+ .*--hash=sha256:[0-9a-f]{64}")


@unittest.skipIf(front_door_app is None, "the front door's packages are not installed")
class FrontDoorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.door = front_door_app.over(PLAIN)
        cls.patches = [mock.patch.object(dashboard, "ACCESS_TOKEN", TOKEN),
                       mock.patch.object(startup, "is_ready", lambda: True)]
        for p in cls.patches:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in cls.patches:
            p.stop()

    VARY = ("date", "transfer-encoding")

    def both(self, *asks, peer=None):
        """Each request's answer from today's server and through the door."""
        with serving(PLAIN, peer) as a, serving(self.door, peer) as b:
            for ask_ in asks:
                pa, pb = [ask(s, *ask_) for s in (a, b)]
                for r in (pa, pb):
                    for k in self.VARY:
                        r[1].pop(k, None)
                    for k, v in r[1].items():     # the cookie is named by the port
                        r[1][k] = v.replace(str(a.server_address[1]), "PORT").replace(
                            str(b.server_address[1]), "PORT")
                yield ask_, pa, pb

    def test_same_answers(self):
        asks = [("GET", "/api/changes"), ("GET", "/api/changes?since=0"), ("GET", "/api/health"),
                ("HEAD", "/api/health"), ("HEAD", "/api/events"), ("GET", "/api/version"),
                ("GET", "/"), ("GET", "/session"), ("GET", "/fileview"), ("GET", "/static/hub-line.js"),
                ("HEAD", "/static/hub-line.js"), ("GET", "/nope"), ("GET", "/api/%68ealth"),
                ("GET", "/api/health/"), ("POST", "/api/health", {}, b"{}"), ("OPTIONS", "/"),
                ("PATCH", "/x", {}, b"12"), ("POST", "/t/refuse", {}, b"x" * 5000)]
        for ask_, a, b in self.both(*asks):
            with self.subTest(ask_[:2]):
                self.assertEqual(a[:2], b[:2])
                if "health" not in ask_[1]:
                    self.assertEqual(a[2], b[2])

    def test_metrics_and_health_fields(self):
        for ask_, a, b in self.both(("GET", "/api/metrics"), ("GET", "/api/health")):
            self.assertEqual((a[0], sorted(json.loads(a[2]))), (b[0], sorted(json.loads(b[2]))))
            self.assertEqual(set(a[1]), set(b[1]))

    def test_an_unchanged_answer_is_a_304_at_the_door_too(self):
        with serving(self.door) as s:
            _, h, _ = ask(s, "GET", "/api/changes")
            code, _, body = ask(s, "GET", "/api/changes", {"If-None-Match": h["etag"]})
            self.assertEqual((code, body), (304, b""))

    def test_tailnet_rights_are_todays(self):
        port_free = {"Host": LOOPBACK_HOST}
        proxied = [{"X-Forwarded-For": "127.0.0.1"}, {"Forwarded": "for=127.0.0.1"},
                   {"X-Real-IP": "127.0.0.1"}, {"X-Forwarded-Host": "127.0.0.1"}, {}]
        paths = [*front_door_app.NATIVE, "/api/health", "/api/metrics", "/", "/api/settings", "/api/sessions", "/api/debug/stacks",
                 "/api/file?path=/etc/hostname", "/api/file/download?path=/etc/hostname", "/fileview"]
        asks = [("GET", p, {**port_free, **x}) for p in paths for x in proxied]
        asks += [("POST", "/api/restart/prepare", port_free, b"{}"), ("PUT", "/api/settings", port_free, b"{}"),
                 ("POST", "/mcp", port_free, b"{}")]
        for ask_, a, b in self.both(*asks, peer=TAILNET):
            with self.subTest(ask_[:3]):
                self.assertEqual((a[0], b[0]), (401, 401))
                self.assertEqual(a, b)

    def test_a_token_opens_the_door_and_no_more(self):
        tok = {"X-Ensemble-Token": TOKEN}
        wrong = {"X-Ensemble-Token": TOKEN + "x"}
        asks = [("GET", "/api/changes?since=0", tok), ("GET", "/api/changes?since=0", wrong),
                ("GET", "/api/changes?since=0", {"Cookie": f"ensemble_token={TOKEN}"}),
                ("GET", "/api/changes?since=0", {"Authorization": f"Bearer {TOKEN}"}),
                ("GET", f"/api/changes?token={TOKEN}&since=0"), ("GET", f"/?token={TOKEN}"),
                ("GET", "/api/debug/stacks", tok)]
        got = [(a, b) for _, a, b in self.both(*asks, peer=TAILNET)]
        for a, b in got:
            self.assertEqual(a, b)
        self.assertEqual([a[0] for a, _ in got], [200, 401, 200, 200, 303, 303, 403])

    def test_a_proxy_here_or_another_host_name_is_not_local(self):
        asks = [("GET", p, h) for p in ("/api/health", "/api/changes", "/api/settings")
                for h in ({"X-Forwarded-For": "100.64.1.1"}, {"Tailscale-User-Login": "a@b"},
                          {"Host": "evil.example"})]
        for ask_, a, b in self.both(*asks):
            with self.subTest(ask_):
                self.assertEqual((a[0], b[0]), (401, 401))

    def test_the_handler_sees_the_clients_own_connection(self):
        with serving(self.door) as s:
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=10)
            for n in range(2):      # the second one over the kept connection
                _, _, body = ask(s, "GET", "/t/seen?q=a%20b&token=", {"X-Two": "1", "Cookie": "a=b"}, conn=c)
                seen = json.loads(body)
                self.assertEqual(seen["client"], list(c.sock.getsockname()))
                self.assertEqual(seen["server"], list(c.sock.getpeername()))
                self.assertEqual(seen["here"], list(c.sock.getpeername()))
                self.assertTrue(seen["local"])
                self.assertEqual(seen["path"], "/t/seen?q=a%20b&token=")
                self.assertIn(["x-two", "1"], seen["headers"])
            c.close()

    def test_a_body_arrives_whole(self):
        with serving(self.door) as s:
            for size in (1, 70_000, 5_000_000):
                body = os.urandom(size)
                code, _, got = ask(s, "POST", "/t/post", body=body)
                self.assertEqual((code, json.loads(got)), (200, {"n": size, "sum": sum(body) % 65521}))

    def test_a_client_that_sends_and_leaves_is_heard(self):
        with serving(self.door) as s:
            for i in range(30):
                with socket.create_connection(s.server_address[:2]) as c:
                    c.sendall(b"POST /t/post HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 5\r\n\r\nhello")
            self.assertTrue(wait(lambda: len(s.posted) == 30), len(s.posted))
            self.assertEqual(set(s.posted), {b"hello"})

    def test_expect_continue(self):
        with serving(self.door) as s, socket.create_connection(s.server_address[:2], timeout=5) as c:
            c.sendall(b"POST /t/post HTTP/1.1\r\nHost: 127.0.0.1\r\nExpect: 100-continue\r\nContent-Length: 3\r\n\r\n")
            self.assertTrue(c.recv(100).startswith(b"HTTP/1.1 100"))
            c.sendall(b"abc")
            self.assertTrue(c.recv(4000).startswith(b"HTTP/1.1 200"))

    def test_a_chunked_body_is_refused_as_today(self):
        sent = (b"POST /t/post HTTP/1.1\r\nHost: 127.0.0.1\r\nTransfer-Encoding: chunked\r\n\r\n"
                b"3\r\nabc\r\n0\r\n\r\n")
        for cls in (PLAIN, self.door):
            with serving(cls) as s, socket.create_connection(s.server_address[:2], timeout=5) as c:
                c.sendall(sent)
                got = b"".join(iter(lambda: c.recv(4000), b""))
                self.assertTrue(got.startswith(b"HTTP/1.1 200"), got)
                self.assertIn(b'"n": 0', got)

    def test_a_broken_off_answer_breaks_off(self):
        for cls in (PLAIN, self.door):
            with serving(cls) as s:
                with self.assertRaises(http.client.IncompleteRead):
                    ask(s, "GET", "/t/broken")
                with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
                    ask(s, "GET", "/t/dropped")
                with self.assertRaises((http.client.HTTPException, ConnectionResetError)):
                    ask(s, "GET", "/t/not-http")

    def test_a_stream_flows_and_ends_with_its_client(self):
        with serving(self.door) as s:
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
            c.request("GET", "/t/stream")
            r = c.getresponse()
            began = time.monotonic()
            self.assertEqual(r.read1(100)[:9], b"data: 0\n\n")
            self.assertLess(time.monotonic() - began, 1)
            r.close()
            c.close()
            self.assertTrue(wait(lambda: s.streams_ended, 3), "the stream went on without its reader")

    def test_a_stream_asked_for_with_a_body_ends_with_its_client(self):
        with serving(self.door) as s, socket.create_connection(s.server_address[:2], timeout=5) as c:
            c.sendall(b"GET /t/stream HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 5\r\n\r\nhello")
            self.assertIn(b" 200 ", c.recv(4096).split(b"\r\n")[0])
            c.close()
            self.assertTrue(wait(lambda: s.streams_ended, 3), "the stream went on without its reader")

    def test_the_live_line(self):
        left = AssertionError("today's server was asked")
        with serving(self.door) as s, mock.patch.object(s, "process_request", side_effect=left), \
                mock.patch.object(s, "finish_request", side_effect=left):
            before = threading.active_count()
            conns = []
            for _ in range(5):
                c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
                c.request("GET", "/api/events?since=0", headers={"Last-Event-ID": str(changes.since(None)["rev"])})
                r = c.getresponse()
                self.assertEqual((r.status, r.getheader("Content-Type"), r.getheader("Cache-Control")),
                                 (200, "text/event-stream", "no-store"))
                self.assertIn(b"data: ", r.read1(4000))
                conns.append((c, r))
            self.assertLessEqual(threading.active_count(), before + 3)
            changes.note("chat", "room-0a0a0a0a")
            for _, r in conns:
                self.assertIn(b"room-0a0a0a0a", r.read1(4000))
            with mock.patch.object(changes, "full", lambda: True):
                self.assertEqual(ask(s, "GET", "/api/events")[0], 503)
            for c, r in conns:
                r.close()
                c.close()
            changes.note("chat", "room-0b0b0b0b")
            self.assertTrue(wait(lambda: changes.stream_count() == 0), "streams outlived their readers")

    def test_a_refusal_does_not_wait_for_the_body(self):
        with serving(self.door) as s, socket.create_connection(s.server_address[:2], timeout=5) as c:
            c.sendall(b"POST /t/refuse HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 99999999\r\n\r\n")
            self.assertIn(b" 413 ", c.recv(4096).split(b"\r\n")[0])

    def test_a_body_sent_after_its_headers_by_a_client_that_leaves(self):
        with serving(self.door) as s:
            for wait_s in (0, 0.001, 0.05):
                s.posted.clear()
                with socket.create_connection(s.server_address[:2], timeout=5) as c:
                    c.sendall(b"POST /t/post HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 5\r\n\r\n")
                    time.sleep(wait_s)
                    c.sendall(b"hello")
                self.assertTrue(wait(lambda: s.posted == [b"hello"]), (wait_s, s.posted))

    def test_a_long_body_of_a_client_that_leaves_is_whole(self):
        """The last pieces come, and the client leaves, while its Handler is not reading yet."""
        sizes = [n * 1000 + 7 for n in range(200, 520, 8)]
        piece = bytes(range(251)) * 32

        def post(s, n):
            with socket.create_connection(s.server_address[:2], timeout=10) as c:
                c.sendall(b"POST /t/post-slow HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: %d\r\n\r\n" % n)
                body = (piece * (n // len(piece) + 1))[:n]
                for i in range(0, n, 8000):
                    c.sendall(body[i:i + 8000])
                    time.sleep(0.002)
        with serving(self.door) as s:
            threads = [threading.Thread(target=post, args=(s, n)) for n in sizes]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertTrue(wait(lambda: len(s.posted) == len(sizes), 15), len(s.posted))
            self.assertEqual(sorted(map(len, s.posted)), sizes)
            for b in s.posted:
                self.assertEqual(b, (piece * (len(b) // len(piece) + 1))[:len(b)])

    def raw(self, server, sent):
        with socket.create_connection(server.server_address[:2], timeout=5) as c:
            c.sendall(sent)
            return c.recv(65536)

    def test_a_target_that_is_not_a_path_is_read_as_today(self):
        host = b" HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        for sent in (b"GET http://127.0.0.1/api/version", b"OPTIONS *", b"GET //api/version", b"GET /api/health/", b"GET /api/version/"):
            said = []
            for cls in (PLAIN, self.door):
                with serving(cls) as s:
                    said.append(self.raw(s, sent + host).split(b"\r\n")[0].split(b" ")[1])
            self.assertEqual(said[0], said[1], sent)
        for target in (b"http://127.0.0.1/api/events", b"//api/events"):
            with serving(self.door) as s, socket.create_connection(s.server_address[:2], timeout=5) as c:
                c.sendall(b"GET " + target + host)
                got = b""
                while b"data: " not in got:
                    got += c.recv(4000)
                changes.note("chat", "room-0d0d0d0d")
                while b"room-0d0d0d0d" not in got:
                    more = c.recv(4000)
                    self.assertTrue(more, got)
                    got += more
            changes.note("chat", "room-0e0e0e0e")
            self.assertTrue(wait(lambda: changes.stream_count() == 0))

    def test_too_many_or_too_long_headers_are_a_431(self):
        for more in (b"".join(b"X-%d: 1\r\n" % i for i in range(150)), b"X: " + b"a" * 70000 + b"\r\n"):
            for cls in (PLAIN, self.door):
                with serving(cls) as s:
                    got = self.raw(s, b"GET /api/changes HTTP/1.1\r\nHost: 127.0.0.1\r\n" + more + b"\r\n")
                    self.assertEqual(got.split(b" ")[1], b"431", cls)

    def test_an_unfinished_body_does_not_hold_the_connection(self):
        with mock.patch.object(dashboard, "KEEPALIVE_IDLE_S", 0.6), serving(self.door) as s:
            for trickle in (False, True):
                with socket.create_connection(s.server_address[:2], timeout=5) as c:
                    c.sendall(b"GET /api/changes HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 50\r\n\r\n")
                    got = b""
                    while not got.endswith(b"}"):
                        got += c.recv(65536)
                    self.assertIn(b" 200 ", got.split(b"\r\n")[0])
                    began = time.monotonic()
                    c.settimeout(0.1)
                    while time.monotonic() - began < 4:
                        try:
                            if trickle or time.monotonic() - began < 0.1:
                                c.sendall(b"x")
                            if c.recv(1) == b"":
                                break
                        except socket.timeout:
                            pass
                        except OSError:
                            break
                    self.assertLess(time.monotonic() - began, 3, trickle)

    def test_each_answer_is_timed_once(self):
        noted = []
        with serving(self.door) as s, mock.patch.object(
                front_door, "ON_ANSWER", lambda m, t, took: noted.append((m, t))):
            ask(s, "GET", "/api/health")
            ask(s, "GET", "/api/version?x=1")
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
            c.request("GET", "/api/events?since=0")
            r = c.getresponse()
            r.read1(4000)
            # The live line counts to its first message, while it is still open.
            want = [("GET", "/api/health"), ("GET", "/api/version?x=1"), ("GET", "/api/events?since=0")]
            self.assertTrue(wait(lambda: noted == want), noted)
            r.close()
            c.close()
            changes.note("chat", "room-0c0c0c0c")
            self.assertTrue(wait(lambda: changes.stream_count() == 0))
            self.assertEqual(noted, want)

    def test_small_writes_are_not_held_back(self):
        """Without TCP_NODELAY every answer at the door took 40 ms more."""
        seen, made = [], front_door_app.Connection.connection_made

        def connection_made(conn, transport):
            made(conn, transport)
            sock = transport.get_extra_info("socket")
            seen.append(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
        with mock.patch.object(front_door_app.Connection, "connection_made", connection_made):
            with serving(self.door) as server:
                self.assertEqual(ask(server, "GET", "/api/health")[0], 200)
        self.assertTrue(seen and all(seen), seen)

    def test_an_idle_connection_is_closed(self):
        with mock.patch.object(dashboard, "KEEPALIVE_IDLE_S", 0.4), serving(self.door) as s:
            silent = socket.create_connection(s.server_address[:2], timeout=5)
            self.assertEqual(silent.recv(1), b"")
            silent.close()
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
            ask(s, "GET", "/t/seen", conn=c)
            time.sleep(0.3)         # its time runs from its last answer
            self.assertEqual(ask(s, "GET", "/t/seen", conn=c)[0], 200)
            self.assertEqual(c.sock.recv(1), b"")
            c.close()

    def test_every_kind_of_request_is_answered_here(self):
        """None reaches today's server: not one of the list (request_kinds), nor an
        address or a method it does not have, nor one that is not plain."""
        asks = [(m, p.replace("*", "nobody")) for m, p, _, _ in request_kinds.KINDS if p != "/api/events"]
        asks += [("HEAD", p.replace("*", "nobody")) for m, p, _, _ in request_kinds.KINDS if m == "GET"]
        asks += [("GET", "/api/nothing"), ("POST", "/api/nothing"), ("PUT", "/x"), ("DELETE", "/x"),
                 ("OPTIONS", "/"), ("PATCH", "/api/room"), ("GET", "//api/version")]
        left = AssertionError("today's server was asked")
        # From elsewhere, without the token: every rule is asked, and nothing is done.
        with serving(self.door, TAILNET) as s, mock.patch.object(s, "process_request", side_effect=left) as old, \
                mock.patch.object(s, "finish_request", side_effect=left) as old2:
            for method, path in asks:
                with self.subTest((method, path)):
                    code, _, body = ask(s, method, path, body=b"{}" if method in ("POST", "PUT") else None)
                    self.assertIn(code, (200, 400, 401, 403, 404, 405, 501, 503))
            for sent in (b"GET /api/version HTTP/1.1\r\n" + b"X-A: 1\r\n" * 150, b"GET /" + b"x" * 70000 + b" HTTP/1.1\r\n",
                         b"POST /api/room/say HTTP/1.1\r\nTransfer-Encoding: chunked\r\n"):
                self.assertTrue(self.raw(s, sent + b"Host: 127.0.0.1\r\n\r\n0\r\n\r\n").startswith(b"HTTP/1.1 4"), sent[:40])
            self.assertFalse(old.called or old2.called)

    def test_reads_over_one_connection(self):
        paths = ["/", "/static/hub-line.js", "/api/health", "/api/metrics", "/api/version", "/api/sessions",
                 "/api/projects", "/api/rooms", "/api/settings", "/api/room?id=room-0", "/api/file?path=/nope",
                 "/api/nothing", "/api/pty/stream?id=none", "/api/file/download?path=/nope"]
        with serving(self.door) as s:
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=20)
            for method in ("GET", "HEAD"):
                for path in paths:
                    with self.subTest((method, path)):
                        code, _, body = ask(s, method, path, conn=c)
                        self.assertIn(code, (200, 400, 403, 404, 405))
                        self.assertEqual(bool(body), method == "GET")
            code, _, body = ask(s, "POST", "/api/links/check", body=b'{"text": "hello"}', conn=c)
            self.assertEqual(code, 200, body)
            c.close()

    # --- what is sent as it comes (#504) ----------------------------------------
    @contextlib.contextmanager
    def terminal(self):
        """A terminal that says what the test puts in its queue; who reads it."""
        q, sess = queue.Queue(), mock.Mock()
        q._start_offset = 7
        sess.subscribe.side_effect = lambda from_offset=None: (b"screen" if from_offset is None else b"", q)
        with mock.patch.object(dashboard.ptyrun, "get", lambda i: sess if i == "p1" else None):
            yield q, sess

    def test_a_terminal_streams_and_ends_as_today(self):
        said = []
        for cls in (PLAIN, self.door):
            with self.terminal() as (q, sess), serving(cls) as s:
                c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
                c.request("GET", "/api/pty/stream?id=p1")
                r = c.getresponse()
                got = [(r.status, r.getheader("Content-Type"), r.getheader("Cache-Control")), r.read1(4000)]
                for chunk in (b"\x1b[31mred", bytes(range(256)) * 300):
                    began = time.monotonic()
                    q.put(chunk)
                    data = b""
                    while not data.endswith(b"\n\n"):
                        data += r.read1(1 << 20)
                    self.assertLess(time.monotonic() - began, 1)
                    got.append(data)
                q.put(None)
                got.append(r.read())
                self.assertTrue(wait(lambda: sess.unsubscribe.called))
                c.close()
                said.append(got)
        self.assertEqual(said[0], said[1])
        self.assertEqual(said[1][1], b"id: 7\ndata: c2NyZWVu\n\n")
        self.assertEqual(said[1][-1], b"event: end\ndata: end\n\n")

    def test_a_terminal_goes_on_where_its_reader_was(self):
        with self.terminal() as (q, sess), serving(self.door) as s:
            q.put(None)
            ask(s, "GET", "/api/pty/stream?id=p1", {"Last-Event-ID": "42"})
            sess.subscribe.assert_called_once_with(from_offset=42)

    def test_a_terminal_whose_reader_left_is_let_go(self):
        with self.terminal() as (q, sess), serving(self.door) as s:
            with socket.create_connection(s.server_address[:2], timeout=5) as c:
                c.sendall(b"GET /api/pty/stream?id=p1 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                self.assertIn(b" 200 ", c.recv(4000))
            time.sleep(0.1)
            q.put(b"x")             # noticed at its next word, as today
            self.assertTrue(wait(lambda: sess.unsubscribe.called), "the terminal is still read for nobody")

    def test_a_stop_ends_a_terminals_reader(self):
        with self.terminal() as (q, sess):
            with serving(self.door) as s:
                c = socket.create_connection(s.server_address[:2], timeout=5)
                c.sendall(b"GET /api/pty/stream?id=p1 HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                self.assertIn(b" 200 ", c.recv(4000))
            c.close()
            q.put(b"x")
            self.assertTrue(wait(lambda: sess.unsubscribe.called))

    def test_a_download_is_todays(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(dashboard, "workspace_access_ok", return_value=True):
            for name, data in (("a b.pdf", b"%PDF-1.4 x"), ("page.html", b"<p>hi</p>"), ("empty.txt", b""),
                               ("large.bin", os.urandom(1 << 20) * 5 + b"end")):
                f = Path(d) / name
                f.write_bytes(data)
                url = "/api/file/download?path=" + quote(str(f))
                asks = [("GET", url), ("HEAD", url), ("GET", url + "&meta=1"), ("GET", "/api/file?path=" + quote(str(f)))]
                for ask_, a, b in self.both(*asks):
                    with self.subTest(name, asked=ask_):
                        self.assertEqual(a, b)
                        if ask_ == asks[0]:
                            self.assertEqual((b[0], b[2]), (200, data))

    def test_a_download_is_not_held_whole_and_ends_with_its_client(self):
        most, ended, n = [0], [], 200 << 20

        def slow(h):
            h.send_response(200)
            h.send_header("Content-Length", str(n))
            h.end_headers()
            try:
                for _ in range(200):
                    h.wfile.write(bytes(1 << 20))
                    most[0] += 1
            finally:
                ended.append(most[0])
        with self.reading(slow) as s:
            with socket.create_connection(s.server_address[:2], timeout=5) as c:
                c.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 16)
                c.sendall(b"GET /api/version/slow HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                self.assertIn(b" 200 ", c.recv(4000))
                time.sleep(0.5)
                self.assertLess(most[0], 20, "read far ahead of its client")
                self.assertFalse(ended)
            self.assertTrue(wait(lambda: ended), "a download went on without its client")
            self.assertLess(ended[0], 30)

    def test_a_videos_ranges_are_todays(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "v.webm"
            f.write_bytes(bytes(range(256)) * 9000)
            size = f.stat().st_size
            asks = [(m, "/api/version", h) for m in ("GET", "HEAD") for h in (
                {}, {"Range": "bytes=0-"}, {"Range": "bytes=10-19"}, {"Range": "bytes=-5"},
                {"Range": f"bytes={size}-"}, {"Range": "bytes=5-2"}, {"Range": "bytes=-"}, {"Range": "lines=1-2"})]
            with mock.patch.object(Echo, "do_GET", lambda h: h._captures_video(f, "video/webm")), \
                    mock.patch.object(request_kinds, "find", lambda m, p: request_kinds.STREAM):
                got = {(a[0], a[2].get("Range")): (x, y) for a, x, y in self.both(*asks)}
            for asked, (a, b) in got.items():
                with self.subTest(asked):
                    self.assertEqual(a, b)
            self.assertEqual([got["GET", r][1][0] for r in (None, "bytes=10-19", f"bytes={size}-")], [200, 206, 416])
            self.assertEqual(got["GET", "bytes=10-19"][1][2], bytes(range(10, 20)))

    def test_reads_answer_as_todays_server_does(self):
        gz = {"Accept-Encoding": "gzip"}
        asks = [(m, p, h) for m in ("GET", "HEAD") for h in ({}, gz, {"Connection": "close"}) for p in (
            "/", "/session", "/static/hub-line.js", "/static/nope.js", "/static/../dashboard.py", "/sw.js",
            "/api/projects", "/api/settings", "/api/rooms", "/api/room?id=room-0", "/api/room", "/api/file?path=/nope",
            "/api/captures/makers?project=nope", "/api/version#x", "/api/version?a=%zz")]
        asks += [("POST", p, {}, b) for p in ("/api/links/check", "/api/notify/status", "/api/agent/artifact-check")
                 for b in (b"{}", b"not json", b"[]", b"")]
        for ask_, a, b in self.both(*asks):
            with self.subTest(ask_):
                for r in (a, b):        # uvicorn writes the name small
                    r[1].pop("connection", None)
                self.assertEqual(a, b)

    def test_a_request_line_today_refuses_is_refused(self):
        end = b"\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
        fits = 65536 - len(b"GET ?a= HTTP/1.1\r\n")
        for path in (b"/api/version", b"/api/changes"):
            for line, code in ((b"GET " + path + b"?a=" + b"x" * (fits - len(path)) + b" HTTP/1.1", b"200"),
                               (b"GET " + path + b"?a=" + b"x" * (fits - len(path) + 1) + b" HTTP/1.1", b"414"),
                               (b"GET " + path + b" HTTP/2.0", None), (b"GET " + path + b" HTTP/3.1", None)):
                for cls in (PLAIN, self.door):
                    with self.subTest(path=path, line=line[-12:], cls=cls.__name__), serving(cls) as s:
                        got = self.raw(s, line + end)
                        # Today's 505 is a page with no head; the door cannot pass that on, and closes.
                        self.assertEqual(got.split(b" ", 2)[1] if got.startswith(b"HTTP/") else None, code)

    def test_a_question_whose_client_leaves_is_counted_as_gone(self):
        with mock.patch.object(dashboard.hub_metrics, "record") as record, serving(self.door) as s:
            with socket.create_connection(s.server_address[:2]) as c:
                c.sendall(b"POST /api/links/check HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 9\r\n\r\nabc")
                time.sleep(0.2)
            self.assertTrue(wait(lambda: record.called))
        self.assertEqual([(c.args[0], c.args[2]) for c in record.call_args_list], [("POST /api/links/check", True)])

    QUESTIONS = ("/api/links/check", "/api/notify/status", "/api/agent/artifact-check")

    @staticmethod
    def question(path, length, *headers):
        return "\r\n".join((f"POST {path} HTTP/1.1", "Host: 127.0.0.1", f"Content-Length: {length}",
                            *headers, "", "")).encode()

    def ended_after(self, c, byte_every=None, most=8) -> float:
        """Seconds until the server ends the connection, sent a byte now and then."""
        began, got = time.monotonic(), b""
        c.settimeout(byte_every or most)
        while time.monotonic() - began < most:
            try:
                if byte_every:
                    c.sendall(b"x")
                data = c.recv(4096)
                if not data:
                    break
                got += data
            except socket.timeout:
                pass
            except OSError:
                break
        self.assertEqual(got, b"")
        return time.monotonic() - began

    def test_a_question_without_access_is_refused_without_its_body(self):
        with mock.patch.object(dashboard, "KEEPALIVE_IDLE_S", 0.6), serving(self.door, TAILNET) as s:
            for path, code in zip(self.QUESTIONS, (b"401", b"401", b"403")):
                for every in (None, 0.1):
                    with self.subTest(path, every=every), \
                            socket.create_connection(s.server_address[:2], timeout=3) as c:
                        c.sendall(self.question(path, 1 << 20))
                        head, _, body = c.recv(65536).partition(b"\r\n\r\n")
                        self.assertEqual(head.split(b" ")[1], code)
                        if not body:
                            c.recv(65536)
                        self.assertLess(self.ended_after(c, every), 3)
        with serving(self.door) as s, socket.create_connection(s.server_address[:2], timeout=3) as c:
            c.sendall(self.question(self.QUESTIONS[2], 50, "Origin: https://evil.example"))
            self.assertIn(b" 403 ", c.recv(65536).split(b"\r\n")[0])

    def test_a_question_with_access_that_stalls_is_ended(self):
        for peer, paths in ((TAILNET, self.QUESTIONS[:2]), (None, self.QUESTIONS[2:])):
            with mock.patch.object(front_door_app, "BODY_S", 0.6), serving(self.door, peer) as s:
                for path in paths:
                    for every in (None, 0.1):
                        with self.subTest(path, every=every), \
                                mock.patch.object(dashboard.hub_metrics, "record") as record, \
                                socket.create_connection(s.server_address[:2], timeout=5) as c:
                            c.sendall(self.question(path, 5000, f"X-Ensemble-Token: {TOKEN}"))
                            took = self.ended_after(c, every)
                            self.assertGreater(took, 0.4)
                            self.assertLess(took, 3)
                            self.assertTrue(wait(lambda: record.called))
                            self.assertEqual([(r.args[0], r.args[2]) for r in record.call_args_list],
                                             [("POST " + path, True)])

    def test_a_refused_question_with_its_body_is_as_today(self):
        """Its connection goes on, also after a long body nobody read."""
        asks = [("POST", p, h, b) for p in self.QUESTIONS for b in (b"{}", b"x" * 900_000)
                for h in ({}, {"X-Ensemble-Token": TOKEN + "x"})]
        for ask_, a, b in self.both(*asks, peer=TAILNET):
            with self.subTest(ask_[:3]):
                self.assertEqual((a[0], a), (403 if "agent" in ask_[1] else 401, b))
        with mock.patch.object(dashboard.hub_metrics, "record") as record, serving(self.door, TAILNET) as s:
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
            for _, path, headers, body in asks:
                self.assertIn(ask(s, "POST", path, headers, body, conn=c)[0], (401, 403))
            c.close()
            self.assertTrue(wait(lambda: record.call_count >= len(asks)))
            self.assertEqual(record.call_count, len(asks))

    def test_an_unchanged_page_is_a_304(self):
        with serving(self.door) as s:
            for path in ("/", "/static/hub-line.js"):
                _, h, _ = ask(s, "GET", path)
                code, _, body = ask(s, "GET", path, {"If-None-Match": h["etag"]})
                self.assertEqual((code, body), (304, b""), path)

    def test_a_question_with_a_body_that_is_not_plain_is_answered_as_today(self):
        host = b" HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
        long = b"x" * (front_door_app.BODY_MAX + 1)
        for sent in (b"GET /api/version" + host + b"Content-Length: 2\r\n\r\nhi",
                     b"POST /api/links/check" + host + b"\r\n",
                     b"POST /api/links/check" + host + b"Content-Length: %d\r\n\r\n" % len(long) + long):
            said = []
            for cls in (PLAIN, self.door):
                with serving(cls) as s:
                    said.append(self.raw(s, sent).split(b"\r\n")[0])
            self.assertTrue(said[0].startswith(b"HTTP/1.1 "), said)
            self.assertEqual(said[0], said[1], sent[:60])

    def reading(self, answer):
        """The door, with /api/version answered by ``answer(handler)``."""
        class Reading(Echo):
            def do_GET(self):
                return answer(self) if self.path.startswith("/api/version") else super().do_GET()
        return serving(self.door, handler=Reading)

    def test_a_read_that_fails_ends_the_connection_and_is_told(self):
        def fails(h):
            raise ValueError("a bug in the read")

        def fails_midway(h):
            h.send_response(200)
            h.send_header("Content-Length", "10")
            h.end_headers()
            h.wfile.write(b"abc")
            raise ValueError("a bug in the read")
        for answer in (fails, fails_midway, lambda h: None, lambda h: h.wfile.write(b"lost\r\n\r\n")):
            told = io.StringIO()
            with self.reading(answer) as s, contextlib.redirect_stderr(told):
                with self.assertRaises((http.client.HTTPException, ConnectionResetError)):
                    ask(s, "GET", "/api/version")
                self.assertEqual("a bug in the read" in told.getvalue(), answer in (fails, fails_midway))
                self.assertEqual(ask(s, "GET", "/api/changes")[0], 200)
                self.assertEqual(dashboard.hub_metrics.snapshot()["open"], [])

    def test_a_slow_read_says_what_it_waited_on(self):
        """#522's [slow] line, for a read the front door answers on a thread of its own."""
        def slow(h):
            time.sleep(0.2)
            h._send_json(200, {})
        told = io.StringIO()
        with self.reading(slow) as s, mock.patch.object(dashboard, "SLOW_REQUEST_S", 0.1), \
                mock.patch.object(dashboard, "_SLOW", []), contextlib.redirect_stdout(told):
            self.assertEqual(ask(s, "GET", "/api/version")[0], 200)
            self.assertTrue(wait(lambda: "[slow] GET /api/version took" in told.getvalue(), 3), told.getvalue())
        if dashboard.hub_metrics.resource is not None:
            self.assertRegex(told.getvalue(), r"/api/version took \S+s \(computed 0\.\d s, waited 0\.\d s in \d+ waits")

    def test_stuck_reads_hold_up_no_other(self):
        go = threading.Event()

        def stuck(h):
            go.wait(20)
            h._send_json(200, {})
        with self.reading(stuck) as s:
            conns = [http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=20) for _ in range(60)]
            try:
                for c in conns:
                    c.request("GET", "/api/version")
                began = time.monotonic()
                self.assertEqual(ask(s, "GET", "/api/health")[0], 200)
                self.assertLess(time.monotonic() - began, 5)
            finally:
                go.set()
            self.assertEqual([c.getresponse().status for c in conns], [200] * 60)
            for c in conns:
                c.close()

    def test_a_read_stops_when_its_client_leaves(self):
        ended = []

        def long(h):
            try:
                for _ in range(500):
                    dashboard.hub_metrics.checkpoint()
                    time.sleep(0.02)
                ended.append("ran on")
            except dashboard.hub_metrics.ClientGone:
                ended.append("stopped")
                raise
        told = io.StringIO()
        with mock.patch.object(dashboard.hub_metrics, "CANCELLABLE", {"GET /api/version"}), \
                self.reading(long) as s, contextlib.redirect_stderr(told):
            with socket.create_connection(s.server_address[:2]) as c:
                c.sendall(b"GET /api/version HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                time.sleep(0.2)
            self.assertTrue(wait(lambda: ended), "the read went on")
        self.assertEqual((ended, told.getvalue()), (["stopped"], ""))

    def test_the_threads_of_reads_are_used_again_and_end(self):
        w = front_door_app.Workers(idle_s=0.2)
        ran, lock = [], threading.Lock()

        def job():
            with lock:
                ran.append(threading.get_ident())
        for _ in range(20):         # one after the other: one thread
            n = len(ran)
            w.submit(job)
            self.assertTrue(wait(lambda: len(ran) > n and w._free == 1))
        self.assertEqual(len(set(ran)), 1)
        self.assertTrue(wait(lambda: w._free == 0), "an idle thread stayed")
        w.idle_s = 0.001            # jobs put just as a thread gives up
        ran.clear()
        for i in range(3000):
            w.submit(job)
            if i % 3 == 0:
                time.sleep(0.001)
        self.assertTrue(wait(lambda: len(ran) == 3000), len(ran))
        self.assertTrue(wait(lambda: w._free == 0))

    # --- the writes (#503) ------------------------------------------------------
    WRITES = [(m, p.replace("*", "nobody")) for m, p, kind, _ in request_kinds.KINDS
              if kind == request_kinds.WRITE]

    def page(self, server, **more) -> dict:
        """The headers of the dashboard page's own request."""
        port = server.server_address[1]
        return {"Cookie": f"ensemble_ui_{port}={dashboard._UI_KEY}", "Origin": f"http://127.0.0.1:{port}", **more}

    def codes(self, method, path, body, headers=None, peer=None, page=False):
        """[(status, body)] of a write at today's server and at the door."""
        got = []
        for cls in (PLAIN, self.door):
            with serving(cls, peer) as s, mock.patch.object(dashboard, "_UI_PORT", None):
                sent = {**(self.page(s) if page else {}), **(headers or {})}
                code, _, answer = ask(s, method, path, sent, body)
                got.append((code, answer))
        return got

    def refused(self, code, error, *asked, **how):
        a, b = self.codes(*asked, **how)
        self.assertEqual(a, b)
        self.assertEqual((a[0], json.loads(a[1]).get("error")), (code, error), asked)

    def test_rule_every_write_needs_the_token_from_elsewhere(self):
        self.assertGreater(len(self.WRITES), 120)
        wrong = {"X-Ensemble-Token": TOKEN + "x"}
        asks = [(m, p, h, b"{}") for m, p in self.WRITES for h in ({}, wrong)]
        for ask_, a, b in self.both(*asks, peer=TAILNET):
            with self.subTest(ask_[:3]):
                self.assertEqual(a, b)
                self.assertEqual(a[0], 403 if ask_[1] == "/api/agent/hook" else 401)

    def test_rule_a_proxy_or_another_host_name_is_not_this_machine(self):
        asks = [(m, p, h, b"{}") for m, p in self.WRITES
                for h in ({"X-Forwarded-For": "127.0.0.1"}, {"Host": "evil.example"})]
        for ask_, a, b in self.both(*asks):
            with self.subTest(ask_[:3]):
                self.assertEqual(a, b)
                self.assertIn(a[0], (401, 403))

    def test_rule_the_token_lets_a_write_in(self):
        for h in ({"X-Ensemble-Token": TOKEN}, {"Cookie": f"ensemble_token={TOKEN}"},
                  {"Authorization": f"Bearer {TOKEN}"}):
            a, b = self.codes("POST", "/api/page-log", b'{"what": "test", "msg": "x"}', h, peer=TAILNET)
            self.assertEqual((a, a[0]), (b, 200))

    def test_rule_hooks_are_for_this_machine_only(self):
        self.refused(403, "loopback_only", "POST", "/api/agent/hook", b"{}", {"X-Ensemble-Token": TOKEN}, peer=TAILNET)

    def test_rule_no_page_of_another_site(self):
        evil = {"Origin": "https://evil.example"}
        for path in ("/api/agent/hook", "/api/page-log"):
            self.refused(403, "cross_origin", "POST", path, b"{}", evil)
        for path in ("/api/files/upload?project=p&path=a", "/api/files/mkdir", "/api/room/attachment?room=room-0"):
            a, b = self.codes("POST", path, b"{}", evil)
            self.assertEqual((a, a[0]), (b, 403), path)

    PAGE_ONLY = (("PUT", "/api/settings", b'{"projectsRoot": "/nope"}', "forbidden"),
                 ("PUT", "/api/settings", b'{"remoteAccessEnabled": true}', "forbidden"),
                 ("PUT", "/api/settings", b'{"experimental": true}', "forbidden"),
                 ("PUT", "/api/settings", b'{"database": true}', "forbidden"),
                 ("POST", "/api/notify/remove", b'{"id": "nobody"}', "page_only"),
                 ("POST", "/api/database", b'{"do": "check"}', "forbidden"))

    def test_rule_page_only(self):
        """Not for a program without the page's key, one with a room's token,
        a page of another origin, or an agent's process that has the key."""
        for method, path, body, error in self.PAGE_ONLY:
            with self.subTest(path, body=body):
                self.refused(403, error, method, path, body)
                self.refused(403, error, method, path, body, {"Authorization": "Bearer nobody"}, page=True)
                self.refused(403, error, method, path, body, {"Origin": "http://127.0.0.1:1"}, page=True)
                with mock.patch.object(dashboard.peer_process, "from_agent", return_value="an agent sent it"):
                    self.refused(403, error, method, path, body, page=True)
        with mock.patch.object(dashboard.peer_process, "from_agent", return_value=""):
            a, b = self.codes("POST", "/api/notify/remove", b'{"id": "nobody"}', page=True)
            self.assertEqual((a, a[0]), (b, 200))

    def test_rule_the_sender_is_looked_up_by_its_own_connection(self):
        seen = []
        with serving(self.door) as s, mock.patch.object(dashboard, "_UI_PORT", None), mock.patch.object(
                dashboard.peer_process, "from_agent", side_effect=lambda *a: seen.append(a[:2]) or ""):
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=10)
            self.assertEqual(ask(s, "POST", "/api/notify/remove", self.page(s), b'{"id": "x"}', conn=c)[0], 200)
            self.assertEqual(seen, [(c.sock.getsockname(), c.sock.getpeername())])
            c.close()

    def test_rule_agents_tools_need_a_rooms_token(self):
        call = b'{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}'
        self.refused(401, "unauthorized", "POST", "/mcp", call)
        self.refused(401, "unauthorized", "POST", "/mcp", call, {"Authorization": "Bearer nobody"})
        with mock.patch.object(dashboard.chatroom, "resolve_token",
                               side_effect=lambda t: ("room-0", "claude") if t == "a-room" else None):
            a, b = self.codes("POST", "/mcp", call, {"Authorization": "Bearer a-room"})
        self.assertEqual((a, a[0]), (b, 200))
        self.assertIn(b"ensemble_whoami", a[1])

    def test_no_build_stands_aside_for_an_agents_call(self):
        # #523: a chat's build waits for the pages' requests, never for these: long by nature.
        long = []

        def answer(h, data):
            long.append(threading.get_ident() in dashboard._LONG)
            h._send_json(200, {})

        with mock.patch.object(dashboard.Handler, "_handle_mcp", answer):
            a, b = self.codes("POST", "/mcp", b"{}")
        self.assertEqual((a, a[0], long), (b, 200, [True, True]))
        self.assertTrue(wait(lambda: not dashboard._LONG))

    def test_rule_who_may_restart(self):
        a, b = self.codes("POST", "/api/restart/drain", b"{}")
        self.assertEqual((a, a[0]), (b, 403))
        a, b = self.codes("POST", "/api/restart/drain", b"{}", {"Authorization": "Bearer nobody"}, page=True)
        self.assertEqual((a, a[0]), (b, 403))
        for op in ("snapshot", "restore", "host-stop", "prepare", "external-drain", "external-cancel", "typing-check"):
            for held in ("", "the-lease"):
                with mock.patch.object(dashboard, "_current_restart_lease", return_value=held):
                    self.refused(403, "not_allowed", "POST", "/api/restart/" + op, b'{"lease": "another"}', page=True)

    def test_rule_a_hub_that_only_looks_takes_no_write(self):
        with mock.patch.dict(os.environ, ENSEMBLE_PTY_PREFLIGHT="1"):
            for method, path in (("POST", "/api/room/say"), ("PUT", "/api/settings"), ("DELETE", "/api/label/x")):
                self.refused(503, "read_only_preflight", method, path, b"{}")

    def test_rule_a_hub_still_starting_holds_a_write(self):
        with mock.patch.object(startup, "is_ready", lambda: False), \
                mock.patch.object(startup, "is_booted", lambda: False), \
                mock.patch.object(startup, "wait_booted", lambda s: False):
            for method, path in (("POST", "/api/room/say"), ("PUT", "/api/settings"), ("POST", "/api/agent/hook")):
                a, b = self.codes(method, path, b"{}")
                self.assertEqual((a[0], json.loads(a[1])["error"]), (503, "starting"))
                self.assertEqual((b[0], json.loads(b[1])["error"]), (503, "starting"))

    @contextlib.contextmanager
    def writes_do(self, what):
        """/api/page-log runs ``what(handler, body)`` instead."""
        def do_post(h):
            what(h, h.rfile.read(int(h.headers.get("Content-Length") or 0)))
        with mock.patch.object(Echo, "do_POST", do_post):
            yield

    def test_a_write_of_a_client_that_leaves_is_done_to_its_end(self):
        """Also what comes after its answer: an agent's hook hangs up at once."""
        done = []

        def what(h, body):
            time.sleep(0.05)
            h._send_json(200, {"ok": True})
            done.append(body)
        with self.writes_do(what), serving(self.door) as s:
            for size in (5, 300_000):
                for wait_s in (0, 0.01):
                    with self.subTest(size=size, wait_s=wait_s), \
                            mock.patch.object(dashboard.hub_metrics, "record") as record:
                        done.clear()
                        body = os.urandom(size)
                        with socket.create_connection(s.server_address[:2], timeout=5) as c:
                            c.sendall(self.question("/api/page-log", size))
                            time.sleep(wait_s)
                            c.sendall(body)
                        self.assertTrue(wait(lambda: done), "the write was lost")
                        self.assertEqual(done, [body])
                        self.assertTrue(wait(lambda: record.called))
                        self.assertEqual([(r.args[0], r.args[2]) for r in record.call_args_list],
                                         [("POST /api/page-log", True)])

    def test_an_answer_leaves_before_what_comes_after_it(self):
        """And the connection's next request waits for the end of that."""
        go, order = threading.Event(), []

        def what(h, body):
            h._send_json(200, {"ok": True})
            if body == b"1":
                go.wait(5)
            order.append(body)
        with self.writes_do(what), serving(self.door) as s:
            c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
            self.assertEqual(ask(s, "POST", "/api/page-log", {}, b"1", conn=c)[0], 200)
            self.assertEqual(order, [])
            threading.Timer(0.3, go.set).start()
            self.assertEqual(ask(s, "POST", "/api/page-log", {}, b"2", conn=c)[0], 200)
            self.assertTrue(wait(lambda: len(order) == 2))
            self.assertEqual(order, [b"1", b"2"])
            # Also one that is answered on the event loop (Native).
            go.clear()
            order.clear()
            self.assertEqual(ask(s, "POST", "/api/page-log", {}, b"1", conn=c)[0], 200)
            threading.Timer(0.3, go.set).start()
            self.assertEqual(ask(s, "GET", "/api/changes", conn=c)[0], 200)
            self.assertEqual(order, [b"1"])
            c.close()

    def test_a_refused_upload_gets_its_answer(self):
        """Also when most of its body is still to come: today's server reads
        and drops the rest, so the client is not reset before it has read why."""
        with tempfile.TemporaryDirectory() as d:
            home = os.path.realpath(d)
            Path(home, "there.bin").write_bytes(b"x")
            with mock.patch.object(dashboard, "files_target", lambda p: ({"id": "p"}, home)):
                for size in (3_000_000, 30_000_000):
                    body = b"x" * size
                    for path, code in (("/api/files/upload?project=p&path=there.bin", 409),
                                       ("/api/files/upload?project=p&path=../out.bin", 400),
                                       ("/api/room/attachment?room=room-none&name=a.bin", 404),
                                       ("/api/projects/icon", 413)):
                        for _ in range(3):
                            with self.subTest(path, size=size):
                                a, b = self.codes("POST", path, body, page=True)
                                self.assertEqual(a, b)
                                self.assertEqual(a[0], code, a[1][:200])
            self.assertEqual(os.listdir(home), ["there.bin"])

    def test_a_refused_upload_that_stalls_is_ended(self):
        def what(h, body):
            h._send_json(409, {"error": "exists"})
            h._files_drain(h.rfile.left)
        with mock.patch.object(Echo, "do_POST", lambda h: what(h, b"")), serving(self.door) as s, \
                mock.patch.object(front_door_app, "STALL_S", 0.4), \
                socket.create_connection(s.server_address[:2], timeout=5) as c:
            c.sendall(self.question("/api/files/upload?project=p&path=a", 3_000_000) + b"some")
            got = b""
            while not got.endswith(b"}"):
                got += c.recv(65536) or self.fail(f"ended early: {got!r}")
            self.assertEqual(got.split(b" ")[1], b"409")
            self.assertLess(self.ended_after(c), 3)

    def test_an_answer_that_does_not_say_its_length_is_whole(self):
        """Not even when its text looks like a head."""
        def what(h, body):
            h.send_response(200)
            h.send_header("Connection", "close")
            h.end_headers()
            h.wfile.write(b"a\r\nContent-Length: 1\r\n\r\nb")
            h.wfile.write(b"the end")
        with self.writes_do(what), serving(self.door) as s:
            self.assertTrue(ask(s, "POST", "/api/page-log", {}, b"1")[2].endswith(b"bthe end"))

    def test_a_stop_while_a_write_runs_is_quiet(self):
        go = threading.Event()
        self.addCleanup(go.set)

        def what(h, body):
            h._send_json(200, {"ok": True})
            go.wait(10)
        with mock.patch.object(front_door_app, "STOP_S", 0.2), self.assertNoLogs("uvicorn.error", "ERROR"), \
                self.writes_do(what), serving(self.door) as s:
            self.assertEqual(ask(s, "POST", "/api/page-log", {}, b"1")[0], 200)
            # And while another request waits for the end of the write.
            for path in ("/api/health", "/api/changes"):
                c = http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5)
                self.addCleanup(c.close)
                self.assertEqual(ask(s, "POST", "/api/page-log", {}, b"1", conn=c)[0], 200)
                c.request("GET", path)
            time.sleep(0.2)

    def test_a_large_file_is_not_held_whole(self):
        most, sizes = [0], []

        def what(h, body):
            sizes.append(len(body))
            left = int(h.headers["X-Left"])
            while left:
                got = h.rfile.raw.read(min(left, 1 << 20))
                self.assertTrue(got)
                left -= len(got)
                most[0] = max(most[0], len(h.rfile.raw._have))
            h._send_json(200, {"ok": True})
        n = 30_000_000
        with self.writes_do(lambda h, b: None), serving(self.door) as s:
            def do_post(h):
                h.rfile.left = 0
                what(h, b"")
            with mock.patch.object(Echo, "do_POST", do_post):
                self.assertEqual(ask(s, "POST", "/api/files/upload", {"X-Left": str(n)}, b"x" * n)[0], 200)
        self.assertLess(most[0], 1 << 20)

    def test_a_write_without_access_is_refused_without_its_body(self):
        with mock.patch.object(dashboard, "KEEPALIVE_IDLE_S", 0.6), serving(self.door, TAILNET) as s:
            for path, code in (("/api/room/say", b"401"), ("/api/files/upload", b"401"), ("/api/agent/hook", b"403")):
                with self.subTest(path), socket.create_connection(s.server_address[:2], timeout=3) as c:
                    c.sendall(self.question(path, 1 << 20))
                    self.assertEqual(c.recv(65536).split(b" ")[1], code)

    def test_a_long_write_without_access_is_told_that_the_connection_ends(self):
        for size, ends in ((dashboard.BODY_DRAIN_MAX + 1, True), (2, False)):
            for cls in (PLAIN, self.door):
                with self.subTest(size=size, door=cls is self.door), serving(cls) as s, \
                        socket.create_connection(s.server_address[:2], timeout=5) as c:
                    c.sendall(self.question("/api/agent/hook", size, "Origin: http://elsewhere.example")
                              + (b"" if ends else b"{}"))
                    got = b""
                    while not got.endswith(b"}"):
                        got += c.recv(65536) or self.fail(f"ended early: {got!r}")
                    self.assertEqual(got.split(b" ")[1], b"403")
                    self.assertEqual(b"\r\nconnection: close\r\n" in got.lower(), ends, got)
                    if ends:
                        self.assertLess(self.ended_after(c), 3)

    def test_a_write_that_stalls_ends_and_does_nothing(self):
        done = []
        with mock.patch.object(front_door_app, "STALL_S", 0.4), serving(self.door) as s, \
                self.writes_do(lambda h, body: done.append(body)), \
                socket.create_connection(s.server_address[:2], timeout=5) as c:
            c.sendall(self.question("/api/page-log", 5000) + b"some")
            self.assertLess(self.ended_after(c), 3)
        self.assertEqual(done, [])

    def test_a_write_says_continue_and_takes_no_length_as_none(self):
        with serving(self.door) as s, socket.create_connection(s.server_address[:2], timeout=5) as c:
            c.sendall(self.question("/api/page-log", 2, "Expect: 100-continue"))
            self.assertTrue(c.recv(100).startswith(b"HTTP/1.1 100"))
            c.sendall(b"{}")
            self.assertTrue(c.recv(4000).startswith(b"HTTP/1.1 200"))
        for cls in (PLAIN, self.door):
            with serving(cls) as s:
                got = self.raw(s, b"POST /api/files/upload?project=p&path=a HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                self.assertIn(b" 411 ", got.split(b"\r\n")[0])

    def test_a_write_that_fails_ends_the_connection(self):
        def what(h, body):
            raise ValueError("no such luck")
        with self.writes_do(what), serving(self.door) as s, \
                mock.patch.object(s, "handle_error") as told:
            with self.assertRaises((http.client.RemoteDisconnected, ConnectionResetError)):
                ask(s, "POST", "/api/page-log", {}, b"{}")
            self.assertTrue(told.called)

    def test_todays_server_takes_the_port_if_the_door_fails(self):
        with mock.patch.object(front_door_app, "make_app", side_effect=RuntimeError("broken")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with serving(self.door) as s:
                self.assertEqual(ask(s, "GET", "/api/version")[0], 200)

    def test_todays_server_takes_the_port_if_the_door_fails_later(self):
        async def fails(server):
            await server.stop.wait()
            raise RuntimeError("broken")
        with mock.patch.object(front_door_app._Uvicorn, "main_loop", fails), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with serving(self.door) as s:
                self.assertEqual(ask(s, "GET", "/api/version")[0], 200)
                s._loop.call_soon_threadsafe(s._server.stop.set)
                self.assertTrue(wait(lambda: s._plain))
                self.assertEqual(front_door.health()["error"], "stopped: RuntimeError: broken")
                self.assertEqual(ask(s, "GET", "/api/version")[0], 200)




@unittest.skipIf(front_door_app is None, "the front door's packages are not installed")
@unittest.skipIf(os.name == "nt", "ends the hub and its helper with POSIX signals")
class RealHubTests(unittest.TestCase):
    """dashboard.py itself, started as a person starts it, its home a scratch folder."""

    @unittest.skipUnless(experimental.allowed(), "the database needs Experimental, not offered to this user")
    def test_the_indexer_helper_runs_behind_the_door(self):
        # #493's helper is a program the hub starts; both servers show its state
        # and the search it serves finds a room's words.
        with tempfile.TemporaryDirectory(prefix="ens-door-hub-", ignore_cleanup_errors=True) as home:
            state = Path(home) / ".ensemble"
            (state / "rooms").mkdir(parents=True)
            (state / "settings.json").write_text(json.dumps(
                {"experimental": True, "database": True, "setupWizardDone": True}), encoding="utf-8")
            (state / "rooms" / "room-1.json").write_text(json.dumps(
                {"id": "room-1", "no": 1, "title": "Bicycle", "spec": "", "updatedAt": 5, "messages": [
                    {"id": "m1", "ts": 100, "from": "user", "to": "claude", "text": "the brakes squeal"}]}),
                encoding="utf-8")
            with socket.socket() as s:
                s.bind((LOOPBACK_HOST, 0))
                port = s.getsockname()[1]
            log = Path(home) / "hub.log"
            env = {k: v for k, v in os.environ.items() if not k.startswith("ENSEMBLE_")}
            env.update(HOME=home, USERPROFILE=home, ENSEMBLE_TEST_HOME=home, CODEX_HOME=str(Path(home) / ".codex"),
                       ENSEMBLE_BIND=LOOPBACK_HOST, ENSEMBLE_FRONT_DOOR="1", PYTHONIOENCODING="utf-8")
            hub = subprocess.Popen([sys.executable, str(ROOT / "dashboard.py"), "--port", str(port), "--log", str(log)],
                                   cwd=str(ROOT), env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            def get(path):
                c = http.client.HTTPConnection(LOOPBACK_HOST, port, timeout=30)
                try:
                    c.request("GET", path)
                    return json.loads(c.getresponse().read())
                finally:
                    c.close()

            def until(what, seconds=90):
                end, got = time.monotonic() + seconds, None
                while time.monotonic() < end and hub.poll() is None:
                    with contextlib.suppress(OSError, ValueError, http.client.HTTPException):
                        got = get("/api/health")
                        if what(got):
                            return got
                    time.sleep(0.1)
                self.fail(f"{got}\n{log.read_text(encoding='utf-8', errors='replace')[-3000:]}")

            pids = []
            try:
                helper = until(lambda h: h.get("indexer", {}).get("state") == "on" and h["phase"] != "starting")["indexer"]
                pids.append(helper["pid"])
                self.assertEqual((helper["left"], helper["starts"]), (0, 1))
                self.assertIn("[front door] on: ", log.read_text(encoding="utf-8"), "the front door has the port")
                self.assertIn("the brakes squeal", json.dumps(get("/api/find?q=brakes&seq=1")))
                os.kill(helper["pid"], signal.SIGTERM)
                again = until(lambda h: h["indexer"].get("state") == "on" and h["indexer"]["pid"] != helper["pid"])
                pids.append(again["indexer"]["pid"])
                self.assertEqual(again["indexer"]["starts"], 2)
                hub.send_signal(signal.SIGINT)
                hub.wait(30)
                end = time.monotonic() + 10
                while time.monotonic() < end and dashboard.pid_alive(pids[-1]):
                    time.sleep(0.1)
                self.assertFalse(dashboard.pid_alive(pids[-1]), "the helper ends with the hub")
            finally:
                if hub.poll() is None:
                    hub.kill()
                    hub.wait(10)
                with contextlib.suppress(OSError, ValueError, KeyError):
                    os.kill(json.loads((state / "pty-host.json").read_text(encoding="utf-8"))["pid"], signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()

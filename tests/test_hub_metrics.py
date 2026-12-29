"""#485: /api/metrics, /api/debug/stacks, and a request whose client left
stopping at its next check point, with no traceback."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import hub_metrics  # noqa: E402


class RouteOf(unittest.TestCase):
    def test_ids_and_queries_fold(self):
        self.assertEqual(hub_metrics.route_of("get", "/api/room?id=room-1a2b3c4d"), "GET /api/room")
        self.assertEqual(hub_metrics.route_of("GET", "/api/rooms/room-1a2b3c4d/messages"),
                         "GET /api/rooms/:id/messages")
        self.assertEqual(hub_metrics.route_of("GET", "/api/tasks/18"), "GET /api/tasks/:id")
        self.assertEqual(hub_metrics.route_of("GET", "/static/app.js?v=3"), "GET /static/*")
        self.assertEqual(hub_metrics.route_of("GET", "/session"), "GET /session")
        self.assertEqual(hub_metrics.route_of("GET", "/api/file-at/home/someone/Notes/secret.md"), "GET /api/file-at/*")
        self.assertEqual(hub_metrics.route_of("GET", "/wp-login.php"), "GET other")

    def test_routes_are_capped(self):
        with mock.patch.object(hub_metrics, "_SAMPLES", {}), \
                mock.patch.object(hub_metrics, "ROUTES_MAX", 3):
            for i in range(10):
                hub_metrics.record(f"GET /api/x{i}", 0.01)
            self.assertLessEqual(len(hub_metrics._SAMPLES), 4)
            self.assertIn("other", hub_metrics._SAMPLES)


class Readings(unittest.TestCase):
    def test_percentiles_and_window(self):
        with mock.patch.object(hub_metrics, "_SAMPLES", {}), \
                mock.patch.object(hub_metrics, "_TOTAL", __import__("collections").Counter()), \
                mock.patch.object(hub_metrics, "_GONE_TOTAL", __import__("collections").Counter()):
            for ms in range(1, 101):
                hub_metrics.record("GET /api/t", ms / 1000, gone=(ms == 100))
            # One answer older than the window is not in the readings.
            hub_metrics._SAMPLES["GET /api/t"].appendleft((time.monotonic() - 2 * hub_metrics.WINDOW_S, 9.0, False))
            hub_metrics._prune(hub_metrics._SAMPLES["GET /api/t"], time.monotonic())
            e = hub_metrics.snapshot()["endpoints"]["GET /api/t"]
            self.assertEqual(e["count"], 100)
            self.assertEqual(e["gone"], 1)
            self.assertEqual(e["p50Ms"], 50)
            self.assertEqual(e["p95Ms"], 95)
            self.assertEqual(e["maxMs"], 100)

    def test_malloc_arenas_are_capped_unless_the_environment_says(self):
        with mock.patch.object(hub_metrics, "MALLOC_ARENA_MAX", None), \
                mock.patch.dict(os.environ, {"MALLOC_ARENA_MAX": "4"}):
            self.assertEqual(hub_metrics.limit_malloc_arenas(), 4)
        env = {k: v for k, v in os.environ.items() if k != "MALLOC_ARENA_MAX"}
        with mock.patch.object(hub_metrics, "MALLOC_ARENA_MAX", None), mock.patch.dict(os.environ, env, clear=True):
            want = 2 if sys.platform.startswith("linux") else None
            self.assertEqual(hub_metrics.limit_malloc_arenas(), want)
            self.assertEqual(hub_metrics.snapshot()["mallocArenaMax"], want)

    def test_nearest_rank_on_small_and_round_counts(self):
        # nearest rank: the ceil(q/100 * n)-th smallest value
        for n, p50, p95 in ((1, 1, 1), (2, 1, 2), (6, 3, 6), (10, 5, 10), (20, 10, 19), (60, 30, 57), (100, 50, 95)):
            vals = [float(v) for v in range(1, n + 1)]
            self.assertEqual(hub_metrics._pct(vals, 50), p50, n)
            self.assertEqual(hub_metrics._pct(vals, 95), p95, n)
        self.assertEqual(hub_metrics._pct([], 95), 0.0)

    def test_shared_work_is_never_cut_short(self):
        hub_metrics._REQ.sock, hub_metrics._REQ.gone, hub_metrics._REQ.shared = object(), True, 0
        try:
            with hub_metrics.shared():
                hub_metrics.checkpoint()        # no raise: others wait for this work
            with self.assertRaises(hub_metrics.ClientGone):
                hub_metrics.checkpoint()
        finally:
            hub_metrics._REQ.sock, hub_metrics._REQ.gone = None, False

    def test_a_wait_for_a_lock_stops_when_the_client_left(self):
        lock = threading.Lock()
        lock.acquire()
        hub_metrics._REQ.sock, hub_metrics._REQ.gone, hub_metrics._REQ.shared = object(), True, 0
        try:
            with self.assertRaises(hub_metrics.ClientGone):
                hub_metrics.acquire(lock, step_s=0.01)
        finally:
            hub_metrics._REQ.sock, hub_metrics._REQ.gone = None, False
            lock.release()


class Served(unittest.TestCase):
    """A hub in a thread on a throwaway folder."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-485-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        state = base / "state"
        state.mkdir()
        for d in ("transcripts", "cs", "EnsembleProjects"):
            (base / d).mkdir()
        cls.annotated = []
        cls.rooms = [{"id": f"room-{i:08x}", "name": f"r{i}"} for i in range(400)]

        def slow_annotate(r):
            cls.annotated.append(r["id"])
            time.sleep(0.01)
            return r
        patches = [
            mock.patch.object(dashboard, "PROJECTS_ROOT", base / "EnsembleProjects"),
            mock.patch.object(dashboard, "DASHBOARD_DIR", state),
            mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
            mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
            mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
            mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
            mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
            mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(chatroom, "list_rooms", lambda *a, **k: list(cls.rooms)),
            mock.patch.object(dashboard, "_annotate_room_liveness", slow_annotate),
            mock.patch.object(dashboard, "load_live", lambda: []),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
            mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        ]
        for p in patches:
            p.start()
            cls.addClassCleanup(p.stop)
        cls.server = dashboard.HubServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()

    def test_metrics_fields(self):
        self.get("/api/rooms")
        status, body = self.get("/api/metrics")
        self.assertEqual(status, 200)
        m = json.loads(body)
        for k in ("schema", "pid", "uptimeS", "windowS", "rssBytes", "rssMb", "rssPeakBytes", "threads", "mallocArenaMax",
                  "openRequests", "oldestOpenS", "open", "requestsTotal", "goneTotal", "endpoints", "caches"):
            self.assertIn(k, m)
        self.assertEqual(m["schema"], 1)
        self.assertEqual(m["pid"], os.getpid())
        self.assertGreater(m["rssBytes"], 0)
        rooms = m["endpoints"]["GET /api/rooms"]
        for k in ("count", "gone", "p50Ms", "p95Ms", "maxMs", "totalCount"):
            self.assertIn(k, rooms)
        self.assertGreaterEqual(rooms["count"], 1)
        # The metrics request itself is the one open.
        self.assertTrue(any(o.get("route") == "GET /api/metrics" for o in m["open"]), m["open"])

    def test_stacks_on_this_machine_only(self):
        status, body = self.get("/api/debug/stacks")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("GET /api/debug/stacks", text)
        self.assertIn("serve_forever", text)
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/api/debug/stacks", {dashboard._PROXY_HEADERS[0]: "203.0.113.9"})
        # Through a proxy: refused (401 without the hub's token, 403 with it).
        self.assertIn(e.exception.code, (401, 403))

    def test_a_request_whose_client_left_stops_without_a_traceback(self):
        before = hub_metrics.snapshot()["goneTotal"]
        self.annotated.clear()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            s = socket.create_connection(self.server.server_address)
            port = self.server.server_address[1]
            s.sendall(f"GET /api/rooms HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
            deadline = time.time() + 5
            while not self.annotated and time.time() < deadline:
                time.sleep(0.01)
            s.close()           # the page gave up
            deadline = time.time() + 10
            while hub_metrics.snapshot()["goneTotal"] == before and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.3)
        # 400 rooms at 10 ms is 4 s of work; it stopped within a check or two.
        self.assertGreater(len(self.annotated), 0)
        self.assertLess(len(self.annotated), 100, "the build went on after the client left")
        self.assertEqual(hub_metrics.snapshot()["goneTotal"], before + 1)
        self.assertGreaterEqual(hub_metrics.snapshot()["endpoints"]["GET /api/rooms"]["gone"], 1)
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("ClientGone", err.getvalue())

    def test_a_client_that_stays_gets_the_whole_answer(self):
        self.annotated.clear()
        status, body = self.get("/api/rooms")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)), len(self.rooms))


if __name__ == "__main__":
    unittest.main()

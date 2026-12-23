"""The hub started for real (dashboard.main), alone and as two copies on one
throwaway state (#498): the steps that must run once run in one copy, what one
copy is asked another shows, and a copy that ends is taken over from."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Hub:
    """One process of the hub. No ENSEMBLE_* of whoever runs the tests reaches it."""

    def __init__(self, home: Path, name: str, shared: bool):
        self.port, self.log = free_port(), home / f"{name}.log"
        env = {k: v for k, v in os.environ.items() if not k.startswith("ENSEMBLE_")}
        env.update(HOME=str(home), USERPROFILE=str(home), ENSEMBLE_BIND="127.0.0.1", ENSEMBLE_NO_MOVE_CHECK="1",
                   PYTHONUTF8="1", ENSEMBLE_RESTART_NO_TASK="1", ENSEMBLE_SHARED_STATE="1" if shared else "0")
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "dashboard.py"), "--port", str(self.port),
                                      "--log", str(self.log)], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def ask(self, path: str, body: dict | None = None, method: str | None = None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}",
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise AssertionError(f"{path}: {e.code} {e.read()[:500]!r}") from e

    def cookie(self) -> tuple:
        """The page's cookie, name and value."""
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/", headers={
            "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "none", "Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.headers["Set-Cookie"].split(";")[0].split("=", 1)[0], r.headers["Set-Cookie"].split(";")[0]

    def ready(self) -> dict:
        end = time.monotonic() + 60
        while time.monotonic() < end:
            if self.proc.poll() is not None:
                break
            try:
                got = self.ask("/api/health")
                if got.get("phase") == "ready" or got.get("ready"):
                    return got
            except OSError:
                pass
            time.sleep(0.05)
        raise AssertionError(f"not ready: {self.said()[-3000:]}")

    def said(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace") if self.log.exists() else ""

    def end(self) -> None:
        self.proc.kill()
        self.proc.wait(10)


def soon(what, want, within: float):
    end = time.monotonic() + within
    while True:
        got = what()
        if got == want:
            return
        if time.monotonic() > end:
            raise AssertionError(f"{got!r}, not {want!r}, after {within} s")
        time.sleep(0.05)


class Main(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.addCleanup(self._end_host)

    def _end_host(self):
        """The terminal host of this home outlives its hubs: ended by its own call."""
        from backends.ptyhost import connect
        try:
            host = connect(self.home / ".ensemble", start=False)
            if host:
                host.call("shutdown")
        except (OSError, ConnectionError, RuntimeError):
            pass

    def hub(self, name: str, shared: bool) -> Hub:
        h = Hub(self.home, name, shared)
        self.addCleanup(h.end)
        return h

    def clean(self, *hubs: Hub):
        for h in hubs:
            for bad in ("Traceback", "[copies] f", "skipped:"):
                self.assertNotIn(bad, h.said())

    def test_alone(self):
        h = self.hub("one", False)
        self.assertNotIn("copies", h.ready())
        self.assertFalse((self.home / ".ensemble" / "copies").exists())
        self.clean(h)

    def test_two_copies(self):
        a, b = self.hub("a", True), self.hub("b", True)     # on a new state, at once
        for h in (a, b):
            h.ready()
        health = [h.ask("/api/health")["copies"] for h in (a, b)]
        self.assertEqual([c["copies"] for c in health], [2, 2])
        self.assertEqual(sorted(c["lead"] for c in health), [False, True])
        first, other = (a, b) if health[0]["lead"] else (b, a)
        project = other.ask("/api/projects/new", {
            "name": "Shared", "kind": "documents", "path": str(self.home / "Shared")})["project"]
        self.assertIn(project["id"], [p["id"] for p in first.ask("/api/projects")["projects"]])
        # Drafts made in both at once: each has a number of its own, both show all.
        with ThreadPoolExecutor(2) as pool:
            made = list(pool.map(lambda i: (a, b)[i % 2].ask("/api/room/new", {
                "title": f"task {i}", "projectId": project["id"], "start": False,
                "agents": [{"identity": "claude", "agent": "claude"}]})["room"], range(8)))
        self.assertEqual(sorted(r["no"] for r in made), list(range(1, 9)))
        # What a copy that does not lead has ready of its own for a request.
        self.assertEqual(a.cookie(), b.cookie(), "a page one copy served writes through the other")
        tried = first.ask("/api/backup/now", {}, "PUT")
        self.assertIn("ok", tried)
        soon(lambda: other.ask("/api/backup/status")["lastRun"], first.ask("/api/backup/status")["lastRun"], 1.0)
        self.assertTrue(other.ask("/api/backup/status")["lastRun"])
        want = sorted(r["id"] for r in made)
        for h in (a, b):
            soon(lambda h=h: sorted(r["id"] for r in h.ask("/api/rooms")), want, 1.0)
        first.end()
        soon(lambda: other.ask("/api/health")["copies"]["lead"], True, 5.0)
        soon(lambda: other.ask("/api/health")["copies"]["copies"], 1, 5.0)
        self.clean(a, b)


if __name__ == "__main__":
    unittest.main()

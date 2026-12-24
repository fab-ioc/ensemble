"""A hub that runs as several copies (#505, hub_copies.py): the parent with a
small stand-in for a copy, then the hub itself (dashboard.main) with two."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import http.client
import json
import os
import shutil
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

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import front_door
import hub_copies
import test_copies_main as alone
from test_copies_main import soon

LINUX = sys.platform.startswith("linux")

# Says its pid to whoever connects. HOW: "ends" (before it is up), "cannot"
# (says that it cannot share), else it serves.
STAND_IN = """
import os, sys, threading
sys.path.insert(0, sys.argv[1])
import hub_copies
given = hub_copies.join()
how = sys.argv[2]
if how == "ends":
    os._exit(3)
if how == "cannot":
    hub_copies.tell(failed="no locks here")
    os._exit(4)
def serve(host, sock):
    hub_copies.my_turn()
    while True:
        s, _ = sock.accept()
        s.sendall(f"{os.getpid()} {hub_copies.hub_pid()} {host}".encode())
        s.close()
for host, sock in given:
    threading.Thread(target=serve, args=(host, sock), daemon=True).start()
hub_copies.follow(serve)
if how == "slow" and hub_copies._TURN.is_set() is False:
    threading.Event().wait()
hub_copies.tell(booted=True)
threading.Event().wait()
"""


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def free(port: int) -> bool:
    try:
        socket.create_server(("127.0.0.1", port)).close()
        return True
    except OSError:
        return False


class Asked(unittest.TestCase):
    def test_wanted(self):
        for env, setting, n in (("", 1, 1), ("", 3, 3), ("", 9, 4), ("", 0, 1), ("", None, 1), ("", "x", 1),
                                ("2", 1, 2), ("1", 4, 1), ("no", 2, 2)):
            with self.subTest(env=env, setting=setting), mock.patch.dict(os.environ, {hub_copies.ENV: env}):
                self.assertEqual(hub_copies.wanted(setting), n)

    def test_cannot(self):
        with mock.patch.object(hub_copies.sys, "platform", "linux"):
            self.assertEqual(hub_copies.cannot(True, []), "")
            self.assertIn("frontDoor", hub_copies.cannot(False, []))
            self.assertIn("uvicorn", hub_copies.cannot(True, ["uvicorn"]))
        for other in ("darwin", "win32"):
            with mock.patch.object(hub_copies.sys, "platform", other):
                self.assertIn("Linux", hub_copies.cannot(True, []))

    def test_no_copy(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(hub_copies.MEMBER, None)
            self.assertIsNone(hub_copies.join())
        self.assertFalse(hub_copies.member())
        self.assertEqual(hub_copies.hub_pid(), os.getpid())

    def test_left_over_variable(self):
        """What a copy started by mistake with the variable of one that ended."""
        with mock.patch.dict(os.environ, {hub_copies.MEMBER: "999:998:0:1"}):
            self.assertIsNone(hub_copies.join())
            self.assertNotIn(hub_copies.MEMBER, os.environ)
        self.assertFalse(hub_copies.member())


@unittest.skipUnless(LINUX, "several copies run on Linux only so far")
class TheParent(unittest.TestCase):
    def setUp(self):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.sock.close)
        self.port = self.sock.getsockname()[1]

    def parent(self, n: int, how: str) -> hub_copies.Parent:
        p = hub_copies.Parent(n, argv=[sys.executable, "-c", STAND_IN, str(ROOT), how])
        self.assertTrue(p.listen("127.0.0.1", self.sock))
        return p

    def running(self, n: int) -> hub_copies.Parent:
        p = self.parent(n, "serves")
        t = threading.Thread(target=self._run, args=(p,), daemon=True)
        t.start()

        def end():
            for c in list(p.copies.values()):
                c.proc.kill()
        self.addCleanup(end)
        soon(p._up, n, 20)
        return p

    @staticmethod
    def _run(p):
        try:
            p.run()
        except (OSError, ValueError, KeyError, RuntimeError):
            pass                                # the test is over: its sockets are closed

    def asked(self, port: int | None = None) -> list[str]:
        with socket.create_connection(("127.0.0.1", port or self.port), timeout=10) as s:
            return s.recv(200).decode().split()

    def test_ends_early(self):
        """Copies that do not come up: this process goes on alone, with the port."""
        with mock.patch.object(hub_copies, "AGAIN_S", (0,)):
            why = self.parent(3, "ends").run()
        self.assertIn("3 copies in a row", why)
        self.assertEqual(self.sock.getsockname()[1], self.port)

    def test_cannot_share(self):
        p = self.parent(2, "cannot")
        self.assertEqual(p.run(), "no locks here")
        self.assertFalse(p.listen("late", self.sock), "the caller's own: nobody serves it")

    def test_one_is_replaced(self):
        p = self.running(2)
        pids = {c.proc.pid for c in p.copies.values()}
        self.assertEqual(len(pids), 2)
        gone = min(pids)
        with mock.patch.object(hub_copies, "AGAIN_S", (0,)):
            os.kill(gone, signal.SIGKILL)
            for _ in range(20):                 # whoever comes meanwhile is served
                pid, hub, host = self.asked()
                self.assertNotEqual(int(pid), gone)
                self.assertEqual((int(hub), host), (os.getpid(), "127.0.0.1"))
            soon(lambda: p._up() == 2 and gone not in {c.proc.pid for c in p.copies.values()}, True, 20)

    def test_one_that_starts_beside_another_waits(self):
        """The second never gets up: it takes no connection."""
        p = self.parent(2, "slow")
        threading.Thread(target=self._run, args=(p,), daemon=True).start()
        self.addCleanup(lambda: [c.proc.kill() for c in list(p.copies.values())])
        soon(lambda: len(p.copies), 2, 20)
        first = next(c.proc.pid for c in p.copies.values() if c.up)
        time.sleep(0.5)                         # the second has started, and waits
        self.assertEqual({int(self.asked()[0]) for _ in range(40)}, {first})
        self.assertEqual(p._up(), 1)

    def test_address_that_comes_later(self):
        p = self.running(1)
        with socket.create_server(("127.0.0.1", 0)) as late:
            self.assertTrue(p.listen("later", late))
            self.assertEqual(self.asked(late.getsockname()[1])[2], "later")

    def test_connections_are_shared_out(self):
        a, b = (hub_copies.Counts(p, i) for i, p in enumerate(self._fds(2)))
        a.set(0, 0), a.set(1, 0), a.set(2, -1), a.set(3, -1)
        mine, other = hub_copies.Turn(a), hub_copies.Turn(b)
        self.assertTrue(mine.mine() and other.mine())
        a.add(1)
        self.assertEqual(b.get(0), 1)
        self.assertFalse(mine.mine(), "the other has fewer")
        self.assertTrue(other.mine())
        time.sleep(hub_copies.SHED_S * 1.5)
        self.assertTrue(mine.mine(), "the other did not take it")
        b.set(1, -1)
        self.assertTrue(mine.mine(), "nobody else serves")

    def test_each_connection_has_its_own_wait(self):
        a, b = (hub_copies.Counts(p, i) for i, p in enumerate(self._fds(2)))
        a.set(0, 5), a.set(1, 0), a.set(2, -1), a.set(3, -1)
        turn = hub_copies.Turn(a)
        self.assertFalse(turn.mine())
        b.took()                                # the other takes it
        time.sleep(hub_copies.SHED_S * 1.5)
        self.assertFalse(turn.mine(), "another connection: left to the other again")
        time.sleep(hub_copies.SHED_S * 1.5)
        self.assertTrue(turn.mine(), "nobody took this one")

    def test_two_loops_count(self):
        """The loops of two addresses count at once: nothing is lost."""
        a = hub_copies.Counts(self._fds(1)[0], 0)

        def one():
            for _ in range(100_000):
                a.add(1)
                a.add(-1)
        ts = [threading.Thread(target=one) for _ in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(a.get(0), 0)

    def _fds(self, n: int) -> list[int]:
        fd = os.memfd_create("test")
        os.ftruncate(fd, hub_copies.Counts.SIZE)
        self.addCleanup(os.close, fd)
        return [fd] * n


class Several(alone.Hub):
    def __init__(self, home: Path, name: str, n: int, **env):
        extra = {"ENSEMBLE_COPIES": str(n), "ENSEMBLE_FRONT_DOOR": "1", **env}
        real = subprocess.Popen

        def popen(argv, env, **kw):
            env.pop("ENSEMBLE_SHARED_STATE", None)
            return real(argv, env={**env, **extra}, **kw)
        with mock.patch.object(subprocess, "Popen", popen):
            super().__init__(home, name, False)

    def copies(self) -> list[int]:
        """The pids of the copies that are up."""
        return self.ask("/api/health")["copies"]["pids"]

    def through(self, pid: int) -> "Line":
        """A connection kept open to the copy with this pid."""
        held = []
        try:
            for _ in range(60):
                line = Line(self.port)
                held.append(line)
                if line.ask("/api/metrics")["pid"] == pid:
                    held.remove(line)
                    return line
        finally:
            for h in held:
                h.conn.close()
        raise AssertionError(f"no connection reached {pid}")


class Line:
    def __init__(self, port: int):
        self.conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)

    def ask(self, path: str, body: dict | None = None):
        self.conn.request("GET" if body is None else "POST", path,
                          None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        r = self.conn.getresponse()
        got = r.read()
        if r.status != 200:
            raise AssertionError(f"{path}: {r.status} {got[:300]!r}")
        return json.loads(got)

    def follow(self, since: int):
        """The live line on this connection: a generator of (when, message)."""
        self.conn.request("GET", f"/api/events?since={since}", headers={"Accept": "text/event-stream"})
        r = self.conn.getresponse()
        if r.status != 200:
            raise AssertionError(f"live line: {r.status}")
        while raw := r.fp.readline():
            if raw.startswith(b"data:"):
                yield time.monotonic(), json.loads(raw[5:])


@unittest.skipIf(not LINUX or front_door.missing(), "Linux and the front door's packages are needed")
class TheHub(alone.Main):
    test_alone = test_two_copies = None             # the base's own, run in its file

    def several(self, n: int, name: str = "hub", **env) -> Several:
        h = Several(self.home, name, n, **env)
        self.addCleanup(h.end)
        return h

    def test_two(self):
        h = self.several(2)
        first = h.ready()
        self.assertEqual(first["pid"], h.proc.pid, "the hub's pid is the parent's")
        for path in ("/api/version", "/api/config"):
            got = h.ask(path)
            self.assertEqual(got.get("pid", got.get("hubPid")), h.proc.pid, path)
        self.assertEqual(first["hubCopies"], {"wanted": 2, "on": True, "error": None})
        soon(lambda: len(h.copies()), 2, 40)
        one, two = h.copies()
        self.assertNotIn(h.proc.pid, (one, two))

        # The script finds the hub on the port, not one of its copies.
        script = (ROOT / "ensemble").read_text(encoding="utf-8")
        find = script[script.index("port_pid() {"):script.index("is_ensemble() {")]
        if shutil.which("lsof"):
            said = subprocess.run(["bash", "-euo", "pipefail", "-c", find + "port_pid"], text=True,
                                  env={**os.environ, "PORT": str(h.port)}, capture_output=True).stdout
            self.assertEqual(said.split(), [str(h.proc.pid)])

        # A change made through one reaches the live line of the other.
        a, b = h.through(one), h.through(two)
        line = b.follow(b.ask("/api/changes")["rev"])
        next(line)                                      # where it starts
        at = time.monotonic()
        a.ask("/api/projects/new", {"name": "Shared", "kind": "documents", "path": str(self.home / "Shared")})
        for when, said in line:
            if said["changes"]:
                break
        self.assertLess(when - at, 1.0)
        self.assertFalse(said["reset"])

        # The one that holds the line is killed: the line ends, the next one
        # goes on from the last number, and a new copy comes.
        os.kill(two, signal.SIGKILL)
        self.assertEqual(list(line), [])
        a.ask("/api/projects/new", {"name": "Meanwhile", "kind": "documents", "path": str(self.home / "M")})
        _, missed = next(Line(h.port).follow(said["rev"]))
        self.assertFalse(missed["reset"])
        self.assertTrue(missed["changes"], "what changed meanwhile is told")
        soon(lambda: len(h.copies()) == 2 and two not in h.copies(), True, 40)
        leads = {pid: h.through(pid).ask("/api/health")["copies"]["lead"] for pid in h.copies()}
        self.assertEqual(sum(leads.values()), 1, leads)
        self.clean(h)

        # The parent is killed: its copies end and the port is free.
        pids = h.copies()
        h.end()
        soon(lambda: [p for p in pids if alive(p)], [], 5)
        soon(lambda: free(h.port), True, 5)     # the kernel closes its sockets a moment after

    def test_the_front_door_is_off(self):
        h = self.several(2, ENSEMBLE_FRONT_DOOR="0")
        got = h.ready()
        self.assertEqual(got["pid"], h.proc.pid)
        self.assertFalse(got["hubCopies"]["on"])
        self.assertIn("frontDoor", got["hubCopies"]["error"])
        self.assertNotIn("copies", got)
        self.assertIn("[copies] 2 copies are set, but this hub runs as one: the front door is off", h.said())

    def test_the_state_cannot_be_shared(self):
        """A file where the copies' folder goes: one hub, that says why."""
        (self.home / ".ensemble").mkdir()
        (self.home / ".ensemble" / "copies").write_text("")
        h = self.several(2)
        got = h.ready()
        self.assertEqual(got["pid"], h.proc.pid)
        self.assertIn("cannot share", got["hubCopies"]["error"])
        self.assertNotIn("copies", got)

    def test_shared_by_hand_and_it_cannot_be(self):
        """Another hub may run on this state: none starts beside it unshared."""
        (self.home / ".ensemble").mkdir()
        (self.home / ".ensemble" / "copies").write_text("")
        alone_, two = alone.Hub(self.home, "alone", True), self.several(2, "two", ENSEMBLE_SHARED_STATE="1")
        self.addCleanup(alone_.end)
        for h in (alone_, two):
            with self.subTest(h.log.stem):
                self.assertNotEqual(h.proc.wait(60), 0)
                self.assertIn("cannot share", h.said())

    def one_after(self, broken: str, why: str):
        """Two copies are asked for in a Python where ``broken`` was run first:
        one hub, the process that was started, says ``why`` and answers."""
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "sitecustomize.py").write_text(broken)
            h = self.several(2, PYTHONPATH=d)
            got = h.ready()
            self.assertEqual(got["pid"], h.proc.pid)
            self.assertFalse(got["hubCopies"]["on"])
            self.assertIn(why, got["hubCopies"]["error"])
            self.assertNotIn("copies", got)
            self.assertIn("[copies] 2 copies are set, but this hub runs as one: ", h.said())
            self.assertIn(why, h.said())
            h.ask("/api/projects")
        return h

    def test_no_memory_file(self):
        self.one_after("import os\ndef no(*a): raise OSError(24, 'Too many open files')\nos.memfd_create = no\n",
                       "the copies cannot be started: OSError")

    def test_python_does_not_say_how_it_was_started(self):
        self.one_after("import sys\ndel sys.orig_argv\n", "the copies cannot be started: AttributeError")

    def test_the_front_door_refuses_its_packages(self):
        h = self.one_after("import uvicorn.protocols.http.h11_impl as m\ndel m.H11Protocol\n",
                           "the front door does not serve: ")
        self.assertIn("H11Protocol", h.said())

    def test_the_front_door_stops_at_once(self):
        self.one_after("import uvicorn\ndef no(*a, **k): raise TypeError('another version')\n"
                       "uvicorn.Config.__init__ = no\n", "the front door stopped: TypeError: another version")

    def test_the_parent_fails(self):
        self.one_after("import selectors\nreal = selectors.DefaultSelector\n"
                       "class Broken(real):\n"
                       "    def select(self, timeout=None):\n"
                       "        import sys\n"
                       "        if sys._getframe(1).f_globals.get('__name__') == 'hub_copies':\n"
                       "            raise OSError(12, 'no memory')\n"
                       "        return super().select(timeout)\n"
                       "selectors.DefaultSelector = Broken\n", "the copies cannot go on: OSError")


if __name__ == "__main__":
    unittest.main()

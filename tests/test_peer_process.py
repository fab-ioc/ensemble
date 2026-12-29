"""Which program sent a request (peer_process.py).

* the walk up the process tree finds an agent: a PTY the hub runs, or a
  claude/codex executable started anywhere; it stops at the hub, and at a cycle;
* for a real local connection the owner is found and an agent's child is named
  as an agent's; a loopback connection nobody holds is refused;
* the tailnet https proxy (tailscale serve, whose tailscaled runs as root on
  Linux, so lsof cannot see its sockets): a loopback client end held, by the
  kernel's socket table, by tailscaled's uid and not the hub's counts as a
  request from another machine; an unknown owner, a closed socket (TIME_WAIT
  reads as uid 0), the hub's own uid and an agent are still refused, whatever
  headers they send (#432);
* the proxy found once is read again at each use, never believed: a restarted
  one, its pid under another program, none at all or an unreadable /proc answer
  as a look at every process does (#536).
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import peer_process  # noqa: E402

PROCS = {
    100: (1, "explorer"), 200: (100, "chrome"),
    300: (1, "python"), 310: (300, "pwsh"), 320: (310, "curl"),
    400: (1, "claude"), 410: (400, "bash"), 420: (410, "python"),
    500: (1, "python"), 510: (500, "chrome"),
}


class Ancestry(unittest.TestCase):
    def test_the_walk_finds_agents_and_only_agents(self):
        self.assertIsNone(peer_process.agent_ancestor(200, PROCS, {310}), "a browser")
        self.assertEqual(peer_process.agent_ancestor(320, PROCS, {310}), 310, "a curl under an agent's PTY")
        self.assertEqual(peer_process.agent_ancestor(420, PROCS, set()), 400, "under a claude started anywhere")
        self.assertIsNone(peer_process.agent_ancestor(510, PROCS, set(), hub_pid=500), "the hub opened it")
        self.assertIsNone(peer_process.agent_ancestor(1, {1: (2, "x"), 2: (1, "y")}, set()), "a cycle ends")
        self.assertEqual(peer_process._exe_stem("C:\\Tools\\Codex.EXE"), "codex")
        self.assertEqual(peer_process._exe_stem("/usr/local/bin/claude"), "claude")


class LiveOwner(unittest.TestCase):
    def test_the_owner_of_a_local_connection_is_found(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        child = subprocess.Popen(
            [sys.executable, "-c", "import socket, sys, time; s = socket.create_connection(('127.0.0.1', int(sys.argv[1]))); "
                                   "print('up', flush=True); time.sleep(60)", str(srv.getsockname()[1])],
            stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        conn, addr = srv.accept()
        self.addCleanup(conn.close)
        child.stdout.readline()
        server = conn.getsockname()
        self.assertIsNotNone(peer_process.owner(addr, server))
        self.assertIn("agent's process", peer_process.from_agent(addr, server, {child.pid}))
        self.assertEqual(peer_process.from_agent(addr, server, set()), "", "a program that is no agent's")

    def test_a_loopback_connection_nobody_holds_is_refused(self):
        self.assertTrue(peer_process.from_agent(("127.0.0.1", 1), ("127.0.0.1", 2), set()).startswith("cannot tell"))


def enc(ip: str, port: int) -> str:
    """An address as /proc/net/tcp(6) writes it."""
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    raw = socket.inet_pton(fam, ip)
    words = "".join("%08X" % struct.unpack("=I", raw[i:i + 4])[0] for i in range(0, len(raw), 4))
    return f"{words}:{port:04X}"


def table(*rows) -> str:
    """A /proc/net/tcp file: rows of (local, remote, state, uid, inode)."""
    out = ["  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode"]
    for i, (la, ra, st, uid, ino) in enumerate(rows):
        out.append(f"{i:4d}: {enc(*la)} {enc(*ra)} {st} 00000000:00000000 00:00000000 00000000 "
                   f"{uid:5d}        0 {ino} 1 0000000000000000 20 4 30 10 -1")
    return "\n".join(out) + "\n"


HUB = ("127.0.0.1", 8765)
ME = 1000           # the hub's uid in these tests
ROOT = 0            # tailscaled's


class SocketTable(unittest.TestCase):
    def test_addresses_and_owners_are_read_from_the_table(self):
        self.assertEqual(peer_process._proc_net_addr(enc("127.0.0.1", 8765)), ("127.0.0.1", 8765))
        self.assertEqual(peer_process._proc_net_addr(enc("::ffff:127.0.0.1", 40000)), ("127.0.0.1", 40000))
        self.assertEqual(peer_process._proc_net_addr(enc("::1", 5)), ("::1", 5))
        with tempfile.TemporaryDirectory() as tmp:
            v4, v6 = Path(tmp) / "tcp", Path(tmp) / "tcp6"
            v4.write_text(table((("127.0.0.1", 41000), HUB, "01", ROOT, 777),
                                (("127.0.0.1", 41001), HUB, "06", ROOT, 0),       # TIME_WAIT: nobody's
                                (("127.0.0.1", 41002), HUB, "01", ME, 778)), encoding="ascii")
            v6.write_text(table((("::ffff:127.0.0.1", 41003), ("::ffff:127.0.0.1", 8765), "01", ROOT, 779)),
                          encoding="ascii")
            rows = peer_process._linux_tcp_rows((str(v4), str(v6), str(Path(tmp) / "missing")))
        self.assertEqual(rows, [("127.0.0.1", 41000, "127.0.0.1", 8765, ROOT),
                                ("127.0.0.1", 41002, "127.0.0.1", 8765, ME),
                                ("127.0.0.1", 41003, "127.0.0.1", 8765, ROOT)])

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc")
    def test_the_live_table_lists_this_processs_own_socket(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        cli = socket.create_connection(srv.getsockname())
        self.addCleanup(cli.close)
        conn, addr = srv.accept()
        self.addCleanup(conn.close)
        self.assertEqual(peer_process.socket_uid(addr, conn.getsockname()), os.getuid())
        self.assertFalse(peer_process.via_proxy(addr, conn.getsockname()), "the hub's own user is never the proxy")


class TailnetProxy(unittest.TestCase):
    """from_agent with the socket table, the proxy's uid and the process list
    stubbed: Linux, the hub running as uid 1000, tailscaled as root."""

    def judge(self, client, rows, owners=(), procs=None, proxy_uids=frozenset({ROOT}), agents=frozenset()):
        with mock.patch.object(peer_process.sys, "platform", "linux"), \
             mock.patch.object(peer_process.os, "getuid", lambda: ME, create=True), \
             mock.patch.object(peer_process, "_linux_tcp_rows", lambda *a: list(rows)), \
             mock.patch.object(peer_process, "_PROXIES", ()), \
             mock.patch.object(peer_process, "_linux_proxy_uids", lambda: set(proxy_uids)), \
             mock.patch.object(peer_process, "_posix_owners", lambda c: list(owners)), \
             mock.patch.object(peer_process, "_posix_processes", lambda: dict(procs or PROCS)):
            return peer_process.from_agent(client, HUB, set(agents))

    def test_a_loopback_client_held_by_tailscaled_passes(self):
        c = ("127.0.0.1", 41000)
        self.assertEqual(self.judge(c, [(*c, *HUB, ROOT)]), "")
        self.assertEqual(self.judge(("::ffff:127.0.0.1", 41000), [(*c, *HUB, ROOT)]), "", "a dual-stack socket")

    def test_an_unknown_loopback_owner_is_still_refused(self):
        c = ("127.0.0.1", 41000)
        cases = {
            "not in the table (closed: TIME_WAIT is left out)": [],
            "held by the hub's own user, yet lsof cannot see it": [(*c, *HUB, ME)],
            "another user, not tailscaled's": [(*c, *HUB, 1001)],
            "another port's socket": [("127.0.0.1", 41001, *HUB, ROOT)],
        }
        for why, rows in cases.items():
            with self.subTest(why):
                self.assertTrue(self.judge(c, rows).startswith("cannot tell"))
        with self.subTest("root's socket, but no tailscaled runs"):
            self.assertTrue(self.judge(c, [(*c, *HUB, ROOT)], proxy_uids=set()).startswith("cannot tell"))

    def test_an_agent_is_refused_whatever_the_table_says(self):
        c = ("127.0.0.1", 41000)
        self.assertIn("agent's process", self.judge(c, [(*c, *HUB, ME)], owners=[320], agents={310}))
        self.assertIn("agent's process", self.judge(c, [(*c, *HUB, ME)], owners=[420]))

    def test_the_tailnet_address_is_unchanged(self):
        c = ("100.101.102.103", 41000)
        self.assertEqual(self.judge(c, []), "", "another machine: no owner here")
        self.assertIn("agent's process", self.judge(c, [], owners=[420]), "an agent here on the tailnet address")

    def test_macos_and_windows_keep_asking_the_owner_only(self):
        for plat in ("darwin", "win32"):
            with self.subTest(plat), mock.patch.object(peer_process.sys, "platform", plat):
                self.assertIsNone(peer_process.socket_uid(("127.0.0.1", 1), HUB))
                self.assertFalse(peer_process.via_proxy(("127.0.0.1", 1), HUB))

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc")
    def test_the_proxy_uids_are_read_from_proc(self):
        with mock.patch.object(peer_process, "PROXY_EXES", {Path(f"/proc/{os.getpid()}/comm").read_text().strip()}):
            self.assertIn(os.getuid(), peer_process._linux_proxy_uids())
        with mock.patch.object(peer_process, "PROXY_EXES", {"no-such-program-here"}):
            self.assertEqual(peer_process._linux_proxy_uids(), set())


class KnownProxy(unittest.TestCase):
    """The proxy found once is where the next look starts, and is read again
    each time. A /proc of files: 60 processes, tailscaled (root) one of them.
    Each answer is also asked without the memory: they never differ."""

    CLIENT = ("127.0.0.1", 41000)
    PROXY = 50

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = Path(tmp.name)
        for pid in range(1, 61):
            self.process(pid, f"program-{pid}", ME)
        self.process(self.PROXY, "tailscaled", ROOT)
        self.rows, self.owners, self.procs, self.opened = [(*self.CLIENT, *HUB, ROOT)], [], PROCS, []
        for target, name, val in (
                (peer_process, "_PROC", str(self.proc)), (peer_process, "_PROXIES", ()),
                (peer_process.sys, "platform", "linux"),
                (peer_process, "_linux_tcp_rows", lambda *a: list(self.rows)),
                (peer_process, "_posix_owners", lambda c: list(self.owners)),
                (peer_process, "_posix_processes", lambda: dict(self.procs))):
            p = mock.patch.object(target, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(peer_process.os, "getuid", lambda: ME, create=True)
        p.start()
        self.addCleanup(p.stop)

        def opens(path, *a, **k):
            self.opened.append(str(path))
            return open(path, *a, **k)
        p = mock.patch.object(peer_process, "open", opens, create=True)
        p.start()
        self.addCleanup(p.stop)

    def process(self, pid, name, uid, start=1000):
        d = self.proc / str(pid)
        d.mkdir(exist_ok=True)
        (d / "comm").write_text(name + "\n", encoding="utf-8")
        (d / "stat").write_text(f"{pid} ({name}) S 1 " + "0 " * 17 + f"{start} 0 0\n", encoding="utf-8")
        (d / "status").write_text(f"Name:\t{name}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n", encoding="utf-8")

    def gone(self, pid):
        d = self.proc / str(pid)
        for f in d.iterdir():
            f.unlink()
        d.rmdir()

    def ask(self, agents=frozenset()) -> tuple[str, int]:
        """The answer and the files opened for it."""
        self.opened.clear()
        why = peer_process.from_agent(self.CLIENT, HUB, set(agents))
        n, known = len(self.opened), peer_process._PROXIES
        with mock.patch.object(peer_process, "_PROXIES", ()):
            self.assertEqual(peer_process.from_agent(self.CLIENT, HUB, set(agents)), why, "as a look at them all")
        peer_process._PROXIES = known
        return why, n

    def refused(self, agents=frozenset()) -> int:
        why, n = self.ask(agents)
        self.assertTrue(why.startswith("cannot tell which program sent it"), why)
        return n

    def test_the_second_answer_costs_three_files(self):
        why, n = self.ask()
        self.assertEqual(why, "")
        self.assertGreater(n, 60)
        self.assertEqual(self.ask(), ("", 3))

    def test_the_proxy_was_restarted(self):
        self.ask()
        self.gone(self.PROXY)
        self.process(61, "tailscaled", ROOT, start=2000)
        why, n = self.ask()
        self.assertEqual(why, "")
        self.assertGreater(n, 60, "looked at them all")
        self.assertEqual(self.ask(), ("", 3))
        self.process(61, "tailscaled", ROOT, start=3000)
        self.assertGreater(self.ask()[1], 60, "another start under the same pid: looked at them all")

    def test_its_pid_is_another_programs_now(self):
        for name, uid, start in (("sshd", ROOT, 2000), ("sshd", ROOT, 1000), ("tailscaled", ME, 2000),
                                 ("tailscaled", 1001, 1000)):
            with self.subTest(name=name, uid=uid, start=start):
                self.process(self.PROXY, "tailscaled", ROOT)
                self.assertEqual(self.ask()[0], "")
                self.process(self.PROXY, name, uid, start)
                self.assertGreater(self.refused(), 60)

    def test_no_proxy_runs(self):
        self.ask()
        self.gone(self.PROXY)
        self.assertGreaterEqual(self.refused(), 59)
        self.assertGreaterEqual(self.refused(), 59, "no proxy is never remembered")

    def test_a_remembered_program_that_is_no_proxy(self):
        """It took another name while the full look read it."""
        for name, holds in (("other", False), ("tailscaled", True)):
            self.process(21, name, ROOT)
            peer_process._PROXIES = (("21", "1000", name, ROOT),)
            self.assertIs(peer_process._known_proxy_holds(ROOT), holds, name)

    def test_an_agent_connects_directly(self):
        """Also one that calls itself tailscaled: its socket is the hub's user's."""
        self.ask()
        self.rows = [(*self.CLIENT, *HUB, ME)]
        self.assertEqual(self.refused(), 0, "nobody can name it")
        self.owners, self.procs = [320], PROCS
        self.assertIn("agent's process (310)", self.ask({310})[0])
        self.procs = {**PROCS, 320: (310, "tailscaled")}
        self.process(20, "tailscaled", ME)
        peer_process._linux_proxy_uids()
        self.assertIn("agent's process (310)", self.ask({310})[0])
        self.owners = []
        self.refused({310})

    def test_an_agent_after_the_proxy_on_the_same_port(self):
        """The connection is judged anew: nothing is kept of a port."""
        self.assertEqual(self.ask()[0], "")
        self.rows, self.owners = [(*self.CLIENT, *HUB, ME)], [420]
        self.assertIn("agent's process (400)", self.ask()[0])

    def test_another_users_socket_is_not_the_proxys(self):
        self.ask()
        self.rows = [(*self.CLIENT, *HUB, 1001)]
        self.assertGreater(self.refused(), 60)

    def test_an_unreadable_proc(self):
        self.ask()
        real = peer_process.open

        def refuses(path, *a, **k):
            real(path, *a, **k).close()
            raise PermissionError(path)
        with mock.patch.object(peer_process, "open", refuses, create=True):
            self.refused()
        with mock.patch.object(peer_process, "_PROC", str(self.proc / "none")):
            self.refused()
        for torn in ("", "50 (tailscaled) S 1", "no brackets"):
            with self.subTest(torn=torn):
                (self.proc / str(self.PROXY) / "stat").write_text(torn, encoding="utf-8")
                why, n = self.ask()
                self.assertEqual(why, "", "as today: its name and user can be read")
                self.assertGreater(n, 60)

    def test_a_name_with_brackets_and_spaces(self):
        self.process(self.PROXY, "a) S 1 (b", ROOT)
        self.assertEqual(peer_process._linux_process("50"), ("50", "1000", "a) S 1 (b", ROOT))

    @unittest.skipUnless(sys.platform.startswith("linux"), "/proc")
    def test_the_real_proc_reads_the_same(self):
        with mock.patch.object(peer_process, "_PROC", "/proc"):
            pid, start, name, uid = peer_process._linux_process(str(os.getpid()))
            self.assertEqual(name, Path("/proc/self/comm").read_text(encoding="utf-8").strip())
            self.assertEqual(uid, os.stat("/proc/self").st_uid)
            self.assertTrue(start.isdigit() and int(start) > 0)
            with mock.patch.object(peer_process, "PROXY_EXES", {name}):
                self.assertIn(uid, peer_process._linux_proxy_uids())
                self.assertTrue(peer_process._known_proxy_holds(uid))
                self.assertFalse(peer_process._known_proxy_holds(uid + 1))


if __name__ == "__main__":
    unittest.main()

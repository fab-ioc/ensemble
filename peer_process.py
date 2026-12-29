"""Is a request to the hub coming from an agent on this machine?

Headers and cookies prove nothing about who sent a request: an agent's curl can
send any Origin, any Sec-Fetch-* and, after fetching the page the same way a
browser does, the page's key cookie. What an agent cannot forge is its place in
the process tree. The operating system knows which process owns the client end
of a TCP connection; when that process descends from an agent (a PTY the hub
runs, or a `claude`/`codex` CLI started anywhere), the request is an agent's.

Used for writes only the person at the dashboard may make, such as restoring an
old version of a file. It is a guard against an agent calling such a route by
habit or by mistake (a curl, a script, a shell it runs), not a security
boundary against an agent set on it. The walk follows live parents only, so an
agent can cut it: a wrapper that exits leaves an orphan whose parent is gone.
It can also drive the person's own browser, or start a process outside its
tree. A lock would buy nothing there anyway: a task in a documents project
writes those files itself and can read their history's database directly.

Windows reads the TCP table (GetExtendedTcpTable) and Toolhelp32; macOS and
Linux ask `lsof` and `ps`. Standalone: imports nothing of the hub.

`tailscale serve` gives the hub an https address on the tailnet by proxying it
to loopback. On Linux its daemon, tailscaled, runs as root, and lsof running as
the hub's user cannot see root's sockets: the proxy's loopback connection had
no owner and every page-only write through that address was refused. Linux
therefore also reads the socket's owner uid from /proc/net/tcp(6), which shows
every socket's uid to anyone: a client end held by another user than the hub's,
the user a running tailscaled runs as, is the proxy, and the request is taken
as one from another machine on the tailnet, as if it had come to the tailnet
address. An agent running as the hub's user cannot open a socket as root, and
lsof still sees it. On Windows the TCP table names every socket's pid whoever
runs it, so the proxy was always found; macOS keeps asking lsof only.
"""
from __future__ import annotations

import hub_copies
import ipaddress
import os
import socket
import struct
import subprocess
import sys

AGENT_EXES = {"claude", "codex"}
# The programs that proxy a tailnet https address to the hub's loopback port.
PROXY_EXES = {"tailscaled"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Unknown(Exception):
    """The owner of a local connection could not be found out."""


def _plain_ip(ip: str) -> str:
    ip = (ip or "").split("%")[0]
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if a.version == 6 and a.ipv4_mapped:
        return str(a.ipv4_mapped)
    return str(a)


def _exe_stem(name: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return base[:-4] if base.endswith(".exe") else base


# ---- Windows -----------------------------------------------------------------

def _win_tables():
    import ctypes
    import socket
    from ctypes import wintypes

    iphlp = ctypes.WinDLL("iphlpapi")
    fn = iphlp.GetExtendedTcpTable
    fn.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
                   ctypes.c_int, wintypes.ULONG)
    fn.restype = wintypes.DWORD

    class Row4(ctypes.Structure):
        _fields_ = [("state", wintypes.DWORD), ("laddr", wintypes.DWORD), ("lport", wintypes.DWORD),
                    ("raddr", wintypes.DWORD), ("rport", wintypes.DWORD), ("pid", wintypes.DWORD)]

    class Row6(ctypes.Structure):
        _fields_ = [("laddr", ctypes.c_ubyte * 16), ("lscope", wintypes.DWORD), ("lport", wintypes.DWORD),
                    ("raddr", ctypes.c_ubyte * 16), ("rscope", wintypes.DWORD), ("rport", wintypes.DWORD),
                    ("state", wintypes.DWORD), ("pid", wintypes.DWORD)]

    def port(v: int) -> int:
        return ((v & 0xFF) << 8) | ((v >> 8) & 0xFF)

    rows = []
    for af, row, fam in ((2, Row4, socket.AF_INET), (23, Row6, socket.AF_INET6)):
        size = wintypes.DWORD(0)
        fn(None, ctypes.byref(size), False, af, 4, 0)       # 4: TCP_TABLE_OWNER_PID_CONNECTIONS
        for _ in range(4):
            buf = ctypes.create_string_buffer(max(size.value, 4))
            rc = fn(buf, ctypes.byref(size), False, af, 4, 0)
            if rc == 0:
                break
            if rc != 122:                                    # ERROR_INSUFFICIENT_BUFFER
                raise Unknown(f"GetExtendedTcpTable failed ({rc})")
        else:
            raise Unknown("the TCP table kept growing")
        n = wintypes.DWORD.from_buffer_copy(buf.raw[:4]).value
        off = ctypes.sizeof(wintypes.DWORD)
        if off + n * ctypes.sizeof(row) > len(buf.raw):
            raise Unknown("short TCP table")
        for r in (row * n).from_buffer_copy(buf.raw, off):
            if fam == socket.AF_INET:
                la = socket.inet_ntop(fam, r.laddr.to_bytes(4, "little"))
                ra = socket.inet_ntop(fam, r.raddr.to_bytes(4, "little"))
            else:
                la, ra = socket.inet_ntop(fam, bytes(r.laddr)), socket.inet_ntop(fam, bytes(r.raddr))
            rows.append((_plain_ip(la), port(r.lport), _plain_ip(ra), port(r.rport), int(r.pid)))
    return rows


def _win_processes() -> dict[int, tuple[int, str]]:
    from backends import windows
    procs = windows._process_map()
    if not procs:
        raise Unknown("no process list")
    return {pid: (ppid, _exe_stem(exe)) for pid, (ppid, exe) in procs.items()}


# ---- macOS / Linux -------------------------------------------------------------

def _run(argv: list[str]) -> str:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=10, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise Unknown(f"{argv[0]}: {e}")
    return r.stdout or ""


def _posix_owners(client: tuple[str, int]) -> list[int]:
    host = client[0] if ":" not in client[0] else f"[{client[0]}]"
    out = _run(["lsof", "-nP", f"-iTCP@{host}:{client[1]}", "-Fp"])
    return [int(ln[1:]) for ln in out.splitlines() if ln.startswith("p") and ln[1:].isdigit()]


def _posix_processes() -> dict[int, tuple[int, str]]:
    procs = {}
    for ln in _run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "comm="]).splitlines():
        parts = ln.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            procs[int(parts[0])] = (int(parts[1]), _exe_stem(parts[2] if len(parts) > 2 else ""))
    if not procs:
        raise Unknown("no process list")
    return procs


# ---- Linux: who holds a socket, by uid -----------------------------------------

def _proc_net_addr(field: str) -> tuple[str, int]:
    """An address of /proc/net/tcp(6), "0100007F:223D" -> ("127.0.0.1", 8765):
    the ip as 32-bit words in this machine's byte order, the port in hex."""
    ip_hex, port_hex = field.split(":")
    raw = b"".join(struct.pack("=I", int(ip_hex[i:i + 8], 16)) for i in range(0, len(ip_hex), 8))
    fam = socket.AF_INET if len(raw) == 4 else socket.AF_INET6
    return _plain_ip(socket.inet_ntop(fam, raw)), int(port_hex, 16)


def _linux_tcp_rows(paths=("/proc/net/tcp", "/proc/net/tcp6")) -> list[tuple[str, int, str, int, int]]:
    """(local ip, local port, remote ip, remote port, uid) for every TCP
    socket on this machine that a process holds, from /proc/net/tcp and tcp6
    (readable by all). A socket no process holds any more (closed, waiting
    out TIME_WAIT or FIN_WAIT) has inode 0 and is left out: the kernel lists
    a TIME_WAIT socket as uid 0 whoever opened it, so an agent's closed
    connection would read as root's."""
    rows = []
    for path in paths:
        try:
            with open(path, encoding="ascii", errors="replace") as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for ln in lines:
            parts = ln.split()
            if len(parts) < 10 or not parts[7].isdigit() or parts[9] in ("", "0"):
                continue
            try:
                la, lp = _proc_net_addr(parts[1])
                ra, rp = _proc_net_addr(parts[2])
            except (ValueError, OSError, struct.error):
                continue
            rows.append((la, lp, ra, rp, int(parts[7])))
    return rows


_PROC = "/proc"

# The proxy programs the last look at every process found: (pid, start time,
# program name, real uid). A place to look first, never an answer: each use
# reads the process again (_known_proxy_holds).
_PROXIES: tuple[tuple[str, str, str, int], ...] = ()


def _linux_process(pid: str) -> tuple[str, str, str, int]:
    """(pid, start time, program name, real uid) of a live process, from its
    /proc files; raises OSError or ValueError when it cannot be read whole.
    The start time is read before and after, so that all of it is of one
    process."""
    def stat() -> tuple[str, str]:
        with open(f"{_PROC}/{pid}/stat", encoding="utf-8", errors="replace") as f:
            s = f.read()
        end = s.rindex(")")                      # a name may hold brackets and spaces
        return s[end + 1:].split()[19], s[s.index("(") + 1:end].strip()

    was = stat()
    uid = None
    with open(f"{_PROC}/{pid}/status", encoding="utf-8", errors="replace") as f:
        for ln in f:
            if ln.startswith("Uid:"):
                uid = int(ln.split()[1])
                break
    if uid is None or stat() != was:
        raise ValueError(f"process {pid} changed while it was read")
    return pid, was[0], was[1], uid


def _known_proxy_holds(uid: int) -> bool:
    """Whether a proxy program found earlier runs as ``uid`` now: the same
    process (pid and start time), still that program and that user. Three
    files read, where looking at every process opens over a thousand, each
    giving up the interpreter (ED-536). False says nothing: look at them all."""
    for known in _PROXIES:
        if known[3] != uid or known[2] not in PROXY_EXES:
            continue
        try:
            if _linux_process(known[0]) == known:
                return True
        except (OSError, ValueError, IndexError):
            continue
    return False


def _linux_proxy_uids() -> set[int]:
    """The real uids of the running proxy programs (PROXY_EXES), from /proc:
    a look at every process. Notes which they were, for _known_proxy_holds."""
    global _PROXIES
    uids, found = set(), []
    try:
        pids = [d for d in os.listdir(_PROC) if d.isdigit()]
    except OSError:
        return uids
    for pid in pids:
        try:
            with open(f"{_PROC}/{pid}/comm", encoding="utf-8", errors="replace") as f:
                if f.read().strip() not in PROXY_EXES:
                    continue
            with open(f"{_PROC}/{pid}/status", encoding="utf-8", errors="replace") as f:
                for ln in f:
                    if ln.startswith("Uid:"):
                        uids.add(int(ln.split()[1]))
                        break
            found.append(_linux_process(pid))
        except (OSError, ValueError, IndexError):
            continue
    _PROXIES = tuple(found)
    return uids


def socket_uid(client: tuple[str, int], server: tuple[str, int]) -> int | None:
    """Linux: the uid that holds the client end of ``client`` -> ``server``;
    None elsewhere, or when no such socket is listed."""
    if not sys.platform.startswith("linux"):
        return None
    cip, cport = _plain_ip(client[0]), int(client[1])
    sip, sport = _plain_ip(server[0]), int(server[1])
    for la, lp, ra, rp, uid in _linux_tcp_rows():
        if lp == cport and rp == sport and la == cip and ra == sip:
            return uid
    return None


def via_proxy(client: tuple[str, int], server: tuple[str, int]) -> bool:
    """Whether the client end of this connection is held by the tailnet https
    proxy (tailscale serve): another user than the hub's, the one a running
    tailscaled runs as. Facts from the kernel, which no header can change.
    False on macOS and Windows (see the module's docstring)."""
    try:
        uid = socket_uid(client, server)
        if uid is None or uid == os.getuid():
            return False
        return _known_proxy_holds(uid) or uid in _linux_proxy_uids()
    except Exception:                            # noqa: BLE001 - not known to be the proxy
        return False


def processes() -> dict[int, tuple[int, str]]:
    """{pid: (parent pid, program name without .exe)} for every process;
    raises Unknown when the list cannot be read."""
    return _win_processes() if sys.platform == "win32" else _posix_processes()


# ---- the question ----------------------------------------------------------------

def owner(client: tuple[str, int], server: tuple[str, int]) -> int | None:
    """The pid of the process on this machine that holds the client end of the
    connection ``client`` -> ``server``; None when no process here does (the
    request came from another machine). Raises Unknown when it cannot tell."""
    cip, cport = _plain_ip(client[0]), int(client[1])
    sip, sport = _plain_ip(server[0]), int(server[1])
    me = os.getpid()
    if sys.platform == "win32":
        for la, lp, ra, rp, pid in _win_tables():
            if lp == cport and rp == sport and la == cip and ra == sip and pid != me:
                return pid
        return None
    pids = [p for p in _posix_owners((cip, cport)) if p != me]
    return pids[0] if pids else None


def agent_ancestor(pid: int, procs: dict[int, tuple[int, str]], agent_pids: set[int],
                   hub_pid: int = 0) -> int | None:
    """The first process from ``pid`` upwards that is an agent: one of
    ``agent_pids`` or a claude/codex executable. None when there is none, or
    when the walk reaches the hub first (a browser the hub opened is not an
    agent's, even if an agent once started the hub)."""
    seen, cur = set(), pid
    for _ in range(64):
        if cur in seen or cur <= 0:
            return None
        seen.add(cur)
        if cur in agent_pids:
            return cur
        if hub_pid and cur == hub_pid:
            return None
        ent = procs.get(cur)
        if ent is None:
            return None
        ppid, exe = ent
        if exe in AGENT_EXES:
            return cur
        cur = ppid
    return None


def agent_sender(client: tuple[str, int], server: tuple[str, int],
                 agent_pids: set[int]) -> int | None:
    """The agent process that sent this request; None when none did, and when
    it cannot tell — for a caller that must never take a person for an agent
    (from_agent is the opposite: it refuses what it cannot tell)."""
    try:
        pid = owner(client, server)
        if pid is None:
            return None
        procs = _win_processes() if sys.platform == "win32" else _posix_processes()
    except Exception:                            # noqa: BLE001 - unknown is not an agent here
        return None
    return agent_ancestor(pid, procs, set(agent_pids), hub_copies.hub_pid())


def from_agent(client: tuple[str, int], server: tuple[str, int], agent_pids: set[int]) -> str:
    """Why this request must be treated as an agent's, or "" when it is not.
    A connection from this machine whose owner cannot be found is refused,
    unless the tailnet https proxy holds it (via_proxy): that request came
    from another machine, like one to the tailnet address."""
    loopback = False
    try:
        loopback = ipaddress.ip_address(_plain_ip(client[0])).is_loopback
    except ValueError:
        pass
    try:
        pid = owner(client, server)
        if pid is None:
            if not loopback or via_proxy(client, server):
                return ""
            return "cannot tell which program sent it"
        procs = _win_processes() if sys.platform == "win32" else _posix_processes()
    except Unknown as e:
        return f"cannot tell which program sent it ({e})"
    except Exception as e:                       # noqa: BLE001 - a refusal, never a crash
        return f"cannot tell which program sent it ({type(e).__name__})"
    hit = agent_ancestor(pid, procs, set(agent_pids), hub_copies.hub_pid())
    return f"it came from an agent's process ({hit})" if hit else ""

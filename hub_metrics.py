"""The hub's own readings, and its requests' clients (#485, P547 phase 0).

``/api/metrics`` answers what the hub is doing, without a debugger: for each
endpoint its answers over the last 15 minutes (count, p50, p95, max, and how
many clients had gone), the requests open now, the process's threads and
resident memory, and the size of every cache (bounded.py). The field names
are a contract: #497 and the step-13 checkpoint measure memory with them;
docs/metrics.md lists them. Add fields; never rename or drop one.

``/api/debug/stacks`` answers every thread's stack as text (loopback only):
what a frozen hub is doing, where ``py-spy`` needs root.

A page's poll whose client has gone (a page that gave up after 8 s, a tab
that closed) stops at its next ``checkpoint()``: ``ClientGone`` is raised,
and the handler ends the request without an answer and without a traceback.
A check point is a no-op on any thread that is not answering one of the
CANCELLABLE reads, and inside ``shared()``: work other requests wait for or
whose answer is kept (a cached build), which must finish, and never be cut
short where a caller would take the cut for an empty answer and keep it.
"""
from __future__ import annotations

import collections
import math
import os
import re
import select
import socket
import sys
import threading
import time
import traceback

import bounded

try:
    import resource
    resource.RUSAGE_THREAD      # noqa: B018 (Linux has it; macOS does not)
except (ImportError, AttributeError):
    resource = None

WINDOW_S = 900.0            # the readings' window: the last 15 minutes
ROUTES_MAX = 200            # endpoints kept apart; more are counted as "other"
SAMPLES_MAX = 50000         # answers kept per endpoint within the window
CHECK_EVERY_S = 0.2         # a request looks at its socket at most this often
# The reads a page polls that can take seconds on a busy hub (the P547
# measurements): only these stop at a check point. Any other request runs to
# its end, so a check point reached from a write never cuts it short.
CANCELLABLE = frozenset({
    "GET /api/room", "GET /api/room/channel", "GET /api/room/thread", "GET /api/rooms",
    "GET /api/projects", "GET /api/sessions", "GET /api/attention", "GET /api/inbox",
})

_LOCK = threading.Lock()
_SAMPLES: dict[str, collections.deque] = {}     # route -> deque[(ended at, seconds, gone)]
_TOTAL: collections.Counter = collections.Counter()     # route -> answers since start
_GONE_TOTAL: collections.Counter = collections.Counter()  # route -> clients gone since start
_OPEN: dict[int, tuple[float, str]] = {}        # thread id -> (began, "GET /api/room")
STARTED = time.time()


class ClientGone(Exception):
    """The client that asked has gone: nobody would read the answer."""


# -- the endpoint a path is counted under ----------------------------------
_ID_SEG = re.compile(r"^(?:room-[0-9a-f]+|proj-[0-9a-f]+|[0-9a-f]{8,}|[0-9a-f-]{32,}|\d+)$", re.I)
_PAGES = ("/", "/session", "/fileview", "/startup", "/mcp", "/sw.js", "/favicon.ico",
          "/manifest.webmanifest")


def route_of(method: str, path: str) -> str:
    """``GET /api/room`` for ``GET /api/room?id=room-1``; an id in the path
    is ``:id``, a static file ``/static/*``, a file by its path
    ``/api/file-at/*``; anything else that is not an API path is ``other``."""
    p = (path or "").split("?", 1)[0].split("#", 1)[0] or "/"
    if p.startswith("/static/"):
        p = "/static/*"
    elif p.startswith("/api/file-at/"):
        p = "/api/file-at/*"
    elif p.startswith("/api/"):
        parts = p.split("/")
        p = "/".join(":id" if _ID_SEG.match(s) else s for s in parts[:6])
    elif p not in _PAGES:
        p = "other"
    return f"{(method or '?').upper()} {p}"


# -- requests ----------------------------------------------------------------
_REQ = threading.local()    # .sock (None: no check), .checked (monotonic), .gone, .shared (depth), .route


def thread_use() -> tuple[float, int, int] | None:
    """What this thread has used so far: (seconds computed, times it waited,
    512-byte blocks read from the disk). None where the system does not tell
    (Windows). Two calls to the kernel, about a microsecond."""
    if resource is None:
        return None
    r = resource.getrusage(resource.RUSAGE_THREAD)
    return r.ru_utime + r.ru_stime, r.ru_nvcsw, r.ru_inblock


def use_words(was: tuple | None, took: float) -> str:
    """What a slow answer spent its time on (ED-522), for its [slow] line:
    `` (computed 0.4 s, waited 12.1 s in 9800 waits, read 0 MB)``. Thousands
    of waits of a few ms with nothing read: Python's lock, taken again after
    each file call. A few long waits: a hub lock, a child process or another
    request's build. MB read: the disk."""
    now = thread_use()
    if was is None or now is None:
        return ""
    cpu = now[0] - was[0]
    return (f" (computed {cpu:.1f} s, waited {max(0.0, took - cpu):.1f} s in {now[1] - was[1]} waits, "
            f"read {(now[2] - was[2]) / 2048:.0f} MB)")


def begin(method: str, path: str, sock=None) -> None:
    """A request starts being answered on this thread."""
    route = route_of(method, path)
    _REQ.sock = sock if route in CANCELLABLE else None
    _REQ.checked, _REQ.gone, _REQ.shared, _REQ.route = time.monotonic(), False, 0, route
    _OPEN[threading.get_ident()] = (time.monotonic(), route)


def end(seconds: float | None, gone: bool = False) -> None:
    """The request on this thread was answered (or given up): count it."""
    me = threading.get_ident()
    opened = _OPEN.pop(me, None)
    route = getattr(_REQ, "route", None) or (opened[1] if opened else None)
    gone = gone or bool(getattr(_REQ, "gone", False))
    _REQ.sock, _REQ.route, _REQ.gone = None, None, False
    if route is None or seconds is None:
        return
    record(route, seconds, gone)


def record(route: str, seconds: float, gone: bool = False) -> None:
    now = time.monotonic()
    with _LOCK:
        q = _SAMPLES.get(route)
        if q is None:
            if len(_SAMPLES) >= ROUTES_MAX:
                route = "other"
                q = _SAMPLES.get(route)
            if q is None:
                q = _SAMPLES[route] = collections.deque(maxlen=SAMPLES_MAX)
        q.append((now, float(seconds), bool(gone)))
        _TOTAL[route] += 1
        if gone:
            _GONE_TOTAL[route] += 1
        _prune(q, now)


def _prune(q: collections.deque, now: float) -> None:
    edge = now - WINDOW_S
    while q and q[0][0] < edge:
        q.popleft()


def _closed(sock) -> bool:
    """Whether the peer of a connected socket has gone: it is readable and a
    peek reads nothing (end of stream), or the peek fails. A pipelined next
    request is readable too, and reads something: that client is there.
    Behind the front door the event loop reads the socket, and says it."""
    gone = getattr(sock, "gone", None)
    if gone is not None:
        return gone()
    try:
        fd = sock.fileno()
        if fd < 0:
            return True
        if hasattr(select, "poll"):
            p = select.poll()
            p.register(fd, select.POLLIN | select.POLLPRI)
            ready = p.poll(0)
            if not ready:
                return False
            if ready[0][1] & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
                return True
        else:
            r, _, x = select.select([sock], [], [sock], 0)
            if x:
                return True
            if not r:
                return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except BlockingIOError:
        return False
    except (OSError, ValueError):
        return True


def client_gone() -> bool:
    """Whether this thread's request has lost its client (looked at, at most
    every CHECK_EVERY_S). False on a thread answering no request."""
    sock = getattr(_REQ, "sock", None)
    if sock is None:
        return False
    if _REQ.gone:
        return True
    now = time.monotonic()
    if now - _REQ.checked < CHECK_EVERY_S:
        return False
    _REQ.checked = now
    if _closed(sock):
        _REQ.gone = True
    return _REQ.gone


def checkpoint() -> None:
    """Raise ClientGone when this thread's request lost its client, unless
    it is doing work others wait for (``shared()``)."""
    if getattr(_REQ, "shared", 0):
        return
    if client_gone():
        raise ClientGone()


class shared:
    """``with shared():`` work other requests wait for (a build they share):
    no check point under it stops it."""

    def __enter__(self):
        _REQ.shared = getattr(_REQ, "shared", 0) + 1
        return self

    def __exit__(self, *exc):
        _REQ.shared = max(0, getattr(_REQ, "shared", 1) - 1)
        return False


def acquire(lock, step_s: float = 0.25) -> None:
    """Take ``lock`` as ``with lock`` does, but a request whose client goes
    while it waits stops waiting (ClientGone)."""
    if getattr(_REQ, "sock", None) is None or getattr(_REQ, "shared", 0):
        lock.acquire()
        return
    while not lock.acquire(timeout=step_s):
        checkpoint()


def is_gone_error(exc: BaseException) -> bool:
    """An error that says the client went: the hub's own ClientGone, or a
    write to a socket the client closed."""
    return isinstance(exc, (ClientGone, BrokenPipeError, ConnectionResetError, ConnectionAbortedError))


# -- the process ---------------------------------------------------------------
def rss_bytes() -> int | None:
    """Resident memory now, in bytes (None where it cannot be read)."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/self/statm", "rb") as f:
                return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            k32 = ctypes.WinDLL("kernel32")
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi = ctypes.WinDLL("psapi")
            if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return int(pmc.WorkingSetSize)
            return None
        import subprocess
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True,
                             text=True, timeout=2).stdout.strip()
        return int(out) * 1024 if out else None
    except Exception:  # noqa: BLE001 - a reading never breaks /api/metrics
        return None


def rss_peak_bytes() -> int | None:
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak) if sys.platform == "darwin" else int(peak) * 1024
    except Exception:  # noqa: BLE001 - Windows has no resource module
        return None


# glibc gives a thread that meets a busy heap a heap (an arena) of its own, up
# to 8 per core. A hub answers each request on a short-lived thread, so on a
# many-core box freed memory stays spread over dozens of arenas and resident
# memory climbs for hours while the caches stay flat (#485: +750 MB in an hour
# at 64 cores after minute 10; with 2 arenas +53 and +127 MB in two runs, answer
# times mixed, no consistent slowdown). MALLOC_ARENA_MAX set by the caller wins.
ARENAS = 2
MALLOC_ARENA_MAX: int | None = None     # what limit_malloc_arenas() set, None where it did not


def limit_malloc_arenas(n: int = ARENAS) -> int | None:
    """Cap glibc's malloc arenas at ``n`` (Linux, glibc only); the cap in force, or None."""
    global MALLOC_ARENA_MAX
    if MALLOC_ARENA_MAX is not None:
        return MALLOC_ARENA_MAX
    env = os.environ.get("MALLOC_ARENA_MAX", "").strip()
    if env.isdigit():
        MALLOC_ARENA_MAX = int(env)
        return MALLOC_ARENA_MAX
    if not sys.platform.startswith("linux"):
        return None
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        if libc.mallopt(-8, int(n)) == 1:     # -8: M_ARENA_MAX; 1 is success
            MALLOC_ARENA_MAX = int(n)
    except (OSError, AttributeError, ValueError):   # musl and others: no mallopt
        pass
    return MALLOC_ARENA_MAX


def give_back() -> None:
    """Freed memory goes back to the system (Linux, glibc only): malloc keeps
    what a hub's start and each long answer let go of, some 140 MB after a
    start (#497). About 20 ms, without the interpreter's lock."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError):       # musl and others: no malloc_trim
        pass


def _pct(sorted_vals: list[float], q: float) -> float:
    """The q-th percentile, nearest rank."""
    if not sorted_vals:
        return 0.0
    k = max(0, min(len(sorted_vals) - 1, math.ceil(q / 100.0 * len(sorted_vals) - 1e-9) - 1))
    return sorted_vals[k]


def snapshot() -> dict:
    """The /api/metrics answer (docs/metrics.md)."""
    now = time.monotonic()
    routes: dict[str, dict] = {}
    with _LOCK:
        for route, q in _SAMPLES.items():
            _prune(q, now)
            if not q:
                continue
            secs = sorted(s for _, s, _ in q)
            routes[route] = {
                "count": len(secs),
                "gone": sum(1 for _, _, g in q if g),
                "p50Ms": round(_pct(secs, 50) * 1000, 1),
                "p95Ms": round(_pct(secs, 95) * 1000, 1),
                "maxMs": round(secs[-1] * 1000, 1),
                "totalCount": _TOTAL[route],
            }
        total = sum(_TOTAL.values())
        gone_total = sum(_GONE_TOTAL.values())
    opened = sorted(((now - t, r) for t, r in list(_OPEN.values())), reverse=True)
    rss = rss_bytes()
    return {
        "schema": 1,
        "pid": os.getpid(),         # of the copy that answers (hub_copies.py)
        "uptimeS": round(time.time() - STARTED, 1),
        "windowS": WINDOW_S,
        "rssBytes": rss,
        "rssMb": round(rss / 1048576, 1) if rss is not None else None,
        "rssPeakBytes": rss_peak_bytes(),
        "threads": threading.active_count(),
        "mallocArenaMax": MALLOC_ARENA_MAX,
        "openRequests": len(opened),
        "oldestOpenS": round(opened[0][0], 1) if opened else 0.0,
        "open": [{"route": r, "s": round(s, 1)} for s, r in opened[:20]],
        "requestsTotal": total,
        "goneTotal": gone_total,
        "endpoints": dict(sorted(routes.items(), key=lambda kv: -kv[1]["count"])),
        "caches": bounded.readings(),
    }


def stacks_text() -> str:
    """Every thread's stack, the request each answers, newest frame last."""
    frames = sys._current_frames()
    names = {t.ident: t for t in threading.enumerate()}
    now = time.monotonic()
    out = [f"pid {os.getpid()}, {len(frames)} threads, up {time.time() - STARTED:.0f}s, "
           f"at {time.strftime('%Y-%m-%d %H:%M:%S')}\n"]
    for ident, frame in sorted(frames.items(), key=lambda kv: (names.get(kv[0]) is None, kv[0])):
        t = names.get(ident)
        head = f"--- {t.name if t else '?'} (id {ident}{', daemon' if t and t.daemon else ''})"
        opened = _OPEN.get(ident)
        if opened:
            head += f" answering {opened[1]} for {now - opened[0]:.1f}s"
        out.append(head)
        out.append("".join(traceback.format_stack(frame)).rstrip())
        out.append("")
    return "\n".join(out) + "\n"

"""The processes of a hub that runs as several copies (#505, docs/copies.md).

``"hubCopies": 2`` (to 4) in settings.json, or ENSEMBLE_COPIES: the process
that was started (systemd's main process, the pid a restart stops) becomes the
parent. It holds the port's listening sockets, starts the copies with the same
command line, hands each the sockets, and starts a new one when one ends. It
serves nothing itself. A connection waits in the one queue of the port until a
copy takes it, so none is lost with a copy that had not taken it.

A copy talks to its parent over a socket pair, whose end says that the other is
gone: a copy without a parent ends at once, so a restart that stops the parent
frees the port. What the copies share is copies.py's.

When no copy can run (the sharing fails, or they end before they are up), the
parent goes on as the one hub it would have been: :meth:`Parent.run` returns
why. Linux only so far: elsewhere :func:`cannot` says so and one copy runs.
"""
from __future__ import annotations

import json
import mmap
import os
import selectors
import socket
import struct
import subprocess
import sys
import threading
import time

ENV = "ENSEMBLE_COPIES"             # 1-4, over the setting "hubCopies"
MEMBER = "ENSEMBLE_HUB_COPY"        # what the parent gives a copy: channel, counts file, place, parent's pid
MOST = 4
AGAIN_S = (1, 2, 5, 15, 60)         # before a copy is started again that did not last QUICK_S
QUICK_S = 30.0
TRIES = 3                           # copies that end before one is up: then no copies
UP_S = 90.0                         # the next copy starts when the last is up, or after this
END_S = 5.0                         # a copy told to end has this long
SHED_S = 0.01                       # a copy leaves the first in the queue to a less busy one for this long at most

_PARENT = 0                         # in a copy: the parent's pid
_CHANNEL: socket.socket | None = None
_COUNTS: "Counts | None" = None
_TURN = threading.Event()            # in a copy: it may take connections
_HEALTH: dict = {}


def wanted(setting) -> int:
    """How many copies are asked for: the environment, else the setting."""
    for raw in (os.environ.get(ENV, "").strip(), setting):
        try:
            if raw not in ("", None):
                return max(1, min(MOST, int(raw)))
        except (TypeError, ValueError):
            pass
    return 1


def cannot(front_door_on: bool, lacks: list[str]) -> str:
    """Why this hub cannot run as several copies; "" when nothing speaks
    against it. Whether the front door serves, a copy finds out (give_up)."""
    if not sys.platform.startswith("linux"):
        return "several copies run on Linux only so far"
    if not front_door_on:
        return "the front door is off (frontDoor)"
    if lacks:
        return f"the front door lacks {', '.join(lacks)}"
    return ""


def hub_pid() -> int:
    """The pid that is this hub's, the same from every copy: what a restart
    stops, what a page compares to see that the hub is another one."""
    return _PARENT or os.getpid()


def member() -> bool:
    return bool(_PARENT)


def note(wanted: int, why: str = "") -> None:
    """For /api/health: how many are asked for, and why there is one."""
    _HEALTH.clear()
    if wanted > 1:
        _HEALTH.update(wanted=wanted, on=not why, error=why or None)


def health() -> dict:
    return dict(_HEALTH)


# ---------------------------------------------------------------------------
# Open connections, counted by each copy where the others see it
# ---------------------------------------------------------------------------

class Counts:
    """Two numbers for each place: the connections open there (-1 where no copy
    serves) and how many it ever took. A copy writes its own only."""
    SIZE = MOST * 16

    def __init__(self, fd: int, place: int = -1):
        self.map, self.place = mmap.mmap(fd, self.SIZE), place
        self.lock = threading.Lock()        # each address has a loop, in a thread of its own

    def get(self, place: int) -> int:
        return struct.unpack_from("<q", self.map, place * 8)[0]

    def set(self, place: int, n: int) -> None:
        struct.pack_into("<q", self.map, place * 8, n)

    def add(self, n: int) -> None:
        with self.lock:
            self.set(self.place, max(0, max(0, self.get(self.place)) + n))

    def took(self) -> None:
        with self.lock:
            self.set(MOST + self.place, self.get(MOST + self.place) + 1)

    def taken(self) -> int:
        """How many connections all copies took so far."""
        return sum(self.get(MOST + p) for p in range(MOST))

    def least(self) -> bool:
        """Whether no other copy has fewer connections open."""
        others = [n for p in range(MOST) if p != self.place and (n := self.get(p)) >= 0]
        return not others or self.get(self.place) <= min(others)


class Turn:
    """Of one listening socket: who takes the connection that waits."""

    def __init__(self, counts: Counts):
        self.counts = counts
        self.since, self.taken = 0.0, 0     # left to the others: since when, and what was taken by then

    def mine(self) -> bool:
        """This copy, when it has no more than any other, or when nobody took
        one for SHED_S since it was left. All copies wake for a connection,
        and without this the same idle one took nearly all."""
        now, taken = time.monotonic(), self.counts.taken()
        if self.counts.least() or self.since and taken == self.taken and now - self.since >= SHED_S:
            self.since = 0.0
            return True
        if not self.since or taken != self.taken:       # another one waits now
            self.since, self.taken = now, taken
        return False


class Shared(socket.socket):
    """The port's listening socket in a copy, for asyncio, which accepts until
    nobody waits any more: here one connection at a time, so that eight that
    come at once are not all this copy's."""
    _took = False
    _turn: Turn | None = None

    def accept(self):
        if self._took:
            self._took = False
            raise BlockingIOError
        if _COUNTS is not None:
            self._turn = self._turn or Turn(_COUNTS)
            if not self._turn.mine():
                time.sleep(0.0005)          # it still waits: asked again at once
                raise BlockingIOError
        got = super().accept()
        self._took = True
        if _COUNTS is not None:
            _COUNTS.took()
        return got


def serving(sock: socket.socket) -> socket.socket:
    """A copy of the listening socket for the server's loop."""
    if not member():
        return sock.dup()
    if _COUNTS is not None and _COUNTS.get(_COUNTS.place) < 0:
        _COUNTS.set(_COUNTS.place, 0)
    return Shared(fileno=os.dup(sock.fileno()))


def connected(n: int) -> None:
    """A connection of this copy opened (1) or ended (-1)."""
    if _COUNTS is not None:
        _COUNTS.add(n)


# ---------------------------------------------------------------------------
# In a copy
# ---------------------------------------------------------------------------

def join() -> list[tuple[str, socket.socket]] | None:
    """At the start of the hub: None when this process is no copy, else the
    addresses it serves, with their sockets. The variable is taken away first:
    what a copy starts (a restart's helper, the terminals) is no copy."""
    global _PARENT, _CHANNEL, _COUNTS
    raw = os.environ.pop(MEMBER, "")
    if not raw:
        return None
    try:
        channel_fd, counts_fd, place, parent = (int(x) for x in raw.split(":"))
        channel = socket.socket(fileno=channel_fd)
        channel.getpeername()
    except (ValueError, OSError):
        return None                         # left over from a copy that ended
    os.set_inheritable(channel_fd, False)
    _COUNTS = Counts(counts_fd, place)
    os.close(counts_fd)
    _CHANNEL, _PARENT = channel, parent
    first: list = []
    while (got := _hear()) not in ("go", "wait"):
        if isinstance(got, tuple):
            first.append(got)
    if got == "go":
        _TURN.set()
    return first


def my_turn() -> None:
    """Before a copy takes connections. The first does at once: it shows the
    start-up page. One that starts beside a copy that is up waits until it is
    up itself: before, it could only answer 503 to what the other can answer."""
    if member():
        _TURN.wait()


def _hear() -> "tuple[str, socket.socket] | str":
    """The next word of the parent; the process ends with it."""
    try:
        data, fds, _, _ = socket.recv_fds(_CHANNEL, 65536, 4)
    except OSError:
        data, fds = b"", []
    if not data:
        os._exit(0)                         # as a hub that is stopped: at once
    msg = json.loads(data)
    if "listen" in msg and fds:
        os.set_inheritable(fds[0], False)
        return msg["listen"], socket.socket(fileno=fds[0])
    return msg.get("go", "")


def follow(listen) -> None:
    """From now on: ``listen(host, socket)`` for an address that comes later
    (the tailnet's), and the end of this process with its parent."""
    def run():
        while True:
            got = _hear()
            if isinstance(got, tuple):
                threading.Thread(target=listen, args=got, name="copy-listens", daemon=True).start()
    threading.Thread(target=run, name="copy-parent", daemon=True).start()


def tell(**what) -> None:
    """``booted=True``: up. ``failed="why"``: it cannot share, and ends."""
    if what.get("booted"):
        _TURN.set()
    if _CHANNEL is not None:
        try:
            _CHANNEL.send(json.dumps(what).encode())
        except OSError:
            pass                            # the parent is gone: follow() ends this process


def give_up(why: str) -> None:
    """In a copy that cannot be one of several: it ends, and the parent goes
    on as the only hub, or tries again beside those that run."""
    tell(failed=why)
    sys.stdout.flush()
    os._exit(4)


# ---------------------------------------------------------------------------
# The parent
# ---------------------------------------------------------------------------

def command() -> list[str]:
    """This process's own command line, to run it again as a copy."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *sys.argv[1:]]      # ensemble_app.py knows a copy by MEMBER
    return [sys.executable, *sys.orig_argv[1:]]


class _Copy:
    def __init__(self, place: int, proc, channel: socket.socket):
        self.place, self.proc, self.channel = place, proc, channel
        self.at, self.up, self.failed = time.monotonic(), False, ""


class Parent:
    """``relay``: the copies' output is written through this process's own
    stdout (the log file, which one process turns over)."""

    def __init__(self, n: int, relay: bool = False, argv: list[str] | None = None):
        self.n, self.relay, self.argv = n, relay, argv or command()
        self.sockets: list[tuple[str, socket.socket]] = []
        self.copies: dict[int, _Copy] = {}              # place -> the one there
        self.due: dict[int, float] = {}                 # place -> when to start one there again
        self.quick: dict[int, int] = {}                 # place -> how many in a row did not last
        self.early = 0                                  # ended in a row while none was up
        self.closed = False                             # what is said to listen() late has no reader
        self.lock = threading.Lock()
        self.sel = selectors.DefaultSelector()
        self.counts_fd = os.memfd_create("ensemble-copies")
        os.ftruncate(self.counts_fd, Counts.SIZE)
        self.counts = Counts(self.counts_fd)
        for place in range(MOST):
            self.counts.set(place, -1)

    def listen(self, host: str, sock: socket.socket) -> bool:
        """One more address, for the copies there are and those to come. False:
        the copies have ended, and it is the caller's."""
        with self.lock:
            if self.closed:
                return False
            self.sockets.append((host, sock))
            for c in self.copies.values():
                self._hand(c.channel, host, sock)
        return True

    @staticmethod
    def _hand(channel, host, sock) -> None:
        try:
            socket.send_fds(channel, [json.dumps({"listen": host}).encode()], [sock.fileno()])
        except OSError:
            pass                                        # it ended: seen in run()

    def _start(self, place: int) -> None:
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        fds = (theirs.fileno(), self.counts_fd)
        env = {**os.environ, MEMBER: f"{fds[0]}:{fds[1]}:{place}:{os.getpid()}"}
        out = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT} if self.relay else {}
        try:
            proc = subprocess.Popen(self.argv, env=env, pass_fds=fds, stdin=subprocess.DEVNULL, **out)
        except OSError:
            ours.close()
            raise
        finally:
            theirs.close()
        if self.relay:
            threading.Thread(target=self._relay, args=(proc.stdout,), name=f"copy-log-{place}", daemon=True).start()
        with self.lock:
            word = "wait" if self._up() else "go"
            self.copies[place] = c = _Copy(place, proc, ours)
            for host, sock in self.sockets:
                self._hand(ours, host, sock)
            try:
                ours.send(json.dumps({"go": word}).encode())
            except OSError:
                pass                                    # it ended: seen in run()
        self.sel.register(ours, selectors.EVENT_READ, c)

    @staticmethod
    def _relay(pipe) -> None:
        with pipe:
            for line in iter(pipe.readline, b""):
                try:
                    sys.stdout.write(line.decode("utf-8", "replace"))
                except Exception:                       # noqa: BLE001 - never a copy stuck on a full pipe
                    pass

    def _ended(self, c: _Copy) -> None:
        self.sel.unregister(c.channel)
        c.channel.close()
        try:
            code = c.proc.wait(END_S)
        except subprocess.TimeoutExpired:               # it closed the channel and hangs
            c.proc.kill()
            code = c.proc.wait()
        self.counts.set(c.place, -1)
        with self.lock:
            del self.copies[c.place]
        lived = time.monotonic() - c.at
        tries = self.quick[c.place] = 0 if c.up and lived >= QUICK_S else self.quick.get(c.place, 0) + 1
        wait = AGAIN_S[min(tries, len(AGAIN_S)) - 1] if tries else 0
        self.early = 0 if c.up or self._up() else self.early + 1
        self.due[c.place] = time.monotonic() + wait
        print(f"[copies] the copy with pid {c.proc.pid} ended ({c.failed or f'exit code {code}'}) after "
              f"{lived:.0f} s; a new one starts" + (f" in {wait} s" if wait else " now"), flush=True)

    def _up(self) -> int:
        return sum(1 for c in self.copies.values() if c.up)

    def _next(self) -> float | None:
        """Starts the copy that is due, one at a time: the first does the
        steps of a hub's start, and a start keeps a processor busy. Until when
        there is nothing to do; None: until a copy says something."""
        now = time.monotonic()
        starting = [c for c in self.copies.values() if not c.up and now - c.at < UP_S]
        if starting:
            return min(c.at for c in starting) + UP_S
        free = sorted((self.due.get(p, 0.0), p) for p in range(self.n) if p not in self.copies)
        if not free:
            return None
        at, place = free[0]
        if at > now:
            return at
        try:
            self._start(place)
        except OSError as e:                            # no memory, no process: later
            tries = self.quick[place] = self.quick.get(place, 0) + 1
            self.early = 0 if self._up() else self.early + 1
            self.due[place] = now + AGAIN_S[min(tries, len(AGAIN_S)) - 1]
            print(f"[copies] a copy did not start: {e}", flush=True)
            return self.due[place]
        return now + UP_S

    def run(self) -> str:
        """Until the copies cannot run: why. Never otherwise."""
        try:
            while True:
                at = self._next()
                if self.early >= TRIES:
                    return f"{self.early} copies in a row ended before one was up"
                for key, _ in self.sel.select(None if at is None else max(0.0, at - time.monotonic())):
                    c = key.data
                    try:
                        data = c.channel.recv(65536)
                    except OSError:
                        data = b""
                    said = json.loads(data) if data else {}
                    if said.get("booted"):
                        c.up, self.early = True, 0
                        print(f"[copies] {self._up()} of {self.n} copies run", flush=True)
                    if said.get("failed"):
                        c.failed = str(said["failed"])
                    if not data:
                        self._ended(c)
                        if c.failed and not self._up():
                            return c.failed
        finally:
            self.close()

    def close(self) -> None:
        """Ends the copies: each when its channel does."""
        with self.lock:
            self.closed = True
            copies = list(self.copies.values())
            self.copies.clear()
        for c in copies:
            c.channel.close()
        end = time.monotonic() + END_S
        for c in copies:
            try:
                c.proc.wait(max(0.0, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                c.proc.kill()
                c.proc.wait()
        self.sel.close()
        os.close(self.counts_fd)

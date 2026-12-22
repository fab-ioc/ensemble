"""The front door: Starlette on uvicorn, today's server behind it (ED-500).

``over(HubServer)`` is a HubServer whose ``serve_forever`` runs uvicorn on the
listening socket. A few routes are answered here, on the event loop (NATIVE);
every other request goes to today's server, unchanged, over a *link*.

A link is a socket pair, not a port. Today's server gets one end as if it had
accepted it, with the client's own address and the address the client
connected to; so every rule it has (this machine or the tailnet, which program
sent it, which origin is the hub's) reads what it always read. Nothing but the
front door can make a link, and no header says who the client is, so passing
through can neither gain nor lose a right. Each client connection has at most
one link, kept between its requests, and it ends with the connection.

The routes answered here ask today's Handler the same questions, not a copy of
them: a Handler with no socket runs its own ``_gate`` and ``_startup_hold`` and
writes its answer to memory (_Asked).
"""
from __future__ import annotations

import asyncio
import contextlib
import http.client
import io
import logging
import os
import re
import socket
import sys
import threading
import time
import traceback
from urllib.parse import parse_qs, urlparse

import h11
import starlette
import uvicorn
from starlette.applications import Starlette
from starlette.routing import Route
from uvicorn.protocols.http.h11_impl import H11Protocol

import change_watch
import changes
import front_door
import hub_metrics

HEAD_MAX = 1 << 18              # a request's or an answer's headers, at most
CHUNK = 1 << 16
# An answer of a megabyte (the session list) in as few turns of the event loop
# as it can: each turn may wait for a busy thread to give up the interpreter.
PIECE = 1 << 20
STOP_S = 2.0                    # a stopping server waits this long for answers being sent
# Answered here only as a GET of exactly this path; anything else about them
# (a HEAD, an escaped spelling) is today's server's to answer.
NATIVE = ("/api/health", "/api/metrics", "/api/changes", "/api/events")


def versions() -> str:
    return f"starlette {starlette.__version__}, uvicorn {uvicorn.__version__}, h11 {h11.__version__}"


class LinkEnd(socket.socket):
    """Today's server's end of a link. It says the two addresses of the
    client's own connection, as the accepted socket would."""

    def __init__(self, sock: socket.socket, here, peer):
        super().__init__(sock.family, sock.type, sock.proto, fileno=sock.detach())
        self._here, self._peer = here, peer

    def getsockname(self):
        return self._here

    def getpeername(self):
        return self._peer

    def dup(self):
        # socket's own dup() makes one of this class with fileno= alone. Not
        # os.dup: on Windows a socket is not a file descriptor.
        copy = LinkEnd(socket.socket(self.family, self.type, self.proto, fileno=socket.dup(self.fileno())),
                       self._here, self._peer)
        copy.settimeout(self.gettimeout())
        return copy


class Link:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.used = time.monotonic()

    def usable(self, idle_s: float) -> bool:
        # Today's server ends an idle connection after idle_s. One close to
        # that is not used again, so no request meets a link just closing.
        return (not self.reader.at_eof() and not self.writer.is_closing()
                and time.monotonic() - self.used < idle_s * 0.6)

    def close(self) -> None:
        self.writer.close()     # what was written still arrives


class Connection(H11Protocol):
    """One client connection: uvicorn's, with its link."""

    def __init__(self, config, server_state, app_state, _loop=None):
        super().__init__(config, server_state, {**app_state, "connection": self}, _loop)
        self.front = config.front
        self.timeout_keep_alive = self.front.idle_s()
        self.link: Link | None = None
        self.pump: asyncio.Task | None = None   # a request's body on its way to the link
        self.lost = False

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        self.peer = transport.get_extra_info("peername")
        self.here = transport.get_extra_info("sockname")
        if not self.peer or not self.here:
            transport.abort()       # nobody can say who it is: no request is taken
            return
        transport.set_write_buffer_limits(high=PIECE)
        # Head and body go out in two writes: with Nagle's algorithm the second
        # waits about 40 ms for the client's ack. asyncio sets this itself only
        # on a socket made with proto=IPPROTO_TCP, and socketserver's has 0.
        with contextlib.suppress(OSError):
            transport.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._wait_for_request()

    def data_received(self, data: bytes) -> None:
        timer = self.timeout_keep_alive_task
        super().data_received(data)
        self._wait_for_request(timer)

    def _wait_for_request(self, was: asyncio.TimerHandle | None = None) -> None:
        # uvicorn times a connection only after its first answer, and stops
        # when a byte comes; today's server also ends one that never asks, or
        # that never finishes the body of a request already answered. For the
        # rest of such a body the time runs on (``was``): bytes do not renew it.
        if (self.timeout_keep_alive_task is None and not self.transport.is_closing()
                and (self.cycle is None or self.cycle.response_complete)):
            end = self.loop.time() + self.timeout_keep_alive
            if was is not None and self.conn.their_state is h11.SEND_BODY:
                end = was.when()
            self.timeout_keep_alive_task = self.loop.call_at(end, self.timeout_keep_alive_handler)

    def connection_lost(self, exc) -> None:
        self.lost = True
        super().connection_lost(exc)
        self._unset_keepalive_if_required()
        if self.pump is None:       # else once the rest of the body is passed on
            self.drop_link()

    def pumped(self, pump: asyncio.Task) -> None:
        """A body is passed on, or no longer wanted: from here a client that
        leaves ends its link at once, so today's server sees it go."""
        if self.pump is pump:       # not the next request's
            self.pump = None
            if self.lost:
                self.drop_link()

    def drop_link(self) -> None:
        link, self.link = self.link, None
        if link is not None:
            link.close()

    async def get_link(self) -> Link:
        if self.link is not None:
            if self.link.usable(self.front.idle_s()):
                return self.link
            self.drop_link()
        self.link = await self.front.open_link(self.here, self.peer)
        return self.link

    async def hang_up(self) -> None:
        """End the client's connection with no (more) answer: what today's
        server does when an answer breaks off."""
        self.drop_link()
        self.transport.abort()
        await asyncio.sleep(0)      # connection_lost runs: uvicorn sees it gone


def _target(scope) -> str:
    raw = scope["raw_path"]
    if scope["query_string"]:
        raw += b"?" + scope["query_string"]
    return raw.decode("latin-1")


def _head_lines(scope, skip=()) -> bytes:
    return b"".join(k + b": " + v + b"\r\n" for k, v in scope["headers"] if k not in skip)


class BadHead(Exception):
    """What came from today's server is no HTTP answer."""


def _parse_head(head: bytes):
    """(status, headers) of an answer's head, as today's server wrote it."""
    lines = head.rstrip(b"\r\n").split(b"\r\n")
    if not re.match(rb"HTTP/1\.[01] [1-9]\d\d( |$)", lines[0]):
        raise BadHead(lines[0][:80])
    headers = []
    for line in lines[1:]:
        k, _, v = line.partition(b":")
        headers.append((k, v.strip()))
    return int(lines[0].split(b" ", 2)[1]), headers


async def _pump(receive, cycle, link: Link) -> None:
    """A request's body, to today's server, as it arrives."""
    more = True
    while more:
        msg = await receive()
        if msg["type"] != "http.request":
            # The client left (connection_lost leaves the link open for this).
            # What it sent first is still heard, as it is by today's server;
            # then the body ends here.
            link.writer.write(bytes(cycle.body))
            link.close()
            return
        more = msg["more_body"]
        try:
            link.writer.write(msg["body"])
            await link.writer.drain()
        except OSError:
            return                  # it answered without reading the rest


async def pass_through(scope, receive, send) -> None:
    """A request for today's server, and its answer."""
    began = time.monotonic()
    try:
        await _pass_through(scope, receive, send)
    finally:
        _answered(scope, began)


async def _pass_through(scope, receive, send) -> None:
    conn: Connection = scope["state"]["connection"]
    sent = {k: v for k, v in scope["headers"] if k in (b"content-length", b"transfer-encoding")}
    skip = {b"expect"}              # answered by uvicorn, as the body is read
    has_body, cycle = False, conn.cycle
    if b"transfer-encoding" in sent:
        # Today's server reads no chunked body: it says so, from the header.
        skip.add(b"content-length")
    else:
        has_body = bool(sent.get(b"content-length", b"0").strip(b"0"))
    link = await conn.get_link()
    link.writer.write(b"".join((
        scope["method"].encode("latin-1"), b" ", _target(scope).encode("latin-1"),
        b" HTTP/", scope["http_version"].encode("latin-1"), b"\r\n",
        _head_lines(scope, skip), b"\r\n")))
    if conn.lost:                   # sent and left at once: heard all the same
        if has_body:
            link.writer.write(bytes(cycle.body))
        link.close()
        return
    # Beside the answer: today's server may refuse before the body is there.
    pump = None
    if has_body:
        pump = conn.pump = asyncio.ensure_future(_pump(receive, cycle, link))
        pump.add_done_callback(conn.pumped)
    try:
        keep = await _relay(scope["method"], link, send)
        if pump is not None and not pump.done():
            keep = False            # answered before the body was read
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError, BadHead):
        await conn.hang_up()
        return
    finally:
        if pump is not None:
            pump.cancel()
            conn.pumped(pump)
    link.used = time.monotonic()
    if not keep:
        conn.drop_link()


async def _relay(method: str, link: Link, send) -> bool:
    """An answer from a link to the client; whether the link goes on."""
    status, headers = _parse_head(await link.reader.readuntil(b"\r\n\r\n"))
    names = {k.lower(): v for k, v in headers}
    await send({"type": "http.response.start", "status": status, "headers": headers})
    length = names.get(b"content-length")
    left = 0 if method == "HEAD" or status in (204, 304) else None if length is None else int(length)
    while left is None or left > 0:
        data = await link.reader.read(PIECE if left is None else min(left, PIECE))
        if not data:
            if left is None:
                break               # its length is where it ends
            raise asyncio.IncompleteReadError(b"", left)
        if left is not None:
            left -= len(data)
        if left == 0:
            await send({"type": "http.response.body", "body": data})
            return b"close" not in names.get(b"connection", b"").lower()
        await send({"type": "http.response.body", "body": data, "more_body": True})
    await send({"type": "http.response.body", "body": b""})
    return left is not None and b"close" not in names.get(b"connection", b"").lower()


def _answered(scope, began: float) -> float:
    took = time.monotonic() - began
    if front_door.ON_ANSWER is not None:
        front_door.ON_ANSWER(scope["method"], _target(scope), took)
    return took


def _timed(scope, began: float) -> None:
    """An answer given here, in the readings today's server keeps of its own."""
    hub_metrics.record(f"GET {scope['path']}", _answered(scope, began))


class _Address:
    """What a Handler asks of its connection here: the hub's own address."""

    def __init__(self, here):
        self._here = here

    def getsockname(self):
        return self._here


class _Asked:
    """Today's Handler for one request, with no socket: its rules decide and
    its writers write, to memory."""

    def __init__(self, front, scope):
        conn = scope["state"]["connection"]
        h = self.h = front.RequestHandlerClass.__new__(front.RequestHandlerClass)
        h.server, h.client_address, h.connection = front, conn.peer, _Address(conn.here)
        h.command, h.path = scope["method"], _target(scope)
        h.request_version = "HTTP/" + scope["http_version"]
        h.requestline = f"{h.command} {h.path} {h.request_version}"
        h.headers = http.client.parse_headers(io.BytesIO(_head_lines(scope) + b"\r\n"))
        h.rfile, h.wfile = io.BytesIO(), io.BytesIO()
        h.close_connection = False

    def let_in(self) -> bool:
        return self.h._gate() and not self.h._startup_hold()

    def query(self, name: str) -> str:
        return parse_qs(urlparse(self.h.path).query).get(name, [""])[0]

    async def send(self, send, more_body: bool = False) -> None:
        head, _, body = self.h.wfile.getvalue().partition(b"\r\n\r\n")
        status, headers = _parse_head(head)
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": more_body})


class Native:
    """A route answered here."""

    def __init__(self, front, path: str, answer):
        self.front, self.path, self.answer = front, path.encode(), answer

    async def __call__(self, scope, receive, send) -> None:
        if (scope["method"] != "GET" or scope["raw_path"] != self.path
                or os.environ.get("ENSEMBLE_PTY_PREFLIGHT")):
            await pass_through(scope, receive, send)
            return
        began = time.monotonic()
        try:
            asked = _Asked(self.front, scope)
        except http.client.HTTPException:   # too many headers, or too long: a 431
            await pass_through(scope, receive, send)
            return
        try:
            if asked.let_in():
                await self.answer(asked, scope, send, began)
            else:
                await asked.send(send)
                if self.answer is _events:
                    _timed(scope, began)
        finally:
            if self.answer is not _events:      # it says so itself, at its first message
                _timed(scope, began)


async def _health(asked, scope, send, began) -> None:
    # Off the loop: it reads the database's status file.
    asked.h._send_json(200, await asyncio.to_thread(asked.h.server.hub.health_payload))
    await asked.send(send)


async def _metrics(asked, scope, send, began) -> None:
    # Off the loop: it sorts every endpoint's samples.
    asked.h._send_json(200, await asyncio.to_thread(_snapshot))
    await asked.send(send)


def _snapshot() -> dict:
    hub_metrics.begin("GET", "/api/metrics")    # it lists itself among the open requests
    try:
        return hub_metrics.snapshot()
    finally:
        hub_metrics.end(None)                   # counted by _timed


async def _changes(asked, scope, send, began) -> None:
    asked.h._send_json(200, changes.since(changes.parse_rev(asked.query("since"))))
    await asked.send(send)


async def _events(asked, scope, send, began) -> None:
    """The live line: changes.py writes to a link of its own, no thread waits."""
    h, conn = asked.h, scope["state"]["connection"]
    if changes.full():
        h._send_json(503, {"error": "too_many_streams"})
        await asked.send(send)
        _timed(scope, began)
        return
    again = changes.parse_rev(h.headers.get("Last-Event-ID"))
    first = changes.since(changes.parse_rev(asked.query("since")) if again is None else again)
    h.send_response(200)
    h.send_header("Content-Type", "text/event-stream")
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(changes.message(first))
    ours, theirs = socket.socketpair()
    ours.setblocking(False)
    conn.drop_link()
    conn.link = link = Link(*await asyncio.open_connection(sock=ours, limit=CHUNK))
    if conn.lost or not changes.add_stream(theirs, first["rev"]):
        theirs.close()              # gone, or filled up meanwhile: the page connects again
    else:
        change_watch.wake()
        if h.server.stopping:
            changes.close_streams()
    await asked.send(send, more_body=True)
    _timed(scope, began)
    while data := await _read(link):
        await send({"type": "http.response.body", "body": data, "more_body": True})
    conn.drop_link()
    await send({"type": "http.response.body", "body": b""})


async def _read(link: Link) -> bytes:
    try:
        return await link.reader.read(CHUNK)
    except OSError:
        return b""


def make_app(front) -> Starlette:
    """The routes answered here, then today's server for everything else."""
    routes = []
    if issubclass(front.RequestHandlerClass, front.hub.Handler):
        for path, answer in zip(NATIVE, (_health, _metrics, _changes, _events)):
            routes.append(Route(path, Native(front, path, answer)))
    app = Starlette(routes=routes)
    # Not a Mount("/"): "OPTIONS *" and "GET http://host/path" are outside it.
    app.router.default = pass_through
    app.router.redirect_slashes = False
    return app


class _Uvicorn(uvicorn.Server):
    """uvicorn on one thread of the hub: no signals, no lifespan, no clock."""

    def __init__(self, config):
        super().__init__(config)
        self.stop = asyncio.Event()

    @contextlib.contextmanager
    def capture_signals(self):
        yield

    async def main_loop(self) -> None:
        await self.stop.wait()      # uvicorn's own wakes ten times a second

    async def shutdown(self, sockets=None) -> None:
        for s in self.servers:
            s.close()
        for c in list(self.server_state.connections):
            c.shutdown()
        end = time.monotonic() + STOP_S
        while self.server_state.connections and time.monotonic() < end:
            await asyncio.sleep(0.02)
        for c in list(self.server_state.connections):
            c.transport.abort()
        await asyncio.sleep(0)
        for t in list(self.server_state.tasks):
            t.cancel()


def over(base: type) -> type:
    """``base`` (dashboard.HubServer) with the front door on its port."""
    hub_module = sys.modules[base.__module__]
    logging.getLogger("uvicorn.error").setLevel(logging.ERROR)

    class FrontDoor(base):
        hub = hub_module

        def __init__(self, *args, **kwargs):
            self._loop = self._server = None
            self._plain = False         # today's server took the port back
            self._served = threading.Event()
            self._served.set()
            self._lock = threading.Lock()
            super().__init__(*args, **kwargs)

        def idle_s(self) -> float:
            return self.hub.KEEPALIVE_IDLE_S

        async def open_link(self, here, peer) -> Link:
            ours, theirs = socket.socketpair()
            end = LinkEnd(theirs, here, peer)
            try:
                ours.setblocking(False)
                end.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 2 * PIECE)
                link = Link(*await asyncio.open_connection(sock=ours, limit=PIECE))
                link.writer.transport.max_size = PIECE      # what one turn takes in
                self.process_request(end, peer)     # today's server: a thread, as for any client
            except BaseException:
                ours.close()
                end.close()
                raise
            return link

        async def _serve(self) -> None:
            config = uvicorn.Config(
                make_app(self), http=Connection, ws="none", loop="asyncio", lifespan="off",
                interface="asgi3", log_config=None, access_log=False,
                # Never a client's address from a header.
                proxy_headers=False, server_header=False, date_header=False,
                backlog=self.request_queue_size, h11_max_incomplete_event_size=HEAD_MAX)
            config.front = self
            server = _Uvicorn(config)
            with self._lock:
                self._loop, self._server = asyncio.get_running_loop(), server
                if self.stopping:
                    return
            # A copy of the listening socket: should this end, the port is
            # still this hub's.
            await server.serve(sockets=[self.socket.dup()])

        def serve_forever(self, poll_interval=0.5):
            self._served.clear()
            try:
                asyncio.run(self._serve())
            except Exception as e:  # noqa: BLE001 - the hub must answer
                if not self.stopping:
                    front_door.stopped(e)
                    traceback.print_exc()
                    print("[front door] stopped; today's server takes the port", flush=True)
                    self._plain = True
            finally:
                self._served.set()
            if self._plain:
                super().serve_forever(poll_interval)

        def shutdown(self):
            if self._plain:
                super().shutdown()
                return
            with self._lock:
                self.stopping = True
                loop, server = self._loop, self._server
            changes.close_streams()
            if server is not None:
                with contextlib.suppress(RuntimeError):     # the loop has ended
                    loop.call_soon_threadsafe(server.stop.set)
                self._served.wait()
            self.close_idle()

    FrontDoor.__name__ = FrontDoor.__qualname__ = "FrontDoor"
    return FrontDoor

"""The front door: Starlette on uvicorn, today's server behind it (ED-500).

``over(HubServer)`` is a HubServer whose ``serve_forever`` runs uvicorn on the
listening socket. Every read and write (request_kinds.moved) is answered here:
two on the event loop (NATIVE), the rest by today's Handler on a thread
(Answers). Every other request goes to today's server, unchanged, over a *link*.

A link is a socket pair, not a port. Today's server gets one end as if it had
accepted it, with the client's own address and the address the client
connected to; so every rule it has (this machine or the tailnet, which program
sent it, which origin is the hub's) reads what it always read. Nothing but the
front door can make a link, and no header says who the client is, so passing
through can neither gain nor lose a right. Each client connection has at most
one link, kept between its requests, and it ends with the connection.

What is answered here is today's Handler's own answer, not a copy of its code: a
Handler with no socket runs its own ``_gate``, ``_startup_hold`` and ``do_GET``
(or ``do_POST``, ``do_PUT``, ``do_DELETE``) and writes to memory (_Asked).

A write runs to its end, also when its client has left: what it was asked is
done, and what it does after its answer too. Its body is read as it arrives
(_Arriving), so a large file is never held whole; its answer leaves as soon as it is complete, before what comes after it.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import http.client
import io
import logging
import os
import queue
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
import request_kinds

HEAD_MAX = 1 << 18              # a request's or an answer's headers, at most
CHUNK = 1 << 16
# An answer of a megabyte (the session list) in as few turns of the event loop
# as it can: each turn may wait for a busy thread to give up the interpreter.
PIECE = 1 << 20
STOP_S = 2.0                    # a stopping server waits this long for answers being sent
LINE_MAX = 1 << 16              # http.server's own limit of a request line
BODY_MAX = 1 << 20              # a question's body, held here; a longer one passes through
BODY_S = 30.0                   # and it has to be here, whole, this long after its headers
STALL_S = 120.0                 # a write's body may take any time, but not this long without a byte
# Answered on the event loop, only as a GET of exactly this path; anything else
# about them (a HEAD, an escaped spelling) goes the way of every other request.
NATIVE = ("/api/changes", "/api/events")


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
        self.writing: asyncio.Future | None = None  # a write answered here, until its handler ends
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

    async def written(self) -> bool:
        """One request of a connection at a time, as today: the one before may
        be a write whose handler still runs. False when the server stopped
        meanwhile, and has ended the connection."""
        try:
            if self.writing is not None:
                await asyncio.wait({self.writing})
        except asyncio.CancelledError:
            return False
        return True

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


def _refused(scope) -> bool:
    """Whether today's server refuses the request line before its Handler has it
    (a 414, a 505): it passes through, to be refused there."""
    n = len(scope["method"]) + len(_target(scope)) + len("  HTTP/1.1\r\n")
    return n > LINE_MAX or not scope["http_version"].startswith("1.")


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
    """What a Handler asks of its connection here: the hub's own address,
    whether the client is still there (hub_metrics), and how long to wait for
    more of a body (_Arriving)."""

    def __init__(self, conn: Connection):
        self._conn, self.timeout = conn, None

    def getsockname(self):
        return self._conn.here

    def gone(self) -> bool:
        return self._conn.lost

    def settimeout(self, seconds) -> None:
        self.timeout = seconds


class _Arriving:
    """A write's body, read by its Handler's thread as the client sends it.
    uvicorn stops reading the client while 64 KB wait here."""

    def __init__(self, receive, cycle, address: _Address):
        self._receive, self._cycle, self._address = receive, cycle, address
        self._loop = asyncio.get_running_loop()
        self._have, self._ended = bytearray(), False

    async def _more(self) -> tuple[bytes, bool]:
        """(what came, whether that was the last of it)."""
        msg = await self._receive()
        if msg["type"] == "http.request":
            return msg["body"], not msg["more_body"]
        return bytes(self._cycle.body), True    # the client left: what it sent first still counts

    def read(self, n: int) -> bytes:
        """``n`` bytes; fewer only when no more come."""
        while len(self._have) < n and not self._ended:
            coming = asyncio.run_coroutine_threadsafe(self._more(), self._loop)
            try:
                data, self._ended = coming.result(min(self._address.timeout or STALL_S, STALL_S))
            except concurrent.futures.TimeoutError:
                coming.cancel()
                self._ended = True
                raise TimeoutError("the rest of the body does not come") from None
            self._have += data
        data = bytes(self._have[:n])
        del self._have[:n]
        return data


class _Sink:
    """What a Handler writes, kept as it wrote it: a list of ten megabytes is
    not copied on its way out. A write's says when its answer is complete
    (``whole``, called on the Handler's thread), and never that the client left."""

    def __init__(self, conn: Connection):
        self.conn, self.pieces = conn, []
        self.whole, self.headed, self.left, self.sent = None, False, None, False

    def write(self, data) -> int:
        if self.conn.lost and self.whole is None:
            raise BrokenPipeError("the client left")    # as its socket would say
        if self.sent:
            return len(data)            # past the end of its answer
        self.pieces.append(data)
        if self.whole is not None:
            self._count(data)
        return len(data)

    def _count(self, data) -> None:
        if not self.headed:             # the head is one write
            self.headed = True
            head, _, data = data.partition(b"\r\n\r\n")
            found = re.search(rb"(?mi)^content-length: *(\d+)\r?$", head)
            self.left = int(found[1]) if found else None
        if self.left is None:
            return                      # it ends with its handler
        self.left -= len(data)
        if self.left <= 0:
            self.sent = True
            self.whole()

    def flush(self) -> None:
        pass

    def answer(self):
        """(status, headers, body)."""
        if not self.pieces:
            raise BadHead(b"")
        head, _, first = self.pieces[0].partition(b"\r\n\r\n")   # the head is one write
        body = [p for p in (first, *self.pieces[1:]) if p]
        return (*_parse_head(head), body[0] if len(body) == 1 else b"".join(body))


class _Asked:
    """Today's Handler for one request, with no socket: its rules decide and
    its writers write, to memory."""

    def __init__(self, front, scope):
        conn = scope["state"]["connection"]
        h = self.h = front.RequestHandlerClass.__new__(front.RequestHandlerClass)
        h.server, h.client_address, h.connection = front, conn.peer, _Address(conn)
        h.command, h.path = scope["method"], _target(scope)
        h.request_version = "HTTP/" + scope["http_version"]
        h.requestline = f"{h.command} {h.path} {h.request_version}"
        h.headers = http.client.parse_headers(io.BytesIO(_head_lines(scope) + b"\r\n"))
        self.has_body(io.BytesIO(), 0)
        # Kept here too: a HEAD puts a sink of its own over h.wfile.
        self.out = h.wfile = _Sink(conn)
        h.close_connection = False

    def has_body(self, body, length: int) -> None:
        self.h.rfile = self.h.server.hub._RequestBody(body, length)

    def let_in(self) -> bool:
        return self.h._gate() and not self.h._startup_hold()

    def query(self, name: str) -> str:
        return parse_qs(urlparse(self.h.path).query).get(name, [""])[0]

    async def send(self, send, more_body: bool = False) -> None:
        status, headers, body = self.out.answer()
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": more_body})


class Workers:
    """Threads for answers that may wait for a file, git or a lock. One more
    whenever none is free, as today's server has one per connection: a stuck
    read holds up no other. Not an executor: that has a limit, and its threads
    are waited for when the hub ends."""

    def __init__(self, idle_s: float = 15.0):
        self.idle_s = idle_s
        self._lock = threading.Lock()
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._free = 0              # threads waiting for a job that no job was put for

    def submit(self, job) -> None:
        with self._lock:
            if self._free:
                self._free -= 1
                self._jobs.put(job)
                return
        threading.Thread(target=self._run, args=(job,), name="front-door", daemon=True).start()

    def _run(self, job) -> None:
        while True:
            job()
            job = None              # its answer may be megabytes
            with self._lock:
                self._free += 1
            while job is None:
                try:
                    job = self._jobs.get(timeout=self.idle_s)
                except queue.Empty:
                    with self._lock:
                        if self._free:
                            self._free -= 1
                            return
                    # A job was put as this thread gave up: it, or another free one, takes it.

    async def run(self, what):
        """``what()`` on a thread; its result, or what it raised."""
        loop = asyncio.get_running_loop()
        done = loop.create_future()

        def tell(result, error) -> None:
            if done.done():
                return              # nobody waits any more
            if error is None:
                done.set_result(result)
            else:
                done.set_exception(error)

        def job() -> None:
            result = error = None
            try:
                result = what()
            except BaseException as e:  # noqa: BLE001 - raised where it is awaited
                error = e if isinstance(e, Exception) else RuntimeError(repr(e))
            with contextlib.suppress(RuntimeError):     # the loop has ended
                loop.call_soon_threadsafe(tell, result, error)

        self.submit(job)
        return await done


def _body_length(scope) -> int | None:
    """The length of a request's body; None when its headers do not say."""
    sent = {k: v for k, v in scope["headers"] if k in (b"content-length", b"transfer-encoding")}
    raw = sent.get(b"content-length", b"0")
    return int(raw) if raw.isdigit() and b"transfer-encoding" not in sent else None


async def _whole_body(receive) -> bytes | None:
    """A request's body; None when its client left before the end of it."""
    pieces, more = [], True
    while more:
        msg = await receive()
        if msg["type"] != "http.request":
            return None
        pieces.append(msg["body"])
        more = msg["more_body"]
    return b"".join(pieces)


class Answers:
    """Every request without a route of its own: a read or a write
    (request_kinds.moved) is answered here, by today's Handler on a thread; the
    rest passes through."""

    def __init__(self, front):
        self.front, self.workers = front, Workers()

    def takes(self, scope) -> str:
        """The kind of a request answered here; "" for one that passes through."""
        raw = scope["raw_path"]
        if not raw.startswith(b"/") or raw.startswith(b"//") or _refused(scope):
            return ""               # today's server has its own reading of these
        method, path = scope["method"], urlparse(_target(scope)).path
        length = _body_length(scope)
        if length is None or not request_kinds.moved(method, path):
            return ""
        kind = request_kinds.find(method, path)[0]
        if kind == request_kinds.READ:
            if length > (BODY_MAX if method == "POST" else 0):
                return ""
            if method == "POST" and b"content-length" not in dict(scope["headers"]):
                return ""
        return kind

    def _let_in(self, scope) -> bool:
        """The access check alone, on a Handler of its own: what it writes is dropped."""
        try:
            return _Asked(self.front, scope).h.lets_in_post()
        except BrokenPipeError:     # refused, and the client has left
            return False

    async def __call__(self, scope, receive, send) -> None:
        conn: Connection = scope["state"]["connection"]
        cycle = conn.cycle
        if not await conn.written():
            return
        kind = self.takes(scope)
        if not kind:
            await pass_through(scope, receive, send)
            return
        began = time.monotonic()
        try:
            asked = _Asked(self.front, scope)
        except http.client.HTTPException:   # too many headers, or too long: a 431
            await pass_through(scope, receive, send)
            return
        if kind == request_kinds.WRITE:
            await self._write(asked, scope, receive, send, conn, cycle, began)
            return
        # Who has no access is refused without waiting for the body, by the
        # answer below: the same checks refuse there before they read it.
        if scope["method"] == "POST" and self._let_in(scope):
            try:
                body = await asyncio.wait_for(_whole_body(receive), BODY_S)
            except asyncio.TimeoutError:
                body = None
                await conn.hang_up()
            if body is None:        # the client left, or stalled, before it had asked
                hub_metrics.record(hub_metrics.route_of("POST", asked.h.path), time.monotonic() - began, True)
                return
            asked.has_body(io.BytesIO(body), len(body))
        try:
            if await self.workers.run(asked.h.answer_in_memory):
                await asked.send(send)
            else:
                await conn.hang_up()
        except BadHead:
            await conn.hang_up()
        finally:
            _answered(scope, began)

    async def _write(self, asked, scope, receive, send, conn, cycle, began) -> None:
        length = _body_length(scope)
        if cycle.more_body and not self._let_in(scope):
            # Refused, by the same check, without waiting for its body. The
            # answer says that the connection ends when today's would: its body
            # is too long to be read and dropped.
            asked.h.close_connection = length > self.front.hub.BODY_DRAIN_MAX
        elif cycle.more_body:
            asked.has_body(_Arriving(receive, cycle, asked.h.connection), length)
        else:
            asked.has_body(io.BytesIO(bytes(cycle.body)), length)
        loop, whole = asyncio.get_running_loop(), asyncio.Event()

        def tell() -> None:
            with contextlib.suppress(RuntimeError):     # the loop has ended
                loop.call_soon_threadsafe(whole.set)

        asked.out.whole = tell
        ran = conn.writing = asyncio.ensure_future(self.workers.run(asked.h.answer_in_memory))
        complete = asyncio.ensure_future(whole.wait())
        open_ = False
        try:
            try:
                await asyncio.wait({ran, complete}, return_when=asyncio.FIRST_COMPLETED)
                if asked.out.sent or ran.result():
                    # A refusal may come before the end of the body. The client
                    # has it whole now, but uvicorn is not told that it ended:
                    # it would close at once, and a client still sending loses
                    # the answer. The handler reads the rest first (_files_drain).
                    open_ = asked.out.sent and cycle.more_body
                    await asked.send(send, more_body=open_)
                else:
                    await conn.hang_up()
            except BadHead:
                await conn.hang_up()
            finally:
                complete.cancel()
                _answered(scope, began)
            await asyncio.wait({ran})       # what it does after its answer
            if open_:
                await send({"type": "http.response.body", "body": b""})
            if conn.writing is ran:
                conn.writing = None
        except asyncio.CancelledError:
            pass                    # the server stops, and has ended the connection


class Native:
    """A route answered here, on the event loop."""

    def __init__(self, front, path: str, answer, otherwise):
        self.front, self.path, self.answer, self.otherwise = front, path.encode(), answer, otherwise

    async def __call__(self, scope, receive, send) -> None:
        if (scope["method"] != "GET" or scope["raw_path"] != self.path or _refused(scope)
                or os.environ.get("ENSEMBLE_PTY_PREFLIGHT")):
            await self.otherwise(scope, receive, send)
            return
        if not await scope["state"]["connection"].written():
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
        except BrokenPipeError:
            pass                    # the client left meanwhile
        finally:
            if self.answer is not _events:      # it says so itself, at its first message
                _timed(scope, began)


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
    """What is answered here, then today's server for everything else."""
    routes, default = [], pass_through
    if issubclass(front.RequestHandlerClass, front.hub.Handler):
        default = Answers(front)
        for path, answer in zip(NATIVE, (_changes, _events)):
            routes.append(Route(path, Native(front, path, answer, default)))
    app = Starlette(routes=routes)
    # Not a Mount("/"): "OPTIONS *" and "GET http://host/path" are outside it.
    app.router.default = default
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

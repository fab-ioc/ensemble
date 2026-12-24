"""The front door: Starlette on uvicorn (ED-500); today's server is only its fallback (ED-504).

``over(HubServer)`` is a HubServer whose ``serve_forever`` runs uvicorn on the
listening socket. Every request is answered here, in one of four ways:

- two reads on the event loop (NATIVE); the live line holds no thread;
- every other read, its answer held in memory until it is whole;
- a write, which runs to its end also when its client has left; its answer
  leaves as soon as it is complete, before what comes after it;
- the rest as it comes (_Flow): terminals, downloads and videos, an address the
  hub does not have, a request that is not plain. What the Handler writes is
  sent as it writes it, and it waits while the client is slow to take it.

What answers is today's Handler itself, not a copy of its code: a Handler with no
socket, on a thread. It has the client's own address and the address the client
connected to, so every rule (this machine or the tailnet, which program sent it,
which origin is the hub's) reads what it always read, and no header says who the
client is. A body is read as it arrives (_Arriving), so a large file is never
held whole.

Today's server takes a request only if uvicorn stops (front_door.stopped).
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
import hub_copies
import hub_metrics
import request_kinds

HEAD_MAX = 1 << 18              # a request's or an answer's headers, at most
CHUNK = 1 << 16
# An answer of a megabyte (the session list) in as few turns of the event loop
# as it can: each turn may wait for a busy thread to give up the interpreter.
PIECE = 1 << 20
STOP_S = 2.0                    # a stopping server waits this long for answers being sent
LINE_MAX = 1 << 16              # http.server's own limit of a request line
BODY_MAX = 1 << 20              # a question's body, held here; a longer one is read as it arrives
BODY_S = 30.0                   # and it has to be here, whole, this long after its headers
STALL_S = 120.0                 # a write's body may take any time, but not this long without a byte
# Answered on the event loop, only as a GET of exactly this path; anything else
# about them (a HEAD, an escaped spelling) goes the way of every other request.
LIVE_LINE = "/api/events"
NATIVE = ("/api/changes", LIVE_LINE)


def versions() -> str:
    return f"starlette {starlette.__version__}, uvicorn {uvicorn.__version__}, h11 {h11.__version__}"


class Connection(H11Protocol):
    """One client connection: uvicorn's, and what is answered on it."""

    def __init__(self, config, server_state, app_state, _loop=None):
        super().__init__(config, server_state, {**app_state, "connection": self}, _loop)
        self.front = config.front
        self.timeout_keep_alive = self.front.idle_s()
        self.line: asyncio.StreamWriter | None = None   # its live line's end of the pair changes.py writes to
        self.writing: asyncio.Future | None = None  # a write answered here, until its handler ends
        self.lost = False

    def connection_made(self, transport) -> None:
        super().connection_made(transport)
        hub_copies.connected(1)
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
        hub_copies.connected(-1)
        super().connection_lost(exc)
        self._unset_keepalive_if_required()
        self.end_line()             # changes.py sees it go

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

    def end_line(self) -> None:
        line, self.line = self.line, None
        if line is not None:
            line.close()

    async def hang_up(self) -> None:
        """End the client's connection with no (more) answer: what today's
        server does when an answer breaks off."""
        self.transport.abort()
        await asyncio.sleep(0)      # connection_lost runs: uvicorn sees it gone


def _target(scope) -> str:
    raw = scope["raw_path"]
    if scope["query_string"]:
        raw += b"?" + scope["query_string"]
    return raw.decode("latin-1")


def _refused(scope) -> bool:
    """Whether the Handler refuses the request line itself (a 414, a 505), when
    it reads it."""
    n = len(scope["method"]) + len(_target(scope)) + len("  HTTP/1.1\r\n")
    return n > LINE_MAX or not scope["http_version"].startswith("1.")


def _head_lines(scope, skip=()) -> bytes:
    return b"".join(k + b": " + v + b"\r\n" for k, v in scope["headers"] if k not in skip)


class BadHead(Exception):
    """What the Handler wrote is no HTTP answer."""


def _parse_head(head: bytes):
    """(status, headers) of an answer's head, as the Handler wrote it."""
    lines = head.rstrip(b"\r\n").split(b"\r\n")
    if not re.match(rb"HTTP/1\.[01] [1-9]\d\d( |$)", lines[0]):
        raise BadHead(lines[0][:80])
    headers = []
    for line in lines[1:]:
        k, _, v = line.partition(b":")
        headers.append((k, v.strip()))
    return int(lines[0].split(b" ", 2)[1]), headers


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


class _Request:
    """A request as its Handler reads it from a socket: the line and the
    headers, then the body as it arrives."""

    def __init__(self, scope, body: _Arriving):
        skip = {b"expect"}          # answered by uvicorn, as the body is read
        if any(k == b"transfer-encoding" for k, _ in scope["headers"]):
            skip.add(b"content-length")     # it reads no chunked body, and says so from the header
        self._head = io.BytesIO(b"".join((
            scope["method"].encode("latin-1"), b" ", _target(scope).encode("latin-1"),
            b" HTTP/", scope["http_version"].encode("latin-1"), b"\r\n", _head_lines(scope, skip), b"\r\n")))
        self._body = body

    def readline(self, limit: int = -1) -> bytes:
        return self._head.readline(limit)

    def read(self, n: int) -> bytes:
        return self._head.read(n) or self._body.read(n)


class _Flow:
    """What a Handler writes, for the client as it is written. The Handler's
    thread waits while a megabyte of it is still to be sent. A read learns at
    its next write that the client left, as its socket would say; anything else
    is not told, and runs to its end."""

    def __init__(self, conn: Connection, told: bool):
        self._conn, self._told = conn, told
        self._loop, self._more = asyncio.get_running_loop(), asyncio.Event()
        self._room = threading.Condition()
        self._pieces, self._held = [], 0
        self._ended = self._closed = False
        self.failed = False         # its Handler broke off

    def _nobody(self) -> bool:
        if not self._closed and not self._conn.lost:
            return False
        if self._told:
            raise BrokenPipeError("the client left")
        return True

    def _tell(self) -> None:
        with contextlib.suppress(RuntimeError):     # the loop has ended
            self._loop.call_soon_threadsafe(self._more.set)

    def write(self, data) -> int:
        with self._room:
            if not self._nobody():
                self._pieces.append(data)
                self._held += len(data)
                self._tell()
                while self._held > PIECE and not self._nobody():
                    self._room.wait()
        return len(data)

    def flush(self) -> None:
        pass

    def end(self, failed: bool) -> None:
        """The Handler has ended (on its thread)."""
        with self._room:
            self._ended, self.failed = True, failed
        self._tell()

    def close(self) -> None:
        """Nothing more is sent: a Handler that waits goes on."""
        with self._room:
            self._closed = True
            self._room.notify_all()

    async def take(self) -> list:
        """What was written since the last time; nothing once the Handler has ended."""
        while True:
            self._more.clear()
            with self._room:
                pieces, self._pieces, self._held = self._pieces, [], 0
                ended = self._ended
                self._room.notify_all()
            if pieces or ended:
                return pieces
            await self._more.wait()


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


def _handler(front, scope):
    """Today's Handler for one request, with no socket."""
    conn = scope["state"]["connection"]
    h = front.RequestHandlerClass.__new__(front.RequestHandlerClass)
    h.server, h.client_address, h.connection = front, conn.peer, _Address(conn)
    h.close_connection = False
    return h


class _Asked:
    """A request read already: its Handler's rules decide and its writers write,
    to memory."""

    def __init__(self, front, scope):
        h = self.h = _handler(front, scope)
        path = _target(scope)
        # http.server reads "//x" as "/x" too.
        h.command, h.path = scope["method"], "/" + path.lstrip("/") if path.startswith("//") else path
        h.request_version = "HTTP/" + scope["http_version"]
        h.requestline = f"{h.command} {h.path} {h.request_version}"
        h.headers = http.client.parse_headers(io.BytesIO(_head_lines(scope) + b"\r\n"))
        self.has_body(io.BytesIO(), 0)
        # Kept here too: a HEAD puts a sink of its own over h.wfile.
        self.out = h.wfile = _Sink(scope["state"]["connection"])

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
    """Every request without a route of its own, answered by today's Handler on
    a thread: a plain read or write (request_kinds) as one, the rest as it comes."""

    def __init__(self, front):
        self.front, self.workers = front, Workers()
        self.hubs = issubclass(front.RequestHandlerClass, front.hub.Handler)
        self.line = Native(front, LIVE_LINE, _events, self)

    def takes(self, scope) -> str:
        """READ or WRITE for a request answered as one; "" for one answered as it comes."""
        raw = scope["raw_path"]
        if not self.hubs or not raw.startswith(b"/") or raw.startswith(b"//") or _refused(scope):
            return ""               # the Handler has its own reading of these
        method, path = scope["method"], urlparse(_target(scope)).path
        length = _body_length(scope)
        kind = request_kinds.find(method, path)
        if length is None or kind not in (request_kinds.READ, request_kinds.WRITE):
            return ""
        if kind == request_kinds.READ:
            if length > (BODY_MAX if method == "POST" else 0):
                return ""
            if method == "POST" and b"content-length" not in dict(scope["headers"]):
                return ""
        return kind

    def _asks_for_the_line(self, scope) -> bool:
        """Another spelling of the live line (http://host/api/events, //api/events)."""
        path = _target(scope)
        path = "/" + path.lstrip("/") if path.startswith("//") else path
        return (self.hubs and scope["method"] == "GET" and urlparse(path).path == LIVE_LINE
                and not _refused(scope) and not _looks_only())

    async def as_it_comes(self, scope, receive, send) -> None:
        """The Handler reads the request itself, from its first line on, and
        what it writes is sent as it writes it."""
        conn: Connection = scope["state"]["connection"]
        began = time.monotonic()
        h = _handler(self.front, scope)
        h.rfile = _Request(scope, _Arriving(receive, conn.cycle, h.connection))
        out = h.wfile = _Flow(conn, scope["method"] in ("GET", "HEAD"))

        def run() -> None:
            failed = True
            try:
                h.handle_one_request()
                failed = False
            except Exception:       # noqa: BLE001 - told as today's server tells it
                self.front.handle_error(None, conn.peer)
            finally:
                out.end(failed)

        self.workers.submit(run)
        try:
            if not await self._flow(scope["method"], out, send):
                await conn.hang_up()
        except BadHead:
            await conn.hang_up()
        except asyncio.CancelledError:
            pass                    # the server stops, and has ended the connection
        finally:
            out.close()
            _answered(scope, began)

    async def _flow(self, method: str, out: _Flow, send) -> bool:
        """The answer, to the client; False when it broke off. Its end is told
        once the Handler has ended, so the connection's next request waits for it."""
        pieces = await out.take()
        if not pieces:
            return False
        head, _, first = pieces[0].partition(b"\r\n\r\n")       # the head is one write
        status, headers = _parse_head(head)
        length = {k.lower(): v for k, v in headers}.get(b"content-length")
        left = 0 if method == "HEAD" or status in (204, 304) else None if length is None else int(length)
        await send({"type": "http.response.start", "status": status, "headers": headers})
        pieces[0] = first
        while pieces:
            data = b"".join(pieces)
            if left is not None:
                data = data[:left]
                left -= len(data)
            if data:
                await send({"type": "http.response.body", "body": data, "more_body": True})
            pieces = await out.take()
        if left or (left is None and out.failed):
            return False
        await send({"type": "http.response.body", "body": b""})
        return True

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
            await (self.line.take if self._asks_for_the_line(scope) else self.as_it_comes)(scope, receive, send)
            return
        began = time.monotonic()
        try:
            asked = _Asked(self.front, scope)
        except http.client.HTTPException:   # too many headers, or too long: a 431
            await self.as_it_comes(scope, receive, send)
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


def _looks_only() -> bool:
    """A hub that only looks (a preflight) answers few addresses: the Handler knows which."""
    return bool(os.environ.get("ENSEMBLE_PTY_PREFLIGHT"))


class Native:
    """A route answered here, on the event loop."""

    def __init__(self, front, path: str, answer, answers: Answers):
        self.front, self.path, self.answer, self.answers = front, path.encode(), answer, answers

    async def __call__(self, scope, receive, send) -> None:
        plain = scope["method"] == "GET" and scope["raw_path"] == self.path and not _refused(scope)
        await (self.take if plain and not _looks_only() else self.answers)(scope, receive, send)

    async def take(self, scope, receive, send) -> None:
        if not await scope["state"]["connection"].written():
            return
        began = time.monotonic()
        try:
            asked = _Asked(self.front, scope)
        except http.client.HTTPException:   # too many headers, or too long: a 431
            await self.answers.as_it_comes(scope, receive, send)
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
    """The live line: changes.py writes to a socket pair, no thread waits."""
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
    reader, conn.line = await asyncio.open_connection(sock=ours, limit=CHUNK)
    if conn.lost or not changes.add_stream(theirs, first["rev"]):
        theirs.close()              # gone, or filled up meanwhile: the page connects again
    else:
        change_watch.wake()
        if h.server.stopping:
            changes.close_streams()
    await asked.send(send, more_body=True)
    _timed(scope, began)
    while data := await _read(reader):
        await send({"type": "http.response.body", "body": data, "more_body": True})
    conn.end_line()
    await send({"type": "http.response.body", "body": b""})


async def _read(reader: asyncio.StreamReader) -> bytes:
    try:
        return await reader.read(CHUNK)
    except OSError:
        return b""


def make_app(front) -> Starlette:
    """The routes answered on the event loop, and Answers for everything else."""
    answers = Answers(front)
    routes = [Route(path, Native(front, path, answer, answers))
              for path, answer in zip(NATIVE, (_changes, _events)) if answers.hubs]
    app = Starlette(routes=routes)
    # Not a Mount("/"): "OPTIONS *" and "GET http://host/path" are outside it.
    app.router.default = answers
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
            await server.serve(sockets=[hub_copies.serving(self.socket)])

        def serve_forever(self, poll_interval=0.5):
            self._served.clear()
            try:
                asyncio.run(self._serve())
            except Exception as e:  # noqa: BLE001 - the hub must answer
                if not self.stopping:
                    front_door.stopped(e)
                    traceback.print_exc()
                    if hub_copies.member():     # never today's server beside the other copies
                        hub_copies.give_up(f"the front door stopped: {type(e).__name__}: {e}")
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

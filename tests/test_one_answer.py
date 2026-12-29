"""One answer for pages that ask the same at once (one_answer.py, ED-540): who
waits gets an answer begun after it asked, and each page its own 304 or gzip."""
import own_home  # noqa: F401  (first: this run gets its own home)
import gzip
import http.client
import json
import threading
import time
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

import dashboard
import hub_metrics
import one_answer


class Maker:
    """Answers "1", "2"...; each waits for its turn when ``hold`` is set."""

    def __init__(self, hold=()):
        self.n, self.begun = 0, {}
        self.go = {i: threading.Event() for i in hold}
        self.started = {i: threading.Event() for i in range(1, 9)}
        self.fail = set()

    def __call__(self):
        self.n += 1
        n = self.n
        self.started[n].set()
        if n in self.go:
            assert self.go[n].wait(10)
        if n in self.fail:
            raise ValueError(n)
        return n


def ask(one, make, out, key="k"):
    def run():
        try:
            out.append(one.get(key, make))
        except Exception as e:      # noqa: BLE001
            out.append(e)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def waiting(n):
    """Until n requests wait for an answer under way."""
    end = time.time() + 10
    while _Counted.n < n:
        assert time.time() < end
        time.sleep(0.005)


class _Counted(one_answer._Making):
    n = 0

    def wait(self):
        type(self).n += 1
        super().wait()


@pytest.fixture(autouse=True)
def counted():
    _Counted.n = 0
    with patch.object(one_answer, "_Making", _Counted):
        yield


def test_who_asks_meanwhile_shares_the_next_answer_not_the_one_under_way():
    one, make, first, rest = one_answer.OneAnswer(), Maker(hold=(1,)), [], []
    a = ask(one, make, first)
    assert make.started[1].wait(10)
    others = [ask(one, make, rest) for _ in range(5)]
    waiting(5)
    assert make.n == 1
    make.go[1].set()
    for t in [a, *others]:
        t.join(10)
    assert first == [1]
    assert rest == [2] * 5
    assert one._making == {}


def test_who_asks_while_the_shared_one_is_made_waits_for_a_newer_one():
    one, make, a, b, c = one_answer.OneAnswer(), Maker(hold=(1, 2)), [], [], []
    ts = [ask(one, make, a)]
    assert make.started[1].wait(10)
    ts.append(ask(one, make, b))
    waiting(1)
    make.go[1].set()
    assert make.started[2].wait(10)
    ts.append(ask(one, make, c))
    waiting(2)
    make.go[2].set()
    for t in ts:
        t.join(10)
    assert (a, b, c) == ([1], [2], [3])
    assert one._making == {}


def test_other_addresses_do_not_wait_for_each_other():
    one, make, a, b = one_answer.OneAnswer(), Maker(hold=(1,)), [], []
    t = ask(one, make, a)
    assert make.started[1].wait(10)
    ask(one, make, b, key="other").join(10)
    assert b == [2]
    make.go[1].set()
    t.join(10)


def test_an_error_stays_with_its_own_request():
    one, make, a, b = one_answer.OneAnswer(), Maker(hold=(1, 2)), [], []
    make.fail = {1, 2}
    ts = [ask(one, make, a)]
    assert make.started[1].wait(10)
    ts += [ask(one, make, b) for _ in range(3)]
    waiting(3)
    make.go[1].set()
    assert make.started[2].wait(10)
    waiting(5)                      # the other two wait for the second
    make.go[2].set()
    for t in ts:
        t.join(10)
    assert isinstance(a[0], ValueError)
    assert sorted(str(x) for x in b) == ["2", "3", "4"]     # 2: the error; the others made their own
    assert sum(isinstance(x, Exception) for x in b) == 1
    assert one._making == {}


def test_a_page_that_left_stops_waiting_and_the_others_get_theirs():
    one, make, a, b = one_answer.OneAnswer(), Maker(hold=(1,)), [], []
    gone = threading.local()
    ts = [ask(one, make, a)]
    assert make.started[1].wait(10)

    def left():
        gone.yes = True
        with pytest.raises(hub_metrics.ClientGone):
            one.get("k", make)
        b.append("left")
    with patch.object(hub_metrics, "client_gone", lambda: getattr(gone, "yes", False)):
        t = threading.Thread(target=left, daemon=True)
        t.start()
        t.join(10)
        assert b == ["left"]
        ts.append(ask(one, make, b))
        waiting(2)
        make.go[1].set()
        for t in ts:
            t.join(10)
    assert (a, b) == ([1], ["left", 2])
    assert one._making == {}


def test_a_page_that_leaves_while_it_makes_the_answer_still_makes_it_for_the_others():
    one = one_answer.OneAnswer()

    def make():
        hub_metrics.checkpoint()
        return "made"
    with patch.object(hub_metrics, "client_gone", lambda: True):
        assert one.get("k", make) == "made"


# Over HTTP ------------------------------------------------------------------

@pytest.fixture
def hub():
    server = dashboard.HubServer(("127.0.0.1", 0), dashboard.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def get(url, **headers):
    try:
        with urlopen(Request(url, headers={k.replace("_", "-"): v for k, v in headers.items()}), timeout=20) as r:
            return r.status, r.headers, r.read()
    except HTTPError as e:
        return e.code, e.headers, e.read()


def _plain(url, **headers):
    with patch.object(dashboard, "ONE_ANSWER_GETS", frozenset()):
        return get(url, **headers)


def test_the_answers_are_those_each_page_got_before(hub, monkeypatch):
    monkeypatch.setattr(dashboard.threads, "is_threaded", lambda rid: True)
    room = dashboard.chatroom.create_room("Shared answers", [])
    rid = room["id"]
    for i in range(30):
        dashboard.chatroom.post_message(rid, "user", f"message {i} " + "x" * 200, to="all")
    # The threads are read beside the first answer, which goes without them.
    end = time.time() + 20
    while "threads" not in (json.loads(_plain(f"{hub}/api/room?id={rid}")[2]).get("points") or {}):
        assert time.time() < end, "the threads were never there"
        time.sleep(0.05)
    for path in (f"/api/room?id={rid}", f"/api/room/channel?id={rid}", f"/api/room/thread?id={rid}&mid=1",
                 f"/api/point/refs?room={rid}&ids=P1", "/api/room?id=room-none", "/api/room", "/api/room/channel",
                 "/api/room/thread", "/api/point/refs"):
        a, b = _plain(hub + path), get(hub + path)
        assert (a[0], a[2]) == (b[0], b[2]), path
        assert a[0] == 200 or rid not in path or "/thread?" in path, (path, a[2])
        for h in ("Content-Type", "Cache-Control", "ETag", "Vary", "Content-Encoding"):
            assert a[1][h] == b[1][h], (path, h)


def test_pages_that_share_an_answer_each_get_it_their_own_way(hub):
    """One that holds the copy: 304; one that reads gzip from afar: gzip; one plain."""
    path = "/api/room?id=room-shared"
    entered, go, calls = threading.Event(), threading.Event(), []
    room = {"id": "room-shared", "messages": [{"text": "y" * 40000}]}

    def made(self):
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            assert go.wait(20)
        return 200, json.dumps(room).encode()
    with patch.object(dashboard.Handler, "_made_answer", made), \
            patch.object(dashboard.Handler, "_revalidates", lambda self, code: True), \
            patch.object(dashboard.Handler, "_far_reader", lambda self: self.headers.get("X-Far") == "1"), \
            patch.object(dashboard, "ONE_ANSWER", one_answer.OneAnswer()):
        out = {}

        def page(name, **h):
            t = threading.Thread(target=lambda: out.__setitem__(name, get(hub + path, **h)), daemon=True)
            t.start()
            return t
        body = json.dumps(room).encode()
        ts = [page("first")]
        assert entered.wait(20)
        ts += [page("plain"), page("holds", If_None_Match=dashboard.weak_etag(body)),
               page("far", X_Far="1", Accept_Encoding="gzip")]
        waiting(3)
        go.set()
        for t in ts:
            t.join(20)
    assert len(calls) == 2
    assert out["first"][0] == out["plain"][0] == 200
    assert out["first"][2] == out["plain"][2] == body
    assert (out["holds"][0], out["holds"][2]) == (304, b"")
    assert out["far"][1]["Content-Encoding"] == "gzip"
    assert gzip.decompress(out["far"][2]) == body


def test_the_real_handler_shares_on_connections_that_stay_open(hub):
    """Several pages at once, each asking twice on one kept-alive connection,
    through the handler as it is: the second round is shared as the first."""
    room = dashboard.chatroom.create_room("Kept connections", [])
    rid = room["id"]
    for i in range(20):
        dashboard.chatroom.post_message(rid, "user", f"message {i}", to="all")
    path = f"/api/room?id={rid}"
    want = _plain(hub + path)[2]
    real, lock, state = dashboard.Handler._made_answer, threading.Lock(), {}
    get_once, came = dashboard.Handler.do_GET, []

    def counted(self):
        came.append(self.path)
        return get_once(self)

    def made(self):
        with lock:
            state["calls"] += 1
            first = state["calls"] == 1
        if first:
            state["entered"].set()
            assert state["go"].wait(20)
        return real(self)

    conns = [http.client.HTTPConnection(hub.split("//")[1], timeout=20) for _ in range(5)]
    socks = []

    def page(conn, out):
        def run():
            conn.request("GET", path)
            r = conn.getresponse()
            out.append((r.status, r.read()))
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t
    with patch.object(dashboard.Handler, "protocol_version", "HTTP/1.1"), \
            patch.object(dashboard.Handler, "do_GET", counted), \
            patch.object(dashboard.Handler, "_made_answer", made), \
            patch.object(dashboard, "ONE_ANSWER", one_answer.OneAnswer()):
        for _ in range(2):
            _Counted.n, out = 0, []
            state.update(calls=0, entered=threading.Event(), go=threading.Event())
            ts = [page(conns[0], out)]
            assert state["entered"].wait(20)
            ts += [page(c, out) for c in conns[1:]]
            waiting(4)
            state["go"].set()
            for t in ts:
                t.join(20)
            assert out == [(200, want)] * 5
            assert state["calls"] == 2
            socks.append([c.sock for c in conns])
    for c in conns:
        c.close()
    assert len(came) == 10, "do_GET runs once a request"
    assert None not in socks[0] and socks[0] == socks[1], "the same connections"

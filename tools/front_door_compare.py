"""The front door against today's server: the same answers, and how long each takes (ED-500).

    PYTHON tools/front_door_compare.py [--snapshot ~/e265] [--port 8795] [--n 300] [--out FILE.json]
                                        [--time-only PATH,PATH] [--replay REQUESTS.jsonl [--speed 10]]

PYTHON has the front door's packages (requirements-front-door.txt). One hub
runs on a copy of the snapshot (tools/perf_hub.py) with the front door on
--port, and today's server alone on --port + 1: the same process and the same
state, so whatever differs is the front door's doing. Every page and endpoint
of the merge check, and the ones that behave specially (revalidation, HEAD,
404, a refused POST), are asked of both and compared: status, headers, body.
So is every kind of read the front door answers (request_kinds.py), about a
chat, a session, a project and files of the copy.
A value that also differs between two askings of today's server (a clock, an
age) is not a difference. Then each timed endpoint is asked --n times of each
server in turn, by one client and by eight at once, over kept connections.

--replay takes a recorded session (the requests.jsonl of a tools/speed_gate.py
or tools/perf_po_chat.py run). Each different read in it is compared as above;
then the reads are asked again at the times they were asked, --speed times
faster, of today's server, the front door, the front door, today's server, and
every endpoint's times are printed.

Exit 1 when an answer differs. Never the live hub: ports 8765, 8797 and 8799
are refused, and perf_hub.py runs only on a snapshot's copy.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import queue
import re
import runpy
import subprocess
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import request_kinds  # noqa: E402

MERGE_CHECK = ["/api/platform", "/api/sessions?n=5", "/api/projects", "/api/attention", "/api/settings",
               "/api/usage", "/api/digest/status", "/api/rotation/status", "/", "/session", "/fileview"]
MORE = ["/api/health", "/api/changes", "/api/changes?since=0", "/api/changes?since=nonsense", "/api/version",
        "/api/config", "/api/live", "/api/ptys", "/api/sessions", "/api/nothing-here", "/nothing-here", "//api/health"]
TIMED = ["/api/health", "/api/changes", "/api/version", "/api/live", "/api/projects", "/api/attention",
         "/api/sessions", "/"]
# Of the connection, not of the answer; a length may be sent in chunks instead.
HOP = {"date", "connection", "keep-alive", "transfer-encoding", "content-length", "server"}
# Today's server is asked on a port of its own, and says so; the count of the
# process's threads is another at each request.
OWN = {("/api/config", "body.port"), ("/api/metrics", "body.threads")}


def serve(port: int, argv: list) -> None:
    """The hub: perf_hub.py, and today's server on the next port."""
    import front_door
    choose = front_door.choose

    def both(base, setting=False):
        cls = choose(base, setting)
        if cls is base:
            sys.exit("the front door did not start")
        hub = sys.modules[base.__module__]
        plain = base(("127.0.0.1", port + 1), hub.Handler)
        threading.Thread(target=plain.serve_forever, daemon=True).start()
        return cls

    front_door.choose = both
    sys.argv = ["perf_hub.py", *argv]
    runpy.run_path(str(ROOT / "tools" / "perf_hub.py"), run_name="__main__")


def ask(port: int, method: str, path: str, headers=None, body=None, conn=None):
    c = conn or http.client.HTTPConnection("127.0.0.1", port, timeout=300)      # a first read on a cold copy can take a minute
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    if conn is None:
        c.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, data


def flat(x, at="") -> dict:
    if isinstance(x, dict):
        return {k: v for n, y in x.items() for k, v in flat(y, f"{at}.{n}").items()} or {at: "{}"}
    if isinstance(x, list):
        return {k: v for i, y in enumerate(x) for k, v in flat(y, f"{at}[{i}]").items()} or {at: "[]"}
    return {at: x}


def parts(answer) -> dict:
    """An answer as named values, to say which of them differ."""
    status, headers, body = answer
    out = {"status": status, **{f"header {k}": v for k, v in headers.items() if k not in HOP}}
    if "header set-cookie" in out:      # the hub's cookies are named by the port: today's server has its own here
        out["header set-cookie"] = re.sub(r"^(ensemble_\w+_)\d+=", r"\1PORT=", out["header set-cookie"])
    try:
        return {**out, **{f"body{k}": v for k, v in flat(json.loads(body)).items()}}
    except ValueError:
        return {**out, "body": body}


def differs(a: dict, b: dict) -> set:
    none = object()
    return {k for k in a.keys() | b.keys() if a.get(k, none) != b.get(k, none)}


def compare(port: int, method: str, path: str, headers=None, body=None) -> dict:
    """Today's server, the front door, today's server; again a few times if a value moved."""
    left, moving = None, set()
    for _ in range(6):
        was, door, now = (parts(ask(p, method, path, headers, body)) for p in (port + 1, port, port + 1))
        moving |= differs(was, now)
        d = {k for k in differs(was, door) & differs(now, door) if (path, k) not in OWN}
        left = d if left is None else left & d
        if not left - moving:
            break
    return {"method": method, "path": path, "headers": headers or {}, "status": now["status"],
            "doorStatus": door["status"], "moving": len(moving), "different": sorted(left - moving)[:10]}


def pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))] * 1000, 2)


def measure(port: int, path: str, n: int, clients: int) -> dict:
    took = {"today": [], "door": []}

    def client(k: int) -> None:
        conns = {"today": http.client.HTTPConnection("127.0.0.1", port + 1, timeout=60),
                 "door": http.client.HTTPConnection("127.0.0.1", port, timeout=60)}
        for i in range(n // clients):
            for who in ("today", "door") if (i + k) % 2 else ("door", "today"):
                t = time.perf_counter()
                ask(0, "GET", path, {"Accept-Encoding": "gzip"}, conn=conns[who])
                took[who].append(time.perf_counter() - t)
        for c in conns.values():
            c.close()

    threads = [threading.Thread(target=client, args=(k,)) for k in range(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {"path": path, "clients": clients, "n": len(took["door"]),
            **{who: {"p50": pct(xs, .5), "p95": pct(xs, .95)} for who, xs in took.items()}}


def every_kind(port: int, home: Path, rooms: list) -> list:
    """(port: today's server's.) An ask or more of each kind the front door answers, about real things
    of the copy: (method, target, headers, body)."""
    def get(path):
        try:
            return json.loads(ask(port, "GET", path)[2])
        except ValueError:
            return {}

    def first(x, *keys):
        """The first of the named lists of an answer that has something in it."""
        for k in keys:
            if isinstance(x, dict) and x.get(k):
                return x[k]
        return x if isinstance(x, list) else []

    room = rooms[0]
    chat = get(f"/api/room?id={room}")
    chat = chat.get("room") or chat
    msgs = [m["id"] for m in chat.get("messages") or [] if m.get("id")] or ["none"]
    who = next((p["identity"] for p in chat.get("participants") or [] if p.get("kind") == "agent"), "claude")
    projects = first(get("/api/projects"), "projects")
    project = chat.get("projectId") or (projects[0]["id"] if projects else "none")
    sessions = [s.get("id") or s.get("sessionId") for s in first(get("/api/sessions?n=20"), "sessions", "items")]
    session = next((s for s in [p.get("sessionId") for p in chat.get("participants") or []] + sessions if s), "none")
    # A chat with threads (a PO's), a project whose folder has a history.
    po, po_project = next(((p["poRoomId"], p["id"]) for p in projects if p.get("poRoomId")), (room, project))
    entries = first(get(f"/api/room/channel?id={po}&n=20"), "items")
    mid = next((e["mid"] for e in reversed(entries) if e.get("mid")), msgs[0])
    documents = next((p["id"] for p in projects if "error" not in get(f"/api/history/status?project={p['id']}")), project)
    # What only the page may read: its cookie, and its origin for a POST.
    # A cookie is named by its server's port, so both servers' are sent.
    cookies = [ask(p, "GET", "/", {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})[1].get("set-cookie", "")
               for p in (port - 1, port)]
    page = {"Cookie": "; ".join(c.split(";")[0] for c in cookies), "Host": "127.0.0.1", "Origin": "http://127.0.0.1"}
    folder = str(chat.get("cwd") or home)
    if not Path(folder).is_dir():
        folder = next((d for p in projects for d in [p.get("path") or p.get("cwd") or ""] if d and Path(d).is_dir()),
                      str(ROOT))
    file = next((str(p) for p in sorted(Path(folder).iterdir()) if p.is_file()), folder + "/none")
    held = next((p for p in sorted((home / ".ensemble" / "attachments").glob("room-*/*")) if p.is_file()), None)
    revs = first(get(f"/api/history/log?project={documents}&limit=5"), "entries")
    rev = next((r["rev"] for r in revs), "HEAD")
    changed = next((f["path"] for r in revs for f in r.get("files") or []), "README.md")
    f, d = urllib.parse.quote(file, safe=""), urllib.parse.quote(folder, safe="")
    items = urllib.parse.quote(json.dumps({"ctx": [[room, folder]], "items": [[file, 0], ["README.md", 0]], "names": True}))
    paths = urllib.parse.quote(json.dumps({"paths": [file, folder]}))
    refs = urllib.parse.quote(json.dumps([["#1", project], [str(chat.get("no") or 2), project]]))
    # What each kind is asked with; a kind that is not here takes nothing.
    more = {
        "/static/*": ["hub-line.js", "none.js"], "/session": ["", f"?room={room}", f"?id={session}", "?task=%231"],
        "/api/session/*": [session, session + "?tail=20", session + "?stat=1", "none"],
        "/api/projects": ["", "?fields=po"], "/api/projects/documents": ["", f"?project={project}"],
        "/api/projects/po-candidates": [f"?project={project}"], "/api/projects/icon": [f"?id={project}"],
        "/api/projects/icon-gen": [f"?id={project}"], "/api/roadmap": ["", f"?project={project}"],
        "/api/inbox": ["", f"?projectId={project}"], "/api/find": ["?q=hub&seq=1&tag=compare"],
        "/api/search": ["", "?q=front%20door"],
        "/api/room": ["", f"?id={room}&n=30", f"?id={room}&lite=1", f"?id={room}&part=spec", "?id=room-none"],
        "/api/room/past": [f"?roomId={room}"], "/api/room/msg": [f"?room={room}&msg={msgs[-1]}"],
        "/api/room/attachment": ["", *([f"?room={held.parent.name}&name={urllib.parse.quote(held.name)}" + x
                                        for x in ("", "&info=1", "&download=1")] if held else [])],
        "/api/room/commands": [f"?roomId={room}&identity={who}"],
        "/api/room/thread/suggest": [f"?id={po}&mid={mid}"],
        "/api/room/channel": [f"?id={room}", f"?id={po}", f"?id={po}&n=20"],
        "/api/room/thread": [f"?id={po}&mid={mid}&n=20"], "/api/task/ref": ["", f"?ref=%231&project={project}"],
        "/api/task/refs": [f"?refs={refs}"], "/api/task/projects": [f"?room={room}"],
        "/api/point/ref": [f"?ref=P100&project={po_project}"], "/api/point/refs": [f"?ids=P1,P2&project={po_project}"],
        "/api/cost/*": [session, room], "/api/jira-links/*": [session], "/api/repos/*": [session],
        "/api/file": ["", f"?path={f}", "?path=/etc/hostname"], "/api/file-at/*": ["p" + urllib.parse.quote(file), "p/x"],
        "/api/file/version": [f"?path={f}"], "/api/file/owner": [f"?path={f}"], "/api/file/suggest": ["", f"?path={f}x"],
        "/api/files/check": ["", f"?q={items}"], "/api/files/names": ["", f"?q={paths}"], "/api/dir": [f"?path={d}"],
        "/api/ws/file": [f"?path={f}"], "/api/ws/files": [f"?root={d}"], "/api/ws/search": [f"?root={d}&q=hub&n=1&tag=c"],
        "/api/git/status": ["", f"?path={d}&branch=1"], "/api/git/diff": [f"?path={d}&branch=1"],
        "/api/git/log": [f"?path={d}&n=5"], "/api/git/roots": [f"?path={d}&depth=2"],
        "/api/checkpoints/diff": [f"?room={room}&n=1"], "/api/checkpoints/preview": [f"?room={room}&n=1"],
        "/api/history/log": ["", f"?project={documents}&limit=5"], "/api/history/status": [f"?project={documents}"],
        "/api/history/diff": [f"?project={documents}&rev={rev}&path={urllib.parse.quote(changed)}"],
        "/api/history/file": [f"?project={documents}&rev={rev}&path={urllib.parse.quote(changed)}"],
        "/api/slack/join-card": [f"?projectId={project}&req=none"], "/api/theme-colors": ["", f"?cwd={d}"],
        "/api/po/switch": [f"?projectId={project}"], "/api/database/differences": ["?of=inbox", "?of=chats"],
        "/api/file/download": ["", f"?path={f}", f"?path={f}&meta=1", "?path=/nope"],
        "/api/pty/stream": ["", "?id=none"], "/api/captures/video": ["", "?id=none"],
        "/api/captures/status": ["?id=none"], "/api/captures/transcript": ["?id=none"],
    }
    bodies = {
        "/api/links/check": {"text": f"see [a file]({file}) and #1", "roomId": room},
        "/api/notify/status": {"endpoint": "https://push.example/none"},
        "/api/agent/artifact-check": {"room": room, "identity": who, "ptyId": "none", "sessionId": session},
    }
    out = []
    for method, path, kind, _ in request_kinds.KINDS:
        # front_door_writes.py sends the writes; a live line has no end to wait for.
        if kind == request_kinds.WRITE or path == "/api/events":
            continue
        if method == "POST":
            out += [(method, path, None, json.dumps(bodies[path]).encode()), (method, path, None, b"not json")]
        else:
            out += [(method, path.rstrip("*") + x, None, None) for x in more.get(path, [""])]
    by_page = ("/api/projects/icon", "/api/slack/join-card", "/api/captures", "/api/notify/status")
    return out + [(m, t, page, b) for m, t, _, b in out if t.startswith(by_page)]


def recorded(path: Path) -> list:
    """(at, target) of each read in a recorded session."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        # perf_hub.py cuts a query at 300 characters: such a one cannot be asked again.
        if r["m"] == "GET" and request_kinds.find("GET", r["p"]) == request_kinds.READ and len(r["q"]) < 300:
            out.append((r["at"], r["p"] + ("?" + r["q"] if r["q"] else "")))
    return sorted(out)


def replay(port: int, reads: list, speed: float, clients: int = 12) -> list:
    """Ask them at their pace, over kept connections; (path, status, seconds) of each.
    A request's time runs from when it was due: one that waited for a
    connection counts its wait."""
    jobs: queue.Queue = queue.Queue()
    got = []

    def client() -> None:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=300)      # a first read on a cold copy can take a minute
        while (job := jobs.get()) is not None:
            due, target = job
            try:
                status = ask(0, "GET", target, {"Accept-Encoding": "gzip"}, conn=conn)[0]
            except (OSError, http.client.HTTPException) as e:
                conn.close()        # the next request opens it again
                status = type(e).__name__
            got.append((target.split("?")[0], status, time.perf_counter() - due))
        conn.close()

    threads = [threading.Thread(target=client) for _ in range(clients)]
    for t in threads:
        t.start()
    began, first = time.perf_counter(), reads[0][0]
    for at, target in reads:
        due = began + (at - first) / speed
        time.sleep(max(0, due - time.perf_counter()))
        jobs.put((due, target))
    for _ in threads:
        jobs.put(None)
    for t in threads:
        t.join()
    return got


def replayed(port: int, reads: list, speed: float) -> list:
    """Each endpoint's times and statuses, from two passes on each server."""
    by: dict = {}
    for who, p in (("today", port + 1), ("door", port), ("door", port), ("today", port + 1)):
        for path, status, took in replay(p, reads, speed):
            for name in (path, "all"):
                r = by.setdefault(name, {"today": [], "door": [], "statuses": {"today": {}, "door": {}}})
                r[who].append(took)
                n = r["statuses"][who]
                n[str(status)] = n.get(str(status), 0) + 1
    return [{"path": name, "n": len(r["door"]), "statuses": r["statuses"],
             **{who: {"p50": pct(r[who], .5), "p95": pct(r[who], .95)} for who in ("today", "door")}}
            for name, r in sorted(by.items(), key=lambda kv: -len(kv[1]["door"]))]


def main() -> int:
    import perf_po_chat
    import perf_snapshot
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", default=str(perf_snapshot.default_dest()))
    ap.add_argument("--port", type=int, default=8795)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--out", default="")
    ap.add_argument("--time-only", default="", metavar="PATH,PATH", help="time these, compare nothing")
    ap.add_argument("--replay", default="", metavar="FILE", help="a recorded session's requests.jsonl")
    ap.add_argument("--speed", type=float, default=10)
    a = ap.parse_args()
    reads = recorded(Path(a.replay)) if a.replay else []
    if {a.port, a.port + 1} & {8765, 8797, 8799, 8443}:
        sys.exit(f"port {a.port} or {a.port + 1} is the live hub's or a check's")
    if not (perf_po_chat._free(a.port) and perf_po_chat._free(a.port + 1)):
        sys.exit(f"port {a.port} or {a.port + 1} is taken")
    run = Path.home() / "e265run" / time.strftime("door-%Y%m%d-%H%M%S")
    run.mkdir(parents=True)
    home = perf_po_chat._run_home(Path(a.snapshot), run)
    log = run / "hub.log"
    with open(log, "w", encoding="utf-8") as f:
        hub = subprocess.Popen([sys.executable, __file__, "--serve", str(a.port), "--home", str(home),
                                "--port", str(a.port), "--out", str(run)], stdout=f, stderr=subprocess.STDOUT,
                               cwd=str(ROOT), env={**os.environ, "ENSEMBLE_FRONT_DOOR": "1"})
    try:
        end = time.time() + 300
        while "perf_hub: ready" not in log.read_text(encoding="utf-8", errors="replace"):
            if hub.poll() is not None or time.time() > end:
                sys.exit(f"the hub did not come up, see {log}")
            time.sleep(0.5)
        cfg = json.loads(ask(a.port, "GET", "/api/config")[2])
        if Path(cfg["stateDir"]).resolve() != (home / ".ensemble").resolve():
            sys.exit(f"the hub runs on {cfg['stateDir']}, not the copy")
        rooms = sorted((home / ".ensemble" / "rooms").glob("room-*.json"), key=lambda p: -p.stat().st_size)
        asks = [("GET", p, None, None) for p in MERGE_CHECK + MORE + [f"/api/room?id={r.stem}" for r in rooms[:2]]]
        asks += [("GET", p, {"Accept-Encoding": "gzip"}, None) for p in ("/", "/session", "/api/sessions")]
        for p in ("/", "/session", "/api/projects"):
            tag = ask(a.port + 1, "GET", p)[1].get("etag")
            if tag:
                asks.append(("GET", p, {"If-None-Match": tag}, None))
        asks += [("HEAD", p, None, None) for p in ("/", "/api/health", "/api/projects")]
        asks += [("POST", "/api/update", None, b""),
                 ("POST", "/api/update", {"Origin": "http://elsewhere.example"}, b"{}"),
                 ("GET", "/api/projects", {"Host": "elsewhere.example"}, None),
                 ("GET", "/api/projects", {"X-Forwarded-For": "100.64.0.9"}, None),
                 ("OPTIONS", "/api/projects", None, None), ("DELETE", "/api/nothing-here", None, None)]
        seen = {x[1] for x in asks}
        asks += [x for x in every_kind(a.port + 1, home, [r.stem for r in rooms]) if x[1] not in seen or x[0] == "POST" or x[2]]
        seen = {x[1] for x in asks}
        asks += [("GET", t, None, None) for t in dict.fromkeys(t for _, t in reads) if t not in seen]
        with ThreadPoolExecutor(4) as pool:
            same = [] if a.time_only else list(pool.map(lambda x: compare(a.port, *x), asks))
        for r in same:
            print(f"  {r['method']:<8}{r['path'][:90]:<60}{r['status']:>4} {r['doorStatus']:>4}  "
                  + ("DIFFERS: " + ", ".join(r["different"]) if r["different"] else "same")
                  + (f" ({r['moving']} values move by themselves)" if r["moving"] else ""), flush=True)
        times = [measure(a.port, p, a.n, c) for c in (1, 8)
                 for p in (a.time_only.split(",") if a.time_only else TIMED)]
        print(f"\n{'endpoint':<20}{'clients':>8}{'n':>6}{'today p50':>11}{'door p50':>10}{'today p95':>11}{'door p95':>10}")
        for r in times:
            print(f"{r['path']:<20}{r['clients']:>8}{r['n']:>6}{r['today']['p50']:>11}{r['door']['p50']:>10}"
                  f"{r['today']['p95']:>11}{r['door']['p95']:>10}")
        again = replayed(a.port, reads, a.speed) if reads else []
        if again:
            print(f"\n{'replayed':<44}{'n':>6}{'today p50':>11}{'door p50':>10}{'today p95':>11}{'door p95':>10}")
        for r in again:
            odd = r["statuses"]["today"] != r["statuses"]["door"]
            print(f"{r['path']:<44}{r['n']:>6}{r['today']['p50']:>11}{r['door']['p50']:>10}"
                  f"{r['today']['p95']:>11}{r['door']['p95']:>10}" + (f"  STATUSES {r['statuses']}" if odd else ""))
    finally:
        hub.terminate()
        try:
            hub.wait(10)
        except subprocess.TimeoutExpired:
            hub.kill()
        perf_po_chat._unlink_home(home)
    bad = [r for r in same if r["different"]]
    print(f"\n{len(same)} asked, {len(bad)} different; log {log}")
    if a.out:
        Path(a.out).write_text(json.dumps({"same": same, "times": times, "replayed": again}, indent=1), encoding="utf-8")
    ok = {(r["method"], r["path"].split("?")[0]) for r in same if r["status"] < 400}
    ok |= {(m, p) for m, p, _, _ in request_kinds.KINDS if p.endswith("*") and any(x[1].startswith(p[:-1]) for x in ok)}
    if same:
        print("answered only with an error: " + (", ".join(
            f"{m} {p}" for m, p, k, _ in request_kinds.KINDS if k != request_kinds.WRITE and p != "/api/events" and (m, p) not in ok) or "none"))
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(int(sys.argv[2]), sys.argv[3:])
    else:
        sys.exit(main())

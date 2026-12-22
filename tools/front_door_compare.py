"""The front door against today's server: the same answers, and how long each takes (ED-500).

    PYTHON tools/front_door_compare.py [--snapshot ~/e265] [--port 8795] [--n 300] [--out FILE.json]
                                        [--time-only PATH,PATH]

PYTHON has the front door's packages (requirements-front-door.txt). One hub
runs on a copy of the snapshot (tools/perf_hub.py) with the front door on
--port, and today's server alone on --port + 1: the same process and the same
state, so whatever differs is the front door's doing. Every page and endpoint
of the merge check, and the ones that behave specially (revalidation, HEAD,
404, a refused POST), are asked of both and compared: status, headers, body.
A value that also differs between two askings of today's server (a clock, an
age) is not a difference. Then each timed endpoint is asked --n times of each
server in turn, by one client and by eight at once, over kept connections.

Exit 1 when an answer differs. Never the live hub: ports 8765, 8797 and 8799
are refused, and perf_hub.py runs only on a snapshot's copy.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import runpy
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

MERGE_CHECK = ["/api/platform", "/api/sessions?n=5", "/api/projects", "/api/attention", "/api/settings",
               "/api/usage", "/api/digest/status", "/api/rotation/status", "/", "/session", "/fileview"]
MORE = ["/api/health", "/api/changes", "/api/changes?since=0", "/api/changes?since=nonsense", "/api/version",
        "/api/config", "/api/live", "/api/ptys", "/api/sessions", "/api/nothing-here", "/nothing-here", "//api/health"]
TIMED = ["/api/health", "/api/changes", "/api/version", "/api/live", "/api/projects", "/api/attention",
         "/api/sessions", "/"]
# Of the connection, not of the answer; a length may be sent in chunks instead.
HOP = {"date", "connection", "keep-alive", "transfer-encoding", "content-length", "server"}
# Today's server is asked on a port of its own, and says so.
OWN = {("/api/config", "body.port")}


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
    c = conn or http.client.HTTPConnection("127.0.0.1", port, timeout=60)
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


def main() -> int:
    import perf_po_chat
    import perf_snapshot
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", default=str(perf_snapshot.default_dest()))
    ap.add_argument("--port", type=int, default=8795)
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--out", default="")
    ap.add_argument("--time-only", default="", metavar="PATH,PATH", help="time these, compare nothing")
    a = ap.parse_args()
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
        rooms = sorted((home / ".ensemble" / "rooms").glob("room-*.json"), key=lambda p: -p.stat().st_size)[:2]
        asks = [("GET", p, None, None) for p in MERGE_CHECK + MORE + [f"/api/room?id={r.stem}" for r in rooms]]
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
        same = [] if a.time_only else [compare(a.port, *x) for x in asks]
        for r in same:
            print(f"  {r['method']:<8}{r['path']:<40}{r['status']:>4} {r['doorStatus']:>4}  "
                  + ("DIFFERS: " + ", ".join(r["different"]) if r["different"] else "same")
                  + (f" ({r['moving']} values move by themselves)" if r["moving"] else ""), flush=True)
        times = [measure(a.port, p, a.n, c) for c in (1, 8)
                 for p in (a.time_only.split(",") if a.time_only else TIMED)]
        print(f"\n{'endpoint':<20}{'clients':>8}{'n':>6}{'today p50':>11}{'door p50':>10}{'today p95':>11}{'door p95':>10}")
        for r in times:
            print(f"{r['path']:<20}{r['clients']:>8}{r['n']:>6}{r['today']['p50']:>11}{r['door']['p50']:>10}"
                  f"{r['today']['p95']:>11}{r['door']['p95']:>10}")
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
        Path(a.out).write_text(json.dumps({"same": same, "times": times}, indent=1), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--serve"]:
        serve(int(sys.argv[2]), sys.argv[3:])
    else:
        sys.exit(main())

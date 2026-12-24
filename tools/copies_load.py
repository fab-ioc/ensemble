"""One hub against 2 and 4 copies of it, on a copy of the state (#505).

    PYTHON tools/copies_load.py [--copies today,1,2,4] [--snapshot ~/e265] [--port 8796]
                                [--secs 60] [--tabs 20] [--out DIR]

PYTHON has the front door's packages. For each number of copies ("today": the
hub without the front door) a fresh hub runs on a copy of the snapshot
(tools/perf_hub.py), and in turn:

- one and eight clients ask for the session list and for the change counter;
- for --secs, --tabs open tabs (each a live line and what its page reads again; half boards, half chats),
  one of them searching every transcript without a pause: how long the answers
  take, how busy the processes and the machine's cores are;
- memory: what the hub's processes use (Pss: a page two of them share counts once);
- with 2 or more: one copy is killed under that load: which requests were cut
  off, how long the live lines were down, when all copies run again.

Prints a table, writes DIR/result.json. Never the live hub.
"""
from __future__ import annotations

import argparse
import gzip
import http.client
import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import perf_po_chat  # noqa: E402
import perf_snapshot  # noqa: E402

# What an open page asks for while its live line is away (its busiest time): a
# list is asked for with the number of the answer before ("since"), a chat with
# the place it was read to. Half of the tabs are boards, half chats.
BOARD = (("/api/sessions?n=300", 2.5), ("/api/projects", 5.0), ("/api/attention", 5.0), ("/api/inbox", 10.0),
         ("/api/health", 5.0))
CHAT = (("/api/room?id={room}&n=50", 2.0), ("/api/health", 5.0))
SEARCH = ("/api/search?q=" + w for w in __import__("itertools").cycle(("database", "restart", "scheduler", "reviewer")))


def pct(v, p):
    v = sorted(v)
    return round(v[min(len(v) - 1, int(p * len(v)))], 1) if v else None


def brief(v) -> dict:
    return {"n": len(v), "p50": pct(v, .5), "p95": pct(v, .95), "max": pct(v, 1)}


class Client:
    """One connection, kept open and opened again when it was cut."""

    def __init__(self, port: int):
        self.port, self.conn = port, None

    def get(self, path: str) -> tuple[float, bytes]:
        t = time.perf_counter()
        if self.conn is None:
            self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            self.conn.request("GET", path, headers={"Accept-Encoding": "gzip"})
            r = self.conn.getresponse()
            body = r.read()
            ms = (time.perf_counter() - t) * 1000
            if r.getheader("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
        except (OSError, http.client.HTTPException):
            self.conn.close()
            self.conn = None
            raise
        if r.status != 200:
            raise ValueError(f"{path}: {r.status}")
        return ms, body


def together(port: int, path: str, clients: int, n: int) -> dict:
    """``n`` askings by ``clients`` at once, each on a connection of its own."""
    took, lock, gate = [], threading.Lock(), threading.Barrier(clients)

    def one():
        c = Client(port)
        c.get("/api/changes")           # connected, before the clock starts
        gate.wait()
        for _ in range(n // clients):
            ms, _ = c.get(path)
            with lock:
                took.append(ms)
        c.conn.close()
    ts = [threading.Thread(target=one) for _ in range(clients)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return brief(took)


def tree(pid: int) -> dict[int, str]:
    """The hub's processes: the pid and all below it, with their command lines."""
    kids: dict[int, list[int]] = {}
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                kids.setdefault(int((d / "stat").read_text().rsplit(")", 1)[1].split()[1]), []).append(int(d.name))
            except (OSError, IndexError, ValueError):
                pass
    out, todo = {}, [pid]
    while todo:
        p = todo.pop()
        try:
            out[p] = Path(f"/proc/{p}/cmdline").read_text().replace("\0", " ").strip()
        except OSError:
            continue
        todo += kids.get(p, [])
    return out


def cpu(pid: int) -> float:
    """Seconds of processor time so far."""
    try:
        f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return 0.0


def pss_mb(pid: int) -> float:
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"):
                return int(line.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    return 0.0


def cores() -> list[tuple[int, int]]:
    """(busy, all) ticks of each core of the machine."""
    out = []
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("cpu") and line[3].isdigit():
            v = [int(x) for x in line.split()[1:9]]
            out.append((sum(v) - v[3] - v[4], sum(v)))
    return out


class Load:
    """--tabs open tabs and the search, until stop()."""

    def __init__(self, port: int, tabs: int, rooms: list[str]):
        self.port, self.done, self.lock = port, threading.Event(), threading.Lock()
        self.open: dict[int, tuple] = {}        # asked and not answered yet: thread -> (when, path)
        self.took: dict[str, list] = {}         # path -> (when it began, ms)
        self.cut: list = []                     # (when, path, error)
        self.lines: list = []                   # (when a live line ended, when it was back)
        rnd = random.Random(505)
        self.threads = [threading.Thread(target=self._search, daemon=True)]
        for i in range(tabs):
            self.threads.append(threading.Thread(target=self._line, daemon=True))
            for path, every in CHAT if i % 2 else BOARD:
                self.threads.append(threading.Thread(target=self._reads, daemon=True, args=(
                    path.format(room=rooms[i % len(rooms)]), every, rnd.random() * every)))
        for t in self.threads:
            t.start()

    def _ask(self, c: Client, path: str) -> bytes:
        at, me = time.monotonic(), threading.get_ident()
        with self.lock:
            self.open[me] = (at, path.split("?")[0])
        try:
            ms, body = c.get(path)
        except Exception as e:      # noqa: BLE001 - counted
            with self.lock:
                self.open.pop(me, None)
                self.cut.append((at, path.split("?")[0], f"{type(e).__name__}: {e}"[:120]))
            self.done.wait(0.2)
            return b""
        with self.lock:
            self.open.pop(me, None)
            self.took.setdefault(path.split("?")[0], []).append((at, ms))
        return body

    def _reads(self, path: str, every: float, first: float) -> None:
        c = Client(self.port)
        self.done.wait(first)
        since = ("&" if "?" in path else "?") + "since=" if "/api/sessions" in path or "/api/projects" in path else ""
        went = since or ("&lite=1" if "/api/room?" in path else "")
        while not self.done.is_set():
            t = time.monotonic()
            body = self._ask(c, path + went)
            if body and "/api/room?" in path:
                got = json.loads(body)
                if got.get("revision"):
                    went = f"&cursor={got['revision']}&statusSig={got.get('statusSig') or ''}"
                elif got.get("refetch"):
                    went = ""
            elif body and since:
                went = since + str(json.loads(body)["rev"])
            self.done.wait(max(0.0, every - (time.monotonic() - t)))

    def _search(self) -> None:
        c = Client(self.port)
        while not self.done.is_set():
            self._ask(c, next(SEARCH))

    def _line(self) -> None:
        ended, rev = 0.0, ""
        while not self.done.is_set():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
            try:
                conn.request("GET", f"/api/events{'?since=' + str(rev) if rev != '' else ''}")
                r = conn.getresponse()
                while not self.done.is_set() and (raw := r.fp.readline()):
                    if raw.startswith(b"data:"):
                        said = json.loads(raw[5:])
                        rev = said["rev"]
                        if ended:
                            with self.lock:
                                self.lines.append((ended, time.monotonic(), bool(said["reset"])))
                            ended = 0.0
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            ended = ended or time.monotonic()
            self.done.wait(0.1)

    def stop(self) -> None:
        self.done.set()

    def since(self, at: float) -> dict:
        with self.lock:
            got = {p: [ms for t, ms in v if t >= at] for p, v in self.took.items()}
            late = [(time.monotonic() - t) * 1000 for t, p in self.open.values() if p != "/api/search"]
        everything = [ms for p, v in got.items() if p != "/api/search" for ms in v]
        return {**{p: brief(v) for p, v in sorted(got.items()) if v}, "all but the search": brief(everything),
                "not answered yet, over 1 s": sum(1 for ms in late if ms > 1000)}


def one(name: str, a, out: Path) -> dict:
    n = 0 if name == "today" else int(name)
    run = out / f"copies-{name}"
    run.mkdir()
    home = perf_po_chat._run_home(Path(a.snapshot), run)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ENSEMBLE_")}
    env.update(ENSEMBLE_FRONT_DOOR="1" if n else "0", ENSEMBLE_COPIES=str(max(1, n)))
    log = run / "hub.log"
    with open(log, "w", encoding="utf-8") as f:
        hub = subprocess.Popen([sys.executable, str(ROOT / "tools" / "perf_hub.py"), "--home", str(home),
                                "--port", str(a.port), "--out", str(run)],
                               stdout=f, stderr=subprocess.STDOUT, cwd=str(ROOT), env=env)
    load = None
    try:
        began = time.monotonic()
        while "perf_hub: ready" not in log.read_text(encoding="utf-8", errors="replace"):
            if hub.poll() is not None or time.monotonic() - began > 300:
                raise SystemExit(f"the hub is not up: {log}")
            time.sleep(0.2)
        res: dict = {"copies": name, "upS": round(time.monotonic() - began, 1)}
        c = Client(a.port)
        config = json.loads(c.get("/api/config")[1])
        if Path(config["stateDir"]).resolve() != (home / ".ensemble").resolve():
            raise SystemExit("not the hub of this run")
        health = json.loads(c.get("/api/health")[1])
        if bool(n > 1) != ("copies" in health):
            raise SystemExit(f"asked for {name}, got {health.get('hubCopies')}")
        rooms = [r["id"] for r in json.loads(Client(a.port).get("/api/rooms")[1])][:a.tabs] or ["none"]
        time.sleep(10)                                      # the first lists are read
        for path, asked in (("/api/sessions", 160), ("/api/changes", 1600)):
            for clients in (1, 8):
                together(a.port, path, clients, clients * 4)        # each copy has it ready
                res[f"{path} x{clients}"] = together(a.port, path, clients, asked if clients > 1 else asked // 4)
        load = Load(a.port, a.tabs, rooms)
        time.sleep(8)
        at, procs, all0 = time.monotonic(), tree(hub.pid), cores()
        cpu0 = {p: cpu(p) for p in procs}
        time.sleep(a.secs)
        took = time.monotonic() - at
        res["load"] = load.since(at)
        res["loadCut"] = len(load.cut)
        used = {p: round((cpu(p) - cpu0[p]) / took * 100) for p in procs}
        res["cpuPct"] = {"total": sum(used.values()), "each": sorted(used.values(), reverse=True)}
        busy = [round(100 * (b1 - b0) / max(1, t1 - t0)) for (b0, t0), (b1, t1) in zip(all0, cores())]
        res["coresOver20Pct"] = sum(1 for b in busy if b >= 20)
        res["busiestCores"] = sorted(busy, reverse=True)[:8]
        mem = {p: pss_mb(p) for p in tree(hub.pid)}
        res["memoryMb"] = {"total": round(sum(mem.values())), "each": sorted((round(m) for m in mem.values()), reverse=True)}
        if n > 1:
            pids = health["copies"]["pids"]
            cut0, lines0, killed = len(load.cut), len(load.lines), time.monotonic()
            os.kill(pids[-1], signal.SIGKILL)
            w, back = Client(a.port), None
            while back is None and time.monotonic() - killed < 90:
                try:
                    now = json.loads(w.get("/api/health")[1])["copies"]["pids"]
                    if len(now) == n and pids[-1] not in now:
                        back = round(time.monotonic() - killed, 1)
                except (OSError, http.client.HTTPException, KeyError, ValueError):
                    pass
                time.sleep(0.1)
            time.sleep(3)
            again = [(b - e) * 1000 for e, b, _ in load.lines[lines0:]]
            res["kill"] = {"requestsCut": len(load.cut) - cut0, "allCopiesAgainS": back,
                           "liveLinesCut": len(again), "liveLineDownMs": brief(again),
                           "liveLinesTold everything again": sum(r for _, _, r in load.lines[lines0:]),
                           "answers meanwhile": load.since(killed)["all but the search"],
                           "errors": sorted({e for _, _, e in load.cut[cut0:]})[:5]}
        text = log.read_text(encoding="utf-8", errors="replace")
        res["tracebacks"] = text.count("Traceback")
        return res
    finally:
        if load:
            load.stop()
        hub.terminate()
        try:
            hub.wait(20)
        except subprocess.TimeoutExpired:
            hub.kill()
            hub.wait()
        perf_po_chat._unlink_home(home)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--copies", default="today,1,2,4")
    ap.add_argument("--snapshot", default=str(perf_snapshot.default_dest()))
    ap.add_argument("--port", type=int, default=8796)
    ap.add_argument("--secs", type=float, default=60)
    ap.add_argument("--tabs", type=int, default=20)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.port in (8765, 8797, 8799, 8443) or not perf_po_chat._free(a.port):
        sys.exit(f"port {a.port} is taken, or the live hub's")
    out = Path(a.out or Path.home() / "e265run" / time.strftime("copies-%Y%m%d-%H%M%S"))
    out.mkdir(parents=True)
    done = []
    for name in a.copies.split(","):
        done.append(one(name, a, out))
        print(json.dumps(done[-1], indent=1), flush=True)
        (out / "result.json").write_text(json.dumps(done, indent=1), encoding="utf-8")
    print(f"(in {out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

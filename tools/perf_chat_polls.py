"""Open chats' polls while their POs work (#484): fails when they get slow.

    python3 tools/perf_chat_polls.py
    python3 tools/perf_chat_polls.py --po room-3f303104,room-8d56cd21 --task room-6d80425b --secs 120

What it does, in one command:

1. a copy of the live state (tools/perf_snapshot.py; made once at ~/e265,
   ``--fresh`` makes it again), and for this run a working copy of its
   ``.ensemble`` (tools/perf_po_chat._run_home: the transcripts linked, read
   only); the live hub and ~/.ensemble are never touched;
2. a hub on that copy on a spare port (tools/perf_hub.py), every PO chat in
   ``--po`` at work: every ``--active`` seconds its PO's session gains a turn
   and the chat a message (the case of #484: a 15,000-message chat open while
   its PO worked, its polls 16-56 s);
3. the polls of the tabs a person keeps open, ``--tabs`` of each: each PO
   chat's ``/api/room`` (by cursor) and ``/api/room/channel`` every 2 s, the
   task chat's ``/api/room`` every 2 s, the board's ``/api/sessions`` (2.5 s),
   ``/api/attention`` (5 s), ``/api/inbox`` (10 s), ``/api/projects`` (60 s);
4. after ``--warm`` seconds (the hub's first reads), ``--secs`` seconds
   measured: p50 / p95 / max per endpoint, the hub's CPU, its slow requests.
   Exit 1 when a p95 is over its budget (BUDGETS), with the table; the
   numbers are in OUT/result.json, with the hub's resident memory.

A manual replay on this machine, not run in CI: the budgets leave 15-30 %
over what the fix measured here, and runs vary. On a failure run it once
more; it is a regression when both runs are over.

Port 8799 is never used (the PO's merge-proof port), nor the live hub's 8765.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import perf_po_chat  # noqa: E402
import perf_snapshot  # noqa: E402

# p95 in ms of each poll, measured under the load above (#484): the fix
# measured /api/room at 290-372 and /api/room/channel at 65-155; main
# before it at 2195-2866 and 453-552.
BUDGETS = {"/api/room": 500, "/api/room/channel": 300}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", default=str(perf_snapshot.default_dest()))
    ap.add_argument("--fresh", action="store_true", help="copy the live state again first")
    ap.add_argument("--po", default="room-3f303104,room-8d56cd21", help="PO chats open, at work")
    ap.add_argument("--task", default="room-6d80425b", help="a task chat open")
    ap.add_argument("--active", type=float, default=4.0, help="seconds between a PO's turns (0: idle)")
    ap.add_argument("--tabs", type=int, default=2, help="copies of each tab")
    ap.add_argument("--secs", type=int, default=120)
    ap.add_argument("--warm", type=int, default=40)
    ap.add_argument("--port", type=int, default=8797)
    ap.add_argument("--out", default="")
    ap.add_argument("--keep", action="store_true", help="keep the run's state copy")
    a = ap.parse_args()
    if a.port in (8765, 8799):
        sys.exit(f"port {a.port} is the live hub's or the merge proof's")
    if not perf_po_chat._free(a.port):
        sys.exit(f"port {a.port} is taken")
    snap = Path(a.snapshot)
    if a.fresh or not (snap / ".snapshot").exists():
        perf_snapshot.snapshot(snap)
    out = Path(a.out or (Path.home() / "e265run" / ("polls-" + time.strftime("%Y%m%d-%H%M%S"))))
    out.mkdir(parents=True, exist_ok=True)
    home = perf_po_chat._run_home(snap, out)
    pos = [p for p in a.po.split(",") if p]
    log = open(out / "hub.log", "w", encoding="utf-8")
    hub = subprocess.Popen([sys.executable, str(ROOT / "tools" / "perf_hub.py"), "--home", str(home),
                            "--port", str(a.port), "--out", str(out), "--live", ",".join(pos),
                            "--active", str(a.active)],
                           stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT))
    base = f"http://127.0.0.1:{a.port}"
    try:
        t0 = time.time()
        while time.time() - t0 < 300:
            if hub.poll() is not None:
                sys.exit(f"the hub stopped, see {out / 'hub.log'}")
            if "perf_hub: ready" in (out / "hub.log").read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(0.5)
        else:
            sys.exit("the hub was not ready in 5 minutes")
        cfg = json.loads(urllib.request.urlopen(base + "/api/config", timeout=60).read())
        if Path(cfg["stateDir"]).resolve() != (home / ".ensemble").resolve():
            sys.exit(f"the hub runs on {cfg['stateDir']}, not the copy")
        for rid in pos + [a.task]:
            try:
                urllib.request.urlopen(f"{base}/api/room?id={rid}&n=1&lite=1", timeout=120).read()
            except Exception as e:      # noqa: BLE001
                sys.exit(f"{rid}: not in the copy ({e}); name others with --po / --task")
        print(f"hub up in {time.time() - t0:.0f} s, measuring {a.secs} s after {a.warm} s", flush=True)
        res = _load(base, hub.pid, pos, a)
    finally:
        hub.terminate()
        try:
            hub.wait(10)
        except subprocess.TimeoutExpired:
            hub.kill()
        log.close()
        if not a.keep:
            perf_po_chat._unlink_home(home)
    over = [f"{k} p95 {v['p95']} ms > {BUDGETS[k.split(' ', 1)[1]]} ms"
            for k, v in res["endpoints"].items() if k.split(" ", 1)[1] in BUDGETS
            and v["p95"] > BUDGETS[k.split(" ", 1)[1]]]
    res["over"] = over
    (out / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(f"{'endpoint':<26}{'n':>6}{'p50':>8}{'p95':>8}{'max':>8}")
    for k, v in res["endpoints"].items():
        print(f"{k:<26}{v['n']:>6}{v['p50']:>8}{v['p95']:>8}{v['max']:>8}")
    print("cpu:", res["cpu"])
    print("slow:", res["slow"])
    for line in over:
        print("OVER BUDGET:", line)
    return 1 if over else 0


def _load(base: str, pid: int, pos: list[str], a) -> dict:
    rec: list[tuple[str, float]] = []
    stop = threading.Event()
    measure_from = [float("inf")]

    def get(key: str, path: str) -> bytes:
        s = time.time()
        body = b""
        try:
            with urllib.request.urlopen(base + path, timeout=120) as r:
                body = r.read()
        except Exception:       # noqa: BLE001 — timed all the same
            pass
        if s >= measure_from[0]:
            rec.append((key, (time.time() - s) * 1000))
        return body

    def room_tab(room: str, key: str, threaded: bool) -> None:
        rev = sig = None
        first, nxt = True, time.time()
        while not stop.is_set():
            url = f"/api/room?id={room}&n=60"
            if rev:
                url += f"&cursor={rev}&statusSig={sig or ''}"
            elif first:
                url += "&lite=1"
            try:
                j = json.loads(get(key + " /api/room", url) or b"{}")
                if j.get("refetch"):
                    rev = None
                elif j.get("revision"):
                    rev, sig = j["revision"], j.get("statusSig", sig)
            except ValueError:
                pass
            first = False
            if threaded:
                get(key + " /api/room/channel", f"/api/room/channel?id={room}")
            nxt += 2.0
            stop.wait(max(0.0, nxt - time.time()))

    def every(key: str, path: str, period: float) -> None:
        nxt = time.time()
        while not stop.is_set():
            get(key, path)
            nxt += period
            stop.wait(max(0.0, nxt - time.time()))

    ths = []
    for _ in range(a.tabs):
        ths += [threading.Thread(target=room_tab, args=(po, f"po{j}", True), daemon=True) for j, po in enumerate(pos)]
        ths += [threading.Thread(target=room_tab, args=(a.task, "task", False), daemon=True),
                threading.Thread(target=every, args=("board /api/sessions", "/api/sessions?n=300", 2.5), daemon=True),
                threading.Thread(target=every, args=("board /api/attention", "/api/attention", 5), daemon=True),
                threading.Thread(target=every, args=("board /api/inbox", "/api/inbox", 10), daemon=True),
                threading.Thread(target=every, args=("chat /api/projects", "/api/projects?fields=po", 60),
                                 daemon=True)]
    measure_from[0] = time.time() + a.warm
    for t in ths:
        t.start()
        time.sleep(0.13)
    time.sleep(max(0.0, measure_from[0] - time.time()))
    c0, w0 = _cpu(pid), time.time()
    time.sleep(a.secs)
    c1, w1 = _cpu(pid), time.time()
    rss = _rss_mb(pid)
    stop.set()
    try:
        slow = json.loads(urllib.request.urlopen(base + "/api/health", timeout=120).read()).get("slow")
    except Exception as e:      # noqa: BLE001
        slow = f"not read: {e}"
    by: dict[str, list[float]] = {}
    for k, ms in rec:
        by.setdefault(k, []).append(ms)

    def pct(v: list[float], p: float) -> float:
        v = sorted(v)
        return v[min(len(v) - 1, int(p * len(v)))]
    cpu = None
    if c0 and c1:
        hz = os.sysconf("SC_CLK_TCK")
        cpu = {"process_pct": round((c1 - c0) / hz / (w1 - w0) * 100), "rss_mb": rss}
    return {"endpoints": {k: {"n": len(v), "p50": round(statistics.median(v)), "p95": round(pct(v, .95)),
                              "max": round(max(v))} for k, v in sorted(by.items())},
            "cpu": cpu, "slow": slow,
            "load": {"po": pos, "task": a.task, "active": a.active, "tabs": a.tabs, "secs": a.secs}}


def _cpu(pid: int) -> int | None:
    """The hub's CPU ticks so far (Linux), None elsewhere."""
    try:
        f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(f[11]) + int(f[12])
    except (OSError, IndexError, ValueError):
        return None


def _rss_mb(pid: int) -> int | None:
    """The hub's resident memory in MB at the end (Linux), None elsewhere:
    the #484 memos are kept per message text, so a leak shows here."""
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024)
    except (OSError, IndexError, ValueError):
        pass
    return None


if __name__ == "__main__":
    sys.exit(main())

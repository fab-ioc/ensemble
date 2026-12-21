"""An hour of a CEO's open tabs on a copy of the live hub (#485).

    py tools/perf_hour.py [--repo CHECKOUT] [--secs 3600] [--port 8796] [--out DIR]

What tools/perf_chat_polls.py does for two minutes, for an hour, and with
what makes a hub grow: the board tabs (sessions 2.5 s, attention 5 s, inbox
10 s, config 30 s, projects 60 s), PO chats open and at work, and chat tabs
that move among the biggest rooms every few minutes, as a person reading
one chat after another does. A poll gives up after 8 s, as a page does, so
a slow answer leaves a request the hub may still be working on.

Every --memory-every s it reads the hub's resident memory and threads
(/proc) and its module-level caches (/__replay/memory, tools/perf_hub.py),
so growth shows over the hour, not only at its end.

--repo names the checkout that serves: main's (`git archive` into a folder)
for the before run, this one (the default) for the after run. Both can run
at once on two ports, each on its own snapshot (tools/perf_snapshot.py), so
one run's PO turns never show in the other's.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import perf_chat_polls  # noqa: E402
import perf_po_chat  # noqa: E402
import perf_snapshot  # noqa: E402

TIMEOUT = 8.0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", default=str(Path.home() / "e485"))
    ap.add_argument("--repo", default="", help="the checkout that serves (default: this one)")
    ap.add_argument("--po", default="room-3f303104,room-8d56cd21", help="PO chats open, at work")
    ap.add_argument("--active", type=float, default=4.0, help="seconds between a PO's turns (0: idle)")
    ap.add_argument("--rooms", type=int, default=40, help="the chat tabs move among the N biggest rooms")
    ap.add_argument("--switch", type=float, default=180, help="seconds a chat tab stays on a room")
    ap.add_argument("--chat-tabs", type=int, default=3, help="tabs that move among the rooms")
    ap.add_argument("--board-tabs", type=int, default=2)
    ap.add_argument("--secs", type=int, default=3600)
    ap.add_argument("--warm", type=int, default=40)
    ap.add_argument("--memory-every", type=int, default=600)
    ap.add_argument("--walk", choices=("each", "end"), default="each",
                    help="walk the caches at each memory reading, or only at the last (RSS and threads alone before it)")
    ap.add_argument("--port", type=int, default=8796)
    ap.add_argument("--out", default="")
    ap.add_argument("--keep", action="store_true", help="keep the run's state copy")
    a = ap.parse_args()
    if a.port in (8765, 8799):
        sys.exit(f"port {a.port} is the live hub's or the merge proof's")
    if not perf_po_chat._free(a.port):
        sys.exit(f"port {a.port} is taken")
    snap = Path(a.snapshot)
    if not (snap / ".snapshot").exists():
        perf_snapshot.snapshot(snap)
    out = Path(a.out or (Path.home() / "e485run" / ("hour-" + time.strftime("%Y%m%d-%H%M%S"))))
    out.mkdir(parents=True, exist_ok=True)
    home = perf_po_chat._run_home(snap, out)
    pos = [p for p in a.po.split(",") if p]
    rooms = sorted((snap / ".ensemble" / "rooms").glob("room-*.json"), key=lambda p: -p.stat().st_size)
    rooms = [p.stem for p in rooms[:a.rooms]]
    log = open(out / "hub.log", "w", encoding="utf-8")
    cmd = [sys.executable, str(ROOT / "tools" / "perf_hub.py"), "--home", str(home), "--port", str(a.port),
           "--out", str(out), "--live", ",".join(pos), "--active", str(a.active)]
    if a.repo:
        cmd += ["--repo", str(Path(a.repo).resolve())]
    hub = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(a.repo or ROOT))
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
        print(f"hub up in {time.time() - t0:.0f} s, measuring {a.secs} s after {a.warm} s", flush=True)
        res = _load(base, hub.pid, pos, rooms, a, out)
    finally:
        hub.terminate()
        try:
            hub.wait(10)
        except subprocess.TimeoutExpired:
            hub.kill()
        log.close()
        if not a.keep:
            perf_po_chat._unlink_home(home)
    res["repo"] = str(Path(a.repo).resolve()) if a.repo else str(ROOT)
    (out / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(f"{'endpoint':<30}{'n':>7}{'gaveUp':>7}{'p50':>8}{'p95':>8}{'max':>8}")
    for k, v in res["endpoints"].items():
        print(f"{k:<30}{v['n']:>7}{v['gaveUp']:>7}{v['p50']:>8}{v['p95']:>8}{v['max']:>8}")
    for m in res["memory"]:
        print(f"t={m['t']:>5}s rss={m['rssMb']} MB threads={m['threads']} caches={m.get('cachesMb')} MB")
    print("result:", out / "result.json")
    return 0


def _load(base: str, pid: int, pos: list[str], rooms: list[str], a, out: Path) -> dict:
    rec: list[tuple[str, float, float, bool]] = []     # key, start, ms, gave up
    stop = threading.Event()
    start = [float("inf")]

    def get(key: str, path: str) -> bytes:
        s = time.time()
        body, gave_up = b"", False
        try:
            with urllib.request.urlopen(base + path, timeout=TIMEOUT) as r:
                body = r.read()
        except TimeoutError:
            gave_up = True
        except Exception as e:      # noqa: BLE001 — timed all the same
            gave_up = "timed out" in str(e)
        if s >= start[0]:
            rec.append((key, s - start[0], (time.time() - s) * 1000, gave_up))
        return body

    def room_tab(key: str, pick, threaded: bool) -> None:
        room, since = None, 0.0
        rev = sig = None
        nxt = time.time()
        while not stop.is_set():
            want = pick()
            if want != room:
                room, rev, sig, since = want, None, None, time.time()
            url = f"/api/room?id={room}&n=60"
            if rev:
                url += f"&cursor={rev}&statusSig={sig or ''}"
            elif time.time() - since < 1:
                url += "&lite=1"
            try:
                j = json.loads(get(key + " /api/room", url) or b"{}")
                if j.get("refetch"):
                    rev = None
                elif j.get("revision"):
                    rev, sig = j["revision"], j.get("statusSig", sig)
            except ValueError:
                pass
            if threaded:
                get(key + " /api/room/channel", f"/api/room/channel?id={room}")
            nxt = max(nxt + 2.0, time.time())
            stop.wait(max(0.0, nxt - time.time()))

    def every(key: str, path: str, period: float) -> None:
        nxt = time.time()
        while not stop.is_set():
            get(key, path)
            nxt = max(nxt + period, time.time())
            stop.wait(max(0.0, nxt - time.time()))

    def mover(j: int):
        t0 = time.time()
        return lambda: rooms[(j * 7 + int((time.time() - t0) / a.switch)) % len(rooms)]

    ths = []
    for j, po in enumerate(pos):
        ths.append(threading.Thread(target=room_tab, args=(f"po{j}", lambda po=po: po, True), daemon=True))
    for j in range(a.chat_tabs):
        ths.append(threading.Thread(target=room_tab, args=(f"chat{j}", mover(j), True), daemon=True))
    for _ in range(a.board_tabs):
        ths += [threading.Thread(target=every, args=(k, p, s), daemon=True) for k, p, s in (
            ("board /api/sessions", "/api/sessions?n=300", 2.5),
            ("board /api/attention", "/api/attention", 5),
            ("board /api/inbox", "/api/inbox", 10),
            ("board /api/config", "/api/config", 30),
            ("board /api/projects", "/api/projects", 60))]
    start[0] = time.time() + a.warm
    for t in ths:
        t.start()
        time.sleep(0.13)
    time.sleep(max(0.0, start[0] - time.time()))
    memory = [_memory(base, pid, 0, walk=a.walk == "each")]
    c0, w0 = perf_chat_polls._cpu(pid), time.time()
    end = start[0] + a.secs
    while time.time() < end:
        time.sleep(min(a.memory_every, max(0.0, end - time.time())))
        memory.append(_memory(base, pid, round(time.time() - start[0]), walk=a.walk == "each" or time.time() >= end))
        (out / "memory.jsonl").write_text("\n".join(json.dumps(m) for m in memory), encoding="utf-8")
    c1, w1 = perf_chat_polls._cpu(pid), time.time()
    stop.set()
    try:
        metrics = json.loads(urllib.request.urlopen(base + "/api/metrics", timeout=60).read())
    except Exception as e:      # noqa: BLE001 — main has none
        metrics = f"not read: {e}"

    def pct(v: list[float], p: float) -> float:
        v = sorted(v)
        return v[min(len(v) - 1, int(p * len(v)))]

    def summary(rows) -> dict:
        by: dict[str, list] = {}
        for k, _t, ms, gave_up in rows:
            by.setdefault(k, []).append((ms, gave_up))
        return {k: {"n": len(v), "gaveUp": sum(g for _, g in v),
                    "p50": round(statistics.median(ms for ms, _ in v)),
                    "p95": round(pct([ms for ms, _ in v], .95)), "max": round(max(ms for ms, _ in v))}
                for k, v in sorted(by.items())}

    tenths = {f"{m}-{m + 10} min": summary([r for r in rec if m * 60 <= r[1] < (m + 10) * 60])
              for m in range(0, max(10, a.secs // 60), 10)}
    cpu = None
    if c0 and c1:
        import os
        cpu = round((c1 - c0) / os.sysconf("SC_CLK_TCK") / (w1 - w0) * 100)
    return {"endpoints": summary(rec), "byTenMinutes": tenths, "memory": memory, "cpuPct": cpu,
            "metrics": metrics,
            "load": {"po": pos, "rooms": rooms, "active": a.active, "switch": a.switch, "chatTabs": a.chat_tabs,
                     "boardTabs": a.board_tabs, "secs": a.secs, "timeout": TIMEOUT}}


def _threads(pid: int) -> int | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("Threads:"):
                return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _memory(base: str, pid: int, t: int, walk: bool = True) -> dict:
    m = {"t": t, "rssMb": perf_chat_polls._rss_mb(pid), "threads": _threads(pid)}
    if not walk:
        return m
    try:
        j = json.loads(urllib.request.urlopen(base + "/__replay/memory", timeout=300).read())
        m["cachesMb"] = round(j["cachesBytes"] / 2**20, 1)
        m["caches"] = [{**c, "mb": round(c["bytes"] / 2**20, 2)} for c in j["caches"][:25]]
    except Exception as e:      # noqa: BLE001
        m["error"] = str(e)
    return m


if __name__ == "__main__":
    sys.exit(main())

"""The speed check before a merge (P547 step 1, #486): blocks a change that
makes the hub slower than main.

    py tools/speed_gate.py MAIN_REF BRANCH_REF
    py tools/speed_gate.py main sess/ED-486-...          (the merge template)
    py tools/speed_gate.py --calibrate 20 main           (main against main)
    py tools/speed_gate.py --judge RUN_A RUN_B           (two saved replay folders)

What one check does:

1. the two refs, each exported with ``git archive`` into the run's folder
   (no worktree, no checkout: the repo is only read);
2. the PO chat replay (tools/perf_po_chat.py, ``--minutes 6``) on a fresh
   throwaway hub for each: main first, then the branch, back to back, the
   same snapshot, the same port, the same page script (this checkout's). Each
   hub is the ref's own dashboard.py started by the ref's own
   tools/perf_hub.py, on a copy of the snapshot's state, with its own HOME;
3. per endpoint the hub's own timing of every request (requests.jsonl),
   main against branch.

The branch fails the check when, for an endpoint:

- asked at least ``--min-n`` (100) times on both sides (the chat and board
  polls), its p95 is more than ``--ratio`` (1.25: a quarter) of main's and
  more than ``--floor-ms`` above it; or
- one of its answers on the branch took more than ``--max-ms`` (5 s), unless
  main's slowest answer there was over 5 s too (today's slow answers are the
  baseline, not a failure). Endpoints that wait on another server
  (perf_po_chat.EXTERNAL) are not judged.

A failed check runs once more, the other way round (branch first, then
main), and blocks only when that one fails too. A replay that could not run
(the hub did not come up, no requests) is an error, not a pass.

Exit: 0 passes, 1 blocks, 2 could not measure (a ref that does not exist,
a port taken, a hub that did not start on main). A hub that does not start
on the branch blocks (1).

Time: about 7 minutes a side (hub start ~30 s, 6 min replay, analysis), so
about 15 minutes for a pass and 30 for a blocked change.

What it needs on disk:

- the snapshot: a copy of the live state made by tools/perf_snapshot.py at
  ``--snapshot`` (default ~/e265; ~6 GB: ~/.ensemble, ~/.claude/projects,
  ~/.codex/sessions). Made when missing, or when older than
  ``--snapshot-days`` (7); ``--fresh`` makes it again now. The live state
  is only read, never written; the hubs run on copies of it;
- a run folder, ``--out`` (default ~/e265run/gate-YYYYmmdd-HHMMSS): the two
  exported trees, each replay's folder (summary.json, requests.jsonl,
  hub.log, driver.log) and gate.json, the verdict. Each run's state copy
  (~0.5 GB) is removed when its replay ends;
- python3, node and Chrome (the replay's headless page), a free port
  (``--port``, default 8794; never 8765, the live hub, or 8799, the PO's
  merge proof).

The merge template runs it from the main checkout, before the merge:

    cd <the project's main checkout> && python3 tools/speed_gate.py main <branch>

and merges only on exit 0. Exit 1 prints the endpoints that got slower;
exit 2 means the check did not run (retry, or say so in the merge report).

Calibration: ``--calibrate N REF`` runs 2N replays of REF one after the
other and judges each pair (1-2, 3-4, ...) as a check, and each two checks
in a row as a check and its rerun; it prints the false-alarm rates for the
thresholds given, and writes calibration.json. ``--judge`` re-judges saved
summaries with other thresholds.
"""
from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import perf_po_chat  # noqa: E402
import perf_snapshot  # noqa: E402

RESERVED_PORTS = {8765, 8799}


class CouldNotMeasure(Exception):
    pass


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, check=True).stdout


def resolve(ref: str) -> str:
    try:
        return _git("rev-parse", "--verify", "--quiet", ref + "^{commit}").decode().strip()
    except subprocess.CalledProcessError:
        raise CouldNotMeasure(f"no such commit: {ref}") from None


def export(sha: str, dest: Path) -> Path:
    """The tree of one commit, as files (git archive): the repo is only read."""
    if (dest / "dashboard.py").exists():
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(_git("archive", "--format=tar", sha))) as tar:
        tar.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tar.extractall(dest)
    return dest


def replay(code: Path, out: Path, a) -> dict:
    """One replay on a fresh hub running ``code``; its summary."""
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(ROOT / "tools" / "perf_po_chat.py"), "--code", str(code),
           "--snapshot", a.snapshot, "--minutes", str(a.minutes), "--port", str(a.port),
           "--out", str(out), "--room", a.room, "--project", a.project,
           "--settle", str(a.settle), "--idle", str(a.idle)]
    t0 = time.time()
    with open(out / "replay.log", "w", encoding="utf-8") as log:
        # perf_po_chat's own exit code is its budgets (today's slow answers):
        # not this check's business.
        subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT),
                       timeout=a.minutes * 60 + 900)
    if not (out / "summary.json").exists():
        raise CouldNotMeasure(f"the replay did not finish: see {out / 'replay.log'}")
    s = load(out)
    if not s.get("requests"):
        raise CouldNotMeasure(f"the replay made no requests: see {out / 'replay.log'}")
    print(f"  {out.name}: {s['requests']} requests in {time.time() - t0:.0f} s", flush=True)
    return s


def load(out: Path) -> dict:
    """A replay's summary, each endpoint with its answers over 2 s ("tail", ms):
    the max rule counts them."""
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    tail = {}
    for line in (out / "requests.jsonl").open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r["p"] not in perf_po_chat.NOT_TIMED and r["ms"] >= 2000:
            tail.setdefault(f"{r['m']} {r['p']}", []).append(round(r["ms"]))
    for row in s.get("endpoints", []):
        row["tail"] = sorted(tail.get(row["endpoint"], []))
    return s


def _over(row, ms: float) -> int:
    return sum(1 for x in (row or {}).get("tail", []) if x > ms)


def _rows(s: dict) -> dict:
    return {r["endpoint"]: r for r in s.get("endpoints", [])}


def judge(main: dict, branch: dict, a) -> dict:
    """Main's summary against the branch's: every endpoint's verdict."""
    m, b = _rows(main), _rows(branch)
    rows, fails = [], []
    for ep in sorted(set(m) | set(b), key=lambda e: -max(m.get(e, {}).get("n", 0), b.get(e, {}).get("n", 0))):
        path = ep.split(" ", 1)[1]
        if path.startswith(perf_po_chat.EXTERNAL):
            continue
        mr, br = m.get(ep), b.get(ep)
        row = {"endpoint": ep, "nMain": mr["n"] if mr else 0, "nBranch": br["n"] if br else 0,
               "p50Main": mr and mr["p50"], "p50Branch": br and br["p50"],
               "p95Main": mr and mr["p95"], "p95Branch": br and br["p95"],
               "maxMain": mr and mr["max"], "maxBranch": br and br["max"], "judged": False, "verdict": ""}
        why = []
        if mr and br and mr["n"] >= a.min_n and br["n"] >= a.min_n:
            row["judged"] = True
            limit = max(mr["p95"] * a.ratio, mr["p95"] + a.floor_ms)
            row["limit"] = round(limit, 1)
            if br["p95"] > limit:
                why.append(f"p95 {br['p95']:.0f} ms > {limit:.0f} ms (main {mr['p95']:.0f} ms)")
        over_b, over_m = _over(br, a.max_ms), _over(mr, a.max_ms)
        if over_b >= a.max_count and over_b > over_m:
            why.append(f"{over_b} answers over {a.max_ms / 1000:g} s (main {over_m})")
        elif over_b:
            row["verdict"] = f"{over_b} over {a.max_ms / 1000:g} s (main {over_m}): within noise"
        if why:
            row["verdict"] = "SLOWER: " + "; ".join(why)
            fails.append(f"{ep}: " + "; ".join(why))
        elif row["judged"] and not row["verdict"]:
            row["verdict"] = "ok"
        rows.append(row)
    return {"rows": rows, "fails": fails, "pass": not fails}


def table(v: dict, label: str) -> str:
    def f(x):
        return "-" if x is None else f"{x:.0f}"
    L = [label, f"{'endpoint':<34} {'n main/br':>11} {'p50 main/br':>13} {'p95 main/br':>13}  verdict"]
    for r in v["rows"]:
        if not (r["judged"] or r["verdict"]):
            continue
        L.append(f"{r['endpoint'][:34]:<34} {r['nMain']:>5}/{r['nBranch']:<5} "
                 f"{f(r['p50Main']):>6}/{f(r['p50Branch']):<6} {f(r['p95Main']):>6}/{f(r['p95Branch']):<6}  {r['verdict']}")
    L.append("PASS" if v["pass"] else "FAIL")
    return "\n".join(L)


def _snapshot(a, fresh_ok: bool) -> None:
    snap = Path(a.snapshot)
    mark = snap / ".snapshot"
    old = mark.exists() and time.time() - mark.stat().st_mtime > a.snapshot_days * 86400
    if a.fresh or not mark.exists() or (old and fresh_ok):
        print(f"copying the live state to {snap} ...", flush=True)
        perf_snapshot.snapshot(snap)


def _check_port(port: int) -> None:
    if port in RESERVED_PORTS:
        raise CouldNotMeasure(f"port {port} is reserved (8765 the live hub, 8799 the PO's merge proof)")
    if not perf_po_chat._free(port):
        raise CouldNotMeasure(f"port {port} is taken")


def gate(a) -> int:
    main_sha, branch_sha = resolve(a.main), resolve(a.branch)
    _check_port(a.port)
    out = Path(a.out or Path.home() / "e265run" / time.strftime("gate-%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    _snapshot(a, fresh_ok=True)
    print(f"speed check: {a.main} {main_sha[:8]} against {a.branch} {branch_sha[:8]}, "
          f"{a.minutes:g} min a side, in {out}", flush=True)
    trees = {"main": export(main_sha, out / f"code-{main_sha[:12]}"),
             "branch": export(branch_sha, out / f"code-{branch_sha[:12]}")}
    t0 = time.time()
    checks = []
    for i, order in enumerate((("main", "branch"), ("branch", "main"))):
        sums = {}
        for side in order:
            try:
                sums[side] = replay(trees[side], out / f"check{i + 1}-{side}", a)
            except CouldNotMeasure:
                if side == "main":
                    raise
                print(f"the branch's hub did not run: see {out / f'check{i + 1}-branch'}", flush=True)
                (out / "gate.json").write_text(json.dumps({"pass": False, "error": "branch did not run"}))
                return 1
        v = judge(sums["main"], sums["branch"], a)
        checks.append(v)
        print(table(v, f"\ncheck {i + 1} ({' then '.join(order)}):"), flush=True)
        if v["pass"] or a.no_rerun:
            break
        print("failed once: running it again before it blocks", flush=True)
    ok = checks[-1]["pass"]
    (out / "gate.json").write_text(json.dumps(
        {"main": [a.main, main_sha], "branch": [a.branch, branch_sha], "pass": ok, "checks": checks,
         "thresholds": _thresholds(a), "seconds": round(time.time() - t0)}, indent=1), encoding="utf-8")
    print(f"\n{'PASS' if ok else 'BLOCK'}: speed check in {(time.time() - t0) / 60:.0f} min (details in {out})")
    for f in ([] if ok else checks[-1]["fails"]):
        print(f"- {f}")
    return 0 if ok else 1


def _thresholds(a) -> dict:
    return {"ratio": a.ratio, "floorMs": a.floor_ms, "minN": a.min_n, "maxMs": a.max_ms, "maxCount": a.max_count, "minutes": a.minutes,
            "settle": a.settle, "idle": a.idle}


def rates(sums: list, a) -> dict:
    """False alarms over runs of one ref: run 1 against 2, 3 against 4, ...;
    a gate false alarm is a failed check whose next check (its rerun) failed too."""
    checks = [judge(sums[i], sums[i + 1], a) for i in range(0, len(sums) - 1, 2)]
    single = sum(not c["pass"] for c in checks)
    gates = [(checks[i], checks[i + 1]) for i in range(0, len(checks) - 1, 2)]
    blocked = sum(not x["pass"] and not y["pass"] for x, y in gates)
    # Every ordered pair of runs, for a steadier per-check rate.
    allp = [judge(sums[i], sums[j], a) for i in range(len(sums)) for j in range(len(sums)) if i != j]
    return {"thresholds": _thresholds(a), "checks": len(checks), "checkFails": single,
            "checkFailRate": round(single / max(1, len(checks)), 3),
            "gates": len(gates), "gateBlocks": blocked,
            "allPairs": len(allp), "allPairFails": sum(not c["pass"] for c in allp),
            "allPairFailRate": round(sum(not c["pass"] for c in allp) / max(1, len(allp)), 3),
            "fails": [f for c in checks for f in c["fails"]]}


def calibrate(a) -> int:
    sha = resolve(a.main)
    _check_port(a.port)
    out = Path(a.out or Path.home() / "e265run" / time.strftime("calib-%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    _snapshot(a, fresh_ok=False)
    tree = export(sha, out / f"code-{sha[:12]}")
    sums = []
    for i in range(2 * a.calibrate):
        d = out / f"run{i + 1:02d}"
        if (d / "summary.json").exists():          # a calibration picked up again
            sums.append(load(d))
            continue
        sums.append(replay(tree, d, a))
    r = rates(sums, a)
    (out / "calibration.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in r.items() if k != "fails"}, indent=1))
    for f in r["fails"]:
        print(f"- {f}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("main", nargs="?", default="main", help="the base ref (default main)")
    ap.add_argument("branch", nargs="?", help="the ref to check")
    ap.add_argument("--calibrate", type=int, default=0, metavar="N", help="N checks of MAIN against itself")
    ap.add_argument("--judge", nargs=2, metavar="RUN", help="judge two saved replay folders (main, branch)")
    ap.add_argument("--snapshot", default=str(perf_snapshot.default_dest()))
    ap.add_argument("--fresh", action="store_true", help="copy the live state again first")
    ap.add_argument("--snapshot-days", type=float, default=7, help="copy it again when older than this")
    ap.add_argument("--minutes", type=float, default=6)
    ap.add_argument("--settle", type=float, default=15, help="seconds each CEO sequence of the replay waits "
                    "after its answers (the replay's own default, 125, makes a side 11 min)")
    ap.add_argument("--idle", type=float, default=60, help="seconds the replay's page sits idle")
    ap.add_argument("--room", default="room-8d56cd21", help="the PO chat the replay docks")
    ap.add_argument("--project", default="proj-0db97f64")
    ap.add_argument("--port", type=int, default=8794)
    ap.add_argument("--out", default="")
    ap.add_argument("--ratio", type=float, default=1.25, help="p95 over main's times this fails")
    ap.add_argument("--floor-ms", type=float, default=0, help="... and over main's plus this")
    ap.add_argument("--min-n", type=int, default=100, help="p95 judged only for endpoints asked this often")
    ap.add_argument("--max-ms", type=float, default=5000, help="answers over this ...")
    ap.add_argument("--max-count", type=int, default=2, help="... fail when this many on one endpoint, more than main")
    ap.add_argument("--no-rerun", action="store_true", help="block on the first failed check")
    a = ap.parse_args()
    try:
        if a.judge:
            s = [load(Path(p).parent if p.endswith(".json") else Path(p)) for p in a.judge]
            v = judge(s[0], s[1], a)
            print(table(v, ""))
            return 0 if v["pass"] else 1
        if a.calibrate:
            return calibrate(a)
        if not a.branch:
            ap.error("give MAIN_REF BRANCH_REF")
        return gate(a)
    except CouldNotMeasure as e:
        print(f"could not measure: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

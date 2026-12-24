"""The speed check before a merge (P547 step 1, #486): blocks a change that
makes the hub slower than main.

    py tools/speed_gate.py MAIN_REF BRANCH_REF
    py tools/speed_gate.py main sess/ED-486-...          (the merge template)
    py tools/speed_gate.py --calibrate 20 main           (main against main)
    py tools/speed_gate.py --judge RUN_A RUN_B           (two saved replay folders)

What one check does:

1. main, and main with the branch merged (``git merge-tree``: what the merge
   would give, so a branch may be behind main; a conflict is exit 2), each
   exported with ``git archive`` into the run's folder (no worktree, no
   checkout, no ref: the repo only gains loose objects);
2. the PO chat replay (tools/perf_po_chat.py, ``--minutes 6``) on a fresh
   throwaway hub for each: main first, then the merge, back to back, the
   same snapshot, the same port, the same page script (this checkout's). Each
   hub is the ref's own dashboard.py started by the ref's own
   tools/perf_hub.py, on a copy of the snapshot's state, with its own HOME;
3. per endpoint the hub's own timing of every request (requests.jsonl),
   main against branch.

The branch fails a check when, for one endpoint:

- asked at least ``--min-n`` (100) times on main (the chat and board polls;
  main's count alone, as a slow branch is asked less often), its p95 is more
  than ``--ratio`` (1.4) times main's and more than ``--floor-ms`` (20 ms)
  above it; or
- it has ``--max-count`` (2) or more answers over ``--max-ms`` (5 s) on the
  branch, and more than on main (today's slow answers are the baseline, not
  a failure). A request still unanswered at the end counts with the time it
  had waited. Endpoints that wait on another server
  (perf_po_chat.EXTERNAL) are not judged.

An endpoint the branch asks clearly less often (#514): when the reads that went
away were the quick ones, the slowest 5% of what is left holds other reads, and
its p95 is higher though no read is slower. So when the branch asked an
endpoint under ``--fewer`` (0.65) times as often as main, and still at least
``--min-n`` times, a p95 over the limit fails only if one of these holds too:

- equal numbers of slow reads: at main's slowest 5, 10 or 20% (DEPTHS; main
  asked 430 times: the 22nd, 44th and 87th slowest of each), the branch's read
  of the same rank from the top is over main's by the same limits (a rank
  deeper than the branch's number of reads is left out; without the first one
  the p95 rule stands alone); or
- the quickest reads are slower too: the branch's p10 is more than
  ``--quick-ratio`` (1.3) times main's. Then every read may be slower, and
  equal ranks would hide it: with half the reads there are half the slow ones.

In a rerun both are averaged like the p95, and count only if both checks asked
that much less. The table shows the figures and the reads over 100, 140 and
200 ms under such an endpoint. In every other case (asked about as often, more
often, or under min-n times on the branch) the p95 rule stands alone.

An endpoint main itself asks less often since its page listens (ASKED, #515;
chat reads since #490): its own p95 rose with no read slower, so the p95 rule
allows more than it did. ASKED keeps how often main asked before (430 chat reads
in 6 minutes), and the read that was the p95 then, the 22nd slowest, is compared
too, main against branch, by the same limits, on top of the rules above. A
branch that asks more often than main has more slow reads with none slower, so
its read is taken as much deeper (1.5 times the reads: its 33rd slowest). Not
when main asks so often that its p95 is that read or a quicker one. A rerun
averages both checks, and counts it only if both have it.

A failed check runs once more, the other way round (branch first, then
main), and blocks only when the two checks together still show it: the
endpoint's two p95 ratios (branch over main), averaged geometrically, over
``--confirm-ratio`` (1.45) and more than 20 ms above main on average; or 2+
answers over 5 s (more than main) in both checks. A replay that did not run
to its end, or a main that was not asked its polls 100 times, is an error,
not a pass; so is a branch that would pass but whose page did not show its
chat (at the start or after the replay's reload), or asked /api/room or one of
the board's lists hardly more than a page that hears nothing does (LISTENED).

Why these thresholds and not "a quarter slower" (calibration, #486): the
same code replayed twice gives each endpoint's p95 within about 20% of the
other (one standard deviation of the log ratio: 0.2 to 0.28), run after run
and also with both hubs running at the same moment, so the noise is in the
hub run itself, not the machine. At a quarter, 20 checks of main against
main failed 13 times and, with the rerun, 28% of gates blocked falsely. With
these: a rerun in 23% of checks and a false block in 3.7% (under 1 in 20).
Caught, with the recorded times scaled: the whole hub 1.5 times slower 84%,
1.25 times 37%; one endpoint twice as slow 86 to 97% (room, channel, refs,
sessions), 1.5 times 39 to 52%.

Why 0.65 and 1.3 (#514, the 40 calibration runs): the same code asks an
endpoint that is judged at least 0.66 times as often from one run to the next,
so noise does not bring the second rule in. Measured on /api/room with 45% of
the reads taken out, blocks by the p95 rule alone and by this one:

- out at random, the rest twice as slow 91 and 89%, 1.5 times 44 and 36%;
- out among the quicker three quarters, the rest 1.5 times slower 95 and 85%,
  nothing slower (false blocks) 30 and 7%;
- 30% of the reads left 150 ms slower: 66 and 66% (random), 94 and 93% (quick).

Main's p95 rank alone, without p10, blocked 35% of the first; without the 10
and 20% ranks, 27 and 75% of the last.

Why the 22nd slowest chat read (#515): 12 recorded replays of the hub since
#490 (22 Dec: main in #500's, #494's, #510's, #501's and #499's checks, 8, and
the branch in #490's and #500's, 4), 3000 random gates per row, chat reads
changed. Left out: main in #499's first check (15:49), as the machine's load was
13 then, against 3 to 8 in most others. Blocks by the rules before, and with this:

- nothing slower (false blocks) 4.0 and 4.0%; the 8 of main alone 5.4 and 5.4%,
  with the one left out 5.1 and 5.1%, nearly all on /api/point/refs; the 40 of
  #486 3.7 and 3.7%;
- asked 1.25, 1.5 or 1.8 times as often, none slower: as before (3.9 to 4.1%);
  with the same rank on both sides, 1.8 times as often
  was blocked 20% of the time (the review's count, on 21 replays);
- 1.25 times slower 16 and 17%, 1.5 times 47 and 53%, 1.75 times 74 and 90%;
- 10% of the reads 150 ms slower 21 and 52%.

On a main that asks about 240 times a rerun blocks above about 180 ms (1.45
times its 22nd slowest), by the p95 alone above about 230. Since #494 main asks
about 310 times: about 210 and 230 ms, from one replay only.

What it misses: small slowdowns, and
- on chat reads, slow ones that come with many more quick ones: the branch's
  read is then taken deeper, and more slow answers in all do not block;
- on an endpoint asked much less often, a slowdown of only its slower reads
  while there are also fewer of those: reads taken out at random and those over
  the median twice as slow is blocked 50% of the time, 93% by the p95 alone
  (/api/room/channel 37 and 88%);
- since the chat listens too (#490) /api/live and /api/ptys are asked about 40
  times in a replay, so they are judged on answers over 5 s only; /api/room and
  /api/room/channel (228 and 244 times) are still judged on their p95;
- the fast polls (/api/live, /api/ptys, /api/room/thread: p95 around 20 to 30
  ms) must get more than 20 ms slower: twice as slow is caught 62, 59 and 12%
  of the time. /api/room/thread is also asked under 100 times, so not judged,
  in 18 of 40 replays;
- one answer over 5 s on an endpoint, even in both checks, does not block:
  main alone has one in 8 of 40 replays, and blocking on it made 5.8% false
  blocks and 36% reruns.

Exit: 0 passes, 1 blocks, 2 could not measure (a ref that does not exist,
a merge conflict, a port taken, a hub that did not start on main, a page that
did not run to its end, a kill, any error of the check itself). The branch's
hub stopping or not coming up blocks (1). The reason is printed and in
gate.json ("pass": null when it could not measure).

Time: about 6.5 minutes a side (hub start ~35 s, the 6 min replay,
analysis), so 13 minutes for a check, 26 when it reruns (about 1 pass in 5
on noise alone, every blocked change).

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

and merges only on exit 0. Run it in the background and wait for its exit
code: it takes up to 26 minutes, longer than an agent's foreground command may
(10). One check at a time: a second one finds the port taken (exit 2). A kill
(SIGTERM, SIGHUP, Ctrl-C) stops its hub and page too; SIGKILL does not. Exit 1
prints the endpoints that got slower; exit 2 means the check did not run
(retry, or say so in the merge report).

Calibration: ``--calibrate N REF`` runs 2N replays of REF one after the
other (a stopped calibration picks up its finished runs), judges each pair
(1-2, 3-4, ...) as a check and each two checks in a row as a check and its
rerun, and also every ordered pair of runs and 4000 random sets of four runs
(steadier rates); it prints the rates for the thresholds given and writes
calibration.json. ``--judge RUN_A RUN_B [RUN_C RUN_D]`` judges saved replay
folders (a check, or a check and its rerun) with any thresholds.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import random
import signal
import subprocess
import sys
import tarfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import perf_po_chat  # noqa: E402
import perf_snapshot  # noqa: E402

RESERVED_PORTS = {8765, 8799}


REPLAY = ROOT / "tools" / "perf_po_chat.py"
POLLS = ("GET /api/room",)            # a replay that ran asks these min-n times
# What a page reads only when the hub says it changed, and the least times a page
# that hears asks for it in a replay (or as often as on main, if that is less).
# The board's lists (#488): the two page loads and the slow look at a quiet list
# give up to about ten, a board that hears 29 to 46. The chat (#490): one that
# hears nothing asked 35 times (its loads and its own sends), one that hears 228,
# one from before that, every 2 s, about 430.
LISTENED = {"GET /api/room": 80, "GET /api/sessions": 15, "GET /api/projects": 15, "GET /api/attention": 15}


DEPTHS = (.05, .1, .2)                # equal ranks: main's slowest 5, 10 and 20% of an endpoint asked less often
# How often main asked an endpoint in a 6-minute replay before it began to listen
# for changes (#490). What went away were the quick reads, so its p95 rose with
# no read slower; the read at the old count's p95 rank did not.
ASKED = {"GET /api/room": 430}
OVER_MS = (100, 140, 200)             # the table counts the reads over these, for an endpoint asked less often


class CouldNotMeasure(Exception):
    pass


class HubDown(CouldNotMeasure):
    """The hub under test stopped or never came up: on the branch, that blocks."""


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True, check=True).stdout


def resolve(ref: str) -> str:
    try:
        return _git("rev-parse", "--verify", "--quiet", ref + "^{commit}").decode().strip()
    except subprocess.CalledProcessError:
        raise CouldNotMeasure(f"no such commit: {ref}") from None


def merged(main_sha: str, branch_sha: str) -> str:
    """What main becomes with the branch merged, as a tree (git merge-tree: no
    checkout, no ref; it only adds objects to the repo). The branch may be
    behind main: what main gained since counts on both sides."""
    r = subprocess.run(["git", "merge-tree", "--write-tree", main_sha, branch_sha],
                       cwd=str(ROOT), capture_output=True, text=True)
    if r.returncode == 1:
        raise CouldNotMeasure("the branch conflicts with main: bring main into it first")
    if r.returncode:
        raise CouldNotMeasure(f"git merge-tree failed: {r.stderr.strip()}")
    return r.stdout.split()[0]


def export(sha: str, dest: Path) -> Path:
    """The tree of one commit, as files (git archive): the repo is only read."""
    if (dest / "dashboard.py").exists():
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(_git("archive", "--format=tar", sha))) as tar:
        tar.extractall(dest, filter="data") if hasattr(tarfile, "data_filter") else tar.extractall(dest)
    return dest


def replay(code: Path, out: Path, a, copies: int = 0) -> dict:
    """One replay on a fresh hub running ``code``; its summary. ``copies``: the
    hub runs as so many, behind the front door."""
    env = {**os.environ, **({"ENSEMBLE_FRONT_DOOR": "1", "ENSEMBLE_COPIES": str(copies)} if copies else {})}
    out.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(REPLAY), "--code", str(code),
           "--snapshot", a.snapshot, "--minutes", str(a.minutes), "--port", str(a.port),
           "--out", str(out), "--room", a.room, "--project", a.project,
           "--settle", str(a.settle), "--idle", str(a.idle)]
    t0 = time.time()
    with open(out / "replay.log", "w", encoding="utf-8") as log:
        # perf_po_chat's own exit code is its budgets (today's slow answers):
        # not this check's business.
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(ROOT), env=env,
                             start_new_session=True)
        try:
            p.wait(timeout=a.minutes * 60 + 900)
        except BaseException as e:
            _stop(p)
            if isinstance(e, subprocess.TimeoutExpired):
                raise CouldNotMeasure(f"the replay hung: see {out / 'replay.log'}") from None
            raise
        _kill_group(p)                              # a page it left behind
    if p.returncode == perf_po_chat.HUB_DOWN:
        raise HubDown(_last_line(out / "replay.log"))
    if not (out / "summary.json").exists():
        raise CouldNotMeasure(f"the replay did not finish: {_last_line(out / 'replay.log')} (see {out / 'replay.log'})")
    s = load(out)
    if s.get("driverExit") != 0:
        raise CouldNotMeasure(f"the replay's page did not run to its end: see {out / 'driver.log'}")
    print(f"  {out.name}: {s['requests']} requests in {time.time() - t0:.0f} s", flush=True)
    return s


def _stop(p: subprocess.Popen) -> None:
    """End a replay with its hub and page: SIGTERM first (it then stops its
    hub and removes its state copy), then whatever is left of its group."""
    p.terminate()
    try:
        p.wait(timeout=60)
    except subprocess.TimeoutExpired:
        pass
    _kill_group(p)
    p.wait()


def _kill_group(p: subprocess.Popen) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _last_line(p: Path) -> str:
    lines = p.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    return lines[-1][:300] if lines else "no output"


def load(out: Path) -> dict:
    """A replay's summary, each endpoint with all its hub times ("times", ms,
    quickest first) and its answers over 2 s ("tail", ms). The max rule counts
    the tail, so it also holds how long the page's requests that never
    got an answer had waited when the run ended. One the replay's own reload
    cut off had waited until the reload: Chrome never reports its end."""
    s = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    tail, times = {}, {}
    for line in (out / "requests.jsonl").open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r["p"] in perf_po_chat.NOT_TIMED:
            continue
        times.setdefault(f"{r['m']} {r['p']}", []).append(r["ms"])
        if r["ms"] >= 2000:
            tail.setdefault(f"{r['m']} {r['p']}", []).append(round(r["ms"]))
    steps = list(perf_po_chat._jsonl(out / "steps.jsonl"))
    s["drawn"] = _drawn(steps)
    reload = _last_reload(steps)
    for r in perf_po_chat._jsonl(out / "page.jsonl"):
        if r.get("open") and r.get("status") is None and r.get("endAt") is not None \
                and r["p"] not in perf_po_chat.NOT_TIMED:
            # The old page may still ask a few ms after the reload step.
            ms = ((reload if r["at"] < reload + 1 else r["endAt"]) - r["at"]) * 1000
            if ms >= 2000:
                tail.setdefault(f"{r['m']} {r['p']}", []).append(round(ms))
    known = {row["endpoint"] for row in s.get("endpoints", [])}
    s.setdefault("endpoints", []).extend(
        {"endpoint": ep, "n": 0, "p50": None, "p95": None, "max": None} for ep in tail if ep not in known)
    for row in s["endpoints"]:
        row["tail"] = sorted(tail.get(row["endpoint"], []))
        row["times"] = sorted(times.get(row["endpoint"], []))
    return s


def _last_reload(steps: list) -> float:
    """When the replay last reloaded its page (-inf: it did not)."""
    return max((s["at"] for s in steps if s.get("do") == "reload"), default=-math.inf)


def _drawn(steps: list) -> bool:
    """The chat showed the last time the replay opened or reloaded it."""
    last = [s for s in steps if s.get("do") in ("open", "reload")][-1:]
    return all(s["do"] == "open" and s.get("ok", True) for s in last)


def _over(row, ms: float) -> int:
    return sum(1 for x in (row or {}).get("tail", []) if x > ms)


def _rows(s: dict) -> dict:
    return {r["endpoint"]: r for r in s.get("endpoints", [])}


def _rank(n: int, d: float) -> int:
    """How many of n reads are at their slowest share d or slower: perf_po_chat.pct's index."""
    return n - int(round((1 - d) * (n - 1)))


def _held(ep: str, mr: dict, br: dict, a):
    """The read of the rank main's p95 had when it still asked for ep ASKED
    times, on both sides (None: no stored count, too few reads, or main asks so
    often that its p95 is that read or a quicker one: the p95 rule covers it).
    A branch that asks more often than main has more slow reads with none
    slower, so its rank grows with its count; one that asks less keeps main's."""
    m, b = mr.get("times"), br.get("times")
    asked = round(ASKED.get(ep, 0) * a.minutes / 6)
    if not asked or not m or not b:
        return None
    k = _rank(asked, .05)
    if k > min(len(m), len(b)) or _rank(len(m), .05) >= k:
        return None
    kb = max(k, round(k * len(b) / len(m)))
    return {"asked": asked, "rank": k, "rankBranch": kb, "msMain": m[-k], "msBranch": b[-kb]}


def _nth(h: dict) -> str:
    """_held's rank in words, the branch's own too when it differs."""
    own = f" (the branch's no. {h['rankBranch']})" if h["rankBranch"] != h["rank"] else ""
    return f"no. {h['rank']}{own} from the top"


def _fewer(mr: dict, br: dict, a):
    """What an endpoint asked clearly less often on the branch is judged on
    besides its p95 (None: asked about as often, or too little left)."""
    m, b = mr.get("times"), br.get("times")
    if not m or not b or len(b) < a.min_n or len(b) >= len(m) * a.fewer:
        return None
    ranks = [_rank(len(m), d) for d in DEPTHS]
    if ranks[0] > len(b):
        return None
    return {"ranks": [{"rank": k, "msMain": m[-k], "msBranch": b[-k]} for k in ranks if k <= len(b)],
            "quick": max(perf_po_chat.pct(b, .1), .1) / max(perf_po_chat.pct(m, .1), .1),
            "overMain": [sum(x > ms for x in m) for ms in OVER_MS],
            "overBranch": [sum(x > ms for x in b) for ms in OVER_MS]}


def _both(f: dict, g: dict) -> dict:
    """_fewer of two checks as one: times and ratios averaged geometrically, counts added."""
    return {"ranks": [{"rank": x["rank"], "msMain": _gm(max(x["msMain"], .1), max(y["msMain"], .1)),
                       "msBranch": _gm(max(x["msBranch"], .1), max(y["msBranch"], .1)),
                       "diff": (x["msBranch"] - x["msMain"] + y["msBranch"] - y["msMain"]) / 2}
                      for x, y in zip(f["ranks"], g["ranks"])],
            "quick": _gm(f["quick"], g["quick"]),
            **{k: [p + q for p, q in zip(f[k], g[k])] for k in ("overMain", "overBranch")}}


def _excused(f: dict, ratio: float, a) -> tuple:
    """A p95 over the limit, after _fewer: (the verdict when it does not count,
    or "", what makes it count)."""
    for x in f["ranks"]:
        if x["msBranch"] > x["msMain"] * ratio and x.get("diff", x["msBranch"] - x["msMain"]) > a.floor_ms:
            return "", (f"; equal numbers of slow reads too: no. {x['rank']} from the top "
                        f"{x['msBranch']:.0f} ms (main {x['msMain']:.0f} ms)")
    if f["quick"] > a.quick_ratio:
        return "", f"; its quickest reads are slower too: p10 {f['quick']:.2f}x main's"
    return "ok: asked less often, and equal numbers of slow reads are within the limit", ""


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
        # Main's count decides: a branch so slow that its page asks less often
        # is still judged.
        if mr and mr["n"] >= a.min_n and not (br and br["n"]):
            row["verdict"] = "not asked on the branch"
        elif mr and mr["n"] >= a.min_n:
            row["judged"] = True
            limit = max(mr["p95"] * a.ratio, mr["p95"] + a.floor_ms)
            row["limit"] = round(limit, 1)
            fewer = _fewer(mr, br, a)
            if fewer:
                row["fewer"] = fewer
            if br["p95"] > limit:
                row["verdict"], more = _excused(fewer, a.ratio, a) if fewer else ("", "")
                if not row["verdict"]:
                    why.append(f"p95 {br['p95']:.0f} ms > {limit:.0f} ms (main {mr['p95']:.0f} ms){more}")
            held = _held(ep, mr, br, a)
            if held:
                held["limit"] = round(max(held["msMain"] * a.ratio, held["msMain"] + a.floor_ms), 1)
                row["held"] = held
                if held["msBranch"] > held["limit"]:
                    why.append(f"{_nth(held)} {held['msBranch']:.0f} ms > {held['limit']:.0f} ms "
                               f"(main {held['msMain']:.0f} ms; its p95 rank when asked {held['asked']} times)")
        over_b, over_m = _over(br, a.max_ms), _over(mr, a.max_ms)
        if over_b >= a.max_count and over_b > over_m:
            why.append(f"{over_b} answers over {a.max_ms / 1000:g} s (main {over_m})")
        elif over_b:
            row["verdict"] = "; ".join(filter(None, [
                row["verdict"], f"{over_b} over {a.max_ms / 1000:g} s (main {over_m}): within noise"]))
        if why:
            row["verdict"] = "SLOWER: " + "; ".join(why)
            fails.append(f"{ep}: " + "; ".join(why))
        elif row["judged"] and not row["verdict"]:
            row["verdict"] = "ok"
        rows.append(row)
    return {"rows": rows, "fails": fails, "pass": not fails}


def measured(main: dict, a) -> None:
    """Main's replay must have shown its chat and asked the polls often enough
    to judge them."""
    if not main.get("drawn", True):
        raise CouldNotMeasure("main's page did not show its chat")
    m = _rows(main)
    few = [f"{ep} {m.get(ep, {}).get('n', 0)}" for ep in POLLS if m.get(ep, {}).get("n", 0) < a.min_n]
    if few:
        raise CouldNotMeasure(f"main's replay asked too little (under {a.min_n}): {', '.join(few)}")


def still_polls(main: dict, branch: dict) -> None:
    """A branch that passes must have shown its chat, also after the reload,
    and have asked for what it listens to as often as LISTENED says: fewer is a
    page that is broken, or that loads and then hears nothing."""
    if not branch.get("drawn", True):
        raise CouldNotMeasure("the branch's page did not show its chat")
    m, b = _rows(main), _rows(branch)
    gone = [f"{ep} {b.get(ep, {}).get('n', 0)} (main {m[ep]['n']})" for ep, least in LISTENED.items()
            if b.get(ep, {}).get("n", 0) < min(least, m.get(ep, {}).get("n", 0))]
    if gone:
        raise CouldNotMeasure(f"the branch's page almost stopped asking: {', '.join(gone)}")


def confirm(first: tuple, second: tuple, a) -> dict:
    """A failed check and its rerun, (main, branch) each: blocks only what
    the two together show. Rows carry both runs' numbers, geometric means."""
    v1, v2 = judge(*first, a), judge(*second, a)
    r2 = {r["endpoint"]: r for r in v2["rows"]}
    rows, fails = [], []
    for x in v1["rows"]:
        y = r2.get(x["endpoint"])
        if not y:
            continue
        row = {"endpoint": x["endpoint"], "nMain": x["nMain"] + y["nMain"], "nBranch": x["nBranch"] + y["nBranch"],
               "judged": x["judged"] and y["judged"], "verdict": ""}
        for k in ("p50Main", "p50Branch", "p95Main", "p95Branch"):
            row[k] = _gm(x[k], y[k])
        why = []
        if row["judged"]:
            ratio = _gm(max(x["p95Branch"], .1) / max(x["p95Main"], .1), max(y["p95Branch"], .1) / max(y["p95Main"], .1))
            diff = (x["p95Branch"] - x["p95Main"] + y["p95Branch"] - y["p95Main"]) / 2
            row["ratio"] = round(ratio, 2)
            f = [z["fewer"] for z in (x, y) if "fewer" in z]
            if len(f) == 2:
                row["fewer"] = _both(*f)
            if ratio > a.confirm_ratio and diff > a.floor_ms:
                row["verdict"], more = _excused(row["fewer"], a.confirm_ratio, a) if "fewer" in row else ("", "")
                if not row["verdict"]:
                    why.append(f"p95 {ratio:.2f}x main's over both checks (> {a.confirm_ratio:g}x), +{diff:.0f} ms{more}")
            h = [z["held"] for z in (x, y) if "held" in z]
            if len(h) == 2:
                hr = _gm(*(max(z["msBranch"], .1) / max(z["msMain"], .1) for z in h))
                hd = sum(z["msBranch"] - z["msMain"] for z in h) / 2
                row["held"] = {"asked": h[0]["asked"], "rank": h[0]["rank"],
                               "rankBranch": round(sum(z["rankBranch"] for z in h) / 2),
                               **{k: _gm(*(max(z[k], .1) for z in h)) for k in ("msMain", "msBranch")}}
                if hr > a.confirm_ratio and hd > a.floor_ms:
                    why.append(f"{_nth(row['held'])} {hr:.2f}x main's over both checks "
                               f"(> {a.confirm_ratio:g}x), +{hd:.0f} ms (its p95 rank when asked {h[0]['asked']} times)")
        slow = [z["verdict"] for z in (x, y) if "answers over" in z["verdict"]]
        if len(slow) == 2:
            why.append("answers over 5 s in both checks")
        if why:
            row["verdict"] = "SLOWER: " + "; ".join(why)
            fails.append(f"{x['endpoint']}: " + "; ".join(why))
        elif row["judged"] and not row["verdict"]:
            row["verdict"] = "ok"
        rows.append(row)
    return {"rows": rows, "fails": fails, "pass": not fails}


def _gm(x, y):
    return None if not x or not y else math.sqrt(x * y)


def table(v: dict, label: str) -> str:
    def f(x):
        return "-" if x is None else f"{x:.0f}"
    L = [label, f"{'endpoint':<26} {'n main/br':>11} {'p50 main/br':>11} {'p95 main/br':>11} {'ratio':>5}  verdict"]
    for r in v["rows"]:
        if not (r["judged"] or r["verdict"]):
            continue
        ratio = r.get("ratio") or (r["p95Branch"] / r["p95Main"] if r["p95Main"] and r["p95Branch"] else None)
        L.append(f"{r['endpoint'].replace('GET ', '')[:26]:<26} {r['nMain']:>5}/{r['nBranch']:<5} "
                 f"{f(r['p50Main']):>5}/{f(r['p50Branch']):<5} {f(r['p95Main']):>5}/{f(r['p95Branch']):<5} "
                 f"{'-' if ratio is None else f'{ratio:.2f}':>5}  {r['verdict']}")
        h = r.get("held")
        if h:
            L.append(f"  held to the {h['asked']} reads main asked before it listened: {_nth(h)}, "
                     f"main/branch: {f(h['msMain'])}/{f(h['msBranch'])} ms ({h['msBranch'] / max(h['msMain'], .1):.2f}x)")
        w = r.get("fewer")
        if w:
            def counts(k):
                return "/".join(str(n) for n in w[k])
            L.append("  asked less often: equal ranks from the top, main/branch: " + ", ".join(
                f"no. {x['rank']} {f(x['msMain'])}/{f(x['msBranch'])} ms ({x['msBranch'] / max(x['msMain'], .1):.2f}x)"
                for x in w["ranks"]) + f"; quickest reads (p10) {w['quick']:.2f}x")
            L.append(f"  reads over {'/'.join(map(str, OVER_MS))} ms: main {counts('overMain')}, "
                     f"branch {counts('overBranch')}")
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
    tree = merged(main_sha, branch_sha)
    _check_port(a.port)
    out = Path(a.out or Path.home() / "e265run" / time.strftime("gate-%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    _snapshot(a, fresh_ok=True)
    print(f"speed check: {a.main} {main_sha[:8]} against it with {a.branch} {branch_sha[:8]} merged, "
          f"{a.minutes:g} min a side, in {out}", flush=True)
    trees = {"main": export(main_sha, out / f"code-{main_sha[:12]}"),
             "branch": export(tree, out / f"code-merged-{tree[:12]}")}
    t0 = time.time()
    checks, pairs = [], []
    for i, order in enumerate((("main", "branch"), ("branch", "main"))):
        sums = {}
        for side in order:
            try:
                sums[side] = replay(trees[side], out / f"check{i + 1}-{side}", a, a.copies if side == "branch" else 0)
                if side == "main":
                    measured(sums[side], a)
            except CouldNotMeasure as e:
                blocks = side == "branch" and isinstance(e, HubDown)
                (out / "gate.json").write_text(json.dumps(
                    {"pass": False if blocks else None, "side": side, "error": str(e)}), encoding="utf-8")
                if not blocks:
                    raise CouldNotMeasure(f"{side}: {e}") from None
                print(f"\nBLOCK: the branch's hub did not run: {e}", flush=True)
                return 1
        pairs.append((sums["main"], sums["branch"]))
        v = judge(*pairs[0], a) if i == 0 else confirm(pairs[0], pairs[1], a)
        checks.append(v)
        print(table(v, "\ncheck 1 (main then branch):" if i == 0 else
                    "\ncheck 2 (branch then main), judged with check 1:"), flush=True)
        if v["pass"]:
            try:
                for p in pairs:
                    still_polls(*p)
            except CouldNotMeasure as e:
                (out / "gate.json").write_text(json.dumps(
                    {"pass": None, "side": "branch", "error": str(e), "checks": checks}, indent=1), encoding="utf-8")
                raise
        if v["pass"] or a.no_rerun:
            break
        if i == 0:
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
    return {"ratio": a.ratio, "floorMs": a.floor_ms, "confirmRatio": a.confirm_ratio, "minN": a.min_n,
            "fewer": a.fewer, "quickRatio": a.quick_ratio, "asked": ASKED,
            "maxMs": a.max_ms, "maxCount": a.max_count, "minutes": a.minutes, "settle": a.settle, "idle": a.idle}


def _blocks(first: tuple, second: tuple, a) -> bool:
    return not judge(*first, a)["pass"] and not confirm(first, second, a)["pass"]


def rates(sums: list, a, samples: int = 4000) -> dict:
    """False alarms over runs of one ref (main against main): run 1 against
    2, 3 against 4, ... as checks; each check with the next as its rerun as
    gates; and, steadier, every ordered pair of runs as a check and random
    sets of four runs as a check and its rerun."""
    pairs = [(sums[i], sums[i + 1]) for i in range(0, len(sums) - 1, 2)]
    checks = [judge(*p, a) for p in pairs]
    gates = sum(_blocks(pairs[k], pairs[k + 1], a) for k in range(len(pairs) - 1))
    n = len(sums)
    allp = [judge(sums[i], sums[j], a) for i in range(n) for j in range(n) if i != j]
    rnd, quads = random.Random(486), []
    if n >= 4:
        quads = [rnd.sample(range(n), 4) for _ in range(samples)]
    qb = sum(_blocks((sums[i], sums[j]), (sums[k], sums[m]), a) for i, j, k, m in quads)
    return {"thresholds": _thresholds(a), "runs": n,
            "checks": len(checks), "checkFails": sum(not c["pass"] for c in checks),
            "gatesInARow": max(0, len(pairs) - 1), "gatesInARowBlocked": gates,
            "allPairs": len(allp), "allPairRerunRate": round(sum(not c["pass"] for c in allp) / max(1, len(allp)), 3),
            "sampledGates": len(quads), "sampledGateBlockRate": round(qb / max(1, len(quads)), 3),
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


def _killed(sig, _frame):
    """A kill or Ctrl-C ends the replay too (replay's except); once."""
    for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(s, signal.SIG_IGN)
    print("could not measure: the check was killed", file=sys.stderr, flush=True)
    sys.exit(2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("main", nargs="?", default="main", help="the base ref (default main)")
    ap.add_argument("branch", nargs="?", help="the ref to check")
    ap.add_argument("--calibrate", type=int, default=0, metavar="N", help="N checks of MAIN against itself")
    ap.add_argument("--judge", nargs="+", metavar="RUN", help="judge saved replay folders: main branch [main2 branch2]")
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
    ap.add_argument("--ratio", type=float, default=1.4, help="a check fails when an endpoint's p95 is over main's times this")
    ap.add_argument("--floor-ms", type=float, default=20, help="... and over main's plus this")
    ap.add_argument("--confirm-ratio", type=float, default=1.45,
                    help="the rerun blocks when the two checks' p95 ratios, averaged geometrically, are over this")
    ap.add_argument("--min-n", type=int, default=100, help="p95 judged only for endpoints asked this often")
    ap.add_argument("--fewer", type=float, default=.65,
                    help="an endpoint asked under this times as often as on main is also judged on equal numbers of slow reads")
    ap.add_argument("--quick-ratio", type=float, default=1.3, help="on such an endpoint, a p10 over main's times this "
                    "makes a p95 over the limit count again")
    ap.add_argument("--max-ms", type=float, default=5000, help="answers over this ...")
    ap.add_argument("--max-count", type=int, default=2, help="... fail when this many on one endpoint, more than main")
    ap.add_argument("--copies", type=int, default=0, choices=(1, 2, 3, 4),
                    help="the branch's hub runs as so many copies behind the front door (#505); main's as it is")
    ap.add_argument("--no-rerun", action="store_true", help="block on the first failed check")
    a = ap.parse_args()
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        if signal.getsignal(sig) != signal.SIG_IGN:     # nohup keeps its meaning
            signal.signal(sig, _killed)
    try:
        if a.judge:
            if len(a.judge) not in (2, 4):
                ap.error("--judge takes 2 replay folders (main, branch) or 4 (and the rerun's main, branch)")
            s = [load(Path(p).parent if p.endswith(".json") else Path(p)) for p in a.judge]
            v = judge(s[0], s[1], a) if len(s) == 2 else (
                judge(s[0], s[1], a) if judge(s[0], s[1], a)["pass"] else confirm((s[0], s[1]), (s[2], s[3]), a))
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
    except Exception:                               # never exit 1 ("blocks") for a fault of the check
        traceback.print_exc()
        print("could not measure: the check itself failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

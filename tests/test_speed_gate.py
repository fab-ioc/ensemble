"""The speed check before a merge (#486): what it blocks and what it lets
through, judged on two replays' summaries (no hub runs here)."""
import own_home  # noqa: F401  (first: this run gets its own home)
import argparse
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import speed_gate as G  # noqa: E402


def opts(**kw):
    a = dict(ratio=1.25, floor_ms=0, confirm_ratio=1.45, min_n=100, max_ms=5000, max_count=2,
             fewer=.65, quick_ratio=1.3, minutes=6, settle=15, idle=60)
    a.update(kw)
    return argparse.Namespace(**a)


def summary(*rows):
    """rows: (endpoint, n, p95, max) or (endpoint, n, p95, max, tail)."""
    return {"requests": sum(r[1] for r in rows),
            "endpoints": [{"endpoint": r[0], "n": r[1], "p50": r[2] / 3, "p95": r[2], "max": r[3],
                           "tail": list(r[4]) if len(r) > 4 else [x for x in [r[3]] if x >= 2000]}
                          for r in rows]}


class Judge(unittest.TestCase):
    def test_same_numbers_pass(self):
        s = summary(("GET /api/room", 400, 100, 900), ("GET /api/sessions", 170, 500, 800))
        self.assertTrue(G.judge(s, s, opts())["pass"])

    def test_a_quarter_slower_p95_fails(self):
        m = summary(("GET /api/room", 400, 100, 900))
        self.assertTrue(G.judge(m, summary(("GET /api/room", 400, 125, 900)), opts())["pass"])
        v = G.judge(m, summary(("GET /api/room", 400, 126, 900)), opts())
        self.assertFalse(v["pass"])
        self.assertIn("GET /api/room", v["fails"][0])

    def test_floor_widens_small_p95s(self):
        m = summary(("GET /api/live", 400, 20, 80))
        b = summary(("GET /api/live", 400, 40, 80))
        self.assertFalse(G.judge(m, b, opts())["pass"])
        self.assertTrue(G.judge(m, b, opts(floor_ms=25))["pass"])

    def test_rare_answers_not_judged_on_p95(self):
        m = summary(("GET /api/inbox", 49, 300, 900))
        b = summary(("GET /api/inbox", 49, 900, 1500))
        v = G.judge(m, b, opts())
        self.assertTrue(v["pass"])
        self.assertFalse(v["rows"][0]["judged"])

    def test_a_slow_branch_asked_less_often_is_judged(self):
        m = summary(("GET /api/room", 400, 100, 900))
        b = summary(("GET /api/room", 90, 4800, 4900))
        self.assertFalse(G.judge(m, b, opts())["pass"])
        self.assertFalse(G.confirm((m, b), (m, b), opts())["pass"])
        self.assertTrue(G.judge(b, m, opts())["pass"])       # main's count decides

    def test_a_poll_the_branch_never_asks_is_named(self):
        m = summary(("GET /api/room", 400, 100, 900))
        v = G.judge(m, summary(), opts())
        self.assertEqual(v["rows"][0]["verdict"], "not asked on the branch")
        self.assertIn("not asked", G.table(v, ""))

    def test_two_answers_over_5s_fail(self):
        m = summary(("GET /api/inbox", 49, 300, 4000))
        v = G.judge(m, summary(("GET /api/inbox", 49, 300, 5600, [5200, 5600])), opts())
        self.assertFalse(v["pass"])
        self.assertIn("2 answers over 5 s (main 0)", v["fails"][0])

    def test_one_answer_over_5s_is_noise(self):
        # Calibration (#486): main alone has one answer over 5 s in 8 runs of 40.
        m = summary(("GET /api/inbox", 49, 300, 4000))
        v = G.judge(m, summary(("GET /api/inbox", 49, 300, 5200)), opts())
        self.assertTrue(v["pass"])
        self.assertIn("within noise", v["rows"][0]["verdict"])

    def test_slow_on_main_too_is_the_baseline(self):
        m = summary(("GET /api/inbox", 49, 300, 6000, [5500, 6000]))
        v = G.judge(m, summary(("GET /api/inbox", 49, 300, 7000, [5100, 7000])), opts())
        self.assertTrue(v["pass"])

    def test_a_new_slow_endpoint_fails(self):
        m = summary(("GET /api/room", 400, 100, 900))
        b = summary(("GET /api/room", 400, 100, 900), ("GET /api/new", 3, 10, 5100, [5100, 5100]))
        self.assertFalse(G.judge(m, b, opts())["pass"])

    def test_external_endpoints_not_judged(self):
        m = summary(("GET /api/update-check", 2, 100, 100))
        b = summary(("GET /api/update-check", 2, 100, 9000, [9000, 9000]))
        self.assertTrue(G.judge(m, b, opts())["pass"])

    def test_table_lists_judged_rows(self):
        m = summary(("GET /api/room", 400, 100, 900), ("GET /api/inbox", 49, 300, 900))
        t = G.table(G.judge(m, m, opts()), "check 1:")
        self.assertIn("/api/room ", t)
        self.assertNotIn("/api/inbox", t)
        self.assertTrue(t.endswith("PASS"))


class AskedLess(unittest.TestCase):
    """An endpoint the branch asks much less often (#514): judged with the
    tool's own defaults on made-up reads, as one check and with its rerun."""
    SLOW = [150 + 5 * i for i in range(40)]              # main: 400 reads, 40 of them slow
    MAIN = [10 + i / 10 for i in range(360)] + SLOW

    def reads(self, ms, endpoint="GET /api/room"):
        ms = sorted(ms)
        return {"endpoints": [{"endpoint": endpoint, "n": len(ms), "p50": ms[len(ms) // 2], "tail": [],
                               "p95": G.perf_po_chat.pct(ms, .95), "max": ms[-1], "times": ms}]}

    def verdicts(self, branch, main=None, **kw):
        a = opts(ratio=1.4, floor_ms=20, **kw)
        pair = (self.reads(main or self.MAIN), self.reads(branch))
        one, two = G.judge(*pair, a), G.confirm(pair, pair, a)
        self.assertEqual(one["pass"], two["pass"])
        return one, two

    # Fewer quick reads and the slow ones all still there; the p95 alone would fail it.
    QUICK_GONE = MAIN[:360:3] + SLOW

    def test_halved_with_the_same_slow_reads_passes(self):
        main = self.MAIN[:380] + [x * 3 for x in self.MAIN[380:]]
        branch = main[:360:3] + main[360:]
        for v in self.verdicts(branch, main):
            self.assertTrue(v["pass"])
            row = v["rows"][0]
            self.assertGreater(row["p95Branch"], 1.45 * row["p95Main"])
            for x in row["fewer"]["ranks"][:2]:
                self.assertAlmostEqual(x["msMain"], x["msBranch"], delta=1)
            self.assertIn("asked less often", row["verdict"])
        for v in self.verdicts(branch, main, fewer=0):   # without the rule: blocked
            self.assertFalse(v["pass"])

    def test_halved_and_each_read_slower_fails(self):
        for v in self.verdicts([x * 2 for x in self.MAIN[::2]]):
            self.assertFalse(v["pass"])
            self.assertGreater(v["rows"][0]["fewer"]["quick"], 1.3)

    def test_equal_ranks_alone_would_let_a_slower_branch_through(self):
        # Half of every kind of read, each 1.6 times slower, a steep tail.
        main = [20] * 300 + [100 * 1.03 ** i for i in range(100)]
        branch = [x * 1.6 for x in main[1::2]]
        for v in self.verdicts(branch, main):
            for x in v["rows"][0]["fewer"]["ranks"]:
                self.assertLess(x["msBranch"], 1.4 * x["msMain"])
            self.assertFalse(v["pass"])
        for v in self.verdicts(branch, main, quick_ratio=9):
            self.assertTrue(v["pass"])

    def test_quick_ones_gone_and_the_slow_ones_slower_fails(self):
        branch = self.MAIN[:360:3] + [x * 2 for x in self.SLOW]
        for v in self.verdicts(branch):
            self.assertLess(v["rows"][0]["fewer"]["quick"], 1.3)
            self.assertFalse(v["pass"])

    def test_quick_ones_gone_and_the_middle_ones_slower_fails(self):
        # The slowest 25 are the same, the 50 after them 40 ms slower.
        main = [10 + i / 10 for i in range(325)] + [60] * 50 + [100] * 5 + [400] * 20
        branch = main[:325:3] + [100] * 50 + main[375:]
        for v in self.verdicts(branch, main):
            f = v["rows"][0]["fewer"]
            self.assertAlmostEqual(f["ranks"][0]["msMain"], f["ranks"][0]["msBranch"])
            self.assertLess(f["quick"], 1.3)
            self.assertFalse(v["pass"])
            self.assertIn("equal numbers of slow reads too: no. 41", v["fails"][0])
        with mock.patch.object(G, "DEPTHS", (.05,)):         # main's p95 rank alone misses it
            for v in self.verdicts(branch, main):
                self.assertTrue(v["pass"])

    def test_the_floor_holds_at_equal_ranks(self):
        # The middle reads 1.75 times slower, but only 15 ms.
        main = self.reads([10] * 300 + [20] * 75 + [100] * 5 + [400] * 20)
        branch = self.reads([10] * 100 + [35] * 75 + [100] * 5 + [400] * 20)
        for floor, passes in ((20, True), (10, False)):
            a = opts(ratio=1.4, floor_ms=floor)
            self.assertEqual(G.judge(main, branch, a)["pass"], passes)
            self.assertEqual(G.confirm((main, branch), (main, branch), a)["pass"], passes)

    def test_a_rank_deeper_than_the_branchs_reads_is_left_out(self):
        row = lambda n: self.reads([10] * n)["endpoints"][0]  # noqa: E731
        self.assertEqual([x["rank"] for x in G._fewer(row(1000), row(150), opts())["ranks"]], [51, 101])
        self.assertIsNone(G._fewer(row(2200), row(100), opts()))

    def test_asked_as_often_or_more_is_judged_as_before(self):
        most = self.MAIN[::4] + self.MAIN[1::4] + self.MAIN[2::4]  # 0.75 of main's reads
        for reads in (self.MAIN, self.MAIN * 2, most):
            for times, passes in ((1, True), (1.6, False)):
                branch = [x * times for x in reads]
                self.assertEqual(self.verdicts(branch), self.verdicts(branch, fewer=0))
                for v in self.verdicts(branch):
                    self.assertNotIn("fewer", v["rows"][0])
                    self.assertEqual(v["pass"], passes)

    def test_very_few_left_is_judged_on_p95_alone(self):
        main = self.MAIN[:380] + [x * 3 for x in self.MAIN[380:]]
        for v in self.verdicts(main[:360:8] + main[360:], main):   # 85 reads, the same slow ones
            self.assertNotIn("fewer", v["rows"][0])
            self.assertFalse(v["pass"])
        few = self.reads(self.MAIN[::5])                           # main under min-n: not judged
        self.assertFalse(G.judge(few, self.reads([500] * 40), opts())["rows"][0]["judged"])

    def test_only_one_check_asked_less_is_judged_on_p95_alone(self):
        a = opts(ratio=1.4, floor_ms=20)
        main, less = self.reads(self.MAIN), self.reads(self.MAIN[:360:3] + [x * 1.3 for x in self.SLOW])
        often = self.reads([x * 1.6 for x in self.MAIN])
        v = G.confirm((main, less), (main, often), a)
        self.assertNotIn("fewer", v["rows"][0])
        self.assertFalse(v["pass"])

    def test_the_table_shows_both_figures_and_the_counts(self):
        one, two = self.verdicts(self.QUICK_GONE)
        t = G.table(one, "")
        self.assertIn("no. 21 245/245 ms (1.00x), no. 41 46/46 ms (1.00x), no. 81 ", t)
        self.assertIn("; quickest reads (p10) ", t)
        self.assertIn("reads over 100/140/200 ms: main 40/40/29, branch 40/40/29", t)
        self.assertIn("main 80/80/58, branch 80/80/58", G.table(two, ""))
        same = G.table(self.verdicts(self.MAIN)[0], "")
        self.assertNotIn("asked less often", same)


class HeldToBefore(unittest.TestCase):
    """An endpoint main itself asks less often since it listens (ASKED, #490)
    is held to the read its p95 was before: the 22nd slowest of chat reads."""
    reads, verdicts = AskedLess.reads, AskedLess.verdicts
    # 240 reads: 200 quick, 26 of 70 to 120 ms, 14 of 150 to 280 (the p95 is the 13th slowest).
    MIDDLE = [70 + 2 * i for i in range(26)]
    TOP = [150 + 10 * i for i in range(14)]
    MAIN = [10 + i / 5 for i in range(200)] + MIDDLE + TOP
    # The middling reads 1.6 times slower, the slowest and so the p95 hardly.
    SLOWER = MAIN[:200] + [x * 1.6 for x in MIDDLE] + [x + 30 for x in TOP]

    def without(self, branch, main=None, **kw):
        with mock.patch.dict(G.ASKED, clear=True):
            return self.verdicts(branch, main, **kw)

    def test_a_slower_chat_read_the_p95_misses_fails(self):
        for v in self.without(self.SLOWER):
            self.assertTrue(v["pass"])
        one, two = self.verdicts(self.SLOWER)
        for v in (one, two):
            self.assertEqual([f.split(":")[0] for f in v["fails"]], ["GET /api/room"])
            self.assertIn("no. 22 from the top", v["fails"][0])
            self.assertNotIn("p95 1", v["fails"][0])
            self.assertEqual((v["rows"][0]["held"]["asked"], v["rows"][0]["held"]["rank"]), (430, 22))
        self.assertIn("held to the 430 reads main asked before it listened: no. 22 from the top, "
                      "main/branch: 106/170 ms (1.60x)", G.table(two, ""))

    def test_every_read_slower_fails_and_the_p95_still_counts(self):
        for v in self.verdicts([x * 1.6 for x in self.MAIN]):
            self.assertIn("p95 ", v["fails"][0])
            self.assertIn("no. 22 from the top", v["fails"][0])
        only_top = self.MAIN[:226] + [x * 1.6 for x in self.TOP]    # does not move the 22nd
        for v in self.verdicts(only_top):
            self.assertFalse(v["pass"])
            self.assertNotIn("no. 22", v["fails"][0])

    def test_main_against_itself_passes(self):
        rnd = random.Random(515)
        for _ in range(50):
            again = [x * rnd.uniform(.85, 1.15) for x in rnd.sample(self.MAIN, 230)]
            for v in self.verdicts(again) + self.verdicts(self.MAIN, again):
                self.assertTrue(v["pass"], v["fails"])
                self.assertIn("held", v["rows"][0])

    def test_no_stored_count_is_judged_as_before(self):
        a = opts(ratio=1.4, floor_ms=20)
        ep = "GET /api/room/channel"
        pair = self.reads(self.MAIN, ep), self.reads(self.SLOWER, ep)
        one, two = G.judge(*pair, a), G.confirm(pair, pair, a)
        with mock.patch.dict(G.ASKED, clear=True):
            self.assertEqual((one, two), (G.judge(*pair, a), G.confirm(pair, pair, a)))
        self.assertTrue(one["pass"] and two["pass"])
        self.assertNotIn("held", one["rows"][0])

    def test_a_main_that_asks_as_often_as_then_is_judged_as_before(self):
        main = AskedLess.MAIN + [12] * 27                           # 427 reads, the fewest it asked then
        for branch in (main, [x * 1.6 for x in main], main[:360:3] + main[360:]):
            self.assertEqual(self.verdicts(branch, main), self.without(branch, main))

    def test_a_branch_that_asks_more_often_is_judged_on_its_speed(self):
        often = self.MAIN + self.MAIN[::2]                          # 1.5 times the reads, none slower
        for v in self.verdicts(often):
            self.assertTrue(v["pass"], v["fails"])
            self.assertEqual((v["rows"][0]["held"]["rank"], v["rows"][0]["held"]["rankBranch"]), (22, 33))
            self.assertIn("no. 22 (the branch's no. 33) from the top", G.table(v, ""))
        for v in self.verdicts([x * 1.6 for x in often]):
            self.assertIn("no. 22 (the branch's no. 33) from the top", v["fails"][0])

    def test_a_main_that_asks_300_times_is_held_too(self):
        """Since #494 main asks about 300 times: more than half of what it did."""
        more = [15 + i / 10 for i in range(60)]
        for v in self.verdicts(self.SLOWER + more, self.MAIN + more):
            self.assertIn("no. 22 from the top", v["fails"][0])

    def test_the_floor_holds(self):
        main = [x / 4 for x in self.MAIN]                           # no. 22: 27 ms
        for v in self.verdicts([x / 4 for x in self.SLOWER], main):
            self.assertTrue(v["pass"])

    def test_the_two_checks_are_averaged_and_must_both_have_it(self):
        a = opts(ratio=1.4, floor_ms=20)
        main, slower = self.reads(self.MAIN), self.reads(self.SLOWER)
        self.assertTrue(G.confirm((main, slower), (main, main), a)["pass"])
        old = self.reads(AskedLess.MAIN + [12] * 27)
        self.assertNotIn("held", G.confirm((main, slower), (old, old), a)["rows"][0])

    def test_too_few_reads_and_shorter_replays(self):
        a = opts()
        row = {"times": self.MAIN}
        self.assertIsNone(G._held("GET /api/room", row, {"times": self.MAIN[-21:]}, a))
        self.assertEqual(G._held("GET /api/room", row, {"times": self.MAIN[-22:]}, a)["rank"], 22)
        self.assertEqual(G._held("GET /api/room", {"times": self.MAIN[:120]}, row, opts(minutes=3))["rank"], 12)


class Confirm(unittest.TestCase):
    """A failed check blocks only when it and its rerun together show it."""
    def room(self, p95, tail=()):
        return summary(("GET /api/room", 400, p95, 900, list(tail)))

    def test_rerun_that_passes_cancels(self):
        v = G.confirm((self.room(100), self.room(150)), (self.room(100), self.room(110)), opts())
        self.assertTrue(v["pass"])           # sqrt(1.5 * 1.1) = 1.28

    def test_both_slower_blocks(self):
        v = G.confirm((self.room(100), self.room(160)), (self.room(100), self.room(140)), opts())
        self.assertFalse(v["pass"])          # sqrt(1.6 * 1.4) = 1.50
        self.assertIn("1.50x", v["fails"][0])
        self.assertEqual(v["rows"][0]["ratio"], 1.5)

    def test_floor_holds_on_small_endpoints(self):
        v = G.confirm((self.room(10), self.room(20)), (self.room(10), self.room(20)), opts(floor_ms=20))
        self.assertTrue(v["pass"])           # twice as slow, but 10 ms

    def test_slow_answers_must_repeat(self):
        slow = self.room(100, [5500, 6000])
        self.assertTrue(G.confirm((self.room(100), slow), (self.room(100), self.room(100)), opts())["pass"])
        self.assertFalse(G.confirm((self.room(100), slow), (self.room(100), slow), opts())["pass"])


class Rates(unittest.TestCase):
    def test_counts(self):
        ok = summary(("GET /api/room", 400, 100, 900))
        slow = summary(("GET /api/room", 400, 200, 900))
        # Checks: (ok, ok) pass, (ok, slow) fail, (ok, slow) fail, (ok, ok) pass.
        r = G.rates([ok, ok, ok, slow, ok, slow, ok, ok], opts())
        self.assertEqual((r["checks"], r["checkFails"]), (4, 2))
        # In a row: 1+2 (first passes), 2+3 (both 2x: blocks), 3+4 (rerun 1.0: sqrt 2 = 1.41, passes).
        self.assertEqual((r["gatesInARow"], r["gatesInARowBlocked"]), (3, 1))
        self.assertEqual(r["sampledGates"], 4000)
        self.assertTrue(0 < r["sampledGateBlockRate"] < 1)

    def test_same_runs_never_block(self):
        ok = summary(("GET /api/room", 400, 100, 900))
        r = G.rates([ok] * 6, opts())
        self.assertEqual((r["checkFails"], r["allPairRerunRate"], r["sampledGateBlockRate"]), (0, 0, 0))


class Refs(unittest.TestCase):
    def test_unknown_ref_cannot_be_measured(self):
        with self.assertRaises(G.CouldNotMeasure):
            G.resolve("no-such-ref-486")

    def test_reserved_ports_refused(self):
        for port in (8765, 8799):
            with self.assertRaises(G.CouldNotMeasure):
                G._check_port(port)


FAKE = """
import json, os, sys
from pathlib import Path
arg = lambda k: sys.argv[sys.argv.index(k) + 1]
out = Path(arg("--out")); side = out.name.split("-")[1]; mode = os.environ["FAKE_" + side.upper()]
if mode == "port": sys.exit("port 8794 is taken")
if mode == "down": print("the hub stopped"); sys.exit(3)
n, p95 = (1, 10) if mode == "empty" else (400, 200 if mode == "slow" else 100)
if mode == "quiet": n = 3
eps = [{"endpoint": "GET /api/" + e, "n": n, "p50": 30, "p95": p95, "max": 300} for e in ("room", "sessions")]
(out / "summary.json").write_text(json.dumps({"requests": 2 * n, "endpoints": eps, "driverExit": int(mode == "nopage")}))
(out / "requests.jsonl").write_text("")
sys.exit(1)
"""


class Gate(unittest.TestCase):
    """The whole check with a stand-in replay: what each side's fate exits."""
    def run_gate(self, main="ok", branch="ok"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        (out / "fake.py").write_text(FAKE)
        argv = ["speed_gate.py", "main", "branch", "--out", str(out / "run")]
        with mock.patch.multiple(G, REPLAY=out / "fake.py", _snapshot=mock.DEFAULT, _check_port=mock.DEFAULT,
                                 resolve=lambda r: r, merged=lambda m, b: "tree", export=lambda sha, d: d), \
                mock.patch.dict(os.environ, FAKE_MAIN=main, FAKE_BRANCH=branch), \
                mock.patch.object(G.signal, "signal"), \
                mock.patch.object(sys, "argv", argv), mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            code = G.main()
        return code, json.loads((out / "run" / "gate.json").read_text())

    def test_same_passes_and_slow_blocks(self):
        code, g = self.run_gate()
        self.assertEqual((code, g["pass"], len(g["checks"])), (0, True, 1))
        code, g = self.run_gate(branch="slow")
        self.assertEqual((code, g["pass"], len(g["checks"])), (1, False, 2))

    def test_the_branchs_hub_down_blocks(self):
        code, g = self.run_gate(branch="down")
        self.assertEqual((code, g["pass"], g["error"]), (1, False, "the hub stopped"))

    def test_faults_of_the_check_do_not_block(self):
        for main, branch, why in (("ok", "port", "port 8794 is taken"), ("ok", "nopage", "did not run to its end"),
                                  ("down", "ok", "the hub stopped"), ("empty", "empty", "asked too little"),
                                  ("nopage", "ok", "did not run to its end"),
                                  ("ok", "quiet", "almost stopped asking")):
            with self.subTest(main=main, branch=branch):
                code, g = self.run_gate(main, branch)
                self.assertEqual((code, g["pass"]), (2, None))
                self.assertIn(why, g["error"])


class Load(unittest.TestCase):
    def test_a_request_never_answered_counts(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / "summary.json").write_text(json.dumps({"requests": 1, "endpoints": []}))
            (out / "requests.jsonl").write_text("")
            (out / "page.jsonl").write_text("".join(json.dumps(
                {"at": at, "m": "GET", "p": "/api/room", "q": "", "ms": None, "open": True, "endAt": 60}) + "\n"
                for at in (10, 20, 59)))
            s = G.load(out)
        self.assertEqual(s["endpoints"][0]["tail"], [40000, 50000])
        self.assertFalse(G.judge(summary(("GET /api/room", 400, 100, 900)), s, opts())["pass"])

    def replay(self, ats, *steps):
        """A replay whose /api/room requests at ``ats`` got no answer by its end, 360 s."""
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / "summary.json").write_text(json.dumps(
                {"requests": 1, "endpoints": summary(("GET /api/room", 200, 100, 900))["endpoints"]}))
            (out / "requests.jsonl").write_text("")
            (out / "steps.jsonl").write_text("".join(json.dumps(s) + "\n" for s in (
                {"at": 2, "do": "open", "ok": True}, {"at": 200, "do": "reload"}, *steps)))
            (out / "page.jsonl").write_text("".join(json.dumps(
                {"at": at, "m": "GET", "p": "/api/room", "q": "", "ms": None, "open": True, "endAt": 360}) + "\n"
                for at in ats))
            return G.load(out)

    def test_a_poll_the_reload_cut_off_does_not(self):
        # Before the reload, by the old page 13 ms after it (calibration run 22), after it.
        s = self.replay((199.993, 200.013, 350), {"at": 201.45, "do": "open", "ok": True}, {"at": 300, "do": "thread"})
        self.assertEqual((s["endpoints"][0]["tail"], s["drawn"]), ([10000], True))

    def test_a_request_that_hangs_around_the_reload_counts(self):
        main = summary(("GET /api/room", 400, 100, 900))
        after, drawn = (201.5, 210, 220, 230), {"at": 202, "do": "open", "ok": True}
        for why, ats, steps, shown in (
                ("the chat is never drawn", after, ({"at": 321, "do": "open", "ok": False},), False),
                ("opening it threw", after, ({"at": 321, "do": "reload-error", "error": "x"},), False),
                ("hung before the reload", (50, 100, 150), (drawn,), True)):
            with self.subTest(why):
                s = self.replay(ats, *steps)
                self.assertFalse(G.judge(main, s, opts())["pass"])
                self.assertEqual(s["drawn"], shown)

    def test_a_board_that_listens_asks_its_lists_less_but_not_never(self):
        main = summary(("GET /api/room", 400, 100, 900), ("GET /api/sessions", 140, 100, 900))
        room = ("GET /api/room", 380, 100, 900)
        G.still_polls(main, summary(room, ("GET /api/sessions", 40, 100, 900)))
        G.still_polls(summary(("GET /api/room", 400, 100, 900), ("GET /api/sessions", 9, 100, 900)),
                      summary(room, ("GET /api/sessions", 9, 100, 900)))
        with self.assertRaisesRegex(G.CouldNotMeasure, "GET /api/sessions 6 "):     # its page loads only
            G.still_polls(main, summary(room, ("GET /api/sessions", 6, 100, 900)))
        with self.assertRaisesRegex(G.CouldNotMeasure, "GET /api/sessions 0 "):
            G.still_polls(main, summary(room))

    def test_a_chat_that_listens_asks_less_but_not_never(self):
        lists = ("GET /api/sessions", 40, 100, 900)
        for n in (430, 228):            # a main from before the chat listened, and since
            main = summary(("GET /api/room", n, 100, 900), lists)
            G.still_polls(main, summary(("GET /api/room", 200, 100, 900), lists))
            with self.assertRaisesRegex(G.CouldNotMeasure, "GET /api/room 35 "):     # it hears nothing
                G.still_polls(main, summary(("GET /api/room", 35, 100, 900), lists))

    def test_a_chat_not_drawn_after_the_reload_is_no_pass(self):
        main = summary(("GET /api/room", 400, 100, 900), ("GET /api/sessions", 140, 100, 900))
        for steps in ((), ({"at": 321, "do": "open", "ok": False},)):
            s = {**main, "drawn": self.replay((), *steps)["drawn"]}
            with self.assertRaisesRegex(G.CouldNotMeasure, "branch's page did not show"):
                G.still_polls(main, s)
            with self.assertRaisesRegex(G.CouldNotMeasure, "main's page did not show"):
                G.measured(s, opts())


class Merged(unittest.TestCase):
    """The branch is measured as main will be with it merged."""
    def test_merge_and_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=d,
                                      capture_output=True, text=True, check=True).stdout.strip()

            def commit(name, text):
                (Path(d) / name).write_text(text)
                git("add", ".")
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")
            git("init", "-q")
            base = commit("a", "1")
            main = commit("b", "main")
            git("checkout", "-q", base)
            branch = commit("c", "branch")
            git("checkout", "-q", base)
            clash = commit("b", "other")
            with mock.patch.object(G, "ROOT", Path(d)):
                tree = G.merged(main, branch)
                self.assertEqual(git("ls-tree", "--name-only", tree).split(), ["a", "b", "c"])
                with self.assertRaisesRegex(G.CouldNotMeasure, "conflicts"):
                    G.merged(main, clash)


class CouldNotRun(unittest.TestCase):
    """A fault of the check exits 2, never 1 (which blocks the merge)."""
    def exit_of(self, error):
        argv = ["speed_gate.py", "main", "branch"]
        with mock.patch.object(G, "gate", side_effect=error), mock.patch.object(sys, "argv", argv), \
                mock.patch("sys.stderr"):
            return G.main()

    def test_faults_exit_2(self):
        self.assertEqual(self.exit_of(G.CouldNotMeasure("x")), 2)
        self.assertEqual(self.exit_of(OSError("disk full")), 2)

    def test_stop_ends_the_replay_and_what_it_started(self):
        # A parent that ends on the kill, its child ("the hub") that ignores it.
        code = ("import subprocess,sys,time\n"
                "c = subprocess.Popen([sys.executable, '-c', 'import signal,time;"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(60)'])\n"
                "print(c.pid, flush=True); time.sleep(60)")
        p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, start_new_session=True)
        lines = {p.stdout.readline().strip(), p.stdout.readline().strip()}   # child's pid, child ready
        G._stop(p)
        self.assertIsNotNone(p.returncode)
        self.assertEqual(p.stdout.read(), "")                # end of file: the child is gone too
        p.stdout.close()
        self.assertEqual(len(lines), 2)

    def test_a_killed_check_takes_its_replay_down(self):
        with tempfile.TemporaryDirectory() as d:
            out, fake = Path(d), Path(d) / "fake.py"
            fake.write_text("import os, sys, time\nfrom pathlib import Path\n"
                            f"Path({str(out / 'pid')!r}).write_text(str(os.getpid()))\ntime.sleep(60)\n")
            code = (f"import sys; sys.path.insert(0, {str(Path(G.__file__).parent)!r})\n"
                    f"import speed_gate as G\nfrom pathlib import Path\nG.REPLAY = Path({str(fake)!r})\n"
                    "G._snapshot = G._check_port = lambda *a, **k: None\nG.resolve = lambda r: r\n"
                    "G.merged = lambda m, b: 'tree'\nG.export = lambda s, d: d\n"
                    f"sys.argv = ['speed_gate.py', 'main', 'branch', '--out', {str(out / 'run')!r}]\nsys.exit(G.main())")
            p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(p.kill)
            end = time.time() + 20
            while time.time() < end and not ((out / "pid").exists() and (out / "pid").read_text()):
                time.sleep(.05)
            pid = int((out / "pid").read_text())
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(20), 2)
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)


if __name__ == "__main__":
    unittest.main()

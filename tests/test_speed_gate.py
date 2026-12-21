"""The speed check before a merge (#486): what it blocks and what it lets
through, judged on two replays' summaries (no hub runs here)."""
import argparse
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import speed_gate as G  # noqa: E402


def opts(**kw):
    a = dict(ratio=1.25, floor_ms=0, min_n=100, max_ms=5000, max_count=2, minutes=6, settle=15, idle=60)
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

    def test_both_sides_need_the_count(self):
        m = summary(("GET /api/room", 400, 100, 900))
        b = summary(("GET /api/room", 99, 900, 900))
        self.assertTrue(G.judge(m, b, opts())["pass"])

    def test_two_answers_over_5s_fail(self):
        m = summary(("GET /api/inbox", 49, 300, 4000))
        v = G.judge(m, summary(("GET /api/inbox", 49, 300, 5600, [5200, 5600])), opts())
        self.assertFalse(v["pass"])
        self.assertIn("2 answers over 5 s (main 0)", v["fails"][0])

    def test_one_answer_over_5s_is_noise(self):
        # Calibration (#486): main alone has one answer over 5 s in 12 runs of 40.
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
        self.assertIn("GET /api/room", t)
        self.assertNotIn("/api/inbox", t)
        self.assertTrue(t.endswith("PASS"))


class Rates(unittest.TestCase):
    def test_pairs_and_reruns(self):
        ok = summary(("GET /api/room", 400, 100, 900))
        slow = summary(("GET /api/room", 400, 200, 900))
        # Checks: (ok, ok) pass, (ok, slow) fail, (ok, slow) fail, (ok, ok) pass.
        r = G.rates([ok, ok, ok, slow, ok, slow, ok, ok], opts())
        self.assertEqual((r["checks"], r["checkFails"]), (4, 2))
        # Gates: checks 1+2 (pass first: no block), 3+4 (fail, then pass: no block).
        self.assertEqual((r["gates"], r["gateBlocks"]), (2, 0))
        r = G.rates([ok, slow, ok, slow], opts())
        self.assertEqual((r["gates"], r["gateBlocks"]), (1, 1))


class Refs(unittest.TestCase):
    def test_unknown_ref_cannot_be_measured(self):
        with self.assertRaises(G.CouldNotMeasure):
            G.resolve("no-such-ref-486")

    def test_reserved_ports_refused(self):
        for port in (8765, 8799):
            with self.assertRaises(G.CouldNotMeasure):
                G._check_port(port)


if __name__ == "__main__":
    unittest.main()

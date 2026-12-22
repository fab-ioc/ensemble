"""The app's own update check asks GitHub anonymously: when GitHub's limit on
anonymous calls is reached (403 rate limit exceeded, or 429), the check fails
gracefully and says so, with when to try again (#480)."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import http.server
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app_update  # noqa: E402
import dashboard  # noqa: E402


class _Feed(http.server.BaseHTTPRequestHandler):
    status = 403
    headers_out: dict = {}
    body = b""

    def do_GET(self):  # noqa: N802
        self.send_response(self.status)
        for k, v in self.headers_out.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


class RateLimitTest(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Feed)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = f"http://127.0.0.1:{self.server.server_port}/releases"
        env = mock.patch.dict(os.environ, {"ENSEMBLE_RELEASES_URL": url})
        env.start()
        self.addCleanup(env.stop)

    def answer(self, status, headers, body=b""):
        _Feed.status, _Feed.headers_out, _Feed.body = status, headers, body
        return app_update.check("1.0.0", "linux-x64")

    def test_a_403_rate_limit_says_so_with_when_to_try_again(self):
        reset = int(time.time()) + 17 * 60 - 5
        got = self.answer(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)},
                          b'{"message": "API rate limit exceeded for 203.0.113.9."}')
        self.assertFalse(got["available"])
        self.assertEqual(got["reason"], "rate_limited")
        self.assertEqual(got["kind"], "release")
        self.assertEqual(got["currentVersion"], "1.0.0")
        self.assertEqual(got["message"],
                         "GitHub is limiting update checks from this network for now; "
                         "try again in 17 minutes.")
        self.assertEqual(got["retryAt"], reset)

    def test_the_body_alone_is_enough_and_no_reset_says_later(self):
        got = self.answer(403, {}, b'{"message": "API rate limit exceeded"}')
        self.assertEqual(got["reason"], "rate_limited")
        self.assertTrue(got["message"].endswith("try again later."))
        self.assertIsNone(got["retryAt"])

    def test_a_429_with_retry_after(self):
        got = self.answer(429, {"Retry-After": "30"})
        self.assertEqual(got["reason"], "rate_limited")
        self.assertTrue(got["message"].endswith("try again in 1 minute."))

    def test_another_403_is_an_error_not_a_limit(self):
        got = self.answer(403, {"X-RateLimit-Remaining": "41"}, b'{"message": "Forbidden"}')
        self.assertFalse(got["available"])
        self.assertEqual(got["reason"], "error: HTTPError")
        self.assertNotIn("message", got)

    def test_a_404_is_an_error(self):
        self.assertEqual(self.answer(404, {})["reason"], "error: HTTPError")

    def test_the_page_reads_the_wait_from_now_not_from_the_check(self):
        cached = {"available": False, "reason": "rate_limited", "kind": "release",
                  "message": "... try again in 17 minutes.", "retryAt": int(time.time()) + 5 * 60 - 5}
        with mock.patch.object(dashboard, "load_settings", lambda: {}):
            got = dashboard.update_check_view(cached)
        self.assertTrue(got["message"].endswith("try again in 5 minutes."), got["message"])
        self.assertEqual(cached["message"], "... try again in 17 minutes.")   # the cache is not changed

    def test_a_rate_limited_check_is_cached_until_the_limit_lifts(self):
        retry = time.time() + 120
        limited = {"available": False, "reason": "rate_limited", "kind": "release", "retryAt": retry,
                   "message": "m"}
        calls = []

        def check():
            calls.append(1)
            return limited
        with mock.patch.object(dashboard.app_version, "packaged", lambda: True), \
                mock.patch.object(dashboard.app_update, "check", check), \
                mock.patch.object(dashboard, "_UPDATE_CHECK_CACHE", None):
            dashboard.check_for_update(force=True)
            dashboard.check_for_update()
            self.assertEqual(len(calls), 1)             # cached while the limit holds
            stamp = dashboard._UPDATE_CHECK_CACHE[0]
            self.assertAlmostEqual(stamp + dashboard._UPDATE_CHECK_TTL, retry, delta=1)
            with mock.patch.object(dashboard.time, "time", lambda: retry + 1):
                dashboard.check_for_update()
            self.assertEqual(len(calls), 2)             # asked again once it lifts
            # Another failure keeps the usual 30 minutes.
            limited = {"available": False, "reason": "error: HTTPError"}
            dashboard.check_for_update(force=True)
            self.assertAlmostEqual(dashboard._UPDATE_CHECK_CACHE[0], time.time(), delta=5)

    def test_the_page_shows_the_words(self):
        js = (ROOT / "static" / "whatsnew.js").read_text(encoding="utf-8")
        self.assertIn("r === 'rate_limited' && got.message ? String(got.message)", js)


if __name__ == "__main__":
    unittest.main()

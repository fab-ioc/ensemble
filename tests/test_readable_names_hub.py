"""The hub's side of readable names (issue 79 step 2): /api/dir's entries
carry ``title`` when the readable name differs, never inside a git checkout;
/api/files/names answers a batch; /api/file/version carries the title, new
after a save; the Documents list carries ``readable`` and ``ref``."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard  # noqa: E402
import project_docs  # noqa: E402
import readable_names  # noqa: E402


class HubNames(unittest.TestCase):
    def setUp(self):
        readable_names.forget()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = Path(self._tmp.name) / "Documents"
        self.d.mkdir()
        p = mock.patch.object(dashboard, "workspace_access_ok",
                              lambda path: str(path).startswith(self._tmp.name))
        p.start()
        self.addCleanup(p.stop)
        (self.d / "ED-24-slack-channel-per-shared-initiative.md").write_text(
            "# A Slack channel per shared initiative\n", encoding="utf-8")
        (self.d / "ED-24-no-heading.md").write_text("plain\n", encoding="utf-8")
        (self.d / "#166 Tool icons.md").write_text("plain\n", encoding="utf-8")
        (self.d / "ED-447-look.html").write_text("<title>The look</title>", encoding="utf-8")
        (self.d / "notes.py").write_text("# x\n", encoding="utf-8")
        (self.d / "ED-447-readable-file-names").mkdir()
        repo = Path(self._tmp.name) / "task" / "repo"
        (repo / "docs").mkdir(parents=True)
        (repo / ".git").write_text("gitdir: /nowhere\n", encoding="utf-8")
        (repo / "README.md").write_text("# Ensemble\n", encoding="utf-8")
        (repo / "docs" / "plan-notes.md").write_text("# The plan\n", encoding="utf-8")
        self.repo = repo

    def test_list_dir_titles(self):
        code, res = dashboard.list_dir(str(self.d))
        self.assertEqual(code, 200)
        by = {e["name"]: e for e in res["entries"]}
        self.assertEqual(by["ED-24-slack-channel-per-shared-initiative.md"]["title"],
                         "A Slack channel per shared initiative")
        self.assertEqual(by["ED-24-no-heading.md"]["title"], "ED-24 no heading")
        self.assertEqual(by["ED-447-look.html"]["title"], "The look")
        self.assertEqual(by["ED-447-readable-file-names"]["title"], "ED-447 readable file names")
        self.assertNotIn("title", by["#166 Tool icons.md"])
        self.assertNotIn("title", by["notes.py"])
        for e in res["entries"]:
            self.assertNotIn("_ns", e)

    def _within(self, seconds, fn):
        got = {}
        t = threading.Thread(target=lambda: got.setdefault("v", fn()), daemon=True)
        t.start()
        t.join(seconds)
        self.assertFalse(t.is_alive(), f"hung: still running after {seconds} s")
        return got["v"]

    @unittest.skipUnless(hasattr(os, "mkfifo"), "no FIFOs here")
    def test_a_fifo_named_md_or_html_does_not_hang_the_listing_or_the_names(self):
        # PO merge check (1): /api/dir hung forever on a FIFO named .md.
        os.mkfifo(self.d / "ED-9-pipe-notes.md")
        os.mkfifo(self.d / "pipe.html")
        real_open, opened = os.open, []

        def spy_open(path, *a, **k):
            if "pipe" in os.fspath(path):
                opened.append(os.fspath(path))
            return real_open(path, *a, **k)

        with mock.patch.object(readable_names.os, "open", spy_open):
            code, res = self._within(5, lambda: dashboard.list_dir(str(self.d)))
            got = self._within(5, lambda: dashboard.files_names({"paths": [
                str(self.d / "ED-9-pipe-notes.md"), str(self.d / "pipe.html")]}))
        self.assertEqual(code, 200)
        by = {e["name"]: e for e in res["entries"]}
        self.assertEqual(by["ED-9-pipe-notes.md"]["title"], "ED-9 pipe notes")
        self.assertNotIn("title", by["pipe.html"])
        self.assertEqual(by["ED-24-slack-channel-per-shared-initiative.md"]["title"],
                         "A Slack channel per shared initiative")
        for e in res["entries"]:
            self.assertNotIn("_reg", e)
        self.assertEqual(got["names"], ["ED-9 pipe notes", "pipe.html"])
        self.assertEqual(opened, [], "the listing's own stat says a FIFO is not read")

    def test_list_dir_in_checkout_has_no_titles(self):
        for d in (self.repo, self.repo / "docs"):
            code, res = dashboard.list_dir(str(d))
            self.assertEqual(code, 200)
            self.assertFalse([e for e in res["entries"] if "title" in e], d)

    def test_tree_refresh_reads_no_file_then_a_save_shows(self):
        p = self.d / "ED-24-slack-channel-per-shared-initiative.md"
        dashboard.list_dir(str(self.d))
        reads = readable_names.stats()["reads"]
        dashboard.list_dir(str(self.d))
        self.assertEqual(readable_names.stats()["reads"], reads)
        st = p.stat()
        p.write_text("# Renamed by its heading\n", encoding="utf-8")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
        by = {e["name"]: e for e in dashboard.list_dir(str(self.d))[1]["entries"]}
        self.assertEqual(by[p.name]["title"], "Renamed by its heading")
        self.assertEqual(readable_names.stats()["reads"], reads + 1)

    def test_files_names(self):
        got = dashboard.files_names({"paths": [
            str(self.d / "ED-24-slack-channel-per-shared-initiative.md"),
            str(self.d / "#166 Tool icons.md"),
            str(self.d / "ED-447-readable-file-names"),
            str(self.repo / "README.md"),
            str(self.d / "missing.md"),
            "/etc/passwd",
            "relative/path.md",
            42,
        ]})
        self.assertEqual(got["names"], ["A Slack channel per shared initiative", "#166 Tool icons.md",
                                        "ED-447 readable file names", "README.md",
                                        None, None, None, None])
        self.assertEqual(dashboard.files_names({}), {"error": "bad_query"})
        many = dashboard.files_names({"paths": [str(self.d / "notes.py")] * 500})
        self.assertEqual(len(many["names"]), dashboard.FILES_NAMES_MAX)

    def test_file_version_title(self):
        p = self.d / "ED-447-look.html"
        code, res = dashboard.file_version_answer(str(p))
        self.assertEqual((code, res["title"]), (200, "The look"))

    def test_documents_readable_and_ref(self):
        got = project_docs.list_documents(str(self.d), str(self.repo / "docs"), key="ED")
        by = {it["rel"]: it for it in got["items"]}
        it = by["ED-24-slack-channel-per-shared-initiative.md"]
        self.assertEqual((it["readable"], it["ref"]), ("A Slack channel per shared initiative", "ED-24"))
        old = by["#166 Tool icons.md"]
        self.assertNotIn("readable", old)
        self.assertNotIn("ref", old)
        self.assertEqual(old["title"], "Tool icons")
        self.assertEqual(by["docs/plan-notes.md"]["readable"], "The plan")
        # A reference is read only with the project's own key (#446).
        other = project_docs.list_documents(str(self.d), key="PO")
        it = {i["rel"]: i for i in other["items"]}["ED-24-slack-channel-per-shared-initiative.md"]
        self.assertNotIn("ref", it)
        self.assertEqual(it["readable"], "A Slack channel per shared initiative")

    def test_linked_file_out_of_reach_has_no_title(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        secret = Path(outside.name) / "secret-notes.md"
        secret.write_text("# Secret outside title\n", encoding="utf-8")
        inside = self.d / "ED-1-inside.md"
        inside.write_text("# Inside title\n", encoding="utf-8")
        try:
            (self.d / "link-out.md").symlink_to(secret)
            (self.d / "link-in.md").symlink_to(inside)
        except OSError:
            self.skipTest("no symlinks here")
        with mock.patch.object(dashboard, "workspace_access_ok",
                               lambda path: os.path.realpath(path).startswith(
                                   os.path.realpath(self._tmp.name))):
            code, res = dashboard.list_dir(str(self.d))
        by = {e["name"]: e for e in res["entries"]}
        self.assertEqual(code, 200)
        self.assertNotIn("title", by["link-out.md"])
        self.assertEqual(by["link-in.md"]["title"], "Inside title")

    def test_documents_heading_edited_in_place_shows_while_list_is_kept(self):
        p = self.d / "ED-24-slack-channel-per-shared-initiative.md"
        project_docs._LIST_CACHE.clear()
        first = project_docs.list_documents_cached(str(self.d), key="ED")
        by = {it["rel"]: it for it in first["items"]}
        self.assertEqual(by[p.name]["readable"], "A Slack channel per shared initiative")
        st = p.stat()
        p.write_text("# Later\n", encoding="utf-8")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        os.utime(self.d, ns=(self.d.stat().st_atime_ns, self.d.stat().st_mtime_ns))
        sig = project_docs._folder_sig(str(self.d), "")
        self.assertEqual(sig, project_docs._LIST_CACHE[(str(self.d), "", project_docs.LIST_MAX, "ED")][1])
        again = project_docs.list_documents_cached(str(self.d), key="ED")
        by = {it["rel"]: it for it in again["items"]}
        self.assertEqual(by[p.name]["readable"], "Later")
        self.assertEqual(by[p.name]["ref"], "ED-24")

    def test_documents_saved_during_a_build_shows_to_a_waiting_request(self):
        p = self.d / "ED-24-slack-channel-per-shared-initiative.md"
        project_docs._LIST_CACHE.clear()
        real = project_docs.list_documents
        walked, saved = threading.Event(), threading.Event()

        def slow(*a, **k):
            got = real(*a, **k)         # sees the old heading
            walked.set()
            saved.wait(5)
            return got

        res = {}
        with mock.patch.object(project_docs, "list_documents", slow):
            t1 = threading.Thread(target=lambda: res.__setitem__(1, project_docs.list_documents_cached(str(self.d))))
            t1.start()
            self.assertTrue(walked.wait(5))
            st = p.stat()
            p.write_text("# After\n", encoding="utf-8")
            os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
            t2 = threading.Thread(target=lambda: res.__setitem__(2, project_docs.list_documents_cached(str(self.d))))
            t2.start()
            saved.set()
            t1.join(5)
            t2.join(5)
        for n in (1, 2):
            by = {it["rel"]: it for it in res[n]["items"]}
            self.assertEqual(by[p.name]["readable"], "After", n)

    def test_endpoint_over_http(self):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        q = urllib.parse.quote(json.dumps({"paths": [str(self.d / "ED-447-look.html")]}))
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/files/names?q={q}"
        with mock.patch.object(dashboard, "_check_auth", lambda *a, **k: True, create=True):
            try:
                with urllib.request.urlopen(url) as r:
                    body = json.loads(r.read())
            except urllib.error.HTTPError as e:
                self.skipTest(f"hub refused a plain request here: {e.code}")
        self.assertEqual(body, {"names": ["The look"]})


if __name__ == "__main__":
    unittest.main()

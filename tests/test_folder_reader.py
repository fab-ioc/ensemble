"""ED-522: a long folder walk runs in a program of its own, so its file calls
do not queue for the hub's lock; the answers are the same as before."""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import file_refs
import folder_reader
import project_docs
import readable_names


class BigFolder(unittest.TestCase):
    N = 400

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.docs = Path(t.name) / "Documents"
        for i in range(self.N):
            d = self.docs / f"run{i}"
            d.mkdir(parents=True)
            (d / "report.md").write_text(f"# Run number {i}\n", encoding="utf-8")
            os.utime(d / "report.md", (1_700_000_000 + i, 1_700_000_000 + i))
        for clear in (file_refs.forget_indexes, file_refs._LONG.clear,
                      project_docs._LIST_CACHE.clear, project_docs._LONG.clear):
            clear()
            self.addCleanup(clear)

    def file_calls(self, fn):
        """(what fn gives, how many files and folders this process looked at)"""
        seen = []

        def counted(real):
            def call(*a, **k):
                seen.append(a[:1])
                return real(*a, **k)
            return call
        with mock.patch.object(os, "stat", counted(os.stat)), mock.patch.object(os, "scandir", counted(os.scandir)), \
                mock.patch.object(os, "open", counted(os.open)):
            return fn(), len(seen)

    def test_the_document_list_is_the_same_and_the_hub_looks_at_few_files(self):
        want = project_docs.list_documents(str(self.docs), limit=300)
        ask = lambda: project_docs.list_documents_cached(str(self.docs), limit=300)  # noqa: E731
        self.assertEqual(ask(), want)
        self.assertEqual((len(want["items"]), want["truncated"]), (300, True))
        self.assertEqual(want["items"][0]["readable"], f"Run number {self.N - 1}")
        runs = folder_reader.RUNS
        got, calls = self.file_calls(ask)
        self.assertEqual(got, want)
        self.assertEqual(folder_reader.RUNS, runs + 1)
        self.assertLess(calls, 30)

    def test_a_heading_edited_in_place_shows_on_the_next_request(self):
        ask = lambda: project_docs.list_documents_cached(str(self.docs))  # noqa: E731
        ask()
        (self.docs / "run5" / "report.md").write_text("# Said anew\n", encoding="utf-8")
        self.assertEqual(ask()["items"][0]["readable"], "Said anew")

    def test_requests_that_wait_share_the_walk_begun_after_they_came(self):
        ask = lambda: project_docs.list_documents_cached(str(self.docs))  # noqa: E731
        ask()
        real, runs = folder_reader.run, []

        def slow(*a):
            runs.append(1)
            time.sleep(0.3)
            return real(*a)
        with mock.patch.object(folder_reader, "run", slow):
            ts = [threading.Thread(target=ask) for _ in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertLessEqual(len(runs), 2, "one that ran when they came, one for all of them")

    def test_the_hubs_backup_repo_is_no_checkout_there_either(self):
        (self.docs / ".git").mkdir()
        with mock.patch.object(readable_names, "not_checkouts", lambda: (str(self.docs),)):
            got = project_docs.list_documents_cached(str(self.docs))
        self.assertIn("readable", got["items"][0])

    def test_the_name_index_is_the_same_and_the_hub_looks_at_few_files(self):
        top = str(self.docs)
        want = file_refs.walk_here(top, 40000)
        self.assertEqual(file_refs._walk(top, 40000), want)
        got, calls = self.file_calls(lambda: file_refs._walk(top, 40000))
        self.assertEqual(got, want)
        self.assertLess(calls, 10)
        self.assertEqual(file_refs._walk(top, 50)[2], False, "a cap below the folder's size still holds")

    def test_of_many_files_of_one_name_the_newest_without_a_look_at_each(self):
        file_refs.name_index(str(self.docs))
        got, calls = self.file_calls(lambda: file_refs.find_by_tail("report.md", [str(self.docs)]))
        self.assertEqual(got, self.docs / f"run{self.N - 1}" / "report.md")
        self.assertLess(calls, 10)
        os.unlink(got)
        self.assertEqual(file_refs.find_by_tail("report.md", [str(self.docs)]),
                         self.docs / f"run{self.N - 2}" / "report.md", "one gone since the walk is passed over")

    def test_without_the_program_the_hub_walks_itself(self):
        want = project_docs.list_documents(str(self.docs))
        with mock.patch.object(folder_reader.app_version, "script_argv", lambda *a: ["/no/such/python", "x"]), \
                mock.patch("builtins.print") as said:
            self.assertEqual(project_docs.list_documents_cached(str(self.docs)), want)
            self.assertEqual(file_refs._walk(str(self.docs), 40000)[1], 2 * self.N)
        self.assertIn("[folder-reader] documents: ", said.call_args_list[0][0][0])

    def test_a_program_that_fails_is_named_and_the_hub_walks_itself(self):
        want = project_docs.list_documents(str(self.docs))
        for body, reason in (("import sys; sys.exit('no such module')", "exit code 1: no such module"),
                             ("import sys; sys.stdout.buffer.write(b'{')", "EOFError"),
                             ("pass", "EOFError"),
                             ("import time; time.sleep(30)", "TimeoutExpired")):
            prog = self.docs.parent / "prog.py"
            prog.write_text(body, encoding="utf-8")
            with mock.patch.object(folder_reader.app_version, "script_argv", lambda *a: [sys.executable, str(prog)]), \
                    mock.patch.object(folder_reader, "TIMEOUT_S", 1.0), mock.patch("builtins.print") as said:
                self.assertEqual(project_docs.list_documents_cached(str(self.docs)), want, reason)
            self.assertIn(reason, said.call_args_list[0][0][0])

    def test_a_small_folder_starts_no_program(self):
        small = self.docs / "run1"
        runs = folder_reader.RUNS
        self.assertEqual(len(project_docs.list_documents_cached(str(small))["items"]), 1)
        self.assertEqual(file_refs._walk(str(small), 40000)[1:], (1, True))
        self.assertEqual(folder_reader.RUNS, runs)


if __name__ == "__main__":
    unittest.main()

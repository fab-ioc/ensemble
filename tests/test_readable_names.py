"""The name a person reads for a file (readable_names, GitHub issue 79 step 2):
a Markdown heading, an HTML title, else the name with spaces; only the start
of a file read; one read per file version."""
from __future__ import annotations

import builtins
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import readable_names as rn  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        rn.forget()
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name: str, data) -> str:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            p.write_text(data, encoding="utf-8")
        else:
            p.write_bytes(data)
        return str(p)


class Heading(Base):
    def test_markdown_heading(self):
        p = self.write("ED-24-slack-channel-per-shared-initiative.md",
                       "# A Slack channel per shared initiative\n\nBody.\n")
        self.assertEqual(rn.readable_name(p), "A Slack channel per shared initiative")

    def test_first_h1_not_h2_and_not_in_code(self):
        p = self.write("notes-1.md",
                       "Intro line\n\n## Not this\n\n```sh\n# a shell comment\n```\n"
                       "~~~\n# nor this\n~~~\n# The title ##\n# Second\n")
        self.assertEqual(rn.readable_name(p), "The title")

    def test_front_matter_skipped(self):
        p = self.write("fm-doc.md", "---\ntitle: x\n# no: heading\n---\n# Real one\n")
        self.assertEqual(rn.readable_name(p), "Real one")

    def test_inline_markup_dropped(self):
        p = self.write("x-y.md", "﻿# **Plan** for `file_names` and [the issue](https://x/79)\n")
        self.assertEqual(rn.readable_name(p), "Plan for file_names and the issue")

    def test_hash_without_space_is_no_heading(self):
        p = self.write("tags-only.md", "#hashtag\n#\n")
        self.assertEqual(rn.readable_name(p), "tags only")

    def test_literal_trailing_hash_kept(self):
        p = self.write("c-sharp.md", "# C#\n")
        self.assertEqual(rn.readable_name(p), "C#")
        p = self.write("c-sharp-2.md", "# Notes on C# ##\n")
        self.assertEqual(rn.readable_name(p), "Notes on C#")

    def test_heading_inside_html_comment_skipped(self):
        p = self.write("commented.md",
                       "<!--\n# Hidden\n```\n-->\n<!-- one line --> \n# Shown <!-- a note -->\n")
        self.assertEqual(rn.readable_name(p), "Shown")

    def test_html_title_inside_comment_skipped(self):
        p = self.write("commented-page.html",
                       "<head><!-- <title>Wrong</title> --><title>Right</title></head>")
        self.assertEqual(rn.readable_name(p), "Right")
        p = self.write("open-comment.html", "<head><!-- <title>Wrong</title>")
        self.assertEqual(rn.readable_name(p), "open comment")

    def test_html_title(self):
        p = self.write("ED-447-look.html",
                       "<!doctype html><html><head><meta charset=utf-8>\n"
                       "<TITLE>\n  Readable names &amp; tabs </TITLE></head></html>")
        self.assertEqual(rn.readable_name(p), "Readable names & tabs")

    def test_html_without_title(self):
        p = self.write("ED-447-look.htm", "<html><body>hi</body></html>")
        self.assertEqual(rn.readable_name(p), "ED-447 look")

    def test_long_heading_cut(self):
        p = self.write("long.md", "# " + "word " * 100 + "\n")
        name = rn.readable_name(p)
        self.assertEqual(len(name), rn.MAX_LEN)
        self.assertTrue(name.endswith("…"))


class NoHeading(Base):
    def test_simple_name_spaced_extension_dropped(self):
        p = self.write("ED-24-slack-channel-per-shared-initiative.md", "No heading here.\n")
        self.assertEqual(rn.readable_name(p), "ED-24 slack channel per shared initiative")

    def test_dates_and_underscores(self):
        p = self.write("ED-3-notes_from_2026-11-30.md", "text")
        self.assertEqual(rn.readable_name(p), "ED-3 notes from 2026-11-30")

    def test_a_date_wins_over_a_reference(self):
        self.assertEqual(rn.spaced("PO-2026-11-30-review"), "PO 2026-11-30 review")
        self.assertEqual(rn.spaced("ED-24-2026-11-30-notes"), "ED-24 2026-11-30 notes")
        self.assertEqual(rn.spaced("RFC-2616-notes"), "RFC-2616 notes")

    def test_lowercase_word_number_is_spaced(self):
        self.assertEqual(rn.from_name("plan-step-2.png"), "plan step 2")

    def test_empty_file(self):
        p = self.write("ED-9-empty-file.md", b"")
        self.assertEqual(rn.readable_name(p), "ED-9 empty file")

    def test_binary_file(self):
        p = self.write("ED-9-odd-bytes.md", b"# Looks like\x00binary\xff\xfe")
        self.assertEqual(rn.readable_name(p), "ED-9 odd bytes")

    def test_old_names_with_spaces_and_hash_show_as_before(self):
        p = self.write("#24 A Slack channel per shared initiative.md", "Body only.\n")
        self.assertEqual(rn.readable_name(p), "#24 A Slack channel per shared initiative.md")
        q = self.write("#166 Tool icons.html", "<p>no title</p>")
        self.assertEqual(rn.readable_name(q), "#166 Tool icons.html")

    def test_old_name_with_heading_shows_heading(self):
        p = self.write("#30 Plan.md", "# The plan for 30\n")
        self.assertEqual(rn.readable_name(p), "The plan for 30")

    def test_code_and_config_keep_their_names(self):
        for name in ("file_names.py", "test_readable_names.py", "package-lock.json", "Makefile"):
            p = self.write(name, "# not a title\n")
            self.assertEqual(rn.readable_name(p), name)

    def test_unreadable_or_missing(self):
        self.assertEqual(rn.readable_name(str(self.dir / "gone-file.md")), "gone file")

    def test_picture_and_pdf(self):
        self.assertEqual(rn.from_name("ED-447-look-side-by-side.png"), "ED-447 look side by side")
        self.assertEqual(rn.from_name("report.pdf"), "report.pdf")


class Folders(Base):
    def test_folder(self):
        d = self.dir / "ED-447-readable-file-names"
        d.mkdir()
        self.assertEqual(rn.readable_name(str(d)), "ED-447 readable file names")
        self.assertEqual(rn.readable_name(str(d), is_dir=True), "ED-447 readable file names")

    def test_old_folder_name(self):
        d = self.dir / "#30 Plan pictures"
        d.mkdir()
        self.assertEqual(rn.readable_name(str(d)), "#30 Plan pictures")

    def test_folder_named_like_markdown(self):
        d = self.dir / "my-notes.md"
        d.mkdir()
        self.assertEqual(rn.readable_name(str(d)), "my notes.md")


class Checkout(Base):
    def test_files_in_a_git_checkout_keep_their_names(self):
        (self.dir / "repo" / ".git").mkdir(parents=True)
        p = self.write("repo/README.md", "# Ensemble\n")
        q = self.write("repo/docs/plan-notes.md", "# The plan\n")
        d = self.dir / "repo" / "my-tools"
        d.mkdir()
        self.assertEqual(rn.readable_name(p), "README.md")
        self.assertEqual(rn.readable_name(q), "plan-notes.md")
        self.assertEqual(rn.readable_name(str(d)), "my-tools")
        self.assertEqual(rn.readable_name(q, checkout=False), "The plan")

    def test_the_hubs_backup_repo_is_not_a_checkout(self):
        # #447: backup.ensure_repo makes the projects folder a git repo; its
        # documents and task folders still read by their names. A code
        # checkout inside it still keeps its real names.
        (self.dir / ".git").mkdir()
        (self.dir / "proj" / "code" / ".git").mkdir(parents=True)
        p = self.write("proj/Documents/ED-24-retry-policy.md", "# Retry policy\n")
        q = self.write("proj/code/README.md", "# Ensemble\n")
        self.assertEqual(rn.readable_name(p), "ED-24-retry-policy.md", "a .git above, no exception: real names")
        rn.forget()
        old = rn.not_checkouts
        rn.not_checkouts = lambda: (str(self.dir) + os.sep,)
        self.addCleanup(setattr, rn, "not_checkouts", old)
        self.assertEqual(rn.readable_name(p), "Retry policy")
        self.assertEqual(rn.readable_name(q), "README.md")
        rn.forget()
        rn.not_checkouts = lambda: 1 / 0
        self.assertEqual(rn.readable_name(p), "ED-24-retry-policy.md", "a failing hook leaves the rule as it was")

    def test_the_hub_names_its_projects_folder(self):
        import dashboard
        self.assertEqual(list(rn.not_checkouts()), [str(dashboard.PROJECTS_ROOT)])

    def test_worktree_git_file_counts(self):
        (self.dir / "task" / "repo").mkdir(parents=True)
        (self.dir / "task" / "repo" / ".git").write_text("gitdir: /elsewhere\n")
        p = self.write("task/repo/index.html", "<title>Ensemble</title>")
        q = self.write("task/ED-1-notes.md", "# Notes\n")
        self.assertEqual(rn.readable_name(p), "index.html")
        self.assertEqual(rn.readable_name(q), "Notes")


class Reading(Base):
    def test_huge_file_only_start_read(self):
        p = self.write("big-file.md", "x" * 10 + "\n" + "y" * (5 * 1024 * 1024))
        asked = []
        real_open = builtins.open

        class Spy:
            def __init__(self, f):
                self.f = f

            def read(self, n=-1):
                asked.append(n)
                return self.f.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

        def spy_open(path, mode="r", *a, **k):
            f = real_open(path, mode, *a, **k)
            return Spy(f) if str(path) == p else f

        with mock.patch("builtins.open", spy_open):
            self.assertEqual(rn.readable_name(p), "big file")
        self.assertEqual(asked, [rn.HEAD_BYTES])

    def test_heading_past_the_cap_not_found(self):
        p = self.write("late-heading.md", "x\n" * rn.HEAD_BYTES + "# Too late\n")
        self.assertEqual(rn.readable_name(p), "late heading")

    def test_cache_hit_then_miss_after_edit(self):
        p = self.write("ED-5-cached.md", "# First title\n")
        self.assertEqual(rn.readable_name(p), "First title")
        self.assertEqual(rn.stats()["reads"], 1)
        with mock.patch.object(rn, "_from_file", side_effect=AssertionError("read again")):
            self.assertEqual(rn.readable_name(p), "First title")
        self.assertEqual(rn.stats()["hits"], 1)
        st = os.stat(p)
        Path(p).write_text("# Second, longer title\n", encoding="utf-8")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        self.assertEqual(rn.readable_name(p), "Second, longer title")
        self.assertEqual(rn.stats()["reads"], 2)

    def test_same_size_new_time_is_a_miss(self):
        p = self.write("ED-5-same.md", "# Title AAA\n")
        self.assertEqual(rn.readable_name(p), "Title AAA")
        st = os.stat(p)
        Path(p).write_text("# Title BBB\n", encoding="utf-8")
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        self.assertEqual(rn.readable_name(p), "Title BBB")

    def test_listing_stat_passed_in_no_stat(self):
        p = self.write("ED-5-listed.md", "# Listed\n")
        st = os.stat(p)
        with mock.patch.object(rn.os, "stat", side_effect=AssertionError("stat")):
            self.assertEqual(rn.readable_name(p, is_dir=False, size=st.st_size,
                                             mtime_ns=st.st_mtime_ns, checkout=False), "Listed")

    def test_cache_bounded(self):
        with mock.patch.object(rn, "CACHE_MAX", 3):
            for i in range(5):
                rn.readable_name(self.write(f"f-{i}.md", f"# T{i}\n"))
            self.assertEqual(rn.stats()["kept"], 3)


if __name__ == "__main__":
    unittest.main()

"""The tidy-up engine (#539): nothing without approval, everything undone, old links open."""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import file_refs  # noqa: E402
import protected_paths  # noqa: E402
import tidy  # noqa: E402


def title_of(name):
    m = re.match(r"(?:#|AB-)(\d+)[- ]?(.*)", name)
    return (int(m.group(1)), m.group(2)) if m else (None, name)


def tree(root):
    """{path: (bytes, time)} of every file, the archive and the history left out."""
    out = {}
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if not (d == str(root) and x in (tidy.ARCHIVE, ".history"))]
        for x in ds:
            out[os.path.relpath(os.path.join(d, x), root)] = None
        for f in fs:
            p = os.path.join(d, f)
            out[os.path.relpath(p, root)] = (Path(p).read_bytes(), os.stat(p).st_mtime_ns)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name).resolve() / "home"
        self.docs = self.home / "Documents"
        self.put("ROADMAP.md", b"# Old plan\r\nline\r\n", at=self.home)
        self.put("PO-HANDOVER.md", b"now", at=self.home)
        self.put("#1 Inbox.md", b"# Inbox, first\n")
        self.put("AB-2-inbox-again.html", b"<p>second</p>")
        self.put("#3 Shots/a.png", b"\x89PNG\x00")
        self.put("#3 Shots/deep/b.png", b"\x89PNG\x01")
        self.put("AB-4-running.md", b"still open")
        self.put("Wordmark.md", b"in use")
        self.put("PO Plan.html", b"<svg/>")

    def put(self, rel, data, at=None):
        p = Path(at or self.docs) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, ns=(1_700_000_000_123_456_700, 1_700_000_000_123_456_700))
        return p

    def sort(self, **kw):
        return tidy.sort_entries(str(self.docs), title_of=title_of, open_tasks=kw.pop("open_tasks", [4]), **kw)

    def plan(self, **kw):
        items = self.sort(**kw)
        for it in items:
            if it["action"] == tidy.READ:
                n = it["rel"]
                it.update({"action": tidy.KEEP} if n == "Wordmark.md" else
                          {"action": tidy.PUT_AWAY, "into": "inbox.md", "reason": "Merged"})
        return tidy.proposal(str(self.home), str(self.docs), items, [
            {"path": "ROADMAP.md", "text": "# New plan\n", "sources": ["ROADMAP.md"],
             "replaces": tidy._sha(str(self.home / "ROADMAP.md"))},
            {"path": "inbox.md", "text": "# Inbox\n", "sources": ["#1 Inbox.md", "AB-2-inbox-again.html"],
             "replaces": tidy._sha(str(self.docs / "inbox.md"))}])

    def dies(self, name, after=0):
        """Within it, the process dies at call ``after`` + 1 of tidy.<name>."""
        real, n = getattr(tidy, name), []

        def call(*a, **kw):
            if len(n) >= after:
                raise KeyboardInterrupt
            n.append(1)
            return real(*a, **kw)
        return mock.patch.object(tidy, name, call)

    def apply(self, p=None, **kw):
        p = p or self.plan()
        return tidy.apply(p, p["digest"], open_tasks=kw.pop("open_tasks", [4]), title_of=title_of, **kw)

    def undo(self):
        return tidy.undo(str(self.home), str(self.docs))

    def state(self, run, rel):
        return next(i for i in run["items"] if i["rel"] == rel)


class TheSort(Base):
    def by(self, **kw):
        return {i["rel"]: i for i in self.sort(**kw)}

    def test_what_the_hub_knows_decides_without_reading(self):
        got = {k: v["action"] for k, v in self.by().items()}
        self.assertEqual(got, {"#1 Inbox.md": "read", "AB-2-inbox-again.html": "read", "#3 Shots": "archive",
                               "AB-4-running.md": "leave", "Wordmark.md": "read", "PO Plan.html": "keep"})

    def test_a_folder_with_a_document_of_an_open_task_is_left(self):
        self.put("P7 Talk/AB-4-notes.md", b"x")
        self.assertEqual(self.by()["P7 Talk"]["action"], "leave")

    def test_a_folder_with_a_folder_of_an_open_task_is_left(self):
        self.put("Stuff/AB-4 Drafts/a.md", b"x")
        self.put("Drawings/#3 Old/a.png", b"x")
        by = self.by()
        self.assertEqual((by["Stuff"]["action"], by["Drawings"]["reason"]), ("leave", "Pictures only"))
        run = self.apply(self.plan(open_tasks=[]), open_tasks=[4])     # opened after the proposal
        self.assertEqual(self.state(run, "Stuff")["state"], "skipped")

    def test_a_document_an_open_card_links_to_is_left(self):
        held = {str(self.docs / "#3 Shots" / "a.png"): "An open question links to it"}
        self.assertEqual(self.by(held=held)["#3 Shots"]["reason"], "An open question links to it")

    def test_a_persons_own_files_are_never_candidates(self):
        mine = str(self.docs / "#1 Inbox.md")
        by = self.by(made_by_agent=lambda p: p == mine or p.endswith("a.png"))
        self.assertEqual(by["#1 Inbox.md"]["action"], "read")
        self.assertEqual(by["Wordmark.md"]["reason"], "Not made by an agent")
        self.assertEqual(by["#3 Shots"]["action"], "leave")      # one file in it is not an agent's

    def test_a_link_to_another_place_is_left(self):
        try:
            os.symlink(self.home, self.docs / "elsewhere")
        except OSError:
            self.skipTest("no links here")
        self.assertEqual(self.by()["elsewhere"]["action"], "leave")

    def test_the_next_time_only_what_is_new(self):
        self.assertEqual(tidy.new_entries(str(self.docs)), 6)
        self.apply()
        self.assertEqual(tidy.new_entries(str(self.docs)), 0)
        self.put("AB-9-more.md", b"new")
        self.assertEqual(tidy.new_entries(str(self.docs)), 1)
        by = self.by()
        self.assertEqual([by[k]["action"] for k in ("Wordmark.md", "inbox.md", "AB-9-more.md")],
                         ["keep", "keep", "read"])
        self.put("Wordmark.md", b"changed")
        self.assertEqual(self.by()["Wordmark.md"]["action"], "read")


class Approval(Base):
    def test_a_proposal_changes_nothing(self):
        before = tree(self.home)
        self.plan()
        self.assertEqual(tree(self.home), before)
        self.assertFalse((self.home / tidy.ARCHIVE).exists())

    def test_only_the_approved_one_is_carried_out(self):
        before, p = tree(self.home), self.plan()
        other = tidy.decide(p, "#1 Inbox.md", tidy.KEEP)
        for prop, word in ((p, ""), (p, "yes"), (other, p["digest"]), ({**p, "items": []}, p["digest"])):
            with self.assertRaises(tidy.Refused):
                tidy.apply(prop, word)
        self.assertEqual(tree(self.home), before)
        self.assertFalse((self.home / tidy.ARCHIVE).exists())

    def test_a_changed_decision_is_followed(self):
        run = self.apply(tidy.decide(self.plan(), "#3 Shots", tidy.KEEP))
        self.assertTrue((self.docs / "#3 Shots").is_dir())
        self.assertNotIn("#3 Shots", [i["rel"] for i in run["items"]])

    def test_what_is_left_alone_cannot_be_put_away(self):
        with self.assertRaises(tidy.Refused):
            tidy.decide(self.plan(), "AB-4-running.md", tidy.PUT_AWAY)

    def test_the_same_approval_works_once(self):
        p = self.plan()
        self.apply(p)
        with self.assertRaises(tidy.Refused):
            self.apply(p)

    def test_a_text_without_a_source_or_outside_documents_is_refused(self):
        good = {"path": "x.md", "text": "a", "sources": ["b"], "replaces": ""}
        tidy.proposal(str(self.home), str(self.docs), [], [good])
        for ws in ([{**good, "sources": []}], [{**good, "path": "../x.md"}], [good, {**good, "path": "X.md"}]):
            with self.assertRaises(ValueError):
                tidy.proposal(str(self.home), str(self.docs), [], ws)


class CarriedOut(Base):
    def test_what_moves_and_what_stays(self):
        run = self.apply()
        self.assertEqual(sorted(os.listdir(self.docs)),
                         ["AB-4-running.md", "PO Plan.html", "Wordmark.md", "inbox.md"])
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), b"# New plan\n")
        kept = self.home / tidy.ARCHIVE / run["id"] / "replaced" / "ROADMAP.md"
        self.assertEqual(kept.read_bytes(), b"# Old plan\r\nline\r\n")
        there = tidy.archived(str(self.docs))
        self.assertEqual({a["rel"] for a in there if not a["replaced"]},
                         {"#1 Inbox.md", "AB-2-inbox-again.html", "#3 Shots"})
        self.assertEqual([a["path"] for a in there if a["replaced"]], [str(kept)])

    def test_a_file_changed_since_the_proposal_stays(self):
        p = self.plan()
        self.put("#1 Inbox.md", b"# Inbox, FIRST\n")                # same size, same time
        self.put("#3 Shots/c.png", b"new")
        self.put("ROADMAP.md", b"edited", at=self.home)
        run = self.apply(p)
        for rel in ("#1 Inbox.md", "#3 Shots"):
            self.assertEqual(self.state(run, rel)["state"], "skipped")
            self.assertTrue((self.docs / rel).exists())
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), b"edited")
        self.assertEqual(self.state(run, "AB-2-inbox-again.html")["state"], "moved")

    def test_a_task_started_or_a_card_asked_since_the_proposal(self):
        run = self.apply(open_tasks=[1, 4], held={str(self.docs / "#3 Shots"): "An open question links to it"})
        self.assertEqual({i["rel"]: i["state"] for i in run["items"]},
                         {"#1 Inbox.md": "skipped", "#3 Shots": "skipped", "AB-2-inbox-again.html": "moved"})

    def test_sources_stay_when_their_new_document_was_not_written(self):
        p = self.plan()
        self.put("inbox.md", b"someone else's")
        run = self.apply(p)
        self.assertEqual((self.docs / "inbox.md").read_bytes(), b"someone else's")
        self.assertEqual(self.state(run, "#1 Inbox.md")["state"], "skipped")
        self.assertEqual(self.state(run, "#3 Shots")["state"], "moved")

    def test_a_text_that_is_held_now_is_not_written_and_its_sources_stay(self):
        self.put("inbox.md", b"an earlier one")
        for now in ({"held": {str(self.docs / "inbox.md"): "An open question links to it"}},):
            run = self.apply(**now)
            self.assertEqual((self.docs / "inbox.md").read_bytes(), b"an earlier one")
            self.assertEqual(run["writes"][1]["why"], "An open question links to it")
            self.assertEqual(self.state(run, "#1 Inbox.md")["state"], "skipped")

    def test_a_text_of_a_task_that_is_open_now_is_not_written(self):
        p = tidy.proposal(str(self.home), str(self.docs), [], [
            {"path": "AB-4-running.md", "text": "new", "sources": ["x"], "replaces": tidy._sha(str(self.docs / "AB-4-running.md"))}])
        run = self.apply(p)
        self.assertEqual(run["writes"][0]["why"], "Its task is not finished")
        self.assertEqual((self.docs / "AB-4-running.md").read_bytes(), b"still open")

    def test_a_plan_changed_while_it_is_copied_is_not_replaced(self):
        plan, real = self.home / "ROADMAP.md", tidy._copy

        def copy(src, dst):
            if src == str(plan):
                plan.write_bytes(b"typed just now")
            real(src, dst)
        with mock.patch.object(tidy, "_copy", copy):
            run = self.apply()
        self.assertEqual((run["writes"][0]["state"], run["writes"][0]["why"]),
                         ("skipped", "It changed after the proposal was made"))
        self.assertEqual(plan.read_bytes(), b"typed just now")

    def test_the_plan_is_written_and_put_back_under_its_lock(self):
        plan, seen = self.home / "ROADMAP.md", []

        class Lock:
            def __enter__(self):
                seen.append(plan.read_bytes())

            def __exit__(self, *a):
                seen.append(plan.read_bytes())
        self.apply(plan_lock=Lock())
        tidy.undo(str(self.home), str(self.docs), plan_lock=Lock())
        old, new = b"# Old plan\r\nline\r\n", b"# New plan\n"
        self.assertEqual(seen, [old, new, new, old])

    def test_what_the_archive_holds_is_protected_at_once(self):
        places = [(str(self.home), str(self.docs))]
        self.assertEqual(protected_paths.refusal(str(self.home / tidy.ARCHIVE), places), "")
        self.apply(places=places)
        self.assertIn("put away", protected_paths.refusal(str(self.home / tidy.ARCHIVE), places))

    def test_protected_files_are_refused(self):
        inner = self.docs / "#3 Shots"          # another project's home, inside this folder
        run = self.apply(places=[(str(inner), str(inner / "Documents"))])
        self.assertEqual(self.state(run, "#3 Shots")["state"], "skipped")
        self.assertIn("never deleted", self.state(run, "#3 Shots")["why"])
        self.assertEqual((self.home / "PO-HANDOVER.md").read_bytes(), b"now")

    def test_one_name_twice_in_the_archive(self):
        first = self.apply()
        self.put("#1 Inbox.md", b"a new one of that name")
        second = self.apply()
        self.assertNotEqual(first["id"], second["id"])
        got = {a["run"]: Path(a["path"]).read_bytes() for a in tidy.archived(str(self.docs)) if a["rel"] == "#1 Inbox.md"}
        self.assertEqual(got, {first["id"]: b"# Inbox, first\n", second["id"]: b"a new one of that name"})


class PutBack(Base):
    def test_undo_restores_every_byte_time_and_path(self):
        before = tree(self.home)
        self.apply()
        self.assertNotEqual(tree(self.home), before)
        got = self.undo()
        self.assertEqual((got["state"], got["problems"]), ("undone", []))
        self.assertEqual(tree(self.home), before)
        with self.assertRaises(tidy.Refused):
            self.undo()

    def test_undo_takes_back_the_last_one_only(self):
        self.apply()
        between = tree(self.home)
        self.put("#1 Inbox.md", b"again")
        with_new = tree(self.home)
        self.apply()
        self.undo()
        self.assertEqual(tree(self.home), with_new)
        self.assertNotEqual(with_new, between)

    def test_words_typed_since_are_kept(self):
        run = self.apply()
        self.put("inbox.md", b"mine")
        self.put("ROADMAP.md", b"mine too", at=self.home)
        self.undo()
        aside = self.home / tidy.ARCHIVE / run["id"] / "undone"
        self.assertEqual((aside / "inbox.md").read_bytes(), b"mine")
        self.assertEqual((aside / "ROADMAP.md").read_bytes(), b"mine too")
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), b"# Old plan\r\nline\r\n")

    def test_empty_leaves_a_run_that_was_cut_short(self):
        p = self.plan()
        with self.dies("_move", 1), self.assertRaises(KeyboardInterrupt):
            self.apply(p)
        before = tree(self.home)
        got = tidy.empty(str(self.docs), str(self.home), sources=True)
        self.assertEqual((got["deleted"], len(got["problems"]), "cut short" in got["problems"][0]), (0, 1, True))
        self.assertEqual(tree(self.home), before)

    def test_undo_after_a_run_cut_short(self):
        before, p = tree(self.home), self.plan()
        with self.dies("_move", 1), self.assertRaises(KeyboardInterrupt):
            self.apply(p)
        self.assertNotEqual(tree(self.home), before)
        self.undo()
        self.assertEqual(tree(self.home), before)

    def test_undo_after_a_run_cut_short_between_a_text_and_its_note(self):
        before = tree(self.home)
        for saves in (1, 2):                            # the plan is written; then the new document too
            with self.dies("_save", saves), self.assertRaises(KeyboardInterrupt):
                self.apply()
            self.assertNotEqual(tree(self.home), before)
            self.assertEqual(self.undo()["problems"], [])
            self.assertEqual(tree(self.home), before)

    def test_undo_after_a_run_cut_short_leaves_what_somebody_else_wrote(self):
        with self.dies("_save", 1), self.assertRaises(KeyboardInterrupt):
            self.apply()                                # inbox.md was not written yet
        self.put("inbox.md", b"mine")
        self.undo()
        self.assertEqual((self.docs / "inbox.md").read_bytes(), b"mine")

    def test_a_copy_cut_short_is_never_put_back(self):
        before = tree(self.home)
        with mock.patch.object(tidy.shutil, "copystat", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.apply()
        self.assertEqual(self.undo()["problems"], [])
        self.assertEqual(tree(self.home), before)

    def test_a_damaged_copy_is_a_problem_and_the_plan_stays(self):
        run = self.apply()
        kept = self.home / tidy.ARCHIVE / run["id"] / "replaced" / "ROADMAP.md"
        whole = kept.read_bytes()
        kept.write_bytes(whole[:4])
        got = self.undo()
        self.assertEqual((got["state"], got["problems"]), ("undoing", ["ROADMAP.md: its earlier text in the archive is damaged"]))
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), b"# New plan\n")
        kept.write_bytes(whole)
        self.assertEqual(self.undo()["state"], "undone")
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), whole)

    def test_words_typed_between_two_tries_of_undo_are_kept(self):
        run, real = self.apply(), os.replace
        self.put("ROADMAP.md", b"typed first", at=self.home)

        def locked(a, b):
            if str(b) == str(self.home / "ROADMAP.md"):
                raise PermissionError(13, "in use")
            return real(a, b)
        with mock.patch.object(tidy.os, "replace", locked):
            self.assertEqual(self.undo()["problems"], ["ROADMAP.md: in use"])
        self.put("ROADMAP.md", b"typed since", at=self.home)
        self.assertEqual(self.undo()["problems"], [])
        aside = self.home / tidy.ARCHIVE / run["id"] / "undone"
        self.assertEqual({f.read_bytes() for f in aside.glob("ROADMAP*")}, {b"typed first", b"typed since"})
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), b"# Old plan\r\nline\r\n")

    def test_a_plan_that_cannot_be_read_is_a_problem_and_is_not_overwritten(self):
        run, plan, real = self.apply(), self.home / "ROADMAP.md", tidy.fingerprint
        plan.write_bytes(b"typed since")
        with mock.patch.object(tidy, "fingerprint", lambda p: None if str(p) == str(plan) else real(p)):
            got = self.undo()
        self.assertEqual((got["state"], got["problems"]), ("undoing", ["ROADMAP.md: it cannot be read now"]))
        self.assertEqual(plan.read_bytes(), b"typed since")
        self.assertEqual(self.undo()["state"], "undone")
        self.assertEqual((self.home / tidy.ARCHIVE / run["id"] / "undone" / "ROADMAP.md").read_bytes(), b"typed since")
        self.assertEqual(plan.read_bytes(), b"# Old plan\r\nline\r\n")

    def test_an_undo_cut_short_is_finished_and_leaves_what_was_typed_after_it(self):
        # It dies after a text is back but before that is noted, or at the first entry.
        plan, new = self.home / "ROADMAP.md", self.docs / "inbox.md"
        for name, after in (("_save", 2), ("_save", 4), ("_bring_back", 0)):
            with self.subTest(name=name, after=after):
                run = self.apply()
                with self.dies(name, after), self.assertRaises(KeyboardInterrupt):
                    self.undo()
                self.assertEqual(plan.read_bytes(), b"# Old plan\r\nline\r\n")
                plan.write_bytes(b"typed after")
                gone = not new.exists()
                self.assertEqual(gone, (name, after) != ("_save", 2))
                if gone:
                    new.write_bytes(b"somebody's")
                got = self.undo()
                self.assertEqual((got["state"], got["problems"]), ("undone", []))
                self.assertEqual(plan.read_bytes(), b"typed after")
                self.assertEqual(new.exists() and new.read_bytes(), gone and b"somebody's")
                self.assertTrue((self.docs / "#1 Inbox.md").exists())
                self.assertEqual((self.home / tidy.ARCHIVE / run["id"] / "undone" / "inbox.md").read_bytes(), b"# Inbox\n")
                new.unlink(missing_ok=True)
                self.put("ROADMAP.md", b"# Old plan\r\nline\r\n", at=self.home)

    def test_a_copy_that_is_gone_is_a_problem_every_time(self):
        run = self.apply()
        (self.home / tidy.ARCHIVE / run["id"] / "replaced" / "ROADMAP.md").unlink()
        for _ in range(2):
            self.assertEqual(self.undo()["problems"], ["ROADMAP.md: its earlier text is not in the archive"])
        self.assertEqual((self.home / "ROADMAP.md").read_bytes(), b"# New plan\n")

    def test_a_document_that_is_gone_from_the_archive_is_named_and_the_undo_ends(self):
        run = self.apply()
        folder = self.home / tidy.ARCHIVE / run["id"] / "Documents"
        gone, back = [i["rel"] for i in run["items"] if i["state"] == "moved" and (folder / i["rel"]).is_file()][:2]
        (folder / gone).unlink()
        (folder / back).rename(self.docs / back)                 # as an undo cut short leaves it
        got = self.undo()
        self.assertEqual(got["problems"], [f"{gone}: it is no longer in the archive"])
        self.assertEqual(got["state"], "undone")
        with self.assertRaisesRegex(tidy.Refused, "no tidy-up to undo"):
            self.undo()

    def test_restore_one(self):
        run = self.apply()
        got = tidy.restore(str(self.docs), run["id"], "#3 Shots")
        self.assertEqual(got["to"], "#3 Shots")
        self.assertEqual((self.docs / "#3 Shots/deep/b.png").read_bytes(), b"\x89PNG\x01")
        with self.assertRaises(tidy.Refused):
            tidy.restore(str(self.docs), run["id"], "#3 Shots")
        with self.assertRaises(tidy.Refused):
            tidy.restore(str(self.docs), run["id"], "../ROADMAP.md")

    def test_restore_beside_a_newer_file_of_the_name(self):
        run = self.apply()
        self.put("#1 Inbox.md", b"newer")
        got = tidy.restore(str(self.docs), run["id"], "#1 Inbox.md")
        self.assertEqual(got["to"], "#1 Inbox (restored).md")
        self.assertEqual((self.docs / "#1 Inbox.md").read_bytes(), b"newer")
        self.assertEqual((self.docs / got["to"]).read_bytes(), b"# Inbox, first\n")


class Emptied(Base):
    def left(self, run):
        base = self.home / tidy.ARCHIVE / run["id"]
        return sorted(str(f.relative_to(base)) for f in base.rglob("*") if f.is_file())

    def test_the_sources_stay_unless_they_are_asked_for_too(self):
        before = tree(self.docs)
        run = self.apply()
        got = tidy.empty(str(self.docs), str(self.home))
        self.assertEqual((got["deleted"], got["stayed"], got["problems"]), (1, 2, []))
        self.assertEqual(self.left(run), ["Documents/#1 Inbox.md", "Documents/AB-2-inbox-again.html", "tidy.json"])
        self.assertEqual(sorted(a["rel"] for a in tidy.archived(str(self.docs))), ["#1 Inbox.md", "AB-2-inbox-again.html"])
        now = tree(self.home)
        with self.assertRaisesRegex(tidy.Refused, "emptied"):
            tidy.undo(str(self.home), str(self.docs))
        self.assertEqual(tree(self.home), now)
        tidy.restore(str(self.docs), run["id"], "#1 Inbox.md")                  # what is still there can come back
        self.assertEqual(tree(self.docs)["#1 Inbox.md"], before["#1 Inbox.md"])
        self.assertEqual(tidy.empty(str(self.docs), str(self.home), sources=True)["deleted"], 1)
        self.assertEqual(self.left(run), ["tidy.json"])
        self.assertTrue((self.docs / "#1 Inbox.md").exists())

    def test_a_link_is_removed_and_never_followed(self):
        out = self.put("precious.md", b"mine", at=self.home.parent / "elsewhere")
        run = self.apply()
        shots = self.home / tidy.ARCHIVE / run["id"] / "Documents" / "#3 Shots"
        (shots / "link").symlink_to(out.parent)
        self.assertEqual(tidy.empty(str(self.docs), str(self.home))["problems"], [])
        self.assertFalse(shots.exists())
        self.assertEqual(out.read_bytes(), b"mine")

    def test_what_could_not_be_deleted_is_said_and_goes_with_the_next_press(self):
        run = self.apply()
        with mock.patch.object(tidy.shutil, "rmtree", side_effect=OSError(13, "Permission denied")):
            got = tidy.empty(str(self.docs), str(self.home))
        self.assertEqual(got["deleted"], 0)
        self.assertTrue(any("#3 Shots" in x for x in got["problems"]))
        self.assertEqual(tidy.empty(str(self.docs), str(self.home))["deleted"], 1)
        self.assertNotIn("Documents/#3 Shots/a.png", self.left(run))


class OldLinks(Base):
    def open(self, raw, bases=()):
        fp, how = file_refs.resolve(raw, list(bases), search=[], moved=lambda p: tidy.moved_to(p, str(self.docs)))
        return (fp.read_bytes() if fp else None), how

    def test_an_old_path_opens_the_archived_file(self):
        self.apply()
        self.assertEqual(self.open(str(self.docs / "#1 Inbox.md")), (b"# Inbox, first\n", "moved"))
        self.assertEqual(self.open("Documents/#3 Shots/deep/b.png", [str(self.home)]), (b"\x89PNG\x01", "moved"))
        self.assertEqual(self.open(str(self.docs / "never.md")), (None, ""))

    def test_a_file_that_is_there_wins(self):
        self.apply()
        self.put("#1 Inbox.md", b"newer")
        self.assertEqual(self.open(str(self.docs / "#1 Inbox.md")), (b"newer", "absolute"))

    def test_an_archived_page_finds_a_neighbour_that_stayed(self):
        run = self.apply()
        at = self.home / tidy.ARCHIVE / run["id"] / "Documents"
        self.assertEqual(self.open("Wordmark.md", [str(at)]), (b"in use", "moved"))

    def test_after_a_restore_beside_and_after_undo(self):
        run = self.apply()
        self.put("#1 Inbox.md", b"newer")
        tidy.restore(str(self.docs), run["id"], "#1 Inbox.md")
        os.remove(self.docs / "#1 Inbox.md")
        self.assertEqual(self.open(str(self.docs / "#1 Inbox.md"))[0], b"# Inbox, first\n")
        self.undo()
        self.assertEqual(self.open(str(self.docs / "inbox.md"))[0], b"# Inbox\n")   # what the run wrote

    def test_the_hub_opens_it_by_every_way_a_link_is_read(self):
        import dashboard as d
        self.apply()
        old = str(self.docs / "#1 Inbox.md")
        with mock.patch.object(d, "protected_places", return_value=[(str(self.home), str(self.docs))]), \
                mock.patch.object(d, "workspace_access_ok", return_value=True):
            fp, how = d.resolve_file_ref_how(old)
            self.assertEqual((fp.read_bytes(), how), (b"# Inbox, first\n", "moved"))
            says = d.link_verdict(old, [], [], None, lambda p: True)
            self.assertEqual((says["status"], says.get("fix")), ("fixed", str(fp)))
            if os.name != "nt":
                self.assertEqual(d.resolve_file_at("p" + quote(old)).read_bytes(), b"# Inbox, first\n")


if __name__ == "__main__":
    unittest.main()

"""GitHub issue 79, step 1 (ED-446): simple names for new files.

* file_names: ``is_simple`` and ``suggest`` on many names (spaces, ``#``,
  ``%``, accents, emoji, dates, already simple names, task references);
* name_notes: a new name that breaks the rule in a Documents folder or a task
  folder is told once, never for a simple name, an old file, a copy that kept
  an old time, a checkout's source file, or twice; the state survives a
  restart; nothing is ever renamed;
* the hub: a task's turn end or chat message looks at its folders on the
  history's thread and types one ``[file name]`` line to that task; another
  task's numbered file is left for that task; the PO's plan page is the hub's;
* the instructions: the task brief, the PO charter and the skill say so.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import file_names  # noqa: E402
import name_notes  # noqa: E402
import project_docs  # noqa: E402
from tests.test_documents_project import Hub  # noqa: E402

SKILL = (ROOT / "skills" / "ensemble" / "SKILL.md").read_text(encoding="utf-8")


class IsSimple(unittest.TestCase):
    def test_simple(self):
        for n in ("ED-24-slack-channel-per-shared-initiative.md", "README.md", "notes_v2.md",
                  "2026-11-30-standup.md", "a", "x.tar.gz", "PO-plan.html", "ED-24", "file.PNG"):
            self.assertTrue(file_names.is_simple(n), n)

    def test_not_simple(self):
        for n in ("#24 Plan.md", "Screen layout.png", "100%.md", "why?.md", '"q".md', "it's.md",
                  "Réunion.md", "🚀.png", "a/b.md", "a\\b.md", "", ".", "..", "-x.md", "tab\there.md",
                  "x&y.md", "x+y.md", "(1).md", "a[1].md", "a,b.md", "a;b.md", "a=b.md", "ß.md", "a~b.md",
                  "note.md\n", "\nnote.md", "note\r.md"):
            self.assertFalse(file_names.is_simple(n), n)


class Suggest(unittest.TestCase):
    CASES = [
        # (name, task_ref, key) -> suggested
        (("#24 A Slack channel per shared initiative.md", "ED-24", None), "ED-24-slack-channel-per-shared-initiative.md"),
        (("#24 A Slack channel per shared initiative.md", None, "ED"), "ED-24-slack-channel-per-shared-initiative.md"),
        (("Slack channel per shared initiative.md", "ED-24", None), "ED-24-slack-channel-per-shared-initiative.md"),
        (("#446 Plans", None, "ED"), "ED-446-plans"),
        (("ED-24 Slack channel.md", None, None), "ED-24-slack-channel.md"),
        (("ED-24 Slack channel.md", "ED-9", None), "ED-24-slack-channel.md"),
        (("Screen layout.png", None, None), "screen-layout.png"),
        (("Screen   layout -- v2 .png", None, None), "screen-layout-v2.png"),
        (("100% done?.md", None, None), "100-done.md"),
        (('"Quoted" & it\'s.txt', None, None), "quoted-and-it-s.txt"),
        (("Réunion d'équipe.md", None, None), "reunion-d-equipe.md"),
        (("Straße Æsir Øl.md", None, None), "strasse-aesir-ol.md"),
        (("🚀 Launch plan 🎉.html", "ED-9", None), "ED-9-launch-plan.html"),
        (("🎉.png", None, None), "file.png"),
        (("🎉.png", "ED-9", None), "ED-9.png"),
        (("Notes 2026_11_30.md", None, None), "notes-2026-11-30.md"),
        (("Notes 2026.11.30.md", None, None), "notes-2026-11-30.md"),
        (("Standup 30.11.2026.md", None, None), "standup-2026-11-30.md"),
        (("Standup 2026-11-30.md", None, None), "standup-2026-11-30.md"),
        (("Version 1.2 notes.md", None, None), "version-1.2-notes.md"),
        (("The plan.md", "ED-1", None), "ED-1-plan.md"),
        (("Report 1.PDF", None, None), "report-1.pdf"),
        (("Report.PDF", None, None), "Report.PDF"),
        (("README.md", None, None), "README.md"),
        (("ED-24-slack.md", "ED-24", None), "ED-24-slack.md"),
        (("notes.md", "ED-3", None), "ED-3-notes.md"),
        (("step-2 plan.md", None, None), "step-2-plan.md"),
    ]

    def test_cases(self):
        for (name, ref, key), want in self.CASES:
            with self.subTest(name=name, ref=ref, key=key):
                got = file_names.suggest(name, ref, key)
                self.assertEqual(got, want)
                self.assertTrue(file_names.is_simple(got))

    def test_always_simple_and_bounded(self):
        for name in ("x" * 300 + " y.md", "###", "   ", "%%%.md", "...", "-.-", "#", "🎉"):
            got = file_names.suggest(name)
            self.assertTrue(file_names.is_simple(got), (name, got))
            self.assertLessEqual(len(got), file_names.MAX_STEM + 9)

    def test_simple_names_are_kept(self):
        for n in ("README.md", "ROADMAP.md", "ED-12-x.md", "a_b.c"):
            self.assertEqual(file_names.suggest(n), n)

    def test_task_ref_of(self):
        self.assertEqual(file_names.task_ref_of("ED-24-x.md"), "ED-24")
        self.assertEqual(file_names.task_ref_of("ED-024 x.md"), "ED-24")
        self.assertEqual(file_names.task_ref_of("step-2-x.md"), "", "a lower-case word is no key")
        self.assertEqual(file_names.task_ref_of("#24 x.md"), "")


class DocumentsList(unittest.TestCase):
    def test_both_kinds_of_names_name_their_task(self):
        self.assertEqual(project_docs.doc_title("#12 Short title.md"), (12, "Short title"))
        self.assertEqual(project_docs.doc_title("ED-12-short-title.md", "ED"), (12, "short-title"))
        self.assertEqual(project_docs.doc_title("ED-12-plans", "ED"), (12, "plans"))
        self.assertEqual(project_docs.doc_title("ROADMAP.md", "ED"), (None, "ROADMAP"))
        self.assertEqual(project_docs.doc_title("step-2-plan.md", "ED"), (None, "step-2-plan"))

    def test_only_the_projects_own_key_names_a_task(self):
        for name, title in (("PO-2026-11-30-review.md", "PO-2026-11-30-review"),
                            ("RFC-2616-x.md", "RFC-2616-x"), ("COVID-19-report.md", "COVID-19-report"),
                            ("OPT-12-plan.md", "OPT-12-plan"), ("ED-12-plan.md", "ED-12-plan")):
            want_no = 12 if name == "ED-12-plan.md" else None
            got = project_docs.doc_title(name, "ED")
            if want_no:
                self.assertEqual(got, (12, "plan"), name)
            else:
                self.assertEqual(got, (None, title), name)
        self.assertEqual(project_docs.doc_title("ED-12-plan.md"), (None, "ED-12-plan"), "no key: no task")

    def test_the_list_reads_the_key(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("ED-12-plan.md", "PO-2026-11-30-review.md", "COVID-19-report.md", "ED-13-pics/a.md"):
                _touch(Path(d) / n)
            items = project_docs.list_documents(d, "", key="ED")["items"]
            got = {i["rel"]: (i["no"], i["title"], i["group"]) for i in items}
            self.assertEqual(got["ED-12-plan.md"], (12, "plan", ""))
            self.assertEqual(got["PO-2026-11-30-review.md"], (None, "PO-2026-11-30-review", ""))
            self.assertEqual(got["COVID-19-report.md"], (None, "COVID-19-report", ""))
            self.assertEqual(got["ED-13-pics/a.md"], (13, "a", "pics"))


def _touch(p: Path, t: float | None = None) -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("x", encoding="utf-8")
    if t is not None:
        os.utime(p, (t, t))
    return p


class Notes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        b = Path(self.tmp.name)
        self.docs, self.task, self.state = b / "Documents", b / "my-task", b / "state" / "name-notes.json"
        self.docs.mkdir()
        self.task.mkdir()
        old = time.time() - 60
        _touch(self.docs / "#12 Old plan.md", old)
        _touch(self.docs / "#13 Old folder" / "Old picture.png", old)
        os.utime(self.docs / "#13 Old folder", (old, old))
        _touch(self.task / "Old notes.md", old)
        self.notes = name_notes.Notes(self.state)
        self.assertTrue(self.notes.fresh)
        self.assertEqual(self.notes.check(str(self.docs)), [], "nothing before the baseline")
        self.assertEqual(self.notes.baseline([str(self.docs), str(self.task)], now=time.time() - 30), 4)

    def names(self, found):
        return [(Path(f["path"]).name, f["suggest"]) for f in found]

    def test_a_new_bad_name_is_told_once(self):
        _touch(self.docs / "#446 New plan.md")
        found = self.notes.check(str(self.docs), task_ref="ED-446", key="ED")
        self.assertEqual(self.names(found), [("#446 New plan.md", "ED-446-new-plan.md")])
        self.assertTrue((self.docs / "#446 New plan.md").exists(), "never renamed")
        self.assertEqual(self.notes.check(str(self.docs), task_ref="ED-446"), [], "not while its note waits")
        self.notes.told(found, True)
        self.assertEqual(self.notes.check(str(self.docs), task_ref="ED-446"), [], "never twice")
        again = name_notes.Notes(self.state)
        self.assertFalse(again.fresh)
        self.assertEqual(again.check(str(self.docs), task_ref="ED-446"), [], "not after a restart either")

    def test_a_note_that_was_not_typed_is_tried_again(self):
        _touch(self.docs / "#446 New plan.md")
        found = self.notes.check(str(self.docs), task_ref="ED-446")
        self.notes.told(found, False)
        again = self.notes.check(str(self.docs), task_ref="ED-446")
        self.assertEqual(self.names(again), self.names(found))
        restarted = name_notes.Notes(self.state)
        self.assertEqual(self.names(restarted.check(str(self.docs), task_ref="ED-446")), self.names(found),
                         "not typed before a restart: named after it")

    def test_good_names_old_files_and_edits_are_never_told(self):
        _touch(self.docs / "ED-446-new-plan.md")
        _touch(self.docs / "#12 Old plan.md")                     # an old file, edited now
        _touch(self.docs / "#13 Old folder" / "new-picture.png")  # a simple file in an old folder
        self.assertEqual(self.notes.check(str(self.docs), task_ref="ED-446"), [])

    def test_a_new_folder_and_a_file_in_it(self):
        _touch(self.docs / "#446 Drawings" / "Layout options.html")
        found = self.notes.check(str(self.docs), task_ref="ED-446", key="ED")
        self.assertEqual(sorted(self.names(found)), [("#446 Drawings", "ED-446-drawings"),
                                                     ("Layout options.html", "ED-446-layout-options.html")])

    def test_a_copy_that_kept_an_old_time_is_not_new(self):
        _touch(self.docs / "#9 Migrated report.md", time.time() - 86400 * 30)
        self.assertEqual(self.notes.check(str(self.docs)), [])
        os.utime(self.docs / "#9 Migrated report.md")
        self.assertEqual(self.notes.check(str(self.docs)), [], "made known: an edit later says nothing")

    def test_a_task_folder_skips_checkouts_seats_and_attachments(self):
        _touch(self.task / "repo" / "My Source File.py")
        _touch(self.task / "claude" / "Seat notes.md")
        _touch(self.task / "attachments" / "Screenshot 2026-11-30 at 10.00.png")
        _touch(self.task / ".claude" / "Hidden thing.json")
        _touch(self.task / "worktree" / "Other code.py")
        _touch(self.task / "other task" / "task.json")
        _touch(self.task / "other task" / "Its notes.md")
        _touch(self.task / "Review notes.md")
        found = self.notes.check(str(self.task), skip=[str(self.task / "worktree")], task_ref="ED-446")
        self.assertEqual(self.names(found), [("Review notes.md", "ED-446-review-notes.md")])

    def test_left_alone_and_not_mine(self):
        _touch(self.docs / "PO Plan.html")
        _touch(self.docs / "#45 Their plan.md")
        _touch(self.docs / "My plan.md")
        mine = lambda n: name_notes.task_no_in(n) in (None, 446)  # noqa: E731
        found = self.notes.check(str(self.docs), leave={"PO Plan.html"}, task_ref="ED-446", mine=mine)
        self.assertEqual(self.names(found), [("My plan.md", "ED-446-my-plan.md")])
        theirs = self.notes.check(str(self.docs), leave={"PO Plan.html"}, task_ref="ED-45", key="ED")
        self.assertEqual(self.names(theirs), [("#45 Their plan.md", "ED-45-their-plan.md")],
                         "left for its own task, which is told then")

    def test_a_folder_that_appears_later_holds_new_files(self):
        later = Path(self.tmp.name) / "new-task"
        _touch(later / "Fresh notes.md")
        self.assertEqual(self.names(self.notes.check(str(later), task_ref="ED-447")),
                         [("Fresh notes.md", "ED-447-fresh-notes.md")])

    def test_the_line(self):
        found = [{"path": f"/d/#1 N{i}.md", "name": f"#1 N{i}.md", "suggest": f"ED-1-n{i}.md"} for i in range(7)]
        one = name_notes.line(found[:1])
        self.assertTrue(one.startswith(name_notes.PREFIX))
        self.assertIn("`/d/#1 N0.md` should be `ED-1-n0.md`", one)
        self.assertIn("renames nothing", one)
        self.assertNotIn("\n", one)
        many = name_notes.line(found)
        for i in range(7):
            self.assertIn(f"`/d/#1 N{i}.md` should be `ED-1-n{i}.md`", many, "every name with its suggestion")
        self.assertEqual(dashboard.hub_input_kind(many)["kind"], "filename")

    def test_a_full_note_leaves_the_rest_for_the_next(self):
        n = name_notes.MAX_IN_LINE + 5
        for i in range(n):
            _touch(self.docs / f"New note {i:02}.md")
        first = self.notes.check(str(self.docs), task_ref="ED-446")
        self.assertEqual(len(first), name_notes.MAX_IN_LINE)
        self.notes.told(first, True)
        second = self.notes.check(str(self.docs), task_ref="ED-446")
        self.assertEqual(len(second), 5)
        self.notes.told(second, True)
        self.assertEqual(len({f["name"] for f in first + second}), n, "each named once, none lost")
        self.assertEqual(self.notes.check(str(self.docs), task_ref="ED-446"), [])

    def test_a_file_made_while_the_first_look_waits_is_new(self):
        fresh = name_notes.Notes(Path(self.tmp.name) / "other-state.json")
        since = time.time() - 30
        _touch(self.docs / "Made at start.md")             # after the hub started, before the look
        fresh.baseline([str(self.docs), str(self.task)], now=since)
        self.assertEqual(fresh.since, since)
        self.assertEqual(self.names(fresh.check(str(self.docs), task_ref="ED-446")),
                         [("Made at start.md", "ED-446-made-at-start.md")])
        self.assertEqual(fresh.check(str(self.docs)), [], "the old ones stay known")


class TheHub(Hub):
    """The hub: a task's turn end or chat message, its folders, one line."""

    def setUp(self):
        super().setUp()
        dashboard._NAME_NOTES = None
        dashboard._NAME_NOTES_ASKED.clear()
        self.addCleanup(dashboard._NAME_NOTES_ASKED.clear)
        # The worker runs in the test's thread (self.run_notes), not its own.
        for name, value in (("_NAME_NOTES_SINCE", time.time() - 30),):
            p = mock.patch.object(dashboard, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.told = []
        def tell(rid, line, found):
            self.told.append((rid, line))
            dashboard._name_notes().told(found, True)
        p = mock.patch.object(dashboard, "_name_note_tell", tell)
        p.start()
        self.addCleanup(p.stop)
        self.proj = dashboard.find_project(self.pid)
        self.docs = Path(dashboard.project_documents_dir(self.proj))
        self.code = Path(self.tmp.name) / "code"
        _touch(self.code / "Old Source.py", time.time() - 60)
        _touch(self.docs / "#1 Before.md", time.time() - 60)

    def task_room(self, title):
        rid = self.room(title)
        tdir = self.home / title.lower().replace(" ", "-")
        tdir.mkdir(parents=True, exist_ok=True)
        chatroom.patch_room(rid, taskDir=str(tdir))
        self.n = getattr(self, "n", 40) + 1
        chatroom.set_task_number(rid, self.pid, self.n)
        return rid, tdir, chatroom.get_room(rid).get("no")

    def tick(self, *rids):
        for rid in rids:
            dashboard._history_nudge(rid, "turn")
        dashboard._name_notes_tick([])
        dashboard._name_notes_run()

    def test_once_for_a_new_bad_name_in_documents_never_otherwise(self):
        rid, tdir, no = self.task_room("Sort papers")
        self.assertIsInstance(no, int)
        key = dashboard.project_keys().get(self.pid)
        self.tick(rid)                                     # the first run: the baseline
        self.assertEqual(self.told, [])
        self.assertTrue((dashboard.DASHBOARD_DIR / name_notes.STATE_NAME).is_file())
        _touch(self.docs / f"#{no} New plan.md")
        _touch(self.docs / f"{key}-{no}-good-name.md")
        _touch(self.docs / "PO Plan.html")
        _touch(self.docs / "#1 Before.md")                 # an old file, edited
        _touch(self.code / "New Source File.py")           # the code is never looked at
        self.tick(rid)
        self.assertEqual(len(self.told), 1, self.told)
        self.assertEqual(self.told[0][0], rid)
        self.assertIn(f"#{no} New plan.md` should be `{key}-{no}-new-plan.md`", self.told[0][1])
        self.assertTrue(self.told[0][1].startswith("[file name] "))
        self.tick(rid)
        dashboard._name_notes_tick([rid])
        dashboard._name_notes_run()
        self.assertEqual(len(self.told), 1, "never twice")

    def test_a_turn_end_looks_at_the_task_folder(self):
        rid, tdir, no = self.task_room("Sort papers")
        self.tick()
        _touch(tdir / "Scratch notes.md")
        _touch(tdir / "repo" / "Some Source.py")
        _touch(tdir / "TASK-HANDOVER.md")
        dashboard._HISTORY_BUSY.clear()
        sessions = lambda idle: [{"alive": True, "idleSeconds": idle, "meta": {"room": rid}}]  # noqa: E731
        with mock.patch.object(dashboard.ptyrun, "list_sessions", lambda: sessions(0.5)):
            dashboard._history_turn_ends()
        dashboard._name_notes_run()
        self.assertEqual(self.told, [], "still working")
        with mock.patch.object(dashboard.ptyrun, "list_sessions", lambda: sessions(12)):
            dashboard._history_turn_ends()
        dashboard._name_notes_run()
        self.assertEqual(len(self.told), 1)
        self.assertIn("Scratch notes.md", self.told[0][1])
        self.assertNotIn("Some Source", self.told[0][1])

    def test_another_tasks_numbered_file_waits_for_it(self):
        a, _, na = self.task_room("First task")
        b, _, nb = self.task_room("Second task")
        self.tick()
        _touch(self.docs / f"#{nb} Its plan.md")
        self.tick(a)
        self.assertEqual(self.told, [])
        self.tick(b)
        self.assertEqual([r for r, _ in self.told], [b])

    def test_a_numbered_name_in_a_task_folder_is_that_tasks_own(self):
        a, adir, na = self.task_room("First task")
        self.tick()
        _touch(adir / "#45 Foreign name.md")
        self.tick(a)
        self.assertEqual([r for r, _ in self.told], [a])
        self.assertIn("#45 Foreign name.md", self.told[0][1])

    def test_the_history_thread_only_queues(self):
        rid, _, _ = self.task_room("Sort papers")
        with mock.patch.object(dashboard, "load_session_projects", side_effect=OSError("unreadable")), \
                mock.patch.object(dashboard, "_name_notes_baseline", side_effect=OSError("slow disk")):
            dashboard._name_notes_tick([rid])               # returns: nothing runs on this thread
        self.assertEqual(dashboard._NAME_NOTES_ASKED, [rid])
        dashboard._history_nudge(rid, "chat")
        self.assertFalse(any(t.name == "name-notes" for t in __import__("threading").enumerate()),
                         "the worker starts with the hub (start_name_notes), never from a nudge")

    def test_a_failed_first_look_waits_before_the_next(self):
        rid, _, _ = self.task_room("Sort papers")
        walks = []

        def fails():
            walks.append(1)
            raise OSError("a folder that cannot be read")
        p = mock.patch.object(dashboard, "_NAME_NOTES_BASELINE_AFTER", 0.0)
        p.start()
        self.addCleanup(p.stop)
        with mock.patch.object(dashboard, "_name_notes_baseline", fails):
            dashboard._name_notes_tick([])
            dashboard._name_notes_run()
            self.assertEqual(len(walks), 1)
            self.assertGreater(dashboard._NAME_NOTES_BASELINE_AFTER,
                               time.time() + dashboard.NAME_NOTES_BASELINE_RETRY_S - 5)
            dashboard._NAME_NOTES_ASKED.clear()
            for _ in range(5):                              # the next ticks: no new walk
                dashboard._name_notes_tick([])
                dashboard._name_notes_tick([rid])
                dashboard._name_notes_run()
            self.assertEqual(len(walks), 1, "not again on every tick")
            dashboard._NAME_NOTES_BASELINE_AFTER = time.time() - 1   # ten minutes later
            dashboard._name_notes_tick([])
            dashboard._name_notes_run()
            self.assertEqual(len(walks), 2)
        dashboard._NAME_NOTES_BASELINE_AFTER = 0.0
        self.tick(rid)
        self.assertFalse(dashboard._name_notes().fresh, "a look that works then makes the state")

    def test_the_worker_survives_an_error(self):
        def run():
            raise OSError("a folder that cannot be read")
        with mock.patch.object(dashboard, "_name_notes_run", run):
            dashboard._NAME_NOTES_WAKE.set()
            dashboard._name_notes_worker_once(0)            # printed, not raised
        self.assertFalse(dashboard._NAME_NOTES_WAKE.is_set())

    def test_a_task_working_in_the_project_folder_is_not_walked_as_a_task_folder(self):
        rid = self.room("In place")
        chatroom.patch_room(rid, taskDir=str(self.home))
        room = chatroom.get_room(rid)
        folders = dashboard._name_notes_folders(rid, room, self.proj)
        self.assertEqual([f for f, _, _ in folders], [str(self.docs)])


class HeldByAMenu(unittest.TestCase):
    """Review 3: a note an open menu would only queue is not counted as
    typed: it waits, and when it never gets typed its names stay new."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sess = mock.Mock(id="pty-x", meta={"room": "room-x", "identity": "claude"})
        self.typed = []
        for target, attr, value in (
                (dashboard.chatroom, "get_room", lambda rid, public=False: {"id": rid}),
                (dashboard.rotation, "task_owners", lambda room: [{"identity": "claude"}]),
                (dashboard.rotation, "_pty", lambda part: self.sess),
                (dashboard.rotation, "is_rotating", lambda *a: False),
                (dashboard.rotation, "awaiting_handover", lambda *a: False),
                (dashboard.restart_drain, "holding", lambda: False),
                (dashboard.rotation, "_transcript_of", lambda part: ("", lambda p: [])),
                (dashboard.rotation, "_idle", lambda part, rows: True),
                (dashboard.rotation, "_submitted_lately", lambda sess: False),
                (dashboard, "_type_input", lambda sess, line: self.typed.append(line) or True),
                (dashboard.time, "sleep", lambda s: None)):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(dashboard._MENU_HELD, {"pty-x": [("earlier", None, True, None, "")]})
        p.start()
        self.addCleanup(p.stop)

    def test_a_line_a_menu_would_hold_is_not_typed(self):
        self.assertTrue(dashboard._menu_would_hold(self.sess))
        self.assertFalse(dashboard._checkpoint_tell("room-x", "[file name] x", wait_s=0.05, typed_only=True))
        self.assertEqual(self.typed, [], "it waits: a held line could still be dropped")
        self.assertTrue(dashboard._checkpoint_tell("room-x", "checkpoint", wait_s=0.05),
                        "a checkpoint line may still be held by the menu, as before")
        dashboard._MENU_HELD.pop("pty-x")
        self.assertFalse(dashboard._menu_would_hold(self.sess))
        self.assertTrue(dashboard._checkpoint_tell("room-x", "[file name] x", wait_s=0.05, typed_only=True))

    def test_the_name_stays_new_when_its_note_was_not_typed(self):
        docs = Path(self.tmp.name) / "Documents"
        _touch(docs / "Old.md", time.time() - 60)
        notes = name_notes.Notes(Path(self.tmp.name) / "state.json")
        notes.baseline([str(docs)], now=time.time() - 30)
        _touch(docs / "New plan.md")
        found = notes.check(str(docs), task_ref="ED-446")
        calls, real = [], dashboard._checkpoint_tell

        def tell(rid, line, wait_s=900, *, typed_only=False):
            calls.append(typed_only)
            return real(rid, line, 0.05, typed_only=typed_only)
        with mock.patch.object(dashboard, "_name_notes", lambda: notes), \
                mock.patch.object(dashboard, "_checkpoint_tell", tell):
            dashboard._name_note_tell("room-x", name_notes.line(found), found)
            end = time.time() + 5
            while notes.pending and time.time() < end:
                pass                                       # time.sleep is patched out here
        self.assertEqual(calls, [True])
        self.assertEqual(self.typed, [])
        self.assertEqual([f["name"] for f in notes.check(str(docs), task_ref="ED-446")], ["New plan.md"],
                         "not typed: named again after the next turn")


class TheInstructions(unittest.TestCase):
    def test_the_task_brief_and_the_po_charter(self):
        n = dashboard.FILE_NAMES_NOTE
        for words in ("words joined with `-`", "only letters, digits, `-`, `_` and `.`", "`2026-11-30`",
                      "`ED-24-slack-channel-per-shared-initiative.md`", "it never renames anything",
                      "source files in the code keep the code's own conventions"):
            self.assertIn(words, n)
        self.assertIn(n, dashboard.DOCUMENTS_NOTE)
        brief = dashboard.collab_briefing("claude", "engineer", [{"identity": "codex", "role": "reviewer"}], "Do it")
        self.assertIn(n, brief)
        self.assertIn(n, dashboard.SOLO_REPORT_NOTE)
        self.assertNotIn("#<task no>", dashboard.DOCUMENTS_NOTE)
        with mock.patch.object(dashboard, "project_home", lambda p, create=False: "/h"):
            ch = dashboard.made_po_charter({"id": "p1", "name": "P", "kind": "code", "path": "/c"})
        self.assertIn(n, ch)
        self.assertIn("`<task ref>-<short-title>/`", ch)

    def test_the_skill(self):
        self.assertNotIn("Documents/#<", SKILL)
        self.assertNotIn("`#<no> ", SKILL)
        i = SKILL.index("**Simple file names**")
        rule = SKILL[i:SKILL.index("**Visual first", i)]
        for words in ("`ED-24-slack-channel-per-shared-initiative.md`", "`PO-<short-title>.md`",
                      "`2026-11-30`", "Existing files keep their names", "`[file name]`",
                      "never renames anything itself"):
            self.assertIn(words, rule, words)
        spec = SKILL[SKILL.index("## Writing a good spec"):]
        self.assertIn("`Documents/<ref>-<short-title>/`", spec)


if __name__ == "__main__":
    unittest.main()

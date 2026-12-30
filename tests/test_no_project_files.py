"""A task in no project shows its files (#144, the CEO's P102).

A task made with Create and no project runs in a folder of its own under ~/cs
and has no task folder; a past terminal conversation, and a task brought in
from one, runs wherever it was started. Their Workspace (the Files tool, a
phone's Files tab) shows that folder with the components a project's task
has: the tree, the file view, Go to file, Text search, and Changes when it is
a git checkout.

The hub's side (TheHubSide): the file APIs read a folder the task list shows
and nothing outside it; a home folder or a whole drive is too wide to be one
session's folder.

The page (ThePage), in headless Chrome over CDP against a hub in a thread, at
1440 and on a phone (360, 390, 430):

* a task in no project with a .md, a .py and an .html: its tree, each file in
  the file view (Markdown rendered, code highlighted, HTML in its sandbox), Go
  to file, Text search and Changes;
* a task brought in from a terminal conversation, and a past conversation
  (read only), show the folder they ran in;
* an empty folder, a folder that is gone, no folder at all and a folder too
  wide each say so in one line;
* a file in a window of its own (the CEO's P103): with files as panels of
  the dock (#150) the file's panel goes to a window of its own from its ⋯
  (Open in new window) and from a file row's menu, as the panel was (view,
  line, match) and in the hub's theme, in a sized window without the
  browser's bars; one window per file, several files at once; from a docked
  Files tool and from a project's task too; not on a phone. (The page's own
  file window, wsOpenWindow, stays for a page without the dock.)

TheWindowOverTheTailnet: that window is the hub's own page, so the browser's
token cookie opens it and nothing about the token is in its address.

Screenshots go to $ENSEMBLE_SHOTS when it is set. The page tests are skipped
without Node or Chrome.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import attachments  # noqa: E402
from tests import chrome_profile, test_tool_strip  # noqa: E402
from tests import test_app_install as app_install  # noqa: E402
from tests.test_middle import CHROME, NODE  # noqa: E402

INDEX = (ROOT / "index.html").read_text(encoding="utf-8")
GIT = shutil.which("git")


def patches(base: Path) -> list:
    """A hub whose state, projects, ~/cs, transcripts and home are under ``base``."""
    state = base / "state"
    for d in (state, base / "EnsembleProjects", base / "transcripts", base / "cs", base / "home"):
        d.mkdir(parents=True, exist_ok=True)
    return [
        mock.patch.object(dashboard, "HOME", base / "home"),
        mock.patch.object(dashboard, "PROJECTS_ROOT", base / "EnsembleProjects"),
        mock.patch.object(dashboard, "DASHBOARD_DIR", state),
        mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
        mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
        mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
        mock.patch.object(dashboard, "LABELS_FILE", state / "labels.json"),
        mock.patch.object(dashboard, "PROJ_DIR", base / "transcripts"),
        mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
        mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
        mock.patch.object(dashboard, "load_live", lambda: []),
        mock.patch.object(dashboard, "_read_agent_session_files", lambda *a, **k: []),
        mock.patch.object(dashboard, "_SESSION_FOLDERS", {}),
        mock.patch.object(dashboard, "_SESSION_FOLDER_REAL", {}),
        mock.patch.dict(os.environ, {"CODEX_HOME": str(base / "codex")}),
        # Every conversation here is in the temporary folder (#350).
        mock.patch.object(dashboard.loose_sessions, "TEMP_RULE", False),
    ]


def put(path: Path, text: str) -> None:
    """A file with exactly these bytes (no newline translation)."""
    path.write_bytes(text.encode("utf-8"))


def loose_task(title: str) -> dict:
    """A task made with Create and no project, started once."""
    ok, room, err = dashboard.create_task(title, "Write it up.", "", [{"agent": "claude"}])
    assert ok, err
    room["launched"] = True
    chatroom.update_room(room)
    chatroom.post_message(room["id"], "user", "Go on.")
    return chatroom.get_room(room["id"], public=False)


def adopted_task(title: str, cwd: Path | str) -> dict:
    """A task brought in from a terminal conversation: it runs where that was started."""
    room = chatroom.create_room(title, [{"identity": "claude", "agent": "claude", "cwd": str(cwd)}])
    full = chatroom.get_room(room["id"], public=False)
    full.update({"cwd": str(cwd), "mode": "solo", "adopted": True})
    chatroom.update_room(full)
    chatroom.post_message(room["id"], "user", "Carry on.")
    return full


def past_conversation(base: Path, sid: str, cwd: Path) -> None:
    """A terminal conversation's transcript, started in ``cwd``."""
    d = base / "transcripts" / "C--elsewhere"
    d.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "user", "cwd": str(cwd), "sessionId": sid, "timestamp": "2026-09-29T10:00:00Z",
              "message": {"role": "user", "content": "Look at the old numbers"}},
             {"type": "assistant", "cwd": str(cwd), "sessionId": sid, "timestamp": "2026-09-29T10:00:05Z",
              "message": {"role": "assistant", "content": [{"type": "text", "text": "They are in notes.md."}]}}]
    (d / f"{sid}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def listed() -> list[dict]:
    """The task list as the page reads it, loaded afresh."""
    dashboard.invalidate_session_listing()
    return dashboard.load_sessions(300)


def link_dir(target: Path, link: Path) -> bool:
    """``link`` as a folder that is really ``target``; False where neither a
    symbolic link nor a junction can be made."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        pass
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            return True
        except OSError:
            pass
    return False


class TheHubSide(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ens-loose-", ignore_cleanup_errors=True)
        self.base = Path(self.tmp.name)
        self.patches = patches(self.base)
        for p in self.patches:
            p.start()
        dashboard.invalidate_session_listing()
        self.else_ = self.base / "elsewhere"
        self.else_.mkdir()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        dashboard.invalidate_session_listing()
        self.tmp.cleanup()

    def names(self, path) -> list[str]:
        code, res = dashboard.list_dir(str(path))
        self.assertEqual(code, 200, res)
        return [e["name"] for e in res["entries"]]

    def refused(self, path):
        for what, (code, res) in (("dir", dashboard.list_dir(str(path))), ("file", dashboard.read_workspace_file(str(path))),
                                  ("files", dashboard.ws_files(str(path))), ("roots", dashboard.git_roots(str(path))),
                                  ("status", dashboard.git_status(str(path)))):
            self.assertEqual((code, res.get("error")), (403, "path_not_allowed"), f"{what} of {path}")

    def test_a_task_made_without_a_project_has_a_task_folder_under_cs(self):
        room = loose_task("Write the report")
        cwd = Path(room["cwd"])
        self.assertEqual(cwd.parent, self.base / "cs", "it runs in a folder of its own under ~/cs")
        self.assertEqual(room.get("taskDir"), str(cwd), "the task folder is the no-project workspace root")
        self.assertEqual(room.get("projectId"), "")
        row = next(r for r in listed() if r.get("roomId") == room["id"])
        self.assertEqual((row["cwd"], row["taskDir"]), (str(cwd), str(cwd)))
        self.assertNotIn("folderWide", row)
        group = next(g for g in dashboard.build_projects()["projects"] if any(s.get("roomId") == room["id"] for s in g["sessions"]))
        self.assertEqual((group["id"], group["registered"]), ("__unassigned__", False), "the page finds it in Unassigned")

    def test_task_briefing_names_the_folder_for_artifacts(self):
        room = loose_task("Write the report")
        note = dashboard.task_files_briefing(room)
        self.assertIn(f"`{room['taskDir']}`", note)
        self.assertIn("Markdown, HTML, images, styles", note)
        self.assertIn("do not need separate approval", note)

    def test_legacy_no_project_room_gets_the_same_artifact_briefing(self):
        room = loose_task("Write the report")
        room.pop("taskDir", None)
        self.assertIn(str(room["cwd"]), dashboard.task_files_briefing(room))

    def test_project_task_keeps_its_existing_artifact_conventions(self):
        ok, project, err = dashboard.register_project("Project")
        self.assertTrue(ok, err)
        ok, room, err = dashboard.create_task("Write the report", "spec", project["id"], [{"agent": "claude"}])
        self.assertTrue(ok, err)
        self.assertEqual(dashboard.task_files_briefing(room), "")

    def test_both_launch_paths_add_the_artifact_note(self):
        src = Path(dashboard.__file__).read_text(encoding="utf-8")
        for start, end in (("def _launch_room_agent(", "def _mcp_wiring("),
                           ("def _launch_room_agent_pty(", "def _resume_room_agent_pty(")):
            block = src[src.index(start):src.index(end)]
            self.assertIn("task_files_briefing(room_full)", block)

    def test_agent_subfolder_artifact_is_resolved_from_task_chat(self):
        room = loose_task("Write the report")
        agent = Path(room["taskDir"]) / "claude"
        agent.mkdir()
        put(agent / "report.md", "# Report\n")
        listed()
        self.assertEqual(
            dashboard.resolve_file_ref("report.md", room_id=room["id"]),
            agent / "report.md",
        )

    def test_no_project_attachments_stay_in_the_task_folder(self):
        room = loose_task("Write the report")
        self.assertEqual(attachments.folder(room, self.base / "state"), Path(room["taskDir"]) / "attachments")

    def test_its_files_are_read_where_it_runs(self):
        cwd = Path(loose_task("Write the report")["cwd"])
        put(cwd / "README.md", "# Report\n")
        (cwd / "notes").mkdir()
        put(cwd / "notes" / "deep.txt", "deep\n")
        self.assertIn("README.md", self.names(cwd))
        self.assertEqual(self.names(cwd / "notes"), ["deep.txt"])
        code, res = dashboard.read_workspace_file(str(cwd / "README.md"))
        self.assertEqual((code, res.get("text")), (200, "# Report\n"))
        code, res = dashboard.ws_files(str(cwd))
        self.assertEqual(code, 200, res)
        self.assertIn("notes/deep.txt", res["files"])

    def test_dots_do_not_walk_out_of_it(self):
        cwd = Path(loose_task("Write the report")["cwd"])
        put(self.base / "secret.txt", "no\n")
        listed()
        self.refused(cwd / ".." / "..")
        self.refused(cwd / ".." / ".." / "secret.txt")
        self.refused(cwd / "notes" / ".." / ".." / ".." / "state")
        self.assertIsNone(dashboard.resolve_file_at("w/" + "/".join(str(self.base / "secret.txt").replace("\\", "/").split("/")))
                          if os.name == "nt" else dashboard.resolve_file_at("p" + str(self.base / "secret.txt")))

    def test_a_task_brought_in_from_a_conversation_is_read_once_it_is_listed(self):
        work = self.else_ / "work"
        (work / "src").mkdir(parents=True)
        put(work / "plan.md", "# Plan\n")
        put(work / "src" / "tool.py", "print('hi')\n")
        room = adopted_task("Old work", work)
        self.refused(work)                       # no sessions load yet: nothing says it is a session's folder
        row = next(r for r in listed() if r.get("roomId") == room["id"])
        self.assertNotIn("folderWide", row)
        self.assertEqual(self.names(work), ["src", "plan.md"])
        self.assertEqual(self.names(work / "src"), ["tool.py"])
        self.assertEqual(dashboard.read_workspace_file(str(work / "plan.md"))[1].get("text"), "# Plan\n")
        self.assertEqual(sorted(dashboard.ws_files(str(work))[1]["files"]), ["plan.md", "src/tool.py"])
        self.assertEqual(dashboard.git_roots(str(work))[0], 200)
        code, res = dashboard.ws_search(str(work), "hi")
        self.assertEqual(code, 200, res)
        self.assertEqual([f["path"] for f in res["files"]], ["src/tool.py"])
        # A rendered page's own picture or stylesheet comes from its folder too.
        tail = ("w/" + str(work / "plan.md").replace("\\", "/")) if os.name == "nt" else "p" + str(work / "plan.md")
        self.assertEqual(dashboard.resolve_file_at(tail), (work / "plan.md").resolve())

    def test_nothing_outside_its_folder_is_read(self):
        work = self.else_ / "work"
        work.mkdir()
        (self.else_ / "work2").mkdir()            # a name that only starts the same
        put(self.else_ / "work2" / "x.txt", "x\n")
        put(self.else_ / "secret.txt", "no\n")
        adopted_task("Old work", work)
        listed()
        self.assertEqual(dashboard.list_dir(str(work))[0], 200)
        for out in (self.else_, work / "..", work / ".." / "secret.txt", self.else_ / "work2", self.else_ / "work2" / "x.txt",
                    work / ".." / "work2", self.base, self.base / "state"):
            self.refused(out)
        self.assertEqual(dashboard.list_dir(str(work))[1]["parent"], "", "no way up is offered")

    def test_a_link_out_of_its_folder_is_not_followed(self):
        work = self.else_ / "work"
        work.mkdir()
        private = self.else_ / "private"
        private.mkdir()
        put(private / "key.txt", "no\n")
        if not link_dir(private, work / "out"):
            self.skipTest("no links here")
        adopted_task("Old work", work)
        listed()
        self.assertEqual(dashboard.list_dir(str(work))[0], 200)
        self.refused(work / "out")
        self.refused(work / "out" / "key.txt")

    def test_a_past_conversation_s_folder_is_read_too(self):
        old = self.else_ / "old"
        old.mkdir()
        put(old / "notes.md", "# Old numbers\n")
        past_conversation(self.base, "11111111-2222-4333-8444-555555555555", old)
        self.refused(old)
        row = next(r for r in listed() if r["sessionId"] == "11111111-2222-4333-8444-555555555555")
        self.assertEqual(row["cwd"], str(old))
        self.assertFalse(row.get("headless"), "a conversation, not a task")
        self.assertEqual(self.names(old), ["notes.md"])
        self.refused(self.else_)

    def test_a_home_folder_or_a_drive_is_too_wide(self):
        home = self.base / "home"
        (home / "sub").mkdir()
        room = adopted_task("Started at home", home)
        above = adopted_task("Started above home", self.base)
        inside = adopted_task("Started inside home", home / "sub")
        rows = {r.get("roomId"): r for r in listed()}
        self.assertIs(rows[room["id"]].get("folderWide"), True, "the row says why it shows no files")
        self.assertIs(rows[above["id"]].get("folderWide"), True)
        self.assertNotIn("folderWide", rows[inside["id"]])
        self.refused(home)
        self.refused(self.base)
        self.assertEqual(dashboard.list_dir(str(home / "sub"))[0], 200, "a folder inside home is one session's own")
        self.assertEqual(dashboard._session_folder_real(os.path.abspath(os.sep)), "", "a whole drive")
        self.assertEqual(dashboard._session_folder_real(str(home.parent)), "", "above home")

    def test_a_relative_folder_is_no_session_s_folder(self):
        # Never resolved against the hub's own folder (its checkout would become readable).
        self.assertIsNone(dashboard._session_folder_real("relative/x"))
        self.assertIsNone(dashboard._session_folder_real("."))
        if os.name == "nt":
            self.assertIsNone(dashboard._session_folder_real("C:"), "a drive's current folder")
        room = adopted_task("Started nowhere", "relative/x")
        row = next(r for r in listed() if r.get("roomId") == room["id"])
        self.assertNotIn("folderWide", row, "not too wide: just not a folder the hub can name")
        self.assertEqual([f for fs in dashboard._SESSION_FOLDERS.values() for f in fs if "relative" in f], [])
        self.refused(Path.cwd() / "relative" / "x")
        self.refused(Path.cwd())

    def test_a_path_that_cannot_be_resolved_is_refused_not_raised(self):
        work = self.else_ / "work"
        work.mkdir()
        adopted_task("Old work", work)
        listed()
        with mock.patch("os.path.realpath", side_effect=ValueError("embedded null byte")):
            self.assertIsNone(dashboard._session_folder_real(str(work)))
            self.assertFalse(dashboard.session_folder_ok(str(work)))

    def test_the_task_list_survives_a_failure_to_note_the_folders(self):
        work = self.else_ / "work"
        work.mkdir()
        room = adopted_task("Old work", work)

        def boom(folder):
            raise RuntimeError("no")
        with mock.patch.object(dashboard, "_session_folder_known", boom):
            rows = listed()
        self.assertTrue(any(r.get("roomId") == room["id"] for r in rows), "the list is what the page stands on")

    def test_a_folder_is_read_only_while_its_session_is_listed(self):
        work = self.else_ / "work"
        work.mkdir()
        room = adopted_task("Old work", work)
        listed()
        self.assertEqual(dashboard.list_dir(str(work))[0], 200)
        chatroom.delete_room(room["id"])
        listed()
        self.refused(work)

    def test_a_listing_of_another_size_does_not_keep_a_folder_readable(self):
        work = self.else_ / "work"
        work.mkdir()
        room = adopted_task("Old work", work)
        dashboard.invalidate_session_listing()
        dashboard.load_sessions(200)             # /api/sessions with no n
        dashboard.load_sessions(5)               # a script's
        self.refused(work)                       # a one-off size notes nothing
        self.assertEqual(dashboard._SESSION_FOLDERS, {})
        dashboard.load_sessions(300)             # the page's
        dashboard.build_projects()               # the project grouping's, 500
        dashboard.load_sessions(1000)
        self.assertEqual(sorted(dashboard._SESSION_FOLDERS), [300, 500])
        self.assertEqual(dashboard.list_dir(str(work))[0], 200)
        chatroom.delete_room(room["id"])
        dashboard.invalidate_session_listing()
        dashboard.load_sessions(300)
        dashboard.build_projects()
        self.refused(work)

    def test_the_sizes_noted_are_the_ones_the_hub_s_page_loads(self):
        self.assertEqual(dashboard.SESSION_FOLDER_SIZES, frozenset({300, 500}))
        self.assertIn("SESS_FEED.get('/api/sessions?n=300'", INDEX, "the page's task list")
        src = (ROOT / "dashboard.py").read_text(encoding="utf-8")
        grouping = src[src.index("def build_projects() -> dict:"):src.index("# ---- Workspace file browsing")]
        self.assertIn("rows = shown_sessions(500)", grouping, "the project grouping")

    def test_the_check_never_loads_the_list_itself(self):
        # A refused path on a hub just started costs no listing; any open page loads it.
        work = self.else_ / "work"
        work.mkdir()
        adopted_task("Old work", work)
        with mock.patch.object(dashboard, "load_sessions", side_effect=AssertionError("loaded")):
            self.refused(work)
        listed()
        self.assertEqual(dashboard.list_dir(str(work))[0], 200)

    def test_git_answers_for_the_folder_s_own_checkout_only(self):
        if not GIT:
            self.skipTest("needs git")
        repo = self.else_ / "repo"
        (repo / "sub").mkdir(parents=True)
        (repo / "other").mkdir()
        put(repo / "sub" / "mine.txt", "mine\n")
        put(repo / "other" / "secret.txt", "one\n")
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "first")
        put(repo / "other" / "secret.txt", "two\n")
        sha = subprocess.run([GIT, "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, encoding="utf-8").stdout.strip()
        adopted_task("In a part of a checkout", repo / "sub")
        listed()
        sub = str(repo / "sub")
        self.assertEqual(dashboard.list_dir(sub)[0], 200)
        for what, (code, res) in (("status", dashboard.git_status(sub)), ("branch", dashboard.git_status(sub, True)),
                                  ("diff", dashboard.git_diff(sub, "other/secret.txt")),
                                  ("commit", dashboard.git_diff(sub, "other/secret.txt", commit=sha)), ("log", dashboard.git_log(sub))):
            self.assertEqual((code, res.get("error")), (403, "path_not_allowed"), f"{what}: the repository is wider than the folder")
        self.assertEqual(dashboard.git_roots(sub), (200, {"roots": [], "partOf": "repo"}), "and the page is told why there are no changes")
        # A session whose folder is the checkout itself reads it.
        own = self.else_ / "own"
        own.mkdir()
        put(own / "a.txt", "a\n")
        git(own, "init", "-q")
        git(own, "add", ".")
        git(own, "commit", "-q", "-m", "first")
        put(own / "a.txt", "b\n")
        adopted_task("In its own checkout", own)
        listed()
        code, res = dashboard.git_status(str(own))
        self.assertEqual((code, [f["path"] for f in res["files"]]), (200, ["a.txt"]))
        self.assertEqual(dashboard.git_diff(str(own), "a.txt")[0], 200)
        self.assertEqual(dashboard.git_log(str(own))[0], 200)
        self.assertEqual([r["name"] for r in dashboard.git_roots(str(own))[1]["roots"]], ["own"])

    def test_a_project_s_task_is_as_before(self):
        ok, proj, _ = dashboard.register_project("Motors")
        self.assertTrue(ok, proj)
        ok, room, err = dashboard.create_task("Quiet brakes", "spec", proj["id"], [{"agent": "claude"}])
        self.assertTrue(ok, err)
        row = next(r for r in listed() if r.get("roomId") == room["id"])
        self.assertTrue(row["taskDir"])
        self.assertNotIn("folderWide", row)
        self.assertEqual(dashboard.list_dir(row["taskDir"])[0], 200)

    def test_a_folder_is_resolved_once_a_minute_not_on_every_load(self):
        work = self.else_ / "work"
        work.mkdir()
        adopted_task("Old work", work)
        real = dashboard._session_folder_real
        asked = []
        with mock.patch.object(dashboard, "_session_folder_real", lambda f: (asked.append(f), real(f))[1]):
            listed()
            first = len(asked)
            listed()
            listed()
            self.assertGreater(first, 0)
            self.assertEqual(len(asked), first, "the task list loads every two seconds: nothing is resolved again")
            with mock.patch.object(dashboard, "_SESSION_FOLDER_TTL", 0.0):
                listed()
            self.assertEqual(len(asked), 2 * first, "and again once it is old")
        self.assertEqual(dashboard.list_dir(str(work))[0], 200)

    def test_nothing_is_written_through_a_session_s_folder(self):
        # The file operations (upload, mkdir, move, delete) are a documents
        # project's: a session's folder gives them no way in.
        work = self.else_ / "work"
        work.mkdir()
        adopted_task("Old work", work)
        listed()
        with self.assertRaises(dashboard.FileOpRefused) as e:
            dashboard.files_target("")
        self.assertEqual(e.exception.status, 404)


class ThePageCode(unittest.TestCase):
    """What the page does with a row in no project (static checks)."""

    def test_the_tree_is_the_one_component(self):
        roots = INDEX[INDEX.index("function wsRoots(ctx) {"):INDEX.index("// At task scope the project root is filtered")]
        self.assertIn("if (wsLoose(r)) {", roots)
        self.assertIn("push(wsLooseFolder(r), r.headless ? 'This task' : 'This conversation', 'task');", roots)
        self.assertEqual(INDEX.count("function wsMount("), 1, "one tree and viewer, no second copy")
        self.assertEqual(INDEX.count("function wsPanelHtml("), 1)

    def test_a_documents_project_s_row_menu_offers_the_window_too(self):
        menu = INDEX[INDEX.index("function docsMenuOpen(menu, row, rect) {"):INDEX.index("function docsMenuPlace(menu, r) {")]
        self.assertIn("(dir || isPhone() ? '' : item('window', 'Open in new window'))", menu, "a file, and not on a phone")
        self.assertIn("else if (act === 'window') wsOpenWindow(v, c.abs);", INDEX)

    def test_a_phone_hides_the_tab_s_window_button(self):
        phone = INDEX[INDEX.index("/* File tabs: a finger-sized tab and close target"):INDEX.index("/* The path above the file: every crumb")]
        self.assertIn(".wst-win { display: none; }", phone)
        self.assertIn("if (!path || isPhone()) return null;", INDEX)
        self.assertIn("const f = !v.ctx.docs && !isPhone() && e.target.closest('.wse.file[data-path]');", INDEX)

    def test_a_folder_inside_a_larger_checkout_says_why_it_has_no_changes(self):
        line = "this folder is part of a larger git checkout ("
        self.assertIn("tchEmpty(v, rr.partOf ? `No changes to show: " + line + "${rr.partOf}), which is not read from here.`", INDEX, "a task's Changes")
        self.assertIn("'No changes to show: " + line + "' + esc(rr.partOf) + '), which is not read from here.'", INDEX, "a project's Changes")

    def test_a_file_that_is_not_there_gets_no_window(self):
        # A tab whose file is gone, and a roadmap not written yet.
        self.assertIn("(on && !t.missing ? `<span class=\"wst-win\"", INDEX)
        self.assertIn("if (t && !t.missing) wsOpenWindow(v, t.path);", INDEX)

    def test_no_folder_says_why(self):
        self.assertIn("const why = issueEmpty(wsNoFolderWhy(r));", INDEX)
        why = INDEX[INDEX.index("function wsNoFolderWhy(r) {"):INDEX.index("// The roots this context is allowed to see")]
        for line in ("too wide to show as its own folder.", "has no folder.", "'Loading…'"):
            self.assertIn(line, why)


# The launcher (through chrome_profile) and the CDP client, as test_tool_strip has them.
class TheWindowOverTheTailnet(unittest.TestCase):
    """A file's own window (P103) is the hub's /fileview page, asked for by the
    browser that already holds the token's cookie: over the tailnet it opens
    signed in, with no token in its address."""

    def test_the_window_opens_with_the_cookie_and_not_without(self):
        token = app_install.TOKEN
        remote = {**app_install.TheGate.PROXIED, **app_install.TheGate.NAV}
        file = quote(r"C:\work\a b.md", safe="")
        path = "/fileview?path=" + file + "&room=room-1&st=" + quote('{"view":"source","marks":{"source":3}}', safe="")
        with mock.patch.object(dashboard, "ACCESS_TOKEN", token), mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None):
            hub = app_install.Hub()
            try:
                code, h, body = hub.get(path, {**remote, "Cookie": f"ensemble_token={token}"})
                self.assertEqual(code, 200)
                self.assertIn(b'<main id="main"', body, "the file view's page")   # it takes focus since #423 (tabindex)
                code, h, body = hub.get(path, remote)
                self.assertEqual(code, 401, "another browser is asked for the token")
                self.assertIn(b'name="token"', body)
                self.assertEqual(hub.get("/api/ws/file?path=" + file, app_install.TheGate.PROXIED)[0], 401, "and so is what it reads")
            finally:
                hub.close()

    def test_the_page_puts_no_token_in_the_window_s_address(self):
        win = INDEX[INDEX.index("function wsOpenWindow(v, path) {"):INDEX.index("// A file row's menu in a Workspace")]
        self.assertIn("const url = wsFileUrl(v, path) + (t ? '&st=' + encodeURIComponent(JSON.stringify(t.st)) : '');", win)
        self.assertNotIn("token", win)
        self.assertNotIn("token", INDEX[INDEX.index("function wsFileUrl(v, path) {"):INDEX.index("const wsTabName")])


CDP_JS = test_tool_strip.CDP_JS[:test_tool_strip.CDP_JS.index("// The strip, the tool open beside the middle")] + r"""
// The file panel in front: a file is a panel of the dock (#150), in front of its stack (not in a window of its own).
const FRONT_PANEL = `(() => { const d = PD.dock; if (!d || !PD.rt) return null;
  const on = id => { const e = PD.rt.get(id); return !!e && e.kind === 'file' && !d.popWindow(id) && d.isVisible(id) && d.frontOf(id) === id; };
  const id = on(PD.rtLast.file) ? PD.rtLast.file : [...PD.rt.keys()].find(on); return id ? PD.rt.get(id).el : null; })()`;
// The Files pane of the open task, wherever it is (the tool strip's Files, a phone's Files tab), and the file panel in front.
const FILES = `(() => {
  const box = e => { if (!e) return null; const b = e.getBoundingClientRect(); return { x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height), r: Math.round(b.right), b: Math.round(b.bottom) }; };
  const vis = e => !!e && e.getBoundingClientRect().width > 0 && e.getBoundingClientRect().height > 0 && getComputedStyle(e).visibility !== 'hidden';
  const pane = document.getElementById('detail-panel')._panes.workspace, wsp = pane.querySelector('.wsp');
  const v = WS_VIEWS.get('task:' + SELECTED_SID);
  // The file panel on screen (#150: a file is a panel of the dock, in front of its stack).
  const fp = ${FRONT_PANEL};
  const small = (sel, root) => [...(root || pane).querySelectorAll(sel)].filter(vis).map(e => [sel, e.textContent.trim().slice(0, 24), Math.round(e.getBoundingClientRect().width), Math.round(e.getBoundingClientRect().height)])
    .filter(([, , w, h]) => w < 44 - 0.5 || h < 44 - 0.5);
  return { vw: innerWidth, vh: innerHeight, scrollW: document.documentElement.scrollWidth, scrollH: document.documentElement.scrollHeight,
    pane: box(pane), paneShown: vis(pane), mounted: !!wsp, empty: (pane.querySelector('.dp-empty') || {}).textContent || '',
    roots: [...pane.querySelectorAll('.wse.wsroot')].map(e => [e.querySelector('.nm').textContent, (e.querySelector('.wsroot-kind') || {}).textContent || '', e.title]),
    // #447: a row reads by its readable name, the file's own name under it when they differ (.nm-r).
    files: [...pane.querySelectorAll('.wsp-tree .wse.file .nm')].map(e => (e.querySelector('.nm-r') || e).textContent),
    titles: [...pane.querySelectorAll('.wsp-tree .wse.file .nm')].map(e => (e.querySelector('.nm-t') || e).textContent),
    dirs: [...pane.querySelectorAll('.wsp-tree .wse.dir:not(.wsroot) .nm')].map(e => e.textContent),
    notes: [...pane.querySelectorAll('.wsp-tree .wse.none')].map(e => e.textContent),
    noteBoxes: [...pane.querySelectorAll('.wsp-tree .wse.none')].map(e => [Math.round(e.getBoundingClientRect().width), e.scrollWidth, Math.round(e.parentElement.getBoundingClientRect().width)]),
    tabs: [...PD.rt.entries()].filter(([, e]) => e.kind === 'file').map(([id, e]) => [wsTabName(e.path), PD.dock.frontOf(id) === id]),
    own: fp ? vis(fp.querySelector('.wsp-own')) : false,
    crumbs: [...(fp || pane).querySelectorAll('.wsc-list li')].map(e => e.textContent.trim()),
    placeholder: wsp ? wsp.querySelector('.wsf-q').placeholder : '',
    // #447: a Go to file row is its name, then its path on a line of its own.
    results: [...pane.querySelectorAll('.wsf-res .wsr')].map(e => (e.querySelector('.wsr-nm') || e).textContent.replace(/\\s+/g, ' ').trim()),
    resultPaths: [...pane.querySelectorAll('.wsf-res .wsr .wsr-path')].map(e => e.textContent),
    state: wsp ? wsp.querySelector('.wsf-state').textContent : '',
    treePane: wsp ? wsp.classList.contains('ws-tree') : null,
    tree: wsp ? box(wsp.querySelector('.wsp-side')) : null, view: fp ? box(fp.querySelector('.wsp-frames')) : wsp ? box(wsp.querySelector('.wsp-view')) : null,
    treeShown: wsp ? vis(wsp.querySelector('.wsp-side')) : null, viewShown: fp ? vis(fp.querySelector('.wsp-frames')) : wsp ? vis(wsp.querySelector('.wsp-view')) : null,
    frame: fp ? box(fp.querySelector('iframe.wsp-frame.on')) : null,
    rootsOf: v ? v.roots.map(r => [r.label, r.kind]) : null,
    qFont: wsp ? parseFloat(getComputedStyle(wsp.querySelector('.wsf-q')).fontSize) : 0,
    small: [].concat(small('.wsp-tree .wse:not(.none)'), small('.wsf-mode button'), small('.wsf-q'), small('.wsp-bar button, .wsp-bar .wsp-own', fp || pane), small('.wsf-res .wsr')),
    trail: [...document.querySelectorAll('#bar-crumbs [data-crumb]')].filter(vis).map(e => [e.dataset.crumb, e.textContent]),
    top: (() => { const r = typeof barTopTask === 'function' ? barTopTask() : null; return r ? r.roomId : null; })(),
    projName: document.getElementById('proj-switch-name').textContent };
})()`;
// The file showing, as its viewer drew it.
const VIEWER = `(() => {
  const fp = ${FRONT_PANEL};
  const f = fp && fp.querySelector('iframe.wsp-frame.on'); if (!f) return null;
  const d = f.contentDocument, main = d.getElementById('main');
  const page = main.querySelector('iframe');
  return { url: f.contentWindow.location.pathname + f.contentWindow.location.search, title: d.title,
    h1: (main.querySelector('h1') || {}).textContent || '', bold: !!main.querySelector('strong'),
    tokens: [...new Set([...main.querySelectorAll('[class^="tk-"], [class*=" tk-"]')].map(e => e.className))].sort(),
    lines: main.querySelectorAll('[data-n]').length,
    page: page ? { sandbox: page.getAttribute('sandbox'), srcdoc: (page.getAttribute('srcdoc') || '').length > 0,
      h1: (() => { try { return page.contentDocument.querySelector('h1').textContent; } catch (e) { return 'unreadable'; } })(),
      ran: (() => { try { return page.contentDocument.title; } catch (e) { return 'unreadable'; } })() } : null,
    images: page ? (() => { try { return page.contentDocument.images.length; } catch (e) { return -1; } })() : 0,
    err: (main.querySelector('.err') || {}).textContent || '', scrollW: d.documentElement.scrollWidth, vw: f.contentWindow.innerWidth };
})()`;
// cd-pd-ctx: each context's put-away panels since #386 (85fdf65), read as the page's script loads.
const PANEL_KEYS = ['cd-tool-strip', 'cd-tool-open', 'cd-phone-tabs', 'cd-ws-panels', 'cd-chat-panels', 'cd-pd-ctx', 'cd-thread-tabs'];
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = {};
  const page = async (w, h, mobile) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    await c.send('Runtime.enable', {}, sessionId);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: mobile ? 3 : 1, mobile: !!mobile }, sessionId);
    if (mobile) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, sessionId);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const shot = async (name) => { if (!A.shots) return; const r = await c.send('Page.captureScreenshot', { format: 'png' }, sessionId); fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
    const click = async (sel) => {
      const [x, y] = await evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) throw new Error('no ' + ${JSON.stringify(sel)}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
      for (const type of ['mousePressed', 'mouseReleased']) await c.send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 }, sessionId);
    };
    const clickEl = async (expr) => {
      const [x, y] = await evalIn(`(() => { const e = ${expr}; if (!e) throw new Error('no element: ' + ${JSON.stringify(expr.slice(0, 80))}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
      for (const type of ['mousePressed', 'mouseReleased']) await c.send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 }, sessionId);
    };
    const type = text => c.send('Input.insertText', { text }, sessionId);
    const key = async (k, code, vk) => { for (const t of ['keyDown', 'keyUp']) await c.send('Input.dispatchKeyEvent', { type: t, key: k, code, windowsVirtualKeyCode: vk }, sessionId); };
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;' }, sessionId);
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: "try { localStorage.setItem('cd-switcher-view', 'status'); } catch (e) {}" }, sessionId);   // the grouped list: its rows include a project's tasks (#189)
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensListDocked = true;' }, sessionId);   // the task list docked, as before #306 hid it on a computer
    // Each page starts with no remembered layout or file panels: cleared before the page's script reads them
    // (#386's cd-pd-ctx is read as it loads, so a clean-up after boot left the page before's files as tabs),
    // in the page's own document only (its files' frames are documents of this target too).
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: "if (window.top === window) try { Object.keys(localStorage).filter(k => k.startsWith('cd-ws:') || " + JSON.stringify(PANEL_KEYS) + ".includes(k)).forEach(k => localStorage.removeItem(k)); } catch (e) {}" }, sessionId);
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 1 && ALL_ROWS.some(r => r.roomId === ' + JSON.stringify(A.loose) + ')', 30000);
    await until('window.ensBooted === true', 30000);
    // What the page asks window.open for, and the windows it gets.
    await evalIn(`window.__wo = []; (() => { const o = window.open.bind(window); window.open = (u, n, f) => { const w = o(u, n, f); window.__wo.push([u, n, f, !!w]); return w; }; })(); 0`);
    const rclick = async (sel) => {
      const [x, y] = await evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) throw new Error('no ' + ${JSON.stringify(sel)}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
      for (const type of ['mousePressed', 'mouseReleased']) await c.send('Input.dispatchMouseEvent', { type, x, y, button: 'right', clickCount: 1 }, sessionId);
    };
    const skey = async (k, code, vk) => { for (const t of ['keyDown', 'keyUp']) await c.send('Input.dispatchKeyEvent', { type: t, key: k, code, windowsVirtualKeyCode: vk, modifiers: 8 }, sessionId); };
    return { evalIn, until, shot, click, clickEl, rclick, type, key, skey, sessionId, targetId, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const PANE = `document.getElementById('detail-panel')._panes.workspace`;
  // The file windows open now (Dock's pop-out page, the file's panel in it), and one of them as its viewer drew it.
  const wins = async () => (await c.send('Target.getTargets')).targetInfos.filter(t => t.type === 'page' && t.url.includes('popout.html'));
  const WIN = `(() => {
    const fr = document.querySelector('iframe.wsp-frame'); if (!fr || document.readyState !== 'complete') return null;
    let d, fw; try { d = fr.contentDocument; fw = fr.contentWindow; } catch (e) { return null; }
    if (!d || d.readyState !== 'complete' || fw.location.pathname !== '/fileview') return null;
    const main = d.getElementById('main'), page = main && main.querySelector('iframe');
    if (!main || main.querySelector(':scope > .err')) return null;
    const q = new URLSearchParams(fw.location.search);
    return { name: window.name, path: q.get('path'), st: q.get('st'),
      room: q.get('room'), top: window.parent === window, opener: !!window.opener,
      w: innerWidth, h: innerHeight, outer: [outerWidth, outerHeight], bars: [menubar.visible, toolbar.visible, locationbar.visible],
      theme: d.documentElement.dataset.theme || '', title: d.title,
      h1: (main.querySelector('h1') || {}).textContent || '', tokens: main.querySelectorAll('[class^="tk-"], [class*=" tk-"]').length,
      marked: [...main.querySelectorAll('.ln-row.is-marked')].map(e => e.dataset.n), hit: (main.querySelector('mark.fv-hit') || {}).textContent || '',
      view: (main.querySelector('.ln-row') ? 'source' : 'preview'),
      page: page ? { sandbox: page.getAttribute('sandbox'), h1: (() => { try { return page.contentDocument.querySelector('h1').textContent; } catch (e) { return 'unreadable'; } })() } : null };
  })()`;
  const inWin = async (t, ms = 20000) => {
    const { sessionId } = await c.send('Target.attachToTarget', { targetId: t.targetId, flatten: true });
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      try { const r = await c.send('Runtime.evaluate', { expression: WIN, returnByValue: true }, sessionId); if (r.result && r.result.value) return { ...r.result.value, sessionId }; } catch (e) {}
      await sleep(200);
    }
    throw new Error('the window did not draw: ' + t.url);
  };
  // The window a click or a key opened: the one that was not there before.
  const opened = async (before, ms = 10000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < ms) {
      const now = await wins(), t = now.find(x => !before.some(b => b.targetId === x.targetId));
      if (t) return t;
      await sleep(150);
    }
    return null;
  };
  const tool = id => `#po-dock .dk-strip-btn[data-dk-auto="${id}"]`;
  // A file's panel: its id, its element, the ⋯ of the stack of the panel last shown, and a menu item of the dock's
  // open menu.
  const fid = name => `[...PD.rt.keys()].find(k => k.startsWith('file:') && k.endsWith('/' + ${JSON.stringify(name.toLowerCase())}))`;
  const fpanel = name => `(() => { const e = PD.rt.get(${fid(name)}); return e ? e.el : null; })()`;
  const FP_MENU = `PD.rt.get(PD.rtLast.file).el.closest('.dk-stack').querySelector('[data-dk-act="menu"]')`;
  const ITEM = label => `[...document.querySelectorAll('.dk-menu.dk-options [data-dk-app]')].find(x => x.textContent.startsWith(${JSON.stringify(label)}))`;
  const MENU = `(() => { const m = document.querySelector('.dk-menu.dk-options'); if (!m) return null; return { app: [...m.querySelectorAll('[data-dk-app]')].map(b => b.textContent) }; })()`;
  // The front file panel's ⋯ › Open in new window, real clicks (a pop-up needs the gesture); the flyout closed first,
  // as a person would (it lies over the panel at 1440).
  const popOut = async (p) => {
    await p.evalIn('PD.dock.closeFly(); 0'); await sleep(300);
    await p.clickEl(FP_MENU); await sleep(300);
    const menu = await p.evalIn(MENU);
    const before = await wins();
    await p.clickEl(ITEM('Open in new window'));
    const t = await opened(before);
    return { menu, win: t ? await inWin(t) : null };
  };
  // Every panel in a window back in the dock, its window closed.
  const popInAll = async (p) => {
    await p.evalIn(`[...PD.rt.keys()].filter(id => PD.dock.viewMode(id) === 'window').forEach(id => PD.dock.popIn(id)); 0`);
    await sleep(600);
    for (const x of await wins()) await c.send('Target.closeTarget', { targetId: x.targetId });
    await sleep(300);
  };
  const tab = name => `[...document.querySelectorAll('#po-dock .dk-stack .dk-tab')].find(e => e.textContent.trim().startsWith(${JSON.stringify(name)}))`;
  const open = async (p, sid) => {
    await p.evalIn(`openDetail(${JSON.stringify(sid)}); 0`);
    await p.until(`document.body.classList.contains("dp-docked") && SELECTED_SID === ${JSON.stringify(sid)} && document.getElementById('detail-panel').dataset.shell === ${JSON.stringify(sid)}`, 20000);
    await sleep(300);
  };
  // Files on screen: the strip's tool on a desktop, the Files tab on a phone.
  const files = async (p, phone) => {
    if (phone) await p.evalIn(`${tab('Files')}.click(); 0`);
    else if (await p.evalIn('PD.dock.flyOpen()') !== 'workspace') await p.click(tool('workspace'));
    await p.until(`(() => { const x = ${PANE}; return !!x && x.getBoundingClientRect().width > 0 && (!!x.querySelector('.wsp') || !!x.querySelector('.dp-empty')); })()`, 15000);
  };
  const file = name => `${PANE}.querySelector('.wsp-tree .wse.file[data-path$=${JSON.stringify(JSON.stringify(name)).slice(1, -1)}]')`;
  const shown = (p, name) => p.until(`(() => { const id = ${fid(name)}; const e = id && PD.rt.get(id); const f = e && e.el.querySelector('iframe.wsp-frame.on'); try {
    return !!f && PD.dock.frontOf(id) === id && f.contentDocument.readyState === 'complete' && f.contentWindow.location.pathname === '/fileview'
      && decodeURIComponent(f.contentWindow.location.search).includes(${JSON.stringify(name)}) && !f.contentDocument.querySelector('#main > .err'); } catch (e) { return false; } })()`, 20000);
  const view = async (p, name) => {
    await p.until(`!!${file(name)}`, 15000);
    await p.evalIn(`${file(name)}.click(); 0`);
    await shown(p, name); await sleep(500);
    return { files: await p.evalIn(FILES), viewer: await p.evalIn(VIEWER) };
  };
  try {
    // ---- a desktop
    {
      const p = await page(1440, 900);
      await open(p, A.loose);
      out.before = await p.evalIn(`({ strip: [...document.querySelectorAll('#po-dock .dk-strip-right .dk-strip-btn')].map(b => b.getAttribute('aria-label')), docked: document.body.classList.contains('dp-docked') })`);
      await files(p);
      await p.until(`!!${file('README.md')}`, 15000);
      await sleep(300);
      out.tree = await p.evalIn(FILES);
      await p.shot('loose-1440-files');
      out.md = await view(p, 'README.md');
      await p.shot('loose-1440-md');
      out.py = await view(p, 'tool.py');
      await p.shot('loose-1440-py');
      out.html = await view(p, 'page.html');
      out.agentHtml = await view(p, 'agent-output.html');
      await p.shot('loose-1440-html');
      // A folder opens in place.
      await p.evalIn(`${PANE}.querySelector('.wsp-tree .wse.dir:not(.wsroot)[data-path$="notes"]').click(); 0`);
      await p.until(`!!${file('deep.txt')}`, 10000);
      out.folder = await p.evalIn(FILES);
      // Go to file.
      await p.click('#po-dock .wsf-q'); await sleep(150);
      await p.type('tool');
      await p.until(`${PANE}.querySelectorAll('.wsf-res .wsr').length > 0`, 15000); await sleep(300);
      out.goto = await p.evalIn(FILES);
      await p.shot('loose-1440-goto');
      await p.key('Enter', 'Enter', 13);
      await shown(p, 'tool.py'); await sleep(300);
      out.gotoOpened = await p.evalIn(FILES);
      // Text search.
      await p.evalIn(`${PANE}.querySelector('.wsf-mode button[data-mode="text"]').click(); 0`);
      await p.click('#po-dock .wsf-q'); await sleep(150);
      await p.evalIn(`(() => { const q = ${PANE}.querySelector('.wsf-q'); q.value = ''; q.dispatchEvent(new Event('input', { bubbles: true })); })(); 0`);
      await p.type('squeal');
      await p.until(`${PANE}.querySelectorAll('.wsf-res .wsr').length > 1`, 20000); await sleep(300);
      out.text = await p.evalIn(FILES);
      await p.shot('loose-1440-text');
      await p.evalIn(`(() => { const q = ${PANE}.querySelector('.wsf-q'); q.value = ''; q.dispatchEvent(new Event('input', { bubbles: true })); ${PANE}.querySelector('.wsf-mode button[data-mode="files"]').click(); })(); 0`);
      // ---- a file in a window of its own (P103)
      {
        const W = out.windows = {};
        // The hub's theme, so the window shows it is the viewer's own.
        await p.evalIn(`(async () => { localStorage.setItem('cd-theme', 'dark'); await cdTheme.put({ theme: 'dark' }); cdTheme.apply(); })()`);
        W.tabs = (await p.evalIn(FILES)).wins;
        // Its size and place on a large screen, a small one, and with no place known.
        W.feat = await p.evalIn(`[wsWinFeatures({ screen: { availWidth: 2560, availHeight: 1440 }, screenX: 100, screenY: 50 }, 0),
          wsWinFeatures({ screen: { availWidth: 2560, availHeight: 1440 }, screenX: 100, screenY: 50 }, 2),
          wsWinFeatures({ screen: { availWidth: 900, availHeight: 700 }, screenX: -1600, screenY: 0 }, 0), wsWinFeatures({}, 0),
          wsWinName('C:\\\\a\\\\b.md') === wsWinName('c:/a/b.md'), wsWinName('C:\\\\a\\\\b.md') !== wsWinName('C:\\\\a\\\\c.md')]`);
        // The file panel in front (tool.py, left by Go to file): its ⋯ › Open in new window.
        let r1 = await popOut(p);
        W.menu0 = r1.menu; W.py = r1.win;
        W.asked = await p.evalIn('window.__wo.slice()');
        if (A.shots && W.py) { const r = await c.send('Page.captureScreenshot', { format: 'png' }, W.py.sessionId); fs.writeFileSync(path.join(A.shots, 'window-py.png'), Buffer.from(r.data, 'base64')); }
        // A search result opens README.md at its line; its panel's ⋯ › Open in new window: a second window, at that line.
        await files(p);
        await p.evalIn(`${PANE}.querySelector('.wsf-mode button[data-mode="text"]').click(); (() => { const q = ${PANE}.querySelector('.wsf-q'); q.value = 'squeal'; q.dispatchEvent(new Event('input', { bubbles: true })); })(); 0`);
        await p.until(`${PANE}.querySelectorAll('.wsf-res .wsr').length > 1`, 20000); await sleep(300);
        await p.evalIn(`[...${PANE}.querySelectorAll('.wsf-res .wsr')].find(e => e.textContent.includes('brakes **squeal**')).click(); 0`);
        await shown(p, 'README.md'); await sleep(600);
        W.md = (await popOut(p)).win;
        W.two = (await wins()).length;
        // The same file asked for again (its row's menu): its window, not a third.
        await files(p);
        await p.evalIn(`(() => { const q = ${PANE}.querySelector('.wsf-q'); q.value = ''; q.dispatchEvent(new Event('input', { bubbles: true })); ${PANE}.querySelector('.wsf-mode button[data-mode="files"]').click(); })(); 0`);
        await sleep(300);
        await p.until(`!!${file('README.md')}`, 10000);
        await p.rclick('#po-dock .wsp-tree .wse.file[data-path$="README.md"]'); await sleep(300);
        await p.click('#po-dock .dcm .dcm-item[data-act="window"]'); await sleep(800);
        W.again = { count: (await wins()).length, asked: (await p.evalIn('window.__wo.length')), mode: await p.evalIn(`PD.dock.viewMode(${fid('README.md')})`) };
        // A file row's menu (a right click): Open, Open in new window.
        await files(p);
        await p.until(`!!${file('page.html')}`, 10000);
        await p.rclick('#po-dock .wsp-tree .wse.file[data-path$="page.html"]'); await sleep(300);
        W.menu = await p.evalIn(`(() => { const m = ${PANE}.querySelector('.dcm'); if (!m) return null; const b = m.getBoundingClientRect();
          return { head: m.querySelector('.dcm-head').textContent, items: [...m.querySelectorAll('.dcm-item')].map(e => e.textContent), role: m.getAttribute('role'),
            inView: b.left >= 0 && b.top >= 0 && b.right <= innerWidth && b.bottom <= innerHeight, focus: document.activeElement.textContent, fly: PD.dock.flyOpen(), share: FileDrag.canShare() }; })()`);
        await p.shot('window-row-menu');
        before = await wins();
        await p.click('#po-dock .dcm .dcm-item[data-act="window"]');
        t = await opened(before);
        W.html = t ? await inWin(t) : null;
        W.menuGone = await p.evalIn(`!${PANE}.querySelector('.dcm')`);
        W.three = (await wins()).length;
        // Escape closes the menu without opening anything. (The pop-out closed the flyout, as Dock does.)
        await files(p);
        await p.rclick('#po-dock .wsp-tree .wse.file[data-path$="page.html"]'); await sleep(200);
        await p.key('Escape', 'Escape', 27); await sleep(200);
        W.escaped = await p.evalIn(`({ gone: !${PANE}.querySelector('.dcm'), fly: PD.dock.flyOpen() })`);
        // The three back in the dock; Files docked beside the conversation (Dock Pinned): the same from a file opened there.
        await popInAll(p);
        W.back = await p.evalIn(`[...PD.rt.keys()].map(id => PD.dock.viewMode(id))`);
        await files(p);
        await p.click('#po-dock .dk-flyout.open [data-dk-act="menu"]');
        await p.click('.dk-menu.dk-options [data-dk-sub="mode"]');
        await p.click('.dk-menu.dk-submenu [data-dk-menu="mode:pinned"]'); await sleep(600);
        await p.evalIn(`${file('deep.txt')}.click(); 0`);
        await shown(p, 'deep.txt'); await sleep(400);
        W.pinned = { mode: await p.evalIn(`PD.dock.viewMode('workspace')`), win: (await popOut(p)).win };
        // A blocked window says so.
        W.blocked = await p.evalIn(`(() => { const o = window.open; window.open = () => null; let r; try { r = wsOpenWindow(WS_VIEWS.get('task:' + SELECTED_SID), WS_VIEWS.get('task:' + SELECTED_SID).sel); } finally { window.open = o; }
          return { got: r, toast: ((document.getElementById("status") || {}).textContent || "") }; })()`);
        await popInAll(p);
        await p.evalIn(`PD.dock.setViewMode('workspace', 'unpinned'); 0`); await sleep(400);
        await p.evalIn(`(async () => { localStorage.setItem('cd-theme', 'light'); await cdTheme.put({ theme: 'light' }); cdTheme.apply(); })()`);
      }
      // Changes: the folder is a git checkout.
      if (A.git) {
        await p.click(tool('changes'));
        await p.until(`(() => { const x = document.getElementById('detail-panel')._panes.changes; return x.querySelectorAll('.tch-files .chf[data-file]').length > 0; })()`, 20000);
        await sleep(300);
        out.changes = await p.evalIn(`(() => { const x = document.getElementById('detail-panel')._panes.changes;
          return { files: [...x.querySelectorAll('.tch-files .chf[data-file]')].map(e => [e.querySelector('.chst').textContent, e.dataset.file]), head: x.querySelector('.tch-head').textContent.replace(/\\s+/g, ' ').trim(),
            fly: PD.dock.flyOpen(), scrollW: document.documentElement.scrollWidth, vw: innerWidth }; })()`);
        await p.evalIn(`document.getElementById('detail-panel')._panes.changes.querySelector('.tch-files .chf[data-file="tool.py"]').click(); 0`);
        await p.until(`!!document.getElementById('detail-panel')._panes.changes.querySelector('.tch-diff .dr-line, .tch-diff [data-n], .tch-diff [data-o]')`, 15000).catch(() => null);
        out.diff = await p.evalIn(`document.getElementById('detail-panel')._panes.changes.querySelector('.tch-diff').innerText.slice(0, 400)`);
        await p.shot('loose-1440-changes');
      }
      // The other folders: each opened, its Files read.
      out.others = {};
      for (const k of ['empty', 'gone', 'none', 'wide', 'adopted', 'past']) {
        await open(p, A[k]);
        await files(p);
        if (k === 'adopted' || k === 'past') await p.until(`!!${file(k === 'past' ? 'notes.md' : 'plan.md')}`, 15000);
        else if (k === 'empty' || k === 'gone') await p.until(`${PANE}.querySelectorAll('.wsp-tree .wse.none').length > 0 && !${PANE}.querySelector('.wsp-tree .wse.none').textContent.includes('loading')`, 15000);
        await sleep(400);
        out.others[k] = await p.evalIn(FILES);
        await p.shot('loose-1440-' + k);
        if (k === 'wide') {
          // Its Changes gives the same reason, not the hub's refusal.
          await p.click(tool('changes'));
          const NONE = `document.getElementById('detail-panel')._panes.changes.querySelector('.tch-none')`;
          await p.until(`(() => { const x = ${NONE}; return !!x && !x.hidden && x.textContent.length > 0; })()`, 15000);
          out.wideChanges = await p.evalIn(`({ text: ${NONE}.textContent, grid: document.getElementById('detail-panel')._panes.changes.querySelector('.tch').hidden, scrollW: document.documentElement.scrollWidth, vw: innerWidth })`);
          await p.shot('loose-1440-wide-changes');
        }
      }
      // A past conversation's file opens in the same viewer, with no chat to comment into.
      out.pastFile = await view(p, 'notes.md');
      // A project's task is as before: its folder, then its project's.
      await open(p, A.projTask);
      await files(p);
      await p.until(`${PANE}.querySelectorAll('.wse.wsroot').length > 1`, 15000); await sleep(300);
      out.projTask = await p.evalIn(FILES);
      {
        await p.evalIn(`${file('task.json')}.click(); 0`);
        await shown(p, 'task.json'); await sleep(400);
        out.projWindow = (await popOut(p)).win;
        await popInAll(p);
      }
      await p.close();
    }
    // ---- a phone
    for (const [w, h] of [[360, 740], [390, 844], [430, 932]]) {
      const p = await page(w, h, true);
      const o = out['phone' + w] = {};
      // #307: a phone's home is a conversation; the task list is a pane over it.
      await p.evalIn(`phPane('list'); 0`); await sleep(200);
      await p.evalIn(`(() => { const d = document.querySelector('#sw-list details[data-group="unassigned"]'); if (d) d.open = true; return 0; })()`);
      await sleep(200);
      await p.evalIn(`document.querySelector('#sw-list [data-group="unassigned"] .sw-row[data-room="${A.loose}"]').click(); 0`);
      await p.until('document.body.classList.contains("dp-docked") && !!document.querySelector("#detail-panel iframe.dp-session") && document.querySelectorAll("#po-dock .dk-tab").length > 0', 30000);
      await sleep(500);
      o.tabs = await p.evalIn(`[...document.querySelectorAll('#po-dock .dk-stack .dk-tab')].filter(e => e.getBoundingClientRect().width > 0).map(e => e.textContent.trim())`);
      await files(p, true);
      await p.until(`!!${file('README.md')}`, 15000); await sleep(400);
      o.tree = await p.evalIn(FILES);
      await p.shot(`loose-${w}-files`);
      o.md = await view(p, 'README.md');
      await p.shot(`loose-${w}-md`);
      // No window of its own on a phone: no menu item, no row menu, and the function declines.
      o.noWindow = await p.evalIn(`(() => { const v = WS_VIEWS.get('task:' + SELECTED_SID);
        const row = ${PANE}.querySelector('.wsp-tree .wse.file');
        row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 50, clientY: 300 }));
        const own = ${fpanel('README.md')}.querySelector('.wsp-own');
        return { got: wsOpenWindow(v, v.sel), asked: window.__wo.length, menu: !!${PANE}.querySelector('.dcm'), own: !!own && own.getBoundingClientRect().width > 0,
          items: wsPanelMenuItems(v, v.sel, {}).map(i => i.label) }; })()`);
      // Files, first in the panel's path bar: back to the tree; then the code and the page.
      await p.evalIn(`${fpanel('README.md')}.querySelector('.wsp-files').click(); 0`); await sleep(300);
      o.back = await p.evalIn(FILES);
      o.py = await view(p, 'tool.py');
      await p.shot(`loose-${w}-py`);
      await p.evalIn(`${fpanel('tool.py')}.querySelector('.wsp-files').click(); 0`); await sleep(300);
      o.html = await view(p, 'page.html');
      o.agentHtml = await view(p, 'agent-output.html');
      await p.shot(`loose-${w}-html`);
      if (w === 390) {
        // Go to file and Text search, from the tree's pane.
        await p.evalIn(`${fpanel('page.html')}.querySelector('.wsp-files').click(); 0`); await sleep(300);
        await p.evalIn(`(() => { const q = ${PANE}.querySelector('.wsf-q'); q.focus(); q.value = 'tool'; q.dispatchEvent(new Event('input', { bubbles: true })); })(); 0`);
        await p.until(`${PANE}.querySelectorAll('.wsf-res .wsr').length > 0`, 15000); await sleep(300);
        o.goto = await p.evalIn(FILES);
        await p.shot('loose-390-goto');
        await p.evalIn(`${PANE}.querySelector('.wsf-mode button[data-mode="text"]').click(); (() => { const q = ${PANE}.querySelector('.wsf-q'); q.value = 'squeal'; q.dispatchEvent(new Event('input', { bubbles: true })); })(); 0`);
        await p.until(`${PANE}.querySelectorAll('.wsf-res .wsr').length > 1`, 20000); await sleep(300);
        o.text = await p.evalIn(FILES);
        await p.shot('loose-390-text');
        await p.evalIn(`(() => { const q = ${PANE}.querySelector('.wsf-q'); q.value = ''; q.dispatchEvent(new Event('input', { bubbles: true })); ${PANE}.querySelector('.wsf-mode button[data-mode="files"]').click(); })(); 0`);
        if (A.git) {
          await p.evalIn(`${tab('Changes')}.click(); 0`);
          await p.until(`document.getElementById('detail-panel')._panes.changes.querySelectorAll('.tch-files .chf[data-file]').length > 0`, 20000);
          await sleep(300);
          o.changes = await p.evalIn(`(() => { const x = document.getElementById('detail-panel')._panes.changes;
            return { files: [...x.querySelectorAll('.tch-files .chf[data-file]')].map(e => e.dataset.file), scrollW: document.documentElement.scrollWidth, vw: innerWidth }; })()`);
          await p.shot('loose-390-changes');
        }
        o.others = {};
        for (const k of ['empty', 'gone', 'none', 'wide', 'past']) {
          await open(p, A[k]);
          await files(p, true);
          if (k === 'past') await p.until(`!!${file('notes.md')}`, 15000);
          else if (k === 'empty' || k === 'gone') await p.until(`${PANE}.querySelectorAll('.wsp-tree .wse.none').length > 0 && !${PANE}.querySelector('.wsp-tree .wse.none').textContent.includes('loading')`, 15000);
          await sleep(400);
          o.others[k] = await p.evalIn(FILES);
          await p.shot('loose-390-' + k);
        }
      }
      await p.close();
    }
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  out.consoleErrors = c.errors;
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


def git(cwd: Path, *args: str) -> None:
    out = subprocess.run([GIT, "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false", *args],
                         capture_output=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class ThePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ens-loose-", ignore_cleanup_errors=True)
        base = Path(cls.tmp.name)
        cls.patches = patches(base) + [
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
            mock.patch.object(dashboard.Handler, "log_message", lambda *a, **k: None),
        ]
        for p in cls.patches:
            p.start()
            cls.addClassCleanup(p.stop)   # undone even when setUpClass fails
        dashboard.invalidate_session_listing()
        ok, proj, _ = dashboard.register_project("Motors")
        assert ok, proj
        ok, ptask, err = dashboard.create_task("Quiet brakes", "spec", proj["id"], [{"agent": "claude"}])
        assert ok, err
        ptask["launched"] = True
        chatroom.update_room(ptask)
        chatroom.post_message(ptask["id"], "user", "Hello")
        # The task in no project, with a few files; its folder is a git checkout
        # with one file changed and one new since its commit.
        loose = loose_task("Write the report")
        cwd = Path(loose["cwd"])
        put(cwd / "README.md", "# The report\n\nWhy the brakes **squeal** on a long descent.\n\n- pads\n- discs\n")
        put(cwd / "tool.py", "import sys\n\n\ndef main(argv):\n    \"\"\"Print the brakes that squeal.\"\"\"\n    return 0\n")
        put(cwd / "page.html", "<!doctype html><html><head><title>before</title></head><body><h1>Brake chart</h1>"
                               "<script>document.title = 'ran';</script></body></html>\n")
        (cwd / "notes").mkdir()
        put(cwd / "notes" / "deep.txt", "deep notes\n")
        (cwd / "claude").mkdir()            # where its one agent runs
        put(cwd / "claude" / "report.md", "# What the agent wrote\n")
        put(cwd / "claude" / "agent-output.html", "<!doctype html><html><body><h1>Agent page</h1><img src=agent-image.png></body></html>\n")
        (cwd / "claude" / "agent-image.png").write_bytes(
            bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cf00000003000100b5fe9dba0000000049454e44ae426082"))
        cls.git = bool(GIT)
        if GIT:
            git(cwd, "init", "-q")
            git(cwd, "add", "README.md", "tool.py")
            git(cwd, "commit", "-q", "-m", "first")
            put(cwd / "tool.py", "import sys\n\n\ndef main(argv):\n    \"\"\"Print the brakes that squeal.\"\"\"\n    print('squeal')\n    return 0\n")
        empty = loose_task("An empty one")
        for x in Path(empty["cwd"]).iterdir():
            shutil.rmtree(x) if x.is_dir() else x.unlink()
        gone = loose_task("A gone one")
        shutil.rmtree(gone["cwd"])
        none = adopted_task("No folder at all", "")
        wide = adopted_task("Started at home", base / "home")
        work = base / "elsewhere" / "work"
        work.mkdir(parents=True)
        put(work / "plan.md", "# Plan\n")
        adopted = adopted_task("Old work", work)
        old = base / "elsewhere" / "old"
        old.mkdir()
        put(old / "notes.md", "# Old numbers\n")
        cls.past = "11111111-2222-4333-8444-555555555555"
        past_conversation(base, cls.past, old)
        cls.cwd, cls.old, cls.work, cls.home = cwd, old, work, base / "home"
        cls.loose, cls.ptask = loose["id"], ptask["id"]
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        cls.server.daemon_threads = True
        cls.server.handle_error = lambda *a: None   # a page closed mid-answer
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "loose": loose["id"], "empty": empty["id"], "gone": gone["id"], "none": none["id"], "wide": wide["id"],
                "adopted": adopted["id"], "past": cls.past, "projTask": ptask["id"], "git": cls.git, "shots": shots}
        script = base / "loose_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=500)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])
        dump = os.environ.get("ENSEMBLE_DUMP", "")
        if dump:
            Path(dump).write_text(json.dumps(cls.got, indent=1), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        dashboard.invalidate_session_listing()
        cls.tmp.cleanup()

    PHONES = (360, 390, 430)

    def no_scroll(self, g, what):
        self.assertLessEqual(g["scrollW"], g["vw"], f"{what}: no sideways scroll")

    def test_nothing_went_wrong_in_the_page(self):
        self.assertEqual(self.got["consoleErrors"], [])

    # ---- a desktop

    def test_the_task_has_the_tool_strip_with_files(self):
        # #322 (c236406): a computer's Inbox is the list dock's, on its left strip; this strip has the task's tools.
        # ED-507: a task in no project has no Board.
        self.assertEqual(self.got["before"], {"strip": ["Changes", "Files", "Spec"], "docked": True})

    def test_files_shows_the_folder_it_runs_in(self):
        g = self.got["tree"]
        self.assertTrue(g["mounted"] and g["paneShown"])
        self.assertEqual(g["roots"], [["This task", "task", str(self.cwd)]], "one root: its own folder")
        for name in ("README.md", "tool.py", "page.html"):
            self.assertIn(name, g["files"])
        self.assertIn("notes", g["dirs"])
        self.assertIn("report.md", g["files"], "its one agent's folder is open too: that is where it writes")
        self.assertEqual(g["notes"], [], "no line saying there is nothing")
        self.assertEqual(g["placeholder"], "Go to file in this task")
        # #393: on a computer the bar names no tool or file; a task in no project is
        # the bar's top level (project ▾ names it).
        self.assertEqual(g["trail"], [])
        self.assertEqual(g["top"], self.loose, g["projName"])
        self.no_scroll(g, "Files at 1440")
        self.assertIn("deep.txt", self.got["folder"]["files"], "a folder opens in place")

    def test_markdown_is_rendered(self):
        g = self.got["md"]
        self.assertEqual(g["files"]["tabs"], [["README.md", True]])
        self.assertEqual(g["files"]["crumbs"], ["This task", "README.md"])
        v = g["viewer"]
        self.assertEqual((v["h1"], v["bold"], v["err"]), ("The report", True, ""))
        self.assertIn(f"room={self.loose}", v["url"], "comments go to this task's chat")
        self.assertLessEqual(v["scrollW"], v["vw"])

    def test_code_is_highlighted(self):
        v = self.got["py"]["viewer"]
        self.assertEqual(v["lines"], 7)
        for tk in ("tk-kw", "tk-str", "tk-fn"):
            self.assertIn(tk, v["tokens"])

    def test_html_shows_in_its_sandbox(self):
        v = self.got["html"]["viewer"]
        self.assertEqual(v["page"], {"sandbox": "allow-same-origin", "srcdoc": True, "h1": "Brake chart", "ran": "before"},
                         "rendered, and its script did not run")
        self.assertEqual(self.got["html"]["files"]["trail"], [], "#393: no file crumb on a computer")
        self.assertEqual(self.got["agentHtml"]["viewer"]["page"]["h1"], "Agent page")
        self.assertEqual(self.got["agentHtml"]["viewer"]["images"], 1)
        self.assertIn("agent-output.html", self.got["agentHtml"]["viewer"]["url"])

    def test_go_to_file_finds_and_opens(self):
        g = self.got["goto"]
        self.assertEqual((g["results"], g["resultPaths"], g["state"]), (["tool.py"], ["tool.py"], "1 file."))
        self.assertIn(["tool.py", True], self.got["gotoOpened"]["tabs"])

    def test_text_search_finds_the_lines(self):
        g = self.got["text"]
        self.assertEqual(g["placeholder"], "Search in files in this task")
        self.assertEqual(g["state"], ("3 matches in 2 files. Skipped 1 binary file." if self.git
                                       else "2 matches in 2 files. Skipped 1 binary file."))
        self.assertTrue(any("brakes **squeal**" in r for r in g["results"]), g["results"])
        self.no_scroll(g, "Text search at 1440")

    @unittest.skipUnless(GIT, "needs git")
    def test_changes_lists_its_checkout(self):
        g = self.got["changes"]
        self.assertIn(["M", "tool.py"], g["files"])
        self.assertIn(["??", "page.html"], g["files"])
        self.assertIn("uncommitted on", g["head"])
        self.assertIn("print('squeal')", self.got["diff"])
        self.assertLessEqual(g["scrollW"], g["vw"])

    def test_an_empty_folder_says_so(self):
        for g in (self.got["others"]["empty"], self.got["phone390"]["others"]["empty"]):
            self.assertEqual(g["roots"][0][:2], ["This task", "task"])
            self.assertEqual(g["notes"], ["No files in this task's folder yet."])
            self.assertEqual(g["files"], [])

    def test_a_folder_that_is_gone_says_so(self):
        for g in (self.got["others"]["gone"], self.got["phone390"]["others"]["gone"]):
            self.assertEqual(g["notes"], ["No files to show: this task's folder is no longer on the hub."])
            w, scroll, _ = g["noteBoxes"][0]
            self.assertLessEqual(scroll, w, "the line wraps in the tree's column; nothing is cut")
            self.no_scroll(g, "a gone folder")

    def test_no_folder_says_so(self):
        for g in (self.got["others"]["none"], self.got["phone390"]["others"]["none"]):
            self.assertFalse(g["mounted"])
            self.assertEqual(g["empty"], "No files to show: this task has no folder.")

    def test_a_folder_too_wide_says_why(self):
        for g in (self.got["others"]["wide"], self.got["phone390"]["others"]["wide"]):
            self.assertFalse(g["mounted"])
            self.assertTrue(g["empty"].startswith("No files to show: this task ran in "), g["empty"])
            self.assertTrue(g["empty"].endswith("a home folder or a whole drive, which is too wide to show as its own folder."), g["empty"])
            self.no_scroll(g, "a wide folder")
        c = self.got["wideChanges"]
        self.assertTrue(c["text"].startswith("No changes to show: this task ran in "), c["text"])
        self.assertTrue(c["text"].endswith("a home folder or a whole drive, which is too wide to show as its own folder."), c["text"])
        self.assertTrue(c["grid"], "the reason alone, no file list under it")
        self.assertLessEqual(c["scrollW"], c["vw"])

    def test_a_task_brought_in_from_a_conversation_shows_where_it_runs(self):
        g = self.got["others"]["adopted"]
        self.assertEqual(g["roots"], [["This task", "task", str(self.work)]])
        self.assertEqual(g["files"], ["plan.md"])
        self.assertEqual(g["titles"], ["Plan"], "#447: read by its readable name")

    def test_a_past_conversation_shows_its_folder_read_only(self):
        for g in (self.got["others"]["past"], self.got["phone390"]["others"]["past"]):
            self.assertEqual(g["roots"], [["This conversation", "task", str(self.old)]])
            self.assertEqual(g["files"], ["notes.md"])
            self.assertEqual(g["titles"], ["Old numbers"], "#447: read by its readable name")
            self.assertEqual(g["placeholder"], "Go to file in this conversation")
        v = self.got["pastFile"]["viewer"]
        self.assertEqual(v["h1"], "Old numbers")
        self.assertNotIn("room=", v["url"], "no chat to send a comment to")

    def test_a_project_s_task_is_as_before(self):
        g = self.got["projTask"]
        self.assertEqual([r[:2] for r in g["roots"]], [["This task", "task"], ["Motors", "project"]])
        self.assertIn("task.json", g["files"])

    # ---- a phone

    def test_a_phone_has_files_among_its_tabs(self):
        for w in self.PHONES:
            with self.subTest(w=w):
                o = self.got[f"phone{w}"]
                # #302 (12cd4f1) named the phone's tab Inbox; #322 kept it on a phone's dock only.
                self.assertEqual(o["tabs"], ["Chat", "Inbox", "Changes", "Files", "Spec"])
                g = o["tree"]
                self.assertEqual(g["roots"], [["This task", "task", str(self.cwd)]])
                for name in ("README.md", "tool.py", "page.html"):
                    self.assertIn(name, g["files"])
                self.assertTrue(g["treePane"] and g["treeShown"] and not g["viewShown"], "the tree alone, no file open")
                self.assertEqual(g["small"], [], "every row and control is finger-sized")
                self.assertEqual(g["qFont"], 16, "no zoom on focus")
                self.no_scroll(g, f"Files at {w}")

    def test_a_phone_shows_each_file_whole_width(self):
        for w in self.PHONES:
            o = self.got[f"phone{w}"]
            for k in ("md", "py", "html"):
                with self.subTest(w=w, file=k):
                    g, v = o[k]["files"], o[k]["viewer"]
                    self.assertTrue(g["viewShown"] and not g["treeShown"], "one pane at a time: the file")
                    self.assertGreaterEqual(g["frame"]["w"], w - 20)
                    self.assertEqual(g["small"], [])
                    self.assertLessEqual(v["scrollW"], v["vw"], "the file does not scroll sideways")
                    self.no_scroll(g, f"{k} at {w}")
            self.assertEqual(o["md"]["viewer"]["h1"], "The report")
            self.assertIn("tk-kw", o["py"]["viewer"]["tokens"])
            self.assertEqual(o["html"]["viewer"]["page"]["h1"], "Brake chart")
            self.assertEqual(o["html"]["viewer"]["page"]["ran"], "before")
            self.assertEqual(o["agentHtml"]["viewer"]["page"]["h1"], "Agent page")
            self.assertEqual(o["agentHtml"]["viewer"]["images"], 1)
            self.assertTrue(o["back"]["treeShown"] and not o["back"]["viewShown"], "Files, in the path bar, goes back to the tree")

    def test_a_phone_finds_files_and_text(self):
        o = self.got["phone390"]
        self.assertEqual((o["goto"]["results"], o["goto"]["resultPaths"]), (["tool.py"], ["tool.py"]))
        self.assertEqual(o["goto"]["small"], [])
        self.assertTrue(any("brakes **squeal**" in r for r in o["text"]["results"]))
        self.assertEqual(o["text"]["small"], [])
        self.no_scroll(o["text"], "Text search at 390")
        if self.git:
            self.assertIn("tool.py", o["changes"]["files"])
            self.assertLessEqual(o["changes"]["scrollW"], o["changes"]["vw"])

    # ---- a file in a window of its own (P103)

    def test_the_file_panel_s_menu_opens_it_in_a_sized_window(self):
        w = self.got["windows"]
        # The panel's own items first; since #395 Part 2 (9f031dd) the tab's rows (Split …, Unsplit, Close …) and
        # the common tail follow them.
        self.assertEqual(w["menu0"]["app"][:2], ["Show in the tree", "Open in new window"], "the panel's own items")
        self.assertEqual(w["menu0"]["app"].count("Open in new window"), 1)
        self.assertIn("Split Right", w["menu0"]["app"][2:])
        url, name, feat, got = w["asked"][0]
        self.assertIn("popout.html", url, "Dock's pop-out page, the file's panel in it")
        self.assertTrue(name.startswith("ensemble-panel-file:"), name)
        self.assertTrue(got, "a window came back")
        self.assertRegex(feat, r"^popup=yes,width=\d+,height=\d+(,left=-?\d+,top=-?\d+)?$")
        g = w["py"]
        self.assertEqual((g["title"], g["path"]), ("tool.py", str(self.cwd / "tool.py")))
        self.assertTrue(g["top"] and g["opener"], "a window of its own, not a frame")
        self.assertEqual(g["bars"], [False, False, False], "no browser bars: it opened as a popup")
        self.assertGreater(g["tokens"], 0, "the same rendering: highlighted")
        self.assertEqual(g["room"], self.loose, "its comments still go to the task")
        self.assertEqual(g["theme"], "dark", "the viewer's own theme, the hub's")

    def test_the_window_s_size_and_place(self):
        big, third, small, bare, same, differ = self.got["windows"]["feat"]
        self.assertEqual(big, "popup=yes,width=960,height=820,left=180,top=110")
        self.assertEqual(third, "popup=yes,width=960,height=820,left=228,top=158", "each new one a step down and right")
        self.assertEqual(small, "popup=yes,width=860,height=660,left=-1520,top=60", "no larger than the screen; a screen to the left keeps its place")
        self.assertEqual(bare, "popup=yes,width=960,height=820")
        self.assertTrue(same and differ, "one name per file, however its path is written")

    def test_a_panel_goes_to_its_window_as_it_was(self):
        g = self.got["windows"]["md"]
        self.assertEqual(g["title"], "README.md")
        self.assertEqual((g["view"], g["marked"], g["hit"]), ("source", ["3"], "squeal"), "the same view, line and match")
        self.assertEqual(self.got["windows"]["two"], 2, "several at once")

    def test_the_same_file_again_is_the_same_window(self):
        a = self.got["windows"]["again"]
        self.assertEqual((a["count"], a["asked"], a["mode"]), (2, 2, "window"), "no third window, no second ask")

    def test_a_file_row_s_menu_opens_it_in_a_window(self):
        w = self.got["windows"]
        share = ["Share…"] if w["menu"]["share"] else []
        self.assertEqual(w["menu"], {"head": "page.html", "items": ["Open", "Open in new window", "Download", "Copy content"] + share,
                                     "role": "menu", "inView": True, "focus": "Open", "fly": "workspace", "share": w["menu"]["share"]})
        self.assertTrue(w["menuGone"])
        self.assertEqual(w["html"]["page"], {"sandbox": "allow-same-origin", "h1": "Brake chart"})
        self.assertEqual(w["three"], 3)
        self.assertEqual(w["escaped"], {"gone": True, "fly": "workspace"}, "Escape closes the menu, not the tool")

    def test_a_docked_files_tool_and_a_project_s_task_open_windows_too(self):
        self.assertEqual(set(self.got["windows"]["back"]), {"pinned"}, "popped back in: every file panel docked again")
        p = self.got["windows"]["pinned"]
        self.assertEqual((p["mode"], p["win"]["title"]), ("pinned", "deep.txt"))
        g = self.got["projWindow"]
        self.assertEqual((g["title"], g["room"], g["bars"]), ("task.json", self.ptask, [False, False, False]))
        self.assertEqual(g["theme"], "light")

    def test_a_blocked_window_says_so(self):
        b = self.got["windows"]["blocked"]
        self.assertIsNone(b["got"])
        self.assertIn("The browser blocked the window", b["toast"])

    def test_a_phone_has_no_window_control(self):
        for w in self.PHONES:
            with self.subTest(w=w):
                o = self.got[f"phone{w}"]
                self.assertEqual(o["noWindow"], {"got": None, "asked": 0, "menu": False, "own": True, "items": ["Show in the tree"]},
                                 "no window in the panel's menu, no row menu; the path bar's link to a browser tab stays")


if __name__ == "__main__":
    unittest.main()

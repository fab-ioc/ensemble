"""The move check (#331): paths from another machine, broken worktrees and
conversations under an old slug. Throwaway state only: a fake hub module, a
temp projects root, temp git repositories."""
import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import move_check as mc  # noqa: E402


def git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"git {args}: {r.stderr}")
    return r.stdout.strip()


def make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "--local", "user.email", "t@example.invalid")
    git(path, "config", "--local", "user.name", "t")
    git(path, "config", "--local", "core.autocrlf", "false")
    (path / "a.py").write_text("print(1)\n")
    (path / "sub").mkdir()
    (path / "sub" / "b.txt").write_text("b\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "one")
    return path


class FakeChat:
    def __init__(self):
        self.rooms, self.notices = {}, []

    def list_rooms(self):
        return [dict(r) for r in self.rooms.values()]

    def get_room(self, rid, public=True):
        r = self.rooms.get(rid)
        return json.loads(json.dumps(r)) if r else None

    def patch_room(self, rid, **fields):
        self.rooms[rid].update(fields)

    def post_notice(self, rid, sender, text, meta=None):
        self.notices.append((rid, text))


def fake_hub(tmp: Path, projects: list, live=()):
    chat = FakeChat()
    hub = types.SimpleNamespace(
        HOME=str(tmp / "home"), PROJECTS_ROOT=str(tmp / "home" / "EnsembleProjects"),
        DASHBOARD_DIR=tmp / "state", PROJECTS_FILE=str(tmp / "state" / "projects.json"),
        PROJ_DIR=str(tmp / "home" / ".claude" / "projects"),
        _PROJECTS_CACHE_LOCK=threading.Lock(), _PROJECTS_CACHE={}, _PROJECT_META_LOCK=threading.RLock(),
        chatroom=chat, digest=types.SimpleNamespace(SENDER="hub"),
        load_projects=lambda: projects, save_projects=lambda ps: None,
        load_archived=lambda: set(),
        normalize_workflow=lambda w: w or "inprogress",
        task_label=lambda r: r.get("title", ""),
        ensemble_tools=types.SimpleNamespace(_project_of_room=lambda r: r.get("projectId", "")),
        _room_is_live=lambda r: r["id"] in live,
        _room_has_live_pty=lambda rid: False,
        pid_alive=lambda pid: pid == os.getpid(),
        agents=types.SimpleNamespace(get_agent=lambda name: None),
    )
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    Path(hub.PROJECTS_ROOT).mkdir(parents=True, exist_ok=True)
    mc.bind(hub)
    mc.log = lambda m: None
    return hub, chat


class MapOldPath(unittest.TestCase):
    def test_windows_paths_on_this_system(self):
        home, root = Path("/home/x"), Path("/home/x/EnsembleProjects")
        self.assertEqual(mc.map_old_path(r"C:\Users\u\EnsembleProjects\P\t\repo", home, root)[0],
                         root / "P" / "t" / "repo")
        self.assertEqual(mc.map_old_path("C:/Users/u/CodeProjects/app", home, root),
                         [home / "CodeProjects" / "app"])
        self.assertEqual(mc.map_old_path(r"\\?\C:\Users\u\dev\x", home, root), [home / "dev" / "x"])
        self.assertEqual(mc.map_old_path(r"D:\Code\x", home, root), [])
        self.assertEqual(mc.map_old_path("relative/x", home, root), [])

    def test_posix_paths_for_a_windows_home(self):
        home = Path("C:/Users/sam/")
        root = home / "EnsembleProjects"
        self.assertEqual(mc.map_old_path("/Users/alex/EnsembleProjects/P", home, root)[0], root / "P")
        self.assertEqual(mc.map_old_path("/home/l/dev/ensemble", home, root),
                         [home / "dev" / "ensemble"])

    def test_projects_root_elsewhere(self):
        home, root = Path("/home/x"), Path("/data/EnsembleProjects")
        got = mc.map_old_path(r"C:\Users\u\EnsembleProjects\P", home, root)
        self.assertEqual(got, [root / "P", home / "EnsembleProjects" / "P"])

    def test_mapped_dir_wants_a_repo_for_code(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t)
            (home / "dev" / "x").mkdir(parents=True)
            self.assertIsNone(mc.mapped_dir(r"C:\Users\u\dev\x", home, home / "EP", git=True))
            (home / "dev" / "x" / ".git").mkdir()             # empty: not a repository
            self.assertIsNone(mc.mapped_dir(r"C:\Users\u\dev\x", home, home / "EP", git=True))
            git(home / "dev" / "x", "init", "-q")
            self.assertEqual(mc.mapped_dir(r"C:\Users\u\dev\x", home, home / "EP", git=True),
                             home / "dev" / "x")


class Gitdir(unittest.TestCase):
    def test_broken_and_whole(self):
        with tempfile.TemporaryDirectory() as t:
            wt = Path(t) / "wt"
            wt.mkdir()
            self.assertEqual(mc.gitdir_broken(wt), "")            # no .git
            (wt / ".git").write_text("gitdir: C:/Users/u/r/.git/worktrees/repo1\n")
            if os.name != "nt":
                self.assertEqual(mc.gitdir_broken(wt), "C:/Users/u/r/.git/worktrees/repo1")
            (Path(t) / "gd").mkdir()
            (wt / ".git").write_text(f"gitdir: {Path(t) / 'gd'}\n")
            self.assertEqual(mc.gitdir_broken(wt), "")
            (wt / ".git").write_text(f"gitdir: {Path(t) / 'gone'}\n")
            self.assertEqual(mc.gitdir_broken(wt), str(Path(t) / "gone"))

    def test_long_slug(self):
        with tempfile.TemporaryDirectory() as t:
            pd = Path(t)
            cwd = "/" + "a" * 250
            other = "/" + "a" * 240
            self.assertIsNone(mc.claude_dir_for(pd, cwd))
            d = pd / (mc.claude_slug(cwd)[:200] + "-abc123")
            d.mkdir()
            (d / "x.jsonl").write_text(json.dumps({"type": "user", "cwd": other}) + "\n")
            self.assertIsNone(mc.claude_dir_for(pd, cwd))      # another folder's
            (d / "x.jsonl").write_text('{"type": "summary"}\n' + json.dumps({"cwd": cwd}) + "\n")
            self.assertEqual(mc.claude_dir_for(pd, cwd), d)


class Check(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.tmp = Path(self._t.name)
        self.repo = make_repo(self.tmp / "home" / "dev" / "app")
        mc._TREES.clear()

    def tearDown(self):
        self._t.cleanup()

    def _task(self, hub, chat, rid, branch, files=None, exec_bit=False):
        """A task whose worktree was copied from Windows: its files, a .git file
        naming a C:/ git folder."""
        tdir = Path(hub.PROJECTS_ROOT) / "P" / rid
        wt = tdir / "repo"
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(wt))
        for name, text in (files or {}).items():
            (wt / name).write_text(text)
        if exec_bit:
            for f in wt.rglob("*"):
                if f.is_file() and ".git" not in f.parts:
                    f.chmod(0o755)
        (wt / ".git").write_text("gitdir: C:/Users/u/app/.git/worktrees/repo9\n")
        # The repository was cloned again on the new machine: it knows no worktree.
        shutil.rmtree(self.repo / ".git" / "worktrees")
        git(self.repo, "worktree", "prune")
        chat.rooms[rid] = {"id": rid, "title": rid, "projectId": "p1", "cwd": str(wt),
                           "taskDir": str(tdir), "createdAt": 0, "participants": [],
                           "workspace": {"mode": "worktree", "branch": branch,
                                         "taskDir": str(tdir)}}
        return wt

    @unittest.skipIf(os.name == "nt", "a C:/ git folder exists-check is Windows-shaped there")
    def test_worktree_equal_to_a_commit_is_made_again(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r1", "sess/one", exec_bit=True)
        r = mc.run_check(repair=False, notify=False)
        self.assertEqual(r["found"]["worktree"], 1)
        self.assertIn("(repairable)", r["open"][0]["detail"])   # exec bits are no change
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual([i["kind"] for i in r["repaired"]], ["worktree"])
        self.assertEqual(git(wt, "rev-parse", "--abbrev-ref", "HEAD"), "sess/one")
        self.assertTrue(list(wt.parent.glob("repo.moved-*")))
        self.assertEqual(mc.run_check(repair=False, notify=False)["found"]["worktree"], 0)

    @unittest.skipIf(os.name == "nt", "a C:/ git folder exists-check is Windows-shaped there")
    def test_worktree_with_own_work_is_kept_with_a_patch(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo), "poRoomId": "po"}])
        chat.rooms["po"] = {"id": "po", "workflow": "done"}         # not itself checked
        wt = self._task(hub, chat, "r2", "sess/two", files={"new.py": "x = 1\n"})
        r = mc.run_check(repair=True, notify=True)
        self.assertEqual(r["repaired"], [])
        item = r["open"][0]
        self.assertEqual(item["kind"], "worktree")
        self.assertEqual((wt / "new.py").read_text(), "x = 1\n")    # left as it is
        patch = Path(item["patch"])
        self.assertTrue(patch.is_file())
        self.assertIn("new.py", patch.read_text())
        self.assertEqual(item["branch"], f"sess/two-moved-{mc.time.strftime('%Y%m%d')}")
        self.assertEqual(git(self.repo, "show", f"{item['branch']}:new.py"), "x = 1")
        self.assertEqual(len(chat.notices), 1)
        # A second run says nothing new to the PO and writes no second patch.
        mc.run_check(repair=True, notify=True)
        self.assertEqual(len(chat.notices), 1)
        self.assertEqual(len(list(wt.parent.glob("moved-*.patch"))), 1)

    @unittest.skipIf(os.name == "nt", "a C:/ git folder exists-check is Windows-shaped there")
    def test_kept_without_its_branch_gets_no_commit(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        self._task(hub, chat, "r3", "sess/three", files={"n.py": "y\n"})
        git(self.repo, "branch", "-D", "sess/three")
        item = mc.run_check(repair=True, notify=False)["open"][0]
        self.assertEqual(item["branch"], "")
        self.assertTrue(Path(item["patch"]).is_file())

    @unittest.skipIf(os.name == "nt", "a C:/ git folder exists-check is Windows-shaped there")
    def test_ignored_files_come_along(self):
        (self.repo / ".gitignore").write_text(".secret\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "ignore")
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r7", "sess/seven", files={".secret": "only here\n"})
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual([i["kind"] for i in r["repaired"]], ["worktree"])
        self.assertEqual((wt / ".secret").read_text(), "only here\n")
        self.assertIn("ignored", r["repaired"][0]["detail"])

    def _ignored_secret(self):
        (self.repo / ".gitignore").write_text(".secret\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "ignore")

    @unittest.skipIf(os.name == "nt", "a POSIX hook")
    def test_an_ignored_file_made_by_the_checkout_is_not_overwritten_and_is_listed(self):
        self._ignored_secret()
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r12", "sess/twelve", files={".secret": "unique\n"})
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\necho generated > .secret\n")
        hook.chmod(0o755)
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual(r["repaired"], [])
        self.assertIn(".secret", r["open"][0]["detail"])
        self.assertEqual((wt / ".secret").read_text(), "generated\n")
        aside = Path(r["open"][0]["aside"])
        self.assertEqual((aside / ".secret").read_text(), "unique\n")

    @unittest.skipIf(os.name == "nt", "a POSIX hook and symlink")
    def test_a_worktree_whose_ignored_folder_is_a_link_after_checkout_is_not_repaired(self):
        (self.repo / ".gitignore").write_text("cache/\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "ignore")
        out = self.tmp / "outside"
        out.mkdir()
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r14", "sess/fourteen")
        (wt / "cache").mkdir()
        (wt / "cache" / "unique.txt").write_text("u\n")
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text(f"#!/bin/sh\nln -s '{out}' cache\n")
        hook.chmod(0o755)
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual(r["repaired"], [])
        self.assertIn("cache", r["open"][0]["detail"])
        self.assertEqual(list(out.iterdir()), [])               # nothing written through it
        aside = Path(r["open"][0]["aside"])
        self.assertEqual((aside / "cache" / "unique.txt").read_text(), "u\n")

    def test_ignored_files_never_go_through_a_link(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            src, dst, out = t / "src", t / "dst", t / "out"
            (src / "cache").mkdir(parents=True)
            (src / "cache" / "unique.txt").write_text("u\n")
            (src / "f").write_text("same\n")
            out.mkdir()
            (out / "f").write_text("same\n")
            dst.mkdir()
            (dst / "cache").symlink_to(out, target_is_directory=True)
            (dst / "f").symlink_to(out / "f")
            copied, missed = mc._copy_ignored(src, dst, ["cache", "f"])
            self.assertEqual((copied, sorted(missed)), (0, ["cache", "f"]))
            self.assertFalse((out / "unique.txt").exists())

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "POSIX permissions")
    def test_an_ignored_file_that_cannot_be_copied_is_listed(self):
        self._ignored_secret()
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r13", "sess/thirteen", files={".secret": "unique\n"})
        (wt / ".secret").chmod(0)
        try:
            r = mc.run_check(repair=True, notify=False)
        finally:
            for f in wt.parent.glob("repo*/.secret"):
                f.chmod(0o644)
        self.assertEqual(r["repaired"], [])
        self.assertIn("only in", r["open"][0]["detail"])
        self.assertFalse((wt / ".secret").exists())

    @unittest.skipIf(os.name == "nt", "exec bits")
    def test_exec_bit_counts_when_not_from_windows(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r8", "sess/eight")
        (wt / ".git").write_text(f"gitdir: {self.tmp / 'gone' / 'worktrees' / 'repo'}\n")
        (wt / "a.py").chmod(0o755)
        item = mc.run_check(repair=False, notify=False)["open"][0]
        self.assertNotIn("(repairable)", item["detail"])

    def test_another_branchs_commit_is_no_proof(self):
        git(self.repo, "checkout", "-q", "-b", "other")
        (self.repo / "o.py").write_text("o\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "other")
        git(self.repo, "checkout", "-q", "main")
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        self._task(hub, chat, "r9", "sess/nine", files={"o.py": "o\n"})
        item = mc.run_check(repair=False, notify=False)["open"][0]
        self.assertNotIn("(repairable)", item["detail"])

    def test_kept_files_changed_later_get_a_new_patch(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r10", "sess/ten", files={"n.py": "v1\n"})
        first = mc.run_check(repair=True, notify=False)["open"][0]
        (wt / "n.py").write_text("v2\n")
        second = mc.run_check(repair=True, notify=False)["open"][0]
        self.assertNotEqual(first["patch"], second["patch"])
        self.assertIn("+v2", Path(second["patch"]).read_text())
        self.assertNotEqual(first["branch"], second["branch"])
        self.assertEqual(git(self.repo, "show", f"{second['branch']}:n.py"), "v2")

    def test_a_failure_after_the_folder_went_aside_brings_it_back(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}])
        wt = self._task(hub, chat, "r11", "sess/eleven")
        real = mc._git

        def boom(repo, *args, **kw):
            if args[:1] == ("worktree",) and args[1:2] == ("prune",):
                raise subprocess.TimeoutExpired("git", 1)
            return real(repo, *args, **kw)
        mc._git = boom
        try:
            r = mc.run_check(repair=True, notify=False)
        finally:
            mc._git = real
        self.assertEqual(r["repaired"], [])
        self.assertIn("back as it was", r["open"][0]["detail"])
        self.assertTrue((wt / "a.py").is_file())
        self.assertFalse(list(wt.parent.glob("repo.moved-*")))

    def test_running_task_is_not_touched(self):
        hub, chat = fake_hub(self.tmp, [{"id": "p1", "path": str(self.repo)}], live={"r4"})
        wt = self._task(hub, chat, "r4", "sess/four")
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual(r["repaired"], [])
        self.assertIn("running", r["open"][0]["detail"])
        self.assertFalse(list(wt.parent.glob("repo.moved-*")))

    def test_transcript_is_copied_not_moved(self):
        hub, chat = fake_hub(self.tmp, [])
        cwd = Path(hub.PROJECTS_ROOT) / "P" / "t5" / "repo"
        cwd.mkdir(parents=True)
        old = Path(hub.PROJ_DIR) / "C--Users-u-EnsembleProjects-P-t5-repo"
        (old / "s1").mkdir(parents=True)
        (old / "s1.jsonl").write_text("{}\n")
        (old / "s1" / "agent.jsonl").write_text("{}\n")
        chat.rooms["r5"] = {"id": "r5", "title": "t5", "cwd": str(cwd), "sharedCwd": True,
                            "participants": [{"identity": "claude", "agent": "claude",
                                              "sessionId": "s1"}]}
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual([i["kind"] for i in r["repaired"]], ["transcript"])
        new = Path(hub.PROJ_DIR) / mc.claude_slug(str(cwd))
        self.assertTrue((new / "s1.jsonl").is_file())
        self.assertTrue((new / "s1" / "agent.jsonl").is_file())
        self.assertTrue((old / "s1.jsonl").is_file())
        self.assertEqual(mc.run_check(repair=False, notify=False)["found"]["transcript"], 0)

    def test_code_folder_and_task_folders(self):
        hub, chat = fake_hub(self.tmp, [])
        home = Path(hub.PROJECTS_ROOT) / "P"
        (home / "t6").mkdir(parents=True)
        (home / "project.json").write_text(json.dumps(
            {"id": "p1", "name": "P", "code": r"C:\Users\u\dev\app"}))
        q = Path(hub.PROJECTS_ROOT) / "Q"
        q.mkdir()
        (q / "project.json").write_text(json.dumps(
            {"id": "p2", "name": "Q", "code": r"C:\Users\u\cs\gone"}))
        chat.rooms["r6"] = {"id": "r6", "title": "t6",
                            "cwd": r"C:\Users\u\EnsembleProjects\P\t6",
                            "taskDir": r"C:\Users\u\EnsembleProjects\P\t6", "participants": [],
                            "folderMissing": {"reason": "its folder is missing", "identity": "claude",
                                              "path": r"C:\Users\u\EnsembleProjects\P\t6"}}
        r = mc.run_check(repair=True, notify=False)
        self.assertEqual(json.loads((home / "project.json").read_text())["code"], str(self.repo))
        self.assertEqual(chat.rooms["r6"]["cwd"], str(home / "t6"))
        self.assertIsNone(chat.rooms["r6"]["folderMissing"], "a refusal about the old folder goes (#352)")
        self.assertEqual(sorted(i["kind"] for i in r["repaired"]), ["code", "taskFolder"])
        self.assertEqual([(i["kind"], i["what"]) for i in r["open"]], [("code", "Q")])
        self.assertEqual(mc.last()["open"][0]["what"], "Q")

    def test_352_a_repair_of_another_folder_keeps_the_refusal(self):
        hub, chat = fake_hub(self.tmp, [])
        home = Path(hub.PROJECTS_ROOT) / "P"
        (home / "t7").mkdir(parents=True)
        (home / "project.json").write_text(json.dumps({"id": "p1", "name": "P", "code": str(self.repo)}))
        mark = {"reason": "codex's folder is missing", "identity": "codex", "path": "/nowhere/repo-linux"}
        chat.rooms["r7"] = {"id": "r7", "title": "t7", "cwd": "/nowhere/repo-linux",
                            "participants": [{"identity": "codex", "cwd": "/nowhere/repo-linux"}],
                            "workspace": {"taskDir": r"C:\Users\u\EnsembleProjects\P\t7"},
                            "folderMissing": mark}
        mc.run_check(repair=True, notify=False)
        self.assertEqual(chat.rooms["r7"]["workspace"]["taskDir"], str(home / "t7"))
        self.assertEqual(chat.rooms["r7"]["folderMissing"], mark)


if __name__ == "__main__":
    unittest.main()

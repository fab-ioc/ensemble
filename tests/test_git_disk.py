"""The backup and the file history follow the disk they are on, not the one
their repository was made on (ED-532)."""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import backup
import git_disk
import history


def _caps_matter() -> bool:
    d = tempfile.mkdtemp(prefix="caps-")
    try:
        Path(d, "a").touch()
        return not os.path.exists(os.path.join(d, "A"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


CAPS_MATTER = _caps_matter()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="gd-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "projects"
        self.root.mkdir()
        git_disk._AGREED.clear()
        state, past = dict(backup._STATE), dict(backup._HISTORY)

        def restore():
            backup._STATE.update(state)
            backup._HISTORY.clear()
            backup._HISTORY.update(past)
        self.addCleanup(restore)

    def git(self, *args, gd=".git"):
        r = subprocess.run(["git", f"--git-dir={self.root / gd}", f"--work-tree={self.root}", *args],
                           cwd=self.root, capture_output=True, text=True, encoding="utf-8")
        return r.stdout.strip()

    def write(self, *names):
        for n in names:
            (self.root / n).write_text(f"this is {n}\n", encoding="utf-8")

    def moved(self, gd=".git"):
        """The repository says what the other disk did."""
        self.git("config", "--local", "core.ignorecase", "true", gd=gd)

    def names(self, gd=".git"):
        return [n for n in self.git("ls-tree", "-r", "--name-only", "HEAD", gd=gd).split("\n")
                if n.lower().startswith("set-")]


@unittest.skipUnless(shutil.which("git"), "git not installed")
@unittest.skipUnless(CAPS_MATTER, "this disk does not tell capitals apart")
class Moved(Base):
    def test_backup_takes_both_names(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)     # no ensemble.backup mark
        self.moved()
        self.write("set-a.txt", "set-A.txt")
        r = backup.run_backup(self.root)
        self.assertTrue(r["ok"], r["msg"])
        self.assertEqual(self.names(), ["set-A.txt", "set-a.txt"])

    def test_backup_takes_a_second_name_that_comes_later(self):
        # git leaves this one out without an error.
        self.write("set-a.txt")
        self.assertTrue(backup.run_backup(self.root)["ok"])
        self.moved()
        self.write("set-A.txt")
        self.assertTrue(backup.run_backup(self.root)["ok"])
        self.assertEqual(self.names(), ["set-A.txt", "set-a.txt"])

    def test_history_keeps_both_names(self):
        home = str(self.root)
        self.assertTrue(history.ensure(home)[0])
        self.moved(".history")
        self.write("set-a.txt", "set-A.txt")
        r = history.snapshot(home)
        self.assertTrue(r["ok"], r["msg"])
        self.assertEqual(self.names(".history"), ["set-A.txt", "set-a.txt"])

    def test_history_keeps_a_second_name_that_comes_later(self):
        home = str(self.root)
        self.write("set-a.txt")
        self.assertTrue(history.snapshot(home)["committed"])
        self.moved(".history")
        self.write("set-A.txt")
        self.assertTrue(history.snapshot(home)["committed"])
        self.assertEqual(self.names(".history"), ["set-A.txt", "set-a.txt"])

    def test_a_folder_git_refused_first_is_corrected_later(self):
        # A moved folder often has another owner; allowing it leaves the config as it was.
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.moved()
        self.write("set-a.txt", "set-A.txt")
        with mock.patch.dict(os.environ, GIT_TEST_ASSUME_DIFFERENT_OWNER="1"):
            self.assertFalse(backup.run_backup(self.root)["ok"])
        self.assertEqual(self.git("config", "core.ignorecase"), "true")
        r = backup.run_backup(self.root)
        self.assertTrue(r["ok"], r["msg"])
        self.assertEqual(self.names(), ["set-A.txt", "set-a.txt"])
        self.assertEqual(self.git("config", "core.ignorecase"), "false")

    def test_nothing_is_left_out_when_the_config_cannot_be_written(self):
        self.write("set-a.txt")
        for gd, run in ((".git", lambda: backup.run_backup(self.root)["ok"]),
                        (".history", lambda: history.snapshot(str(self.root))["ok"])):
            with self.subTest(gd):
                self.assertTrue(run())
                self.moved(gd)
                (self.root / gd / "config.lock").touch()
                self.write("set-A.txt")
                self.assertTrue(run())
                self.assertEqual(self.git("config", "core.ignorecase", gd=gd), "true")
                self.assertEqual(self.names(gd), ["set-A.txt", "set-a.txt"])
                (self.root / "set-A.txt").unlink()

    def test_an_unchanged_repository_is_not_written_to(self):
        self.write("set-a.txt")
        for gd, run in ((".git", lambda: backup.run_backup(self.root)["ok"]),
                        (".history", lambda: history.snapshot(str(self.root))["ok"])):
            with self.subTest(gd):
                self.assertTrue(run())
                config = self.root / gd / "config"
                before, listed = (config.read_bytes(), config.stat().st_mtime_ns, config.stat().st_mode), \
                    sorted(os.listdir(self.root / gd))
                git_disk._AGREED.clear()            # as after a start of the hub
                self.assertTrue(run())
                self.assertEqual((config.read_bytes(), config.stat().st_mtime_ns, config.stat().st_mode), before)
                self.assertEqual(sorted(os.listdir(self.root / gd)), listed)
        self.assertEqual(sorted(os.listdir(self.root)), [".git", ".gitignore", ".history", "set-a.txt"])

    def test_agreed_once_git_is_not_asked_again(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.moved()
        ask = mock.Mock(side_effect=lambda *a: backup._git(self.root, *a))
        self.assertIn("set to false", git_disk.fix_ignorecase(ask, self.root, ".git"))
        ask.reset_mock()
        self.assertEqual(git_disk.fix_ignorecase(ask, self.root, ".git"), "")
        ask.assert_not_called()
        self.moved()                                # changed behind our back
        self.assertIn("set to false", git_disk.fix_ignorecase(ask, self.root, ".git"))


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Disk(Base):
    def test_asks_the_folder(self):
        (self.root / ".git").mkdir()
        self.assertIs(git_disk.ignores_case(self.root, ".git"), not CAPS_MATTER)
        self.assertIsNone(git_disk.ignores_case(self.root, ".history"))
        if CAPS_MATTER:
            (self.root / ".GIT").mkdir()            # both there: still told apart
            self.assertIs(git_disk.ignores_case(self.root, ".git"), False)

    def test_a_disk_that_ignores_capitals_is_told_by_a_second_way_in(self):
        (self.root / ".git").mkdir()
        real = os.lstat
        with mock.patch.object(os, "lstat", lambda p, **k: real(str(p).replace(".GIT", ".git"), **k)):
            self.assertIs(git_disk.ignores_case(self.root, ".git"), True)

    def test_moved_to_a_disk_that_ignores_capitals(self):
        # Wrongly false there, both names would take the content of the one file.
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.git("config", "--local", "core.ignorecase", "false")
        with mock.patch.object(git_disk, "ignores_case", return_value=True):
            self.assertTrue(backup.ensure_repo(self.root)["ok"])
        self.assertEqual(self.git("config", "core.ignorecase"), "true")

    @unittest.skipUnless(os.name == "posix", "needs a disk with executable marks")
    def test_backup_records_what_is_executable(self):
        self.write("run.sh", "notes.md")
        os.chmod(self.root / "run.sh", 0o755)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.git("config", "--local", "core.filemode", "false")
        self.assertTrue(backup.run_backup(self.root)["ok"])
        self.assertTrue(self.git("ls-tree", "HEAD", "run.sh").startswith("100755"))
        self.assertTrue(self.git("ls-tree", "HEAD", "notes.md").startswith("100644"))
        self.assertEqual(self.git("config", "core.filemode"), "false")      # theirs, left alone
        # On a disk without the marks the recorded ones stay.
        os.chmod(self.root / "run.sh", 0o644)
        self.write("notes.md", "more.md")
        with mock.patch.object(git_disk, "keeps_exec_bit", return_value=False):
            self.assertTrue(backup.run_backup(self.root)["committed"])
        self.assertTrue(self.git("ls-tree", "HEAD", "run.sh").startswith("100755"))

    def test_a_disk_that_refuses_the_mark_has_none(self):
        f = self.root / "config"
        self.assertIsNone(git_disk.keeps_exec_bit(f))
        f.touch()
        with mock.patch.object(os, "chmod", side_effect=PermissionError):
            self.assertIs(git_disk.keeps_exec_bit(f), False)

    @unittest.skipUnless(os.name == "posix", "needs a disk with executable marks")
    def test_an_executable_mark_is_no_change_for_the_history(self):
        self.write("notes.md")
        self.assertTrue(history.snapshot(str(self.root))["committed"])
        self.git("config", "--local", "core.filemode", "true", gd=".history")
        os.chmod(self.root / "notes.md", 0o755)
        self.assertEqual(history.status(str(self.root))["files"], [])
        self.assertFalse(history.snapshot(str(self.root))["committed"])


@unittest.skipUnless(shutil.which("git"), "git not installed")
@unittest.skipIf(CAPS_MATTER, "needs a disk that ignores capitals")
class RestoredWhereCapitalsDoNotMatter(Base):
    """Two names that differ in capitals, brought to a disk with room for one."""
    def both(self, gd):
        self.git("config", "--local", "core.ignorecase", "false", gd=gd)       # made where they do matter
        for n in ("set-A.txt", "set-a.txt"):
            blob = subprocess.run(["git", f"--git-dir={self.root / gd}", "hash-object", "-w", "--stdin"],
                                  input=f"this is {n}\n", capture_output=True, text=True).stdout.strip()
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{n}", gd=gd)
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "both", gd=gd)
        self.git("checkout", "-f", "HEAD", "--", ".", gd=gd)

    def check(self, gd, run):
        self.both(gd)
        there = [n for n in os.listdir(self.root) if n.lower() == "set-a.txt"]
        self.assertEqual(len(there), 1)
        self.write("other.md")
        run()
        run()
        self.assertEqual(self.names(gd), ["set-A.txt", "set-a.txt"])
        for n in ("set-A.txt", "set-a.txt"):
            self.assertEqual(self.git("show", f"HEAD:{n}", gd=gd), f"this is {n}")
        (self.root / there[0]).write_text("edited\n", encoding="utf-8")
        run()
        self.assertEqual(sorted(self.git("show", f"HEAD:{n}", gd=gd) for n in self.names(gd)),
                         sorted(["edited", "this is " + ({"set-A.txt", "set-a.txt"} - {there[0]}).pop()]))

    def test_backup(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.check(".git", lambda: self.assertTrue(backup.run_backup(self.root)["ok"]))

    def test_history(self):
        home = str(self.root)
        self.assertTrue(history.ensure(home)[0])
        self.check(".history", lambda: self.assertTrue(history.snapshot(home)["ok"]))

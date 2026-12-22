"""Tests never touch the project repo's git config (#455).

The write of 12-01, replayed in a scratch repo with a worktree: `git bisect run`
of a test that, like test_po_dock's setUpClass then, runs `git -C <tmp> init`
and `git -C <tmp> config user.email t@example.com`. Bisect hands the test
GIT_DIR=<repo>/.git/worktrees/<wt>; without tests/git_env.isolate() the init
re-initialises that gitdir as bare and the config lands in the repo's shared
.git/config. And the guard in conftest.py: a test that writes the guarded
config fails, by name, and the config is put back.
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import git_env

HERE = Path(__file__).resolve().parent
GIT = shutil.which("git")
PROBE = os.environ.get("ENSEMBLE_GIT_PROBE", "")


def setUpModule():
    """Isolates git the way conftest.py does under pytest (#455): `python -m unittest`
    loads no conftest, so without this the run keeps the person's global config
    (their identity), no GIT_CONFIG_NOSYSTEM and no ceiling above the repo. The
    environment is put back after the module, so the other modules of a unittest
    run see the one they were started with."""
    global _ENV_BEFORE
    _ENV_BEFORE = dict(os.environ)
    git_env.isolate()


def tearDownModule():
    os.environ.clear()
    os.environ.update(_ENV_BEFORE)


_ENV_BEFORE: dict = {}


def git(repo, *args, env=None):
    return subprocess.run([GIT, "-C", str(repo), *args], capture_output=True, text=True,
                          encoding="utf-8", env=env, check=True).stdout.strip()


def config(path, key):
    out = subprocess.run([GIT, "config", "-f", str(path), "--get-all", key], capture_output=True,
                         text=True, encoding="utf-8")
    return out.stdout.strip()


@unittest.skipUnless(PROBE, "run by the tests below in a pytest of its own")
class Probe(unittest.TestCase):
    """What the outer tests run in a pytest of its own (ENSEMBLE_GIT_PROBE set)."""

    def test_probe_writes_like_po_dock(self):
        if PROBE == "leak":   # the helper as test_po_dock had it: init, then config without --local
            tmp = Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, tmp, True)
            subprocess.run(["git", "-C", str(tmp), "init", "-q"], capture_output=True, check=True)
            subprocess.run(["git", "-C", str(tmp), "config", "user.email", "t@example.com"],
                           capture_output=True, check=True)
            subprocess.run(["git", "-C", str(tmp), "config", "user.name", "t"], capture_output=True, check=True)
            Path(os.environ["ENSEMBLE_GIT_PROBE_OUT"]).write_text(json.dumps({
                "removed": sorted(git_env._STATE.get("removed", {})),
                "gitDirNow": os.environ.get("GIT_DIR")}), encoding="utf-8")
        elif PROBE == "write":   # a deliberate write to the guarded config
            subprocess.run(["git", "config", "-f", os.environ["ENSEMBLE_TEST_GUARD_GIT_CONFIG"],
                            "core.bare", "true"], check=True)
            subprocess.run(["git", "config", "-f", os.environ["ENSEMBLE_TEST_GUARD_GIT_CONFIG"],
                            "user.email", "t@example.com"], check=True)


@unittest.skipUnless(GIT, "git is not installed")
class ScratchRepo(unittest.TestCase):
    """A repo with three commits and a worktree, like the project repo and a task's worktree."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ens-455-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.main, self.wt = self.tmp / "main", self.tmp / "wt"
        git(self.tmp, "init", "-q", "-b", "main", str(self.main))
        for n in ("one", "two", "three"):
            git(self.main, "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "--allow-empty", "-m", n)
        git(self.main, "worktree", "add", "-q", "--detach", str(self.wt), "HEAD")
        self.cfg = self.main / ".git" / "config"
        self.before = self.cfg.read_text(encoding="utf-8")

    def pytest(self, probe, extra_env=None, bisect=False):
        """Runs the Probe in a pytest of its own, from the worktree; under `git bisect run` if asked."""
        out = self.tmp / "probe.json"
        env = {**os.environ, "ENSEMBLE_GIT_PROBE": probe, "ENSEMBLE_GIT_PROBE_OUT": str(out),
               **(extra_env or {})}
        cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-k", "probe",
               str(HERE / "test_git_isolation.py")]
        if bisect:
            git(self.wt, "bisect", "start", "HEAD", "HEAD~2", env=env)
            self.addCleanup(subprocess.run, [GIT, "-C", str(self.wt), "bisect", "reset", "-q"],
                            capture_output=True)
            cmd = [GIT, "-C", str(self.wt), "bisect", "run", *cmd]
        run = subprocess.run(cmd, cwd=self.wt, env=env, capture_output=True, text=True,
                             encoding="utf-8", timeout=300)
        return run, (json.loads(out.read_text(encoding="utf-8")) if out.exists() else None)


class ABisectRunLeavesTheConfigAlone(ScratchRepo):
    def test_bisect_run_of_a_test_that_inits_and_configs_a_temp_repo(self):
        run, seen = self.pytest("leak", bisect=True)
        self.assertIsNotNone(seen, f"the probe did not run:\n{run.stdout}\n{run.stderr}")
        self.assertEqual(config(self.cfg, "core.bare"), "false", self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(config(self.cfg, "user.email"), "")
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), self.before)
        self.assertIn("GIT_DIR", seen["removed"], "git bisect run hands the test a GIT_DIR")
        self.assertIsNone(seen["gitDirNow"])

    def test_git_in_a_folder_under_the_repo_does_not_find_it(self):
        """GIT_CEILING_DIRECTORIES: a helper's temp folder made inside the repo is not the repo."""
        inside = Path(tempfile.mkdtemp(dir=git_env.ROOT, prefix=".ens-455-"))
        self.addCleanup(shutil.rmtree, inside, True)
        out = subprocess.run([GIT, "-C", str(inside), "rev-parse", "--git-dir"], capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0, "git found the project repo above a folder inside it")

    def test_a_commit_needs_no_identity_and_is_not_the_persons(self):
        repo = self.tmp / "r"
        git(self.tmp, "init", "-q", str(repo))
        git(repo, "commit", "-q", "--allow-empty", "-m", "x")
        self.assertEqual(git(repo, "log", "-1", "--format=%an <%ae>"), "%s <%s>" % git_env.IDENTITY)


class TheGuard(ScratchRepo):
    def test_a_test_that_writes_the_guarded_config_fails_by_name_and_it_is_put_back(self):
        run, _ = self.pytest("write", {"ENSEMBLE_TEST_GUARD_GIT_CONFIG": str(self.cfg)})
        said = run.stdout + run.stderr
        self.assertNotEqual(run.returncode, 0, said)
        self.assertIn("test_probe_writes_like_po_dock wrote the project repo's git config", said)
        self.assertIn("core.bare ['false'] -> ['true']", said)
        self.assertIn("user.email added ['t@example.com']", said)
        self.assertEqual(config(self.cfg, "core.bare"), "false")
        self.assertEqual(config(self.cfg, "user.email"), "")

    def test_check_names_watched_changes_and_takes_branch_ones_as_they_are(self):
        guard = git_env.ConfigGuard([self.cfg])
        self.assertEqual(guard.check(), [])
        git(self.main, "config", "--local", "branch.main.remote", "origin")   # another session's push -u
        self.assertEqual(guard.check(), [])
        git(self.main, "config", "--local", "core.bare", "true")
        git(self.main, "config", "--local", "user.name", "t")
        wrong = guard.check()
        self.assertEqual(len(wrong), 2, wrong)
        self.assertEqual(config(self.cfg, "core.bare"), "false")
        self.assertEqual(config(self.cfg, "user.name"), "")
        self.assertEqual(config(self.cfg, "branch.main.remote"), "origin")
        self.assertEqual(guard.check(), [])

    def test_a_deleted_config_is_put_back(self):
        guard = git_env.ConfigGuard([self.cfg])
        self.cfg.unlink()
        wrong = guard.check()
        self.assertEqual(len(wrong), 1, wrong)
        self.assertIn("the file was deleted (put back)", wrong[0])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), self.before)
        self.assertEqual(guard.check(), [])

    def test_a_repair_that_cannot_be_made_is_said_and_said_again_until_it_is(self):
        guard = git_env.ConfigGuard([self.cfg])
        git(self.main, "config", "--local", "core.bare", "true")
        lock = self.cfg.with_name("config.lock")
        lock.write_text("held by another git\n", encoding="utf-8")
        first = guard.check()
        self.assertEqual(len(first), 1, first)
        self.assertIn("NOT put back", first[0])
        self.assertEqual(config(self.cfg, "core.bare"), "true")
        self.assertEqual(lock.read_text(encoding="utf-8"), "held by another git\n", "the other git's lock is left alone")
        self.assertEqual(len(guard.check()), 1, "a failed repair is not taken as the new baseline")
        lock.unlink()
        again = guard.check()
        self.assertIn("(put back)", again[0])
        self.assertEqual(config(self.cfg, "core.bare"), "false")
        self.assertEqual(guard.check(), [])

    def test_the_put_back_config_keeps_its_mode(self):
        os.chmod(self.cfg, 0o600)
        guard = git_env.ConfigGuard([self.cfg])
        git(self.main, "config", "--local", "core.bare", "true")
        os.chmod(self.cfg, 0o644)
        self.assertEqual(len(guard.check()), 1)
        self.assertEqual(config(self.cfg, "core.bare"), "false")
        self.assertEqual(self.cfg.stat().st_mode & 0o7777, 0o600)
        self.cfg.unlink()
        self.assertIn("(put back)", guard.check()[0])
        self.assertEqual(self.cfg.stat().st_mode & 0o7777, 0o600, "a deleted config comes back with its mode")

    def test_a_lock_taken_by_another_git_right_after_the_repair_is_left_alone(self):
        guard = git_env.ConfigGuard([self.cfg])
        git(self.main, "config", "--local", "core.bare", "true")
        lock = self.cfg.with_name("config.lock")
        replace = os.replace

        def then_another_git_locks(src, dst):
            replace(src, dst)
            lock.write_text("held by another git\n", encoding="utf-8")

        with unittest.mock.patch.object(git_env.os, "replace", then_another_git_locks):
            wrong = guard.check()
        self.assertIn("(put back)", wrong[0])
        self.assertEqual(config(self.cfg, "core.bare"), "false")
        self.assertEqual(lock.read_text(encoding="utf-8"), "held by another git\n", "the other git's lock is kept")

    def test_a_branch_change_beside_a_bad_one_is_kept_by_the_repair(self):
        guard = git_env.ConfigGuard([self.cfg])
        git(self.main, "config", "--local", "branch.main.merge", "refs/heads/main")
        git(self.main, "config", "--local", "--add", "remote.origin.fetch", "+refs/a:refs/a")
        git(self.main, "config", "--local", "--add", "remote.origin.fetch", "+refs/b:refs/b")
        self.assertEqual(len(guard.check()), 1)
        self.assertEqual(config(self.cfg, "remote.origin.fetch"), "")
        self.assertEqual(config(self.cfg, "branch.main.merge"), "refs/heads/main")

    def test_a_config_that_was_absent_and_is_created_is_caught_and_removed(self):
        absent = self.tmp / "later" / "config"
        guard = git_env.ConfigGuard([absent])
        absent.parent.mkdir()
        absent.write_text("[core]\n\tbare = true\n", encoding="utf-8")
        wrong = guard.check()
        self.assertEqual(len(wrong), 1, wrong)
        self.assertIn("the file was created (put back)", wrong[0])
        self.assertFalse(absent.exists())


class TheHelpers(unittest.TestCase):
    def test_no_test_sets_user_or_core_config_without_local(self):
        bad = re.compile(r"""(["'])config\1,\s*(["'])(?:user|core|init)\.[\w.]+\2,\s*["']""")
        found = [f"{p.name}:{n}" for p in sorted(HERE.glob("*.py"))
                 for n, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
                 if bad.search(line) and p.name != "test_git_isolation.py"]
        self.assertEqual(found, [], "git config without --local on a test's repo")

    def test_the_run_is_isolated(self):
        self.assertNotIn("GIT_DIR", os.environ)
        self.assertEqual(os.environ.get("GIT_CONFIG_NOSYSTEM"), "1")
        self.assertTrue(Path(os.environ["GIT_CONFIG_GLOBAL"]).is_file())
        self.assertNotEqual(Path(os.environ["GIT_CONFIG_GLOBAL"]).resolve(), (Path.home() / ".gitconfig").resolve())


if __name__ == "__main__":
    unittest.main()

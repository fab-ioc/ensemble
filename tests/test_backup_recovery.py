"""The projects backup gets past a git lock left by a killed git, never takes
one from a live git, lets a long add finish, and says when it keeps failing."""
import own_home  # noqa: F401  (first: this run gets its own home)
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import backup
import git_lock

POSIX = os.name == "posix"


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="bkr-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "projects"
        (self.root / "Proj").mkdir(parents=True)
        self.write("notes.md", "one")
        self.lock = self.root / ".git" / "index.lock"
        state, history = dict(backup._STATE), dict(backup._HISTORY)

        def restore():
            backup._STATE.update(state)
            backup._HISTORY.clear()
            backup._HISTORY.update(history)
            backup._FILE = backup._TELL = None
        self.addCleanup(restore)

    def write(self, name, text):
        (self.root / "Proj" / name).write_text(text, encoding="utf-8")

    def age(self, path, seconds):
        t = time.time() - seconds
        os.utime(path, (t, t))

    def leave_lock(self, seconds=backup.LOCK_AGE_S + 60):
        self.lock.write_bytes(b"")
        self.age(self.lock, seconds)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Locks(Base):
    def setUp(self):
        super().setUp()
        self.assertTrue(backup.run_backup(self.root)["ok"])
        self.write("notes.md", "two")

    def test_a_stale_lock_is_cleared_and_the_backup_commits_and_pushes(self):
        bare = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        self.leave_lock()
        head = self.root / ".git" / "HEAD.lock"
        head.write_bytes(b"")
        self.age(head, backup.LOCK_AGE_S + 60)
        r = backup.run_backup(self.root, str(bare))
        self.assertTrue(r["ok"], r["msg"])
        self.assertTrue(r["committed"] and r["pushed"])
        self.assertIn("cleared a leftover git lock (index.lock of ", r["msg"])
        self.assertEqual(git_lock.locks(self.root), [])
        pushed = _git(bare, "log", "--all", "-1", "--format=%H").stdout.strip()
        self.assertEqual(pushed, _git(self.root, "rev-parse", "HEAD").stdout.strip())

    def test_a_young_lock_is_left_and_the_run_says_why(self):
        self.leave_lock(60)
        r = backup.run_backup(self.root)
        self.assertFalse(r["ok"])
        self.assertTrue(self.lock.exists())
        self.assertIn("not yet 90 minutes old", r["msg"])
        self.assertIn("git add failed", r["msg"])

    @unittest.skipUnless(POSIX, "an editor that is a shell script")
    def test_a_lock_held_by_a_live_git_is_left(self):
        # git commit -a keeps index.lock while its editor is open.
        ed = self.tmp / "editor.sh"
        ed.write_text("#!/bin/sh\ntouch \"$0.open\"\nexec sleep 60\n", encoding="utf-8")
        ed.chmod(0o755)
        p = subprocess.Popen(["git", "-C", str(self.root), "-c", "user.name=x", "-c", "user.email=x@example.com",
                              "commit", "-a"], env={**os.environ, "GIT_EDITOR": str(ed)}, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.time() + 20
            while not Path(f"{ed}.open").exists() and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(self.lock.exists())
            self.age(self.lock, backup.LOCK_AGE_S + 60)
            r = backup.run_backup(self.root)
            self.assertFalse(r["ok"])
            self.assertTrue(self.lock.exists())
            self.assertIn(f"a git process is working there (pid {p.pid})", r["msg"])
        finally:
            os.killpg(p.pid, 9)
            p.wait()

    def test_a_repository_the_backup_did_not_make_keeps_its_lock(self):
        other = self.tmp / "other"
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        lock = other / ".git" / "index.lock"
        lock.write_bytes(b"")
        self.age(lock, backup.LOCK_AGE_S + 60)
        r = backup.run_backup(other)
        self.assertFalse(r["ok"])
        self.assertTrue(lock.exists())
        self.assertIn("not made by the backup", r["msg"])

    def test_a_repository_from_before_the_mark_is_known_by_its_commits(self):
        _git(self.root, "config", "--unset", "ensemble.backup")
        self.assertTrue(backup._is_own(self.root))

    def test_what_cannot_be_found_out_counts_as_in_use(self):
        since = time.time() - 9000
        with mock.patch.object(git_lock.peer_process, "processes", side_effect=RuntimeError("no list")):
            self.assertIn("could not be listed", git_lock.in_use(self.root, since))
        one = mock.patch.object(git_lock.peer_process, "processes", return_value={42: (1, "git")})
        # Its folder cannot be read (Windows, another user's): its start decides.
        with one, mock.patch.object(git_lock, "_cwd", return_value=""):
            for started, held in ((since - 60, True), (None, True), (since + 3600, False)):
                with self.subTest(started=started), mock.patch.object(git_lock, "_started", return_value=started):
                    self.assertEqual(bool(git_lock.in_use(self.root, since)), held)

    def test_a_git_in_another_repository_does_not_hold_it(self):
        nested = self.root / "Proj" / "repo"
        subprocess.run(["git", "init", "-q", str(nested)], check=True)
        with mock.patch.object(git_lock.peer_process, "processes", return_value={42: (1, "git")}), \
                mock.patch.object(git_lock, "_started", return_value=1.0), \
                mock.patch.object(git_lock, "_names_a_git_dir", return_value=False) as told, \
                mock.patch.object(git_lock, "_cwd", return_value=str(nested)) as cwd:
            self.assertEqual(git_lock.in_use(self.root, time.time()), "")
            told.return_value = True                # --git-dir: its folder says nothing
            self.assertNotEqual(git_lock.in_use(self.root, time.time()), "")
            told.return_value = False
            cwd.return_value = str(self.root / "Proj")
            self.assertIn("working there", git_lock.in_use(self.root, time.time()))

    @unittest.skipUnless(POSIX, "a process's folder can be read")
    def test_a_lock_held_from_a_linked_worktree_is_left(self):
        # Its refs, and their locks, are in the main repository's .git.
        wt = self.tmp / "wt"
        self.assertEqual(_git(self.root, "worktree", "add", "-q", "-b", "side", str(wt)).returncode, 0)
        head = _git(self.root, "rev-parse", "HEAD").stdout.strip()
        ref = _git(self.root, "symbolic-ref", "HEAD").stdout.strip()
        p = subprocess.Popen(["git", "-C", str(wt), "update-ref", "--stdin"], text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            p.stdin.write(f"start\nupdate {ref} {head}\nprepare\n")
            p.stdin.flush()
            self.assertEqual([p.stdout.readline().strip() for _ in range(2)], ["start: ok", "prepare: ok"])
            lock = self.root / ".git" / f"{ref}.lock"
            self.age(lock, backup.LOCK_AGE_S + 60)
            cleared, left = git_lock.clear(self.root, backup.LOCK_AGE_S)
            self.assertEqual(cleared, [])
            self.assertIn(f"working there (pid {p.pid})", " ".join(left))
            self.assertTrue(lock.exists())
        finally:
            p.kill()
            p.communicate()
        self.assertEqual(len(git_lock.clear(self.root, backup.LOCK_AGE_S)[0]), 1)       # dead: cleared

    def test_a_worktree_that_cannot_be_followed_is_unknown(self):
        wt = self.tmp / "wt"
        wt.mkdir()
        self.assertEqual(git_lock._git_folder(str(self.root / "Proj")), os.path.realpath(self.root / ".git"))
        for text in ("gitdir: /nowhere/at/all", "nonsense"):
            (wt / ".git").write_text(text, encoding="utf-8")
            self.assertIsNone(git_lock._git_folder(str(wt)))

    def test_a_git_dir_that_cannot_be_read_counts(self):
        me = os.getpid()
        with mock.patch.object(git_lock.sys, "platform", "darwin"), \
                mock.patch.object(git_lock, "_ps", return_value="git gc"):
            self.assertTrue(git_lock._names_a_git_dir(me))
        with mock.patch.object(git_lock.sys, "platform", "linux"), \
                mock.patch.object(git_lock, "_ps", return_value=""):        # ps failed
            self.assertTrue(git_lock._names_a_git_dir(me))

    def test_ps_elapsed_time(self):
        for text, n in (("00:05", 5), (" 01:02:03\n", 3723), ("2-00:00:01", 172801), ("", None)):
            self.assertEqual(git_lock._seconds(text), n)

    def slow_add(self):
        """Every add of a .slow file takes 3 s."""
        _git(self.root, "config", "filter.slow.clean", "sleep 3; cat")
        (self.root / ".gitattributes").write_text("*.slow filter=slow\n", encoding="utf-8")
        self.write("big.slow", "x")

    def test_a_long_add_is_not_cut_off(self):
        self.slow_add()
        with mock.patch.dict(backup._git.__kwdefaults__, timeout=1.5):   # the short steps' limit
            r = backup.run_backup(self.root)
        self.assertTrue(r["ok"], r["msg"])
        self.assertIn("Proj/big.slow", _git(self.root, "ls-files").stdout)
        self.assertGreaterEqual(backup.LONG_S, 3600)
        self.assertGreater(backup.LOCK_AGE_S, backup.LONG_S + backup.STOP_GRACE_S)

    @unittest.skipUnless(POSIX, "Windows can only kill a git")
    def test_a_git_past_its_limit_removes_its_lock(self):
        self.slow_add()
        with mock.patch.object(backup, "LONG_S", 1):
            r = backup.run_backup(self.root)
        self.assertFalse(r["ok"])
        self.assertIn("timed out", r["msg"])
        self.assertFalse(self.lock.exists())


@unittest.skipUnless(shutil.which("git"), "git not installed")
class KeptOut(Base):
    """The size, nested repository and link rules hold at every depth, for what
    is staged already too, and nothing GitHub would refuse is committed."""
    DEEP = "Proj/" + "/".join(f"d{i}" for i in range(2, 13))        # 12 folders down

    def setUp(self):
        super().setUp()
        for name, mb in (("MAX_FILE_MB", 1), ("REFUSED_MB", 3)):
            p = mock.patch.object(backup, name, mb)
            p.start()
            self.addCleanup(p.stop)

    def big(self, rel, mb=2):
        f = self.root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(os.urandom(1024) * 1024 * mb)
        return f

    def tracked(self):
        return _git(self.root, "ls-files", "-z").stdout.split("\0")

    def run_ok(self, remote=""):
        r = backup.run_backup(self.root, remote)
        self.assertTrue(r["ok"], r["msg"])
        return r

    def test_the_rules_hold_12_folders_down(self):
        self.big(self.DEEP + "/run.cq4")
        (self.root / self.DEEP / "small.txt").write_text("s", encoding="utf-8")
        inner = self.root / self.DEEP / "clone"
        inner.mkdir()
        _git(inner, "init", "-q")                   # no commit: it would sink the add
        (inner / "a.txt").write_text("a", encoding="utf-8")
        found = [[self.DEEP + "/clone"], [self.DEEP + "/run.cq4"], []]
        if POSIX:
            os.symlink(self.tmp, self.root / self.DEEP / "link")
            found[2] = [self.DEEP + "/link"]
        self.assertEqual(list(backup.scan(self.root)), found)
        self.assertEqual(self.run_ok()["skipped"], 2)
        self.assertEqual([p for p in self.tracked() if p.startswith(self.DEEP)], [self.DEEP + "/small.txt"])

    def test_a_big_file_staged_but_in_no_commit_is_taken_out(self):
        for first in (True, False):                 # before any commit, and after one
            with self.subTest(first=first):
                if first:
                    backup.ensure_repo(self.root)
                rel = f"{self.DEEP}/run [{first}]*.cq4"
                f = self.big(rel)
                self.assertEqual(_git(self.root, "add", "-A").returncode, 0)
                f.write_bytes(b"y" * 5 * 1024 * 1024)       # still written to: git rm wants -f
                self.assertIn(rel, self.tracked())
                self.run_ok()
                self.assertNotIn(rel, self.tracked())
                self.assertIn("Proj/notes.md", self.tracked())
                self.assertEqual(f.stat().st_size, 5 * 1024 * 1024)
                self.assertNotIn(".cq4", _git(self.root, "log", "--all", "--name-only", "--format=").stdout)

    def test_a_staged_file_that_is_small_now_is_kept(self):
        self.run_ok()
        f = self.big("Proj/log.txt")
        _git(self.root, "add", "-A")
        f.write_text("short", encoding="utf-8")
        self.run_ok()
        self.assertIn("Proj/log.txt", self.tracked())

    def test_what_the_scan_missed_is_left_out_and_excluded(self):
        self.big("Proj/grew.log")
        inner = self.root / "Proj" / "clone"
        inner.mkdir()
        _git(inner, "init", "-q")
        _git(inner, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "c")
        with mock.patch.object(backup, "scan", return_value=([], [], [])):
            self.assertEqual(self.run_ok()["skipped"], 2)
            self.assertEqual(self.run_ok()["skipped"], 0)       # not added again
        self.assertEqual([p for p in self.tracked() if "grew" in p or "clone" in p], [])

    def test_without_a_remote_a_file_of_any_size_stays_in_the_backup(self):
        self.big("Proj/data.bin", 1)
        self.run_ok()
        self.big("Proj/data.bin", 4)
        self.write("new.md", "n")
        self.assertTrue(self.run_ok()["committed"])
        self.assertEqual(_git(self.root, "cat-file", "-s", "HEAD:Proj/data.bin").stdout.strip(), str(4 * 1024 * 1024))
        self.assertIn("Proj/new.md", self.tracked())

    def test_a_committed_file_stays_tracked_until_it_is_too_big_to_push(self):
        remote = str(self.tmp / "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", remote], check=True)
        f = self.big("Proj/data.bin", 1)
        self.run_ok(remote)
        head = _git(self.root, "rev-parse", "HEAD").stdout
        self.big("Proj/data.bin", 2)                # over the limit, but in a commit
        self.assertTrue(self.run_ok(remote)["committed"])
        self.assertIn("Proj/data.bin", self.tracked())
        self.assertNotEqual(_git(self.root, "rev-parse", "HEAD").stdout, head)
        head = _git(self.root, "rev-parse", "HEAD").stdout
        self.big("Proj/data.bin", 4)
        self.write("notes.md", "changed")
        r = backup.run_backup(self.root, remote)
        self.assertFalse(r["ok"])
        self.assertFalse(r["committed"])
        self.assertIn("nothing committed: GitHub refuses a file over 3 MB, and these are: Proj/data.bin (4 MB)", r["msg"])
        self.assertEqual(_git(self.root, "rev-parse", "HEAD").stdout, head)
        f.unlink()
        r = self.run_ok(remote)                     # moved away: the backup goes on
        self.assertTrue(r["committed"] and r["pushed"])

    def test_changes_that_are_not_staged_make_no_commit(self):
        """A pointer that an earlier backup committed, with files changed in
        its repository: status lists it, and there is nothing to commit."""
        inner = self.root / "Proj" / "clone"
        inner.mkdir()
        _git(inner, "init", "-q")
        (inner / "a.txt").write_text("a", encoding="utf-8")
        _git(inner, "add", "-A")
        _git(inner, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c")
        backup.ensure_repo(self.root)
        _git(self.root, "add", "-A")
        _git(self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "c")
        (inner / "a.txt").write_text("b", encoding="utf-8")
        self.assertIn("clone", _git(self.root, "status", "--porcelain").stdout)
        self.assertFalse(self.run_ok()["committed"])
        (self.root / "Proj" / "notes.md").unlink()
        self.assertTrue(self.run_ok()["committed"])         # a deletion alone is something to commit

    @unittest.skipUnless(POSIX, "Windows has no such name")
    def test_a_big_file_whose_name_ends_in_spaces(self):
        self.big("Proj/run  ")
        self.assertEqual(self.run_ok()["skipped"], 1)
        self.assertEqual(_git(self.root, "status", "--porcelain").stdout, "")

    @unittest.skipUnless(POSIX, "Windows has no such names")
    def test_a_line_break_in_a_name_leaves_out_that_file_alone(self):
        self.big("Proj/run\nnotes.md")              # its second half is another file's name
        self.big("Proj/cap\rtwo.bin")
        os.symlink(self.tmp, self.root / "Proj" / "link\nkeep.txt")
        self.write("keep.txt", "k")
        self.assertEqual(self.run_ok()["skipped"], 2)
        self.assertEqual(sorted(p for p in self.tracked() if p.startswith("Proj/")),
                         ["Proj/keep.txt", "Proj/notes.md"])
        self.assertEqual(_git(self.root, "status", "--porcelain").stdout, "")

    def test_paths_are_split_by_length_for_the_command_line(self):
        paths = [f"Proj/{i:03d}-" + "n" * 200 for i in range(300)]
        calls = []

        def git(root, *args, **kw):
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")
        with mock.patch.object(backup, "_git", git):
            self.assertEqual(backup._untrack(self.root, paths), "")
        self.assertEqual([p for c in calls for p in c[c.index("--") + 1:]], paths)
        self.assertLess(max(len(subprocess.list2cmdline(c)) for c in calls), 16_000)
        self.assertEqual(backup._batches([]), [])
        self.assertEqual(backup._batches(["x" * 20_000, "y"]), [["x" * 20_000], ["y"]])

    def test_the_exclude_file_is_split_once_and_gets_no_line_twice(self):
        class Text(str):
            splits = 0

            def split(self, *a):
                Text.splits += 1
                return super().split(*a)
        backup.ensure_repo(self.root)
        ex = self.root / ".git" / "info" / "exclude"
        lines = [f"/Proj/{i}\x0c\u2028.bin" for i in range(50)]       # characters splitlines() cuts at
        self.assertIsNone(backup._add_excludes(self.root, lines))
        text = ex.read_text(encoding="utf-8")
        with mock.patch.object(Path, "read_text", lambda *a, **kw: Text(text)):
            self.assertIsNone(backup._add_excludes(self.root, lines + ["/new"]))
        self.assertEqual(Text.splits, 1)
        self.assertEqual(ex.read_text(encoding="utf-8"), text + "/new\n")

    def test_git_that_cannot_say_what_is_staged_stops_the_backup(self):
        self.run_ok()
        self.write("notes.md", "two")
        real = backup._git

        def broken(root, *args, **kw):
            r = real(root, *args, **kw)
            return subprocess.CompletedProcess(r.args, 128, "", "planted") if args[0] == "cat-file" else r
        with mock.patch.object(backup, "_git", broken):
            r = backup.run_backup(self.root)
        self.assertFalse(r["ok"] or r["committed"])
        self.assertIn("planted", r["msg"])

    @unittest.skipUnless(sys.platform == "linux", "only here is a name any bytes")
    def test_a_name_that_is_not_utf8(self):
        d = os.fsencode(self.root / "Proj")
        for name in (b"big-\xff.bin", b"staged-\xff.bin"):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(b"x" * 2 * 1024 * 1024)
        backup.ensure_repo(self.root)
        _git(self.root, "add", "-A")
        self.run_ok()
        self.assertNotIn(".bin", "".join(self.tracked()))
        self.assertEqual(self.run_ok()["skipped"], 2)


class Notices(Base):
    H = 3600.0

    def setUp(self):
        super().setUp()
        self.file = self.tmp / "backup.json"
        self.told = []
        self.can_tell = True
        self.start()

    def start(self):
        """The hub starts: nothing in memory, what the file holds is read."""
        backup._STATE.update(lastRun=0.0, lastOk=None, lastMsg="", lastGood=0.0)
        backup.configure(self.file, lambda kind, text, rec, plain:
                         self.can_tell and not self.told.append((kind, text, plain)))

    def run_at(self, hour, ok):
        now = 1_800_000_000 + hour * self.H
        backup._STATE["lastRun"] = now
        backup._record({"ok": ok, "msg": "committed" if ok else "git add failed: planted"}, now)

    def kinds(self):
        return [t[0] for t in self.told]

    def test_told_once_then_daily_then_once_when_it_works(self):
        self.run_at(0, True)
        for h in (1, 2, 3):
            self.run_at(h, False)
        self.assertEqual(self.kinds(), [])          # 3 runs, but only 2 hours
        self.run_at(4, False)
        self.assertEqual(self.kinds(), ["down"])
        self.assertIn("4 runs in a row", self.told[0][1])
        self.assertIn("last good backup: ", self.told[0][1])
        self.assertIn("planted", self.told[0][1])
        self.assertEqual(self.told[0][2],
                         f"Your projects have not been backed up since {backup._when(1_800_000_000)}. The files "
                         "themselves are not affected, and Ensemble keeps trying. If this goes on, ask the PO in this "
                         "chat to look into it.\n\nTechnical detail: git add failed: planted")
        self.start()                                # a restart does not tell it again
        for h in range(5, 28):
            self.run_at(h, False)
        self.assertEqual(self.kinds(), ["down"])
        self.run_at(28, False)
        self.assertEqual(self.kinds(), ["down", "again"])
        self.run_at(29, True)
        self.run_at(30, True)
        self.assertEqual(self.kinds(), ["down", "again", "up"])
        when = backup._when(1_800_000_000 + 29 * self.H)
        self.assertEqual(self.told[2][1], f"The hourly backup of the projects folder works again ({when}).")
        self.assertEqual(self.told[2][2], f"Your projects are being backed up again. Last backup: {when}.")

    def test_three_hours_but_too_few_runs(self):
        self.run_at(0, False)
        self.run_at(5, False)
        self.assertEqual(self.kinds(), [])
        self.run_at(10, False)
        self.assertEqual(self.kinds(), ["down"])
        self.assertTrue(self.told[0][2].startswith("Your projects have not been backed up yet. The files"))

    def test_a_short_failure_is_told_to_nobody(self):
        self.run_at(0, False)
        self.run_at(1, True)
        self.assertEqual(self.kinds(), [])

    def test_a_notice_nobody_got_is_due_again(self):
        self.can_tell = False
        for h in range(5):
            self.run_at(h, False)
        self.can_tell = True
        self.run_at(5, False)
        self.assertEqual(self.kinds(), ["down"])

    def test_the_last_good_time_survives_a_restart(self):
        self.assertEqual(backup.status()["lastGoodText"], "no good backup yet")
        self.run_at(0, True)
        self.run_at(1, False)
        self.start()
        s = backup.status()
        self.assertEqual((s["lastGood"], s["lastOk"]), (1_800_000_000, False))
        self.assertEqual(s["lastGoodText"], "last good backup: "
                         + time.strftime("%Y-%m-%d %H:%M", time.localtime(1_800_000_000)))

    def test_values_of_another_kind_are_no_history(self):
        self.file.write_text('{"lastGood": "x", "lastRun": [], "history": {"fails": "x", "toldAt": {}}}',
                             encoding="utf-8")
        self.start()
        self.assertEqual(backup.status()["lastGoodText"], "no good backup yet")
        self.run_at(0, False)
        self.assertEqual(backup._HISTORY["fails"], 1)

    def test_a_damaged_file_is_no_history(self):
        self.file.write_text("[1", encoding="utf-8")
        self.start()
        self.run_at(0, True)
        self.assertEqual(backup.status()["lastGood"], 1_800_000_000)


class WhoIsTold(unittest.TestCase):
    def setUp(self):
        import chatroom
        import dashboard
        self.cr, self.d = chatroom, dashboard
        self.po = chatroom.create_room("PO", [{"identity": "po", "agent": "claude", "role": "po"}])["id"]
        self.addCleanup(chatroom.delete_room, self.po)

    def last(self):
        return self.cr.get_room(self.po, public=False)["messages"][-1]

    def test_the_back_up_now_button_is_answered(self):
        # The page sent POST while the hub answers PUT: the button got a 404.
        page = (Path(self.d.__file__).parent / "index.html").read_text(encoding="utf-8")
        self.assertIn("api('/api/backup/now', { method: 'PUT'", page)
        put = inspect.getsource(self.d.Handler._do_PUT)
        self.assertIn('p == "/api/backup/now"', put)

    def test_the_upkeep_po(self):
        with mock.patch.object(self.d.issues, "target_project", return_value={"poRoomId": self.po}), \
                mock.patch.object(self.d.quiet_reports, "hold") as hold:
            self.assertTrue(self.d.tell_backup("down", "planted words", {}, "plain words"))
        hold.assert_called_once()
        self.assertEqual(self.last()["reportKind"], "backup")
        self.assertIn("planted words", self.last()["text"])
        self.assertNotIn("plain words", self.last()["text"])

    def test_without_one_the_person_gets_the_hubs_card(self):
        rec = {}
        with mock.patch.object(self.d.issues, "target_project", return_value=None), \
                mock.patch.object(self.d, "load_projects", return_value=[{"id": "p"}, {"poRoomId": self.po}]) as pl:
            self.assertTrue(self.d.tell_backup("down", "planted words", rec, "plain words"))
            first = self.last()
            self.assertEqual(first["text"], "plain words")
            self.assertEqual(first["asks"][0]["question"], "The projects backup keeps failing.")
            self.assertEqual(first["asks"][0]["options"][0]["detail"],
                             "Closes this card. You are told again in a day if it still fails.")
            self.assertTrue(self.cr.is_hub_card(first))
            self.assertEqual(rec["card"]["mid"], first["id"])
            self.assertTrue(self.d.tell_backup("up", "works again", rec, "plain again"))
            self.assertEqual(self.last()["text"], "plain again")
            self.assertEqual(self.last()["asks"][0]["question"], "The projects backup works again.")
            self.assertEqual(self.last()["asks"][0]["options"][0]["detail"], "Closes this card.")
            self.assertNotEqual(rec["card"]["mid"], first["id"])
            pl.return_value = []
            self.assertFalse(self.d.tell_backup("down", "x", {}, "x"))


if __name__ == "__main__":
    unittest.main()

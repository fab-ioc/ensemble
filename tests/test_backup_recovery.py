"""The projects backup gets past a git lock left by a killed git, never takes
one from a live git, lets a long add finish, and says when it keeps failing."""
import own_home  # noqa: F401  (first: this run gets its own home)
import inspect
import os
import shutil
import subprocess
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
        with mock.patch.object(backup._git, "__defaults__", (1.5,)):    # the short steps' limit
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
        backup.configure(self.file, lambda kind, text, rec: self.can_tell and not self.told.append((kind, text)))

    def run_at(self, hour, ok):
        now = 1_800_000_000 + hour * self.H
        backup._STATE["lastRun"] = now
        backup._record({"ok": ok, "msg": "committed" if ok else "git add failed: planted"}, now)

    def kinds(self):
        return [k for k, _ in self.told]

    def test_told_once_then_daily_then_once_when_it_works(self):
        self.run_at(0, True)
        for h in (1, 2, 3):
            self.run_at(h, False)
        self.assertEqual(self.kinds(), [])          # 3 runs, but only 2 hours
        self.run_at(4, False)
        self.assertEqual(self.kinds(), ["down"])
        self.assertIn("4 runs in a row", self.told[0][1])
        self.assertIn("planted", self.told[0][1])
        self.start()                                # a restart does not tell it again
        for h in range(5, 28):
            self.run_at(h, False)
        self.assertEqual(self.kinds(), ["down"])
        self.run_at(28, False)
        self.assertEqual(self.kinds(), ["down", "again"])
        self.run_at(29, True)
        self.run_at(30, True)
        self.assertEqual(self.kinds(), ["down", "again", "up"])

    def test_three_hours_but_too_few_runs(self):
        self.run_at(0, False)
        self.run_at(5, False)
        self.assertEqual(self.kinds(), [])
        self.run_at(10, False)
        self.assertEqual(self.kinds(), ["down"])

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
            self.assertTrue(self.d.tell_backup("down", "planted words", {}))
        hold.assert_called_once()
        self.assertEqual(self.last()["reportKind"], "backup")
        self.assertIn("planted words", self.last()["text"])

    def test_without_one_the_person_gets_the_hubs_card(self):
        rec = {}
        with mock.patch.object(self.d.issues, "target_project", return_value=None), \
                mock.patch.object(self.d, "load_projects", return_value=[{"id": "p"}, {"poRoomId": self.po}]) as pl:
            self.assertTrue(self.d.tell_backup("down", "planted words", rec))
            first = self.last()
            self.assertTrue(self.cr.is_hub_card(first))
            self.assertEqual(rec["card"]["mid"], first["id"])
            self.assertTrue(self.d.tell_backup("up", "works again", rec))
            self.assertNotEqual(rec["card"]["mid"], first["id"])
            pl.return_value = []
            self.assertFalse(self.d.tell_backup("down", "x", {}))


if __name__ == "__main__":
    unittest.main()

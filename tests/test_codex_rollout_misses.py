import own_home  # noqa: F401  (first: this run gets its own home)
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import agents.codex as codex
from agents.codex import CodexAgent, _FALLBACK_INDEX


class CodexRolloutMissTests(unittest.TestCase):
    def test_known_missing_id_skips_full_history_but_sees_new_targeted_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            agent = CodexAgent()
            sid = "12345678-1234-1234-1234-123456789abc"
            _FALLBACK_INDEX.clear()
            folder = root / "2026" / "10" / "13"
            folder.mkdir(parents=True)
            legacy = folder / "rollout-legacy.jsonl"
            legacy.write_text('{"type":"session_meta","payload":{"id":"another"}}\n',
                              encoding="utf-8")
            with patch.object(agent, "sessions_dir", return_value=root), \
                    patch.object(codex, "_read_meta", wraps=codex._read_meta) as read:
                self.assertEqual(agent.rollouts_for_session(sid), [])
                self.assertEqual(agent.rollouts_for_session(sid), [])
                self.assertEqual(read.call_count, 1)
                path = folder / f"rollout-2026-10-13T00-00-00-{sid}.jsonl"
                path.write_text("", encoding="utf-8")
                self.assertEqual(agent.rollouts_for_session(sid), [path])
            _FALLBACK_INDEX.clear()

    def test_partial_legacy_file_is_retried_after_metadata_arrives(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "2026" / "10" / "13"
            folder.mkdir(parents=True)
            path = folder / "rollout-legacy.jsonl"
            path.write_text("", encoding="utf-8")
            _FALLBACK_INDEX.clear()
            agent = CodexAgent()
            with patch.object(agent, "sessions_dir", return_value=root), \
                    patch.object(codex, "_FALLBACK_RESCAN_SECONDS", 0):
                self.assertEqual(agent.rollouts_for_session("legacy-id"), [])
                path.write_text('{"type":"session_meta","payload":{"id":"legacy-id"}}\n',
                                encoding="utf-8")
                self.assertEqual(agent.rollouts_for_session("legacy-id"), [path])
            _FALLBACK_INDEX.clear()

    def test_a_folder_lookup_reads_an_unchanged_rollout_once(self):
        """#494: the full room list asks this for every Codex seat without an id."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "2026" / "10" / "13"
            folder.mkdir(parents=True)
            line = '{"type":"session_meta","payload":{"id":"%s","cwd":"%s"}}\n'
            for n in range(3):
                (folder / f"rollout-{n}.jsonl").write_text(line % (f"s{n}", f"/w/{n}"), encoding="utf-8")
            late = folder / "rollout-late.jsonl"
            late.write_text("", encoding="utf-8")
            agent = CodexAgent()
            with patch.object(agent, "sessions_dir", return_value=root), \
                    patch.object(codex, "_read_meta", wraps=codex._read_meta) as read:
                for n in (0, 1, 2, 0, 1, 2):
                    self.assertEqual(agent.latest_session_id_for_cwd(f"/w/{n}"), f"s{n}")
                per_file = [c.args[0].name for c in read.call_args_list]
                self.assertEqual({n: per_file.count(n) for n in per_file if n != late.name},
                                 {f"rollout-{n}.jsonl": 1 for n in range(3)})
                # One without its first line yet is read again, and found when it has it.
                late.write_text(line % ("new", "/w/9"), encoding="utf-8")
                self.assertEqual(agent.latest_session_id_for_cwd("/w/9"), "new")
                # Another conversation in the same file (a changed time and size).
                (folder / "rollout-0.jsonl").write_text(line % ("other", "/w/0"), encoding="utf-8")
                self.assertEqual(agent.latest_session_id_for_cwd("/w/0"), "other")


class AsFreshAsTheGlob(unittest.TestCase):
    """The look at the folders' times finds what the glob found, at every moment (ED-536)."""

    SID = "12345678-1234-1234-1234-123456789abc"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "sessions"
        self.root.mkdir()
        codex._LISTED.clear()
        self.addCleanup(codex._LISTED.clear)
        self.clock = time.time_ns() - 10**15        # each change moves its folder's time on, long ago

    def same(self) -> list[Path]:
        want = sorted(self.root.glob(f"*/*/*/rollout-*-{self.SID}.jsonl"))
        for _ in range(2):      # listed, then from what was listed
            self.assertEqual(sorted(codex._rollouts_now(self.root, self.SID)), want)
        return want

    def settle(self):
        """All that changed did so long ago, each time at another moment."""
        for d, _subs, _files in os.walk(self.root):
            if time.time_ns() - os.stat(d).st_mtime_ns < 10**12:
                self.clock += 10**9
                os.utime(d, ns=(self.clock, self.clock))

    def day(self, name: str) -> Path:
        d = self.root / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    def rollout(self, day: str, sid: str = SID, at: str = "a") -> Path:
        p = self.day(day) / f"rollout-{at}-{sid}.jsonl"
        p.write_text("", encoding="utf-8")
        return p

    def test_every_change(self):
        steps = (
            (0, lambda: None),
            (0, lambda: self.rollout("2026/10/13", "another")),
            (1, lambda: self.rollout("2026/10/13")),
            (2, lambda: self.rollout("2026/10/13", at="b")),            # the same folder again
            (3, lambda: self.rollout("2025/01/02")),                    # new folders, at every level
            (3, lambda: (self.root / f"2026/rollout-x-{self.SID}.jsonl").write_text("")),    # not a day's
            (3, lambda: (self.day("2026/10/13") / f"notes-{self.SID}.jsonl").write_text("")),
            (2, lambda: (self.root / "2026/10/13" / f"rollout-a-{self.SID}.jsonl").unlink()),
            (1, lambda: shutil.rmtree(self.root / "2025")),
            (1, lambda: (self.root / "2026/10/13").rename(self.root / "2026/10/14")),
            (0, lambda: shutil.rmtree(self.root / "2026")),
            (0, lambda: self.root.rmdir()),
            (1, lambda: self.rollout("2026/12/29")),
        )
        for settled in (True, False):
            for n, (found, change) in enumerate(steps[:-2] if settled else steps):
                with self.subTest(settled=settled, step=n):
                    change()
                    if settled:
                        self.settle()
                    self.assertEqual(len(self.same()), found)

    def test_a_folder_that_did_not_change_is_not_listed(self):
        for n in range(5):
            self.rollout(f"2026/10/{n}", "another")
        self.settle()
        codex._rollouts_now(self.root, self.SID)
        with patch.object(codex.os, "scandir", wraps=os.scandir) as listed:
            self.assertEqual(codex._rollouts_now(self.root, self.SID), [])
            self.assertEqual(listed.call_count, 0)
            p = self.rollout("2026/10/3")
            self.assertEqual(codex._rollouts_now(self.root, self.SID), [p])
            self.assertEqual([c.args[0] for c in listed.call_args_list], [str(p.parent)])

    def test_a_folder_that_changed_just_now_is_listed_again(self):
        """A file added within the clock's step leaves the folder's time as it was."""
        self.rollout("2026/10/13", "another")
        d = self.root / "2026/10/13"
        at = os.stat(d).st_mtime_ns
        self.assertEqual(codex._rollouts_now(self.root, self.SID), [])
        p = self.rollout("2026/10/13")
        os.utime(d, ns=(at, at))
        self.assertEqual(codex._rollouts_now(self.root, self.SID), [p])

    def test_a_linked_folder_that_comes_back(self):
        away = self.root.parent / "disk"
        try:
            (self.root / "2026").symlink_to(away, target_is_directory=True)
        except OSError:
            self.skipTest("no links here")
        self.settle()
        self.assertEqual(self.same(), [])
        (away / "10/13").mkdir(parents=True)
        (away / "10/13" / f"rollout-a-{self.SID}.jsonl").write_text("")
        self.assertEqual(len(self.same()), 1)

    def test_the_agent_asks_it(self):
        agent = CodexAgent()
        with patch.object(agent, "sessions_dir", return_value=self.root):
            self.assertEqual(agent.rollouts_for_session(self.SID), [])
            p = self.rollout("2026/10/13")
            self.assertEqual(agent.rollouts_for_session(self.SID), [p])     # the table is a second old


if __name__ == "__main__":
    unittest.main()

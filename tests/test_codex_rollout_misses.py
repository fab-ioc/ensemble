import own_home  # noqa: F401  (first: this run gets its own home)
import tempfile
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


if __name__ == "__main__":
    unittest.main()

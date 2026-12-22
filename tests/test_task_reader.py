"""The cheap reader for every agent the hub launches (#320, #425 P469, #457 P505).

* ``cheapReader`` is on by default and saved as a bool; the old
  ``readerForTasks`` key (False in every hub's settings.json) is ignored;
* with it on, every launch gets the reader (P505): Claude a ``--plugin-dir``
  whose agent runs on Haiku with Read, Grep and Glob only, plus the rule that
  names it; Codex the rule with the headless ``claude -p --model haiku`` line
  (only when ``claude`` is on PATH); a reviewer also the diff exception;
* every launch with the setting off gets neither;
* the role reaches the wiring from a launch, and a resume keeps the plugin.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard  # noqa: E402


def _settings(**over) -> dict:
    return {**dashboard._SETTINGS_DEFAULTS, **over}


class Reader(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.settings = _settings()
        self.load = mock.patch.object(dashboard, "load_settings", side_effect=lambda: self.settings)
        for p in (self.load,
                  mock.patch.object(dashboard, "load_projects",
                                    return_value=[{"id": "p1", "poRoomId": "room-po"}]),
                  mock.patch.object(dashboard, "_rtk_task_room", return_value=False),
                  mock.patch.object(dashboard, "READER_PLUGIN_DIR", self.tmp / "reader" / "ensemble-reader"),
                  mock.patch.object(dashboard, "TASK_CLAUDE_SETTINGS", self.tmp / "task.json"),
                  mock.patch.object(dashboard, "USAGE_CLAUDE_SETTINGS", self.tmp / "usage.json"),
                  mock.patch.object(dashboard, "PO_CLAUDE_SETTINGS", self.tmp / "po.json"),
                  mock.patch.object(dashboard.shutil, "which", return_value="claude")):
            p.start()
            self.addCleanup(p.stop)
        self.task = {"id": "room-t", "launched": True}

    def test_on_by_default_saved_as_a_bool_and_the_old_key_ignored(self):
        self.assertIs(dashboard._SETTINGS_DEFAULTS["cheapReader"], True)
        self.assertNotIn("readerForTasks", dashboard._SETTINGS_DEFAULTS)
        self.settings = {**_settings(), "readerForTasks": False}   # an old hub's file
        args, _, brief = dashboard._rtk_task_wiring(self.task, "claude", "engineer")
        self.assertIn("--plugin-dir", args)
        self.assertIn(dashboard.READER_AGENT, brief)
        self.settings = _settings(cheapReader=False)
        args, _, brief = dashboard._rtk_task_wiring(self.task, "claude", "engineer")
        self.assertNotIn("--plugin-dir", args)
        self.assertNotIn(dashboard.READER_AGENT, brief)
        self.load.stop()
        with mock.patch.object(dashboard, "SETTINGS_FILE", self.tmp / "settings.json"), \
                mock.patch.object(dashboard, "DASHBOARD_DIR", self.tmp):
            self.assertIs(dashboard.save_settings({"cheapReader": 1})["cheapReader"], True)
            self.assertIs(dashboard.save_settings({"cheapReader": ""})["cheapReader"], False)
        self.load.start()

    def test_a_po_room_gets_the_reader_with_the_guarded_po_settings(self):
        po = {"id": "room-po", "launched": True}
        args, env, brief = dashboard._rtk_task_wiring(po, "claude", "")
        self.assertEqual(args[:2], ["--settings", str(dashboard.PO_CLAUDE_SETTINGS)])
        self.assertIn("--plugin-dir", args)
        self.assertEqual(brief, dashboard.READER_BRIEF["claude"])
        self.assertIn("artifact_guard.py", dashboard.PO_CLAUDE_SETTINGS.read_text(encoding="utf-8"))
        _, _, brief = dashboard._rtk_task_wiring(po, "codex", "")
        self.assertIn(dashboard.READER_BRIEF["codex"], brief)
        self.settings = _settings(cheapReader=False)
        args, _, brief = dashboard._rtk_task_wiring(po, "claude", "")
        self.assertNotIn("--plugin-dir", args)
        self.assertNotIn(dashboard.READER_AGENT, brief)

    def test_a_claude_owner_gets_the_plugin_and_the_brief(self):
        args, env, brief = dashboard._rtk_task_wiring(self.task, "claude", "engineer")
        self.assertEqual(args[0], "--settings")
        i = args.index("--plugin-dir")
        plugin = Path(args[i + 1])
        self.assertEqual(plugin, dashboard.READER_PLUGIN_DIR)
        manifest = json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"] + ":reader", dashboard.READER_AGENT)
        agent = (plugin / "agents" / "reader.md").read_text(encoding="utf-8")
        self.assertIn("\nname: reader\n", agent)
        self.assertIn("\nmodel: haiku\n", agent)
        self.assertIn("\ntools: Read, Grep, Glob\n", agent)
        self.assertNotIn("Bash", agent.split("---")[1])   # no shell: read-only by its tools
        self.assertNotIn("Edit", agent.split("---")[1])
        env.pop(dashboard.SUBAGENT_MODEL_ENV)    # every Claude's (P504), not the reader's
        # #457: the sweep reminder; P552: the reminder to write progress
        self.assertEqual(env, {dashboard.READER_NUDGE_ENV: "1", dashboard.PROGRESS_NUDGE_ENV: "1"})
        self.assertEqual(brief, dashboard.READER_BRIEF["claude"])
        self.assertIn(f"subagent_type `{dashboard.READER_AGENT}`", brief)
        self.assertTrue(brief.startswith("Rule: read through the cheap reader."))
        self.assertIn("exact lines you are about to edit or quote", brief)
        self.assertNotIn(dashboard.READER_REVIEW_BRIEF, brief)   # an owner reviews nothing

    def test_a_codex_owner_gets_the_headless_line(self):
        args, _, brief = dashboard._rtk_task_wiring(self.task, "codex", "engineer")
        self.assertEqual(args, [])
        self.assertTrue(brief.endswith("\n\n" + dashboard.READER_BRIEF["codex"]))
        self.assertIn("claude -p --model haiku --tools Read,Grep,Glob", brief)
        self.assertIn(dashboard.CODEX_CAP_BRIEF.format(tokens=4000), brief)   # the cap's line stays
        with mock.patch.object(dashboard.shutil, "which", return_value=None):
            _, _, brief = dashboard._rtk_task_wiring(self.task, "codex", "engineer")
        self.assertNotIn("claude -p", brief)

    def test_reviewers_and_adopted_rooms_get_it_too(self):
        # P505: every agent reads through the reader. The Ensemble PO room was
        # adopted from history, so _po_room was false and it got no reader
        # (since #458 _po_room is true for it).
        adopted = {"id": "room-a"}
        adopted_po = {"id": "room-po", "adopted": True}
        for room, role in ((self.task, "reviewer"), (self.task, "Reviewer 2"),
                           (adopted, "engineer"), (adopted_po, "ProductOwner")):
            review = role.lower().startswith("reviewer")
            args, env, brief = dashboard._rtk_task_wiring(room, "claude", role)
            self.assertIn("--plugin-dir", args, (room, role))
            self.assertIn("--agents", args, (room, role))
            self.assertEqual(env.get(dashboard.READER_NUDGE_ENV), "1", (room, role))
            self.assertIn(dashboard.READER_BRIEF["claude"], brief, (room, role))
            self.assertEqual(dashboard.READER_REVIEW_BRIEF in brief, review, (room, role))
            _, env, brief = dashboard._rtk_task_wiring(room, "codex", role)
            self.assertNotIn(dashboard.READER_NUDGE_ENV, env)   # Codex has no hooks
            self.assertIn(dashboard.READER_BRIEF["codex"], brief, (room, role))
            self.assertEqual(dashboard.READER_REVIEW_BRIEF in brief, review, (room, role))
        # The settings an adopted room gets carry the reminder hook too.
        args, _, _ = dashboard._rtk_task_wiring(adopted, "claude", "engineer")
        self.assertIn("reader_nudge.py", Path(args[1]).read_text(encoding="utf-8"))
        self.assertIn("never judge a change", (dashboard.READER_PLUGIN_DIR / "agents" / "reader.md")
                      .read_text(encoding="utf-8").lower())
        self.settings = _settings(cheapReader=False)
        for room, role in ((self.task, "reviewer"), (adopted, "engineer")):
            for agent in ("claude", "codex"):
                args, env, brief = dashboard._rtk_task_wiring(room, agent, role)
                self.assertNotIn("--plugin-dir", args)
                self.assertNotIn(dashboard.READER_NUDGE_ENV, env)
                self.assertNotIn("cheap reader", brief)

    def test_the_role_comes_from_the_launch_and_a_resume_keeps_the_plugin(self):
        argvs: list[list[str]] = []
        prompts: list[str] = []
        with mock.patch.object(dashboard, "DASHBOARD_DIR", self.tmp), \
                mock.patch.object(dashboard.agents, "get_agent", return_value=object()), \
                mock.patch.object(dashboard.BACKEND, "headless_launch",
                                  side_effect=lambda cwd, argv, prompt: (argvs.append(argv), prompts.append(prompt))[0] or argv), \
                mock.patch.object(dashboard.ptyrun, "create",
                                  side_effect=lambda *a, **k: types.SimpleNamespace(id="pty-new")):
            handler = dashboard.Handler.__new__(dashboard.Handler)
            handler.server = types.SimpleNamespace(server_address=("127.0.0.1", 8791))
            owner = {"identity": "claude", "agent": "claude", "kind": "agent", "sessionId": "",
                     "cwd": str(self.tmp), "role": "engineer"}
            reviewer = {"identity": "rev", "agent": "claude", "kind": "agent", "sessionId": "",
                        "cwd": str(self.tmp), "role": "reviewer"}
            room = {"id": "room-t", "title": "t", "cwd": str(self.tmp), "sharedCwd": True, "launched": True,
                    "tokens": {"tok": "claude", "tok2": "rev"}, "participants": [owner, reviewer]}
            handler._launch_room_agent_pty(room, owner, "do it", collab=True)
            handler._launch_room_agent_pty(room, reviewer, "", collab=True, prompt="review this")
        self.assertIn("--plugin-dir", argvs[0])
        self.assertIn(dashboard.READER_BRIEF["claude"], prompts[0])
        self.assertIn("--plugin-dir", argvs[1])   # P505: the reviewer too
        self.assertIn(dashboard.READER_REVIEW_BRIEF, prompts[1])
        self.assertNotIn(dashboard.READER_REVIEW_BRIEF, prompts[0])
        # Both launch paths and the resume pass the seat's role (a resume
        # recomputes the argv, so the plugin stays; its brief is not resent).
        src = Path(dashboard.__file__).read_text(encoding="utf-8")
        self.assertEqual(src.count('_rtk_task_wiring(room_full, agent_key, part.get("role", ""))'), 3)
        self.assertEqual(src.count("_rtk_task_wiring(room_full, agent_key)"), 0)


if __name__ == "__main__":
    unittest.main()

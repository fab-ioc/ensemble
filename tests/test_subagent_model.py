"""P504: a hub-launched Claude runs its subagents on Sonnet unless something
names a model.

Claude Code takes the model of a subagent from the Agent call's ``model``
parameter, else from the agent type's definition (the reader's Haiku), else
from ``CLAUDE_CODE_SUBAGENT_MODEL``, else the parent's model. So the hub sets
that variable in every Claude seat's environment, from one place
(``_rtk_task_wiring``), and never in a Codex seat's:

* every launch path (owner, reviewer, PO, resume, owner handover, PO switch)
  of a Claude seat carries ``CLAUDE_CODE_SUBAGENT_MODEL=sonnet`` by default,
  with the seat's own ``--model`` beside it, untouched;
* no Codex seat carries it, nor a resumed session the person drives or a past
  one brought in from the history (their own --model is left alone too);
* ``subagentModel`` in the settings file picks Haiku or the agent's own model
  ("inherit", passed as such so the hub's own environment never decides); a
  hand-edited value outside the choices reads as Sonnet, and is not saved.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import sys
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard  # noqa: E402
from tests.test_agent_models import _LaunchSeats  # noqa: E402

REAL_WIRING = dashboard._rtk_task_wiring
ENV = "CLAUDE_CODE_SUBAGENT_MODEL"


class SubagentModel(_LaunchSeats):
    def setUp(self):
        super().setUp()
        self.envs: list[dict] = []

        def create(cmd, cwd=None, env=None, label="", meta=None, **kw):
            self.made.append(list(cmd))
            self.envs.append(dict(env or {}))
            return types.SimpleNamespace(id="pty-new")
        settings = self.tmp / "agent-settings.json"
        settings.write_text("{}", encoding="utf-8")
        # The real wiring, with the files it would write kept in this test's
        # own folder.
        for p in (mock.patch.object(dashboard, "_rtk_task_wiring", REAL_WIRING),
                  mock.patch.object(dashboard, "_task_claude_settings",
                                    return_value=settings),
                  mock.patch.object(dashboard, "_usage_claude_settings",
                                    return_value=settings),
                  mock.patch.object(dashboard, "_reader_plugin",
                                    return_value=self.tmp / "reader"),
                  mock.patch.object(dashboard, "_rtk_task_room", return_value=False),
                  mock.patch.object(dashboard.ptyrun, "create", side_effect=create),
                  mock.patch.dict(os.environ, {ENV: "opus"})):   # the hub's own: never used
            p.start()
            self.addCleanup(p.stop)

    def launches(self, kind, model=""):
        """{seat: (argv, env)} for one launch of each seat kind."""
        self.envs.clear()
        seats = self.seats(kind, model)
        self.assertEqual(len(self.envs), len(seats))
        return {seat: (argv, env) for (seat, argv), env in zip(seats.items(), self.envs)}

    def test_every_claude_seat_runs_its_subagents_on_sonnet(self):
        for seat, (argv, env) in self.launches("claude").items():
            with self.subTest(seat=seat):
                self.assertEqual(argv[0], "claude")
                self.assertIn("--settings", argv)        # the real wiring ran
                self.assertEqual(env.get(ENV), "sonnet")

    def test_the_seat_keeps_its_own_model(self):
        self.choose(claude={"model": "opus"})
        for seat, (argv, env) in self.launches("claude").items():
            with self.subTest(seat=seat):
                self.assertEqual(self.flags(argv)["model"], "opus")
                self.assertEqual(env.get(ENV), "sonnet")
        for seat, (argv, env) in self.launches("claude", "fable").items():
            with self.subTest(seat=seat, named=True):
                self.assertEqual(self.flags(argv)["model"], "fable")
                self.assertEqual(env.get(ENV), "sonnet")

    def test_no_codex_seat_carries_it(self):
        for seat, (argv, env) in self.launches("codex").items():
            with self.subTest(seat=seat):
                self.assertEqual(argv[0], "codex")
                self.assertNotIn(ENV, env)
                self.assertFalse(any(ENV in a for a in argv))

    def test_the_setting_picks_haiku_or_the_agents_own_model(self):
        for choice in ("haiku", "inherit"):
            self.assertEqual(dashboard.save_settings({"subagentModel": choice})["subagentModel"],
                             choice)
            for seat, (_argv, env) in self.launches("claude").items():
                with self.subTest(choice=choice, seat=seat):
                    self.assertEqual(env.get(ENV), choice)

    def test_a_session_the_person_drives_or_brought_in_is_left_alone(self):
        """Like its own --model: a human-driven seat and a past session
        adopted from the history keep whatever their environment says."""
        for name, room_extra, human in (("human", {}, True),
                                        ("adopted", {"adopted": True}, False)):
            with self.subTest(seat=name):
                self.envs.clear()
                room, part = self.room("claude", **room_extra)
                part["sessionId"] = "0199-sid"
                self.handler._resume_room_agent_pty(room, part, collab=True, human=human)
                self.assertEqual(len(self.envs), 1)
                self.assertNotIn(ENV, self.envs[0])
        # The hub's own session in an adopted room (after a handover) is the hub's.
        self.envs.clear()
        room, part = self.room("claude", adopted=True)
        part.update(sessionId="0199-sid", rotations=[{"at": "x"}])
        self.handler._resume_room_agent_pty(room, part, collab=True)
        self.assertEqual(self.envs[0].get(ENV), "sonnet")

    def test_a_value_outside_the_choices_is_sonnet_and_not_saved(self):
        self.assertEqual(dashboard.save_settings({"subagentModel": "opus"})["subagentModel"],
                         "sonnet")
        (self.tmp / "settings.json").write_text(json.dumps({"subagentModel": 7}),
                                                encoding="utf-8")
        self.assertEqual(dashboard.load_settings()["subagentModel"], "sonnet")
        for seat, (_argv, env) in self.launches("claude").items():
            with self.subTest(seat=seat):
                self.assertEqual(env.get(ENV), "sonnet")


if __name__ == "__main__":
    import unittest
    unittest.main()

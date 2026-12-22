from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import chatroom
import dashboard
import ensemble_tools


class _FakeAgent:
    def __init__(self, kind: str):
        self.display_name = kind.title()

    def installed(self) -> bool:
        return True


class _FakeHandler:
    _start_room = dashboard.Handler._start_room
    _start_or_resume_room = dashboard.Handler._start_or_resume_room
    _launch_guarded = dashboard.Handler._launch_guarded
    _start_room_now = dashboard.Handler._start_room_now
    _start_or_resume_room_now = dashboard.Handler._start_or_resume_room_now
    _resume_room = dashboard.Handler._resume_room
    _start_review = dashboard.Handler._start_review
    _review_limit_check = dashboard.Handler._review_limit_check

    def _rotate_lost_seats(self, room_full, restart):
        # The fixtures' seats have no conversation file on disk: here none is
        # lost (the rotation of a lost one is test_lost_sessions').
        return {}

    def __init__(self):
        self.launched = []
        self.resumed = []
        self.resume_notes = []
        self.review_prompts = []

    def _launch_room_agent_pty(self, room, part, task, collab=True,
                               prompt=None, cwd=None):
        self.launched.append((part["identity"], part["agent"], part.get("model", "")))
        if prompt is not None:
            self.review_prompts.append(prompt)
        return {"ptyId": len(self.launched), "cwd": room.get("cwd", ""),
                "sessionId": f"session-{len(self.launched)}"}

    def _resume_room_agent_pty(self, room, part, collab=True, seed="", human=False):
        self.resumed.append((part["identity"], part["agent"], part.get("model", "")))
        return {"ptyId": 100 + len(self.resumed), "cwd": room.get("cwd", ""),
                "sessionId": part.get("sessionId", ""), "prompted": False}

    def _deliver_after_resume(self, room_id, targets, solo):
        self.resume_notes.extend((room_id, ident, pty) for ident, pty, note in targets if note)
        dashboard._RESUMES.pop(room_id, None)    # nothing runs to settle here


def _window(kind: str, percent, *, trusted=True, rolled_over=False,
            reset_unknown=False, resets_at=None):
    return {"kind": kind, "percent": percent, "trusted": trusted,
            "rolledOver": rolled_over, "resetUnknown": reset_unknown,
            "resetsAt": resets_at}


def _snapshot(claude_windows, codex_windows):
    return {
        "warnPercent": 80,
        "alarmPercent": 95,
        "sources": [
            {"source": "claude", "state": "ok", "windows": claude_windows},
            {"source": "codex", "state": "ok", "windows": codex_windows},
        ],
    }


class AllocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.old_rooms_dir = chatroom.ROOMS_DIR
        chatroom.ROOMS_DIR = Path(self.temp.name) / "rooms"
        self.agent_patch = mock.patch.object(
            dashboard.agents, "get_agent", side_effect=lambda kind: _FakeAgent(kind))
        self.agent_patch.start()
        # Never this machine's settings: its pacing switch or a kind preferred
        # there (Settings › Agent models) would decide instead of the defaults.
        self.settings_patch = mock.patch.object(
            dashboard, "SETTINGS_FILE", Path(self.temp.name) / "settings.json")
        self.settings_patch.start()

    def tearDown(self):
        self.settings_patch.stop()
        self.agent_patch.stop()
        chatroom.ROOMS_DIR = self.old_rooms_dir
        self.temp.cleanup()

    def room(self, preference=None, *, launched=False):
        seats = preference or [
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ]
        members = [{"identity": s["agent"], "agent": s["agent"],
                    "model": s.get("model", ""), "role": s.get("role", "")}
                   for s in seats]
        created = chatroom.create_room("allocation test", members)
        room = chatroom.get_room(created["id"], public=False)
        room.update({"mode": "solo" if len(seats) == 1 else "collab",
                     "launched": launched, "spec": "Do the work.",
                     "cwd": self.temp.name})
        if preference is not None:
            room["agentPreference"] = preference
        chatroom.update_room(room)
        return room

    def test_launch_with_five_hour_only_preferred_does_not_switch_at_other_reset(self):
        room = self.room([
            {"agent": "codex", "model": "gpt-owner", "role": "engineer"},
            {"agent": "claude", "model": "opus", "role": "reviewer"},
        ])
        snap = _snapshot(
            [_window("seven_day", 90, resets_at=time.time() + 4 * 3600)],
            [_window("five_hour", 10)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap), \
                mock.patch.object(dashboard, "pace_settings",
                                  return_value={"enabled": True, "margin": 15}):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual(saved["allocation"]["chosen"][0]["agent"], "codex")
        self.assertEqual(saved["allocation"]["usage"]["decision"],
                         "preferred_below_warning")
        self.assertNotIn("allowance check failed", saved["allocation"]["reason"])

    def test_review_starts_with_five_hour_only_preferred_at_other_reset(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        snap = _snapshot(
            [_window("seven_day", 90, resets_at=time.time() + 4 * 3600)],
            [_window("five_hour", 10)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap), \
                mock.patch.object(dashboard, "pace_settings",
                                  return_value={"enabled": True, "margin": 15}):
            review = _FakeHandler()._start_review(
                room["id"], reviewer["identity"],
                {"id": "msg-reset", "from": "claude", "text": "Please review."})

        self.assertIsNotNone(review)
        self.assertNotEqual(review["allocation"]["usage"]["decision"], "check_failed")
        self.assertIn("no current 7-day reading", review["allocation"]["reason"])

    def test_unknown_review_pace_uses_owner_kind(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        snap = _snapshot([_window("five_hour", 40), _window("seven_day", 55)],
                         [_window("five_hour", 20), _window("seven_day", 30)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual([p["agent"] for p in chatroom.agent_participants(saved)],
                         ["claude", "claude"])
        self.assertTrue(saved["allocation"]["changed"])
        self.assertEqual(saved["allocation"]["usage"]["kinds"]["claude"]["percent"], 55)

    def test_launch_reviewer_cross_checks_even_when_lineup_names_owner_kind(self):
        room = self.room([
            {"agent": "claude", "role": "engineer"},
            {"agent": "claude", "role": "reviewer", "alt": {"agent": "codex"}},
        ])
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("seven_day", 10, resets_at=reset)],
                         [_window("seven_day", 30, resets_at=reset)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)
        chosen = chatroom.get_room(room["id"], public=False)["allocation"]
        self.assertEqual([s["agent"] for s in chosen["chosen"]], ["claude", "codex"])
        self.assertIn("cross-check", chosen["reason"])
        self.assertIn("Codex 7-day window at 30%", chosen["reason"])
        self.assertIn("within its", chosen["reason"])

    def test_swap_at_warning_uses_alternative_model_and_default(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer",
             "alt": {"agent": "codex", "model": "gpt-owner"}},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        original_tokens = dict(room["tokens"])
        snap = _snapshot([_window("five_hour", 80), _window("seven_day", 20)],
                         [_window("five_hour", 12), _window("seven_day", 18)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        chosen = saved["allocation"]["chosen"]
        self.assertEqual([(s["agent"], s["model"], s["role"]) for s in chosen], [
            ("codex", "gpt-owner", "engineer"),
            ("codex", "gpt-review", "reviewer"),
        ])
        self.assertTrue(saved["allocation"]["changed"])
        self.assertIn("Owner switched to Codex: Claude 5-hour window at 80%.",
                      saved["allocation"]["reason"])
        self.assertEqual(len(saved["tokens"]), len(original_tokens))
        self.assertEqual(chatroom.owners(saved), ["codex"])
        reviewer = next(p for p in chatroom.agent_participants(saved)
                        if p["role"] == "reviewer")
        self.assertTrue(chatroom.is_on_mention(saved, reviewer))

    def test_both_past_alarm_starts_as_preferred_and_says_so(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        snap = _snapshot([_window("five_hour", 96)], [_window("seven_day", 99)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertTrue(saved["launched"])
        self.assertFalse(saved["allocation"]["changed"])
        self.assertIn("both at or above the 95% alarm", saved["allocation"]["reason"])

    def test_unknown_reading_keeps_preference(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        snap = _snapshot(
            [_window("five_hour", None, rolled_over=True)],
            [_window("five_hour", 10)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertFalse(saved["allocation"]["changed"])
        self.assertIn("unavailable", saved["allocation"]["reason"])

    def test_malformed_cached_reading_never_blocks_start(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        snap = _snapshot([_window("five_hour", "not-a-number")],
                         [_window("five_hour", 10)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertTrue(saved["launched"])
        self.assertFalse(saved["allocation"]["changed"])
        self.assertEqual(saved["allocation"]["reason"],
                         "Preferred line-up kept because the allowance check failed.")
        self.assertEqual(saved["allocation"]["usage"]["error"], "ValueError")

    def test_snapshot_failure_never_blocks_start(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        with mock.patch.object(dashboard.usage, "snapshot", side_effect=OSError("cache")):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertTrue(saved["launched"])
        self.assertEqual(saved["allocation"]["usage"]["error"], "OSError")

    def test_untrusted_window_counts_at_its_floor(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        snap = _snapshot([_window("five_hour", 86, trusted=False)],
                         [_window("five_hour", 10)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertTrue(saved["allocation"]["changed"])
        self.assertIn("window at 86% or more", saved["allocation"]["reason"])

    def test_uninstalled_preference_is_never_chosen(self):
        preference = [{"agent": "claude", "model": "opus", "role": "engineer",
                       "alt": {"agent": "codex", "model": "gpt-owner"}}]
        chosen, allocation = dashboard.choose_first_launch_allocation(
            preference,
            _snapshot([_window("five_hour", 10)], [_window("five_hour", 99)]),
            installed=lambda kind: kind == "codex")

        self.assertEqual(chosen, [
            {"agent": "codex", "model": "gpt-owner", "role": "engineer"}])
        self.assertTrue(allocation["changed"])
        self.assertIn("not installed", allocation["reason"])

    def test_human_created_solo_keeps_the_picked_agent_and_model(self):
        task_dir = Path(self.temp.name) / "human-solo"
        workspace = {"mode": "empty", "taskDir": str(task_dir)}
        preference = [{"agent": "claude", "model": "opus", "role": "engineer",
                       "alt": {"agent": "codex", "model": "gpt-owner"}}]
        with mock.patch.object(dashboard, "setup_session_workspace",
                               return_value=(True, str(task_dir), workspace, "")):
            ok, room, error = dashboard.create_task(
                "human solo", "Do the work.", "", preference, "empty", human=True)
        self.assertTrue(ok, error)

        with mock.patch.object(dashboard.usage, "snapshot",
                               side_effect=AssertionError("human pick read usage")):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        agent = chatroom.agent_participants(saved)[0]
        self.assertEqual((agent["agent"], agent["model"]), ("claude", "opus"))
        self.assertTrue(saved["lineupPickedByHuman"])
        self.assertFalse(saved["allocation"]["changed"])
        self.assertEqual(saved["allocation"]["reason"],
                         "kept as picked: a one-agent task you created")

    def test_agent_created_solo_is_reallocated(self):
        task_dir = Path(self.temp.name) / "agent-solo"
        workspace = {"mode": "empty", "taskDir": str(task_dir)}
        preference = [{"agent": "claude", "model": "opus", "role": "engineer",
                       "alt": {"agent": "codex", "model": "gpt-owner"}}]
        with mock.patch.object(dashboard, "setup_session_workspace",
                               return_value=(True, str(task_dir), workspace, "")):
            ok, room, error = dashboard.create_task(
                "agent solo", "Do the work.", "", preference, "empty")
        self.assertTrue(ok, error)
        snap = _snapshot([_window("five_hour", 84)], [_window("five_hour", 10)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        agent = chatroom.agent_participants(saved)[0]
        self.assertEqual((agent["agent"], agent["model"]), ("codex", "gpt-owner"))
        self.assertFalse(saved["lineupPickedByHuman"])
        self.assertTrue(saved["allocation"]["changed"])

    def test_human_draft_reassignment_marks_the_lineup_as_picked(self):
        preference = [{"agent": "codex", "model": "gpt-owner", "role": "engineer"}]
        room = self.room(preference)

        ok, reassigned, error = dashboard.reassign_task(
            room["id"], [{"agent": "claude", "model": "opus", "role": "engineer"}],
            human=True)

        self.assertTrue(ok, error)
        self.assertTrue(reassigned["lineupPickedByHuman"])
        with mock.patch.object(dashboard.usage, "snapshot",
                               side_effect=AssertionError("human reassignment read usage")):
            _FakeHandler()._start_room(reassigned)
        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual(chatroom.agent_participants(saved)[0]["agent"], "claude")
        self.assertEqual(saved["allocation"]["reason"],
                         "kept as picked: a one-agent task you created")

    def test_old_room_without_human_pick_marker_keeps_allowance_behavior(self):
        preference = [{"agent": "claude", "model": "opus", "role": "engineer",
                       "alt": {"agent": "codex", "model": "gpt-owner"}}]
        room = self.room(preference)
        self.assertNotIn("lineupPickedByHuman", room)
        snap = _snapshot([_window("five_hour", 81)], [_window("five_hour", 10)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual(chatroom.agent_participants(saved)[0]["agent"], "codex")
        self.assertTrue(saved["allocation"]["changed"])

    def test_review_swaps_away_from_the_owners_kind_before_launch(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "claude", "model": "sonnet", "role": "reviewer",
             "alt": {"agent": "codex", "model": "gpt-review"}},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        identity = reviewer["identity"]
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("five_hour", 25)],
                         [_window("five_hour", 20), _window("seven_day", 20, resets_at=reset)])
        handler = _FakeHandler()

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            review = handler._start_review(
                room["id"], identity,
                {"id": "msg-1", "from": "claude", "text": "Please review."})

        saved = chatroom.get_room(room["id"], public=False)
        chosen = chatroom.participant(saved, identity)
        self.assertEqual((chosen["identity"], chosen["agent"], chosen["model"]),
                         (identity, "codex", "gpt-review"))
        self.assertEqual(handler.launched[0], (identity, "codex", "gpt-review"))
        self.assertTrue(review["allocation"]["changed"])
        self.assertEqual(saved["reviewAllocations"][-1]["chosen"]["agent"], "codex")

    def test_review_uses_owner_kind_when_other_is_past_warning(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        identity = reviewer["identity"]
        owner = next(p for p in chatroom.agent_participants(room)
                     if p["role"] == "engineer")
        owner["sessionId"] = "owner-session"
        chatroom.update_room(room)
        snap = _snapshot([_window("five_hour", 20)], [_window("five_hour", 82)])

        handler = _FakeHandler()
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            handler._start_review(
                room["id"], identity,
                {"id": "msg-2", "from": "claude", "text": "Please review."})

        saved = chatroom.get_room(room["id"], public=False)
        chosen = chatroom.participant(saved, identity)
        self.assertEqual((chosen["identity"], chosen["agent"], chosen["model"]),
                         (identity, "claude", ""))
        self.assertIn("the owner's kind", saved["reviewAllocations"][-1]["reason"])
        self.assertEqual(handler.launched[0][1], "claude")
        self.assertNotEqual(chosen["sessionId"], "owner-session")

    def test_unknown_review_reading_keeps_current_reviewer_kind(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        snap = _snapshot([_window("five_hour", 20)],
                         [_window("five_hour", None, rolled_over=True)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            review = _FakeHandler()._start_review(
                room["id"], reviewer["identity"],
                {"id": "msg-3", "from": "claude", "text": "Please review."})

        saved = chatroom.get_room(room["id"], public=False)
        chosen = chatroom.participant(saved, reviewer["identity"])
        self.assertEqual((chosen["agent"], chosen["model"]), ("codex", "gpt-review"))
        self.assertFalse(review["allocation"]["changed"])
        self.assertEqual(review["allocation"]["usage"]["decision"], "unknown")
        self.assertIn("current allowance reading is unavailable",
                      review["allocation"]["reason"])

    def test_review_keeps_cross_check_when_owner_has_more_pace_room(self):
        room = self.room([
            {"agent": "claude", "role": "engineer"},
            {"agent": "codex", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("seven_day", 5, resets_at=reset)],
                         [_window("seven_day", 30, resets_at=reset)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _room, _part, allocation = dashboard.apply_review_allocation(
                room, reviewer["identity"])
        self.assertEqual((allocation["chosen"]["agent"], allocation["usage"]["decision"]),
                         ("codex", "cross_check"))
        self.assertIn("cross-check", allocation["reason"])
        self.assertIn("Codex 7-day window at 30%", allocation["reason"])
        self.assertIn("within its", allocation["reason"])

    def test_failed_review_reading_keeps_current_reviewer_and_launches(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        handler = _FakeHandler()

        with mock.patch.object(dashboard.usage, "snapshot", side_effect=OSError("cache")):
            review = handler._start_review(
                room["id"], reviewer["identity"],
                {"id": "msg-failed", "from": "claude", "text": "Please review."})

        self.assertIsNotNone(review)
        self.assertEqual(handler.launched[0][1:], ("codex", "gpt-review"))
        self.assertEqual(review["allocation"]["usage"]["error"], "OSError")
        self.assertIn("check failed", review["allocation"]["reason"])

    def test_both_review_kinds_past_alarm_uses_preferred_other_kind(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "claude", "model": "sonnet", "role": "reviewer",
             "alt": {"agent": "codex", "model": "gpt-review"}},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        snap = _snapshot([_window("five_hour", 96)], [_window("seven_day", 97)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            review = _FakeHandler()._start_review(
                room["id"], reviewer["identity"],
                {"id": "msg-alarm", "from": "claude", "text": "Please review."})

        self.assertEqual(review["allocation"]["chosen"]["agent"], "codex")
        self.assertIn("95% alarm", review["allocation"]["reason"])

    def test_review_never_chooses_an_uninstalled_kind(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("five_hour", 20)],
                         [_window("five_hour", 15), _window("seven_day", 15, resets_at=reset)])

        def installed_agent(kind):
            return _FakeAgent(kind) if kind == "claude" else None

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap), \
                mock.patch.object(dashboard.agents, "get_agent", side_effect=installed_agent):
            review = _FakeHandler()._start_review(
                room["id"], reviewer["identity"],
                {"id": "msg-install", "from": "claude", "text": "Please review."})

        self.assertEqual(review["allocation"]["chosen"]["agent"], "claude")
        self.assertIn("not installed", review["allocation"]["reason"])

    def test_review_allocation_history_is_capped(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("five_hour", 20)],
                         [_window("five_hour", 15), _window("seven_day", 15, resets_at=reset)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            for _ in range(23):
                room, reviewer, _allocation = dashboard.apply_review_allocation(
                    room, reviewer["identity"])

        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual(len(saved["reviewAllocations"]), 20)

    def test_review_allocation_preserves_a_message_posted_during_usage_read(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        snap = _snapshot([_window("five_hour", 20)], [_window("five_hour", 15)])

        def post_while_reading():
            chatroom.post_message(room["id"], "claude", "posted during allowance read")
            return snap

        with mock.patch.object(dashboard.usage, "snapshot", side_effect=post_while_reading):
            dashboard.apply_review_allocation(room, reviewer["identity"])

        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual(saved["messages"][-1]["text"], "posted during allowance read")

    def test_reviewer_listed_first_is_not_mistaken_for_the_owner(self):
        room = self.room([
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
            {"agent": "claude", "model": "opus", "role": "developer"},
        ], launched=True)
        reviewer = chatroom.agent_participants(room)[0]
        identity = reviewer["identity"]
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("five_hour", 20)],
                         [_window("five_hour", 15), _window("seven_day", 15, resets_at=reset)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            room, reviewer, first = dashboard.apply_review_allocation(room, identity)
            room, reviewer, second = dashboard.apply_review_allocation(room, identity)

        self.assertEqual((reviewer["identity"], reviewer["agent"]), (identity, "codex"))
        self.assertEqual(first["owner"]["agent"], "claude")
        self.assertEqual(second["owner"]["agent"], "claude")
        self.assertFalse(first["changed"])
        self.assertFalse(second["changed"])

    def test_both_review_kinds_at_warning_uses_owner_kind(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "claude", "model": "sonnet", "role": "reviewer",
             "alt": {"agent": "codex", "model": "gpt-review"}},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        snap = _snapshot([_window("five_hour", 84)], [_window("five_hour", 82)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _room, _reviewer, allocation = dashboard.apply_review_allocation(
                room, reviewer["identity"])

        self.assertEqual(allocation["chosen"]["agent"], "claude")
        self.assertIn("past the 80% warning", allocation["reason"])

    def test_review_never_goes_to_a_spent_kind_when_the_owners_is_not(self):
        # ED-138, 09-30: Claude 88%, Codex 100% (both past the warning); the
        # reviewer went to Codex and stopped at its usage-limit prompt.
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "claude", "model": "", "role": "reviewer",
             "alt": {"agent": "codex", "model": ""}},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        snap = _snapshot([_window("seven_day", 88)], [_window("seven_day", 100)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _room, _reviewer, allocation = dashboard.apply_review_allocation(
                room, reviewer["identity"])

        self.assertEqual(allocation["chosen"]["agent"], "claude")
        self.assertIn("past the 80% warning", allocation["reason"])

    def test_first_launch_moves_an_owner_off_a_spent_kind(self):
        room = self.room([
            {"agent": "codex", "model": "", "role": "engineer"},
            {"agent": "claude", "model": "", "role": "reviewer"},
        ])
        snap = _snapshot([_window("seven_day", 88)], [_window("seven_day", 100)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            _FakeHandler()._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertTrue(saved["allocation"]["changed"])
        self.assertEqual(saved["allocation"]["chosen"][0]["agent"], "claude")

    def test_review_kind_round_trip_restores_primary_and_alt_models(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer",
             "alt": {"agent": "claude", "model": "sonnet"}},
        ], launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        identity = reviewer["identity"]
        use_owner = _snapshot([_window("five_hour", 20)], [_window("five_hour", 83)])
        reset = time.time() + 5 * 86400
        use_other = _snapshot([_window("five_hour", 20)],
                              [_window("five_hour", 25), _window("seven_day", 25, resets_at=reset)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=use_owner):
            room, reviewer, first = dashboard.apply_review_allocation(room, identity)
        with mock.patch.object(dashboard.usage, "snapshot", return_value=use_other):
            room, reviewer, second = dashboard.apply_review_allocation(room, identity)

        self.assertEqual((first["chosen"]["agent"], first["chosen"]["model"]),
                         ("claude", "sonnet"))
        self.assertEqual((second["chosen"]["agent"], second["chosen"]["model"]),
                         ("codex", "gpt-review"))

    def test_old_room_without_preference_still_allocates_a_review(self):
        room = self.room(None, launched=True)
        reviewer = next(p for p in chatroom.agent_participants(room)
                        if p["role"] == "reviewer")
        reset = time.time() + 5 * 86400
        snap = _snapshot([_window("five_hour", 20)],
                         [_window("five_hour", 25), _window("seven_day", 25, resets_at=reset)])

        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            review = _FakeHandler()._start_review(
                room["id"], reviewer["identity"],
                {"id": "msg-4", "from": "claude", "text": "Please review."})

        saved = chatroom.get_room(room["id"], public=False)
        self.assertIsNotNone(review)
        self.assertEqual(chatroom.participant(saved, reviewer["identity"])["agent"], "codex")
        self.assertEqual(len(saved["reviewAllocations"]), 1)

    def test_resumed_task_keeps_its_existing_kind(self):
        preference = [{"agent": "claude", "model": "opus", "role": "engineer"}]
        room = self.room(preference, launched=True)
        # It ran: its seat has a conversation to resume (#248 starts one
        # without fresh).
        chatroom.agent_participants(room)[0]["sessionId"] = "sess-claude"
        room["allocation"] = {"preferred": preference, "chosen": preference,
                              "reason": "Earlier choice.", "changed": False,
                              "at": 1, "usage": {}}
        chatroom.update_room(room)
        handler = _FakeHandler()
        with mock.patch.object(dashboard.usage, "snapshot",
                               side_effect=AssertionError("resume read usage")):
            handler._start_or_resume_room(room)

        self.assertEqual(handler.resumed[0][1:], ("claude", "opus"))
        self.assertEqual(chatroom.agent_participants(room)[0]["agent"], "claude")

    def test_old_draft_without_preference_behaves_as_before(self):
        room = self.room(None, launched=False)
        handler = _FakeHandler()
        with mock.patch.object(dashboard.usage, "snapshot",
                               side_effect=AssertionError("legacy room read usage")):
            handler._start_room(room)

        saved = chatroom.get_room(room["id"], public=False)
        self.assertEqual([p["agent"] for p in chatroom.agent_participants(saved)],
                         ["claude", "codex"])
        self.assertNotIn("allocation", saved)

    def test_start_tool_result_names_chosen_agents_and_reason(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
            {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
        ])
        caller_created = chatroom.create_room(
            "caller", [{"identity": "claude", "agent": "claude", "role": "planner"}])
        caller = chatroom.get_room(caller_created["id"], public=False)
        ctx = {"room": caller, "identity": "claude",
               "part": chatroom.participant(caller, "claude"), "projectId": ""}
        snap = _snapshot([_window("five_hour", 82)], [_window("five_hour", 10)])
        with mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            result = ensemble_tools._start_task(ctx, {"taskId": room["id"]}, _FakeHandler())

        self.assertEqual([(a["agent"], a["role"]) for a in result["chosenAgents"]],
                         [("codex", "engineer"), ("codex", "reviewer")])
        self.assertIn("Owner switched to Codex: Claude 5-hour window at 82%.", result["note"])

    def test_start_tool_reports_unavailable_kind_cleanly(self):
        room = self.room([
            {"agent": "claude", "model": "opus", "role": "engineer"},
        ])
        caller_created = chatroom.create_room(
            "caller", [{"identity": "claude", "agent": "claude", "role": "planner"}])
        caller = chatroom.get_room(caller_created["id"], public=False)
        ctx = {"room": caller, "identity": "claude",
               "part": chatroom.participant(caller, "claude"), "projectId": ""}
        with mock.patch.object(dashboard.agents, "get_agent", return_value=None):
            with self.assertRaisesRegex(ensemble_tools.ToolError,
                                        "agent_unavailable:claude"):
                ensemble_tools._start_task(ctx, {"taskId": room["id"]}, _FakeHandler())

    def test_new_task_persists_preference_and_alternative(self):
        task_dir = Path(self.temp.name) / "task"
        agent_list = [{"agent": "claude", "model": "opus", "role": "engineer",
                       "alt": {"agent": "codex", "model": "gpt-owner"}}]
        workspace = {"mode": "empty", "taskDir": str(task_dir)}
        with mock.patch.object(dashboard, "setup_session_workspace",
                               return_value=(True, str(task_dir), workspace, "")):
            ok, room, error = dashboard.create_task(
                "new task", "Do the work.", "", agent_list, "empty")

        self.assertTrue(ok, error)
        self.assertEqual(room["agentPreference"], agent_list)
        task_json = (task_dir / "task.json").read_text(encoding="utf-8")
        self.assertIn('"agentPreference"', task_json)

    def test_create_task_start_result_names_chosen_agents_and_reason(self):
        caller_created = chatroom.create_room(
            "caller", [{"identity": "claude", "agent": "claude", "role": "planner"}])
        caller = chatroom.get_room(caller_created["id"], public=False)
        ctx = {"room": caller, "identity": "claude",
               "part": chatroom.participant(caller, "claude"), "projectId": ""}
        task_dir = Path(self.temp.name) / "started-task"
        workspace = {"mode": "empty", "taskDir": str(task_dir)}
        args = {
            "title": "start now", "spec": "Do the work.", "workspace": "empty",
            "start": True,
            "agents": [
                {"agent": "claude", "model": "opus", "role": "engineer"},
                {"agent": "codex", "model": "gpt-review", "role": "reviewer"},
            ],
        }
        snap = _snapshot([_window("five_hour", 80)], [_window("five_hour", 10)])
        with mock.patch.object(dashboard, "setup_session_workspace",
                               return_value=(True, str(task_dir), workspace, "")), \
                mock.patch.object(dashboard.usage, "snapshot", return_value=snap):
            result = ensemble_tools._create_task(ctx, args, _FakeHandler())

        self.assertEqual([(a["agent"], a["role"]) for a in result["agents"]],
                         [("codex", "engineer"), ("codex", "reviewer")])
        self.assertIn("Owner switched to Codex: Claude 5-hour window at 80%.", result["note"])


if __name__ == "__main__":
    unittest.main()

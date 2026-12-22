"""#445 (GitHub issue 78): an agent kind switched off in Settings › Coding
agents is never started by the hub, its usage is not read, and the last kind
on cannot be switched off. Every case runs both ways (Codex off, Claude off)."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import agent_switch
import chatroom
import dashboard
import icon_gen
import po_usage
import rotation
import usage

OTHER = {"claude": "codex", "codex": "claude"}
NAME = {"claude": "Claude", "codex": "Codex"}


def _window(kind, percent):
    return {"kind": kind, "percent": percent, "trusted": True, "rolledOver": False,
            "resetUnknown": False, "windowMinutes": 10080, "ageSeconds": 1}


def _snap(claude=10, codex=10):
    return {"warnPercent": 80, "alarmPercent": 95, "checkedAt": 1.0, "sources": [
        {"source": "claude", "state": "ok", "windows": [_window("seven_day", claude)]},
        {"source": "codex", "state": "ok", "windows": [_window("seven_day", codex)]},
    ]}


class _FakeAgent:
    def __init__(self, kind):
        self.key = kind
        self.display_name = kind.title()

    def installed(self):
        return True


class _Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.old_rooms = chatroom.ROOMS_DIR
        chatroom.ROOMS_DIR = Path(self.temp.name) / "rooms"
        self.addCleanup(setattr, chatroom, "ROOMS_DIR", self.old_rooms)
        for p in (mock.patch.object(dashboard, "SETTINGS_FILE", Path(self.temp.name) / "settings.json"),
                  mock.patch.object(dashboard.agents, "get_agent",
                                    side_effect=lambda k: _FakeAgent(k) if k in OTHER else None),
                  mock.patch.object(dashboard, "_agent_installed", side_effect=lambda k, wait=True: k in OTHER),
                  mock.patch.object(usage, "wake")):
            p.start()
            self.addCleanup(p.stop)

    def off(self, kind):
        dashboard.save_settings({"agentsOff": [kind] if kind else []})
        self.assertEqual(agent_switch.off_kinds(), [kind] if kind else [])

    def room(self, members, **fields):
        created = chatroom.create_room("switch test", members)
        room = chatroom.get_room(created["id"], public=False)
        room.update({"mode": "collab" if len(members) > 1 else "solo", "launched": True,
                     "spec": "Do the work.", "cwd": self.temp.name, **fields})
        chatroom.update_room(room)
        return chatroom.get_room(room["id"], public=False)

    def notices(self, rid):
        return [m for m in chatroom.get_room(rid, public=False)["messages"]
                if m.get("noticeKind") == "agentOff"]


class SettingTests(_Base):
    def test_last_kind_on_is_refused_and_not_saved(self):
        for kind in OTHER:
            with self.subTest(kind=kind):
                self.off(kind)
                why = agent_switch.refusal(["claude", "codex"])
                self.assertTrue(why)
                dashboard.save_settings({"agentsOff": ["claude", "codex"]})
                self.assertEqual(agent_switch.off_kinds(), [kind])
        self.assertEqual(agent_switch.clean(["claude", "codex"]), [])
        self.assertEqual(agent_switch.clean(["gpt", "codex"]), ["codex"])

    def test_only_installed_kind_cannot_go_off(self):
        only_claude = lambda k: k == "claude"
        self.assertEqual(agent_switch.refusal(["claude"], installed_fn=only_claude),
                         "Claude Code is the only agent installed, so it stays on.")
        self.assertEqual(agent_switch.refusal(["codex"], installed_fn=only_claude), "")

    def test_prefer_follows_the_kind_left_and_comes_back(self):
        dashboard.save_settings({"preferAgent": "codex"})
        self.off("codex")
        self.assertEqual(dashboard.hub_preference(), "claude")
        self.assertEqual(dashboard.load_settings()["preferAgent"], "codex")
        self.off("")
        self.assertEqual(dashboard.hub_preference(), "codex")
        self.off("claude")
        self.assertEqual(dashboard.hub_preference(), "codex")

    def test_a_change_is_dated_and_wakes_the_usage_read(self):
        self.off("codex")
        first = dashboard.load_settings()["agentsOffAt"]
        self.assertGreater(first, 0)
        usage.wake.assert_called_once()
        dashboard.save_settings({"agentsOff": ["codex"], "agentsOffAt": 1})
        self.assertEqual(dashboard.load_settings()["agentsOffAt"], first)
        usage.wake.assert_called_once()

    def test_decorate_marks_on_and_the_locked_one(self):
        check = {"agents": [{"key": "claude", "installed": True},
                            {"key": "codex", "installed": True}]}
        self.off("codex")
        out = agent_switch.decorate(check)
        claude, codex = out["agents"]
        self.assertEqual((claude["on"], codex["on"]), (True, False))
        self.assertIn("only agent on", claude["lockedWhy"])
        self.assertNotIn("lockedWhy", codex)
        self.off("")
        self.assertFalse(any("lockedWhy" in a for a in agent_switch.decorate(check)["agents"]))


class AllocationTests(_Base):
    """With one kind off, no allocation path returns it."""

    def test_first_launch_never_returns_the_off_kind(self):
        for kind in OTHER:
            left = OTHER[kind]
            with self.subTest(off=kind):
                self.off(kind)
                preferred = [{"agent": kind, "model": "m-off", "role": "engineer",
                              "alt": {"agent": left, "model": "m-left"}},
                             {"agent": left, "model": "", "role": "reviewer"}]
                for snap in (_snap(), _snap(99, 99), {}):
                    for keep in (False, True):
                        chosen, alloc = dashboard.choose_first_launch_allocation(
                            preferred, snap, keep_agents=keep)
                        self.assertEqual({s["agent"] for s in chosen}, {left}, alloc["reason"])
                        # Its kind's default model, not the alt's (#445 spec).
                        self.assertEqual(chosen[0]["model"], "")

    def test_seat_rule_never_returns_the_off_kind(self):
        for kind in OTHER:
            left = OTHER[kind]
            with self.subTest(off=kind):
                self.off(kind)
                for snap in (_snap(), _snap(99, 10), _snap(10, 99), {}):
                    for keep in (False, True):
                        d = dashboard.choose_agent_kind_for_seat(
                            kind, snap, current_kind=kind, keep_agents=keep, blocked={})
                        self.assertEqual(d["chosenKind"], left, d["decision"])

    def test_owner_handover_moves_off_the_off_kind(self):
        for kind in OTHER:
            left = OTHER[kind]
            with self.subTest(off=kind):
                self.off(kind)
                room = self.room([{"identity": "eng", "agent": kind, "model": "",
                                   "role": "engineer"}])
                part = chatroom.agent_participants(room)[0]
                for snap in (_snap(), {}):
                    c = rotation.choose_owner_kind(room, part, snapshot=snap)
                    self.assertEqual(c["agent"], left, c["reason"])
                    self.assertIn("the only agent on in Settings", c["reason"])

    def test_review_never_starts_the_off_kind_and_says_so_once(self):
        for kind in OTHER:
            left = OTHER[kind]
            with self.subTest(off=kind):
                self.off(kind)
                room = self.room([{"identity": "eng", "agent": left, "model": "", "role": "engineer"},
                                  {"identity": "rev", "agent": kind, "model": "", "role": "reviewer"}],
                                 agentPreference=[{"agent": left, "model": "", "role": "engineer"},
                                                  {"agent": kind, "model": "", "role": "reviewer"}])
                with mock.patch.object(usage, "snapshot", return_value=_snap()):
                    for _ in range(2):
                        room, part, alloc = dashboard.apply_review_allocation(room, "rev")
                        self.assertEqual(part["agent"], left, alloc["reason"])
                notes = self.notices(room["id"])
                self.assertEqual(len(notes), 1)
                self.assertIn(f"{NAME[kind]} is off in Settings, so this seat runs on {NAME[left]}",
                              notes[0]["text"])

    def _first_start(self, room, allocate=True):
        """The whole first start (_start_room_now) with a fake PTY launcher
        that runs the launch guard; returns the (kind, model) launched."""
        launched = []

        def launch(room_full, part, task, collab=True, prompt=None, cwd=None):
            dashboard._move_off_seat(room_full, part)
            launched.append((part["agent"], part.get("model", "")))
            return {"ptyId": "pty-1", "sessionId": "sid-1", "cwd": self.temp.name}

        h = dashboard.Handler.__new__(dashboard.Handler)
        h._launch_room_agent_pty = launch
        patches = [mock.patch.object(dashboard, "reopen_done"),
                   mock.patch.object(dashboard, "_patch_task_json"),
                   mock.patch.object(usage, "snapshot", return_value=_snap())]
        if not allocate:    # only the launch guard moves it
            patches.append(mock.patch.object(dashboard, "apply_first_launch_allocation"))
        for pt in patches:
            pt.start()
        try:
            h._start_room_now(room)
        finally:
            for pt in patches:
                pt.stop()
        return launched

    def test_a_first_start_moves_the_seat_and_keeps_the_notice(self):
        """The whole first start (_start_room_now), whose last room write must
        keep the notice posted meanwhile (review 1)."""
        for kind in OTHER:
            left = OTHER[kind]
            for allocate in (True, False):
                with self.subTest(off=kind, allocate=allocate):
                    self.off(kind)
                    room = self.room([{"identity": "eng", "agent": kind, "model": "m-off",
                                       "role": "engineer"}],
                                     launched=False,
                                     agentPreference=[{"agent": kind, "model": "m-off",
                                                       "role": "engineer",
                                                       "alt": {"agent": left, "model": "m-left"}}])
                    launched = self._first_start(room, allocate)
                    self.assertEqual(launched, [(left, "")])
                    saved = chatroom.get_room(room["id"], public=False)
                    self.assertTrue(saved["launched"])
                    seat = chatroom.agent_participants(saved)[0]
                    self.assertEqual((seat["agent"], seat["model"]), (left, ""))
                    self.assertEqual(len(self.notices(room["id"])), 1)
                    self.assertTrue(seat.get("offNoticed"))

    def test_a_failed_notice_is_tried_again(self):
        self.off("codex")
        room = self.room([{"identity": "eng", "agent": "codex", "role": "engineer"}])
        with mock.patch.object(chatroom, "post_notice", side_effect=OSError("disk")):
            self.assertFalse(agent_switch.note_moved(room["id"], "eng", "codex", "claude"))
        self.assertFalse(chatroom.participant(chatroom.get_room(room["id"], public=False),
                                              "eng").get("offNoticed"))
        self.assertTrue(agent_switch.note_moved(room["id"], "eng", "codex", "claude"))
        self.assertFalse(agent_switch.note_moved(room["id"], "eng", "codex", "claude"))
        self.assertEqual(len(self.notices(room["id"])), 1)

    def test_a_notice_that_failed_at_the_first_start_is_said_at_the_next(self):
        """Review 2: the seat already names the kind left after a failed post,
        so the next start says the line from the seat's pending mark."""
        for kind in OTHER:
            left = OTHER[kind]
            for allocate in (True, False):
                with self.subTest(off=kind, allocate=allocate):
                    self.off(kind)
                    room = self.room([{"identity": "eng", "agent": kind, "role": "engineer"}],
                                     launched=False,
                                     agentPreference=[{"agent": kind, "role": "engineer"}])
                    with mock.patch.object(chatroom, "post_notice", side_effect=OSError("disk")):
                        self.assertEqual(self._first_start(room, allocate), [(left, "")])
                    saved = chatroom.get_room(room["id"], public=False)
                    seat = chatroom.agent_participants(saved)[0]
                    self.assertEqual(seat["agent"], left)
                    self.assertEqual(seat.get(agent_switch.PENDING),
                                     {"from": kind, "to": left})
                    self.assertFalse(seat.get("offNoticed"))
                    self.assertEqual(self.notices(room["id"]), [])
                    # The next fresh start of that seat: the launch guard says it.
                    dashboard._move_off_seat(saved, seat)
                    self.assertEqual(seat["agent"], left)
                    chatroom.update_room(saved)           # the held copy keeps the line
                    saved = chatroom.get_room(room["id"], public=False)
                    seat = chatroom.agent_participants(saved)[0]
                    self.assertNotIn(agent_switch.PENDING, seat)
                    self.assertTrue(seat.get("offNoticed"))
                    self.assertEqual(len(self.notices(room["id"])), 1)
                    dashboard._move_off_seat(saved, seat)  # said once
                    self.assertEqual(len(self.notices(room["id"])), 1)

    def test_a_posted_notice_whose_mark_was_not_saved_is_not_said_again(self):
        """Review 3: the line is posted, then the seat's mark fails to save.
        The first start still writes its room, and no start says it twice."""
        real_patch = chatroom.patch_participant
        for kind in OTHER:
            left = OTHER[kind]
            for allocate in (True, False):
                with self.subTest(off=kind, allocate=allocate):
                    self.off(kind)
                    room = self.room([{"identity": "eng", "agent": kind, "role": "engineer"}],
                                     launched=False,
                                     agentPreference=[{"agent": kind, "role": "engineer"}])
                    failed = []

                    def patch(room_id, identity, fields, *a, **kw):
                        if "offNoticed" in fields and not failed:
                            failed.append(1)
                            raise OSError("disk")
                        return real_patch(room_id, identity, fields, *a, **kw)

                    with mock.patch.object(chatroom, "patch_participant", side_effect=patch):
                        self.assertEqual(self._first_start(room, allocate), [(left, "")])
                    self.assertEqual(failed, [1])
                    saved = chatroom.get_room(room["id"], public=False)
                    self.assertTrue(saved["launched"])
                    self.assertEqual(len(self.notices(room["id"])), 1)
                    seat = chatroom.agent_participants(saved)[0]
                    self.assertNotIn(agent_switch.PENDING, seat)
                    dashboard._move_off_seat(saved, seat)  # the next start
                    self.assertEqual(len(self.notices(room["id"])), 1)

    def test_a_line_already_in_the_chat_is_not_posted_again(self):
        """No held copy writes the mark back (the rotation path): the line in
        the chat is enough, and a later switch-off says it again."""
        self.off("codex")
        room = self.room([{"identity": "eng", "agent": "codex", "role": "engineer"}])
        real_patch = chatroom.patch_participant

        def patch(room_id, identity, fields, *a, **kw):
            if "offNoticed" in fields:
                raise OSError("disk")
            return real_patch(room_id, identity, fields, *a, **kw)

        with mock.patch.object(chatroom, "patch_participant", side_effect=patch):
            self.assertTrue(agent_switch.note_moved(room["id"], "eng", "codex", "claude"))
        self.assertFalse(agent_switch.note_moved(room["id"], "eng", "codex", "claude"))
        self.assertTrue(chatroom.participant(chatroom.get_room(room["id"], public=False),
                                             "eng").get("offNoticed"))
        self.assertEqual(len(self.notices(room["id"])), 1)
        self.off(None)
        self.off("codex")                                # a new switch-off
        self.assertTrue(agent_switch.note_moved(room["id"], "eng", "codex", "claude"))
        self.assertEqual(len(self.notices(room["id"])), 2)

    def test_a_pending_notice_is_dropped_once_its_kind_is_on_again(self):
        self.off("codex")
        room = self.room([{"identity": "eng", "agent": "codex", "role": "engineer"}])
        part = chatroom.agent_participants(room)[0]
        with mock.patch.object(chatroom, "post_notice", side_effect=OSError("disk")):
            dashboard._move_off_seat(room, part)
        self.assertIn(agent_switch.PENDING, part)
        self.off(None)
        dashboard._move_off_seat(room, part)
        self.assertNotIn(agent_switch.PENDING, part)
        saved = chatroom.participant(chatroom.get_room(room["id"], public=False), "eng")
        self.assertNotIn(agent_switch.PENDING, saved)
        self.assertEqual(self.notices(room["id"]), [])

    def test_po_switch_and_failover_refuse_the_off_kind(self):
        for kind in OTHER:
            with self.subTest(off=kind):
                self.off(kind)
                self.assertFalse(rotation._installed(kind))
                self.assertTrue(rotation._installed(OTHER[kind]))
                pacing_installed = [k for k in OTHER if dashboard.agent_switch.usable(k)]
                self.assertEqual(pacing_installed, [OTHER[kind]])

    def test_a_recorded_seat_starts_on_the_kind_left(self):
        for kind in OTHER:
            left = OTHER[kind]
            with self.subTest(off=kind):
                self.off(kind)
                room = self.room([{"identity": "eng", "agent": kind, "model": "m-off",
                                   "role": "engineer"}])
                part = chatroom.agent_participants(room)[0]
                part["sessionId"] = "old"
                dashboard._move_off_seat(room, part)
                self.assertEqual((part["agent"], part["model"]), (left, ""))
                saved = chatroom.participant(chatroom.get_room(room["id"], public=False), "eng")
                self.assertEqual(saved["agent"], left)
                self.assertEqual(saved["sessionKinds"], {"old": kind})
                self.assertEqual(len(self.notices(room["id"])), 1)
                on = dict(part)
                dashboard._move_off_seat(room, on)      # on its kind now: nothing changes
                self.assertEqual(on, part)

    def _resume(self, room):
        """The whole resume of a stopped task (_start_or_resume_room_now) with
        a fake PTY launcher; returns each launch as (kind, task, prompt)."""
        launched = []

        def launch(room_full, part, task, collab=True, prompt=None, cwd=None):
            dashboard._move_off_seat(room_full, part)
            launched.append((part["agent"], task, prompt))
            return {"ptyId": "pty-new", "sessionId": "sid-new", "cwd": self.temp.name}

        h = dashboard.Handler.__new__(dashboard.Handler)
        h._launch_room_agent_pty = launch
        h._deliver_after_resume = lambda *a, **k: None
        with mock.patch.object(dashboard.ptyrun, "create",
                                  side_effect=AssertionError("resumed the off kind")):
            h._start_or_resume_room_now(room)
        return launched

    def test_a_stopped_seat_of_the_off_kind_starts_fresh_on_the_other(self):
        """Fix 1 of the merge check: resuming a stopped task whose seat is an
        off kind never starts that kind again; it starts fresh on the other
        from its handover, with the one line in its chat."""
        for kind in OTHER:
            left = OTHER[kind]
            for solo in (True, False):
                with self.subTest(off=kind, solo=solo):
                    self.off(kind)
                    members = [{"identity": "eng", "agent": kind, "role": "engineer"}]
                    if not solo:
                        members.append({"identity": "rev", "agent": left, "role": "designer"})
                    room = self.room(members, messages=[{"from": "eng", "text": "hi"}])
                    for part in chatroom.agent_participants(room):
                        part.update({"sessionId": "old-" + part["identity"],
                                     "cwd": self.temp.name, "hubStarted": True})
                    chatroom.update_room(room)
                    room = chatroom.get_room(room["id"], public=False)
                    launched = self._resume(room) if solo else None
                    if not solo:
                        h_launched = []
                        orig = dashboard.Handler._resume_room_agent_pty

                        def resume(this, room_full, part, collab=True, seed="", human=False):
                            if part["identity"] == "rev":     # its kind is on: resumed as it is
                                h_launched.append(("resumed", part["agent"]))
                                return {"ptyId": "pty-rev", "cwd": self.temp.name,
                                        "sessionId": part["sessionId"], "prompted": False}
                            return orig(this, room_full, part, collab=collab, seed=seed,
                                        human=human)
                        with mock.patch.object(dashboard.Handler, "_resume_room_agent_pty", resume):
                            launched = self._resume(room)
                        self.assertEqual(h_launched, [("resumed", left)])
                    self.assertEqual(len(launched), 1)
                    got_kind, task, prompt = launched[0]
                    self.assertEqual(got_kind, left)
                    brief = prompt if solo else task
                    self.assertIn("[agent off]", brief)
                    self.assertIn(f"It ran on {NAME[kind]}, which is now switched off", brief)
                    self.assertIn("TASK-HANDOVER.md", brief)
                    self.assertIn("old-eng", brief)
                    seat = chatroom.participant(chatroom.get_room(room["id"], public=False), "eng")
                    self.assertEqual((seat["agent"], seat["sessionId"]), (left, "sid-new"))
                    self.assertEqual(seat["sessionKinds"], {"old-eng": kind})
                    self.assertTrue(seat.get("hubStarted"))
                    self.assertEqual(len(self.notices(room["id"])), 1)

    def test_a_stopped_po_of_the_off_kind_starts_fresh_on_the_other(self):
        self.off("codex")
        room = self.room([{"identity": "po", "agent": "codex", "role": "ProductOwner"}],
                         messages=[{"from": "po", "text": "hi"}])
        part = chatroom.agent_participants(room)[0]
        part.update({"sessionId": "old-po", "cwd": self.temp.name, "hubStarted": True})
        chatroom.update_room(room)
        room = chatroom.get_room(room["id"], public=False)
        proj = {"id": "p1", "name": "Proj", "poRoomId": room["id"], "dir": self.temp.name}
        with mock.patch.object(dashboard, "load_projects", return_value=[proj]):
            launched = self._resume(room)
        self.assertEqual(len(launched), 1)
        kind, _, prompt = launched[0]
        self.assertEqual(kind, "claude")
        self.assertTrue(prompt.startswith("[agent off]"), prompt[:80])
        self.assertIn("You are the product owner (PO) of the project 'Proj', taking over "
                      "in the same room from the previous PO session (Codex)", prompt)
        self.assertIn("Codex is now switched off in Settings", prompt)
        self.assertEqual(len(self.notices(room["id"])), 1)

    def test_a_stopped_seat_of_the_off_kind_without_a_handover_is_refused(self):
        """Driven by hand, or a conversation brought in from the history: no
        handover to start from, so refused in the words of session-resume."""
        self.off("codex")
        room = self.room([{"identity": "eng", "agent": "codex", "role": "engineer"}])
        part = chatroom.agent_participants(room)[0]
        part["sessionId"] = "old"
        h = dashboard.Handler.__new__(dashboard.Handler)
        h._launch_room_agent_pty = mock.Mock(side_effect=AssertionError("started"))
        with mock.patch.object(dashboard.ptyrun, "create",
                               side_effect=AssertionError("resumed the off kind")):
            with self.assertRaises(dashboard.AgentOffError) as cm:
                h._resume_room_agent_pty(room, part, collab=False, human=True)
            self.assertEqual(str(cm.exception), "Codex is off in Settings.")
            with mock.patch.object(dashboard, "_conversation_as_found", return_value=True), \
                    self.assertRaises(dashboard.AgentOffError):
                h._resume_room_agent_pty(room, part, collab=False)
        self.assertEqual(part["agent"], "codex")
        self.assertEqual(self.notices(room["id"]), [])

    def test_make_po_does_not_offer_the_off_kind(self):
        self.off("codex")
        v = dashboard.make_po_verdict({"kind": "session", "agents": ["codex"]})
        self.assertEqual((v["ok"], v["code"], v["agent"]), (False, "agent_off", "codex"))
        self.assertEqual(dashboard.make_po_words(v)["reason"], "Codex is off in Settings.")
        rid = self.room([{"identity": "eng", "agent": "claude", "role": "engineer"}])["id"]
        facts = dashboard.make_po_facts({"roomId": rid})
        self.assertEqual(facts["installed"], ("claude",))
        self.assertEqual(dashboard._PoFacts().installed, ("claude",))

    def test_po_rotation_starts_the_other_kind_while_its_kind_is_off(self):
        from test_rotation_kind import _FakeLauncher
        self.off("claude")
        launcher = _FakeLauncher()
        created = chatroom.create_room(
            "PO", [{"identity": "claude", "agent": "claude", "model": "opus",
                    "role": "ProductOwner"}])
        room = chatroom.get_room(created["id"], public=False)
        room.update(mode="solo", launched=True, spec="Be the PO.", cwd=self.temp.name)
        room["participants"][0].update(sessionId="old-sid", ptyId="old-pty")
        chatroom.update_room(room)
        project = {"id": "p1", "name": "P", "poRoomId": room["id"]}
        s = {"kind": "po", "name": "P", "project": project, "room": room,
             "part": chatroom.participant(room, "claude"), "why": "",
             "state": {"phase": "asked", "tokensAtAsk": 300_000, "handoverAtAsk": 0},
             "limit": 200_000, "setting": "poRotateTokens", "who": "the PO",
             "whose": "the PO's", "handoverName": rotation.HANDOVER_NAME,
             "handover": Path(self.temp.name) / rotation.HANDOVER_NAME,
             "ids": {"projectId": "p1"}}
        with mock.patch.object(dashboard, "hub_launcher", return_value=launcher), \
                mock.patch.object(dashboard.ptyrun, "kill"), \
                mock.patch.object(rotation, "_await_death"), \
                mock.patch.object(rotation, "_await_codex_session", return_value="codex-new"), \
                mock.patch.object(dashboard, "roadmap_path",
                                  return_value=Path(self.temp.name) / "ROADMAP.md"), \
                mock.patch.object(dashboard.usage, "snapshot", return_value={"checkedAt": 0}):
            out = rotation._rotate_marked(
                s, {"tokens": 300_000}, lambda r, quiet=False, **x: {"result": r, **x},
                True, True, (room["id"], "claude"), {"stopped": False})
        self.assertEqual([(l["agent"], l["model"]) for l in launcher.launched], [("codex", "")])
        part = chatroom.participant(chatroom.get_room(room["id"], public=False), "claude")
        self.assertEqual((part["agent"], part["model"]), ("codex", ""))
        self.assertEqual(part["sessionKinds"].get("old-sid"), "claude")
        rec = out["rotation"]
        self.assertEqual((rec["fromAgent"], rec["agent"], rec["offInSettings"]),
                         ("claude", "codex", True))
        self.assertEqual(len(self.notices(room["id"])), 1)


class UsageTests(_Base):
    def test_off_kind_is_not_read_nor_shown(self):
        for kind in OTHER:
            left = OTHER[kind]
            with self.subTest(off=kind):
                self.off(kind)
                with mock.patch.object(usage, "kind_on", agent_switch.is_on), \
                        mock.patch.object(usage, "read_claude",
                                          return_value={"source": "claude", "state": "ok", "windows": []}) as rc, \
                        mock.patch.object(usage, "read_codex",
                                          return_value={"source": "codex", "state": "ok", "windows": []}) as rx, \
                        mock.patch.object(usage.plan_weights, "detect",
                                          return_value={"claude": {}, "codex": {}}):
                    snap = usage.refresh()
                    (rx if kind == "codex" else rc).assert_not_called()
                    (rc if kind == "codex" else rx).assert_called_once()
                    self.assertEqual([s["source"] for s in snap["sources"]], [left])
                    self.assertEqual(list(snap["plans"]), [left])
                    line = po_usage.head(_snap(), now=2.0)
                    self.assertNotIn(NAME[kind] + " ", line)
                    self.assertIn(NAME[left] + " ", line)

    def test_helper_runs_skip_claude_while_off(self):
        self.off("claude")
        self.assertIsNone(dashboard._helper_claude_bin())
        with mock.patch.object(icon_gen.shutil, "which", return_value="/x/codex"):
            self.assertEqual(icon_gen.which_cli()["agent"], "codex")
        self.off("codex")
        with mock.patch.object(dashboard, "_claude_bin", return_value="/x/claude"):
            self.assertEqual(dashboard._helper_claude_bin(), "/x/claude")
            self.assertEqual(icon_gen.which_cli()["agent"], "claude")


class EndpointTests(_Base):
    def put(self, body):
        return self.send("PUT", "/api/settings", body)

    def send(self, method, path, body):
        raw = json.dumps(body).encode()
        h = dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version = path, method, "HTTP/1.1"
        h.requestline = f"{method} {path} HTTP/1.1"
        h.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/json",
                     "Host": "127.0.0.1:8798", "Sec-Fetch-Site": "same-origin",
                     "Cookie": f"ensemble_ui_8798={dashboard._UI_KEY}"}
        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        h.client_address = ("127.0.0.1", 50000)
        h.server = SimpleNamespace(server_address=("127.0.0.1", 8798))
        h.log_message = lambda *a: None
        h._page_refusal = lambda: ""
        getattr(h, "do_" + method)()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b" ", 2)[1]), json.loads(payload or b"{}")

    def test_the_last_kind_on_is_refused_with_why(self):
        for kind in OTHER:
            with self.subTest(off=kind):
                self.off(kind)
                status, body = self.put({"agentsOff": ["claude", "codex"]})
                self.assertEqual(status, 400)
                self.assertIn("stays on", body["message"])
                self.assertEqual(agent_switch.off_kinds(), [kind])
                status, _ = self.put({"agentsOff": []})
                self.assertEqual(status, 200)
                self.assertEqual(agent_switch.off_kinds(), [])

    def test_a_new_session_of_the_off_kind_is_refused(self):
        self.off("codex")
        with mock.patch.object(dashboard, "create_cs_session") as create:
            status, body = self.send("POST", "/api/new",
                                     {"description": "x", "agent": "codex"})
        self.assertEqual((status, body["error"]), (409, "agent_off"))
        self.assertEqual(body["message"], "Codex is off in Settings.")
        create.assert_not_called()

    def test_opening_a_session_of_the_off_kind_is_refused(self):
        for kind in OTHER:
            with self.subTest(off=kind):
                self.off(kind)
                with mock.patch.object(dashboard.BACKEND, "open_resume") as open_resume:
                    status, body = self.send("POST", "/api/open",
                                             {"sessionId": "s1", "cwd": self.temp.name,
                                              "agent": kind})
                self.assertEqual((status, body["error"]), (409, "agent_off"))
                open_resume.assert_not_called()

    def test_a_refused_resume_of_the_off_kind_is_a_409(self):
        self.off("codex")
        room = self.room([{"identity": "eng", "agent": "codex", "role": "engineer"}])
        with mock.patch.object(dashboard.Handler, "_resume_room",
                               side_effect=dashboard.AgentOffError("Codex is off in Settings.")):
            status, body = self.send("POST", "/api/room/resume", {"roomId": room["id"]})
        self.assertEqual(status, 409)
        self.assertEqual(body["message"], "Codex is off in Settings.")

if __name__ == "__main__":
    unittest.main()

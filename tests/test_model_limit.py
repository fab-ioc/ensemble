"""A task stopped by a model limit, and a silent owner (ED-159).

Measured on 2026-10-01 at 17:17: three trading owners (OP-159..161) and a
reviewer, seated with no model, ran Claude Code's default ``claude-fable-5-1``
and stopped on the CLI's line "You've reached your Fable limit. Run
/usage-credits to continue or switch models with /model." The transcript's
last entry was a synthetic assistant entry (``isApiErrorMessage``, stop_reason
"stop_sequence"), the stall check read it as mid-turn, attention matched no
rule, and every resume the next morning ended on the same line.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import agent_hooks
import attention
import chatroom
import dashboard
import ensemble_tools
import model_limit
import rotation
import stall
from test_ask_to_po import _Stall

FIXTURE = Path(__file__).parent / "fixtures" / "fable_limit_screen.txt"
LINE = "You've reached your Fable limit. Run /usage-credits to continue or switch models with /model."


def _limit_entry(ts="2026-10-01T15:17:48.678Z") -> dict:
    return {"type": "assistant", "isApiErrorMessage": True, "apiError": "model_requires_usage_credits",
            "error": "rate_limit", "timestamp": ts, "isSidechain": False,
            "message": {"role": "assistant", "model": "<synthetic>", "stop_reason": "stop_sequence",
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                        "content": [{"type": "text", "text": LINE}]}}


def _reply(text="Done.", model="claude-fable-5-1", ts="2026-10-01T15:10:00.000Z") -> dict:
    return {"type": "assistant", "timestamp": ts, "isSidechain": False,
            "message": {"role": "assistant", "model": model, "stop_reason": "end_turn",
                        "usage": {"input_tokens": 10, "output_tokens": 5},
                        "content": [{"type": "text", "text": text}]}}


def _user(text="carry on", ts="2026-10-01T15:17:47.000Z") -> dict:
    return {"type": "user", "timestamp": ts, "isSidechain": False,
            "message": {"role": "user", "content": text}}


class _State(unittest.TestCase):
    """A throwaway hub state folder, no Settings model, no Claude settings."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        model_limit._SEEN.clear()
        dashboard._SHOWN.clear()
        for p in (mock.patch.object(dashboard, "DASHBOARD_DIR", self.dir),
                  mock.patch.object(dashboard, "load_settings", return_value={}),
                  mock.patch.object(dashboard.agent_models, "claude_own", return_value={"model": ""})):
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def launched(model):
        """A hub terminal started with ``--model model`` ("" for none)."""
        return types.SimpleNamespace(meta={"launchModel": model})

    def transcript(self, *entries, name="t.jsonl") -> Path:
        p = self.dir / name
        p.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")
        model_limit._SEEN.clear()
        return p


class TheLine(_State):
    def test_the_screen_line_marks_blocked_naming_the_model(self):
        hit = attention.find_block(FIXTURE.read_text(encoding="utf-8"))
        self.assertIsNotNone(hit)
        why, cause, quote = hit
        self.assertEqual(cause, "model_limit")
        self.assertTrue(why.startswith("is blocked: model limit (Fable)"), why)
        self.assertIn("reached your Fable limit", quote)

    def test_a_quoted_line_does_not(self):
        screen = ("● The trading tasks stopped on: \"You've reached your Fable limit. Run "
                  "/usage-credits to continue\" and I am looking into it.\n\n❯ \n")
        self.assertIsNone(attention.find_block(screen))

    def test_the_transcript_entry_is_the_limit_and_only_while_it_is_last(self):
        hit = model_limit.from_transcript(self.transcript(_reply(), _user(), _limit_entry()))
        self.assertEqual((hit["model"], hit["family"]), ("Fable", "fable"))
        self.assertEqual(hit["at"], model_limit._ts("2026-10-01T15:17:48.678Z"))
        # Got past it: a reply after the line.
        self.assertIsNone(model_limit.from_transcript(self.transcript(
            _limit_entry(), _user(), _reply(ts="2026-10-02T08:00:00Z"))))
        # An agent saying the words is no limit: only the CLI's own error entry.
        self.assertIsNone(model_limit.from_transcript(self.transcript(_reply(text=LINE))))

    def test_the_entry_ends_the_turn_and_counts_no_tokens(self):
        tr = rotation.read_transcript(self.transcript(_reply(), _user(), _limit_entry()))
        self.assertTrue(tr["turnOver"])
        self.assertNotEqual(tr["tokens"], 0)

    def test_the_hook_stop_learns_the_limit_from_the_transcript(self):
        agent_hooks.reset()
        self.addCleanup(agent_hooks.reset)
        owner = lambda pid: ("room-x", "claude")
        agent_hooks.record({"room": "room-x", "identity": "claude", "ptyId": "p1",
                            "event": {"hook_event_name": "Stop", "session_id": "s1"}}, owner)
        tpath = self.transcript(_reply(), _user(), _limit_entry())
        with mock.patch.object(dashboard, "find_transcript", return_value=tpath), \
                mock.patch.object(dashboard.chatroom, "get_room", return_value=None), \
                mock.patch.object(dashboard.ptyrun, "get", return_value=self.launched("")):
            dashboard._hook_turn_ended("p1", "room-x", "claude", "s1")
        st = agent_hooks.state_for("p1")
        self.assertEqual((st["state"], st["limit"]["model"]), ("idle", "Fable"))
        self.assertTrue(st["lastEventAt"])
        self.assertTrue(model_limit.limited("claude-fable-5-1", now=st["limit"]["at"] + 60))
        self.assertEqual(model_limit.cli_default(), "Fable")     # the model its line names
        # The next prompt drops it.
        agent_hooks.record({"room": "room-x", "identity": "claude", "ptyId": "p1",
                            "event": {"hook_event_name": "UserPromptSubmit", "session_id": "s1"}}, owner)
        self.assertNotIn("limit", agent_hooks.state_for("p1"))


class LearningTheDefault(_State):
    def test_only_a_terminal_started_with_no_model_teaches_the_default(self):
        tpath = self.transcript(_reply(model="claude-opus-5-5"))
        for sess in (self.launched("opus"), None, types.SimpleNamespace(meta={})):
            with mock.patch.object(dashboard.ptyrun, "get", return_value=sess):
                dashboard.learn_cli_default({"ptyId": "p"}, tpath)
            self.assertEqual(model_limit.cli_default(), "")
        with mock.patch.object(dashboard.ptyrun, "get", return_value=self.launched("")):
            dashboard.learn_cli_default({"ptyId": "p"}, tpath)
        self.assertEqual(model_limit.cli_default(), "claude-opus-5-5")

    def test_a_hit_teaches_the_model_its_line_names(self):
        tpath = self.transcript(_reply(model="claude-opus-5-5"), _user(), _limit_entry())
        hit = model_limit.from_transcript(tpath)
        with mock.patch.object(dashboard.ptyrun, "get", return_value=self.launched("")):
            dashboard.learn_cli_default({"ptyId": "p"}, tpath, hit)
        self.assertEqual(model_limit.family(model_limit.cli_default()), "fable")


class NearMisses(_State):
    def test_other_limit_lines_are_no_model_limit(self):
        for line in ("You've reached your usage limit", "You've reached your weekly limit · resets 3pm"):
            screen = f"● Working\n\n  ⎿  {line}\n\n❯ \n"
            hit = attention.find_block(screen)
            self.assertNotEqual(hit and hit[1], "model_limit", line)
            self.assertIsNone(model_limit.parse_line(line), line)
            entry = {**_limit_entry(), "apiError": "rate_limit"}
            entry["message"] = {**entry["message"], "content": [{"type": "text", "text": line}]}
            got = model_limit.from_entry(entry)
            self.assertIsNone(got and model_limit.note(got, fallback_model="claude-fable-5-1"), line)
        self.assertEqual(model_limit.active(), {})

    def test_a_credits_line_without_a_model_names_the_one_that_ran(self):
        entry = {**_limit_entry()}
        entry["message"] = {**entry["message"], "content": [{"type": "text", "text":
                                                             "Run /usage-credits to continue."}]}
        hit = model_limit.from_entry(entry)
        self.assertTrue(hit["credits"])
        self.assertEqual(model_limit.note(hit, fallback_model="claude-opus-5-5")["family"], "opus")

    def test_reported_records_are_pruned_after_a_day(self):
        old = time.time() - model_limit.REPORTED_KEEP_S - 60
        model_limit.set_reported("room-a/claude", {"at": old, "toldAt": old})
        model_limit.set_reported("room-b/claude", {"at": time.time()})
        self.assertEqual(model_limit.reported("room-a/claude"), {})
        self.assertTrue(model_limit.reported("room-b/claude"))


class Allocation(_State):
    def setUp(self):
        super().setUp()
        model_limit.learn_default("claude-fable-5-1")

    def limit(self, model="Fable"):
        model_limit.note({"model": model, "family": model_limit.family(model), "line": LINE,
                          "resetAt": 0, "at": time.time() - 60})

    def test_a_seat_with_no_model_shows_its_resolved_model(self):
        self.assertEqual(dashboard.seat_model_display("claude", ""), "fable (default)")
        self.assertEqual(dashboard.seat_model_display("claude", "opus"), "opus")
        room = {"participants": [{"kind": "agent", "identity": "claude", "agent": "claude", "model": "",
                                  "role": "engineer"}]}
        with mock.patch.object(dashboard.chatroom, "is_on_mention", return_value=False):
            self.assertEqual(ensemble_tools._agents_view(room)[0]["model"], "fable (default)")
        view = ensemble_tools._allocation_view({"chosen": [{"agent": "claude", "model": ""}], "usage": {}})
        self.assertEqual(view["chosen"][0]["model"], "fable (default)")

    def test_allocation_skips_a_limited_model_and_names_it(self):
        self.limit()
        self.assertEqual(dashboard.hub_launch_model("claude", "")[0], "opus")
        with mock.patch.object(dashboard.agent_models, "launch_choice", return_value=("", "max")):
            self.assertEqual(dashboard.hub_launch_model("claude", ""), ("opus", ""))
        reason = dashboard._with_model_note("Preferred line-up kept.", [{"agent": "claude", "model": ""}])
        self.assertIn("Runs Opus: Fable (the default) hit its model limit", reason)
        self.assertEqual(dashboard.seat_model_display("claude", ""), "fable at its limit, next start opus")
        dashboard._SHOWN.clear()
        # Opus at its limit too: the next one along.
        self.limit("Opus")
        self.assertEqual(dashboard.hub_launch_model("claude", "")[0], "sonnet")

    def test_a_seat_naming_the_model_keeps_it_with_a_warning(self):
        self.limit()
        self.assertEqual(dashboard.hub_launch_model("claude", "fable")[0], "fable")
        self.assertIn("Warning: the seat names Fable", dashboard.model_note("claude", "fable"))

    def test_the_limit_clears_after_five_hours_or_at_its_reset(self):
        at = time.time()
        model_limit.note({"model": "Fable", "family": "fable", "line": LINE, "resetAt": 0, "at": at})
        self.assertTrue(model_limit.limited("fable", at + model_limit.CLEAR_AFTER_S - 1))
        self.assertIsNone(model_limit.limited("fable", at + model_limit.CLEAR_AFTER_S + 1))
        hit = model_limit.parse_line("You've reached your Opus limit · resets 3pm", at)
        self.assertEqual(time.localtime(hit["resetAt"])[3:5], (15, 0))


class ResumeEndingInTheLine(_Stall):
    """A resume (or a typed line) answered by the limit is reported to the PO
    once as blocked, never nudged as idle."""

    def setUp(self):
        super().setUp()
        model_limit._SEEN.clear()
        dashboard._SHOWN.clear()
        self.tpath = Path(dashboard.DASHBOARD_DIR) / "owner.jsonl"
        self.at = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 30))
        self.tpath.write_text("".join(json.dumps(e) + "\n" for e in
                                      (_reply(), _user(), _limit_entry(self.at))), encoding="utf-8")
        dashboard.rotation._transcript_of.return_value = (self.tpath, rotation.read_transcript)
        dashboard.rotation._transcript_of.side_effect = \
            lambda part: (self.tpath, rotation.read_transcript) if part.get("identity") == "claude" \
            else (None, lambda p: {"turnOver": True})

    def told(self):
        return [m for m in chatroom.get_room(self.po_rid, public=False)["messages"]
                if (m.get("meta") or m).get("limitTask") == self.rid
                or "model limit" in (m.get("text") or "")]

    def test_reported_once_as_blocked_and_not_nudged(self):
        t = time.time()
        did = stall.tick(t)[self.rid]
        self.assertIn("blocked: model limit (Fable)", did)
        self.assertEqual(len(self.told()), 1)
        self.assertIn(LINE, self.told()[0]["text"])
        self.assertNotIn(stall.NUDGE, self.typed)
        self.assertEqual(stall.tick(t + 60).get(self.rid, ""), "")
        self.assertEqual(len(self.told()), 1)
        self.assertTrue(model_limit.limited("fable"))
        it = self.item()
        self.assertEqual((it["state"], it["cause"], it["model"]), ("blocked", "model_limit", "Fable"))
        self.assertIn("blocked: model limit (Fable)", it["reason"])

    def test_an_idle_po_is_woken_once(self):
        po_room = chatroom.get_room(self.po_rid, public=False)
        chatroom.participant(po_room, "po")["ptyId"] = "pty-po"
        chatroom.update_room(po_room)
        po_sess = types.SimpleNamespace(alive=lambda: True, last_submit=lambda: 0.0,
                                        info=lambda: {"idleSeconds": 30.0})
        owner_pty = dashboard.rotation._pty.side_effect
        dashboard.rotation._pty.side_effect = \
            lambda part: po_sess if part.get("ptyId") == "pty-po" else owner_pty(part)
        typed_into = []
        dashboard._type_input.side_effect = lambda s, t: typed_into.append((s, t)) or True
        t = time.time()
        self.assertIn("PO woken", stall.tick(t)[self.rid])
        self.assertEqual(stall.tick(t + 60).get(self.rid, ""), "")
        to_po = [txt for s, txt in typed_into if s is po_sess]
        self.assertEqual(len(to_po), 1)
        self.assertTrue(to_po[0].startswith("[digest] ") and "model limit (Fable)" in to_po[0])

    def test_a_reviewer_mid_review_ends_its_review_as_failed(self):
        full = self.room()
        chatroom.participant(full, "claude-2")["review"] = {"n": 2, "startedAt": time.time() - 300}
        chatroom.update_room(full)
        dashboard.rotation._transcript_of.side_effect = \
            lambda part: (self.tpath, rotation.read_transcript) if part.get("identity") == "claude-2" \
            else (None, lambda p: {"turnOver": False})
        with mock.patch.object(dashboard, "finish_review") as fin:
            did = stall.tick()[self.rid]
        fin.assert_called_once_with(self.rid, "claude-2", "failed")
        self.assertIn("ended as failed", did)
        self.assertIn("ended as failed", self.told()[0]["text"])
        # Its terminal is gone (a reviewer ends): told as past, nobody woken.
        self.assertIn("was stopped by a model limit (Fable) at", self.told()[0]["text"])
        self.assertEqual(self.typed, [])

    def test_a_stale_hit_is_marked_without_a_word(self):
        for dead in ("pty", "cleared"):
            model_limit.set_reported(f"{self.rid}/claude", None)
            if dead == "pty":
                dashboard.rotation._pty.side_effect = lambda part: None
                t = time.time()
            else:
                dashboard.rotation._pty.side_effect = None
                t = time.time() + model_limit.CLEAR_AFTER_S + 60
            with mock.patch.object(dashboard, "finish_review") as fin:
                # (five hours on, the silent backstop may speak; the limit does not)
                self.assertNotIn("model limit", stall.tick(t).get(self.rid, ""), dead)
            fin.assert_not_called()
            self.assertEqual(self.told(), [], dead)
            self.assertNotIn(stall.NUDGE, self.typed)
            self.assertTrue(model_limit.reported(f"{self.rid}/claude").get("stale"), dead)

    def test_a_passed_reset_is_not_shown(self):
        part = {"identity": "claude", "agent": "claude"}
        hit = {"model": "Fable", "family": "fable", "line": LINE, "resetAt": time.time() - 60}
        self.assertEqual(attention._limit_block(part, hit)[3]["until"], 0.0)


class SilentOwner(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        for p in (mock.patch.object(dashboard.rotation, "_transcript_of",
                                    return_value=(None, lambda p: {"turnOver": True})),):
            p.start()
            self.addCleanup(p.stop)

    def room(self, **kw):
        return {"id": "room-s", "status": "active", "mode": "collab", "launched": True,
                "owners": ["claude"], "workflow": "inprogress", "po": "room-po", "cwd": "",
                "openToHuman": None, "lastMessage": {"from": "user", "ts": 0, "rang": []},
                "participants": [{"identity": "claude", "kind": "agent", "agent": "claude",
                                  "resumedAt": self.now - 7200},
                                 {"identity": "codex", "kind": "agent", "agent": "codex"}], **kw}

    def ev(self, quiet, **kw):
        return {"ptyId": "p", "alive": True, "tail": "", "idleSeconds": quiet, "lastSubmit": 0.0,
                "death": None, "scan": {"block": None, "busy": False, "prompt": False},
                "claudeStatus": "idle", "claudeStatusAt": 0.0, "hook": None,
                "lastOutput": self.now - quiet, "limit": None, **kw}

    def classify(self, room, ev):
        part = {"identity": "claude", "agent": "claude", "resumedAt": self.now - 7200}
        return attention._classify_agent(room, part, ev, 900, self.now)

    def test_the_threshold_is_thirty_minutes(self):
        self.assertEqual(stall.SILENT_S, 1800)

    def test_a_silent_owner_is_flagged(self):
        hit = self.classify(self.room(), self.ev(stall.SILENT_S + 60))
        self.assertEqual((hit[0], hit[2]["cause"]), ("stalled", "silent"))
        self.assertIn("produced nothing for 31 min", hit[1])
        self.assertIsNone(self.classify(self.room(), self.ev(stall.SILENT_S - 60)))

    def test_a_hook_event_or_a_commit_is_a_sign_of_life(self):
        q = stall.SILENT_S + 60
        self.assertIsNone(self.classify(self.room(), self.ev(q, hook={"lastEventAt": self.now - 5})))
        with mock.patch.object(stall, "commit_at", return_value=self.now - 5):
            self.assertIsNone(self.classify(self.room(), self.ev(q)))

    def test_a_suite_run_is_not(self):
        self.assertIsNone(self.classify(self.room(), self.ev(stall.SILENT_S + 60, claudeStatus="shell")))

    def test_waiting_on_a_reviewer_is_not(self):
        room = self.room()
        room["participants"][1]["review"] = {"startedAt": self.now - 3000}
        self.assertIsNone(self.classify(room, self.ev(stall.SILENT_S + 60)))
        handed = self.room(lastMessage={"from": "claude", "ts": self.now - 3000, "rang": ["codex"]})
        self.assertIsNone(self.classify(handed, self.ev(stall.SILENT_S + 60)))

    def test_waiting_on_the_po_done_or_paused_is_not(self):
        q = stall.SILENT_S + 60
        for room in (self.room(openToHuman={"kind": "question", "to": "po", "from": "claude"}),
                     self.room(workflow="done"), self.room(status="paused")):
            self.assertIsNone(self.classify(room, self.ev(q)))


class SilentOwnerTellsThePo(_Stall):
    def silent(self, **room):
        """The owner silent past SILENT_S since its resume; ``room`` fields
        are set on the room record."""
        self.sess.last_output = time.time() - stall.SILENT_S - 120
        self.idle = 5.0                     # not idle by the nudge's clock: only the backstop
        self.sess.info = lambda: {"idleSeconds": self.idle}
        full = self.room()
        chatroom.participant(full, "claude")["resumedAt"] = time.time() - stall.SILENT_S - 120
        full["messages"] = []
        full.update(room)
        chatroom.update_room(full)

    def silent_lines(self):
        return [m for m in chatroom.get_room(self.po_rid, public=False)["messages"]
                if "silent since" in (m.get("text") or "")]

    def tick(self, t=None):
        with mock.patch.object(dashboard.rotation, "_idle", return_value=False):
            return stall.tick(t or time.time()).get(self.rid, "")

    def test_the_po_is_told_once_per_silent_episode(self):
        self.silent()
        t = time.time()
        self.assertIn("PO told (silent)", self.tick(t))
        self.assertEqual(self.tick(t + 60), "")
        self.assertEqual(len(self.silent_lines()), 1)

    def test_an_owner_at_its_model_limit_is_not_silent_too(self):
        self.silent()
        with mock.patch.object(stall, "limit_hit", return_value={"model": "Fable", "at": time.time()}), \
                mock.patch.object(stall, "_look_limit", return_value=""):
            self.assertNotIn("silent", self.tick())
        self.assertEqual(self.silent_lines(), [])

    def test_silent_po_line_is_typed_without_holding_rotation_gate(self):
        self.silent()
        gate_free = []

        def type_po(_room, _line):
            def probe():
                acquired = dashboard.rotation.GATE.acquire(timeout=0.3)
                gate_free.append(acquired)
                if acquired:
                    dashboard.rotation.GATE.release()

            worker = threading.Thread(target=probe)
            worker.start()
            worker.join(1)
            return True

        with mock.patch.object(stall, "_type_po", side_effect=type_po):
            self.assertIn("woken", self.tick())
        self.assertEqual(gate_free, [True])

    def test_an_owner_that_owes_nothing_is_not_silent(self):
        # It spoke last (after its resume), to nobody: the ball is elsewhere.
        spoke = time.time() - stall.SILENT_S - 60
        self.silent(messages=[{"from": "claude", "text": "Done for now.", "ts": spoke, "rang": []}])
        self.assertNotIn("silent", self.tick())
        self.assertEqual(self.silent_lines(), [])
        # The attention item follows the same rule.
        room = {**self.room(), "owners": ["claude"],
                "lastMessage": {"from": "claude", "ts": spoke, "rang": []}}
        self.assertFalse(stall.silent_owner_owes(room, "claude"))
        room["lastMessage"] = {"from": "user", "ts": spoke, "rang": ["claude"]}
        self.assertTrue(stall.silent_owner_owes(room, "claude"))

    def test_a_seat_being_handed_over_is_left_alone(self):
        self.silent()
        for gate in ("is_rotating", "awaiting_handover"):
            with mock.patch.object(dashboard.rotation, gate, return_value=True):
                self.assertNotIn("silent", self.tick(), gate)
        self.assertEqual(self.silent_lines(), [])


if __name__ == "__main__":
    unittest.main()

import own_home  # noqa: F401  (first: this run gets its own home)
"""ED-524: a person's own past conversations stay in the list: a Codex
sub-agent's rollout never stands in for its parent's, and a task or PO working
in a folder hides only its own conversations there."""
import dataclasses
import json
import ntpath
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import agents.codex as codex
import dashboard
import filefacts
import loose_sessions as ls
from test_session_window import Bench, DAY, NOW

STAMP = "2026-09-01T00:00:00Z"
GUARD = "The following is the Codex agent history whose request action you are to judge"


def uid(n: int) -> str:
    return f"{n:08x}-0000-4000-8000-000000000000"


def meta(sid, cwd, **more):
    return {"type": "session_meta",
            "payload": {"id": sid, "session_id": sid, "cwd": cwd, "timestamp": STAMP, "source": "vscode", **more}}


def said(text):
    return {"type": "event_msg", "payload": {"type": "user_message", "message": text}}


class Case(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.b = Bench(Path(td.name))
        self.proj = "/home/u/code/shop"
        self.b.projects = [{"id": "p", "name": "Shop", "path": self.proj}]
        self.cx = codex.CodexAgent()
        env = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.b.codex_home)})
        env.start()
        self.addCleanup(env.stop)
        for c in (ls._ONE_SHOT, ls._UNTOLD, codex._FALLBACK_INDEX, dashboard._HOLDS):
            c.clear()

    def rollout(self, sid, *lines, age=1.0):
        d = self.b.codex_home / "sessions" / "2026" / "09" / "01"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"rollout-2026-09-01T00-00-00-{sid}.jsonl"
        p.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
        os.utime(p, (NOW - age * DAY,) * 2)
        return p

    def main(self, n, text, age=1.0, cwd=None, **more):
        return self.rollout(uid(n), meta(uid(n), cwd or self.proj, **more), said(text), age=age)

    def guardian(self, n, parent, age=0.1, cwd=None):
        """As VS Code's Codex writes it: its own id, its parent's session_id."""
        return self.rollout(uid(n), meta(uid(n), cwd or self.proj, session_id=uid(parent),
                                         source={"subagent": {"other": "guardian"}}), said(GUARD), age=age)

    def spawned(self, n, parent, age=0.1):
        """A forked one: the parent's own first line and history copied after its own."""
        return self.rollout(
            uid(n), meta(uid(n), self.proj, session_id=uid(parent), forked_from_id=uid(parent),
                         source={"subagent": {"thread_spawn": {"parent_thread_id": uid(parent)}}}),
            meta(uid(parent), self.proj), said("copied"), said("a job for the helper"), age=age)

    def six(self, cwd=None):
        for i in range(3):
            self.b.claude(f"cl-{i}", cwd or self.proj, age_days=1 + i, text=f"claude ask {i}")
            self.main(i + 1, f"codex ask {i}", age=1 + i, cwd=cwd)

    def load(self):
        rows = self.b.load(50, extra=[mock.patch.object(
            dashboard.chatroom, "gone_sessions", return_value=frozenset())])
        return {r["sessionId"]: r["first"] for r in rows if not r.get("roomId")}

    WANT = {**{f"cl-{i}": f"claude ask {i} 0" for i in range(3)},
            **{uid(i + 1): f"codex ask {i}" for i in range(3)}}

    def room(self, agent, sid, cwd=None, **fields):
        self.b.room("room-po", agent, cwd or self.proj, session_id=sid, **{"taskDir": "", **fields})
        self.b.rooms[-1]["cwd"] = cwd or self.proj


class SubAgents(Case):
    def test_six_conversations_make_six_rows(self):
        self.six()
        for i in range(3):
            self.guardian(10 + i, i + 1)
        self.spawned(20, 2)
        self.assertEqual(self.load(), self.WANT)

    def test_the_parent_keeps_its_own_facts(self):
        p = self.main(1, "mine", age=2)
        self.guardian(10, 1)
        [s] = self.cx.list_sessions()
        self.assertEqual((s.session_id, s.first, s.turns, s.transcript_path), (uid(1), "mine", 1, str(p)))
        self.assertAlmostEqual(s.updated_at, NOW - 2 * DAY, delta=2)

    def test_sub_agents_do_not_use_up_the_window(self):
        self.main(1, "mine", age=5)
        for i in range(6):
            self.guardian(10 + i, 1)
        self.assertEqual([s.session_id for s in self.cx.list_sessions(limit=1)], [uid(1)])
        self.assertEqual([s.session_id for s in self.cx.list_sessions(
            limit=1, dropped=lambda s: False, max_age=DAY)], [uid(1)])

    def test_a_persons_fork_is_a_conversation_of_its_own(self):
        self.main(1, "mine", age=2)
        self.rollout(uid(2), meta(uid(2), self.proj, forked_from_id=uid(1)), meta(uid(1), self.proj), said("mine"))
        self.assertEqual({s.session_id for s in self.cx.list_sessions()}, {uid(1), uid(2)})

    def test_lookups_find_the_main_conversation(self):
        p = self.main(1, "mine", age=2, source="cli")
        self.guardian(10, 1)
        self.spawned(11, 1)
        self.assertEqual(self.cx.rollouts_for_session(uid(1)), [p])
        self.assertEqual(self.cx.latest_session_id_for_cwd(self.proj), uid(1))
        self.assertEqual(self.cx.cwd_for_session(uid(1)), self.proj)
        self.assertEqual(self.cx.resume_argv(uid(1))[-1], uid(1))

    def test_a_gone_parent_is_not_its_sub_agents(self):
        self.guardian(10, 1)
        self.assertEqual(self.cx.rollouts_for_session(uid(1)), [])
        self.assertEqual(self.cx.latest_session_id_for_cwd(self.proj), "")

    def test_an_editors_conversation_is_no_seats(self):
        self.main(1, "mine", source="vscode")
        self.assertEqual(self.cx.latest_session_id_for_cwd(self.proj), "")

    def test_facts_an_earlier_version_kept_are_read_again(self):
        self.main(1, "mine", age=2)
        g = self.guardian(10, 1)
        old = dataclasses.asdict(codex._parse_rollout_uncached(g))
        old.pop("subagent")
        old["session_id"] = uid(1)
        with tempfile.TemporaryDirectory() as d:
            filefacts.use_file(Path(d) / "facts.json")
            try:
                st = g.stat()
                filefacts.put("rollout", g, (st.st_size, st.st_mtime_ns), old)
                codex._ROLLOUT_CACHE.clear()
                self.assertEqual([(s.session_id, s.first) for s in self.cx.list_sessions()], [(uid(1), "mine")])
                # Kept as this version reads it, so the next start reads no file.
                codex._ROLLOUT_CACHE.clear()
                with mock.patch.object(codex, "_parse_rollout_uncached", side_effect=AssertionError("read again")):
                    self.assertEqual([s.session_id for s in self.cx.list_sessions()], [uid(1)])
            finally:
                filefacts.flush()
                filefacts.use_file(None)

    def test_a_deep_search_hit_in_one_is_left_out(self):
        g, m = self.guardian(10, 1), self.main(1, "mine")
        with mock.patch.object(dashboard.chatroom, "gone_sessions", return_value=frozenset()), \
                mock.patch.object(dashboard.chatroom, "list_rooms", return_value=[]), \
                mock.patch.object(dashboard, "load_projects", return_value=[]), \
                mock.patch.object(ls, "TEMP_RULE", False):
            own = dashboard._find_hub_own()
            self.assertTrue(own({"sessionId": uid(10), "agent": "codex", "path": str(g), "cwd": self.proj}))
            self.assertFalse(own({"sessionId": uid(1), "agent": "codex", "path": str(m), "cwd": self.proj}))


class SharedFolder(Case):
    def left(self, *gone):
        return {k: v for k, v in self.WANT.items() if k not in gone}

    def test_making_one_the_po_keeps_the_other_five(self):
        for agent, sid in (("claude", "cl-1"), ("codex", uid(2))):
            with self.subTest(agent):
                self.b.rooms.clear()
                dashboard._HOLDS.clear()
                self.six()
                self.room(agent, sid)
                self.assertEqual(self.load(), self.left(sid))

    def test_a_folder_no_project_has_is_a_persons_too(self):
        self.b.projects = []
        self.six()
        self.room("claude", "cl-0")
        self.assertEqual(self.load(), self.left("cl-0"))

    def test_the_hubs_own_there_stay_hidden(self):
        self.six()
        self.room("claude", "cl-0")
        self.b.rooms[0]["participants"][0]["rotations"] = [{"fromSessionId": "cl-1", "at": 1}]
        self.b.claude("brief", self.proj, age_days=0.1, text="You are 'claude', the engineer")
        self.assertEqual(self.load(), self.left("cl-0", "cl-1"))

    def test_folders_the_hub_made_stay_the_tasks(self):
        task = "/home/u/tasks/fix"
        for fields in ({"taskDir": task}, {"workspace": {"mode": "worktree"}}):
            with self.subTest(fields):
                self.b.rooms.clear()
                dashboard._HOLDS.clear()
                self.b.claude("inside", task + "/repo", age_days=1)
                self.room("claude", "seat", cwd=task + "/repo", **fields)
                self.assertEqual(self.load(), {})

    def test_a_codex_seat_just_launched_makes_no_loose_row(self):
        self.six()
        start = codex._iso_to_epoch(STAMP)
        self.main(7, "do the thing", age=0.01, source="cli", timestamp="2026-09-02T00:00:00Z")
        self.main(8, "in the editor", age=0.01, timestamp="2026-09-02T00:00:00Z")
        self.room("codex", "", createdAt=start + 3600)
        mine = {**self.WANT, uid(8): "in the editor"}
        # A draft has launched nothing: every row is the person's.
        self.assertEqual(self.load(), {**mine, uid(7): "do the thing"})
        # Its terminal runs, on the room's record or not yet.
        for pty in ("pty-1", ""):
            dashboard._HOLDS.clear()
            self.b.rooms[0]["participants"][0]["ptyId"] = pty
            with self.terminals(self.term(start + 3600)):
                self.assertEqual(self.load(), mine)
        # Its id is known: hidden by it, whatever else starts there.
        dashboard._HOLDS.clear()
        self.b.rooms[0]["participants"][0]["sessionId"] = uid(7)
        self.main(9, "a later one", age=0.01, source="cli", timestamp="2026-09-03T00:00:00Z")
        self.assertEqual(self.load(), {**mine, uid(9): "a later one"})

    def term(self, created, **meta):
        return {"id": "pty-1", "alive": True, "created": created,
                "meta": {"room": "room-po", "identity": "codex", "agent": "codex", **meta}}

    def terminals(self, *infos, **more):
        return mock.patch.object(dashboard.ptyrun, "list_sessions", return_value=list(infos), **more)

    def seat(self, **fields):
        return {"kind": "agent", "agent": "codex", "identity": "codex", "cwd": self.proj, "sessionId": "", **fields}

    def later(self, n, text, day, **more):
        return self.main(n, text, age=0, timestamp=f"2026-09-{day:02}T00:00:00Z", **{"source": "cli", **more})

    def backfill(self, room, *infos):
        dashboard._CODEX_SID_TRIED.clear()
        with self.terminals(*infos), mock.patch.object(dashboard.chatroom, "change_room"), \
                mock.patch.object(dashboard.chatroom, "list_rooms", return_value=[]):
            dashboard._backfill_codex_session_ids(room)
        return room["participants"][0]["sessionId"]

    def test_a_stopped_codex_seat_without_an_id_hides_nothing(self):
        start = codex._iso_to_epoch(STAMP)
        self.later(7, "mine, after the stop", 5)
        self.room("codex", "", createdAt=start, stoppedAt=start + 60)
        part = self.b.rooms[0]["participants"][0]
        mine = {uid(7): "mine, after the stop"}
        for exit_rec in ({"ptyId": "pty-1", "endedAt": start + 60}, None):
            with self.subTest(exit_rec=exit_rec):
                dashboard._HOLDS.clear()
                part.update(ptyId="pty-1", lastExit=exit_rec)
                self.assertEqual(self.load(), mine)
        # Ended this minute: its id may still be found.
        dashboard._HOLDS.clear()
        part["lastExit"] = {"ptyId": "pty-1", "endedAt": time.time()}
        self.assertEqual(self.load(), {})

    def test_the_backfill_takes_none_started_after_the_seats_end(self):
        start = codex._iso_to_epoch(STAMP)
        self.later(7, "mine, after the stop", 5)
        room = {"id": "room-po", "createdAt": start, "participants": [
            self.seat(ptyId="pty-1", lastExit={"ptyId": "pty-1", "endedAt": start + 2 * DAY})]}
        self.assertEqual(self.backfill(room), "")
        self.later(8, "the seat's", 2)
        self.assertEqual(self.backfill(room), uid(8))

    def test_after_a_stop_nothing_later_is_the_seats(self):
        """Through the real Stop, which removes ``lastExit``."""
        cr = dashboard.chatroom
        day = lambda n: codex._iso_to_epoch(f"2026-09-{n:02}T00:00:00Z")  # noqa: E731
        for died_first in (False, True):
            with self.subTest(died_first=died_first), tempfile.TemporaryDirectory() as td, \
                    mock.patch.object(cr, "ROOMS_DIR", Path(td)), \
                    mock.patch.object(dashboard.ptyrun, "kill") as kill:
                rid = cr.create_room("Shop PO", [{"identity": "codex", "agent": "codex", "cwd": self.proj}])["id"]
                cr.patch_room(rid, createdAt=day(1))
                cr.patch_participant(rid, "codex", {"ptyId": "pty-1", "cwd": self.proj})
                if died_first:
                    cr.record_exit(rid, "codex", {"ptyId": "pty-1", "endedAt": day(3)})
                with mock.patch.object(cr, "time", mock.Mock(wraps=time, time=lambda: day(3))):
                    self.assertTrue(dashboard.stop_task(rid))
                kill.assert_called_once_with("pty-1")

                def seat():
                    room = cr.get_room(rid, public=False)
                    return room, room["participants"][0]

                def found():
                    room, part = seat()
                    guess = dashboard._codex_resume_guess(self.cx, room, part, self.proj)
                    dashboard._CODEX_SID_TRIED.clear()
                    dashboard._backfill_codex_session_ids(room)
                    return guess, part.get("sessionId") or ""
                self.assertNotIn("lastExit", seat()[1])
                mine = self.later(7, "mine, after the stop", 5)
                self.assertEqual(found(), ("", ""))
                # A second Stop does not move its end.
                dashboard.stop_task(rid)
                self.assertEqual(found(), ("", ""))
                # Started again: the end of the run before says nothing of this one.
                mine.unlink()
                cr.patch_participant(rid, "codex", {"ptyId": "pty-2"})
                own = self.later(8, "the seat's", 6)
                self.assertEqual(found(), (uid(8), uid(8)))
                own.unlink()

    def test_a_rotated_codex_seat_counts_from_its_launch(self):
        start = codex._iso_to_epoch(STAMP)
        for n, day in ((1, 3), (2, 4), (3, 5)):
            self.later(n, f"mine {n}", day)
        launched = start + 10 * DAY
        mine = {uid(n): f"mine {n}" for n in (1, 2, 3)}
        for name, fields in {
                "started": {"rotations": [{"n": 1, "at": launched + 30, "startedAt": launched}]},
                "older record": {"rotations": [{"n": 1, "at": launched + 30}]},
                "rotatedAt": {"rotatedAt": launched},
                "cleared": {"cleared": [{"at": launched}]},
                "terminal only": {}}.items():
            with self.subTest(name):
                self.b.rooms.clear()
                dashboard._HOLDS.clear()
                self.room("codex", "", createdAt=start)
                part = self.b.rooms[0]["participants"][0]
                part.update(ptyId="pty-1", **fields)
                running = self.term(launched)
                with self.terminals(running):
                    self.assertEqual(self.load(), mine)
                # The person goes on with one of theirs after the rotation.
                room = {"id": "room-po", "createdAt": start, "participants": [self.seat(ptyId="pty-1", **fields)]}
                self.assertEqual(self.backfill(room, running), "")
                own = self.later(9, "the seat's", 12)
                with self.terminals(running):
                    self.assertEqual(self.load(), mine)
                self.assertEqual(self.backfill(room, running), uid(9))
                own.unlink()

    def test_a_resumed_conversation_is_older_than_its_terminal(self):
        start = codex._iso_to_epoch(STAMP)
        self.later(9, "the seat's", 2)
        room = {"id": "room-po", "createdAt": start, "participants": [self.seat(ptyId="pty-1")]}
        self.assertEqual(self.backfill(room, self.term(start + 9 * DAY, resumeOf=uid(9))), uid(9))

    def test_a_resume_is_followed_to_an_editors_conversation(self):
        for command, source, want in (("resume", "vscode", 2), ("resume", "cli", 2), ("new", "vscode", 1),
                                      ("resume", {"subagent": {"other": "guardian"}}, 1)):
            with self.subTest(command=command, source=source):
                self.main(2, "the one picked", age=0, source=source)
                room = {"id": "room-po", "createdAt": 1, "participants": [self.seat(
                    sessionId=uid(1), pendingNew={"command": command, "at": NOW - 60, "sentAt": NOW - 60})]}
                self.assertEqual(self.backfill(room), uid(want))

    def test_the_list_comes_without_the_terminal_host(self):
        self.six()
        start = codex._iso_to_epoch(STAMP)
        self.later(7, "perhaps the seat's", 2)
        self.room("codex", "", createdAt=start + 3600)
        part = self.b.rooms[0]["participants"][0]
        part["ptyId"] = "pty-1"
        with self.terminals(side_effect=ConnectionError("gone")):
            self.assertEqual(self.load(), self.WANT)
            dashboard._HOLDS.clear()
            part["lastExit"] = {"ptyId": "pty-1", "endedAt": start + 3700}
            self.assertEqual(self.load(), {**self.WANT, uid(7): "perhaps the seat's"})

    def test_a_claude_seat_not_on_its_record_yet(self):
        self.six()
        self.room("claude", "")
        with mock.patch.object(dashboard.ptyrun, "list_sessions", return_value=[
                {"alive": True, "meta": {"room": "room-po", "agent": "claude", "sessionId": "cl-2"}}]):
            self.assertEqual(self.load(), self.left("cl-2"))

    # The note's first wording (2026), still in older rollouts.
    OLD_NOTE = ("\n\n---\nWhen you finish this task, or get blocked and need help, report it "
                "with the ensemble_report tool (kind completed | blocked | question) — it "
                "reaches the project's PO, who otherwise cannot see your reply.")

    def test_a_solo_task_no_one_opened_makes_no_row(self):
        start = codex._iso_to_epoch(STAMP)
        spec = "Make the basket total right.\n\n---\n" + "Details. " * 60
        self.assertIn(codex.HUB_BRIEF_WORDS, dashboard.SOLO_REPORT_NOTE)
        for name, note in (("now", dashboard.SOLO_REPORT_NOTE + "\n\nmore notes"), ("older", self.OLD_NOTE),
                           ("windows", self.OLD_NOTE.replace("\n", "\r\n"))):
            with self.subTest(name):
                self.b.rooms.clear()
                dashboard._HOLDS.clear()
                p = self.later(7, spec + note, 2)
                self.later(8, "mine", 2)
                self.room("codex", "", createdAt=start)
                self.b.rooms[0]["participants"][0].update(
                    ptyId="pty-1", lastExit={"ptyId": "pty-1", "endedAt": start + 2 * DAY})
                self.assertEqual(self.load(), {uid(8): "mine"})
                with mock.patch.object(dashboard.chatroom, "gone_sessions", return_value=frozenset()), \
                        mock.patch.object(dashboard.chatroom, "list_rooms", return_value=[]), \
                        mock.patch.object(dashboard, "load_projects", return_value=[]), \
                        mock.patch.object(ls, "TEMP_RULE", False):
                    own = dashboard._find_hub_own()
                    self.assertTrue(own({"sessionId": uid(7), "agent": "codex", "path": str(p), "cwd": self.proj}))
                p.unlink()

    def test_a_persons_words_about_the_tool_are_theirs(self):
        for i, text in enumerate(("Explain: report it " + codex.HUB_BRIEF_WORDS, "One\n\n---\nTwo, a rule in my text")):
            self.main(i + 1, text)
        self.assertEqual(set(self.load()), {uid(1), uid(2)})

    def test_a_draft_claims_no_conversation(self):
        """Opening a draft's chat, then deleting it, leaves the person's own."""
        start = codex._iso_to_epoch(STAMP)
        mine = self.later(7, "mine", 5)
        for cwd in (self.proj, ""):
            with self.subTest(cwd=cwd):
                room = {"id": "room-draft", "cwd": self.proj, "createdAt": start,
                        "participants": [self.seat(cwd=cwd, fresh=True)]}
                self.assertEqual(self.backfill(room), "")
                self.assertEqual(dashboard._codex_resume_guess(self.cx, room, room["participants"][0], self.proj), "")
        self.assertTrue(mine.exists())
        # Once it has run, what started in its run is found, also with its terminal off the record.
        for ran in ({"ptyId": "pty-1"}, {"specSeen": {"rev": "x"}}, {"hubStarted": True}):
            with self.subTest(ran=ran):
                room = {"id": "room-po", "createdAt": start, "participants": [self.seat(**ran)]}
                self.assertEqual(self.backfill(room), uid(7))

    def test_the_backfill_never_takes_the_persons_older_conversation(self):
        start = codex._iso_to_epoch(STAMP)
        self.main(1, "mine, gone on with", age=0, source="cli")
        room = {"id": "room-po", "createdAt": start + 3600, "participants": [
            self.seat(ptyId="pty-1")]}
        dashboard._CODEX_SID_TRIED.clear()
        with mock.patch.object(dashboard.chatroom, "change_room") as change:
            dashboard._backfill_codex_session_ids(room)
            change.assert_not_called()
            self.main(2, "the seat's", age=0, source="cli", timestamp="2026-09-02T00:00:00Z")
            dashboard._CODEX_SID_TRIED.clear()
            dashboard._backfill_codex_session_ids(room)
        self.assertEqual(room["participants"][0]["sessionId"], uid(2))


class WindowsPaths(Case):
    """``c:\\`` (VS Code) and ``C:\\`` (the hub) are one folder."""

    def test_folder_kinds_whatever_the_drive_letter(self):
        with mock.patch.object(dashboard.os, "path", ntpath):
            up, low = (dashboard._norm_folder(d + r":\Work\Shop") for d in "Cc")
            self.assertEqual(up, low)
            task = dashboard._norm_folder(r"c:\Tasks\Fix\repo")
            tdirs = frozenset({ls._key(r"C:\Tasks\Fix")})
            self.assertEqual(dashboard._hub_only_folders({up, task}, {up}, [r"c:\work\shop"], tdirs), {task})

    def test_a_lookup_by_folder(self):
        self.main(1, "mine", cwd="c:\\Work\\Shop", source="cli")
        self.guardian(10, 1, cwd="c:\\Work\\Shop")
        codex._META_CACHE.clear()
        with mock.patch.object(codex.os.path, "normcase", ntpath.normcase), \
                mock.patch.object(codex.os.path, "normpath", ntpath.normpath):
            self.assertEqual(self.cx.latest_session_id_for_cwd("C:\\Work\\Shop"), uid(1))
        codex._META_CACHE.clear()

    def test_six_rows_and_five_after_a_po(self):
        self.b.projects = [{"id": "p", "name": "Shop", "path": "C:\\Work\\Shop"}]
        self.six(cwd="c:\\Work\\Shop")
        self.guardian(10, 1, cwd="c:\\Work\\Shop")
        self.assertEqual(self.load(), self.WANT)
        self.room("codex", uid(2), cwd="C:\\Work\\Shop")
        dashboard._HOLDS.clear()
        with mock.patch.object(dashboard, "_norm_folder",
                               lambda p: ntpath.normcase(ntpath.normpath(p)) if p else ""):
            self.assertEqual(self.load(), {k: v for k, v in self.WANT.items() if k != uid(2)})


if __name__ == "__main__":
    unittest.main()

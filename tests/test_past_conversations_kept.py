import own_home  # noqa: F401  (first: this run gets its own home)
"""ED-524: a person's own past conversations stay in the list: a Codex
sub-agent's rollout never stands in for its parent's, and a task or PO working
in a folder hides only its own conversations there."""
import dataclasses
import json
import ntpath
import os
import tempfile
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
        dashboard._HOLDS.clear()
        self.b.rooms[0]["participants"][0]["ptyId"] = "pty-1"
        self.assertEqual(self.load(), mine)
        # Not on the room's record yet, but its terminal runs.
        dashboard._HOLDS.clear()
        del self.b.rooms[0]["participants"][0]["ptyId"]
        with mock.patch.object(dashboard.ptyrun, "list_sessions",
                               return_value=[{"alive": True, "meta": {"room": "room-po", "agent": "codex"}}]):
            self.assertEqual(self.load(), mine)
        # Its id is known: hidden by it, whatever else starts there.
        dashboard._HOLDS.clear()
        self.b.rooms[0]["participants"][0]["sessionId"] = uid(7)
        self.main(9, "a later one", age=0.01, source="cli", timestamp="2026-09-03T00:00:00Z")
        self.assertEqual(self.load(), {**mine, uid(9): "a later one"})

    def test_a_claude_seat_not_on_its_record_yet(self):
        self.six()
        self.room("claude", "")
        with mock.patch.object(dashboard.ptyrun, "list_sessions", return_value=[
                {"alive": True, "meta": {"room": "room-po", "agent": "claude", "sessionId": "cl-2"}}]):
            self.assertEqual(self.load(), self.left("cl-2"))

    def test_the_backfill_never_takes_the_persons_older_conversation(self):
        start = codex._iso_to_epoch(STAMP)
        self.main(1, "mine, gone on with", age=0, source="cli")
        room = {"id": "room-po", "createdAt": start + 3600, "participants": [
            {"kind": "agent", "agent": "codex", "identity": "codex", "cwd": self.proj, "sessionId": ""}]}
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

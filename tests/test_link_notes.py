"""#450 spec item 4: the safety net of the link check.

A room's mark is set when a turn first starts in it, so its first reply is
checked and nothing older is. At a turn's end the hub checks what every
agent of the room wrote since the mark (chat messages and, in a solo chat,
terminal replies), in chunks under the check's caps, and types each writer
once the links that open no file, eight at a time; the rest, and a line its
writer was not running to take, wait for the next pass. A link the page
fixes, a bare name, an older message, the person's message and a path
already told to that writer (by this net or in a tool's note) are not named.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dashboard  # noqa: E402
import link_notes  # noqa: E402
from test_links_open import HomeOutsideTheRoot  # noqa: E402


def gone_links(n: int) -> list[dict]:
    return [{"path": f"/a/{i}.md", "target": f"/a/{i}.md", "why": "w"} for i in range(n)]


class TheNotes(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="ens-link-notes-")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / link_notes.STATE_NAME

    def test_a_seeded_mark_is_kept(self):
        n = link_notes.Notes(self.path)
        self.assertIsNone(n.mark("r"))
        self.assertTrue(n.seed("r", 100.0))
        self.assertFalse(n.seed("r", 150.0))
        n.set_mark("r", 200.0)
        self.assertEqual(link_notes.Notes(self.path).mark("r"), 200.0)

    def test_a_path_is_told_once_per_writer_and_kept(self):
        n = link_notes.Notes(self.path)
        b = [{"path": "/a/x.md", "target": "/a/x.md"}, {"path": "/a/x.md", "target": "/a/x.md"},
             {"path": "/a/y.md", "target": "/a/y.md"}]
        self.assertEqual([x["path"] for x in n.new("r", "claude", b)], ["/a/x.md", "/a/y.md"])
        n.told("r", "claude", ["/a/x.md"])
        self.assertEqual([x["path"] for x in link_notes.Notes(self.path).new("r", "claude", b)], ["/a/y.md"])
        self.assertEqual(len(n.new("r", "codex", b)), 2)       # per writer
        self.assertEqual(len(n.new("other", "claude", b)), 2)  # per room

    def test_more_than_a_line_holds_waits_for_the_next_pass(self):
        n = link_notes.Notes(self.path)
        first = n.take("r", "claude", n.new("r", "claude", gone_links(9)))
        self.assertEqual(len(first), link_notes.MAX_IN_LINE)
        self.assertEqual(n.writers_pending("r"), ["claude"])
        self.assertEqual(n.new("r", "claude", gone_links(9)), [], "told or waiting: not found again")
        second = link_notes.Notes(self.path).take("r", "claude", [])
        self.assertEqual([x["path"] for x in second], ["/a/8.md"])

    def test_only_hard_broken_links_are_named(self):
        res = {"links": [{"status": "broken", "hard": True, "path": "/a"},
                         {"status": "broken", "hard": False, "path": "b.md"},
                         {"status": "fixed", "hard": True, "path": "/c"},
                         {"status": "unchecked", "hard": True, "path": "/d"}]}
        self.assertEqual([x["path"] for x in link_notes.broken_of(res)], ["/a"])

    def test_the_line_is_one_line_with_the_reason(self):
        s = link_notes.line([{"target": "/a/x.md", "why": "no file or folder at this path"}])
        self.assertTrue(s.startswith(link_notes.PREFIX))
        self.assertNotIn("\n", s)
        self.assertIn("`/a/x.md` (no file or folder at this path)", s)

    def test_the_hub_reads_the_line_as_hub_input(self):
        s = link_notes.line([{"target": "/a/x.md", "why": "w"}])
        self.assertEqual(dashboard._input_sender_info(s).get("kind"), "linkcheck")

    def test_a_damaged_state_reads_as_empty(self):
        self.path.write_text("{nope", encoding="utf-8")
        self.assertIsNone(link_notes.Notes(self.path).mark("r"))


class Sync:
    """threading.Thread that runs its target at start()."""
    def __init__(self, target=None, **k):
        self.target = target

    def start(self):
        self.target()


class TheNet(HomeOutsideTheRoot):
    def setUp(self):
        super().setUp()
        dashboard._LINK_NOTES = None
        self.addCleanup(setattr, dashboard, "_LINK_NOTES", None)
        self.told: list[tuple[str, str, list]] = []
        self.asked: list = []
        self.messages: list[dict] = []
        self.turns: list[dict] = []
        self.solo = False
        room = {"id": "r1", "messages": self.messages}
        owner = {"identity": "claude", "sessionId": "s1"}
        agents = [owner, {"identity": "codex", "sessionId": "s2"}]
        for p in (mock.patch.object(dashboard.chatroom, "get_room", lambda rid, public=True, **k: room),
                  mock.patch.object(dashboard.chatroom, "agent_participants", lambda r: list(agents)),
                  mock.patch.object(dashboard.rotation, "task_owners", lambda r: [owner]),
                  mock.patch.object(dashboard, "_solo_owner",
                                    lambda r, sid: owner if self.solo and sid == "s1" else None),
                  mock.patch.object(dashboard, "read_session_turns",
                                    lambda sid: list(self.turns) if sid == "s1" else []),
                  mock.patch.object(dashboard, "_file_ref_places",
                                    lambda room, cwd: ([str(self.home)], [str(self.home)])),
                  mock.patch.object(dashboard, "_link_notes_ask", lambda rids: self.asked.append(list(rids)))):
            p.start()
            self.addCleanup(p.stop)
        self.tell = mock.patch.object(dashboard, "_link_note_tell",
                                      lambda rid, who, items: self.told.append((rid, who, link_notes.line(items))))
        self.tell.start()
        self.addCleanup(self.tell.stop)
        self.gone = self.home / "Documents" / "never-written.md"

    def first_turn(self):
        dashboard._link_notes_seed(["r1"])

    def say(self, text: str, who: str = "claude"):
        self.messages.append({"from": who, "text": text, "ts": time.time()})

    def test_a_rooms_first_turn_is_checked(self):
        # no mark yet: the turn's start (the history's tick) seeds it, so the
        # first reply is checked at the turn's end (review 3, finding 1)
        self.messages.append({"from": "claude", "text": f"old [x]({self.home / 'Documents' / 'older.md'})",
                              "ts": time.time() - 3600})
        dashboard._HISTORY_BUSY.clear()
        self.addCleanup(dashboard._HISTORY_BUSY.clear)
        sessions = lambda idle: [{"alive": True, "idleSeconds": idle, "meta": {"room": "r1"}}]
        with mock.patch.object(dashboard, "_name_notes_tick", lambda ended: None), \
                mock.patch.object(dashboard, "load_projects", lambda: []):
            with mock.patch.object(dashboard.ptyrun, "list_sessions", lambda: sessions(0.5)):
                dashboard._history_turn_ends()
            self.say(f"Here: [x]({self.gone})")
            with mock.patch.object(dashboard.ptyrun, "list_sessions", lambda: sessions(12)):
                dashboard._history_turn_ends()
        self.assertEqual(self.asked[-1], ["r1"])
        dashboard._link_notes_room("r1")
        [(rid, who, line)] = self.told
        self.assertIn(str(self.gone), line)
        self.assertNotIn("older.md", line, "nothing before the turn is checked")

    def test_a_broken_link_is_told_once(self):
        self.first_turn()
        self.say(f"Here: [x]({self.gone})")
        dashboard._link_notes_room("r1")
        [(rid, who, line)] = self.told
        self.assertEqual((rid, who), ("r1", "claude"))
        self.assertIn(str(self.gone), line)
        self.assertIn("no file or folder at this path", line)
        self.say(f"Again: [x]({self.gone})")
        dashboard._link_notes_room("r1")
        self.assertEqual(len(self.told), 1)

    def test_a_link_that_opens_or_is_fixed_is_not_told(self):
        self.first_turn()
        moved = self.home / "Documents" / "old" / "TT-2-note.md"
        self.say(f"[n]({self.doc}) and [m]({moved}) and plain-name.docx")
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])

    def test_older_messages_and_the_persons_are_not_checked(self):
        self.first_turn()
        self.messages.append({"from": "claude", "text": f"[x]({self.gone})", "ts": 1.0})
        self.say(f"[x]({self.gone})", who="user")
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])

    def test_every_agent_is_told_its_own_once(self):
        # not only the owner (review 3, finding 2)
        self.first_turn()
        self.say(f"Verdict: [x]({self.gone})", who="codex")
        dashboard._link_notes_room("r1")
        self.assertEqual([(r, w) for r, w, _ in self.told], [("r1", "codex")])
        self.say(f"[x]({self.gone})", who="claude")
        self.say(f"[x]({self.gone}) again", who="codex")
        dashboard._link_notes_room("r1")
        self.assertEqual([w for _, w, _ in self.told], ["codex", "claude"])

    def test_a_solo_chats_terminal_reply_is_checked(self):
        self.first_turn()
        self.solo = True
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        self.turns += [{"role": "user", "text": f"[x]({self.gone})", "timestamp": now},
                       {"role": "assistant", "text": f"Done: [x]({self.gone})", "timestamp": now}]
        dashboard._link_notes_room("r1")
        self.assertEqual(len(self.told), 1)
        self.assertEqual(self.told[0][1], "claude")
        self.assertIn(str(self.gone), self.told[0][2])

    def test_a_tool_note_counts_as_told(self):
        self.first_turn()
        out = dashboard.link_check_content("chat_send", {"message": f"[x]({self.gone})"}, "r1", identity="claude")
        self.assertIn(str(self.gone), out[0]["text"])
        self.say(f"[x]({self.gone})")
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])

    def test_many_links_are_all_told_in_later_passes(self):
        # 70 links (more than one check reads) in one message: none is lost
        # (review 3, finding 3)
        self.first_turn()
        gone = [self.home / "Documents" / f"never-{i}.md" for i in range(70)]
        self.say("\n".join(f"- [n{i}]({g})" for i, g in enumerate(gone)))
        for _ in range(10):
            dashboard._link_notes_room("r1")
        said = "".join(line for _, _, line in self.told)
        self.assertEqual([g for g in gone if str(g) + "`" not in said], [])
        self.assertTrue(all(line.count("`") <= 2 * link_notes.MAX_IN_LINE for _, _, line in self.told))

    def test_a_long_text_is_read_to_its_end(self):
        self.first_turn()
        self.say("x" * 30000 + f"\n[x]({self.gone})")
        dashboard._link_notes_room("r1")
        self.assertEqual(len(self.told), 1)

    def test_the_mark_stops_before_what_was_not_checked(self):
        self.first_turn()
        self.say(f"[x]({self.gone})")
        later = self.home / "Documents" / "never-later.md"
        self.say(f"[y]({later})")
        with mock.patch.object(dashboard, "_LINK_NOTES_CHECKS", 1):
            dashboard._link_notes_room("r1")
            self.assertEqual(self.told, [], "the note goes out when the reading is done")
            self.assertEqual(self.asked, [["r1"]], "the rest is queued for the next pass")
            dashboard._link_notes_room("r1")
        [(_, _, line)] = self.told
        self.assertIn(str(later), line)
        self.assertIn(str(self.gone), line)

    def test_texts_of_the_same_time_never_loop(self):
        # PO merge check 1: a pass that would stop inside a group of texts of
        # the same time moved the mark below the group and queued itself forever
        self.first_turn()
        t = time.time()
        later = self.home / "Documents" / "never-later.md"
        self.messages.append({"from": "claude", "text": f"[x]({self.gone})", "ts": t})
        self.messages.append({"from": "claude", "text": f"[y]({later})", "ts": t})
        since = dashboard._link_notes().mark("r1")
        with mock.patch.object(dashboard, "_LINK_NOTES_CHECKS", 1):
            for _ in range(5):
                self.asked.clear()
                dashboard._link_notes_room("r1")
                if not self.asked:
                    break
        self.assertEqual(self.asked, [], "the passes end")
        self.assertGreaterEqual(dashboard._link_notes().mark("r1"), t)
        self.assertGreater(dashboard._link_notes().mark("r1"), since)
        said = "".join(line for _, _, line in self.told)
        self.assertIn(str(self.gone), said)
        self.assertIn(str(later), said)

    def test_one_note_at_a_time_per_writer(self):
        # PO merge check 2: back-to-back passes started a note thread each
        import threading
        self.first_turn()
        self.tell.stop()
        calls, go = [], threading.Event()

        def tell(rid, line, wait_s=900, *, typed_only=False, identity=""):
            calls.append(line)
            go.wait(5)
            return True
        later = self.home / "Documents" / "never-later.md"
        with mock.patch.object(dashboard, "_checkpoint_tell", tell):
            self.say(f"[x]({self.gone})")
            dashboard._link_notes_room("r1")
            time.sleep(0.2)
            self.say(f"[y]({later})")
            dashboard._link_notes_room("r1")
            time.sleep(0.2)
            self.assertEqual(len(calls), 1, "no second note while the first is on its way")
            go.set()
            for _ in range(50):
                if not dashboard._LINK_NOTES_TELLING:
                    break
                time.sleep(0.05)
            dashboard._link_notes_room("r1")
            time.sleep(0.2)
        self.tell.start()
        self.assertEqual(len(calls), 2)
        self.assertIn(str(later), calls[1])
        self.assertNotIn(str(self.gone), calls[1])

    def test_a_message_with_a_bad_time_is_skipped_not_the_room(self):
        # PO merge check 4
        self.first_turn()
        self.messages.append({"from": "claude", "text": "[z](/nowhere/z.md)", "ts": "not a time"})
        self.say(f"[x]({self.gone})")
        dashboard._link_notes_room("r1")
        [(_, _, line)] = self.told
        self.assertIn(str(self.gone), line)

    def test_a_writer_that_left_loses_its_waiting_links(self):
        self.first_turn()
        dashboard._link_notes().hold("r1", "gone-agent", [{"path": str(self.gone), "target": str(self.gone)}])
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])
        self.assertEqual(dashboard._link_notes().writers_pending("r1"), [])

    def test_one_notes_for_every_thread(self):
        # PO merge check 3: made lazily by several threads at once
        import threading
        dashboard._LINK_NOTES = None
        real = link_notes.Notes

        class Slow(real):
            def __init__(self, *a, **k):
                time.sleep(0.05)
                super().__init__(*a, **k)
        got = []
        with mock.patch.object(dashboard.link_notes, "Notes", Slow):
            ts = [threading.Thread(target=lambda: got.append(dashboard._link_notes())) for _ in range(8)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(len({id(x) for x in got}), 1)

    def test_a_writer_not_running_is_told_at_a_later_pass(self):
        self.first_turn()
        self.tell.stop()
        typed = []
        running = {"codex": False}

        def tell(rid, line, wait_s=900, *, typed_only=False, identity=""):
            if running.get(identity):
                typed.append((identity, line))
                return True
            return False
        with mock.patch.object(dashboard, "_checkpoint_tell", tell), \
                mock.patch.object(dashboard.threading, "Thread", Sync):
            self.say(f"[x]({self.gone})", who="codex")
            dashboard._link_notes_room("r1")
            self.assertEqual(typed, [])
            running["codex"] = True
            dashboard._link_notes_room("r1")
        self.tell.start()
        self.assertEqual(len(typed), 1)
        self.assertEqual(typed[0][0], "codex")
        self.assertIn(str(self.gone), typed[0][1])


if __name__ == "__main__":
    unittest.main()

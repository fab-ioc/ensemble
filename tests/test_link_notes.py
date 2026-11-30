"""#450 spec item 4: the safety net of the link check.

At a turn's end the hub checks what the room's owner wrote since the room's
mark (its chat messages and, in a solo chat, its terminal replies) and types
it once the links that open no file. A link the page fixes, a bare name, an
older message, another agent's message and a path already told (by this net
or in a tool's note) are not named.
"""
from __future__ import annotations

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


class TheNotes(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory(prefix="ens-link-notes-")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / link_notes.STATE_NAME

    def test_a_room_seen_first_gets_a_mark_and_nothing_older(self):
        n = link_notes.Notes(self.path)
        self.assertIsNone(n.take_mark("r", 100.0))
        self.assertEqual(n.take_mark("r", 200.0), 100.0)
        self.assertEqual(link_notes.Notes(self.path).take_mark("r", 300.0), 200.0)

    def test_a_path_is_told_once_and_kept(self):
        n = link_notes.Notes(self.path)
        b = [{"path": "/a/x.md", "target": "/a/x.md"}, {"path": "/a/x.md", "target": "/a/x.md"},
             {"path": "/a/y.md", "target": "/a/y.md"}]
        self.assertEqual([x["path"] for x in n.new("r", b)], ["/a/x.md", "/a/y.md"])
        n.told("r", ["/a/x.md"])
        self.assertEqual([x["path"] for x in link_notes.Notes(self.path).new("r", b)], ["/a/y.md"])
        self.assertEqual(len(n.new("other", b)), 2)       # per room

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
        self.assertIsNone(link_notes.Notes(self.path).take_mark("r"))


class TheNet(HomeOutsideTheRoot):
    def setUp(self):
        super().setUp()
        dashboard._LINK_NOTES = None
        self.addCleanup(setattr, dashboard, "_LINK_NOTES", None)
        self.told: list[tuple[str, str]] = []
        self.messages: list[dict] = []
        self.turns: list[dict] = []
        self.solo = False
        room = {"id": "r1", "messages": self.messages}
        owner = {"identity": "claude", "sessionId": "s1"}
        for p in (mock.patch.object(dashboard.chatroom, "get_room", lambda rid, public=True, **k: room),
                  mock.patch.object(dashboard.rotation, "task_owners", lambda r: [owner]),
                  mock.patch.object(dashboard, "_solo_owner", lambda r, sid: owner if self.solo else None),
                  mock.patch.object(dashboard, "read_session_turns", lambda sid: list(self.turns)),
                  mock.patch.object(dashboard, "_file_ref_places",
                                    lambda room, cwd: ([str(self.home)], [str(self.home)])),
                  mock.patch.object(dashboard, "_link_note_tell", lambda rid, line: self.told.append((rid, line)))):
            p.start()
            self.addCleanup(p.stop)
        dashboard._link_notes_room("r1")          # the first look: a mark
        self.gone = self.home / "Documents" / "never-written.md"

    def say(self, text: str, who: str = "claude"):
        self.messages.append({"from": who, "text": text, "ts": time.time()})

    def test_a_broken_link_is_told_once(self):
        self.say(f"Here: [x]({self.gone})")
        dashboard._link_notes_room("r1")
        [(rid, line)] = self.told
        self.assertEqual(rid, "r1")
        self.assertIn(str(self.gone), line)
        self.assertIn("no file or folder at this path", line)
        self.say(f"Again: [x]({self.gone})")
        dashboard._link_notes_room("r1")
        self.assertEqual(len(self.told), 1)

    def test_a_link_that_opens_or_is_fixed_is_not_told(self):
        moved = self.home / "Documents" / "old" / "TT-2-note.md"
        self.say(f"[n]({self.doc}) and [m]({moved}) and plain-name.docx")
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])

    def test_older_messages_and_other_agents_are_not_checked(self):
        self.messages.append({"from": "claude", "text": f"[x]({self.gone})", "ts": 1.0})
        self.say(f"[x]({self.gone})", who="codex")
        self.say(f"[x]({self.gone})", who="user")
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])

    def test_a_solo_chats_terminal_reply_is_checked(self):
        self.solo = True
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        self.turns += [{"role": "user", "text": f"[x]({self.gone})", "timestamp": now},
                       {"role": "assistant", "text": f"Done: [x]({self.gone})", "timestamp": now}]
        dashboard._link_notes_room("r1")
        self.assertEqual(len(self.told), 1)
        self.assertIn(str(self.gone), self.told[0][1])

    def test_a_tool_note_counts_as_told(self):
        out = dashboard.link_check_content("chat_send", {"message": f"[x]({self.gone})"}, "r1")
        self.assertIn(str(self.gone), out[0]["text"])
        self.say(f"[x]({self.gone})")
        dashboard._link_notes_room("r1")
        self.assertEqual(self.told, [])


if __name__ == "__main__":
    unittest.main()

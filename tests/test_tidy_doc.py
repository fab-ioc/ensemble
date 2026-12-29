"""An agent gets the documentation that Tidy up made (#539) in parts and
changes single lines of it; an ordinary roadmap is read and written as ever."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import ensemble_tools  # noqa: E402
import rotation  # noqa: E402
import test_tidy_hub  # noqa: E402
import tidy_doc  # noqa: E402
import tidy_read  # noqa: E402

DOC = f"""# Motors

{tidy_read._INTRO}

**New here?** Read from the top down to “Open questions” (about 100 tokens).

**Contents:** What it is · The plan now · Open questions · Decisions in force · How things work today

**Subjects:** Inbox · Speed

## What it is

- Motors for bikes. (#1)

## The plan now

- Build the second motor. (#2)

## Open questions

- Which battery? (#3)

## Decisions in force

### Inbox

- One list for all. *Why:* less to look at. (P1)
- The same words.

### Speed

- At most one second. (P2)
- The same words.

## How things work today

### Inbox

- The list opens on the left. (#4)
- It is read from the ledger. (#5)

## Sources

- [a.md](Documents/a.md)
"""
PLAIN = "# Motors roadmap\n\n## Next\n\n- Build it.\n"


class Text(unittest.TestCase):
    def test_only_a_documentation_is_one(self):
        self.assertTrue(tidy_doc.is_doc(DOC))
        self.assertTrue(tidy_doc.is_doc(DOC.replace(tidy_read._INTRO, "My own words.")))
        for t in ("", PLAIN, "# X\n\n## Decisions in force\n\n### Inbox\n\n- a\n"):
            self.assertFalse(tidy_doc.is_doc(t))

    def test_the_general_part_and_the_subjects(self):
        o = tidy_doc.overview(DOC)
        self.assertTrue(o["text"].rstrip().endswith("- Which battery? (#3)"))
        self.assertEqual([s["subject"] for s in o["subjects"]], ["Inbox", "Speed", "Sources"])
        self.assertTrue(all(s["tokens"] > 0 for s in o["subjects"]))
        self.assertEqual(o["tokens"], tidy_read.tokens(DOC))

    def test_a_subject_has_its_decisions_and_how_it_works(self):
        name, text = tidy_doc.subject(DOC, " inbox ")
        self.assertEqual(name, "Inbox")
        for words in ("## Decisions in force", "One list for all.", "## How things work today", "opens on the left"):
            self.assertIn(words, text)
        self.assertNotIn("At most one second", text)
        self.assertEqual(tidy_doc.subject(DOC, "Nothing"), ("", ""))

    def test_what_somebody_added_below_is_a_subject_too(self):
        o = tidy_doc.overview(DOC + "\n## My notes\n\nKeep the red one.\n")
        self.assertIn("My notes", [s["subject"] for s in o["subjects"]])
        self.assertNotIn("Keep the red one", o["text"])

    def change(self, *changes):
        text, why = tidy_doc.change(DOC, list(changes))
        self.assertEqual(why, "")
        return text

    def test_a_line_is_changed_taken_out_and_added(self):
        old = "- At most one second. (P2)"
        self.assertEqual(self.change({"old": old, "new": "At most two seconds. (P9)"}), DOC.replace(old, "- At most two seconds. (P9)"))
        self.assertEqual(self.change({"old": old, "new": ""}), DOC.replace(old + "\n", ""))
        self.assertEqual(self.change({"part": "Open questions", "new": "Which colour?"}),
                         DOC.replace("- Which battery? (#3)\n", "- Which battery? (#3)\n- Which colour?\n"))
        got = self.change({"part": "Decisions in force", "subject": "inbox", "new": "Newest first. (P9)"})
        self.assertEqual(got, DOC.replace("- The same words.\n\n### Speed", "- The same words.\n- Newest first. (P9)\n\n### Speed"))
        got = self.change({"part": "How things work today", "subject": "Speed", "new": "It is measured. (#9)"})
        self.assertIn("### Speed\n\n- It is measured. (#9)", got.split("## How things work today")[1])
        got = self.change({"part": "Working here", "new": "Test it."})
        self.assertLess(got.index("## Working here"), got.index("## Open questions"))

    def test_a_line_that_stands_twice_needs_its_place(self):
        text, why = tidy_doc.change(DOC, [{"old": "- The same words.", "new": "Other."}])
        self.assertEqual(text, "")
        self.assertIn("2 lines read like", why)
        got = self.change({"old": "- The same words.", "part": "Decisions in force", "subject": "Speed", "new": "Other."})
        self.assertIn("(P2)\n- Other.", got)
        self.assertEqual(got.count("- The same words."), 1)

    def test_what_is_refused(self):
        for c, words in (({"old": "- Not there.", "new": "x"}, "no line reads exactly"),
                         ({"part": "Open questions", "new": "two\nlines"}, "one line"),
                         ({"part": "Open questions", "new": "## A heading"}, "not a heading"),
                         ({"part": "Open questions", "new": " "}, "nothing in `new`"),
                         ({"part": "Elsewhere", "new": "x"}, "`part` is one of"),
                         ({"part": "Decisions in force", "subject": "Nothing", "new": "x"}, "is one of: Inbox, Speed"),
                         ({"old": "- Which battery? (#3)"}, "give `new`"), ("x", "give `new`")):
            with self.subTest(c=c):
                text, why = tidy_doc.change(DOC, [{"part": "Open questions", "new": "Good."}, c])
                self.assertEqual(text, "")
                self.assertIn("change 2", why)
                self.assertIn(words, why)

    def test_the_lines_that_are_gone_are_counted(self):
        self.assertEqual(tidy_doc.dropped(DOC, DOC)[0], 0)
        gone, of = tidy_doc.dropped(DOC, tidy_doc.overview(DOC)["text"])
        self.assertEqual((gone, of), (6, 9))


class Tools(test_tidy_hub._Hub):
    def setUp(self):
        super().setUp()
        self.po = self.team_room()
        room = chatroom.get_room(self.po, public=False)
        room.update(projectId=self.pid, participants=room["participants"][:1])
        chatroom.update_room(room)
        dashboard._set_project_meta(self.pid, "poRoomId", self.po)
        self.file = self.home / "ROADMAP.md"
        self.file.write_text(DOC, encoding="utf-8")

    def tool(self, what, bad=False, **args):
        text, was_bad = ensemble_tools.call(f"ensemble_{what}_roadmap", args, self.po, "claude", None)
        self.assertEqual(bool(was_bad), bad, text)
        return text if bad else json.loads(text)

    def test_the_documentation_is_never_given_whole(self):
        got = self.tool("get")
        self.assertTrue(got["documentation"])
        self.assertIn("Which battery?", got["text"])
        self.assertNotIn("One list for all", json.dumps(got))
        self.assertEqual([s["subject"] for s in got["subjects"]], ["Inbox", "Speed", "Sources"])
        self.assertEqual(got["path"], str(self.file))
        self.assertTrue(got["version"])
        one = self.tool("get", subject="Inbox")
        self.assertIn("One list for all", one["text"])
        self.assertNotIn("At most one second", one["text"])
        self.assertIn("Inbox, Speed", self.tool("get", bad=True, subject="Nothing"))

    def test_an_ordinary_roadmap_is_given_whole(self):
        self.file.write_text(PLAIN, encoding="utf-8")
        got = self.tool("get")
        self.assertEqual(got["text"], PLAIN)
        self.assertNotIn("subjects", got)
        self.assertEqual(self.tool("get", subject="Inbox")["text"], PLAIN)
        self.tool("update", text="# Short\n\n- New.\n", baseVersion=got["version"])       # as short as they like
        self.assertIn("is an ordinary one", self.tool("update", bad=True, changes=[{"old": "- New.", "new": "x"}]))
        conflict = self.tool("update", bad=True, text="# Mine\n", baseVersion=got["version"])
        self.assertIn("- New.", conflict)                                                 # the newer text, to merge into

    def test_single_lines_are_changed_without_the_document(self):
        got = self.tool("update", changes=[{"old": "- Which battery? (#3)", "new": ""},
                                           {"part": "Decisions in force", "subject": "Speed", "new": "The small battery. (P9)"}])
        self.assertEqual(got["changed"], 2)
        now = self.file.read_text(encoding="utf-8")
        self.assertNotIn("Which battery?", now)
        self.assertIn("- The small battery. (P9)", now)
        self.assertEqual(got["version"], self.tool("get")["version"])
        self.assertIn("nothing was written", self.tool("update", bad=True, changes=[{"part": "Open questions", "new": "Good."}, {"old": "- No.", "new": "x"}]))
        self.assertEqual(self.file.read_text(encoding="utf-8"), now)

    def test_a_change_waits_for_who_saves_at_the_same_time(self):
        real, turns = dashboard.write_roadmap, []

        def write(proj, text, base):
            if not turns:                                   # the person saves in between
                turns.append(1)
                self.file.write_text(DOC.replace("Motors for bikes.", "Motors for boats."), encoding="utf-8")
            return real(proj, text, base)
        with mock.patch.object(dashboard, "write_roadmap", write):
            self.tool("update", changes=[{"part": "Open questions", "new": "Which colour?"}])
        now = self.file.read_text(encoding="utf-8")
        self.assertIn("Motors for boats.", now)
        self.assertIn("- Which colour?", now)

    def test_a_text_that_drops_most_of_it_is_refused(self):
        v = self.tool("get")["version"]
        why = self.tool("update", bad=True, text=self.tool("get")["text"], baseVersion=v)
        self.assertIn("6 of the 9 lines", why)
        self.assertIn("`changes`", why)
        self.assertEqual(self.file.read_text(encoding="utf-8"), DOC)
        self.tool("update", text=DOC.replace("- Which battery? (#3)\n", ""), baseVersion=v)       # one line less is a change

    def test_the_conflict_answer_has_no_text(self):
        why = self.tool("update", bad=True, text=DOC, baseVersion="old")
        self.assertIn("conflict", why)
        self.assertNotIn("One list for all", why)
        self.assertIn("`changes`", why)

    def test_a_fresh_po_is_not_told_to_read_the_whole_file(self):
        def prompt():
            return rotation.first_prompt(self.project, {"id": self.po, "spec": ""}, "sid-old", 152_000)
        text = prompt()
        self.assertNotIn(f"{self.file} (the roadmap)", text)
        self.assertIn(f"{self.file} (the documentation; how to read it is said below)", text)
        self.assertIn("Do not read the file whole", text)
        self.file.write_text(PLAIN, encoding="utf-8")
        self.assertIn(f"{self.file} (the roadmap)", prompt())


if __name__ == "__main__":
    unittest.main()

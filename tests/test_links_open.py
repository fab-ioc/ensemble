"""#450: every link to a file opens.

* a project's own recorded home (its Documents and task folders) is readable
  even when the projects root in the settings points somewhere else (the
  live hub had a test's temp folder there and refused every Documents link);
* a file outside every allowed folder is still refused.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402


class HomeOutsideTheRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ens-links-open-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        state = base / "state"
        state.mkdir()
        self.code = base / "code" / "tasse"
        self.home = base / "real-projects" / "Tasse"
        (self.home / "Documents" / "#2 2024 reclamo").mkdir(parents=True)
        self.code.mkdir(parents=True)
        self.doc = self.home / "Documents" / "#2 2024 reclamo" / "TT-2-note.md"
        self.doc.write_text("# note\n", encoding="utf-8")
        self.stray = base / "elsewhere" / "secret.md"
        self.stray.parent.mkdir()
        self.stray.write_text("no\n", encoding="utf-8")
        (state / "projects.json").write_text(json.dumps([{
            "id": "tasse", "name": "Tasse", "path": str(self.code), "home": str(self.home),
            "isGit": False, "createdAt": 1}]), encoding="utf-8")
        for p in (mock.patch.object(dashboard, "PROJECTS_ROOT", base / "wrong-root" / "EnsembleProjects"),
                  mock.patch.object(dashboard, "DASHBOARD_DIR", state),
                  mock.patch.object(dashboard, "SETTINGS_FILE", state / "settings.json"),
                  mock.patch.object(dashboard, "PROJECTS_FILE", state / "projects.json"),
                  mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", state / "session_projects.json"),
                  mock.patch.object(dashboard, "CS_ROOT", base / "cs"),
                  mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
                  mock.patch.object(dashboard, "session_folder_ok", lambda path: False),
                  mock.patch("pathlib.Path.home", lambda: base / "user-home")):
            p.start()
            self.addCleanup(p.stop)

    def test_a_document_in_the_project_home_opens_under_a_wrong_root(self):
        self.assertTrue(dashboard.workspace_access_ok(str(self.doc)))
        self.assertTrue(dashboard.workspace_access_ok(str(self.home / "Documents")))

    def test_a_file_outside_every_folder_is_still_refused(self):
        self.assertFalse(dashboard.workspace_access_ok(str(self.stray)))
        self.assertFalse(dashboard.workspace_access_ok(str(self.home.parent / "Other" / "x.md")))



class TheLinkCheck(HomeOutsideTheRoot):
    """POST /api/links/check, ensemble_check_links and the page's safety net
    (/api/files/check) give one verdict per link: ok, fixed or broken."""

    def check(self, text: str) -> dict:
        with mock.patch.object(dashboard, "_file_ref_places", lambda room, cwd: ([str(self.home)], [str(self.home)])):
            code, out = dashboard.links_check_answer({"text": text, "roomId": ""})
        self.assertEqual(code, 200)
        return out

    def test_a_link_to_a_file_that_is_there_is_ok(self):
        out = self.check(f"[the note]({self.doc})")
        self.assertEqual([x["status"] for x in out["links"]], ["ok"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["note"], "")

    def test_a_moved_file_is_fixed_by_its_name(self):
        gone = self.home / "Documents" / "old" / "TT-2-note.md"
        out = self.check(f"See [the note]({gone}) now.")
        [lk] = out["links"]
        self.assertEqual(lk["status"], "fixed")
        self.assertEqual(lk["fix"], str(self.doc))
        self.assertEqual(out["text"], f"See [the note](<{self.doc}>) now." if "(" in str(self.doc)
                         else f"See [the note]({self.doc}) now.")
        self.assertIn("ensemble_check_links", out["note"])

    def test_two_files_of_the_name_are_not_guessed(self):
        other = self.home / "Documents" / "TT-2-note.md"
        other.write_text("x", encoding="utf-8")
        out = self.check(f"[n]({self.home / 'gone' / 'TT-2-note.md'})")
        [lk] = out["links"]
        self.assertEqual(lk["status"], "broken")
        self.assertIn("2 files", lk["why"])

    def test_a_file_outside_the_folders_is_broken(self):
        out = self.check(f"[s]({self.stray})")
        self.assertEqual([x["status"] for x in out["links"]], ["broken"])
        self.assertIn("outside", out["links"][0]["why"])

    def test_no_such_file(self):
        out = self.check(f"[x]({self.home / 'Documents' / 'never-written.md'})")
        self.assertEqual([(x["status"], x["why"]) for x in out["links"]],
                         [("broken", "no file or folder at this path")])
        self.assertFalse(out["ok"])

    def test_the_page_safety_net_gets_the_fix(self):
        gone = str(self.home / "Documents" / "old" / "TT-2-note.md")
        with mock.patch.object(dashboard, "_file_ref_places", lambda room, cwd: ([str(self.home)], [str(self.home)])):
            got = dashboard.files_check({"ctx": [["", ""]], "items": [[gone, 0], [str(self.doc), 0], [str(self.stray), 0]]})
            again = dashboard.files_check({"ctx": [["", ""]], "items": [[gone, 0]], "tail": False})
        self.assertEqual(got, {"there": [True, True, False], "fix": [str(self.doc), "", ""]})
        self.assertEqual(again, {"there": [False], "fix": [""]})

    def test_every_agent_has_the_tool(self):
        import ensemble_tools
        self.assertIn("ensemble_check_links", ensemble_tools.COMMON_TOOL_NAMES)
        self.assertIn("ensemble_check_links", ensemble_tools._IMPL)

    def test_a_send_with_a_broken_link_is_told(self):
        with mock.patch.object(dashboard, "_file_ref_places", lambda room, cwd: ([str(self.home)], [str(self.home)])):
            got = dashboard.link_check_content("chat_send", {"message": f"[x]({self.home / 'nope.md'})"}, "")
        self.assertEqual(len(got), 1)
        self.assertIn("does not open", got[0]["text"])


if __name__ == "__main__":
    unittest.main()

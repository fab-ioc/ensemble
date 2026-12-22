"""#450: every link to a file opens.

* a project's own recorded home (its Documents and task folders) is readable
  even when the projects root in the settings points somewhere else (the
  live hub had a test's temp folder there and refused every Documents link);
* a file outside every allowed folder is still refused.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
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
        # the project.json _make_home writes: what makes the home its own
        (self.home / "project.json").write_text(json.dumps({"id": "tasse"}), encoding="utf-8")
        self.base = base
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



class BroadHome(HomeOutsideTheRoot):
    """Review 1: a home recorded too wide never widens what the file APIs read."""

    def set_home(self, home: Path, pid: str = "tasse") -> None:
        (Path(dashboard.PROJECTS_FILE)).write_text(json.dumps([{
            "id": pid, "name": "Tasse", "path": str(self.code), "home": str(home),
            "isGit": False, "createdAt": 1}]), encoding="utf-8")

    def test_a_home_without_its_project_json_is_not_read(self):
        self.set_home(self.base)          # holds elsewhere/secret.md, no project.json
        self.assertFalse(dashboard.workspace_access_ok(str(self.stray)))
        self.assertFalse(dashboard._readable_check()(str(self.stray)))

    def test_another_projects_home_is_not_read(self):
        self.set_home(self.home, pid="someone-else")
        self.assertFalse(dashboard.workspace_access_ok(str(self.doc)))

    def test_the_users_home_folder_is_never_a_home(self):
        user = self.base / "user-home"
        (user / ".ssh").mkdir(parents=True)
        (user / ".ssh" / "id").write_text("k", encoding="utf-8")
        (user / "project.json").write_text(json.dumps({"id": "tasse"}), encoding="utf-8")
        self.set_home(user)
        self.assertFalse(dashboard.workspace_access_ok(str(user / ".ssh" / "id")))
        self.set_home(self.base)          # above the user's home
        (self.base / "project.json").write_text(json.dumps({"id": "tasse"}), encoding="utf-8")
        self.assertFalse(dashboard.workspace_access_ok(str(self.stray)))

    def test_a_drive_root_is_never_a_home(self):
        self.assertFalse(dashboard._home_is_own({"id": "tasse", "home": "/"}))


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

    def test_a_search_cut_short_is_unchecked_not_broken(self):
        import file_refs
        gone = str(self.home / "Documents" / "old" / "TT-2-note.md")
        v = dashboard.link_verdict(gone, [str(self.home)], [str(self.home)],
                                   file_refs.Budget(0), dashboard._readable_check())
        self.assertEqual(v["status"], "unchecked")
        out = dashboard.link_check.check(f"[n]({gone})", lambda raw: None,
                                         lambda p: dashboard.link_verdict(p, [str(self.home)], [str(self.home)],
                                                                          file_refs.Budget(0), dashboard._readable_check()))
        self.assertFalse(out["ok"])
        self.assertIn("not checked", dashboard.link_check.note(out))

    def test_the_page_is_not_told_a_cut_short_search_is_missing(self):
        import file_refs
        gone = str(self.home / "Documents" / "old" / "TT-2-note.md")
        real = file_refs.Budget
        with mock.patch.object(dashboard, "_file_ref_places", lambda room, cwd: ([str(self.home)], [str(self.home)])), \
                mock.patch.object(dashboard.file_refs, "Budget", lambda *a, **k: real(0)):
            got = dashboard.files_check({"ctx": [["", ""]], "items": [[gone, 0], [str(self.doc), 0]]})
        self.assertEqual(got["there"], [None, True])

    def test_a_posix_name_with_a_question_mark_or_a_quote_is_checked(self):
        odd = self.home / "Documents" / 'what? say "hi".md'
        odd.write_text("x", encoding="utf-8")
        from urllib.parse import quote
        for text in (f"[o]({odd})", f"[o]({quote(str(odd))})"):
            out = self.check(text)
            self.assertEqual([(x["path"], x["status"]) for x in out["links"]], [(str(odd), "ok")], text)
        out = self.check(f"[o]({odd.parent / 'gone?.md'})")
        self.assertEqual([x["status"] for x in out["links"]], ["broken"])
        self.assertFalse(out["ok"])

    def test_the_answer_has_no_spans(self):
        gone = self.home / "Documents" / "old" / "TT-2-note.md"
        out = self.check(f"[a]({gone}) and [b]({gone})")
        self.assertTrue(all("spans" not in x for x in out["links"]))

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

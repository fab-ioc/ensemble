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
                  mock.patch.object(dashboard, "session_folder_ok", lambda path: False)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_document_in_the_project_home_opens_under_a_wrong_root(self):
        self.assertTrue(dashboard.workspace_access_ok(str(self.doc)))
        self.assertTrue(dashboard.workspace_access_ok(str(self.home / "Documents")))

    def test_a_file_outside_every_folder_is_still_refused(self):
        self.assertFalse(dashboard.workspace_access_ok(str(self.stray)))
        self.assertFalse(dashboard.workspace_access_ok(str(self.home.parent / "Other" / "x.md")))


if __name__ == "__main__":
    unittest.main()

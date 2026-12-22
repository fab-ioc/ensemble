"""P531: a projects folder in a temp folder is a test's leftover.

The hub refuses one when it is saved (PUT /api/settings, save_settings) and
ignores one when it reads the settings (and one that is not there), with one
line in the log; the test run has a home of its own and never writes the
person's settings or projects folder, not even to put a value back.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import hashlib
import json
import ntpath
import os
import posixpath
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import dashboard  # noqa: E402
import move_check  # noqa: E402
import temp_folders  # noqa: E402
import test_folder_picker  # noqa: E402
from test_make_po import Hub  # noqa: E402

LEFTOVER = "/tmp/tmp_fo9ios5/EnsembleProjects"     # the value P531 found saved


class WhatIsATempFolder(unittest.TestCase):

    def test_linux(self):
        roots = ["/tmp", "/var/tmp"]
        home = "/home/sam"
        self.assertEqual(temp_folders.temp_folder_of(LEFTOVER, home=home, roots=roots), "/tmp")
        self.assertEqual(temp_folders.temp_folder_of("/var/tmp/x", home=home, roots=roots), "/var/tmp")
        self.assertEqual(temp_folders.temp_folder_of("/home/sam/EnsembleProjects", home=home, roots=roots), "")
        self.assertEqual(temp_folders.temp_folder_of("/mnt/data/Projects", home=home, roots=roots), "")
        self.assertEqual(temp_folders.temp_folder_of("/tmpfiles/Projects", home=home, roots=roots), "")

    def test_the_usual_places_are_known_on_posix(self):
        roots = temp_folders.temp_roots({}, posixpath)
        for place in ("/tmp", "/var/tmp", "/var/folders", "/private/var/folders", "/private/tmp"):
            self.assertIn(place, roots)

    def test_macos(self):
        mac_t = "/var/folders/xy/abc123/T"
        roots = temp_folders.temp_roots({"TMPDIR": mac_t + "/"}, posixpath)
        home = "/Users/sam/"
        for leftover in (mac_t + "/tmpk2/EnsembleProjects", "/private/var/folders/xy/abc123/T/tmpk2",
                         "/private/tmp/x"):
            self.assertTrue(temp_folders.temp_folder_of(leftover, home=home, roots=roots), leftover)
        self.assertEqual(temp_folders.temp_folder_of("/Users/sam/EnsembleProjects", home=home, roots=roots), "")
        self.assertEqual(temp_folders.temp_folder_of("/Volumes/Work/Projects", home=home, roots=roots), "")

    def test_windows_temp_is_inside_the_home_and_still_refused(self):
        env = {"LOCALAPPDATA": r"C:\Users\Sam\AppData\Local", "TEMP": r"C:\Users\Sam\AppData\Local\Temp",
               "SystemRoot": r"C:\Windows"}
        home = "C:\\Users\\Sam\\"

        def temp(path):
            return temp_folders.temp_folder_of(path, home=home, environ=env, pathmod=ntpath)

        self.assertTrue(temp(r"C:\Users\Sam\AppData\Local\Temp\tmpab12cd\EnsembleProjects"))
        self.assertTrue(temp(r"c:\users\sam\appdata\local\temp\x"))       # case does not matter
        self.assertTrue(temp(r"C:\Windows\Temp\x"))
        self.assertEqual(temp(r"C:\Users\Sam\EnsembleProjects"), "")
        self.assertEqual(temp(r"C:\Users\Sam\AppData\Local\Templates"), "")
        self.assertEqual(temp(r"D:\Projects"), "")                      # another drive

    def test_a_throwaway_home_keeps_its_own_folders(self):
        roots = ["/tmp"]
        home = "/tmp/ens-home-x"
        self.assertEqual(temp_folders.temp_folder_of("/tmp/ens-home-x/EnsembleProjects", home=home, roots=roots), "")
        self.assertEqual(temp_folders.temp_folder_of("/tmp/ens-home-x/tmp/abc", home=home, roots=roots), "")
        self.assertEqual(temp_folders.temp_folder_of(LEFTOVER, home=home, roots=roots), "/tmp")

    def test_a_root_folder_is_never_a_temp_folder(self):
        self.assertEqual(temp_folders.temp_folder_of("/home/sam/P", home="/home/sam", roots=["/", ""]), "")

    def test_the_problem_named(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            (home / "Projects").mkdir(parents=True)
            env = {"TMPDIR": str(Path(td) / "t")}
            self.assertEqual(temp_folders.projects_root_problem("", home=str(home), environ=env), "")
            self.assertEqual(temp_folders.projects_root_problem(str(home / "Projects"), home=str(home),
                                                                environ=env), "")
            self.assertEqual(temp_folders.projects_root_problem(str(home / "Gone"), home=str(home), environ=env),
                             "the folder does not exist")
            self.assertIn("temporary folder", temp_folders.projects_root_problem(LEFTOVER, home=str(home)))


class TheHubReadsIt(unittest.TestCase):
    """At start the hub ignores a saved temp folder or a missing one, says so
    in one line, and uses the default; a real folder is used."""

    def hub_root(self, saved):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            (home / ".ensemble").mkdir(parents=True)
            (home / "Work").mkdir()
            elsewhere = Path(td) / "elsewhere" / "EnsembleProjects"   # a temp folder, outside that home
            elsewhere.mkdir(parents=True)
            value = {"leftover": str(elsewhere), "missing": str(home / "Gone"),
                     "real": str(home / "Work"), "": ""}[saved]
            (home / ".ensemble" / "settings.json").write_text(json.dumps({"projectsRoot": value}))
            env = {k: v for k, v in os.environ.items() if not k.startswith("ENSEMBLE_")}
            env.update(HOME=str(home), USERPROFILE=str(home))
            code = ("import dashboard; print('ROOT=' + str(dashboard.PROJECTS_ROOT)); "
                    "print('WHY=' + dashboard.PROJECTS_ROOT_IGNORED.get('why', ''))")
            out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                                 text=True, timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr)
            root = [ln[5:] for ln in out.stdout.splitlines() if ln.startswith("ROOT=")][-1]
            warned = [ln for ln in out.stdout.splitlines() if ln.startswith("[settings] projectsRoot")]
            self.why = [ln[4:] for ln in out.stdout.splitlines() if ln.startswith("WHY=")][-1]
            return root, warned, str(home), value

    def test_a_leftover_temp_folder_is_ignored(self):
        root, warned, home, value = self.hub_root("leftover")
        self.assertEqual(root, str(Path(home) / "EnsembleProjects"))
        self.assertEqual(len(warned), 1, warned)
        self.assertIn(value, warned[0])
        self.assertIn("temporary folder", warned[0])
        self.assertEqual(self.why, "temp")

    def test_a_missing_folder_is_ignored(self):
        root, warned, home, value = self.hub_root("missing")
        self.assertEqual(root, str(Path(home) / "EnsembleProjects"))
        self.assertEqual(len(warned), 1, warned)
        self.assertIn("does not exist", warned[0])
        self.assertEqual(self.why, "missing")

    def test_a_real_folder_is_used(self):
        root, warned, home, value = self.hub_root("real")
        self.assertEqual((root, warned, self.why), (value, [], ""))

    def test_the_default_says_nothing(self):
        root, warned, home, _ = self.hub_root("")
        self.assertEqual((root, warned), (str(Path(home) / "EnsembleProjects"), []))


class TheHubRefusesIt(Hub):
    """Saving a temp folder is refused with a plain message; a real folder
    is fine."""

    request = test_folder_picker.TheHub.request

    def setUp(self):
        super().setUp()
        p = mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: "")
        p.start()
        self.addCleanup(p.stop)
        # The hub's home is a real person's, not a throwaway one in a temp folder.
        self.home = self.base / "home"
        self.home.mkdir()
        p = mock.patch.object(temp_folders, "temp_roots", lambda *a, **k: [str(self.base / "systemp")])
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(dashboard, "HOME", self.home)
        p.start()
        self.addCleanup(p.stop)

    def test_put_refuses_a_temp_folder(self):
        leftover = self.base / "systemp" / "tmp_fo9ios5" / "EnsembleProjects"
        leftover.mkdir(parents=True)
        before = dashboard.load_settings().get("projectsRoot")
        for body in ({"projectsRoot": str(leftover)}, {"projectsRoot": str(leftover / "new"), "makeFolder": True}):
            status, out = self.request("PUT", "/api/settings", body)
            self.assertEqual((status, out["error"]), (400, "projects_root_temp"), out)
            self.assertIn("temporary folder", out["message"])
            self.assertIn(str(self.base / "systemp"), out["message"])
        self.assertFalse((leftover / "new").exists())
        self.assertEqual(dashboard.load_settings().get("projectsRoot"), before)
        self.assertEqual(dashboard.PROJECTS_ROOT, self.root)

    def test_put_takes_a_real_folder(self):
        mine = self.home / "MyProjects"
        mine.mkdir()
        p = mock.patch.object(dashboard, "PROJECTS_ROOT_IGNORED", {"value": "/mnt/gone", "why": "missing"})
        p.start()
        self.addCleanup(p.stop)
        status, out = self.request("PUT", "/api/settings", {"projectsRoot": str(mine)})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["projectsRoot"], str(mine))
        self.assertEqual(dashboard.PROJECTS_ROOT, mine)
        self.assertEqual(dashboard.PROJECTS_ROOT_IGNORED, {})     # chosen again: nothing ignored now

    def test_save_settings_drops_a_temp_folder_however_it_comes(self):
        leftover = self.base / "systemp" / "x"
        leftover.mkdir(parents=True)
        dashboard.save_settings({"projectsRoot": str(leftover)})
        self.assertEqual(dashboard.load_settings().get("projectsRoot"), "")
        self.assertEqual(dashboard.PROJECTS_ROOT, self.root)

    def test_settings_do_not_show_an_ignored_temp_folder(self):
        dashboard.SETTINGS_FILE.write_text(json.dumps({"projectsRoot": LEFTOVER}), encoding="utf-8")
        with mock.patch.object(dashboard, "PROJECTS_ROOT_IGNORED", {"value": LEFTOVER, "why": "temp"}):
            self.assertEqual(dashboard.settings_for_page()["projectsRoot"], "")
            self.assertEqual(self.request("GET", "/api/settings")[1]["projectsRoot"], "")
        # A missing one is still the person's choice: it stays shown.
        with mock.patch.object(dashboard, "PROJECTS_ROOT_IGNORED", {"value": LEFTOVER, "why": "missing"}):
            self.assertEqual(dashboard.settings_for_page()["projectsRoot"], LEFTOVER)
        self.assertEqual(dashboard.settings_for_page()["projectsRoot"], LEFTOVER)


class TheMoveCheckWhileTheSavedFolderIsMissing(unittest.TestCase):
    """A drive not mounted at boot: the hub runs on the default folder, and the
    move check only looks (a repair would re-point rooms at old copies there)."""

    def repair_asked(self, ignored, repair=True):
        seen = []

        class Stop(Exception):
            pass

        def run(r):
            seen.append(r)
            raise Stop

        # move_check reads the hub it was bound to; another test may have
        # bound it to a different hub module, so bind it to this one here.
        with mock.patch.object(move_check, "_d", dashboard), \
             mock.patch.object(dashboard, "PROJECTS_ROOT_IGNORED", ignored), \
             mock.patch.object(move_check, "_Run", run), \
             mock.patch.object(move_check, "log", lambda msg: seen.append(msg)):
            with self.assertRaises(Stop):
                move_check.run_check(repair=repair)
        return seen

    def test_missing_only_looks(self):
        seen = self.repair_asked({"value": "/mnt/work/Projects", "why": "missing"})
        self.assertEqual(seen[-1], False)
        self.assertIn("not repaired: the saved projects folder /mnt/work/Projects is not there", seen[0])

    def test_otherwise_it_repairs(self):
        self.assertEqual(self.repair_asked({}), [True])
        self.assertEqual(self.repair_asked({"value": LEFTOVER, "why": "temp"}), [True])
        self.assertEqual(self.repair_asked({"value": "/mnt/x", "why": "missing"}, repair=False), [False])


class TheRunHasItsOwnHome(unittest.TestCase):
    """conftest: the run's home is a throwaway, the person's settings and
    projects folder are only compared, never written (no put-back of a
    saved value, P531), and a test that writes them fails by name."""

    def test_this_run(self):
        import conftest
        self.assertNotEqual(conftest.TEST_HOME, conftest.REAL_HOME)
        self.assertTrue(temp_folders.temp_folder_of(str(conftest.TEST_HOME), home=""))
        # A test before this one may have moved HOME again, never out of the run's.
        self.assertTrue(Path.home().is_relative_to(conftest.TEST_HOME), Path.home())
        self.assertTrue(str(dashboard.SETTINGS_FILE).startswith(str(conftest.TEST_HOME)))
        self.assertTrue(str(dashboard.DASHBOARD_DIR).startswith(str(conftest.TEST_HOME)))
        self.assertTrue(tempfile.gettempdir().startswith(str(conftest.TEST_HOME)))

    def test_a_run_inside_a_home_with_a_leftover(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            home = td / "person"
            (home / ".ensemble").mkdir(parents=True)
            (home / "EnsembleProjects").mkdir()
            settings = home / ".ensemble" / "settings.json"
            settings.write_text(json.dumps({"projectsRoot": LEFTOVER, "theme": "light"}), encoding="utf-8")
            run = td / "run"
            run.mkdir()
            for name in ("conftest.py", "own_home.py", "git_env.py"):
                (run / name).write_bytes((ROOT / "tests" / name).read_bytes())
            (run / "test_inner.py").write_text(textwrap.dedent(f"""
                import json
                from pathlib import Path
                PERSON = Path({str(home)!r})

                def test_home_is_its_own():
                    assert Path.home() != PERSON

                def test_writes_the_settings():
                    (PERSON / ".ensemble" / "settings.json").write_text(json.dumps({{"projectsRoot": "/tmp/x"}}))

                def test_makes_a_project_folder():
                    (PERSON / "EnsembleProjects" / "Project").mkdir()

                def test_after():
                    pass
            """), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("ENSEMBLE_", "PYTEST_"))}
            env.update(HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(ROOT))
            out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                                  "-rA", str(run)], cwd=run, env=env, capture_output=True, text=True,
                                 timeout=300)
            text = out.stdout + out.stderr
            self.assertNotEqual(out.returncode, 0, text)
            self.assertIn("PASSED test_inner.py::test_home_is_its_own", text)
            self.assertIn("PASSED test_inner.py::test_after", text)
            self.assertRegex(text, r"test_writes_the_settings wrote the person's own hub: changed "
                                   + r".*settings\.json.*not put back")
            self.assertRegex(text, r"test_makes_a_project_folder wrote the person's own hub: made Project in ")
            # Never put back: what the test wrote is still there, and nothing restored the leftover.
            self.assertEqual(json.loads(settings.read_text()), {"projectsRoot": "/tmp/x"})

    def test_a_clean_run_leaves_the_settings_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            home = td / "person"
            (home / ".ensemble").mkdir(parents=True)
            settings = home / ".ensemble" / "settings.json"
            settings.write_text(json.dumps({"projectsRoot": LEFTOVER}), encoding="utf-8")
            before = hashlib.sha256(settings.read_bytes()).hexdigest()
            run = td / "run"
            run.mkdir()
            for name in ("conftest.py", "own_home.py", "git_env.py"):
                (run / name).write_bytes((ROOT / "tests" / name).read_bytes())
            (run / "test_inner.py").write_text("def test_nothing():\n    pass\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith(("ENSEMBLE_", "PYTEST_"))}
            env.update(HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(ROOT))
            out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(run)],
                                 cwd=run, env=env, capture_output=True, text=True, timeout=300)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(hashlib.sha256(settings.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()

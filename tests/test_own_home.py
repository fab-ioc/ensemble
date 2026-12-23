"""However a test is started, the person's own hub is left alone (ED-508).

Runs with `python3 -m unittest` had no guard (it was conftest.py's, which only
pytest loads) and wrote projects, a room and a theme into a live hub. The
person's home is a stand-in folder here, never the real one.
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import os
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backends import ptyhost  # noqa: E402

WAYS = {
    "pytest": ["-m", "pytest", "-q", "-p", "no:cacheprovider", "{tests}/{name}.py"],
    "unittest discover": ["-m", "unittest", "discover", "-s", "{tests}", "-p", "{name}.py"],
    "unittest by name": ["-m", "unittest", "tests.{name}"],
    "the file itself": ["{tests}/{name}.py"],
}


def person(folder: Path) -> Path:
    """A stand-in for the person's home, with a hub's files in it."""
    home = folder / "person"
    (home / ".ensemble" / "rooms").mkdir(parents=True)
    (home / "EnsembleProjects" / "Mine").mkdir(parents=True)
    (home / ".ensemble" / "settings.json").write_text('{"theme": "light"}', encoding="utf-8")
    (home / ".ensemble" / "projects.json").write_text("{}", encoding="utf-8")
    return home


def snapshot(home: Path) -> dict:
    """Every file and folder below ``home``: when it was changed, and its bytes."""
    return {str(p.relative_to(home)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in [home, *home.rglob("*")]}


def run(way: str, name: str, home: Path, root: Path = ROOT, tests="tests"):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ENSEMBLE_", "PYTEST_", "PYTHONPATH"))}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, *(a.format(name=name, tests=tests) for a in WAYS[way])], cwd=root, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


class EveryWay(unittest.TestCase):
    def test_the_test_that_wrote_a_live_hub_writes_nothing_of_the_persons(self):
        def one(way):
            with tempfile.TemporaryDirectory() as td:
                home = person(Path(td))
                before = snapshot(home)
                out = run(way, "test_change_counter", home)
                return way, out, before, snapshot(home)

        with ThreadPoolExecutor(len(WAYS)) as pool:
            results = list(pool.map(one, WAYS))
        for way, out, before, after in results:
            with self.subTest(way):
                self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                self.assertRegex(out.stdout + out.stderr, r"Ran [1-9]|[1-9]\d* passed")
                self.assertEqual(after, before)


class AForgottenLine(unittest.TestCase):
    """A scratch copy of the repo's modules, with a test file that lacks the import."""

    def scratch(self, td: Path, body: str) -> Path:
        root = td / "repo"
        (root / "tests").mkdir(parents=True)
        for src in ROOT.glob("*.py"):
            (root / src.name).write_bytes(src.read_bytes())
        for src in (ROOT / "backends").glob("*.py"):
            (root / "backends").mkdir(exist_ok=True)
            (root / "backends" / src.name).write_bytes(src.read_bytes())
        for name in ("own_home.py", "git_env.py", "conftest.py", "__init__.py"):
            (root / "tests" / name).write_bytes((ROOT / "tests" / name).read_bytes())
        (root / "tests" / "test_new.py").write_text(textwrap.dedent(body), encoding="utf-8")
        return root

    BODY = """\
        import sys
        import unittest
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from {module} import {name} as KEPT


        class New(unittest.TestCase):
            def test_writes(self):
                KEPT.parent.mkdir(parents=True, exist_ok=True)
                KEPT.write_text("a test was here", encoding="utf-8")


        if __name__ == "__main__":
            unittest.main()
        """

    def test_the_hub_refuses_it_or_the_run_has_its_own_home(self):
        for module, name in (("backends.base", "EDITOR_MAP_FILE"), ("usage", "CLAUDE_STATUSLINE_FILE")):
            for way in WAYS:
                with self.subTest(way=way, module=module), tempfile.TemporaryDirectory() as td:
                    root = self.scratch(Path(td), self.BODY.format(module=module, name=name))
                    home = person(Path(td))
                    before = snapshot(home)
                    out = run(way, "test_new", home, root)
                    self.assertEqual(snapshot(home), before)
                    if way in ("pytest", "unittest by name"):   # conftest.py, tests/__init__.py
                        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
                    else:
                        self.assertNotEqual(out.returncode, 0)
                        self.assertIn("its first import must be `import own_home`", out.stdout + out.stderr)

    def test_a_checkout_reached_through_a_symlink_is_refused_too(self):
        for way in ("the file itself", "unittest discover"):
            with self.subTest(way), tempfile.TemporaryDirectory() as td:
                root = self.scratch(Path(td), self.BODY.format(module="backends.base", name="EDITOR_MAP_FILE"))
                link = Path(td) / "link"
                try:
                    link.symlink_to(root, target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("no symlinks here")
                home = person(Path(td))
                before = snapshot(home)
                out = run(way, "test_new", home, root, tests=link / "tests")
                self.assertEqual(snapshot(home), before)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("its first import must be `import own_home`", out.stdout + out.stderr)

    def test_the_hub_itself_is_not_refused(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ENSEMBLE_")}
        out = subprocess.run([sys.executable, "-c", "import usage, backends.base as b; print(b.DASHBOARD_DIR)"],
                             cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(Path(out.stdout.strip()), Path.home() / ".ensemble")


class TheEnd(unittest.TestCase):
    """However a run ends, its home and what it started are gone, and only those (ED-518)."""

    RUN = """\
        import own_home
        import os, sys, tempfile, time
        from pathlib import Path
        from backends import get_backend, ptyhost
        state = Path.home() / ".ensemble"
        (state / "logs").mkdir()
        closed = tempfile.mkdtemp()
        Path(closed, "file").touch()
        os.chmod(closed, 0)
        print(own_home.TEST_HOME, ptyhost.connect(state, get_backend()).pid, flush=True)
        if sys.argv[1] == "wait":
            time.sleep(120)
        """

    def start(self, how):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "tests"), str(ROOT)])}
        run = subprocess.Popen([sys.executable, "-c", textwrap.dedent(self.RUN), how], cwd=ROOT, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
        self.addCleanup(run.stdout.close)
        self.addCleanup(run.wait, 60)
        self.addCleanup(run.kill)
        home, _, host = run.stdout.readline().strip().rpartition(" ")
        self.assertTrue(Path(home).name.startswith("ens-home-") and Path(home).is_dir(), home)
        return run, Path(home), int(host)

    def test_the_home_and_the_terminal_host_are_gone_and_another_runs_are_not(self):
        other, other_home, other_host = self.start("wait")
        ways = ["ends", "SIGTERM"] + (["SIGINT", "SIGKILL"] if os.name != "nt" else [])
        for how in ways:
            with self.subTest(how):
                run, home, host = self.start("ends" if how == "ends" else "wait")
                self.assertNotEqual(home, other_home)
                if how != "ends":
                    run.send_signal(getattr(signal, how))
                run.wait(60)
                if how not in ("ends", "SIGINT"):       # those two wait for it themselves
                    end = time.monotonic() + 30
                    while home.exists() and time.monotonic() < end:
                        time.sleep(0.05)
                self.assertFalse(home.exists(), home)
                self.assertFalse(ptyhost._pid_alive(host), "a terminal host is left")
        self.assertIsNone(other.poll())
        self.assertTrue((other_home / ".ensemble" / "settings.json").exists())
        self.assertTrue(ptyhost._pid_alive(other_host))

    @unittest.skipUnless(Path("/proc/self/environ").exists(), "elsewhere no environment is read")
    def test_a_persons_program_started_from_a_shell_in_the_home_is_left_alone(self):
        run, home, host = self.start("wait")
        env = {"PATH": os.environ["PATH"], "HOME": str(own_home.REAL_HOME), "PWD": str(home), "OLDPWD": str(home / "tmp")}
        theirs = subprocess.Popen(["sleep", "120"], cwd=home, env=env, start_new_session=True)
        self.addCleanup(theirs.wait, 10)
        self.addCleanup(theirs.kill)
        run.terminate()
        run.wait(60)
        end = time.monotonic() + 30
        while home.exists() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(home.exists(), home)
        self.assertFalse(ptyhost._pid_alive(host), "a terminal host is left")
        self.assertIsNone(theirs.poll(), "a person's program was ended")


class TheLine(unittest.TestCase):
    def test_every_test_file_imports_own_home_first(self):
        names = [p.name for p in own_home.missing()]
        self.assertEqual(names, [], "these need `import own_home` as their first import: "
                                    "run `python3 tests/own_home.py`, which adds it")

    def test_it_is_added_after_the_docstring_and_future_and_keeps_the_bytes(self):
        line = own_home.LINE.encode()
        for before, after in (
            (b"import os\n", line + b"\nimport os\n"),
            (b'"""Doc.\n\nMore."""\nfrom __future__ import annotations\n\nimport os\n',
             b'"""Doc.\n\nMore."""\nfrom __future__ import annotations\n\n' + line + b"\nimport os\n"),
            (b"\xef\xbb\xbfimport os\r\nx = 1\n", b"\xef\xbb\xbf" + line + b"\r\nimport os\r\nx = 1\n"),
            (b'"""Only a docstring"""', b'"""Only a docstring"""\n' + line + b"\n"),
        ):
            with self.subTest(before), tempfile.TemporaryDirectory() as td:
                p = Path(td) / "test_x.py"
                p.write_bytes(before)
                self.assertEqual(own_home.missing(td), [p])
                own_home.add_line(p)
                self.assertEqual(p.read_bytes(), after)
                self.assertEqual(own_home.missing(td), [])


class ATool(unittest.TestCase):
    """The programs in tools/ (the speed check) read the person's real home."""

    def test_no_tool_imports_the_tests_package(self):
        bad = [p.name for p in sorted((ROOT / "tools").glob("*.py"))
               if re.search(r"^\s*(from tests\b|import tests\b)", p.read_text(encoding="utf-8"), re.M)]
        self.assertEqual(bad, [], "tests/__init__.py gives the run a throwaway home: put tests/ on sys.path "
                                  "and import the helper by its own name")

    def test_the_speed_check_keeps_the_home_it_is_started_with(self):
        with tempfile.TemporaryDirectory() as home:
            env = {k: v for k, v in os.environ.items() if k != own_home.MARK}
            env.update(HOME=home, USERPROFILE=home)
            for tool in ("perf_po_chat", "speed_gate"):
                out = subprocess.run([sys.executable, "-c", f"import {tool}; from pathlib import Path; print(Path.home())"],
                                     cwd=ROOT / "tools", env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual((out.returncode, out.stdout.strip()), (0, home), out.stderr)


if __name__ == "__main__":
    unittest.main()

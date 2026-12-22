"""A test run has a home of its own, whoever started it (ED-508, P531).

Every test file imports this module before anything else:

    import own_home  # noqa: F401  (first: this run gets its own home)

so `pytest`, `unittest discover`, `unittest tests.test_x` and
`python tests/test_x.py` all get the same: before any hub module is imported
(the hub reads Path.home() at import), HOME, USERPROFILE and the temp folder
point at a throwaway folder, removed at the end, and git is isolated
(git_env.isolate()). The hub's ~/.ensemble, settings.json and ~/EnsembleProjects
are then that folder's, and a hub a test starts as a subprocess inherits it.
conftest.py uses this module too, and adds the checks after each test.

A new test file cannot do without it: tests/test_own_home.py fails for a file
that lacks the line, and until the line is there the hub's own code refuses to
be imported by that file (home_guard.py). To add the line where it is missing:

    python3 tests/own_home.py
"""
import ast
import atexit
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parent
LINE = "import own_home  # noqa: F401  (first: this run gets its own home)"
MARK = "ENSEMBLE_TEST_HOME"     # home_guard.py reads it: this process, and what it starts, has a home of its own


def place(source: str):
    """The line (from 1) of the file's first statement after its docstring and
    __future__ imports, or None when that statement is already the import."""
    body = ast.parse(source).body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    while body and isinstance(body[0], ast.ImportFrom) and body[0].module == "__future__":
        body = body[1:]
    if not body:
        return len(source.splitlines()) + 1
    first = body[0]
    if isinstance(first, ast.Import) and first.names[0].name == "own_home":
        return None
    return min([first.lineno] + [d.lineno for d in getattr(first, "decorator_list", [])])


def missing(folder=TESTS) -> list:
    """The test files that do not import this module first."""
    return [p for p in sorted(Path(folder).glob("test_*.py"))
            if place(p.read_text(encoding="utf-8-sig")) is not None]


def add_line(path: Path) -> None:
    """Puts the import in a test file, keeping its line endings and byte order mark."""
    data = path.read_bytes()
    bom = b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b""
    lines = re.findall(rb"[^\n]*\n|[^\n]+", data[len(bom):])
    at = place(path.read_text(encoding="utf-8-sig")) - 1
    end = b"\r\n" if lines and lines[0].endswith(b"\r\n") else b"\n"
    if at and at == len(lines) and not lines[-1].endswith(b"\n"):
        lines[-1] += end
    lines.insert(at, LINE.encode() + end)
    path.write_bytes(bom + b"".join(lines))


def _begin():
    """Returns (the person's home, the run's home, the GIT_* taken away)."""
    for folder in (TESTS.parent, TESTS):
        if str(folder) in sys.path:
            sys.path.remove(str(folder))
        sys.path.insert(0, str(folder))
    early = [m for m in ("backends.base", "dashboard", "usage") if m in sys.modules]
    assert not early, (f"{', '.join(early)} imported before the run had its own home: "
                       "import own_home first, or run python3 -m pytest")
    real = Path.home()
    import git_env
    leaked = git_env.isolate()
    import temp_folders
    # The run's home is in a temp folder the hub knows as one (its folders are
    # then a throwaway home's own): a TMPDIR elsewhere (a CI scratch folder) on
    # POSIX gives way to /tmp. The temp folder is inside the home, so a test's
    # temp folder is a folder of the hub's (throwaway) home.
    base = tempfile.gettempdir()
    if os.name != "nt" and os.path.isdir("/tmp") and not temp_folders.temp_folder_of(
            base, home="", roots=temp_folders.POSIX_PLACES):
        base = "/tmp"
    home = Path(tempfile.mkdtemp(prefix="ens-home-", dir=base)).resolve()
    atexit.register(shutil.rmtree, home, True)
    (home / "tmp").mkdir()
    # A hub that has a settings file, as the person's has: with none the hub is new
    # (dashboard._SETUP_FRESH_AT_BOOT) and its setup wizard covers every page.
    (home / ".ensemble").mkdir()
    (home / ".ensemble" / "settings.json").write_text("{}", encoding="utf-8")
    for key in ("HOME", "USERPROFILE", MARK):
        os.environ[key] = str(home)
    for key in ("TMPDIR", "TEMP", "TMP"):
        os.environ[key] = str(home / "tmp")
    tempfile.tempdir = None
    assert Path.home() == home, "the run's home did not take"
    return real, home, leaked


if __name__ == "__main__":
    for p in missing():
        add_line(p)
        print(f"added to {p.name}")
else:
    REAL_HOME, TEST_HOME, LEAKED = _begin()

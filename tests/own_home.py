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

The home is gone when the run ends, however it ends (ED-518). A run that is
terminated or killed runs no clean-up of its own, so a second small process, the
keeper, waits for the run's end (the run holds a pipe to it, which the system
closes) and then stops what the run started and left, a terminal host say, and
removes the home. It knows only its own run's home: no other run's, whose end it
could not tell.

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
import signal
import subprocess
import sys
import tempfile
import time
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


def _left_running(home: Path) -> list:
    """The processes started with a home or temp folder in ``home`` (Linux: the
    environment a process was started with). Only the variables _begin sets count:
    not the folder in a command, nor in PWD or OLDPWD, which every shell passes on.
    A person may be reading a log there."""
    own = {os.fsencode(k) for k in (MARK, "HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP")}
    here, found = os.fsencode(home), []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            env = [v.partition(b"=") for v in Path("/proc", pid, "environ").read_bytes().split(b"\0")]
        except OSError:
            continue        # over, or not ours
        if int(pid) != os.getpid() and any(
                k in own and (v == here or v.startswith(here + b"/")) for k, _, v in env):
            found.append(int(pid))
    return found


def _stop_what_is_left(home: Path) -> None:
    if os.path.exists("/proc/self/environ"):
        for _ in range(50):         # again: one may have started another meanwhile
            left = _left_running(home)
            if not left:
                return
            for pid in left:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.1)
        return
    # Elsewhere the environment cannot be read: the terminal hosts, which outlive
    # their hub, are the ones that stay, and each has a file that names it.
    sys.path.insert(1, str(TESTS.parent))
    from backends import ptyhost
    for path in home.rglob(ptyhost.DESCRIPTOR):
        ptyhost.stop(path.parent, timeout=5)


def _remove(home: Path) -> None:
    for _ in range(20):             # again: a process on its way out may still write
        shutil.rmtree(home, ignore_errors=True)
        if not home.exists():
            return
        for folder, inside, _files in os.walk(home):    # one a test closed to itself
            for path in (os.path.join(folder, n) for n in inside):
                if not os.path.islink(path):
                    try:
                        os.chmod(path, 0o700)           # before the walk goes into it
                    except OSError:
                        pass
        time.sleep(0.25)


def _keep(home: Path) -> None:
    """The keeper: waits until the run is over, then clears up after it."""
    assert home.name.startswith("ens-home-") and home.is_absolute(), home
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):        # meant for the run: this one still has work
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    while os.read(0, 1024):
        pass
    try:
        _stop_what_is_left(home)
    finally:
        _remove(home)


def _start_keeper(home: Path):
    flags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
    return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--keep", str(home)],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=str(home.parent), start_new_session=os.name != "nt", creationflags=flags)


def _end(home: Path, keeper) -> None:
    """The run ends by itself: it waits until the keeper is done."""
    try:
        keeper.stdin.close()
        keeper.wait(30)
    except (OSError, subprocess.TimeoutExpired):
        pass
    shutil.rmtree(home, ignore_errors=True)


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
    # Before the environment below: the keeper is not one of the run's own.
    atexit.register(_end, home, _start_keeper(home))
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
    import git_env
    leaked = git_env.isolate()      # its folder is in the run's home, and goes with it
    # Nor does git look for a repository above the home.
    os.environ["GIT_CEILING_DIRECTORIES"] += os.pathsep + str(home.parent)
    return real, home, leaked


if __name__ == "__main__" and sys.argv[1:2] == ["--keep"]:
    _keep(Path(sys.argv[2]))
elif __name__ == "__main__":
    for p in missing():
        add_line(p)
        print(f"added to {p.name}")
else:
    REAL_HOME, TEST_HOME, LEAKED = _begin()

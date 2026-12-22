"""A test never writes the person's own hub (#450, P531).

The run has a home of its own: before any test module imports the hub, HOME
(and USERPROFILE, and the temp folder) point at a throwaway folder, so the
hub's ~/.ensemble, settings.json and ~/EnsembleProjects are that folder's, and
a hub a test starts as a subprocess inherits it. Nothing here writes the
person's own settings.json or projects folder, not even to put a value back:
a test once saved a temp folder as the live hub's projects folder, and the old
put-back restored that wrong value on every run after (P531).

What stays is the check: after each test, and once more at the end of the run,
the person's settings.json is compared with how it was when the run began (by
checksum) and their projects folder by listing; a change fails the test that
made it (or the first test of a class whose setUpClass made it), or the run,
and names it. Folders are never deleted here: a real project made during the
run has a project.json and is not counted.

Nor the project repo's git config (#455): git_env.isolate() strips the GIT_DIR
and other GIT_* a `git bisect run`, `git rebase -x` or a hook hands the run, and
gives git a global config of its own; the guard below fails a test that still
changed the repo's shared .git/config (core.bare, [user], ...) and puts it back
(or says it could not, and fails every test after it until it can).
"""
import atexit
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_env  # noqa: E402

_LEAKED = git_env.isolate()
_GIT_GUARD = git_env.ConfigGuard([
    git_env.common_config(git_env.ROOT),
    git_env.gitdir_config(_LEAKED.get("GIT_DIR")),
    *os.environ.get("ENSEMBLE_TEST_GUARD_GIT_CONFIG", "").split(os.pathsep),
])

REAL_HOME = Path.home()
SETTINGS = REAL_HOME / ".ensemble" / "settings.json"


def _checksum(path: Path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"unreadable: {e}"


def _real_roots() -> list:
    """The person's projects folders: the default one and the one their
    settings name (read only, never written)."""
    roots = [REAL_HOME / "EnsembleProjects"]
    try:
        saved = json.loads(SETTINGS.read_text(encoding="utf-8")).get("projectsRoot")
    except (OSError, ValueError, AttributeError):
        saved = None
    if isinstance(saved, str) and os.path.isabs(saved) and Path(saved) not in roots:
        roots.append(Path(saved))
    return roots


def _entries(root: Path) -> set:
    try:
        return {e.name for e in os.scandir(root)}
    except OSError:
        return set()


_SUM = _checksum(SETTINGS)
_ROOTS = _real_roots()
_SEEN = {root: _entries(root) for root in _ROOTS}

# P531: the run's own home, set before any test module imports the hub (the
# hub reads Path.home() at import). The temp folder is inside it, so a test's
# temp folder is a folder of the hub's (throwaway) home.
# The run's home is in a temp folder the hub knows as one (its folders are then
# a throwaway home's own): a TMPDIR elsewhere (a CI scratch folder) on POSIX
# gives way to /tmp.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import temp_folders  # noqa: E402

_BASE = tempfile.gettempdir()
if os.name != "nt" and os.path.isdir("/tmp") and not temp_folders.temp_folder_of(
        _BASE, home="", roots=temp_folders.POSIX_PLACES):
    _BASE = "/tmp"
TEST_HOME = Path(tempfile.mkdtemp(prefix="ens-home-", dir=_BASE)).resolve()
(TEST_HOME / "tmp").mkdir()
# A hub that has a settings file, as the person's has: with none the hub is new
# (dashboard._SETUP_FRESH_AT_BOOT) and its setup wizard covers every page.
(TEST_HOME / ".ensemble").mkdir()
(TEST_HOME / ".ensemble" / "settings.json").write_text("{}", encoding="utf-8")
for _key in ("HOME", "USERPROFILE"):
    os.environ[_key] = str(TEST_HOME)
for _key in ("TMPDIR", "TEMP", "TMP"):
    os.environ[_key] = str(TEST_HOME / "tmp")
tempfile.tempdir = None
atexit.register(shutil.rmtree, TEST_HOME, True)
assert Path.home() == TEST_HOME, "the run's home did not take"
assert "dashboard" not in sys.modules, "the hub was imported before the run had its own home"
# ENSEMBLE_FRONT_DOOR=1 runs the whole suite against the new front door (ED-500):
# the hubs a test makes in this process too, not only those started as a program.
if os.environ.get("ENSEMBLE_FRONT_DOOR") == "1":
    import dashboard  # noqa: E402
    import front_door  # noqa: E402
    _plain = dashboard.HubServer
    dashboard.HubServer = front_door.choose(_plain)
    assert dashboard.HubServer is not _plain, "the front door's packages are missing"
    # Most tests put the hub's Handler on a plain ThreadingHTTPServer: that is a
    # hub too, so it gets the front door. Any other server stays what it is.
    import http.server  # noqa: E402

    class _Served(http.server.ThreadingHTTPServer):
        def __new__(cls, address=None, handler=None, *args, **kwargs):
            if (cls is _Served and isinstance(handler, type)
                    and issubclass(handler, dashboard.Handler)):
                return dashboard.HubServer(address, handler, *args, **kwargs)
            return super().__new__(cls)

    http.server.ThreadingHTTPServer = dashboard.ThreadingHTTPServer = _Served


def _wrote_the_persons_hub() -> list:
    wrong = []
    global _SUM
    now = _checksum(SETTINGS)
    if now != _SUM:
        wrong.append(f"changed {SETTINGS} (checksum {_SUM} -> {now}; not put back)")
        _SUM = now
    for root, seen in _SEEN.items():
        made = sorted(n for n in _entries(root) - seen
                      if not (root / n / "project.json").exists())
        seen.update(made)
        if made:
            wrong.append(f"made {', '.join(made)} in {root}")
    return wrong


@pytest.fixture(autouse=True)
def _never_writes_the_persons_hub(request):
    yield
    wrong = _wrote_the_persons_hub()
    if wrong:
        pytest.fail(f"{request.node.nodeid} wrote the person's own hub: " + "; ".join(wrong)
                    + f". A test's home is {TEST_HOME}: use Path.home(), never a path to the"
                    " person's own, and start a hub of its own (never the one on 8765)",
                    pytrace=False)


@pytest.fixture(autouse=True)
def _never_writes_the_repos_git_config(request):
    yield
    wrong = _GIT_GUARD.check()
    if wrong:
        pytest.fail(f"{request.node.nodeid} wrote the project repo's git config: "
                    + "; ".join(wrong) + " - run git in a temp repo with git -C <tmp>, "
                    "git config --local", pytrace=False)


def pytest_sessionfinish(session, exitstatus):
    """A write after the last test's check (a tearDownClass, a module's cleanup)."""
    wrong = _wrote_the_persons_hub()
    if wrong:
        sys.stderr.write("\nERROR: the test run wrote the person's own hub: "
                         + "; ".join(wrong) + "\n")
        session.exitstatus = 1
    wrong = _GIT_GUARD.check()
    if wrong:
        sys.stderr.write("\nERROR: the test run wrote the project repo's git config: "
                         + "; ".join(wrong) + "\n")
        session.exitstatus = 1

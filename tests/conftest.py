"""A test never writes the person's own hub (#450).

A test that patched PROJECTS_ROOT but not SETTINGS_FILE once saved a temp
folder as the live hub's projects folder, and every project file link then
failed with a 403; another drew plan pictures into ~/EnsembleProjects/Project-N.
After each test this compares the person's settings.json projects folder and the
top of their projects folder with how they were when the run began: a change
fails the test that made it (or the first test of a class whose setUpClass made
it), puts the projects folder setting back, and names the new folders. Folders
are never deleted here: a real project made during the run has a project.json
and is not counted.

Nor the project repo's git config (#455): git_env.isolate() strips the GIT_DIR
and other GIT_* a `git bisect run`, `git rebase -x` or a hook hands the run, and
gives git a global config of its own; the guard below fails a test that still
changed the repo's shared .git/config (core.bare, [user], ...) and puts it back
(or says it could not, and fails every test after it until it can).
"""
import contextlib
import json
import os
import sys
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

SETTINGS = Path.home() / ".ensemble" / "settings.json"
_UNSET = object()


def _settings() -> dict:
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _root(saved) -> Path:
    if isinstance(saved, str) and os.path.isabs(saved):
        return Path(saved)
    return Path.home() / "EnsembleProjects"


def _folders(root: Path) -> set:
    try:
        return {e.name for e in os.scandir(root) if e.is_dir()}
    except OSError:
        return set()


_SAVED = _settings().get("projectsRoot", _UNSET)
_ROOT = _root(None if _SAVED is _UNSET else _SAVED)
_SEEN = _folders(_ROOT)


def _put_back() -> None:
    data = _settings()
    if _SAVED is _UNSET:
        data.pop("projectsRoot", None)
    else:
        data["projectsRoot"] = _SAVED
    tmp = SETTINGS.with_name(f"{SETTINGS.name}.{os.getpid()}.guard.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, SETTINGS)


@pytest.fixture(autouse=True)
def _never_writes_the_persons_hub(request):
    yield
    wrong = []
    now = _settings().get("projectsRoot", _UNSET)
    if now != _SAVED:
        wrong.append(f"saved projectsRoot={now if now is not _UNSET else None!r} in {SETTINGS}"
                     " (put back): patch dashboard.SETTINGS_FILE")
        with contextlib.suppress(OSError):
            _put_back()
    made = sorted(n for n in _folders(_ROOT) - _SEEN
                  if not (_ROOT / n / "project.json").exists())
    _SEEN.update(made)
    if made:
        wrong.append(f"made {', '.join(made)} in {_ROOT}: patch dashboard.PROJECTS_ROOT")
    if wrong:
        pytest.fail(f"{request.node.nodeid} wrote the person's own hub: " + "; ".join(wrong),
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
    wrong = _GIT_GUARD.check()
    if wrong:
        sys.stderr.write("\nERROR: the test run wrote the project repo's git config: "
                         + "; ".join(wrong) + "\n")
        session.exitstatus = 1

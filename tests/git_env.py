"""Tests never touch the project repo's git config (#455).

On 12-01 a ``git bisect run`` of tests/test_po_dock.py, started in a scratch
worktree of the project repo, exported ``GIT_DIR=<repo>/.git/worktrees/<wt>``
to the test. The test's ``git -C <tmp> init`` then re-initialised that gitdir
instead of <tmp> (git guesses "bare" for a GIT_DIR not ending in ``/.git``) and
its ``git config user.email t@example.com`` went to the same place: the repo's
shared ``.git/config`` got ``core.bare = true`` and a ``[user]`` of "t", and
every worktree's commits were authored as "t" from then on. ``git rebase -x``
and git hooks export GIT_DIR the same way.

``isolate()`` makes every git a test runs (its own helpers, the hub code it
calls, the hubs it starts) blind to the repo the run was started from:

- no ``GIT_DIR``, ``GIT_WORK_TREE``, ``GIT_INDEX_FILE``, ``GIT_CONFIG_*`` or any
  other ``GIT_*`` that points git at a repository or adds config, inherited
  from a bisect, a rebase, a hook or the hub;
- ``GIT_CONFIG_GLOBAL`` is a file of the run's own (a test identity, so a
  commit needs no ``git config user.*``), ``GIT_CONFIG_NOSYSTEM=1``;
- ``GIT_CEILING_DIRECTORIES`` holds the temp folder and the repo itself, so a
  git started in a folder below either that is not a repository fails instead
  of finding the repo above it.

``ConfigGuard`` is the check behind it (used by conftest.py): it remembers the
repo's shared config before each test and fails the test that changed it.
"""
import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which("git")
# GIT_* that only change how git talks to the person, never which repo or config.
KEEP = {"GIT_ASKPASS", "GIT_EDITOR", "GIT_PAGER", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT",
        "GIT_TERMINAL_PROMPT", "GIT_EXEC_PATH", "GIT_HTTP_USER_AGENT"}
IDENTITY = ("Ensemble test", "test@ensemble.invalid")
_STATE: dict = {}


def scrubbed(env=None) -> dict:
    """A copy of ``env`` (default os.environ) without the GIT_* that locate a repo or add config."""
    env = dict(os.environ if env is None else env)
    for key in list(env):
        if key.upper().startswith("GIT_") and key.upper() not in KEEP and not key.upper().startswith("GIT_TRACE"):
            env.pop(key)
    return env


def isolate(root=ROOT) -> dict:
    """Make every git this process and its children run isolated; returns the GIT_* removed.

    Idempotent: a second call keeps the first call's global config file."""
    removed = {k: v for k, v in os.environ.items() if k not in scrubbed({k: v})}
    if "global" not in _STATE:
        folder = tempfile.mkdtemp(prefix="ensemble-git-")
        atexit.register(shutil.rmtree, folder, True)
        cfg = Path(folder) / "gitconfig"
        cfg.write_text(f"[user]\n\tname = {IDENTITY[0]}\n\temail = {IDENTITY[1]}\n", encoding="utf-8")
        _STATE["global"] = str(cfg)
    for key in removed:
        os.environ.pop(key, None)
    ceilings = [os.path.realpath(tempfile.gettempdir())]
    if root:
        ceilings.append(os.path.realpath(root))
    os.environ.update({
        "GIT_CONFIG_GLOBAL": _STATE["global"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": os.pathsep.join(dict.fromkeys(ceilings)),
    })
    _STATE.setdefault("removed", removed)
    return removed


def common_config(folder, env=None):
    """The shared ``config`` file of the repository ``folder`` is in (a worktree's
    is its main repo's), or None outside a repository."""
    if not GIT or not folder:
        return None
    env = scrubbed(env)
    env.pop("GIT_CEILING_DIRECTORIES", None)
    try:
        out = subprocess.run([GIT, "-C", str(folder), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             capture_output=True, text=True, encoding="utf-8", env=env, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    path = (out.stdout or "").strip()
    return Path(path) / "config" if out.returncode == 0 and path else None


def gitdir_config(gitdir):
    """The shared ``config`` of a GIT_DIR value (a worktree's gitdir names its common dir)."""
    if not gitdir:
        return None
    d = Path(gitdir)
    try:
        common = (d / "commondir").read_text(encoding="utf-8").strip()
        d = (d / common) if not os.path.isabs(common) else Path(common)
    except OSError:
        pass
    return Path(os.path.realpath(d)) / "config"


def _entries(path: Path) -> dict:
    """{key: [values]} of a config file, read with git itself; {} when it can't be read."""
    if not GIT:
        return {}
    try:
        out = subprocess.run([GIT, "config", "-f", str(path), "--list", "-z"], capture_output=True,
                             env=scrubbed(), timeout=30)
    except (OSError, subprocess.SubprocessError):
        return {}
    got: dict = {}
    for item in out.stdout.decode("utf-8", "replace").split("\0"):
        if item:
            key, _, value = item.partition("\n")
            got.setdefault(key, []).append(value)
    return got


def _watched(key: str) -> bool:
    # branch.<name>.* is written by any worktree's ordinary `git push -u`,
    # `git branch -u` or `git worktree add -b --track`, including other tasks'
    # sessions running beside the tests: not a test's doing.
    return not key.startswith("branch.")


class ConfigGuard:
    """Remembers some git config files and tells what a test changed in them."""

    def __init__(self, paths):
        self.files = {}
        for p in paths:
            if p and Path(p).is_file():
                self.files.setdefault(Path(os.path.realpath(p)), None)
        for p in self.files:
            self.files[p] = self._read(p)

    @staticmethod
    def _read(path):
        try:
            data = path.read_bytes()
        except OSError:
            return (None, {})
        return (data, _entries(path))

    def check(self) -> list:
        """What changed since the last check, as lines; each changed watched key is
        put back as it was. Unwatched changes (branch.*) are taken as the new baseline."""
        wrong = []
        for path, (data, before) in list(self.files.items()):
            try:
                now = path.read_bytes()
            except OSError:
                now = None
            if now == data:
                continue
            after = _entries(path) if now is not None else {}
            changed = sorted(k for k in set(before) | set(after)
                             if _watched(k) and before.get(k) != after.get(k))
            for key in changed:
                old, new = before.get(key), after.get(key)
                wrong.append(f"{path}: {key} " + (f"{old} -> {new}" if old and new else
                                                    f"added {new}" if new else f"removed {old}"))
            if changed and now is not None:
                self._put_back(path, before, changed)
            self.files[path] = self._read(path)
        return wrong

    @staticmethod
    def _put_back(path, before, keys):
        env = scrubbed()
        for key in keys:
            subprocess.run([GIT, "config", "-f", str(path), "--unset-all", key],
                           capture_output=True, env=env, timeout=30)
            for value in before.get(key) or ():
                subprocess.run([GIT, "config", "-f", str(path), "--add", key, value],
                               capture_output=True, env=env, timeout=30)

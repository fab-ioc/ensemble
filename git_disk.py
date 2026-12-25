"""What the disk under a git repository really does, whatever its config says.

``git init`` asks the disk once and writes the answers down (``core.ignorecase``,
``core.filemode``). A repository copied to another disk, a Windows one to Linux
say, keeps the old answers. With ``ignorecase`` wrongly true, ``git add`` stops
at two new names that differ only in capitals, and leaves out without a word
the second of them when the first is known already; wrongly false, both names
take the content of the one file there is. With ``filemode`` wrongly false, no
file is recorded as executable.

The disk is asked, never the system's name: a Mac or Windows folder can be
either, and so can a mounted one.
"""
from __future__ import annotations

import os
import stat
from typing import Callable

# git config file -> ((its mtime, its size), the disk's answer) when they agreed,
# so that an unchanged repository costs a few file lookups and no git.
_AGREED: dict[str, tuple] = {}


def ignores_case(folder, name: str) -> bool | None:
    """Whether ``folder`` takes ``name``, an entry it holds, in other capitals
    for the same entry; None when that cannot be told. Nothing is written."""
    folder, other = str(folder), name.swapcase()
    try:
        os.lstat(os.path.join(folder, name))
        try:
            os.lstat(os.path.join(folder, other))
        except FileNotFoundError:
            return False
        # Found: the same entry, unless the folder really holds both.
        return not {name, other} <= set(os.listdir(folder))
    except OSError:
        return None


def fix_ignorecase(git: Callable, folder, git_dir_name: str) -> str:
    """Make ``core.ignorecase`` of the repository in ``folder``/``git_dir_name``
    say what the disk does. ``git(*args)`` runs git on that repository. Writes
    only when it differs; returns what was done or went wrong, "" for nothing."""
    disk = ignores_case(folder, git_dir_name)
    if disk is None:
        return ""
    config = os.path.join(str(folder), git_dir_name, "config")

    def seen():
        try:
            st = os.stat(config)
        except OSError:                 # .git is a file: the config is elsewhere
            return None
        return (st.st_mtime_ns, st.st_size), disk

    now = seen()
    if now and _AGREED.get(config) == now:
        return ""
    # Not --local: a person's global setting counts too. Unset means false.
    r = git("config", "--type=bool", "--get", "core.ignorecase")
    note = ""
    if ((r.stdout or "").strip() == "true") != disk:
        want = "true" if disk else "false"
        w = git("config", "--local", "--replace-all", "core.ignorecase", want)
        if w.returncode != 0:
            return "core.ignorecase not corrected: " + (w.stderr or "").strip()[:200]
        note = f"core.ignorecase set to {want}, as the disk is"
        now = seen()
    if now:
        _AGREED[config] = now
    return note


def keeps_exec_bit(path) -> bool | None:
    """Whether the disk remembers that ``path``, a file of ours, is executable;
    None when that cannot be told. Asked as ``git init`` does: the mark is
    flipped and put back, the content and its time stay."""
    try:
        before = stat.S_IMODE(os.stat(path).st_mode)
        try:
            os.chmod(path, before ^ stat.S_IXUSR)
            return stat.S_IMODE(os.stat(path).st_mode) == before ^ stat.S_IXUSR
        finally:
            os.chmod(path, before)
    except OSError:
        return None

"""Leftover git lock files: which are left behind, and which may be cleared.

A git that is killed (SIGKILL, TerminateProcess, a power cut) cannot remove the
``*.lock`` it holds, and every later git that needs it stops at "File exists".
:func:`clear` removes such a lock from a repository the caller owns, only when
all of this holds:

- it is a plain file and older than any run of the caller could be;
- no git process works in the repository, whoever started it;
- no git process we cannot place (another user's; on Windows any, as a
  process's folder cannot be read; on a Mac any in another folder, as its
  GIT_DIR cannot) was already running when the lock was last
  written: one started later cannot hold it.

Anything that cannot be found out counts as "in use": the lock stays and the
caller is told why.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import peer_process

CLOCK_SLACK_S = 300     # how far a process's start time and a file's time may disagree
_NAMES = ("index.lock", "HEAD.lock", "config.lock", "packed-refs.lock")
_REFS = ("refs/heads", "refs/remotes")


def locks(root: Path) -> list[Path]:
    """The lock files in ``root``'s own .git folder that stop a backup."""
    git = Path(root) / ".git"
    if git.is_symlink() or not git.is_dir():        # a worktree or a link: not ours to clear
        return []
    out = [git / n for n in _NAMES]
    for ref in _REFS:
        out += (git / ref).rglob("*.lock")
    return [p for p in out if os.path.lexists(p)]


def _seconds(etime: str) -> int | None:
    """ps's elapsed time, ``[[dd-]hh:]mm:ss``, in seconds."""
    days, _, rest = etime.strip().rpartition("-")
    try:
        n = 0
        for part in rest.split(":"):
            n = n * 60 + int(part)
        return n + 86400 * int(days or 0)
    except ValueError:
        return None


def _started(pid: int) -> float | None:
    """When ``pid`` started (epoch seconds), None when it cannot be read."""
    if sys.platform == "win32":
        from backends.windows import WindowsBackend         # noqa: PLC0415
        return WindowsBackend.process_started(None, pid)
    n = _seconds(_ps(pid, "etime="))
    return None if n is None else time.time() - n


def _ps(pid: int, field: str) -> str:
    try:
        return subprocess.run(["ps", "-ww", "-o", field, "-p", str(pid)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=20).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _cwd(pid: int) -> str:
    """The folder ``pid`` works in; "" when it cannot be read."""
    if sys.platform == "win32":
        return ""
    if sys.platform.startswith("linux"):
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return ""
    try:
        out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=20).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return ""
    return next((ln[1:] for ln in out.splitlines() if ln.startswith("n/")), "")


def _names_a_git_dir(pid: int) -> bool:
    """Whether ``pid`` was, or may have been, told its repository apart from
    its folder (--git-dir, GIT_DIR and the like), so its folder says nothing.
    True where that cannot be read: off Linux, the environment never can."""
    args = _ps(pid, "args=")
    if not args.strip() or "--git-dir" in args or not sys.platform.startswith("linux"):
        return True
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return True
    return any(v.startswith((b"GIT_DIR=", b"GIT_COMMON_DIR=", b"GIT_INDEX_FILE=")) for v in env)


def _git_folder(folder: str) -> str | None:
    """The git folder a git working in ``folder`` keeps its refs in: the
    nearest .git at or above it, or for a linked worktree (whose .git is a
    file) the one it shares. "" outside any repository, None when unknown."""
    p = Path(folder)
    dot = next((d / ".git" for d in (p, *p.parents) if os.path.lexists(d / ".git")), None)
    if dot is None:
        return ""
    if dot.is_dir():
        return os.path.realpath(dot)
    try:
        line = dot.read_text(encoding="utf-8").strip()
        if not line.startswith("gitdir:"):
            return None
        own = dot.parent / line[len("gitdir:"):].strip()
        if not own.is_dir():
            return None
        common = own / "commondir"
        return os.path.realpath(own / common.read_text(encoding="utf-8").strip() if common.exists() else own)
    except (OSError, ValueError):
        return None


def in_use(root: Path, since: float) -> str:
    """Why a lock last written at ``since`` may belong to a live git; "" when
    it cannot."""
    try:
        gits = [pid for pid, (_, name) in peer_process.processes().items()
                if name.lower() == "git" or name.lower().startswith("git-")]
    except Exception as e:      # noqa: BLE001 — no list of processes: in doubt, leave the lock
        return f"the running processes could not be listed ({str(e)[:80]})"
    ours = os.path.realpath(Path(root) / ".git")
    for pid in gits:
        cwd = _cwd(pid)
        if cwd:
            theirs = _git_folder(cwd)
            if theirs == ours:
                return f"a git process is working there (pid {pid})"
            if theirs is not None and not _names_a_git_dir(pid):
                continue
        # Its start decides. A clock put forward by more than CLOCK_SLACK_S after
        # the lock was written could make it look younger than it is.
        started = _started(pid)
        if started is None and not _running(pid):
            continue                                # it ended while we looked
        if started is None or started <= since + CLOCK_SLACK_S:
            return f"a git process that may be using it is running (pid {pid})"
    return ""


def _running(pid: int) -> bool:
    try:
        return pid in peer_process.processes()
    except Exception:           # noqa: BLE001 — in doubt, it runs
        return True


def clear(root: Path, min_age_s: float) -> tuple[list[str], list[str]]:
    """Remove ``root``'s leftover locks. (cleared, left): one line each, a
    left one with the reason."""
    cleared, left = [], []
    for p in locks(root):
        name = p.relative_to(Path(root) / ".git").as_posix()
        try:
            was = p.lstat()
            age = time.time() - was.st_mtime
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(was.st_mtime))
            if not stat.S_ISREG(was.st_mode):
                why = "it is not a plain file"
            elif age < min_age_s:
                why = f"it is not yet {round(min_age_s / 60)} minutes old"
            else:
                why = in_use(root, was.st_mtime)
            if not why:
                # Someone may have removed it by hand and started a git since.
                now = p.lstat()
                if (now.st_ino, now.st_mtime_ns, now.st_size) == (was.st_ino, was.st_mtime_ns, was.st_size):
                    p.unlink()
                    cleared.append(f"{name} of {when}")
                    continue
                why = "it has just changed"
            left.append(f"{name} of {when}: {why}")
        except FileNotFoundError:
            continue                                # its git finished meanwhile
        except OSError as e:
            left.append(f"{name}: {e}")
    return cleared, left

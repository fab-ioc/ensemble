"""Periodic git backup of the user's projects root (PROJECTS_ROOT).

The app owns the repo: it initialises it on first run, exports each task's chat
history into the task folder, then commits and pushes on a schedule (default
hourly, configurable) or on demand.

Security: only the remote URL is stored (in settings). Credentials are NEVER
stored or handled here — authentication comes from the machine's git credential
helper or SSH key. Room bearer tokens live in ~/.ensemble and are never exported.

Decoupled from dashboard.py: callers pass a config getter and an export hook, so
this module has no import-time dependency on the server.
"""
from __future__ import annotations

import json
import os
import subprocess
import copies
import threading
import time
from pathlib import Path

import durable
import fslinks
import git_disk
import git_lock

# Windows: never a console window for the git the hub runs (a console-less
# host, pythonw.exe, would otherwise open one per call and steal the focus).
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# How long one git step that walks every file (add, status, commit) may take.
# Measured: 18,000 new files, 1.8 GB, are added in 45 s from a local disk, about
# 40 MB/s, so an hour takes in over 100 GB there, or 14 GB on a disk ten times
# slower. The old limit, 120 s, was reached at about 5 GB.
LONG_S = 3600
STOP_GRACE_S = 30       # a git asked to stop gets this long to clean up after itself
# Older than any step above could be: a lock of this age is no running backup's.
LOCK_AGE_S = LONG_S + 1800

FAIL_RUNS = 3           # told once a backup has failed this many runs in a row ...
FAIL_S = 3 * 3600       # ... and for this long
AGAIN_S = 24 * 3600     # told again this often while it lasts

_OWN_EMAIL = "backup@ensemble.local"

_LOCK = copies.Lock("backup", long=True)
_STATE = {
    "running": False,
    "by": "",              # the copy of the hub that runs it ("" alone)
    "lastRun": 0.0,        # epoch of the last attempt
    "lastOk": None,        # True/False/None (never ran)
    "lastMsg": "",
    "nextRun": 0.0,        # epoch of the next scheduled attempt (0 = disabled)
    "lastGood": 0.0,       # epoch of the last run that went well (0 = none known)
}
# What survives a hub restart, in the file configure() names: the last run and
# the last good one, the failures in a row and when the person or PO was told.
_KEPT = ("lastRun", "lastOk", "lastMsg", "lastGood")
_HISTORY: dict = {}        # fails, failingSince, toldAt, notice (the teller's own record)
copies.share("backup.state", _LOCK, _STATE)
copies.share("backup.history", _LOCK, _HISTORY)
_FILE: Path | None = None
_TELL = None


def configure(state_file: Path, tell=None) -> None:
    """Keep the backup's history in ``state_file`` and read what it holds.
    ``tell(kind, text, record, plain) -> bool`` tells someone that the backup
    keeps failing (``down``, ``again``) or works again (``up``); True when told.
    ``text`` is for the PO who works on Ensemble, ``plain`` for a person."""
    global _FILE, _TELL
    _FILE, _TELL = Path(state_file), tell
    if not copies.lead():
        return                  # the copy that backs up has read it, and shares it
    kept = durable.read_json(_FILE)
    kept = kept if isinstance(kept, dict) else {}
    past = kept.get("history") if isinstance(kept.get("history"), dict) else {}

    def number(v) -> bool:
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    # A value of another kind (a file edited by hand) is as good as none.
    good = {"lastRun": number, "lastGood": number, "lastMsg": lambda v: isinstance(v, str),
            "lastOk": lambda v: v is None or isinstance(v, bool)}
    _STATE.update({k: kept[k] for k in _KEPT if k in kept and good[k](kept[k])})
    _HISTORY.clear()
    _HISTORY.update({k: past[k] for k in ("fails", "failingSince", "toldAt") if number(past.get(k))})
    if isinstance(past.get("notice"), dict):
        _HISTORY["notice"] = past["notice"]


def _when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def last_good_text() -> str:
    good = _STATE["lastGood"]
    return f"last good backup: {_when(good)}" if good else "no good backup yet"


def _record(result: dict, now: float) -> None:
    """Note how a run ended, tell what is due and save it. Never raises."""
    h = _HISTORY
    _STATE["lastOk"], _STATE["lastMsg"] = result["ok"], result["msg"]
    kind = ""
    if result["ok"]:
        _STATE["lastGood"] = now
        h.update(fails=0, failingSince=0)
        if h.get("toldAt"):
            kind, text = "up", f"The hourly backup of the projects folder works again ({_when(now)})."
            plain = f"Your projects are being backed up again. Last backup: {_when(now)}."
    else:
        h["fails"] = int(h.get("fails") or 0) + 1
        h["failingSince"] = h.get("failingSince") or _STATE["lastRun"]
        told = h.get("toldAt") or 0
        if h["fails"] >= FAIL_RUNS and now - h["failingSince"] >= FAIL_S and now - told >= AGAIN_S:
            kind = "again" if told else "down"
            text = (f"The backup of the projects folder has failed since {_when(h['failingSince'])}, "
                    f"{h['fails']} runs in a row; {last_good_text()}. The last run said: {result['msg'][:400]}")
            good = _STATE["lastGood"]
            plain = ((f"Your projects have not been backed up since {_when(good)}." if good
                      else "Your projects have not been backed up yet.")
                     + " The files themselves are not affected, and Ensemble keeps trying. If this goes on, "
                       f"ask the PO in this chat to look into it.\n\nTechnical detail: {result['msg'][:400]}")
    if kind and _TELL is not None:
        try:
            # Not told (no one to tell, a chat that could not be written): due again next run.
            if _TELL(kind, text, h.setdefault("notice", {}), plain):
                h["toldAt"] = 0 if kind == "up" else now
        except Exception as e:                      # telling must never sink the backup
            print(f"[backup] the {kind} notice was not posted: {e!r}", flush=True)
    if _FILE is not None:
        try:
            durable.write_text(_FILE, json.dumps({**{k: _STATE[k] for k in _KEPT}, "history": h}, indent=2))
        except (OSError, TypeError, ValueError) as e:
            print(f"[backup] its history was not saved: {e!r}", flush=True)

GITIGNORE = """# Projects backup — managed by the app.
# Code the agents cloned lives under <task>/repo/ and is recoverable from its
# own remote, so it is not duplicated here.
**/repo/
# Machine junk
__pycache__/
*.pyc
.DS_Store
Thumbs.db
node_modules/
.venv/
"""

MIN_INTERVAL_MIN = 5

# Kept out of the backup whatever the .gitignore says (the user may have edited
# theirs): a documents project's own file history (history.py) is a git
# database of the same files the backup already carries.
# Agent and hub state that a throwaway test hub leaves inside a task folder
# (a scratch home with .claude/, AppData/) is not project content either, and
# its paths run past Windows' 260 characters.
LOCAL_EXCLUDES = ("**/.history/", "**/.claude/", "**/.codex/", "**/.ensemble/", "**/AppData/",
                  "**/.local/")
# Folders never walked when looking for nested repositories (excluded, ignored
# or huge by design).
_NO_WALK = {".git", ".history", ".claude", ".codex", ".ensemble", "AppData", ".local", "repo",
            "node_modules", "__pycache__", ".venv"}
# A file above this is not a document: a build, a binary, a market-data
# capture. GitHub refuses files over 100 MB and warns from 50.
MAX_FILE_MB = 20
# What GitHub refuses. A commit that holds a larger file can never be pushed,
# nor can any commit after it, so with a remote it is not made.
REFUSED_MB = 100
# Characters of paths on one git command line. Windows takes 32,767 in all, and
# counts a character outside the basic plane (an emoji) twice.
ARGS_MAX = 15_000


def _exclude_pattern(rel: str) -> str:
    """One anchored .git/info/exclude line for a path relative to the root. A
    line break in a name cannot be written there, and would make a second,
    unanchored line: any control character stands for it."""
    out = "".join("[[:cntrl:]]" if ch in "\r\n" else "\\" + ch if ch in "\\[]*?#!" else ch for ch in rel)
    bare = out.rstrip(" ")                          # git drops trailing spaces that are not escaped
    return "/" + bare + "\\ " * (len(out) - len(bare))


def scan(root: Path, max_file_mb: int | None = None) -> tuple[list[str], list[str], list[str]]:
    """Walk ``root`` and return ``(nested, oversize, links)``: git repositories
    below it (a folder with its own .git), files above ``max_file_mb`` and
    links (symlinks, junctions, mount points), all as slash-separated paths
    relative to root, at every depth (a limit of 8 folders let 34 GB of run data
    through). ``git add -A`` fails on a repo that has no commit yet and
    records a useless pointer for one that has, so the backup keeps them out; a
    task's code lives in its own remote anyway. git for Windows walks into a
    junction and adds what it points to (a test home linked to the real one,
    its repositories, its large files), so a link is kept out too and never
    walked (#285): what it points to is backed up where it lives, if at all."""
    nested: list[str] = []
    oversize: list[str] = []
    links: list[str] = []
    root_s = str(root)
    cap = (MAX_FILE_MB if max_file_mb is None else max_file_mb) * 1024 * 1024
    for cur, dirs, files in os.walk(root_s):
        rel = os.path.relpath(cur, root_s)
        at = "" if rel == "." else rel.replace(os.sep, "/") + "/"
        if at and (".git" in dirs or ".git" in files):
            nested.append(at[:-1])
            dirs[:] = []
            continue
        # os.walk goes into a junction: each name is asked first.
        here = {n for n in dirs + files if fslinks.is_link(os.path.join(cur, n))}
        links += sorted(at + n for n in here)
        dirs[:] = [d for d in dirs if d not in _NO_WALK and d not in here]
        for f in files:
            if f in here:
                continue
            try:
                if os.path.getsize(os.path.join(cur, f)) > cap:
                    oversize.append(at + f)
            except OSError:
                pass
    return nested, oversize, links


def nested_repos(root: Path) -> list[str]:
    return scan(root)[0]


def _add_excludes(root: Path, lines: list[str]) -> str | None:
    """Append the lines missing from .git/info/exclude; the error text if any."""
    ex = root / ".git" / "info" / "exclude"
    try:
        # surrogateescape: a file name on Linux need not be UTF-8.
        have = ex.read_text(encoding="utf-8", errors="surrogateescape") if ex.is_file() else ""
        # Only at line ends: splitlines() also cuts at characters a name may hold.
        known = set(have.split("\n"))
        missing = [p for p in lines if p not in known]
        if missing:
            ex.parent.mkdir(parents=True, exist_ok=True)
            ex.write_text(have + ("" if not have or have.endswith("\n") else "\n")
                          + "\n".join(missing) + "\n", encoding="utf-8", errors="surrogateescape")
    except OSError as e:
        return f"exclude not written: {e}"
    return None


def _git(root: Path, *args: str, timeout: float = 120, stdin: str | None = None,
         errors: str = "replace") -> subprocess.CompletedProcess:
    """Run git in ``root``. One that passes ``timeout`` is asked to stop, so
    that it removes its lock files, and killed only when it does not (Windows
    can only kill; git_lock clears what that leaves)."""
    # utf-8 + errors=replace: on Windows the default cp1252 decode fails silently
    # inside subprocess's reader thread and yields stdout=None.
    cmd = ["git", "-C", str(root), *args]
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors=errors, creationflags=_NO_WINDOW)
    try:
        out, err = p.communicate(stdin, timeout=timeout)
    except BaseException:
        p.terminate()
        try:
            p.communicate(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.communicate(timeout=10)
            except subprocess.TimeoutExpired:       # a child of git still holds the pipes
                pass
        raise
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _staged(root: Path) -> list[tuple[str, str, int]]:
    """``(status, path, bytes)`` of what the next commit would add (``A``) or
    change, as git holds it; a repository's pointer counts as -1 bytes. Raises
    OSError when git cannot say."""
    d = _git(root, "diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames", "--no-color",
             "--ignore-submodules=none", timeout=LONG_S, errors="surrogateescape")
    if d.returncode != 0:
        raise OSError("git diff failed: " + (d.stderr or "").strip()[:200])
    parts = (d.stdout or "").split("\0")
    found = []                                      # (status, path, mode, object)
    for head, path in zip(parts[::2], parts[1::2]):
        _old, mode, _was, obj, status = head.split(" ")
        if status in ("A", "M", "T"):
            found.append((status, path, mode, obj))
    blobs = sorted({obj for _s, _p, mode, obj in found if mode != "160000"})
    if not blobs:
        return [(s, p, -1) for s, p, _m, _o in found]
    c = _git(root, "cat-file", "--batch-check=%(objectname) %(objectsize)", timeout=LONG_S,
             stdin="\n".join(blobs) + "\n")
    if c.returncode != 0:
        raise OSError("git cat-file failed: " + (c.stderr or "").strip()[:200])
    size = dict(line.split(" ", 1) for line in c.stdout.splitlines())
    if not all(size.get(obj, "").isdigit() for obj in blobs):
        raise OSError("git cannot read a file that is about to be committed")
    return [(s, p, -1 if mode == "160000" else int(size[obj])) for s, p, mode, obj in found]


def _batches(paths: list[str]) -> list[list[str]]:
    """``paths`` in runs that fit one command line each."""
    out: list[list[str]] = []
    room = 0
    for p in paths:
        need = len(p) + 3                           # a space and two quotes
        if need > room:
            out.append([])
            room = ARGS_MAX
        out[-1].append(p)
        room -= need
    return out


def _untrack(root: Path, paths: list[str]) -> str:
    """Take ``paths`` out of the index; the files stay. The error text if any."""
    for batch in _batches(paths):
        # Literal: a name with * or ? must not match other paths. -f: git else
        # refuses one whose staged content is neither the file's nor HEAD's.
        rm = _git(root, "--literal-pathspecs", "rm", "-r", "-f", "--cached", "-q", "--ignore-unmatch", "--",
                  *batch, timeout=LONG_S)
        if rm.returncode != 0:
            return (rm.stderr or "").strip()[:200] or "git rm failed"
    return ""


def _unstage_kept_out(root: Path) -> list[tuple[str, int]]:
    """Take out of the index what is staged, in no commit yet, and to be kept
    out: files over the limit and pointers to nested repositories. An exclude
    line does not do that. Returns what went. Raises OSError on failure."""
    cap = MAX_FILE_MB * 1024 * 1024
    out = [(p, n) for s, p, n in _staged(root) if s == "A" and (n < 0 or n > cap)]
    err = _untrack(root, [p for p, _n in out])
    if err:
        raise OSError("not taken out of the index: " + err)
    return out


def _is_own(root: Path) -> bool:
    """Whether ``root``'s repository is the backup's: it made it (the mark
    ensure_repo leaves) or has committed to it before."""
    if (_git(root, "config", "--local", "--get", "ensemble.backup").stdout or "").strip() == "true":
        return True
    r = _git(root, "log", "-1", "--format=%H", "--fixed-strings", f"--author={_OWN_EMAIL}")
    return r.returncode == 0 and bool((r.stdout or "").strip())


def _clear_locks(root: Path) -> tuple[str, str]:
    """(what was cleared, what was left and why) of the leftover locks."""
    if not git_lock.locks(root):
        return "", ""
    if not _is_own(root):
        return "", "a git lock is in the way, and this repository was not made by the backup"
    cleared, left = git_lock.clear(root, LOCK_AGE_S)
    return ("cleared a leftover git lock (" + ", ".join(cleared) + ")" if cleared else "",
            "a git lock is in the way (" + "; ".join(left) + ")" if left else "")


def ensure_repo(root: Path, remote: str = "") -> dict:
    """Make ``root`` a git repo with our .gitignore and (optionally) ``origin``.
    Idempotent. Returns {ok, notes[]}."""
    notes: list[str] = []
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "notes": [f"cannot create {root}: {e}"]}
    if not (root / ".git").exists():
        r = _git(root, "init", "-b", "main")
        if r.returncode != 0:                      # older git without -b
            r = _git(root, "init")
        if r.returncode != 0:
            return {"ok": False, "notes": ["git init failed: " + (r.stderr or "").strip()[:200]]}
        _git(root, "config", "ensemble.backup", "true")     # ours: its leftover locks may be cleared
        notes.append("initialised repo")
    err = _add_excludes(root, list(LOCAL_EXCLUDES))
    if err:
        notes.append(err)
    if os.name == "nt":
        # A task folder's name plus a file deep inside it passes 260 characters;
        # without this git add stops at "Filename too long".
        _git(root, "config", "core.longpaths", "true")
    # In a repository the person made too: it is a fact about the disk, not a
    # choice, and a wrong one keeps files out of the backup.
    note = git_disk.fix_ignorecase(lambda *args: _git(root, *args), root, ".git")
    if note:
        notes.append(note)
    gi = root / ".gitignore"
    if not gi.exists():
        try:
            gi.write_text(GITIGNORE, encoding="utf-8")
            notes.append("wrote .gitignore")
        except OSError as e:
            notes.append(f".gitignore not written: {e}")
    remote = (remote or "").strip()
    if remote:
        cur = _git(root, "remote", "get-url", "origin")
        if cur.returncode != 0:
            _git(root, "remote", "add", "origin", remote)
            notes.append("origin added")
        elif (cur.stdout or "").strip() != remote:
            _git(root, "remote", "set-url", "origin", remote)
            notes.append("origin updated")
    return {"ok": True, "notes": notes}


def run_backup(root: Path, remote: str = "", export_hook=None) -> dict:
    """Export chats (via hook), stage everything, commit if changed, push if a
    remote is configured. Never raises; returns {ok, msg, committed, pushed,
    exported}. Serialised — a second caller while one runs is told so."""
    if not _LOCK.acquire(blocking=False):
        return {"ok": False, "msg": "a backup is already running", "committed": False,
                "pushed": False, "exported": 0}
    _STATE.update(running=True, by=copies.me())
    _STATE["lastRun"] = time.time()
    result = {"ok": False, "msg": "", "committed": False, "pushed": False, "exported": 0,
              "skipped": 0}
    try:
        cleared, in_the_way = _clear_locks(root)
        result["msg"] = "".join(note + "; " for note in (cleared, in_the_way) if note)
        er = ensure_repo(root, remote)
        if not er["ok"]:
            result["msg"] += "; ".join(er["notes"])
            return result
        if export_hook is not None:
            try:
                result["exported"] = int(export_hook() or 0)
            except Exception as e:                    # the hook must never sink the backup
                result["msg"] += f"chat export error: {str(e)[:120]}; "
        nested, oversize, links = scan(root)
        if nested or oversize or links:
            # A link's line has no trailing slash: git keeps a symlink as a
            # file, and a folder-only pattern would not match it.
            err = _add_excludes(root, [_exclude_pattern(n) + "/" for n in nested]
                                + [_exclude_pattern(f) for f in oversize + links])
            if err:
                result["msg"] += err + "; "
        # What an earlier backup took in through a link (a folder replaced by
        # one) leaves the index too; the files themselves stay where they are.
        err = _untrack(root, links)
        if err:
            # add -A would stage what is behind the link: no backup this time.
            result["msg"] += "links not taken out of the index: " + err
            return result
        # Staged by a run that was cut off, or before the limit saw it. Here, so
        # that add does not read a large file again only for it to go.
        _unstage_kept_out(root)
        # Said to this add only, not written: a person may have turned it off
        # in a repository of their own, for their own git.
        keeps = git_disk.keeps_exec_bit(root / ".git" / "config")
        disk = [] if keeps is None else ["-c", f"core.filemode={'true' if keeps else 'false'}"]
        disk += git_disk.case_option(root, ".git")      # the config may not have been writable
        add = _git(root, *disk, "add", "-A", timeout=LONG_S)
        if add.returncode != 0:
            result["msg"] += "git add failed: " + (add.stderr or "").strip()[:200]
            return result
        # What the scan did not see: a file that grew since, a path too long
        # for it on Windows. Excluded too, or every run would add it again.
        late = _unstage_kept_out(root)
        if late:
            err = _add_excludes(root, [_exclude_pattern(p) + ("/" if n < 0 else "") for p, n in late])
            if err:
                result["msg"] += err + "; "
        result["skipped"] = len(nested) + len(oversize) + len(late)
        # Only a file that is in the backup already can still be this large. It
        # is the remote that refuses it: without one the backup goes on.
        remote = (remote or "").strip()
        refused = [(p, n) for _s, p, n in _staged(root) if n > REFUSED_MB * 1024 * 1024] if remote else []
        if refused:
            result["msg"] += (f"nothing committed: GitHub refuses a file over {REFUSED_MB} MB, and these are: "
                              + ", ".join(f"{p.encode('utf-8', 'replace').decode()} ({n / 1024 / 1024:.0f} MB)"
                                          for p, n in refused[:3])
                              + (f" and {len(refused) - 3} more" if len(refused) > 3 else "")
                              + ". Make it smaller or move it out of the projects folder")
            return result
        # Asked of the index, not of status: that also lists what is not staged
        # (files changed inside a committed pointer's repository, a file written
        # since the add), and a commit of nothing fails.
        new = _git(root, "diff", "--cached", "--quiet", "--ignore-submodules=none", timeout=LONG_S)
        if new.returncode not in (0, 1):
            result["msg"] += "git diff failed: " + (new.stderr or "").strip()[:200]
            return result
        if new.returncode == 1:
            ts = time.strftime("%Y-%m-%d %H:%M")
            c = _git(root, "-c", "user.name=Ensemble Backup", "-c", f"user.email={_OWN_EMAIL}",
                     "commit", "-q", "-m", f"Backup {ts}", timeout=LONG_S)
            if c.returncode != 0:
                result["msg"] += "commit failed: " + ((c.stderr or "").strip() or (c.stdout or "").strip())[:200]
                return result
            result["committed"] = True
        if remote:
            p = _git(root, "push", "-u", "origin", "HEAD", timeout=1800)
            if p.returncode != 0:
                result["msg"] += "push failed: " + (p.stderr or "").strip()[:300]
                return result
            result["pushed"] = True
        result["ok"] = True
        result["msg"] += ("committed" if result["committed"] else "nothing new") \
            + ("; pushed" if result["pushed"] else ("; no remote configured" if not remote else "")) \
            + f"; {result['exported']} chat(s) exported" \
            + (f"; {result['skipped']} nested repo(s) or file(s) over {MAX_FILE_MB} MB left out"
               if result.get("skipped") else "") \
            + (f"; {len(links)} link(s) left out" if links else "")
        return result
    except (OSError, subprocess.SubprocessError) as e:
        result["msg"] += f"error: {str(e)[:200]}"
        return result
    finally:
        try:
            _record(result, time.time())
        finally:
            _STATE["running"] = False
            _LOCK.release()


def _running() -> bool:
    """A copy of the hub that ended during a backup is not running one."""
    return _STATE["running"] and (not _STATE["by"] or copies.lives(_STATE["by"]))


def status() -> dict:
    return {**{k: v for k, v in _STATE.items() if k != "by"}, "running": _running(),
            "lastGoodText": last_good_text()}


def start_scheduler(get_config, export_hook=None, first_delay_s: int = 120) -> None:
    """Background loop. ``get_config()`` -> (root: Path, remote: str,
    interval_min: int, enabled: bool), re-read every tick so settings changes
    apply without a restart. First run waits ``first_delay_s`` after start."""
    _STATE["nextRun"] = time.time() + first_delay_s

    def loop():
        while True:
            try:
                root, remote, interval_min, enabled = get_config()
                interval_s = max(MIN_INTERVAL_MIN, int(interval_min or 60)) * 60
                if not enabled:
                    _STATE["nextRun"] = 0.0
                else:
                    if _STATE["nextRun"] <= 0:               # (re)enabled → schedule soon
                        _STATE["nextRun"] = time.time() + 30
                    if time.time() >= _STATE["nextRun"] and not _running():
                        run_backup(Path(root), remote, export_hook)
                        _STATE["nextRun"] = time.time() + interval_s
            except Exception as e:                          # keep the loop alive
                _STATE["lastMsg"] = "scheduler error: " + str(e)[:200]
            time.sleep(30)

    threading.Thread(target=loop, daemon=True, name="projects-backup").start()

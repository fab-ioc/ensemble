"""The one-time note about a new file's name (GitHub issue 79, step 1).

When an agent makes a file whose name breaks the rule (file_names.is_simple)
in its project's Documents folder or in its task folder, the hub types it
once into that agent's chat, with the name it should use (file_names.suggest).
The hub never renames anything.

What is "new": the hub keeps every name that breaks the rule it has seen
(``known``). The first time this runs, every Documents folder and task folder
there is walked and what is in them is known, so no file from before this
shipped is ever named. A folder that appears later (a new task's) holds only
new files, except copies that kept an older time (a migration): a file whose
time is before ``since`` is never named. A name is named once, then known.

When: no poller of its own. The file history's thread (history.py, a tick
every 10 s) notices a task's turn end, and a chat message or a report asks
at once; both only queue the task for the hub's name-notes thread
(dashboard._name_notes_ask), which walks only that task's folders. On the
very first run a file made since the hub started is new, not known.

Plain file work: the hub hands in the folders, the task reference and the
names to leave alone; this module imports nothing of the hub.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import copies
import time
from pathlib import Path

import file_names

STATE_NAME = "name-notes.json"
PREFIX = "[file name] "            # how the typed line starts (dashboard.HUB_INPUT_KINDS)
MAX_DEPTH = 6
MAX_ENTRIES = 20000                # a walk looks at no more entries than this
MAX_IN_LINE = 20                   # names in one note; the rest wait for the next look
# Folders in a task folder that are not its documents: checkouts, the agents'
# own seat folders, tools' caches, and the person's attachments (their names
# are the person's).
SKIP_DIRS = {"repo", "claude", "codex", "node_modules", "__pycache__", "venv", ".venv",
             "attachments", "_linked", "site-packages"}
_HASH_NO = re.compile(r"^#\s*(\d+)(?=$|\D)")
_REF_NO = re.compile(r"^[A-Z][A-Z0-9]{0,5}-(\d+)(?=$|[^0-9A-Za-z])")


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


def _inside(path: str, folder: str) -> bool:
    p, f = _norm(path), _norm(folder)
    return p == f or p.startswith(f.rstrip(os.sep) + os.sep)


def task_no_in(name: str) -> int | None:
    """The task number a name starts with: ``#12 Plan.md`` or ``ED-12-plan.md``
    -> 12; None when it names no task."""
    m = _HASH_NO.match(name or "") or _REF_NO.match(name or "")
    return int(m.group(1)) if m else None


class Notes:
    """The names the hub has seen break the rule, kept in one JSON file."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.lock = copies.Lock(f"names:{self.path}", forget=self._read)
        self.since = 0.0
        self.known: set[str] = set()
        self.pending: set[str] = set()   # in a note not yet typed (not saved)
        self.fresh = True           # no state yet: the first run makes the baseline
        self._read()

    def _read(self) -> None:
        """The file, at the start and after another copy of the hub held the lock."""
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            self.since = float(d.get("since") or 0)
            self.known = set(d.get("known") or [])
            self.fresh = not self.since
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    # ---- state -------------------------------------------------------------
    def save(self) -> None:
        data = json.dumps({"since": self.since, "known": sorted(self.known)}, indent=0)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".name-notes-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def baseline(self, folders, skip=(), now: float | None = None) -> int:
        """The first run: every name that breaks the rule in these folders is
        known, never named. Sets ``since`` to ``now`` (the hub's start): a file
        made since then is new, not made known, and the checks name it.
        Returns how many were made known."""
        since = time.time() if now is None else now
        with self.lock:
            n = 0
            for base in folders:
                for p, _name in self._bad(base, skip):
                    try:
                        if os.stat(p).st_mtime >= since:
                            continue
                    except OSError:
                        continue
                    self.known.add(_norm(p))
                    n += 1
            self.since = since
            self.fresh = False
            self.save()
            return n

    # ---- the walk ------------------------------------------------------------
    @staticmethod
    def _bad(base: str, skip=()):
        """(path, name) of each file or folder under ``base`` whose name breaks
        the rule. Hidden names, SKIP_DIRS, another task's folder (one holding
        task.json) and the folders in ``skip`` are not walked."""
        if not base or not os.path.isdir(base):
            return
        skips = {_norm(s) for s in skip if s}
        stack = [(base, 0)]
        budget = MAX_ENTRIES
        while stack:
            d, depth = stack.pop()
            try:
                kids = list(os.scandir(d))
            except OSError:
                continue
            for e in kids:
                budget -= 1
                if budget < 0:
                    return
                if e.name.startswith("."):
                    continue
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                    is_file = not is_dir and e.is_file(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    if (e.name in SKIP_DIRS or _norm(e.path) in skips
                            or os.path.isfile(os.path.join(e.path, "task.json"))):
                        continue
                    if not file_names.is_simple(e.name):
                        yield e.path, e.name
                    if depth < MAX_DEPTH:
                        stack.append((e.path, depth + 1))
                elif is_file and not file_names.is_simple(e.name):
                    yield e.path, e.name

    def check(self, base: str, *, skip=(), leave=(), task_ref: str = "", key: str = "",
              mine=None, room: int = MAX_IN_LINE) -> list[dict]:
        """The new names under ``base`` that break the rule: [{path, name,
        suggest}]. Each is pending until ``told``: known once its note was
        typed, looked for again when it was not. ``leave``: names the
        hub writes itself (``PO Plan.html``), never named. ``mine(name)``:
        False for a name that is another task's (it starts with that task's
        number); it is left for that task, not made known. A file older than
        ``since`` is made known without a word: it is a copy of an old one.
        ``room``: how many names the note still has room for; once it is
        full the rest are left unknown, for the next look."""
        if not base:
            return []
        out = []
        with self.lock:
            if self.fresh:
                return []
            changed = False
            for p, name in self._bad(base, skip):
                k = _norm(p)
                if k in self.known or k in self.pending or name in leave:
                    continue
                if mine is not None and not mine(name):
                    continue
                if len(out) >= room:
                    break
                try:
                    old = os.stat(p).st_mtime < self.since
                except OSError:
                    continue
                if old:
                    self.known.add(k)
                    changed = True
                else:
                    self.pending.add(k)
                    out.append({"path": p, "name": name,
                                "suggest": file_names.suggest(name, task_ref or None, key or None)})
            if changed:
                self.save()
        out.sort(key=lambda x: x["path"])
        return out

    def told(self, found: list[dict], ok: bool) -> None:
        """The note holding ``found`` was typed (``ok``): its names are known,
        never named again. It was not: they are looked for again."""
        keys = {_norm(f["path"]) for f in found}
        with self.lock:
            self.pending -= keys
            if ok:
                self.known |= keys
                self.save()


def line(found: list[dict]) -> str:
    """The note typed into the agent's chat, one line."""
    items = [f"`{f['path']}` should be `{f['suggest']}`" for f in found]
    one = len(found) == 1
    return (f"{PREFIX}{'A new name' if one else 'New names'} in your documents "
            f"{'needs' if one else 'need'} encoding in a link: " + "; ".join(items) + ". "
            "New files and folders get simple names: words joined with `-`, only letters, "
            "digits, `-`, `_` and `.`, a task's documents starting with its reference "
            "(`ED-24-slack-channel-per-shared-initiative.md`), dates as `2026-11-30`. "
            "The hub renames nothing, and says this once per name.")

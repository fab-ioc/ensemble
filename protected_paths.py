"""The files a project's PO works from, which no cleanup ever deletes (#317).

A project's home holds ``PO-HANDOVER.md``, ``PO-HANDOVER-ARCHIVE.md``,
``ROADMAP.md``, ``project.json`` and its Documents folder. Every deletion path
(the Files panel's delete and move, the cleanup's prune, a task's delete) asks
:func:`refusal` before it removes a path: a path that is one of those, or a
folder that holds one, is refused with a sentence the person can read.

The ``Archive`` folder beside Documents is protected too once a tidy-up (#539)
has put documents there: what makes a tidy-up safe is that they stay.

Names are compared without regard to case: Windows and macOS find
``roadmap.md`` when asked for ``ROADMAP.md``. Paths are compared as written and
as they resolve on disk (a short 8.3 name, a link).

No imports from the hub: dashboard.py and prune.py both hand it the
(home, Documents folder) pairs of the registered projects.
"""
from __future__ import annotations

import os
import re
import threading
import time
from typing import Iterable

NAMES = ("PO-HANDOVER.md", "PO-HANDOVER-ARCHIVE.md", "ROADMAP.md", "project.json")
ARCHIVE, MANIFEST = "Archive", "tidy.json"      # tidy.py's; it imports this module
RUN_RE = re.compile(r"\d{4}-\d{2}-\d{2}(-\d+)?\Z")      # the name of a tidy-up's folder in there
LOWER_NAMES = frozenset(n.lower() for n in NAMES)


def _forms(p: str) -> set[str]:
    """``p`` as written and as it resolves, normalised and lower-cased."""
    out = set()
    try:
        out.add(os.path.normcase(os.path.normpath(os.path.abspath(p))).lower())
    except (OSError, ValueError):
        pass
    try:
        out.add(os.path.normcase(os.path.realpath(p)).lower())
    except (OSError, ValueError):
        pass
    return out


def _holds(folder: str, item: str) -> bool:
    """``item`` is ``folder`` or under it (both already normalised)."""
    return item == folder or item.startswith(folder.rstrip("\\/") + os.sep)


def items(home: str, documents_dir: str = "") -> list[tuple[str, str]]:
    """(name shown, path) of each protected item of one project home."""
    if not home:
        return []
    out = [(n, os.path.join(home, n)) for n in NAMES]
    if documents_dir:
        out.append((os.path.basename(os.path.normpath(documents_dir)) or documents_dir, documents_dir))
        out += archives(documents_dir)
    return out


def archives(documents_dir: str) -> list[tuple[str, str]]:
    """The archive's parts that hold what tidy-ups put away: of each run its
    list and its folders. A folder without such a list, or of another name, is a
    person's own."""
    base = os.path.join(os.path.dirname(os.path.normpath(documents_dir)), ARCHIVE)
    try:
        runs = [os.path.join(base, n) for n in sorted(os.listdir(base)) if RUN_RE.match(n)]
    except OSError:
        return []
    return [(ARCHIVE, os.path.join(run, part)) for run in runs if os.path.isfile(os.path.join(run, MANIFEST))
            for part in (MANIFEST, "Documents", "replaced", "undone")]


_CACHE_S = 30.0
_cache: dict = {"key": None, "at": 0.0, "forms": [], "asked": 0}
_cache_lock = threading.Lock()


def forget() -> None:
    """A tidy-up made a new archive: look again."""
    with _cache_lock:
        _cache["key"] = None
        _cache["asked"] += 1            # a look already under way is not kept


def _item_forms(places: Iterable[tuple[str, str]]) -> list[tuple[str, set[str]]]:
    """(name shown, forms) of every protected item. A cleanup asks for each
    of its parts with the same places: resolved once per run, not per part."""
    key = tuple((h or "", d or "") for h, d in places)
    now = time.monotonic()
    with _cache_lock:
        if _cache["key"] == key and now - _cache["at"] < _CACHE_S:
            return _cache["forms"]
        asked = _cache["asked"]
    forms = [(name, _forms(item)) for home, docs in key for name, item in items(home, docs)]
    with _cache_lock:
        if _cache["asked"] == asked:
            _cache.update(key=key, at=now, forms=forms)
    return forms


_PUT_AWAY = "The archive holds the documents that a tidy-up put away. Only “Empty…” at the archive, under Documents, deletes them."


def in_archive(path: str, places: Iterable[tuple[str, str]]) -> str:
    """Why nothing may be put at ``path``, or "": an archive holds only what a tidy-up put there."""
    mine = _forms(path) if path else set()
    return next(("The archive holds only what a tidy-up put away. Choose another folder." for name, its in _item_forms(places)
                 if name == ARCHIVE and any(_holds(m, it) for it in its for m in mine)), "")


def refusal(path: str, places: Iterable[tuple[str, str]]) -> str:
    """Why ``path`` may not be deleted, moved away or replaced, or "" when it
    may. ``places`` are the (home, Documents folder) pairs of the registered
    projects."""
    if not path:
        return ""
    mine = _forms(path)
    for name, its in _item_forms(places):
        for it in its:
            for m in mine:
                if name == ARCHIVE and (_holds(m, it) or _holds(it, m)):
                    return _PUT_AWAY
                if m == it:
                    return f"“{name}” is protected: the project's PO works from it, so it is never deleted."
                if _holds(m, it):
                    return (f"“{os.path.basename(os.path.normpath(path)) or path}” holds the project's "
                            f"“{name}”, which its PO works from, so it is never deleted.")
    return ""

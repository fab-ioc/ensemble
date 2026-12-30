"""Finding a document in the archive of a project's tidy-ups (#539).

By its title, its name, why it was put away and its words; every word asked for
must be there. The words of a file are kept in memory while its date and size
stay: an archived file does not change, and a search runs at each key typed."""
from __future__ import annotations

import os
import re
import threading

import tidy
import tidy_read

KEEP_CHARS = 40_000_000             # of all texts in memory; the dashboard's own are 3 million
ENTRY_CHARS = 2_000_000             # of one file; a longer one is found by its title
AROUND = 60                         # characters shown on each side of the first word found

_TEXTS: dict[str, tuple[tuple, str]] = {}       # path -> (what it was then, its words)
_LOCK = threading.Lock()


def _sig(path: str) -> tuple:
    st = os.stat(path)
    return st.st_mtime_ns, st.st_size


def text(path: str) -> str:
    try:
        sig = _sig(path)
    except OSError:
        return ""
    with _LOCK:
        hit = _TEXTS.get(path)
    if hit and hit[0] == sig:
        return hit[1]
    words = re.sub(r"\s+", " ", " ".join(t["text"] for t in tidy_read.texts_of(path, ENTRY_CHARS) or ()))
    with _LOCK:
        if sum(len(t) for _, t in _TEXTS.values()) + len(words) > KEEP_CHARS:
            _TEXTS.clear()
        _TEXTS[path] = (sig, words)
    return words


def search(docs_dir: str, asked: str = "") -> list[dict]:
    """:func:`tidy.archived`, those that hold every word of ``asked``: the ones
    whose title has them first. ``found`` is the place in the text, when the
    words are not in the title."""
    words = [w for w in asked.lower().split() if w]
    rows = tidy.archived(docs_dir)
    if not words:
        return rows
    named, inside = [], []
    for r in rows:
        head = f"{r['title']} {r['rel']} {'#' + str(r['no']) if r['no'] else ''}".lower()
        if all(w in head for w in words):
            named.append(r)
            continue
        t = text(r["path"])
        rest = f"{head} {r['reason']} {r['into']} {t}".lower()
        if all(w in rest for w in words):
            inside.append({**r, "found": _around(t, words)})
    return named + inside


def _around(t: str, words: list[str]) -> str:
    low = t.lower()
    at = min((i for i in (low.find(w) for w in words) if i >= 0), default=-1)
    if at < 0:
        return ""
    a, b = max(0, at - AROUND), at + AROUND
    return ("… " if a else "") + t[a:b].strip() + (" …" if b < len(t) else "")

"""The name a person reads for a file (GitHub issue 79, step 2).

New files get simple names (``ED-24-slack-channel-per-shared-initiative.md``,
step 1), and a person still reads a title. ``readable_name(path)`` is that
title, the one function every page asks through the hub:

- a Markdown file: its first ``# `` heading (outside front matter and fenced
  code);
- an HTML page: its ``<title>``;
- otherwise, for a document (Markdown, a page, text, a picture, a PDF, an
  office file): its name with ``-`` and ``_`` shown as spaces and the
  extension dropped, keeping a task reference's own ``-`` (``ED-24``) and a
  date's (``2026-11-30``);
- a folder: its name with ``-`` and ``_`` shown as spaces;
- anything else (source code, configuration, a file of no known kind): its
  name, unchanged;
- anything inside a git checkout (a code repository, a task's ``repo/``): its
  name, unchanged, since code is found by its file name (the PO's ruling on
  #447). The Documents list passes ``checkout=False`` for a checkout's
  ``docs/`` Markdown, which it lists by heading.

A name that already reads (an older file such as ``#24 A Slack channel.md``,
no ``-`` or ``_`` to turn into spaces) and has no heading is shown exactly as
before: its whole name, extension and all.

Only the start of a file is read (``HEAD_BYTES``), and each answer is kept
under the file's path, size and modification time, so painting a tree never
reads a file twice: a save changes the size or the time, and the next paint
reads the new heading.
"""
from __future__ import annotations

import functools
import html
import os
import re
import stat
import threading
import time
from collections import OrderedDict
from typing import Callable, Iterable

HEAD_BYTES = 16 * 1024          # the most of a file ever read
MAX_LEN = 160                   # a heading longer than this is cut, with "…"
LINE_MAX = 1024                 # the most of one heading line (or title) looked at
CACHE_MAX = 50_000              # files remembered; the oldest go first

MARKDOWN = {".md", ".markdown", ".mdown", ".mkd"}
PAGES = {".html", ".htm"}
# Kinds whose name is a title anyway: shown with spaces, without extension.
DOCUMENTS = MARKDOWN | PAGES | {
    ".txt", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".csv",
    ".pptx", ".ppt", ".odp",
}

CHECKOUT_TTL_S = 60.0          # how long "is this folder in a checkout" is kept

# Folders whose `.git` is not a code checkout: the hub's own backup repo
# (backup.ensure_repo makes the projects folder one), else every document,
# note and task folder under it would keep its real name. dashboard.py sets it
# to the projects folder; it is read on each look, so a moved folder follows.
not_checkouts: Callable[[], Iterable[str]] = lambda: ()

_LOCK = threading.Lock()
_CHECKOUTS: dict[str, tuple[float, bool]] = {}
_CACHE: "OrderedDict[str, tuple[int, int, str]]" = OrderedDict()
_STATS = {"hits": 0, "reads": 0}

# A task reference (ED-24, S-3) or a date (2026-11-30) keeps its own "-".
# A date wins over a reference it would start (PO-2026-11-30 -> "PO 2026-11-30").
_KEEP = re.compile(r"(?<![A-Za-z0-9])(?:\d{4}-\d{2}-\d{2}|[A-Z][A-Z0-9]*-\d+(?!-\d{2}-\d{2}(?![0-9])))(?![A-Za-z0-9])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
# Linear: a link's text stops at the next "[" and its target at the next "(",
# so a run of unclosed brackets is scanned once, not once per bracket.
_LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()]*\)")
_TITLE = re.compile(rb"<title\b[^>]*>(.*?)</title\s*>", re.I | re.S)
_WS = re.compile(r"\s+")
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_COMMENT_B = re.compile(rb"<!--.*?(?:-->|\Z)", re.S)   # an open one runs to the end
_SEP = re.compile(r"[-_]")


def spaced(name: str) -> str:
    """``name`` with ``-`` and ``_`` shown as spaces, a task reference's and a
    date's own ``-`` kept: ``ED-24-slack-channel`` -> ``ED-24 slack channel``."""
    if "-" not in name and "_" not in name:
        return name.strip() or name
    out, at = [], 0
    for m in _KEEP.finditer(name):
        out.append(_SEP.sub(" ", name[at:m.start()]))
        out.append(m.group(0))
        at = m.end()
    out.append(_SEP.sub(" ", name[at:]))
    return _WS.sub(" ", "".join(out)).strip() or name


@functools.lru_cache(maxsize=65536)
def from_name(name: str, is_dir: bool = False) -> str:
    """The readable name a file's name alone gives (no heading read)."""
    if is_dir:
        return spaced(name)
    stem, ext = os.path.splitext(name)
    if ext.lower() not in DOCUMENTS or not stem:
        return name
    if "-" not in stem and "_" not in stem:
        return name                 # already reads: shown exactly as before
    return spaced(stem)


def _clean(text: str) -> str:
    text = text[:LINE_MAX]
    text = _COMMENT.sub("", text)
    text = _LINK.sub(r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = _WS.sub(" ", text).strip()
    if len(text) > MAX_LEN:
        text = text[: MAX_LEN - 1].rstrip() + "…"
    return text


def _h1(line: str) -> str | None:
    """The text of an ATX ``# `` heading line, None if the line is not one.
    By hand, not by regex: a long run of spaces and tabs costs one pass. Up to
    three spaces before ``#``; a closing run of ``#`` after a space is dropped,
    a ``#`` stuck to the text is kept (``# C#`` reads ``C#``)."""
    line = line[:LINE_MAX]
    i = 0
    while i < 3 and i < len(line) and line[i] == " ":
        i += 1
    if line[i:i + 1] != "#" or line[i + 1:i + 2] not in (" ", "\t"):
        return None
    text = line[i + 1:].strip(" \t")
    j = len(text)
    while j > 0 and text[j - 1] == "#":
        j -= 1
    if 0 < j < len(text) and text[j - 1] in " \t":
        text = text[:j].rstrip(" \t")
    return text


def markdown_heading(head: bytes) -> str:
    """The first ``# `` heading in the start of a Markdown file, '' if none."""
    text = head.decode("utf-8", errors="replace").lstrip("﻿")
    lines = text.splitlines()
    if len(head) >= HEAD_BYTES and lines:
        lines.pop()                 # the last line may be cut in two
    i = 0
    if lines and lines[0].strip() == "---":           # front matter
        for j in range(1, len(lines)):
            if lines[j].strip() in ("---", "..."):
                i = j + 1
                break
        else:
            return ""
    fence = ""
    comment = False
    for line in lines[i:]:
        if comment:                 # inside <!-- ... -->: no heading there
            if "-->" in line:
                comment = False
            continue
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = ""
            continue
        if m:
            fence = m.group(1)
            continue
        k = line.find("<!--")
        if k >= 0 and "-->" not in line[k + 4:]:
            comment = True
            continue
        h = _h1(line)
        if h is not None:
            title = _clean(h.strip())
            if title:
                return title
    return ""


def html_title(head: bytes) -> str:
    """An HTML page's ``<title>`` from its start, '' if none."""
    m = _TITLE.search(_COMMENT_B.sub(b"", head))
    if not m:
        return ""
    return _clean(html.unescape(m.group(1).decode("utf-8", errors="replace")))


_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_BINARY", 0)


def _from_file(path: str, name: str, ext: str) -> str:
    """The heading or title read from a regular file; '' for anything else.
    A FIFO, socket or device named .md would block a read (or do worse), so
    the open is non-blocking (a FIFO's returns at once) and the open file's
    type is checked before any read; ``readable_name`` checks the type first
    from the stat it has, so this is for a file swapped in between."""
    try:
        fd = os.open(path, _OPEN_FLAGS)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        parts, got = [], 0
        while got < HEAD_BYTES:
            chunk = os.read(fd, HEAD_BYTES - got)
            if not chunk:
                break
            parts.append(chunk)
            got += len(chunk)
        head = b"".join(parts)
    except OSError:
        return ""
    finally:
        os.close(fd)
    if not head or b"\x00" in head:
        return ""                   # empty, or not text
    return markdown_heading(head) if ext in MARKDOWN else html_title(head)


def in_checkout(folder: str) -> bool:
    """Whether ``folder`` is inside a git checkout (it or a folder above it
    holds ``.git``, the hub's backup repo aside: ``not_checkouts``). Kept
    CHECKOUT_TTL_S per folder."""
    folder = os.path.abspath(folder)
    now = time.monotonic()
    with _LOCK:
        got = _CHECKOUTS.get(folder)
    if got and now - got[0] < CHECKOUT_TTL_S:
        return got[1]
    try:
        skip = {os.path.normcase(os.path.abspath(p)) for p in not_checkouts() if p}
    except Exception:
        skip = set()
    found, d = False, folder
    while True:
        try:
            if os.path.exists(os.path.join(d, ".git")) and os.path.normcase(d) not in skip:
                found = True
                break
        except OSError:
            pass
        up = os.path.dirname(d)
        if up == d:
            break
        d = up
    with _LOCK:
        if len(_CHECKOUTS) > 5000:
            _CHECKOUTS.clear()
        _CHECKOUTS[folder] = (now, found)
    return found


def readable_name(path: str, *, is_dir: bool | None = None,
                  size: int | None = None, mtime_ns: int | None = None,
                  checkout: bool | None = None, regular: bool | None = None,
                  read: bool = True) -> str | None:
    """The name a person reads for ``path``: see the module's doc.

    ``size`` and ``mtime_ns`` are the file's, when the caller has them from a
    listing; else the file is stat'ed. ``regular`` is whether it is a regular
    file (``S_ISREG`` of that stat): a FIFO, socket or device is never read. ``checkout`` says whether the path is
    inside a git checkout, when the caller knows (None: looked up). ``read``
    False answers from what is kept only: None when the heading would have to
    be read (Go to file's list, past its time to read). Never raises: a file
    that cannot be read reads as its name."""
    path = os.fspath(path)
    name = os.path.basename(path.rstrip("/\\")) or path
    if checkout is None:
        checkout = in_checkout(os.path.dirname(os.path.abspath(path)))
    if checkout:
        return name
    if is_dir:
        return from_name(name, True)
    ext = os.path.splitext(name)[1].lower()
    if ext not in MARKDOWN and ext not in PAGES:
        return from_name(name, bool(is_dir) if is_dir is not None
                         else os.path.isdir(path))
    if size is None or mtime_ns is None:
        try:
            st = os.stat(path)
        except OSError:
            return from_name(name)
        if stat.S_ISDIR(st.st_mode):
            return from_name(name, True)
        size, mtime_ns, regular = st.st_size, st.st_mtime_ns, stat.S_ISREG(st.st_mode)
    if regular is False:
        return from_name(name)
    with _LOCK:
        kept = _CACHE.get(path)
        if kept and kept[0] == size and kept[1] == mtime_ns:
            _CACHE.move_to_end(path)
            _STATS["hits"] += 1
            return kept[2]
    if not read:
        return None
    title = _from_file(path, name, ext) or from_name(name)
    with _LOCK:
        _STATS["reads"] += 1
        _CACHE[path] = (size, mtime_ns, title)
        _CACHE.move_to_end(path)
        while len(_CACHE) > CACHE_MAX:
            _CACHE.popitem(last=False)
    return title


def link_name(path: str) -> str | None:
    """The text a chat link shows for a bare path to ``path`` (issue 79, step
    4): its ``readable_name`` for a folder or a document (Markdown, a page, a
    picture, text, an office file); None for what keeps the path as written:
    source code and configuration, anything inside a git checkout, and a
    path that is not there. The same cached answer the tree shows."""
    path = os.fspath(path)
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return None
    is_dir = stat.S_ISDIR(st.st_mode)
    name = os.path.basename(path.rstrip("/\\")) or path
    if not is_dir and os.path.splitext(name)[1].lower() not in DOCUMENTS:
        return None
    if in_checkout(os.path.dirname(os.path.abspath(path))):
        return None
    return readable_name(path, is_dir=is_dir, size=st.st_size, mtime_ns=st.st_mtime_ns,
                         checkout=False, regular=stat.S_ISREG(st.st_mode))


def stats() -> dict:
    """How many answers came from the cache and how many read a file."""
    with _LOCK:
        return dict(_STATS, kept=len(_CACHE))


def forget() -> None:
    """Drop every kept answer (tests)."""
    with _LOCK:
        _CACHE.clear()
        _CHECKOUTS.clear()
        _STATS.update(hits=0, reads=0)

"""Simple file names (GitHub issue 79): the rule, written once.

A new file's name never needs encoding in a link: words joined with ``-``,
only letters, digits, ``-``, ``_`` and ``.`` (no spaces, ``#``, ``%``, ``?``,
quotes, accents or emoji). A task's documents, and its folder, start with the
task's reference, then the title in lower case:
``ED-24-slack-channel-per-shared-initiative.md``. Dates are ``2026-11-30``.

``is_simple`` checks a name, ``suggest`` turns any name into one that passes.
Existing files keep their names: nothing here renames anything. Plain string
work, no hub, so the readable-name steps (tree, tabs, Go to file, chat links)
import it too.
"""
from __future__ import annotations

import re
import unicodedata

# What a simple name is made of. Everything else needs encoding in a URL path
# (a space, #, %, ?, quotes, non-ASCII) or is unsafe on some file system.
_SIMPLE = re.compile(r"[A-Za-z0-9._-]+")
_BAD_RUN = re.compile(r"[^A-Za-z0-9._]+")
# A task's reference: a project key and a number (ED-24), or the bare "#24".
_REF = re.compile(r"^([A-Z][A-Z0-9]{0,5})-(\d+)(?=$|[^0-9A-Za-z])")
_HASH_NO = re.compile(r"^#\s*(\d+)(?=$|[^0-9])")
_ARTICLE = re.compile(r"^(?:a|an|the)-(?=.)", re.I)
# Dates written another way: 2026_11_30, 2026.11.30, 2026 11 30 -> 2026-11-30;
# 30.11.2026 (day first, the dotted way) -> 2026-11-30.
_YMD = re.compile(r"(?<!\d)(\d{4})[ ._](\d{1,2})[ ._](\d{1,2})(?!\d)")
_DMY = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")
# A real extension: short, letters and digits ("md", "html", "png", "mp4").
_EXT = re.compile(r"\.[A-Za-z0-9]{1,8}$")
# Letters that do not decompose into a base letter and a mark.
_TRANSLIT = {"ß": "ss", "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "œ": "oe", "Œ": "OE",
             "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "þ": "th", "Þ": "Th", "ı": "i",
             "–": "-", "—": "-", "&": "-and-", "+": "-plus-"}
MAX_STEM = 80


def is_simple(name: str) -> bool:
    """Whether a file or folder name follows the rule: only letters, digits,
    ``-``, ``_`` and ``.``; not empty, not ``.`` or ``..``; no leading ``-``."""
    n = name or ""
    return bool(_SIMPLE.fullmatch(n)) and n not in (".", "..") and not n.startswith("-")


def task_ref_of(name: str) -> str:
    """The task reference a name starts with (``ED-24-notes.md`` -> ``ED-24``),
    or "". A bare ``#24`` is no reference: it needs the project's key."""
    m = _REF.match(name or "")
    return f"{m.group(1).upper()}-{int(m.group(2))}" if m else ""


def _date(m: re.Match, y: int, mo: int, d: int) -> str:
    if 1 <= mo <= 12 and 1 <= d <= 31:
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return m.group(0)


def _ascii(s: str) -> str:
    s = "".join(_TRANSLIT.get(c, c) for c in s)
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c) and ord(c) < 128)


def _slug(s: str) -> str:
    s = _YMD.sub(lambda m: _date(m, int(m.group(1)), int(m.group(2)), int(m.group(3))), s)
    s = _DMY.sub(lambda m: _date(m, int(m.group(3)), int(m.group(2)), int(m.group(1))), s)
    s = _ascii(s).lower()
    s = _BAD_RUN.sub("-", s)
    s = re.sub(r"-*\.-*", ".", s)          # "notes - v2 .1" -> "notes-v2.1"
    s = re.sub(r"\.{2,}", ".", s)
    s = re.sub(r"[-_.]*-[-_.]*", "-", s)    # one separator, never "-_-" or "--"
    s = s.strip("-._")
    if len(s) > MAX_STEM:
        cut = s[:MAX_STEM]
        s = (cut.rsplit("-", 1)[0] if "-" in cut else cut).strip("-._")
    return s


def suggest(name: str, task_ref: str | None = None, key: str | None = None) -> str:
    """The simple name for ``name``. ``task_ref`` (``ED-24``) is put first
    unless the name already starts with a task reference; ``key`` (``ED``)
    turns a leading ``#24`` into ``ED-24``. A leading "a", "an" or "the" of
    the title is dropped after a reference. A name that is already simple and
    needs no reference comes back as it is.

    ``#24 A Slack channel per shared initiative.md``, task_ref ``ED-24``
    -> ``ED-24-slack-channel-per-shared-initiative.md``."""
    name = (name or "").strip()
    ref = (task_ref or "").strip().upper()
    own = task_ref_of(name)
    if is_simple(name) and (not ref or own):
        return name
    m = _EXT.search(name)
    stem, ext = (name[: m.start()], m.group(0).lower()) if m and m.start() > 0 else (name, "")
    stem = stem.strip()
    h = _HASH_NO.match(stem)
    if own:
        stem = stem[len(_REF.match(stem).group(0)):]
        lead = own
    elif h:
        stem = stem[h.end():]
        no = int(h.group(1))
        if ref and ref.rsplit("-", 1)[-1] == str(no):
            lead = ref
        elif key:
            lead = f"{key.strip().upper()}-{no}"
        else:
            lead = ref or str(no)
    else:
        lead = ref
    body = _slug(stem)
    if lead:
        body = _ARTICLE.sub("", body)
        body = f"{lead}-{body}" if body else lead
    if not body:
        body = "file"
    out = body + ext
    return out if is_simple(out) else "file" + ext

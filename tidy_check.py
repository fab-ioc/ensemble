"""Two checks of a tidy-up (#539) that need no model: secrets are taken out of
every text before a model or a document gets it, and what a document names (a
file, a command, a setting) is looked up, so that what is gone is not told as true."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Iterable

GONE = "[secret removed]"
_TOKENS = re.compile(
    r"-----BEGIN[^\n]*?PRIVATE KEY[^\n]*?-----[\s\S]*?(?:-----END[^\n]*?-----|\Z)"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{12,}\b"
    r"|\bxox[abeposr]-[\w-]{8,}|\bxapp-[\w-]{8,}"
    r"|\bgithub_pat_\w{16,}|\bgh[pousr]_\w{16,}|\bglpat-[\w-]{16,}"
    r"|\b(?:sk|pk|rk)[-_](?:[a-z]+[-_])*[\w-]{16,}"
    r"|\bAIza[\w-]{30,}|\bya29\.[\w.-]{20,}|\bnpm_\w{30,}"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?"
    r"|https://hooks\.slack\.com/services/[\w/]+")
_LOGIN = re.compile(r"(\b[a-z][\w+.-]*://[^\s/:@]+:)[^\s/@]+(?=@)", re.I)
_BEARER = re.compile(r"(\b(?:bearer|basic)\s+)(?=[\w.~+/=-]*\d)[\w.~+/=-]{16,}", re.I)
_FIELD = re.compile(
    r"""(\b[\w-]*(?:password|passwd|passphrase|secret|api[_ -]?key|access[_ -]?key|private[_ -]?key|auth[_ -]?key|token)s?\b
        ["'`*]{0,3}\s*(?:=|:|\bis\b)\s*["'`*]{0,3})([^\s"'`,;<>()|]+)""", re.I | re.X)


def _field(m: re.Match) -> str:
    """``password: x``: a value goes when it can be one; a word of a sentence stays."""
    v = m.group(2).rstrip(".")
    named = re.search(r"passw|passphrase", m.group(1), re.I) and re.search(r"[=:]", m.group(1))
    mixed = len(v) >= 12 and re.search(r"\d", v) and re.search(r"[A-Za-z]", v) and not re.search(r"[/\\]|\.\w{1,5}$", v)
    if v.startswith(("$", "{", "[", "…", "...")) or not (mixed or (named and len(v) >= 4 and not v.isalpha())):
        return m.group(0)
    return m.group(1) + GONE + m.group(2)[len(v):]


def clean(text: str) -> str:
    """``text`` without keys, tokens and passwords."""
    text = _TOKENS.sub(GONE, text)
    text = _LOGIN.sub(lambda m: m.group(1) + GONE, text)
    text = _BEARER.sub(lambda m: m.group(1) + GONE, text)
    return _FIELD.sub(_field, text)


# --- is it still there --------------------------------------------------------------

_NAMED = re.compile(r"`([^`\n]{2,160})`")
_HOLE = re.compile(r"[<>*{}…]|\.\.\.")         # a pattern, not a name
_EXT = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,9}$")


def named(text: str) -> list[str]:
    """The files, commands and settings a text names: what stands in backticks."""
    return [n.strip() for n in _NAMED.findall(text)]


def missing(names: Iterable[str], *, code: str = "", folders: Iterable[str] = ()) -> set[str]:
    """Those of ``names`` that are nowhere: not a file or folder of the project
    (``folders``) or its code, not a command, not a word in the code. A name that
    cannot be looked up counts as there."""
    names = {n for n in names if len(n) >= 4 and not _HOLE.search(n)}
    roots = [os.path.realpath(r) for r in (code, *folders) if r and os.path.isdir(r)]
    if not names or not roots:
        return set()
    files, words_known = _files(roots, code)
    base = {os.path.basename(f).lower() for f in files} | {os.path.basename(os.path.dirname(f)).lower() for f in files}
    ask = set()
    for n in names:
        first = n.split()[0]                            # of a command, the program
        if re.match(r"(?:[a-z]+:)?//", n) or "@" in n or shutil.which(first) or _there(first, roots):
            continue
        if re.split(r"[\\/]", first.rstrip("/\\"))[-1].split(":")[0].lower() not in base:
            ask.add(n)
    if not words_known:                                 # no code to look in: only a file can be missing
        return {n for n in ask if _EXT.search(n) and " " not in n}
    return ask - _grep(code, ask)


def _there(n: str, roots: list[str]) -> bool:
    p = os.path.expanduser(re.sub(r":\d+(?:-\d+)?$", "", n))
    if os.path.isabs(p):
        return os.path.lexists(p)
    return any(os.path.lexists(os.path.join(r, p)) for r in (*roots, os.path.expanduser("~")))


def _files(roots: list[str], code: str) -> tuple[list[str], bool]:
    """Every file of the roots, the code's as Git knows them; and whether the code is there to search."""
    out, git = [], False
    for r in roots:
        if code and r == os.path.realpath(code):
            try:
                p = subprocess.run(["git", "-C", r, "ls-files", "-z"], capture_output=True, timeout=30)
                if p.returncode == 0:
                    out += [f for f in p.stdout.decode("utf-8", "replace").split("\0") if f]
                    git = True
                    continue
            except (OSError, subprocess.SubprocessError):
                pass
        for d, ds, fs in os.walk(r):
            ds[:] = [x for x in ds if x not in (".git", ".history", "node_modules", "__pycache__", "Archive")]
            out += [os.path.join(d, f) for f in (*fs, *(f"{x}/." for x in ds))]
            if len(out) > 200_000:
                break
    return out, git


def _grep(code: str, names: Iterable[str]) -> set[str]:
    """Those of ``names`` that stand somewhere in the code: one search for all."""
    names = list(names)
    if not names:
        return set()
    try:
        p = subprocess.run(["git", "-C", code, "grep", "-h", "-o", "-I", "-F", "-f", "-"], timeout=60,
                           input="\n".join(names).encode("utf-8"), capture_output=True)
    except (OSError, subprocess.SubprocessError):
        return set(names)                               # not looked up: not called missing
    if p.returncode not in (0, 1):
        return set(names)
    hits = set(p.stdout.decode("utf-8", "replace").split("\n")) - {""}
    # the longest name at a place is the one shown: a shorter one inside it is there too
    return {n for n in names if n in hits or any(n in h for h in hits)}

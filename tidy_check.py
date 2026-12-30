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
WORD_GONE = "[word removed]"            # a plain word after "password:", which may be one: the person is told where
_TOKENS = re.compile(
    r"-----BEGIN[^\n]*?PRIVATE KEY[^\n]*?-----[\s\S]*?(?:-----END[^\n]*?-----|\Z)"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{12,}\b"
    r"|\bxox[abeposr]-[\w-]{8,}|\bxapp-[\w-]{8,}"
    r"|\bgithub_pat_\w{16,}|\bgh[pousr]_\w{16,}|\bglpat-[\w-]{16,}"
    r"|\b(?:sk|pk|rk)[-_](?:[a-z]+[-_])*[\w-]{16,}"
    r"|\b\d{8,10}:AA[\w-]{32,}|\bGOCSPX-[\w-]{16,}|\bwhsec_[\w+/=]{16,}"
    r"|\bAIza[\w-]{30,}|\bya29\.[\w.-]{20,}|\bnpm_\w{30,}"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?"
    r"|https://hooks\.slack\.com/services/[\w/]+")
_LOGIN = re.compile(r"(\b[a-z][\w+.-]*://[^\s/:@]+:)[^\s/@]+(?=@)", re.I)
_BEARER = re.compile(r"(\b(?:bearer|basic)\s+)(?=[\w.~+/=-]*\d)[\w.~+/=-]{16,}", re.I)
_NAME = r"""[\w-]*(?:password|passwd|passphrase|pwd|secret|api[_ -]?key|access[_ -]?key|private[_ -]?key|auth[_ -]?key|token)s?|\w+[_-]pass|\w*_PASS"""
_FIELD = re.compile(
    rf"""(\b(?:{_NAME})\b["'`*]{{0,3}}\s*(?:=|:|\bis\b)\s*["'`*]{{0,3}}
        |\|[ \t]*["'`*]{{0,3}}(?:{_NAME})["'`*]{{0,3}}[ \t]*\|[ \t]*["'`*]{{0,3}})([^\s"'`,;<>()|]+)""", re.I | re.X)
_PASS = re.compile(r"passw|passphrase|pwd|[_-]pass\b", re.I)
_BASE64 = re.compile(r"(?=.*\d)(?=.*[a-z])(?=.*[A-Z])[A-Za-z0-9/+]{32,}={0,2}")      # with "/", as a key of AWS has
_NO_SECRET = frozenset("""required optional none empty missing unknown hidden removed needed set unset not no yes true false null str string
    bool text prompt secret password token never always ask asked see the a an is in from by via only if when stored kept changed wrong
    invalid correct same field input value""".split())


def _field(m: re.Match) -> str:
    """``password: x``: a value goes when it can be one; a word of a sentence stays."""
    v = m.group(2).rstrip(".")
    named, after = _PASS.search(m.group(1)), re.search(r"[=:|]", m.group(1))
    path = re.search(r"[/\\]|\.\w{1,5}$", v)
    mixed = re.search(r"\d", v) and re.search(r"[A-Za-z]", v) and (
        len(v) >= 12 and not path or named and not after and len(v) >= 6 and not path)
    if v.startswith(("$", "{", "[", "…", "...")) or re.search(r"pwd\W*$", m.group(1), re.I) and v.startswith(("/", "~")):
        return m.group(0)
    if mixed or after and _BASE64.fullmatch(v) or named and after and len(v) >= 4 and not v.isalpha():
        return m.group(1) + GONE + m.group(2)[len(v):]
    if named and after and len(v) >= 4 and v.lower() not in _NO_SECRET:
        return m.group(1) + WORD_GONE + m.group(2)[len(v):]
    return m.group(0)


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


# Things in backticks that name nothing on the disk: a commit, a colour, a version,
# a branch, a chat, a selector, a value.
_NO_NAME = re.compile(r"[0-9a-f]{7,40}|#.*|v?\d[\w.%-]*|(?:sess|origin|refs)/.*|(?:room|proj|ask|msg)-?[0-9a-f:]\S*|\.[\w-]+|[\[&,|=+(].*|-+.*")


def _core(n: str) -> str:
    """What to look for: of ``name(...)``, ``name: value`` and ``NAME=value`` the
    name, of a command its program when that is a file. "" when it names nothing."""
    first = n.split()[0].rstrip(",;")
    if " " in n and not re.match(r"[\w.-]+:$", first) and not re.search(r"[\\/]", first) and not _EXT.search(first):
        return ""
    if _NO_NAME.fullmatch(first):
        return ""
    first = re.sub(r"(?:\(.*|=.*|:(?!//|[\\/]).*|\[.*)$", "", first)
    return first if len(first) >= 4 else ""


def missing(names: Iterable[str], *, code: str = "", folders: Iterable[str] = ()) -> set[str]:
    """Those of ``names`` that are nowhere: not a file or folder of the project
    (``folders``) or its code, not a command, not a word in the code. A name that
    cannot be looked up counts as there."""
    core = {n: _core(n) for n in names if len(n) >= 4 and not _HOLE.search(n)}
    names = {n for n in core if core[n]}
    roots = [os.path.realpath(r) for r in (code, *folders) if r and os.path.isdir(r)]
    if not names or not roots:
        return set()
    files, words_known = _files(roots, code)
    base = {os.path.basename(f).lower() for f in files} | {os.path.basename(os.path.dirname(f)).lower() for f in files}
    base |= {b.rsplit(".", 1)[0] for b in base if "." in b}     # a module is named without its .py
    ask = set()
    for n in names:
        if os.name != "nt" and re.match(r"[A-Za-z]:[\\/]|%\w+%|~\\", n):
            continue                                    # on another computer
        first = n.split()[0]                            # of a command, the program
        if re.match(r"(?:[a-z]+:)?//", n) or "@" in n or shutil.which(first) or _there(first, roots):
            continue
        if re.split(r"[\\/]", core[n].rstrip("/\\"))[-1].lower() not in base:
            ask.add(n)
    if not words_known:                                 # no code to look in: only a file can be missing
        return {n for n in ask if _EXT.search(n) and " " not in n}
    # of a.b.c the last word: the code writes it without its module
    kinds = {b.rsplit(".", 1)[1] for b in base if "." in b}     # gone.py is a file here, module.name is not
    word = {}
    for n in ask:
        c, last = core[n], core[n].split(".")[-1]
        file = re.search(r"[\\/]", c) or "." in c and last.lower() in kinds and "(" not in n
        if file or last.lower() not in base:
            word[n] = c if file else last
    found = _grep(code, set(word.values()))
    return {n for n, w in word.items() if w not in found}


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


MAX_CODE = 200_000_000          # bytes of code looked through; past it nothing is called missing


def _grep(code: str, names: Iterable[str]) -> set[str]:
    """Those of ``names`` that stand somewhere in the code. The files are read
    once and searched in memory: ``git grep`` with a thousand names takes minutes."""
    names = list(names)
    if not names:
        return set()
    try:
        p = subprocess.run(["git", "-C", code, "ls-files", "-z"], capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return set(names)                               # not looked up: not called missing
    if p.returncode != 0:
        return set(names)
    parts, size = [], 0
    for f in p.stdout.split(b"\0"):
        try:
            with open(os.path.join(os.fsencode(code), f), "rb") as fh:
                data = fh.read(5_000_000)
        except OSError:                                 # deleted, or a folder (a submodule)
            continue
        if b"\0" in data[:8000]:
            continue
        size += len(data)
        if size > MAX_CODE:
            return set(names)
        parts.append(data)
    text = b"\n".join(parts)
    return {n for n in names if n.encode("utf-8", "replace") in text}

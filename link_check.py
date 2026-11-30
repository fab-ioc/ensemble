"""Unlinked mentions in what an agent writes (GitHub issue 74).

Every file, folder, picture or page an agent names in a message the person
reads is a clickable link: ``[its name](its absolute path)``. A bare name
(``plan.md``), a plain path (``docs/plan.md``, ``/home/x/plan.md``) or a path
in a code span is wrong, though the page links some of them.

``unlinked(text, resolve)`` finds the mentions of things that exist and are
not written as a link, and says the link to write instead. The hub runs it on
an agent's ``chat_send``, ``ensemble_report``, ``ensemble_message_po`` and
``ensemble_ask`` after the text is posted, and returns ``warning(...)`` with
the tool's answer: the text is never refused, rewritten or changed where it
is stored. ``resolve(raw) -> Path | None`` is the hub's one resolver
(file_refs.resolve over the writer's room folders, folders included), so a
mention warns only when it names something that is really there; everything
else (an identifier, a command, a ratio, a file that is not written yet) is
passed over in silence.

Pure functions; standard library only.
"""
from __future__ import annotations

import bisect
import re
from pathlib import Path
from typing import Callable

# At most this many mentions are looked up for one text (each is a resolve,
# a name search at worst), and at most this many are listed in the warning.
MAX_LOOKUPS = 40
MAX_LISTED = 12
# A bare name of words ("#433 Clickable links.md", "#433 Plans") is a guess:
# each of its readings is a lookup, counted apart so that guesses never use up
# the lookups of the plain paths.
MAX_GUESSES = 24
# At most this many absolute paths are read for their ends (each a scan of up
# to ABS_RUN_MAX characters), found or not.
MAX_RUNS = 200
# Only this much of a text is read: the check runs on the hub's request
# thread, and a mention past it is still posted as written.
MAX_TEXT = 20000

_FENCE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[^\n]*$", re.S | re.M)
# [words](target), a target in <...> or with one level of brackets; an <a>
# with its closer. Each part is bounded, so a long line of openers without
# closers is read in linear time.
_MD_LINK = re.compile(r"!?\[(?:[^\[\]\n]|\[[^\[\]\n]{0,300}\]){0,300}\]\((?:<[^<>\n]{0,1000}>|(?:[^()\n]|\([^()\n]{0,300}\)){0,1000})\)")
_HTML_A = re.compile(r"<a\b[^<>]{0,1000}>(?:(?!</?a\b).){0,4000}</a>", re.S | re.I)
_URL = re.compile(r"\b(?:https?|file)://[^\s<>`]+", re.I)
_CODE = re.compile(r"`([^`\n]+)`")
# A line on the end of a mention: x.py:12, x.py:12-30, x.py:12:3, x.py#L12.
_LINE = re.compile(r"(?::(\d+)(?:[-:]\d+)?|#L(\d+)(?:-L?\d+)?)$")
_EXT = re.compile(r"\.[A-Za-z]\w{0,7}$")
_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|~/|/)")
# Running text: an absolute path (it may hold spaces: each end it may have,
# at an extension, a separator or a word's end, is tried from the longest,
# see _abs_runs), a relative path with at least one separator, or a bare
# file name.
# Every run is bounded (a name is at most NAME_MAX characters): a match may
# start at almost any character, and an unbounded run would scan on to the
# end of a long token ("====...", a CSV row) from each of them.
NAME_MAX = 255
_SEG = r"[\w.#&()'+~@=,-]{1,255}"
_ABS_START = re.compile(r"(?<![\w/\\.:])(?:[A-Za-z]:[\\/]|\\\\|~/|/)(?=[\w.#~@-])")
_ABS_STOP = re.compile(r"[`<>|\"*?\n\t]|  |\s[-*>]\s|$")
_ABS_END = re.compile(r"(?:\.[A-Za-z]\w{0,7}(?::\d+(?:[-:]\d+)?)?|[\\/])(?=[\s.,;:!?)'\"]|$)|[\w#)-](?=[\s.,;:!?)'\"]|$)")
ABS_RUN_MAX = 300
_REL = re.compile(r"(?<![\w/\\.:#@-])((?:\.\.?[\\/])?" + _SEG + r"(?:[\\/]" + _SEG + r")+[\\/]?)")
# A relative path whose later folders or file hold spaces, as the pages link
# it (#433): its first folder has none; a name of words starts with a capital,
# a digit or #, has at most four words, and no word but a file's last holds a
# dot ("Documents/#433 Clickable links.md", "Documents/Screen layout/").
# At most 16 folders after the first: a match may start at any word, and an
# unbounded run would scan to the end of a long line from each of them.
_W = r"[\w#+@&-]"
_W0, _W1 = _W + r"{0,255}", _W + r"{1,255}"
_SP = r"[A-Z0-9#]" + _W0 + r"(?: " + _W1 + r"){1,3}"
_SP_LAST = r"[A-Z0-9#]" + _W0 + r"(?: " + _W1 + r"){0,2} " + _W1 + r"\.[A-Za-z]\w{0,7}(?::\d+(?:[-:]\d+)?)?"
_REL_SPACED = re.compile(r"(?<![\w/\\.:#@-])((?:\.\.?[\\/])?" + _SEG + r"[\\/](?>(?:" + _SP + "|" + _SEG
                         + r")[\\/]){0,16}(?:" + _SP_LAST + r")?)(?=[\s.,;:!?)'\"]|$)")
# One whose first folder holds spaces ("My Folder/notes/", "Ensemble
# Dashboard/Documents/"): it may start at any of that folder's words, so each
# is a reading (see _lead_readings), the first word's capital and all.
_REL_SP_FIRST = re.compile(r"(?<![\w/\\.:#@&+-])(" + _SP + r"[\\/](?>(?:" + _SP + "|" + _SEG
                           + r")[\\/]){0,16}(?:" + _SP_LAST + "|" + _SEG + r")?)(?=[\s.,;:!?)'\"]|$)")
_BARE = re.compile(r"(?<![\w/\\.:#@-])([A-Za-z0-9_][\w#&+-]{0,254}(?:\.[\w-]{1,255}){0,16}\.[A-Za-z]\w{0,7}(?::\d+(?:[-:]\d+)?)?)(?![\w/\\])")
_TRAIL = ".,;:!?)'\""
# A bare name of words in running text: a file's ("#433 Clickable links.md",
# "Screen layout.png") or a task folder's ("#433 Plans"); see _bare_spaced.
_BARE_SPACED = re.compile(r"(?<![\w/\\.:#@&+-])([A-Z0-9#]" + _W0 + r"(?: " + _W1 + r"){0,3} " + _W1
                          + r"\.[A-Za-z]\w{0,7}|#\d{1,12} [A-Z0-9]" + _W0 + r"(?: " + _W1 + r"){0,2})(?![\w/\\#@&+-])")


def _strip(text: str) -> str:
    """The text with what is already a link, a URL or a fenced block blanked
    (same length, so nothing joins across what was taken out)."""
    blank = lambda m: " " * len(m.group(0))   # noqa: E731
    s = _FENCE.sub(blank, text)
    s = _MD_LINK.sub(blank, s)
    s = _HTML_A.sub(blank, s)
    return _URL.sub(blank, s)


def _line_of(raw: str) -> tuple[str, int]:
    m = _LINE.search(raw)
    if m and _EXT.search(raw[:m.start()]):
        return raw[:m.start()], int(m.group(1) or m.group(2))
    return raw, 0


def _abs_runs(s: str, at: int) -> list[tuple[int, str]]:
    """The ends an absolute path starting at ``at`` may have, longest first:
    (end, path). It runs to the end of its line at most, stopping at what no
    path holds."""
    stop = _ABS_STOP.search(s, at, at + ABS_RUN_MAX)
    run = s[at:stop.start() if stop else at + ABS_RUN_MAX]
    ends = [m.end() for m in _ABS_END.finditer(run)]
    return [(at + e, run[:e]) for e in sorted(set(ends), reverse=True) if e > 1]


def _candidates(text: str) -> list[tuple[int, list | Callable[[], list]]]:
    """Each mention that may name a file or folder, in the order they come:
    (where it starts, the ways it may be read as (where it ends, the text),
    most likely first, or a function that gives them). There is one way, but for an absolute path in
    running text, whose end is not known before it is looked up."""
    s = _strip(text)
    out: list[tuple[int, list[tuple[int, str]]]] = []

    def code(m):
        c = m.group(1).strip()
        if c and (_EXT.search(_line_of(c)[0]) or re.search(r"[\\/]", c)):
            out.append((m.start(), [(m.end(), c)]))
        return " " * len(m.group(0))
    s = _CODE.sub(code, s)
    # where a path must stop, found once; each path's ways are read only when
    # unlinked reaches it (it looks up a bounded number)
    stops = [m.start() for m in _ABS_STOP.finditer(s)]
    for m in _ABS_START.finditer(s):
        i = bisect.bisect_left(stops, m.start())
        end = min(stops[i] if i < len(stops) else len(s), m.start() + ABS_RUN_MAX)
        if end - m.start() > 1:
            out.append((m.start(), (lambda a=m.start(): _abs_runs(s, a)), end))
    for m in _BARE_SPACED.finditer(s):
        ways = _bare_spaced(m.group(1), m.start(1))
        if ways:
            out.append((m.start(1), [(e, r, True) for e, r in ways]))
    for m in _REL_SP_FIRST.finditer(s):
        ways = _lead_readings(m.group(1), m.start(1))
        if ways:
            out.append((m.start(1), [(e, r, True) for e, r in ways]))
    for rx in (_REL_SPACED, _REL, _BARE):
        for m in rx.finditer(s):
            a, b = m.span(1)
            raw = m.group(1)
            if rx is _REL_SPACED and " " not in raw:
                continue        # _REL reads it the same
            while raw and raw[-1] in _TRAIL and not (raw.endswith(")") and raw.count("(") >= raw.count(")")):
                raw, b = raw[:-1], b - 1
            if not raw:
                continue
            if rx is not _BARE and not (_EXT.search(_line_of(raw)[0]) or "#" in raw or raw.endswith(("/", "\\"))
                                   or re.match(r"^[A-Z.]", raw)):
                # a/b with no extension: a folder only when it reads as one
                # ("Documents/#430", "docs/"), not "and/or" or "1/2".
                continue
            out.append((a, [(b, raw)]))
    # by where they start; at one place the longer reading (an absolute path
    # before the relative one inside it) first
    out = [c if len(c) == 3 else (c[0], c[1], c[1][0][0]) for c in out]
    out.sort(key=lambda c: (c[0], -c[2]))
    return [(a, w) for a, w, _ in out]


def _bare_spaced(raw: str, at: int) -> list[tuple[int, str]]:
    """The readings of a bare name of words, longest first: a file's from its
    first word to its extension, then without its first words ("Read The
    plan.md": "The plan.md"; the last word alone is _BARE's); a task
    folder's ("#433 Plans are ready") from its number, ending at each word
    but the number's own."""
    raw = raw.rstrip(_TRAIL)
    words = raw.split(" ")
    if _EXT.search(raw):
        return [(at + len(raw), " ".join(words[i:])) for i in range(len(words) - 1)]
    return [(at + len(" ".join(words[:k])), " ".join(words[:k])) for k in range(len(words), 1, -1)]


def _lead_readings(raw: str, at: int) -> list[tuple[int, str]]:
    """A relative path whose first folder is words ("Open My Folder/notes/"),
    from each of that folder's words but its last (_REL's), longest first."""
    while raw and raw[-1] in _TRAIL:
        raw = raw[:-1]
    first = re.split(r"[\\/]", raw, maxsplit=1)[0]
    cuts = [0] + [i + 1 for i, ch in enumerate(first) if ch == " "][:-1]
    return [(at + len(raw), raw[c:]) for c in cuts]


def link_for(name: str, path: Path, line: int = 0) -> str:
    """The link to write for a mention: ``[its name](its absolute path)``."""
    target = str(path) + (f":{line}" if line else "")
    if re.search(r"[()]", target) and not re.search(r"[<>]", target):
        target = f"<{target}>"      # a bracket in the path would end the link
    label = name.replace("[", "(").replace("]", ")")
    return f"[{label}]({target})"


def unlinked(text: str, resolve: Callable[[str], Path | None]) -> list[dict]:
    """The mentions in ``text`` of files or folders that exist, not written
    as a link: [{"mention": as written, "path": where it is, "link": the
    link to write}], one per thing, in the order they come."""
    if not isinstance(text, str) or not text.strip():
        return []
    text = text[:MAX_TEXT]
    out: list[dict] = []
    looked = guessed = runs = 0
    covered = -1       # where the last mention found ends: what starts before is part of it
    for start, ways in _candidates(text):
        if start < covered:
            continue
        if callable(ways):
            if runs >= MAX_RUNS:
                continue
            runs += 1
            ways = ways()
        for end, raw, *guess in ways:
            if guess:
                if guessed >= MAX_GUESSES:
                    break
                guessed += 1
            elif looked >= MAX_LOOKUPS:
                return out
            else:
                looked += 1
            body, line = _line_of(raw)
            try:
                fp = resolve(body)
            except Exception:      # noqa: BLE001 - a check never breaks a send
                fp = None
            if fp is None:
                continue
            covered = end
            key = str(fp)
            if not any(o["path"] == key for o in out):
                name = body.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1] or body
                if line:
                    name = f"{name}:{line}"
                out.append({"mention": raw, "path": key, "link": link_for(name, fp, line)})
            break
    return out


def warning(found: list[dict]) -> str:
    """The note returned with the tool's answer; '' when there is none."""
    if not found:
        return ""
    lines = [f"Link check: posted as you wrote it, but {len(found)} "
             f"mention{'s' if len(found) != 1 else ''} of a file or folder "
             f"{'are' if len(found) != 1 else 'is'} not a clickable link. Every file, folder, "
             "picture or page you name is [its name](its absolute path); a bare name, a "
             "plain path or a path in a code span is wrong. Next time write:"]
    for f in found[:MAX_LISTED]:
        lines.append(f"- {f['mention']} → {f['link']}")
    if len(found) > MAX_LISTED:
        lines.append(f"- and {len(found) - MAX_LISTED} more")
    return "\n".join(lines)


# ---- The links the page draws (#450) ----------------------------------------
# page_links(text) reads a message the way the pages' shared link block does
# (index.html, session.html, fileview.html: "Links in rendered text"), so the
# hub checks exactly the links the person will click: a Markdown link, a code
# span and a path in running text, each with its target as the page opens it.
# tests/test_link_parity.py runs the page's own code on the same made-up text
# and fails when the two disagree. A *hard* link is drawn as a link whatever
# the hub says; a *soft* one (#433) reads as plain text until the hub has its
# place, so only a hard one can ever look like a link that does not open.
_JS_ESC = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}
_esc = lambda s: re.sub(r'[&<>"]', lambda m: _JS_ESC[m.group(0)], s)   # noqa: E731


def _unesc(s: str) -> str:
    return (s or "").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"') \
        .replace("&#39;", "'").replace("&amp;", "&")


_A = re.ASCII
_ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|~/|/)")
_BARE_EXT = ("md|txt|py|js|ts|tsx|jsx|html|css|json|yaml|yml|toml|csv|pdf|sh|ps1|sql|xml|log|ini|cfg"
             "|png|jpg|jpeg|gif|webp|svg|bmp|PNG|JPG|JPEG|GIF|WEBP|SVG|BMP")
_BARE_EXT_SOFT = ("docx|xlsx|pptx|doc|xls|ppt|odt|ods|odp|rtf|tsv|jsonl|ipynb|epub|zip"
                  "|DOCX|XLSX|PPTX|DOC|XLS|PPT|PDF|ZIP|MD|TXT|HTML|CSV")
_BARE_RE = re.compile(r"^\w[\w-]*\.(?:" + _BARE_EXT + r")\Z", _A)
_SOFT_EXT_RE = re.compile(r"\.(?:" + _BARE_EXT + "|" + _BARE_EXT_SOFT + r")\Z", _A)
_SPACED_NAME_RE = re.compile(r"^[\w#][\w#&(),'. -]*\.(?:" + _BARE_EXT + r")\Z", _A)
_REL_PATH_SPACED_RE = re.compile(
    r"^(?:\.\.?[\\/]|…[\\/])?[\w.#&(),'-]+[\\/](?:[\w.#&(),'-]+(?: [\w.#&(),'-]+)*[\\/])*"
    r"[\w.#&(),'-]+(?: [\w.#&(),'-]+)*\.\w{1,8}\Z", _A)
_ABBREV_RE = re.compile(r"^(?:\.\.\.|\u2026)[\\/]")
_EXT8 = re.compile(r"\.\w{1,8}\Z", _A)


def split_line(s: str) -> tuple[str, int]:
    """splitLine: "a.py:12" / "a.java#L12" → (the path, its line)."""
    s = s or ""
    m = re.search(r":(\d+)(?:[-:]\d+)?\Z", s, _A) or re.search(r"#L(\d+)(?:C\d+)?(?:-L?\d+(?:C\d+)?)?\Z", s, _A)
    if m and _EXT8.search(s[:m.start()]):
        return s[:m.start()], int(m.group(1))
    return s, 0


def _file_ext_ok(t: str) -> bool:
    return bool(re.search(r"\.\w*[A-Za-z]\w*\Z", t, _A))


def _not_one_name(t: str) -> bool:
    return bool(re.search(r'[*?<>|"]', t)) or bool(re.search(r"\.[A-Za-z]\w{0,7} \S", t, _A))


def _soft_place(t: str) -> bool:
    if not t or len(t) <= 1 or len(t) > 400 or re.search(r'[<>|"*?\n\t]|\s{2}|^[\s-]|\s\Z', t):
        return False
    if _not_one_name(t) or (_EXT8.search(t) and not _file_ext_ok(t)):
        return False
    if _ABS_PATH_RE.search(t):
        return True
    if re.search(r"[\\/]", t):
        return not re.search(r"\s", re.split(r"[\\/]", t)[0])
    return bool(_SOFT_EXT_RE.search(t))


def _looks_file(s: str, spaced: bool = False) -> bool:
    t = split_line((s or "").strip())[0]
    if not _file_ext_ok(t) or _not_one_name(t):
        return False
    if _ABS_PATH_RE.search(t):
        return bool(re.search(r"\S+\.\w{1,8}\Z", t, _A))
    if spaced:
        return bool(_REL_PATH_SPACED_RE.search(t) or _BARE_RE.search(t))
    return bool(re.search(r"^(?:\.\.?[\\/]|…[\\/])?(?:[\w.-]+[\\/])+[\w.-]+\.\w{1,8}\Z", t, _A)
                or _BARE_RE.search(t))


def _looks_dir(s: str) -> bool:
    t = (s or "").strip()
    return bool((re.search(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/\s]|~/)", t) and not _EXT8.search(t)
                 and not re.search(r'[<>|?*"]|\s{2}', t) and not _not_one_name(t))
                or re.search(r"^/(?:Users|home)/\S*/\Z", t))


def _win_path_sure(p: str) -> bool:
    return all(" " not in s or (re.match(r"[A-Z0-9#]", s) and len(s.split(" ")) <= 4)
               for s in re.split(r"[\\/]", p))


def _place_dir_ok(p: str, relative: bool) -> bool:
    if _ABBREV_RE.search(p):
        return True
    if relative:
        return bool(re.search(r"#|[\\/]\Z|^[A-Z.]", p))
    if re.search(r"^~/.", p):
        return True
    if re.search(r"^(?:[A-Za-z]:[\\/]|\\\\)", p):
        return bool(re.search(r"^(?:[A-Za-z]:[\\/]|\\\\)[^\\/]", p))
    return bool(re.search(r"^/[^/]+/.", p) or re.search(r"^/[^/]+/\Z", p))


def _link_re() -> re.Pattern:
    """The page's LINK_RE, as Python reads it (a lookbehind of one width)."""
    c, f = r"""(?:[^\s"'<>|?*,;:)\]\\/&]|&amp;)""", r"""(?:[^\s"'<>|?*,;:)\]\\/&.]|&amp;)"""
    dir_ = c + r"+(?: (?!(?:\.\.\.|\u2026)[\\/])" + c + r"+)*"
    file = r"(?:" + f + r"+ )*" + c + r"*\.\w{1,8}"
    line, pre = r"(?::\d+(?::\d+)?)?", r"(^|[\s(*_])"
    nix_ch = r"""(?:[^\s"'<>|?*,;)\]&]|&amp;)"""
    not_after_nix = r"""(?<![^\s"'<>|?*,;)\]&])(?<!&amp;)"""
    w = r"(?:[\w#+@-]|&amp;)"
    sp = r"[A-Z0-9#]" + w + r"*(?: " + w + r"+){1,3}"
    sp_last = r"[A-Z0-9#]" + w + r"*(?: " + w + r"+){0,2} " + w + r"+\.\w{1,8}"
    nix_u = r"""(?:[^\s"'<>|?*,;)\]&\\/]|&amp;)"""
    rel = r"[\w.#-]"
    rel_pre = r"(?:\.\.?[\\/]|…[\\/])?"
    return re.compile("|".join([
        r"\[([^\[\]\n]+)\]\(((?:[^()\n]|\([^()\n]*\))+)\)",
        pre + r"((?:https?|file)://[^\s<*]+)",
        pre + r"((?:[A-Za-z]:[\\/]|\\\\)(?:" + dir_ + r"[\\/])*" + file + line
        + r"|(?:[A-Za-z]:[\\/]|\\\\(?=\w))(?:(?:" + sp + "|" + c + r"+)[\\/])*(?:" + sp + "|" + c + r"+)?)(?![\w\\/-])",
        r"(^|[\s*]|" + not_after_nix + r"[(_])((?:~/|/)(?:(?:" + sp + "|" + nix_u + r"+)/)*(?:" + sp_last + "|"
        + nix_u + r"*\.\w{1,8})" + line
        + r"|(?:~/|/)" + nix_ch + r"*\.\w{1,8}" + line
        + r"|(?:~|/(?:" + sp + "|" + nix_u + r"+))(?:/(?:" + sp + "|" + nix_u + r"+))*/?)(?![\w\\/-])",
        r"(^|[\s(*]|(?<![\w.#\\/-])_)(" + rel_pre + rel + r"+[\\/](?:(?:" + sp + "|" + rel + r"+)[\\/])*(?:"
        + sp_last + "|" + rel + r"+\.\w{1,8})" + line
        + "|" + rel_pre + rel + r"+[\\/](?:(?:" + sp + "|" + rel + r"+)[\\/])*(?:" + sp + "|" + rel + r"+)?"
        + r"|\w[\w-]*\.(?:" + _BARE_EXT + "|" + _BARE_EXT_SOFT + r")" + line + r")(?=[\s.,;:)\]]|\Z)",
        r"\b(room-[0-9a-f]{8})\b",
    ]), _A)


_LINK_RE = _link_re()
_OLD_REL_RE = re.compile(r"^(?:(?:\.\.?[\\/]|…[\\/])?(?:[\w.-]+[\\/])+[\w.-]+\.\w{1,8}|\w[\w-]*\.(?:"
                         + _BARE_EXT + r"))(?::\d+(?::\d+)?)?\Z", _A)


def _file_of_url(u: str) -> tuple[str, int] | None:
    """A file:// URL, or a hub file view URL (/fileview?path=), as (path,
    line); None for any other address."""
    from urllib.parse import parse_qs, unquote, urlsplit
    if re.match(r"file:", u, re.I):
        p = re.sub(r"^file:", "", u, flags=re.I)
        try:
            p = unquote(p, errors="strict")
        except (UnicodeDecodeError, ValueError):
            pass
        if re.match(r"^///[A-Za-z]:", p):
            p = p[3:]
        elif re.match(r"^//[^/]", p):
            p = "\\\\" + p[2:].replace("/", "\\")
        else:
            p = re.sub(r"^//", "", p)
        return split_line(p)
    try:
        x = urlsplit(u)
        port = x.port
    except ValueError:
        return None
    if x.path != "/fileview":
        return None
    # Only this hub's file view is a file link (the page's hubUrlOf): another
    # website's or another port's /fileview is a web page (#450 review 1).
    import hub_links
    if x.scheme not in ("http", "https") or not hub_links.hub_origin(x.hostname or "", port, x.scheme):
        return None
    q = parse_qs(x.query)
    p = (q.get("path", [""])[0] or "").strip()
    if not p or re.search(r'[<>*?"|]', p):
        return None
    ln = q.get("line", ["0"])[0]
    return p, int(ln) if ln.isdigit() else 0


def _hub_port() -> int:
    import hub_links
    return hub_links.hub_port()


def _trim_url_tail(u: str) -> str:
    while True:
        m = re.search(r"(?:[.,;:!?]|&quot;|&#39;|&gt;)\Z", u)
        if m:
            u = u[:m.start()]
        elif u.endswith(")") and u.count("(") < u.count(")"):
            u = u[:-1]
        else:
            return u


def _md_target(target: str) -> tuple[str, int, bool] | None:
    """mdLinkHtml: what [words](target) opens, as (path, line, hard), or None
    when it is no file link (a web page, an anchor, a task, a message)."""
    t = _unesc(re.sub(r"^&lt;([\s\S]*)&gt;\Z", r"\1", target.strip()))
    if (t.startswith("#") and not re.search(r"[\s\\/]", t) and not _SOFT_EXT_RE.search(t)) \
            or re.match(r"mailto:", t, re.I):
        return None
    if re.match(r"^[\w.-]+:\d+/(?:session|fileview)\?", t, _A):
        t = "http://" + t
    if re.match(r"(?:https?|file):", t, re.I):
        f = _file_of_url(t)
        return (f[0], f[1], True) if f else None
    if re.match(r"^/fileview\?", t):
        f = _file_of_url(f"http://127.0.0.1:{_hub_port()}" + t)
        return (f[0], f[1], True) if f else None
    if re.match(r"^/session\?|^(?:/?\?task=)?room-[0-9a-f]{8}\Z|^/(?:fileview|session)?(?:\?|\Z)", t):
        return None
    p = t
    if re.search(r"%[0-9A-Fa-f]{2}", p):
        from urllib.parse import unquote
        try:
            p = unquote(p, errors="strict")
        except (UnicodeDecodeError, ValueError):
            pass
    path, line = split_line(p)
    # A POSIX name may hold ? or " (#450 review 2): an absolute target written as a link is that file.
    if re.match(r"(?:/|~/)", p) and re.search(r'[?"]', p) and not re.search(r"[*<>|\n\t]", p) \
            and (_file_ext_ok(path) or p.endswith("/")):
        return path, line, True
    if _looks_file(p) or _looks_dir(p):
        return path, line, True
    if _looks_file(p, True) or (_SPACED_NAME_RE.search(path) and not _not_one_name(path)) or _soft_place(path):
        return path, line, False
    return None


def _code_target(body: str) -> tuple[str, int, bool] | None:
    """codeSpanHtml: what a `code span` opens, as _md_target says."""
    t = body.strip()
    if re.match(r"^room-[0-9a-f]{8}\Z", t):
        return None
    if re.match(r"^(?:https?|file)://\S+\Z", t, re.I):
        f = _file_of_url(t)
        return (f[0], f[1], True) if f else None
    path, line = split_line(t)
    if _looks_file(t, True) or _looks_dir(t):
        return path, line, True
    if _soft_place(path):
        return path, line, False
    return None


_FENCE_OPEN = re.compile(r"^([ \t]*)(`{3,}|~{3,})[ \t]*([^`\s]*)[^`\n]*\Z")
_SPAN_RE = re.compile(r"\\\\|\\([`\[\]!])|(`+)([^`\n]|[^`\n][^\n]*?[^`\n])\2(?!`)"
                      r"|!\[([^\[\]\n]*)\]\(\s*<?([^()\s<>]+(?:\([^()\s]*\)[^()\s<>]*)*)>?"
                      r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'))?\s*\)")
_PH = "\ue005"      # where a code span or a fence was: no path runs across it


def _msub(rx, repl, s: str, pos: list[int]) -> tuple[str, list[int]]:
    """re.sub over ``s`` that keeps ``pos``, the offset in the original text
    of each character of ``s``: kept characters keep theirs, a replacement's
    take its match's start."""
    out, opos, last = [], [], 0
    for m in rx.finditer(s):
        out.append(s[last:m.start()])
        opos.extend(pos[last:m.start()])
        r = repl(m) if callable(repl) else repl
        out.append(r)
        if r == m.group(0):
            opos.extend(pos[m.start():m.end()])
        else:
            opos.extend([pos[m.start()] if m.start() < len(pos) else -1] * len(r))
        last = m.end()
    out.append(s[last:])
    opos.extend(pos[last:])
    return "".join(out), opos


def _at(text: str, start: int, end: int, want: str) -> int:
    """Where ``want`` starts in text[start:end] (the original text of a
    match), -1 when it is not there as written."""
    if start < 0 or end <= start:
        return -1
    i = text.find(want, start, end)
    return i


def page_links(text: str) -> list[dict]:
    """The links to a file or folder the page draws in ``text``, in order:
    [{"text": the words shown, "target": as written, "path": the path the
    link opens, "line": its line (0), "hard": drawn as a link whatever the
    hub says, "kind": "md" | "code" | "text", "at": where ``target`` starts
    in ``text`` (-1 when it cannot be placed)}]. An abbreviation ("…/x.md")
    and a picture's ![image] are left out: the page fills or shows those
    itself. Only the first MAX_TEXT characters are read (check says so)."""
    if not isinstance(text, str) or not text.strip():
        return []
    s = text[:MAX_TEXT]
    pos = list(range(len(s)))
    s, pos = _msub(re.compile(r"\r\n?"), "\n", s, pos)
    s, pos = _msub(re.compile(r"^---[ \t]*\n[\s\S]*?\n---[ \t]*(?=\n|\Z)"), _PH, s, pos)
    # fenced blocks: one placeholder each, as the page reads them
    ls, starts, k = s.split("\n"), [], 0
    for ln in ls:
        starts.append(k)
        k += len(ln) + 1
    parts: list[tuple[str, list[int]]] = []
    i = 0
    while i < len(ls):
        st = starts[i]
        m = _FENCE_OPEN.match(ls[i])
        if not m:
            parts.append((ls[i], pos[st:st + len(ls[i])]))
            i += 1
            continue
        close = re.compile(r"^[ \t]*" + ("~" if m.group(2)[0] == "~" else "`") + "{" + str(len(m.group(2))) + r",}[ \t]*\Z")
        j = i + 1
        while j < len(ls) and not close.match(ls[j]):
            j += 1
        g1 = m.group(1)
        parts.append((g1 + _PH, pos[st:st + len(g1)] + [pos[st + len(g1)] if st + len(g1) < len(pos) else -1]))
        i = j + 1
    s, pos = "", []
    for n, (ps, pp) in enumerate(parts):
        if n:
            s += "\n"
            pos.append(-1)
        s += ps
        pos.extend(pp)
    s, pos = _msub(re.compile(r"<!--[\s\S]*?-->"), "", s, pos)
    order: list[tuple[int, dict]] = []

    def span(m):
        if m.group(0) == "\\\\":
            return m.group(0)
        if m.group(2) is not None:
            body = m.group(3).strip() if len(m.group(2)) > 1 else m.group(3)
            t = _code_target(body)
            if t:
                tgt = body.strip()
                lead = len(m.group(3)) - len(m.group(3).lstrip())
                o = m.start(3) + lead
                at = pos[o] if o < len(pos) and text[pos[o]:pos[o] + len(tgt)] == tgt else -1
                order.append((pos[m.start()], {"text": body, "target": tgt, "path": t[0], "line": t[1],
                                          "hard": t[2], "kind": "code", "at": at}))
        return _PH
    # the spans are found on s and its offsets: ``pos`` is read before the sub
    s, pos = _msub(_SPAN_RE, span, s, pos)
    # Each line is read on its own, escaped as the page escapes it; every
    # escaped character keeps the original offset of the one it stands for.
    k = 0
    for ln in s.split("\n"):
        lp = pos[k:k + len(ln)]
        e, ep = [], []
        for c, o in zip(ln, lp):
            ec = _esc(c)
            e.append(ec)
            ep.extend([o] * len(ec))
        e = "".join(e)

        def orig(g, m=None):
            return ep[m.start(g)] if m.start(g) < len(ep) else -1

        for m in _LINK_RE.finditer(e):
            at0 = ep[m.start()] if m.start() < len(ep) else -1
            md_txt, md_url, url, win, nix, rel = m.group(1), m.group(2), m.group(4), m.group(6), m.group(8), m.group(10)
            if md_txt is not None:
                t = _md_target(md_url)
                if t and not _ABBREV_RE.search(t[0]):
                    tgt = _unesc(md_url.strip())
                    bare = re.sub(r"^<([\s\S]*)>\Z", r"\1", tgt)
                    lo, hi = orig(2, m), (ep[m.end(2) - 1] + 1 if m.end(2) - 1 < len(ep) else -1)
                    at = _at(text, lo, hi, bare)
                    order.append((at0, {"text": _unesc(md_txt), "target": bare, "path": t[0],
                                        "line": t[1], "hard": t[2], "kind": "md", "at": at}))
                continue
            if url is not None:
                u = _unesc(_trim_url_tail(url))
                f = _file_of_url(u)
                if f:
                    o = orig(4, m)
                    at = o if text[o:o + len(u)] == u else -1
                    order.append((at0, {"text": u, "target": u, "path": f[0], "line": f[1], "hard": True,
                                        "kind": "text", "at": at}))
                continue
            g = 6 if win is not None else 8 if nix is not None else 10
            pth = m.group(g)
            if pth is None:
                continue
            path, line = split_line(_unesc(pth))
            if _EXT8.search(path):
                if not _file_ext_ok(path) or (win is not None and not _win_path_sure(win)):
                    continue
                soft = (bool(re.search(r"(?:^|[\\/])#[^\\/]* ", win)) if win is not None
                        else " " in nix if nix is not None else not _OLD_REL_RE.search(rel))
            else:
                pth = re.sub(r"[.:!]+\Z", "", pth)
                path, line = _unesc(pth), 0
                if not _place_dir_ok(path, rel is not None):
                    continue
                soft = True
            if _ABBREV_RE.search(path):
                continue
            tgt = _unesc(pth)
            o = orig(g, m)
            at = o if text[o:o + len(tgt)] == tgt else -1
            order.append((at0, {"text": tgt, "target": tgt, "path": path, "line": line,
                                "hard": not soft, "kind": "text", "at": at}))
        k += len(ln) + 1
    # code spans were read before the running text (as the page does); both
    # are ordered by where they stand in the text
    order.sort(key=lambda x: x[0])
    return [d for _, d in order]


# At most this many links of one text are checked (each a resolve, a name
# search at worst).
MAX_LINKS = 60


def check_links(text: str, verdict: Callable[[str], dict]) -> tuple[list[dict], int]:
    """Each file link the page draws in ``text`` (page_links), with the hub's
    verdict on it: ``verdict(path) -> {"status": "ok" | "fixed" | "broken" |
    "unchecked", "fix": the path to write instead (fixed), "why": what is
    wrong, "close": files of a close name}``. A fixed link carries ``link``,
    the link to write. One entry per path and line; ``spans`` holds every
    place it is written ([at, target, kind]). Also how many more links were
    left unchecked (past MAX_LINKS)."""
    out: list[dict] = []
    seen: dict[tuple[str, int], dict] = {}
    left = 0
    for lk in page_links(text):
        key = (lk["path"], lk["line"])
        if key in seen:
            seen[key]["spans"].append([lk["at"], lk["target"], lk["kind"]])
            continue
        if len(out) >= MAX_LINKS:
            left += 1
            seen[key] = {"spans": []}
            continue
        try:
            v = verdict(lk["path"]) or {}
        except Exception:      # noqa: BLE001 - a check never breaks a send
            v = {"status": "unchecked", "why": "the check of this link failed"}
        item = {k: lk[k] for k in ("text", "target", "path", "line", "hard", "kind")}
        item.update(status=v.get("status") or "broken", why=v.get("why") or "",
                    spans=[[lk["at"], lk["target"], lk["kind"]]])
        if v.get("at") or v.get("fix"):
            # the file the page opens for it (the corpus asserts it is the file written)
            item["opens"] = v.get("at") or v.get("fix")
        if v.get("fix"):
            item["fix"] = v["fix"]
            words = lk["text"] if lk["kind"] == "md" else (
                lk["path"].rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1] or lk["path"])
            item["link"] = link_for(words, Path(v["fix"]), lk["line"])
        if v.get("close"):
            item["close"] = list(v["close"])
        out.append(item)
        seen[key] = item
    return out, left


def fixed_text(text: str, links: list[dict]) -> str:
    """``text`` with each fixed link pointing at its right place, the words
    as written: only where the page draws that link (its spans), nothing
    else in the text; what is not fixed stays as it was."""
    edits: list[tuple[int, int, str]] = []
    for lk in links:
        if lk.get("status") != "fixed" or not lk.get("fix"):
            continue
        new = lk["fix"] + (f":{lk['line']}" if lk["line"] else "")
        for at, target, kind in lk.get("spans") or []:
            if not isinstance(at, int) or at < 0 or text[at:at + len(target)] != target:
                continue
            rep = new
            if kind == "md" and re.search(r"[()]", new) and not text[:at].endswith("<"):
                rep = f"<{new}>"
            edits.append((at, at + len(target), rep))
    last = len(text) + 1
    for a, b, rep in sorted(edits, reverse=True):
        if b > last:          # two links over the same characters: the first one wins
            continue
        text = text[:a] + rep + text[b:]
        last = a
    return text


def check(text: str, resolve: Callable[[str], Path | None], verdict: Callable[[str], dict]) -> dict:
    """The one link check of a text an agent writes (#450, GitHub issue 74):
    its file links as the page draws them, each ok, fixed, broken or
    unchecked (check_links), and the files it names without a link
    (unlinked). ``complete`` is False, and ``ok`` with it, when some of the
    text or of its links was not checked (``unchecked`` says what): a check
    never calls clean what it did not read."""
    links, left = check_links(text, verdict)
    unchecked = []
    if isinstance(text, str) and len(text) > MAX_TEXT:
        unchecked.append(f"the text after its first {MAX_TEXT} characters "
                         f"({len(text) - MAX_TEXT} more): check it in a second call")
    if left:
        unchecked.append(f"{left} more link{'s' if left != 1 else ''} after the first {MAX_LINKS}: "
                         "check them in a second call")
    complete = not unchecked
    return {"links": links, "unlinked": unlinked(text, resolve), "complete": complete,
            "unchecked": unchecked,
            "ok": complete and all(x["status"] == "ok" for x in links)}


def links_note(links: list[dict]) -> str:
    """What the writer is told about its links that do not open; '' when
    every one does."""
    bad = [x for x in links if x.get("status") != "ok"]
    if not bad:
        return ""
    lines = [f"Link check: {len(bad)} link{'s' if len(bad) != 1 else ''} to a file "
             f"{'do' if len(bad) != 1 else 'does'} not open as written. Before you write a link, "
             "call ensemble_check_links and use its fixed links:"]
    for x in bad[:MAX_LISTED]:
        if x["status"] == "fixed":
            lines.append(f"- {x['target']} → {x['link']} ({x['why']})")
        elif x["status"] == "unchecked":
            lines.append(f"- {x['target']}: not checked ({x['why']}); check it again alone")
        else:
            tail = f"; close: {', '.join(x['close'][:3])}" if x.get("close") else ""
            lines.append(f"- {x['target']}: {x['why']}{tail}")
    if len(bad) > MAX_LISTED:
        lines.append(f"- and {len(bad) - MAX_LISTED} more")
    return "\n".join(lines)


def note(result: dict) -> str:
    """The note returned with a tool's answer for check(): the links that do
    not open, then the mentions without a link; '' when all is well."""
    cut = result.get("unchecked") or []
    cut_note = ("Link check: not all checked: " + "; ".join(cut) + ".") if cut else ""
    return "\n\n".join(x for x in (links_note(result.get("links") or []), cut_note,
                                   warning(result.get("unlinked") or [])) if x)

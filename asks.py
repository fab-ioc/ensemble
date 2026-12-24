"""Asks: the questions an agent marks for the person in a message, each
answered on its own with one click (GitHub issue 7, #163).

**The marker.** A line of its own that starts ``Ask:`` is one ask; the list
right under it, if any, is its options::

    Ask: Which colour should the badge be?
    - Amber (recommended): it is the colour that means "needs you"
    - Grey: quieter

    Ask (yes/no): Restart the hub tonight?

    Ask: What should the empty list say?

It reads as plain text wherever it is copied, folded or quoted, and it is the
shape both Claude and Codex already write: the line may carry list, quote or
heading marks and bold (``1. **Ask:** …``, ``- Ask: …``, ``**Ask (yes/no):**
…``), and the options may be any list (``-``, ``*``, ``1.``, ``a)``),
indented under a numbered ask or not. Nothing in a fenced code block is an
ask, so the rule can be quoted.

**Kinds.** An ask with options is a ``decision``; one whose options are just
Yes and No, or that says ``(yes/no)``, is ``yesno``; one with neither is
``open`` (a comment only). An ask with no list gets its options from its
words when they name them, and Yes and No when it is not a wh-question
(:func:`inline`, GitHub issue 16); ``Ask (open):`` keeps the comment alone. At most one option is recommended: the first one
marked ``(recommended)`` (or ``[recommended]``, ``— recommended``, a leading
``Recommended:``).

**An option's label** is what its button says and what the answer sends: the
bold words it starts with, else its words up to the first `` — ``, `` - `` or
``: ``. The rest is its detail.

The page parses the same way (``parseAsks`` in session.html); the tests hold
the two to the same answers. The hub parses only to check an answer against
the message it answers, to word the answer, and to find the asks still open
(the Needs you list).

**Answers** are kept in the room's points ledger (``asks``: message id → ask
number → the answer), once per ask from any device, and sent as the person's
message, ``Re “<ask>”: <option>`` with their comment under it — a point like
any other.
"""
from __future__ import annotations

import bounded
import changes
import chat_log
import chat_store
import db_inbox
import functools
import json
import re
import os
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

_d = None   # the dashboard module (bind)


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


QUESTION_MAX = 200      # an ask's words kept and quoted
LABEL_MAX = 80          # an option's label
CACHE_S = 5.0           # the open asks of every room are worked out at most this often

_FENCE = re.compile(r"^[ \t]*(```|~~~)")
_QUOTE = re.compile(r"^[ \t]*>[ \t]?")
_ASK = re.compile(
    r"^(?P<ind>[ \t]*)(?P<lead>(?:(?:#{1,6}|[-*+]|[0-9]{1,3}[.)])[ \t]+)*)"
    r"(?:\*\*|__)?[ \t]*ask(?:[ \t]*\((?P<kind>[^)\n]{1,24})\))?[ \t]*(?:\*\*|__)?[ \t]*:"
    r"[ \t]*(?:\*\*|__)?[ \t]*(?P<q>.*)$", re.I)
_ITEM = re.compile(r"^(?P<ind>[ \t]*)(?:[-*+]|[0-9]{1,3}[.)]|[A-Za-z][.)])[ \t]+(?P<t>\S.*)$")
_LIST_LEAD = re.compile(r"(?:[-*+]|[0-9]{1,3}[.)])[ \t]+")
# The page reads the same lines and spaces: every line break its "." stops at
# is a new line, and every other space either language trims is a plain one.
_LINE_BREAKS = re.compile(r"\r\n?|[\u2028\u2029]")
_OTHER_SPACE = re.compile(r"[\x0b\x0c\x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u202f\u205f\u3000\ufeff]")
_CHECKBOX = re.compile(r"^\[[ xX]\][ \t]+")
_REC = re.compile(
    r"[ \t]*(?:\*\*|__|\*|_)?[(\[][ \t]*recommended[ \t]*[)\]](?:\*\*|__|\*|_)?"
    r"|[ \t]+[—–-][ \t]*(?:\*\*|__|\*|_)?recommended(?:\*\*|__|\*|_)?\.?[ \t]*$", re.I)
_REC_LEAD = re.compile(r"^(?:\*\*|__)?recommended(?:\*\*|__)?[ \t]*[:—–-][ \t]*(?:\*\*|__)?[ \t]*", re.I)
_BOLD_HEAD = re.compile(r"^(?:\*\*|__)(?P<l>[^*_\n]+?)(?:\*\*|__)[ \t]*(?P<rest>.*)$")
_SPLIT = re.compile(r"[ \t]+[—–][ \t]+|[ \t]+-{1,2}[ \t]+|:[ \t]+")
_MARKS = re.compile(r"\*\*|__|`")
# The links of an ask's words (bare, <…> or [text](…), with commas or "and"
# between) when it has no other words (P321, #351). One that links only ask
# cards (part=ask:<n>; "Ask: <a card's link>") is a reminder of those cards, not a
# question: it makes no card and the page shows the line as their chips. Any
# other ask that is only links is still asked, under a title of words.
_LINK = re.compile(r"<(https?://[^\s<>]+)>|\[[^\]\n]*\]\([ \t]*<?(https?://[^\s<>()]+)>?[ \t]*\)"
                   r"|(https?://[^\s<>]+)", re.I)
_LINK_GAP = re.compile(r"(?:[\s.,;]|\band\b)*", re.I)
_URL_TAIL = re.compile(r"[.,;:!?_]+$")
_CARD_PART = re.compile(r"ask:\d{1,4}")
# A link the question was cut inside (QUESTION_MAX), at its very end.
_CUT_LINK = re.compile(r"(?:\[[^\]\n]*\]\([ \t]*<?|<)?https?://[^\s<>]*$", re.I)


def _links(text: str) -> list[str]:
    """The links ``text`` is made of; [] when it has words besides links."""
    urls: list[str] = []
    rest = _LINK.sub(lambda m: urls.append(m.group(1) or m.group(2) or m.group(3)) or " ", _plain(text))
    return urls if urls and _LINK_GAP.fullmatch(rest) else []


def _card_link(url: str) -> bool:
    """``url`` is a link to an ask card of a hub message
    (/session?room=…&msg=…&part=ask:<n>, any host), as the page's refOfUrl
    reads it."""
    try:
        parts = urlsplit(_URL_TAIL.sub("", url))
        q = parse_qs(parts.query)
    except ValueError:
        return False
    return (parts.path == "/session" and bool((q.get("room") or [""])[0].strip())
            and bool((q.get("msg") or [""])[0].strip())
            and bool(_CARD_PART.fullmatch((q.get("part") or [""])[0].strip())))


def links_only(text: str) -> bool:
    """``text`` is only one or more links: no words to answer."""
    return bool(_links(text))


def reminder(text: str) -> bool:
    """``text`` is only links to ask cards: a reminder of those cards."""
    urls = _links(text)
    return bool(urls) and all(_card_link(u) for u in urls)


def title(question: str, who: str = "") -> str:
    """The words a list shows for an ask: its question, never a bare link
    (P321): "Question from <who>" for an ask that is only links, even one
    cut inside its last link."""
    t = _plain(question or "")
    rest = _LINK.sub(" ", _CUT_LINK.sub(" ", t))
    if rest == t or not _LINK_GAP.fullmatch(rest):
        return question
    return f"Question from {who}" if who else "Question"


_YESNO_TAG = re.compile(r"^(?:yes[ \t]*(?:/|-|or)[ \t]*no|y/n|yesno)$", re.I)
_OPEN_TAG = re.compile(r"^(?:open|free[ \t]*text|text)$", re.I)
# P409: "Ask (pick any):" — a card whose options are ticked, several at once.
_MULTI_TAG = re.compile(r"^(?:pick[ \t]+(?:any|several|many)|several|any|multi(?:ple|[ \t-]*select)?)$", re.I)


def _indent(s: str) -> int:
    return len(s.replace("\t", "    "))


def _plain(s: str) -> str:
    return " ".join(_MARKS.sub("", s or "").split())


def _option(text: str) -> dict | None:
    t = _CHECKBOX.sub("", text.strip())
    rec = False
    if _REC_LEAD.match(t):
        t, rec = _REC_LEAD.sub("", t, count=1), True
    if _REC.search(t):
        t, rec = _REC.sub("", t, count=1).strip(), True
    m = _BOLD_HEAD.match(t)
    if m:
        label, detail = m.group("l"), re.sub(r"^[ \t]*[:—–-]+[ \t]*", "", m.group("rest"))
    else:
        s = _SPLIT.search(t)
        label, detail = (t[:s.start()], t[s.end():]) if s else (t, "")
    label = _plain(label).rstrip(".:;,").strip()
    if len(label) > LABEL_MAX:
        label = label[:LABEL_MAX - 1].rstrip() + "…"
    if not label:
        return None
    return {"label": label, "detail": _plain(detail), "recommended": rec}


# ---------------------------------------------------------------------------
# Options in the words (GitHub issue 16, #195): an ask with no list under it
# still gets buttons when its words give them. Read from the agents' real
# questions: "Options: (1) …, (2) …, or (3) …", "(a) … or (b) …", "A, or
# B?", "Who? Just you, your family, or outside users?", "The card offers
# three choices: A, B, or C.", "… (recommended)? Or do you want B, or C?";
# two questions in one ask ("…? And do you approve …?") are two asks; a
# question that is not a wh-question is answered Yes or No. Only a wh-question
# with no options in its words keeps a comment box alone. The page has the
# same rules (askInline in session.html).
# ---------------------------------------------------------------------------

_SENTENCE = re.compile(r"(?<=[?!.])[ \t]+(?=[\"'(*_]*[A-Z0-9])")
_WH = re.compile(r"^(?:(?:on|in|at|by|for|from|to|with|until|since)[ \t]+)?(?:what|which|who|whom|whose|where|when|why|how)\b", re.I)
_AUX = re.compile(r"^(?:should|shall|can|could|may|might|must|will|would|do|does|did|is|are|was|were|am|have|has|had)\b", re.I)
_JOIN = re.compile(r"^(?:and|also|plus|so|then)\b[ \t]*,?[ \t]*", re.I)
_OR = re.compile(r"^or\b[ \t]*,?[ \t]*", re.I)
_EG = re.compile(r"^(?:for example|for instance|e\.g\.|such as|like)[ \t]*[,:]?[ \t]+", re.I)
_TAIL = re.compile(r"^(?:for example|for instance|e\.g\.|such as|meaning|i\.e\.|that is|with|which|since|because|so that)\b", re.I)
_SUB = re.compile(r"^(?:when|if|once|after|before|while|as soon as)\b", re.I)
_LEAD_LABEL = re.compile(r"^([^:?]{1,40}):[ \t]+")
_ASKER = re.compile(r"^(?:should|shall|can|could|may|will|would|do|did)[ \t]+(?:i|we|you)[ \t]+"
                    r"(?:(?:rather|want|like|prefer)[ \t]+(?:me[ \t]+|us[ \t]+)?(?:to[ \t]+)?)?", re.I)
_CHOOSER = re.compile(r"^(?:do|would)[ \t]+you[ \t]+(?:want|prefer|rather)\b", re.I)
_NOT = re.compile(r"^(?:not|no|nope|otherwise|never)$", re.I)
_PICKER = re.compile(r"^(?:(?:should|shall)[ \t]+(?:i|we)|(?:do|would)[ \t]+you[ \t]+(?:want|prefer|rather))\b", re.I)
_INLINE_REC = re.compile(
    r"[ \t]*\([ \t]*(?:my[ \t]+|i(?:'d|[ \t]+would)?[ \t]+)?recommend(?:ed|ation)?\b[^)]*\)"
    r"|,?[ \t]+which[ \t]+i(?:'d|[ \t]+would)?[ \t]+recommend\b"
    r"|[ \t]+[—–-][ \t]+(?:my[ \t]+)?recommend(?:ed|ation)\b", re.I)
_REC_NO = re.compile(r"\bI(?:'d|[ \t]+would)?[ \t]+(?:recommend|suggest)[ \t]+(?:no|not|against)\b", re.I)
_REC_YES = re.compile(r"\bI(?:'d|[ \t]+would)?[ \t]+(?:recommend|suggest)[ \t]+(?:yes|it|that|so|both|starting|doing|going)\b"
                      r"|\(recommended\)|\bmy recommendation is yes\b", re.I)
_ENUM = re.compile(r"(?:^|(?<=[ \t:,;]))\(?([1-9]|[a-hA-H])\)[ \t]+")
_LAST_OR = re.compile(r",[ \t]+or[ \t]+", re.I)
_BARE_OR = re.compile(r"[ \t]+or[ \t]+", re.I)
_COMMA = re.compile(r",[ \t]+")
_LABEL_CUT = re.compile(r",[ \t]+(?![#0-9])")      # not in "#214, #217"
_ENDS = re.compile(r"[ \t?.!;,:]+$")
_QMARK = re.compile(r"\?[ \t*_\"')]*$")


def _mask(s: str) -> str:
    """``s`` with every parenthesis and what it holds blanked out (same
    length), so a comma or an "or" in brackets splits nothing."""
    out, depth = [], 0
    for ch in s:
        if ch == "(":
            depth += 1
        out.append("\0" if depth else ch)
        if ch == ")" and depth:
            depth -= 1
    return "".join(out)


def _top(s: str, rx) -> list:
    """The top-level matches of ``rx`` in ``s`` (none inside brackets)."""
    return list(rx.finditer(_mask(s)))


def _words(s: str) -> int:
    return len(_mask(s).split())


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _inline_option(item: str) -> dict | None:
    t, rec = item.strip(), False
    if _INLINE_REC.search(t):
        t, rec = _INLINE_REC.sub("", t, count=1), True
    t = _ENDS.sub("", _OR.sub("", _ASKER.sub("", t.strip(), count=1), count=1)).strip()
    cut = _top(t, _LABEL_CUT)
    label, detail = (t[:cut[0].start()], t[cut[0].end():]) if cut else (t, "")
    if len(label) > LABEL_MAX:
        m = _mask(label)
        bare = " ".join("".join(c for c, k in zip(label, m) if k != "\0").split())
        aside = "; ".join(x.strip("() ") for x in re.findall(r"\([^()]*\)", label))
        if bare and aside:
            label, detail = bare, aside + ("; " + detail if detail else "")
    label = _ENDS.sub("", " ".join(label.split()))
    if len(label) > LABEL_MAX:
        label = label[:LABEL_MAX - 1].rstrip() + "…"
    if not label:
        return None
    return {"label": _cap(label), "detail": " ".join(detail.split()).rstrip(".;,"), "recommended": rec}


def _options(items: list[str]) -> list[dict]:
    """Options from the items of a list in the words: an item that only goes
    on about the one before it ("for example …", "meaning …") is its detail.
    Fewer than two, or more than six, is no list."""
    merged: list[str] = []
    for it in items:
        it = it.strip()
        if merged and (not it or _TAIL.match(it)):
            merged[-1] += ", " + it
        elif it:
            merged.append(it)
    out, seen = [], set()
    for it in merged:
        o = _inline_option(it)
        if o and o["label"].lower() not in seen:
            seen.add(o["label"].lower())
            out.append(o)
    return out if 2 <= len(out) <= 6 else []


def _or_items(t: str, multi: bool) -> list[str] | None:
    """``A, B, or C`` / ``A or B``: the items, or None when the words hold no
    "or". ``multi`` false: the part before the last ", or" is one item."""
    t = _ENDS.sub("", t.strip())
    last = _top(t, _LAST_OR)
    if last:
        head, tail = t[:last[-1].start()], t[last[-1].end():]
        if multi:
            return [head[a:b] for a, b in _cuts(head, _COMMA)] + [tail]
        return [head, tail]
    bare = _top(t, _BARE_OR)
    if len(bare) == 1 and not _top(t, _COMMA):
        return [t[:bare[0].start()], t[bare[0].end():]]
    return None


def _cuts(s: str, rx) -> list[tuple[int, int]]:
    spans, at = [], 0
    for m in _top(s, rx):
        spans.append((at, m.start()))
        at = m.end()
    spans.append((at, len(s)))
    return spans


def _enum_options(s: str) -> tuple[str, list[dict]] | None:
    """``(1) … (2) …`` / ``(a) … or (b) …`` in a sentence: the words before
    the first, and the options."""
    want, marks = None, []
    for m in _ENUM.finditer(s):
        v = m.group(1).lower()
        if want is None:
            if v not in ("1", "a"):
                continue
            want = v
        if v != want:
            continue
        marks.append(m)
        want = chr(ord(want) + 1)
    if len(marks) < 2:
        return None
    items = [s[m.end():(marks[k + 1].start() if k + 1 < len(marks) else len(s))] for k, m in enumerate(marks)]
    items = [re.sub(r"(?:,?[ \t]+or|,)[ \t]*$", "", _ENDS.sub("", it), flags=re.I) for it in items]
    opts = _options(items)
    return (s[:marks[0].start()], opts) if opts else None


def _colon_options(s: str) -> list[dict]:
    """"…: A, B, or C." — a list after a colon, joined by "or"."""
    m = _top(s, re.compile(r":[ \t]+"))
    if not m:
        return []
    items = _or_items(s[m[0].end():], True)
    return _options(items) if items else []


def _core(s: str) -> str:
    """The question itself: without a lead label ("Decision:"), a lead "And",
    a clause before it ("…, so what …", "When you …, should …")."""
    t = _JOIN.sub("", s.strip(), count=1)
    m = _LEAD_LABEL.match(t)
    if m and len(m.group(1).split()) <= 5:
        t = t[m.end():]
    so = _top(t, re.compile(r"[,;][ \t]+(?:so|but|then)[ \t]+", re.I))
    if so:
        t = t[so[-1].end():]
    if _SUB.match(t):
        c = _top(t, _COMMA)
        if c:
            t = t[c[0].end():]
    return _ENDS.sub("", t.strip())


def _alternatives(core: str) -> list[dict]:
    """"Should I A, or B?" / "buy or lease?": the alternatives it names."""
    if not _top(core, _LAST_OR):
        if _words(core) > 6:
            return []
        if _AUX.match(core) and not _PICKER.match(core):
            # "Is it red or blue?" names two answers; "Did you read or
            # review it?" asks yes or no: one word after the "or" is a choice
            # between it and the word before.
            bare = _top(core, _BARE_OR)
            if len(bare) != 1 or _top(core, _COMMA):
                return []
            head, tail = core[:bare[0].start()].split(), core[bare[0].end():].split()
            if len(head) < 2 or len(tail) != 1 or _NOT.match(tail[0]):
                return []       # "Is it ready or not?" asks yes or no
            return _options([head[-1], tail[0]])
    items = _or_items(core, bool(_CHOOSER.match(core)))
    if not items or _NOT.match(items[-1].strip()):
        return []           # "Start it now or not?" asks yes or no
    return _options(items)


def _yes_no(text: str) -> list[dict]:
    rec = "No" if _REC_NO.search(text) else "Yes" if _REC_YES.search(text) else ""
    return [{"label": x, "detail": "", "recommended": x == rec} for x in ("Yes", "No")]


def inline(text: str) -> list[dict]:
    """The asks the words of one question hold: ``[{question, options}]``,
    options [] for a wh-question that names none. [] when there is no
    question in it."""
    text = " ".join((text or "").split())
    if not text:
        return []
    sents = [s for s in _SENTENCE.split(text) if s.strip()]
    asked = any(_QMARK.search(s) for s in sents)
    groups: list[dict] = []
    pre: list[str] = []
    for s in sents:
        isq = bool(_QMARK.search(s)) or not asked
        if not groups:
            if not isq:
                pre.append(s)
                continue
            groups.append({"text": pre + [s], "core": s, "opts": None})
            pre = []
            continue
        g = groups[-1]
        if isq and not asked:
            g["text"].append(s)
        elif isq and _OR.match(s) and not g["opts"]:
            rest = _OR.sub("", s, count=1)
            items = _or_items(_ASKER.sub("", rest.strip(), count=1), True) or [rest]
            g["opts"] = _options([_core(g["core"])] + items) or None
            g["text"].append(s)
        elif isq and (_JOIN.match(s) or _AUX.match(s) or _WH.match(s)):
            groups.append({"text": [s], "core": s, "opts": None})
        elif isq and not g["opts"] and \
                (items := _or_items(_EG.sub("", s, count=1), True)) and \
                all(_words(x) <= 8 for x in items) and (opts := _options(items)):
            g["opts"] = opts
            g["text"].append(s)
        else:
            if not g["opts"]:
                found = _enum_options(s)
                g["opts"] = (found[1] if found else _colon_options(s)) or None
            g["text"].append(s)
    out = []
    for g in groups:
        opts = g["opts"]
        if not opts:
            found = _enum_options(g["core"])
            opts = found[1] if found else _colon_options(g["core"])
        if not opts:
            core = _core(g["core"])
            if _WH.match(core):
                opts = []
            else:
                opts = _alternatives(core) or _yes_no(" ".join(g["text"]))
        rec = [k for k, o in enumerate(opts) if o["recommended"]][:1]
        for k, o in enumerate(opts):
            o["recommended"] = [k] == rec
        out.append({"question": text if len(groups) == 1 else " ".join(g["text"]), "options": opts})
    return out


def _kind(opts: list[dict]) -> str:
    labels = sorted(o["label"].lower() for o in opts)
    return "yesno" if labels == ["no", "yes"] else "decision" if opts else "open"


def parse(text: str) -> list[dict]:
    """The asks a message marks, in order: ``{n, question, kind, options:
    [{label, detail, recommended}], recommended (index or -1), line, end}``
    (``line``..``end``: its lines, end exclusive). [] for an unmarked one."""
    lines = _OTHER_SPACE.sub(" ", _LINE_BREAKS.sub("\n", text or "")).split("\n")
    bare = [_QUOTE.sub("", ln, count=1) for ln in lines]
    fenced, out, i = False, [], 0
    while i < len(lines):
        ln = bare[i]
        if _FENCE.match(ln):
            fenced = not fenced
            i += 1
            continue
        m = None if fenced else _ASK.match(ln)
        if not m:
            i += 1
            continue
        start, nested = i, bool(_LIST_LEAD.search(m.group("lead") or ""))
        ind = _indent(m.group("ind"))
        q = re.sub(r"(?:\*\*|__)[ \t]*$", "", m.group("q")).strip()
        i += 1
        if not q:
            # "**Ask:**" alone: the question is the next line of words.
            j = i
            while j < len(lines) and not bare[j].strip():
                j += 1
            if j < len(lines) and not _ITEM.match(bare[j]) and not _ASK.match(bare[j]) and not _FENCE.match(bare[j]):
                q, i = bare[j].strip(), j + 1
        opts: list[dict] = []
        end = i
        j, gap = i, 0
        while j < len(lines):
            b = bare[j]
            if not b.strip():
                gap += 1
                if gap > 1:
                    break
                j += 1
                continue
            it = _ITEM.match(b)
            if not it or _ASK.match(b) or _FENCE.match(b):
                break
            if nested and _indent(it.group("ind")) <= ind:
                break       # a sibling of a listed ask, not an option of it
            o = _option(it.group("t"))
            if o:
                opts.append(o)
            gap = 0
            j += 1
            end = j
        i = end
        question = _plain(q)[:QUESTION_MAX]
        if not question or reminder(q):
            continue        # a reminder of a card ("Ask: <its link>") asks nothing
        tag = " ".join((m.group("kind") or "").split())
        if opts or _OPEN_TAG.match(tag):
            found = [(question, opts)]
        elif _YESNO_TAG.match(tag):
            found = [(question, _yes_no(_plain(q)))]
        else:
            # No list: the options its words give, Yes and No for a yes/no
            # question, two asks for two questions.
            found = [(g["question"][:QUESTION_MAX], g["options"]) for g in inline(_plain(q))] or [(question, [])]
        multi = bool(_MULTI_TAG.match(tag))
        for question, opts in found:
            rec = next((k for k, o in enumerate(opts) if o["recommended"]), -1)
            for k, o in enumerate(opts):
                o["recommended"] = k == rec
            out.append({"n": len(out), "question": question, "kind": _kind(opts), "options": opts,
                        "recommended": rec, "line": start, "end": max(end, start + 1),
                        **({"multi": True} if multi and len(opts) >= 2 else {})})
    return out


def answer_text(ask: dict, option: str, comment: str) -> str:
    """The person's message for an answer: ``Re “<ask>”: <option>`` and their
    comment under it (or after the colon, with no option)."""
    head = f"Re “{ask['question']}”: "
    option, comment = (option or "").strip(), (comment or "").strip()
    if option and comment:
        return f"{head}{option}\n\n{comment}"
    return head + (option or comment)


def check_many(ask: dict, options) -> list[str] | None:
    """The ticks of a pick-any card (P409) as the ask names them, in the
    card's order, each once; None when it is not such a card or a tick is
    not one of its options. [] for none (a comment alone)."""
    if not ask.get("multi") or not isinstance(options, list) or len(options) > 20:
        return None
    picked = set()
    for option in options:
        label = check(ask, str(option or "")) if str(option or "").strip() else None
        if not label:
            return None
        picked.add(label)
    return [o["label"] for o in ask["options"] if o["label"] in picked]


def check(ask: dict, option: str) -> str | None:
    """The option as the ask names it (case as written), or None when the ask
    has no such option. "" stays "" (a comment alone)."""
    option = (option or "").strip()
    if not option:
        return ""
    return next((o["label"] for o in ask["options"] if o["label"].lower() == option.lower()), None)


def validated(questions, warnings: list | None = None) -> list[dict]:
    """Normalize tool input, refusing any question that cannot make a card.
    A question with no options gets them from its words as an ``Ask:`` does
    (Yes and No for a yes/no question), and two questions in one become two
    cards (with ``yesno`` too). Every case without options but plain Yes/No,
    and two questions sharing one set of options, adds a line to
    ``warnings``."""
    if not isinstance(questions, list) or not questions:
        raise ValueError("questions must be a non-empty list")
    if len(questions) > 10:
        raise ValueError("questions may contain at most 10 questions")
    out = []
    for n, item in enumerate(questions):
        where = f"questions[{n}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object")
        q = item.get("question")
        if not isinstance(q, str) or not q.strip() or len(q.strip()) > QUESTION_MAX:
            raise ValueError(f"{where}.question must be 1-{QUESTION_MAX} characters")
        if links_only(q):
            raise ValueError(f"{where}.question is only a link; write the question in words "
                             "(to remind them of an open card, link it by name in your message: [its question](its reference))")
        yesno = item.get("yesno", False)
        if not isinstance(yesno, bool):
            raise ValueError(f"{where}.yesno must be true or false")
        multi = item.get("multiSelect", False)
        if multi is None:
            multi = False
        if not isinstance(multi, bool):
            raise ValueError(f"{where}.multiSelect must be true or false")
        if multi and (yesno or len(item.get("options") or []) < 2):
            raise ValueError(f"{where}.multiSelect needs 2-6 options (not yesno): the person ticks any of them")
        raw = item.get("options", [])
        if raw is None:
            raw = []
        if not isinstance(raw, list):
            raise ValueError(f"{where}.options must be a list")
        if yesno and raw:
            raise ValueError(f"{where}: choose yesno or options, not both")
        if raw and not 1 <= len(raw) <= 6:
            raise ValueError(f"{where}.options must have 1-6 options")
        opts = []
        if yesno:
            opts = [{"label": label, "detail": "", "recommended": False} for label in ("Yes", "No")]
        else:
            for k, opt in enumerate(raw):
                loc = f"{where}.options[{k}]"
                if not isinstance(opt, dict):
                    raise ValueError(f"{loc} must be an object")
                label = opt.get("label")
                if not isinstance(label, str) or not label.strip() or len(label.strip()) > LABEL_MAX:
                    raise ValueError(f"{loc}.label must be 1-{LABEL_MAX} characters")
                detail = opt.get("detail", "")
                if not isinstance(detail, str):
                    raise ValueError(f"{loc}.detail must be text")
                rec = opt.get("recommended", False)
                if not isinstance(rec, bool):
                    raise ValueError(f"{loc}.recommended must be true or false")
                opts.append({"label": label.strip(), "detail": detail.strip(), "recommended": rec})
        parts = [(" ".join(q.split()), opts)]
        found = inline(q)
        if not opts:
            # Its words give the options; two questions are two cards.
            parts = [(g["question"], g["options"]) for g in found] or [(" ".join(q.split()), [])]
            if warnings is not None:
                said = "; ".join(" / ".join(o["label"] for o in o2) for _, o2 in parts if o2)
                if len(parts) > 1:
                    warnings.append(f"{where} holds {len(parts)} questions; each became its own card. "
                                    "Ask each as its own question, with its options.")
                if any(not o2 for _, o2 in parts):
                    warnings.append(f"{where} has no options and is not a yes/no question, so its card is a comment "
                                    "box only. Give it 2-6 options (or yesno: true) so it is answered with one click.")
                elif any(_kind(o2) != "yesno" for _, o2 in parts):
                    warnings.append(f"{where} has no options; its buttons were taken from its words ({said}). "
                                    "Pass the options explicitly.")
        elif yesno and len(found) > 1:
            parts = [(g["question"], [dict(o) for o in opts]) for g in found]
            if warnings is not None:
                warnings.append(f"{where} holds {len(parts)} questions; each became its own Yes/No card. "
                                "Ask each as its own question.")
        elif len(found) > 1:
            raise ValueError(f"{where} holds {len(found)} questions but one set of options; ask each as its own "
                             "question with its own options")
        for question, opts in parts:
            if len({o["label"].casefold() for o in opts}) != len(opts):
                raise ValueError(f"{where}.options have duplicate labels")
            recommended = [k for k, o in enumerate(opts) if o["recommended"]]
            if len(recommended) > 1:
                raise ValueError(f"{where}.options may have at most one recommended option")
            labels = sorted(o["label"].lower() for o in opts)
            kind = "yesno" if yesno or labels == ["no", "yes"] else "decision" if opts else "open"
            out.append({"n": len(out), "question": question[:QUESTION_MAX], "kind": kind,
                        "options": opts, "recommended": recommended[0] if recommended else -1,
                        **({"multi": True} if multi else {})})
    if len(out) > 10:
        raise ValueError("questions may contain at most 10 questions")
    return out


_DECISION = re.compile(r"^[ \t]*(?:\*\*)?Decision needed:(?:\*\*)?[ \t]*(.+)$", re.I | re.M)
_REPORTED_QUESTION = re.compile(r"^(?:(?:the )?(?:user|ceo)|you)\s+(?:asked|said|wrote|wondered)\b", re.I)
_TRAIL_OPTION = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(?:[A-Ca-c]|[1-6])"
    r"(?:[.)]|[ \t]*\(recommended\):|:)(?:\*\*)?[ \t]+(.+)$", re.I)
_OPTIONS_LEAD = re.compile(r"\b(?:options?|choices?|alternatives?)\b[^:\n]*:[ \t*_]*$", re.I)


def _option_line(line: str, loose: bool):
    return _TRAIL_OPTION.match(line) or (_ITEM.match(line) if loose else None)


def safety(text: str) -> list[dict]:
    """Conservative fallback for a final, direct question in plain agent prose."""
    if parse(text):
        return []
    clean = []
    fenced = False
    for line in _LINE_BREAKS.sub("\n", text or "").split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if not fenced and not line.lstrip().startswith(">"):
            clean.append(line)
    body = "\n".join(clean).strip()
    if not body:
        return []
    parts = re.split(r"\n[ \t]*\n", body)
    tail = parts[-1].strip()
    decision = list(_DECISION.finditer(body))
    # A list counts as the options when its lines are lettered or numbered;
    # any list does after "Decision needed:" or under a line naming the
    # options ("Your options:"), unless it asks yes or no.
    loose = False
    if decision and len(body) - decision[-1].start() <= 1000:
        q = decision[-1].group(1).strip()
        following = body[decision[-1].end():].strip().splitlines()
        # A plain list under a yes/no question is its reasons, not its options.
        loose = not any(_kind(g["options"]) == "yesno" for g in inline(_plain(q)))
    elif tail.endswith("?"):
        tail_lines = tail.splitlines()
        q = tail_lines[-1].strip()
        if _REPORTED_QUESTION.match(q):
            return []
        following = []
        for preceding in (tail_lines[:-1], parts[-2].strip().splitlines() if len(parts) > 1 else []):
            lead = bool(preceding) and bool(_OPTIONS_LEAD.search(preceding[0]))
            opts = [line for line in preceding if _option_line(line, lead)]
            if len(opts) >= 2 and len(preceding) - len(opts) <= 1:
                following, loose = opts, lead
                break
    else:
        return []
    q = re.sub(r"^(?:[-*]|[1-6][.)])[ \t]+", "", q).strip("* ")
    if not q or len(q) > QUESTION_MAX:
        return []
    options = []
    for line in following:
        match = _option_line(line, loose)
        if match:
            opt = _option(match.group(1) if match.re is _TRAIL_OPTION else match.group("t"))
            if opt:
                options.append(opt)
        elif line.strip() and options:
            break
    if not 1 <= len(options) <= 6:
        options = []
    if options:
        rec = next((k for k, o in enumerate(options) if o["recommended"]), -1)
        for k, opt in enumerate(options):
            opt["recommended"] = k == rec
        return [{"n": 0, "question": _plain(q), "kind": _kind(options), "options": options, "recommended": rec}]
    out = []
    for g in inline(_plain(q)):
        rec = next((k for k, o in enumerate(g["options"]) if o["recommended"]), -1)
        out.append({"n": len(out), "question": g["question"][:QUESTION_MAX], "kind": _kind(g["options"]),
                    "options": g["options"], "recommended": rec})
    return out


def of_message(message: dict, eligible: bool = True) -> list[dict]:
    if not eligible:
        return []
    stored = message.get("asks")
    if isinstance(stored, list):
        return stored
    parsed = parse(message.get("text") or "")
    return parsed if parsed else safety(message.get("text") or "")


# ---------------------------------------------------------------------------
# Which asks are still open (the Needs you list)
# ---------------------------------------------------------------------------

_LOCK = threading.Lock()
_SID_CACHE: dict[str, tuple] = bounded.BoundedDict(20_000, name="asks.sessions")       # sid → (stat, [(mid, ts, [questions])])
_ROOM_CACHE: dict[str, tuple] = bounded.BoundedDict(20_000, name="asks.rooms")      # room id → (updatedAt, [(mid, ts, [questions])])
_RESULT: tuple[float, dict] = (0.0, {})
_RESULT_REV = 0         # its mark (changes.building)


# P409: the pick-any asks of the cards read so far, {mid: {n}}, for the
# Inbox row's "pick any" (a card's tuple keeps only its questions).
_MULTI: dict[str, set] = bounded.BoundedDict(50_000, name="asks.multi")   # #485: grows with cards


def _marked(mid: str, ts: float, text: str, who: str, message: dict | None = None) -> tuple | None:
    found = of_message(message or {"text": text})
    multi = {k for k, a in enumerate(found or []) if a.get("multi")}
    if multi:
        _MULTI[mid] = multi
    return (mid, ts, [a["question"] for a in found], who) if found else None


def _session_asks(room: dict, sid: str, who: str, has_po: bool | None = None) -> list[tuple]:
    if (bool(_d.room_po_id(room)) if has_po is None else has_po):
        return []
    st = _d.points._session_stat(sid)
    hit = _SID_CACHE.get(sid)
    if hit is not None and hit[0] == st:
        return hit[1]
    turns = _d.solo_turns(room, sid) or {}
    found = []
    for mid, t in turns.items():
        if t.get("role") == "user":
            continue
        x = _marked(mid, _d._turn_epoch(t.get("timestamp")), t.get("text") or "", who)
        if x:
            found.append(x)
    _SID_CACHE[sid] = (st, found)
    return found


def could_ask(m: dict) -> bool:
    """What an ask's message is in any room (:func:`message_asks`; the
    database keeps where these are, inbox_facts.py)."""
    return (m.get("kind") not in ("report", "notice")
            and m.get("askAudience") != "po" and not m.get("rang")
            and (m.get("to") or "").lower() in ("", "all", "user"))


def message_asks(room: dict, has_po: bool | None = None) -> list[tuple]:
    """A room's agents' messages that mark asks: ``[(mid, ts, [questions],
    who)]``, from what the room holds (a team's messages)."""
    has_po = bool(_d.room_po_id(room)) if has_po is None else has_po
    agents = {p.get("identity") for p in room.get("participants", [])
              if p.get("kind") == "agent" and not str(p.get("role") or "").lower().startswith("reviewer")}
    out = []
    for n, m in enumerate(room.get("messages") or []):
        if n % 50 == 0:
            _d.yield_to_pages()         # read behind a page: it stands aside (#247)
        if (m.get("from") in agents or _d.chatroom.is_hub_card(m)) \
                and (not has_po or m.get("askAudience") == "user") and could_ask(m):
            x = _marked(m.get("id", ""), float(m.get("ts") or 0), m.get("text") or "",
                        m.get("from") or "", m)
            if x and x[0]:
                out.append(x)
    return out


def _room_asks(summary: dict) -> list[tuple]:
    rid = summary.get("id", "")
    has_po = bool(summary["po"]) if "po" in summary else bool(_d.room_po_id(summary))
    agents = [p for p in summary.get("participants", []) if p.get("kind") == "agent"]
    if (summary.get("mode") or "") == "solo":
        room = _room_of({"id": rid})
        if room is None:
            return []
        out = message_asks(room, has_po)
        for p in agents:
            sid = (p.get("sessionId") or "").strip()
            if not sid:
                continue
            out += _session_asks(room, sid, p.get("identity") or "", has_po)
        return out
    hit = _ROOM_CACHE.get(rid)
    if hit is not None and hit[0] == summary.get("updatedAt"):
        return hit[1]
    room = _room_of({"id": rid})
    found = message_asks(room, has_po) if room else []
    _ROOM_CACHE[rid] = (summary.get("updatedAt"), found)
    return found


def answered(room_id: str) -> dict:
    """The asks answered in a room: ``{mid: {"<n>": answer}}``."""
    if not _d.points.exists(room_id):
        return {}
    return _d.points.load(room_id).get("asks") or {}


def answered_by_message(summary: dict) -> float:
    """In a task's chat with no PO: when the person last submitted a message
    to an agent after its ask (``answeredAt``): the asks from before are
    answered. 0 in a chat with a PO, whose cards are answered on the card."""
    if bool(summary["po"]) if "po" in summary else bool(_d.room_po_id(summary)):
        return 0.0
    return max([0.0] + [float(p.get("answeredAt") or 0)
                        for p in summary.get("participants", []) if p.get("kind") == "agent"])


def open_in(summary: dict, now: float | None = None) -> list[dict]:
    """Asks still calling for attention, oldest first. An ask stays until it
    is dealt with (P395, P396): answered on its card, or by a message to the
    agent after it (``answeredAt``), closed, or set aside (Done with this).
    Reading the chat, or writing past the card, leaves it where it is."""
    rid = summary.get("id", "")
    marked = _room_asks(summary)
    if not marked:
        return []
    led = db_inbox.ledger(rid)
    done, approved = led.get("asks") or {}, led.get("approvals") or {}
    answered_at = answered_by_message(summary)
    try:
        cleared = float(led.get("decisionsClearedAt") or 0)    # Clear all closed them (P396)
    except (TypeError, ValueError):
        cleared = 0.0
    reps = _reps(summary)
    out = []
    for mid, ts, qs, who in marked:
        if ts and (ts < answered_at or ts <= cleared):
            continue
        if _d.attention.set_aside(summary, ts):
            continue
        if mid in reps:
            qs = reps[mid]["qs"]
        got = done.get(mid) or {}
        for n, q in enumerate(qs):
            if str(n) in got:
                continue
            if mid in approved and _approved_settles(rid, mid, n):
                continue
            out.append({"mid": mid, "n": n, "question": q, "ts": ts, "who": who,
                        **({"multi": True} if n in _MULTI.get(mid, ()) else {})})
    out.sort(key=lambda a: (a["ts"], a["n"]))
    return out


def _approved_settles(room_id: str, mid: str, n: int, room: dict | None = None) -> bool:
    found = balloon_asks(room_id, mid, room or _room_of({"id": room_id}))
    return n < len(found) and found[n]["recommended"] >= 0


# ---------------------------------------------------------------------------
# The card that follows a point (#206, the CEO's P173/P175): "the P515 card"
# ---------------------------------------------------------------------------

# A paragraph that starts "Re P499", whatever follows: "Re P499:", "Re P499
# (the leg limit in #240).", "**Re P511 item 8**", "Re P5, P6", "### Re P7".
# An ensemble_ask message is often only that line over its card. Four spaces
# without a list mark are an indented code block, an example.
_RE_POINT = re.compile(r"^(?:[ \t]*[-*+][ \t]+|[ ]{0,3})(?:[-*+][ \t]+|#{1,6}[ \t]+)*(?:(?:\*\*|__)[ \t]*)?re[ \t]+"
                       r"(P\d{1,5}[a-z]?(?:[ \t]*(?:,|&|/|and)[ \t]*P\d{1,5}[a-z]?)*)(?![\w])", re.I)
_POINT_ID = re.compile(r"P\d{1,5}[a-z]?", re.I)
_CARDS: dict[str, tuple] = bounded.BoundedDict(20_000, name="asks.cards")   # room id → (signature, {mid: (ts, [questions], {pid: [n]})})
_SID_CARDS: dict[str, tuple] = bounded.BoundedDict(20_000, name="asks.sessionCards")   # sid → (stat, [(mid, ts, [questions], {pid: [n]}, text)])
_OPEN: dict[str, tuple] = bounded.BoundedDict(20_000, name="asks.open")    # room id → (key, open_cards' list)
_REPS: dict[str, dict] = bounded.BoundedDict(20_000, name="asks.repeats")     # room id → {mid: {"lines": [[line, end, [[mid, n]]]], "qs": [...]}} (P325)


def _room_of(summary: dict | None) -> dict | None:
    """The room a summary is of: the summary itself when it is a whole room
    (the chat's poll has just read it), else read: its messages are the
    indexed ones, to read and never change (a PO room is 13 MB, and a chat
    full of point chips read it once per chip, #247)."""
    if summary and "messages" in summary and "participants" in summary:
        return summary
    return db_inbox.room((summary or {}).get("id", ""))


def _heads(text: str) -> list[tuple[int, list[str]]]:
    """The ``Re Pn`` paragraph heads of a balloon: ``[(line, [pid])]``, in
    prose only (not quoted, not in code)."""
    out = []
    for i, ln in enumerate(_d.points._prose(text).split("\n")):
        m = _RE_POINT.match(ln)
        if m:
            out.append((i, [p.upper() for p in _POINT_ID.findall(m.group(1))]))
    return out


def _asks_by_point(text: str, qs: list) -> dict[str, list[int]]:
    """Which of a card's asks each ``Re Pn`` head of it holds: the asks
    written under that head, up to the next one (none: the card asks nothing
    about that point). A card with one head holds every ask for it. Several
    heads over asks that are not in the words (an ensemble_ask card) say
    nothing of whose ask is whose: no head holds one, and the card is no
    point's (the chip keeps the person's message rather than guess)."""
    heads = _heads(text)
    every = list(range(len(qs)))
    if not heads:
        return {}
    lines = text.split("\n")
    cuts = [h[0] for h in heads] + [len(lines)]
    counts = [len(parse("\n".join(lines[:cuts[0]])))]
    counts += [len(parse("\n".join(lines[cuts[k]:cuts[k + 1]]))) for k in range(len(heads))]
    out: dict[str, list[int]] = {}
    if sum(counts) == len(qs) and sum(counts[1:]):
        at = counts[0]
        for k, (_line, pids) in enumerate(heads):
            mine = list(range(at, at + counts[k + 1]))
            at += counts[k + 1]
            for pid in pids:
                out.setdefault(pid, []).extend(mine)
    else:
        for _line, pids in heads:
            for pid in pids:
                out[pid] = every if len(heads) == 1 else []
    return {pid: sorted(set(ns)) for pid, ns in out.items()}


def _session_cards(room: dict, sid: str, who: str, current: bool = True, has_po: bool | None = None) -> list[tuple]:
    """A solo chat session's cards, as :func:`_session_asks` finds them, with
    the points they say ``Re`` to; one read of the transcript, kept while it
    is unchanged (a rotated-out session never changes). A rotated-out
    session with no transcript left (``current`` False) holds none; no
    folder is searched for a file written this second (#527: 224 folders for
    each of 79 past sessions was three quarters of a chat's first read)."""
    if (bool(_d.room_po_id(room)) if has_po is None else has_po):
        return []
    st = _d.points._session_stat(sid, ended=not current)
    hit = _SID_CARDS.get(sid)
    # A session with no transcript (None: deleted, never written) is kept as
    # well, until one shows (#305: each change of a PO chat read its 200
    # gone sessions again, each by a glob of every project folder).
    if hit is not None and hit[0] == st:
        return hit[1]
    found = []
    if st is None and not current:
        _SID_CARDS[sid] = (st, found)
        return found
    for n, (mid, t) in enumerate((_d.solo_turns(room, sid, immediate=current) or {}).items()):
        if n % 50 == 0:
            _d.yield_to_pages()
        if t.get("role") == "user":
            continue
        text = t.get("text") or ""
        x = _marked(mid, _d._turn_epoch(t.get("timestamp")), text, who)
        if x:
            found.append((mid, x[1], x[2], _asks_by_point(text, x[2]), text))
    _SID_CARDS[sid] = (st, found)
    return found


def _cards_sig(room: dict | None) -> tuple[list, list, tuple]:
    """The sessions a room's cards are read from (``[(sid, identity)]``), its
    current ones, and the signature its cards are kept under."""
    if room is None:
        return [], [], ()
    sids, current, seen = [], [], set()
    if (room.get("mode") or "") == "solo":
        for p in _d.chatroom.agent_participants(room):
            current.append((p.get("sessionId") or "").strip())
            for sid in [p.get("sessionId")] + [r.get(k) for r in p.get("rotations") or []
                                               for k in ("fromSessionId", "toSessionId")]:
                sid = (sid or "").strip()
                # A set: a PO chat rotated 227 sessions, and a list's test made
                # each poll's signature 2.4 ms (#256).
                if sid and sid not in seen:
                    seen.add(sid)
                    sids.append((sid, p.get("identity") or ""))
    msgs = room.get("messages") or []
    sig = (room.get("updatedAt"), getattr(msgs, "total", len(msgs)), tuple(s for s, _w in sids),
           tuple(tuple(_d.points._session_stat(sid) or ()) for sid in current if sid))
    return sids, current, sig


class _Read:
    """What a room's cards were read from: its messages and its sessions. The
    Inbox's room may hold only some of its messages (db_inbox.Short)."""

    def __init__(self, msgs, ids: set):
        self.ids, self.holds = ids, getattr(msgs, "holds", None)

    def __contains__(self, mid) -> bool:
        return mid in self.ids or (self.holds is not None and self.holds(mid))


def _is_card(m: dict) -> bool:
    return isinstance(m.get("asks"), list) or bool(of_message(m))


def _card_messages(room: dict) -> tuple[dict, set | None]:
    """The room with only the messages that hold a question, and the ids of
    all of them, when its chat is left in its log (#497): a message is looked
    at once, not the whole chat again for each new one. Else the room as it
    is, and None."""
    msgs = room.get("messages")
    if not isinstance(msgs, chat_log.LogMessages):
        return room, None
    cards, ids = msgs.such("cards", _is_card)
    return {**room, "messages": cards}, ids


def _room_cards(summary: dict) -> tuple[dict, "_Read"]:
    """A room's question cards with the points they say ``Re`` to:
    ``{mid: (ts, [questions], {pid: [ask n]})}``, its asks of every session
    (also those the chat has rotated out of), and the sessions read. Read
    once per room and kept while the room and its current transcripts are
    unchanged (a rotated-out one never changes): a chat full of point chips
    asks for each point, and every one reads this."""
    rid = summary.get("id", "")
    room = _room_of(summary)
    if room is None:
        return {}, _Read([], set())
    sids, _current, sig = _cards_sig(room)
    hit = _CARDS.get(rid)
    if hit is not None and hit[0] == sig:
        return hit[1]
    if sids:
        _d.note_session_owners(room)
    room, ids = _card_messages(room)
    texts = {m.get("id"): m.get("text") or "" for m in room.get("messages") or []}
    stored = {m.get("id") for m in room.get("messages") or [] if isinstance(m.get("asks"), list)}
    cards, src = {}, {}     # src: the words of a card its Ask: lines make (not an ensemble_ask's)
    for mid, ts, qs, _who in message_asks(room):
        if mid not in cards:
            cards[mid] = (ts, qs, _asks_by_point(texts.get(mid) or "", qs))
            if mid not in stored:
                src[mid] = texts.get(mid) or ""
    now = set(_current)
    has_po = bool(_d.room_po_id(room)) if sids else False
    for sid, who in sids:
        for mid, ts, qs, by_point, text in _session_cards(room, sid, who, sid in now, has_po):
            if mid not in cards:
                cards[mid] = (ts, qs, by_point)
                src[mid] = text
    try:
        _REPS[rid] = _find_repeats(rid, cards, src, room)
        failed = False
    except Exception as e:      # noqa: BLE001 — the cards still show, as written
        # Never hide a question: while the repeats cannot be worked out every
        # Ask: line keeps its card (a rare second one). Not kept, so the next
        # read works them out again and a repeat becomes its chip.
        print(f"[asks] {rid}: repeats not worked out: {e!r}", flush=True)
        _REPS[rid] = {}
        failed = True
    out = (cards, _Read(room.get("messages") or [], (set(texts) if ids is None else ids) | {s for s, _w in sids}))
    if not failed:
        _CARDS[rid] = (sig, out)
    return out


def point_card(summary: dict, point: dict, kept: dict[str, tuple] | None = None) -> dict | None:
    """The question card of the room's agent that follows ``point``: a
    message with asks that answers it (one of its answers, as the points
    ledger keeps them) or that says ``Re Pn`` at the head of a paragraph,
    sent after it. ``{mid, n, question, ts, open}``: the newest one still
    waiting (``open``: an ask of it for this point has no answer and no
    approval in the ledger; ``n`` the first such ask), else the newest
    answered one, else None. A card that holds several points' questions
    under their ``Re`` heads waits on each for its own. Nothing is recorded:
    the tie is read from the ledger's answers and the card's own words, which
    the hub already keeps. Workflow does not change its open state.
    ``kept``: the caller's, for one request about several points: a room's
    cards and ledger are looked up for the first and kept in it."""
    rid, pid = summary.get("id", ""), (point.get("id") or "").upper()
    if not pid:
        return None
    kept = {} if kept is None else kept
    if rid not in kept:
        kept[rid] = *_room_cards(summary), db_inbox.ledger(rid)
    cards, read, led = kept[rid]
    answers = {a["mid"]: float(a.get("at") or 0) for a in point.get("answers") or [] if a.get("mid")}
    since = float(point.get("createdAt") or 0)
    done, approved = led.get("asks") or {}, led.get("approvals") or {}
    best = None
    for mid in set(answers) | {m for m, c in cards.items() if pid in c[2]}:
        if mid in cards:
            ts, qs, by_point = cards[mid]
        elif mid in read or mid.rpartition(":")[0] in read:
            continue    # read with the room: it asks nothing
        else:
            # In none of the room's sessions as it lists them: read it on its own.
            found = balloon_asks(rid, mid)
            if not found:
                continue
            ts, qs, by_point = answers[mid], [a["question"] for a in found], {}
        if mid not in answers and (not ts or ts < since):
            continue
        # A card that says whose its asks are (Re Pn heads) holds none for a
        # point it does not name, even one it answers in the ledger (the
        # reply that follows a point is its answer, whatever it says Re).
        mine = by_point.get(pid, []) if by_point else list(range(len(qs)))
        if not mine:
            continue
        got = done.get(mid) or {}
        waiting = [n for n in mine if str(n) not in got
                   and not (mid in approved and _approved_settles(rid, mid, n))]
        n = waiting[0] if waiting else mine[0]
        card = {"mid": mid, "n": n, "question": qs[n] if n < len(qs) else "", "ts": ts,
                "open": bool(waiting)}
        if best is None or (card["open"], ts, mid) >= (best["open"], best["ts"], best["mid"]):
            best = card
    return best


def open_cards(summary: dict, led: dict | None = None) -> list[dict]:
    """Needs you's Decisions (#209, the CEO's P518 "bring the questions
    here"): every ask of the room's question cards, in every session of the
    chat, still waiting on the person, newest first:
    ``[{mid, n, question, ts, task?, points?}]``. An ask waits until it is
    answered on its card, its message approved (with a recommendation), or
    answered by a typed message the hub links to the card: a later point
    that links to it, or follows up an answer it is (a comment on a passage,
    a quote). Writing about something else and workflow changes do not close it.

    Worked out once per room while its cards (:func:`_cards_sig`) and its
    ledger file are unchanged: the chat polls every few seconds, and the
    approved cards each read their balloon again. ``led`` is the ledger as
    saved (a caller's unsaved change is not seen until it is saved)."""
    rid = (summary or {}).get("id", "")
    if not rid:
        return []
    room = _room_of(summary)
    if room is None:
        return []
    sig = _cards_sig(room)[2]
    try:
        key = (sig, _d.points._path(rid).stat().st_mtime_ns, _d.points.SAVES.get(rid, 0))
    except OSError:
        key = None
    hit = _OPEN.get(rid)
    if hit is not None and key is not None and hit[0] == key and _CARDS.get(rid, (None,))[0] == sig:
        return [dict(c) for c in hit[1]]
    out = _open_cards(rid, room, led)
    if key is not None:
        _OPEN[rid] = (key, out)
    return [dict(c) for c in out]


def _open_cards(rid: str, room: dict, led: dict | None) -> list[dict]:
    cards, _read = _room_cards(room)
    if not cards:
        return []
    if led is None:
        led = db_inbox.ledger(rid)
    done, approved = led.get("asks") or {}, led.get("approvals") or {}
    pts = led.get("points") or []
    by_id = {p.get("id"): p for p in pts}
    typed = _typed_times(rid, led)
    out, senders = [], None
    for mid, (ts, qs, by_point) in cards.items():
        if mid in typed and typed[mid][-1] >= float(ts or 0):
            continue
        got = done.get(mid) or {}
        for n, q in enumerate(qs):
            if str(n) in got or (mid in approved and _approved_settles(rid, mid, n, room)):
                continue
            pids = sorted(pid for pid, ns in (by_point or {}).items() if n in ns)
            refs = _d.points.task_refs(q)
            task = refs[0] if refs else next((by_id[p]["task"] for p in pids if (by_id.get(p) or {}).get("task")), "")
            if senders is None:         # of every card, looked for once (#496: a look per card was 0.4 s in a long chat)
                senders = {}
                for m in _d.chatroom.messages_where(_card_messages(room)[0].get("messages"), lambda m: m.get("id") in cards,
                                                    _d.chatroom.ROWS_IDS, (json.dumps(list(cards)),)):
                    senders.setdefault(m.get("id"), m.get("from"))
            who = senders.get(mid) or ""
            if not who:
                who = next((p.get("identity") for p in room.get("participants") or []
                            if p.get("kind") == "agent" and not str(p.get("role") or "").lower().startswith("reviewer")), "")
            out.append({"mid": mid, "n": n, "question": q, "ts": float(ts or 0), "who": who,
                        **({"task": task} if task else {}), **({"points": pids} if pids else {}),
                        **({"multi": True} if n in _MULTI.get(mid, ()) else {})})
    out.sort(key=lambda c: (c["ts"], c["mid"], -c["n"]), reverse=True)
    return out


_SAME_WORDS = 0.6               # two questions sharing this much of their words ask the same
_WORD = re.compile(r"[\w'’-]+")
_PREF = re.compile(r"(?<![\w#])P(\d{1,5}[a-z]?)\b")


@functools.lru_cache(maxsize=4096)
def _same_ask(a: str, b: str) -> bool:
    """Two questions ask the same: they name the same points (P131) and the
    same task, or share most of their words ("Still waiting on you: P131 …"
    asked three times, "Item 9: …" asked again in other words). Pure, so
    remembered: a chat's every poll compared each open ask with the others
    (~8 s of the hub's lock in 15 min on the trading PO's 43, #256)."""
    pa, pb = set(_PREF.findall(a)), set(_PREF.findall(b))
    if pa and pa == pb and _d.points.task_refs(a) == _d.points.task_refs(b):
        return True
    wa, wb = ({w.lower() for w in _WORD.findall(x)} for x in (a, b))
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= _SAME_WORDS


def decisions(summary: dict, led: dict | None = None) -> list[dict]:
    """Needs you's Decisions: every open ask card (:func:`open_cards`, newest
    first) until the person answers or closes it (P396: "Each card needs an
    answer, and explicit close is a valid answer. Writing past a card doesn't
    mean anything."). A card asked again later is still a card of its own.
    The person's Clear all (the ledger's ``decisionsClearedAt``, #279) closed
    those from before it, and Done with this (the room's ``dealtAt``) set
    them aside: they are not listed, as :func:`open_in` leaves them out of
    the badges, so the Inbox and the counts agree."""
    if led is None:
        rid = (summary or {}).get("id", "")
        led = _d.points.load(rid, shared=True) if rid and _d.points.exists(rid) else {}
    try:
        cleared = float(led.get("decisionsClearedAt") or 0)
    except (TypeError, ValueError):
        cleared = 0.0
    return [c for c in open_cards(summary, led)
            if c["ts"] > cleared and not _d.attention.set_aside(summary, c["ts"])]


# ---------------------------------------------------------------------------
# An open question asked again (P325)
# ---------------------------------------------------------------------------
#
# A card stays in the Inbox until the person answers or closes it, so asking
# it again only posts it twice (the opTen PO asked the same question at 02:11
# and, from a fresh session, at 07:04). ensemble_ask posts no second card
# (ensemble_tools._ask), and a plain ``Ask:`` line whose question a card of the
# same room still waiting at that moment asks already (:func:`_same_ask`)
# makes no card: its lines show as that card's chip, like a pasted reference
# (#351). Worked out from what the hub keeps (when each card was put, answered
# or closed), so the same at every read; the page draws the lines the hub
# names (``askRepeats``) the same way. A line written before the hub had the
# rule (:func:`repeats_since`) keeps its card.

REPEATS_SINCE_NAME = "ask-repeats-since"
_SINCE: dict[str, float] = bounded.BoundedDict(20_000, name="asks.since")


def same_ask(a: str, b: str) -> bool:
    """:func:`_same_ask`, for the hub's other modules."""
    return _same_ask(a, b)


def mark_repeats_since() -> float:
    """At hub start, before any card is read: the moment this hub first ran
    with the rule (P325), written once to its folder and kept. A preflight
    hub (#348) writes nothing."""
    p = Path(_d.DASHBOARD_DIR) / REPEATS_SINCE_NAME
    if not p.exists() and not os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        try:
            now = f"{time.time():.3f}\n"
            chat_store.save("asks", "", p, now, text=now)
        except OSError as e:
            print(f"[asks] {REPEATS_SINCE_NAME} not written: {e!r}", flush=True)
    return repeats_since()


def repeats_since() -> float:
    """From when an ``Ask:`` line that repeats an open card makes none, as
    :func:`mark_repeats_since` keeps it, so the repeats stored before it keep
    showing as they did. Only read here: with no mark (a preflight hub on a
    folder no hub with the rule has run on), no line counts as a repeat."""
    p = Path(_d.DASHBOARD_DIR) / REPEATS_SINCE_NAME
    hit = _SINCE.get(str(p))
    if hit is not None:
        return hit
    try:
        at = float(p.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return float("inf")
    _SINCE[str(p)] = at
    return at


def card_url(room_id: str, mid: str, n: int, base: str = "") -> str:
    """The link to ask ``n`` of a card (what ensemble_ask returns and the
    card's Copy link gives)."""
    base = base or f"http://127.0.0.1:{getattr(_d, 'HUB_PORT', 0) or 8765}"
    return f"{base}/session?room={quote(room_id, safe='')}&msg={quote(mid, safe='')}&part=ask:{int(n)}"


def shown_text(text: str, lines: list, room_id: str = "") -> str:
    """A message's words as the chat shows them, its repeated ``Ask:`` lines
    (``[[line, end, [[mid, n], …]], …]``, :func:`parse`'s lines) each the
    link to the card it repeats, on a line of its own: no ask is left in
    them. session.html's askRepeatText does the same."""
    rows = _OTHER_SPACE.sub(" ", _LINE_BREAKS.sub("\n", text or "")).split("\n")
    for line, end, refs in sorted(lines, key=lambda r: -int(r[0])):
        rows[int(line):int(end)] = ["", " ".join(card_url(room_id, m, n, "http://hub") for m, n in refs), ""]
    return "\n".join(rows)


def _typed_times(rid: str, led: dict) -> dict[str, list[float]]:
    """When the person's points answered each card's balloon in words (a
    point linking to it, or following up an answer it is), oldest first."""
    pts = led.get("points") or []
    by_id = {p.get("id"): p for p in pts}
    out: dict[str, list[float]] = {}
    for q in pts:
        mids = set(_d.points.balloon_refs(q.get("text") or "", rid))
        up = by_id.get(q.get("replyTo") or "")
        if up:
            mids |= {a["mid"] for a in up.get("answers") or [] if a.get("mid")}
        for m in mids:
            out.setdefault(m, []).append(float(q.get("createdAt") or 0))
    for v in out.values():
        v.sort()
    return out


def _closed_at(done: dict, approved: dict, typed: dict, mid: str, n: int, ts: float,
               settles=None) -> float | None:
    """When ask ``n`` of the card put at ``ts`` stopped waiting (answered,
    closed, answered in words), None while it waits. An answer without a
    time reads as long closed; an approval settles only an ask it says yes
    to (``settles(n)``, as :func:`open_cards` has it), at the time it keeps."""
    times = []
    got = (done.get(mid) or {}).get(str(n))
    if got is not None:
        try:
            times.append(float(got.get("at") or 0) if isinstance(got, dict) else 0.0)
        except (TypeError, ValueError):
            times.append(0.0)
    if mid in approved and (settles is None or settles(n)):
        try:
            times.append(float(approved[mid] or 0))
        except (TypeError, ValueError):
            times.append(0.0)
    t = next((x for x in typed.get(mid, ()) if x >= ts), None)
    if t is not None:
        times.append(t)
    return min(times) if times else None


def _find_repeats(rid: str, cards: dict, src: dict, room: dict | None = None) -> dict:
    """The ``Ask:`` lines of a room's cards that ask again what a card of
    the room still waiting then already asks: ``{mid: {"lines": [[line, end,
    [[mid, n], …]]], "qs": [questions left]}}``. A line repeats when every
    ask it makes does; its card's questions become those of its words with
    the line a link (:func:`shown_text`), changed in ``cards`` in place. Only
    a line written since :func:`repeats_since`, and only its own room's
    cards, put before it."""
    since = repeats_since()
    cand = {m for m, t in src.items() if t and float(cards[m][0] or 0) >= since}
    if not cand:
        return {}
    led = db_inbox.ledger(rid)
    done, approved = led.get("asks") or {}, led.get("approvals") or {}
    typed = _typed_times(rid, led)
    last = max(float(cards[m][0] or 0) for m in cand)
    live: list[tuple] = []      # (closed at or None, ts, mid, n, question): waiting at the sweep's time
    out = {}
    for mid, (ts, qs, by_point) in sorted(cards.items(), key=lambda kv: (float(kv[1][0] or 0), kv[0])):
        ts = float(ts or 0)
        if ts > last:
            break
        live = [c for c in live if c[0] is None or c[0] > ts]
        if mid in cand:
            found = parse(src[mid])
            groups: dict[tuple, list] = {}
            for a in found:
                groups.setdefault((a["line"], a["end"]), []).append(a)
            reps = []
            for (line, end), group in groups.items():
                refs: list | None = []
                for a in group:
                    hit = next(((c[2], c[3]) for c in reversed(live)
                                if c[1] < ts and _same_ask(a["question"], c[4])), None)
                    if hit is None:
                        refs = None
                        break
                    if list(hit) not in refs:
                        refs.append(list(hit))
                if refs:
                    reps.append([line, end, refs])
            if reps:
                shown = shown_text(src[mid], reps, rid)
                qs = [a["question"] for a in parse(shown)]
                by_point = _asks_by_point(shown, qs)
                cards[mid] = (ts, qs, by_point)
                out[mid] = {"lines": reps, "qs": qs}
        settles = None
        if mid in approved:
            # What the approval says yes to, read as the chat shows the card
            # (balloon_asks; its repeated lines as worked out in this sweep).
            if mid in src:
                text = src[mid]
                found = parse(shown_text(text, out[mid]["lines"], rid)) if mid in out \
                    else (parse(text) or safety(text))
            else:
                found = balloon_asks(rid, mid, room)
            settles = lambda n, found=found: n < len(found) and found[n]["recommended"] >= 0  # noqa: E731
        for n, q in enumerate(qs):
            live.append((_closed_at(done, approved, typed, mid, n, ts, settles), ts, mid, n, q))
    return out


def repeats_of(summary: dict, fresh: bool = False) -> dict:
    """``{mid: [[line, end, [[mid, n], …]], …]}``: the room's ``Ask:`` lines
    that repeat an open card, as last worked out (:func:`_room_cards`), for
    the chat page."""
    return {mid: r["lines"] for mid, r in _reps(summary, fresh).items()}


def _reps(summary: dict, fresh: bool = False) -> dict:
    """The room's repeated ``Ask:`` lines (:func:`_find_repeats`), worked out
    now when that reads no transcript (or ``fresh``), else as last worked out."""
    rid = (summary or {}).get("id", "")
    if not rid:
        return {}
    if not cards_ready(summary):
        room = _room_of(summary)
        if room is not None and (fresh or not _cards_sig(room)[0]):
            _room_cards(summary)
    return _REPS.get(rid) or {}


BRIEF_CARDS_MAX = 10
NOTE_PREFIX = "[asks] "     # dashboard.HUB_INPUT_KINDS
NOTE_MAX = 900              # a typed line (points._WAKE_MAX)
ASK_AGAIN_RULE = ("These are still open in the Inbox; do not ask them again: not after a "
                  "rotation or a restart, and not when you answer a related point. A card stays "
                  "there until the person answers it, closes it (Close, or Clear all for every card "
                  "before it) or sets it aside (Done with this); those are not listed here. To point at one, link it by name as the line "
                  "below gives it, [its question](its link); never show the link bare. To change one, "
                  "have it closed first, then ask the new question.")


def _own_open(room: dict, identity: str = "") -> list[dict]:
    """The open cards of ``room`` its seat ``identity`` put (all when none),
    newest first, exactly as the Inbox lists them (P396, #394): a card asked
    again included; not one closed by Clear all, set aside with Done with
    this (:func:`decisions`), or, in a chat with no PO, answered by a message
    to the agent after it (:func:`answered_by_message`)."""
    answered_at = answered_by_message(room)
    return [c for c in decisions(room)
            if (not identity or not c.get("who") or c.get("who") == identity)
            and not (c.get("ts") and c["ts"] < answered_at)]


def _age(ts: float, now: float) -> str:
    s = max(0, int(now - float(ts or now)))
    return f"{s // 60} min" if s < 3600 else f"{s // 3600} h" if s < 86400 else f"{s // 86400} d"


def _card_line(rid: str, c: dict, now: float, width: int) -> str:
    q = " ".join(title(c["question"], c.get("who") or "").split())
    if len(q) > width:
        q = q[:width - 1] + "…"
    q = q.replace("[", "(").replace("]", ")")
    return f"[{q}]({card_url(rid, c['mid'], c['n'])}) (open {_age(c['ts'], now)})"


def prompt_block(room: dict, identity: str = "", now: float | None = None) -> str:
    """A fresh session's own cards still open, for its first prompt (P325):
    the question in a line, its link and its age, newest first, at most
    :data:`BRIEF_CARDS_MAX`, then "+N more". Empty when none is open."""
    now = time.time() if now is None else now
    rid = (room or {}).get("id", "")
    cards = _own_open(room, identity)
    if not cards:
        return ""
    lines = ["Your question cards still open in the Inbox, newest first. " + ASK_AGAIN_RULE]
    lines += [f"- {_card_line(rid, c, now, 160)}" for c in cards[:BRIEF_CARDS_MAX]]
    if len(cards) > BRIEF_CARDS_MAX:
        lines.append(f"- +{len(cards) - BRIEF_CARDS_MAX} more")
    return "\n".join(lines)


def note_line(room: dict, identity: str = "", now: float | None = None) -> str:
    """The same in one typed line, for the note a resumed or restarted
    session gets: ``[asks] Your question cards still open …: “…” <link>
    (open 3 h); …``. Empty when none is open."""
    now = time.time() if now is None else now
    rid = (room or {}).get("id", "")
    cards = _own_open(room, identity)
    if not cards:
        return ""
    head = f"{NOTE_PREFIX}Your question cards still open in the Inbox, newest first. {ASK_AGAIN_RULE} "
    bits, used = [], len(head)
    shown = cards[:BRIEF_CARDS_MAX]
    for i, c in enumerate(shown):
        b = _card_line(rid, c, now, 60)
        if used + len(b) + 2 > NOTE_MAX - 20 and bits:
            break
        bits.append(b)
        used += len(b) + 2
    if len(cards) > len(bits):
        bits.append(f"+{len(cards) - len(bits)} more")
    return head + "; ".join(bits) + "."


def cards_ready(summary: dict) -> bool:
    """The room's cards are read and still current (:func:`_room_cards` would
    not read a transcript)."""
    rid = (summary or {}).get("id", "")
    hit = _CARDS.get(rid)
    return hit is not None and hit[0] == _cards_sig(_room_of(summary))[2]


_WARMING: set = set()
_WARM_AGAIN: set = set()        # asked for once more while being read: what changed meanwhile is read too
_WARM_LOCK = threading.Lock()


def warm_cards(summary: dict) -> None:
    """Read the room's cards in the background (the first read of a chat with
    many rotated sessions takes seconds: 43 s for the trading PO chat), so a
    poll never waits on it."""
    rid = (summary or {}).get("id", "")
    with _WARM_LOCK:
        if not rid:
            return
        if rid in _WARMING:
            _WARM_AGAIN.add(rid)
            return
        _WARMING.add(rid)

    def run():
        room = summary
        while True:
            try:
                _room_cards(room)
                _landed(rid)
            except Exception as e:      # noqa: BLE001 — the next poll tries again
                print(f"[asks] {rid}: cards not read: {e!r}", flush=True)
            with _WARM_LOCK:
                if rid not in _WARM_AGAIN:
                    _WARMING.discard(rid)
                    return
                _WARM_AGAIN.discard(rid)
            room = {"id": rid}          # as it is by now
    threading.Thread(target=run, name=f"cards-{rid}", daemon=True).start()


def _landed(rid: str) -> None:
    """The cards are read: work out what is open, as the room and its ledger
    are now, and count it when it is another list than the one shown
    meanwhile. Only then: an agent at work grows its transcript all the time,
    and each fetch would start the next read."""
    room = _room_of({"id": rid})
    if room is None:
        return
    _d.points.keep_decisions(rid, decisions(room))
    _d.keep_open_cards(rid, open_cards(room), repeats_of(room))


def balloon_asks(room_id: str, mid: str, room: dict | None = None) -> list[dict]:
    if room is None:
        room = _d.chatroom.get_room(room_id)
    if room is None:
        return []
    has_po = bool(_d.room_po_id(room))
    for message in room.get("messages") or []:
        if message.get("id") == mid:
            agents = {p.get("identity") for p in room.get("participants", [])
                      if p.get("kind") == "agent" and not str(p.get("role") or "").lower().startswith("reviewer")}
            if (message.get("from") not in agents and not _d.chatroom.is_hub_card(message)) \
                    or message.get("kind") in ("notice",) \
                    or message.get("rang") or (message.get("to") or "").lower() not in ("", "all", "user") \
                    or message.get("askAudience") == "po" or (has_po and message.get("askAudience") != "user"):
                return []
            rep = (_REPS.get(room_id) or {}).get(mid)
            if rep:
                return parse(shown_text(message.get("text") or "", rep["lines"], room_id))
            return of_message(message)
    if has_po:
        return []
    try:
        text = _d.points._balloon_text(room_id, mid, {})
    except Exception:       # noqa: BLE001
        return []
    rep = (_REPS.get(room_id) or {}).get(mid)
    if rep:
        return parse(shown_text(text or "", rep["lines"], room_id))
    return of_message({"text": text or ""})


def _same(a, b) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


def _place(found: list[dict], k: str, ans, taken: dict) -> str | None:
    """Where an answer recorded as ask ``k`` goes now. Before #195 each
    ``Ask:`` line was one ask, so ``k`` names the k-th ``Ask:`` line: the
    answer goes to the ask of that line that quotes it (the first part of one
    split in two). Asks without lines (a stored or a fallback card): the ask
    that quotes it, its own number first. Never one taken by another answer;
    None when none fits."""
    at = int(k) if str(k).isdigit() else -1
    q = " ".join(str((ans or {}).get("question") or "").split()).casefold()
    if not q:
        return None if str(k) in taken else str(k)
    def own(i: int) -> str:
        return " ".join(found[i]["question"].split()).casefold()
    lines = list(dict.fromkeys(a.get("line") for a in found))
    if any(x is not None for x in lines):
        if not 0 <= at < len(lines):
            return None
        cands = [i for i, a in enumerate(found) if a.get("line") == lines[at]]
    else:
        cands = sorted(range(len(found)), key=lambda i: (i != at, abs(i - at)))
    for test in (lambda i: own(i) == q, lambda i: q.startswith(own(i))):
        fits = [i for i in cands if test(i) and str(i) not in taken]
        if fits:
            return str(fits[0])
    return None


def realign(room_id: str) -> int:
    """A ledger from before #195 keyed its answers by the ask's number when an
    ask holding two questions was one ask: each answer moves to the ask whose
    question it quotes (the first part of a split one), once. An answer with
    no ask of its own leaves the ledger as it was (it is tried again at the
    next start). How many messages' answers moved."""
    P = _d.points
    with P._LOCK:
        led = P.load(room_id)
        if led.get("asksKeys", 1) >= P.ASKS_KEYS:
            return 0
        moved = 0
        for mid, got in list(led["asks"].items()):
            if not isinstance(got, dict) or not got:
                continue
            found = balloon_asks(room_id, mid)
            new: dict = {}
            for k, ans in sorted(got.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
                j = _place(found, k, ans, new)
                if j is None:
                    _d.points._log(f"{room_id}: answer {mid}:{k} has no ask of its own; the ledger stays as it was")
                    return 0
                new[j] = ans
            if new != got:
                led["asks"][mid] = new
                moved += 1
        led["asksKeys"] = P.ASKS_KEYS
        P._save(room_id, led)
    forget()
    return moved


def realign_all() -> None:
    """:func:`realign` every ledger on disk (once, at the hub's start)."""
    for f in sorted(_d.points._dir().glob("room-*.json")):
        try:
            n = realign(f.stem)
            if n:
                print(f"[asks] {f.stem}: answers of {n} message(s) moved to their asks", flush=True)
        except Exception as e:      # noqa: BLE001 — one room never stops the others
            print(f"[asks] {f.stem}: answers not realigned: {e!r}", flush=True)


def open_by_room(summaries: list[dict], now: float | None = None) -> dict[str, list[dict]]:
    """:func:`open_in` for every room, worked out at most every
    :data:`CACHE_S` (the attention poll asks every second and a half)."""
    global _RESULT, _RESULT_REV
    now = time.time() if now is None else now
    with _d.holding(_LOCK):
        if now - _RESULT[0] < CACHE_S and changes.fresh(_RESULT_REV):
            return _RESULT[1]
        out, rev = {}, changes.asked()          # the summaries are the caller's: as new as it was asked for
        for s in summaries:
            if not s.get("launched", True) or _d.normalize_workflow(s.get("workflow")) == "done":
                continue
            try:
                got = open_in(s, now)
            except Exception as e:      # noqa: BLE001 — one room's trouble hides no other's
                print(f"[asks] {s.get('id')}: open asks not read: {e!r}", flush=True)
                continue
            if got:
                out[s["id"]] = got
        _RESULT, _RESULT_REV = (now, out), rev
        return out


def forget() -> None:
    """Drop the worked-out open asks (an answer was just recorded)."""
    global _RESULT
    with _LOCK:
        _RESULT = (0.0, {})

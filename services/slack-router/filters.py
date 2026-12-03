"""Filters per project or per thread (#465, gap 6): a routing row's Only cell.

A project, or one thread, can ask for less than every message routed to it.
The Only cell holds one or more alternatives separated by ``;``; a message
passes when any alternative passes. An alternative is any of:

- ``from: Name, U0ABC``: only these authors (names or ids, as the Author column);
- ``kind: proposal, decision, question``: only these kinds, told by words
  (:func:`kinds_of`), never by a model;
- ``rule: only the three topics: X, Y, Z`` (or the words alone, without
  ``rule:``): a short written rule a cheap model applies.

All the terms of one alternative must pass. A rule is asked of the model only
when the alternative's other terms pass and no alternative without a rule let
the message through already; every rule of a check goes to one model run.
"""

from __future__ import annotations

import json
import re

KINDS = ("proposal", "decision", "question")
_MARK = re.compile(r"\b(from|authors?|kinds?|rule)\s*:", re.I)
_QWORDS = {"who", "what", "when", "where", "why", "how", "which", "can", "could", "should", "would", "is", "are",
           "do", "does", "did", "will", "any", "anyone", "shall", "may", "have", "has"}
_PROPOSAL = re.compile(
    r"\b(?:propos\w*|suggest\w*|how about|what if we|let'?s|we could|we should|shall we|i'?d (?:like|suggest|go)|"
    r"recommend\w*|option [a-z0-9]\b|my take|idea\b|the plan is|i plan to|rfc\b|draft\b|could we|why don'?t we)",
    re.I)
_DECISION = re.compile(
    r"\b(?:decid\w*|decision|we'?ll go with|going with|go with|agreed|we agree|approved?|final(?:ly|i[sz]ed)?\b|"
    r"signed? off|settled|conclu\w*|resolved|we will|done deal|confirmed|go ahead|green ?light|lgtm)",
    re.I)


class Alt(dict):
    """One alternative: {"from": (names), "kind": (kinds), "rule": text}."""


def parse_only(cell, log=None) -> tuple:
    """An Only cell's alternatives; () for an empty cell (no filter)."""
    out = []
    for part in re.split(r";", str(cell or "")):
        part = part.strip()
        if not part:
            continue
        alt = Alt({"from": (), "kind": (), "rule": ""})
        marks = list(_MARK.finditer(part))
        head = part[:marks[0].start()] if marks else part
        if head.strip():
            alt["rule"] = head.strip()
        for i, m in enumerate(marks):
            value = part[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(part)].strip().strip(",")
            key = m.group(1).casefold()
            if key.startswith("author") or key == "from":
                alt["from"] = alt["from"] + _names(value)
            elif key.startswith("kind"):
                kinds = []
                for k in re.split(r"[,/]|\band\b|\bor\b", value):
                    k = k.strip().casefold().rstrip("s")
                    if k in KINDS:
                        kinds.append(k)
                    elif k and log:
                        log(f"routing.md Only: kind {k!r} is not proposal, decision or question; left out")
                alt["kind"] = alt["kind"] + tuple(kinds)
            else:
                alt["rule"] = (alt["rule"] + " " + value).strip()
        if alt["from"] or alt["kind"] or alt["rule"]:
            out.append(alt)
    return tuple(out)


def _names(cell) -> tuple:
    out = []
    for part in re.split(r",", cell or ""):
        part = re.sub(r"^<@([A-Z0-9]+)(?:\|[^>]*)?>$", r"\1", part.strip()).lstrip("@").strip()
        if part:
            out.append(part.casefold())
    return tuple(out)


def _author_in(names, author, author_id) -> bool:
    name, uid = str(author or "").casefold(), str(author_id or "").casefold()
    return any(a == uid or a == name or re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", name)
               for a in names if a)


def kinds_of(text) -> set:
    """What a message is, by its words: any of proposal, decision, question."""
    raw = str(text or "")
    out = set()
    words = re.findall(r"[a-z']+", raw.casefold())
    if "?" in raw or (words and words[0] in _QWORDS):
        out.add("question")
    if _PROPOSAL.search(raw):
        out.add("proposal")
    if _DECISION.search(raw):
        out.add("decision")
    return out


def describe(alts) -> str:
    parts = []
    for a in alts:
        bits = ([f"from {', '.join(a['from'])}"] if a["from"] else []) + (
            [f"kind {', '.join(a['kind'])}"] if a["kind"] else []) + ([f"rule “{a['rule']}”"] if a["rule"] else [])
        parts.append(" and ".join(bits))
    return "; or ".join(parts)


def judge(alts, text, author="", author_id="") -> tuple:
    """("pass", ()) | ("drop", ()) | ("rule", (rules, any of which lets it through))."""
    if not alts:
        return "pass", ()
    rules, kinds = [], None
    for a in alts:
        if a["from"] and not _author_in(a["from"], author, author_id):
            continue
        if a["kind"]:
            kinds = kinds_of(text) if kinds is None else kinds
            if not kinds & set(a["kind"]):
                continue
        if not a["rule"]:
            return "pass", ()
        rules.append(a["rule"])
    return ("rule", tuple(dict.fromkeys(rules))) if rules else ("drop", ())


# ---------- the one model run a check makes for the written rules ----------

SYSTEM = ("You filter Slack messages for a script. For each numbered check, say whether the message meets "
          "the rule. Judge by the message's words only. Answer with one JSON object and nothing else, "
          'mapping each check number to true or false, for example {"1": true, "2": false}.')
MAX_CHECKS = 40


def prompt(checks) -> str:
    """``checks``: [(text, author, rule)], numbered from 1."""
    out = []
    for i, (text, author, rule) in enumerate(checks, 1):
        out.append(f"Check {i}\nRule: {rule}\nFrom: {author}\nMessage: {str(text)[:1500]}")
    return "\n\n".join(out)


def verdicts(answer: str, count: int) -> dict | None:
    """{number: bool} from the model's answer, or None when it cannot be read."""
    m = re.search(r"\{.*\}", str(answer or ""), re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for k, v in data.items():
        try:
            n = int(str(k).strip())
        except ValueError:
            continue
        if 1 <= n <= count and isinstance(v, bool):
            out[n] = v
    return out

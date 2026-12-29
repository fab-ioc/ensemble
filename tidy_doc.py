"""The documentation that Tidy up wrote (#539), given to an agent in parts.

It is the project's ROADMAP.md and holds everything that is true, hundreds of
kilobytes: read whole it fills an agent's conversation. So an agent gets the
general part and the list of subjects, asks for the subject it works on, and
changes single lines. The person's page reads and saves the file as it is.

No I/O here: text in, text out.
"""
from __future__ import annotations

import re

from tidy_read import _INTRO, BY_AREA, HEAD, PARTS, tokens

_TOP = 6_000                    # characters: where the documentation says what it is
_SUBJECT_HEADS = tuple(HEAD[k] for k in BY_AREA)
_NONE = "Without a subject"
LINE_MAX = 4_000
KEEP = 0.75                     # of its lines, word for word, in a text that replaces all of it


def is_doc(text: str) -> bool:
    """Whether Tidy up made it. A person may have changed the first words, so
    its list of parts with a subject below one of them counts too."""
    return _INTRO in text[:_TOP] or bool(re.search(r"(?m)^\*\*Contents:\*\* ", text[:_TOP]) and any(
        re.search(rf"(?m)^## {re.escape(h)}\s*$", text) for h in _SUBJECT_HEADS) and re.search(r"(?m)^### ", text))


def _blocks(text: str) -> list[dict]:
    """[{head, sub, text}]: the text cut at its ## and, below the parts sorted by subject, its ###."""
    out = [{"head": "", "sub": "", "text": ""}]
    for ln in text.splitlines(keepends=True):
        two, three = re.match(r"## +(.+?)\s*$", ln), re.match(r"### +(.+?)\s*$", ln)
        if two:
            out.append({"head": two[1], "sub": "", "text": ""})
        elif three and out[-1]["head"] in _SUBJECT_HEADS:
            out.append({"head": out[-1]["head"], "sub": three[1], "text": ""})
        out[-1]["text"] += ln
    return out


def _cut(text: str) -> tuple[str, dict[str, list[dict]]]:
    """(the general part, the rest by subject). A part somebody added further
    down, and the list of sources, stand among the subjects with their own name."""
    general, by, below = [], {}, False
    for b in _blocks(text):
        below = below or b["head"] in _SUBJECT_HEADS
        if not below:
            general.append(b["text"])
        elif b["head"] not in _SUBJECT_HEADS:
            by.setdefault(b["head"], []).append(b)
        elif b["sub"] or b["text"].split("\n", 1)[-1].strip():
            by.setdefault(b["sub"] or _NONE, []).append(b)
    return "".join(general).rstrip() + "\n", by


def overview(text: str) -> dict:
    """{text: down to the open questions, subjects: [{subject, tokens}], tokens: of all of it}."""
    general, by = _cut(text)
    return {"text": general, "tokens": tokens(text),
            "subjects": [{"subject": s, "tokens": tokens("".join(b["text"] for b in bs))} for s, bs in by.items()]}


def subject(text: str, name: str) -> tuple[str, str]:
    """(the subject's name as written, its decisions and how it works today); ("", "") when there is none."""
    want = " ".join(name.split()).casefold()
    for s, bs in _cut(text)[1].items():
        if s.casefold() == want:
            return s, "\n\n".join((f"## {b['head']}\n\n" if b["sub"] else "") + b["text"].strip() for b in bs) + "\n"
    return "", ""


def _line(words: str) -> str:
    """A line as the documentation has it."""
    words = words.strip()
    return words if re.match(r"[-*+] ", words) or not words else f"- {words}"


def change(text: str, changes: list) -> tuple[str, str]:
    """(the text with the changes, why not): all of them or none. A change is
    {old, new}: that one line, "" takes it out; or {part, subject, new}: a new
    line at the end of that part, and of that subject where the part has subjects."""
    lines = text.split("\n")
    for n, c in enumerate(changes, 1):
        if not isinstance(c, dict) or not isinstance(c.get("new"), str) or not all(
                isinstance(c.get(k, ""), str) for k in ("old", "part", "subject")):
            return "", f"change {n}: give `new`, and either `old` or `part`, each as text"
        new, old = c["new"].strip(), (c.get("old") or "").strip()
        if "\n" in new or "\r" in new or new.startswith("#") or len(new) > LINE_MAX:
            return "", f"change {n}: `new` is one line of at most {LINE_MAX} characters, not a heading"
        new = _line(new)
        part, sub = (c.get("part") or "").strip().casefold(), " ".join((c.get("subject") or "").split())
        if old:
            head = area = ""
            at = []
            for i, ln in enumerate(lines):
                if ln.startswith("## "):
                    head, area = ln[3:].strip(), ""
                elif ln.startswith("### "):
                    area = ln[4:].strip()
                elif head and ln.rstrip() == _line(old) and part in ("", head.casefold()) and sub.casefold() in ("", area.casefold()):
                    at.append(i)
            if len(at) != 1:
                return "", (f"change {n}: no line reads exactly like its `old`; read it again and copy the whole line" if not at else
                            f"change {n}: {len(at)} lines read like its `old`; name its `part` and `subject` too")
            lines[at[0]:at[0] + 1] = [new] if new else []
            continue
        if not new:
            return "", f"change {n}: there is nothing in `new`"
        heads = {h.casefold(): h for _, h in PARTS}
        if part not in heads:
            return "", f"change {n}: `part` is one of: {', '.join(heads.values())}"
        why = _add(lines, heads[part], sub, new)
        if why:
            return "", f"change {n}: {why}"
    return "\n".join(lines), ""


def _add(lines: list[str], head: str, sub: str, new: str) -> str:
    names = [s for s in _cut("\n".join(lines))[1] if s != _NONE]
    if head in _SUBJECT_HEADS:
        sub = next((s for s in names if s.casefold() == sub.casefold() and f"### {s}" in (ln.rstrip() for ln in lines)), "")
        if not sub:
            return f"`subject` for “{head}” is one of: {', '.join(s for s in names if any(ln.rstrip() == f'### {s}' for ln in lines))}"
    else:
        sub = ""
    after = [h for _, h in PARTS][[h for _, h in PARTS].index(head) + 1:] + ["Sources"]
    start = next((i for i, ln in enumerate(lines) if ln.rstrip() == f"## {head}"), None)
    if start is None:                                   # the part had no line yet
        start = next((i for i, ln in enumerate(lines) if ln.startswith("## ") and ln[3:].strip() in after), len(lines))
        lines[start:start] = [f"## {head}", "", ""]
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    if sub:
        at = next((i for i in range(start + 1, end) if lines[i].rstrip() == f"### {sub}"), None)
        if at is None:                                  # the subject had no line in this part
            while end > start + 1 and not lines[end - 1].strip():
                end -= 1
            lines[end:end] = ["", f"### {sub}", "", new] if end > start + 1 else [f"### {sub}", "", new]
            return ""
        start, end = at, next((i for i in range(at + 1, end) if lines[i].startswith("### ")), end)
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    lines[end:end] = [new] if end > start + 1 else ["", new]
    return ""


def dropped(was: str, now: str) -> tuple[int, int]:
    """(lines of the documentation that are not in the new text, all its lines), its list of sources not counted."""
    def rows(t):
        return [ln.strip() for b in _blocks(t) if b["head"] != "Sources" for ln in b["text"].splitlines() if re.match(r"[-*+] ", ln)]
    old, there = rows(was), set(rows(now))
    return sum(ln not in there for ln in old), len(old)

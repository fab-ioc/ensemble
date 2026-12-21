"""A thread made afterwards from recent messages of a PO chat (#452, issue 80).

The person picks a main-chat message and "Make thread…": the hub offers the
main chat's messages from an hour before it up to now (:func:`suggest`), the
ones of the same conversation ticked, each with why; the person changes the
ticks and the title, and :func:`make` keeps the choice in the chat's thread
record (``side["made"]``). Nothing is rewritten: :func:`threads.assign`
reads the record and puts the ticked messages in the thread, and keeps the
others where they were then. :func:`undo` forgets the choice.

The ticks follow a plain rule, so they show at once: the points the picked
message makes, answers or names; their answers and cards; the tasks they
name; the PO's reply just after a ticked message; and a message of the
person's sharing two of its words.
"""
from __future__ import annotations

import re
import time

import message_refs
import points
import threads
from threads import _num

PREVIEW = 200                   # what a row of the picker shows of a message
TITLE_WORDS = 8                 # a suggested title: this many words at most
_MSG_LINK = re.compile(r"[?&]msg=([0-9a-zA-Z:_.-]{4,80})")
_WORD = re.compile(r"[a-z][a-z0-9'-]{3,}")
# What a row of the picker leaves out of a message's words: a report's head
# ("[report] completed from task 'T' (#453, sam): "), a hub line's "[kind] ",
# and a card answer's 'Re "question": ' (the row shows the answer).
_REPORT_HEAD = re.compile(r"\[report\] .+? from task '.*?' \([^\s,()]+, [^()]*?\): ")
_HUB_HEAD = re.compile(r"\[[a-z][a-z ]*\] ")
_CARD_ANSWER = re.compile(r"Re [“\"].*?[”\"]: +")
_STOP = frozenset("""
about above after again against also among another anything around because been before being below
between both cannot could does doing done down during each either else even every from further have
having here into itself just like made make many more most much must need only other over please
same should since some still such than that their them then there these they thing things this
those though through under until very want were what when where which while will with without would
your yours yeah okay good great thanks thank sure maybe right well look looks also really already
""".split())


class NotOffered(KeyError):
    """A message the picker cannot start from, or a tick it did not offer."""


def _text(r: dict) -> str:
    return (r.get("turn") or {}).get("text") or ""


def _words(text: str) -> set[str]:
    prose = points.norm_text(points._prose(points.strip_point_lines(
        message_refs.strip_message_refs(text or ""))))
    return {w.strip("'-") for w in _WORD.findall(prose)} - _STOP


def _links(text: str) -> set[str]:
    return set(_MSG_LINK.findall(text or ""))


def _excluded(idx: dict, mid: str) -> bool:
    """A balloon in a thread the person has (chosen, an outside one, one
    made afterwards), a reply sent to the chat too, a line in parts, or one
    hidden: not offered, and left as it is."""
    if mid in idx.get("hidden", ()) or mid in idx["also"] or mid in (idx.get("split") or {}):
        return True
    if not threads._in_channel(idx, mid):
        return True
    for t in idx["of"].get(mid) or ():
        th = idx["threads"].get(t) or {}
        if t != "team:activity" and (th.get("chosen") or th.get("outside") or th.get("made")):
            return True
    return False


def window(idx: dict, cards: list[dict], start: float) -> list[dict]:
    """The chat's entries from ``start`` on, oldest first, as the picker and
    the record see them: ``{id, kind, ts, where, offer, rec | card}``.
    ``kind``: human, po, report, hub or card; ``where``: main or team (Team
    activity); ``offer``: the picker lists it (the person's, the PO's, a
    report, a hub line naming a task, a main-chat card)."""
    out = []
    for r in idx["recs"]:
        mid = r["mid"]
        if not r["ts"] or r["ts"] < start or _excluded(idx, mid):
            continue
        tids = idx["of"].get(mid) or []
        where = "team" if tids and all(t == "team:activity" for t in tids) else "main"
        if r["role"] == "agent":
            kind = "po"
        else:
            k = r.get("kind") or "human"
            kind = k if k in ("human", "report") else "hub"
        offer = kind in ("human", "po", "report") or kind == "hub" and any(
            threads._hub_task_refs(r.get("kind") or "", _text(r)))
        out.append({"id": mid, "kind": kind, "ts": r["ts"], "where": where, "offer": offer, "rec": r})
    held = idx.get("cards") or {}
    hidden = idx.get("hidden", ())
    for c in cards:
        if _num(c.get("ts")) >= start and c["id"] not in held and c["id"] not in hidden:
            out.append({"id": c["id"], "kind": "card", "ts": _num(c["ts"]), "where": "main", "offer": True,
                        "card": c})
    out.sort(key=lambda e: e["ts"])
    return out


def _facts(items: list[dict], led: dict) -> dict[str, dict]:
    """What the rule reads of each entry: the points it makes, answers or
    names, the cards it answers or links, its tasks and words."""
    pts = {p["id"]: p for p in led.get("points") or []}
    made: dict[str, list[str]] = {}
    answers: dict[str, list[str]] = {}
    card_of: dict[str, set[str]] = {}       # a balloon → the cards its points answer (ask:<card>:<n>)
    for p in pts.values():
        if p.get("mid"):
            made.setdefault(p["mid"], []).append(p["id"])
            key = str(p.get("key") or "")
            if key.startswith("ask:"):
                card_of.setdefault(p["mid"], set()).add(key[4:].rpartition(":")[0])
        for a in p.get("answers") or []:
            if a.get("mid"):
                answers.setdefault(a["mid"], []).append(p["id"])
    out = {}
    for e in items:
        f = {"points": set(), "tasks": set(), "words": set(), "cards": set(), "links": set()}
        if e["kind"] == "card":
            c = e["card"]
            f["points"] = {i for i in c.get("points") or [] if i in pts} \
                | {i for i in points.re_ids(c["text"]) + threads._point_mentions(c["text"]) if i in pts}
            f["tasks"] = set(points.task_refs(c["text"]))
            f["links"] = _links(c["text"])
        else:
            r, text = e["rec"], _text(e["rec"])
            mid = r["mid"]
            if e["kind"] in ("human", "po"):
                own = made.get(mid, []) + [i for i in r.get("pts") or [] if i in pts]
                f["made"] = set(own)
                f["points"] = set(own) | set(answers.get(mid, [])) | {
                    i for i in (r.get("re") or []) + threads._point_mentions(text) if i in pts}
                # #482: a thread name in a point line ("Fix #21") is no task.
                f["tasks"] = set(points.task_refs(points.strip_point_lines(text)))
                f["links"] = _links(text)
                f["cards"] = card_of.get(mid, set())
                if e["kind"] == "human":
                    f["words"] = _words(text)
            elif e["kind"] == "report":
                f["tasks"] = {r.get("task")} - {"", None}
                f["points"] = {i for i in threads._point_mentions(r.get("taskTitle") or "") if i in pts}
            else:
                f["tasks"] = set(threads._hub_task_refs(r.get("kind") or "", text)) - {""}
        out[e["id"]] = f
    return out


def _with(items: list[dict]) -> dict[str, list[str]]:
    """A card and the PO's words just before it (#430: one balloon on the
    page): ticked together."""
    out: dict[str, list[str]] = {}
    prev = None
    for e in items:
        if e["kind"] == "card" and prev is not None and prev["kind"] == "po" \
                and 0 <= e["ts"] - prev["ts"] <= threads.ASK_JOIN_S \
                and threads._joins_card(prev["rec"], False):
            out.setdefault(e["id"], []).append(prev["id"])
            out.setdefault(prev["id"], []).append(e["id"])
        if e["offer"]:
            prev = e
    return out


def pick(items: list[dict], seed: str, led: dict) -> dict[str, str]:
    """The entries of the seed's conversation, each with why it is ticked
    (``{id: reason}``; the seed's reason is "picked")."""
    offered = [e for e in items if e["offer"]]
    facts = _facts(offered, led)
    groups = _with(offered)
    pts = {p["id"]: p for p in led.get("points") or []}
    if seed not in facts:
        return {}
    kinds = {e["id"]: e["kind"] for e in offered}
    why = {seed: "picked"}
    subject = set(facts[seed]["points"])
    tasks = set(facts[seed]["tasks"])
    words = set(facts[seed]["words"]) or _words(
        " ".join((pts.get(i) or {}).get("text") or "" for i in subject))

    def grow(f: dict) -> None:
        subject.update(f["points"])
        tasks.update(f["tasks"])

    def subject_tasks() -> None:
        for i in list(subject):
            p = pts.get(i) or {}
            tasks.update(([p["task"]] if p.get("task") else []) + points.task_refs(p.get("text") or ""))

    subject_tasks()
    changed = True
    while changed:
        changed = False
        last_input = None                   # the latest input (the person's, a report, a hub line)
        for e in offered:
            i, f = e["id"], facts[e["id"]]
            if i in why:
                if e["kind"] in ("human", "report", "hub"):
                    last_input = i
                continue
            reason = ""
            shared = sorted(f["points"] & subject, key=lambda x: (len(x), x))
            if e["kind"] == "human":
                if shared:
                    reason = shared[0]
                elif f["cards"] & set(why):
                    reason = "answer"
                elif f["links"] & set(why):
                    reason = "quotes"
                elif len(f["words"] & words) >= 2:
                    reason = "same words"
            elif e["kind"] == "po":
                others = f["points"] - subject
                if shared:
                    reason = shared[0]
                elif f["links"] & set(why):
                    reason = "card"
                elif last_input in why and kinds[last_input] == "human" and not others:
                    reason = "reply"
                elif f["tasks"] & tasks:
                    reason = "#" + sorted(f["tasks"] & tasks)[0].lstrip("#")
            elif e["kind"] == "card":
                if shared:
                    reason = "card"
                elif any(g in why for g in groups.get(i, ())) or (f["links"] & set(why)):
                    reason = "card"
            else:
                hit = f["tasks"] & tasks
                if hit:
                    reason = "#" + sorted(hit)[0].lstrip("#")
                elif shared:
                    reason = shared[0]
            if e["kind"] in ("human", "report", "hub"):
                last_input = i
            if not reason:
                continue
            why[i] = reason
            changed = True
            if e["kind"] in ("human", "card") or reason.startswith("P"):
                before = len(subject)
                grow(f)
                if len(subject) != before:
                    subject_tasks()
            for g in groups.get(i, ()):
                if g not in why:
                    why[g] = "card" if kinds[g] == "card" else "with card"
                    # One balloon with the card: what its words name (the
                    # task "#453" of "The JSON fix is #453.") is the subject's.
                    before = len(subject)
                    grow(facts[g])
                    if len(subject) != before:
                        subject_tasks()
    return why


def _title(why: dict, items: list[dict], led: dict, seed: str) -> str:
    pts = {p["id"]: p for p in led.get("points") or []}
    for e in items:
        if e["id"] in why and e["kind"] == "human":
            for i in points.point_ids(_text(e["rec"])) or []:
                if i in pts:
                    return threads._words(pts[i].get("text") or "", TITLE_WORDS)
            break
    seed_e = next((e for e in items if e["id"] == seed), None)
    if seed_e is None:
        return ""
    text = seed_e["card"]["text"] if seed_e["kind"] == "card" else _text(seed_e["rec"])
    return threads._words(text, TITLE_WORDS)


def _start(idx: dict, cards: list[dict], seed: str, frm) -> float:
    r = idx["by_mid"].get(seed)
    ts = r["ts"] if r is not None else next((_num(c["ts"]) for c in cards if c["id"] == seed), 0.0)
    if not ts:
        raise NotOffered(seed)
    start = ts - threads.MADE_WINDOW_S
    if frm not in (None, ""):
        f = float(frm)
        if f == f and f < ts:      # not NaN; an earlier start widens it
            start = min(start, f)
    return start


def _view(room_id: str, room: dict | None, seed: str, frm):
    room = room if room is not None else threads._d.chatroom.get_room(room_id)
    idx = threads.build(room_id, room)
    if idx is None:
        raise NotOffered(room_id)
    cards = threads.room_cards(room)
    start = _start(idx, cards, seed, frm)
    items = window(idx, cards, start)
    offered = [e for e in items if e["offer"]]
    if not any(e["id"] == seed for e in offered):
        raise NotOffered(seed)
    return idx, items, offered, start


def _row(e: dict, why: dict, groups: dict) -> dict:
    if e["kind"] == "card":
        c = e["card"]
        text, who = (c.get("questions") or [c["text"]])[0], "card"
    else:
        text, who = _text(e["rec"]).lstrip(), threads._who(e["rec"])
        head = {"report": _REPORT_HEAD, "hub": _HUB_HEAD, "human": _CARD_ANSWER}.get(e["kind"])
        m = head.match(text) if head else None
        if m and text[m.end():].strip():
            text = text[m.end():]
    text = " ".join(points.strip_point_lines(message_refs.strip_message_refs(text)).split())
    row = {"id": e["id"], "kind": e["kind"], "who": who, "ts": e["ts"], "where": e["where"],
           "text": text if len(text) <= PREVIEW else text[:PREVIEW - 1].rstrip() + "…",
           "ticked": e["id"] in why, "why": why.get(e["id"], "")}
    if e["kind"] == "report":
        row["task"] = e["rec"].get("task") or ""
    if groups.get(e["id"]):
        row["with"] = list(groups[e["id"]])
    return row


def _shown(offered: list[dict], seed: str) -> tuple[int, int]:
    """The rows the picker lists of a busy window (review 1): at most
    ``MADE_MAX``, the picked message always among them, a third of them
    before it."""
    n = len(offered)
    if n <= threads.MADE_MAX:
        return 0, n
    at = next(k for k, e in enumerate(offered) if e["id"] == seed)
    lo = max(0, min(at - threads.MADE_MAX // 3, n - threads.MADE_MAX))
    return lo, lo + threads.MADE_MAX


def suggest(room_id: str, room: dict | None, seed: str, frm=None) -> dict:
    """What the picker shows for the message ``seed``: the window's
    messages, the hub's ticks and why, a title, and where an hour earlier
    starts. ``cutBefore``/``cutAfter``: rows of a busy window not listed.
    ``NotOffered`` for a message it cannot start from."""
    idx, items, offered, start = _view(room_id, room, seed, frm)
    led = points.load(room_id)
    why = pick(offered, seed, led)
    groups = _with(offered)
    lo, hi = _shown(offered, seed)
    return {"seed": seed, "from": start, "earlier": start - threads.MADE_WIDEN_S,
            "title": _title(why, offered, led, seed),
            "cutBefore": lo, "cutAfter": len(offered) - hi,
            "items": [_row(e, why, groups) for e in offered[lo:hi]]}


def make(room_id: str, room: dict | None, seed: str, frm, ids, title, now: float | None = None) -> dict:
    """Make the thread: the ticked ``ids`` (offered by :func:`suggest` for
    the same message and start) go in it, the rest of the window stays where
    it is. Returns ``{thread, n, title}``. ``NotOffered`` for ids the picker
    did not offer, ``ValueError`` for no message ticked or a title that is
    not text."""
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError("ids is a list of message ids")
    if title is not None and not isinstance(title, str):
        raise ValueError("a thread's title is text")
    now = time.time() if now is None else now
    idx, items, offered, start = _view(room_id, room, seed, frm)
    by_id = {e["id"]: e for e in offered}
    bad = [i for i in ids if i not in by_id]
    if bad:
        raise NotOffered(bad[0])
    groups = _with(offered)
    ticked = set(ids)
    for i in list(ticked):
        ticked.update(groups.get(i, ()))
    mids = [e["id"] for e in offered if e["id"] in ticked and e["kind"] != "card"]
    if not mids:
        raise ValueError("tick at least one message")
    cards = [e["id"] for e in offered if e["id"] in ticked and e["kind"] == "card"]
    # A card and the PO's words just before it are one balloon on the page:
    # one message moved.
    n = len(mids) + sum(1 for c in cards if not set(groups.get(c, ())) & set(mids))
    stay = {e["id"]: e["where"] for e in items if e["id"] not in ticked}
    tid = "m:" + mids[0]
    name = threads.clean_name(title or "")
    with threads._LOCK:
        side = threads.load_side(room_id)
        # The record as it is now (review 1): a thread made meanwhile from
        # an index this one was not built from may hold some of the ticks.
        taken = {x for v in side["made"].values() for x in (v.get("mids") or []) + (v.get("cards") or [])}
        if tid in side["made"] or ticked & taken:
            raise NotOffered(tid if tid in side["made"] else sorted(ticked & taken)[0])
        prior = {k: side[k][tid] for k in ("names", "seen", "archived", "deleted") if tid in side[k]}
        side["made"][tid] = {"title": name, "at": now, "from": start, "mids": mids, "cards": cards,
                             "n": n, "stay": stay, "prior": prior}
        for k in ("deleted", "archived", "names"):
            side[k].pop(tid, None)
        side["seen"][tid] = now
        threads._save_side(room_id, side)
    return {"thread": tid, "n": n, "title": name}


def undo(room_id: str, tid: str, now: float | None = None) -> bool:
    """Undo a thread made afterwards, within ``MADE_UNDO_S`` (ten minutes,
    as the page says): its messages are back where they were.
    ``KeyError`` for a thread not made afterwards, ``ValueError`` once too
    late."""
    now = time.time() if now is None else now
    with threads._LOCK:
        side = threads.load_side(room_id)
        rec = side["made"].get(tid) if isinstance(tid, str) else None
        if rec is None:
            raise KeyError(tid)
        if now - _num(rec.get("at")) > threads.MADE_UNDO_S:
            raise ValueError("too late to undo")
        side["made"].pop(tid)
        prior = rec.get("prior") or {}
        for k in ("names", "seen", "archived", "deleted"):
            # What the record held for the id before it was made, as it was.
            if k in prior:
                side[k][tid] = prior[k]
            else:
                side[k].pop(tid, None)
        threads._save_side(room_id, side)
    return True

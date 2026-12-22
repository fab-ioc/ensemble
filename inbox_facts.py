"""Which of a chat's messages the Inbox and "needs you" look at (#495, P547 step 10).

Both ask a room the same few things: what was said last, what its agents put to
the person since the person last wrote, each agent's newest finished report,
and every message that may hold a question. ``fold`` keeps where those are in
the chat, forward over its messages, so the database's writer reads only the
lines added to a log; ``wanted`` names them. A room with only these messages
gives ``attention._summarize`` and ``asks.message_asks`` the answers the whole
room gives (tests/test_inbox_facts.py holds the two against each other), and
those functions stay the only place that decides anything.

A place is a message's number in the chat, from 0: ``messages.seq`` of the
database. Lines that are no message count as well. A change of what ``fold``
keeps, or of how asks.py finds a question, needs another ``VERSION``: the
database then works its states out again at the next start.
"""
from __future__ import annotations

import itertools

import asks
import chatroom
import list_facts

VERSION = 2


def fold(state: dict | None, msgs) -> dict:
    """``state`` (None: before the first message) after ``msgs``.

    ``tail``: what is looked at after the person last wrote, as ``[place, who,
    ts, what]`` (:func:`_what`)."""
    s = {**state, "done": dict(state["done"]), "asks": list(state["asks"]), "tail": list(state["tail"])} if state else {
        "n": 0, "last": None, "done": {}, "asks": [], "tail": []}
    for m in msgs:
        at = s["n"]
        s["n"] += 1
        if not isinstance(m, dict):
            continue
        if _may_ask(m):
            s["asks"].append(at)
        if chatroom.is_command_record(m):
            continue                        # nobody's word
        sender, notice = m.get("from"), m.get("noticeKind") == "rotation"
        progress = chatroom.is_progress(m)
        if not progress and not (notice and (m.get("rotation") or {}).get("startedAt")):
            s["last"] = at
        if m.get("kind") == "report" and m.get("reportKind") == "completed" and isinstance(sender, str):
            s["done"][sender] = at
        if sender == "user":                # nothing before it is open
            s["tail"] = [[at, sender, None, REPORT]]
        elif not _elsewhere(sender):
            _follow(s["tail"], [at, sender, m.get("ts"), ASIDE if progress else _what(m)])
    return s


REPORT, ASIDE = "report", "aside"


def _what(m: dict) -> str:
    """A report, an aside to an agent of another chat, or whom a plain message
    is for. A progress line is an aside as well (:func:`fold`)."""
    if m.get("kind") == "report":
        return REPORT
    to = m.get("to") or ""
    return ASIDE if not isinstance(to, str) else to if to in ("user", "all", "") else ASIDE if "@" in to else "to " + to


def _elsewhere(sender) -> bool:
    """The hub, or an agent of another chat: never one of this room's agents."""
    return sender == "ensemble" or (isinstance(sender, str) and "@" in sender)


def _follow(tail: list, new: list) -> None:
    """Add ``new`` and forget what can no longer change an answer. A plain
    message says that its agent put something to someone: the agent's newer one
    for the same says that as well, and the older is then no more than an
    aside. An aside says only whether an answer in the terminal came after it;
    an older message of the same agent says so too, with only asides between
    them (:func:`_covered`). So agents who talk to each other for days leave a
    few entries each."""
    tail.append(new)
    at = len(tail) - 1
    if new[3] not in (REPORT, ASIDE):
        for i in range(at - 1, -1, -1):
            if tail[i][1] == new[1] and tail[i][3] == new[3]:
                tail[i] = [*tail[i][:3], ASIDE]     # another list: the state before keeps its own
                at = i
                break
    while at < len(tail) and tail[at][3] == ASIDE:
        if _covered(tail, at):
            del tail[at]
        else:
            at += 1


def _covered(tail: list, at: int) -> bool:
    """Whether an older message of the same agent ends the look back wherever
    this aside would, with nothing between them that says anything."""
    _at, who, ts, _w = tail[at]
    if not isinstance(ts, (int, float)):
        return False
    for _a, before, t0, what in reversed(tail[:at]):
        if before == who and isinstance(t0, (int, float)) and t0 <= ts:
            return True
        if what != ASIDE:
            return False
    return False


def _may_ask(m: dict) -> bool:
    """Whether some room could find a question in this message; whose it is and
    whether the task has a PO is for the reader."""
    try:
        return (m.get("from") != "user" or chatroom.is_hub_card(m)) and asks.could_ask(m) and bool(asks.of_message(m))
    except Exception:       # noqa: BLE001 — not a message this hub writes: the reader sees it as it is
        return True


def chat_facts(state: dict | None, msgs) -> dict:
    """The facts the database keeps of a chat (state_db.FACTS): what the lists
    say (list_facts.py), with the places above under ``inbox``."""
    msgs = iter(msgs)
    while True:
        some = list(itertools.islice(msgs, 500))        # a long chat is not held whole
        if state is not None and not some:
            return state
        state = {**list_facts.fold(state, some), "inbox": fold((state or {}).get("inbox"), some)}


def wanted(state: dict) -> list[int]:
    """The places of the messages that are looked at, in their order."""
    last = [] if state["last"] is None else [state["last"]]
    return sorted({*last, *state["done"].values(), *state["asks"], *(t[0] for t in state["tail"])})


FACTS = (list_facts.VERSION * 1000 + VERSION, chat_facts)       # state_db.FACTS

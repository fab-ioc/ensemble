"""Which of a chat's messages the Inbox and "needs you" look at (#495, P547 step 10).

Both ask a room the same few things: what was said last, what an agent put to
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

VERSION = 1


def fold(state: dict | None, msgs) -> dict:
    """``state`` (None: before the first message) after ``msgs``."""
    s = {**state, "done": dict(state["done"]), "asks": list(state["asks"])} if state else {
        "n": 0, "since": 0, "done": {}, "asks": []}
    for m in msgs:
        at = s["n"]
        s["n"] += 1
        if not isinstance(m, dict):
            continue
        sender = m.get("from")
        # The newest thing the person said: nothing before it is open, and it
        # may itself be the last message (a rotation's notice never is).
        if sender == "user" and not chatroom.is_command_record(m) and not chatroom.is_progress(m) \
                and m.get("noticeKind") != "rotation":
            s["since"] = at
        if m.get("kind") == "report" and m.get("reportKind") == "completed" and isinstance(sender, str):
            s["done"][sender] = at
        if _may_ask(m):
            s["asks"].append(at)
    return s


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


def wanted(state: dict) -> tuple[int, list[int]]:
    """``(since, before)``: every message from ``since`` on, and these before it."""
    since = state["since"]
    return since, sorted({at for at in [*state["done"].values(), *state["asks"]] if at < since})


FACTS = (list_facts.VERSION * 1000 + VERSION, chat_facts)       # state_db.FACTS

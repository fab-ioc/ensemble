"""What a task's row in the lists says from its chat (#494, P547 step 9).

How many messages, the first the person wrote, the last, the last an agent
wrote, and when it last got news and was last spoken in. ``fold`` works a
state forward over messages, so the database's writer (state_db.py) reads only
the lines added to a log; ``facts`` gives a row its values from a state. The
files' way (dashboard._message_facts) is the same two functions over all of a
room's messages, so both ways answer the same by construction.

A change of what ``fold`` keeps needs another ``VERSION``: the database then
works its states out again at the next start. A change of what ``facts``
gives needs another ``chatroom.CARDS_VERSION`` too: the finished tasks' cards
keep it (tests/test_list_facts.py ties them to this source).
"""
from __future__ import annotations

import chatroom
import points

VERSION = 1
LAST_MAX = 4000


def landmark(m: dict) -> bool:
    """A line the chat draws for orientation (a rotation, a restart), never
    something said: session.html's isLandmark."""
    return bool(m.get("divider")) or (m.get("kind") == "notice" and (
        bool(m.get("rotation")) or m.get("noticeKind") == "restart"))


def _text(m: dict) -> str:
    t = m.get("text")
    return t if isinstance(t, str) else ""


def fold(state: dict | None, msgs) -> dict:
    """``state`` (None: before the first message) after ``msgs``."""
    s = dict(state) if state else {"turns": 0, "user": "", "said": None, "last": "", "agent": "",
                                   "news": 0.0, "pomsg": 0.0, "conv": 0.0}
    for m in msgs:
        if not isinstance(m, dict):
            continue
        s["turns"] += 1
        text, sender = _text(m), m.get("from")
        spoken = bool(text.strip())
        if sender == "user" and spoken and not s["user"]:
            s["user"] = text[:200]
        progress = chatroom.is_progress(m)
        if not progress:
            if s["said"] is None:
                s["said"] = text[:200]
            if len(text) > LAST_MAX:    # whole lines only: a cut point line would show
                s["last"] = text[:text.rfind("\n", 0, LAST_MAX) + 1] or text[:LAST_MAX]
            else:
                s["last"] = text
            # The issue view's summary answers "what did this task do", so it
            # needs the last thing an AGENT said, not a question of one's own.
            if sender != "user" and spoken:
                s["agent"] = text[:400]
        try:
            ts = float(m.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if m.get("kind") == "pomsg":
            s["pomsg"] = ts
        if progress or sender == "ensemble" or landmark(m):
            continue
        s["conv"] = ts
        if not (sender == "user" and (m.get("kind") or "human") == "human"):
            s["news"] = ts
    return s


def facts(state: dict, room: dict) -> dict:
    """A row's values. ``newsMsgAt``: a one-agent chat is its transcript, and
    of its messages only those between POs are news (dashboard.room_news_at)."""
    parts = [p for p in room.get("participants") or [] if isinstance(p, dict) and p.get("kind") == "agent"]
    solo = room.get("mode") == "solo" or len(parts) == 1
    return {"turns": state["turns"], "first": state["user"] or state["said"] or "",
            "last": points.strip_point_lines(state["last"])[:200], "lastAgent": state["agent"],
            "newsMsgAt": state["pomsg"] if solo else state["news"], "convMsgAt": state["conv"]}

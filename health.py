"""Down and works-again notices straight to the person (#465, gap 8).

One mechanism for anything the hub watches that can be down: a Service
(``service_hub._record`` uses it for every Service) and, later, a connector
(#442's "connector down shown" reads the same record and adds its own subject).

A subject's record is a plain dict its owner keeps in its own state file;
:func:`step` advances it by one observation and says what to tell the person:

- ``down``: down for ``AFTER_S`` (10 minutes) of awake time in its hours;
- ``again``: still down, ``EVERY_S`` (30 minutes) of awake time in its hours
  since the person was last told;
- ``up``: it works again after the person was told it was down; said once,
  and only in its hours (an outage that ends at night is said the next morning,
  unless it is down again by then, which is still the same outage).

Awake time: the time between two observations counts only when they are at
most ``max_gap`` apart (the caller's interval plus slack). A longer gap is a
machine asleep or a hub not running, and counts for nothing. Time outside the
hours counts for nothing either, and nothing is told then.

The person is told with the hub's own card in the subject's PO chat
(``chatroom.post_hub_card``, the one #451 shows as "the hub asks" in the
Inbox), with one option, *Seen*. A newer card closes the older one, so the
Inbox holds one card per outage at most.

Record keys: ``failing`` (bool), ``since`` (wall time of the first failure of
the outage), ``awakeS`` (awake seconds in hours, down), ``toldAt`` (``awakeS``
when the person was last told, or None), ``owesUp`` (told down, works again,
not said yet), ``lastAt`` (the last observation), ``card`` ({room, mid, n,
question} of the open card).
"""

from __future__ import annotations

AFTER_S = 600          # down this long (awake, in hours) before the person is told
EVERY_S = 1800         # told again at most this often while it stays down
SEEN = "Seen"


def step(rec: dict, ok: bool, now: float, *, in_hours: bool, max_gap: float,
         after_s: float = AFTER_S, every_s: float = EVERY_S) -> str:
    """Advance ``rec`` by one observation; "" | "down" | "again" | "up"."""
    last = rec.get("lastAt")
    rec["lastAt"] = now
    try:
        gap = now - float(last) if last is not None else 0.0
    except (TypeError, ValueError):
        gap = 0.0
    awake = 0 < gap <= max_gap
    if not ok:
        if not rec.get("failing"):
            if not rec.get("owesUp"):
                rec.update(since=now, awakeS=0.0, toldAt=None)
            # Told down, back at night, down again: the same outage for the person.
            rec.update(failing=True, owesUp=False)
        elif awake and in_hours:
            rec["awakeS"] = float(rec.get("awakeS") or 0) + gap
        if not in_hours:
            return ""
        told = rec.get("toldAt")
        if told is None and float(rec.get("awakeS") or 0) >= after_s:
            rec["toldAt"] = float(rec["awakeS"])
            return "down"
        if told is not None and float(rec.get("awakeS") or 0) - float(told) >= every_s:
            rec["toldAt"] = float(rec["awakeS"])
            return "again"
        return ""
    if rec.get("failing"):
        rec["failing"] = False
        if rec.get("toldAt") is not None:
            rec["owesUp"] = True
        else:
            rec.update(since=None, awakeS=0.0)
    if rec.get("owesUp") and in_hours:
        rec.update(owesUp=False, toldAt=None, since=None, awakeS=0.0)
        return "up"
    return ""


def down_minutes(rec: dict) -> int:
    return max(1, round(float(rec.get("awakeS") or 0) / 60))


def is_card(m: dict) -> bool:
    return isinstance(m, dict) and isinstance(m.get("healthCard"), dict)


def tell(d, rec: dict, room_id: str, sender: str, subject: str, kind: str, text: str,
         question: str, now: float) -> dict | None:
    """Post the person's card for ``kind`` (down | again | up) in ``room_id``,
    closing the subject's earlier card if the person left it open. ``d``: the
    dashboard module (its chatroom, asks and points). Returns the card's
    message, or None when the room is gone."""
    close(d, rec, now)
    asks = d.asks.validated([{"question": question, "options": [
        {"label": SEEN, "detail": "Nothing else happens; the hub keeps checking."}]}])
    msg = d.chatroom.post_hub_card(room_id, sender, text, asks,
                                   {"healthCard": {"subject": subject, "kind": kind}})
    if not msg:
        return None
    rec["card"] = {"room": room_id, "mid": msg.get("id"), "n": int(asks[0].get("n") or 0),
                   "question": question}
    return msg


def close(d, rec: dict, now: float) -> None:
    """Close the subject's open card, if the person has not answered it."""
    card = rec.pop("card", None)
    if not isinstance(card, dict) or not card.get("mid"):
        return
    try:
        d.points.close_ask(card["room"], card["mid"], int(card.get("n") or 0), str(card.get("question") or ""), now)
    except Exception as e:  # noqa: BLE001 — a card left open is no failure of the check
        print(f"[health] the earlier card {card.get('mid')} was not closed: {e!r}", flush=True)

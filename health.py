"""Down and works-again notices straight to the person (#465, gap 8).

One mechanism for anything the hub watches that can be down: a Service
(``service_hub._record`` uses it for every Service) and, later, a connector
(#442's "connector down shown" reads the same record and adds its own subject).

A subject's record is a plain dict its owner keeps in its own state file;
:func:`step` advances it by one observation and says what to tell the person:

- ``down``: down for ``AFTER_S`` (10 minutes) of awake time in its hours, and
  ``EVERY_S`` (30 minutes) of awake time in its hours since the last card of
  either kind, so a Service that flaps never sends cards more often;
- ``again``: still down, ``EVERY_S`` of awake time in its hours since the
  person was last told;
- ``up``: it has worked again for ``AFTER_S`` of awake time in its hours after
  the person was told it was down; said once (an outage that ends at night is
  said the next morning, unless it is down again by then, which is still the
  same outage).

:func:`step` only says what is due; the caller calls :func:`told` once the
card was really posted, so a card that could not be posted (no PO chat, the
option off) is owed no "works again" and holds back nothing.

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
not said yet), ``upSince`` (wall time it works again), ``upS`` (awake seconds
in hours up since then), ``clock`` (awake seconds in hours, any state),
``cardAt`` (``clock`` at the last card posted), ``lastAt`` (the last
observation), ``card`` ({room, mid, n, question} of the open card).
"""

from __future__ import annotations

AFTER_S = 600          # down this long (awake, in hours) before the person is told
EVERY_S = 1800         # told again at most this often while it stays down
SEEN = "Seen"
SEEN_DETAIL = "Nothing else happens; the hub keeps checking."


def step(rec: dict, ok: bool, now: float, *, in_hours: bool, max_gap: float,
         after_s: float = AFTER_S, every_s: float = EVERY_S) -> str:
    """Advance ``rec`` by one observation; "" | "down" | "again" | "up": the
    card that is due. Call :func:`told` when it was posted."""
    last = rec.get("lastAt")
    rec["lastAt"] = now
    try:
        gap = now - float(last) if last is not None else 0.0
    except (TypeError, ValueError):
        gap = 0.0
    counts = 0 < gap <= max_gap and in_hours
    if counts:
        rec["clock"] = float(rec.get("clock") or 0) + gap
    clock = float(rec.get("clock") or 0)
    card_at = rec.get("cardAt")
    quiet = card_at is None or clock - float(card_at) >= every_s
    if not ok:
        if not rec.get("failing"):
            if not rec.get("owesUp"):
                rec.update(since=now, awakeS=0.0, toldAt=None)
            # Told down, works again for less than AFTER_S (or only at night), down
            # again: the same outage for the person.
            rec.update(failing=True, owesUp=False, upSince=None, upS=0.0)
        elif counts:
            rec["awakeS"] = float(rec.get("awakeS") or 0) + gap
        if not in_hours:
            return ""
        told, down = rec.get("toldAt"), float(rec.get("awakeS") or 0)
        if told is None and down >= after_s and quiet:
            return "down"
        if told is not None and down - float(told) >= every_s and quiet:
            return "again"
        return ""
    if rec.get("failing"):
        rec["failing"] = False
        if rec.get("toldAt") is not None:
            rec.update(owesUp=True, upSince=now, upS=0.0)
        else:
            rec.update(since=None, awakeS=0.0)
        return ""
    if rec.get("owesUp"):
        if counts:
            rec["upS"] = float(rec.get("upS") or 0) + gap
        if in_hours and float(rec.get("upS") or 0) >= after_s:
            return "up"
    return ""


def told(rec: dict, kind: str, posted: bool = True) -> None:
    """The ``kind`` card :func:`step` asked for was posted. A "works again"
    that could not be posted is let go all the same (nothing more is owed);
    a down card that could not be posted is simply due again next time."""
    if not posted and kind != "up":
        return
    if posted:
        rec["cardAt"] = float(rec.get("clock") or 0)
    if kind == "up":
        rec.update(owesUp=False, toldAt=None, since=None, awakeS=0.0, upS=0.0)
    elif kind in ("down", "again"):
        rec["toldAt"] = float(rec.get("awakeS") or 0)


def down_minutes(rec: dict) -> int:
    return max(1, round(float(rec.get("awakeS") or 0) / 60))


def is_card(m: dict) -> bool:
    return isinstance(m, dict) and isinstance(m.get("healthCard"), dict)


def tell(d, rec: dict, room_id: str, sender: str, subject: str, kind: str, text: str,
         question: str, now: float, detail: str = SEEN_DETAIL) -> dict | None:
    """Post the person's card for ``kind`` (down | again | up) in ``room_id``,
    closing the subject's earlier card if the person left it open. ``d``: the
    dashboard module (its chatroom, asks and points). ``detail``: the line
    under Seen. Returns the card's message, or None when the room is gone."""
    close(d, rec, now, "over" if kind == "up" else "replaced")
    asks = d.asks.validated([{"question": question, "options": [
        {"label": SEEN, "detail": detail}]}])
    msg = d.chatroom.post_hub_card(room_id, sender, text, asks,
                                   {"healthCard": {"subject": subject, "kind": kind}})
    if not msg:
        return None
    rec["card"] = {"room": room_id, "mid": msg.get("id"), "n": int(asks[0].get("n") or 0),
                   "question": question}
    return msg


def close(d, rec: dict, now: float, why: str = "over") -> None:
    """Close the subject's open card, if the person has not answered it.
    ``why`` is kept with it and shown on the card: ``over`` (the problem is
    over) or ``replaced`` (a newer card says the latest)."""
    card = rec.pop("card", None)
    if not isinstance(card, dict) or not card.get("mid"):
        return
    try:
        d.points.close_ask(card["room"], card["mid"], int(card.get("n") or 0), str(card.get("question") or ""), now,
                           hub_why=why)
    except Exception as e:  # noqa: BLE001 — a card left open is no failure of the check
        print(f"[health] the earlier card {card.get('mid')} was not closed: {e!r}", flush=True)

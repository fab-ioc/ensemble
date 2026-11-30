"""An agent kind switched off for the whole hub (#445, GitHub issue 78).

Settings › Coding agents has a *Use in this hub* switch on each installed
agent, on by default. Its value is the list of kinds switched off, in
settings.json as ``agentsOff`` (``[]``, ``["codex"]`` or ``["claude"]``).

**Off means never started by the hub.** Every place the hub picks a kind
(a new task's line-up, a seat's ``alt``, each review start, an owner
handover, a PO rotation or switch, a fresh PO, a helper run) asks
:func:`usable`, which is "installed and on": an off kind is treated as a kind
that is not installed, so the existing fall-backs move its seats to the other
kind with that kind's default model. A seat whose agent is running now is not
cut off: it moves at its next start.

**Off means out of sight.** ``usage.refresh`` reads no usage of an off kind
(no CLI is started for it) and the snapshot leaves it out, so the top bar,
the tray, the PO brief and the allocation reasons do not show it.

**The last kind on cannot be switched off**: :func:`refusal` says why, and a
settings file that names both (written by hand) counts as naming neither.

Bound to the dashboard module like ``experimental``: nothing here reads
``_d`` at import time.
"""
from __future__ import annotations

import copy

KINDS = ("claude", "codex")
SETTING = "agentsOff"
# When agentsOff last changed: a seat's "moved" line is said once per switch-off.
CHANGED_AT = "agentsOffAt"
# On a seat: a move notice whose post failed, said at the seat's next start.
PENDING = "offNoticePending"
NAMES = {"claude": "Claude Code", "codex": "Codex"}
SHORT = {"claude": "Claude", "codex": "Codex"}

_d = None   # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


def clean(value) -> list[str]:
    """A saved ``agentsOff`` as a list of known kinds, in ``KINDS`` order; one
    that names every kind names none (the hub needs one)."""
    names = value if isinstance(value, (list, tuple)) else []
    out = [k for k in KINDS if k in names]
    return [] if len(out) == len(KINDS) else out


def off_kinds(settings: dict | None = None) -> list[str]:
    """The kinds switched off in Settings › Coding agents."""
    try:
        settings = settings if settings is not None else _d.load_settings()
    except Exception:                                        # noqa: BLE001
        return []
    return clean((settings or {}).get(SETTING))


def is_on(kind: str, settings: dict | None = None) -> bool:
    """Whether Settings lets the hub use ``kind`` (an unknown kind: yes, so
    callers keep their own handling of it)."""
    return kind not in off_kinds(settings)


def installed(kind: str) -> bool:
    """Whether the kind's CLI is on this machine (the dashboard's cached look-up)."""
    try:
        return bool(_d._agent_installed(kind))
    except Exception:                                        # noqa: BLE001
        return False


def usable(kind: str, settings: dict | None = None, installed_fn=None) -> bool:
    """Installed and on: the one question every allocation asks."""
    return is_on(kind, settings) and bool((installed_fn or installed)(kind))


def gate(installed_fn=None, settings: dict | None = None):
    """``installed_fn`` (a ``kind -> bool``) narrowed to the kinds that are on:
    what an allocation passes as its ``installed`` callable."""
    off = off_kinds(settings)
    base = installed_fn or installed
    return lambda kind: kind not in off and bool(base(kind))


def other(kind: str) -> str:
    return {"claude": "codex", "codex": "claude"}.get(kind, "")


def unavailable_phrase(kind: str, settings: dict | None = None) -> str:
    """Why ``kind`` cannot take a seat, in words: "is off in Settings" or "is
    not installed on this machine"."""
    return "is off in Settings" if not is_on(kind, settings) else "is not installed on this machine"


def refusal(new_off, installed_fn=None) -> str:
    """Why ``new_off`` cannot be saved, or "": it would leave no installed kind on."""
    if not isinstance(new_off, (list, tuple)) or any(k not in KINDS for k in new_off):
        return "Not a list of coding agents."
    base = installed_fn or installed
    on = [k for k in KINDS if k not in new_off]
    if any(base(k) for k in on):
        return ""
    left = next((k for k in KINDS if base(k)), "")
    if left and not base(other(left)):
        return f"{NAMES[left]} is the only agent installed, so it stays on."
    if left:
        return (f"{NAMES[left]} is the only agent on, so it stays on. "
                f"Switch {SHORT[other(left)]} on first to switch it off.")
    return "No coding agent is installed, so none can be switched off."


def seat_notice(from_kind: str, to_kind: str) -> str:
    """The one line a task's chat gets when a seat that names an off kind runs
    on the other one."""
    return (f"{SHORT.get(from_kind, from_kind)} is off in Settings, so this seat runs on "
            f"{SHORT.get(to_kind, to_kind)} with its default model.")


def only_on(settings: dict | None = None) -> str:
    """The one kind left on when the other is switched off, else ""."""
    off = off_kinds(settings)
    left = [k for k in KINDS if k not in off]
    return left[0] if off and len(left) == 1 else ""


def note_moved(room_id: str, identity: str, from_kind: str, to_kind: str,
               held: dict | None = None, held_part: dict | None = None) -> bool:
    """Post :func:`seat_notice` in the task's chat when a seat that names an
    off kind starts on the other one, once per seat and per switch-off (the
    participant keeps ``offNoticed``, set only once the line is posted).
    ``held``: the caller's copy of the room, which it writes back whole later:
    the line and the mark are put in it too, so that write keeps them (a room
    write refuses to lose a message); ``held_part`` likewise for a seat copy
    outside it. Returns whether it was posted."""
    if is_on(from_kind) or from_kind == to_kind or not from_kind or not to_kind:
        return False
    try:
        since = (_d.load_settings() or {}).get(CHANGED_AT) or 0
        mark = f"{from_kind}@{since}"
        room = _d.chatroom.get_room(room_id, public=False)
        part = _d.chatroom.participant(room or {}, identity)
        if part is None:
            return False
        if part.get("offNoticed") == mark or _said(room, identity, from_kind, since):
            # Said already (or posted while its mark was not saved): no second line.
            if part.get("offNoticed") != mark or PENDING in part:
                _d.chatroom.patch_participant(room_id, identity, {"offNoticed": mark},
                                              drop=(PENDING,))
            for seat in _held_seats(held, held_part, identity):
                seat["offNoticed"] = mark
                seat.pop(PENDING, None)
            return False
        msg = _d.chatroom.post_notice(room_id, _d.rotation.SENDER,
                                      f"**{identity}:** {seat_notice(from_kind, to_kind)}",
                                      {"noticeKind": "agentOff", "identity": identity,
                                       "fromAgent": from_kind, "agent": to_kind})
        if not msg:
            raise RuntimeError("the chat did not take the line")
    except Exception as e:                                   # noqa: BLE001
        print(f"[agents-off] {room_id}/{identity}: notice not posted: {str(e)[:200]}",
              flush=True)
        # Kept on the seat, so the next start says it (the seat already names
        # the kind left, so nothing else would bring the line back).
        pending = {"from": from_kind, "to": to_kind}
        try:
            _d.chatroom.patch_participant(room_id, identity, {PENDING: pending})
        except Exception as e2:                              # noqa: BLE001
            print(f"[agents-off] {room_id}/{identity}: notice not kept for later: "
                  f"{str(e2)[:200]}", flush=True)
        for seat in _held_seats(held, held_part, identity):
            seat[PENDING] = dict(pending)
        return False
    # Posted: the held copies get the line and the mark first, so the caller's
    # whole-room write keeps both even when the mark's own write fails (review 3).
    if held is not None:
        held.setdefault("messages", []).append(msg)
    for seat in _held_seats(held, held_part, identity):
        seat["offNoticed"] = mark
        seat.pop(PENDING, None)
    try:
        _d.chatroom.patch_participant(room_id, identity, {"offNoticed": mark},
                                      drop=(PENDING,))
    except Exception as e:                                   # noqa: BLE001
        print(f"[agents-off] {room_id}/{identity}: notice posted, mark not saved: "
              f"{str(e)[:200]}", flush=True)
    return True


def _said(room: dict, identity: str, from_kind: str, since) -> bool:
    """Whether the room already holds this seat's line for this switch-off."""
    try:
        since = float(since or 0)
    except (TypeError, ValueError):
        since = 0.0
    for m in reversed((room or {}).get("messages") or []):
        if (m.get("noticeKind") == "agentOff" and m.get("identity") == identity
                and m.get("fromAgent") == from_kind):
            try:
                return float(m.get("ts") or 0) >= since
            except (TypeError, ValueError):
                return False
    return False


def _held_seats(held: dict | None, held_part: dict | None, identity: str) -> list:
    seats = []
    if held is not None:
        seat = _d.chatroom.participant(held, identity)
        if seat is not None:
            seats.append(seat)
    if held_part is not None and all(held_part is not s for s in seats):
        seats.append(held_part)
    return seats


def retry_pending(room_id: str, part: dict, held: dict | None = None) -> bool:
    """At a seat's next start: the move notice whose post failed (``offNotice
    Pending`` on the seat), posted now while its kind is still off; dropped
    when that kind is on again. Returns whether it was posted."""
    pending = part.get(PENDING)
    if not isinstance(pending, dict):
        return False
    identity = part.get("identity", "")
    if is_on(pending.get("from", "")):
        try:
            _d.chatroom.patch_participant(room_id, identity, {}, drop=(PENDING,))
        except Exception:                                    # noqa: BLE001
            pass
        for seat in _held_seats(held, part, identity):
            seat.pop(PENDING, None)
        return False
    return note_moved(room_id, identity, pending.get("from", ""), pending.get("to", ""),
                      held=held, held_part=part)


def decorate(check: dict) -> dict:
    """``app_setup.agents_check()`` with each agent's switch (#445): ``on``,
    and ``lockedWhy`` when it is the last installed kind on and so cannot be
    switched off; ``off`` lists the kinds switched off."""
    out = copy.deepcopy(check)
    off = off_kinds()
    inst = {a.get("key"): bool(a.get("installed")) for a in out.get("agents") or []}
    for a in out.get("agents") or []:
        k = a.get("key")
        a["on"] = k not in off
        if a["on"] and inst.get(k) and k in KINDS:
            why = refusal([x for x in KINDS if x in off or x == k],
                          installed_fn=lambda x: inst.get(x, False))
            if why:
                a["lockedWhy"] = why
    out["off"] = off
    return out

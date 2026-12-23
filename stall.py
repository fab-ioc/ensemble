"""A task that stopped without saying so: its owner is idle, nothing is open.

Task → PO → CEO (ED-138). A task in a project with a PO reports to the PO; an
ask of its is the PO's to answer, and never the CEO's (attention.py). What is
left is the task that simply stopped: its owner idle, no ask open (to the PO
or anyone), no review running, nothing handed to a teammate — OP-140
(2026-09-30) said "starting phase (b)" and then sat idle for hours.

Such a task is **stalled**. The hub

1. types its owner one line, ``[stalled] Carry on …``, once the owner has been
   idle ``GRACE_S``;
2. if the owner is still idle ``GRACE_S`` after that with nothing open, tells
   the PO once: a line in the PO's room, and one line typed into the PO —
   at once if it is idle, else on a later look once it is (``wokeAt``), for
   as long as the owner stays stalled.

Once per **episode**: an episode is what happened since the last thing that
could have set the owner going — a teammate's or a person's message, a report
of its own, a spec amendment, an answer typed into it, a rotation. Anything
new starts a new episode; nothing new, nothing is said again. The records are
kept in ``DASHBOARD_DIR/stalls.json``, so a hub restart does not repeat them.

An owner whose turn ended with a command of its own still running ("done
3:45 PM · 1 shell still running", ``attention.own_work``) is **waiting on its
own work**, not stalled: Claude wakes it when the command ends (ED-212). No
nudge, no line to the PO, until its screen has been still for
``attention.OWN_WORK_CAP_S`` (2 h); then the command is the reason it stalled.

Tasks with no PO are the attention detector's (the CEO's bell), as before.

Two more ways a task stops without saying so (ED-159):

* **A model at its limit.** An agent's turn ended on the CLI's own line
  "You've reached your Fable limit" (``model_limit``). The limit is
  remembered so no seat is given that model, a reviewer that hit it in the
  middle of a review has its review ended as failed, and the PO is told once
  per limit (a line in its room, and typed when it is idle). Attention shows
  the task blocked.
* **A silent owner.** A running task whose owner has produced nothing for
  ``SILENT_S``: no transcript growth, no hook event, no screen change, no
  commit (:func:`last_sign`), and nothing excuses it (:func:`silence_excuse`).
  Attention shows it stalled; the PO is told once per silent episode, unless
  the idle nudge above already told it.
"""
from __future__ import annotations

import copies
import bounded
import json
import time
from pathlib import Path
import changes
import durable

_d = None  # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


TICK_S = 60                 # how often the tasks are looked at
GRACE_S = 600               # idle this long before a nudge, and again before the PO hears
_NUDGE_ECHO_S = 10          # a screen change this soon after a nudge is the nudge's own echo
SENDER = "ensemble"         # who the line in the PO's room is from
PREFIX = "[stalled] "       # how the typed line starts (HUB_INPUT_KINDS)
NUDGE = (PREFIX + "You are idle and nothing of yours is open. Carry on from "
         "TASK-HANDOVER.md; if you are blocked or need a decision, report it with "
         "ensemble_report; if you are finished, report completed.")
# The same at the cap on waiting for a command of its own (ED-212).
NUDGE_COMMAND = (PREFIX + "Your background command has run for 2 h and your screen has not "
                 "changed since. Check it and stop it if it hangs, then carry on from "
                 "TASK-HANDOVER.md; if you are blocked, report it with ensemble_report.")
_OWN_SUBMIT_S = 60          # a submit this close after the nudge is the nudge itself
_QUIET = ("inreview", "done")

_LOCK = copies.Lock("stall")
_LAST = 0.0

# An owner that has produced nothing for this long is silent (ED-159 point 4).
SILENT_S = 30 * 60


def _log(msg: str) -> None:
    try:
        print(f"[{time.strftime('%H:%M:%S')}] stall: {msg}", flush=True)
    except (OSError, ValueError):
        pass


def _state_file() -> Path:
    return _d.DASHBOARD_DIR / "stalls.json"


def _load() -> dict:
    try:
        d = json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _save(state: dict) -> None:
    f = _state_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        durable.write_tmp(tmp, json.dumps(state, indent=2, ensure_ascii=False))
        tmp.replace(f)
        changes.note_new("inbox", f, state)
    except OSError as e:
        _log(f"cannot save: {e}")


# ---------------------------------------------------------------------------
# Is it stalled
# ---------------------------------------------------------------------------

def episode(room: dict, owner: str, last_submit: float, nudged_at: float) -> float:
    """When the owner was last given something to go on: the newest message in
    the room not its own, its newest report, a spec amendment, an answer
    typed into it, its rotation, a line submitted to its terminal (not the
    nudge)."""
    ts = [0.0]
    for m in room.get("messages") or []:
        if m.get("from") != owner and not _d.chatroom.is_command_record(m):
            ts.append(float(m.get("ts") or 0))
    ts.append(float((room.get("lastReport") or {}).get("ts") or 0))
    ts.append(float(room.get("specAt") or 0))
    part = _d.chatroom.participant(room, owner) or {}
    for k in ("answeredAt", "rotatedAt", "resumedAt"):
        try:
            ts.append(float(part.get(k) or 0))
        except (TypeError, ValueError):
            pass
    if last_submit and not (nudged_at and 0 <= last_submit - nudged_at < _OWN_SUBMIT_S):
        ts.append(float(last_submit))
    return max(ts)


def why_not(room: dict, owner: str) -> str:
    """"" when the room, by what it holds, could be stalled; else why not.
    The terminals are looked at by the caller."""
    if not room.get("launched", True):
        return "a draft"
    if room.get("status") == "paused":
        return "paused"
    if _d.workflow_of(room) in _QUIET:
        return "in review or done"
    if room.get("waitMark"):
        return "a marked wait"          # idle.py wakes the PO when it ends
    if not _d.room_po_id(room):
        return "no PO"                  # the CEO's bell (attention.py) has it
    if _d.attention.open_ask(room) is not None:
        return "something of it is open"
    last = _last_message(room)
    if last.get("from") == owner and last.get("rang"):
        return "handed to a teammate"
    return ""


def own_work(sess) -> int:
    """How many commands of its own the agent's screen says still run."""
    try:
        return int(_d.attention._analyse_live(sess)[1].get("ownWork") or 0)
    except Exception:
        return 0


def _wrote_since(tpath, ts: float) -> bool:
    """Whether the agent's transcript was written after ``ts``: the agent
    took a turn, so a screen change then was its own."""
    try:
        return bool(tpath) and Path(tpath).stat().st_mtime > ts
    except OSError:
        return False


def _busy(part: dict) -> bool:
    rot = _d.rotation
    if rot._pty(part) is None:
        return False
    tpath, reader = rot._transcript_of(part)
    return not rot._idle(part, reader(tpath))


def _look(rid: str, state: dict, now: float) -> str:
    """One room: "" when nothing was done, else what was."""
    rot, cr = _d.rotation, _d.chatroom
    with rot.GATE:
        room = cr.get_room(rid, public=False)
        if not room or not _d._room_is_live(room):
            return ""
        owners = cr.owners(room)
        owner = owners[0] if owners else ""
        part = cr.participant(room, owner) if owner else None
        if not part:
            return ""
        if why_not(room, owner):
            return ""
        if rot.is_rotating(rid, owner) or rot.awaiting_handover(rid, owner):
            return ""
        if limit_hit(part):
            return ""                   # at a model limit: _look_limit tells the PO
        sess = rot._pty(part)
        if sess is None:
            return ""
        if _d.provider_retry.status(part, rid, now):
            return ""                   # provider refusal has its own backoff
        # A teammate still at work (a review running) is not a stall.
        if any(_busy(p) for p in cr.agent_participants(room) if p.get("identity") != owner):
            return ""
        tpath, reader = rot._transcript_of(part)
        if not rot._idle(part, reader(tpath)) or rot._submitted_lately(sess):
            return ""
        try:
            idle = float(sess.info().get("idleSeconds") or 0)
            last_submit = float(sess.last_submit() or 0)
        except Exception:
            return ""
        if idle < GRACE_S:
            return ""
        # Waiting on a command of its own (ED-212): Claude wakes it when the
        # command ends, so a nudge is noise, until the screen has been still
        # for OWN_WORK_CAP_S. Then the command is why it stalled.
        own = own_work(sess)
        rec = state.get(rid) or {}
        ep = episode(room, owner, last_submit, float(rec.get("nudgedAt") or 0))
        if rec.get("episode") == ep and rec.get("command") and rec.get("nudgedAt"):
            # Nudged at the cap (reviews 1, 2, 4). The nudge's own echo resets
            # the screen's idle clock: the episode carries on to the PO line,
            # as it does when the agent only answers the nudge (its transcript
            # moved). A command that ended, or output after the echo that is
            # not the agent's, closes it: the cap starts again.
            echo_end = float(rec["nudgedAt"]) + _NUDGE_ECHO_S
            if not own or (now - idle > echo_end and not _wrote_since(tpath, echo_end)):
                state[rid] = {k: rec[k] for k in ("silent", "lastToldAt", "permission") if rec.get(k)}
                return ""
        elif own and idle < _d.attention.OWN_WORK_CAP_S:
            return ""
        if rec.get("episode") != ep:
            # The silent look's record, and when the PO last heard of it,
            # outlive an episode: they are about a different clock.
            rec = {"episode": ep, **{k: rec[k] for k in ("silent", "lastToldAt", "permission") if rec.get(k)}}
        rec["current"] = True           # stopped right now (record())
        state[rid] = rec
    if not rec.get("nudgedAt"):
        if not _d._type_input(sess, NUDGE_COMMAND if own else NUDGE):
            return ""
        rec.update(nudgedAt=now, owner=owner, idleSince=now - idle)
        if own:
            rec["command"] = own
        state[rid] = rec
        return "nudged"
    if now - float(rec["nudgedAt"]) < GRACE_S or rec.get("wokeAt"):
        return ""
    if not rec.get("toldAt"):
        # The line in the PO's room, once; the wake below until it lands.
        if not _post_po(room, rec, now):
            return ""
        rec["toldAt"] = rec["lastToldAt"] = now
        state[rid] = rec
        did = "PO told"
    else:
        did = ""
    # A busy, rotating or stopped PO is typed the line when it is next
    # idle (review 2): the record keeps it pending, across a restart too.
    if _wake_po(room, rec, now):
        rec["wokeAt"] = now
        state[rid] = rec
        return (did + ", woken") if did else "PO woken"
    return (did + " (in its chat; typed when it is idle)") if did else ""


def _words(room: dict, rec: dict, now: float) -> tuple[str, str, str]:
    """(label, idle since, nudged at) as the PO is told them."""
    since = time.strftime("%H:%M", time.localtime(float(rec.get("idleSince") or now)))
    nudged = time.strftime("%H:%M", time.localtime(float(rec.get("nudgedAt") or now)))
    return _d.task_word(room), since, nudged


def _cap_words() -> str:
    """The cap on waiting for its own command, as the PO is told it: "2 h"."""
    cap = _d.attention.OWN_WORK_CAP_S
    return f"{cap / 3600:g} h" if cap >= 3600 else f"{cap // 60:.0f} min"


def _bold_name(room: dict) -> str:
    """A task in a bold head line: #18, else its title (plain: italics inside
    bold read badly), else "a task" (P166: never its room id)."""
    return _d.task_label(room) or room.get("title") or "a task"


def _after_bold(room: dict) -> str:
    """What follows the bold head: " — its title" when the head is its number."""
    return f" — {room['title']}" if _d.task_label(room) and room.get("title") else ""


def _post_po(room: dict, rec: dict, now: float) -> bool:
    """The line in the PO's room. False when there is no PO room."""
    cr = _d.chatroom
    po = _d.room_po_id(room)
    po_room = cr.get_room(po, public=False) if po else None
    if not po_room:
        return False
    ident = cr.po_identity(po_room)
    _, since, nudged = _words(room, rec, now)
    why = (f"Background command running for {_cap_words()}: its owner's turn ended "
           f"waiting on a command of its own, and its screen has not changed since. "
           if rec.get("command") else
           "Its owner is idle with nothing open: no question, block or report "
           "waiting, no review running. ")
    body =(f"**{_bold_name(room)} stalled since {since}**{_after_bold(room)}\n\n"
            f"{why}The hub nudged it at {nudged} and it did "
            f"not carry on. Look at it (`ensemble_get_task {_d.task_arg(room)}`) and steer it, "
            f"or stop it.")
    return bool(cr.post_report(po, SENDER, ident, body,
                               {"reportKind": "digest", "stalledTask": room.get("id", "")}, wake=False))


def _wake_po(room: dict, rec: dict, now: float) -> bool:
    """Type the PO one line about it, if the PO is running and idle."""
    rot, cr = _d.rotation, _d.chatroom
    po = _d.room_po_id(room)
    po_room = cr.get_room(po, public=False) if po else None
    if not po_room:
        return False
    ident = cr.po_identity(po_room)
    label, since, nudged = _words(room, rec, now)
    with rot.GATE:
        part = cr.participant(po_room, ident) if ident else None
        sess = rot._pty(part) if part else None
        if sess is None or rot.is_rotating(po, ident) or rot.awaiting_handover(po, ident):
            return False
        tpath, reader = rot._transcript_of(part)
        if not rot._idle(part, reader(tpath)) or rot._submitted_lately(sess):
            return False
        proj = next((p.get("name", "") for p in _d.load_projects()
                     if (p.get("poRoomId") or "") == po), "")
        why = (f"background command running for {_cap_words()}; its owner"
               if rec.get("command") else "its owner is idle with nothing open and")
        wake = (f"[digest] {proj or 'Your project'}: {label} stalled since {since} — {why} "
                f"did not carry on after the hub's "
                f"nudge at {nudged}. Details with ensemble_get_task {_d.task_arg(room)}.")
    return _d._type_input(sess, wake)


# ---------------------------------------------------------------------------
# A silent owner (ED-159)
# ---------------------------------------------------------------------------

_COMMIT_CACHE: dict[str, tuple[float, float]] = bounded.BoundedDict(  #
    4000, name="stall.commits", max_age_s=600)   # cwd -> (read at, commit time)


def commit_at(cwd: str, now: float | None = None) -> float:
    """When the checkout at ``cwd`` last moved its HEAD (a commit, a merge, a
    checkout): the mtime of its ``logs/HEAD``, read through a worktree's
    ``.git`` file. 0 when there is none. Cached for a minute."""
    if not cwd:
        return 0.0
    now = time.time() if now is None else now
    hit = _COMMIT_CACHE.get(cwd)
    if hit and now - hit[0] < 60:
        return hit[1]
    at = 0.0
    try:
        git = Path(cwd) / ".git"
        if git.is_file():
            line = git.read_text(encoding="utf-8").strip()
            if line.startswith("gitdir:"):
                git = Path(line[7:].strip())
                if not git.is_absolute():
                    git = Path(cwd) / git
        at = (git / "logs" / "HEAD").stat().st_mtime
    except (OSError, ValueError):
        at = 0.0
    _COMMIT_CACHE[cwd] = (now, at)
    return at


def _file_mtime(path) -> float:
    try:
        return Path(path).stat().st_mtime if path else 0.0
    except OSError:
        return 0.0


def last_sign(room: dict, part: dict, ev: dict) -> float:
    """The last time the owner did anything, or was given something to go on:
    its transcript growing, a hook event, its screen printing, a commit in its
    checkout, a resume, rotation, answer or spec amendment. 0 when nothing is
    known. A line the hub typed into it is not its own doing."""
    ts = [0.0]
    try:
        ts.append(_file_mtime(_d.rotation._transcript_of(part)[0]))
    except Exception:
        pass
    ts.append(float((ev.get("hook") or {}).get("lastEventAt") or 0))
    ts.append(float(ev.get("lastOutput") or 0))
    ts.append(commit_at(room.get("cwd", "")))
    for k in ("resumedAt", "rotatedAt", "answeredAt"):
        try:
            ts.append(float(part.get(k) or 0))
        except (TypeError, ValueError):
            pass
    last = _last_message(room)
    try:
        ts.append(float(room.get("specAt") or 0))
        ts.append(float(last.get("ts") or 0))     # its own, or one to it
    except (TypeError, ValueError):
        pass
    return max(ts)


def _last_message(room: dict) -> dict:
    """The room's last message as attention's summary has it: a slash
    command the person ran and what it printed (#253), or an owner's "new
    session" notice, is neither an ask nor an answer, nor is a progress line."""
    if "lastMessage" in room:
        return room.get("lastMessage") or {}
    return next((m for m in reversed(room.get("messages") or [])
                 if not (m.get("noticeKind") == "rotation"
                         and (m.get("rotation") or {}).get("startedAt"))
                 and not _d.chatroom.is_command_record(m)
                 and not _d.chatroom.is_progress(m)), {})


def _open_ask(room: dict):
    if "openToHuman" in room:
        return room.get("openToHuman")
    return _d.attention.open_ask(room)


def wait_open(room: dict, now: float | None = None) -> bool:
    """Whether the owner marked a wait (``ensemble_mark_wait``, any kind) that
    has not ended: there, before its ``until`` when it has one. A quiet owner
    then waits on purpose, and is not silent; idle.py ends the mark and wakes
    the PO once."""
    mark = room.get("waitMark")
    if not mark:
        return False
    try:
        until = float(mark.get("until") or 0)
    except (TypeError, ValueError, AttributeError):
        return True
    return not until or until > (time.time() if now is None else now)


def silence_excuse(room: dict, part: dict, ev: dict, now: float | None = None) -> str:
    """"" when a quiet owner may be silent; else what excuses the quiet: a
    background run of its own, a reviewer at work, an ask waiting on the PO or
    the CEO (a completed report too), a hand-off to a teammate, a task in
    review, done, paused or stopped. ``room`` is a room record or attention's
    summary of one."""
    if not room.get("launched", True):
        return "a draft"
    if wait_open(room, now):
        return "a marked wait"          # idle.py wakes the PO when it ends
    if room.get("status") in ("paused", "waiting_human"):
        return "paused" if room.get("status") == "paused" else "waiting on the CEO"
    if (room.get("workflow") or "") in _QUIET:
        return "in review or done"
    ident = part.get("identity", "")
    if ident not in (room.get("owners") or []):
        return "not the owner"
    if not ev.get("alive"):
        return "not running"
    if ev.get("claudeStatus") == "shell" or (ev.get("scan") or {}).get("ownWork"):
        # A command of its own still runs (ED-212); past the cap ``_look``
        # reports it, with the command as the reason.
        return "a background run"
    if _open_ask(room):
        return "an ask is open"
    last = _last_message(room)
    if last.get("from") == ident and last.get("rang"):
        return "handed to a teammate"
    for p in room.get("participants") or []:
        if p.get("identity") == ident or p.get("kind") != "agent":
            continue
        rev = p.get("review") or {}
        if rev.get("startedAt") and not rev.get("endedAt"):
            return "a review is running"
    return ""


def silent_for(room: dict, part: dict, ev: dict, now: float) -> float:
    """How long the owner has been silent; 0 when it is not (excused, or
    nothing is known)."""
    if silence_excuse(room, part, ev, now):
        return 0.0
    sign = last_sign(room, part, ev)
    return max(0.0, now - sign) if sign else 0.0


def _look_silent(rid: str, state: dict, now: float, statuses: dict) -> str:
    """Tell the PO once per silent episode (the attention item shows it).
    Select under the gate, then type without holding it."""
    with _d.rotation.GATE:
        result = _look_silent_gated(rid, state, now, statuses)
    if isinstance(result, str):
        return result
    did, room, wake, srec = result
    if _type_po(room, wake):
        srec["wokeAt"] = now
        return (did + ", woken") if did else "PO woken (silent)"
    return did


def silent_owner_owes(room: dict, identity: str) -> bool:
    """Whether a silent owner counts at all: it owes something
    (``attention._owed_since``). A solo task nobody has written to, or an
    owner that spoke last, does not. The one rule for the attention item and
    the PO's line. ``room`` is a room record or attention's summary of one."""
    view = room if "lastMessage" in room else {**room, "lastMessage": _last_message(room)}
    return bool(_d.attention._owed_since(view, identity)[0])


def _look_silent_gated(rid: str, state: dict, now: float, statuses: dict):
    cr, rot = _d.chatroom, _d.rotation
    room = cr.get_room(rid, public=False)
    if not room or not _d._room_is_live(room) or not _d.room_po_id(room):
        return ""
    owners = cr.owners(room)
    part = cr.participant(room, owners[0]) if owners else None
    if not part:
        return ""
    if rot.is_rotating(rid, owners[0]) or rot.awaiting_handover(rid, owners[0]):
        return ""
    if limit_hit(part):
        return ""                       # at a model limit: _look_limit tells the PO
    if _d.provider_retry.status(part, rid, now):
        return ""                       # provider refusal is retried, never silent
    view = {**room, "owners": owners, "workflow": _d.workflow_of(room)}
    quiet = silent_for(view, part, _d.attention._evidence(part, statuses), now) \
        if silent_owner_owes(view, owners[0]) else 0.0
    rec = state.get(rid)
    if quiet < SILENT_S:
        if rec and (rec.get("silent") or {}).get("current"):
            rec["silent"]["current"] = False
        return ""
    rec = rec or {}
    since = round(now - quiet, 3)
    srec = rec.get("silent") or {}
    if srec.get("since") != since:
        srec = {"since": since}
    srec["current"] = True
    rec["silent"] = srec
    state[rid] = rec
    if srec.get("wokeAt"):
        return ""
    if max(float(rec.get("toldAt") or 0), float(rec.get("lastToldAt") or 0)) >= since:
        return ""                       # the idle nudge already told the PO
    label = _d.task_word(room)
    at = time.strftime("%H:%M", time.localtime(since))
    did = ""
    if not srec.get("toldAt"):
        po = _d.room_po_id(room)
        po_room = cr.get_room(po, public=False) if po else None
        if not po_room:
            return ""
        body = (f"**{_bold_name(room)} silent since {at}**{_after_bold(room)}\n\n"
                f"Its owner has produced nothing for {int(quiet // 60)} min: no transcript "
                f"growth, no hook event, no screen change, no commit, and nothing excuses "
                f"it (no background run, review or open ask). Look at it "
                f"(`ensemble_get_task {_d.task_arg(room)}`) and steer it, or stop it.")
        if not cr.post_report(po, SENDER, cr.po_identity(po_room), body,
                              {"reportKind": "digest", "silentTask": rid}, wake=False):
            return ""
        srec["toldAt"] = now
        did = "PO told (silent)"
    wake = (f"[digest] {label} silent since {at}: its owner has produced nothing for "
            f"{int(quiet // 60)} min with nothing open. Details with ensemble_get_task {_d.task_arg(room)}.")
    return did, room, wake, srec


# ---------------------------------------------------------------------------
# A model at its limit (ED-159)
# ---------------------------------------------------------------------------

def _type_po(room: dict, line: str) -> bool:
    """Type the task's PO one line, if the PO is running and idle."""
    return type_po_room(_d.room_po_id(room), line)


def type_po_room(po: str, line: str) -> bool:
    """Type the PO of the room ``po`` one line, if it is running and idle."""
    rot, cr = _d.rotation, _d.chatroom
    po_room = cr.get_room(po, public=False) if po else None
    if not po_room:
        return False
    ident = cr.po_identity(po_room)
    with rot.GATE:
        part = cr.participant(po_room, ident) if ident else None
        sess = rot._pty(part) if part else None
        if sess is None or rot.is_rotating(po, ident) or rot.awaiting_handover(po, ident):
            return False
        tpath, reader = rot._transcript_of(part)
        if (not rot._idle(part, reader(tpath)) or rot._submitted_lately(sess)
                or _d.provider_retry._input_pending(sess)):
            return False
    return _d._type_input(sess, line)


def limit_hit(part: dict) -> dict | None:
    """The model limit an agent's conversation ended on, or None. Claude only."""
    if (part.get("agent") or "claude") != "claude":
        return None
    try:
        return _d.model_limit.from_transcript(_d.rotation._transcript_of(part)[0])
    except Exception:
        return None


def _seat_model(part: dict) -> str:
    """The model an agent ran on, for a line that names none."""
    try:
        return _d.model_limit.last_model(_d.rotation._transcript_of(part)[0]) or \
            (part.get("model") or "")
    except Exception:
        return part.get("model") or ""


def _look_limit(rid: str, now: float) -> str:
    """Each agent of a task whose turn ended on a model limit: the limit is
    remembered, a review it was doing ends as failed, and the PO hears of it
    once per limit (with no PO, the attention item is the CEO's bell)."""
    cr, ml = _d.chatroom, _d.model_limit
    room = cr.get_room(rid, public=False)
    if not room or not room.get("launched", True) or not _d._room_is_live(room):
        return ""
    done = []
    for part in cr.agent_participants(room):
        ident = part.get("identity", "")
        hit = limit_hit(part)
        if not hit:
            continue
        key = f"{rid}/{ident}"
        rec = ml.note(hit, room=rid, identity=ident, fallback_model=_seat_model(part)) or {}
        try:
            _d.learn_cli_default(part, _d.rotation._transcript_of(part)[0], hit)
        except Exception:
            pass
        old = ml.reported(key)
        if old.get("at") == hit["at"] and old.get("wokeAt"):
            continue
        if old.get("at") != hit["at"]:
            old = {"at": hit["at"]}
        model = rec.get("model") or hit.get("model") or ""
        words = _d.attention.model_limit_words(model, float(rec.get("until") or 0))
        rev = part.get("review") or {}
        failed = ""
        if rev.get("startedAt") and not rev.get("endedAt") and not old.get("reviewFailed"):
            try:
                _d.finish_review(rid, ident, "failed")
                old["reviewFailed"] = now
                failed = f" Its review {rev.get('n') or ''} ended as failed.".replace("  ", " ")
            except Exception as e:          # noqa: BLE001
                _log(f"{rid}: cannot end the review of {ident}: {str(e)[:120]}")
        label = _d.task_word(room)
        po = _d.room_po_id(room)
        until = float(rec.get("until") or hit.get("resetAt") or 0) or \
            float(hit["at"]) + ml.CLEAR_AFTER_S
        if _d.rotation._pty(part) is None or until <= now:
            # A stale hit: the agent is gone or the limit has cleared. Only a
            # review it ended is news; nobody is woken for it.
            if failed and po and not old.get("toldAt"):
                po_room = cr.get_room(po, public=False)
                at = time.strftime("%H:%M", time.localtime(float(hit["at"])))
                body = (f"**{_bold_name(room)} {ident} was stopped by a model limit "
                        f"({_d.model_limit.title(model) or 'model'}) at {at}**{_after_bold(room)}"
                        f"\n\n{failed.strip()}")
                if po_room and cr.post_report(po, SENDER, cr.po_identity(po_room), body,
                                              {"reportKind": "digest", "limitTask": rid}, wake=False):
                    old["toldAt"] = now
            ml.set_reported(key, {**old, "wokeAt": old.get("wokeAt") or now, "stale": True})
            if failed:
                done.append(f"{ident} was stopped by a model limit "
                            f"({_d.model_limit.title(model) or 'model'}).{failed}")
            continue
        if not po:
            ml.set_reported(key, {**old, "wokeAt": now})    # the CEO's bell shows it
            done.append(f"{ident} {words}{failed}")
            continue
        if not old.get("toldAt"):
            po_room = cr.get_room(po, public=False)
            if not po_room:
                continue
            at = time.strftime("%H:%M", time.localtime(float(hit["at"])))
            body = (f"**{_bold_name(room)} {ident} is {words}**{_after_bold(room)}\n\n"
                    f"Its turn ended at {at} on the CLI's own line: “{hit.get('line', '')}”."
                    f"{failed} The hub seats no Claude agent on this model until the limit "
                    f"clears; a seat that names it keeps it, with a warning. Switch the seat's "
                    f"model and resume it, or wait for the reset.")
            if not cr.post_report(po, SENDER, cr.po_identity(po_room), body,
                                  {"reportKind": "digest", "limitTask": rid}, wake=False):
                continue
            old["toldAt"] = now
            news = True
        else:
            news = bool(failed)
        wake = (f"[digest] {label} {ident} is {words}: its turn ended on "
                f"“{hit.get('line', '')[:120]}”. Details with ensemble_get_task {_d.task_arg(room)}.")
        if _type_po(room, wake):
            old["wokeAt"] = now
            news = True
        ml.set_reported(key, old)
        if news:
            done.append(f"{ident} {words}{failed}"
                        + (", PO woken" if old.get("wokeAt") else " (PO told; typed when idle)"))
    return "; ".join(done)


# ---------------------------------------------------------------------------
# Not the launch's permission mode, or Claude's safety check (ED-216)
# ---------------------------------------------------------------------------

def _look_permission(rid: str, state: dict, now: float, statuses: dict) -> str:
    """Each running Claude agent of a task with a PO whose session is not in
    the mode the hub launched it in, or whose tool call Claude's own safety
    check refused (``permission_mode.problem``): the PO hears of it once per
    problem — a line in its room, and typed when it is idle. Without a PO the
    attention item is the CEO's bell."""
    cr = _d.chatroom
    room = cr.get_room(rid, public=False)
    if not room or not room.get("launched", True) or not _d._room_is_live(room):
        return ""
    po = _d.room_po_id(room)
    if not po:
        return ""
    rec = state.get(rid) or {}
    told = rec.get("permission") if isinstance(rec.get("permission"), dict) else {}
    done = []
    for part in cr.agent_participants(room):
        ident = part.get("identity", "")
        if (part.get("agent") or "claude") != "claude" or _d.rotation._pty(part) is None:
            continue
        perm = _d.attention._evidence(part, statuses).get("permission")
        if not perm or _d.permission_mode.settled(perm, room, ident):
            continue                    # nothing, or its own report already says so
        old = told.get(ident) if isinstance(told.get(ident), dict) else {}
        if old.get("key") != perm["key"]:
            old = {"key": perm["key"]}
        if old.get("wokeAt"):
            continue
        if not old.get("toldAt"):
            po_room = cr.get_room(po, public=False)
            if not po_room:
                continue
            body = (f"**{_bold_name(room)} {ident}: Claude's permission check stopped it**"
                    f"{_after_bold(room)}\n\n{ident} {perm['why']} "
                    f"{_d.permission_mode.REMEDY.get(perm['cause'], '')} "
                    f"Details with `ensemble_get_task {_d.task_arg(room)}`.")
            if not cr.post_report(po, SENDER, cr.po_identity(po_room), body,
                                  {"reportKind": "digest", "permissionTask": rid}, wake=False):
                continue
            old["toldAt"] = now
            done.append(f"{ident}: PO told ({perm['cause']})")
        wake = (f"[digest] {_d.task_word(room)} {ident} {perm['why']} "
                f"Details with ensemble_get_task {_d.task_arg(room)}.")
        if _type_po(room, wake):
            old["wokeAt"] = now
            done.append(f"{ident}: PO woken ({perm['cause']})")
        told[ident] = old
    if told:
        rec["permission"] = told
        state[rid] = rec
    return "; ".join(done)


# ---------------------------------------------------------------------------
# Looking
# ---------------------------------------------------------------------------

def _look_provider(rid: str, now: float) -> str:
    """Retry refused turns for every seat, including a reviewer on mention."""
    rot, cr = _d.rotation, _d.chatroom
    with rot.GATE:
        room = cr.get_room(rid, public=False)
        if not room or not _d._room_is_live(room) or not room.get("launched", True):
            return ""
        if room.get("status") in ("paused", "waiting_human") or _d.workflow_of(room) == "done":
            return ""
        owners = set(cr.owners(room))
        in_review = _d.workflow_of(room) == "inreview"
        targets = []
        for part in cr.agent_participants(room):
            ident = part.get("identity") or ""
            if in_review and ident in owners:
                continue
            if rot.is_rotating(rid, ident) or rot.awaiting_handover(rid, ident) or limit_hit(part):
                continue
            sess = rot._pty(part)
            if sess:
                targets.append((part, sess))
    for part, sess in targets:
        _d.provider_retry.tick(room, part, sess, now)
    return ""


def look_at(rid: str, state: dict, now: float, statuses: dict) -> list[str] | None:
    """One task: what was done, None when it is not running."""
    if rid in state:
        state[rid]["current"] = False   # until this look finds it stopped again
    # Every look needs the task running. Asked once here, on the
    # indexed room, instead of five copies of every room ever made
    # (~0.6 s a minute over 732 rooms, #256).
    try:
        room = _d.chatroom.get_room(rid, public=False, copy_room=False, messages=False)
        if not room or not _d._room_is_live(room):
            return None
    except Exception as e:
        _log(f"{rid}: {str(e)[:200]}")
        return None
    dids = []
    for look in (lambda: _d.first_run.look(rid, now),
                 lambda: _look_provider(rid, now),
                 lambda: _look(rid, state, now), lambda: _look_limit(rid, now),
                 lambda: _look_silent(rid, state, now, statuses),
                 lambda: _look_permission(rid, state, now, statuses)):
        try:
            did = look()
        except Exception as e:      # one task must not stop the others
            _log(f"{rid}: {str(e)[:200]}")
            continue
        if did:
            dids.append(did)
    return dids


def tick(now: float | None = None, only: set | None = None) -> dict[str, str]:
    """Look at every task once. Returns {roomId: what was done}. ``only``: the
    rooms the scheduler helper named (scheduler.py), all others are as they were."""
    now = time.time() if now is None else now
    with _LOCK:
        state = _load()
        before = json.dumps(state, sort_keys=True)
        out = {}
        try:
            ids = [p.stem for p in _d.chatroom.ROOMS_DIR.glob("room-*.json")]
        except OSError as e:
            _log(f"rooms list failed: {str(e)[:200]}")
            return {}
        try:
            _d.provider_retry.prune_rooms(set(ids))
        except OSError as e:
            _log(f"provider retry prune failed: {str(e)[:200]}")
        look_ids = ids if only is None else [r for r in ids if r in only]
        try:
            statuses = _d.attention._claude_status_by_session() if look_ids else {}
        except Exception:
            statuses = {}
        for rid in look_ids:
            dids = look_at(rid, state, now, statuses)
            if dids:
                out[rid] = "; ".join(dids)
                _log(f"{rid}: {out[rid]}")
        try:
            _d.threads.retry_notices(now)   # #482: a placement notice the PO was too busy for
        except Exception as e:
            _log(f"thread notices: {str(e)[:200]}")
        for rid in [r for r in state if r not in ids]:
            state.pop(rid, None)
        if json.dumps(state, sort_keys=True) != before:
            _save(state)
        return out


def records() -> dict[str, dict]:
    """Per task the hub has nudged and that is still stopped: ``{episode,
    nudgedAt, toldAt, idleSince}``. One read of the file for a whole list."""
    return {rid: rec for rid, rec in _load().items()
            if rec.get("current") and rec.get("nudgedAt")}


def record(room_id: str) -> dict | None:
    """``records()`` for one task, or None."""
    return records().get(room_id)


def maybe_tick() -> None:
    """Called from the progress check's scheduler loop: once per ``TICK_S``,
    the first time a minute after the hub started."""
    global _LAST
    now = time.time()
    if not _LAST:
        _LAST = now
        return
    if now - _LAST >= TICK_S:
        _LAST = now
        tick(now)

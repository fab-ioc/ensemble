"""Burn rate, projected end of week and the brake on new work (#291).

The hub keeps a short history of each kind's 7-day reading (it survives a
restart) and works out points per hour and the percent projected at the
kind's reset. Seat choice reads the projection; the brake holds new work of
medium or lower priority while every usable kind is projected past its week.

The rate is the week's average so far, never a short burst (ED-478): a Claude
reading refreshes only when a Claude agent takes a turn, and a session idle
for days first writes the figure it last saw, so a rate over a few hours of
readings jumped to five or ten times the real one after each gap. Unknown is
never a guess: it never engages the brake, and it never releases it either;
the brake keeps the state of the last trusted reading until the week resets.
"""
import copies
import json
import math
import time

import durable

_d = None
_LOCK = copies.RLock("pacing", forget=lambda: _CACHE.update(path=None, data=None))
_CACHE = {"path": None, "data": None}

WINDOW_H = 24               # a whole day and night: the average is never over less
KEEP_H = 36
MIN_SAMPLES = 3             # a figure seen this often over MIN_SPAN_H is a week's figure
MIN_SPAN_H = 3
SAMPLE_EVERY_S = 900
FALL_POINTS = 1             # a reading rounded one point lower is not a fall
FALL_HOLD_S = 2 * 3600      # a lower reading is a new figure only once it has held this long
RESET_MOVE_S = 2 * 3600     # a reset at 0% drifts by minutes; more is a new week
WEEK_H = 7 * 24
RELEASE_POINTS = 5          # the brake lets go this far under the limit
DWELL_S = 6 * 3600          # and not sooner than this after it engaged
TELL_GAP_S = 3 * 3600       # a PO hears of the brake at most this often
TICK_EVERY_S = 60
USE_EVERY_S = 3600
HELD_FROM_PRIORITY = 3      # medium; high and highest always start
MODES = ("off", "tell", "hold")
MODE_DEFAULT = "hold"
_TICK = {"at": 0.0}


def bind(dashboard_module):
    global _d
    _d = dashboard_module


def projection_limit(margin=None):
    """Return the projection threshold for the current pace allowance."""
    if margin is None:
        try:
            margin = _d.pace_settings().get("margin", 10)
        except Exception:  # noqa: BLE001
            margin = 10
    try:
        margin = float(margin)
    except (TypeError, ValueError):
        margin = 10.0
    if not math.isfinite(margin):
        margin = 10.0
    return 100.0 + max(0.0, min(40.0, margin))


def _path():
    return _d.DASHBOARD_DIR / "pace-history.json"


def _blank():
    return {"series": {}, "brake": {"on": False, "episode": 0, "since": 0, "resetAt": 0, "ended": "", "why": "", "until": ""},
            "told": {}, "use": []}


def _number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _pair(value):
    return isinstance(value, list) and len(value) == 2 and all(map(_number, value))


def _clean(saved):
    """What the file holds that this code can use: a damaged entry is dropped
    alone, so it cannot break a seat choice or a usage read for good."""
    data = _blank()
    series = saved.get("series")
    for key, rec in (series.items() if isinstance(series, dict) else ()):
        samples = rec.get("samples") if isinstance(rec, dict) else None
        samples = [s for s in samples if _pair(s)] if isinstance(samples, list) else []
        if samples and _number(rec.get("reset")):
            data["series"][key] = {"reset": rec["reset"], "samples": samples}
            if _number(rec.get("fall")):
                data["series"][key]["fall"] = rec["fall"]
    brake = saved.get("brake")
    for key, blank in data["brake"].items():
        value = brake.get(key) if isinstance(brake, dict) else None
        if type(value) is type(blank) if isinstance(blank, (bool, str)) else _number(value):
            data["brake"][key] = value
    told = saved.get("told")
    for pid, rec in (told.items() if isinstance(told, dict) else ()):
        if isinstance(rec, dict) and all(_number(rec.get(k)) for k in ("engage", "release")):
            data["told"][pid] = {k: rec[k] for k in ("engage", "release")}
            if _number(rec.get("at")):
                data["told"][pid]["at"] = rec["at"]
    use = saved.get("use")
    for entry in (use if isinstance(use, list) else ()):
        if (isinstance(entry, list) and len(entry) == 2 and _number(entry[0])
                and isinstance(entry[1], dict) and all(map(_number, entry[1].values()))):
            data["use"].append(entry)
    return data


def _state():
    """The file's contents, kept in memory: :func:`burn` runs on every pace
    view and seat choice. Tests move DASHBOARD_DIR, so it is kept by path."""
    path = str(_path())
    if _CACHE["path"] != path:
        data = _blank()
        try:
            saved = json.loads(_path().read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                data = _clean(saved)
        except Exception as e:                              # noqa: BLE001
            if not isinstance(e, FileNotFoundError):
                print(f"[pacing] history could not be read: {str(e)[:200]}", flush=True)
        _CACHE.update(path=path, data=data)
    return _CACHE["data"]


def _save():
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    durable.write_tmp(tmp, json.dumps(_state()))
    tmp.replace(path)


def series_key(kind, pool=""):
    return f"codex:{pool or _d.usage.CODEX_MAIN_POOL}" if kind == "codex" else kind


def note(key, at, percent, end):
    """One reading into ``key``'s history. True when the history changed. A
    reset that moved on is a new week: the history restarts there. A reading
    of an older week is dropped. A fall within the week is a stale figure (a
    Claude session idle for days first writes the one it last saw) until it
    has held FALL_HOLD_S: then it is the new figure (a larger plan)."""
    with _LOCK:
        series = _state()["series"]
        rec = series.get(key)
        cleared = False
        if rec and rec.get("samples"):
            last_at, last_pct = rec["samples"][-1]
            if at <= last_at or end < rec["reset"] - RESET_MOVE_S:
                return False
            if abs(end - rec["reset"]) > RESET_MOVE_S:
                rec = None          # a new week (a reset moved earlier waits for the old one)
            elif percent < last_pct - FALL_POINTS:
                fall = rec.get("fall")
                if fall is None:
                    rec["fall"] = at
                    return True
                if at - fall < FALL_HOLD_S:
                    return False
                rec = None
            else:                   # the figure is back: a fall was stale
                cleared = rec.pop("fall", None) is not None
        else:
            rec = None
        if rec is None:
            series[key] = {"reset": end, "samples": [[at, percent]]}
            return True
        rec["reset"] = end
        if percent == last_pct and at - last_at < SAMPLE_EVERY_S:
            return cleared
        samples = rec["samples"]
        samples.append([at, percent])
        cut = at - KEEP_H * 3600
        while len(samples) > 1 and samples[1][0] <= cut:
            samples.pop(0)      # one older than the window stays: it is the "then"
        return True


def burn(key, percent, end, now, at_least=False):
    """Points per hour and the percent projected at ``end``, or state
    "unknown" with why. The rate is the week's average so far: the percent
    over the hours since the week began, counted as a whole day at least, so
    a gap in the readings or a busy hour cannot make it jump. A reading under
    the last trusted one of the same week is a stale figure: the trusted one
    counts."""
    def unknown(why):
        return {"state": "unknown", "why": why}
    try:
        if at_least:
            return unknown("the reading is only a floor")
        # A copy, no lock: this runs on every usage read and seat choice.
        rec = _state()["series"].get(key) or {}
        samples = list(rec.get("samples") or [])
        if samples and abs(end - float(rec.get("reset") or 0)) <= RESET_MOVE_S:
            percent = max(percent, samples[-1][1])
        hours_left = max(0.0, (end - now) / 3600)
        rate = percent / max(float(WINDOW_H), WEEK_H - hours_left)
        seen = {"state": "known", "percent": percent, "ratePerHour": round(rate, 2),
                "projected": round(percent + rate * hours_left, 1), "samples": len(samples)}
        # Seat choice waits for a few samples; the brake does not (see _judge):
        # the average needs no history, and a trusted reading is a fresh one.
        if len(samples) < MIN_SAMPLES:
            return {**unknown("too few samples"), "average": seen}
        if (now - samples[0][0]) / 3600 < MIN_SPAN_H:
            return {**unknown("too little history"), "average": seen}
        return seen
    except Exception:                                       # noqa: BLE001
        return unknown("the history could not be read")


def past_limit(reading, margin=None):
    """``reading`` (:func:`_kind_pace`) has a projection past its week."""
    seen = (reading or {}).get("burn") or {}
    return seen.get("state") == "known" and seen["projected"] >= projection_limit(margin)


def known(reading):
    return ((reading or {}).get("burn") or {}).get("state") == "known"


def sample(snapshot):
    """Note every reading the snapshot trusts, Codex by pool: a seat naming a
    model is judged by its own pool."""
    checked = float(snapshot.get("checkedAt") or 0)
    changed = False
    for source in snapshot.get("sources") or []:
        kind = source.get("source")
        if kind not in ("claude", "codex") or source.get("state") != "ok":
            continue
        seen = set()
        for w in source.get("windows") or []:
            pool = (w.get("pool") or "") if kind == "codex" else ""
            if (w.get("kind") != "seven_day" or pool in seen or w.get("percent") is None
                    or w.get("rolledOver") or w.get("resetUnknown") or not w.get("trusted")
                    or (kind == "claude" and w.get("model"))):
                continue
            end, how = _d.usage._reset_epoch(w.get("resetsAt"))
            at = checked - float(w.get("ageSeconds") or 0)
            if how != "ok" or end is None or end <= at:
                continue            # a week already over: a stale session's figure
            seen.add(pool)
            changed = note(series_key(kind, pool), at, float(w["percent"]), end) or changed
    return changed


def mode():
    settings = _d.load_settings()
    if settings.get("paceWeek", True) is False:
        return "off"
    value = settings.get("paceBrake", MODE_DEFAULT)
    return value if value in MODES else MODE_DEFAULT


def _judge(snapshot, now):
    """Every usable kind's reading. ``lowest``: the smallest projection among
    them, None when any is unknown or none is usable. A week about to reset is
    never out: what is left of it is lost at the reset."""
    cfg = _d.pace_settings(snapshot)
    def installed(kind):
        # A kind switched off in Settings (#445) is not a usable kind.
        if not _d.agent_switch.is_on(kind):
            return False
        agent = _d.agents.get_agent(kind)
        return bool(agent and agent.installed())
    blocked = _d._blocked_kinds()
    kinds = {}
    for kind in ("claude", "codex"):
        figures = _d._kind_usage(snapshot, kind, "")
        if not _d._spent_why(kind, figures, installed, blocked,
                             _d._reading_at(snapshot, kind, figures)):
            paced = _d._kind_pace(snapshot, kind, "", cfg["margin"], now)
            average = (paced.get("burn") or {}).get("average")
            # A trusted reading with little history still says where the week
            # is heading: an unknown here would keep the brake on to the reset.
            kinds[kind] = {**paced, "burn": average} if average else paced
    if not kinds or not all(known(r) for r in kinds.values()):
        return {"kinds": kinds, "lowest": None}
    lowest = min(0.0 if r.get("nearReset") else r["burn"]["projected"] for r in kinds.values())
    return {"kinds": kinds, "lowest": lowest}


def _why(kinds, now):
    parts = []
    for kind, r in kinds.items():
        rate = r["burn"]["ratePerHour"]
        percent = r["burn"].get("percent", r["percent"])   # the trusted one, not a stale dip
        parts.append(f"{_d._agent_kind_name(kind)} at {float(percent):g}%, "
                     f"{rate:g} {'point' if rate == 1 else 'points'} an hour, heading for "
                     f"{r['burn']['projected']:g}% by {_d._reset_clock(r.get('resetsAt'), now)}")
    return "; ".join(parts)


def _until(kinds, now):
    limit = projection_limit()
    soonest = min(kinds.values(), key=lambda r: r.get("hoursToReset") or 0)
    return (f"the projection falls under {limit - RELEASE_POINTS:g}%, "
            f"or {_d._reset_clock(soonest.get('resetsAt'), now)} at the latest")


def _step(how, judged, now):
    """Move the brake one tick. A reading that is unknown (stale, missing)
    keeps the state of the last trusted one and tells nobody: only a fresh
    reading crossing the limit, the week's reset or the setting moves it. New
    work starts all through it (``hold``) when it is off."""
    brake = _state()["brake"]
    before = dict(brake)
    lowest = judged["lowest"]
    limit = projection_limit()
    if how == "off":
        if brake["on"]:
            brake.update(on=False, ended="off")
    elif lowest is None:
        if brake["on"] and now >= (brake["resetAt"] or brake["since"] + WEEK_H * 3600):
            brake.update(on=False, ended="reset")
    else:
        if lowest >= limit and not brake["on"]:
            brake.update(on=True, since=now, episode=brake["episode"] + 1, ended="")
        elif (brake["on"] and lowest < limit - RELEASE_POINTS
                and now - brake["since"] >= DWELL_S):
            brake.update(on=False, ended="recovered")
        if brake["on"]:
            soonest = min(r.get("hoursToReset") or 0 for r in judged["kinds"].values())
            brake.update(why=_why(judged["kinds"], now), until=_until(judged["kinds"], now),
                         resetAt=now + soonest * 3600)
    return brake != before


def hold(room, by, now=None):
    """Whether a start of ``room`` waits: the hold mark, written on the room,
    or None. A start waits while the brake is on, the same test the release
    goes by: an unknown reading keeps it as it was (ED-478); a failure here
    starts it."""
    now = time.time() if now is None else now
    try:
        if (mode() != "hold" or _d.priority_of(room) < HELD_FROM_PRIORITY
                or any(p.get("poRoomId") == room["id"] for p in _d.load_projects())):
            return None
        brake = dict(_state()["brake"])
        if not brake["on"]:
            return None
        # The board re-checks a held task's gate: an agent's start stays one,
        # and one asked for on a task its gate held becomes one.
        prior = room.get("paceHold") or {}
        mark = {"at": prior.get("at", now),
                "by": "agent" if by == "agent" else prior.get("by", by),
                "why": brake["why"], "until": brake["until"]}
        if _d.chatroom.patch_room(room["id"], paceHold=mark) is None:
            return None
        room["paceHold"] = mark
        return mark
    except Exception as e:                                  # noqa: BLE001
        print(f"[pacing] hold check failed: {str(e)[:200]}", flush=True)
        return None


def note_text(mark):
    return (f"Held by the pacing brake: {mark['why']}. It starts by itself when "
            f"{mark['until']}; a person's Start from the page starts it now.")


def clear_hold(room):
    """A held task that started, however it started."""
    if room.get("paceHold"):
        room["paceHold"] = None
        _d.chatroom.patch_room(room["id"], paceHold=None)


def cancel_hold(room):
    """A held task someone stopped: it neither starts at the release nor, with
    a gate, at the gate. A gate edit or a Start brings it back."""
    if not room.get("paceHold"):
        return
    if room.get("after") and not room.get("gateAction"):
        action = {"at": time.time(), "result": "stopped", "onReady": room.get("onReady", "start")}
        room["gateAction"] = action
        _d.chatroom.patch_room(room["id"], gateAction=action)
    clear_hold(room)


def _project_of(room):
    pid = _d.ensemble_tools._project_of_room(room)
    return next((p for p in _d.load_projects() if p["id"] == pid), None)


def _sort_held(listed, brake, holding, waiting):
    mark = listed["paceHold"]
    if _d._room_is_live(listed) or _d.workflow_of(listed) == "done":
        clear_hold(listed)
    elif not holding or _d.priority_of(listed) < HELD_FROM_PRIORITY:
        waiting.append(listed)
    elif (mark.get("why"), mark.get("until")) != (brake["why"], brake["until"]):
        # The card says what is true now, not what was at the hold.
        _d.chatroom.patch_room(listed["id"], paceHold={**mark, "why": brake["why"],
                                                       "until": brake["until"]})


def _release(how):
    """Start the waiting task that comes first, one a tick, so the brake is
    judged again before each. Raised to high or highest, a task needs no
    recovery. A start that fails goes to its PO and is not retried."""
    brake = _state()["brake"]
    holding = how == "hold" and brake["on"]
    waiting = []
    for listed in _d.chatroom.list_rooms(copy_rooms=False):
        if listed.get("paceHold"):
            _stage("a held task", _sort_held, listed, brake, holding, waiting)
    for first in sorted(waiting, key=lambda r: (_d.priority_of(r), r.get("no") or 0)):
        # One start a tick; a room that cannot be handled gives way to the next.
        if _stage("a held start", _start_held, first, default=False):
            return


def _start_held(first):
    room = _d.chatroom.get_room(first["id"], public=False) or first
    mark = room.get("paceHold")
    if not mark:                    # started or stopped since the look
        return False
    failure = None
    try:
        # A task its gate started goes the gate's own way: re-tested, claimed,
        # told. A gate that no longer holds leaves it waiting for the gate, not
        # the brake. An agent's start was a start, gate or none.
        if mark.get("by") == "gate":
            _d.board.start_gated(room)
        else:
            _d.hub_launcher()._resume_room(room)
    except Exception as exc:                                # noqa: BLE001
        failure = exc
    _stage("a held mark", clear_hold, room)
    if failure is None:
        return True
    project = _project_of(room)
    if project:
        _d.board.deliver(project, f"{_d.task_label(room)} could not start after the pacing "
                                  f"brake: {failure}. Start it manually after resolving this.")
    return False


def _tell(how, now):
    """Each project's PO hears once that the brake engaged and once that it
    released, never twice within TELL_GAP_S: a tell that must wait, or a
    delivery that fails, is tried again on a later tick. A release whose
    engage was never told is not told either."""
    data = _state()
    brake = data["brake"]
    episode = brake["episode"]
    if not episode:
        return False
    changed = False
    for project in _d.load_projects():
        if not project.get("poRoomId"):
            continue
        told = data["told"].setdefault(project["id"], {"engage": 0, "release": 0})
        if now - told.get("at", 0) < TELL_GAP_S:
            continue
        if brake["on"] and how != "off" and told["engage"] < episode:
            what = ("New work of medium or lower priority waits; high and highest still start."
                    if how == "hold" else "Nothing is held: the setting is Tell only.")
            if _d.board.deliver(project, f"Pacing brake on: {brake['why']}. {what} "
                                         f"Until {brake['until']}."):
                told.update(engage=episode, at=now)
                changed = True
        elif not brake["on"] and told["engage"] == episode and told["release"] < episode:
            ended = {"reset": "the week reset",
                     "off": "it was turned off in Settings"}.get(brake["ended"],
                                                                 "the projection recovered")
            if _d.board.deliver(project, f"Pacing brake off: {ended}. Waiting tasks start by "
                                         "themselves, highest priority first."):
                told.update(release=episode, at=now)
                changed = True
    return changed


def _note_use(now):
    """Each recently active task's token total, hourly, for the top project
    by share of recent use. The totals are cached by transcript time."""
    use = _state()["use"]
    if use and now - use[-1][0] < USE_EVERY_S:
        return False
    totals = {}
    for room in _d.chatroom.list_rooms(copy_rooms=False):
        if now - float(room.get("updatedAt") or 0) > (WINDOW_H + 2) * 3600:
            continue
        tokens = _d.compute_room_cost(room).get("tokens") or {}
        totals[room["id"]] = sum(tokens.values())
    use.append([now, totals])
    del use[:-(WINDOW_H + 1)]
    return True


def top_project():
    """(name, percent) of the project with the largest share of the tokens
    since each task's first total here, or None. A task seen once has no
    recent use yet: its total is its whole life, not this day."""
    use = _state()["use"]
    if len(use) < 2:
        return None
    links = _d.load_session_projects()
    first = {}
    for _, totals in use:
        for rid, total in totals.items():
            first.setdefault(rid, total)
    by_project, whole = {}, 0
    for rid, total in use[-1][1].items():
        spent = max(0, total - first[rid])
        room = _d.chatroom.get_room(rid, copy_room=False, messages=False)
        pid = _d.ensemble_tools._project_of_room(room, links) if room else ""
        by_project[pid] = by_project.get(pid, 0) + spent
        whole += spent
    named = {p["id"]: p.get("name", "") for p in _d.load_projects()}
    best = max((p for p in by_project if p in named), key=by_project.get, default=None)
    if best is None or not whole or not by_project[best]:
        return None
    return named[best], round(100 * by_project[best] / whole)


def line(snapshot, now):
    """Rate and projection per kind plus the top project, for a usage line to
    a PO; "" when nothing is known. Never raises."""
    try:
        parts = []
        cfg = _d.pace_settings(snapshot)
        for kind in ("claude", "codex"):
            seen = _d._kind_pace(snapshot, kind, "", cfg["margin"], now).get("burn") or {}
            if seen.get("state") == "known":
                parts.append(f"{_d._agent_kind_name(kind)} {seen['ratePerHour']:g}/h "
                             f"to {seen['projected']:g}%")
        top = top_project()
        if top:
            parts.append(f"top {top[0]} {top[1]}%")
        return " · ".join(parts)
    except Exception:                                       # noqa: BLE001
        return ""


def view():
    """The brake for /api/usage: the plan chip's tray."""
    brake = _state()["brake"]
    return {"mode": mode(), "on": bool(brake["on"]), "why": brake["why"],
            "until": brake["until"], "limit": projection_limit()}


def _stage(what, fn, *args, default=False):
    """One step of a tick: a failure costs that step, never the release."""
    try:
        return fn(*args)
    except Exception as e:                                  # noqa: BLE001
        print(f"[pacing] {what} failed: {str(e)[:200]}", flush=True)
        return default


def _step_locked(how, judged, now):
    with _LOCK:
        return _step(how, judged, now)


def _save_locked():
    with _LOCK:
        _save()


def tick(now=None):
    """The lock is held only over the state itself: never across a delivery
    or the transcripts, so a usage read does not wait on either. Only the
    scheduler thread writes this state; other threads only read it. A setting
    that cannot be read counts as no reading: the brake stays as it is."""
    now = time.time() if now is None else now
    how = _stage("the setting", mode, default=None)
    if how is None:
        how, snapshot = "hold", None
    else:
        snapshot = _stage("the usage reading", _d.usage.snapshot, default=None)
    unknown = {"kinds": {}, "lowest": None}
    changed = bool(snapshot) and _stage("sampling", sample, snapshot)
    judged = (_stage("the reading", _judge, snapshot, now, default=unknown)
              if snapshot else unknown)
    changed = _stage("the brake", _step_locked, how, judged, now) or changed
    changed = _stage("the tell", _tell, how, now) or changed
    changed = _stage("project use", _note_use, now) or changed
    if changed:
        _stage("saving", _save_locked)
    _stage("the release", _release, how)


def maybe_tick():
    now = time.time()
    if now - _TICK["at"] >= TICK_EVERY_S:
        _TICK["at"] = now
        tick(now)

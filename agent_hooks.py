"""What each hub-launched Claude agent last said about itself, through its hooks.

Claude Code runs ``agent_hook.py`` when the agent takes a prompt, stops to ask,
finishes its turn or ends (the hub registers the hooks in the agent's
``--settings`` file, see ``dashboard._agent_hooks``), and that script posts the
event to ``POST /api/agent/hook``. This module turns the events into one of four
states per terminal:

``working``
    It took a prompt, or a tool call just came back.
``waiting``
    It stopped to ask a person: a permission prompt, a question
    (``AskUserQuestion``), a plan to approve, an MCP server's dialog.
``idle``
    It finished its turn (or the turn ended on an API error) and sits at its
    prompt.
``ended``
    The session is over.

A wait is not just the last event. Several things run in one session — the
agent, its subagents, tool calls made side by side — and one of them finishing
says nothing about a question another one asked. So each ask is kept until
*its own* answer arrives: the same tool call coming back, or the asker's turn
ending (``Stop``, a subagent's ``SubagentStop``). While any ask is open the
agent is ``waiting``; otherwise it is what the agent itself (not a subagent)
last said.

``attention.py`` reads this in preference to the agent's screen, and tells this
module when the screen or Claude's status file has since shown otherwise
(``invalidate``): what was contradicted stays dropped until a new hook says
something. Kept in memory only, per terminal: after a hub restart there is
nothing here and the screen rules until the next hook; a relaunched agent has a
new terminal, so nothing an older run said can stick to it. Codex has no hooks
and never appears here.

Three facts go with the state, for the task's line on the page (ED-507):
``turnAt`` (when the turn it is in began), ``step`` (the last tool call of the
agent itself that came back, in plain words, and when) and ``todo`` (the item
of its own to-do list it is on, and the next one). Nothing here is guessed: a
turn whose start was not seen (the hub restarted in the middle) has no
``turnAt``.

An event is accepted only from a terminal the hub owns whose room and identity
match what the hook claims, so a stray or forged post can at most misreport the
agent that sent it.
"""
from __future__ import annotations

import collections
import re
import changes
import copies
import threading
import time

STATES = ("working", "waiting", "idle", "ended")

# Tools that put a question to a person and wait: their PreToolUse is the ask.
ASKING_TOOLS = ("AskUserQuestion", "ExitPlanMode")

# Notification types that mean "a person has to answer", and the one that only
# says the agent has been sitting at its prompt.
_NOTIFY_WAITING = ("permission_prompt", "elicitation_dialog", "elicitation_url_dialog",
                   "agent_needs_input")
_NOTIFY_IDLE = ("idle_prompt",)
# Older Claude Code sends the sentence without a type.
_MSG_WAITING = re.compile(r"needs your (?:permission|approval|attention)|permission to use", re.I)
_MSG_IDLE = re.compile(r"waiting for your input", re.I)

# A finished tool call in plain words, for "Last step: ...".
_STEP_WORDS = {
    "Edit": "edited a file", "MultiEdit": "edited a file", "NotebookEdit": "edited a file",
    "Write": "wrote a file", "Read": "read a file", "Grep": "searched the files",
    "Glob": "searched the files", "Bash": "ran a command", "PowerShell": "ran a command",
    "WebFetch": "read a web page", "WebSearch": "searched the web",
    "Agent": "used a helper agent", "Task": "used a helper agent",
    "Skill": "read its instructions", "AskUserQuestion": "asked a question",
    "ExitPlanMode": "proposed a plan", "TodoWrite": "updated its to-do list",
    "TaskCreate": "updated its to-do list", "TaskUpdate": "updated its to-do list",
    "mcp__ensemble__chat_send": "sent a message", "mcp__ensemble__chat_read": "read its messages",
    "mcp__ensemble__ensemble_ask": "asked a question", "mcp__ensemble__ensemble_report": "sent a report",
}
# A working agent finishes a tool call every few seconds. The page is told of a
# new kind of step at most this often per terminal, and of the same one again
# (only its time moved) less often still.
STEP_NOTE_S = 20.0
STEP_SAME_NOTE_S = 60.0
_MAX_TODO = 100

_MAX_AGENTS = 500
_MAX_WAITS = 50
_LOCK = copies.Lock("agent hooks")
# ptyId -> {room, identity, sessionId, base, waits}. ``base`` is what the agent
# itself last said, {state, detail, event, at, stale}; ``waits`` the open asks,
# [{agent, toolUseId, tool, detail, event, at}].
_STATES: dict[str, dict] = {}
copies.share("agent_hooks.states", _LOCK, _STATES)
_RECENT: collections.deque = collections.deque(maxlen=200)   # newest events, for /api/agent/hooks


def state_of(event: dict) -> tuple[str, str]:
    """``(state, detail)`` an event speaks of; ``("", "")`` when it says nothing
    about what the agent is doing (an event this module does not know, a notice
    that is only news). Whose state, and what it does to an open ask, is
    ``record``'s business."""
    name = event.get("hook_event_name") or ""
    if name == "UserPromptSubmit":
        return "working", ""
    if name == "PreToolUse":
        tool = event.get("tool_name") or ""
        return ("waiting", tool) if tool in ASKING_TOOLS else ("working", tool)
    if name in ("PostToolUse", "PostToolUseFailure"):
        return "working", event.get("tool_name") or ""
    if name == "PermissionRequest":
        return "waiting", event.get("tool_name") or "permission_prompt"
    if name == "Notification":
        kind = event.get("notification_type") or ""
        msg = event.get("message") or ""
        if kind in _NOTIFY_WAITING or (not kind and _MSG_WAITING.search(msg)):
            return "waiting", kind or "notification"
        if kind in _NOTIFY_IDLE or (not kind and _MSG_IDLE.search(msg)):
            return "idle", kind or "notification"
        return "", ""
    if name in ("Stop", "SubagentStop"):
        return "idle", ""
    if name == "StopFailure":
        return "idle", (event.get("error_type") or event.get("error") or "api_error")[:80]
    if name == "SessionStart":
        # A compaction starts a "session" in the middle of a turn.
        return ("", "") if event.get("source") == "compact" else ("idle", event.get("source") or "")
    if name == "SessionEnd":
        return "ended", event.get("reason") or ""
    # PermissionDenied (Claude's safety check refused a tool call) is news, not
    # a state: the agent carries on. ``record`` keeps it on the entry.
    return "", ""


def step_words(tool: str) -> str:
    """What a finished call of ``tool`` is called on the page."""
    if tool in _STEP_WORDS:
        return _STEP_WORDS[tool]
    m = re.match(r"mcp__(.+?)__", tool or "")
    if m:
        return f"used {m.group(1).replace('_', ' ')}"
    return f"used {tool}" if tool else ""


def _note_turn(held: dict, was: dict | None, name: str, at: float) -> None:
    """Keep when the turn began. ``was`` is what the agent last said before this
    event. A prompt sent into a running turn does not start another one."""
    base = held["base"]
    if not base or base is was:
        return
    if base["state"] != "working":
        held.pop("turnAt", None)
    elif was and was["state"] == "working" and not was["stale"]:
        return
    elif name == "UserPromptSubmit" or was:
        held["turnAt"] = at
    else:
        held.pop("turnAt", None)        # already in a turn when first heard of


def _note_todo(held: dict, event: dict, at: float) -> None:
    """Take what a finished to-do call changed (``agent_hook.todo_fields``)."""
    if "todo_now" in event:                     # TodoWrite: the whole list
        if at >= held.get("todoAt", 0):
            held["todoItems"] = {k: {"text": event[f], "status": st, "at": at}
                                 for k, f, st in (("now", "todo_now", "in_progress"),
                                                  ("next", "todo_next", "pending")) if event.get(f)}
            held["todoAt"] = at
        return
    key = event.get("todo_id")
    if not key:
        return
    # One hook runs beside another, so an item's update can come before its
    # creation: each field is kept by its own time.
    items = held.setdefault("todoItems", {})
    item = items.setdefault(key, {"text": "", "status": "pending", "at": 0.0})
    if event.get("todo_text") and (event.get("tool_name") == "TaskUpdate" or not item["text"]):
        item["text"] = event["todo_text"]
    if event.get("todo_status") and at >= item["at"]:
        item["status"], item["at"] = event["todo_status"], at
    held["todoAt"] = max(held.get("todoAt", 0), at)
    while len(items) > _MAX_TODO:
        items.pop(next(iter(items)))


def _todo(held: dict) -> dict | None:
    """``{now, next, at}``: the to-do item the agent is on and the first one
    waiting, or None when none is in progress."""
    items = held.get("todoItems") or {}
    order = sorted(items, key=lambda k: (0, int(k)) if k.isdecimal() else (1, 0))
    first = {}
    for k in order:
        if items[k]["text"]:
            first.setdefault(items[k]["status"], items[k])
    now = first.get("in_progress")
    if not now:
        return None
    return {"now": now["text"], "next": (first.get("pending") or {}).get("text", ""), "at": now["at"]}


def _answers(wait: dict, agent: str, tool_use_id: str, tool: str) -> bool:
    """Whether a tool call coming back is the one ``wait`` was asked for: the
    same asker, and the same call — by its id when both sides have one, else by
    the tool's name. A notification's ask names no tool; any call of its asker
    coming back ends it."""
    if wait["agent"] != agent:
        return False
    if wait["toolUseId"] and tool_use_id:
        return wait["toolUseId"] == tool_use_id
    return not wait["tool"] or wait["tool"] == tool


def _apply(held: dict, event: dict, state: str, detail: str, at: float) -> None:
    name = event["hook_event_name"]
    agent = event.get("agent_id") or ""          # "" is the agent itself, else a subagent
    tool_use_id, tool = event.get("tool_use_id") or "", event.get("tool_name") or ""
    waits, base = held["waits"], held["base"]
    own_word = not agent and at >= (base or {}).get("at", 0)
    if name == "SubagentStop" and not agent:
        return                                   # which subagent? It says nothing.
    if state == "waiting":
        if name == "Notification":
            # The permission notice is the late echo (measured: about 6 s) of
            # a PermissionRequest, which is a hook of its own: while any ask
            # is open it adds nothing, whoever it is about. Alone (an older
            # CLI), or of any other kind (an MCP server's dialog), it is an
            # ask of its own.
            if waits and detail in ("permission_prompt", "notification"):
                return
            tool_use_id, tool = "", ""
        waits[:] = [w for w in waits if not (w["agent"] == agent and w["toolUseId"] == tool_use_id
                                             and w["tool"] == tool)]
        waits.append({"agent": agent, "toolUseId": tool_use_id, "tool": tool, "detail": detail,
                      "event": name, "at": at})
        del waits[:-_MAX_WAITS]             # asks nobody ever answers must not pile up
        return
    if state == "working":
        if name == "UserPromptSubmit":
            # A prompt went in, so no dialog of the agent's own was in the way.
            waits[:] = [w for w in waits if w["agent"] or w["at"] > at]
        else:
            waits[:] = [w for w in waits
                        if w["at"] > at or not _answers(w, agent, tool_use_id, tool)]
        # A subagent may run on after the agent's own turn ended, and nothing
        # says when it is done: its tool calls are not the agent's word.
        if own_word:
            held["base"] = {"state": state, "detail": detail, "event": name, "at": at, "stale": False}
        return
    if state == "idle":
        if name == "Notification":
            # "Still at the prompt" — also sent while a question sits unanswered.
            if waits or not own_word:
                return
        else:
            # The asker's turn is over, and with it whatever it asked (a
            # question dismissed or a permission denied has no hook of its
            # own). A subagent's end is not the agent's word, nor the reverse.
            waits[:] = [w for w in waits if w["agent"] != agent or w["at"] > at]
        if own_word:
            held["base"] = {"state": state, "detail": detail, "event": name, "at": at, "stale": False}
        return
    if state == "ended":
        waits.clear()
        held["base"] = {"state": state, "detail": detail, "event": name, "at": at, "stale": False}


def _effective(held: dict | None) -> dict | None:
    """The one state a terminal's entry amounts to, or None."""
    if not held:
        return None
    who = {"room": held["room"], "identity": held["identity"], "sessionId": held["sessionId"],
           "lastEventAt": held.get("lastEventAt", 0.0)}
    # The permission mode its own events last named, and Claude's safety
    # check's last refusal (ED-216): facts about the session, whatever it does.
    if held.get("mode"):
        who["mode"], who["modeAt"] = held["mode"], held.get("modeAt", 0.0)
    if held.get("denied"):
        who["denied"] = dict(held["denied"])
    if held.get("step"):
        who["step"] = dict(held["step"])
    todo = _todo(held)
    if todo:
        who["todo"] = todo
    if held.get("turnAt") and held["base"] and held["base"]["state"] == "working" and not held["base"]["stale"]:
        who["turnAt"] = held["turnAt"]
    if held["waits"]:
        w = max(held["waits"], key=lambda w: w["at"])
        return {"state": "waiting", "detail": w["detail"], "event": w["event"], "at": w["at"],
                "waits": len(held["waits"]), **who}
    base = held["base"]
    if not base or base["stale"]:
        return None
    out = {"state": base["state"], "detail": base["detail"], "event": base["event"],
           "at": base["at"], "waits": 0, **who}
    if base["state"] == "idle" and base.get("limit"):
        out["limit"] = dict(base["limit"])
    return out


def _shown(state: dict | None) -> tuple:
    """What of a state a page shows: not each tool call of a working agent."""
    s = state or {}
    return (s.get("state"), s.get("waits"), s.get("detail") if s.get("state") != "working" else "",
            s.get("limit"), s.get("mode"), s.get("denied"), s.get("turnAt"),
            {k: v for k, v in (s.get("todo") or {}).items() if k != "at"})


def _step_due(held: dict, at: float) -> bool:
    """Whether the page is told of the step just kept (and that it now is)."""
    step, told = held["step"], held.get("stepTold") or {"words": "", "at": 0.0}
    if at - told["at"] < (STEP_SAME_NOTE_S if step["words"] == told["words"] else STEP_NOTE_S):
        return False
    held["stepTold"] = {"words": step["words"], "at": at}
    return True


def record(payload, owner, now: float | None = None) -> dict:
    """Take one post of ``agent_hook.py``. ``owner(pty_id)`` returns the
    ``(room, identity)`` of a terminal the hub owns, or None. Returns
    ``{"ok": bool, ...}``; never raises on a malformed payload."""
    now = time.time() if now is None else now
    if not isinstance(payload, dict) or not isinstance(payload.get("event"), dict):
        return {"ok": False, "error": "bad_payload"}
    # Only text is read from an event; a field of any other type is not there.
    event = {k: v for k, v in payload["event"].items() if isinstance(k, str) and isinstance(v, str)}
    room, identity, pty_id = (payload.get(k).strip() if isinstance(payload.get(k), str) else ""
                              for k in ("room", "identity", "ptyId"))
    name = event.get("hook_event_name")
    if not (room and identity and pty_id and name):
        return {"ok": False, "error": "bad_payload"}
    try:
        owned = owner(pty_id)
    except Exception:
        owned = None
    if not owned or tuple(owned) != (room, identity):
        return {"ok": False, "error": "unknown_agent"}
    at = payload.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not now - 60 <= at <= now:
        at = now                # a clock that cannot be the hook's own
    at = float(at)
    state, detail = state_of(event)
    with _LOCK:
        held = _STATES.pop(pty_id, None) or {"room": room, "identity": identity, "sessionId": "",
                                             "base": None, "waits": []}
        _STATES[pty_id] = held                      # newest last
        held["lastEventAt"] = max(float(held.get("lastEventAt") or 0), at)
        before, was, step_due = _effective(held), held["base"], False
        if state:
            _apply(held, event, state, detail, at)
            _note_turn(held, was, name, at)
            if not event.get("agent_id") and event.get("session_id"):
                held["sessionId"] = event["session_id"]
        if not event.get("agent_id") and event.get("permission_mode") \
                and at >= float(held.get("modeAt") or 0):
            held["mode"], held["modeAt"] = event["permission_mode"], at
        if name == "SessionStart" and event.get("source") == "clear":
            held.pop("todoItems", None)         # a new conversation, a new list
        if name == "PostToolUse" and not event.get("agent_id"):
            _note_todo(held, event, at)
            words = step_words(event.get("tool_name") or "")
            if words and at >= (held.get("step") or {}).get("at", 0):
                held["step"] = {"words": words, "at": at}
                step_due = _step_due(held, at)
        if name == "PermissionDenied":
            held["denied"] = {"tool": event.get("tool_name") or "", "reason": event.get("reason") or "",
                              "toolUseId": event.get("tool_use_id") or "",
                              "agentId": event.get("agent_id") or "", "at": at}
        after = _effective(held)
        _RECENT.append({"ptyId": pty_id, "room": room, "identity": identity, "event": name,
                        "says": state, "detail": detail, "agentId": event.get("agent_id") or "",
                        "toolUseId": event.get("tool_use_id") or "",
                        "state": (after or {}).get("state", ""), "at": at, "receivedAt": now})
        while len(_STATES) > _MAX_AGENTS:
            _STATES.pop(next(iter(_STATES)))
    changed = (before or {}).get("state") != (after or {}).get("state") or \
        (before or {}).get("at") != (after or {}).get("at")
    with changes.guarded():
        if step_due or _shown(before) != _shown(after):
            changes.note("sessions", room)
    return {"ok": True, "state": (after or {}).get("state", ""), "changed": changed}


def state_for(pty_id: str) -> dict | None:
    """What the agent in this terminal is doing by its own hooks —
    ``{state, detail, event, at, waits, room, identity, sessionId}`` — or None
    when it has said nothing, or nothing that still stands."""
    if not pty_id:
        return None
    with _LOCK:
        return _effective(_STATES.get(pty_id))


def invalidate(pty_id: str, at: float, own_only: bool = False) -> dict | None:
    """The state of time ``at`` was seen to be out of date (``attention`` says
    how): it, and every ask open since before it, stays dropped until a new
    hook says something. Without this a contradicted state would be believed
    again as soon as the evidence against it stopped being visible.
    ``own_only`` when the evidence is about the agent itself (its turn ended):
    that says nothing about what a subagent asked. Returns what still stands."""
    with _LOCK:
        held = _STATES.get(pty_id)
        if not held:
            return None
        before = _effective(held)
        held["waits"][:] = [w for w in held["waits"] if w["at"] > at or (own_only and w["agent"])]
        if held["base"] and held["base"]["at"] <= at:
            held["base"]["stale"] = True
        after, room = _effective(held), held["room"]
    with changes.guarded():
        if _shown(before) != _shown(after):
            changes.note("sessions", room)
    return after


def set_limit(pty_id: str, hit: dict | None, session_id: str = "") -> dict | None:
    """The turn that just ended (``Stop``/``StopFailure``) ended on a model's
    own limit line (ED-159): the hook says only "Stop", the transcript says
    why. ``hit`` is ``model_limit.from_transcript``'s record. Kept on the idle
    state it explains, so the next event (a prompt, a tool call) drops it.
    Returns what stands."""
    with _LOCK:
        held = _STATES.get(pty_id)
        base = (held or {}).get("base")
        if not base or base["state"] != "idle" or base["event"] not in ("Stop", "StopFailure"):
            return _effective(held) if held else None
        if session_id and held.get("sessionId") and held["sessionId"] != session_id:
            return _effective(held)
        before = _effective(held)
        if hit:
            base["limit"] = {k: hit.get(k) for k in ("model", "family", "line", "resetAt", "at")}
        else:
            base.pop("limit", None)
        after, room = _effective(held), held["room"]
    with changes.guarded():
        if _shown(before) != _shown(after):
            changes.note("sessions", room)
    return after


def forget(pty_id: str) -> None:
    with _LOCK:
        _STATES.pop(pty_id, None)


def snapshot() -> dict:
    """Every terminal's state and the newest events, for ``GET /api/agent/hooks``."""
    with _LOCK:
        return {"states": {k: s for k, v in _STATES.items() if (s := _effective(v))},
                "recent": [dict(e) for e in _RECENT]}


def reset() -> None:
    with _LOCK:
        _STATES.clear()
        _RECENT.clear()

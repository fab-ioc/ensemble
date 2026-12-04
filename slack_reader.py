"""Reading Slack through the person's own Claude Slack connector (#431, GitHub issue 75, step 1).

This is the only file that talks to Slack. :mod:`slack_channel` hands it a
list of planned reads (:class:`Query`) and gets back what each found. Ported
in a small form from #409 (reverted by #413), whose design held:

* One short ``claude -p`` run on Haiku, with only Claude's Slack connector
  loaded (``allowedMcpServers``), no built-in tools (``--tools ""``), and only
  the Slack *read* tools this run needs allowed. Every write tool is refused by
  name, and a run whose tool list still holds one fails.
* The prompt lists every call with its exact arguments. Haiku makes them all in
  its first reply and the run stops there (``--max-turns 1``): the tools run,
  but their answers never go back to a model. The hub reads them straight from
  the run's stream output, so no Slack text reaches a model (cheap, and a
  guest's words cannot steer anything).
* A call that was not planned, or planned and changed, fails the read.

The tool names carry the connector's name (``mcp__claude_ai_Slack__…``, the
first guess, ``DEFAULT_PREFIX``); the prefix is taken from the run's first
line. A run whose first line shows another one is stopped there, before the
model is called, and made again with it, so its write tools are refused by
their real names. A run without the read tools it needs is stopped there
too (not connected): nothing is paid for.

A stand-in for ``claude`` (tests, or a machine without the connector) is named
by the environment variable ``ENSEMBLE_SLACK_READER``: it gets the same
arguments and answers in the same stream-json shape.
"""
from __future__ import annotations

import html
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field

import agent_switch
import experimental

DEFAULT_PREFIX = "mcp__claude_ai_Slack__"
READ_CHANNEL = "slack_read_channel"
READ_THREAD = "slack_read_thread"
READ_CANVAS = "slack_read_canvas"
READ_PROFILE = "slack_read_user_profile"
SEARCH = "slack_search_public_and_private"
TOOL_FOR = {"channel": READ_CHANNEL, "thread": READ_THREAD, "canvas": READ_CANVAS,
            "profile": READ_PROFILE, "search": SEARCH}
# Reads a caller can do without: a connector that lacks the tool fails that one
# read (``no_tool``), not the run.
OPTIONAL_KINDS = {"profile", "search"}
READ_TOOLS = set(TOOL_FOR.values())

# Slack tools that change something in Slack: never allowed, always refused by name.
WRITE_TOOLS = [
    "slack_send_message",
    "slack_send_message_draft",
    "slack_schedule_message",
    "slack_add_reaction",
    "slack_create_canvas",
    "slack_update_canvas",
]
# Other read tools this step does not use: refused too, so a run stays small.
UNUSED_TOOLS = [
    "slack_get_reactions", "slack_list_channel_members", "slack_list_user_channels",
    "slack_read_file", "slack_search_channels", "slack_search_emojis",
    "slack_search_public", "slack_search_users",
]
# A Slack tool whose name says it changes something. Checked on every tool a
# run reports it has; the read tools above are the only exceptions.
WRITE_WORDS = re.compile(
    r"send|draft|schedule|post|add|create|update|edit|delete|remove|upload|invite|join|leave|"
    r"kick|archive|rename|set|pin|react|write|mark", re.I)

SYSTEM_PROMPT = (
    "You make Slack read calls for a script. In your first and only reply, make every tool call "
    "listed in the user message, all at once, with exactly the arguments given. "
    "Do not add, change or skip a call. Do not write any text.")
SETTINGS = {"allowedMcpServers": [{"serverUrl": "https://mcp.slack.com/*"}]}
PASS_ENV = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "SHELL", "CLAUDE_CONFIG_DIR")
RUN_ENV = {
    # claude.ai connectors load asynchronously; without this the run may start
    # before Slack is connected and have no Slack tools.
    "MCP_CONNECTION_NONBLOCKING": "false",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "DISABLE_AUTOUPDATER": "1",
}
STAND_IN_ENV = "ENSEMBLE_SLACK_READER"
OFF = "experimental_off"     # ReadError code: Experimental is off (#436)
TIMEOUT_S = 150


class ReadError(Exception):
    """A read failed. ``code``: not_connected | not_signed_in | new_prefix |
    write_tool | unplanned_call | slack_error | ratelimited | unreadable | timeout | error
    | experimental_off (#436). A write adds refused | no_call | unsure (it may
    have gone out).
    ``prefix``: the Slack tools' prefix the run's first line showed, when it
    did (the caller keeps it, so the next run names the right tools)."""

    def __init__(self, reason: str, code: str = "error", raw: str = "", prefix: str = "", tokens: int = 0, cost: float = 0.0):
        super().__init__(reason)
        self.code = code
        self.raw = raw
        self.prefix = prefix
        self.sent = None     # a write Slack took although it was not checked (code unsure)
        self.tokens = tokens
        self.cost = cost


class ParseError(Exception):
    """An answer did not have the expected layout."""


@dataclass
class Query:
    label: str
    kind: str          # channel | thread | canvas | profile | search
    args: dict


@dataclass
class Message:
    author_id: str
    author: str
    ts: str
    text: str
    bot: bool = False
    files: tuple = ()      # #465: [{"id", "name"}] from a "Files:" line Slack adds after the text


@dataclass
class Result:
    answers: dict = field(default_factory=dict)    # label -> parsed answer
    raw: dict = field(default_factory=dict)        # label -> the tool's text
    errors: dict = field(default_factory=dict)     # label -> ReadError (slack_error | ratelimited | unreadable | no_tool)
    tokens: int = 0
    cost: float = 0.0
    retried: str = ""      # why the run was made a second time (a garbled own-message search), else ""


# ---------- read-only rules ----------

def short_name(name: str) -> str:
    return name.rsplit("__", 1)[-1] if name.startswith("mcp__") else name


def is_write_tool(short: str) -> bool:
    return short in WRITE_TOOLS or (short not in READ_TOOLS and bool(WRITE_WORDS.search(short)))


def _is_slack_tool(name: str) -> bool:
    return name.startswith("mcp__") and short_name(name).startswith("slack_")


# ---------- the command line ----------

def find_claude() -> str:
    given = os.environ.get(STAND_IN_ENV, "").strip()
    if given:
        return given
    for c in (shutil.which("claude"), os.path.expanduser("~/.local/bin/claude")):
        if c and os.path.exists(c):
            return c
    return "claude"


def run_env() -> dict:
    env = {k: os.environ[k] for k in PASS_ENV if k in os.environ}
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    env.update(RUN_ENV)
    return env


def build_command(claude_path: str, prefix: str, queries) -> list:
    """The ``claude -p`` command for ``queries``. Without a prefix yet, the
    tools are named by a wildcard-free guess, ``DEFAULT_PREFIX``: the run's
    first line says the real one, and a run that had it under another name is
    stopped there and made again with it (:func:`run`)."""
    allowed = list(dict.fromkeys(TOOL_FOR[q.kind] for q in queries))
    if any(is_write_tool(s) for s in allowed):
        raise ValueError("a write tool in the allowed list")
    denied = [s for s in WRITE_TOOLS + UNUSED_TOOLS + sorted(READ_TOOLS) if s not in allowed]
    lines = [f"Make these {len(queries)} tool calls:"]
    for i, q in enumerate(queries, 1):
        lines.append(f"{i}. {TOOL_FOR[q.kind]} {json.dumps(q.args, separators=(',', ':'))}")
    return [claude_path, "-p", "--model", "haiku", "--tools", "", "--setting-sources", "",
            "--settings", json.dumps(SETTINGS), "--permission-mode", "dontAsk",
            "--max-turns", "1", "--no-session-persistence", "--output-format", "stream-json",
            "--verbose",
            "--allowedTools", ",".join(prefix + s for s in allowed),
            "--disallowedTools", ",".join(prefix + s for s in dict.fromkeys(denied)),
            "--system-prompt", SYSTEM_PROMPT, "\n".join(lines)]


# ---------- reading the run's output ----------

def _events(lines) -> list:
    out = []
    for line in lines:
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def tool_result_text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")


def _final_error(final) -> str:
    if not final or final.get("subtype") == "error_max_turns":
        return ""   # expected: the run stops after Haiku's calls
    if final.get("is_error") or final.get("subtype") not in (None, "success"):
        return str(final.get("result") or final.get("subtype") or "unknown error")[:400]
    return ""


def prefix_of(init: dict) -> str:
    hits = sorted({n[: -len(READ_CHANNEL)] for n in init.get("tools") or []
                   if n.startswith("mcp__") and n.endswith("__" + READ_CHANNEL)})
    return hits[0] if len(hits) == 1 else ""


def _not_connected(init: dict) -> ReadError:
    servers = init.get("mcp_servers") or []
    slack = [s for s in servers if "slack" in str(s.get("name") or "").lower()]
    if any(str(s.get("status")) == "needs-auth" for s in slack):
        return ReadError("Claude's Slack connector is not signed in. Sign in to Slack in claude.ai, "
                         "Settings, Connectors.", "not_signed_in")
    names = ", ".join(f"{s.get('name')}: {s.get('status')}" for s in servers) or "none"
    return ReadError("Claude has no Slack connector (connectors: " + names + "). Connect Slack in "
                     "claude.ai, Settings, Connectors, with the account Claude Code signs in with.",
                     "not_connected")


def _norm(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (list, dict)):
        return json.dumps(v, sort_keys=True)
    return str(v)


def _same_args(planned: dict, made: dict) -> bool:
    return set(planned) == set(made) and all(_norm(planned[k]) == _norm(made[k]) for k in planned)


def _is_init(e) -> bool:
    return isinstance(e, dict) and e.get("type") == "system" and e.get("subtype") == "init"


def check_init(init: dict, queries=(), used: str = DEFAULT_PREFIX) -> str:
    """The run's Slack tool prefix, from its first line, or ReadError when
    the run must not go on: its Slack tools have another prefix than the
    command named (``used``: its write tools were not refused by name;
    ``new_prefix``, with the prefix seen), it has a Slack write tool
    (``write_tool``), or it lacks a read tool ``queries`` need (not connected).
    :func:`run` calls it on the run's first line, as it arrives, and stops the
    run there: the model has not been called yet, so no tool can have run and
    nothing is paid for."""
    tools = set(init.get("tools") or [])
    seen = prefix_of(init)
    if seen and seen != used:
        raise ReadError(f"Claude's Slack tools are named {seen}…, not {used}…; the run was stopped "
                        "before it began and the next one names them right", "new_prefix", prefix=seen)
    writes = sorted(t for t in tools if _is_slack_tool(t) and is_write_tool(short_name(t)))
    if writes:
        raise ReadError("the Claude run had Slack write tools, which must be refused: " + ", ".join(writes),
                        "write_tool", prefix=used)
    missing = [q for q in queries if used + TOOL_FOR[q.kind] not in tools]
    # An optional read's tool may be absent from a connected Slack (that read then
    # fails alone, ``no_tool``); with no Slack tool and no connected Slack server
    # in the run, it is the connector that is absent, as for any other read.
    connected = any(t.startswith(used) for t in tools) or any(
        "slack" in str(s.get("name") or "").lower() and str(s.get("status")) == "connected"
        for s in init.get("mcp_servers") or [] if isinstance(s, dict))
    if any(q.kind not in OPTIONAL_KINDS for q in missing) or (missing and not connected):
        e = _not_connected(init)
        e.prefix = used
        raise e
    return used


_OWN_SEARCH = re.compile(r"(?<![-\w])from:\s*<?@?[UW][A-Z0-9]{6,}>?")


def _own_search(args) -> bool:
    """A search for one person's own messages (``from:<@U…>`` in its filters or query)."""
    if not isinstance(args, dict):
        return False
    return any(_OWN_SEARCH.search(str(args.get(k) or "")) for k in ("filters", "query"))


def read_stream(lines, queries, prefix: str) -> tuple[Result, str]:
    """(what the planned calls found, the tool prefix the run had). Raises ReadError."""
    events = _events(lines)
    init = next((e for e in events if _is_init(e)), None)
    final = next((e for e in reversed(events) if e.get("type") == "result"), None)
    usage = (final or {}).get("usage") or {}
    tokens = sum(int(usage.get(k) or 0) for k in (
        "input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"
    ))
    cost = float((final or {}).get("total_cost_usd") or 0)
    if init is None:
        why = _final_error(final)
        if re.search(r"log ?in|logged in|auth", why, re.I):
            raise ReadError(f"Claude is not signed in ({why})", "not_signed_in", tokens=tokens, cost=cost)
        raise ReadError(why or "Claude did not start (no first line in its output)", tokens=tokens, cost=cost)
    found = check_init(init, queries, prefix or DEFAULT_PREFIX)
    res = Result(tokens=tokens, cost=cost)
    tools = set(init.get("tools") or [])
    for q in queries:
        if q.kind in OPTIONAL_KINDS and found + TOOL_FOR[q.kind] not in tools:
            res.errors[q.label] = ReadError(
                f"Claude's Slack connector has no {TOOL_FOR[q.kind]} tool", "no_tool")
    calls, unplanned, left = {}, [], [q for q in queries if q.label not in res.errors]
    garbled = []        # unplanned calls that are a search for the person's own messages
    for e in events:
        if e.get("type") != "assistant":
            continue
        for c in (e.get("message") or {}).get("content") or []:
            if not isinstance(c, dict) or c.get("type") != "tool_use":
                continue
            q = next((q for q in left if found + TOOL_FOR[q.kind] == c.get("name")
                      and _same_args(q.args, c.get("input") or {})), None)
            if q is None:
                unplanned.append(f"{c.get('name')} {json.dumps(c.get('input'))}")
                if c.get("name") == found + TOOL_FOR["search"] and _own_search(c.get("input") or {}):
                    garbled.append(c)
            else:
                left.remove(q)
                calls[c.get("id")] = q
    if unplanned:
        e = ReadError("Haiku made calls it was not asked for: " + "; ".join(unplanned)[:400],
                      "unplanned_call", tokens=tokens, cost=cost)
        e.garbled_own_search = bool(garbled) and len(garbled) == len(unplanned) and any(
            q.kind == "search" and _own_search(q.args) for q in left)
        raise e
    for e in events:
        content = (e.get("message") or {}).get("content") if e.get("type") == "user" else None
        for c in content if isinstance(content, list) else ():
            if not isinstance(c, dict) or c.get("type") != "tool_result":
                continue
            q = calls.get(c.get("tool_use_id"))
            if q is None:
                continue
            raw = tool_result_text(c.get("content"))
            res.raw[q.label] = raw
            # One read that failed (a deleted thread, a canvas in an unknown
            # layout) is that read's error, not the run's: the caller decides.
            if c.get("is_error") or _refused_answer(raw):
                limited = bool(RATE_LIMITED.search(raw[:2000]))
                res.errors[q.label] = ReadError(
                    f"Slack asked to slow down ({q.label}): {raw[:300]}" if limited
                    else f"the Slack read {q.label} failed: {raw[:300]}",
                    "ratelimited" if limited else "slack_error", raw)
                continue
            try:
                res.answers[q.label] = PARSE[q.kind](raw)
            except ParseError as err:
                res.errors[q.label] = ReadError(
                    f"Slack answered {q.label} in a form the hub cannot read: {err}", "unreadable", raw)
    missing = [q.label for q in queries if q.label not in res.answers and q.label not in res.errors]
    if missing:
        why = _final_error(final)
        raise ReadError("these Slack reads got no answer: " + ", ".join(missing) + (f" ({why})" if why else ""),
                        tokens=tokens, cost=cost)
    return res, found


# Slack's answer to a read it turned down for now: its error codes, or the
# HTTP 429 the connector passes on. Not a failure of the source (#464).
RATE_LIMITED = re.compile(r"\b(?:rate_?limited|ratelimit(?:ed)?|too many requests)\b|\b429\b", re.I)


def _refused_answer(raw: str) -> bool:
    """An answer that is Slack's error, not a result, though the call was not
    marked failed: {"ok": false, "error": ...} or {"error": "ratelimited"}."""
    try:
        data = json.loads(raw)
    except ValueError:
        return bool(RATE_LIMITED.match(raw.strip())) and len(raw) < 500
    return (isinstance(data, dict) and isinstance(data.get("error"), str)
            and (data.get("ok") is False or len(data) <= 2) and not any(
                isinstance(data.get(k), str) for k in ("messages", "results", "result")))


def run(queries, prefix: str) -> tuple[Result, str]:
    """Make ``queries`` in one run. Returns (result, tool prefix). Raises
    ReadError (with ``prefix`` when the run showed it). A run whose Slack
    tools have another prefix is stopped at its first line and made again,
    once, with that prefix, so its write tools are refused by their names."""
    if not queries:
        return Result(), prefix
    if not experimental.enabled():
        # #436: the last door: no Claude run reads Slack while Experimental is off.
        raise ReadError(experimental.REFUSAL, OFF, prefix=prefix)
    if not agent_switch.is_on("claude"):
        # #445: Claude switched off in Settings: no Claude run, nothing changes.
        raise ReadError("Claude is off in Settings, so Slack is not read.", OFF, prefix=prefix)
    try:
        return _run_garbled_once_more(queries, prefix or DEFAULT_PREFIX)
    except ReadError as e:
        if e.code != "new_prefix":
            raise
        seen = e.prefix
    try:
        return _run_garbled_once_more(queries, seen)
    except ReadError as e:
        e.prefix = e.prefix or seen
        raise


def _run_garbled_once_more(queries, prefix: str) -> tuple[Result, str]:
    """One run; made once more when Haiku garbled the search for the person's own
    messages (it called the search with other arguments than planned, and made
    no other unplanned call), as Slack Man's watcher does for its thread
    search (its #7). Haiku is never given the answers, so a second run is safe;
    its cost is added to the first one's. A second failure fails the read as
    before, its reason starting "second try failed too"."""
    try:
        return _run_once(queries, prefix)
    except ReadError as e:
        if e.code != "unplanned_call" or not getattr(e, "garbled_own_search", False):
            raise
        first = e
    try:
        res, found = _run_once(queries, prefix)
    except ReadError as e:
        e.args = (f"second try failed too: {e}",)
        e.tokens, e.cost = e.tokens + first.tokens, e.cost + first.cost
        raise
    res.tokens += first.tokens
    res.cost += first.cost
    res.retried = str(first)[:300]
    return res, found


def _kill(p) -> None:
    """Stops the run and everything it started (its own process group): a
    child still holding its output must not keep the read waiting."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        try:
            p.kill()
        except OSError:
            pass


def _stream(cmd: list, env: dict, on_init) -> tuple[list, str]:
    """Runs ``cmd`` and returns (its stdout lines, the tail of its stderr).
    ``on_init`` sees the run's first line as it arrives and may raise
    ReadError: the run is stopped there, before the model's first reply."""
    cwd = os.path.join(tempfile.gettempdir(), "ensemble-slack-reader")
    os.makedirs(cwd, exist_ok=True)
    lines, timed_out = [], []
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as err_file:
        try:
            p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=err_file,
                                 text=True, errors="replace", stdin=subprocess.DEVNULL,
                                 start_new_session=True)
        except OSError as e:
            raise ReadError(f"could not start Claude: {e}")

        def stop():
            timed_out.append(True)
            _kill(p)
        timer = threading.Timer(TIMEOUT_S, stop)
        timer.start()
        try:
            checked = False
            for line in p.stdout:
                lines.append(line)
                if not checked and line.lstrip().startswith("{"):
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if _is_init(ev):
                        checked = True
                        try:
                            on_init(ev)
                        except ReadError:
                            # Stopped before the model's first reply: nothing ran.
                            _kill(p)
                            p.wait()
                            raise
            p.wait()
        finally:
            timer.cancel()
            _kill(p)        # the run, if still there, and anything it left behind
            p.wait()
        if timed_out:
            raise ReadError(f"the Claude run took longer than {TIMEOUT_S} s and was stopped", "timeout",
                            raw="".join(lines))
        err_file.seek(0)
        stderr = err_file.read()
    return lines, " | ".join((stderr or "").strip().splitlines()[-2:])


def _run_once(queries, used: str) -> tuple[Result, str]:
    cmd = build_command(find_claude(), used, queries)
    lines, tail = _stream(cmd, run_env(), lambda ev: check_init(ev, queries, used))
    try:
        return read_stream(lines, queries, used)
    except ReadError as e:
        if tail and e.code == "error":
            e.args = (f"{e} (Claude said: {tail[:200]})",)
        raise


# ---------- a write run (#434, step 2) ----------
#
# One Slack write, made only after the person's click, in a run of its own:
# the one write tool it needs is allowed, every other Slack tool (the read
# tools too) is refused by name, and a PreToolUse hook (slack_guard.py) lets
# the call through only with the approved values, once. The write tools'
# parameter names are not published, so unlike a read the prompt gives the
# values and Haiku names them; the guard checks values, not names.

SEND = "slack_send_message"
CREATE_CANVAS = "slack_create_canvas"
UPDATE_CANVAS = "slack_update_canvas"
WRITE_FOR = (SEND, CREATE_CANVAS, UPDATE_CANVAS)
# The options (one lowercase word) a write may carry besides the approved values.
OPTIONS = {UPDATE_CANVAS: ("replace",)}
GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "slack_guard.py")
EXPECT_ENV = "ENSEMBLE_SLACK_EXPECT"
WRITE_PROMPT = (
    "You make one Slack call for a script. In your first and only reply, make exactly the one tool "
    "call the user message names, with exactly the values it gives, character for character, under "
    "the tool's own parameter names. Leave every other parameter out. Do not write any text.")


@dataclass
class Write:
    """One approved write. ``tool``: one of ``WRITE_FOR``."""
    tool: str
    text: str                # the message, or the canvas content (Markdown)
    channel: str = ""        # send: the channel id
    thread_ts: str = ""      # send: the thread's parent message time (a reply)
    canvas_id: str = ""      # update: the canvas
    section_id: str = ""     # update: the one section replaced ("" = the whole canvas)
    title: str = ""          # create: the canvas title

    def values(self) -> dict:
        return {"text": self.text, "channel": self.channel, "thread": self.thread_ts,
                "canvas": self.canvas_id, "section": self.section_id, "title": self.title}


@dataclass
class Sent:
    raw: str = ""
    ts: str = ""
    link: str = ""
    canvas_id: str = ""
    guarded: bool = False    # the guard saw and let the call through
    cost: float = 0.0


def write_prompt(call: Write) -> str:
    if call.tool == SEND:
        where = (f"as a reply in the thread of the message whose time is {call.thread_ts}, not broadcast "
                 "to the channel" if call.thread_ts else "as a new message in the channel, not in a thread")
        vals = {"channel": call.channel, **({"thread_ts": call.thread_ts} if call.thread_ts else {}),
                "text": call.text}
        what = f"post this message to the channel {call.channel}, {where}"
    elif call.tool == CREATE_CANVAS:
        vals = {"title": call.title, "content": call.text}
        what = "create a canvas with this title and this content (Markdown)"
    else:
        part = f"the section whose id is {call.section_id}" if call.section_id else "its whole content"
        vals = {"canvas_id": call.canvas_id, **({"section_id": call.section_id} if call.section_id else {}),
                "action": "replace", "content": call.text}
        what = f"in the canvas {call.canvas_id}, replace {part} with this content (Markdown)"
    return f"Make this 1 tool call: {call.tool}: {what}. Values: {json.dumps(vals, ensure_ascii=False)}"


def build_write_command(claude_path: str, prefix: str, call: Write) -> list:
    if call.tool not in WRITE_FOR:
        raise ValueError(f"not a write this step makes: {call.tool}")
    denied = [s for s in WRITE_TOOLS + UNUSED_TOOLS + sorted(READ_TOOLS) if s != call.tool]
    guard = f"{shlex.quote(sys.executable)} {shlex.quote(GUARD)}"
    settings = {**SETTINGS, "hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": guard, "timeout": 20}]}]}}
    return [claude_path, "-p", "--model", "haiku", "--tools", "", "--setting-sources", "",
            "--settings", json.dumps(settings), "--permission-mode", "dontAsk",
            "--max-turns", "1", "--no-session-persistence", "--output-format", "stream-json",
            "--verbose",
            "--allowedTools", prefix + call.tool,
            "--disallowedTools", ",".join(prefix + s for s in dict.fromkeys(denied)),
            "--system-prompt", WRITE_PROMPT, write_prompt(call)]


def _prefix_for(init: dict, short: str) -> str:
    hits = sorted({n[: -len(short)] for n in init.get("tools") or []
                   if n.startswith("mcp__") and n.endswith("__" + short)})
    return hits[0] if len(hits) == 1 else ""


def check_write_init(init: dict, call: Write, used: str = DEFAULT_PREFIX) -> str:
    """Like :func:`check_init`, for a write run: the tools have the prefix the
    command named, the one write tool is there, and no other Slack write tool is."""
    tools = set(init.get("tools") or [])
    seen = _prefix_for(init, call.tool) or prefix_of(init)
    if seen and seen != used:
        raise ReadError(f"Claude's Slack tools are named {seen}…, not {used}…; the run was stopped "
                        "before it began and the next one names them right", "new_prefix", prefix=seen)
    others = sorted(t for t in tools if _is_slack_tool(t) and t != used + call.tool
                    and (is_write_tool(short_name(t)) or short_name(t) in READ_TOOLS))
    if others:
        raise ReadError("the Claude run had Slack tools besides the one write it may make: "
                        + ", ".join(others), "write_tool", prefix=used)
    if used + call.tool not in tools:
        e = _not_connected(init)
        e.prefix = used
        raise e
    return used


_PERMALINK = re.compile(r"https://[a-z0-9.-]+\.slack\.com/archives/[CGD][A-Z0-9]{8,}/p\d{16}(?:\?[^\s\"'<>)\\]*)?",
                        re.I)
_DOC_LINK = re.compile(r"https://[a-z0-9.-]+\.slack\.com/docs/T[A-Z0-9]+/(F[A-Z0-9]{8,})", re.I)
_TS_FIELD = re.compile(r"\"(?:ts|message_ts)\"\s*:\s*\"(\d{9,11}\.\d{6})\"")
_CANVAS_FIELD = re.compile(r"\"(?:canvas_id|file_id|id)\"\s*:\s*\"(F[A-Z0-9]{8,})\"")


def sent_of(raw: str) -> Sent:
    """What a write's answer says: the message's link and time, or the canvas's id and link."""
    out = Sent(raw=raw)
    m = _PERMALINK.search(raw)
    if m:
        out.link = m.group(0)
        out.ts = m.group(0).split("/p", 1)[1][:16]
        out.ts = out.ts[:10] + "." + out.ts[10:]
    t = _TS_FIELD.search(raw)
    if t and not out.ts:
        out.ts = t.group(1)
    d = _DOC_LINK.search(raw)
    if d:
        out.link = out.link or d.group(0)
        out.canvas_id = d.group(1)
    else:
        c = _CANVAS_FIELD.search(raw)
        out.canvas_id = c.group(1) if c else ""
    return out


def write_stream(lines, call: Write, prefix: str, guarded: bool = False) -> tuple[Sent, str]:
    """(what the one write did, the tool prefix). Raises ReadError: ``refused``
    (the guard or Claude refused the call: nothing was sent), ``no_call``
    (Haiku made none: nothing was sent), ``slack_error`` (Slack refused it),
    ``unsure`` (the call went out but no answer came back, or an answer that
    does not say plainly it was refused: it may have been sent), or a down
    code as for a read."""
    events = _events(lines)
    init = next((e for e in events if _is_init(e)), None)
    final = next((e for e in reversed(events) if e.get("type") == "result"), None)
    if init is None:
        why = _final_error(final)
        if re.search(r"log ?in|logged in|auth", why, re.I):
            raise ReadError(f"Claude is not signed in ({why})", "not_signed_in")
        raise ReadError(why or "Claude did not start (no first line in its output)")
    found = check_write_init(init, call, prefix or DEFAULT_PREFIX)
    uses = [c for e in events if e.get("type") == "assistant"
            for c in (e.get("message") or {}).get("content") or []
            if isinstance(c, dict) and c.get("type") == "tool_use"]
    results = {c.get("tool_use_id"): c for e in events if e.get("type") == "user"
               for c in ((e.get("message") or {}).get("content") or [])
               if isinstance(c, dict) and c.get("type") == "tool_result"}
    mine = [u for u in uses if u.get("name") == found + call.tool]
    ok = [results[u.get("id")] for u in mine if u.get("id") in results and not results[u.get("id")].get("is_error")]
    if len(ok) > 1:
        raise ReadError("more than one Slack write went out in one run", "unsure")
    if ok:
        sent = sent_of(tool_result_text(ok[0].get("content")))
        sent.guarded, sent.cost = guarded, _cost(final)
        if not guarded:
            # Slack took a call the hub's check never saw: what went out was not checked.
            e = ReadError("Slack took the call, but the hub's check did not see it, so what went out was "
                          "not checked. Look in the channel.", "unsure")
            e.sent, e.prefix = sent, found
            raise e
        return sent, found
    if not mine:
        why = _final_error(final)
        others = ", ".join(str(u.get("name")) for u in uses)
        raise ReadError("Claude made no Slack call" + (f" (it tried {others}, refused)" if others else "")
                        + (f": {why}" if why else "") + ". Nothing was sent.", "no_call")
    answered = [results[u.get("id")] for u in mine if u.get("id") in results]
    if not answered:
        if guarded:
            raise ReadError("the call went out but no answer came back: it may have been sent. Look in "
                            "the channel before sending again.", "unsure")
        raise ReadError("Claude's call got no answer. Nothing was sent.", "no_call")
    text = tool_result_text(answered[-1].get("content"))
    if "Refused by the hub" in text or not guarded:
        raise ReadError(_flat(text)[:300] or "the call was refused. Nothing was sent.", "refused", text)
    if SLACK_REFUSED.search(text):
        raise ReadError("Slack refused it: " + _flat(text)[:300], "slack_error", text)
    # An error after the guard let the call through that does not say Slack
    # turned it down (a connector timeout, a lost connection): it may be in Slack.
    raise ReadError("the call went out and came back with an error (" + _flat(text)[:200]
                    + "): it may have been sent. Look in the channel before sending again.", "unsure", text)


# The errors that say Slack (or the connector, before calling Slack) turned
# the call down, so nothing was posted: Slack's own error codes for a write
# it refuses, and a call whose arguments did not validate. Any other error
# after the call went out is "Maybe sent".
SLACK_REFUSED = re.compile(
    r"\b(?:channel_not_found|not_in_channel|is_archived|msg_too_long|no_text|invalid_auth|not_authed"
    r"|missing_scope|restricted_action|access_denied|invalid_arguments|invalid_blocks|invalid_channel"
    r"|canvas_not_found|section_not_found|canvas_disabled|permission_denied|account_inactive"
    r"|token_revoked|cannot_reply_to_message|thread_not_found|message_not_found|too_many_attachments"
    r"|rate_limited|ratelimited)\b|input validation error|invalid_params|-32602", re.I)


def _cost(final) -> float:
    try:
        return float((final or {}).get("total_cost_usd") or 0)
    except (TypeError, ValueError):
        return 0.0


def _flat(text: str) -> str:
    return " ".join(str(text or "").split())


def write(call: Write, prefix: str) -> tuple[Sent, str]:
    """Make one approved write. Returns (what it did, tool prefix); raises
    ReadError. A run whose tools have another prefix is stopped at its first
    line and made again, once, with that prefix."""
    if not experimental.enabled():
        # #436: the last door: no write reaches Slack while Experimental is off.
        raise ReadError(experimental.REFUSAL + " Nothing was sent.", OFF, prefix=prefix)
    try:
        return _write_once(call, prefix or DEFAULT_PREFIX)
    except ReadError as e:
        if e.code != "new_prefix":
            raise
        seen = e.prefix
    try:
        return _write_once(call, seen)
    except ReadError as e:
        e.prefix = e.prefix or seen
        raise


def _write_once(call: Write, used: str) -> tuple[Sent, str]:
    with tempfile.TemporaryDirectory(prefix="ensemble-slack-write-") as d:
        expect, marker = os.path.join(d, "expect.json"), os.path.join(d, "sent")
        with open(expect, "w", encoding="utf-8") as f:
            json.dump({"tool": used + call.tool, "values": call.values(), "marker": marker,
                       "options": list(OPTIONS.get(call.tool, ())),
                       # #434: the guard asks the switch again right before the call.
                       "switch": {"file": experimental.switch_file(), "key": experimental.SETTING}}, f)
        env = {**run_env(), EXPECT_ENV: expect}
        cmd = build_write_command(find_claude(), used, call)
        try:
            lines, tail = _stream(cmd, env, lambda ev: check_write_init(ev, call, used))
        except ReadError as e:
            if os.path.exists(marker):
                raise _maybe(e, "the run failed after its call went out") from None
            raise
        guarded = os.path.exists(marker)
    try:
        return write_stream(lines, call, used, guarded)
    except ReadError as e:
        if tail and e.code == "error":
            e.args = (f"{e} (Claude said: {tail[:200]})",)
        if guarded and e.code not in ("unsure", "slack_error"):
            # The guard let a call through: whatever the output says, it may have gone out.
            raise _maybe(e, "the call went out but its answer could not be read") from None
        raise
    except Exception as e:      # the output could not be read: a call may have gone out
        raise _maybe(e, "the run's output could not be read") from None


def _maybe(e: ReadError, what: str) -> ReadError:
    out = ReadError(f"{what} ({_flat(str(e))[:200]}): it may have been sent. Look in the channel "
                    "before sending again.", "unsure")
    out.prefix = getattr(e, "prefix", "")
    return out


# ---------- the answers' layouts ----------

def _unwrap(raw: str, key: str) -> tuple[str, dict]:
    try:
        data = json.loads(raw)
    except ValueError:
        raise ParseError(f"answer is not JSON: {raw[:200]!r}")
    if not isinstance(data, dict) or not isinstance(data.get(key), str):
        raise ParseError(f"answer has no {key!r}: {raw[:200]!r}")
    return data[key], data


_NO_MORE = re.compile(r"\bno more\b|\bend of\b|\ball (?:messages|replies)\b", re.I)
_CURSOR = re.compile(r"\bcursor\b[^A-Za-z0-9]{0,6}([A-Za-z0-9+/=_-]{6,})", re.I)


def page_of(data: dict) -> dict:
    """{"next": the cursor of the next page or "", "more": True | False | None}
    from an answer's ``pagination_info``: None when the answer says nothing
    (the caller then counts: a full page may not be all)."""
    info = data.get("pagination_info")
    if info is None:
        info = {k: data[k] for k in ("next_cursor", "cursor", "has_more") if k in data} or None
    if info is None:
        return {"next": "", "more": None}
    if isinstance(info, dict):
        nxt = info.get("next_cursor") or info.get("cursor") or ""
        nxt = nxt if isinstance(nxt, str) else ""
        more = bool(nxt) or bool(info.get("has_more"))
        return {"next": nxt.strip(), "more": more}
    text = str(info)
    m = _CURSOR.search(text)
    if m:
        return {"next": m.group(1), "more": True}
    if not text.strip() or _NO_MORE.search(text):
        return {"next": "", "more": False}
    return {"next": "", "more": True}      # says there is more but names no cursor


_CHANNEL_MSG = re.compile(
    r"^=== Message from (?P<name>.*?) \((?P<uid>[A-Z0-9]+)\) at (?P<time>.*?) ===[ \t]*\n"
    r"Message TS: (?P<ts>\d+\.\d+)[ \t]*\n", re.M)
_CHANNEL_HEAD = re.compile(r"^Channel: (?P<name>.*?) \((?:ID: )?(?P<id>[A-Z0-9]+)\)[ \t]*$", re.M)
# Lines Slack adds after a message's text: reactions, files, a thread's summary
# (with the "> " the connector puts before each line of a message, when it does).
_TRAILER = re.compile(r"(?:\n(?:> ?)?(?:Thread|Reactions|Files?|Replies|Reply count):[^\n]*)+\s*$")
_FILE_ID = re.compile(r"\b(F[A-Z0-9]{8,})\b")
_FILE_NAME = re.compile(r"[^\s,;()\[\]:]+\.(?:png|jpe?g|gif|webp|heic|bmp|tiff?|pdf|mov|mp4)\b", re.I)


def words(text: str) -> str:
    """#465: a message's own words, without the lines Slack adds after them, even
    when there is nothing else (a body that is only "Files: x.png" has no words).
    The parsers keep such a body as it is, for callers that show it. A
    "Context before:"/"Context after:" block (other messages) is cut off too."""
    return _TRAILER.sub("", "\n" + _without_context(str(text or ""))).strip("\n")


_MARK_USER = re.compile(r"<@([UWS][A-Z0-9]+)(?:\|([^>]*))?>")
_MARK_CHANNEL = re.compile(r"<#([CGD][A-Z0-9]+)(?:\|([^>]*))?>")
_MARK_GROUP = re.compile(r"<!subteam\^([A-Z0-9]+)(?:\|([^>]*))?>")
_MARK_DATE = re.compile(r"<!date\^[^|>]*\|([^>]*)>")
_MARK_SPECIAL = re.compile(r"<!(here|channel|everyone)(?:\|[^>]*)?>")
_MARK_LINK = re.compile(r"<((?:https?://|mailto:|slack://|tel:)[^>|\s]*)(?:\|([^>]*))?>", re.I)
_CONNECTOR_QUOTE = re.compile(r"^[ \t]*> ?")


def _link_words(m) -> str:
    url, label = m.group(1), (m.group(2) or "").strip()
    if not label:
        return url
    if url.lower().startswith(("slack://", "mailto:", "tel:")):
        return label            # a person's profile, an address: its words are enough
    bare = re.sub(r"^https?://", "", url, flags=re.I).rstrip("/")
    short = label.rstrip("/")
    cut = short[:-1] if short.endswith("…") else short[:-3] if short.endswith("...") else ""
    if short in (url.rstrip("/"), bare) or (cut and bare.startswith(re.sub(r"^https?://", "", cut))):
        return url              # the label is the address itself (or its start): say it once
    return f"{label} ({url})"


def readable(text: str) -> str:
    """A message as a person reads it, for a hand-off: the connector's "> " before
    every line taken off (a quote inside the message keeps its own), the lines
    Slack adds after it and any context block cut (:func:`words`), and Slack's
    markup made plain: ``<@U1|ana>`` -> ``@ana`` (``<@U1>`` -> ``@U1``),
    ``<url|label>`` -> ``label (url)``, ``<#C1|general>`` -> ``#general``,
    ``<!subteam^S1|@oncall>`` -> ``@oncall``, ``<!here>`` -> ``@here``, and
    ``&amp; &lt; &gt;`` decoded. Routing still reads the message as Slack wrote
    it (ids included); this is only what a PO is shown."""
    lines = _without_context(str(text or "").replace("\r\n", "\n")).split("\n")
    body = [line for line in lines if line.strip()]
    if body and all(_CONNECTOR_QUOTE.match(line) for line in body):
        lines = [_CONNECTOR_QUOTE.sub("", line, count=1) for line in lines]
    out = words("\n".join(lines))
    out = _MARK_USER.sub(lambda m: "@" + ((m.group(2) or "").strip().lstrip("@") or m.group(1)), out)
    out = _MARK_CHANNEL.sub(lambda m: "#" + ((m.group(2) or "").strip().lstrip("#") or m.group(1)), out)
    out = _MARK_GROUP.sub(lambda m: "@" + ((m.group(2) or "").strip().lstrip("@") or m.group(1)), out)
    out = _MARK_DATE.sub(lambda m: m.group(1), out)
    out = _MARK_SPECIAL.sub(lambda m: "@" + m.group(1), out)
    out = _MARK_LINK.sub(_link_words, out)
    return html.unescape(out).strip()


def files_in(body: str) -> tuple:
    """#465: the files a message's "Files:" line names, [{"id", "name"}]. **Its
    layout has not been seen yet** (no Slack connector on the hub machine): a
    file is any Slack file id (F...) on that line, else a file name with a
    known ending (then without an id, so it cannot be opened)."""
    m = _TRAILER.search("\n" + str(body or ""))
    out = []
    for line in (m.group(0) if m else "").splitlines():
        if not re.match(r"\s*Files?:", line):
            continue
        ids, names = _FILE_ID.findall(line), _FILE_NAME.findall(line)
        for i in range(max(len(ids), len(names))):
            out.append({"id": ids[i] if i < len(ids) else "", "name": names[i] if i < len(names) else ""})
    return tuple(out)


def parse_channel(raw: str) -> dict:
    """slack_read_channel (detailed): {"name": channel name, "messages": [Message], oldest first,
    "next", "more"} (:func:`page_of`)."""
    text, data = _unwrap(raw, "messages")
    head = _CHANNEL_HEAD.search(text)
    ms = list(_CHANNEL_MSG.finditer(text))
    if not ms and "=== Message" in text:
        raise ParseError(f"cannot read the messages in {text[:200]!r}")
    out = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
        raw_body = text[m.end():end].strip("\n")
        body = _TRAILER.sub("", raw_body).strip("\n")
        uid = m.group("uid")
        out.append(Message(uid, m.group("name").strip(), m.group("ts"), body,
                           bot=uid == "USLACK" or uid.startswith("B"), files=files_in(raw_body)))
    out.sort(key=lambda x: float(x.ts))
    return {"name": head.group("name").strip().lstrip("#") if head else "", "messages": out, **page_of(data)}


_THREAD_SPLIT = re.compile(r"^(?:=== THREAD PARENT MESSAGE ===|--- Reply \d+ of \d+ ---)[ \t]*\n", re.M)
_THREAD_REPLIES = re.compile(r"\n*^=== THREAD REPLIES \(\d+ total\) ===[ \t]*$", re.M)
_THREAD_FROM = re.compile(
    r"^From: (?P<name>.*?)\s*(?:<[^>]*>)?\s*\((?:ID: )?(?P<uid>[A-Z0-9]+)\)\s*(?P<bot>\[BOT\])?[ \t]*$", re.M)
_THREAD_TS = re.compile(r"^Message TS: (?P<ts>\d+\.\d+)[ \t]*$", re.M)
_THREAD_TIME = re.compile(r"^Time: (?P<time>.*?)[ \t]*$", re.M)


def parse_thread(raw: str) -> dict:
    """slack_read_thread (detailed): {"parent": Message | None, "replies": [Message], oldest first,
    "next", "more"} (:func:`page_of`). On a later page (read with a cursor) the
    first message is not the parent: the caller tells them apart by time."""
    text, data = _unwrap(raw, "messages")
    blocks = _THREAD_SPLIT.split(text)
    if len(blocks) < 2:
        if text.strip():
            raise ParseError(f"cannot read the thread in {text[:200]!r}")
        return {"parent": None, "replies": [], **page_of(data)}
    msgs = []
    for block in blocks[1:]:
        block = _THREAD_REPLIES.split(block)[0]
        fm, tm = _THREAD_FROM.search(block), _THREAD_TS.search(block)
        if not fm or not tm:
            raise ParseError(f"thread message without sender or time: {block[:200]!r}")
        when = _THREAD_TIME.search(block)
        start = max(fm.end(), tm.end(), when.end() if when else 0)
        raw_body = block[start:].strip("\n")
        body = _TRAILER.sub("", raw_body).strip("\n")
        uid = fm.group("uid")
        msgs.append(Message(uid, fm.group("name").strip(), tm.group("ts"), body,
                            bot=bool(fm.group("bot")) or uid == "USLACK" or uid.startswith("B"),
                            files=files_in(raw_body)))
    msgs.sort(key=lambda x: float(x.ts))
    return {"parent": msgs[0], "replies": msgs[1:], **page_of(data)}


_TS = re.compile(r"\b(\d{9,11}\.\d{6})\b")
_CONV = re.compile(r"\b([CGD][A-Z0-9]{8,})\b")
_TITLE = re.compile(r"^(?:#\s+|Title:\s*)(?P<t>\S.*?)\s*$", re.M)
_COMMENTS_AT = re.compile(r"^.*\bcomments?\b.*$", re.M | re.I)


def parse_canvas(raw: str) -> dict:
    """slack_read_canvas: {"title", "threads": [(conversation id, thread ts)]},
    the canvas's comment threads. **Its layout has not been seen yet**
    (#431: no Slack connector on the hub machine): this reads it tolerantly,
    a comment thread being any line, after the first that names comments, that
    holds a conversation id and a message time. An answer that names comments
    but holds no such pair is not guessed at: it fails (``ParseError``), so
    the channel's state says the canvas cannot be read and the hub keeps the
    raw answer to fix this by."""
    try:
        data = json.loads(raw)
    except ValueError:
        data = raw
    if isinstance(data, dict):
        text = "\n".join(v if isinstance(v, str) else json.dumps(v) for v in data.values())
    else:
        text = data if isinstance(data, str) else json.dumps(data)
    tm = _TITLE.search(text)
    head = _COMMENTS_AT.search(text)
    threads = []
    if head:
        for line in text[head.start():].splitlines():
            ts, conv = _TS.search(line), _CONV.search(line)
            if ts and conv and (conv.group(1), ts.group(1)) not in threads:
                threads.append((conv.group(1), ts.group(1)))
        if not threads and not re.search(r"\b(?:no|0)\s+comments?\b", text, re.I):
            raise ParseError("the canvas names comments but no comment thread could be read from it")
    elif text.strip():
        # Not one line names comments: a layout not seen yet. Not taken as "no
        # comments", which would hide every comment on the canvas for good.
        raise ParseError("the canvas answer has no comments part the hub recognises "
                         f"(its comments are not read): {text[:200]!r}")
    return {"title": tm.group("t") if tm else "", "threads": threads}


def _flat_answer(raw: str) -> tuple[str, dict]:
    """(an answer's text whatever its wrapping, its JSON object or {})."""
    try:
        data = json.loads(raw)
    except ValueError:
        data = raw
    if isinstance(data, dict):
        return "\n".join(v if isinstance(v, str) else json.dumps(v) for v in data.values()), data
    return (data if isinstance(data, str) else json.dumps(data)), {}


_UID = r"[UW][A-Z0-9]{6,}"
_USER_ID = re.compile(r"\buser[ _]?id\b\W{0,6}(" + _UID + r")\b", re.I)
_ANY_USER = re.compile(r"\b(" + _UID + r")\b")
_ANSWER_PERMALINK = re.compile(
    r"https://([A-Za-z0-9.-]+)/archives/([CGD][A-Z0-9]{6,})/p(\d{10})(\d{6})(?:\?([^\s)>\]\"]*))?")
_LINK_THREAD = re.compile(r"thread_ts=(\d{9,11}\.\d{6})")
_THREAD_LINE = re.compile(r"\bthread[ _]?ts\b\W{0,6}(\d{9,11}\.\d{6})", re.I)
_NO_HITS = re.compile(r"\b(?:no|0)\s+(?:results?|messages?|matches)\b", re.I)


def parse_profile(raw: str) -> dict:
    """slack_read_user_profile, asked without a user: {"id": the signed-in
    person's Slack user id}. **Its layout has not been seen yet** (no Slack
    connector on the hub machine): the id is the one a "User ID" label names,
    else the only user id in the answer. Two different ids and no label is not
    guessed at: it fails (``ParseError``)."""
    text, _ = _flat_answer(raw)
    m = _USER_ID.search(text)
    if m:
        return {"id": m.group(1)}
    ids = list(dict.fromkeys(_ANY_USER.findall(text)))
    if len(ids) != 1:
        raise ParseError(f"the profile answer names no single user id: {text[:200]!r}")
    return {"id": ids[0]}


_RESULT_HEAD = re.compile(r"^#{2,3} Result\b.*$", re.M)
_HIT_CHANNEL = re.compile(r"^Channel:[ \t]*(?P<name>.*?)[ \t]*\((?:ID: )?(?P<id>[CGD][A-Z0-9]{6,})\)[ \t]*$", re.M)
_HIT_FROM = re.compile(
    r"^From:[ \t]*(?P<name>.*?)\s*(?:<[^>]*>)?\s*\((?:ID: )?(?P<uid>[A-Z0-9]{6,})\)\s*(?P<bot>\[BOT\])?[ \t]*$", re.M)
_HIT_TS = re.compile(r"^Message[ _]?(?:TS|ts):[ \t]*(?P<ts>\d{9,11}\.\d{6})[ \t]*$", re.M)
_HIT_TEXT = re.compile(r"^Text:[ \t]*", re.M)
_HIT_END = re.compile(r"(?:\n[ \t]*-{3,}[ \t]*)+\s*$")
# The search answer can add the messages around a hit after its text ("Context
# before:" / "Context after:", one "- From: ..." item per message). They are other
# messages, not this one: everything from the first such line on is cut off. Only
# a line followed by a "- From:" item is the connector's: a person who writes
# "Context before: ..." in their own message keeps their words.
_HIT_CONTEXT = re.compile(r"^[ \t]*Context (?:before|after)[ \t]*:[ \t]*\n(?:[ \t]*\n)*[ \t]*- From:",
                          re.M | re.I)


def _without_context(text: str) -> str:
    m = _HIT_CONTEXT.search(text)
    return text[:m.start()].rstrip() if m else text


def _hit_block(block: str) -> dict | None:
    """One "### Result" block of a search answer, or None when it names no message."""
    # The messages around the hit are not the hit: drop a context block, wherever
    # it stands (after the text, as seen, or before the Text line).
    tm = _HIT_TEXT.search(block)
    ctx = _HIT_CONTEXT.search(block)
    if ctx and tm and ctx.start() < tm.start():
        block = block[:ctx.start()] + block[tm.start():]
    block = _without_context(block)
    link = _ANSWER_PERMALINK.search(block)
    chan, frm, tsm = _HIT_CHANNEL.search(block), _HIT_FROM.search(block), _HIT_TS.search(block)
    if link:
        t = _LINK_THREAD.search(link.group(5) or "")
        hit = {"channel_id": link.group(2), "ts": f"{link.group(3)}.{link.group(4)}",
               "thread_ts": t.group(1) if t else "", "workspace": link.group(1)}
    elif chan and tsm:
        t = _THREAD_LINE.search(block)
        hit = {"channel_id": chan.group("id"), "ts": tsm.group("ts"),
               "thread_ts": t.group(1) if t else "", "workspace": ""}
    else:
        return None
    if frm:
        uid = frm.group("uid")
        hit.update(author_id=uid, author=frm.group("name").strip(),
                   bot=bool(frm.group("bot")) or uid in ("USLACK", "USLACKBOT") or uid.startswith("B"))
    else:
        who = _ANY_USER.findall(block[:link.start()] if link else block)
        hit.update(author_id=who[-1] if who else "", author="", bot=False)
    hit["channel"] = chan.group("name").strip() if chan else ""
    tm = _HIT_TEXT.search(block)
    raw_text = _HIT_END.sub("", block[tm.end():]).strip("\n") if tm else ""
    hit["text"] = _TRAILER.sub("", raw_text).strip() if tm else ""
    hit["has_text"] = bool(tm)
    hit["files"] = list(files_in(raw_text))
    return hit


def parse_search(raw: str) -> dict:
    """slack_search_public_and_private: {"hits": [{"channel_id", "ts",
    "thread_ts", "workspace", "author_id", "author", "bot", "channel" (its
    name), "text", "has_text"}], "next", "more"}. The layout (recorded on a
    real workspace, #439): "### Result i of N" blocks with Channel, From,
    Time, Message_ts, Permalink and Text lines. A hit is read from its
    permalink, which holds the conversation, the message time and, for a
    reply, its thread; without one, from its Channel and Message_ts lines.
    An answer without result blocks is read from its permalinks alone, else
    from any block naming a conversation id and a message time. An answer
    with text but no hit and no "no results" is not taken as empty: it fails
    (``ParseError``)."""
    text, data = _flat_answer(raw)
    hits = []
    heads = list(_RESULT_HEAD.finditer(text))
    for i, h in enumerate(heads):
        hit = _hit_block(text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)])
        if hit:
            hits.append(hit)
    if not heads:
        at = 0
        for m in _ANSWER_PERMALINK.finditer(text):
            t = _LINK_THREAD.search(m.group(5) or "")
            who = _ANY_USER.findall(text[at:m.start()])
            hits.append({"channel_id": m.group(2), "ts": f"{m.group(3)}.{m.group(4)}",
                         "thread_ts": t.group(1) if t else "", "workspace": m.group(1),
                         "author_id": who[-1] if who else "", "author": "", "bot": False,
                         "channel": "", "text": "", "has_text": False})
            at = m.end()
    if not hits and not heads:
        for block in re.split(r"\n\s*\n|^(?:===|---|###).*$", text, flags=re.M):
            conv, ts = _CONV.search(block), _TS.search(block)
            if conv and ts:
                t, who = _THREAD_LINE.search(block), _ANY_USER.search(block)
                hits.append({"channel_id": conv.group(1), "ts": ts.group(1),
                             "thread_ts": t.group(1) if t else "", "workspace": "",
                             "author_id": who.group(1) if who else "", "author": "", "bot": False,
                             "channel": "", "text": "", "has_text": False})
    if not hits and text.strip() and not _NO_HITS.search(text) and data.get("results") != "":
        raise ParseError(f"the search answer has no hit the hub recognises: {text[:200]!r}")
    return {"hits": hits, **page_of(data)}


PARSE = {"channel": parse_channel, "thread": parse_thread, "canvas": parse_canvas,
         "profile": parse_profile, "search": parse_search}


def link_for(workspace: str, channel_id: str, ts: str, thread_ts: str = "") -> str:
    """A message's link built the way Slack builds them; "" without a workspace."""
    if not workspace or not ts:
        return ""
    url = f"https://{workspace}/archives/{channel_id}/p{ts.replace('.', '')}"
    if thread_ts and thread_ts != ts:
        url += f"?thread_ts={thread_ts}&cid={channel_id}"
    return url

"""Services: built-in helpers that check something on a schedule (#437, P482 step 2).

A Service ships with the hub and is switched on in Hub Settings › Experimental.
It is an initiative of its own (a documents project whose ``project.json``
says ``"service": "<name>"``) with a PO chat, shown under *Services* in the left
panel and never among the projects. Everything here asks
``experimental.enabled()`` first: while it says no there is no list, no check
and no wake.

**Where things live.**

- The code, in the repo: ``services/<name>/`` holds ``service.json`` (title,
  description, schedule), ``check.py`` (``def check(ctx)``), ``PO.md`` (what
  its PO is told), ``HOW.md`` (a short "how it works") and ``icon.svg``. A hub
  update replaces these and nothing else.
- The person's setup: ``<state dir>/services/<name>/`` (``~/.ensemble``). The
  check owns that folder (its lists, its own state). The hub keeps its own
  files under ``_hub/`` there: ``state.json`` (on, the last start and check,
  failures in a row, down), ``usage.json`` (checks, tokens and cost per day),
  ``checks.jsonl`` (one line per check) and ``queue.json`` (wakes not yet
  typed). ``schedule.json`` in the setup, when there, overrides the
  manifest's schedule keys.

**The schedule.** ``everyS`` inside the working hours (``hours``: ISO
``days`` 1-7, ``from`` and ``to`` as ``HH:MM`` local time; none means always
inside), ``outsideEveryS`` outside them. Only the last start is kept: a check
is due when that many seconds have passed since it, so a computer that slept
gets one catch-up check, never a burst. One check of a Service at a time.

**A check.** ``check(ctx)`` is plain code. ``ctx`` gives ``name``, ``dir``
(the setup), ``now``, ``in_hours``, ``log(text)``, ``projects()`` (the other
initiatives: id, name, key) and ``model(prompt, system=, timeout=,
extra_args=)``: one short ``claude -p --model haiku`` run a check, its tokens
and cost recorded. It returns ``None`` (nothing found) or a dict:
``handoffs`` (messages for other initiatives' POs: ``to`` an id, key or name,
``text``, and optionally ``who``, ``where``, ``url``, ``key``), and ``ask``
(something only the Service's PO can decide: one ``[service]`` line wakes it).
A check that raises, or returns ``{"ok": False, "error": ...}``, failed.

**A hand-off** is a row in the other PO's chat drawn by #431's Slack row code
(``noticeKind`` ``slack``, with ``slack.service``): who, where, an Open link
for an https URL. That PO is told with one ``[service]`` line when idle.

**Down and up.** ``DOWN_AFTER`` failed checks in a row post one notice to the
Service's chat; the first ok check after that posts one more. Neither wakes
its PO.

Known limits: a check that hangs holds that Service's next checks until it
returns (the model run has its own timeout and is killed with its process
group). Wakes for a PO that is stopped wait in the queue for ``MAX_AGE_S``.
A switch-off (of the Service or of Experimental) at the very moment a held
``[service]`` line is being written can let that one line through: the last
check is made just before the terminal write, which takes no Services lock
(the same limit as #436's Slack lines).

**Held lines.** A ``[service]`` line is registered with its Service's name
(``_lines.json``, keyed by the line's hash) before it is typed. The terminal
write asks ``line_ok``: a line held while a menu was open, or for an agent
being handed over, is dropped once its Service is off or gone.

Bound to the dashboard module like ``slack_channel``: nothing here reads
``_d`` at import time.
"""
from __future__ import annotations

import copies
import importlib.util
import json
import os
import re
import signal
import subprocess
import tempfile
import changes
import threading
import time
from pathlib import Path
from urllib.parse import quote

import agent_switch
import experimental
import hub_links

_d = None   # the dashboard module, set by bind()

REPO = Path(__file__).resolve().parent
# Where shipped Services are: each a folder with a service.json. Tests add
# tests/services to it.
SERVICE_DIRS = [REPO / "services"]

DOWN_AFTER = 3              # failed checks in a row before the down notice
TICK_S = 5                  # how often the scheduler looks
MIN_EVERY_S = 10            # the shortest interval a manifest may ask for
DEFAULT_EVERY_S = 300
MAX_AGE_S = 24 * 3600       # a wake for a stopped PO is kept this long
MODEL_TIMEOUT_S = 90
EXTRA_RUNS = ("filter", "lookup")   # #465: a check's extra cheap runs, one of each at most
KEEP_DAYS = 60
LOG_MAX_BYTES = 1_000_000
TEXT_MAX = 4000
SENDER = "ensemble"
PREFIX = "[service] "
NOTICE = "slack"            # #431's row code draws a Service's rows (slack.service set)
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

_LOCK = copies.RLock("services")       # the hub's files of every Service
_RUN_LOCK = copies.Lock("service checks")
_RUNNING: set[str] = set()      # Services whose check is running now
copies.share("service_hub.running", _RUN_LOCK, _RUNNING, own=True)
_LAST_TICK = 0.0
_MODULES: dict = {}             # check.py loaded, by path: (mtime, module)


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


def _log(msg: str) -> None:
    try:
        print(f"[{time.strftime('%H:%M:%S')}] services: {msg}", flush=True)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# The shipped Services (the repo)
# ---------------------------------------------------------------------------

def _read_json(path: Path, default):
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def _clean_schedule(raw: dict, base: dict | None = None) -> dict:
    out = dict(base or {"everyS": DEFAULT_EVERY_S, "outsideEveryS": None, "hours": None})
    for k in ("everyS", "outsideEveryS"):
        if k in raw:
            v = raw[k]
            out[k] = max(MIN_EVERY_S, int(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    if out["everyS"] is None:
        out["everyS"] = DEFAULT_EVERY_S
    if "hours" in raw:
        h = raw["hours"]
        out["hours"] = None
        if isinstance(h, dict) and _HHMM.match(str(h.get("from") or "")) and _HHMM.match(str(h.get("to") or "")):
            days = [d for d in (h.get("days") or [1, 2, 3, 4, 5]) if isinstance(d, int) and 1 <= d <= 7]
            out["hours"] = {"days": sorted(set(days)) or [1, 2, 3, 4, 5], "from": h["from"], "to": h["to"]}
    return out


def manifests() -> dict[str, dict]:
    """The Services this hub ships, by name, read from the repo each time."""
    out: dict[str, dict] = {}
    for base in SERVICE_DIRS:
        try:
            dirs = sorted(p for p in Path(base).iterdir() if p.is_dir())
        except OSError:
            continue
        for d in dirs:
            if not NAME_RE.match(d.name) or d.name in out or not (d / "check.py").is_file():
                continue
            m = _read_json(d / "service.json", {})
            if not m.get("title"):
                continue
            try:
                icon = (d / "icon.svg").read_text(encoding="utf-8")
            except OSError:
                icon = ""
            out[d.name] = {"name": d.name, "title": str(m["title"])[:60],
                           "description": str(m.get("description") or "")[:300],
                           "schedule": _clean_schedule(m.get("schedule") or {}),
                           "icon": icon if icon.lstrip().startswith("<svg") else "", "code": d}
    return out


def manifest(name: str) -> dict | None:
    return manifests().get(name) if isinstance(name, str) else None


def _text_of(m: dict, fname: str) -> str:
    try:
        return (m["code"] / fname).read_text(encoding="utf-8")
    except OSError:
        return ""


def po_text(m: dict) -> str:
    return _text_of(m, "PO.md").strip()


def how_text(m: dict) -> str:
    return _text_of(m, "HOW.md").strip()


# ---------------------------------------------------------------------------
# The person's setup (the data folder)
# ---------------------------------------------------------------------------

def setup_dir(name: str) -> Path:
    return Path(_d.DASHBOARD_DIR) / "services" / name


def _hub_dir(name: str) -> Path:
    return setup_dir(name) / "_hub"


def schedule_of(m: dict) -> dict:
    over = _read_json(setup_dir(m["name"]) / "schedule.json", {})
    return _clean_schedule(over, m["schedule"]) if over else m["schedule"]


_FRESH = {"on": False, "lastStart": None, "lastCheck": None, "failures": 0,
          "down": False, "downSince": None, "lastOkAt": None}


def load_state(name: str) -> dict:
    with _LOCK:
        return {**_FRESH, **_read_json(_hub_dir(name) / "state.json", {})}


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    if path != _lines_file():           # which line is whose: no page shows it
        changes.note_new("settings", path, value, id=path.parent.parent.name)


def _save_state(name: str, st: dict) -> None:
    with _LOCK:
        _write_json(_hub_dir(name) / "state.json", st)


def _update_state(name: str, **fields) -> dict:
    with _LOCK:
        st = load_state(name)
        st.update(fields)
        _save_state(name, st)
        return st


def set_on(name: str, on: bool) -> dict:
    """Switch a Service on or off. Off stops its checks; its setup, project and chat stay.
    It takes _LOCK, and every post and typed line checks live() under _LOCK, so once
    an off switch has returned nothing more of that Service is posted or typed."""
    return _update_state(name, on=bool(on))


def live(name: str) -> bool:
    """Experimental is on and so is this Service: the test made right before each post and typed line."""
    with _LOCK:
        return experimental.enabled() and bool(load_state(name)["on"])


LINES_KEEP = 500


def _lines_file() -> Path:
    return Path(_d.DASHBOARD_DIR) / "services" / "_lines.json"     # "_" is never a Service's name


def _line_key(text: str) -> str:
    import hashlib                                  # noqa: PLC0415
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _register_line(name: str, text: str, now: float) -> None:
    """Remember which Service a line about to be typed is from: a held line
    carries its Service's name, not its title (two titles may share a start)."""
    with _LOCK:
        reg = _read_json(_lines_file(), {})
        reg = reg if isinstance(reg, dict) else {}
        reg[_line_key(text)] = {"name": name, "at": now}
        keep = sorted(reg.items(), key=lambda kv: float((kv[1] or {}).get("at") or 0))[-LINES_KEEP:]
        _write_json(_lines_file(), dict(keep))


def line_of(text: str) -> str:
    """The name of the Service a registered [service] line is from, or ""."""
    with _LOCK:
        reg = _read_json(_lines_file(), {})
    ent = reg.get(_line_key(text)) if isinstance(reg, dict) else None
    return str((ent or {}).get("name") or "")


def line_ok(text: str) -> bool:
    """A [service] line may still be typed: the Service it was registered
    for still exists and is live. The terminal write asks it, so a line held
    while a menu was open, or for an agent being handed over, is dropped once
    its Service is off or gone. One the hub did not register is dropped too."""
    if not text.startswith(PREFIX):
        return True
    name = line_of(text)
    return bool(name) and manifest(name) is not None and live(name)


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def usage(name: str) -> dict:
    return _read_json(_hub_dir(name) / "usage.json", {})


def _add_usage(name: str, at: float, ok: bool, tokens: int, cost: float) -> None:
    with _LOCK:
        u = usage(name)
        d = u.setdefault(_day(at), {"checks": 0, "failed": 0, "tokens": 0, "costUsd": 0.0})
        d["checks"] += 1
        d["failed"] += 0 if ok else 1
        d["tokens"] += int(tokens)
        d["costUsd"] = round(float(d["costUsd"]) + float(cost), 6)
        for k in sorted(u)[:-KEEP_DAYS]:
            del u[k]
        _write_json(_hub_dir(name) / "usage.json", u)


def today(name: str, now: float | None = None) -> dict:
    d = usage(name).get(_day(time.time() if now is None else now)) or {}
    return {"checks": d.get("checks", 0), "failed": d.get("failed", 0),
            "tokens": d.get("tokens", 0), "costUsd": d.get("costUsd", 0.0)}


def _append_log(name: str, entry: dict) -> None:
    path = _hub_dir(name) / "checks.jsonl"
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > LOG_MAX_BYTES:
                lines = path.read_text(encoding="utf-8").splitlines()
                path.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


# ---------------------------------------------------------------------------
# The schedule
# ---------------------------------------------------------------------------

def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_hours(schedule: dict, now: float) -> bool:
    h = schedule.get("hours")
    if not h:
        return True
    t = time.localtime(now)
    at = t.tm_hour * 60 + t.tm_min
    return (t.tm_wday + 1) in h["days"] and _minutes(h["from"]) <= at < _minutes(h["to"])


def interval(schedule: dict, now: float) -> int:
    if in_hours(schedule, now):
        return schedule["everyS"]
    return schedule.get("outsideEveryS") or schedule["everyS"]


def is_due(name: str, now: float, m: dict | None = None) -> bool:
    m = m or manifest(name)
    st = load_state(name)
    if not m or not st["on"]:
        return False
    last = st.get("lastStart")
    return last is None or now - float(last) >= interval(schedule_of(m), now)


def _every(s: int) -> str:
    if s % 3600 == 0:
        return "every hour" if s == 3600 else f"every {s // 3600} hours"
    if s % 60 == 0:
        return "every minute" if s == 60 else f"every {s // 60} minutes"
    return f"every {s} seconds"


def _days_words(days: list) -> str:
    if days == [1, 2, 3, 4, 5, 6, 7]:
        return "every day"
    if days == list(range(days[0], days[-1] + 1)) and len(days) > 2:
        return f"{_DAYS[days[0] - 1]}–{_DAYS[days[-1] - 1]}"
    return ", ".join(_DAYS[d - 1] for d in days)


def schedule_words(schedule: dict) -> str:
    """"Every minute, Mon–Fri 09:00–18:00; every 15 minutes otherwise"."""
    first = _every(schedule["everyS"])
    h = schedule.get("hours")
    if not h:
        return first[0].upper() + first[1:]
    out = f"{first[0].upper()}{first[1:]}, {_days_words(h['days'])} {h['from']}–{h['to']}"
    other = schedule.get("outsideEveryS")
    return out + (f"; {_every(other)} otherwise" if other and other != schedule["everyS"] else "")


# ---------------------------------------------------------------------------
# Its initiative
# ---------------------------------------------------------------------------

def is_service(project: dict | None) -> bool:
    return bool(project and project.get("service"))


def project_of(name: str) -> dict | None:
    return next((p for p in _d.load_projects() if p.get("service") == name), None)


def refusal(project_id: str) -> str:
    """Why a project menu action is refused for a Service's initiative, or ""."""
    p = _d.find_project(project_id) if project_id else None
    if not is_service(p):
        return ""
    return ("A Service is part of the hub: it cannot be renamed, moved, changed or deleted. "
            "Switch it off in Settings › Experimental; its setup and chat are kept.")


def _others() -> list[dict]:
    projects = [p for p in _d.load_projects() if not is_service(p)]
    keys = _d.project_keys(projects)
    return [{"id": p["id"], "name": p.get("name") or "", "key": keys.get(p["id"], "")} for p in projects]


def _target(to) -> dict | None:
    """The initiative a hand-off goes to: by id, key or name (not a Service)."""
    to = str(to or "").strip()
    if not to:
        return None
    others = [p for p in _d.load_projects() if not is_service(p)]
    keys = _d.project_keys(others)
    low = to.lower()
    for test in (lambda p: p["id"] == to, lambda p: keys.get(p["id"], "").lower() == low,
                 lambda p: (p.get("name") or "").strip().lower() == low):
        hit = next((p for p in others if test(p)), None)
        if hit:
            return hit
    return None


def _room_ok(room_id: str) -> bool:
    return bool(room_id) and _d.chatroom.get_room(room_id) is not None


# ---------------------------------------------------------------------------
# The model run: one short claude -p a check
# ---------------------------------------------------------------------------

class ModelError(RuntimeError):
    pass


def _kill(p) -> None:
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            p.kill()
        except OSError:
            pass


CLAUDE_OFF = "Claude is off in Settings, so no model run is made."


def _run_claude(prompt: str, *, system: str = "", timeout: int = MODEL_TIMEOUT_S,
                extra_args: tuple = (), model: str = "haiku") -> dict:
    """One ``claude -p`` run, on the cheapest model when no other is named.
    Returns {text, tokens, costUsd, error}. Tests mock this."""
    if not agent_switch.is_on("claude"):
        # #445: the last door, as slack_reader.run: no Claude run while it is off.
        return {"text": "", "tokens": 0, "costUsd": 0.0, "error": CLAUDE_OFF}
    import slack_reader                                 # noqa: PLC0415 (its claude finder and env)
    cwd = os.path.join(tempfile.gettempdir(), "ensemble-services")
    os.makedirs(cwd, exist_ok=True)
    cmd = [slack_reader.find_claude(), "-p", "--model", model, "--output-format", "json",
           "--no-session-persistence", "--setting-sources", "", "--tools", "",
           *(["--system-prompt", system] if system else []), *extra_args]
    try:
        p = subprocess.Popen(cmd, cwd=cwd, env=slack_reader.run_env(), stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                             start_new_session=True)
    except OSError as e:
        return {"text": "", "tokens": 0, "costUsd": 0.0, "error": f"could not start Claude: {e}"}
    try:
        out, err = p.communicate(prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(p)
        p.communicate()
        return {"text": "", "tokens": 0, "costUsd": 0.0,
                "error": f"the Claude run took longer than {timeout} s and was stopped"}
    finally:
        _kill(p)
    try:
        res = json.loads((out or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        tail = " | ".join((err or "").strip().splitlines()[-2:])
        return {"text": "", "tokens": 0, "costUsd": 0.0, "error": f"no answer from Claude ({tail[:200]})"}
    u = res.get("usage") or {}
    tokens = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens",
                                              "cache_creation_input_tokens", "cache_read_input_tokens"))
    return {"text": str(res.get("result") or ""), "tokens": tokens,
            "costUsd": float(res.get("total_cost_usd") or 0),
            "error": str(res.get("result") or "the run failed")[:300] if res.get("is_error") else ""}


class Ctx:
    """What a check is given."""

    def __init__(self, m: dict, now: float, schedule: dict):
        self.name = m["name"]
        self.title = m["title"]
        self.dir = setup_dir(m["name"])
        self.now = now
        self.in_hours = in_hours(schedule, now)
        self.tokens = 0
        self.cost = 0.0
        self.runs = 0
        self.extra: set[str] = set()      # #465: the named extra runs made (see model)
        self.lines: list[str] = []

    def log(self, text) -> None:
        self.lines.append(str(text)[:500])
        _log(f"{self.name}: {str(text)[:200]}")

    def projects(self) -> list[dict]:
        return _others()

    def slack_channels(self) -> list[dict]:
        """#439: the Slack channel each initiative names in its settings, for
        Slack Router's routing rows (``slack_channel.router_channels``)."""
        import slack_channel                                # noqa: PLC0415
        return slack_channel.router_channels([p for p in _d.load_projects() if not is_service(p)])

    def read_slack(self, queries, *, prefix: str = ""):
        """Run the read-only Slack check and include its usage in this check."""
        if self.runs >= 1:
            raise ModelError("a check makes one model run at most")
        if not experimental.enabled():
            raise ModelError(experimental.REFUSAL)
        self.runs += 1
        import slack_reader
        try:
            result, prefix = slack_reader.run(queries, prefix=prefix)
        except slack_reader.ReadError as err:
            self.tokens += int(getattr(err, "tokens", 0) or 0)
            self.cost += float(getattr(err, "cost", 0) or 0)
            raise
        self.tokens += int(result.tokens or 0)
        self.cost += float(result.cost or 0)
        return result, prefix

    def model(self, prompt: str, *, system: str = "", timeout: int = MODEL_TIMEOUT_S,
              extra_args=(), purpose: str = "") -> str:
        """One cheap model run. Without ``purpose`` it is the check's one run
        (none if it read Slack). #465: a ``purpose`` in EXTRA_RUNS is one more
        run of its own, once a check: "filter" (the routing rows' written
        rules) and "lookup" (ticket titles and images, through the person's
        connectors)."""
        if purpose:
            if purpose not in EXTRA_RUNS:
                raise ModelError(f"no extra run for {purpose!r}")
            if purpose in self.extra:
                raise ModelError(f"a check makes one {purpose} run at most")
        elif self.runs >= 1:
            raise ModelError("a check makes one model run at most")
        if not experimental.enabled():
            raise ModelError(experimental.REFUSAL)
        if not agent_switch.is_on("claude"):
            raise ModelError(CLAUDE_OFF)        # #445: switched off in Settings
        if purpose:
            self.extra.add(purpose)
        else:
            self.runs += 1
        res = _run_claude(str(prompt), system=str(system or ""), timeout=int(timeout),
                          extra_args=tuple(str(a) for a in extra_args))
        self.tokens += int(res.get("tokens") or 0)
        self.cost += float(res.get("costUsd") or 0)
        if res.get("error"):
            raise ModelError(res["error"])
        return res.get("text") or ""


def _check_fn(m: dict):
    path = m["code"] / "check.py"
    mtime = path.stat().st_mtime
    hit = _MODULES.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1].check
    spec = importlib.util.spec_from_file_location(f"ensemble_service_{m['name'].replace('-', '_')}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _MODULES[str(path)] = (mtime, mod)
    return mod.check


class ActionError(Exception):
    """A Service's action could not be done; the text is for the person."""


def _project_folders(project):
    folders = [str(value) for value in (project.get("home"), project.get("path")) if value]
    folders = list(dict.fromkeys(folders))
    if len(folders) > 1:
        try:
            home, code = (Path(value).resolve() for value in folders)
            if code.is_relative_to(home):
                folders = [str(home)]
            elif home.is_relative_to(code):
                folders = [str(code)]
        except (OSError, ValueError):
            pass
    return folders


def run_action(name: str, action: str, args: dict | None = None):
    """One of a Service's own actions (#438), asked for by a PO's tool
    (ensemble_slack_router_import): the function ``ACTIONS[action]`` of the
    ``actions.py`` its folder ships, given its setup folder, the hub's
    initiatives with their folders, and ``args``. An action the module names
    in ``EXCLUSIVE`` writes the Service's state: it is refused while a check
    of the Service runs (the check loaded the state before and would write
    its own copy over the action's), and no check starts while it runs.
    Raises ActionError for a Service with no such action, or when the action
    says it cannot be done."""
    m = manifest(name)
    path = (m or {}).get("code", Path("")) / "actions.py"
    if not m or not path.is_file():
        raise ActionError("This Service has no such action.")
    mtime = path.stat().st_mtime
    hit = _MODULES.get(str(path))
    if not hit or hit[0] != mtime:
        spec = importlib.util.spec_from_file_location(f"ensemble_service_{name.replace('-', '_')}_actions", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        hit = _MODULES[str(path)] = (mtime, mod)
    fn = getattr(hit[1], "ACTIONS", {}).get(str(action))
    if fn is None:
        raise ActionError("This Service has no such action.")
    projects = []
    for project in _d.load_projects():
        if is_service(project):
            continue
        folders = _project_folders(project)
        projects.append({"id": project["id"], "name": project.get("name") or "",
                         "folder": folders[0] if folders else "", "folders": folders,
                         "po": _room_ok(project.get("poRoomId") or "")})
    exclusive = str(action) in (getattr(hit[1], "EXCLUSIVE", None) or ())
    posts = str(action) in (getattr(hit[1], "POSTS", None) or ())
    if posts and not live(name):
        raise ActionError("Switch the Service on first: this action hands a message to a PO.")
    if exclusive:
        with _RUN_LOCK:
            if name in _RUNNING:
                raise ActionError("A check of this Service is running now. Try again when it has finished.")
            _RUNNING.add(name)
        changes.note("settings", name)      # its row says it is checking
    try:
        out = fn(setup_dir(name), projects, args if isinstance(args, dict) else {})
        if posts and isinstance(out, dict):
            # #9: the action says what to hand to which PO; the hub posts it, as a check's would be.
            # Only once every hand-off is posted does the action record it (AFTER_POST) and the
            # old PO hear of it: a hand-off that was not posted (the Service was switched off,
            # the project lost its PO chat) leaves everything as it was, so it can be tried again.
            now = time.time()
            handoffs = [h for h in out.pop("handoffs", None) or [] if isinstance(h, dict)]
            notices = out.pop("notices", None) or []
            after = out.pop("afterPost", None)
            out["handedOff"] = _hand_off(m, handoffs, now)
            if out["handedOff"] < len(handoffs):
                raise ActionError("The message was not handed to the new PO (the Service was switched off, "
                                  "or that project has no PO chat now), so nothing changed. Try again.")
            hook = (getattr(hit[1], "AFTER_POST", None) or {}).get(str(action))
            if hook and after is not None:
                try:
                    note = hook(setup_dir(name), projects, after)
                except Exception as e:  # noqa: BLE001 — the message was handed on; say what was not saved
                    note = f"The hand-off was posted, but recording it failed: {e}"
                if note:
                    out["warning"] = str(note)
            notices = [x for x in notices if isinstance(x, dict)]
            out["told"] = sum(_notice(m, x, now) for x in notices)
            if out["told"] < len(notices):
                out["warning"] = " ".join(x for x in (out.get("warning"), (
                    "The message reached the new PO, but the old PO was not told to drop it (the Service was "
                    "switched off, or that project has no PO chat now): tell them yourself.")) if x)
        return out
    except (ValueError, OSError) as exc:
        raise ActionError(str(exc)) from exc
    finally:
        if exclusive:
            with _RUN_LOCK:
                _RUNNING.discard(name)
            changes.note("settings", name)


# ---------------------------------------------------------------------------
# A check
# ---------------------------------------------------------------------------

def _hhmm(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))


def _short(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _cut(text: str, n: int) -> str:
    """``text`` cut to ``n`` characters, with "…" when it was longer (#9: a cut
    the reader can see)."""
    return text if len(text) <= n else text[:max(n - 1, 0)].rstrip() + "…"


def _route_event(name: str, entry: dict) -> None:
    """#9: one later fact about a routed message (``posted``, ``told``,
    ``rerouted``) appended to the Router's route log, the line format its
    check.py writes. Never raises: the log is for finding a message again,
    not part of the hand-off. It holds the log's lock file (the check's
    route_log_lock), so a check that cuts the log meanwhile keeps this line."""
    path = setup_dir(name) / "routes.jsonl"
    try:
        with open(str(path) + ".lock", "a", encoding="utf-8") as lock:
            try:
                import fcntl                                # noqa: PLC0415
                fcntl.flock(lock, fcntl.LOCK_EX)
            except ImportError:
                pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001
        _log(f"{name}: route log line not written: {e!r}")


def run_check(name: str, now: float | None = None, *, force: bool = False) -> dict | None:
    """Run one check of a Service that is on, if none of it is running.
    Returns its log entry, or None when nothing ran. ``force`` (Check now)
    runs it whether or not it is due."""
    with _RUN_LOCK:
        if name in _RUNNING:
            return None
        _RUNNING.add(name)
    ran = False
    try:
        now = time.time() if now is None else now
        m = manifest(name)
        if not m or not experimental.enabled() or not load_state(name)["on"]:
            return None
        sched = schedule_of(m)
        if not force and not is_due(name, now, m):
            return None
        ran = True
        _update_state(name, lastStart=now)
        setup_dir(name).mkdir(parents=True, exist_ok=True)
        ctx = Ctx(m, now, sched)
        t0 = time.time()
        out, error = None, ""
        try:
            out = _check_fn(m)(ctx)
            if out is not None and not isinstance(out, dict):
                error = "the check returned something that is not a dict"
            elif isinstance(out, dict) and out.get("ok") is False:
                error = _short(out.get("error") or "the check said it failed", 300)
        except Exception as e:  # noqa: BLE001 — any failure of the check is its failure
            error = _short(f"{e.__class__.__name__}: {e}", 300)
        ok = not error
        out = out if ok and isinstance(out, dict) else {}
        _add_usage(name, now, ok, ctx.tokens, ctx.cost)
        entry = {"at": now, "ms": int((time.time() - t0) * 1000), "ok": ok, "tokens": ctx.tokens,
                 "costUsd": round(ctx.cost, 6), **({"error": error} if error else {}),
                 **({"log": ctx.lines[-20:]} if ctx.lines else {})}
        # Switched off (Experimental or the Service) while it ran: it posts and wakes nothing.
        on = live(name)
        if on:
            entry["handoffs"] = _hand_off(m, out.get("handoffs"), now)
            if ok and isinstance(out.get("ask"), str) and out["ask"].strip():
                entry["ask"] = _queue_ask(m, out["ask"], now)
            wait = out.get("wait") if isinstance(out.get("wait"), dict) else None
            _record(m, ok, error, now, wait)
        _append_log(name, entry)
        if on:
            deliver(name, now)
        return entry
    finally:
        with _RUN_LOCK:
            _RUNNING.discard(name)
        if ran:
            changes.note("settings", name)      # its row no longer says it is checking


def running(name: str) -> bool:
    with _RUN_LOCK:
        return name in _RUNNING


def _record(m: dict, ok: bool, error: str, now: float, wait: dict | None = None) -> None:
    """The check's outcome on the Service's state, and the down and up notices.
    ``wait``: {"why", "until"} when a source the check reads asked it to wait
    (#464: Slack's ratelimited); the state line says so. Not a failure."""
    name = m["name"]
    with _LOCK:
        st = load_state(name)
        st["lastCheck"] = {"at": now, "ok": ok, **({"error": error} if error else {})}
        try:
            st["wait"] = ({"why": _short(wait.get("why"), 80), "until": float(wait["until"])}
                          if ok and wait and wait.get("why") and float(wait.get("until") or 0) > now else None)
        except (TypeError, ValueError):
            st["wait"] = None
        room = (project_of(name) or {}).get("poRoomId") or ""
        on = live(name)
        if ok:
            if st["down"] and on and _room_ok(room):
                mins = max(1, round((now - float(st.get("downSince") or now)) / 60))
                _d.chatroom.post_notice(room, SENDER,
                                        f"{m['title']} works again: the check at {_hhmm(now)} was ok, "
                                        f"after {mins} minute{'s' if mins != 1 else ''} down.",
                                        {"noticeKind": NOTICE, "slack": {"kind": "up", "service": m["title"],
                                                                         "serviceName": name}})
            st.update(failures=0, down=False, downSince=None, lastOkAt=now)
        else:
            st["failures"] = int(st.get("failures") or 0) + 1
            if st["failures"] >= DOWN_AFTER and not st["down"]:
                st["down"], st["downSince"] = True, now
                if on and _room_ok(room):
                    _d.chatroom.post_notice(
                        room, SENDER,
                        f"{m['title']} is down: its last {st['failures']} checks failed. The last one at "
                        f"{_hhmm(now)}: {error} The hub keeps checking on its schedule and says here when "
                        f"it works again.",
                        {"noticeKind": NOTICE, "slack": {"kind": "down", "label": "Service down",
                                                         "service": m["title"], "serviceName": name}})
        _tell_person(m, st, ok, error, now, room if on and _room_ok(room) else "")
        _save_state(name, st)


def tells_person(name: str) -> bool:
    """#465: the down and works-again notices go to the person too, unless the
    setup's ``notify.json`` says ``{"person": false}``. On by default."""
    try:
        got = json.loads((setup_dir(name) / "notify.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not (isinstance(got, dict) and got.get("person") is False)


def _tell_person(m: dict, st: dict, ok: bool, error: str, now: float, room: str) -> None:
    """#465 (gap 8): after 10 minutes down in its hours, counting awake time
    only, the person gets a card of the hub's own in the Service's PO chat
    (the Inbox shows it); again at most every 30 minutes while it stays down,
    and once when it has worked again for 10 minutes; never a new down card
    within 30 minutes of the last card. A card that was not posted (no PO
    chat, the option off) counts for nothing. See health.py."""
    import health                                   # noqa: PLC0415
    sched = schedule_of(m)
    rec = st.get("health") if isinstance(st.get("health"), dict) else {}
    every = max(interval(sched, now), int(sched.get("everyS") or DEFAULT_EVERY_S))
    said = health.step(rec, ok, now, in_hours=in_hours(sched, now), max_gap=2 * every + 300)
    if not said:
        st["health"] = rec
        return
    posted = None
    if room and tells_person(m["name"]):
        title = m["title"]
        down = health.down_minutes(rec)
        if said == "up":
            text = (f"**{title} works again** since {_hhmm(float(rec.get('upSince') or now))}, after {down} "
                    f"minute{'s' if down != 1 else ''} down in its hours.")
            question = f"{title} works again."
        else:
            since = float(rec.get("since") or now)
            text = (f"**{title} is down** since {_hhmm(since)}: {down} minute{'s' if down != 1 else ''} in its "
                    f"hours. The last check at {_hhmm(now)} failed: {_short(error, 300)} The hub keeps "
                    f"checking and tells you here when it works again.")
            question = f"{title} is down."
        try:
            posted = health.tell(_d, rec, room, SENDER, f"service:{m['name']}", said, text, question, now)
        except Exception as e:  # noqa: BLE001 — telling the person must never fail the check's record
            _log(f"{m['name']}: the person's {said} card was not posted: {e!r}")
    if not posted and said == "up":
        health.close(_d, rec, now)
    health.told(rec, said, posted=bool(posted))
    st["health"] = rec


def _room_keys(room_id: str) -> dict:
    """The hand-offs already in a PO chat: serviceKey -> the id of its row."""
    room = _d.chatroom.get_room(room_id)
    return {m["serviceKey"]: m.get("id") or "" for m in (room or {}).get("messages") or [] if m.get("serviceKey")}


def msg_url(room_id: str, mid: str) -> str:
    """The link to a chat message: what its balloon's Copy link gives (session.html
    msgLink), drawn as the reference chip that opens that balloon."""
    return (f"http://127.0.0.1:{hub_links.hub_port()}/session?room={quote(room_id, safe='')}"
            f"&msg={quote(mid, safe='')}")


def _hand_off(m: dict, handoffs, now: float) -> int:
    """Post each hand-off as a guest row in its initiative's PO chat, and queue
    the line that tells that PO. Returns how many were posted. The Service's own
    chat gets one line naming where each went, with the link to its row (P523a)."""
    if not isinstance(handoffs, list):
        return 0
    n = 0
    routes: list[dict] = []
    settings: dict[str, list] = {}
    for h in handoffs:
        if isinstance(h, dict) and h.get("source") == "settings":
            settings.setdefault(str(h.get("to")), []).append(h)
    for to, hs in settings.items():
        # #439: the messages of an initiative's own channel, every one (no cap):
        # kept in its channel's state and shown by #431/#434's rules (other
        # hubs' posts and the replies to them); one that cannot be shown now is
        # shown at a later try, never lost. Not a Router row, so not in the
        # routing line either.
        p = _target(to)
        if not p or not _room_ok(p.get("poRoomId") or ""):
            _log(f"{m['name']}: {len(hs)} message(s) of a channel for {to[:60]!r} have no PO chat to go to; skipped")
            continue
        import slack_channel                                # noqa: PLC0415
        try:
            n += slack_channel.take(p, hs, now)
        except Exception as error:      # kept: shown at the next try
            _log(f"{m['name']}: messages of {p.get('name')!r}'s channel could not be shown yet: {error}")
    handoffs = [h for h in handoffs if not (isinstance(h, dict) and h.get("source") == "settings")]
    for h in handoffs[:50]:
        if not isinstance(h, dict) or not _short(h.get("text"), 1):
            continue
        p = _target(h.get("to"))
        room = (p or {}).get("poRoomId") or ""
        if not p or not _room_ok(room):
            _log(f"{m['name']}: a hand-off to {str(h.get('to'))[:60]!r} has no PO chat to go to; skipped")
            continue
        key = f"{m['name']}:{_short(h.get('key'), 200)}" if h.get("key") else ""
        who = _short(h.get("who"), 80) or m["title"]
        where = _short(h.get("where"), 120)
        kind = h.get("kind") if h.get("kind") in ("question", "info") else ""
        follow = _short(h.get("followUp"), 20)
        route = {"room": room, "to": p.get("name") or "", "who": who, "where": where,
                 **({"messageKind": kind} if kind else {}), **({"followUp": follow} if follow else {})}
        had = _room_keys(room).get(key) if key else None
        if had is not None:
            # Already posted (an earlier check): its row is the one to link.
            if had:
                routes.append({**route, "mid": had, "again": True})
            continue
        url = str(h.get("url") or "").strip()
        url = url if re.match(r"^https://\S+$", url) and len(url) <= 2000 else ""
        rids = [str(r) for r in h.get("routeIds") or () if re.match(r"^sr-[0-9a-f]{8}$", str(r))][:50]
        text = _cut(str(h["text"]).strip(), TEXT_MAX)
        # A Slack message is a question (the person is in that conversation) or info
        # (#464); a later reply in a routed thread says which message it follows.
        if follow:
            text = _cut(f"Follow-up to the {follow} message: {text}", TEXT_MAX)
        rerouted = h.get("rerouted") if isinstance(h.get("rerouted"), dict) else None
        if rerouted:
            text = _cut(f"Rerouted to you from {_short(rerouted.get('from'), 80) or 'no project'} by "
                        f"{_short(rerouted.get('by'), 80) or 'a PO'}: {text}", TEXT_MAX)
        # #9: the route id (one a message) ties this row to the Router's route log.
        ids = (" · route " + ", ".join(rids)) if rids else ""
        label = m["title"] + (f" · {where}" if where else "") + (f" · {kind}" if kind else "") + ids
        with _LOCK:         # an off switch waits for this post, or this post sees it
            if not live(m["name"]):
                break
            msg = _d.chatroom.post_notice(room, SENDER,
                                          f"**{who}** ({label}): {text}" + (f" — {url}" if url else ""),
                                          {"noticeKind": NOTICE, **({"serviceKey": key} if key else {}),
                                           "slack": {"kind": "message", "author": who, "text": text,
                                                     "permalink": url, "service": m["title"],
                                                     "serviceName": m["name"], "where": where,
                                                     **({"routeIds": rids} if rids else {}),
                                                     **({"rerouted": rerouted} if rerouted else {}),
                                                     **({"messageKind": kind, "personIn": kind == "question"}
                                                        if kind else {})}})
            if not msg:
                continue
            n += 1
            mid = msg.get("id") or ""
            routes.append({**route, "mid": mid})
            # The message is cut to fit the PO's line, never its link or route id.
            part = f"{who} ({label}): {_cut(_short(text, 100000), 600)}" + (f" — {url}" if url else "")
            _queue(m["name"], {"room": room, "at": now, "kind": "handoff", "text": part,
                               **({"messageKind": kind} if kind else {}), **({"routeIds": rids} if rids else {})})
        for rid in rids:
            _route_event(m["name"], {"event": "posted", "routeId": rid, "at": now, "project": p.get("name") or "",
                                     "projectId": p.get("id") or "", "room": room, "mid": mid,
                                     "link": msg_url(room, mid) if mid else "",
                                     **({"rerouted": True} if rerouted else {})})
    try:
        _tell_routes(m, [r for r in routes if r.get("mid")])
    except Exception as e:  # noqa: BLE001 — the Service's own line must never fail the check's record
        _log(f"{m['name']}: the routing line was not posted: {e!r}")
    return n


def _notice(m: dict, x: dict, now: float) -> int:
    """#9: a line from the Service in a PO's chat that is not a Slack message
    (the old PO of a rerouted message is told to drop it), and the queued line
    that tells that PO. Returns 1 when posted."""
    p = _target(x.get("to"))
    room = (p or {}).get("poRoomId") or ""
    text = _cut(str(x.get("text") or "").strip(), TEXT_MAX)
    if not p or not _room_ok(room) or not text:
        return 0
    rids = [str(r) for r in x.get("routeIds") or () if re.match(r"^sr-[0-9a-f]{8}$", str(r))][:50]
    with _LOCK:
        if not live(m["name"]):
            return 0
        _d.chatroom.post_notice(room, SENDER, text,
                                {"noticeKind": NOTICE, "slack": {"kind": "rerouted", "service": m["title"],
                                                                 "serviceName": m["name"], "routeIds": rids}})
        _queue(m["name"], {"room": room, "at": now, "kind": "handoff", "text": _cut(text, 600)})
    return 1


def _route_words(r: dict) -> str:
    what = " · ".join(x for x in (r.get("where"), r.get("messageKind"),
                                  "follow-up" if r.get("followUp") else "") if x)
    return (f"to {r.get('to') or 'its initiative'}: **{r['who']}**" + (f" ({what})" if what else "")
            + (" (already in its chat)" if r.get("again") else "") + f" {msg_url(r['room'], r['mid'])}")


def _tell_routes(m: dict, routes: list[dict]) -> None:
    """P523a: one line in the Service's own chat for a check's hand-offs, naming
    each and linking the row it is in that initiative's PO chat (a row an earlier
    check posted, when the hand-off was there already). A row this chat already
    links is not named again. Wakes nobody."""
    own = (project_of(m["name"]) or {}).get("poRoomId") or ""
    if not routes or not _room_ok(own):
        return
    room = _d.chatroom.get_room(own)
    told = {(r.get("room"), r.get("mid")) for x in (room or {}).get("messages") or []
            if (x.get("slack") or {}).get("kind") == "routed"
            for r in (x.get("slack") or {}).get("routes") or [] if isinstance(r, dict)}
    routes = [r for r in routes if (r["room"], r["mid"]) not in told and r["room"] != own
              and not told.add((r["room"], r["mid"]))][:50]       # a row named once, also within a check
    if not routes:
        return
    if len(routes) == 1:
        text = "Routed a Slack message " + _route_words(routes[0])
    else:
        text = f"Routed {len(routes)} Slack messages:\n" + "\n".join("- " + _route_words(r) for r in routes)
    with _LOCK:
        if live(m["name"]):
            _d.chatroom.post_notice(own, SENDER, text,
                                    {"noticeKind": NOTICE, "slack": {"kind": "routed", "service": m["title"],
                                                                     "serviceName": m["name"], "routes": routes}})


def _queue_ask(m: dict, ask: str, now: float) -> bool:
    room = (project_of(m["name"]) or {}).get("poRoomId") or ""
    if not _room_ok(room):
        return False
    with _LOCK:
        if not live(m["name"]):
            return False
        _queue(m["name"], {"room": room, "at": now, "kind": "ask", "text": str(ask).strip()[:TEXT_MAX]})
    return True


def _queue(name: str, item: dict) -> None:
    with _LOCK:
        q = _read_json(_hub_dir(name) / "queue.json", [])
        q.append(item)
        _write_json(_hub_dir(name) / "queue.json", q[-200:])


def queued(name: str) -> list:
    return _read_json(_hub_dir(name) / "queue.json", [])


def wake_line(m: dict, items: list[dict]) -> str:
    asks = [i for i in items if i.get("kind") == "ask"]
    if asks:
        body = "\n".join(f"- {i['text']}" for i in asks) if len(asks) > 1 else asks[0]["text"]
        return (f"{PREFIX}{m['title']}'s check needs you: {body}\n"
                f"(Your Service's setup is in {setup_dir(m['name'])}.)")
    lines = "\n".join(f"- {i['text']}" for i in items)
    n = len(items)
    question = ("\nA question means the person is in that conversation: do read-only analysis for them "
                "(read code, logs, tasks and the thread; change nothing, post nothing to Slack) and put what "
                "you found in your chat. Info is for you to know; act on it only if it is your work."
                if any(i.get("messageKind") == "question" for i in items) else "")
    return (f"{PREFIX}{m['title']} has {n} message{'s' if n != 1 else ''} for you "
            f"(also shown in your chat):\n{lines}{question}")


def deliver(name: str, now: float | None = None) -> int:
    """Type what is queued into each idle PO it is for: one line a PO. Returns how many lines.
    While the Service (or Experimental) is off nothing is typed; the queue waits, and ages out."""
    if not live(name):
        return 0
    m = manifest(name)
    if not m:
        return 0
    now = time.time() if now is None else now
    from slack_channel import _po_state                 # noqa: PLC0415 (the same idle test as #431)
    typed = 0
    with _LOCK:
        q = [i for i in queued(name) if now - float(i.get("at") or 0) <= MAX_AGE_S]
        rooms = list(dict.fromkeys(i["room"] for i in q))
        sent: set = set()
        for room in rooms:
            items = [i for i in q if i["room"] == room]
            # The Service's own PO's asks and other POs' hand-offs never share a line.
            for kind in ("ask", "handoff"):
                these = [i for i in items if i.get("kind") == kind]
                if not these:
                    continue
                try:
                    with _d.rotation.GATE:
                        state, sess = _po_state(room)
                        line = wake_line(m, these)
                        if state == "idle" and live(name):
                            _register_line(name, line, now)
                            ok = _d._type_input(sess, line)
                        else:
                            ok = False
                except Exception as e:  # noqa: BLE001
                    _log(f"{name}: not delivered: {str(e)[:200]}")
                    ok = False
                if ok:
                    typed += 1
                    sent.update(id(i) for i in these)
                    for i in these:     # #9: the route log says when the PO was told
                        for rid in i.get("routeIds") or ():
                            _route_event(name, {"event": "told", "routeId": rid, "at": now, "room": room})
                    break           # one line a PO a delivery
        _write_json(_hub_dir(name) / "queue.json", [i for i in q if id(i) not in sent])
    return typed


# ---------------------------------------------------------------------------
# The scheduler
# ---------------------------------------------------------------------------

def tick(now: float | None = None, background: bool = True) -> list[str]:
    """Start the checks that are due (each on a thread of its own) and type
    what is queued. Returns the names of the checks started."""
    if not experimental.enabled():
        return []
    now = time.time() if now is None else now
    started = []
    for name, m in manifests().items():
        if not load_state(name)["on"]:
            continue
        if is_due(name, now, m) and not running(name):
            started.append(name)
            if background:
                threading.Thread(target=run_check, args=(name, now), daemon=True,
                                 name=f"service-check-{name}").start()
            else:
                run_check(name, now)
        try:
            if queued(name):
                deliver(name, now)
        except Exception as e:  # noqa: BLE001
            _log(f"{name}: deliver error: {str(e)[:200]}")
    return started


def _loop() -> None:
    while True:
        if _d.scheduler_hub.begin("services"):  # else asked for by the scheduler helper
            try:
                tick()
            except Exception as e:  # noqa: BLE001 — the scheduler never stops
                _log(f"tick error: {str(e)[:200]}")
            _d.scheduler_hub.done("services")
        time.sleep(TICK_S)


def start_scheduler() -> None:
    threading.Thread(target=_loop, name="service-checks", daemon=True).start()


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------

def view(now: float | None = None) -> list[dict]:
    """GET /api/services: every shipped Service and how it stands."""
    now = time.time() if now is None else now
    out = []
    for name, m in manifests().items():
        st, p = load_state(name), project_of(name)
        t = today(name, now)
        out.append({"name": name, "title": m["title"], "description": m["description"], "icon": m["icon"],
                    "scheduleWords": schedule_words(schedule_of(m)), "on": bool(st["on"]),
                    "projectId": (p or {}).get("id", ""), "poRoomId": (p or {}).get("poRoomId", ""),
                    "lastCheck": st.get("lastCheck"), "failures": int(st.get("failures") or 0),
                    "down": bool(st.get("down")), "downSince": st.get("downSince"),
                    "lastOkAt": st.get("lastOkAt"), "running": running(name),
                    "wait": st.get("wait") if isinstance(st.get("wait"), dict) else None,
                    "tokensToday": t["tokens"], "costToday": t["costUsd"], "checksToday": t["checks"],
                    "how": how_text(m)})
    return out


def charter_note(project: dict) -> str:
    """What a Service's PO is told on top of a PO's charter (made_po_charter)."""
    m = manifest(project.get("service") or "")
    if not m:
        return ""
    return (f"\n\nThis initiative is the Service '{m['title']}', built in to the hub (#437). The hub runs its "
            f"check on its schedule ({schedule_words(schedule_of(m))}); lines that start with `{PREFIX.strip()}` "
            f"are from it: something its check found that only you can decide. Its setup (its lists, state "
            f"and logs) is in {setup_dir(m['name'])}; the hub's own files are under `_hub/` there: read them, "
            f"never edit them. To hand something to another initiative's PO, use ensemble_message_po. "
            f"What this Service is for and how to run it:\n\n{po_text(m)}")

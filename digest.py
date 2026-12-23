"""The PO's progress digest: what changed across a project's tasks, on a timer.

A project's PO keeps an eye on progress without watching every task. Every few
minutes (``digestIntervalMin``: a global default in settings, overridable per
project in its ``project.json``; 0 turns it off) the hub gathers the facts
about the project's tasks and compares them with what the PO was last told:

* **Nothing changed** → nothing is sent and nobody is woken. The PO has the
  longest history of any session, so each wake is the most expensive of all —
  the check itself costs no model call and is only logged.
* **Something changed** → a short digest lands in the PO's room and rings the
  PO once. A cheap model (``claude -p --model haiku`` on the plan) writes the
  facts up; if that call fails, the plain facts go instead.

The facts come from the hub alone: each task's status, board column, attention
state and reason, how long since it last did something, the commits on its
branch, and what finished since the last digest.

**What is news**, per task (anything else sends nothing):

* a new task, or one that left the project; a rename;
* its status or board column changed; new commits on its branch, or its work
  merged;
* it became blocked, its agent is gone, or it stalled — unless the last digest
  sent already said so;
* such a problem is over (it went from blocked, gone or stalled to fine or to
  waiting for the CEO) — but a task that reported ``blocked`` is never "over"
  while that ask is open (``attention.open_ask``: until the CEO answers in its
  chat, it reports completed, or a report of its clears the ask), whatever its
  agent is doing: busy re-checking, or stopped by a hub restart;
* it is waiting for the CEO for the first time since its last report, commit,
  status or column change.

**Not news**, even though the facts move:

* a task's report on its own. Reports reach the PO directly, at once
  (``ensemble_report``); a digest only mentions one when it goes out for
  another reason, and never an ``update`` report (a rotation, a handover);
* a task that was waiting for the CEO taking a turn and waiting again. The hub
  typing into it (a doorbell, the rotation ask) makes its attention flap from
  "waiting for you" to nothing and back; that is not a new question;
* idle time, which moves every second, and attention reasons, which carry
  durations.

**What rings the PO** (#147, measured over 2026-09-24..10-01: of 581 digest
wakes, 447 said only such things and the PO acted on 26 of them — housekeeping
it would have done at its next wake anyway): only news the PO must act on,
which nothing else tells it —

* a task became blocked, its agent is gone, or it stalled;
* a task is waiting for the CEO anew (as before: the first time since its
  last report, commit, status or column change), whatever caused the wait — a
  question balloon, a stop at a prompt, or a report the PO already got: the
  first check after a ``[report]`` still rings, as it did (a duplicate worth
  measuring before it is cut; a report posted while the PO was down rings
  nowhere else).

Everything else is **quiet news** — commits, a move, a merge, a status, a new
task, a rename, a problem that is over: the PO made most of it happen itself,
and a completion or an ask reaches it as a ``[report]`` the moment it is made.
A check that finds only quiet news sends nothing and wakes nobody; the
changes stay against the baseline (``pending``) and ride the next digest that
does go out, where they are the context. "Check now" (``force``) sends
everything, as before.

The baseline (what the PO was last told) is kept in ``DASHBOARD_DIR/digests.json``
so a hub restart neither re-sends the same news nor forgets news it has not
delivered. It advances only when a digest is delivered: while the PO is not
running, changes accumulate into the next digest, and a report that was not
news on its own is still mentioned in it. Per task it also keeps the attention
state the last sent digest told (``toldAttention``) and what the task looked
like when it last told "waiting for you" (``toldWaiting``: status, column,
branch head, last real report), which is how a state already told is not told
again. A task's report here is always its last real one
(``chatroom.last_real_report``): an ``update`` never replaces it.

The first check of a project ever records the baseline without sending — the
PO already knows the state it started from.

A digest never wakes a PO at a time: what its handover says is due at a time
is ``due.py``, which rides this scheduler's loop.

Bound to the dashboard module like ``attention``: nothing here reads ``_d`` at
import time.
"""
from __future__ import annotations

import json
import re
import subprocess
import copies
import threading
import time
from functools import lru_cache
from pathlib import Path

import due
import issues
import board
import points
import po_messages
import quiet_reports
import stall
import changes
import durable
import state_db

# Windows: the model call must not open a console window (a console-less host,
# pythonw.exe, would otherwise give it one and lose the keyboard focus to it).
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_d = None  # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


DEFAULT_INTERVAL_MIN = 5
MAX_INTERVAL_MIN = 1440
DEFAULT_MODEL = "haiku"
MODEL_TIMEOUT_S = 90
TICK_S = 15                 # how often the scheduler looks at the clock
SENDER = "ensemble"         # who a digest is from in the PO's room
_WAKE_MAX = 900             # the doorbell carries the digest on one line

# The fields whose change is news by itself. Idle time and attention *reasons*
# (which carry durations) are facts, not triggers.
_WATCHED = ("status", "column", "head", "title", "merged")
# Kept in the baseline but news only by the rules in diff(): the attention
# state, and the task's last report (by its time) and kind.
_KEPT = ("attention", "report", "reportKind")
# Attention states that are a problem: news when new, and news when over.
_PROBLEMS = ("blocked", "agent_gone", "stalled")
_WAITING = "waiting_for_you"

_LOCK = copies.Lock("digest", long=True)    # one check at a time: scheduler vs "check now"
_STATE: dict[str, dict] = {}   # projectId -> {lastCheck, nextCheck, lastResult, ...}
copies.share("digest.state", _LOCK, _STATE)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def clamp_interval(v) -> int | None:
    """An interval in whole minutes, 0 (off) … MAX; None when not a number."""
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return max(0, min(MAX_INTERVAL_MIN, v))


def interval_min(project: dict) -> int:
    """The project's own interval if it set one, else the hub default."""
    own = clamp_interval(project.get("digestIntervalMin"))
    if own is not None:
        return own
    dflt = clamp_interval(_d.load_settings().get("digestIntervalMin", DEFAULT_INTERVAL_MIN))
    return DEFAULT_INTERVAL_MIN if dflt is None else dflt


def _model() -> str:
    m = _d.load_settings().get("digestModel", DEFAULT_MODEL)
    return m.strip() if isinstance(m, str) and m.strip() else DEFAULT_MODEL


def _state_file() -> Path:
    return _d.DASHBOARD_DIR / "digests.json"


def _load_baselines() -> dict:
    try:
        d = json.loads(_state_file().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_baseline(pid: str, entry: dict) -> None:
    all_ = _load_baselines()
    all_[pid] = entry
    f = _state_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        durable.write_tmp(tmp, json.dumps(all_, indent=2, ensure_ascii=False))
        tmp.replace(f)
        changes.note_new("tasks", f"{f}#{pid}",
                         lambda: {k: v for k, v in entry.items() if k != "lastCheck"}, pid)
    except OSError as e:
        _log(f"cannot save the digest baseline: {e}")


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] digest: {msg}", flush=True)


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------

def _idle_seconds(room: dict, now: float) -> float:
    """Seconds since the task last did something: the quietest-most-recent of
    its live terminals, or — stopped — since its record last changed."""
    best = None
    for p in room.get("participants", []):
        if p.get("kind") != "agent" or not p.get("ptyId"):
            continue
        sess = _d.ptyrun.get(p["ptyId"])
        if sess and sess.alive():
            try:
                idle = float(sess.info().get("idleSeconds") or 0)
            except Exception:
                continue
            best = idle if best is None else min(best, idle)
    if best is not None:
        return best
    return max(0.0, now - float(room.get("updatedAt") or now))


# Branch reflog entries that record a commit made on the branch itself, as
# opposed to it being created, fast-forwarded, reset or rebased onto main.
_OWN_COMMIT = ("commit", "cherry-pick", "revert", "am:")


def _has_own_commits(cwd: str, branch: str) -> bool:
    """Whether the branch has ever had commits of its own.

    Nothing ahead of main reads the same for a task that has not committed yet
    and for one whose work was merged, so ahead-counting cannot tell them apart.
    The branch's reflog can: it records every commit made on the branch. A
    branch with no reflog (or one git has expired) counts as having none —
    better a merge not noticed than a new task read as finished."""
    log = _d._git_out(cwd, "reflog", "show", "--format=%gs", "refs/heads/" + branch)
    return any(s.startswith(_OWN_COMMIT) for s in log.splitlines())


def _git_facts(room: dict) -> dict:
    """The task's branch and what is on it, when it works in a repo of its own
    branch. A task on the main line has no commits of its own to count.

    ``merged`` is true when the branch has commits of its own and all of them
    are on the base (nothing ahead of it); ``commits`` then reads 0."""
    cwd = (room.get("cwd") or "").strip()
    if not cwd or not (Path(cwd) / ".git").exists():
        return {}
    b = _d.git_branch_base(cwd)
    if not b.get("base"):
        return {}
    out = {"branch": b.get("branch", ""), "base": b["base"], "commits": b.get("ahead", 0),
           "merged": False, "sha": _d._git_out(cwd, "rev-parse", "HEAD")}
    out["head"] = out["sha"][:7]
    if not out["commits"] and out["branch"] not in ("", "HEAD"):
        out["merged"] = _has_own_commits(cwd, out["branch"])
    if out["commits"] or out["merged"]:
        out["lastCommit"] = _d._git_out(cwd, "log", "-1", "--format=%s (%cr)")
    return out


@lru_cache(maxsize=4096)
def _merged_at(cwd: str, base: str, sha: str) -> float:
    """When ``base`` first held ``sha``, from the base's reflog; 0 when it
    cannot tell (no reflog, or the merge is older than what it keeps). Cache
    both answers for this hub process: old merged heads are checked on every
    digest, but their reflog answer cannot change during that process."""
    later = set(_d._git_out(cwd, "rev-list", "--ancestry-path", f"{sha}..{base}").split())
    later.add(sha)
    at = 0.0
    # Newest first: walk back while the base still held the work.
    for line in _d._git_out(cwd, "reflog", "show", "--date=unix", "--format=%H %gd",
                            "refs/heads/" + base).splitlines():
        h, _, sel = line.partition(" ")
        if h not in later:
            break
        try:
            at = float(sel.rsplit("@{", 1)[1].rstrip("}"))
        except (IndexError, ValueError):
            break
    return at


def _settle_merges(tasks: list[dict]) -> list[str]:
    """Move each task whose work was merged into its base to Done — once per
    merge, and only when nobody moved the card after the merge: the owner's
    drag always wins, so a card dragged back out of Done stays out. This acts
    on the PO's merge, a fact in git, not on a task going quiet. Updates the
    facts in place and returns the ids it moved."""
    moved = []
    for t in tasks:
        if not t.get("merged") or not t.get("sha"):
            continue
        room = _d.chatroom.get_room(t["id"], public=False, messages=False)
        if room is None or room.get("mergedHead") == t["sha"]:
            continue                        # this merge was already dealt with
        now = time.time()
        merged_at = _merged_at(room.get("cwd", ""), t["base"], t["sha"])
        # An unknown merge time may be old. Use now only to settle the card;
        # never store it as evidence that this hub still needs a restart.
        fields = {"mergedHead": t["sha"], "mergedAt": merged_at}
        move = (t["column"] != "done" and
                float(room.get("workflowAt") or 0) <= (merged_at or now))
        if move:
            fields.update(workflow="done", workflowAt=now, mergeMoveAt=now, workflowPerson=None)
        if _d.chatroom.patch_room(t["id"], **fields) is None:
            continue
        if move:
            _d._patch_task_json(room.get("taskDir", ""), workflow="done")
            _log(f"{t['title']} ({t['id']}): merged into {t['base']} — moved "
                 f"{t['column']} → done")
            t["column"] = "done"
            moved.append(t["id"])
    return moved


def _task_facts(room: dict, attn: dict, labels: dict, now: float) -> dict:
    et = _d.ensemble_tools
    item = attn.get(room["id"]) or {}
    # The last real report: an update (a rotation, a handover) is never a fact
    # here, and never hides the question or completion it followed.
    rep = _d.chatroom.last_real_report(room)
    g = _git_facts(room)
    merged_at = 0.0
    if g.get("merged"):
        # The room records when this exact head reached the base. On the first
        # check after a merge, _settle_merges has not recorded it yet.
        if room.get("mergedHead") == g.get("sha"):
            merged_at = float(room.get("mergedAt") or 0)
        if not merged_at:
            merged_at = _merged_at(room.get("cwd", ""), g["base"], g["sha"])
    try:
        ask = _d.attention.open_ask(room) or {}
    except Exception:
        ask = {}
    return {
        "id": room["id"],
        # How the digest names it: its number, else its id.
        "label": _d.task_label(room),
        "title": et._title(room, labels),
        "status": et._status(room),
        "column": _d.workflow_of(room),
        "attention": item.get("state", ""),
        "attentionReason": item.get("reason", ""),
        "idleSeconds": round(_idle_seconds(room, now)),
        "branch": g.get("branch", ""),
        "base": g.get("base", ""),
        "commits": g.get("commits", 0),
        "merged": g.get("merged", False),
        "mergedAt": merged_at,
        "sha": g.get("sha", ""),
        "lastCommit": g.get("lastCommit", ""),
        "head": g.get("head", ""),
        # A report is identified by when it was made; its kind and gist are facts.
        "report": float(rep.get("ts") or 0),
        "reportKind": rep.get("kind", ""),
        # Keep enough source text to fill the 300-character gist after old
        # merge/restart status sentences have been removed.
        "reportText": " ".join((rep.get("text") or "").split())[:900],
        # What it put to the CEO that is still open ("" when nothing is): a
        # blocked or a question stays open until answered, not until the agent
        # goes busy.
        "ask": ask.get("kind", ""),
        "askAt": float(ask.get("ts") or 0),
        "askText": ask.get("text", "")[:300],
        # Whom it is for: "po" (the digest's reader) or "user" (the CEO).
        "askTo": ask.get("to", "user"),
    }


def gather(project: dict) -> list[dict]:
    """Facts for every launched task of the project, except the PO's own."""
    now = time.time()
    links = _d.load_session_projects()
    labels = _d.load_labels()
    try:
        attn = _d.attention.by_room()
    except Exception:
        attn = {}
    po_room = (project.get("poRoomId") or "").strip()
    out = []
    # Read only: the indexed rooms, not a copy of every room ever made (#256).
    for room in _d.chatroom.list_rooms(copy_rooms=False):
        if room["id"] == po_room or not room.get("launched", True):
            continue
        if _d.ensemble_tools._project_of_room(room, links) != project["id"]:
            continue
        out.append(_task_facts(room, attn, labels, now))
    out.sort(key=lambda t: t["id"])
    return out


def _stable(t: dict) -> dict:
    return {k: t.get(k) for k in _WATCHED + _KEPT}


def _mark(t: dict) -> list:
    """What the task looks like, for "waiting for you": it is news again only
    once one of these has changed. ``report`` is its last real report."""
    return [t.get("status"), t.get("column"), t.get("head"), t.get("report") or 0]


def _told(old: dict) -> tuple[str, list | None]:
    """(toldAttention, toldWaiting) of a baseline entry. An entry from before
    these were kept counts as having told the attention state it recorded."""
    ta = old["toldAttention"] if "toldAttention" in old else old.get("attention")
    if "toldWaiting" in old:
        tw = old["toldWaiting"]
    else:
        tw = _mark(old) if old.get("attention") == _WAITING else None
    return ta or "", tw


def _new_report(old: dict, t: dict) -> bool:
    """A real report the PO has not seen in a digest yet."""
    return bool(t.get("report")) and t.get("reportKind") != "update" \
        and t["report"] != (old.get("report") or 0)


def _attention_news(old: dict, t: dict) -> str:
    """How the task's attention changed, when that is news; "" otherwise."""
    told, told_waiting = _told(old)
    now = t.get("attention") or ""
    over = old.get("pendingOver") or ""     # a problem over, not yet told (quiet)
    if now in _PROBLEMS and now != told:
        if now == over:
            return f"attention {now} again"
        return f"attention {told or over or 'none'} → {now}"
    if over and now not in _PROBLEMS:
        return f"attention {over} → {now or 'none'}"
    if told in _PROBLEMS and now not in _PROBLEMS:
        if told == "blocked" and t.get("ask") == "blocked":
            # Its block is still open to the CEO: the agent going busy, or
            # stopping, unblocked nothing. Told as over once the ask closes.
            return ""
        return f"attention {told} → {now or 'none'}"
    if now == _WAITING and told_waiting != _mark(t):
        return f"attention {now} again" if told == now else f"attention {told or 'none'} → {now}"
    return ""


def told_baseline(before: dict, tasks: list[dict]) -> dict:
    """The per-task baseline once a digest with these facts has gone out."""
    out = {}
    for t in tasks:
        old = before.get(t["id"]) or {}
        now = t.get("attention") or ""
        if _told(old)[0] == "blocked" and now not in _PROBLEMS and t.get("ask") == "blocked":
            now = "blocked"         # still told as blocked: its end is news later
        out[t["id"]] = {**_stable(t), "label": t.get("label") or "",
                        "toldAttention": now,
                        "toldWaiting": _mark(t) if now == _WAITING else _told(old)[1]}
    return out


def quiet_baseline(before: dict, tasks: list[dict]) -> dict:
    """The baseline after a check that sent nothing (quiet news only): the
    same, except that a problem now over is marked told-as-over, so the same
    problem coming back is news again; what ended stays pending as context
    (``pendingOver``) until a digest goes out."""
    out = dict(before)
    for t in tasks:
        old = before.get(t["id"])
        if old is None:
            continue
        told = _told(old)[0]
        now = t.get("attention") or ""
        if told in _PROBLEMS and now not in _PROBLEMS                 and not (told == "blocked" and t.get("ask") == "blocked"):
            out[t["id"]] = {**old, "toldAttention": now, "toldWaiting": _told(old)[1],
                            "pendingOver": old.get("pendingOver") or told}
    return out


def _wakes(t: dict) -> bool:
    """Whether the task's attention news needs the PO: it is now a problem
    the PO was not told of, or it waits for the CEO anew (``_attention_news``
    already found the change news)."""
    now = t.get("attention") or ""
    return now in _PROBLEMS or now == _WAITING


def needs_po(changes: list[dict]) -> list[dict]:
    """The changes that ring the PO (see the module docstring); the rest is
    quiet news that rides the next digest."""
    return [c for c in changes if c.get("wakes")]


def diff(before: dict, tasks: list[dict]) -> list[dict]:
    """What is news since ``before`` (the per-task baseline), one entry per
    task that has some: ``{id, title, what: [..], finished: bool, wakes: bool}``
    — ``wakes`` when the news needs the PO. See the module docstring for what
    is and is not news, and what rings."""
    changes = []
    now_ids = set()
    for t in tasks:
        now_ids.add(t["id"])
        old = before.get(t["id"])
        if old is None:
            changes.append({"id": t["id"], "label": t.get("label") or "", "title": t["title"],
                            "what": ["new task"], "finished": False, "wakes": _wakes(t)})
            continue
        what, finished, wakes = [], False, False
        if old.get("title") != t["title"]:
            what.append(f"renamed from '{old.get('title')}'")
        if old.get("status") != t["status"]:
            what.append(f"status {old.get('status')} → {t['status']}")
            finished |= t["status"] == "stopped"
        # In progress and Waiting swap as the agent stops and starts (idle.py):
        # the state of the work, not a decision, so no news.
        if (old.get("column") != t["column"]
                and {old.get("column"), t["column"]} != {"inprogress", "waiting"}):
            what.append(f"moved {old.get('column')} → {t['column']}")
            finished |= t["column"] in ("inreview", "done")
        attention = _attention_news(old, t)
        if attention:
            what.append(attention)
            wakes = _wakes(t)
        if t["merged"] and not old.get("merged"):
            what.append(f"its work merged into {t['base']}")
            finished = True
        elif old.get("head") != t["head"] and t["head"] and not t["merged"]:
            what.append("new commits" if old.get("head") else "first commits on its branch")
        # A report reached the PO when it was made: context for other news,
        # never news on its own.
        if what and _new_report(old, t):
            what.append(f"reported {t['reportKind']}")
            finished |= t["reportKind"] == "completed"
        if what:
            changes.append({"id": t["id"], "label": t.get("label") or "", "title": t["title"],
                            "what": what, "finished": finished, "wakes": wakes})
    for tid, old in before.items():
        if tid not in now_ids:
            changes.append({"id": tid, "label": old.get("label") or "", "title": old.get("title", ""),
                            "what": ["no longer in this project"], "finished": False, "wakes": False})
    return changes


def _ago(s: float) -> str:
    s = int(s or 0)
    if s < 90:
        return f"{s}s"
    if s < 5400:
        return f"{s // 60} min"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h"
    return f"{s // 86400} d"


_STALE_REPORT_STATUS = re.compile(
    r"\bnot (?:yet )?merged\b|\bneeds? (?:a |the )?(?:hub )?restart\b|"
    r"\b(?:go|goes|going) live\b.{0,80}\b(?:restart|deploy)\b|"
    r"\b(?:not live|not deployed|to deploy)\b.{0,80}\brestart\b",
    re.IGNORECASE,
)


def _report_context(t: dict) -> str:
    """Keep a merged task's report content, minus obsolete status sentences."""
    text = t.get("reportText") or ""
    if not t.get("merged"):
        return text[:300]
    sentences = re.split(r"(?<=[.!?])\s+", text)
    return " ".join(s for s in sentences if not _STALE_REPORT_STATUS.search(s)).strip()[:300]


def _thread_of(project: dict):
    """``label -> ' (thread "Name")'``: where a task's talk goes in the PO's
    chat when that chat has threads and the task has one (#482); "" for a
    task in the main chat, or with no threads."""
    po = (project.get("poRoomId") or "").strip()
    idx = None
    try:
        idx = _d.threads.wake_index(po) if po and _d.threads.is_threaded(po) else None
    except Exception:       # noqa: BLE001 — the digest goes without them
        idx = None
    if not idx:
        return lambda label: ""

    def where(label: str) -> str:
        try:
            t = _d.threads.task_place(po, label, idx) if label else ""
        except Exception:   # noqa: BLE001
            t = ""
        return f" ({_d.threads.place_words(idx, t)})" if t else ""
    return where


def plain_facts(project: dict, tasks: list[dict], changes: list[dict], since: float,
                reported: set | None = None) -> str:
    """The facts as text: what the model is given, and what is sent when it
    fails. ``reported``: ids of tasks whose report is quoted — those with a
    report not yet in a digest, whether or not they have news of their own
    (by default, the tasks that changed)."""
    when = time.strftime("%H:%M", time.localtime(since)) if since else "the start"
    lines = [f"Project '{project.get('name', project['id'])}' — changes since {when}:"]
    fin = [c for c in changes if c["finished"]]
    # A task is named by its number, title after it (P166); never by its room id.
    name = lambda x: " ".join(v for v in (x.get("label") or "", x.get("title") or "") if v) or "a task with no number or title"
    # #482: a task whose talk has a thread of the PO's chat says which.
    where = _thread_of(project)
    named = lambda x: name(x) + where(x.get("label") or "")
    if fin:
        lines.append("Finished: " + "; ".join(name(c) for c in fin))
    for c in changes:
        lines.append(f"- {named(c)}: " + ", ".join(c["what"]))
    changed_ids = {c["id"] for c in changes}
    quoted = changed_ids if reported is None else reported
    open_ =[t for t in tasks if t["column"] != "done" or t["id"] in changed_ids]
    if open_:
        lines.append("")
        lines.append("Tasks now:")
    for t in open_:
        bits = [t["status"], t["column"], f"last active {_ago(t['idleSeconds'])} ago"]
        if t["attention"]:
            bits.append(f"needs attention — {t['attention']}: {t['attentionReason'][:200]}")
        elif t.get("ask") in ("blocked", "question"):
            since = time.strftime("%H:%M", time.localtime(t.get("askAt") or 0))
            if t.get("askTo") == "po":
                # Task → PO → CEO: its ask is the PO's (the digest's reader) to answer.
                bits.append(f"is waiting for you (the PO) since {since}, its {t['ask']}: "
                            f"{t.get('askText', '')[:200]}")
            else:
                bits.append(f"its {t['ask']} report is still open to {_d.operator_name()} "
                            f"since {since}: {t.get('askText', '')[:200]}")
        if t["branch"]:
            # Three different facts, never one number: zero commits ahead is
            # both "merged" and "not started", and must not be left to guess.
            if t["merged"]:
                c = f"work merged into {t['base']} (branch {t['branch']}, nothing left to merge)"
                if hub_repo(project.get("path") or ""):
                    # The hub's own code: live only when the running hub has it.
                    c += "; " + _live_words(t.get("sha", ""))
                else:
                    # Any other project (trading, documents): the hub's start
                    # against the merge, as before.
                    merged_at = float(t.get("mergedAt") or 0)
                    if _STARTED and merged_at:
                        if merged_at > _STARTED:
                            c += "; merge is newer than this hub process, so a restart is needed to load it"
                        else:
                            c += "; this hub process started after the merge, so the work is live"
            elif t["commits"]:
                c = f"{t['commits']} commit(s) on {t['branch']} not yet in {t['base']}"
            else:
                c = f"no commits yet on {t['branch']}"
            if t["lastCommit"]:
                c += f", last: {t['lastCommit']}"
            bits.append(c)
        # An update (a rotation, a handover) is never mentioned.
        if t["reportKind"] not in ("", "update") and t["id"] in quoted:
            report = _report_context(t)
            if report:
                bits.append(f"report ({t['reportKind']}): {report}")
        lines.append(f"- {named(t)}: " + "; ".join(bits))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Writing it up
# ---------------------------------------------------------------------------

_PROMPT = (
    "You write a progress digest for the product owner (PO) of a software "
    "project, who runs the tasks listed below and will read this between other "
    "work. Use ONLY the facts given; never guess or add anything. State only "
    "what the facts say about branches and merges: a task is merged only when "
    "the facts say its work is merged, and never write that work is awaiting a "
    "merge, a hub restart or a deploy unless the facts say so. Git's merged "
    "state and whether the running hub has the work override any old report "
    "wording; never ask to reconcile a report with Git. Call a merged task live "
    "only when the facts say the work is live (in the code the running hub was "
    "started from); when they say it is not in the running hub, write \"merged, "
    "not in the running hub\", and a project's main is never the running hub's "
    "code by itself. Lead with what "
    "finished or changed since the last digest, then call out any task that "
    "needs attention and why. Name each task by its number as the facts give "
    "it (#18), its title after the number; never by a room id. Plain text, at most 8 short lines, no headings, no greeting, "
    "no closing remarks.\n\nFacts:\n"
)


def write_up(facts: str) -> tuple[str, str]:
    """(text, how): the model's digest, or the plain facts and why the model
    wasn't used. Never raises."""
    bin_path = _d._helper_claude_bin()
    if not bin_path:
        return facts, ("plain facts — Claude is off in Settings"
                       if not _d.agent_switch.is_on("claude")
                       else "plain facts — the claude command line was not found")
    workspace = _d.DASHBOARD_DIR / "_rename_workspace"
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        # No session file, no tools, no MCP servers: the facts are the only input.
        r = subprocess.run(
            [bin_path, "-p", "--model", _model(), "--no-session-persistence",
             "--tools", "", "--strict-mcp-config"],
            input=_PROMPT + facts, cwd=str(workspace), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=MODEL_TIMEOUT_S,
            creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        return facts, f"plain facts — the model call failed: {str(e)[:160]}"
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        why = " ".join((r.stderr or r.stdout or "").split())[:160] or f"exit {r.returncode}"
        return facts, f"plain facts — the model call failed: {why}"
    return out, f"written by {_model()}"


# ---------------------------------------------------------------------------
# Delivering it
# ---------------------------------------------------------------------------

def _po_target(project: dict) -> tuple[dict | None, str, str]:
    """(room, PO identity, why-not). The room is None when there is no one to
    wake right now."""
    rid = (project.get("poRoomId") or "").strip()
    if not rid:
        return None, "", "the project has no PO"
    room = _d.chatroom.get_room(rid)
    if room is None:
        return None, "", f"the PO task {rid} no longer exists"
    ident = _d.chatroom.po_identity(room)
    if not ident:
        return None, "", "the PO task has no agent"
    if not _d._room_is_live(room):
        return None, ident, "the PO is not running"
    return room, ident, ""


def _deliver(project: dict, room: dict, ident: str, text: str, how: str,
             changes: list[dict]) -> bool:
    body = f"**Progress digest** — {how}\n\n{text}"
    res = _d.chatroom.post_report(room["id"], SENDER, ident, body,
                                  {"reportKind": "digest", "changedTasks": [c["id"] for c in changes]})
    if not res:
        return False
    # The doorbell carries the digest itself, on one line: a multi-line paste
    # lands unsubmitted in a TUI, and a one-agent PO has no chat_read.
    flat = " ".join(text.split())
    if len(flat) > _WAKE_MAX:
        flat = flat[:_WAKE_MAX] + "…"
    wake = (f"[digest] {project.get('name', project['id'])}: {flat} — details with "
            f"ensemble_list_tasks / ensemble_get_task.")
    part = _d.chatroom.participant(room, ident) or {}
    sess = _d.ptyrun.get(part.get("ptyId") or "")
    if sess and sess.alive():
        return _d._type_input(sess, wake)
    return False


# ---------------------------------------------------------------------------
# One check
# ---------------------------------------------------------------------------

def check(project: dict, force: bool = False) -> dict:
    """Check one project now. ``force`` sends even when nothing changed (the
    baseline still advances). Returns {result, ...} and logs it."""
    with _LOCK:
        return _check(project, force)


def _check(project: dict, force: bool, tasks: list[dict] | None = None) -> dict:
    """``tasks``: what :func:`gather` found a moment ago in the scheduler
    helper (scheduler.py); None gathers here."""
    pid, name = project["id"], project.get("name", project["id"])
    now = time.time()
    st = _STATE.setdefault(pid, {})
    st["lastCheck"] = now
    base = _load_baselines().get(pid)
    if tasks is None:
        tasks = gather(project)
    # Before anything else, and whether or not a digest goes out: the board
    # follows a merge even while the PO is not running.
    _settle_merges(tasks)

    def done(result: str, **extra) -> dict:
        st["lastResult"] = result
        st.update(extra)
        _log(f"{name}: {result}")
        return {"projectId": pid, "result": result, **extra}

    if base is None:
        _save_baseline(pid, {"tasks": told_baseline({}, tasks), "lastCheck": now, "lastSent": 0})
        return done(f"first check — baseline of {len(tasks)} task(s) recorded, nothing sent")
    before = base.get("tasks") or {}
    changes = diff(before, tasks)
    if not changes and not force:
        base["lastCheck"] = now
        _save_baseline(pid, base)
        return done("nothing new — skipped, PO not woken")
    if not needs_po(changes) and not force:
        # Quiet news only: the baseline stays, so it rides the next digest
        # that does go out (see the module docstring, "What rings the PO").
        base["lastCheck"] = now
        base["tasks"] = quiet_baseline(before, tasks)
        _save_baseline(pid, base)
        return done(f"{len(changes)} quiet change(s) — nothing that needs the PO, "
                    "kept for the next digest", pending=len(changes))
    room, ident, why = _po_target(project)
    if room is None:
        # Keep the old baseline: these changes go into the next digest.
        return done(f"{len(changes)} change(s), not sent — {why}", pending=len(changes))
    reported = {t["id"] for t in tasks if _new_report(before.get(t["id"]) or {}, t)}
    facts = plain_facts(project, tasks, changes, float(base.get("lastSent") or 0), reported)
    text, how = write_up(facts)
    woke = _deliver(project, room, ident, text, how, changes)
    _save_baseline(pid, {"tasks": told_baseline(before, tasks), "lastCheck": now, "lastSent": now})
    st["lastSent"] = now
    return done(f"{len(changes)} change(s) — digest sent ({how})"
                + ("" if woke else ", but the PO could not be rung"),
                pending=0, woke=woke, text=text, how=how)


# ---------------------------------------------------------------------------
# Scheduler and status
# ---------------------------------------------------------------------------

def status() -> dict:
    """Per project: its interval, when it was last checked / sent to, what the
    last check concluded and when the next is due."""
    base = _load_baselines()
    out = []
    for p in _d.load_projects():
        st = _STATE.get(p["id"], {})
        b = base.get(p["id"]) or {}
        out.append({"projectId": p["id"], "name": p.get("name", ""),
                    "poRoomId": p.get("poRoomId", ""),
                    "intervalMin": interval_min(p),
                    "ownInterval": clamp_interval(p.get("digestIntervalMin")),
                    "lastCheck": st.get("lastCheck") or b.get("lastCheck", 0),
                    "lastSent": b.get("lastSent", 0),
                    "nextCheck": st.get("nextCheck", 0),
                    "lastResult": st.get("lastResult", "")})
    return {"model": _model(), "projects": out}


def run_due(pid: str, tasks: list[dict] | None) -> None:
    """One project's check, asked for by the scheduler helper, which keeps its
    clock from the baseline on disk. Asked again under the lock: a helper that
    died and came back must not send a digest twice."""
    project = next((p for p in _d.load_projects() if p["id"] == pid), None)
    mins = interval_min(project) if project else 0
    if mins <= 0 or not (project.get("poRoomId") or "").strip():
        return
    with _LOCK:
        last = max(_STATE.get(pid, {}).get("lastCheck") or 0,
                   (_load_baselines().get(pid) or {}).get("lastCheck") or 0)
        if time.time() >= last + mins * 60:
            _check(project, False, tasks)


def note_next() -> None:
    """When each project's next check is due, for :func:`status`, while the
    scheduler helper keeps the clock."""
    base = _load_baselines()
    for p in _d.load_projects():
        if not (p.get("poRoomId") or "").strip():
            continue
        mins, st = interval_min(p), _STATE.setdefault(p["id"], {})
        last = st.get("lastCheck") or (base.get(p["id"]) or {}).get("lastCheck") or 0
        if last:                        # the hub's own clock goes on from it when the helper is
            st.setdefault("lastCheck", last)    # gone; a check made meanwhile keeps its own time
        st["nextCheck"] = 0 if mins <= 0 else max(last + mins * 60, _STARTED + 60)


def _tick() -> None:
    now = time.time()
    for p in _d.load_projects():
        if not (p.get("poRoomId") or "").strip():
            continue
        mins = interval_min(p)
        st = _STATE.setdefault(p["id"], {})
        if mins <= 0:
            st["nextCheck"] = 0
            continue
        # Re-derived every tick from the last check, so a changed interval
        # takes effect at once — no restart, no waiting out the old one. The
        # first check comes a minute after start, once the hub has settled.
        last = st.get("lastCheck") or 0
        st["nextCheck"] = last + mins * 60 if last else _STARTED + 60
        if now >= st["nextCheck"]:
            check(p)


_STARTED = 0.0

# The code the running hub was started from: the Git checkout this file is in
# and its HEAD then (both "" when it is not a checkout, e.g. the built app). A
# project's own repo, even a clone of the hub's, is never this: its main can be
# far ahead of what runs.
_HUB_CODE = {"root": "", "head": ""}


def note_hub_code(here: str = "") -> dict:
    """Remember the hub's own checkout and HEAD, once at start."""
    here = here or str(Path(__file__).resolve().parent)
    root = _d._git_out(here, "rev-parse", "--show-toplevel")
    head = _d._git_out(root, "rev-parse", "HEAD") if root else ""
    _HUB_CODE.update(root=root if head else "", head=head)
    return dict(_HUB_CODE)


@lru_cache(maxsize=4096)
def _in_code(root: str, head: str, sha: str) -> bool:
    return _d._git_ok(root, "merge-base", "--is-ancestor", sha, head)


def in_running_hub(sha: str) -> bool | None:
    """Whether commit ``sha`` is in the code the running hub was started from;
    None when that code is unknown. A commit the hub's checkout does not have
    at all is not in it."""
    root, head = _HUB_CODE["root"], _HUB_CODE["head"]
    if not (root and head):
        return None
    return bool(sha) and _in_code(root, head, sha)


@lru_cache(maxsize=256)
def _roots(path: str) -> frozenset:
    """The root commits of the repository at ``path`` (empty when it is not one)."""
    out = _d._git_out(path, "rev-list", "--max-parents=0", "HEAD") if path else ""
    return frozenset(x for x in out.split() if x)


def hub_repo(code: str) -> bool:
    """Whether a project's repository at ``code`` is the hub's own code: the
    hub's checkout or a clone of it (they share a root commit). Only such a
    project's merged work is checked against the running hub (P439)."""
    root = _HUB_CODE["root"]
    if not (root and code):
        return False
    try:
        if Path(code).resolve() == Path(root).resolve():
            return True
    except OSError:
        return False
    mine = _roots(root)
    return bool(mine) and bool(mine & _roots(str(code)))


def _live_words(sha: str) -> str:
    """What the digest says about a merged task and the running hub."""
    there = in_running_hub(sha)
    if there:
        return "the code the running hub was started from has it, so the work is live"
    if there is None:
        return "merged, not known to be in the running hub (its code is not a Git checkout), so not called live"
    return (f"merged, not in the running hub (the hub runs from {_HUB_CODE['head'][:7]} "
            f"in its own folder, which does not have this work)")


def note_start() -> None:
    """When this hub started and from what code."""
    global _STARTED
    # A copy of the hub that takes the schedulers over noted both at its own
    # start: its checkout may be ahead of what it runs by now.
    _STARTED = _STARTED or time.time()
    try:
        if not _HUB_CODE["root"]:
            note_hub_code()
    except Exception:       # noqa: BLE001 — unknown code: nothing is called live
        pass


def start_scheduler() -> None:
    """Background loop; settings and project.json are re-read every tick."""
    note_start()

    def loop():
        while True:
            # A restart draining (restart_drain.py) starts nothing new: no
            # digest, board, due, issue, stall, PO-message or point wakes.
            # Each keeps its state on disk and fires after the restart.
            # The scheduler helper has the clock (scheduler_hub.py): it asks for
            # each of these when it is due.
            if _d.restart_drain.holding() or not _d.scheduler_hub.begin("main"):
                time.sleep(TICK_S)
                continue
            try:
                _tick()
            except Exception as e:          # keep the loop alive
                _log(f"scheduler error: {str(e)[:200]}")
            try:
                board.maybe_tick()
            except Exception as e:
                _log(f"board check error: {str(e)[:200]}")
            # The burn rate's history and the brake on new work (pacing.py).
            try:
                _d.pacing.maybe_tick()
            except Exception as e:
                _log(f"pacing check error: {str(e)[:200]}")
            # What a handover says is due at a time (due.py) rides this loop,
            # once a minute whatever a project's interval: a digest that is
            # off, or has nothing new, must not keep a promise from its PO.
            try:
                due.maybe_tick()
            except Exception as e:
                _log(f"due check error: {str(e)[:200]}")
            # New issues and comments of the feedback repo (issues.py): polled
            # every 15 min on a thread of its own, delivered once a minute.
            try:
                issues.maybe_tick()
            except Exception as e:
                _log(f"issues check error: {str(e)[:200]}")
            # A project's Slack channel (#431, slack_channel.py): what became of
            # the PO's own posts, and the answers to a join request. The channel
            # itself is read by Slack Router (#439).
            try:
                _d.slack_channel.maybe_tick()
            except Exception as e:
                _log(f"slack check error: {str(e)[:200]}")
            # A task in a PO project idle with nothing open (stall.py).
            try:
                stall.maybe_tick()
            except Exception as e:
                _log(f"stall check error: {str(e)[:200]}")
            # A running task that does nothing: the PO's line, the column (idle.py).
            try:
                _d.idle.maybe_tick()
            except Exception as e:
                _log(f"idle check error: {str(e)[:200]}")
            # Messages between POs waiting for their PO to be idle (po_messages.py).
            try:
                po_messages.maybe_tick()
            except Exception as e:
                _log(f"PO messages check error: {str(e)[:200]}")
            # Updates and approved verdicts that did not wake their PO,
            # after 30 minutes with no wake to ride (quiet_reports.py).
            try:
                quiet_reports.maybe_tick()
            except Exception as e:
                _log(f"quiet reports check error: {str(e)[:200]}")
            # The person's points still open: one reminder each (points.py).
            try:
                points.maybe_tick()
            except Exception as e:
                _log(f"points check error: {str(e)[:200]}")
            # The nightly comparison of the database with the files (state_db.py).
            try:
                state_db.maybe_tick()
            except Exception as e:
                _log(f"database check error: {str(e)[:200]}")
            # The plan picture follows its tasks' states (plan_picture.py).
            try:
                _d.plan_picture.maybe_tick()
            except Exception as e:
                _log(f"plan picture check error: {str(e)[:200]}")
            _d.scheduler_hub.done("main")
            time.sleep(TICK_S)

    threading.Thread(target=loop, daemon=True, name="po-digest").start()

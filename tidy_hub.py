"""A project's tidy-up in the hub (#539): what the hub knows about its
documents, the background job that prepares a proposal, and the proposal kept
until the person approves or discards it.

tidy.py moves the files, tidy_read.py reads and writes with the models; both
know nothing of the hub. The proposal and the notes of the documents already
read are in ``<state>/tidy/<project id>.json`` and ``...-notes.json``."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

import changes
import durable
import history
import link_check
import prune
import service_hub
import tidy
import tidy_read

DECISIONS_MAX = 600             # the newest: more than a grouping can weigh
DECISION_MIN = 12               # characters; "yes", "ok" say nothing on their own
CARD_HOLDS = "An open question links to it"

_d = None                       # the dashboard module (bind)
_JOBS: dict[str, prune.Job] = {}
_LOCK = threading.Lock()        # of the jobs and of a proposal's read, change and save


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


# --- what the hub knows ---------------------------------------------------------

def _rooms(project: dict) -> list[dict]:
    """The project's chats; its PO's has no project of its own."""
    po = project.get("poRoomId") or None
    return [r for r in _d._task_index() if r.get("projectId") == project["id"] or r["id"] == po]


def open_tasks(project: dict) -> list[dict]:
    """The tasks that are not finished: [{no, title, column}]."""
    out = []
    for r in _rooms(project):
        if r.get("no"):
            column = _d.workflow_of(r)
            if column != "done":
                out.append({"no": r["no"], "title": r.get("title") or "", "column": column})
    return sorted(out, key=lambda t: t["no"])


def held(project: dict) -> dict[str, str]:
    """{path: why} of every file and folder in the project's Documents that a
    question card waiting for an answer links to. A card of any project counts.
    A link to the Documents folder itself holds none of what is in it."""
    docs = os.path.realpath(_d.project_documents_dir(project, persist=False))
    names = {n.lower() for d, ds, fs in os.walk(docs) for n in (*ds, *fs)}
    out: dict[str, str] = {}
    for r in _d._task_index():
        cards = _d.asks.open_cards(r)
        for mid in dict.fromkeys(c["mid"] for c in cards):
            words = [c["question"] for c in cards if c["mid"] == mid]
            text = _d.points._balloon_text(r["id"], mid, {}) or ""
            for ln in link_check.page_links("\n\n".join([text, *words])):
                last = re.split(r"[\\/]", unquote(ln["path"]).rstrip("/\\"))[-1].lower()
                if last not in names:           # most cards: no folder is walked for them
                    continue
                fp, _how = _d.resolve_file_ref_how(ln["path"], r["id"], r.get("cwd") or "", dirs=True)
                if fp is not None and os.path.realpath(fp).startswith(docs + os.sep):
                    out[str(fp)] = CARD_HOLDS
    return out


def title_of(project: dict) -> Callable[[str], tuple[int | None, str]]:
    key = _d.project_keys().get(project["id"], "")
    return lambda name: _d.project_docs.doc_title(name, key)


def made_by_agent(project: dict, home: str) -> Callable[[str], bool] | None:
    """For a documents project: whether agents alone made a file. Both must
    say so: its name (or its folder's) carries a task's number, as an agent's
    documents do, and every version in the file history came from a task. The
    history alone is not enough: it credits what nobody announced to the tasks
    running then. None for a code project, where the documents are the agents'."""
    if project.get("kind") != "documents":
        return None
    number, docs = title_of(project), _d.project_documents_dir(project, persist=False)

    def made(path: str) -> bool:
        if not any(number(part)[0] for part in os.path.relpath(path, docs).split(os.sep)):
            return False
        try:
            seen = history.log(home, os.path.relpath(path, home), limit=history.LOG_MAX)
        except (OSError, ValueError):
            return False
        ents = seen["entries"]
        return bool(ents) and not seen["more"] and all(e["who"]["kind"] == "task" for e in ents)
    return made


def decisions(project: dict) -> list[dict]:
    """What the person said and answered in the project's chats, oldest first:
    [{id, at, text, label}]. A point of the PO's chat keeps its number."""
    out, po = [], project.get("poRoomId") or ""
    for r in _rooms(project):
        led = _d.db_inbox.ledger(r["id"])
        where = f"#{r['no']}" if r.get("no") and r["id"] != po else ""
        for p in led.get("points") or []:
            text = (p.get("text") or "").strip()
            if p.get("state") in ("dropped", "split") or len(text) < DECISION_MIN:
                continue
            mine = r["id"] == po and re.fullmatch(r"P\d+[a-z]?", str(p.get("id") or ""))
            out.append({"id": p["id"] if mine else "", "at": float(p.get("createdAt") or 0), "text": text,
                        "label": p["id"] if mine else f"said in {where or 'the chat'}"})
        for asked in (led.get("asks") or {}).values():
            for a in asked.values():
                said = ". ".join(x for x in (_said(a.get("option")), a.get("comment")) if x)
                if said and a.get("question"):
                    out.append({"id": "", "at": float(a.get("at") or 0), "text": f"{a['question']} -> {said}",
                                "label": "answered" + (f" in {where}" if where else "")})
    out = sorted(out, key=lambda p: p["at"])[-DECISIONS_MAX:]
    n = 0
    for p in out:
        if not p["id"]:
            n += 1
            p["id"] = f"C{n}"
    return out


def _said(option) -> str:
    return ", ".join(map(str, option)) if isinstance(option, list) else str(option or "")


# --- kept in the hub's state ------------------------------------------------------

def _file(pid: str, what: str = "") -> Path:
    if not re.fullmatch(r"[\w-]+", pid):
        raise ValueError("not a project id")
    return _d.DASHBOARD_DIR / "tidy" / f"{pid}{what}.json"


def _read(f: Path) -> dict:
    try:
        got = json.loads(f.read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _keep(f: Path, value: dict, pid: str) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    durable.write_text(f, json.dumps(value, ensure_ascii=False))
    changes.note("tasks", pid)


def proposal(pid: str) -> dict | None:
    """The proposal that waits for the person, or None."""
    p = _read(_file(pid))
    return p if p.get("digest") else None


def discard(pid: str) -> None:
    """The proposal goes; the notes of what was read stay for the next one."""
    with _LOCK:
        _file(pid).unlink(missing_ok=True)
    changes.note("tasks", pid)


def decide(pid: str, seen: str, rel: str, action: str, into: str = "") -> dict:
    """Another decision for one entry of the proposal the person sees (``seen``)."""
    with _LOCK:
        p = proposal(pid)
        if p is None or p["digest"] != seen:
            raise tidy.Refused("The proposal has changed. Look at it again.")
        p = tidy.decide(p, rel, action, into)
        _keep(_file(pid), p, pid)
        return p


# --- the job -------------------------------------------------------------------------

def job(pid: str) -> prune.Job:
    with _LOCK:
        if pid not in _JOBS:
            _JOBS[pid] = prune.Job()
        return _JOBS[pid]


def _ask(model: str, prompt: str, system: str, timeout: int) -> dict:
    # Without the account's connectors: they are 34,000 tokens in every run, and
    # tools within reach of a model that reads what others wrote.
    return service_hub._run_claude(prompt, system=system, timeout=timeout, model=model,
                                   extra_args=("--strict-mcp-config",))


def prepare(project: dict, ask: Callable = _ask) -> bool:
    """Start making a proposal in the background. False when one is being made."""
    j = job(project["id"])
    return j.start("prepare", lambda stop: _prepare(project, j, stop, ask))


def _prepare(project: dict, j: prune.Job, stop: Callable[[], bool], ask: Callable) -> None:
    pid = project["id"]
    home, docs = _d.project_home(project, create=False), _d.project_documents_dir(project, persist=False)
    j.progress("looking")
    tasks = open_tasks(project)
    items = tidy.sort_entries(docs, title_of=title_of(project), open_tasks=[t["no"] for t in tasks],
                              held=held(project), made_by_agent=made_by_agent(project, home))
    notes = _read(_file(pid, "-notes"))
    said = decisions(project)
    try:
        p, spend = tidy_read.make(home, docs, items, notes=notes, decisions=said, tasks=tasks, ask=ask,
                                  save=lambda: _keep(_file(pid, "-notes"), notes, pid), stop=stop, progress=j.progress)
    except tidy_read.Stopped as e:
        j._set(error=str(e))
        return
    if p is not None:
        with _LOCK:
            _keep(_file(pid), p, pid)
    j._set(result={"at": time.time(), "nothing": p is None, "spend": spend})


def approve(project: dict, seen: str) -> dict:
    """Carry out the proposal the person saw. What waits or runs is looked at again now."""
    pid = project["id"]
    with _LOCK:
        p = proposal(pid)
        if p is None or p["digest"] != seen:
            raise tidy.Refused("The proposal has changed. Look at it again.")
        run = tidy.apply(p, seen, held=held(project), open_tasks=[t["no"] for t in open_tasks(project)],
                         title_of=title_of(project), places=_d.protected_places())
        _file(pid).unlink(missing_ok=True)
    changes.note("tasks", pid)
    return run

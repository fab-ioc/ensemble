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
import time
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

import changes
import copies
import digest
import durable
import history
import link_check
import prune
import service_hub
import tempfile
import tidy
import tidy_check
import tidy_read

DECISION_MIN = 12               # characters; "yes", "ok" say nothing on their own
CARD_HOLDS = "An open question links to it"

_d = None                       # the dashboard module (bind)
JOB = prune.Job("tidy job")     # one for the hub: two projects never read side by side
_LOCK = copies.Lock("tidy", long=True)      # of a proposal's read, change and save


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
                path = ln["path"]
                if _last(path) not in names:    # a name can hold a "#"; else it starts a place in the page
                    path = path.rpartition("#")[0]
                if _last(path) not in names:    # most cards: no folder is walked for them
                    continue
                fp, _how = _d.resolve_file_ref_how(path, r["id"], r.get("cwd") or "", dirs=True)
                if fp is not None and os.path.realpath(fp).startswith(docs + os.sep):
                    out[str(fp)] = CARD_HOLDS
    return out


def _last(path: str) -> str:
    return re.split(r"[\\/]", unquote(path).rstrip("/\\"))[-1].lower()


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
    [{id, at, text, label}]. A point of the PO's chat keeps its number. What the
    PO, an agent, answered in the person's place is told apart: ids A1, A2..."""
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
    for a in _read(_file(project["id"], "-answers")).get("answers") or []:
        out.append({"id": "", "at": a["at"], "text": f"{a['question']} -> {a['answer']}",
                    "label": f"answered by {a['by']}" if a.get("by") else "answered", "by": a.get("by") or ""})
    out.sort(key=lambda p: p["at"])
    n = {"A": 0, "C": 0}
    for p in out:
        if not p["id"]:
            kind = "A" if p.get("by") else "C"
            n[kind] += 1
            p["id"] = f"{kind}{n[kind]}"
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
    return p if p.get("digest") and p.get("v") == 2 else None


def discard(pid: str) -> None:
    """The proposal goes; what was read and answered stays for the next one."""
    with _LOCK:
        _file(pid).unlink(missing_ok=True)
    changes.note("tasks", pid)


def _seen(pid: str, seen: str) -> dict:
    """Under _LOCK: the proposal, when it is still the one the person sees."""
    p = proposal(pid)
    if p is None or p["digest"] != seen:
        raise tidy.Refused("The proposal has changed. Look at it again.")
    return p


def decide(pid: str, seen: str, action: str, rel: str = "", one: str = "") -> dict:
    """What the person changes in the proposal they see (``seen``): a document
    (``rel``) stays or goes; a statement, a decision or a line (``one``, its id)
    is still "true" or is "obsolete". No model is needed."""
    with _LOCK:
        p = _seen(pid, seen)
        if not one:
            new = tidy.decide(p, rel, action)
        elif action not in ("true", "obsolete"):
            raise tidy.Refused("That is not a decision for a line.")
        elif any(q.get("state") == "waits" and any(x["id"] == one for x in tidy_read.lines_of(p, q)) for q in p["questions"]):
            raise tidy.Refused("Its answer is being written. Try again when that is done.")
        else:
            new = tidy_read.still_true(p, one) if action == "true" else tidy_read.obsolete(p, one)
        _keep(_file(pid), new, pid)
        return new


def answer(pid: str, seen: str, said: dict[int, str], by: str = "") -> dict:
    """Answers to the proposal's questions, {place in the list: words}. ``by``:
    "" the person, else who. The line of the question is written again in the
    background. An answer is kept for later tidy-ups too."""
    with _LOCK:
        p = _seen(pid, seen)
        qs = [dict(q) for q in p["questions"]]
        kept = _read(_file(pid, "-answers")).get("answers") or []
        for n, words in said.items():
            words = tidy_check.clean(str(words).strip()[:2000])
            if not 0 <= n < len(qs) or not words:
                raise tidy.Refused("There is no such question, or the answer is empty.")
            if qs[n].get("state") == "waits":
                raise tidy.Refused(f"The answer to question {n + 1} is being written.")
            if by and any(k["question"] == qs[n]["text"] and not k.get("by") for k in kept):    # of an earlier one too
                raise tidy.Refused(f"The person has answered this one already: question {n + 1}.")
            qs[n].update(answer=words, by=by, answeredAt=time.time(),
                         state="waits" if tidy_read.lines_of(p, qs[n]) else "written")
            kept = [k for k in kept if k["question"] != qs[n]["text"]] \
                + [{"question": qs[n]["text"], "answer": words, "by": by, "at": time.time()}]
        p = {**p, "questions": qs}
        p["digest"] = tidy.digest(p)
        _keep(_file(pid, "-answers"), {"answers": kept[-200:]}, pid)
        _keep(_file(pid), p, pid)
    _start(pid, "answers", lambda stop: None)           # when a job runs, it writes them at its end
    return p


def _waiting(p: dict | None) -> bool:
    return any(q.get("state") == "waits" for q in (p or {}).get("questions") or ())


def _write_answers(pid: str, stop: Callable[[], bool]) -> dict:
    """Each answer that waits takes the place of its question in the text. The
    person may change other lines meanwhile: only this one is touched."""
    runs = tidy_read.Runs(_ask, stop=stop)
    while not stop():
        q = next((q for q in (proposal(pid) or {}).get("questions") or () if q.get("state") == "waits"), None)
        if q is None:
            break
        JOB.progress("writing", 0, 1)
        new, state = [], "written"
        try:
            new = tidy_read.settle(proposal(pid), q, runs)
        except tidy_read.Stopped as e:
            print(f"[tidy] an answer could not be written: {e}", flush=True)
            state = "failed"
        if stop():
            break                                       # it still waits: the next look goes on with it
        with _LOCK:
            now = proposal(pid)
            if now is None or q not in now["questions"]:
                continue
            if new:
                now = tidy_read.settled(now, q, new)
            now = {**now, "questions": [{**x, "state": state} if x == q else x for x in now["questions"]]}
            now["digest"] = tidy.digest(now)
            _keep(_file(pid), now, pid)
    return runs.spend.total()


# --- the job -------------------------------------------------------------------------

BUSY = "Another tidy-up is being prepared. Try again when it is done."


def _start(pid: str, kind: str, fn: Callable[[Callable[[], bool]], dict | None]) -> bool:
    """``fn`` in the background; what it returns, or why it stopped, is kept with the project's id."""
    def go(stop: Callable[[], bool]) -> None:
        end = {"pid": pid, "kind": kind, "error": ""}
        try:
            end |= fn(stop) or {}
            _write_answers(pid, stop)
        except (tidy_read.Stopped, tidy.Refused) as e:
            end["error"] = str(e)
        except Exception as e:                      # noqa: BLE001 (the page must hear of it)
            print(f"[tidy] {kind} failed: {e!r}", flush=True)
            end["error"] = f"It could not be finished ({type(e).__name__})."
        JOB._set(result={**end, "at": time.time()})
        changes.note("tasks", pid)
    return JOB.start(f"{kind} {pid}", go)


def status(pid: str) -> dict:
    """What the page shows of the job: {running, phase, done, total, busy, last}."""
    s = JOB.snapshot()
    if not s["running"] and _waiting(proposal(pid)):   # answered just as a job ended, or before a restart
        _start(pid, "answers", lambda stop: None)
        s = JOB.snapshot()
    kind, _, of = s["running"].partition(" ")
    mine, last = of == pid, s["result"] or {}
    return {"running": kind if mine else "", "phase": s["phase"] if mine else "", "done": s["done"] if mine else 0,
            "total": s["total"] if mine else 0, "busy": bool(of) and not mine,
            "last": last if last.get("pid") == pid else None}


def cancel(pid: str) -> None:
    if status(pid)["running"]:
        JOB.cancel()


SYSTEM_ARG = 100_000        # bytes; the system takes no longer argument than 128 KB
CODE_DOCS = 60


def _ask(model: str, prompt: str, system: str, timeout: int) -> dict:
    # Without the account's connectors: they are 34,000 tokens in every run, and
    # tools within reach of a model that reads what others wrote.
    if len(system.encode("utf-8")) < SYSTEM_ARG:
        return service_hub._run_claude(prompt, system=system, timeout=timeout, model=model,
                                       extra_args=("--strict-mcp-config",))
    fd, path = tempfile.mkstemp(prefix="tidy-", suffix=".txt")      # readable by this user only
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace") as f:
            f.write(system)
        return service_hub._run_claude(prompt, timeout=timeout, model=model,
                                       extra_args=("--strict-mcp-config", "--system-prompt-file", path))
    finally:
        os.unlink(path)


def _more(project: dict, home: str) -> list[dict]:
    """Texts that are read for the documentation and stay where they are: the
    PO's handover, and what the code says about itself."""
    out, code = [{"rel": "PO-HANDOVER.md", "path": os.path.join(home, "PO-HANDOVER.md")}], project.get("path") or ""
    if code and os.path.isdir(code) and os.path.realpath(code) != os.path.realpath(home):
        docs = os.path.join(code, "docs")
        names = ["README.md", "CLAUDE.md", "AGENTS.md"] + (
            [f"docs/{n}" for n in sorted(os.listdir(docs)) if n.lower().endswith(".md")][:CODE_DOCS] if os.path.isdir(docs) else [])
        out += [{"rel": n, "path": os.path.join(code, n), "code": True} for n in names]
    return [x for x in out if os.path.isfile(x["path"])]


def prepare(project: dict) -> bool:
    """Start making a proposal in the background. False when the hub is making one."""
    return _start(project["id"], "prepare", lambda stop: _prepare(project, stop))


def _prepare(project: dict, stop: Callable[[], bool]) -> dict:
    pid = project["id"]
    home, docs = _d.project_home(project, create=False), _d.project_documents_dir(project, persist=False)
    JOB.progress("looking")
    tasks = open_tasks(project)
    items = tidy.sort_entries(docs, title_of=title_of(project), open_tasks=[t["no"] for t in tasks],
                              held=held(project), made_by_agent=made_by_agent(project, home))
    notes, memo = _read(_file(pid, "-notes")), _read(_file(pid, "-memo"))
    if notes.get("v") != tidy_read.NOTES_V:
        notes = {"v": tidy_read.NOTES_V}

    def save() -> None:
        _keep(_file(pid, "-notes"), notes, pid)
        _keep(_file(pid, "-memo"), dict(memo), pid)
    p, spend = tidy_read.make(home, docs, items, notes=notes, memo=memo, decisions=decisions(project), tasks=tasks, ask=_ask,
                              title=project.get("name") or "", more=_more(project, home),
                              missing=lambda names: tidy_check.missing(names, code=project.get("path") or "", folders=(home, docs)),
                              save=save, stop=stop, progress=JOB.progress)
    if p is not None:
        with _LOCK:
            _keep(_file(pid), p, pid)
        _tell_po(project, p)
    return {"nothing": p is None, "spend": spend}


# --- what an agent hears of it at its start -----------------------------------------------

def start_note(project: dict | None, po: bool = False) -> str:
    """One paragraph that points a new agent to the documentation, "" when the
    project's ROADMAP.md is not one. It says what a reading costs, so that a
    task's agent reads the general part and its own subjects, not everything."""
    try:
        path = _d.roadmap_path(project) if project else None
        text = path.read_text(encoding="utf-8") if path else ""
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    if tidy_read._INTRO not in text[:4000]:
        return ""
    part = tidy_read.READ_TO.search(text[:4000])
    how = (f"Do not read the file whole: all of it is {tidy_read._about(tidy_read.tokens(text))} tokens. Before you {'start' if po else 'plan'}, "
           f"ensemble_get_roadmap gives you {f'the general part, down to “{part[1]}” ({part[2]} tokens),' if part else 'the general part'} and the list of "
           f"subjects; with `subject` it gives one of them. Read only the subjects {'you need' if po else 'your task is about'}.")
    keep = ("Add or change single lines as things change, with ensemble_update_roadmap and `changes`; never write it anew: it holds every decision in force."
            if po else "Its links lead to the sources. Do not change it.")
    return f"What is true about this project today is in {path}: what it is, the plan, how to work here, the decisions in force and why. {how} {keep}"


# --- the PO's part ---------------------------------------------------------------------

def _tell_po(project: dict, p: dict) -> None:
    """The questions of a new proposal go to the project's PO first, when one
    runs: it may know. The person can answer all the same, and alone approves."""
    if not p["questions"]:
        return
    room, ident, _why = digest._po_target(project)
    if room is None:
        return
    n = len(p["questions"])
    head = f"A tidy-up of the documents is prepared and has {n} question{'s' if n > 1 else ''}."
    ask = ("Answer with ensemble_tidy_questions what the roadmap, the tasks or the CEO's own words settle; leave the "
           "rest to the CEO, who also approves the tidy-up on the page. Ask the CEO nothing about it in chat.")
    rows = "\n".join(f"{i}. {_unlinked(q['text'])}" for i, q in enumerate(p["questions"], 1))
    if not _d.chatroom.post_report(room["id"], digest.SENDER, ident, f"**Tidy-up**: {head}\n\n{rows}\n\n{ask}",
                                   {"reportKind": "tidy"}):
        return
    # The questions were written by a model from documents: they are read through
    # the tool, never typed as if the hub had said them.
    sess = _d.ptyrun.get((_d.chatroom.participant(room, ident) or {}).get("ptyId") or "")
    if sess and sess.alive():
        _d._type_input(sess, f"[tidy-up] {head} {ask}")


def _unlinked(text: str) -> str:
    """One line, its links as their words: they start from the Documents folder, not from a chat."""
    return " ".join(re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text).split())


def questions(pid: str) -> dict:
    """What the PO's tool shows: {proposal, questions: [{n, question, about, ...}]}."""
    p = proposal(pid)
    if p is None:
        return {"questions": [], "note": "No tidy-up waits for answers."}
    title = {i["rel"]: i["title"] for i in p["items"]}
    return {"proposal": _name(p), "questions": [
        {"n": n, "question": _unlinked(q["text"]), "documents": [title.get(s, s) for s in q["sources"]][:8],
         "theySay": [p["said"][i]["text"] for x in tidy_read.lines_of(p, q) for i in x["from"] if i in p["said"]][:5]}
        | ({"answer": q["answer"], "answeredBy": q.get("by") or "the CEO"} if q.get("answer") else {})
        for n, q in enumerate(p["questions"], 1)]}


def _name(p: dict) -> str:
    """The same while answers and decisions change the proposal, another for the next one."""
    return f"t{int(p['at'])}"


def po_answer(pid: str, name: str, said: dict[int, str]) -> dict:
    """The PO's answers, {n as :func:`questions` counts them: words}."""
    p = proposal(pid)
    if p is None or _name(p) != name:
        raise tidy.Refused("That proposal is gone. Read the questions again.")
    answer(pid, p["digest"], {n - 1: words for n, words in said.items()}, by="the PO")
    return questions(pid)


def approve(project: dict, seen: str) -> dict:
    """Carry out the proposal the person saw. What waits or runs is looked at again now."""
    _may_approve(project["id"], seen)
    return _approve(project, seen)


def _may_approve(pid: str, seen: str) -> None:
    if status(pid)["running"] or _waiting(proposal(pid)):
        raise tidy.Refused("The proposal is being changed. Look at it again when that is done.")
    with _LOCK:
        _seen(pid, seen)


def _approve(project: dict, seen: str) -> dict:
    pid = project["id"]
    held(project)                       # slow the first time: not under the lock
    with _LOCK:
        run = tidy.apply(_seen(pid, seen), seen, held=held(project), open_tasks=[t["no"] for t in open_tasks(project)],
                         title_of=title_of(project), places=_d.protected_places(), plan_lock=_d._ROADMAP_LOCK)
        _file(pid).unlink(missing_ok=True)
    changes.note("tasks", pid)
    return run


# --- what the page asks for ------------------------------------------------------------

QUIET_FROM = 40         # new documents before the quiet line shows, and again after "Not now"


def _docs(project: dict) -> str:
    return _d.project_documents_dir(project, persist=False)


def _counts(run: dict) -> dict:
    """A run as the page tells it."""
    moved = [i for i in run["items"] if i["state"] == "moved"]
    return {"id": run["id"], "at": run["at"], "state": run["state"], "archived": len(moved),
            "written": sum(w["state"] == "written" for w in run["writes"]),
            "skipped": [{"rel": x.get("rel") or x.get("path"), "why": x.get("why", "")}
                        for x in (*run["items"], *run["writes"]) if x["state"] == "skipped"],
            "problems": run.get("problems") or [], "emptied": bool(run.get("emptied"))}


# A first run on 445 documents, 3.7 million characters with the handover, the roadmap and
# the code's documents, cost 21.54 dollars (2026-12). A page is mostly markup: a ninth is words.
USD_PER_CHAR = 21.54 / 3_700_000
PAGE_WORDS, PAGE_MAX = 0.11, 1_000_000


def first_cost(project: dict) -> int:
    """About how many dollars of usage a first run costs, worked out from the
    sizes of what it reads: nothing is opened. 0 when there is nothing to read."""
    home, docs, size = _d.project_home(project, create=False), _docs(project), 0.0
    files = [os.path.join(home, tidy.ROADMAP), *(x["path"] for x in _more(project, str(home)))]
    files += [os.path.join(d, f) for d, _, fs in os.walk(docs) for f in fs]
    for f in files:
        ext = os.path.splitext(f)[1].lower()
        try:
            n = os.lstat(f).st_size if ext in tidy_read.TEXTS and not os.path.islink(f) else 0
        except OSError:
            continue
        if ext in (".html", ".htm"):
            size += min(n, PAGE_MAX) * PAGE_WORDS       # above that it is pictures
        elif n <= tidy_read.TEXT_MAX:
            size += n
    usd = size * USD_PER_CHAR
    return 0 if not size else max(1, round(usd)) if usd < 10 else 5 * round(usd / 5)


def state(project: dict) -> dict:
    """Small, for a page that asks each second while a job runs. ``run`` is the
    tidy-up that Undo would put back; ``quiet``: show the line that says how
    many documents are new."""
    pid, docs = project["id"], _docs(project)
    live = [r for r in tidy.runs(docs) if r.get("state") != "undone"]
    new, later, p = tidy.new_entries(docs), _read(_file(pid, "-later")), proposal(pid)
    run = live[-1] if live else None
    said = later.get("new", 0) if later.get("run") == (run["id"] if run else "") else 0
    job, put_away = status(pid), tidy.archived(docs)
    first = run is None and p is None and not job["running"]
    return {**job, "new": new, "run": _counts(run) if run else None, "archived": len(put_away),
            "cost": first_cost(project) if first else 0,       # dollars, before a first run only
            "again": first and _file(pid, "-notes").exists(),  # an earlier try read some of it
            "sources": sum(r["source"] for r in put_away),      # what "Empty…" leaves there
            "quiet": new - said >= QUIET_FROM and not p and not job["running"],
            "proposal": {"digest": p["digest"], "at": p["at"]} if p else None}


def _later(project: dict) -> None:
    """"Not now": the line stays away until as many again are new."""
    docs = _docs(project)
    live = [r for r in tidy.runs(docs) if r.get("state") != "undone"]
    _keep(_file(project["id"], "-later"), {"new": tidy.new_entries(docs), "run": live[-1]["id"] if live else ""}, project["id"])


def _undo(project: dict) -> dict:
    with _LOCK:
        run = tidy.undo(_d.project_home(project, create=False), _docs(project), plan_lock=_d._ROADMAP_LOCK)
    changes.note("tasks", project["id"])
    return run


def _in_background(pid: str, kind: str, fn: Callable[[], dict]) -> None:
    if not _start(pid, kind, lambda stop: {"run": _counts(fn())}):
        raise tidy.Refused(BUSY)


def act(project: dict, what: str, data: dict) -> dict:
    """One thing the person does on the page (POST /api/tidy/<what>). Answers
    :func:`state`; what takes long goes on in the background. Raises tidy.Refused."""
    pid, seen, more = project["id"], str(data.get("seen") or ""), {}
    if what == "prepare":
        if not prepare(project):
            raise tidy.Refused(BUSY)
    elif what == "cancel":
        cancel(pid)
    elif what == "decide":
        decide(pid, seen, str(data.get("action") or ""), str(data.get("rel") or ""), str(data.get("id") or ""))
    elif what == "answer":
        n = data.get("n")
        if not isinstance(n, int) or isinstance(n, bool):
            raise tidy.Refused("Name the question.")
        answer(pid, seen, {n: str(data.get("text") or "")})
    elif what == "discard":
        discard(pid)
    elif what == "approve":
        _may_approve(pid, seen)
        _in_background(pid, "approve", lambda: _approve(project, seen))
    elif what == "undo":
        if proposal(pid):
            raise tidy.Refused("A new proposal waits. Approve or discard it first.")
        _in_background(pid, "undo", lambda: _undo(project))
    elif what == "restore":
        docs = _docs(project)
        it = tidy.restore(docs, str(data.get("run") or ""), str(data.get("rel") or ""))
        more["path"] = os.path.join(docs, it["to"])         # an open file view goes there
        changes.note("tasks", pid)
    elif what == "empty":
        if status(pid)["running"]:
            raise tidy.Refused("Wait until the tidy-up is ready.")
        sources = data.get("sources") is True
        if not _start(pid, "empty", lambda stop: {"emptied": tidy.empty(
                _docs(project), _d.project_home(project, create=False), sources=sources)}):
            raise tidy.Refused(BUSY)
    elif what == "later":
        _later(project)
    else:
        raise tidy.Refused("There is no such action.")
    return {**state(project), **more}

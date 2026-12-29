"""Tidy up an initiative: put documents away, bring them back, find them (#539).

A tidy-up is a *proposal* first: a decision for each entry of a project's
Documents folder, and the texts to write. Making one changes nothing in the
project. :func:`apply` carries out exactly the proposal the person approved (it
is named by its digest), and only for the files that are still what they were.

A tidy-up deletes nothing. What is put away is moved to ``Archive/<run>/`` beside
the Documents folder, each file at the path it had, so two tidy-ups never meet
on a name. A file that a new text replaces is copied there first. ``tidy.json``
in that folder says what the run did; it is written before the first move, so
a run cut short can be undone like a finished one. :func:`undo` puts the last
run back, bytes, times and paths, and keeps what the run had written (and what
was typed into it since) under ``Archive/<run>/undone/``. Only :func:`empty`
deletes, on the person's own press; a run it took from can no longer be undone.

:func:`moved_to` answers where a path that is gone is now: old links go on
working. No imports from the hub: dashboard.py hands in what it knows.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Callable, ContextManager, Iterable

import durable
import history
import protected_paths

ARCHIVE = "Archive"
MANIFEST = "tidy.json"
ROADMAP = "ROADMAP.md"
KEEP, PUT_AWAY, LEAVE, READ = "keep", "archive", "leave", "read"
ACTIONS = (KEEP, PUT_AWAY)                  # what the person may choose for an entry
PICTURES = frozenset((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".mp4", ".webm", ".mov"))
_RUN_RE = protected_paths.RUN_RE

_read: dict[str, tuple[tuple, dict]] = {}      # tidy.json -> (its time and size, what it says)
_READ_MAX = 200


class Refused(Exception):
    """Nothing was changed; the text is a sentence for the person."""


def archive_dir(docs_dir: str) -> Path:
    """The archive: beside the Documents folder, so a move is a rename."""
    return Path(docs_dir).parent / ARCHIVE


# --- what a file is -------------------------------------------------------

def fingerprint(path: str) -> dict | None:
    """{sha, files, bytes} of a file or a whole folder; None when it is gone
    or cannot be read. Links are recorded, never followed."""
    h, n, size = hashlib.sha256(), 0, 0

    def one(p: str, rel: str) -> None:
        nonlocal n, size
        if os.path.islink(p):
            h.update(f"L\0{rel}\0{os.readlink(p)}\0".encode("utf-8", "surrogatepass"))
            return
        f, got = hashlib.sha256(), 0
        with open(p, "rb") as fh:
            while chunk := fh.read(1 << 20):
                f.update(chunk)
                got += len(chunk)
        h.update(f"F\0{rel}\0{got}\0{f.hexdigest()}\0".encode("utf-8", "surrogatepass"))
        n, size = n + 1, size + got

    def folder(d: str, rel: str) -> None:
        h.update(f"D\0{rel}\0".encode("utf-8", "surrogatepass"))
        for name in sorted(os.listdir(d)):
            p, r = os.path.join(d, name), f"{rel}/{name}" if rel else name
            if os.path.isdir(p) and not os.path.islink(p):
                folder(p, r)
            else:
                one(p, r)

    try:
        if os.path.isdir(path) and not os.path.islink(path):
            folder(path, "")
        else:
            one(path, "")
    except OSError:
        return None
    return {"sha": h.hexdigest(), "files": n, "bytes": size}


def sha_of(data: bytes) -> str:
    """The ``sha`` that :func:`fingerprint` gives a file of these bytes."""
    return hashlib.sha256(f"F\0\0{len(data)}\0{hashlib.sha256(data).hexdigest()}\0".encode("ascii")).hexdigest()


def _names(path: str, folders: bool = False) -> list[str]:
    """The file names an entry holds (its own, for a file); its folders' too when asked."""
    if not os.path.isdir(path) or os.path.islink(path):
        return [os.path.basename(path)]
    return [n for _, ds, fs in os.walk(path) for n in ((*ds, *fs) if folders else fs)]


# --- the first sort: only what the hub knows, nothing is read ---------------

def sort_entries(docs_dir: str, *, title_of: Callable[[str], tuple[int | None, str]],
                 open_tasks: Iterable[int], held: dict[str, str] | None = None,
                 made_by_agent: Callable[[str], bool] | None = None) -> list[dict]:
    """One decision for each top-level entry of the Documents folder.

    ``title_of(name)`` -> (task number or None, title). ``open_tasks``: numbers
    of the tasks that are not finished. ``held``: {path: reason} of documents to
    leave, those an open question card links to. ``made_by_agent(path)``: given
    for a documents project; an entry it does not vouch for is the person's own.

    An entry that needs its text read has the action ``read``."""
    open_no = set(open_tasks)
    held_forms = [(os.path.normcase(os.path.realpath(p)), why) for p, why in (held or {}).items()]
    known = _known(docs_dir)
    out = []
    try:
        names = sorted(os.listdir(docs_dir), key=str.lower)
    except OSError:
        return []
    for name in names:
        if name.startswith("."):
            continue
        path = os.path.join(docs_dir, name)
        no, title = title_of(name)
        inside = _names(path)
        it = {"rel": name, "title": title, "no": no, "action": READ, "reason": ""}
        out.append(it)

        def say(action: str, reason: str) -> None:
            it.update(action=action, reason=reason)

        if os.path.islink(path):
            say(LEAVE, "A link to another place")
            continue
        why = _held(path, held_forms)
        if why:
            say(LEAVE, why)
            continue
        if name == "PO Plan.html":
            say(KEEP, "The plan drawn from the board")
            continue
        nos = {no} | {title_of(n)[0] for n in _names(path, folders=True)}
        if nos & open_no:
            say(LEAVE, "Its task is not finished")
            continue
        if made_by_agent is not None and not _all_made(path, made_by_agent):
            say(LEAVE, "Not made by an agent")
            continue
        fp = fingerprint(path)
        if fp is None:
            say(LEAVE, "It could not be read")
            continue
        it.update(fp)
        if known.get(name) == fp["sha"]:
            say(KEEP, "Kept last time, not changed since")
        elif not inside:
            say(PUT_AWAY, "An empty folder")
        elif all(os.path.splitext(n)[1].lower() in PICTURES for n in inside):
            say(PUT_AWAY, "Pictures only")
    return out


def _held(path: str, forms: list[tuple[str, str]]) -> str:
    """Why ``path`` is held: it is, holds, or is inside a held path."""
    me = os.path.normcase(os.path.realpath(path))
    for p, why in forms:
        if p == me or p.startswith(me + os.sep) or me.startswith(p + os.sep):
            return why
    return ""


def _all_made(path: str, made: Callable[[str], bool]) -> bool:
    if not os.path.isdir(path):
        return made(path)
    files = [os.path.join(d, f) for d, _, fs in os.walk(path) for f in fs]
    return bool(files) and all(made(f) for f in files)


# --- the proposal ----------------------------------------------------------

def proposal(home: str, docs_dir: str, items: list[dict], writes: Iterable[dict] = (),
             questions: Iterable[dict] = (), **more) -> dict:
    """What the person reviews. ``items``: :func:`sort_entries` with every
    ``read`` decided. ``writes``: {"path": "ROADMAP.md" or a name in Documents,
    "text", "sources": [names or references], "replaces": :func:`sha_of` the
    bytes the text was made from, "" for a new document}: what is there when it
    is carried out must still be that. ``more``: what tidy_read keeps with it;
    ``decided`` of it, the time of the newest decision used, goes to the run."""
    by = {}
    for it in items:
        if it["action"] not in (KEEP, PUT_AWAY, LEAVE):
            raise ValueError(f"no decision for {it['rel']}")
        by[it["rel"]] = it
    ws, paths = [], set()
    for w in writes:
        rel = w["path"]
        if not _plain(rel):
            raise ValueError(f"not a name in Documents: {rel}")
        if not w.get("sources"):
            raise ValueError(f"{rel} names no source")
        if rel.lower() in paths:
            raise ValueError(f"{rel} is written twice")
        paths.add(rel.lower())
        ws.append({"path": rel, "text": w["text"], "sources": list(w["sources"]),
                   "replaces": w["replaces"], "title": w.get("title") or rel})
    p = {**more, "v": 2, "home": str(home), "docs": str(docs_dir), "at": time.time(),
         "items": list(by.values()), "writes": ws, "questions": list(questions)}
    p["digest"] = digest(p)
    return p


def digest(p: dict) -> str:
    """The name of exactly this proposal: any changed decision or word gives another."""
    body = {k: v for k, v in p.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def decide(p: dict, rel: str, action: str) -> dict:
    """The proposal with another decision for one entry."""
    if action not in ACTIONS:
        raise Refused("That is not a decision for a document.")
    items, found = [], False
    for it in p["items"]:
        if it["rel"] == rel:
            found = True
            if it["action"] == LEAVE:
                raise Refused(f"“{rel}” is left alone: {it['reason']}.")
            it = {**it, "action": action, "reason": "Your choice"}
        items.append(it)
    if not found:
        raise Refused(f"“{rel}” is not in this proposal.")
    out = {**p, "items": items}
    out["digest"] = digest(out)
    return out


def _plain(name: str) -> bool:
    """A single name: no folder, no way out of one."""
    return bool(name) and name not in (".", "..") and not re.search(r"[/\\:\0]", name)


def _target(home: str, docs_dir: str, rel: str) -> str:
    return os.path.join(home if rel == ROADMAP else docs_dir, rel)


# --- doing it ----------------------------------------------------------------

def _save(folder: Path, run: dict) -> None:
    durable.write_text(folder / MANIFEST, json.dumps(run, indent=1))


def _manifest(path: Path) -> dict | None:
    """What a run's tidy.json says; read again only when it changed."""
    try:
        st = os.stat(path)
        key, name = (st.st_mtime_ns, st.st_size, st.st_ino), str(path)
        hit = _read.get(name)
        if not hit or hit[0] != key:
            run = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(run, dict):
                return None
            if len(_read) >= _READ_MAX:
                _read.clear()
            hit = _read[name] = (key, run)
        return hit[1]
    except (OSError, ValueError):
        return None


def _move(src: str, dst: str) -> None:
    """A rename that never lands on something."""
    if os.path.lexists(dst):
        raise FileExistsError(f"{dst} exists")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.rename(src, dst)


def _copy(src: str, dst: Path) -> None:
    """A copy with the times of ``src``; ``dst`` is there whole or not at all."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(f".{dst.name}.part")
    part.unlink(missing_ok=True)
    with open(src, "rb") as a, open(part, "wb") as b:
        shutil.copyfileobj(a, b)
        b.flush()
        os.fsync(b.fileno())
    shutil.copystat(src, part)
    os.replace(part, dst)


def _sha(path: str) -> str:
    """The sha of what is at ``path``; "" when nothing is, or it cannot be read."""
    fp = fingerprint(path) if os.path.lexists(path) else None
    return fp["sha"] if fp else ""


def runs(docs_dir: str) -> list[dict]:
    """The tidy-ups of this archive, oldest first."""
    base, out = archive_dir(docs_dir), []
    try:
        names = [n for n in os.listdir(base) if _RUN_RE.match(n)]
    except OSError:
        return []
    for n in names:
        run = _manifest(base / n / MANIFEST)
        if run:
            out.append({**run, "id": n})
    out.sort(key=lambda r: (r.get("at") or 0, r["id"]))
    return out


def _new_run(base: Path) -> str:
    day, n = time.strftime("%Y-%m-%d"), 1
    base.mkdir(parents=True, exist_ok=True)
    while True:
        rid = day if n == 1 else f"{day}-{n}"
        try:
            (base / rid).mkdir()
            return rid
        except FileExistsError:
            n += 1


def apply(p: dict, approved: str, *, held: dict[str, str] | None = None,
          open_tasks: Iterable[int] = (), title_of: Callable[[str], tuple[int | None, str]] | None = None,
          places: Iterable[tuple[str, str]] = (), plan_lock: ContextManager | None = None) -> dict:
    """Carry out ``p``, which the person approved by its digest. ``held`` and
    ``open_tasks`` are what they are now, not when the proposal was made.
    ``plan_lock``: what whoever else writes ROADMAP.md holds.
    Returns the run: its items' ``state`` is moved, or skipped with ``why``."""
    if not approved or approved != digest(p):
        raise Refused("This is not the proposal that was approved. Nothing was changed.")
    home, docs = p["home"], p["docs"]
    held_forms = [(os.path.normcase(os.path.realpath(x)), why) for x, why in (held or {}).items()]
    open_no, places = set(open_tasks), list(places)
    base = archive_dir(docs)
    texts = [w["text"].encode("utf-8") for w in p["writes"]]

    def stays(path: str, rel: str, no: int | None = None) -> str:
        """Why it may not be touched now."""
        nos = {title_of(n)[0] for n in [rel, *_names(path, folders=True)]} if title_of else {no}
        return _held(path, held_forms) or ("Its task is not finished" if nos & open_no else "")

    with history.lock(home):
        if any(r.get("proposal") == approved and r.get("state") != "undone" for r in runs(docs)):
            raise Refused("This proposal was already carried out.")
        rid = _new_run(base)
        folder = base / rid
        run = {"v": 1, "at": time.time(), "proposal": approved, "state": "applying", "docs": docs, "home": home,
               "decided": p.get("decided") or 0,
               "began": p.get("began") or 0,
               "unread": p.get("unread") or [],
               "running": p.get("running") or [],       # the tasks that were not finished then
               "planned": p.get("planned") or [],       # the lines of the plan made from them alone
               "kept": {i["rel"]: i.get("sha", "") for i in p["items"] if i["action"] == KEEP},
               "left": [i["rel"] for i in p["items"] if i["action"] == LEAVE],
               "items": [{k: i.get(k, "") for k in ("rel", "title", "no", "reason", "sha", "into", "taken")}
                         | {"state": "planned"} for i in p["items"] if i["action"] == PUT_AWAY],
               "writes": [{"path": w["path"], "sources": w["sources"], "replaces": w["replaces"],
                           "sha": sha_of(data), "state": "planned"} for w, data in zip(p["writes"], texts)]}
        _save(folder, run)
        protected_paths.forget()                        # the new folder is protected from now on

        def skip(x: dict, why: str) -> None:
            x.update(state="skipped", why=why)

        # The new texts first: when one cannot be written, its sources stay.
        failed = set()

        def write(w: dict, data: bytes) -> None:
            path, old = _target(home, docs, w["path"]), folder / "replaced" / w["path"]
            why = stays(path, w["path"]) if w["path"] != ROADMAP else ""
            now = fingerprint(path) if os.path.lexists(path) else None
            if why:
                return skip(w, why)
            if os.path.lexists(path) and (now is None or os.path.islink(path) or os.path.isdir(path)):
                return skip(w, "Something else has this name now")
            if now:
                _copy(path, old)
            if (_sha(str(old)) if now else "") != w["replaces"]:        # the copy: exactly what is replaced
                old.unlink(missing_ok=True)
                return skip(w, "It changed after the proposal was made")
            durable.write_text(Path(path), data)
            w["state"] = "written"

        with plan_lock or contextlib.nullcontext():
            for w, data in zip(run["writes"], texts):
                try:
                    write(w, data)
                except OSError as e:
                    skip(w, f"It could not be written: {e.strerror or e}")
                if w["state"] == "skipped":
                    failed.add(w["path"])
                _save(folder, run)
        for it in run["items"]:
            src = os.path.join(docs, it["rel"])
            why = (not _plain(it["rel"]) and "Not a name in Documents"
                   or stays(src, it["rel"], it["no"])
                   or protected_paths.refusal(src, places)
                   or (it["into"] in failed and f"“{it['into']}” was not written"))
            if why:
                skip(it, why)
                continue
            now = fingerprint(src)
            if now is None or now["sha"] != it["sha"]:
                skip(it, "It changed after the proposal was made" if now else "It is no longer there")
                continue
            try:
                _move(src, str(folder / "Documents" / it["rel"]))
                it["state"] = "moved"
            except OSError as e:
                skip(it, f"It could not be moved: {e.strerror or e}")
        run["state"] = "applied"
        _save(folder, run)
        return {**run, "id": rid}


def _load(docs_dir: str, rid: str) -> dict:
    for r in runs(docs_dir):
        if r["id"] == rid:
            return copy.deepcopy(r)     # the kept manifest is not ours to change
    raise Refused("There is no such tidy-up.")


def _free(path: str, word: str = "restored") -> str:
    """``path``, or the first name beside it that nothing has."""
    if not os.path.lexists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 1
    while True:
        p = f"{stem} ({word}{'' if n == 1 else f' {n}'}){ext}"
        if not os.path.lexists(p):
            return p
        n += 1


def _bring_back(run: dict, it: dict, folder: Path) -> bool:
    """One archived entry to where it was, or beside what is there now."""
    src = str(folder / "Documents" / it["rel"])
    if not os.path.lexists(src):
        return False
    dst = _free(os.path.join(run["docs"], it["rel"]))
    _move(src, dst)
    it.update(state="restored", to=os.path.basename(dst))
    return True


def restore(docs_dir: str, rid: str, rel: str) -> dict:
    """Bring one archived entry back. ``to`` is the name it has now."""
    run = _load(docs_dir, rid)
    with history.lock(run["home"]):
        run = _load(docs_dir, rid)
        folder = archive_dir(docs_dir) / rid
        run["docs"] = docs_dir              # the project may have moved since
        for it in run["items"]:
            if it["rel"] == rel:
                try:
                    if _bring_back(run, it, folder):
                        _save(folder, {k: v for k, v in run.items() if k != "id"})
                        return it
                except OSError as e:
                    raise Refused(f"“{rel}” could not be brought back: {e.strerror or e}.")
        raise Refused(f"“{rel}” is not in the archive.")


def _take_back(w: dict, path: str, old: Path, aside: Path, note: Callable[[], None]) -> None:
    """One text a run wrote, or was about to: what was there before it is there
    again, and what is there now is kept in ``aside``. Raises OSError with the
    reason when that cannot be done; nothing is overwritten then.

    ``back`` in ``w`` is saved by ``note`` right before the one step that puts
    the text back: an undo cut short after it knows that this text is done, and
    what is at ``path`` since then is somebody's own."""
    there, now = os.path.lexists(path), _sha(path)
    if not w["replaces"]:
        if w.get("back") and os.path.lexists(aside.with_name(w["back"])):
            return
        if there and not now and w["state"] == "planned":
            raise OSError("it cannot be read now")
        # planned: the run was cut short; without its words the file is somebody else's
        if there and (w["state"] == "written" or now == w["sha"]):
            to = _free(str(aside), "later")
            w["back"] = os.path.basename(to)
            note()
            _move(path, to)
        return
    if w.get("back") and not os.path.lexists(old):
        return
    if there and not now:                               # its words could not be kept
        raise OSError("it cannot be read now")
    if now == w["replaces"]:                            # never written, or the same words
        if _sha(str(old)) == now:
            w["back"] = old.name
            note()
            os.replace(old, path)                       # with the times it had
        return
    if not old.exists():
        if w["state"] == "planned":                     # the run did not get to it
            return
        raise OSError("its earlier text is not in the archive")
    if _sha(str(old)) != w["replaces"]:
        raise OSError("its earlier text in the archive is damaged")
    if there and _sha(str(aside)) != now:
        _copy(path, Path(_free(str(aside), "later")))
    w["back"] = old.name
    note()
    os.replace(old, path)


def undo(home: str, docs_dir: str, *, plan_lock: ContextManager | None = None) -> dict:
    """Put the last tidy-up back whole. Can be called again when it was cut short."""
    with history.lock(home):
        live = [r for r in runs(docs_dir) if r.get("state") != "undone"]
        if not live:
            raise Refused("There is no tidy-up to undo.")
        run = copy.deepcopy(live[-1])
        if run.get("emptied"):                          # never the run before it: its texts have been replaced since
            raise Refused("The archive was emptied, so the last tidy-up can no longer be undone.")
        rid = run.pop("id")
        folder = archive_dir(docs_dir) / rid
        run.update(docs=docs_dir, home=home, state="undoing")
        _save(folder, run)
        problems = []
        # What the run wrote goes aside first: an entry may need its name.
        with plan_lock or contextlib.nullcontext():
            for w in run["writes"]:
                if w["state"] not in ("written", "planned"):
                    continue
                try:
                    _take_back(w, _target(home, docs_dir, w["path"]), folder / "replaced" / w["path"],
                               folder / "undone" / w["path"], lambda: _save(folder, run))
                    w["state"] = "undone"
                except OSError as e:
                    problems.append(f"{w['path']}: {e.strerror or e}")
                _save(folder, run)
        lost = []
        for it in run["items"]:
            if it["state"] in ("moved", "planned"):
                try:
                    # moved, and neither here nor there (an undo cut short may have brought it back): gone, and no other undo finds it
                    if not _bring_back(run, it, folder) and it["state"] == "moved" and not os.path.lexists(os.path.join(run["docs"], it["rel"])):
                        it["state"] = "deleted"
                        lost.append(f"{it['rel']}: it is no longer in the archive")
                except OSError as e:
                    problems.append(f"{it['rel']}: {e.strerror or e}")
        if not problems:
            run["state"] = "undone"
        _save(folder, run)
        return {**run, "id": rid, "problems": problems + lost}


def empty(docs_dir: str, home: str, *, sources: bool = False) -> dict:
    """Delete what is in the archive for good: the person's own press. Documents
    that the documentation names as a source stay unless ``sources``. Each run is
    marked before anything of it goes, so one cut short is finished by the next
    press. Returns {"deleted", "stayed", "problems"}."""
    deleted, stayed, problems = 0, 0, []
    with history.lock(home):
        named = {(a["run"], a["rel"]) for a in archived(docs_dir) if a["source"]} if not sources else set()
        for r in runs(docs_dir):
            run = copy.deepcopy(r)
            rid = run.pop("id")
            folder = archive_dir(docs_dir) / rid
            if run["state"] in ("applying", "undoing"):
                problems.append(f"{rid}: it was cut short. Undo it first")
                continue
            goes = [it for it in run["items"] if it["state"] == "moved" and os.path.lexists(folder / "Documents" / it["rel"])]
            stayed += sum((rid, it["rel"]) in named for it in goes)
            goes = [it for it in goes if (rid, it["rel"]) not in named]
            olds = [folder / d for d in ("replaced", "undone") if os.path.lexists(folder / d)]
            if not goes and not olds:
                continue
            run["emptied"] = time.time()
            for it in run["items"]:                     # gone in a press that was cut short
                if it["state"] == "moved" and not os.path.lexists(folder / "Documents" / it["rel"]):
                    it["state"] = "deleted"
            _save(folder, run)
            for it in goes:
                try:
                    _delete(folder / "Documents" / it["rel"], folder)
                    it["state"] = "deleted"
                    deleted += 1
                except OSError as e:
                    problems.append(f"{it['rel']}: {e.strerror or e}")
            for d in olds:
                try:
                    _delete(d, folder)
                except OSError as e:
                    problems.append(f"{d.name}: {e.strerror or e}")
            _save(folder, run)
    return {"deleted": deleted, "stayed": stayed, "problems": problems}


def _delete(path: Path, folder: Path) -> None:
    """One thing inside a run's own folder. A link is removed, never followed."""
    if _under(str(path), str(folder)) is None or os.path.islink(folder) or os.path.islink(path.parent):
        raise OSError("it is not in the archive")
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


# --- finding -------------------------------------------------------------

def _known(docs_dir: str) -> dict[str, str]:
    """{name: sha} of what the last tidy-up kept or wrote."""
    live = [r for r in runs(docs_dir) if r.get("state") == "applied"]
    if not live:
        return {}
    r = live[-1]
    return {**r.get("kept", {}), **{w["path"]: w["sha"] for w in r["writes"] if w["state"] == "written"}}


def written(docs_dir: str) -> set[str]:
    """The names of the documents that tidy-ups wrote and nobody undid."""
    return {w["path"] for r in runs(docs_dir) if r.get("state") == "applied"
            for w in r["writes"] if w["state"] == "written"}


def new_entries(docs_dir: str) -> int:
    """How many entries came since the last tidy-up (all, before the first).
    Names only: nothing is opened."""
    try:
        names = {n for n in os.listdir(docs_dir) if not n.startswith(".")}
    except OSError:
        return 0
    live = [r for r in runs(docs_dir) if r.get("state") == "applied"]
    if live:
        r = live[-1]
        names -= set(r.get("kept", {})) | set(r.get("left", ())) | {w["path"] for w in r["writes"]}
        names -= {i.get("to") or i["rel"] for i in r["items"] if i["state"] in ("restored", "skipped")}
    return len(names)


def archived(docs_dir: str) -> list[dict]:
    """What is in the archive now, the newest tidy-up first. ``replaced``: the
    old words of a document that has new ones; it is read there, and comes back
    with Undo only. ``source``: the documentation names it as one."""
    out, live = [], runs(docs_dir)
    sources = {s for r in live if r.get("state") != "undone" for w in r["writes"] if w["state"] == "written" for s in w["sources"]}
    for r in reversed(live):
        base = archive_dir(docs_dir) / r["id"] / "Documents"
        for it in r["items"]:
            p = base / it["rel"]
            if it["state"] in ("moved", "planned") and os.path.lexists(p):
                out.append({"run": r["id"], "at": r["at"], "rel": it["rel"], "title": it["title"], "no": it["no"],
                            "reason": it["reason"], "into": it["into"], "path": str(p), "replaced": False,
                            "source": it["rel"] in sources})
        for w in r["writes"]:
            p = archive_dir(docs_dir) / r["id"] / "replaced" / w["path"]
            if r.get("state") != "undone" and w["state"] == "written" and w["replaces"] and p.is_file():
                out.append({"run": r["id"], "at": r["at"], "rel": w["path"], "title": os.path.splitext(w["path"])[0],
                            "no": None, "reason": "Its words before this tidy-up", "into": w["path"], "path": str(p),
                            "replaced": True, "source": False})
    return out


def _under(path: str, base: str) -> str | None:
    """``path`` relative to ``base``, or None when it is not inside it."""
    a, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(base))
    if not a.startswith(b.rstrip(os.sep) + os.sep):
        return None
    return os.path.normpath(path)[len(b.rstrip(os.sep)) + 1:]


def moved_to(path: str, docs_dir: str) -> str:
    """Where the file that was at ``path`` is now, or "" when no tidy-up moved
    it. A path inside the archive (a link between two archived documents) is
    looked for where it was too: its neighbour may have stayed."""
    if not docs_dir or not path:
        return ""
    rel = _under(path, docs_dir)
    if rel is None:
        inner = _under(path, str(archive_dir(docs_dir)))
        parts = inner.split(os.sep) if inner else []
        if len(parts) < 3 or parts[1] != "Documents" or not _RUN_RE.match(parts[0]):
            return ""
        rel = os.sep.join(parts[2:])
        was = os.path.join(docs_dir, rel)
        if os.path.lexists(was):
            return was
    top, _, rest = rel.partition(os.sep)
    same = os.path.normcase
    for r in reversed(runs(docs_dir)):
        base = archive_dir(docs_dir) / r["id"]
        for it in r["items"]:
            if same(it["rel"]) != same(top):
                continue
            for root in (base / "Documents" / it["rel"], Path(docs_dir) / (it.get("to") or it["rel"])):
                p = os.path.join(root, rest) if rest else str(root)
                if os.path.lexists(p):
                    return p
        if not rest and any(same(w["path"]) == same(top) for w in r["writes"]):
            p = base / "undone" / top
            if p.exists():
                return str(p)
    return ""

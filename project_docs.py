"""A project's Documents folder: where its tasks' reports and design notes live.

Task folders hold working notes (TASK-HANDOVER.md, REVIEW-LOG.md) and
checkouts; the project's knowledge — a task's deliverable report, a design
decision — goes in one folder per project, in its home, named by the task's
reference: ``ED-<no>-<short-title>.html`` (a static page, for anything that
can be shown) or ``.md`` (text), or a folder ``ED-<no>-<title>/`` for several
files (P371; simple names, GitHub issue 79, file_names.py). Older ones are
``#<no> <short title>.md``: both are read.
The Workspace opens on it, newest first.

The folder's name is chosen once and kept in the project's project.json
(``documentsDir``): ``Documents`` unless the folder already holds something of
that name that is not ours (a documents project's own files), then the next
free candidate. This module is plain file work, so tools/migrate_reports.py
and the tests use it without the hub.
"""
from __future__ import annotations

import bounded
import copy
import itertools
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import unquote

import file_names
import folder_reader
import fslinks
import readable_names

DEFAULT_NAME = "Documents"
# For a documents project the folder is the CEO's own: a name already there is
# his, never taken over.
CANDIDATES = ("Documents", "Task documents", "Ensemble documents")
# What the list leaves out: pictures and media are part of a document, reached
# from it, not documents of their own.
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
             ".mp4", ".webm", ".mov", ".mp3", ".wav"}
LIST_MAX = 1000
_NO_RE = re.compile(r"^#(\d+)(?:\s+|$)")
# A simple name's task reference: ED-12-short-title (file_names.py), read
# only with the project's own key, so PO-2026-..., RFC-2616-... and
# COVID-19-... keep their plain titles.
_REF_NO_TAIL = r"-(\d+)(?:[-_]+|$)"
_NAME_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def valid_name(name: str) -> bool:
    """A plain folder name: no separators, not . or .., not hidden."""
    n = (name or "").strip()
    return bool(n) and n not in (".", "..") and not n.startswith(".") and not _NAME_BAD.search(n)


def _is_task_folder(p: Path) -> bool:
    try:
        return (p / "task.json").is_file()
    except OSError:
        return False


def choose_name(home: str, documents_project: bool) -> str:
    """The name a project's Documents folder gets, the first time it is asked
    for. A code project's home holds only what the hub and its tasks write, so
    an existing ``Documents`` there is ours unless it is a task's folder. A
    documents project's home is the CEO's folder: only a name not there yet."""
    for i, cand in enumerate(CANDIDATES + tuple(f"Ensemble documents {n}" for n in range(2, 50))):
        p = Path(home) / cand
        try:
            exists = p.exists()
        except OSError:
            exists = True
        if not exists:
            return cand
        if not documents_project and i == 0 and p.is_dir() and not _is_task_folder(p):
            return cand
    return "Ensemble documents 50"


def doc_title(name: str, key: str = "") -> tuple[int | None, str]:
    """The task number and the title a Documents entry names:
    ``#12 Short title.md`` -> (12, "Short title"); with the project's key
    ``ED``, ``ED-12-short-title.md`` -> (12, "short-title"). Another prefix
    (``PO-2026-11-30-review.md``) names no task."""
    stem = name
    for ext in (".md", ".markdown"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    else:
        stem = os.path.splitext(stem)[0] if "." in stem[1:] else stem
    m = _NO_RE.match(stem) or (re.match(re.escape(key) + _REF_NO_TAIL, stem) if key else None)
    if not m:
        return None, stem.strip() or name
    rest = stem[m.end():].strip()
    return int(m.group(1)), rest or stem


class TooMany(Exception):
    """More entries than the caller wants walked here."""


def _walk(base: Path, max_depth: int, left: list[int] | None = None):
    """Files under base, depth first, hidden ones and dirs left out.
    ``left``: [entries that may still be looked at]; TooMany past it."""
    stack = [(base, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            if left is None:
                kids = list(os.scandir(d))
            else:
                with os.scandir(d) as it:
                    kids = list(itertools.islice(it, left[0] + 1))
                left[0] -= len(kids)
                if left[0] < 0:
                    raise TooMany
        except OSError:
            continue
        for e in kids:
            if e.name.startswith("."):
                continue
            try:
                if fslinks.is_dir(e):
                    if depth < max_depth:
                        stack.append((Path(e.path), depth + 1))
                elif e.is_file(follow_symlinks=False):
                    yield e
            except OSError:
                continue


def list_documents(docs_dir: str, code_docs: str = "", limit: int = LIST_MAX, key: str = "",
                   most: int | None = None) -> dict:
    """The project's documents, newest first: every file of the Documents
    folder (media left out: a picture belongs to the document that shows it),
    and the Markdown under the main checkout's docs/ folder, marked inCode.

    Each item: path (absolute), rel (under its folder), title, no (the task
    number its top-level entry names, or None), group (the title of the
    ``#<no> <title>/`` folder it is in, or ""), mtime, size, inCode.
    ``key``: the project's key, for ``<key>-<no>-<title>`` names.
    ``most``: raise TooMany when the folders hold more entries than this."""
    items: list[dict] = []
    stats: dict[str, os.stat_result] = {}
    left = None if most is None else [most]
    base = Path(docs_dir) if docs_dir else None
    if base and base.is_dir():
        for e in _walk(base, 6, left):
            if os.path.splitext(e.name)[1].lower() in MEDIA_EXT:
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            stats[e.path] = st
            rel = _rel(e.path, base)
            top = rel.split("/", 1)[0]
            no, title = doc_title(e.name, key)
            group = ""
            if "/" in rel:
                no, group = doc_title(top, key)
            items.append({"path": e.path, "rel": rel, "title": title, "no": no, "group": group,
                          "mtime": int(st.st_mtime), "size": st.st_size, "inCode": False})
    cbase = Path(code_docs) if code_docs else None
    if cbase and cbase.is_dir():
        for e in _walk(cbase, 6, left):
            if os.path.splitext(e.name)[1].lower() not in (".md", ".markdown"):
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            stats[e.path] = st
            rel = _rel(e.path, cbase)
            items.append({"path": e.path, "rel": "docs/" + rel, "title": doc_title(e.name)[1], "no": None,
                          "group": "", "mtime": int(st.st_mtime), "size": st.st_size, "inCode": True})
    items.sort(key=lambda x: (-x["mtime"], x["rel"].lower()))
    for it in items[:limit]:        # only what is shown is opened for its name
        it.update(_readable(it["path"], os.path.basename(it["path"]), stats[it["path"]],
                            checkout=False if it["inCode"] else None, key=key))
    return {"dir": docs_dir, "exists": bool(base and base.is_dir()),
            "codeDocs": code_docs if cbase and cbase.is_dir() else "",
            "items": items[:limit], "truncated": len(items) > limit}


def _readable(path: str, name: str, st, checkout: bool | None = None, key: str = "") -> dict:
    """``readable``: the name a person reads for the file (issue 79: its
    heading or title, else its name with spaces), only when it differs from
    the file's name; ``ref``: the task reference a simple name starts with
    (``ED-24-…``, file_names.task_ref_of), only with the project's own key,
    as doc_title reads it. The page shows ``readable`` over ``title`` when
    there is one, so an older ``#12 Title.md`` with no heading reads as before."""
    out: dict = {}
    ref = file_names.task_ref_of(name)
    if ref and key and ref.split("-", 1)[0] == key.upper():
        out["ref"] = ref
    got = readable_names.readable_name(path, is_dir=False, size=st.st_size,
                                       mtime_ns=st.st_mtime_ns, checkout=checkout)
    if got != name:
        out["readable"] = got
    return out


def _rel(path: str, base: Path) -> str:
    """``path`` (found by _walk under ``base``) relative to it, with forward
    slashes: os.path.relpath's answer without its cost per file (#305)."""
    b = str(base)
    if path.startswith(b) and path[len(b):len(b) + 1] in ("\\", "/"):
        return path[len(b) + 1:].replace("\\", "/")
    return os.path.relpath(path, base).replace("\\", "/")


# list_documents_cached: {(docs_dir, code_docs, limit): (built at, the folders' mtimes then, answer)}
_LIST_CACHE: dict[tuple, tuple[float, tuple, dict]] = bounded.BoundedDict(  # #485: fresh 5 s
    1000, name="project_docs.lists", max_age_s=300)
_LIST_LOCK = threading.Lock()
_LIST_BUILDS: dict[tuple, threading.Lock] = {}
_LONG: set[tuple] = set()       # the keys whose folders folder_reader walks
LIST_TTL_S = 5.0     # an edit in place, or a file deeper down, shows after this


def _folder_sig(*dirs: str) -> tuple:
    out = []
    for d in dirs:
        try:
            out.append(os.stat(d).st_mtime_ns if d else None)
        except OSError:
            out.append(None)
    return tuple(out)


def _fresh_readable(items: list[dict]) -> None:
    """A heading or page title edited in place changes no folder's mtime, so
    a kept list would show the old one (#447): look again at the files whose
    readable name comes from what they say. One stat each; a file read only
    when its version changed (readable_names keeps the rest)."""
    for it in items:
        path = it.get("path") or ""
        ext = os.path.splitext(path)[1].lower()
        if ext not in readable_names.MARKDOWN and ext not in readable_names.PAGES:
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        got = _readable(path, os.path.basename(path), st,
                        checkout=False if it.get("inCode") else None)
        it.pop("readable", None)
        if "readable" in got:       # the name, and so its ref, did not change
            it["readable"] = got["readable"]


def list_documents_cached(docs_dir: str, code_docs: str = "", limit: int = LIST_MAX, key: str = "") -> dict:
    """list_documents, kept LIST_TTL_S while neither folder's own mtime
    changes (a report added, removed or renamed at its top shows at once),
    one walk at a time per folder pair (#305: the Documents page polls it,
    and a big folder took seconds per call on a busy hub). A deep copy each
    call, so callers may change it.

    Folders of more than folder_reader.SMALL entries are walked by a program
    of its own (ED-522), and nothing is kept past the requests that waited for
    it: an answer is always from a walk begun after its request came, so no
    file needs another look here."""
    came = time.monotonic()
    proj_key = key
    key = (docs_dir, code_docs, limit, proj_key)

    def hit():
        now = time.monotonic()
        sig = _folder_sig(docs_dir, code_docs)
        with _LIST_LOCK:
            got = _LIST_CACHE.get(key)
        if got is not None and got[1] == sig and now - got[0] < LIST_TTL_S:
            if key not in _LONG or got[0] >= came:
                return got[2]
        return None

    def build_list():
        if key not in _LONG:
            try:
                return list_documents(docs_dir, code_docs, limit, proj_key, most=folder_reader.SMALL)
            except TooMany:
                if len(_LONG) > 1000:
                    _LONG.clear()
                _LONG.add(key)
        return (folder_reader.run("documents", docs_dir, code_docs, limit, proj_key,
                                  [str(p) for p in readable_names.not_checkouts() if p])
                or list_documents(docs_dir, code_docs, limit, proj_key))

    out = hit()
    if out is None:
        with _LIST_LOCK:
            build = _LIST_BUILDS.setdefault(key, threading.Lock())
        with build:
            out = hit()
            if out is None:
                now, sig = time.monotonic(), _folder_sig(docs_dir, code_docs)
                out = build_list()
                with _LIST_LOCK:
                    _LIST_CACHE[key] = (now, sig, out)
    # Every answer, kept or just built (a file saved while another request's
    # walk ran), looks again at what headings say now (#447 review 2).
    out = copy.deepcopy(out)
    if key not in _LONG:
        _fresh_readable(out["items"])
    return out


# ---- Migration: copy the reports task folders hold into Documents -------------

KEEP_IN_TASK = {"task-handover.md", "review-log.md"}
# Task-root folders that are never a report's: checkouts, agents' clones,
# tooling.
SKIP_DIRS = {"repo", "claude", "codex", "node_modules", "__pycache__", "venv", ".venv"}
# A browser profile a review left behind is not a report.
_PROFILE_MARKS = ("Local State", "Default", "Crashpad", "Preferences", "Cookies")
SUBFOLDER_MAX_BYTES = 50 * 1024 * 1024


def folder_title(no: int, title: str, max_len: int = 80) -> str:
    """``#<no> <title>`` made safe as a folder name."""
    t = _NAME_BAD.sub(" ", title or "").strip().rstrip(". ")
    t = re.sub(r"\s+", " ", t)
    if len(t) > max_len:
        t = t[:max_len].rsplit(" ", 1)[0].rstrip(" .,;:-") or t[:max_len]
    return f"#{no} {t}".rstrip() if t else f"#{no}"


def _subfolder_skip(p: Path) -> str:
    """Why a task-root folder is not a report's, or ""."""
    name = p.name
    if name.startswith("."):
        return "hidden"
    if name.lower() in SKIP_DIRS:
        return "a checkout or an agent's folder"
    if (p / ".git").exists():
        return "a git repository"
    if _is_task_folder(p):
        return "a task's folder"
    total = 0
    for root, dirs, files in fslinks.walk(p):
        if any(m in files or m in dirs for m in _PROFILE_MARKS):
            return "a browser profile"
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
            if total > SUBFOLDER_MAX_BYTES:
                return "over 50 MB"
    if total == 0:
        return "empty"
    return ""


def task_folders(home: str) -> list[dict]:
    """The task folders of a project home: each folder holding a task.json
    with a number. [{dir, no, title}], by number."""
    import json
    out = []
    try:
        kids = sorted(Path(home).iterdir(), key=lambda c: c.name.lower())
    except OSError:
        return out
    for d in kids:
        tj = d / "task.json"
        try:
            if not d.is_dir() or not tj.is_file():
                continue
            meta = json.loads(tj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        no = meta.get("no") if isinstance(meta, dict) else None
        if not isinstance(no, int) or no <= 0:
            continue
        out.append({"dir": str(d), "no": no, "title": str(meta.get("title") or d.name)})
    out.sort(key=lambda t: t["no"])
    return out


def plan_migration(home: str, docs_dir: str) -> dict:
    """What a migration would copy: for each numbered task folder, its
    top-level Markdown (TASK-HANDOVER.md, REVIEW-LOG.md and PO-*.md stay: they
    are working notes), its report subfolders (those holding a document:
    their documents and pictures only) and the pictures a copied document
    links to, into ``<Documents>/#<no> <title>/``. Nothing is written.

    {copy: [{src, dst, task, size, mtime}], same: [...], differs: [...],
    skipped: [{path, why}]}: ``same`` is already there (the same bytes),
    ``differs`` is there with other content and is left alone."""
    plan = {"copy": [], "same": [], "differs": [], "skipped": []}
    docs = Path(docs_dir)
    for t in task_folders(home):
        src_dir = Path(t["dir"])
        if os.path.normcase(str(src_dir)) == os.path.normcase(str(docs)):
            continue
        dest_dir = docs / folder_title(t["no"], t["title"])
        files: list[tuple[Path, Path]] = []
        try:
            kids = sorted(src_dir.iterdir(), key=lambda c: c.name.lower())
        except OSError:
            continue
        for c in kids:
            try:
                is_file, is_dir = c.is_file(), c.is_dir()
            except OSError:
                continue
            if is_file:
                if c.suffix.lower() != ".md":
                    continue
                low = c.name.lower()
                if low in KEEP_IN_TASK or low.startswith("po-"):
                    plan["skipped"].append({"path": str(c), "why": "working notes, kept in the task folder"})
                    continue
                files.append((c, dest_dir / c.name))
            elif is_dir:
                why = _subfolder_skip(c)
                if why:
                    if why not in ("hidden", "empty"):
                        plan["skipped"].append({"path": str(c), "why": why})
                    continue
                # A report's folder holds a document; from it go its documents
                # and their pictures, not the samples, fixtures or data beside
                # them. A folder of screenshots alone is evidence, not a report.
                found = [p for p in _files_under(c) if p.suffix.lower() in DOC_EXT]
                if not found:
                    plan["skipped"].append({"path": str(c), "why": "no document in it (screenshots, samples, data)"})
                    continue
                for sp in _files_under(c):
                    if sp.suffix.lower() in DOC_EXT or sp.suffix.lower() in MEDIA_EXT:
                        files.append((sp, dest_dir / sp.relative_to(src_dir)))
        # A picture a copied document links to goes with it, wherever it is
        # in the task folder.
        have = {os.path.normcase(str(sp)) for sp, _ in files}
        for sp, _ in list(files):
            if sp.suffix.lower() not in (".md", ".markdown"):
                continue
            for pic in _linked_media(sp, src_dir):
                if os.path.normcase(str(pic)) not in have:
                    have.add(os.path.normcase(str(pic)))
                    files.append((pic, dest_dir / pic.relative_to(src_dir)))
        for sp, dp in files:
            try:
                st = sp.stat()
            except OSError:
                continue
            item = {"src": str(sp), "dst": str(dp), "task": t["no"], "size": st.st_size, "mtime": int(st.st_mtime)}
            try:
                dst = dp.stat()
            except OSError:
                dst = None
            if dst is None:
                plan["copy"].append(item)
            elif dst.st_size == st.st_size and _same_bytes(sp, dp):
                plan["same"].append(item)
            else:
                plan["differs"].append(item)
    return plan


# What makes a task subfolder a report's, and what is copied from it.
DOC_EXT = {".md", ".markdown", ".html", ".htm", ".pdf", ".docx"}
# The image destinations the Markdown viewer (fileview.html) renders: one
# level of parentheses inside the path, an optional "title" or 'title'.
_LINK_RE = re.compile(r"""\]\(\s*<?([^()\s<>]+(?:\([^()\s]*\)[^()\s<>]*)*)>?(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)|\bsrc\s*=\s*["']([^"']+)["']""", re.I)


def _files_under(d: Path) -> list[Path]:
    out = []
    for root, dirs, fs in fslinks.walk(d):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        out.extend(Path(root) / f for f in sorted(fs) if not f.startswith("."))
    return out


def _linked_media(md: Path, task_dir: Path) -> list[Path]:
    """The pictures a Markdown file links to by a relative path inside its
    task folder."""
    try:
        text = md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    base = os.path.normcase(os.path.realpath(task_dir))
    for m in _LINK_RE.finditer(text):
        ref = (m.group(1) or m.group(2) or "").split("#", 1)[0].split("?", 1)[0]
        if not ref or re.match(r"^[a-z][a-z0-9+.-]*:", ref, re.I) or ref.startswith(("/", "\\")):
            continue

        p = (md.parent / unquote(ref))
        if p.suffix.lower() not in MEDIA_EXT:
            continue
        real = os.path.normcase(os.path.realpath(p))
        if not real.startswith(base + os.sep):
            continue
        try:
            if p.is_file():
                out.append(Path(os.path.realpath(p)))
        except OSError:
            continue
    return out


def _same_bytes(a: Path, b: Path) -> bool:
    """Whether two files hold the same bytes: a copy made earlier, not
    someone's own file of that name and size."""
    try:
        with open(a, "rb") as fa, open(b, "rb") as fb:
            while True:
                x, y = fa.read(1 << 16), fb.read(1 << 16)
                if x != y:
                    return False
                if not x:
                    return True
    except OSError:
        return False


def apply_migration(plan: dict) -> list[dict]:
    """Copy what ``plan`` says to copy, keeping each file's times. Never
    overwrites and never removes: each file is written, times and all, under
    a hidden name of this run's own and only then linked in under its real
    name, which fails if a file appeared there since the plan was made (even
    a moment before). A failed copy removes only that hidden file, never
    whatever is at the real name. Returns what was copied."""
    done = []
    for item in plan["copy"]:
        dp = Path(item["dst"])
        dp.parent.mkdir(parents=True, exist_ok=True)
        if dp.exists():
            continue
        fd, tmp = tempfile.mkstemp(prefix=".~migrate-", dir=dp.parent)
        try:
            with os.fdopen(fd, "wb") as out, open(item["src"], "rb") as src:
                shutil.copyfileobj(src, out)
            shutil.copystat(item["src"], tmp)
            try:
                os.link(tmp, dp)     # exclusive: never replaces a file
            except FileExistsError:
                continue
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        done.append(item)
    return done

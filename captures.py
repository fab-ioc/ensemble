"""Video captures (#510, experimental): recordings of a browser tab, on the hub's disk.

An hour is about 480 MB, so a recording arrives in numbered pieces while it is
made, and *finish* joins them into one video. Everything about a capture is on
disk, in its own folder; **this module keeps no state in memory**, so a hub
restart in the middle loses nothing that had arrived, and several processes can
serve one upload (#503, #505).

::

    ~/.ensemble/captures/
        cap-<16 hex>/           one capture; the id is made here, never sent in
            meta.json           name, project, dates, length, state
            parts/000000 ...    the pieces, until finish joins them
            video.webm          the joined video (or .mp4)
            transcript*         } made from the video by capture_worker.py (#511);
            pictures/           } sizes are told apart in a row's ``sizes``
        .lock-cap-<16 hex>      held while a capture is changed; gone with it
        .gone-<random>          a capture on its way out (see ``delete``)

* **Private.** Not in a project's folder: that is committed and pushed by its
  backup, where a deleted video would stay in the history. The project is a
  field; changing it moves no file. A capture whose project is not on the board
  *reads* as unassigned, so closing a project deletes nothing, and a project
  brought back has its captures again.
* **A piece** is written to a temp file, reaches the disk, then gets its name:
  a file named as a piece is always whole. One that is already here is not
  written again.
* **Finish** appends the pieces one by one and removes each once it is on disk
  in the video. The video's length says how far it got, so a finish cut short
  goes on where it stopped, and joining needs room for one piece, not for a
  second copy of the video.
* **States**: ``recording``; ``finishing``; ``done``; ``unfinished``: nothing
  has arrived for ``QUIET_S`` (the browser was closed), or a finish was cut
  short. It can be finished or deleted, and takes pieces until a finish begins.
* **Not in the hub's full copy** (``state_db.COPY_SKIP``): deleted is deleted.

Callers pass the state folder and the set of project ids on the board; the
routes, the access checks and the Experimental switch are dashboard.py's.
"""
from __future__ import annotations

import base64
import contextlib
import errno
import functools
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Callable, Collection, Iterator

import capture_page
import durable
import fslinks
import state_db

FOLDER = "captures"
PIECE_MAX = 16 * 1024 * 1024
PIECES_MAX = 100_000
CHUNK = 1024 * 1024
# What the hub itself needs to go on working. A piece that would go below it is
# refused, so a long recording never fills the disk.
KEEP_FREE = 500 * 1000 * 1000
# A start needs room for three hours (480 MB each) on top of that.
START_FREE = KEEP_FREE + 3 * 480 * 1000 * 1000
QUIET_S = 180.0
LOCK_WAIT_S = 60.0
MISSING_MAX = 1000              # piece numbers named in one answer
LENGTH_MAX_S = 7 * 86400
NAME_MAX = 200
DEFAULT_NAME = "Tab recording"
TYPES = {"video/webm": "webm", "video/mp4": "mp4"}

_ID = re.compile(r"cap-[0-9a-f]{16}")
_PIECE = re.compile(r"[0-9]{6}")


class Refused(Exception):
    """What did not happen: a status, an error code, a plain sentence."""

    def __init__(self, status: int, code: str, message: str, **extra):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra

    def payload(self) -> dict:
        return {"error": self.code, "message": self.message, **self.extra}


def _gone() -> Refused:
    return Refused(404, "no_such_capture", "That recording is not on this hub.")


def _root(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def _folder(state_dir, cid) -> Path:
    """A capture's folder. The only way from an id to a path: anything but an
    id this module made is refused, and so is a link put in a folder's place."""
    if not isinstance(cid, str) or not _ID.fullmatch(cid):
        raise _gone()
    d = _root(state_dir) / cid
    if fslinks.is_link(d) or not d.is_dir():
        raise _gone()
    return d


def _meta(d: Path) -> dict:
    m = durable.read_json(d / "meta.json")
    return m if isinstance(m, dict) else {}


def _known(d: Path) -> dict:
    """The details, for whatever acts on them: refused when they do not read. A
    disk error read as "nothing known" would be saved over a finished video's."""
    m = _meta(d)
    if not m:
        raise Refused(503, "not_read", "The recording's details could not be read just now. Nothing was changed: "
                                       "try again.")
    return m


def _save(d: Path, meta: dict) -> None:
    durable.write_text(d / "meta.json", json.dumps(meta, ensure_ascii=False, indent=1))


def _text(v, limit: int) -> str:
    """Browser text on one line, without control characters, cut short."""
    s = " ".join(str(v).split()) if isinstance(v, str) else ""
    return "".join(c for c in s if c.isprintable())[:limit].strip()


def _seconds(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    # Compared before anything else: NaN is in no range, and a huge whole number fits no float.
    return round(float(v), 1) if 0 <= v <= LENGTH_MAX_S else None


def _told(what: str):
    """An OSError while saving is an answer the page can show, never a dropped
    connection. ``what`` ends the sentence "The recording could not be ..."."""
    def wrap(f):
        @functools.wraps(f)
        def told(*a, **k):
            try:
                return f(*a, **k)
            except OSError as e:
                if e.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", None)):
                    raise Refused(507, "disk_full", f"The disk is full, so the recording could not be {what}. Free "
                                                    "some space (Settings › Disk space), then try again.")
                raise Refused(507, "not_saved", f"The recording could not be {what} ({e.strerror or e}). Try again.")
        return told
    return wrap


def _count(v, what: str) -> int:
    if isinstance(v, str) and re.fullmatch(r"[0-9]{1,9}", v):
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= PIECES_MAX:
        raise Refused(400, "bad_number", f"{what} must be a whole number from 0 to {PIECES_MAX}.")
    return v


def _free(state_dir) -> int:
    return shutil.disk_usage(state_dir).free


def room(state_dir) -> dict:
    """What a start would find on the disk, for the recorder to say before anything is recorded."""
    free = _free(state_dir)
    return {"free": free, "need": START_FREE, "enough": free >= START_FREE}


def _full(state_dir, need: int, doing: str) -> Refused:
    return Refused(507, "disk_full", f"The disk is nearly full: {_free(state_dir) / 1e9:.1f} GB is free, and "
                                     f"{doing} needs {need / 1e9:.1f} GB. Free some space first "
                                     "(Settings › Disk space).")


# ---------------------------------------------------------------------------
# One change at a time, across threads and processes
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _locked(state_dir, cid: str, wait: float | None = None) -> Iterator[Path]:
    """Hold one capture; its folder. The lock is a file beside the folder, so
    the folder can go while it is held, and ``delete`` takes it along. A waiter
    that gets it checks that it is still *the* lock, and the capture still here."""
    end = time.monotonic() + (LOCK_WAIT_S if wait is None else wait)
    path = _root(state_dir) / f".lock-{cid}"
    while True:
        d = _folder(state_dir, cid)
        try:
            f = os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "rb+", buffering=0)
        except PermissionError:         # Windows: being removed at this moment
            f = None
        if f is not None:
            try:
                if state_db._try_lock(f, shared=False) and state_db._same_file(f, path):
                    try:
                        d = _folder(state_dir, cid)
                    except Refused:
                        _drop_lock(f, path)
                        raise
                    yield d
                    if not d.exists():
                        _drop_lock(f, path)
                    return
            finally:
                f.close()
        if time.monotonic() >= end:
            raise Refused(503, "busy", "This recording is being worked on. Try again in a moment.")
        time.sleep(0.05)


def _drop_lock(f, path: Path) -> None:
    if os.name == "nt":                 # an open file cannot be removed there
        f.close()
    with contextlib.suppress(OSError):
        os.unlink(path)


def _sweep(state_dir) -> None:
    """Finish deletions a stopped hub left half done."""
    try:
        names = os.listdir(_root(state_dir))
    except OSError:
        return
    for n in names:
        p = _root(state_dir) / n
        with contextlib.suppress(OSError):
            if n.startswith(".gone-"):
                fslinks.remove_tree(p)
            elif n.startswith(".new-") and time.time() - p.stat().st_mtime > 3600:
                fslinks.remove_tree(p)
            elif n.startswith(".lock-") and not (_root(state_dir) / n[len(".lock-"):]).exists():
                # Whoever holds it at this moment finds the capture gone too.
                os.unlink(p)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _pieces(d: Path) -> dict[int, os.stat_result]:
    out = {}
    try:
        with os.scandir(d / "parts") as it:
            for e in it:
                if _PIECE.fullmatch(e.name):
                    with contextlib.suppress(OSError):
                        out[int(e.name)] = e.stat(follow_symlinks=False)
    except OSError:
        pass
    return out


def _video(d: Path, meta: dict) -> Path:
    return d / f"video.{TYPES.get(meta.get('type'), 'webm')}"


def _sizes(d: Path) -> dict:
    out = {"video": 0, "transcript": 0, "pictures": 0, "other": 0}
    for top, folders, files in fslinks.walk(d):
        rel = os.path.relpath(top, d).replace(os.sep, "/").split("/")[0]
        for n in files:
            name = n if rel == "." else rel
            kind = ("video" if name == "parts" or name.startswith("video.") else
                    "transcript" if name.startswith("transcript") else
                    "pictures" if name == "pictures" else "other")
            with contextlib.suppress(OSError):
                out[kind] += os.lstat(os.path.join(top, n)).st_size
    return out


def _state(state_dir, cid: str, meta: dict, last: float) -> str:
    st = meta.get("state")
    if st == "done":
        return "done"
    if st == "joining":
        # Held: someone is joining it now. Free: that finish was cut short.
        try:
            with _locked(state_dir, cid, wait=0):
                return "done" if _meta(_folder(state_dir, cid)).get("state") == "done" else "unfinished"
        except Refused as e:
            if e.status == 404:
                raise
            return "finishing"
    return "recording" if time.time() - last < QUIET_S else "unfinished"


def _row(state_dir, d: Path, projects: Collection[str], pieces: dict | None = None,
         meta: dict | None = None) -> dict:
    """``meta``: the details the caller has already, so an answer never mixes two readings."""
    meta = _meta(d) if meta is None else meta
    pieces = _pieces(d) if pieces is None else pieces
    try:
        created = float(meta.get("created") or d.stat().st_mtime)
    except (OSError, TypeError, ValueError):
        raise _gone()
    last = max([created, *(s.st_mtime for s in pieces.values())])
    state = _state(state_dir, d.name, meta, last)
    sizes = _sizes(d)
    length = _seconds(meta.get("length"))
    pid = meta.get("project")
    return {"id": d.name, "name": _text(meta.get("name"), NAME_MAX) or DEFAULT_NAME,
            "project": pid if isinstance(pid, str) and pid in projects else "",
            "created": created, "lastPiece": last, "type": meta.get("type") or "video/webm",
            # Not told by the browser yet: from the start to the last piece.
            "length": length if length is not None else round(max(0.0, last - created), 1),
            "lengthAbout": length is None or bool(meta.get("lengthAbout")),
            "state": state, "size": sum(sizes.values()), "sizes": sizes,
            "hasVideo": state == "done" and _video(d, meta).is_file(),
            "reading": _reading(d, meta), "page": _page(meta),
            "lost": len(meta.get("lost") or [])}


# ---------------------------------------------------------------------------
# What is made from the video: its transcript and its pictures (#511)
# ---------------------------------------------------------------------------

READING = "transcript-state.json"
READING_QUIET_S = 60.0          # said to be working, but nothing was noted for this long: its hub is gone


def _reading(d: Path, meta: dict) -> dict:
    """``state``: none (no finished video), waiting, working with ``step`` and
    ``at`` (0 to 1), done, or failed with a ``code`` and a plain ``reason``."""
    if (d / "transcript.json").is_file():
        return {"state": "done"}
    if meta.get("state") != "done" or not _video(d, meta).is_file():
        return {"state": "none"}
    if fslinks.is_link(_video(d, meta)):        # ``video`` gives none either
        return {"state": "none"}
    r = _reading_file(d)
    if r.get("state") == "failed":
        return {"state": "failed", "code": r.get("code"), "reason": r.get("reason")}
    if r.get("state") == "working" and abs(time.time() - (r.get("noted") or 0)) < READING_QUIET_S:
        return {"state": "working", "step": r.get("step"), "at": r.get("at")}
    return {"state": "waiting"}


def _reading_file(d: Path) -> dict:
    try:
        r = json.loads((d / READING).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return r if isinstance(r, dict) else {}


def note_reading(state_dir, cid, **what) -> None:
    """Write down what the reading is at; nothing: forget it. Under the lock, so
    a capture that is deleted meanwhile does not come back as a folder."""
    with _locked(state_dir, cid) as d:
        if what:
            if not _video(d, _known(d)).is_file():
                raise Refused(404, "no_video", "This recording has no finished video.")
            durable.write_text(d / READING, json.dumps({**what, "noted": time.time()}, ensure_ascii=False))
        else:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(d / READING)


def transcript(state_dir, cid) -> dict:
    """What is said in it, for a person to read: ``lines`` of ``start``, ``who``, ``text``."""
    d = _folder(state_dir, cid)
    f = d / "transcript.json"
    if fslinks.is_link(f) or not f.is_file():
        raise Refused(404, "no_transcript", "This recording has no transcript yet.")
    t = durable.read_json(f)
    if not isinstance(t, dict) or not isinstance(t.get("lines"), list):
        raise Refused(503, "not_read", "The transcript could not be read just now. Try again.")
    lines = [{"start": _seconds(x.get("start")) or 0, "who": "me" if x.get("who") == "me" else "others",
              "text": x["text"]} for x in t["lines"] if isinstance(x, dict) and isinstance(x.get("text"), str)]
    return {"ok": True, "id": cid, "name": _text(_meta(d).get("name"), NAME_MAX) or DEFAULT_NAME,
            "language": _text(t.get("language"), 20), "lines": lines}


def spoken(state_dir, cid) -> list[dict]:
    """The transcript's lines, for a page. With no word in them any page would
    pass the check, and the video is then the only record: no page is made."""
    lines = transcript(state_dir, cid)["lines"]
    if not capture_page.has_words(lines):
        raise Refused(409, "no_speech", "Nothing was said in this recording, so its video is the only record and is kept: "
                                        "no page takes its place. Only the person can delete it, in the Video captures panel.")
    return lines


def pictures(state_dir, cid) -> list[dict]:
    """Its pictures, in order: ``file``, ``time``, ``again`` in seconds, and ``path``."""
    d = _folder(state_dir, cid) / "pictures"
    got = durable.read_json(d / "pictures.json")
    out = []
    for x in (got.get("pictures") if isinstance(got, dict) else None) or []:
        name = x.get("file") if isinstance(x, dict) else None
        if isinstance(name, str) and _PICTURE.fullmatch(name) and not fslinks.is_link(d / name) and (d / name).is_file():
            again = x.get("again") if isinstance(x.get("again"), list) else []
            out.append({"file": name, "time": _seconds(x.get("time")) or 0,
                        "again": [a for a in map(_seconds, again) if a is not None], "path": str(d / name)})
    return out


# ---------------------------------------------------------------------------
# The page made from it (#513): asked for, made or refused, and then the video goes
# ---------------------------------------------------------------------------

PAGE_MAX = 48 * 1024 * 1024
_PICTURE = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,99}\.(jpg|jpeg|png|webp)")


def _page(meta: dict) -> dict:
    """``state``: none; asked (``to``, ``at``); failed (``reason``); made
    (``path``, ``name``, and ``reason`` when its video could not be deleted);
    gone: it was made, and its file is no longer there."""
    p = meta.get("page")
    if not isinstance(p, dict):
        return {"state": "none"}
    if p.get("state") == "made" and not os.path.isfile(str(p.get("path") or "")):
        return {**p, "state": "gone"}
    return p


def page_asked(state_dir, cid, projects: Collection[str], to: str, room_id: str) -> dict:
    """Write down who was asked for the page. A page that is there stays the capture's page."""
    with _locked(state_dir, cid) as d:
        meta = _known(d)
        if _page(meta)["state"] != "made":
            meta["page"] = {"state": "asked", "to": _text(to, 80), "room": room_id, "at": time.time()}
            _save(d, meta)
    return _row(state_dir, _folder(state_dir, cid), projects, meta=meta)


def _page_file(documents, path) -> Path:
    """The page's real path, inside the Documents folder."""
    if not isinstance(path, str) or not path.strip() or "\0" in path:
        raise capture_page.Wrong("Say the page's path.")
    top = os.path.realpath(documents)
    f = os.path.realpath(os.path.join(top, path.strip()))
    try:
        inside = os.path.commonpath([top, f]) == top and f != top
    except ValueError:                  # Windows: another drive
        inside = False
    if not inside:
        raise capture_page.Wrong(f"The page is not in the project's Documents folder ({top}).")
    if not os.path.isfile(f):
        raise capture_page.Wrong("There is no such file in the project's Documents folder.")
    if not f.lower().endswith((".html", ".htm")):
        raise capture_page.Wrong("The page is not an .html file.")
    return Path(f)


def _page_text(f: Path) -> str:
    try:
        if f.stat().st_size > PAGE_MAX:
            raise capture_page.Wrong(f"The page is larger than {PAGE_MAX // 1048576} MB. Use fewer pictures.")
        return f.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise capture_page.Wrong("The page does not open: it is not UTF-8 text.")
    except OSError as e:
        raise capture_page.Wrong(f"The page does not open ({e.strerror or e}).")


@_told("changed")
def page_made(state_dir, cid, projects: Collection[str], project: str, documents, path) -> dict:
    """An agent of ``project`` says this file is the capture's page. The hub
    puts the transcript and the pictures in where the page names them, checks
    the file as it then is on the disk, and only after that deletes the video.
    A page that is refused changes nothing but the reason the capture shows.
    The row, with ``pictures``: how many the page holds."""
    with _locked(state_dir, cid) as d:
        meta = _known(d)
        if not project or project not in projects or meta.get("project") != project:
            raise _gone()               # moved meanwhile
        lines = spoken(state_dir, cid)
        have = {x["file"]: x["path"] for x in pictures(state_dir, cid)}

        def picture(name):
            if name not in have:
                return None
            kind = name.rsplit(".", 1)[1].replace("jpg", "jpeg")
            return f"data:image/{kind};base64," + base64.b64encode(Path(have[name]).read_bytes()).decode()
        try:
            f = _page_file(documents, path)
            text = capture_page.fill(_page_text(f), lines, picture)
            held = capture_page.check(text, lines)
            if len(text.encode("utf-8")) > PAGE_MAX:
                raise capture_page.Wrong(f"With its pictures the page is larger than {PAGE_MAX // 1048576} MB. "
                                         "Use fewer pictures.")
            # Also unchanged: on the disk for sure before the video goes. As bytes: its line ends stay.
            durable.write_text(f, text.encode("utf-8"))
            capture_page.check(_page_text(f), lines)
        except capture_page.Wrong as e:
            if _page(meta)["state"] != "made":
                meta["page"] = {"state": "failed", "reason": str(e), "at": time.time()}
                _save(d, meta)
            raise Refused(409, "page_refused", str(e))
        meta["page"] = {"state": "made", "path": str(f), "name": f.name, "at": time.time()}
        _save(d, meta)                  # first: a stop here leaves a video, never a capture without either
        try:
            _remove_video(d, meta)
        except OSError as e:
            meta["page"]["reason"] = f"The video could not be deleted ({e.strerror or e})."
            _save(d, meta)
    return {**_row(state_dir, _folder(state_dir, cid), projects, meta=meta), "pictures": held}


def reading_starts(state_dir, cid) -> int:
    n = _reading_file(_folder(state_dir, cid)).get("starts")
    return n if isinstance(n, int) else 0


def has_transcript(state_dir, cid) -> bool:
    return (_folder(state_dir, cid) / "transcript.json").is_file()


def read_again(state_dir, cid) -> None:
    """After a failure: it waits again. What was done before is gone on with."""
    d = _folder(state_dir, cid)
    r = _reading(d, _known(d))
    if r["state"] == "done":
        raise Refused(409, "already_read", "This recording has its transcript.")
    if r["state"] == "none":
        raise Refused(409, "no_video", "This recording has no finished video to read.")
    if r["state"] == "failed":
        note_reading(state_dir, cid)


def unread(state_dir) -> list[str]:
    """The captures waiting to be read, oldest first."""
    try:
        names = os.listdir(_root(state_dir))
    except OSError:
        return []
    out = []
    for n in names:
        with contextlib.suppress(Refused, OSError):
            d = _folder(state_dir, n)
            meta = _meta(d)
            # One that says "working" is nobody's any more: whoever asks holds the jobs' lock.
            if _reading(d, meta)["state"] in ("waiting", "working"):
                out.append((_seconds_of(meta), n))
    return [n for _, n in sorted(out)]


def _seconds_of(meta: dict) -> float:
    v = meta.get("created")
    return float(v) if isinstance(v, (int, float)) else 0.0


def rows(state_dir, projects: Collection[str], project: str | None = None) -> list[dict]:
    """Captures, newest first: all of them (``None``, for the person only), the
    unassigned ones (``""``), or one project's. One project's never holds an
    unassigned capture, whatever id is asked for."""
    if project and project not in projects:
        return []
    _sweep(state_dir)
    try:
        names = os.listdir(_root(state_dir))
    except OSError:
        return []
    out = []
    for n in names:
        try:
            r = _row(state_dir, _folder(state_dir, n), projects)
        except Refused:
            continue                    # not a capture, or deleted meanwhile
        if project is None or r["project"] == project:
            out.append(r)
    return sorted(out, key=lambda r: -r["created"])


def status(state_dir, cid, projects: Collection[str], pieces=None) -> dict:
    """One capture and which pieces are still to send: of the ``pieces`` the
    browser says it made, else up to the last one that came. None once a finish
    has begun (``takesPieces`` is false): only finishing or deleting is left."""
    d = _folder(state_dir, cid)
    have = _pieces(d)
    meta = _known(d)
    row = _row(state_dir, d, projects, have, meta)
    if meta.get("state") in ("joining", "done"):
        # Its pieces are settled (``lost`` counts the gaps): none is taken any more.
        got = [n for n, _ in _join_list(meta)]
        return {**row, "takesPieces": False, "received": len(got), "next": max(got, default=-1) + 1,
                "missing": [], "missingCount": 0}
    top = max(have, default=-1) + 1
    want = _count(pieces, "The number of pieces") if pieces not in (None, "") else top
    missing = [n for n in range(want) if n not in have]
    return {**row, "takesPieces": True, "received": len(have), "next": top,
            "missing": missing[:MISSING_MAX], "missingCount": len(missing)}


def video(state_dir, cid) -> tuple[Path, str]:
    """The finished video's path and type."""
    d = _folder(state_dir, cid)
    meta = _known(d)
    f = _video(d, meta)
    if meta.get("state") != "done" or fslinks.is_link(f) or not f.is_file():
        raise Refused(404, "no_video", "This recording has no finished video.")
    return f, meta.get("type") or "video/webm"


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------

def _project(v, projects: Collection[str]) -> str:
    if v in (None, ""):
        return ""
    if not isinstance(v, str) or v not in projects:
        raise Refused(404, "no_such_project", "That project is not on the board.")
    return v


@_told("started")
def start(state_dir, projects: Collection[str], name="", project="", kind="") -> dict:
    """A new capture, with a project or without; its row."""
    base = (kind if isinstance(kind, str) else "").split(";")[0].strip().lower() or "video/webm"
    if base not in TYPES:
        raise Refused(400, "bad_type", "Only WebM and MP4 recordings can be stored.")
    pid = _project(project, projects)
    root = _root(state_dir)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    _sweep(state_dir)
    if _free(root) < START_FREE:
        raise _full(root, START_FREE, "a recording")
    cid = "cap-" + secrets.token_hex(8)
    tmp = root / f".new-{cid}"
    try:
        (tmp / "parts").mkdir(parents=True, mode=0o700)
        os.chmod(tmp, 0o700)
        _save(tmp, {"id": cid, "name": _text(name, NAME_MAX) or DEFAULT_NAME, "project": pid,
                    "type": base, "created": time.time(), "state": "recording"})
        os.rename(tmp, root / cid)
    except BaseException:
        with contextlib.suppress(OSError):
            fslinks.remove_tree(tmp)
        raise
    return {**_row(state_dir, root / cid, projects), "pieceMax": PIECE_MAX}


def _taken(d: Path, n: int, size: int) -> bool:
    """Whether piece ``n`` is here already. Refused when it can no longer
    come, or when another one has its number."""
    meta = _known(d)
    joined = dict(_join_list(meta))
    if n in joined:
        have = joined[n]
    elif meta.get("state") in ("done", "joining"):
        raise Refused(409, "finished", "This recording is already finished.")
    else:
        try:
            have = os.lstat(d / "parts" / f"{n:06d}").st_size
        except FileNotFoundError:
            return False
    if have != size:
        raise Refused(409, "piece_differs", f"Piece {n} is already here with another size.")
    return True


def piece(state_dir, cid, number, size: int, read: Callable[[int], bytes]) -> dict:
    """Store one piece of ``size`` bytes from ``read``. Everything that can
    refuse it is checked before a byte is read; a repeat is answered without
    being read (the caller drains it)."""
    d = _folder(state_dir, cid)
    n = _count(number, "The piece's number")
    if n >= PIECES_MAX:
        raise Refused(400, "bad_number", "The recording has too many pieces.")
    if size < 0:
        raise Refused(411, "length_required", "The piece did not say how large it is.")
    if size == 0:
        raise Refused(400, "empty", "The piece is empty.")
    if size > PIECE_MAX:
        raise Refused(413, "too_large", f"A piece can be at most {PIECE_MAX // 1048576} MB.")
    if _taken(d, n, size):
        return {"ok": True, "piece": n, "already": True}
    if _free(d) - size < KEEP_FREE:
        raise _full(d, KEEP_FREE, "the hub")
    tmp = d / "parts" / f".{n:06d}-{secrets.token_hex(6)}.tmp"
    try:
        try:
            left = size
            with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                                   0o600), "wb") as f:
                while left:
                    chunk = read(min(left, CHUNK))
                    if not chunk:
                        raise Refused(400, "incomplete", f"Piece {n} did not arrive in full. Send it again.")
                    f.write(chunk)
                    left -= len(chunk)
                f.flush()
                os.fsync(f.fileno())
        except (ConnectionError, TimeoutError):
            raise Refused(400, "incomplete", f"Piece {n} did not arrive in full. Send it again.")
        except FileNotFoundError:
            _folder(state_dir, cid)     # deleted meanwhile, or else finished
            raise Refused(409, "finished", "This recording is already finished.")
        except OSError as e:
            raise Refused(507, "not_saved", f"Piece {n} could not be saved ({e.strerror or e}). Send it again.")
        with _locked(state_dir, cid):
            if _taken(d, n, size):      # the same piece, twice at once
                return {"ok": True, "piece": n, "already": True}
            os.replace(tmp, d / "parts" / f"{n:06d}")
        return {"ok": True, "piece": n, "already": False}
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


# ---------------------------------------------------------------------------
# Finishing
# ---------------------------------------------------------------------------

def _join_list(meta: dict) -> list[tuple[int, int]]:
    """The pieces a finish joins, in order, with their sizes; written down
    before the first one goes."""
    return [(int(n), int(s)) for n, s in meta.get("join") or []]


@_told("finished")
def finish(state_dir, cid, projects: Collection[str], pieces=None, length=None, partial: bool = False) -> dict:
    """Join the pieces into the video; the capture's row. ``pieces``: how many
    the browser made. With some missing it is refused with their numbers, unless
    ``partial``: finished from what arrived. Safe to repeat."""
    with _locked(state_dir, cid) as d:
        meta = _known(d)
        if meta.get("state") == "done":
            _drop_parts(d)
            return _row(state_dir, d, projects, meta=meta)
        if meta.get("state") != "joining":
            have = _pieces(d)
            if not have:
                raise Refused(409, "nothing_arrived", "Nothing of this recording arrived, so there is no video "
                                                      "to make. It can only be deleted.")
            top = max(have) + 1
            want = top if partial and pieces is None else _count(pieces, "The number of pieces")
            if want < top:
                raise Refused(400, "bad_number", f"The recording has more pieces than that: {top}.")
            missing = [n for n in range(want) if n not in have]
            if missing and not partial:
                raise Refused(409, "pieces_missing", "Part of the recording has not arrived yet.",
                              missing=missing[:MISSING_MAX], missingCount=len(missing))
            if 0 not in have:
                # A video's first bytes say how to read the rest.
                raise Refused(409, "no_beginning", "The beginning of this recording never arrived, so it cannot be "
                                                   "played. It can only be deleted.")
            told = _seconds(length)
            created = meta.get("created") or min(s.st_mtime for s in have.values())
            meta.update(state="joining", join=[[n, have[n].st_size] for n in sorted(have)], lost=missing,
                        length=told if told is not None else
                        round(max(0.0, max(s.st_mtime for s in have.values()) - created), 1),
                        lengthAbout=told is None)
            _save(d, meta)
        try:
            _join(d, meta)
        except OSError as e:
            raise Refused(507, "not_joined", f"The video could not be put together ({e.strerror or e}). Nothing is "
                                             "lost: finish it again.")
        meta.update(state="done", finished=time.time())
        _save(d, meta)
        _drop_parts(d)
    return _row(state_dir, _folder(state_dir, cid), projects, meta=meta)


def _drop_parts(d: Path) -> None:
    # A piece still being received keeps its temp file open; it removes it itself.
    with contextlib.suppress(OSError):
        fslinks.remove_tree(d / "parts")


def _join(d: Path, meta: dict) -> None:
    """Append every piece still here to the video, each removed once its bytes
    are on disk there. Going on after a stop: the pieces before the first one
    still here are in the video, and anything after them is a torn copy."""
    todo = _join_list(meta)
    held = _pieces(d)
    at = 0
    while todo and todo[0][0] not in held:
        at += todo.pop(0)[1]
    path = _video(d, meta)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "rb+", buffering=0) as out:
        if out.seek(0, os.SEEK_END) < at:
            raise OSError("a part of the video is gone from the disk")
        out.truncate(at)
        out.seek(at)
        for n, size in todo:
            src = d / "parts" / f"{n:06d}"
            with open(src, "rb") as f:
                left = size
                while left:
                    chunk = f.read(min(left, CHUNK))
                    if not chunk:
                        raise OSError(f"piece {n} is cut short on the disk")
                    left -= len(chunk)
                    view = memoryview(chunk)
                    while view:
                        view = view[out.write(view):]
            os.fsync(out.fileno())
            os.unlink(src)


# ---------------------------------------------------------------------------
# Changing and deleting
# ---------------------------------------------------------------------------

@_told("changed")
def change(state_dir, cid, projects: Collection[str], **to) -> dict:
    """Set the ``project`` ("" clears it) and/or the ``name``, in any state."""
    with _locked(state_dir, cid) as d:
        meta = _known(d)
        if "project" in to:
            pid = _project(to["project"], projects)
            if pid != meta.get("project") and _page(meta)["state"] in ("asked", "failed"):
                del meta["page"]        # that was the other project's
            meta["project"] = pid
        if "name" in to:
            name = _text(to["name"], NAME_MAX)
            if not name:
                raise Refused(400, "bad_name", "A recording needs a name.")
            meta["name"] = name
        _save(d, meta)
    return _row(state_dir, _folder(state_dir, cid), projects, meta=meta)


def _remove_video(d: Path, meta: dict) -> None:
    for p in (d / "transcript-work", d / READING, _video(d, meta)):
        fslinks.remove_tree(p)


@_told("deleted")
def delete_video(state_dir, cid, projects: Collection[str]) -> dict:
    """Remove the video alone; what was made from it stays, but for the work of
    an unfinished transcript, which holds the recording's whole sound."""
    with _locked(state_dir, cid) as d:
        meta = _known(d)
        if meta.get("state") != "done":
            raise Refused(409, "not_finished", "This recording is not finished: finish it first, or delete all of it.")
        try:
            _remove_video(d, meta)
        except OSError as e:
            raise Refused(409, "not_deleted", f"The video could not be deleted ({e.strerror or e}). Try again.")
    return _row(state_dir, _folder(state_dir, cid), projects, meta=meta)


@_told("deleted")
def delete(state_dir, cid) -> dict:
    """Remove a capture whole, in any state. Its folder is renamed first, so
    it is gone at once and as one; what a stop leaves of it goes at the next
    start or list."""
    with _locked(state_dir, cid) as d:
        out = d.with_name(".gone-" + secrets.token_hex(8))
        try:
            os.rename(d, out)
        except OSError as e:            # Windows: a file of it is open
            raise Refused(409, "in_use", f"The recording is in use ({e.strerror or e}). Try again in a moment.")
    try:
        fslinks.remove_tree(out)
    except OSError as e:
        raise Refused(500, "not_deleted", f"Part of the recording could not be deleted ({e.strerror or e}). "
                                          "It is tried again by itself.")
    return {"ok": True, "id": cid}

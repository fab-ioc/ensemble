"""The hub's expensive first reads, kept for the next hub (ED-227).

The task list rows, the transcript index and the PO thread builds are saved
from memory every few minutes while they change, and when a restart is asked
for. The next hub takes them as a first answer, however old: the rows are
shown at once while the hub reads the list again, a transcript found through
the index is checked to exist, and each thread build carries the signature
of what it was built from, which threads.build compares before using it. So
a hub that crashed, or a machine that lost power, starts from the last save
instead of from nothing.

Most restarts bring new code (ED-523: every one of 25 in a row, each of which
threw the whole file away), so what other Python code made is still a first
answer: ``sameCode`` is then False and the hub makes each part again behind
it. A part whose *shape* changed is refused by its own number below.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import durable

FORMAT = 4
# Raise one when what the code before saved of that part must not be shown, not
# even until it is made again: this code cannot read it (its shape), or the
# rules it was made by put things where they must no longer be seen. A thread
# build's fields are pinned by tests/test_file_threads.py; a task list row
# is pinned by none: raise ROWS_FORMAT when a reader needs a field it had not.
ROWS_FORMAT = 2         # 2: each list with when it was read (ED-523)
THREADS_FORMAT = 1
_CODE_VERSION = ""


def _code_version() -> str:
    """The Python code this process runs, read once: a merge into the
    checkout under a running hub does not change the code that made its rows."""
    global _CODE_VERSION
    if _CODE_VERSION:
        return _CODE_VERSION
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    paths = sorted(p for p in root.rglob("*.py")
                   if not any(part in {"tests", ".venv", "build", "dist", "__pycache__"}
                              for part in p.relative_to(root).parts))
    for file in paths:
        digest.update(str(file.relative_to(root)).encode("utf-8"))
        digest.update(file.read_bytes().replace(b"\r\n", b"\n"))
    _CODE_VERSION = digest.hexdigest()[:16]
    return _CODE_VERSION


def _codex_home(home: Path) -> Path:
    return Path(os.environ.get("CODEX_HOME") or home / ".codex").resolve()


def _encode(value):
    if isinstance(value, tuple):
        return {"__tuple__": [_encode(x) for x in value]}
    if isinstance(value, set):
        return {"__set__": [_encode(x) for x in value]}
    if isinstance(value, Path):
        return {"__path__": str(value)}
    if isinstance(value, dict):
        return {k: _encode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_encode(x) for x in value]
    return value


def _decode(value):
    if isinstance(value, dict):
        if "__tuple__" in value:
            return tuple(_decode(x) for x in value["__tuple__"])
        if "__set__" in value:
            return set(_decode(x) for x in value["__set__"])
        if "__path__" in value:
            return Path(value["__path__"])
        return {k: _decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode(x) for x in value]
    return value


def path(state: Path) -> Path:
    return state / "cache" / "restart-warm.json"


def save(home: Path, state: Path, sessions: dict, transcript_index: dict,
         thread_indexes: dict, *, drop_prev: bool = False) -> None:
    """On the disk before the rename; the copy it replaces is kept as
    ``.prev`` for a save that a power cut tore. ``drop_prev``: that copy
    holds rows this save says are stale, so it goes."""
    body = {"format": FORMAT, "codexHome": str(_codex_home(home)),
            "codeVersion": _code_version(),
            "rowsFormat": ROWS_FORMAT, "threadsFormat": THREADS_FORMAT,
            "sessions": _encode(sessions),
            "transcripts": _encode(transcript_index),
            "threads": _encode(thread_indexes)}
    durable.write_text(path(state), json.dumps(body, separators=(",", ":")), keep_prev=True)
    if drop_prev:
        durable.prev_of(path(state)).unlink(missing_ok=True)


def load(home: Path, state: Path) -> dict | None:
    """The saved parts, or None. ``sameCode``: whether this very code made them.
    A part of another shape comes back empty; the save counters of ``threads``
    always hold, for the signatures count on from them."""
    data = durable.read_json(path(state))
    try:
        if (not isinstance(data, dict) or data.get("format") != FORMAT or
                data.get("codexHome") != str(_codex_home(home))):
            return None
        # A file from before the numbers (ED-523) has the first shape.
        if data.get("rowsFormat", 1) != ROWS_FORMAT:
            data["sessions"] = {}
        if data.get("threadsFormat", 1) != THREADS_FORMAT:
            data["threads"] = {**data["threads"], "index": {}}
        return {**{k: _decode(data[k]) for k in ("sessions", "transcripts", "threads")},
                "sameCode": data.get("codeVersion") == _code_version()}
    except (KeyError, TypeError, ValueError, OSError):   # OSError: a .py locked while hashed
        return None

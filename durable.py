"""Writes that a power cut cannot tear (ED-227).

A temp file renamed over the target is atomic for a crash of the process, not
for a power cut: the rename is journaled at once, the data only when the disk
gets to it, so the target can come back empty or full of zeros. Each write
here reaches the disk (fsync) before the rename, and the files that hold
expensive caches keep the copy they replace as ``<name>.prev``, which a read
falls back to when the newest one does not parse.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path


def prev_of(path: Path) -> Path:
    return path.with_name(path.name + ".prev")


def write_tmp(tmp: Path, text: str | bytes) -> None:
    """``tmp.write_text(text)``, on the disk before it returns: for callers
    that rename the temp file themselves. Bytes are written as they are."""
    with open(tmp, "wb") if isinstance(text, bytes) else open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def write_text(path: Path, text: str | bytes, *, keep_prev: bool = False, tries: int = 8) -> None:
    """Replace ``path`` with ``text``: on the disk, then renamed into place.
    ``keep_prev`` keeps the file it replaces as ``<name>.prev``. A rename
    Windows refuses for a moment (a scanner or the indexer holding the file)
    is tried again."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Per thread too: two saves of one file at once must not share a temp file.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    write_tmp(tmp, text)
    for attempt in range(tries):
        try:
            if keep_prev and path.exists():
                os.replace(path, prev_of(path))
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == tries - 1:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.05 * (attempt + 1))


_KEPT: dict[str, tuple[tuple, str]] = {}    # path -> (its time, size and inode, its text)
_KEPT_MAX = 8
_SETTLED_NS = 100_000_000   # a file this young may be written again within one tick of its clock


def read_kept(path: Path) -> str:
    """The text of a small file asked for on every request (the settings, the
    database's status): opened again only when it changed. Opening, reading
    and closing each let go of Python's lock, and wait up to 5 ms for it
    beside a busy thread. Raises OSError as reading does."""
    st = os.stat(path)
    key, name = (st.st_mtime_ns, st.st_size, st.st_ino), str(path)
    hit = _KEPT.get(name)
    if hit is not None and hit[0] == key:
        return hit[1]
    text = Path(path).read_text(encoding="utf-8")       # never older than ``key``: a newer one is read again
    if time.time_ns() - st.st_mtime_ns > _SETTLED_NS:
        if len(_KEPT) >= _KEPT_MAX:
            _KEPT.clear()
        _KEPT[name] = (key, text)
    return text


def read_json(path: Path):
    """What ``path`` holds, or what its ``.prev`` holds when the newest copy
    is missing or does not parse (cut off mid-write by a power cut). None
    when neither reads."""
    for p in (path, prev_of(path)):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return None

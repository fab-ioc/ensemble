"""The one door for saves of a chat's record (#489, P547 step 5).

A chat's record is its room (``chatroom.py``) and what the hub keeps beside
it: its points, its threads, its sends, the queue of messages between POs and
the mark of the cards' repeat rule. Every save of them ends in :func:`saved`,
once the file is on disk: it tells the database beside the files
(``state_db.py``, #491), which then reads the file, has the module's own caches
hold the record, and moves the change counter (``changes.py``). When that is off, or
fails, the save is the same.

* The room is written by ``chatroom._write``. Code outside ``chatroom.py``
  changes one with ``chatroom.change_room``, ``patch_room``,
  ``patch_participant``, ``post_message`` and the like, never by writing a
  copy of it back.
* The records beside it are written by :func:`save`, called by the module
  that owns the record.

``tests/test_chat_store.py`` fails for code that goes round it.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import changes
import copies
import durable
import state_db

# What each record beside the room moves in the change counter.
KINDS = {
    "points": ("points", "inbox"),      # the open asks live in this ledger
    "threads": ("threads",),
    "sends": ("chat", "inbox"),         # a send not taken is on the attention list
    "po_messages": ("inbox",),
    "asks": (),                         # when the repeat rule began: no page shows it
}


_ELSEWHERE: dict[str, copies.Signal] = {}


def elsewhere(area: str, lock: copies.Lock, drop) -> None:
    """The module that owns ``area``: ``drop(room_id)`` lets go of what this
    copy of the hub remembers of a record, called before ``lock`` is next held
    here once another copy saved or deleted it (copies.py). It may take no
    lock that is ever held while ``lock`` is asked for."""
    _ELSEWHERE[area] = copies.Signal(area + ".saved", lock, drop)


def saved(area: str, room_id: str, record, kinds: tuple | None = None, then=None) -> None:
    """A record was saved: ``record`` is it as saved, None when it was
    deleted. ``kinds``: what it moves in the counter (KINDS when not given).
    Called under the lock of the area's module, after the write; it never
    fails the save.

    The database is told first, then ``then()`` brings the caller's caches up
    to date, then the other copies of the hub hear of it, then the counter moves. Who reads the database because one of
    those moved then waits for this save; in another order it would read the
    record before it and keep that as the answer of now (#495)."""
    state_db.note(area, room_id)
    if then is not None:
        then()
    if area in _ELSEWHERE:
        _ELSEWHERE[area].touch(room_id)
    for kind in KINDS[area] if kinds is None else kinds:
        changes.note(kind, room_id)


def save(area: str, room_id: str, path: Path, record, *, text: str | None = None,
         keep_prev: bool = False, then=None) -> None:
    """Write one record beside the room, whole: on the disk, then renamed into
    place. ``text``: what the file holds, when it is not ``record`` as JSON.
    ``keep_prev`` keeps the file it replaces as ``<name>.prev``.
    ``then(text)`` brings the caller's caches up to date (:func:`saved`). Raises OSError when the file cannot be written; nothing is told."""
    if text is None:
        # ASCII: a lone surrogate from a request body cannot fail the write.
        text = json.dumps(record, indent=1, ensure_ascii=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        durable.write_tmp(tmp, text)
        for attempt in range(5):
            try:
                if keep_prev and path.exists():
                    try:
                        os.replace(path, durable.prev_of(path))
                    except OSError:
                        pass
                os.replace(tmp, path)
                break
            except OSError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    saved(area, room_id, record, then=then and (lambda: then(text)))


def set_aside(path: Path) -> None:
    """Keep a record that does not read under another name; the caller saves
    the one that takes its place."""
    try:
        path.replace(path.with_name(f"{path.name}.damaged-{int(time.time())}"))
    except OSError:
        pass

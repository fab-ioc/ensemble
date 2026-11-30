"""The safety net of the link check (#450, spec item 4).

Agents are asked to pass a reply to ensemble_check_links before they send it,
and the tools that post (chat_send, ensemble_report, ensemble_ask,
ensemble_message_po) answer with the check's note. Some text still reaches
the chat with no check: a solo chat's plain terminal reply (a PO's answer is
a transcript turn, not a tool call), a review verdict the hub posts, a reply
whose note the agent ignored. The page fixes a link whose file it finds
under another path (FileLinks, files_check). One it cannot fix does not
open, and the agent that wrote it is told once in its chat, with the
reason: that is this module.

When: at the end of a turn (the history's tick, dashboard._link_notes_tick)
the room's owner's messages and terminal replies since the room's mark are
checked together (dashboard.link_review). Each broken hard link whose path
was not told to that room before is named in one typed line. The tool-time
note counts as telling: its broken paths are recorded as told too, so a link
is named once, whichever way. A room seen for the first time gets a mark and
nothing older is checked.

Plain state work: the hub hands in the texts' verdicts; this module imports
nothing of the hub.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path

STATE_NAME = "link-notes.json"
PREFIX = "[link check] "            # how the typed line starts (dashboard.HUB_INPUT_KINDS)
MAX_IN_LINE = 8                     # paths in one line; the rest wait for the next turn's end
MAX_TOLD = 400                      # paths kept per room; the oldest are forgotten
MAX_ROOMS = 2000                    # rooms kept; the least recently checked are forgotten


class Notes:
    """Per room: the mark (texts after it are not checked yet) and the paths
    already told, kept in one JSON file."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.rooms: dict[str, dict] = {}
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            rooms = d.get("rooms") if isinstance(d, dict) else None
            if isinstance(rooms, dict):
                self.rooms = {k: {"mark": float(v.get("mark") or 0),
                                  "told": [x for x in v.get("told") or [] if isinstance(x, str)]}
                              for k, v in rooms.items() if isinstance(v, dict)}
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def save(self) -> None:
        if len(self.rooms) > MAX_ROOMS:
            keep = sorted(self.rooms.items(), key=lambda kv: kv[1]["mark"])[-MAX_ROOMS:]
            self.rooms = dict(keep)
        data = json.dumps({"rooms": self.rooms}, indent=0)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".link-notes-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def take_mark(self, room_id: str, now: float | None = None) -> float | None:
        """The room's mark, moved to ``now``: texts after the returned mark
        and up to now are the ones to check. None for a room seen the first
        time (it gets a mark; nothing older is checked)."""
        now = time.time() if now is None else now
        with self.lock:
            r = self.rooms.get(room_id)
            old = r["mark"] if r else None
            self.rooms.setdefault(room_id, {"mark": 0.0, "told": []})["mark"] = now
            self.save()
        return old

    def new(self, room_id: str, broken: list[dict]) -> list[dict]:
        """The broken links whose path was not told to this room yet, one per
        path, at most MAX_IN_LINE."""
        with self.lock:
            told = set((self.rooms.get(room_id) or {}).get("told") or [])
        out, seen = [], set()
        for b in broken:
            p = b.get("path") or b.get("target") or ""
            if p and p not in told and p not in seen:
                seen.add(p)
                out.append(b)
        return out[:MAX_IN_LINE]

    def told(self, room_id: str, paths) -> None:
        """These paths were named to the room (typed, or in a tool's note)."""
        paths = [p for p in paths if p]
        if not paths:
            return
        with self.lock:
            r = self.rooms.setdefault(room_id, {"mark": time.time(), "told": []})
            for p in paths:
                if p not in r["told"]:
                    r["told"].append(p)
            r["told"] = r["told"][-MAX_TOLD:]
            self.save()


def broken_of(result: dict) -> list[dict]:
    """The links of a link check (link_check.check) that the page draws and
    that open no file: hard links with status broken. A bare name that is not
    found is not drawn as a link, and an unchecked one is not known broken."""
    return [x for x in (result or {}).get("links") or []
            if x.get("status") == "broken" and x.get("hard")]


def line(broken: list[dict]) -> str:
    """The note typed into the agent's chat, one line."""
    items = [f"`{b.get('target') or b.get('path')}` ({b.get('why') or 'no file or folder at this path'})"
             for b in broken]
    one = len(broken) == 1
    return (f"{PREFIX}{'A link' if one else 'Links'} you wrote in this chat "
            f"{'opens' if one else 'open'} no file: " + "; ".join(items) + ". "
            "The page does not draw a link that opens nothing. If the file exists under "
            "another path, pass your text to ensemble_check_links and send the fixed link; "
            "if it does not, say so. The hub says this once per path.")

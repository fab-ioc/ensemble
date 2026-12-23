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

When: a room's mark is set when a turn starts in it for the first time
(dashboard._link_notes_seed, from the history's tick), so its first reply is
checked and nothing older is. At the end of a turn (dashboard._link_notes_ask)
what every agent of the room wrote after the mark (its messages and, in a
solo chat, the owner's terminal replies) is checked, text by text, in chunks
under link_check's caps (MAX_TEXT, MAX_LINKS). The mark moves only past the
texts that were checked whole; the rest wait for the next pass. Each broken
hard link whose path was not told to its writer before is named to that
writer, at most MAX_IN_LINE in one typed line; the others are kept pending
for the next pass, and so is a line whose writer was not running to take it.
The tool-time note counts as telling: its broken paths are recorded as told
to the agent that called the tool, so a link is named once, whichever way.

Plain state work: the hub hands in the texts' verdicts; this module imports
nothing of the hub.
"""
from __future__ import annotations

import json
import os
import tempfile
import copies
import time
from pathlib import Path

STATE_NAME = "link-notes.json"
PREFIX = "[link check] "            # how the typed line starts (dashboard.HUB_INPUT_KINDS)
MAX_IN_LINE = 8                     # paths in one line; the rest wait for the next pass
MAX_TOLD = 400                      # paths kept per room; the oldest are forgotten
MAX_ROOMS = 2000                    # rooms kept; the least recently checked are forgotten


MAX_PENDING = 200                   # links waiting to be told, per writer


class Notes:
    """Per room: the mark (texts after it are not checked yet), per writer
    the paths already told, and per writer the links waiting to be told
    (dicts of path, target, why), kept in one JSON file."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.lock = copies.Lock(f"links:{self.path}", forget=self._read)
        self.rooms: dict[str, dict] = {}
        self._read()

    def _read(self) -> None:
        """The file, at the start and after another copy of the hub held the lock."""
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            rooms = d.get("rooms") if isinstance(d, dict) else None
            if isinstance(rooms, dict):
                self.rooms = {k: self._room(v) for k, v in rooms.items() if isinstance(v, dict)}
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    @staticmethod
    def _room(v: dict) -> dict:
        def per(x, ok):
            return {w: [i for i in lst if ok(i)] for w, lst in (x.items() if isinstance(x, dict) else [])
                    if isinstance(w, str) and isinstance(lst, list)}
        return {"mark": float(v.get("mark") or 0),
                "told": per(v.get("told"), lambda i: isinstance(i, str)),
                "pending": per(v.get("pending"), lambda i: isinstance(i, dict) and isinstance(i.get("path"), str))}

    def _get(self, room_id: str, mark: float) -> dict:
        return self.rooms.setdefault(room_id, {"mark": mark, "told": {}, "pending": {}})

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

    def mark(self, room_id: str) -> float | None:
        """The room's mark: texts after it are not checked yet. None for a
        room with none."""
        with self.lock:
            r = self.rooms.get(room_id)
            return r["mark"] if r else None

    def seed(self, room_id: str, at: float) -> bool:
        """Give a room its first mark (a turn starts in it); a room that has
        one keeps it. True when it was set."""
        with self.lock:
            if room_id in self.rooms:
                return False
            self._get(room_id, at)
            self.save()
            return True

    def set_mark(self, room_id: str, at: float) -> None:
        """Texts up to ``at`` were checked whole."""
        with self.lock:
            r = self._get(room_id, at)
            r["mark"] = max(r["mark"], at)
            self.save()

    def new(self, room_id: str, writer: str, broken: list[dict]) -> list[dict]:
        """The broken links whose path was not told to this writer in this
        room yet (nor waits to be), one per path. All of them: the caller
        tells some and keeps the rest pending."""
        with self.lock:
            r = self.rooms.get(room_id) or {}
            told = set((r.get("told") or {}).get(writer) or [])
            told |= {i["path"] for i in (r.get("pending") or {}).get(writer) or []}
        out, seen = [], set()
        for b in broken:
            p = b.get("path") or b.get("target") or ""
            if p and p not in told and p not in seen:
                seen.add(p)
                out.append(b)
        return out

    def told(self, room_id: str, writer: str, paths) -> None:
        """These paths were named to the writer (typed, or in a tool's note)."""
        paths = [p for p in paths if p]
        if not paths:
            return
        with self.lock:
            r = self._get(room_id, time.time())
            lst = r["told"].setdefault(writer, [])
            for p in paths:
                if p not in lst:
                    lst.append(p)
            r["told"][writer] = lst[-MAX_TOLD:]
            self.save()

    def hold(self, room_id: str, writer: str, items: list[dict], front: bool = False) -> None:
        """Keep these links to tell the writer at a later pass."""
        items = [{"path": i.get("path") or i.get("target") or "", "target": i.get("target") or i.get("path") or "",
                  "why": i.get("why") or ""} for i in items]
        items = [i for i in items if i["path"]]
        if not items:
            return
        with self.lock:
            r = self._get(room_id, time.time())
            lst = r["pending"].get(writer) or []
            have = {i["path"] for i in lst}
            add = [i for i in items if i["path"] not in have]
            lst = (add + lst) if front else (lst + add)
            r["pending"][writer] = lst[:MAX_PENDING]
            self.save()

    def take(self, room_id: str, writer: str, fresh: list[dict]) -> list[dict]:
        """What to tell the writer now: its pending links first, then the
        fresh ones, at most MAX_IN_LINE; the rest stay pending. What is
        taken is recorded as told."""
        with self.lock:
            r = self._get(room_id, time.time())
            pend = r["pending"].pop(writer, [])
            self.save()
        allof = pend + [b for b in fresh if (b.get("path") or b.get("target")) not in {i["path"] for i in pend}]
        now, later = allof[:MAX_IN_LINE], allof[MAX_IN_LINE:]
        self.hold(room_id, writer, later)
        self.told(room_id, writer, [b.get("path") or b.get("target") for b in now])
        return now

    def drop(self, room_id: str, writer: str) -> None:
        """Forget the links waiting for a writer that left the room."""
        with self.lock:
            r = self.rooms.get(room_id)
            if r and r["pending"].pop(writer, None) is not None:
                self.save()

    def writers_pending(self, room_id: str) -> list[str]:
        with self.lock:
            return [w for w, lst in ((self.rooms.get(room_id) or {}).get("pending") or {}).items() if lst]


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

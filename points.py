"""The person's points: every point they raise in a chat is kept by the hub
from the moment they send it until they have acknowledged its answer.

The CEO asked questions whose answers he could not find again: folded, lost
in a flood of task reports, or forgotten by a PO that was rotated (2026-09-21).
So the hub, not the conversation, holds the list. It is the mirror image of an
ask from a task to the person (``attention._open_to_human``, #74).

**A point** is one message the person sends to an agent through a chat (the
page's box, or one comment of a "## Review comments (N)" message: each comment
is its own point). It gets an id numbered per room, ``P12``, and a state:

* ``open``: no answer yet;
* ``planned``: the agent said what it will do (``Re P12 (planned #104):``),
  usually as a task, which the point is then linked to; the work is not live;
* ``delivered``: the answer is there for real (the change is live, the
  question answered), the person has not acknowledged it. A ledger written
  before the stages says ``answered`` for this, and is read so;
* ``acked``: they acknowledged it (Ack, a bare "thanks", or an older thumbs
  up, Done or Go ahead on its balloon: ``approvals``/``dones``, kept as they
  were; Done and Go ahead are now passage reactions, plain messages);
* ``followed``: a later point of theirs follows it up (``followedBy``): a
  comment on a passage of its answer, or a message linking or quoting that
  answer. The follow-up is the point's child (``replyTo`` on it), the chain
  goes on the same way, and no thumbs up is owed (#146, the CEO's P107 and
  issue #3: he was pressing thumbs up only to clear what he had already
  followed up). A thumbs up still closes it the same way.
* ``dropped``: they dismissed it themselves;
* ``split``: a PO split it into sub-points (``P12a``, ``P12b``), which carry it.

**Not points** (the rule is written down so it stays simple): a line starting
with ``/`` (an agent command), the hub's own lines and the PO's, a bare
acknowledgement ("ok", "thanks", "got it" … see :func:`is_bare_ack`), which
acknowledges what was answered since the person last spoke, the approval a
thumbs up on a decision types, and anything typed into a terminal. A message
that starts ``Re P12:`` is a follow-up on P12: it reopens P12 (same id) rather
than making a new point. Anything else is a point: when in doubt it is one, and
the person drops it with one click.

**Delivery.** The hub types each point to its agent with one line under it,
``[point P12]`` (under each comment for several). **Answers** are read from
what the agent wrote, for Claude and Codex alike (the transcript of a
one-agent chat, the room's messages of a team):

* the first reply after a message holding a single point, with no hub input
  in between, answers it (the run of replies up to the next input is one
  answer, linked to its last balloon) — not after a message the agent read
  while busy, which is followed by more of the work it was doing, and not a
  line written between two tool calls ("Reading the log...", ``interim`` on
  the turn): the reply that ends the agent's turn answers;
* a paragraph starting ``Re P12:`` answers P12 (several per reply);
* a paragraph starting ``Re P12 (planned #104):`` plans it: the point waits
  on task #104 until a later ``Re P12:`` says it is live (the answer link is
  then that delivery, the plan kept beside it);
* ``ensemble_points`` answers one by doing ("P12: started as #75"), or plans
  it (action ``plan``, with the task).

The first reply that answers by itself, with no ``Re``, delivers: a question
answered in words needs no plan. A thumbs up closes only a delivered point; on
a plan it is a "go ahead" and the point stays in progress. When a planned
point's task goes to Done the point says "merged, awaiting go-live": that is
not a delivery (a restart may still be owed), and once it has been Done
``pointsDeliverRemindMin`` its agent is reminded, once, to say it is live.

A reply to a ``[report]``, ``[digest]``, ``[due]``, ``[handover]`` or restart
note answers nothing unless it says ``Re Pn:``.

**Storage.** ``points/<room>.json`` beside the rooms folder, written
atomically, with the version before kept as ``.prev``; a damaged file falls
back to it. Survives a hub restart, a rotation and a resume, which only change
the agent's session: the list of sessions read is the room's.

Bound to the dashboard module like ``due``: nothing reads ``_d`` at import time.
"""
from __future__ import annotations

import bounded
import functools
import json
import marshal
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import message_refs
import changes
import chat_log
import chat_store
import copies

_d = None  # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


PREFIX = "[points] "            # how the hub's lines about points start (HUB_INPUT_KINDS)
TICK_S = 60                     # how often open points are looked at for a reminder
DEFAULT_REMIND_MIN = 20         # settings.pointsRemindMin: open this long, the agent idle → one line
DEFAULT_DELIVER_REMIND_MIN = 120  # settings.pointsDeliverRemindMin: a plan's task Done this long, not live
LIVE = ("open", "planned", "delivered")    # still waiting on someone
SYNC_EVERY_S = 3.0              # a room's answers are looked for at most this often
SLACK_S = 120                   # a transcript's clock and the hub's may differ this much
VIEW_MAX = 200                  # points a page is sent, newest first
WORDS_MAX = 201                 # an answer's words a page is sent: it shows 200 (one more says "…")
TEXT_MAX = 2000                 # a point's words kept
_WAKE_MAX = 900                 # a typed line: a TUI takes one line
_PROMPT_MAX = 2500              # the open points in a first prompt (a command line)
_WORDS = 60                     # a point's first words in a line
_QUOTE_MIN = 12                 # a quoted passage this long (normalised) names the balloon it is from
_SAID_MAX = 600                 # of an answer, the words a list shows: its "Re Pn:" paragraph(s)
_SAID_PLAIN = 300               # … or, for a first reply, its first words
_FOLLOW_SCAN = 60               # answers looked at (newest first) for a new point's quote
DERIVED = 1                     # the follow-up links of an older ledger are derived once (led["derived"])
# Needs you (#209): an answered point closes by itself, acknowledged with one
# of these reasons (``ackedBy``): its answer was seen and the person wrote
# again; a later point of theirs on the same task; the one-off migration.
AUTO = ("seen", "superseded", "migrated")
MIGRATE_AFTER_S = 3 * 86400     # the migration closes answers older than this …
MIGRATED = 1                    # … once per ledger (led["migrated"])
CLOSED_MAX = 100                # the closed-by-themselves points a page is sent, newest first

_LOCK = copies.RLock("points")
_CACHE: dict[str, tuple] = bounded.BoundedDict(20_000, name="points.ledgers")   # room id -> (mtime, ledger): what is on disk
_SYNCED: dict[str, float] = bounded.BoundedDict(20_000, name="points.synced")  # room id -> when its answers were last looked for
_ADOPT_SEEN: set[str] = set()   # rooms whose last unanswered message was looked at
_SCANNED: dict[tuple, object] = bounded.BoundedDict(50_000, name="points.scanned")  # (room, session or "~room") -> what it was when read
_LAST_TICK = 0.0
_TOLD = bounded.BoundedSet(50_000, name="points.told")       # (room, point, when it opened) a reminder was typed for
_GONE = bounded.BoundedSet(20_000, name="points.gone")         # rooms deleted while their ledger stays

POINT_ID = r"P\d{1,5}[a-z]?"
# A point line may name where the message was written (#482): "[point P12 ·
# thread "Phone tables"]", "[point P12 · main chat]".
POINT_WHERE = r"(?: · [^\]\n]*)?"
_POINT_LINE = re.compile(rf"^\[point ({POINT_ID}){POINT_WHERE}\][ \t]*$", re.M)
_POINT_LINE_STRIP = re.compile(rf"\n*^\[point {POINT_ID}{POINT_WHERE}\][ \t]*$", re.M)
# "Re P12:", "**Re P12, P14:**", "- Re P3 and P4:" at the start of a line;
# "Re P12 (planned #104):", "**Re P12** (planned ED-104):" plan it.
_TASK_REF = r"#?(?:[A-Za-z][A-Za-z0-9]{0,5}-)?\d{1,6}"
_PLAN_MARK = rf"\([ \t]*plan(?:ned)?(?:[ \t]*(?:as|in|,|:)?[ \t]*({_TASK_REF}))?[ \t]*\)"
_RE_HEAD = re.compile(
    rf"^[ \t]*(?:[-*+][ \t]+)*(?:\*\*|__)?[ \t]*re[ \t]+"
    rf"({POINT_ID}(?:[ \t]*(?:,|&|/|and)[ \t]*{POINT_ID})*)[ \t]*(?P<plan>{_PLAN_MARK})?[ \t]*"
    rf"(?:\*\*|__)?[ \t]*(?P<plan2>{_PLAN_MARK})?[ \t]*:",
    re.M | re.I)
_TASK_REF_ONE = re.compile(r"#?(?:([A-Za-z][A-Za-z0-9]{0,5})-)?(\d{1,6})")
_ID_IN = re.compile(POINT_ID, re.I)
# A message of numbered items, one point each: the chat's review comments
# ("## Review comments (N)") and the editor's points ("## Points (N)").
# message_refs.split_items reads the same shape for the [ref] blocks.
_COMMENTS_HEAD = re.compile(r"^## (?:Review comments|Points) \(\d+\)")
_REVIEW_HEAD = re.compile(r"^## Review comments \(\d+\)")
_COMMENT_ITEM = re.compile(r"^\*\*\d+\.\*\*")
_FENCE = re.compile(r"^\s*(```|~~~)")
_FENCE_ANY = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
# A bare acknowledgement: every word is one of these, and there are few.
_ACK_WORDS = frozenset("""
ok okay k kk thanks thank you thx ty cheers great perfect got it noted nice cool
good fine understood ack acknowledged clear all right alright super excellent
very much many lovely brilliant makes sense sounds wonderful 👍 🙏 👌 ✅
""".split())
_WORD = re.compile(r"[\w']+|[^\w\s]", re.U)


def _log(msg: str) -> None:
    try:
        print(f"[{time.strftime('%H:%M:%S')}] points: {msg}", flush=True)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Reading text
# ---------------------------------------------------------------------------

def _norm_id(i: str) -> str:
    i = i.strip()
    return "P" + i[1:].lower() if i[:1] in "pP" else i


def point_ids(text: str) -> list[str]:
    """The ``[point Pn]`` lines of a delivered message, in order."""
    out = []
    for m in _POINT_LINE.finditer(text or ""):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def strip_point_lines(text: str) -> str:
    return _POINT_LINE_STRIP.sub("", text or "").strip()


_BARE_POINT_LINE = re.compile(rf"^\[point ({POINT_ID})\]([ \t]*)$", re.M)


def tag_point_lines(text: str, where: str) -> str:
    """Each bare ``[point Pn]`` line of a message naming where it was written
    (#482): ``[point P12 · thread "Phone tables"]``, ``[point P12 · main
    chat]``. Lines that name a place already stay as they are."""
    where = " ".join(str(where or "").replace("]", ")").split())
    if not where:
        return text
    return _BARE_POINT_LINE.sub(lambda m: f"[point {m.group(1)} · {where}]{m.group(2)}", text or "")


def _prose(text: str) -> str:
    """The reply without its code fences and quoted lines: a ``Re Pn:`` shown
    as an example, or quoted from someone else, answers nothing."""
    out, fence = [], ""
    for ln in (text or "").split("\n"):
        m = _FENCE_ANY.match(ln)
        if fence:
            # Closed by a bare run of its own character, at least as long.
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = ""
            out.append("")
            continue
        if m:
            fence = m.group(1)
            out.append("")
            continue
        out.append("" if re.match(r"^[ \t]*>", ln) else ln)
    return "\n".join(out)


def task_ref(ref) -> str:
    """A task as a plan names it: "#104", or "ED-104" with its project's key;
    "" when it is not one."""
    m = _TASK_REF_ONE.fullmatch(str(ref or "").strip())
    if not m or not int(m.group(2)):
        return ""
    return f"{m.group(1).upper()}-{int(m.group(2))}" if m.group(1) else f"#{int(m.group(2))}"


def re_marks(text: str) -> dict[str, dict]:
    """The points a reply answers by ``Re Pn:`` at the start of a paragraph,
    in order, each ``{"plan": bool, "task": "#104" or ""}``. A point said both
    ways in one reply is delivered: the plain ``Re Pn:`` wins."""
    out: dict[str, dict] = {}
    for m in _RE_HEAD.finditer(_prose(text)):
        plan = m.group("plan") is not None or m.group("plan2") is not None
        mark = m.group("plan") or m.group("plan2") or ""
        tm = re.search(_TASK_REF + r"(?=[ \t]*\)$)", mark)
        task = task_ref(tm.group(0)) if tm else ""
        for i in _ID_IN.findall(m.group(1)):
            i = _norm_id(i)
            cur = out.get(i)
            if cur is None:
                out[i] = {"plan": plan, "task": task}
            elif not plan:
                cur.update(plan=False, task="")
            elif cur["plan"] and task:
                cur["task"] = task
    return out


def re_ids(text: str) -> list[str]:
    """The points a reply answers by ``Re Pn:`` at the start of a paragraph."""
    return list(re_marks(text))


def is_bare_ack(text: str) -> bool:
    """"ok", "thanks!", "got it, thanks 👍": an acknowledgement and nothing else."""
    t = (text or "").strip().lower()
    if not t or len(t) > 60 or "\n" in t:
        return False
    words = [w for w in _WORD.findall(t) if w not in ".,!?-–—:;)(" and w.strip()]
    return 0 < len(words) <= 6 and all(w in _ACK_WORDS for w in words)


def _comment_items(text: str) -> tuple[str, list[str]] | None:
    """A "## Review comments (N)" or "## Points (N)" message as (its head,
    each item), or None when it is not one. Split at ``**N.**`` lines outside
    code fences."""
    if not _COMMENTS_HEAD.match(text or ""):
        return None
    lines = text.split("\n")
    starts, fence = [], None
    for i, ln in enumerate(lines):
        f = _FENCE.match(ln)
        if f:
            fence = None if fence == f.group(1) else (fence or f.group(1))
            continue
        if fence is None and _COMMENT_ITEM.match(ln):
            starts.append(i)
    if not starts:
        return None
    head = "\n".join(lines[:starts[0]]).rstrip()
    items = ["\n".join(lines[a:b]).strip() for a, b in zip(starts, starts[1:] + [len(lines)])]
    return head, items


def _head_words(head: str) -> str:
    """The words a points message carries above its first item: its head
    without the ``## Points (N)`` title line and its ``[image]`` lines. They
    are a point of their own (the person typed them as the message and then
    added points under them; the editor now makes them point 1 itself, this
    keeps an older page's send whole)."""
    lines = (head or "").split("\n")[1:]
    return "\n".join(ln for ln in lines if not ln.startswith(message_refs.PREFIXES)).strip()


def _point_texts(split: tuple[str, list[str]]) -> list[str]:
    """One text per point of a split message: the head's words first when it
    has any, then each item."""
    head, items = split
    words = _head_words(head)
    return ([words] if words else []) + list(items)


def _first_words(text: str, n: int = _WORDS) -> str:
    t = " ".join(strip_point_lines(text).split())
    t = re.sub(r"^\*\*\d+\.\*\*\s*", "", t)
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


_MD_NOISE = re.compile(r"[*_`#>|~\\\[\]]")


def norm_text(text: str) -> str:
    """Loose text for finding a quoted passage in a balloon's markdown: no
    markup characters, one space between words, lower case (the chat page's
    foldNorm, for the same job)."""
    return " ".join(_MD_NOISE.sub("", text or "").split()).lower()


def quotes(text: str) -> list[str]:
    """The passages a point quotes, normalised, those long enough to name a
    balloon (:func:`raw_quotes` for the words as written)."""
    return [q for q in (norm_text(x) for x in raw_quotes(text)) if len(q) >= _QUOTE_MIN]


def raw_quotes(text: str) -> list[str]:
    """The passages a point quotes, as written: each run of ``> `` lines (a
    review comment starts ``**1.** > the passage``; the person may quote by
    hand), outside code fences."""
    out, cur, fence = [], [], None
    for ln in strip_point_lines(text).split("\n"):
        f = _FENCE_ANY.match(ln)
        if fence:
            if f and f.group(1)[0] == fence[0] and len(f.group(1)) >= len(fence) and not f.group(2).strip():
                fence = None
            continue
        if f:
            fence = f.group(1)
            continue
        m = re.match(r"^\s*(?:\*\*\d+\.\*\*\s*)?>\s?(.*)$", ln)
        if m:
            cur.append(m.group(1))
            continue
        if cur:
            out.append(" ".join(cur))
            cur = []
    if cur:
        out.append(" ".join(cur))
    return [" ".join(x.split()) for x in out if x.strip()]


def balloon_refs(text: str, room_id: str) -> list[str]:
    """The balloons of this room the text links to, by message id, in order."""
    return [mid for _url, room, mid in message_refs.find_message_refs(text or "") if room == room_id]


def said(text: str, pid: str, how: str = "re") -> str:
    """What an answer says to a point, for a list that shows the point with
    its answer: the paragraph starting ``Re Pn:`` and those after it up to the
    next ``Re Pm:`` (``how`` "re"), else the reply's first words."""
    prose = _prose(text).strip()
    if how == "re":
        paras = [p.strip() for p in re.split(r"\n[ \t]*\n", prose) if p.strip()]
        heads = [(_RE_HEAD.match(p), p) for p in paras]
        start = next((i for i, (m, _p) in enumerate(heads)
                      if m and _norm_id(pid) in [_norm_id(x) for x in _ID_IN.findall(m.group(1))]), None)
        if start is not None:
            take = [paras[start]]
            for m, p in heads[start + 1:]:
                if m:
                    break
                take.append(p)
            out = " ".join("\n\n".join(take).split())
            return out if len(out) <= _SAID_MAX else out[:_SAID_MAX - 1].rstrip() + "…"
    out = " ".join(prose.split())
    return out if len(out) <= _SAID_PLAIN else out[:_SAID_PLAIN - 1].rstrip() + "…"


def _deliverable(text: str, ids: list[str]) -> str:
    """The message as typed to the agent: a ``[point Pn]`` line under it, or
    under each item of a review-comments or points message (under the item's
    own ``[image]`` lines, so each image stays with its point)."""
    if not ids:
        return text
    split = _comment_items(text)
    if split and len(split[1]) == len(ids):
        head, items = split
        return head + "\n\n" + "\n\n".join(f"{it}\n\n[point {i}]" for it, i in zip(items, ids))
    if split and len(split[1]) + 1 == len(ids) and _head_words(split[0]):
        # The head's words are the first point: their line under the head
        # (under its images, so they stay with it).
        head, items = split
        return head + f"\n\n[point {ids[0]}]\n\n" + "\n\n".join(f"{it}\n\n[point {i}]" for it, i in zip(items, ids[1:]))
    return text.rstrip() + "\n\n" + "\n".join(f"[point {i}]" for i in ids)


# ---------------------------------------------------------------------------
# The ledger on disk
# ---------------------------------------------------------------------------

# How the answered asks are numbered: 2 since an ask holding two questions is
# two asks (#195), which moves the number of every ask after it in its
# message; asks.realign renumbers a ledger from before.
ASKS_KEYS = 2


def _dir() -> Path:
    # Beside the rooms, wherever they are kept.
    return Path(_d.chatroom.ROOMS_DIR).parent / "points"


_ROOM_ID = re.compile(r"room-[0-9a-f]+")


def _path(room_id: str) -> Path:
    if not _ROOM_ID.fullmatch(room_id or ""):
        raise ValueError(f"not a room id: {room_id!r}")
    return _dir() / f"{room_id}.json"


def _empty(room_id: str) -> dict:
    return {"version": 1, "roomId": room_id, "next": 1, "points": [],
            "approvals": {}, "dones": {}, "asks": {}, "asksSettledAt": 0.0, "lastPersonAt": 0.0, "derived": DERIVED,
            "asksKeys": ASKS_KEYS, "migrated": MIGRATED}


def _valid(d) -> bool:
    return isinstance(d, dict) and isinstance(d.get("points"), list)


def _clean(led: dict, room_id: str) -> dict:
    """Whatever is not a point is dropped, and the counter never goes back
    below a number in use."""
    out = _empty(room_id)
    out["derived"] = led.get("derived") if isinstance(led.get("derived"), int) else 0
    if isinstance(led.get("approvals"), dict):
        out["approvals"] = led["approvals"]
    if isinstance(led.get("dones"), dict):
        out["dones"] = led["dones"]
    if isinstance(led.get("asks"), dict):
        out["asks"] = led["asks"]
    if isinstance(led.get("turnEnds"), dict):          # #361: each agent's last turn end
        out["turnEnds"] = {k: float(v) for k, v in led["turnEnds"].items()
                           if isinstance(k, str) and isinstance(v, (int, float))}
    out["asksKeys"] = led["asksKeys"] if isinstance(led.get("asksKeys"), int) else 1
    out["migrated"] = led["migrated"] if isinstance(led.get("migrated"), int) else 0
    try:
        out["asksSettledAt"] = float(led.get("asksSettledAt") or 0)
    except (TypeError, ValueError):
        out["asksSettledAt"] = 0.0
    try:
        out["lastPersonAt"] = float(led.get("lastPersonAt") or 0)
    except (TypeError, ValueError):
        pass
    try:
        cleared = float(led.get("decisionsClearedAt") or 0)
    except (TypeError, ValueError):
        cleared = 0.0
    if cleared:
        out["decisionsClearedAt"] = cleared     # Clear all on Needs you's Decisions (#279)
    pts = [p for p in led["points"] if isinstance(p, dict) and isinstance(p.get("id"), str)
           and isinstance(p.get("n"), int)]
    for p in pts:
        p.setdefault("answers", [])
        p.setdefault("followUps", [])
        p.setdefault("state", "open")
        if p["state"] == "answered":        # a ledger from before the stages
            p["state"] = "delivered"
        p.setdefault("createdAt", 0.0)
    out["points"] = pts
    try:
        nxt = int(led.get("next") or 1)
    except (TypeError, ValueError):
        nxt = 1
    out["next"] = max([nxt] + [p["n"] + 1 for p in pts])
    if led.get("damaged"):
        out["damaged"] = led["damaged"]
    return out


def _read_file(p: Path):
    """The file's ledger; None when it is missing or damaged (not JSON, not a
    ledger). A file that cannot be read just now (locked, no access) raises:
    it is not damage, and nothing is replaced for it."""
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        d = json.loads(raw)
    except ValueError:
        return None
    return d if _valid(d) else None


def _copy(led: dict) -> dict:
    """A ledger's own copy. A ledger holds only JSON's types (it is parsed
    from its file or its saved text), which marshal copies ~3x faster than a
    JSON round trip: three copies of a PO's 1.6 MB ledger per send (#256)."""
    return marshal.loads(marshal.dumps(led))


def load(room_id: str, *, shared: bool = False) -> dict:
    """A room's ledger (a fresh one when it has none). A damaged file falls
    back to the version before it, kept as ``.prev``; if both are gone the
    ledger starts again, numbering after the last it can still see, and
    ``damaged`` says when. ``shared``: the cached ledger itself, to read and
    never change (a chat's poll: copying hundreds of points cost it more than
    the rest of the points' view, #228)."""
    with _LOCK:
        p = _path(room_id)
        try:
            mt = p.stat().st_mtime_ns
        except OSError:
            mt = None
        hit = _CACHE.get(room_id)
        if hit and hit[0] == mt and mt is not None:
            return hit[1] if shared else _copy(hit[1])
        if mt is None:
            _SCANNED.pop((room_id, "~upto"), None)      # an older ledger: its chat is gone through again
            prev = _read_file(p.with_suffix(".json.prev"))
            return _clean(prev, room_id) if prev else _empty(room_id)
        d = _read_file(p)
        if d is None:
            _SCANNED.pop((room_id, "~upto"), None)
            prev = _read_file(p.with_suffix(".json.prev"))
            _log(f"{room_id}: the ledger could not be read"
                 + ("; the version before it is used" if prev else "; it starts again"))
            chat_store.set_aside(p)
            d = prev or {**_empty(room_id), "damaged": time.time()}
            led = _clean(d, room_id)
            _save(room_id, led)
            return _copy(led)
        led = _clean(d, room_id)
        _CACHE[room_id] = (mt, led)
        return _copy(led)


SAVES: dict[str, int] = {}     # room id → ledger saves by this hub (two in one clock tick share an mtime)
SAVED = 0                      # every ledger save by this hub: what was worked out of the ledgers is stale


def _saved_elsewhere(room_id: str) -> None:
    """Another copy of the hub saved this ledger (chat_store.elsewhere)."""
    global SAVED
    SAVES[room_id] = SAVES.get(room_id, 0) + 1
    SAVED += 1
    _CACHE.pop(room_id, None)
    _PARTS.pop(room_id, None)
    if _d is not None:
        _d.invalidate_session_listing()


chat_store.elsewhere("points", _LOCK, _saved_elsewhere)


def _save(room_id: str, led: dict) -> None:
    if os.environ.get("ENSEMBLE_PTY_PREFLIGHT"):
        return
    p = _path(room_id)

    def kept(body: str) -> None:
        global SAVED
        SAVES[room_id] = SAVES.get(room_id, 0) + 1
        SAVED += 1
        try:
            _CACHE[room_id] = (p.stat().st_mtime_ns, json.loads(body))
        except OSError:
            _CACHE.pop(room_id, None)
        _PARTS.pop(room_id, None)      # worked out of the ledger before: let it go
        try:
            _d.invalidate_session_listing()
        except Exception:
            pass
    chat_store.save("points", room_id, p, led, keep_prev=True, then=kept)


def with_ledgers() -> set[str]:
    """The rooms that have a ledger (or its .prev), from one listing of the
    folder: a point chip looks in every room of a project, and two stats per
    room per chip held a chat's open (#247)."""
    out = set()
    try:
        with os.scandir(_dir()) as it:
            for e in it:
                stem = e.name.split(".", 1)[0]
                if e.name in (stem + ".json", stem + ".json.prev") and _ROOM_ID.fullmatch(stem):
                    out.add(stem)
    except OSError:
        pass
    return out


def exists(room_id: str) -> bool:
    if not _ROOM_ID.fullmatch(room_id or ""):
        return False
    return _path(room_id).exists() or _path(room_id).with_suffix(".json.prev").exists()


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

def _agents(room: dict) -> list[dict]:
    return [p for p in room.get("participants", []) if p.get("kind") == "agent"]


def _solo(room: dict) -> bool:
    return room.get("mode") == "solo" or len(_agents(room)) == 1


def _owner_for(room: dict, to: str) -> str:
    """Whose point it is: the one agent addressed, else the room's owner."""
    idents = [p.get("identity", "") for p in _agents(room)]
    if to and to in idents:
        return to
    try:
        own = _d.chatroom.owners(room)
    except Exception:
        own = []
    return (own[0] if own else (idents[0] if idents else ""))


def _find(led: dict, pid: str) -> dict | None:
    return next((p for p in led["points"] if p["id"] == pid), None)


def _new_point(led: dict, text: str, owner: str, now: float, key: str, sid: str,
               n: int | None = None, sub: str = "", parent: str = "", mid: str = "") -> dict:
    if n is None:
        n = led["next"]
        led["next"] = n + 1
    p = {"id": f"P{n}{sub}", "n": n, "text": text[:TEXT_MAX], "owner": owner,
         "state": "open", "createdAt": now, "stateAt": now, "openedAt": now,
         "key": key, "mid": mid, "sessionId": sid, "answers": [], "followUps": [],
         "reminded": 0.0}
    if parent:
        p["parent"] = parent
    led["points"].append(p)
    return p


def _set_state(p: dict, state: str, now: float) -> bool:
    if p.get("state") == state:
        return False
    p["state"] = state
    p["stateAt"] = now
    if state == "open":
        p["openedAt"] = now
        p["reminded"] = 0.0
    return True


def _last_at(p: dict, plan: bool) -> float:
    return max([float(a.get("at") or 0) for a in p["answers"] if (a.get("kind") == "plan") == plan] + [0.0])


def _answer(p: dict, key: str, mid: str, at: float, how: str, summary: str = "",
            plan: bool = False, task: str = "", words: str = "") -> bool:
    """Link an answer, or a plan. A new answer delivers an open or planned
    point; a new plan moves an open point to planned, and a delivered one back
    to planned when it is newer than the delivery (more work after all), and
    links the task it names. One already linked only follows its run to its
    latest balloon (and takes a task named since). ``words``: what it says to
    the point (:func:`said`), kept as ``said`` for the lists. A point already
    followed up stays so: its follow-up, not a late answer, closed it."""
    for a in p["answers"]:
        if a.get("key") == key:
            moved = False
            if plan and task and a.get("task") != task:
                a["task"] = p["task"] = task
                moved = True
            if a.get("mid") != mid and mid:
                a["mid"], a["at"] = mid, at
                moved = True
            if words and a.get("said") != words:
                a["said"] = words
                moved = True
            return moved
    now = at or time.time()
    st = p.get("state")
    extra = {**({"summary": summary[:300]} if summary else {}), **({"said": words} if words else {})}
    if plan:
        newer = (at or 0) >= _last_at(p, False)
        p["answers"].append({"key": key, "mid": mid, "at": at, "how": how, "kind": "plan",
                             **({"task": task} if task else {}), **extra})
        if task:
            p["task"] = task
        if st == "open" or (st == "delivered" and newer):
            _set_state(p, "planned", now)
        return True
    p["answers"].append({"key": key, "mid": mid, "at": at, "how": how, **extra})
    if st == "open" or (st == "planned" and (at or 0) >= _last_at(p, True)):
        _set_state(p, "delivered", now)
    return True


# ---------------------------------------------------------------------------
# A follow-up closes the point it follows
# ---------------------------------------------------------------------------

_TEXTS: dict[str, tuple[list, dict]] = {}     # session -> (its stat, balloon id -> text)
_TEXTS_MAX = 32                               # sessions kept: a PO chat rotates often, its old ones never change


def _session_texts(room: dict, sid: str) -> dict[str, str] | None:
    """A solo chat's balloon texts by id for one of its own sessions, or
    None. Kept while the transcript is unchanged (its stat): a rotated
    session is read once, not on every send that scans its answers."""
    st = _session_stat(sid)
    hit = _TEXTS.get(sid)
    if hit is not None and st is not None and hit[0] == st:
        return hit[1]
    turns = _d.solo_turns(room, sid)
    if turns is None:
        return None
    texts = {}
    for mid, t in turns.items():
        text = t.get("text") or ""
        if t.get("role") == "user":
            text = strip_point_lines(_d.message_refs.strip_message_refs(text))
        texts[mid] = text
    if st is not None:
        _TEXTS.pop(sid, None)
        _TEXTS[sid] = (st, texts)
        while len(_TEXTS) > _TEXTS_MAX:
            _TEXTS.pop(next(iter(_TEXTS)))
    return texts


def _balloon_text(room_id: str, mid: str, cache: dict) -> str | None:
    """A balloon's text as its link shows it, or None when the hub cannot
    find it. A solo chat's balloon is a transcript turn: its session is read
    once (:func:`_session_texts`, held in ``cache`` under ``("sid", sid)``
    for the pass) and serves every balloon of that session; a room's message
    is resolved on its own. The pass of a send reads only the sessions its
    quote scan reaches; the one-off derivation is handed every session,
    read outside the lock."""
    key = ("text", mid)
    if key in cache:
        return cache[key]
    text = None
    sid, sep, n = mid.rpartition(":")
    if sep and sid and (n.isdigit() or (n[:1] == "q" and n[1:].isdigit())):
        if ("room",) not in cache:
            cache[("room",)] = _d.chatroom.get_room(room_id)
        room = cache[("room",)]
        if ("sid", sid) not in cache:
            cache[("sid", sid)] = _session_texts(room, sid) if room else None
        text = (cache[("sid", sid)] or {}).get(mid)
    else:
        ref = _d.resolve_message_ref(room_id, mid)
        text = (ref.get("text") or "") if ref else None
    cache[key] = text
    return text


def _balloon_words(room_id: str, mid: str, cache: dict) -> str:
    """A balloon's text, normalised, read once per pass ("" when the hub
    cannot find it)."""
    if mid in cache:
        return cache[mid]
    try:
        text = _balloon_text(room_id, mid, cache)
    except Exception as e:      # noqa: BLE001 — a balloon that cannot be read names nothing
        _log(f"{room_id}: balloon {mid} not read: {e!r}")
        text = None
    cache[mid] = norm_text(text or "")
    return cache[mid]


def _answer_mids(p: dict) -> list[tuple[float, str, dict]]:
    """(when, balloon, answer) of each answer and plan of a point that has a balloon."""
    return [(float(a.get("at") or 0), a["mid"], a) for a in p.get("answers") or [] if a.get("mid")]


_PID_RE = re.compile(r"\bP(\d{1,5}[a-z]?)\b", re.I)


def _named_ids(text: str) -> set[str]:
    """The point ids a text names (``P45``), outside its quoted passages."""
    body = "\n".join(ln for ln in strip_point_lines(text).split("\n") if not re.match(r"^\s*(?:\*\*\d+\.\*\*\s*)?>", ln))
    return {_norm_id("P" + m) for m in _PID_RE.findall(body)}


def _ancestors(pts: dict, p: dict) -> set[str]:
    out, cur = set(), p
    while cur and cur.get("replyTo") and cur["replyTo"] not in out:
        out.add(cur["replyTo"])
        cur = pts.get(cur["replyTo"])
    return out


def follow_parent(led: dict, p: dict, room_id: str, cache: dict | None = None,
                  scan: int = _FOLLOW_SCAN) -> dict | None:
    """The point ``p`` follows up, or None: an older point whose answer (or
    plan) balloon ``p`` links to, else one whose answer holds a passage ``p``
    quotes. A link beats a quote; among links, and among quotes, the newest
    balloon wins. One balloon may answer several points ("Re P1: … Re P2:
    …"): of those, the point whose own words (``said``) ``p`` quotes, else
    the one ``p`` names (``P2``), else the newest. A point never follows
    itself, its own descendants, a point of the same message, or one made
    after it."""
    cache = {} if cache is None else cache
    pts = _live(led)
    text = p.get("text") or ""
    refs = balloon_refs(text, room_id)
    qs = quotes(text)
    if not refs and not qs:
        return None
    others = [o for o in led["points"] if o is not p and o.get("mid") != p.get("mid")
              and o["createdAt"] <= p["createdAt"] and o["state"] != "split"
              and o["id"] not in _ancestors(pts, p) and p["id"] not in _ancestors(pts, o)]
    # Newest balloon first; of one balloon, the newest point first.
    answers = sorted(((at, mid, o, a) for o in others for at, mid, a in _answer_mids(o)),
                     key=lambda x: (-x[0], -float(x[2]["createdAt"]), x[2]["id"]))
    said_has = lambda a: bool(qs) and any(q in norm_text(a.get("said") or "") for q in qs)   # noqa: E731
    named = _named_ids(text)
    if refs:
        linked = [(mid, o, a) for _at, mid, o, a in answers if mid in refs]
        if linked:
            first = linked[0][0]
            same = [(o, a) for mid, o, a in linked if mid == first]
            for o, a in same:
                if said_has(a):
                    return o
            for o, _a in same:
                if o["id"] in named:
                    return o
            return same[0][0]
    if qs:
        seen = answers[:scan]
        for _at, _mid, o, a in seen:
            if said_has(a):
                return o
        for _at, mid, o, _a in seen:
            words = _balloon_words(room_id, mid, cache)
            if words and any(q in words for q in qs):
                return o
    return None


def _link_follow(parent: dict, child: dict, now: float) -> bool:
    """``child`` follows up ``parent``: the parent is handled (closed as
    ``followed`` while it was waiting for the person's check; one in
    progress stays so, its delivery still to come, and an acknowledged or
    dropped one only gets the link), the child carries ``replyTo``."""
    if child.get("replyTo") == parent["id"]:
        return False
    parent.setdefault("followedBy", child["id"])     # the first follow-up; later ones only point back
    child["replyTo"] = parent["id"]
    if parent["state"] == "delivered":
        # What closing it changed, for discard() of the child's send.
        child["followUndo"] = {"state": parent["state"], "stateAt": parent.get("stateAt")}
        _set_state(parent, "followed", now)
        parent["followedAt"] = now
        child["followUndo"]["stateAt2"] = parent["stateAt"]
    return True


def _unlink_follow(led: dict, child: dict) -> None:
    """A follow-up point is taken back (discard): its parent no longer names
    it, and is as it was before the child closed it, unless it moved since or
    another follow-up still closes it."""
    parent = next((p for p in led["points"] if p["id"] == child.get("replyTo")), None)
    if parent is None:
        return
    others = sorted((p for p in led["points"] if p is not child and p.get("replyTo") == parent["id"]),
                    key=lambda p: (p["createdAt"], p["id"]))
    if parent.get("followedBy") == child["id"]:
        if others:
            parent["followedBy"] = others[0]["id"]
        else:
            parent.pop("followedBy", None)
    u = child.get("followUndo") or {}
    if u and not others and parent.get("stateAt") == u.get("stateAt2"):
        parent["state"] = u["state"]
        if u.get("stateAt") is None:
            parent.pop("stateAt", None)
        else:
            parent["stateAt"] = u["stateAt"]
        parent.pop("followedAt", None)


def _follow_new(led: dict, made: list[dict], room_id: str, now: float) -> None:
    """Each point just made follows up what it links to or quotes."""
    cache: dict = {}
    for p in made:
        try:
            parent = follow_parent(led, p, room_id, cache)
        except Exception as e:  # noqa: BLE001 — the point is made anyway
            _log(f"{room_id}: follow-up of {p['id']} not read: {e!r}")
            parent = None
        if parent is not None:
            _link_follow(parent, p, now)


def warm_balloons(room_id: str, room: dict, led: dict) -> dict:
    """The reading of the one-off derivation, done ahead of it: every session
    of the room read once, as the cache :func:`derive_follow_ups` takes.
    Called before the lock, so a long backlog does not hold up sends."""
    cache: dict = {("room",): room}
    for sid in _session_ids(room, led):
        try:
            cache[("sid", sid)] = _session_texts(room, sid)
        except Exception as e:  # noqa: BLE001 — that session's balloons name nothing
            _log(f"{room_id}: session {sid} not read: {e!r}")
            cache[("sid", sid)] = None
    return cache


def derive_follow_ups(led: dict, room_id: str, cache: dict | None = None) -> bool:
    """An older ledger, once: the words of every answer that has none, then
    every point's follow-up link where it can be derived (a later point
    quoting or linking an answer). The words come first: a link is kept for
    good, and which point of a shared balloon a quote follows is read from
    them. ``cache`` is :func:`warm_balloons`'s reading, when the caller did
    it ahead. Returns whether anything changed."""
    changed = False
    cache = {} if cache is None else cache
    for p in led["points"]:
        for a in p.get("answers") or []:
            if a.get("said") or not a.get("mid"):
                continue
            try:
                text = _balloon_text(room_id, a["mid"], cache)
            except Exception as e:  # noqa: BLE001 — that answer keeps no words
                _log(f"{room_id}: answer {a['mid']} of {p['id']} not read: {e!r}")
                text = None
            if text:
                a["said"] = said(text, p["id"], "re" if a.get("how") == "re" else "plain")
                changed = True
    for p in sorted(led["points"], key=lambda x: (x["createdAt"], x["id"])):
        if p.get("replyTo") or p["state"] == "split":
            continue
        parent = follow_parent(led, p, room_id, cache, scan=10 ** 6)
        if parent is not None:
            changed |= _link_follow(parent, p, float(p["createdAt"]))
    return changed


def _see_balloon(p: dict, mid: str, sid: str = "") -> bool:
    if not mid:
        return False
    if not p.get("mid"):
        p["mid"] = mid
        if sid:
            p["sessionId"] = sid
        return True
    if p["mid"] != mid and mid not in p["followUps"]:
        p["followUps"].append(mid)
        return True
    return False


def _live(led: dict) -> dict:
    return {p["id"]: p for p in led["points"]}


# ---------------------------------------------------------------------------
# A message from the person
# ---------------------------------------------------------------------------

def take(room: dict, text: str, to: str = "", key: str = "", now: float | None = None,
         sid: str = "") -> tuple[str, list[str]]:
    """The person sends ``text`` to ``to`` (an agent, or everyone). Returns
    (the text to deliver, the points it carries). A new message becomes one
    point, a review-comments message one per comment; ``Re Pn:`` reopens Pn;
    a bare acknowledgement acknowledges what was answered since they last
    spoke and carries nothing. The same ``key`` again (a retried send) is the
    same points, never new ones."""
    now = time.time() if now is None else now
    rid = room.get("id", "")
    body = (text or "").strip()
    if not rid or not body or body.startswith("/") or _d.hub_input_kind(body)["kind"] != "human" \
            or body.startswith(_d.PO_MESSAGE_PREFIX):
        return text, []
    try:
        sync(rid, force=True, room=room if "messages" in room else None)
    except Exception as e:      # answers are looked for again at the next poll
        _log(f"{rid}: answers not read before a new message: {e!r}")
    with _LOCK:
        led = load(rid)
        if key:
            again = sorted((p for p in led["points"] if p.get("key") == key), key=lambda p: p["createdAt"])
            if again:
                return _deliverable(text, [p["id"] for p in again]), [p["id"] for p in again]
        pts = _live(led)
        owner = _owner_for(room, to)
        if not sid and _solo(room):
            part = next(iter(_agents(room)), {})
            sid = part.get("sessionId", "") or ""
        follow = [i for i in re_ids(body) if i in pts]
        if follow:
            words = strip_point_lines(body)[:TEXT_MAX]
            for i in follow:
                p = pts[i]
                # What this send changed, for discard() when it is refused
                # or dropped: one entry per send, newest last.
                u = {"key": key, "at": now, **{k: p.get(k) for k in _UNDO_FIELDS}}
                if p["state"] in ("planned", "delivered", "acked", "dropped", "followed"):
                    _set_state(p, "open", now)
                    p["reopenedAt"] = now
                p["followKey"] = key or p.get("followKey", "")
                p.setdefault("follows", []).append({"text": words, "at": now, "key": key})
                u["stateAt2"] = p.get("stateAt")
                p["undo"] = (p.get("undo") if isinstance(p.get("undo"), list) else [])[-(_UNDO_KEEP - 1):] + [u]
            led["lastPersonAt"] = now
            _save(rid, led)
            return _deliverable(text, follow), follow
        if is_bare_ack(body):
            since = float(led.get("lastPersonAt") or 0)
            for p in led["points"]:
                if p["state"] == "delivered" and any(a.get("at", 0) > since and a.get("kind") != "plan"
                                                     for a in p["answers"]):
                    _set_state(p, "acked", now)
                    p["ackedBy"] = "reply"
            led["lastPersonAt"] = now
            _save(rid, led)
            return text, []
        split = _comment_items(body)
        texts = _point_texts(split) if split else [body]
        made = [_new_point(led, t, owner, now, key, sid) for t in texts]
        ask_mid, sep, ask_n = key[4:].rpartition(":") if key.startswith("ask:") else ("", "", "")
        if sep and ask_n in (led.get("asks", {}).get(ask_mid) or {}):
            for p in made:
                _set_state(p, "acked", now)
                p["ackedBy"] = "ask"
        if split and _REVIEW_HEAD.match(body):
            for p in made:
                p["comment"] = True
        # A comment on an answer, or a message linking or quoting one, follows
        # up the point it answered: that point is handled, no thumbs up owed.
        _follow_new(led, made, rid, now)
        # Needs you (#209): an answer about a task this message names is
        # superseded by it. What they saw stays until they are done with it
        # (P395: writing again deals with nothing).
        try:
            _supersede(led, made, rid, now, key)
        except Exception as e:  # noqa: BLE001 — the point is made anyway
            _log(f"{rid}: superseded points not read: {e!r}")
        led["lastPersonAt"] = now
        _save(rid, led)
        ids = [p["id"] for p in made]
        return _deliverable(text, ids), ids


_UNDO_FIELDS = ("state", "stateAt", "openedAt", "reopenedAt", "reminded", "followKey")


_UNDO_KEEP = 10                 # sends a point remembers how to take back


def discard(room_id: str, ids: list[str], key: str = "") -> None:
    """Take back what ONE send did to the ledger when the hub refused it (and
    does not hold it) or the person discarded it: a point it made goes (the
    text is still in the person's box, its next attempt makes it again;
    numbers are not reused); a point it followed up is as it was before,
    unless it moved since. ``key`` names the send (without one, the last
    send to each point). Several sends are taken back newest first. What
    it closed by itself (Needs you's seen and superseded) is open again."""
    if not ids and not key:
        return
    with _LOCK:
        led = load(room_id)
        changed = False
        keep, gone = [], []
        for p in led["points"]:
            if p["id"] not in ids:
                keep.append(p)
                continue
            stack = p.get("undo") if isinstance(p.get("undo"), list) else []
            u = next((x for x in reversed(stack) if x.get("key") == key), None) if key \
                else (stack[-1] if stack else None)
            if u is not None:
                changed = True
                stack.remove(u)
                if not stack:
                    p.pop("undo", None)
                fl = p.get("follows") or []
                for f in [f for f in fl if f.get("at") == u.get("at")]:
                    fl.remove(f)
                if p.get("stateAt") == u.get("stateAt2"):
                    for k in _UNDO_FIELDS:
                        if u.get(k) is None:
                            p.pop(k, None)
                        else:
                            p[k] = u[k]
                keep.append(p)
            elif ((not key or p.get("key") == key) and p["state"] == "open"
                  and not p["answers"] and not p.get("follows")):
                changed = True
                gone.append(p)
            else:
                keep.append(p)
        if changed:
            led["points"] = keep
            # A follow-up it made no longer closes the point it followed up.
            for p in gone:
                if p.get("replyTo"):
                    _unlink_follow(led, p)
        changed |= _undo_auto(led, key)
        if changed:
            _save(room_id, led)


# ---------------------------------------------------------------------------
# Finding answers
# ---------------------------------------------------------------------------

def _session_ids(room: dict, led: dict) -> list[str]:
    sids: list[str] = []

    def add(s):
        s = (s or "").strip()
        if s and s not in sids:
            sids.append(s)
    for part in _agents(room):
        for r in part.get("rotations") or []:
            if isinstance(r, dict):
                add(r.get("fromSessionId"))
                add(r.get("toSessionId"))
        add(part.get("sessionId"))
    for p in led["points"]:
        add(p.get("sessionId"))
    return sids


def _session_stat(sid: str, *, immediate: bool = False, ended: bool = False) -> list | None:
    """[size, mtime] of a session's transcript (Claude's, the text the hub
    kept of a deleted one, or Codex's rollouts), None when it has none.
    ``ended``: a session that ended long ago (rotated out), whose Codex
    rollout is not looked for as one written just now (#305)."""
    try:
        tp = _d.find_transcript(sid, immediate=immediate)
        if tp:
            st = Path(tp).stat()
            return [st.st_size, round(st.st_mtime, 3)]
        # Deleted, its text kept by the hub (#265): asked before Codex, whose
        # miss globs its whole rollout tree (seconds a minute in a replay).
        kept = _d.kept_session(sid)
        if kept:
            return kept[1]
        cx = _d.agents.get_agent("codex")
        st = (cx.session_stat(sid, new=False) if ended else cx.session_stat(sid)) if cx is not None else None
        return [st["size"], round(st["mtime"], 3)] if st else None
    except (OSError, TypeError, KeyError, AttributeError):
        return None


def _scan_turns(led: dict, sid: str, turns: list[dict]) -> bool:
    """One session's turns (a one-agent chat): link each point's balloon, and
    the answers to it."""
    pts = _live(led)
    if not pts:
        return False
    changed = False
    implicit, run = None, ""
    seen: set[tuple] = set()        # (point, answer key) found in this reading
    for mid, t in _d.page_turn_ids(sid, turns):
        ts = _d._turn_epoch(t.get("timestamp"))
        text = t.get("text") or ""
        if t.get("role") == "user":
            implicit = None
            if (t.get("kind") or "human") != "human":
                continue
            found = [i for i in point_ids(text)
                     if i in pts and (not ts or ts >= pts[i]["createdAt"] - SLACK_S)]
            # A point taken in from before the ledger has no line: its balloon.
            found += [i for i, p in pts.items() if p.get("adopted") and p.get("mid") == mid and i not in found]
            for i in found:
                changed |= _see_balloon(pts[i], mid, sid)
            # A line read while the agent was busy is not followed by its
            # reply but by more of the work it was doing: only Re Pn: answers.
            if len(found) == 1 and not t.get("queued"):
                implicit, run = found[0], mid
            continue
        marks = re_marks(text)
        told = [i for i in marks if i in pts and (not ts or ts >= pts[i]["createdAt"] - SLACK_S)]
        for i in told:
            changed |= _answer(pts[i], mid, mid, ts, "re", words=said(text, i), **marks[i])
            seen.add((i, mid))
        if implicit and implicit not in told:
            if t.get("interim"):
                continue        # written between two tool calls: still working
            changed |= _answer(pts[implicit], "after:" + run, mid, ts, "implicit", words=said(text, implicit, "plain"))
            seen.add((implicit, "after:" + run))
        elif implicit in told:
            implicit = None
    # The whole session was read: an answer linked in it before that it does
    # not hold now (its turns were counted otherwise then) goes. The state
    # stays what it became. A read that found nothing unlinks nothing.
    if not turns:
        return changed
    head = sid + ":"
    for p in pts.values():
        keep = [a for a in p["answers"]
                if not (str(a.get("key", "")).startswith((head, "after:" + head)))
                or (p["id"], a.get("key")) in seen]
        if len(keep) != len(p["answers"]):
            p["answers"] = keep
            changed = True
    return changed


def _since_scan(room_id: str, led: dict, room: dict, msgs) -> list:
    """The messages :func:`_scan_messages` has something to find in, of a chat
    left in its log (#497): not those it went through before with the same
    points. From the person's message (or the hub's) before the first new
    one, whose reply may be new, and from where a new point begins."""
    pts, n = _live(led), len(msgs)
    was = _SCANNED.get((room_id, "~upto"))
    if was is None or not 0 < was[0] <= n or (msgs[was[0] - 1:was[0]] or [{}])[0].get("id") != was[1]:
        return list(msgs)
    floor = min((p["createdAt"] for i, p in pts.items() if i not in was[2]), default=float("inf")) - SLACK_S
    agents = {p.get("identity", "") for p in _agents(room)}
    out = []
    for at, m in zip(range(n - 1, -1, -1), reversed(msgs)):
        out.append(m)
        try:
            ts = float(m.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if at < was[0] and ts < floor and m.get("from", "") not in agents:
            break
    return out[::-1]


def _scan_messages(led: dict, room: dict) -> bool:
    """The room's messages: a team's points and their answers, and in any
    room an answer an agent gave in a report or a message (``Re Pn:``)."""
    pts = _live(led)
    if not pts:
        return False
    floor = min(p["createdAt"] for p in pts.values()) - SLACK_S
    agents = {p.get("identity", "") for p in _agents(room)}
    team = not _solo(room)
    changed = False
    implicit, ukey, uts = None, "", 0.0
    human = _d.chatroom.HUMAN_IDENTITY
    # When the hub typed into each agent's terminal (a resume or restart
    # note, a handover, a reminder): not in the room's messages.
    typed: dict[str, list] = {}
    for part in _agents(room):
        ts_ = [part.get("resumedAt")] + [r.get("at") for r in part.get("rotations") or [] if isinstance(r, dict)]
        typed[part.get("identity", "")] = [float(t) for t in ts_ if isinstance(t, (int, float))]
    for m in room.get("messages") or []:
        try:
            ts = float(m.get("ts") or 0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts < floor:
            continue
        frm, mid, text = m.get("from", ""), m.get("id", ""), m.get("text") or ""
        if frm == human:
            implicit = None
            found = [i for i in point_ids(text) if i in pts and ts >= pts[i]["createdAt"] - SLACK_S]
            found += [i for i, p in pts.items() if p.get("adopted") and p.get("mid") == mid and i not in found]
            for i in found:
                changed |= _see_balloon(pts[i], mid)
            if team and len(found) == 1:
                implicit, ukey, uts = found[0], mid, ts
            continue
        if frm not in agents:
            implicit = None             # the hub, another task's report: not a reply
            continue
        if m.get("reportKind") == "progress":
            continue                    # what it is doing, not a reply
        marks = re_marks(text)
        told = [i for i in marks if i in pts and ts >= pts[i]["createdAt"] - SLACK_S]
        for i in told:
            changed |= _answer(pts[i], mid, mid, ts, "re", words=said(text, i), **marks[i])
        if not implicit:
            continue
        if implicit in told:
            implicit = None
            continue
        if m.get("kind") in ("report", "notice"):
            implicit = None
            continue
        to = (m.get("to") or "").strip().lower()
        hub = typed.get(frm, []) + [float(pts[implicit].get("reminded") or 0)]
        if any(uts < t <= ts for t in hub):
            implicit = None             # it may answer what the hub typed: only Re Pn:
            continue
        if frm == pts[implicit].get("owner") and to in ("user", "", "all", "everyone", "*"):
            changed |= _answer(pts[implicit], "after:" + ukey, mid, ts, "implicit", words=said(text, implicit, "plain"))
            implicit = None
    return changed


def _adopt(led: dict, room: dict, pre: list | None = None) -> bool:
    """A room seen for the first time: the person's last message, if nothing
    answered it, is taken in as an open point. Nothing older is."""
    human = _d.chatroom.HUMAN_IDENTITY
    agents = _agents(room)
    if not agents or not room.get("launched", True):
        return False
    owner = _owner_for(room, "")
    if _solo(room):
        sid = (agents[0].get("sessionId") or "").strip()
        turns = pre if pre is not None else (_d.read_session_turns(sid) if sid else None)
        ids = _d.page_turn_ids(sid, turns or [])
        last = next(((mid, t) for mid, t in reversed(ids)
                     if not (t.get("role") == "user" and (t.get("kind") or "human") != "human")), None)
        if not last or last[1].get("role") != "user":
            return False
        # The session's first input is what launched it (the task, or the
        # hub's first prompt), not something the person raised.
        if last[0] == next((m for m, x in ids if x.get("role") == "user"), None):
            return False
        mid, t = last
        text = strip_point_lines(_d.message_refs.strip_message_refs(t.get("text") or ""))
        if not text or text.startswith(("/", "[Request interrupted")) or is_bare_ack(text) \
                or text.startswith(_d.PO_MESSAGE_PREFIX):
            return False
        p = _new_point(led, text, owner, _d._turn_epoch(t.get("timestamp")) or time.time(), "", sid, mid=mid)
    else:
        msgs = [m for m in room.get("messages") or [] if m.get("kind") not in ("notice",)]
        first = msgs[0] if msgs else None
        msgs = [m for m in msgs if not _d.chatroom.is_progress(m)]      # not a reply
        if not msgs or msgs[-1].get("from") != human or msgs[-1] is first:
            return False        # the room's first message is its task
        m = msgs[-1]
        text = (m.get("text") or "").strip()
        if not text or is_bare_ack(text):
            return False
        p = _new_point(led, text, _owner_for(room, m.get("to", "")), float(m.get("ts") or time.time()),
                       "", "", mid=m.get("id", ""))
    p["adopted"] = True
    return True


def sync(room_id: str, force: bool = False, room: dict | None = None, *, shared: bool = False) -> dict:
    """Look for new answers in the room's conversations (only those that
    changed since last time), and return the ledger (``shared``: see
    :func:`load`)."""
    now = time.time()
    if not force and now - _SYNCED.get(room_id, 0) < SYNC_EVERY_S:
        return load(room_id, shared=shared)
    _SYNCED[room_id] = now
    if room is None:
        room = _d.chatroom.get_room(room_id)
    if room is None:
        return load(room_id, shared=shared)
    # Each transcript is classified for its room and seat: known from the
    # room in hand, not looked up across every room per session (#247).
    _d.note_session_owners(room)
    # The transcripts are read first, without the lock: a long one takes a
    # while, and every poll and send waits on the lock. Only a session that
    # changed since it was last read, and after the oldest point still
    # waiting on someone, is read. What was read is remembered here, not on
    # disk: after a restart it is read once more, and linking again changes
    # nothing.
    led = load(room_id, shared=True)     # read only, until the lock below
    adopt = not led["points"] and not exists(room_id) and room_id not in _ADOPT_SEEN
    reads: dict[str, tuple] = {}
    pre = None
    if _solo(room):
        live = [p["createdAt"] for p in led["points"] if p["state"] in LIVE]
        floor = (min(live) - SLACK_S) if live else None
        # The agents' sessions now are looked at; the ones rotated out of
        # (a PO has a hundred) as the hub's file table has them (#228).
        now_sids = {(a.get("sessionId") or "").strip() for a in _agents(room)}
        # A session rotated out of has ended: the file table's look will do
        # even for a forced sync. Only the seats' own sessions are looked at
        # now, and a session not found is not looked for again at once:
        # ~0.2 s of each send to a PO with a hundred sessions (#256).
        table = _d.transcript_stats()
        for sid in _session_ids(room, led):
            # One the tables do not have has no file: not looked for (#265).
            st = _session_stat(sid, immediate=force) if sid in now_sids else table.get(sid)
            if st is None or _SCANNED.get((room_id, sid)) == st:
                continue
            if floor is None or st[1] < floor:
                _SCANNED[(room_id, sid)] = st   # nothing it holds can answer a point still waiting
                continue
            reads[sid] = (st, _d.read_session_turns(sid) or [])
        if adopt:
            sid = (next(iter(_agents(room)), {}).get("sessionId") or "").strip()
            pre = _d.read_session_turns(sid) if sid else None
    warm = None
    if led.get("derived") != DERIVED and led["points"]:
        warm = warm_balloons(room_id, room, led)     # the one-off derivation's reading, outside the lock too
    with _LOCK:
        led = load(room_id)
        changed = False
        if not led["points"] and not exists(room_id):
            if room_id in _ADOPT_SEEN:
                return led
            _ADOPT_SEEN.add(room_id)
            try:
                changed = _adopt(led, room, pre)
            except OSError as e:        # its chat could not be read now (#497): the next read looks again
                _ADOPT_SEEN.discard(room_id)
                _log(f"{room_id}: the last message was not read: {e!r}")
            except Exception as e:
                _log(f"{room_id}: the last message was not read: {e!r}")
            if not changed:
                return led
        for sid, (st, turns) in reads.items():
            changed |= _scan_turns(led, sid, turns)
            if turns:                   # an empty read is read again next time
                _SCANNED[(room_id, sid)] = st
        msgs = room.get("messages") or []
        last = msgs[-1:]                # a slice: the only message may be taken back meanwhile
        mark = (len(msgs), last[0].get("id", "") if last else "", len(led["points"]))
        upto = None
        if _SCANNED.get((room_id, "~room")) != mark:
            in_log = isinstance(msgs, chat_log.LogMessages)
            changed |= _scan_messages(led, {**room, "messages": _since_scan(room_id, led, room, msgs)} if in_log else room)
            _SCANNED[(room_id, "~room")] = mark
            if in_log:
                upto = (mark[0], mark[1], frozenset(_live(led)))
        if led.get("derived") != DERIVED and led["points"]:
            # A ledger from before follow-ups: the links it holds the words
            # for, once (the backlog the CEO cleared by hand until now).
            before = _copy(led)
            try:
                derive_follow_ups(led, room_id, warm)
                led["derived"] = DERIVED
                changed = True
            except OSError as e:    # its chat could not be read now (#497): the next read derives them
                _log(f"{room_id}: follow-ups not derived yet: {e!r}")
                led = before        # all of them or none; nothing new is not saved again (#519)
            except Exception as e:  # noqa: BLE001 — the ledger stands as it is
                _log(f"{room_id}: follow-ups not derived: {e!r}")
                led["derived"] = DERIVED
                changed = True
        if changed:
            # A point planned on a task supersedes the older answers about it (#209).
            try:
                _supersede_by_plans(led, room_id, now, room)
            except Exception as e:  # noqa: BLE001 — they stay until the next change
                _log(f"{room_id}: superseded points not read: {e!r}")
            # Read again after a start, a chat gives what the ledger holds: not saved.
            # Each save has every page wait for a new task list, in every copy (#505).
            if not _path(room_id).exists() or led != load(room_id, shared=True):
                _save(room_id, led)
        if upto:                        # once it is saved: what a failed save lost is looked for again
            _SCANNED[(room_id, "~upto")] = upto
        return led


# ---------------------------------------------------------------------------
# What the person does
# ---------------------------------------------------------------------------

ACTIONS = ("ack", "drop", "reopen")


def act(room_id: str, pid: str, action: str, now: float | None = None,
        answer: str | None = None) -> dict | None:
    """Ack (delivered or open → acked: never a planned one, whose work is not
    live yet), Drop (open, planned or delivered → dropped), or Reopen (acked
    or dropped → open). Types nothing into anyone. Returns the point, or None
    when there is no such point or the move does not apply. ``answer`` (an
    ack only): the answer the person opened (:func:`current_answer_key`); a
    point whose current answer is another one (a newer answer came, from a
    message or a tool) is left as it is (#325)."""
    now = time.time() if now is None else now
    if action not in ACTIONS:
        return None
    with _LOCK:
        led = load(room_id)
        p = _find(led, _norm_id(pid or ""))
        if p is None:
            return None
        st = p["state"]
        if answer is not None and action == "ack" and current_answer_key(p) != answer:
            return None
        if action == "ack" and st in ("open", "delivered", "followed"):
            _set_state(p, "acked", now)
            p["ackedBy"] = "click"
        elif action == "drop" and st in LIVE:
            _set_state(p, "dropped", now)
        elif action == "reopen" and st == "acked" and p.get("ackedBy") in AUTO and last_answer(p):
            # Closed by itself (Needs you's Closed fold): its answer is new again.
            _set_state(p, "delivered", now)
            p["reopenedAt"] = now
            for k in ("ackedBy", "seenKey", "seenAt", "seenHow", "autoKey", "autoAt", "autoFrom", "supersededBy"):
                p.pop(k, None)
        elif action == "reopen" and st in ("acked", "dropped", "followed"):
            _set_state(p, "open", now)
            p["reopenedAt"] = now
        else:
            return None
        _save(room_id, led)
        return dict(p)


def turn_ended(room_id: str, identity: str, now: float | None = None) -> None:
    """An agent's turn ended (its Stop hook, #361 Q2): an "on it" answer it
    wrote before now is done, no longer "working on it", on every device and
    after a reload. Kept as the identity's last turn end; the chat compares it
    with the answer's time (``turnEnds`` in the view)."""
    if not room_id or not identity:
        return
    # A room the hub keeps: never a ledger for an id the hook names and no room has.
    if not _ROOM_ID.fullmatch(room_id) or _d.chatroom.get_room(room_id, copy_room=False) is None:
        return
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        ends = led.setdefault("turnEnds", {})
        if not isinstance(ends, dict):
            ends = led["turnEnds"] = {}
        if float(ends.get(identity) or 0) >= now:
            return
        ends[identity] = now
        _save(room_id, led)


def answer_ask(room_id: str, mid: str, n: int, answer: dict, now: float | None = None) -> dict | None:
    """One ask of a balloon answered (asks.py): recorded once, from any
    device. None when it is new; the answer recorded before when it was
    already answered."""
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        got = led["asks"].setdefault(mid, {})
        if str(n) in got:
            return got[str(n)]
        got[str(n)] = {**answer, "at": now}
        _save(room_id, led)
        return None


def close_ask(room_id: str, mid: str, n: int, question: str, now: float | None = None,
              *, notice_key: str = "", hub_why: str = "") -> dict | None:
    """Close an unanswered card once, retaining its state for every device.
    ``closedBy`` says who closed it: the ``person``, or the ``hub`` when
    ``hub_why`` is given, which ``closedWhy`` keeps: ``over`` (the problem the
    card was about is over) or ``replaced`` (a newer card of the hub's says
    the latest). An entry from before has neither: the person's."""
    who = {"closedBy": "hub", "closedWhy": hub_why} if hub_why else {"closedBy": "person"}
    return answer_ask(room_id, mid, n, {"closed": True, "question": question, **who,
                                        **({"noticeKey": notice_key} if notice_key else {})}, now)


def refresh_close_ask_time(room_id: str, mid: str, n: int, now: float | None = None,
                           *, notice_key: str = "") -> bool:
    """Start Undo when the close request finishes notifying the asker."""
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        got = (led["asks"].get(mid) or {}).get(str(n))
        if not isinstance(got, dict) or not got.get("closed") or (notice_key and got.get("noticeKey") != notice_key):
            return False
        got["at"] = now
        _save(room_id, led)
        return True


def unclose_ask(room_id: str, mid: str, n: int, now: float | None = None,
                *, force: bool = False, notice_key: str = "") -> bool:
    """Reopen a closed card during Undo, or roll back its failed notice. One
    the hub closed by itself stays closed: Undo takes back the person's close."""
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        got = (led["asks"].get(mid) or {}).get(str(n))
        if (not isinstance(got, dict) or not got.get("closed") or got.get("closedBy") == "hub"
                or (notice_key and got.get("noticeKey") != notice_key)
                or (not force and now - float(got.get("at") or 0) > 10)):
            return False
        del led["asks"][mid][str(n)]
        if not led["asks"][mid]:
            del led["asks"][mid]
        _save(room_id, led)
        return True


def close_asks(room_id: str, cards, batch: str, now: float | None = None) -> list[tuple[str, int]]:
    """Close many unanswered cards of one room at once (the Inbox's Close
    this and earlier, #310): the entry a single close writes, marked
    ``quiet`` (nobody was told) and with the ``batch`` that may reopen it.
    ``cards`` are ``(mid, n, question)``; one already answered or closed is
    left as it is. One save. Returns the ``(mid, n)`` closed."""
    now = time.time() if now is None else now
    out = []
    with _LOCK:
        led = load(room_id)
        for mid, n, question in cards:
            if str(n) in (led["asks"].get(mid) or {}):
                continue
            led["asks"].setdefault(mid, {})[str(n)] = {"closed": True, "question": question, "closedBy": "person",
                                                             "quiet": True, "batch": batch, "at": now}
            out.append((mid, n))
        if out:
            _save(room_id, led)
    return out


def reopen_asks(room_id: str, cards, batch: str, window: float, now: float | None = None) -> list[tuple[str, int]]:
    """Undo of :func:`close_asks`: each ``(mid, n)`` the ``batch`` closed at
    most ``window`` seconds ago is open again, its entry gone as before the
    close. Returns the ``(mid, n)`` reopened."""
    now = time.time() if now is None else now
    out = []
    with _LOCK:
        led = load(room_id)
        for mid, n in cards:
            got = led["asks"].get(mid) or {}
            e = got.get(str(n))
            if (not isinstance(e, dict) or not e.get("closed") or not batch or e.get("batch") != batch
                    or now - float(e.get("at") or 0) > window):
                continue
            del got[str(n)]
            if not got:
                led["asks"].pop(mid, None)
            out.append((mid, n))
        if out:
            _save(room_id, led)
    return out


def settle_asks(room_id: str, text: str, now: float | None = None) -> None:
    """The person wrote in the chat (not a quick answer): the asks of the
    messages before it wait for them no more. Their cards still answer.
    Only words of their own, as take() reads them: a command or hub input
    settles nothing."""
    body = (text or "").strip()
    if not room_id or not body or body.startswith("/") or _d.hub_input_kind(body)["kind"] != "human" \
            or body.startswith(_d.PO_MESSAGE_PREFIX):
        return
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        if float(led.get("asksSettledAt") or 0) < now:
            led["asksSettledAt"] = now
            _save(room_id, led)


def unanswer_ask(room_id: str, mid: str, n: int) -> None:
    """The answer could not be sent: the ask may be answered again."""
    with _LOCK:
        led = load(room_id)
        got = led["asks"].get(mid) or {}
        if got.pop(str(n), None) is not None:
            if not got:
                led["asks"].pop(mid, None)
            _save(room_id, led)


def unanswer_box(room_id: str, key: str) -> list[tuple[str, int]]:
    """P409: the message typed in the box as a card's answer (its send
    ``key``) was never delivered (discarded): the cards it answered may be
    answered again. Returns the ``(mid, n)`` opened again."""
    if not key:
        return []
    out = []
    with _LOCK:
        led = load(room_id)
        for mid, got in list(led["asks"].items()):
            for n, e in list((got or {}).items()):
                if isinstance(e, dict) and e.get("box") and e.get("key") == key and not e.get("undone"):
                    del got[n]
                    out.append((mid, int(n)))
            if not got:
                led["asks"].pop(mid, None)
        if out:
            _save(room_id, led)
    return out


def undo_ask(room_id: str, mid: str, n: int, now: float | None = None) -> bool:
    """The answer was read before its Undo (#198): it stays answered, marked
    taken back (the card says so). False when there is no answer, or it was
    taken back already."""
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        got = (led["asks"].get(mid) or {}).get(str(n))
        if not isinstance(got, dict) or got.get("undone"):
            return False
        got["undone"] = now
        _save(room_id, led)
        return True


def ask_point(room_id: str, key: str) -> str:
    """The point a quick answer's send made (its key ``ask:<mid>:<n>``), or ''."""
    led = load(room_id)
    made = [p for p in led["points"] if p.get("key") == key]
    return made[0]["id"] if made else ""


# ---------------------------------------------------------------------------
# Needs you (#209): an answer closes by itself once it was seen
# ---------------------------------------------------------------------------
#
# The CEO's P176 and #207: a list of every answer waiting for a thumbs up only
# grows (173 in the trading PO chat, the oldest 11 days old). So an answered
# point closes by itself, acknowledged with a reason (``ackedBy``):
#
# * ``seen``: its answer was on screen (the page in front, for a second) or
#   opened from a link, and the person then wrote again in the chat. The page
#   says what was seen (:func:`mark_seen`), kept on the point for the answer
#   it saw (``seenKey``), so it holds across devices and reloads; a newer
#   answer is unseen again. One never seen never closes this way.
# * ``superseded``: a later point of theirs names its task (or is planned on
#   it), seen or not.
# * ``migrated``: once per ledger, at the hub's start, an answer older than
#   three days and than their latest message (:func:`migrate`).
#
# The thumbs up still closes one at once. A send that is taken back
# (:func:`discard`) takes back what it closed.

def last_answer(p: dict) -> dict | None:
    """A point's current answer: its newest that is not a plan, with a
    balloon or not (an answer given by doing after one in the chat is the one
    to see; the page's curAnswer)."""
    got = [a for a in p.get("answers") or [] if a.get("kind") != "plan"]
    return got[-1] if got else None


def current_answer_key(p: dict) -> str:
    """A point's current answer, by its own identity (its message, else its
    key: an answer given by a tool has no message): the Inbox item's
    ``answer``. '' when it has none."""
    return _answer_key(last_answer(p))


def answer_balloon(p: dict) -> dict | None:
    """The newest of a point's answers with a balloon: where a link to its
    answer goes (the page's lastAnswer)."""
    for a in reversed(p.get("answers") or []):
        if a.get("kind") != "plan" and a.get("mid"):
            return a
    return None


def _answer_key(a: dict | None) -> str:
    return str((a or {}).get("mid") or (a or {}).get("key") or "")


def is_seen(p: dict) -> bool:
    """The person has seen the point's current answer."""
    k = _answer_key(last_answer(p))
    return bool(k) and p.get("seenKey") == k


def _auto_close(p: dict, reason: str, now: float, key: str = "", by: str = "") -> None:
    p["autoFrom"] = p.get("stateAt") or 0     # put back if the send is taken back
    _set_state(p, "acked", now)
    p["ackedBy"] = reason
    p["autoAt"] = p["stateAt"]
    if key:
        p["autoKey"] = key
    if by:
        p["supersededBy"] = by


def clear_decisions(room_id: str, now: float | None = None) -> float:
    """Clear all on Needs you's Decisions (#279): every question card put
    before now is closed (``decisionsClearedAt``, P396), answered or not:
    nothing is answered and no agent is told. A card put later waits as
    any other. Returns the mark before, for Undo."""
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        before = float(led.get("decisionsClearedAt") or 0)
        led["decisionsClearedAt"] = max(before, now)
        _save(room_id, led)
    _LAST_DECISIONS.pop(room_id, None)
    return before


def unclear_decisions(room_id: str, before) -> bool:
    """Undo of :func:`clear_decisions`: the mark goes back to ``before``, and
    only back. False when nothing changed."""
    try:
        before = max(0.0, float(before or 0))
    except (TypeError, ValueError):
        return False
    with _LOCK:
        led = load(room_id)
        if before >= float(led.get("decisionsClearedAt") or 0):
            return False
        if before:
            led["decisionsClearedAt"] = before
        else:
            led.pop("decisionsClearedAt", None)
        _save(room_id, led)
    _LAST_DECISIONS.pop(room_id, None)
    return True


def mark_seen(room_id: str, mids=(), ids=(), how: str = "screen", now: float | None = None) -> list[str]:
    """The person saw these answer balloons (``mids``), or these points'
    answers (``ids``: an answer given by doing has no balloon): each answered
    point whose current answer it is keeps that it was seen. Returns the
    points that changed."""
    now = time.time() if now is None else now
    mids = {str(m) for m in list(mids or [])[:200] if m}
    ids = {_norm_id(str(i)) for i in list(ids or [])[:200] if i}
    if not mids and not ids:
        return []
    how = how if how in ("screen", "link") else "screen"
    with _LOCK:
        led = load(room_id)
        out = []
        for p in led["points"]:
            if p["state"] != "delivered":
                continue
            a = last_answer(p)
            k = _answer_key(a)
            if not k or p.get("seenKey") == k:
                continue
            if (a.get("mid") and a["mid"] in mids) or p["id"] in ids:
                p["seenKey"], p["seenAt"], p["seenHow"] = k, now, how
                out.append(p["id"])
        if out:
            _save(room_id, led)
        return out


# "#241", "ED-241" in a point's own words (not in what it quotes).
_TASK_IN = re.compile(r"(?<![\w#/-])(?:#(\d{1,6})|([A-Z][A-Z0-9]{0,5})-(\d{1,6}))(?![\w-])")


def task_refs(text: str) -> list[str]:
    """The tasks a point's words name, as plans name them ("#241", "ED-241"):
    not in its quotes or code."""
    return list(_task_refs(text or ""))


@bounded.text_memo(32768, "points.taskRefs")    # #485: keyed by the text's hash, not the text
def _task_refs(text: str) -> tuple[str, ...]:
    # #484: a thread build asks it of every message of the chat, each time.
    out = []
    for m in _TASK_IN.finditer(_prose(strip_point_lines(text))):
        r = task_ref(m.group(0))
        if r and r not in out:
            out.append(r)
    return tuple(out)


def _point_task(p: dict) -> str:
    """The task an answered point is about: the one its plan named, else the
    only one its words name."""
    if p.get("task"):
        return p["task"]
    refs = task_refs(p.get("text") or "")
    return refs[0] if len(refs) == 1 else ""


def _supersede(led: dict, made: list[dict], room_id: str, now: float, key: str = "",
               lookup=None, among: list[dict] | None = None, point_task=_point_task) -> list[dict]:
    """Points just made (or just planned on a task) close each older answered
    point about the same task: the later point supersedes it. ``among``: the
    points that may be superseded (default all), ``point_task``: a memo of
    :func:`_point_task`, for a caller that asks for many plans at once."""
    if not made:
        return []
    cands = [p for p in (led["points"] if among is None else among)
             if p["state"] == "delivered" and p not in made and point_task(p)]
    if not cands:
        return []
    named: dict[str, dict] = {}
    for q in sorted(made, key=lambda q: (q["createdAt"], q["id"])):
        for r in ([q["task"]] if q.get("task") else []) + task_refs(q.get("text") or ""):
            named.setdefault(r, q)
    if not named:
        return []
    if lookup is None:
        lookup = task_lookup(room_id)

    def task_id(ref: str) -> str:
        try:
            info = lookup(ref)
        except Exception:       # noqa: BLE001 — not a task it can find
            info = None
        return (info or {}).get("roomId") or ""
    by_task: dict[str, dict] = {}
    for r, q in named.items():
        t = task_id(r)
        if t:
            by_task.setdefault(t, q)
    out = []
    for p in cands:
        q = by_task.get(task_id(point_task(p)))
        # Only an answer from before the later point (made, or planned on the
        # task) is superseded: one given after it is still to be seen.
        at = float((last_answer(p) or {}).get("at") or 0)
        if q is not None and (p["createdAt"], p["id"]) < (q["createdAt"], q["id"]) \
                and at < max(float(q["createdAt"]), _last_at(q, True)):
            _auto_close(p, "superseded", now, key, by=q["id"])
            out.append(p)
    return out


def _supersede_by_plans(led: dict, room_id: str, now: float, room: dict | None = None) -> bool:
    """A point planned on a task since (its plan names it) supersedes the
    older answered points about that task."""
    planned = [q for q in led["points"] if q.get("task") and q["state"] in LIVE + ("acked", "followed")]
    if not planned or not any(p["state"] == "delivered" and _point_task(p) for p in led["points"]):
        return False
    tasks = {q["task"] for q in planned}
    if not any(p["state"] == "delivered" and _point_task(p) in tasks for p in led["points"]):
        return False
    lookup = task_lookup(room_id, room)
    # Each plan looks at the same answered points: their tasks are read once,
    # not once per plan (a PO's ledger has hundreds of plans, #256).
    memo: dict[str, str] = {}

    def point_task(p: dict) -> str:
        if p["id"] not in memo:
            memo[p["id"]] = _point_task(p)
        return memo[p["id"]]
    among = [p for p in led["points"] if p["state"] == "delivered" and point_task(p)]
    done = []
    for q in planned:
        done += _supersede(led, [q], room_id, now, lookup=lookup, among=among, point_task=point_task)
    return bool(done)


def _undo_auto(led: dict, key: str) -> bool:
    """What a send closed by itself (seen, superseded) is as it was, unless
    it moved since."""
    changed = False
    for p in led["points"]:
        if key and p.get("autoKey") == key and p["state"] == "acked" and p.get("ackedBy") in ("seen", "superseded") \
                and p.get("stateAt") == p.get("autoAt"):
            p["state"] = "delivered"
            if p.get("autoFrom"):
                p["stateAt"] = p["autoFrom"]
            for k in ("ackedBy", "autoKey", "autoAt", "autoFrom", "supersededBy"):
                p.pop(k, None)
            changed = True
    return changed


def migrate(room_id: str, now: float | None = None) -> int:
    """Once per ledger: an answer older than :data:`MIGRATE_AFTER_S` and than
    the person's latest message closes (``migrated``). Nothing is deleted:
    Needs you's Closed fold lists them, each can be reopened. How many closed."""
    now = time.time() if now is None else now
    with _LOCK:
        led = load(room_id)
        if int(led.get("migrated") or 0) >= MIGRATED:
            return 0
        last = max([float(led.get("lastPersonAt") or 0)] + [float(p.get("createdAt") or 0) for p in led["points"]])
        # The hub's read mark (#188) says up to where they read the chat: an
        # answer at or above it was on their screen before seen marks
        # existed, so it counts as seen (``read``) and closes when they next
        # write, instead of every recent answer reading as new at once.
        try:
            read = _d.attention.seen_at(_d.chatroom.get_room(room_id))
        except Exception:       # noqa: BLE001 — no read mark: nothing seeded
            read = 0.0
        n = 0
        for p in led["points"]:
            if p["state"] != "delivered":
                continue
            a = last_answer(p)
            at = float((a or {}).get("at") or p.get("stateAt") or 0)
            if at and at < now - MIGRATE_AFTER_S and at < last:
                _auto_close(p, "migrated", now)
                n += 1
            elif at and at <= read and not is_seen(p) and _answer_key(a):
                p["seenKey"], p["seenAt"], p["seenHow"] = _answer_key(a), now, "read"
        led["migrated"] = MIGRATED
        _save(room_id, led)
        return n


def migrate_all() -> None:
    """:func:`migrate` every ledger on disk (once, at the hub's start)."""
    for f in sorted(_dir().glob("room-*.json")):
        try:
            n = migrate(f.stem)
            if n:
                print(f"[points] {f.stem}: {n} answered point(s) older than 3 days closed (migrated)", flush=True)
        except Exception as e:      # noqa: BLE001 — one room never stops the others
            print(f"[points] {f.stem}: not migrated: {e!r}", flush=True)


# An answer that asks the person to do something: "try it", "please check",
# "reload and open …", "ready for your check".
_TRY_START = re.compile(r"(?:^|[.!?;:]\s+|\n\s*(?:[-*+]\s+|\d+[.)]\s+)?)(?:\*\*)?(?:now\s+)?"
                        r"(?:try|reload|refresh|re-?open|open|restart|click|tap)\b(?!\s*(?:ing|ed)\b)", re.I)
_TRY_ASK = re.compile(r"\b(?:please|you\s+can(?:\s+now)?|you\s+could|could\s+you|can\s+you)\s+"
                      r"(?:try|check|test|look\s+at|have\s+a\s+look|take\s+a\s+look|verify|confirm|open|reload|refresh)\b"
                      r"|\b(?:for\s+you\s+to\s+(?:try|check|test)|ready\s+for\s+your\s+(?:check|test|try)|give\s+it\s+a\s+try|to\s+try\s+it)\b",
                      re.I)


@functools.lru_cache(maxsize=4096)
def asks_action(text: str) -> bool:
    """An answer's words ask the person to try or check something. Kept per
    text: every poll asks it of every answered point (#256)."""
    t = _prose(text or "")
    return bool(_TRY_START.search(t) or _TRY_ASK.search(t))


def needs_you(p: dict, seen_counts: bool = True) -> str:
    """Where an answered point stands in Needs you: "try" (its answer asks
    them to try something), "new" (an answer not seen yet), or "". The
    Inbox asks with ``seen_counts=False``: an answer it lists stays there,
    seen or not, until the person is done with it (P395)."""
    if p.get("state") != "delivered":
        return ""
    a = last_answer(p)
    if a and asks_action(a.get("said") or a.get("summary") or ""):
        return "try"
    return "" if seen_counts and is_seen(p) else "new"


# ---------------------------------------------------------------------------
# What an agent does (ensemble_points)
# ---------------------------------------------------------------------------

def answer_by_tool(room_id: str, pid: str, summary: str, identity: str,
                   plan: bool = False, task: str = "") -> dict | None:
    """An answer given by doing: "P12: it is live" (delivered), or with
    ``plan`` a plan: "P12: started as #104" (planned, linked to ``task``)."""
    now = time.time()
    with _LOCK:
        led = load(room_id)
        p = _find(led, _norm_id(pid or ""))
        if p is None or p["state"] == "split":
            return None
        # Its own key, also for two calls in one clock tick (a plan, then "it is
        # live"): a key seen before is the same answer again.
        # (counted among its tool answers, which a session read again never drops).
        n = sum(1 for a in p["answers"] if a.get("how") == "tool")
        _answer(p, f"tool:{int(now * 1000)}:{n}", "", now, "tool", summary=f"{identity}: {summary}".strip(),
                plan=plan, task=task_ref(task) if plan else "")
        _save(room_id, led)
        return dict(p)


def split(room_id: str, pid: str, parts: list[str]) -> list[dict] | None:
    """A message that holds several points becomes P12a, P12b …; P12 is then
    carried by them. Only an open point without sub-points is split."""
    parts = [" ".join(str(t).split())[:TEXT_MAX] for t in parts or [] if str(t).strip()]
    if len(parts) < 2 or len(parts) > 26:
        return None
    now = time.time()
    with _LOCK:
        led = load(room_id)
        p = _find(led, _norm_id(pid or ""))
        if p is None or p["state"] != "open" or p.get("parent") or not re.fullmatch(r"P\d+", p["id"]):
            return None
        kids = [_new_point(led, t, p["owner"], now, "", p.get("sessionId", ""), n=p["n"],
                           sub=chr(ord("a") + k), parent=p["id"], mid=p.get("mid", ""))
                for k, t in enumerate(parts)]
        _set_state(p, "split", now)
        _save(room_id, led)
        return [dict(k) for k in kids]


# ---------------------------------------------------------------------------
# What is shown
# ---------------------------------------------------------------------------

def _counts(led: dict) -> dict:
    return {st: sum(1 for p in led["points"] if p["state"] == st) for st in LIVE}


def counts(room_id: str) -> dict | None:
    """``{open, planned, delivered}`` for a task card or the PO pill, from the
    ledger as it stands (no looking for answers: the chat and the reminder do
    that). None when the room has no ledger or nothing in it waits."""
    if not _ROOM_ID.fullmatch(room_id or ""):
        return None
    with _LOCK:
        p = _path(room_id)
        try:
            mt = p.stat().st_mtime_ns
        except OSError:
            if not p.with_suffix(".json.prev").exists():
                return None
            led = load(room_id)
        else:
            hit = _CACHE.get(room_id)
            # Counting only reads the ledger. The cached copy is safe under
            # this lock, and avoids cloning it on every task-list poll.
            led = hit[1] if hit and hit[0] == mt else load(room_id)
        parts = _parts(room_id, led)
        c = dict(parts["counts"])
        # Needs you (#209): what the counter shows. Decisions as the chat's last
        # view worked them out (reading cards here would cost a listing seconds).
        dec = _LAST_DECISIONS.get(room_id) or []
        c.update(decisions=len(dec), **_to_check(parts, dec))
        return c if any(c.values()) else None


def _to_check(parts: dict, decisions: list) -> dict:
    """``{totry, news}``: the answers to check as the Inbox counts them
    (#394): every answer not yet Done, seen or not, one per answer message;
    one whose message is an open card (or that answers a card's point) is
    that card's row, counted with the decisions, not again here."""
    mids = {d.get("mid") for d in decisions if d.get("mid")}
    pids = {pid for d in decisions for pid in d.get("points") or []}
    rest = [c for c in parts["checks"] if c["mid"] not in mids and not pids.intersection(c["points"])]
    tries = sum(1 for c in rest if c["try"])
    return {"totry": tries, "news": len(rest) - tries}


def _project_of(room_id: str, room: dict | None, projects: list[dict]) -> str:
    """The project a room's points name tasks in: the one it is the PO of,
    else its own."""
    for pr in projects:
        if (pr.get("poRoomId") or "") == room_id:
            return pr.get("id", "")
    return ((room or {}).get("projectId") or "").strip()


def task_lookup(room_id: str, room: dict | None = None):
    """A function from a task reference ("#104", "ED-104") to what a planned
    point shows of it, ``{ref, roomId, title, workflow, done, doneAt}``, or
    None when there is no such task. The hub's task index is read once."""
    try:
        projects = _d.load_projects()
        index = _d._task_index()
        keys = _d.project_keys(projects)
        if room is None:
            room = _d.chatroom.get_room(room_id, copy_room=False)     # read only
        pid = _project_of(room_id, room, projects)
    except Exception as e:      # noqa: BLE001 — the points show without their tasks
        _log(f"{room_id}: tasks not read: {e!r}")
        return lambda ref: None
    # Kept while the task index is the same list (no room changed) and the
    # project and its keys are as they were: a PO chat polls every two seconds.
    key = (pid, tuple(sorted(keys.items())))
    with _LOCK:
        hit = _LOOKUPS.get(room_id)
        if hit is not None and hit[0] is index and hit[1] == key:
            memo = hit[2]
        else:
            memo = {}
            _LOOKUPS[room_id] = (index, key, memo)
    by_id: dict = {}

    def get(ref: str) -> dict | None:
        if ref in memo:
            info = memo[ref]
            return dict(info) if info is not None else None
        if not by_id:
            by_id.update((r.get("id"), r) for r in index)
        rid, _why = _d.task_numbers.find_task(index, ref, pid, keys, any_project=not pid)
        r = by_id.get(rid) if rid else None
        info = None
        if r is not None:
            wf = _d.normalize_workflow(r.get("workflow")) or ""
            info = {"ref": ref, "roomId": rid, "title": r.get("title") or "", "workflow": wf,
                    "specPoints": list(r.get("specPoints") or []),
                    "workflowName": _d.WORKFLOW_LABELS.get(wf, ""), "done": wf == "done"}
            if wf == "done":
                try:
                    info["doneAt"] = float(r.get("workflowAt") or 0) or None
                except (TypeError, ValueError):
                    info["doneAt"] = None
        memo[ref] = info
        return dict(info) if info is not None else None

    def born() -> list[tuple[float, str]]:
        """The tasks this chat's PO created or started (#411), ``[(when,
        "#N")]``: the hub keeps on each the PO chat it was made from
        (``poFrom``). Read from the same index, once while it is the same."""
        if _BORN not in memo:
            out = []
            for r in index:
                src = r.get("poFrom")
                ref = task_ref(f"#{r.get('no')}") if r.get("no") else ""
                if isinstance(src, dict) and src.get("room") == room_id and ref:
                    try:
                        at = float(src.get("at") or 0)
                    except (TypeError, ValueError):
                        at = 0.0
                    if at > 0:
                        out.append((at, ref))
            memo[_BORN] = out
        return list(memo[_BORN])
    get.born = born
    return get


_BORN = "\0born"                  # task_lookup's memo key for born()
_LOOKUPS: dict[str, tuple] = bounded.BoundedDict(20_000, name="points.lookups")   # room id -> (task index, (project, keys), {ref: task info})


def _item(p: dict, task=None) -> dict:
    out = {k: p.get(k) for k in ("id", "state", "owner", "createdAt", "stateAt", "mid", "followUps",
                                 "parent", "comment", "followedBy", "replyTo") if p.get(k) not in (None, "", [])}
    if "followUps" in out:          # the ledger's own list (view reads the cached ledger)
        out["followUps"] = json.loads(json.dumps(out["followUps"]))
    out["text"] = strip_point_lines(p.get("text") or "")[:400]
    if p.get("replyTo"):
        # The passage of the answer a follow-up quotes, as written, so a link
        # to that answer can land on those words when it has no "Re Pn:" paragraph.
        rq = raw_quotes(p.get("text") or "")
        if rq:
            out["quote"] = rq[0][:200]
    if p.get("follows"):
        out["follows"] = [{"text": (f.get("text") or "")[:400], "at": f.get("at")} for f in p["follows"]]
    # A page shows the words of an answered point's newest answer and of an
    # in-progress one's plan, cut to 200 characters (ptSaid): the others go
    # without theirs (#228: a PO's 200 points were 270 KB of a chat's first read).
    cur = next((a for a in reversed(p["answers"]) if a.get("kind") != "plan"), None) \
        if p["state"] == "delivered" else None
    out["answers"] = [{k: (a[k][:WORDS_MAX] if k in ("said", "summary") else a[k])
                       for k in ("mid", "at", "how", "summary", "kind", "task", "said")
                       if a.get(k) and (k not in ("said", "summary") or a is cur
                                        or (a.get("kind") == "plan" and p["state"] == "planned"))}
                      for a in p["answers"]]
    if p["state"] == "delivered":
        # Needs you (#209): "try" (the answer asks them to try something),
        # "new" (not seen yet), "" (seen: it closes when they write again).
        out["needs"] = needs_you(p)
        if is_seen(p):
            out["seen"] = True
    elif p["state"] == "acked" and p.get("ackedBy"):
        out["reason"] = p["ackedBy"]
        if p.get("supersededBy"):
            out["supersededBy"] = p["supersededBy"]
    if p.get("task"):
        info = task(p["task"]) if task and p["state"] in LIVE else None
        out["task"] = {k: v for k, v in (info or {"ref": p["task"]}).items() if v not in (None, "")}
        if info and info.get("done") and not info.get("doneAt") and p.get("doneSeenAt"):
            out["task"]["doneAt"] = p["doneSeenAt"]
    return out


def view(room_id: str, room: dict | None = None, quick: bool = False) -> dict:
    """What the chat page shows: the points (newest first, capped), how many
    wait for an answer, are in progress and wait for an acknowledgement, and
    the decisions approved. A planned point carries its task and where it is.
    ``quick``: a chat's first read (#247): the ledger as kept, not looked
    through for new answers (the next read does), and no Needs you lists."""
    # Read, never changed here: the cached ledger, not a copy of it.
    try:
        led = load(room_id, shared=True) if quick else sync(room_id, room=room, shared=True)
    except Exception as e:
        _log(f"{room_id}: answers not read: {e!r}")
        led = load(room_id, shared=True)
    parts = _parts(room_id, led)
    pts = parts["shown"]
    task = task_lookup(room_id, room) if any(_uses_task(p) for p in pts) else None
    items = parts["items"]
    return {"items": [_item(p, task) if _uses_task(p) else dict(items[i]) for i, p in enumerate(pts)],
            **parts["counts"],
            "approvals": sorted(led.get("approvals") or {}),
            "dones": sorted(led.get("dones") or {}),
            "asks": json.loads(json.dumps(led.get("asks") or {})),
            "asksSettledAt": float(led.get("asksSettledAt") or 0),
            "turnEnds": {k: float(v) for k, v in (led.get("turnEnds") or {}).items() if isinstance(v, (int, float))},
            "needs": {} if quick else _needs_view(room_id, room, led)}


def _uses_task(p: dict) -> bool:
    """The point's item shows its task as it is now (not the ledger alone)."""
    return bool(p.get("task")) and p["state"] in LIVE


_PARTS: dict[str, tuple] = bounded.BoundedDict(20_000, name="points.parts")   # room id -> (ledger, parts): what view and counts work out of it


def _parts(room_id: str, led: dict) -> dict:
    """What the chat's view and the counts work out of the whole ledger, once
    per ledger as kept (#256): a poll of a PO chat went through all its
    points, most of them closed long ago, every two seconds. A ledger kept in
    the cache is replaced on each save and never changed in place."""
    hit = _PARTS.get(room_id)
    if hit is not None and hit[0] is led:
        return hit[1]
    order = lambda p: (p["createdAt"], p["id"])     # noqa: E731
    pts = sorted(led["points"], key=order, reverse=True)
    # Every point still waiting on someone, however old, with the points it
    # follows up (its thread); of the closed ones the newest, up to the cap.
    by_id = {p["id"]: p for p in pts}
    keep = {p["id"] for p in pts if p["state"] in LIVE}
    for pid in list(keep):
        cur = by_id.get(pid)
        while cur and cur.get("replyTo") and cur["replyTo"] not in keep:
            keep.add(cur["replyTo"])
            cur = by_id.get(cur["replyTo"])
    live = [p for p in pts if p["id"] in keep]
    shut = [p for p in pts if p["id"] not in keep][:max(0, VIEW_MAX - len(live))]
    shown = sorted(live + shut, key=order, reverse=True)
    # The answers to check, as the Inbox lists them (#394, P395): seen or not,
    # until Done; one answer to several points is one answer (its message).
    checks: dict[str, dict] = {}
    for p in led["points"]:
        k = needs_you(p, seen_counts=False)
        if not k:
            continue
        a = last_answer(p) or {}
        amid = a.get("mid") or (answer_balloon(p) or {}).get("mid") or ""
        c = checks.setdefault(amid or "pt:" + p["id"], {"mid": amid, "points": [], "try": False})
        c["points"].append(p["id"])
        c["try"] = c["try"] or k == "try"
    closed = sorted((p for p in led["points"] if p["state"] == "acked" and p.get("ackedBy") in AUTO),
                    key=lambda p: (p.get("stateAt") or 0, p["createdAt"], p["id"]), reverse=True)
    parts = {"shown": shown, "items": [None if _uses_task(p) else _item(p) for p in shown],
             "counts": _counts(led), "checks": list(checks.values()),
             "closed": [_closed_item(p) for p in closed[:CLOSED_MAX]], "closedCount": len(closed)}
    with _LOCK:
        cached = _CACHE.get(room_id)
        if cached is not None and cached[1] is led:
            _PARTS[room_id] = (led, parts)
    return parts


def _closed_item(p: dict) -> dict:
    a = answer_balloon(p)
    return {"id": p["id"], "reason": p.get("ackedBy", ""), "at": p.get("stateAt") or 0,
            "createdAt": p.get("createdAt") or 0, "text": _first_words(strip_point_lines(p.get("text") or ""), 100),
            **({"mid": p["mid"]} if p.get("mid") else {}),
            **({"answer": a["mid"]} if a and a.get("mid") else {}),
            **({"supersededBy": p["supersededBy"]} if p.get("supersededBy") else {})}


def _needs_view(room_id: str, room: dict | None, led: dict) -> dict:
    """What Needs you lists besides the answered points (#209): the question
    cards still waiting on the person (asks.open_cards), how many answers
    are new or ask them to try something, and the points that closed by
    themselves (newest first, up to :data:`CLOSED_MAX`), for its Closed fold."""
    pending = False
    try:
        if room is None:
            room = _d.chatroom.get_room(room_id)
        if room and not _d.asks.cards_ready(room):
            # The first read of a chat's cards can take seconds (every
            # rotated session): read in the background, show the last list,
            # which may be out of date until the read ends (pending).
            _d.asks.warm_cards(room)
            decisions = list(_LAST_DECISIONS.get(room_id) or [])
            pending = True
        else:
            decisions = _d.asks.decisions(room, led) if room else []
            keep_decisions(room_id, decisions)
    except Exception as e:      # noqa: BLE001 — the answers still show
        _log(f"{room_id}: open cards not read: {e!r}")
        decisions = []
    parts = _parts(room_id, led)
    return {"decisions": decisions,
            **({"pending": True} if pending else {}),
            **_to_check(parts, decisions),
            "closed": [dict(c) for c in parts["closed"]], "closedCount": parts["closedCount"]}


_LAST_DECISIONS: dict[str, list] = bounded.BoundedDict(20_000, name="points.lastDecisions")   # room id → the last Decisions worked out


def keep_decisions(room_id: str, decisions: list) -> None:
    """The Decisions just worked out: shown while the cards are read again,
    and counted on the task list. Another list than the last is a change that
    no save told of: the answer that closed a card was counted before this."""
    with _LOCK:
        same = _LAST_DECISIONS.get(room_id) == decisions
        _LAST_DECISIONS[room_id] = decisions
    if not same:
        for kind in ("points", "tasks", "inbox"):
            changes.note(kind, room_id)


def open_points(room_id: str, identity: str = "", skip=()) -> list[dict]:
    """The open points, oldest first; ``identity`` keeps that agent's."""
    if not exists(room_id):
        return []
    led = load(room_id)
    return sorted((p for p in led["points"] if p["state"] == "open" and p["id"] not in skip
                   and (not identity or p.get("owner") in ("", identity))),
                  key=lambda p: p["createdAt"])


def planned_points(room_id: str, identity: str = "") -> list[dict]:
    """The planned points, oldest first; ``identity`` keeps that agent's."""
    if not exists(room_id):
        return []
    led = load(room_id)
    return sorted((p for p in led["points"] if p["state"] == "planned"
                   and (not identity or p.get("owner") in ("", identity))),
                  key=lambda p: p["createdAt"])


def follow_ups(p: dict) -> list[str]:
    """The person's follow-ups of a point that no answer came after: what is
    still to be answered, oldest first."""
    last = max([a.get("at") or 0 for a in p.get("answers") or []] + [0])
    return [" ".join(strip_point_lines(f.get("text") or "").split())
            for f in p.get("follows") or [] if (f.get("at") or 0) > last]


def follow_up(p: dict) -> str:
    """The follow-ups still to be answered, on one line."""
    return " / ".join(follow_ups(p))


def asked(p: dict) -> str:
    """What a point asks, on one line: its words, and its open follow-up."""
    words = " ".join(strip_point_lines(p.get("text") or "").split())
    f = follow_up(p)
    return f"{words} | follow-up: {f}" if f else words


def _when(ts: float, now: float) -> str:
    t = datetime.fromtimestamp(ts)
    return t.strftime("%H:%M" if t.date() == datetime.fromtimestamp(now).date() else "%m-%d %H:%M")


def note_line(room_id: str, identity: str = "", now: float | None = None, skip=()) -> str:
    """One line naming the open points, for the note typed after a restart or
    a resume: ``[points] Open points from sam: P12 "…" (since 14:05); …``.
    Empty when there are none."""
    now = time.time() if now is None else now
    pts = open_points(room_id, identity, skip)
    if not pts:
        return ""
    head = (f"{PREFIX}Open points from {_d.operator_name()}, kept by the hub: answer each with "
            f"\"Re Pn:\" at the start of a paragraph, or say why not. ")
    bits, used = [], len(head)
    for i, p in enumerate(pts):
        f = follow_up(p)
        b = (f"{p['id']} \"{_first_words(p['text'])}\""
             + (f" follow-up \"{_first_words(f)}\"" if f else "")
             + f" (since {_when(p.get('openedAt') or p['createdAt'], now)})")
        if used + len(b) + 2 > _WAKE_MAX - 60 and bits:
            bits.append(f"and {len(pts) - i} more (ensemble_points lists them)")
            break
        bits.append(b)
        used += len(b) + 2
    return head + "; ".join(bits) + "."


def prompt_block(room_id: str, identity: str = "", now: float | None = None) -> str:
    """The open points verbatim, for a fresh session's first prompt, and a
    line naming the planned ones it has still to deliver. Empty when there
    are none."""
    now = time.time() if now is None else now
    pts = open_points(room_id, identity)
    plans = planned_points(room_id, identity)
    if not pts and not plans:
        return ""
    op = _d.operator_name()
    plan_line = ""
    if plans:
        bits = "; ".join(f"{p['id']}" + (f" ({p['task']})" if p.get("task") else "")
                         + f" \"{_first_words(p['text'], 48)}\"" for p in plans[:12])
        more = f" and {len(plans) - 12} more" if len(plans) > 12 else ""
        plan_line = (f"In progress, planned and not yet said live: {bits}{more}. When the work "
                     f"is live, answer each with \"Re Pn:\"; never ask {op} to acknowledge a plan.")
    if not pts:
        return plan_line
    lines = [f"Open points from {op} (the CEO). The hub keeps this list, not your handover: "
             f"answer each with \"Re Pn:\" at the start of a paragraph of your reply (one reply "
             f"may answer several), or say why not the same way; an answer given by doing "
             f"something gets ensemble_points action=answer. Never leave one open silently."]
    used = len(lines[0]) + len(plan_line)
    for i, p in enumerate(pts):
        words = " ".join(strip_point_lines(p["text"]).split())
        if len(words) > 400:
            words = words[:399] + "…"
        fs = [f[:299] + "…" if len(f) > 300 else f for f in follow_ups(p)]
        if fs:
            words += " | follow-up: " + " / ".join(fs)
        ln = f"- {p['id']} (since {_when(p.get('openedAt') or p['createdAt'], now)}): {words}"
        if used + len(ln) > _PROMPT_MAX and i:
            lines.append(f"- … and {len(pts) - i} more: ensemble_points lists them all.")
            break
        lines.append(ln)
        used += len(ln)
    return "\n".join(lines + ([plan_line] if plan_line else []))


# ---------------------------------------------------------------------------
# The reminder: once per point
# ---------------------------------------------------------------------------

def remind_after_s() -> float:
    try:
        v = int(_d.load_settings().get("pointsRemindMin", DEFAULT_REMIND_MIN))
    except (TypeError, ValueError):
        v = DEFAULT_REMIND_MIN
    return max(0, v) * 60.0


def deliver_after_s() -> float:
    """How long a planned point's task is Done before its agent is reminded
    to say it is live; 0: never."""
    try:
        v = int(_d.load_settings().get("pointsDeliverRemindMin", DEFAULT_DELIVER_REMIND_MIN))
    except (TypeError, ValueError):
        v = DEFAULT_DELIVER_REMIND_MIN
    return max(0, v) * 60.0


def reminder_line(items: list[dict], now: float) -> tuple[str, list[dict]]:
    """(the typed line, the points it names): as many as fit, oldest first.
    An item with ``_done`` ((task, Done since)) is a planned point whose task
    is Done and that nobody said is live; the others are open."""
    def line(told):
        opn = [p for p in told if not p.get("_done")]
        done = [p for p in told if p.get("_done")]
        out = []
        if opn:
            bits = "; ".join(f"{p['id']} \"{_first_words(follow_up(p) or p['text'], 48)}\" "
                             f"(since {_when(p.get('openedAt') or p['createdAt'], now)})" for p in opn)
            out.append(f"still open: {bits}. Answer each with \"Re Pn:\" at the start of a "
                       f"paragraph, or say why not.")
        if done:
            bits = "; ".join(f"{p['id']} \"{_first_words(p['text'], 48)}\" "
                             f"({p['_done'][0]} Done since {_when(p['_done'][1], now)})" for p in done)
            out.append(f"planned, its task Done, not yet said live: {bits}. When it is live, "
                       f"answer with \"Re Pn:\"; if it waits for a restart or more work, say so.")
        return PREFIX + " ".join(out)
    told = items[:1]
    for p in items[1:]:
        if len(line(told + [p])) > _WAKE_MAX:
            break
        told.append(p)
    return line(told)[:_WAKE_MAX], told


def _deliver(room_id: str, owner: str, items: list[dict], now: float) -> list[dict]:
    """Type the reminder into an idle, live agent; never start one. Returns
    the points it named ([] when it was not typed)."""
    rot, cr = _d.rotation, _d.chatroom
    with rot.GATE:
        room = cr.get_room(room_id)
        if not room or room.get("status") == "paused":
            return []                   # paused: nothing is typed into it
        part = cr.participant(room, owner) if owner else None
        if not part or rot.is_rotating(room_id, owner) or rot.awaiting_handover(room_id, owner):
            return []
        sess = rot._pty(part)
        if sess is None:
            return []
        tpath, reader = rot._transcript_of(part)
        if not rot._idle(part, reader(tpath)) or rot._submitted_lately(sess):
            return []
        wake, told = reminder_line(items, now)
    return told if _d._type_input(sess, wake) else []


def tick(now: float | None = None, only: set | None = None) -> list[str]:
    """Remind each idle agent, once, of its points open past the setting, and
    of its planned points whose task has been Done past the other one without
    being said live. Returns the ids reminded. ``only``: the rooms the
    scheduler helper named (scheduler.py)."""
    now = time.time() if now is None else now
    after, done_after = remind_after_s(), deliver_after_s()
    if after <= 0 and done_after <= 0:
        return []
    out = []
    try:
        files = sorted(_dir().glob("room-*.json"))
    except OSError:
        return []
    for f in files:
        rid = f.stem
        if rid in _GONE or (only is not None and rid not in only):
            continue
        try:
            out += _tick_room(rid, now, after, done_after)
        except Exception as e:      # noqa: BLE001 — the other rooms still get theirs
            _log(f"{rid}: reminder check failed: {e!r}")
    return out


def _told(rid: str, p: dict) -> tuple:
    if p.get("_done"):
        return (rid, p["id"], "done", float(p["_done"][1]))
    return (rid, p["id"], float(p.get("openedAt") or p["createdAt"]))


def _done_owed(rid: str, led: dict, now: float, after: float) -> list[dict]:
    """The planned points whose task has been Done ``after`` seconds and that
    were not reminded of it, each with ``_done``. When a task is first seen
    Done without the time it was moved, that moment is kept on the point."""
    plans = [p for p in led["points"] if p["state"] == "planned" and p.get("task")]
    if not plans or after <= 0:
        return []
    task = task_lookup(rid)
    out, seen = [], {}
    for p in plans:
        info = task(p["task"])
        if not info or not info.get("done"):
            continue
        at = info.get("doneAt") or p.get("doneSeenAt")
        if not at:
            seen[p["id"]] = now
            continue
        if p.get("doneReminded") and float(p["doneReminded"]) >= float(at):
            continue
        if now - float(at) >= after:
            out.append({**p, "_done": (info.get("ref") or p["task"], float(at))})
    if seen:
        with _LOCK:
            cur = load(rid)
            for p in cur["points"]:
                if p["id"] in seen and not p.get("doneSeenAt"):
                    p["doneSeenAt"] = seen[p["id"]]
            _save(rid, cur)
    return out


def _tick_room(rid: str, now: float, after: float, done_after: float = 0.0) -> list[str]:
    if _d.chatroom.get_room(rid, copy_room=False) is None:
        _GONE.add(rid)                  # a deleted room: its ledger is not read again
        return []
    led = load(rid, shared=True)
    if not any(p["state"] == "open" or (p["state"] == "planned" and p.get("task")) for p in led["points"]):
        return []
    try:
        led = sync(rid, force=True)
    except Exception as e:
        _log(f"{rid}: answers not read: {e!r}")
    owed: dict[str, list] = {}
    for p in sorted(led["points"], key=lambda p: p["createdAt"]):
        if after > 0 and p["state"] == "open" and not p.get("reminded") and _told(rid, p) not in _TOLD                 and now - float(p.get("openedAt") or p["createdAt"]) >= after:
            owed.setdefault(p.get("owner") or "", []).append(p)
    for p in _done_owed(rid, led, now, done_after):
        if _told(rid, p) not in _TOLD:
            owed.setdefault(p.get("owner") or "", []).append(p)
    out = []
    for owner, items in owed.items():
        if not owner:
            continue
        try:
            told = _deliver(rid, owner, items, now)
        except Exception as e:
            _log(f"{rid}/{owner}: reminder not typed: {e!r}")
            told = []
        if not told:
            continue
        # Typed: never again for that opening, even if the ledger cannot be
        # written now (each line costs the agent a whole-history wake).
        _TOLD.update(_told(rid, p) for p in told)
        out += [p["id"] for p in told]
        _log(f"{rid}/{owner}: reminded of {', '.join(p['id'] for p in told)}")
        try:
            with _LOCK:
                cur = load(rid)
                opn = {p["id"] for p in told if not p.get("_done")}
                done = {p["id"] for p in told if p.get("_done")}
                for p in cur["points"]:
                    if p["id"] in opn:
                        p["reminded"] = now
                    if p["id"] in done:
                        p["doneReminded"] = now
                _save(rid, cur)
        except Exception as e:
            _log(f"{rid}: reminder not recorded: {e!r}")
    return out


def maybe_tick() -> None:
    """From the progress check's loop: once per TICK_S, the first a minute
    after the hub started."""
    global _LAST_TICK
    now = time.time()
    if not _LAST_TICK:
        _LAST_TICK = now
        return
    if now - _LAST_TICK >= TICK_S:
        _LAST_TICK = now
        tick(now)

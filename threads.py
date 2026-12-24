"""Threads in a PO chat (#210, the CEO's P180: "they should work like threads
in Slack").

A PO chat is a channel: each subject shows once, as its first message (the
parent) with a line under it (how many replies, who wrote, when the last one
came, where it stands), and opens in a panel of its own with all its messages
and its own reply box. Nobody has to post in the right thread: the hub places
every balloon from facts it already has, and agents write as they always did
(``Re Pn``, ``#N``). Nothing is migrated: the threads are derived from the
transcripts and the points ledger on every change, kept in memory per room.

**The rules** (#367, the CEO's P346: "thread creation should be a user
choice"; one pass over the chat's balloons, oldest first):

* Only the person starts a thread: a message sent as a new thread (the box's
  New thread, :func:`note_send` with ``new``), a reply sent from a thread's
  box or a balloon's "Reply in thread" (``anchors``, ``sent``). Nothing else
  makes one: not points, not ``Re Pn``, not card answers, not task reports,
  not the PO. Every other message is in the main chat, in time order (an
  entry of its own: a thread of one balloon, the channel draws no thread row
  for it). The threads the hub made by itself before #367 are main chat
  again; those the person wrote into from their box stay (``chosen``).
* A person's message sent in a thread is in it, and so are the points it
  makes; an answer on a question card is in the card's thread when the PO's
  message that holds the card is in one. A message typed in the main box is
  in the main chat, whatever it says (``Re P180`` too).
* A PO message goes where the person's message it answers is: ``Re Pn`` (or
  the ledger's answer to Pn) where Pn was last written about, in a thread or
  the main chat, whatever woke the PO (#379). One answering points in
  different places is split by its ``Re Pn:`` paragraphs: each part is shown
  where its point is, none twice (the main chat gets only its own part). Any
  other PO message goes where the input before it is.
* A question card (a room message, ``ensemble_ask``) goes where its point is
  (the tool's ``points``, else its ``Re Pn``), else where the PO's balloon
  holding its link is, else where the input before it is (#379): a card asked
  while working on a thread's point is in that thread, never in the main
  chat too. The hub's "closed without an answer" line goes with its card.
* A task's report is in its thread's Work log, and so is a PO note on it
  that answers nothing (no ``Re``, no ledger answer, no question). Its thread
  (#411, the CEO's P441: "thread work stays in its thread"; first match
  wins): the thread of the person's point the task works on (planned on it,
  or naming it alone); else of the points its title names (``(P439)``), the
  first of them in a thread, and none when they are all in the main chat;
  else the same with the points its spec names; else the thread the PO's
  current input was in when it created or started the task (``poFrom`` on
  the task). Else Team activity, and so for a task a main-chat point is
  planned on or names, before any title (until a thread's point claims it).
  A report or hub line once put in a thread stays there (``placed``),
  whatever the task's title, spec or points say later.
* The hub's lines about tasks (quiet reports, idle and stall checks, due and
  board lines …: ``TASK_LINE_KINDS``) go to the thread of the tasks they name
  when that is one thread for all of them (a quiet line by its items' heads,
  "review 3 approved of #409 (codex)"; an item naming no task, or "and 3
  more", keeps it out), with the PO's note on them. Its other
  notes (digests, restarts, …), a line naming tasks of two places, and what
  the PO answers to them belong to no thread: the chat folds them as before
  (Team activity), and so does a PO handover line outside a thread. A PO
  question, "is live" or a line for the person after them is in the main
  chat.

* An outside sender's line (``POST /api/room/notify``, #357) that carries a
  thread (#412, the CEO's P442: a request from Discord is a thread of its
  own) opens that thread in the PO chat, named by its title (which says
  the sender), and a later line with the same thread key joins it. It is
  a thread as the person's are: the PO's reply to it, the tasks the PO
  creates or starts from it (``poFrom``) and their reports go there, and
  its lines ring it. It makes no point. Kept by key in the record
  (``outside``), with the balloons found for it, so a rebuild finds them
  though the provenance journal has dropped their rows.

The person's own reply in a thread can also be shown in the chat ("Also send
to chat").

**Unread.** A thread whose replies came after the person last opened it (or
after their own last message in it) is unread, its Work log entries (a task's
report, the PO's note on it) too (#411). What came before the room was
first threaded counts as read (``since``); in a chat threaded before #411,
what its rules took into a thread from Team activity is unread there until
the thread is opened after they first ran (``tasksSince``).

**Storage.** ``threads/<room>.json`` beside the rooms folder: when the room
was first threaded, when each thread was last opened, the anchors of replies
sent from a thread, and every reply sent from a thread's box (``sent``: its
key, its thread, whether it goes to the chat too, what it holds, and its
balloon once found; #237), the reports and hub lines put in a thread
(``placed``, #411), and the outside senders' threads by key (``outside``:
title, sender, when, their balloons; #412). The threads themselves are
never stored.

Bound to the dashboard module like ``points``: nothing reads ``_d`` at import.
"""
from __future__ import annotations

import bounded
import changes
import functools
import contextlib
import hashlib
import json
import math
import re
import threading
import progress
import time
from pathlib import Path

import points
import chat_store
import copies
import turn_steps

_d = None   # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


CHANNEL_MAX = 150               # channel entries a page is sent at first
CHANNEL_LIMIT = 5000            # … and at most, however far it scrolls back
TITLE_WORDS = 14                # a thread's title: its first words
NAME_MAX = 80                   # a name the person gives a thread (issue 51), at most
PREVIEW_MAX = 240               # what a reply line quotes of the last reply
ALSO_SLACK_S = 600              # a reply sent to the chat too: its balloon within this
SIDE_KEEP = 400                 # thread box sends kept whole (what they hold, to find their balloon)
NOTICES_KEEP = 2000             # the hub's card notices kept with their send key (#379 review 2)
PLACED_KEEP = 4000              # past it, the kept places of balloons gone from the transcript go (#411 review 3)
OUTSIDE_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")    # an outside thread's key (#412): the request's id
OUTSIDE_TITLE_MAX = 80          # an outside thread's title, at most
OUTSIDE_MIDS_KEEP = 4000        # past it, the kept balloons of outside threads gone from the transcript go
MADE_WINDOW_S = 3600            # #452: a thread made afterwards is picked from an hour before its message on
MADE_WIDEN_S = 3600             # … and each "Show an hour earlier" adds this
MADE_UNDO_S = 600               # … and Undo is offered this long after it was made
MADE_MAX = 300                  # … from a window of this many messages at most
YIELD_BUDGET_S = 1.0            # a build stands aside for the pages this long in any case (#266),
YIELD_SHARE = 1.0               # … then as long again as it has worked (ED-523),
YIELD_MAX_S = 20.0              # … and at most this in all: a build always ends
YIELD_STEP_S = 0.02             # … never for less than this at a time
YIELD_ANSWER_S = 20.0           # … for a page's request up to this old
GATE_FROM_S = 1.0               # a build in the background expected to take this long waits its turn (ED-523)
GATE_WAIT_S = 15.0              # … beside one that takes longer, one more goes each time this has passed
GATE_MOST_S = 60.0              # … and one no page shows goes after this long, whatever is shown; one each GATE_WAIT_S
SLOW_BUILD_S = 2.0              # a build taking longer says so in the log
# #484: a big PO chat (15,000 messages, 500 sessions) takes seconds to build,
# and while its PO works it changes every few seconds: built again at once on
# each change, its builds held the interpreter all the time and every page's
# poll waited on them (16-56 s). After a build of S seconds the next one waits
# S more, so builds hold it at most half the time; a small chat's are at once.
# A build's time is wall time (its yields to pages and waits for the
# interpreter count), so under load the gap grows by itself, up to the cap.
REBUILD_GAP = 1.0               # the wait after a build, in parts of how long it took
REBUILD_GAP_FROM_S = 0.25       # … for builds this long or longer
REBUILD_GAP_MAX_S = 15.0        # … and at most this
MISSING_S = 60.0                # #484: a session with no transcript is looked for again after this
LAST_WAIT_S = 5.0               # #484 review 1: how long "last" waits for a read begun after the ask
QUICK_FRESH_S = 10.0            # #484: a chat's first page, while it is first read, made again after this at most

# A PO message that says something is live: "Live: main 1a2b3c", "#240 is live".
_LIVE = re.compile(r"(?im)^[ \t>*_-]*live\b[ \t*_]*[:—–-]|\b(?:is|are|now|went|goes|be|been)[ \t]+live\b")
# An ask line (asks._ASK says it in full; this is the cheap test for "may hold one").
_ASK_HINT = re.compile(r"(?im)^[^\n]{0,12}\bask\b")
_HOUSEKEEPING = re.compile(
    r"(?im)^\s*(?:i(?:'ve| have) (?:read the handover|taken over as PO|brought PO-HANDOVER\.md up to date|"
    r"updated the handover)|i(?:'m| am) the new PO|the handover (?:file )?is up to date|"
    r"here's where things stand|\*\*where things stand)")
_INLINE_RE = re.compile(r"(?i)\bre\s+P\d+\b")
_CEO_REQUEST = re.compile(r"(?i)\bplease\b|\byour answer on\b")

_LOCK = copies.RLock("threads")
_BAL_MAX = 1500                 # sessions; a long-lived PO chat has a few hundred
_BAL_WEIGHT_MAX = 400_000       # balloons in all (#485)
_BAL: dict[str, tuple] = bounded.BoundedDict(  # session id -> (stat, its balloons, read at)
    _BAL_MAX, name="threads.balloons", max_weight=_BAL_WEIGHT_MAX, weigh=lambda v: len(v[1]) or 1)
_INDEX: dict[str, tuple] = bounded.BoundedDict(200, name="threads.index")       # PO chats; room id -> (signature, index)
_NOT_TYPED: dict[tuple[str, str], None] = {}    # #482: notices refused once (logged once), oldest first
_TYPING: set[tuple[str, str]] = set()       # #482 review 2: notices being typed now (one typist each)
copies.share("threads.not_typed", _LOCK, _NOT_TYPED)
copies.share("threads.typing", _LOCK, _TYPING, own=True)
_SAVED: dict[str, bool | float] = {}    # room id -> True: its index is an earlier hub's still; else when its first build here ended (ED-523)
_BUILDING: set = set()
_TURNS = threading.Condition()      # the long builds in the background take turns (ED-523):
_QUEUE: list = []                   # … those waiting, first come first
_GOING: list = [0, 0.0]             # … how many have a turn, and when the last one got it
_UNSHOWN: list = [0.0]              # … and when the last one no page shows did
_ASKED: dict[str, float] = {}       # room id in _BUILDING -> when a page first read it meanwhile, an older index shown (monotonic)
_TURN = threading.local()           # mine: this thread builds in its turn
_RUNS: dict[str, "_Run"] = {}       # room id -> the build going on now, whoever asked for it (ED-522)
_BUILT: dict[str, tuple[float, float]] = {}     # room id -> (its last build ended at, seconds it took) (#484)
_QUICK: dict[str, tuple] = bounded.BoundedDict(2000, name="threads.quick", max_age_s=120)       # fresh 10 s; room id -> (what it was made from, its quick channel, made at) (#484)
_NEWER: dict[str, tuple] = bounded.BoundedDict(200, name="threads.newer")     # room id -> (what it was made from, :func:`_newer`'s answer) (ED-523)
_HELD: set = set()          # rooms whose pages are told when the gap after a build is over (#490)
_KEPT_FROM: dict[str, float] = {}    # room id -> when the read of its kept index began (#484 review 1)


SEEN_AHEAD_S = 600.0     # a page's clock ahead of the hub's, at most


def _num(v) -> float:
    """A time kept in the record, 0 for one that is not (a hand edit)."""
    try:
        f = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) else 0.0


def _log(msg: str) -> None:
    try:
        print(f"[{time.strftime('%H:%M:%S')}] threads: {msg}", flush=True)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Which chats are threaded
# ---------------------------------------------------------------------------

PO_ROOMS_TTL_S = 10.0
_PO_ROOMS: list = [None, 0.0, frozenset()]     # [where projects are read, when, PO room ids]


def _po_rooms() -> frozenset:
    """The projects' PO chats, read again at most every PO_ROOMS_TTL_S (every
    /api/room poll asks; load_projects reads every project.json)."""
    where = (str(_d.PROJECTS_FILE), str(_d.PROJECTS_ROOT))
    now = time.monotonic()
    with _LOCK:
        if _PO_ROOMS[0] == where and now - _PO_ROOMS[1] < PO_ROOMS_TTL_S:
            return _PO_ROOMS[2]
    rooms = frozenset((p.get("poRoomId") or "") for p in _d.load_projects() or []) - {""}
    with _LOCK:
        _PO_ROOMS[:] = [where, now, rooms]
    return rooms


def po_rooms_changed() -> None:
    """A project's PO was set or cleared: read the PO chats again."""
    with _LOCK:
        _PO_ROOMS[:] = [None, 0.0, frozenset()]


def is_threaded(room_id: str, projects: list | None = None) -> bool:
    """A project's PO chat is threaded; a task's chat is not."""
    if not room_id:
        return False
    try:
        if projects is None:
            return room_id in _po_rooms()
    except Exception:       # noqa: BLE001 — not known: not threaded
        return False
    return any((p.get("poRoomId") or "") == room_id for p in projects or [])


# ---------------------------------------------------------------------------
# What the hub keeps per room
# ---------------------------------------------------------------------------

def _dir() -> Path:
    return Path(_d.chatroom.ROOMS_DIR).parent / "threads"


_ROOM_ID = re.compile(r"room-[0-9a-f]+")
_SIDE: dict[str, tuple] = bounded.BoundedDict(20_000, name="threads.side")        # room id -> (mtime_ns, side)
SAVES: dict[str, int] = {}
# Set by the hub (#496): room id -> (its ledger, its record) from the database
# for a build, None when the files answer. What changes them reads the files.
RECORDS = None


def _path(room_id: str) -> Path:
    if not _ROOM_ID.fullmatch(room_id or ""):
        raise ValueError(f"not a room id: {room_id!r}")
    return _dir() / f"{room_id}.json"


def _empty_side() -> dict:
    return {"version": 1, "since": 0.0, "tasksSince": 0.0, "seen": {}, "anchors": {}, "also": [], "sent": [],
            "archived": {}, "deleted": {}, "names": {}, "notices": {}, "placed": {}, "outside": {}, "made": {},
            "moved": {}, "warned": {}}


def load_side(room_id: str) -> dict:
    """The room's record (a fresh one when it has none)."""
    with _LOCK:
        p = _path(room_id)
        try:
            mt = p.stat().st_mtime_ns
        except OSError:
            return _empty_side()
        hit = _SIDE.get(room_id)
        if hit and hit[0] == mt:
            return json.loads(json.dumps(hit[1]))
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = None
        side = clean_side(d)
        _SIDE[room_id] = (mt, side)
        return json.loads(json.dumps(side))


def clean_side(d) -> dict:
    """A room's record as its file (or the database) holds it, with only what
    this version knows."""
    side = _empty_side()
    if isinstance(d, dict):
        side["since"] = _num(d.get("since"))
        side["tasksSince"] = _num(d.get("tasksSince"))
        for k in ("seen", "anchors"):
            if isinstance(d.get(k), dict):
                side[k] = d[k]
        # #319: threads put away ({tid: when}) and deleted ({tid: {at, mids}}).
        if isinstance(d.get("archived"), dict):
            side["archived"] = {t: _num(v) for t, v in d["archived"].items() if isinstance(t, str)}
        if isinstance(d.get("deleted"), dict):
            side["deleted"] = {t: {"at": _num(v.get("at")),
                                   "mids": [m for m in v.get("mids") or [] if isinstance(m, str)]}
                               for t, v in d["deleted"].items()
                               if isinstance(t, str) and isinstance(v, dict)}
        # Issue 51: the names the person gave threads ({tid: name}; ""
        # is the automatic title again, over a name given at creation).
        if isinstance(d.get("names"), dict):
            side["names"] = {t: v for t, v in d["names"].items()
                             if isinstance(t, str) and isinstance(v, str)}
        # #379 review 2: the hub's notices about a card ({balloon: {key,
        # card}}), kept past the sends' own record (pruned after a day).
        if isinstance(d.get("notices"), dict):
            side["notices"] = {m: {"key": v["key"], "card": v["card"]} for m, v in d["notices"].items()
                               if isinstance(m, str) and isinstance(v, dict)
                               and isinstance(v.get("key"), str) and isinstance(v.get("card"), str)}
        # #411 review 1: the reports and hub lines put in a thread
        # ({balloon: thread}), there for good.
        if isinstance(d.get("placed"), dict):
            side["placed"] = {m: t for m, t in d["placed"].items()
                              if isinstance(m, str) and isinstance(t, str) and t}
        # #412: the outside senders' threads ({key: {title, sender, at, mids}}).
        if isinstance(d.get("outside"), dict):
            side["outside"] = {k: {"title": str(v.get("title") or ""), "sender": str(v.get("sender") or ""),
                                   "at": _num(v.get("at")),
                                   "root": v.get("root") if isinstance(v.get("root"), str) else "",
                                   "mids": [m for m in v.get("mids") or [] if isinstance(m, str)]}
                               for k, v in d["outside"].items()
                               if isinstance(k, str) and OUTSIDE_KEY.fullmatch(k) and isinstance(v, dict)}
        # #452: the threads the person made afterwards from main-chat
        # messages ({thread: {title, at, from, mids, cards, stay}}).
        if isinstance(d.get("made"), dict):
            side["made"] = {t: _made_rec(v) for t, v in d["made"].items()
                            if isinstance(t, str) and t.startswith("m:") and isinstance(v, dict)}
        # #482: the PO's messages it moved itself ({id: thread, "" the
        # main chat}) and the placement notices typed ({id: when}).
        if isinstance(d.get("moved"), dict):
            side["moved"] = {m: t for m, t in d["moved"].items()
                             if isinstance(m, str) and isinstance(t, str)}
        if isinstance(d.get("warned"), dict):
            side["warned"] = {m: _num(v) for m, v in d["warned"].items() if isinstance(m, str)}
        for k in ("also", "sent"):
            if isinstance(d.get(k), list):
                side[k] = [x for x in d[k] if isinstance(x, dict)]
    return side


def _made_rec(v: dict) -> dict:
    """A made thread's record (#452) as kept: its title, when it was made,
    where its window began, its balloons and cards in order, and what the
    person left in the main chat or Team activity then (``stay``: {id:
    "main" | "team"})."""
    stay = v.get("stay") if isinstance(v.get("stay"), dict) else {}
    prior = v.get("prior") if isinstance(v.get("prior"), dict) else {}
    return {"title": clean_name(v.get("title")), "at": _num(v.get("at")), "from": _num(v.get("from")),
            "mids": [m for m in v.get("mids") or [] if isinstance(m, str)],
            "cards": [c for c in v.get("cards") or [] if isinstance(c, str)],
            # How many messages moved, a card with the PO's words before it
            # counted once (as the page shows them).
            "n": int(_num(v.get("n"))) or len(v.get("mids") or []) + len(v.get("cards") or []),
            "stay": {k: ("team" if w == "team" else "main") for k, w in stay.items() if isinstance(k, str)},
            # What the record held for the thread's id before (a name, a
            # read mark, …): Undo puts it back (review 1).
            "prior": {k: prior[k] for k in ("names", "seen", "archived", "deleted") if k in prior}}


def _saved_elsewhere(room_id: str) -> None:
    """Another copy of the hub saved this record (chat_store.elsewhere)."""
    SAVES[room_id] = SAVES.get(room_id, 0) + 1
    _SIDE.pop(room_id, None)


chat_store.elsewhere("threads", _LOCK, _saved_elsewhere)


def _save_side(room_id: str, side: dict) -> None:
    p = _path(room_id)
    side["also"] = side.get("also", [])[-SIDE_KEEP:]
    notices = side.get("notices") or {}
    if len(notices) > NOTICES_KEEP:
        side["notices"] = dict(list(notices.items())[-NOTICES_KEEP:])
    sent = side.get("sent", [])
    if len(sent) > SIDE_KEEP:
        # A reply's place lasts as long as its balloon (#237 reviews 1, 2):
        # an older send keeps only that, once its balloon is known.
        old = [{k: a[k] for k in ("mid", "thread", "also", "new", "name") if k in a}
               for a in sent[:-SIDE_KEEP] if a.get("mid")]
        sent = old + sent[-SIDE_KEEP:]
    side["sent"] = sent

    def kept(body: str) -> None:
        SAVES[room_id] = SAVES.get(room_id, 0) + 1
        try:
            _SIDE[room_id] = (p.stat().st_mtime_ns, json.loads(body))
        except OSError:
            _SIDE.pop(room_id, None)
    chat_store.save("threads", room_id, p, side, then=kept)


def _side_sig(room_id: str) -> tuple:
    try:
        return (_path(room_id).stat().st_mtime_ns, SAVES.get(room_id, 0))
    except OSError:
        return (None, SAVES.get(room_id, 0))


def _ensure_since(room_id: str, now: float | None = None) -> None:
    """The first time a room is threaded: what came before counts as read.
    The first time the #411 rules place it (``tasksSince``): what they took
    into a thread from Team activity is new there."""
    with _LOCK:
        side = load_side(room_id)
        if side.get("since") and side.get("tasksSince"):
            return
        at = time.time() if now is None else now
        if not side.get("since"):
            side["since"] = at
        side["tasksSince"] = at
        _save_side(room_id, side)


# ---------------------------------------------------------------------------
# The balloons of a chat
# ---------------------------------------------------------------------------

def _rec(sid: str, mid: str, t: dict) -> dict:
    """What threading needs of one balloon, and the turn itself (shown as is)."""
    role = "user" if t.get("role") == "user" else "agent"
    text = t.get("text") or ""
    r = {"mid": mid, "sid": sid, "role": role, "ts": _d._turn_epoch(t.get("timestamp")), "turn": t}
    if role == "agent":
        r["re"] = points.re_ids(text)
        # An "Ask:" line, or the plain final question the page draws a card
        # for too (asks.safety): either is in the chat, not only in a thread.
        r["ask"] = bool(_ASK_HINT.search(text)) and bool(_d.asks.parse(text)) \
            or ("?" in text or "decision needed:" in text.lower()) and bool(_d.asks.safety(text))
        r["live"] = bool(_LIVE.search(points._prose(text)))
        return r
    t, kind = _told(t)
    r["turn"], r["kind"] = t, kind
    if kind == "human":
        r["pts"] = points.point_ids(text)
        r["re"] = points.re_ids(text)
        r["words"] = points.norm_text(points.strip_point_lines(_d.message_refs.strip_message_refs(text)))[:400]
    elif kind == "report":
        r["task"] = points.task_ref(t.get("taskId") or "")
        r["taskTitle"] = t.get("taskTitle") or ""
    elif kind == "external" and OUTSIDE_KEY.fullmatch(str(t.get("outsideThread") or "")):
        r["outside"] = str(t["outsideThread"])      # #412: the thread it opens or joins
    return r


def _told(t: dict) -> tuple[dict, str]:
    """A person's turn as shown, and its kind: a hub line the provenance
    journal did not claim (older sessions) is told by its prefix ([digest],
    [report] …)."""
    kind = t.get("kind") or "human"
    if kind != "human":
        return t, kind
    text = t.get("text") or ""
    legacy = _d.hub_input_kind(text)
    if legacy.get("kind") in (None, "human"):
        return t, kind
    t = {**t, **_d._input_sender_info(text, legacy)}
    return t, t.get("kind") or "hub"


def _session_balloons(sid: str, on_turn=None, ended: bool = False) -> list[dict]:
    """One session's balloons, read again only when its transcript changed.
    One with no transcript is looked for again after MISSING_S (#484: a PO
    chat's 150 such sessions were each looked for, Codex's folders globbed,
    on every build). ``ended``: rotated out (points._session_stat); one of
    those with no transcript has no balloons, and nothing more is searched
    (ED-522: reading it looked through every conversation folder once more,
    190,000 file calls a minute for a chat with 433 of them)."""
    st = points._session_stat(sid, ended=ended)
    now = time.time()
    with _LOCK:
        hit = _BAL.get(sid)
        if hit is not None and hit[0] == st and (st is not None or now - hit[2] < MISSING_S):
            return hit[1]
    if ended:
        turns = [] if st is None else _d.read_session_turns(sid, immediate=False) or []
    else:
        turns = _d.read_session_turns(sid) or []
    entries = _d.page_turn_ids(sid, turns)
    recs = []
    for number, (mid, turn) in enumerate(entries, 1):
        # A slash command or a compaction's summary (#253): the room's own
        # command record shows the command, nothing shows the summary.
        if not turn.get("hidden"):
            recs.append(_rec(sid, mid, turn))
        if on_turn and (number == 1 or number % 50 == 0 or number == len(entries)):
            on_turn(number, len(entries))
    if st is not None or not recs:
        with _LOCK:
            _BAL.pop(sid, None)
            _BAL[sid] = (st, recs, now)
            while len(_BAL) > _BAL_MAX:
                _BAL.pop(next(iter(_BAL)))
    return recs


def _sessions(room: dict, led: dict) -> list[str]:
    """The chat's sessions (points._session_ids: its agent's, those it was
    rotated from, those its points were made in)."""
    ours = _d.solo_sessions(room)
    return [s for s in points._session_ids(room, led) if s in ours]


def current_session(room: dict) -> str:
    """The PO's session now (its agent's): the one whose unended run of
    mid-turn lines is the live line (#402)."""
    return next((str(p.get("sessionId") or "") for p in points._agents(room) if p.get("sessionId")), "")


def _live_sessions(room: dict) -> set:
    """The sessions the chat's agents run now; the others were rotated out."""
    return {p.get("sessionId") for p in room.get("participants") or [] if p.get("sessionId")}


def balloons(room: dict, led: dict, on_session=None, on_turn=None) -> list[dict]:
    """Every balloon of the chat, oldest first: each session's in order, the
    sessions by their first balloon's time."""
    per = []
    sids = _sessions(room, led)
    live = _live_sessions(room)
    for number, sid in enumerate(sids, 1):
        recs = _session_balloons(sid, (lambda done, total: on_turn(number, len(sids), done, total))
                                if on_turn else None, ended=sid not in live)
        if recs:
            first = next((r["ts"] for r in recs if r["ts"]), 0.0)
            per.append((first, sid, recs))
        if on_session:
            on_session(number, len(sids))
    per.sort(key=lambda x: (x[0], x[1]))
    return [r for _f, _s, recs in per for r in recs]


# ---------------------------------------------------------------------------
# Threading
# ---------------------------------------------------------------------------

def _words(text: str, n: int = TITLE_WORDS) -> str:
    words = (_words_of if n <= TITLE_WORDS else _every_word)(text or "")
    out = " ".join(words[:n])
    return out + ("…" if len(words) > n else "")


@bounded.text_memo(16384, "threads.words")
def _words_of(text: str) -> tuple[str, ...]:
    # ED-529: a build names every thread of the chat, each time. Only a title's
    # words are kept, and one more to tell that there are others: never the text.
    return _every_word(text)[:TITLE_WORDS + 1]


def _every_word(text: str) -> tuple[str, ...]:
    t = points.strip_point_lines(text)
    t = re.sub(r"^## (?:Review comments|Points) \(\d+\)\s*", "", t)
    t = re.sub(r"^\s*\*\*\d+\.\*\*[ \t]*", "", t)      # a review comment's number
    said = re.sub(r"(?m)^[ \t]*>[^\n]*(?:\n|$)", "", t)  # its comment, not the passage it quotes
    t = said if said.strip() else t.replace(">", " ")
    return tuple(" ".join(t.split()).split(" "))


_POINT_MENTION = re.compile(r"(?<![\w])P(\d{1,5})([a-z]?)(?![\w])", re.I)
_POINT_RANGE = re.compile(r"(?<![\w])P(\d{1,5})\s*[-–—]\s*P(\d{1,5})(?![\w])", re.I)


_POINT_MENTION_ANY = re.compile(r"(?<![\w])(P\d{1,5})(?![\w])")


@bounded.text_memo(16384, "threads.pointsNamed")
def _points_named(text: str) -> tuple[str, ...]:
    return tuple(_POINT_MENTION_ANY.findall(text))


# The hub lines about tasks whose task names place them (#411); a session's
# own lines (handover, rotation, restart …) and the person's points are not.
TASK_LINE_KINDS = frozenset({"quiet", "idle", "stalled", "reviewlimit", "digest", "due", "board",
                             "relay", "resumed", "spec", "checkpoint", "threads"})
# A quiet report's item head (quiet_reports.hold's callers): "update from
# #410 (claude)", "review 3 approved of #409 (codex)", "review limit of
# #409", and the one about no task, "This project is now called …".
_QUIET_HEAD = re.compile(r"(?:update from|review \d+ [^:;]{1,40}? of|review limit of) "
                         r"(?:([A-Z][A-Z0-9]*-\d+|#\d+)(?=[ :]|$))?|This \w+ is now called |and \d+ more$")
_QUIET_RIDER = " | Quiet reports since"


def _quiet_items(body: str) -> list[str]:
    """The task of each item of a quiet reports clause (#411 review 1), ""
    for an item about no task or one not listed ("and 3 more"). Items are
    joined by "; ": a part that opens with no item's head is the text of the
    item before it (a line from before quiet_reports.hold kept "; " out of
    an item)."""
    body = body.strip().rstrip(".").strip()
    out: list[str] = []
    for part in body.split("; ") if body else ():
        m = _QUIET_HEAD.match(part.strip())
        if m:
            out.append(points.task_ref(m.group(1)) if m.group(1) else "")
        elif not out:
            out.append("")      # what it opens with is no item of a task
    return out


_THREAD_WORDS = re.compile(r'\bthread "[^"\n]*"')


def _hub_task_refs(kind: str, text: str) -> list[str]:
    """The tasks a hub line is about (#411): a quiet reports line's items by
    their heads (what they quote may name others), another line's task
    names in its prose, and the quiet reports riding on it by their heads;
    none for a line that is not about tasks. "" stands for an item about
    no task, or not listed: such a line is no one task thread's. A line of
    another kind carrying quiet reports (review 3) is about no task itself
    (""), and about its riders' tasks."""
    return list((_quiet_refs if kind == "quiet" else _line_refs if kind in TASK_LINE_KINDS else _other_refs)(text))


# ED-529: a build asks them of every hub line of the chat, each time.
@bounded.text_memo(16384, "threads.otherRefs")
def _other_refs(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys([""] + rider_refs(text))) if text.partition(_QUIET_RIDER)[2] else ()


@bounded.text_memo(16384, "threads.quietRefs")
def _quiet_refs(text: str) -> tuple[str, ...]:
    own = text.partition(_QUIET_RIDER)[0]
    refs = _quiet_items(own.split(":", 1)[1] if ":" in own else own)
    return tuple(dict.fromkeys(refs + rider_refs(text)))


@bounded.text_memo(16384, "threads.lineRefs")
def _line_refs(text: str) -> tuple[str, ...]:
    # A thread's name in the line (#482: `(thread "Fix #21")`) names no task.
    refs = points.task_refs(_THREAD_WORDS.sub("", text.partition(_QUIET_RIDER)[0]))
    return tuple(dict.fromkeys(refs + rider_refs(text)))


def rider_refs(text: str) -> list[str]:
    """The tasks of the quiet reports riding on a hub input (#411 review 3):
    each item's task by its head, "" for one about no task."""
    rider = (text or "").partition(_QUIET_RIDER)[2]
    return _quiet_items(rider.split(":", 1)[1] if ":" in rider else "") if rider else []


def _point_mentions(text: str) -> list[str]:
    """Point names in the PO's own prose, including short `P5–P8` ranges."""
    return list(_point_mentions_of(text or ""))


@bounded.text_memo(32768, "threads.pointMentions")    # #485: keyed by the text's hash, not the text
def _point_mentions_of(text: str) -> tuple[str, ...]:
    # #484: a build asks it of every PO message of the chat, each time.
    prose = points._prose(points.strip_point_lines(text))
    found = ["P" + n + suffix.lower() for n, suffix in _POINT_MENTION.findall(prose)]
    for start, end in _POINT_RANGE.findall(prose):
        lo, hi = int(start), int(end)
        if 0 < hi - lo <= 20:
            found.extend(f"P{n}" for n in range(lo + 1, hi))
    return tuple(dict.fromkeys(found))


_FOR_YOU = re.compile(r"(?im)^\s*(?:>\s*)?for you\s*:")
_CARD_LINK = re.compile(r"[?&]msg=([0-9a-f]{8,40})\b")


@bounded.text_memo(32768, "threads.lineFacts")
def _line_facts(text: str) -> tuple[bool, bool, bool, tuple[str, ...]]:
    """What a PO balloon's text alone says (ED-529: a build asks it of every
    one of the chat, each time): it is to the person by its own words, it is
    a handover line, a ``Re Pn`` opens a line of it, the messages it links."""
    return (bool(_INLINE_RE.search(text) or _CEO_REQUEST.search(text) or _FOR_YOU.search(text)),
            bool(_HOUSEKEEPING.search(text)), bool(_RE_POINT.search(text)), tuple(_CARD_LINK.findall(text)))


def _re_sections(text: str) -> list[tuple[str, list[str]]]:
    """A reply cut at its ``Re Pn:`` paragraphs (#379): each part's text and
    the points its head names, in order. What comes before the first head
    goes with the first part; a head inside a code fence or a quote is text."""
    lines = (text or "").split("\n")
    prose = points._prose(text or "").split("\n")
    starts = []
    for k, ln in enumerate(prose):
        m = points._RE_HEAD.match(ln)
        if m:
            starts.append((k, [points._norm_id(i) for i in points._ID_IN.findall(m.group(1))]))
    if not starts:
        return [(text or "", [])]
    out = []
    for n, (k, pids) in enumerate(starts):
        a = 0 if n == 0 else k
        b = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        out.append(("\n".join(lines[a:b]).strip("\n"), pids))
    return out


def _card_question(text: str) -> str:
    """The question a hub "closed … without an answer" or "reopened …" line
    names, as the hub cut it (dashboard: its first 200 characters, spaces
    collapsed)."""
    return _card_question_of(text or "")


@bounded.text_memo(16384, "threads.cardQuestion")
def _card_question_of(text: str) -> str:
    m = re.search(r'\[asks\] The CEO (?:closed your question "(.+)" without an answer'
                  r'|reopened your question "(.+)")\.', text, re.S)
    return " ".join((m.group(1) or m.group(2)).split()) if m else ""


def card_tag(mid: str, n: int) -> str:
    """A short name of one ask of a card, carried by the hub's close notice
    key (``ask-close:<tag>:<nonce>``, its reopen ``reopen:`` + that key), so
    the notice finds its card (#379 review 1: two cards can ask the same)."""
    return hashlib.sha1(f"{mid}\0{n}".encode("utf-8")).hexdigest()[:16]


SLACK_KEY = re.compile(r"slack-[CGD][A-Z0-9]{8,}-\d{10,20}")
SLACK_ITEMS = ("message", "reply", "comment", "post")


def room_slack(room: dict | None) -> dict[str, list[dict]]:
    """The room's Slack items (#431, slack_channel.py) by their thread key,
    oldest first: a channel message and the replies to it, or a canvas
    comment thread. Their own threads, like a card's: room notices, not
    balloons."""
    out: dict[str, list[dict]] = {}
    for m in _d.chatroom.messages_where((room or {}).get("messages"), lambda m: True, _d.chatroom.ROWS_NOTICES):
        if (not isinstance(m, dict) or m.get("kind") != "notice" or m.get("noticeKind") != "slack"
                or not m.get("id") or not SLACK_KEY.fullmatch(str(m.get("outsideThread") or ""))
                or (m.get("slack") or {}).get("kind") not in SLACK_ITEMS):
            continue
        out.setdefault(str(m["outsideThread"]), []).append(m)
    for rows in out.values():
        rows.sort(key=lambda m: _num(m.get("ts")))
    return out


def _slack_threads(out: dict, room: dict | None, side: dict) -> None:
    """Adds a thread for each Slack item that has replies (or a canvas comment
    thread with more than one comment), ``slack:<key>``: its root is the
    first notice, ``slack`` lists every notice of it (the thread page draws
    them as hub rows), and ``slackRows`` tells the chat which notice carries
    the thread line (``thr``) and which is a reply shown only as a mark
    (``inThr``)."""
    since = float(side.get("since") or 0)
    seen, archived = side.get("seen") or {}, side.get("archived") or {}
    names = side.get("names") or {}
    rows_of: dict = {}
    for key, rows in room_slack(room).items():
        if len(rows) < 2:
            continue
        tid = "slack:" + key
        root, last = rows[0], rows[-1]
        sl = root.get("slack") or {}
        # #434 (P510): a file's own line and the carrier's links are not words.
        said = "\n".join(ln for ln in str(sl.get("text") or "").split("\n")
                         if not ln.startswith("📄 ") and not re.fullmatch(r"\s*https?://\S+\s*", ln))
        said = re.sub(r"https?://\S+", "", said)
        auto = " ".join(f"{sl.get('author') or 'Someone'}: {_words(said)}".split())[:120]
        mark = max(since, _num(seen.get(tid)))
        th = {"id": tid, "root": str(root["id"]), "title": names.get(tid) or auto, "autoTitle": auto,
              "named": bool(names.get(tid)), "points": [], "task": "", "members": [],
              "rootTs": _num(root.get("ts")), "slack": [str(m["id"]) for m in rows], "chosen": True,
              "replies": len(rows) - 1, "workCount": 0, "workLastMid": "", "rootWho": "outside",
              "who": ["outside"], "whoLabels": [], "lastAt": _num(last.get("ts")), "lastMid": str(last["id"]),
              "lastWho": "outside", "unread": sum(1 for m in rows if _num(m.get("ts")) > mark),
              "poUnread": 0, "lastPoAt": 0, "lastPoMid": "", "openQuestions": 0, "state": "",
              "updatedAt": _num(last.get("ts")), "openPoints": []}
        put = _num(archived.get(tid))
        if put and th["updatedAt"] <= put:
            th["archived"] = put
        out["threads"][tid] = th
        rows_of[str(root["id"])] = {"thr": [tid]}
        for m in rows[1:]:
            rows_of[str(m["id"])] = {"inThr": tid}
        # #434: a post the PO sent has its thread line on its own row.
        rsl = root.get("slack") or {}
        if rsl.get("kind") == "post" and rsl.get("rowMid"):
            rows_of[str(rsl["rowMid"])] = {"thr": [tid]}
    # #434: the row of a sent post is the PO's own (Sent, Open in Slack); the
    # post's own notice is drawn only in its thread page.
    for rows in room_slack(room).values():
        for m in rows:
            if (m.get("slack") or {}).get("kind") == "post":
                rows_of[str(m["id"])] = {"hidden": True}
    out["slackRows"] = rows_of


def room_cards(room: dict | None) -> list[dict]:
    """The room's question cards for :func:`assign`, oldest first: id, time,
    text, the points the PO named (``ensemble_ask points``) and questions."""
    out = []
    for m in _d.chatroom.messages_where((room or {}).get("messages"), lambda m: True, _d.chatroom.ROWS_CARDS):
        if not isinstance(m, dict) or not isinstance(m.get("asks"), list) or not m.get("id"):
            continue
        if m.get("askAudience") == "po":
            continue        # a question to the PO is not the person's card
        out.append({"id": str(m["id"]), "ts": _num(m.get("ts")), "text": str(m.get("text") or ""),
                    "points": [str(i) for i in m.get("points") or [] if isinstance(i, str)],
                    "questions": [" ".join(str(a.get("question") or "").split())[:200]
                                  for a in m["asks"] if isinstance(a, dict)],
                    "tags": [card_tag(str(m["id"]), n) for n in range(len(m["asks"]))],
                    # #482: the thread the PO asked it in (ensemble_ask thread), "" the main chat
                    **({"thread": m["thread"]} if isinstance(m.get("thread"), str) else {})})
    out.sort(key=lambda c: c["ts"])
    return out


# An outside title that already names its poster: "alex: …", "Jean Paul: …".
OUTSIDE_POSTER = re.compile(r"[^\W\d_][\w.'-]*(?: [^\W\d_][\w.'-]*)?: \S")


def outside_title(title: str, sender: str) -> str:
    """An outside thread's name (#412): its title, which says who it is
    from. Kept as given when it starts with the sender label's first word
    ("Swann: SPX puts…" from "Swann bot (Discord)") or already names its
    poster, a name of one or two words and a colon ("alex: Test request",
    opTen P1329); else the label is put before it ("Swann bot (Discord):
    SPX puts…")."""
    t = " ".join(str(title or "").split())
    who = " ".join(str(sender or "").split())
    if not who:
        return t
    first = re.match(r"\w+", who)
    if first and re.match(re.escape(first.group(0)) + r"(?!\w)", t, re.I):
        return t
    if OUTSIDE_POSTER.match(t):
        return t
    return f"{who}: {t}" if t else who


def outside_refusal(thread) -> tuple[str, str, str]:
    """A notify's ``thread`` (#412) as ``(key, title, why)``: ``why`` is ""
    when it may open or join a thread, else the one-line reason it may not.
    The title may be left out of a line joining a thread already open."""
    if not isinstance(thread, dict):
        return "", "", "thread is an object {key, title}."
    key, title = thread.get("key"), thread.get("title")
    if not isinstance(key, str) or not OUTSIDE_KEY.fullmatch(key):
        return "", "", "thread.key is 1 to 64 letters, digits, '-' or '_'."
    if title is None:
        return key, "", ""
    if not isinstance(title, str):
        return key, "", "thread.title is a string."
    flat = " ".join(title.split())
    if len(flat) > OUTSIDE_TITLE_MAX:
        return key, "", f"thread.title is longer than {OUTSIDE_TITLE_MAX} characters."
    if not flat.isprintable():
        return key, "", "thread.title holds a control or non-printing character."
    return key, flat, ""


def outside_known(room_id: str, key: str) -> bool:
    """Whether the room's record holds the outside thread ``key`` (#412)."""
    return key in (load_side(room_id).get("outside") or {})


def open_outside(room_id: str, key: str, title: str, sender: str, now: float | None = None) -> bool:
    """An outside line carrying the thread ``key`` is about to be typed
    (#412): the record keeps the thread, named ``title`` with its sender
    (:func:`outside_title`), the first time; a later line keeps that name.
    True when it was new. A chat never threaded yet counts what came
    before as read from now on, not from its first build after the line
    (#412 review 1: the request itself is new)."""
    with _LOCK:
        side = load_side(room_id)
        at = time.time() if now is None else now
        if not side.get("since"):
            side["since"] = side["tasksSince"] = at - 1
        got = side.setdefault("outside", {})
        rec = got.get(key)
        if rec is not None:
            if not rec.get("title") and title:
                # Kept from its balloon alone (keep_outside): named now.
                rec.update(title=outside_title(title, sender), sender=sender)
                _save_side(room_id, side)
            return False
        got[key] = {"title": outside_title(title, sender), "sender": sender, "at": at, "root": "", "mids": []}
        _save_side(room_id, side)
        return True


def keep_outside(room_id: str, found: dict, present=None) -> None:
    """The balloons found for outside threads ``{balloon: key}``, oldest
    first (#412): a rebuild finds them though the provenance journal no
    longer holds their rows. A thread's first (``root``) is kept apart.
    None is dropped while its balloon is in the transcript; past
    ``OUTSIDE_MIDS_KEEP`` in all, those ``present`` no longer holds go
    (review 1: never the root of a thread still shown)."""
    if not _ROOM_ID.fullmatch(room_id or "") or not found:
        return
    with _LOCK:
        side = load_side(room_id)
        got = side.setdefault("outside", {})
        changed = False
        for mid, key in found.items():
            rec = got.get(key)
            if rec is None:
                # A line whose record was lost: kept now, named on its balloon.
                rec = got[key] = {"title": "", "sender": "", "at": 0.0, "root": "", "mids": []}
            if not rec.get("root"):
                rec["root"] = mid
                changed = True
            elif mid != rec["root"] and mid not in rec["mids"]:
                rec["mids"].append(mid)
                changed = True
        if not changed:
            return
        if sum(len(v["mids"]) for v in got.values()) > OUTSIDE_MIDS_KEEP and present is not None:
            for v in got.values():
                v["mids"] = [m for m in v["mids"] if m in present]
                if v.get("root") and v["root"] not in present:
                    v["root"] = ""
        _save_side(room_id, side)


def assign(recs: list[dict], led: dict, side: dict, task_title=None, on_message=None,
           claimed: dict | None = None, cards: list[dict] | None = None,
           task_facts=None, born=None) -> dict:
    """The threads of a chat, from its balloons (oldest first), its points
    ledger and its record (:func:`load_side`). Pure: the same input gives the
    same threads. Returns ``{threads: {tid: thread}, of: {mid: [tid, …]},
    parent: {mid: [tid, …]}, also: {mid: tid}, order: [tid, …]}``; a thread is
    ``{id, root, title, points, task, members}`` (``members``: its balloons,
    the parent first). ``task_title(ref)``: a task's title, for a task's own
    thread whose report gave none. ``cards``: the room's question cards
    (:func:`room_cards`); ``cards`` out: those in a thread ({card: tid}).
    ``split``: a PO balloon answering points in several places, its parts
    ({mid: {tid or "": text}}, "" the main chat's). ``task_facts(ref)``: what
    places a task's traffic (#411), ``{title, specPoints}`` or None;
    ``born``: the tasks the PO created or started from this chat, ``[(when,
    ref)]``."""
    pts = {p["id"]: p for p in led.get("points") or []}
    anchors = side.get("anchors") or {}
    # A record from before #237 (``side["also"]``): a reply sent from a
    # thread's box to the chat too. It is the person's choice of that thread,
    # as a send is: read as one (#367 review 1).
    legacy = [{**a, "also": True, "words": _send_words(str(a.get("words") or ""))} for a in side.get("also") or []
              if isinstance(a, dict) and a.get("thread")]
    if legacy:
        side = {**side, "sent": list(side.get("sent") or []) + legacy}
    by_mid: dict[str, list[str]] = {}       # a balloon → the points it made
    follows: dict[str, list[str]] = {}      # a balloon → the points it follows up (Re Pn, said again)
    answers: dict[str, list[str]] = {}      # a balloon → the points it answers (the ledger's links)
    for p in pts.values():
        if p.get("mid"):
            by_mid.setdefault(p["mid"], []).append(p["id"])
        for m in p.get("followUps") or []:
            follows.setdefault(m, []).append(p["id"])
        for a in p.get("answers") or []:
            if a.get("mid"):
                answers.setdefault(a["mid"], []).append(p["id"])
    threads: dict[str, dict] = {}
    within: dict[str, set[str]] = {}        # a thread's members again, to look one up (ED-529)
    of: dict[str, list[str]] = {}
    parent: dict[str, list[str]] = {}
    also: dict[str, str] = {}
    work: set[str] = set()             # task traffic inside a person's thread
    order: list[str] = []
    done: dict[str, dict] = {}              # the balloons read so far
    task_thread: dict[str, str] = {}
    memo: dict[str, str | None] = {}
    # #367: the threads the person made. Known ahead from their record: a
    # thread a reply was sent into from its box, or a point anchored in.
    pre = {str(a.get("thread") or "") for a in side.get("sent") or [] if isinstance(a, dict)}
    pre |= {str(v or "") for v in anchors.values()}
    pre -= {"", "team:activity"}
    pre_roots = {t[2:] for t in pre if t.startswith("m:")}
    chosen: set[str] = set()
    home: dict[str, str] = {}               # a point → where it was last written about ("" the main chat)
    card_home: dict[str, list[str]] = {}    # a card's message id → the threads of the PO message holding it
    answered: dict[str, list[str]] = {}     # a point's entry in the main chat → the PO balloons answering it there
    split: dict[str, dict[str, str]] = {}   # a PO balloon → its parts by place (#379)
    card_list = sorted((c for c in cards or [] if c.get("id")), key=lambda c: _num(c.get("ts")))
    # #452: the threads the person made afterwards: their balloons and cards
    # are in them, and what they left in the main chat (or Team activity)
    # then stays there, whatever later rules would say.
    made_rec = {t: v for t, v in (side.get("made") or {}).items() if isinstance(v, dict)}
    made_of: dict[str, str] = {}
    made_card: dict[str, str] = {}
    stay: dict[str, str] = {}
    for t, v in sorted(made_rec.items(), key=lambda kv: _num(kv[1].get("at"))):
        for m in v.get("mids") or ():
            made_of.setdefault(m, t)
        for c in v.get("cards") or ():
            made_card.setdefault(c, t)
        for k, w in (v.get("stay") or {}).items():
            stay.setdefault(k, w)
    # #482: the PO's own messages and cards it put in a thread or the main
    # chat itself (ensemble_move_message): there, whatever they say.
    moved = {m: t for m, t in (side.get("moved") or {}).items() if isinstance(m, str) and isinstance(t, str)}
    late_moves: dict[str, str] = {}         # #482: moved into a thread that starts after it
    joined_of: dict[str, list[str]] = {}    # #482 review 2: a balloon's joined cards (late moves keep the pair)
    checks: dict[str, dict] = {}            # #482: the PO balloons the placement check decided on
    seen_refs: set[str] = set()             # #482: the tasks this chat's traffic names
    card_named: set[str] = set()            # a card placed by its points: a balloon linking it does not move it
    next_card = [0]
    asking: dict[str, list[str]] = {}       # a question → the cards asking it so far (ED-529)
    fresh_cards: list[dict] = []            # the cards placed just before this balloon: its words may join them (#430)
    prev_po: list[dict | None] = [None]     # the PO balloon just before, alone in the main chat: a card's pre-call words (#430)

    def new(tid: str, root: dict, title: str, task: str = "", pids=()) -> dict:
        th = {"id": tid, "root": root["mid"], "title": title, "points": list(pids), "task": task,
              "members": [root["mid"]], "rootTs": root["ts"]}
        threads[tid] = th
        within[tid] = {root["mid"]}
        order.append(tid)
        of.setdefault(root["mid"], []).append(tid)
        parent.setdefault(root["mid"], []).append(tid)
        if tid in pre or root["mid"] in pre_roots:
            chosen.add(tid)
        return th

    def choose(tid: str) -> None:
        """The person made ``tid`` a thread: its tasks report into it."""
        if tid in threads and tid != activity and tid not in chosen:
            chosen.add(tid)
            for i in threads[tid]["points"]:
                claim_tasks(i, tid)

    def join(tid: str, r: dict) -> None:
        th = threads.get(tid)
        if th is None or r["mid"] in within[tid]:
            return
        th["members"].append(r["mid"])
        within[tid].add(r["mid"])
        of.setdefault(r["mid"], []).append(tid)

    def point_thread(pid: str) -> str | None:
        """The thread the person put a point in: its anchor, else the
        thread of the card it answers; else its own entry in the main chat
        (once its message was read), None before. A point that follows
        another up is where it was written (#367): no chain of its own."""
        if pid in memo:
            return memo[pid]
        memo[pid] = None            # a loop in replyTo ends here
        p = pts.get(pid)
        out = None
        if p is not None:
            anc = anchors.get(pid) or ""
            if anc.startswith("task:") and anc not in threads:
                anc = task_home(anc[5:]) or anc
            if anc.startswith("m:") and anc not in threads:
                # Started from a balloon's "Reply in thread": that balloon is
                # its parent, or the thread it is in by now.
                root = done.get(anc[2:])
                if root is not None and any(t != activity for t in of.get(root["mid"]) or []):
                    anc = [t for t in of[root["mid"]] if t != activity][-1]
                elif root is not None:
                    new(anc, root, _words(root["turn"].get("text") or "") or "Thread")
            # Team activity is a shared inbox for hub and task traffic. A
            # human point raised from it starts a thread of its own.
            if anc == "team:activity":
                anc = ""
            if anc and anc not in threads and anc in pts and anc != pid:
                # Sent from a point's own name (a review comment on a point,
                # #379): the thread that point is in.
                anc = point_thread(anc) or ""
            if anc in threads:
                out = anc
                choose(anc)
            if out is None and str(p.get("key") or "").startswith("ask:"):
                # A card is a room message: the thread is that of the PO's
                # balloon holding its reference (card_home), when the person
                # made that thread.
                card = str(p["key"])[4:].rpartition(":")[0]
                tids = [t for t in (of.get(card) or card_home.get(card) or []) if t in chosen]
                out = tids[-1] if tids else None
            if out is None and pid in threads:
                out = pid
        memo[pid] = out
        return out

    born_list = sorted((_num(at), ref) for at, ref in born or () if ref and _num(at))
    born_in: dict[str, str] = {}            # a task the PO made → the thread it was made from (#411)
    next_born = [0]

    def place_born(upto: float) -> None:
        """The tasks the PO created or started up to ``upto``: each in the
        thread its current input is in, when that is a person's thread."""
        while next_born[0] < len(born_list) and born_list[next_born[0]][0] <= upto:
            ref = born_list[next_born[0]][1]
            next_born[0] += 1
            if ref not in born_in:
                born_in[ref] = last if last in chosen else ""

    def named_home(text: str) -> str | None:
        """The thread of the points a task's title or spec names (#411): the
        first of them in a person's thread, "" when they are all in the main
        chat, None when it names none."""
        ids = [i for i in _points_named(text or "") if i in pts]
        if not ids:
            return None
        for i in dict.fromkeys(ids):
            t = point_thread(i) if pts[i].get("mid") in done or i in memo else None
            if t in chosen:
                return t
        return ""

    def task_home(ref: str, title: str = "") -> str | None:
        """The thread a task's traffic goes to (#411), first match wins: a
        point in a thread planned on it or naming it (claim_tasks), the
        points its title names, else those its spec names, else the thread
        the PO made it from. None: Team activity."""
        if not ref:
            return None
        t = task_thread.get(ref)
        if t is not None and t != activity:
            return t or None        # "": a main-chat point claims it, first
        facts = (task_facts(ref) if task_facts else None) or {}
        for text in (title or facts.get("title") or "", " ".join(facts.get("specPoints") or ())):
            t = named_home(text)
            if t is not None:
                return t or None
        return born_in.get(ref) or None

    def claim_tasks(pid: str, tid: str) -> None:
        p = pts.get(pid) or {}
        refs = points.task_refs(points.strip_point_lines(p.get("text") or ""))
        for ref in ([p["task"]] if p.get("task") else []) + list(refs):
            if tid not in chosen:
                # A point in the main chat: its task's traffic is Team
                # activity, before what its title names (#411 review 1),
                # until a point in a thread claims it.
                task_thread.setdefault(ref, "")
                continue
            task_thread[ref] = tid
            if tid != "team:activity" and threads[tid].get("task") in ("", None):
                threads[tid]["task"] = ref

    last = ""                       # where the last input is: what a PO message answers ("" the main chat)
    batch_refs: set[str] = set()    # #482: the tasks the inputs since the PO's last balloon are about
    batch_other = False             # … and whether one was the person's, or about no one task
    cur_refs: set[str] = set()
    cur_other = True
    person_last = False             # #482 review 1: the last input is the person's own words
    notice_last = False             # #482 PO review: the last input is a [threads] notice
    last_input_work = False
    last_via = False                # … placed there by a #411 rule (a task's title, its PO, a hub line)
    via: set[str] = set()           # the balloons a #411 rule put in a thread (Team activity before)
    last_human_points: set[str] = set()
    activity = "team:activity"
    sent_of = _pair_sent(recs, side, {**(claimed or {}),
                                      **{p["key"]: p["mid"] for p in pts.values() if p.get("key") and p.get("mid")}})

    def team(r: dict) -> str:
        # Hub and unclaimed task traffic has one home outside the channel.
        if activity not in threads:
            new(activity, r, "Team activity")
        else:
            join(activity, r)
        return activity

    def homes_of(ids, ts: float) -> list[str]:
        """Where each of these points was last written ("" the main chat),
        for a message of ``ts``: a point made after it is not its subject."""
        out = []
        for i in ids:
            p = pts.get(i)
            if p is None or i not in home or (ts and ts < float(p.get("createdAt") or 0) - points.SLACK_S):
                continue
            out.append(home[i])
        return out

    def bring_words(tid: str, c: dict) -> None:
        """#430: the PO's line written just before a card its points put in
        thread ``tid`` (nothing between them) is the card's words: it goes
        to that thread with it, out of the main chat, where it was alone."""
        r = prev_po[0]
        prev_po[0] = None
        if r is not None and (r["mid"] in stay or r["mid"] in made_of):
            return      # #452: the person placed it
        if r is None or not r["ts"] or not 0 <= _num(c.get("ts")) - r["ts"] <= ASK_JOIN_S:
            return
        own = "m:" + r["mid"]
        th = threads.get(own)
        if th is None or th["members"] != [r["mid"]] or own in chosen or th["points"] \
                or (of.get(r["mid"]) or []) != [own]:
            return
        del threads[own]
        order.remove(own)
        of[r["mid"]] = []
        if own in (parent.get(r["mid"]) or []):
            parent[r["mid"]].remove(own)
            if not parent[r["mid"]]:
                del parent[r["mid"]]
        join(tid, r)

    def place_cards(upto: float | None) -> None:
        """The question cards posted up to ``upto`` (all, None): each where
        its point is, else where the input before it is (#379). A balloon
        holding its link, read before it, placed it already."""
        while next_card[0] < len(card_list):
            c = card_list[next_card[0]]
            if upto is not None and _num(c.get("ts")) > upto:
                return
            next_card[0] += 1
            fresh_cards.append(c)
            for q in dict.fromkeys(c.get("questions") or []):
                asking.setdefault(q, []).append(c["id"])
            cid, text = c["id"], c.get("text") or ""
            pinned = moved.get(cid, c.get("thread"))
            if isinstance(pinned, str) and (pinned == "" or pinned in chosen) and cid not in made_card \
                    and cid not in stay:
                # #482: the PO named the card's thread (ensemble_ask thread,
                # or moved it): there, "" the main chat.
                card_named.add(cid)
                card_home[cid] = [pinned] if pinned else []
                continue
            if cid in made_card or cid in stay:
                # #452: moved into a thread made afterwards, or left in the
                # main chat then: there, whatever its points or links say.
                card_named.add(cid)
                card_home[cid] = [made_card[cid]] if cid in made_card else []
                continue
            named = [i for i in c.get("points") or [] if i in pts] or points.re_ids(text) \
                or _point_mentions(text)
            where = homes_of(named, _num(c.get("ts")))
            if where:
                card_named.add(cid)
                card_home[cid] = [where[0]] if where[0] in chosen else []
                if card_home[cid]:
                    bring_words(card_home[cid][0], c)
            elif cid not in card_home:
                # A question asked while answering a thread's input (or a
                # report of a task it claimed) is in that thread; one woken
                # by the hub's traffic is to the person, in the main chat.
                card_home[cid] = [last] if last in chosen else []

    # The hub's notices about a card (closed without an answer, reopened):
    # their send key names the card (card_tag), or the ledger keeps the key
    # of a close; a reopen's key is "reopen:" + its close's.
    # Which card a notice is about is kept in the room's record (review 2):
    # the sends' record is pruned after a day, and a reopen drops the
    # ledger's key. ``notices`` out: the ones learnt now ({balloon: {key, card}}).
    kept_notices = side.get("notices") or {}
    # #411 review 1: a report or hub line once put in a thread stays there,
    # whatever its task's title, spec or points say later. ``placed`` out:
    # those put in one now ({balloon: thread}).
    kept_placed = side.get("placed") or {}
    placed: dict[str, str] = {}

    def keep_place(mid: str, tid: str | None) -> str | None:
        kept = kept_placed.get(mid)
        if kept in chosen and kept != activity:
            return kept
        if tid in chosen and tid != activity:
            placed[mid] = tid
        return tid
    # #412: the outside senders' threads by key, and the balloons the record
    # keeps for them (a rebuild finds them though the provenance journal
    # dropped their rows). ``outside`` out: those found now ({balloon: key}).
    kept_outside = side.get("outside") or {}
    outside_of = {m: k for k, v in kept_outside.items() if isinstance(v, dict)
                  for m in (v.get("root") or "", *(v.get("mids") or ())) if m}
    outside_tid: dict[str, str] = {}
    outside_found: dict[str, str] = {}

    def outside_line(r: dict, okey: str) -> str:
        """An outside sender's line carrying a thread (#412): the first of
        its key opens that thread (one the person's are like: its replies,
        the tasks made from it), a later one joins it."""
        tid = outside_tid.get(okey)
        if tid not in threads:
            rec = kept_outside.get(okey) or {}
            turn = r["turn"]
            label = str(turn.get("senderLabel") or "")
            text = turn.get("text") or ""
            if label and text.startswith(f"[{label}] "):
                text = text[len(label) + 3:]
            tid = "m:" + r["mid"]
            if tid not in threads:
                new(tid, r, rec.get("title") or outside_title(_words(text), label) or "Thread")
            threads[tid]["outside"] = okey
            chosen.add(tid)
            outside_tid[okey] = tid
        join(tid, r)
        if r["mid"] not in outside_of:
            outside_found[r["mid"]] = okey
        return tid

    key_of = {m: k for k, m in (claimed or {}).items() if isinstance(k, str)}
    notice_keys: dict[str, dict] = {}
    tag_card = {t: c["id"] for c in card_list for t in c.get("tags") or ()}
    key_card = {got["noticeKey"]: cmid for cmid, per in (led.get("asks") or {}).items() if isinstance(per, dict)
                for got in per.values() if isinstance(got, dict) and isinstance(got.get("noticeKey"), str)}
    notice_thread: dict[str, str] = {}      # a close notice's key → the thread it went to
    notice_card: dict[str, str] = {}        # a close notice's key → its card

    def closed_card(r: dict) -> str:
        """The thread of the card a hub "closed without an answer" or
        "reopened" line is about, "" when that card is not in one."""
        q = _card_question(r["turn"].get("text") or "")
        if not q:
            return ""
        kept = kept_notices.get(r["mid"]) or {}
        key = key_of.get(r["mid"]) or kept.get("key") or ""
        close = key[len("reopen:"):] if key.startswith("reopen:") else key
        parts = close.split(":")
        cid = key_card.get(close) or (tag_card.get(parts[1]) if len(parts) == 3 and parts[0] == "ask-close" else None) \
            or notice_card.get(close) or kept.get("card") or ""
        if key and cid and (kept.get("key"), kept.get("card")) != (key, cid):
            notice_keys[r["mid"]] = {"key": key, "card": cid}
        if close and cid:
            notice_card[close] = cid
        if key != close and close in notice_thread:
            return notice_thread[close]
        if cid:
            homes = {(card_home.get(cid) or [""])[-1]}
        else:
            # A notice whose key is gone: by its question, when the cards
            # asking it so far are in one place only.
            homes = {(card_home.get(x) or [""])[-1] for x in asking.get(q) or ()}
        t = homes.pop() if len(homes) == 1 else ""
        t = t if t in chosen else ""
        if close:
            notice_thread[close] = t
        return t

    def hub_task_home(r: dict) -> str:
        """The thread of the tasks a hub line names (#411: ``[quiet
        reports] … #409 …``, ``[idle] #410 …``), "" when it names none, or
        tasks of two places (Team activity is one)."""
        refs = _hub_task_refs(r.get("kind") or "", r["turn"].get("text") or "")
        homes = {task_home(ref) for ref in refs}
        t = homes.pop() if len(homes) == 1 else None
        return t if t in chosen else ""

    def with_riders(r: dict, t: str | None) -> str | None:
        """``t``, the thread of a hub input's own subject, unless the quiet
        reports riding on it are about tasks of another place (#411 review
        3): then None, Team activity (it counts as one place)."""
        refs = rider_refs(r["turn"].get("text") or "")
        if not refs:
            return t
        homes = {t if t in chosen and t != activity else None} | {task_home(x) for x in refs}
        return t if len(homes) == 1 else None

    for number, r in enumerate(recs, 1):
        if on_message and (number == 1 or number % 50 == 0 or number == len(recs)):
            on_message(number, len(recs))
        mid = r["mid"]
        if mid in done:
            continue
        if r["ts"]:
            place_born(r["ts"])
        done[mid] = r
        if r["role"] == "user":
            k = r.get("kind")
            person_last = k in (None, "", "human")
            notice_last = k == "threads"
            if k == "report":
                batch_refs.add(r.get("task") or "")
            elif k in TASK_LINE_KINDS:
                batch_refs.update(_hub_task_refs(k, r["turn"].get("text") or "") or [""])
            else:
                batch_other = True
            seen_refs.update(x for x in batch_refs if x)
        else:
            # #482: what the PO's balloon may answer: the inputs since its last.
            cur_refs, cur_other = batch_refs, batch_other
            batch_refs, batch_other = set(), False
        fresh_cards.clear()
        if r["ts"]:
            place_cards(r["ts"])
        prev_po[0] = None
        mt = made_of.get(mid)
        if mt is not None:
            # #452: a balloon the person moved into a thread made afterwards.
            if mt not in threads:
                rec = made_rec[mt]
                th = new(mt, r, rec.get("title") or _words(r["turn"].get("text") or "") or "Thread")
                th["made"] = {"at": _num(rec.get("at")), "n": rec.get("n") or len(rec.get("mids") or ()) + len(rec.get("cards") or ())}
                if rec.get("title"):
                    th["given"] = rec["title"]
                chosen.add(mt)
            else:
                join(mt, r)
            th = threads[mt]
            kind = r.get("kind") if r["role"] == "user" else "po"
            if kind == "human":
                made = [i for i in by_mid.get(mid, []) if i in pts]
                made += [i for i in r.get("pts") or [] if i in pts and i not in made
                         and pts[i].get("mid") in (None, "", mid)]
                for i in made:
                    memo[i] = mt
                    if i not in th["points"]:
                        th["points"].append(i)
                    claim_tasks(i, mt)
                for i in made + follows.get(mid, []) + [x for x in r.get("re") or [] if x in pts]:
                    home[i] = mt    # its points' answers go to the thread from now on
                last_human_points = set(made)
                last_input_work = last_via = False
            elif kind == "po":
                # The PO's answers moved: the points they answer follow,
                # unless the person left the message making one behind.
                for i in dict.fromkeys((r.get("re") or []) + answers.get(mid, [])):
                    if i in pts and pts[i].get("mid") not in stay:
                        home[i] = mt
                last_human_points = set()
            else:
                if mid != th["root"]:
                    work.add(mid)       # a report or hub line: the thread's Work log
                last_input_work, last_via = True, False
                last_human_points = set()
            last = mt
            continue
        if mid in stay:
            # #452: left in the main chat (or Team activity) when a thread
            # was made from its neighbours: it stays there.
            kind = r.get("kind") if r["role"] == "user" else "po"
            if stay[mid] == "team":
                team(r)
                last = activity
                last_input_work = kind not in ("human", "po")
                last_via = False
                continue
            if kind == "human":
                made = [i for i in by_mid.get(mid, []) if i in pts]
                made += [i for i in r.get("pts") or [] if i in pts and i not in made
                         and pts[i].get("mid") in (None, "", mid)]
                for i in made:
                    memo[i] = i
                    th = threads.get(i) or new(i, r, _words(pts[i].get("text") or "") or i, pids=[i])
                    if i not in th["points"]:
                        th["points"].append(i)
                    join(i, r)
                    claim_tasks(i, i)
                if not made and "m:" + mid not in threads:
                    new("m:" + mid, r, _words(r["turn"].get("text") or "") or "Thread")
                for i in made + follows.get(mid, []) + [x for x in r.get("re") or [] if x in pts]:
                    home[i] = ""
                last_human_points = set(made)
                last_input_work = last_via = False
            else:
                if "m:" + mid not in threads:
                    new("m:" + mid, r, _words(r["turn"].get("text") or "") or "Thread")
                if kind == "po":
                    # Still the answer to its points' entries in the main
                    # chat (review 1), as on the PO's own path below.
                    for i in dict.fromkeys((r.get("re") or []) or (answers.get(mid, [])
                                           + _point_mentions(r["turn"].get("text") or ""))):
                        if i in threads and i not in chosen:
                            answered.setdefault(i, []).append(mid)
                last_input_work = kind not in ("human", "po")
                last_via = False
            last = ""
            continue
        if r["role"] == "user":
            kind = r.get("kind")
            okey = outside_of.get(mid) or (r.get("outside") if kind == "external" else "")
            if okey:
                # An outside line with a thread (#412): what the PO answers
                # and makes now is that thread's, as after the person's
                # message in one; nothing a point of theirs.
                last = outside_line(r, okey)
                last_input_work = last_via = False
                last_human_points = set()
                continue
            if kind == "human":
                last_input_work = False
                last_via = False
                made = [i for i in by_mid.get(mid, []) if i in pts]
                made += [i for i in r.get("pts") or [] if i in pts and i not in made
                         and pts[i].get("mid") in (None, "", mid)]
                tids: list[str] = []
                sent = sent_of.get(mid)
                for i in made:
                    memo.pop(i, None)
                    t = point_thread(i)
                    if t is None and tids and sent and sent.get("new") and not sent.get("thread"):
                        memo[i] = t = tids[0]   # sent as a new thread: one thread, all its points
                    if t is None:
                        # In the main chat: an entry of its own, named by its point.
                        p = pts[i]
                        th = threads.get(i) or new(i, r, _words(p.get("text") or "") or i, pids=[i])
                        if i not in th["points"]:
                            th["points"].append(i)
                        memo[i] = t = i
                    elif i not in threads[t]["points"]:
                        threads[t]["points"].append(i)
                    tids.append(t)
                tids = list(dict.fromkeys(tids))
                if sent and sent.get("thread"):
                    # Sent from a thread's box: in that thread (and in those
                    # the points it made are in), whatever it holds.
                    t = sent["thread"]
                    if t.startswith("task:") and task_home(t[5:]):
                        t = task_home(t[5:])
                    if t not in threads and t in pts and t not in made:
                        # A point's name (a review comment sent on a point,
                        # #379): the thread that point is in by now.
                        t = point_thread(t) or t
                    if t.startswith("m:") and t not in threads and t[2:] in done:
                        # Its balloon's thread, or one of its own: Team
                        # activity is not a thread (as a point's anchor above).
                        root = done[t[2:]]
                        homes = [x for x in of.get(root["mid"]) or [] if x != activity]
                        t = homes[-1] if homes else \
                            new(t, root, _words(root["turn"].get("text") or "") or "Thread")["id"]
                    if t in threads and t != activity:
                        choose(t)
                        tids = [x for x in tids if x != t] + [t]
                if not tids:
                    # A message the ledger has no point of (a "Re Pn" typed
                    # in the main box, an image, one sent before the ledger):
                    # an entry of its own.
                    tid = "m:" + mid
                    if tid not in threads:
                        new(tid, r, _words(r["turn"].get("text") or "") or "Thread")
                    tids = [tid]
                if sent and sent.get("new"):
                    choose(tids[0])     # sent as a new thread (#367)
                    if sent.get("name") and tids[0] in threads and threads[tids[0]]["root"] == mid:
                        threads[tids[0]]["given"] = sent["name"]    # named in the box (issue 51)
                for t in tids:
                    join(t, r)
                for i in made:
                    claim_tasks(i, point_thread(i) or i)
                place = next((t for t in reversed(tids) if t in chosen), "")
                for i in made + follows.get(mid, []) + [x for x in r.get("re") or [] if x in pts] \
                        + (threads[place]["points"] if place else []):
                    home[i] = place     # written in a thread: its points' answers go there
                last_human_points = set(made)
                last = place
                if place and sent and sent.get("also"):
                    also[mid] = place
            elif kind == "report":
                last_input_work = True
                ref = r.get("task") or ""
                tid = keep_place(mid, with_riders(r, task_home(ref, r.get("taskTitle") or "")))
                last_via = tid is not None and task_thread.get(ref) != tid
                if tid is None:
                    tid = team(r)
                else:
                    join(tid, r)
                    work.add(mid)
                    if last_via:
                        via.add(mid)
                last = tid
            else:
                last_input_work = True
                tid = with_riders(r, closed_card(r) or None) or ""
                last_via = not tid
                tid = keep_place(mid, tid or hub_task_home(r) or None) or ""
                last_via = last_via and bool(tid)
                if last_via:
                    via.add(mid)
                if tid:
                    # Its card is in a thread: the line is that thread's
                    # traffic, its Work log (#379), not the chat's.
                    join(tid, r)
                    work.add(mid)
                    last = tid
                else:
                    last = team(r)
            continue
        # The PO's balloon: where the person's message it answers is (#367).
        # Explicit Re lines name the answers. Other point numbers in that
        # answer are context, not extra destinations for an unread reply.
        mentions = (r.get("re") or []) or (answers.get(mid, [])
                    + _point_mentions(r["turn"].get("text") or ""))
        places = []
        for i in list(dict.fromkeys(mentions)):
            here = homes_of([i], r["ts"])
            if not here:
                continue
            places.append(home[i])
            if not home[i] and i in threads and i not in chosen:
                # Its entry in the main chat; the person's thread P1 does not
                # take a main-chat answer to P1 (#367).
                answered.setdefault(i, []).append(mid)
        line = r["turn"].get("text") or ""
        to_person, housekeeping, _, links = _line_facts(line)
        if len(set(places)) > 1:
            # #379: answers to points in different places (threads, the main
            # chat) are cut at their ``Re Pn:`` paragraphs, each part where
            # its point is; never one balloon twice. A part naming points of
            # several places goes where its first one is; so does a balloon
            # with no such paragraphs.
            parts: dict[str, list[str]] = {}
            at = None
            for text, ids in (_re_sections(line) if r.get("re") else [(line, [])]):
                where = homes_of(ids, r["ts"])
                at = where[0] if where else (at if at is not None else places[0])
                parts.setdefault(at, []).append(text)
            if len(parts) > 1:
                split[mid] = {k: "\n\n".join(v) for k, v in parts.items()}
            places = list(parts)
        tids = list(dict.fromkeys(t for t in places if t))
        # #482: the PO moved it itself (ensemble_move_message): there.
        forced = moved.get(mid)
        if forced and forced not in chosen:
            if forced not in threads:
                late_moves[mid] = forced    # a thread the person starts later: there after the walk
            forced = None       # its thread is gone: placed as any other
        # #482: the tasks it names (else the one task the inputs before it
        # are about: a report, an idle line) and the cards it links that are
        # placed by their own points: the places they are in. A message
        # answering no point goes there when that is one place, not where
        # the last input was; one naming several keeps that rule.
        refs = points.task_refs(line)
        seen_refs.update(refs)
        about = refs or ([next(iter(cur_refs))] if len(cur_refs) == 1 and not cur_other and "" not in cur_refs
                         else [])
        task_at = {x: t for x in about if (t := task_home(x)) in chosen and t != activity}
        card_at = {h: ([t for t in card_home.get(h) or [] if t in chosen][-1:] or [""])[0]
                   for h in dict.fromkeys(links) if h in card_named}
        evid = set(task_at.values()) | set(card_at.values())
        ev_at = None
        asked_here = False      # the person asked where it is: it stays, logged "kept"
        if forced is None and not places:
            kept = kept_placed.get(mid)
            if kept in chosen and kept != activity:
                ev_at = kept        # placed so once: it stays (as a report, #411)
            elif len(evid) == 1 and person_last and last != activity and (last in chosen or last == "") \
                    and next(iter(evid)) != last:
                # #482 review 1, PO review: the person wrote in a thread or
                # in the main chat and the PO answers there, naming a task
                # of another thread: it stays where the person asked, and
                # the check logs it "kept" (no notice).
                asked_here = True
            elif len(evid) == 1:
                ev_at = next(iter(evid))
                if ev_at in chosen and ev_at != last:
                    # Kept only when its tasks moved it from where the
                    # input before it was: it stays there (as a report).
                    placed[mid] = ev_at
            if ev_at is not None:
                tids = [ev_at] if ev_at else []
        lead = line.split("\n\n", 1)[0]
        explicit = bool(r.get("re") or to_person
                        or any(re.search(rf"\b{re.escape(pid)}\b", lead, re.I) for pid in last_human_points))
        named = bool(places)
        would = last if last and not (last == activity and (r.get("ask") or r.get("live") or explicit)) else ""
        if not places and ev_at is None and would:
            # Not about a point: where the input before it is (a thread,
            # or Team activity). A PO question, live announcement or a
            # line "for you" woken by a digest/report is to the person:
            # the main chat.
            tids = [last]
        # A note on a task's report (or a handover line) answers nothing: in
        # a thread its Work log, never a reply nor "the answer" (#367); a
        # handover line outside one is the hub's traffic (Team activity).
        noting = (not named and last_input_work or housekeeping) and not explicit and not answers.get(mid) \
            and not r.get("ask") and not r.get("live")
        if noting and housekeeping and not any(t in chosen for t in tids):
            tids = [activity]
        # #430: the reply written just after a card (no input between) is
        # its explanation, drawn in the card's balloon (session.html
        # joinAskWords): the two are in one place. A card its points placed
        # takes the reply there; else the card goes where the reply is.
        joined = [c for c in fresh_cards if 0 <= r["ts"] - _num(c.get("ts")) <= ASK_JOIN_S] \
            if r["ts"] and not housekeeping and _joins_card(r, mid in split or bool(answers.get(mid))) else []
        if joined and named:
            # A reply naming points of its own goes where they are: it joins
            # a card its points placed only when that is the same place.
            joined = [c for c in joined if c["id"] not in card_named
                      or ([t for t in card_home.get(c["id"]) or [] if t in chosen][-1:] or [""])[0] in places]
        if joined:
            noting = False  # the card's words: to the person, never a note on a report
            joined_of[mid] = [c["id"] for c in joined]
        named_card = next((c["id"] for c in reversed(joined) if c["id"] in card_named), None)
        if named_card is not None:
            tids = [t for t in card_home.get(named_card) or [] if t in chosen][-1:]
        elif joined and not any(t in chosen for t in tids):
            tids = []       # to the person, as its card: never Team activity's
        if placed.get(mid) is not None and placed[mid] not in tids:
            del placed[mid]     # a card it joins took it elsewhere: not kept where its tasks are
        if forced is not None:
            tids = [forced] if forced else []
            split.pop(mid, None)
        elif evid and not notice_last:
            # #482: the check (never on the PO's reply to a notice). Placed by its tasks or cards: say so in the
            # log. Their places mixed, or not where it landed: the PO is
            # told, nothing moves. An answer to a point (Re Pn) stays with
            # its point: it is in the log only.
            landed = next((t for t in reversed(tids) if t in chosen), "")
            was = would if would in chosen else ""
            if ev_at is not None and landed == ev_at and ev_at != was and mid not in kept_placed:
                checks[mid] = {"do": "placed", "at": landed, "was": was, "tasks": task_at, "cards": card_at}
            elif len(evid) > 1 or landed not in evid:
                checks[mid] = {"do": "kept" if places or asked_here else "mixed", "at": landed,
                               "tasks": task_at, "cards": card_at, "re": list(dict.fromkeys(mentions))[:5] if places else []}
        if not tids:
            tid = "m:" + mid
            if tid not in threads:
                new(tid, r, _words(r["turn"].get("text") or "") or "Thread")
            tids = [tid]
        for t in tids:
            if t == activity and activity not in threads:
                team(r)
            else:
                join(t, r)
        for c in joined:
            if c["id"] not in card_named:
                card_home[c["id"]] = [t for t in tids if t in chosen][-1:]
        for h in links:
            # The card this balloon links is in its thread (#379: a link
            # never takes a card out of the thread it was asked in).
            mine = [t for t in tids if t in chosen][-1:]
            if mine and h not in card_named:
                card_home[h] = mine
        if noting and any(t in chosen for t in tids):
            work.add(mid)       # in the main chat it is a message as any other
        if last_via and tids == [last] and last in chosen:
            via.add(mid)        # woken by an input a #411 rule placed: with it
        # A line alone in the main chat, about no point, may be the words
        # of a card asked just after it (bring_words).
        prev_po[0] = r if tids == ["m:" + mid] and not named and not joined and mid not in split \
            and _joins_card(r, bool(answers.get(mid))) else None
        # Several PO balloons may be one answer with no new input between
        # them. Keep the same place until the next human or hub input.
        last = next((t for t in reversed(tids) if t in chosen or t == activity), "")
    place_cards(None)
    # #482 review 1: moved (ensemble_move_message) into a thread the person
    # started after it: that thread did not exist at its turn. In it now,
    # unless other balloons hang on it (a thread it started that others
    # joined): then where the walk put it.
    # A card and the words joined to it move as a pair (#482 review 2): a
    # card moved late takes its words along, a balloon its cards.
    for cid, t in moved.items():
        if t in chosen and cid not in card_named and cid not in made_card and cid not in stay:
            for bm, cids in joined_of.items():
                if cid in cids and bm not in moved:
                    late_moves.setdefault(bm, t)
    for mid, t in late_moves.items():
        r = done.get(mid)
        if r is None or t not in chosen or t not in threads:
            continue
        if _late_blocked(threads, parent, mid, lambda h: h in chosen):
            continue
        # #482 PO review: a missing id never raises here (it would stop the build).
        own = [h for h in parent.get(mid) or [] if h in threads]
        for h in own:
            threads.pop(h, None)
            if h in order:
                order.remove(h)
        parent.pop(mid, None)
        for h in of.pop(mid, None) or []:
            if h in threads and mid in within[h]:
                threads[h]["members"].remove(mid)
                within[h].discard(mid)
        for k in (also, split, checks):
            k.pop(mid, None)
        work.discard(mid)
        via.discard(mid)
        join(t, r)
        root = threads[t].get("root")
        threads[t]["members"].sort(key=lambda m: (m != root, _num((done.get(m) or {}).get("ts"))))
        for cid in joined_of.get(mid) or []:
            if cid not in card_named and cid not in moved:
                card_home[cid] = [t]    # its card goes with it, as in the walk
    for cid, t in moved.items():
        if t in chosen and cid not in made_card and cid not in stay and any(c["id"] == cid for c in card_list):
            card_home[cid] = [t]        # a card moved into a thread started after it, too
    # Sends paired by what they hold: their balloon, kept (build), so their
    # place outlives their record (#237 review 1).
    paired = {a["key"]: (m, _num(a.get("at"))) for m, a in sent_of.items() if a.get("key") and a.get("mid") != m}
    for t in chosen:
        threads[t]["chosen"] = True     # the person's: its row shows before any reply (#367 review 1)
    ids = {c["id"] for c in card_list}
    in_thread = {c: t[-1] for c, t in card_home.items() if t and t[-1] in chosen and c in ids}
    for c, t in in_thread.items():
        threads[t].setdefault("cards", []).append(c)
    return {"threads": threads, "of": of, "parent": parent, "also": also,
            "work": work, "via": via, "order": order, "paired": paired, "answered": answered,
            "cards": in_thread, "split": split, "notices": notice_keys, "placed": placed,
            "outside": outside_found, "checks": checks,
            # #482: where each task's traffic goes now, and each point's
            # thread: what a wake about a task names.
            "taskHomes": {x: (task_home(x) or "") for x in sorted(seen_refs | set(task_thread) | set(born_in)) if x},
            "pointHomes": {i: t for i, t in memo.items() if t in chosen and t != activity}}


ASK_JOIN_S = 300                # a reply this long after a card, at most, is its words (session.html ASK_JOIN_S)
_RE_POINT = re.compile(r"(?im)^[\s*_>]*re\s+P\d+")


def _joins_card(r: dict, split_or_answer: bool) -> bool:
    """Whether a PO balloon just after a card joins the card's balloon on
    the page (#430; session.html askJoinable): not an answer to a point,
    nor a question of its own, nor a line the hub cut in parts."""
    text = (r.get("turn") or {}).get("text") or ""
    return bool(text.strip()) and not split_or_answer and not r.get("re") and not r.get("ask") \
        and not _line_facts(text)[2]


PAIR_SLACK_S = 120              # a transcript's clock behind the hub's, at most (sends.SLACK_S)
PAIR_EARLY_S = 5                # a balloon this much before its send was kept: its clock, not another message
PAIR_LATE_S = 6 * 3600          # a send read this long after it was sent, at most (a busy agent)


def _pair_sent(recs: list[dict], side: dict, keyed: dict | None = None) -> dict[str, dict]:
    """The thread box send (:func:`note_send`) each person's balloon is:
    ``{mid: send}``. A send is one balloon and a balloon one send. By its
    key first: the balloon the hub confirmed it in (:func:`confirmed`), or
    the one a point it made is in, or the hub found it in (``keyed``:
    {key: mid}, the ledger's and sends'). Else by what it holds
    (sends.Evidence: its point lines, its first words as delivered, its
    images; a busy agent reads it late) in a balloon no other send is,
    else (a record from before #237) by its words; one from after it was
    sent before one from before (a transcript's clock may be behind), the
    nearest in time first, so the same words said in the channel ("ok") are
    not taken for a reply in a thread."""
    rows = side.get("sent") or []
    if not rows:
        return {}
    keyed = keyed or {}
    people = [r for r in recs if r.get("role") == "user" and r.get("kind") == "human"]
    by_mid = {r["mid"]: r for r in people}
    out: dict[str, dict] = {}
    taken: set[int] = set()
    others = set(keyed.values())        # balloons the hub knows a send of: no guess takes them
    for n, a in enumerate(rows):
        mid = a.get("mid") or keyed.get(a.get("key") or "")
        if mid in by_mid and mid not in out:
            taken.add(n)
            out[mid] = a
    pairs = []
    turns: dict[str, object] = {}
    for n, a in enumerate(rows):
        if n in taken:
            continue
        at = _num(a.get("at"))
        ev = _d.sends.Evidence.kept(a["ev"]) if _d and isinstance(a.get("ev"), dict) else None
        words = a.get("words") or ""
        for r in people:
            if r["mid"] in out or r["mid"] in others:
                continue
            ts = r["ts"]
            if ev is not None and ev.kind:
                if ts and not (at - PAIR_SLACK_S <= ts <= at + PAIR_LATE_S):
                    continue
                if r["mid"] not in turns:
                    turns[r["mid"]] = _d.sends._Turn(r["turn"].get("text") or "")
                if not _holds(turns[r["mid"]], ev):
                    continue
            else:
                if not words or _send_words(r.get("words") or "") != words:
                    continue
                if ts and not (at - ALSO_SLACK_S <= ts <= at + ALSO_SLACK_S):
                    continue
            pairs.append(((ts or at) < at - PAIR_EARLY_S, abs((ts or at) - at), n, r["mid"]))
    for *_, n, mid in sorted(pairs):
        if n not in taken and mid not in out:
            taken.add(n)
            out[mid] = rows[n]
    return out


def _holds(turn, ev) -> bool:
    """Whether a balloon holds all a send's evidence says (sends._Turn, but
    every part: its point lines, its words, its images), without claiming
    it: two follow-ups of one point carry the same point line. Images count
    only for a send of images alone, as sends does (a transcript may name
    them otherwise)."""
    if turn._less(turn.points, ev.points) is None:
        return False
    if ev.words and turn._span(ev) is None:
        return False
    return ev.kind != "images" or turn._less(turn.images, ev.images) is not None


def _send_words(norm: str) -> str:
    """A send's words as both sides keep them: no ``Re Pn:``, at most 80."""
    return re.sub(r"^re p\d{1,5}[a-z]?\s*:?\s*", "", norm or "")[:80]


# ---------------------------------------------------------------------------
# A chat's index, kept while nothing it is made of changed
# ---------------------------------------------------------------------------

OLD_STAT_S = 30                 # a session the chat's agent left: its transcript looked at this often
_SIDS: dict[str, tuple] = bounded.BoundedDict(20_000, name="threads.sids")        # room id -> (what it depends on, the chat's sessions)
_OLD: dict[str, tuple] = bounded.BoundedDict(20_000, name="threads.old", max_age_s=300)         # room id -> (when, the sessions its agent left, their stats)


def _room_sessions(room_id: str, room: dict, led_sig: tuple) -> list[str]:
    """The chat's sessions, worked out again only when its ledger or its
    agents (a rotation) changed: a poll does not read the ledger for them."""
    parts = repr([(p.get("identity"), p.get("sessionId"),
                   [(r.get("fromSessionId"), r.get("toSessionId")) for r in p.get("rotations") or []])
                  for p in room.get("participants") or []])
    key = (led_sig, parts)
    with _LOCK:
        hit = _SIDS.get(room_id)
    if hit is not None and hit[0] == key:
        return hit[1]
    try:
        led = points.load(room_id)
    except Exception:       # noqa: BLE001
        led = {"points": []}
    sids = _sessions(room, led)
    with _LOCK:
        _SIDS[room_id] = (key, sids)
    return sids


def _signature(room_id: str, room: dict, led_sig: tuple) -> tuple:
    """What the chat's threads are made of: its transcripts (the running
    session's on every call, those its agent left every OLD_STAT_S), its
    ledger, its record and its room's own rows."""
    sids = _room_sessions(room_id, room, led_sig)
    live = _live_sessions(room)
    stat = lambda s: (s, tuple(points._session_stat(s, ended=s not in live) or ()))
    old = [s for s in sids if s not in live]
    now = time.time()
    with _LOCK:
        hit = _OLD.get(room_id)
    if hit is not None and hit[1] == old and now - hit[0] < OLD_STAT_S:
        old_stats = hit[2]
    else:
        old_stats = tuple(stat(s) for s in old)
        with _LOCK:
            _OLD[room_id] = (now, old, old_stats)
    cur = tuple(stat(s) for s in sids if s in live)
    msgs = room.get("messages") or []
    try:
        sends_sig = _d.sends._path(room_id).stat().st_mtime_ns
    except (OSError, AttributeError, ValueError):
        sends_sig = None
    return (old_stats, cur, led_sig, _side_sig(room_id), len(msgs), sends_sig, _tasks_sig())


_TASKS_SIG: list = [None, None]     # [the task index last read, what of it places a task's traffic]


def _tasks_sig():
    """What of the tasks places their traffic in a PO chat's threads (#411
    review 1): their numbers, titles, the points their specs name and the PO
    chat they were made from. Worked out again only for a new index list
    (a room changed); the same while none of these did."""
    try:
        index = _d._task_index()
    except Exception:       # noqa: BLE001 — the threads keep what they have
        return None
    with _LOCK:
        if _TASKS_SIG[0] is index:
            return _TASKS_SIG[1]
    rows = []
    for r in index:
        src = r.get("poFrom") if isinstance(r.get("poFrom"), dict) else {}
        rows.append((r.get("id"), r.get("no"), r.get("noProjectId"), r.get("title"),
                     tuple(r.get("specPoints") or ()), src.get("room"), src.get("at")))
    sig = hashlib.sha1(repr(sorted(rows, key=repr)).encode("utf-8", "replace")).hexdigest()
    with _LOCK:
        _TASKS_SIG[0], _TASKS_SIG[1] = index, sig
    return sig


def _led_sig(room_id: str) -> tuple:
    try:
        return (points._path(room_id).stat().st_mtime_ns, points.SAVES.get(room_id, 0))
    except (OSError, ValueError):
        return (None, points.SAVES.get(room_id, 0))


def _state_of(th: dict, pts: dict, open_mids: set, task_of) -> str:
    """Where a thread stands: needs (a question of it waits on the person, or
    an answer waits for their check: Done, or one to try, #394), po (a point
    waits on the PO), task (a task works on it), done."""
    ps = [pts[i] for i in th["points"] if i in pts]
    if any(m in open_mids for m in th["members"]):
        return "needs"      # an open card in it wins, even over points all done (#367)
    if ps and all(p.get("state") in ("acked", "dropped", "followed", "split") for p in ps):
        return "done"       # its points are all done: never "needs you" (#367)
    if any(points.needs_you(p, seen_counts=False) for p in ps):
        return "needs"      # an answer to check, seen or not, as the Inbox lists it (#394, P395)
    if any(p.get("state") == "open" for p in ps):
        return "po"
    task = th.get("task") or ""
    info = task_of(task) if task and task_of else None
    if any(p.get("state") == "planned" for p in ps):
        return "done" if info and info.get("done") else "task"
    if not ps and info is not None:
        return "done" if info.get("done") else "task"
    return "done"


def _who(r: dict) -> str:
    if r["role"] == "agent":
        return "po"
    if r.get("kind") == "human":
        return "you"
    if r.get("kind") == "report":
        return "task"
    return "hub"


def _reply_label(r: dict) -> dict:
    """The #361 sender label for a thread reply, before the page sizes it."""
    turn = r.get("turn") or {}
    if turn.get("senderType") == "external" or turn.get("noticeKind") == "external":
        label = str(turn.get("senderLabel") or "Outside sender")
        if turn.get("fromProjectId") or turn.get("fromProjectName") or label.endswith(" PO"):
            return {"cls": "po", "text": label,
                    "projectId": str(turn.get("fromProjectId") or ""),
                    "projectName": str(turn.get("fromProjectName") or (label[:-3] if label.endswith(" PO") else "")),
                    "otherProject": True}
        return {"cls": "outside", "text": label}
    if turn.get("kind") == "pomsg" or (turn.get("senderType") == "po" and turn.get("fromProjectName")):
        name = str(turn.get("fromProjectName") or "")
        return {"cls": "po", "text": str(turn.get("senderLabel") or (name + " PO" if name else "PO")),
                "projectId": str(turn.get("fromProjectId") or ""),
                "projectName": name, "otherProject": True}
    who = _who(r)
    if who == "po":
        return {"cls": "po", "text": "PO"}
    if who == "you":
        return {"cls": "person", "text": "you"}
    if who == "task":
        role = "reviewer" if str(turn.get("reportKind") or "").lower().startswith("review") else "engineer"
        label = {"cls": role, "text": role}
        if turn.get("taskNo"):
            label["taskNo"] = turn.get("taskNo")  # #401: its task's colour in Chat as a log
        return label
    return {"cls": "hub", "text": "Hub"}


def _unhome(out: dict, tid: str, mid: str) -> None:
    """The balloon ``mid`` is no longer in the thread ``tid``."""
    for k in ("of", "parent"):
        homes = out[k].get(mid)
        if homes and tid in homes:
            homes.remove(tid)
            if not homes:
                del out[k][mid]
    if out["also"].get(mid) == tid:
        del out["also"][mid]


def _drop_deleted(out: dict, by_mid: dict, deleted: dict, card_ts: dict | None = None) -> set[str]:
    """Threads the person deleted (#319), out of an index :func:`assign`
    made: their balloons up to the delete go (those it held then, and any
    older). A thread with nothing newer is gone; one a later message came
    to starts again from that message. Returns the balloons that are in no
    thread any more: the channel does not show them. The transcripts and
    the points ledger are never touched; a build makes the same threads
    again, and this drops them again. Its question cards go with it
    (#379): those posted up to the delete are in the main chat again, so
    an open card shows somewhere; a thread gone for good keeps none.
    ``card_ts``: each card's time ({card: ts})."""
    gone: set[str] = set()
    cards = out.get("cards")
    if cards is None:
        cards = out["cards"] = {}
    for tid, rec in deleted.items():
        th = out["threads"].get(tid)
        if th is None or tid == "team:activity":
            continue
        at, mids = _num(rec.get("at")), set(rec.get("mids") or [])
        for c in [c for c, t in cards.items() if t == tid and _num((card_ts or {}).get(c)) <= at]:
            del cards[c]
        if th.get("cards"):
            th["cards"] = [c for c in th["cards"] if cards.get(c) == tid]
        keep, drop = [], []
        for m in th["members"]:
            r = by_mid.get(m)
            ts = (r or {}).get("ts") or 0
            (drop if m in mids or r is None or ts <= at else keep).append(m)
        for m in drop:
            _unhome(out, tid, m)
            gone.add(m)
        if not keep:
            for c in [c for c, t in cards.items() if t == tid]:
                del cards[c]
            del out["threads"][tid]
            out["order"].remove(tid)
            continue
        root = keep[0]
        if out["also"].get(root) == tid:
            del out["also"][root]
        out["parent"].setdefault(root, []).append(tid)
        r = by_mid[root]
        th.pop("given", None)       # started again: no longer the message it was named on
        th.update(members=keep, root=root, rootTs=r["ts"],
                  title=(th.get("title") if th.get("outside") else "")    # #412: its name stays
                  or _words(r["turn"].get("text") or "") or th.get("title") or "Thread")
    return {m for m in gone if not out["of"].get(m)}


def clean_name(name) -> str:
    """A thread name as kept: one line, spaces collapsed, at most NAME_MAX."""
    if not isinstance(name, str):
        return ""
    return " ".join(name.split())[:NAME_MAX].strip()


def _title_of(th: dict, names: dict) -> str:
    """A thread's title (issue 51): the person's name for it (a rename, else
    the name given when it was started), else its automatic title."""
    tid = th.get("id") or ""
    if tid in names:
        return names[tid] or ""
    return th.get("given") or ""


def _apply_names(out: dict, names: dict) -> None:
    """The titles of an index as the person named them. Again on an index
    already named (:func:`_names_now`): its automatic titles are kept."""
    for tid, th in out["threads"].items():
        if "autoTitle" not in th:
            th["autoTitle"] = th.get("title") or ""
        th["title"] = th["autoTitle"]
        name = _title_of(th, names) if tid != "team:activity" else ""
        th["named"] = bool(name)
        if name:
            th["title"] = name


def _archived_mids(out: dict) -> set[str]:
    """The balloons of put-away threads (#319) that no other thread holds:
    the channel does not show them while the thread is put away."""
    put = {t for t, th in out["threads"].items() if th.get("archived")}
    if not put:
        return set()
    return {m for t in put for m in out["threads"][t]["members"]
            if all(h in put for h in out["of"].get(m) or [])}


RUN_WAIT_S = 600.0      # a guard only: a build ends or fails by itself, the slowest seen took 82 s


class BuildFailed(OSError):
    """The build of a chat's threads this one waited for failed. An OSError, as
    the builder's own mostly is: a rename or a delete answers it as not saved."""


class _Run:
    """One build going on, for those who wait for it."""
    __slots__ = ("sig", "keep", "show", "rows", "thread", "began", "done", "idx", "error", "wanted", "opening", "asked", "came", "queued")

    def __init__(self, sig: tuple, keep: bool, show: bool, rows: int):
        self.sig, self.keep, self.show, self.rows = sig, keep, show, rows
        self.thread, self.began = threading.get_ident(), time.monotonic()
        self.done, self.idx, self.error = threading.Event(), None, None
        self.wanted = _d.answering()        # a page's request waits for it: it takes no turn
        self.opening = False                # a page has nothing of the chat to show till it is done: it takes no turn either
        self.asked = 0.0                    # when a page first read the chat meanwhile, an older index shown: it goes first
        self.came = 0.0                     # when it began to wait for its turn
        self.queued = 0.0                   # seconds it waited for its turn


def build(room_id: str, room: dict | None = None, *, show_progress: bool = True,
          keep: bool = True, opening: bool = False) -> dict | None:
    """The chat's threads, worked out again only when one of its transcripts,
    its ledger or its record changed. None for a chat that is not threaded.
    ``keep=False`` (the inbox, #302): a look only — the record is not written
    (no ``since``, no replies paired for good) and the index is not kept for
    the chat's own view, whose first build still does both. ``opening``:
    a page shows the chat's newest messages alone until it is done: it takes
    no turn, but stands aside for the pages' requests for YIELD_BUDGET_S.

    A chat is built once at a time (ED-522: after a start the page, the inbox
    and a file's owner each built the largest one side by side, 40 to 80 s).
    Whoever asks meanwhile waits, then takes that result, or its failure
    (:class:`BuildFailed`), when it was made of what the chat is made of now
    or was begun after the ask with no fewer of its room's rows. Else, and for a build to keep after a look
    only, the next one starts: one of those waiting makes it, the others
    share it. So nobody waits for more than the build going on and one more
    of each kind."""
    if room is None:
        room = _d.chatroom.get_room(room_id)
    if room is None:
        return None
    # The first build saves the record (``since``) first: the signature then
    # holds it, and the next poll does not build it again.
    if keep:
        _ensure_since(room_id)
    asked = time.monotonic()
    while True:
        sig, rows = _signature(room_id, room, _led_sig(room_id)), len(room.get("messages") or [])
        with _LOCK:
            hit = _INDEX.get(room_id)
            if hit is not None and hit[0] == sig:
                return hit[1]
            run = _RUNS.get(room_id)
            if run is None:
                mine = _RUNS[room_id] = _Run(sig, keep, show_progress, rows)
                mine.opening, mine.asked = opening, _ASKED.get(room_id, 0.0)
                break
            run.show = run.show or show_progress
            run.opening = run.opening or opening
            # One with a turn, or with a lock a page may wait on, waits for one
            # that may still queue: it goes at once.
            run.wanted = run.wanted or _d.answering() or getattr(_TURN, "mine", False) or _d.holds_a_lock()
        if run.thread == threading.get_ident():     # a build that asks for its own chat: never wait on oneself
            return _build(room_id, room, sig, keep, _Run(sig, keep, False, rows))
        if not run.done.wait(RUN_WAIT_S):
            raise BuildFailed(f"{room_id}: the build going on did not end in {RUN_WAIT_S:.0f} s")
        # Begun after the ask, but its room was read before that: it must hold the rows this one has.
        if (run.keep or not keep) and (run.sig == sig or (run.began >= asked and run.rows >= rows)):
            if run.error is not None:
                raise BuildFailed(f"{room_id}: {run.error!r}") from run.error
            return run.idx
        # The chat may have gone on during the wait: the next build is made of what it is now.
        now = _d.chatroom.get_room(room_id)
        room = _d.chatroom.read_once(now) if now is not None else room
    try:
        came = time.monotonic()
        with _turn_to_build(hit[1] if hit is not None else None, mine) as waited:
            mine.queued = time.monotonic() - came
            if waited:      # the chat may have gone on: made of what it is now
                mine.began, read = time.monotonic(), time.time()
                now = _d.chatroom.get_room(room_id)
                room = _d.chatroom.read_once(now) if now is not None else room
                sig, rows = _signature(room_id, room, _led_sig(room_id)), len(room.get("messages") or [])
                with _LOCK:
                    mine.sig, mine.rows = sig, rows
            mine.idx = _build(room_id, room, sig, keep, mine)
            if waited and keep:
                with _LOCK:
                    _KEPT_FROM[room_id] = read      # not from before its turn: :func:`index_after` takes it
        return mine.idx
    except BaseException as e:
        mine.error = e
        raise
    finally:
        with _LOCK:
            _RUNS.pop(room_id, None)
        mine.done.set()


@contextlib.contextmanager
def _turn_to_build(last: dict | None, run: _Run):
    """Long builds in the background go one after the other (ED-523): after a
    start some ten ran side by side, and at each file a page's request looked
    at, it queued behind all of them for the interpreter. A build somebody
    waits for, one that took under GATE_FROM_S last time, one made within
    another's turn and one made under a lock a page may wait on go at once.
    The others go in the order they came, the first of them after GATE_WAIT_S
    beside one that takes longer: one more at a time, never all together. A
    chat a page shows (``run.asked``) goes before those, and GATE_WAIT_S after
    the page's first read at the latest: its new messages wait for it (#266).
    Three busy ones could keep all the others waiting for good (review 3): the
    first of those goes after GATE_MOST_S, one each GATE_WAIT_S. Just after a
    start they all wait for the first task list (startup.lists_first).
    Gives whether it had to wait."""
    if (run.wanted or run.opening or getattr(_TURN, "mine", False) or _d.holds_a_lock()
            or (last is not None and _num(last.get("took")) < GATE_FROM_S)):
        yield False
        return
    held, waited = False, False
    with _TURNS:
        run.came = time.monotonic()
        _QUEUE.append(run)
        try:
            while not (run.wanted or run.opening):
                now = time.monotonic()
                if not run.asked and _d.startup.lists_first():
                    waited = True       # no page shows it: after the first task list of a start
                    _TURNS.wait(0.1)
                    continue
                first = min((r for r in _QUEUE if r.asked), key=lambda r: r.asked, default=_QUEUE[0])
                if (run.asked and now - run.asked >= GATE_WAIT_S
                        or first is run and (not _GOING[0] or now - _GOING[1] >= GATE_WAIT_S)
                        or not run.asked and now - run.came >= GATE_MOST_S and now - _UNSHOWN[0] >= GATE_WAIT_S
                        and run is next(r for r in _QUEUE if not r.asked)):
                    held = True
                    if not run.asked:
                        _UNSHOWN[0] = now
                    _GOING[:] = [_GOING[0] + 1, time.monotonic()]
                    break
                waited = True
                _TURNS.wait(0.1)
        finally:
            _QUEUE.remove(run)
            _TURNS.notify_all()
    _TURN.mine = held
    try:
        yield waited
    finally:
        _TURN.mine = False
        if held:
            with _TURNS:
                _GOING[0] -= 1
                _TURNS.notify_all()


def _build(room_id: str, room: dict, sig: tuple, keep: bool, run: _Run) -> dict:
    """:func:`build`'s work, for the one that makes it."""
    t0 = time.time()
    # The record's signature as of the names this build applies, taken before
    # they are read (issue 51 review 1): a rename saved while it runs then
    # differs, and the index served meanwhile (:func:`_names_now`) takes the
    # new name.
    names_sig = _side_sig(room_id)
    held = RECORDS(room_id) if RECORDS else None
    led = held[0] if held else points.load(room_id)
    side = held[1] if held else load_side(room_id)
    key = "thread:" + room_id
    waited, began = [0.0], time.monotonic()
    def announce(phase, done=0, total=0):
        # A build stands aside for the pages, but never for good: it yields
        # ~500 times, and a hub always answering something kept a PO chat's
        # index ~5.5 min old, its sends and replies not shown (#266). So for
        # YIELD_BUDGET_S, then as long as it has worked, YIELD_MAX_S in all:
        # under a steady stream of requests it takes about twice its work.
        # One a page opens the chat by: for YIELD_BUDGET_S, no longer (without
        # it a task chat opened beside it took 0.9 s, not 0.3 s).
        w0 = time.monotonic()
        worked = w0 - began - waited[0]
        left = (YIELD_BUDGET_S if run.opening else min(YIELD_MAX_S, YIELD_BUDGET_S + YIELD_SHARE * worked)) - waited[0]
        if left >= YIELD_STEP_S and not run.wanted:      # never for the one that waits for it,
            _d.yield_to_pages(most_s=min(1.0, left), answer_s=YIELD_ANSWER_S,       # … nor on, once it does
                              until=lambda: run.wanted)
            waited[0] += time.monotonic() - w0
        if run.show:
            progress.set_progress(key, phase, done, total)

    recs = balloons(room, led, lambda done, total:
                    announce("Reading conversations", done, total),
                    lambda session, sessions, done, total:
                    announce(f"Reading conversation {session} of {sessions}", done, total))
    # #402: the PO's mid-turn lines are steps of the reply that ends the
    # turn, before threading sees them: a step is never in a thread apart
    # from its reply.
    recs, step_of, open_mid = turn_steps.fold(recs, current_session(room), turn_steps.chosen_mids(side))
    task_of = points.task_lookup(room_id, room)
    announce("Sorting messages into threads", 0, len(recs))
    try:
        claimed = _d.sends.confirmed_mids(room_id)
    except Exception:       # noqa: BLE001 — paired by what they hold alone
        claimed = {}
    cards = room_cards(room)
    out = assign(recs, led, side, lambda ref: (task_of(ref) or {}).get("title") or "",
                 lambda done, total: announce("Sorting messages into threads", done, total), claimed,
                 cards, task_facts=task_of, born=getattr(task_of, "born", list)())
    announce("Finishing threads")
    # Kept only once no later balloon can be the send (review 2): a guess
    # while it may still come is made again on the next build.
    settled = {k: m for k, (m, at) in (out.get("paired") or {}).items()
               if time.time() - at > PAIR_LATE_S + PAIR_SLACK_S}
    if settled and keep:
        try:
            confirmed(room_id, settled)
        except Exception as e:      # noqa: BLE001 — paired again by what they hold next time
            print(f"[threads] {room_id}: replies not kept with their balloons: {e!r}", flush=True)
    if out.get("notices") and keep:
        try:
            keep_notices(room_id, out["notices"])
        except Exception as e:      # noqa: BLE001 — kept on the next build while the send is
            print(f"[threads] {room_id}: card notices not kept: {e!r}", flush=True)
    if out.get("placed") and keep:
        try:
            keep_placed(room_id, out["placed"], {r["mid"] for r in recs})
        except Exception as e:      # noqa: BLE001 — kept on the next build
            print(f"[threads] {room_id}: thread work not kept in place: {e!r}", flush=True)
    if out.get("outside") and keep:
        try:
            keep_outside(room_id, out["outside"], {r["mid"] for r in recs})
        except Exception as e:      # noqa: BLE001 — found again on the next build
            print(f"[threads] {room_id}: outside threads not kept: {e!r}", flush=True)
    by_mid = {r["mid"]: r for r in recs}
    hidden = _drop_deleted(out, by_mid, side.get("deleted") or {},
                           {c["id"]: c["ts"] for c in cards})
    _apply_names(out, side.get("names") or {})
    out["namesSig"] = names_sig
    try:
        waiting = list(points._LAST_DECISIONS.get(room_id) or [])
    except Exception:       # noqa: BLE001
        waiting = []
    open_mids = {c.get("mid") for c in waiting}
    pts = {p["id"]: p for p in led.get("points") or []}
    since = float(side.get("since") or 0)
    moved_at = _num(side.get("tasksSince"))
    moved = {m for m in out.get("via") or () if by_mid.get(m) and by_mid[m]["ts"] < moved_at}
    seen = side.get("seen") or {}
    archived = side.get("archived") or {}
    for tid, th in out["threads"].items():
        rs = [by_mid[m] for m in th["members"] if m in by_mid]
        work = out["work"]
        replies = [r for r in rs[1:] if r["mid"] not in work]
        work_replies = [r for r in rs[1:] if r["mid"] in work]
        mine = max([r["ts"] for r in rs if _who(r) == "you"] + [0.0])
        mark = max(since, _num(seen.get(tid)), mine)
        # #411: a task's report and the PO's note on it ring the thread too;
        # what the #411 rules took in from Team activity is new until the
        # thread is opened after they did.
        # #412: an outside thread's first line is news too (nobody here wrote it).
        news = [r for r in (rs if th.get("outside") else rs[1:]) if _who(r) != "you" and r["ts"] > mark]
        if since < moved_at and max(_num(seen.get(tid)), mine) < moved_at:
            news += [r for r in rs[1:] if r["mid"] in moved and _who(r) != "you" and r["ts"] <= mark]
        po_replies = [r for r in replies if _who(r) == "po"] if tid == "team:activity" else []
        po_news = [r for r in po_replies if r["ts"] > mark]
        last_po = max(po_replies, key=lambda r: r["ts"]) if po_replies else None
        lastr = replies[-1] if replies else None
        open_questions = sum(1 for m in th["members"] + (th.get("cards") or []) if m in open_mids)
        labels = list({(label["cls"], label["text"], label.get("projectId"), label.get("projectName"),
                        label.get("taskNo")): label
                       for label in (_reply_label(r) for r in replies)}.values())
        th.update({
            "replies": len(replies),
            "workCount": len(work_replies),
            "workLastMid": work_replies[-1]["mid"] if work_replies else "",
            "rootWho": _who(rs[0]) if rs else "",
            "who": list(dict.fromkeys(_who(r) for r in replies)),
            "whoLabels": labels,
            "lastAt": (lastr or rs[0])["ts"] if rs else th["rootTs"],
            "lastMid": (lastr or rs[0])["mid"] if rs else th["root"],
            "lastWho": _who(lastr) if lastr else "",
            "unread": len(news),
            "poUnread": len(po_news),
            "lastPoAt": last_po["ts"] if last_po else 0,
            "lastPoMid": last_po["mid"] if last_po else "",
            "openQuestions": open_questions,
            "state": _state_of(th, pts, open_mids, task_of),
            # #319: its latest message of any kind (a work-log entry too),
            # the points of it still waiting on someone, and whether it is
            # put away: only while nothing came after (it returns by itself).
            "updatedAt": max([r["ts"] or 0 for r in rs] + [th.get("rootTs") or 0]),
            "openPoints": [i for i in th["points"] if (pts.get(i) or {}).get("state") in points.LIVE],
        })
        put = _num(archived.get(tid))
        if put and tid != "team:activity" and th["updatedAt"] <= put:
            th["archived"] = put
    _slack_threads(out, room, side)
    hidden |= _archived_mids(out)
    idx = {**out, "sig": sig, "builtAt": time.time(), "took": round(max(0.0, time.time() - t0 - waited[0]), 3),
           "by_mid": by_mid, "recs": recs, "hidden": hidden,
           "stepOf": step_of, "openMid": open_mid,
           # The sends confirmed whose turns this index holds: a channel that
           # does not show one has it in a thread; one not held yet is a
           # turn the next build brings, its send drawn till then (#259).
           "sendMids": sorted({m for m in claimed.values() if m in by_mid})}
    idx["channel"] = _channel(idx)
    if out.get("checks") and keep:
        try:
            _act_on_checks(room_id, idx)
        except Exception as e:      # noqa: BLE001 — the next build tries again
            print(f"[threads] {room_id}: placement check not acted on: {e!r}", flush=True)
    if keep:
        with _LOCK:
            _INDEX[room_id] = (sig, idx)
            mark = _SAVED.get(room_id)
            if mark is True:
                _SAVED[room_id] = time.time()       # what was said while it read is not in it yet
            elif mark is not None and t0 > mark:
                del _SAVED[room_id]
        progress.clear(key)     # a look only does not end the line: it may be another build's; who waits to see it builds next, and ends it
    if idx["took"] + waited[0] >= SLOW_BUILD_S:
        _log(f"{room_id}: built in {idx['took'] + waited[0]:.1f} s ({waited[0]:.1f} s standing aside)"
             + (f", after {run.queued:.1f} s in the queue" if run.queued >= 0.1 else ""))
    return idx


# ---------------------------------------------------------------------------
# #482: the PO's messages land in the right thread
# ---------------------------------------------------------------------------

CHECK_WINDOW_S = 900            # a PO message older than this is not checked again (a hub restart, a rebuild)
WARNED_KEEP = 400               # the PO messages the PO was told about, kept
NOTICE_PREFIX = "[threads] "    # dashboard.HUB_INPUT_KINDS: the hub's line, never the person's
_CHECKED: dict[str, dict] = bounded.BoundedDict(20_000, name="threads.checked")  # room → the (balloon, decision, place) already logged, oldest first


def place_words(idx: dict | None, tid: str | None) -> str:
    """Where a thread id is, as a wake names it: ``thread "Phone tables"``, or
    ``main chat`` (the main chat, Team activity, a thread not known)."""
    th = (idx or {}).get("threads", {}).get(tid or "") if tid else None
    if not th or tid == "team:activity" or not th.get("chosen"):
        return "main chat"
    return f'thread "{wake_name(th.get("title") or "Thread")}"'


_WAKE_DROP = str.maketrans({'"': "'", "(": " ", ")": " ", "[": " ", "]": " "})


def wake_name(title) -> str:
    """A thread's name as a wake writes it (#482): no brackets or double
    quotes, which would end the ``[point P1 · thread "…"]`` line or the
    report head's ``(#18, sam, thread "…")`` early. find_thread takes it
    back as well as the name itself."""
    return " ".join(str(title or "").translate(_WAKE_DROP).split())


def _refs_words(refs) -> str:
    refs = list(refs)
    return ", ".join(refs[:-1]) + " and " + refs[-1] if len(refs) > 1 else "".join(refs)


def check_log(room_id: str, idx: dict, mid: str, c: dict) -> str:
    """The ``[threads]`` log line for a placement check's decision."""
    what = _refs_words(list(c.get("tasks") or {}) + [f"card {h}" for h in c.get("cards") or {}]) or "nothing"
    at = place_words(idx, c.get("at"))
    if c["do"] == "placed":
        return f"[threads] {room_id}: PO message {mid} about {what} placed in {at}, not {place_words(idx, c.get('was'))}"
    if c["do"] == "kept":
        return (f"[threads] {room_id}: PO message {mid} kept in {at} with its "
                f"{', '.join('Re ' + i for i in c.get('re') or []) or 'answer'}; it names {what}")
    return f"[threads] {room_id}: PO message {mid} about {what} left in {at}: its tasks and cards are in several places"


def notice_line(idx: dict, mid: str, c: dict) -> str:
    """The line typed to the PO about a message the check could not place:
    where it went, where each thing it names is, and how to move it."""
    at = c.get("at") or ""
    tasks = c.get("tasks") or {}
    cards = c.get("cards") or {}
    about = _refs_words(list(tasks) or ["a card"])
    where = [f"{x} is in {place_words(idx, t)}" for x, t in tasks.items() if t != at]
    where += [f"card {h} is in {place_words(idx, t)}" for h, t in cards.items() if t != at]
    return (f"{NOTICE_PREFIX}your message about {about} went to {'the ' if not at else ''}{place_words(idx, at)}; "
            + "; ".join(where or ["the things it names are in several places"])
            + f'. Move it with ensemble_move_message messageRef="{mid}" if it belongs elsewhere.')


def _type_notice(room_id: str, line: str) -> bool:
    """Type the PO of this chat one line, when it is running and idle."""
    return bool(_d.stall.type_po_room(room_id, line))


def _trim(seen: dict, keep: int | None = None) -> None:
    """Keep the newest ``keep`` (WARNED_KEEP) entries of an insertion-ordered
    record (#482 PO review: the hub runs for weeks)."""
    keep = WARNED_KEEP if keep is None else keep
    with _LOCK:
        for k in list(seen)[:max(0, len(seen) - keep)]:
            seen.pop(k, None)


def _act_on_checks(room_id: str, idx: dict, now: float | None = None) -> None:
    """After a build: log each recent decision of the placement check once,
    and tell the PO once about a message whose tasks and cards are in
    several places (#482). Only messages of the last CHECK_WINDOW_S: a hub
    restart reads the whole chat again, and must not speak of old ones."""
    now = time.time() if now is None else now
    by_mid = idx.get("by_mid") or {}
    logged = _CHECKED.setdefault(room_id, {})
    told = []
    side0 = load_side(room_id)
    warned = side0.get("warned") or {}
    moved = side0.get("moved") or {}
    for mid, c in (idx.get("checks") or {}).items():
        r = by_mid.get(mid)
        if r is None or not r.get("ts") or now - r["ts"] > CHECK_WINDOW_S:
            continue
        key = (mid, c["do"], c.get("at") or "")
        if key not in logged:
            logged[key] = None
            print(check_log(room_id, idx, mid, c), flush=True)
        if c["do"] != "mixed" or mid in warned or mid in moved:
            continue        # told already, or the PO put it right itself (the index may be older)
        with _LOCK:
            # A build and a stall sweep at once: one of them types it.
            if (room_id, mid) in _TYPING or mid in (load_side(room_id).get("warned") or {}):
                continue
            _TYPING.add((room_id, mid))
        try:
            typed = _type_notice(room_id, notice_line(idx, mid, c))
            if typed:
                with _LOCK:
                    side = load_side(room_id)
                    side.setdefault("warned", {})[mid] = now
                    _save_side(room_id, side)
        finally:
            with _LOCK:
                _TYPING.discard((room_id, mid))
        if typed:
            print(f"[threads] {room_id}: PO told about message {mid}", flush=True)
            told.append(mid)
        elif (room_id, mid) not in _NOT_TYPED:
            # Busy or stopped: tried again by the next build or stall sweep.
            _NOT_TYPED[(room_id, mid)] = None
            print(f"[threads] {room_id}: PO not told about message {mid} yet (not idle); will try again", flush=True)
    _trim(logged)
    _trim(_NOT_TYPED)
    if told:
        with _LOCK:
            side = load_side(room_id)
            got = side.setdefault("warned", {})
            if len(got) > WARNED_KEEP:
                side["warned"] = dict(sorted(got.items(), key=lambda kv: _num(kv[1]))[-WARNED_KEEP:])
            _save_side(room_id, side)


def retry_notices(now: float | None = None) -> None:
    """The placement notices not typed yet (the PO was busy at the build
    after its message): tried again on each stall sweep, from the index
    kept, while the message is recent (#482 review 1)."""
    now = time.time() if now is None else now
    with _LOCK:
        kept = [(rid, hit[1]) for rid, hit in _INDEX.items()]
    for rid, idx in kept:
        if any(c.get("do") == "mixed" for c in (idx.get("checks") or {}).values()):
            try:
                _act_on_checks(rid, idx, now)
            except Exception as e:      # noqa: BLE001 — one chat must not stop the others
                _log(f"{rid}: notice retry failed: {e!r}")


def wake_index(room_id: str, read_now: bool = False, hold: bool = True) -> dict | None:
    """The chat's threads as a wake names them: its index now, else the last
    one (a build started), else None: a wake, a tool or a send never waits on
    a whole read of the chat (#482 PO review), it goes without the thread's
    name until the index exists. ``read_now`` True reads it now, unkept.
    ``hold`` False (the PO's own tools, #484 review 1): a build starts at
    once, not after the gap that follows the last one; the sends and wakes,
    one per message while the PO works, keep the gap."""
    if not is_threaded(room_id):
        return None
    room = _d.chatroom.get_room(room_id)
    if room is None:
        return None
    idx = ready(room_id, room, hold=hold)
    if idx is None and read_now:
        try:
            idx = build(room_id, room, show_progress=False, keep=False)
        except Exception as e:      # noqa: BLE001 — the wake goes without its thread
            _log(f"{room_id}: not read for a wake: {e!r}")
            return None
    return idx


def index_after(room_id: str, since: float, wait_s: float | None = None) -> dict | None:
    """The chat's index read at or after ``since``: the kept one when nothing
    changed since it was read, else the one a build begun after ``since``
    keeps, waited for up to ``wait_s`` (LAST_WAIT_S); None when none came in
    time. What ensemble_move_message "last" acts on (#484 review 1): an index
    from before the PO's latest message would name an older one."""
    if wait_s is None:          # a build begun just before the ask, then a whole one (review 3)
        with _LOCK:
            took = (_BUILT.get(room_id) or (0.0, 0.0))[1]
        wait_s = max(LAST_WAIT_S, 2.5 * took)
    end = time.time() + wait_s
    while True:
        room = _d.chatroom.get_room(room_id)
        if room is None:
            return None
        try:
            sig = _signature(room_id, room, _led_sig(room_id))
        except Exception as e:      # noqa: BLE001
            _log(f"{room_id}: not read: {e!r}")
            return None
        with _LOCK:
            hit = _INDEX.get(room_id)
            began = _KEPT_FROM.get(room_id, 0.0)
            run = _RUNS.get(room_id)
            if run is not None:
                run.wanted = True       # waited for here: it takes no turn and stands aside for nobody
        if hit is not None and (hit[0] == sig or began >= since):
            return _names_now(room_id, hit[1])
        if time.time() >= end:
            return None
        ready(room_id, room, hold=False)
        time.sleep(0.1)


def task_place(room_id: str, ref: str, idx: dict | None = None) -> str:
    """The thread a task's traffic goes to in this PO chat (its reports, the
    PO's talk about it), "" for none: what :func:`assign` worked out, else
    the first of the points its title or spec names that is in a thread."""
    idx = wake_index(room_id) if idx is None else idx
    ref = points.task_ref(ref)
    if not idx or not ref:
        return ""
    homes = idx.get("taskHomes") or {}
    if ref in homes:
        return homes[ref] or ""
    try:
        facts = points.task_lookup(room_id)(ref) or {}
    except Exception:       # noqa: BLE001 — not known: no thread
        facts = {}
    pt = idx.get("pointHomes") or {}
    for text in (facts.get("title") or "", " ".join(facts.get("specPoints") or ())):
        ids = [i for i in _POINT_MENTION_ANY.findall(text or "")]
        if ids:
            return next((pt[i] for i in ids if pt.get(i)), "")
    return ""


def task_place_words(room_id: str, ref: str, idx: dict | None = None) -> str:
    """``thread "Phone tables"`` or ``main chat``: where a task is, for a wake."""
    idx = wake_index(room_id) if idx is None else idx
    if not idx:
        return ""       # not read yet: the wake goes without it
    return place_words(idx, task_place(room_id, ref, idx))


def send_place(room_id: str, thread: str = "", new: bool = False, name: str = "", text: str = "") -> str:
    """Where a send of the person's into this PO chat goes, as its point
    lines name it (#482): ``thread "Name"`` (a thread's box, a new thread),
    ``main chat``; "" when the chat has no threads or the thread is not
    known (the lines then stay bare)."""
    if not is_threaded(room_id):
        return ""
    if new:
        title = clean_name(name) or _words(points.strip_point_lines(text or ""))
        return f'thread "{wake_name(title or "Thread")}"'
    if not thread:
        return "main chat"
    # Never a read of the whole chat here (a send waits on it): before its
    # first read the point lines stay bare.
    idx = wake_index(room_id, read_now=False)
    if not idx:
        return ""
    ths = idx.get("threads") or {}
    tid = thread if thread in ths else None
    if tid is None and re.fullmatch(points.POINT_ID, thread):
        tid = (idx.get("pointHomes") or {}).get(thread) or None
    if tid is None and thread.startswith("task:"):
        tid = task_place(room_id, thread[5:], idx) or None
    return place_words(idx, tid) if tid else ""


def card_place_note(room_id: str, mid: str) -> str:
    """`` (thread "Name")``: the thread a card of this PO chat is in, for the
    hub's lines about it (#482); "" in the main chat or with no threads."""
    try:
        idx = wake_index(room_id)
        t = ((idx or {}).get("cards") or {}).get(mid) or ""
        return f" ({place_words(idx, t)})" if t else ""
    except Exception as e:      # noqa: BLE001 — the line goes without it
        _log(f"{room_id}: card {mid} not placed for a line: {e!r}")
        return ""


def _late_blocked(threads: dict, parent: dict, mid: str, chosen) -> bool:
    """A message moved into a thread started after it stays put when it
    began a thread of its own that the person chose or others joined
    (#482): taking it out would leave that thread without its start."""
    own = [h for h in parent.get(mid) or [] if h in threads]
    return any(len(threads[h]["members"]) > 1 or chosen(h) for h in own)


def move_blocked(idx: dict | None, mid: str, tid: str) -> bool:
    """Whether a move of ``mid`` into ``tid`` would be skipped by the next
    build (the rule of ``_late_blocked``), so the tool can say so."""
    ths = (idx or {}).get("threads") or {}
    th = ths.get(tid)
    rec = ((idx or {}).get("by_mid") or {}).get(mid)
    if not tid or th is None or rec is None:
        return False
    root = ((idx or {}).get("by_mid") or {}).get(th.get("root")) or {}
    if _num(root.get("ts")) <= _num(rec.get("ts")):
        return False        # the thread was there at its turn: moved in the walk
    return _late_blocked(ths, (idx or {}).get("parent") or {}, mid, lambda h: bool(ths[h].get("chosen")))


def find_thread(idx: dict | None, words: str) -> str | None:
    """A thread by its id or its name (case and spacing aside): its id, ""
    for the main chat (``main``), None when no thread of the person's is
    called so, or two are."""
    w = " ".join(str(words or "").split())
    ths = {t: th for t, th in ((idx or {}).get("threads") or {}).items()
           if th.get("chosen") and t != "team:activity"}
    if w in ths:
        return w
    w = w.strip('"').strip()
    # The name as given, else as a wake writes it (brackets dropped).
    for key in (lambda x: " ".join(str(x or "").split()).casefold(), lambda x: wake_name(x).casefold()):
        hits = [t for t, th in ths.items() if key(th.get("title")) == key(w)]
        if hits:
            return hits[0] if len(hits) == 1 else None
    if w.casefold() in ("main", "main chat", "chat"):
        return ""
    return None


def thread_list(room_id: str, idx: dict | None = None) -> list[dict]:
    """The PO chat's threads for the PO (ensemble_list_threads): each with
    its id, name, points, tasks and when it last moved; newest first."""
    idx = wake_index(room_id) if idx is None else idx
    if not idx:
        return []
    tasks: dict[str, list[str]] = {}
    for ref, t in (idx.get("taskHomes") or {}).items():
        if t:
            tasks.setdefault(t, []).append(ref)
    out = []
    for t, th in (idx.get("threads") or {}).items():
        if not th.get("chosen") or t == "team:activity":
            continue
        out.append({"id": t, "name": " ".join(str(th.get("title") or "").split()),
                    "points": list(th.get("points") or []), "tasks": sorted(tasks.get(t, [])),
                    "cards": len(th.get("cards") or []), "replies": th.get("replies", 0),
                    "updatedAt": _num(th.get("updatedAt")), "archived": bool(th.get("archived"))})
    out.sort(key=lambda x: -x["updatedAt"])
    return out


def po_messages(room_id: str, idx: dict | None = None, n: int = 8) -> list[dict]:
    """The PO's latest messages in its chat, newest first: id, where it is,
    its first words. What ensemble_move_message takes."""
    idx = wake_index(room_id) if idx is None else idx
    if not idx:
        return []
    out = []
    for r in reversed(idx.get("recs") or []):
        if r.get("role") == "user" or (r["mid"] in (idx.get("stepOf") or {})):
            continue
        if r["mid"] == idx.get("openMid"):
            continue        # #482 review 1: the reply being written, not one to move ("last")
        tids = [t for t in (idx.get("of") or {}).get(r["mid"]) or [] if t != "team:activity"
                and (idx["threads"].get(t) or {}).get("chosen")]
        out.append({"messageRef": r["mid"], "where": place_words(idx, tids[-1] if tids else ""),
                    "words": _words(r["turn"].get("text") or "")})
        if len(out) >= n:
            break
    return out


def move_message(room_id: str, mid: str, tid: str) -> None:
    """Put the PO's own message (a balloon, or a card) in thread ``tid``, ""
    the main chat (ensemble_move_message, #482): kept in the record, the
    next build places it there whatever it says."""
    if not _ROOM_ID.fullmatch(room_id or ""):
        raise ValueError("not a chat")
    with _LOCK:
        side = load_side(room_id)
        side.setdefault("moved", {})[mid] = tid
        _save_side(room_id, side)
    print(f"[threads] {room_id}: PO moved its message {mid} to {tid or 'the main chat'}", flush=True)


def holds_mid(room_id: str, mid: str) -> bool | None:
    """Whether the chat's current index holds the turn ``mid``, read without
    building; None when the chat has no index yet."""
    with _LOCK:
        hit = _INDEX.get(room_id)
    if hit is None:
        return None
    return mid in hit[1].get("by_mid", {})


def _channel(idx: dict) -> list[str]:
    """The whole conversation, as Slack's channel (#234): every message in
    time order except a thread's replies. A thread's first message stays
    where it was posted (the page draws its thread line under it), a reply
    sent to the chat too is there at its own time, and the hub's and the
    tasks' traffic nobody's thread claimed (Team activity) is there as in
    the whole chat, for the page to fold."""
    return [r["mid"] for r in idx["recs"] if _in_channel(idx, r["mid"])]


def _in_channel(idx: dict, mid: str) -> bool:
    """Whether the channel (_channel) holds the balloon ``mid``."""
    if mid in idx.get("hidden", ()):
        return False        # a deleted or put-away thread's (#319)
    if mid in (idx.get("split") or {}):
        return "" in idx["split"][mid]      # only its main chat part (#379)
    parent, also = idx["parent"], idx["also"]
    if mid in parent and any(t != "team:activity" for t in parent[mid]) or mid in also:
        return True
    return all(t == "team:activity" for t in idx["of"].get(mid) or [])


def _names_now(room_id: str, idx: dict | None) -> dict | None:
    """An index served while its next build runs has the names the record
    holds now: a rename shows at once, not once the chat is read again."""
    if idx is None:
        return None
    sig = _side_sig(room_id)
    if idx.get("namesSig") != sig:
        with _LOCK:
            _apply_names(idx, load_side(room_id).get("names") or {})
            idx["namesSig"] = sig
    return idx


def _rebuild_gap(took: float) -> float:
    """How long after a build of ``took`` seconds the next one waits (#484)."""
    return min(REBUILD_GAP_MAX_S, REBUILD_GAP * took) if took >= REBUILD_GAP_FROM_S else 0.0


def _tell_after(room_id: str, wait_s: float) -> None:
    """The gap after a build ends in ``wait_s``: the pages that listen read the
    chat then, which starts the build held back (#490). Under _LOCK."""
    if room_id in _HELD:
        return
    _HELD.add(room_id)

    def tell():
        with _LOCK:
            _HELD.discard(room_id)
        changes.note("said", room_id)
    t = threading.Timer(max(0.0, wait_s) + 0.05, tell)
    t.daemon = True
    try:
        t.start()
    except RuntimeError:        # no thread to be had: the next read tries again
        _HELD.discard(room_id)


def ready(room_id: str, room: dict, hold: bool = True, shown: bool = False) -> dict | None:
    """The chat's index, with a build started in the background when it is
    not current: until it is done the last one is served (a poll never waits
    on a build, and what the page shows does not blink while the PO writes).
    None only for a chat never read yet (its first read takes seconds).
    A page that listens does not ask again by itself, so ``said`` is counted
    for the room when the build is done and when a held one may start (#490);
    not ``threads``, for which the board reads its lists again.
    ``hold`` False starts the build at once, without the gap after the last
    one (#484 review 1: wakes and tools, which are rare, are not held back).
    ``shown``: a page shows the chat by it: its build goes before the others'
    that wait for a turn, and the first one of a start, the index still an
    earlier hub's, takes no turn (ED-523)."""
    lsig = _led_sig(room_id)
    try:
        sig = _signature(room_id, room, lsig)
    except Exception as e:      # noqa: BLE001
        _log(f"{room_id}: not read: {e!r}")
        return None
    with _LOCK:
        hit = _INDEX.get(room_id)
        if hit is not None and hit[0] == sig:
            if _SAVED.get(room_id) is not True:
                _SAVED.pop(room_id, None)
            return hit[1]
        shown = shown and _d.answering()
        # A page has nothing to show till it is built, or what an earlier hub saved (ED-523).
        opening = hit is None and _d.answering() or shown and _SAVED.get(room_id) is True
        if room_id in _BUILDING:
            going = _RUNS.get(room_id)
            if shown:       # kept for the chat's own build too, which may wait for a look going on (review 3)
                _ASKED.setdefault(room_id, time.monotonic())
            if going is not None:
                going.opening = going.opening or opening
                going.asked = going.asked or _ASKED.get(room_id, 0.0)
            return _names_now(room_id, hit[1]) if hit is not None else None
        last = _BUILT.get(room_id)
        if hold and hit is not None and last is not None and time.time() < last[0] + _rebuild_gap(last[1]):
            _tell_after(room_id, last[0] + _rebuild_gap(last[1]) - time.time())
            return _names_now(room_id, hit[1])      # #484: built a moment ago; the next read builds
        _BUILDING.add(room_id)
        if shown:
            _ASKED[room_id] = time.monotonic()
        if hit is None:
            progress.set_progress("thread:" + room_id, "Reading conversations")
    # The room as it is now (P417): the caller goes on with it while the build
    # runs, and a room poll pops its messages (a delta) or cuts them to a
    # window: an index built from that filed no card in a thread, and the
    # chat drew a thread's cards in the main chat, the Inbox landing there.
    msgs = room.get("messages") or []
    room = {**room, "messages": msgs if hasattr(msgs, "where") else msgs.copy()}

    def run():
        t0, made = time.time(), None
        try:
            made = build(room_id, _d.chatroom.read_once(room), show_progress=hit is None,
                         **({"opening": True} if opening else {}))
            with _LOCK:
                _KEPT_FROM[room_id] = max(t0, _KEPT_FROM.get(room_id, 0.0))     # later when it waited for a turn
        except Exception as e:      # noqa: BLE001 — the next poll tries again
            _log(f"{room_id}: not threaded: {e!r}")
        finally:
            progress.clear("thread:" + room_id)
            with _LOCK:
                _BUILDING.discard(room_id)
                _ASKED.pop(room_id, None)
                # Its work alone: its turn waited for and its standing aside
                # must not put off the next build, and a new message (ED-523).
                took = time.time() - t0
                _BUILT[room_id] = (time.time(), min(took, _num(made.get("took"))) if made else took)
                _QUICK.pop(room_id, None)
                now = _INDEX.get(room_id)
            if now is not None and now is not hit:
                changes.note("said", room_id)
    threading.Thread(target=run, name=f"threads-{room_id}", daemon=True).start()
    return _names_now(room_id, hit[1]) if hit is not None else None


# ---------------------------------------------------------------------------
# What the pages are sent
# ---------------------------------------------------------------------------

def _meta(th: dict) -> dict:
    out = {k: th.get(k) for k in ("id", "root", "title", "points", "task", "replies", "workCount", "workLastMid", "rootWho", "who", "whoLabels",
                                   "lastAt", "lastMid", "lastWho", "unread", "state", "openQuestions",
                                   "updatedAt", "openPoints", "chosen", "autoTitle", "named", "made")}
    out["archived"] = th.get("archived") or 0
    if th.get("slack"):
        out["slack"] = th["slack"]      # #434: the chat draws a row's answers under it
    if th["id"] == "team:activity":
        # Hub notes and reports do not ring the unread bell. A PO reply in
        # this shared thread still has a visible, message-specific signal.
        out.update(unread=th.get("poUnread", 0), lastAt=th.get("lastPoAt") or out["lastAt"],
                   lastMid=th.get("lastPoMid") or out["lastMid"], lastWho="po" if th.get("lastPoAt") else out["lastWho"])
    return out


def _turn(idx: dict, mid: str, tid: str = "") -> dict:
    r = idx["by_mid"][mid]
    out = {**r["turn"], "mid": mid}
    if mid == idx.get("openMid"):
        out["open"] = True      # #402: the turn may still run (the live line)
    parts = (idx.get("split") or {}).get(mid)
    if parts:
        # Answers to points in several places: here only its part (#379).
        here = tid if tid in parts else ("" if not tid and "" in parts else None)
        if here is not None:
            out["text"] = parts[here]
    # A thread's first message is what it is about, never folded into its
    # work log (#265: a thread started on a PO note opened as a closed row).
    root = (idx["threads"].get(tid) or {}).get("root") or (tid[2:] if tid.startswith("m:") else "")
    if tid and tid != "team:activity" and mid in idx.get("work", ()) and mid != root:
        out["workLog"] = True
    thr = [t for t in idx["parent"].get(mid) or [] if t != "team:activity"]
    if thr:
        out["thr"] = thr
        made = next((t for t in thr if (idx["threads"].get(t) or {}).get("made")), "")
        if made and not tid:
            # #452: in the main chat, the first message moved into a thread
            # made afterwards is drawn as one quiet line (session.html).
            th = idx["threads"][made]
            out["moved"] = {"thread": made, "n": th["made"].get("n") or len(th["members"]),
                            "at": th["made"].get("at") or 0, "undoFor": MADE_UNDO_S}
    if mid in idx["also"]:
        out["inThr"] = idx["also"][mid]
    tids = idx["of"].get(mid) or []
    here = tid or idx["also"].get(mid) or ""
    if here and len(tids) > 1 and not parts:
        out["alsoIn"] = [t for t in tids if t != here]
    return out


LINK_ABOVE = 20                 # a link's window: entries above its balloon
LINK_BELOW = 40                 # … and below it; nearer the end, to the end


def _span(idx: dict, seq: list[str], n: int, upto: str = "", before: str = "",
          frm: str = "", after: str = "", to: str = "", upto_ts: float = 0.0) -> tuple[int, int]:
    """Which of ``seq`` (balloon ids in order) a page shows, as [start, end):
    the last ``n``; ``before``: the ``n`` before that balloon (a page further
    up, as the reader scrolls); ``after``: the ``n`` after it (further down,
    in a window that does not reach the end); ``frm``: from that balloon to
    the end, or to ``to`` (the poll of a page that holds what is above it,
    or of a window); ``upto``: a window around a balloon a link lands on.
    Never more than CHANNEL_LIMIT: from a balloon older than that, the
    window starts at it (#247 review 4). A balloon no longer in ``seq``
    (moved into a thread) is placed by its time, and so is a room message
    (a card, a PO's message: the page puts it among the turns), whose time
    is ``upto_ts`` (#262)."""
    def at(mid: str, past: bool = False) -> int | None:
        try:
            return seq.index(mid) + past
        except ValueError:
            r = idx["by_mid"].get(mid)
            if r is None:
                return None
            ts = r["ts"] or 0
            return next((i for i, m in enumerate(seq) if (idx["by_mid"][m]["ts"] or 0) >= ts), len(seq))
    n = max(1, min(int(n or CHANNEL_MAX), CHANNEL_LIMIT))
    if before:
        end = at(before)
        if end is not None:
            return max(0, end - n), end
    if after:
        start = at(after, past=True)
        if start is not None:
            return start, min(len(seq), start + n)
    if frm:
        start = at(frm)
        if start is not None:
            end = at(to, past=True) if to else None
            end = len(seq) if end is None else max(start, end)
            return start, min(end, start + CHANNEL_LIMIT)
    if upto and (upto in idx["by_mid"] or upto_ts):
        i = at(upto) if upto in idx["by_mid"] else \
            next((k for k, m in enumerate(seq) if (idx["by_mid"][m]["ts"] or 0) >= upto_ts), len(seq))
        if i is not None:
            start = max(0, i - LINK_ABOVE)
            end = max(start + n, i + 1 + LINK_BELOW)
            return start, (len(seq) if end + LINK_BELOW >= len(seq) else end)
    return max(0, len(seq) - n), len(seq)


def _own(idx: dict, mid: str) -> str:
    """A step's reply (#402: a link, a search or a held page that names a
    mid-turn line lands on the message it is folded into); any other as is."""
    return (idx.get("stepOf") or {}).get(mid, mid) if mid else mid


def _replied(idx: dict, archived: bool = False) -> set[str]:
    """The threads with replies (#304: what the Threads filter shows and
    counts): more than their first balloon, or one the person started
    (#367), Team activity aside; a put-away one (#319) only with ``archived``."""
    return {tid for tid, t in idx["threads"].items()
            if tid != "team:activity" and (len(t.get("members") or []) > 1 or t.get("chosen"))
            and bool(t.get("archived")) == archived}


def summary(room_id: str) -> dict | None:
    """What the left panel's project row needs of its PO chat's threads
    (#420): ``n``, how many the Threads filter lists (:func:`_replied`), and
    ``sig``, the index's, so the page reads the list again only when it
    changed. Read from the index held, never building one: None while the
    chat has none."""
    with _LOCK:
        held = _INDEX.get(room_id or "")
    if not held:
        return None
    idx = held[1]
    return {"n": len(_replied(idx)), "sig": _sig_text(idx)}


def _listed(idx: dict, tids) -> list[dict]:
    """Threads as the Threads list shows them (#319): latest message first."""
    return sorted((_meta(idx["threads"][t]) for t in tids),
                  key=lambda m: (m.get("updatedAt") or 0, m["id"]), reverse=True)


FILE_THREADS = 5                # the PO chat's threads the file view's chooser lists (#414)


class NotRead(Exception):
    """The chat's threads are not read yet, or not since a thread asked for changed."""


def _place_now(idx: dict, side: dict, tid: str) -> str:
    """What an index and the record as it is now say of a thread: "live",
    "closed" (put away, nothing after it), "gone" (deleted, nothing after
    it), or "" for one the index does not know: of a current index that is
    gone, of an older one it may be new."""
    if _deleted_since(idx, tid, side["deleted"].get(tid)):
        return "gone"
    put, th = _num(side["archived"].get(tid)), idx["threads"].get(tid)
    if th is not None:
        return "closed" if put and _num(th.get("updatedAt")) <= put else "live"
    r = idx["by_mid"].get(tid[2:]) if tid.startswith("m:") else None
    if r is None:
        return ""
    if put and _num(r.get("ts")) <= put:
        return "closed"
    return "" if tid[2:] in idx.get("hidden", ()) else "live"


def _places_index(room_id: str, room: dict, asked: list[str], wait_s: float) -> dict:
    """The index :func:`file_places` answers from without waiting for a build
    (ED-523): the last one, a new one started behind it, when each thread
    asked for is live by it. Else a newer one is waited for, ``wait_s`` at
    most: a message since may have opened a closed thread again. With none by
    then, the last one still says closed or gone where the record does (true
    when it was read; the page says so, and the main chat stands in).
    :class:`NotRead` for a thread it does not know, or a chat never read, and
    at once for one that is gone or cannot be read."""
    since = time.time()
    end = since + wait_s
    while True:
        idx = ready(room_id, room, hold=False)
        said = set()
        if idx is not None:
            side = load_side(room_id)
            said = {_place_now(idx, side, t) for t in asked}
            if said <= {"live"}:
                return idx
        now = index_after(room_id, since, min(0.2, max(0.0, end - time.time())))
        if now is not None:
            return now
        # Neither of the two above waits for a chat that cannot be read.
        room = _d.chatroom.get_room(room_id)
        try:
            if room is None or not _signature(room_id, room, _led_sig(room_id)):
                raise NotRead(room_id)
        except Exception as e:      # noqa: BLE001 — logged by ready()
            raise NotRead(room_id) from e
        if time.time() >= end:
            if idx is None or "" in said:
                raise NotRead(room_id)
            return idx


def file_places(room_id: str, room: dict | None, asked=(), n: int = FILE_THREADS,
                wait_s: float | None = None) -> dict | None:
    """The threads a comment made in the file view may go to (#414, the
    CEO's P444): ``listed``, the chat's live threads as the Threads list
    shows them (latest message first, so the one used last leads), at most
    ``n``; ``asked``, for each thread id in ``asked`` (the one the file was
    opened from, the one the tray last sent to): its meta while it is live
    (a thread started on a balloon and not written in yet too, as
    :func:`thread_view` opens it), else ``{"gone": "closed", "title"}``
    (put away) or ``{"gone": "gone"}`` (deleted, or never one). None for a chat that
    is not threaded or cannot be read. ``wait_s``: answered from the last
    index, waiting no longer than that for a newer one (:func:`_places_index`);
    None builds the current one, however long it takes."""
    if not is_threaded(room_id):
        return None
    asked = [t for t in dict.fromkeys(str(t or "") for t in asked) if t and t != "team:activity"]
    if wait_s is not None and room is not None:
        idx = _places_index(room_id, room, asked, wait_s)
    else:
        idx = build(room_id, room, show_progress=False)
    if idx is None:
        return None
    idx = _names_now(room_id, idx) or idx
    names = None
    out: dict = {}
    side = load_side(room_id)
    for tid in asked:
        th, at = idx["threads"].get(tid), _place_now(idx, side, tid)
        if at == "closed":
            out[tid] = {"gone": "closed", "title": (th or {}).get("title") or ""}
        elif at == "gone":
            out[tid] = {"gone": "gone"}
        elif th is not None:
            out[tid] = _meta(th)
        elif tid.startswith("m:") and tid[2:] in idx["by_mid"] and tid[2:] not in idx.get("hidden", ()):
            r = idx["by_mid"][tid[2:]]
            if names is None:
                names = load_side(room_id).get("names") or {}
            out[tid] = {"id": tid, "root": r["mid"], "title": names.get(tid) or _words(r["turn"].get("text") or "") or "Thread",
                        "points": [], "updatedAt": r["ts"], "new": True}
        else:
            out[tid] = {"gone": "gone"}
    listed = [m for m in _listed(idx, _replied(idx)) if _place_now(idx, side, m["id"]) == "live"]
    return {"listed": listed[:max(0, n)], "asked": out}


def _unread(th: dict) -> bool:
    """A thread with replies not seen that rings the bell (not a put-away one)."""
    return th["id"] != "team:activity" and bool(th.get("unread")) and not th.get("archived")


def channel_view(room_id: str, room: dict, n: int = CHANNEL_MAX, upto: str = "",
                 before: str = "", frm: str = "", after: str = "", to: str = "",
                 watch_mids: list[str] | None = None, threads_only: bool = False) -> dict:
    """The channel: its last ``n`` entries (turns as /api/session gives
    them, each with its balloon id, ``thr`` on a parent, ``inThr`` on a reply
    also sent to the chat), the threads they show, and how many came before.
    ``threads_only`` (#304, the Threads filter): only the balloons of a
    thread with replies; a balloon nobody answered is a thread of its own, not one shown there.
    ``upto``: a balloon a link lands on; when the channel has it, as many
    more as reach it (``n`` says how many were sent). ``before`` / ``frm``:
    a page above the one held, or the held one from its first entry on
    (:func:`_span`); ``after`` / ``to``: a page below, the held one up to
    its last entry. ``after``: how many entries come after those sent (a
    window, not the newest). ``{pending: true}`` while the chat is first
    read."""
    idx = ready(room_id, room, shown=True)
    if idx is None:
        if not threads_only and not (upto or before or frm or after):
            return _quick_channel(room_id, room, n)
        return {"pending": True, "progress": progress.snapshot().get("thread:" + room_id)}
    ch = idx["channel"]
    step = upto if upto in (idx.get("stepOf") or {}) else ""
    upto, before, frm, after, to = (_own(idx, m) for m in (upto, before, frm, after, to))
    only = _replied(idx) if threads_only else None
    filter_tag = ":threads" if threads_only else ""
    if only is not None:
        # Threads: only the balloons of a thread with replies.
        ch = [mid for mid in ch if only.intersection(idx["parent"].get(mid) or [])
              or only.intersection(idx["of"].get(mid) or [])]
    # A link's message the transcripts do not hold: a room message the page
    # draws among the turns (a card, a PO's message), placed by its time
    # (#262: a link to a card opened an empty thread).
    upto_ts, upto_at = 0.0, ""
    if upto:
        if upto in idx["by_mid"]:
            upto_at = "balloon"
        else:
            m = _d.chatroom.message_by_id(room.get("messages"), upto)
            if m is not None:
                upto_ts, upto_at = _num(m.get("ts")) or 0.0, "room"
                if upto in (idx.get("cards") or {}):
                    upto_at = "thread"      # a card in a thread (#379): the page opens it there
    start, end = _span(idx, ch, n, upto, before, frm, after, to, upto_ts)
    shown = ch[start:end]
    # Just after a start, at the end of the chat: what was said since the index.
    newer = None
    if end == len(ch) and not (before or after or to or threads_only):
        newer = _newer(room_id, room, idx)
    tids = {t for m in shown for t in (idx["parent"].get(m) or [])}
    # A reply also in the chat names its thread ("replied to a thread: …").
    tids |= {t for m in shown if m in idx["also"] for t in idx["of"].get(m) or []}
    sig = _sig_text(idx) + filter_tag
    out = {"sig": sig, "latestMid": ch[-1] if ch else "",
           "progress": progress.snapshot().get("thread:" + room_id),
           "items": [_turn(idx, m) for m in shown],
           "threads": {t: _meta(idx["threads"][t]) for t in tids if t in idx["threads"]},
           "before": start, "after": len(ch) - end, "n": len(shown), "balloons": len(idx["recs"]),
           "channel": len(ch), "sendMids": idx.get("sendMids") or [],
           # The question cards in a thread (#379): the page leaves them out
           # of the chat, and a link to one opens its thread.
           "cardThreads": dict(idx.get("cards") or {}),
           # #431: the Slack items of a thread: the root carries its thread
           # line, a reply is only its mark in the chat (the thread holds it).
           "slackRows": dict(idx.get("slackRows") or {})}
    for t in {(v.get("thr") or [v.get("inThr")])[0] for v in out["slackRows"].values()}:
        if t in idx["threads"]:
            out["threads"][t] = _meta(idx["threads"][t])
    # Check every send the open page is awaiting, independently of the newest
    # room event. Another thread can advance after the answer and before a poll.
    watched = []
    for send_mid in dict.fromkeys((watch_mids or [])[:24]):
        sent = idx["by_mid"].get(send_mid)
        if not sent or sent.get("role") != "user":
            continue
        for tid in idx["of"].get(send_mid) or []:
            if tid == "team:activity" or tid not in idx["threads"]:
                continue
            members = idx["threads"][tid]["members"]
            try:
                tail = members[members.index(send_mid) + 1:]
            except ValueError:
                continue
            reply = next((m for m in reversed(tail) if idx["by_mid"][m].get("role") != "user"), "")
            if reply:
                turn = _turn(idx, reply, tid)
                turn["inThr"] = tid
                watched.append({"send": send_mid, "thread": tid, "mid": reply, "turn": turn})
    out["watchedReplies"] = watched
    # The channel excludes replies kept only in threads. Its latestMid cannot
    # tell a page that one of those replies arrived (#269). A work-log entry
    # kept in its thread (a task report, a PO note to the team) is a count
    # on the thread's line, never a row of the chat: not one it can miss
    # (#273: the page reread the chat for one every minute).
    work = idx.get("work") or ()
    newest = max((r for r in idx["recs"] if r["mid"] not in work or _in_channel(idx, r["mid"])),
                 key=lambda r: r["ts"], default=None)
    if newest:
        out["latestAnyMid"] = newest["mid"]
        out["latestAnyThread"] = next((t for t in reversed(idx["of"].get(newest["mid"]) or [])
                                       if t != "team:activity"), "")
        out["latestAnyRole"] = newest.get("role", "")
        out["latestAnyAt"] = newest["ts"]
    if upto:
        out["uptoAt"] = upto_at     # "balloon", "room" (a room message), "" (not in this chat)
        if step:
            out["uptoStep"] = {"mid": step, "owner": upto}     # #402: its steps open on it
    if newer:
        _add_newer(out, *newer, upto)
    if before or after:
        return out      # a page above or below: the rest the reader holds already
    out["activity"] = _meta(idx["threads"]["team:activity"]) if "team:activity" in idx["threads"] else None
    out["unreadThreads"] = sorted((_meta(t) for t in idx["threads"].values()
                                   if _unread(t) and (only is None or t["id"] in only)),
                                  key=lambda t: t.get("lastAt") or 0, reverse=True)
    # The chat's filter pills (#304) count the whole chat, whatever it shows.
    out["threadCount"] = len(_replied(idx))
    out["unreadCount"] = sum(1 for t in idx["threads"].values() if _unread(t))
    if threads_only:
        # #319: the Threads filter is a list, latest message first, with
        # the put-away ones apart.
        out["threadList"] = _listed(idx, only)
        out["archivedThreads"] = _listed(idx, _replied(idx, archived=True))
    return out


QUICK_BYTES = 80_000       # a first page's balloons, before the threads are known


def _quick_read(room_id: str, room: dict, n: int, sids: list[str], live_stat: dict,
                since: float = 0.0) -> tuple[list[tuple[str, dict]], dict, str]:
    """The balloons :func:`_quick_channel` picks from, read of the transcripts
    themselves, newest written first (``since``: only those written after it):
    ``(mid, turn)`` in order, the mid-turn lines folded into a reply
    (turn_steps.fold's ``step_of``) and the one whose turn may still run."""
    stat = {sid: live_stat[sid] if sid in live_stat else points._session_stat(sid, ended=True) for sid in sids}
    per, held = [], 0
    for sid in sorted(sids, key=lambda s: -(stat[s] or [0, 0.0])[1]):
        if since and (stat[sid] or [0, 0.0])[1] < since:
            break
        if held >= n and per and stat[sid] and stat[sid][1] < min((f for f, _s, _e in per if f), default=0.0):
            break
        _d.hub_metrics.checkpoint()     # #485: a page that left stops this read
        entries = [(mid, t) for mid, t in _d.page_turn_ids(sid, _d.read_session_turns(sid) or [])]
        if entries:
            per.append((next((_d._turn_epoch(t.get("timestamp")) for _m, t in entries
                               if t.get("timestamp")), 0.0), sid, entries))
            held += sum(1 for _m, t in entries if t.get("role") != "user" or _told(t)[1] == "human")
    # A deleted thread's balloons (#319) stay out while the threads are read.
    try:
        side = load_side(room_id)
    except ValueError:
        side = _empty_side()
    gone = {m for rec in side["deleted"].values() for m in rec.get("mids") or []}
    # #402: mid-turn lines folded into their replies, as the index does.
    recs = [_rec(sid, mid, t) if t.get("interim") and t.get("role") != "user"
            else {"mid": mid, "sid": sid, "role": "user" if t.get("role") == "user" else "agent", "turn": t}
            for _f, sid, entries in sorted(per, key=lambda x: (x[0], x[1])) for mid, t in entries
            if not t.get("hidden")]
    recs, step_of, open_mid = turn_steps.fold(recs, current_session(room), turn_steps.chosen_mids(side))
    shown = [(r["mid"], {**r["turn"], "open": True} if r["mid"] == open_mid else r["turn"]) for r in recs
             if (r["turn"].get("role") != "user" or _told(r["turn"])[1] == "human") and r["mid"] not in gone]
    return shown, step_of, open_mid


def _quick_items(shown: list[tuple[str, dict]], n: int) -> list[dict]:
    """The newest ``n`` of ``shown`` as a page gets them, QUICK_BYTES at most."""
    items, size = [], 0
    for mid, t in reversed(shown[-n:] if n else []):
        item = {**t, "mid": mid}
        size += len(json.dumps(item))
        if items and size > QUICK_BYTES:
            break
        items.append(item)
    items.reverse()
    return items


def _newer(room_id: str, room: dict, idx: dict) -> tuple[list[dict], dict, str] | None:
    """What was said after ``idx``, for a chat shown by an index an earlier hub
    saved (ED-523): its build takes seconds to a minute then, and with no
    index at all the page had the newest messages at once
    (:func:`_quick_channel`, whose reading and limits these are). After that
    build only what was said until it ended, till the next one: in a chat
    always busy a thread's messages would else show here first for good
    (review 6). Only messages later than all the index holds, so each goes at the
    end. ``(items, step_of, open_mid)``; None when there are none."""
    with _LOCK:
        mark = _SAVED.get(room_id)
        if mark is None:
            return None
        hit = _NEWER.get(room_id)
    try:
        live_stat = {sid: points._session_stat(sid) for sid in sorted(_live_sessions(room))}
        key = (idx["sig"], mark, tuple((sid, tuple(st or ())) for sid, st in live_stat.items()))
        if hit is not None and hit[0] == key:
            return hit[1]
        last = max((_num(r.get("ts")) for r in idx["recs"]), default=0.0)
        shown, step_of, open_mid = _quick_read(room_id, room, CHANNEL_MAX, _sessions(room, points.load(room_id, shared=True)),
                                               live_stat, last)
    except (OSError, ValueError) as e:      # the page shows what the index holds
        _log(f"{room_id}: its newest messages not read: {e!r}")
        return None
    held, steps = idx["by_mid"], idx.get("stepOf") or {}
    until = float("inf") if mark is True else mark
    items = _quick_items([(mid, t) for mid, t in shown if mid not in held and mid not in steps
                          and last < _d._turn_epoch(t.get("timestamp")) <= until], CHANNEL_MAX)
    out = (items, step_of, open_mid) if items else None
    with _LOCK:
        _NEWER[room_id] = (key, out)
    return out


def _add_newer(out: dict, items: list[dict], step_of: dict, open_mid: str, upto: str = "") -> None:
    """:func:`_newer`'s messages at the end of a channel view, as the next
    build puts them there, their threads aside. A mid-turn line the view shows
    that is a step of one of them by now is only that (#402)."""
    new = {t["mid"] for t in items}
    kept = [t for t in out["items"] if step_of.get(t["mid"]) not in new]
    gone = len(out["items"]) - len(kept)
    for t in kept:
        if t["mid"] != open_mid:
            t.pop("open", None)     # its turn went on (_turn's own copy)
    last = items[-1]
    # Copies: the caller writes into what it gets, never into the memo.
    out.update(items=kept + [{**t} for t in items], n=out["n"] - gone + len(items),
               balloons=out["balloons"] - gone + len(items), channel=out["channel"] - gone + len(items),
               latestMid=last["mid"], latestAnyMid=last["mid"], latestAnyThread="",
               latestAnyRole="user" if last.get("role") == "user" else "agent",
               latestAnyAt=_d._turn_epoch(last.get("timestamp")))
    if upto in new:
        out["uptoAt"] = "balloon"       # a link to one of them


def _quick_channel(room_id: str, room: dict, n: int) -> dict:
    """The channel's first page while the chat is first read (a hub just
    started, #247: ~3 s for a 10 MB chat): its newest ``n`` balloons as the
    transcripts hold them, hub traffic left out, no threads yet. Its polls
    are pending until the build is done; the view then comes whole (a delta
    of this one): replies move into their threads. The sessions are read
    newest written first, and no further once those left ended before the
    ones read began (a PO chat rotated many times: ~10 s with no turn cache
    for all of them); ``before`` then counts the sessions read only."""
    led = points.load(room_id, shared=True)
    sids = _sessions(room, led)
    live = _live_sessions(room)
    # #484: asked on each poll while a big chat is first read (30 s after a
    # restart): the sessions its agents left are looked at as ended (no Codex
    # folder globbed for each), and the page is made again only when a live
    # session or the chat changed.
    live_stat = {sid: points._session_stat(sid) for sid in sorted(live)}
    key = (n, len(sids), len(room.get("messages") or []),
           tuple((sid, tuple(st or ())) for sid, st in live_stat.items()))
    with _LOCK:
        hit = _QUICK.get(room_id)
        if hit is not None and hit[0] == key and time.time() - hit[2] < QUICK_FRESH_S:
            return {**hit[1], "progress": progress.snapshot().get("thread:" + room_id)}
    shown, _step_of, _open = _quick_read(room_id, room, n, sids, live_stat)
    items = _quick_items(shown, n)
    start = len(shown) - len(items)
    out = {"sig": "quick:" + str(len(shown)), "quick": True,
           "latestMid": shown[-1][0] if shown else "",
           "progress": progress.snapshot().get("thread:" + room_id),
           "items": items, "threads": {}, "sendMids": [],
           "before": start, "n": len(shown) - start, "balloons": len(shown), "channel": len(shown),
           "activity": None, "unreadThreads": []}
    with _LOCK:
        _QUICK[room_id] = (key, out, time.time())
    return {**out}      # the handler writes into what it gets (hubRows ...): not into the memo


def thread_view(room_id: str, room: dict, tid: str = "", mid: str = "", n: int = 0,
                before: str = "", frm: str = "", upto: str = "", after: str = "", to: str = "") -> dict:
    """One thread: its meta and its balloons in order (``alsoIn`` on one that
    is in other threads too); with ``n``, its last ``n`` and how many came
    before (``before`` / ``frm`` / ``upto`` as for the channel). ``mid``
    instead of ``tid``: the thread that balloon is in (its newest), or a new
    one it would start (``m:<mid>``) when it is in none. ``{pending: true}``
    while the chat is first read; ``{error}`` for a thread it does not have."""
    idx = ready(room_id, room, shown=True)
    if idx is None:
        return {"pending": True, "progress": progress.snapshot().get("thread:" + room_id)}
    step = next((m for m in (upto, mid) if m in (idx.get("stepOf") or {})), "")
    mid, upto, before, frm, after, to = (_own(idx, m) for m in (mid, upto, before, frm, after, to))
    if not tid and mid:
        # Team activity is the chat's own traffic, not a thread (#234): a
        # balloon of it starts a thread of its own.
        tids = [t for t in idx["of"].get(mid) or [] if t != "team:activity"]
        tid = tids[-1] if tids else ("m:" + mid if mid in idx["by_mid"] else "")
        upto = upto or mid
    th = idx["threads"].get(tid)
    if th is None and tid.startswith("m:") and tid[2:] in idx["by_mid"]:
        # A thread started on a balloon from its menu: its parent alone so far.
        r = idx["by_mid"][tid[2:]]
        auto = _words(r["turn"].get("text") or "") or "Thread"
        name = (load_side(room_id).get("names") or {}).get(tid) or ""
        meta = {"id": tid, "root": r["mid"], "title": name or auto, "autoTitle": auto, "named": bool(name),
                "points": [], "task": "", "replies": 0, "who": [], "lastAt": r["ts"], "lastWho": "",
                "unread": 0, "state": "", "new": True}
        return {"sig": _sig_text(idx), "latestMid": r["mid"],
                "progress": progress.snapshot().get("thread:" + room_id),
                "thread": meta, "items": [_turn(idx, r["mid"], tid)], "before": 0}
    if th is None:
        return {"error": "no_such_thread"}
    members = [m for m in th["members"] if m in idx["by_mid"]]
    # A link to one of its question cards (#379), a room message: the window
    # around it is placed by its time, as the channel's is (#262).
    upto_ts = 0.0
    if upto and upto not in idx["by_mid"] and upto in (th.get("cards") or ()):
        m = _d.chatroom.message_by_id(room.get("messages"), upto)
        upto_ts = (_num(m.get("ts")) or 0.0) if m is not None else 0.0
    start, end = _span(idx, members, n, upto, before, frm, after, to, upto_ts) if n else (0, len(members))
    out = {"sig": _sig_text(idx), "latestMid": members[-1] if members else "",
           "progress": progress.snapshot().get("thread:" + room_id),
           "thread": _meta(th), "items": [_turn(idx, m, tid) for m in members[start:end]],
           "before": start, "after": len(members) - end}
    if step and upto in members:
        out["uptoStep"] = {"mid": step, "owner": upto}     # #402: its steps open on it
    # Its question cards (#379): room messages the page draws among its
    # balloons by their time, as the channel does with its own.
    mine = set(th.get("cards") or ()) | set(th.get("slack") or ())     # #431: its Slack items
    if mine:
        # #451: the notes under an issue's card (issues.py) are in its thread.
        rooms = _d.chatroom
        out["hubRows"] = rooms.messages_where(
            room.get("messages"),
            lambda m: m.get("id") in mine or (m.get("issueOf") in mine and m.get("kind") == "notice"),
            f"""({rooms.ROWS_NOTICES} AND instr(body, '"issueOf":')) OR {rooms.ROWS_IDS}""",
            (json.dumps(sorted(mine)),))
    return out


def unread_threads(room_id: str, room: dict) -> list[dict] | None:
    """Needs you's Threads: the threads with replies not seen, newest first.
    None while the chat is first read."""
    idx = ready(room_id, room)
    if idx is None:
        return None
    out = [_meta(th) for th in idx["threads"].values() if _unread(th)]
    out.sort(key=lambda t: (t["lastAt"] or 0, t["id"]), reverse=True)
    return out


def search_balloons(room_id: str, room: dict, groups: list[list[str]], limit: int = 20) -> dict | None:
    """Quick-search the cached PO/CEO balloons and their thread answers.

    ``ready`` starts one background incremental build on a cache miss; a
    caller can retry while it is pending without blocking the search box.
    """
    idx = ready(room_id, room)
    if idx is None:
        return None
    from global_search import snippet, terms_of, text_matches

    terms = terms_of(groups)
    hits = []
    tids = set()
    direct_answers = []
    for r in idx["recs"]:
        if _who(r) not in ("you", "po") or r["mid"] in idx.get("hidden", ()):
            continue
        # #402: a reply's folded steps are searched too; a hit on one lands
        # on it (the hub opens its reply's steps).
        for msg_id, line, at in [(r["mid"], r["turn"].get("text") or "", r["ts"])] + [
                (st["mid"], st.get("text") or "", _d._turn_epoch(st.get("timestamp")) or r["ts"])
                for st in r["turn"].get("steps") or []]:
            if not text_matches(line, groups):
                continue
            homes = [t for t in idx["of"].get(r["mid"], ()) if t != "team:activity"]
            tids.update(homes)
            if msg_id == r["mid"] and _who(r) == "po" and r["mid"] not in idx["work"] and homes:
                direct_answers.append((r["ts"], homes[-1], idx["threads"][homes[-1]], r))
            hits.append(_hit(room_id, idx, r, msg_id, line, at, homes, terms, snippet))
    hits.sort(key=lambda h: -h["ts"])
    return _search_answer(idx, hits, tids, direct_answers, terms, snippet, limit, room_id)


def _hit(room_id, idx, r, msg_id, line, at, homes, terms, snippet) -> dict:
    return {"roomId": room_id, "msgId": msg_id, "ts": at,
            "fromLabel": "PO" if _who(r) == "po" else _d.operator_name(),
            "snippet": snippet(line, terms), "thread": homes[-1] if homes else "",
            "threadTitle": idx["threads"][homes[-1]].get("title") or "" if homes else "",
            "threadNamed": bool(homes) and bool(idx["threads"][homes[-1]].get("named"))}


def _search_answer(idx, hits, tids, direct_answers, terms, snippet, limit, room_id) -> dict:
    answers = []
    for tid in tids:
        th = idx["threads"].get(tid)
        if not th:
            continue
        # A point's answers in the main chat (#367) are not its entry's members.
        for mid in reversed(th["members"] + (idx.get("answered") or {}).get(tid, [])):
            r = idx["by_mid"].get(mid)
            if r and _who(r) == "po" and mid not in idx["work"]:
                answers.append((r["ts"], tid, th, r))
                break
    latest = None
    if direct_answers or answers:
        at, tid, th, r = max(direct_answers or answers, key=lambda a: a[0])
        latest = {"roomId": room_id, "msgId": r["mid"], "ts": at,
                  "thread": tid, "threadTitle": th.get("title") or "", "threadNamed": bool(th.get("named")),
                  "task": th.get("task") or "", "state": th.get("state") or "",
                  "snippet": snippet(r["turn"].get("text") or "", terms),
                  "threads": len(tids)}
    return {"messages": hits[:limit], "count": len(hits), "latest": latest}


def _sig_text(idx: dict) -> str:
    return str(abs(hash(repr(idx["sig"]))))


# ---------------------------------------------------------------------------
# What the person does
# ---------------------------------------------------------------------------

def mark_seen(room_id: str, tid: str, ts: float | None = None) -> bool:
    """The person opened a thread: its replies up to ``ts`` (now) are read."""
    if not tid or len(tid) > 300:
        return False
    now = time.time()
    ts = now if ts is None else float(ts)
    if not math.isfinite(ts) or ts > now + SEEN_AHEAD_S:
        raise ValueError(f"not a time it could have been seen: {ts!r}")
    with _LOCK:
        side = load_side(room_id)
        if _num(side["seen"].get(tid)) >= ts:
            return False
        side["seen"][tid] = ts
        _save_side(room_id, side)
    return True


MANY_MAX = 2000                 # threads one archive / restore / delete names, at most


def _tids(tids) -> list[str]:
    out = [t for t in dict.fromkeys(tids or []) if isinstance(t, str) and 0 < len(t) <= 300
           and t != "team:activity"]
    if len(out) > MANY_MAX:
        raise ValueError(f"at most {MANY_MAX} threads at once")
    return out


def archive(room_id: str, tids, now: float | None = None) -> list[str]:
    """Put threads away (#319): out of the lists and the channel until a
    message comes to one (it is then back by itself). Returns those put
    away now."""
    tids, now = _tids(tids), time.time() if now is None else now
    with _LOCK:
        side = load_side(room_id)
        done = [t for t in tids if _num(side["archived"].get(t)) < now]
        for t in done:
            side["archived"][t] = now
        if done:
            _save_side(room_id, side)
    return done


def restore(room_id: str, tids) -> list[str]:
    """Back from put away (#319, Restore and Undo)."""
    tids = _tids(tids)
    with _LOCK:
        side = load_side(room_id)
        done = [t for t in tids if side["archived"].pop(t, None) is not None]
        if done:
            _save_side(room_id, side)
    return done


def delete(room_id: str, room: dict | None, tids, now: float | None = None) -> list[str]:
    """Delete threads (#319): their balloons up to now leave the lists and
    the channel for good. The transcripts and the points ledger are kept
    as they are: only the record says what is gone. Returns those the chat
    has (and so deleted)."""
    tids, now = _tids(tids), time.time() if now is None else now
    idx = build(room_id, room) if tids else None
    if idx is None:
        return []
    with _LOCK:
        side = load_side(room_id)
        done = []
        for t in tids:
            th = idx["threads"].get(t)
            if th is None:
                continue
            old = side["deleted"].get(t) or {}
            side["deleted"][t] = {"at": max(now, _num(old.get("at"))),
                                  "mids": list(dict.fromkeys((old.get("mids") or []) + th["members"]))}
            side["archived"].pop(t, None)
            # Its name goes with it (issue 51 review 1): a later message that
            # starts it again starts a thread of its own, named by its words.
            side["names"].pop(t, None)
            done.append(t)
        if done:
            _save_side(room_id, side)
    return done


def can_name(idx: dict, tid: str) -> bool:
    """A thread of this index the person can name: one it has (not Team
    activity, not one deleted), or one started on a balloon from its menu
    and not written in yet (``m:<mid>``, a balloon still shown)."""
    if not tid or tid == "team:activity":
        return False
    if tid in idx["threads"]:
        return True
    mid = tid[2:] if tid.startswith("m:") else ""
    return bool(mid) and mid in idx["by_mid"] and mid not in idx.get("hidden", ())


def _deleted_since(idx: dict, tid: str, rec: dict | None) -> bool:
    """The thread ``tid`` as ``idx`` has it is gone by the delete ``rec``
    (written after ``idx`` was built): none of its balloons outlives it, as
    :func:`_drop_deleted` would drop them."""
    if not rec:
        return False
    at, mids = _num(rec.get("at")), set(rec.get("mids") or [])
    th = idx["threads"].get(tid)
    members = th["members"] if th is not None else [tid[2:]]
    return all(m in mids or ((idx["by_mid"].get(m) or {}).get("ts") or 0) <= at for m in members)


def rename(room_id: str, tid: str, name: str, room: dict | None = None) -> str:
    """The person names a thread (issue 51): kept in the chat's record, the
    messages untouched. An empty name is its automatic title again. Returns
    the name kept ("" for the automatic title). Agents have no way to call it.
    ``KeyError`` for a thread the chat does not have, ``TypeError`` for a
    name that is not text."""
    if not isinstance(name, str):
        raise TypeError("a thread's name is text")
    if not tid or len(tid) > 300:
        raise KeyError(f"no thread {tid!r} to name")
    # The chat as it is now (its kept index when nothing changed), as a
    # delete reads it: a thread deleted a moment ago is not one any more.
    idx = build(room_id, room)
    if idx is None or not can_name(idx, tid):
        raise KeyError(f"no thread {tid!r} to name")
    name = clean_name(name)
    with _LOCK:
        side = load_side(room_id)
        if _deleted_since(idx, tid, side["deleted"].get(tid)):
            # Deleted while this was on its way (review 2): its name is not
            # kept for the thread a later message would start.
            raise KeyError(f"thread {tid!r} was deleted")
        if side["names"].get(tid) != name:
            side["names"][tid] = name
            _save_side(room_id, side)
    return name


def thread_points(room_id: str, room: dict, tid: str) -> list[str]:
    """The points of a thread, oldest first ([] for a thread with none, or
    one not known). Never waits for a chat's first read: a send does not."""
    idx = ready(room_id, room)
    th = idx["threads"].get(tid) if idx else None
    if th:
        return list(th["points"])
    return [tid] if re.fullmatch(points.POINT_ID, tid or "") else []


def reply_text(room_id: str, room: dict, tid: str, text: str) -> str:
    """A reply typed in a thread's box as the PO receives it: ``Re Pn:``
    before it, Pn the thread's latest point, so the PO knows the thread and
    the hub links the answer to it. A thread without a point (a task's, or one
    started on a balloon) is sent as it is: the page writes the parent's link
    above it. A text that already says ``Re`` is left as it is, and so is one
    a prefix would change the meaning of: a bare acknowledgement ("ok",
    "thanks" acknowledge the answer; with ``Re Pn`` they would reopen the
    point), a slash command, a hub-prefixed line."""
    body = (text or "").strip()
    if not body or points.re_ids(body) or points.is_bare_ack(body) or body.startswith("/"):
        return text
    if _d.hub_input_kind(body).get("kind") not in (None, "human"):
        return text
    pids = thread_points(room_id, room, tid)
    return f"Re {pids[-1]}: {body}" if pids else text


def note_send(room_id: str, tid: str, key: str, pids: list[str], also: bool, text: str,
              now: float | None = None, new: bool = False, name: str = "") -> None:
    """A reply sent from a thread's box, before it is delivered: the points
    it made are in that thread (a thread without a point gets one now), and
    the send itself is kept (#237), so its balloon is that thread's reply
    whatever it says (a ``Re Pn`` that makes no point, images, a quote):
    in the chat too only with ``also``. Its balloon is found by its key
    (:func:`confirmed`, the points it made), else by what it holds.

    ``new`` (#367): a message sent from the main box as a new thread
    (``tid`` empty): its balloon starts a thread the person chose, named
    ``name`` when one was given (issue 51; else its first words)."""
    if not tid and not new:
        return
    tid = tid or ""
    # Only the points it made are anchored there: a "Re P2" typed in P1's
    # box names a point with a thread of its own (#237 review 1).
    made = set(pids or [])
    if key:
        try:
            made &= {p["id"] for p in points.load(room_id).get("points") or [] if p.get("key") == key}
        except Exception:       # noqa: BLE001 — anchored as it names them
            pass
    with _LOCK:
        side = load_side(room_id)
        for pid in pids or []:
            if tid and pid in made and (not re.fullmatch(points.POINT_ID, tid) or pid != tid):
                side["anchors"][pid] = tid
        mine = _send_words(points.norm_text(points.strip_point_lines(
            _d.message_refs.strip_message_refs(text or "")))) if _d else \
            _send_words(points.norm_text(points.strip_point_lines(text or "")))
        side["sent"] = [a for a in side["sent"] if not (key and a.get("key") == key)]
        side["sent"].append({"thread": tid, "key": key, "at": time.time() if now is None else now,
                             "words": mine, "also": bool(also), "pids": list(pids or []),
                             **({"new": True} if new and not tid else {}),
                             **({"name": clean_name(name)} if new and not tid and clean_name(name) else {}),
                             "ev": _d.sends.evidence(text or "").keep() if _d else {}})
        _save_side(room_id, side)


def drop_send(room_id: str, key: str) -> None:
    """A send refused and not kept: its record goes (its next attempt makes it again)."""
    if not key:
        return
    with _LOCK:
        side = load_side(room_id)
        left = [a for a in side["sent"] if a.get("key") != key]
        if len(left) != len(side["sent"]):
            side["sent"] = left
            _save_side(room_id, side)


def confirmed(room_id: str, mids: dict) -> None:
    """The sends ``{key: balloon id}`` were found in the conversation
    (sends.sync): a thread's reply is paired with its balloon for good."""
    if not _ROOM_ID.fullmatch(room_id or "") or not mids:
        return
    with _LOCK:
        side = load_side(room_id)
        changed = False
        for a in side["sent"]:
            mid = mids.get(a.get("key") or "")
            if mid and a.get("mid") != mid:
                a["mid"] = mid
                changed = True
        if changed:
            _save_side(room_id, side)


def keep_notices(room_id: str, keys: dict) -> None:
    """The hub's notices about a card ``{balloon: {key, card}}`` (#379
    review 2): which card a "closed / reopened your question" line is about,
    for good, though the sends' record of it is pruned after a day and a
    reopen drops the ledger's key."""
    if not _ROOM_ID.fullmatch(room_id or "") or not keys:
        return
    with _LOCK:
        side = load_side(room_id)
        got = side.setdefault("notices", {})
        new = {m: {"key": v["key"], "card": v["card"]} for m, v in keys.items()
               if isinstance(m, str) and isinstance(v, dict) and got.get(m) != v}
        if new:
            got.update(new)
            _save_side(room_id, side)


def keep_placed(room_id: str, placed: dict, present=None) -> None:
    """The reports and hub lines put in a thread ``{balloon: thread}`` (#411
    review 1): they stay there though their task's title, spec or points
    change later. None is dropped while its balloon is in the transcript
    (review 3); past ``PLACED_KEEP`` entries, those of balloons ``present``
    no longer holds go."""
    if not _ROOM_ID.fullmatch(room_id or "") or not placed:
        return
    with _LOCK:
        side = load_side(room_id)
        got = side.setdefault("placed", {})
        new = {m: t for m, t in placed.items() if isinstance(m, str) and isinstance(t, str) and t
               and m not in got}
        if new:
            got.update(new)
            if len(got) > PLACED_KEEP and present is not None:
                side["placed"] = {m: t for m, t in got.items() if m in present}
            _save_side(room_id, side)


def forget(room_id: str | None = None) -> None:
    """Drop what is kept in memory (tests)."""
    with _LOCK:
        _PO_ROOMS[:] = [None, 0.0, frozenset()]
        if room_id is None:
            _BAL.clear()
            _INDEX.clear()
            _SIDE.clear()
            _SIDS.clear()
            _OLD.clear()
            _BUILT.clear()
            _QUICK.clear()
            _KEPT_FROM.clear()
            _NEWER.clear()
            _SAVED.clear()
        else:
            for d in (_INDEX, _SIDE, _SIDS, _OLD, _BUILT, _QUICK, _KEPT_FROM, _NEWER, _SAVED):
                d.pop(room_id, None)

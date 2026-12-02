"""A project's Slack channel (#431, GitHub issue 75, steps 0 and 1).

**Step 0.** A project's settings record its Slack channel by hand
(``slackChannel`` in its ``project.json``: id, name, link, workspace, when it
was set). Nothing here creates a channel or invites anyone. A project with no
channel is untouched: no read, no state, no line.

**Step 1.** Every ``slackPollMin`` minutes (a hub setting, default 5), and
when the project's PO wakes (at most once a minute), the hub reads the
channel through the person's own Claude Slack connector (:mod:`slack_reader`:
one short Haiku run, Slack read tools only, nothing ever posted):

* the channel's new top-level messages (from the last one seen; the first read
  starts where the channel was set),
* the replies in the threads of its recent messages (``slack_read_thread``),
* the comments on the canvases its messages link to: ``slack_read_canvas``
  lists the comment threads, and each comment thread read with
  ``slack_read_thread`` gives the commented line as its first message.

**Once only.** ``DASHBOARD_DIR/slack/<project id>.json`` keeps the channel,
the last message time, the keys of every item delivered (``m:<ts>``,
``r:<parent ts>:<ts>``, ``c:<conversation>:<thread ts>:<ts>``, 30 days), the
threads and canvases watched, the connector's state and the wake queue. The
room's own Slack lines carry their key too, and a key already in the room is
never posted again, so even a crash between posting and saving repeats nothing.

**Only hub posts (#434, P508).** Slack is only the transport between two
Ensemble hubs: people never read or write in Slack. The hub shows only
another hub's posts (their first line is a hub line) and the replies to them;
a plain message or reply a person typed in Slack, and a comment typed on a
canvas there, is marked seen and shown nowhere.

**In the PO chat.** Each post of another hub is a notice in the PO's room
(``noticeKind`` ``slack``) as from the person whose account that hub posts
with (its Slack author), with its hub and its link (for the PO's replyTo; the
page does not show it); ``outsideThread`` puts a reply in the PO thread of its
parent. The rows never name Slack (P510): "shared with you", "replied",
"commented on". What comes from the channel never wakes the PO (#434, P506):
the rows wait for the owner, and the PO posts only when the owner asks it to. The only ``[slack] …`` line
typed into an idle PO says what became of a post it made itself (not sent,
maybe sent); a stopped PO is not started (it is told when it runs again,
within a day).

**Sharing (#434, P506, P508).** The channel is for the owner's collaborator,
a person on another hub. The owner shares one message of the PO chat or one
file at a time (``share``, from the page: Share with <collaborator>), replies
to a row that came in (``reply``), comments on a line of a file that came in
(``comment``, from the file view), or asks the PO in words and the PO posts
exactly that (``post``, the PO's tool). Nothing is posted by itself. Every
post starts with the hub line. A copied file is in
``<Documents>/Shared/<hub>/``. Past
``BRAKE_POSTS`` posts in an hour the hub stops posting until the owner's
Resume (a safety net).

**Rule 5.** Nothing from Slack starts, stops or changes a task: this module
writes notices, nothing else. Slack text is flattened to
plain words, so a wake line can never be a slash command.

**Down.** No connector, not signed in, or a failed run: the channel's state
says so (the project's settings show it), the PO chat gets ONE line per
outage, and the hub tries again every ``RETRY_DOWN_S`` (30 min). When reads
work again, one line says so; nothing is missed (the next read starts at the
last message seen).

**Read in part.** A thread, comment thread or canvas that cannot be read
(other than one that is gone), or a channel or thread answer cut short with
no cursor: the state is ``partial`` with what
was not read, the PO chat gets one line, and the read is tried again each time.

**Nothing skipped.** The channel is read on with each answer's cursor, up to
``MAX_PAGES`` pages per read, and from where the last read stopped after that
(``page``). A thread (comment thread) is read the same way: one longer than
``MAX_PAGES`` pages goes on at the next read from the cursor this one
stopped at, and once read to its end, the next read starts at its last page
(``tcur``), so a long thread's new replies are read too. Where the channel and
the threads are read from moves only when every item read was posted. Each read takes the ``HOT_READS`` threads with the latest
activity and the ``TURN_READS`` read longest ago, so every watched thread is
read in turn. Known limits: a thread is watched for ``WATCH_S`` (14 days) after
its last activity and at most ``MAX_WATCH`` are watched.

Seams for the later steps: ``add_canvas`` (step 3: a document the PO made a
canvas), ``note_own_post`` (step 2: the PO's own posts are not delivered back
to it), and ``slack_reader.run`` taking any planned calls (a write run, behind
a click, later). For #439 (Slack Man reads the channel instead of this hub):
``own_post(st, item, now)`` (is a Slack item a post of the PO's own: not shown
twice) and ``reply_thread(item)`` (the thread a reply to it goes to) each take
one Slack item, whoever read it.

Bound to the dashboard module like ``issues``: nothing here reads ``_d`` at
import time.
"""
from __future__ import annotations

import copy
import json
import os
import platform
import re
import threading
import time
import unicodedata
import uuid

import durable
import experimental
import slack_reader

_d = None  # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


POLL_CHOICES = (1, 2, 5, 10, 15, 30)       # minutes, hub setting slackPollMin
DEFAULT_POLL_MIN = 5
TICK_S = 60                 # how often maybe_tick looks
WAKE_READ_S = 60            # a PO that wakes has the channel read, at most this often
RETRY_DOWN_S = 30 * 60      # a channel that cannot be read is tried this often
MAX_AGE_S = 24 * 3600       # a queued item for a stopped PO is kept this long
KEEP_SEEN_S = 30 * 86400
WATCH_S = 14 * 86400        # a thread is read for replies this long after its last activity
HOT_READS = 10              # each read: the threads (and comment threads) with the latest activity ...
TURN_READS = 10             # ... and this many more, the longest unread first, so every one is read in turn
MAX_WATCH = 300             # threads (and comment threads) watched at most; beyond, the quietest are dropped
MAX_PAGES = 5               # pages of one channel or thread read in one go
THREAD_LIMIT = 100
MAX_CANVASES = 10
CHANNEL_LIMIT = 100
EXCERPT = 300
TEXT_MAX = 4000
_WAKE_MAX = 4000
BRAKE_POSTS = 30            # #434: past this many posts in BRAKE_WINDOW_S the hub stops posting until Resume
BRAKE_WINDOW_S = 3600
KEEP_DONE_S = 14 * 86400    # a sent or failed post is kept this long
POST_MAX = 4000
CANVAS_MAX = 30000
ROBOT = "\U0001F916"
SENDER = "ensemble"
PREFIX = "[slack] "
NOTICE = "slack"

_LOCK = threading.Lock()        # one change of a state file at a time
_READING = threading.Lock()     # one read run at a time
_LAST = 0.0
# What a read keeps from the state as it is when it saves: sends, clicks and
# deliver change these while a read runs.
SHARED = ("queue", "lastWake", "posts", "ownPosts", "docs", "copies", "sentLog", "brake",
          "joinReqs", "peers")   # #459: a Let in, a Leave change these meanwhile
_PO_BUSY: dict[str, bool] = {}  # PO room -> busy at the last look (a wake is idle -> busy)
_WOKE: set[str] = set()         # project ids whose PO woke since their last read


def _join():
    """slack_join (#459), imported when first used: it imports this module."""
    import slack_join
    return slack_join


def _log(msg: str) -> None:
    try:
        print(f"[{time.strftime('%H:%M:%S')}] slack: {msg}", flush=True)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Step 0: the channel
# ---------------------------------------------------------------------------

_ID = r"[CG][A-Z0-9]{8,}"
_LINK = re.compile(rf"^https?://(?P<ws>[a-z0-9-]+\.(?:enterprise\.)?slack\.com)/archives/(?P<id>{_ID})(?:[/?#].*)?$", re.I)
_APP_LINK = re.compile(rf"^https?://app\.slack\.com/client/(?P<team>T[A-Z0-9]+)/(?P<id>{_ID})(?:[/?#].*)?$", re.I)
_NAMED = re.compile(rf"^#?(?P<name>[a-z0-9][a-z0-9._-]{{0,79}})\s*[\s(,:]\s*(?:ID:\s*)?(?P<id>{_ID})\)?$")
_BARE = re.compile(rf"^(?P<id>{_ID})$")


def parse_ref(text: str) -> dict | None:
    """``{id, name, url, workspace}`` from what the person pasted: the
    channel's link (``https://<ws>.slack.com/archives/C…``, or the app's
    ``app.slack.com/client/T…/C…``), its name and id (``#general C012…``), or
    its id alone. None when it is none of these."""
    s = " ".join(str(text or "").split())
    m = _LINK.match(s)
    if m:
        cid = m.group("id").upper()
        return {"id": cid, "name": "", "workspace": m.group("ws").lower(),
                "url": f"https://{m.group('ws').lower()}/archives/{cid}"}
    m = _APP_LINK.match(s)
    if m:
        return {"id": m.group("id").upper(), "name": "", "workspace": "", "team": m.group("team").upper(),
                "url": s.split("#")[0]}
    m = _NAMED.match(s)
    if m:
        return {"id": m.group("id"), "name": m.group("name").lower(), "workspace": "", "url": ""}
    m = _BARE.match(s)
    if m:
        return {"id": m.group("id"), "name": "", "workspace": "", "url": ""}
    return None


def sanitize(v) -> dict | None:
    """A project's ``slackChannel`` as kept, or None for anything that is not one."""
    if not isinstance(v, dict) or not isinstance(v.get("id"), str) or not re.fullmatch(_ID, v["id"]):
        return None
    out = {"id": v["id"]}
    for k, n in (("name", 80), ("url", 300), ("workspace", 120), ("team", 20)):
        out[k] = v[k][:n] if isinstance(v.get(k), str) else ""
    if out["team"] and not re.fullmatch(r"T[A-Z0-9]+", out["team"]):
        out["team"] = ""
    out["setAt"] = float(v["setAt"]) if isinstance(v.get("setAt"), (int, float)) else 0.0
    return out


def set_channel(project_id: str, text, now: float | None = None) -> tuple[bool, str, dict | None]:
    """Record (or, with "" or None, remove) a project's channel. ``(ok, error, channel)``.
    A changed channel starts afresh: what arrived there before this moment is not read."""
    if text is None or not str(text).strip():
        ok, err = _d._set_project_metas(project_id, {"slackChannel": None})
        return ok, err, None
    ref = parse_ref(text)
    if ref is None:
        return False, "not_a_slack_channel", None
    proj = _d.find_project(project_id)
    old = sanitize((proj or {}).get("slackChannel"))
    if old and old["id"] == ref["id"]:
        # The same channel pasted again: keep when it was set (and what was read).
        ref = {**ref, "setAt": old["setAt"], "name": ref["name"] or old["name"],
               "workspace": ref["workspace"] or old["workspace"], "url": ref["url"] or old["url"],
               "team": ref.get("team") or old["team"]}
    else:
        ref["setAt"] = time.time() if now is None else now
    ok, err = _d._set_project_metas(project_id, {"slackChannel": ref})
    return ok, err, (ref if ok else None)


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------

def _state_file(project_id: str):
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", project_id)
    return _d.DASHBOARD_DIR / "slack" / f"{safe}.json"


def _fresh(ch: dict) -> dict:
    return {"channel": ch["id"], "since": ch["setAt"], "name": ch.get("name") or "",
            "lastTs": f"{ch['setAt']:.6f}", "seen": {}, "threads": {}, "canvases": {},
            "comments": {}, "ownPosts": [], "posts": {}, "docs": {}, "copies": {}, "sentLog": [], "brake": {},
            "peers": {}, "joinReqs": {}, "prefix": "", "queue": [], "lastWake": 0.0,
            "page": {}, "readAt": {}, "tcur": {},
            "lastTry": 0.0, "lastOk": 0.0,
            "status": {"state": "new", "since": 0.0, "detail": "", "downNoticed": False}}


def _load(project_id: str) -> dict:
    try:
        d = json.loads(_state_file(project_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    return d if isinstance(d, dict) and d.get("channel") else {}


def _state_for(project_id: str, ch: dict) -> dict:
    """The saved state of this channel, or a fresh one (a channel set again
    or changed starts afresh)."""
    st = _load(project_id)
    if st.get("channel") != ch["id"] or float(st.get("since") or 0) != ch["setAt"]:
        return _fresh(ch)
    base = _fresh(ch)
    for k, v in base.items():
        if not isinstance(st.get(k), type(v)) and not (isinstance(v, float) and isinstance(st.get(k), int)):
            st[k] = v
    return st


def _save(project_id: str, st: dict) -> None:
    f = _state_file(project_id)
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        durable.write_tmp(tmp, json.dumps(st, indent=2, ensure_ascii=False))
        tmp.replace(f)
    except OSError as e:
        _log(f"cannot save what was read: {e}")


def status_of(project: dict) -> dict | None:
    """What the project's settings show of its channel: ``{state, detail,
    since, lastOk, lastTry}``; None without a channel. ``state``: new (not read
    yet), ok, partial (read, but some thread or canvas could not be: ``detail``
    says which), not_connected, not_signed_in, failed."""
    ch = sanitize(project.get("slackChannel"))
    if not ch:
        return None
    st = _state_for(project["id"], ch)
    s = st["status"]
    return {"state": s.get("state") or "new", "detail": s.get("detail") or "",
            "since": s.get("since") or 0.0, "lastOk": st["lastOk"], "lastTry": st["lastTry"],
            "name": ch.get("name") or st.get("name") or "",
            "paused": bool(st["brake"].get("on")),      # #434: the loop brake stopped posting
            "collaborator": collaborator(st),           # P510: "Share with <collaborator>…"
            # #459: the hubs connected through the channel ("Connected with …")
            # P515: each shown as ``label``, its person's name (and its machine
            # when that person has two hubs here)
            "peers": sorted(({"name": str(v.get("name") or ""), "hub": str(v.get("hub") or ""),
                              "label": peer_label(st, k, v.get("name"), v.get("hub"))}
                             for k, v in (st.get("peers") or {}).items() if isinstance(v, dict)),
                            key=lambda v: (v["label"].lower(), v["hub"]))}


def collaborator(st: dict) -> str:
    """Whom the owner shares with (P510): the name of the person the other
    hub posts as, learnt from its posts; "the collaboration" before any came
    in, or with several."""
    names = sorted({str(v.get("name") or "") for v in (st.get("peers") or {}).values()
                    if isinstance(v, dict) and v.get("name")})
    return names[0] if len(names) == 1 else "the collaboration"


def add_canvas(project_id: str, file_id: str, title: str = "") -> bool:
    """Step 3's seam: watch a canvas's comments (one the PO made from a document)."""
    proj = _d.find_project(project_id)
    ch = sanitize((proj or {}).get("slackChannel"))
    if not ch or not re.fullmatch(r"F[A-Z0-9]{8,}", file_id or ""):
        return False
    with _LOCK:
        st = _state_for(project_id, ch)
        st["canvases"].setdefault(file_id, {"title": _clean(title)[:200], "at": time.time()})
        _save(project_id, st)
    return True


def note_own_post(project_id: str, ts: str, text: str = "") -> None:
    """A message this hub posted is not delivered back to its PO: known by its time."""
    proj = _d.find_project(project_id)
    ch = sanitize((proj or {}).get("slackChannel"))
    if not ch or not ts:
        return
    with _LOCK:
        st = _state_for(project_id, ch)
        st["ownPosts"] = (st["ownPosts"] + [str(ts)])[-200:]
        st["threads"].setdefault(str(ts), float(ts))
        _save(project_id, st)


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------

def _clean(text) -> str:
    """One line of plain words: control characters dropped, whitespace collapsed."""
    s = "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in str(text or ""))
    return " ".join(s.split())


def flatten(text) -> str:
    """Slack's markup as plain words: ``<url|label>`` is "label (url)", a
    mention is "@name", a channel "#name"."""
    s = str(text or "")
    s = re.sub(r"<(https?://[^|>\s]+)\|([^>]+)>", r"\2 (\1)", s)
    s = re.sub(r"<(https?://[^>\s]+)>", r"\1", s)
    s = re.sub(r"<@([UW][A-Z0-9]+)\|([^>]+)>", r"@\2", s)
    s = re.sub(r"<@([UW][A-Z0-9]+)>", r"@\1", s)
    s = re.sub(r"<#([CG][A-Z0-9]+)\|([^>]*)>", lambda m: "#" + (m.group(2) or m.group(1)), s)
    s = re.sub(r"<!(here|channel|everyone)(?:\|[^>]*)?>", r"@\1", s)
    s = re.sub(r"<!subteam\^[A-Z0-9]+(?:\|([^>]*))?>", lambda m: m.group(1) or "@group", s)
    return s


_CONTROL_NEAR = re.compile("\u21c4[ \t*_]*ensemble\\b")


def _text(text) -> str:
    """A Slack message's words as kept in the PO chat: plain, lines kept.
    A #459 control post (never shown) keeps its whole length: its data is cut
    short otherwise and cannot be read."""
    lines = [_clean(ln) for ln in flatten(text).splitlines()]
    s = "\n".join(lines).strip()
    s = re.sub(r"\n{3,}", "\n\n", s)
    if len(s) > TEXT_MAX and _CONTROL_NEAR.search(s[:600]):
        return s[:200000]
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX].rstrip() + "…"


def _excerpt(text, n: int = EXCERPT) -> str:
    s = _clean(flatten(text))
    return s if len(s) <= n else s[:n].rstrip() + "…"


# P508: a comment made in the file view on a file another hub shared: a reply
# in the thread of the post that carried it, "💬 on “<line>”: <words>".
_FILE_COMMENT = re.compile(r"^💬[ \t]*(?:on “(?P<line>[^”\n]{0,400})”|on the file)[ \t]*:[ \t]*(?P<text>.*)\Z", re.S)
_CANVAS_LINK = re.compile(r"https?://[a-z0-9.-]+\.slack\.com/docs/T[A-Z0-9]+/(F[A-Z0-9]{8,})", re.I)


def _digits(ts: str) -> str:
    return str(ts).replace(".", "")


def thread_key(conv: str, ts: str) -> str:
    return f"slack-{conv}-{_digits(ts)}"


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _channel_query(ch: dict, st: dict):
    """The channel read: on from the last message seen, or, while a long
    backlog is read page by page across reads, the page the last read stopped at."""
    pg = st["page"]
    args = {"channel_id": ch["id"], "oldest": pg.get("oldest") or st["lastTs"], "limit": CHANNEL_LIMIT,
            "response_format": "detailed"}
    if pg.get("cursor"):
        args["cursor"] = pg["cursor"]
    return slack_reader.Query("channel", "channel", args)


def _pick(watch: dict, read_at: dict, tag: str, activity) -> list:
    """The watched keys read this time: the ``HOT_READS`` with the latest
    activity, then the ``TURN_READS`` read longest ago, so each is read in turn."""
    keys = sorted(watch, key=lambda k: -activity(k))
    hot, rest = keys[:HOT_READS], keys[HOT_READS:]
    rest.sort(key=lambda k: float(read_at.get(f"{tag}{k}") or 0))
    return hot + rest[:TURN_READS]


def _queries_a(ch: dict, st: dict) -> list:
    q = [_channel_query(ch, st)]
    for ts in _pick(st["threads"], st["readAt"], "t:", lambda t: float(st["threads"][t])):
        q.append(_thread_query(ch["id"], ts, cursor=(st["tcur"].get(f"t:{ts}") or {}).get("c") or ""))
    # P508: a comment typed on a canvas in Slack is not part of this: the
    # canvases and their comment threads are not read.
    return q


def _thread_query(conv: str, ts: str, label: str = "", cursor: str = ""):
    args = {"channel_id": conv, "message_ts": ts, "limit": THREAD_LIMIT, "response_format": "detailed"}
    if cursor:
        args["cursor"] = cursor
    return slack_reader.Query(label or f"thread:{ts}", "thread", args)


def _comment_query(key: str, cursor: str = ""):
    conv, ts = key.split(":", 1)
    return _thread_query(conv, ts, f"comments:{key}", cursor)


def _read_pages(res, queries, prefix: str) -> str:
    """Read on, with each answer's cursor, the channel and threads that have
    more pages, up to ``MAX_PAGES`` each, and join the pages into the first
    answer. Returns the tool prefix. A later page that fails is that read's
    error (for the channel, the whole read's: ``read_project`` raises it).
    Each answer's ``from`` is the cursor its last page was read with ("" for
    the first page): a thread read to its end is read from there next time."""
    by_label = {q.label: q for q in queries}
    for lb, a in res.answers.items():
        if lb in by_label:
            a["from"] = by_label[lb].args.get("cursor") or ""
    for _ in range(MAX_PAGES - 1):
        todo = [slack_reader.Query(lb, by_label[lb].kind, {**by_label[lb].args, "cursor": a["next"]})
                for lb, a in res.answers.items()
                if lb in by_label and by_label[lb].kind in ("channel", "thread") and a.get("next")
                and lb not in res.errors]
        if not todo:
            break
        more, prefix = slack_reader.run(todo, prefix)
        for q in todo:
            a = res.answers[q.label]
            if q.label in more.errors:
                res.errors[q.label] = more.errors[q.label]
                continue
            b = more.answers.get(q.label) or {}
            if q.kind == "channel":
                have = {m.ts for m in a["messages"]}
                a["messages"] = sorted(a["messages"] + [m for m in b.get("messages") or [] if m.ts not in have],
                                       key=lambda m: float(m.ts))
            else:
                top = a.get("parent")
                have = {m.ts for m in a["replies"]} | ({top.ts} if top else set())
                page = ([b["parent"]] if b.get("parent") else []) + list(b.get("replies") or [])
                a["replies"] = sorted(a["replies"] + [m for m in page if m.ts not in have],
                                      key=lambda m: float(m.ts))
            a["next"], a["more"], a["from"] = b.get("next") or "", b.get("more"), q.args["cursor"]
    return prefix


def _truncated(ans: dict, n: int, limit: int) -> bool:
    """An answer that holds only part of what is there."""
    more = ans.get("more")
    return bool(ans.get("next")) or bool(more) or (more is None and n >= limit)


_GONE = re.compile(r"thread_not_found|message_not_found|not_found|no longer exists|was deleted|"
                   r"\bdeleted\b|not found", re.I)


def _gone(err) -> bool:
    """A read that failed because what it reads is not there any more."""
    return getattr(err, "code", "") == "slack_error" and bool(_GONE.search(f"{err} {getattr(err, 'raw', '')}"))


def _po_room(project: dict) -> str:
    return (project.get("poRoomId") or "").strip()


def _room_keys(room_id: str) -> set:
    room = _d.chatroom.get_room(room_id)
    return {m.get("slackKey") for m in (room or {}).get("messages") or []
            if m.get("noticeKind") == NOTICE and m.get("slackKey")}


def _chan_label(ch: dict, st: dict) -> str:
    name = ch.get("name") or st.get("name") or ""
    return f"#{name}" if name else ch["id"]


def _down(project: dict, ch: dict, st: dict, err: slack_reader.ReadError, now: float) -> None:
    s = st["status"]
    code = err.code if err.code in ("not_connected", "not_signed_in") else "failed"
    if err.prefix:
        st["prefix"] = err.prefix
    was_down = s.get("state") in ("not_connected", "not_signed_in", "failed")
    st["status"] = {"state": code, "since": s.get("since") if was_down else now,
                    "detail": _clean(str(err))[:500], "downNoticed": bool(was_down and s.get("downNoticed"))}
    _log(f"{_chan_label(ch, st)} cannot be read ({err.code}): {str(err)[:200]}")
    if st["status"]["downNoticed"]:
        return
    lozenge = {"not_connected": "Slack not connected", "not_signed_in": "Slack not signed in"}.get(
        code, "Slack cannot be read")
    text = (f"{_chan_label(ch, st)} cannot be read: {_clean(str(err))[:400]} "
            f"The hub tries again every {RETRY_DOWN_S // 60} minutes.")
    # #436: asked again right before the line; switched off, it is posted once on again.
    if experimental.enabled() and _d.chatroom.post_notice(_po_room(project), SENDER, text, {
            "noticeKind": NOTICE, "slack": {"kind": "down", "state": code, "label": lozenge,
                                            "channel": ch["id"], "channelName": ch.get("name") or st.get("name") or ""}}):
        st["status"]["downNoticed"] = True


def _up(project: dict, ch: dict, st: dict, now: float) -> None:
    s = st["status"]
    was_down = s.get("state") in ("not_connected", "not_signed_in", "failed")
    # #436: asked again right before the line (switched off meanwhile: no line).
    if s.get("downNoticed") and s.get("state") in ("not_connected", "not_signed_in", "failed", "partial") \
            and experimental.enabled():
        text = (f"{_chan_label(ch, st)} is read again. Nothing was missed: the read starts where "
                f"the last one stopped." if was_down else
                f"{_chan_label(ch, st)} is read in full again.")
        _d.chatroom.post_notice(_po_room(project), SENDER, text,
                                {"noticeKind": NOTICE, "slack": {"kind": "up", "channel": ch["id"],
                                                                 "channelName": ch.get("name") or st.get("name") or ""}})
    st["status"] = {"state": "ok", "since": now if s.get("state") != "ok" else s.get("since") or now,
                    "detail": "", "downNoticed": False}
    st["lastOk"] = now


def _partial(project: dict, ch: dict, st: dict, problems: list, now: float) -> None:
    """The channel was read, but not all of it: the settings say what was not,
    and the PO chat gets one line until everything is read again."""
    s = st["status"]
    if s.get("state") != "partial":
        _up(project, ch, st, now)
        s = st["status"]
    detail = _clean("; ".join(p.rstrip(".") for p in problems))[:499] + "."
    st["status"] = {"state": "partial", "since": s.get("since") if s.get("state") == "partial" else now,
                    "detail": detail, "downNoticed": bool(s.get("state") == "partial" and s.get("downNoticed"))}
    st["lastOk"] = now
    _log(f"{_chan_label(ch, st)} read in part: {detail[:200]}")
    if st["status"]["downNoticed"]:
        return
    text = (f"{_chan_label(ch, st)} was read, but not all of it: {detail} "
            f"The hub tries again at each read.")
    # #436: asked again right before the line; switched off, it is posted once on again.
    if experimental.enabled() and _d.chatroom.post_notice(_po_room(project), SENDER, text, {
            "noticeKind": NOTICE, "slack": {"kind": "down", "state": "partial", "label": "Slack read in part",
                                            "channel": ch["id"], "channelName": ch.get("name") or st.get("name") or ""}}):
        st["status"]["downNoticed"] = True


def _item(kind: str, msg, ch: dict, st: dict, key: str, thread: str, **extra) -> dict:
    return {"key": key, "kind": kind, "author": _clean(msg.author)[:80] or "someone",
            "authorId": msg.author_id, "ts": msg.ts, "text": _text(msg.text), "thread": thread, **extra}


def _collect(ch: dict, st: dict, res, now: float) -> tuple[list[dict], list, list]:
    """(new items, oldest first; comment threads still to be read for the
    first time; what could not be read, in words). Updates the watch lists in
    ``st``, but not where the channel is read from: ``read_project`` moves that
    only once every item is posted."""
    since = float(st["since"])
    seen = st["seen"]
    items = []
    ans = res.answers.get("channel") or {}
    if ans.get("name") and not st.get("name"):
        st["name"] = _clean(ans["name"])[:80]
    for m in ans.get("messages") or []:
        if float(m.ts) <= since:
            continue
        key = f"m:{m.ts}"
        for cm in _CANVAS_LINK.finditer(m.text or ""):
            fid = cm.group(1)
            if fid not in st["canvases"] and len(st["canvases"]) < MAX_CANVASES:
                st["canvases"][fid] = {"title": "", "at": now, "url": cm.group(0)}
        if own_post(st, {"kind": "message", "ts": m.ts, "text": m.text, "key": key}, now):
            note_self(st, m.author)     # P515: this hub's person, before any other hub's post is shown
            continue
        if key in seen or (m.bot and not _split_hub_line(m.text)[0]):
            continue
        st["threads"].setdefault(m.ts, float(m.ts))
        items.append(_item("message", m, ch, st, key, thread_key(ch["id"], m.ts)))
    for label, ans in res.answers.items():
        if not label.startswith("thread:"):
            continue
        parent_ts = label.split(":", 1)[1]
        parent = ans.get("parent")
        if parent is not None and parent.ts != parent_ts:
            # A read from a saved cursor: its first message is a reply.
            ans["replies"], parent = [parent] + list(ans.get("replies") or []), None
        known = st["tcur"].get(f"t:{parent_ts}") or {}
        pa = _clean(parent.author)[:80] if parent else known.get("a") or ""
        pt = _excerpt(_split_hub_line(parent.text)[1], 200) if parent else known.get("t") or ""
        if parent:
            ans["parentWords"] = (pa, pt)
        for r in ans.get("replies") or []:
            key = f"r:{parent_ts}:{r.ts}"
            st["threads"][parent_ts] = max(float(st["threads"].get(parent_ts) or 0), float(r.ts))
            if (key in seen or f"m:{r.ts}" in seen or (r.bot and not _split_hub_line(r.text)[0])
                    # P515: an own reply also tells this hub's person (note_self gives None)
                    or (own_post(st, {"kind": "reply", "ts": r.ts, "text": r.text, "key": key}, now)
                        and note_self(st, r.author) is None)
                    or float(r.ts) <= since
                    or any(i["key"] == f"m:{r.ts}" for i in items)):
                continue
            items.append(_item("reply", r, ch, st, key, thread_key(ch["id"], parent_ts), parentTs=parent_ts,
                               parentAuthor=pa, parentText=pt))
    problems = _read_errors(st, res, now)
    for label, ans in res.answers.items():
        if (label.startswith("thread:") and label not in res.errors and not ans.get("next")
                and _truncated(ans, len(ans.get("replies") or []) + 1, THREAD_LIMIT)):
            problems.append(f"the thread of {label.split(':', 1)[1]} gave only part of its replies, with no "
                            f"way to ask for the rest; the later ones are not read")
    new_threads = []
    for label, ans in res.answers.items():
        if not label.startswith("canvas:"):
            continue
        fid = label.split(":", 1)[1]
        cv = st["canvases"].setdefault(fid, {"title": "", "at": now})
        cv.pop("error", None)
        if ans.get("title"):
            cv["title"] = _clean(ans["title"])[:200]
        for conv, ts in ans.get("threads") or []:
            ck = f"{conv}:{ts}"
            if ck not in st["comments"]:
                # Watched from when it was first seen (an old comment thread is
                # read once, finds nothing new, and is dropped after WATCH_S).
                st["comments"][ck] = {"canvas": fid, "at": now}
                new_threads.append(ck)
    items += _comments(ch, st, res, now)
    _prune(st, now)
    items.sort(key=lambda i: float(i["ts"]))
    return items, new_threads, problems


def _why(err) -> str:
    """Why one read failed, for the person: an answer in a form not known says
    so (its raw text is in the hub log and the state, not in the settings)."""
    if getattr(err, "code", "") == "unreadable":
        return "its answer is in a form the hub does not know yet"
    return _clean(str(err))[:160]


def _read_errors(st: dict, res, now: float) -> list:
    """Notes every read made (so each watched thread is read in turn) and
    sorts out the reads that failed: a thread or comment thread that is gone
    is no longer read; any other failure is kept, read again, and said."""
    for label in list(res.answers) + list(res.errors):
        if label.startswith("thread:"):
            st["readAt"]["t:" + label.split(":", 1)[1]] = now
        elif label.startswith("comments:"):
            st["readAt"]["c:" + label.split(":", 1)[1]] = now
    problems = []
    for label, err in res.errors.items():
        kind, _, key = label.partition(":")
        if kind == "canvas":
            cv = st["canvases"].setdefault(key, {"title": "", "at": now})
            cv["error"] = _clean(str(err))[:300]
            problems.append(f"the canvas {cv.get('title') or key} cannot be read: {_why(err)}.")
        elif kind in ("thread", "comments") and _gone(err):
            (st["threads"] if kind == "thread" else st["comments"]).pop(key, None)
        elif kind == "thread":
            problems.append(f"the thread of {key} cannot be read: {_why(err)}.")
        elif kind == "comments":
            problems.append(f"a canvas comment thread cannot be read: {_why(err)}.")
    for label, ans in res.answers.items():
        if (label.startswith("comments:") and label not in res.errors and not ans.get("next")
                and _truncated(ans, len(ans.get("replies") or []) + 1, THREAD_LIMIT)):
            problems.append("a canvas comment thread gave only part of its comments, with no way to ask for "
                            "the rest; the later ones are not read.")
    _resume(st, res)
    return problems


def _resume(st: dict, res) -> None:
    """Where each thread (comment thread) read is read from next time: on from
    where a long one stopped (its next cursor), else its last page when it took
    more than one (``from``), else from its start. A read from a saved cursor
    that failed starts from the start again (the cursor may have run out)."""
    for label in list(res.answers) + list(res.errors):
        kind, _, key = label.partition(":")
        if kind not in ("thread", "comments"):
            continue
        tk = ("t:" if kind == "thread" else "c:") + key
        old = st["tcur"].get(tk) or {}
        ans = res.answers.get(label) or {}
        cur = "" if label in res.errors else ans.get("next") or ans.get("from") or ""
        if not cur:
            st["tcur"].pop(tk, None)
            continue
        pa, pt = ans.get("parentWords") or (old.get("a") or "", old.get("t") or "")
        st["tcur"][tk] = {"c": cur, "a": pa, "t": pt}


def _prune(st: dict, now: float) -> None:
    """Watch a thread (comment thread) for ``WATCH_S`` after its last
    activity, at most ``MAX_WATCH`` of each, the quietest dropped first."""
    th = sorted(((t, a) for t, a in st["threads"].items() if now - float(a) <= WATCH_S), key=lambda x: -float(x[1]))
    cm = sorted(((k, v) for k, v in st["comments"].items() if now - float(v.get("at") or 0) <= WATCH_S),
                key=lambda x: -float(x[1].get("at") or 0))
    if len(th) > MAX_WATCH or len(cm) > MAX_WATCH:
        _log(f"watching only the {MAX_WATCH} latest threads and comment threads")
    st["threads"], st["comments"] = dict(th[:MAX_WATCH]), dict(cm[:MAX_WATCH])
    keep = {f"t:{t}" for t in st["threads"]} | {f"c:{k}" for k in st["comments"]}
    st["readAt"] = {k: v for k, v in st["readAt"].items() if k in keep}
    st["tcur"] = {k: v for k, v in st["tcur"].items() if k in keep}


def _comments(ch: dict, st: dict, res, now: float) -> list[dict]:
    """The new comments in the comment threads read (``comments:<conv>:<ts>``).
    The thread's first message is the commented line and the rest are the
    comments; a thread with nothing after its first message is one comment
    whose line is not known."""
    since, seen, own = float(st["since"]), st["seen"], set(st["ownPosts"])
    out = []
    for label, ans in res.answers.items():
        if not label.startswith("comments:"):
            continue
        ck = label.split(":", 1)[1]
        conv, tts = ck.split(":", 1)
        rec = st["comments"].setdefault(ck, {"canvas": "", "at": float(tts)})
        cv = st["canvases"].get(rec.get("canvas") or "") or {}
        parent, replies = ans.get("parent"), list(ans.get("replies") or [])
        if parent is not None and parent.ts != tts:
            replies, parent = [parent] + replies, None
        line = _excerpt(parent.text, 400) if parent and replies else rec.get("line") or ""
        if line:
            rec["line"] = line
        for c in replies or ([parent] if parent else []):
            rec["at"] = max(float(rec.get("at") or 0), float(c.ts))
            key = f"c:{conv}:{tts}:{c.ts}"
            if key in seen or c.bot or c.ts in own or float(c.ts) <= since:
                continue
            out.append(_item("comment", c, ch, st, key, thread_key(conv, tts), canvasId=rec.get("canvas") or "",
                             canvasTitle=cv.get("title") or "", canvasUrl=cv.get("url") or "", line=line,
                             conv=conv, threadTs=tts))
    return out


def _permalink(it: dict, ch: dict) -> str:
    """The item's link in Slack. With the workspace (the channel set from its
    archives link): the message itself. With only the team (an
    ``app.slack.com`` link): the message's thread in the Slack web app.
    With neither (an id typed): the channel, through Slack's redirect."""
    ws, team = ch.get("workspace") or "", ch.get("team") or ""
    if it["kind"] == "comment" and it.get("canvasUrl"):
        return it["canvasUrl"]
    conv = it.get("conv") or ch["id"]
    top = it.get("parentTs") or it.get("threadTs") or it["ts"]
    if ws:
        return slack_reader.link_for(ws, conv, it["ts"], top)
    if team:
        return f"https://app.slack.com/client/{team}/{conv}/thread/{conv}-{top}"
    return f"https://slack.com/app_redirect?channel={conv}"


def _notice_text(it: dict, chan: str = "") -> str:
    """A row from another hub, in the words people see (P510: never Slack).
    The link at its end is for the PO's replyTo; the page does not show it."""
    if it.get("fileComment"):
        where = f"commented on {it.get('docName') or 'your file'}" + (
            f", on the line “{it['line']}”" if it.get("line") else "")
    elif it["kind"] == "reply":
        where = "replied" + (f" to {it['parentAuthor']}" if it.get("parentAuthor") else "")
    else:
        where = "shared with you"
    return f"**{it.get('who') or it['author']}** {where}: {it['text']}" + (f" — {it['link']}" if it.get("link") else "")


def _wake_part(it: dict) -> str:
    return it["author"]     # what became of the PO's own post (#434): the only thing queued


def wake_line(items: list[dict], chan: str) -> tuple[str, list[dict]]:
    """(the one line typed into the PO, the items it names), like
    ``issues.wake_line``: excerpts cut to fit ``_WAKE_MAX``; items that still do
    not fit wait for the next wake."""
    def bit(it, n):
        text = _excerpt(it.get("text"), n) if n else ""
        head = _wake_part(it)
        tail = f" — {it['link']}" if it.get("link") else ""
        return f"{head}: {text}{tail}" if text else f"{head}{tail}"

    def line(told, n):
        return f"{PREFIX}{len(told)} new in {chan}: " + " | ".join(bit(it, n) for it in told)

    told = list(items)
    while told:
        for n in (EXCERPT, 200, 120, 80, 40, 0):
            if len(line(told, n)) <= _WAKE_MAX:
                return line(told, n), told
        if len(told) == 1:
            return line(told, 0)[:_WAKE_MAX], told
        told.pop()
    return "", []


def read_project(project: dict, now: float | None = None) -> list[dict]:
    """Read one project's channel once and post what is new. Returns the new items."""
    if not experimental.enabled():
        return []          # #436: no read and no model run while Experimental is off
    if not _d.agent_switch.is_on("claude"):
        return []          # #445: the read is a Claude run, and Claude is off in Settings
    now = time.time() if now is None else now
    ch = sanitize(project.get("slackChannel"))
    room_id = _po_room(project)
    if not ch or not room_id:
        return []
    pid = project["id"]
    with _LOCK:
        st = _state_for(pid, ch)
        st["lastTry"] = now
        _save(pid, st)
    err, base = None, copy.deepcopy(st)
    problems, chan_ans, canvases, after = [], {}, {}, []
    try:
        queries = _queries_a(ch, st)
        res, prefix = slack_reader.run(queries, st["prefix"])
        st["prefix"] = prefix or st["prefix"]
        if "channel" not in res.errors:
            st["prefix"] = _read_pages(res, queries, st["prefix"]) or st["prefix"]
        if "channel" in res.errors:
            raise res.errors["channel"]
        chan_ans = res.answers.get("channel") or {}
        items, _new_threads, problems = _collect(ch, st, res, now)
        # #434: the canvases other hubs' posts name, read now to be copied.
        for it in items:
            fh = from_hub(it)
            if fh and doc_of(fh["text"]):
                it["hubDoc"] = doc_of(fh["text"])
        fids = sorted({it["hubDoc"]["id"] for it in items if it.get("hubDoc")})
        if fids:
            try:
                canvases, prefix = _read_canvases(fids, st["prefix"])
                st["prefix"] = prefix or st["prefix"]
            except slack_reader.ReadError as e:
                if e.code == slack_reader.OFF:
                    raise
                st["prefix"] = e.prefix or st["prefix"]
                problems.append(f"the canvases other hubs sent could not be read ({_clean(str(e))[:200]}); "
                                "their posts show without the copy")
            for f in fids:
                if f not in canvases and not any(f in p for p in problems):
                    problems.append(f"the canvas {f} another hub sent could not be read; its post shows "
                                    "without the copy")
    except slack_reader.ReadError as e:
        if e.code == slack_reader.OFF:
            return []      # Experimental was switched off during the read: nothing changes
        # Nothing of a failed read is kept but the tool prefix it saw: the
        # next read starts where this one did, so nothing is missed.
        err, items = e, []
        base["prefix"] = st["prefix"]
        st = base
    with _LOCK:
        now_ch = sanitize((_d.find_project(pid) or {}).get("slackChannel"))
        if not now_ch or now_ch["id"] != ch["id"] or now_ch["setAt"] != ch["setAt"]:
            return []      # the channel was removed or changed meanwhile: nothing of this read is posted
        if not experimental.enabled():
            return []      # #436: Experimental was switched off during the read: nothing is posted or kept
        cur = _state_for(pid, ch)
        if cur["since"] != st["since"]:
            return []      # the channel was changed meanwhile
        # deliver, a send or a click may have changed these meanwhile
        new_own = [t for t in st["ownPosts"] if t not in base["ownPosts"]]
        found = {k: p["ts"] for k, p in st["posts"].items()
                 if p.get("ts") and not (base["posts"].get(k) or {}).get("ts")}
        for k in SHARED:
            st[k] = cur[k]
        # own posts this read knew by their words (no time back): kept as known
        st["ownPosts"] = (st["ownPosts"] + [t for t in new_own if t not in st["ownPosts"]])[-200:]
        for k, t in found.items():
            if k in st["posts"] and not st["posts"][k].get("ts"):
                st["posts"][k]["ts"] = t
        for t, at in cur["threads"].items():      # a post sent meanwhile: its thread is watched
            if t not in base["threads"]:
                st["threads"].setdefault(t, at)
        for fid, cv in cur["canvases"].items():   # a canvas made meanwhile
            if fid not in base["canvases"]:
                st["canvases"].setdefault(fid, cv)
        if err is not None:
            _down(project, ch, st, err, now)
            _save(pid, st)
            return []
        msgs = chan_ans.get("messages") or []
        stuck = not chan_ans.get("next") and _truncated(chan_ans, len(msgs), CHANNEL_LIMIT)
        if stuck:
            problems.insert(0, "the channel has more new messages than Slack gave in one answer, with no "
                               "way to ask for the rest; the older ones may be missing")
        if problems:
            _partial(project, ch, st, problems, now)
        else:
            _up(project, ch, st, now)
        posted, failed = [], False
        in_room = _room_keys(room_id) if items else set()
        chan = _chan_label(ch, st)
        for it in items:
            if it["key"] in in_room:
                st["seen"][it["key"]] = now
                continue
            if own_post(st, it, now):
                # The PO's own post (#434), sent while this read ran: not shown.
                note_self(st, it.get("author"))
                continue
            fh, doc = from_hub(it), None
            if not fh:
                # #434 (P508): Slack is only the transport between hubs. A
                # message a person typed there (no hub line) or a comment on a
                # canvas is not part of it: seen, shown nowhere.
                st["seen"][it["key"]] = now
                continue
            if _join().on_control(project, ch, st, it, fh, now, after):
                # #459: a join, an answer, a hello or a leave: handled, never shown as a row
                st["seen"][it["key"]] = now
                continue
            it["link"] = _permalink(it, ch)
            # A post another hub made for its person: shown as from that
            # person (the Slack author), its hub line aside; with that hub's
            # machine only when the person has two hubs here (P515).
            st["peers"][fh["id"]] = {"name": it["author"], "hub": fh["hub"], "at": now}
            it.update(text=_text(fh["text"]), who=peer_label(st, fh["id"], it["author"], fh["hub"]))
            fc = _FILE_COMMENT.match(it["text"]) if it["kind"] == "reply" else None
            if fc:
                # P508: a comment on a file this hub shared, made in the other
                # hub's file view: a reply in the thread of its carrier post.
                mine = next((q for q in st["posts"].values()
                             if q.get("ts") == it.get("parentTs") and q.get("doc")), None)
                it.update(fileComment=True, line=_excerpt(fc.group("line"), 400), text=fc.group("text").strip(),
                          docName=((mine or {}).get("doc") or {}).get("name") or "",
                          docPath=((mine or {}).get("doc") or {}).get("path") or "")
            hd = it.get("hubDoc")
            if hd and hd["id"] in canvases:
                doc = _copy_canvas(project, st, hd["id"], fh["hub"], hd["title"], canvases[hd["id"]],
                                   carrier=it["ts"], folder=it["who"], hub_id_=fh["id"])
            meta = {"noticeKind": NOTICE, "slackKey": it["key"], "outsideThread": it["thread"],
                    "slack": {"kind": it["kind"], "author": it["author"], "authorId": it["authorId"],
                              "who": it["who"],
                              **({"hub": {"name": fh["hub"], "id": fh["id"], "project": fh["project"]}}
                                 if fh else {}),
                              **({"doc": doc} if doc else {}),
                              "channel": ch["id"], "channelName": ch.get("name") or st.get("name") or "",
                              "ts": it["ts"], "parentTs": it.get("parentTs") or it.get("threadTs") or "",
                              "canvasId": it.get("canvasId") or "", "canvasTitle": it.get("canvasTitle") or "",
                              "line": it.get("line") or "", "permalink": it["link"], "text": it["text"],
                              **({"fileComment": {"name": it.get("docName") or "", "path": it.get("docPath") or ""}}
                                 if it.get("fileComment") else {})}}
            # #436: asked again before each row: switched off mid-loop, the rest
            # waits (the cursor stays) and is read again once it is on.
            if not experimental.enabled() or not _d.chatroom.post_notice(room_id, SENDER,
                                                                         _notice_text(it, chan), meta):
                failed = True
                break
            # #434 (P506): shown, never typed into the PO: what comes back from
            # the channel does not wake it or ask it to answer.
            st["seen"][it["key"]] = now
            posted.append(it)
        # Where the channel is read from next moves only when every item read
        # is posted: otherwise the next read reads the same messages again, and
        # the ones posted now are known by their keys.
        if failed:
            st["tcur"] = base["tcur"]
        if failed or stuck:
            st["lastTs"], st["page"] = base["lastTs"], base["page"]
        elif chan_ans.get("next"):
            top = max([m.ts for m in msgs] + [base["page"].get("top") or base["lastTs"]], key=float)
            st["page"] = {"oldest": base["page"].get("oldest") or base["lastTs"], "cursor": chan_ans["next"],
                          "top": top}
        else:
            st["lastTs"] = max([m.ts for m in msgs] + [base["page"].get("top") or "0", base["lastTs"]], key=float)
            st["page"] = {}
        st["seen"] = {k: v for k, v in st["seen"].items() if now - float(v) <= KEEP_SEEN_S}
        _save(pid, st)
    if after:
        _join().after_read(project, ch, after)
    if posted:
        _log(f"{len(posted)} new in {chan} posted to the PO chat")
    return posted


# ---------------------------------------------------------------------------
# Step 2 (#434, P506): the owner shares, or the PO posts what the owner asked
# ---------------------------------------------------------------------------

class Refused(Exception):
    """A post the hub turns down; the message says why, plainly."""


_MACHINES = {"Darwin": "Mac", "Windows": "Windows"}
_HUB_ID = re.compile(r"h[0-9a-f]{8}")
# The fixed first line of every post and canvas: "🤖 <hub> · <project> PO · <hub id>".
# Slack may give 🤖 back as its shortcode, and a line in bold or italics.
_HUB_LINE = re.compile(r"^[ \t*_]*(?:" + ROBOT + r"|:robot_face:)[ \t]*(?P<hub>[^·\n]{1,40}?)[ \t]*·[ \t]*"
                       r"(?P<project>[^\n]{0,120}?)[ \t]+PO[ \t]*·[ \t]*(?P<id>h[0-9a-f]{8})[ \t*_]*$")
_MACHINE_HUB = re.compile(r"(Mac|Linux|Windows) hub", re.I)


def machine() -> str:
    """This hub's machine kind: Mac, Linux or Windows."""
    return _MACHINES.get(platform.system(), "Linux")


def machine_hub() -> str:
    """The hub part of this hub's line (P515: a hub has no name of its own,
    it is shown by its person's): its machine kind, "Mac hub", "Linux hub"
    or "Windows hub", the words a hub put there by default before, so a hub
    on older code reads the line as it always did, and this one tells two
    hubs of one person apart."""
    return f"{machine()} hub"


def machine_of(hub) -> str:
    """The machine a hub line's hub part names: "Mac" for "Mac hub"; "" for
    a name a hub on older code was given in its settings ("Studio"), which
    says nothing of the machine and is never shown as one."""
    m = _MACHINE_HUB.fullmatch(" ".join(str(hub or "").split()))
    return {"mac": "Mac", "linux": "Linux", "windows": "Windows"}[m.group(1).lower()] if m else ""


def note_self(st: dict, author) -> None:
    """This hub's person as Slack names them, learnt from a post of its own
    read back: another hub of the same person is then told apart (P515)."""
    a = _clean(author)[:80]
    if a and a != "someone":
        st["selfName"] = a


def peer_label(st: dict, hub_id_: str, name, hub) -> str:
    """How a hub is shown (P515): by its person's name; with its machine
    ("Ana · Linux") only when that person has another hub on the channel:
    another peer of the same name, or this hub (``selfName``). A hub on older
    code with a name of its own gives no machine: the name alone."""
    name = " ".join(str(name or "").split())
    where = machine_of(hub)
    if not name:
        return where or "someone"
    key = name.casefold()
    others = [v for k, v in (st.get("peers") or {}).items()
              if k != hub_id_ and isinstance(v, dict) and " ".join(str(v.get("name") or "").split()).casefold() == key]
    twice = bool(others) or str(st.get("selfName") or "").casefold() == key
    return f"{name} · {where}" if twice and where else name


def hub_id() -> str:
    """This hub's id in its posts, ``h`` + 8 hex: made once and kept in the
    hub settings, so a hub knows its own posts whatever its name becomes."""
    v = (_d.load_settings() or {}).get("hubId")
    if isinstance(v, str) and _HUB_ID.fullmatch(v):
        return v
    with _d._SETTINGS_LOCK:
        v = (_d.load_settings() or {}).get("hubId")
        if isinstance(v, str) and _HUB_ID.fullmatch(v):
            return v
        v = "h" + uuid.uuid4().hex[:8]
        _d.save_settings({"hubId": v})
    return v


def hub_line(project_name: str) -> str:
    proj = " ".join(str(project_name or "").replace("·", "-").split())[:80] or "Project"
    return f"{ROBOT} {machine_hub()} · {proj} PO · {hub_id()}"


def _split_hub_line(text) -> tuple[dict | None, str]:
    """(``{hub, project, id}`` of a text's hub line, the text without it)."""
    s = str(text or "").replace("\r\n", "\n").lstrip("\n")
    first, _, rest = s.partition("\n")
    m = _HUB_LINE.match(first)
    if not m:
        return None, s
    return ({"hub": _clean(m.group("hub"))[:40], "project": _clean(m.group("project"))[:120],
             "id": m.group("id")}, rest.lstrip("\n"))


def mark(text, line: str) -> str:
    """The text with ``line`` (the hub line) first: one already there,
    any hub's, is replaced, so the PO can neither leave it out nor fake it."""
    _, body = _split_hub_line(text)
    body = body.strip("\n")
    return f"{line}\n{body}" if body else line


def from_hub(item: dict) -> dict | None:
    """Whether a Slack item is a post of ANOTHER hub's PO (#434): ``{hub,
    project, id, text}`` (``text`` without the hub line), or None for a
    person's post and for this hub's own. ``item``: ``kind``, ``text``,
    whoever read it: this hub's channel read or, from #439, Slack Man.
    Only the first line counts: a hub line further down is words. Known
    limit: a person in the channel who writes another hub's line first is
    shown as posting via that hub (the channel is private, its people
    invited)."""
    if item.get("kind") not in ("message", "reply"):
        return None
    who, rest = _split_hub_line(item.get("text"))
    if not who or who["id"] == hub_id():
        return None
    return {**who, "text": rest}


def _plain(text) -> str:
    """A message's words as Slack may give them back: links ``<url|words>`` as
    their words, ``&amp;`` and the like undone, spaces and ``*``/``_`` aside."""
    s = re.sub(r"<([^<>|]*)\|([^<>]*)>", r"\2", str(text or ""))
    s = re.sub(r"<([^<>]*)>", r"\1", s)
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    return " ".join(re.sub(r"[*_~`]", "", s).split())


def _unsure_own(st: dict, item: dict) -> dict | None:
    """The post of this hub's own a Slack item is when Slack never gave its
    time back (Maybe sent, or sent with no time): one this hub recorded
    sending, with no time yet, whose words it carries."""
    who, rest = _split_hub_line(item.get("text"))
    if not who or who["id"] != hub_id():
        return None
    words = _plain(rest)
    for p in st["posts"].values():
        if p.get("ts") or not (p.get("wrote") or p.get("unsure") or p.get("state") == "sending"):
            continue
        mine = _plain(_split_hub_line(p.get("words"))[1])
        title = _plain((p.get("doc") or {}).get("title") or "")
        if (mine and words.startswith(mine)) or (not mine and title and title in words):
            return p
    return None


def own_post(st: dict, item: dict, now: float) -> bool:
    """Whether a Slack item is a post of this hub's own (#434): one this hub
    recorded sending: its time is one Slack gave back for a send, or, when
    Slack gave none back, it carries this hub's line and the words of a post
    still without a time. Never by author (two hubs may post as the same Slack
    user) and never by the hub line alone: a post with this hub's line that it
    did not send is a person's post. When it is, it is marked seen and, a
    top-level one, its thread watched: it is not shown again, replies to it are.

    ``item``: ``kind`` (message | reply | …), ``ts``, ``text`` and, when
    known, ``key`` (the seen key), whoever read it: this hub's channel read
    or, from #439, Slack Man. ``st``: the channel's saved state (under ``_LOCK``)."""
    ts = str(item.get("ts") or "")
    if item.get("kind") not in ("message", "reply") or not ts:
        return False
    if ts not in st["ownPosts"]:
        p = _unsure_own(st, item)
        if p is None:
            return False
        p["ts"] = ts
        st["ownPosts"] = (st["ownPosts"] + [ts])[-200:]
    if item.get("key"):
        st["seen"][item["key"]] = now
    if item.get("kind") == "message":
        st["threads"].setdefault(ts, float(ts))
    return True


_TS_ONLY = re.compile(r"\d{9,11}\.\d{6}")


def _ts_of_ref(ref: str) -> str:
    """The message time a Slack link (``…/p1700000000123456``) or a bare time names."""
    ref = str(ref or "").strip()
    if _TS_ONLY.fullmatch(ref):
        return ref
    m = re.search(r"/p(\d{10})(\d{6})(?:[?#]|$)", ref)
    return f"{m.group(1)}.{m.group(2)}" if m else ""


def reply_thread(item: dict) -> dict:
    """Where a reply to a Slack item goes: ``{threadTs, author, text, link}``.
    A reply to a top-level message (or a post of the PO's own) starts or joins
    its thread; a reply to a reply goes to that reply's thread, never to the
    channel. ``item``: ``kind``, ``ts``, ``parentTs`` (a reply's), ``author``,
    ``text``, ``permalink`` or ``link``, whoever read it: this hub's channel
    read or, from #439, Slack Man. Raises Refused for a canvas comment (a
    later step) or an item that is not a message."""
    kind = item.get("kind")
    if kind == "comment":
        raise Refused("a reply to a canvas comment is not possible yet (a later step): post in the "
                      "channel instead.")
    if kind not in ("message", "reply", "post") or not item.get("ts"):
        raise Refused("only a message or a reply in the channel can be replied to.")
    return {"threadTs": item.get("parentTs") or item["ts"], "author": _clean(item.get("author") or "")[:80],
            "text": _excerpt(item.get("text") or "", 200), "link": item.get("permalink") or item.get("link") or ""}


def _reply_target(room_id: str, ch: dict, ref: str) -> dict:
    """The thread a reply goes to: the Slack item ``ref`` names, as the PO got
    it from the channel (a message, a reply in a thread, or a post of its own).
    Raises Refused."""
    want = _ts_of_ref(ref)
    if not want:
        raise Refused("replyTo is the link at the end of a row the collaboration showed you, or its time.")
    room = _d.chatroom.get_room(room_id) or {}
    for m in reversed(room.get("messages") or []):
        sl = m.get("slack") if m.get("noticeKind") == NOTICE else None
        if not isinstance(sl, dict) or sl.get("ts") != want or sl.get("channel") != ch["id"]:
            continue
        if sl.get("kind") in ("message", "reply", "post", "comment"):
            return reply_thread(sl)
    raise Refused(f"no row {want} of this collaboration is in your chat: reply to one the hub showed you, "
                  "by the link at its end.")


def _project_channel(project_id: str) -> tuple[dict, dict]:
    proj = _d.find_project(project_id)
    ch = sanitize((proj or {}).get("slackChannel"))
    if not proj or not ch:
        raise Refused("this project has no Collaboration channel: the owner sets one in the project's settings.")
    if not _po_room(proj):
        raise Refused("this project has no PO chat.")
    return proj, ch


def _experimental() -> None:
    """#436: while Experimental is off the PO posts nothing."""
    if not experimental.enabled():
        raise Refused(experimental.REFUSAL)


def _document(proj: dict, document: str) -> dict:
    """The file a post sends: ``{path, rel, name, title, canvas, content}``;
    a path inside the project home (or its main checkout), absolute or
    relative to the home. Raises Refused."""
    home = os.path.realpath(_d.project_home(proj, create=False))
    roots = [home] + ([os.path.realpath(proj["path"])] if proj.get("path") else [])
    raw = os.path.expanduser(str(document).strip())
    path = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(home, raw))
    root = next((r for r in roots if path == r or path.startswith(r + os.sep)), "")
    if not root:
        raise Refused("document is a file in the project home.")
    if not os.path.isfile(path):
        raise Refused(f"no file {document} in the project home.")
    name = os.path.basename(path)
    stem, ext = os.path.splitext(name)
    out = {"path": path, "rel": ("home:" if root == home else "code:") + os.path.relpath(path, root),
           "name": name, "title": _clean(stem.replace("(", " ").replace(")", " "))[:120] or "Document",
           "canvas": ext.lower() in (".md", ".markdown"), "content": ""}
    if out["canvas"]:
        try:
            with open(path, encoding="utf-8") as f:
                out["content"] = f.read(CANVAS_MAX + 1)
        except (OSError, UnicodeDecodeError) as e:
            raise Refused(f"{name} cannot be read: {e}") from None
        if len(out["content"]) > CANVAS_MAX - 200:
            raise Refused(f"{name} is longer than {CANVAS_MAX - 200} characters: a canvas takes less.")
    return out


def _brake_count(st: dict, now: float) -> int:
    # Resume empties the log: no boundary at its time (#434 review 3).
    return sum(1 for t in st["sentLog"] if now - float(t) < BRAKE_WINDOW_S)


def _brake_why(chan: str) -> str:
    return (f"Sharing is paused: this hub sent {BRAKE_POSTS} times in an hour through the collaboration. "
            "Nothing more goes until the owner clicks Resume in the PO chat.")


OWNER = "owner"     # ``by`` of a post the owner shared from the page (``share``)
# #459 (a #434 leftover): why a post may have gone, in words without Slack.
UNSURE_WHY = ("it went out, but the hub could not confirm that it arrived. Ask your collaborator "
              "whether it did before sharing it again.")


def share(project_id: str, message_id: str = "", path: str = "", note: str = "",
          now: float | None = None, background: bool = True) -> dict:
    """#434 (P506): the owner's Share to Slack, from the page. Exactly one
    thing: a message of the project's PO chat (its words, as they are) or a
    file (``path``: in the project home or its code; Markdown goes as a canvas
    and a post linking it, with ``note`` as the post's words). Nothing else of
    the chat is ever sent. Returns ``post``'s ``{"id", "kind"}``; raises
    Refused."""
    _experimental()
    proj, _ch = _project_channel(project_id)
    mid, path = str(message_id or "").strip(), str(path or "").strip()
    if bool(mid) == bool(path):
        raise Refused("share one message or one file.")
    if path:
        return post(project_id, note, document=path, by=OWNER, now=now, background=background)
    rid = _po_room(proj)
    room = _d.chatroom.get_room(rid) or {}
    m = next((x for x in room.get("messages") or [] if str(x.get("id") or "") == mid), None)
    if m is not None and m.get("noticeKind") == NOTICE:
        raise Refused("this row came from the collaboration or is about a share: it is not shared again.")
    # A PO chat's balloon is a transcript turn (<session>:<n>), a person's
    # message may be a room message: both as the page shows them.
    ref = _d.resolve_message_ref(rid, mid)
    if ref is None:
        raise Refused("no such message in this project's PO chat.")
    text = str(ref.get("text") or "")
    if not text.strip():
        raise Refused("the message has no words to share.")
    return post(project_id, text, by=OWNER, now=now, background=background)


def reply(project_id: str, message_id: str, text, now: float | None = None, background: bool = True) -> dict:
    """#434 (P508): the owner's Reply, from the page, on a row another hub
    shared (or a reply in its thread): ``text`` goes back in that post's
    thread and shows in the other hub's chat under what it answers. Returns
    ``post``'s ``{"id", "kind"}``; raises Refused."""
    _experimental()
    proj, ch = _project_channel(project_id)
    mid = str(message_id or "").strip()
    room = _d.chatroom.get_room(_po_room(proj)) or {}
    m = next((x for x in room.get("messages") or [] if str(x.get("id") or "") == mid), None)
    sl = (m or {}).get("slack") if (m or {}).get("noticeKind") == NOTICE else None
    if not isinstance(sl, dict) or sl.get("kind") not in ("message", "reply") or not sl.get("hub") \
            or sl.get("channel") != ch["id"] or not sl.get("ts"):
        raise Refused("only a row the collaboration shared with you can be replied to.")
    return post(project_id, text, reply_to=sl["ts"], by=OWNER, now=now, background=background)


def comment(project_id: str, path: str, line, text, now: float | None = None, background: bool = True) -> dict:
    """#434 (P508): the owner's comment, from the file view, on a file another
    hub shared (its copy in ``<Documents>/Shared/<hub>/``): it goes back in the
    thread of the post that carried the file, and shows in the other hub's
    chat under that file. ``line``: the commented line ("" for the whole
    file). Returns ``post``'s ``{"id", "kind"}``; raises Refused."""
    _experimental()
    proj, ch = _project_channel(project_id)
    want = os.path.realpath(os.path.expanduser(str(path or "").strip())) if str(path or "").strip() else ""
    with _LOCK:
        st = _state_for(project_id, ch)
        cp = next((c for c in st["copies"].values()
                   if want and os.path.realpath(str(c.get("path") or "")) == want), None)
    if cp is None:
        raise Refused("only a file the collaboration shared with you can be commented on for them.")
    if not cp.get("carrier"):
        raise Refused("this file came in before comments could go back: reply to its row in the PO chat.")
    body = str(text or "").replace("\r\n", "\n").strip()
    if not body:
        raise Refused("text is empty.")
    ln = " ".join(str(line or "").replace("”", "\"").replace("“", "\"").split())[:400]
    words = (f"💬 on “{ln}”: " if ln else "💬 on the file: ") + body
    return post(project_id, words, reply_to=cp["carrier"], by=OWNER, now=now, background=background,
                about={"name": os.path.basename(cp["path"]), "path": cp["path"], "line": ln})


def post(project_id: str, text, reply_to: str = "", document: str = "", by: str = "",
         now: float | None = None, background: bool = True, about: dict | None = None) -> dict:
    """A post in the project's channel (#434): what the owner asked the PO to
    post (its tool; ``by`` the PO) or shared from the page (``share``; ``by``
    ``OWNER``). A message, a reply in a thread (``reply_to``: the Slack link or
    time of a message the hub showed), or a document (``document``: a file in
    the project home; Markdown goes over as a canvas and a post linking it).
    Every post starts with the hub line. The send runs in the background; its
    outcome shows on the post's row, and the PO is told only of its own posts
    that failed. Returns ``{"id", "kind"}``; raises Refused (Experimental off,
    no channel, the brake)."""
    now = time.time() if now is None else now
    _experimental()
    proj, ch = _project_channel(project_id)
    body = str(text or "").replace("\r\n", "\n").strip()
    if not body and not document:
        raise Refused("text is empty.")
    if len(body) > POST_MAX - 400:
        raise Refused(f"text is longer than {POST_MAX - 400} characters.")
    doc = _document(proj, document) if document else None
    room_id = _po_room(proj)
    line = hub_line(proj.get("name") or "")
    rec = {"id": "sp-" + uuid.uuid4().hex[:10], "at": now, "by": str(by or "")[:40], "state": "sending",
           "why": "", "link": "", "ts": "", "kind": "doc" if doc else ("reply" if reply_to else "post"),
           "words": mark(body, line) if body else ""}
    if reply_to:
        rec["parent"] = _reply_target(room_id, ch, reply_to)
        rec["threadTs"] = rec["parent"]["threadTs"]
    if doc:
        rec["doc"] = {k: doc[k] for k in ("rel", "name", "title", "canvas", "path")}
    with _LOCK:
        st = _state_for(project_id, ch)
        chan = _chan_label(ch, st)
        if st["brake"].get("on"):
            raise Refused(_brake_why(chan))
        if _brake_count(st, now) >= BRAKE_POSTS:
            meta = {"noticeKind": NOTICE, "slack": {"kind": "brake", "channel": ch["id"],
                                                    "channelName": ch.get("name") or st.get("name") or "",
                                                    "posts": BRAKE_POSTS}}
            msg = _d.chatroom.post_notice(room_id, SENDER, _brake_why(chan), meta)
            if not msg:
                # No row, no Resume to click: the brake does not turn on; this
                # post is refused and the next one tries the row again.
                _log(f"posting in {chan} refused: {BRAKE_POSTS} posts in an hour, the brake row not written")
                raise Refused(f"this hub sent {BRAKE_POSTS} times in an hour through the collaboration: this was "
                              "not sent (the brake row could not be written to your chat).")
            st["brake"] = {"on": True, "at": now, "resetAt": st["brake"].get("resetAt") or 0.0,
                           "mid": str(msg.get("id") or "") if isinstance(msg, dict) else "", "resumedAt": 0.0}
            _save(project_id, st)
            _log(f"posting in {chan} paused: {BRAKE_POSTS} posts in an hour")
            raise Refused(_brake_why(chan))
        if doc and doc["canvas"]:
            rec["doc"]["update"] = bool((st["docs"].get(doc["rel"]) or {}).get("id"))
        shown = (rec["words"] or line) + (f"\n{_doc_words(rec, '')}" if doc else "")
        meta = {"noticeKind": NOTICE, "slack": {
            "kind": "outgoing", "postId": rec["id"], "postKind": rec["kind"], "channel": ch["id"],
            "by": OWNER if rec["by"] == OWNER else "po",
            "channelName": ch.get("name") or st.get("name") or "", "text": _split_hub_line(shown)[1],
            "hubLine": line, "threadTs": rec.get("threadTs") or "",
            "parentAuthor": (rec.get("parent") or {}).get("author", ""),
            "parentText": (rec.get("parent") or {}).get("text", ""),
            "parentLink": (rec.get("parent") or {}).get("link", ""),
            **({"fileComment": {k: str((about or {}).get(k) or "") for k in ("name", "path", "line")}}
               if about else {}),
            **({"doc": {"name": doc["name"], "title": doc["title"], "canvas": doc["canvas"],
                        "path": doc["path"]}} if doc else {})}}
        # P510: the row names the collaborator, never Slack.
        name = collaborator(st)
        if about:
            what = f"commented on {about.get('name') or 'the file'}" + (
                f", on the line “{about['line']}”" if about.get("line") else "")
            words = _FILE_COMMENT.match(_split_hub_line(shown)[1]).group("text").strip()
        else:
            what = (f"replied to {rec['parent'].get('author') or name}" if reply_to
                    else f"shared with {name}" if rec["by"] == OWNER else f"sent to {name}")
            words = _split_hub_line(shown)[1]
        who = "**You**" if rec["by"] == OWNER else "**PO**"
        asked = "" if rec["by"] == OWNER else " (you asked)"
        msg = _d.chatroom.post_notice(room_id, SENDER, f"{who} {what}{asked}: {words}", meta)
        if not msg:
            raise Refused("the post could not be written to the PO chat; nothing was posted.")
        rec["mid"] = str(msg.get("id") or "") if isinstance(msg, dict) else ""
        st["posts"][rec["id"]] = rec
        st["sentLog"] = [t for t in st["sentLog"] if now - float(t) <= BRAKE_WINDOW_S] + [now]
        _prune_posts(st, now)
        _save(project_id, st)
    _log(f"{'the owner shares' if rec['by'] == OWNER else 'the PO posts'} a {rec['kind']} in {chan} ({rec['id']})")
    content = doc["content"] if doc else ""
    if background:
        threading.Thread(target=_send, args=(project_id, rec["id"], ch, content), daemon=True,
                         name="slack-send").start()
    else:
        _send(project_id, rec["id"], ch, content)
    return {"id": rec["id"], "kind": rec["kind"]}


def resume(project_id: str, now: float | None = None) -> dict:
    """The owner's Resume on the brake row: posting starts again, the count afresh."""
    now = time.time() if now is None else now
    _experimental()
    proj, ch = _project_channel(project_id)
    with _LOCK:
        st = _state_for(project_id, ch)
        if not st["brake"].get("on"):
            raise Refused("posting is not paused.")
        st["brake"].update(on=False, resetAt=now, resumedAt=now)
        st["sentLog"] = []      # the count starts afresh: nothing before Resume counts
        _save(project_id, st)
        out = brake_of(proj, st)
    _log(f"posting in {_chan_label(ch, st)} resumed")
    return out


def brake_of(project: dict, st: dict | None = None) -> dict | None:
    """What the brake row shows: ``{on, at, resumedAt, mid, posts}``; None
    when it never stopped posting (or Experimental is off)."""
    ch = sanitize((project or {}).get("slackChannel"))
    if not ch or not experimental.enabled():
        return None
    if st is None:
        with _LOCK:
            st = _state_for(project["id"], ch)
    b = st["brake"]
    if not b.get("at"):
        return None
    return {"on": bool(b.get("on")), "at": b.get("at") or 0.0, "resumedAt": b.get("resumedAt") or 0.0,
            "mid": b.get("mid") or "", "posts": BRAKE_POSTS}


def share_info(project: dict) -> dict | None:
    """What the PO chat needs for its "Share with <collaborator>…" (P511):
    ``{projectId, collaborator}``; None while Experimental is off or the
    project has no channel or no PO chat."""
    ch = sanitize((project or {}).get("slackChannel"))
    if not ch or not experimental.enabled() or not _po_room(project):
        return None
    with _LOCK:
        st = _state_for(project["id"], ch)
        return {"projectId": project["id"], "collaborator": collaborator(st)}


def _inside(path: str, root: str) -> bool:
    return bool(root) and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))


def file_share(path: str) -> dict | None:
    """What the file view needs to share a file or comment on a shared copy
    (P511): ``{projectId, collaborator, received}`` for the first project
    with a channel whose home, checkout or Documents folder holds ``path``;
    ``received``: ``{from, hub}`` when it is a copy another hub shared (its
    comments go back to them), else None. None while Experimental is off or
    no such project holds it."""
    if not experimental.enabled() or not str(path or "").strip():
        return None
    real = os.path.realpath(os.path.expanduser(str(path)))
    if not os.path.isfile(real):
        return None
    for proj in _projects():
        roots = []
        try:
            roots.append(os.path.realpath(_d.project_home(proj, create=False)))
            roots.append(os.path.realpath(_d.project_documents_dir(proj, persist=False)))
        except Exception:      # noqa: BLE001 — a project without a home holds nothing
            pass
        if proj.get("path"):
            roots.append(os.path.realpath(proj["path"]))
        if not any(_inside(real, r) for r in roots):
            continue
        ch = sanitize(proj.get("slackChannel"))
        if not ch:             # _projects() already leaves these out; kept local, as in share_info()
            continue
        with _LOCK:
            st = _state_for(proj["id"], ch)
            cp = next((c for c in st["copies"].values()
                       if os.path.realpath(str(c.get("path") or "")) == real), None)
            received = None
            if cp is not None:
                hub, hid = str(cp.get("hub") or ""), str(cp.get("hubId") or "")
                peers = st.get("peers") or {}
                key = hid if isinstance(peers.get(hid), dict) else next(
                    (k for k, v in peers.items()
                     if isinstance(v, dict) and str(v.get("hub") or "") == hub and v.get("name")), None)
                peer = peers.get(key) if key else None
                received = {"from": (peer_label(st, key, peer.get("name"), peer.get("hub")) if peer and peer.get("name")
                                     else hub or "the collaboration"), "hub": hub,
                            "canComment": bool(cp.get("carrier"))}
            return {"projectId": proj["id"], "collaborator": collaborator(st), "received": received}
    return None


def _prune_posts(st: dict, now: float) -> None:
    st["posts"] = {k: p for k, p in st["posts"].items()
                   if p.get("state") == "sending" or now - float(p.get("doneAt") or p.get("at") or 0) <= KEEP_DONE_S}


def _tell(st: dict, p: dict, what: str, now: float) -> None:
    """The PO is told what became of its post, in its next [slack] line; a
    share of the owner's is not the PO's: its row says it all."""
    if p.get("by") == OWNER:
        return
    st["queue"].append({"key": f"o:{p['id']}:{what[:40]}", "at": now, "kind": "outcome", "author": what,
                        "text": _excerpt(_split_hub_line(p.get("words"))[1], 120), "link": p.get("link") or ""})


def view(p: dict) -> dict:
    """What the PO chat shows of a post: its state and, once sent, its link."""
    return {"id": p["id"], "state": p["state"], "kind": p["kind"], "why": p.get("why") or "",
            "link": p.get("link") or "", "at": p.get("at") or 0, "doneAt": p.get("doneAt") or 0,
            "canvasLink": (p.get("doc") or {}).get("link") or "", "unsure": bool(p.get("unsure"))}


def posts_of(project: dict) -> dict:
    """``{post id: view}`` of the PO's posts, for its chat; {} while
    Experimental is off (#436: nothing shows)."""
    ch = sanitize((project or {}).get("slackChannel"))
    if not ch or not experimental.enabled():
        return {}
    with _LOCK:
        st = _state_for(project["id"], ch)
    return {k: view(p) for k, p in st["posts"].items()}


def _update(project_id: str, ch: dict, pid: str, **fields) -> dict | None:
    """Changes one post in the saved state (under the lock); None when it is gone."""
    with _LOCK:
        st = _state_for(project_id, ch)
        p = st["posts"].get(pid)
        if p is None:
            return None
        p.update(fields)
        _save(project_id, st)
        return copy.deepcopy(p)


def _doc_words(p: dict, link: str) -> str:
    """The post's line that names its document: a canvas by its id (the link
    may be missing), or a file that stays on this hub."""
    d = p.get("doc") or {}
    if not d:
        return ""
    if d.get("canvas"):
        fid = d.get("canvasId") or ""
        head = f"📄 {d['title']}" + (f" (canvas {fid}{', updated' if d.get('update') else ''})" if fid else "")
        return head + (f"\n{link}" if link else "")
    return f"📎 {d['name']} stays on its owner's hub: only Markdown files can be shared."


def _send(project_id: str, pid: str, at_post: dict, content: str = "") -> None:
    """Makes the post's writes, each a run of its own (slack_reader.write):
    a document's canvas first (made, or replaced whole), then the message.
    ``at_post``: the channel as it was when the PO posted, so a post whose
    channel or PO chat is gone by now is not left "sending"."""
    now = time.time()
    try:
        proj, ch = _project_channel(project_id)
    except Refused as e:
        _update(project_id, at_post, pid, state="failed", why=f"Not sent: {_clean(str(e))[:300]}",
                doneAt=time.time(), failCode="refused")
        return
    with _LOCK:
        st = _state_for(project_id, ch)
        p = copy.deepcopy(st["posts"].get(pid))
        prefix = st["prefix"]
        known = dict(st["docs"].get((p or {}).get("doc", {}).get("rel") or "") or {})
    if p is None or p["state"] != "sending":
        return
    line = hub_line(proj.get("name") or "")
    try:
        link = ""
        if (p.get("doc") or {}).get("canvas"):
            prefix, link = _send_canvas(project_id, ch, p, known, mark(content, line), prefix)
        words = p.get("words") or line
        if p.get("doc"):
            words = f"{words}\n{_doc_words(p, link)}"
        prefix = _send_message(project_id, ch, p, mark(words, line), prefix, now)
        done = _update(project_id, ch, pid, state="sent", doneAt=time.time(), why="")
        if done:
            with _LOCK:
                st = _state_for(project_id, ch)
                st["prefix"] = prefix or st["prefix"]
                _save(project_id, st)
            _log(f"{done['kind']} {pid} sent to {_chan_label(ch, st)}")
    except (slack_reader.ReadError, Refused) as e:
        why = _clean(str(e))[:400]
        code = getattr(e, "code", "")
        lead = "Maybe sent" if code == "unsure" else "Not sent"
        if code == "unsure":
            _log(f"{pid} maybe sent: {why[:300]}")
            why = UNSURE_WHY     # #459: the row's words never name Slack nor send anyone to look there
        failed = _update(project_id, ch, pid, state="failed", why=f"{lead}: {why}", doneAt=time.time(),
                         failCode=code or "refused", unsure=code == "unsure")
        with _LOCK:
            st = _state_for(project_id, ch)
            if getattr(e, "prefix", ""):
                st["prefix"] = e.prefix
            if failed:
                _tell(st, failed, f"your Slack post was not sent ({why[:120]})"
                      if lead == "Not sent" else f"your Slack post may be in Slack ({why[:120]})", time.time())
            _save(project_id, st)
        _log(f"{pid} not sent: {why[:200]}")
    except Exception as e:      # never leave a post "sending" for good
        why = _clean(str(e))[:300]
        if p.get("posted"):
            # In Slack already: only the hub's own notes after it failed.
            out = _update(project_id, ch, pid, state="sent", doneAt=time.time(),
                          why=f"Sent; the hub could not finish its notes of it ({why}).")
        elif p.get("wrote"):
            out = _update(project_id, ch, pid, state="failed", unsure=True, failCode="unsure", doneAt=time.time(),
                          why=f"Maybe sent: {UNSURE_WHY}")
        else:
            out = _update(project_id, ch, pid, state="failed", doneAt=time.time(), why=f"Not sent: {why}")
        if out and out["state"] == "failed":
            with _LOCK:
                st = _state_for(project_id, ch)
                _tell(st, out, f"your Slack post: {out['why'][:120]}", time.time())
                _save(project_id, st)
        _log(f"{pid} send error: {str(e)[:200]}")


def _send_canvas(project_id: str, ch: dict, p: dict, known: dict, content: str, prefix: str) -> tuple[str, str]:
    """A document's canvas: made the first time, replaced whole (``section_id``
    "") when the same file is sent again. Returns (prefix, its link)."""
    d = p["doc"]
    fid, link = known.get("id") or "", known.get("link") or ""
    if fid:
        sent, prefix = slack_reader.write(slack_reader.Write(
            slack_reader.UPDATE_CANVAS, content, canvas_id=fid, section_id=""), prefix)
        p["wrote"] = True
        update = True
    else:
        sent, prefix = slack_reader.write(slack_reader.Write(
            slack_reader.CREATE_CANVAS, content, title=d["title"]), prefix)
        p["wrote"] = True
        if not sent.canvas_id:
            raise slack_reader.ReadError("the answer named no canvas: it may have been made.", "unsure")
        fid, update = sent.canvas_id, False
        link = sent.link if "/docs/" in (sent.link or "") else ""
    if not link and ch.get("workspace") and ch.get("team"):
        link = f"https://{ch['workspace']}/docs/{ch['team']}/{fid}"
    d.update(canvasId=fid, link=link, update=update)
    with _LOCK:
        st = _state_for(project_id, ch)
        st["docs"][d["rel"]] = {"id": fid, "link": link, "title": d["title"], "at": time.time()}
        st["canvases"].setdefault(fid, {"title": _clean(d["title"])[:200], "at": time.time(),
                                        **({"url": link} if link else {})})
        st["prefix"] = prefix or st["prefix"]
        q = st["posts"].get(p["id"])
        if q is not None:
            q["doc"] = dict(d)
            q["wrote"] = True
        _save(project_id, st)
    return prefix, link


def _send_message(project_id: str, ch: dict, p: dict, text: str, prefix: str, now: float) -> str:
    """One message to the channel (a reply when the post has a thread);
    noted at once, also when Slack took it unchecked (then raised as unsure)."""
    try:
        sent, prefix = slack_reader.write(slack_reader.Write(
            slack_reader.SEND, text, channel=ch["id"], thread_ts=p.get("threadTs") or ""), prefix)
    except slack_reader.ReadError as e:
        if e.code == "unsure" and e.sent is not None and e.sent.ts:
            p["wrote"] = True
            _posted(project_id, ch, p, e.sent, text, now)
        raise
    p["wrote"] = True
    _posted(project_id, ch, p, sent, text, now)
    return prefix


def _posted(project_id: str, ch: dict, p: dict, sent, text: str, now: float) -> None:
    """A message is in the channel: noted as this hub's own (never shown
    back), its thread watched, and a hidden row that its replies join; the
    thread line shows on the PO's own row (``rowMid``)."""
    ts = sent.ts
    thread = p.get("threadTs") or ""
    link = sent.link or (slack_reader.link_for(ch.get("workspace") or "", ch["id"], ts, thread) if ts else "")
    fields = {"posted": True, "postedAt": time.time(), "ts": ts, "link": link, "wrote": True}
    with _LOCK:
        st = _state_for(project_id, ch)
        q = st["posts"].get(p["id"])
        if q is not None:
            q.update(fields)
        if ts:
            st["ownPosts"] = (st["ownPosts"] + [str(ts)])[-200:]
            st["threads"].setdefault(str(thread or ts), float(thread or ts))
        _save(project_id, st)
    p.update(fields)
    proj = _d.find_project(project_id) or {}
    room_id = _po_room(proj)
    if ts and room_id:
        key = f"r:{thread}:{ts}" if thread else f"m:{ts}"
        chan = f"#{ch.get('name')}" if ch.get("name") else ch["id"]
        words = _split_hub_line(text)[1]
        _d.chatroom.post_notice(room_id, SENDER, f"Sent: {words}" + (f" — {link}" if link else ""), {
            "noticeKind": NOTICE, "slackKey": key, "outsideThread": thread_key(ch["id"], thread or ts),
            "slack": {"kind": "post", "postId": p["id"], "rowMid": p.get("mid") or "",
                      "author": "PO", "authorId": "", "channel": ch["id"], "channelName": ch.get("name") or "",
                      "ts": ts, "parentTs": thread, "permalink": link, "text": _text(words)}})


# ---------------------------------------------------------------------------
# Step 2: a canvas from another hub, copied into the project's Documents
# ---------------------------------------------------------------------------

_DOC_POST = re.compile(r"📄[ \t]*(?P<title>[^\n]+?)[ \t]*\(canvas (?P<id>F[A-Z0-9]{8,})(?P<upd>, updated)?\)")


def doc_of(text) -> dict | None:
    """The canvas a hub's post names: ``{id, title}``, by its ``📄 <title>
    (canvas F…)`` line or, failing that, a canvas link; None without one."""
    s = str(text or "")
    m = _DOC_POST.search(s)
    if m:
        return {"id": m.group("id"), "title": _clean(m.group("title"))[:120]}
    m = _CANVAS_LINK.search(s)
    return {"id": m.group(1), "title": ""} if m else None


def canvas_content(raw) -> str:
    """A canvas read's Markdown: a JSON answer's ``content`` / ``markdown`` /
    ``canvas`` / ``text`` field (at the top or one level down), else its
    longest text, else the whole answer (its layout has not been seen live)."""
    s = str(raw or "")
    try:
        data = json.loads(s)
    except ValueError:
        return s
    keys = ("content", "markdown", "canvas", "text")
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), str):
                return data[k]
        for v in data.values():
            if isinstance(v, dict):
                for k in keys:
                    if isinstance(v.get(k), str):
                        return v[k]
        texts = [v for v in data.values() if isinstance(v, str)]
        if texts:
            return max(texts, key=len)
    return data if isinstance(data, str) else s


def _read_canvases(fids: list, prefix: str) -> tuple[dict, str]:
    """``{canvas id: its Markdown}`` of the canvases other hubs' posts name,
    in one read run; a canvas that cannot be read is left out."""
    if not fids:
        return {}, prefix
    qs = [slack_reader.Query(f"canvas:{f}", "canvas", {"canvas_id": f}) for f in fids]
    res, prefix = slack_reader.run(qs, prefix)
    out = {}
    for f in fids:
        raw = res.raw.get(f"canvas:{f}")
        err = res.errors.get(f"canvas:{f}")
        if raw is not None and not (err is not None and err.code == "slack_error"):
            out[f] = canvas_content(raw)
    return out, prefix


def _copy_canvas(project: dict, st: dict, fid: str, hub: str, title: str, content: str,
                 carrier: str = "", folder: str = "", hub_id_: str = "") -> dict | None:
    """Writes a canvas from another hub to ``<Documents>/Shared/<folder>/<title>.md``
    (the same file again for the same canvas; P510: no Slack in the path).
    ``folder``: how that hub is shown, its person's name (P515: with its
    machine when the person has two hubs here); ``hub``, its line's hub part,
    only without one. A copy made before keeps its path, folder and all.
    ``carrier``: the time of the post that brought it, where a comment made
    in the file view goes back (``comment``). Returns ``{path, title, updated}``."""
    import file_names
    _, body = _split_hub_line(content)
    old = st["copies"].get(fid) or {}
    path = old.get("path") or ""
    if not path or not os.path.isabs(path):
        base = os.path.join(_d.project_documents_dir(project, persist=False), "Shared",
                            file_names._slug(folder or hub) or "hub")
        stem = file_names._slug(title) or fid.lower()
        path = os.path.join(base, stem + ".md")
        n = 2
        taken = {c.get("path") for c in st["copies"].values()}
        while path in taken or os.path.exists(path):
            path = os.path.join(base, f"{stem}-{n}.md")
            n += 1
    root = os.path.realpath(_d.project_documents_dir(project, persist=False))

    def inside() -> None:
        # #434 review 3: a folder or file on the way that is a link out of
        # Documents (made there before) is never written through.
        real = os.path.realpath(path)
        if os.path.commonpath([root, real]) != root or os.path.realpath(path + ".tmp") != real + ".tmp":
            raise OSError(f"{path} is not inside the Documents folder")
    try:
        inside()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        inside()
        tmp = path + ".tmp"
        durable.write_tmp(tmp, body if body.endswith("\n") else body + "\n")
        os.replace(tmp, path)
    except OSError as e:
        _log(f"canvas {fid} not copied: {e}")
        return None
    st["copies"][fid] = {"path": path, "title": title, "hub": hub, "hubId": hub_id_ or old.get("hubId") or "",
                         "at": time.time(),
                         "carrier": carrier or old.get("carrier") or ""}
    return {"path": path, "title": title or os.path.basename(path), "updated": bool(old)}


# ---------------------------------------------------------------------------
# Waking the PO
# ---------------------------------------------------------------------------

def _po_state(room_id: str) -> tuple[str, object]:
    """("stopped" | "busy" | "idle", its terminal), under the rotation gate."""
    rot, cr = _d.rotation, _d.chatroom
    room = cr.get_room(room_id)
    if room is None:
        return "stopped", None
    ident = cr.po_identity(room)
    part = cr.participant(room, ident) if ident else None
    if not part:
        return "stopped", None
    if rot.is_rotating(room_id, ident) or rot.awaiting_handover(room_id, ident):
        return "busy", None
    sess = rot._pty(part)
    if sess is None:
        return "stopped", None
    tpath, reader = rot._transcript_of(part)
    if not rot._idle(part, reader(tpath)) or rot._submitted_lately(sess):
        return "busy", sess
    return "idle", sess


def deliver(project: dict, now: float | None = None) -> list[dict]:
    """Types what became of the PO's own posts into it, once it is idle."""
    if not experimental.enabled():
        return []          # #436: no [slack] wake while Experimental is off (the queue is kept)
    now = time.time() if now is None else now
    ch = sanitize(project.get("slackChannel"))
    room_id = _po_room(project)
    if not ch or not room_id:
        return []
    pid = project["id"]
    with _LOCK:
        st = _state_for(pid, ch)
        if not st["queue"] or not _state_file(pid).exists():
            return []
        # #434 (P506): only what became of the PO's own posts is typed into it,
        # as soon as it is idle; what comes from the channel never is (a queue
        # saved before keeps no such item).
        st["queue"] = [q for q in st["queue"]
                       if q.get("kind") == "outcome" and now - float(q.get("at") or 0) <= MAX_AGE_S]
        if not st["queue"]:
            _save(pid, st)
            return []
        told, typed = [], False
        try:
            with _d.rotation.GATE:
                state, sess = _po_state(room_id)
                if state == "idle":
                    line, told = wake_line(st["queue"], _chan_label(ch, st))
                    # #436: asked again right before typing: it may have been switched off meanwhile.
                    typed = bool(line) and experimental.enabled() and _d._type_input(sess, line)
        except Exception as e:
            _log(f"not delivered: {str(e)[:200]}")
        if typed:
            keys = {t["key"] for t in told}
            st["queue"] = [q for q in st["queue"] if q["key"] not in keys]
            st["lastWake"] = now
            _log(f"{len(told)} Slack item(s) typed into the idle PO")
        _save(pid, st)
        return told if typed else []


# ---------------------------------------------------------------------------
# The schedule
# ---------------------------------------------------------------------------

def poll_min() -> int:
    v = (_d.load_settings() or {}).get("slackPollMin", DEFAULT_POLL_MIN)
    return clamp_poll(v) or DEFAULT_POLL_MIN


def clamp_poll(v) -> int | None:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return None
    return v if v in POLL_CHOICES else min(POLL_CHOICES, key=lambda c: abs(c - v))


def _projects() -> list[dict]:
    return [p for p in _d.load_projects() if sanitize(p.get("slackChannel")) and _po_room(p)]


def _due(project: dict, now: float) -> bool:
    ch = sanitize(project.get("slackChannel"))
    with _LOCK:
        st = _state_for(project["id"], ch)
    last = float(st["lastTry"])
    if st["status"].get("state") in ("not_connected", "not_signed_in", "failed"):
        return now - last >= RETRY_DOWN_S
    if project["id"] in _WOKE and now - last >= WAKE_READ_S:
        return True
    return now - last >= poll_min() * 60


def _note_wakes(projects: list[dict]) -> None:
    """A PO that went from idle (or stopped) to busy since the last look has woken."""
    for p in projects:
        rid = _po_room(p)
        try:
            with _d.rotation.GATE:
                busy = _po_state(rid)[0] == "busy"
        except Exception:
            continue
        if busy and not _PO_BUSY.get(rid, True):
            _WOKE.add(p["id"])
        _PO_BUSY[rid] = busy


def _read_due(projects: list[dict], now: float) -> None:
    try:
        for p in projects:
            if _due(p, now):
                _WOKE.discard(p["id"])
                try:
                    read_project(p, now)
                except Exception as e:
                    _log(f"read error: {str(e)[:200]}")
    finally:
        _READING.release()


def maybe_tick(background: bool = True) -> None:
    """Called from the progress check's loop: once a minute, reads the channels
    that are due (on a thread of their own: a run takes seconds) and wakes the
    POs that have something queued."""
    global _LAST
    now = time.time()
    if now - _LAST < TICK_S:
        return
    _LAST = now
    if not experimental.enabled():
        _WOKE.clear()
        _PO_BUSY.clear()
        return             # #436: Slack is experimental: nothing is read, nothing wakes
    if not _join().due(now):
        pass
    elif background:
        # #459: the answers to this hub's join requests (no project yet), on a thread of their own
        threading.Thread(target=_join().read_joins, args=(now,), daemon=True, name="slack-joins").start()
    else:
        _join().read_joins(now)
    projects = _projects()
    if not projects:
        return
    _note_wakes(projects)
    if any(_due(p, now) for p in projects) and _READING.acquire(blocking=False):
        if background:
            threading.Thread(target=_read_due, args=(projects, now), daemon=True, name="slack-read").start()
        else:
            _read_due(projects, now)
    for p in projects:
        try:
            deliver(p, now)
        except Exception as e:
            _log(f"deliver error: {str(e)[:200]}")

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

**In the PO chat.** Each item is a notice in the PO's room (``noticeKind``
``slack``) with who wrote it, where (the channel, the thread it answers, the
canvas line it comments on) and its Slack link; ``outsideThread`` puts a thread
reply or a further comment in the PO thread of its parent. The PO is woken by
ONE ``[slack] N new in #channel: …`` line naming everything new, at most every
``WAKE_MIN_S`` (15 min), only when it is idle; a stopped PO is not started (it
is told when it runs again, within a day).

**Rule 5.** Nothing from Slack starts, stops or changes a task: this module
writes notices and types one line, nothing else. Slack text is flattened to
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
WAKE_MIN_S = 15 * 60        # the PO is woken by Slack at most this often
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
POSTS_PER_DAY = 6           # #434, rule 3: the PO's posts per channel per calendar day (hub time)
OWN_TEXT_S = 2 * 86400      # a sent post's words are known this long (its read-back may lack its time)
KEEP_DONE_S = 14 * 86400    # a sent or discarded proposal is kept this long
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
SHARED = ("queue", "lastWake", "proposals", "ownPosts", "ownTexts", "statusCanvas")
_PO_BUSY: dict[str, bool] = {}  # PO room -> busy at the last look (a wake is idle -> busy)
_WOKE: set[str] = set()         # project ids whose PO woke since their last read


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
            "comments": {}, "ownPosts": [], "ownTexts": [], "proposals": {}, "statusCanvas": {},
            "prefix": "", "queue": [], "lastWake": 0.0,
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
            # #434: today's posts and the Status canvas, for the settings row
            "postsToday": _sent_today(st, time.time()), "postsPerDay": POSTS_PER_DAY,
            "statusCanvas": {k: st["statusCanvas"].get(k) or "" for k in ("id", "link", "title")}
            if st["statusCanvas"].get("id") else None}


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
    """A message the PO posted (after the owner's click) is not delivered back
    to it: known by its time, and by its words when the answer gave no time."""
    proj = _d.find_project(project_id)
    ch = sanitize((proj or {}).get("slackChannel"))
    if not ch:
        return
    with _LOCK:
        st = _state_for(project_id, ch)
        _note_own(st, ts, text, time.time())
        _save(project_id, st)


def _note_own(st: dict, ts: str, text: str, now: float) -> None:
    if ts:
        st["ownPosts"] = (st["ownPosts"] + [str(ts)])[-200:]
        st["threads"].setdefault(str(ts), float(ts))
        return
    # No time came back: its words, to know it once when it is read back.
    words = _own_words(text)
    if words:
        st["ownTexts"] = [o for o in st["ownTexts"] if now - float(o.get("at") or 0) <= OWN_TEXT_S][-50:]
        st["ownTexts"].append({"w": words, "at": now})


def _own_words(text) -> str:
    """A post's words, as alike as Slack's copy of them: markup, links and 🤖 aside."""
    s = flatten(text)
    s = re.sub(r"\((https?://[^)\s]+)\)|https?://\S+", " ", s)
    s = re.sub(r"[*_~`>#\[\]()|]|🤖", " ", s)
    return " ".join(s.lower().split())[:300]


def own_post(st: dict, item: dict, now: float, by_words: bool = True) -> bool:
    """Whether a Slack item is a post of the PO's own, sent after the owner's
    click (#434): its time is one Slack gave back for a send, or (no time came
    back) its words are those of a send, once. When it is, it is marked seen
    and, a top-level one, its thread watched: it is not shown again, replies
    to it are.

    ``item``: ``kind`` (message | reply | …), ``ts``, ``text`` and, when known,
    ``key`` (the seen key), whoever read it: this hub's channel read or, from
    #439, Slack Man. ``st``: the channel's saved state (under ``_LOCK``).
    ``by_words`` False: by its time only (a word match is used up, so it is
    taken only on the state that is saved, just before a row is posted)."""
    ts = str(item.get("ts") or "")
    if item.get("kind") not in ("message", "reply") or not ts:
        return False
    if ts not in st["ownPosts"] and not (by_words and _take_own_text(st, item.get("text"), ts)):
        return False
    if item.get("key"):
        st["seen"][item["key"]] = now
    if item.get("kind") == "message":
        st["threads"].setdefault(ts, float(ts))
    return True


def _take_own_text(st: dict, text, ts) -> bool:
    """Whether a message read is a post of the PO's sent with no time in
    Slack's answer: the same words, posted after it was sent (a few minutes of
    clock aside). Each such post is known once, then forgotten, so a guest
    writing the same words later is shown."""
    words = _own_words(text)
    if not words:
        return False
    for i, o in enumerate(st.get("ownTexts") or []):
        if o.get("w") == words and float(ts) >= float(o.get("at") or 0) - 300:
            del st["ownTexts"][i]
            return True
    return False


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


def _text(text) -> str:
    """A Slack message's words as kept in the PO chat: plain, lines kept."""
    lines = [_clean(ln) for ln in flatten(text).splitlines()]
    s = "\n".join(lines).strip()
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s if len(s) <= TEXT_MAX else s[:TEXT_MAX].rstrip() + "…"


def _excerpt(text, n: int = EXCERPT) -> str:
    s = _clean(flatten(text))
    return s if len(s) <= n else s[:n].rstrip() + "…"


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
    for fid in list(st["canvases"])[:MAX_CANVASES]:
        q.append(slack_reader.Query(f"canvas:{fid}", "canvas", {"canvas_id": fid}))
    for key in _pick(st["comments"], st["readAt"], "c:", lambda k: float(st["comments"][k].get("at") or 0)):
        q.append(_comment_query(key, (st["tcur"].get(f"c:{key}") or {}).get("c") or ""))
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
        if own_post(st, {"kind": "message", "ts": m.ts, "text": m.text, "key": key}, now, by_words=False):
            continue
        if key in seen or m.bot:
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
        pt = _excerpt(parent.text, 200) if parent else known.get("t") or ""
        if parent:
            ans["parentWords"] = (pa, pt)
        for r in ans.get("replies") or []:
            key = f"r:{parent_ts}:{r.ts}"
            st["threads"][parent_ts] = max(float(st["threads"].get(parent_ts) or 0), float(r.ts))
            if (key in seen or f"m:{r.ts}" in seen or r.bot
                    or own_post(st, {"kind": "reply", "ts": r.ts, "text": r.text, "key": key}, now, by_words=False)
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


def _notice_text(it: dict, chan: str) -> str:
    if it["kind"] == "reply":
        where = f"replied in #{chan.lstrip('#')}'s thread of {it.get('parentAuthor') or 'a message'}"
    elif it["kind"] == "comment":
        title = it.get("canvasTitle") or "a canvas"
        where = f"commented on the canvas \"{title}\"" + (f" (on the line: {it['line']})" if it.get("line") else "")
    else:
        where = f"in {chan}"
    return f"**{it['author']}** {where} (Slack): {it['text']}" + (f" — {it['link']}" if it.get("link") else "")


def _wake_part(it: dict) -> str:
    who = it["author"]
    if it["kind"] == "outcome":
        return who          # what became of the PO's own proposal (#434)
    if it["kind"] == "reply":
        who += f" (reply in the thread \"{_excerpt(it.get('parentText'), 60)}\")"
    elif it["kind"] == "comment":
        who += f" (comment on the canvas \"{it.get('canvasTitle') or 'canvas'}\"" + (
            f", on the line \"{_excerpt(it['line'], 60)}\")" if it.get("line") else ")")
    return who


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
    problems, chan_ans = [], {}
    try:
        queries = _queries_a(ch, st)
        res, prefix = slack_reader.run(queries, st["prefix"])
        st["prefix"] = prefix or st["prefix"]
        if "channel" not in res.errors:
            st["prefix"] = _read_pages(res, queries, st["prefix"]) or st["prefix"]
        if "channel" in res.errors:
            raise res.errors["channel"]
        chan_ans = res.answers.get("channel") or {}
        items, new_threads, problems = _collect(ch, st, res, now)
        if new_threads:
            qb = [_comment_query(k) for k in new_threads]
            res_b, prefix = slack_reader.run(qb, st["prefix"])
            st["prefix"] = prefix or st["prefix"]
            st["prefix"] = _read_pages(res_b, qb, st["prefix"]) or st["prefix"]
            problems += _read_errors(st, res_b, now)
            items += _comments(ch, st, res_b, now)
            items.sort(key=lambda i: float(i["ts"]))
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
        for k in SHARED:
            st[k] = cur[k]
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
                continue
            it["link"] = _permalink(it, ch)
            meta = {"noticeKind": NOTICE, "slackKey": it["key"], "outsideThread": it["thread"],
                    "slack": {"kind": it["kind"], "author": it["author"], "authorId": it["authorId"],
                              "channel": ch["id"], "channelName": ch.get("name") or st.get("name") or "",
                              "ts": it["ts"], "parentTs": it.get("parentTs") or it.get("threadTs") or "",
                              "canvasId": it.get("canvasId") or "", "canvasTitle": it.get("canvasTitle") or "",
                              "line": it.get("line") or "", "permalink": it["link"], "text": it["text"]}}
            # #436: asked again before each row: switched off mid-loop, the rest
            # waits (the cursor stays) and is read again once it is on.
            if not experimental.enabled() or not _d.chatroom.post_notice(room_id, SENDER,
                                                                         _notice_text(it, chan), meta):
                failed = True
                break
            st["seen"][it["key"]] = now
            st["queue"].append({"key": it["key"], "at": now, "kind": it["kind"], "author": it["author"],
                                "text": it["text"], "link": it["link"], "line": it.get("line") or "",
                                "canvasTitle": it.get("canvasTitle") or "",
                                "parentText": it.get("parentText") or ""})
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
    if posted:
        _log(f"{len(posted)} new in {chan} posted to the PO chat")
    return posted


# ---------------------------------------------------------------------------
# Step 2: the PO's posts and the Status canvas, sent on the owner's click (#434)
# ---------------------------------------------------------------------------

class Refused(Exception):
    """A proposal or a click the hub turns down; the message says why, plainly."""


OPEN = ("pending", "sending", "failed")


def mark(text) -> str:
    """The text with 🤖 in its first line (rule 2), after a heading's ``#``s.
    Applied when the PO proposes and again at the click, so it cannot be left out."""
    s = str(text or "").replace("\r\n", "\n").strip("\n")
    lines = s.split("\n")
    if ROBOT in lines[0]:
        return s
    m = re.match(r"\s*#{1,6}\s+", lines[0])
    lines[0] = (m.group(0) + ROBOT + " " + lines[0][m.end():]) if m else (ROBOT + " " + lines[0])
    return "\n".join(lines)


def _counts(p: dict) -> bool:
    """Whether a proposal is a post (rule 3): a message, a reply, or the post
    that announces a new canvas. A canvas update is not."""
    return p.get("kind") in ("post", "reply") or (p.get("kind") == "canvas" and bool(p.get("create")))


def _same_day(a: float, b: float) -> bool:
    return time.localtime(a)[:3] == time.localtime(b)[:3]


def _sent_today(st: dict, now: float) -> int:
    return sum(1 for p in st["proposals"].values()
               if _counts(p) and p.get("posted") and _same_day(float(p.get("postedAt") or 0), now))


def posts_left(st: dict, now: float) -> int:
    """Posts the PO may still propose today: the day's 6, less those sent today
    and those still waiting for a click."""
    waiting = sum(1 for p in st["proposals"].values() if _counts(p) and p.get("state") in OPEN
                  and not p.get("posted"))
    return max(0, POSTS_PER_DAY - _sent_today(st, now) - waiting)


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
        raise Refused("replyTo is the Slack link (Open in Slack) or the time of a message the channel "
                      "showed you.")
    room = _d.chatroom.get_room(room_id) or {}
    for m in reversed(room.get("messages") or []):
        sl = m.get("slack") if m.get("noticeKind") == NOTICE else None
        if not isinstance(sl, dict) or sl.get("ts") != want or sl.get("channel") != ch["id"]:
            continue
        if sl.get("kind") in ("message", "reply", "post", "comment"):
            return reply_thread(sl)
    raise Refused(f"no Slack message {want} of this channel is in your chat: reply to one the hub "
                  "showed you, by its Open in Slack link.")


def _project_channel(project_id: str) -> tuple[dict, dict]:
    proj = _d.find_project(project_id)
    ch = sanitize((proj or {}).get("slackChannel"))
    if not proj or not ch:
        raise Refused("this project has no Collaboration channel: the owner sets one in the project's settings.")
    if not _po_room(proj):
        raise Refused("this project has no PO chat.")
    return proj, ch


def _proposal_text(p: dict, chan: str) -> str:
    if p["kind"] == "reply":
        head = f"PO proposes a reply in {chan}, in the thread of {p['parent'].get('author') or 'a message'}"
    elif p["kind"] == "canvas":
        head = (f"PO proposes the Status canvas \"{p['title']}\" for {chan}, and the post that links it"
                if p.get("create") else
                f"PO proposes a Status canvas update" + (f", section \"{p['section']}\"" if p.get("section")
                                                         else ", the whole canvas"))
    else:
        head = f"PO proposes a post in {chan}"
    return f"{head}. It waits for the owner's Send:\n\n{p['text']}"


def propose(project_id: str, text, reply_to: str = "", canvas: bool = False, section: str = "",
            title: str = "", announce: str = "", by: str = "", now: float | None = None) -> dict:
    """The PO proposes a post, a reply in a Slack thread, or a Status canvas
    change. Nothing reaches Slack: the proposal waits in the PO chat for the
    owner's Send (rule 1). Returns ``{"id", "kind", "postsLeft"}``; raises Refused."""
    now = time.time() if now is None else now
    _experimental()
    proj, ch = _project_channel(project_id)
    body = str(text or "").replace("\r\n", "\n").strip()
    if not body:
        raise Refused("text is empty.")
    limit = CANVAS_MAX if canvas else POST_MAX
    if len(body) > limit:
        raise Refused(f"text is longer than {limit} characters.")
    rec = {"id": "sp-" + uuid.uuid4().hex[:10], "text": mark(body), "at": now, "by": str(by or "")[:40],
           "state": "pending", "why": "", "link": "", "ts": "", "edited": False, "posted": False}
    room_id = _po_room(proj)
    if canvas:
        if reply_to:
            raise Refused("a canvas change is not a reply: leave replyTo out.")
        rec["kind"] = "canvas"
        rec["section"] = _clean(section)[:120]
        rec["title"] = _clean(title)[:120]
        rec["announce"] = str(announce or "").replace("\r\n", "\n").strip()[:POST_MAX]
    else:
        if section or title or announce:
            raise Refused("section, title and announce go with canvas: true.")
        rec["kind"] = "reply" if reply_to else "post"
        if reply_to:
            rec["parent"] = _reply_target(room_id, ch, reply_to)
            rec["threadTs"] = rec["parent"]["threadTs"]
    with _LOCK:
        st = _state_for(project_id, ch)
        if canvas:
            rec["create"] = not st["statusCanvas"].get("id")
            if rec["create"]:
                if rec["section"]:
                    raise Refused("the channel has no Status canvas yet: the first proposal makes it, "
                                  "whole (leave section out).")
                rec["title"] = rec["title"] or f"Status of {_chan_label(ch, st)}"
                if any(p.get("kind") == "canvas" and p.get("create") and p.get("state") in OPEN
                       for p in st["proposals"].values()):
                    raise Refused("a Status canvas already waits for the owner's Send: one canvas per "
                                  "channel. Have the owner send or discard it first.")
        if _counts(rec) and posts_left(st, now) <= 0:
            raise Refused(f"no posts left today: at most {POSTS_PER_DAY} a day in {_chan_label(ch, st)}, "
                          "counting those sent today and those waiting for a click (rule 3). Propose it "
                          "tomorrow, or have the owner discard one that waits.")
        chan = _chan_label(ch, st)
        meta = {"noticeKind": NOTICE, "slack": {
            "kind": "proposal", "proposal": rec["id"], "postKind": rec["kind"], "channel": ch["id"],
            "channelName": ch.get("name") or st.get("name") or "", "text": rec["text"],
            "threadTs": rec.get("threadTs") or "", "parentAuthor": (rec.get("parent") or {}).get("author", ""),
            "parentText": (rec.get("parent") or {}).get("text", ""),
            "parentLink": (rec.get("parent") or {}).get("link", ""),
            "canvasTitle": rec.get("title") or "", "section": rec.get("section") or "",
            "create": bool(rec.get("create"))}}
        msg = _d.chatroom.post_notice(room_id, SENDER, _proposal_text(rec, chan), meta)
        if not msg:
            raise Refused("the proposal could not be written to the PO chat; nothing was proposed.")
        rec["mid"] = str(msg.get("id") or "") if isinstance(msg, dict) else ""
        st["proposals"][rec["id"]] = rec
        _prune_proposals(st, now)
        _save(project_id, st)
        left = posts_left(st, now)
    _log(f"the PO proposed a {rec['kind']} for {chan} ({rec['id']})")
    return {"id": rec["id"], "kind": rec["kind"], "postsLeft": left, "create": bool(rec.get("create"))}


def _prune_proposals(st: dict, now: float) -> None:
    st["proposals"] = {k: p for k, p in st["proposals"].items()
                       if p.get("state") in OPEN or now - float(p.get("doneAt") or p.get("at") or 0) <= KEEP_DONE_S}


def _tell(st: dict, p: dict, what: str, now: float) -> None:
    """The PO is told what became of its proposal, in its next [slack] line."""
    st["queue"].append({"key": f"o:{p['id']}:{what}", "at": now, "kind": "outcome", "author": what,
                        "text": _excerpt(p.get("text"), 120), "link": p.get("link") or ""})


def _experimental() -> None:
    """#436: while Experimental is off the PO proposes nothing and no click sends."""
    if not experimental.enabled():
        raise Refused(experimental.REFUSAL)


def act(project_id: str, proposal_id: str, action: str, text=None, who: str = "",
        now: float | None = None, background: bool = True) -> dict:
    """The owner's click on a proposal: ``send`` (with ``text`` when edited)
    or ``discard``. Only the page calls it. Returns the proposal as the page
    shows it; raises Refused."""
    now = time.time() if now is None else now
    _experimental()
    proj, ch = _project_channel(project_id)
    with _LOCK:
        st = _state_for(project_id, ch)
        p = st["proposals"].get(str(proposal_id or ""))
        if p is None:
            raise Refused("no such proposal (it may be older than two weeks).")
        if p["state"] not in ("pending", "failed"):
            raise Refused(f"this proposal is already {p['state']}.")
        if action == "discard":
            p.update(state="discarded", doneAt=now, why="")
            _tell(st, p, "the owner discarded your Slack proposal", now)
            _save(project_id, st)
            return view(p, st, now)
        if action != "send":
            raise Refused("action is send or discard.")
        if p.get("unsure") or p.get("posted"):
            raise Refused("it may be in Slack already: look in the channel. If it is not there, discard "
                          "this and have the PO propose it again.")
        if text is not None:
            body = str(text).replace("\r\n", "\n").strip()
            if not body:
                raise Refused("the text is empty.")
            if len(body) > (CANVAS_MAX if p["kind"] == "canvas" else POST_MAX):
                raise Refused("the text is too long.")
            if mark(body) != p["text"]:
                p["text"], p["edited"] = mark(body), True
        p["text"] = mark(p["text"])
        if _counts(p) and not p.get("posted") and _sent_today(st, now) >= POSTS_PER_DAY:
            p.update(state="failed", why=f"Not sent: {POSTS_PER_DAY} posts were already sent today in "
                                         f"{_chan_label(ch, st)} (rule 3). Send it again tomorrow.")
            _save(project_id, st)
            return view(p, st, now)
        p.update(state="sending", why="", clickedAt=now, clickedBy=str(who or "")[:40])
        _save(project_id, st)
        out = view(p, st, now)
    if background:
        threading.Thread(target=_send, args=(project_id, p["id"], ch), daemon=True, name="slack-send").start()
    else:
        _send(project_id, p["id"], ch)
    return out


def view(p: dict, st: dict, now: float | None = None) -> dict:
    """What the page shows of a proposal."""
    now = time.time() if now is None else now
    return {"id": p["id"], "state": p["state"], "kind": p["kind"], "text": p["text"], "why": p.get("why") or "",
            "link": p.get("link") or "", "edited": bool(p.get("edited")), "at": p.get("at") or 0,
            "doneAt": p.get("doneAt") or 0, "create": bool(p.get("create")),
            "canvasLink": p.get("canvasLink") or "", "unsure": bool(p.get("unsure")),
            "postsLeft": posts_left(st, now)}


def proposals_of(project: dict, now: float | None = None) -> dict:
    """``{proposal id: view}`` of a project's proposals, for the PO chat."""
    ch = sanitize((project or {}).get("slackChannel"))
    if not ch or not experimental.enabled():
        return {}      # off (#436): the page shows the proposals without buttons
    with _LOCK:
        st = _state_for(project["id"], ch)
    return {k: view(p, st, now) for k, p in st["proposals"].items()}


def _update(project_id: str, ch: dict, pid: str, **fields) -> dict | None:
    """Changes one proposal in the saved state (under the lock); None when it is gone."""
    with _LOCK:
        st = _state_for(project_id, ch)
        p = st["proposals"].get(pid)
        if p is None:
            return None
        p.update(fields)
        _save(project_id, st)
        return copy.deepcopy(p)


def _send(project_id: str, pid: str, clicked: dict | None = None) -> None:
    """Makes the clicked proposal's writes, each a run of its own (slack_reader.write).
    ``clicked``: the channel as it was at the click, so a proposal whose channel
    or PO chat is gone by now is not left "sending"."""
    now = time.time()
    try:
        proj, ch = _project_channel(project_id)
    except Refused as e:
        if clicked:
            # Nothing was written yet: Send again may work once the chat is back.
            _update(project_id, clicked, pid, state="failed", why=f"Not sent: {_clean(str(e))[:300]}",
                    failedAt=time.time(), failCode="refused")
        return
    with _LOCK:
        st = _state_for(project_id, ch)
        p = copy.deepcopy(st["proposals"].get(pid))
        prefix, canvas = st["prefix"], dict(st["statusCanvas"])
    if p is None or p["state"] != "sending":
        return
    try:
        if p["kind"] == "canvas":
            prefix = _send_canvas(project_id, ch, p, canvas, prefix)
        else:
            prefix = _send_message(project_id, ch, p, p["text"], prefix, now)
        done = _update(project_id, ch, pid, state="sent", doneAt=time.time(), why="")
        if done:
            with _LOCK:
                st = _state_for(project_id, ch)
                st["prefix"] = prefix or st["prefix"]
                _tell(st, done, "the owner sent your Slack proposal", time.time())
                _save(project_id, st)
            _log(f"{done['kind']} {pid} sent to {_chan_label(ch, st)}")
    except (slack_reader.ReadError, Refused) as e:
        why = _clean(str(e))[:400]
        code = getattr(e, "code", "")
        lead = "Maybe sent" if code == "unsure" else "Not sent"
        failed = _update(project_id, ch, pid, state="failed", why=f"{lead}: {why}", failedAt=time.time(),
                         failCode=code or "refused", unsure=code == "unsure")
        with _LOCK:
            st = _state_for(project_id, ch)
            if getattr(e, "prefix", ""):
                st["prefix"] = e.prefix
            if failed:
                _tell(st, failed, f"your Slack proposal was not sent ({why[:120]})", time.time())
            _save(project_id, st)
        _log(f"{pid} not sent: {why[:200]}")
    except Exception as e:      # never leave a proposal "sending" for good
        why = _clean(str(e))[:300]
        if p.get("posted"):
            # In Slack already: only the hub's own notes after it failed.
            out = _update(project_id, ch, pid, state="sent", doneAt=time.time(),
                          why=f"Sent; the hub could not finish its notes of it ({why}).")
        elif p.get("wrote"):
            out = _update(project_id, ch, pid, state="failed", unsure=True, failCode="unsure",
                          why=f"Maybe sent: Slack took the call, then the hub failed ({why}). Look in the "
                              "channel before sending again.")
        else:
            out = _update(project_id, ch, pid, state="failed", why=f"Not sent: {why}")
        if out:
            with _LOCK:
                st = _state_for(project_id, ch)
                _tell(st, out, f"your Slack proposal: {out['why'][:120]}", time.time())
                _save(project_id, st)
        _log(f"{pid} send error: {str(e)[:200]}")


def _send_message(project_id: str, ch: dict, p: dict, text: str, prefix: str, now: float,
                  announce_of: str = "") -> str:
    """One message to the channel (a reply when the proposal has a thread);
    noted at once, also when Slack took it unchecked (then raised as unsure)."""
    try:
        sent, prefix = slack_reader.write(slack_reader.Write(
            slack_reader.SEND, text, channel=ch["id"], thread_ts=p.get("threadTs") or ""), prefix)
    except slack_reader.ReadError as e:
        if e.code == "unsure" and e.sent is not None and e.sent.ts:
            p["wrote"] = True
            _posted(project_id, ch, p, e.sent, now, announce_of=announce_of)
        raise
    p["wrote"] = True
    _posted(project_id, ch, p, sent, now, announce_of=announce_of)
    return prefix


def _posted(project_id: str, ch: dict, p: dict, sent, now: float, announce_of: str = "") -> None:
    """A message is in the channel: noted as the PO's own (never shown back),
    its thread watched, and a row in the PO chat that its replies join."""
    ts = sent.ts
    thread = p.get("threadTs") or ""
    link = sent.link or (slack_reader.link_for(ch.get("workspace") or "", ch["id"], ts, thread) if ts else "")
    fields = {"posted": True, "postedAt": time.time(), "ts": ts, "link": link}
    with _LOCK:
        st = _state_for(project_id, ch)
        q = st["proposals"].get(p["id"])
        if q is not None:
            q.update(fields)
        _note_own(st, ts, announce_of or p["text"], now)
        _save(project_id, st)
    p.update(fields)
    proj = _d.find_project(project_id) or {}
    room_id = _po_room(proj)
    if ts and room_id:
        key = f"r:{thread}:{ts}" if thread else f"m:{ts}"
        chan = f"#{ch.get('name')}" if ch.get("name") else ch["id"]
        text = announce_of or p["text"]
        _d.chatroom.post_notice(room_id, SENDER, f"**PO** posted in {chan} (Slack), sent by the owner: "
                                                 f"{text}" + (f" — {link}" if link else ""), {
            "noticeKind": NOTICE, "slackKey": key, "outsideThread": thread_key(ch["id"], thread or ts),
            "slack": {"kind": "post", "proposal": p["id"], "proposalMid": p.get("mid") or "",
                      "author": "PO", "authorId": "", "channel": ch["id"], "channelName": ch.get("name") or "",
                      "ts": ts, "parentTs": thread, "permalink": link, "text": _text(text)}})


_SECTION_ID = re.compile(r"\b(temp:C:[A-Za-z0-9]+)\b|\bsection[_ ]?id\b[\"'\s:=]+([A-Za-z0-9:_.-]{4,})", re.I)
_HEADING = re.compile(r"^\s*(?:[-*]\s*)?#{1,6}\s+(?P<h>.+?)\s*#*\s*$")


def _heading_words(h: str) -> str:
    h = re.sub(r"<!--.*?-->|\{[^}]*\}|\bsection[_ ]?id\b.*$|temp:C:[A-Za-z0-9]+", " ", h, flags=re.I)
    return " ".join(re.sub(r"[*_`~#]|" + ROBOT, " ", h).lower().split())


def canvas_sections(raw: str) -> list[dict]:
    """The headings of a canvas read (``slack_read_canvas``) with their
    section ids, where the answer gives them: an id on the heading's line, or
    on the line just before or after it. **The layout has not been seen live**
    (no Slack connector on the hub machine): read tolerantly; a heading whose
    id cannot be found has ``id`` "" and is not updated."""
    try:
        data = json.loads(raw)
        text = "\n".join(v if isinstance(v, str) else json.dumps(v) for v in data.values()) \
            if isinstance(data, dict) else (data if isinstance(data, str) else json.dumps(data))
    except ValueError:
        text = str(raw or "")
    lines = text.splitlines()
    out = []
    for i, ln in enumerate(lines):
        m = _HEADING.match(ln)
        if not m:
            continue
        sid = ""
        for j in (i, i - 1, i + 1):
            far = j - 1 if j < i else j + 1     # an id line between two headings is neither's
            if 0 <= j < len(lines) and (j == i or (not _HEADING.match(lines[j]) and not (
                    0 <= far < len(lines) and _HEADING.match(lines[far])))):
                s = _SECTION_ID.search(lines[j])
                if s:
                    sid = s.group(1) or s.group(2)
                    break
        out.append({"heading": _heading_words(m.group("h")), "id": sid})
    return out


def _send_canvas(project_id: str, ch: dict, p: dict, canvas: dict, prefix: str) -> str:
    """A new Status canvas and the post that links it, or one update of it."""
    if p.get("create"):
        fid, link = p.get("canvasId") or "", p.get("canvasLink") or ""
        if not fid:      # a Send again after the canvas was made only posts the announcement
            sent, prefix = slack_reader.write(slack_reader.Write(
                slack_reader.CREATE_CANVAS, p["text"], title=p.get("title") or "Status"), prefix)
            p["wrote"] = True
            if not sent.canvas_id:
                raise slack_reader.ReadError("Slack's answer named no canvas: it may have been made. Look in "
                                             "Slack before sending again.", "unsure")
            fid, link = sent.canvas_id, sent.link if "/docs/" in (sent.link or "") else ""
            if not link and ch.get("workspace") and ch.get("team"):
                link = f"https://{ch['workspace']}/docs/{ch['team']}/{fid}"
            with _LOCK:
                st = _state_for(project_id, ch)
                st["statusCanvas"] = {"id": fid, "link": link, "title": p.get("title") or "", "at": time.time()}
                st["canvases"].setdefault(fid, {"title": _clean(p.get("title"))[:200], "at": time.time(),
                                                **({"url": link} if link else {})})
                st["prefix"] = prefix or st["prefix"]
                q = st["proposals"].get(p["id"])
                if q is not None:
                    q.update(canvasId=fid, canvasLink=link)
                _save(project_id, st)
            p.update(canvasId=fid, canvasLink=link)
        words = p.get("announce") or f"The status of this channel is now in a canvas: {p.get('title') or 'Status'}."
        words = mark(words + (f"\n{link}" if link and link not in words else ""))
        return _send_message(project_id, ch, p, words, prefix, time.time(), announce_of=words)
    fid = canvas.get("id")
    if not fid:
        raise Refused("the channel has no Status canvas: propose it first (canvas: true without section).")
    label = f"canvas:{fid}"
    res, prefix = slack_reader.run([slack_reader.Query(label, "canvas", {"canvas_id": fid})], prefix)
    raw = res.raw.get(label)
    if raw is None:
        raise res.errors.get(label) or slack_reader.ReadError("the canvas could not be read before the update")
    if label in res.errors and res.errors[label].code == "slack_error":
        raise slack_reader.ReadError("the canvas could not be read before the update: "
                                     + _clean(str(res.errors[label]))[:200], "slack_error")
    sid = ""
    if p.get("section"):
        want = _heading_words(p["section"])
        hits = [s for s in canvas_sections(raw) if s["heading"] == want]
        if not hits:
            raise Refused(f"the section \"{p['section']}\" is not in the canvas (it may have been renamed); "
                          "nothing was sent.")
        if not hits[0]["id"]:
            raise Refused(f"the canvas read gave no id for the section \"{p['section']}\"; nothing was sent. "
                          "Propose the whole canvas instead (leave section out).")
        sid = hits[0]["id"]
    sent, prefix = slack_reader.write(slack_reader.Write(
        slack_reader.UPDATE_CANVAS, p["text"], canvas_id=fid, section_id=sid), prefix)
    p["wrote"] = True
    link = sent.link or canvas.get("link") or ""
    _update(project_id, ch, p["id"], posted=True, postedAt=time.time(), link=link)
    p["link"] = link
    return prefix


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
    """Wake the project's idle PO with what is queued, at most every ``WAKE_MIN_S``."""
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
        st["queue"] = [q for q in st["queue"] if now - float(q.get("at") or 0) <= MAX_AGE_S]
        if not st["queue"] or now - float(st["lastWake"]) < WAKE_MIN_S:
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

"""A project's Slack channel (#431, GitHub issue 75, steps 0 and 1).

**Step 0.** A project's settings record its Slack channel by hand
(``slackChannel`` in its ``project.json``: id, name, link, workspace, when it
was set). Nothing here creates a channel or invites anyone. A project with no
channel is untouched: no read, no state, no line.

**Step 1, from #439 (P482 step 4).** The hub no longer reads the channel
itself. The channel setting is a routing row of Slack Router (the Service,
``services/slack-router/check.py``): the Router reads the channel and the
threads begun there through the person's own Claude Slack connector, and
hands every message to this project's hub (``routed``), which shows it by the
rules below. Removing or changing the setting removes or changes that row.
Slack Router off, or Experimental off: the channel is not read. Comments
typed on a canvas in Slack are not read (P508, #441): a comment between hubs
is a reply in the thread of the post that carried the file (below).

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
(``comment``, from the file view; a Reply on such a comment row answers it,
naming its line, #441), or asks the PO in words and the PO posts
exactly that (``post``, the PO's tool). Nothing is posted by itself. Every
post starts with the hub line. A copied file is in
``<Documents>/Shared/<hub>/``. Past
``BRAKE_POSTS`` posts in an hour the hub stops posting until the owner's
Resume (a safety net).

**Rule 5.** Nothing from Slack starts, stops or changes a task: this module
writes notices, nothing else. Slack text is flattened to
plain words, so a wake line can never be a slash command.

**Down.** Slack Router's own state says whether the channel is read (it
tells the person when it is down, #465).

Seams for the later steps: ``note_own_post`` (step 2: the PO's own posts are not delivered back
to it), and ``slack_reader.run`` taking any planned calls (a write run, behind
a click, later). ``own_post(st, item, now)`` (is a Slack item a post of the
PO's own: not shown twice) and ``reply_thread(item)`` (the thread a reply to it
goes to) each take one Slack item, whoever read it (#439: Slack Router).

Bound to the dashboard module like ``issues``: nothing here reads ``_d`` at
import time.
"""
from __future__ import annotations

import copies
import copy
import json
import os
import platform
import re
import threading
import time
import unicodedata
import uuid

import changes
import durable
import experimental
import slack_reader

_d = None  # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


TICK_S = 60                 # how often maybe_tick looks
MAX_AGE_S = 24 * 3600       # a queued item for a stopped PO is kept this long
KEEP_SEEN_S = 30 * 86400
THREAD_LIMIT = 100
MAX_CANVASES = 10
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

_LOCK = copies.Lock("slack channel")        # one change of a state file at a time
_LAST = 0.0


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
            "ownPosts": [], "posts": {}, "docs": {}, "copies": {}, "sentLog": [], "brake": {},
            "peers": {}, "leftAt": {}, "joinReqs": {}, "prefix": "", "queue": [], "lastWake": 0.0,
            "routedQ": [],
            # Read only by router_channels: where the hub's own read had got
            # to before #439, for Slack Router to start there.
            "page": {}}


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
        changes.note_new("settings", f, st, id=project_id)
    except OSError as e:
        _log(f"cannot save what was read: {e}")


def status_of(project: dict) -> dict | None:
    """What the project's settings show of its channel: ``{state, detail,
    since, lastOk, lastTry}``; None without a channel. ``state`` (#439: Slack
    Router's, ``router_status``): router_off, new, ok, not_connected,
    not_signed_in, failed."""
    ch = sanitize(project.get("slackChannel"))
    if not ch:
        return None
    st = _state_for(project["id"], ch)
    s = router_status()
    if s["state"] in ("new", "ok") and _channel_failing(ch["id"]):
        # The Router reads, but not this channel (not a member, gone, refused).
        s = {**s, "state": "failed", "detail": "Slack Router could not read this channel at its last check: "
                                               "check that your Slack account is in it."}
    return {"state": s["state"], "detail": s["detail"],
            "since": s["since"], "lastOk": s["lastOk"], "lastTry": s["lastTry"],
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


ROUTER = "slack-router"
_SIGNED_OUT = re.compile(r"not[ _]signed[ _]in|sign(?:ed)?[ _-]?(?:in|out)|needs[ _-]?auth|not[ _]authed|"
                         r"unauthori[sz]ed|invalid[ _]auth|token[ _](?:expired|revoked)|log[ _-]?in", re.I)


def _channel_failing(cid: str) -> bool:
    """Whether Slack Router's last check failed to read this channel (its
    ``sourceFailures``, cleared by the next good read)."""
    import service_hub                                      # noqa: PLC0415
    try:
        r = json.loads((service_hub.setup_dir(ROUTER) / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    fails = r.get("sourceFailures") if isinstance(r, dict) and isinstance(r.get("sourceFailures"), dict) else {}
    return bool(fails.get(f"channel:{cid}"))
_NO_CONNECTOR = re.compile(r"connector|no_tool|not[ _]connected|mcp", re.I)


def router_status() -> dict:
    """Whether the channel is read, from #439 by Slack Router: ``{state,
    detail, since, lastOk, lastTry}`` from the Router's own state. ``state``:
    router_off (Slack Router is off), new (not checked yet), ok, or, while it
    is down, not_signed_in, not_connected or failed (``detail``: its error)."""
    import service_hub                                      # noqa: PLC0415
    r = service_hub.load_state(ROUTER)
    last = r.get("lastCheck") if isinstance(r.get("lastCheck"), dict) else {}
    out = {"state": "new", "detail": "", "since": 0.0, "lastOk": float(r.get("lastOkAt") or 0.0),
           "lastTry": float(last.get("at") or 0.0)}
    if not r.get("on"):
        out["state"] = "router_off"
    elif r.get("down"):
        err = _clean(last.get("error"))[:300]
        out.update(since=float(r.get("downSince") or 0.0), detail=err,
                   state="not_signed_in" if _SIGNED_OUT.search(err) else
                   "not_connected" if _NO_CONNECTOR.search(err) else "failed")
    elif out["lastOk"]:
        out.update(state="ok", since=out["lastOk"])
    return out


def collaborator(st: dict) -> str:
    """Whom the owner shares with (P510): the name of the person the other
    hub posts as, learnt from its posts; "the collaboration" before any came
    in, or with several."""
    names = sorted({str(v.get("name") or "") for v in (st.get("peers") or {}).values()
                    if isinstance(v, dict) and v.get("name")})
    return names[0] if len(names) == 1 else "the collaboration"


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
# #441: the answer to such a comment, in the same thread, naming the line it
# answers: "↩ on “<line>”: <words>".
_FILE_ANSWER = re.compile(r"^↩[ \t]*(?:on “(?P<line>[^”\n]{0,400})”|on the file)[ \t]*:[ \t]*(?P<text>.*)\Z", re.S)


def _on_line(mark: str, line: str) -> str:
    """The head of a comment (💬) or of its answer (↩): the line it is about."""
    ln = " ".join(str(line or "").replace("”", "\"").replace("“", "\"").split())[:400]
    return f"{mark} on “{ln}”: " if ln else f"{mark} on the file: "
_CANVAS_LINK = re.compile(r"https?://[a-z0-9.-]+\.slack\.com/docs/T[A-Z0-9]+/(F[A-Z0-9]{8,})", re.I)


def _digits(ts: str) -> str:
    return str(ts).replace(".", "")


def thread_key(conv: str, ts: str) -> str:
    return f"slack-{conv}-{_digits(ts)}"


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _thread_query(conv: str, ts: str, label: str = "", cursor: str = ""):
    args = {"channel_id": conv, "message_ts": ts, "limit": THREAD_LIMIT, "response_format": "detailed"}
    if cursor:
        args["cursor"] = cursor
    return slack_reader.Query(label or f"thread:{ts}", "thread", args)


def _po_room(project: dict) -> str:
    return (project.get("poRoomId") or "").strip()


def _room_keys(room_id: str) -> set:
    room = _d.chatroom.get_room(room_id)
    return {m.get("slackKey") for m in (room or {}).get("messages") or []
            if m.get("noticeKind") == NOTICE and m.get("slackKey")}


def _chan_label(ch: dict, st: dict) -> str:
    name = ch.get("name") or st.get("name") or ""
    return f"#{name}" if name else ch["id"]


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
    elif it.get("fileAnswer"):
        where = f"answered your comment on {it.get('docName') or 'the file'}" + (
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


def _show(project: dict, ch: dict, st: dict, room_id: str, items: list[dict], canvases: dict,
          after: list, now: float) -> tuple[list[dict], bool]:
    """Shows each item of the channel in the PO chat as #434 (P508) says, under
    ``_LOCK``: (the items posted, whether a post failed). Only another hub's
    posts and the replies to them become rows; this hub's own posts are known
    and not shown again; a join, an answer, a hello or a leave is handled
    (``after`` gets what ``slack_join.after_read`` does next); the canvas a hub
    post names is copied; a message a person typed there is seen and shown
    nowhere."""
    posted, failed = [], False
    in_room = _room_keys(room_id) if items else set()
    chan = _chan_label(ch, st)
    for it in items:
        if it["key"] in in_room:
            st["seen"][it["key"]] = now
            continue
        if own_post(st, it, now):
            # The PO's own post (#434), come back through the channel: not shown.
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
        if float(it["ts"]) > float(st["leftAt"].get(fh["id"]) or 0):
            # #439: not a post from before that hub left, handed late by Slack Router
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
        fa = _FILE_ANSWER.match(it["text"]) if it["kind"] == "reply" and not fc else None
        if fa:
            # #441: the other hub's answer to a comment this hub made on a
            # file it shared: in the thread of that file's carrier post.
            top = it.get("parentTs") or it.get("threadTs") or ""
            cp = next((c for c in st["copies"].values()
                       if top and (c.get("carrier") == top or top in (c.get("carriers") or []))), None)
            it.update(fileAnswer=True, line=_excerpt(fa.group("line"), 400), text=fa.group("text").strip(),
                      docName=os.path.basename(str((cp or {}).get("path") or "")),
                      docPath=str((cp or {}).get("path") or ""))
        hd = it.get("hubDoc")
        if hd and hd["id"] in canvases:
            doc = _copy_canvas(project, st, hd["id"], fh["hub"], hd["title"], canvases[hd["id"]],
                               carrier=it["ts"], folder=it["who"], hub_id_=fh["id"])
        meta = {"noticeKind": NOTICE, "slackKey": it["key"], "outsideThread": it["thread"],
                "slack": {"kind": it["kind"], "author": it["author"], "authorId": it["authorId"],
                          "who": it["who"],
                          "hub": {"name": fh["hub"], "id": fh["id"], "project": fh["project"]},
                          **({"doc": doc} if doc else {}),
                          "channel": ch["id"], "channelName": ch.get("name") or st.get("name") or "",
                          "ts": it["ts"], "parentTs": it.get("parentTs") or it.get("threadTs") or "",
                          "canvasId": it.get("canvasId") or "", "canvasTitle": it.get("canvasTitle") or "",
                          "line": it.get("line") or "", "permalink": it["link"], "text": it["text"],
                          **({"fileComment": {"name": it.get("docName") or "", "path": it.get("docPath") or ""}}
                             if it.get("fileComment") else {}),
                          **({"fileAnswer": {"name": it.get("docName") or "", "path": it.get("docPath") or ""}}
                             if it.get("fileAnswer") else {})}}
        # #436: asked again before each row: switched off mid-loop, the rest is not shown.
        if not experimental.enabled() or not _d.chatroom.post_notice(room_id, SENDER,
                                                                     _notice_text(it, chan), meta):
            failed = True
            break
        # #434 (P506): shown, never typed into the PO: what comes back from
        # the channel does not wake it or ask it to answer.
        st["seen"][it["key"]] = now
        posted.append(it)
    return posted, failed


def _routed_item(ch: dict, sl: dict) -> dict | None:
    """The #431 item of a message Slack Router read in the channel (``sl``: the
    hand-off's ``slack``: channel, ts, root, author, authorId, bot, text,
    parentAuthor, parentText)."""
    ts, root = str(sl.get("ts") or ""), str(sl.get("root") or "")
    if not re.fullmatch(r"\d{1,12}(?:\.\d{1,8})?", ts) or (root and not re.fullmatch(r"\d{1,12}(?:\.\d{1,8})?", root)):
        return None
    raw = str(sl.get("text") or "")
    it = {"author": _clean(sl.get("author"))[:80] or "someone", "authorId": str(sl.get("authorId") or "")[:40],
          "ts": ts, "text": _text(raw), "raw": raw, "bot": bool(sl.get("bot"))}
    if root and root != ts:
        it.update(key=f"r:{root}:{ts}", kind="reply", thread=thread_key(ch["id"], root), parentTs=root,
                  parentAuthor=_clean(sl.get("parentAuthor"))[:80],
                  parentText=_excerpt(_split_hub_line(sl.get("parentText"))[1], 200))
    else:
        it.update(key=f"m:{ts}", kind="message", thread=thread_key(ch["id"], ts))
    return it


SHOWN, SKIP, RETRY, WAIT = "shown", "skip", "retry", "wait"   # WAIT: a switch is off; no try counted
MAX_ROUTED_Q = 2000         # #439: the channel's messages still to show, at most
MAX_TRIES = 5               # a message that fails this often is dropped, said in the log


def routed(project: dict, h: dict, now: float | None = None) -> dict | None:
    """#439 (P482 step 4): one message of the project's own channel, read by
    Slack Router (the routing row the channel setting makes) and handed to this
    hub: shown as the hub's own channel read showed it before (``_show``).
    Returns the item shown in the PO chat, or None. ``take`` is the way in:
    it keeps what could not be shown yet and tries it again."""
    sl = h.get("slack") if isinstance(h, dict) and isinstance(h.get("slack"), dict) else {}
    return _route(project, sl, time.time() if now is None else now)[1]


def _route(project: dict, sl: dict, now: float) -> tuple[str, dict | None]:
    """(SHOWN, the item) when shown in the PO chat; (SKIP, None) when it is
    not to be shown (a person's message, this hub's own post, a control post,
    one already shown, no channel or PO chat, or a channel other than the one
    set: removed or changed meanwhile); (RETRY, None) when it could not be
    shown now and must be tried again (the PO chat refused the row); (WAIT,
    None) when a switch is off (Experimental, Slack Router, the Slack refusal
    when Claude is off): it waits, however long, without counting a try."""
    if not _router_live():
        return WAIT, None
    ch = sanitize(project.get("slackChannel"))
    room_id = _po_room(project)
    if not ch or not room_id or str(sl.get("channel") or "") != ch["id"]:
        return SKIP, None
    it = _routed_item(ch, sl)
    if it is None:
        return SKIP, None
    pid = project["id"]
    with _LOCK:
        st = _state_for(pid, ch)
        if (float(it["ts"]) <= float(st["since"]) or it["key"] in st["seen"]
                or (it["kind"] == "reply" and f"m:{it['ts']}" in st["seen"])):
            return SKIP, None
    fh = from_hub(it)
    canvases = {}
    if fh and doc_of(fh["text"]):
        # #434: the canvas another hub's post names, read now (outside the lock) to be copied.
        it["hubDoc"] = doc_of(fh["text"])
        try:
            canvases, prefix = _read_canvases([it["hubDoc"]["id"]], st["prefix"])
        except slack_reader.ReadError as e:
            if e.code == slack_reader.OFF:
                return WAIT, None
            canvases, prefix = {}, e.prefix
            _log(f"the canvas {it['hubDoc']['id']} another hub sent could not be read "
                 f"({_clean(str(e))[:200]}); its post shows without the copy")
    else:
        prefix = ""
    after = []
    with _LOCK:
        now_ch = sanitize((_d.find_project(pid) or {}).get("slackChannel"))
        if not now_ch or now_ch["id"] != ch["id"] or now_ch["setAt"] != ch["setAt"]:
            return SKIP, None       # removed or changed meanwhile
        if not _router_live():
            return WAIT, None       # Experimental or Slack Router switched off meanwhile
        st = _state_for(pid, ch)
        st["prefix"] = prefix or st["prefix"]
        _note_canvases(st, it["raw"], now)
        if own_post(st, {"kind": it["kind"], "ts": it["ts"], "text": it["raw"], "key": it["key"]}, now):
            note_self(st, it["author"])     # P515: this hub's person
            st["seen"][it["key"]] = now
            _save(pid, st)
            return SKIP, None
        if it["bot"] and not _split_hub_line(it["raw"])[0]:
            st["seen"][it["key"]] = now
            _save(pid, st)
            return SKIP, None
        posted, failed = _show(project, ch, st, room_id, [it], canvases, after, now)
        st["seen"] = {k: v for k, v in st["seen"].items() if now - float(v) <= KEEP_SEEN_S}
        _prune_left(st, now)
        _save(pid, st)
    if after:
        _join().after_read(project, ch, after)
    if posted:
        _log(f"1 new in {_chan_label(ch, st)} posted to the PO chat (through Slack Router)")
        return SHOWN, posted[0]
    return (RETRY, None) if failed else (SKIP, None)


def _router_live() -> bool:
    """Experimental and Slack Router both on: while either is off, what the
    Router read waits in the queue and nothing of it shows."""
    import service_hub                                      # noqa: PLC0415
    return service_hub.live(ROUTER)


def _prune_left(st: dict, now: float) -> None:
    """A hub's leave is kept as long as a late post of it may still come (the
    Router follows a thread 14 days; kept as long as ``seen``)."""
    st["leftAt"] = {k: v for k, v in st["leftAt"].items() if now - float(v) <= KEEP_SEEN_S}


_ROUTE_LOCK = copies.Lock("slack channel routes")      # one taker of a channel's queue at a time


def take(project: dict, hs: list[dict], now: float | None = None) -> int:
    """#439: what Slack Router read in the project's channel in one check
    (its hand-offs, ``source: settings``), kept in the channel's state
    (``routedQ``) and shown in order (``_drain``). A message that cannot be
    shown now stays first in the queue and is tried again at the next check
    or the next ``maybe_tick``: while a switch is off (Experimental, Slack
    Router, Claude) it waits with no try counted; a row the PO chat refused
    or an error counts a try (dropped at ``MAX_TRIES``). The Router marks it
    read when it hands it over, so the hub keeps it. Returns how many rows
    were shown."""
    now = time.time() if now is None else now
    ch = sanitize(project.get("slackChannel"))
    if not ch:
        return 0
    with _ROUTE_LOCK:
        with _LOCK:
            st = _state_for(project["id"], ch)
            q = st["routedQ"]
            have = {(e["slack"].get("ts"), e["slack"].get("root") or "") for e in q}
            for h in hs or []:
                sl = h.get("slack") if isinstance(h, dict) and isinstance(h.get("slack"), dict) else None
                if not sl or str(sl.get("channel") or "") != ch["id"]:
                    continue
                k = (sl.get("ts"), sl.get("root") or "")
                if k not in have:
                    have.add(k)
                    q.append({"slack": {f: sl[f] for f in _ROUTED_FIELDS if f in sl}, "at": now, "tries": 0})
            if len(q) > MAX_ROUTED_Q:
                _log(f"{len(q) - MAX_ROUTED_Q} message(s) of {_chan_label(ch, st)} waited too long to be shown; dropped")
                del q[:len(q) - MAX_ROUTED_Q]
            _save(project["id"], st)
        return _drain(project, now)


_ROUTED_FIELDS = ("channel", "ts", "root", "author", "authorId", "bot", "text",
                  "parentAuthor", "parentAuthorId", "parentText")


def _drain(project: dict, now: float) -> int:
    """Shows the channel's queued messages in order, under ``_ROUTE_LOCK``:
    this hub's own posts first (``note_own_posts``), then each in turn; stops
    at the first that must wait (it is tried again later)."""
    ch = sanitize(project.get("slackChannel"))
    if not ch:
        return 0
    with _LOCK:
        q = list(_state_for(project["id"], ch)["routedQ"])
    if not q:
        return 0
    note_own_posts(project, q, now)
    shown = 0
    for e in q:
        try:
            how, _ = _route(project, e["slack"], now)
        except Exception as error:      # kept: tried again, then dropped and said
            _log(f"a message of {_chan_label(ch, {})} could not be shown: {str(error)[:200]}")
            how = RETRY
        with _LOCK:
            st = _state_for(project["id"], ch)
            cur = st["routedQ"]
            if not cur or cur[0]["slack"] != e["slack"]:
                break                   # the channel changed meanwhile: its queue went with it (not saved)
            if how == WAIT:
                break                   # a switch is off: tried again once it is on, no try counted
            if how == RETRY:
                cur[0]["tries"] = int(cur[0].get("tries") or 0) + 1
                if cur[0]["tries"] < MAX_TRIES:
                    _save(project["id"], st)
                    break
                _log(f"a message of {_chan_label(ch, st)} (ts {e['slack'].get('ts')}) failed "
                     f"{MAX_TRIES} times; dropped")
            cur.pop(0)
            _save(project["id"], st)
        shown += how == SHOWN
    return shown


def drain_all(now: float | None = None) -> None:
    """What waits in each project's queue, tried again (``maybe_tick``)."""
    now = time.time() if now is None else now
    if not _router_live():
        return              # Experimental or Slack Router off: the queue waits
    for p in _projects():
        ch = sanitize(p.get("slackChannel"))
        if not ch or not (_load(p["id"]).get("routedQ")):
            continue
        with _ROUTE_LOCK:
            try:
                _drain(p, now)
            except Exception as e:
                _log(f"routed queue error: {str(e)[:200]}")


def _note_canvases(st: dict, raw: str, now: float) -> None:
    """The canvases named in the channel (a record only: their comments
    typed in Slack are not read, P508)."""
    for cm in _CANVAS_LINK.finditer(raw):
        fid = cm.group(1)
        if fid not in st["canvases"] and len(st["canvases"]) < MAX_CANVASES:
            st["canvases"][fid] = {"title": "", "at": now, "url": cm.group(0)}


def note_own_posts(project: dict, hs: list[dict], now: float | None = None) -> None:
    """P515 (#439): this hub's own posts among what Slack Router hands over in
    one check, noted before any of them is shown (``routed``), as the hub's own
    read did: its person is then known (``selfName``), and another hub of the
    same person in the same check is told apart by its machine. An own post
    noted here is marked seen: ``routed`` passes over it."""
    if not experimental.enabled():
        return
    now = time.time() if now is None else now
    ch = sanitize(project.get("slackChannel"))
    if not ch:
        return
    items = []
    for h in hs or []:
        sl = h.get("slack") if isinstance(h, dict) and isinstance(h.get("slack"), dict) else {}
        it = _routed_item(ch, sl) if str(sl.get("channel") or "") == ch["id"] else None
        if it:
            items.append(it)
    if not items:
        return
    with _LOCK:
        st = _state_for(project["id"], ch)
        mine = False
        for it in items:
            if (float(it["ts"]) <= float(st["since"]) or it["key"] in st["seen"]
                    or (it["kind"] == "reply" and f"m:{it['ts']}" in st["seen"])):
                continue
            if own_post(st, {"kind": it["kind"], "ts": it["ts"], "text": it["raw"], "key": it["key"]}, now):
                note_self(st, it["author"])
                _note_canvases(st, it["raw"], now)
                mine = True
        if mine:
            _save(project["id"], st)


def router_channels(projects: list[dict]) -> list[dict]:
    """The channels the projects name in their settings, for Slack Router's
    routing rows (#439): ``[{id, name, workspace, team, initiative,
    initiativeName, since, threads}]`` for each project with a channel and a PO
    chat. ``since`` and ``threads`` carry over where the hub's own read had got
    to (``since``: its cursor, ``threads``: {thread ts: last activity}), so the
    move loses nothing and shows nothing twice; a channel the hub never read
    starts when it was set."""
    out = []
    for p in projects or []:
        ch = sanitize((p or {}).get("slackChannel"))
        if not ch or not _po_room(p):
            continue
        st = _load(p["id"])
        since, threads = (f"{ch['setAt']:.6f}" if ch["setAt"] > 0 else ""), {}
        if st.get("channel") == ch["id"] and float(st.get("since") or 0) == ch["setAt"]:
            page = st.get("page") if isinstance(st.get("page"), dict) else {}
            since = str(page.get("oldest") or st.get("lastTs") or since)
            for t, at in (st.get("threads") or {}).items():
                try:
                    threads[str(t)] = f"{float(at):.6f}"
                except (TypeError, ValueError):
                    continue
        out.append({"id": ch["id"], "name": ch["name"] or str(st.get("name") or ""), "workspace": ch["workspace"],
                    "team": ch["team"], "initiative": str(p["id"]), "initiativeName": str(p.get("name") or ""),
                    "since": since, "threads": threads})
    return out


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
    read or, from #439, Slack Router. Raises Refused for a comment typed on
    a canvas in Slack (P508: never shown, so never answered) or an item that
    is not a message.

    #441: a reply to a comment on a file (the row's ``fileComment``, this hub
    shared the file) is its answer: ``onLine`` says so, with the line, and the
    post starts "↩ on “<line>”". A reply to such an answer (``fileAnswer``,
    the other hub's file) goes on commenting that line: "💬 on “<line>”"."""
    kind = item.get("kind")
    if kind == "comment":
        raise Refused("a canvas comment typed in Slack is not part of the collaboration: it cannot be "
                      "answered. Post in the channel instead.")
    if kind not in ("message", "reply", "post") or not item.get("ts"):
        raise Refused("only a message or a reply in the channel can be replied to.")
    out = {"threadTs": item.get("parentTs") or item["ts"], "author": _clean(item.get("author") or "")[:80],
           "text": _excerpt(item.get("text") or "", 200), "link": item.get("permalink") or item.get("link") or ""}
    for field, mark in (("fileComment", "↩"), ("fileAnswer", "💬")):
        f = item.get(field)
        if kind == "reply" and isinstance(f, dict):
            out["onLine"] = {"mark": mark, "line": str(item.get("line") or ""),
                             "name": str(f.get("name") or ""), "path": str(f.get("path") or "")}
    return out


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
    words = _on_line("💬", ln) + body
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
    room_id = _po_room(proj)
    parent = _reply_target(room_id, ch, reply_to) if reply_to else None
    answer = (parent or {}).get("onLine") if not about and not document else None
    if answer:
        # #441: a reply to a comment on a file names the line it answers (↩),
        # a reply to that answer goes on commenting it (💬), both in the
        # file's thread, so each hub shows it with that file and line.
        body = _on_line(answer["mark"], answer["line"]) + body
        if answer["mark"] == "💬":
            about = {"name": answer["name"], "path": answer["path"], "line": answer["line"]}
    doc = _document(proj, document) if document else None
    line = hub_line(proj.get("name") or "")
    rec = {"id": "sp-" + uuid.uuid4().hex[:10], "at": now, "by": str(by or "")[:40], "state": "sending",
           "why": "", "link": "", "ts": "", "kind": "doc" if doc else ("reply" if reply_to else "post"),
           "words": mark(body, line) if body else ""}
    if parent:
        rec["parent"] = parent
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
            **({"fileAnswer": {k: answer[k] for k in ("name", "path", "line")}}
               if answer and not about else {}),
            **({"doc": {"name": doc["name"], "title": doc["title"], "canvas": doc["canvas"],
                        "path": doc["path"]}} if doc else {})}}
        # P510: the row names the collaborator, never Slack.
        name = collaborator(st)
        if about:
            what = f"commented on {about.get('name') or 'the file'}" + (
                f", on the line “{about['line']}”" if about.get("line") else "")
            words = _FILE_COMMENT.match(_split_hub_line(shown)[1]).group("text").strip()
        elif answer:
            what = f"answered the comment on {answer['name'] or 'your file'}" + (
                f", on the line “{answer['line']}”" if answer["line"] else "")
            words = _FILE_ANSWER.match(_split_hub_line(shown)[1]).group("text").strip()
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
    # #441: the posts that carried it before stay known (the last 20), so an
    # answer to a comment made under an earlier share still finds this file.
    before = [str(x) for x in (old.get("carriers") or []) if x] + ([str(old["carrier"])] if old.get("carrier") else [])
    st["copies"][fid] = {"path": path, "title": title, "hub": hub, "hubId": hub_id_ or old.get("hubId") or "",
                         "at": time.time(),
                         "carrier": carrier or old.get("carrier") or "",
                         "carriers": [x for i, x in enumerate(before) if x != carrier and x not in before[:i]][-20:]}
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

def _projects() -> list[dict]:
    return [p for p in _d.load_projects() if sanitize(p.get("slackChannel")) and _po_room(p)]


def maybe_tick(background: bool = True) -> None:
    """Called from the progress check's loop, once a minute: types to each PO
    what became of its own posts (``deliver``), and reads the answers to this
    hub's join requests (#459, a hub with no project in the channel yet: the
    one Slack read the hub still makes itself). The channel itself is read by
    Slack Router from #439 (its routing row from the project's settings,
    ``routed``)."""
    global _LAST
    now = time.time()
    if now - _LAST < TICK_S:
        return
    _LAST = now
    if not experimental.enabled():
        return             # #436: Slack is experimental: nothing is read, nothing wakes
    if not _join().due(now):
        pass
    elif background:
        # #459: the answers to this hub's join requests (no project yet), on a thread of their own
        threading.Thread(target=_join().read_joins, args=(now,), daemon=True, name="slack-joins").start()
    else:
        _join().read_joins(now)
    drain_all(now)         # #439: what Slack Router handed that could not be shown yet
    for p in _projects():
        try:
            deliver(p, now)
        except Exception as e:
            _log(f"deliver error: {str(e)[:200]}")

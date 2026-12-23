"""Join a collaboration (#459, P512, P513): built on the hub pipe of #434.

A collaboration has no owner: once joined it is a shared space of peers.
Each hub keeps its own copy of the project, each person shares what they
choose (#434), and anyone can leave. The one role is at join time: being in
the channel is not being let in, so a join needs one answer from a person
already in. Every hub already in gets the card; the first answer counts.

**Control posts.** Hub posts as in #434 (the hub line first, so they are
known as a hub's and never shown back to their own hub), whose second line
is ``⇄ ensemble <verb> <base64 JSON>``. Nobody reads them; they are never
shown as shared rows:

* ``join`` (top level, by the joining hub): ``{req}``. Its author (the Slack
  account the joining hub posts with) is the person who asks.
* ``letin`` / ``decline`` (in the join's thread, by a hub already in):
  ``{req, to, toName, toHub}``; a ``letin`` also carries the project
  (``{name, colour, code}``), its documents (``[{id: canvas, path}]``, each
  sent as a canvas the way #434 sends a file), the names of the files that
  stay, and the other members (``[{id, name, hub}]``).
* ``cancel`` (in the join's thread, by the joining hub): ``{req}``.
* ``hello`` (top level, by a hub whose project just set the channel) and
  ``hello-back`` (in the hello's thread, by a hub that did not know the
  sender yet; never answered: no loop).
* ``left`` (top level): the sender stopped sharing through the channel.

**The joining hub** keeps its requests in ``DASHBOARD_DIR/slack/joins.json``
(no project exists yet). Each waiting request's thread is read every
``JOIN_READ_S`` (5 minutes; from #439 the hub's one Slack read of its own:
the channels are read by Slack Router); the first ``letin`` or
``decline`` addressed to this hub is the answer. A ``letin`` sets up a
documents project from what arrived: its name and colour, the channel, the
documents in its Documents folder at the paths they had, the members as the
channel's peers, and a first row in its PO chat. No PO is woken.

**A hub already in** sees a ``join`` among its channel's messages (Slack
Router hands them to ``slack_channel.routed``, #439), keeps it in the channel state
(``joinReqs``) and shows it as an Inbox card (``inbox_rows``). Let in or
Decline (``answer``) posts the answer; another hub's answer closes the card.

Everything here is behind Experimental, like #434.
"""
from __future__ import annotations

import copies
import base64
import copy
import json
import os
import re
import threading
import time
import uuid

import changes
import durable
import experimental
import slack_channel as sc
import slack_reader

ARROW = "⇄"
VERBS = ("join", "letin", "decline", "cancel", "hello", "hello-back", "left")
_CTL = re.compile(r"^[ \t*_]*" + ARROW + r"[ \t]*ensemble[ \t]+(?P<verb>[a-z-]{2,16})"
                  r"(?:[ \t]+(?P<data>[A-Za-z0-9+/=]*))?[ \t*_]*$")
# A post that starts as a control post is one, even when it cannot be read
# (cut short, crafted): never shown as a shared row (#459 merge check).
_CTL_HEAD = re.compile(r"^[ \t*_]*" + ARROW + r"[ \t]*ensemble\b")
JOINING = "joining"         # the project part of a join request's hub line: there is no project yet
MAX_DOCS = 40               # documents sent with one Let in
MAX_LISTED = 200            # files looked at in a Documents folder for the card
DOC_EXTS = (".md", ".markdown")
KEEP_DONE_S = 30 * 86400    # an answered or withdrawn request is kept this long
JOIN_READ_S = 5 * 60        # a waiting request's thread is read this often (#439: was the channels' interval)

_JLOCK = copies.Lock("slack joins")   # joins.json
_RJ = copies.Lock("slack join requests")      # one read of the requests' threads at a time (a Let in sets up once)


def _d():
    return sc._d


def _log(msg: str) -> None:
    sc._log(f"join: {msg}")


# ---------------------------------------------------------------------------
# The control line
# ---------------------------------------------------------------------------

def control_line(verb: str, data: dict | None = None) -> str:
    raw = json.dumps(data or {}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return f"{ARROW} ensemble {verb} {base64.b64encode(raw).decode('ascii')}"


def control_of(body) -> tuple[str, dict] | None:
    """``(verb, data)`` of a hub post's body (its text without the hub line),
    or None for a post that is not a control post."""
    s = sc._plain(str(body or "").split("\n", 1)[0]) if body else ""
    first = str(body or "").replace("\r\n", "\n").lstrip("\n").split("\n", 1)[0].strip()
    m = _CTL.match(first) or _CTL.match(s)
    if not m or m.group("verb") not in VERBS:
        return None
    data = {}
    if m.group("data"):
        try:
            data = json.loads(base64.b64decode(m.group("data"), validate=True).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
    return (m.group("verb"), data) if isinstance(data, dict) else None


def looks_control(body) -> bool:
    """Whether a hub post's body starts as a control post (read or not)."""
    s = str(body or "").replace("\r\n", "\n").lstrip("\n").split("\n", 1)[0]
    return bool(_CTL_HEAD.match(s) or _CTL_HEAD.match(sc._plain(s)))


def _words(v, n: int = 120) -> str:
    return sc._clean(v)[:n]


# ---------------------------------------------------------------------------
# A control post going out
# ---------------------------------------------------------------------------

def _write(ch: dict, text: str, thread_ts: str, prefix: str) -> tuple[str, str]:
    """One message to the channel. Returns (its time, prefix); raises
    slack_reader.ReadError. An unsure send that gave its time back counts as sent."""
    try:
        sent, prefix = slack_reader.write(slack_reader.Write(
            slack_reader.SEND, text, channel=ch["id"], thread_ts=thread_ts or ""), prefix)
    except slack_reader.ReadError as e:
        if e.code == "unsure" and e.sent is not None and e.sent.ts:
            return e.sent.ts, e.prefix or prefix
        raise
    return sent.ts, prefix


def _project_post(project_id: str, ch: dict, text: str, thread_ts: str = "") -> str:
    """A control post of a project's hub: noted as its own (never shown back)
    and its thread watched. Returns its time; raises slack_reader.ReadError."""
    with sc._LOCK:
        prefix = sc._state_for(project_id, ch)["prefix"]
    try:
        ts, prefix = _write(ch, text, thread_ts, prefix)
    except slack_reader.ReadError as e:
        if getattr(e, "prefix", ""):
            with sc._LOCK:
                st = sc._state_for(project_id, ch)
                st["prefix"] = e.prefix
                sc._save(project_id, st)
        raise
    with sc._LOCK:
        st = sc._state_for(project_id, ch)
        st["prefix"] = prefix or st["prefix"]
        if ts:
            st["ownPosts"] = (st["ownPosts"] + [str(ts)])[-200:]
            st["threads"].setdefault(str(thread_ts or ts), float(thread_ts or ts))
        sc._save(project_id, st)
    return ts


def _notice(room_id: str, body: str, kind: str, ch: dict, **extra) -> None:
    if room_id:
        _d().chatroom.post_notice(room_id, sc.SENDER, body, {
            "noticeKind": sc.NOTICE, "slack": {"kind": kind, "channel": ch["id"],
                                               "channelName": ch.get("name") or "", **extra}})


# ---------------------------------------------------------------------------
# The joining hub
# ---------------------------------------------------------------------------

def _joins_file():
    return _d().DASHBOARD_DIR / "slack" / "joins.json"


def _jload() -> dict:
    try:
        d = json.loads(_joins_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    if not isinstance(d.get("joins"), dict):
        d["joins"] = {}
    if not isinstance(d.get("prefix"), str):
        d["prefix"] = ""
    return d


def _jsave(d: dict) -> bool:
    f = _joins_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        durable.write_tmp(tmp, json.dumps(d, indent=2, ensure_ascii=False))
        tmp.replace(f)
        changes.note("inbox")
        return True
    except OSError as e:
        _log(f"cannot save the join requests: {e}")
        return False


def _jmark(jid: str, **fields) -> None:
    """A step of the set-up written down before the next one is taken; raises
    OSError when it could not be saved, which stops the set-up."""
    with _JLOCK:
        d = _jload()
        r = d["joins"].get(jid)
        if r is None:
            raise OSError("the request is gone")
        r.update(fields)
        if not _jsave(d):
            raise OSError("the join requests could not be saved")


def _project_on(channel_id: str) -> dict | None:
    for p in _d().load_projects():
        ch = sc.sanitize(p.get("slackChannel"))
        if ch and ch["id"] == channel_id:
            return p
    return None


def _label(ch: dict) -> str:
    return f"#{ch['name']}" if ch.get("name") else ch["id"]


def view(rec: dict) -> dict:
    """What the left panel and the request's page show."""
    ch = rec.get("channel") or {}
    return {"id": rec["id"], "state": rec["state"], "channel": _label(ch), "channelId": ch.get("id") or "",
            "channelUrl": ch.get("url") or "", "at": rec.get("at") or 0, "why": rec.get("why") or "",
            "answer": copy.deepcopy(rec.get("answer") or {}), "projectId": rec.get("projectId") or ""}


def joins() -> list[dict]:
    """The join requests the left panel shows (newest first); [] while
    Experimental is off. A joined one is shown as its project, not here."""
    if not experimental.enabled():
        return []
    with _JLOCK:
        d = _jload()
    out = [view(r) for r in d["joins"].values() if r.get("state") in ("sending", "waiting", "declined", "failed")]
    return sorted(out, key=lambda r: -float(r["at"]))


def request(text, now: float | None = None, background: bool = True) -> dict:
    """The person's Join a collaboration: the channel, nothing else. The hub
    posts the request there; the request waits for someone already in.
    Returns its view; raises sc.Refused."""
    now = time.time() if now is None else now
    sc._experimental()
    ref = sc.parse_ref(text)
    if ref is None:
        raise sc.Refused("give the channel's link, or its name and id.")
    if _project_on(ref["id"]):
        raise sc.Refused("a project on this hub already uses this channel: open it from the left panel.")
    with _JLOCK:
        d = _jload()
        if any((r.get("channel") or {}).get("id") == ref["id"] and r.get("state") in ("sending", "waiting")
               for r in d["joins"].values()):
            raise sc.Refused("you already asked to join through this channel.")
        rec = {"id": "j-" + uuid.uuid4().hex[:10], "req": "r" + uuid.uuid4().hex[:10],
               "channel": {**ref, "setAt": now}, "at": now, "state": "sending", "why": "", "ts": "",
               "answer": {}, "lastTry": 0.0, "projectId": ""}
        d["joins"][rec["id"]] = rec
        _jsave(d)
        _REQ_SENDING.add(rec["id"])     # from now on Cancel waits for the send
    _log(f"asking to join through {_label(rec['channel'])} ({rec['id']})")
    if background:
        threading.Thread(target=_send_request, args=(rec["id"], now), daemon=True, name="slack-join").start()
    else:
        _send_request(rec["id"], now)
    with _JLOCK:
        return view(_jload()["joins"].get(rec["id"]) or rec)


def _jupdate(jid: str, **fields) -> dict | None:
    with _JLOCK:
        d = _jload()
        r = d["joins"].get(jid)
        if r is None:
            return None
        r.update(fields)
        _jsave(d)
        return copy.deepcopy(r)


def _settle(jid: str, **fields) -> dict | None:
    """The send's outcome on its record, unless Cancel came while it was being
    sent ("cancelling"): then the record goes, and the copy says so."""
    with _JLOCK:
        d = _jload()
        r = d["joins"].get(jid)
        if r is None:
            return None
        if r.get("state") == "cancelling":
            d["joins"].pop(jid)
            _jsave(d)
            return {**copy.deepcopy(r), "cancelled": True}
        r.update(fields)
        _jsave(d)
        return copy.deepcopy(r)


_REQ_SENDING: set[str] = set()  # requests whose send runs now, in any copy of the hub (under _JLOCK)
copies.share("slack_join.sending", _JLOCK, _REQ_SENDING, own=True)


def _send_request(jid: str, now: float) -> None:
    with _JLOCK:
        d = _jload()
        rec, prefix = copy.deepcopy(d["joins"].get(jid)), d["prefix"]
        if not rec or rec["state"] != "sending":
            if rec and rec["state"] == "cancelling":
                d["joins"].pop(jid)     # cancelled before its send began: nothing to take back
                _jsave(d)
            _REQ_SENDING.discard(jid)
            return
        _REQ_SENDING.add(jid)
    text = f"{sc.hub_line(JOINING)}\n{control_line('join', {'req': rec['req']})}"
    try:
        return _send_and_settle(jid, rec, text, now, prefix)
    finally:
        with _JLOCK:
            _REQ_SENDING.discard(jid)


def _send_and_settle(jid: str, rec: dict, text: str, now: float, prefix: str) -> None:
    try:
        ts, prefix = _write(rec["channel"], text, "", prefix)
        got = _settle(jid, state="waiting", ts=ts, why="", lastTry=now)
        _log(f"join request {jid} posted")
        if got and got.get("cancelled"):
            # #459 review 1: Cancel came during the send; the request is in the
            # channel now, so take it back there too.
            try:
                _, prefix = _write(rec["channel"], f"{sc.hub_line(JOINING)}\n{control_line('cancel', {'req': rec['req']})}",
                                   ts, prefix)
                _log(f"join request {jid} cancelled after its send")
            except Exception as e:      # noqa: BLE001
                _log(f"cancel of {jid} not posted: {str(e)[:200]}")
    except slack_reader.ReadError as e:
        why = sc._clean(str(e))[:300]
        lead = "Maybe sent" if e.code == "unsure" else "Not sent"
        _settle(jid, state="failed", why=f"{lead}: " + (sc.UNSURE_WHY if e.code == "unsure" else why))
        prefix = getattr(e, "prefix", "") or prefix
        _log(f"join request {jid} not sent: {why[:200]}")
    except Exception as e:      # noqa: BLE001 — never left "sending"
        _settle(jid, state="failed", why=f"Not sent: {sc._clean(str(e))[:300]}")
        _log(f"join request {jid} send error: {str(e)[:200]}")
    with _JLOCK:
        d = _jload()
        d["prefix"] = prefix or d["prefix"]
        _jsave(d)


def cancel(jid: str, background: bool = True) -> dict:
    """Cancel request (waiting), or Remove (declined, not sent): the request
    goes; a waiting one tells the hubs already in, whose cards close."""
    sc._experimental()
    with _JLOCK:
        d = _jload()
        rec = d["joins"].get(str(jid or ""))
        if rec is None or rec.get("state") == "cancelling":
            raise sc.Refused("no such request.")
        if rec.get("state") == "sending" and rec["id"] in _REQ_SENDING:
            # #459 review 1: its send is under way; the sender takes it back
            # once the post is there (or drops it if the post fails).
            rec["state"] = "cancelling"
            _jsave(d)
            return {"id": rec["id"], "state": "removed"}
        d["joins"].pop(rec["id"])
        _jsave(d)
    if rec.get("state") == "waiting" and rec.get("ts"):
        def tell():
            try:
                with _JLOCK:
                    prefix = _jload()["prefix"]
                _write(rec["channel"], f"{sc.hub_line(JOINING)}\n{control_line('cancel', {'req': rec['req']})}",
                       rec["ts"], prefix)
            except Exception as e:      # noqa: BLE001 — the request is gone here all the same
                _log(f"cancel of {jid} not posted: {str(e)[:200]}")
        if background:
            threading.Thread(target=tell, daemon=True, name="slack-join").start()
        else:
            tell()
    return {"id": rec["id"], "state": "removed"}


def again(jid: str, now: float | None = None, background: bool = True) -> dict:
    """Ask again, on a declined (or not sent) request: a new request on the same channel."""
    sc._experimental()
    with _JLOCK:
        rec = copy.deepcopy(_jload()["joins"].get(str(jid or "")))
    if rec is None or rec.get("state") not in ("declined", "failed"):
        raise sc.Refused("only a declined or unsent request can be asked again.")
    cancel(jid, background=background)
    ch = rec["channel"]
    return request(ch.get("url") or (f"#{ch['name']} {ch['id']}" if ch.get("name") else ch["id"]),
                   now=now, background=background)


def _due_joins(now: float) -> list[dict]:
    with _JLOCK:
        d = _jload()
    every = JOIN_READ_S
    return [copy.deepcopy(r) for r in d["joins"].values()
            if r.get("state") == "waiting" and r.get("ts") and now - float(r.get("lastTry") or 0) >= every]


def read_joins(now: float | None = None) -> list[str]:
    """Reads each waiting request's thread for its answer. Returns the ids answered."""
    if not experimental.enabled() or not _d().agent_switch.is_on("claude"):
        return []
    now = time.time() if now is None else now
    done = []
    if not _RJ.acquire(blocking=False):
        return done
    try:
        for rec in _due_joins(now):
            try:
                if _read_join(rec, now):
                    done.append(rec["id"])
            except Exception as e:      # noqa: BLE001 — tried again at the next poll
                _log(f"read of {rec['id']} failed: {str(e)[:200]}")
    finally:
        _RJ.release()
    return done


def due(now: float | None = None) -> bool:
    """Whether a waiting request's thread is due a read (the progress loop asks each minute)."""
    return bool(_due_joins(time.time() if now is None else now))


def _answer_in(rec: dict, replies) -> tuple | None:
    """The first Let in or Decline addressed to this hub in the request's
    thread: (verb, data, reply, hub)."""
    me = sc.hub_id()
    for r in sorted(replies, key=lambda m: float(m.ts)):
        fh = sc.from_hub({"kind": "reply", "text": r.text})
        ctl = control_of(fh["text"]) if fh else None
        if ctl and ctl[0] in ("letin", "decline") and ctl[1].get("req") == rec["req"] \
                and ctl[1].get("to") == me:
            return ctl[0], ctl[1], r, fh
    return None


def _read_join(rec: dict, now: float) -> bool:
    ch = rec["channel"]
    _jupdate(rec["id"], lastTry=now)
    with _JLOCK:
        prefix = _jload()["prefix"]
    label = f"thread:{rec['ts']}"
    res, prefix = slack_reader.run([sc._thread_query(ch["id"], rec["ts"], label)], prefix)
    ans = res.answers.get(label)
    with _JLOCK:
        d = _jload()
        d["prefix"] = prefix or d["prefix"]
        _jsave(d)
    if ans is None:
        err = res.errors.get(label)
        _log(f"the thread of {rec['id']} could not be read: {str(err)[:200]}")
        return False
    found = _answer_in(rec, list(ans.get("replies") or []))
    if not found:
        return False
    verb, data, r, fh = found
    who = {"name": sc._clean(r.author)[:80] or "someone", "hub": fh["hub"], "hubId": fh["id"], "at": float(r.ts)}
    parent = ans.get("parent")
    if parent is not None:
        # P515: this hub's own person (the request is its post), so the hub
        # that let it in is shown with its machine when it is the same person's.
        who["selfName"] = sc._clean(parent.author)[:80]
    if verb == "decline":
        _jupdate(rec["id"], state="declined", answer=who)
        _log(f"{rec['id']} declined by {who['hub']}")
        return True
    bad = _bad_letin(data)
    if bad:
        # #459 merge check: a crafted or broken Let in sets nothing up.
        _jupdate(rec["id"], state="failed", answer=who,
                 why=f"Not set up: the answer from {who['name']} could not be read ({bad}).")
        _log(f"{rec['id']}: Let in from {who['hub']} refused: {bad}")
        return True
    ids = [str(x.get("id") or "") for x in data.get("docs") or []][:MAX_DOCS]
    ids = [i for i in ids if re.fullmatch(r"F[A-Z0-9]{8,}", i)]
    canvases = {}
    if ids:
        canvases, prefix = sc._read_canvases(ids, prefix)
        with _JLOCK:
            d = _jload()
            d["prefix"] = prefix or d["prefix"]
            _jsave(d)
    if not experimental.enabled():
        return False
    # #459 merge check: written down before anything is made, and never
    # tried again from here ("settingUp" is not "waiting"): one project at most.
    try:
        _jmark(rec["id"], state="settingUp", answer=who)
    except OSError as e:
        _log(f"{rec['id']}: not set up, the request could not be marked: {e}")
        return False
    try:
        pid = set_up(rec, data, who, canvases, now, made=lambda pid: _jmark(rec["id"], projectId=pid))
    except Exception as e:      # noqa: BLE001 — stopped: never set up twice
        _log(f"{rec['id']}: set-up stopped: {str(e)[:200]}")
        _jupdate(rec["id"], state="failed", why=f"Not set up: {sc._clean(str(e))[:200]}")
        return True
    _jupdate(rec["id"], state="joined", answer=who, projectId=pid)
    _log(f"{rec['id']} let in by {who['hub']}: project {pid}")
    return True


# ---------------------------------------------------------------------------
# Setting the project up from what arrived
# ---------------------------------------------------------------------------

def _bad_letin(data: dict) -> str:
    """Why a Let in's data cannot be used (its shape), or ""."""
    proj = data.get("project", {})
    if not isinstance(proj, dict) or any(not isinstance(proj.get(k, ""), str) for k in ("name", "colour", "code")):
        return "project"
    docs = data.get("docs", [])
    if not isinstance(docs, list) or len(docs) > 1000:
        return "docs"
    for x in docs:
        if not isinstance(x, dict) or not isinstance(x.get("id", ""), str) \
                or not isinstance(x.get("path", ""), str) or "\x00" in x.get("path", ""):
            return "docs"
    members = data.get("members", [])
    if not isinstance(members, list) or any(
            not isinstance(m, dict) or any(not isinstance(m.get(k, ""), str) for k in ("id", "name", "hub"))
            for m in members):
        return "members"
    stays = data.get("stays", [])
    if not isinstance(stays, list) or any(not isinstance(s, str) for s in stays):
        return "stays"
    return ""


def _safe_rel(path) -> str:
    """A document's path as sent, kept only when it is a plain relative
    Markdown path inside Documents (not in Shared/)."""
    if not isinstance(path, str) or "\x00" in path:
        return ""
    p = path.replace("\\", "/").strip().lstrip("/")
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or any(x == ".." or x.startswith(".") for x in parts) or parts[0].lower() == "shared":
        return ""
    if not parts[-1].lower().endswith(DOC_EXTS) or len("/".join(parts)) > 300:
        return ""
    return "/".join(parts)


def _free_name(name: str) -> str:
    taken = {str(p.get("name") or "").lower() for p in _d().load_projects()}
    base = " ".join(str(name or "").split())[:80] or "Shared project"
    out, n = base, 2
    while out.lower() in taken:
        out = f"{base} ({n})"
        n += 1
    return out


def set_up(rec: dict, data: dict, who: dict, canvases: dict, now: float, made=None) -> str:
    """The joined project, from what arrived: a documents project with its
    name and colour, the channel set, its documents in Documents, the members
    known as the channel's peers, and a PO chat whose first row says who let
    you in. Returns the project's id."""
    proj_in = data.get("project") if isinstance(data.get("project"), dict) else {}
    pid = _d().make_joined_project(_free_name(proj_in.get("name") or ""))
    if made:
        made(pid)               # raises when it could not be written down: stop here
    proj = _d().find_project(pid)
    colour = str(proj_in.get("colour") or "")
    metas = {}
    if re.fullmatch(r"#[0-9A-Fa-f]{6}|[a-z]{3,12}", colour):
        metas["colour"] = colour
    code = sc._clean(proj_in.get("code") or "")[:300]
    if code:
        metas["collabCode"] = code
    ch = {**{k: v for k, v in rec["channel"].items() if k != "setAt"}, "setAt": float(who["at"])}
    metas["slackChannel"] = sc.sanitize(ch)
    _d()._set_project_metas(pid, metas)
    proj = _d().find_project(pid) or proj
    docs_dir = _d().project_documents_dir(proj, persist=True)
    root = os.path.realpath(docs_dir)
    arrived, missing = [], []
    for x in (data.get("docs") or [])[:MAX_DOCS]:
        if not isinstance(x, dict):
            continue
        rel = _safe_rel(x.get("path"))
        fid = str(x.get("id") or "")
        if not rel:
            continue
        if fid not in canvases:
            missing.append(rel)
            continue
        path = os.path.join(docs_dir, *rel.split("/"))
        try:
            if os.path.commonpath([root, os.path.realpath(path)]) != root:
                continue
        except ValueError:
            continue
        _, body = sc._split_hub_line(canvases[fid])
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if os.path.commonpath([root, os.path.realpath(os.path.dirname(path))]) != root:
                continue
            tmp = f"{path}.{os.getpid()}.tmp"       # no lock is held, and another copy of the hub may write it too
            durable.write_tmp(tmp, body if body.endswith("\n") else body + "\n")
            os.replace(tmp, path)
            arrived.append(rel)
        except (OSError, ValueError) as e:
            _log(f"{rel} not written: {e}")
            missing.append(rel)
    ch = metas["slackChannel"]
    with sc._LOCK:
        st = sc._state_for(pid, ch)
        sc.note_self(st, who.get("selfName"))
        st["peers"][who["hubId"]] = {"name": who["name"], "hub": who["hub"], "at": now}
        for m in data.get("members") or []:
            if isinstance(m, dict) and sc._HUB_ID.fullmatch(str(m.get("id") or "")) and m["id"] != sc.hub_id():
                st["peers"].setdefault(m["id"], {"name": _words(m.get("name"), 80), "hub": _words(m.get("hub"), 40),
                                                 "at": now})
        by = sc.peer_label(st, who["hubId"], who["name"], who["hub"])
        sc._save(pid, st)
    stays = [_words(s, 120) for s in (data.get("stays") or []) if isinstance(s, str)][:20]
    name = (_d().find_project(pid) or {}).get("name") or ""
    first = who["name"].split()[0] if who["name"] else "their"
    parts = [f"You are in {name}. "
             + (f"{len(arrived)} document{'s' if len(arrived) != 1 else ''} arrived" if arrived
                else "No documents arrived")]
    if stays:
        parts.append(f"; {len(stays)} file{'s' if len(stays) != 1 else ''} stay on {first}'s hub ({', '.join(stays)})")
    if missing:
        parts.append(f"; {len(missing)} could not be read ({', '.join(missing[:5])})")
    text = "".join(parts) + "."
    if code:
        text += (f" Code: {code}, not copied; you need your own access to it. Clone it, then set this "
                 "project's Code folder.")
    _notice(_d().find_project(pid).get("poRoomId") or "", f"**{by}** let you in: {text}",
            "joined", ch, author=who["name"], who=by, hub={"name": who["hub"], "id": who["hubId"]},
            text=text, docs=arrived, stays=stays, code=code,
            docPaths=[os.path.join(docs_dir, *r.split("/")) for r in arrived])
    return pid


# ---------------------------------------------------------------------------
# A hub already in: the requests, and the other control posts
# ---------------------------------------------------------------------------

def on_control(project: dict, ch: dict, st: dict, it: dict, fh: dict, now: float, after: list) -> bool:
    """A control post read in a project's channel (under ``sc._LOCK``, in
    ``slack_channel._show``): handled here and never shown as a shared row. Posts
    to make in answer (a hello back) go to ``after``. False for a hub post
    that is not a control post."""
    ctl = control_of(fh["text"])
    if not ctl:
        return looks_control(fh["text"])    # cut short or crafted: dropped, never a row
    verb, data = ctl
    if not _same_author(st, fh["id"], it.get("authorId")):
        # #459 review 1: a hub id is bound to the Slack person first seen
        # posting it; another person writing that hub's line is not that hub.
        _log(f"{verb} as {fh['id']} from another Slack person: ignored")
        return True
    room_id = sc._po_room(project)
    author = it["author"]
    peers = st["peers"]
    reqs = st.setdefault("joinReqs", {})
    if verb == "join" and it["kind"] == "message":
        req = str(data.get("req") or "")
        if re.fullmatch(r"r[0-9a-f]{10}", req) and req not in reqs:
            reqs[req] = {"req": req, "ts": it["ts"], "hubId": fh["id"], "hub": fh["hub"], "name": author,
                         "at": now, "state": "open", "why": ""}
    elif verb in ("letin", "decline") and it["kind"] == "reply":
        req = str(data.get("req") or "")
        jr = reqs.get(req)
        to, to_name = str(data.get("to") or ""), _words(data.get("toName"), 80)
        to_hub = _words(data.get("toHub"), 40)
        if jr is not None:
            to_name, to_hub = jr.get("name") or to_name, jr.get("hub") or to_hub
        if verb == "letin" and sc._HUB_ID.fullmatch(to) and to != sc.hub_id():
            peers[to] = {"name": to_name, "hub": to_hub, "at": now}
        if jr is not None and jr.get("state") in ("open", "answering"):
            # The first answer counts: this card closes with who answered.
            # P515: each hub shown by its person, the machine added only for
            # a person with two hubs here.
            by = sc.peer_label(st, fh["id"], author, fh["hub"])
            whom = sc.peer_label(st, to, to_name, to_hub) if to_name else "someone"
            jr.update(state="answered", answer={"verdict": verb, "name": author, "hub": fh["hub"], "who": by,
                                                "at": float(it["ts"]), "mine": False})
            did = "let" if verb == "letin" else "declined"
            what = f"let {whom} in" if verb == "letin" else f"declined {whom}"
            _notice(room_id, f"**{by}** {what}", "joinAnswer", ch, author=author, who=by,
                    hub={"name": fh["hub"], "id": fh["id"]}, verdict=verb, toName=to_name, toHub=to_hub,
                    toWho=whom, did=did)
    elif verb == "cancel" and it["kind"] == "reply":
        jr = reqs.get(str(data.get("req") or ""))
        if jr is not None and jr.get("state") == "open" and jr.get("hubId") == fh["id"]:
            jr.update(state="withdrawn", answer={"at": float(it["ts"])})
    elif verb == "hello" and it["kind"] == "message":
        if float(it["ts"]) > float(st["leftAt"].get(fh["id"]) or 0):
            known = fh["id"] in peers
            peers[fh["id"]] = {"name": author, "hub": fh["hub"], "at": now}
            if not known:
                after.append(("hello-back", it["ts"]))
    elif verb == "hello-back" and it["kind"] == "reply":
        # #439: Slack Router may hand a reply after a later message of the
        # same hub: a hello-back older than that hub's leave adds it no more.
        if float(it["ts"]) > float(st["leftAt"].get(fh["id"]) or 0):
            peers[fh["id"]] = {"name": author, "hub": fh["hub"], "at": now}
    elif verb == "left" and it["kind"] == "message":
        by = sc.peer_label(st, fh["id"], author, fh["hub"])
        peers.pop(fh["id"], None)
        st["leftAt"][fh["id"]] = float(it["ts"])
        _notice(room_id, f"**{by}** left the collaboration", "left", ch, author=author, who=by,
                hub={"name": fh["hub"], "id": fh["id"]})
    _prune_reqs(st, now)
    return True


def _same_author(st: dict, hub: str, author_id) -> bool:
    """Trust on first sight: the first Slack person seen posting as a hub id
    owns it on this hub; a later post with that hub line by another person is
    not that hub's. (Two hubs may share one person; one hub never has two.)
    Slack alone cannot vouch for a hub never seen before: the channel's people
    are the boundary, as for every hub post (#434)."""
    author_id = str(author_id or "")
    if not author_id:
        return False            # #459 review 2: no Slack person, no control
    seen = st.setdefault("hubAuthors", {})
    if seen.get(hub, author_id) != author_id:
        return False
    seen[hub] = author_id
    return True


def _prune_reqs(st: dict, now: float) -> None:
    reqs = st.get("joinReqs") or {}
    st["joinReqs"] = {k: v for k, v in reqs.items()
                      if v.get("state") in ("open", "answering") or now - float(v.get("at") or 0) <= KEEP_DONE_S}


def _brake_take(project_id: str, ch: dict, now: float | None = None) -> bool:
    """A hello (or hello back) counts in the hour's posts like a share
    (#434's brake): False, and nothing posted, once the hour is full."""
    now = time.time() if now is None else now
    with sc._LOCK:
        st = sc._state_for(project_id, ch)
        if st["brake"].get("on") or sc._brake_count(st, now) >= sc.BRAKE_POSTS:
            return False
        st["sentLog"] = [t for t in st["sentLog"] if now - float(t) <= sc.BRAKE_WINDOW_S] + [now]
        sc._save(project_id, st)
    return True


def after_read(project: dict, ch: dict, after: list) -> None:
    """The posts a read asked for (a hello back), sent once it saved."""
    for verb, thread in after:
        if not _brake_take(project["id"], ch):
            _log(f"{verb} not posted: the hour's posts are used up")
            continue
        try:
            _project_post(project["id"], ch, f"{sc.hub_line(project.get('name') or '')}\n{control_line(verb)}",
                          thread)
        except Exception as e:      # noqa: BLE001 — the other hub knows this one from its next post
            _log(f"{verb} not posted: {str(e)[:200]}")


def hello(project_id: str, background: bool = True) -> None:
    """A project that just set its channel greets the hubs already there."""
    if not experimental.enabled():
        return
    proj = _d().find_project(project_id)
    ch = sc.sanitize((proj or {}).get("slackChannel"))
    if not ch or not sc._po_room(proj):
        return

    def go():
        if not _brake_take(project_id, ch):
            _log("hello not posted: the hour's posts are used up")
            return
        try:
            _project_post(project_id, ch, f"{sc.hub_line(proj.get('name') or '')}\n{control_line('hello')}")
        except Exception as e:      # noqa: BLE001 — the others learn this hub from its first share
            _log(f"hello not posted: {str(e)[:200]}")
    if background:
        threading.Thread(target=go, daemon=True, name="slack-hello").start()
    else:
        go()


# ---------------------------------------------------------------------------
# The card: what goes, and the answer
# ---------------------------------------------------------------------------

def _git_remote(path: str) -> str:
    if not path:
        return ""
    try:
        import subprocess
        out = subprocess.run(["git", "-C", path, "remote", "get-url", "origin"], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    url = out.stdout.strip() if out.returncode == 0 else ""
    # A remote with a password or token in it is never sent.
    return "" if re.search(r"//[^/@\s]+:[^/@\s]+@", url) else url[:300]


def documents_of(project: dict) -> dict:
    """What the card lists: ``{docs: [{path, size}], stays: [path], code}``:
    the Markdown files of Documents (not Shared/), the other files (they stay:
    only text documents go across), and a code project's repository address."""
    docs, stays = [], []
    try:
        root = _d().project_documents_dir(project, persist=False)
    except Exception:       # noqa: BLE001
        root = ""
    if root and os.path.isdir(root):
        n = 0
        for dirpath, dirnames, files in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root)
            dirnames[:] = sorted(x for x in dirnames if not x.startswith(".")
                                 and not (rel_dir == "." and x.lower() == "shared"))
            for f in sorted(files):
                if f.startswith(".") or f.endswith(".tmp"):
                    continue
                n += 1
                if n > MAX_LISTED:
                    break
                rel = os.path.normpath(os.path.join(rel_dir, f)).replace(os.sep, "/")
                full = os.path.join(dirpath, f)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    continue
                if f.lower().endswith(DOC_EXTS) and size <= sc.CANVAS_MAX - 200 and len(docs) < MAX_DOCS:
                    docs.append({"path": rel, "size": size})
                else:
                    stays.append(rel)
    code = _git_remote(project.get("path") or "") if project.get("kind") != "documents" else ""
    return {"docs": docs, "stays": stays, "code": code}


def inbox_rows() -> list[dict]:
    """The open join requests of every project, for the Inbox ("Needs your
    answer"); [] while Experimental is off."""
    if not experimental.enabled():
        return []
    out = []
    for p in _d().load_projects():
        ch = sc.sanitize(p.get("slackChannel"))
        if not ch or not sc._po_room(p):
            continue
        st = sc._load(p["id"])     # a whole file (atomic replace): no lock to wait on
        if not st or st.get("channel") != ch["id"]:
            continue
        for jr in (st.get("joinReqs") or {}).values():
            if jr.get("state") not in ("open", "answering"):
                continue
            out.append({"projectId": p["id"], "roomId": sc._po_room(p), "project": p.get("name") or "",
                        "req": jr["req"],
                        "name": jr.get("name") or "someone", "hub": jr.get("hub") or "",
                        "who": sc.peer_label(st, jr.get("hubId") or "", jr.get("name"), jr.get("hub")),
                        "channel": sc._chan_label(ch, st), "at": jr.get("at") or 0,
                        "state": jr["state"], "why": jr.get("why") or ""})
    return sorted(out, key=lambda r: float(r["at"]))


def card(project_id: str, req: str) -> dict:
    """One request's card in full: who asks, and what would go."""
    sc._experimental()
    proj, ch = sc._project_channel(project_id)
    with sc._LOCK:
        st = sc._state_for(project_id, ch)
        jr = copy.deepcopy((st.get("joinReqs") or {}).get(str(req or "")))
    if jr is None:
        raise sc.Refused("no such request.")
    return {**jr, "who": sc.peer_label(st, jr.get("hubId") or "", jr.get("name"), jr.get("hub")),
            "projectId": project_id, "project": proj.get("name") or "", "channel": sc._chan_label(ch, st),
            **documents_of(proj)}


def answer(project_id: str, req: str, verdict: str, skip=(), now: float | None = None,
           background: bool = True) -> dict:
    """Let in (``letin``) or Decline (``decline``) on a request's card. Let in
    sends the project's name and colour, the channel, its Markdown documents
    but the ones unticked (``skip``: their paths), and a code project's
    repository address; never a local path, a task, an agent, the PO or its
    chat, or usage. Returns ``{state}``; raises sc.Refused."""
    now = time.time() if now is None else now
    sc._experimental()
    if verdict not in ("letin", "decline"):
        raise sc.Refused("the answer is letin or decline.")
    proj, ch = sc._project_channel(project_id)
    with sc._LOCK:
        st = sc._state_for(project_id, ch)
        jr = (st.get("joinReqs") or {}).get(str(req or ""))
        if jr is None:
            raise sc.Refused("no such request.")
        if jr.get("state") != "open":
            raise sc.Refused("this request was answered already." if jr.get("state") == "answered"
                             else "this request is being answered." if jr.get("state") == "answering"
                             else "this request was withdrawn.")
        jr.update(state="answering", why="")
        sc._save(project_id, st)
        jr = copy.deepcopy(jr)
    args = (project_id, jr, verdict, [str(s) for s in (skip or [])], now)
    if background:
        threading.Thread(target=_send_answer, args=args, daemon=True, name="slack-join").start()
    else:
        _send_answer(*args)
    return {"state": "answering"}


def _send_answer(project_id: str, jr: dict, verdict: str, skip: list, now: float) -> None:
    proj = _d().find_project(project_id) or {}
    ch = sc.sanitize(proj.get("slackChannel"))
    if not ch:
        return
    line = sc.hub_line(proj.get("name") or "")
    data = {"req": jr["req"], "to": jr["hubId"], "toName": jr.get("name") or "", "toHub": jr.get("hub") or ""}
    sent_docs, stays = [], []
    try:
        if verdict == "letin":
            what = documents_of(proj)
            root = _d().project_documents_dir(proj, persist=False)
            skipset = {s.replace("\\", "/") for s in skip}
            with sc._LOCK:
                prefix = sc._state_for(project_id, ch)["prefix"]
            for doc in what["docs"]:
                if doc["path"] in skipset:
                    continue
                with open(os.path.join(root, *doc["path"].split("/")), encoding="utf-8") as f:
                    content = f.read(sc.CANVAS_MAX)
                sent, prefix = slack_reader.write(slack_reader.Write(
                    slack_reader.CREATE_CANVAS, sc.mark(content, line), title=doc["path"][:120]), prefix)
                if not sent.canvas_id:
                    raise slack_reader.ReadError(f"{doc['path']} could not be sent.", "error")
                sent_docs.append({"id": sent.canvas_id, "path": doc["path"]})
            with sc._LOCK:
                st = sc._state_for(project_id, ch)
                st["prefix"] = prefix or st["prefix"]
                members = [{"id": k, "name": v.get("name") or "", "hub": v.get("hub") or ""}
                           for k, v in st["peers"].items() if k != jr["hubId"] and isinstance(v, dict)]
                sc._save(project_id, st)
            stays = [os.path.basename(s) for s in what["stays"]][:20]
            data.update(project={"name": proj.get("name") or "", "colour": str(proj.get("colour") or ""),
                                 "code": what["code"]},
                        docs=sent_docs, stays=stays, members=members)
        _project_post(project_id, ch, f"{line}\n{control_line(verdict, data)}", jr["ts"])
    except Exception as e:      # noqa: BLE001 — the card is open again, with why
        why = sc._clean(str(e))[:300]
        with sc._LOCK:
            st = sc._state_for(project_id, ch)
            q = (st.get("joinReqs") or {}).get(jr["req"])
            if q is not None and q.get("state") == "answering":
                q.update(state="open", why=f"Not sent: {why}")
                sc._save(project_id, st)
        _log(f"answer to {jr['req']} not sent: {why[:200]}")
        return
    with sc._LOCK:
        st = sc._state_for(project_id, ch)
        q = (st.get("joinReqs") or {}).get(jr["req"])
        if q is not None:
            q.update(state="answered", why="", answer={"verdict": verdict, "name": "You", "who": "You",
                                                       "at": time.time(), "mine": True})
        if verdict == "letin":
            st["peers"][jr["hubId"]] = {"name": jr.get("name") or "", "hub": jr.get("hub") or "", "at": time.time()}
        whom = (sc.peer_label(st, jr.get("hubId") or "", jr.get("name"), jr.get("hub"))
                if jr.get("name") else "someone")
        sc._save(project_id, st)
    if verdict == "letin":
        n = len(sent_docs)
        text = (f"{n} document{'s' if n != 1 else ''}, the channel, and the project's name and colour"
                + (", and its code's address" if data.get("project", {}).get("code") else "") + ".")
        _notice(sc._po_room(proj), f"**You** let {whom} in: {text}", "joinAnswer", ch, author="You",
                verdict=verdict, toName=jr.get("name") or "", toHub=jr.get("hub") or "", toWho=whom, mine=True,
                docs=[d["path"] for d in sent_docs], text=text)
    else:
        _notice(sc._po_room(proj), f"**You** declined {whom}.", "joinAnswer", ch, author="You", verdict=verdict,
                toName=jr.get("name") or "", toHub=jr.get("hub") or "", toWho=whom, mine=True)
    _log(f"{verdict} sent for {jr['req']}")


# ---------------------------------------------------------------------------
# Leaving
# ---------------------------------------------------------------------------

def leave(project_id: str, now: float | None = None, background: bool = True) -> dict:
    """Leave this collaboration: this hub stops sharing through the channel
    and tells the others; the project, its documents and its chat stay."""
    now = time.time() if now is None else now
    sc._experimental()
    proj, ch = sc._project_channel(project_id)
    with sc._LOCK:
        st = sc._state_for(project_id, ch)
        label = sc._chan_label(ch, st)
    ok, err = _d()._set_project_metas(project_id, {"slackChannel": None,
                                                    "slackLeft": {"at": now, "name": label}})
    if not ok:
        raise sc.Refused(f"could not leave: {err}")
    _notice(sc._po_room(proj), f"**You** left the collaboration through {label}.", "left", ch, author="You",
            mine=True)
    text = f"{sc.hub_line(proj.get('name') or '')}\n{control_line('left')}"

    def tell():
        try:
            with sc._LOCK:
                prefix = sc._state_for(project_id, ch)["prefix"]
            _write(ch, text, "", prefix)
        except Exception as e:      # noqa: BLE001 — left here all the same
            _log(f"left not posted: {str(e)[:200]}")
    if background:
        threading.Thread(target=tell, daemon=True, name="slack-left").start()
    else:
        tell()
    return {"left": True, "at": now, "name": label}

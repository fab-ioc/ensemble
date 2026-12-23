"""Slack Router's PO-only actions: the migration (ensemble_slack_router_import)
and the manual reroute of one routed message (ensemble_slack_router_reroute, #9).

Each takes (its setup folder, the hub's initiatives as {"id", "name",
"folder"}, the page's arguments) and returns what the page shows. The old
setup named by ``folder`` or ``project`` is only ever read (migrate.py)."""

from __future__ import annotations

import importlib.util
import hashlib
import json
import re
import secrets
import time
from pathlib import Path

import copies

_spec = importlib.util.spec_from_file_location("slack_router_migrate", Path(__file__).with_name("migrate.py"))
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)

_check_spec = importlib.util.spec_from_file_location("slack_router_check", Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(_check_spec)
_check_spec.loader.exec_module(check)

# A dry run made through one copy of the hub may be applied through another.
_IMPORT_PREVIEWS = {}
_IMPORT_PREVIEWS_LOCK = copies.Lock("slack router previews")
copies.share("slack_router.previews", _IMPORT_PREVIEWS_LOCK, _IMPORT_PREVIEWS)
_IMPORT_PREVIEW_TTL = 15 * 60


def _plan_fingerprint(planned):
    fields = ("source", "setup", "files", "rows", "notes", "watch", "watchFile", "stateFile",
              "cursors", "threadRoutes", "problems", "counts", "unreadable", "clashes", "text",
              "unsafe", "unsafeReason", "manifest")
    payload = {key: planned.get(key) for key in fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


def _save_preview(token, source, take, planned):
    now = time.monotonic()
    with _IMPORT_PREVIEWS_LOCK:
        for key, value in list(_IMPORT_PREVIEWS.items()):
            if now - value["at"] > _IMPORT_PREVIEW_TTL:
                del _IMPORT_PREVIEWS[key]
        _IMPORT_PREVIEWS[token] = {"at": now, "source": source, "take": take,
                                  "fingerprint": _plan_fingerprint(planned)}
        while len(_IMPORT_PREVIEWS) > 64:
            oldest = min(_IMPORT_PREVIEWS, key=lambda key: _IMPORT_PREVIEWS[key]["at"])
            del _IMPORT_PREVIEWS[oldest]


def _source(projects, args):
    folder = str(args.get("folder") or "").strip()
    if not folder and args.get("project"):
        folder = next((p.get("folders") or p["folder"] for p in projects if p["id"] == args["project"]), "")
    if not folder:
        raise ValueError("Choose the old initiative, or give the folder its files are in.")
    return folder


def _brief(planned):
    """A plan summary for the PO tool, without the full proposed routing map."""
    return {k: v for k, v in planned.items()
            if k not in ("text", "manifest", "watch", "cursors", "threadRoutes")}


def sources(setup, projects, args):
    """What the import page opens with: the initiatives to choose from, the last import, the copies kept."""
    try:
        record = json.loads((Path(setup) / migrate.MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    last = {k: record.get(k) for k in ("source", "at", "counts", "unreadable")} if record.get("source") else None
    return {"initiatives": [p for p in projects if p["folder"]], "last": last, "backups": migrate.backups(setup)}


def preview(setup, projects, args):
    """The dry run: nothing is written to disk; returns a short-lived apply token."""
    source = _source(projects, args)
    take = args.get("take") or ()
    planned = migrate.plan(source, setup, projects, take=take)
    token = secrets.token_urlsafe(24)
    _save_preview(token, source, take, planned)
    return {**_brief(planned), "previewToken": token}


def do_import(setup, projects, args):
    token = str(args.get("previewToken") or "")
    with _IMPORT_PREVIEWS_LOCK:
        preview = _IMPORT_PREVIEWS.pop(token, None)
    if not preview or time.monotonic() - preview["at"] > _IMPORT_PREVIEW_TTL:
        raise ValueError("Run a dry run and use its previewToken before applying an import.")
    source = _source(projects, args) if args.get("folder") or args.get("project") else preview["source"]
    take = args.get("take") if "take" in args else preview["take"]
    planned = migrate.plan(source, setup, projects, take=take or ())
    if _plan_fingerprint(planned) != preview["fingerprint"]:
        raise ValueError("The source or import plan changed after the dry run. Run a new dry run first.")
    done = migrate.apply(planned)
    return {**_brief(planned), **done}


def undo(setup, projects, args):
    return migrate.undo(setup, str(args.get("name") or ""))


def export(setup, projects, args):
    return {"name": "routing.md", "text": migrate.export(setup)}


def _project(projects, value):
    value = str(value or "").strip()
    return (next((p for p in projects if p["id"] == value), None)
            or next((p for p in projects if value and p["name"].casefold() == value.casefold()), None))


def _route(setup, rid):
    """A routed message as the route log tells it: its routing line and the
    project it now goes to (the last reroute, else where the hub posted it,
    else the project its line names when the line was handed off before the
    hub wrote "posted" lines)."""
    lines = check.route_lines(Path(setup) / "routes.jsonl", rid)
    line = next((x for x in reversed(lines) if not x.get("event")), None)
    if line is None:
        raise ValueError(f"No routed message has the route id {rid} in the route log.")
    now_at = None
    for x in lines:
        if x.get("event") == "rerouted":
            now_at = {"id": x.get("toId") or "", "name": x.get("to") or ""}
        elif x.get("event") == "posted" and not x.get("rerouted"):
            now_at = {"id": x.get("projectId") or "", "name": x.get("project") or ""}
    if now_at is None and not line.get("ignored") and not line.get("filtered") and line.get("kind"):
        now_at = {"id": line.get("projectId") or "", "name": line.get("initiative") or ""}
    return line, lines, now_at


def _text(line):
    """The words a hand-off of this routing line shows: its text, else what the
    check showed for an image with no text (its "image" and "title" fields)."""
    text = str(line.get("text") or "").strip()
    if text:
        return text
    image, title = str(line.get("image") or ""), str(line.get("title") or "")
    if image:
        text = f"(image, no text) It shows: {image}" if image != "not opened" else "image, no text"
    return " ".join(x for x in (text, f"[{title}]" if title else "") if x)


def reroute(setup, projects, args):
    """#9 (P46): hand one routed message to another project's PO, by its route
    id. ``operation`` show only reads (the ``route`` action). reroute (the
    default) changes nothing itself: it returns the hand-off for the new PO,
    the notice for the old one, and ``afterPost``. The hub posts the hand-off
    and only when it was posted calls ``rerouted`` (AFTER_POST) to write the
    "rerouted" line and, with ``moveThread``, make the message's followed
    thread remember the new project, then tells the old PO (service_hub.run_action).
    So a hand-off that is not posted leaves the route as it was. A dropped
    message (small talk, an ignore row, an Only filter) can be rerouted too: it
    has no old PO to tell. A reroute is never a routing row."""
    rid = str(args.get("routeId") or "").strip()
    if not re.match(r"^sr-[0-9a-f]{8}$", rid):
        raise ValueError("routeId must be a route id such as sr-1a2b3c4d (hand-offs and the route log show it).")
    line, lines, now_at = _route(setup, rid)
    old = (_project(projects, now_at["id"]) or _project(projects, now_at["name"])) if now_at else None
    shown = {"routeId": rid, "who": line.get("who"), "where": line.get("where"), "url": line.get("url") or "",
             "text": line.get("text"), "routedTo": old["name"] if old else (now_at or {}).get("name") or None,
             "dropped": line.get("why") if line.get("ignored") or line.get("filtered") else None,
             "thread": line.get("thread") or None,
             "events": [{k: v for k, v in x.items() if k != "routeId"} for x in lines if x.get("event")]}
    if str(args.get("operation") or "reroute") == "show":
        return shown
    new = _project(projects, args.get("to"))
    if new is None:
        raise ValueError("Name the project to reroute to (its name or id).")
    if not new.get("po", True):
        raise ValueError(f"{new['name']} has no PO chat to hand the message to.")
    if old and old["id"] == new["id"]:
        raise ValueError(f"Route {rid} already goes to {new['name']}.")
    text = _text(line)
    if not text:
        raise ValueError(f"Route {rid} has no text in the route log to hand on; nothing changed.")
    move = args.get("moveThread") is True
    if move and not line.get("thread"):
        raise ValueError(f"Route {rid} is not in a thread, so there is no thread to move.")
    state_path = Path(setup) / "state.json"
    if move and state_path.exists() and not isinstance(check._load(state_path, None), dict):
        raise ValueError("The Router's state.json could not be read, so the thread cannot be moved; nothing changed.")
    by = str(args.get("by") or "").strip()[:120] or "a PO"
    now = time.time()
    channel, ts = line.get("channel") or "", line.get("ts") or ""
    from_name = old["name"] if old else (now_at or {}).get("name") or ""
    handoff = {"to": new["id"], "who": line.get("who") or "", "where": line.get("where") or "",
               "url": line.get("url") or "", "key": f"slack:{channel}:{ts}:reroute:{int(now)}",
               "text": text, "routeIds": [rid],
               "rerouted": {"from": from_name or "no project", "by": by},
               **({"kind": line["kind"], "personIn": line.get("kind") == "question"}
                  if line.get("kind") in ("question", "info") else {})}
    notices = []
    if old:
        link = f" ({line['url']})" if line.get("url") else ""
        notices.append({"to": old["id"], "routeIds": [rid],
                        "text": f"Drop the Slack message from {line.get('who') or 'someone'} (route {rid}){link} "
                                f"that was handed to you earlier: it was sent to you by mistake. {by} rerouted "
                                f"it to {new['name']}."})
    after = {"event": {"event": "rerouted", "routeId": rid, "at": now, "from": from_name,
                       "fromId": (old or {}).get("id") or "", "to": new["name"], "toId": new["id"], "by": by,
                       "movedThread": move},
             "thread": {"channel": channel, "root": line["thread"], "ts": ts, "project": new["name"], "at": now}
             if move else None,
             "key": f"slack:{channel}:{ts}"}
    return {**shown, "routedTo": new["name"], "from": from_name or None, "movedThread": move,
            "handoffs": [handoff], "notices": notices, "afterPost": after}


def _unqueue(state, key, rid, now):
    """A rerouted message still waiting in state.json (held for a project not
    on the hub yet, or queued to ask its writer where it goes) leaves that
    queue and counts as seen, so the next check neither hands it to the old
    project nor asks about it. True when something was taken out."""
    def same(item):
        return isinstance(item, dict) and ((key and item.get("key") == key) or item.get("routeId") == rid)
    taken = False
    for name in ("pending", "pendingAsks"):
        queue = state.get(name)
        if isinstance(queue, list) and any(same(item) for item in queue):
            state[name] = [item for item in queue if not same(item)]
            taken = True
    if taken and key:
        seen = state.get("seen")
        if isinstance(seen, dict):
            seen[key] = now
        elif isinstance(seen, list):
            seen.append(key)
        else:
            state["seen"] = {key: now}
    return taken


def rerouted(setup, projects, after):
    """After the hub posted a reroute's hand-off: the "rerouted" line in the
    route log, then (``moveThread``) the thread's new project in state.json and
    the watch list. Returns a note when either could not be saved (the
    message did reach the new PO by then)."""
    note = None
    try:
        check.log_event(Path(setup) / "routes.jsonl", after["event"])
    except OSError as e:
        note = (f"The rerouted line could not be written to the route log ({e}): the log still names the old "
                "project, so rerouting it again would hand it to the new PO a second time.")
    move = after.get("thread")
    state_path, watch_path = Path(setup) / "state.json", Path(setup) / "watchlist.json"
    state = check._load(state_path, None)
    if not isinstance(state, dict) and state_path.exists():
        return " ".join(x for x in (note, "The Router's state.json could not be read, so "
                                    + ("the thread was not moved: its later replies still go where they went."
                                       if move else "a copy of the message still waiting there may also reach "
                                                    "the old project, or its writer may be asked about it.")) if x)
    state = state if isinstance(state, dict) else {}
    changed = _unqueue(state, after.get("key"), after["event"]["routeId"], after["event"]["at"])
    if move:
        channel, root = move["channel"], move["root"]
        state.setdefault("threadRoutes", {})[f"{channel}:{root}"] = {"initiative": move["project"], "ts": move["ts"],
                                                                     "at": move["at"]}
    if changed or move:
        check._save_state(state_path, state)
    if not move:
        return note
    watch = check._load(watch_path, None)
    entry = check._thread_entry(watch, channel, root) if isinstance(watch, dict) else None
    if entry is not None:
        entry["project"], entry["projectTs"] = move["project"], move["ts"]
        check._save_state(watch_path, watch)
    return note


def route(setup, projects, args):
    """Where one routed message went (reroute's show), without the gates of a
    reroute: it reads only, so it works while the Router is off or checking."""
    return reroute(setup, projects, {**args, "operation": "show"})


ACTIONS = {"sources": sources, "preview": preview, "import": do_import, "undo": undo,
           "export": export, "reroute": reroute, "route": route}
# These write state.json: never while a check runs, and no check while they do (service_hub.run_action).
EXCLUSIVE = frozenset({"import", "undo", "reroute"})
# These hand messages to POs: only while the Service is on (service_hub.run_action posts them).
POSTS = frozenset({"reroute"})
# Called by the hub with an action's ``afterPost`` once its hand-offs were all posted.
AFTER_POST = {"reroute": rerouted}

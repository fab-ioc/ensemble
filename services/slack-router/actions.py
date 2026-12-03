"""Slack Router's migration actions, called by its PO-only Ensemble tool.

Each takes (its setup folder, the hub's initiatives as {"id", "name",
"folder"}, the page's arguments) and returns what the page shows. The old
setup named by ``folder`` or ``project`` is only ever read (migrate.py)."""

from __future__ import annotations

import importlib.util
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location("slack_router_migrate", Path(__file__).with_name("migrate.py"))
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)

_IMPORT_PREVIEWS = {}
_IMPORT_PREVIEWS_LOCK = threading.Lock()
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


ACTIONS = {"sources": sources, "preview": preview, "import": do_import, "undo": undo,
           "export": export}
# These write state.json: never while a check runs, and no check while they do (service_hub.run_action).
EXCLUSIVE = frozenset({"import", "undo"})

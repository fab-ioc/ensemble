"""Slack Router's own actions, asked for from its page (service_hub.run_action).

Each takes (its setup folder, the hub's initiatives as {"id", "name",
"folder"}, the page's arguments) and returns what the page shows. The old
setup named by ``folder`` or ``project`` is only ever read (migrate.py)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location("slack_router_migrate", Path(__file__).with_name("migrate.py"))
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)


def _source(projects, args):
    folder = str(args.get("folder") or "").strip()
    if not folder and args.get("project"):
        folder = next((p.get("folders") or p["folder"] for p in projects if p["id"] == args["project"]), "")
    if not folder:
        raise ValueError("Choose the old initiative, or give the folder its files are in.")
    return folder


def _brief(planned):
    """A plan as the page shows it: everything but the text it would write."""
    return {k: v for k, v in planned.items() if k not in ("text", "manifest", "watch", "cursors")}


def sources(setup, projects, args):
    """What the import page opens with: the initiatives to choose from, the last import, the copies kept."""
    try:
        record = json.loads((Path(setup) / migrate.MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    last = {k: record.get(k) for k in ("source", "at", "counts", "unreadable")} if record.get("source") else None
    return {"initiatives": [p for p in projects if p["folder"]], "last": last, "backups": migrate.backups(setup)}


def preview(setup, projects, args):
    """The dry run: nothing is written anywhere."""
    return _brief(migrate.plan(_source(projects, args), setup, projects, take=args.get("take") or ()))


def do_import(setup, projects, args):
    planned = migrate.plan(_source(projects, args), setup, projects, take=args.get("take") or ())
    done = migrate.apply(planned)
    return {**_brief(planned), **done}


def undo(setup, projects, args):
    return migrate.undo(setup, str(args.get("name") or ""))


def export(setup, projects, args):
    return {"name": "routing.md", "text": migrate.export(setup)}


def compare(setup, projects, args):
    return migrate.compare(setup, since=float(args.get("since") or 0))


ACTIONS = {"sources": sources, "preview": preview, "import": do_import, "undo": undo,
           "export": export, "compare": compare}

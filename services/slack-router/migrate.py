"""Slack Router: bring an old router's setup over, and compare the two routers.

The old setup is read where it lives and is never written: every function
here opens its files for reading only. What Slack Router changes is its own
setup folder, after a dated copy of what was there.

- :func:`plan` is the dry run: what it read, from which file, what would come
  over, and what it could not read and why.
- :func:`apply` writes a plan; :func:`undo` puts the copy made before it back.
- :func:`export` is the routing map as the same Markdown table.
- :func:`compare` sets the old router's routes beside Slack Router's.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import time
from pathlib import Path

_spec = importlib.util.spec_from_file_location("slack_router_check_for_migrate", Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

MANIFEST = "import.json"
BACKUPS = "backups"
SEPARATOR = re.compile(r":?-+:?")
# A source column, by its normalised name, and the routing.md column it becomes.
COLUMNS = {
    "match": "Match", "keyword": "Match", "keywords": "Match", "pattern": "Match", "text": "Match",
    "topic": "Topic", "topics": "Topic", "subject": "Topic",
    "ticket": "Ticket", "tickets": "Ticket", "issue": "Ticket",
    "pull_request": "Pull request", "pull_requests": "Pull request", "pr": "Pull request",
    "thread": "Thread", "threads": "Thread",
    "channel": "Channel", "channels": "Channel",
}
MAX_FILES, MAX_BYTES, MAX_DEPTH = 300, 2_000_000, 4


def _name(cell):
    return re.sub(r"[^a-z0-9]+", "_", cell.lower()).strip("_")


def _is_row(line):
    return bool(re.search(r"(?<!\\)\|", line)) and bool(line.strip().strip("|").strip() or line.count("|") > 1)


def _is_separator(cells):
    return bool(cells) and all(SEPARATOR.fullmatch(c.replace(" ", "")) for c in cells)


def _squash(text):
    return re.sub(r"\s+", " ", str(text)).strip().casefold()


def _channel_key(value):
    return str(value or "").strip().lstrip("#").casefold()


def _row_line(line):
    line = line.strip()
    return line if line.startswith("|") else "| " + line.rstrip("|").strip() + " |"


def _header_for(cells):
    """(routing.md header line, index of the initiative column, why not) for a source header row."""
    names = [_name(c) for c in cells]
    at = next((i for i, n in enumerate(names) if n == "initiative"), None)
    if at is None:
        at = next((i for i, n in enumerate(names) if "initiative" in n), None)
    if at is None:
        return None, None, "no initiative column", []
    out = [c or "Column" for c in cells]
    out[at] = "Initiative"
    def route_column(name):
        parts = set(name.split("_"))
        if parts & {"channel", "channels"}:
            return "Channel"
        if parts & {"ticket", "tickets", "issue"}:
            return "Ticket"
        if parts & {"pull", "pr"}:
            return "Pull request"
        if parts & {"thread", "threads"}:
            return "Thread"
        if parts & {"topic", "topics", "subject", "keyword", "keywords", "pattern", "patterns", "match", "text"}:
            return "Topic"
        return ""

    known = [i for i, n in enumerate(names) if i != at and route_column(n)]
    for i in known:
        out[i] = route_column(names[i])
    if not known:
        others = [i for i in range(len(cells)) if i != at]
        if len(others) != 1:
            return None, at, "no column the router can match on (topic, ticket, pull request, thread, channel)", []
        out[others[0]] = "Topic"
        match_columns = [{"source": cells[others[0]], "as": "Topic", "inferred": True}]
    else:
        match_columns = [{"source": cells[i], "as": out[i], "inferred": False} for i in known]
    return "| " + " | ".join(out) + " |", at, "", match_columns


def _files(folder: Path, suffixes):
    out = []
    base = len(folder.parts)
    for root, dirs, names in os.walk(folder):
        depth = len(Path(root).parts) - base
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__", "venv"))
        if depth >= MAX_DEPTH:
            dirs[:] = []
        for name in sorted(names):
            if name.lower().endswith(suffixes) and len(out) < MAX_FILES:
                out.append(Path(root) / name)
    return out


def _read(path: Path):
    """A file's text, read only; (None, why) when it cannot be read."""
    try:
        if path.stat().st_size > MAX_BYTES:
            return None, "larger than 2 MB, not read"
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(), ""
    except OSError as error:
        return None, f"cannot be opened ({error.strerror or error})"


def read_rows(text, file=""):
    """Every routing row of every Markdown table in ``text`` that has an
    initiative column, in order. Returns (rows, tables read, notes). A row is
    {"file", "line", "raw", "header", "initiative", "key", "ok", "reason"};
    a row the router could not use is still returned, with its reason."""
    rows, notes, tables = [], [], 0
    header = at = None
    skipped_reason = ""
    width = 0
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if not _is_row(line):
            header = None
            continue
        cells = check._split_row(line)
        if _is_separator(cells):
            continue
        following = check._split_row(lines[number]) if number < len(lines) and _is_row(lines[number]) else []
        if _is_separator(following):
            header, at, why, match_columns = _header_for(cells)
            width = len(cells)
            if header is None:
                notes.append({"file": file, "line": number, "reason": f"a table was skipped: {why}"})
                skipped_reason = why
                header = ""
            else:
                skipped_reason = ""
                tables += 1
                description = ", ".join(
                    f"{item['source']} as {item['as']}" + (" (inferred)" if item["inferred"] else "")
                    for item in match_columns
                )
                notes.append({"file": file, "line": number, "kind": "match-columns",
                              "columns": match_columns, "reason": f"using match column(s): {description}"})
            continue
        if header is None:
            notes.append({"file": file, "line": number, "reason": "a table row with no header row above it", "raw": line.strip()})
            continue
        if header == "":
            if skipped_reason != "no initiative column":
                row_cells = check._split_row(line)
                initiative = row_cells[at] if at is not None and at < len(row_cells) else ""
                rows.append({"file": file, "line": number, "raw": _row_line(line), "header": "",
                             "initiative": initiative, "key": "", "ok": False,
                             "reason": skipped_reason or "table could not be read"})
            continue
        raw = _row_line(line)
        row = {"file": file, "line": number, "raw": raw, "header": header, "initiative": "", "key": "", "ok": False, "reason": ""}
        logs = _Log()
        parsed = check._table_lines([header, "| " + " | ".join(["---"] * width) + " |", raw], logs)
        if len(cells) == width:
            row["initiative"] = cells[at]
        else:
            # More or fewer cells than the header: which one is the initiative is a guess,
            # and a guessed route is worse than a row shown for the person to fix.
            parsed = []
        if parsed:
            row["ok"] = True
            row["initiative"] = parsed[0][1]
            row["key"] = " | ".join(sorted(set(parsed[0][0])))
        elif len(cells) != width:
            row["reason"] = f"expected {width} cells, found {len(cells)}"
        elif not cells[at].strip():
            row["reason"] = "the initiative cell is empty"
        else:
            row["reason"] = "no text to match on"
        rows.append(row)
    return rows, tables, notes


class _Log:
    def __init__(self):
        self.lines = []

    def log(self, text):
        self.lines.append(str(text))


def _number_keys(rows):
    """Two rows that match on the same text are two rows: the second is key#2."""
    seen = {}
    for row in rows:
        if row["ok"]:
            seen[row["key"]] = seen.get(row["key"], 0) + 1
            if seen[row["key"]] > 1:
                row["key"] += f"#{seen[row['key']]}"
    return rows


def _watch_of(data):
    """A watch list from JSON of an unknown shape: {"channels", "threads", "on_call"} or None."""
    if not isinstance(data, dict):
        return None
    channels = data.get("channels")
    threads = data.get("threads")
    calls = data.get("on_call") or data.get("oncall") or data.get("onCall") or []
    if not isinstance(channels, list) and not isinstance(threads, list):
        return None
    out = {"channels": [], "threads": [], "on_call": []}
    for item in channels if isinstance(channels, list) else []:
        if isinstance(item, str) and item:
            out["channels"].append({"id": item})
        elif isinstance(item, dict) and (item.get("id") or item.get("channelId") or item.get("channel_id")):
            entry = dict(item)
            entry["id"] = str(item.get("id") or item.get("channelId") or item.get("channel_id"))
            out["channels"].append(entry)
    for item in threads if isinstance(threads, list) else []:
        if not isinstance(item, dict):
            continue
        cid = item.get("channelId") or item.get("channel_id") or item.get("channel")
        ts = item.get("ts") or item.get("thread_ts") or item.get("threadTs")
        if cid and ts:
            entry = dict(item)
            entry["channelId"], entry["ts"] = str(cid), str(ts)
            out["threads"].append(entry)
    for item in calls if isinstance(calls, list) else []:
        if isinstance(item, dict) and item.get("mention") and item.get("initiative"):
            out["on_call"].append(dict(item))
    return out


def scan(folder):
    """Read an old setup's folder, in place and read-only. Returns {"source",
    "files": [{"file", "tables", "rows", "note"}], "rows", "notes", "watch",
    "watchFile", "stateFile", "cursors", "problems"}."""
    if isinstance(folder, (list, tuple)):
        roots = [Path(item).expanduser() for item in folder if str(item or "").strip()]
        results = [scan(root) for root in roots]
        out = {"source": [str(root) for root in roots], "files": [], "rows": [], "notes": [],
               "watch": None, "watchFile": "", "stateFile": "", "cursors": {},
               "threadRoutes": {}, "problems": []}
        for root, part in zip(roots, results):
            out["files"].extend({**entry, "file": f"{root}:{entry['file']}"} for entry in part["files"])
            out["rows"].extend({**row, "file": f"{root}:{row['file']}"} for row in part["rows"])
            out["notes"].extend({**note, "file": f"{root}:{note.get('file', '')}"} for note in part["notes"])
            if out["watch"] is None and part["watch"] is not None:
                out["watch"], out["watchFile"] = part["watch"], f"{root}:{part['watchFile']}"
            if not out["stateFile"] and part["stateFile"]:
                out["stateFile"] = f"{root}:{part['stateFile']}"
                out["cursors"].update(part["cursors"])
                out["threadRoutes"].update(part["threadRoutes"])
            elif not out["stateFile"]:
                out["cursors"].update(part["cursors"])
                out["threadRoutes"].update(part["threadRoutes"])
        if not out["rows"] and not out["notes"]:
            out["problems"].append("no Markdown table with an initiative column was found in the selected folders")
        if out["watch"] is None:
            out["problems"].append("no watch list was found in the selected folders")
        return out
    folder = Path(folder).expanduser()
    out = {"source": str(folder), "files": [], "rows": [], "notes": [], "watch": None, "watchFile": "",
           "stateFile": "", "cursors": {}, "threadRoutes": {}, "problems": []}
    if not folder.is_dir():
        out["problems"].append(f"{folder} is not a folder on this hub")
        return out
    for path in _files(folder, (".md", ".markdown")):
        name = str(path.relative_to(folder))
        text, why = _read(path)
        if text is None:
            out["files"].append({"file": name, "tables": 0, "rows": 0, "note": why})
            continue
        rows, tables, notes = read_rows(text, name)
        if tables or notes:
            out["files"].append({"file": name, "tables": tables, "rows": len(rows), "note": ""})
        out["rows"].extend(rows)
        out["notes"].extend(notes)
    _number_keys(out["rows"])
    for path in _files(folder, (".json",)):
        name = str(path.relative_to(folder))
        text, why = _read(path)
        if text is None:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            if re.search(r"watch|state", path.name, re.I):
                out["files"].append({"file": name, "tables": 0, "rows": 0, "note": "is not valid JSON, not read"})
            continue
        watch = _watch_of(data)
        if watch and out["watch"] is None:
            out["watch"], out["watchFile"] = watch, name
            out["files"].append({"file": name, "tables": 0, "rows": 0,
                                 "note": f"{len(watch['channels'])} channels, {len(watch['threads'])} threads, "
                                         f"{len(watch['on_call'])} on-call mentions"})
            continue
        cursors = _cursors_of(data)
        thread_routes = _thread_routes_of(data)
        if (cursors or thread_routes) and not out["stateFile"]:
            out["cursors"], out["threadRoutes"], out["stateFile"] = cursors, thread_routes, name
            details = []
            if cursors:
                details.append(f"read up to a time for {len(cursors)} channels")
            if thread_routes:
                details.append(f"{len(thread_routes)} routed threads with projects")
            out["files"].append({"file": name, "tables": 0, "rows": 0, "note": "; ".join(details)})
    if not out["rows"] and not out["notes"]:
        out["problems"].append("no Markdown table with an initiative column was found in this folder")
    if out["watch"] is None:
        out["problems"].append("no watch list was found (a JSON file with a channels or threads list)")
    return out


def _cursors_of(data, depth=0):
    """{channel id: newest message time read} wherever a state file keeps one."""
    found = {}
    if isinstance(data, dict) and depth < 3:
        for key, value in data.items():
            if re.fullmatch(r"[CGD][A-Z0-9]{6,}", str(key)) and re.fullmatch(r"\d{9,11}(\.\d+)?", str(value)):
                found[str(key)] = str(value)
            elif isinstance(value, dict):
                found.update(_cursors_of(value, depth + 1))
    return found


ROUTE_KEPT = 14 * 86400      # check.py forgets a routed thread whose "at" is older than this


def _route_at(value, now):
    """When an imported thread counts as routed, in the form check.py keeps:
    its own time when that is a number (or a date as text) of the last 14
    days, otherwise the import time, so the old state carries over for 14
    more days instead of being forgotten by the first check."""
    now = float(now)
    at = 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        at = float(value)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            at = float(text)
        except ValueError:
            try:
                from datetime import datetime
                at = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text).timestamp()
            except (ValueError, OverflowError, OSError):
                at = 0.0
    if at != at or not (now - ROUTE_KEPT <= at <= now):
        return now
    return at


def _thread_routes_of(data):
    """Routed thread roots and their old projects from a router state file."""
    if not isinstance(data, dict) or not isinstance(data.get("threadRoutes"), dict):
        return {}
    found = {}
    for key, value in data["threadRoutes"].items():
        match = re.fullmatch(r"([CGD][A-Z0-9]{6,}):(\d{9,11}(?:\.\d+)?)", str(key))
        if not match:
            continue
        if isinstance(value, str):
            value = {"initiative": value}
        if not isinstance(value, dict):
            continue
        project = value.get("initiative") or value.get("project")
        if not isinstance(project, str) or not project.strip():
            continue
        route = dict(value)
        route["initiative"] = project.strip()
        route["ts"] = str(route.get("ts") or match.group(2))
        found[str(key)] = route
    return found


# ---------- Slack Router's own map ----------

def _own(setup: Path):
    """(the original lines, parsed routing rows) of Slack Router's routing.md."""
    path = setup / "routing.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = text.splitlines()
    rows, _, _ = read_rows(text)
    return lines, _number_keys(rows)


def _preserved_plan_text(original, own, merged, imported_keys):
    """Keep the document intact; place additions around rows from earlier imports."""
    lines = original.splitlines()
    own_by_key = {row["key"]: row for row in own if row.get("ok")}
    replacements, insert_before, insert_after, unanchored = {}, {}, {}, []
    for index, row in enumerate(merged):
        own_row = own_by_key.get(row["key"])
        if own_row is not None and row["raw"] != own_row["raw"]:
            replacements[own_row["line"] - 1] = row["raw"]
        if own_row is not None:
            continue
        preceding = next((merged[i]["key"] for i in range(index - 1, -1, -1)
                          if merged[i]["key"] in imported_keys and merged[i]["key"] in own_by_key), None)
        following = next((merged[i]["key"] for i in range(index + 1, len(merged))
                          if merged[i]["key"] in imported_keys and merged[i]["key"] in own_by_key), None)
        if preceding:
            insert_after.setdefault(preceding, []).append(row)
        elif following:
            insert_before.setdefault(following, []).append(row)
        else:
            unanchored.append(row)
    for index, value in replacements.items():
        if 0 <= index < len(lines):
            lines[index] = value

    def new_table(rows):
        return _text([], rows).rstrip("\n").splitlines()

    def separator(header):
        width = len(check._split_row(header))
        return "| " + " | ".join(["---"] * width) + " |"

    def render_rows(rows, boundary_header):
        rendered, i = [], 0
        while i < len(rows):
            header = rows[i]["header"]
            end = i + 1
            while end < len(rows) and rows[end]["header"] == header:
                end += 1
            group = rows[i:end]
            if header == boundary_header:
                rendered.extend(row["raw"] for row in group)
            else:
                if not rendered or rendered[-1] != "":
                    rendered.append("")
                rendered.extend(new_table(group))
                rendered.extend(["", boundary_header, separator(boundary_header)])
            i = end
        return rendered

    own_by_line = {row["line"]: row for row in own}
    before_lines = {own_by_key[key]["line"]: rows for key, rows in insert_before.items()}
    after_lines = {own_by_key[key]["line"]: rows for key, rows in insert_after.items()}
    expected, placed = [], []

    def add_rows(rows, boundary_header):
        rendered = render_rows(rows, boundary_header)
        placed.extend(rendered)
        for row in rows:
            expected.extend(check._table_lines([row["header"], separator(row["header"]), row["raw"]]))

    for number, line in enumerate(lines, 1):
        original_row = own_by_line.get(number)
        boundary_header = original_row["header"] if original_row and original_row.get("header") else ""
        if number in before_lines and boundary_header:
            add_rows(before_lines[number], boundary_header)
        placed.append(line)
        if original_row and original_row.get("header"):
            raw = replacements.get(number - 1, original_row["raw"])
            expected.extend(check._table_lines([original_row["header"], separator(original_row["header"]), raw]))
        if number in after_lines and boundary_header:
            add_rows(after_lines[number], boundary_header)
    if unanchored:
        if placed and placed[-1].strip():
            placed.append("")
        placed.extend(new_table(unanchored))
        for row in unanchored:
            expected.extend(check._table_lines([row["header"], separator(row["header"]), row["raw"]]))
    text = "\n".join(placed).rstrip("\n")
    if not text:
        text = _text([], [])
    return text + "\n", expected


def _manifest(setup: Path):
    try:
        data = json.loads((setup / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) and isinstance(data.get("rows"), dict) else {"rows": {}}


def _text(preamble, rows):
    out = list(preamble)
    header = None
    for row in rows:
        if row["header"] != header:
            if out and out[-1].strip():
                out.append("")
            header = row["header"]
            out.append(header)
            out.append("| " + " | ".join(["---"] * len(check._split_row(header))) + " |")
        out.append(row["raw"])
    if header is None:
        out += ["| Match | Initiative |", "| --- | --- |"]
    return "\n".join(out).rstrip("\n") + "\n"


def plan(folder, setup, projects=(), take=()):
    """The dry run: what importing ``folder`` into the setup folder ``setup``
    would do. Nothing is written. ``take`` names the clashes (by key) where the
    old row is to replace Slack Router's. Returns the scan plus {"counts",
    "rows" (each with its "status"), "unreadable", "clashes", "text"}.

    A row's status: new (comes over), same (already here), changed here or
    removed here (made in Slack Router since: left alone), clash (the person
    chooses), unreadable."""
    setup = Path(setup)
    found = scan(folder)
    own_lines, own = _own(setup)
    original = "\n".join(own_lines)
    known = _manifest(setup)["rows"]
    names, aliases = set(), {}
    for project in projects or ():
        name = str(project.get("name") or "")
        for alias in (name, project.get("id", "")):
            folded = _squash(alias)
            if folded:
                names.add(folded)
                aliases[folded] = name
    merged = [dict(r) for r in own if r["ok"]]
    kept_bad = [r for r in own if not r["ok"]]
    index = lambda key: next((i for i, r in enumerate(merged) if r["key"] == key), None)
    anchor, clashes, manifest = -1, [], dict(known)
    take = set(take or ())
    for row in found["rows"]:
        if not row["ok"]:
            row["status"] = "unreadable"
            continue
        row["project"] = _squash(row["initiative"]) in names
        here = index(row["key"])
        before = known.get(row["key"])
        mine = merged[here] if here is not None else None
        same_here = mine is not None and _squash(mine["raw"]) == _squash(row["raw"])
        if here is not None and row["key"] in known:
            anchor = here
        if before is None and mine is None:
            anchor += 1
            merged.insert(anchor, {**row})
            manifest[row["key"]] = {"raw": row["raw"], "file": row["file"], "line": row["line"]}
            row["status"] = "new"
        elif same_here:
            manifest[row["key"]] = {"raw": row["raw"], "file": row["file"], "line": row["line"]}
            row["status"] = "same"
        elif mine is None:
            row["status"] = "removed here"
        else:
            changed_here = before is None or _squash(mine["raw"]) != _squash(before["raw"])
            changed_there = before is None or _squash(row["raw"]) != _squash(before["raw"])
            if not changed_there:
                row["status"] = "changed here"
                continue
            why = ("changed in both routers" if changed_here and before is not None else
                   "made in Slack Router with another initiative" if before is None else
                   "the old router changed this row")
            clash = {"key": row["key"], "old": row["raw"], "here": mine["raw"], "why": why,
                     "file": row["file"], "line": row["line"], "taken": row["key"] in take}
            clashes.append(clash)
            row["status"] = "clash"
            if clash["taken"]:
                merged[here] = {**row}
                manifest[row["key"]] = {"raw": row["raw"], "file": row["file"], "line": row["line"]}
    rows = found["rows"]
    planned_text, expected_routes = _preserved_plan_text(original, own, merged, set(known))
    unsafe = check._table_lines(planned_text.splitlines()) != expected_routes
    count = lambda status: sum(1 for r in rows if r.get("status") == status)
    found.update({
        "setup": str(setup),
        "counts": {
            "read": len(rows), "new": count("new"), "same": count("same"),
            "unreadable": count("unreadable"), "clashes": len(clashes),
            "changedHere": count("changed here"), "removedHere": count("removed here"),
            "noProject": sum(1 for r in rows if r["ok"] and not r.get("project")),
            "afterImport": len(merged) + len(kept_bad),
            "threadRoutes": len(found.get("threadRoutes") or {}),
        },
        "unreadable": [r for r in rows if r.get("status") == "unreadable"],
        "clashes": clashes,
        "text": planned_text,
        "unsafe": unsafe,
        "unsafeReason": "The resulting routing map would not preserve the planned route order; no import can be applied." if unsafe else "",
        "manifest": {"source": found["source"], "rows": manifest, "aliases": aliases},
    })
    return found


def _write(path: Path, text):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def _backup(setup: Path, now):
    """Keep a dated copy of Slack Router's own files; returns the copy's folder name."""
    stamp = time.strftime("%Y-%m-%d-%H%M%S", time.localtime(now))
    folder = setup / BACKUPS / stamp
    n = 1
    while folder.exists():
        n += 1
        folder = setup / BACKUPS / f"{stamp}-{n}"
    folder.mkdir(parents=True)
    for name in ("routing.md", "watchlist.json", "state.json", MANIFEST):
        source = setup / name
        if source.exists():
            (folder / name).write_bytes(source.read_bytes())
        else:
            (folder / (name + ".absent")).write_text("", encoding="utf-8")
    return folder.name


def apply(planned, now=None):
    """Write a plan from :func:`plan`. A dated copy of Slack Router's routing
    map, watch list and import record is kept first. The old setup is not
    touched. Returns {"backup", "counts", "watchAdded"}."""
    if planned.get("unsafe"):
        raise ValueError(planned.get("unsafeReason") or "The import would change the planned routing map.")
    if planned.get("problems") and not planned.get("rows"):
        raise ValueError("; ".join(planned["problems"]))
    setup = Path(planned["setup"])
    setup.mkdir(parents=True, exist_ok=True)
    now = time.time() if now is None else now
    backup = _backup(setup, now)
    _write(setup / "routing.md", planned["text"])
    added = {"channels": 0, "threads": 0, "on_call": 0}
    cursors = 0
    if planned.get("watch"):
        path = setup / "watchlist.json"
        try:
            watch = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            watch = {}
        if not isinstance(watch, dict):
            watch = {}
        ident = {"channels": lambda e: str(e.get("id")),
                 "threads": lambda e: (str(e.get("channelId")), str(e.get("ts"))),
                 "on_call": lambda e: _squash(e.get("mention"))}
        for key, items in planned["watch"].items():
            mine = watch[key] if isinstance(watch.get(key), list) else []
            have = {ident[key](e) for e in mine if isinstance(e, dict)}
            for item in items:
                if ident[key](item) not in have:
                    mine.append(item)
                    have.add(ident[key](item))
                    added[key] += 1
            watch[key] = mine
        _write(path, json.dumps(watch, ensure_ascii=False, indent=2) + "\n")
    thread_routes_added = 0
    if planned.get("cursors") or planned.get("threadRoutes"):
        # Where the old router had read up to, for a channel Slack Router has not read yet.
        path = setup / "state.json"
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        if planned.get("cursors"):
            last = state["lastTs"] if isinstance(state.get("lastTs"), dict) else {}
            for cid, ts in planned["cursors"].items():
                if cid not in last:
                    last[cid] = ts
                    cursors += 1
            state["lastTs"] = last
        if planned.get("threadRoutes"):
            routes = state["threadRoutes"] if isinstance(state.get("threadRoutes"), dict) else {}
            aliases = planned.get("manifest", {}).get("aliases", {})
            for key, old_route in planned["threadRoutes"].items():
                if key in routes:
                    continue
                route = dict(old_route)
                project = str(route.get("initiative") or "")
                route["initiative"] = aliases.get(_squash(project), project)
                route["at"] = _route_at(route.get("at"), now)
                routes[key] = route
                thread_routes_added += 1
            state["threadRoutes"] = routes
        _write(path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    record = dict(planned["manifest"])
    record["at"] = now
    record["counts"] = planned["counts"]
    record["unreadable"] = [{"file": r["file"], "line": r["line"], "raw": r["raw"], "reason": r["reason"]}
                            for r in planned["unreadable"]]
    _write(setup / MANIFEST, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return {"backup": backup, "counts": planned["counts"], "watchAdded": added, "cursors": cursors,
            "threadRoutes": thread_routes_added}


def backups(setup):
    folder = Path(setup) / BACKUPS
    return sorted((p.name for p in folder.iterdir() if p.is_dir()), reverse=True) if folder.is_dir() else []


def undo(setup, name="", now=None):
    """Put back the copy made before the last import (or the one named). What
    is there now is copied first, so an undo can itself be undone."""
    setup = Path(setup)
    names = backups(setup)
    name = name or (names[0] if names else "")
    if name not in names:
        raise ValueError("there is no copy to put back")
    kept = _backup(setup, time.time() if now is None else now)
    source = setup / BACKUPS / name
    for item in ("routing.md", "watchlist.json", "state.json", MANIFEST):
        if (source / item).exists():
            _write(setup / item, (source / item).read_text(encoding="utf-8"))
        elif (source / (item + ".absent")).exists() and (setup / item).exists():
            (setup / item).unlink()
    return {"restored": name, "kept": kept}


def export(setup):
    """Slack Router's routing map as its Markdown table."""
    _, rows = _own(Path(setup))
    return _text([], rows)


# ---------- the two routers side by side ----------

_TS = re.compile(r"\b(\d{9,11}\.\d{6})\b")
_TS_KEYS = ("ts", "message_ts", "messageTs", "slack_ts", "msg_ts")
_ROUTE_KEYS = ("initiative", "route", "routed_to", "routedTo", "project", "to", "target")


def old_routes(folder, initiatives=()):
    """What the old router routed, from whatever log it keeps: ({(channel, time):
    initiative, time: initiative}, [files read]). A line counts when it holds a Slack message
    time and names an initiative (a JSON field, or one of ``initiatives``)."""
    if isinstance(folder, (list, tuple)):
        combined, used = {}, []
        for root in folder:
            routes, files = old_routes(root, initiatives)
            combined.update(routes)
            used.extend(f"{root}:{name}" for name in files)
        return combined, used
    folder = Path(folder).expanduser()
    names = sorted({str(n) for n in initiatives if n}, key=len, reverse=True)
    routes, used = {}, []
    channel_counts, unique_channel_route = {}, {}
    if not folder.is_dir():
        return routes, used
    for path in _files(folder, (".jsonl", ".log", ".ndjson", ".txt")):
        text, _ = _read(path)
        before = len(routes)
        for line in (text or "").splitlines():
            ts = route = channel = ""
            try:
                data = json.loads(line)
            except ValueError:
                data = None
            if isinstance(data, dict):
                ts = next((str(data[k]) for k in _TS_KEYS if data.get(k)), "")
                route = next((str(data[k]) for k in _ROUTE_KEYS if isinstance(data.get(k), str) and data[k]), "")
                channel = next((str(data[k]) for k in ("channel", "channel_id", "channelId") if data.get(k)), "")
            if not ts:
                found = _TS.search(line)
                ts = found.group(1) if found else ""
            if not route:
                low = line.casefold()
                route = next((n for n in names if n.casefold() in low), "")
            if ts and _TS.fullmatch(ts) and route:
                if channel:
                    routes[(channel, ts)] = route
                    routes[(_channel_key(channel), ts)] = route
                    channel_counts.setdefault(ts, set()).add(_channel_key(channel))
                    unique_channel_route[ts] = route
                else:
                    routes[ts] = route
        if len(routes) > before:
            used.append(str(path.relative_to(folder)))
    for ts, channels in channel_counts.items():
        if len(channels) == 1:
            routes[ts] = unique_channel_route[ts]
        else:
            routes.pop(ts, None)
    return routes, used


def compare(setup, since=0.0, limit=200):
    """Old route beside Slack Router's for each message Slack Router routed
    since ``since``. With a log from the old router, its own decision is used;
    without one, the old *map* as it is now decides what it would have routed.
    Returns {"basis": "log" | "map" | "none", "files", "counts", "rows", "note"}."""
    setup = Path(setup)
    record = _manifest(setup)
    source = record.get("source") or ""
    out = {"basis": "none", "files": [], "rows": [], "note": "",
           "counts": {"messages": 0, "same": 0, "differ": 0, "notCompared": 0}}
    if not source:
        out["note"] = "Nothing has been imported yet, so there is no old router to compare with."
        return out
    found = scan(source)
    old_watch = found.get("watch") or {}
    old_rows = []
    for row in found["rows"]:
        if row["ok"]:
            old_rows.extend(check._table_lines([row["header"], "| --- |", row["raw"]]))
    logged, files = old_routes(source, [r["initiative"] for r in found["rows"] if r["ok"]])
    out["files"] = files
    out["basis"] = "log" if logged else ("map" if old_rows else "none")
    out["note"] = (
        "The old router's own log was read: " + ", ".join(files) + "." if logged else
        "The old router keeps no routing log that could be read; each message is compared with what its map, as it is now, would route."
        if old_rows else "The old setup could not be read, so nothing can be compared: " + "; ".join(found["problems"]))
    try:
        lines = (setup / "routes.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    seen_messages = set()
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or float(entry.get("at") or 0) < since:
            continue
        ts = str(entry.get("ts") or "")
        channel = str(entry.get("channel") or "")
        identity = (channel, ts)
        if not ts or identity in seen_messages:
            continue
        seen_messages.add(identity)
        new = str(entry.get("initiative") or "")
        if logged:
            where = str(entry.get("where") or "")
            old = (logged.get((channel, ts)) or logged.get((_channel_key(channel), ts))
                   or logged.get((_channel_key(where), ts)) or logged.get(ts))
        else:
            # The text routing read (lines before readable text have it in "text").
            text = str(entry.get("routedText") or entry.get("text") or "")
            old = check._route(text, str(entry.get("where") or ""), old_rows) or ""
            if not old:
                for mention in old_watch.get("on_call", []) if isinstance(old_watch, dict) else []:
                    if isinstance(mention, dict) and mention.get("mention") and str(mention["mention"]).casefold() in text.casefold():
                        old = str(mention.get("initiative") or "")
                        if old:
                            break
        aliases = record.get("aliases") if isinstance(record.get("aliases"), dict) else {}
        old = aliases.get(_squash(old), old)
        if logged and old is None:
            result = "not compared"
            out["counts"]["notCompared"] += 1
        elif _squash(old) == _squash(new):
            result = "same"
            out["counts"]["same"] += 1
        else:
            result = "different"
            out["counts"]["differ"] += 1
        out["counts"]["messages"] += 1
        out["rows"].append({"ts": ts, "channel": channel, "who": entry.get("who") or "", "where": entry.get("where") or "",
                            "text": entry.get("text") or "", "old": old or "", "new": new, "result": result})
    _log_comparisons(setup, out["rows"], out["basis"], source)
    out["rows"].sort(key=lambda r: (r["result"] != "different", -check._timestamp(r["ts"])))
    out["rows"] = out["rows"][:limit]
    return out


def _log_comparisons(setup, rows, basis, source):
    """Keep one durable old/new comparison record per channel and message time."""
    folder = Path(setup) / "_hub"
    path = folder / "comparison.jsonl"
    records = []
    positions = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                previous = json.loads(line)
            except ValueError:
                continue
            if isinstance(previous, dict) and previous.get("ts"):
                key = (str(previous.get("channel") or ""), str(previous["ts"]))
                if key not in positions:
                    positions[key] = len(records)
                    records.append(previous)
    except OSError:
        pass
    changed = False
    for row in rows:
        if not row.get("ts"):
            continue
        key = (str(row.get("channel") or ""), str(row["ts"]))
        previous = records[positions[key]] if key in positions else None
        if previous and previous.get("result") != "not compared":
            continue
        if previous is None and key in positions:
            continue
        record = {**row, "basis": basis, "source": source, "comparedAt": time.time()}
        if previous is None:
            positions[key] = len(records)
            records.append(record)
        else:
            records[positions[key]] = record
        changed = True
    over_cap = len(records) > 5000
    if not changed and not over_cap:
        return
    records = records[-5000:]
    folder.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8")
    os.replace(temp, path)


def daily_line(setup, now):
    """One line a day for Slack Router's chat while both routers run; "" otherwise."""
    result = compare(setup, since=now - 86400)
    counts = result["counts"]
    if result["basis"] == "none" or not counts["messages"]:
        return ""
    return (f"Old router and Slack Router, last 24 hours: {counts['messages']} messages, {counts['same']} routed the same, "
            f"{counts['differ']} differently" + (f", {counts['notCompared']} not in the old router's log" if counts["notCompared"] else "") + ".")

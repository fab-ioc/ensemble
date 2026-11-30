"""How many file links in the chats open (#450).

    python3 tools/link_corpus.py --days 30
    python3 tools/link_corpus.py --days 30 --json out.json

Reads the hub's stored messages (~/.ensemble/rooms/messages/*.jsonl) of the
last ``--days`` days, takes each file link the page draws in them
(link_check.page_links) and gives it the hub's verdict in its own room's
folders (dashboard.link_review): ok (opens as written), fixed (the page now
opens it at the path where the file is), broken (no file to open) or
unchecked (the search for it was cut short). Counts per sender kind (agent,
person) and link kind (hard: drawn as a link whatever is there; soft: a
bare relative name, drawn only when its file is found). Writes nothing but ``--json`` when it is given.

It also asserts the regression this task fixed never comes back: a link
whose written path is a file or folder on disk opens that very file
(wrong_file). It exits 1 and lists them when one does not.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402


def wrong_file(links: list[dict]) -> list[dict]:
    """The links whose written path is a file or folder on disk (absolute, or ~/) but
    that the page does not open as that file: not ok or fixed, or opening
    another file. A path outside the folders the hub shows is left out
    (that one is refused on purpose), and so is a soft link not found (the
    page draws it as plain text, not as a link)."""
    out = []
    for lk in links:
        p = os.path.expanduser(lk.get("path") or "")
        if not os.path.isabs(p) or not (os.path.isfile(p) or os.path.isdir(p)):
            continue          # not there, or a socket or device: nothing the file view opens
        if lk.get("status") == "broken" and "outside the folders" in (lk.get("why") or ""):
            continue
        if not lk.get("hard") and lk.get("status") not in ("ok", "fixed"):
            continue          # a soft link that is not found is not drawn: plain text, not a link
        opens = lk.get("opens") or ""
        try:
            same = bool(opens) and os.path.samefile(opens, p)
        except OSError:
            same = False
        if lk.get("status") not in ("ok", "fixed") or not same:
            out.append(lk)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=30)
    ap.add_argument("--json", default="")
    ap.add_argument("--examples", type=int, default=15)
    ap.add_argument("--entries", type=int, default=0,
                    help="entries one check may walk (file_refs.MAX_ENTRIES), to measure the cap")
    a = ap.parse_args()
    if a.entries:
        dashboard.file_refs.MAX_ENTRIES = a.entries
    since = time.time() - a.days * 86400
    folder = Path(chatroom.ROOMS_DIR) / "messages"
    counts: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    broken: list[dict] = []
    wrong: list[dict] = []
    msgs = 0
    for f in sorted(folder.glob("*.jsonl")):
        if f.stat().st_mtime < since:
            continue
        rid = f.stem
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                m = json.loads(line)
                ts = float(m.get("ts") or 0)
            except (ValueError, TypeError):
                continue
            text = m.get("text")
            if ts < since or not isinstance(text, str) or not text.strip():
                continue
            who = "person" if m.get("from") == "user" else "agent"
            msgs += 1
            try:
                links = dashboard.link_review(text, rid)["links"]
            except Exception as e:   # noqa: BLE001 - one bad message never stops the count
                counts[who]["error"] += 1
                print(f"{rid} {m.get('id')}: {e}", file=sys.stderr)
                continue
            for lk in wrong_file(links):
                wrong.append({"room": rid, "id": m.get("id"), "target": lk["target"],
                              "status": lk["status"], "opens": lk.get("opens") or "", "why": lk["why"]})
            for lk in links:
                # a hard link is drawn as a link whatever is there; a soft one
                # (a bare relative name) only when its file is found
                kind = f"{who} {'hard' if lk['hard'] else 'soft'}"
                counts[kind][lk["status"]] += 1
                counts[kind]["total"] += 1
                if lk["status"] in ("broken", "unchecked") and len(broken) < 3000:
                    broken.append({"room": rid, "id": m.get("id"), "from": m.get("from"), "hard": lk["hard"],
                                   "status": lk["status"], "target": lk["target"], "why": lk["why"]})
    out = {"days": a.days, "messages": msgs, "counts": {k: dict(v) for k, v in counts.items()},
           "broken": broken, "wrong_file": wrong}
    for who, c in sorted(counts.items()):
        total = c["total"] or 1
        print(f"{who}: {c['total']} links; opened as written {c['ok']} ({100 * c['ok'] / total:.1f}%); "
              f"open now {c['ok'] + c['fixed']} ({100 * (c['ok'] + c['fixed']) / total:.1f}%); "
              f"broken {c['broken']}; unchecked {c['unchecked']}")
    print(f"{msgs} messages in {a.days:g} days")
    for b in [x for x in broken if x["hard"]][:a.examples]:
        print(f"  {b['status']}  {b['room']} {b['from']}: {b['target']}  ({b['why']})")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2), encoding="utf-8")
    if wrong:
        print(f"REGRESSION: {len(wrong)} link(s) to a file that is there do not open it:")
        for w in wrong[:a.examples]:
            print(f"  {w['room']} {w['id']}: {w['target']} -> {w['status']} {w['opens']} ({w['why']})")
        return 1
    print("every link to a file that is there opens that file")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read watched conversations and route their new messages in plain code."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import slack_reader


def _load(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback
    except (OSError, json.JSONDecodeError):
        return fallback


def _table(path: Path):
    """Read a small Markdown table while preserving row order and cell text."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    headers = None
    for line in lines:
        if not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        if headers is None:
            headers = [re.sub(r"[^a-z0-9]+", "_", c.lower()).strip("_") for c in cells]
            continue
        if all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "")) for c in cells):
            continue
        row = dict(zip(headers, cells))
        match = row.get("match") or row.get("topic") or row.get("ticket") or row.get("pull_request") or row.get("thread") or row.get("channel")
        initiative = row.get("initiative")
        if match is not None and initiative is not None:
            rows.append((match, initiative))
    return rows


def _route(message, location, rows):
    haystack = f"{location}\n{message}".casefold()
    for pattern, initiative in rows:
        if pattern and pattern.casefold() in haystack:
            return initiative
    return None


def _messages(answer):
    if not isinstance(answer, dict):
        return []
    return [m for m in answer.get("messages", []) if m is not None]


def _thread_queries(watch, now, state):
    out = []
    expiry_by_thread = state.setdefault("threadExpiry", {})
    for thread in watch.get("threads", []):
        if not isinstance(thread, dict):
            continue
        label = f"thread:{thread.get('channelId', '')}:{thread.get('ts', '')}"
        try:
            expiry = float(thread.get("expiresAt") or expiry_by_thread.setdefault(label, now + 14 * 86400))
        except (TypeError, ValueError):
            continue
        if expiry < now:
            continue
        channel_id, ts = str(thread.get("channelId", "")), str(thread.get("ts", ""))
        if channel_id and ts:
            out.append((f"thread:{channel_id}:{ts}", slack_reader.Query(
                label=f"thread:{channel_id}:{ts}", kind="thread", args={
                    "channel_id": channel_id, "message_ts": ts, "limit": 100,
                    "response_format": "detailed",
                }
            ), str(thread.get("name") or channel_id)))
    return out


def check(ctx):
    setup = Path(ctx.dir)
    setup.mkdir(parents=True, exist_ok=True)
    watch_path = Path(ctx.dir) / "watchlist.json"
    routing_path = Path(ctx.dir) / "routing.md"
    state_path = Path(ctx.dir) / "state.json"
    if not watch_path.exists():
        watch_path.write_text(json.dumps({"channels": [], "threads": [], "on_call": []}, indent=2) + "\n", encoding="utf-8")
    if not routing_path.exists():
        routing_path.write_text(Path(__file__).with_name("routing.md").read_text(encoding="utf-8"), encoding="utf-8")
    watch = _load(watch_path, {"channels": [], "threads": [], "on_call": []})
    state = _load(state_path, {"lastTs": {}, "seen": [], "asked": []})
    rows = _table(routing_path)
    projects = ctx.projects()
    by_name = {str(p.get("name", "")).casefold(): p for p in projects}
    by_id = {str(p.get("id", "")): p for p in projects}
    now = float(ctx.now)
    queries = []
    locations = {}
    for channel in watch.get("channels", []):
        if not isinstance(channel, dict) or not channel.get("id"):
            continue
        cid = str(channel["id"])
        label = f"channel:{cid}"
        args = {"channel_id": cid, "limit": 100, "response_format": "detailed"}
        cursor = state.get("lastTs", {}).get(cid) or channel.get("since") or now
        args["oldest"] = str(cursor)
        queries.append(slack_reader.Query(label=label, kind="channel", args=args))
        locations[label] = str(channel.get("name") or cid)
    for label, query, name in _thread_queries(watch, now, state):
        queries.append(query)
        locations[label] = name
    if not queries:
        return None

    result, prefix = ctx.read_slack(queries, prefix=str(state.get("prefix") or ""))
    state["prefix"] = prefix
    if result.errors:
        for label, error in result.errors.items():
            ctx.log(f"{label}: {error.code}: {error}")
        raise RuntimeError("Slack read incomplete: " + ", ".join(result.errors))
    seen = set(str(x) for x in state.get("seen", []))
    asked = set(str(x) for x in state.get("asked", []))
    pending = {
        str(item.get("key")): item for item in state.get("pending", [])
        if isinstance(item, dict) and item.get("key")
    }
    handoffs, asks = [], []
    for query in queries:
        answer = result.answers.get(query.label)
        if query.kind == "thread" and isinstance(answer, dict):
            messages = ([answer.get("parent")] if answer.get("parent") else []) + list(answer.get("replies") or [])
        else:
            messages = _messages(answer)
        for msg in messages:
            get = msg.get if isinstance(msg, dict) else lambda name, default=None: getattr(msg, name, default)
            ts = str(get("ts") or "")
            if not ts:
                continue
            key = f"{query.label}:{ts}"
            if key in seen or key in pending:
                continue
            where = locations.get(query.label, query.label)
            text = str(get("text") or "")
            initiative = _route(text, where, rows)
            # Explicit on-call group mentions use the named initiative as a fallback route.
            if initiative is None:
                for mention in watch.get("on_call", []):
                    if not isinstance(mention, dict):
                        continue
                    token = str(mention.get("mention") or "")
                    if token and token.casefold() in text.casefold():
                        initiative = str(mention.get("initiative") or "")
                        break
            target = by_id.get(initiative) or by_name.get(str(initiative).casefold())
            author = str(get("author") or "someone")[:80]
            if target:
                channel_id = query.args.get("channel_id") or query.args.get("channel") or ""
                url = f"https://slack.com/app_redirect?channel={channel_id}" if channel_id else ""
                handoffs.append({
                    "to": target.get("id"), "who": author, "where": where,
                    "url": url, "key": key, "text": text[:4000],
                })
                seen.add(key)
            elif initiative:
                # Keep a configured route pending until its project exists.
                ctx.log(f"Route pending for project: {initiative}")
                channel_id = query.args.get("channel_id") or query.args.get("channel") or ""
                pending[key] = {
                    "key": key, "initiative": initiative, "who": author,
                    "where": where, "text": text[:4000], "channelId": channel_id,
                }
            elif key not in asked:
                asks.append(f"Unmatched Slack message from {author} in {where}: {text[:500]} (key {key})")
                asked.add(key)
                seen.add(key)
            else:
                seen.add(key)
            if query.kind == "channel":
                try:
                    prior = float(state["lastTs"].get(query.args["channel_id"], "0"))
                    if float(ts) > prior:
                        state["lastTs"][query.args["channel_id"]] = ts
                except (TypeError, ValueError):
                    state["lastTs"][query.args["channel_id"]] = ts

    remaining = []
    for item in pending.values():
        target = by_id.get(str(item.get("initiative", ""))) or by_name.get(str(item.get("initiative", "")).casefold())
        if target:
            channel_id = str(item.get("channelId") or "")
            handoffs.append({
                "to": target.get("id"), "who": item.get("who") or "someone",
                "where": item.get("where") or "Slack", "text": item.get("text") or "",
                "key": item.get("key"),
                "url": f"https://slack.com/app_redirect?channel={channel_id}" if channel_id else "",
            })
            seen.add(str(item.get("key")))
        else:
            remaining.append(item)

    state["seen"] = sorted(seen)[-10000:]
    state["asked"] = sorted(asked)[-10000:]
    state["pending"] = remaining
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    response = {"handoffs": handoffs}
    if asks:
        response["ask"] = "\n".join(asks[:10])
    return response

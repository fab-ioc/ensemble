"""Read watched conversations and route their new messages in plain code."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import slack_reader


def _load(path: Path, fallback, ctx=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback
    except (OSError, json.JSONDecodeError):
        if ctx:
            ctx.log(f"Could not read {path.name}; using an empty default. Check this person's Service setup file.")
        return fallback


def _split_row(line):
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def _cell_patterns(cell):
    """Match the text and target of Markdown links, preserving source wording."""
    values = [cell]
    for label, url in re.findall(r"\[([^]]+)\]\((https?://[^)]+)\)", cell, re.I):
        values.extend((label, url))
    return [v.strip().casefold() for v in values if v and v.strip()]


def _table(path: Path, ctx=None):
    """Read supported routing tables in order; report malformed rows visibly."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    headers = None
    for number, line in enumerate(lines, 1):
        if not line.lstrip().startswith("|"):
            continue
        cells = _split_row(line)
        normalized = [re.sub(r"[^a-z0-9]+", "_", c.lower()).strip("_") for c in cells]
        if "initiative" in normalized and any(h in normalized for h in ("match", "topic", "ticket", "pull_request", "thread", "channel")):
            headers = normalized
            continue
        if headers is None:
            if not all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "")) for c in cells) and ctx:
                ctx.log(f"routing.md row {number} skipped: no supported header with an initiative column")
            continue
        if all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "")) for c in cells):
            continue
        if len(cells) > len(headers) and headers[-1] == "initiative":
            primary = next((headers.index(h) for h in ("match", "topic", "ticket", "pull_request", "thread", "channel") if h in headers), 0)
            extra = len(cells) - len(headers)
            cells[primary:primary + extra + 1] = [" | ".join(cells[primary:primary + extra + 1])]
        if len(cells) != len(headers):
            if ctx:
                ctx.log(f"routing.md row {number} skipped: expected {len(headers)} cells, found {len(cells)}")
            continue
        row = dict(zip(headers, cells))
        patterns = []
        for key in ("match", "topic", "ticket", "pull_request", "thread", "channel"):
            patterns.extend(_cell_patterns(row.get(key, "")))
        initiative = row.get("initiative", "").strip()
        if not patterns or not initiative:
            if ctx:
                ctx.log(f"routing.md row {number} skipped: needs a match value and initiative")
            continue
        rows.append((patterns, initiative))
    return rows


def _route(message, location, rows):
    text = re.sub(r"<((?:https?://)[^>|]+)\|([^>]+)>", r"\2 \1", str(message), flags=re.I)
    text = re.sub(r"<((?:https?://)[^>]+)>", r"\1", text, flags=re.I)
    haystack = f"{location}\n{text}".casefold()
    for patterns, initiative in rows:
        if any(pattern in haystack for pattern in patterns):
            return initiative
    return None


def _messages(answer):
    if not isinstance(answer, dict):
        return []
    return [m for m in answer.get("messages", []) if m is not None]


def _message_url(channel, channel_id, ts, thread_ts=""):
    workspace = str(channel.get("workspace") or "")
    if workspace:
        return slack_reader.link_for(workspace, channel_id, ts, thread_ts)
    team = str(channel.get("team") or "")
    root = thread_ts or ts
    if team:
        return f"https://app.slack.com/client/{team}/{channel_id}/thread/{channel_id}-{root}"
    return f"https://slack.com/app_redirect?channel={channel_id}"


def _save_state(path, state):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _timestamp(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _recent(value, cutoff):
    return _timestamp(value) >= cutoff


def _thread_queries(watch, now, state):
    out = []
    expiry_by_thread = state.setdefault("threadExpiry", {})
    pages = state.setdefault("threadPages", {})
    polls = state.setdefault("threadPoll", {})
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
            if label not in pages and _timestamp(polls.get(label, 0)) > now:
                continue
            page = pages.get(label) or {}
            args = {
                "channel_id": channel_id, "message_ts": ts, "limit": 100,
                "response_format": "detailed",
            }
            if page.get("cursor"):
                args["cursor"] = page["cursor"]
            out.append((f"thread:{channel_id}:{ts}", slack_reader.Query(
                label=label, kind="thread", args=args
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
    watch = _load(watch_path, {"channels": [], "threads": [], "on_call": [], "personIds": []}, ctx)
    if not isinstance(watch, dict):
        ctx.log("watchlist.json is not an object; using an empty watch list")
        watch = {"channels": [], "threads": [], "on_call": [], "personIds": []}
    state = _load(state_path, {}, ctx)
    if not isinstance(state, dict):
        ctx.log("state.json is not an object; resetting router state")
        state = {}
    now = float(ctx.now)
    for key in ("seen", "asked"):
        if isinstance(state.get(key), list):
            state[key] = {str(item): now for item in state[key]}
    for key, default in (("lastTs", {}), ("seen", {}), ("asked", {}), ("pending", []),
                         ("pendingAsks", []), ("pages", {}), ("threadPages", {}),
                         ("threadExpiry", {}), ("threadPoll", {}), ("threadLast", {}), ("sourceFailures", {}),
                         ("sourceNotices", {})):
        if key not in state:
            state[key] = default
        elif not isinstance(state[key], type(default)):
            ctx.log(f"state.json field {key} was invalid; resetting that field")
            state[key] = default
    rows = _table(routing_path, ctx)
    projects = ctx.projects()
    by_name = {str(p.get("name", "")).casefold(): p for p in projects}
    by_id = {str(p.get("id", "")): p for p in projects}
    queries = []
    locations = {}
    channel_entries = {}
    query_meta = {}
    for channel in watch.get("channels", []):
        if not isinstance(channel, dict) or not channel.get("id"):
            continue
        cid = str(channel["id"])
        label = f"channel:{cid}"
        args = {"channel_id": cid, "limit": 100, "response_format": "detailed"}
        page = state["pages"].get(cid) or {}
        cursor = page.get("oldest") or state["lastTs"].get(cid) or channel.get("since") or now
        args["oldest"] = str(cursor)
        if page.get("cursor"):
            args["cursor"] = page["cursor"]
        queries.append(slack_reader.Query(label=label, kind="channel", args=args))
        locations[label] = str(channel.get("name") or cid)
        channel_entries[cid] = channel
        query_meta[label] = {"kind": "channel", "source": cid, "oldest": str(cursor)}
    for label, query, name in _thread_queries(watch, now, state):
        queries.append(query)
        locations[label] = name
        channel_id = str(query.args["channel_id"])
        thread_entry = next((
            t for t in watch.get("threads", [])
            if isinstance(t, dict) and str(t.get("channelId")) == channel_id
            and str(t.get("ts")) == str(query.args["message_ts"])
        ), {})
        channel_entries[channel_id] = next((
            c for c in watch.get("channels", [])
            if isinstance(c, dict) and str(c.get("id")) == channel_id
            and (c.get("workspace") or c.get("team"))
        ), thread_entry)
        query_meta[label] = {"kind": "thread", "source": label, "oldest": str(query.args["message_ts"])}
    if not queries:
        if not state["pending"] and not state["pendingAsks"]:
            return None

    if queries:
        try:
            result, prefix = ctx.read_slack(queries, prefix=str(state.get("prefix") or ""))
        except slack_reader.ReadError as error:
            if error.prefix:
                state["prefix"] = error.prefix
            _save_state(state_path, state)
            raise
    else:
        result, prefix = (None, str(state.get("prefix") or ""))
    state["prefix"] = prefix
    errors = result.errors if result else {}
    if errors and len(errors) == len(queries):
        for label, error in result.errors.items():
            ctx.log(f"{label}: {error.code}: {error}")
        _save_state(state_path, state)
        raise RuntimeError("Slack read incomplete: " + ", ".join(result.errors))
    if result:
        ctx.log(f"Slack read usage: {result.tokens} tokens; ${result.cost:.6f}/check vs $0.0015 target")
    seen = state["seen"] if isinstance(state["seen"], dict) else {str(k): now for k in state["seen"]}
    asked = state["asked"] if isinstance(state["asked"], dict) else {str(k): now for k in state["asked"]}
    pending = {
        str(item.get("key")): item for item in state.get("pending", [])
        if isinstance(item, dict) and item.get("key")
    }
    pending_asks = {
        str(item.get("key")): item for item in state["pendingAsks"]
        if isinstance(item, dict) and item.get("key")
    }
    handoffs, asks, service_notices = [], [], []
    failed_labels = set(errors)
    for label, error in errors.items():
        ctx.log(f"{label}: {error.code}: {error}")
        streak = int(state["sourceFailures"].get(label, 0) or 0) + 1
        state["sourceFailures"][label] = streak
        if streak >= 3 and not state["sourceNotices"].get(label):
            service_notices.append(f"Slack Router cannot read {locations.get(label, label)} after {streak} checks ({error.code}). Check the watch list.")
            state["sourceNotices"][label] = True
    for query in queries:
        if query.label not in failed_labels:
            state["sourceFailures"].pop(query.label, None)
            state["sourceNotices"].pop(query.label, None)

    person_ids = {str(x) for x in watch.get("personIds", []) if x}
    watch_changed = False
    for query in queries:
        if query.label in failed_labels:
            continue
        answer = result.answers.get(query.label)
        if query.kind == "thread" and isinstance(answer, dict):
            messages = ([answer.get("parent")] if answer.get("parent") else []) + list(answer.get("replies") or [])
        else:
            messages = _messages(answer)
        newest_ts = ""
        # A thread is read whole each time: skip what an earlier full read already handled,
        # so a reply older than the dedupe history is never handed over twice.
        thread_done = _timestamp(state["threadLast"].get(query.label, 0)) if query.kind == "thread" else 0.0
        for msg in messages:
            get = msg.get if isinstance(msg, dict) else lambda name, default=None: getattr(msg, name, default)
            ts = str(get("ts") or "")
            if not ts:
                continue
            channel_id = str(query.args.get("channel_id") or "")
            key = f"slack:{channel_id}:{ts}"
            if not newest_ts or _timestamp(ts) > _timestamp(newest_ts):
                newest_ts = ts
            if query.kind == "thread" and _timestamp(ts) <= thread_done:
                continue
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
            author_id = str(get("author_id") or get("authorId") or "")
            is_bot = bool(get("bot", False))
            thread_root = str(query.args.get("message_ts") or get("thread_ts") or ts)
            if query.kind == "channel" and author_id and author_id in person_ids:
                if not any(str(t.get("channelId")) == channel_id and str(t.get("ts")) == ts for t in watch.get("threads", []) if isinstance(t, dict)):
                    watch.setdefault("threads", []).append({
                        "channelId": channel_id, "ts": ts, "name": where,
                        "expiresAt": now + 14 * 86400,
                    })
                    state["threadExpiry"][f"thread:{channel_id}:{ts}"] = now + 14 * 86400
                    watch_changed = True
            elif query.kind == "thread" and author_id and author_id in person_ids:
                for thread in watch.get("threads", []):
                    if isinstance(thread, dict) and str(thread.get("channelId")) == channel_id and str(thread.get("ts")) == thread_root:
                        thread["expiresAt"] = now + 14 * 86400
                        state["threadExpiry"][f"thread:{channel_id}:{thread_root}"] = now + 14 * 86400
                        watch_changed = True
            if target:
                url = _message_url(channel_entries.get(channel_id, {}), channel_id, ts, thread_root)
                handoffs.append({
                    "to": target.get("id"), "who": author, "where": where,
                    "url": url, "key": key, "text": text[:4000],
                })
                seen[key] = now
            elif initiative:
                # Keep a configured route pending until its project exists.
                ctx.log(f"Route pending for project not on this hub: {initiative}")
                url = _message_url(channel_entries.get(channel_id, {}), channel_id, ts, thread_root)
                pending[key] = {
                    "key": key, "initiative": initiative, "who": author,
                    "where": where, "text": text[:4000], "channelId": channel_id,
                    "url": url, "attempts": 1,
                }
            elif is_bot or author_id in person_ids:
                seen[key] = now
            else:
                if key not in asked and key not in pending_asks:
                    url = _message_url(channel_entries.get(channel_id, {}), channel_id, ts, thread_root)
                    pending_asks[key] = {
                        "key": key, "who": author, "where": where,
                        "text": text[:280], "url": url,
                    }

        page_answer = answer if isinstance(answer, dict) else {}
        next_cursor = str(page_answer.get("next") or "")
        more = page_answer.get("more")
        if more is None and len(messages) >= int(query.args.get("limit") or 100):
            more = True
        has_more = more is True or (bool(next_cursor) and more is not False)
        if query.kind == "channel":
            cid = str(query.args["channel_id"])
            page = state["pages"].get(cid) or {}
            if has_more and next_cursor:
                state["pages"][cid] = {"oldest": query_meta[query.label]["oldest"], "cursor": next_cursor}
            else:
                if has_more:
                    # No cursor to continue from: move on from the newest message read
                    # rather than read the same page for ever.
                    ctx.log(f"{query.label}: Slack reported more messages without a cursor; continuing from the newest one read")
                state["pages"].pop(cid, None)
                oldest = query_meta[query.label]["oldest"]
                state["lastTs"][cid] = max(newest_ts or oldest, oldest, key=_timestamp)
        else:
            page = state["threadPages"].get(query.label) or {}
            newest_ts = max(newest_ts, str(page.get("newest") or ""), key=_timestamp)
            if has_more and next_cursor:
                state["threadPages"][query.label] = {"cursor": next_cursor, "newest": newest_ts}
            else:
                if has_more:
                    ctx.log(f"{query.label}: Slack reported more replies without a cursor; the thread is read again at its next poll")
                state["threadPages"].pop(query.label, None)
                if _timestamp(newest_ts) > thread_done:
                    state["threadLast"][query.label] = newest_ts
                delay = 60 if ctx.in_hours else 900
                state.setdefault("threadPoll", {})[query.label] = now + delay

    remaining = []
    for item in pending.values():
        target = by_id.get(str(item.get("initiative", ""))) or by_name.get(str(item.get("initiative", "")).casefold())
        if target:
            handoffs.append({
                "to": target.get("id"), "who": item.get("who") or "someone",
                "where": item.get("where") or "Slack", "text": item.get("text") or "",
                "key": item.get("key"),
                "url": item.get("url") or "",
            })
            seen[str(item.get("key"))] = now
        else:
            item["attempts"] = int(item.get("attempts", 0) or 0) + 1
            if item["attempts"] >= 3 and not item.get("noticeSent"):
                service_notices.append(f"A routing row points to {item.get('initiative')}, but that initiative is not on this hub yet.")
                item["noticeSent"] = True
            remaining.append(item)

    to_ask = list(pending_asks.items())[:5]
    for key, item in to_ask:
        asks.append(f"Unmatched Slack message from {item['who']} in {item['where']}: {item['text']} {item['url']}")
        asked[key] = now
        pending_asks.pop(key, None)
    if pending_asks:
        asks.append(f"{len(pending_asks)} more unmatched Slack messages are queued for the next check.")
    asks.extend(service_notices)

    cutoff = now - 14 * 86400
    seen = {k: v for k, v in seen.items() if _recent(v, cutoff)}
    asked = {k: v for k, v in asked.items() if _recent(v, cutoff)}
    state["seen"] = dict(sorted(seen.items(), key=lambda pair: _timestamp(pair[1]))[-10000:])
    state["asked"] = dict(sorted(asked.items(), key=lambda pair: _timestamp(pair[1]))[-10000:])
    state["pending"] = remaining
    state["pendingAsks"] = list(pending_asks.values())
    if watch_changed:
        watch_path.write_text(json.dumps(watch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _save_state(state_path, state)
    response = {"handoffs": handoffs}
    if asks:
        response["ask"] = "\n".join(asks)
    return response

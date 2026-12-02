"""Read watched conversations and route their new messages in plain code."""

from __future__ import annotations

import json
import os
import re
import time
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
    return _table_lines(lines, ctx)


def _table_lines(lines, ctx=None):
    rows = []
    headers = None
    for number, line in enumerate(lines, 1):
        if not line.lstrip().startswith("|"):
            headers = None
            continue
        cells = _split_row(line)
        normalized = [re.sub(r"[^a-z0-9]+", "_", c.lower()).strip("_") for c in cells]
        following = _split_row(lines[number]) if number < len(lines) and lines[number].lstrip().startswith("|") else []
        is_separator = lambda row: bool(row) and all(re.fullmatch(r":?-{3,}:?", c.replace(" ", "")) for c in row)
        if is_separator(following):
            supported = "initiative" in normalized and any(
                h in normalized for h in ("match", "topic", "ticket", "pull_request", "thread", "channel"))
            headers = normalized if supported else None
            continue
        if headers is None:
            if not is_separator(cells) and ctx:
                ctx.log(f"routing.md row {number} skipped: no supported header with an initiative column")
            continue
        if is_separator(cells):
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


def _log_routes(path, entries, keep=5000):
    """Append this check's routing decisions; the file keeps the newest ``keep``."""
    try:
        old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines = list(old)
        seen = set()
        for line in old:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("ts"):
                seen.add((str(entry.get("channel") or ""), str(entry["ts"])))
        for entry in entries:
            key = (str(entry.get("channel") or ""), str(entry.get("ts") or ""))
            if key[1] and key not in seen:
                lines.append(json.dumps(entry, ensure_ascii=False))
                seen.add(key)
        lines = lines[-keep:]
        temp = path.with_suffix(".jsonl.tmp")
        temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass


def _timestamp(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _recent(value, cutoff):
    return _timestamp(value) >= cutoff


FOLLOW = 14 * 86400          # a thread is followed this long after the person's last message in it
MAX_PENDING_ASKS = 200       # unmatched messages waiting to be asked about; the oldest go first
THREADS_PER_CHECK = 10       # thread reads in one check; the rest wait their turn


def _sub(parent, key):
    if not isinstance(parent.get(key), dict):
        parent[key] = {}
    return parent[key]


def _follow(watch, state, channel_id, root, name, expires, found, workspace=""):
    """Follow a thread until ``expires``, or extend one already followed. True when the watch list changed."""
    label = f"thread:{channel_id}:{root}"
    if not isinstance(watch.get("threads"), list):
        watch["threads"] = []
    for thread in watch["threads"]:
        if isinstance(thread, dict) and str(thread.get("channelId")) == channel_id and str(thread.get("ts")) == root:
            if _timestamp(thread.get("expiresAt") or state["threadExpiry"].get(label)) >= expires:
                return False
            thread["expiresAt"] = expires
            state["threadExpiry"][label] = expires
            return True
    entry = {"channelId": channel_id, "ts": root, "name": name, "expiresAt": expires, "found": found}
    if workspace:
        entry["workspace"] = workspace
    watch["threads"].append(entry)
    state["threadExpiry"][label] = expires
    return True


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
    # Many followed threads must not make one check large: those mid-page first,
    # then the ones not read for longest.
    out.sort(key=lambda item: (item[0] not in pages, _timestamp(polls.get(item[0], 0))))
    return out[:THREADS_PER_CHECK]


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
                         ("sourceNotices", {}), ("person", {}), ("discovery", {})):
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

    # Who the person is, and the threads they are in: a personIds entry in the watch
    # list wins; otherwise the signed-in user's id is looked up once and kept. Their
    # own recent messages are then searched for: every hit's thread is followed.
    override = [str(x) for x in watch.get("personIds", []) if x] if isinstance(watch.get("personIds"), list) else []
    cached = str(state["person"].get("id") or "")
    person_ids = set(override or ([cached] if cached else []))
    disc = state["discovery"]
    no_tool, search_last, search_pages = _sub(disc, "noTool"), _sub(disc, "last"), _sub(disc, "pages")
    discovery = []
    if not person_ids:
        if _timestamp(no_tool.get("profile")) + 86400 <= now:
            discovery.append(slack_reader.Query(label="discover:profile", kind="profile", args={}))
    elif _timestamp(no_tool.get("search")) + 86400 <= now:
        for pid in sorted(person_ids)[:3]:
            page = search_pages.get(pid) if isinstance(search_pages.get(pid), dict) else {}
            since = _timestamp(search_last.get(pid)) or now - FOLLOW
            # Slack's after: takes a day, so ask from two days before and drop what is not new.
            text = page.get("query") or f"from:<@{pid}> after:{time.strftime('%Y-%m-%d', time.gmtime(since - 2 * 86400))}"
            args = {"query": text, "limit": 20, "sort": "timestamp", "sort_dir": "desc"}
            if page.get("cursor"):
                args["cursor"] = page["cursor"]
            discovery.append(slack_reader.Query(label=f"discover:search:{pid}", kind="search", args=args))
    for key in [k for k in search_last if k not in person_ids]:
        search_last.pop(key, None)
        search_pages.pop(key, None)

    if not queries and not discovery:
        if not state["pending"] and not state["pendingAsks"]:
            return None

    if queries or discovery:
        try:
            result, prefix = ctx.read_slack(queries + discovery, prefix=str(state.get("prefix") or ""))
        except slack_reader.ReadError as error:
            if error.prefix:
                state["prefix"] = error.prefix
            _save_state(state_path, state)
            raise
    else:
        result, prefix = (None, str(state.get("prefix") or ""))
    state["prefix"] = prefix
    all_errors = result.errors if result else {}
    errors = {label: error for label, error in all_errors.items() if not label.startswith("discover:")}
    for label, error in errors.items():
        ctx.log(f"{label}: {error.code}: {error}")
        state["sourceFailures"][label] = int(state["sourceFailures"].get(label, 0) or 0) + 1
    if errors and len(errors) == len(queries):
        # Every source failed: the hub's Service down notice tells the person. The streaks
        # are kept, so a source still failing once the others recover is named at once.
        _save_state(state_path, state)
        raise RuntimeError("Slack read incomplete: " + ", ".join(errors))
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
    handoffs, asks, service_notices, routed = [], [], [], []
    routed_keys = set()
    failed_labels = set(errors)
    for label, error in errors.items():
        streak = state["sourceFailures"][label]
        if streak >= 3 and not state["sourceNotices"].get(label):
            service_notices.append(f"Slack Router cannot read {locations.get(label, label)} after {streak} checks ({error.code}). Check the watch list.")
            state["sourceNotices"][label] = True
    for query in queries:
        if query.label not in failed_labels:
            state["sourceFailures"].pop(query.label, None)
            state["sourceNotices"].pop(query.label, None)

    watch_changed = False
    names = {str(c.get("id")): str(c.get("name") or c.get("id")) for c in watch.get("channels", []) if isinstance(c, dict)}
    for query in discovery:
        error = all_errors.get(query.label)
        answer = result.answers.get(query.label) if result else None
        if error is not None:
            if getattr(error, "code", "") == "no_tool":
                no_tool[query.kind] = now
                ctx.log("Known limit: the Slack connector has no " + (
                    "message search, so only threads the person starts on a watched channel are found"
                    if query.kind == "search" else
                    "profile lookup, so the person is not known; add personIds to the watch list") + ". Tried again in a day.")
            else:
                ctx.log(f"{query.label}: {getattr(error, 'code', 'error')}: {error}")
                if query.kind == "search" and query.args.get("cursor"):
                    # A cursor Slack no longer takes: the round starts over; nothing was marked done.
                    search_pages.pop(query.label.rsplit(":", 1)[-1], None)
            continue
        if not isinstance(answer, dict):
            continue
        no_tool.pop(query.kind, None)
        if query.kind == "profile":
            if answer.get("id"):
                state["person"] = {"id": str(answer["id"]), "at": now}
                person_ids.add(str(answer["id"]))
                ctx.log("The person's Slack id was looked up and kept")
            continue
        pid = query.label.rsplit(":", 1)[-1]
        hits = [h for h in answer.get("hits") or [] if isinstance(h, dict) and h.get("channel_id") and h.get("ts")]
        authors = {str(h.get("author_id")) for h in hits if h.get("author_id")}
        if authors and pid not in authors and not override:
            # The search for this id answered with someone else's messages: the id changed.
            ctx.log("The search no longer answers for the kept Slack id; it is looked up again")
            state["person"] = {}
            search_pages.pop(pid, None)
            continue
        page = search_pages.get(pid) if isinstance(search_pages.get(pid), dict) else {}
        since = _timestamp(search_last.get(pid)) or now - FOLLOW
        newest = max(_timestamp(page.get("newest")), since)
        for hit in hits:
            at = _timestamp(hit["ts"])
            if at <= since or at + FOLLOW < now:
                continue
            newest = max(newest, at)
            cid = str(hit["channel_id"])
            root = str(hit.get("thread_ts") or hit["ts"])
            if _follow(watch, state, cid, root, names.get(cid, cid), at + FOLLOW, "search", str(hit.get("workspace") or "")):
                watch_changed = True
        if answer.get("next") and answer.get("more") is not False:
            # One page a check, however many there are: the mark moves only when all are read.
            search_pages[pid] = {"cursor": str(answer["next"]), "newest": newest, "query": query.args["query"]}
        else:
            search_pages.pop(pid, None)
            search_last[pid] = newest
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
            if key in seen:
                seen[key] = now  # still being read: keep it in the dedupe history
                continue
            if key in pending:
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
            if not is_bot and author_id not in person_ids:
                # What this router decided, for the comparison with an old one (migrate.py).
                route_key = (channel_id, ts)
                if route_key not in routed_keys:
                    routed_keys.add(route_key)
                    routed.append({"ts": ts, "channel": channel_id, "who": author, "where": where,
                                   "text": text, "at": now,
                                   "initiative": str((target or {}).get("name") or initiative or "")})
            thread_root = str(query.args.get("message_ts") or get("thread_ts") or ts)
            if query.kind == "channel" and author_id and author_id in person_ids:
                if _follow(watch, state, channel_id, ts, where, _timestamp(ts) + FOLLOW, "channel",
                           str(channel_entries.get(channel_id, {}).get("workspace") or "")):
                    watch_changed = True
            elif query.kind == "thread" and author_id and author_id in person_ids:
                for thread in watch.get("threads", []):
                    if isinstance(thread, dict) and str(thread.get("channelId")) == channel_id and str(thread.get("ts")) == thread_root:
                        until = max(_timestamp(ts) + FOLLOW, _timestamp(thread.get("expiresAt")))
                        if until != _timestamp(thread.get("expiresAt")):
                            thread["expiresAt"] = until
                            state["threadExpiry"][f"thread:{channel_id}:{thread_root}"] = until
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
                    "url": url, "attempts": 1, "at": now,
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
                    # Replies past this page were not read: do not mark the thread as
                    # handled up to here; the dedupe history covers what was read.
                    ctx.log(f"{query.label}: Slack reported more replies without a cursor; the thread is read again at its next poll")
                state["threadPages"].pop(query.label, None)
                if not has_more and _timestamp(newest_ts) > thread_done:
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
        elif now - _timestamp(item.setdefault("at", now)) > FOLLOW:
            ctx.log(f"A message kept for {item.get('initiative')} was dropped after 14 days: that initiative never appeared on this hub")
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

    # While an old router runs alongside (something was imported): one line a day on
    # how the two routed the last 24 hours' messages.
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if state.get("compareDay") != day and (Path(ctx.dir) / "import.json").exists():
        if state.get("compareDay"):
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("slack_router_migrate_daily", Path(__file__).with_name("migrate.py"))
                migrate = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(migrate)
                line = migrate.daily_line(ctx.dir, now)
            except Exception as error:      # the comparison must never fail a check
                ctx.log(f"The daily comparison could not be made: {error}")
                line = ""
            if line:
                asks.append(line)
        state["compareDay"] = day

    cutoff = now - 14 * 86400
    seen = {k: v for k, v in seen.items() if _recent(v, cutoff)}
    asked = {k: v for k, v in asked.items() if _recent(v, cutoff)}
    state["seen"] = dict(sorted(seen.items(), key=lambda pair: _timestamp(pair[1]))[-10000:])
    state["asked"] = dict(sorted(asked.items(), key=lambda pair: _timestamp(pair[1]))[-10000:])
    state["pending"] = remaining
    queued = list(pending_asks.values())
    if len(queued) > MAX_PENDING_ASKS:
        ctx.log(f"{len(queued) - MAX_PENDING_ASKS} of the oldest unmatched messages were dropped from the queue (it keeps {MAX_PENDING_ASKS})")
        for item in queued[:-MAX_PENDING_ASKS]:
            state["seen"][str(item.get("key"))] = now      # dropped for good, not queued again
        queued = queued[-MAX_PENDING_ASKS:]
    state["pendingAsks"] = queued
    # A thread the Service found itself leaves the watch list once its time is over.
    for thread in list(watch.get("threads", [])) if isinstance(watch.get("threads"), list) else []:
        if isinstance(thread, dict) and thread.get("found") and thread.get("expiresAt") and _timestamp(thread["expiresAt"]) < now:
            watch["threads"].remove(thread)
            label = f"thread:{thread.get('channelId', '')}:{thread.get('ts', '')}"
            for key in ("threadExpiry", "threadPoll", "threadLast", "threadPages"):
                state[key].pop(label, None)
            watch_changed = True
    if watch_changed:
        watch_path.write_text(json.dumps(watch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _save_state(state_path, state)
    if routed:
        _log_routes(Path(ctx.dir) / "routes.jsonl", routed)
    response = {"handoffs": handoffs}
    if asks:
        response["ask"] = "\n".join(asks)
    return response

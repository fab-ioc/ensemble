"""Read watched conversations and route their new messages in plain code."""

from __future__ import annotations

import hashlib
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


class Row(tuple):
    """One routing row: the pair (``patterns``, ``initiative``) as before, so the
    import compares and reads it as it did, with what the row adds as attributes.
    ``patterns``: what its Match, Topic, Ticket, Pull request, Thread and Channel
    cells name (lower case); ``thread``: those from a Thread cell; ``authors``:
    its Author cell's names or ids; ``kind``: its Kind cell (question | info | "");
    ``only``: its Only cell's alternatives (#465, filters.py), () for none;
    ``source``: where the row comes from, "routing.md" or "settings" (#439: an
    initiative's own Slack channel, set and changed in its settings, never in
    routing.md); ``channel``: a settings row's channel id."""

    def __new__(cls, patterns, initiative, thread=(), authors=(), kind="", only=(), source="routing.md",
                channel=""):
        row = super().__new__(cls, (patterns, initiative))
        row.thread, row.authors, row.kind, row.only = tuple(thread), tuple(authors), kind, tuple(only)
        row.source, row.channel = source, channel
        return row

    patterns = property(lambda self: self[0])
    initiative = property(lambda self: self[1])


PATTERN_COLUMNS = ("match", "topic", "ticket", "pull_request", "thread", "channel")
KINDS = ("question", "info")


def _sibling(name):
    """A module next to this file (filters.py, lookup.py), loaded once per change."""
    import importlib.util
    path = Path(__file__).with_name(f"{name}.py")
    key = (str(path), path.stat().st_mtime_ns)
    if _SIBLINGS.get(name, (None,))[0] != key:
        spec = importlib.util.spec_from_file_location(f"slack_router_{name}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _SIBLINGS[name] = (key, module)
    return _SIBLINGS[name][1]


_SIBLINGS = {}


def _table(path: Path, ctx=None, filters=None):
    """Read supported routing tables in order; report malformed rows visibly.
    ``filters``: a dict that takes the project filters (#465: a row with an
    Initiative and an Only cell and nothing to match), by initiative (lower case)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    return _table_lines(lines, ctx, filters)


def _authors(cell):
    """An Author cell: names or ids, comma separated; ``<@U1>``, ``@name`` and case do not matter."""
    out = []
    for part in re.split(r"[,;]", cell or ""):
        part = re.sub(r"^<@([A-Z0-9]+)(?:\|[^>]*)?>$", r"\1", part.strip()).lstrip("@").strip()
        if part:
            out.append(part.casefold())
    return tuple(out)


def _table_lines(lines, ctx=None, filters=None):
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
            supported = "initiative" in normalized and any(h in normalized for h in PATTERN_COLUMNS + ("author", "only"))
            headers = normalized if supported else None
            continue
        if headers is None:
            if not is_separator(cells) and ctx:
                ctx.log(f"routing.md row {number} skipped: no supported header with an initiative column")
            continue
        if is_separator(cells):
            continue
        if len(cells) > len(headers) and headers[-1] == "initiative":
            primary = next((headers.index(h) for h in PATTERN_COLUMNS if h in headers), 0)
            extra = len(cells) - len(headers)
            cells[primary:primary + extra + 1] = [" | ".join(cells[primary:primary + extra + 1])]
        if len(cells) != len(headers):
            if ctx:
                ctx.log(f"routing.md row {number} skipped: expected {len(headers)} cells, found {len(cells)}")
            continue
        row = dict(zip(headers, cells))
        patterns = []
        for key in PATTERN_COLUMNS:
            patterns.extend(_cell_patterns(row.get(key, "")))
        thread = tuple(_cell_patterns(row.get("thread", "")))
        authors = _authors(row.get("author", ""))
        initiative = row.get("initiative", "").strip()
        only = _sibling("filters").parse_only(row.get("only", ""), ctx.log if ctx else None) if row.get("only") else ()
        if only and initiative and not (patterns or authors):
            # #465: a project's own filter: every message routed to it must pass it.
            if filters is not None:
                filters.setdefault(initiative.casefold(), []).extend(only)
            continue
        if not (patterns or authors) or not initiative:
            if ctx:
                ctx.log(f"routing.md row {number} skipped: needs a match value and initiative")
            continue
        kind = row.get("kind", "").strip().casefold()
        if kind and kind not in KINDS:
            if ctx:
                ctx.log(f"routing.md row {number}: Kind {kind!r} is not question or info; the message decides")
            kind = ""
        rows.append(Row(patterns, initiative, thread, authors, kind, only))
    return rows


def _plain(text):
    text = re.sub(r"<((?:https?://)[^>|]+)\|([^>]+)>", r"\2 \1", str(text), flags=re.I)
    return re.sub(r"<((?:https?://)[^>]+)>", r"\1", text, flags=re.I)


def _author_is(row, author, author_id):
    if not row.authors:
        return True
    name, uid = str(author or "").casefold(), str(author_id or "").casefold()
    return any(a == uid or a == name or re.search(r"(?<!\w)" + re.escape(a) + r"(?!\w)", name)
               for a in row.authors if a)


def _match(message, location, rows, author="", author_id="", only=()):
    """(the first row that matches, how): how is "thread" (a Thread cell),
    "text" (a cell found in the message's own words), "location" (only in
    where it was said) or "author" (an Author cell alone); (None, "").
    ``only``: the hows a row may match by; the others are passed over."""
    text = _plain(message).casefold()
    where = str(location).casefold()
    for row in rows:
        if not _author_is(row, author, author_id):
            continue
        if not row.patterns:
            how = "author"
        else:
            hay = f"{where}\n{text}"
            if not any(p in hay for p in row.patterns):
                continue
            how = ("thread" if any(p in hay for p in row.thread)
                   else "text" if any(p in text for p in row.patterns) else "location")
        if not only or how in only:
            return row, how
    return None, ""


def _route(message, location, rows):
    row, _ = _match(message, location, rows)
    return row.initiative if row else None


# ---------- an initiative's own channel: a routing row from its settings (#439) ----------

def _settings_channels(ctx):
    """The channels initiatives name in their settings, as the hub gives them
    (``ctx.slack_channels``): [{id, name, workspace, team, initiative (its id),
    initiativeName, since, threads}], one per initiative. A check run without
    the hub (a stand-in ctx) has none."""
    get = getattr(ctx, "slack_channels", None)
    try:
        got = get() if callable(get) else []
    except Exception as error:      # the settings must never fail a check
        ctx.log(f"The initiatives' Slack channels could not be read ({error}); their rows are left out this check")
        return []
    return [c for c in got or [] if isinstance(c, dict) and c.get("id") and c.get("initiative")]


def settings_rows(channels):
    """One routing row per initiative's channel: that channel -> that initiative.
    Matched by where a message was said only (its channel), never by its words;
    an empty Only column; changed in the initiative's settings, not in routing.md."""
    return [Row((str(c["id"]).casefold(),), str(c["initiative"]), source="settings", channel=str(c["id"]))
            for c in channels]


def routing_list(setup, channels=()):
    """The routing list as a later screen shows it: each row with where it comes
    from. routing.md's rows, then those from the initiatives' settings, each with
    its initiative and channel (#439)."""
    out = []
    for row in _table(Path(setup) / "routing.md"):
        out.append({"source": "routing.md", "match": list(row.patterns), "initiative": row.initiative,
                    "kind": row.kind, "only": list(row.only), "authors": list(row.authors)})
    for c in channels:
        if isinstance(c, dict) and c.get("id") and c.get("initiative"):
            out.append({"source": "settings", "channel": str(c["id"]), "channelName": str(c.get("name") or ""),
                        "initiative": str(c["initiative"]), "initiativeName": str(c.get("initiativeName") or ""),
                        "only": []})
    return out


def _channel_name(channel):
    name = str(channel.get("name") or channel.get("id") or "").strip()
    return name if name.startswith("#") or not name else f"#{name}"


# A hub's post in a collaboration channel starts with its line, "🤖 <hub> ·
# <project> PO · <hub id>" (slack_channel._HUB_LINE, the hub's own reading).
_HUB_LINE = re.compile(r"^[ \t*_]*(?:\U0001F916|:robot_face:)[ \t]*[^·\n]{1,40}?[ \t]*·[ \t]*"
                       r"[^\n]{0,120}?[ \t]+PO[ \t]*·[ \t]*h[0-9a-f]{8}[ \t*_]*$", re.M)


def _carry_settings(watch, state, settings, now):
    """Bring each initiative's channel into this check's marks (#439, "a move, not
    a loss"). A channel seen for the first time, or set again (its ``since``
    changed), is read from where the hub's own read had got to (``since``), never
    from earlier than this check had already read; the threads the hub followed
    there are followed here, each from its last activity. A channel no longer in
    any settings loses its row and the threads followed for it. True when the
    watch list changed."""
    known = state["settings"] if isinstance(state.get("settings"), dict) else {}
    changed = False
    for cid, c in settings.items():
        # A setting with no time of its own starts when this check first saw it, kept.
        since = str(c.get("since") or "") or str(known.get(cid) or "") or f"{now:.6f}"
        if known.get(cid) == since:
            continue
        known[cid] = since
        state["lastTs"][cid] = max(str(state["lastTs"].get(cid) or since), since, key=_timestamp)
        state["pages"].pop(cid, None)
        threads = c.get("threads") if isinstance(c.get("threads"), dict) else {}
        for root, last in threads.items():
            if not root or _timestamp(last or root) + FOLLOW <= now:
                continue
            last = str(last or root)
            if _follow(watch, state, cid, str(root), _channel_name(c), _timestamp(last) + FOLLOW, "settings",
                       str(c.get("workspace") or "")):
                changed = True
            label = f"thread:{cid}:{root}"
            state["threadLast"][label] = max(str(state["threadLast"].get(label) or "0"), last, key=_timestamp)
    for cid in [k for k in known if k not in settings]:
        known.pop(cid)
        state["pages"].pop(cid, None)
    for thread in list(watch.get("threads", [])) if isinstance(watch.get("threads"), list) else []:
        if isinstance(thread, dict) and thread.get("found") == "settings" and str(thread.get("channelId")) not in settings:
            watch["threads"].remove(thread)
            label = f"thread:{thread.get('channelId', '')}:{thread.get('ts', '')}"
            for key in ("threadExpiry", "threadPoll", "threadLast", "threadPages"):
                state[key].pop(label, None)
            changed = True
    state["settings"] = known
    return changed


# ---------- small talk: dropped without asking (#464) ----------

_GREET = {"hi", "hello", "hey", "hiya", "heya", "yo", "morning", "gm", "good", "evening", "afternoon", "night",
          "welcome", "back", "bye", "cya", "later", "weekend", "day"}
_THANKS = {"thanks", "thank", "thx", "ty", "tks", "tnx", "cheers", "ta", "appreciated", "appreciate", "grazie",
           "merci", "danke"}
_CONGRATS = {"congrats", "congratulations", "congratz", "gratz", "well", "done", "bravo", "kudos", "happy",
             "birthday", "bday", "anniversary", "nice", "great", "awesome", "amazing", "brilliant", "lovely",
             "fantastic", "excellent", "wonderful", "job", "work", "one", "yay", "woohoo", "wow"}
_ACK = {"ok", "okay", "k", "kk", "okey", "cool", "noted", "sure", "np", "lol", "haha", "hehe", "ah", "oh",
        "great", "perfect", "nice", "got", "it", "will", "do", "sounds", "good", "fine", "ack"}
_FILLER = {"you", "u", "ya", "so", "much", "very", "really", "all", "everyone", "everybody", "team", "guys",
           "folks", "the", "a", "lot", "again", "both", "man", "mate", "for", "this", "that", "and", "to",
           "too", "as", "always", "and", "y'all", "yall", "all!", "of", "on", "your", "my", "our", "big",
           "many", "huge", "dear", "friends", "people", "there", "x", "xx"}
_SMALL = _GREET | _THANKS | _CONGRATS | _ACK | _FILLER
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\U0001F3FB-\U0001F3FF]+")
_NUMBER = re.compile(r"[-+(]?[$€£]?\d[\d,.']*%?[)]?")


def _image_only(item):
    """#465: a message with a file and no words of its own (a screenshot in a DM)."""
    return bool(item.get("files")) and not re.sub(r"<[@!#][^>]*>", "", str(item.get("text") or "")).strip()


def _table_cells(line):
    """A line as the "pasted table" rule reads it: without the quote marks
    before it and without Slack's links, mentions and bare addresses (their
    ``|`` and digits are markup, not table cells). A line that was only links
    is empty, so it is not a line of the table at all."""
    line = re.sub(r"^[ \t]*(?:>[ \t]?)+", "", str(line))
    line = re.sub(r"<[^<>\n]*>", " ", line)
    return re.sub(r"\bhttps?://\S+", " ", line)


def _table_line(line):
    """A line of a pasted table: cells split by ``|`` or a tab, or numbers that
    carry the line (two or more, and at least half as many as its words). A
    sentence that mentions two numbers is prose, not a table row."""
    if "|" in line or "\t" in line:
        return True
    numbers = len(_NUMBER.findall(line))
    return numbers >= 2 and numbers * 2 >= len(re.findall(r"[^\W\d_]{2,}", line))


def _small_talk(text):
    """Why a message is plain small talk that never becomes a card, or "".
    Rules only: greetings, thanks, congratulations, a bare acknowledgement,
    emoji only, and a pasted table or PnL with no question in it."""
    raw = str(text or "")
    words = re.sub(r"<[@!#][^>]*>|:[a-z0-9_+'-]+:", " ", raw)
    words = _EMOJI.sub(" ", words)
    tokens = re.findall(r"[a-z']+|\d+", words.casefold())
    if not tokens:
        return "emoji only" if raw.strip() else "empty"
    if "?" not in raw:
        lines = [l for l in (_table_cells(l) for l in raw.splitlines()) if l.strip()]
        tabular = [l for l in lines if _table_line(l)]
        if len(lines) >= 3 and len(tabular) >= 0.6 * len(lines):
            return "pasted table, no question"
        if re.search(r"\b(?:pnl|p&l|p ?& ?l|profit and loss)\b", raw, re.I) and len(_NUMBER.findall(raw)) >= 3:
            return "PnL paste, no question"
    if "?" in raw or len(tokens) > 15:
        return ""
    found = set(tokens)
    if tokens[0] in {"congrats", "congratulations", "congratz", "gratz", "kudos", "bravo"} or (
            {"happy", "birthday"} <= found):
        return "congratulations"
    # A name or two is still small talk ("thanks Morgan!"): words written with a
    # capital that are not at the start of a sentence's work words.
    unknown = [t for t in tokens if t not in _SMALL]
    names = all(re.search(r"(?<![\w'])" + re.escape(t[:1].upper() + t[1:]) + r"\b", raw) for t in unknown)
    if len(tokens) <= 12 and len(unknown) <= 2 and names and (not unknown or found & (_GREET | _THANKS | _CONGRATS)):
        if found & {"congrats", "congratulations", "congratz", "gratz", "bravo", "kudos", "birthday", "bday",
                    "anniversary"} or {"well", "done"} <= found:
            return "congratulations"
        if found & _THANKS:
            return "thanks"
        if found & (_GREET - {"good", "day", "back", "later"}) or {"good", "morning"} <= found:
            return "greeting"
        return "acknowledgement"
    return ""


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


def route_id(channel_id, ts):
    """A message's route id: short, and the same every time for the same message
    (from its conversation and time), so a hand-off, its route log lines and a
    reroute all name it the same way."""
    return "sr-" + hashlib.sha1(f"{channel_id}:{ts}".encode("utf-8")).hexdigest()[:8]


def _save_state(path, state):
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


class route_log_lock:
    """The route log's lock, held while a line is appended or the file is cut,
    by this check and by the hub's own lines (service_hub._route_event takes
    the same lock file): a line written while the log is cut is never lost.
    Where file locks do not exist, it does nothing."""

    def __init__(self, path):
        self.path = Path(str(path) + ".lock")
        self.f = None

    def __enter__(self):
        try:
            import fcntl                                    # noqa: PLC0415
            self.f = open(self.path, "a", encoding="utf-8")
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except (ImportError, OSError):
            if self.f:
                self.f.close()
            self.f = None
        return self

    def __exit__(self, *exc):
        if self.f:
            self.f.close()                                  # closing the file lets the lock go
        return False


def _log_routes(path, entries, keep=5000, strict=False):
    """Append this check's routing decisions, one line a message (a message
    already in the file is not written again). A line with an ``event`` field
    is a later fact about a routed message (the hub posted its hand-off, the PO
    was told, it was rerouted: see ``log_event``) and is always written. Lines
    are appended under ``route_log_lock``, so a line the hub adds meanwhile is
    not lost. When the file holds well over ``keep`` messages, it is cut to the
    newest ``keep`` messages: their routing lines and the events of those
    messages (events do not count toward ``keep``)."""
    try:
        with route_log_lock(path):
            old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
            seen = set()
            for line in old:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if isinstance(entry, dict) and entry.get("ts") and not entry.get("event"):
                    seen.add((str(entry.get("channel") or ""), str(entry["ts"])))
            new = []
            for entry in entries:
                key = (str(entry.get("channel") or ""), str(entry.get("ts") or ""))
                if entry.get("event"):
                    new.append(json.dumps(entry, ensure_ascii=False))
                elif key[1] and key not in seen:
                    new.append(json.dumps(entry, ensure_ascii=False))
                    seen.add(key)
            if len(seen) > keep + keep // 10:
                lines = _newest_routes(old + new, keep)
                temp = path.with_suffix(".jsonl.tmp")
                temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
                os.replace(temp, path)
            elif new:
                with path.open("a", encoding="utf-8") as f:
                    f.write("".join(line + "\n" for line in new))
    except OSError:
        if strict:
            raise


def _newest_routes(lines, keep):
    """The route log's lines for its newest ``keep`` messages: each routing line
    and every event of the messages kept, in the order they were written."""
    parsed = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            parsed.append((line, entry))
    def rid(e):
        if e.get("event"):
            return e.get("routeId")
        return e.get("routeId") or (route_id(e.get("channel") or "", e["ts"]) if e.get("ts") else None)

    routing = [e for _, e in parsed if not e.get("event") and e.get("ts")]
    kept = {rid(e) for e in routing[-keep:]}
    return [line for line, e in parsed if rid(e) in kept]


def log_event(path, entry):
    """One later fact about a routed message, appended to the route log:
    {"event": "posted" | "told" | "rerouted", "routeId", "at", ...}. Raises
    OSError when the line could not be written (the caller says so)."""
    _log_routes(Path(path), [entry], strict=True)


def route_lines(path, rid):
    """Every route log line for one route id, oldest first: the routing line
    (no ``event``) and its later events."""
    out = []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and (entry.get("routeId") == rid or (
                not entry.get("routeId") and entry.get("ts") and not entry.get("event")
                and route_id(entry.get("channel") or "", entry["ts"]) == rid)):
            out.append(entry)
    return out


def _timestamp(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _recent(value, cutoff):
    return _timestamp(value) >= cutoff


FOLLOW = 14 * 86400          # a thread is followed this long after the person's last message in it
MAX_PENDING_ASKS = 200       # unmatched messages waiting to be asked about; the oldest go first
RAW_MAX = 200000             # #439: a settings channel's message text as Slack gave it (hubs' control posts are long)
THREADS_PER_CHECK = 10       # thread reads in one check; the rest wait their turn
GROUPS_PER_CHECK = 3         # on-call groups searched for in one check
WAITS = (180, 360, 720, 900)  # a read Slack refused as ratelimited waits this long, then longer (#464)
_GROUP_ID = re.compile(r"\bS[A-Z0-9]{6,}\b")
_VALIDATION = re.compile(r"validation|invalid[_ ]param|unknown (?:argument|parameter|field)|unexpected (?:argument|keyword)"
                         r"|additional properties|required property", re.I)
SEARCH_FORMS = ("query", "filters")


def _sub(parent, key):
    if not isinstance(parent.get(key), dict):
        parent[key] = {}
    return parent[key]


def _thread_entry(watch, channel_id, root):
    for thread in watch.get("threads", []) if isinstance(watch.get("threads"), list) else []:
        if isinstance(thread, dict) and str(thread.get("channelId")) == channel_id and str(thread.get("ts")) == root:
            return thread
    return None


def _follow(watch, state, channel_id, root, name, expires, found, workspace="", person_in=False):
    """Follow a thread until ``expires``, or extend one already followed. True when the watch list changed."""
    label = f"thread:{channel_id}:{root}"
    if not isinstance(watch.get("threads"), list):
        watch["threads"] = []
    thread = _thread_entry(watch, channel_id, root)
    if thread is not None:
        changed = False
        if person_in and not thread.get("personIn"):
            thread["personIn"] = True
            changed = True
        if _timestamp(thread.get("expiresAt") or state["threadExpiry"].get(label)) >= expires:
            return changed
        thread["expiresAt"] = expires
        state["threadExpiry"][label] = expires
        return True
    entry = {"channelId": channel_id, "ts": root, "name": name, "expiresAt": expires, "found": found}
    if workspace:
        entry["workspace"] = workspace
    if person_in:
        entry["personIn"] = True
    watch["threads"].append(entry)
    state["threadExpiry"][label] = expires
    return True


def _thread_queries(watch, now, state, waiting=lambda label: False):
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
        if expiry < now or waiting(label):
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


def _search_args(form, terms, filters, since, extra=None):
    """One search's arguments, in the form this connector takes (see HOW.md):
    "query" puts the words and Slack's search modifiers in one ``query``;
    "filters" gives them as ``keywords`` and ``filters`` with an ``after`` time,
    the form seen on a real workspace (#439)."""
    if form == "filters":
        args = {"filters": " ".join(filters), "after": str(int(since - 120)), "include_context": False,
                "response_format": "detailed"}
        if terms:
            args["keywords"] = list(terms)
    else:
        # Slack's after: takes a day, so ask from two days before and drop what is not new.
        day = time.strftime("%Y-%m-%d", time.gmtime(since - 2 * 86400))
        # No "Context before/after" block either: those are other people's messages,
        # and they must never become part of this message's text or route it.
        args = {"query": " ".join(list(terms) + list(filters) + [f"after:{day}"]), "include_context": False}
    args.update({"limit": 20, "sort": "timestamp", "sort_dir": "desc"})
    args.update(extra or {})
    return args


def _groups(watch):
    """The on-call groups: [(group id or "", text token, initiative, the person is in it)]."""
    out = []
    for entry in watch.get("on_call", []) if isinstance(watch.get("on_call"), list) else []:
        if not isinstance(entry, dict):
            continue
        token = str(entry.get("mention") or "")
        ids = _GROUP_ID.findall(f"{entry.get('id') or ''} {token}")
        out.append((ids[0] if ids else "", token, str(entry.get("initiative") or ""), entry.get("member", True)))
    return out


def _dm_wanted(watch, hit):
    """Whether a DM or group DM is read: ``dms`` "all" (the default), "none", or a
    list of conversation ids, people's ids or names."""
    dms = watch.get("dms", "all")
    if dms in (None, "all", True, "*"):
        return True
    if dms in ("none", False, "off") or not isinstance(dms, list):
        return False
    wanted = {str(x).strip().lstrip("@").casefold() for x in dms if str(x).strip()}
    return bool(wanted & {str(hit.get("channel_id") or "").casefold(), str(hit.get("author_id") or "").casefold(),
                          str(hit.get("author") or "").casefold()})


def _group_dm_place(channel_id, name=""):
    """Where a group DM message was said: "group DM", its name when the search
    gives one (``mpdm-ana--bo--cy-1``) and its id, so a routing row can name one
    group DM: ``group DM mpdm-ana--bo--cy-1 (C0GROUPDM1)``. A row that says
    "group DM" still matches every one. The connector's plain "Group DM" (the
    name it gives when it has none) is not a name."""
    name = str(name or "").strip().lstrip("#")
    shown = name if name and name != channel_id and name.casefold() not in ("group dm", "group dms") else ""
    return "group DM " + (f"{shown} ({channel_id})" if shown else f"({channel_id})")


def _clock(ts):
    return time.strftime("%H:%M", time.localtime(_timestamp(ts)))


def _group_handoffs(handoffs):
    """Several messages of one thread for one PO in a check: one hand-off (#464)."""
    out, by_thread = [], {}
    for h in handoffs:
        thread = h.pop("thread", "")
        if not thread:
            out.append(h)
            continue
        first = by_thread.get((h["to"], thread))
        if first is None:
            by_thread[(h["to"], thread)] = h
            h["_parts"] = [h]
            out.append(h)
        else:
            first["_parts"].append(h)
    for h in out:
        parts = h.pop("_parts", None)
        if not parts or len(parts) == 1:
            continue
        people = list(dict.fromkeys(p["who"] for p in parts))
        # Each message keeps its route id, so a PO can reroute one of them alone.
        h["text"] = "\n".join((f"[{p['routeIds'][0]}] " if p.get("routeIds") else "")
                              + (f"{p['who']}: " if len(people) > 1 else "") + p["text"] for p in parts)[:4000]
        h["routeIds"] = [r for p in parts for r in p.get("routeIds") or ()]
        h["who"] = (", ".join(people) if len(people) <= 3 else f"{people[0]} and {len(people) - 1} others")[:80]
        h["kind"] = "question" if any(p.get("kind") == "question" for p in parts) else h.get("kind", "info")
        h["personIn"] = any(p.get("personIn") for p in parts)
        h["messages"] = len(parts)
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
                         ("sourceNotices", {}), ("person", {}), ("discovery", {}), ("slowDown", {}),
                         ("threadRoutes", {}), ("onCall", {}), ("settings", {})):
        if key not in state:
            state[key] = default
        elif not isinstance(state[key], type(default)):
            ctx.log(f"state.json field {key} was invalid; resetting that field")
            state[key] = default
    # The moment the Router was first switched on (its first check): what was said
    # before it is never handed off (#9). A setup from before this field gets it now.
    if not _timestamp(state.get("firstOn")):
        state["firstOn"] = now
    slow = state["slowDown"]

    def waiting(label):
        entry = slow.get(label)
        return isinstance(entry, dict) and _timestamp(entry.get("until")) > now

    project_filters = {}
    rows = _table(routing_path, ctx, project_filters)
    projects = ctx.projects()
    by_name = {str(p.get("name", "")).casefold(): p for p in projects}
    by_id = {str(p.get("id", "")): p for p in projects}
    # #439: each initiative's own Slack channel (its settings) is a routing row: the
    # channel is read as a watched one (in memory, never written to watchlist.json)
    # and all it says goes to that initiative, where the hub's P508 rule applies.
    settings = {}
    for c in _settings_channels(ctx):
        settings.setdefault(str(c["id"]), c)
    setting_rows = {r.channel: r for r in settings_rows(list(settings.values()))}
    watch_changed = _carry_settings(watch, state, settings, now)
    read_channels = [c for c in watch.get("channels", []) if isinstance(c, dict)]
    watched_ids = {str(c.get("id")) for c in read_channels}
    for cid, c in settings.items():
        if cid not in watched_ids:
            read_channels.append({"id": cid, "name": _channel_name(c), "workspace": str(c.get("workspace") or ""),
                                  "team": str(c.get("team") or ""), "since": c.get("since") or now})
    queries = []
    locations = {}
    channel_entries = {}
    query_meta = {}
    for channel in read_channels:
        if not isinstance(channel, dict) or not channel.get("id"):
            continue
        cid = str(channel["id"])
        label = f"channel:{cid}"
        locations[label] = str(channel.get("name") or cid)
        channel_entries[cid] = channel
        if waiting(label):
            continue        # Slack asked to slow down: the next read catches up from the same mark
        args = {"channel_id": cid, "limit": 100, "response_format": "detailed"}
        page = state["pages"].get(cid) or {}
        cursor = page.get("oldest") or state["lastTs"].get(cid) or channel.get("since") or now
        args["oldest"] = str(cursor)
        if page.get("cursor"):
            args["cursor"] = page["cursor"]
        queries.append(slack_reader.Query(label=label, kind="channel", args=args))
        query_meta[label] = {"kind": "channel", "source": cid, "oldest": str(cursor)}
    for label, query, name in _thread_queries(watch, now, state, waiting):
        queries.append(query)
        locations[label] = name
        channel_id = str(query.args["channel_id"])
        thread_entry = _thread_entry(watch, channel_id, str(query.args["message_ts"])) or {}
        channel_entries[channel_id] = next((
            c for c in read_channels
            if str(c.get("id")) == channel_id
            and (c.get("workspace") or c.get("team"))
        ), thread_entry)
        query_meta[label] = {"kind": "thread", "source": label, "oldest": str(query.args["message_ts"])}

    # Who the person is, and the threads they are in: a personIds entry in the watch
    # list wins; otherwise the signed-in user's id is looked up once and kept. Then
    # searches: their own recent messages (every hit's thread is followed), their
    # DMs and group DMs, and mentions of them and of their on-call groups anywhere.
    override = [str(x) for x in watch.get("personIds", []) if x] if isinstance(watch.get("personIds"), list) else []
    cached = str(state["person"].get("id") or "")
    person_ids = set(override or ([cached] if cached else []))
    disc = state["discovery"]
    no_tool, search_last, search_pages = _sub(disc, "noTool"), _sub(disc, "last"), _sub(disc, "pages")
    form_failed = _sub(disc, "formFailed")
    form = disc.get("form") if disc.get("form") in SEARCH_FORMS else SEARCH_FORMS[0]
    groups = _groups(watch)
    discovery, search_keys = [], {}
    active = set()
    if not person_ids:
        if _timestamp(no_tool.get("profile")) + 86400 <= now:
            discovery.append(slack_reader.Query(label="discover:profile", kind="profile", args={}))
    elif _timestamp(no_tool.get("search")) + 86400 <= now and all(
            _timestamp(form_failed.get(f)) + 86400 > now for f in SEARCH_FORMS):
        ctx.log("Known limit: Slack's search took its arguments in neither form; DMs and mentions are not "
                "read. Tried again a day after the last refusal.")
    elif _timestamp(no_tool.get("search")) + 86400 <= now:
        me = sorted(person_ids)
        plan = []           # (key, terms, filters, extra, purpose, id)
        for pid in me[:3]:
            plan.append((pid, [], [f"from:<@{pid}>"], {}, "own", pid))
        not_me = [f"-from:<@{pid}>" for pid in me[:3]]
        if watch.get("dms", "all") not in ("none", False, "off"):
            plan.append(("dms", [], ["is:dm"] + not_me, {"include_bots": False}, "dm", ""))
        if watch.get("mentions", True) is not False:
            for pid in me[:3]:
                # The bare id finds both forms a mention is stored in (#464).
                plan.append((f"mention:{pid}", [pid], not_me, {"include_bots": True}, "mention", pid))
        for gid in list(dict.fromkeys(g for g, *_ in groups if g))[:GROUPS_PER_CHECK]:
            plan.append((f"group:{gid}", [gid], not_me, {"include_bots": True}, "group", gid))
        for key, terms, filters, extra, purpose, ident in plan:
            label = f"discover:search:{key}"
            active.add(key)
            if waiting(label):
                continue
            page = search_pages.get(key) if isinstance(search_pages.get(key), dict) else {}
            # A search not made before starts now (as a new channel does); one the
            # person's own messages, 14 days back, to find the threads they are in.
            since = _timestamp(search_last.get(key)) or (now - FOLLOW if purpose == "own" else now)
            args = page.get("args") if isinstance(page.get("args"), dict) and page.get("form") == form else None
            if args is None:
                args = _search_args(form, terms, filters, since, extra)
                if purpose == "own" and page.get("query") and form == "query":
                    args["query"] = page["query"]       # a page round begun before this version
            else:
                args = dict(args)
            if page.get("cursor"):
                args["cursor"] = page["cursor"]
            query = slack_reader.Query(label=label, kind="search", args=args)
            discovery.append(query)
            search_keys[label] = (key, purpose, ident, since)
        for key in [k for k in list(search_last) + list(search_pages) if k not in active]:
            search_last.pop(key, None)      # a search no longer made (a group taken off the list)
            search_pages.pop(key, None)

    def slow_down_word():
        waits = [_timestamp(e.get("until")) for e in slow.values() if isinstance(e, dict) and _timestamp(e.get("until")) > now]
        return {"why": "Slack asked to slow down", "until": min(waits)} if waits else None

    if not queries and not discovery:
        if not state["pending"] and not state["pendingAsks"]:
            wait = slow_down_word()
            if wait:
                _save_state(state_path, state)
                return {"wait": wait}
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
    all_errors = dict(result.errors) if result else {}
    # Slack asked to slow down: that read waits 3 minutes, then 6, then up to 15. It is
    # not a failure of the source and makes no notice; the next read catches up.
    for label in [l for l, e in all_errors.items() if getattr(e, "code", "") == "ratelimited"]:
        before = slow.get(label) if isinstance(slow.get(label), dict) else {}
        step = next((i + 1 for i, w in enumerate(WAITS) if w == before.get("wait")), 0)
        wait = WAITS[min(step, len(WAITS) - 1)]
        slow[label] = {"until": now + wait, "wait": wait}
        ctx.log(f"{label}: Slack asked to slow down; read again at {_clock(now + wait)}")
        all_errors.pop(label)
    for label in (result.answers if result else {}):
        slow.pop(label, None)
    for label in [l for l, e in slow.items() if not isinstance(e, dict) or _timestamp(e.get("until")) + 3600 < now]:
        slow.pop(label, None)       # an hour after its wait, a source no longer read starts again at 3 minutes
    errors = {label: error for label, error in all_errors.items() if not label.startswith("discover:")}
    for label, error in errors.items():
        ctx.log(f"{label}: {error.code}: {error}")
        state["sourceFailures"][label] = int(state["sourceFailures"].get(label, 0) or 0) + 1
    asked_labels = [q.label for q in queries if q.label not in result.errors] if result else []
    if errors and len(errors) == len(queries):
        # Every source failed: the hub's Service down notice tells the person. The streaks
        # are kept, so a source still failing once the others recover is named at once.
        _save_state(state_path, state)
        raise RuntimeError("Slack read incomplete: " + ", ".join(errors))
    if result:
        if getattr(result, "retried", ""):
            ctx.log("Haiku garbled the search for the person's own messages; the second try worked")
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
    handled = set()
    failed_labels = set(errors)
    for label, error in errors.items():
        streak = state["sourceFailures"][label]
        if streak >= 3 and not state["sourceNotices"].get(label):
            service_notices.append(f"Slack Router cannot read {locations.get(label, label)} after {streak} checks ({error.code}). Check the watch list.")
            state["sourceNotices"][label] = True
    for label in asked_labels:
        state["sourceFailures"].pop(label, None)
        state["sourceNotices"].pop(label, None)

    names = {str(c.get("id")): str(c.get("name") or c.get("id")) for c in read_channels}

    def log_route(item, initiative, handed=False, **more):
        # A bot's message is logged only when it is handed on (or held for its
        # project): its hand-off carries the route id, so a reroute must find it.
        if (item["bot"] and not handed) or item["author_id"] in person_ids:
            return
        route_key = (item["channel_id"], item["ts"])
        if route_key in routed_keys:
            return
        routed_keys.add(route_key)
        # #9 (P46): the route id ties this line to the hand-off a PO sees (it carries the
        # id) and to the hub's later "posted" line (the PO chat and the message there).
        # The link and the thread let a reroute hand the message on without Slack.
        channel_id, ts = item["channel_id"], item["ts"]
        url = _message_url(channel_entries.get(channel_id, {"workspace": item.get("workspace", "")}),
                           channel_id, ts, item.get("root") or "")
        text = slack_reader.readable(item["text"])
        routed.append({"routeId": route_id(channel_id, ts), "ts": ts, "channel": channel_id,
                       "who": item["author"], "where": item["where"],
                       "text": text, "at": now, "initiative": initiative,
                       # The message as Slack wrote it (ids, links), when the readable one differs:
                       # the comparison with the old router routes this form (migrate.compare).
                       **({"routedText": item["text"]} if item["text"] != text else {}),
                       "url": url, **({"thread": item["root"]} if item.get("root") else {}), **more})

    def thread_route(channel_id, root):
        entry = _thread_entry(watch, channel_id, root) or {}
        if entry.get("project"):
            return {"initiative": entry["project"], "ts": entry.get("projectTs") or root}
        got = state["threadRoutes"].get(f"{channel_id}:{root}")
        return got if isinstance(got, dict) and got.get("initiative") else None

    def remember_route(channel_id, root, initiative, ts):
        nonlocal watch_changed
        if not root or thread_route(channel_id, root):
            return
        state["threadRoutes"][f"{channel_id}:{root}"] = {"initiative": initiative, "ts": ts, "at": now}
        entry = _thread_entry(watch, channel_id, root)
        if entry is not None:
            entry["project"], entry["projectTs"] = initiative, ts
            watch_changed = True

    def consider(item):
        """One message read from Slack: dropped, handed off, kept pending or queued to ask."""
        channel_id, ts = item["channel_id"], item["ts"]
        key = f"slack:{channel_id}:{ts}"
        if key in handled:
            return
        handled.add(key)
        if key in seen:
            seen[key] = now  # still being read: keep it in the dedupe history
            return
        if key in pending:
            return
        author_id, text, where = item["author_id"], item["text"], item["where"]
        root = item["root"]
        if channel_id in setting_rows:
            by_setting(item, key)
            return
        if author_id and author_id in person_ids:
            seen[key] = now     # the person's own messages are never routed
            return
        mention_groups = [g for g in groups if (g[0] and g[0] in text) or (g[1] and g[1].casefold() in text.casefold())]
        person_in = bool(item.get("personIn")) or any(pid in text for pid in person_ids) or any(
            state["onCall"].get(g[0], {}).get("member", g[3]) if g[0] else g[3] for g in mention_groups)
        follow_up = ""
        earlier = thread_route(channel_id, root) if root and root != ts else None
        titles, image, image_only = item.get("titles") or [], str(item.get("image") or ""), bool(item.get("imageOnly"))
        if image:
            text = f"{text}\n{image}".strip()      # #465: what the image shows is what routes it
        title_row = None
        if titles and not earlier:
            # #465: a bare PR or ticket link: its title decides the route.
            title_row, _ = _match("\n".join(titles), "", rows, item["author"], author_id, only=("text",))
        if earlier:
            # A followed thread keeps its project (the watch list's, else the one its
            # first routed message went to). Words in a reply, a link's title or an
            # Author row do not move it: a reply naming another project's ticket is
            # still part of this thread. Only a row whose Thread cell names this
            # thread, or an ignore row, decides otherwise; the project's Only
            # filters still apply below.
            row, how = _match(text, where, rows, item["author"], author_id, only=("thread",))
            if not row:
                ignores = [r for r in rows if str(r.initiative).casefold() == "ignore"]
                row, how = _match(text, where, ignores, item["author"], author_id)
        elif title_row:
            row, how = title_row, "title"
        elif image_only and not image:
            # An image nobody could open: routed by its thread or conversation only, never blind.
            row, how = _match("", where, rows, item["author"], author_id, only=("thread", "location"))
        else:
            row, how = _match(text, where, rows, item["author"], author_id)
        initiative = row.initiative if row else None
        kind = row.kind if row and row.kind else ""
        if earlier and not row:
            initiative = str(earlier["initiative"])
            follow_up = _clock(earlier.get("ts") or root)
        elif initiative and initiative.casefold() == "ignore":
            seen[key] = now
            log_route(item, "ignore", ignored=True, why="an ignore row in routing.md")
            return
        why = "" if image_only else _small_talk(text)
        if why:
            seen[key] = now
            log_route(item, "ignore", ignored=True, why=f"small talk: {why}")
            return
        if initiative is None:
            # Explicit on-call group mentions use the named initiative as a fallback route.
            initiative = next((g[2] for g in mention_groups if g[2]), None)
        kind = kind or ("question" if person_in else "info")
        target = by_id.get(initiative) or by_name.get(str(initiative).casefold())
        tname = str((target or {}).get("name") or initiative or "")
        url = _message_url(channel_entries.get(channel_id, {"workspace": item.get("workspace", "")}), channel_id, ts, root)
        names_of_files = ", ".join(str(f.get("name") or f.get("id") or "") for f in item.get("files") or [] if f)
        if image_only:
            shown = (f"(image, no text) It shows: {image}" if image else "image, no text") + (
                f" [{names_of_files}]" if names_of_files else "")
        else:
            shown = slack_reader.readable(text)
        rid = route_id(channel_id, ts)
        more = ({"title": " / ".join(titles)[:300]} if titles else {}) | (
            {"image": image[:300] or "not opened"} if image_only else {})

        def go():
            log_route(item, tname, handed=bool(target or initiative), kind=kind, personIn=person_in,
                      **({"projectId": target.get("id")} if target else {}), **more)
            if target:
                handoffs.append({
                    "to": target.get("id"), "who": item["author"], "where": where,
                    "url": url, "key": key, "text": shown[:4000], "kind": kind, "personIn": person_in,
                    **({"followUp": follow_up} if follow_up else {}), "thread": f"{channel_id}:{root or ts}",
                    "routeIds": [rid],
                })
                seen[key] = now
                remember_route(channel_id, root or ts, tname, ts)
            elif initiative:
                # Keep a configured route pending until its project exists.
                ctx.log(f"Route pending for project not on this hub: {initiative}")
                pending[key] = {
                    "key": key, "initiative": initiative, "who": item["author"],
                    "where": where, "text": shown[:4000], "channelId": channel_id,
                    "url": url, "attempts": 1, "at": now, "kind": kind, "personIn": person_in,
                    "routeId": rid,
                }
                remember_route(channel_id, root or ts, initiative, ts)
            elif item["bot"]:
                seen[key] = now
            else:
                if key not in asked and key not in pending_asks:
                    pending_asks[key] = {
                        "key": key, "who": item["author"], "where": where,
                        "text": shown[:280], "url": url, "kind": kind, "routeId": rid,
                    }

        def drop(why):
            # #465: the project or thread asked for less: dropped silently, logged with why.
            seen[key] = now
            log_route(item, tname, filtered=True, why=why, kind=kind, personIn=person_in, **more)
            remember_route(channel_id, root or ts, tname, ts)

        if not initiative:
            go()
            return
        fl = _sibling("filters")
        judged = f"{text}\n{' / '.join(titles)}".strip()
        need, dropped = [], ""
        for alts in (row.only if row else (), tuple(project_filters.get(tname.casefold(), ())) or tuple(
                project_filters.get(str(initiative).casefold(), ()))):
            if not alts:
                continue
            verdict, rules = fl.judge(alts, judged, item["author"], author_id)
            if verdict == "drop":
                dropped = dropped or "Only: " + fl.describe(alts)
            elif verdict == "rule":
                need.append(rules)
        if dropped:
            drop(dropped)
        elif need:
            rule_checks.append({"item": item, "text": judged, "groups": need, "go": go, "drop": drop})
        else:
            go()

    def by_setting(item, key):
        """#439: a message of an initiative's own channel goes to that initiative,
        whoever wrote it (the person's own posts too: the hub knows its own and
        shows them once, #434). Only an ignore row of routing.md stops it; no
        words, no Only column and no small-talk rule: what the hub shows of the
        channel is decided there (P508: other hubs' posts and the replies to them)."""
        row = setting_rows[item["channel_id"]]
        if not (item["author_id"] and item["author_id"] in person_ids):
            ignore_rows = [r for r in rows if str(r.initiative).casefold() == "ignore"]
            hit, _ = _match(item["text"], item["where"], ignore_rows, item["author"], item["author_id"])
            if hit:
                seen[key] = now
                log_route(item, "ignore", ignored=True, why="an ignore row in routing.md")
                return
        target = by_id.get(row.initiative)
        seen[key] = now
        if not target:
            ctx.log(f"A message of an initiative's channel was dropped: that initiative ({row.initiative}) "
                    "is no longer on this hub")
            return
        channel_id, ts, root = item["channel_id"], item["ts"], item["root"]
        log_route(item, str(target.get("name") or row.initiative), how="location", source="settings")
        slack = {"channel": channel_id, "ts": ts, "root": root if root and root != ts else "",
                 "author": item["author"], "authorId": item["author_id"], "bot": item["bot"],
                 "text": item.get("raw", item["text"])}
        for name in ("parentAuthor", "parentAuthorId", "parentText"):
            if item.get(name):
                slack[name] = item[name]
        handoffs.append({
            "to": target.get("id"), "who": item["author"], "where": item["where"],
            "url": _message_url(channel_entries.get(channel_id, {}), channel_id, ts, root),
            "key": key, "text": item["text"][:4000], "kind": "info", "personIn": False,
            "source": "settings", "slack": slack,
        })

    collected = []

    def fresh(item):
        key = f"slack:{item['channel_id']}:{item['ts']}"
        return key not in seen and key not in pending and not (item["author_id"] and item["author_id"] in person_ids)

    def prepare(batch):
        """#465: before routing, the titles of bare PR and ticket links and what an
        image with no text shows (lookup.py). At most one lookup run a check."""
        lk = _sibling("lookup")
        conf = watch.get("titles") if isinstance(watch.get("titles"), dict) else {}
        titles_on = conf.get("on", True) is not False
        repos = [str(r) for r in conf.get("repos") or [] if isinstance(r, str) and "/" in r][:5]
        gh_left = lk.GH_PER_CHECK
        jira_wanted, files_wanted = {}, {}
        for item in [i for i in batch if fresh(i) and i["channel_id"] not in setting_rows]:
            if _image_only(item):
                item["imageOnly"] = True
                ids = [str(f.get("id")) for f in item["files"] if f.get("id")]
                if ids and not lk.off(state, "files", now) and len(files_wanted) < lk.FILES_PER_CHECK:
                    files_wanted.setdefault(ids[0], item)
                continue
            if not titles_on or item["bot"]:
                continue
            for ref in lk.bare_refs(item["text"], repos):
                known, title = lk.cached(state, ref["ref"], now)
                if known:
                    if title:
                        item.setdefault("titles", []).append(title)
                    continue
                if ref["kind"] == "github":
                    if conf.get("github", True) is False or lk.off(state, "gh", now) or gh_left <= 0:
                        continue
                    gh_left -= 1
                    title, missing = lk.gh_title(ref["repo"], ref["number"])
                    if missing:
                        lk.set_off(state, "gh", now)
                        ctx.log("Known limit: no gh, or gh is not signed in: pull request titles are not looked up; "
                                "tried again in a day")
                        continue
                    lk.keep(state, ref["ref"], title, now)
                    if title:
                        item.setdefault("titles", []).append(title)
                elif conf.get("jira", True) is not False and not lk.off(state, "jira", now) \
                        and (ref["key"] in jira_wanted or len(jira_wanted) < lk.JIRA_PER_CHECK):
                    jira_wanted.setdefault(ref["key"], []).append((item, ref["ref"]))
        if not (jira_wanted or files_wanted):
            return
        got = None
        try:
            answer = ctx.model(lk.prompt(list(jira_wanted), list(files_wanted)), system=lk.SYSTEM, timeout=150,
                               extra_args=lk.run_args(prefix or slack_reader.DEFAULT_PREFIX,
                                                      str(conf.get("jiraPrefix") or lk.JIRA_PREFIX),
                                                      bool(jira_wanted), bool(files_wanted)),
                               purpose="lookup")
            got = lk.answer(answer)
            if got is None:
                ctx.log("The lookup run's answer could not be read; those messages route on their text")
        except Exception as error:      # a lookup never fails a check: the message routes as before
            ctx.log(f"The lookup run did not run ({error}); those messages route on their text")
        if got and jira_wanted and "jira" in got["missing"]:
            lk.set_off(state, "jira", now)
            ctx.log("Known limit: no Jira connector: ticket titles are not looked up; tried again in a day")
        if got and files_wanted and "files" in got["missing"]:
            lk.set_off(state, "files", now)
            ctx.log("Known limit: the Slack connector cannot open files: an image with no text routes by its "
                    "thread, else goes to the ask queue; tried again in a day")
        for key, wanting in jira_wanted.items():
            title = (got or {}).get("jira", {}).get(key, "")
            if not (got and "jira" in got["missing"]):
                lk.keep(state, wanting[0][1], title, now)       # a failed run: tried again in an hour
            for item, _ in wanting:
                if title:
                    item.setdefault("titles", []).append(title)
        for fid, item in files_wanted.items():
            shown = (got or {}).get("files", {}).get(fid, "")
            if shown:
                item["image"] = shown
        if got is not None:
            ctx.log(f"Lookup run: {len(jira_wanted)} ticket(s), {len(files_wanted)} file(s)")

    rule_checks = []

    def settle_rules():
        """#465: the routing rows' written rules, for every message of this check
        that needs one, in one cheap model run. A rule the run did not answer
        lets its message through (it is logged), as does a run that failed."""
        if not rule_checks:
            return
        fl = _sibling("filters")
        pairs = [(ci, gi, rule) for ci, c in enumerate(rule_checks) for gi, rules in enumerate(c["groups"])
                 for rule in rules]
        asked_pairs = pairs[:fl.MAX_CHECKS]
        got = None
        try:
            answer = ctx.model(fl.prompt([(rule_checks[ci]["text"], rule_checks[ci]["item"]["author"], rule)
                                          for ci, _, rule in asked_pairs]),
                               system=fl.SYSTEM, purpose="filter")
            got = fl.verdicts(answer, len(asked_pairs))
            if got is None:
                ctx.log("The routing rules' answer could not be read; the messages it was for go through")
        except Exception as error:
            ctx.log(f"The routing rules were not checked ({error}); the messages they were for go through")
        passed = set()
        for n, (ci, gi, _) in enumerate(pairs, 1):
            verdict = got.get(n) if got is not None and n <= len(asked_pairs) else None
            if verdict is None or verdict:
                passed.add((ci, gi))
        for ci, c in enumerate(rule_checks):
            if all((ci, gi) in passed for gi in range(len(c["groups"]))):
                c["go"]()
            else:
                c["drop"]("Only: " + " / ".join(r for rules in c["groups"] for r in rules))

    found_items = []
    for query in discovery:
        error = all_errors.get(query.label)
        answer = result.answers.get(query.label) if result else None
        key, purpose, ident, since = search_keys.get(query.label, ("", query.kind, "", now))
        if query.label in slow and query.label not in (result.answers if result else {}):
            continue        # waiting: its mark stays where it was
        if error is not None:
            if getattr(error, "code", "") == "no_tool":
                no_tool[query.kind] = now
                ctx.log("Known limit: the Slack connector has no " + (
                    "message search, so only threads the person starts on a watched channel are found, "
                    "and DMs and mentions elsewhere are not read"
                    if query.kind == "search" else
                    "profile lookup, so the person is not known; add personIds to the watch list") + ". Tried again in a day.")
            else:
                ctx.log(f"{query.label}: {getattr(error, 'code', 'error')}: {error}")
                if query.kind == "search" and _VALIDATION.search(str(getattr(error, "raw", "") or error)):
                    # The connector does not take this form of search: try the other one.
                    form_failed[form] = now
                    other = next(f for f in SEARCH_FORMS if f != form)
                    if disc.get("form", SEARCH_FORMS[0]) == form:
                        disc["form"] = other
                        ctx.log(f"Slack's search did not take its arguments as {form!r}; the next check asks as {other!r}")
                    search_pages.pop(key, None)
                elif query.kind == "search" and query.args.get("cursor"):
                    # A cursor Slack no longer takes: the round starts over; nothing was marked done.
                    search_pages.pop(key, None)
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
        form_failed.pop(form, None)
        hits = [h for h in answer.get("hits") or [] if isinstance(h, dict) and h.get("channel_id") and h.get("ts")]
        if purpose == "own":
            authors = {str(h.get("author_id")) for h in hits if h.get("author_id")}
            if authors and ident not in authors and not override:
                # The search for this id answered with someone else's messages: the id changed.
                ctx.log("The search no longer answers for the kept Slack id; it is looked up again")
                state["person"] = {}
                search_pages.pop(key, None)
                continue
        page = search_pages.get(key) if isinstance(search_pages.get(key), dict) else {}
        newest = max(_timestamp(page.get("newest")), since)
        for hit in hits:
            at = _timestamp(hit["ts"])
            if at <= since or at + FOLLOW < now:
                continue
            newest = max(newest, at)
            cid = str(hit["channel_id"])
            root = str(hit.get("thread_ts") or hit["ts"])
            text = slack_reader.words(hit.get("text"))
            author_id = str(hit.get("author_id") or "")
            if purpose == "own":
                label = f"thread:{cid}:{root}"
                new = _thread_entry(watch, cid, root) is None
                if _follow(watch, state, cid, root, names.get(cid, cid), at + FOLLOW, "search",
                           str(hit.get("workspace") or ""), person_in=True):
                    watch_changed = True
                if new and _thread_entry(watch, cid, root) is not None and label not in state["threadLast"]:
                    # A thread found through the person's own message is read from that
                    # message on, and never from before the Router was first switched on:
                    # the 14 days of the first search only find threads, their old
                    # messages are not handed off.
                    start = max(at, _timestamp(state["firstOn"]))
                    state["threadLast"][label] = f"{start:.6f}"
                continue
            if author_id in ("USLACKBOT", "USLACK") and purpose == "group":
                # Slackbot's "added to / removed from" a group: whether the person is in it.
                said = text.casefold()
                if "removed from" in said or "added to" in said:
                    state["onCall"][ident] = {"member": "added to" in said, "at": at}
                continue
            if purpose == "mention" and text and ident not in text:
                continue        # an answer that does not name the person: not a mention
            if purpose == "group" and text and ident not in text:
                continue
            if purpose == "dm" and not _dm_wanted(watch, hit):
                continue
            if not hit.get("has_text"):
                ctx.log(f"{query.label}: a search hit without its text ({cid} {hit['ts']}); its thread is read instead")
            is_dm = purpose == "dm" or cid.startswith("D") or str(hit.get("channel") or "").startswith("mpdm-")
            channel_name = str(hit.get("channel") or "")
            where = ("DM" if cid.startswith("D") else _group_dm_place(cid, channel_name)) if is_dm else (
                names.get(cid) or (channel_name if channel_name.startswith("#") or not channel_name else f"#{channel_name}")
                or cid)
            person_in = is_dm or purpose == "mention" or (purpose == "group" and state["onCall"].get(ident, {}).get(
                "member", next((g[3] for g in groups if g[0] == ident), True)))
            if not is_dm and (purpose in ("mention", "group") or not hit.get("has_text")):
                # A mention's thread is followed for 14 days, as one the person wrote in.
                label = f"thread:{cid}:{root}"
                new = _thread_entry(watch, cid, root) is None
                if _follow(watch, state, cid, root, where, at + FOLLOW, purpose,
                           str(hit.get("workspace") or ""), person_in=bool(person_in)):
                    watch_changed = True
                if new and hit.get("has_text"):
                    # What came before the mention is not news; what follows it is.
                    state["threadLast"][label] = max(str(hit["ts"]), str(state["threadLast"].get(label) or "0"),
                                                     key=_timestamp)
            if not hit.get("has_text"):
                continue
            found_items.append({
                "channel_id": cid, "ts": str(hit["ts"]), "root": str(hit.get("thread_ts") or ""),
                "author": str(hit.get("author") or "someone")[:80], "author_id": author_id,
                "bot": bool(hit.get("bot")), "text": text, "where": where, "personIn": bool(person_in),
                "workspace": str(hit.get("workspace") or ""),
                "files": [f for f in (hit.get("files") or ()) if isinstance(f, dict)],
            })
        if answer.get("next") and answer.get("more") is not False:
            # One page a check, however many there are: the mark moves only when all are read.
            search_pages[key] = {"cursor": str(answer["next"]), "newest": newest, "form": form,
                                 "args": {k: v for k, v in query.args.items() if k != "cursor"}}
        else:
            search_pages.pop(key, None)
            search_last[key] = newest
    for query in queries:
        if query.label in failed_labels or query.label in slow and query.label not in result.answers:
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
        channel_id = str(query.args.get("channel_id") or "")
        thread_root = str(query.args.get("message_ts") or "")
        entry = _thread_entry(watch, channel_id, thread_root) if query.kind == "thread" else None
        getters = [m.get if isinstance(m, dict) else (lambda name, default=None, m=m: getattr(m, name, default))
                   for m in messages]
        # A thread the person wrote in: anything in it is a question for them.
        thread_person_in = bool(entry and entry.get("personIn")) or (query.kind == "thread" and any(
            str(get("author_id") or get("authorId") or "") in person_ids for get in getters))
        parent = {}
        if query.kind == "thread" and channel_id in settings and isinstance(answer, dict) and answer.get("parent"):
            first = getters[0]
            parent = {"parentAuthor": str(first("author") or ""), "parentAuthorId": str(first("author_id") or ""),
                      "parentText": str(first("text") or "")[:RAW_MAX]}
        for get in getters:
            ts = str(get("ts") or "")
            if not ts:
                continue
            if not newest_ts or _timestamp(ts) > _timestamp(newest_ts):
                newest_ts = ts
            if query.kind == "thread" and _timestamp(ts) <= thread_done:
                continue
            where = locations.get(query.label, query.label)
            author_id = str(get("author_id") or get("authorId") or "")
            if channel_id in settings:
                # #439: an initiative's channel: each thread a hub began there is
                # followed (its replies are the other hubs' answers; a thread a
                # person or a bot began shows nowhere), a reply keeps it followed.
                top = str(get("thread_ts") or ts) == ts
                if query.kind == "channel" and top and _HUB_LINE.match(str(get("text") or "").replace("\r\n", "\n").lstrip("\n")):
                    if _follow(watch, state, channel_id, ts, where, _timestamp(ts) + FOLLOW, "settings",
                               str(settings[channel_id].get("workspace") or "")):
                        watch_changed = True
                elif query.kind == "thread" and entry is not None:
                    until = max(_timestamp(ts) + FOLLOW, _timestamp(entry.get("expiresAt")))
                    if until != _timestamp(entry.get("expiresAt")):
                        entry["expiresAt"] = until
                        state["threadExpiry"][f"thread:{channel_id}:{thread_root}"] = until
                        watch_changed = True
            elif query.kind == "channel" and author_id and author_id in person_ids:
                if _follow(watch, state, channel_id, ts, where, _timestamp(ts) + FOLLOW, "channel",
                           str(channel_entries.get(channel_id, {}).get("workspace") or ""), person_in=True):
                    watch_changed = True
            elif query.kind == "thread" and author_id and author_id in person_ids and entry is not None:
                until = max(_timestamp(ts) + FOLLOW, _timestamp(entry.get("expiresAt")))
                if until != _timestamp(entry.get("expiresAt")):
                    entry["expiresAt"] = until
                    state["threadExpiry"][f"thread:{channel_id}:{thread_root}"] = until
                    watch_changed = True
            root = thread_root or str(get("thread_ts") or "")
            collected.append({
                "channel_id": channel_id, "ts": ts, "root": root,
                "author": str(get("author") or "someone")[:80], "author_id": author_id,
                "bot": bool(get("bot", False)), "text": slack_reader.words(get("text")), "where": where,
                "personIn": thread_person_in or channel_id.startswith("D"),
                "files": [f for f in (get("files") or ()) if isinstance(f, dict)],
                **({"raw": str(get("text") or "")[:RAW_MAX], **parent} if channel_id in settings else {}),
            })

        page_answer = answer if isinstance(answer, dict) else {}
        next_cursor = str(page_answer.get("next") or "")
        more = page_answer.get("more")
        if more is None and len(messages) >= int(query.args.get("limit") or 100):
            more = True
        has_more = more is True or (bool(next_cursor) and more is not False)
        if query.kind == "channel":
            cid = str(query.args["channel_id"])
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
    batch = collected + sorted(found_items, key=lambda i: _timestamp(i["ts"]))
    prepare(batch)
    for item in batch:
        consider(item)
    settle_rules()

    remaining = []
    for item in pending.values():
        target = by_id.get(str(item.get("initiative", ""))) or by_name.get(str(item.get("initiative", "")).casefold())
        if target:
            handoffs.append({
                "to": target.get("id"), "who": item.get("who") or "someone",
                "where": item.get("where") or "Slack", "text": item.get("text") or "",
                "key": item.get("key"),
                "url": item.get("url") or "",
                "kind": item.get("kind") or "info", "personIn": bool(item.get("personIn")),
                **({"routeIds": [item["routeId"]]} if item.get("routeId") else {}),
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
    handoffs = _group_handoffs(handoffs)

    to_ask = list(pending_asks.items())[:5]
    for key, item in to_ask:
        asks.append(f"Unmatched Slack message from {item['who']} in {item['where']}"
                    + (" (the person is in it)" if item.get("kind") == "question" else "")
                    + f": {item['text']} {item['url']}"
                    + (f" (route {item['routeId']})" if item.get("routeId") else ""))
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
    state["threadRoutes"] = dict(sorted(
        ((k, v) for k, v in state["threadRoutes"].items() if isinstance(v, dict) and _recent(v.get("at"), cutoff)),
        key=lambda pair: _timestamp(pair[1].get("at")))[-5000:])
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
    wait = slow_down_word()
    if wait:
        response["wait"] = wait
    return response

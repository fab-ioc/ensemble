"""What the session list and the search read from an agent's transcript: one
definition, used by the hub's own readers (dashboard.py) and by the indexer
helper (indexer.py, #493), so the two can never disagree.

Pure: a line in, facts out. Each reader takes the lines one by one, so a
transcript that grew is read on from where the last look ended.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

# Claude Code (2.1.278, seen 2026-09-21) logs text pasted into it (what the hub
# types as a bracketed paste: every message of more than one line) wrapped as
# <pasted_content id="…">…</pasted_content id="…">, so the turn began with "<"
# and was dropped as Claude Code's own: the person's multi-line messages never
# showed in the chat.
_PASTED = re.compile(r'<pasted_content id="([^"]*)">\n?(.*?)\n?</pasted_content id="\1">', re.S)


def unwrap_pasted(text: str) -> str:
    return _PASTED.sub(lambda m: m.group(2), text) if "<pasted_content" in text else text


def extract_text(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        for x in c:
            if isinstance(x, dict) and x.get("type") == "text":
                return x.get("text", "")
    return None


def user_turn_of(d):
    """(timestamp, normalised text) when a transcript line's JSON is a real
    user message, else None. The one definition of "a user turn"."""
    if not isinstance(d, dict) or d.get("type") != "user" or d.get("isMeta"):
        return None
    msg = d.get("message")
    if not isinstance(msg, dict):
        return None
    text = unwrap_pasted(extract_text(msg.get("content")) or "")
    if not text:
        return None
    text = text.strip()
    if not text or text.startswith("<") or text.startswith("Caveat:"):
        return None
    return d.get("timestamp", ""), " ".join(text.split())


def user_turn(line: str):
    try:
        d = json.loads(line)
    except json.JSONDecodeError:
        return None
    return user_turn_of(d)


def turn_epoch(stamp) -> float:
    """A transcript turn's ISO timestamp as epoch seconds, 0 when unreadable."""
    if isinstance(stamp, (int, float)):
        return float(stamp)
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ---------- first and last words ----------

def words_take(st: list, t, max_len: int) -> None:
    """``st``: [_, first, last, count, …]; ``t``: a user turn."""
    text = t[1]
    snippet = text[:max_len] + ("…" if len(text) > max_len else "")
    st[3] += 1
    if not st[1]:
        st[1] = snippet
    st[2] = snippet


# ---------- cost ----------
#
# Anthropic doesn't publish a machine-readable pricing endpoint, so this table
# is a snapshot. If Anthropic changes their prices, edit the numbers below —
# the calculation is a straight (tokens / 1e6) * $-per-M multiply.
#
# Tuple is (input, output, cache_write, cache_read) in USD per million tokens.
# Match is by MODEL-ID PREFIX so version suffixes (…-20251001, …-4-7 vs -4-8)
# fall into the right bucket without an entry per revision.
#
# Ephemeral cache writes have a duration surcharge (5m vs 1h). We treat both
# as the 1h price since that's the conservative estimate; if a session hits
# only 5m cache the number will be slightly high.
MODEL_PRICING: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-4":   (15.0, 75.0, 18.75, 1.50),
    "claude-sonnet-5": ( 3.0, 15.0,  3.75, 0.30),
    "claude-sonnet-4": ( 3.0, 15.0,  3.75, 0.30),
    "claude-haiku-4":  ( 1.0,  5.0,  1.25, 0.10),
    "claude-fable-5":  ( 3.0, 15.0,  3.75, 0.30),  # assumed sonnet-tier
}


def pricing_for_model(model_id: str) -> tuple[float, float, float, float] | None:
    if not model_id:
        return None
    for prefix, prices in MODEL_PRICING.items():
        if model_id.startswith(prefix):
            return prices
    return None


class Cost:
    """A transcript's usage per model, and when it last said something."""

    def __init__(self, by_model: dict | None = None, said: str = "", seen=None):
        self.by_model: dict[str, dict[str, int]] = by_model or {}
        self.said = said
        # A single API response can appear as several `type: "assistant"` lines
        # (one per content block: text, tool_use, follow-up text). Every one of
        # those lines carries the SAME cumulative usage for the underlying
        # response — summing them all triples the total. Dedupe by requestId.
        self.seen = set() if seen is None else seen

    def take(self, d) -> None:
        if not isinstance(d, dict) or d.get("type") != "assistant":
            return
        msg = d.get("message")
        if not isinstance(msg, dict):
            return
        content = msg.get("content")
        if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "text" and str(b.get("text") or "").strip()
                for b in content):
            self.said = d.get("timestamp") or self.said
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            return
        rid = d.get("requestId") or ""
        if rid:
            if rid in self.seen:
                return
            self.seen.add(rid)
        bucket = self.by_model.setdefault(msg.get("model", "") or "unknown", {
            "input": 0, "output": 0, "cacheWrite": 0, "cacheRead": 0,
        })
        bucket["input"] += int(usage.get("input_tokens") or 0)
        bucket["output"] += int(usage.get("output_tokens") or 0)
        bucket["cacheWrite"] += int(usage.get("cache_creation_input_tokens") or 0)
        bucket["cacheRead"] += int(usage.get("cache_read_input_tokens") or 0)

    def result(self) -> dict:
        """{dollars, tokens, byModel}."""
        total_dollars = 0.0
        total_tokens = {"input": 0, "output": 0, "cacheWrite": 0, "cacheRead": 0}
        breakdown = {}
        for model_id, tokens in self.by_model.items():
            for k, v in tokens.items():
                total_tokens[k] += v
            prices = pricing_for_model(model_id)
            if prices:
                i, o, cw, cr = prices
                cost = (
                    tokens["input"] * i
                    + tokens["output"] * o
                    + tokens["cacheWrite"] * cw
                    + tokens["cacheRead"] * cr
                ) / 1_000_000.0
                total_dollars += cost
                breakdown[model_id] = {"dollars": round(cost, 4), "tokens": tokens}
            else:
                breakdown[model_id] = {"dollars": 0.0, "tokens": tokens, "unknownPricing": True}
        return {"dollars": round(total_dollars, 4), "tokens": total_tokens, "byModel": breakdown}

    def said_at(self) -> float:
        return turn_epoch(self.said) if self.said else 0.0


# ---------- Jira tickets ----------

class JiraUrls:
    """The Jira URLs the USER pasted in their turns. URL paste is an
    intentional act (you don't type 'https://...atlassian.net/browse/PTECH-X'
    by mistake), so this is deterministic rather than heuristic. Plain
    'PTECH-XXX' mentions in text are NOT counted. Tool results excluded."""

    def __init__(self, base: str, prefixes, found=()):
        self.prefixes = prefixes
        self.re = re.compile(re.escape(base) + r"/([A-Za-z][A-Za-z0-9]+-\d+)")
        self.found = set(found)

    def take(self, d) -> None:
        if not isinstance(d, dict) or d.get("type") != "user" or d.get("isMeta"):
            return
        msg = d.get("message")
        if not isinstance(msg, dict):
            return
        text = extract_text(msg.get("content"))
        if not text:
            return
        for m in self.re.finditer(text):
            tk = m.group(1).upper()
            if tk.split("-")[0] in self.prefixes:
                self.found.add(tk)


class JiraCreated:
    """The tickets the session itself CREATED: `createJiraIssue` (or similar)
    tool_use calls and the ticket key in the paired tool_result. Much more
    precise than any text/URL match — lookups don't trigger this."""

    KEY = re.compile(r'"key"\s*:\s*"([A-Z][A-Z0-9]+-\d+)"')

    def __init__(self, base: str, prefixes, found=(), calls=()):
        self.prefixes = prefixes
        self.res = ([re.compile(re.escape(base) + r"/([A-Za-z][A-Za-z0-9]+-\d+)")] if base else []) + [self.KEY]
        self.found = set(found)
        self.calls = set(calls)         # tool_use ids of create-issue calls

    def take(self, d) -> None:
        if not isinstance(d, dict) or d.get("type") not in ("user", "assistant") or d.get("isMeta"):
            return
        msg = d.get("message")
        if not isinstance(msg, dict):
            return
        content = msg.get("content")
        if not isinstance(content, list):
            return
        for c in content:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use":
                name = (c.get("name") or "").lower()
                # Matches createJiraIssue, mcp__*__createJiraIssue, etc.
                if "createjira" in name or "createissue" in name:
                    if c.get("id"):
                        self.calls.add(c["id"])
            elif c.get("type") == "tool_result":
                if c.get("tool_use_id") not in self.calls:
                    continue
                tc = c.get("content", "")
                blocks = []
                if isinstance(tc, str):
                    blocks.append(tc)
                elif isinstance(tc, list):
                    blocks += [b.get("text", "") or "" for b in tc if isinstance(b, dict) and b.get("type") == "text"]
                for block in blocks:
                    for rx in self.res:
                        for m in rx.finditer(block):
                            tk = m.group(1).upper()
                            if tk.split("-")[0] in self.prefixes:
                                self.found.add(tk)

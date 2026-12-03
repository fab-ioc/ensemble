"""Titles of bare PR and ticket links, and what an image shows (#465, gaps 7 and 10).

**Titles.** A message that is little more than a pull request or ticket link
or number (:func:`bare_refs`) has its title looked up before it is matched,
and the title decides the route. GitHub pull requests and issues are read with
the person's own ``gh`` (a bare number needs ``titles.repos`` in the watch
list); Jira issues through the person's Claude Jira connector, in the check's
one lookup run. Each is off when its tool is not there: no ``gh`` (or ``gh``
not signed in), no Jira connector (the run says so; asked again a day later).
A title is kept a day; a lookup that failed is tried again after an hour, and
the message routes on its text as before.

**Images.** A message with a file and no text has its file read in the same
lookup run, through the Slack connector's ``slack_read_file``, and a cheap
model says in a line what it shows; routing uses that line.

One lookup run a check at most (``ctx.model(purpose="lookup")``), and only
when there is something not yet known to look up there.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

DAY = 86400
MISS_S = 3600
GH_PER_CHECK = 5
JIRA_PER_CHECK = 10
FILES_PER_CHECK = 5
GH_TIMEOUT_S = 15
JIRA_PREFIX = "mcp__claude_ai_Atlassian__"
JIRA_TOOLS = ("getAccessibleAtlassianResources", "getJiraIssue", "searchJiraIssuesUsingJql")
JIRA_SERVER = "https://mcp.atlassian.com/*"
SLACK_SERVER = "https://mcp.slack.com/*"
FILE_TOOL = "slack_read_file"

_GH_URL = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues)/(\d+)[^\s>|]*", re.I)
_JIRA_URL = re.compile(r"https?://[\w.-]+/browse/([A-Z][A-Z0-9_]+-\d+)[^\s>|]*")
_JIRA_KEY = re.compile(r"(?<![\w/-])([A-Z][A-Z0-9_]{1,9}-\d{1,7})(?![\w-])")
_NUMBER = re.compile(r"(?<![\w/.-])#?(\d{2,7})(?![\w.-])")
_SLACK_LINK = re.compile(r"<(https?://[^>|]+)(?:\|[^>]*)?>")
_FILLER = {
    "can", "could", "would", "will", "you", "u", "pls", "plz", "please", "review", "reviews", "look", "looking",
    "at", "check", "this", "that", "these", "pr", "prs", "pull", "request", "ticket", "issue", "jira", "a", "an",
    "the", "on", "it", "quick", "when", "have", "time", "thoughts", "see", "take", "approve", "merge", "lgtm",
    "ptal", "here", "is", "for", "me", "thanks", "thx", "ty", "hey", "hi", "hello", "and", "or", "one", "of",
    "to", "do", "mind", "having", "give", "some", "eyes", "need", "needs", "your", "ok", "fyi", "via", "re",
    "any", "chance", "get", "got", "small", "tiny", "another", "also", "too", "again", "new", "updated", "up",
    "pinging", "ping", "bump", "gentle", "reminder", "please,", "sir", "folks", "team", "all", "if", "free",
}


def refs_in(text: str, repos=()) -> list:
    """The PR and ticket references in ``text``: [{"kind": github | jira, "ref", ...}]."""
    raw = _SLACK_LINK.sub(r" \1 ", str(text or ""))
    out, seen = [], set()

    def add(item):
        if item["ref"] not in seen:
            seen.add(item["ref"])
            out.append(item)

    for repo, n in _GH_URL.findall(raw):
        add({"kind": "github", "repo": repo, "number": int(n), "ref": f"github:{repo.casefold()}#{n}"})
    for key in _JIRA_URL.findall(raw):
        add({"kind": "jira", "key": key, "ref": f"jira:{key}"})
    rest = _JIRA_URL.sub(" ", _GH_URL.sub(" ", raw))
    rest = re.sub(r"https?://\S+", " ", rest)
    for key in _JIRA_KEY.findall(rest):
        add({"kind": "jira", "key": key, "ref": f"jira:{key}"})
    rest = _JIRA_KEY.sub(" ", rest)
    for n in _NUMBER.findall(re.sub(r"<[@!#][^>]*>", " ", rest)):
        for repo in repos or ():
            add({"kind": "github", "repo": str(repo), "number": int(n), "ref": f"github:{str(repo).casefold()}#{n}"})
    return out


def bare_refs(text: str, repos=()) -> list:
    """The references of a message that is little more than them, else []."""
    refs = refs_in(text, repos)
    if not refs:
        return []
    raw = _SLACK_LINK.sub(" ", str(text or ""))
    raw = re.sub(r"https?://\S+|<[@!#][^>]*>|:[a-z0-9_+'-]+:", " ", raw)
    raw = _JIRA_KEY.sub(" ", raw)
    raw = _NUMBER.sub(" ", raw)
    words = [w for w in re.findall(r"[a-z']+", raw.casefold()) if w not in _FILLER]
    return refs if len(words) <= 1 else []


def cached(state: dict, ref: str, now: float):
    """(known, title): a kept title ("" for a lookup that failed lately)."""
    got = (state.get("titles") or {}).get(ref)
    if not isinstance(got, dict):
        return False, ""
    age = now - float(got.get("at") or 0)
    if got.get("title") and age < DAY or not got.get("title") and age < MISS_S:
        return True, str(got.get("title") or "")
    return False, ""


def keep(state: dict, ref: str, title: str, now: float) -> None:
    titles = state.setdefault("titles", {})
    titles[ref] = {"title": str(title or "")[:300], "at": now}
    for k in [k for k, v in titles.items() if not isinstance(v, dict) or now - float(v.get("at") or 0) > DAY]:
        titles.pop(k, None)


def off(state: dict, tool: str, now: float) -> bool:
    """A tool found missing less than a day ago."""
    at = (state.get("lookupOff") or {}).get(tool)
    try:
        return at is not None and now - float(at) < DAY
    except (TypeError, ValueError):
        return False


def set_off(state: dict, tool: str, now: float) -> None:
    state.setdefault("lookupOff", {})[tool] = now


def gh_title(repo: str, number: int, *, run=subprocess.run, which=shutil.which):
    """(title or "", tool missing?). ``gh api`` answers for a pull request and an issue alike."""
    gh = which("gh")
    if not gh:
        return "", True
    try:
        p = run([gh, "api", f"repos/{repo}/issues/{int(number)}", "--jq", ".title"],
                capture_output=True, text=True, timeout=GH_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return "", False
    if p.returncode != 0:
        err = (p.stderr or "").casefold()
        return "", ("auth login" in err or "not logged" in err or "authentication" in err)
    return (p.stdout or "").strip().splitlines()[0][:300] if (p.stdout or "").strip() else "", False


# ---------- the one lookup run: Jira titles and images ----------

SYSTEM = ("You look things up for a script, read-only. Use only the tools you have. Never change anything. "
          "Answer with one JSON object and nothing else.")


def run_args(slack_prefix: str, jira_prefix: str = JIRA_PREFIX, want_jira=True, want_files=True) -> list:
    allowed = ([slack_prefix + FILE_TOOL] if want_files else []) + (
        [jira_prefix + t for t in JIRA_TOOLS] if want_jira else [])
    servers = ([{"serverUrl": SLACK_SERVER}] if want_files else []) + (
        [{"serverUrl": JIRA_SERVER}] if want_jira else [])
    return ["--settings", json.dumps({"allowedMcpServers": servers}), "--permission-mode", "dontAsk",
            "--max-turns", "8", "--allowedTools", ",".join(allowed)]


def prompt(keys, files) -> str:
    out = []
    if keys:
        out.append("For each Jira issue key, read the issue and give its summary (its title): " + ", ".join(keys) + ".")
    if files:
        out.append(f"For each Slack file id, open the file with {FILE_TOOL} and say in one short line what it "
                   "shows: the words on it that tell what it is about (a project, ticket, system, error or "
                   "question): " + ", ".join(files) + ".")
    out.append('Answer: {"jira": {"KEY-1": "title, or null if it could not be read"}, '
               '"files": {"F0123": "what it shows, or null"}, '
               '"missing": [list "jira" if you have no Jira tool, "files" if you have no file tool]}')
    return "\n".join(out)


def answer(text: str) -> dict | None:
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    clean = lambda d: {str(k): str(v)[:300] for k, v in (d or {}).items() if isinstance(v, str) and v.strip()} \
        if isinstance(d, dict) else {}
    missing = data.get("missing") if isinstance(data.get("missing"), list) else []
    return {"jira": clean(data.get("jira")), "files": clean(data.get("files")),
            "missing": {str(x).casefold() for x in missing}}

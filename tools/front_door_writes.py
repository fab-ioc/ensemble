"""The same writes to today's server and to the front door: the same answers, the same saved state (ED-503).

    PYTHON tools/front_door_writes.py [--snapshot ~/e265] [--rounds 1] [--control] [--out FILE.json]

PYTHON has the front door's packages (requirements-front-door.txt). Two hubs
(tools/perf_hub.py) run on two copies of one state: a small made-up one, or
with --snapshot a copy of the live state. One is today's server
(ENSEMBLE_FRONT_DOOR=0), the other the front door (=1). WRITES, a recording of
requests with their bodies, holds every kind of write
(request_kinds.py); each is sent to both hubs before the next one, --rounds
times over. A round makes a project and tasks of its own. Compared: status,
headers and body of each answer, and afterwards every saved file. The ids and
times a hub makes up are its own, so an id is compared by which one it is (the
third id both hubs answered) and a time by being a time. The times each server
took per kind are printed (p50, p95).

--control runs today's server on both sides: what differs then is not the
front door's doing. Exit 1 when anything differs.

Nothing leaves this program: on Linux it runs itself in bubblewrap (bwrap), with
no network and every folder but its own read only. Without bwrap it takes only
the made-up state. perf_hub.py starts no agents.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import request_kinds  # noqa: E402
from front_door_compare import ask, differs, flat, parts, pct  # noqa: E402

PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000" "1f15c4890000000d49444154789c6360000002000001"
    "0005fe02fea7354b0000000049454e44ae426082")).decode()


P256 = "BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU"        # a key a browser could send


def W(path, body=None, keep=None, method="POST", raw=None, who="page", until=None):
    """A write of the recording. <name> in its path or body is a name kept from an earlier answer; keep: {name:
    where in this answer}. who: page, agent (the task's token) or live (that of the chat whose agent runs).
    until: (name, value) of the answer to ask again for, of what runs on after an answer."""
    return {"path": path, "body": body, "keep": keep or {}, "method": method, "raw": raw, "who": who, "until": until}


def tool(name, who="agent", **arguments):
    return W("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": name, "arguments": arguments}}, who=who)


def card(what):
    """<n>: the same call within a minute gets the first one's answer, and posts nothing."""
    return tool("ensemble_ask", who="live", context="It is painted next, round <n>.", questions=[
        {"question": what, "options": [{"label": "Red"}, {"label": "Blue"}]}])


def look(room, keep):
    """Not a write: names for the ones after it."""
    return W(f"/api/room?id=<{room}>&n=50", keep=keep, method="GET")


ONE = [{"agent": "claude", "model": "", "role": "engineer"}]
CAP = {"id": "<cap>"}
LARGE = b"large   " * 400_000      # 3.2 MB

WRITES = [
    # projects
    W("/api/projects/new", {"name": "Replay <n>", "kind": "documents", "path": "<home>/EnsembleProjects/replay-<n>", "makeFolder": True},
      {"project": "project.id"}),
    W("/api/projects/new", {"name": "Second <n>", "kind": "code"}, {"second": "project.id"}),
    W("/api/projects/rename", {"projectId": "<project>", "name": "Renamed <n>"}),
    W("/api/projects/key", {"projectId": "<project>", "key": "R<n>"}),
    W("/api/projects/kind", {"projectId": "<project>", "kind": "documents"}),
    W("/api/projects/pins", {"projectId": "<project>", "pinned": True}),
    W("/api/projects/icon", {"projectId": "<project>", "name": "Renamed <n>", "dataUrl": "data:image/png;base64," + PNG}),
    W("/api/projects/digest", {"projectId": "<project>", "intervalMin": 0}),
    W("/api/projects/task-agent-tools", {"projectId": "<project>", "value": "own"}),
    W("/api/roadmap", {"projectId": "<project>", "text": "# Now\n\nThe replay, été 日本\n", "baseVersion": ""}),
    # tasks
    W("/api/room/new", {"title": "The PO <n>", "task": "", "projectId": "<project>", "agents": ONE, "start": False},
      {"po": "room.id"}),
    W("/api/projects/po", {"projectId": "<project>", "roomId": "<po>"}),
    W("/api/room/new", {"title": "A task <n>", "task": "Do it.", "projectId": "<project>", "agents": ONE,
                        "start": False, "priority": 2}, {"task": "room.id", "who": "room.participants.0.identity"}),
    W("/api/room/new", {"title": "Loose <n>", "task": "x", "agents": ONE, "start": False}, {"loose": "room.id"}),
    W("/api/room/new", {"title": "", "task": "", "projectId": "none", "agents": []}),
    W("/api/projects/assign", {"sessionId": "<loose>", "projectId": "<second>"}),
    W("/api/room/create", {"title": "Pair <n>", "members": [{"identity": "a", "agent": "claude"},
                                                            {"identity": "b", "agent": "claude"}]}, {"pair": "room.id"}),
    W("/api/room/roles", {"roomId": "<pair>", "roles": {"a": "engineer"}}),
    W("/api/room/agents", {"roomId": "<task>", "agents": [{"identity": "<who>", "agent": "claude", "model": "",
                                                          "role": "engineer"}]}),
    W("/api/room/priority", {"roomId": "<task>", "priority": "high"}),
    W("/api/room/keep-agents", {"roomId": "<task>", "on": True}),
    W("/api/room/workflow", {"roomId": "<task>", "workflow": "todo"}),
    W("/api/room/status", {"roomId": "<task>", "status": "active"}),
    # what an agent says, its cards, and the answers
    tool("chat_send", message="Hello from the task: <b>&</b> été 日本", to="user"),
    card("Which colour is the door?"),
    card("When does the shop open tomorrow?"),
    card("Who pays for the paint?"),
    look("task", {"m0": "messages.-1.id"}),
    look("live", {"m1": "messages.asking.-3.id", "m2": "messages.asking.-2.id", "m3": "messages.asking.-1.id"}),
    W("/api/room/ask", {"roomId": "<live>", "mid": "<m1>", "n": 0, "option": "Red"}),
    W("/api/room/ask/undo", {"roomId": "<live>", "mid": "<m1>", "n": 0}),
    W("/api/room/ask/close", {"roomId": "<live>", "mid": "<m2>", "n": 0}),
    W("/api/room/ask/reopen", {"roomId": "<live>", "mid": "<m2>", "n": 0}),
    W("/api/room/ask/close-many", {"items": [{"roomId": "<live>", "mid": "<m2>", "n": 0},
                                             {"roomId": "<live>", "mid": "<m3>", "n": 0}], "quiet": True}, {"batch": "batch"}),
    W("/api/room/ask/reopen-many", {"batch": "<batch>", "items": [{"roomId": "<live>", "mid": "<m3>", "n": 0}]}),
    W("/api/room/say", {"roomId": "<task>", "text": "One thing: é日本"}),
    W("/api/room/say", {"roomId": "<live>", "text": "First thread\n\nmore of it"}),
    W("/api/room/say", {"roomId": "<live>", "text": "Second"}),
    tool("chat_send", who="live", message="An answer of the PO", to="user"),
    W("/api/room/notify", {"roomId": "<live>", "sender": "build", "text": "The build is done"}),
    W("/api/room/attachment?room=<task>&name=note.txt", raw=b"some text\n" * 4000),
    W("/api/room/points", {"roomId": "<task>", "id": "P1", "action": "drop"}),
    W("/api/room/points", {"roomId": "<task>", "id": "P1", "action": "reopen"}),
    W("/api/room/points/seen", {"roomId": "<task>", "mids": ["<m0>"], "ids": ["P1"], "how": "screen"}),
    W("/api/room/points/decisions", {"roomId": "<task>", "action": "clear"}),
    W("/api/room/topics", {"roomId": "<live>"}),
    W("/api/room/thread/suggest?id=<live>&mid=<session>:2", keep={"offered": "items.0.id"}, method="GET"),
    W("/api/room/thread/make", {"roomId": "<live>", "mid": "<session>:2", "ids": ["<offered>"], "title": "Made"}, {"thread": "thread"}),
    W("/api/room/thread/name", {"roomId": "<live>", "thread": "<thread>", "name": "Plan"}),
    W("/api/room/thread/seen", {"roomId": "<live>", "thread": "<thread>"}),
    W("/api/room/threads", {"roomId": "<live>", "action": "archive", "threads": ["<thread>"]}),
    W("/api/room/threads", {"roomId": "<live>", "action": "restore", "threads": ["<thread>"]}),
    W("/api/room/thread/unmake", {"roomId": "<live>", "thread": "<thread>"}),
    W("/api/attention/seen", {"roomId": "<task>", "ts": 1}),
    W("/api/attention/done", {"roomId": "<task>"}),
    W("/api/attention/undo", {"restore": {"<task>": {"dealtAt": 0, "seenAt": 0}}}),
    # an agent's terminal: a stand-in in the one chat, none in the task
    W("/api/room/interrupt", {"roomId": "<task>", "identity": "<who>"}),
    W("/api/room/interrupt", {"roomId": "<live>", "identity": "claude"}),
    W("/api/room/command", {"roomId": "<task>", "text": "/compact", "identity": "<who>", "key": "k<n>"}),
    W("/api/room/command", {"roomId": "<live>", "text": "/compact", "identity": "claude", "key": "k<n>"}),
    W("/api/room/command-menu", {"roomId": "<task>", "ptyId": "none", "open": True}),
    W("/api/room/command-output", {"roomId": "<task>", "key": "k<n>", "text": "out"}),
    W("/api/agent/hook", {"room": "<task>", "identity": "<who>", "ptyId": "none", "at": 1,
                          "event": {"hook_event_name": "Stop"}}),
    W("/api/room/resume", {"roomId": "none"}),
    W("/api/room/resume", {"roomId": "<live>", "key": "s<n>", "text": "A send of the page: é日本"}),
    W("/api/po/switch", {"projectId": "<project>", "agent": "none", "confirm": True}),
    W("/api/digest/check", {"projectId": "<second>"}),
    W("/api/rotation/check", {"projectId": "<project>"}),
    # files of the project
    W("/api/files/mkdir", {"project": "<project>", "path": "notes"}),
    W("/api/files/upload?project=<project>&path=notes/a%20b.bin", raw=bytes(range(256)) * 1200),
    W("/api/files/upload?project=<project>&path=../out.txt", raw=b"no"),
    # refused while most of the body is still to come (dashboard.BODY_DRAIN_MAX)
    W("/api/files/upload?project=<project>&path=notes/a%20b.bin", raw=LARGE),
    W("/api/files/upload?project=none&path=a.bin", raw=LARGE),
    W("/api/room/attachment?room=room-none&name=a.bin", raw=LARGE),
    W("/api/projects/icon", raw=LARGE),
    W("/api/files/move", {"project": "<project>", "from": "notes/a b.bin", "to": "notes/c.bin", "overwrite": False}),
    W("/api/files/mkdir", {"project": "<project>", "path": "gone"}),
    W("/api/files/delete", {"project": "<project>", "path": "gone"}),
    W("/api/history/snapshot", {"projectId": "<project>"}),
    W("/api/history/restore", {"projectId": "<project>", "rev": "none", "path": "notes/c.bin"}),
    W("/api/checkpoints/restore", {"room": "<task>", "n": 1}),
    # captures
    W("/api/captures/start", {"name": "Talk <n>", "project": "<project>", "type": "video/webm"}, {"cap": "capture.id"}),
    W("/api/captures/piece?id=<cap>&n=0", raw=b"\x1a\x45\xdf\xa3" + bytes(50000)),
    W("/api/captures/piece?id=<cap>&n=1", raw=bytes(range(256)) * 100),
    W("/api/captures/finish", {**CAP, "pieces": 2, "length": 3}),
    W("/api/captures/change", {**CAP, "name": "Talk again"}),
    W("/api/captures/read", CAP),
    W("/api/captures/page", {**CAP, "to": "<po>", "project": "<project>"}),
    W("/api/captures/delete", {**CAP, "what": "video"}),
    W("/api/captures/delete", {**CAP, "what": "all"}),
    W("/api/captures/tools", {"do": "cancel"}),
    # the hub's own lists and settings
    W("/api/settings", {"projectNoun": "initiative"}, method="PUT"),
    W("/api/settings", {"nothing-like-it": 1}, method="PUT"),
    W("/api/label/ses-<n>", {"label": "Work é"}, method="PUT"),
    W("/api/label/ses-<n>", method="DELETE"),
    W("/api/label/ses-<n>/auto"),
    W("/api/jira-links/ses-<n>", {"add": "ED-12"}, method="PUT"),
    W("/api/archived", {"sessionId": "ses-<n>", "archived": True}),
    W("/api/favorite-themes", {"theme": "Theme <n>", "favorite": True}),
    W("/api/chat-scheme", {"cwd": "<home>", "on": True}),
    W("/api/theme", {"cwd": "<home>", "theme": "none"}),
    W("/api/page-log", {"what": "page", "msg": "a line"}),
    W("/api/notify/subscribe", {"endpoint": "https://fcm.googleapis.com/fcm/send/<n>", "label": "Phone", "subscription": {
        "endpoint": "https://fcm.googleapis.com/fcm/send/<n>", "keys": {"p256dh": P256, "auth": "A" * 22}}}),
    W("/api/notify/seen", {"endpoint": "https://fcm.googleapis.com/fcm/send/<n>", "front": True}),
    W("/api/notify/remove", {"endpoint": "https://fcm.googleapis.com/fcm/send/none", "id": "none"}),
    W("/api/notify/test", {"endpoint": "https://fcm.googleapis.com/fcm/send/none"}),
    W("/api/notify/unsubscribe", {"endpoint": "https://fcm.googleapis.com/fcm/send/<n>"}),
    W("/api/move-check", {"repair": False}),
    W("/api/claude-retention/keep"),
    # a tidy-up: nothing here may start one (it asks the models), and none may empty an archive, so those three name no project
    W("/api/tidy/prepare", {"projectId": "none"}),
    W("/api/tidy/undo", {"projectId": "none"}),
    W("/api/tidy/empty", {"projectId": "none"}),
    W("/api/tidy/cancel", {"projectId": "<project>"}),
    W("/api/tidy/decide", {"projectId": "<project>", "seen": "x", "rel": "a.md", "action": "keep"}),
    W("/api/tidy/answer", {"projectId": "<project>", "seen": "x", "n": 0, "text": "Yes"}),
    W("/api/tidy/approve", {"projectId": "<project>", "seen": "x"}),
    W("/api/tidy/restore", {"projectId": "<project>", "run": "x", "rel": "a.md"}),
    W("/api/tidy/discard", {"projectId": "<project>"}),
    W("/api/tidy/later", {"projectId": "<project>"}),
    W("/api/prune/scan", {"days": 3650, "groups": None}),
    W("/api/prune", method="GET", until=("running", "")),
    W("/api/prune/run", {"ids": [], "actions": {}}),
    W("/api/prune/cancel"),
    W("/api/database", {"do": "check"}),
    # what reaches a program, the network or a service: asked so that it is refused
    W("/api/send", {"pid": 0, "text": "hi", "submit": True}),
    W("/api/focus", {"pid": "none"}),
    W("/api/close", {"pid": "none"}),
    W("/api/open", {"sessionId": "", "cwd": "none"}),
    W("/api/open-path", {"path": ""}),
    W("/api/new", {"description": "", "agent": "none"}),
    W("/api/folder/pick", {"start": "relative"}),
    W("/api/session/adopt", {"sessionId": "", "agent": "none"}),
    W("/api/session/ses-none", method="DELETE"),
    W("/api/iterm/consolidate"),
    W("/api/iterm/split-live"),
    W("/api/projects/icon-gen", {"projectId": "none"}),
    W("/api/projects/slack-channel", {"projectId": "<project>", "channel": "?"}),
    W("/api/projects/po-from-session", {"projectId": "none", "sessionId": "none"}),
    W("/api/projects/po-from-session/files", {"projectId": "<project>", "sessionId": "none"}),
    W("/api/slack/join", {"channel": "?"}),
    W("/api/slack/join-again", {"id": "none"}),
    W("/api/slack/join-cancel", {"id": "none"}),
    W("/api/slack/join-answer", {"projectId": "<project>", "req": "none", "verdict": "decline"}),
    W("/api/slack/leave", {"projectId": "<second>"}),
    W("/api/slack/resume", {"projectId": "<second>"}),
    W("/api/slack/share", {"projectId": "<second>", "path": "none"}),
    W("/api/services/check-now", {"name": "none"}),
    W("/api/services/switch", {"name": "none", "on": False}),
    W("/api/services/action", {"name": "none", "action": "none"}),
    W("/api/backup/now", method="PUT"),
    *[W("/api/restart/" + x, {"lease": "none"}) for x in (
        "snapshot", "restore", "prepare", "host-stop", "external-drain", "external-cancel", "typing-check")],
    W("/api/restart/drain", {"action": "cancel"}),
    # an agent without the right to: refused before anything is started
    W("/api/restart", {"reason": "replay"}, who="agent"),
    W("/api/restart", {"when": "now"}, who="agent"),
    W("/api/update", {"reason": "replay"}, who="agent"),
    W("/api/update-skip", {"skip": True}, who="agent"),
    W("/api/app/autostart", {"enabled": True}, who="agent"),
    W("/api/pty/create", {"cwd": "/none/such", "agent": "none"}),
    W("/api/pty/input", {"id": "none", "data": "x"}),
    W("/api/pty/resize", {"id": "none", "cols": 100, "rows": 30}),
    W("/api/pty/kill", {"id": "none"}),
    W("/api/feedback/preview", {"title": "", "description": "x"}),
    W("/api/feedback/preview", raw=b"not json"),
    W("/api/feedback/send", {"id": "none"}),
    # bodies and callers that are refused
    W("/api/room/say", raw=b"not json"),
    W("/api/room/say", {"roomId": "none", "text": "x"}),
    W("/api/settings", raw=b"[1]", method="PUT"),
    W("/api/room/command", {"roomId": "<task>", "text": "/compact"}, who="agent"),
    W("/api/captures/start", {"name": "x"}, who="agent"),
    W("/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, who="agent"),
    W("/mcp", raw=b"{", who="agent"),
    W("/mcp", method="DELETE"),
    # and the end of the round's things
    W("/api/room/close", {"roomId": "<pair>"}),
    W("/api/room/delete", {"roomId": "<pair>"}),
    W("/api/room/dismiss", {"roomId": "<loose>"}),
    W("/api/room/workflow", {"roomId": "<task>", "workflow": "done"}),
    W("/api/projects/close", {"projectId": "<second>", "check": True}),
    W("/api/projects/close", {"projectId": "<second>"}),
    W("/api/projects/delete", {"projectId": "none"}),
    # no card stays open: a question still open is not posted again in the next round, and `look` would find none
    W("/api/room/ask/close-many", {"items": [{"roomId": "<live>", "mid": "<m1>", "n": 0},
                                             {"roomId": "<live>", "mid": "<m3>", "n": 0}], "quiet": True}),
]


def kind_of(w: dict) -> str:
    """The write's line of request_kinds.KINDS: its method and address."""
    path = w["path"].split("?")[0]
    return next((f"{m} {p}" for m, p, _, _ in request_kinds.KINDS if m == w["method"]
                 and (p == path or p.endswith("*") and path.startswith(p[:-1]))), f"{w['method']} {path}")


def not_replayed() -> set:
    """The kinds of write WRITES has none of."""
    return {f"{m} {p}" for m, p, kind, _ in request_kinds.KINDS
            if kind == request_kinds.WRITE} - {kind_of(w) for w in WRITES}


# --- the two states ----------------------------------------------------------
SETTINGS = {"experimental": True, "setupWizardDone": True, "backupRemote": ""}


LIVE = "room-00000bee"      # the chat of a PO whose agent runs (perf_hub's stand-in)
SESSION = "5e550000-0503-4503-8503-000000000503"     # its session, which the chat's threads are read from


def seed(home: Path) -> None:
    """A project with its PO's chat, in a state that has others or none."""
    state = home / ".ensemble"
    (home / "demo").mkdir()
    (home / "demo" / "README.md").write_text("demo\n", encoding="utf-8")
    f = state / "projects.json"
    had = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    f.write_text(json.dumps([*had, {"id": "proj-replay", "name": "Replay demo", "path": str(home / "demo"),
                                    "isGit": False, "createdAt": 5}]), encoding="utf-8")
    own = home / "EnsembleProjects" / "Replay demo"
    own.mkdir(parents=True)
    (own / "project.json").write_text(json.dumps({"id": "proj-replay", "name": "Replay demo", "code": str(home / "demo"),
                                                  "createdAt": 5, "key": "RD", "poRoomId": LIVE}), encoding="utf-8")
    (state / "rooms" / f"{LIVE}.json").write_text(json.dumps({
        "id": LIVE, "no": 9001, "title": "Bicycle", "spec": "", "projectId": "proj-replay", "createdAt": 5, "updatedAt": 5,
        "mode": "solo", "status": "active", "hopCount": 0, "maxHops": 24, "waitingFor": "",
        "tokens": {"replay-token": "claude"}, "participants": [
            {"identity": "claude", "kind": "agent", "agent": "claude", "role": "ProductOwner",
             "sessionId": SESSION},
            {"identity": "user", "kind": "human"}],
        "messages": [{"id": "m1", "ts": 100, "from": "user", "to": "claude", "text": "the brakes squeal"}]}),
        encoding="utf-8")
    cwd = str(home / "demo")
    turns = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", cwd) / f"{SESSION}.jsonl"
    turns.parent.mkdir(parents=True)
    at = time.strftime("%Y-%m-%dT%H:%M:", time.gmtime(time.time() - 600))
    turns.write_text("".join(json.dumps({
        "type": role, "timestamp": f"{at}{n:02}.000Z", "sessionId": SESSION, "cwd": cwd, "uuid": f"{SESSION[:-2]}{n:02}",
        "message": {"role": role, "content": text if role == "user" else [{"type": "text", "text": text}]}}) + "\n"
        for n, (role, text) in enumerate([("user", "Paint the door"), ("assistant", "It is painted."),
                                          ("user", "And the window?"), ("assistant", "Tomorrow.")], 1)), encoding="utf-8")


def made_up(home: Path) -> None:
    (home / ".ensemble" / "rooms").mkdir(parents=True)
    (home / ".ensemble" / "settings.json").write_text(json.dumps(SETTINGS), encoding="utf-8")
    (home / ".snapshot").write_text("made up", encoding="utf-8")
    seed(home)


def of_snapshot(snap: Path, home: Path) -> None:
    """A copy of the live state's copy, without what could reach outside; the transcripts are left out."""
    shutil.copytree(snap / ".ensemble", home / ".ensemble", ignore=lambda d, names: [
        n for n in names if n in ("slack", "logs", "cache", "attachments", "file-history") or n.startswith(("notify", "push"))]
        if Path(d) == snap / ".ensemble" else [])
    f = home / ".ensemble" / "settings.json"
    f.write_text(json.dumps({**json.loads(f.read_text(encoding="utf-8")), **SETTINGS}), encoding="utf-8")
    shutil.copy(snap / ".snapshot", home / ".snapshot")
    seed(home)


class Hub:
    def __init__(self, home: Path, out: Path, door: str):
        with closing(socket.socket()) as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.home, self.names, self.ids, self.sent_at, self.busy = home, {}, {}, [], 0
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("ENSEMBLE_", "DISPLAY", "WAYLAND", "DBUS", "SLACK"))}
        env.update(ENSEMBLE_FRONT_DOOR=door, ENSEMBLE_BIND="127.0.0.1", ENSEMBLE_FOLDER_PICKER="none",
                   ENSEMBLE_TEST_HOME=str(home), PYTHONIOENCODING="utf-8")
        out.mkdir()
        self.log = out / "hub.log"
        with open(self.log, "wb") as log:
            self.process = subprocess.Popen(
                [sys.executable, str(ROOT / "tools" / "perf_hub.py"), "--home", str(home), "--port", str(self.port),
                 "--out", str(out), "--live", LIVE, "--backup"], stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, cwd=str(ROOT))

    def said(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def ready(self, door: bool) -> None:
        end = time.monotonic() + 180
        while "perf_hub: ready" not in self.said():
            if self.process.poll() is not None or time.monotonic() > end:
                raise SystemExit("a hub did not start:\n" + self.said()[-3000:])
            time.sleep(0.1)
        if door != ("[front door] on: " in self.said()):
            raise SystemExit("the hub does not run the server it was asked for:\n" + self.said()[-3000:])
        got = ask(self.port, "GET", "/", {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"})
        self.cookie = got[1].get("set-cookie", "").split(";")[0]
        self.conn = HTTPConnection("127.0.0.1", self.port, timeout=120)

    def stop(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def fill(self, x, as_url=False):
        if isinstance(x, dict):
            return {self.fill(k): self.fill(v) for k, v in x.items()}
        if isinstance(x, list):
            return [self.fill(v) for v in x]
        if not isinstance(x, str):
            return x
        value = (lambda v: quote(v, safe="")) if as_url else str
        return re.sub(r"<([a-z]\w*)>", lambda m: value(str(self.names.get(m[1], m[0]))), x)

    def token(self, room: str) -> str:
        f = self.home / ".ensemble" / "rooms" / f"{self.names.get(room)}.json"
        return next(iter(json.loads(f.read_text(encoding="utf-8")).get("tokens") or {}), "none")

    def send(self, w: dict, end: float = 0):
        """(the answer, the seconds it took)"""
        headers = {"Content-Type": "application/json"}
        if w["who"] == "page":
            headers.update({"Cookie": self.cookie, "Origin": f"http://127.0.0.1:{self.port}"})
        else:
            headers["Authorization"] = "Bearer " + self.token({"agent": "task"}.get(w["who"], w["who"]))
        body = w["raw"] if w["raw"] is not None else \
            None if w["body"] is None else json.dumps(self.fill(w["body"])).encode()
        path = self.fill(w["path"], as_url=True)
        t = time.perf_counter()
        try:
            answer = ask(self.port, w["method"], path, headers, body, self.conn)
        except OSError as e:
            raise SystemExit(f"{self.home}: {w['method']} {path}: {e!r}") from e
        took = time.perf_counter() - t
        if w["until"] and json.loads(answer[2]).get(w["until"][0]) != w["until"][1]:
            if time.monotonic() > (end or time.monotonic() + 60):
                raise SystemExit(f"{w['path']} is still not {w['until']}: {answer[2][:600]!r}")
            time.sleep(0.05)
            return self.send(w, end or time.monotonic() + 60)
        # The hub types in the background too, and refuses a command meanwhile, asking to try again: on either
        # server, by chance. Done as it asks, or one side would be a message short from then on.
        if answer[0] == 409 and json.loads(answer[2] or b"{}").get("cause") == "busy":
            if time.monotonic() > (end or time.monotonic() + 60):
                raise SystemExit(f"{w['path']} is still busy: {answer[2][:600]!r}")
            self.busy += 1
            time.sleep(0.05)
            return self.send(w, end or time.monotonic() + 60)
        if answer[0] >= 400:        # today's server may hang up after a refusal, and does not say so
            self.conn.close()
        for name, where in w["keep"].items():
            x = json.loads(answer[2] or b"null")
            try:
                for k in where.split("."):
                    x = [m for m in x if m.get("asks")] if k == "asking" else x[int(k)] if isinstance(x, list) else x[k]
            except (KeyError, IndexError, TypeError):
                raise SystemExit(f"{w['path']} has no {where}: {answer[0]} {answer[2][:600]!r}")
            self.names[name] = str(x)
        return answer, took

    # What a hub makes up: an id is named by when it was first seen, a time by being one.
    ID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
                    r"|(?<![0-9A-Za-z])[0-9a-f]{40}(?![0-9A-Za-z])|(?<![0-9A-Za-z])[0-9a-f]{32}(?![0-9A-Za-z])"
                    r"|(?<![0-9A-Za-z])[0-9a-f]{8,24}(?![0-9A-Za-z])"
                    r"|(?<=ensemble_captures_PORT=)[\w-]{43}(?=;)")
    WHEN = re.compile(r"\b20\d\d-\d\d-\d\d[T ]\d\d[:.]\d\d([:.]\d\d)?([.,]\d+)?(Z|[+-]\d\d:?\d\d)?")

    def plain(self, x):
        if isinstance(x, dict):
            return {self.plain(k): self.plain(v) for k, v in x.items()}
        if isinstance(x, list):
            return [self.plain(v) for v in x]
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            now = time.time()
            for unit in (1, 1e3, 1e9):
                if abs(x / unit - now) < 86400:
                    return "TIME"
            return x
        if not isinstance(x, str):
            return x
        x = x.replace(str(self.home), "HOME").replace(str(self.home).replace("/", "-"), "HOME")
        x = re.sub(rf"\b{self.port}\b", "PORT", x)
        x = self.WHEN.sub("TIME", x)
        x = re.sub(r":\d+:1[789]\d{17}\b", ":SIZE:TIME", x)       # a chat's file: its size is that of the times in it
        x = re.sub(rf"\b(ensemble_\w+_){self.port}=", r"\1PORT=", x)
        x = re.sub(r"\b1[789]\d{8}(\d{3}|\.\d+)?\b", "TIME", x)
        for token, name in self.tokens().items():
            x = x.replace(token, name)
        return self.ID.sub(lambda m: self.ids.setdefault(m[0], f"id{len(self.ids)}"), x)

    def tokens(self) -> dict:
        return self.secrets if hasattr(self, "secrets") else {}

    def answer(self, got) -> dict:
        status, headers, body = got
        try:
            body = json.dumps(self.plain(json.loads(body))).encode()
        except ValueError:
            body = self.plain(body.decode("latin-1")).encode()
        return parts((status, {k: self.plain(v) for k, v in headers.items()}, body))

    # --- what it saved ---------------------------------------------------------
    # Its own process's, or measurements of it: not what a write saved.
    OWN = re.compile(r"^\.ensemble/(logs|cache|usage|update|pace-history\.json|geometries\.json|editors\.json"
                     r"|access-token\.txt|hub\.lock)(/|$)|/\.(git|history)/|-(wal|shm|journal)$|\.lock$|\.tmp$")

    def files(self) -> dict:
        return {str(f.relative_to(self.home)): f for d in (self.home / x for x in os.listdir(self.home)) if not d.is_symlink()
                for f in ([d] if d.is_file() else d.rglob("*")) if f.is_file() and not f.is_symlink()
                and not self.OWN.search(str(f.relative_to(self.home)))}

    def settled(self, seconds=30) -> None:
        """Until the writes' own threads have saved: no file changes for a second."""
        end, was, since = time.monotonic() + seconds, None, time.monotonic()
        while time.monotonic() < end:
            now = {}
            for n, f in self.files().items():
                try:
                    now[n] = (f.stat().st_mtime_ns, f.stat().st_size)
                except OSError:
                    now[n] = None
            if now != was:
                was, since = now, time.monotonic()
            elif time.monotonic() - since > 1:
                return
            time.sleep(0.1)

    def typed(self, seconds=30) -> None:
        """Until no line waits for the agent. After a command the hub holds the others back for ten seconds (it may
        have opened a menu), about as long as a round: a line on either side of that moment is saved differently."""
        end = time.monotonic() + seconds
        held = self.home / ".ensemble" / "menu-held.json"
        while held.exists() and (json.loads(held.read_text(encoding="utf-8") or "{}").get("held")):
            if time.monotonic() > end:
                raise SystemExit(f"{held}: lines still wait after {seconds} s")
            time.sleep(0.1)

    def state(self, before: dict) -> dict:
        """{file: its contents as plain values}, but for the files that are as they were."""
        out = {}
        files = self.files()
        self.secrets = {}
        for n, f in files.items():
            if n.startswith(".ensemble/rooms/") and n.endswith(".json") and n.count("/") == 2:
                for t in json.loads(f.read_text(encoding="utf-8")).get("tokens") or {}:
                    self.secrets[t] = "TOKEN"
        # A file is named by its ids, so those seen in answers come first; the rest in the order of what they hold.
        for n in sorted(files, key=lambda n: (re.sub(self.ID, lambda m: self.ids.get(m[0], "~"), n), n)):
            data = files[n].read_bytes()
            if before.get(n) == hashlib.sha256(data).hexdigest():
                continue
            out[self.plain(n)] = self.contents(files[n], data)
        for d in sorted(self.home.glob("EnsembleProjects/**/.*")):
            if d.name in (".git", ".history") and d.is_dir():       # a repository: its commits and the files of each
                git = subprocess.run(["git", "--git-dir", str(d), "log", "--name-status", "--format=commit %an: %B"],
                                     capture_output=True, encoding="utf-8", errors="replace")
                log = git.stdout or f"none: {git.returncode}"       # 128: nothing committed yet
                out["history of " + self.plain(str(d.parent.relative_to(self.home)))] = [
                    sorted(c.splitlines()) for c in self.plain(log).split("commit ")]
        out["(uploads left unfinished)"] = len(list(self.home.rglob("*.upload.tmp")))
        out["(gone)"] = sorted(self.plain(n) for n in before if n not in files)
        return out

    def contents(self, f: Path, data: bytes):
        if data.startswith(b"SQLite format 3\0"):
            with closing(sqlite3.connect(f)) as db:
                names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
                return {t: [self.plain([v.hex() if isinstance(v, bytes) else v for v in row])
                            for row in db.execute(f'SELECT * FROM "{t}" ORDER BY rowid')] for t in names}
        try:
            text = data.decode()
        except UnicodeDecodeError:
            return hashlib.sha256(data).hexdigest()
        try:
            return self.plain(json.loads(text))
        except ValueError:
            pass
        try:
            if f.parent.name == "input-provenance":
                return typed_lines([json.loads(line) for line in text.splitlines()])
            return [self.plain(json.loads(line)) for line in text.splitlines()]
        except ValueError:
            return self.plain(text)


def typed_lines(rows: list) -> list:
    """The record of what the hub typed into an agent, as the lines it typed: each once, with who it is from. Not their
    order, nor which were typed as one: a line that waits is typed by a thread of its own, before or after the next."""
    return sorted(json.dumps({k: v for k, v in line.items() if k not in ("id", "at", "chars", "parts")}, sort_keys=True)
                  for row in rows for line in row.get("parts") or [row])


# Values two hubs never share, by the address or file and the value's name: a theme drawn at random; the push key a hub makes; the bytes of a capture's own record, which holds times; the seconds a preview of old things took.
CHANCE = [(re.compile(where), re.compile(name)) for where, name in (
    (r"/\.claude/settings\.json$", r"^\.theme$"),
    (r" /api/notify/", r"\.publicKey$"),
    (r" /api/prune/", r"\.preview\.took$"),
    (r" /api/captures/", r"^\.?body\.capture\.(size|sizes\.other)$"))]


def unlike(where: str, a, b) -> dict:
    """{its name: [today's, the front door's]} of the values that differ."""
    a, b = flat(a), flat(b)
    if " /api/room" in where and len({any(v is True and k.endswith(".needs.pending") for k, v in x.items()) for x in (a, b)}) == 2:
        # A chat's open cards are read in the background; until then a hub answers the last list it had, and says so.
        # When only one of the two still says so, their lists are of two moments.
        a, b = ({k: v for k, v in x.items() if ".needs." not in k} for x in (a, b))
    return {k: [a.get(k, "(none)"), b.get(k, "(none)")] for k in sorted(differs(a, b))
            if not any(w.search(where) and n.search(k) for w, n in CHANCE)}


def replay(out: Path, snapshot: Path | None = None, rounds: int = 1, control: bool = False, writes=None,
           say=lambda *a: None) -> dict:
    writes = WRITES if writes is None else writes
    first = out / "today" / "home"
    first.mkdir(parents=True)
    of_snapshot(snapshot, first) if snapshot else made_up(first)
    second = out / ("control" if control else "door") / "home"
    shutil.copytree(first, second, symlinks=True)
    for f in (second / ".ensemble" / "projects.json", second / "EnsembleProjects" / "Replay demo" / "project.json"):
        # the seeded project's folder, in each home its own
        f.write_text(f.read_text(encoding="utf-8").replace(str(first), str(second)), encoding="utf-8")
    hubs = []
    different, times, statuses = [], {}, {}
    try:
        hubs = [Hub(first, first.parent / "out", "0"), Hub(second, second.parent / "out", "0" if control else "1")]
        hubs[0].ready(False)
        hubs[1].ready(not control)
        for h in hubs:
            h.settled()
        before = [{n: hashlib.sha256(f.read_bytes()).hexdigest() for n, f in h.files().items()} for h in hubs]
        for n in range(1, rounds + 1):
            for h in hubs:
                h.names.update(n=str(n), home=str(h.home), live=LIVE, session=SESSION)
                (h.home / "EnsembleProjects" / f"replay-{n}").mkdir(parents=True)
            for h in hubs:
                h.typed()
            for i, w in enumerate(writes):
                got = {}
                for k in ((0, 1) if (n + i) % 2 else (1, 0)):
                    got[k] = hubs[k].send(w)
                a, b = (hubs[k].answer(got[k][0]) for k in (0, 1))
                say(w["method"], w["path"], a["status"], got[0][0][2][:160])
                if w["method"] == "GET":        # a read, for its names: front_door_compare.py compares those
                    continue
                name = kind_of(w)
                both = times.setdefault(name, ([], []))
                both[0].append(got[0][1])
                both[1].append(got[1][1])
                statuses.setdefault(name, []).append(a["status"])
                asked = f"{w['method']} {w['path']}"
                what = unlike(asked, a, b)
                if what:
                    different.append({"round": n, "write": i, "asked": asked, "what": what})
        for h in hubs:
            h.typed()
            h.settled()
    finally:
        for h in hubs:
            h.stop()
    a, b = (h.state(x) for h, x in zip(hubs, before))
    state = [{"file": f, "what": what} for f in sorted(a.keys() | b.keys())
             if (what := unlike(f, a.get(f, "(none)"), b.get(f, "(none)")))]
    return {"writes": len(writes) * rounds, "answersDiffer": different, "files": len(a), "stateDiffers": state,
            "sentAgainWhileBusy": [h.busy for h in hubs],
            "statuses": {k: sorted(set(v)) for k, v in statuses.items()},
            "times": {k: {"n": len(x), "today": {"p50": pct(x, .5), "p95": pct(x, .95)},
                          "door": {"p50": pct(y, .5), "p95": pct(y, .95)}} for k, (x, y) in times.items()}}


def alone(out: Path) -> None:
    """This program again, with no network and every folder but out read only."""
    if os.environ.get("FRONT_DOOR_WRITES_ALONE") == "1":
        return
    os.execvpe("bwrap", ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--bind", str(out), str(out),
                         "--unshare-net", "--unshare-pid", "--die-with-parent", sys.executable,
                         str(Path(__file__).resolve()), *sys.argv[1:], "--work", str(out)],
               {**os.environ, "FRONT_DOOR_WRITES_ALONE": "1", "TMPDIR": str(out), "PYTHONDONTWRITEBYTECODE": "1"})


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--snapshot", type=Path)
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--control", action="store_true")
    ap.add_argument("--out", type=Path, help="write the result here as JSON")
    ap.add_argument("--work", type=Path, help="the folder for the two homes (default: a scratch folder, removed)")
    ap.add_argument("--say", action="store_true", help="print each write and its answer")
    args = ap.parse_args()
    work = args.work or Path(tempfile.mkdtemp(prefix="ens-writes-"))
    if args.out and not os.environ.get("FRONT_DOOR_WRITES_ALONE"):
        args.out.resolve().touch()
    if shutil.which("bwrap") and sys.platform == "linux":
        if not os.environ.get("FRONT_DOOR_WRITES_ALONE"):
            code = subprocess.call([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                                    "import front_door_writes as w; from pathlib import Path; "
                                    "work = Path(sys.argv.pop(1)); sys.argv[0] = 'w'; w.alone(work)",
                                    str(ROOT / "tools"), str(work), *sys.argv[1:]])
            result = work / "result.json"
            if args.out and result.exists():
                shutil.copy(result, args.out)
            if not args.work:
                shutil.rmtree(work, ignore_errors=True)
            return code
    elif args.snapshot:
        raise SystemExit("a copy of the live state is replayed only inside bwrap")
    got = replay(work, args.snapshot and args.snapshot.expanduser(), args.rounds, args.control,
                 say=print if args.say else lambda *a: None)
    (work / "result.json").write_text(json.dumps(got, indent=1), encoding="utf-8")
    print(f"{'kind of write':44} {'n':>4} {'today p50':>9} {'p95':>8} {'door p50':>9} {'p95':>8}  status")
    for k, t in got["times"].items():
        print(f"{k:44} {t['n']:4} {t['today']['p50']:9} {t['today']['p95']:8} {t['door']['p50']:9} {t['door']['p95']:8}  "
              + ",".join(map(str, got["statuses"][k])))
    for d in got["answersDiffer"][:40]:
        print("ANSWER DIFFERS", d["asked"], json.dumps(d["what"], ensure_ascii=False)[:600])
    for d in got["stateDiffers"][:40]:
        print("STATE DIFFERS", d["file"], json.dumps(d["what"], ensure_ascii=False)[:600])
    missing = not_replayed()
    print(f"{got['writes']} writes, {len(got['answersDiffer'])} answers differ; {got['files']} changed files, "
          f"{len(got['stateDiffers'])} differ; sent again while busy: {got['sentAgainWhileBusy']}; kinds not replayed: {sorted(missing) or 'none'}")
    return 1 if got["answersDiffer"] or got["stateDiffers"] or missing else 0


if __name__ == "__main__":
    sys.exit(main())

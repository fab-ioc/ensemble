"""Every kind of request the hub answers (#502, #504, P547 phase 3).

The front door (front_door_app.py) answers a READ or a WRITE as one, and
everything else as it comes. The list people read, docs/requests.md, is this
one printed: ``python3 request_kinds.py > docs/requests.md``.
tests/test_request_kinds.py compares both with dashboard.py's Handler, so a new
address there must be added here; tests/test_front_door.py asks one of each at
the front door, with today's server not to be reached.

A path that ends in ``*`` is every address that starts with what is before it.
A HEAD is answered as the GET of its address, without the body.
"""
from __future__ import annotations

READ, WRITE, STREAM = "read", "write", "stream"
# The steps that moved them to the front door: B3 is #500, B5 #502, B6 #503, B7 #504.

# (kind, batch, method, paths). READ: one answer, nothing the person or an
# agent did is changed. It is not pure: the hub may keep something of its own on
# the way (document() names the ones known). STREAM: sent in
# pieces, as they come or as the client takes them. Everything else is a WRITE.
_LIST = (
    (READ, "B3", "GET", "/api/health /api/metrics /api/changes"),
    (STREAM, "B3", "GET", "/api/events"),
    # Pages and the files they load.
    (READ, "B5", "GET", """
        / /index.html /session /fileview /recorder /startup /ui-key /pty-test /sw.js /manifest.webmanifest
        /apple-touch-icon.png /apple-touch-icon-precomposed.png /static/*"""),
    # Lists, chats and tasks.
    (READ, "B5", "GET", """
        /api/sessions /api/session/* /api/recent /api/live /api/projects /api/projects/documents
        /api/projects/po-candidates /api/projects/icon /api/projects/icon-gen /api/roadmap /api/inbox
        /api/attention /api/archived /api/find /api/search /api/rooms /api/room /api/room/past
        /api/room/attachment /api/room/msg /api/room/topics /api/room/commands /api/room/thread
        /api/room/thread/suggest /api/room/channel /api/task/ref /api/task/refs /api/task/projects
        /api/point/ref /api/point/refs /api/cost/* /api/jira-links /api/jira-links/* /api/repos/*"""),
    # Files, git and history.
    (READ, "B5", "GET", """
        /api/file /api/file-at/* /api/file/version /api/file/owner /api/file/suggest /api/files/check
        /api/files/names /api/dir /api/ws/file /api/ws/files /api/ws/search /api/git/status /api/git/diff
        /api/git/log /api/git/roots /api/checkpoints/diff /api/checkpoints/preview /api/history/log
        /api/history/status /api/history/diff /api/history/file"""),
    # The hub, its settings and its services.
    (READ, "B5", "GET", """
        /api/platform /api/version /api/config /api/settings /api/editors /api/agents /api/agent-models
        /api/agent/hooks /api/app/agents /api/app/autostart /api/setup/status /api/hub-typing /api/services
        /api/slack/join-card /api/ptys /api/themes /api/theme-colors /api/favorite-themes /api/jira-config
        /api/update-check /api/update-status /api/restart/drain /api/claude-retention /api/move-check
        /api/backup/status /api/prune /api/tidy /api/tidy/proposal /api/tidy/document /api/tidy/archive /api/rotation/status
        /api/po/switch /api/digest/status /api/usage
        /api/feedback/who /api/notify /api/database/differences /api/debug/stacks /api/captures
        /api/captures/status /api/captures/tools /api/captures/transcript /api/captures/room
        /api/captures/makers"""),
    # Questions asked with a body: they look something up and change nothing.
    (READ, "B5", "POST", "/api/links/check /api/notify/status /api/agent/artifact-check"),

    (WRITE, "B6", "POST", """
        /mcp /api/agent/hook /api/send /api/focus /api/open /api/open-path /api/new /api/close
        /api/folder/pick /api/page-log /api/database /api/move-check /api/claude-retention/keep
        /api/iterm/consolidate /api/iterm/split-live /api/session/adopt /api/label/*
        /api/favorite-themes /api/archived /api/chat-scheme /api/theme"""),
    (WRITE, "B6", "POST", """
        /api/room/create /api/room/new /api/room/say /api/room/notify /api/room/interrupt
        /api/room/attachment /api/room/points /api/room/points/decisions /api/room/points/seen
        /api/room/topics /api/room/threads /api/room/thread/name /api/room/thread/make
        /api/room/thread/unmake /api/room/thread/seen /api/room/ask /api/room/ask/undo /api/room/ask/close
        /api/room/ask/reopen /api/room/ask/close-many /api/room/ask/reopen-many /api/room/roles
        /api/room/agents /api/room/priority /api/room/keep-agents /api/room/workflow /api/room/status
        /api/room/command /api/room/command-menu /api/room/command-output /api/room/resume
        /api/room/close /api/room/delete /api/room/dismiss /api/attention/seen /api/attention/done
        /api/attention/undo /api/roadmap"""),
    (WRITE, "B6", "POST", """
        /api/projects/new /api/projects/assign /api/projects/po /api/projects/po-from-session
        /api/projects/po-from-session/files /api/projects/digest /api/projects/slack-channel
        /api/projects/task-agent-tools /api/projects/pins /api/projects/key /api/projects/kind
        /api/projects/rename /api/projects/icon /api/projects/icon-gen /api/projects/close
        /api/projects/delete /api/po/switch /api/services/check-now /api/services/switch
        /api/services/action /api/slack/join /api/slack/join-again /api/slack/join-cancel
        /api/slack/join-answer /api/slack/leave /api/slack/resume /api/slack/share
        /api/notify/subscribe /api/notify/unsubscribe /api/notify/remove /api/notify/test
        /api/notify/seen /api/digest/check /api/rotation/check"""),
    (WRITE, "B6", "POST", """
        /api/files/upload /api/files/mkdir /api/files/move /api/files/delete /api/history/snapshot
        /api/history/restore /api/checkpoints/restore /api/prune/scan /api/prune/run /api/prune/cancel
        /api/tidy/prepare /api/tidy/cancel /api/tidy/decide /api/tidy/answer /api/tidy/discard
        /api/tidy/approve /api/tidy/undo /api/tidy/restore /api/tidy/later /api/tidy/empty
        /api/captures/start /api/captures/piece /api/captures/finish /api/captures/change
        /api/captures/delete /api/captures/read /api/captures/tools /api/captures/page"""),
    # What surrounds a restart or an update: who may, the wait for a safe
    # point, the helper's calls. The restart and the update themselves came with B7.
    (WRITE, "B6", "POST", """
        /api/restart/drain /api/restart/snapshot /api/restart/restore /api/restart/prepare
        /api/restart/host-stop /api/restart/external-drain /api/restart/external-cancel
        /api/restart/typing-check"""),
    (WRITE, "B6", "PUT", "/api/settings /api/backup/now /api/label/* /api/jira-links/*"),
    (WRITE, "B6", "DELETE", "/mcp /api/label/* /api/session/*"),

    (STREAM, "B7", "GET", "/api/pty/stream /api/file/download /api/captures/video"),
    (READ, "B7", "GET", "/mcp"),        # a 405: the hub offers agents no stream
    (WRITE, "B7", "POST", """
        /api/pty/create /api/pty/input /api/pty/resize /api/pty/kill /api/feedback/preview
        /api/feedback/send /api/update /api/update-skip /api/app/autostart /api/restart"""),
)

KINDS = tuple((method, path, kind, batch) for kind, batch, method, paths in _LIST for path in paths.split())
_EXACT = {(m, p): k for m, p, k, _ in KINDS if not p.endswith("*")}
_UNDER = {m: tuple((p[:-1], k) for n, p, k, _ in KINDS if n == m and p.endswith("*"))
          for m in {k[0] for k in KINDS}}


def find(method: str, path: str) -> str | None:
    """The kind of a request, None for an address the hub does not have."""
    method = "GET" if method == "HEAD" else method
    found = _EXACT.get((method, path))
    if found is None:
        found = next((what for start, what in _UNDER.get(method, ()) if path.startswith(start)), None)
    return found


def document() -> str:
    """docs/requests.md."""
    out = ["""# The requests the hub answers

*Printed by `python3 request_kinds.py > docs/requests.md`. Change the list in
`request_kinds.py`, never here; a test compares the two, and both with the
addresses in `dashboard.py`.*

With [the front door](front-door.md) on, it answers every one of them; the
batches are the steps that moved them there. A `HEAD` counts as the `GET` of its address. A path ending in `*` is
every address that starts that way.

- **read**: one answer; nothing the person or an agent did is changed. Not
  without any effect, though: on the way the hub may fill a cache or keep
  something of its own. `/api/room/channel` and `/api/room/thread` can save the
  chat's threads and with that type a notice to the PO, `/api/history/status`
  can create the history repository, `/api/notify` and `/api/notify/status`
  create the push key at first use, `/api/tidy` goes on writing answers that a
  restart cut short.
- **write**: changes something, or makes the hub do something.
- **stream**: sent in pieces, as they come or as the client takes them.
"""]
    batches = (("B3", "#500"), ("B5", "#502"), ("B6", "#503"), ("B7", "#504"))
    out.append("| Batch | Read | Write | Stream | All |\n|---|---|---|---|---|")
    for b, what in (*batches, ("", "all")):
        of = [k for _, _, k, x in KINDS if x == b or not b]
        out.append(f"| {b + ' (' + what + ')' if b else 'All'} | {of.count(READ)} | {of.count(WRITE)} "
                   f"| {of.count(STREAM)} | {len(of)} |")
    for b, what in batches:
        out.append(f"\n## {b} ({what})\n\n| Method | Path | Kind |\n|---|---|---|")
        out += [f"| {m} | `{p}` | {k} |" for m, p, k, x in sorted(KINDS, key=lambda r: (r[2], r[0], r[1])) if x == b]
    out.append("""
## Any other address

A `404` (a `GET` or a write), or a `501` (a method the hub does not have, such as
`OPTIONS`). The front door answers these too.
""")
    return "\n".join(out)


if __name__ == "__main__":
    print(document(), end="")

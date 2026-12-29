# The requests the hub answers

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

| Batch | Read | Write | Stream | All |
|---|---|---|---|---|
| B3 (#500) | 3 | 0 | 1 | 4 |
| B5 (#502) | 115 | 0 | 0 | 115 |
| B6 (#503) | 0 | 136 | 0 | 136 |
| B7 (#504) | 1 | 10 | 3 | 14 |
| All | 119 | 146 | 4 | 269 |

## B3 (#500)

| Method | Path | Kind |
|---|---|---|
| GET | `/api/changes` | read |
| GET | `/api/health` | read |
| GET | `/api/metrics` | read |
| GET | `/api/events` | stream |

## B5 (#502)

| Method | Path | Kind |
|---|---|---|
| GET | `/` | read |
| GET | `/api/agent-models` | read |
| GET | `/api/agent/hooks` | read |
| GET | `/api/agents` | read |
| GET | `/api/app/agents` | read |
| GET | `/api/app/autostart` | read |
| GET | `/api/archived` | read |
| GET | `/api/attention` | read |
| GET | `/api/backup/status` | read |
| GET | `/api/captures` | read |
| GET | `/api/captures/makers` | read |
| GET | `/api/captures/room` | read |
| GET | `/api/captures/status` | read |
| GET | `/api/captures/tools` | read |
| GET | `/api/captures/transcript` | read |
| GET | `/api/checkpoints/diff` | read |
| GET | `/api/checkpoints/preview` | read |
| GET | `/api/claude-retention` | read |
| GET | `/api/config` | read |
| GET | `/api/cost/*` | read |
| GET | `/api/database/differences` | read |
| GET | `/api/debug/stacks` | read |
| GET | `/api/digest/status` | read |
| GET | `/api/dir` | read |
| GET | `/api/editors` | read |
| GET | `/api/favorite-themes` | read |
| GET | `/api/feedback/who` | read |
| GET | `/api/file` | read |
| GET | `/api/file-at/*` | read |
| GET | `/api/file/owner` | read |
| GET | `/api/file/suggest` | read |
| GET | `/api/file/version` | read |
| GET | `/api/files/check` | read |
| GET | `/api/files/names` | read |
| GET | `/api/find` | read |
| GET | `/api/git/diff` | read |
| GET | `/api/git/log` | read |
| GET | `/api/git/roots` | read |
| GET | `/api/git/status` | read |
| GET | `/api/history/diff` | read |
| GET | `/api/history/file` | read |
| GET | `/api/history/log` | read |
| GET | `/api/history/status` | read |
| GET | `/api/hub-typing` | read |
| GET | `/api/inbox` | read |
| GET | `/api/jira-config` | read |
| GET | `/api/jira-links` | read |
| GET | `/api/jira-links/*` | read |
| GET | `/api/live` | read |
| GET | `/api/move-check` | read |
| GET | `/api/notify` | read |
| GET | `/api/platform` | read |
| GET | `/api/po/switch` | read |
| GET | `/api/point/ref` | read |
| GET | `/api/point/refs` | read |
| GET | `/api/projects` | read |
| GET | `/api/projects/documents` | read |
| GET | `/api/projects/icon` | read |
| GET | `/api/projects/icon-gen` | read |
| GET | `/api/projects/po-candidates` | read |
| GET | `/api/prune` | read |
| GET | `/api/ptys` | read |
| GET | `/api/recent` | read |
| GET | `/api/repos/*` | read |
| GET | `/api/restart/drain` | read |
| GET | `/api/roadmap` | read |
| GET | `/api/room` | read |
| GET | `/api/room/attachment` | read |
| GET | `/api/room/channel` | read |
| GET | `/api/room/commands` | read |
| GET | `/api/room/msg` | read |
| GET | `/api/room/past` | read |
| GET | `/api/room/thread` | read |
| GET | `/api/room/thread/suggest` | read |
| GET | `/api/room/topics` | read |
| GET | `/api/rooms` | read |
| GET | `/api/rotation/status` | read |
| GET | `/api/search` | read |
| GET | `/api/services` | read |
| GET | `/api/session/*` | read |
| GET | `/api/sessions` | read |
| GET | `/api/settings` | read |
| GET | `/api/setup/status` | read |
| GET | `/api/slack/join-card` | read |
| GET | `/api/task/projects` | read |
| GET | `/api/task/ref` | read |
| GET | `/api/task/refs` | read |
| GET | `/api/theme-colors` | read |
| GET | `/api/themes` | read |
| GET | `/api/tidy` | read |
| GET | `/api/tidy/archive` | read |
| GET | `/api/tidy/document` | read |
| GET | `/api/tidy/proposal` | read |
| GET | `/api/update-check` | read |
| GET | `/api/update-status` | read |
| GET | `/api/usage` | read |
| GET | `/api/version` | read |
| GET | `/api/ws/file` | read |
| GET | `/api/ws/files` | read |
| GET | `/api/ws/search` | read |
| GET | `/apple-touch-icon-precomposed.png` | read |
| GET | `/apple-touch-icon.png` | read |
| GET | `/fileview` | read |
| GET | `/index.html` | read |
| GET | `/manifest.webmanifest` | read |
| GET | `/pty-test` | read |
| GET | `/recorder` | read |
| GET | `/session` | read |
| GET | `/startup` | read |
| GET | `/static/*` | read |
| GET | `/sw.js` | read |
| GET | `/ui-key` | read |
| POST | `/api/agent/artifact-check` | read |
| POST | `/api/links/check` | read |
| POST | `/api/notify/status` | read |

## B6 (#503)

| Method | Path | Kind |
|---|---|---|
| DELETE | `/api/label/*` | write |
| DELETE | `/api/session/*` | write |
| DELETE | `/mcp` | write |
| POST | `/api/agent/hook` | write |
| POST | `/api/archived` | write |
| POST | `/api/attention/done` | write |
| POST | `/api/attention/seen` | write |
| POST | `/api/attention/undo` | write |
| POST | `/api/captures/change` | write |
| POST | `/api/captures/delete` | write |
| POST | `/api/captures/finish` | write |
| POST | `/api/captures/page` | write |
| POST | `/api/captures/piece` | write |
| POST | `/api/captures/read` | write |
| POST | `/api/captures/start` | write |
| POST | `/api/captures/tools` | write |
| POST | `/api/chat-scheme` | write |
| POST | `/api/checkpoints/restore` | write |
| POST | `/api/claude-retention/keep` | write |
| POST | `/api/close` | write |
| POST | `/api/database` | write |
| POST | `/api/digest/check` | write |
| POST | `/api/favorite-themes` | write |
| POST | `/api/files/delete` | write |
| POST | `/api/files/mkdir` | write |
| POST | `/api/files/move` | write |
| POST | `/api/files/upload` | write |
| POST | `/api/focus` | write |
| POST | `/api/folder/pick` | write |
| POST | `/api/history/restore` | write |
| POST | `/api/history/snapshot` | write |
| POST | `/api/iterm/consolidate` | write |
| POST | `/api/iterm/split-live` | write |
| POST | `/api/label/*` | write |
| POST | `/api/move-check` | write |
| POST | `/api/new` | write |
| POST | `/api/notify/remove` | write |
| POST | `/api/notify/seen` | write |
| POST | `/api/notify/subscribe` | write |
| POST | `/api/notify/test` | write |
| POST | `/api/notify/unsubscribe` | write |
| POST | `/api/open` | write |
| POST | `/api/open-path` | write |
| POST | `/api/page-log` | write |
| POST | `/api/po/switch` | write |
| POST | `/api/projects/assign` | write |
| POST | `/api/projects/close` | write |
| POST | `/api/projects/delete` | write |
| POST | `/api/projects/digest` | write |
| POST | `/api/projects/icon` | write |
| POST | `/api/projects/icon-gen` | write |
| POST | `/api/projects/key` | write |
| POST | `/api/projects/kind` | write |
| POST | `/api/projects/new` | write |
| POST | `/api/projects/pins` | write |
| POST | `/api/projects/po` | write |
| POST | `/api/projects/po-from-session` | write |
| POST | `/api/projects/po-from-session/files` | write |
| POST | `/api/projects/rename` | write |
| POST | `/api/projects/slack-channel` | write |
| POST | `/api/projects/task-agent-tools` | write |
| POST | `/api/prune/cancel` | write |
| POST | `/api/prune/run` | write |
| POST | `/api/prune/scan` | write |
| POST | `/api/restart/drain` | write |
| POST | `/api/restart/external-cancel` | write |
| POST | `/api/restart/external-drain` | write |
| POST | `/api/restart/host-stop` | write |
| POST | `/api/restart/prepare` | write |
| POST | `/api/restart/restore` | write |
| POST | `/api/restart/snapshot` | write |
| POST | `/api/restart/typing-check` | write |
| POST | `/api/roadmap` | write |
| POST | `/api/room/agents` | write |
| POST | `/api/room/ask` | write |
| POST | `/api/room/ask/close` | write |
| POST | `/api/room/ask/close-many` | write |
| POST | `/api/room/ask/reopen` | write |
| POST | `/api/room/ask/reopen-many` | write |
| POST | `/api/room/ask/undo` | write |
| POST | `/api/room/attachment` | write |
| POST | `/api/room/close` | write |
| POST | `/api/room/command` | write |
| POST | `/api/room/command-menu` | write |
| POST | `/api/room/command-output` | write |
| POST | `/api/room/create` | write |
| POST | `/api/room/delete` | write |
| POST | `/api/room/dismiss` | write |
| POST | `/api/room/interrupt` | write |
| POST | `/api/room/keep-agents` | write |
| POST | `/api/room/new` | write |
| POST | `/api/room/notify` | write |
| POST | `/api/room/points` | write |
| POST | `/api/room/points/decisions` | write |
| POST | `/api/room/points/seen` | write |
| POST | `/api/room/priority` | write |
| POST | `/api/room/resume` | write |
| POST | `/api/room/roles` | write |
| POST | `/api/room/say` | write |
| POST | `/api/room/status` | write |
| POST | `/api/room/thread/make` | write |
| POST | `/api/room/thread/name` | write |
| POST | `/api/room/thread/seen` | write |
| POST | `/api/room/thread/unmake` | write |
| POST | `/api/room/threads` | write |
| POST | `/api/room/topics` | write |
| POST | `/api/room/workflow` | write |
| POST | `/api/rotation/check` | write |
| POST | `/api/send` | write |
| POST | `/api/services/action` | write |
| POST | `/api/services/check-now` | write |
| POST | `/api/services/switch` | write |
| POST | `/api/session/adopt` | write |
| POST | `/api/slack/join` | write |
| POST | `/api/slack/join-again` | write |
| POST | `/api/slack/join-answer` | write |
| POST | `/api/slack/join-cancel` | write |
| POST | `/api/slack/leave` | write |
| POST | `/api/slack/resume` | write |
| POST | `/api/slack/share` | write |
| POST | `/api/theme` | write |
| POST | `/api/tidy/answer` | write |
| POST | `/api/tidy/approve` | write |
| POST | `/api/tidy/cancel` | write |
| POST | `/api/tidy/decide` | write |
| POST | `/api/tidy/discard` | write |
| POST | `/api/tidy/empty` | write |
| POST | `/api/tidy/later` | write |
| POST | `/api/tidy/prepare` | write |
| POST | `/api/tidy/restore` | write |
| POST | `/api/tidy/undo` | write |
| POST | `/mcp` | write |
| PUT | `/api/backup/now` | write |
| PUT | `/api/jira-links/*` | write |
| PUT | `/api/label/*` | write |
| PUT | `/api/settings` | write |

## B7 (#504)

| Method | Path | Kind |
|---|---|---|
| GET | `/mcp` | read |
| GET | `/api/captures/video` | stream |
| GET | `/api/file/download` | stream |
| GET | `/api/pty/stream` | stream |
| POST | `/api/app/autostart` | write |
| POST | `/api/feedback/preview` | write |
| POST | `/api/feedback/send` | write |
| POST | `/api/pty/create` | write |
| POST | `/api/pty/input` | write |
| POST | `/api/pty/kill` | write |
| POST | `/api/pty/resize` | write |
| POST | `/api/restart` | write |
| POST | `/api/update` | write |
| POST | `/api/update-skip` | write |

## Any other address

A `404` (a `GET` or a write), or a `501` (a method the hub does not have, such as
`OPTIONS`). The front door answers these too.

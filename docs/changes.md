# What changed since N: `/api/changes` and `/api/events`

The hub keeps one counter (`changes.py`, #487, P547 step 2). Every save moves
it by one and records what was saved, as a kind and an id. A page that knows
revision N asks what changed since, and fetches only that.

## The answer

Both endpoints give the same JSON:

```json
{"rev": 1797902013482, "reset": false,
 "changes": [{"kind": "chat", "id": "room-1a2b3c4d"}, {"kind": "tasks", "id": ""}]}
```

- `rev`: the revision now. Ask with it next time.
- `changes`: each thing once, oldest first. An empty `id` means any of that
  kind. A change says that something was saved, not that it differs.
- `reset`: true when "since N" cannot be answered: more than 4096 changes ago,
  a number from before the hub's last start, or not a number of this hub's.
  Fetch everything, then go on from `rev`.

A change is counted after its save, so whoever hears of it reads the new state.

## `GET /api/changes?since=N`

Answers at once. Without `since` it gives only the revision now.

## `GET /api/events?since=N`

The waiting form: server-sent events, for an `EventSource`. The first message
is the answer to `since`. After it comes a message for each burst of changes
(gathered for 0.1 s), and one with no changes after 15 s of quiet, so a reader
can tell a quiet hub from a lost one. Each message's event id is its `rev`; a
browser that reconnects sends it back (`Last-Event-ID`, which wins over
`since`) and misses nothing. `503` when 200 streams are open: ask
`/api/changes` instead.

A stream holds no thread. The request's thread answers once and ends; one
thread, `change-streams`, sleeps until something changes and writes the same
bytes to every stream at the same revision. A reader that takes nothing (its
buffer is full) is disconnected, and reconnects from the last message it read.

## The kinds

| Kind | Id | Moves when |
|---|---|---|
| `chat` | room | a message, a read mark, a send's state, what was typed into a terminal |
| `tasks` | room, project or empty | any field of a task, a project's record, the board, labels, links, the roadmap |
| `inbox` | room or empty | what the Inbox and the attention list read: seen marks, reports, asks, holds, alerts |
| `points` | room | the points and asks ledger |
| `threads` | room | a chat's threads |
| `settings` | empty, project or Service | settings, themes, devices, a project's Slack channel, a Service |
| `sessions` | room, session or empty | a terminal starts, stops or dies; an agent starts or ends a turn, or waits; a restart is planned |

A message moves only `chat`, though the board shows its time too: a board
that lists tasks by their last message listens to `chat` as well.

A terminal that ends by itself is counted when the hub next lists its
terminals: the terminals' host tells nobody.

## What is not counted

- What an agent writes into its own transcript: another process writes it.
- Files in project folders, usage readings, caches and logs.
- State that depends on the clock alone (a task that has waited too long):
  nothing is saved when it turns.

`tests/test_change_counter.py` holds the whole list, each writer with its
reason, and fails for a new function that writes a file and does neither.

## Adding a save

Call `changes.note(kind, id)` after the write succeeded. It is cheap and takes
no other lock. For something written or read on a timer, use
`changes.note_new(kind, key, value, id)`, which counts only another value than
last time, so that an idle hub's counter stands still.

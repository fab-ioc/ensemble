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

A change is counted after its save, so whoever hears of it finds the new state
on the disk. Three answers are kept for a while and may be older: see below.

## Fetching what changed: `&rev=N`

`/api/sessions` (kept until something changes, and served once more while it is
read again), `/api/attention` (1.5 s) and `/api/inbox` (2 s; both show the open
asks, kept 5 s) take `&rev=N`: the `rev` of the message the reader acts on. An
answer worked out before change N, or from parts that may be older, is then
worked out again. Without `rev` a kept answer does, as before. **A page that
fetches because of a change must send it**, or it may read the state from
before the change and hear nothing more.

Several pages that name the same N share one new answer.

What such an answer reads in the background is not waited for:

- A chat's cards, read again after each change of its room or transcript. The
  last list of open cards is shown meanwhile (`pending`). When the read ends
  with another list, that is counted as `inbox`, `points` and `tasks`, and as
  `chat` for the cards the chat itself lists.
- The threads of a PO chat nobody opened since the hub started, looked at again
  after 30 s at the earliest; another look is counted as `inbox`.
- The threads of a PO chat that was opened: the Inbox uses the last index the
  chat built, and a new one is **not counted**. At worst a row names another
  thread until the next change.
- A question the read finds to repeat an open card (`askRepeats`) adds no card
  and is **not counted**: the line can stay drawn as a card of its own until the
  chat's next change.
- The chat's own answer stores the open cards too, without counting. A second
  page that fetched during the read can then miss the `chat` change, when the
  first fetched between the read's end and its comparison; `points` is normally
  counted for the same room.
- A task's branch changes, which come from git, are not counted.

Any message counts as `inbox`, and each new N works the three answers out
again (the task list takes about 0.5 s on a large hub). A page gathers the
changes of a busy moment before it fetches.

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
| `chat` | room | a message, a read mark, a send's state, what was typed into a terminal, a message held while its agent resumes |
| `tasks` | room, project or empty | any field of a task, a project's record, the board, labels, links, the roadmap |
| `inbox` | room or empty | what the Inbox and the attention list read: any message (it may open or settle an ask), any field of a task, seen marks, points, holds, alerts |
| `points` | room | the points and asks ledger |
| `threads` | room | a chat's threads |
| `settings` | empty, project or Service | settings, themes, devices, a project's Slack channel, a Service |
| `sessions` | room, session or empty | a terminal starts, stops or dies; an agent starts or ends a turn, or waits; a PO switch begins or ends; a restart is planned |

A message moves `chat` and `inbox`, and `tasks` only when it changes a field
of the task (it now waits for the user), though the board shows its time too: a
board that lists tasks by their last message listens to `chat` as well. Who has
read a message moves `chat` alone.

A terminal that ends by itself is counted when the hub next lists its
terminals: the terminals' host tells nobody.

## What is not counted

- What an agent writes into its own transcript: another process writes it.
- Files in project folders, usage readings, caches and logs.
- State that depends on the clock alone (a task that has waited too long):
  nothing is saved when it turns.

`tests/test_change_counter.py` lists each function that writes a file and
counts nothing, with its reason, and fails for a new one that does neither. It
looks for writes (`open` to write, `write_text`, `durable.write_tmp`,
`os.replace`) in the modules at the root. It does not see:

- a save that only removes or renames (`unlink`, `rename`, `rmtree`), or writes
  through `os.open`;
- `backends/` and `services/`;
- state kept in memory alone (a resume and a PO switch are counted by hand).

For those nothing but this page reminds you.

## The chat store

A chat's room, its points, threads and sends, the queue of messages between
POs and the mark of the cards' repeat rule are saved through one module,
`chat_store.py` (#489, P547 step 5). It moves the counter for them, so their
modules never call `changes.note`.

- **A room** is written by `chatroom.py` alone. Other code hands its change
  over: `chatroom.change_room(room_id, change)` runs `change(room)` on the room
  as stored, under the room lock, and saves it; `patch_room` and
  `patch_participant` set fields. A copy read earlier is never written back
  whole: that would undo what was saved since. `update_room` does so and is for
  tests and tools only.
- **A record beside the room** is written with
  `chat_store.save(area, room_id, path, record)`, by the module that owns it.
- **A record deleted** is told with `chat_store.saved(area, room_id, None)`.

`chat_store.saved` hears of every one of these saves, after the file is on
disk, and tells [the database beside the files](database.md), where that is on.
A new kind of record gets its line in `chat_store.KINDS`.
`tests/test_chat_store.py` fails for code that writes one of these files itself,
and for a room changed in memory outside `change_room`; a change of a working
copy is listed there with its reason.

## Adding a save

For a chat's records see above. For anything else:


Call `changes.note(kind, id)` after the write succeeded. It is cheap and takes
no other lock. For something written or read on a timer, use
`changes.note_new(kind, key, value, id)`, which counts only another value than
last time, so that an idle hub's counter stands still.

Counting never makes a save or a poll fail: `note` and `note_new` do not
raise. An error is logged once for each place, the save goes on, and that
change is not counted. So that this also holds for the work around them:

- give `note_new` a value that takes working out as a function
  (`lambda: ...`); it is called inside the guard;
- put any other work that only serves the counting, such as comparing what
  was shown before and after, in `with changes.guarded():`. Never put the
  save itself in there: its errors must not be swallowed.

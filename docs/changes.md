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
read again), `/api/projects`, `/api/attention` (1.5 s) and `/api/inbox` (2 s; both show the open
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
- A transcript that must be read whole while the task list is built (its cost,
  its last word, its tickets, a Codex conversation's title). The list shows what
  was known before; another answer is counted as `sessions`.
- The threads of a PO chat nobody opened since the hub started, looked at again
  after 30 s at the earliest; another look is counted as `inbox`.
- The threads of a PO chat that was opened: the Inbox uses the last index the
  chat built, and a new one is **not counted**. At worst a row names another
  thread until the next change.
- A task's branch and commits, which come from git: another result is counted as
  `tasks`. How many files are uncommitted is not counted.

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
| `work` | session or empty | an agent wrote into its transcript |
| `said` | session, room or empty | the transcript of an agent that runs now grew (seen within 0.3 s); of a PO chat's room: its threads were worked out again in the background, or may be now |
| `turn` | session or terminal, or empty | an agent that runs now works, waits or is idle: Claude's own word; a terminal that prints, is quiet for 2.5 s or for 60 s, or ended |
| `attention` | empty | what needs the person changed with no save: a task has been silent too long, a limit has passed |
| `usage` | empty | the plans' usage was read again (every 90 s) |
| `pages` | empty | a page file on disk is another one: the page offers to reload |

`work`, `attention`, `pages` and Claude's own word on who is working
(`sessions`) are saved by nobody in the hub. One thread, `change-watch`
(`change_watch.py`), looks at them every 5 s (the page files every 15 s) for
all pages, and only while a stream is open: a reader of `/api/changes` alone
does not hear of them. `said` and `turn` are for the chats (#490, P547 step 4):
a second thread, `change-look`, looks at the running agents alone every 0.3 s,
also only while a stream is open. It needs no hook, so it serves Codex as well.
The board leaves both kinds alone and goes by `work` and `sessions`. Ages ("nothing for 12 min") are left out of what it
compares, or a waiting task would count at every look.

A message moves `chat` and `inbox`, and `tasks` only when it changes a field
of the task (it now waits for the user), though the board shows its time too: a
board that lists tasks by their last message listens to `chat` as well. Who has
read a message moves `chat` alone.

A terminal that ends by itself is counted when the hub next lists its
terminals: the terminals' host tells nobody.

## What is not counted

- Files in project folders, git's uncommitted files, caches and logs.
- The ages in a text: a page that shows them counts on by itself, or reads
  again now and then.
- Video captures, their transcripts and the speech tools: a recording changes every second, so their
  panel asks by itself, and only while it is on screen ([captures.md](captures.md#the-panel)).
- What the watcher above looks at, while no page listens. Its first look after
  a pause counts what changed in the pause.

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
disk. It tells [the database beside the files](database.md) first, where that is
on, then the module's own caches take the record, then the counter moves. Keep
that order: who reads the database because a cache or the counter moved then
waits for this save, and does not keep the answer from before it.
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

## How the board listens: `static/hub-line.js`

`HubLine` (P547 step 3, #488) holds one line for the whole browser. A
SharedWorker, which is the same file, has the one `EventSource` and tells every
tab; it lives as long as any tab does, so no tab takes the line over when
another closes. A browser without SharedWorker (Android's Chrome, Safari before
16), or a worker that is silent for 5 s when asked, gives each tab a line of its
own, open only while the tab is shown.

A chat in a frame of such a browser opens no line: it hears by the line of the
page around it (`HubLine.via` is `host`).

The worker outlives an update of the page. Its name carries a number
(`WORKER`): raise it when the messages between worker and page change.

A list registers itself at the end of `index.html`:

```js
HubLine.list({ name: 'inbox', every: 10000, check: 120000, kinds: ['inbox', 'points'], fetch: rev => ibxPoll(rev) });
```

- While the line is up it is read when one of its `kinds` changed, never more
  often than `every`, and once in `check` though nothing was said.
- While the line is down (an error, or 25 s without a word) it is read each
  `every`, the pace from before the line. The line is tried again after 3 s,
  then 6, 12, 24 and 30 s, and at once when the tab is shown.
- At the first message, a `reset` or a gap, every list is read once.
- A list the hub works long on says `heavy`: while the line is up one of those is
  read at a time, the one read longest ago first (one that takes over 3 s holds
  up no other). Read all at once after a change, each took two to three times as long.
- `fetch` returns false when it read nothing (a menu is open, a request is out):
  the change stays noted and it is tried again.
- A hidden tab hears but does not read, except a list that says `hidden`.

A new list on the board: register it here with every kind that can change what
it shows, and do not give it a timer. `HubLine.on(f)` hears the changes
themselves, for a reader that fetches one thing by its id. Times that count on
(`3m`) are repainted by the page itself (`tickList`, 2.5 s) without a request.

## How a chat listens: `session.html`

A chat (P547 step 4, #490) registers itself in `chatListen()`. It matches by id
(`match`, instead of `kinds`): its room, its agents' sessions and terminals. It
is read at once after such a change, at most once a second (a panel nobody types
in: every 2 s; one off screen: 60 s, and at once when it is shown), so a reply in
the middle of a run of changes can show up to a second later. One exception, in
the chat in use: when nothing was said for 2 s, the first reading may be followed
by one more after 0.5 s (`chatPace`), because a PO chat's first reading only
starts the work on its threads. It does not come back while changes go on. The
second is counted from any reading, so a single reply just after one of the late
readings below waits up to a second too (in a PO chat it can show after 1.5 s). A
change that names nothing, or only the project, can wait half a minute.

- After its last change a chat is read twice more, 3.5 s and 11.5 s later
  (`CHAT_SETTLE`): the hub works out sends and points from a transcript 2 to 3 s
  apart and keeps some answers for 10 s. Then it asks nothing.
- A PO chat's threads are worked out in the background, and a reading meanwhile
  gets the ones before. `threads.ready` counts `said` for the room when they are done
  (and when a build held back may start), so the chat reads them then and not only at the late readings above.
- An agent with neither a live terminal here nor a status of its own (a Codex
  outside the hub) is heard by its `work`, so within about 5 s.
- `chatCheck()` keeps asking while the clock alone can change what it shows: a
  read that failed or a resume under way (2 s), a message still queued (5 s).
- Once in 5 minutes it is read though nothing was said, like the board's lists.
- Who works (`/api/ptys`, `/api/live`) is read when a `turn` says so, and drawn
  again from the last answer at every other reading.
- While the line is down it asks as before: every 2, 10 or 60 s.

# Several copies of the hub on one state

`copies.py` (#498, P547 phase 3 B1) lets several processes of the hub serve one
state folder: a change made through one is seen by the others within a second,
and a lock held in one holds in all. It is **off by default**, and then every
lock is the plain lock of `threading` it stands for and every table a plain
`dict` of the process. A hub that runs as several copies turns it on by itself.

`"sharedState": true` in `settings.json`, or `ENSEMBLE_SHARED_STATE=1` (it wins),
turns it on for a hub that runs alone. It is read once, when the hub starts, and is
not in Settings.
What each piece of memory became is in [the state in memory](state-in-memory.md).

## Running several copies

`"hubCopies": 2` (to 4) in `settings.json`, or `ENSEMBLE_COPIES=2` (it wins; #505).
The default is 1, today's single process. It is read when the hub starts, and is not
in Settings. To undo it, set it back to 1 and restart the hub. It needs the new
[front door](front-door.md) (`frontDoor`) with its packages, and Linux.

`hub_copies.py` runs them. The process that was started becomes the parent: systemd
and a restart know its pid, and it holds the port. It serves nothing itself. It
starts the copies with its own command line and hands each the listening sockets, one
copy after the other.

- **A copy that ends** is replaced at once if it ran for 30 seconds, else after 1, 2, 5,
  15 and then 60 seconds. A connection it had not taken yet waits for another copy. One
  it had taken ends: a page's live line connects again and asks for what changed since
  the last number it read.
- **A copy that starts beside another** takes connections once it is up. Until then the
  others answer. Only the first one shows the start-up page.
- **The parent ends**: its copies end at once, so the port is free.
- **No copy can run** (the state cannot be shared, or three in a row end before one is
  up): the parent goes on as one hub.
- **Who takes a connection**: each copy counts its open connections where the others see
  it, and leaves a new one to a copy that has fewer, for at most 10 ms.
- **`--log`**: the parent writes what the copies print, so one process turns the file over.

`/api/health` then has `hubCopies`: how many are asked for, whether they run, and if not,
why. Its `pid` is the parent's, `copies.pids` are the copies'. `/api/metrics` is of the
copy that answers.

In the code, `hub_copies.hub_pid()` is the pid that means "this hub"; `os.getpid()` is
one copy's.

## What the copies share

Everything is in `<state>/copies/` (readable by its user only). The first copy
that starts empties it, so nothing there outlives the last copy.

| Kind | In the code | What it does |
|---|---|---|
| Lock | `copies.Lock`, `copies.RLock` | The lock of the process first, then one byte of the file `locks`. `forget` drops what the process remembers of a file that another copy wrote |
| Table | `copies.share(name, lock, data)` | A `dict` or `set` that lives in memory only. Taking its lock brings what the others changed, releasing it hands on what changed here |
| Signal | `copies.Signal(name, lock, changed)` | "The file of this key was written": the other copies drop what they remember of it |
| Changes | `copies.add_change` | One counter for `/api/changes` and `/api/events` (see [changes](changes.md)) |
| Lead | `copies.lead()` | The one copy that runs what must run once: the timed jobs, the helpers, the steps of a start |

A thread in each copy, the follower, looks every 0.1 s for what the others
changed, and every 0.3 s hands on what was changed here without a lock. A reader
that takes no lock is therefore up to about 0.4 s behind.

When a copy dies, the system frees its locks. Within about a second another copy
takes over the lead, removes the rows that spoke of the dead copy's own work
(`own=True`) and runs what was given to `copies.gone`.

## Adding state

- State in memory that a request reads or writes needs a decision: a table, a
  signal for a file, or a line in [the state in memory](state-in-memory.md) that says why
  each copy may have its own.
- A lock around the reading and writing of a file is a `copies.Lock`, with a
  `forget` when the module also remembers the file. A lock that is held for
  minutes is `long=True`: changes made under it are told at once.
- Values of a table are JSON, tuples and sets. Others need `encode` and `decode`.
- Rows about work a copy is doing (a thread, a program it started) are `own`, or
  they stay for good when it dies.
- `changed` of a signal may take no lock that is ever held while the signal's own
  lock is asked for.
- Temporary files get a name of their own for each process, unless a lock between
  copies is held.
- Test it with two processes: `tests/copies_peer.py`, and `tests/test_copies_tables.py`
  as the example.

## Why a database of its own

The plan was to keep this in `state.sqlite3`. The tables are in
`copies/shared.sqlite3` instead: a person can switch `state.sqlite3` off, it is put
aside when damaged, and its one writer can hold it for long. Measured with small
writes while the writer filled 60 chats of 8,000 messages, one run each:

| Small writes to | Median | 95 of 100 within | Longest |
|---|---|---|---|
| `state.sqlite3` | 0.042 ms | 0.1 ms | 1330 ms |
| a file of its own | 0.052 ms | 0.1 ms | 0.3 ms |

## What several copies bring

Measured on a copy of a real hub, 2026-12-24, `tools/copies_load.py --secs 30`, on a
machine with 64 cores that did other work too (load 2 to 6). "Today" is the hub without
the front door. In ms. Today and 2 copies: the lowest and highest of four runs; 1 and 4
copies: one run.

| Asked at once | Today | Front door, 1 copy | 2 copies | 4 copies |
|---|---|---|---|---|
| `/api/sessions`, 1 client, median | 9.0 to 9.8 | 18 | 10 to 27 | 11 |
| `/api/sessions`, 8 clients, median | 166 to 189 | 206 | 123 to 132 | 65 |
| `/api/sessions`, 8 clients, p95 | 295 to 347 | 266 | 204 to 272 | 126 |
| `/api/changes`, 8 clients, median | 4.1 to 6.9 | 13 | 4.9 to 26 | 1.7 |
| `/api/changes`, 8 clients, p95 | 9 to 31 | 47 | 32 to 160 | 18 |

20 open tabs with their live lines away, one of them searching every transcript without a pause:

| | Today | Front door, 1 copy | 2 copies | 4 copies |
|---|---|---|---|---|
| All answers but the search, median | 13 to 18 | 16 | 8.8 to 12 | 25 |
| The same, p95 | 126 to 180 | 144 | 112 to 163 | 217 |
| Processor, 100 is one core | 119 to 120 | 120 | 148 to 166 | 343 |
| Memory (MB) | 596 to 604 | 603 | 1176 to 1308 | 2207 |

- **Many requests at once** gain: two copies answer the session list faster than today's
  server, four in about 40% of its time.
- **Ordinary use by 20 tabs** gains little: one process keeps up with it. In this one run
  4 copies were slower than today.
- **The change counter is slower with 2 copies in the first half minute or so after a
  start**. Once the chats are read its p95 is 1.2 to 1.5 ms, about the same as with 1 copy;
  today's server was not measured at that point. The table above asks for it 10 to 20
  seconds after the start, while each copy still reads the chats ahead. That work probably
  holds up the thread that answers: the two times fit, but no test isolated it. Asked by 8 clients every 4 ms, p95:

  | | While chats are read ahead | Once they are read |
  |---|---|---|
  | Today | 11 to 42 | not reached in the minute measured |
  | Front door, 1 copy | 31 to 173 (30 s) | 0.8 to 1.8 |
  | 2 copies | 34 to 54 (36 s) | 1.2 to 1.5 |
  | 4 copies | 18 to 38 (61 s) | not reached in the minute measured |

  Every copy reads all the chats for itself. What would shorten this: one copy that
  reads them and shares the result. With 4 copies fewer clients wait for each copy, which
  is probably why they do better than 2 here.
- **One copy killed under this load**: the requests it was answering are cut (15 to 30
  here), its live lines are back within 0.3 s and miss nothing, the others go on
  answering, and the new copy is up after about a second.

## Limits

- **macOS**: a file lock there belongs to the whole process and is lost when any
  handle of that file is closed. Nothing in the hub may open `copies/locks`
  besides `copies.py`; the backup and the full copy leave the folder out. Linux
  uses locks of the open file, which do not have this fault.
- **A chat deleted** through one copy: another copy that still holds its log open
  gets an error of the file system when it reads on, not an empty chat.
- **The check of the database** runs in one copy at a time. While it runs, the
  other copies' health shows the phase of the one that checks.
- **The page's key** (the cookie of a browser tab) is made by the first copy and
  lives as long as any copy does.
- **A copy started later** never runs the steps of the hub's first start (repairs,
  what a restart left): they run once for all copies, also when the copy that ran
  them has just ended.
- **A lock with a `forget`** makes the other copies read the file again after every
  release, also one after which nothing was written.
- **What a dead copy told** (its notes that a file changed), and the marks of rows taken
  out of a table, are removed 10 to 15 minutes later.
- **Windows and macOS** run one copy, whatever the setting says; `hubCopies` in
  `/api/health` says so.
- **A copy that starts beside another** answers nothing until it is up. If the only copy
  that ran ends meanwhile, pages wait for it and see no start-up page.
- **A copy that hangs before it is up** is not replaced. After 90 seconds the next one starts.
- **The window that picks a folder**: one at a time for each copy, so two copies can
  each have one open on the hub's screen.
- **Copies that cannot run** leave one hub, which prints why: the state cannot be shared,
  the copies cannot be started, or the front door does not serve in them (its packages are
  there, but it refuses them or stops). A copy whose front door stops later ends and is
  replaced; when no other copy is up, the hub goes on as one.
- **`sharedState` set by hand** and the state cannot be shared: the hub does not start,
  because another one may run on the same state.
- **An error of the sharing** later never stops the hub's own work. It is printed once
  for each place, as `[copies] ...`.
- `/api/health` has `copies` while it is on: how many run, and whether the one that answered leads.
  Its `scheduler` and `indexer` speak of the copy that answered: only the lead has these
  helpers, so another copy says `off`.

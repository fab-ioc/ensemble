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
`copies/shared.sqlite3` instead: `state.sqlite3` is off by default, it is put
aside when damaged, and its one writer can hold it for long. Measured with small
writes while the writer filled 60 chats of 8,000 messages, one run each:

| Small writes to | Median | 95 of 100 within | Longest |
|---|---|---|---|
| `state.sqlite3` | 0.042 ms | 0.1 ms | 1330 ms |
| a file of its own | 0.052 ms | 0.1 ms | 0.3 ms |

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
- **The window that picks a folder**: one at a time for each copy, so two copies can
  each have one open on the hub's screen.
- **The speed with the sharing on** was not measured on the whole hub, only off.
- **A start that cannot share** the state runs as one hub, and prints why.
- **An error of the sharing** later never stops the hub's own work. It is printed once
  for each place, as `[copies] ...`.
- `/api/health` has `copies` while it is on: how many run, and whether the one that answered leads.
  Its `scheduler` and `indexer` speak of the copy that answered: only the lead has these
  helpers, so another copy says `off`.

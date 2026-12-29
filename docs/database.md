# The database beside the files

The hub can save its state to a database as well as to its files
(`state_db.py`, #491, P547 step 6). The files stay the master: every save writes
them exactly as before. The task and project lists, the Inbox and the chats are
read from the database once it has shown on the hub's own data that it holds the
same as the files ([below](#where-the-lists-are-read-from), #494); everything
else is read from the files.

It is on for everyone, and the hub does all of it [by itself](#on-by-itself). The
setting is `database` (`PUT /api/settings`, from the page or the PO); it does not
need the experimental features. It also runs [the indexer helper](indexer.md),
which has a file of its own. People who see Hub Settings, *Experimental* have the
switch there, *Save to a database as well*; the line under it says how the
writing stands, with *Check now*, or *Start again* after a stop.

## On by itself

On a new install and on an updated one, with nothing pressed:

1. The first start makes the full copy and imports the past history in the
   background ([below](#switching-on-and-off)). Everything is read from the files
   meanwhile.
2. When the check finds no differences, the lists, then the Inbox, then the chats
   go to the database, each through the same checks as when a person
   [chooses Database](#where-the-lists-are-read-from).
3. Refused, the hub stays on the files and tries again by itself: after 1 hour,
   then 2, 4, 8 and then every 12. Where a difference was the reason, the files
   are compared again first. The reason is in `GET /api/health`, under
   `database.lists.refused` (`inbox`, `chats`).

**Full copies.** The three switches and all their tries share one full copy: the
one from before the import when it is less than a day old, else one more
(`switchCopy` in `state-database.json`). So there is one, at most two. A copy is
the state folder packed, without what [is left out](#switching-on-and-off).

**Turning it off.** Close Ensemble, add a line to `settings.json` in the state
folder (`~/.ensemble`), and start it again:

| In `settings.json` | What it does |
|---|---|
| `"database": false` | nothing is written to the database or read from it |
| `"readListsFrom": "files"` | the lists come from the files (`readInboxFrom`, `readChatsFrom`: the Inbox, the chats) |
| `"readListsFrom": "side"` | the same, and the database is compared with them |
| `"indexer": false` | the indexer helper stays off |

With several copies of the hub (`hubCopies`), all of them follow the file only
after Ensemble was closed.

**A `settings.json` that cannot be read** (a missing comma): the hub starts
without the database, says why in `GET /api/health` under `database.settings`,
and goes on once the file is correct and Ensemble was started again. When
another setting is saved before that (an open page saves its theme by itself),
the unreadable file is kept beside the new one as
`settings.json.unreadable-<date>-<time>`, and the new one says
`"database": false`, as the old one may have. To have the database on again,
copy your other lines (such as `readListsFrom`) from the kept file, take
`"database": false` out and start Ensemble again.

The hub never changes a value that is written there. Take the line out again and
the hub decides by itself once more. `state.sqlite3` can be deleted while
Ensemble is closed and `database` is off: the files hold everything.

**What counts as chosen.** `settings.json` holds these four (`database` and the
three reads) only when a person chose them, or when the hub's own switch wrote
`"database"` for a read. Versions before this one wrote every setting into the
file with any save, `"database": false` too. The hub knows such a file by the
missing `databaseChoices` mark and by the many settings in it, and does not take
the old default for a choice, unless `state-database.json` shows that the
database was on once and was switched off, or that a read was on *Side by side*
or *Database* once. What it cannot tell: somebody who typed `"database": false`
into a file that an older version had written, where it stood already; and
somebody who, back on an older version after this one had run, switched the
database on and off again there. The
choices are kept in `state-database.json` too (`chosen`), so that an older
version that runs in between does not undo them.

## What it holds

One SQLite file, `~/.ensemble/state.sqlite3` (WAL, readable by its user only).

| Held | File |
|---|---|
| A task's or PO chat's room, and its messages | `rooms/<id>.json`, `rooms/messages/<id>.jsonl` |
| Its points, threads and sends | `points/`, `threads/`, `sends/<id>.json` |
| The queue of messages between POs | `po_messages.json` |
| The mark of the cards' repeat rule | `ask-repeats-since` |
| The projects and the board lists | `projects.json`, `boards.json`, `closed_projects.json` |
| What each project's own folder says of it | `project.json` in the project's folder, outside the state folder (not part of the rebuild) |

Not held: the `.prev` copies of files, `cards.json`, `gone-sessions.jsonl`, the
settings, usage readings, input records and the other small files, the agents'
own transcripts, and the turn index (`cache/turns.sqlite3`, a database of its
own).

## How a save gets there

1. The save writes its file, then calls `state_db.note(area, room_id)`. That
   puts the file's name on a list. It never raises and never waits.
2. One thread, the only one that writes the database, reads the file and brings
   its rows up to date. Saves close together are one write. A message log that
   only grew is read from where it ended; one that was written again is told
   with `whole=True` and read whole.
3. At a start the thread compares each file's time and size with those its rows
   were read from, and reads the ones that differ. That covers a crash, a stop,
   and an older version that ran in between.

The database is thus a moment behind the files, never ahead of them.

A new kind of record that must be held gets its line in `state_db.FILES` and is
told with `note`; records saved through [the chat store](changes.md#the-chat-store)
are told there already.

## Schema

| Table | A row per | Beside its columns |
|---|---|---|
| `files` | file held | the time and size it was read at; its bytes, only when the rows cannot give them back |
| `chats` | room file | `head`, the whole file |
| `messages` | line of a message log | `body`, the line |
| `points` | point of a ledger | `body`, its text in the ledger |
| `projects` | project | `body`, its text in the list |
| `records` | any other file | `body`, the whole file; for a ledger, what is around its points |
| `facts` | room file | what the lists say from its messages (`list_facts.py`) and which of them the Inbox looks at (`inbox_facts.py`), and the versions of the code that worked it out |
| `project_files` | project's own `project.json` | its bytes, with the time and size they were read at |

The texts are exact slices of the files, so putting them together again gives
the same bytes. The other columns are read from those texts, for queries.

**Migrations.** `state_db.MIGRATIONS` is a list; `PRAGMA user_version` counts how
many of them a file has had, and opening it runs the rest, each in one
transaction. To change the schema add an entry at the end; never edit one that
was released. A database with a newer version than the code knows is not
touched: the writing stops, the files carry on.

## Switching on and off

The first start after switching on makes a full copy of the state,
`backups/before-database-<time>.tar.gz` (also `ensemble db copy`). If that
fails, for example for want of space, a folder that cannot be read or a link to
something that is not there, nothing is written to the database. Not in the copy:
logs, caches (but for the turn index), video captures, their speech tools (`capture-tools/`), the other `backups/`, the program's own
folders, the terminal host's `pty-host.json`, `pty-host-start.json`,
`pty-test.html` and `pty-*` folders, and `hub.lock`. It does hold the hub's
access token and settings, and is readable by its user only. Then
the past history is copied in.

**The import of the past history** (#492) is the first filling of the database
from every file held, at about half speed so that the hub stays quick. It runs
on the database's own thread; no page and no save waits for it.

- It starts only where there is room: twice the size of the files held (less
  what the database takes already), the full copy when that is still to be made,
  and 1 GB to spare. Without it no copy is made and nothing is written; the
  reason goes to the PO.
- It goes 20 files at a time, each lot in one transaction with the time and size
  the files were read at. After a stop, a crash or a restart it goes on with the
  files that are not in. If its full copy was deleted meanwhile, it makes a new
  one first.
- When everything is in, the check below runs at once. The PO gets one message:
  how many files, how long, where the full copy is, and what the check found.
  A hub that ended before the check does it at its next start.
- A hub filled before there was a record of the import is only compared: no
  check of the room, no second copy.

It is done once. A database that was deleted or put aside is filled and compared
again in the same way, with the same check of the room, and with a new full copy
when the old one is gone. `checked` in its record means that it was compared, not
that nothing was found: `lastCheck` and `cleanSince` say that.

Switching off ends the writing and leaves the database where it is. Switching on
again makes a new full copy, and reads what changed meanwhile. The newest three
full copies in `backups/` stay; an older one is deleted only when the new one is
whole. A copy written elsewhere with `ensemble db copy --to FILE` is never
deleted. What a copy cut off by a stop left behind (`.part`, `.turns`) is cleared
before the next one; nothing else in `backups/` is touched.

## Where the lists are read from

The hub moves the lists to the database [by itself](#on-by-itself), unless a
person or the PO chose: the setting `readListsFrom` (`PUT /api/settings`), or
*Task and project lists* under *Where the hub reads from* for those who see it.
It counts only while the database is on.

| Choice | The lists show | The database |
|---|---|---|
| Files (`files`, until the hub has moved them) | the files' answer | is not read |
| Side by side (`side`) | the files' answer | is compared with it, in the background |
| Database (`database`) | the database's answer | is read |

Changes to a task or a project always read the files, and the files are written
whatever is chosen. So choosing *Files* again takes effect at once and loses
nothing.

**Side by side** compares what the lists are made of: each task's record with the
facts of its messages, and the project list. Only a task that changed is looked
at again. What differs is looked at up to three times, because it may be moving.
A difference goes to `lists-differences.jsonl` in the state folder (the newest
2000; a value under a name with token, secret, password or API key in it is
hidden, but up to 80 characters of a message can be in it), which *See them*
(`GET /api/database/differences`) shows as text. The PO is told of the first.
A database that cannot be read (a damaged row) is one too, `(not read)`: nothing is
compared until it can be read again.

**Choosing Database** is refused while the writing is off, stopped, filling or
checking, or when the last check found differences or was made by another version
of the facts. Otherwise the hub makes a full copy, runs the round trip in a
program of its own, compares side by side once, and only then changes the
setting. The files are read until that is done. Choosing something else
meanwhile drops it. So does switching the writing off: on again, the lists are
read side by side until the hub has made the checks once more. `"database"` written into the settings by hand counts as
side by side until then too.

**Falling back.** The database answers only while it is up to date with the
saves and `state_db.may_read()` is true. At any other moment (the writing
stopped, a check found differences, a save not in it within a second) that one
answer comes from the files, and it goes back by itself. `fellBack` counts them.
Once a list waited that second in vain, the next ones take the files at once
until those saves are in. After a check that put the database right, everything
is read from it again.

**The facts.** What a list says from a chat's messages (its last activity, its
last message and so on) is worked out from the messages once and carried on with
each new one. A change to that code needs a higher `list_facts.VERSION` (and
`chatroom.CARDS_VERSION` when the kept cards change): the next start then works
all of them out again and runs a check. `tests/test_list_facts.py` fails when the
code changed and the version did not.

`GET /api/health` has it under `database.lists`: `from`, `switching` (`copy` or
`check`), `side` (`since`, `compared`, `differences`, `told`), `refused` with its
reason, for a day, `switched`, `filesNow` with why the files are read just now,
`fellBack` and `lastFall`.

### The Inbox and "needs you"

*Inbox* is a row of its own, with the same three choices, checks and way back
(the setting `readInboxFrom`; `database.inbox` in `GET /api/health`). It covers
the open cards, the points and the asks of the Inbox, and the "needs you" of the
board. The lists can come from the database while the Inbox comes from the
files, or the other way round.

The code that decides what waits for the person (`attention.py`, `asks.py`,
`inbox.py`) is the same for both. It asks `db_inbox.py` for the rooms and their
ledgers. From the database a room holds only the messages that code looks at:
the last one, each agent's newest completed report, every message that may hold
a question, and what counts since the person last wrote: the reports, each
agent's newest message to each addressee, and a few that only say when an agent
last spoke. Agents who talk to each other for days add none. A test holds the
answers from those against the answers from the whole chat.

- **Side by side** compares, for each chat that changed, the answers worked out
  from both, and then its ledger of points. Differences go to
  `inbox-differences.jsonl` (`GET /api/database/differences?of=inbox`).
- **Falling back** is as above, but one Inbox asks for hundreds of rooms: after
  a miss the files answer for the next 2 seconds. A row that is not what the hub
  wrote is a miss like any other.
- **One moment.** The facts of a chat and its messages are read in one read
  transaction (`db_lists.moment`): the places in the facts name lines of the log
  as it was then.
- **The facts** have their own version, `inbox_facts.VERSION`. Raise it when
  `fold` keeps something else or `asks.py` finds questions another way;
  `tests/test_inbox_facts.py` fails when the code changed and the version did
  not.
- **Not in the database:** the agents' own transcripts. A one-agent chat's cards
  that are only in its transcript are read from there, as before.

### Chats

*Chats* is a row of its own there (`readChatsFrom`), with the same three choices,
the same way to *Database* and the same falling back. `db_chats.py` reads them.

A chat's page, one message, an older page and what a link to a message needs are
read by their place in the chat, so a long chat costs no more than a short one.
A chat of a finished task is not read whole. A chat an agent works in is
followed all the time: its status (what waits for you, its points) comes from
the hub's memory, and the messages sent to the page from the database. The threads are not
stored: they are worked out as before, from the messages, the points' ledger and
the threads' record as the database holds them.

Every read checks that the chat's files have the time and size their rows were
read from, and that the last message is at its place. When a save came in
between it is tried once more, and then the files answer. Changes to a chat
always read the files.

A page asks for its chat every 2 seconds. While the chat's files, the database and
its count of repairs are what they were, SQLite is not asked again: the last
chats found the same are remembered, with the few rows picked out of each (the
hub's own, the question cards). Anything new is read with one statement. The
settings and the database's status are opened again only when their files changed
(`durable.read_kept`).

**Side by side** compares a chat after it was shown: its messages (after the
first time only the new ones) and, in a chat with threads, the ledger and the
threads' record. Choosing *Database* compares every chat first. How
many could not be compared (a damaged line, no log of its own; the files answer
for them) is in the hub's log and as `switched.notCompared` in
`GET /api/health`. An older message that goes wrong in the database alone is not
seen by side by side after the first time; the nightly check, which compares
everything, finds it. The differences
are in `chats-differences.jsonl`, shown by *See them*
(`GET /api/database/differences?of=chats`). `GET /api/health` has it under
`database.chats`, with the fields above.

### What stays in memory

While the lists, the Inbox and the chats are **all three** read from the database,
the hub keeps no whole chat in memory (`dashboard.chats_leave_memory`), but for
the few that are open now. There is no setting for it: put any one of the three
back to *Files* or *Side by side*, and the hub holds every open chat again, as
before, without a restart. Every room read and write asks this, so the settings
are read once for it; when they or the database's status cannot be read (no file
handles left, a Windows sharing error), the answer is the last one read
(`dashboard._read_from`): the request goes on, and the hub does not read every
open chat again for a moment's failure. Switching does read them again, once
(about 0.5 s for 137 open chats of 90 MB).

A chat's messages then stay in its log (`<room>.messages.jsonl`). The hub knows
where each line begins, and where its notices, cards and reports are, and reads
the lines it needs (`chat_log.py`). It is the log and not the database that a
change to a chat goes by, because the database can be a moment behind. A chat
whose log cannot be used when it is first read is held whole. When a log cannot
be read later on, the hub tries three times and then fails that one request; the
log on the disk is left as it is, and the next read tries again. A chat is read
before the lock every chat's writes share is taken, not under it: an agent's
`chat_read` reads only what came after the last one, and taking a message back
copies the log without that line. The messages that are new to the agent are
still read under that lock (a whole 33 MB chat: about 0.2 seconds), and a chat
the hub has not read since it started is read under the lock of the room index,
which a write needs too.

A chat that is open on a page is asked for again every few seconds, so the
messages read of it are kept while it is looked at: at most eight chats, up to
64 MB of their logs together (at most about 160 MB in memory), and until three
minutes after the last look (`chat_log.viewed`). What does not fit is read from the log each time.

What stays is each chat's head and card, the points' ledgers, the Inbox's rows, and the
threads of the chats that were opened, with their sessions' balloons
(`threads._INDEX`): those are made from the session files and take seconds to
make again. Once a minute the hub gives the memory it has freed back to the
system (glibc only).

## When something goes wrong

**The writing fails** (disk full, a damaged database, a file that cannot be
read): it stops on this hub, the files are written as before, and the PO is told
once. `database.stopped` in `GET /api/health` has the reason. After a failure
that broke nothing (no room, a locked file, a file system without what sqlite
needs) the hub starts the writing again by itself every 6 hours, with the full
copy it has (`again` in `stopped`). A damaged database stays off over restarts
until a person switches it on again or `POST /api/database {"do": "start"}` is
sent: it is then put aside as `state.sqlite3.damaged-<time>` and filled again.
Without the switch in Settings: close Ensemble, delete `state.sqlite3`,
`state.sqlite3-wal`, `state.sqlite3-shm` and `state-database.json`, and start it.

**The files look lost or damaged.** The database follows the files, so a loss
must not be followed. When a start or the check finds `projects.json` or
`boards.json` gone or empty, a held JSON file that no longer parses, a message
log that is empty now, more than 20 files gone, or a whole folder of more than
three, the writing stops with that reason and the database keeps what it had.
`{"do": "start"}` then means "the files are right as they are", for this loss
and not for a later one; the setting switched off and on again does not. This is a net, not a promise: a few files
gone, or a file cut but still readable, are followed like any change, and so is
whatever a running hub saves.

**The check** makes every file again from the database and compares it, byte for
byte, with the one on the disk, and the columns with the texts. It runs at the
end of the import, at the first tick after 03:00, and on `POST /api/database {"do": "check"}`. Differences
are written to `state-database-differences.jsonl`, told to the PO, and put right
from the files. `state_db.may_read()`, which every reader of the database asks
first, is false until a check finds none. A file no check could read counts as
"not compared", not as a difference.

`GET /api/health` has it under `database`: `state` (`off`, `copying`, `filling`,
`starting`, `catching up`, `on`, `checking`, `stopped`), `lastCheck` with the
number of `chats` it compared and the files it could not (`notCompared`), `import`
(`files`, `runs`, `seconds`, `began`, `finished`, `checked`, and while it runs how many are
`done`), `copy` with its path, `cleanSince`, `stopped` with its reason, `mayRead`.
`told` on `lastCheck` or `stopped` is there only when the PO was told of it. A
check from before the writing was last started is left out. A stop that the full
disk does not let into that file is kept in memory until the hub ends. Between starts it is kept in `state-database.json`.

## The way back

To read the lists from the files again, choose *Files*. As long as the files are
the master, going back altogether is switching the database off:
the files are whole and current, also for an older version of the hub. Such a
version finds the database off and works from the files; this one, started again
after it, compares everything anew before it reads from the database.

If the files themselves are lost or damaged, they can be made from the database
alone. **Stop the hub first, and do not start it before the rebuild:** a hub
that starts reads the files into the database (a hub run as a service starts by
itself).

| Command | What it does |
|---|---|
| `ensemble db status` | How it stands |
| `ensemble db check` | Compares every file with the database; reads only |
| `ensemble db rebuild --to DIR` | Writes every file held into an empty folder |
| `ensemble db rebuild --in-place` | Writes them into the state folder. It refuses while a hub runs on that folder, and when that cannot be told |
| `ensemble db copy [--to FILE]` | The whole state in one archive |
| `ensemble db roundtrip` | Files, a new database, files, and every byte compared; reads only |

`--state DIR` before the word takes another state folder than `~/.ensemble`. On
Windows, and in a clone, run `python state_db.py ...` instead of `ensemble db
...`; with the built app, `ensemble --run state_db ...`.

A running hub keeps `hub.lock` in its state folder locked, whatever started it and
on whatever port; the system lets go of it when the hub ends, also after a crash.
The in-place rebuild refuses while it is locked, and while something answers on
the hub's port. When the file is gone or cannot be locked, it cannot be told
whether a hub runs, and the rebuild refuses too: use `--to DIR`, or add
`--hub-stopped` when you are sure. A hub that starts during a rebuild waits up to
15 seconds for it.

The files and folders it makes are readable by their user only. In place, a file that changes is kept in `backups/before-rebuild-<time>/` first,
and a file the database does not hold is left alone and named. It refuses when a
file is newer than its rows, because the database may have missed the last saves;
`--force` writes over it.

To go back to the full copy instead: stop the hub, move `~/.ensemble` aside, and
unpack the archive into a new `~/.ensemble`. What was saved after the copy is not
in it, and logs, caches and video captures are not either (move `captures/` over by hand, and
`capture-tools/`, or set the speech tools up again).

`tests/test_state_db.py` covers all of this, `tests/test_db_lists.py` and
`tests/test_list_facts.py` the reading of the lists, `tests/test_db_inbox.py` and
`tests/test_inbox_facts.py` that of the Inbox, `tests/test_db_chats.py` that of the chats. Before a change to `state_db.py` is
released, run `ensemble db roundtrip` on a copy of a real state as well.

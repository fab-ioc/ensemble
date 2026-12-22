# The indexer helper

A second program beside the hub (`indexer.py`, #493, P547 step 8) that reads the
agents' transcripts and the rooms' chats as they grow, and keeps what the session
list and the search need. The hub starts and watches it (`index_reader.py`). It is
there so that this reading does not happen in the hub, where it holds up the pages
and keeps every chat's words in memory.

It runs while [the database setting](database.md) is on (Hub Settings,
*Experimental*, *Save to a database as well*). `"indexer": false` in
`settings.json`, or `PUT /api/settings {"indexer": false}` from the page or the PO,
keeps it off alone. Without it the hub reads everything itself, as before.

## What it keeps

One SQLite file, `~/.ensemble/cache/index.sqlite3` (WAL, readable by its user
only). It is made from other files, so deleting it loses nothing: the next start
reads everything again (5 GB of transcripts: about a minute and a half). It is not
in the full copies of the state.

| Table | Holds |
|---|---|
| `files` | Each transcript: how far it was read (`off`), the bytes just before that (`mark`), and its facts there: folder, first and last words, usage per model, Jira tickets, or a Codex session |
| `chunks`, `chunk_fts` | Which transcript holds which three-letter pieces (FTS5 trigram, without the text) |
| `rooms`, `msgs`, `msg_fts` | Each room's spec and messages, as the search shows them |

What is read from a line is defined once, in `transcript_facts.py`,
`agents/codex.py` (`Rollout`) and `global_search.py`, and used by the hub's own
readers and the helper alike.

**`indexer.VERSION`**: a change to what is kept needs the next number; the file is
then made again. A test holds a digest of that code and fails when it changes.

## The answers are the same

`index_reader.py` gives an exact answer or none; on none the hub does as it does
without the helper.

- **The session list.** The facts are of the transcript up to `off`; the hub reads
  on from there itself. A file that was replaced or cut, or that has a new time at
  the same size, is read whole by the hub until the helper has read it again. The
  limit: a file that grew and was also changed further up, with its last 64 read
  bytes still in their place, counts as only grown. Nothing in the hub writes in a
  transcript that way; the agents only add to them.
- **The search, quick half.** Rooms and messages come from the index; a room whose
  file changed since is read by the hub. More than 40 changed rooms: all are read
  by the hub.
- **The search, transcripts.** The index only leaves out files that cannot hold the
  words; the same search as before reads the rest. A file not read to its end, or
  changed since in any way, is never left out. Nor is one with a word of 20,000
  letters or more (a picture's bytes, not indexed).

## The process

The hub starts it with its settings as one JSON line on its input. The end of that
input is the end of the hub, and the helper ends too. It runs at a low priority,
looks every second at what changed, commits every 4 MB, and writes how many files
are left on its output, at least every 5 seconds.

- **It dies or hangs** (silent for 5 minutes; killed when it does not end within
  3 seconds): it is started again after 2, 5, 15, 60, then every
  300 seconds. The hub answers without it meanwhile.
- **One per state folder**: `cache/index.lock`, held while it runs. A second one
  ends with exit code 3.
- **A damaged file** is removed and made again.
- **The setting goes off**: the helper ends and its file is removed. A hub that ends
  keeps the file, so the next start reads only what is new.

`GET /api/health` has it under `indexer`: `state` (`off`, `reading`, `on`, `down`),
`left` (files still to read), `starts`, `pid`, `lastError`. Its errors are in
`logs/indexer.log`.

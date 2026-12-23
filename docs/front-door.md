# The front door

The hub's port can be served in two ways (#500, P547 phase 3):

- **today's server alone** (the default): Python's own threaded HTTP server in
  `dashboard.py`;
- **the front door**: Starlette on uvicorn (`front_door_app.py`). It answers
  every request itself. Today's server is only the fallback: it takes requests
  with the setting off, or when uvicorn stops.

## Turn it on

1. The downloaded app has its packages inside: go to step 2. For a hub run from
   a clone, install them (Python 3.11 or newer) for the Python that runs it:

   ```sh
   python3 -m pip install --user --require-hashes -r requirements-front-door.txt
   ```

2. Set `"frontDoor": true` in `~/.ensemble/settings.json` (or
   `PUT /api/settings`), or start the hub with `ENSEMBLE_FRONT_DOOR=1`. The
   variable wins over the setting; `0` turns the front door off.
3. Restart the hub. The choice is read once, at start. The log says
   `[front door] on: starlette …` when it is in use.

To undo it, set `"frontDoor": false` and restart. Nothing it does is stored.

With a package missing, or of a version it cannot work with, the hub says so
once in its log, with the command to run, and starts with today's server. If
uvicorn stops while the hub runs, today's server takes the port back.
`/api/health` says which it is: `frontDoor` has `wanted`, `on`, `missing` (the
packages this Python lacks) and `error` (why it is not in use). A package that
is there but incomplete is named only in `error`.

## What the front door answers

Everything: reads (the pages and their files, the lists, chats, files, git,
settings), writes (sends, cards, tasks, settings, uploads, the agents' tools and
hooks, a terminal's input, feedback, the restart and the update) and streams (the
live line, terminals, downloads, captures' videos). [The whole list](requests.md)
comes from `request_kinds.py`. An address the hub does not have, or a request that
is not valid, gets today's own refusal.

There is no second copy of an answer's code. The front door gives the request to
today's own `Handler`, without a socket, but with the client's own address and the
address the client connected to: it runs its access check, its startup answer and
its `do_GET`, `do_POST`, `do_PUT` or `do_DELETE`. So "is this from this machine?",
"which program sent it?" and "which origin is the hub's?" read what they always
read, and no header (`X-Forwarded-For` or another) can say who the client is. A
read's or a write's answer is kept in memory and sent; the rest is sent as it is
written (below). So both servers have one set of rules (token, origin, this
machine only, page only, a room's token, who may restart), one way to save, and
one answer.

- `/api/changes` and `/api/events` are answered on the front door's own thread;
  an open live line holds no thread.
- Every other read runs on a thread of its own, because it may wait for a file,
  git or a lock. A free one is used again and ends after 15 idle seconds. There
  is no limit, so a stuck read holds up no other.
- A read that fails ends the client's connection with no answer and leaves its
  traceback in the log, as on today's server.
- A question (`POST`) from a client without access is refused at once, without
  waiting for its body; today's server waits up to 10 seconds for it first. A
  client with access has 30 seconds to send the whole body, then its connection
  ends without an answer; today's server waits without a limit.
- `/api/metrics`, the `[slow]` lines and a read that stops because its client
  left work as on today's server.

Writes, beside that:

- A write runs to its end also when its client has left, with what it does after
  its answer: an agent's hook hangs up without reading it.
- Its body is read as it arrives, so an upload is never held whole in memory. It
  may take any time, but after 120 seconds without a byte the write ends as one
  that did not arrive; today's server waits without a limit.
- Its answer leaves as soon as it is complete. The next request of the same
  connection waits until the write's handler has ended, as on today's server.
- An upload refused before all of it came gets its answer at once; the rest is
  read and dropped before the connection ends, within today's limits, so the
  answer is not lost to a reset connection.
- A write without access is refused without waiting for its body.

Everything else is sent as it comes:

- These are terminal streams, downloads, videos (with their byte ranges), unknown
  addresses, and requests that are not plain: a chunked body, a read with a body it
  should not have, a question (`POST`) without a length or longer than 1 MiB, a
  target that is not a plain path (`http://host/…`, `//…`), a request line over
  64 KiB, too many headers, a method the hub does not have.
- The `Handler` reads the request from its first line, so every refusal is
  today's own, and what it writes is sent as it writes it. No file is held whole:
  the `Handler` waits while a megabyte is still to be sent.
- Each holds a thread until it ends, as on today's server: an open terminal view
  holds one.
- When the client of a `GET` has left, its `Handler` learns it at its next write
  and stops. A terminal stream writes at least every 15 seconds. Any other method
  runs to its end.

## What differs for a client

- uvicorn refuses with its own plain `400` what it cannot read as HTTP (`HTTP/0.9`,
  a `Content-Length: +0`).
- A request line of another version (`GET / HTTP/2.0`) gets no answer, only the end
  of the connection. Today's server sends an error page without a head first.
- uvicorn sends no `100 Continue` before a request without a body.
- An answer today's server sends without a length arrives in chunks
  (`Transfer-Encoding: chunked`); it still ends with the connection.
- A client that shuts down its sending side and waits for the answer gets
  none: the front door takes the end of its input as the client leaving.
- A custom status phrase becomes the standard one.

No browser and no agent of the hub depends on any of these.

## What it costs

Measured on a copy of a real hub, 2026-12-23, with the reads answered here
(#502), today's server -> front door, in ms:

| Endpoint | 1 client, median | 1 client, p95 | 8 clients, median | 8 clients, p95 |
|---|---|---|---|---|
| `/api/health` | 0.8 -> 1.5 | 1.4 -> 2.1 | 9.9 -> 16.8 | 19 -> 29 |
| `/api/changes` | 0.3 -> 0.4 | 0.4 -> 0.5 | 2.0 -> 8.0 | 3.3 -> 10 |
| `/api/live` | 0.8 -> 1.3 | 0.8 -> 1.5 | 5.3 -> 9.2 | 11 -> 16 |
| `/api/attention` | 0.8 -> 1.4 | 1.0 -> 1.6 | 6.5 -> 12 | 31 -> 35 |
| `/api/projects` | 11 -> 16 | 28 -> 38 | 218 -> 229 | 270 -> 298 |
| `/api/sessions` | 16 -> 22 | 34 -> 39 | 89 -> 246 | 213 -> 374 |
| `/` | 3.4 -> 4.3 | 7.7 -> 8.3 | 41 -> 53 | 66 -> 80 |

A recorded session of the pages (2860 reads per server), replayed at three times
its pace: median 36 -> 68, p95 632 -> 539.

The writes (#503), one client, 2026-12-23, `tools/front_door_writes.py
--snapshot --rounds 30` on a copy of a real hub; 30 to 210 of each kind:

| Write | median | p95 |
|---|---|---|
| `PUT /api/settings` | 1.0 -> 1.5 | 1.3 -> 2.1 |
| `POST /api/room/workflow` | 1.2 -> 1.8 | 1.9 -> 3.0 |
| `POST /api/room/attachment` | 1.2 -> 2.6 | 2.0 -> 3.6 |
| `POST /api/room/say` | 2.6 -> 3.6 | 13 -> 14 |
| `POST /api/files/upload` | 4.9 -> 6.5 | 30 -> 32 |
| `POST /api/room/ask` | 22 -> 23 | 35 -> 36 |
| `POST /mcp` | 32 -> 43 | 85 -> 105 |
| `POST /api/attention/done` | 84 -> 93 | 105 -> 120 |
| `PUT /api/backup/now` | 1622 -> 1639 | 1745 -> 1742 |

Over all kinds the middle of the added medians is 0.6 ms (0.0 with today's
server on both sides).

So one small answer costs about half a millisecond more, a board list about
six. Many at once cost more: the front door is one thread in today's server's
process, and each step of an answer waits while another thread holds the
interpreter. The session list with eight clients shows it most, and did before
the reads moved here (60 -> 260 in #500). A front door in a process of its own
would not have that wait.

## In the app builds

The release Action installs `requirements-front-door.txt` (pinned, by hash,
wheels only) into the building Python and `packaging/ensemble.spec` puts the
packages in the app; without them the build stops. They are all pure Python,
the same on every system. The only compiled files they bring along are two of
Python's own small modules (`_interpreters`, `_interpqueues`, through anyio). A new
version of a package is a new pin, and one that names modules by string needs
them in the spec's `FRONT_DOOR` list.

`tests/release_front_door_smoke.py --exe PROGRAM` starts a built app with the
front door on, asks its pages and endpoints and the live line, and asks the same
with it off. The Action runs it on Windows, macOS and Linux.

## Checks

- `ENSEMBLE_FRONT_DOOR=1 python3 -m pytest -q tests -k "not _cdp"` runs the
  suite against the front door: also the hubs a test makes itself, on a
  `ThreadingHTTPServer` with the hub's `Handler`.
- `python3 tools/front_door_compare.py` asks both servers of one hub, on a copy
  of the state, the same reads, and prints what differs and both times.
- `python3 tools/front_door_writes.py` sends the same writes, a list with every
  kind of write, to two hubs on two copies of one state, one with each
  server, and prints which answers and which saved files differ and both times.
  `--control` runs today's server on both sides, `--snapshot` takes a copy of the
  live state. It runs itself with no network and may write only to its own folder.
  Writes that would reach a program, Slack or a push service are sent so that they
  are refused.
  What the hub typed into an agent is compared line by line, not in its order: a
  thread types the lines that wait, on either server a little sooner or later.
- `ENSEMBLE_FRONT_DOOR=1 python3 tools/speed_gate.py main BRANCH` is the speed
  check with the front door on for the branch. It times each answer at the front
  door, so its own time counts. If `main` has the front door too, both sides use it.

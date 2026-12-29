# The hub's own readings: `/api/metrics` and `/api/debug/stacks`

The hub answers what it is doing without a debugger (#485, P547 phase 0).
These readings are a **contract**: later work (#497, the step-13 checkpoint of
the scaling plan) measures memory and latency with them. Fields are only ever
added; none is renamed, retyped or dropped. A change that would need that
raises `schema` instead.

## `GET /api/metrics`

JSON, cheap to ask at any time (it walks no cache, only counts them). It is
behind the same access rules as every other `/api/` read.

| Field | Type | Meaning |
|---|---|---|
| `schema` | int | `1`. Raised only for a change that is not an addition. |
| `pid` | int | The hub's process id. |
| `uptimeS` | float | Seconds since the hub started. |
| `windowS` | float | The window the `endpoints` readings cover: `900` (the last 15 minutes). |
| `rssBytes` | int or null | Resident memory now (Linux `/proc/self/statm`, Windows working set, else `ps`). Null where it cannot be read. |
| `rssMb` | float or null | `rssBytes` in MiB, one decimal. |
| `rssPeakBytes` | int or null | The highest resident memory since start (`ru_maxrss`). |
| `threads` | int | Live Python threads (`threading.active_count()`). |
| `mallocArenaMax` | int or null | The cap on glibc's malloc arenas: 2, set by the hub at start (fewer arenas hold less freed memory; `MALLOC_ARENA_MAX` in the environment wins). Null where it is not set (not Linux/glibc). |
| `openRequests` | int | Requests being answered now. |
| `oldestOpenS` | float | Seconds the oldest open request has been running (0 with none). |
| `open` | list | Up to 20 open requests, oldest first: `{route, s}`. |
| `requestsTotal` | int | Answers since start, all endpoints. |
| `goneTotal` | int | Requests since start whose client had gone before the answer (see below). |
| `endpoints` | object | Per endpoint (busiest first), over the window: see below. |
| `caches` | object | Per named in-process cache: see below. |

### `endpoints`

Keyed by route: the method and the path without its query, e.g.
`GET /api/room` for `GET /api/room?id=room-1`. An id in an API path
(`room-…`, `proj-…`, hex ids, numbers) becomes `:id`; a static file is
`/static/*`; any other path that is not a page or an API path is `other`. At
most 200 routes are kept apart; the rest are counted under `other`.

| Field | Meaning |
|---|---|
| `count` | Answers within the window. |
| `gone` | Of those, how many found their client gone. |
| `p50Ms`, `p95Ms`, `maxMs` | Time to answer, milliseconds, over the window. |
| `totalCount` | Answers since start. |

### `caches`

Keyed by the cache's name (`module.what`, e.g. `chatroom.index`,
`threads.pointMentions`). Every field but `entries` is present only where it
applies.

| Field | Meaning |
|---|---|
| `entries` | Entries held now. |
| `limit` | The most it keeps (the oldest goes first). |
| `weight`, `weightLimit` | For a cache bounded by weight (`threads.balloons`: balloons held), the weight now and its budget. |
| `maxAgeS` | Entries older than this go (on a write, and by a sweep every 30 s). |
| `evicted` | Entries the limits let go since start. |
| `hits`, `misses` | For a memo (`lru_cache` or `text_memo`): lookups answered from it, and not. |

A cache is listed while it exists; the bounded ones register themselves
(`bounded.py`), and the rest (the turn and room-status caches, cold rows,
file facts, the `lru_cache` memos) are added in `dashboard.py`
`_register_cache_readings()`. A field that does not apply is left out, never
sent as `null` (cold rows and file facts have no `limit`).

#### Left without a limit, on purpose

| Cache | Why |
|---|---|
| `points._ADOPT_SEEN` | Dropping a room would let its last unanswered message be adopted as a point again; one room id per room, a few bytes each. |
| `dashboard._GIT_STAT_FIRST`, `project_docs._LIST_BUILDS` | Locks: dropping one that is held lets two builds run at once. One per git root / document list. |
| `filefacts._FACTS` (`filefacts.facts`) | Mirrors the facts file on disk; pruned of files that are gone only once per process (at its first compaction), so it grows only with files seen since the start. About 8 MB. |
| `dashboard._COLD_ROWS` (`dashboard.coldRows`) | Pruned to the rooms that still exist on every build. |
| `dashboard._TURNS_CACHE`, `dashboard._ROOM_STATUS` | Already capped by their own code (`dashboard.turns`, `dashboard.roomStatus` show the cap). |

## `GET /api/debug/stacks`

Plain text: every thread's Python stack, the request it is answering (if any)
and for how long. For a hub that froze, where `py-spy` would need root.
**Loopback only**: any other client gets `403 {"error": "loopback_only"}`.

```
curl -s http://127.0.0.1:8765/api/debug/stacks
```

## A client that left

A page whose poll gave up (after 8 s) or that closed asks for nothing any
more. The slow reads a page polls (`GET /api/room`, `/api/room/channel`,
`/api/room/thread`, `/api/rooms`, `/api/projects`, `/api/sessions`,
`/api/attention`, `/api/inbox`) look at their socket at their check points
(at most every 0.2 s) and stop there when the client has gone. The hub
writes no traceback for it; the endpoint's `gone` and `goneTotal` count it.
Work other requests wait for or keep (a shared, cached build) always
finishes.

## `[held]`: what held a slow moment

A `[slow]` line in the hub's log (an answer of 5 s or more) says how long the
answer computed and waited, not for whom it waited. When a request has been
open for 2 s, the hub looks for 3 s at what every thread does and writes one
`[held]` line (`slow_watch.py`, ED-535): how many requests were open that
long, then up to 6 threads, each with its processor time, how often it got its
turn, and the functions it was in most: the busiest first, then the slow
requests, the longest first, also those that only wait, then the next busiest.
Then it rests for a minute. Processor times need Linux; elsewhere the line has
the functions only and begins with the slow requests. It holds
function names, endpoints with their ids masked and the first two words of a
thread's name: no chat text, no names, no paths.

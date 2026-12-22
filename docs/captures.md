# Video captures: storage and its addresses

Experimental: with the Experimental switch off, every address here answers as
an address that does not exist. `captures.py` stores the recordings of a browser
tab; nothing on a page uses it yet.

A capture is one folder under `~/.ensemble/captures/`, never in a project's
folder: a project's backup commits and pushes its files, and a deleted video
would stay in that history. Its project is a field. It can be empty, set, changed
or cleared at any time, also while recording, and no file moves. When its project
is closed the capture reads as unassigned; nothing is deleted.

## Recording

1. `POST /api/captures/start` `{name, project, type}`, all optional. `type` is
   `video/webm` (what is assumed) or `video/mp4`. The answer's `capture` has the `id` and
   `pieceMax`. Refused with `507` and a sentence when under 1.94 GB is free: three
   hours of recording (480 MB each) and the 500 MB the hub keeps for itself.
2. `POST /api/captures/piece?id=<id>&n=<number>`, the piece as the body, at most
   16 MB, numbered from 0. In any order; one sent twice is answered
   `already: true` and changes nothing. A repeat is known by its number and size alone,
   so never use a number again for other bytes. `507` once under 500 MB would be left.
3. `GET /api/captures/status?id=<id>[&pieces=<how many were made>]`: `missing`
   (at most 1000 numbers), `missingCount`, `received` and `next`, the first number
   not used yet. `takesPieces` is false once a finish has begun: nothing is missing
   then, and only finishing again or deleting is left. Ask it after a hub restart, and send what is missing.
4. `POST /api/captures/finish` `{id, pieces, length}`, `length` in seconds. With
   pieces missing: `409 pieces_missing` and their numbers. `partial: true` finishes from what
   arrived (`lost` then counts the gaps). It can be repeated, also when a hub stopped in the
   middle of it.

A hub makes a new page key at each start, so a page that was open over a restart
is refused (`403`, "Reload the dashboard page") until it has the new cookie. A
recording page must not reload: it loads `/ui-key` in a hidden frame, as the other
pages do, which gives it the cookie, then goes on.

## The rest

| Address | What |
|---|---|
| `GET /api/captures` | All captures, newest first; `?project=<id>` one project's, `?unassigned=1` those in none |
| `GET /api/captures/video?id=<id>` | The finished video; answers a `Range` |
| `POST /api/captures/change` | `{id, project, name}`: either or both; `project: ""` clears it |
| `POST /api/captures/delete` | `{id, what}`: `"video"` alone, or `"all"` |

A capture's `state` is `recording`, `finishing`, `done` or `unfinished`. The last
says that no piece came for three minutes, or that a finish was cut short. It can
be finished or deleted, and it takes pieces until a finish has begun.

`503 not_read`: the capture's details could not be read just then. Nothing was
changed; ask again.

Captures are not in the full copy the hub makes of its state (`ensemble db copy`,
and before a switch to the database), so a deleted video is not kept there.

All of it is for the dashboard page only, never for a task's agent.

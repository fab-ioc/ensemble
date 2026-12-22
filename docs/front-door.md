# The front door

The hub's port can be served in two ways (#500, P547 phase 3):

- **today's server alone** (the default): Python's own threaded HTTP server in
  `dashboard.py`;
- **the front door**: Starlette on uvicorn (`front_door_app.py`), with today's
  server behind it in the same process. It answers a few routes itself and
  passes every other request on unchanged. Later steps move more routes over.

## Turn it on

1. Install its packages (Python 3.11 or newer) for the Python that runs the hub:

   ```sh
   python3 -m pip install --user --require-hashes -r requirements-front-door.txt
   ```

2. Set `"frontDoor": true` in `~/.ensemble/settings.json` (or
   `PUT /api/settings`), or start the hub with `ENSEMBLE_FRONT_DOOR=1`. The
   variable wins over the setting; `0` turns the front door off.
3. Restart the hub. The choice is read once, at start. The log says
   `[front door] on: starlette …` when it is in use.

To undo it, set `"frontDoor": false` and restart. Nothing it does is stored.

With a package missing, or of a version it cannot work with, the hub says so in
its log, with the command to run, and starts with today's server. If uvicorn
stops while the hub runs, today's server takes the port back.

## What the front door answers

A `GET` of exactly `/api/health`, `/api/metrics`, `/api/changes` or
`/api/events`. Any other method or spelling goes to today's server. These routes
run today's own access check and startup answer, so there is one set of rules.
A live line (`/api/events`) holds no thread.

## How a request passes through

Today's server has no second port. For each client connection the front door
makes a *link*: a socket pair, one end of which today's server gets as if it had
accepted it, **with the client's own address** and the address the client
connected to. So "is this from this machine?", "which program sent it?" and
"which origin is the hub's?" read what they always read. A request from the
tailnet does not turn into a local one by passing through, and no header
(`X-Forwarded-For` or another) can say who the client is.

A client connection has at most one link, kept between its requests and closed
with it.

## What differs for a client

- An answer today's server sends without a length arrives in chunks
  (`Transfer-Encoding: chunked`); it still ends with the connection.
- A request that is not valid HTTP gets uvicorn's plain `400`.
- A custom status phrase becomes the standard one.

## Checks

- `ENSEMBLE_FRONT_DOOR=1 python3 -m pytest -q tests -k "not _cdp"` runs the
  suite against the front door.
- `python3 tools/front_door_compare.py` asks both servers of one hub, on a copy
  of the state, the same things, and prints what differs and both times.
- `ENSEMBLE_FRONT_DOOR=1 python3 tools/speed_gate.py main BRANCH` is the speed
  check with the front door on for the branch. It times each answer at the front
  door, so its own time counts. If `main` has the front door too, both sides use it.

# The scheduler helper

A second program beside the hub (`scheduler.py`, #499, P547 phase 3) that looks
over the chats for the hub's timed jobs: idle and silent chats, points without a
reply, digests, board checks, rotations, the plan picture, notifications. The hub
starts and watches it (`scheduler_hub.py`). It is there so that this looking, some
seconds of work every minute with a hundred chats, does not hold up the pages.

It is off by default. `"scheduler": true` in `settings.json`, or
`PUT /api/settings {"scheduler": true}` from the page or the PO, turns it on at
once, while the experimental features are on. Without it the hub
does all of it itself, as before. It does not need the database.

## The helper looks, the hub acts

The jobs change chats and state files that the hub also holds in memory, so the hub
stays the only writer. The helper runs a job's own code with every effect blocked
(`rehearse`): the first thing it would do ends the look, and the chat is named. The
hub then runs the same code for the named chats only, and decides again itself.

- **Two blocks.** `block` refuses the functions that act; `guard` refuses, below
  them, any write in the state and projects folders, any program but `git`, `ps`
  and `tasklist`, and any connection off this machine.
- **A job that is only a clock** has no look: Slack, pacing, due times, issue
  checks, services, checkpoints and waiting messages cost the hub next to nothing.
  The helper only says when.
- **What only the hub's memory has** (hook states, rotations under way, chats being
  resumed) it asks for, at most every 5 seconds: `_live` in `scheduler_hub.py`.
  While a restart waits, nothing is looked at.
- **Nothing is missed for good.** Each live chat is named once in 30 minutes for the
  idle, silence, points and rotation checks, whatever the look said. As often the hub
  itself reads which POs are at a usage limit.

A job's code changes in one place, its own module. New code that acts in a way
neither block knows must be added to `block`. `tests/test_scheduler_looks.py` runs
the tests of the jobs again the helper's way, and fails when a look misses one.

## No job beside itself

Each job has a lane (`JOBS`): one thread, one job at a time. The hub's own loops
take the same lane's turn (`begin`, `done`) and skip theirs while the helper serves,
or while a job it asked for is not over. Digests, wakes and the small checks share one
lane, as they share one thread in the hub: they type to the same POs, and a digest
that found the line taken would note its news as told without a wake. So switching the helper on or off, or its
death, runs nothing twice.

## The process

The hub starts it with its settings as one JSON line on its input; requests and
answers go over the same two pipes, and nothing listens on a port. The end of that
input is the end of the hub, and the helper ends too, in the middle of anything:
nothing is half done, for it does nothing. It runs at a low priority.

- **It dies or hangs** (no beat for a minute): it is started again after 2, 5, 15,
  60, then every 300 seconds. The hub leaves its jobs to it for one minute, then
  runs them itself until it is back.
- **Its looks keep failing** (one job three times in a row, or the request for the
  hub's memory): it says so with its beat, the hub logs it and runs all jobs itself.
  The helper goes on trying, nothing it asks for is run meanwhile, and when every look
  works again it has the jobs back.
- **One per state folder**: a lock held while it runs. A second one ends with exit
  code 3. Exit code 4: there is no terminal host to look at, or it was replaced; 5:
  it would read another state folder.
- **The setting goes off**, or the hub ends: the helper ends.

`GET /api/health` has it under `scheduler`: `state` (`off`, `on`, `failing`, `down`), `starts`,
`pid`, `lastError`, and `jobs`: for each, how often the hub ran it (`n`), when last
(`at`), how long that took (`ms`) and the longest. Which chat was named, and why, is
in `logs/scheduler.log` (4 MB and one older file, written by the hub from what the
helper prints).

## What stays in the hub

Usage readings, file history, backups, pruning, the warm start, the restart that
waits for the agents, the watch over the terminal host, the change streams and the
[indexer](indexer.md) with its supervision: they wait on an event of the hub, fill
its own caches, or already do their work in another program.

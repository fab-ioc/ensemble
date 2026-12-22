"""#499 (P547 phase 3): what the scheduler helper names is all there was to do.

The tests of the idle, stall and points checks and of the plan picture, run once
more with each tick made the helper's way: its look over every room with all
effects blocked (scheduler.py), then the hub's own tick for the rooms it named
only. The share of rooms it names without a reason is off, so a miss shows.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import inspect
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import dashboard
import idle
import plan_picture
import points
import scheduler
import stall
import test_ask_to_po
import test_idle
import test_model_limit
import test_own_work
import test_permission_mode
import test_plan_picture
import test_points
import test_provider_retry
import test_wait_mark_not_silent


GUARD = None
sys.addaudithook(lambda event, args: GUARD(event, args) if GUARD else None)


@contextlib.contextmanager
def blocked():
    """scheduler.block and scheduler.guard for a while. An audit hook cannot be
    taken off again: this run's one asks the guard of the look under way."""
    global GUARD
    owners = [dashboard, dashboard.chatroom, dashboard.durable, dashboard.ptyrun, dashboard.turnstore,
              dashboard.rotation, scheduler_store(), dashboard.ptyhost.Proxy, dashboard.first_run]
    kept = [dict(vars(o)) for o in owners]
    conns, dashboard.turnstore._CONN = dashboard.turnstore._CONN, {}
    scheduler.block(dashboard)
    GUARD = scheduler.watcher(dashboard, Path(dashboard.chatroom.ROOMS_DIR).parent)
    try:
        yield
    finally:
        GUARD = None
        for conn in dashboard.turnstore._CONN.values():
            conn.close()
        for o, was in zip(owners, kept):
            for name, value in was.items():
                if vars(o).get(name) is not value:
                    setattr(o, name, value)


def scheduler_store():
    import chat_store
    return chat_store


class Line:
    """The hub's end, kept in a list."""

    def __init__(self):
        self.sent = []

    def busy(self, job):
        return False

    def send(self, job, ids=None, data=None):
        self.sent.append((job, ids, data))
        return {"job": job, "answer": None}


def look(job: str, now: float) -> set:
    """What the look names. A second one, with nothing done since, must name
    them too: a rehearsal that left a mark in memory would lose one."""
    line, again = Line(), Line()
    s = scheduler.Scheduler(dashboard, line, now - 3600)
    s.netted = lambda job, rid, now: False
    with blocked(), mock.patch.object(scheduler, "log", lambda msg: None):
        s.run_job(job, lambda _now: getattr(s, job)(now), False)
        if not isinstance(dashboard.chatroom.ROOMS_DIR, Path):
            return {i for _job, ids, _data in line.sent for i in ids}   # a test that counts its looks
        s.line = again
        s.run_job(job, lambda _now: getattr(s, job)(now), False)
    first, second = ({i for _job, ids, _data in end.sent for i in ids} for end in (line, again))
    assert first <= second, f"{job}: named once only: {first - second}"
    return first


class TheHelpersWay:
    def setUp(self):
        super().setUp()
        for mod, name, job in ((idle, "tick", "idle"), (stall, "tick", "stall"), (points, "tick", "points"),
                               (plan_picture, "maybe_tick", "plan")):
            def tick(now=None, only=None, real=getattr(mod, name), job=job):
                now = time.time() if now is None else now
                return real(now, only=look(job, now) if only is None else only)
            patch = mock.patch.object(mod, name, tick)
            patch.start()
            self.addCleanup(patch.stop)


def again(module) -> None:
    """The classes of ``module`` that make a tick, theirs or by a helper of a base."""
    for name, cls in list(vars(module).items()):
        if (isinstance(cls, type) and issubclass(cls, unittest.TestCase) and cls.__module__ == module.__name__
                and any(n.startswith("test") for n in dir(cls))
                and any("tick(" in inspect.getsource(c) for c in cls.__mro__ if c.__module__ == module.__name__)):
            new = f"{module.__name__[5:].title().replace('_', '')}{name}"
            globals()[new] = type(new, (TheHelpersWay, cls), {"__module__": __name__})


for _module in (test_idle, test_points, test_ask_to_po, test_model_limit, test_own_work, test_permission_mode,
                test_plan_picture,
                test_provider_retry, test_wait_mark_not_silent):
    again(_module)


if __name__ == "__main__":
    unittest.main()

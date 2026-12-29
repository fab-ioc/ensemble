"""What held the hub during a slow moment (ED-535), one ``[held]`` line in its log.

A ``[slow]`` line says that an answer waited, not for whom. When a request has
been open for OVER_S, this thread notes for LOOK_S where every thread is, and
what each used of the processor from the first look to the last, then says by
function the busiest one, the slow requests (one that waits for a lock uses no
processor) and the next busiest. Afterwards it rests for REST_S, so a bad hour gives a
few dozen lines at most. While nothing is slow it looks at one small dict twice
a second.

A line holds function names of the hub's own files, endpoints with their ids
masked (hub_metrics.route_of) and the first two words of a thread's name:
no chat text, no names, no paths.
"""
from __future__ import annotations

import collections
import os
import re
import sys
import threading
import time

import hub_metrics

OVER_S = 2.0
LOOK_S = 3.0
STEP_S = 0.05
REST_S = 60.0
EVERY_S = 0.5
USED_S = 0.5                # how often a look notes what each thread has used
THREADS_MAX = 6             # in a line
PLACES_MAX = 3              # where each was most
_HERE = os.path.dirname(os.path.abspath(__file__))
_TASKS = "/proc/self/task"


def slow_now(skip: tuple = (), over_s: float = OVER_S) -> list[tuple[float, str]]:
    """The requests open for ``over_s`` or longer, the longest first. ``skip``:
    the paths long by nature (a terminal's stream)."""
    now = time.monotonic()
    return sorted(((now - at, route) for at, route in list(hub_metrics._OPEN.values())
                   if now - at >= over_s and route.split(" ", 1)[-1] not in skip), reverse=True)


def used() -> dict[int, tuple[float, int]]:
    """Kernel thread id -> (seconds on the processor, times it got on it).
    Empty where the system does not tell (macOS, Windows). Read from /proc and
    not with a thread's clock: asking for the clock of a thread that has just
    ended can crash the process."""
    out: dict[int, tuple[float, int]] = {}
    try:
        tids = os.listdir(_TASKS)
    except OSError:
        return out
    for tid in tids:
        try:
            with open(f"{_TASKS}/{tid}/schedstat", encoding="ascii") as f:
                ns, _, turns = f.read().split()
            out[int(tid)] = int(ns) / 1e9, int(turns)
        except (OSError, ValueError):       # it has ended
            continue
    return out


def place(frame) -> str:
    """``turnstore.has < dashboard._sessions``: the innermost functions of the
    hub's own files; '' when none is (a library's thread)."""
    found: list[str] = []
    while frame is not None and len(found) < 3:
        code = frame.f_code
        folder, name = os.path.split(code.co_filename)
        if folder == _HERE:
            found.append(f"{name.removesuffix('.py')}.{code.co_name}")
        frame = frame.f_back
    return " < ".join(found)


def kind(name: str) -> str:
    """``cards`` for ``cards-room-1a2b3c4d``: the first two words of a
    thread's name, before any id or other text put behind them."""
    name = re.split(r"-?(?:room|proj)-[0-9a-f]", name.lower(), maxsplit=1)[0]
    return re.match(r"[a-z_]*(?:-[a-z_]+)?", name)[0] or "thread"


def look(look_s: float | None = None, step_s: float = STEP_S, skip: tuple = ()) -> str:
    """Watch every thread for ``look_s`` (LOOK_S); in words the busiest, then
    the slow requests, the longest first, then the others by their work.
    ``skip``: as in slow_now."""
    look_s = LOOK_S if look_s is None else look_s
    me = threading.get_ident()
    # By kernel id: Python gives an ended thread's own id to the next one.
    first = {t.ident: t.native_id for t in threading.enumerate()}
    asked = {first[ident]: (at, route) for ident, (at, route) in list(hub_metrics._OPEN.items())
             if ident in first and route.split(" ", 1)[-1] not in skip}
    slow = {tid: o for tid, o in asked.items() if time.monotonic() - o[0] >= OVER_S}
    began, before = time.monotonic(), used()
    places: dict[int, collections.Counter] = {}
    whose: dict[int, str] = {}
    names: dict[int, str] = {}
    # A thread that ends during the look has what it had used when last noted.
    after, noted = dict(before), began
    looks = 0
    while time.monotonic() - began < look_s:
        looks += 1
        now = {t.ident: t for t in threading.enumerate() if t.native_id and t.ident != me}
        names.update((t.native_id, t.name) for t in now.values())
        for ident, frame in sys._current_frames().items():
            if ident not in now:
                continue
            tid = now[ident].native_id
            opened = hub_metrics._OPEN.get(ident)
            if opened:
                whose[tid] = opened[1]
            if at := place(frame):
                places.setdefault(tid, collections.Counter())[at] += 1
        frame = None                        # do not keep a thread's variables alive
        if time.monotonic() - noted >= USED_S:
            after.update(used())
            noted = time.monotonic()
        time.sleep(step_s)
    after.update(used())
    took = time.monotonic() - began
    rows = []
    for tid, name in names.items():
        cpu, turns = after.get(tid, (0.0, 0))
        cpu0, turns0 = before.get(tid, (0.0, 0))
        opened = slow.get(tid)
        who = opened[1] if opened else whose.get(tid) or kind(name)
        at = places.get(tid) or collections.Counter()
        # Without processor times (macOS, Windows) a request goes before the
        # threads that only wait for work.
        order = (opened is None, opened[0] if opened else 0.0, cpu0 - cpu, tid not in asked, -sum(at.values()))
        rows.append((cpu - cpu0, turns - turns0, who, at, order))
    rows.sort(key=lambda r: r[4])
    busiest = max(rows, key=lambda r: r[0], default=None)
    if busiest and busiest[0] > 0:          # what held the others, whoever it is
        rows.remove(busiest)
        rows.insert(0, busiest)
    said = []
    for cpu, turns, who, at, _ in [r for r in rows if r[3] or r[0] >= 0.05][:THREADS_MAX]:
        where = ", ".join(f"{p} {100 * n // looks}%" for p, n in at.most_common(PLACES_MAX))
        said.append(f"{who} {cpu:.2f} s in {turns} turns" + (f" ({where})" if where else ""))
    return f"in {took:.1f} s, {len(rows)} threads, computed {sum(max(0.0, r[0]) for r in rows):.1f} s: " + "; ".join(said)


def once(skip: tuple = ()) -> str | None:
    """The line for a slow moment now, None when nothing is slow."""
    slow = slow_now(skip)
    if not slow:
        return None
    took, route = slow[0]
    return f"[held] {len(slow)} open for {OVER_S:.0f} s or more, the longest {route} {took:.1f} s; {look(skip=skip)}"


def run(skip: tuple = ()) -> None:
    while True:
        time.sleep(EVERY_S)
        try:
            line = once(skip)
            if line:
                print(line, flush=True)
        except Exception as e:      # noqa: BLE001 — a recorder never harms the hub
            line = f"[held] not recorded: {type(e).__name__}"
            try:
                print(line, flush=True)
            except Exception:       # noqa: BLE001 — the log itself cannot be written
                pass
        if line:
            time.sleep(REST_S)


def start(skip: tuple = ()) -> None:
    threading.Thread(target=run, args=(skip,), name="slow-watch", daemon=True).start()

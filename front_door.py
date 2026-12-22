"""Which server listens on the hub's port (P547 phase 3, ED-500).

Today's stdlib server (dashboard.HubServer) alone, or the new front door
(front_door_app.py: Starlette on uvicorn) with today's server behind it in the
same process. Off unless the ``frontDoor`` setting or ENSEMBLE_FRONT_DOOR says
so; read once, when the hub starts. docs/front-door.md has the whole picture.

This module needs nothing installed: with the front door's packages missing
the hub says what to install and starts with today's server.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ENV = "ENSEMBLE_FRONT_DOOR"         # 1 / 0, over the setting
REQUIREMENTS = Path(__file__).resolve().parent / "requirements-front-door.txt"

# Called with (method, target, seconds) for each answer, measured at the front
# door: its own time and today's server's together (tools/perf_hub.py sets it).
ON_ANSWER = None


def wanted(setting) -> bool:
    """Whether the front door is asked for: the environment, else the setting."""
    env = os.environ.get(ENV, "").strip().lower()
    if env:
        return env in ("1", "true", "yes", "on")
    return setting is True


def choose(base: type, setting=False) -> type:
    """The class that listens: ``base`` itself, or the front door made over
    it. Never raises: whatever is wrong with the front door, the hub starts."""
    if not wanted(setting):
        return base
    try:
        import front_door_app
        cls = front_door_app.over(base)
    except ImportError as e:
        print(f"[front door] on, but not started: {e}. Install its packages with\n"
              f"    {sys.executable or 'python3'} -m pip install --user --require-hashes -r {REQUIREMENTS}\n"
              f"  and restart the hub (docs/front-door.md). Starting with today's server.", flush=True)
        return base
    except Exception as e:      # noqa: BLE001 - a package of another version, say
        print(f"[front door] on, but not started: {type(e).__name__}: {e}. "
              f"Starting with today's server.", flush=True)
        return base
    print(f"[front door] on: {front_door_app.versions()}, today's server behind it", flush=True)
    return cls

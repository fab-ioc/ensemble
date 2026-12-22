"""Which server listens on the hub's port (P547 phase 3, ED-500).

Today's stdlib server (dashboard.HubServer) alone, or the new front door
(front_door_app.py: Starlette on uvicorn) with today's server behind it in the
same process. Off unless the ``frontDoor`` setting or ENSEMBLE_FRONT_DOOR says
so; read once, when the hub starts. docs/front-door.md has the whole picture.

This module needs nothing installed: with the front door's packages missing
the hub says what to install and starts with today's server.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import app_version

ENV = "ENSEMBLE_FRONT_DOOR"         # 1 / 0, over the setting
REQUIREMENTS = Path(__file__).resolve().parent / "requirements-front-door.txt"

# What it needs, as imported: requirements-front-door.txt's names (the built
# app has no such file; a test keeps the two the same).
PACKAGES = ("starlette", "uvicorn", "anyio", "h11", "click", "idna", "typing_extensions",
            *(("colorama",) if os.name == "nt" else ()))

# What this hub's start decided, for /api/health. ``error`` says why a front
# door that was asked for is not in use, ``missing`` which packages it lacks.
_STATE = {"wanted": False, "on": False, "missing": [], "error": None}

# Called with (method, target, seconds) for each answer, measured at the front
# door: its own time and today's server's together (tools/perf_hub.py sets it).
ON_ANSWER = None


def wanted(setting) -> bool:
    """Whether the front door is asked for: the environment, else the setting."""
    env = os.environ.get(ENV, "").strip().lower()
    if env:
        return env in ("1", "true", "yes", "on")
    return setting is True


def missing() -> list[str]:
    """The front door's packages this Python does not have."""
    return [name for name in PACKAGES if importlib.util.find_spec(name) is None]


def health() -> dict:
    return {**_STATE, "missing": list(_STATE["missing"])}


def _set(wanted: bool, on: bool, error: str | None = None, lacks: list[str] | None = None) -> None:
    _STATE.update(wanted=wanted, on=on, error=error, missing=lacks or [])


def stopped(error: BaseException) -> None:
    """The front door ended while the hub runs; today's server has the port."""
    _set(True, False, f"stopped: {type(error).__name__}: {error}")


def _install_hint() -> str:
    if app_version.packaged():
        return "This build of the app lacks them; the latest release has them."
    python, pins = (f'"{p}"' if " " in p else p for p in (sys.executable or "python3", str(REQUIREMENTS)))
    return (f"Install its packages with\n"
            f"    {python} -m pip install --user --require-hashes -r {pins}\n"
            f"  and restart the hub (docs/front-door.md).")


def choose(base: type, setting=False) -> type:
    """The class that listens: ``base`` itself, or the front door made over
    it. Never raises: whatever is wrong with the front door, the hub starts."""
    if not wanted(setting):
        _set(False, False)
        return base
    try:
        import front_door_app
        cls = front_door_app.over(base)
    except ImportError as e:
        lacks = missing()
        why = f"missing {', '.join(lacks)}" if lacks else str(e)
        _set(True, False, why, lacks)
        print(f"[front door] on, but not started: {why}. {_install_hint()} "
              f"Starting with today's server.", flush=True)
        return base
    except Exception as e:      # noqa: BLE001 - a package of another version, say
        _set(True, False, f"{type(e).__name__}: {e}")
        print(f"[front door] on, but not started: {type(e).__name__}: {e}. "
              f"Starting with today's server.", flush=True)
        return base
    print(f"[front door] on: {front_door_app.versions()}, today's server behind it", flush=True)
    _set(True, True)
    return cls

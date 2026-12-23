"""Experimental features, for the people on a short list only (#436, P482 step 1).

``enabled()`` is the one question every experimental feature asks: is the
person who runs this hub on the list, and is Hub Settings' *Experimental*
switch on? While it says no, the feature shows nothing and does nothing: no
settings row, no reads, no model runs, no wakes; its endpoints and tools refuse
with ``REFUSAL``. What exists today behind it: a project's collaboration channel in Slack
(#431: ``slack_channel.py``, ``slack_reader.py``). Services (P482 steps 2-8)
come behind it too.

**Who is on the list.** The operating-system user that runs the hub, as the
system names it (``pwd`` on macOS and Linux, ``GetUserNameW`` on Windows;
never an environment variable such as ``USER``), lower-cased, salted and
hashed. The repository is public, so ``ALLOWED`` holds only hashes. To add a
person, print their user name's hash (set ``NAME`` to
it first, in the shell only)::

    python3 -c "import hashlib,sys; print(hashlib.sha256(('ensemble-experimental-1:'+sys.argv[1].strip().lower()).encode()).hexdigest()[:24])" "$NAME"

and add one line to ``ALLOWED`` with the hash and a note that names no one.

**No back door.** Nothing but ``ALLOWED`` lets a person in: no environment
variable, no setting. Tests patch ``allowed`` or ``enabled``.

Known limit: a salted hash of a short user name hides it from a casual
reader only (a list of common names finds it in seconds), and anyone can
change their own copy of the code. The list keeps experimental features out of
everyone's way; it is not a security boundary. While off, the queued
[slack] wakes are kept, but ``slack_channel.MAX_AGE_S`` (24 h) still drops an
item older than that, as for a stopped PO; the rows stay in the PO's chat.
Slack is asked again right before each row is posted and each wake is typed,
not inside those calls: a switch-off in the very moment of one of them can
still let that one row or wake through.

Bound to the dashboard module like ``slack_channel``: nothing here reads
``_d`` at import time.
"""
from __future__ import annotations

import hashlib
import os
import sys

SALT = "ensemble-experimental-1:"
HASH_LEN = 24

# The people who may use experimental features: one line each, a hash and a
# note that names no one. Add one with the line in the module's docstring.
ALLOWED = frozenset({
    "b9639e62308693e31a4303b3",     # the product owner's hub user (Linux)
    "1769e97a0924dd5437c8d902",     # the product owner's Mac user
    "d082ed2d7ee1430cc13a0264",     # a colleague's Mac user
    # "0123456789abcdef01234567",   # a colleague's user (example: print the hash, paste it here)
})

# The CEO's own users (#451): only these hubs send feedback anonymously, and
# only their issues reach the PO at once. Never derived from ``ALLOWED``, so a
# colleague on the Experimental list is never taken for the CEO.
OWNER = frozenset({
    "b9639e62308693e31a4303b3",     # the product owner's hub user (Linux)
    "1769e97a0924dd5437c8d902",     # the product owner's Mac user
})

SETTING = "experimental"            # Hub Settings' switch, in settings.json; off by default
REFUSAL = ("Slack and the other experimental features are off on this hub: "
           "they are for the people on its list, with Experimental switched on in Settings.")

_d = None   # the dashboard module, set by bind()


def bind(dashboard_module) -> None:
    global _d
    _d = dashboard_module


def name_hash(name: str) -> str:
    """A user name's hash as ``ALLOWED`` holds it."""
    return hashlib.sha256((SALT + str(name).strip().lower()).encode("utf-8")).hexdigest()[:HASH_LEN]


def _windows_user() -> str:
    import ctypes                                   # noqa: PLC0415 (Windows only)
    from ctypes import wintypes                     # noqa: PLC0415
    size = wintypes.DWORD(257)
    buf = ctypes.create_unicode_buffer(size.value)
    if not ctypes.windll.advapi32.GetUserNameW(buf, ctypes.byref(size)):
        return ""
    return buf.value


def os_user() -> str:
    """The user this process runs as, from the system itself, never from the
    environment ("" when it cannot be told)."""
    try:
        if sys.platform == "win32":
            name = _windows_user()
        else:
            import pwd                              # noqa: PLC0415 (POSIX only)
            name = pwd.getpwuid(os.geteuid()).pw_name
    except Exception:                               # noqa: BLE001 — unknown user: not on the list
        return ""
    return str(name or "").rsplit("\\", 1)[-1].strip()


def allowed() -> bool:
    """Is the person running this hub on the list?"""
    name = os_user()
    return bool(name) and name_hash(name) in ALLOWED


def is_owner() -> bool:
    """Is the hub run by the CEO, one of ``OWNER``'s users? (#451)"""
    name = os_user()
    return bool(name) and name_hash(name) in OWNER


def switched_on(settings: dict | None = None) -> bool:
    """Hub Settings' Experimental switch, whoever runs the hub. ``settings``:
    as the caller has just read them."""
    try:
        return ((_d.load_settings() if settings is None else settings) or {}).get(SETTING) is True
    except Exception:                               # noqa: BLE001 — no settings: off
        return False


def switch_file() -> str:
    """The file that holds the switch (settings.json), for a process that
    asks it again on its own: the Slack write guard (#434)."""
    try:
        return str(_d.SETTINGS_FILE)
    except Exception:                               # noqa: BLE001 — unbound: no file, off
        return ""


def enabled(settings: dict | None = None) -> bool:
    """Allowed and switched on: the one check every experimental feature makes."""
    return allowed() and switched_on(settings)

"""The computer's own folder window (GitHub issue 77).

A folder field on a page opened on the hub's own computer has a Browse…
button: the hub opens the operating system's folder picker here and the
chosen folder fills the field. The picker is a process of its own
(osascript on macOS, PowerShell on Windows, zenity or kdialog on Linux)
with a time limit, run from the request's own thread, so the hub's other
requests go on meanwhile. One window at a time.

``tool()`` says which picker this computer has ("" for none: no Browse
button), ``command()`` builds its command line, ``read_result()`` reads
what it said, ``pick()`` runs it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time

PICK_TIMEOUT = 300          # seconds the window may stay open
TITLE = "Choose a folder"

_LOCK = threading.Lock()
_OPEN = {"since": 0.0}

# The display a Linux hub started by systemd may not have in its own
# environment, read from the user's session manager once a minute at most.
_SESSION_ENV: dict = {"at": 0.0, "env": {}}
_DISPLAY_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")


def _session_env(now: float | None = None, run=subprocess.run) -> dict:
    now = time.time() if now is None else now
    if now - _SESSION_ENV["at"] < 60:
        return _SESSION_ENV["env"]
    env = {}
    try:
        out = run(["systemctl", "--user", "show-environment"], capture_output=True,
                  text=True, timeout=5)
        if out.returncode == 0:
            for line in out.stdout.splitlines():
                k, _, v = line.partition("=")
                if k in _DISPLAY_KEYS and v:
                    env[k] = v
    except (OSError, subprocess.SubprocessError):
        pass
    _SESSION_ENV.update(at=now, env=env)
    return env


def _linux_env(environ=None, session=_session_env) -> dict | None:
    """The environment a Linux picker runs in: the hub's, with the desktop's
    display added when the hub has none. None when there is no display."""
    env = dict(os.environ if environ is None else environ)
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        for k, v in session().items():
            env.setdefault(k, v)
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return None
    return env


def tool(platform: str | None = None, which=shutil.which, environ=None,
         session=_session_env) -> str:
    """The picker this computer has: "osascript", "powershell", "zenity",
    "kdialog", or "" (none: the page shows no Browse button)."""
    platform = platform or sys.platform
    if os.environ.get("ENSEMBLE_FOLDER_PICKER") == "none":
        return ""
    if platform == "darwin":
        return "osascript" if which("osascript") else ""
    if platform == "win32":
        return "powershell" if (which("powershell") or which("pwsh")) else ""
    if _linux_env(environ, session) is None:
        return ""
    for name in ("zenity", "kdialog"):
        if which(name):
            return name
    return ""


# macOS: activate first, so the window comes to the front (app_launch.dialog
# does the same). `choose folder` needs no Accessibility permission: that one
# is for System Events clicking menus (backends/macos.py).
_MAC_SCRIPT = """on run argv
    activate
    set t to item 1 of argv
    set s to item 2 of argv
    try
        set d to POSIX file s as alias
        set f to choose folder with prompt t default location d
    on error number n
        if n is -128 then error number -128
        set f to choose folder with prompt t
    end try
    return POSIX path of f
end run"""

# Windows: the standard folder dialog, owned by a topmost form so it does not
# open behind the browser. Cancel prints nothing and exits 1.
_WIN_SCRIPT = (
    "Add-Type -AssemblyName System.Windows.Forms;"
    "$o = New-Object System.Windows.Forms.Form -Property @{TopMost=$true; ShowInTaskbar=$false};"
    "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
    "$d.Description = $env:ENSEMBLE_PICK_TITLE; $d.ShowNewFolderButton = $true;"
    "if ($env:ENSEMBLE_PICK_START -and (Test-Path -LiteralPath $env:ENSEMBLE_PICK_START -PathType Container))"
    " { $d.SelectedPath = $env:ENSEMBLE_PICK_START };"
    "if ($d.ShowDialog($o) -eq [System.Windows.Forms.DialogResult]::OK)"
    " { [Console]::OutputEncoding = [Text.Encoding]::UTF8; [Console]::Out.Write($d.SelectedPath); exit 0 };"
    "exit 1"
)


def command(kind: str, start: str = "", title: str = TITLE, which=shutil.which) -> list[str]:
    """The command line that opens ``kind``'s folder window at ``start``.
    Nothing the person typed is put inside a script: it goes as an argument
    (macOS, Linux) or an environment variable (Windows, see env_for)."""
    start = start or os.path.expanduser("~")
    if kind == "osascript":
        return ["osascript", "-e", _MAC_SCRIPT, title, start]
    if kind == "powershell":
        exe = "powershell" if which("powershell") else "pwsh"
        return [exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", _WIN_SCRIPT]
    if kind == "zenity":
        if os.path.isdir(start) and not start.endswith(os.sep):
            start += os.sep                 # zenity opens *in* a folder ending in /
        return ["zenity", "--file-selection", "--directory", f"--title={title}",
                f"--filename={start}"]
    if kind == "kdialog":
        return ["kdialog", "--title", title, "--getexistingdirectory", start]
    raise ValueError(f"no folder picker {kind!r}")


def env_for(kind: str, start: str = "", title: str = TITLE) -> dict | None:
    """The environment the picker runs in (None: the hub's own)."""
    if kind == "powershell":
        return {**os.environ, "ENSEMBLE_PICK_TITLE": title, "ENSEMBLE_PICK_START": start or ""}
    if kind in ("zenity", "kdialog"):
        return _linux_env()
    return None


# What zenity (GTK 3 or 4) and kdialog (Qt) say when there is no screen to open on.
_NO_DISPLAY = ("cannot open display", "failed to open display", "unable to open display",
               "could not connect to display", "could not open display")

# Windows: PowerShell starts with no console window of its own (app_launch.py does the same).
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def read_result(kind: str, code: int, out: str, err: str) -> dict:
    """What the picker said, as {"state": "chosen", "path"} | {"state":
    "cancelled"} | {"state": "failed", "error"}. Every picker exits 1 with
    nothing on its output when the person cancels."""
    path = (out or "").strip("\r\n")
    if code == 0 and path:
        if kind == "osascript" and len(path) > 1:
            path = path.rstrip("/")         # POSIX path of a folder ends in /
        return {"state": "chosen", "path": path}
    low = (err or "").lower()
    if kind in ("zenity", "kdialog"):
        # Exit 1 is Cancel, whatever GTK, Adwaita or Qt warnings come with it
        # on stderr (zenity 4.2 writes some), unless there was no screen.
        if any(w in low for w in _NO_DISPLAY):
            return {"state": "failed", "error": "The folder window could not open on this computer's screen."}
        if code == 1:
            return {"state": "cancelled"}
    if code == 0 or "-128" in low or "user canceled" in low or (code == 1 and not low.strip()):
        return {"state": "cancelled"}
    if "not authorized" in low or "-1743" in low or "not allowed" in low:
        return {"state": "failed", "error": "The folder window could not open: allow the hub in System Settings › "
                "Privacy & Security › Automation, then try again. Or type the path."}
    if "display" in low or "cannot open" in low:
        return {"state": "failed", "error": "The folder window could not open on this computer's screen."}
    line = next((l.strip() for l in (err or "").splitlines() if l.strip()), "")
    return {"state": "failed", "error": "The folder window could not open" + (f": {line[:200]}" if line else ".")}


def pick(start: str = "", title: str = TITLE, timeout: float = PICK_TIMEOUT,
         kind: str | None = None, run=subprocess.run) -> dict:
    """Open the folder window and wait for it (at most ``timeout`` s).
    {"state": "chosen", "path"} | "cancelled" | "timeout" | "busy" |
    {"state": "failed", "error"}; anything but "chosen" leaves the field."""
    kind = tool() if kind is None else kind
    if not kind:
        return {"state": "failed", "error": "This computer has no folder window the hub can open. Type the path."}
    if start and not os.path.isdir(start):
        start = os.path.dirname(start.rstrip("/\\")) if os.path.isdir(
            os.path.dirname(start.rstrip("/\\"))) else ""
    if not _LOCK.acquire(blocking=False):
        return {"state": "busy", "error": "A folder window is open already: choose there or cancel it first."}
    _OPEN["since"] = time.time()
    try:
        try:
            r = run(command(kind, start, title), capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=timeout,
                    env=env_for(kind, start, title), stdin=subprocess.DEVNULL,
                    creationflags=_NO_WINDOW if kind == "powershell" else 0)
        except subprocess.TimeoutExpired:
            return {"state": "timeout", "error": f"The folder window was closed after {_minutes(timeout)} without a choice."}
        except OSError as e:
            return {"state": "failed", "error": f"The folder window could not open: {e.strerror or e}"}
        return read_result(kind, r.returncode, r.stdout or "", r.stderr or "")
    finally:
        _OPEN["since"] = 0.0
        _LOCK.release()


def _minutes(seconds: float) -> str:
    m = max(1, round(seconds / 60))
    return "1 minute" if m == 1 else f"{m} minutes"


def is_open() -> bool:
    return bool(_OPEN["since"])

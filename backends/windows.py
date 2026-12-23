"""Windows backend: drives Windows Terminal (wt.exe), introspects processes via
the Win32 API (ctypes), and opens the desktop via Explorer.

Notable platform limitations vs. macOS (surfaced through `features` so the UI
adapts):
  * focus    — no tty/handle maps a claude pane to a WT tab; not supported.
  * geometry — WT exposes no per-tab window bounds; not saved/restored.
  * themes   — WT can't re-theme a running tab, so a chosen color scheme is
               persisted to <cwd>/.wt-scheme and applied at the next Open via
               `--colorScheme` ("launch-only").
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from ctypes import wintypes
from pathlib import Path

import copies

from .base import Backend, DASHBOARD_DIR, jetbrains_homes
from .shared import AGENT_SESS_DIR, claude_cmd_args
from . import themes

# A console child of a console-less host would open its own (focus-stealing)
# console window; this gives it a windowless one instead.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

LAUNCH_DIR = DASHBOARD_DIR / "_launch"
# The hub's state dir, read at each agent launch (set by dashboard.py): a test
# that moves the hub's state moves its launch scripts with it (#257). A
# LAUNCH_DIR patched by a test still wins.
state_dir = None
SCHEME_MARKER = ".wt-scheme"


def _agent_launch_dir() -> Path:
    """Where an agent's launch script goes: the hub's state dir as it is now."""
    if state_dir is not None and LAUNCH_DIR == DASHBOARD_DIR / "_launch":
        d = Path(state_dir()) / "_launch"
    else:
        d = LAUNCH_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------- Win32 process helpers ----------

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.GetExitCodeProcess.restype = wintypes.BOOL
_kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
_kernel32.TerminateProcess.restype = wintypes.BOOL
_kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.GetProcessTimes.restype = wintypes.BOOL
_kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                                      ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
                                      ctypes.POINTER(wintypes.FILETIME))

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001
_STILL_ACTIVE = 259
_ERROR_ACCESS_DENIED = 5


def open_append_fd(path) -> int:
    """A file descriptor on `path` that a child process appends through. A
    Python "ab" handle appends only because Python seeks before each write; a
    child given it writes at its own position, over what the hub appended in
    the meantime. A handle with FILE_APPEND_DATA and no FILE_WRITE_DATA has
    Windows put every write at the end, whoever writes."""
    import msvcrt
    FILE_APPEND_DATA, SYNCHRONIZE = 0x0004, 0x00100000
    share = 0x1 | 0x2 | 0x4          # read, write, delete: the hub holds it open
    OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL = 4, 0x80
    h = _kernel32.CreateFileW(str(path), FILE_APPEND_DATA | SYNCHRONIZE, share, None,
                              OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(h, os.O_APPEND | os.O_WRONLY)
    except OSError:
        _kernel32.CloseHandle(h)
        raise

# ---------- console keystroke injection (the chat "doorbell") ----------
#
# A separate process (this server) can push input into a live agent's Windows
# Terminal tab by attaching to that tab's console and writing key events to its
# input buffer. Validated against a real Claude TUI: AttachConsole(agent_pid) →
# CONIN$ → WriteConsoleInputW with well-formed key events (VkKeyScan/MapVirtualKey,
# Enter = VK_RETURN + scan 0x1C). AttachConsole is process-global (one console at
# a time), so every injection serializes under _CONSOLE_LOCK and always
# FreeConsole()s afterward.

_kernel32.AttachConsole.argtypes = (wintypes.DWORD,)
_kernel32.AttachConsole.restype = wintypes.BOOL
_kernel32.FreeConsole.restype = wintypes.BOOL
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.HANDLE)
_kernel32.WriteConsoleInputW.argtypes = (wintypes.HANDLE, wintypes.LPVOID,
                                         wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
# NB: VkKeyScanW / MapVirtualKeyW live on _user32, which is defined further down;
# their argtype/restype setup is done there (search "VkKeyScanW").

_KEY_EVENT = 0x0001
_GENERIC_RW = 0x80000000 | 0x40000000
_FILE_SHARE_RW = 0x1 | 0x2
_OPEN_EXISTING = 3
_INVALID_HANDLE = wintypes.HANDLE(-1).value
_VK_RETURN = 0x0D
_CONSOLE_LOCK = copies.Lock("windows console")     # also: two copies typing into one console


class _CHAR_UNION(ctypes.Union):
    _fields_ = [("UnicodeChar", wintypes.WCHAR), ("AsciiChar", ctypes.c_char)]


class _KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                ("uChar", _CHAR_UNION), ("dwControlKeyState", wintypes.DWORD)]


class _INPUT_EVENT_UNION(ctypes.Union):
    _fields_ = [("KeyEvent", _KEY_EVENT_RECORD)]


class _INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wintypes.WORD), ("Event", _INPUT_EVENT_UNION)]


def _key_record(ch: str, down: bool) -> _INPUT_RECORD:
    r = _INPUT_RECORD()
    r.EventType = _KEY_EVENT
    ke = r.Event.KeyEvent
    ke.bKeyDown = 1 if down else 0
    ke.wRepeatCount = 1
    if ch == "\r":
        vk, scan = _VK_RETURN, 0x1C
    else:
        vk = _user32.VkKeyScanW(ch) & 0xFF
        scan = _user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC
    ke.wVirtualKeyCode = vk
    ke.wVirtualScanCode = scan
    ke.uChar.UnicodeChar = ch
    ke.dwControlKeyState = 0
    return r


def _write_records(hin, seq: str) -> None:
    recs = []
    for ch in seq:
        recs.append(_key_record(ch, True))
        recs.append(_key_record(ch, False))
    arr = (_INPUT_RECORD * len(recs))(*recs)
    written = wintypes.DWORD(0)
    _kernel32.WriteConsoleInputW(hin, arr, len(recs), ctypes.byref(written))


def _inject_console_input(pid: int, text: str, submit: bool) -> str:
    """Attach to `pid`'s console and type `text` (+ Enter if submit). Returns
    'ok' or an error string. Must hold _CONSOLE_LOCK."""
    _kernel32.FreeConsole()
    if not _kernel32.AttachConsole(pid):
        return f"attach_failed:{ctypes.get_last_error()}"
    try:
        hin = _kernel32.CreateFileW("CONIN$", _GENERIC_RW, _FILE_SHARE_RW,
                                    None, _OPEN_EXISTING, 0, None)
        if hin == _INVALID_HANDLE:
            return f"conin_failed:{ctypes.get_last_error()}"
        try:
            _write_records(hin, text)
            if submit:
                # Let the TUI ingest the text before the Enter lands.
                time.sleep(max(0.5, len(text) * 0.004))
                _write_records(hin, "\r")
        finally:
            _kernel32.CloseHandle(hin)
        return "ok"
    finally:
        _kernel32.FreeConsole()

# ---------- Win32 window helpers (for focus) ----------

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = (_WNDENUMPROC, wintypes.LPARAM)
_user32.EnumWindows.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = (wintypes.HWND,)
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_user32.GetClassNameW.restype = ctypes.c_int
_user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.ShowWindow.restype = wintypes.BOOL
_user32.IsIconic.argtypes = (wintypes.HWND,)
_user32.IsIconic.restype = wintypes.BOOL
# Used by the console-injection helpers above to build well-formed key events.
_user32.VkKeyScanW.restype = ctypes.c_short
_user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
_user32.MapVirtualKeyW.restype = wintypes.UINT
_user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)

# Windows Terminal's top-level window class.
_WT_WINDOW_CLASS = "CASCADIA_HOSTING_WINDOW_CLASS"
_SW_RESTORE = 9

# ---------- process-tree helpers (Toolhelp32, for Close) ----------

_TH32CS_SNAPPROCESS = 0x00000002


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
_kernel32.Process32FirstW.restype = wintypes.BOOL
_kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
_kernel32.Process32NextW.restype = wintypes.BOOL

# Shells we launch sessions under; killing this ancestor closes the WT tab.
_SHELL_EXES = {"pwsh.exe", "powershell.exe"}
# Walking up must stop here — never kill the terminal host or the desktop.
_STOP_EXES = {"windowsterminal.exe", "explorer.exe", "openconsole.exe", "conhost.exe"}


def _process_map() -> dict[int, tuple[int, str]]:
    """Snapshot every process → {pid: (parent_pid, exe_name_lower)}."""
    snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return {}
    out: dict[int, tuple[int, str]] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = _kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[int(entry.th32ProcessID)] = (
                int(entry.th32ParentProcessID), entry.szExeFile.lower())
            ok = _kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snap)
    return out


def _shell_ancestor(pid: int) -> int | None:
    """Walk up from `pid` to the nearest pwsh/powershell ancestor that launched
    this session (stopping before the terminal host). Returns its pid, or None."""
    procs = _process_map()
    seen = set()
    cur = pid
    for _ in range(8):  # bounded walk — guards against cycles
        if cur in seen or cur not in procs:
            return None
        seen.add(cur)
        ppid, _exe = procs[cur]
        pexe = procs.get(ppid, (0, ""))[1]
        if pexe in _STOP_EXES:
            # Parent is the terminal host: `cur` is the shell we want (if it is one).
            cur_exe = procs[cur][1]
            return cur if cur_exe in _SHELL_EXES else None
        if pexe in _SHELL_EXES:
            return ppid
        cur = ppid
    return None


def _enum_wt_windows() -> list[tuple[int, str]]:
    """Return [(hwnd, title), …] for every visible Windows Terminal window."""
    found: list[tuple[int, str]] = []

    def _cb(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, buf, 256)
        if buf.value != _WT_WINDOW_CLASS:
            return True
        tbuf = ctypes.create_unicode_buffer(512)
        _user32.GetWindowTextW(hwnd, tbuf, 512)
        found.append((int(hwnd), tbuf.value))
        return True

    _user32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return found


def _bring_to_front(hwnd: int) -> None:
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
    _user32.SetForegroundWindow(hwnd)


class WindowsBackend(Backend):
    os_name = "win32"
    terminal_name = "Windows Terminal"
    file_manager_name = "Explorer"
    # Language → editor id (backends.base.EDITORS) for Automatic.
    default_editor_map = {
        "java":       "idea",
        "kotlin":     "idea",
        "scala":      "idea",
        "python":     "pycharm",
        "javascript": "code",
        "typescript": "code",
        "rust":       "code",
        "go":         "code",
        "ruby":       "rubymine",
        "php":        "phpstorm",
        "default":    "code",
    }
    features = {"focus": True, "themes": "launch-only", "geometry": False,
                "liveTitle": False, "consolidate": False, "split": False,
                "send": True}

    def send_text(self, pid: int, text: str, submit: bool = True) -> str:
        """Inject `text` into the live session's WT console (the chat doorbell).
        `pid` is any process attached to that tab's console — the agent's own pid
        works. Serialized: AttachConsole is process-global."""
        if not pid:
            return "no_pid"
        if not self.process_alive(int(pid)):
            return "not_alive"
        with _CONSOLE_LOCK:
            try:
                return _inject_console_input(int(pid), text, submit)
            except OSError as e:
                return f"error:{e}"

    # ---------- process introspection ----------

    def process_alive(self, pid: int) -> bool:
        if not pid:
            return False
        h = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            # No handle: either the pid is gone, or it exists but we lack rights.
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if _kernel32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == _STILL_ACTIVE
            return True
        finally:
            _kernel32.CloseHandle(h)

    def process_started(self, pid: int) -> float | None:
        """When the process now holding ``pid`` was created (epoch seconds),
        or None when it cannot be read. Windows hands a freed pid to the next
        process, so a pid file can name a stranger (GitHub issue 13)."""
        if not pid:
            return None
        h = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None
        try:
            t = [wintypes.FILETIME() for _ in range(4)]
            if not _kernel32.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
                return None
            ticks = (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
            return ticks / 10_000_000 - 11644473600   # 100 ns since 1601 -> epoch
        finally:
            _kernel32.CloseHandle(h)

    def terminate(self, pid: int) -> None:
        if not pid:
            return
        h = _kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
        if h:
            try:
                _kernel32.TerminateProcess(h, 1)
                return
            finally:
                _kernel32.CloseHandle(h)
        # Fallback: taskkill (also kills the child tree if claude spawned any).
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=5, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass

    # ---------- terminal control ----------

    def focus(self, session: dict) -> str:
        """Best-effort focus: bring the Windows Terminal window whose title
        matches this session's label to the front. Works when the session runs
        in its own titled window (the common case); it can't pinpoint a single
        tab inside a merged window. Falls back to the sole WT window if there's
        exactly one and no title match."""
        label = (session.get("label") or "").strip()
        windows = _enum_wt_windows()
        if not windows:
            return "no Windows Terminal window found"
        target = None
        if label:
            low = label.lower()
            for hwnd, title in windows:
                if title and low in title.lower():
                    target = hwnd
                    break
        if target is None:
            if len(windows) == 1:
                target = windows[0][0]  # only one WT window — must be it
            else:
                return "no_match"  # can't tell which window without a matching title
        try:
            _bring_to_front(target)
            return "ok"
        except OSError as e:
            return f"error: {e}"

    def open_new(self, cwd: str, initial_prompt: str = "", label: str = "",
                 session_id: str = "", model: str | None = None,
                 open_mode: str = "window", command: list[str] | None = None,
                 agent: str = "", identity: str = "",
                 env: dict | None = None, extra_args: list[str] | None = None) -> str:
        extra = ["--session-id", session_id] if session_id else []
        if model:
            extra += ["--model", model]
        if extra_args:
            extra += list(extra_args)
        return self._launch_wt(cwd, extra, initial_prompt, label,
                               open_mode=open_mode, command=command,
                               agent=agent, identity=identity, env=env)

    def open_resume(self, cwd: str, session_id: str, initial_prompt: str = "",
                    label: str = "", command: list[str] | None = None,
                    agent: str = "", identity: str = "") -> str:
        extra = ["--resume", session_id]
        # Resumed sessions always open in a new window.
        return self._launch_wt(cwd, extra, initial_prompt, label,
                               open_mode="window", command=command,
                               agent=agent, identity=identity)

    def close(self, session: dict) -> str:
        from .shared import SESS_DIR
        pid = session.get("pid")
        if not pid:
            return "no_pid"
        # Kill ONLY claude (and its worker children), NOT the parent pwsh. The
        # pwsh script is blocked at `& claude`; once claude dies it resumes,
        # resets the terminal, and exits 0 — so Windows Terminal graceful-closes
        # the tab on its own. (Killing pwsh instead would leave a "[process
        # exited]" tab, because WT keeps tabs whose process died with non-zero.)
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=5, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            self.terminate(pid)
        try:
            (SESS_DIR / f"{pid}.json").unlink()
        except (FileNotFoundError, OSError):
            pass
        return "ok"

    def _launch_wt(self, cwd: str, claude_extra: list[str], initial_prompt: str,
                   label: str, open_mode: str = "window",
                   command: list[str] | None = None,
                   agent: str = "", identity: str = "",
                   env: dict | None = None) -> str:
        wt = shutil.which("wt")
        if not wt:
            return "Windows Terminal (wt.exe) not found"
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            return "PowerShell not found"

        # A caller-supplied `command` (e.g. `codex resume <id>`) is launched
        # verbatim. Otherwise compose the `claude` argv (permission mode +
        # caller extras). The initial prompt is appended inside the script as a
        # literal here-string so any content survives intact.
        args = list(command) if command else claude_cmd_args(*claude_extra)
        script_path = self._write_launch_script(cwd, args, initial_prompt,
                                                agent=agent, identity=identity,
                                                env=env)

        # tab → open a tab in the most-recently-used window; window → new window.
        # `-w last` targets the last active WT window (creating one if none).
        if open_mode == "tab":
            cmd = [wt, "-w", "last", "new-tab", "-d", cwd]
        else:
            cmd = [wt, "-w", "new", "-d", cwd]
        if label:
            cmd += ["--title", label]
        scheme = self.current_theme_for_cwd(cwd)
        if scheme:
            cmd += ["--colorScheme", scheme]
        # No -NoExit: when claude ends (normal exit OR killed on Close), the
        # script finishes and pwsh exits 0, so WT graceful-closes the tab. The
        # script resets terminal modes before exiting, so no leftover garbage.
        cmd += [shell, "-ExecutionPolicy", "Bypass", "-File", script_path]
        try:
            subprocess.Popen(cmd, close_fds=True)
        except (OSError, subprocess.SubprocessError) as e:
            return f"error: {e}"
        return "ok"

    def headless_launch(self, cwd: str, argv: list[str], prompt: str = "") -> str:
        """Run `argv` in a headless PTY via a one-shot .ps1 (the same robust
        here-string prompt handling as the WT launcher, minus the window and the
        AGENT_SESS_DIR registry — a PtySession owns liveness now)."""
        script_path = _agent_launch_dir() / f"pty-{uuid.uuid4().hex}.ps1"
        line = " ".join(_ps_quote(a) for a in argv)
        if prompt:
            line += " @'\n" + _native_text(prompt) + "\n'@"
        body = (
            f"Set-Location -LiteralPath {_ps_quote(cwd)}\n"
            f"& {line}\n"
            f"Remove-Item -LiteralPath {_ps_quote(str(script_path))} "
            f"-ErrorAction SilentlyContinue\n"
        )
        _write_ps1(script_path, body)
        # Return an argv LIST — pywinpty resolves argv[0] via PATH and quotes the
        # rest itself, so use a bare shell name (not a quoted full path).
        shell = "pwsh" if shutil.which("pwsh") else "powershell"
        return [shell, "-ExecutionPolicy", "Bypass", "-File", str(script_path)]

    def _write_launch_script(self, cwd: str, claude_argv: list[str],
                             initial_prompt: str, agent: str = "",
                             identity: str = "", env: dict | None = None) -> str:
        """Write a one-shot .ps1 that cd's into cwd, runs the agent, then deletes
        itself. Using a script file (rather than a wt-parsed command line) keeps
        arbitrary cwd paths and prompts robust against wt's quoting.

        For a non-Claude agent, the script also registers this session in
        AGENT_SESS_DIR keyed by its own $PID (the hosting shell) before launch
        and removes the record on exit — that's how a codex session becomes
        "live" and injectable (the shell shares the terminal console)."""
        script_path = _agent_launch_dir() / f"{uuid.uuid4().hex}.ps1"
        # Build the agent call. argv tokens are simple (no spaces); the prompt is
        # the only free-form part and goes in a literal here-string.
        claude_line = " ".join(_ps_quote(a) for a in claude_argv)
        if initial_prompt:
            here = "@'\n" + _native_text(initial_prompt) + "\n'@"
            claude_line = f"{claude_line} {here}"
        # After the agent exits, reset any terminal modes it left enabled (xterm
        # mouse tracking 1000/1002/1003/1006, bracketed paste 2004, focus
        # reporting 1004, alt-screen 1049) so the surviving pwsh prompt doesn't
        # spew escape codes on mouse movement.
        reset_line = (
            "$__e = [char]27\n"
            "[Console]::Write("
            "\"$__e[?1000l$__e[?1002l$__e[?1003l$__e[?1006l"
            "$__e[?1004l$__e[?2004l$__e[?1049l\")\n"
        )
        # Non-Claude agents self-register (Claude maintains its own SESS_DIR
        # registry; codex & friends do not). $PID here is the hosting shell,
        # which shares the terminal console with the agent — so it works as both
        # the liveness signal and the keystroke-injection target.
        reg_write = reg_cleanup = ""
        if agent and agent != "claude":
            ident = identity or agent
            reg_write = (
                f"$__regdir = {_ps_quote(str(AGENT_SESS_DIR))}\n"
                "New-Item -ItemType Directory -Force -Path $__regdir | Out-Null\n"
                "$__reg = Join-Path $__regdir (\"$PID.json\")\n"
                f"@{{ pid = $PID; agent = {_ps_quote(agent)}; "
                f"identity = {_ps_quote(ident)}; cwd = {_ps_quote(cwd)}; "
                "startedAt = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() } | "
                "ConvertTo-Json -Compress | "
                "Set-Content -LiteralPath $__reg -Encoding utf8\n"
            )
            reg_cleanup = ("Remove-Item -LiteralPath $__reg "
                           "-ErrorAction SilentlyContinue\n")
        # Environment variables (e.g. a per-session MCP bearer token that codex
        # reads via bearer_token_env_var) set before the agent launches.
        env_lines = ""
        for k, v in (env or {}).items():
            env_lines += f"$env:{k} = {_ps_quote(str(v))}\n"
        body = (
            f"Set-Location -LiteralPath {_ps_quote(cwd)}\n"
            f"{env_lines}"
            f"{reg_write}"
            f"& {claude_line}\n"
            f"{reset_line}"
            f"{reg_cleanup}"
            f"Remove-Item -LiteralPath {_ps_quote(str(script_path))} "
            f"-ErrorAction SilentlyContinue\n"
        )
        _write_ps1(script_path, body)
        return str(script_path)

    # ---------- self-update ----------

    def self_update(self, install_dir, port=None, log_file=None) -> dict:
        """git fetch+reset the install dir, then restart the server. If we're
        running under the Ensemble scheduled task, bouncing the task kills this
        process and relaunches it windowless; otherwise fall back to
        `ensemble.ps1 restart -Port <this hub's port>`. Runs detached so it
        survives our exit; its output is appended to the hub's log, so a
        failed restart says why."""
        install_dir = Path(install_dir)
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            return {"started": False, "error": "PowerShell not found"}
        log = Path(log_file) if log_file else DASHBOARD_DIR / "logs" / "ensemble.log"
        LAUNCH_DIR.mkdir(parents=True, exist_ok=True)
        script_path = LAUNCH_DIR / f"update-{uuid.uuid4().hex}.ps1"
        ps1 = install_dir / "ensemble.ps1"
        port_arg = f" -Port {int(port)}" if port else ""
        body = (
            "function Say($t) { Write-Output \"[update $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $t\" }\n"
            f"Say {_ps_quote(f'Updating {install_dir} (hub port {port or 8765})...')}\n"
            f"Set-Location -LiteralPath {_ps_quote(str(install_dir))}\n"
            "git fetch --quiet\n"
            "if ($LASTEXITCODE -ne 0) { Say 'git fetch failed' }\n"
            "$up = (git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>$null)\n"
            "if ($up) { git reset --hard --quiet $up } else { Say 'warning: no upstream to update from' }\n"
            "$t = Get-ScheduledTask -TaskName Ensemble -ErrorAction SilentlyContinue\n"
            "if ($t) {\n"
            "  try { Stop-ScheduledTask -TaskName Ensemble -ErrorAction SilentlyContinue } catch {}\n"
            "  Start-Sleep -Seconds 1\n"
            "  Start-ScheduledTask -TaskName Ensemble\n"
            "  Say 'Restarted via the Ensemble scheduled task.'\n"
            f"}} elseif (Test-Path {_ps_quote(str(ps1))}) {{\n"
            "  $global:LASTEXITCODE = 0\n"
            f"  & {_ps_quote(str(ps1))} restart{port_arg}\n"
            "  if ($LASTEXITCODE -ne 0) { Say \"the hub did not come back (ensemble.ps1 restart exited $LASTEXITCODE, reason above)\" }\n"
            "  else { Say 'Done.' }\n"
            "} else {\n"
            f"  Say {_ps_quote(f'the hub was not restarted: {ps1} not found')}\n"
            "}\n"
            f"Remove-Item -LiteralPath {_ps_quote(str(script_path))} -ErrorAction SilentlyContinue\n"
        )
        try:
            _write_ps1(script_path, body)
            log.parent.mkdir(parents=True, exist_ok=True)
            out = open_append_fd(log)
            try:
                subprocess.Popen(
                    [shell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-WindowStyle", "Hidden", "-File", str(script_path)],
                    stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    close_fds=True,
                    env=dict(os.environ, ENSEMBLE_STDIO_IS_LOG="1"),
                )
            finally:
                os.close(out)
        except (OSError, subprocess.SubprocessError) as e:
            return {"started": False, "error": f"{e.__class__.__name__}: {e}"}
        return {"started": True, "pid": os.getpid(), "log": str(log)}

    def self_restart(self, plan: dict) -> dict:
        """Run restart-hub.ps1 (a copy, so a checkout change mid-restart cannot
        edit it) through WMI: a process created that way is not in the hub's
        process tree or job, so stopping the Ensemble task does not end it.
        WMI starts it with the user's default environment, so the plan carries
        the hub's own (a test hub's USERPROFILE included) for the helper to
        restore before it starts anything."""
        shell = shutil.which("powershell") or shutil.which("pwsh")
        src = Path(plan["repo"]) / "restart-hub.ps1"
        if not shell:
            return {"started": False, "error": "PowerShell not found"}
        if not src.is_file():
            return {"started": False, "error": f"missing {src}"}
        LAUNCH_DIR.mkdir(parents=True, exist_ok=True)
        tag = uuid.uuid4().hex
        script = LAUNCH_DIR / f"restart-{tag}.ps1"
        plan_path = LAUNCH_DIR / f"restart-{tag}.json"
        cmdline = (f'"{shell}" -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden '
                   f'-File "{script}" -Plan "{plan_path}"')
        ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
              f"-Arguments @{{ CommandLine = {_ps_quote(cmdline)} }}; "
              "[Console]::Out.Write([string]$r.ReturnValue + ' ' + [string]$r.ProcessId)")
        # Encoded, so the quotes in the command line survive the trip.
        encoded = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
        try:
            shutil.copyfile(src, script)
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            out = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=60, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            return {"started": False, "error": f"{e.__class__.__name__}: {e}"}
        parts = (out.stdout or "").split()
        if len(parts) != 2 or parts[0] != "0":
            for f in (script, plan_path):
                f.unlink(missing_ok=True)
            return {"started": False,
                    "error": f"could not start the helper: {(out.stdout or out.stderr or '').strip()[:300]}"}
        return {"started": True, "helperPid": int(parts[1])}

    def start_detached(self, argv: list[str], log_file: Path) -> dict:
        """Start ``argv`` through WMI, like the restart helper: outside the
        hub's process tree and job, so stopping the hub (or its scheduled task)
        does not end it. WMI gives it the user's default environment; the
        caller passes the hub's own in its plan. Its output is not captured:
        the update helper writes its own log (``log_file``)."""
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            return {"started": False, "error": "PowerShell not found"}
        cmdline = subprocess.list2cmdline(argv)
        ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
              f"-Arguments @{{ CommandLine = {_ps_quote(cmdline)} }}; "
              "[Console]::Out.Write([string]$r.ReturnValue + ' ' + [string]$r.ProcessId)")
        encoded = base64.b64encode(ps.encode("utf-16-le")).decode("ascii")
        try:
            out = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                 capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=60, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            return {"started": False, "error": f"{e.__class__.__name__}: {e}"}
        parts = (out.stdout or "").split()
        if len(parts) != 2 or parts[0] != "0":
            return {"started": False,
                    "error": f"could not start the helper: {(out.stdout or out.stderr or '').strip()[:300]}"}
        return {"started": True, "helperPid": int(parts[1])}

    # ---------- themes ----------

    def list_themes(self) -> list[dict]:
        # The user's custom WT schemes (settings.json) + the cross-platform
        # built-in palette. All are valid chat-window themes; WT-native names are
        # also valid `--colorScheme` values for a real terminal tab.
        names = set(_read_wt_scheme_names()) | set(themes.names())
        return [{"name": n, "file": n} for n in sorted(names, key=str.lower)]

    def current_theme_for_cwd(self, cwd: str) -> str:
        if not cwd:
            return ""
        try:
            return (Path(cwd) / SCHEME_MARKER).read_text(encoding="utf-8").strip()
        except (FileNotFoundError, OSError):
            return ""

    def theme_colors(self, name: str) -> dict:
        """Resolve a scheme name to normalized colors for the headless chat
        window — the user's WT schemes (settings.json) first, else the shared
        built-in palette."""
        if not name:
            return {}
        raw = _read_wt_scheme(name)
        if raw:
            return themes.normalize(raw)
        return themes.colors_for(name)

    def apply_theme(self, session: dict, theme: str, cwd: str = "") -> str:
        return self.set_theme_for_cwd(cwd, theme)

    def set_theme_for_cwd(self, cwd: str, theme: str) -> str:
        if not cwd:
            return "no_cwd"
        try:
            (Path(cwd) / SCHEME_MARKER).write_text(theme + "\n", encoding="utf-8")
        except OSError as e:
            return f"error: {e}"
        # WT can't re-theme a live tab; the scheme is applied at next Open.
        return "queued"

    def prepare_session_theme(self, target_dir: Path) -> None:
        names = _read_wt_scheme_names()
        if not names:
            return
        # Deterministic-ish pick avoids importing random here; any scheme is fine.
        import random
        try:
            (target_dir / SCHEME_MARKER).write_text(
                random.choice(sorted(names)) + "\n", encoding="utf-8")
        except OSError:
            pass

    # ---------- desktop integration ----------

    def open_path(self, path: str, app: str = "default", command: bool = False) -> str:
        p = Path(path)
        if not p.exists():
            return f"path does not exist: {path}"
        if app in ("", "default", "finder", "explorer"):
            # Launch explorer.exe directly rather than os.startfile: ShellExecute
            # can silently no-op when called from a windowless/background process
            # (the dashboard runs under pythonw.exe via a scheduled task).
            # explorer.exe returns exit code 1 even on success, so fire-and-forget.
            try:
                explorer = os.path.join(
                    os.environ.get("WINDIR", r"C:\Windows"), "explorer.exe")
                exe = explorer if os.path.exists(explorer) else "explorer"
                subprocess.Popen([exe, str(p)], close_fds=True)
                return "ok"
            except (OSError, subprocess.SubprocessError) as e:
                return f"error: {e}"
        label, exe, extra = self.launch_target(app, command)
        batch = bool(exe) and exe.lower().endswith((".cmd", ".bat"))
        # A .cmd/.bat runs through cmd.exe, which reads & | < > ^ and %NAME%
        # in its arguments as its own (a folder "a&b" would run "b"): such a
        # folder is not handed to one.
        unsafe = batch and any(_CMD_SPECIAL.search(a) for a in [*extra, str(p)])
        if not exe or unsafe:
            # Not found on this computer: open the folder in Explorer instead.
            try:
                explorer = os.path.join(
                    os.environ.get("WINDIR", r"C:\Windows"), "explorer.exe")
                subprocess.Popen([explorer if os.path.exists(explorer) else "explorer",
                                  str(p)], close_fds=True)
            except (OSError, subprocess.SubprocessError) as e:
                return f"error: {e}"
            if unsafe:
                return (f"{label} starts through a script that would misread the folder's "
                        f"name (it holds & or % or the like), so the folder opened in "
                        f"Explorer instead. Choose another editor in Settings › Editor.")
            return (f"{label} was not found on this computer, so the folder opened in "
                    f"Explorer instead. Choose the editor in Settings › Editor.")
        # A .cmd/.bat (a Toolbox script, VS Code's code.cmd) runs in a console
        # of its own: hidden, so the hub's windowless process flashes nothing.
        flags = _CREATE_NO_WINDOW if batch else 0
        try:
            subprocess.Popen([exe, *extra, str(p)], close_fds=True, creationflags=flags)
            return "ok"
        except (OSError, subprocess.SubprocessError) as e:
            return f"error: {e}"

    # ---------- finding an editor ----------

    posix_command_line = False

    def _scan_editors(self) -> dict[str, str | None]:
        # The Toolbox's installs are listed once for every JetBrains IDE.
        self._toolbox_builds = _toolbox_builds()
        try:
            return super()._scan_editors()
        finally:
            self.__dict__.pop("_toolbox_builds", None)

    def _locate_editor(self, eid: str) -> str | None:
        r"""Where an editor is installed. JetBrains IDEs are often not on PATH:
        the installer puts them under %LOCALAPPDATA%\Programs or Program
        Files\JetBrains, the Toolbox under its apps folder with launch scripts
        in Toolbox\scripts; each version also records where it is in a .home
        file. The newest version found that way wins, then the newest install."""
        local = os.environ.get("LOCALAPPDATA", "")
        found: list[Path] = []
        jb = _JETBRAINS_WIN.get(eid)
        if jb:
            folder, exe = jb
            for root in _program_roots():
                found += _glob_dirs(root / "JetBrains", folder, Path("bin") / exe)
            if local:
                found += _glob_dirs(Path(local) / "Programs", folder, Path("bin") / exe)
            builds = self.__dict__.get("_toolbox_builds")
            for build in (_toolbox_builds() if builds is None else builds):
                if (build / "bin" / exe).is_file():
                    found.append(build / "bin" / exe)
            if local:
                for home in jetbrains_homes(eid, Path(local) / "JetBrains"):
                    if (home / "bin" / exe).is_file():
                        return str(home / "bin" / exe)
            if found:
                return str(max(found, key=_mtime))
            hit = shutil.which(exe)
            if hit:
                return hit
            if local:
                script = Path(local) / "JetBrains" / "Toolbox" / "scripts" / f"{eid}.cmd"
                if script.is_file():
                    # The IDE the script starts, when it names it: run that,
                    # not cmd.exe (which misreads a folder with & or %).
                    return _script_target(script, exe) or str(script)
            return shutil.which(eid)
        for rel in _OTHER_EDITORS_WIN.get(eid, ()):
            for root in ([Path(local) / "Programs"] if local else []) + _program_roots():
                if (root / rel).is_file():
                    return str(root / rel)
        return shutil.which(eid) if eid != "xcode" else None


# IntelliJ-family installs: id → (install folder glob, launcher in its bin).
_JETBRAINS_WIN = {
    "idea":      ("IntelliJ IDEA*", "idea64.exe"),
    "pycharm":   ("PyCharm*", "pycharm64.exe"),
    "webstorm":  ("WebStorm*", "webstorm64.exe"),
    "goland":    ("GoLand*", "goland64.exe"),
    "rustrover": ("RustRover*", "rustrover64.exe"),
    "rubymine":  ("RubyMine*", "rubymine64.exe"),
    "phpstorm":  ("PhpStorm*", "phpstorm64.exe"),
    "clion":     ("CLion*", "clion64.exe"),
    "rider":     ("JetBrains Rider*", "rider64.exe"),
}
# Other editors: the program under %LOCALAPPDATA%\Programs or Program Files.
_OTHER_EDITORS_WIN = {
    "code":   (Path("Microsoft VS Code") / "Code.exe",),
    "cursor": (Path("cursor") / "Cursor.exe", Path("Cursor") / "Cursor.exe"),
}
_CREATE_NO_WINDOW = 0x08000000


def _program_roots() -> list[Path]:
    roots = []
    for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        v = os.environ.get(var)
        if v and Path(v) not in roots:
            roots.append(Path(v))
    return roots


# What cmd.exe reads as its own in a .cmd/.bat's arguments.
_CMD_SPECIAL = re.compile(r'[&|<>^%!"\r\n]')


def _toolbox_builds() -> list[Path]:
    """Each IDE build JetBrains Toolbox installed (apps/<IDE>/ch-*/<build>)."""
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return []
    out = []
    for ch in _glob_dirs(Path(local) / "JetBrains" / "Toolbox" / "apps", "*", Path()):
        try:
            out += [b for b in ch.glob("ch-*/*") if b.is_dir()]
        except OSError:
            pass
    return out


def _script_target(script: Path, exe: str) -> str | None:
    """The ``exe`` a Toolbox launch script starts, when it names one that exists."""
    try:
        text = script.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for m in re.finditer(r'"?([A-Za-z]:\\[^"\r\n]*?\\' + re.escape(exe) + r')"?', text, re.I):
        if os.path.isfile(m.group(1)):
            return m.group(1)
    return None


def _glob_dirs(root: Path, pattern: str, rel: Path) -> list[Path]:
    """``root/<pattern>/rel`` for each folder matching, where it exists."""
    try:
        return [d / rel for d in root.glob(pattern) if d.is_dir() and (d / rel).exists()]
    except OSError:
        return []


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


# ---------- module helpers ----------

def _write_ps1(path: Path, body: str) -> None:
    """Write a .ps1 PowerShell reads as UTF-8. Windows PowerShell 5.1 reads a
    script WITHOUT a byte-order mark in the ANSI code page (cp1252 here), so
    every non-ASCII character of a prompt, path or value in it reached the
    agent as mojibake ("…" became "â€¦"). The BOM makes 5.1
    read UTF-8; pwsh 7 reads UTF-8 either way."""
    path.write_text(body, encoding="utf-8-sig")


def _native_text(text: str) -> str:
    """Prompt text for a here-string that PowerShell hands to a NATIVE program
    (claude/codex). Windows PowerShell 5.1 wraps the argument in double quotes
    but does NOT escape the double quotes inside it, so a prompt containing
    "quoted words" shatters into several arguments on the child's command line
    (codex: "unexpected argument 'fire' found"). The MSVC/Rust argv parser
    reads \" as a literal quote, and backslashes right before a quote must be
    doubled. pwsh 7.3+ does this itself; 5.1 needs it done here."""
    text = (text or "").replace("\r\n", "\n")
    return re.sub(r'(\\*)"', lambda m: m.group(1) * 2 + '\\"', text)


def _ps_quote(s: str) -> str:
    """Single-quote a string for PowerShell (doubling embedded single quotes)."""
    return "'" + s.replace("'", "''") + "'"


_WT_SETTINGS_CANDIDATES = [
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows Terminal" / "settings.json",
]


def _wt_settings_path() -> Path | None:
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        # Store-installed Windows Terminal lives under a Packages\...\LocalState dir.
        pkgs = Path(local) / "Packages"
        if pkgs.is_dir():
            for pkg in pkgs.glob("Microsoft.WindowsTerminal*"):
                cand = pkg / "LocalState" / "settings.json"
                if cand.exists():
                    return cand
    for cand in _WT_SETTINGS_CANDIDATES:
        if cand.exists():
            return cand
    return None


def _read_wt_scheme_names() -> list[str]:
    path = _wt_settings_path()
    if not path:
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    data = _loads_jsonc(raw)
    if not isinstance(data, dict):
        return []
    schemes = data.get("schemes")
    names: list[str] = []
    if isinstance(schemes, list):
        for s in schemes:
            if isinstance(s, dict) and isinstance(s.get("name"), str):
                names.append(s["name"])
    return names


def _read_wt_scheme(name: str) -> dict:
    """Full color dict for a user-defined scheme in settings.json, by name
    (case-insensitive). Empty if not found there (a built-in lives elsewhere)."""
    if not name:
        return {}
    path = _wt_settings_path()
    if not path:
        return {}
    try:
        data = _loads_jsonc(path.read_text(encoding="utf-8"))
    except OSError:
        return {}
    schemes = data.get("schemes") if isinstance(data, dict) else None
    if isinstance(schemes, list):
        for s in schemes:
            if isinstance(s, dict) and str(s.get("name", "")).lower() == name.lower():
                return s
    return {}


def _loads_jsonc(text: str):
    """Parse JSON that may contain // and /* */ comments and trailing commas
    (Windows Terminal's settings.json is JSONC)."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Strip block comments, then line comments, then trailing commas.
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"(^|[^:])//[^\n]*", lambda m: m.group(1), text)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None

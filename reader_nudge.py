"""A one-line reminder to hand a reading sweep to the cheap reader (#457).

Task owners and PO rooms have a cheap Haiku reader (#320, the Agent tool's
``ensemble-reader:reader``), and their brief says when to use it, but in the
week to 12-02 owners still made ~730 sweeps of three or more reads and
searches themselves: the brief line was in every one of those conversations,
99% of the sweep calls were shell ``grep``/``sed``/``cat``, and most came
deep into a session, long after the brief. So the reminder comes where the
sweep is: after the ``--after``-th exploration call in a row (Read, Grep,
Glob, a shell command that only prints or searches files) over two or more
targets with no edit in between, Claude is told in one line of
``hookSpecificOutput.additionalContext`` to hand the rest to the reader; again
every ``--every`` calls while the sweep goes on.

What ends a sweep (as ``tools/measure_exploration_reads.py`` counts one): an
edit, any other tool call (a test run, a chat message, a subagent: a sweep
handed to the reader ends there), a git history command, a new prompt.
``ToolSearch``/``TodoWrite`` are neutral. A Read of a file the session has
edited is neutral too: the reader is never for the lines you will edit.

Registered by the hub (``dashboard._add_reader_nudge``) for PostToolUse on
every tool and for UserPromptSubmit, in the settings of every Claude launch
(owners, reviewers, PO and other rooms); it speaks only when the launch set
``ENSEMBLE_READER_NUDGE`` (the hub sets it wherever the reader is given: on
every launch while the ``cheapReader`` setting is on, P505). It never blocks
a call and never changes one: any error, any input it does not understand,
exits 0 with nothing printed.

The same script carries a second reminder (P552), because it already runs
after every tool call: a task's owner (``ENSEMBLE_PROGRESS_NUDGE``) that has
worked :data:`PROGRESS_AFTER_S` since its prompt and sent no
``ensemble_report`` is told once per session to say what it is doing. It
arrives with a tool result, so it costs no turn.

State: one small JSON file per session under ``--state`` (the run so far,
the files the session edited); files untouched for three days are removed
when a new session starts. Standard library only.

Usage (set by the hub)::

    python reader_nudge.py --state <dir> [--after 3] [--every 8]
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time

ENV = "ENSEMBLE_READER_NUDGE"
PROGRESS_ENV = "ENSEMBLE_PROGRESS_NUDGE"
PROGRESS_AFTER_S = 600
REPORT_TOOL = "ensemble_report"
PROGRESS_LINE = (
    "[hub] You have worked for about ten minutes and your chat says nothing yet. With your "
    "next tool call, send ensemble_report kind progress: your plan in 2 to 5 short lines, "
    "what you do now and what comes next, in plain words.")
READER = "ensemble-reader:reader"
AFTER_DEFAULT = 3
EVERY_DEFAULT = 8
STATE_DAYS = 3

NEUTRAL_TOOLS = frozenset({"ToolSearch", "TodoWrite"})
EDIT_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
SHELL_TOOLS = frozenset({"Bash", "PowerShell"})
SKIP_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".ico",
    ".heic", ".heif", ".avif", ".pdf",
})
# The same words tools/measure_exploration_reads.py classes as dump/search.
DUMP_WORDS = frozenset({"cat", "head", "tail", "sed", "awk", "get-content", "gc", "type",
                        "more", "nl", "bat", "less", "od", "xxd"})
SEARCH_WORDS = frozenset({"grep", "egrep", "fgrep", "rg", "find", "fd", "ls", "dir", "tree",
                          "wc", "select-string", "sls", "get-childitem", "gci", "test-path",
                          "findstr", "where", "which", "resolve-path", "get-item",
                          "measure-object", "sort", "uniq", "cut", "echo"})
GIT_SEARCH = frozenset({"grep", "ls-files", "ls-tree"})
PREFIX_WORDS = frozenset({"rtk", "sudo", "time"})
OPERATORS = frozenset({"|", "||", "&&", ";", "&", "\n", ";;", "|&"})
# ``2>&1``, ``>&2``, ``&>``: a stream joined to another, not a command break.
_FD_DUP_RE = re.compile(r"\d?>&\d|&>>?")
_PATH_TOKEN_RE = re.compile(r"[\w.\-/\\:~]+\.[A-Za-z0-9]{1,6}\b")
# Where output may go without writing a file: a stream (``>&2``, ``>&-``)
# or the null device.
NULL_SINKS = frozenset({"/dev/null", "nul", "$null"})
# Commands that list or find files: about other files too, even when the line
# names one the session edited.
LISTING_WORDS = frozenset({"find", "fd", "ls", "dir", "tree", "get-childitem", "gci",
                           "where", "which", "test-path", "resolve-path", "get-item"})
# Commands that search the files they are given (or every file, given none).
GREP_WORDS = frozenset({"grep", "egrep", "fgrep", "rg", "select-string", "sls", "findstr"})
# Options of those that take the next word as their value.
_VALUE_OPTIONS = frozenset({"-A", "-B", "-C", "-m", "-g", "-t", "-d", "--glob", "--type",
                            "--include", "--exclude", "--max-count", "--context",
                            "--after-context", "--before-context"})
_PATTERN_OPTIONS = frozenset({"-e", "-f", "--regexp", "--file"})


def _redirects(command: str) -> list[tuple[str, str]]:
    """Every unquoted, unescaped output redirection of a shell line, as
    (operator, target word unquoted): ``2> f`` -> (">", "f"), ``2>&1`` ->
    (">&", "1"). Quoted or escaped ``>`` is text, not a redirection."""
    out: list[tuple[str, str]] = []
    i, n, quote = 0, len(command), ""
    while i < n:
        ch = command[i]
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"':
                i += 1
            i += 1
            continue
        if ch in "'\"":
            quote = ch
        elif ch == "\\":
            i += 1
        elif ch == ">":
            op = ">"
            i += 1
            while i < n and command[i] in ">|&":
                op += command[i]
                i += 1
            while i < n and command[i] in " \t":
                i += 1
            word, wq = "", ""
            while i < n:
                c = command[i]
                if wq:
                    if c == wq:
                        wq = ""
                    else:
                        word += c
                elif c in "'\"":
                    wq = c
                elif c == "\\" and i + 1 < n:
                    i += 1
                    word += command[i]
                elif c in " \t\n;|&<>()":
                    break
                else:
                    word += c
                i += 1
            out.append((op, word))
            continue
        i += 1
    return out


def writes_file(command: str) -> bool:
    """Whether a shell line sends output to a file: then it is not reading.
    A stream join (``2>&1``, ``>&-``) or the null device is not a file."""
    for op, target in _redirects(command or ""):
        if op.endswith("&") and (target.isdigit() or target == "-"):
            continue
        if target.lower() in NULL_SINKS:
            continue
        return True
    return False


def _basename(path) -> str:
    return re.split(r"[/\\]", str(path or ""))[-1].lower()


def _segments(command: str) -> list[list[str]]:
    """The simple commands of a shell line, split at pipes, ``&&``, ``;``."""
    command = _FD_DUP_RE.sub(" ", command.replace("\r", ""))
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
    lexer.whitespace = " \t"
    lexer.whitespace_split = True
    out: list[list[str]] = [[]]
    for token in lexer:
        if token in OPERATORS or set(token) <= set(";&|\n"):
            out.append([])
        else:
            for i, part in enumerate(token.split("\n")):
                if i:
                    out.append([])
                if part:
                    out[-1].append(part)
    return [seg for seg in out if seg]


def shell_kind(command: str) -> str:
    """``explore`` for a shell line that only prints or searches files (every
    segment), ``other`` for anything else (git history included: it is not a
    reading sweep a reader would take)."""
    try:
        segments = _segments(command)
    except ValueError:                                      # an unclosed quote
        return "other"
    if not segments or writes_file(command):
        return "other"
    for words in segments:
        while words and (words[0].lower() in PREFIX_WORDS or "=" in words[0]):
            words = words[1:]
        if not words:
            continue
        head = re.split(r"[/\\]", words[0].lower())[-1]
        if head in {"cd", "set-location", "pushd", "popd"}:
            continue
        if head in {"git", "git.exe"}:
            args = [w for w in words[1:] if not w.startswith("-")]
            sub = args[0].lower() if args else ""
            if sub == "show" and any(":" in a and not a.startswith("http") for a in args[1:]):
                continue
            if sub in GIT_SEARCH:
                continue
            return "other"
        if head in DUMP_WORDS or head in SEARCH_WORDS:
            if head == "sed" and any(w == "-i" or w.startswith(("-i", "--in-place")) for w in words[1:]):
                return "other"
            continue
        return "other"
    return "explore"


def edited_names(tool_input: dict) -> set[str]:
    """Basenames of every file an edit call writes: ``file_path``,
    ``notebook_path`` and each MultiEdit ``edits[].file_path``."""
    paths = [tool_input.get("file_path"), tool_input.get("notebook_path")]
    edits = tool_input.get("edits")
    if isinstance(edits, list):
        paths += [e.get("file_path") for e in edits if isinstance(e, dict)]
    return {name for name in map(_basename, paths) if name}


def search_target(tool_input: dict, cwd: str = "") -> str:
    """What a Grep/Glob call looks through: a single file counts as that file
    (another pattern in it is the same file; a file on disk with no extension
    too), a folder search as its pattern and place (it spans many files).
    Files are named by basename everywhere here, as a shell line names them."""
    path = str(tool_input.get("path") or "")
    name = _basename(path)
    if name:
        full = os.path.join(cwd, path) if cwd and not os.path.isabs(path) else path
        try:
            on_disk = os.path.isfile(full)
            folder = os.path.isdir(full)
        except (OSError, ValueError):
            on_disk = folder = False
        if on_disk or (not folder and _PATH_TOKEN_RE.fullmatch(name)):
            return name
    return f"{tool_input.get('pattern', '')}@{path}@{tool_input.get('glob', '')}".lower()


def path_targets(text: str) -> set[str]:
    names = set()
    for token in _PATH_TOKEN_RE.findall(text or ""):
        name = re.split(r"[/\\]", token)[-1].lower()
        if name and not name.startswith("."):
            names.add(name)
    return names


def _is_file_word(word: str, cwd: str = "") -> bool:
    name = _basename(word)
    if not name or name in {".", ".."} or any(c in word for c in "*?[{"):
        return False
    full = os.path.join(cwd, word) if cwd and not os.path.isabs(word) else word
    try:
        if os.path.isdir(full):
            return False
        if os.path.isfile(full):
            return True
    except (OSError, ValueError):
        pass
    return bool(_PATH_TOKEN_RE.fullmatch(name)) and not word.endswith(("/", "\\"))


def scoped_to_files(command: str, cwd: str = "") -> bool:
    """Whether every search in a shell line looks only through files it names
    (or, after a pipe, through its input): ``grep -n x a.py`` is, ``grep -rn x
    a.py src/``, ``rg x`` and any listing (``find``, ``ls``) are not. Only such
    a line can be work on the files it names."""
    try:
        segments = _segments(command)
    except ValueError:
        return False
    for index, words in enumerate(segments):
        while words and (words[0].lower() in PREFIX_WORDS or "=" in words[0]):
            words = words[1:]
        if not words:
            continue
        head = re.split(r"[/\\]", words[0].lower())[-1]
        rest = words[1:]
        if head in {"git", "git.exe"}:
            subs = [w for w in rest if not w.startswith("-")]
            if subs and subs[0].lower() in {"ls-files", "ls-tree"}:
                return False
            if not (subs and subs[0].lower() == "grep"):
                continue
            head, rest = "grep", rest[rest.index(subs[0]) + 1:]
        if head in LISTING_WORDS:
            return False
        if head not in GREP_WORDS:
            continue
        operands, pattern_given, skip = [], False, False
        for word in rest:
            if skip:
                skip = False
                continue
            if word in _PATTERN_OPTIONS:
                pattern_given = skip = True
            elif word in _VALUE_OPTIONS:
                skip = True
            elif word == "--" or (word.startswith("-") and len(word) > 1):
                continue
            else:
                operands.append(word)
        files = operands if pattern_given else operands[1:]
        if not files:
            if index == 0:                  # no file: the whole folder (rg) or nothing
                return False
            continue                        # after a pipe: its input
        if not all(_is_file_word(w, cwd) for w in files):
            return False
    return True


def classify(tool: str, tool_input: dict, edited: set[str], cwd: str = "") -> tuple[str, set[str]]:
    """(kind, targets) of one tool call: kind is explore, neutral, edit or
    other (which ends a sweep). Reading or searching only files the session
    edited is neutral: that is the work on the lines it edits."""
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool in NEUTRAL_TOOLS:
        return "neutral", set()
    if tool in EDIT_TOOLS:
        return "edit", edited_names(tool_input)
    if tool == "Read":
        name = _basename(tool_input.get("file_path"))
        if os.path.splitext(name)[1] in SKIP_SUFFIXES:
            return "other", set()
        if name in edited:
            return "neutral", set()
        return "explore", {name}
    if tool in {"Grep", "Glob"}:
        target = search_target(tool_input, cwd)
        if target in edited:
            return "neutral", set()
        return "explore", {target}
    if tool in SHELL_TOOLS:
        command = str(tool_input.get("command") or "")
        if shell_kind(command) != "explore":
            return "other", set()
        targets = path_targets(command)
        if targets and targets <= edited and scoped_to_files(command, cwd):
            return "neutral", set()
        return "explore", (targets - edited) or {command.strip().lower()[:80]}
    return "other", set()


def message(calls: int, targets: int) -> str:
    return (f"[hub] {calls} reads/searches in a row over {targets} files, no edit. "
            f"If more reading is coming, hand it to the cheap reader: the Agent tool with "
            f"subagent_type `{READER}` (Haiku), one question, and keep its file:line answer. "
            f"Read yourself only the lines you will edit or quote.")


def step(state: dict, tool: str, tool_input: dict, after: int = AFTER_DEFAULT,
         every: int = EVERY_DEFAULT, cwd: str = "") -> str | None:
    """Advance ``state`` by one tool call; the reminder to give, or None."""
    edited = set(state.get("edited") or [])
    kind, targets = classify(tool, tool_input, edited, cwd)
    if kind == "neutral":
        return None
    if kind != "explore":
        if kind == "edit":
            edited |= {t for t in targets if t}
            state["edited"] = sorted(edited)[-200:]
        state.update(run=0, targets=[], nudged=0)
        return None
    run = int(state.get("run") or 0) + 1
    seen = set(state.get("targets") or []) | targets
    state["run"] = run
    state["targets"] = sorted(seen)[:50]
    nudged = int(state.get("nudged") or 0)
    if len(seen) < 2 or run < after:
        return None
    due = after if not nudged else nudged + max(1, every)
    if run < due:
        return None
    state["nudged"] = run
    return message(run, len(seen))


def progress_step(state: dict, tool: str, now: float) -> str | None:
    """Advance the progress reminder by one tool call; the line, or None. A
    report of any kind, or the reminder itself, ends it for the session."""
    if state.get("spoke"):
        return None
    if tool.rsplit("__", 1)[-1] == REPORT_TOOL:
        state["spoke"] = True
        return None
    if now - state.setdefault("since", now) < PROGRESS_AFTER_S:
        return None
    state["spoke"] = True
    return PROGRESS_LINE


def _state_path(folder: str, session: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session)[:100] or "session"
    return os.path.join(folder, safe + ".json")


def _load(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def _save(path: str, state: dict) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def _prune(folder: str, now: float) -> None:
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        full = os.path.join(folder, name)
        try:
            if now - os.path.getmtime(full) > STATE_DAYS * 86400:
                os.remove(full)
        except OSError:
            pass


def handle(data, folder: str, after: int = AFTER_DEFAULT, every: int = EVERY_DEFAULT,
           environ=None) -> dict | None:
    """The hook's answer to one event, or None for nothing to say."""
    environ = os.environ if environ is None else environ
    reader, progress = bool(environ.get(ENV)), bool(environ.get(PROGRESS_ENV))
    if not (reader or progress) or not folder or not isinstance(data, dict):
        return None
    session = str(data.get("session_id") or "")
    if not session:
        return None
    # A subagent's calls (the reader, Explore) come under the parent's
    # session with an agent_id: they are the hand-off, not the parent's sweep.
    if data.get("agent_id"):
        return None
    event = data.get("hook_event_name")
    if event not in {"PostToolUse", "UserPromptSubmit"}:
        return None
    os.makedirs(folder, exist_ok=True)
    path = _state_path(folder, session)
    state = _load(path)
    if state is None:
        _prune(folder, time.time())
        state = {}
    if event == "UserPromptSubmit":
        if state.get("run") or "since" in state:
            state.pop("since", None)            # time spent idle is not work
            state.update(run=0, targets=[], nudged=0)
            _save(path, state)
        return None
    tool = str(data.get("tool_name") or "")
    notes = [step(state, tool, data.get("tool_input") or {}, after, every,
                  str(data.get("cwd") or "")) if reader else None,
             progress_step(state, tool, time.time()) if progress else None]
    _save(path, state)
    notes = [n for n in notes if n]
    if not notes:
        return None
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                   "additionalContext": "\n".join(notes)}}


def _arg(argv: list[str], flag: str, default):
    try:
        value = argv[argv.index(flag) + 1]
    except (ValueError, IndexError):
        return default
    return type(default)(value) if default is not None else value


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if not (os.environ.get(ENV) or os.environ.get(PROGRESS_ENV)):
            return 0
        folder = _arg(argv, "--state", None)
        after = _arg(argv, "--after", AFTER_DEFAULT)
        every = _arg(argv, "--every", EVERY_DEFAULT)
        data = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
        out = handle(data, folder, after, every)
        if out is not None:
            sys.stdout.write(json.dumps(out, ensure_ascii=False))
            sys.stdout.flush()
    except BaseException:                                    # noqa: BLE001 — never in the tool's way
        pass
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())

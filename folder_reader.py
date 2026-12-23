"""Long folder walks, made outside the hub's process (ED-522).

Every call about a file (a stat, the next name of a folder) gives up Python's
lock and queues to get it back: up to 5 ms each time another thread computes.
A folder of tens of thousands of files is about 170,000 such calls: 0.3 s
alone, 10 to 19 s beside the hub's other work. So a walk that turns out to be
long runs in a short-lived program of its own, which queues behind nobody,
and the hub reads one answer from it.

``run`` is the hub's side; ``main`` the program: it reads one request (JSON
on stdin) and writes one answer (marshal: the same Python wrote it, and 40,000
names load in about 10 ms). Request and answer go through temporary files, not
pipes: a pipe hands over a few KB at a time, a wait for the lock each.
"""
from __future__ import annotations

import json
import marshal
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import app_version

SMALL = 200         # entries walked in the hub itself; a folder with more goes to the program
TIMEOUT_S = 20.0    # a walk of 43,000 files takes under a second; after this the hub walks by itself
RUNS = 0            # programs started (the tests count them)


def run(what: str, *args):
    """The answer of ``what`` (a key of ``_ASKS``) for ``args``, or None when
    the program could not give one: the caller then does it itself."""
    global RUNS
    argv = app_version.script_argv("folder_reader", Path(__file__).resolve())
    if not app_version.packaged():
        argv = [argv[0], "-X", "utf8", *argv[1:]]
    try:
        with tempfile.TemporaryFile() as ask, tempfile.TemporaryFile() as answer, \
                tempfile.TemporaryFile() as said:
            ask.write(json.dumps([what, *args]).encode("ascii"))
            ask.seek(0)
            RUNS += 1
            code = subprocess.run(argv, stdin=ask, stdout=answer, stderr=said, timeout=TIMEOUT_S,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
            if code != 0:
                said.seek(0)
                last = said.read().decode("utf-8", "replace").strip().splitlines()[-1:]
                raise ValueError(": ".join([f"exit code {code}", *last]))
            answer.seek(0)
            return marshal.loads(answer.read())
    except (OSError, ValueError, EOFError, TypeError, subprocess.SubprocessError) as e:
        print(f"[folder-reader] {what}: {type(e).__name__}: {str(e)[:200]}; done in the hub instead", flush=True)
        return None


def _names(top: str, cap: int):
    import file_refs
    return file_refs.walk_here(top, cap)


def _documents(docs_dir: str, code_docs: str, limit: int, key: str, not_checkouts: list[str]):
    import project_docs
    import readable_names
    readable_names.not_checkouts = lambda: not_checkouts
    return project_docs.list_documents(docs_dir, code_docs, limit, key)


_ASKS = {"names": _names, "documents": _documents}


def main() -> int:
    what, *args = json.loads(sys.stdin.buffer.read())
    sys.stdout.buffer.write(marshal.dumps(_ASKS[what](*args)))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())

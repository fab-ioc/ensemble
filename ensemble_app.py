"""The entry point of the built app (Ensemble.exe, Ensemble.app).

A built app has no Python next to it, so the scripts the hub starts as
processes of their own (the agents' hooks and status line, the searches) run
through the app itself: ``Ensemble --run agent_hook ...`` is
``python agent_hook.py ...`` (see ``app_version.script_argv``). Anything else
starts the hub, with ``dashboard.py``'s own arguments.
"""
from __future__ import annotations

import multiprocessing
import json
import os
import sys


def _utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


# Each script's ``if __name__ == "__main__"`` block, as a function.
def _agent_hook(argv: list[str]) -> None:
    import agent_hook
    # Straight out, without the interpreter's teardown: the agent is waiting.
    os._exit(agent_hook.main())


def _task_tool_hook(argv: list[str]) -> None:
    import task_tool_hook
    _utf8_stdio()
    sys.exit(task_tool_hook.main())


def _reader_nudge(argv: list[str]) -> None:
    import reader_nudge
    _utf8_stdio()
    sys.exit(reader_nudge.main(argv[1:]))


def _artifact_guard(argv: list[str]) -> None:
    import artifact_guard
    _utf8_stdio()
    sys.exit(artifact_guard.main())


def _usage_statusline(argv: list[str]) -> None:
    import usage_statusline
    sys.exit(usage_statusline.main(argv))


def _workspace_search(argv: list[str]) -> None:
    import workspace_search
    sys.exit(workspace_search.main())


def _folder_reader(argv: list[str]) -> None:
    # Long folder walks, made outside the hub (ED-522).
    import folder_reader
    sys.exit(folder_reader.main())


def _state_db(argv: list[str]) -> None:
    # The database beside the files: its check and the way back (docs/database.md).
    import state_db
    sys.exit(state_db.main(argv[1:]))


def _global_search(argv: list[str]) -> None:
    import global_search
    global_search.main()


def _indexer(argv: list[str]) -> None:
    # Reads the transcripts beside the hub (#493, docs/indexer.md).
    import indexer
    sys.exit(indexer.main())


def _capture_tools(argv: list[str]) -> None:
    # Makes the environment that reads video captures (#511, docs/captures.md).
    import capture_tools
    code = capture_tools.main(argv[1:])
    sys.stdout.flush()
    os._exit(code)


def _scheduler(argv: list[str]) -> None:
    # Looks over the chats for the hub's timed jobs (#499, docs/scheduler.md).
    import scheduler
    sys.exit(scheduler.main())


def _app_update(argv: list[str]) -> None:
    import app_update
    sys.exit(app_update.main(argv))


def _pty_host(argv: list[str]) -> None:
    from pathlib import Path
    from backends import ptyhost
    if len(argv) >= 3 and argv[1] == "--stop":
        pin = json.loads(Path(argv[3]).read_text(encoding="utf-8")) if len(argv) > 3 else None
        sys.exit(0 if ptyhost.stop(Path(argv[2]), expected=pin) else 1)
    if len(argv) >= 3 and argv[1] == "--force-stop":
        pin = json.loads(Path(argv[2]).read_text(encoding="utf-8"))
        sys.exit(0 if ptyhost.force_stop(pin) else 1)
    ptyhost.serve(Path(argv[1]))


def _restart_helper(argv: list[str]) -> None:
    import restart_helper
    sys.exit(restart_helper.run(argv[1]))


def _restart_guard(argv: list[str]) -> None:
    # The Linux launcher's stop and the installer's update ask it first.
    import restart_guard
    sys.exit(restart_guard.main(argv[1:]))


SCRIPTS = {
    "app_update": _app_update,
    "pty_host": _pty_host,
    "restart_helper": _restart_helper,
    "restart_guard": _restart_guard,
    "agent_hook": _agent_hook,
    "task_tool_hook": _task_tool_hook,
    "artifact_guard": _artifact_guard,
    "reader_nudge": _reader_nudge,
    "usage_statusline": _usage_statusline,
    "workspace_search": _workspace_search,
    "global_search": _global_search,
    "indexer": _indexer,
    "folder_reader": _folder_reader,
    "capture_tools": _capture_tools,
    "scheduler": _scheduler,
    "state_db": _state_db,
}


def main() -> None:
    # The global search scans with worker processes, which a built app starts
    # as itself: this answers them before anything else runs.
    multiprocessing.freeze_support()
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == "--run":
        run = SCRIPTS.get(args[1])
        if run is None:
            print(f"unknown script: {args[1]}", file=sys.stderr)
            sys.exit(2)
        sys.argv = [args[1] + ".py", *args[2:]]
        run(sys.argv)
        return
    # Release rehearsal only: the updater's preflight starts on a spare port,
    # then this deliberately broken candidate exits on the hub's real port.
    # The old installed app does not know this variable and can roll back.
    fail_port = os.environ.get("ENSEMBLE_UPDATE_TEST_FAIL_PORT")
    fail_version = os.environ.get("ENSEMBLE_UPDATE_TEST_FAIL_VERSION")
    if (fail_port and fail_version and "--port" in args
            and args[args.index("--port") + 1] == fail_port):
        import app_version
        if app_version.VERSION == fail_version:
            print("release test: candidate exits on the hub port", file=sys.stderr)
            sys.exit(77)
    if os.environ.get("ENSEMBLE_HUB_COPY"):
        # A copy its running hub started (hub_copies.py): the launcher's look
        # at the port would find that hub and leave.
        import dashboard
        sys.argv = ["dashboard.py", *args]
        dashboard.main()
        return
    import app_launch
    sys.exit(app_launch.main(args))


if __name__ == "__main__":
    main()

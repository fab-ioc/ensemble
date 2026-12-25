# Contributor guide

## Architecture

The hub is a Python HTTP server in `dashboard.py`. It keeps project, task and settings state under `~/.ensemble` and provides the browser pages and the `ensemble` MCP endpoint. `chatroom.py` stores collaboration messages; `ensemble_tools.py` applies role checks to task and project tools. The front end is in `index.html`, `session.html` and `fileview.html`, with shared code in `static/`. Agent adapters and operating-system terminal backends are in `agents/` and `backends/`.

The repository keeps these root modules in place because tests, packaging and imports use them. See [session action notes](session-actions.md) for the actions shared by session and file views.

## Layout of the repository


| Path | What it is |
|---|---|
| `dashboard.py` | The hub: HTTP server, API, MCP endpoint, task launching, settings |
| `index.html` | The main page: projects, board, task panel, settings |
| `session.html` | A task's or PO's chat page |
| `fileview.html` | The file viewer that links open in |
| `capture.html` | The recorder's window, `/recorder` (experimental, [captures.md](captures.md#the-recorder)) |
| `static/` | Scripts the pages share (syntax highlighting, comments), the Dock library, the web manifest and app icons |
| `front_door.py`, `front_door_app.py` | Which server listens on the port, and the Starlette front door, off by default ([front-door.md](front-door.md)) |
| `hub_copies.py`, `copies.py` | The parent process of a hub that runs as 2 to 4 copies, and what the copies share, off by default ([copies.md](copies.md)) |
| `request_kinds.py` | Every kind of request the hub answers, read, write or stream; a new address goes in here ([requests.md](requests.md)) |
| `changes.py` | The change counter: every save counted, "what changed since N" ([changes.md](changes.md)) |
| `change_watch.py` | Looks, while a page listens, at what changes without a save (transcripts, clock states, page files) and counts it |
| `static/hub-line.js` | The browser's one live line to the hub, and which list is read when |
| `chat_store.py` | The one door for saves of a chat, its points, threads, sends and cards ([changes.md](changes.md#the-chat-store)) |
| `state_db.py` | The database beside the hub's files: writing, checks and the way back ([database.md](database.md)) |
| `db_lists.py`, `list_facts.py` | The task and project lists read from that database, side by side with the files first; what the lists say from a chat's messages ([database.md](database.md#where-the-lists-are-read-from)) |
| `db_inbox.py`, `inbox_facts.py` | The Inbox and "needs you" read from that database; which of a chat's messages they look at ([database.md](database.md#the-inbox-and-needs-you)) |
| `db_chats.py` | A chat's messages and the records of its threads read from that database, a page at a time ([database.md](database.md#chats)) |
| `indexer.py`, `index_reader.py`, `transcript_facts.py` | The indexer helper, a program of its own that reads transcripts and chats for the session list and the search; the hub's side of it; what is read from a transcript line ([indexer.md](indexer.md)) |
| `folder_reader.py` | A short-lived program that walks a folder of more than 200 entries for the hub (the Documents list, the search for a file by its name), so the file calls do not queue behind the hub's other work |
| `scheduler.py`, `scheduler_hub.py` | The scheduler helper, a program of its own that looks over the chats for the hub's timed jobs; the hub's side of it, which runs them ([scheduler.md](scheduler.md)) |
| `chatroom.py` | Task rooms: participants, messages, who a message wakes |
| `ensemble_tools.py` | The `ensemble_*` MCP tools and their role checks |
| `digest.py` | The PO's progress check |
| `rotation.py` | Handovers and fresh sessions past the token limit |
| `notify.py`, `webpush.py` | Notifications on your devices: what notifies, the devices, Web Push encryption and signing |
| `due.py` | What a handover's `## Due` section names for a time, typed into its idle agent then |
| `attention.py` | Needs you: blocked, stalled, dead or waiting tasks |
| `agent_hooks.py`, `agent_hook.py` | What each Claude agent says it is doing, through its Claude Code hooks; `attention.py` reads it before the agent's screen. Also since when it works or is idle, its last step and its to-do item (`doing`), which the pages show where the agent wrote no note |
| `usage.py`, `usage_statusline.py` | Plan allowance readings for Claude and Codex |
| `backup.py`, `git_lock.py` | Backup of the projects folder to git, and a remote if one is set; the leftover git locks it may clear |
| `git_disk.py` | What the disk under the backup or a file history does with capitals and executable marks, so a repository moved from another disk goes on |
| `captures.py` | Video captures (experimental): recordings of a browser tab, received in pieces and stored outside every project ([captures.md](captures.md)) |
| `capture_jobs.py`, `capture_worker.py`, `capture_tools.py` | Transcript and pictures of a video capture: the hub's side; the program that makes them, which nothing imports; the setup of its optional environment ([captures.md](captures.md)) |
| `legacy_install.py` | Moving from claude-dashboard: copies its state into `~/.ensemble` at startup |
| `history.py` | A documents project's file history |
| `task_numbers.py`, `message_refs.py`, `workspace_search.py`, `peer_process.py` | Task numbers (`#18`, `ED-18`), links to messages, Workspace search, caller detection |
| `agents/` | Adapters for Claude Code and Codex |
| `backends/` | Per-OS code (Windows, macOS, Linux) and the headless terminal runner |
| `skills/` | The two agent skills |
| `tests/` | The test suite |
| `tools/` | Maintenance tools and the documentation screenshot builder |
| `docs/` | The user guide and reproducible Paper-theme screenshots |
| `ensemble.ps1`, `install-task.ps1`, `restart-hub.ps1` | Windows: start and stop, autostart task, restart helper |
| `ensemble`, `install-launchd.sh`, `com.ensemble.dashboard.plist.template` | macOS: start and stop, LaunchAgent |
| `install-systemd.sh` | Linux: the systemd user unit (`ensemble` starts and stops there too) |
| `restart_guard.py` | Linux: moves a project's long-running processes out of the hub's cgroups before its unit stops |
| `requirements.txt` | `pywinpty` / `ptyprocess` |
| `requirements-front-door.txt` | The front door's packages, pinned with hashes |
| `requirements-captures.txt` | The speech tools' packages, pinned with hashes; installed only when a person asks |
| `ensemble_app.py`, `app_launch.py`, `app_version.py`, `app_update.py`, `app_setup.py` | The built app: its entry, start, version, Update now from GitHub Releases, agent check and start at sign-in |
| `packaging/`, `.github/workflows/release.yml` | The PyInstaller build, the Windows installer (Inno Setup) and the release workflow |
| `LICENSE` | MIT |

## What a task says it is doing

A task's owner writes its plan, what it does now and what comes next with `ensemble_report`, kind `progress`. The message goes to the task's own chat only: no PO is told, nothing is asked, and it makes no unread dot.

- **The instruction** is `PROGRESS_NOTE` in `dashboard.py`. `progress_briefing` adds it at every launch and rotation for every task owner, in a project or in none, never for a reviewer or a PO; the `RESUME_NOTES` carry it as well. A Claude owner that has worked ten minutes without any `ensemble_report` is reminded once, by the hook in `reader_nudge.py`; Codex has no such hook.
- **The latest of it** is the room's `stateNote`, written by `chatroom.record_progress`: `plan` (a list) with `planAt`; `done`, `now` and `next` with `stepAt`; `by`, `at`, and `text`, the one line the board card shows. A key that was not given is absent. The plan stays until another is given; `done`, `now` and `next` always belong to one moment, and a completed, blocked or question report removes them.
- **To read it**: `brief.state` on a row of `/api/sessions`, or `stateNote` in `/api/room?id=`.

## Adding an agent

Claude Code and Codex are two implementations of one agent interface, `AgentType` in `agents/base.py`. It is kept apart from the operating-system terminal layer in `backends/`: `backends/` decides *where* a session runs (a terminal window on Windows, macOS or Linux, or the headless runner), `agents/` decides *what* runs in it. A backend takes the agent's command as given, so a new agent's launch and resume commands pass through it unchanged; the Windows and macOS backends still keep a few older Claude-specific fallback paths, which a new agent does not use.

An agent class says:

| Member | What it gives the hub |
|---|---|
| `key`, `display_name` | The kind's name in seats, line-ups and labels |
| `installed()` | Whether the CLI is on this machine |
| `list_sessions(limit)` | The CLI's own past sessions, as `AgentSession` rows, for session history and adopting a session |
| `launch_argv(cwd, prompt, extra)` | The command that starts a new session |
| `resume_argv(session_id, extra)` | The command that resumes a session by its id |
| `ensure_trusted(cwd)` (optional) | Clears the CLI's first-run trust prompt so an unattended launch does not wait on it |

Register the class in `_REGISTRY` in `agents/__init__.py`; `/api/agents` and `get_agent()` then know it.

That is the start, not the whole job. Today these parts of the hub name Claude and Codex directly, and a third kind needs code in each:

- **Launching a hub agent** (`dashboard.py`): the `ensemble` MCP server is wired per CLI (a `--mcp-config` file for Claude, `-c mcp_servers…` for Codex), and so are the model and effort flags and the sign-in check.
- **Models**: `agent_models.py` (`KINDS`) and the model pickers in Settings → Agent models.
- **Usage and pacing**: `usage.py` reads each CLI's plan allowance in its own way, and `plan_weights.py`, `pacing.py` and the owner choice in `rotation.py` (`_OTHER_KIND`) balance work between exactly these two kinds.
- **Idle and attention**: `attention.py` and `agent_hooks.py` recognise each CLI's prompt and status (Claude through its hooks, Codex through its terminal). An agent without hooks has no last step and no to-do item: its task shows only its own notes.
- **Pages**: the agent pickers and labels in `index.html` and `session.html`.

## Run the tests

From the repository root, run:

```sh
python3 -m pytest -q tests
```

Install pytest first (`python3 -m pip install pytest`). On Windows, use `py -m pytest -q tests`. For one file: `python3 -m pytest -q tests/test_x.py`. Page JavaScript tests need Node on `PATH`; some tests need Git. The test suite uses fake agents and must not launch real ones.

A test run never uses your own hub. Every test file starts with `import own_home`, which gives the run a throwaway home folder before any hub code is imported; the hub's own code refuses to be imported by a test file without it. In a new test file, make it the first import, or run `python3 tests/own_home.py`, which adds the line wherever it is missing. `tests/test_own_home.py` checks this.

## Refresh the guide screenshots

Install Chrome or Chromium, Node 20+ and Pillow (`python3 -m pip install Pillow`). Then run from the repository root:

```sh
python3 tools/doc_shots/run.py
```

This creates a fresh fictional hub under `/tmp`, on port 8791, with stand-ins for `claude`, `codex` and `tailscale`. It never uses the live hub or a real agent account. Headless Chrome uses port 9341. Override occupied ports with `--port` and `--chrome-port`. The command rebuilds every `docs/images/*.png` shot and checks that each page has the Paper theme and contains none of the known personal-data markers. The images are palettized and optimized with Pillow. Review a contact sheet or the images themselves after UI changes, then run `python3 -m pytest -q tests/test_readme.py -k test_relative_links_and_images_resolve_to_tracked_files` to check links.

## Releasing

[Developing Ensemble](contributing.md#cut-a-release) has the steps: set `VERSION` in `app_version.py`, merge it into main, then push a matching `v<version>` tag; `.github/workflows/release.yml` builds Windows, macOS and Linux, tests them and publishes the release with checksums and fixed-name copies of the downloads. [Build the app](contributing.md#build-the-app) covers a local build. Consult the release workflow before changing an installer or a platform script.

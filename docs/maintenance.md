# Restart, update and backup

## What it is

The hub can restart its own process safely, update an installed build and back up project folders. A restart temporarily pauses sessions and brings them back; a code update changes the version running on the hub computer.

![Backup settings for the fictional project hub](images/settings-backup.png)

## How to maintain the hub

1. When an update is available, open the avatar menu and choose **What's new · Update available**. Choose **Install now** in the dialog. It explains whether working agents will be waited for before the hub updates and restarts.
2. For a plain restart of a Linux systemd installation, run `systemctl --user restart ensemble`. On macOS use `./ensemble restart`; on Windows use `.\ensemble.ps1 restart`.
3. Open **Settings** → **Backup of your projects** to set up a backup:
   - **Git remote (optional)**: an empty repository you own, such as a private GitHub repository (`git@github.com:you/ensemble-projects.git`). The hub signs in with this machine's SSH key or Git credential manager; it stores only the URL. Without a remote the hub still commits each backup to the projects folder's own Git history, but nothing leaves the machine.
   - **Every N minutes**: how often it runs (60 by default, at least 5).
   - Tick **enabled**: backup is off until you do. Use **Back up now** for an immediate run and read its status line.

   **What the backup holds:**
   - the files in the projects folder: each project's `Documents/`, and its task folders with their handovers, review logs and attachments (see [where the agents' work is kept](files.md#where-the-agents-work-is-kept));
   - the chat of each task that belongs to a project, written as `chat.json` into the task's folder, or into `_linked/` in the project's folder when the task works elsewhere.

   **What it does not hold:**
   - the hub's own state in `~/.ensemble`: settings, the list of projects, the original chat records, your points, the database, and the attachments of tasks without a task folder;
   - the agents' full transcripts, which Claude Code and Codex keep in their own folders (`~/.claude`, `~/.codex`): `chat.json` has the messages of the chat, not the terminal;
   - anything outside the projects folder, such as a project folder or code you keep elsewhere;
   - inside it, code checkouts (`repo/` folders and any other folder that is its own Git repository, with or without a remote), symbolic links and junctions, files over 20 MB (one that is in the backup already stays in it when it grows; one that was left out stays out when it shrinks, until its line is taken out of `.git/info/exclude` in the projects folder; one that grew past 20 MB in the backup and is then renamed or moved counts as new and leaves it, while the history keeps the old version), and tool folders such as `node_modules/`, `.venv/` and agents' `.claude/` / `.codex/` state.

   Back those up separately, for example code by pushing it.

## When a backup fails

- The status line in **Settings** → **Backup of your projects** shows the last run and what it said. `GET /api/backup/status` also gives the last run that went well, in words (`lastGoodText`: "last good backup: 2026-11-30 14:05") and as a time (`lastGood`). Both survive a restart of the hub.
- When it has failed at least 3 runs in a row and for at least 3 hours, the hub says so once in the chat of the project that works on Ensemble itself, if this hub has one with a PO; otherwise as a card in your Inbox, in the first project chat that has a PO: since when your projects have not been backed up, that the files themselves are not affected, and git's own message as the technical detail. It says it again once a day while it lasts, and once when the backup works again. A hub without any PO has only the status line.
- **A leftover Git lock** ("Unable to create '.../.git/index.lock': File exists") is what a Git that was killed leaves behind, for example by a power cut. The backup removes it by itself when the lock is over 90 minutes old, the repository is the backup's own and no Git process is using it; the status line then says which lock it cleared. If it cannot be sure, it leaves the lock and says why. On Windows and macOS the hub cannot always tell which repository a Git process works in, so one that was already running when the lock was made may count as using it.
- **"nothing committed: GitHub refuses a file over 100 MB"**: a file that is in the backup already has grown past what GitHub takes. A commit with it could never be pushed, nor any after it, so the backup makes none and names the file. Make it smaller or move it out of the projects folder; the next run goes on. The limit holds for any remote, not only GitHub. Without a remote the backup commits such a file as any other; a remote on GitHub added later will not take it.
- **A projects folder moved from another computer or disk** needs nothing from you: before each run the backup and the file histories check whether the disk tells capitals apart and correct Git's own setting (`core.ignorecase`). On a disk that does not, two files whose names differ only in capitals have room for one; the backup keeps both, and new changes go to the one that is there.
- One Git step may take up to an hour, so the first backup of a large folder is not cut off (the push: 30 minutes).

Keep the project repository's own Git remote and your backup destination under your control. A backup is a separate copy of project files, not a substitute for reviewing agent changes.

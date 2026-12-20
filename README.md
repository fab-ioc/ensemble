# Ensemble

Ensemble is a local dashboard for projects worked on by coding agents. A project has a product owner (PO) chat and a board of tasks; Claude Code and Codex can own tasks, review changes, report back and carry work across long sessions. The hub runs on your machine and serves a browser page you can open from another device on your tailnet.

![Paper-theme view of a fictional Recipe Box project](docs/images/overview.png)

## Install

Download the app for your computer; each link is always the newest release.

- **Windows 10 or 11:** [Ensemble-windows-x64-setup.exe](https://github.com/fab-ioc/ensemble/releases/latest/download/Ensemble-windows-x64-setup.exe). Run it; it installs for you only, without administrator rights.
- **macOS 11 or newer** (Apple silicon and Intel): paste this in Terminal, or use the disk image, [Ensemble-macos-universal.dmg](https://github.com/fab-ioc/ensemble/releases/latest/download/Ensemble-macos-universal.dmg).

  ```sh
  curl -fsSL https://github.com/fab-ioc/ensemble/releases/latest/download/install-mac.sh | sh
  ```

- **Linux** (x86_64, with systemd): paste this in a terminal, or unpack [Ensemble-linux-x64.tar.gz](https://github.com/fab-ioc/ensemble/releases/latest/download/Ensemble-linux-x64.tar.gz) and run `Ensemble/Ensemble`.

  ```sh
  curl -fsSL https://github.com/fab-ioc/ensemble/releases/latest/download/install-linux.sh | sh
  ```

The Terminal installs check the download against the release's checksums, install without administrator rights, start Ensemble and open the dashboard at `http://127.0.0.1:8765`. Run the same line again to update in place. On Linux it installs into your home folder, starts Ensemble as a user service at sign-in, and adds an `ensemble` command (`ensemble help` lists what it does). Once installed, Ensemble offers **Update now** in the dashboard when a new release is out.

**The first open of a download.** Ensemble has no paid Apple or Microsoft signature, so the system asks once:

- **Windows:** "Windows protected your PC": click **More info**, then **Run anyway**.
- **Mac disk image:** open Ensemble once and close the message ("Apple could not verify…"); then System Settings › **Privacy & Security** › **Open Anyway**, enter your password, and confirm with **Open** (macOS 15 and later: **Open Anyway**). (The Terminal install does not need this.)

**First run.** On a new hub the setup wizard opens and checks the coding agents: at least one of [Claude Code](https://docs.anthropic.com/en/docs/claude-code/setup) and [Codex](https://developers.openai.com/codex/cli) must be installed and signed in on the same computer. To sign in, run `claude` in a terminal and follow its login, or run `codex login`; then click **Check again** in the wizard (later: Settings › Coding agents). See [Getting started](docs/getting-started.md) for your first project.

## Why Ensemble

- **You act as the CEO.** Give a project a PO agent and it plans the work, writes task specs, starts tasks, reads the owners' reports and merges finished branches. You set direction in the [PO chat](docs/po-chat.md); decisions come to you as [Inbox cards](docs/inbox.md) with choices or Yes/No.
- **Artifacts are the knowledge.** A PO's plans, specs, drawings, handovers and review logs are files: the project's `Documents/` folder holds what it feeds its engineers, and that knowledge outlives any one agent session. [Open them rendered and comment on a passage](docs/files.md); they stay on your machine and are [backed up](docs/maintenance.md) to a Git repository of your own, such as a private GitHub repo.
- **Long sessions do not get expensive.** A session that grows long writes a handover and a fresh one continues from it; reviewers start only when there is a commit to check. [How Ensemble saves tokens](docs/usage.md#how-ensemble-saves-tokens).
- **Checks cost nothing when nothing changed.** Progress checks compare task facts without a model call and wake the PO only on news; a [cheap reader](docs/usage.md#how-ensemble-saves-tokens), on by default, takes the reading of files off POs and task owners.
- **Work is paced across your plans.** [Weekly pacing](docs/usage.md#how-ensemble-saves-tokens) can shift a new task to the agent with more allowance to spare, and holds lower-priority work when both are running out.
- **Review code without leaving the hub.** A task's [Changes panel](docs/sessions.md#review-a-tasks-code-in-the-hub) shows its diff; click a line to comment and send the notes to the owner, from a desktop or a phone.
- **Claude Code and Codex today.** Both sit behind one agent interface; [adding another agent](docs/developer.md#adding-an-agent) starts there, and the guide lists what else still names these two.

## What you can do

- [Plan and track tasks on the board](docs/board.md), with priorities, drafts and workflow columns.
- [Follow a task from draft through review](docs/task-life.md), with owner reports and handovers.
- [Talk to a project's PO](docs/po-chat.md) in threads and track your points.
- [Answer decisions in the Inbox](docs/inbox.md) with choice and Yes/No cards.
- [Read and comment on project files](docs/files.md) and [open live task sessions](docs/sessions.md).
- [Set up a new hub with the first-run wizard](docs/setup-wizard.md), and revisit its choices in Settings.
- [Use it remotely](docs/remote-security.md), [watch plan usage](docs/usage.md), and [choose a theme](docs/settings.md).

[User guide](docs/README.md) · [MIT license](LICENSE)

**Developing Ensemble:** run it from source, test it and cut a release in [docs/contributing.md](docs/contributing.md); the code is explained in the [developer guide](docs/developer.md).

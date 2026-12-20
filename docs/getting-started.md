# Getting started

## What it is

The hub is one program on your computer. It keeps its settings in `~/.ensemble`, creates projects under `~/EnsembleProjects`, and serves the dashboard at `http://127.0.0.1:8765`. The agents are the Claude Code and Codex programs already installed and signed in on that computer.

![A fictional project selected in the Paper-theme dashboard](images/overview.png)

## How to install and open it

1. Download and install the app for your system from the [README's Install section](../README.md#install): the Windows installer, the one-line Terminal install on macOS or Linux, or the macOS disk image. You need no Git or Python.
2. The install opens `http://127.0.0.1:8765` in your browser; open it yourself on the hub computer at any time. On Linux, `ensemble status` checks the service and `ensemble open` opens the dashboard.
3. Install at least one agent CLI, [Claude Code](https://docs.anthropic.com/en/docs/claude-code/setup) or [Codex](https://developers.openai.com/codex/cli), and sign in: run `claude` in a terminal and follow its login, or run `codex login`.
4. When a new release is out, the dashboard offers **Update now**.

To run Ensemble from a clone of this repository instead, see [Developing Ensemble](contributing.md).

## First run and your first project

1. On a new install with no projects, the [setup wizard](setup-wizard.md) opens when you load the dashboard. Check the agents, choose your preferences, and optionally name your first project. Existing installs do not open it automatically; use **Settings → Run setup again** whenever you want to revisit it.
2. On the final screen, choose **Create project** if you entered a name, or **Open board** to create one later. You can also use **Create** in the top bar to make a code or documents project.
3. Open the project and its PO conversation. Tell the PO what you want; it can create draft tasks with a spec, owner and reviewer.
4. Open **Board** to inspect the drafts, then start a task when its scope is ready. [The task life](task-life.md) explains the rest.

# Ensemble user guide

These pages follow the dashboard as you use it. Every picture shows a fictional demo hub in the Paper theme; no live project or personal account is shown.

## Start here

- [Getting started](getting-started.md)
- [First-run setup wizard](setup-wizard.md)

## Daily work

- [Board](board.md) and [task life](task-life.md)
- [PO chat and threads](po-chat.md) and [Inbox and Ask cards](inbox.md)
- [Sessions and terminals](sessions.md) and [files](files.md)

## Keep it running

- [Usage and pacing](usage.md), [notifications and app](notifications.md), and [settings and themes](settings.md)
- [Remote use and security](remote-security.md), [restart, update and backup](maintenance.md), and [troubleshooting](troubleshooting.md)

## Contributors

- [Developing Ensemble](contributing.md): run it from a clone, test it, cut a release
- [Contributor guide](developer.md)
- [What changed since N](changes.md): `/api/changes` and `/api/events`
- [The front door](front-door.md): Starlette on uvicorn instead of today's server, off by default
- [The requests the hub answers](requests.md): every kind, and which server answers it
- [The database beside the files](database.md): what it holds, what is read from it, its checks and the way back
- [The indexer helper](indexer.md): the program that reads transcripts and chats for the session list and the search
- [Video captures](captures.md) (experimental): how recordings are stored, their transcripts and pictures, the addresses
- [The scheduler helper](scheduler.md): the program that looks over the chats for the hub's timed jobs
- [Several copies of the hub on one state](copies.md): shared locks, tables and signals, off by default; and [the state in memory](state-in-memory.md), name by name
- [The hub's own readings](metrics.md): `/api/metrics` and `/api/debug/stacks`

![Paper-theme Recipe Box project in a demo hub](images/overview.png)

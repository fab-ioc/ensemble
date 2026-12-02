# Slack Router setup

Per-person files are in `~/.ensemble/services/slack-router/`.

- `watchlist.json` lists channels and threads to read. Start with channels the person wants routed. Threads are followed until their `expiresAt` time (the default is 14 days).
- `routing.md` is a Markdown table. Rows are tested from top to bottom; the first matching `Match` substring wins. `Initiative` must be the exact project name or id on this hub.
- `state.json` tracks the Slack cursor and dedupe history. The hub keeps check logs in `~/.ensemble/services/slack-router/_hub/checks.jsonl`.

The Service checks every minute Monday to Friday from 08:00 to 19:00, and every 15 minutes at other times. To export the routing map, copy `routing.md`; it is the portable Markdown format.

Example `watchlist.json`:

```json
{
  "channels": [{"id": "C012345", "name": "#project-chat"}],
  "threads": [],
  "on_call": []
}
```

Example `routing.md`:

```markdown
| Match | Initiative |
| --- | --- |
| [build ticket](https://example.invalid/tickets/42) | Example Project |
| release channel | Example Project |
```

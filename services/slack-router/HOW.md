# Slack Router setup

Per-person files are in `~/.ensemble/services/slack-router/`.

- `watchlist.json` lists channels and threads to read. Start with channels the person wants routed. Threads are followed until their `expiresAt` time (the default is 14 days).
- Add a channel's `workspace` (for example `acme.slack.com`) or `team` id for a message-level Open in Slack link. `personIds` may list the person's Slack user id; their channel posts become watched threads, and activity from them refreshes a thread's 14-day expiry.
- `routing.md` is a Markdown table. Rows are tested from top to bottom; the first matching `Match` substring wins. `Initiative` must be the exact project name or id on this hub.
- `state.json` tracks the Slack cursor and dedupe history. The hub keeps check logs in `~/.ensemble/services/slack-router/_hub/checks.jsonl`.

The Service checks every minute Monday to Friday from 08:00 to 19:00, and every 15 minutes at other times. Per-check token and cost usage is in the hub check log; daily totals are in `_hub/usage.json`. The check log compares each Slack read with the `$0.0015` target. To export the routing map, copy `routing.md`; it is the portable Markdown format.

Example `watchlist.json`:

```json
{
  "channels": [{"id": "C012345", "name": "#project-chat", "workspace": "acme.slack.com"}],
  "threads": [],
  "on_call": [],
  "personIds": ["U_FAKE"]
}
```

Example `routing.md`:

```markdown
| Match | Initiative |
| --- | --- |
| [build ticket](https://example.invalid/tickets/42) | Example Project |
| release channel | Example Project |
```

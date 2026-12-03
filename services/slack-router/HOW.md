# Slack Router setup

Per-person files are in `~/.ensemble/services/slack-router/`.

- `watchlist.json` lists channels and threads to read. Start with channels the person wants routed. Threads are followed until their `expiresAt` time (the default is 14 days).
- Add a channel's `workspace` (for example `acme.slack.com`) or `team` id for a message-level Open in Slack link.
- The person never types a Slack id. The Service looks up the signed-in Slack user once (a read-only profile lookup) and keeps the id in `state.json`. A `personIds` entry in the watch list overrides it.
- Threads the person is in are found by a read-only search for their own messages since the last check: threads they started and threads they only replied in. Each is added to `threads` (marked `found`) and followed for 14 days from their last message in it, then removed. Threads you list yourself, and imported ones, stay as written.
- At most 10 threads are read in one check; the others wait their turn.
- Known limit: when the Slack connector has no message search, only threads the person starts on a watched channel are found (the check log says so, and it is tried again a day later). When it has no profile lookup, add `personIds`.
- `routing.md` is a Markdown table. Rows are tested from top to bottom; the first matching `Match` substring wins. `Initiative` must be the exact project name or id on this hub.
- `state.json` tracks the Slack cursor and dedupe history. The hub keeps check logs in `~/.ensemble/services/slack-router/_hub/checks.jsonl`.

The Service checks every minute Monday to Friday from 08:00 to 19:00, and every 15 minutes at other times. Per-check token and cost usage is in the hub check log; daily totals are in `_hub/usage.json`. The check log compares each Slack read with the `$0.0015` target. To export the routing map, copy `routing.md`; it is the portable Markdown format.

## Moving from an old router

Use **Import and compare** in Slack Router's Service actions on the hub where
the old router lives. The import reads its files in place and never changes or
copies them. Review the dry run first: it lists the tables and rows found,
unreadable rows, and clashes with rows already in Slack Router. Apply only when
the plan is right. Existing Slack Router rows are preserved; resolve any
clashes in the import screen. Undo restores Slack Router's backup from before
the most recent import.

Keep both routers running for a few days. Slack Router logs the old and new
initiative for comparable messages and posts a short daily difference line in
its Service chat. Re-import just before switching off the old router so recent
changes are included. Check the migration sequence in the
[migration steps page](../../Documents/ED-438-slack-router/migration-steps.html)
for the order, old launchd commands, and recovery steps. Slack Router never
stops the old job for you.

Example `watchlist.json`:

```json
{
  "channels": [{"id": "C012345", "name": "#project-chat", "workspace": "acme.slack.com"}],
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

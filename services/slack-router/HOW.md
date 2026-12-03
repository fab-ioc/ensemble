# Slack Router setup

Per-person files are in `~/.ensemble/services/slack-router/`.

- `watchlist.json` lists channels and threads to read. Start with channels the person wants routed. Threads are followed until their `expiresAt` time (the default is 14 days).
- Add a channel's `workspace` (for example `acme.slack.com`) or `team` id for a message-level Open in Slack link.
- The person never types a Slack id. The Service looks up the signed-in Slack user once (a read-only profile lookup) and keeps the id in `state.json`. A `personIds` entry in the watch list overrides it.
- Threads the person is in are found by a read-only search for their own messages since the last check: threads they started and threads they only replied in. Each is added to `threads` (marked `found`) and followed for 14 days from their last message in it, then removed. Threads you list yourself, and imported ones, stay as written.
- At most 10 threads are read in one check; the others wait their turn.
- Known limit: when the Slack connector has no message search, only threads the person starts on a watched channel are found (the check log says so, and it is tried again a day later). When it has no profile lookup, add `personIds`.
- DMs and group DMs the person receives are read by a search (`is:dm`, not their own messages). `"dms": "all"` is the default; `"dms": "none"` reads none; a list of conversation ids, people's ids or names reads only those.
- Mentions of the person, and of each `on_call` group, are found anywhere in Slack by searching the bare id (`U…` or `S…`), which finds both `<@S…>` and `<!subteam^S…>`. An `on_call` entry is `{"mention": "@incident-team", "id": "S0ABC1234", "initiative": "…"}`; the id may also be inside `mention`. A found message is routed like any other, and its thread is followed for 14 days. `"mentions": false` turns the person's own mention search off.
- Each routed message is a `question` when the person is in it (a DM or group DM, a mention of them, a thread they wrote in, or an on-call group mention while they are in that group), else `info`. Whether the person is in a group comes from Slackbot's "added to / removed from" message when the search sees it; otherwise from the entry's `member` (default true).
- A thread keeps the project its first routed message went to: later replies go there as a follow-up, unless a Thread row or a row naming the reply's own words matches it. An `Author`-only row does not move a thread's reply (it says who, not what), except an `ignore` one: an ignored author stays ignored in any thread. A reply with nothing new ("ok", "thanks", an emoji) follows the thread but makes no card. The project is stored on the followed thread (`project`), and in `state.json` for a thread that is not followed. Routed channel threads the person is not in are not followed (each followed thread is a read per check); their replies keep the project when a mention or DM search finds them.
- Small talk is dropped without asking and logged in `routes.jsonl` as `ignored` with `why`: greetings, thanks, congratulations, a bare acknowledgement ("ok"), emoji only, and a pasted table or PnL with no question. The test is rules only (no model, no extra Slack read).
- Several messages of one thread for one project in a check go to its PO as one hand-off.
- `routing.md` is a Markdown table. Rows are tested from top to bottom; the first matching row wins. `Initiative` must be the exact project name or id on this hub, or `ignore` (any case) to drop what the row matches without asking. A row matches when every cell it fills matches: `Match` (and `Topic`, `Ticket`, `Pull request`, `Thread`, `Channel`) as a substring of the message or where it was said, and `Author` as the author's name or Slack id (comma separated for several). An `Author` cell alone is a row too. An optional `Kind` column (`question` or `info`) forces the message kind.
- `state.json` tracks the Slack cursor and dedupe history. The hub keeps check logs in `~/.ensemble/services/slack-router/_hub/checks.jsonl`.

The Service checks every minute Monday to Friday from 08:00 to 19:00, and every 15 minutes at other times. To change the hours, write `schedule.json` in this folder; it overrides the shipped schedule, and Settings shows the hours in force. For example, 07:00 to 20:00:

```json
{"everyS": 60, "outsideEveryS": 900, "hours": {"days": [1, 2, 3, 4, 5], "from": "07:00", "to": "20:00"}}
```

When Slack refuses a read as `ratelimited`, that read waits 3 minutes, then 6, 12 and at most 15, then catches up from where it stopped. It is not a failure of the source and makes no notice; Settings shows "Slack asked to slow down · next read HH:MM".

Search arguments: the connector's search tool is asked with one `query` holding Slack's modifiers (`from:`, `is:dm`, `after:`). If it refuses those arguments as invalid, the next check asks in the other form seen on a real workspace (`keywords`, `filters`, `after`); `state.json` keeps the form that works. Per-check token and cost usage is in the hub check log; daily totals are in `_hub/usage.json`. The check log compares each Slack read with the `$0.0015` target. To export the routing map, copy `routing.md`; it is the portable Markdown format.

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
  "on_call": [{"mention": "@incident-team", "id": "S0ABC1234", "initiative": "Example Project"}],
  "dms": "all"
}
```

Example `routing.md`:

```markdown
| Match | Author | Kind | Initiative |
| --- | --- | --- | --- |
| [build ticket](https://example.invalid/tickets/42) | | | Example Project |
| release channel | | info | Example Project |
| | Morgan Example | | Example Project |
| lunch | | | ignore |
```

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
- After a check that routed, Slack Router's own chat has one Hub line naming each hand-off (to which project, who, where) with the chip of the row it is in that PO's chat: click it to open that message. A hand-off already posted by an earlier check links that row ("already in its chat"); a row the chat already links is not named again.
- `routing.md` is a Markdown table. Rows are tested from top to bottom; the first matching row wins. `Initiative` must be the exact project name or id on this hub, or `ignore` (any case) to drop what the row matches without asking. A row matches when every cell it fills matches: `Match` (and `Topic`, `Ticket`, `Pull request`, `Thread`, `Channel`) as a substring of the message or where it was said, and `Author` as the author's name or Slack id (comma separated for several). An `Author` cell alone is a row too. An optional `Kind` column (`question` or `info`) forces the message kind.
- An optional `Only` column asks for less. A row with `Initiative` and `Only` and no other cell filled is that project's filter, not a route: every message routed to the project must pass it. On a row that matches something, `Only` applies to what that row routes; a `Thread` row with `Only` is how one thread asks for less. The cell holds alternatives separated by `;` (a message passes when one passes); each alternative is any of `from: Name, U0ABC` (only these authors), `kind: proposal, decision, question` (told by words, no model), and `rule: …` or the words alone (a short written rule, for example `only the three topics: billing, export, login`). All terms of one alternative must pass. A filtered-out message is dropped silently and logged in `routes.jsonl` with `filtered: true` and `why: "Only: …"`; its thread still keeps the project.
- Written rules cost one cheap model run per check at most (purpose `filter`), for all the messages that need one (up to 40 checks); a check with no rule to apply makes no run. If the run fails or leaves a message unanswered, the message goes through (it is logged): a filter never drops blind.
- A message that is little more than a pull request or ticket link or number has its title looked up before matching, and a row matching the title wins. GitHub pull requests and issues are read with the person's own `gh`; Jira issues through their Claude Jira (Atlassian) connector. A bare number (`#123`) needs `titles.repos`. Each title is kept a day, a failed lookup is tried again after an hour and the message routes on its text. A missing tool (no `gh`, `gh` not signed in, no Jira connector) is skipped for a day. Watch-list settings: `"titles": {"on": true, "github": true, "jira": true, "repos": ["acme/app"], "jiraPrefix": "…"}`; `"on": false` turns lookups off.
- A message with only an image or file and no text is never dropped as small talk. Its file is read through the Slack connector's `slack_read_file` and a cheap model says in a line what it shows; routing uses that line. When the file cannot be read, the message routes by its thread or conversation (Thread and Channel rows, then the thread's project), else it goes to the ask queue as "image, no text". Jira titles and images share one cheap lookup run per check, made only when there is something not yet known to look up.
- When the Router is down for 10 minutes of awake time in its hours, the person gets a card in their Inbox too (not only the PO), repeated at most every 30 minutes; "works again" is said once, after it has worked for 10 awake minutes in its hours, and no new down card comes within 30 minutes of the last card, so a Router that flaps is not told about more often. Nothing is sent outside the hours or for time the machine was asleep. Write `notify.json` with `{"person": false}` in this folder to turn the person's cards off.
- A project's *Collaboration channel* (set in its settings, #439) is a routing row of its own, never written in `routing.md` or `watchlist.json`: that channel is read like a watched one, each thread a hub began in it (its first message starts with a hub line) is followed for 14 days from its last message (these threads are written to `watchlist.json`, marked `found: "settings"`, and share the 10 thread reads a check with the person's own), and every message there goes to that project's hub, whoever wrote it (the person's own posts too: the hub knows its own and shows them once). The hub keeps what it could not show yet (Experimental off, the PO chat refused the row) and shows it at its next try, each message once; none is lost to the 50 hand-offs a check. Only an `ignore` row of `routing.md` stops one; no words, `Only` column or small-talk rule apply. The hub then shows only other hubs' posts and the replies to them, handles join and hello posts and copies the canvases they name (#434); a plain message is dropped there. Comments typed on the channel's canvases in Slack are not read, by design (P508, #441): between hubs a comment on a shared file is a reply in the thread of the post that carried it, and its answer names the line it answers. Removing or changing the setting removes or changes the row, and the threads followed for it. The first check after a channel is set (or after the hub's own channel read is gone) starts where the hub's read had got to and follows the threads it watched, so nothing is lost or shown twice. `routing_list` in `check.py` gives every row with where it comes from (`routing.md` or `settings`). The hub's only Slack read of its own left is the answer to its join request (a hub with no project yet, #459).
- `state.json` tracks the Slack cursor and dedupe history. The hub keeps check logs in `~/.ensemble/services/slack-router/_hub/checks.jsonl`.

The Service checks every minute Monday to Friday from 08:00 to 19:00, and every 15 minutes at other times. To change the hours, write `schedule.json` in this folder; it overrides the shipped schedule, and Settings shows the hours in force. For example, 07:00 to 20:00:

```json
{"everyS": 60, "outsideEveryS": 900, "hours": {"days": [1, 2, 3, 4, 5], "from": "07:00", "to": "20:00"}}
```

When Slack refuses a read as `ratelimited`, that read waits 3 minutes, then 6, 12 and at most 15, then catches up from where it stopped. It is not a failure of the source and makes no notice; Settings shows "Slack asked to slow down · next read HH:MM".

Search arguments: the connector's search tool is asked with one `query` holding Slack's modifiers (`from:`, `is:dm`, `after:`). If it refuses those arguments as invalid, the next check asks in the other form seen on a real workspace (`keywords`, `filters`, `after`); `state.json` keeps the form that works. Per-check token and cost usage is in the hub check log; daily totals are in `_hub/usage.json`. The check log compares each Slack read with the `$0.0015` target. To export the routing map, copy `routing.md`; it is the portable Markdown format.

## Moving an old router

When the person asks for an import, a project PO can use the PO-only `ensemble_slack_router_import` tool in an Ensemble PO chat. It is available only while Experimental is on; task owners cannot call it. The old setup is read in place and is never changed.

1. Use `operation: "sources"` to list candidate initiatives and saved backups.
2. Run `operation: "dry_run"` with the old initiative id or its folder. The tool returns the rows and counts, including routed-thread projects, unreadable rows, and clashes; it writes nothing. Share those counts and issues with the person.
3. Apply only after the person approves the dry-run result. Pass its `previewToken` with `operation: "apply"`. The token expires after 15 minutes and is rejected if the source or plan changed; run a new dry run in either case.
4. Use `operation: "undo"` with the backup name to restore Slack Router's state, or `operation: "export"` to return `routing.md` as portable Markdown.

## Route ids and rerouting a message

Every message the Router reads gets a route id (`sr-` and 8 letters or digits, the same every time for the same message). The hand-off a PO sees names it (in its label, and as `[sr-…]` in a grouped hand-off), and `routes.jsonl` has one routing line per message with that `routeId`, the readable text, the Slack link and the thread. The hub adds lines with an `event` field: `posted` (the project, its PO chat and the id of the message posted there, and its link), `told` (when the PO was typed the line) and `rerouted`. Both the check and the hub hold `routes.jsonl.lock` while they write the file. When it holds more than 5500 messages it is cut to the newest 5000, each with all its event lines.

A PO who got a message by mistake (or the person, through a PO) uses the PO-only `ensemble_slack_router_reroute` tool while Experimental and the Router are on: `operation: "show"` with the `routeId` says where it went; `operation: "reroute"` with `routeId` and `to` (the project's name or id) hands it to that project's PO marked "Rerouted to you from X by Y", tells the old PO to drop it, and writes a `rerouted` line. A message dropped as small talk or by an ignore row can be rerouted too. `moveThread: true` also makes the message's followed thread remember the new project, so its later replies go there. The hand-off is posted first; only then is the `rerouted` line written, the thread moved and the old PO told, so a hand-off that could not be posted (the Router was switched off in that moment) changes nothing and can be tried again. `show` only reads, so it works while the Router is off or checking. A reroute is not a routing row: to route such messages for good, add a row to `routing.md`.

After an import, the daily comparison line compares Slack Router's routes with the old router's: with its log while both run, with its saved log or map once it is off. Switching the old router off is the person's step, taken when the daily lines agree; nothing here stops it. Imported thread projects are kept for 14 days from the import, or from their own time when that is within the last 14 days. The hub's page route for these actions (`POST /api/services/action`) still exists: it answers only the person's own browser with Experimental on, and no page calls it, so the tool is the way in for a PO. The cutover and undo sequence is in `Documents/ED-438-slack-router/migration-steps.html` of the Ensemble Dashboard project. An apply or undo is refused while a Slack Router check is running, and no check starts during one: try again a moment later.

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
| Match | Author | Kind | Only | Initiative |
| --- | --- | --- | --- | --- |
| [build ticket](https://example.invalid/tickets/42) | | | | Example Project |
| release channel | | info | | Example Project |
| | Morgan Example | | | Example Project |
| | | | kind: decision; from: Morgan Example | Example Project |
| lunch | | | | ignore |
```

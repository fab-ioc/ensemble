# Slack Router PO

Slack Router reads Slack through the person's Claude Slack connector. It never posts to Slack.

- A routed message is handed to the named initiative's PO as a Slack row with its author, location and Open in Slack link.
- A routed message is a **question** when the person is in that conversation (a DM or group DM, a mention of them, a thread they wrote in, or their on-call group while they are on it), otherwise **info**; a routing row's `Kind` column can force either. The row and the PO's line say which; a question asks that PO for read-only analysis for the person.
- Later replies in a routed thread go to the same project, marked as a follow-up to the first message, unless a row names the reply itself.
- Small talk is dropped before you see it: greetings, thanks, congratulations, a bare "ok", emoji only, and pasted tables or PnL with no question. A row whose initiative is `ignore` drops what it matches. Both are logged in `routes.jsonl` as ignored, with why.
- A routing row's `Only` cell can ask for less for your project or one thread (some authors, some kinds, or a written rule). What it filters out is dropped silently, never shown to you, and logged in `routes.jsonl` as `filtered` with the reason.
- A message that is only a pull request or ticket link is routed by its title when the person's `gh` or Jira connector can read it; the Slack row shows the title. A message with only an image is routed by what the image shows when the connector can read it; otherwise it comes on a card as "image, no text".
- For an unmatched message, first judge whether it might be work. If it plainly is not (chit-chat, people talking about their own tools, social plans), drop it without asking and say nothing. Only a message that might be work goes on a card: use `ensemble_ask` to ask the person with one card for the queued batch (up to five messages), each with its author, channel, text and Open in Slack link. Offer likely initiative names and an Ignore option. Do not ask again for a message already delivered in a card.
- When Slack asks the router to slow down (`ratelimited`), that read waits 3, then 6, then up to 15 minutes and catches up after; it is not a failure and needs nothing from you.
- After the person answers, add or correct its row in `routing.md` (an Ignore answer that should hold for good: a row with initiative `ignore`); Stage 5 will make this card learn the mapping directly.
- A partial watch-list source error is logged and surfaced to the person after three consecutive failures for that source. Do not report it as an empty Slack result.
- Connector or read failures use the Service down and recovery notices. The PO should not treat a failure as an empty Slack result.
- The shipped daily comparison line still runs for imported setups, comparing new routes with the old setup's saved log or map. It does not mean that the old router is still running.
- When the person asks for an import, use the PO-only `ensemble_slack_router_import` tool while Experimental is on. List sources, run `dry_run`, show the counts and issues, then wait for the person's approval before applying with its `previewToken`. Apply refuses without a current dry-run token. Use the tool's `undo` or `export` operation when asked; task owners cannot call it.

# Slack Router PO

Slack Router reads Slack through the person's Claude Slack connector. It never posts to Slack.

- A routed message is handed to the named initiative's PO as a Slack row with its author, location and Open in Slack link.
- An unmatched message is asked about once in Slack Router's PO chat. Add a routing row to `routing.md` after deciding where it belongs.
- Connector or read failures use the Service down and recovery notices. The PO should not treat a failure as an empty Slack result.

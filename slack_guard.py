#!/usr/bin/env python3
"""The PreToolUse guard of a Slack write run (#434, GitHub issue 75, step 2).

:func:`slack_reader.write` runs ``claude -p`` with this script as its only
hook. Claude runs it before each tool call with the call on stdin
(``tool_name``, ``tool_input``); exit 2 refuses the call. The call the person
approved is in the JSON file named by ``ENSEMBLE_SLACK_EXPECT``::

    {"tool": "mcp__…__slack_send_message",
     "values": {"text": "…", "channel": "C…", "thread": "…"},
     "marker": "/path/that/exists/once/a/call/was/let/through"}

A call is let through only when:

* it is that tool, and no call was let through in this run before (the
  marker file is made with O_EXCL as the last step);
* every expected value is one of its string values, exactly (trailing
  whitespace aside): the text, the channel id, the thread time for a reply,
  the canvas id, the section id, the title;
* each of its other values is empty, ``false``, ``null`` or one short
  lowercase word (an option such as "replace"): never another id, time,
  text, number or nested value, and never ``true`` (a broadcast).

A top-level post therefore cannot carry a thread time, and a reply cannot go
to another thread. Anything unexpected, including an error in this script,
refuses the call.

Standard library only: it runs under the hub's own Python, not in the repo.
"""
from __future__ import annotations

import json
import os
import re
import sys

WORD = re.compile(r"[a-z][a-z_]{0,19}")


def _same(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n").rstrip() == b.replace("\r\n", "\n").rstrip()


def check(call: dict, expect: dict) -> str:
    """"" when the call may go, else why not."""
    name = call.get("tool_name")
    if name != expect.get("tool"):
        return f"only {expect.get('tool')} may be called in this run, not {name}"
    args = call.get("tool_input")
    if not isinstance(args, dict):
        return "the call has no arguments"
    must = {k: v for k, v in (expect.get("values") or {}).items() if isinstance(v, str) and v}
    matched = set()
    for key, val in args.items():
        if val is None or val is False or val == "":
            continue
        if val is True:
            return f"{key} may not be true"
        if not isinstance(val, str):
            return f"{key} is not one of the approved values"
        hit = [k for k, v in must.items() if _same(val, v)]
        if hit:
            matched.update(hit)
            continue
        if WORD.fullmatch(val):
            continue
        return f"{key} is not one of the approved values"
    missing = sorted(set(must) - matched)
    if missing:
        return "the call does not carry the approved " + ", ".join(missing)
    return ""


def main() -> int:
    try:
        with open(os.environ["ENSEMBLE_SLACK_EXPECT"], encoding="utf-8") as f:
            expect = json.load(f)
        call = json.loads(sys.stdin.read())
        why = check(call, expect)
        if why:
            print(f"Refused by the hub: {why}. Nothing was sent.", file=sys.stderr)
            return 2
        try:
            fd = os.open(expect["marker"], os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            print("Refused by the hub: one Slack call per run. Nothing more was sent.", file=sys.stderr)
            return 2
        os.write(fd, json.dumps(call.get("tool_input")).encode("utf-8"))
        os.close(fd)
        return 0
    except Exception as e:      # anything unexpected refuses the call
        print(f"Refused by the hub's guard: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

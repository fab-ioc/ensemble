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
* every expected value is in a field whose whole name is one its role
  operates through (``ROLES``; camelCase and snake_case alike), exactly
  (trailing whitespace aside): the text in ``text``, ``message``,
  ``content``, ``markdown``, ``document_content`` and the like; the channel id
  in ``channel`` or ``channel_id``; the thread time in ``thread_ts``; the
  canvas id in ``canvas_id``; the section id in ``section_id``; the title in
  ``title``. A name that only contains a role's word (``message_preview``,
  ``channel_context``) is not one. No field holds anything else;
* Hub Settings' *Experimental* switch is still on (``expect["switch"]``:
  the settings file and its key), read again right before the call is let
  through: switched off while the run started, the call is refused;
* each of its other values is empty, ``false`` or ``null``, or one of the
  options the run allows (``expect["options"]``: "replace" for a canvas
  update, nothing else) in an option field (``action``, ``operation``,
  ``mode``…): never another id, time, text, number, nested value or option,
  and never ``true`` (a broadcast).

A top-level post therefore cannot carry a thread time, a reply cannot go to
another thread, and a canvas update cannot be anything but a replace.
Anything unexpected, including an error in this script, refuses the call.

Standard library only: it runs under the hub's own Python, not in the repo.
"""
from __future__ import annotations

import json
import os
import re
import sys

# The field names each approved value may sit in, as whole names (after
# camelCase is made snake_case). Slack does not publish the write tools'
# parameter names, so these are the names such a parameter plausibly has; a
# name not here refuses the call ("Not sent"), which is safe, and is added once
# it is seen live.
_TEXT = r"(?:(?:message|markdown|document|canvas|section|post|new|body)_)?(?:text|message|content|markdown|body|md)(?:_(?:text|markdown|md))?"
ROLES = {
    "text": re.compile(_TEXT),
    "channel": re.compile(r"(?:channel|conversation)(?:_id)?"),
    "thread": re.compile(r"thread(?:_(?:ts|id|time))?|parent(?:_message)?_ts"),
    "canvas": re.compile(r"(?:canvas|document|file)(?:_id)?"),
    "section": re.compile(r"section(?:_id)?"),
    "title": re.compile(r"(?:canvas_|document_)?(?:title|name)"),
}
# The fields an allowed option (expect["options"]) may sit in.
OPTION_FIELD = re.compile(r"action|operation|op|mode|type|edit_type|change_type|operation_type")


def _field(key) -> str:
    """A parameter name as snake_case: ``channelId`` and ``channel-id`` are ``channel_id``."""
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", str(key)).replace("-", "_").lower()


def _same(a: str, b: str) -> bool:
    return a.replace("\r\n", "\n").rstrip() == b.replace("\r\n", "\n").rstrip()


def switched_on(expect: dict) -> bool:
    """Experimental is still on: the settings file's key is ``true`` (#434
    review 3). No switch named, an unreadable file or any other value: off."""
    sw = expect.get("switch")
    if not isinstance(sw, dict) or not sw.get("file") or not sw.get("key"):
        return False
    try:
        with open(sw["file"], encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(saved, dict) and saved.get(sw["key"]) is True


def check(call: dict, expect: dict) -> str:
    """"" when the call may go, else why not."""
    name = call.get("tool_name")
    if name != expect.get("tool"):
        return f"only {expect.get('tool')} may be called in this run, not {name}"
    args = call.get("tool_input")
    if not isinstance(args, dict):
        return "the call has no arguments"
    must = {k: v for k, v in (expect.get("values") or {}).items() if isinstance(v, str) and v}
    options = {o for o in expect.get("options") or [] if isinstance(o, str)}
    matched = set()
    for key, val in args.items():
        if val is None or val is False or val == "":
            continue
        if val is True:
            return f"{key} may not be true"
        if not isinstance(val, str):
            return f"{key} is not one of the approved values"
        field = _field(key)
        hit = [r for r, v in must.items() if _same(val, v) and ROLES[r].fullmatch(field)]
        if hit:
            matched.update(hit)
            continue
        if val in options and OPTION_FIELD.fullmatch(field):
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
        if not why and not switched_on(expect):
            why = "Experimental was switched off"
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

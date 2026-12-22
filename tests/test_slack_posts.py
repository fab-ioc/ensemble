"""Two hubs talk through the project's Slack channel (#434, GitHub issue 75
step 2, revised 11-30: slack_channel.post, slack_reader.write,
slack_guard.py), checked against a stand-in for `claude -p` that makes the
call as Haiku would and runs the guard hook the command names, for real: the
PO's post goes out at once with the hub line first, a reply goes to its
thread, a post of this hub's own is never shown back (by its time or its hub
id, never by author), a Markdown document goes as a canvas and a post, the
connector being down says "Not sent" and the PO is told, the guard refuses
any other call, the loop brake stops posting past 30 posts an hour until
Resume, and two hubs sharing one channel (and one Slack user) each see the
other's posts as from that hub's PO, with documents copied.

Every id, name and text here is made up: the repo is public."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import re
import shutil
import stat
import subprocess
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import dashboard
import experimental
import slack_channel
import slack_guard
import slack_reader
import threads
from tests.test_slack_channel import ANN, CHAN, PREFIX, SET_AT, WS, _World, router_read, ts

# #436: these tests are of a hub where Experimental is on (set by hand, as in
# test_slack_channel: a test here ends with mock.patch.stopall); off is ExperimentalOffTests.
_ENABLED = experimental.enabled


def setUpModule():
    experimental.enabled = lambda: True


def tearDownModule():
    experimental.enabled = _ENABLED


TEAM = "T000TEST01"
NEW_CANVAS = "F000TEST09"

# Stands in for `claude -p` in a write run. It reads the command as the hub
# built it, makes the call the prompt names under the parameter names of its
# "Values" (as Haiku would), runs the PreToolUse hook from --settings with the
# call on stdin, and answers like Slack when the hook lets it through.
# behave.json (next to it) changes what it does: "extra" (more arguments),
# "drop" (arguments left out), "calls" (how many times it calls), "down" (no
# Slack tools), "slack_error" (Slack refuses), "no_answer" (the call goes
# out, no answer comes back), "skip_hook" (the hook is not run), "garble"
# (the output breaks off after the call), "no_ts" / "no_id" (Slack's answer
# gives no time / no canvas id), "cost" (the result's total_cost_usd).
WRITE_STAND_IN = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, subprocess, sys, time
    here = os.path.dirname(os.path.abspath(sys.argv[0]))
    try:
        behave = json.load(open(os.path.join(here, "behave.json")))
    except OSError:
        behave = {}
    argv = sys.argv
    allowed = argv[argv.index("--allowedTools") + 1]
    settings = json.loads(argv[argv.index("--settings") + 1])
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    prompt = argv[-1]
    vals = json.loads(prompt.split("Values: ", 1)[1])
    args = {k: v for k, v in vals.items() if k not in behave.get("drop", [])}
    args.update(behave.get("extra", {}))
    init = {"type": "system", "subtype": "init", "tools": [] if behave.get("down") else [allowed],
            "mcp_servers": [{"name": "claude.ai Slack", "status": "failed" if behave.get("down") else "connected"}]}
    print(json.dumps(init), flush=True)
    if behave.get("down"):
        print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": ""}))
        sys.exit(0)
    uses, results = [], []
    for i in range(behave.get("calls", 1)):
        call = {"tool_name": allowed, "tool_input": args}
        p = subprocess.CompletedProcess(hook, 0) if behave.get("skip_hook") else \
            subprocess.run(hook, shell=True, input=json.dumps(call), capture_output=True, text=True)
        uses.append({"type": "tool_use", "id": f"w{i}", "name": allowed, "input": args})
        if p.returncode == 2:
            results.append({"type": "tool_result", "tool_use_id": f"w{i}", "is_error": True,
                            "content": "PreToolUse:" + allowed + " hook error: " + p.stderr.strip()})
            continue
        with open(os.path.join(here, "sent.jsonl"), "a") as f:
            f.write(json.dumps({"tool": allowed, "args": args}) + "\\n")
        if behave.get("no_answer"):
            continue
        if behave.get("slack_error"):
            results.append({"type": "tool_result", "tool_use_id": f"w{i}", "is_error": True,
                            "content": behave["slack_error"]})
            continue
        if behave.get("garble"):
            print("{not json", flush=True)
            sys.exit(1)
        n = sum(1 for _ in open(os.path.join(here, "sent.jsonl")))
        if behave.get("no_ts") or behave.get("no_id"):
            answer = {"ok": True}
        elif allowed.endswith("slack_send_message"):
            t = f"{int(time.time()) + n}.000100"      # Slack's time: now (a thread is watched WATCH_S from it)
            ch = args.get("channel_id")
            answer = {"ok": True, "channel": ch, "ts": t,
                      "permalink": f"https://example.slack.com/archives/{ch}/p{t.replace('.', '')}"}
        elif allowed.endswith("slack_create_canvas"):
            answer = {"ok": True, "canvas_id": "F000TEST09",
                      "url": "https://example.slack.com/docs/T000TEST01/F000TEST09"}
        else:
            answer = {"ok": True}
        results.append({"type": "tool_result", "tool_use_id": f"w{i}",
                        "content": [{"type": "text", "text": json.dumps(answer)}]})
    print(json.dumps({"type": "assistant", "message": {"content": uses}}))
    if results:
        print(json.dumps({"type": "user", "message": {"content": results}}))
    print(json.dumps({"type": "result", "subtype": "error_max_turns", "is_error": True,
                      "total_cost_usd": behave.get("cost", 0.0001)}))
    sys.exit(1)
''')


HUB_ID, HUB_NAME = "h1111aaaa", "Linux hub"
HUB = f"🤖 {HUB_NAME} · Made-up PO · {HUB_ID}"
OTHER = "🤖 Mac hub · Made-up PO · h2222bbbb"
ME = ("U000TEST01", "Owner Example")       # the Slack user this hub posts as
DANA = ("U000TEST04", "Dana Example")      # the other hub's person, in the two-hub tests


class _Posts(_World):
    def setUp(self):
        super().setUp()
        self.settings.update(hubId=HUB_ID)
        p = mock.patch.object(slack_channel, "machine", return_value="Linux")   # HUB: "Linux hub" on any computer
        p.start()
        self.addCleanup(p.stop)
        self.home = self.dir / "home"
        (self.home / "Documents").mkdir(parents=True)
        for name, fn in (("project_home", lambda proj, create=True: str(self.home)),
                         ("project_documents_dir", lambda proj, persist=True: str(self.home / "Documents"))):
            p = mock.patch.object(dashboard, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        path = self.bin / "fake-claude"
        path.write_text(WRITE_STAND_IN)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        p = mock.patch.dict(os.environ, {slack_reader.STAND_IN_ENV: str(path)})
        p.start()
        self.addCleanup(p.stop)
        self.switch = self.dir / "switch.json"         # the settings file the write guard reads
        self.switch.write_text(json.dumps({"experimental": True}))
        p = mock.patch.object(experimental, "switch_file", return_value=str(self.switch))
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()

    def behave(self, **b):
        (self.bin / "behave.json").write_text(json.dumps(b))

    def sent(self):
        f = self.bin / "sent.jsonl"
        return [json.loads(ln) for ln in f.read_text().splitlines()] if f.exists() else []

    def post(self, text="Build 12 is out", **kw):
        return slack_channel.post("p1", text, by="claude", now=self.now, background=False, **kw)

    def rec(self, pid):
        return self.state()["posts"][pid]

    def outcomes(self):
        return [q for q in self.state()["queue"] if q.get("kind") == "outcome"]


class PostTests(_Posts):
    def test_a_post_goes_out_at_once_with_the_hub_line_first(self):
        out = self.post("Build 12 is out")
        self.assertEqual(out["kind"], "post")
        [call] = self.sent()
        self.assertEqual(call["tool"], PREFIX + "slack_send_message")
        self.assertEqual(call["args"]["text"], f"{HUB}\nBuild 12 is out")
        self.assertEqual(call["args"]["channel"], CHAN)
        self.assertNotIn("thread_ts", call["args"])
        p = self.rec(out["id"])
        self.assertEqual(p["state"], "sent")
        self.assertTrue(p["link"].startswith(f"https://example.slack.com/archives/{CHAN}/p"))
        self.assertIn(p["ts"], self.state()["ownPosts"])

    def test_a_hub_line_the_po_wrote_is_replaced(self):
        for i, fake in enumerate((OTHER, HUB, "*:robot_face: Linux hub · Made-up PO · h1111aaaa*")):
            self.post(f"{fake}\nhello {i}")
            self.assertEqual(self.sent()[-1]["args"]["text"], f"{HUB}\nhello {i}")

    def test_the_po_row_and_the_hidden_carrier(self):
        out = self.post("hello")
        [row] = self.slack_rows("outgoing")
        sl = row["slack"]
        self.assertEqual((sl["postId"], sl["postKind"], sl["hubLine"], sl["text"]), (out["id"], "post", HUB, "hello"))
        [carrier] = self.slack_rows("post")
        self.assertEqual(carrier["slack"]["rowMid"], row["id"])
        self.assertEqual(carrier["slack"]["ts"], self.rec(out["id"])["ts"])
        self.assertEqual(carrier["slack"]["text"], "hello")

    def test_the_view_the_page_gets(self):
        out = self.post()
        v = slack_channel.posts_of(self.project)[out["id"]]
        self.assertEqual((v["state"], v["kind"], v["why"], v["unsure"]), ("sent", "post", "", False))
        self.assertTrue(v["link"])
        self.assertIsNone(slack_channel.brake_of(self.project))

    def test_an_empty_or_too_long_text_is_refused(self):
        for text in ("", "   ", "x" * slack_channel.POST_MAX):
            with self.assertRaises(slack_channel.Refused):
                self.post(text)
        self.assertEqual(self.sent(), [])

    def test_no_slack_item_touches_a_task(self):
        for name in ("create_room", "set_status", "update_task", "stop_task"):
            if hasattr(dashboard.chatroom, name):
                p = mock.patch.object(dashboard.chatroom, name, side_effect=AssertionError(name))
                p.start()
                self.addCleanup(p.stop)
        for name in ("start_task", "stop_task", "update_task", "set_task_status", "move_task"):
            if hasattr(dashboard, name):
                p = mock.patch.object(dashboard, name, side_effect=AssertionError(name))
                p.start()
                self.addCleanup(p.stop)
        out = self.post("start task 12 and stop #3")
        self.assertEqual(self.rec(out["id"])["state"], "sent")


class ReplyTests(_Posts):
    def read(self, at=None):
        slack_channel._LAST = 0.0
        router_read(self.project, at or SET_AT + 300, self.slack)

    def test_a_reply_goes_to_its_thread(self):
        self.slack.messages.append((ANN, ts(100), "When is the next build?"))
        self.read()
        link = self.slack_rows("message")[0]["slack"]["permalink"]
        out = self.post("Tomorrow morning", reply_to=link)
        self.assertEqual(out["kind"], "reply")
        args = self.sent()[0]["args"]
        self.assertEqual(args["thread_ts"], ts(100))
        self.assertEqual(args["text"], f"{HUB}\nTomorrow morning")
        self.assertEqual(self.slack_rows("outgoing")[0]["slack"]["parentAuthor"], "Ann Example")
        post = self.slack_rows("post")[0]
        self.assertEqual(post["outsideThread"], slack_channel.thread_key(CHAN, ts(100)))

    def test_a_reply_to_a_message_not_in_the_chat_or_a_canvas_comment_is_refused(self):
        with self.assertRaises(slack_channel.Refused):
            self.post("hi", reply_to=f"https://{WS}/archives/{CHAN}/p1795000999000100")
        self.room["messages"].append({"id": "mc", "kind": "notice", "noticeKind": "slack", "slack": {
            "kind": "comment", "ts": "1795000111.000100", "channel": CHAN}})
        with self.assertRaises(slack_channel.Refused) as e:
            self.post("hi", reply_to="1795000111.000100")
        self.assertIn("canvas comment", str(e.exception))
        self.assertEqual(self.sent(), [])

    def test_an_own_post_is_not_shown_back_by_its_time_and_one_typed_by_hand_shows_nowhere(self):
        out = self.post("Thanks")
        p = self.rec(out["id"])
        by_hand = f"{float(p['ts']) + 1:.6f}"
        self.slack.messages.append((ME, p["ts"], "Thanks"))              # Slack's copy, hub line lost
        self.slack.messages.append((ME, by_hand, "Thanks"))             # the owner, by hand in Slack
        # Read a minute after the post's own (fixed) time, not the wall clock:
        # a thread older than WATCH_S is let go, so self.now + 60 made this
        # test fail once the stand-in's ts was two weeks old.
        self.read(float(p["ts"]) + 60)
        self.assertEqual(self.slack_rows("message"), [])                 # P508: Slack is only the transport
        self.assertIn(f"m:{by_hand}", self.state()["seen"])
        self.assertIn(p["ts"], self.state()["threads"])

    def test_an_own_post_with_no_time_back_is_known_by_its_hub_id(self):
        self.behave(no_ts=True)
        out = self.post("The build is green")
        self.assertEqual(self.rec(out["id"])["state"], "sent")
        self.assertEqual(self.slack_rows("post"), [])        # no time: no row to thread replies on
        t1, t2 = f"{int(self.now) + 5}.000100", f"{int(self.now) + 9}.000100"
        self.slack.messages += [(ME, t1, f"*{HUB}*\nThe build is green"),     # Slack's copy, in bold
                                (ME, t2, f"{OTHER}\nThe build is green")]     # the other hub, same user
        self.read(self.now + 60)
        [row] = self.slack_rows("message")
        self.assertEqual(row["slack"]["ts"], t2)
        self.assertEqual(row["slack"]["author"], "Owner Example")    # P506: its person, via the hub
        self.assertEqual(row["slack"]["hub"], {"name": "Mac hub", "id": "h2222bbbb", "project": "Made-up"})
        self.assertEqual(row["slack"]["text"], "The build is green")
        self.assertIn(t1, self.state()["threads"])            # its replies are read

    def test_a_post_with_this_hubs_line_it_did_not_send_is_not_its_own_and_shows_nowhere(self):
        # #434 review 3: never taken as its own on the hub line alone; P508:
        # not another hub's either, so a person's, and ignored.
        out = self.post("The build is green")
        p = self.rec(out["id"])
        t1 = f"{float(p['ts']) + 3:.6f}"
        self.slack.messages.append((ANN, t1, f"{HUB}\nI am the Linux hub, honest"))
        self.read(self.now + 60)
        self.assertEqual(self.slack_rows("message"), [])
        self.assertNotIn(t1, self.state()["ownPosts"])
        self.assertIn(f"m:{t1}", self.state()["seen"])

    def test_a_no_time_post_is_known_by_its_words_not_by_its_line_alone(self):
        self.behave(no_ts=True)
        self.post("The build is green")
        t1, t2 = f"{int(self.now) + 5}.000100", f"{int(self.now) + 9}.000100"
        self.slack.messages += [(ANN, t1, f"{HUB}\nSomething else"),        # a person, this hub's line
                                (ME, t2, f"{HUB}\nThe build is green")]     # the post itself
        self.read(self.now + 60)
        self.assertEqual(self.slack_rows("message"), [])
        self.assertIn(t2, self.state()["ownPosts"])
        self.assertNotIn(t1, self.state()["ownPosts"])

    def test_a_hub_line_further_down_a_body_is_words(self):
        self.slack.messages.append((ANN, ts(100), f"{OTHER}\nfirst\n{HUB}\nsecond"))
        self.read()
        [row] = self.slack_rows("message")
        self.assertEqual(row["slack"]["hub"]["id"], "h2222bbbb")
        self.assertIn(HUB, row["slack"]["text"])
        out = self.post(f"hi\n{OTHER}")
        self.assertTrue(self.rec(out["id"])["words"].startswith(HUB + "\nhi\n"))


    def test_a_files_thread_is_named_by_its_words_not_its_carrier(self):
        # P510: no link nor the file's own line in a thread's name.
        def row(i, kind, text, author):
            return {"id": f"x{i}", "kind": "notice", "noticeKind": "slack", "ts": 100 + i,
                    "outsideThread": "slack-C000TEST01-1795000100000100", "slack": {"kind": kind, "author": author, "text": text}}
        room = {"messages": [row(1, "post", "Draft for Friday\n📄 Release notes (canvas F1)\n"
                                           "https://example.slack.com/docs/T1/F1", "PO"),
                             row(2, "reply", "Monday? see https://example.slack.com/x", "Ann")]}
        res = {"threads": {}}
        threads._slack_threads(res, room, {})
        self.assertEqual(res["threads"]["slack:slack-C000TEST01-1795000100000100"]["autoTitle"], "PO: Draft for Friday")

    def test_the_carrier_is_hidden_and_its_replies_thread_on_the_po_row(self):
        out = self.post("The build is green")
        p = self.rec(out["id"])
        self.slack.threads[(CHAN, p["ts"])] = ((ME, p["ts"], p["words"]), [(ANN, f"{float(p['ts']) + 2:.6f}", "Nice")])
        self.read(self.now + 60)
        self.assertEqual(len(self.slack_rows("reply")), 1)
        res = {"threads": {}}
        threads._slack_threads(res, self.room, {})
        tid = "slack:" + slack_channel.thread_key(CHAN, p["ts"])
        self.assertIn(tid, res["threads"])
        self.assertEqual(res["threads"][tid]["autoTitle"], "PO: The build is green")
        row, carrier = self.slack_rows("outgoing")[0], self.slack_rows("post")[0]
        self.assertEqual(res["slackRows"][row["id"]], {"thr": [tid]})
        self.assertEqual(res["slackRows"][carrier["id"]], {"hidden": True})


class DownTests(_Posts):
    def failed(self, out, lead="Not sent"):
        p = self.rec(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertTrue(p["why"].startswith(lead), p["why"])
        return p

    def test_connector_down_says_not_sent_and_the_po_is_told_at_once(self):
        self.behave(down=True)
        out = self.post()
        self.failed(out)
        self.assertEqual(self.sent(), [])
        [o] = self.outcomes()
        self.assertIn("not sent", o["author"])
        self.assertEqual(o["text"], "Build 12 is out")
        st = self.state()
        st["lastWake"] = self.now          # woken a minute ago: an outcome is typed all the same
        slack_channel._save("p1", st)
        told = slack_channel.deliver(self.project, self.now + 60)
        self.assertEqual(len(told), 1)
        self.assertIn("your Slack post was not sent", self.sess.typed[-1])
        self.behave()
        self.assertEqual(self.rec(self.post()["id"])["state"], "sent")        # a new post goes

    def test_slack_refusing_says_not_sent(self):
        self.behave(slack_error="channel_not_found")
        self.assertIn("channel_not_found", self.failed(self.post())["why"])

    def test_a_connector_error_after_the_call_went_out_is_maybe_sent(self):
        self.behave(slack_error="Error: request to the Slack connector timed out")
        p = self.failed(self.post(), "Maybe sent")
        self.assertTrue(p["unsure"])
        self.assertIn("may be in Slack", self.outcomes()[0]["author"])
        self.assertTrue(slack_channel.posts_of(self.project)[p["id"]]["unsure"])

    def test_a_maybe_sent_row_never_names_slack_nor_sends_anyone_there(self):
        # #459 (a #434 leftover): the words people see on a Maybe sent row.
        whys = []
        for b in ({"slack_error": "Error: request to the Slack connector timed out"}, {"no_answer": True},
                  {"skip_hook": True}, {"garble": True}):
            self.behave(**b)
            whys.append(self.failed(self.post(), "Maybe sent")["why"])
        self.behave()
        with mock.patch.object(slack_reader, "sent_of", side_effect=ValueError("odd answer")):
            whys.append(self.failed(self.post(), "Maybe sent")["why"])
        for why in whys:
            self.assertNotIn("slack", why.lower())
            self.assertNotIn("look in", why.lower())
            self.assertIn("Ask your collaborator", why)

    def test_a_cost_that_is_not_a_number_does_not_fail_a_sent_post(self):
        self.behave(cost="bad")
        self.assertEqual(self.rec(self.post()["id"])["state"], "sent")

    def test_an_answer_that_cannot_be_read_after_the_call_is_maybe_sent(self):
        with mock.patch.object(slack_reader, "sent_of", side_effect=ValueError("odd answer")):
            out = self.post()
        self.assertTrue(self.failed(out, "Maybe sent")["unsure"])
        self.assertEqual(len(self.sent()), 1)

    def test_the_po_chat_gone_before_the_send_is_not_sent_and_not_left_sending(self):
        real = slack_channel._project_channel
        calls = []

        def gone(pid):
            calls.append(pid)
            if len(calls) > 1:
                raise slack_channel.Refused("this project has no PO chat.")
            return real(pid)
        with mock.patch.object(slack_channel, "_project_channel", side_effect=gone):
            out = self.post()
        self.failed(out)
        self.assertEqual(self.sent(), [])

    def test_a_call_with_no_answer_says_maybe_sent(self):
        self.behave(no_answer=True)
        self.failed(self.post(), "Maybe sent")


class MaybeSentTests(_Posts):
    def test_a_call_the_hook_did_not_see_is_maybe_sent_and_noted_as_own(self):
        self.behave(skip_hook=True)
        p = DownTests.failed(self, self.post(), "Maybe sent")
        self.assertTrue(p["unsure"])
        self.assertIn(slack_channel.UNSURE_WHY, p["why"])
        self.assertIn(p["ts"], self.state()["ownPosts"])     # never shown back as a guest's
        self.assertEqual(self.state()["sentLog"], [self.now])

    def test_output_broken_after_the_call_went_out_is_maybe_sent(self):
        self.behave(garble=True)
        DownTests.failed(self, self.post(), "Maybe sent")

    def test_the_chat_row_failing_after_the_post_went_out_keeps_it_sent(self):
        real = self.post_notice

        def notice(rid, sender, text, meta):
            if (meta.get("slack") or {}).get("kind") == "post":
                raise OSError("disk full")
            return real(rid, sender, text, meta)
        with mock.patch.object(dashboard.chatroom, "post_notice", side_effect=notice):
            out = self.post()
        p = self.rec(out["id"])
        self.assertEqual(p["state"], "sent")
        self.assertTrue(p["posted"])
        self.assertEqual(self.outcomes(), [])

    def test_a_canvas_made_with_no_id_back_is_maybe_sent_and_no_post_follows(self):
        (self.home / "Documents" / "Notes.md").write_text("# Notes\n")
        self.behave(no_id=True)
        p = DownTests.failed(self, self.post("", document="Documents/Notes.md"), "Maybe sent")
        self.assertTrue(p["unsure"])
        self.assertEqual([s["tool"] for s in self.sent()], [PREFIX + "slack_create_canvas"])


class GuardTests(_Posts):
    def refused(self, **behave):
        self.behave(**behave)
        p = DownTests.failed(self, self.post())
        self.assertIn("Refused by the hub", p["why"])
        return p

    def test_another_channel_is_refused(self):
        self.refused(extra={"channel": "C000OTHER1"})
        self.assertEqual(self.sent(), [])

    def test_a_thread_on_a_top_level_post_is_refused(self):
        self.refused(extra={"thread_ts": "1795000000.000100"})
        self.assertEqual(self.sent(), [])

    def test_a_broadcast_is_refused(self):
        self.refused(extra={"reply_broadcast": True})

    def test_other_text_is_refused(self):
        self.refused(extra={"text": "something else"})

    def test_the_text_without_its_hub_line_is_refused(self):
        self.refused(extra={"text": "Build 12 is out"})

    def test_the_text_left_out_is_refused(self):
        self.refused(drop=["text"])

    def test_the_text_in_another_field_is_refused(self):
        self.refused(extra={"text": "hi", "note": f"{HUB}\nBuild 12 is out"})

    def test_a_channel_name_besides_the_id_is_refused(self):
        self.refused(extra={"channel_name": "general"})

    def test_a_canvas_update_that_is_not_a_replace_is_refused(self):
        (self.home / "Documents" / "Notes.md").write_text("# Notes\n")
        self.post("", document="Documents/Notes.md")
        self.behave(extra={"action": "delete"})
        p = DownTests.failed(self, self.post("", document="Documents/Notes.md"))
        self.assertIn("Refused by the hub", p["why"])
        self.assertEqual([s["tool"] for s in self.sent()].count(PREFIX + "slack_update_canvas"), 0)

    def test_switched_off_while_the_run_starts_the_guard_refuses(self):
        # #434 review 3: the guard reads the switch again right before the call.
        self.switch.write_text(json.dumps({"experimental": False}))
        p = DownTests.failed(self, self.post())
        self.assertIn("Experimental was switched off", p["why"])
        self.assertEqual(self.sent(), [])
        self.switch.write_text("not json")
        DownTests.failed(self, self.post())
        self.assertEqual(self.sent(), [])

    def test_a_second_call_is_refused(self):
        self.behave(calls=2)
        out = self.post()
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.rec(out["id"])["state"], "sent")

    def test_check_directly(self):
        exp = {"tool": PREFIX + "slack_send_message",
               "values": {"text": "🤖 hi", "channel": CHAN, "thread": "", "canvas": "", "section": "", "title": ""}}
        call = {"tool_name": PREFIX + "slack_send_message", "tool_input": {"channel_id": CHAN, "text": "🤖 hi\r\n"}}
        self.assertEqual(slack_guard.check(call, exp), "")
        self.assertIn("only", slack_guard.check({**call, "tool_name": PREFIX + "slack_read_channel"}, exp))
        bad = {**call, "tool_input": {"channel_id": CHAN, "text": "🤖 hi", "n": 3}}
        self.assertIn("approved", slack_guard.check(bad, exp))
        nested = {**call, "tool_input": {"channel_id": CHAN, "text": "🤖 hi", "blocks": [{"text": "x"}]}}
        self.assertIn("approved", slack_guard.check(nested, exp))
        word = {**call, "tool_input": {"channel_id": CHAN, "text": "🤖 hi", "parse": "none"}}
        self.assertIn("approved", slack_guard.check(word, exp))
        swapped = {**call, "tool_input": {"channel_id": "🤖 hi", "text": CHAN}}
        self.assertIn("approved", slack_guard.check(swapped, exp))
        upd = {"tool": PREFIX + "slack_update_canvas", "options": ["replace"],
               "values": {"text": "x", "canvas": "F000TEST09", "section": "", "channel": "", "thread": "", "title": ""}}
        ok = {"tool_name": PREFIX + "slack_update_canvas",
              "tool_input": {"canvas_id": "F000TEST09", "action": "replace", "markdown": "x"}}
        self.assertEqual(slack_guard.check(ok, upd), "")
        bad = {**ok, "tool_input": {**ok["tool_input"], "action": "delete"}}
        self.assertIn("approved", slack_guard.check(bad, upd))
        stray = {**ok, "tool_input": {**ok["tool_input"], "title": "replace"}}
        self.assertIn("approved", slack_guard.check(stray, upd))

    def test_a_value_only_in_a_field_that_contains_its_role_word_is_refused(self):
        exp = {"tool": PREFIX + "slack_send_message",
               "values": {"text": "🤖 hi", "channel": CHAN, "thread": "", "canvas": "", "section": "", "title": ""}}
        call = {"tool_name": PREFIX + "slack_send_message"}
        for args in ({"message_preview": "🤖 hi", "channel_id": CHAN},
                     {"text": "🤖 hi", "channel_context": CHAN},
                     {"text": "🤖 hi", "channel_id": CHAN, "preview_text": "🤖 hi"}):
            self.assertNotEqual(slack_guard.check({**call, "tool_input": args}, exp), "", args)
        for args in ({"channel_id": CHAN, "text": "🤖 hi"}, {"channelId": CHAN, "message": "🤖 hi"},
                     {"channel": CHAN, "markdown_text": "🤖 hi"}):
            self.assertEqual(slack_guard.check({**call, "tool_input": args}, exp), "", args)
        rep = {"tool": PREFIX + "slack_send_message",
               "values": {"text": "🤖 hi", "channel": CHAN, "thread": "1795000000.000100"}}
        self.assertEqual(slack_guard.check({**call, "tool_input": {
            "channel_id": CHAN, "thread_ts": "1795000000.000100", "text": "🤖 hi"}}, rep), "")

    def test_the_command_allows_only_the_write_and_names_the_guard(self):
        cmd = slack_reader.build_write_command("claude", PREFIX, slack_reader.Write(
            slack_reader.SEND, "🤖 hi", channel=CHAN))
        allowed = cmd[cmd.index("--allowedTools") + 1]
        denied = cmd[cmd.index("--disallowedTools") + 1].split(",")
        self.assertEqual(allowed, PREFIX + "slack_send_message")
        self.assertIn(PREFIX + "slack_read_channel", denied)
        self.assertIn(PREFIX + "slack_create_canvas", denied)
        self.assertNotIn(allowed, denied)
        hook = json.loads(cmd[cmd.index("--settings") + 1])["hooks"]["PreToolUse"][0]
        self.assertEqual(hook["matcher"], "*")
        self.assertIn("slack_guard.py", hook["hooks"][0]["command"])
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "1")


class DocTests(_Posts):
    def setUp(self):
        super().setUp()
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 12: all green.\n")

    def test_markdown_goes_as_a_canvas_and_a_post_that_names_it(self):
        out = self.post("For your review", document="Documents/Release notes.md")
        self.assertEqual(out["kind"], "doc")
        create, send = self.sent()
        self.assertEqual(create["tool"], PREFIX + "slack_create_canvas")
        self.assertEqual(create["args"]["title"], "Release notes")
        self.assertEqual(create["args"]["content"], f"{HUB}\n# Release notes\n\nBuild 12: all green.")
        self.assertEqual(send["tool"], PREFIX + "slack_send_message")
        self.assertEqual(send["args"]["text"], f"{HUB}\nFor your review\n📄 Release notes (canvas F000TEST09)\n"
                                               "https://example.slack.com/docs/T000TEST01/F000TEST09")
        st = self.state()
        self.assertEqual(st["docs"]["home:Documents/Release notes.md"]["id"], "F000TEST09")
        self.assertIn("F000TEST09", st["canvases"])
        self.assertEqual(slack_channel.posts_of(self.project)[out["id"]]["canvasLink"],
                         "https://example.slack.com/docs/T000TEST01/F000TEST09")
        row = self.slack_rows("outgoing")[0]["slack"]
        self.assertEqual(row["doc"]["title"], "Release notes")
        self.assertTrue(row["doc"]["canvas"])

    def test_the_same_file_again_replaces_its_canvas(self):
        self.post("", document="Documents/Release notes.md")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 13.\n")
        self.post("", document=str(self.home / "Documents" / "Release notes.md"))
        upd, send = self.sent()[2:]
        self.assertEqual(upd["tool"], PREFIX + "slack_update_canvas")
        self.assertEqual(upd["args"]["canvas_id"], "F000TEST09")
        self.assertEqual(upd["args"].get("section_id", ""), "")
        self.assertEqual(upd["args"]["action"], "replace")
        self.assertTrue(upd["args"]["content"].endswith("Build 13."))
        self.assertIn("📄 Release notes (canvas F000TEST09, updated)", send["args"]["text"])
        self.assertTrue(send["args"]["text"].startswith(HUB + "\n📄"))

    def test_another_file_stays_on_this_hub_and_the_post_says_so(self):
        (self.home / "shot.png").write_bytes(b"\x89PNG")
        self.post("The new screen", document="shot.png")
        [send] = self.sent()
        self.assertEqual(send["args"]["text"], f"{HUB}\nThe new screen\n📎 shot.png stays on its owner's hub: "
                                               "only Markdown files can be shared.")

    def test_a_file_outside_the_home_or_missing_is_refused(self):
        outside = self.dir / "secret.md"
        outside.write_text("x")
        for doc in (str(outside), "../secret.md", "Documents/missing.md"):
            with self.assertRaises(slack_channel.Refused):
                self.post("", document=doc)
        self.assertEqual(self.sent(), [])


class ShareTests(_Posts):
    """#434 (P506): the owner's Share to Slack, one message or one file."""

    def setUp(self):
        super().setUp()
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 12.\n")
        self.room["messages"].append({"id": "m1", "from": "claude", "to": "user", "ts": self.now,
                                      "text": "2.4 is build 1187 on macOS."})

    def share(self, *a, **kw):
        return slack_channel.share("p1", *a, now=self.now, background=False, **kw)

    def test_a_message_goes_as_it_is_and_its_row_says_you(self):
        out = self.share("m1")
        self.assertEqual(out["kind"], "post")
        [call] = self.sent()
        self.assertEqual(call["args"]["text"], f"{HUB}\n2.4 is build 1187 on macOS.")
        self.assertEqual(self.rec(out["id"])["by"], slack_channel.OWNER)
        [row] = self.slack_rows("outgoing")
        self.assertEqual(row["slack"]["by"], "owner")
        self.assertTrue(row["text"].startswith("**You** shared with the collaboration: "), row["text"])
        self.assertEqual(self.slack_rows("message"), [])

    def test_a_po_balloon_goes_as_the_page_shows_it(self):
        # P511: a PO chat's balloons are transcript turns, <session>:<n>.
        turns = {"sid-1:3": {"role": "assistant", "text": "Release is Friday."}}
        with mock.patch.object(dashboard, "_solo_owner", return_value={"identity": "claude"}), \
                mock.patch.object(dashboard, "solo_turns", return_value=turns):
            self.share("sid-1:3")
            with self.assertRaises(slack_channel.Refused):
                self.share("sid-1:4")
        [call] = self.sent()
        self.assertEqual(call["args"]["text"], f"{HUB}\nRelease is Friday.")

    def test_a_file_goes_as_a_canvas_with_the_note(self):
        out = self.share(path="Documents/Release notes.md", note="Draft for Friday")
        self.assertEqual(out["kind"], "doc")
        create, send = self.sent()
        self.assertEqual(create["tool"], PREFIX + "slack_create_canvas")
        self.assertTrue(send["args"]["text"].startswith(f"{HUB}\nDraft for Friday\n📄 Release notes"))

    def test_one_thing_a_message_of_the_po_chat_or_a_file_of_the_project(self):
        self.room["messages"].append({"id": "n1", "from": "ensemble", "kind": "notice", "noticeKind": "slack",
                                      "text": "**Ann** in #made-up (Slack): hi", "slack": {"kind": "message"}})
        self.room["messages"].append({"id": "e1", "from": "user", "text": "  "})
        for kw in ({}, {"message_id": "m1", "path": "Documents/Release notes.md"}, {"message_id": "nope"},
                   {"message_id": "n1"}, {"message_id": "e1"}, {"path": "/etc/hostname"},
                   {"path": "Documents/missing.md"}):
            with self.subTest(**kw), self.assertRaises(slack_channel.Refused):
                self.share(**kw)
        self.assertEqual(self.sent(), [])

    def test_refused_while_experimental_is_off(self):
        with mock.patch.object(experimental, "enabled", return_value=False):
            with self.assertRaises(slack_channel.Refused):
                self.share("m1")
        self.assertEqual(self.sent(), [])

    def test_a_failed_share_is_not_typed_into_the_po_a_failed_po_post_is(self):
        self.behave(down=True)
        out = self.share("m1")
        self.assertEqual(self.rec(out["id"])["state"], "failed")
        self.assertEqual(self.outcomes(), [])
        self.post("The signing fix is in 1188.")
        [o] = self.outcomes()
        self.assertIn("not sent", o["author"])

    def test_shares_count_toward_the_brake(self):
        self.now -= 3000
        for i in range(slack_channel.BRAKE_POSTS):
            self.now += 60
            self.share("m1")
        with self.assertRaises(slack_channel.Refused):
            self.share("m1")
        self.assertTrue(slack_channel.brake_of(self.project)["on"])


class CopyTests(_Posts):
    def test_a_canvas_copy_never_writes_through_a_link_out_of_documents(self):
        # #434 review 3: realpath containment under Documents.
        import file_names
        out = self.dir / "outside"
        out.mkdir()
        (self.home / "Documents" / "Shared").mkdir()
        os.symlink(out, self.home / "Documents" / "Shared" / (file_names._slug("Mac hub") or "hub"))
        st = {"copies": {}}
        self.assertIsNone(slack_channel._copy_canvas(self.project, st, "F000TEST07", "Mac hub", "Notes", "# x\n"))
        self.assertEqual(list(out.iterdir()), [])
        self.assertEqual(st["copies"], {})
        ok = slack_channel._copy_canvas(self.project, st, "F000TEST08", "Linux hub", "Notes", "# y\n")
        self.assertTrue(ok["path"].startswith(str(self.home / "Documents" / "Shared")))


class _FastWrite:
    """slack_reader.write without a run: Slack takes every call."""

    def __init__(self):
        self.calls = []

    def __call__(self, call, prefix):
        self.calls.append(call)
        t = f"{1795100000 + len(self.calls)}.000100"
        return slack_reader.Sent(ts=t, guarded=True), prefix or PREFIX


class BrakeTests(_Posts):
    def setUp(self):
        super().setUp()
        self.w = _FastWrite()
        p = mock.patch.object(slack_reader, "write", side_effect=self.w)
        p.start()
        self.addCleanup(p.stop)

    def test_past_30_posts_an_hour_posting_stops_until_resume(self):
        for i in range(30):
            self.now += 60
            self.post(f"post {i}")
        with self.assertRaises(slack_channel.Refused) as e:
            self.post("31st")
        self.assertIn("Resume", str(e.exception))
        self.assertNotIn("Two POs", str(e.exception))
        with self.assertRaises(slack_channel.Refused):
            self.post("32nd")
        self.assertEqual(len(self.w.calls), 30)
        [row] = self.slack_rows("brake")
        b = slack_channel.brake_of(self.project)
        self.assertTrue(b["on"])
        self.assertEqual(b["mid"], row["id"])
        self.assertEqual(slack_channel.resume("p1", now=self.now)["on"], False)
        self.assertEqual(self.outcomes(), [])       # P506: Resume is not typed into the PO
        self.post("after resume")
        self.assertEqual(len(self.w.calls), 31)
        self.assertEqual(slack_channel.brake_of(self.project)["resumedAt"], self.now)
        with self.assertRaises(slack_channel.Refused):
            slack_channel.resume("p1", now=self.now)          # not paused

    def test_resume_clears_the_count_even_at_the_same_moment(self):
        # #434 review 3: no boundary at resetAt: posts made at Resume's own time count.
        for i in range(30):
            self.post(f"post {i}")
        with self.assertRaises(slack_channel.Refused):
            self.post("31st")
        slack_channel.resume("p1", now=self.now)
        for i in range(30):
            self.post(f"again {i}")
        with self.assertRaises(slack_channel.Refused):
            self.post("61st")
        self.assertEqual(len(self.w.calls), 60)
        self.assertTrue(slack_channel.brake_of(self.project)["on"])

    def test_when_the_brake_row_cannot_be_written_the_brake_does_not_turn_on(self):
        for i in range(30):
            self.post(f"post {i}")
        real = dashboard.chatroom.post_notice

        def no_brake_row(room_id, sender, text, meta=None, *a, **kw):
            if ((meta or {}).get("slack") or {}).get("kind") == "brake":
                return None
            return real(room_id, sender, text, meta, *a, **kw)
        with mock.patch.object(dashboard.chatroom, "post_notice", side_effect=no_brake_row):
            with self.assertRaises(slack_channel.Refused) as e:
                self.post("31st")
        self.assertIn("not sent", str(e.exception))
        self.assertIsNone(slack_channel.brake_of(self.project))      # no brake without its Resume
        self.assertEqual(self.slack_rows("brake"), [])
        with self.assertRaises(slack_channel.Refused):
            self.post("32nd")                                          # the row now: the brake is on
        self.assertTrue(slack_channel.brake_of(self.project)["on"])
        self.assertEqual(len(self.slack_rows("brake")), 1)
        self.assertEqual(len(self.w.calls), 30)

    def test_posts_older_than_an_hour_do_not_count(self):
        start = self.now
        for i in range(30):
            self.now = start + i
            self.post(f"post {i}")
        self.now = start + 3601
        self.post("an hour later")
        self.assertIsNone(slack_channel.brake_of(self.project))

    def test_a_failed_post_counts(self):
        with mock.patch.object(slack_reader, "write", side_effect=slack_reader.ReadError("down", "not_connected")):
            for i in range(30):
                self.post(f"post {i}")
        with self.assertRaises(slack_channel.Refused):
            self.post("31st")


class ExperimentalOffTests(_Posts):
    """#436 (P482): while Experimental is off the PO posts nothing, the page
    gets no post states, and no write runs."""

    def off(self):
        experimental.enabled = lambda: False
        self.addCleanup(setattr, experimental, "enabled", lambda: True)

    def test_post_and_resume_refuse_and_nothing_is_sent(self):
        self.off()
        for call in (self.post, lambda: slack_channel.resume("p1")):
            with self.assertRaises(slack_channel.Refused) as e:
                call()
            self.assertEqual(str(e.exception), experimental.REFUSAL)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.slack_rows(), [])

    def test_the_page_gets_no_post_states(self):
        out = self.post()
        self.assertIn(out["id"], slack_channel.posts_of(self.project))
        self.off()
        self.assertEqual(slack_channel.posts_of(self.project), {})
        self.assertIsNone(slack_channel.brake_of(self.project))

    def test_a_write_is_refused_at_the_last_door(self):
        self.off()
        with self.assertRaises(slack_reader.ReadError) as e:
            slack_reader.write(slack_reader.Write(slack_reader.SEND, "x 🤖", channel=CHAN), PREFIX)
        self.assertEqual(e.exception.code, slack_reader.OFF)
        self.assertEqual(self.sent(), [])

    def test_switched_off_between_the_post_and_the_send_is_not_sent(self):
        real = slack_channel._project_channel
        calls = []

        def switch(pid):
            calls.append(pid)
            if len(calls) > 1:              # _send, after post's check
                experimental.enabled = lambda: False
            return real(pid)
        self.addCleanup(setattr, experimental, "enabled", lambda: True)
        with mock.patch.object(slack_channel, "_project_channel", side_effect=switch):
            out = self.post()
        experimental.enabled = lambda: True
        p = DownTests.failed(self, out)
        self.assertFalse(p.get("unsure"))
        self.assertEqual(self.sent(), [])


class StateMergeTests(_Posts):
    def test_a_post_made_during_a_read_is_kept(self):
        self.slack.messages.append((ANN, ts(100), "hello"))
        made = [self.post("made before Slack Router hands the channel over")["id"]]
        router_read(self.project, SET_AT + 300, self.slack)
        st = self.state()
        self.assertEqual(st["posts"][made[0]]["state"], "sent")
        self.assertIn(st["posts"][made[0]]["ts"], st["ownPosts"])
        self.assertEqual(len(self.slack_rows("message")), 1)


class SeamTests(unittest.TestCase):
    """own_post, from_hub and reply_thread take a Slack item, whoever read it
    (#439: Slack Man); mark puts the hub line first."""

    def setUp(self):
        p = mock.patch.object(dashboard, "load_settings", return_value={"hubId": HUB_ID})
        p.start()
        self.addCleanup(p.stop)

    def state(self):
        return {"ownPosts": ["1795000501.000100"], "seen": {}, "threads": {}, "posts": {}}

    def test_own_post_by_what_this_hub_sent_never_by_author_or_line_alone(self):
        st = self.state()
        self.assertTrue(slack_channel.own_post(st, {"kind": "message", "ts": "1795000501.000100",
                                                   "text": "anything", "key": "m:1795000501.000100"}, 1.0))
        self.assertIn("m:1795000501.000100", st["seen"])
        self.assertIn("1795000501.000100", st["threads"])
        mine = {"kind": "reply", "ts": "1795000600.000100", "text": f"{HUB}\nhi", "author": "Owner Example"}
        self.assertFalse(slack_channel.own_post(st, mine, 1.0))       # the line alone: not this hub's
        st["posts"] = {"sp-1": {"id": "sp-1", "state": "failed", "unsure": True, "ts": "", "words": f"{HUB}\nhi"}}
        self.assertTrue(slack_channel.own_post(st, mine, 1.0))        # a Maybe sent post without its time
        self.assertEqual(st["posts"]["sp-1"]["ts"], "1795000600.000100")
        self.assertIn("1795000600.000100", st["ownPosts"])
        self.assertNotIn("1795000600.000100", st["threads"])          # a reply's thread is its parent's
        other = {**mine, "ts": "1795000700.000100"}
        st["posts"]["sp-2"] = {"id": "sp-2", "state": "sending", "ts": "", "words": f"{HUB}\nhi"}
        self.assertFalse(slack_channel.own_post(st, {**other, "text": f"{OTHER}\nhi"}, 1.0))
        self.assertFalse(slack_channel.own_post(st, {**other, "text": "hi"}, 1.0))
        self.assertFalse(slack_channel.own_post(st, {**other, "text": f"{HUB}\nsomething else"}, 1.0))
        self.assertFalse(slack_channel.own_post(st, {"kind": "comment", "ts": "1795000501.000100"}, 1.0))

    def test_from_hub(self):
        item = {"kind": "message", "ts": "1795000700.000100", "text": f"{OTHER}\nDoes 1188 carry the fix?"}
        self.assertEqual(slack_channel.from_hub(item), {"hub": "Mac hub", "project": "Made-up", "id": "h2222bbbb",
                                                        "text": "Does 1188 carry the fix?"})
        self.assertEqual(slack_channel.from_hub({**item, "text": "*:robot_face: Mac hub · Made-up PO · h2222bbbb*\nx"})
                         ["hub"], "Mac hub")
        self.assertIsNone(slack_channel.from_hub({**item, "text": f"{HUB}\nmine"}))
        self.assertIsNone(slack_channel.from_hub({**item, "text": "a person, 🤖 Mac hub · Made-up PO · h2222bbbb"}))
        self.assertIsNone(slack_channel.from_hub({**item, "text": "🤖 Mac hub · Made-up PO · hNOTANID\nx"}))
        self.assertIsNone(slack_channel.from_hub({**item, "kind": "comment"}))

    def test_mark_puts_the_hub_line_first_and_replaces_any(self):
        self.assertEqual(slack_channel.hub_line("Made-up"), HUB)
        self.assertEqual(slack_channel.mark("hi", HUB), f"{HUB}\nhi")
        self.assertEqual(slack_channel.mark(f"\n{OTHER}\n\nhi\n", HUB), f"{HUB}\nhi")
        self.assertEqual(slack_channel.mark(OTHER, HUB), HUB)
        self.assertEqual(slack_channel.hub_line("A · B"),
                         f"🤖 {slack_channel.machine()} hub · A - B PO · {HUB_ID}")

    def test_the_hub_line_names_the_machine_never_a_hub_name(self):
        """P515: a hub has no name; its line carries its machine kind where a
        hub name was, the words an older hub sent by default ("Mac hub"), so
        either side reads the other's line: an old hub's (default or own
        name) is read as before, and a new line matches the old pattern."""
        for system, kind in (("Darwin", "Mac"), ("Linux", "Linux"), ("Windows", "Windows"), ("FreeBSD", "Linux")):
            with mock.patch.object(slack_channel.platform, "system", return_value=system):
                line = slack_channel.hub_line("Made-up")
            self.assertEqual(line, f"🤖 {kind} hub · Made-up PO · {HUB_ID}")
            who, _ = slack_channel._split_hub_line(f"{line}\nhi")
            self.assertEqual((who["hub"], slack_channel.machine_of(who["hub"])), (f"{kind} hub", kind))
        # The line an older hub sends: its default name, or the name it was given.
        for old, kind in (("🤖 Mac hub · Made-up PO · h2222bbbb", "Mac"),
                          ("*:robot_face: Windows hub · Made-up PO · h2222bbbb*", "Windows"),
                          ("🤖 Studio · Made-up PO · h2222bbbb", "")):
            who, rest = slack_channel._split_hub_line(f"{old}\nhi")
            self.assertEqual((who["id"], slack_channel.machine_of(who["hub"]), rest), ("h2222bbbb", kind, "hi"))
        # The older hubs' own pattern, as #434 shipped it, reads the new line.
        old_re = re.compile(r"^[ \t*_]*(?:\U0001F916|:robot_face:)[ \t]*(?P<hub>[^·\n]{1,40}?)[ \t]*·[ \t]*"
                            r"(?P<project>[^\n]{0,120}?)[ \t]+PO[ \t]*·[ \t]*(?P<id>h[0-9a-f]{8})[ \t*_]*$")
        m = old_re.match(slack_channel.hub_line("Made-up"))
        self.assertEqual((m.group("hub"), m.group("project"), m.group("id")),
                         (f"{slack_channel.machine()} hub", "Made-up", HUB_ID))
        self.assertFalse(hasattr(slack_channel, "hub_name"))

    def test_a_hub_is_shown_by_its_person_with_the_machine_only_for_two(self):
        """P515: one hub of a person: the name alone; a person with two hubs
        on the channel (two peers, or a peer and this hub): the machine added."""
        st = {"peers": {"h2222bbbb": {"name": "Dana Example", "hub": "Mac hub"},
                        "h3333cccc": {"name": "Sam Example", "hub": "Studio"}}}
        self.assertEqual(slack_channel.peer_label(st, "h2222bbbb", "Dana Example", "Mac hub"), "Dana Example")
        st["peers"]["h4444dddd"] = {"name": "Dana  example", "hub": "Linux hub"}
        self.assertEqual(slack_channel.peer_label(st, "h2222bbbb", "Dana Example", "Mac hub"), "Dana Example · Mac")
        self.assertEqual(slack_channel.peer_label(st, "h4444dddd", "Dana  example", "Linux hub"),
                         "Dana example · Linux")
        self.assertEqual(slack_channel.peer_label(st, "h3333cccc", "Sam Example", "Studio"), "Sam Example")
        st["selfName"] = "Sam Example"          # this hub's person has another hub: an old one named Studio
        # "Studio" names no machine: never shown as one, so the person alone.
        self.assertEqual(slack_channel.peer_label(st, "h3333cccc", "Sam Example", "Studio"), "Sam Example")
        st["peers"]["h6666ffff"] = {"name": "Sam Example", "hub": "Linux hub"}
        self.assertEqual(slack_channel.peer_label(st, "h6666ffff", "Sam Example", "Linux hub"), "Sam Example · Linux")
        self.assertEqual(slack_channel.peer_label(st, "h3333cccc", "Sam Example", "Studio"), "Sam Example")
        self.assertEqual(slack_channel.peer_label(st, "h7777aaaa", "", "Studio"), "someone")
        self.assertEqual(slack_channel.peer_label(st, "h5555eeee", "", "Windows hub"), "Windows")
        self.assertEqual(slack_channel.peer_label(st, "h5555eeee", "", ""), "someone")
        slack_channel.note_self(st, "someone")
        self.assertEqual(st["selfName"], "Sam Example")

    def test_reply_thread(self):
        top = {"kind": "message", "ts": "1795000501.000100", "author": "Ann", "text": "hi",
               "link": "https://example.slack.com/archives/C1/p1795000501000100"}
        self.assertEqual(slack_channel.reply_thread(top)["threadTs"], "1795000501.000100")
        self.assertEqual(slack_channel.reply_thread(top)["link"], top["link"])
        self.assertEqual(slack_channel.reply_thread({**top, "kind": "reply", "ts": "1795000600.000100",
                                                     "parentTs": "1795000501.000100"})["threadTs"],
                         "1795000501.000100")
        for bad in ({**top, "kind": "comment"}, {**top, "kind": "canvas"}, {"kind": "message"}):
            with self.assertRaises(slack_channel.Refused):
                slack_channel.reply_thread(bad)

    def test_canvas_content(self):
        cc = slack_channel.canvas_content
        self.assertEqual(cc(json.dumps({"canvas": "# A"})), "# A")
        self.assertEqual(cc(json.dumps({"result": {"markdown": "# B"}})), "# B")
        self.assertEqual(cc(json.dumps({"ok": "yes", "body": "# a longer text"})), "# a longer text")
        self.assertEqual(cc("# plain"), "# plain")


NODE = shutil.which("node")
ROOT = Path(__file__).resolve().parent.parent
SESSION = (ROOT / "session.html").read_text(encoding="utf-8").replace("\r\n", "\n")
FILEVIEW = (ROOT / "fileview.html").read_text(encoding="utf-8").replace("\r\n", "\n")
INDEX = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")


@unittest.skipUnless(NODE, "node is needed")
class PageRowTests(unittest.TestCase):
    """#434 (P508, P510, P511): how the PO chat draws the collaboration's rows.
    The channel is only the transport: no row says Slack."""

    def draw(self, expr, room=None):
        a = SESSION.index("const SLACK_LINK_RE")
        b = SESSION.index("\n}\n", SESSION.index("function sharePopHtml", a)) + 3
        js = ("const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')"
              ".replace(/\"/g,'&quot;');\nconst stampHtml = () => '';\nconst THREAD_MODE = false;\n"
              f"const ROOM_OBJ = {json.dumps(room)}, THR_META = {{}}, A_NEW = '';\n"
              "const fileHref = p => '/fileview?path=' + p;\n"
              "const isSlackRow = m => !!m && m.noticeKind === 'slack';\n"
              + SESSION[a:b] + f"\nprocess.stdout.write({expr});")
        return subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout

    ROOM = {"slackShare": {"projectId": "p1", "collaborator": "Dana"},
            "slackPosts": {"q1": {"state": "sent"}, "q2": {"state": "failed", "why": "the connector is down"}}}

    def row(self, slack, room=ROOM, mid="m1"):
        m = {"id": mid, "kind": "notice", "noticeKind": "slack", "text": slack.get("text", ""), "slack": slack}
        return self.draw(f"slackRowHtml({json.dumps(m)})", room)

    def test_what_the_owner_shared(self):
        html = self.row({"kind": "outgoing", "text": "Can we move the launch?", "postId": "q1"})
        self.assertIn('<span class="rl person">You</span><span class="rl-note">shared with Dana</span>', html)
        self.assertIn('<span class="sl-loz prog">Shared</span>', html)
        self.assertIn("Can we move the launch?", html)
        self.assertNotIn("Slack", html)
        failed = self.row({"kind": "outgoing", "text": "x", "postId": "q2"})
        self.assertIn('<span class="sl-loz warn">Not sent</span>', failed)
        self.assertIn("sl-fail", failed)
        self.assertIn("Not sent: the connector is down", failed)
        doc = self.row({"kind": "outgoing", "text": "📄 Release notes\nhttps://x.slack.com/docs/T1/F1\nDraft",
                        "postId": "q1", "doc": {"path": "/h/Documents/Release notes.md", "name": "Release notes.md"}})
        self.assertIn('class="sl-chip file-link" href="/fileview?path=/h/Documents/Release notes.md"', doc)
        self.assertIn("Note: Draft", doc)
        self.assertNotIn("slack", doc.replace("msg slack", "").replace("noticeKind", "").lower())

    def test_what_the_other_hub_shared(self):
        html = self.row({"kind": "message", "author": "Dana", "text": "Friday works", "hub": {"name": "Mac hub"}})
        self.assertIn('<span class="rl outside">Dana</span><span class="rl-note">shared with you</span>', html)
        two = self.row({"kind": "message", "author": "Dana", "who": "Dana · Linux", "text": "x", "hub": {"name": "Linux hub"}})
        self.assertIn('<span class="rl outside">Dana · Linux</span><span class="rl-note">shared with you</span>', two)
        self.assertNotIn("Linux hub", two)
        self.assertIn('class="sl-reply-btn" data-mid="m1"', html)
        self.assertNotIn("Slack", html)
        doc = self.row({"kind": "message", "author": "Dana", "text": "", "hub": {"name": "Mac hub"},
                        "doc": {"path": "/h/Documents/Shared/Mac hub/Plan.md"}})
        self.assertIn('<span class="rl-note">shared a file</span>', doc)
        self.assertIn(">Plan.md</a>", doc)
        self.assertIn("Copied to <code>Documents/Shared/Mac hub/</code>", doc)
        no_channel = self.row({"kind": "message", "author": "Dana", "text": "t", "hub": {"name": "Mac hub"}}, room=None)
        self.assertNotIn("sl-reply-btn", no_channel)
        comment = self.row({"kind": "message", "author": "Dana", "text": "Say Friday", "hub": {"name": "Mac hub"},
                            "fileComment": {"name": "Release notes.md"}, "line": "Ships Monday"})
        self.assertIn('<span class="rl-note">comment on Release notes.md</span>', comment)
        mine = self.row({"kind": "outgoing", "by": "owner", "postId": "q1", "parentAuthor": "Sam",
                         "text": "💬 on “Ships Monday”: Say Friday",
                         "fileComment": {"name": "Release notes.md", "line": "Ships Monday"}})
        self.assertIn("comment on Release notes.md · sent to Sam", mine)
        self.assertIn('<div class="sl-body">Say Friday</div>', mine)
        self.assertIn("On the line: “Ships Monday”", comment)

    def test_an_answer_to_a_comment(self):
        # #441: drawn as the answer to that comment, its line above its words.
        theirs = self.row({"kind": "reply", "author": "Sam", "text": "Friday stays", "hub": {"name": "Linux hub"},
                           "fileAnswer": {"name": "release-notes.md", "path": "/h/x.md"}, "line": "Ships Monday"})
        self.assertIn('<span class="rl-note">answer to your comment on release-notes.md</span>', theirs)
        self.assertIn("On the line: “Ships Monday”", theirs)
        self.assertIn('<div class="sl-text">Friday stays</div>', theirs)
        self.assertIn('class="sl-reply-btn"', theirs)
        mine = self.row({"kind": "outgoing", "by": "owner", "postId": "q1", "parentAuthor": "Dana",
                         "text": "↩ on “Ships Monday”: Friday stays",
                         "fileAnswer": {"name": "Release notes.md", "line": "Ships Monday"}})
        self.assertIn("answer to the comment on Release notes.md · sent to Dana", mine)
        self.assertIn("On the line: “Ships Monday”", mine)
        self.assertIn('<div class="sl-body">Friday stays</div>', mine)
        # The thread page has only this hub's post: its line is read from its words.
        post = self.row({"kind": "post", "postId": "q1", "text": "↩ on “Ships Monday”: Friday stays"})
        self.assertIn("On the line: “Ships Monday”", post)
        self.assertIn('<div class="sl-body">Friday stays</div>', post)
        plain = self.row({"kind": "post", "postId": "q1", "text": "Build 1187 is out."})
        self.assertIn('<div class="sl-body">Build 1187 is out.</div>', plain)
        self.assertNotIn("On the line", plain)
        self.assertNotIn("Slack", theirs + mine + post)

    def test_the_brake_row(self):
        room = {**self.ROOM, "slackBrake": {"on": True, "mid": "b1", "posts": 30}}
        on = self.row({"kind": "brake", "posts": 30}, room=room, mid="b1")
        self.assertIn('<span class="sl-loz">Sharing paused</span>', on)
        self.assertIn('class="sl-resume"', on)
        self.assertIn("this hub sent 30 times in an hour through the collaboration", on)
        off = self.row({"kind": "brake", "posts": 30}, room={**self.ROOM, "slackBrake": {"on": False}}, mid="b1")
        self.assertIn('<span class="sl-loz neutral">Resumed</span>', off)
        self.assertNotIn('class="sl-resume"', off)
        self.assertNotIn("Slack", on + off)

    def test_share_with_the_collaborator(self):
        m = {"id": "room-po:12", "text": "The launch moves to Friday."}
        self.assertIn('>Share with Dana…</button>', self.draw(f"shareBtnHtml({json.dumps(m)})", self.ROOM))
        self.assertEqual(self.draw(f"shareBtnHtml({json.dumps(m)})", None), "")
        for other in ({**m, "kind": "notice"}, {**m, "text": "  "}, {**m, "id": "task"}):
            self.assertEqual(self.draw(f"shareBtnHtml({json.dumps(other)})", self.ROOM), "")
        pop = self.draw(f"(SH = {{mid: 'room-po:12'}}, sharePopHtml({json.dumps(m)}))", self.ROOM)
        self.assertIn("Share this message with Dana?", pop)
        self.assertIn("The launch moves to Friday.", pop)
        self.assertIn('class="sh-go">Share</button>', pop)
        self.assertNotIn("Slack", pop)


class FileViewAndSettingsTests(unittest.TestCase):
    """#434 (P511): the file view's "Share with <collaborator>…" and the
    comment's way back; Settings' hub name. The word Slack is not on them."""

    def test_the_file_view(self):
        self.assertIn('id="out-collab"', FILEVIEW)
        self.assertIn("'Share with ' + (SHARE.collaborator || 'the collaboration') + '…'", FILEVIEW)
        self.assertIn("if (c.kind === 'collab') return 'Shared with you';", FILEVIEW)
        self.assertIn("sendJson('/api/slack/share', { projectId: dest.projectId, path: dest.path, line, text: c.note })",
                      FILEVIEW)
        btn = FILEVIEW[FILEVIEW.index('id="out-collab"'):]
        self.assertNotIn("Slack", btn[:btn.index("</button>")])

    def test_settings_has_no_hub_name(self):
        # P515: a hub is shown by its person's name; nobody types a hub name.
        self.assertNotIn("pref-hub-name", INDEX)
        self.assertNotIn("hubName", INDEX)
        self.assertNotIn(">Hub name<", INDEX)


class TwoHubTests(_World):
    """#434 (P506): the owner's hub and the collaborator's hub on one channel,
    posting as the same Slack user, each with its own state, PO chat, PO
    session and home. A post the other hub's PO made for its person shows as
    from that person, via that hub, and wakes no one."""

    def setUp(self):
        super().setUp()
        self.hubs = {}
        # P515: a hub has no name of its own; each is its person's (the Slack
        # user it posts as) on its machine, the hub part of its line.
        for name, hid, person in (("Linux hub", "h1111aaaa", ME), ("Mac hub", "h2222bbbb", DANA)):
            d = self.dir / hid
            (d / "home" / "Documents").mkdir(parents=True)
            self.hubs[name] = {
                "settings": {"hubId": hid}, "person": person, "machine": name.split()[0],
                "state": d / "state", "home": d / "home",
                "sess": type(self.sess)(),
                "room": {"id": "room-po", "messages": [], "participants": self.room["participants"]}}
        for name, fn in (("project_home", lambda proj, create=True: str(self.home)),
                         ("project_documents_dir", lambda proj, persist=True: str(self.home / "Documents"))):
            p = mock.patch.object(dashboard, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(slack_reader, "write", side_effect=self.write)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(slack_channel, "machine", side_effect=lambda: self.machine)
        p.start()
        self.addCleanup(p.stop)
        self.n = 0
        self.clock = SET_AT + 1000
        self.person, self.machine = ME, "Linux"

    def use(self, name):
        h = self.hubs[name]
        self.settings, self.room, self.sess, self.home = h["settings"], h["room"], h["sess"], h["home"]
        self.person, self.machine = h["person"], h["machine"]
        dashboard.DASHBOARD_DIR = h["state"]          # the patch of _World puts it back
        self.restart()

    def write(self, call, prefix):
        """Slack, shared: what one hub writes the other reads."""
        self.n += 1
        if call.tool == slack_reader.SEND:
            t = f"{SET_AT + 500 + self.n:.6f}"
            if call.thread_ts:
                parent = next(m for m in self.slack.messages if m[1] == call.thread_ts)
                _, replies = self.slack.threads.get((CHAN, call.thread_ts), (parent, []))
                self.slack.threads[(CHAN, call.thread_ts)] = (parent, replies + [(self.person, t, call.text)])
            else:
                self.slack.messages.append((self.person, t, call.text))
            return slack_reader.Sent(ts=t, link=slack_reader.link_for(WS, CHAN, t, call.thread_ts),
                                     guarded=True), prefix or PREFIX
        if call.tool == slack_reader.CREATE_CANVAS:
            fid = f"F000DOC{self.n:03d}"
            self.slack.raw_canvas[fid] = json.dumps({"canvas": call.text})
            return slack_reader.Sent(canvas_id=fid, link=f"https://{WS}/docs/T000TEST01/{fid}",
                                     guarded=True), prefix or PREFIX
        self.slack.raw_canvas[call.canvas_id] = json.dumps({"canvas": call.text})
        return slack_reader.Sent(guarded=True), prefix or PREFIX

    def post(self, name, text, **kw):
        self.use(name)
        return slack_channel.post("p1", text, by="claude", now=self.clock, background=False, **kw)

    def read(self, name):
        self.use(name)
        self.clock += 120
        router_read(self.project, self.clock, self.slack)
        return self.slack_rows()

    def test_a_post_from_the_other_hub_shows_as_its_person_and_wakes_no_one(self):
        self.post("Linux hub", "2.4 is build 1187 on macOS.")
        self.assertTrue(self.slack.messages[0][2].startswith("🤖 Linux hub · Made-up PO · h1111aaaa\n"))
        self.assertEqual([r["slack"]["kind"] for r in self.read("Linux hub")], ["outgoing", "post"])   # not shown back
        [row] = self.read("Mac hub")
        self.assertEqual(row["slack"]["author"], "Owner Example")
        self.assertEqual(row["slack"]["who"], "Owner Example")          # P515: one hub: the name alone
        self.assertEqual(row["slack"]["text"], "2.4 is build 1187 on macOS.")
        self.assertEqual(row["slack"]["hub"]["name"], "Linux hub")
        self.assertTrue(row["text"].startswith("**Owner Example** shared with you: 2.4 is"), row["text"])
        self.assertNotIn("Slack", row["text"].split(" — ")[0])          # P510
        self.assertEqual(slack_channel.deliver(self.project, self.clock), [])
        self.assertEqual(self.sess.typed, [])
        # The Mac hub's PO answers in the thread, because its person asked it to.
        self.post("Mac hub", "Is 1188 the one with the signing fix?", reply_to=row["slack"]["permalink"])
        rows = self.read("Mac hub")
        self.assertEqual([r["slack"]["kind"] for r in rows], ["message", "outgoing", "post"])
        rows = self.read("Linux hub")
        [reply] = [r for r in rows if r["slack"]["kind"] == "reply"]
        self.assertEqual(reply["slack"]["author"], "Dana Example")
        self.assertEqual(reply["slack"]["hub"]["name"], "Mac hub")
        self.assertEqual(reply["slack"]["text"], "Is 1188 the one with the signing fix?")
        self.assertEqual(reply["outsideThread"], slack_channel.thread_key(CHAN, self.slack.messages[0][1]))
        self.assertEqual(slack_channel.deliver(self.project, self.clock), [])
        self.assertEqual(self.sess.typed, [])           # the owner reads it; the PO is not woken
        # Read again: nothing new on either side.
        self.assertEqual(len(self.read("Linux hub")), 3)
        self.assertEqual(len(self.read("Mac hub")), 3)

    def test_one_person_on_two_hubs_is_told_apart_by_the_machine(self):
        """P515: the same person on Linux and on a Mac: each hub shows the
        other as that person with its machine, and a file from the other
        goes to a folder named so; never a hub name anyone typed."""
        self.hubs["Mac hub"]["person"] = ME
        self.post("Linux hub", "From the Linux box.")
        self.read("Linux hub")                          # its own post back: its person is known
        self.post("Mac hub", "From the Mac.")
        [row] = [r for r in self.read("Mac hub") if r["slack"]["kind"] == "message"]
        self.assertEqual(row["slack"]["who"], "Owner Example · Linux")
        self.assertTrue(row["text"].startswith("**Owner Example · Linux** shared with you: From the Linux box."))
        self.assertEqual(slack_channel.status_of(self.project)["peers"],
                         [{"name": "Owner Example", "hub": "Linux hub", "label": "Owner Example · Linux"}])
        [row] = [r for r in self.read("Linux hub") if r["slack"]["kind"] == "message"]
        self.assertEqual(row["slack"]["who"], "Owner Example · Mac")
        self.assertEqual(slack_channel.status_of(self.project)["peers"][0]["label"], "Owner Example · Mac")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n")
        self.post("Linux hub", "", document="Documents/Release notes.md")
        [row] = [r for r in self.read("Mac hub") if r["slack"].get("doc")]
        copy = self.hubs["Mac hub"]["home"] / "Documents" / "Shared" / "owner-example-linux" / "release-notes.md"
        self.assertEqual(row["slack"]["doc"]["path"], str(copy))
        self.assertTrue(copy.exists())
        info = slack_channel.file_share(str(copy))
        self.assertEqual(info["received"]["from"], "Owner Example · Linux")

    def test_a_copy_from_an_older_hub_keeps_its_folder(self):
        """P515: a file copied before stays where it is (Shared/<old hub name>/);
        an update of it goes to the same file, never moved."""
        self.use("Linux hub")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 12.\n")
        self.post("Linux hub", "", document="Documents/Release notes.md")
        [row] = self.read("Mac hub")
        new = row["slack"]["doc"]["path"]
        old = self.hubs["Mac hub"]["home"] / "Documents" / "Shared" / "linux-hub" / "release-notes.md"
        old.parent.mkdir(parents=True)
        os.replace(new, old)
        with slack_channel._LOCK:
            st = slack_channel._load("p1")
            [cp] = st["copies"].values()
            cp["path"] = str(old)
            cp.pop("hubId", None)                       # as a copy made before P515 was saved
            slack_channel._save("p1", st)
        self.use("Linux hub")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 13.\n")
        self.post("Linux hub", "Updated", document="Documents/Release notes.md")
        rows = self.read("Mac hub")
        self.assertEqual(rows[-1]["slack"]["doc"]["path"], str(old))
        self.assertIn("Build 13", old.read_text())
        self.assertFalse(os.path.exists(new))
        self.assertEqual(slack_channel.file_share(str(old))["received"]["from"], "Owner Example")

    def test_a_document_is_copied_into_the_other_hubs_documents(self):
        self.use("Linux hub")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 12.\n")
        self.post("Linux hub", "", document="Documents/Release notes.md")
        [row] = self.read("Mac hub")
        doc = row["slack"]["doc"]
        # P515: in a folder named after the person who shared it
        copy = self.hubs["Mac hub"]["home"] / "Documents" / "Shared" / "owner-example" / "release-notes.md"
        self.assertEqual(doc, {"path": str(copy), "title": "Release notes", "updated": False})
        self.assertEqual(copy.read_text(), "# Release notes\n\nBuild 12.\n")
        self.assertEqual(slack_channel.deliver(self.project, self.clock), [])
        self.assertEqual(self.sess.typed, [])
        # Sent again, changed: the same copy is overwritten.
        self.use("Linux hub")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nBuild 13.\n")
        self.post("Linux hub", "Updated", document="Documents/Release notes.md")
        rows = self.read("Mac hub")
        self.assertEqual(rows[-1]["slack"]["doc"], {"path": str(copy), "title": "Release notes", "updated": True})
        self.assertEqual(copy.read_text(), "# Release notes\n\nBuild 13.\n")
        self.assertEqual(sorted(p.name for p in copy.parent.iterdir()), ["release-notes.md"])

    def test_the_owner_replies_on_a_shared_row_and_it_shows_under_what_it_answers(self):
        # #434 (P508): the collaborator answers in Ensemble, on the row.
        self.post("Linux hub", "2.4 is build 1187 on macOS.")
        [row] = self.read("Mac hub")
        self.assertEqual(slack_channel.status_of(self.project)["collaborator"], "Owner Example")
        out = slack_channel.reply("p1", row["id"], "Is 1188 the one with the signing fix?", now=self.clock,
                                  background=False)
        self.assertEqual(out["kind"], "reply")
        [mine] = [r for r in self.slack_rows() if r["slack"]["kind"] == "outgoing"]
        self.assertEqual(mine["slack"]["by"], "owner")
        self.assertEqual(mine["text"], "**You** replied to Owner Example: Is 1188 the one with the signing fix?")
        with self.assertRaises(slack_channel.Refused):
            slack_channel.reply("p1", mine["id"], "again", now=self.clock, background=False)
        rows = self.read("Linux hub")
        [rep] = [r for r in rows if r["slack"]["kind"] == "reply"]
        self.assertEqual(rep["slack"]["text"], "Is 1188 the one with the signing fix?")
        self.assertEqual(rep["slack"]["hub"]["name"], "Mac hub")
        self.assertEqual(rep["outsideThread"], slack_channel.thread_key(CHAN, self.slack.messages[0][1]))
        self.assertTrue(rep["text"].startswith("**Dana Example** replied to Owner Example: Is 1188"), rep["text"])
        self.assertEqual(self.sess.typed, [])

    def test_a_comment_in_the_file_view_goes_back_under_the_shared_file(self):
        # #434 (P508): a comment on a line of a file that came in goes back
        # to the hub that shared it and shows there under that file.
        self.use("Linux hub")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nRelease is Friday.\n")
        slack_channel.share("p1", path="Documents/Release notes.md", note="Draft", now=self.clock,
                            background=False)
        [row] = self.read("Mac hub")
        copy = row["slack"]["doc"]["path"]
        with self.assertRaises(slack_channel.Refused):
            slack_channel.comment("p1", str(self.home / "Documents" / "other.md"), "x", "y", now=self.clock,
                                  background=False)
        slack_channel.comment("p1", copy, "Release is “Friday”.", "Can we move this to Monday?", now=self.clock,
                              background=False)
        carrier = row["slack"]["ts"]
        _, replies = self.slack.threads[(CHAN, carrier)]
        self.assertEqual(replies[-1][2], "🤖 Mac hub · Made-up PO · h2222bbbb\n"
                                         "💬 on “Release is \"Friday\".”: Can we move this to Monday?")
        [mine] = [r for r in self.slack_rows() if r["slack"]["kind"] == "outgoing"]
        self.assertEqual(mine["text"], "**You** commented on release-notes.md, on the line “Release is "
                                       "\"Friday\".”: Can we move this to Monday?")
        self.assertEqual(mine["slack"]["fileComment"]["path"], copy)
        rows = self.read("Linux hub")
        [c] = [r for r in rows if r["slack"]["kind"] == "reply"]
        self.assertEqual(c["slack"]["text"], "Can we move this to Monday?")
        self.assertEqual(c["slack"]["line"], "Release is \"Friday\".")
        self.assertEqual(c["slack"]["fileComment"]["name"], "Release notes.md")
        self.assertEqual(c["slack"]["fileComment"]["path"], str(self.home / "Documents" / "Release notes.md"))
        self.assertTrue(c["text"].startswith("**Dana Example** commented on Release notes.md, on the line "
                                             "“Release is \"Friday\".”: Can we move this"), c["text"])
        self.assertEqual(self.sess.typed, [])

    def _commented(self):
        """Linux shares a file, Mac comments on a line of it: (Linux's comment row, Mac's file row)."""
        self.use("Linux hub")
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nRelease is Friday.\n")
        slack_channel.share("p1", path="Documents/Release notes.md", note="Draft", now=self.clock,
                            background=False)
        [row] = self.read("Mac hub")
        slack_channel.comment("p1", row["slack"]["doc"]["path"], "Release is Friday.", "Monday?",
                              now=self.clock, background=False)
        [c] = [r for r in self.read("Linux hub") if r["slack"]["kind"] == "reply"]
        return c, row

    def test_an_answer_to_a_comment_lands_under_that_comment_on_both_hubs(self):
        # #441: the owner's Reply on a comment row answers that comment: it
        # names the line, on both hubs, in the file's thread.
        c, row = self._commented()
        slack_channel.reply("p1", c["id"], "Friday stays.", now=self.clock, background=False)
        carrier = row["slack"]["ts"]
        _, replies = self.slack.threads[(CHAN, carrier)]
        self.assertEqual(replies[-1][2], "🤖 Linux hub · Made-up PO · h1111aaaa\n"
                                         "↩ on “Release is Friday.”: Friday stays.")
        [mine] = [r for r in self.slack_rows() if r["slack"]["kind"] == "outgoing"
                  and r["slack"].get("fileAnswer")]
        self.assertEqual(mine["text"], "**You** answered the comment on Release notes.md, on the line "
                                       "“Release is Friday.”: Friday stays.")
        self.assertEqual(mine["slack"]["threadTs"], carrier)
        rows = self.read("Mac hub")
        [a] = [r for r in rows if r["slack"].get("fileAnswer")]
        self.assertEqual(a["slack"]["kind"], "reply")
        self.assertEqual(a["slack"]["text"], "Friday stays.")
        self.assertEqual(a["slack"]["line"], "Release is Friday.")
        self.assertEqual(a["slack"]["fileAnswer"], {"name": "release-notes.md", "path": row["slack"]["doc"]["path"]})
        self.assertEqual(a["outsideThread"], row["outsideThread"])       # under the file and its comment
        self.assertTrue(a["text"].startswith("**Owner Example** answered your comment on release-notes.md, on "
                                             "the line “Release is Friday.”: Friday stays."), a["text"])
        # Mac answers back: it goes on commenting that line.
        slack_channel.reply("p1", a["id"], "Then Monday for 2.5.", now=self.clock, background=False)
        self.assertEqual(self.slack.threads[(CHAN, carrier)][1][-1][2].split("\n", 1)[1],
                         "💬 on “Release is Friday.”: Then Monday for 2.5.")
        back = [r for r in self.read("Linux hub") if r["slack"].get("fileComment") and r["slack"]["kind"] == "reply"]
        self.assertEqual([r["slack"]["text"] for r in back], ["Monday?", "Then Monday for 2.5."])
        self.assertEqual(back[-1]["slack"]["line"], "Release is Friday.")
        self.assertEqual(self.sess.typed, [])

    def test_an_answer_after_the_file_was_shared_again_still_names_it(self):
        # #441, review 1: comment, fix, share again, answer: the copy keeps
        # the posts that carried it before.
        c, row = self._commented()
        (self.home / "Documents" / "Release notes.md").write_text("# Release notes\n\nRelease is Monday.\n")
        slack_channel.share("p1", path="Documents/Release notes.md", note="Fixed", now=self.clock,
                            background=False)
        slack_channel.reply("p1", c["id"], "Moved to Monday.", now=self.clock, background=False)
        rows = self.read("Mac hub")
        [a] = [r for r in rows if r["slack"].get("fileAnswer")]
        self.assertEqual(a["slack"]["fileAnswer"], {"name": "release-notes.md", "path": row["slack"]["doc"]["path"]})
        self.assertEqual(a["outsideThread"], row["outsideThread"])
        slack_channel.reply("p1", a["id"], "Thanks.", now=self.clock, background=False)
        [back] = [r for r in self.slack_rows() if r["slack"]["kind"] == "outgoing"
                  and r["slack"].get("fileComment") and r["slack"]["text"].endswith("Thanks.")]
        self.assertEqual(back["slack"]["fileComment"]["path"], row["slack"]["doc"]["path"])

    def test_an_answer_is_measured_without_the_line_it_names(self):
        c, _ = self._commented()
        with self.assertRaises(slack_channel.Refused):
            slack_channel.reply("p1", c["id"], "x" * 3601, now=self.clock, background=False)
        slack_channel.reply("p1", c["id"], "x" * 3600, now=self.clock, background=False)

    def test_the_po_answering_a_comment_with_its_tool_names_the_line_too(self):
        # #441: the PO's replyTo on a comment row is the same answer.
        c, row = self._commented()
        slack_channel.post("p1", "Friday stays.", reply_to=c["slack"]["permalink"], by="claude",
                           now=self.clock, background=False)
        _, replies = self.slack.threads[(CHAN, row["slack"]["ts"])]
        self.assertTrue(replies[-1][2].endswith("\n↩ on “Release is Friday.”: Friday stays."), replies[-1][2])
        [mine] = [r for r in self.slack_rows() if r["slack"].get("fileAnswer")]
        self.assertTrue(mine["text"].startswith("**PO** answered the comment on Release notes.md"), mine["text"])
        # A plain reply (not to a comment) is unchanged.
        self.post("Linux hub", "Build 1187 is out.")
        [p] = [r for r in self.read("Mac hub") if r["slack"]["kind"] != "outgoing"
               and r["slack"]["text"] == "Build 1187 is out."]
        slack_channel.reply("p1", p["id"], "Thanks.", now=self.clock, background=False)
        self.assertTrue(self.slack.threads[(CHAN, p["slack"]["ts"])][1][-1][2].endswith("\nThanks."))

    def test_what_the_page_and_the_file_view_get_to_share_and_comment(self):
        # #434 (P511): "Share with <collaborator>…" and the comment's place.
        self.use("Linux hub")
        src = self.home / "Documents" / "Release notes.md"
        src.write_text("# Release notes\n")
        self.assertEqual(slack_channel.share_info(self.project), {"projectId": "p1",
                                                                  "collaborator": "the collaboration"})
        self.assertEqual(slack_channel.file_share(str(src)),
                         {"projectId": "p1", "collaborator": "the collaboration", "received": None})
        outside = self.dir / "elsewhere.md"
        outside.write_text("x\n")
        self.assertIsNone(slack_channel.file_share(str(outside)))
        self.assertIsNone(slack_channel.file_share(str(self.home / "Documents" / "missing.md")))
        slack_channel.share("p1", path="Documents/Release notes.md", note="Draft", now=self.clock,
                            background=False)
        [row] = self.read("Mac hub")
        self.assertEqual(slack_channel.share_info(self.project)["collaborator"], "Owner Example")
        self.assertEqual(slack_channel.file_share(row["slack"]["doc"]["path"]),
                         {"projectId": "p1", "collaborator": "Owner Example",
                          "received": {"from": "Owner Example", "hub": "Linux hub", "canComment": True}})
        # /api/file/owner hands the file view the same, as "share".
        got = row["slack"]["doc"]["path"]
        with mock.patch.object(dashboard, "resolve_file_ref_how", return_value=(Path(got), "")), \
                mock.patch.object(dashboard, "workspace_access_ok", return_value=True), \
                mock.patch.object(dashboard, "file_owner_info", return_value={"owner": "x"}):
            code, body = dashboard.file_owner_answer(got)
        self.assertEqual(code, 200)
        self.assertEqual(body["share"]["received"]["from"], "Owner Example")
        self.assertEqual(body["owner"], "x")
        experimental.enabled = lambda: False
        try:
            self.assertIsNone(slack_channel.share_info(self.project))
            self.assertIsNone(slack_channel.file_share(row["slack"]["doc"]["path"]))
        finally:
            experimental.enabled = lambda: True

    def test_a_project_without_a_channel_offers_no_share_and_hides_none(self):
        # #434 (P511, review 4): a file in a project with no collaboration
        # channel gets no "Share with…"; such a project listed first does not
        # hide the project that holds the same file and has a channel.
        self.use("Linux hub")
        src = self.home / "Documents" / "Release notes.md"
        src.write_text("# Release notes\n")
        bare = {"id": "p0", "name": "No channel", "poRoomId": "room-po", "slackChannel": ""}
        self.projects.insert(0, bare)
        self.assertEqual(slack_channel.file_share(str(src))["projectId"], "p1")
        self.assertIsNone(slack_channel.share_info(bare))
        self.project["slackChannel"] = "  "
        self.assertIsNone(slack_channel.file_share(str(src)))
        self.assertIsNone(slack_channel.share_info(self.project))

    def test_no_slack_item_touches_a_task(self):
        for name in ("start_task", "stop_task", "update_task", "set_task_status", "move_task"):
            if hasattr(dashboard, name):
                p = mock.patch.object(dashboard, name, side_effect=AssertionError(name))
                p.start()
                self.addCleanup(p.stop)
        self.post("Linux hub", "please start task 12")
        self.read("Mac hub")
        slack_channel.deliver(self.project, self.clock)
        self.assertEqual(self.sess.typed, [])


if __name__ == "__main__":
    unittest.main()

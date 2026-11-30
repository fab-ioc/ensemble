"""The PO's posts in its project's Slack channel and the Status canvas
(#434, GitHub issue 75 step 2: slack_channel.propose/act, slack_reader.write,
slack_guard.py), checked against a stand-in for `claude -p` that makes the
call as Haiku would and runs the guard hook the command names, for real:
nothing is sent without the owner's click, every post carries 🤖, at most 6
posts a day, a reply goes to its thread, a sent post is not shown back, the
connector being down says "Not sent" and Send again works, the guard refuses
any other call, and the Status canvas is made, linked and updated.

Every id, name and text here is made up: the repo is public."""
from __future__ import annotations

import json
import os
import stat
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
from tests.test_slack_channel import ANN, CHAN, PREFIX, SET_AT, WS, _World, ts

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
            t = f"{1795000500 + n}.000100"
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


class _Posts(_World):
    def setUp(self):
        super().setUp()
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        path = self.bin / "fake-claude"
        path.write_text(WRITE_STAND_IN)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        p = mock.patch.dict(os.environ, {slack_reader.STAND_IN_ENV: str(path)})
        p.start()
        self.addCleanup(p.stop)
        self.now = time.time()

    def behave(self, **b):
        (self.bin / "behave.json").write_text(json.dumps(b))

    def sent(self):
        f = self.bin / "sent.jsonl"
        return [json.loads(ln) for ln in f.read_text().splitlines()] if f.exists() else []

    def propose(self, text="Build 12 is out", **kw):
        return slack_channel.propose("p1", text, by="claude", now=self.now, **kw)

    def click(self, pid, action="send", text=None):
        return slack_channel.act("p1", pid, action, text=text, who="fab", now=self.now, background=False)

    def proposal(self, pid):
        return self.state()["proposals"][pid]


class ClickTests(_Posts):
    def test_nothing_is_sent_without_the_click(self):
        out = self.propose()
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.proposal(out["id"])["state"], "pending")
        row = self.slack_rows("proposal")
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0]["slack"]["proposal"], out["id"])
        self.assertIn("waits for the owner's Send", row[0]["text"])
        self.click(out["id"])
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.proposal(out["id"])["state"], "sent")

    def test_the_robot_is_always_there_also_after_an_edit_that_removes_it(self):
        out = self.propose("# Release notes\nall green")
        self.assertTrue(self.proposal(out["id"])["text"].startswith("# 🤖 Release notes"))
        self.click(out["id"], text="Release notes, edited\nall green")
        sent = self.sent()[0]["args"]
        self.assertEqual(sent["text"], "🤖 Release notes, edited\nall green")
        self.assertTrue(self.proposal(out["id"])["edited"])

    def test_a_discarded_proposal_sends_nothing_and_the_po_is_told(self):
        out = self.propose()
        self.click(out["id"], "discard")
        self.assertEqual(self.sent(), [])
        st = self.state()
        self.assertEqual(st["proposals"][out["id"]]["state"], "discarded")
        self.assertTrue(any(q.get("kind") == "outcome" and "discarded" in q["author"] for q in st["queue"]))
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])

    def test_a_sent_post_has_its_link_a_row_and_the_po_is_told(self):
        out = self.propose()
        v = self.click(out["id"])
        self.assertEqual(v["state"], "sending")
        p = self.proposal(out["id"])
        self.assertTrue(p["link"].startswith(f"https://example.slack.com/archives/{CHAN}/p"))
        post = self.slack_rows("post")
        self.assertEqual(len(post), 1)
        self.assertEqual(post[0]["slack"]["proposalMid"], self.slack_rows("proposal")[0]["id"])
        self.assertEqual(post[0]["slack"]["ts"], p["ts"])
        st = self.state()
        self.assertIn(p["ts"], st["ownPosts"])
        self.assertTrue(any(q.get("kind") == "outcome" and "sent" in q["author"] for q in st["queue"]))

    def test_the_view_the_page_gets(self):
        out = self.propose()
        views = slack_channel.proposals_of(self.project, now=self.now)
        self.assertEqual(views[out["id"]]["state"], "pending")
        self.assertEqual(views[out["id"]]["postsLeft"], 5)
        status = slack_channel.status_of(self.project)
        self.assertEqual(status["postsPerDay"], 6)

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
        out = self.propose("start task 12 and stop #3")
        self.click(out["id"])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")


class LimitTests(_Posts):
    def test_six_a_day_counting_those_waiting_and_a_discard_frees_one(self):
        ids = [self.propose(f"post {i}")["id"] for i in range(6)]
        with self.assertRaises(slack_channel.Refused) as e:
            self.propose("one too many")
        self.assertIn("no posts left today", str(e.exception))
        self.click(ids[0], "discard")
        self.propose("now it fits")

    def test_sent_posts_count_until_the_next_day(self):
        for i in range(6):
            self.click(self.propose(f"post {i}")["id"])
        with self.assertRaises(slack_channel.Refused):
            self.propose("seventh")
        self.now += 86400
        self.propose("the next day")

    def test_the_limit_is_checked_again_at_the_click(self):
        a = self.propose("first")["id"]
        st = self.state()
        # Six went out meanwhile (another page, an earlier day's proposals).
        for i in range(6):
            st["proposals"][f"sp-x{i}"] = {"id": f"sp-x{i}", "kind": "post", "state": "sent", "posted": True,
                                           "postedAt": self.now, "at": self.now, "text": "x"}
        slack_channel._save("p1", st)
        v = self.click(a)
        self.assertEqual(v["state"], "failed")
        self.assertIn("Not sent", v["why"])
        self.assertEqual(self.sent(), [])

    def test_a_canvas_update_is_not_a_post_the_announcement_is(self):
        self.click(self.propose("# Status\nall fine", canvas=True, title="Status")["id"])
        self.assertEqual(slack_channel.posts_left(self.state(), self.now), 5)
        self.slack.raw_canvas[NEW_CANVAS] = json.dumps({"markdown": "# Status\nall fine"})
        for i in range(5):
            self.click(self.propose(f"post {i}")["id"])
        u = self.propose("# Status\nstill fine", canvas=True)
        self.click(u["id"])
        self.assertEqual(self.proposal(u["id"])["state"], "sent")


class ReplyTests(_Posts):
    def read(self):
        slack_channel.read_project(self.project, SET_AT + 300)

    def test_a_reply_goes_to_its_thread(self):
        self.slack.messages.append((ANN, ts(100), "When is the next build?"))
        self.read()
        link = self.slack_rows("message")[0]["slack"]["permalink"]
        out = self.propose("Tomorrow morning", reply_to=link)
        self.assertEqual(out["kind"], "reply")
        self.click(out["id"])
        args = self.sent()[0]["args"]
        self.assertEqual(args["thread_ts"], ts(100))
        self.assertEqual(args["channel"], CHAN)
        post = self.slack_rows("post")[0]
        self.assertEqual(post["outsideThread"], slack_channel.thread_key(CHAN, ts(100)))

    def test_a_reply_to_a_message_not_in_the_chat_or_a_canvas_comment_is_refused(self):
        with self.assertRaises(slack_channel.Refused):
            slack_channel.propose("p1", "hi", reply_to=f"https://{WS}/archives/{CHAN}/p1795000999000100",
                                  now=self.now)
        self.room["messages"].append({"id": "mc", "kind": "notice", "noticeKind": "slack", "slack": {
            "kind": "comment", "ts": "1795000111.000100", "channel": CHAN}})
        with self.assertRaises(slack_channel.Refused) as e:
            slack_channel.propose("p1", "hi", reply_to="1795000111.000100", now=self.now)
        self.assertIn("canvas comment", str(e.exception))

    def test_a_sent_post_is_not_shown_back_by_its_time_and_its_words_do_not_hide_others(self):
        a = self.propose("Thanks")
        self.click(a["id"])
        p = self.proposal(a["id"])
        me = ("U000TEST01", "Owner Example")
        self.slack.messages.append((me, p["ts"], p["text"]))
        self.slack.messages.append((ANN, "1795001001.000100", "Thanks"))      # a guest, the same word
        slack_channel._LAST = 0.0
        slack_channel.read_project(self.project, self.now + 60)
        self.assertEqual([m["slack"]["text"] for m in self.slack_rows("message")], ["Thanks"])
        self.assertEqual(self.slack_rows("message")[0]["slack"]["ts"], "1795001001.000100")
        self.assertIn(p["ts"], self.state()["threads"])

    def test_a_post_sent_with_no_time_back_is_known_once_by_its_words(self):
        self.behave(no_ts=True)
        a = self.propose("The build is green")
        self.click(a["id"])
        self.assertEqual(self.proposal(a["id"])["state"], "sent")
        self.assertEqual(self.slack_rows("post"), [])        # no time: no row to thread replies on
        me = ("U000TEST01", "Owner Example")
        t1, t2 = f"{int(self.now) + 5}.000100", f"{int(self.now) + 9}.000100"
        before = f"{int(self.now) - 3600}.000100"
        self.slack.messages += [(ANN, before, "The build is green"),            # before it was sent
                                (me, t1, "The build is *green*"),               # Slack's copy
                                (ANN, t2, "the build is green")]                # a guest, later
        slack_channel._LAST = 0.0
        slack_channel.read_project(self.project, self.now + 60)
        self.assertEqual(sorted(m["slack"]["ts"] for m in self.slack_rows("message")), [before, t2])

    def test_a_post_sent_while_a_read_runs_is_not_shown(self):
        me = ("U000TEST01", "Owner Example")
        self.slack.messages.append((me, ts(100), "🤖 sent meanwhile"))
        real = self.slack.run

        def run(queries, prefix):
            out = real(queries, prefix)
            slack_channel.note_own_post("p1", ts(100))        # the send finished during the read
            return out
        with mock.patch.object(slack_reader, "run", side_effect=run):
            slack_channel.read_project(self.project, SET_AT + 300)
        self.assertEqual(self.slack_rows("message"), [])
        self.assertIn(ts(100), self.state()["threads"])

    def test_the_post_row_is_hidden_and_its_replies_thread_on_the_proposal(self):
        a = self.propose("The build is green")
        self.click(a["id"])
        p = self.proposal(a["id"])
        self.slack.threads[(CHAN, p["ts"])] = (
            (("U000TEST01", "Owner Example"), p["ts"], p["text"]), [(ANN, "1795001002.000100", "Nice")])
        slack_channel._LAST = 0.0
        slack_channel.read_project(self.project, self.now + 60)
        self.assertEqual(len(self.slack_rows("reply")), 1)
        out = {"threads": {}}
        threads._slack_threads(out, self.room, {})
        tid = "slack:" + slack_channel.thread_key(CHAN, p["ts"])
        self.assertIn(tid, out["threads"])
        prop, post = self.slack_rows("proposal")[0], self.slack_rows("post")[0]
        self.assertEqual(out["slackRows"][prop["id"]], {"thr": [tid]})
        self.assertEqual(out["slackRows"][post["id"]], {"hidden": True})


class DownTests(_Posts):
    def test_connector_down_says_not_sent_and_send_again_works(self):
        out = self.propose()
        self.behave(down=True)
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertTrue(p["why"].startswith("Not sent"), p["why"])
        self.assertEqual(self.sent(), [])
        self.assertEqual(slack_channel.posts_left(self.state(), self.now), 5)    # it still counts
        self.behave()
        self.click(out["id"])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")
        self.assertEqual(len(self.sent()), 1)

    def test_slack_refusing_says_not_sent(self):
        out = self.propose()
        self.behave(slack_error="channel_not_found")
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertIn("channel_not_found", p["why"])

    def test_a_connector_error_after_the_call_went_out_is_maybe_sent(self):
        out = self.propose()
        self.behave(slack_error="Error: request to the Slack connector timed out")
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertTrue(p["why"].startswith("Maybe sent"), p["why"])
        self.assertTrue(p["unsure"])
        self.behave()
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])
        self.assertEqual(len(self.sent()), 1)

    def test_a_cost_that_is_not_a_number_does_not_fail_a_sent_post(self):
        out = self.propose()
        self.behave(cost="bad")
        self.click(out["id"])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")

    def test_an_answer_that_cannot_be_read_after_the_call_is_maybe_sent(self):
        out = self.propose()
        with mock.patch.object(slack_reader, "sent_of", side_effect=ValueError("odd answer")):
            self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertTrue(p["why"].startswith("Maybe sent"), p["why"])
        self.assertTrue(p["unsure"])
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])
        self.assertEqual(len(self.sent()), 1)

    def test_the_po_chat_gone_after_the_click_is_not_sent_and_not_left_sending(self):
        out = self.propose()
        real = slack_channel._project_channel
        calls = []

        def gone(pid):
            calls.append(pid)
            if len(calls) > 1:
                raise slack_channel.Refused("this project has no PO chat.")
            return real(pid)
        with mock.patch.object(slack_channel, "_project_channel", side_effect=gone):
            self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertTrue(p["why"].startswith("Not sent"), p["why"])
        self.assertEqual(self.sent(), [])
        self.click(out["id"])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")

    def test_a_call_with_no_answer_says_maybe_sent(self):
        out = self.propose()
        self.behave(no_answer=True)
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertTrue(p["why"].startswith("Maybe sent"), p["why"])


class MaybeSentTests(_Posts):
    def test_a_call_the_hook_did_not_see_is_maybe_sent_noted_and_not_sent_again(self):
        out = self.propose()
        self.behave(skip_hook=True)
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertTrue(p["unsure"])
        self.assertTrue(p["why"].startswith("Maybe sent"), p["why"])
        self.assertIn("check did not see", p["why"])
        self.assertIn(p["ts"], self.state()["ownPosts"])     # never shown back as a guest's
        self.assertEqual(slack_channel.posts_left(self.state(), self.now), 5)
        self.behave()
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])
        self.assertEqual(len(self.sent()), 1)
        self.assertTrue(slack_channel.proposals_of(self.project)[out["id"]]["unsure"])

    def test_output_broken_after_the_call_went_out_is_maybe_sent(self):
        out = self.propose()
        self.behave(garble=True)
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertTrue(p["why"].startswith("Maybe sent"), p["why"])
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])

    def test_the_chat_row_failing_after_the_post_went_out_keeps_it_sent(self):
        out = self.propose()
        real = self.post_notice

        def notice(rid, sender, text, meta):
            if (meta.get("slack") or {}).get("kind") == "post":
                raise OSError("disk full")
            return real(rid, sender, text, meta)
        with mock.patch.object(dashboard.chatroom, "post_notice", side_effect=notice):
            self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "sent")
        self.assertTrue(p["posted"])
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])

    def test_a_canvas_made_with_no_id_back_is_not_made_again(self):
        out = self.propose("# Status", canvas=True)
        self.behave(no_id=True)
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertTrue(p["why"].startswith("Maybe sent"), p["why"])
        self.behave()
        with self.assertRaises(slack_channel.Refused):
            self.click(out["id"])
        self.assertEqual([s["tool"] for s in self.sent()], [PREFIX + "slack_create_canvas"])


class GuardTests(_Posts):
    def refused(self, **behave):
        out = self.propose()
        self.behave(**behave)
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertTrue(p["why"].startswith("Not sent"), p["why"])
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

    def test_the_text_left_out_is_refused(self):
        self.refused(drop=["text"])

    def test_the_text_in_another_field_is_refused(self):
        self.refused(extra={"text": "hi", "note": "🤖 Build 12 is out"})

    def test_a_channel_name_besides_the_id_is_refused(self):
        self.refused(extra={"channel_name": "general"})

    def test_a_canvas_update_that_is_not_a_replace_is_refused(self):
        self.click(self.propose("# Status", canvas=True)["id"])
        self.slack.raw_canvas[NEW_CANVAS] = json.dumps({"markdown": "# 🤖 Status"})
        out = self.propose("# Status\nnew", canvas=True)
        self.behave(extra={"action": "delete"})
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertIn("Refused by the hub", p["why"])
        self.assertEqual([s["tool"] for s in self.sent()].count(PREFIX + "slack_update_canvas"), 0)

    def test_a_second_call_is_refused(self):
        out = self.propose()
        self.behave(calls=2)
        self.click(out["id"])
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.proposal(out["id"])["state"], "sent")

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
               "values": {"text": "x", "canvas": NEW_CANVAS, "section": "", "channel": "", "thread": "", "title": ""}}
        ok = {"tool_name": PREFIX + "slack_update_canvas",
              "tool_input": {"canvas_id": NEW_CANVAS, "action": "replace", "markdown": "x"}}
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
        upd = {"tool": PREFIX + "slack_update_canvas", "options": ["replace"],
               "values": {"text": "x", "canvas": NEW_CANVAS, "section": "temp:C:abc"}}
        self.assertEqual(slack_guard.check({"tool_name": PREFIX + "slack_update_canvas", "tool_input": {
            "canvas_id": NEW_CANVAS, "section_id": "temp:C:abc", "operation": "replace",
            "document_content": "x"}}, upd), "")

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


class CanvasTests(_Posts):
    def test_the_first_canvas_is_made_and_a_post_links_it(self):
        out = self.propose("# Status\n## Running\nnothing yet", canvas=True, title="Made-up status",
                           announce="Our status is here")
        self.assertTrue(out["create"])
        self.click(out["id"])
        tools = [s["tool"] for s in self.sent()]
        self.assertEqual(tools, [PREFIX + "slack_create_canvas", PREFIX + "slack_send_message"])
        self.assertTrue(self.sent()[0]["args"]["content"].startswith("# 🤖 Status"))
        post = self.sent()[1]["args"]["text"]
        self.assertTrue(post.startswith("🤖 Our status is here"))
        self.assertIn(f"https://example.slack.com/docs/{TEAM}/{NEW_CANVAS}", post)
        st = self.state()
        self.assertEqual(st["statusCanvas"]["id"], NEW_CANVAS)
        self.assertIn(NEW_CANVAS, st["canvases"])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")
        self.assertEqual(slack_channel.status_of(self.project)["statusCanvas"]["id"], NEW_CANVAS)

    def test_send_again_after_the_announcement_failed_does_not_make_a_second_canvas(self):
        out = self.propose("# Status", canvas=True)
        # The create goes through; the post fails (the stand-in refuses its 2nd run).
        real = slack_reader.write
        calls = []

        def flaky(call, prefix):
            calls.append(call.tool)
            if call.tool == slack_reader.SEND and calls.count(slack_reader.SEND) == 1:
                raise slack_reader.ReadError("Slack is down", "not_connected")
            return real(call, prefix)
        with mock.patch.object(slack_reader, "write", side_effect=flaky):
            self.click(out["id"])
            self.assertEqual(self.proposal(out["id"])["state"], "failed")
            self.click(out["id"])
        self.assertEqual(calls, [slack_reader.CREATE_CANVAS, slack_reader.SEND, slack_reader.SEND])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")
        self.assertEqual([s["tool"] for s in self.sent()].count(PREFIX + "slack_create_canvas"), 1)

    def test_one_canvas_proposal_at_a_time(self):
        self.propose("# Status", canvas=True)
        with self.assertRaises(slack_channel.Refused):
            self.propose("# Status again", canvas=True)

    def make(self):
        self.click(self.propose("# Status\n## Running\nnothing yet", canvas=True)["id"])

    def test_an_update_reads_the_canvas_first_and_replaces_its_section(self):
        self.make()
        self.slack.raw_canvas[NEW_CANVAS] = json.dumps({"markdown": (
            "# 🤖 Status\n<!-- section_id: temp:C:AAA111 -->\n## Running\n"
            "section_id: temp:C:BBB222\nnothing yet\n")})
        runs = len(self.slack.runs)
        out = self.propose("## Running\n#434 is in review", canvas=True, section="Running")
        self.assertFalse(out["create"])
        self.click(out["id"])
        self.assertEqual(len(self.slack.runs), runs + 1)
        self.assertEqual(self.slack.runs[-1][0].kind, "canvas")
        upd = self.sent()[-1]
        self.assertEqual(upd["tool"], PREFIX + "slack_update_canvas")
        self.assertEqual(upd["args"]["canvas_id"], NEW_CANVAS)
        self.assertEqual(upd["args"]["section_id"], "temp:C:BBB222")
        self.assertEqual(self.proposal(out["id"])["state"], "sent")

    def test_section_ids_are_read_tolerantly_and_an_ambiguous_one_is_not_used(self):
        cs = slack_channel.canvas_sections
        self.assertEqual(cs("## A {section_id: temp:C:A1}\ntext\n## B\nsection_id: temp:C:B1\ntext"),
                         [{"heading": "a", "id": "temp:C:A1"}, {"heading": "b", "id": "temp:C:B1"}])
        self.assertEqual(cs("## A\nsection_id: temp:C:X1\n## B\ntext"),
                         [{"heading": "a", "id": ""}, {"heading": "b", "id": ""}])

    def test_a_missing_section_is_refused_and_nothing_is_sent(self):
        self.make()
        self.slack.raw_canvas[NEW_CANVAS] = json.dumps({"markdown": "# 🤖 Status\n## Other\ntext"})
        n = len(self.sent())
        out = self.propose("## Running\nnew", canvas=True, section="Running")
        self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertIn("is not in the canvas", p["why"])
        self.assertEqual(len(self.sent()), n)

    def test_a_section_before_the_canvas_exists_is_refused(self):
        with self.assertRaises(slack_channel.Refused):
            self.propose("## Running", canvas=True, section="Running")


class StateMergeTests(_Posts):
    def test_a_proposal_made_during_a_read_is_kept(self):
        self.slack.messages.append((ANN, ts(100), "hello"))
        real = self.slack.run
        made = []

        def run(queries, prefix):
            if not made:
                made.append(self.propose("made while reading")["id"])
            return real(queries, prefix)
        with mock.patch.object(slack_reader, "run", side_effect=run):
            slack_channel.read_project(self.project, SET_AT + 300)
        self.assertIn(made[0], self.state()["proposals"])
        self.assertEqual(len(self.slack_rows("message")), 1)


if __name__ == "__main__":
    unittest.main()


class SeamTests(unittest.TestCase):
    """own_post and reply_thread take a Slack item, whoever read it (#439: Slack Man)."""

    def state(self):
        return {"ownPosts": ["1795000501.000100"], "ownTexts": [{"w": "build is green", "at": 1795000000.0}],
                "seen": {}, "threads": {}}

    def test_own_post_by_time_and_once_by_words(self):
        st = self.state()
        self.assertTrue(slack_channel.own_post(st, {"kind": "message", "ts": "1795000501.000100",
                                                   "key": "m:1795000501.000100"}, 1.0))
        self.assertIn("m:1795000501.000100", st["seen"])
        self.assertIn("1795000501.000100", st["threads"])
        item = {"kind": "reply", "ts": "1795000600.000100", "text": "🤖 Build is *green*"}
        self.assertFalse(slack_channel.own_post(st, item, 1.0, by_words=False))
        self.assertTrue(slack_channel.own_post(st, item, 1.0))
        self.assertFalse(slack_channel.own_post(st, {**item, "ts": "1795000700.000100"}, 1.0))
        self.assertFalse(slack_channel.own_post(st, {"kind": "comment", "ts": "1795000501.000100"}, 1.0))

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


class ExperimentalOffTests(_Posts):
    """#436 (P482): while Experimental is off the PO proposes nothing, no
    click sends, the page gets no proposal states, and no write runs."""

    def off(self):
        experimental.enabled = lambda: False
        self.addCleanup(setattr, experimental, "enabled", lambda: True)

    def test_propose_and_act_refuse_and_nothing_is_sent(self):
        out = self.propose()
        self.off()
        for call in (self.propose, lambda: self.click(out["id"]), lambda: self.click(out["id"], "discard")):
            with self.assertRaises(slack_channel.Refused) as e:
                call()
            self.assertEqual(str(e.exception), experimental.REFUSAL)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.proposal(out["id"])["state"], "pending")
        self.assertEqual(len(self.slack_rows("proposal")), 1)

    def test_the_page_gets_no_proposal_states(self):
        out = self.propose()
        project = dashboard.find_project("p1")
        self.assertIn(out["id"], slack_channel.proposals_of(project))
        self.off()
        self.assertEqual(slack_channel.proposals_of(project), {})

    def test_a_write_is_refused_at_the_last_door(self):
        self.off()
        with self.assertRaises(slack_reader.ReadError) as e:
            slack_reader.write(slack_reader.Write(slack_reader.SEND, "x 🤖", channel=CHAN), PREFIX)
        self.assertEqual(e.exception.code, slack_reader.OFF)
        self.assertEqual(self.sent(), [])

    def test_switched_off_between_the_click_and_the_send_is_not_sent(self):
        out = self.propose()
        real = slack_channel._project_channel
        calls = []

        def switch(pid):
            calls.append(pid)
            if len(calls) > 1:              # _send, after act's check
                experimental.enabled = lambda: False
            return real(pid)
        self.addCleanup(setattr, experimental, "enabled", lambda: True)
        with mock.patch.object(slack_channel, "_project_channel", side_effect=switch):
            self.click(out["id"])
        p = self.proposal(out["id"])
        self.assertEqual(p["state"], "failed")
        self.assertTrue(p["why"].startswith("Not sent"), p["why"])
        self.assertFalse(p.get("unsure"))
        self.assertEqual(self.sent(), [])
        experimental.enabled = lambda: True
        self.click(out["id"])
        self.assertEqual(self.proposal(out["id"])["state"], "sent")

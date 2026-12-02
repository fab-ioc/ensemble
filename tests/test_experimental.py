"""Experimental features for the people on a list (#436, experimental.py).

* The list: hashes only; the OS user as the system names it, never an
  environment variable; an unknown user is not on it; ``enabled()`` needs
  the list and the switch.
* Slack while off (not on the list, or on it with the switch off): no read,
  no Claude run, no row, no wake; what was queued is kept for when it is on;
  the real ``slack_reader.run`` refuses before it starts anything; a read
  that meets the refusal changes nothing and says nothing; a read that
  succeeds after the switch went off posts nothing, a wake is not typed,
  nor a status line after one that was.
* The hub: the slack-channel endpoint refuses while off; only a person on
  the list may set the switch, and only they see it and the Slack interval;
  a project's channel is hidden while off and back when on.

Every name here is made up: the repo is public."""
from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
import unittest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dashboard  # noqa: E402
import experimental  # noqa: E402
import slack_channel  # noqa: E402
import slack_reader  # noqa: E402
from test_project_settings import Hub  # noqa: E402
import test_slack_channel  # noqa: E402
from test_slack_channel import ANN, CHAN, SET_AT, WS, _World, ts  # noqa: E402


class ListTests(unittest.TestCase):
    def test_the_list_holds_hashes_only(self):
        self.assertTrue(experimental.ALLOWED)
        for h in experimental.ALLOWED:
            self.assertRegex(h, r"^[0-9a-f]{24}$")

    def test_a_name_not_on_the_list_is_not_allowed(self):
        with mock.patch.object(experimental, "os_user", return_value="nobody-made-up"):
            self.assertFalse(experimental.allowed())

    def test_a_name_on_the_list_is_allowed_in_any_case(self):
        with mock.patch.object(experimental, "ALLOWED", frozenset({experimental.name_hash("alice")})), \
                mock.patch.object(experimental, "os_user", return_value="Alice "):
            self.assertTrue(experimental.allowed())

    def test_the_owner_is_the_ceos_users_only(self):
        # #451: the CEO's own users, hashes only; a colleague on the
        # Experimental list is never taken for the CEO.
        self.assertEqual(len(experimental.OWNER), 2)
        for h in experimental.OWNER:
            self.assertRegex(h, r"^[0-9a-f]{24}$")
        self.assertLess(experimental.OWNER, experimental.ALLOWED)
        colleague = experimental.name_hash("bob")
        with mock.patch.object(experimental, "OWNER", frozenset({experimental.name_hash("alice")})), \
                mock.patch.object(experimental, "ALLOWED", frozenset({experimental.name_hash("alice"), colleague})):
            for name, owner in (("Alice ", True), ("bob", False), ("", False)):
                with mock.patch.object(experimental, "os_user", return_value=name):
                    self.assertEqual(experimental.is_owner(), owner, name)
                    self.assertEqual(experimental.allowed(), bool(name), name)

    def test_an_unknown_user_is_not_allowed(self):
        with mock.patch.object(experimental, "ALLOWED", frozenset({experimental.name_hash("")})), \
                mock.patch.object(experimental, "os_user", return_value=""):
            self.assertFalse(experimental.allowed())

    @unittest.skipIf(sys.platform == "win32", "POSIX user lookup")
    def test_the_environment_is_no_back_door(self):
        env = {"USER": "alice", "LOGNAME": "alice", "USERNAME": "alice"}
        with mock.patch.object(experimental, "ALLOWED", frozenset({experimental.name_hash("alice")})), \
                mock.patch.dict(os.environ, env), \
                mock.patch("pwd.getpwuid", return_value=SimpleNamespace(pw_name="bob")):
            self.assertEqual(experimental.os_user(), "bob")
            self.assertFalse(experimental.allowed())

    def test_a_failing_lookup_is_an_unknown_user(self):
        with mock.patch("pwd.getpwuid", side_effect=KeyError("no such uid")):
            self.assertEqual(experimental.os_user(), "")

    def test_enabled_needs_the_list_and_the_switch(self):
        for allowed, settings, want in ((True, {"experimental": True}, True),
                                        (True, {"experimental": False}, False),
                                        (True, {}, False),
                                        (True, {"experimental": "yes"}, False),
                                        (False, {"experimental": True}, False)):
            with mock.patch.object(experimental, "allowed", return_value=allowed), \
                    mock.patch.object(dashboard, "load_settings", return_value=settings):
                self.assertEqual(experimental.enabled(), want, (allowed, settings))

    def test_unreadable_settings_are_off(self):
        with mock.patch.object(dashboard, "load_settings", side_effect=OSError("gone")):
            self.assertFalse(experimental.switched_on())


class SlackOffTests(_World):
    """test_slack_channel's tests run with Slack on; here enabled() is real."""

    def setUp(self):
        super().setUp()
        # The real check, whatever test_slack_channel set for its own tests.
        p = mock.patch.object(experimental, "enabled", test_slack_channel._ENABLED)
        p.start()
        self.addCleanup(p.stop)
        self.allowed = True
        p = mock.patch.object(experimental, "allowed", side_effect=lambda: self.allowed)
        p.start()
        self.addCleanup(p.stop)
        self.slack.messages.append((ANN, ts(100), "made-up news"))

    def queue_outcome(self, at=SET_AT + 300):
        """#434 (P506): only what became of a post of the PO's own is queued."""
        ch = slack_channel.sanitize(self.project["slackChannel"])
        with slack_channel._LOCK:
            st = slack_channel._state_for("p1", ch)
            st["queue"].append({"key": "o:sp-1", "at": at, "kind": "outcome",
                                "author": "your Slack post was not sent (x)", "text": "hello", "link": ""})
            slack_channel._save("p1", st)

    def off_states(self):
        yield "not on the list", False, {"experimental": True}
        yield "switch off", True, {}

    def assert_nothing_happens(self):
        slack_channel.maybe_tick(background=False)
        self.restart()
        self.assertEqual(slack_channel.read_project(self.project, SET_AT + 300), [])
        self.assertEqual(slack_channel.deliver(self.project, SET_AT + 300), [])
        self.assertEqual(self.slack.runs, [])
        self.assertEqual(self.room["messages"], [])
        self.assertEqual(self.sess.typed, [])

    def test_off_reads_runs_posts_and_wakes_nothing(self):
        for why, allowed, settings in self.off_states():
            with self.subTest(why):
                self.allowed, self.settings = allowed, settings
                self.restart()
                self.assert_nothing_happens()

    def test_on_reads_posts_and_wakes_as_before(self):
        self.allowed, self.settings = True, {"experimental": True}
        self.assertEqual(len(slack_channel.read_project(self.project, SET_AT + 300)), 1)
        self.assertEqual(len(self.slack_rows()), 1)
        self.assertEqual(slack_channel.deliver(self.project, SET_AT + 360), [])    # P506: the channel wakes no one
        self.queue_outcome()
        self.assertEqual(len(slack_channel.deliver(self.project, SET_AT + 360)), 1)
        self.assertEqual(len(self.sess.typed), 1)

    def test_what_was_queued_waits_while_off_and_comes_when_on(self):
        self.settings = {"experimental": True}
        slack_channel.read_project(self.project, SET_AT + 300)
        self.queue_outcome()
        self.settings = {}
        self.assertEqual(slack_channel.deliver(self.project, SET_AT + 360), [])
        self.assertEqual(self.sess.typed, [])
        self.assertEqual(len(self.state()["queue"]), 1)
        self.settings = {"experimental": True}
        self.assertEqual(len(slack_channel.deliver(self.project, SET_AT + 420)), 1)
        self.assertTrue(self.sess.typed[0].startswith("[slack] 1 new in #made-up"))

    def test_a_read_that_meets_the_refusal_changes_nothing(self):
        self.settings = {"experimental": True}

        def refuse(queries, prefix):
            self.slack.runs.append(queries)
            raise slack_reader.ReadError(experimental.REFUSAL, slack_reader.OFF, prefix=prefix)
        slack_reader.run.side_effect = refuse
        self.assertEqual(slack_channel.read_project(self.project, SET_AT + 300), [])
        self.assertEqual(len(self.slack.runs), 1)
        self.assertEqual(self.room["messages"], [])
        self.assertNotEqual(slack_channel.status_of(self.project).get("state"), "down")
        st_file = self.dir / "state" / "slack" / "p1.json"
        if st_file.exists():
            self.assertFalse(self.state()["status"]["downNoticed"])

    def test_a_read_that_succeeds_after_the_switch_went_off_posts_nothing(self):
        self.settings = {"experimental": True}
        real = slack_reader.run.side_effect

        def off_while_reading(queries, prefix):
            out = real(queries, prefix)
            self.settings = {}          # switched off while the run was going
            return out
        slack_reader.run.side_effect = off_while_reading
        self.assertEqual(slack_channel.read_project(self.project, SET_AT + 300), [])
        self.assertEqual(len(self.slack.runs), 1)
        self.assertEqual(self.room["messages"], [])
        # On again: the same message is read and posted then, nothing lost.
        slack_reader.run.side_effect = real
        self.settings = {"experimental": True}
        self.assertEqual(len(slack_channel.read_project(self.project, SET_AT + 360)), 1)
        self.assertEqual(len(self.slack_rows()), 1)

    def test_switched_off_after_the_first_row_the_rest_waits_for_on(self):
        self.slack.messages.append((ANN, ts(200), "made-up second news"))
        self.settings = {"experimental": True}
        real = self.post_notice

        def off_after_first(rid, sender, text, meta):
            out = real(rid, sender, text, meta)
            self.settings = {}          # switched off while the first row was posted
            return out
        with mock.patch.object(dashboard.chatroom, "post_notice", side_effect=off_after_first):
            slack_channel.read_project(self.project, SET_AT + 300)
        self.assertEqual(len(self.slack_rows()), 1)
        self.assertEqual(self.state()["queue"], [])         # P506: nothing from the channel is queued
        # On again: the second row comes, the first is not posted twice.
        self.settings = {"experimental": True}
        slack_channel.read_project(self.project, SET_AT + 360)
        self.assertEqual([r["slack"]["text"] for r in self.slack_rows()],
                         ["made-up news", "made-up second news"])

    def test_switched_off_between_two_status_lines_the_second_is_not_posted(self):
        self.settings = {"experimental": True}
        slack_channel.read_project(self.project, SET_AT + 300)         # its thread is watched
        self.slack.init = {"type": "system", "subtype": "init", "tools": [],
                           "mcp_servers": [{"name": "claude.ai Gmail", "status": "connected"}]}
        slack_channel.read_project(self.project, SET_AT + 600)         # cannot be read
        self.assertEqual(len(self.slack_rows("down")), 1)
        # Back, but the thread fails: "read again" then "read in part"; off after the first.
        self.slack.init = None
        self.slack.fail_labels, self.slack.fail_text = {f"thread:{ts(100)}"}, "ratelimited"
        real = self.post_notice

        def off_after_first(rid, sender, text, meta):
            out = real(rid, sender, text, meta)
            self.settings = {}
            return out
        with mock.patch.object(dashboard.chatroom, "post_notice", side_effect=off_after_first):
            slack_channel.read_project(self.project, SET_AT + 2400)
        self.assertEqual(len(self.slack_rows("up")), 1)
        self.assertEqual([r["slack"]["state"] for r in self.slack_rows("down")], ["not_connected"])
        self.assertFalse(self.state()["status"]["downNoticed"])        # said once it is on again

    def test_a_wake_is_not_typed_once_the_switch_went_off(self):
        self.settings = {"experimental": True}
        slack_channel.read_project(self.project, SET_AT + 300)
        self.queue_outcome()
        real = slack_channel._po_state

        def off_while_looking(room_id):
            out = real(room_id)
            self.settings = {}          # switched off while deliver looked at the PO
            return out
        with mock.patch.object(slack_channel, "_po_state", side_effect=off_while_looking):
            self.assertEqual(slack_channel.deliver(self.project, SET_AT + 360), [])
        self.assertEqual(self.sess.typed, [])
        self.assertEqual(len(self.state()["queue"]), 1)


class ReaderDoorTests(unittest.TestCase):
    def test_the_reader_refuses_before_it_starts_anything(self):
        q = slack_reader.Query("c", "channel", {"channel_id": CHAN})
        with mock.patch.object(experimental, "enabled", return_value=False), \
                mock.patch.object(slack_reader.subprocess, "Popen") as popen, \
                mock.patch.object(slack_reader, "_run_once") as once:
            with self.assertRaises(slack_reader.ReadError) as cm:
                slack_reader.run([q], "")
        self.assertEqual(cm.exception.code, slack_reader.OFF)
        popen.assert_not_called()
        once.assert_not_called()


class HubTests(Hub):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(dashboard, "SETTINGS_FILE", Path(self.tmp.name) / "state" / "settings.json")
        p.start()
        self.addCleanup(p.stop)
        self.allowed = False
        p = mock.patch.object(experimental, "allowed", side_effect=lambda: self.allowed)
        p.start()
        self.addCleanup(p.stop)

    def req(self, method, path, body=None):
        if method != "PUT":
            st, _, raw = self.call(method, path, body)
            return st, json.loads(raw or b"{}")
        raw = json.dumps(body).encode()
        h = dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version = path, method, "HTTP/1.1"
        h.requestline = f"{method} {path} HTTP/1.1"
        h.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/json",
                     "Host": "127.0.0.1:8798", "Sec-Fetch-Site": "same-origin",
                     "Cookie": f"ensemble_ui_8798={dashboard._UI_KEY}"}

        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        h.client_address = ("127.0.0.1", 50000)
        h.server = SimpleNamespace(server_address=("127.0.0.1", 8798))
        h.log_message = lambda *a: None
        h._page_refusal = lambda: "" if self.page else "Only the dashboard page can do this."
        h.do_PUT()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b" ", 2)[1]), json.loads(payload or b"{}")

    def set_channel(self):
        return self.req("POST", "/api/projects/slack-channel",
                        {"projectId": self.ed, "channel": f"https://{WS}/archives/{CHAN}"})

    def group(self):
        return next(g for g in dashboard.build_projects()["projects"] if g["id"] == self.ed)

    def test_the_channel_endpoint_refuses_while_off(self):
        for allowed, on in ((False, True), (True, False)):
            with self.subTest(allowed=allowed, on=on):
                self.allowed = allowed
                dashboard.save_settings({"experimental": on})
                st, body = self.set_channel()
                self.assertEqual((st, body["error"]), (403, "experimental_off"))
                self.assertNotIn("slackChannel", dashboard.find_project(self.ed))
        self.allowed = True
        dashboard.save_settings({"experimental": True})
        st, body = self.set_channel()
        self.assertEqual(st, 200, body)
        self.assertEqual(dashboard.find_project(self.ed)["slackChannel"]["id"], CHAN)

    def test_the_brake_resume_refuses_while_off(self):
        # #434: the owner's Resume on the loop brake's row.
        for allowed, on in ((False, True), (True, False)):
            with self.subTest(allowed=allowed, on=on):
                self.allowed = allowed
                dashboard.save_settings({"experimental": on})
                with mock.patch.object(dashboard.slack_channel, "resume") as resume:
                    st, body = self.req("POST", "/api/slack/resume", {"projectId": self.ed})
                self.assertEqual((st, body["error"]), (403, "experimental_off"))
                resume.assert_not_called()

    def test_share_is_page_only_and_refuses_while_off(self):
        # #434 (P506): the owner's Share to Slack.
        body = {"projectId": self.ed, "messageId": "m1"}
        for allowed, on, page, err in ((False, True, True, "experimental_off"), (True, False, True, "experimental_off"),
                                       (True, True, False, "page_only")):
            with self.subTest(allowed=allowed, on=on, page=page):
                self.allowed, self.page = allowed, page
                dashboard.save_settings({"experimental": on})
                with mock.patch.object(dashboard.slack_channel, "share") as share:
                    st, out = self.req("POST", "/api/slack/share", body)
                self.assertEqual((st, out["error"]), (403, err))
                share.assert_not_called()
        self.allowed, self.page = True, True
        dashboard.save_settings({"experimental": True})
        with mock.patch.object(dashboard.slack_channel, "share", return_value={"id": "sp-1", "kind": "post"}) as share:
            st, out = self.req("POST", "/api/slack/share", body)
        self.assertEqual((st, out), (200, {"ok": True, "post": "sp-1", "kind": "post"}))
        share.assert_called_once_with(self.ed, "m1", "", "")
        with mock.patch.object(dashboard.slack_channel, "share", side_effect=slack_channel.Refused("no.")):
            st, out = self.req("POST", "/api/slack/share", {"projectId": self.ed, "path": "a.md", "note": "n"})
        self.assertEqual((st, out["error"], out["message"]), (400, "refused", "no."))
        # P508: a reply on a shared row, and a comment from the file view.
        with mock.patch.object(dashboard.slack_channel, "reply", return_value={"id": "sp-2", "kind": "reply"}) as rp:
            st, out = self.req("POST", "/api/slack/share", {"projectId": self.ed, "replyTo": "m7", "text": "ok"})
        self.assertEqual((st, out["kind"]), (200, "reply"))
        rp.assert_called_once_with(self.ed, "m7", "ok")
        with mock.patch.object(dashboard.slack_channel, "comment", return_value={"id": "sp-3", "kind": "reply"}) as cm:
            st, out = self.req("POST", "/api/slack/share", {"projectId": self.ed, "path": "/d/a.md", "line": "L",
                                                            "text": "why?"})
        self.assertEqual(st, 200)
        cm.assert_called_once_with(self.ed, "/d/a.md", "L", "why?")
        self.page = False
        with mock.patch.object(dashboard.slack_channel, "reply") as rp:
            st, out = self.req("POST", "/api/slack/share", {"projectId": self.ed, "replyTo": "m7", "text": "ok"})
        self.assertEqual((st, out["error"]), (403, "page_only"))
        rp.assert_not_called()

    def test_the_join_card_is_the_pages_own_read(self):
        # #459 merge check: GET /api/slack/join-card, page-only like the join POSTs.
        self.allowed = True
        dashboard.save_settings({"experimental": True})
        path = f"/api/slack/join-card?projectId={self.ed}&req=r0123456789"
        with mock.patch.object(dashboard.slack_join, "card", return_value={"req": "r0123456789"}) as card:
            with mock.patch.object(dashboard.Handler, "_page_read_ok", return_value=False):
                st, out = self.req("GET", path)
            self.assertEqual((st, out["error"]), (403, "page_only"))
            card.assert_not_called()
            with mock.patch.object(dashboard.Handler, "_page_read_ok", return_value=True):
                st, out = self.req("GET", path)
            self.assertEqual((st, out), (200, {"card": {"req": "r0123456789"}}))

    def test_only_a_person_on_the_list_may_set_the_switch(self):
        st, body = self.req("PUT", "/api/settings", {"experimental": True})
        self.assertEqual(st, 403, body)
        self.assertFalse(dashboard.load_settings()["experimental"])
        self.allowed, self.page = True, False
        st, _ = self.req("PUT", "/api/settings", {"experimental": True})
        self.assertEqual(st, 403)
        self.page = True
        st, body = self.req("PUT", "/api/settings", {"experimental": True})
        self.assertEqual(st, 200, body)
        self.assertTrue(body["experimentalOn"])
        self.assertTrue(dashboard.load_settings()["experimental"])

    def test_a_person_not_on_the_list_sees_neither_the_switch_nor_the_interval(self):
        dashboard.save_settings({"experimental": True})
        st, body = self.req("GET", "/api/settings")
        self.assertEqual(st, 200)
        self.assertFalse(body["experimentalAllowed"])
        self.assertFalse(body["experimentalOn"])
        self.assertNotIn("experimental", body)
        self.assertNotIn("slackPollMin", body)
        self.allowed = True
        _, body = self.req("GET", "/api/settings")
        self.assertTrue(body["experimentalAllowed"] and body["experimentalOn"])
        self.assertIn("slackPollMin", body)

    def test_a_channel_is_hidden_while_off_and_back_when_on(self):
        self.allowed = True
        dashboard.save_settings({"experimental": True})
        self.assertEqual(self.set_channel()[0], 200)
        self.assertEqual(self.group()["slackChannel"]["id"], CHAN)
        dashboard.save_settings({"experimental": False})
        self.assertNotIn("slackChannel", self.group())
        self.assertEqual(self.meta(self.ed)["slackChannel"]["id"], CHAN)      # kept
        dashboard.save_settings({"experimental": True})
        self.assertEqual(self.group()["slackChannel"]["id"], CHAN)


if __name__ == "__main__":
    unittest.main()

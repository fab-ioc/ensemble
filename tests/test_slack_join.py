"""Join a collaboration (#459): a hub asks through the channel alone, a hub
already in lets it in (or declines), and the joining hub sets the project up
from what arrived. Three hubs on one fake channel: Linux and Windows are in
(each with its own copy of project p1), Mac asks to join (it has no project).

Every id, name and text here is made up: the repo is public."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import threading
import time
import unittest
from unittest import mock

import dashboard
import experimental
import inbox
import slack_channel
import slack_join
import slack_reader
from tests.test_slack_channel import CHAN, SET_AT, WS, router_read
import tests.test_slack_posts as tsp

_ENABLED = experimental.enabled
LINK = f"https://{WS}/archives/{CHAN}"
SAM = ("U000TEST05", "Sam Example")        # the third hub's person (P515)


def setUpModule():
    experimental.enabled = lambda: True


def tearDownModule():
    experimental.enabled = _ENABLED


class JoinTests(tsp.TwoHubTests):
    def setUp(self):
        super().setUp()
        d = self.dir / "h3333cccc"
        (d / "home" / "Documents").mkdir(parents=True)
        self.hubs["Windows hub"] = {
            "settings": {"hubId": "h3333cccc"}, "person": SAM, "machine": "Windows",
            "state": d / "state", "home": d / "home",
            "sess": type(self.sess)(),
            "room": {"id": "room-po", "messages": [], "participants": self.room["participants"]}}
        base = dict(self.project)
        for name, h in self.hubs.items():
            h["projects"] = [] if name == "Mac hub" else [dict(base, slackChannel=dict(base["slackChannel"]))]
        for name, fn in (("make_joined_project", self.make_joined),
                         ("_set_project_metas", self.set_metas)):
            p = mock.patch.object(dashboard, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)
        self.made = []

    # -- the world --------------------------------------------------------

    def use(self, name):
        self.projects = self.hubs[name]["projects"]
        if self.projects and self.projects[0]["id"] == "p1":
            self.project = self.projects[0]
        super().use(name)

    def make_joined(self, name):
        self.made.append(name)
        self.projects.append({"id": "pj", "name": name, "poRoomId": "room-po", "kind": "documents"})
        return "pj"

    def set_metas(self, pid, metas):
        p = next(x for x in self.projects if x["id"] == pid)
        for k, v in metas.items():
            if v is None:
                p.pop(k, None)
            else:
                p[k] = v
        return True, ""

    def doc(self, hub, rel, text):
        f = self.hubs[hub]["home"] / "Documents" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)

    def ask(self):
        self.use("Mac hub")
        v = slack_join.request(LINK, now=self.clock, background=False)
        self.assertEqual(v["state"], "waiting", v)
        return v

    def member_reads(self, name):
        self.use(name)
        self.clock += 120
        router_read(self.project, self.clock, self.slack)
        with slack_channel._LOCK:
            return slack_channel._load("p1").get("joinReqs") or {}

    def joiner_reads(self):
        self.use("Mac hub")
        self.clock += 3600
        return slack_join.read_joins(self.clock)

    def let_in(self, name, skip=()):
        self.use(name)
        [req] = [r for r in slack_join.inbox_rows()]
        out = slack_join.answer("p1", req["req"], "letin", skip, now=self.clock, background=False)
        self.assertEqual(out, {"state": "answering"})
        return req

    def controls(self):
        """Every control post in the channel, top level and in threads: (verb, data)."""
        out = []
        for _, _, text in self.slack.messages:
            out.append(slack_join.control_of(slack_channel._split_hub_line(text)[1]))
        for _, replies in self.slack.threads.values():
            for _, _, text in replies:
                out.append(slack_join.control_of(slack_channel._split_hub_line(text)[1]))
        return [c for c in out if c]

    # -- the tests --------------------------------------------------------

    def test_the_request_is_one_control_post_and_no_row(self):
        self.ask()
        [(who, _, text)] = self.slack.messages
        self.assertTrue(text.startswith("🤖 Mac hub · joining PO · h2222bbbb\n⇄ ensemble join "), text)
        [(verb, data)] = self.controls()
        self.assertEqual(verb, "join")
        self.assertEqual(list(data), ["req"])
        self.assertEqual([j["state"] for j in slack_join.joins()], ["waiting"])
        reqs = self.member_reads("Linux hub")
        [jr] = reqs.values()
        self.assertEqual((jr["state"], jr["name"], jr["hub"]), ("open", "Dana Example", "Mac hub"))
        self.assertEqual(self.slack_rows(), [])              # never shown as a shared row
        [row] = slack_join.inbox_rows()
        self.assertEqual((row["project"], row["hub"], row["roomId"]), ("Made-up", "Mac hub", "room-po"))
        self.assertEqual(self.sess.typed, [])                # no PO is woken
        # Asked twice, or on a channel a project here already has: refused.
        self.use("Mac hub")
        with self.assertRaises(slack_channel.Refused):
            slack_join.request(LINK, now=self.clock, background=False)
        self.use("Linux hub")
        with self.assertRaises(slack_channel.Refused):
            slack_join.request(LINK, now=self.clock, background=False)

    def test_let_in_sends_what_the_card_ticks_and_the_joiner_sets_the_project_up(self):
        self.doc("Linux hub", "Plan.md", "# Plan\n\nShip Friday.\n")
        self.doc("Linux hub", "notes/Risks.md", "# Risks\n\nNone.\n")
        self.doc("Linux hub", "Private.md", "# Private\n")
        self.doc("Linux hub", "mock.png", "not text")
        self.doc("Linux hub", "Shared/mac-hub/theirs.md", "# Theirs\n")
        self.ask()
        self.member_reads("Linux hub")
        [jr] = slack_join.inbox_rows()
        card = slack_join.card("p1", jr["req"])
        self.assertEqual([d["path"] for d in card["docs"]], ["Plan.md", "Private.md", "notes/Risks.md"])
        self.assertEqual(card["stays"], ["mock.png"])         # Shared/ is not even listed
        self.let_in("Linux hub", skip=["Private.md"])
        [(_, _), (verb, data)] = self.controls()
        self.assertEqual(verb, "letin")
        self.assertEqual(sorted(d["path"] for d in data["docs"]), ["Plan.md", "notes/Risks.md"])
        self.assertEqual(data["stays"], ["mock.png"])
        self.assertEqual(data["to"], "h2222bbbb")
        self.assertEqual(data["project"], {"name": "Made-up", "colour": "", "code": ""})
        wire = json.dumps(data) + "".join(json.dumps(v) for v in self.slack.raw_canvas.values())
        for never in (str(self.dir), "room-po", "claude", "Private"):
            self.assertNotIn(never, wire)
        [mine] = self.slack_rows("joinAnswer")
        self.assertEqual(mine["slack"]["verdict"], "letin")
        self.assertTrue(mine["slack"]["mine"])
        self.assertEqual(slack_join.inbox_rows(), [])        # the card closed
        self.assertEqual(slack_channel.status_of(self.project)["peers"],
                         [{"name": "Dana Example", "hub": "Mac hub", "label": "Dana Example"}])
        with self.assertRaises(slack_channel.Refused):
            slack_join.answer("p1", jr["req"], "decline", now=self.clock, background=False)
        # The joiner reads its answer and sets the project up.
        self.assertEqual(len(self.joiner_reads()), 1)
        self.assertEqual(self.made, ["Made-up"])
        pj = self.projects[0]
        self.assertEqual(pj["slackChannel"]["id"], CHAN)
        mac_docs = self.hubs["Mac hub"]["home"] / "Documents"
        self.assertEqual((mac_docs / "Plan.md").read_text(), "# Plan\n\nShip Friday.\n")
        self.assertEqual((mac_docs / "notes" / "Risks.md").read_text(), "# Risks\n\nNone.\n")
        self.assertFalse((mac_docs / "Private.md").exists())
        [row] = self.slack_rows("joined")
        self.assertEqual(row["slack"]["author"], "Owner Example")
        self.assertEqual(row["slack"]["who"], "Owner Example")             # P515: let in by its person
        self.assertTrue(row["text"].startswith("**Owner Example** let you in: You are in Made-up."), row["text"])
        self.assertEqual(row["slack"]["hub"]["name"], "Linux hub")
        self.assertEqual(sorted(row["slack"]["docs"]), ["Plan.md", "notes/Risks.md"])
        self.assertIn("1 file stay", row["slack"]["text"])
        self.assertEqual(slack_join.joins(), [])             # shown as its project now
        self.assertEqual(slack_channel.status_of(pj)["peers"],
                         [{"name": "Owner Example", "hub": "Linux hub", "label": "Owner Example"}])
        self.assertEqual(self.sess.typed, [])
        # Read again: nothing set up twice.
        self.assertEqual(self.joiner_reads(), [])
        self.assertEqual(self.made, ["Made-up"])

    def test_the_first_answer_counts_and_the_other_hubs_card_closes(self):
        self.ask()
        self.member_reads("Linux hub")
        self.member_reads("Windows hub")
        self.assertEqual(len(slack_join.inbox_rows()), 1)
        req = self.let_in("Windows hub")
        reqs = self.member_reads("Linux hub")
        self.assertEqual(reqs[req["req"]]["state"], "answered")
        self.assertEqual(reqs[req["req"]]["answer"]["hub"], "Windows hub")
        self.assertEqual(slack_join.inbox_rows(), [])
        [row] = self.slack_rows("joinAnswer")
        self.assertEqual(row["text"], "**Sam Example** let Dana Example in")
        self.assertEqual((row["slack"]["who"], row["slack"]["toWho"]), ("Sam Example", "Dana Example"))
        self.assertEqual([p["label"] for p in slack_channel.status_of(self.project)["peers"]], ["Dana Example"])
        # The Windows hub sent its members: the joiner knows both hubs.
        self.joiner_reads()
        hubs = sorted(p["hub"] for p in slack_channel.status_of(self.projects[0])["peers"])
        self.assertEqual(hubs, ["Windows hub"])     # Linux had not posted to Windows yet: known later by hello

    def test_decline_and_ask_again(self):
        self.ask()
        self.member_reads("Linux hub")
        [jr] = slack_join.inbox_rows()
        slack_join.answer("p1", jr["req"], "decline", now=self.clock, background=False)
        [(_, _), (verb, data)] = self.controls()
        self.assertEqual(verb, "decline")
        self.assertNotIn("docs", data)
        self.assertNotIn("project", data)
        self.assertEqual(self.joiner_reads(), [slack_join.joins()[0]["id"]])
        [j] = slack_join.joins()
        self.assertEqual((j["state"], j["answer"]["hub"]), ("declined", "Linux hub"))
        self.assertEqual(self.made, [])
        again = slack_join.again(j["id"], now=self.clock, background=False)
        self.assertEqual(again["state"], "waiting")
        self.assertEqual([x["id"] for x in slack_join.joins()], [again["id"]])

    def test_cancel_withdraws_the_card(self):
        v = self.ask()
        self.member_reads("Linux hub")
        self.use("Mac hub")
        self.assertEqual(slack_join.cancel(v["id"], background=False)["state"], "removed")
        self.assertEqual(slack_join.joins(), [])
        reqs = self.member_reads("Linux hub")
        self.assertEqual([r["state"] for r in reqs.values()], ["withdrawn"])
        self.assertEqual(slack_join.inbox_rows(), [])

    def test_cancel_while_the_request_is_being_sent_takes_it_back(self):
        # #459 review 1: Cancel lands between the record and its post.
        self.use("Mac hub")
        real, seen = slack_join._write, []

        def write(*a, **k):
            if not seen:
                with slack_join._JLOCK:
                    [jid] = slack_join._jload()["joins"]
                seen.append(slack_join.cancel(jid, background=False))
            return real(*a, **k)
        with mock.patch.object(slack_join, "_write", side_effect=write):
            slack_join.request(LINK, now=self.clock, background=False)
        self.assertEqual(seen, [{"id": seen[0]["id"], "state": "removed"}])
        self.assertEqual(slack_join.joins(), [])
        self.assertEqual([v for v, _ in self.controls()], ["join", "cancel"])
        self.member_reads("Linux hub")                       # the request; its thread on the next read
        reqs = self.member_reads("Linux hub")
        self.assertEqual([r["state"] for r in reqs.values()], ["withdrawn"])
        self.assertEqual(slack_join.inbox_rows(), [])
        # Asking again on the channel is allowed at once.
        self.use("Mac hub")
        self.assertEqual(slack_join.request(LINK, now=self.clock, background=False)["state"], "waiting")

    def test_another_slack_person_cannot_post_as_a_hub_seen_before(self):
        # #459 review 1: the requester's hub is bound to the Slack person who
        # posted the request; someone else writing its line cannot cancel it,
        # and another hub cannot cancel a request that is not its own.
        self.ask()
        [req] = self.member_reads("Linux hub")
        [(_, join_ts, _)] = self.slack.messages
        joiner = slack_channel._split_hub_line(self.slack.messages[0][2])[0]
        cancel = slack_join.control_line("cancel", {"req": req})
        forged = [(tsp.ANN, f"{SET_AT + 900:.6f}", f"\U0001f916 Mac hub \u00b7 joining PO \u00b7 {joiner['id']}\n{cancel}"),
                  (tsp.ME, f"{SET_AT + 901:.6f}", f"\U0001f916 Win hub \u00b7 joining PO \u00b7 h9999eeee\n{cancel}")]
        parent = self.slack.messages[0]
        _, replies = self.slack.threads.get((CHAN, join_ts), (parent, []))
        self.slack.threads[(CHAN, join_ts)] = (parent, replies + forged)
        self.member_reads("Linux hub")
        reqs = self.member_reads("Linux hub")
        self.assertEqual([r["state"] for r in reqs.values()], ["open"])
        # A post with no Slack person behind it is no control at all.
        st, it, fh = {"peers": {}}, {"authorId": "", "kind": "message", "ts": "1.0", "author": "x"}, \
            {"id": "h7777dddd", "hub": "Nobody hub", "text": slack_join.control_line("hello", {})}
        after = []
        self.assertTrue(slack_join.on_control(self.project, {}, st, it, fh, self.clock, after))
        self.assertEqual((st["peers"], after), ({}, []))
        [row] = slack_join.inbox_rows()
        self.assertEqual(row["hub"], "Mac hub")

    # -- #459 merge check ---------------------------------------------------

    def answer_in_join(self, verb, data, hub=tsp.HUB):
        """A reply in the latest join request's thread, as a hub writes it."""
        parent = self.slack.messages[-1]
        _, replies = self.slack.threads.get((CHAN, parent[1]), (parent, []))
        t = f"{SET_AT + 950 + len(self.slack.messages) + len(replies):.6f}"
        self.slack.threads[(CHAN, parent[1])] = (parent, replies + [(tsp.ME, t,
                                                 f"{hub}\n{slack_join.control_line(verb, data)}")])

    def test_a_set_up_that_stops_is_never_tried_again(self):
        # (1) It raises once the project is made: one project, the request failed, no second one.
        self.ask()
        self.member_reads("Linux hub")
        self.let_in("Linux hub")
        with mock.patch.object(dashboard, "_set_project_metas", side_effect=RuntimeError("disk full")):
            self.assertEqual(len(self.joiner_reads()), 1)
        self.assertEqual(self.made, ["Made-up"])
        [j] = slack_join.joins()
        self.assertEqual(j["state"], "failed")
        self.assertIn("Not set up", j["why"])
        self.joiner_reads()
        self.joiner_reads()
        self.assertEqual(self.made, ["Made-up"])

    def test_a_set_up_stops_when_its_project_id_cannot_be_written(self):
        # (1) The request's save fails right after the project is made: the
        # set-up stops there, and no later poll makes another one.
        self.ask()
        self.member_reads("Linux hub")
        self.let_in("Linux hub")
        real = slack_join._jsave

        def jsave(d):
            if any(r.get("projectId") for r in d["joins"].values()):
                return False
            return real(d)
        with mock.patch.object(slack_join, "_jsave", side_effect=jsave):
            self.joiner_reads()
            self.joiner_reads()
        self.joiner_reads()
        self.assertEqual(self.made, ["Made-up"])
        self.assertEqual(self.projects[0].get("slackChannel"), None)     # stopped before anything else

    def test_a_crafted_let_in_is_refused_cleanly(self):
        # (2) Wrong types or a NUL in a path: nothing is made, the request says why.
        bad = [{"docs": "Plan.md"}, {"docs": [{"id": "FAAAAAAAAA", "path": "a\x00.md"}]},
               {"docs": [{"id": 7, "path": "a.md"}]}, {"members": ["h1111aaaa"]},
               {"members": [{"id": "h3333cccc", "name": 5}]}, {"stays": [1]}, {"stays": "x"},
               {"project": "Made-up"}, {"project": {"name": ["x"]}}]
        for extra in bad:
            with self.subTest(extra=extra):
                self.ask()
                self.answer_in_join("letin", {"req": self.last_req(), "to": "h2222bbbb", **extra})
                self.assertEqual(len(self.joiner_reads()), 1)
                [j] = [x for x in slack_join.joins() if x["state"] == "failed"]
                self.assertIn("could not be read", j["why"])
                self.assertEqual(self.made, [])
                slack_join.cancel(j["id"], background=False)

    def last_req(self):
        return slack_join.control_of(slack_channel._split_hub_line(self.slack.messages[-1][2])[1])[1]["req"]

    def test_a_let_in_with_many_documents_is_read_and_never_a_row(self):
        # (3) Past 8000 characters of data (and past a row's 4000): still a control post.
        for i in range(40):
            self.doc("Linux hub", f"chapter-{i:02d}-" + "x" * 150 + ".md", f"# {i}\n")
        self.ask()
        self.member_reads("Linux hub")
        self.member_reads("Windows hub")
        self.let_in("Linux hub")
        letin = [t for _, replies in self.slack.threads.values() for _, _, t in replies]
        self.assertGreater(max(len(t) for t in letin), 8000)
        reqs = self.member_reads("Windows hub")
        self.assertEqual([r["state"] for r in reqs.values()], ["answered"])
        self.assertEqual([r for r in self.slack_rows() if r["slack"].get("kind") not in ("joinAnswer",)], [])
        self.joiner_reads()
        self.assertEqual(self.made, ["Made-up"])
        self.assertEqual(len(list((self.hubs["Mac hub"]["home"] / "Documents").glob("chapter-*.md"))), 40)
        # A control post cut short or broken is dropped, never a row.
        self.use("Windows hub")
        cut = f"{tsp.HUB}\n" + slack_join.control_line("letin", {"req": "r0123456789"})[:-6] + "!!"
        self.slack.messages.append((tsp.ME, f"{SET_AT + 990:.6f}", cut))
        self.member_reads("Windows hub")
        self.assertEqual([r for r in self.slack_rows() if r["slack"].get("kind") not in ("joinAnswer",)], [])

    def test_hellos_count_in_the_hours_posts(self):
        # (4) With the hour's 30 posts used, no hello and no hello back.
        self.use("Linux hub")
        ch = slack_channel.sanitize(self.project["slackChannel"])
        with slack_channel._LOCK:
            st = slack_channel._state_for("p1", ch)
            st["sentLog"] = [time.time()] * slack_channel.BRAKE_POSTS
            slack_channel._save("p1", st)
        slack_join.hello("p1", background=False)
        self.assertEqual(self.controls(), [])
        self.use("Windows hub")
        slack_join.hello("p1", background=False)
        self.member_reads("Linux hub")
        self.assertEqual([v for v, _ in self.controls()], ["hello"])     # no hello back
        self.use("Windows hub")
        with slack_channel._LOCK:
            n = len(slack_channel._state_for("p1", ch)["sentLog"])
        self.assertEqual(n, 1)                                            # the hello counted

    def test_the_inbox_reads_requests_without_the_channel_lock(self):
        # (5) A long channel read holds the lock: the Inbox does not wait for it.
        self.ask()
        self.member_reads("Linux hub")
        out = []
        with slack_channel._LOCK:
            t = threading.Thread(target=lambda: out.append(slack_join.inbox_rows()), daemon=True)
            t.start()
            t.join(5)
        self.assertEqual(len(out[0]), 1)

    def test_a_bad_left_time_never_stops_the_project_list(self):
        # (6)
        for v in ({"at": "soon"}, {"at": [1]}, {"at": "nan"}, {"at": "inf"}, "x", None):
            with self.subTest(v=v):
                self.assertIsNone(dashboard.slack_left_of({"slackLeft": v}))
        self.assertEqual(dashboard.slack_left_of({"slackLeft": {"at": "5", "name": "Sam"}}), {"at": 5.0, "name": "Sam"})

    def test_both_sides_greet_once_and_never_loop(self):
        self.use("Linux hub")
        slack_join.hello("p1", background=False)
        self.member_reads("Windows hub")           # hello: a hello back
        self.member_reads("Linux hub")             # hello back: no answer
        self.member_reads("Windows hub")
        verbs = [v for v, _ in self.controls()]
        self.assertEqual(verbs, ["hello", "hello-back"])
        self.assertEqual(slack_channel.status_of(self.project)["peers"],
                         [{"name": "Owner Example", "hub": "Linux hub", "label": "Owner Example"}])
        self.use("Linux hub")
        self.assertEqual(slack_channel.status_of(self.project)["peers"],
                         [{"name": "Sam Example", "hub": "Windows hub", "label": "Sam Example"}])
        self.assertEqual(self.slack_rows(), [])

    def test_leave_tells_the_others_and_keeps_the_copy(self):
        self.use("Linux hub")
        slack_join.hello("p1", background=False)
        self.member_reads("Windows hub")
        self.use("Windows hub")
        out = slack_join.leave("p1", now=self.clock, background=False)
        self.assertTrue(out["left"])
        self.assertNotIn("slackChannel", self.project)
        self.assertEqual(self.project["slackLeft"]["at"], self.clock)
        [mine] = self.slack_rows("left")
        self.assertTrue(mine["slack"]["mine"])
        self.member_reads("Linux hub")
        [row] = self.slack_rows("left")
        self.assertEqual(row["text"], "**Sam Example** left the collaboration")
        self.assertEqual(slack_channel.status_of(self.project)["peers"], [])

    def test_one_person_joining_from_a_second_hub_is_told_apart_by_the_machine(self):
        """P515: the same person, already in on Linux, joins from a Mac: the
        card, the rows and Connected with add the machine; another person's
        hub stays the name alone."""
        self.hubs["Mac hub"]["person"] = tsp.ME
        self.use("Linux hub")
        slack_join.hello("p1", background=False)
        self.member_reads("Linux hub")                  # its own hello back: its person is known
        self.ask()
        self.member_reads("Linux hub")
        [row] = slack_join.inbox_rows()
        self.assertEqual(row["who"], "Owner Example · Mac")
        self.assertEqual(slack_join.card("p1", row["req"])["who"], "Owner Example · Mac")
        self.let_in("Linux hub")
        [mine] = self.slack_rows("joinAnswer")
        self.assertEqual(mine["text"].split(":")[0], "**You** let Owner Example · Mac in")
        self.assertEqual(mine["slack"]["toWho"], "Owner Example · Mac")
        self.assertEqual([p["label"] for p in slack_channel.status_of(self.project)["peers"]], ["Owner Example · Mac"])
        self.joiner_reads()
        pj = self.projects[0]
        [row] = self.slack_rows("joined")
        self.assertEqual(row["slack"]["who"], "Owner Example · Linux")
        self.assertTrue(row["text"].startswith("**Owner Example · Linux** let you in: "), row["text"])
        self.assertEqual(slack_channel.status_of(pj)["peers"],
                         [{"name": "Owner Example", "hub": "Linux hub", "label": "Owner Example · Linux"}])
        # Sam, on the Windows hub, sees one hub of Sam's and two of Owner Example's.
        self.member_reads("Windows hub")
        self.use("Windows hub")
        slack_join.hello("p1", background=False)
        self.member_reads("Linux hub")
        self.joiner_reads()
        self.member_reads("Mac hub")
        self.member_reads("Windows hub")
        labels = sorted(p["label"] for p in slack_channel.status_of(self.project)["peers"])
        self.assertEqual(labels, ["Owner Example · Linux", "Owner Example · Mac"])
        self.use("Linux hub")
        labels = sorted(p["label"] for p in slack_channel.status_of(self.project)["peers"])
        self.assertEqual(labels, ["Owner Example · Mac", "Sam Example"])

    def test_the_inbox_shows_one_join_row(self):
        self.ask()
        self.member_reads("Linux hub")
        rooms = [{"id": "room-po"}]
        with mock.patch.object(inbox, "_context", return_value=(
                rooms, {"room-po"}, lambda s: {"roomId": s["id"], "projectId": "p1", "project": "Made-up"})), \
                mock.patch.object(inbox, "_decisions", return_value=([], False)), \
                mock.patch.object(inbox, "_task_states", return_value=lambda *a: ("", "")):
            rows = [r for r in inbox._build_all(now=self.clock)["rows"] if r["kind"] == "join"]
        [r] = rows
        self.assertEqual(r["line"], "Dana Example asks to join Made-up")      # P515: the person, no hub name
        self.assertEqual(r["join"]["projectId"], "p1")

    def test_nothing_while_experimental_is_off(self):
        self.ask()
        self.member_reads("Linux hub")
        with mock.patch.object(experimental, "enabled", return_value=False):
            self.assertEqual(slack_join.inbox_rows(), [])
            self.use("Mac hub")
            self.assertEqual(slack_join.joins(), [])
            self.assertEqual(slack_join.read_joins(self.clock + 9999), [])
            with self.assertRaises(slack_channel.Refused):
                slack_join.request("#other C000TEST77", now=self.clock, background=False)


# The two-hub world is borrowed, not its tests.
for _n in dir(tsp.TwoHubTests):
    if _n.startswith("test_") and _n not in JoinTests.__dict__:
        setattr(JoinTests, _n, None)


if __name__ == "__main__":
    unittest.main()

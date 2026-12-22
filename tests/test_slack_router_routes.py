"""#9 (P42-P46): Slack Router fixes. The message is only the message (no
context block), the PO's text is readable, a pasted-table rule that drops no
prose, the own-message search gets a second try, a first switch-on hands off
only new messages, every routed message has a route id that ties its route
log lines to its hand-off, and a PO can reroute one message by that id.

Slack answers go through the real ``slack_reader.read_stream`` (the
test_slack_router_reach harness); all names and ids are made up. The two
small-talk texts have the shape of two real messages that were dropped."""

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import slack_reader  # noqa: E402
from test_slack_router_reach import (GROUP, ME, NOW, PREFIX, Ctx, results, router, routes,  # noqa: E402
                                     state_of, stream, thread)

ROUTING = ("| Match | Initiative |\n| --- | --- |\n| released | Initiative One |\n"
           "| hedging | Initiative Two |\n")
CONTEXT = ("Context before: \n- From: Bob Example <bob@example.com> (ID: U0BOB0001) \n"
           "  Message_ts: 1799990000.000100\n  > the hedging PR https://github.com/acme/hedging/pull/1\n")


# ---------- texts for fix 4: small talk is only small talk ----------

PROSE = ("> We agreed on the direction, but nothing is final yet. As I understand it we keep the current state "
         "setup if it can carry the new needs, or else change it as little as we can. At the same time we look for a "
         "longer-term, more general way that could be used outside this service too. From the platform side we "
         "could look at how another cluster product takes its snapshots, so we can think about adding that to our "
         "own library (as an idea, not to adopt that product itself).\n>\n"
         "> <@U0BOB0001|Bob> feel free to correct me if that is not right")
LINKS = ("> <https://github.com/acme/pricer/pull/15054/changes|github.com/acme/pricer/pull/15054/changes>\n"
         "> <https://github.com/acme/data-dags/pull/13959/changes|github.com/acme/data-dags/pull/13959/changes>\n"
         "> <https://github.com/acme/data_dbt/pull/23478|github.com/acme/data_dbt/pull/23478>")


# ---------- helpers for fix 6: a garbled own-message search ----------

def _own_queries():
    return [slack_reader.Query(f"discover:search:{ME}", "search", {"query": f"from:<@{ME}> after:2027-01-14"}),
            slack_reader.Query("discover:search:dms", "search", {"query": "is:dm after:2027-01-14"})]


def _garbled(queries):
    bad = [slack_reader.Query(queries[0].label, "search", {"query": f"from:<@{ME}> in:#general"})] + queries[1:]
    return stream(bad, lambda q: results())


# ---------- helpers for fix 9: rerouting one message ----------

def _routed_in_a_thread(tmp_path):
    root = "1800000000.000100"
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                      "expiresAt": NOW + 86400}]}, ROUTING)
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "released the pricer, <@U0BOB0001|bob> please check", "uid": "U0ANN0001"})
    out = router.check(ctx)
    return out, router.route_id("C0CHANNEL1", root), root


def _route_line(tmp_path, rid, **fields):
    line = {"routeId": rid, "ts": "1800000000.000300", "channel": "C0CHANNEL1", "who": "Ann Example",
            "where": "#project-chat", "kind": "info", "initiative": "Initiative One",
            "projectId": "initiative-one", **fields}
    with (tmp_path / "routes.jsonl").open("a") as f:
        f.write(json.dumps(line) + "\n")


# ---------- the hub, with its chats faked ----------

import contextlib  # noqa: E402

import dashboard  # noqa: E402,F401  (binds service_hub to the dashboard module)
import service_hub as _service_hub  # noqa: E402

_M = {"name": "slack-router", "title": "Slack Router", "code": ROOT / "services" / "slack-router"}
_PROJECTS = [{"id": "initiative-one", "name": "Initiative One", "poRoomId": "room-one"},
             {"id": "initiative-two", "name": "Initiative Two", "poRoomId": "room-two"}]


def _hub(directory, live=True):
    """The hub's side around the Router's setup folder ``directory``: two
    projects with PO chats; posts are recorded. Returns (context, posts, queue)."""
    posted = []

    def target(to):
        to = str(to or "")
        return next((p for p in _PROJECTS if to in (p["id"], p["name"])), None)

    def post(room, sender, text, meta):
        posted.append((room, text, meta))
        return {"id": f"m{len(posted)}"}

    @contextlib.contextmanager
    def ctx():
        with contextlib.ExitStack() as stack:
            for obj, name, value in (
                    (_service_hub, "setup_dir", lambda name: directory),
                    (_service_hub, "manifest", lambda name: _M),
                    (_service_hub, "live", lambda name: live),
                    (_service_hub, "_target", target),
                    (_service_hub, "_room_ok", lambda room: bool(room)),
                    (_service_hub, "_room_keys", lambda room: {}),
                    (_service_hub, "_tell_routes", lambda m, routes: None),
                    (_service_hub, "is_service", lambda p: False),
                    (_service_hub, "_project_folders", lambda p: []),
                    (_service_hub._d, "load_projects", lambda: _PROJECTS),
                    (_service_hub._d.chatroom, "post_notice", post)):
                stack.enter_context(mock.patch.object(obj, name, value))
            yield
    queue = lambda: json.loads((directory / "_hub" / "queue.json").read_text())  # noqa: E731
    return ctx, posted, queue


class SlackRouterRoutes(unittest.TestCase):
    """Every test of this file; standard library only (docs/developer.md)."""

    def setUp(self):
        self.tmp_path = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp_path, True)

    def setattr(self, obj, name, value):
        """Set ``obj.name`` to ``value`` for this test only."""
        patcher = mock.patch.object(obj, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ---------- fix 1: the message is only the message ----------
    def test_the_context_block_is_neither_routed_nor_handed_off(self):
        tmp_path = self.tmp_path
        ctx = Ctx(tmp_path, {}, ROUTING)
        ctx.answer["discover:search:dms"] = results(
            {"channel": "D0DIRECT01", "ts": "1800000000.000100", "text": "> released Carto yesterday\n" + CONTEXT})
        out = router.check(ctx)
        [h] = out["handoffs"]
        assert h["to"] == "initiative-one", "only the message's own words route it"
        assert "Context" not in h["text"] and "hedging" not in h["text"]
        [line] = routes(tmp_path)
        assert line["text"] == "released Carto yesterday"

    def test_a_context_block_after_the_text_is_cut_too(self):
        assert slack_reader._without_context("ok then\nContext after:\n- From: X\n  > later") == "ok then"
        assert slack_reader.words("fine\n" + CONTEXT) == "fine"

    def test_every_search_form_asks_for_no_context(self):
        for form in ("query", "filters"):
            args = router._search_args(form, [], [f"from:<@{ME}>"], NOW - 3600)
            assert args["include_context"] is False, form

    # ---------- fix 2: readable hand-offs ----------
    def test_slack_markup_becomes_plain_text(self):
        raw = ("> <@U0ANN0001|ann> / <@U0BARE001> see <https://acme.atlassian.net/browse/PT-1|pricer>\n"
               "> <!subteam^S04ABSQ8W5R|@mm-oncall> <!here> in <#C0CHAN0001|project-x> &amp; a &lt;b&gt;\n"
               "> <https://github.com/acme/x/pull/2|github.com/acme/x/pull/2>")
        assert slack_reader.readable(raw) == (
            "@ann / @U0BARE001 see pricer (https://acme.atlassian.net/browse/PT-1)\n"
            "@mm-oncall @here in #project-x & a <b>\n"
            "https://github.com/acme/x/pull/2")

    def test_a_long_message_is_cut_but_its_link_and_route_id_are_kept(self):
        tmp_path = self.tmp_path
        hub, posted, queue = _hub(tmp_path)
        rid = router.route_id("C0CHANNEL1", "1800000000.000100")
        url = "https://acme.slack.com/archives/C0CHANNEL1/p1800000000000100"
        with hub():
            n = _service_hub._hand_off(_M, [{"to": "initiative-one", "who": "Ann Example", "where": "#project-chat",
                                             "url": url, "key": "slack:C0CHANNEL1:1800000000.000100",
                                             "text": "word " * 2000, "kind": "info", "routeIds": [rid]}], NOW)
        assert n == 1
        [(room, text, meta)] = posted
        shown = meta["slack"]["text"]
        assert len(shown) <= _service_hub.TEXT_MAX and shown.endswith("…") and text.endswith(url)
        assert meta["slack"]["routeIds"] == [rid]
        [item] = queue()
        assert item["text"].endswith(f" — {url}") and f"route {rid}" in item["text"] and "…" in item["text"]

    # ---------- fix 5: a group DM is named ----------
    def test_a_group_dm_is_named_by_its_id_and_its_name_when_it_has_one(self):
        assert router._group_dm_place("C0GROUPDM1", "mpdm-ana--bo--cy-1") == "group DM mpdm-ana--bo--cy-1 (C0GROUPDM1)"
        assert router._group_dm_place("C0GROUPDM1", "Group DM") == "group DM (C0GROUPDM1)"
        assert router._group_dm_place("C0GROUPDM1", "C0GROUPDM1") == "group DM (C0GROUPDM1)"

    # ---------- fix 4: small talk is only small talk ----------
    def test_prose_and_a_list_of_links_are_not_a_pasted_table(self):
        for name, text in (("prose", PROSE), ("links", LINKS)):
            with self.subTest(name):
                self.assertEqual(router._small_talk(text), "")

    def test_a_real_pasted_table_still_is(self):
        assert router._small_talk("BTC | 12.5 | 3.1\nETH | 4.2 | 0.9\nSOL | 1.1 | 0.2") == "pasted table, no question"
        assert router._small_talk("pnl 12.5 3.1\nfees 4.2 0.9\nnet 8.3 2.2") == "pasted table, no question"

    # ---------- fix 6: a garbled own-message search gets one second try ----------
    def test_a_garbled_own_search_is_made_once_more(self):
        queries, runs = _own_queries(), []

        def once(qs, used):
            runs.append(1)
            lines = _garbled(qs) if len(runs) == 1 else stream(qs, lambda q: results())
            return slack_reader.read_stream(lines, qs, used)
        self.setattr(slack_reader, "_run_once", once)
        res, _ = slack_reader._run_garbled_once_more(queries, PREFIX)
        assert len(runs) == 2 and res.retried.startswith("Haiku made calls it was not asked for")
        assert set(res.answers) == {q.label for q in queries}
        self.assertAlmostEqual(res.cost, 0.0008, delta=1e-9, msg="both runs are counted")

    def test_a_second_garbled_try_fails_the_read(self):
        queries = _own_queries()
        self.setattr(slack_reader, "_run_once", lambda qs, used: slack_reader.read_stream(_garbled(qs), qs, used))
        with self.assertRaises(slack_reader.ReadError) as err:
            slack_reader._run_garbled_once_more(queries, PREFIX)
        assert str(err.exception).startswith("second try failed too:")

    def test_other_unplanned_calls_get_no_second_try(self):
        queries, runs = _own_queries(), []

        def once(qs, used):
            runs.append(1)
            extra = qs + [slack_reader.Query("x", "search", {"query": "budget"})]
            return slack_reader.read_stream(stream(extra, lambda q: results()), qs, used)
        self.setattr(slack_reader, "_run_once", once)
        with self.assertRaises(slack_reader.ReadError):
            slack_reader._run_garbled_once_more(queries, PREFIX)
        assert len(runs) == 1

    # ---------- fix 7: a first switch-on hands off only new messages ----------
    def test_a_thread_found_by_the_own_search_starts_at_the_first_switch_on(self):
        tmp_path = self.tmp_path
        ctx = Ctx(tmp_path, {})
        # The own-message search has never run: it looks 14 days back.
        (tmp_path / "state.json").write_text(json.dumps({"discovery": {"last": {
            key: NOW - 3600 for key in ("dms", f"mention:{ME}", f"group:{GROUP}")}}}))
        root = "1799900000.000100"
        ctx.answer[f"discover:search:{ME}"] = results(
            {"channel": "C0CHANNEL1", "ts": "1799900100.000100", "thread": root, "uid": ME, "who": "Me",
             "text": "my old note"})
        ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
            {"ts": root, "text": "deploy plan for the pricer"},
            {"ts": "1799900100.000100", "text": "my old note", "uid": ME, "who": "Me"},
            {"ts": "1799950000.000100", "text": "an old reply from before the switch-on", "uid": "U0BOB0001"},
            {"ts": "1800000100.000100", "text": "a new reply after it", "uid": "U0BOB0001"})
        sent = []
        for _ in range(2):          # the first check finds the thread, the next reads it
            out = router.check(ctx)
            sent += [h["text"] for h in out.get("handoffs") or []] + ([out["ask"]] if out.get("ask") else [])
            ctx.now += 300
        assert state_of(tmp_path)["firstOn"] == NOW
        assert [r["text"] for r in routes(tmp_path)] == ["a new reply after it"]
        assert any("a new reply after it" in t for t in sent)
        assert not any("before the switch-on" in t or "deploy plan" in t for t in sent)

    # ---------- fix 8: route ids tie the log to the hand-off ----------
    def test_every_route_line_and_hand_off_carries_the_route_id(self):
        tmp_path = self.tmp_path
        ctx = Ctx(tmp_path, {}, ROUTING)
        ctx.answer["discover:search:dms"] = results(
            {"channel": "D0DIRECT01", "ts": "1800000000.000100", "text": "released the pricer"},
            {"channel": "D0DIRECT01", "ts": "1800000000.000200", "text": "thanks"})
        out = router.check(ctx)
        lines = {r["text"]: r for r in routes(tmp_path)}
        assert lines["thanks"]["routeId"] == router.route_id("D0DIRECT01", "1800000000.000200")
        assert lines["thanks"]["ignored"], "a dropped message has a route id too"
        rid = router.route_id("D0DIRECT01", "1800000000.000100")
        assert re.match(r"^sr-[0-9a-f]{8}$", rid) and lines["released the pricer"]["routeId"] == rid
        assert lines["released the pricer"]["url"].startswith("https://acme.slack.com/archives/D0DIRECT01/")
        [h] = out["handoffs"]
        assert h["routeIds"] == [rid]

    def test_the_hub_logs_where_a_hand_off_was_posted_and_when_the_po_was_told(self):
        tmp_path = self.tmp_path
        hub, posted, queue = _hub(tmp_path)
        rid = router.route_id("D0DIRECT01", "1800000000.000100")
        with hub():
            _service_hub._hand_off(_M, [{"to": "initiative-one", "who": "Ann Example", "where": "DM",
                                         "url": "https://acme.slack.com/archives/D0DIRECT01/p1800000000000100",
                                         "key": "slack:D0DIRECT01:1800000000.000100", "text": "released",
                                         "kind": "info", "routeIds": [rid]}], NOW)
            with mock.patch("slack_channel._po_state", return_value=("idle", "sess")), \
                 mock.patch.object(_service_hub, "_register_line"), \
                 mock.patch.object(_service_hub._d, "_type_input", return_value=True), \
                 mock.patch.object(_service_hub, "manifest", return_value=_M):
                assert _service_hub.deliver("slack-router", NOW + 60) == 1
        [label] = [meta for _, _, meta in posted]
        events = [r for r in routes(tmp_path) if r.get("event")]
        assert [e["event"] for e in events] == ["posted", "told"]
        assert events[0] == {"event": "posted", "routeId": rid, "at": NOW, "project": "Initiative One",
                             "projectId": "initiative-one", "room": "room-one", "mid": "m1",
                             "link": _service_hub.msg_url("room-one", "m1")}
        assert events[1] == {"event": "told", "routeId": rid, "at": NOW + 60, "room": "room-one"}
        assert label["slack"]["routeIds"] == [rid]

    # ---------- fix 9: rerouting one message by its route id ----------
    def test_a_reroute_goes_end_to_end(self):
        tmp_path = self.tmp_path
        # A routed message, posted to Initiative One's PO, rerouted to Initiative Two's.
        root = "1800000000.000100"
        ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                          "expiresAt": NOW + 86400}]}, ROUTING)
        ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
            {"ts": root, "text": "released the pricer, <@U0BOB0001|bob> please check", "uid": "U0ANN0001"})
        out = router.check(ctx)
        [h] = out["handoffs"]
        rid = router.route_id("C0CHANNEL1", root)
        hub, posted, queue = _hub(tmp_path)
        with hub():
            _service_hub._hand_off(_M, out["handoffs"], NOW)
            shown = _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "operation": "show"})
            assert shown["routedTo"] == "Initiative One" and shown["text"] == "released the pricer, @bob please check"
            posted.clear()
            done = _service_hub.run_action("slack-router", "reroute",
                                           {"routeId": rid, "to": "Initiative Two", "by": "the PO of Ops",
                                            "moveThread": True})
        assert (done["handedOff"], done["told"], done["from"], done["routedTo"]) == (1, 1, "Initiative One",
                                                                                     "Initiative Two")
        (new_room, new_text, new_meta), (old_room, old_text, old_meta) = posted
        assert new_room == "room-two" and new_meta["slack"]["text"].startswith(
            "Rerouted to you from Initiative One by the PO of Ops: released the pricer")
        assert new_meta["slack"]["rerouted"] == {"from": "Initiative One", "by": "the PO of Ops"}
        assert old_room == "room-one" and rid in old_text and "Drop" in old_text and "Initiative Two" in old_text
        assert old_meta["slack"]["kind"] == "rerouted"
        [log] = [r for r in routes(tmp_path) if r.get("event") == "rerouted"]
        assert {k: log[k] for k in ("routeId", "from", "to", "toId", "by", "movedThread")} == {
            "routeId": rid, "from": "Initiative One", "to": "Initiative Two", "toId": "initiative-two",
            "by": "the PO of Ops", "movedThread": True}
        # The thread now remembers the new project: a later reply goes there.
        assert state_of(tmp_path)["threadRoutes"][f"C0CHANNEL1:{root}"]["initiative"] == "Initiative Two"
        entry = json.loads((tmp_path / "watchlist.json").read_text())["threads"][0]
        assert entry["project"] == "Initiative Two"
        # Where it goes now is the reroute's project: once more to the same one is refused.
        with hub(), self.assertRaisesRegex(_service_hub.ActionError, "already goes to Initiative Two"):
            _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "initiative-two"})
        assert {q["room"] for q in queue()} == {"room-one", "room-two"}

    def test_a_dropped_message_can_be_rerouted_with_no_old_po_to_tell(self):
        tmp_path = self.tmp_path
        ctx = Ctx(tmp_path, {}, ROUTING)
        ctx.answer["discover:search:dms"] = results({"channel": "D0DIRECT01", "ts": "1800000000.000200",
                                                     "text": "thanks"})
        router.check(ctx)
        rid = router.route_id("D0DIRECT01", "1800000000.000200")
        hub, posted, _ = _hub(tmp_path)
        with hub():
            done = _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative Two"})
            with self.assertRaisesRegex(_service_hub.ActionError, "not in a thread"):
                _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative One",
                                                                    "moveThread": True})
            with self.assertRaisesRegex(_service_hub.ActionError, "No routed message"):
                _service_hub.run_action("slack-router", "reroute", {"routeId": "sr-00000000", "to": "Initiative One"})
        assert (done["handedOff"], done["told"], done["from"]) == (1, 0, None)
        [(room, _, meta)] = posted
        assert room == "room-two" and meta["slack"]["text"] == "Rerouted to you from no project by a PO: thanks"

    def test_a_reroute_needs_the_router_on(self):
        tmp_path = self.tmp_path
        hub, _, _ = _hub(tmp_path, live=False)
        with hub(), self.assertRaisesRegex(_service_hub.ActionError, "Switch the Service on"):
            _service_hub.run_action("slack-router", "reroute", {"routeId": "sr-00000000", "to": "Initiative One"})

    def test_a_reroute_whose_hand_off_is_not_posted_changes_nothing(self):
        tmp_path = self.tmp_path
        # Review 1: the Service is switched off between the action's start and the post.
        out, rid, root = _routed_in_a_thread(tmp_path)
        hub, posted, _ = _hub(tmp_path)
        with hub():
            _service_hub._hand_off(_M, out["handoffs"], NOW)
            state_before = state_of(tmp_path)
            watch_before = (tmp_path / "watchlist.json").read_text()
            posted.clear()
            switched = iter([True])
            with mock.patch.object(_service_hub, "live", lambda name: next(switched, False)), \
                    self.assertRaisesRegex(_service_hub.ActionError, "not handed to the new PO"):
                _service_hub.run_action("slack-router", "reroute",
                                        {"routeId": rid, "to": "Initiative Two", "moveThread": True})
            assert posted == []                                   # the old PO is not told to drop it
            assert not [r for r in routes(tmp_path) if r.get("event") == "rerouted"]
            assert state_of(tmp_path) == state_before
            assert (tmp_path / "watchlist.json").read_text() == watch_before
            # Nothing changed, so the same reroute can be made again.
            done = _service_hub.run_action("slack-router", "reroute",
                                           {"routeId": rid, "to": "Initiative Two", "moveThread": True})
        assert (done["handedOff"], done["told"]) == (1, 1)
        assert state_of(tmp_path)["threadRoutes"][f"C0CHANNEL1:{root}"]["initiative"] == "Initiative Two"

    def test_a_reroute_says_what_it_could_not_finish(self):
        tmp_path = self.tmp_path
        # Review 3: a drop note that was not posted, and a rerouted line that was not written, are named.
        out, rid, _ = _routed_in_a_thread(tmp_path)
        hub, posted, _ = _hub(tmp_path)
        with hub():
            _service_hub._hand_off(_M, out["handoffs"], NOW)
            posted.clear()
            switched = iter([True, True])                         # off after the hand-off, before the drop note
            with mock.patch.object(_service_hub, "live", lambda name: next(switched, False)):
                done = _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative Two"})
            assert (done["handedOff"], done["told"]) == (1, 0) and "old PO was not told" in done["warning"]
            assert [room for room, _, _ in posted] == ["room-two"]
            log = tmp_path / "routes.jsonl"
            log.chmod(0o444)
            try:
                again = _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative One"})
            finally:
                log.chmod(0o644)
        assert again["handedOff"] == 1 and "could not be written to the route log" in again["warning"]

    def test_where_a_message_went_can_be_read_while_the_router_is_off_or_checking(self):
        tmp_path = self.tmp_path
        out, rid, _ = _routed_in_a_thread(tmp_path)
        hub, _, _ = _hub(tmp_path)
        with hub():
            _service_hub._hand_off(_M, out["handoffs"], NOW)
        off, _, _ = _hub(tmp_path, live=False)
        with off():
            _service_hub._RUNNING.add("slack-router")
            try:
                shown = _service_hub.run_action("slack-router", "route", {"routeId": rid})
                with self.assertRaisesRegex(_service_hub.ActionError, "Switch the Service on"):
                    _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative Two"})
            finally:
                _service_hub._RUNNING.discard("slack-router")
        assert shown["routedTo"] == "Initiative One" and "handoffs" not in shown

    def test_an_image_with_no_text_is_rerouted_with_what_it_shows(self):
        tmp_path = self.tmp_path
        _route_line(tmp_path, "sr-0000aaaa", text="", image="a chart of fills")
        _route_line(tmp_path, "sr-0000bbbb", text="", ts="1800000000.000400")
        hub, posted, _ = _hub(tmp_path)
        with hub():
            done = _service_hub.run_action("slack-router", "reroute", {"routeId": "sr-0000aaaa", "to": "Initiative Two"})
            with self.assertRaisesRegex(_service_hub.ActionError, "no text"):
                _service_hub.run_action("slack-router", "reroute", {"routeId": "sr-0000bbbb", "to": "Initiative Two"})
        assert done["handedOff"] == 1
        assert posted[0][2]["slack"]["text"].endswith("(image, no text) It shows: a chart of fills")

    # ---------- found in review: a person's own context words, cutting the route log ----------
    def test_a_persons_own_context_words_are_kept(self):
        # Review 1: only the connector's block (a "- From:" item follows) is cut.
        assert slack_reader.readable("Context before: here is my note\nmore") == "Context before: here is my note\nmore"
        assert slack_reader.words("My note:\nContext after: we decided X") == "My note:\nContext after: we decided X"

    def test_a_cut_route_log_keeps_the_newest_messages_and_their_events(self):
        tmp_path = self.tmp_path
        log = tmp_path / "routes.jsonl"
        lines = []
        for i in range(6):
            ts = f"18000000{i:02d}.000100"
            lines.append({"routeId": router.route_id("C0CHANNEL1", ts), "ts": ts, "channel": "C0CHANNEL1"})
            lines.append({"event": "posted", "routeId": router.route_id("C0CHANNEL1", ts), "at": i})
        log.write_text("".join(json.dumps(x) + "\n" for x in lines[:-2]))
        router._log_routes(log, lines[-2:], keep=4)
        kept = [json.loads(x) for x in log.read_text().splitlines()]
        # Events do not count toward keep: four messages stay, each with its event.
        assert [x["ts"] for x in kept if not x.get("event")] == [f"18000000{i:02d}.000100" for i in range(2, 6)]
        assert [x["at"] for x in kept if x.get("event")] == [2, 3, 4, 5]

    # ---------- ED-473: a bot's hand-off has its route; a reroute empties the queues ----------
    def test_a_bots_handed_off_message_has_a_logged_route_and_can_be_rerouted(self):
        tmp_path = self.tmp_path
        root = "1800000000.000100"
        ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                          "expiresAt": NOW + 86400}]}, ROUTING)
        ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
            {"ts": root, "text": "released the pricer, <@U0BOB0001|bob> please check", "uid": "B0BOT0001",
             "who": "Deploy Bot"})
        out = router.check(ctx)
        rid = router.route_id("C0CHANNEL1", root)
        [h] = out["handoffs"]
        assert h["routeIds"] == [rid]
        [line] = [r for r in routes(tmp_path) if r.get("routeId") == rid]
        assert line["initiative"] == "Initiative One" and line["text"] == "released the pricer, @bob please check"
        # The text routing read is kept beside the readable one, for the old-router comparison.
        assert line["routedText"] == "released the pricer, <@U0BOB0001|bob> please check"
        hub, posted, _ = _hub(tmp_path)
        with hub():
            done = _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative Two"})
        assert done["routedTo"] == "Initiative Two" and done["handedOff"] == 1

    def test_a_bots_message_that_is_not_handed_on_is_still_not_logged(self):
        tmp_path = self.tmp_path
        ctx = Ctx(tmp_path, {}, ROUTING)
        ctx.answer["discover:search:dms"] = results({"channel": "D0DIRECT01", "ts": "1800000000.000200",
                                                     "uid": "B0BOT0001", "text": "nightly job finished"})
        out = router.check(ctx)
        assert out["handoffs"] == [] and routes(tmp_path) == []

    def _reroute_queued(self, queue, routing, texts):
        """``texts`` are read in one check; the last one stays in ``queue``."""
        tmp_path = self.tmp_path
        ctx = Ctx(tmp_path, {}, routing)
        tss = [f"18000000{i:02d}.000200" for i in range(len(texts))]
        ctx.answer["discover:search:dms"] = results(*({"channel": "D0DIRECT01", "ts": ts, "text": text}
                                                      for ts, text in zip(tss, texts)))
        out = router.check(ctx)
        key, rid = f"slack:D0DIRECT01:{tss[-1]}", router.route_id("D0DIRECT01", tss[-1])
        assert out["handoffs"] == [] and [x["key"] for x in state_of(tmp_path)[queue]] == [key]
        hub, posted, _ = _hub(tmp_path)
        with hub():
            done = _service_hub.run_action("slack-router", "reroute", {"routeId": rid, "to": "Initiative Two"})
        assert done["handedOff"] == 1
        state = state_of(tmp_path)
        assert state[queue] == [] and key in state["seen"]
        # The next check neither hands it to the old project (now on the hub) nor asks about it again.
        projects = ctx.projects()
        ctx.projects = lambda: projects + [{"id": "initiative-nine", "name": "Initiative Nine"}]
        out = router.check(ctx)
        assert out["handoffs"] == [] and state_of(tmp_path)[queue] == []
        assert not any(key in str(a) for a in out.get("asks") or [])

    def test_a_reroute_takes_a_message_held_for_a_missing_project_out_of_the_hold(self):
        self._reroute_queued("pending", ROUTING + "| invoices | Initiative Nine |\n",
                             ["the invoices report is late, can someone look"])

    def test_a_reroute_takes_a_message_out_of_the_queue_of_asks(self):
        # Five unmatched messages are asked about per check: the sixth waits for the next one.
        self._reroute_queued("pendingAsks", ROUTING,
                             [f"report number {i} is late, can someone look into it" for i in range(6)])


if __name__ == "__main__":
    unittest.main()

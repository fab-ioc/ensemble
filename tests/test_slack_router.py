import own_home  # noqa: F401  (first: this run gets its own home)
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CHECK = ROOT / "services" / "slack-router" / "check.py"
spec = importlib.util.spec_from_file_location("slack_router_check_test", CHECK)
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)


class FakeCtx:
    def __init__(self, directory, messages):
        self.dir = directory
        self.now = 1_800_000_000
        self._messages = messages
        self.reads = 0
        self.logs = []
        self.in_hours = True

    def projects(self):
        return [
            {"id": "initiative-one", "name": "Initiative One"},
            {"id": "initiative-two", "name": "Initiative Two"},
        ]

    def read_slack(self, queries, *, prefix=""):
        import slack_reader

        self.reads += 1
        label = queries[0].label
        result = SimpleNamespace(answers={label: {"messages": self._messages}}, errors={}, tokens=1200, cost=0.0015)
        return result, "mcp__claude_ai_Slack__"

    def log(self, text):
        self.logs.append(str(text))


def test_first_matching_route_and_unmatched_wakes_only_once(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}],
        "threads": [],
        "on_call": [],
    }))
    (tmp_path / "routing.md").write_text(
        "| Match | Initiative |\n| --- | --- |\n| release | Initiative One |\n| release | Initiative Two |\n"
    )
    ctx = FakeCtx(tmp_path, [
        SimpleNamespace(ts="1800000000.000001", author="Morgan Example", text="release notes are ready"),
        SimpleNamespace(ts="1800000001.000001", author="Taylor Example", text="misc question"),
    ])

    first = router.check(ctx)
    second = router.check(ctx)

    assert first["handoffs"][0]["to"] == "initiative-one"
    assert first["handoffs"][0]["who"] == "Morgan Example"
    assert first["handoffs"][0]["url"].endswith("C_FAKE")
    assert "Unmatched Slack message" in first["ask"]
    assert "ask" not in second
    saved = json.loads((tmp_path / "state.json").read_text())
    assert len(saved["asked"]) == 1


def test_unreadable_slack_result_fails_the_service_check(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}],
        "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")

    class FailedCtx(FakeCtx):
        def read_slack(self, queries, *, prefix=""):
            return SimpleNamespace(answers={}, errors={queries[0].label: SimpleNamespace(code="not_connected")}, tokens=0, cost=0.0), prefix

    ctx = FailedCtx(tmp_path, [])
    try:
        router.check(ctx)
    except RuntimeError as exc:
        assert "Slack read incomplete" in str(exc)
    else:
        raise AssertionError("a failed connector read must fail the Service check")
    assert ctx.logs


def test_route_table_preserves_escaped_pipes_and_row_order(tmp_path):
    path = tmp_path / "routing.md"
    path.write_text("| Match | Initiative |\n| --- | --- |\n| a \\| b | Initiative One |\n| duplicate | Initiative Two |\n")
    rows = router._table(path)
    assert rows == [(["a | b"], "Initiative One"), (["duplicate"], "Initiative Two")]


def test_service_ctx_counts_slack_read_tokens_and_cost(tmp_path, monkeypatch):
    import experimental
    import service_hub
    import slack_reader

    monkeypatch.setattr(service_hub, "setup_dir", lambda name: tmp_path)
    monkeypatch.setattr(experimental, "enabled", lambda: True)
    value = SimpleNamespace(tokens=987, cost=0.0015)
    monkeypatch.setattr(slack_reader, "run", lambda queries, prefix="": (value, "reader-prefix"))
    ctx = service_hub.Ctx({"name": "slack-router", "title": "Slack Router"}, 1_800_000_000, {})

    result, prefix = ctx.read_slack([object()])

    assert result is value
    assert prefix == "reader-prefix"
    assert ctx.tokens == 987
    assert ctx.cost == 0.0015
    assert ctx.runs == 1


def test_route_for_project_not_here_is_retained_until_it_exists(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [],
    }))
    (tmp_path / "routing.md").write_text(
        "| Match | Initiative |\n| --- | --- |\n| release | Initiative One |\n"
    )
    ctx = FakeCtx(tmp_path, [
        SimpleNamespace(ts="1800000000.000001", author="Morgan Example", text="release ready"),
    ])
    ctx.projects = lambda: [{"id": "initiative-two", "name": "Initiative Two"}]

    first = router.check(ctx)
    assert first["handoffs"] == []
    assert json.loads((tmp_path / "state.json").read_text())["pending"][0]["initiative"] == "Initiative One"

    ctx.projects = lambda: [
        {"id": "initiative-one", "name": "Initiative One"},
        {"id": "initiative-two", "name": "Initiative Two"},
    ]
    second = router.check(ctx)
    assert len(second["handoffs"]) == 1
    assert second["handoffs"][0]["to"] == "initiative-one"
    assert json.loads((tmp_path / "state.json").read_text())["pending"] == []


def test_on_call_group_mention_uses_its_configured_initiative(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}],
        "threads": [],
        "on_call": [{"mention": "@incident-team", "initiative": "Initiative Two"}],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = FakeCtx(tmp_path, [
        SimpleNamespace(ts="1800000000.000001", author="Morgan Example", text="@incident-team please help"),
    ])

    response = router.check(ctx)

    assert response["handoffs"][0]["to"] == "initiative-two"


def test_threads_are_followed_for_fourteen_days(tmp_path):
    now = 1_800_000_000
    watch = {"threads": [
        {"channelId": "C_ACTIVE", "ts": "1800000000.000001"},
        {"channelId": "C_EXPIRED", "ts": "1700000000.000001", "expiresAt": now - 1},
    ]}
    state = {}

    queries = router._thread_queries(watch, now, state)

    assert [entry[0] for entry in queries] == ["thread:C_ACTIVE:1800000000.000001"]
    assert state["threadExpiry"]["thread:C_ACTIVE:1800000000.000001"] == now + 14 * 86400


class PagedCtx(FakeCtx):
    def __init__(self, directory, pages):
        super().__init__(directory, [])
        self.pages = pages
        self.args = []

    def read_slack(self, queries, *, prefix=""):
        self.reads += 1
        query = queries[0]
        self.args.append(dict(query.args))
        page_index = 1 if query.args.get("cursor") else 0
        answer = self.pages[page_index]
        return SimpleNamespace(answers={query.label: answer}, errors={}, tokens=1000, cost=0.0015), "fake-prefix"


def test_channel_paging_keeps_cursor_and_routes_every_message(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| item | Initiative One |\n")
    first = [SimpleNamespace(ts=f"1800000{i:03d}.000001", author="Morgan Example", text=f"item {i}") for i in range(100)]
    second = [SimpleNamespace(ts=f"1800001{i:03d}.000001", author="Morgan Example", text=f"item {i}") for i in range(20)]
    ctx = PagedCtx(tmp_path, [
        {"messages": first, "next": "CHANNEL_CURSOR_2", "more": True},
        {"messages": second, "more": False},
    ])

    one = router.check(ctx)
    saved_one = json.loads((tmp_path / "state.json").read_text())
    two = router.check(ctx)
    saved_two = json.loads((tmp_path / "state.json").read_text())

    assert len(one["handoffs"]) == 100
    assert saved_one["pages"]["C_FAKE"]["cursor"] == "CHANNEL_CURSOR_2"
    assert ctx.args[1]["cursor"] == "CHANNEL_CURSOR_2"
    assert len(two["handoffs"]) == 20
    assert "C_FAKE" not in saved_two["pages"]
    assert len(saved_two["seen"]) == 120


def test_thread_paging_keeps_cursor_and_links_to_message(tmp_path):
    root_ts = "1800000000.000001"
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [],
        "threads": [{"channelId": "C_FAKE", "ts": root_ts, "name": "#project-chat", "workspace": "acme.slack.com"}],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| reply | Initiative One |\n")
    parent = SimpleNamespace(ts=root_ts, author="Morgan Example", text="reply root")
    replies_one = [SimpleNamespace(ts=f"1800000000.{i:06d}", author="Morgan Example", text=f"reply {i}") for i in range(2, 101)]
    replies_two = [SimpleNamespace(ts=f"1800000000.{i:06d}", author="Morgan Example", text=f"reply {i}") for i in range(101, 121)]
    ctx = PagedCtx(tmp_path, [
        {"parent": parent, "replies": replies_one, "next": "THREAD_CURSOR_2", "more": True},
        {"parent": replies_two[0], "replies": replies_two[1:], "more": False},
    ])

    one = router.check(ctx)
    two = router.check(ctx)

    # One thread's replies in one check go to the PO as one hand-off (#464).
    assert len(one["handoffs"]) == 1 and one["handoffs"][0]["messages"] == 100
    assert len(two["handoffs"]) == 1 and two["handoffs"][0]["messages"] == 20
    assert ctx.args[1]["cursor"] == "THREAD_CURSOR_2"
    assert not json.loads((tmp_path / "state.json").read_text())["threadPages"]
    assert one["handoffs"][0]["url"].startswith("https://acme.slack.com/archives/C_FAKE/p")


def test_unmatched_overflow_is_queued_until_delivered(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    messages = [SimpleNamespace(ts=f"1800000{i:03d}.000001", author="Morgan Example", text=f"unknown {i}") for i in range(15)]
    ctx = FakeCtx(tmp_path, messages)

    first = router.check(ctx)
    second = router.check(ctx)
    third = router.check(ctx)

    combined = "\n".join([first.get("ask", ""), second.get("ask", ""), third.get("ask", "")])
    assert all(f"unknown {i}" in combined for i in range(15))
    assert "10 more unmatched" in first["ask"]
    assert json.loads((tmp_path / "state.json").read_text())["pendingAsks"] == []


def test_markdown_link_matches_slack_link_and_builds_message_permalink(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat", "workspace": "acme.slack.com"}],
        "threads": [],
    }))
    (tmp_path / "routing.md").write_text(
        "| Ticket | Initiative |\n| --- | --- |\n| [release ticket](https://example.invalid/R-7) | Initiative One |\n"
    )
    ctx = FakeCtx(tmp_path, [SimpleNamespace(
        ts="1800000000.000001", author="Morgan Example", text="See <https://example.invalid/R-7|R-7>"
    )])

    response = router.check(ctx)

    assert response["handoffs"][0]["to"] == "initiative-one"
    assert response["handoffs"][0]["url"] == "https://acme.slack.com/archives/C_FAKE/p1800000000000001"


def test_one_source_failure_does_not_block_other_channel_handoff(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [
            {"id": "C_GOOD", "name": "#project-chat"},
            {"id": "C_BAD", "name": "#other-chat"},
        ], "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| ship | Initiative One |\n")

    class PartialCtx(FakeCtx):
        def read_slack(self, queries, *, prefix=""):
            self.reads += 1
            good, bad = queries[:2]
            return SimpleNamespace(
                answers={good.label: {"messages": [SimpleNamespace(ts="1800000000.000001", author="Morgan Example", text="ship it")]}},
                errors={bad.label: SimpleNamespace(code="channel_not_found", __str__=lambda self: "missing")},
                tokens=500, cost=0.0007,
            ), "fake-prefix"

    ctx = PartialCtx(tmp_path, [])
    response = router.check(ctx)
    assert len(response["handoffs"]) == 1
    assert "C_BAD" not in json.loads((tmp_path / "state.json").read_text())["lastTs"]


def test_slack_bots_do_not_create_unmatched_asks(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = FakeCtx(tmp_path, [SimpleNamespace(ts="1800000000.000001", author="Bot Example", author_id="B00001", bot=True, text="bot notice")])

    response = router.check(ctx)

    assert "ask" not in response


def test_malformed_routing_rows_are_logged(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Pattern | Initiative |\n| --- | --- |\n| release | Initiative One |\n")
    ctx = FakeCtx(tmp_path, [SimpleNamespace(ts="1800000000.000001", author="Morgan Example", text="release")])

    router.check(ctx)

    assert any("routing.md row 3 skipped" in item and "no supported header" in item for item in ctx.logs)


def test_configured_person_post_is_watched_for_fourteen_days(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}],
        "threads": [], "personIds": ["U_PERSON"],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = FakeCtx(tmp_path, [SimpleNamespace(
        ts="1800000000.000001", author="Morgan Example", author_id="U_PERSON", text="personal note", bot=False,
    )])

    response = router.check(ctx)

    assert "ask" not in response
    watch = json.loads((tmp_path / "watchlist.json").read_text())
    assert watch["threads"][0]["ts"] == "1800000000.000001"
    assert abs(watch["threads"][0]["expiresAt"] - (ctx.now + 14 * 86400)) < 1


def test_recorded_detailed_channel_answer_flows_through_read_stream(tmp_path):
    import slack_reader

    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C000TEST01", "name": "#made-up", "workspace": "acme.slack.com"}],
        "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Topic | Initiative |\n| --- | --- |\n| standup | Initiative Two |\n")
    raw = json.dumps({
        "messages": "Channel: #made-up (C000TEST01)\n\n=== Message from Ann Example (U000TEST02) at 2026-11-10 07:00:02 CET ===\nMessage TS: 1795000100.000000\nStandup moved to 10:30.\n\n",
        "pagination_info": "There are no more messages available.\n",
    })

    class RecordedCtx(FakeCtx):
        def read_slack(self, queries, *, prefix=""):
            query = queries[0]
            tool = "mcp__claude_ai_Slack__slack_read_channel"
            lines = [
                json.dumps({"type": "system", "subtype": "init", "tools": [tool], "mcp_servers": [{"name": "claude.ai Slack", "status": "connected"}]}),
                json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t0", "name": tool, "input": query.args}]}}),
                json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t0", "content": [{"type": "text", "text": raw}]}]}}),
                json.dumps({"type": "result", "total_cost_usd": 0.001, "usage": {"input_tokens": 800, "output_tokens": 120}}),
            ]
            self.reads += 1
            return slack_reader.read_stream(lines, queries, prefix)

    ctx = RecordedCtx(tmp_path, [])

    response = router.check(ctx)

    handoff = response["handoffs"][0]
    assert handoff["who"] == "Ann Example"
    assert handoff["text"] == "Standup moved to 10:30."
    assert handoff["to"] == "initiative-two"
    assert handoff["url"] == "https://acme.slack.com/archives/C000TEST01/p1795000100000000"
    assert any("920 tokens" in line and "$0.001000/check vs $0.0015 target" in line for line in ctx.logs)



def test_old_thread_reply_is_not_handed_over_again_after_dedupe_history_ages_out(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [],
        "threads": [{"channelId": "C_FAKE", "ts": "1700000000.000001", "name": "#project-chat",
                     "expiresAt": 1_900_000_000}],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| release | Initiative One |\n")

    class ThreadCtx(FakeCtx):
        def read_slack(self, queries, *, prefix=""):
            self.reads += 1
            answer = {"parent": None, "replies": self._messages}
            return SimpleNamespace(answers={queries[0].label: answer}, errors={}, tokens=1, cost=0.0), prefix

    ctx = ThreadCtx(tmp_path, [
        SimpleNamespace(ts="1700000005.000001", author="Morgan Example", text="release is late"),
    ])
    first = router.check(ctx)
    ctx.now += 20 * 86400
    second = router.check(ctx)
    ctx._messages.append(SimpleNamespace(ts="1801000000.000001", author="Morgan Example", text="release shipped"))
    ctx.now += 3600
    third = router.check(ctx)

    assert len(first["handoffs"]) == 1
    assert ctx.reads == 3
    assert not (second or {}).get("handoffs")
    assert [h["text"] for h in third["handoffs"]] == ["release shipped"]
    assert ctx.logs.count("state.json field seen was invalid; resetting that field") == 0


def test_full_page_without_cursor_moves_on_instead_of_rereading(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [],
    }))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| release | Initiative One |\n")
    ctx = FakeCtx(tmp_path, [
        SimpleNamespace(ts=f"18000000{i:02d}.000001", author="Morgan Example", text="release") for i in range(100)
    ])

    first = router.check(ctx)

    saved = json.loads((tmp_path / "state.json").read_text())
    assert len(first["handoffs"]) == 100
    assert saved["lastTs"]["C_FAKE"] == "1800000099.000001"
    assert saved["pages"] == {}
    assert any("without a cursor" in line for line in ctx.logs)


# ---------- who the person is, and the threads they are in ----------

def _stream(prefix, tools, queries, answers):
    """A made-up Claude run: its first line, one call per query that has an answer, the answers."""
    import slack_reader

    lines = [json.dumps({"type": "system", "subtype": "init", "tools": [prefix + t for t in tools],
                         "mcp_servers": [{"name": "claude.ai Slack", "status": "connected"}]})]
    for i, q in enumerate(queries):
        if q.label not in answers:
            continue
        lines.append(json.dumps({"type": "assistant", "message": {"content": [{
            "type": "tool_use", "id": f"t{i}", "name": prefix + slack_reader.TOOL_FOR[q.kind], "input": q.args}]}}))
        lines.append(json.dumps({"type": "user", "message": {"content": [{
            "type": "tool_result", "tool_use_id": f"t{i}",
            "content": [{"type": "text", "text": json.dumps(answers[q.label])}]}]}}))
    lines.append(json.dumps({"type": "result", "subtype": "success", "total_cost_usd": 0.001}))
    return lines


class ConnectorCtx(FakeCtx):
    """Stand-in connector: every read goes through the real ``read_stream``."""
    TOOLS = ["slack_read_channel", "slack_read_thread", "slack_read_user_profile", "slack_search_public_and_private"]

    def __init__(self, directory, tools=None):
        super().__init__(directory, [])
        self.tools = self.TOOLS if tools is None else tools
        self.asked = []
        self.search = {"results": "No results found."}
        self.profile = {"result": "Name: Morgan Example\nUser ID: U0PERSON1\nTitle: Engineer"}
        self.threads = {}

    def read_slack(self, queries, *, prefix=""):
        import slack_reader

        self.reads += 1
        self.asked.append([(q.kind, dict(q.args)) for q in queries])
        answers = {}
        for q in queries:
            if slack_reader.TOOL_FOR[q.kind] not in self.tools:
                continue
            if q.kind == "profile":
                answers[q.label] = self.profile
            elif q.kind == "search":
                answers[q.label] = self.search
            elif q.kind == "thread":
                answers[q.label] = {"messages": self.threads.get(q.args["message_ts"], "")}
            else:
                answers[q.label] = {"messages": "Channel: #project-chat (C0CHANNEL1)\n"}
        return slack_reader.read_stream(_stream("mcp__claude_ai_Slack__", self.tools, queries, answers),
                                        queries, "mcp__claude_ai_Slack__")


def _hit(ts, thread_ts="", channel="C0OTHER001"):
    link = f"https://acme.slack.com/archives/{channel}/p{ts.replace('.', '')}"
    if thread_ts:
        link += f"?thread_ts={thread_ts}&cid={channel}"
    return f"### Result\nChannel: #elsewhere ({channel})\nFrom: Morgan Example (U0PERSON1)\nPermalink: {link}\nText: made-up words\n"


def test_person_is_looked_up_once_then_their_threads_are_found_by_search(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({"channels": [], "threads": []}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = ConnectorCtx(tmp_path)
    replied, started = "1799990000.000100", "1799995000.000200"
    ctx.search = {"results": _hit(replied, thread_ts="1799980000.000001") + "\n" + _hit(started)}

    router.check(ctx)       # looks the person up
    router.check(ctx)       # searches their messages
    router.check(ctx)       # reads the threads found

    assert [kind for kind, _ in ctx.asked[0]] == ["profile"]
    assert ctx.asked[1][0][0] == "search" and ctx.asked[1][0][1]["query"].startswith("from:<@U0PERSON1> after:")
    assert sum(kind == "profile" for call in ctx.asked for kind, _ in call) == 1
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["person"]["id"] == "U0PERSON1"
    threads = {t["ts"]: t for t in json.loads((tmp_path / "watchlist.json").read_text())["threads"]}
    assert set(threads) == {"1799980000.000001", started}       # one they only replied in, one they started
    assert abs(threads["1799980000.000001"]["expiresAt"] - (float(replied) + 14 * 86400)) < 1
    assert threads[started]["workspace"] == "acme.slack.com" and threads[started]["found"] == "search"
    assert sorted(a["message_ts"] for kind, a in ctx.asked[2] if kind == "thread") == sorted(threads)


def test_watch_list_person_id_overrides_the_lookup(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({"channels": [], "threads": [], "personIds": ["U0CHOSEN01"]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = ConnectorCtx(tmp_path)

    router.check(ctx)

    assert {kind for kind, _ in ctx.asked[0]} == {"search"}       # no profile lookup
    assert ctx.asked[0][0][1]["query"].startswith("from:<@U0CHOSEN01> ")


def test_without_the_search_tool_the_gap_is_logged_and_channel_threads_still_found(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}], "threads": [], "personIds": ["U0PERSON1"]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = ConnectorCtx(tmp_path, tools=["slack_read_channel", "slack_read_thread"])

    router.check(ctx)
    router.check(ctx)

    assert any("Known limit" in line and "message search" in line for line in ctx.logs)
    assert [kind for kind, _ in ctx.asked[1]] == ["channel"]        # not asked again for a day
    ctx.now += 86400 + 1
    router.check(ctx)
    assert "search" in [kind for kind, _ in ctx.asked[2]]


def test_an_already_followed_thread_is_extended_not_added_twice_and_old_hits_are_dropped(tmp_path):
    root = "1799980000.000001"
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [], "personIds": ["U0PERSON1"],
        "threads": [{"channelId": "C0OTHER001", "ts": root, "name": "kept by hand", "expiresAt": 1_799_990_000}]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    ctx = ConnectorCtx(tmp_path)
    ctx.search = {"results": _hit("1799999000.000100", thread_ts=root) + "\n" + _hit("1700000000.000100")}

    router.check(ctx)

    threads = json.loads((tmp_path / "watchlist.json").read_text())["threads"]
    assert len(threads) == 1 and threads[0]["name"] == "kept by hand" and "found" not in threads[0]
    assert abs(threads[0]["expiresAt"] - (1799999000 + 14 * 86400)) < 1


def test_search_and_profile_answers_in_an_unknown_layout_fail_instead_of_guessing():
    import slack_reader

    assert slack_reader.parse_search(json.dumps({"results": "No results found."}))["hits"] == []
    for parse, raw in ((slack_reader.parse_search, json.dumps({"results": "something else entirely"})),
                       (slack_reader.parse_profile, json.dumps({"result": "U0AAAAAA1 and U0BBBBBB2"}))):
        try:
            parse(raw)
        except slack_reader.ParseError:
            continue
        raise AssertionError("an unknown layout must not be read as an answer")


def test_search_and_profile_are_read_tools_and_no_write_tool_is_allowed():
    import slack_reader

    cmd = slack_reader.build_command("claude", "p__", [
        slack_reader.Query("a", "profile", {}), slack_reader.Query("b", "search", {"query": "x"})])
    allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
    assert allowed == ["p__slack_read_user_profile", "p__slack_search_public_and_private"]
    assert not any(slack_reader.is_write_tool(slack_reader.short_name(t)) for t in allowed)
    denied = cmd[cmd.index("--disallowedTools") + 1]
    assert all("p__" + t in denied for t in slack_reader.WRITE_TOOLS)


def test_full_thread_page_without_cursor_does_not_hide_the_unread_replies(tmp_path):
    root = "1799980000.000001"
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [], "personIds": ["U_PERSON"],
        "threads": [{"channelId": "C_FAKE", "ts": root, "name": "#project-chat", "expiresAt": 1_900_000_000}]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| release | Initiative One |\n")
    replies = [SimpleNamespace(ts=f"17999900{i:02d}.000001", author="Morgan Example", text=f"release {i}")
               for i in range(60)]

    class ThreadCtx(FakeCtx):
        window = slice(40, 60)      # Slack answers with the newest replies and says there are more

        def read_slack(self, queries, *, prefix=""):
            self.reads += 1
            answer = {"parent": None, "replies": replies[self.window], "more": True, "next": ""}
            return SimpleNamespace(answers={queries[0].label: answer}, errors={}, tokens=1, cost=0.0), prefix

    ctx = ThreadCtx(tmp_path, [])
    first = router.check(ctx)
    state = json.loads((tmp_path / "state.json").read_text())
    assert len(first["handoffs"]) == 1 and first["handoffs"][0]["messages"] == 20
    assert state["threadLast"] == {}                    # not marked as handled up to the newest reply
    ctx.window = slice(0, 60)
    ctx.now += 120
    second = router.check(ctx)
    lines = [re.sub(r"^\[sr-[0-9a-f]{8}\] ", "", line) for line in second["handoffs"][0]["text"].split("\n")]
    assert sorted(lines) == sorted(f"release {i}" for i in range(40))   # each with its route id (#9)


def test_a_source_that_keeps_failing_alone_is_named_once_the_others_answer(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_BAD", "name": "#other-chat"}], "threads": [], "personIds": ["U_PERSON"]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")

    class DownCtx(FakeCtx):
        def read_slack(self, queries, *, prefix=""):
            answers = {q.label: {"messages": []} for q in queries if "C_BAD" not in q.label and q.kind == "channel"}
            errors = {q.label: SimpleNamespace(code="channel_not_found") for q in queries if "C_BAD" in q.label}
            return SimpleNamespace(answers=answers, errors=errors, tokens=0, cost=0.0), prefix

    ctx = DownCtx(tmp_path, [])
    for _ in range(3):
        try:
            router.check(ctx)
        except RuntimeError:
            continue
        raise AssertionError("every source failed: the check must fail")
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["sourceFailures"]["channel:C_BAD"] == 3        # kept across failed checks
    watch = json.loads((tmp_path / "watchlist.json").read_text())
    watch["channels"].append({"id": "C_GOOD", "name": "#project-chat"})
    (tmp_path / "watchlist.json").write_text(json.dumps(watch))
    response = router.check(ctx)
    assert "cannot read #other-chat after 4 checks" in response["ask"]


def test_search_with_many_pages_follows_the_hits_on_the_last_page(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({"channels": [], "threads": [], "personIds": ["U0PERSON1"]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n")
    stamps = [f"17999{90 - i:02d}000.000100" for i in range(8)]          # newest first, one a page

    class PagedSearch(ConnectorCtx):
        TOOLS = ["slack_search_public_and_private"]

        def read_slack(self, queries, *, prefix=""):
            search = [q for q in queries if q.kind == "search"][0]
            at = int(search.args.get("cursor", "page0")[4:])
            self.search = {"results": _hit(stamps[at]),
                           "pagination_info": {"next_cursor": f"page{at + 1}" if at + 1 < len(stamps) else ""}}
            return super().read_slack([search], prefix=prefix)

    ctx = PagedSearch(tmp_path)
    for _ in stamps:
        router.check(ctx)

    state = json.loads((tmp_path / "state.json").read_text())
    followed = {t["ts"] for t in json.loads((tmp_path / "watchlist.json").read_text())["threads"]}
    assert followed == set(stamps)
    assert state["discovery"]["pages"] == {}
    assert abs(state["discovery"]["last"]["U0PERSON1"] - float(stamps[0])) < 1


def test_a_profile_only_or_search_only_run_without_slack_is_not_connected_not_a_missing_tool(tmp_path):
    import slack_reader

    for query in (slack_reader.Query("discover:profile", "profile", {}),
                  slack_reader.Query("discover:search:U0PERSON1", "search", {"query": "from:<@U0PERSON1>"})):
        lines = [json.dumps({"type": "system", "subtype": "init", "tools": ["Bash"], "mcp_servers": []}),
                 json.dumps({"type": "result", "subtype": "success"})]
        try:
            slack_reader.read_stream(lines, [query], "mcp__claude_ai_Slack__")
        except slack_reader.ReadError as error:
            assert error.code == "not_connected"
        else:
            raise AssertionError("no Slack connector must fail the run")
        lines[0] = json.dumps({"type": "system", "subtype": "init", "tools": [],
                               "mcp_servers": [{"name": "claude.ai Slack", "status": "needs-auth"}]})
        try:
            slack_reader.read_stream(lines, [query], "mcp__claude_ai_Slack__")
        except slack_reader.ReadError as error:
            assert error.code == "not_signed_in"
        else:
            raise AssertionError("a signed-out Slack connector must fail the run")
        lines[0] = json.dumps({"type": "system", "subtype": "init", "tools": [],
                               "mcp_servers": [{"name": "claude.ai Slack", "status": "connected"}]})
        result, _ = slack_reader.read_stream(lines, [query], "mcp__claude_ai_Slack__")
        assert result.errors[query.label].code == "no_tool"


def test_state_cannot_grow_without_end(tmp_path):
    (tmp_path / "watchlist.json").write_text(json.dumps({
        "channels": [{"id": "C_FAKE", "name": "#project-chat"}], "threads": [], "personIds": ["U_PERSON"]}))
    (tmp_path / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| gone | Initiative Gone |\n")
    (tmp_path / "state.json").write_text(json.dumps({
        "pendingAsks": [{"key": f"slack:C_FAKE:17{i:08d}.000001", "who": "Morgan Example", "where": "#project-chat",
                         "text": "misc", "url": ""} for i in range(260)],
    }))
    ctx = FakeCtx(tmp_path, [SimpleNamespace(ts="1800000000.000001", author="Morgan Example", text="gone away")])

    router.check(ctx)
    state = json.loads((tmp_path / "state.json").read_text())
    assert len(state["pendingAsks"]) == 200                 # 260 queued, 5 asked, the 55 oldest dropped
    assert any("oldest unmatched messages were dropped" in line for line in ctx.logs)
    assert len(state["pending"]) == 1

    ctx._messages = []
    ctx.now += 15 * 86400
    router.check(ctx)
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["pending"] == []                           # its initiative never appeared: dropped after 14 days
    assert any("dropped after 14 days" in line for line in ctx.logs)

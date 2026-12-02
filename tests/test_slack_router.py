import importlib.util
import json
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

    assert len(one["handoffs"]) == 100
    assert len(two["handoffs"]) == 20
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
            good, bad = queries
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

    assert any("routing.md row 1 skipped" in item for item in ctx.logs)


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
    assert watch["threads"][0]["expiresAt"] == ctx.now + 14 * 86400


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

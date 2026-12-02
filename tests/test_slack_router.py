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
    assert rows == [("a | b", "Initiative One"), ("duplicate", "Initiative Two")]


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


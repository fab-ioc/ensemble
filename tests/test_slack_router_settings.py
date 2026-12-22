"""#439 (P482 step 4): an initiative's own Slack channel, set in its settings, is
a routing row of Slack Router: the Router reads it and hands every message to
that initiative's hub, marked ``source: settings`` with the Slack item."""
import own_home  # noqa: F401  (first: this run gets its own home)
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CHECK = ROOT / "services" / "slack-router" / "check.py"
spec = importlib.util.spec_from_file_location("slack_router_check_settings_test", CHECK)
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)

NOW = 1_800_000_000
CH = "C0SET00001"
HUB = "🤖 Mac hub · Shared PO · h1234abcd"


def msg(ts, text, author="Dana", author_id="U0DANA", thread_ts="", bot=False):
    return SimpleNamespace(ts=ts, text=text, author=author, author_id=author_id, thread_ts=thread_ts, bot=bot)


class Ctx:
    """A stand-in check context: each query answered by its label."""

    def __init__(self, directory, channels, answers=None, person="U0ME"):
        self.dir = directory
        self.now = NOW
        self.in_hours = True
        self.logs = []
        self.queries = []
        self.channels = channels
        self.answers = answers or {}
        self.person = person

    def projects(self):
        return [{"id": "p-shared", "name": "Shared"}, {"id": "p-other", "name": "Other"}]

    def slack_channels(self):
        return self.channels

    def read_slack(self, queries, *, prefix=""):
        self.queries.append(list(queries))
        answers = {}
        for q in queries:
            if q.label in self.answers:
                answers[q.label] = self.answers[q.label]
            elif q.kind == "profile":
                answers[q.label] = {"id": self.person}
            elif q.kind == "search":
                answers[q.label] = {"hits": []}
            elif q.kind == "channel":
                answers[q.label] = {"messages": []}
            elif q.kind == "thread":
                answers[q.label] = {"parent": None, "replies": []}
        return SimpleNamespace(answers=answers, errors={}, tokens=10, cost=0.0), "mcp__slack__"

    def log(self, text):
        self.logs.append(str(text))


def channel(since="1799990000.000000", threads=None, cid=CH):
    return {"id": cid, "name": "shared-work", "workspace": "acme.slack.com", "team": "", "initiative": "p-shared",
            "initiativeName": "Shared", "since": since, "threads": threads or {}}


def setup(tmp_path, routing="| Match | Initiative |\n| --- | --- |\n| shared | p-other |\n"):
    (tmp_path / "watchlist.json").write_text(json.dumps({"channels": [], "threads": [], "on_call": [],
                                                         "personIds": ["U0ME"]}))
    (tmp_path / "routing.md").write_text(routing)


def labels(ctx, n=-1):
    return [q.label for q in ctx.queries[n]]


def state(tmp_path):
    return json.loads((tmp_path / "state.json").read_text())


def watch(tmp_path):
    return json.loads((tmp_path / "watchlist.json").read_text())


def test_settings_rows_and_the_routing_list_say_where_each_row_comes_from(tmp_path):
    setup(tmp_path)
    rows = router.settings_rows([channel()])
    assert [(r.initiative, r.source, r.channel) for r in rows] == [("p-shared", "settings", CH)]
    listed = router.routing_list(tmp_path, [channel()])
    assert [r["source"] for r in listed] == ["routing.md", "settings"]
    assert listed[1] == {"source": "settings", "channel": CH, "channelName": "shared-work",
                         "initiative": "p-shared", "initiativeName": "Shared", "only": []}


def test_a_set_channel_is_read_and_every_message_goes_to_its_initiative(tmp_path):
    setup(tmp_path)
    ctx = Ctx(tmp_path, [channel()], {f"channel:{CH}": {"messages": [
        msg("1800000000.000100", f"{HUB}\nshared plan attached"),
        msg("1800000001.000100", "lunch? shared table", author="Lee", author_id="U0LEE"),
        msg("1800000002.000100", "ok", author="Me", author_id="U0ME"),
    ]}})
    out = router.check(ctx)
    assert f"channel:{CH}" in labels(ctx)
    hs = out["handoffs"]
    # All three go to the channel's initiative, never by words (routing.md says "shared" -> p-other),
    # the person's own post and small talk included: the hub's P508 rule decides what shows.
    assert [h["to"] for h in hs] == ["p-shared"] * 3
    assert all(h["source"] == "settings" for h in hs)
    first = hs[0]["slack"]
    assert first["channel"] == CH and first["ts"] == "1800000000.000100" and first["root"] == ""
    assert first["text"].startswith(HUB)
    assert hs[0]["url"].startswith("https://acme.slack.com/archives/C0SET00001/p")
    # Only a hub's post (a top-level message starting with a hub line) has its thread followed;
    # a person's top-level message is not. The channel is not written to watchlist.json.
    w = watch(tmp_path)
    assert w["channels"] == []
    assert {t["ts"] for t in w["threads"] if t.get("found") == "settings"} == {"1800000000.000100"}
    # Read again: nothing twice.
    assert router.check(ctx)["handoffs"] == []


def test_a_hub_post_with_a_leading_blank_line_is_followed_as_the_hub_reads_it(tmp_path):
    setup(tmp_path)
    ctx = Ctx(tmp_path, [channel()], {f"channel:{CH}": {"messages": [
        msg("1800000000.000100", f"\r\n{HUB}\r\nshared plan attached")]}})
    router.check(ctx)
    assert {t["ts"] for t in watch(tmp_path)["threads"] if t.get("found") == "settings"} == {"1800000000.000100"}


def test_a_reply_in_a_followed_thread_carries_its_root_and_parent(tmp_path):
    setup(tmp_path)
    root = "1800000000.000100"
    ctx = Ctx(tmp_path, [channel()], {f"channel:{CH}": {"messages": [msg(root, f"{HUB}\nhello")]}})
    router.check(ctx)
    ctx.answers = {f"thread:{CH}:{root}": {"parent": msg(root, f"{HUB}\nhello"), "replies": [
        msg("1800000050.000100", f"{HUB}\nthanks, read it", author="Sam", author_id="U0SAM", thread_ts=root)]}}
    ctx.now = NOW + 120
    out = router.check(ctx)
    assert f"thread:{CH}:{root}" in labels(ctx)
    reply = [h for h in out["handoffs"] if h["slack"]["ts"] == "1800000050.000100"]
    assert len(reply) == 1
    sl = reply[0]["slack"]
    assert sl["root"] == root and sl["parentAuthor"] == "Dana" and sl["parentText"].startswith(HUB)
    assert "messages" not in reply[0]       # never grouped with others of its thread


def test_an_ignore_row_still_stops_a_settings_message_but_not_the_persons_own(tmp_path):
    setup(tmp_path, "| Match | Author | Initiative |\n| --- | --- | --- |\n| | Spam Bot | ignore |\n| | Me | ignore |\n")
    ctx = Ctx(tmp_path, [channel()], {f"channel:{CH}": {"messages": [
        msg("1800000000.000100", "buy now", author="Spam Bot", author_id="U0SPAM"),
        msg("1800000001.000100", f"{HUB}\nmine", author="Me", author_id="U0ME"),
    ]}})
    out = router.check(ctx)
    assert [h["slack"]["ts"] for h in out["handoffs"]] == ["1800000001.000100"]


def test_removing_the_setting_removes_the_row_and_its_threads(tmp_path):
    setup(tmp_path)
    ctx = Ctx(tmp_path, [channel()], {f"channel:{CH}": {"messages": [msg("1800000000.000100", f"{HUB}\nx")]}})
    router.check(ctx)
    assert any(t.get("found") == "settings" for t in watch(tmp_path)["threads"])
    ctx.channels = []
    ctx.answers = {}
    ctx.now = NOW + 60
    router.check(ctx)
    assert not any(q.args.get("channel_id") == CH for q in ctx.queries[-1])
    assert not any(t.get("found") == "settings" for t in watch(tmp_path)["threads"])
    assert state(tmp_path)["settings"] == {}


def test_changing_the_setting_moves_the_row_to_the_new_channel(tmp_path):
    setup(tmp_path)
    ctx = Ctx(tmp_path, [channel()])
    router.check(ctx)
    ctx.channels = [channel(cid="C0SET00002", since="1800000010.000000")]
    ctx.now = NOW + 60
    router.check(ctx)
    read = [q.args["channel_id"] for q in ctx.queries[-1] if q.kind == "channel"]
    assert read == ["C0SET00002"]
    assert ctx.queries[-1][0].args["oldest"] == "1800000010.000000"


def test_the_first_check_carries_on_from_the_hubs_own_read(tmp_path):
    """Migration: the cursor and the threads the hub watched carry over, so the
    move loses nothing and shows nothing twice."""
    setup(tmp_path)
    old_thread = "1799999000.000100"
    stale = "1700000000.000100"
    ctx = Ctx(tmp_path, [channel(since="1799999500.000200",
                                 threads={old_thread: "1799999900.000300", stale: "1700000000.000100"})])
    router.check(ctx)
    q = [x for x in ctx.queries[-1] if x.kind == "channel"][0]
    assert q.args["oldest"] == "1799999500.000200"
    threads = {t["ts"]: t for t in watch(tmp_path)["threads"]}
    assert old_thread in threads and stale not in threads
    assert threads[old_thread]["found"] == "settings"
    assert state(tmp_path)["threadLast"][f"thread:{CH}:{old_thread}"] == "1799999900.000300"
    # A later check with the same setting does not move the cursor back.
    st = state(tmp_path)
    st["lastTs"][CH] = "1800000500.000000"
    (tmp_path / "state.json").write_text(json.dumps(st))
    ctx.now = NOW + 60
    router.check(ctx)
    q = [x for x in ctx.queries[-1] if x.kind == "channel"][0]
    assert q.args["oldest"] == "1800000500.000000"


def test_a_settings_message_needs_no_title_or_image_lookup(tmp_path):
    setup(tmp_path)
    calls = []
    ctx = Ctx(tmp_path, [channel()], {f"channel:{CH}": {"messages": [
        msg("1800000000.000100", "https://github.com/acme/app/pull/12")]}})
    ctx.model = lambda *a, **k: calls.append(a) or ""
    out = router.check(ctx)
    assert len(out["handoffs"]) == 1 and calls == []


def test_a_check_without_the_hub_has_no_settings_rows(tmp_path):
    setup(tmp_path)
    ctx = Ctx(tmp_path, [])
    del ctx.channels
    ctx.slack_channels = None
    assert router._settings_channels(ctx) == []

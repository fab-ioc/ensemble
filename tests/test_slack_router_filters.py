"""#465: Slack Router filters per project or thread (gap 6), titles of bare PR
and ticket links (gap 7), and messages with an image and no text (gap 10).

Slack answers go through the real ``slack_reader.read_stream`` (the harness of
test_slack_router_reach). The model runs are recorded answers: the fake
context's ``model`` returns what a test sets per purpose and keeps every call.
The three filter cases are the old router's real ones (slack-man-gaps.md,
gap 6), with made-up names, threads and ids."""

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_slack_router_reach import (NOW, Ctx as ReachCtx, channel, results, router, routes,  # noqa: E402
                                     state_of, thread)

import slack_reader  # noqa: E402

filters = router._sibling("filters")
lookup = router._sibling("lookup")


class Ctx(ReachCtx):
    def __init__(self, directory, watch, routing="| Match | Initiative |\n| --- | --- |\n"):
        super().__init__(directory, {"dms": "none", "mentions": False, **watch}, routing)
        self.models = []           # (purpose, prompt, extra_args)
        self.replies = {}          # purpose -> answer text, or an Exception to raise

    def projects(self):
        return super().projects() + [{"id": "initiative-three", "name": "Initiative Three"}]

    def model(self, prompt, *, system="", timeout=90, extra_args=(), purpose=""):
        self.models.append((purpose, prompt, list(extra_args)))
        got = self.replies.get(purpose, "")
        if isinstance(got, Exception):
            raise got
        return got


def debate(root, *replies, name="#signals"):
    """A followed thread and the answer its read gives."""
    return thread({"ts": root, "text": "the algo-state debate: where should the state live?"}, *replies)


# ---------- 1. Filters per project or thread (gap 6) ----------

def test_the_only_cell_reads_authors_kinds_and_a_written_rule():
    alts = filters.parse_only("from: Dana Example, <@U0DANA001> kind: proposals; kind: decision; "
                              "rule: only the three topics: margin calls, collateral, haircut schedule")
    assert [dict(a) for a in alts] == [
        {"from": ("dana example", "U0DANA001".casefold()), "kind": ("proposal",), "rule": ""},
        {"from": (), "kind": ("decision",), "rule": ""},
        {"from": (), "kind": (), "rule": "only the three topics: margin calls, collateral, haircut schedule"}]
    assert [dict(a) for a in filters.parse_only("only release dates")] == [
        {"from": (), "kind": (), "rule": "only release dates"}], "words alone are a written rule"
    assert filters.kinds_of("I propose we keep the state per strategy") == {"proposal"}
    assert filters.kinds_of("We decided: the state lives in the engine.") == {"decision"}
    assert filters.kinds_of("where does the replay read it from?") == {"question"}
    assert filters.kinds_of("build was slow today") == set()


def test_case_1_a_thread_asks_only_for_proposals_decisions_and_questions(tmp_path):
    """The old router's first case: only proposals, decisions and questions from one
    debate thread; no model run, as no row has a written rule."""
    root = "1799999000.000001"
    routing = ("| Thread | Initiative | Only |\n| --- | --- | --- |\n"
               "| algo-state debate | Initiative One | kind: proposal, decision, question |\n")
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0SIGNAL01", "ts": root, "name": "#signals algo-state debate",
                                      "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0SIGNAL01:{root}"] = debate(
        root,
        {"ts": "1799999100.000001", "text": "I propose we keep the state per strategy", "who": "Bob Example",
         "uid": "U0BOB0001"},
        {"ts": "1799999200.000001", "text": "fwiw the build was slow today", "who": "Eve Example",
         "uid": "U0EVE0001"},
        {"ts": "1799999300.000001", "text": "Decided: the state lives in the engine", "who": "Bob Example",
         "uid": "U0BOB0001"},
        {"ts": "1799999400.000001", "text": "my laptop fan is loud", "who": "Eve Example", "uid": "U0EVE0001"})
    out = router.check(ctx)
    sent = [h["text"] for h in out["handoffs"]]
    assert "I propose we keep the state per strategy" in sent[0]
    assert "Decided: the state lives in the engine" in sent[0]
    assert "where should the state live?" in sent[0], "the question that opened it"
    assert not any("slow today" in t or "laptop" in t for t in sent)
    assert ctx.models == [], "kinds are told by words: no model run"
    dropped = {r["text"]: r for r in routes(tmp_path) if r.get("filtered")}
    assert set(dropped) == {"fwiw the build was slow today", "my laptop fan is loud"}
    assert dropped["my laptop fan is loud"]["initiative"] == "Initiative One"
    assert dropped["my laptop fan is loud"]["why"] == "Only: kind proposal, decision, question"
    assert "ask" not in out, "dropped silently: no card"


def test_case_2_one_persons_proposals_and_anyones_decisions_from_one_ticket_thread(tmp_path):
    root = "1799999000.000001"
    routing = ("| Thread | Initiative | Only |\n| --- | --- | --- |\n"
               "| PAY-311 thread | Initiative Two | from: Dana Example kind: proposal; kind: decision |\n")
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0TICKETS1", "ts": root, "name": "#tickets PAY-311 thread",
                                      "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0TICKETS1:{root}"] = thread(
        {"ts": root, "text": "PAY-311: retries on timeout", "who": "Bot Example", "uid": "U0OTHER01"},
        {"ts": "1799999100.000001", "text": "I suggest we retry three times", "who": "Dana Example",
         "uid": "U0DANA001"},
        {"ts": "1799999200.000001", "text": "I suggest we retry forever", "who": "Eve Example", "uid": "U0EVE0001"},
        {"ts": "1799999300.000001", "text": "agreed, three retries it is", "who": "Eve Example",
         "uid": "U0EVE0001"},
        {"ts": "1799999400.000001", "text": "status: tests are running", "who": "Dana Example",
         "uid": "U0DANA001"})
    out = router.check(ctx)
    text = "\n".join(h["text"] for h in out["handoffs"])
    assert "I suggest we retry three times" in text
    assert "agreed, three retries it is" in text
    assert "retry forever" not in text and "tests are running" not in text and "PAY-311: retries" not in text
    assert ctx.models == []
    assert {r["text"] for r in routes(tmp_path) if r.get("filtered")} == {
        "PAY-311: retries on timeout", "I suggest we retry forever", "status: tests are running"}


def test_case_3_a_written_rule_is_one_model_run_for_every_message_of_the_check(tmp_path):
    """Only three topics from a shared thread: a project's own filter row with a
    written rule. Every message that needs it goes to ONE cheap run."""
    root = "1799999000.000001"
    routing = ("| Thread | Initiative |\n| --- | --- |\n| risk sync | Initiative Three |\n\n"
               "| Initiative | Only |\n| --- | --- |\n"
               "| Initiative Three | only the three topics: margin calls, collateral, haircut schedule |\n")
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0SHARED01", "ts": root, "name": "#shared risk sync",
                                      "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0SHARED01:{root}"] = thread(
        {"ts": root, "text": "weekly sync notes", "who": "Gil Example", "uid": "U0GIL0001"},
        {"ts": "1799999100.000001", "text": "margin call limits move to 2x", "who": "Gil Example",
         "uid": "U0GIL0001"},
        {"ts": "1799999200.000001", "text": "offsite is in March", "who": "Gil Example", "uid": "U0GIL0001"},
        {"ts": "1799999300.000001", "text": "new haircut table attached below", "who": "Hal Example",
         "uid": "U0HAL0001"})
    ctx.replies["filter"] = 'Here: {"1": false, "2": true, "3": false, "4": true}'
    out = router.check(ctx)
    assert [p for p, _, _ in ctx.models] == ["filter"], "one extra run, however many messages"
    prompt = ctx.models[0][1]
    assert prompt.count("Rule: only the three topics: margin calls, collateral, haircut schedule") == 4
    text = "\n".join(h["text"] for h in out["handoffs"])
    assert "margin call limits" in text and "haircut table" in text
    assert "offsite" not in text and "weekly sync notes" not in text
    dropped = [r for r in routes(tmp_path) if r.get("filtered")]
    assert {r["text"] for r in dropped} == {"weekly sync notes", "offsite is in March"}
    assert all(r["why"].startswith("Only: only the three topics") for r in dropped)


def test_rows_without_a_written_rule_make_no_model_run_and_a_failed_run_lets_messages_through(tmp_path):
    routing = ("| Match | Initiative | Only |\n| --- | --- | --- |\n"
               "| release | Initiative One | rule: only dates |\n| deploy | Initiative Two | |\n")
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]}, routing)
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000000.000001", "text": "deploy at noon"})
    assert [h["to"] for h in router.check(ctx)["handoffs"]] == ["initiative-two"]
    assert ctx.models == [], "no message met a row with a written rule"
    ctx.now += 120
    ctx.replies["filter"] = RuntimeError("Claude is off in Settings, so no model run is made.")
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000100.000001", "text": "release is late"})
    out = router.check(ctx)
    assert [h["to"] for h in out["handoffs"]] == ["initiative-one"], "fails open, never drops blind"
    assert any("routing rules were not checked" in line for line in ctx.logs)


def test_a_project_filter_also_holds_for_a_threads_follow_ups(tmp_path):
    root = "1799999000.000001"
    routing = ("| Match | Initiative |\n| --- | --- |\n| deploy | Initiative One |\n\n"
               "| Initiative | Only |\n| --- | --- |\n| Initiative One | from: Bob Example |\n")
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                      "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "deploy of the pricer tonight", "who": "Bob Example", "uid": "U0BOB0001"},
        {"ts": "1799999100.000001", "text": "can we wait for the fix?", "who": "Eve Example", "uid": "U0EVE0001"},
        {"ts": "1799999200.000001", "text": "moving it to 9pm", "who": "Bob Example", "uid": "U0BOB0001"})
    out = router.check(ctx)
    text = "\n".join(h["text"] for h in out["handoffs"])
    assert "deploy of the pricer" in text and "moving it to 9pm" in text
    assert "wait for the fix" not in text
    assert state_of(tmp_path)["threadRoutes"][f"C0CHANNEL1:{root}"]["initiative"] == "Initiative One"


def test_a_filter_only_row_is_no_route_and_the_import_reads_the_only_column(tmp_path):
    found = {}
    rows = router._table_lines(["| Match | Initiative | Only |", "| --- | --- | --- |",
                                "| pricer | Initiative One | kind: decision |", "",
                                "| Initiative | Only |", "| --- | --- |", "| Initiative Two | from: Bob |"],
                               filters=found)
    assert [(r.initiative, [dict(a) for a in r.only]) for r in rows] == [
        ("Initiative One", [{"from": (), "kind": ("decision",), "rule": ""}])]
    assert list(found) == ["initiative two"], "a project's filter, never a catch-all route"
    assert router._match("anything at all", "#x", rows)[0] is None
    # The import from the old router keeps an Only column as it is.
    import importlib.util
    spec = importlib.util.spec_from_file_location("slack_router_migrate_465",
                                                  ROOT / "services" / "slack-router" / "migrate.py")
    migrate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migrate)
    old = tmp_path / "old"
    old.mkdir()
    (old / "watch.json").write_text('{"channels": [], "threads": []}')
    (old / "routing.md").write_text("| Keyword | Initiative | Only |\n| --- | --- | --- |\n"
                                    "| algo-state | Initiative One | kind: proposal, decision |\n")
    setup = tmp_path / "setup"
    setup.mkdir()
    migrate.apply(migrate.plan(old, setup, [{"id": "initiative-one", "name": "Initiative One"}]), now=NOW)
    got = router._table(setup / "routing.md")
    assert [(r.initiative, [dict(a) for a in r.only]) for r in got] == [
        ("Initiative One", [{"from": (), "kind": ("proposal", "decision"), "rule": ""}])]


# ---------- 2. Bare PR and ticket links (gap 7) ----------

def test_what_counts_as_a_bare_link_or_number():
    repos = ["acme/pricer"]
    assert [r["ref"] for r in lookup.bare_refs("can you review https://github.com/acme/pricer/pull/14821 ?")] == [
        "github:acme/pricer#14821"]
    assert [r["ref"] for r in lookup.bare_refs("<https://github.com/acme/pricer/pull/14821|#14821> ptal")] == [
        "github:acme/pricer#14821"]
    assert [r["ref"] for r in lookup.bare_refs("can you review 14821?", repos)] == ["github:acme/pricer#14821"]
    assert lookup.bare_refs("can you review 14821?") == [], "a bare number needs titles.repos"
    assert [r["ref"] for r in lookup.bare_refs("PAY-311 pls")] == ["jira:PAY-311"]
    assert [r["ref"] for r in lookup.bare_refs("https://acme.atlassian.net/browse/PAY-311")] == ["jira:PAY-311"]
    assert lookup.bare_refs("I merged 14821 yesterday, the curve builder now reads the new day count",
                            repos) == [], "a message with words of its own routes on them"


def test_gh_title_reads_the_recorded_answer_and_says_when_gh_is_missing_or_signed_out():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Pricer curve: fix the day count\n", "")
    assert lookup.gh_title("acme/pricer", 14821, run=run, which=lambda _: "/usr/bin/gh") == (
        "Pricer curve: fix the day count", False)
    assert calls[0][1:] == ["api", "repos/acme/pricer/issues/14821", "--jq", ".title"]
    assert lookup.gh_title("acme/pricer", 1, which=lambda _: None) == ("", True)
    signed_out = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 4, "", "To get started with GitHub CLI, please run:  gh auth login")
    assert lookup.gh_title("acme/pricer", 1, run=signed_out, which=lambda _: "gh") == ("", True)
    gone = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "HTTP 404: Not Found")
    assert lookup.gh_title("acme/pricer", 1, run=gone, which=lambda _: "gh") == ("", False)


def test_a_bare_pr_link_is_routed_by_its_title_and_the_title_is_kept_a_day(tmp_path, monkeypatch):
    asked = []

    def gh_title(repo, number):
        asked.append((repo, number))
        return "Pricer curve: fix the day count", False
    monkeypatch.setattr(lookup, "gh_title", gh_title)
    routing = "| Match | Initiative |\n| --- | --- |\n| pricer curve | Initiative Two |\n"
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]}, routing)
    ctx.answer["channel:C0CHANNEL1"] = channel(
        {"ts": "1800000000.000001", "text": "can you review <https://github.com/acme/pricer/pull/14821>?"})
    out = router.check(ctx)
    assert [h["to"] for h in out["handoffs"]] == ["initiative-two"]
    assert routes(tmp_path)[-1]["title"] == "Pricer curve: fix the day count"
    assert ctx.models == [], "gh is no model run"
    ctx.now += 3600
    ctx.answer["channel:C0CHANNEL1"] = channel(
        {"ts": "1800003000.000001", "text": "https://github.com/acme/pricer/pull/14821 ?"})
    assert [h["to"] for h in router.check(ctx)["handoffs"]] == ["initiative-two"]
    assert asked == [("acme/pricer", 14821)], "kept a day: looked up once"


def test_no_gh_routes_on_the_text_as_before_and_rests_a_day(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(lookup, "gh_title", lambda repo, n: asked.append(n) or ("", True))
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}],
                         "titles": {"repos": ["acme/pricer"]}})
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000000.000001", "text": "can you review 14821?"})
    out = router.check(ctx)
    assert out["handoffs"] == [] and "can you review 14821?" in out["ask"], "unmatched: the ask queue, as before"
    assert any("no gh" in line for line in ctx.logs)
    ctx.now += 120
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000100.000001", "text": "and 14822?"})
    router.check(ctx)
    assert asked == [14821], "not asked again within a day"


def test_a_jira_key_is_looked_up_in_one_lookup_run_through_the_jira_connector(tmp_path):
    routing = "| Match | Initiative |\n| --- | --- |\n| payments | Initiative Three |\n"
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]}, routing)
    ctx.answer["channel:C0CHANNEL1"] = channel(
        {"ts": "1800000000.000001", "text": "PAY-311?"},
        {"ts": "1800000001.000001", "text": "https://acme.atlassian.net/browse/PAY-312 pls", "who": "Bob Example",
         "uid": "U0BOB0001"})
    ctx.replies["lookup"] = json.dumps({"jira": {"PAY-311": "Payments: retry on timeout", "PAY-312": None},
                                        "files": {}, "missing": []})
    out = router.check(ctx)
    assert [p for p, _, _ in ctx.models] == ["lookup"]
    purpose, prompt, args = ctx.models[0]
    assert "PAY-311, PAY-312" in prompt
    allowed = args[args.index("--allowedTools") + 1].split(",")
    assert allowed == [lookup.JIRA_PREFIX + t for t in lookup.JIRA_TOOLS], "read-only Jira tools, no Slack"
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert [h["to"] for h in out["handoffs"]] == ["initiative-three"]
    assert "PAY-312" in out["ask"], "no title: routes on its text, as before"
    titles = state_of(tmp_path)["titles"]
    assert titles["jira:PAY-311"]["title"] == "Payments: retry on timeout"
    assert titles["jira:PAY-312"]["title"] == "", "a miss is tried again after an hour"


def test_no_jira_connector_turns_jira_titles_off_for_a_day(tmp_path):
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]})
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000000.000001", "text": "PAY-311?"})
    ctx.replies["lookup"] = '{"jira": {}, "files": {}, "missing": ["jira"]}'
    router.check(ctx)
    assert "jira" in state_of(tmp_path)["lookupOff"]
    ctx.now += 120
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000100.000001", "text": "PAY-400?"})
    router.check(ctx)
    assert len(ctx.models) == 1, "no lookup run while the connector is missing"


def test_titles_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setattr(lookup, "gh_title", lambda *a: (_ for _ in ()).throw(AssertionError("looked up")))
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}], "titles": {"on": False}})
    ctx.answer["channel:C0CHANNEL1"] = channel(
        {"ts": "1800000000.000001", "text": "https://github.com/acme/pricer/pull/1"},
        {"ts": "1800000001.000001", "text": "PAY-1"})
    router.check(ctx)
    assert ctx.models == []


# ---------- 4. Image with no text (gap 10) ----------

FILES_LINE = "Files: screenshot 2027-01-15.png (F0FILE0001, image/png)"


def test_the_files_line_is_kept_on_each_message_and_is_not_its_text():
    got = slack_reader.parse_channel(json.dumps(channel({"ts": "1800000000.000001", "text": FILES_LINE})))
    # A body that is only the files line stays as it was for other readers (a project's
    # Slack channel shows "Files: x.png"); the router takes its words, which are none.
    assert (got["messages"][0].text, got["messages"][0].files) == (
        FILES_LINE, ({"id": "F0FILE0001", "name": "2027-01-15.png"},))
    assert slack_reader.words(got["messages"][0].text) == ""
    assert slack_reader.words("see this\n" + FILES_LINE) == "see this"
    from test_slack_channel import thread_answer
    th = slack_reader.parse_thread(thread_answer((("U0PERSON01", "Sam Example"), "1800000000.000001", "a question"),
                                                 [(("U0PERSON02", "Kim Example"), "1800000001.000001", FILES_LINE)]))
    assert (th["replies"][0].text, [f["id"] for f in th["replies"][0].files]) == (FILES_LINE, ["F0FILE0001"])
    hit = slack_reader.parse_search(json.dumps(results(
        {"channel": "D0DIRECT01", "ts": "1800000000.000001", "text": "see this\n" + FILES_LINE})))["hits"][0]
    assert (hit["text"], [f["id"] for f in hit["files"]]) == ("see this", ["F0FILE0001"])


def test_an_image_only_dm_is_read_by_a_cheap_model_and_routed_by_what_it_shows(tmp_path):
    routing = "| Match | Initiative |\n| --- | --- |\n| curve builder | Initiative Two |\n"
    ctx = Ctx(tmp_path, {"dms": "all"}, routing)
    ctx.answer["discover:search:dms"] = results({"channel": "D0DIRECT01", "ts": "1800000000.000100", "text": FILES_LINE})
    ctx.replies["lookup"] = json.dumps({"jira": {}, "files": {"F0FILE0001": "an error dialog in the curve builder: "
                                                                            "day count unknown"}, "missing": []})
    out = router.check(ctx)
    purpose, prompt, args = ctx.models[0]
    assert purpose == "lookup" and "F0FILE0001" in prompt
    assert args[args.index("--allowedTools") + 1] == "mcp__claude_ai_Slack__slack_read_file"
    assert [h["to"] for h in out["handoffs"]] == ["initiative-two"]
    assert out["handoffs"][0]["text"].startswith("(image, no text) It shows: an error dialog in the curve builder")
    assert routes(tmp_path)[-1]["image"].startswith("an error dialog")


def test_an_image_nobody_can_open_follows_its_thread_else_asks_saying_image_no_text(tmp_path):
    root = "1799999000.000001"
    routing = "| Match | Initiative |\n| --- | --- |\n| deploy | Initiative One |\n"
    ctx = Ctx(tmp_path, {"dms": "all", "threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                                    "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread({"ts": root, "text": "deploy of the pricer tonight"})
    router.check(ctx)
    ctx.now += 120
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "deploy of the pricer tonight"},
        {"ts": "1799999100.000001", "text": FILES_LINE, "who": "Bob Example", "uid": "U0BOB0001"})
    ctx.answer["discover:search:dms"] = results(
        {"channel": "D0DIRECT01", "ts": "1800000000.000100", "text": "Files: scan.png (F0FILE0002)"})
    ctx.replies["lookup"] = '{"jira": {}, "files": {}, "missing": ["files"]}'
    out = router.check(ctx)
    replies = [h for h in out["handoffs"] if h.get("followUp")]
    assert replies and replies[0]["text"].startswith("image, no text"), "the thread keeps its project"
    assert "image, no text [scan.png]" in out["ask"], "a DM nobody can open: the ask queue, not dropped"
    assert not any(r.get("ignored") for r in routes(tmp_path)), "never dropped as small talk"
    assert "files" in state_of(tmp_path)["lookupOff"]


def test_a_check_makes_at_most_one_lookup_and_one_filter_run():
    import service_hub
    ctx = service_hub.Ctx.__new__(service_hub.Ctx)
    ctx.runs, ctx.extra = 1, {"lookup"}
    for purpose, why in (("", "one model run at most"), ("lookup", "one lookup run"), ("other", "no extra run")):
        try:
            ctx.model("x", purpose=purpose)
        except service_hub.ModelError as e:
            assert why in str(e)
        else:
            raise AssertionError(purpose)

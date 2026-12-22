"""#464: Slack Router reads and routes what the old router did: DMs, mentions
anywhere, small talk and ignore rows, question or info, a thread keeping its
project, Slack's ratelimited, the Author column and one hand-off a thread.

Every Slack answer goes through the real ``slack_reader.read_stream``. The
search answers are in the layout recorded on a real workspace (#439:
"### Result i of N" blocks with Channel, From, Time, Message_ts, Permalink and
Text lines); all names and ids are made up."""

import own_home  # noqa: F401  (first: this run gets its own home)
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import slack_reader  # noqa: E402

spec = importlib.util.spec_from_file_location("slack_router_check_reach", ROOT / "services" / "slack-router" / "check.py")
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)

PREFIX = "mcp__claude_ai_Slack__"
ME = "U0PERSON1"
GROUP = "S0GROUP001"
NOW = 1_800_000_000
TOOLS = ["slack_read_channel", "slack_read_thread", "slack_read_user_profile", "slack_search_public_and_private"]


def results(*hits):
    """A search answer as the connector words it."""
    if not hits:
        return {"results": "# Search Results for: \n\n## Messages (0 results)\nNo results found.\n"}
    body = f"# Search Results for: \n\n## Messages ({len(hits)} results)\n"
    for i, h in enumerate(hits, 1):
        cid, ts = h["channel"], h["ts"]
        link = f"https://acme.slack.com/archives/{cid}/p{ts.replace('.', '')}"
        if h.get("thread"):
            link += f"?thread_ts={h['thread']}&cid={cid}"
        where = h.get("where") or ("DM" if cid.startswith("D") else "#made-up")
        body += (f"### Result {i} of {len(hits)}\nChannel: {where} (ID: {cid})\n"
                 f"From: {h.get('who', 'Ann Example')} <ann.example@example.com> (ID: {h.get('uid', 'U0ANN0001')}) \n"
                 f"Time: 2027-01-15 10:00:00 CET\nMessage_ts: {ts}\nPermalink: [link]({link})\n"
                 f"Text: \n{h['text']}\n\n---\n\n")
    return {"results": body}


def channel(*msgs, name="#project-chat", cid="C0CHANNEL1"):
    body = f"Channel: {name} ({cid})\n\n"
    for m in msgs:
        body += (f"=== Message from {m.get('who', 'Ann Example')} ({m.get('uid', 'U0ANN0001')}) at 2027-01-15 10:00:00 CET === \n"
                 f"Message TS: {m['ts']}\n{m['text']}\n\n")
    return {"messages": body, "pagination_info": "There are no more messages available.\n"}


def thread(parent, *replies):
    def block(m):
        return (f"From: {m.get('who', 'Ann Example')} <x@example.com> ({m.get('uid', 'U0ANN0001')})\n"
                f"Time: 2027-01-15 10:00:00 CET\nMessage TS: {m['ts']}\n{m['text']}\n")
    body = "=== THREAD PARENT MESSAGE ===\n" + block(parent)
    if replies:
        body += f"\n=== THREAD REPLIES ({len(replies)} total) ===\n"
        for i, r in enumerate(replies, 1):
            body += f"\n--- Reply {i} of {len(replies)} ---\n" + block(r)
    return {"messages": body, "pagination_info": "There are no more messages available.\n"}


def stream(queries, answers):
    lines = [json.dumps({"type": "system", "subtype": "init", "tools": [PREFIX + t for t in TOOLS],
                         "mcp_servers": [{"name": "claude.ai Slack", "status": "connected"}]})]
    for i, q in enumerate(queries):
        lines.append(json.dumps({"type": "assistant", "message": {"content": [{
            "type": "tool_use", "id": f"t{i}", "name": PREFIX + slack_reader.TOOL_FOR[q.kind], "input": q.args}]}}))
        answer = answers(q)
        if isinstance(answer, str):         # a failed call: the connector's error text
            content = {"type": "tool_result", "tool_use_id": f"t{i}", "content": answer, "is_error": True}
        else:
            content = {"type": "tool_result", "tool_use_id": f"t{i}",
                       "content": [{"type": "text", "text": json.dumps(answer)}]}
        lines.append(json.dumps({"type": "user", "message": {"content": [content]}}))
    lines.append(json.dumps({"type": "result", "subtype": "success", "total_cost_usd": 0.0004,
                             "usage": {"input_tokens": 2, "cache_read_input_tokens": 3000, "output_tokens": 300}}))
    return lines


class Ctx:
    """A check's context whose Slack reads go through the real read_stream."""

    def __init__(self, directory, watch, routing="| Match | Initiative |\n| --- | --- |\n"):
        self.dir, self.now, self.in_hours = directory, NOW, True
        self.logs, self.asked = [], []
        self.answer = {}           # label (or label prefix) -> answer dict, or an error text
        (directory / "watchlist.json").write_text(json.dumps({"channels": [], "threads": [], "personIds": [ME], **watch}))
        (directory / "routing.md").write_text(routing)
        # The searches have run before, an hour ago (a new one starts at its first check).
        started = {key: NOW - 3600 for key in (ME, "dms", f"mention:{ME}", f"group:{GROUP}")}
        (directory / "state.json").write_text(json.dumps({"discovery": {"last": started}}))

    def projects(self):
        return [{"id": "initiative-one", "name": "Initiative One"}, {"id": "initiative-two", "name": "Initiative Two"},
                {"id": "on-call", "name": "On Call"}]

    def _answer(self, q):
        for key in sorted(self.answer, key=len, reverse=True):
            if q.label == key or q.label.startswith(key):
                return self.answer[key]
        if q.kind == "search":
            return results()
        if q.kind == "thread":
            return {"messages": "", "pagination_info": "There are no more messages available.\n"}
        return channel()

    def read_slack(self, queries, *, prefix=""):
        self.asked.append([(q.label, dict(q.args)) for q in queries])
        return slack_reader.read_stream(stream(queries, self._answer), queries, PREFIX)

    def log(self, text):
        self.logs.append(str(text))

    def labels(self, n=-1):
        return [label for label, _ in self.asked[n]]

    def args(self, label, n=-1):
        return next(a for l, a in self.asked[n] if l == label)


def routes(directory):
    path = directory / "routes.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def watch_of(directory):
    return json.loads((directory / "watchlist.json").read_text())


def state_of(directory):
    return json.loads((directory / "state.json").read_text())


# ---------- the recorded layout ----------

def test_the_recorded_search_layout_gives_each_hit_its_author_text_and_place():
    raw = json.dumps(results(
        {"channel": "C000TEST01", "ts": "1794832360.872539", "thread": "1794391396.694169", "text": "made-up reply"},
        {"channel": "D000TEST09", "ts": "1794832347.139459", "text": "two\nlines", "who": "Bob Example", "uid": "U0BOB0001"}))
    hits = slack_reader.parse_search(raw)["hits"]
    assert [(h["channel_id"], h["ts"], h["thread_ts"], h["author_id"], h["author"], h["text"]) for h in hits] == [
        ("C000TEST01", "1794832360.872539", "1794391396.694169", "U0ANN0001", "Ann Example", "made-up reply"),
        ("D000TEST09", "1794832347.139459", "", "U0BOB0001", "Bob Example", "two\nlines")]
    assert hits[0]["workspace"] == "acme.slack.com" and hits[0]["channel"] == "#made-up" and hits[0]["has_text"]
    assert slack_reader.parse_search(json.dumps(results()))["hits"] == []


# ---------- 1. DMs and group DMs ----------

def test_dms_are_searched_and_routed_as_questions_the_persons_own_never(tmp_path):
    ctx = Ctx(tmp_path, {}, "| Match | Initiative |\n| --- | --- |\n| hedging | Initiative One |\n")
    ctx.answer["discover:search:dms"] = results(
        {"channel": "D0DIRECT01", "ts": "1799999000.000100", "text": "new hedging algo id proposal", "who": "Avery Example"},
        {"channel": "D0DIRECT01", "ts": "1799999001.000100", "text": "my own words", "uid": ME},
        {"channel": "C0GROUPDM1", "ts": "1799999002.000100", "where": "mpdm-avery--bob--me-1",
         "text": "can you look at staging logs"})

    out = router.check(ctx)

    query = ctx.args("discover:search:dms")["query"]
    assert query.startswith(f"is:dm -from:<@{ME}> after:")
    assert len(ctx.asked) == 1, "one Slack run a check"
    [h] = out["handoffs"]
    assert (h["to"], h["where"], h["kind"], h["personIn"]) == ("initiative-one", "DM", "question", True)
    assert h["url"] == "https://acme.slack.com/archives/D0DIRECT01/p1799999000000100"
    # #9: a group DM is named by its name and id, so a row can match one of them.
    assert ("Unmatched Slack message from Ann Example in group DM mpdm-avery--bob--me-1 (C0GROUPDM1) "
            "(the person is in it): can you look") in out["ask"]
    assert re.search(r"\(route sr-[0-9a-f]{8}\)$", out["ask"].splitlines()[0]), "the ask names its route id"
    assert "my own words" not in out["ask"] and all(r["text"] != "my own words" for r in routes(tmp_path))


def test_a_new_dm_or_mention_search_starts_now(tmp_path):
    ctx = Ctx(tmp_path, {})
    (tmp_path / "state.json").unlink()
    ctx.answer["discover:search:dms"] = results({"channel": "D0DIRECT01", "ts": "1799999000.000100", "text": "older"})
    out = router.check(ctx)
    assert out["handoffs"] == [] and "ask" not in out
    assert state_of(tmp_path)["discovery"]["last"]["dms"] == NOW
    ctx.now += 60
    ctx.answer["discover:search:dms"] = results({"channel": "D0DIRECT01", "ts": "1800000030.000100", "text": "newer"})
    assert "newer" in router.check(ctx)["ask"]


def test_a_dm_list_reads_only_those_and_none_reads_none(tmp_path):
    ctx = Ctx(tmp_path, {"dms": ["D0KEEP0001", "Bob Example"]})
    ctx.answer["discover:search:dms"] = results(
        {"channel": "D0KEEP0001", "ts": "1799999000.000100", "text": "kept by id"},
        {"channel": "D0OTHER001", "ts": "1799999001.000100", "text": "kept by name", "who": "Bob Example"},
        {"channel": "D0OTHER002", "ts": "1799999002.000100", "text": "not listed"})
    out = router.check(ctx)
    assert "kept by id" in out["ask"] and "kept by name" in out["ask"] and "not listed" not in out["ask"]

    none = tmp_path / "none"
    none.mkdir()
    ctx = Ctx(none, {"dms": "none"})
    router.check(ctx)
    assert "discover:search:dms" not in ctx.labels()


# ---------- 2. mentions anywhere ----------

def test_mentions_of_the_person_and_both_forms_of_a_group_are_found_routed_and_followed(tmp_path):
    ctx = Ctx(tmp_path, {"on_call": [{"mention": "@made-up-on-call", "id": GROUP, "initiative": "On Call"}]})
    ctx.answer[f"discover:search:group:{GROUP}"] = results(
        {"channel": "C0ALERTS01", "ts": "1799999100.000100", "text": f"<@{GROUP}> disk full on db-1", "uid": "B0BOT0001",
         "who": "alertbot"},
        {"channel": "C0INCID001", "ts": "1799999200.000100", "thread": "1799999150.000100",
         "text": f"<!subteam^{GROUP}> please look at the queue"})
    ctx.answer[f"discover:search:mention:{ME}"] = results(
        {"channel": "C0ELSEWH01", "ts": "1799999300.000100", "text": f"<@{ME}> can you review this?"},
        {"channel": "C0ELSEWH01", "ts": "1799999301.000100", "text": "a hit that does not name the person"})

    out = router.check(ctx)

    assert ctx.args(f"discover:search:group:{GROUP}")["query"].startswith(f"{GROUP} -from:<@{ME}> after:")
    assert ctx.args(f"discover:search:mention:{ME}")["query"].startswith(f"{ME} -from:<@{ME}> after:")
    on_call = [h for h in out["handoffs"] if h["to"] == "on-call"]
    # #9: a hand-off is readable: Slack's mention markup becomes @ and the id.
    assert sorted(h["text"] for h in on_call) == sorted([f"@{GROUP} disk full on db-1",
                                                         f"@{GROUP} please look at the queue"])
    assert all(h["kind"] == "question" for h in on_call), "the person is in the group (by default)"
    assert "can you review this?" in out["ask"] and "does not name" not in out["ask"]
    followed = {(t["channelId"], t["ts"]): t for t in watch_of(tmp_path)["threads"]}
    assert set(followed) == {("C0ALERTS01", "1799999100.000100"), ("C0INCID001", "1799999150.000100"),
                             ("C0ELSEWH01", "1799999300.000100")}
    assert abs(followed[("C0INCID001", "1799999150.000100")]["expiresAt"] - (1799999200.0001 + 14 * 86400)) < 1
    assert all(t["personIn"] for t in followed.values())
    # What came before the mention in its thread is not news.
    assert state_of(tmp_path)["threadLast"]["thread:C0INCID001:1799999150.000100"] == "1799999200.000100"

    ctx.now += 60
    ctx.answer["thread:C0INCID001:1799999150.000100"] = thread(
        {"ts": "1799999150.000100", "text": "queue is slow"},
        {"ts": "1799999200.000100", "text": f"<!subteam^{GROUP}> please look at the queue"},
        {"ts": "1799999400.000100", "text": "now it is stuck at 40k", "who": "Bob Example", "uid": "U0BOB0001"})
    again = router.check(ctx)
    [h] = again["handoffs"]
    assert (h["to"], h["text"], h["kind"]) == ("on-call", "now it is stuck at 40k", "question")
    assert h.get("followUp"), "a reply in a routed thread says which message it follows"


def test_slackbot_saying_the_person_left_the_group_makes_its_mentions_info(tmp_path):
    ctx = Ctx(tmp_path, {"on_call": [{"mention": f"<!subteam^{GROUP}>", "initiative": "On Call"}]})
    ctx.answer[f"discover:search:group:{GROUP}"] = results(
        {"channel": "D0SLACKBOT", "ts": "1799999000.000100", "uid": "USLACKBOT", "who": "Slackbot",
         "text": f"You have been removed from the <!subteam^{GROUP}> user group by <@U0OTHER01|incident>."},
        {"channel": "C0ALERTS01", "ts": "1799999100.000100", "text": f"<!subteam^{GROUP}> db-2 is slow"})
    out = router.check(ctx)
    [h] = out["handoffs"]
    assert (h["to"], h["kind"], h["personIn"]) == ("on-call", "info", False)
    assert state_of(tmp_path)["onCall"][GROUP]["member"] is False


# ---------- 3. drop without asking ----------

def test_an_ignore_row_drops_silently_and_is_logged(tmp_path):
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]},
              "| Match | Initiative |\n| --- | --- |\n| lunch | IGNORE |\n| release | Initiative One |\n")
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1800000000.000001", "text": "lunch at 12 anyone? release later"})
    out = router.check(ctx)
    assert out["handoffs"] == [] and "ask" not in out
    [r] = routes(tmp_path)
    assert (r["initiative"], r["ignored"], r["why"]) == ("ignore", True, "an ignore row in routing.md")
    assert "slack:C0CHANNEL1:1800000000.000001" in state_of(tmp_path)["seen"]


def test_small_talk_never_becomes_a_card_and_work_still_does(tmp_path):
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]})
    ctx.answer["channel:C0CHANNEL1"] = channel(
        {"ts": "1800000000.000001", "text": "thanks 🙏"},
        {"ts": "1800000000.000002", "text": "Good morning all :sunny:"},
        {"ts": "1800000000.000003", "text": ":tada: :tada:"},
        {"ts": "1800000000.000004", "text": "Congrats on the launch, Avery!"},
        {"ts": "1800000000.000005", "text": "PnL today\nEU 1,200 300\nUS -400 2,100\nAPAC 50 75"},
        {"ts": "1800000000.000006", "text": "staging deploy fails on the migration step"})
    out = router.check(ctx)
    assert out["ask"].count("Unmatched Slack message") == 1 and "staging deploy fails" in out["ask"]
    why = {r["text"]: r.get("why") for r in routes(tmp_path) if r.get("ignored")}
    assert why == {"thanks 🙏": "small talk: thanks", "Good morning all :sunny:": "small talk: greeting",
                   ":tada: :tada:": "small talk: emoji only",
                   "Congrats on the launch, Avery!": "small talk: congratulations",
                   "PnL today\nEU 1,200 300\nUS -400 2,100\nAPAC 50 75": "small talk: pasted table, no question"}
    assert router._small_talk("PnL looks off, can you check the EU desk?") == ""


# ---------- 4. question or info ----------

def test_person_in_makes_a_question_and_a_kind_column_forces_one(tmp_path):
    routing = ("| Match | Kind | Initiative |\n| --- | --- | --- |\n| forced | question | Initiative Two |\n"
               "| release | | Initiative One |\n")
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}],
                         "threads": [{"channelId": "C0CHANNEL1", "ts": "1799990000.000001", "name": "#project-chat"}]},
              routing)
    ctx.answer["channel:C0CHANNEL1"] = channel(
        {"ts": "1800000000.000001", "text": "release notes are out"},
        {"ts": "1800000000.000002", "text": f"<@{ME}> release blocked?"},
        {"ts": "1800000000.000003", "text": "forced kind here"})
    ctx.answer["thread:C0CHANNEL1:1799990000.000001"] = thread(
        {"ts": "1799990000.000001", "text": "release plan", "uid": ME, "who": "Me"},
        {"ts": "1799990100.000001", "text": "release moved to friday"})
    out = router.check(ctx)
    kinds = {h["text"]: (h["kind"], h["personIn"]) for h in out["handoffs"]}
    assert kinds["release notes are out"] == ("info", False)
    assert kinds[f"@{ME} release blocked?"] == ("question", True)
    assert kinds["forced kind here"] == ("question", False)
    assert kinds["release moved to friday"] == ("question", True), "a thread the person wrote in"
    logged = {r["text"]: r["kind"] for r in routes(tmp_path)}
    assert logged["release notes are out"] == "info"


# ---------- 5. a thread keeps its project ----------

def test_a_routed_threads_replies_keep_its_project_unless_a_thread_row_names_it(tmp_path):
    # #9 fix 3: a followed thread keeps its project. A reply's own words ("hotfix",
    # a ticket of another project) no longer move it; only a Thread row does.
    routing = ("| Match | Thread | Initiative |\n| --- | --- | --- |\n| deploy | | Initiative One |\n"
               "| #project-chat | | Initiative Two |\n| hotfix | | Initiative Two |\n")
    root = "1799999000.000001"
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                      "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread({"ts": root, "text": "deploy of the pricer tonight"})
    first = router.check(ctx)
    assert [h["to"] for h in first["handoffs"]] == ["initiative-one"]
    entry = watch_of(tmp_path)["threads"][0]
    assert (entry["project"], entry["projectTs"]) == ("Initiative One", root), "kept on the followed thread"

    ctx.now += 120
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "deploy of the pricer tonight"},
        {"ts": "1799999100.000001", "text": "merged, pricer is live", "who": "Bob Example", "uid": "U0BOB0001"},
        {"ts": "1799999100.500001", "text": "ok"},
        {"ts": "1799999101.000001", "text": "thanks"},
        {"ts": "1799999101.500001", "text": ":tada:"},
        {"ts": "1799999102.000001", "text": "this needs a hotfix first"})
    second = router.check(ctx)
    [h] = second["handoffs"]
    # "#project-chat" names only where it was said, "hotfix" is a reply's word: the thread's project wins.
    assert h["to"] == "initiative-one" and h["followUp"] == router._clock(root)
    assert "merged, pricer is live" in h["text"] and "this needs a hotfix first" in h["text"]
    sent = " ".join(h["text"] for h in second["handoffs"])
    for quiet in ("ok", "thanks", ":tada:"):
        assert quiet not in sent.split(" "), f"{quiet!r} follows the thread but makes no card"
    assert "ask" not in second
    why = {r["text"]: r.get("why") for r in routes(tmp_path) if r.get("ignored")}
    assert why == {"ok": "small talk: acknowledgement", "thanks": "small talk: thanks",
                   ":tada:": "small talk: emoji only"}, "followed, but no card"


def test_in_a_followed_thread_a_thread_row_still_decides(tmp_path):
    # The Thread cell names this thread: that row wins over the thread's project.
    routing = ("| Match | Thread | Initiative |\n| --- | --- | --- |\n"
               "| | 1799999000.000001 | Initiative Two |\n")
    root = "1799999000.000001"
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                      "expiresAt": NOW + 86400, "project": "Initiative One",
                                      "projectTs": root}]}, routing)
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "the plan"},
        {"ts": "1799999100.000001", "text": "see thread 1799999000.000001 for the plan", "who": "Bob Example",
         "uid": "U0BOB0001"})
    out = router.check(ctx)
    assert [h["to"] for h in out["handoffs"]] == ["initiative-two"]


def test_in_a_routed_thread_an_author_row_moves_nothing_but_an_ignored_author_stays_ignored(tmp_path):
    routing = ("| Match | Author | Initiative |\n| --- | --- | --- |\n| deploy | | Initiative One |\n"
               "| | Bob Example | Initiative Two |\n| | U0BOT0001 | ignore |\n")
    root = "1799999000.000001"
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                      "expiresAt": NOW + 86400}]}, routing)
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread({"ts": root, "text": "deploy of the pricer tonight"})
    assert [h["to"] for h in router.check(ctx)["handoffs"]] == ["initiative-one"]
    ctx.now += 120
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "deploy of the pricer tonight"},
        {"ts": "1799999100.000001", "text": "pricer build 14821 green", "who": "Build Bot", "uid": "U0BOT0001"},
        {"ts": "1799999101.000001", "text": "rollback plan is in the doc", "who": "Bob Example",
         "uid": "U0BOB0001"})
    second = router.check(ctx)
    assert [(h["to"], h["text"]) for h in second["handoffs"]] == [
        ("initiative-one", "rollback plan is in the doc")], "Bob's row is about who, the thread keeps its project"
    assert any(r.get("ignored") and r["text"] == "pricer build 14821 green" for r in routes(tmp_path))


# ---------- 6. Slack asks to slow down ----------

def test_a_ratelimited_read_waits_3_then_6_minutes_is_no_failure_and_catches_up(tmp_path):
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat", "since": "1799990000.000001"}],
                         "dms": "none", "mentions": False},
              "| Match | Initiative |\n| --- | --- |\n| release | Initiative One |\n")
    ctx.answer["channel:C0CHANNEL1"] = "Error: ratelimited"
    out = router.check(ctx)
    state = state_of(tmp_path)
    assert out["wait"] == {"why": "Slack asked to slow down", "until": NOW + 180}
    assert state["slowDown"]["channel:C0CHANNEL1"]["wait"] == 180
    assert state["sourceFailures"] == {} and "ask" not in out
    assert state["lastTs"] == {}, "the mark has not moved"

    ctx.now = NOW + 120
    router.check(ctx)
    assert "channel:C0CHANNEL1" not in ctx.labels(), "still waiting: not asked"

    ctx.now = NOW + 181
    out = router.check(ctx)
    assert ctx.args("channel:C0CHANNEL1")["oldest"] == "1799990000.000001", "it reads from where it stopped"
    assert state_of(tmp_path)["slowDown"]["channel:C0CHANNEL1"] == {"until": NOW + 181 + 360, "wait": 360}

    ctx.now = NOW + 181 + 361
    ctx.answer["channel:C0CHANNEL1"] = channel({"ts": "1799995000.000001", "text": "release is late"})
    out = router.check(ctx)
    assert [h["text"] for h in out["handoffs"]] == ["release is late"]
    state = state_of(tmp_path)
    assert state["slowDown"] == {} and "wait" not in out and state["sourceFailures"] == {}
    assert not any("cannot read" in line for line in ctx.logs)


def test_waits_grow_to_at_most_15_minutes_and_a_search_waits_alone(tmp_path):
    ctx = Ctx(tmp_path, {"channels": [{"id": "C0CHANNEL1", "name": "#project-chat"}]})
    ctx.answer["discover:search:dms"] = json.dumps({"ok": False, "error": "ratelimited"})
    ctx.answer["discover:search:dms"] = "{\"ok\": false, \"error\": \"ratelimited\"}"
    waits = []
    for _ in range(5):
        router.check(ctx)
        waits.append(state_of(tmp_path)["slowDown"]["discover:search:dms"]["wait"])
        assert "channel:C0CHANNEL1" in ctx.labels(), "the other reads go on"
        ctx.now = state_of(tmp_path)["slowDown"]["discover:search:dms"]["until"] + 1
    assert waits == [180, 360, 720, 900, 900]


def test_a_refused_answer_not_marked_as_an_error_is_still_ratelimited():
    q = slack_reader.Query(label="channel:C0CHANNEL1", kind="channel", args={"channel_id": "C0CHANNEL1"})
    res, _ = slack_reader.read_stream(stream([q], lambda q: {"ok": False, "error": "ratelimited"}), [q], PREFIX)
    assert res.errors["channel:C0CHANNEL1"].code == "ratelimited"
    res, _ = slack_reader.read_stream(stream([q], lambda q: "channel_not_found"), [q], PREFIX)
    assert res.errors["channel:C0CHANNEL1"].code == "slack_error"


# ---------- 7. the Author column, one hand-off a thread, the search form ----------

def test_the_author_column_alone_or_with_a_match(tmp_path):
    routing = ("| Match | Author | Initiative |\n| --- | --- | --- |\n| pr | Bob Example | Initiative Two |\n"
               "| | <@U0CAROL01> | Initiative One |\n")
    rows = router._table_lines(routing.splitlines())
    assert [(r.patterns, r.authors) for r in rows] == [(["pr"], ("bob example",)), ([], ("u0carol01",))]
    assert router._match("my pr 14821", "#dev", rows, "Bob Example", "U0BOB0001")[0].initiative == "Initiative Two"
    assert router._match("my pr 14821", "#dev", rows, "Ann Example", "U0ANN0001")[0] is None
    assert router._match("anything", "#dev", rows, "Carol Example", "U0CAROL01") == (rows[1], "author")
    assert router._match("my pr", "#dev", rows, "Bob", "U0BOB0001")[0] is None, "a name is matched whole"
    assert router._match("lunch?", "#dev", rows, "Bob Example", "U0BOB0001")[0] is None, \
        "an Author with a Match needs both"


def test_replies_of_one_thread_in_one_check_are_one_hand_off(tmp_path):
    root = "1799999000.000001"
    ctx = Ctx(tmp_path, {"threads": [{"channelId": "C0CHANNEL1", "ts": root, "name": "#project-chat",
                                      "expiresAt": NOW + 86400}]},
              "| Match | Initiative |\n| --- | --- |\n| pricer | Initiative One |\n")
    ctx.answer[f"thread:C0CHANNEL1:{root}"] = thread(
        {"ts": root, "text": "pricer is slow"},
        {"ts": "1799999001.000001", "text": "p99 at 4s", "who": "Bob Example", "uid": "U0BOB0001"},
        {"ts": "1799999002.000001", "text": "rolling back now"})
    out = router.check(ctx)
    [h] = out["handoffs"]
    assert h["messages"] == 3 and h["who"] == "Ann Example, Bob Example"
    # Each message keeps its own route id (#9), so one of them can be rerouted alone.
    ids = [router.route_id("C0CHANNEL1", ts) for ts in (root, "1799999001.000001", "1799999002.000001")]
    assert h["routeIds"] == ids
    assert h["text"] == (f"[{ids[0]}] Ann Example: pricer is slow\n[{ids[1]}] Bob Example: p99 at 4s\n"
                         f"[{ids[2]}] Ann Example: rolling back now")


def test_a_search_form_the_connector_refuses_is_swapped_for_the_other(tmp_path):
    ctx = Ctx(tmp_path, {"dms": "none", "mentions": False})
    ctx.answer["discover:search:"] = "execution_failed: parameter_validation_failed"
    router.check(ctx)
    assert "query" in ctx.args(f"discover:search:{ME}")
    del ctx.answer["discover:search:"]
    ctx.now += 60
    router.check(ctx)
    args = ctx.args(f"discover:search:{ME}")
    assert args["filters"] == f"from:<@{ME}>" and args["after"].isdigit() and "query" not in args
    assert state_of(tmp_path)["discovery"]["form"] == "filters"

"""#438 Stage B: the import of an old router's setup, read in place, and the comparison.

Everything here is made up: no real Slack content, names or ids."""
import own_home  # noqa: F401  (first: this run gets its own home)
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("slack_router_migrate_test", ROOT / "services" / "slack-router" / "migrate.py")
migrate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migrate)

PROJECTS = [{"id": "p1", "name": "Release"}, {"id": "p2", "name": "Platform"}, {"id": "p3", "name": "Partnerships"}]

OLD_MAP = """# Routing map

Some words before the table.

| Topic | Ticket | Initiative |
| --- | --- | --- |
| release notes | R-42 | Release |
| [build status](https://example.test/builds) | | Platform |
| a \\| b | | Platform |
| partner | | |
| launch | L-7 | Partnerships | extra | cells |
| release notes | R-42 | Release |
| orphan topic | | Not Here Yet |

Other column order:

| Initiative | Channel | Notes |
|:--|:--|:--|
| Platform | #build-room | kept by hand |
| Release | | nothing to match |

| Owner | Phone |
| --- | --- |
| Morgan Example | none |
"""


def old_setup(tmp_path):
    old = tmp_path / "work-hub" / "old-router"
    (old / "data").mkdir(parents=True)
    (old / "routing-map.md").write_text(OLD_MAP)
    (old / "data" / "watch.json").write_text(json.dumps({
        "channels": ["C0BUILD001", {"id": "C0LAUNCH01", "name": "#launch-room"}],
        "threads": [{"channel": "C0BUILD001", "thread_ts": "1799000000.000100"}],
        "oncall": [{"mention": "@platform-oncall", "initiative": "Platform"}],
    }))
    (old / "data" / "state.json").write_text(json.dumps({"last": {"C0BUILD001": "1799990000.000100"}}))
    return old


def digest(folder):
    return {str(p.relative_to(folder)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(folder.rglob("*")) if p.is_file()}


def routed(setup):
    """The rows the check itself routes by, in order."""
    return migrate.check._table(setup / "routing.md")


def test_dry_run_reads_every_row_and_writes_nothing(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    setup.mkdir()
    before = digest(old)

    plan = migrate.plan(old, setup, PROJECTS)

    assert digest(old) == before and list(setup.iterdir()) == []
    counts = plan["counts"]
    assert counts["read"] == 9                       # every row of the two routing tables
    assert counts["new"] == 6 and counts["unreadable"] == 3
    assert counts["new"] + counts["unreadable"] == counts["read"]
    reasons = {r["line"]: r["reason"] for r in plan["unreadable"]}
    assert reasons == {10: "the initiative cell is empty", 11: "expected 3 cells, found 5", 20: "no text to match on"}
    assert all(r["raw"] for r in plan["unreadable"])                     # the row's own text is shown
    assert counts["noProject"] == 1
    assert any("no initiative column" in n["reason"] for n in plan["notes"])   # the Owner table, said not hidden
    assert {f["file"] for f in plan["files"]} >= {"routing-map.md", "data/watch.json", "data/state.json"}
    assert [r["status"] for r in plan["rows"] if r["ok"]] == ["new"] * 6


def test_dry_run_names_an_inferred_match_column_without_changing_the_match(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    (old / "routing.md").write_text(
        "| Initiative | Owner |\n| --- | --- |\n| Platform | Alice Example |\n")
    (old / "watch.json").write_text(json.dumps({"channels": []}))

    plan = migrate.plan(old, tmp_path / "setup", [{"id": "p1", "name": "Platform"}])

    notes = [note for note in plan["notes"] if note.get("kind") == "match-columns"]
    assert notes[0]["columns"] == [{"source": "Owner", "as": "Topic", "inferred": True}]
    assert plan["rows"][0]["key"] == "alice example"


def test_skipped_supported_table_rows_are_counted_as_unreadable_and_real_headers_are_tolerated(tmp_path):
    text = """| Slack channel | Initiative | Notes |
| --- | --- | --- |
| #release | Release | old |
| Jira ticket | PR link | Initiative |
| --- | --- | --- |
| ticket 42 | PR 7 | Platform |
| Keywords / topics | Initiative | Owner |
| --- | --- | --- |
| deploy | Release | Alex |
| Pattern(s) | Initiative | Since |
| --- | --- | --- |
| outage | Platform | today |
| Owner | Initiative | Since |
| --- | --- | --- |
| Alex | Release | today |
"""
    rows, tables, notes = migrate.read_rows(text, "made-up.md")
    assert tables == 4
    assert [row["ok"] for row in rows] == [True] * 4 + [False]
    assert rows[-1]["reason"] == "no column the router can match on (topic, ticket, pull request, thread, channel)"
    assert any("no column the router can match on" in note["reason"] for note in notes)
    old = tmp_path / "old"
    old.mkdir()
    (old / "routes.md").write_text(text)
    (old / "watch.json").write_text('{"channels":[]}')
    planned = migrate.plan(old, tmp_path / "setup")
    assert planned["counts"]["read"] == 5 and planned["counts"]["unreadable"] == 1


def test_import_keeps_order_duplicates_links_and_pipes_and_the_old_files(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    before = digest(old)

    done = migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)

    assert digest(old) == before
    rows = routed(setup)
    assert [r[1] for r in rows] == ["Release", "Platform", "Platform", "Release", "Not Here Yet", "Platform"]
    assert "https://example.test/builds" in rows[1][0] and "build status" in rows[1][0]
    assert "a | b" in rows[2][0]
    assert "#build-room" in rows[5][0]
    assert done["watchAdded"] == {"channels": 2, "threads": 1, "on_call": 1}
    watch = json.loads((setup / "watchlist.json").read_text())
    assert watch["threads"][0] == {"channel": "C0BUILD001", "thread_ts": "1799000000.000100",
                                   "channelId": "C0BUILD001", "ts": "1799000000.000100"}
    assert json.loads((setup / "state.json").read_text())["lastTs"] == {"C0BUILD001": "1799990000.000100"}
    record = json.loads((setup / "import.json").read_text())
    assert len(record["unreadable"]) == 3 and record["source"] == str(old)


def test_import_again_adds_new_rows_in_place_and_never_overwrites_a_row_changed_here(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    again = migrate.plan(old, setup, PROJECTS)
    assert again["counts"]["new"] == 0 and again["counts"]["same"] == 6 and again["counts"]["clashes"] == 0

    # Here: one row changed, one removed, one made by hand. There: one learned, one changed.
    text = (setup / "routing.md").read_text()
    text = text.replace("| a \\| b | | Platform |", "| a \\| b | | Release |")
    text = text.replace("| orphan topic | | Not Here Yet |\n", "")
    text = text.replace("| release notes | R-42 | Release |", "| hand made | | Partnerships |\n| release notes | R-42 | Release |", 1)
    (setup / "routing.md").write_text(text)
    source = (old / "routing-map.md").read_text()
    source = source.replace("| a \\| b | | Platform |", "| a \\| b | | Platform |\n| learned later | | Partnerships |")
    source = source.replace("| [build status](https://example.test/builds) | | Platform |",
                            "| [build status](https://example.test/builds) | | Release |")
    (old / "routing-map.md").write_text(source)

    plan = migrate.plan(old, setup, PROJECTS)
    counts = plan["counts"]
    assert counts["new"] == 1 and counts["changedHere"] == 1 and counts["removedHere"] == 1 and counts["clashes"] == 1
    assert plan["clashes"][0]["why"] == "the old router changed this row" and not plan["clashes"][0]["taken"]
    migrate.apply(plan, now=1_800_000_100)
    rows = routed(setup)
    assert [r[1] for r in rows] == [
        "Partnerships",      # hand made
        "Release",
        "Platform",          # the clash is left as it is here
        "Release",           # changed here: kept
        "Partnerships",      # newly learned row stays at its old-map anchor
        "Release",
        "Platform",
    ]
    assert "learned later" in rows[4][0] and "hand made" in rows[0][0]

    taken = migrate.plan(old, setup, PROJECTS, take=[plan["clashes"][0]["key"]])
    migrate.apply(taken, now=1_800_000_200)
    assert routed(setup)[2][1] == "Release"


def test_imports_old_thread_projects_and_undo_removes_them(tmp_path):
    old = old_setup(tmp_path)
    old_state_path = old / "data" / "state.json"
    old_state = json.loads(old_state_path.read_text())
    root, ts = "C0BUILD001:1799990000.000100", "1799990000.000100"
    old_state["threadRoutes"] = {
        root: {"initiative": "Platform", "ts": ts, "at": 1_799_990_000.0},
        "not-a-thread-key": {"initiative": "Ignored"},
    }
    old_state_path.write_text(json.dumps(old_state))
    original_old = digest(old)
    setup = tmp_path / "setup"

    planned = migrate.plan(old, setup, PROJECTS)
    assert planned["counts"]["threadRoutes"] == 1

    applied = migrate.apply(planned, now=1_800_000_000)
    state = json.loads((setup / "state.json").read_text())
    assert applied["threadRoutes"] == 1
    assert state["threadRoutes"][root]["initiative"] == "Platform"
    assert state["threadRoutes"][root]["ts"] == ts
    assert digest(old) == original_old

    migrate.undo(setup, applied["backup"])
    assert not (setup / "state.json").exists()


def test_imported_thread_projects_survive_the_first_check(tmp_path):
    # Review 16: check.py keeps a routed thread only while its "at" is a number of the last 14 days.
    import importlib.util
    spec = importlib.util.spec_from_file_location("slack_router_check_prune", ROOT / "services" / "slack-router" / "check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    now = 1_800_000_000
    old = old_setup(tmp_path)
    old_state_path = old / "data" / "state.json"
    old_state = json.loads(old_state_path.read_text())
    recent = now - 3 * 86400
    old_state["threadRoutes"] = {
        "C0BUILD001:1799990000.000100": "Platform",                                    # the plain form: no time
        "C0BUILD001:1799990000.000200": {"initiative": "Platform"},                    # no time
        "C0BUILD001:1799990000.000300": {"initiative": "Platform", "at": "2027-01-13T10:00:00Z"},  # text, recent
        "C0BUILD001:1799990000.000400": {"initiative": "Platform", "at": now - 40 * 86400},        # too old
        "C0BUILD001:1799990000.000500": {"initiative": "Platform", "at": "last week"},             # unreadable
        "C0BUILD001:1799990000.000600": {"initiative": "Platform", "at": recent},                  # kept as it is
    }
    old_state_path.write_text(json.dumps(old_state))
    setup = tmp_path / "setup"

    planned = migrate.plan(old, setup, PROJECTS)
    assert planned["counts"]["threadRoutes"] == 6
    assert migrate.apply(planned, now=now)["threadRoutes"] == 6

    routes = json.loads((setup / "state.json").read_text())["threadRoutes"]
    text_time = 1799834400.0                                                           # 2027-01-13T10:00:00Z
    assert now - 14 * 86400 <= text_time <= now
    assert [routes[f"C0BUILD001:1799990000.000{n}00"]["at"] for n in range(1, 7)] == \
        [now, now, text_time, now, now, recent]
    # what the check does to them, a minute later and again on the 13th day
    for later in (now + 60, now + 13 * 86400):
        cutoff = later - 14 * 86400
        kept = {k for k, v in routes.items() if isinstance(v, dict) and check._recent(v.get("at"), cutoff)}
        assert len(kept) == (6 if later == now + 60 else 4), kept      # the two older ones age out on their own time


def test_undo_puts_the_map_back_and_can_itself_be_undone(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    setup.mkdir()
    (setup / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| mine | Release |\n")
    mine = (setup / "routing.md").read_text()
    (setup / "state.json").write_text('{"lastTs":{"C0OTHER01":"1790000000.000001"}}\n')
    state_before = (setup / "state.json").read_text()

    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    imported = (setup / "routing.md").read_text()
    assert imported != mine and "| mine | Release |" in imported
    undone = migrate.undo(setup, now=1_800_000_050)
    assert (setup / "routing.md").read_text() == mine and not (setup / "import.json").exists()
    assert (setup / "state.json").read_text() == state_before
    migrate.undo(setup, undone["kept"], now=1_800_000_060)
    assert (setup / "routing.md").read_text() == imported
    assert json.loads((setup / "state.json").read_text())["lastTs"] == {
        "C0OTHER01": "1790000000.000001", "C0BUILD001": "1799990000.000100"}
    assert len(migrate.backups(setup)) == 3


def test_export_round_trips(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    out = tmp_path / "exported"
    out.mkdir()
    (out / "routing.md").write_text(migrate.export(setup))

    second = tmp_path / "second"
    migrate.apply(migrate.plan(out, second, PROJECTS), now=1_800_000_000)

    assert routed(second) == routed(setup)
    assert migrate.export(second) == migrate.export(setup)


def test_import_preserves_the_existing_document_and_first_match_order(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    setup.mkdir()
    original = """# Hand written routing

Keep this note between tables.

| Topic | Initiative |
| --- | --- |
| alpha | a | Platform |
| beta | Release |

This note comes after the first table.

| Owner | Phone |
| --- | --- |
| Morgan Example | none |
"""
    (setup / "routing.md").write_text(original)
    plan = migrate.plan(old, setup, PROJECTS)
    migrate.apply(plan, now=1_800_000_000)
    result = (setup / "routing.md").read_text()
    assert "Keep this note between tables." in result
    assert "This note comes after the first table." in result
    assert "| Owner | Phone |" in result and "| Morgan Example | none |" in result
    routes = routed(setup)
    assert routes[0] == (["alpha | a"], "Platform")
    assert [row[0][0] for row in routes[:2]] == ["alpha | a", "beta"]


def test_reimport_inserts_a_learned_specific_route_before_the_broader_anchor(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    (old / "routing-map.md").write_text(
        "| Topic | Initiative |\n| --- | --- |\n| deploy | Release |\n| outage | Platform |\n")
    projects = PROJECTS + [{"id": "p4", "name": "Billing"}]
    migrate.apply(migrate.plan(old, setup, projects), now=1_800_000_000)
    source = (old / "routing-map.md").read_text().replace(
        "| outage | Platform |", "| outage billing | Billing |\n| outage | Platform |")
    (old / "routing-map.md").write_text(source)

    migrate.apply(migrate.plan(old, setup, projects), now=1_800_000_100)

    rows = routed(setup)
    topics = [row[0][0] for row in rows]
    assert topics.index("outage billing") < topics.index("outage")
    assert migrate.check._route("outage billing api", "#ops", rows) == "Billing"


def test_reimport_keeps_rows_when_the_old_table_header_changes(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    (old / "routing-map.md").write_text(
        "| Topic | Initiative |\n| --- | --- |\n| deploy | Release |\n| outage | Platform |\n| api | Platform |\n")
    projects = PROJECTS + [{"id": "p4", "name": "Billing"}]
    migrate.apply(migrate.plan(old, setup, projects), now=1_800_000_000)
    (old / "routing-map.md").write_text(
        "| Topic | Initiative | Notes |\n| --- | --- | --- |\n"
        "| deploy | Release | old |\n| outage billing | Billing | new |\n"
        "| outage | Platform | old |\n| api | Platform | old |\n")

    planned = migrate.plan(old, setup, projects)
    assert not planned["unsafe"]
    migrate.apply(planned, now=1_800_000_100)

    topics = [row[0][0] for row in routed(setup)]
    assert topics[:4] == ["deploy", "outage billing", "outage", "api"]


def test_import_refuses_if_the_written_routes_do_not_match_the_plan(tmp_path):
    from unittest import mock

    old, setup = old_setup(tmp_path), tmp_path / "setup"
    setup.mkdir()
    original_map = "| Match | Initiative |\n| --- | --- |\n| mine | Release |\n"
    (setup / "routing.md").write_text(original_map)
    original_builder = migrate._preserved_plan_text

    def corrupted_builder(*args):
        text, expected = original_builder(*args)
        return text.replace("| mine | Release |", ""), expected

    with mock.patch.object(migrate, "_preserved_plan_text", side_effect=corrupted_builder):
        planned = migrate.plan(old, setup, PROJECTS)
    assert planned["unsafe"]
    try:
        migrate.apply(planned, now=1_800_000_000)
    except ValueError as error:
        assert "would not preserve" in str(error)
    else:
        raise AssertionError("unsafe import plan was written")
    assert (setup / "routing.md").read_text() == original_map
    assert not migrate.backups(setup)


def test_reimport_places_a_new_top_row_before_the_next_imported_route(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    (old / "routing-map.md").write_text(
        "| Topic | Initiative |\n| --- | --- |\n| deploy | Release |\n| outage | Platform |\n")
    projects = PROJECTS + [{"id": "p4", "name": "Billing"}]
    migrate.apply(migrate.plan(old, setup, projects), now=1_800_000_000)
    (old / "routing-map.md").write_text(
        "| Topic | Initiative |\n| --- | --- |\n| outage billing | Billing |\n| deploy | Release |\n| outage | Platform |\n")

    migrate.apply(migrate.plan(old, setup, projects), now=1_800_000_100)

    rows = routed(setup)
    topics = [row[0][0] for row in rows]
    assert topics.index("outage billing") < topics.index("deploy")
    assert migrate.check._route("outage billing api", "#ops", rows) == "Billing"


def test_a_folder_with_nothing_to_read_says_so(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    plan = migrate.plan(empty, tmp_path / "setup", PROJECTS)
    assert plan["counts"]["read"] == 0 and len(plan["problems"]) == 2
    assert "is not a folder" in migrate.plan(tmp_path / "missing", tmp_path / "setup")["problems"][0]


def _routes(setup, entries):
    with open(setup / "routes.jsonl", "a") as handle:
        for ts, text, initiative in entries:
            handle.write(json.dumps({"ts": ts, "channel": "C0BUILD001", "who": "Morgan Example", "where": "#build-room",
                                     "text": text, "initiative": initiative, "at": 1_800_000_000}) + "\n")


def test_comparison_uses_the_old_routers_log_when_it_keeps_one(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    (old / "data" / "routed.jsonl").write_text(
        json.dumps({"ts": "1800000001.000100", "initiative": "Release"}) + "\n"
        + "2026-12-02 routed 1800000002.000100 to Platform\n")
    _routes(setup, [("1800000001.000100", "release notes", "Release"),
                    ("1800000002.000100", "partner question", ""),
                    ("1800000003.000100", "later message", "Platform")])

    result = migrate.compare(setup)

    assert result["basis"] == "log" and result["files"] == ["data/routed.jsonl"]
    assert result["counts"] == {"messages": 3, "same": 1, "differ": 1, "notCompared": 1}
    assert result["rows"][0]["result"] == "different" and result["rows"][0]["old"] == "Platform"
    log = setup / "_hub" / "comparison.jsonl"
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(records) == 3
    assert records[0]["basis"] == "log" and records[0]["source"] == str(old)
    assert {record["ts"]: record["result"] for record in records} == {
        "1800000001.000100": "same", "1800000002.000100": "different",
        "1800000003.000100": "not compared",
    }
    migrate.compare(setup)
    assert len(log.read_text().splitlines()) == 3  # repeated comparisons do not duplicate a message
    assert "1 differently" in migrate.daily_line(setup, 1_800_000_100)


def test_comparison_without_a_log_says_so_and_compares_against_the_old_map(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    _routes(setup, [("1800000001.000100", "release notes are out", "Release"),
                    ("1800000002.000100", "orphan topic again", "Platform")])

    result = migrate.compare(setup)

    assert result["basis"] == "map" and "keeps no routing log" in result["note"]
    assert result["counts"] == {"messages": 2, "same": 1, "differ": 1, "notCompared": 0}
    assert migrate.compare(tmp_path / "never-imported")["basis"] == "none"


def test_map_comparison_routes_the_text_the_router_read_not_the_readable_one(tmp_path):
    # ED-473: the route log shows "@bob" but the Router routed "<@U0BOB0001|bob>": an old row
    # matching the id routes the same message the same way, so it is not counted as different.
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    (old / "routing-map.md").write_text(OLD_MAP.replace("| partner | | |", "| U0BOB0001 | | Release |"))
    with open(setup / "routes.jsonl", "a") as handle:
        handle.write(json.dumps({"ts": "1800000001.000100", "channel": "C0OTHER001", "who": "Ann Example",
                                 "where": "#elsewhere", "text": "@bob can you check",
                                 "routedText": "<@U0BOB0001|bob> can you check",
                                 "initiative": "Release", "at": 1_800_000_000}) + "\n")

    result = migrate.compare(setup)

    assert result["basis"] == "map"
    assert result["counts"] == {"messages": 1, "same": 1, "differ": 0, "notCompared": 0}
    assert result["rows"][0]["text"] == "@bob can you check"


def test_map_comparison_uses_full_text_on_call_fallback_and_project_name_aliases(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    (old / "routing-map.md").write_text("| Topic | Initiative |\n| --- | --- |\n| needle-at-the-end | p1 |\n")
    (old / "data" / "watch.json").write_text(json.dumps({
        "channels": ["C0BUILD001"], "threads": [],
        "oncall": [{"mention": "@release-oncall", "initiative": "p1"}],
    }))
    migrate.apply(migrate.plan(old, setup, [{"id": "p1", "name": "Release"}]), now=1_800_000_000)
    (setup / "watchlist.json").write_text(json.dumps({
        "channels": [], "threads": [],
        "on_call": [{"mention": "@router-only", "initiative": "Platform"}],
    }))
    _routes(setup, [
        ("1800000001.000100", "x" * 140 + "needle-at-the-end", "Release"),
        ("1800000002.000100", "Please help @release-oncall", "Release"),
        ("1800000003.000100", "Please help @router-only", "Platform"),
    ])

    result = migrate.compare(setup)

    assert result["basis"] == "map"
    assert result["counts"] == {"messages": 3, "same": 2, "differ": 1, "notCompared": 0}


def test_comparison_deduplicates_by_channel_and_timestamp_and_replaces_not_compared(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    _routes(setup, [("1800000001.000100", "release notes", "Release"),
                    ("1800000001.000100", "wrong duplicate", "Platform"),
                    ("1800000001.000100", "other channel", "Release")])
    # The other channel is a distinct message even when its timestamp is the same.
    route_file = setup / "routes.jsonl"
    rows = [json.loads(line) for line in route_file.read_text().splitlines()]
    rows[2]["channel"] = "C0OTHER01"
    route_file.write_text("".join(json.dumps(row) + "\n" for row in rows))

    first = migrate.compare(setup)
    log = setup / "_hub" / "comparison.jsonl"
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert first["counts"]["messages"] == 2
    assert len(records) == 2 and len({(r["channel"], r["ts"]) for r in records}) == 2

    # A comparison can arrive before the old router has written its decision.
    (old / "data" / "routed.jsonl").write_text(json.dumps({"ts": "1800000009.000100", "initiative": "Release"}) + "\n")
    route_file.write_text(json.dumps(rows[0]) + "\n")
    log.unlink()
    pending = migrate.compare(setup)
    assert pending["rows"][0]["result"] == "not compared"
    (old / "data" / "routed.jsonl").write_text(json.dumps({"ts": rows[0]["ts"], "initiative": "Release"}) + "\n")
    updated = migrate.compare(setup)
    assert updated["rows"][0]["result"] == "same"
    records = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(records) == 1 and records[0]["result"] == "same"


def test_old_route_log_uses_channel_as_part_of_the_message_key(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    (old / "data" / "routed.jsonl").write_text(
        json.dumps({"channel": "C0BUILD001", "ts": "1800000001.000100", "initiative": "Release"}) + "\n"
        + json.dumps({"channel": "C0OTHER01", "ts": "1800000001.000100", "initiative": "Platform"}) + "\n")
    _routes(setup, [("1800000001.000100", "release notes", "Release"),
                    ("1800000001.000100", "platform update", "Platform")])
    route_path = setup / "routes.jsonl"
    rows = [json.loads(line) for line in route_path.read_text().splitlines()]
    rows[1]["channel"] = "C0OTHER01"
    route_path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    result = migrate.compare(setup)

    assert result["counts"]["same"] == 2 and result["counts"]["differ"] == 0
    assert {row["channel"]: row["old"] for row in result["rows"]} == {
        "C0BUILD001": "Release", "C0OTHER01": "Platform"}


def test_old_route_log_matches_a_channel_name_to_the_message_location(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    (old / "data" / "routed.jsonl").write_text(
        json.dumps({"channel": "ops", "ts": "1800000001.000100", "initiative": "Release"}) + "\n"
        + json.dumps({"channel": "alerts", "ts": "1800000001.000100", "initiative": "Platform"}) + "\n")
    _routes(setup, [("1800000001.000100", "release notes", "Release"),
                    ("1800000001.000100", "platform update", "Platform")])
    route_path = setup / "routes.jsonl"
    rows = [json.loads(line) for line in route_path.read_text().splitlines()]
    rows[0]["where"] = "#ops"
    rows[1]["channel"], rows[1]["where"] = "C0OTHER01", "#alerts"
    route_path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    result = migrate.compare(setup)

    assert result["counts"]["same"] == 2 and result["counts"]["notCompared"] == 0


def test_unique_timestamp_fallback_counts_distinct_channels_not_duplicate_log_lines(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    duplicate = {"channel": "ops", "ts": "1800000001.000100", "initiative": "Release"}
    (old / "data" / "routed.jsonl").write_text(json.dumps(duplicate) + "\n" + json.dumps(duplicate) + "\n")
    _routes(setup, [("1800000001.000100", "release notes", "Release")])
    route_path = setup / "routes.jsonl"
    row = json.loads(route_path.read_text())
    row["channel"], row["where"] = "C0DIFFERENT", "#unmapped"
    route_path.write_text(json.dumps(row) + "\n")

    result = migrate.compare(setup)

    assert result["counts"]["same"] == 1 and result["counts"]["notCompared"] == 0


def test_comparison_log_keeps_at_most_5000_records(tmp_path):
    setup = tmp_path / "setup"
    rows = [{"ts": f"{1_800_000_000 + n}.000100", "channel": "C0BUILD001",
             "old": "Release", "new": "Release", "result": "same"} for n in range(5001)]

    migrate._log_comparisons(setup, rows, "map", "old-router")

    log = setup / "_hub" / "comparison.jsonl"
    assert len(log.read_text().splitlines()) == 5000


# ---------- through the hub: POST /api/services/action ----------

import unittest
from unittest import mock

import dashboard
import service_hub
from tests.test_services import Hub


class ActionRoutes(Hub):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(service_hub, "SERVICE_DIRS", [ROOT / "services"])
        p.start()
        self.addCleanup(p.stop)
        self.old = old_setup(self.base)
        code = self.base / "old-router-code"
        code.mkdir()
        projects = [{"id": "p-old", "name": "Old Router", "path": str(code), "home": str(self.old)},
                    {"id": "p1", "name": "Release", "path": ""}]
        p = mock.patch.object(dashboard, "load_projects", lambda: [dict(x) for x in projects])
        p.start()
        self.addCleanup(p.stop)
        self.dir = self.state / "services" / "slack-router"

    def act(self, action, **args):
        return self.call("POST", "/api/services/action", {"name": "slack-router", "action": action, "args": args})

    def test_project_home_and_code_roots_collapse_when_nested_either_way(self):
        cases = [
            ({"home": self.base, "path": self.base / "code"}, self.base),
            ({"home": self.base / "home", "path": self.base}, self.base),
        ]
        for project, expected in cases:
            with self.subTest(project=project):
                self.assertEqual(service_hub._project_folders(project), [str(expected)])

    def test_action_can_preview_import_export_and_undo(self):
        before = digest(self.old)
        code, got = self.act("sources")
        self.assertEqual(code, 200)
        self.assertEqual([p["id"] for p in got["result"]["initiatives"]], ["p-old"])
        self.assertIsNone(got["result"]["last"])

        code, got = self.act("preview", project="p-old")
        self.assertEqual((code, got["result"]["counts"]["new"], got["result"]["counts"]["read"]), (200, 6, 9))
        self.assertTrue(got["result"]["previewToken"])
        self.assertNotIn("text", got["result"])
        self.assertFalse((self.dir / "routing.md").exists())          # a dry run writes nothing

        code, got = self.act("import", project="p-old", previewToken=got["result"]["previewToken"])
        self.assertEqual(code, 200)
        self.assertTrue(got["result"]["backup"])
        self.assertEqual(len(routed(self.dir)), 6)
        self.assertEqual(self.act("sources")[1]["result"]["last"]["counts"]["new"], 6)

        code, got = self.act("export")
        self.assertEqual(got["result"]["text"], migrate.export(self.dir))

        code, got = self.act("undo")
        self.assertEqual(code, 200)
        self.assertEqual(routed(self.dir), [])
        self.assertEqual(digest(self.old), before)                     # the old setup was only ever read

    def test_refusals(self):
        self.assertEqual(self.act("preview")[0], 400)                  # no source chosen
        self.assertEqual(self.act("preview", folder=str(self.base / "nowhere"))[1]["result"]["counts"]["read"], 0)
        self.assertEqual(self.act("import", folder=str(self.old))[0], 400)  # dry run token required
        self.assertEqual(self.act("nothing")[0], 400)
        self.assertEqual(self.act("undo")[0], 400)                     # no copy to put back
        self.assertEqual(self.call("POST", "/api/services/action", {"name": "nope", "action": "sources"})[0], 404)
        self.exp = False
        self.assertEqual(self.act("sources")[0], 403)

    def test_apply_and_undo_are_refused_while_a_check_runs(self):
        token = self.act("preview", project="p-old")[1]["result"]["previewToken"]
        with service_hub._RUN_LOCK:
            service_hub._RUNNING.add("slack-router")
        try:
            code, got = self.act("import", project="p-old", previewToken=token)
            self.assertEqual(code, 400)
            self.assertIn("check of this Service is running", got["message"])
            self.assertFalse((self.dir / "routing.md").exists())
            self.assertEqual(self.act("undo", name="x")[0], 400)
            self.assertEqual(self.act("export")[0], 200)               # reading is not held back
            self.assertEqual(self.act("preview", project="p-old")[0], 200)
        finally:
            with service_hub._RUN_LOCK:
                service_hub._RUNNING.discard("slack-router")
        # the refusal did not spend the dry run: the same token applies once the check is over
        self.assertEqual(self.act("import", project="p-old", previewToken=token)[0], 200)
        self.assertFalse(service_hub.running("slack-router"))          # and the slot is free again

    def test_no_check_starts_while_an_import_writes(self):
        token = self.act("preview", project="p-old")[1]["result"]["previewToken"]
        seen = []
        mod_apply = {}

        def spying(planned, *a, **k):
            seen.append(service_hub.run_check("slack-router", force=True))
            return mod_apply["fn"](planned, *a, **k)

        code, got = self.act("sources")                                # loads the actions module
        actions = next(m for _, m in service_hub._MODULES.values() if hasattr(m, "do_import"))
        mod_apply["fn"] = actions.migrate.apply
        with mock.patch.object(actions.migrate, "apply", spying):
            self.assertEqual(self.act("import", project="p-old", previewToken=token)[0], 200)
        self.assertEqual(seen, [None])                                 # the check was held off

    def test_a_token_applies_once_and_not_after_15_minutes(self):
        token = self.act("preview", project="p-old")[1]["result"]["previewToken"]
        self.assertEqual(self.act("import", project="p-old", previewToken=token)[0], 200)
        code, got = self.act("import", project="p-old", previewToken=token)
        self.assertEqual(code, 400)                                    # the same token a second time
        self.assertIn("Run a dry run", got["message"])

        self.act("undo", name=self.act("sources")[1]["result"]["backups"][0])
        token = self.act("preview", project="p-old")[1]["result"]["previewToken"]
        actions = next(m for _, m in service_hub._MODULES.values() if hasattr(m, "do_import"))
        later = actions.time.monotonic() + 15 * 60 + 1
        with mock.patch.object(actions.time, "monotonic", return_value=later):
            code, got = self.act("import", project="p-old", previewToken=token)
        self.assertEqual(code, 400)                                    # 15 minutes and a second later
        self.assertIn("Run a dry run", got["message"])

    def test_apply_refuses_a_plan_that_changed_after_the_dry_run(self):
        preview = self.act("preview", project="p-old")[1]["result"]
        source_map = self.old / "routing-map.md"
        source_map.write_text(source_map.read_text() + "\n| newly added | Release |\n")

        code, got = self.act("import", project="p-old", previewToken=preview["previewToken"])

        self.assertEqual(code, 400)
        self.assertIn("changed after the dry run", got["message"])
        self.assertFalse((self.dir / "routing.md").exists())


def test_one_comparison_line_a_day_while_both_run(tmp_path):
    from types import SimpleNamespace

    old, setup = old_setup(tmp_path), tmp_path / "setup"
    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    (setup / "watchlist.json").write_text(json.dumps({"channels": [{"id": "C0BUILD001", "name": "#build-room"}],
                                                      "threads": [], "personIds": ["U0PERSON1"]}))
    asked = []

    class Ctx:
        dir, in_hours, now = setup, True, 1_800_000_000

        def __init__(self):
            self.messages, self.lines = [], []

        def projects(self):
            return PROJECTS

        def log(self, text):
            self.lines.append(text)

        def read_slack(self, queries, *, prefix=""):
            answers = {queries[0].label: {"messages": self.messages}}
            return SimpleNamespace(answers=answers, errors={}, tokens=1, cost=0.0), prefix

    ctx = Ctx()
    ctx.messages = [SimpleNamespace(ts="1800000000.000100", author="Morgan Example", text="release notes R-42"),
                    SimpleNamespace(ts="1800000000.000100", author="Morgan Example", text="release notes R-42"),
                    SimpleNamespace(ts="1800000001.000100", author="Taylor Example", text="orphan topic here")]
    first = migrate.check.check(ctx)
    route_log = [json.loads(line) for line in (setup / "routes.jsonl").read_text().splitlines()]
    assert len(route_log) == 2
    ctx.messages = [SimpleNamespace(ts="1800000001.000100", author="Taylor Example", text="orphan topic here")]
    ctx.now += 3600
    same_day = migrate.check.check(ctx) or {}
    assert len((setup / "routes.jsonl").read_text().splitlines()) == 2
    ctx.messages = []
    ctx.now += 86400 - 7200
    next_day = migrate.check.check(ctx)
    again = migrate.check.check(ctx) or {}

    assert "last 24 hours" not in first.get("ask", "") and "last 24 hours" not in same_day.get("ask", "")
    assert "Old router and Slack Router, last 24 hours: 2 messages, 2 routed the same, 0 differently." in next_day["ask"]
    assert "last 24 hours" not in again.get("ask", "")

"""#438 Stage B: the import of an old router's setup, read in place, and the comparison.

Everything here is made up: no real Slack content, names or ids."""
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
        "Partnerships",      # learned later: new, right after the row it follows in the old map
        "Release",
        "Platform",
    ]
    assert "learned later" in rows[4][0] and "hand made" in rows[0][0]

    taken = migrate.plan(old, setup, PROJECTS, take=[plan["clashes"][0]["key"]])
    migrate.apply(taken, now=1_800_000_200)
    assert routed(setup)[2][1] == "Release"


def test_undo_puts_the_map_back_and_can_itself_be_undone(tmp_path):
    old, setup = old_setup(tmp_path), tmp_path / "setup"
    setup.mkdir()
    (setup / "routing.md").write_text("| Match | Initiative |\n| --- | --- |\n| mine | Release |\n")
    mine = (setup / "routing.md").read_text()

    migrate.apply(migrate.plan(old, setup, PROJECTS), now=1_800_000_000)
    imported = (setup / "routing.md").read_text()
    assert imported != mine and "| mine | Release |" in imported
    undone = migrate.undo(setup, now=1_800_000_050)
    assert (setup / "routing.md").read_text() == mine and not (setup / "import.json").exists()
    migrate.undo(setup, undone["kept"], now=1_800_000_060)
    assert (setup / "routing.md").read_text() == imported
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

"""tools/measure_exploration_reads.py: what a cheap reader would save, and
how much the task agents and POs already hand to it (#320, #457)."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import measure_exploration_reads as mer  # noqa: E402

TZ = timezone.utc
START = datetime(2026, 11, 20, tzinfo=TZ)
END = datetime(2026, 11, 27, tzinfo=TZ)
OWNER_SID = "11111111-1111-1111-1111-111111111111"
PO_SID = "22222222-2222-2222-2222-222222222222"


def _at(minutes: int) -> str:
    return (START + timedelta(hours=1, minutes=minutes)).isoformat().replace("+00:00", "Z")


class Transcript:
    """Rows of a Claude transcript: assistant tool calls and their results."""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.n = 0

    def user(self, text: str) -> "Transcript":
        self.rows.append({"type": "user", "timestamp": _at(self.n),
                          "message": {"role": "user", "content": text}})
        return self

    def call(self, tool: str, inp: dict, result: str, ctx: int = 10000,
             model: str = "claude-opus-5-5") -> "Transcript":
        self.n += 1
        cid = f"toolu_{self.n}"
        self.rows.append({"type": "assistant", "requestId": f"req_{self.n}", "timestamp": _at(self.n),
                          "message": {"model": model, "usage": {"input_tokens": 1,
                                                                 "cache_read_input_tokens": ctx - 1,
                                                                 "output_tokens": 100},
                                      "content": [{"type": "tool_use", "id": cid, "name": tool,
                                                   "input": inp}]}})
        self.rows.append({"type": "user", "timestamp": _at(self.n),
                          "message": {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": cid, "content": result}]}})
        return self

    def say(self, text: str, ctx: int = 10000, model: str = "claude-opus-5-5") -> "Transcript":
        self.n += 1
        self.rows.append({"type": "assistant", "requestId": f"req_{self.n}", "timestamp": _at(self.n),
                          "message": {"model": model, "usage": {"input_tokens": ctx, "output_tokens": 50},
                                      "content": [{"type": "text", "text": text}]}})
        return self

    def write(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(r) for r in self.rows) + "\n", encoding="utf-8")
        return path


def _subagent(main: Path, name: str, agent_type: str, model: str, ctx: int, answer: str) -> None:
    folder = main.parent / main.stem / "subagents"
    Transcript().call("Read", {"file_path": "/r/a.py"}, "x" * 400, ctx=ctx, model=model) \
        .say(answer, ctx=ctx + 100, model=model).write(folder / f"agent-{name}.jsonl")
    (folder / f"agent-{name}.meta.json").write_text(json.dumps({"agentType": agent_type}),
                                                     encoding="utf-8")


def _home(root: Path) -> dict[str, Path]:
    """A fake home: one task room (an owner), one PO room, their transcripts."""
    rooms = root / ".ensemble" / "rooms"
    rooms.mkdir(parents=True)
    (rooms / "room-task.json").write_text(json.dumps({
        "id": "room-task", "no": 7, "title": "Motor", "projectId": "p1", "launched": True,
        "taskDir": str(root / "task"),
        "participants": [{"kind": "agent", "agent": "claude", "role": "owner",
                          "sessionId": OWNER_SID}]}), encoding="utf-8")
    (rooms / "room-po.json").write_text(json.dumps({
        "id": "room-po", "title": "PO", "participants": [
            {"kind": "agent", "agent": "claude", "role": "po", "sessionId": PO_SID}]}),
        encoding="utf-8")
    project = root / "EnsembleProjects" / "Proj"
    project.mkdir(parents=True)
    (project / "project.json").write_text(json.dumps({"id": "p1", "poRoomId": "room-po"}),
                                          encoding="utf-8")
    transcripts = root / ".claude" / "projects" / "-x"
    owner = Transcript().user("You are 'claude', the engineer. Begin.")
    # A sweep a reader could take: 4 exploration calls over 3 files, no edit.
    owner.call("Bash", {"command": "grep -n reader dashboard.py"}, "y" * 4000)
    owner.call("Bash", {"command": "sed -n 1,200p dashboard.py"}, "y" * 8000)
    owner.call("Read", {"file_path": "/r/hub.py", "offset": 10, "limit": 50}, "y" * 6000)
    owner.call("Grep", {"pattern": "nudge", "path": "/r"}, "y" * 2000)
    owner.call("Edit", {"file_path": "/r/hub.py", "old_string": "a", "new_string": "b"}, "ok")
    owner.say("done")
    owner_path = owner.write(transcripts / f"{OWNER_SID}.jsonl")
    po_path = Transcript().user("You are the PO.").say("plan").write(transcripts / f"{PO_SID}.jsonl")
    _subagent(owner_path, "a1", mer.READER_AGENT, "claude-haiku-5-5", 3000, "a" * 800)
    _subagent(owner_path, "a2", mer.READER_AGENT, "claude-haiku-5-5", 5000, "a" * 1200)
    _subagent(owner_path, "a3", "general-purpose", "claude-opus-5-5", 40000, "g" * 20000)
    _subagent(po_path, "b1", "Explore", "claude-opus-5-5", 30000, "e" * 4000)
    return {"owner": owner_path, "po": po_path}


class ShellClass(unittest.TestCase):
    def test_a_command_that_writes_a_file_is_not_reading(self):
        # Review 1, finding 2: an in-place edit or a redirect is not a sweep.
        for command in ("sed -i s/a/b/ a.py", "sed --in-place=.bak s/a/b/ a.py",
                        "grep x a.py > out.txt", "cat a.py >> b.py", "echo hi 1> x.txt"):
            self.assertEqual(mer.shell_class(command), "other", command)
        self.assertEqual(mer.shell_class("grep -n x a.py 2>&1 | head"), "search")
        # Review 2, finding 2: any stream, any command, with or without a space.
        for command in ("git show HEAD:a.py > b.py", "git grep x > out.txt", "grep x a.py 2> err.txt",
                        "grep x a.py &> out.txt", "cat a.py >>log"):
            self.assertEqual(mer.shell_class(command), "other", command)
        for command in ("grep x a.py 2>/dev/null", "grep '>' a.py"):
            self.assertEqual(mer.shell_class(command), "search", command)
        # Review 3, finding 2: a file named like the null device is a file;
        # an escaped > and a quoted null device are not.
        for command in ("grep x a.py 2>/dev/null.txt", "grep x a.py 2>nul.log"):
            self.assertEqual(mer.shell_class(command), "other", command)
        for command in ("grep a\\>b a.py", "grep x a.py 2>'/dev/null'"):
            self.assertEqual(mer.shell_class(command), "search", command)

    def test_reads_searches_git_and_others(self):
        self.assertEqual(mer.shell_class("sed -n 1,40p dashboard.py"), "dump")
        self.assertEqual(mer.shell_class("cat a.py | head -5"), "dump")
        self.assertEqual(mer.shell_class("grep -n foo a.py | wc -l"), "search")
        self.assertEqual(mer.shell_class("git log --oneline -3"), "git")
        self.assertEqual(mer.shell_class("git show HEAD:dashboard.py"), "dump")
        self.assertEqual(mer.shell_class("cd repo && rg nudge"), "search")
        self.assertEqual(mer.shell_class("grep foo a.py > out.txt; python3 x.py"), "other")
        self.assertEqual(mer.shell_class("python3 -m pytest -q"), "other")
        self.assertEqual(mer.shell_class("git commit -m x"), "other")


class Sweeps(unittest.TestCase):
    def test_a_run_of_reads_is_one_sweep_and_an_edit_ends_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = _home(Path(tmp))
            conv = mer.scan_claude(paths["owner"], "owner", {})
            runs = mer.sweeps(conv)
            self.assertEqual([len(r) for r in runs], [4])
            self.assertEqual(conv.edited, {"hub.py"})
            priced = mer.price_sweep(runs[0], conv.edited, 15000, 600)
            # The Read of hub.py, which the session edits, stays in the parent.
            self.assertEqual((priced["calls"], priced["movedCalls"], priced["keptCalls"]), (4, 3, 1))
            self.assertEqual(priced["droppedTurns"], 2)
            self.assertEqual(priced["targets"], 2)
            self.assertEqual(priced["movedBytes"], 14000)
            self.assertGreater(priced["parentSaved"], 0)
            self.assertGreater(priced["readerTokens"], 4 * 15000)


class EditsAndSearches(unittest.TestCase):
    def test_multiedit_paths_are_edited_and_one_file_searches_are_one_target(self):
        # Review 1, findings 1 and 4.
        self.assertEqual(mer.edited_names({"edits": [{"file_path": "/r/A.py"},
                                                     {"file_path": "/r/b.py"}]}), {"a.py", "b.py"})
        self.assertEqual(mer.edited_names({"notebook_path": "/r/n.ipynb"}), {"n.ipynb"})
        with tempfile.TemporaryDirectory() as tmp:
            t = Transcript().user("You are 'claude', the engineer.")
            t.call("MultiEdit", {"edits": [{"file_path": "/r/A.py", "old_string": "a", "new_string": "b"},
                                           {"file_path": "/r/b.py", "old_string": "a", "new_string": "b"}]},
                   "ok")
            for pattern in ("x", "y", "z"):
                t.call("Grep", {"pattern": pattern, "path": "/r/c.py"}, "y" * 900)
            t.call("Read", {"file_path": "/r/a.py"}, "y" * 900)
            t.call("Read", {"file_path": "/r/b.py"}, "y" * 900)
            conv = mer.scan_claude(t.write(Path(tmp) / "s.jsonl"), "owner", {})
        self.assertEqual(conv.edited, {"a.py", "b.py"})
        runs = mer.sweeps(conv)
        priced = mer.price_sweep(runs[0], conv.edited, 15000, 600)
        # Three patterns in c.py are one file; the edited a.py and b.py stay in the parent.
        self.assertEqual((priced["movedCalls"], priced["keptCalls"], priced["targets"]), (3, 2, 1))

    def test_searches_of_edited_files_stay_in_the_parent_but_a_listing_moves(self):
        # Review 2, finding 1.
        with tempfile.TemporaryDirectory() as tmp:
            t = Transcript().user("You are 'claude', the engineer.")
            t.call("MultiEdit", {"edits": [{"file_path": "/r/hub.py", "old_string": "a",
                                            "new_string": "b"}]}, "ok")
            t.call("Grep", {"pattern": "a", "path": "/r/hub.py"}, "y" * 900)
            t.call("Grep", {"pattern": "b", "path": "/r/hub.py"}, "y" * 900)
            t.call("Bash", {"command": "grep -n c hub.py"}, "y" * 900)
            t.call("Bash", {"command": "find . -name hub.py"}, "y" * 900)
            t.call("Read", {"file_path": "/r/other.py"}, "y" * 900)
            conv = mer.scan_claude(t.write(Path(tmp) / "s.jsonl"), "owner", {})
        runs = mer.sweeps(conv)
        priced = mer.price_sweep(runs[0], conv.edited, 15000, 600)
        self.assertEqual((priced["calls"], priced["keptCalls"], priced["movedCalls"]), (5, 3, 2))

    def test_a_codex_sweep_is_priced_from_its_recorded_calls(self):
        # Codex calls keep no input: the scoped flag is what pricing reads.
        turn = mer.Turn("1", None)
        turn.calls = [{"tool": "shell", "cls": "search", "targets": {"hub.py"}, "bytes": 900,
                       "scoped": True},
                      {"tool": "shell", "cls": "search", "targets": {"hub.py"}, "bytes": 900,
                       "scoped": False},
                      {"tool": "shell", "cls": "dump", "targets": {"other.py"}, "bytes": 900}]
        priced = mer.price_sweep([turn], {"hub.py"}, 15000, 600)
        self.assertEqual((priced["keptCalls"], priced["movedCalls"]), (1, 2))

    def test_a_search_of_an_edited_file_and_a_folder_moves(self):
        # Review 3, findings 1 and 3: a folder besides the edited file is a
        # real search; a pattern that reads like a listing word is not a listing.
        with tempfile.TemporaryDirectory() as tmp:
            t = Transcript().user("You are 'claude', the engineer.")
            t.call("Edit", {"file_path": "/r/hub.py", "old_string": "a", "new_string": "b"}, "ok")
            for pattern in ("x", "y", "z"):
                t.call("Bash", {"command": f"grep -rn {pattern} hub.py src/"}, "y" * 900)
            t.call("Bash", {"command": "grep -n find hub.py"}, "y" * 900)
            t.call("Bash", {"command": "grep -n ls hub.py"}, "y" * 900)
            conv = mer.scan_claude(t.write(Path(tmp) / "s.jsonl"), "owner", {})
        priced = mer.price_sweep(mer.sweeps(conv)[0], conv.edited, 15000, 600)
        self.assertEqual((priced["calls"], priced["keptCalls"], priced["movedCalls"]), (5, 2, 3))

    def test_a_relative_file_with_no_extension_uses_the_transcript_cwd(self):
        # Review 3, finding 4: the scan runs elsewhere; the row's cwd places it.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "Makefile").write_text("all:\n", encoding="utf-8")
            t = Transcript().user("You are 'claude', the engineer.")
            for pattern in ("a", "b", "c"):
                t.call("Grep", {"pattern": pattern, "path": "Makefile"}, "y" * 900)
            for row in t.rows:
                row["cwd"] = tmp
            conv = mer.scan_claude(t.write(Path(tmp) / "s.jsonl"), "owner", {})
        targets = {frozenset(c["targets"]) for turn in mer.sweeps(conv)[0] for c in turn.calls}
        self.assertEqual(targets, {frozenset({"makefile"})})

    def test_a_file_with_no_extension_is_one_target(self):
        # Review 2, finding 4.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "Makefile").write_text("all:\n", encoding="utf-8")
            targets = {mer.search_target({"pattern": p, "path": f"{tmp}/Makefile"}) for p in "abc"}
            self.assertEqual(targets, {"makefile"})
            self.assertEqual(len({mer.search_target({"pattern": p, "path": tmp}) for p in "abc"}), 3)


class ReaderRuns(unittest.TestCase):
    def test_one_request_written_as_several_rows_is_counted_once(self):
        # Review 1, finding 3: each content block of a response is its own row,
        # all carrying the same usage.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "agent-x.jsonl"
            usage = {"input_tokens": 1000, "output_tokens": 200}
            rows = [{"type": "assistant", "requestId": "req_1", "timestamp": _at(1),
                     "message": {"model": "claude-haiku-5-5", "usage": usage,
                                 "content": [{"type": kind, "text": "a"}]}}
                    for kind in ("thinking", "text", "tool_use", "text")]
            path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            run = mer._subagent_run(path, START, END)
        self.assertEqual(run["tokens"], 1200)


    def test_runs_by_role_type_and_model_po_included(self):
        with tempfile.TemporaryDirectory() as tmp:
            _home(Path(tmp))
            sub = mer.reader_runs(Path(tmp), START, END)
        rows = {(r["role"], r["type"], r["model"]): r["runs"] for r in sub["byKind"]}
        self.assertEqual(rows, {("owner", mer.READER_AGENT, "haiku"): 2,
                                ("owner", "general-purpose", "opus"): 1,
                                ("po", "Explore", "opus"): 1})
        # Base and answer come from the reader runs only, not the big Opus ones.
        self.assertEqual(sub["sampledFrom"], mer.READER_AGENT)
        self.assertEqual(sub["medianBase"], 4000)
        self.assertEqual(sub["medianAnswer"], 250)

    def test_without_reader_runs_all_runs_are_sampled(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = _home(Path(tmp))
            for meta in paths["owner"].parent.glob("*/subagents/*.meta.json"):
                if mer.READER_AGENT in meta.read_text():
                    meta.with_suffix("").with_suffix(".jsonl").unlink()
                    meta.unlink()
            sub = mer.reader_runs(Path(tmp), START, END)
        self.assertEqual(sub["sampledFrom"], "all")
        self.assertEqual(sub["subagents"], 2)

    def test_runs_outside_the_window_do_not_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            _home(Path(tmp))
            sub = mer.reader_runs(Path(tmp), END, END + timedelta(days=1))
        self.assertEqual(sub["subagents"], 0)
        self.assertEqual(mer.reader_runs_line(sub),
                         f"Reader runs ({mer.READER_AGENT}): none. Other subagents: none.")

    def test_the_command_prints_one_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            _home(Path(tmp))
            argv = ["measure_exploration_reads.py", "--home", tmp, "--reader-runs",
                    "--days", "7", "--end", END.isoformat()]
            out = io.StringIO()
            with mock.patch.object(sys, "argv", argv), redirect_stdout(out):
                self.assertEqual(mer.main(), 0)
        lines = out.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(f"Reader runs ({mer.READER_AGENT}): owner haiku 2 (", lines[0])
        self.assertIn("po Explore opus 1 (", lines[0])
        self.assertIn("owner general-purpose opus 1 (", lines[0])


class Report(unittest.TestCase):
    def test_headline_and_reader_line_lead_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            _home(Path(tmp))
            report = mer.measure(Path(tmp), START, END)
        self.assertEqual(set(report["totals"]), {"claude/owner"})   # the PO's turns stay out
        self.assertEqual(report["sweeps"]["claude/owner"]["qualifying"], 1)
        self.assertEqual(report["assumptions"]["readerBaseTokens"], 4000)
        self.assertGreater(report["savedShare"], 0)
        text = mer._markdown(report)
        first, _, second = text.splitlines()[:3]
        self.assertTrue(first.startswith("**Tokens a reader could still take: "))
        self.assertIn("(bar after 3 days live: below 10%)", first)
        self.assertTrue(second.startswith(f"Reader runs ({mer.READER_AGENT}): owner haiku 2"))

    def test_a_reviewer_sweep_counts_too_but_its_git_diff_does_not(self):
        # P505: every agent reads through the reader, reviewers included. The diff
        # under review is read with git, which is not part of any sweep.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _home(root)
            room = root / ".ensemble" / "rooms" / "room-task.json"
            data = json.loads(room.read_text())
            data["participants"].append({"kind": "agent", "agent": "claude", "role": "reviewer",
                                         "sessionId": "rev-1"})
            room.write_text(json.dumps(data), encoding="utf-8")
            review = Transcript().user("You are 'claude', the reviewer on a small software team.")
            review.call("Bash", {"command": "git diff main...HEAD"}, "d" * 30000)
            review.call("Bash", {"command": "grep -n nudge dashboard.py"}, "y" * 4000)
            review.call("Read", {"file_path": "/r/hub.py"}, "y" * 8000)
            review.call("Bash", {"command": "sed -n 1,200p tools/x.py"}, "y" * 6000)
            review.say("Verdict: approve")
            review.write(root / ".claude" / "projects" / "-x" / "rev-1.jsonl")
            report = mer.measure(root, START, END)
        self.assertEqual(report["sweeps"]["claude/reviewer"]["qualifying"], 1)
        self.assertEqual(report["sweeps"]["claude/reviewer"]["movedBytes"], 18000)

if __name__ == "__main__":
    unittest.main()

"""The reminder at the sweep and Explore on Haiku (#457).

* reader_nudge.py counts a session's reads and searches in a row (Read, Grep,
  Glob, a shell line that only prints or searches files) and, from the third
  over two targets with no edit, says in one line to hand the rest to the
  reader; again every ``--every`` calls; an edit, another tool call, a git
  history command or a new prompt ends the run; reads of a file the session
  edited do not count; it speaks only with ENSEMBLE_READER_NUDGE set and never
  blocks or changes a call;
* the hub registers it in the task and PO settings (not an adopted session's)
  and sets the variable only where the reader is given (owner, PO room; never
  a reviewer, never with cheapReader off);
* the same launches get Explore redefined on Haiku with read-only tools
  (``--agents``), not on Windows;
* the brief says when: 3+ reads or searches over 2+ files you will not edit.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dashboard  # noqa: E402
import ensemble_app  # noqa: E402
import reader_nudge as rn  # noqa: E402

ON = {rn.ENV: "1"}


def _bash(command: str) -> tuple[str, dict]:
    return "Bash", {"command": command}


def _read(path: str, **extra) -> tuple[str, dict]:
    return "Read", {"file_path": path, **extra}


class ShellKinds(unittest.TestCase):
    def test_reading_lines(self):
        for command in ("cat a.py", "sed -n 10,40p dashboard.py", "grep -n foo x.py 2>&1 | head -5",
                        'cd "/x y" && sed -n 1,20p a.py; grep -rn y .', "rtk grep foo",
                        "A=1 head x", 'grep "a|b" f.py', "ls -la; wc -l a b",
                        "git show HEAD:a.py", "git grep -n foo", "find . -name '*.py'"):
            self.assertEqual(rn.shell_kind(command), "explore", command)

    def test_anything_else(self):
        for command in ("sed -i s/a/b/ x.py", "echo hi > x.txt", "git log --oneline",
                        "git diff main", "python3 - <<'EOF'\nprint(1)\nEOF", "cat a.py && rm b",
                        "pytest -q", "find . | xargs grep foo", "", "grep 'unclosed"):
            self.assertEqual(rn.shell_kind(command), "other", command)

    def test_output_sent_to_a_file_is_not_reading(self):
        # Review 2, finding 2: a redirect anywhere in the line, any stream.
        for command in ("git show HEAD:a.py > b.py", "git grep x > out.txt", "grep x a.py 2> err.txt",
                        "grep x a.py &> out.txt", "cat a.py >| b.py", "grep x a.py >>log",
                        "cd r && sed -n 1,9p a.py > /tmp/x"):
            self.assertTrue(rn.writes_file(command), command)
            self.assertEqual(rn.shell_kind(command), "other", command)
        for command in ("grep x a.py 2>/dev/null", "grep x a.py 2>&1 | head", "grep x a.py >/dev/null",
                        "grep '>' a.py", 'grep "a > b" a.py', "cat a.py 2>&-", "dir 2>nul"):
            self.assertFalse(rn.writes_file(command), command)
        self.assertEqual(rn.shell_kind("grep x a.py 2>/dev/null"), "explore")
        # Review 3, finding 2: whole redirection words, escapes and quotes.
        for command in ("grep x a.py 2>/dev/null.txt", "grep x a.py 2>nul.log", "echo x >&out.txt",
                        "grep x a.py 2>NUL.txt"):
            self.assertTrue(rn.writes_file(command), command)
        for command in ("grep a\\>b a.py", "grep x a.py 2>'/dev/null'", 'grep x a.py >"/dev/null"',
                        "grep x a.py >&2", "grep -- '->' a.py"):
            self.assertFalse(rn.writes_file(command), command)


class Steps(unittest.TestCase):
    def run_calls(self, calls, after=3, every=8, state=None):
        state = {} if state is None else state
        return [rn.step(state, tool, inp, after, every) for tool, inp in calls], state

    def test_the_third_read_over_two_files_is_reminded_once_then_every_eight(self):
        calls = [_bash("grep -n foo a.py"), _read("/r/b.py"), _bash("sed -n 1,9p c.py")]
        calls += [_read(f"/r/f{i}.py") for i in range(13)]
        notes, state = self.run_calls(calls)
        said = [i + 1 for i, n in enumerate(notes) if n]
        self.assertEqual(said, [3, 11])
        self.assertIn("3 reads/searches in a row over 3 files", notes[2])
        self.assertIn("subagent_type `ensemble-reader:reader`", notes[2])
        self.assertIn("lines you will edit or quote", notes[2])
        self.assertEqual(state["run"], 16)

    def test_one_target_read_three_times_is_not_a_sweep(self):
        notes, _ = self.run_calls([_read("/r/a.py", offset=1), _read("/r/a.py", offset=400),
                                   _bash("sed -n 800,900p a.py")])
        self.assertEqual(notes, [None, None, None])

    def test_an_edit_or_another_call_ends_the_run(self):
        for breaker in (("Edit", {"file_path": "/r/z.py"}), _bash("pytest -q"),
                        _bash("git log -3"), ("Agent", {"subagent_type": "ensemble-reader:reader"}),
                        ("mcp__ensemble__chat_send", {"message": "x"})):
            notes, state = self.run_calls([_read("/r/a.py"), _read("/r/b.py"), breaker,
                                           _read("/r/c.py"), _read("/r/d.py")])
            self.assertEqual(notes, [None] * 5, breaker)
            self.assertEqual(state["run"], 2)

    def test_neutral_calls_keep_the_run(self):
        notes, _ = self.run_calls([_read("/r/a.py"), ("ToolSearch", {"query": "x"}),
                                   ("TodoWrite", {}), _read("/r/b.py"), _read("/r/c.py")])
        self.assertTrue(notes[-1])

    def test_reads_of_a_file_the_session_edited_do_not_count(self):
        notes, state = self.run_calls([("Edit", {"file_path": "/r/dashboard.py"}),
                                       _read("/r/dashboard.py", offset=10),
                                       _bash("sed -n 1,40p dashboard.py"),
                                       _read("/r/Dashboard.py"), _read("/r/a.py")])
        self.assertEqual(notes, [None] * 5)
        self.assertEqual(state["run"], 1)
        self.assertEqual(state["edited"], ["dashboard.py"])
        # Review 2, finding 1: searching the edited file is work on it too; a
        # listing that names it is still about other files.
        notes, _ = self.run_calls([_bash("grep -n foo dashboard.py"),
                                   ("Grep", {"pattern": "foo", "path": "/r/dashboard.py"}),
                                   _read("/r/b.py"), _read("/r/c.py")], state=dict(state))
        self.assertEqual([bool(n) for n in notes], [False, False, False, True])   # a.py, b.py, c.py
        notes, _ = self.run_calls([_bash("find . -name dashboard.py"), _read("/r/b.py")],
                                  state=dict(state))
        self.assertEqual([bool(n) for n in notes], [False, True])   # a.py, find, b.py

    def test_searches_of_files_a_multiedit_wrote_keep_the_run_quiet(self):
        # Review 2, finding 1: Grep of an edited file, twice, then one other read.
        multi = ("MultiEdit", {"edits": [{"file_path": "/r/hub.py", "old_string": "a",
                                          "new_string": "b"}]})
        notes, state = self.run_calls([multi, ("Grep", {"pattern": "a", "path": "/r/hub.py"}),
                                       ("Grep", {"pattern": "b", "path": "/r/hub.py"}),
                                       _read("/r/other.py")])
        self.assertEqual(notes, [None] * 4)
        self.assertEqual(state["run"], 1)

    def test_a_search_of_an_edited_file_and_more_is_still_a_search(self):
        # Review 3, finding 1: hub.py was edited, but src/ (or the whole tree) was searched.
        edit = ("Edit", {"file_path": "/r/hub.py"})
        for line in ("grep -rn {} hub.py src/", "rg {} hub.py .", "grep -n {} hub.py src"):
            notes, state = self.run_calls([edit] + [_bash(line.format(p)) for p in "xyz"])
            self.assertTrue(notes[3], line)
            self.assertEqual(state["run"], 3)
        for line in ("grep -n {} hub.py", "grep -c {} hub.py", "grep -A 3 {} hub.py",
                     "grep -e {} hub.py", "cat hub.py | grep {}", "git grep -n {} -- hub.py"):
            self.assertTrue(rn.scoped_to_files(line.format("x")), line)
        for line in ("rg x", "git grep x", "grep x .", "find . -name hub.py", "ls hub.py",
                     "git ls-files hub.py", "grep -rn x hub.py src/"):
            self.assertFalse(rn.scoped_to_files(line), line)

    def test_a_pattern_named_like_a_listing_is_not_a_listing(self):
        # Review 3, finding 3: searching the edited file for "find" and "ls".
        notes, state = self.run_calls([("Edit", {"file_path": "/r/hub.py"}),
                                       _bash("grep -n find hub.py"), _bash("rg -n ls hub.py"),
                                       _read("/r/other.py")])
        self.assertEqual(notes, [None] * 4)
        self.assertEqual(state["run"], 1)

    def test_a_file_on_disk_with_no_extension_is_one_target(self):
        # Review 2, finding 4: Makefile, Dockerfile, LICENSE are files, not folders.
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "Makefile").write_text("all:\n", encoding="utf-8")
            Path(tmp, "src").mkdir()
            state: dict = {}
            notes = [rn.step(state, "Grep", {"pattern": p, "path": "Makefile"}, cwd=tmp) for p in "abc"]
            notes.append(rn.step(state, "Grep", {"pattern": "d", "path": f"{tmp}/Makefile"}))
            self.assertEqual(notes, [None] * 4)
            self.assertEqual(state["targets"], ["makefile"])
            state = {}
            notes = [rn.step(state, "Grep", {"pattern": p, "path": "src"}, cwd=tmp) for p in "abc"]
            self.assertTrue(notes[2])

    def test_every_file_a_multiedit_or_notebookedit_writes_counts_as_edited(self):
        # Review 1, finding 1: MultiEdit's per-edit paths, the real shape.
        multi = ("MultiEdit", {"edits": [{"file_path": "/r/A.py", "old_string": "a", "new_string": "b"},
                                         {"file_path": "/r/sub/b.py", "old_string": "c",
                                          "new_string": "d"}]})
        notebook = ("NotebookEdit", {"notebook_path": "/r/n.ipynb", "new_source": "x"})
        notes, state = self.run_calls([multi, notebook, _read("/r/a.py"), _read("/r/sub/B.py"),
                                       _bash("sed -n 1,9p b.py"), _read("/r/n.ipynb"),
                                       _read("/r/a.py", offset=50)])
        self.assertEqual(notes, [None] * 7)
        self.assertEqual(state["edited"], ["a.py", "b.py", "n.ipynb"])
        self.assertEqual(state["run"], 0)

    def test_searches_of_one_file_are_one_target(self):
        # Review 1, finding 4: other patterns in the same file are the same file.
        greps = [("Grep", {"pattern": p, "path": "/r/dashboard.py"}) for p in ("a", "b", "c", "d")]
        notes, state = self.run_calls(greps)
        self.assertEqual(notes, [None] * 4)
        self.assertEqual(state["targets"], ["dashboard.py"])
        # A folder search spans many files: each pattern is its own target.
        notes, _ = self.run_calls([("Grep", {"pattern": p, "path": "/r/src"}) for p in "abc"])
        self.assertTrue(notes[2])
        notes, _ = self.run_calls([("Grep", {"pattern": "a", "path": "/r/x.py"}),
                                   ("Glob", {"pattern": "**/*.md"}), _read("/r/x.py")])
        self.assertTrue(notes[2])

    def test_an_image_read_is_not_reading_code(self):
        notes, state = self.run_calls([_read("/r/a.py"), _read("/r/b.py"), _read("/r/shot.png"),
                                       _read("/r/c.py")])
        self.assertEqual(notes, [None] * 4)


class Handle(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def event(self, tool, inp, session="s1", name="PostToolUse"):
        data = {"hook_event_name": name, "session_id": session, "tool_name": tool,
                "tool_input": inp, "tool_response": {"stdout": "x"}}
        return rn.handle(data, self.dir, environ=ON)

    def test_state_lives_per_session_and_a_new_prompt_ends_the_run(self):
        self.assertIsNone(self.event(*_read("/r/a.py")))
        self.assertIsNone(self.event(*_read("/r/b.py")))
        self.assertIsNone(self.event(*_read("/r/a.py"), session="s2"))
        out = self.event(*_read("/r/c.py"))
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("[hub] 3 reads/searches", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(sorted(os.listdir(self.dir)), ["s1.json", "s2.json"])
        self.assertIsNone(rn.handle({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                                     "prompt": "[from the PO] go"}, self.dir, environ=ON))
        self.assertIsNone(self.event(*_read("/r/d.py")))
        self.assertIsNone(self.event(*_read("/r/e.py")))

    def test_silent_without_the_variable_or_a_session(self):
        data = {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Read",
                "tool_input": {"file_path": "/r/a.py"}}
        self.assertIsNone(rn.handle(data, self.dir, environ={}))
        self.assertEqual(os.listdir(self.dir), [])
        self.assertIsNone(rn.handle({**data, "session_id": ""}, self.dir, environ=ON))
        self.assertIsNone(rn.handle("junk", self.dir, environ=ON))
        self.assertIsNone(rn.handle({**data, "hook_event_name": "PreToolUse"}, self.dir, environ=ON))

    def test_a_subagents_calls_are_neither_reminded_nor_counted(self):
        # PO pre-merge check: the reader's and Explore's calls reach the hook
        # under the parent's session_id, told apart by agent_id.
        def read(name, agent=""):
            data = {"hook_event_name": "PostToolUse", "session_id": "s1", "tool_name": "Read",
                    "tool_input": {"file_path": f"/r/{name}"}}
            return rn.handle({**data, "agent_id": agent} if agent else data, self.dir, environ=ON)
        self.assertEqual([read(f"x{i}.py", agent="a1b2") for i in range(5)], [None] * 5)
        self.assertEqual(os.listdir(self.dir), [])
        self.assertIsNone(read("a.py"))
        self.assertIsNone(read("b.py"))
        self.assertIsNone(read("y.py", agent="a1b2"))
        self.assertTrue(read("c.py"))                       # the parent's own third read
        state = json.loads(Path(self.dir, "s1.json").read_text(encoding="utf-8"))
        self.assertEqual(state["run"], 3)

    def test_a_broken_state_file_starts_over_and_old_files_are_pruned(self):
        Path(self.dir, "s1.json").write_text("{not json", encoding="utf-8")
        old = Path(self.dir, "old.json")
        old.write_text("{}", encoding="utf-8")
        past = time.time() - 4 * 86400
        os.utime(old, (past, past))
        self.assertIsNone(self.event(*_read("/r/a.py")))
        self.assertTrue(old.exists())          # pruned only when a session starts
        self.event(*_read("/r/a.py"), session="new")
        self.assertFalse(old.exists())
        self.assertEqual(json.loads(Path(self.dir, "s1.json").read_text())["run"], 1)

    def test_main_never_fails_and_prints_only_the_reminder(self):
        script = str(ROOT / "reader_nudge.py")
        env = {**os.environ, rn.ENV: "1"}
        outs = []
        for name in ("a.py", "b.py", "c.py"):
            data = json.dumps({"hook_event_name": "PostToolUse", "session_id": "m1",
                               "tool_name": "Read", "tool_input": {"file_path": f"/r/{name}"}})
            done = subprocess.run([sys.executable, script, "--state", self.dir], input=data.encode(),
                                  capture_output=True, env=env, timeout=30)
            self.assertEqual(done.returncode, 0)
            outs.append(done.stdout.decode())
        self.assertEqual(outs[:2], ["", ""])
        self.assertIn("additionalContext", json.loads(outs[2])["hookSpecificOutput"])
        blocker = Path(self.dir, "a-file")
        blocker.write_text("", encoding="utf-8")      # a state folder that cannot be made
        for stdin, argv in ((b"not json", ["--state", self.dir]), (b"{}", []),
                            (b'{"hook_event_name":"PostToolUse","session_id":"x","tool_name":"Read"}',
                             ["--state", str(blocker / "sub")])):
            done = subprocess.run([sys.executable, script, *argv], input=stdin,
                                  capture_output=True, env=env, timeout=30)
            self.assertEqual((done.returncode, done.stdout), (0, b""), argv)
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}"))), \
                mock.patch.dict(os.environ, {rn.ENV: ""}):
            self.assertEqual(rn.main(["--state", self.dir]), 0)


def _settings(**over) -> dict:
    return {**dashboard._SETTINGS_DEFAULTS, **over}


class HubWiring(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.settings = _settings()
        for p in (mock.patch.object(dashboard, "load_settings", side_effect=lambda: self.settings),
                  mock.patch.object(dashboard, "load_projects",
                                    return_value=[{"id": "p1", "poRoomId": "room-po"}]),
                  mock.patch.object(dashboard, "_rtk_task_room", return_value=False),
                  mock.patch.object(dashboard, "READER_PLUGIN_DIR", self.tmp / "reader" / "ensemble-reader"),
                  mock.patch.object(dashboard, "READER_NUDGE_DIR", self.tmp / "reader" / "nudge"),
                  mock.patch.object(dashboard, "TASK_CLAUDE_SETTINGS", self.tmp / "task.json"),
                  mock.patch.object(dashboard, "USAGE_CLAUDE_SETTINGS", self.tmp / "usage.json"),
                  mock.patch.object(dashboard, "PO_CLAUDE_SETTINGS", self.tmp / "po.json"),
                  mock.patch.object(dashboard.shutil, "which", return_value="claude")):
            p.start()
            self.addCleanup(p.stop)
        self.task = {"id": "room-t", "launched": True}
        self.po = {"id": "room-po", "launched": True}

    @staticmethod
    def nudges(path: Path) -> dict:
        hooks = json.loads(path.read_text(encoding="utf-8"))["hooks"]
        return {event: [h["command"] for e in entries for h in e["hooks"]
                        if "reader_nudge" in h["command"]
                        and not e.get("matcher") and not h.get("async")]
                for event, entries in hooks.items()}

    def test_every_settings_file_registers_it_after_every_call(self):
        dashboard._rtk_task_wiring(self.task, "claude", "engineer")
        dashboard._rtk_task_wiring(self.po, "claude", "")
        dashboard._rtk_task_wiring({"id": "room-a"}, "claude", "engineer")
        # P505: an adopted room (the usage settings) gets the reminder too.
        for path in (dashboard.TASK_CLAUDE_SETTINGS, dashboard.PO_CLAUDE_SETTINGS,
                     dashboard.USAGE_CLAUDE_SETTINGS):
            found = self.nudges(path)
            self.assertEqual(len(found["PostToolUse"]), 1, path)
            self.assertEqual(len(found["UserPromptSubmit"]), 1, path)
            command = found["PostToolUse"][0]
            self.assertIn("reader_nudge.py", command)
            self.assertIn(f'--state "{dashboard.READER_NUDGE_DIR.as_posix()}"', command)
        # The read cap's own hook is still first for Read.
        hooks = json.loads(dashboard.TASK_CLAUDE_SETTINGS.read_text(encoding="utf-8"))["hooks"]
        self.assertIn("task_tool_hook", hooks["PostToolUse"][0]["hooks"][0]["command"])

    def test_the_variable_and_explore_on_haiku_wherever_the_reader_is(self):
        # P505: every Claude launch, a reviewer's and an adopted room's too.
        for room, role in ((self.task, "engineer"), (self.po, ""), (self.task, "reviewer"),
                           ({"id": "room-a"}, "engineer")):
            args, env, _ = dashboard._rtk_task_wiring(room, "claude", role)
            self.assertEqual(env.get(dashboard.READER_NUDGE_ENV), "1")
            agents = json.loads(args[args.index("--agents") + 1])
            self.assertEqual(list(agents), ["Explore"])
            self.assertEqual(agents["Explore"]["model"], "haiku")
            self.assertEqual(agents["Explore"]["tools"], ["Read", "Grep", "Glob"])
            self.assertIn("file:line", agents["Explore"]["prompt"])
        args, env, _ = dashboard._rtk_task_wiring(self.task, "codex", "engineer")
        self.assertNotIn(dashboard.READER_NUDGE_ENV, env)   # Codex has no hooks
        self.assertNotIn("--agents", args)
        self.settings = _settings(cheapReader=False)
        args, env, _ = dashboard._rtk_task_wiring(self.task, "claude", "engineer")
        self.assertNotIn(dashboard.READER_NUDGE_ENV, env)
        self.assertNotIn("--agents", args)

    def test_no_agents_argument_on_windows(self):
        with mock.patch.object(dashboard.os, "name", "nt"):
            args, env, _ = dashboard._rtk_task_wiring(self.task, "claude", "engineer")
        self.assertNotIn("--agents", args)
        self.assertIn("--plugin-dir", args)
        self.assertEqual(env.get(dashboard.READER_NUDGE_ENV), "1")

    def test_the_brief_is_a_rule_and_the_app_runs_the_script(self):
        for brief in dashboard.READER_BRIEF.values():
            self.assertTrue(brief.startswith("Rule: read through the cheap reader"))
            self.assertIn("The only exception: the exact lines you are about to edit or quote", brief)
        self.assertIn("grep, sed and cat in the shell are reading too", dashboard.READER_BRIEF["claude"])
        self.assertIn("read the diff under review yourself, in full", dashboard.READER_REVIEW_BRIEF)
        self.assertIn("never judges the change", dashboard.READER_REVIEW_BRIEF)
        self.assertIn("reader_nudge", ensemble_app.SCRIPTS)
        self.assertEqual(rn.READER, dashboard.READER_AGENT)


if __name__ == "__main__":
    unittest.main()

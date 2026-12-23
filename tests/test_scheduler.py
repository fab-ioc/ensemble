"""#499 (P547 phase 3): the scheduler helper (scheduler.py) and the hub's side
of it (scheduler_hub.py).

The program itself, against a terminal host of its own: it serves, names what
is due, writes nothing, comes back after a crash, is ended when it hangs, and
is one per state folder. Then the hub's side: whose turn it is, the restart
drain, and what each job does with what it was named. That the looks miss
nothing is tests/test_scheduler_looks.py.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import board
import chatroom
import dashboard
import digest
import experimental
import indexer
import rotation
import scheduler
import scheduler_hub as hub
from backends import get_backend, ptyhost
from test_ptyhost import _reap_when_it_exits
from test_scheduler_looks import Line, blocked

ROOT = Path(__file__).resolve().parent.parent


def until(what, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError(f"not in {timeout} s: {hub.health()}\n{the_log()[-3000:]}")


def the_log() -> str:
    log = dashboard.DASHBOARD_DIR / "logs" / "scheduler.log"
    return log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""


class Asked:
    """The hub's jobs, noted instead of run (``live`` is the real one)."""

    def __init__(self, case):
        self.calls = []
        jobs = {job: (lane, self.noting(job), held) for job, (lane, _fn, held) in hub.JOBS.items() if job != "live"}
        patch = mock.patch.dict(hub.JOBS, jobs)
        patch.start()
        case.addCleanup(patch.stop)

    def noting(self, job):
        return lambda ids, data: self.calls.append((job, ids, data))

    def of(self, job):
        return [c for c in self.calls if c[0] == job]


class TheProgram(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(dashboard.DASHBOARD_DIR)
        cls.state.mkdir(parents=True, exist_ok=True)
        cls.root = Path(dashboard.PROJECTS_ROOT)
        cls.root.mkdir(parents=True, exist_ok=True)
        ptyhost.connect(cls.state, get_backend())
        _reap_when_it_exits(ptyhost.descriptor(cls.state)["pid"])
        cls.addClassCleanup(lambda: ptyhost.stop(cls.state, expected=ptyhost.descriptor(cls.state)))

    def setUp(self):
        # A task's record of a chat that is gone: the idle and stall looks name it.
        for name, what in (("idle.json", {"tasks": {"room-gone": {}}, "projects": {}, "resolved": {}, "stopped": {}}),
                           ("stalls.json", {"room-gone": {"at": 1}})):
            (self.state / name).write_text(json.dumps(what), encoding="utf-8")
            self.addCleanup((self.state / name).unlink, missing_ok=True)
        self.cfg = {"state": str(self.state), "port": 8799, "started": time.time() - 3600}
        self.asked = Asked(self)
        self.addCleanup(hub.end)
        for name, value in (("RETRY_S", (0.1,)), ("_log", lambda msg: None)):
            patch = mock.patch.object(hub, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def on(self, **cfg) -> dict:
        hub.switch(True, {**self.cfg, **cfg})
        return self.serving()

    def serving(self) -> dict:
        return until(lambda: hub.health()["state"] == "on" and hub.health())

    def files(self) -> dict:
        out = {}
        for top in (self.state, self.root):
            for p in top.rglob("*"):
                rel = p.relative_to(top).as_posix()
                if p.is_file() and not rel.startswith(("logs/", "cache/" + scheduler.LOCK_NAME, "pty")):
                    out[str(p)] = (p.stat().st_mtime_ns, p.stat().st_size)
        return out

    def test_it_names_what_is_due_writes_nothing_and_comes_back_after_a_crash(self):
        self.assertEqual(hub.health(), {"state": "off"})
        self.assertFalse(hub.takes())
        before = self.files()
        pid = self.on()["pid"]
        self.assertTrue(hub.takes())
        for job in ("idle", "stall"):
            self.assertEqual(until(lambda: self.asked.of(job))[0][1], ["room-gone"], job)
        for job in ("services", "checkpoints", "quick", "sends"):
            until(lambda: self.asked.of(job))
        until(lambda: self.asked.of("rotation"))
        self.assertEqual(self.files(), before)
        hub._HELPER.proc.kill()
        self.assertTrue(hub.takes())            # back in a moment: the hub's own loops wait
        self.asked.calls.clear()
        now = until(lambda: hub.health().get("pid") not in (None, pid) and self.serving())
        self.assertEqual(now["starts"], 2)
        until(lambda: self.asked.of("idle"))    # what fell due meanwhile is looked at at once
        self.assertNotIn("look failed", the_log())
        proc = hub._HELPER.proc
        hub.end()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(hub.takes())

    def test_looks_that_keep_failing_give_the_jobs_back(self):
        lane, live, held = hub.JOBS["live"]
        said = []

        def broken(ids, data):
            raise OSError("no memory to read")
        with mock.patch.dict(hub.JOBS, {"live": (lane, broken, held)}), mock.patch.object(hub, "_log", said.append):
            hub.switch(True, self.cfg)
            now = until(lambda: hub.health()["state"] == "failing" and hub.health())
            self.assertIn("no memory to read", now["lastError"])
            self.assertFalse(hub.takes())
            self.assertTrue(hub.begin("services"))      # the hub's own loops run
            hub.done("services")
            self.assertTrue(any("the hub runs the jobs itself: live: " in s for s in said), said)
            until(lambda: not hub._LANES["services"].qsize())
            self.asked.calls.clear()
            time.sleep(6)                               # a turn of the services, every 5 s
            self.assertEqual(self.asked.calls, [])      # and what it still asks for is not run twice
        self.assertEqual(hub.health()["starts"], 1)
        now = self.serving()                            # it went on trying
        self.assertNotIn("lastError", now)
        self.assertTrue(hub.takes())
        until(lambda: self.asked.of("services"))

    def test_one_per_state_folder(self):
        lock = indexer.take_lock(self.state, scheduler.LOCK_NAME)
        r = subprocess.run([sys.executable, str(ROOT / "scheduler.py")], input=json.dumps(self.cfg).encode() + b"\n",
                           capture_output=True, timeout=60)
        self.assertIn(r.returncode, (0, scheduler.LOCKED), r.stderr)    # its input ended too
        hub.switch(True, self.cfg)
        until(lambda: "another hub's" in hub.health().get("lastError", ""))
        self.assertFalse(hub.takes())           # the hub runs its jobs itself
        lock.close()
        self.serving()

    @unittest.skipUnless(hasattr(signal, "SIGSTOP"), "POSIX")
    def test_one_that_hangs_is_killed(self):
        self.on()
        proc = hub._HELPER.proc
        self.addCleanup(proc.kill)
        os.kill(proc.pid, signal.SIGSTOP)
        with mock.patch.object(hub, "SILENT_S", 0.5), mock.patch.object(hub, "END_S", 0.2):
            until(lambda: hub.health()["starts"] >= 2)
        self.assertEqual(proc.wait(1), -signal.SIGKILL)

    def test_no_terminal_host_or_another_state_folder(self):
        with mock.patch.dict(os.environ, {"ENSEMBLE_PTY_PREFLIGHT": ""}):
            with tempfile.TemporaryDirectory(dir=Path.home()) as other:
                hub.switch(True, {**self.cfg, "state": other})
                until(lambda: "another state folder" in hub.health().get("lastError", ""))
                hub.end()
        aside = self.state / "aside.json"
        desc = self.state / ptyhost.DESCRIPTOR
        shutil.move(desc, aside)
        try:
            hub.switch(True, self.cfg)
            until(lambda: "no terminal host" in hub.health().get("lastError", ""))
            self.assertFalse(hub.takes())
        finally:
            shutil.move(aside, desc)
        self.serving()

    def test_the_guard_refuses_files_programs_and_the_network(self):
        code = f"""
import sys; sys.path.insert(0, {str(ROOT)!r})
import os, socket, subprocess
from pathlib import Path
import dashboard as d, scheduler as s
state = Path(d.DASHBOARD_DIR); (state / "cache").mkdir(parents=True, exist_ok=True)
Path(d.PROJECTS_ROOT).mkdir(parents=True, exist_ok=True)
(state / "there.txt").write_text("x")
kept = state / "cache" / "kept.sqlite3"
d.turnstore.put(kept, "a", (1, 1), "v", [{{"n": 1}}]); assert d.turnstore.get(kept, "a", (1, 1), "v")
d.turnstore._CONN.clear()
s.block(d); s.guard(d, state)
assert s.rehearse(lambda: d.turnstore.get(kept, "a", (1, 1), "v")) == ([{{"n": 1}}], "")
def tried(fn):
    try: fn()
    except PermissionError: return "refused"
    return "done"
new, there = state / "new.txt", state / "there.txt"
project = Path(d.PROJECTS_ROOT) / "p.txt"
for p in (new, project):
    assert tried(lambda: p.write_text("y")) == "refused"
    assert s.rehearse(lambda: p.write_text("y"))[1] == "write " + p.name
assert s.rehearse(there.read_text) == ("x", "")
assert s.rehearse(there.unlink)[1] == "remove there.txt"
assert s.rehearse(lambda: os.replace(there, new))[1] == "write new.txt"
assert s.rehearse(lambda: (state / "folder").mkdir())[1] == "mkdir folder"
assert s.rehearse(lambda: state.mkdir(exist_ok=True))[1] == ""
# A cache is refused and is no reason to name the room.
assert s.rehearse(lambda: tried(lambda: (state / "cache" / "c").write_text("y"))) == ("refused", "")
assert s.rehearse(lambda: subprocess.run([sys.executable, "-c", ""]))[1].startswith("run ")
assert s.rehearse(lambda: subprocess.run(["git", "--version"], capture_output=True).returncode) == (0, "")
def out():
    with socket.socket() as k: k.settimeout(1); k.connect(("192.0.2.1", 9))
assert s.rehearse(out)[1] == "network"
assert s.rehearse(lambda: d.chatroom.post_notice("room-1", "a", "b"))[1] == "post_notice"
def swallowed():
    try: new.write_text("y")
    except Exception: return "missed"
assert s.rehearse(swallowed) == (None, "write new.txt")
assert there.exists() and not new.exists() and not project.exists()
# SQLite opens its files itself: refused by its own event, reading apart.
import sqlite3
def db(name, **k): return lambda: sqlite3.connect(name, **k).close()
turns = state / "cache" / "turns.sqlite3"
assert s.rehearse(lambda: d.turnstore.get(turns, "a", (1, 1), "v")) == (None, "") and not turns.exists()
assert s.rehearse(lambda: tried(db(turns))) == ("refused", "") and not turns.exists()
assert s.rehearse(db(state / "b.db"))[1] == "database b.db" and tried(db(str(state / "b.db"))) == "refused"
assert s.rehearse(db((state / "b.db").as_uri(), uri=True))[1] == "database b.db"
assert s.rehearse(db(":memory:")) == (None, "") and not (state / "b.db").exists()
print("all")
"""
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip().splitlines()[-1:], ["all"], r.stderr[-2000:])


class WhoseTurn(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, hub, "_HELPER", None)
        self.helper = hub._Helper({})
        self.helper.answer = lambda proc, out: self.answers.append(out)
        self.answers = []

    def test_the_hub_waits_while_it_serves_and_a_minute_after(self):
        self.assertFalse(hub.takes())
        hub._HELPER = self.helper
        self.assertFalse(hub.takes())           # never served: the hub's own loops run
        self.helper.serving = True
        self.assertTrue(hub.takes())
        self.assertFalse(hub.begin("notify"))
        self.helper.serving, self.helper.served_at = False, time.monotonic() - hub.GRACE_S + 5
        self.assertTrue(hub.takes())
        self.helper.served_at -= 10
        self.assertFalse(hub.takes())
        self.assertTrue(hub.begin("notify"))
        hub.done("notify")

    def test_no_job_beside_itself(self):
        going, go, ran = threading.Event(), threading.Event(), []

        def job(ids, data):
            going.set()
            go.wait(10)
            ran.append("asked")
        with mock.patch.dict(hub.JOBS, {"sends": ("sends", job, True)}), \
                mock.patch.object(dashboard.restart_drain, "holding", return_value=False):
            hub._lane("sends").put((self.helper, None, {"id": 1, "job": "sends"}))
            going.wait(10)
            self.assertFalse(hub.begin("sends"))        # the helper died, its job is not over
            self.assertFalse(hub.begin("main", "sends"))
            self.assertTrue(hub.begin("main"))          # the refused one kept nothing
            hub.done("main")
            go.set()
            until(lambda: self.answers)
            until(lambda: hub.begin("sends"))
            going.clear()
            hub._lane("sends").put((self.helper, None, {"id": 2, "job": "sends"}))
            self.assertFalse(going.wait(0.2))           # the hub's own loop is at it
            hub.done("sends")
            until(lambda: len(ran) == 2)

    def test_a_digest_and_what_else_types_to_a_po_take_turns(self):
        # Beside it, a digest would find the PO's line taken and note its news as told.
        going, go, ran = threading.Event(), threading.Event(), []

        def quick(ids, data):
            going.set()
            go.wait(10)
            ran.append("quick")
        jobs = {"quick": (hub.JOBS["quick"][0], quick, True),
                "digest": (hub.JOBS["digest"][0], lambda ids, data: ran.append("digest"), True)}
        with mock.patch.dict(hub.JOBS, jobs), \
                mock.patch.object(dashboard.restart_drain, "holding", return_value=False):
            for n, job in enumerate(jobs):
                hub._lane(hub.JOBS[job][0]).put((self.helper, None, {"id": n, "job": job}))
            self.assertTrue(going.wait(10))
            time.sleep(0.2)
            self.assertEqual(ran, [])
            go.set()
            until(lambda: len(self.answers) == 2)
        self.assertEqual(ran, ["quick", "digest"])

    def test_its_log_is_capped_while_it_runs(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(hub, "LOG_BYTES", 1000):
            log = Path(d) / "scheduler.log"
            log.write_bytes(b"old\n" * 400)
            r, w = os.pipe()
            t = threading.Thread(target=hub.keep_log, args=(os.fdopen(r, "rb"), log))
            t.start()
            with os.fdopen(w, "wb", buffering=0) as out:
                for n in range(200):
                    out.write(f"line {n} \u00e9\n".encode())
                until(lambda: log.exists() and "line 199" in log.read_text(encoding="utf-8"))    # still running
                self.assertLessEqual(log.stat().st_size, 1000)
                self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ["scheduler.log", "scheduler.log.1"])
                self.assertLessEqual((Path(d) / "scheduler.log.1").stat().st_size, 1000)
            t.join(10)
            self.assertFalse(t.is_alive())

    def test_a_log_that_cannot_be_written_never_stops_it(self):
        r, w = os.pipe()
        t = threading.Thread(target=hub.keep_log, args=(os.fdopen(r, "rb"), Path("/no/such/folder/scheduler.log")))
        t.start()
        with os.fdopen(w, "wb", buffering=0) as out:
            for _ in range(200):
                out.write(b"x" * 1000 + b"\n")          # more than the pipe holds
        t.join(10)
        self.assertFalse(t.is_alive())

    def test_a_restart_drain_an_error_and_a_helper_that_is_gone(self):
        ran = []

        def job(ids, data):
            ran.append(ids)
            raise OSError("disk")
        with mock.patch.dict(hub.JOBS, {"idle": ("main", job, True), "notify": ("notify", job, False)}), \
                mock.patch.object(hub, "_log"), \
                mock.patch.object(dashboard.restart_drain, "holding", return_value=True):
            hub._run(self.helper, None, {"id": 1, "job": "idle", "ids": ["a"]})
            self.assertEqual((ran, self.answers[-1]), ([], {"id": 1, "ok": False, "held": True}))
            hub._run(self.helper, None, {"id": 2, "job": "notify", "ids": ["b"]})
            self.assertEqual((ran, self.answers[-1]["ok"]), ([["b"]], False))
            hub._run(self.helper, object(), {"id": 3, "job": "notify"})
            self.assertEqual((len(ran), len(self.answers)), (1, 2))

    def test_every_loop_of_the_hub_leaves_its_turn(self):
        # Each of the hub's own loops, one turn: nothing while the helper has it.
        class Over(BaseException):
            pass
        for mod, start, what, lanes in (
                (digest, "start_scheduler", (digest, "_tick"), ("main",)),
                (rotation, "start_scheduler", (rotation, "_tick"), ("rotation",)),
                (dashboard.notify, "start", (dashboard.notify, "tick"), ("notify",)),
                (dashboard.sends, "start_redeliverer", (dashboard.sends, "redeliver_tick"), ("sends",)),
                (dashboard, "checkpoint_scheduler", (dashboard, "checkpoint_tick"), ("checkpoints",))):
            for theirs in (True, False):
                with self.subTest(loop=mod.__name__, helper=theirs):
                    loops, naps = [], []

                    def sleep(s, naps=naps):
                        naps.append(s)
                        if len(naps) > 1:
                            raise Over
                    thread = lambda target=None, **kw: loops.append(target) or mock.Mock()  # noqa: E731
                    quiet = [mock.patch.object(m, "maybe_tick") for m in (
                        digest.board, digest.due, digest.issues, digest.stall, digest.po_messages,
                        digest.quiet_reports, digest.points, digest.state_db, dashboard.pacing,
                        dashboard.slack_channel, dashboard.idle, dashboard.plan_picture)]
                    for q in quiet:
                        q.start()
                    try:
                        with mock.patch.object(mod.threading, "Thread", thread), \
                                mock.patch.object(dashboard.notify, "_vapid", return_value=object()), \
                                mock.patch.object(digest, "note_hub_code"), \
                                mock.patch.object(digest, "_STARTED", 0), \
                                mock.patch.object(dashboard.notify, "_STARTED", 0):
                            getattr(mod, start)()
                        with mock.patch.object(*what) as tick, mock.patch.object(hub, "takes", return_value=theirs), \
                                mock.patch.object(dashboard.restart_drain, "holding", return_value=False), \
                                mock.patch.object(mod.time, "sleep", sleep):
                            with self.assertRaises(Over):
                                loops[-1]()
                        self.assertEqual(tick.called, not theirs)
                    finally:
                        for q in quiet:
                            q.stop()
                    self.assertTrue(hub.begin(*lanes))      # given back
                    hub.done(*lanes)


class TheJobs(unittest.TestCase):
    """What the hub does with what it was named, and when the helper names it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.project = {"id": "p", "name": "Trading", "poRoomId": "room-po", "digestIntervalMin": 30}
        for patch in (mock.patch.object(dashboard, "DASHBOARD_DIR", self.dir),
                      mock.patch.object(chatroom, "ROOMS_DIR", self.dir / "rooms"),
                      mock.patch.object(dashboard, "load_projects", side_effect=lambda: [self.project]),
                      mock.patch.object(digest, "_STATE", {}),
                      mock.patch.object(scheduler, "log", lambda msg: None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.now = time.time()
        self.line = Line()
        self.sched = scheduler.Scheduler(dashboard, self.line, self.now - 3600)

    def look(self, job, now):
        self.line.sent.clear()
        with blocked():
            getattr(self.sched, job)(now)
        return list(self.line.sent)

    def test_a_digest_is_named_when_due_and_sent_once(self):
        done, tasks = [], [{"id": "room-1"}]

        def checked(project, force, tasks=None):
            done.append(tasks)
            digest._save_baseline("p", {"lastCheck": time.time()})
        with mock.patch.object(digest, "gather", return_value=tasks), mock.patch.object(digest, "_check", checked):
            digest._save_baseline("p", {"lastCheck": self.now - 29 * 60})
            self.assertEqual(self.look("digest", self.now), [])
            sent = self.look("digest", self.now + 61)
            self.assertEqual(sent, [("digest", ["p"], {"tasks": tasks})])
            self.assertEqual(self.look("digest", self.now + 120), [])       # asked already
            # The hub could not take it (a restart drained): asked again.
            self.sched.digest_sent["p"][1]["answer"] = {"ok": False, "held": True}
            self.assertEqual(len(self.look("digest", self.now + 180)), 1)
            digest._save_baseline("p", {"lastCheck": self.now - 31 * 60})
            digest.run_due("p", tasks)
            digest.run_due("p", tasks)          # a helper that died and came back
            self.assertEqual(done, [tasks])
            digest.run_due("other", tasks)
            self.project["digestIntervalMin"] = 0
            digest._save_baseline("p", {"lastCheck": 1})
            digest.run_due("p", tasks)          # switched off meanwhile
            self.assertEqual((done, self.look("digest", self.now)), ([tasks], []))

    def test_no_digest_in_the_hub_s_first_minute(self):
        self.sched.started = self.now - 30
        with mock.patch.object(digest, "gather", return_value=[]):
            self.assertEqual(self.look("digest", self.now), [])
            self.assertEqual(len(self.look("digest", self.now + 31)), 1)

    def test_the_status_says_when_the_next_digest_is(self):
        with mock.patch.object(digest, "_STARTED", self.now - 3600):
            digest._save_baseline("p", {"lastCheck": self.now})
            digest.note_next()
            self.assertEqual(digest._STATE["p"]["nextCheck"], self.now + 1800)
            self.project["digestIntervalMin"] = 0
            digest.note_next()
            self.assertEqual(digest._STATE["p"]["nextCheck"], 0)

    def test_the_hub_taking_over_waits_out_the_interval(self):
        with mock.patch.object(digest, "_STARTED", self.now - 3600), \
                mock.patch.object(digest, "check") as check:
            digest._save_baseline("p", {"lastCheck": self.now - 60})
            digest.note_next()          # the helper had the clock, and went
            digest._tick()
            check.assert_not_called()

    def test_three_failed_looks_in_a_row_are_told_until_one_works(self):
        def bad(now):
            raise ValueError("odd file")
        for look, told in ((bad, False), (bad, False), (lambda now: None, False),
                           (bad, False), (bad, False), (bad, True), (bad, True)):
            self.sched.run_job("idle", look, False)
            self.sched.run_job("stall", lambda now: None, False)    # another's success does not hide it
            self.assertEqual("idle: ValueError('odd file')" in self.sched.failing(), told)
        self.sched.run_job("idle", lambda now: None, False)
        self.assertEqual(self.sched.failing(), "")

    def test_a_restart_that_waits_is_no_failure(self):
        self.line.ask = lambda job: {"ok": True, "data": {"holding": True}}
        for _ in range(5):
            self.sched.run_job("idle", lambda now: self.fail("looked"), True)
        self.assertEqual(self.sched.failing(), "")

    def test_every_live_room_is_named_once_in_half_an_hour(self):
        rooms = [f"room-{n}" for n in range(300)]
        for period in (58.7, 60, 61.3, 120):
            self.sched.named_at.clear()
            named, now = {r: [] for r in rooms}, self.now
            while now < self.now + 7200:
                for r in rooms:
                    if self.sched.netted("idle", r, now):
                        self.sched.name("idle", {r: "net"}, now)
                        named[r].append(now)
                now += period
            for r in rooms:
                times = [self.now, *named[r]]
                self.assertLessEqual(max(b - a for a, b in zip(times, times[1:])), 1800 + period, (r, period))
                self.assertGreaterEqual(len(named[r]), 3)

    def test_a_request_that_cannot_be_written_leaves_the_job_free(self):
        import io
        line = scheduler.Line(io.BytesIO())
        with self.assertRaises(TypeError):
            line.send("idle", [], {"tasks": {1}})
        self.assertFalse(line.busy("idle"))
        line.send("idle", [])
        self.assertTrue(line.busy("idle"))

    def test_a_key_not_sent_is_no_answer(self):
        import first_run
        sess = types.SimpleNamespace(id="pty-1", tail=lambda **k: "", write=lambda data: scheduler._act("write"))
        room = {"id": "room-1", "launched": True}
        hit = {"screen": {"cli": "claude", "pick": 1, "name": "trust"}, "at": 0, "answerable": True, "name": "trust"}
        with mock.patch.object(chatroom, "get_room", return_value=room), \
                mock.patch.object(chatroom, "agent_participants", return_value=[{"ptyId": "pty-1", "cwd": "/x"}]), \
                mock.patch.object(rotation, "_pty", return_value=sess), \
                mock.patch.multiple(first_run, find=lambda t: hit, _find_in=lambda t: hit, squash=lambda t: t,
                                    hub_folder=lambda c: True, _is_latest=lambda *a, **k: True,
                                    _cursor_at=lambda *a: 1), blocked():
            self.assertEqual([scheduler.rehearse(first_run.look, "room-1", self.now)[1] for _ in range(4)],
                             ["write"] * 4)

    def test_a_board_look_is_kept_only_if_nothing_was_noted_since(self):
        with mock.patch.object(board, "check") as check:
            board.settle("p", 0, {"lastCheck": 5})
            self.assertEqual(board._load()["p"], {"lastCheck": 5})
            board.settle("p", 0, {"lastCheck": 9})      # begun from an older note
            board.settle("p", 0, None)
            self.assertEqual(board._load()["p"], {"lastCheck": 5})
            check.assert_not_called()
            board.settle("p", 5, None)                  # there is something to do
            board.settle("gone", 0, None)
            check.assert_called_once_with(self.project)

    def test_notify_follows_a_change_then_every_five_minutes(self):
        rows, devices = [{"n": 1}], ["d"]
        notify = dashboard.notify

        def times(start, until_s):
            return [t for t in range(start, until_s, 10) if self.look("notify", self.now + t)]
        with mock.patch.object(notify, "_vapid", return_value=object()), \
                mock.patch.object(notify, "_devices", side_effect=lambda: devices), \
                mock.patch.object(notify, "row_events", side_effect=lambda r: list(r)), \
                mock.patch.object(notify, "_po_session", return_value="sid"), \
                mock.patch.object(dashboard.points, "_session_stat", return_value=None), \
                mock.patch.object(dashboard.inbox, "snapshot", side_effect=lambda: {"rows": rows}):
            self.assertEqual(times(0, 700), [0, 10, 20, 30, 40, 320, 620])
            rows.append({"n": 2})
            self.assertEqual(times(700, 800), [700, 710, 720, 730, 740])
            # The hub held it (the first task list of its start): asked again.
            self.sched.notify_sent["answer"] = {"ok": False, "held": True}
            self.assertEqual(times(800, 830), [800])
            devices.clear()
            self.assertEqual(times(830, 860), [830, 840, 850])      # it only notes there is none


class Rotations(unittest.TestCase):
    def setUp(self):
        self.projects = [{"id": "p1", "name": "One", "poRoomId": "room-1"},
                         {"id": "p2", "name": "Two", "poRoomId": "room-2"}]
        self.checked, self.owners, self.blocked = [], [("room-7", "claude"), ("room-8", "claude")], {}
        for patch in (mock.patch.object(dashboard, "load_projects", side_effect=lambda: self.projects),
                      mock.patch.object(rotation, "_STATE", {}), mock.patch.object(rotation, "_TASK_STATE", {}),
                      mock.patch.object(rotation, "threshold", return_value=100),
                      mock.patch.object(rotation, "task_threshold", return_value=100),
                      mock.patch.object(rotation, "running_owners", side_effect=lambda: self.owners),
                      mock.patch.object(rotation, "usage_blocked", side_effect=lambda: self.blocked),
                      mock.patch.object(rotation, "failover_po",
                                        side_effect=lambda p, it: self.checked.append(("switch", p["id"]))),
                      mock.patch.object(rotation, "check", side_effect=lambda p: self.checked.append(p["id"])),
                      mock.patch.object(rotation, "check_task",
                                        side_effect=lambda r, i: self.checked.append(f"{r}/{i}"))):
            patch.start()
            self.addCleanup(patch.stop)

    def named(self, ids, at=50.0, readings=None):
        self.checked.clear()
        rotation.tick_named(ids, {"at": at, "owners": [f"{r}/{i}" for r, i in self.owners],
                                  "readings": readings or {}})
        return self.checked

    def test_only_the_named_and_those_under_way_are_checked(self):
        self.assertEqual(self.named([]), [])
        self.assertEqual(self.named(["po:p2", "room-8/claude", "room-gone/claude", "po:gone"]),
                         ["p2", "room-8/claude"])
        rotation._STATE["p1"] = {"phase": "asked"}
        rotation._TASK_STATE["room-7/claude"] = {"phase": "asked"}
        self.assertEqual(self.named([]), ["p1", "room-7/claude"])

    def test_a_usage_limit_is_read_again_here(self):
        self.assertEqual(self.named(["po:p1"]), ["p1"])         # over by now: an ordinary check
        self.blocked = {"room-1": {"state": "blocked"}}
        self.assertEqual(self.named(["po:p1"]), [("switch", "p1")])

    def test_the_limits_are_left_to_the_hub_when_the_look_cannot_read_them(self):
        def raises():
            raise OSError("no attention")

        def acts():
            chatroom.patch_room("room-1", dealtSince=0)
        for read in (raises, acts):
            line = Line()
            s = scheduler.Scheduler(dashboard, line, 0)
            s.netted = lambda job, rid, now: False
            with mock.patch.object(rotation, "usage_blocked", read), \
                    mock.patch.object(rotation, "_check", return_value={}), \
                    mock.patch.object(rotation, "_po_subject"), mock.patch.object(rotation, "_owner_subject"), \
                    mock.patch.object(scheduler, "log", lambda msg: None), blocked():
                s.rotation(1000.0)
            [(job, ids, data)] = line.sent
            self.assertEqual((job, ids, data["limits"]), ("rotation", [], True))
            self.checked.clear()
            self.blocked = {"room-2": {"state": "blocked"}}
            rotation._TASK_STATE["room-7/claude"] = {"phase": "asked"}
            rotation.tick_named(ids, data)
            self.assertEqual(self.checked, [("switch", "p2"), "room-7/claude"])

    def test_the_hub_reads_the_limits_itself_once_in_half_an_hour(self):
        # PO rotation off: only a limit names a PO, and this look sees none.
        line = Line()
        s = scheduler.Scheduler(dashboard, line, 0)
        with mock.patch.object(rotation, "threshold", return_value=0), \
                mock.patch.object(rotation, "task_threshold", return_value=0), \
                mock.patch.object(rotation, "usage_blocked", return_value={}), \
                mock.patch.object(scheduler, "log", lambda msg: None), blocked():
            for minute in range(90):
                s.rotation(1000.0 + minute * 60)
        asked = [n for n, (_job, ids, data) in enumerate(line.sent) if data["limits"]]
        self.assertEqual([b - a for a, b in zip(asked, asked[1:])], [30] * (len(asked) - 1))
        self.assertEqual((len(asked), asked[0] < 30), (3, True))
        self.blocked = {"room-2": {"state": "blocked"}}
        with mock.patch.object(rotation, "threshold", return_value=0):
            rotation.tick_named(*line.sent[asked[0]][1:])
        self.assertEqual(self.checked, [("switch", "p2")])

    def test_owners_that_cannot_be_read_are_not_forgotten(self):
        line = Line()
        s = scheduler.Scheduler(dashboard, line, 0)
        with mock.patch.object(rotation, "_check", return_value={}), mock.patch.object(rotation, "_po_subject"), \
                mock.patch.object(rotation, "running_owners", side_effect=OSError("no")), \
                mock.patch.object(scheduler, "log", lambda msg: None), blocked():
            s.rotation(1000.0)
        [(_job, ids, data)] = line.sent
        rotation._TASK_STATE["room-7/claude"] = {"phase": "asked", "lastCheck": 1}
        rotation.tick_named(ids, data)
        self.assertEqual(data["owners"], None)
        self.assertIn("room-7/claude", self.checked)

    def test_what_a_look_read_is_noted_unless_known_better(self):
        got = {"tokens": 60, "sessionId": "s2", "lastResult": "under"}
        rotation._STATE["p1"] = {"phase": "watching", "sessionId": "s1", "firstTokens": 9, "lastCheck": 40}
        rotation._STATE["p2"] = {"phase": "watching", "sessionId": "s1", "lastCheck": 60}
        rotation._TASK_STATE["room-old/claude"] = {"phase": "watching", "lastCheck": 10}
        self.named([], readings={"po:p1": got, "po:p2": got, "room-7/claude": got})
        self.assertEqual(rotation._STATE["p1"], {"phase": "watching", **got, "lastCheck": 50.0})
        self.assertEqual(rotation._STATE["p2"]["sessionId"], "s1")          # checked here since
        self.assertEqual(sorted(rotation._TASK_STATE), ["room-7/claude"])   # no longer running

    def test_the_look_names_one_over_its_limit_and_reads_the_rest(self):
        line = Line()
        s = scheduler.Scheduler(dashboard, line, 0)
        subjects = {"p1": 50, "p2": 500, "room-7": 50, "room-8": 500}
        self.owners.append(("room-9", "claude"))
        rotation._TASK_STATE["room-9/claude"] = {"phase": "asked"}

        def check(tokens, force, immediate):
            if tokens > 100:
                dashboard._type_input(None, "[handover]")
            return {}
        with mock.patch.object(rotation, "_check", check), \
                mock.patch.object(rotation, "_po_subject", side_effect=lambda p: subjects[p["id"]]), \
                mock.patch.object(rotation, "_owner_subject", side_effect=lambda r, i: subjects[r]), \
                mock.patch.object(scheduler, "log", lambda msg: None), blocked():
            s.rotation(1000.0)
        [(job, ids, data)] = line.sent
        self.assertEqual((job, ids), ("rotation", ["po:p2", "room-8/claude"]))
        self.assertEqual(sorted(data["readings"]), ["po:p1", "room-7/claude"])
        self.assertEqual(len(data["owners"]), 3)


class TheSetting(unittest.TestCase):
    def test_off_unless_set_and_only_in_a_hub(self):
        self.assertIs(dashboard._SETTINGS_DEFAULTS["scheduler"], False)
        calls = []
        for st, allowed, is_hub, want in ((True, True, False, []), (True, True, True, [True]),
                                          (True, False, True, [False]), (False, True, True, [False])):
            calls.clear()
            with mock.patch.object(hub, "switch", lambda on, cfg: calls.append(on)), \
                    mock.patch.object(experimental, "enabled", return_value=allowed), \
                    mock.patch.object(dashboard, "load_settings", return_value={"scheduler": st}), \
                    mock.patch.object(hub, "HUB", is_hub):
                dashboard.switch_scheduler()
            self.assertEqual(calls, want)

    def put(self, body, refusal=""):
        import io
        raw, h = json.dumps(body).encode(), dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version, h.requestline = "/api/settings", "PUT", "HTTP/1.1", ""
        h.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/json", "Host": "127.0.0.1:8798",
                     "Sec-Fetch-Site": "same-origin", "Cookie": f"ensemble_ui_8798={dashboard._UI_KEY}"}
        h.rfile, h.wfile, h.client_address = io.BytesIO(raw), io.BytesIO(), ("127.0.0.1", 50000)
        h.server = types.SimpleNamespace(server_address=("127.0.0.1", 8798))
        h.log_message = lambda *a: None
        h._page_refusal = lambda: refusal
        h.do_PUT()
        return int(h.wfile.getvalue().split(b" ", 2)[1])

    def test_only_a_person_s_page_sets_it_and_it_counts_at_once(self):
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(dashboard, "SETTINGS_FILE", Path(td) / "settings.json"), \
                mock.patch.object(dashboard, "switch_scheduler") as switched:
            self.assertEqual(self.put({"scheduler": True}, "Only the dashboard page can do this."), 403)
            self.assertIs(dashboard.load_settings()["scheduler"], False)
            switched.assert_not_called()
            self.assertEqual(self.put({"scheduler": True}), 200)
            self.assertIs(dashboard.load_settings()["scheduler"], True)
            switched.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

"""What is made from a video capture (#511): the hub's side with a stand-in program, the tools' setup
from a local server, and the picture and transcript rules.

The rules' tests need numpy, and ``Whole`` the real tools: ``ENSEMBLE_CAPTURE_TOOLS=<a capture-tools
folder>`` and ``ENSEMBLE_CAPTURE_VIDEO=<out.webm>`` made by tools/make_test_capture.py. Without them
those are skipped.
"""
import own_home  # noqa: F401  (first: a throwaway home)

import contextlib
import hashlib
import http.client
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import capture_jobs  # noqa: E402
import capture_tools  # noqa: E402
import capture_worker  # noqa: E402
import captures  # noqa: E402
import test_captures  # noqa: E402

try:
    import numpy as np
except ImportError:
    np = None

P = {"proj-1"}
# Stands in for capture_worker.py: the video's bytes say what to do.
FAKE = r'''
import json, os, sys, threading, time
from pathlib import Path
d = Path(sys.argv[1])
def hub():
    while os.read(0, 4096): pass
    os._exit(0)
threading.Thread(target=hub, daemon=True).start()
def tell(**w): print(json.dumps(w), flush=True)
with open(d.parent.parent / "ran", "a") as f: f.write(f"{d.name} {os.getpid()}\n")
do = (d / sys.argv[2]).read_text()
tell(step="transcript", at=.5)
if do == "wait": time.sleep(60)
if do == "crash": os._exit(7)
if do == "refuse":
    tell(failed="bad_video", reason="The video could not be read."); os._exit(1)
(d / "pictures").mkdir(); (d / "pictures" / "0001-00-00-00.jpg").write_bytes(b"x" * 10)
(d / "transcript.txt").write_text("[00:00:01] Others: Hello.\n")
(d / "transcript.json").write_text("{}")
os._exit(0)
'''


class Jobs(test_captures.Store):
    def setUp(self):
        super().setUp()
        fake = self.dir / "fake.py"
        fake.write_text(FAKE, encoding="utf-8")
        self.ready, self.why = True, ""
        for where, what, to in ((capture_jobs, "WORKER", fake), (capture_jobs, "NOTE_S", .1),
                                (capture_jobs, "HUB", True),
                                (capture_tools, "python", lambda s: Path(sys.executable)),
                                (capture_tools, "_why_broken", lambda s: self.why),
                                (capture_tools, "ready", lambda s: self.ready)):
            p = mock.patch.object(where, what, to)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(capture_jobs.switch, False, self.dir)

    def on(self):
        capture_jobs.switch(True, self.dir)

    def off(self):
        capture_jobs.switch(False, self.dir)

    def done(self, does="ok"):
        cid = self.new()
        self.put(cid, 0, does.encode())
        self.finish(cid, pieces=1)
        capture_jobs.look()
        return cid

    def reading(self, cid):
        return capture_jobs.shown(self.dir, self.status(cid))["reading"]

    def until(self, f, what=""):
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if f():
                return
            time.sleep(.03)
        self.fail(what or "it never happened")

    def ran(self):
        try:
            return [x.split() for x in (self.dir / "ran").read_text().splitlines()]
        except FileNotFoundError:
            return []

    def test_a_finished_capture_is_read_by_itself_and_its_sizes_are_told_apart(self):
        self.on()
        cid = self.done()
        self.until(lambda: self.reading(cid) == {"state": "done"})
        self.until(lambda: not (self.root / cid / captures.READING).exists())
        s = self.status(cid)["sizes"]
        self.assertEqual((s["pictures"], s["transcript"]), (10, len("[00:00:01] Others: Hello.\n{}")))
        self.refused("already_read", capture_jobs.retry, self.dir, cid)

    def test_one_at_a_time_oldest_first(self):
        a, b = self.done("wait"), self.done()
        self.on()
        self.until(lambda: self.reading(a).get("at") == .5)
        self.assertEqual(self.reading(b), {"state": "waiting"})
        self.assertEqual([c for c, _ in self.ran()], [a])
        captures.delete(self.dir, a)            # as another process of the hub would: noticed
        self.until(lambda: self.reading(b) == {"state": "done"})
        self.assertNotIn(a, self.left())

    def test_nothing_starts_without_the_tools(self):
        self.ready = False
        self.on()
        cid = self.done()
        with mock.patch.object(capture_tools, "unsupported", return_value=""):
            self.assertEqual(self.reading(cid), {"state": "needs_tools", "tools": "missing"})
        with mock.patch.object(capture_tools, "unsupported", return_value="Not here."):
            self.assertEqual(self.reading(cid), {"state": "needs_tools", "tools": "unsupported"})
        time.sleep(.3)
        self.assertEqual(self.ran(), [])
        self.assertFalse((self.dir / capture_tools.FOLDER).exists())

    def test_a_failure_says_why_and_can_be_tried_again(self):
        self.on()
        cid = self.done("refuse")
        self.until(lambda: self.reading(cid)["state"] == "failed")
        self.assertEqual(self.reading(cid), {"state": "failed", "code": "bad_video",
                                             "reason": "The video could not be read."})
        time.sleep(.3)
        self.assertEqual(len(self.ran()), 1)            # not by itself
        (self.root / cid / "video.webm").write_text("ok")
        capture_jobs.retry(self.dir, cid)
        self.until(lambda: self.reading(cid) == {"state": "done"})

    def test_one_that_crashes_is_a_failure_with_a_reason(self):
        self.on()
        cid = self.done("crash")
        self.until(lambda: self.reading(cid)["state"] == "failed")
        self.assertEqual(self.reading(cid)["code"], "ended")
        self.assertIn("unexpectedly", self.reading(cid)["reason"])

    @unittest.skipIf(os.name == "nt", "Windows has no process groups")
    def test_ctrl_c_in_the_hub_s_terminal_does_not_reach_it(self):
        self.on()
        self.done("wait")
        self.until(self.ran)
        pid = int(self.ran()[0][1])
        self.assertEqual(os.getpgid(pid), pid)
        self.assertNotEqual(os.getpgid(pid), os.getpgrp())

    def test_broken_tools_are_not_the_recording_s_failure(self):
        (self.dir / capture_tools.FOLDER).mkdir()
        self.why = "ImportError: av"
        real = capture_tools.broken

        def broken(d):
            self.ready = False
            return real(d)
        with mock.patch.object(capture_tools, "broken", broken), \
                mock.patch.object(capture_tools, "unsupported", return_value=""), contextlib.redirect_stdout(None):
            self.on()
            a, b = self.done("crash"), self.done()
            self.until(lambda: self.reading(a)["state"] == "needs_tools")
            self.assertEqual([self.reading(c) for c in (a, b)], [{"state": "needs_tools", "tools": "failed"}] * 2)
            self.assertEqual(capture_tools.state(self.dir)["code"], "broken")
            time.sleep(.3)
            self.assertEqual([c for c, _ in self.ran()], [a])       # the next one is not tried
            (self.root / a / "video.webm").write_text("ok")
            self.ready, self.why = True, ""                         # as after a setup
            capture_jobs.look()
            self.until(lambda: self.reading(a) == self.reading(b) == {"state": "done"})

    def test_a_hub_that_ends_leaves_no_program_and_the_next_one_goes_on(self):
        self.on()
        cid = self.done("wait")
        self.until(lambda: self.reading(cid).get("at") == .5)
        pid = int(self.ran()[0][1])
        self.off()
        if os.name != "nt":
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        (self.root / cid / "video.webm").write_text("ok")
        self.on()
        self.until(lambda: self.reading(cid) == {"state": "done"})

    def test_it_stops_trying_what_never_gets_anywhere(self):
        cid = self.done("wait")
        captures.note_reading(self.dir, cid, state="working", starts=capture_jobs.STARTS_MAX)
        self.on()
        self.until(lambda: self.reading(cid)["state"] == "failed")
        self.assertEqual(self.reading(cid)["code"], "gave_up")
        self.assertEqual(self.ran(), [])

    def test_deleting_ends_it_and_leaves_nothing(self):
        self.on()
        cid = self.done("wait")
        self.until(lambda: self.reading(cid).get("at") == .5)
        with capture_jobs.let_go(cid):
            self.assertEqual(capture_jobs._JOBS.cid, "")        # ended before anything is removed
            captures.delete(self.dir, cid)
        time.sleep(.4)
        self.assertEqual(self.left(), [])
        self.assertEqual(len(self.ran()), 1)

    def test_deleting_the_video_alone_ends_it_too(self):
        self.on()
        cid = self.done("wait")
        self.until(lambda: self.reading(cid).get("at") == .5)
        with capture_jobs.let_go(cid):
            captures.delete_video(self.dir, cid, P)
        self.assertEqual(self.reading(cid), {"state": "none"})
        self.refused("no_video", capture_jobs.retry, self.dir, cid)

    def test_deleting_the_video_takes_the_sound_of_an_unfinished_transcript_along(self):
        self.on()
        cid = self.done("refuse")
        self.until(lambda: self.reading(cid)["state"] == "failed")
        work = self.root / cid / "transcript-work"
        work.mkdir()
        (work / "me.pcm").write_bytes(b"x" * 100)
        with capture_jobs.let_go(cid):
            captures.delete_video(self.dir, cid, P)
        self.assertEqual(sorted(os.listdir(self.root / cid)), ["meta.json"])
        self.refused("no_video", captures.note_reading, self.dir, cid, state="working")

    def test_one_that_cannot_start_is_not_tried_in_a_loop(self):
        cid = self.done()
        tries = []

        def refuse(*a):
            tries.append(1)
            raise captures.Refused(503, "busy", "Busy.")
        with mock.patch.object(captures, "video", refuse):
            self.on()
            self.until(lambda: tries)
            time.sleep(.3)
        self.assertEqual(len(tries), 1)
        capture_jobs.look()
        self.until(lambda: self.reading(cid) == {"state": "done"})

    @unittest.skipIf(os.name == "nt", "links need rights there")
    def test_a_video_that_is_a_link_is_not_read(self):
        cid = self.done()
        v = self.root / cid / "video.webm"
        v.rename(self.dir / "elsewhere")
        v.symlink_to(self.dir / "elsewhere")
        self.assertEqual(captures.unread(self.dir), [])

    def test_a_late_note_does_not_bring_a_deleted_capture_back(self):
        cid = self.done()
        captures.delete(self.dir, cid)
        self.refused("no_such_capture", captures.note_reading, self.dir, cid, state="working")
        self.assertEqual(self.left(), [])

    def test_one_that_says_nothing_is_ended(self):
        with mock.patch.object(capture_jobs, "SILENT_S", .6):
            self.on()
            cid = self.done("wait")
            self.until(lambda: self.reading(cid)["state"] == "failed")
        self.assertEqual(self.reading(cid)["code"], "hangs")

    def test_a_test_s_hub_starts_nothing(self):
        with mock.patch.object(capture_jobs, "HUB", False):
            self.on()
        self.assertIsNone(capture_jobs._JOBS)


class Tools(unittest.TestCase):
    """The setup, with files of its own from a local server in place of the published ones."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ens-capture-tools-", ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)
        self.web = {"model.bin": os.urandom(3_000_000)}
        self.asked, self.cut = [], [0]
        me = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                me.asked.append((self.path, self.headers.get("Range"), dict(self.headers)))
                data = me.web[self.path[1:]]
                at = int((self.headers.get("Range") or "bytes=0-")[6:-1])
                self.send_response(206 if at else 200)
                self.send_header("Content-Length", str(len(data) - at))
                self.end_headers()
                self.wfile.write(data[at:at + me.cut[0]] if me.cut[0] else data[at:])

            def log_message(self, *a):
                pass
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.url = f"http://127.0.0.1:{s.server_port}/model.bin"
        self.sha = hashlib.sha256(self.web["model.bin"]).hexdigest()
        p = mock.patch.object(capture_tools, "tell")
        p.start()
        self.addCleanup(p.stop)

    def fetch(self):
        capture_tools.fetch(self.url, self.dir / "model.bin", self.sha, 3_000_000, "model")

    def test_a_download_cut_short_goes_on_where_it_was(self):
        self.cut[0] = 1_200_000
        with contextlib.suppress(capture_tools.Failed, OSError, http.client.HTTPException):
            self.fetch()
        self.assertFalse((self.dir / "model.bin").exists())
        self.cut[0] = 0
        self.fetch()
        self.assertEqual((self.dir / "model.bin").read_bytes(), self.web["model.bin"])
        self.assertEqual(self.asked[1][1], "bytes=1200000-")
        self.assertEqual(self.asked[0][2].get("User-Agent"), capture_tools.USER_AGENT)

    def test_another_file_is_never_used(self):
        self.web["model.bin"] = os.urandom(3_000_000)
        with self.assertRaises(capture_tools.Failed) as e:
            self.fetch()
        self.assertEqual(e.exception.code, "bad_download")
        self.assertEqual(os.listdir(self.dir), [])

    def test_the_states_a_panel_shows(self):
        d = self.dir / capture_tools.FOLDER
        state = lambda: capture_tools.state(self.dir)       # noqa: E731
        with mock.patch.object(capture_tools, "unsupported", return_value=""):
            self.assertEqual(state(), {"state": "missing", "download": capture_tools.DOWNLOAD})
            self.assertFalse(d.exists())
            self.assertEqual(capture_jobs.tools_do(self.dir, "setup"), {"state": "installing", "step": "program", "at": 0})
            capture_tools.note(self.dir, state="failed", code="no_network", reason="No connection.")
            self.assertEqual((state()["state"], state()["reason"]), ("failed", "No connection."))
            capture_jobs.tools_do(self.dir, "setup")
            self.assertEqual(state()["state"], "installing")
            self.assertEqual(capture_jobs.tools_do(self.dir, "cancel")["state"], "missing")
            exe = capture_tools.python(self.dir)
            exe.parent.mkdir(parents=True)
            exe.touch()
            (d / "env.json").write_text(json.dumps({"version": capture_tools.ENV_VERSION}))
            self.assertEqual(state()["state"], "no_model")
            (d / "model.json").write_text(json.dumps({"revision": capture_tools.MODEL_REVISION}))
            self.assertEqual(state(), {"state": "ready"})
            (d / "env.json").write_text(json.dumps({"version": 0}))
            self.assertEqual(state()["state"], "missing")

    def test_a_cancel_is_not_undone_by_a_late_word_of_the_setup(self):
        capture_tools.ask(self.dir)
        real, inside, out = capture_tools.note, threading.Event(), []

        def slow(*a, **k):
            inside.set()
            time.sleep(.3)              # the cancel comes in the middle of the write
            real(*a, **k)
        with mock.patch.object(capture_tools, "note", slow):
            t = threading.Thread(target=lambda: out.append(capture_tools.note_asked(self.dir, state="asked", at=.5)))
            t.start()
            inside.wait(5)
            capture_tools.forget(self.dir)
            t.join()
        self.assertFalse(capture_tools.asked(self.dir))
        self.assertFalse(capture_tools.note_asked(self.dir, state="asked", at=.6))
        self.assertFalse(capture_tools.asked(self.dir))

    def test_going_on_needs_room_only_for_what_is_to_come(self):
        whole = capture_tools.still_needs(self.dir)
        self.assertAlmostEqual(whole / 1e9, 4, delta=.1)
        m = capture_tools.model(self.dir)
        m.mkdir(parents=True)
        with open(m / "model.bin.part", "wb") as f:
            f.truncate(1_500_000_000)
        self.assertEqual(whole - capture_tools.still_needs(self.dir), 1_500_000_000)

    def test_a_server_that_refuses_is_not_no_connection(self):
        said = {}
        no = capture_tools.urllib.error.HTTPError("http://x", 404, "Not Found", {}, None)
        self.addCleanup(no.close)
        with mock.patch.object(capture_tools, "make", side_effect=no), \
                mock.patch.object(capture_tools, "tell", lambda **w: said.update(w)), \
                mock.patch.object(capture_tools.os, "nice", create=True), \
                mock.patch.object(capture_tools.os, "setpgrp", create=True), \
                mock.patch.object(capture_tools, "_watch_hub"), \
                mock.patch("workspace_search._children_die_with_me", create=True), \
                contextlib.redirect_stderr(None):
            self.assertEqual(capture_tools.main([str(self.dir)]), 1)
        self.assertEqual(said["failed"], "refused")
        self.assertIn("404", said["reason"])

    def test_the_packaged_app_s_libraries_are_not_the_tools(self):
        env = {"LD_LIBRARY_PATH": "/app", "PYTHONPATH": "/x"}
        with mock.patch.dict(os.environ, env), mock.patch.object(capture_tools.app_version, "packaged", return_value=True):
            got = capture_tools.outside_env("PYTHON")
            self.assertFalse({"LD_LIBRARY_PATH", "PYTHONPATH"} & set(got))
            with mock.patch.dict(os.environ, LD_LIBRARY_PATH_ORIG="/mine"):
                self.assertEqual(capture_tools.outside_env()["LD_LIBRARY_PATH"], "/mine")
            # the app started by the app: its own folder was kept as the person's
            with mock.patch.object(sys, "_MEIPASS", "/app/_internal", create=True):
                for kept, want in (("/app/_internal", None), (os.pathsep.join(["/app/_internal/x", "/mine"]), "/mine")):
                    with mock.patch.dict(os.environ, LD_LIBRARY_PATH_ORIG=kept):
                        self.assertEqual(capture_tools.outside_env().get("LD_LIBRARY_PATH"), want)
        with mock.patch.dict(os.environ, env), mock.patch.object(capture_tools.app_version, "packaged", return_value=False):
            self.assertEqual(capture_tools.outside_env()["LD_LIBRARY_PATH"], "/app")

    def test_a_setup_that_fails_says_why(self):
        jobs = capture_jobs._Jobs(self.dir)
        capture_tools.ask(self.dir)
        say = f"import json; print(json.dumps({{'failed': 'no_network', 'reason': 'No connection.'}})); raise SystemExit(1)"
        with mock.patch.object(capture_jobs.app_version, "script_argv", return_value=[sys.executable, "-c", say]):
            self.assertTrue(jobs.one())
        s = capture_tools._json(self.dir / capture_tools.FOLDER / "setup.json")
        self.assertEqual((s["state"], s["code"], s["reason"]), ("failed", "no_network", "No connection."))

    @unittest.skipIf(os.name == "nt", "a shell script stands in for the Python")
    def test_a_library_that_does_not_load_is_a_state_the_setup_repairs(self):
        d = self.dir / capture_tools.FOLDER

        def env(says):
            py = capture_tools.python(self.dir)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text(f"#!/bin/sh\n{says}\n")
            py.chmod(0o755)
        env("exit 0")
        (d / "python").mkdir()
        (d / "python" / "old").touch()
        (d / "env.json").write_text(json.dumps({"version": capture_tools.ENV_VERSION}))
        (d / "model.json").write_text(json.dumps({"revision": capture_tools.MODEL_REVISION}))
        with mock.patch.object(capture_tools, "unsupported", return_value=""), contextlib.redirect_stdout(None), \
                contextlib.redirect_stderr(None):
            self.assertFalse(capture_tools.broken(self.dir))
            env("kill -9 $$")                       # ended from outside says nothing about the tools
            self.assertFalse(capture_tools.broken(self.dir))
            self.assertEqual(capture_tools.state(self.dir), {"state": "ready"})
            env("echo 'ImportError: av' >&2; exit 1")
            self.assertTrue(capture_tools.broken(self.dir))
            s = capture_tools.state(self.dir)
            self.assertEqual((s["state"], s["code"]), ("failed", "broken"))
            self.assertFalse(capture_tools.ready(self.dir))

            self.assertEqual(capture_jobs.tools_do(self.dir, "setup")["state"], "installing")
            for says, whole in (("exit 1", False), ("exit 0", True)):
                def run(uv, folder, *args):
                    if args[0] == "venv":
                        self.assertFalse((d / "env").exists() or (d / "python").exists())
                        env(says)
                with mock.patch.object(capture_tools, "_uv"), mock.patch.object(capture_tools, "_run", run):
                    if whole:
                        capture_tools.make(self.dir)
                    else:                           # it does not say ready of what does not start
                        with self.assertRaises(capture_tools.Failed):
                            capture_tools.make(self.dir)
                self.assertEqual(capture_tools.ready(self.dir), whole)

    def test_the_pins_are_whole(self):
        for name, sha in capture_tools.UV.values():
            self.assertRegex(sha, r"\A[0-9a-f]{64}\Z")
            self.assertTrue(name.startswith("uv-"))
        text = (ROOT / "requirements-captures.txt").read_text(encoding="utf-8")
        for name in ("faster-whisper", "av", "pillow", "numpy"):
            self.assertRegex(text, rf"(?m)^{name}==\S+ \\$")


class Addresses(test_captures.Addresses):
    """The new addresses, with the checks of the others: they are in the same two lists."""

    def test_the_tools_are_asked_for_by_a_person(self):
        with mock.patch.object(capture_tools, "unsupported", return_value=""):
            st, d = self.ask("GET", "/api/captures/tools")
            self.assertEqual((st, d["tools"]["state"]), (200, "missing"))
            st, d = self.ask("POST", "/api/captures/tools", {"do": "setup"})
            self.assertEqual((st, d["tools"]["state"]), (200, "installing"))
            st, d = self.ask("POST", "/api/captures/tools", {"do": "cancel"})
            self.assertEqual((st, d["tools"]["state"]), (200, "missing"))
            self.assertEqual(self.ask("POST", "/api/captures/tools", {"do": "x"})[0], 400)
        self.on = False
        self.assertEqual(self.ask("GET", "/api/captures/tools")[0], 404)

    def test_reading_again_is_refused_without_a_video(self):
        cid = self.ask("POST", "/api/captures/start", {})[1]["capture"]["id"]
        st, d = self.ask("POST", "/api/captures/read", {"id": cid})
        self.assertEqual((st, d["error"]), (409, "no_video"))
        self.assertEqual(self.ask("POST", "/api/captures/read", {"id": "../x"})[0], 404)


for _n in dir(test_captures.Addresses):         # run once, where they are
    if _n.startswith("test_") and _n not in vars(Addresses):
        setattr(Addresses, _n, None)


class Words(unittest.TestCase):
    """The transcript's rules: plain Python."""

    @staticmethod
    def say(who, start, text, step=.3):
        return [[who, round(start + k * step, 2), round(start + (k + 1) * step, 2), " " + w]
                for k, w in enumerate(text.split())]

    def lines(self, *words):
        return [(x["who"], x["text"]) for x in capture_worker.transcript({"words": sum(words, [])})]

    def test_what_the_microphone_heard_from_the_loudspeakers_is_kept_once(self):
        text = "We measured the pond twice last week."
        self.assertEqual(self.lines(self.say("others", 5, text), self.say("me", 5.1, text)), [("others", text)])
        # with a word misheard
        self.assertEqual(self.lines(self.say("others", 5, text), self.say("me", 5.1, text.replace("pond", "bond"))),
                         [("others", text)])

    def test_what_i_said_in_the_same_breath_stays(self):
        got = self.lines(self.say("others", 5, "The roof has to wait."),
                         self.say("me", 5.1, "The roof has to wait. I can order the paint on Monday then."))
        self.assertEqual(got, [("others", "The roof has to wait."), ("me", "I can order the paint on Monday then.")])

    def test_a_short_sentence_of_mine_beside_a_long_echo_stays(self):
        mine = "Could we ask for a second opinion"
        far = "If it rains the work on the bird table moves by one day and the plan has to wait as well"
        got = self.lines(self.say("others", 7.5, far), self.say("me", 5, mine) + self.say("me", 7.6, far))
        self.assertEqual(got, [("me", mine), ("others", far)])

    def test_an_echo_whose_first_word_has_a_wrong_time_goes(self):
        far = "If it rains on Friday the paint has to wait"
        others = self.say("others", 10, far)
        others[0][1:3] = [4, 9.9]
        self.assertEqual(self.lines(others, self.say("me", 10.1, far)), [("others", far)])

    def test_a_short_answer_right_after_their_question_stays(self):
        ask = "Can we move the picnic to Friday?"
        for mine in ("Yes, that works.", "No, sorry.", "Yes."):
            for later in (.4, .9, 1.2):
                with self.subTest(mine=mine, later=later):
                    got = self.lines(self.say("others", 5, ask),
                                     self.say("me", 5.1, ask) + self.say("me", 5 + 7 * .3 + later, mine))
                    self.assertEqual(got, [("others", ask), ("me", mine)])

    def test_a_short_word_both_said_is_mine_without_an_echo(self):
        self.assertEqual(self.lines(self.say("others", 5, "Okay."), self.say("me", 5.4, "Okay.")),
                         [("others", "Okay."), ("me", "Okay.")])
        got = self.lines(self.say("others", 5, "I would say yes to that plan"), self.say("me", 5.9, "Yes."))
        self.assertIn(("me", "Yes."), got)

    def test_a_goodbye_both_say_is_mine_without_an_echo(self):
        bye = "Thank you very much."
        for later in (.5, .8):
            with self.subTest(later=later):
                self.assertEqual(self.lines(self.say("others", 20, bye), self.say("me", 20 + later, bye)),
                                 [("others", bye), ("me", bye)])
        # with loudspeakers it is an echo
        far = "We measured the pond twice last week."
        self.assertEqual(self.lines(self.say("others", 5, far) + self.say("others", 20, bye),
                                    self.say("me", 5.1, far) + self.say("me", 20.5, bye)),
                         [("others", far), ("others", bye)])

    def test_a_short_word_goes_where_the_loudspeakers_are_heard(self):
        far = "We measured the pond twice last week."
        got = self.lines(self.say("others", 5, far) + self.say("others", 12, "Okay."),
                         self.say("me", 5.1, far) + self.say("me", 12.1, "Okay."))
        self.assertEqual(got, [("others", far), ("others", "Okay.")])

    def test_the_same_words_later_are_mine(self):
        got = self.lines(self.say("others", 5, "On Monday then."), self.say("me", 9, "On Monday then."))
        self.assertEqual(got, [("others", "On Monday then."), ("me", "On Monday then.")])

    def test_one_common_word_at_the_same_time_is_not_taken_from_me(self):
        got = self.lines(self.say("others", 5, "Look at the drawing now please"), self.say("me", 5, "I like the colour a lot"))
        self.assertIn(("me", "I like the colour a lot"), got)

    def test_lines_are_in_order_with_their_times(self):
        w = self.say("me", 8, "Yes.") + self.say("others", 1, "First.") + self.say("others", 20, "Last.")
        self.assertEqual([(x["start"], x["who"]) for x in capture_worker.transcript({"words": w})],
                         [(1, "others"), (8, "me"), (20, "others")])


class Starts(unittest.TestCase):
    def test_pictures_made_before_do_not_count_as_getting_somewhere(self):
        with tempfile.TemporaryDirectory(prefix="ens-capture-starts-") as t:
            (Path(t) / "pictures").mkdir()
            self.assertIs(capture_worker.pictures(Path("none.webm"), Path(t), 1, 1.0), False)


@unittest.skipUnless(np, "numpy is not here")
class Slides(unittest.TestCase):
    """The picture rules on small grey pictures."""

    def setUp(self):
        self.rng = np.random.default_rng(3)

    def page(self, k):
        p = np.full((90, 160), 250, np.uint8)
        r = np.random.default_rng(100 + k)
        for y in range(20, 60, 10):
            p[y:y + 3, 10:10 + r.integers(40, 90)] = r.integers(20, 120)
        p[8:13, 10:30 + 9 * (k % 5)] = 40
        return p

    def film(self, pages, cam=True):
        out = []
        for k in pages:
            p = self.page(k).copy()
            if cam:
                p[68:88, 128:157] = self.rng.integers(60, 200, (20, 29))
            out.append(p)
        return np.stack(out)

    def test_one_per_slide_and_none_for_the_webcam(self):
        got = capture_worker.slides(self.film([1] * 40 + [2] * 15 + [3] * 60))
        self.assertEqual([(a, again) for a, _, again in got], [(0, []), (40, []), (55, [])])

    def test_a_slide_shown_again_is_the_same_picture(self):
        got = capture_worker.slides(self.film([1] * 30 + [2] * 30 + [1] * 30))
        self.assertEqual([(a, again) for a, _, again in got], [(0, [60]), (30, [])])

    def test_only_webcams_give_one_picture(self):
        f = self.rng.integers(0, 255, (90, 90, 160)).astype(np.uint8)
        self.assertEqual(len(capture_worker.slides(f)), 1)

    def test_nothing_and_one_look(self):
        self.assertEqual(capture_worker.slides(np.zeros((0, 90, 160), np.uint8)), [])
        self.assertEqual(capture_worker.slides(self.film([1])), [(0, 0, [])])


TOOLS, VIDEO = os.environ.get("ENSEMBLE_CAPTURE_TOOLS"), os.environ.get("ENSEMBLE_CAPTURE_VIDEO")


@unittest.skipUnless(TOOLS and VIDEO, "needs the speech tools and a generated recording")
class Whole(unittest.TestCase):
    """The real program on a generated recording, against what was said and shown in it."""

    def test_it(self):
        t = tempfile.TemporaryDirectory(prefix="ens-capture-whole-", ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        d = Path(t.name) / "cap"
        d.mkdir()
        shutil.copy(VIDEO, d / "video.webm")
        state = Path(TOOLS).parent
        with subprocess.Popen([str(capture_tools.python(state)), "-I", str(ROOT / "capture_worker.py"), str(d), "video.webm",
                               str(capture_tools.model(state)), str(capture_jobs.threads())], stdin=subprocess.PIPE) as p:
            code = p.wait()
        self.assertEqual(code, 0)
        truth = json.loads(Path(VIDEO).with_suffix(".truth.json").read_text(encoding="utf-8"))
        shown = json.loads((d / "pictures" / "pictures.json").read_text(encoding="utf-8"))["pictures"]
        self.assertEqual(len(shown), len(truth["slides"]))
        for a, b in zip(shown, truth["slides"]):
            self.assertAlmostEqual(a["time"], b, delta=2)
            self.assertTrue((d / "pictures" / a["file"]).is_file())
        lines = json.loads((d / "transcript.json").read_text(encoding="utf-8"))["lines"]

        def words(rows, who):
            return [w for x in rows if x["who"] == who for w in map(capture_worker.plain, x["text"].split()) if w]
        for who in ("others", "me"):
            m = capture_worker.difflib.SequenceMatcher(None, words(truth["said"], who), words(lines, who), autojunk=False)
            self.assertGreater(m.ratio(), .95, who)
        self.assertFalse((d / "transcript-work").exists())


if __name__ == "__main__":
    unittest.main()

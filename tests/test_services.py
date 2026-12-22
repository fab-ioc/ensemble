"""Services (#437, P482 step 2): a built-in initiative switched on in Settings.

The sample Service in tests/services/sample does what plan.json in its setup
says. Its checks run in the test's thread (tick(background=False) or
run_check); a PO is "idle" or "busy" as the test says, and what the hub would
type into it is captured.
"""
import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import experimental  # noqa: E402
import service_hub  # noqa: E402
import slack_channel  # noqa: E402

PORT = 8797
SAMPLES = Path(__file__).resolve().parent / "services"


def local(y, mo, d, h, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


MON_10 = local(2026, 11, 30, 10)      # a Monday, in working hours
MON_20 = local(2026, 11, 30, 20)      # the same Monday, after hours
SAT_10 = local(2026, 12, 5, 10)       # a Saturday


class Hub(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        self.root = base / "EnsembleProjects"
        self.root.mkdir()
        self.state = base / "state"
        self.state.mkdir()
        self.exp = True
        self.started = []
        self.typed = []             # (room id, line)
        self.po = {}                # room id -> "idle" | "busy" | "stopped"; default idle
        self.rows = []

        def start(handler, room_full):
            self.started.append(room_full["id"])
            return [{"identity": "claude", "ptyId": 7}]

        def po_state(room_id):
            return self.po.get(room_id, "idle"), SimpleNamespace(room=room_id)

        def type_input(sess, line, *a, **k):
            self.typed.append((sess.room, line))
            return True

        for p in (mock.patch.object(dashboard, "PROJECTS_ROOT", self.root),
                  mock.patch.object(dashboard, "DASHBOARD_DIR", self.state),
                  mock.patch.object(dashboard, "PROJECTS_FILE", self.state / "projects.json"),
                  mock.patch.object(dashboard, "SESSION_PROJECTS_FILE", self.state / "session_projects.json"),
                  mock.patch.object(dashboard, "LABELS_FILE", self.state / "labels.json"),
                  mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
                  mock.patch.object(dashboard, "load_sessions", lambda *a, **k: list(self.rows)),
                  mock.patch.object(dashboard, "operator_name", lambda: "sam"),
                  mock.patch.object(dashboard.agents, "get_agent",
                                    lambda k: SimpleNamespace(installed=lambda: True) if k in ("claude", "codex") else None),
                  mock.patch.object(dashboard.Handler, "_start_or_resume_room", start),
                  mock.patch.dict(dashboard._RESUMES, {}, clear=True),
                  mock.patch.object(experimental, "enabled", lambda: self.exp),
                  mock.patch.object(experimental, "allowed", lambda: True),
                  mock.patch.object(service_hub, "SERVICE_DIRS", [SAMPLES]),
                  mock.patch.object(slack_channel, "_po_state", po_state),
                  mock.patch.object(dashboard, "_type_input", type_input),
                  mock.patch.object(service_hub, "_log", lambda *a: None)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.setup = self.state / "services" / "sample"

    # ---- helpers ----
    def call(self, method, path, body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        h = dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version = path, method, "HTTP/1.1"
        h.requestline = f"{method} {path} HTTP/1.1"
        h.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/json",
                     "Host": f"127.0.0.1:{PORT}"}
        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        h.client_address = ("127.0.0.1", 50000)
        h.server = SimpleNamespace(server_address=("127.0.0.1", PORT))
        h.log_message = lambda *a: None
        h._page_refusal = lambda: ""
        (h.do_POST if method == "POST" else h.do_GET)()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b" ", 2)[1]), json.loads(payload or b"{}")

    def switch(self, on=True):
        return self.call("POST", "/api/services/switch", {"name": "sample", "on": on})

    def plan(self, **plan):
        self.setup.mkdir(parents=True, exist_ok=True)
        (self.setup / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def checks(self):
        try:
            return len((self.setup / "seen.txt").read_text().splitlines())
        except OSError:
            return 0

    def service_project(self):
        return service_hub.project_of("sample")

    def other_po(self, name="Option Trading"):
        ok, proj, _ = dashboard.register_project(name)
        self.assertTrue(ok)
        rid = chatroom.create_room(f"{name} PO", [{"identity": "claude", "agent": "claude"}])["id"]
        self.assertEqual(dashboard.set_project_po(proj["id"], rid), (True, "ok"))
        return proj["id"], rid

    def notices(self, rid):
        return [m for m in chatroom.get_room(rid)["messages"] if m.get("kind") == "notice"]

    def view(self):
        return next(v for v in service_hub.view() if v["name"] == "sample")


class OnAndOff(Hub):
    def test_off_by_default_and_nothing_runs(self):
        v = self.view()
        self.assertFalse(v["on"])
        self.assertEqual((v["title"], v["projectId"]), ("Sample", ""))
        self.assertIn("<svg", v["icon"])
        self.assertEqual(service_hub.tick(MON_10, background=False), [])
        self.assertEqual(self.checks(), 0)
        self.assertIsNone(self.service_project(), "no initiative until it is switched on")

    def test_on_makes_its_initiative_and_po_and_starts_checks(self):
        status, out = self.switch(True)
        self.assertEqual(status, 200, out)
        self.assertTrue(out["service"]["on"])
        p = self.service_project()
        self.assertEqual((p["name"], p["kind"], p["service"]), ("Sample", "documents", "sample"))
        room = chatroom.get_room(p["poRoomId"], public=False)
        self.assertEqual(self.started, [p["poRoomId"]], "a fresh PO is started")
        self.assertIn("This initiative is the Service 'Sample'", room["spec"])
        self.assertIn("a test of the Services frame", room["spec"], "its PO.md is in the charter")
        self.assertIn(str(self.setup), room["spec"])
        self.assertEqual(service_hub.tick(MON_10, background=False), ["sample"])
        self.assertEqual(self.checks(), 1)

    def test_off_stops_checks_and_keeps_setup_and_chat_and_on_again_reuses_them(self):
        self.switch(True)
        p = self.service_project()
        self.plan(note="mine")
        service_hub.tick(MON_10, background=False)
        self.assertEqual(self.switch(False)[0], 200)
        self.assertEqual(service_hub.tick(MON_10 + 3600, background=False), [])
        self.assertEqual(self.checks(), 1)
        self.assertEqual(json.loads((self.setup / "plan.json").read_text()), {"note": "mine"})
        self.assertIsNotNone(chatroom.get_room(p["poRoomId"]), "its chat is kept")
        self.assertEqual(self.service_project()["id"], p["id"], "its initiative is kept")
        self.switch(True)
        self.assertEqual(self.service_project()["poRoomId"], p["poRoomId"], "the same PO chat again")
        self.assertEqual(len(self.started), 1, "no second PO")
        self.assertEqual(len([x for x in dashboard.load_projects() if x.get("service")]), 1)

    def test_a_project_with_the_name_already_gives_it_a_service_name(self):
        ok, _, _ = dashboard.register_project("Sample")
        self.assertTrue(ok)
        self.assertEqual(self.switch(True)[0], 200)
        self.assertEqual(self.service_project()["name"], "Sample (Service)")

    def test_its_initiative_cannot_be_renamed_rekeyed_changed_or_deleted(self):
        self.switch(True)
        pid = self.service_project()["id"]
        for path, body in (("/api/projects/rename", {"name": "Other"}), ("/api/projects/key", {"key": "ZZ"}),
                           ("/api/projects/kind", {"kind": "code"}), ("/api/projects/delete", {}),
                           ("/api/projects/close", {})):
            status, out = self.call("POST", path, {"projectId": pid, **body})
            self.assertEqual((status, out.get("error")), (403, "service"), path)
        p = self.service_project()
        self.assertEqual((p["name"], p["kind"]), ("Sample", "documents"))
        other, _ = self.other_po()
        self.assertEqual(self.call("POST", "/api/projects/rename", {"projectId": other, "name": "Options"})[0], 200)

    def test_the_project_list_marks_it(self):
        self.switch(True)
        p = self.service_project()
        g = next(x for x in dashboard.build_projects()["projects"] if x["id"] == p["id"])
        self.assertEqual(g["service"], "sample")


class ExperimentalOff(Hub):
    def test_off_hides_everything_and_runs_nothing(self):
        self.switch(True)
        p = self.service_project()
        self.rows = [{"roomId": p["poRoomId"], "sessionId": p["poRoomId"], "cwd": p["home"], "updatedAt": 1}]
        dashboard.assign_session_project(p["poRoomId"], p["id"])
        self.exp = False
        self.assertEqual(service_hub.tick(MON_10, background=False), [])
        self.assertEqual(self.checks(), 0)
        self.assertEqual(self.call("GET", "/api/services")[0], 404)
        self.assertEqual(self.switch(True)[0], 403)
        self.assertEqual(self.call("POST", "/api/services/check-now", {"name": "sample"})[0], 403)
        built = dashboard.build_projects()["projects"]
        self.assertNotIn(p["id"], [x["id"] for x in built], "its initiative is hidden")
        self.assertFalse(any(s.get("roomId") == p["poRoomId"] for g in built for s in g["sessions"]),
                         "its PO is not anywhere else either (not in Unassigned)")
        self.assertIsNone(service_hub.run_check("sample", MON_10, force=True))
        self.exp = True
        self.assertEqual(service_hub.tick(MON_10, background=False), ["sample"], "on again, it runs again")

    def test_a_pinned_service_is_not_named_while_off(self):
        self.switch(True)
        pid = self.service_project()["id"]
        orig = dashboard.load_settings
        with mock.patch.object(dashboard, "load_settings", lambda: {**orig(), "pinnedProjects": [pid]}):
            self.assertEqual(dashboard.build_projects()["summary"]["pinned"], [pid])
            self.exp = False
            self.assertEqual(dashboard.build_projects()["summary"]["pinned"], [])
            self.exp = True
            self.assertEqual(dashboard.build_projects()["summary"]["pinned"], [pid], "the pin comes back")

    def test_a_model_run_is_refused_while_off(self):
        self.switch(True)
        m = service_hub.manifest("sample")
        ctx = service_hub.Ctx(m, MON_10, m["schedule"])
        self.exp = False
        with mock.patch.object(service_hub, "_run_claude") as run, self.assertRaises(service_hub.ModelError):
            ctx.model("hello")
        run.assert_not_called()


class ClaudeOff(Hub):
    """#445: Claude switched off in Settings › Coding agents: no claude -p run."""

    def test_a_model_run_is_refused_while_claude_is_off(self):
        self.switch(True)
        m = service_hub.manifest("sample")
        ctx = service_hub.Ctx(m, MON_10, m["schedule"])
        with mock.patch.object(service_hub.agent_switch, "is_on", side_effect=lambda k: k != "claude"), \
                mock.patch.object(service_hub, "_run_claude") as run, \
                self.assertRaises(service_hub.ModelError) as cm:
            ctx.model("hello")
        run.assert_not_called()
        self.assertEqual(str(cm.exception), service_hub.CLAUDE_OFF)
        self.assertEqual(ctx.runs, 0, "a refused run is not its one run")

    def test_the_last_door_starts_no_claude(self):
        with mock.patch.object(service_hub.agent_switch, "is_on", side_effect=lambda k: k != "claude"), \
                mock.patch.object(service_hub.subprocess, "Popen",
                                  side_effect=AssertionError("claude -p started")):
            res = service_hub._run_claude("hello")
        self.assertEqual(res["error"], service_hub.CLAUDE_OFF)
        self.assertEqual((res["text"], res["tokens"]), ("", 0))


class Schedule(Hub):
    def test_working_hours_and_pace(self):
        s = service_hub.manifest("sample")["schedule"]
        self.assertTrue(service_hub.in_hours(s, MON_10))
        self.assertFalse(service_hub.in_hours(s, MON_20))
        self.assertFalse(service_hub.in_hours(s, SAT_10))
        self.assertEqual(service_hub.interval(s, MON_10), 60)
        self.assertEqual(service_hub.interval(s, MON_20), 900)
        self.assertEqual(service_hub.schedule_words(s),
                         "Every minute, Mon–Fri 09:00–18:00; every 15 minutes otherwise")

    def test_checks_follow_the_schedule(self):
        self.switch(True)
        self.assertEqual(service_hub.tick(MON_10, background=False), ["sample"])
        self.assertEqual(service_hub.tick(MON_10 + 30, background=False), [])
        self.assertEqual(service_hub.tick(MON_10 + 60, background=False), ["sample"])
        self.assertEqual(service_hub.tick(MON_20, background=False), ["sample"])
        self.assertEqual(service_hub.tick(MON_20 + 60, background=False), [], "slower after hours")
        self.assertEqual(service_hub.tick(MON_20 + 900, background=False), ["sample"])
        self.assertEqual(self.checks(), 4)

    def test_the_setup_can_change_the_schedule(self):
        self.switch(True)
        (self.setup / "schedule.json").write_text(json.dumps({"everyS": 120}))
        service_hub.tick(MON_10, background=False)
        self.assertEqual(service_hub.tick(MON_10 + 60, background=False), [])
        self.assertEqual(service_hub.tick(MON_10 + 120, background=False), ["sample"])
        self.assertIn("Every 2 minutes", self.view()["scheduleWords"])

    def test_settings_shows_the_hours_in_force(self):
        """#464: schedule.json's hours replace the shipped ones on the Settings line."""
        self.switch(True)
        (self.setup / "schedule.json").write_text(json.dumps(
            {"everyS": 60, "outsideEveryS": 900, "hours": {"days": [1, 2, 3, 4, 5], "from": "07:00", "to": "20:00"}}))
        words = self.view()["scheduleWords"]
        self.assertIn("07:00", words)
        self.assertIn("20:00", words)
        self.assertNotIn("08:00", words)

    def test_a_wait_the_check_reports_is_shown_and_is_not_a_failure(self):
        """#464: Slack's ratelimited: the state line says so; no failure, no notice."""
        self.switch(True)
        self.plan(wait={"why": "Slack asked to slow down", "until": MON_10 + 600})
        service_hub.run_check("sample", MON_10)
        v = self.view()
        self.assertEqual(v["wait"], {"why": "Slack asked to slow down", "until": MON_10 + 600})
        self.assertEqual((v["failures"], v["down"], v["lastCheck"]["ok"]), (0, False, True))
        self.plan()
        service_hub.run_check("sample", MON_10 + 700, force=True)
        self.assertIsNone(self.view()["wait"], "cleared once the check no longer waits")

    def test_one_catch_up_after_a_sleep(self):
        self.switch(True)
        service_hub.tick(MON_10 - 3 * 3600, background=False)
        self.assertEqual(self.checks(), 1)
        # Three hours asleep: one check, not 180.
        self.assertEqual(service_hub.tick(MON_10, background=False), ["sample"])
        self.assertEqual(service_hub.tick(MON_10 + 5, background=False), [])
        self.assertEqual(service_hub.tick(MON_10 + 10, background=False), [])
        self.assertEqual(self.checks(), 2)

    def test_checks_never_overlap(self):
        self.switch(True)
        self.plan(sleep=0.6)
        t = threading.Thread(target=service_hub.run_check, args=("sample", MON_10))
        t.start()
        for _ in range(100):
            if service_hub.running("sample"):
                break
            time.sleep(0.01)
        self.assertTrue(service_hub.running("sample"))
        self.assertIsNone(service_hub.run_check("sample", MON_10 + 1000, force=True))
        self.assertEqual(service_hub.tick(MON_10 + 1000, background=False), [], "not started while one runs")
        status, out = self.call("POST", "/api/services/check-now", {"name": "sample"})
        self.assertEqual((status, out["started"]), (200, False))
        t.join(5)
        self.assertEqual(self.checks(), 1)

    def test_check_now_runs_one_when_not_due(self):
        self.switch(True)
        service_hub.run_check("sample", time.time())
        status, out = self.call("POST", "/api/services/check-now", {"name": "sample"})
        self.assertEqual((status, out["started"]), (200, True))
        for _ in range(200):
            if self.checks() == 2 and not service_hub.running("sample"):
                break
            time.sleep(0.01)
        self.assertEqual(self.checks(), 2)


class Tokens(Hub):
    def test_tokens_and_cost_add_up_per_day(self):
        self.switch(True)
        self.plan(model="what is new?")
        res = {"text": "nothing", "tokens": 120, "costUsd": 0.002, "error": ""}
        with mock.patch.object(service_hub, "_run_claude", return_value=res) as run:
            service_hub.run_check("sample", MON_10)
            service_hub.run_check("sample", MON_10 + 60)
            service_hub.run_check("sample", local(2026, 12, 1, 10))
        self.assertEqual(run.call_count, 3)
        self.assertEqual(service_hub.today("sample", MON_10),
                         {"checks": 2, "failed": 0, "tokens": 240, "costUsd": 0.004})
        self.assertEqual(service_hub.today("sample", local(2026, 12, 1, 11))["tokens"], 120)

    def test_one_model_run_a_check(self):
        self.switch(True)
        self.plan(model="one", model2="two")
        res = {"text": "", "tokens": 50, "costUsd": 0.001, "error": ""}
        with mock.patch.object(service_hub, "_run_claude", return_value=res) as run:
            entry = service_hub.run_check("sample", MON_10)
        self.assertEqual(run.call_count, 1)
        self.assertFalse(entry["ok"])
        self.assertIn("one model run", entry["error"])
        self.assertEqual(service_hub.today("sample", MON_10)["tokens"], 50, "the run that was made counts")

    def test_the_run_is_the_cheapest_model_and_its_usage_is_read(self):
        out = json.dumps({"type": "result", "is_error": False, "result": "ok", "total_cost_usd": 0.0031,
                          "usage": {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 100,
                                    "cache_read_input_tokens": 1000}})
        seen = {}

        class P:
            pid = 0

            def __init__(self, cmd, **kw):
                seen["cmd"], seen["kw"] = cmd, kw

            def communicate(self, inp=None, timeout=None):
                seen["stdin"] = inp
                return out, ""

            def kill(self):
                pass

        with mock.patch.object(service_hub.subprocess, "Popen", P), \
                mock.patch.object(service_hub.os, "killpg", lambda *a: None):
            res = service_hub._run_claude("hello", system="be short")
        self.assertEqual(res, {"text": "ok", "tokens": 1115, "costUsd": 0.0031, "error": ""})
        cmd = seen["cmd"]
        self.assertEqual(cmd[1:4], ["-p", "--model", "haiku"])
        self.assertIn("--no-session-persistence", cmd)
        self.assertEqual(seen["stdin"], "hello")
        self.assertTrue(seen["kw"]["start_new_session"])


class HandOff(Hub):
    def test_a_hand_off_reaches_another_po_as_a_guest_row(self):
        self.switch(True)
        other, orid = self.other_po()
        key = dashboard.project_keys()[other]
        self.plan(handoffs=[{"to": key, "text": "Can we move the launch?", "who": "Ana",
                             "where": "#launch-team", "url": "https://example.slack.com/archives/C0123456789/p1",
                             "key": "m1"},
                            {"to": "No such project", "text": "lost"}])
        entry = service_hub.run_check("sample", MON_10)
        self.assertEqual(entry["handoffs"], 1)
        rows = self.notices(orid)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r["noticeKind"], "slack", "drawn by #431's row code")
        self.assertEqual((r["slack"]["author"], r["slack"]["service"], r["slack"]["where"], r["slack"]["text"]),
                         ("Ana", "Sample", "#launch-team", "Can we move the launch?"))
        self.assertTrue(r["slack"]["permalink"].startswith("https://"))
        self.assertTrue(dashboard._hub_row(r), "a one-agent chat shows it among its turns")
        # That PO is told, once, with a [service] line.
        lines = [ln for rid, ln in self.typed if rid == orid]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("[service] Sample has 1 message"))
        self.assertIn("Can we move the launch?", lines[0])
        # The same key again is not posted again.
        service_hub.run_check("sample", MON_10 + 60)
        self.assertEqual(len(self.notices(orid)), 1)

    def test_a_channel_message_goes_to_the_channel_code_not_a_router_row(self):
        """#439: the hand-offs from a routing row a channel setting made (source
        settings) all go to slack_channel.take, past the 50 cap, one call per
        initiative; never a Router guest row, a [service] line or a routing line."""
        import slack_channel
        self.switch(True)
        other, orid = self.other_po()
        hs = [{"to": "Option Trading", "text": f"m{i}", "source": "settings", "kind": "info",
               "slack": {"channel": "C0123456789", "ts": f"17950{i:05d}.000000", "text": f"m{i}"}}
              for i in range(70)]
        self.plan(handoffs=hs + [{"to": "Option Trading", "text": "Is staging down?", "who": "Avery",
                                  "where": "DM", "key": "q1", "kind": "question"}])
        calls = []
        with mock.patch.object(slack_channel, "take",
                               side_effect=lambda p, got, now: calls.append((p["name"], len(got))) or 3):
            entry = service_hub.run_check("sample", MON_10)
        self.assertEqual(calls, [("Option Trading", 70)])
        self.assertEqual(entry["handoffs"], 4, "what take showed, and the one Router row")
        rows = self.notices(orid)
        self.assertEqual([r["slack"]["author"] for r in rows], ["Avery"])
        lines = [ln for rid, ln in self.typed if rid == orid]
        self.assertEqual(len(lines), 1)
        self.assertNotIn("m1", lines[0])

    def test_a_question_and_a_follow_up_say_so_on_the_row_and_in_the_po_line(self):
        """#464: the kind shows in the row's existing label; a question asks for read-only analysis."""
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "Is staging down?", "who": "Avery", "where": "DM",
                             "key": "q1", "kind": "question"},
                            {"to": "Option Trading", "text": "ok, merged", "who": "Bob", "where": "#launch",
                             "key": "i1", "kind": "info", "followUp": "10:42"}])
        service_hub.run_check("sample", MON_10)
        rows = self.notices(orid)
        self.assertEqual(len(rows), 2)
        self.assertIn("(Sample · DM · question): Is staging down?", rows[0]["text"])
        self.assertEqual((rows[0]["slack"]["messageKind"], rows[0]["slack"]["personIn"]), ("question", True))
        self.assertIn("(Sample · #launch · info): Follow-up to the 10:42 message: ok, merged", rows[1]["text"])
        self.assertEqual(rows[0]["noticeKind"], rows[1]["noticeKind"])
        lines = [ln for rid, ln in self.typed if rid == orid]
        self.assertEqual(len(lines), 1, "two hand-offs, one line to that PO")
        self.assertIn("A question means the person is in that conversation: do read-only analysis", lines[0])

    # ---- P523a: the Service's own chat links each hand-off's row ----
    def routed(self):
        own = self.service_project()["poRoomId"]
        return [r for r in self.notices(own) if (r.get("slack") or {}).get("kind") == "routed"]

    def test_the_service_chat_links_the_row_a_hand_off_posted(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "Is staging down?", "who": "Avery", "where": "DM",
                             "key": "q1", "kind": "question"}])
        service_hub.run_check("sample", MON_10)
        row = self.notices(orid)[0]
        told = self.routed()
        self.assertEqual(len(told), 1)
        r = told[0]
        self.assertEqual(r["noticeKind"], "slack", "drawn by the Service's row code, outside the fold")
        self.assertEqual([(x["room"], x["mid"]) for x in r["slack"]["routes"]], [(orid, row["id"])])
        link = f"http://127.0.0.1:{service_hub.hub_links.hub_port()}/session?room={orid}&msg={row['id']}"
        self.assertEqual(r["text"], f"Routed a Slack message to Option Trading: **Avery** (DM · question) {link}")
        self.assertEqual(dashboard.resolve_message_ref(orid, row["id"])["id"], row["id"], "the link resolves")
        # The Service's own PO is not woken by it.
        self.assertFalse([ln for rid, ln in self.typed if rid == self.service_project()["poRoomId"]])

    def test_a_deduped_hand_off_links_the_row_already_there(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "deploy done", "who": "Bob", "key": "i9"}])
        service_hub.run_check("sample", MON_10)
        first = self.notices(orid)[0]
        # The Service's chat does not link it (a row from before P523a): the hand-off comes again.
        own = self.service_project()["poRoomId"]
        real = chatroom.get_room
        with mock.patch.object(chatroom, "get_room",
                               lambda rid, *a, **k: ({**real(rid), "messages": []} if rid == own
                                                     else real(rid, *a, **k))):
            service_hub.run_check("sample", MON_10 + 60)
        rows = self.notices(orid)
        self.assertEqual(len(rows), 1, "not posted again")
        told = self.routed()
        self.assertEqual(len(told), 2)
        self.assertEqual([(x["room"], x["mid"], x.get("again")) for x in told[1]["slack"]["routes"]],
                         [(orid, first["id"], True)])
        self.assertIn("(already in its chat)", told[1]["text"])
        self.assertIn(f"&msg={first['id']}", told[1]["text"])
        # Once the Service's chat links that row, the same hand-off again adds nothing.
        service_hub.run_check("sample", MON_10 + 120)
        self.assertEqual(len(self.routed()), 2)

    def test_one_key_twice_in_a_check_names_its_row_once(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "x", "who": "Bob", "key": "k"},
                            {"to": "Option Trading", "text": "x", "who": "Bob", "key": "k"}])
        service_hub.run_check("sample", MON_10)
        self.assertEqual(len(self.notices(orid)), 1)
        told = self.routed()
        self.assertEqual(len(told[0]["slack"]["routes"]), 1)
        self.assertNotIn("already in its chat", told[0]["text"])

    def test_a_failing_routing_line_does_not_fail_the_check(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "deploy done", "who": "Bob", "key": "f1"}])
        with mock.patch.object(service_hub, "_tell_routes", side_effect=OSError("disk full")):
            entry = service_hub.run_check("sample", MON_10)
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["handoffs"], 1)
        self.assertEqual(len(self.notices(orid)), 1, "the hand-off row is posted")
        self.assertEqual(self.view()["lastCheck"]["ok"], True, "the check is recorded")
        self.assertTrue((self.state / "services" / "sample" / "_hub" / "checks.jsonl").exists(), "and logged")
        self.assertEqual(len([ln for rid, ln in self.typed if rid == orid]), 1, "and its PO is told")
        self.assertEqual(self.routed(), [])

    def test_a_grouped_line_has_one_link_per_destination(self):
        self.switch(True)
        other, orid = self.other_po()
        third, trid = self.other_po("Dock")
        self.plan(handoffs=[{"to": "Option Trading", "text": "a\nb", "who": "Ana and 2 others", "where": "#launch",
                             "key": "t1", "messages": 3},
                            {"to": "Dock", "text": "crane is late", "who": "Bob", "where": "DM", "key": "d1"},
                            {"to": "Dock", "text": "ok, merged", "who": "Cy", "where": "#yard", "key": "d2",
                             "kind": "info", "followUp": "10:42"},
                            {"to": "No such project", "text": "lost", "key": "x"}])
        entry = service_hub.run_check("sample", MON_10)
        self.assertEqual(entry["handoffs"], 3)
        told = self.routed()
        self.assertEqual(len(told), 1, "one line for the check")
        rows = self.notices(orid) + self.notices(trid)
        self.assertEqual([(x["room"], x["mid"]) for x in told[0]["slack"]["routes"]],
                         [(orid, x["id"]) for x in self.notices(orid)] + [(trid, x["id"]) for x in self.notices(trid)])
        text = told[0]["text"]
        self.assertTrue(text.startswith("Routed 3 Slack messages:\n- to Option Trading: **Ana and 2 others** (#launch) "))
        self.assertIn("- to Dock: **Cy** (#yard · info · follow-up) ", text)
        for r, rid in zip(rows, (orid, trid, trid)):
            self.assertIn(f"/session?room={rid}&msg={r['id']}", text)
        self.assertEqual(text.count("/session?room="), 3)

    def test_info_alone_asks_for_no_analysis(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "deploy done", "key": "i2", "kind": "info"}])
        service_hub.run_check("sample", MON_10)
        lines = [ln for rid, ln in self.typed if rid == orid]
        self.assertEqual(len(lines), 1)
        self.assertNotIn("read-only analysis", lines[0])

    def test_several_hand_offs_to_one_po_make_one_wake(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": f"reply {i}", "key": f"r{i}"} for i in range(4)])
        service_hub.run_check("sample", MON_10)
        lines = [ln for rid, ln in self.typed if rid == orid]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("[service] Sample has 4 messages"))

    def test_a_link_that_is_not_https_is_dropped_and_a_busy_po_is_told_later(self):
        self.switch(True)
        other, orid = self.other_po()
        self.po[orid] = "busy"
        self.plan(handoffs=[{"to": "Option Trading", "text": "hi", "url": "javascript:alert(1)"}])
        service_hub.run_check("sample", MON_10)
        self.assertEqual(self.notices(orid)[0]["slack"]["permalink"], "")
        self.assertEqual(self.typed, [])
        self.po[orid] = "idle"
        service_hub.tick(MON_10 + 1, background=False)
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(service_hub.queued("sample"), [])

    def test_a_check_still_running_when_switched_off_posts_and_types_nothing(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(sleep=0.6, handoffs=[{"to": "Option Trading", "text": "late"}], ask="late?")
        box = {}
        t = threading.Thread(target=lambda: box.update(e=service_hub.run_check("sample", MON_10)))
        t.start()
        time.sleep(0.2)
        self.assertTrue(service_hub.running("sample"))
        self.assertEqual(self.switch(False)[0], 200)
        t.join(5)
        self.assertNotIn("handoffs", box["e"])
        self.assertEqual(self.notices(orid), [])
        self.assertEqual(self.typed, [])
        self.assertEqual(service_hub.queued("sample"), [])

    def test_switched_off_right_as_it_posts_posts_and_types_nothing(self):
        self.switch(True)
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "late"}], ask="late?")
        real = service_hub._target

        def off_then_target(to):          # the off switch lands after the check ended, before its post
            self.assertEqual(self.switch(False)[0], 200)
            return real(to)

        with mock.patch.object(service_hub, "_target", off_then_target):
            entry = service_hub.run_check("sample", MON_10)
        self.assertEqual(entry["handoffs"], 0)
        self.assertEqual(self.notices(orid), [])
        self.assertEqual(self.typed, [])
        self.assertEqual(service_hub.queued("sample"), [])

    def test_what_waits_for_a_busy_po_is_not_typed_once_switched_off(self):
        self.switch(True)
        other, orid = self.other_po()
        self.po[orid] = "busy"
        self.plan(handoffs=[{"to": "Option Trading", "text": "hi"}])
        service_hub.run_check("sample", MON_10)
        self.assertEqual(len(service_hub.queued("sample")), 1)
        self.switch(False)
        self.po[orid] = "idle"
        self.assertEqual(service_hub.deliver("sample", MON_10 + 1), 0)
        service_hub.tick(MON_10 + 1, background=False)
        self.assertEqual(self.typed, [])
        self.switch(True)
        self.exp = False
        self.assertEqual(service_hub.deliver("sample", MON_10 + 2), 0, "nor while Experimental is off")
        self.exp = True
        self.assertEqual(service_hub.deliver("sample", MON_10 + 3), 1, "on again, it is told")

    def typed_line(self):
        """A [service] hand-off line as deliver types (and registers) it."""
        other, orid = self.other_po()
        self.plan(handoffs=[{"to": "Option Trading", "text": "hi"}])
        service_hub.run_check("sample", MON_10)
        lines = [ln for rid, ln in self.typed if rid == orid]
        self.assertEqual(len(lines), 1)
        return lines[0]

    def test_a_line_held_by_a_menu_is_dropped_once_switched_off(self):
        # _type_input says True while a slash-command menu holds the line; the
        # menu's drain (or a fresh session) types it later through _type_input_now.
        self.switch(True)
        line = self.typed_line()
        self.assertEqual(service_hub.line_of(line), "sample")
        self.assertTrue(service_hub.line_ok(line))
        self.switch(False)
        self.assertFalse(service_hub.line_ok(line))
        with mock.patch.object(dashboard.rotation, "reserve_hub_line") as reserve:
            self.assertTrue(dashboard._type_input_now(SimpleNamespace(id="pty-1", meta={"room": "r"}), line),
                            "dropped: nothing left for the menu's drain to try again")
        reserve.assert_not_called()
        self.switch(True)
        self.exp = False
        self.assertFalse(service_hub.line_ok(line), "nor while Experimental is off")
        self.exp = True
        self.assertTrue(service_hub.line_ok(line))
        with mock.patch.object(service_hub, "SERVICE_DIRS", []):
            self.assertFalse(service_hub.line_ok(line), "nor once its Service is gone")
        self.assertFalse(service_hub.line_ok("[service] Sample has 1 message for you: not the hub's"),
                         "a line the hub did not register is dropped")
        self.assertTrue(service_hub.line_ok("[slack] not a service line"))

    def test_a_held_line_is_its_services_even_when_another_title_starts_the_same(self):
        more = self.base / "more"
        shutil.copytree(SAMPLES / "sample", more / "sample-has")
        (more / "sample-has" / "service.json").write_text(json.dumps(
            {**json.loads((SAMPLES / "sample" / "service.json").read_text()), "title": "Sample has"}))
        with mock.patch.object(service_hub, "SERVICE_DIRS", [SAMPLES, more]):
            self.switch(True)
            line = self.typed_line()
            self.assertTrue(line.startswith("[service] Sample has 1 message"), "the titles collide")
            self.assertEqual(self.call("POST", "/api/services/switch", {"name": "sample-has", "on": True})[0], 200)
            self.switch(False)
            self.assertFalse(service_hub.line_ok(line), "Sample is off; Sample has being on does not let it through")
            self.switch(True)
            self.call("POST", "/api/services/switch", {"name": "sample-has", "on": False})
            self.assertTrue(service_hub.line_ok(line), "Sample is on; Sample has being off does not drop it")

    def test_the_hub_input_kind_is_registered(self):
        self.assertIn(("[service] ", "service"), dashboard.HUB_INPUT_KINDS)


class Wake(Hub):
    def test_the_po_is_woken_only_when_the_check_says_so(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        service_hub.run_check("sample", MON_10)
        self.assertEqual(self.typed, [], "nothing found, nobody woken")
        self.plan(ask="Is Ana a teammate or a guest?")
        service_hub.run_check("sample", MON_10 + 60)
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.typed[0][0], rid)
        self.assertTrue(self.typed[0][1].startswith("[service] Sample's check needs you: Is Ana"))

    def test_asks_wait_for_a_busy_po_and_go_as_one_line(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.po[rid] = "busy"
        self.plan(ask="first?")
        service_hub.run_check("sample", MON_10)
        self.plan(ask="second?")
        service_hub.run_check("sample", MON_10 + 60)
        self.assertEqual(self.typed, [])
        self.po[rid] = "idle"
        service_hub.tick(MON_10 + 61, background=False)
        self.assertEqual(len(self.typed), 1)
        self.assertIn("first?", self.typed[0][1])
        self.assertIn("second?", self.typed[0][1])


class DownAndUp(Hub):
    def test_one_down_notice_and_one_up_notice(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.plan(fail="Slack said no")
        for i in range(service_hub.DOWN_AFTER - 1):
            service_hub.run_check("sample", MON_10 + 60 * i)
        self.assertEqual(self.notices(rid), [])
        self.assertEqual(self.view()["failures"], service_hub.DOWN_AFTER - 1)
        self.assertFalse(self.view()["down"])
        for i in range(service_hub.DOWN_AFTER - 1, service_hub.DOWN_AFTER + 3):
            service_hub.run_check("sample", MON_10 + 60 * i)
        down = self.notices(rid)
        self.assertEqual(len(down), 1, "no notice repeats while it stays down")
        self.assertEqual(down[0]["slack"]["kind"], "down")
        self.assertEqual(down[0]["slack"]["label"], "Service down")
        self.assertTrue(down[0]["text"].startswith("Sample is down: its last 3 checks failed."))
        self.assertIn("Slack said no", down[0]["text"])
        self.assertTrue(self.view()["down"])
        self.plan()
        service_hub.run_check("sample", MON_10 + 600)
        service_hub.run_check("sample", MON_10 + 660)
        rows = self.notices(rid)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["slack"]["kind"], "up")
        self.assertTrue(rows[1]["text"].startswith("Sample works again: the check at"))
        self.assertFalse(self.view()["down"])
        self.assertEqual(self.typed, [], "neither notice wakes the PO")

    def test_a_check_that_raises_fails(self):
        self.switch(True)
        self.plan(**{"raise": "boom"})
        entry = service_hub.run_check("sample", MON_10)
        self.assertFalse(entry["ok"])
        self.assertIn("boom", entry["error"])
        self.assertEqual(self.view()["lastCheck"]["ok"], False)
        self.assertEqual(service_hub.today("sample", MON_10)["failed"], 1)



class PersonNotices(Hub):
    """#465 (gap 8): down 10 minutes in its hours (awake time only), the person
    gets the hub's own card in the Service's PO chat; again at most every 30
    minutes; once when it works again; nothing at night or across a sleep."""

    def cards(self, rid):
        room = chatroom.get_room(rid, public=False) or {}
        return [m for m in room.get("messages") or [] if m.get("kind") == "hubcard"]

    def fail_every_minute(self, start, minutes):
        for i in range(minutes + 1):
            service_hub.run_check("sample", start + 60 * i)

    def test_ten_awake_minutes_then_every_thirty_then_works_again_once(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.plan(fail="Slack said no")
        self.fail_every_minute(MON_10, 9)
        self.assertEqual(self.cards(rid), [], "9 minutes down: nobody told yet")
        service_hub.run_check("sample", MON_10 + 600)
        cards = self.cards(rid)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["healthCard"], {"subject": "service:sample", "kind": "down"})
        self.assertTrue(chatroom.is_hub_card(cards[0]))
        self.assertEqual(cards[0]["askAudience"], "user")
        self.assertIn("**Sample is down** since 10:00", cards[0]["text"])
        self.assertIn("Slack said no", cards[0]["text"])
        self.assertEqual([o["label"] for o in cards[0]["asks"][0]["options"]], ["Seen"])
        self.assertEqual(cards[0]["asks"][0]["options"][0]["detail"], "Nothing else happens; the hub keeps checking.")
        self.fail_every_minute(MON_10 + 660, 28)
        self.assertEqual(len(self.cards(rid)), 1, "not again before 30 more minutes")
        service_hub.run_check("sample", MON_10 + 600 + 1800)
        cards = self.cards(rid)
        self.assertEqual([c["healthCard"]["kind"] for c in cards], ["down", "again"])
        led = dashboard.points.load(rid)["asks"]
        self.assertTrue(led[cards[0]["id"]]["0"].get("closed"), "the older card is closed: one open at a time")
        self.assertEqual((led[cards[0]["id"]]["0"]["closedBy"], led[cards[0]["id"]]["0"]["closedWhy"]),
                         ("hub", "replaced"), "still down: a newer card took its place")
        self.plan()
        for i in range(10):                      # works again at 10:41; up for 9 minutes: not said yet
            service_hub.run_check("sample", MON_10 + 2460 + 60 * i)
        self.assertEqual(len(self.cards(rid)), 2, "works again is held until it has worked 10 minutes")
        service_hub.run_check("sample", MON_10 + 2460 + 600)
        service_hub.run_check("sample", MON_10 + 2460 + 660)
        cards = self.cards(rid)
        self.assertEqual([c["healthCard"]["kind"] for c in cards], ["down", "again", "up"], "works again: once")
        self.assertIn("**Sample works again** since 10:41", cards[2]["text"])
        got = dashboard.points.load(rid)["asks"][cards[1]["id"]]["0"]
        self.assertTrue(got.get("closed"))
        self.assertEqual((got["closedBy"], got["closedWhy"]), ("hub", "over"))
        self.assertEqual(self.typed, [], "no card wakes the PO")

    def test_nothing_outside_hours_and_a_sleep_counts_for_nothing(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.plan(fail="Slack said no")
        for i in range(8):                        # Friday 20:00 to 21:45, every 15 minutes (its outside interval)
            service_hub.run_check("sample", local(2026, 11, 27, 20) + 900 * i)
        self.assertEqual(self.cards(rid), [], "nothing outside the hours")
        # In hours: 5 minutes down, the machine sleeps 2 hours, 4 more minutes down.
        self.fail_every_minute(MON_10, 5)
        self.fail_every_minute(MON_10 + 300 + 7200, 4)
        self.assertEqual(self.cards(rid), [], "9 awake minutes: the sleep did not count")
        service_hub.run_check("sample", MON_10 + 7500 + 300)
        self.assertEqual(len(self.cards(rid)), 1, "10 awake minutes")

    def test_works_again_at_night_is_said_the_next_morning(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.plan(fail="Slack said no")
        evening = local(2026, 11, 30, 17, 40)
        self.fail_every_minute(evening, 12)
        self.assertEqual(len(self.cards(rid)), 1)
        self.plan()
        service_hub.run_check("sample", MON_20)
        self.assertEqual(len(self.cards(rid)), 1, "not at night")
        morning = local(2026, 12, 1, 9, 5)
        self.fail_every_minute(morning, 9)           # (the plan is ok: these checks pass)
        self.assertEqual(len(self.cards(rid)), 1, "9 awake minutes up in its hours: not yet")
        service_hub.run_check("sample", morning + 600)
        self.assertEqual([c["healthCard"]["kind"] for c in self.cards(rid)], ["down", "up"])

    def test_a_flapping_service_gets_a_card_at_most_every_thirty_minutes(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        t = MON_10
        for _ in range(4):                           # 12 minutes down, 11 up, again and again
            self.plan(fail="Slack said no")
            self.fail_every_minute(t, 12)
            self.plan()
            self.fail_every_minute(t + 780, 10)      # (the plan is ok: these checks pass)
            t += 1440
        cards = self.cards(rid)
        # Down at 10:10, up at 10:23 (10 minutes after it worked again). The second outage
        # (10:24) would be told at 10:34, 11 minutes after the last card: not then. The third
        # (10:48) is told at 10:58, 35 minutes after the last card; the fourth is not.
        self.assertEqual([c["healthCard"]["kind"] for c in cards], ["down", "up", "down", "up"])
        self.assertIn("since 10:00", cards[0]["text"])
        self.assertIn("since 10:48", cards[2]["text"])

    def test_no_works_again_when_the_down_card_could_not_be_posted(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.plan(fail="Slack said no")
        with mock.patch.object(service_hub, "_room_ok", return_value=False):
            self.fail_every_minute(MON_10, 12)
        self.assertEqual(self.cards(rid), [])
        self.plan()
        self.fail_every_minute(MON_10 + 780, 12)
        self.assertEqual(self.cards(rid), [], "never told it was down: no lone works-again card")

    def test_the_option_can_be_switched_off(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.setup.mkdir(parents=True, exist_ok=True)
        (self.setup / "notify.json").write_text('{"person": false}')
        self.plan(fail="Slack said no")
        self.fail_every_minute(MON_10, 15)
        self.assertEqual(self.cards(rid), [])
        self.assertEqual(len(self.notices(rid)), 1, "the PO's own down notice stays")

    def test_seen_is_the_only_answer_and_goes_to_nobody(self):
        self.switch(True)
        rid = self.service_project()["poRoomId"]
        self.plan(fail="Slack said no")
        self.fail_every_minute(MON_10, 10)
        mid = self.cards(rid)[0]["id"]
        started = list(self.started)
        code, _ = self.call("POST", "/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "option": "Plan it"})
        self.assertEqual(code, 400)
        code, body = self.call("POST", "/api/room/ask", {"roomId": rid, "mid": mid, "n": 0, "option": "Seen"})
        self.assertEqual(code, 200, body)
        self.assertEqual(self.started, started, "nobody is started or typed to")
        self.assertEqual(self.typed, [])
        code, body = self.call("POST", "/api/room/ask/undo", {"roomId": rid, "mid": mid, "n": 0})
        self.assertEqual((code, body.get("withdrawn")), (200, True))

NODE = shutil.which("node")
SESSION = (ROOT / "session.html").read_text(encoding="utf-8").replace("\r\n", "\n")


@unittest.skipUnless(NODE, "node is needed")
class Row(unittest.TestCase):
    """The chat page draws a Service's rows with #431's slackRowHtml."""

    def draw(self, m):
        a = SESSION.index("const SLACK_LINK_RE")
        b = SESSION.index("\n}\n", SESSION.index("function slParts", a)) + 3
        js = ("const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')"
              ".replace(/\"/g,'&quot;');\nconst stampHtml = () => '';\nconst THREAD_MODE = false;\n"
              "const ROOM_OBJ = null, THR_META = {}, A_NEW = '';\nconst fileHref = p => '/fileview?path=' + p;\n"
              "const isSlackRow = m => !!m && m.noticeKind === 'slack';\n"
              "const location = { origin: 'http://127.0.0.1:8797' };\n"
              "const mdToHtml = s => esc(s);\n"
              + SESSION[SESSION.index("const refHref"):SESSION.index("\n", SESSION.index("const refHref") + 120) + 1]
              + SESSION[a:b] + f"\nprocess.stdout.write(slackRowHtml({json.dumps(m)}));")
        return subprocess.run([NODE, "-e", js], capture_output=True, text=True, check=True).stdout

    def test_a_hand_off_row(self):
        html = self.draw({"id": "m1", "kind": "notice", "noticeKind": "slack",
                          "slack": {"kind": "message", "author": "Ana", "text": "Move the launch?",
                                    "service": "Slack Router", "where": "#launch-team",
                                    "permalink": "https://example.slack.com/archives/C0123456789/p1"}})
        self.assertIn('<span class="rl outside">Ana</span>', html)
        self.assertIn('<span class="rl-note">Slack Router · #launch-team</span>', html)
        self.assertIn("Open in Slack ↗", html)
        other = self.draw({"id": "m2", "kind": "notice", "noticeKind": "slack",
                           "slack": {"kind": "message", "author": "Build bot", "text": "Red",
                                     "service": "CI watch", "permalink": "https://ci.example.com/run/7"}})
        self.assertIn('<span class="rl-note">CI watch</span>', other)
        self.assertIn(">Open ↗</a>", other)
        bad = self.draw({"id": "m3", "kind": "notice", "noticeKind": "slack",
                         "slack": {"kind": "message", "author": "X", "text": "t", "service": "S",
                                   "permalink": "javascript:alert(1)"}})
        self.assertNotIn("sl-open", bad)

    def test_a_routed_line_carries_each_link(self):
        """P523a: drawn as the Hub line, its words through the chat's markdown (where a
        link to a balloon is its chip), each route linked at this page's address."""
        html = self.draw({"id": "r", "kind": "notice", "noticeKind": "slack", "text": "stale",
                          "slack": {"kind": "routed", "service": "Sample", "routes": [
                              {"room": "room-aaaa1111", "mid": "abc123def456", "to": "Dock", "who": "Bob*",
                               "where": "DM", "messageKind": "question"},
                              {"room": "room-bbbb2222", "mid": "fff000eee111", "to": "Yard", "who": "Cy",
                               "again": True}]}})
        self.assertIn('<span class="rl hub">Hub</span>', html)
        self.assertIn("Routed 2 Slack messages:- to Dock: **Bob** (DM · question) "
                      "http://127.0.0.1:8797/session?room=room-aaaa1111&amp;msg=abc123def456", html)
        self.assertIn("- to Yard: **Cy** (already in its chat) "
                      "http://127.0.0.1:8797/session?room=room-bbbb2222&amp;msg=fff000eee111", html)
        self.assertNotIn("stale", html)

    def test_down_and_up_rows(self):
        down = self.draw({"id": "d", "kind": "notice", "noticeKind": "slack",
                          "text": "Sample is down: its last 3 checks failed.",
                          "slack": {"kind": "down", "label": "Service down", "service": "Sample"}})
        self.assertIn('<span class="sl-loz">Service down</span>', down)
        self.assertIn("<b>Sample is down:</b>", down)
        up = self.draw({"id": "u", "kind": "notice", "noticeKind": "slack",
                        "text": "Sample works again: the check at 10:00 was ok, after 3 minutes down.",
                        "slack": {"kind": "up", "service": "Sample"}})
        self.assertIn("<b>Sample works again:</b>", up)
        self.assertNotIn("sl-loz", up)


INDEX = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")


@unittest.skipUnless(NODE, "node is needed")
class Page(unittest.TestCase):
    """The dashboard's look (the drawing #437 Services): SERVICES in the left
    panel, a Service row's menu, and Settings › Experimental › Services."""

    NOW = 1_800_000_000

    def run_js(self, setup, expr):
        a = INDEX.index("// ---- #437 (P482 step 2")
        b = INDEX.index("function ldpPaint() {", a)
        js = ("const esc = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')"
              ".replace(/\"/g,'&quot;');\n"
              "function fmtTokens(n) { return n < 1000 ? String(n) : (n / 1000).toFixed(1).replace(/\\.0$/, '') + 'k'; }\n"
              "function clockOf(ts) { const d = new Date(ts * 1000); return String(d.getUTCHours()).padStart(2,'0') + ':' + String(d.getUTCMinutes()).padStart(2,'0'); }\n"
              "const document = { hidden: true, getElementById: () => null };\n"
              "let PREFS = { experimentalOn: true }, PROJECTS = { projects: [] };\n"
              "const COUNTS = {}; const ldpCount = pid => COUNTS[pid] || 0;\n"
              "let MENU = null; const ldpMenuOpen = (b, rect, label, html) => { MENU = html; };\n"
              "const projectById = id => PROJECTS.projects.find(p => p.id === id) || null;\n"
              "const registeredProjects = () => PROJECTS.projects.filter(p => p.registered);\n"
              f"Date.now = () => {self.NOW * 1000};\n"
              "const setInterval = () => 0;\n"
              + INDEX[a:b] + "\n" + setup + f"\nprocess.stdout.write(JSON.stringify({expr}));")
        out = subprocess.run([NODE, "-e", js], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def svc(self, **kw):
        s = {"name": "slack-router", "title": "Slack Router", "description": "Reads Slack.", "icon": "",
             "scheduleWords": "Every minute.", "on": True, "projectId": "p-sr", "poRoomId": "room-sr",
             "lastCheck": {"at": self.NOW - 60, "ok": True}, "failures": 0, "down": False,
             "downSince": None, "lastOkAt": self.NOW - 60, "running": False,
             "tokensToday": 4200, "costToday": 0, "checksToday": 3, "how": "It **reads** Slack."}
        s.update(kw)
        return s

    def section(self, *svcs, on=True, counts=None):
        setup = (f"SVC.list = {json.dumps(list(svcs))}; PREFS.experimentalOn = {json.dumps(on)};"
                 f" Object.assign(COUNTS, {json.dumps(counts or {})});")
        return self.run_js(setup, "svcSectionHtml(true, '')")

    def test_the_section_shows_only_while_experimental_is_on(self):
        self.assertEqual(self.section(self.svc(), on=False), "")
        self.assertEqual(self.section(on=True), "", "no section when the hub ships no Service")
        h = self.section(self.svc())
        self.assertIn('role="heading" aria-level="3">Services</div>', h)
        self.assertIn('data-ldp-proj="p-sr" data-ldp-svc="slack-router"', h)
        self.assertIn('data-ldp-smenu="slack-router"', h)

    def test_none_is_on(self):
        h = self.section(self.svc(projectId="", on=False))
        self.assertIn("None is on. Switch one on in Settings › Experimental.", h)
        self.assertNotIn("data-ldp-svc", h)

    def test_the_second_line_says_what_is_true_now(self):
        ok = self.section(self.svc(), counts={"p-sr": 1})
        self.assertIn('Checked <span data-svc-at="%d"></span> · 4.2k tokens today' % (self.NOW - 60), ok)
        self.assertIn('<span class="ldp-n" title="1 waiting on you">1</span>', ok)
        self.assertNotIn("loz", ok)
        self.assertNotIn("svc-warn", ok)
        failed = self.section(self.svc(lastCheck={"at": self.NOW - 60, "ok": False}, failures=1))
        self.assertIn('ldp-svc-sub svc-warn">Last check failed', failed)
        down = self.section(self.svc(lastCheck={"at": self.NOW, "ok": False}, failures=3, down=True,
                                     lastOkAt=self.NOW - 3600))
        self.assertIn('ldp-svc-sub svc-down">3 checks failed · last ok', down)
        self.assertIn('class="loz danger"', down)
        off = self.section(self.svc(on=False))
        self.assertIn("No checks · its setup and chat are kept", off)
        self.assertIn('class="loz neutral"', off)
        fresh = self.section(self.svc(lastCheck=None, lastOkAt=None))
        self.assertIn("Not checked yet", fresh)
        self.assertEqual(self.run_js("", f"svcAgo({self.NOW - 60 * 5})"), "5 min ago")

    def test_the_menu_has_no_rename_move_close_or_delete(self):
        m = self.run_js(f"SVC.list = [{json.dumps(self.svc())}]; svcMenu({{}}, 'slack-router', {{}});", "MENU")
        for label in ("Open", "How it works", "Check now", "Switch on or off in Settings…"):
            self.assertIn(f">{label}</button>", m)
        self.assertIn("A Service has no Rename, Move, Close or Delete: it ships with the hub.", m)
        for gone in ("rename", "delete", "move"):
            self.assertNotIn(f'data-act="{gone}"', m)
        off = self.run_js(f"SVC.list = [{json.dumps(self.svc(on=False))}]; svcMenu({{}}, 'slack-router', {{}});", "MENU")
        self.assertRegex(off, r'data-act="check"[^>]*disabled')

    def test_an_icon_carries_no_script(self):
        icon = '<svg viewBox="0 0 1 1" onload="x()"><script>bad()</script><path d="M0 0"/></svg>'
        out = self.run_js("", f"svcIcon({{icon: {json.dumps(icon)}}})")
        self.assertNotIn("onload", out)
        self.assertNotIn("script", out)
        self.assertIn('<path d="M0 0"/>', out)
        self.assertIn("<svg", self.run_js("", "svcIcon({icon: 'not svg'})"))

    def test_a_service_is_not_among_the_projects(self):
        setup = ("PROJECTS.projects = [{id: 'a', name: 'A', registered: true},"
                 " {id: 'p-sr', name: 'Slack Router', registered: true, service: 'slack-router'}];")
        self.assertEqual(self.run_js(setup, "pickableProjects().map(p => p.id)"), ["a"])
        self.assertEqual(self.run_js(setup, "[svcOfProject('p-sr'), svcOfProject('a')]"), ["slack-router", None])
        # Where the page lists projects to pick from, a Service is left out.
        self.assertIn("if (!e.pid || e.pid === UNASSIGNED_ID || seenP.has(e.pid) || svcOfProject(e.pid)) continue;", INDEX)
        self.assertIn("pid !== UNASSIGNED_ID && !r.service);", INDEX)
        self.assertIn("swFilterHtml(projects.filter(p => !p.service), chosen)", INDEX)
        self.assertIn("const list = ((PROJECTS && PROJECTS.projects) || []).filter(p => !p.service);", INDEX)
        self.assertEqual(INDEX.count("+ pickableProjects().map(p =>"), 2)

    def test_settings_lists_the_services(self):
        self.assertIn('<h5 class="sp-sub">Services</h5>', INDEX)
        self.assertIn('<div id="pref-services" class="svc-prefs"></div>', INDEX)
        self.assertIn("No Services ship with this hub yet.", INDEX)
        self.assertIn("'/api/services/switch', { name, on }", INDEX)
        self.assertNotIn("Services later", INDEX)


class HubUpdate(Hub):
    def test_a_hub_update_leaves_the_setup_alone(self):
        self.switch(True)
        self.plan(note="the person's own")
        (self.setup / "lists").mkdir()
        (self.setup / "lists" / "people.json").write_text('{"ana": "teammate"}')
        service_hub.run_check("sample", MON_10)
        before = {p: p.read_bytes() for p in self.setup.rglob("*") if p.is_file()}
        # The update: new Service code, from another folder.
        new = self.base / "new-code"
        shutil.copytree(SAMPLES, new)
        m = json.loads((new / "sample" / "service.json").read_text())
        m["description"] = "A newer description."
        (new / "sample" / "service.json").write_text(json.dumps(m))
        with mock.patch.object(service_hub, "SERVICE_DIRS", [new]):
            v = self.view()
            self.assertEqual(v["description"], "A newer description.")
            self.assertTrue(v["on"], "still on after the update")
            after = {p: p.read_bytes() for p in self.setup.rglob("*") if p.is_file()}
        self.assertEqual(after, before, "nothing in the setup changed")


if __name__ == "__main__":
    unittest.main()

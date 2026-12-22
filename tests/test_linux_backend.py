"""The Linux hub's plain restart and Update now (ED-336), subprocess stubbed.

* the backend finds, once, whether a systemd user unit runs the hub as its
  main process (cgroup leaf + MainPID), and puts what must outlive the hub
  (the restart helper, the PTY host, `ensemble update`) in a scope of its own
  only then;
* self_restart writes the plan (this user only) and starts restart_helper.py;
* the helper stops and starts the hub through the unit, makes a transient
  unit again under its name, and starts the hub itself when systemd fails;
* the plan names the unit; install-systemd.sh runs the hub from its clone.

The live proof (port 8798 under a transient unit) is in the task's report.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backends import linux  # noqa: E402
import restart_helper  # noqa: E402

V2 = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/ensemble.service\n"


def done(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class CgroupUnit(TestCase):
    def test_the_leaf_service_is_the_unit(self):
        self.assertEqual(linux._cgroup_unit(V2), "ensemble.service")

    def test_a_terminal_scope_is_no_unit(self):
        # The user manager (user@1000.service) further up is not the hub's.
        self.assertEqual(linux._cgroup_unit(
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
            "app-org.gnome.Terminal.slice/vte-spawn-1.scope\n"), "")
        self.assertEqual(linux._cgroup_unit(""), "")


class SystemdService(TestCase):
    def backend(self, cgroup=V2, show=None, which="/usr/bin/systemctl"):
        be = linux.LinuxBackend()
        show = show if show is not None else done(0, f"MainPID={os.getpid()}\nTransient=no\n")
        patches = [mock.patch.object(linux.Path, "read_text", return_value=cgroup),
                   mock.patch.object(linux.shutil, "which", return_value=which),
                   mock.patch.object(linux.subprocess, "run", return_value=show)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return be

    def test_the_unit_whose_main_process_is_this_hub(self):
        be = self.backend()
        self.assertEqual(be.systemd_service(), {"unit": "ensemble.service", "transient": False})
        args = linux.subprocess.run.call_args[0][0]
        self.assertEqual(args[:4], ["systemctl", "--user", "show", "ensemble.service"])

    def test_read_once(self):
        be = self.backend()
        be.systemd_service()
        be.systemd_service()
        self.assertEqual(linux.subprocess.run.call_count, 1)

    def test_transient(self):
        be = self.backend(show=done(0, f"MainPID={os.getpid()}\nTransient=yes\n"))
        self.assertTrue(be.systemd_service()["transient"])

    def test_a_process_inside_the_unit_that_is_not_its_main_one(self):
        # A hub an agent started inside the live unit's cgroup.
        be = self.backend(show=done(0, "MainPID=1\nTransient=no\n"))
        self.assertIsNone(be.systemd_service())

    def test_started_by_hand_or_without_systemd(self):
        self.assertIsNone(self.backend(cgroup="0::/user.slice/x.scope\n").systemd_service())
        self.assertIsNone(self.backend(which=None).systemd_service())
        self.assertIsNone(self.backend(show=done(1)).systemd_service())


class Detached(TestCase):
    def test_under_a_unit_in_a_scope_of_its_own(self):
        be = linux.LinuxBackend()
        with mock.patch.object(be, "systemd_service", return_value={"unit": "u.service"}), \
             mock.patch.object(linux.shutil, "which", return_value="/usr/bin/systemd-run"):
            argv = be._outside_unit(["python3", "x.py"])
        self.assertEqual(argv[:5], ["/usr/bin/systemd-run", "--user", "--scope", "--quiet",
                                    "--collect"])
        self.assertTrue(argv[5].startswith("--unit=ensemble-detached-"))
        self.assertEqual(argv[6:], ["--", "python3", "x.py"])

    def test_under_a_unit_without_systemd_run_nothing_starts(self):
        be = linux.LinuxBackend()
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(be, "systemd_service", return_value={"unit": "u.service"}), \
             mock.patch.object(linux.shutil, "which", return_value=None), \
             mock.patch("subprocess.Popen") as popen:
            self.assertIsNone(be._outside_unit(["a"]))
            res = be.start_detached(["a"], Path(td) / "x.log")
            (Path(td) / "ensemble").write_text("", encoding="utf-8")
            upd = be.self_update(Path(td), log_file=Path(td) / "x.log")
        popen.assert_not_called()
        for r in (res, upd):
            self.assertFalse(r["started"])
            self.assertIn("systemd-run is not on PATH", r["error"])
            self.assertIn("u.service", r["error"])

    def test_by_hand_as_it_is(self):
        be = linux.LinuxBackend()
        with mock.patch.object(be, "systemd_service", return_value=None):
            self.assertEqual(be._outside_unit(["a"]), ["a"])

    def test_start_detached_uses_its_own_session(self):
        be = linux.LinuxBackend()
        with tempfile.TemporaryDirectory() as td, \
             mock.patch.object(be, "systemd_service", return_value=None), \
             mock.patch("subprocess.Popen") as popen:
            popen.return_value.pid = 42
            res = be.start_detached(["a"], Path(td) / "logs" / "x.log")
        self.assertEqual(res, {"started": True, "helperPid": 42})
        self.assertTrue(popen.call_args.kwargs["start_new_session"])


class SelfRestart(TestCase):
    def test_writes_the_plan_and_starts_the_helper(self):
        be = linux.LinuxBackend()
        with tempfile.TemporaryDirectory() as td:
            plan = {"repo": str(ROOT), "log": str(Path(td) / "logs" / "restart.log"),
                    "env": {"SECRET": "x"}}
            with mock.patch.object(be, "start_detached",
                                   return_value={"started": True, "helperPid": 7}) as start:
                self.assertEqual(be.self_restart(plan), {"started": True, "helperPid": 7})
            argv, log = start.call_args[0]
            self.assertEqual(argv[:2], [sys.executable, str(ROOT / "restart_helper.py")])
            path = Path(argv[2])
            self.assertEqual(path.parent, Path(td) / "_launch")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), plan)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(log, Path(plan["log"]))

    def test_the_built_app_runs_the_helper_from_itself(self):
        # ED-479: a Linux build has no restart_helper.py next to it.
        import app_version
        be = linux.LinuxBackend()
        with tempfile.TemporaryDirectory() as td:
            plan = {"repo": str(ROOT), "log": str(Path(td) / "logs" / "restart.log"), "env": {}}
            with mock.patch.object(app_version, "packaged", return_value=True), \
                    mock.patch.object(be, "start_detached",
                                      return_value={"started": True, "helperPid": 7}) as start:
                be.self_restart(plan)
            argv = start.call_args[0][0]
            self.assertEqual(argv[:3], [sys.executable, "--run", "restart_helper"])
            self.assertEqual(Path(argv[3]).parent, Path(td) / "_launch")

    def test_a_helper_that_did_not_start_leaves_no_plan(self):
        be = linux.LinuxBackend()
        with tempfile.TemporaryDirectory() as td:
            plan = {"repo": str(ROOT), "log": str(Path(td) / "logs" / "restart.log"), "env": {}}
            with mock.patch.object(be, "start_detached",
                                   return_value={"started": False, "error": "no"}):
                self.assertFalse(be.self_restart(plan)["started"])
            self.assertEqual(list((Path(td) / "_launch").iterdir()), [])


class SelfUpdate(TestCase):
    def run_update(self, unit):
        be = linux.LinuxBackend()
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "ensemble").write_text("#!/bin/bash\n", encoding="utf-8")
            with mock.patch.object(be, "systemd_service", return_value=unit), \
                 mock.patch.object(linux.shutil, "which",
                                   side_effect=lambda n: f"/usr/bin/{n}"), \
                 mock.patch.object(linux.subprocess, "Popen") as popen:
                res = be.self_update(d, port=8798, log_file=d / "hub.log")
            return res, popen.call_args, d

    def test_under_a_unit_it_names_the_unit_and_leaves_its_cgroup(self):
        res, call, d = self.run_update({"unit": "ensemble.service", "transient": False})
        self.assertTrue(res["started"])
        argv = call[0][0]
        self.assertEqual(argv[:3], ["/usr/bin/systemd-run", "--user", "--scope"])
        self.assertEqual(argv[-6:], ["--", "/usr/bin/bash", str(d / "ensemble"), "update",
                                     "--port", "8798"])
        self.assertEqual(call.kwargs["env"]["ENSEMBLE_SYSTEMD_UNIT"], "ensemble.service")
        self.assertTrue(call.kwargs["start_new_session"])

    def test_by_hand_the_script_stops_and_starts(self):
        with mock.patch.dict(os.environ, {"ENSEMBLE_SYSTEMD_UNIT": "stale.service"}):
            res, call, d = self.run_update(None)
        self.assertEqual(call[0][0], ["/usr/bin/bash", str(d / "ensemble"), "update",
                                      "--port", "8798"])
        self.assertNotIn("ENSEMBLE_SYSTEMD_UNIT", call.kwargs["env"])

    def test_no_script(self):
        with tempfile.TemporaryDirectory() as td:
            res = linux.LinuxBackend().self_update(Path(td))
        self.assertFalse(res["started"])


class HelperUnderSystemd(TestCase):
    """restart_helper._run with the preflight stubbed to pass."""

    def run_helper(self, unit, results, guard=None, extra=None):
        calls = []
        guard = guard or {"ok": True, "message": ""}
        timeouts = self.timeouts = []

        def run(argv, **kw):
            calls.append(argv)
            timeouts.append(kw.get("timeout"))
            for prefix, res in results:
                if argv[:len(prefix)] == prefix:
                    if isinstance(res, BaseException):
                        raise res
                    return res
            return done(0)

        with tempfile.TemporaryDirectory(prefix="ensemble-linux-stop-") as td:
            root = Path(td)
            plan = {"python": "python3", "script": "dashboard.py", "repo": td,
                    "port": 8798, "preflightPort": 8799, "hubPid": 123,
                    "log": str(root / "restart.log"), "preflightLog": str(root / "pf.log"),
                    "args": ["--port", "8798"], "env": {"HOME": td, "INVOCATION_ID": "old"},
                    "keepAgents": True, "graceSeconds": 0, "systemd": unit,
                    "leaseId": "ours", "leasePath": str(root / "lease.json"), **(extra or {})}
            pf = mock.Mock()
            pf.poll.return_value = None
            port = mock.MagicMock()
            port.__enter__.return_value.connect_ex.return_value = 1

            def kill(pid, sig):
                if sig == 0:
                    raise ProcessLookupError()

            # The helper takes the plan's env (HOME) into its own: never the run's (P531).
            with mock.patch.dict(os.environ), \
                 mock.patch.object(restart_helper.subprocess, "Popen", return_value=pf) as spawn, \
                 mock.patch.object(restart_helper.subprocess, "run", side_effect=run), \
                 mock.patch.object(restart_helper.urllib.request, "urlopen",
                                   side_effect=lambda *a, **kw: io.BytesIO(b'{"ok":true}')), \
                 mock.patch.object(restart_helper.os, "kill", side_effect=kill) as killed, \
                 mock.patch.object(restart_helper.socket, "socket", return_value=port), \
                 mock.patch.object(restart_helper.restart_guard, "protect",
                                   return_value=guard) as self.protect, \
                 mock.patch.object(restart_helper.time, "sleep"):
                rc = restart_helper._run(plan)
            log = (root / "restart.log").read_text(encoding="utf-8")
        return rc, calls, spawn, killed, log

    def test_stop_and_start_through_the_unit(self):
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False}, [])
        self.assertEqual(rc, 0, log)
        self.assertIn(["systemctl", "--user", "stop", "ensemble.service"], calls)
        self.assertIn(["systemctl", "--user", "start", "ensemble.service"], calls)
        self.assertLess(calls.index(["systemctl", "--user", "stop", "ensemble.service"]),
                        calls.index(["systemctl", "--user", "start", "ensemble.service"]))
        self.assertEqual(spawn.call_count, 1)     # the preflight only
        self.assertNotIn(mock.call(123, restart_helper.signal.SIGTERM), killed.call_args_list)
        self.assertIn("systemctl --user stop ensemble.service: 0", log)
        self.assertIn("restart complete", log)

    def test_the_guard_runs_on_the_unit_before_the_stop(self):
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False}, [])
        self.assertEqual(rc, 0, log)
        kw = self.protect.call_args.kwargs
        self.assertEqual(kw["units"], ["ensemble.service"])
        self.assertEqual(kw["hub_pids"], [123])
        self.assertFalse(kw["force"])

    def test_a_refused_guard_leaves_the_hub_running(self):
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False}, [],
            guard={"ok": False, "message": "Refused: …"})
        self.assertEqual(rc, 1, log)
        self.assertFalse(any(c[:3] == ["systemctl", "--user", "stop"] for c in calls))
        self.assertNotIn(mock.call(123, restart_helper.signal.SIGTERM), killed.call_args_list)
        self.assertIn("guard: refused; hub left running", log)

    def test_stop_foreign_forces_the_guard(self):
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False}, [], extra={"stopForeign": True})
        self.assertEqual(rc, 0, log)
        self.assertTrue(self.protect.call_args.kwargs["force"])

    def test_a_stop_that_times_out_still_reaches_the_start(self):
        import subprocess
        stop = ["systemctl", "--user", "stop", "ensemble.service"]
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False},
            [(stop, subprocess.TimeoutExpired(stop, 150))])
        self.assertEqual(rc, 0, log)
        self.assertEqual(self.timeouts[calls.index(stop)], 150)   # past systemd's 90s
        self.assertIn("systemctl --user stop ensemble.service: timed out after 150s; "
                      "carrying on", log)
        killed.assert_any_call(123, restart_helper.signal.SIGTERM)  # the fallback stop
        self.assertIn(["systemctl", "--user", "start", "ensemble.service"], calls)
        self.assertLess(calls.index(stop),
                        calls.index(["systemctl", "--user", "start", "ensemble.service"]))
        self.assertIn("restart complete", log)

    def test_a_start_that_times_out_is_no_completed_restart(self):
        import subprocess
        start = ["systemctl", "--user", "start", "ensemble.service"]
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False},
            [(start, subprocess.TimeoutExpired(start, 60))])
        self.assertEqual(rc, 1, log)
        self.assertIn("systemctl --user start ensemble.service: timed out after 60s", log)
        self.assertIn("restart incomplete", log)

    def test_a_transient_unit_is_made_again_under_its_name(self):
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ens-test-8798.service", "transient": True},
            [(["systemctl", "--user", "start"], done(5, err="not found"))])
        self.assertEqual(rc, 0, log)
        made = next(c for c in calls if c[0] == "systemd-run")
        self.assertIn("--unit=ens-test-8798.service", made)
        self.assertTrue(any(a.startswith("--setenv=HOME=") for a in made))
        self.assertFalse(any(a.startswith("--setenv=INVOCATION_ID=") for a in made))
        hub = made[made.index("--") + 1:]
        self.assertEqual(hub[:2], ["python3", "dashboard.py"])
        self.assertIn("--port", hub)
        self.assertEqual(spawn.call_count, 1)
        self.assertIn("systemd-run --user --unit=ens-test-8798.service: 0", log)

    def test_a_failed_persistent_unit_is_cleared_and_started_again(self):
        starts = iter([done(1), done(0)])     # failed once, then cleared
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return next(starts) if argv[:3] == ["systemctl", "--user", "start"] else done(0)

        with mock.patch.object(restart_helper, "systemctl",
                               side_effect=lambda *a, **kw: run(["systemctl", "--user", *a])):
            lines = []
            ok = restart_helper.systemd_start({}, {"unit": "ensemble.service",
                                                   "transient": False}, lines.append)
        self.assertTrue(ok, lines)
        self.assertEqual(calls, [["systemctl", "--user", "start", "ensemble.service"],
                                 ["systemctl", "--user", "reset-failed", "ensemble.service"],
                                 ["systemctl", "--user", "start", "ensemble.service"]])
        self.assertFalse(any(c[0] == "systemd-run" for c in calls))

    def test_a_persistent_unit_that_does_not_start_is_no_completed_restart(self):
        rc, calls, spawn, killed, log = self.run_helper(
            {"unit": "ensemble.service", "transient": False},
            [(["systemctl", "--user", "stop"], done(1)),
             (["systemctl", "--user", "start"], done(1))])
        self.assertEqual(rc, 1, log)
        killed.assert_any_call(123, restart_helper.signal.SIGTERM)
        self.assertEqual(spawn.call_count, 2)     # preflight, then the hub itself
        self.assertIn(["systemctl", "--user", "reset-failed", "ensemble.service"], calls)
        self.assertFalse(any(c[0] == "systemd-run" for c in calls))   # never made transient
        self.assertIn("systemd start failed; starting hub directly", log)
        self.assertIn("restart incomplete: ensemble.service did not start", log)
        self.assertIn("systemctl --user restart ensemble.service", log)
        self.assertNotIn("restart complete", log)

    def test_without_a_unit_no_systemctl(self):
        rc, calls, spawn, killed, log = self.run_helper(None, [])
        self.assertEqual(rc, 0, log)
        self.protect.assert_not_called()      # its stop ends the hub's process only
        self.assertFalse(any(c[0] in ("systemctl", "systemd-run") for c in calls))
        self.assertEqual(spawn.call_count, 2)


class PlanAndInstall(TestCase):
    def test_the_plan_names_the_unit(self):
        import dashboard
        with mock.patch.object(dashboard.BACKEND, "systemd_service",
                               return_value={"unit": "ensemble.service", "transient": False}):
            plan = dashboard.restart_plan()
        self.assertEqual(plan["systemd"], {"unit": "ensemble.service", "transient": False})

    def test_other_platforms_name_none(self):
        from backends.base import Backend
        self.assertIsNone(Backend().systemd_service())

    def test_install_runs_the_hub_from_the_clone(self):
        text = (ROOT / "install-systemd.sh").read_text(encoding="utf-8")
        self.assertIn('DIR="$(cd "$(dirname "$0")" && pwd)"', text)
        self.assertIn('ExecStart="$PYTHON" "$SCRIPT" --port $PORT', text)
        self.assertIn("WorkingDirectory=$DIR", text)
        self.assertIn('UNIT="ensemble.service"', text)
        self.assertIn("Restart=on-failure", text)

    def test_install_needs_systemd_run(self):
        text = (ROOT / "install-systemd.sh").read_text(encoding="utf-8")
        self.assertIn("command -v systemd-run", text)

    def test_ensemble_open_keeps_open_on_macos(self):
        text = (ROOT / "ensemble").read_text(encoding="utf-8")
        line = next(ln for ln in text.splitlines() if ln.startswith("cmd_open()"))
        self.assertIn('[[ "$(uname -s)" == "Darwin" ]]; then open', line)
        self.assertIn("else xdg-open", line)

    def test_ensemble_update_restarts_through_the_named_unit(self):
        text = (ROOT / "ensemble").read_text(encoding="utf-8")
        body = text[text.index("cmd_update() {"):]
        self.assertIn('systemctl --user restart "$ENSEMBLE_SYSTEMD_UNIT"', body)
        self.assertLess(body.index("ENSEMBLE_SYSTEMD_UNIT"), body.index("launchctl print"))


class InstallScript(TestCase):
    """install-systemd.sh run for real, with systemctl, systemd-run, loginctl
    and python3 stubbed (the stub has ptyprocess, so no pip runs), in a
    throwaway home."""

    def install(self, env, args=(), guard_rc=0, state="", no_guard=False):
        """``state``: what ``systemctl --user is-active`` prints ("" as when
        the user manager does not answer). ``no_guard``: the script runs from
        a copy of its own with no restart_guard.py beside it."""
        import shutil
        import subprocess
        with tempfile.TemporaryDirectory(prefix="ens install ") as td:
            d = Path(td)
            stubs = d / "bin"
            stubs.mkdir()
            script = ROOT / "install-systemd.sh"
            if no_guard:
                (d / "code").mkdir()
                script = Path(shutil.copy(script, d / "code" / "install-systemd.sh"))
                (d / "code" / "dashboard.py").write_text("", encoding="utf-8")
            for name in ("systemctl", "systemd-run", "loginctl", "python3"):
                body = f'#!/bin/sh\necho "{name} $*" >> "{d}/calls"\n'
                if name == "python3":       # the restart guard answers guard_rc
                    body += f'case "$1" in *restart_guard.py) exit {guard_rc};; esac\n'
                if name == "systemctl" and state:
                    body += f'case "$*" in *is-active*) echo {state};; esac\n'
                (stubs / name).write_text(body, encoding="utf-8")
                (stubs / name).chmod(0o755)
            conf = d / "config"
            dropin = conf / "systemd" / "user" / "ensemble.service.d" / "tailnet.conf"
            dropin.parent.mkdir(parents=True)
            dropin.write_text("[Service]\nEnvironment=ENSEMBLE_BIND=tailscale\n", encoding="utf-8")
            res = subprocess.run(["bash", str(script), *args],
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 env={"HOME": str(d), "XDG_CONFIG_HOME": str(conf),
                                      "PATH": f"{stubs}:{os.environ['PATH']}", **env},
                                 timeout=60)
            unit = conf / "systemd" / "user" / "ensemble.service"
            return (res, unit.read_text(encoding="utf-8") if unit.exists() else None,
                    dropin.exists(), (d / "calls").read_text(encoding="utf-8"))

    def test_bind_and_port_reach_the_unit_and_drop_ins_stay(self):
        res, unit, kept, calls = self.install({"ENSEMBLE_BIND": "tailscale",
                                               "ENSEMBLE_PORT": "8799"})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("python3 -c import ptyprocess", calls)
        self.assertNotIn("pip", calls)          # nothing installed, no network
        self.assertIn('Environment="ENSEMBLE_BIND=tailscale"', unit)
        self.assertIn("--port 8799", unit)
        self.assertTrue(kept)
        self.assertIn("Drop-ins kept: tailnet.conf", res.stdout)
        self.assertIn("systemctl --user restart ensemble.service", calls)

    def test_the_guard_runs_before_the_restart(self):
        res, unit, kept, calls = self.install({})
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = calls.splitlines()
        guard = next(i for i, ln in enumerate(lines) if "restart_guard.py" in ln)
        self.assertIn("--unit ensemble.service", lines[guard])
        self.assertNotIn("--force", lines[guard])
        self.assertLess(guard, lines.index("systemctl --user restart ensemble.service"))

    def test_force_in_any_position_reaches_the_guard(self):
        for args in (["--force"], ["install", "--force"], ["--force", "install"]):
            res, unit, kept, calls = self.install({}, args)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("--force", next(ln for ln in calls.splitlines()
                                          if "restart_guard.py" in ln))
            self.assertIn("systemctl --user restart ensemble.service", calls)

    def test_a_refused_guard_changes_nothing(self):
        res, unit, kept, calls = self.install({}, guard_rc=3)
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertIn("--force", res.stderr)
        self.assertIsNone(unit)                 # not written
        self.assertNotIn("systemctl --user restart", calls)
        res, unit, kept, calls = self.install({}, ["uninstall"], guard_rc=3)
        self.assertEqual(res.returncode, 3, res.stderr)
        self.assertNotIn("disable", calls)

    def test_a_unit_not_running_needs_no_guard(self):
        res, unit, kept, calls = self.install({}, state="inactive")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("restart_guard.py", calls)
        self.assertIn("systemctl --user restart ensemble.service", calls)

    def test_a_guard_that_cannot_run_refuses_unless_forced(self):
        # Review 1: it was skipped silently.
        for state in ("active", ""):
            res, unit, kept, calls = self.install({}, state=state, no_guard=True)
            self.assertEqual(res.returncode, 3, res.stderr)
            self.assertIn("cannot be checked", res.stderr)
            self.assertIsNone(unit)
            self.assertNotIn("systemctl --user restart", calls)
        res, unit, kept, calls = self.install({}, ["--force"], state="active", no_guard=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("goes ahead unchecked", res.stderr)
        self.assertIn("systemctl --user restart ensemble.service", calls)

    def test_no_bind_no_line(self):
        res, unit, kept, _ = self.install({})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("ENSEMBLE_BIND", unit)
        self.assertIn("--port 8765", unit)
        self.assertTrue(kept)

    def test_uninstall_keeps_drop_ins(self):
        res, unit, kept, _ = self.install({}, ["uninstall"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIsNone(unit)
        self.assertTrue(kept)

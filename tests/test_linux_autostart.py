"""Start at sign-in on a Linux app install (#480): the systemd user service
install-linux.sh writes (ensemble.service) is what starts the app at sign-in.
Settings reports it on when that unit is enabled, and the toggle enables or
disables it. A checkout's service, and a source checkout, are left alone."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app_setup  # noqa: E402
import app_version  # noqa: E402


class FakeSystemctl:
    """systemctl --user for one unit: is-enabled / enable / disable."""

    def __init__(self, state="enabled", fail=None):
        self.state, self.fail, self.calls = state, fail, []

    def __call__(self, *args):
        self.calls.append(args)
        verb = args[0]
        if self.state is None:     # no systemd user session
            return subprocess.CompletedProcess(args, 1, "", "Failed to connect to bus")
        if verb == "is-enabled":
            return subprocess.CompletedProcess(args, 0 if self.state.startswith("enabled") else 1,
                                               self.state + "\n", "")
        if verb == self.fail:
            return subprocess.CompletedProcess(args, 1, "", "Access denied")
        self.state = "enabled" if verb == "enable" else "disabled"
        return subprocess.CompletedProcess(args, 0, "", "")


class LinuxAutostartTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.exe = self.root / "share" / "ensemble" / "app" / "Ensemble"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_text("")
        for p in (mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config")}),
                  mock.patch.object(app_version, "packaged", lambda: True)):
            p.start()
            self.addCleanup(p.stop)
        self.unit = self.root / "config" / "systemd" / "user" / "ensemble.service"

    def write_unit(self, program):
        # As install-linux.sh writes it.
        self.unit.parent.mkdir(parents=True, exist_ok=True)
        self.unit.write_text("[Unit]\nDescription=Ensemble hub\n\n[Service]\nType=simple\n"
                             f"WorkingDirectory={Path(program).parent}\n"
                             f'ExecStart="{program}" --port 8765 --background\n'
                             "Restart=on-failure\n\n[Install]\nWantedBy=default.target\n")

    def status(self, fake):
        with mock.patch.object(app_setup, "_user_systemctl", fake):
            return app_setup.autostart_status(self.exe, "linux")

    def set(self, fake, enabled):
        with mock.patch.object(app_setup, "_user_systemctl", fake):
            return app_setup.set_autostart(enabled, self.exe, 8765, self.root / "log", "linux")

    def test_the_unit_file_is_where_the_installer_writes_it(self):
        self.assertEqual(app_setup.linux_unit_file(), self.unit)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}), \
                mock.patch.object(Path, "home", lambda: self.root / "home"):
            self.assertEqual(app_setup.linux_unit_file(),
                             self.root / "home" / ".config" / "systemd" / "user" / "ensemble.service")

    def test_an_enabled_unit_is_on(self):
        self.write_unit(self.exe)
        got = self.status(FakeSystemctl("enabled"))
        self.assertEqual(got["enabled"], True)
        self.assertEqual(got["supported"], True)
        self.assertTrue(got["thisApp"])
        self.assertEqual(got["command"], str(self.exe))

    def test_a_disabled_unit_is_off_and_can_be_turned_on(self):
        self.write_unit(self.exe)
        fake = FakeSystemctl("disabled")
        self.assertEqual(self.status(fake), {**self.status(fake), "enabled": False, "supported": True})
        got = self.set(fake, True)
        self.assertTrue(got["enabled"])
        self.assertIn(("enable", "ensemble.service"), fake.calls)

    def test_the_toggle_disables_the_unit_and_never_stops_it(self):
        self.write_unit(self.exe)
        fake = FakeSystemctl("enabled")
        got = self.set(fake, False)
        self.assertFalse(got["enabled"])
        self.assertTrue(got["supported"])
        verbs = [c[0] for c in fake.calls]
        self.assertIn("disable", verbs)
        self.assertFalse({"stop", "restart", "start", "daemon-reload"} & set(verbs))
        self.assertTrue(self.unit.is_file())   # never removed: the updater starts the hub through it

    def test_no_change_asks_systemctl_nothing_but_the_state(self):
        self.write_unit(self.exe)
        fake = FakeSystemctl("enabled")
        self.assertTrue(self.set(fake, True)["enabled"])
        self.assertEqual({c[0] for c in fake.calls}, {"is-enabled"})

    def test_a_failed_change_raises_with_systemctl_words(self):
        self.write_unit(self.exe)
        with self.assertRaises(OSError) as e:
            self.set(FakeSystemctl("enabled", fail="disable"), False)
        self.assertIn("Access denied", str(e.exception))

    def test_another_programs_unit_is_not_this_apps(self):
        # A checkout's ensemble.service (install-systemd.sh) under the same name.
        self.write_unit("/usr/bin/python3")
        fake = FakeSystemctl("enabled")
        self.assertEqual(self.status(fake), {"enabled": False, "supported": False})
        self.assertEqual(self.set(fake, False), {"enabled": False, "supported": False})
        self.assertNotIn("disable", [c[0] for c in fake.calls])

    def test_no_unit_no_systemd_or_a_masked_unit_is_unsupported(self):
        self.assertEqual(self.status(FakeSystemctl()), {"enabled": False, "supported": False})
        self.write_unit(self.exe)
        self.assertEqual(self.status(FakeSystemctl(None)), {"enabled": False, "supported": False})
        self.assertEqual(self.status(lambda *a: None), {"enabled": False, "supported": False})
        self.assertEqual(self.status(FakeSystemctl("masked")), {"enabled": False, "supported": False})

    def test_a_source_checkout_is_unchanged(self):
        self.write_unit(self.exe)
        fake = FakeSystemctl("enabled")
        with mock.patch.object(app_version, "packaged", lambda: False):
            self.assertEqual(self.status(fake), {"enabled": False, "supported": False})
            self.assertEqual(self.set(fake, False), {"enabled": False, "supported": False})
        self.assertEqual(fake.calls, [])

    def test_other_platforms_stay_unsupported(self):
        self.assertEqual(app_setup.autostart_status(self.exe, "freebsd14"), {"enabled": False, "supported": False})

    def test_exec_start_prefixes_and_quotes(self):
        self.unit.parent.mkdir(parents=True)
        self.unit.write_text('[Service]\nExecStart=-"/opt/my apps/Ensemble" --port 1\n')
        self.assertEqual(app_setup.linux_unit_program(self.unit), "/opt/my apps/Ensemble")
        self.unit.write_text("[Service]\nType=simple\n")
        self.assertEqual(app_setup.linux_unit_program(self.unit), "")
        self.assertIsNone(app_setup.linux_unit_program(self.root / "missing.service"))


if __name__ == "__main__":
    unittest.main()

"""The database is on for everyone by itself: a new and an updated install go to
it step by step with nobody pressing anything, a person's choice stays, a refusal
is tried again later without a new full copy, and a stop at any moment or an older
version on the same folder leaves a hub that works from its files."""
import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import dashboard
import db_lists
import experimental
import state_db
from test_db_lists import A, B, Lists, line
from test_state_db import until

READS = ("readListsFrom", "readInboxFrom", "readChatsFrom")
KEYS = [dashboard.READ_SETTINGS[s][1].key for s in READS]
CHOICES = ("database", *READS)


def older_dump(**changed) -> str:
    """settings.json as a version with the database behind Experimental wrote it."""
    out = {k: v for k, v in dashboard._SETTINGS_DEFAULTS.items()}
    return json.dumps({**out, **dashboard._OLD_DEFAULTS, **changed}, indent=2, sort_keys=True)


class ByItself(Lists):
    listed = False              # whether the person is on the experimental list

    def setUp(self):
        super().setUp()
        for on, name, value in ((experimental, "enabled", lambda *a: self.listed),
                                (experimental, "allowed", lambda: self.listed),
                                (db_lists, "_roundtrip", lambda _f: ""),     # its own tests: test_db_lists.py
                                (dashboard, "_READ_FROM_WAS", {}),
                                (dashboard, "tell_po_database", lambda text: self.po.append(text) or True)):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.addCleanup(self.ended)
        self.addCleanup(db_lists._SWITCHING.clear)
        self.room(A, line(1))
        self.room(B, line(1) + line(2))

    def switching(self):
        return any(t.name.endswith("-switch") for t in threading.enumerate())

    def ended(self):
        """Nothing writes into the folder any more: a start may still be at its full copy."""
        state_db.stop()
        until(lambda: not self.switching() and not any(t.name == "state-database-start" for t in threading.enumerate()))

    def saved_file(self) -> dict:
        return json.loads(dashboard.SETTINGS_FILE.read_text())

    def reads(self) -> list:
        return [dashboard.READ_SETTINGS[s][0]() for s in READS]

    def start(self):
        """What a start of the hub does for the database."""
        dashboard._settle_choices()
        dashboard.switch_database()

    def kill(self):
        """The hub ends in the middle: what is in memory is gone, the disk stays as it is."""
        db_lists._SWITCHING.clear()
        state_db.stop()
        self.assertTrue(until(lambda: not self.switching()))
        dashboard._READ_FROM_WAS.clear()

    def look(self):
        dashboard._database_by_itself()

    def drive(self, secs=15.0) -> bool:
        def there():
            self.look()
            return self.reads() == ["database"] * 3
        return until(there, secs)

    def settled(self):
        """Everything is in and compared, and nothing is under way."""
        self.assertTrue(until(lambda: state_db.health(self.dir)["state"] == "on" and not db_lists._SWITCHING, 20))

    def copies(self) -> list:
        return sorted((self.dir / "backups").glob("before-database-*.tar.gz"))


class Installs(ByItself):
    def test_a_new_install(self):
        self.assertFalse(dashboard.SETTINGS_FILE.exists())
        self.start()
        order = []
        real = db_lists.switch
        with mock.patch.object(db_lists, "switch", lambda f, c, d, **k: order.append(c.key) or real(f, c, d, **k)):
            self.assertTrue(self.drive())
        self.assertEqual(order, KEYS)                   # one after the other, each once
        self.assertEqual(len(self.copies()), 1)         # the copy before the import does for all three
        self.assertNotIn("database", self.saved_file())  # an older version finds its own default: off
        self.assertTrue(dashboard.chats_leave_memory())

    def test_an_updated_one_with_history_and_no_choice(self):
        dashboard.SETTINGS_FILE.write_text(older_dump(theme="dark"))
        self.start()
        self.assertTrue(self.drive())
        self.assertEqual(self.saved_file()["theme"], "dark")

    def test_an_updated_one_from_before_there_was_a_database(self):
        old = json.loads(older_dump())
        dashboard.SETTINGS_FILE.write_text(json.dumps({k: v for k, v in old.items() if k not in CHOICES}))
        self.start()
        self.assertTrue(self.drive())

    def test_the_whole_way_with_the_real_round_trip(self):
        with mock.patch.object(db_lists, "_roundtrip", REAL_ROUNDTRIP):
            self.start()
            self.assertTrue(self.drive(90))


REAL_ROUNDTRIP = db_lists._roundtrip


class TheProgram(unittest.TestCase):
    def test_it_loads_on_the_settings_an_older_version_saved(self):
        """The settings are read while dashboard.py is still loading."""
        self.assertEqual(dashboard._READ_KEYS, {s: c.key for s, (_n, c, _d) in dashboard.READ_SETTINGS.items()})
        with tempfile.TemporaryDirectory() as home:
            state = Path(home) / ".ensemble"
            state.mkdir()
            (state / "settings.json").write_text(older_dump())
            (state / state_db.STATUS_NAME).write_text('{"lists": {"switched": {"at": 1}}}')
            env = {**os.environ, "HOME": home, "USERPROFILE": home, "ENSEMBLE_PTY_PREFLIGHT": "1"}
            p = subprocess.run([sys.executable, "-c", "import dashboard as d; "
                                "print(d.load_settings()['database'], *d._choices(d._saved_settings()))"],
                               cwd=Path(dashboard.__file__).parent, env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(p.stdout.split()[-2:], ["True", "readListsFrom"], p.stderr)


class InstallsOfOneOnTheList(Installs):
    listed = True


class AChoiceStays(ByItself):
    def test_off_in_a_file_written_by_hand(self):
        dashboard.SETTINGS_FILE.write_text('{"database": false}')
        self.start()
        self.look()
        self.assertEqual(state_db.health(self.dir)["state"], "off")
        self.assertFalse(self.db().exists())
        dashboard.save_settings({"theme": "dark"})      # any other save keeps it
        self.assertIs(self.saved_file()["database"], False)
        self.assertIs(dashboard.load_settings()["database"], False)

    def test_each_read_set_to_files_or_side(self):
        for n, setting in enumerate(READS):
            for value in ("files", "side"):
                with self.subTest(setting=setting, value=value):
                    dashboard.SETTINGS_FILE.write_text(json.dumps({setting: value}))
                    self.start()
                    want = ["database"] * 3
                    want[n] = value
                    self.assertTrue(until(lambda: self.look() or self.reads() == want, 30), self.reads())
                    self.settled()
                    self.look()
                    self.assertFalse(db_lists._SWITCHING)
                    self.assertEqual(self.saved_file()[setting], value)
                    self.kill()
                    for key in KEYS:
                        db_lists.leave(self.dir, key)

    def test_off_written_by_hand_while_the_hub_runs(self):
        self.start()
        self.assertTrue(self.drive())
        dashboard.SETTINGS_FILE.write_text(json.dumps({**self.saved_file(), "database": False}))
        self.assertEqual(self.reads(), ["files"] * 3)
        self.look()
        self.assertEqual(state_db.health(self.dir)["state"], "off")

    def test_files_written_by_hand_while_its_switch_runs(self):
        self.start()
        self.assertTrue(until(lambda: state_db.may_read()))
        go, at = threading.Event(), threading.Event()
        with mock.patch.object(db_lists, "_roundtrip", lambda _f: at.set() or go.wait(20) and ""):
            self.assertTrue(until(lambda: self.look() or at.is_set()))
            dashboard.SETTINGS_FILE.write_text('{"readListsFrom": "files"}')
            go.set()
            self.assertTrue(until(lambda: not self.switching()))
        self.assertEqual(self.saved_file()["readListsFrom"], "files")
        self.assertEqual(self.reads()[0], "files")

    def test_what_an_older_version_saved(self):
        """A default is no choice, unless the database's status shows it was on
        before; another value always is one."""
        def of(status, **changed):
            (self.dir / state_db.STATUS_NAME).write_text(json.dumps(status))
            dashboard.SETTINGS_FILE.write_text(older_dump(**changed))
            return dashboard._choices(dashboard._saved_settings())
        self.assertEqual(of({"x": 1}), {})
        self.assertEqual(of({"import": {"files": 3}}), {"database": False})
        self.assertEqual(of({"x": 1}, database=True), {"database": True})
        self.assertEqual(of({"x": 1}, readChatsFrom="side"), {"readChatsFrom": "side"})
        self.assertEqual(of({"lists": {}}), {"readListsFrom": "files"})         # it was left again
        self.assertEqual(of({"lists": {"refused": {"at": 1, "why": "x"}}}), {})  # the database was wanted
        (self.dir / state_db.STATUS_NAME).write_text("{cut")
        self.assertEqual(dashboard._choices(dashboard._saved_settings()), dashboard._OLD_DEFAULTS)


class Refused(ByItself):
    def later(self, secs):
        """That much time goes by: what was written down lies further back."""
        st = self.status()
        state_db.update_status(self.dir, **{k: {**st[k], "at": st[k]["at"] - secs} for k in ("lastCheck", "copy")})
        for key in KEYS:
            r = db_lists._lists_status(self.dir, key).get("refused")
            if r:
                db_lists._put_status(self.dir, key, refused={**r, "at": r["at"] - secs})

    def test_a_check_with_a_difference(self):
        self.start()
        self.assertTrue(until(lambda: state_db.may_read()))
        self.settled()
        self.sql("UPDATE facts SET state='{}'")
        self.assertGreater(self.check()["differences"], 0)      # put right by it, and compared again later
        self.look()
        refused = db_lists._lists_status(self.dir)["refused"]
        self.assertIn("difference", refused["why"])
        self.assertIn("difference", dashboard.database_health()["lists"]["refused"]["why"])
        with mock.patch.object(db_lists, "switch") as go, mock.patch.object(state_db, "check_now") as check:
            for _ in range(20):
                self.look()
            self.assertFalse(go.called or check.called)         # no tight loop
        self.assertEqual(self.reads(), ["files"] * 3)
        self.later(db_lists.TRY_AGAIN_S)
        self.assertTrue(self.drive())

    def test_many_tries_one_copy(self):
        self.start()
        self.assertTrue(until(lambda: state_db.may_read()))
        state_db.update_status(self.dir, copy={**self.status()["copy"], "at": time.time() - 2 * 86400})
        time.sleep(1.1)                                         # a copy's name has its second
        waits = []
        with mock.patch.object(db_lists, "_roundtrip", return_value="The round trip gave 1 back changed."):
            for n in range(6):
                self.assertTrue(until(lambda: self.look() or not self.switching()
                                      and db_lists._lists_status(self.dir).get("tries") == n + 1), n)
                step = 0
                while step < 20:                                # how long until the next try
                    with mock.patch.object(db_lists, "switch") as go, mock.patch.object(state_db, "check_now"):
                        self.look()
                        if go.called:
                            break
                    self.later(3600)
                    step += 1
                waits.append(step)
        self.assertEqual(waits, [1, 2, 4, 8, 12, 12])
        self.assertEqual(len(self.copies()), 2)                 # the one before the import, one for the switches
        self.assertTrue(self.drive())
        self.assertEqual(len(self.copies()), 2)
        self.assertNotIn("tries", db_lists._lists_status(self.dir))

    def test_too_little_room(self):
        with mock.patch.object(state_db.shutil, "disk_usage", return_value=mock.Mock(free=2 ** 20)):
            self.start()
            self.assertTrue(until(lambda: state_db.health(self.dir)["state"] == "stopped"))
            self.assertTrue(until(lambda: self.po))
            self.assertIn("not enough free space", dashboard.database_health()["stopped"]["reason"])
            self.assertEqual(self.reads(), ["files"] * 3)
            self.look()
            self.assertEqual(state_db.health(self.dir)["state"], "stopped")
            again = time.time() + state_db.AGAIN_S + 1
            self.assertTrue(state_db.again_by_itself(self.dir, self.po.append, again))
            self.assertTrue(until(lambda: state_db.health(self.dir)["state"] == "stopped"))
        self.assertEqual(len(self.po), 1)                       # the same reason is told once
        self.assertEqual(self.copies(), [])
        self.assertTrue(state_db.again_by_itself(self.dir, self.po.append, again))
        self.assertTrue(self.drive())

    def test_a_damaged_database_waits_for_a_person(self):
        self.start()
        self.assertTrue(self.drive())
        self.kill()
        for end in ("-wal", "-shm"):
            self.db().with_name(self.db().name + end).unlink(missing_ok=True)
        self.db().write_bytes(b"not a database" * 500)
        self.start()
        self.assertTrue(until(lambda: state_db.health(self.dir)["state"] == "stopped"))
        self.assertIn("not a database", dashboard.database_health()["stopped"]["reason"])
        self.assertFalse(state_db.again_by_itself(self.dir, None, time.time() + 10 * state_db.AGAIN_S))
        self.assertEqual({r["id"] for r in dashboard._listed_rooms({})}, {A, B})      # from the files

    def test_a_file_system_without_the_log(self):
        real = sqlite3.connect

        class Conn:
            def __init__(self, *a, **k):
                self.c = real(*a, **k)

            def execute(self, sql, *a):
                return self.c.execute("PRAGMA journal_mode=DELETE" if "journal_mode" in sql else sql, *a)

            def __getattr__(self, name):
                return getattr(self.c, name)
        with mock.patch.object(state_db.sqlite3, "connect", Conn):
            self.start()
            self.assertTrue(until(lambda: state_db.health(self.dir)["state"] == "stopped"))
        self.assertIn("file system", dashboard.database_health()["stopped"]["reason"])
        self.assertEqual(self.reads(), ["files"] * 3)

    def test_a_start_never_fails(self):
        for on, name in ((state_db, "switch"), (dashboard, "_note_choices"), (dashboard, "_saved_settings")):
            with self.subTest(name), mock.patch.object(on, name, side_effect=OSError("planted")):
                self.start()


class ASettingsFileThatCannotBeRead(ByItself):
    TEXTS = {"a missing comma": b'{"theme": "dark"\n "database": false}', "not UTF-8": '{"database": false}'.encode("utf-16"),
             "no settings": b"[]", "empty": b""}

    def test_nothing_is_started_or_saved(self):
        for name, text in self.TEXTS.items():
            with self.subTest(name):
                dashboard.SETTINGS_FILE.write_bytes(text)
                self.start()
                for _ in range(3):
                    self.look()
                self.assertEqual(state_db.health(self.dir)["state"], "off")
                self.assertIn("settings.json cannot be read", dashboard.database_health()["settings"])
                self.assertEqual(dashboard.SETTINGS_FILE.read_bytes(), text)
        dashboard.SETTINGS_FILE.write_text('{"theme": "dark"}')         # corrected, and started again
        self.start()
        self.assertTrue(self.drive())
        self.assertNotIn("settings", dashboard.database_health())
        self.assertEqual(self.saved_file()["theme"], "dark")

    def kept(self) -> list:
        return sorted(p.read_bytes() for p in self.dir.glob("settings.json.unreadable-*"))

    def test_another_save_keeps_the_file_and_the_database_off(self):
        """A page that opens saves its theme by itself."""
        texts = []
        for name, text in self.TEXTS.items():
            with self.subTest(name):
                dashboard.SETTINGS_FILE.write_bytes(text)
                texts.append(text)
                self.start()
                dashboard.save_settings({"theme": "dark"})
                self.assertEqual(self.kept(), sorted(texts))
                self.assertEqual((self.saved_file()["theme"], self.saved_file()["database"]), ("dark", False))
                self.kill()
                self.start()
                for _ in range(3):
                    self.look()
                self.assertEqual(state_db.health(self.dir)["state"], "off")
                self.assertIn("is kept as settings.json.unreadable-", dashboard.database_health()["settings"])
                self.assertIn("readListsFrom", dashboard.database_health()["settings"])
        dashboard.save_settings({"theme": "light"})
        self.assertEqual(self.kept(), sorted(texts))            # once each
        saved = self.saved_file()
        del saved["database"]
        dashboard.SETTINGS_FILE.write_text(json.dumps(saved))
        self.start()
        self.assertTrue(self.drive())
        self.assertNotIn("settings", dashboard.database_health())

    def test_a_save_of_the_database_itself_counts(self):
        dashboard.SETTINGS_FILE.write_bytes(self.TEXTS["a missing comma"])
        dashboard.save_settings({"database": True})
        self.assertIs(self.saved_file()["database"], True)
        self.assertEqual(self.kept(), [self.TEXTS["a missing comma"]])

    def test_a_file_that_cannot_be_kept_is_not_saved_over(self):
        text = self.TEXTS["a missing comma"]
        dashboard.SETTINGS_FILE.write_bytes(text)
        def full(tmp, _text):
            tmp.write_bytes(text[:5])
            raise OSError("planted")
        with mock.patch.object(dashboard.durable, "write_tmp", full):
            for _ in range(3):
                with self.assertRaises(OSError):
                    dashboard.save_settings({"theme": "dark"})
        self.assertEqual(dashboard.SETTINGS_FILE.read_bytes(), text)
        self.assertEqual(self.kept(), [])           # nothing cut off stays behind

    def test_health_answers_when_the_file_cannot_be_opened(self):
        dashboard.SETTINGS_FILE.write_text("{}")
        dashboard.lists_from()
        with mock.patch.object(dashboard.durable, "read_kept", side_effect=PermissionError("planted")):
            self.assertIn("planted", dashboard.database_health()["settings"])

    def test_broken_while_the_hub_runs(self):
        text = self.TEXTS["a missing comma"]
        self.start()
        self.settled()

        def broken(_folder):
            dashboard.SETTINGS_FILE.write_bytes(text)
            return ""
        with mock.patch.object(db_lists, "_roundtrip", broken):
            self.assertTrue(until(lambda: self.look() or db_lists._lists_status(self.dir).get("refused")))
        for _ in range(3):
            self.look()
        self.assertEqual(state_db.health(self.dir)["state"], "on")      # what ran goes on
        self.assertEqual(dashboard.SETTINGS_FILE.read_bytes(), text)
        self.assertEqual(self.reads(), ["files"] * 3)

    def test_broken_while_everything_is_read_from_the_database(self):
        self.start()
        self.assertTrue(self.drive())
        good = dashboard.SETTINGS_FILE.read_bytes()
        for name, text in self.TEXTS.items():
            with self.subTest(name):
                dashboard.SETTINGS_FILE.write_bytes(text)
                self.look()
                self.assertEqual(self.reads(), ["database"] * 3)
                self.assertIn("cannot be read", dashboard.database_health()["settings"])
        dashboard._READ_FROM_WAS.clear()                # a new start
        self.assertEqual(self.reads(), ["files"] * 3)
        dashboard.SETTINGS_FILE.write_bytes(good)
        self.assertEqual(self.reads(), ["database"] * 3)

    def test_the_mark_some_editors_begin_a_file_with(self):
        dashboard.SETTINGS_FILE.write_text('\ufeff{"database": false}', encoding="utf-8")
        self.start()
        self.assertIs(dashboard.load_settings()["database"], False)
        self.assertEqual((state_db.health(self.dir)["state"], dashboard.settings_problem()), ("off", ""))


class NotSaved(ByItself):
    """The last step of a switch, or its refusal, cannot be written down."""

    def tries(self, on, name, fails, looks=6):
        self.start()
        self.settled()
        runs = []
        with mock.patch.object(db_lists, "_roundtrip", lambda _f: runs.append(1) or ""), \
                mock.patch.object(on, name, fails):
            for _ in range(looks):
                self.look()
                self.assertTrue(until(lambda: not self.switching()))
        return len(runs)

    def test_the_setting(self):
        self.assertEqual(self.tries(dashboard, "save_settings", mock.Mock(side_effect=OSError("planted"))), 1)
        d = db_lists._lists_status(self.dir)
        self.assertIn("planted", d["refused"]["why"])
        self.assertNotIn("switched", d)
        self.assertFalse(db_lists._SWITCHING)
        db_lists._put_status(self.dir, refused={**d["refused"], "at": d["refused"]["at"] - db_lists.TRY_AGAIN_S})
        self.assertTrue(self.drive())
        self.assertNotIn("tries", db_lists._lists_status(self.dir))

    def test_the_status(self):
        self.addCleanup(db_lists._UNWRITTEN.clear)
        self.assertLessEqual(self.tries(db_lists, "_put_status", mock.Mock(side_effect=OSError("planted"))), 1)
        self.assertIn(1, [d["tries"] for d in db_lists._UNWRITTEN.values()])        # one try, held in memory
        self.assertIn("planted", dashboard.database_health()["lists"]["refused"]["why"])        # and shown
        db_lists.leave(self.dir, *KEYS)             # the person chose
        self.assertNotIn("refused", dashboard.database_health()["lists"])


class TheWindowsInstaller(unittest.TestCase):
    def test_a_settings_file_that_cannot_be_read_is_left_alone(self):
        """Read, not run: there is no PowerShell here."""
        text = (Path(dashboard.__file__).parent / "install-task.ps1").read_text(encoding="utf-8")
        part = text[text.index("if ($JiraBase)"):text.index("Out-File -Encoding utf8 $settingsFile")]
        self.assertNotIn("catch {}", part)
        self.assertLess(part.index("$ht = $null"), part.index("if ($JiraBase -and $null -ne $ht)"))
        self.assertFalse(db_lists._SWITCHING)


class ChosenInAnOlderVersion(ByItself):
    def test_files_after_the_hubs_own_switch(self):
        self.start()
        self.assertTrue(self.drive())
        self.kill()
        self.assertEqual(self.status()["chosen"], dict.fromkeys(READS, "database"))
        dashboard.SETTINGS_FILE.write_text(older_dump(readListsFrom="files", readInboxFrom="database",
                                                      readChatsFrom="database"))
        self.start()
        self.assertTrue(until(lambda: self.reads() == ["files", "database", "database"]))
        self.settled()
        self.look()
        self.assertEqual(self.reads()[0], "files")

    def test_a_note_that_cannot_be_written_fails_nothing(self):
        with mock.patch.object(state_db, "update_status", side_effect=OSError("planted")):
            dashboard._note_choices()

    def test_an_old_copy_for_the_switches_goes_with_a_new_one_before_the_import(self):
        state_db.update_status(self.dir, switchCopy={"at": 1.0, "path": str(self.put("backups/old.tar.gz", "x"))})
        self.start()
        self.settled()
        self.assertNotIn("switchCopy", self.status())


class OtherSystems(unittest.TestCase):
    """The branches of Windows and macOS, on whatever this runs on."""

    def roundtrip(self, name, nice):
        done = mock.Mock(stdout=b'{"wrong": []}', stderr=b"", returncode=0)
        with mock.patch.object(db_lists, "os", types.SimpleNamespace(name=name)), mock.patch.object(db_lists.shutil, "which", lambda _n: nice), \
                mock.patch.object(db_lists.subprocess, "CREATE_NO_WINDOW", 1, create=True), \
                mock.patch.object(db_lists.subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 2, create=True), \
                mock.patch.object(db_lists.subprocess, "run", return_value=done) as run:
            self.assertEqual(REAL_ROUNDTRIP("folder"), "")
        return run.call_args

    def test_the_round_trip_runs_below_the_hub(self):
        call = self.roundtrip("nt", None)
        self.assertEqual(call.kwargs["creationflags"], 3)
        self.assertNotIn("nice", call.args[0])
        call = self.roundtrip("posix", "/usr/bin/nice")         # Linux and macOS
        self.assertEqual((call.kwargs["creationflags"], call.args[0][:3]), (0, ["nice", "-n", "10"]))


class StoppedInTheMiddle(ByItself):
    def test_of_the_import(self):
        for n in range(60):
            self.room(f"room-1{n:07d}", line(1))
        taken = []
        real = state_db.Store.take

        def one(store, *a):
            taken.append(1)
            if len(taken) == 2:
                state_db._WRITER.closing = True                 # the writer ends after this batch
            return real(store, *a)
        with mock.patch.object(state_db.Store, "take", one):
            self.start()
            self.assertTrue(until(lambda: len(taken) >= 2))
            self.kill()
        self.assertFalse(self.status()["import"].get("finished"))
        self.assertEqual(self.reads(), ["files"] * 3)
        self.start()
        self.assertTrue(self.drive())
        self.assertEqual(len(self.copies()), 1)

    def test_of_each_switch(self):
        for n, (setting, key) in enumerate(zip(READS, KEYS)):
            for where in ("copy", "check", "saving"):
                with self.subTest(key, where=where):
                    self.start()
                    self.assertTrue(until(lambda: self.look() or self.reads().count("database") == n, 30))
                    self.settled()
                    at, go = threading.Event(), threading.Event()

                    def hold(*_a, **_k):
                        at.set()
                        if where != "saving":           # that one holds the lock of the settings
                            go.wait(20)
                        raise SystemExit            # as a kill: nothing after it runs
                    on, name = {"copy": (state_db, "switch_copy"), "check": (db_lists, "_roundtrip"),
                                "saving": (dashboard, "save_settings")}[where]
                    with mock.patch.object(on, name, hold):
                        self.assertTrue(until(lambda: self.look() or at.is_set()))
                        self.assertEqual(self.reads(), ["database"] * n + ["files"] * (3 - n))
                        if where != "saving":
                            db_lists._SWITCHING.clear()
                        go.set()
                        self.kill()
                    self.assertNotIn(setting, self.saved_file() if dashboard.SETTINGS_FILE.exists() else {})
            self.start()
            self.assertTrue(until(lambda: self.look() or self.reads()[n] == "database", 30))
            self.kill()
        self.start()
        self.assertTrue(self.drive())
        self.assertEqual(len(self.copies()), 1)


class AnOlderVersion(ByItself):
    def older_runs(self):
        """What a version with the database behind Experimental does on this
        folder: reads what it knows, writes all of it, and finds the database off."""
        saved = self.saved_file()
        seen = {**dashboard._SETTINGS_DEFAULTS, **dashboard._OLD_DEFAULTS,
                **{k: v for k, v in saved.items() if k in dashboard._SETTINGS_DEFAULTS}}
        self.assertIs(seen["database"], False)                  # so it reads its files
        dashboard.SETTINGS_FILE.write_text(json.dumps(seen, indent=2, sort_keys=True))
        state_db.switch(False, self.dir)
        for key in KEYS:
            db_lists.leave(self.dir, key)
        self.room(A, line(1) + line(2, "from the older version"))

    def test_and_back(self):
        self.start()
        self.assertTrue(self.drive())
        self.kill()
        self.older_runs()
        self.start()
        self.assertNotEqual(self.reads()[2], "database")        # not before it was compared again
        self.assertTrue(self.drive())
        self.assertIn("from the older version", self.sql("SELECT group_concat(body) FROM messages")[0][0])

    def test_a_choice_made_before_it_is_kept(self):
        dashboard.SETTINGS_FILE.write_text('{"database": false}')
        self.start()
        self.older_runs()
        self.assertNotIn(dashboard._CHOICES_MARK, self.saved_file())
        self.start()
        self.assertIs(dashboard.load_settings()["database"], False)
        self.assertIs(self.saved_file()["database"], False)


if __name__ == "__main__":
    unittest.main()

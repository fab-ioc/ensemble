import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import unittest
from unittest import mock

import durable
import warm_cache
import dashboard


def build(*mids, title="t"):
    """A chat's build as threads.build makes one, in small."""
    recs = [{"mid": m, "text": f"message {m}"} for m in mids]
    return (len(mids),), {"recs": recs, "by_mid": {r["mid"]: r for r in recs}, "builtAt": 1.0, "namesSig": (1,),
                          "threads": {"t": {"title": title, "at": (1, 2)}}}


class WarmCacheTest(unittest.TestCase):
    def test_round_trip_keeps_paths_and_tuples(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home = Path(td)
            state = home / ".ensemble"
            transcript = home / "session.jsonl"
            warm_cache.save(home, state, {"300": [{"id": "one"}]},
                            {"session": transcript}, {"index": {"room-one": ((1, 2), {"items": []})}})
            loaded = warm_cache.load(home, state)
            self.assertEqual(loaded["sessions"]["300"], [{"id": "one"}])
            self.assertEqual(loaded["transcripts"]["session"], transcript)
            self.assertEqual(loaded["threads"]["index"]["room-one"][0], (1, 2))

    def test_changed_files_do_not_refuse_the_snapshot(self):
        """ED-227: rows are a first answer, read again at once; a transcript
        written since does not throw the whole snapshot away."""
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home = Path(td)
            state = home / ".ensemble"
            folder = home / ".claude" / "projects" / "one"
            folder.mkdir(parents=True)
            transcript = folder / "session.jsonl"
            transcript.write_text("first\n", encoding="utf-8")
            warm_cache.save(home, state, {"300": [{"id": "one"}]}, {}, {})
            with transcript.open("a", encoding="utf-8") as out:
                out.write("second\n")
            (folder / "new.jsonl").write_text("new\n", encoding="utf-8")
            self.assertEqual(warm_cache.load(home, state)["sessions"]["300"], [{"id": "one"}])

    def test_a_save_cut_off_leaves_the_one_before(self):
        """The power goes in the middle of a save, with pages of it on the disk."""
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            warm_cache.save(home, state, {"300": [{"id": "old"}]}, {}, {"index": {"room-one": build("a", "b")}})
            code = ("import os, sys; from pathlib import Path; import warm_cache\n"
                    "home = Path(sys.argv[1])\n"
                    "warm_cache._Save.drop_the_rest = lambda self: os._exit(7)\n"
                    "rows = [{'id': 'new', 'x': 'y' * 20000} for _ in range(1000)]\n"
                    "warm_cache.save(home, home / '.ensemble', {'300': rows}, {}, {})\n")
            file = warm_cache.path(state)
            env = {**os.environ, "PYTHONPATH": str(Path(warm_cache.__file__).parent)}
            done = subprocess.run([sys.executable, "-c", code, str(home)], env=env, timeout=60)
            self.assertEqual(done.returncode, 7)
            self.assertTrue(file.with_name(file.name + "-journal").exists(), "it was in the middle")
            got = warm_cache.load(home, state)
            self.assertEqual(got["sessions"]["300"], [{"id": "old"}])
            self.assertEqual(got["threads"]["index"], {"room-one": build("a", "b")})

    def test_a_damaged_database_is_made_anew_by_the_next_save(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            index = {"room-one": build("a")}
            warm_cache.save(home, state, {"300": [{"id": "one"}]}, {}, {"index": index})
            file = warm_cache.path(state)
            whole = file.read_bytes()
            for torn in (b"", b"\0" * 4096, b"no database at all" * 400, whole[:5000]):
                file.write_bytes(torn)
                self.assertIsNone(warm_cache.load(home, state))
                self.assertEqual(warm_cache.unchanged(state, index), set(), "nothing on it is relied on")
                warm_cache.save(home, state, {"300": [{"id": "two"}]}, {}, {"index": index})
                got = warm_cache.load(home, state)
                self.assertEqual((got["sessions"]["300"], got["threads"]["index"]), ([{"id": "two"}], index))

    def test_a_locked_database_is_not_taken_for_a_damaged_one(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td, \
                mock.patch.object(warm_cache, "BUSY_S", 0.05):
            home, state = Path(td), Path(td) / ".ensemble"
            index = {"room-one": build("a")}
            warm_cache.save(home, state, {"300": [{"id": "one"}]}, {}, {"index": index})
            file = warm_cache.path(state)
            removed = mock.patch.object(warm_cache, "_remove", side_effect=AssertionError("deleted"))
            other = sqlite3.connect(file, isolation_level=None)
            try:
                other.execute("BEGIN EXCLUSIVE")
                self.assertIsNone(warm_cache.load(home, state))
                self.assertNotIn(str(file), warm_cache._ANEW)
                other.execute("ROLLBACK")
            finally:
                other.close()
            with removed:
                warm_cache.save(home, state, {"300": [{"id": "two"}]}, {}, {"index": index})
            self.assertEqual(warm_cache.load(home, state)["sessions"]["300"], [{"id": "two"}])
            # Marked, but a later load reads it: the mark goes.
            warm_cache._ANEW.add(str(file))
            self.assertIsNotNone(warm_cache.load(home, state))
            with removed:
                warm_cache.save(home, state, {"300": [{"id": "three"}]}, {}, {"index": index})

    def rows_of(self, state):
        with sqlite3.connect(warm_cache.path(state)) as conn:
            rows = {(p, f, n): r for r, p, f, n in conn.execute("SELECT rowid, part, field, n FROM piece")}
        conn.close()
        return rows

    def test_a_save_writes_only_the_pieces_that_changed(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            lists = {"300": {"at": 1.0, "rows": [{"id": str(i)} for i in range(450)]}}
            files = {f"s{i}": home / f"{i}.jsonl" for i in range(450)}
            big, small = build(*map(str, range(450))), build("x")

            def save(**index):
                return warm_cache.save(home, state, lists, files, {"index": index})
            self.assertGreater(save(big=big, small=small), 10_000)
            before = self.rows_of(state)
            self.assertEqual(save(big=big, small=small), 0)
            self.assertEqual(self.rows_of(state), before)
            # One more message in the large chat: its last piece, its signature.
            more = build(*map(str, range(451)))
            save(big=more, small=small)
            after = self.rows_of(state)
            self.assertEqual({k for k in after if after[k] != before.get(k)},
                             {("room/big", "recs", 2), ("room/big", "(sig)", 0)})
            got = warm_cache.load(home, state)
            self.assertEqual(got["threads"]["index"], {"big": more, "small": small})
            self.assertEqual((got["sessions"], got["transcripts"]), (lists, files))
            # Shorter again, and one chat gone: nothing of them stays behind.
            lists["300"]["rows"] = lists["300"]["rows"][:3]
            save(big=build("0"))
            self.assertEqual({k for k in self.rows_of(state) if k[0].startswith("room/")},
                             {("room/big", f, 0) for f in ("recs", "(sig)", "by_mid(recs)", "threads", "builtAt",
                                                           "namesSig")})
            got = warm_cache.load(home, state)
            self.assertEqual(got["threads"]["index"], {"big": build("0")})
            self.assertEqual(got["sessions"], lists)

    def test_a_changed_message_in_the_middle_is_written(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            warm_cache.save(home, state, {}, {}, {"index": {"r": build(*map(str, range(450)))}})
            other = build(*map(str, range(450)))
            other[1]["recs"][5]["text"] = "edited"
            warm_cache.save(home, state, {}, {}, {"index": {"r": other}})
            self.assertEqual(warm_cache.load(home, state)["threads"]["index"]["r"], other)

    def test_the_messages_by_id_are_the_messages(self):
        """Saved once; and the same objects again, as a build has them."""
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            odd = build("a", "b")
            odd[1]["by_mid"] = {"a": odd[1]["recs"][0]}         # not all of them: kept as it is
            warm_cache.save(home, state, {}, {}, {"index": {"r": build("a", "b"), "odd": odd}})
            index = warm_cache.load(home, state)["threads"]["index"]
            idx = index["r"][1]
            self.assertIs(idx["by_mid"]["b"], idx["recs"][1])
            self.assertEqual(index["odd"], odd)

    def test_a_chat_on_the_disk_is_not_copied_and_a_renamed_one_is(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            index = {"one": build("a"), "two": build("b")}
            with mock.patch.object(dashboard, "DASHBOARD_DIR", state), \
                 mock.patch.object(dashboard.threads, "_INDEX", index):
                def save():
                    parts = dashboard._warm_threads()
                    warm_cache.save(home, state, {}, {}, parts)
                    return set(parts["index"]), parts["same"]
                self.assertEqual(save(), ({"one", "two"}, set()))
                self.assertEqual(save(), (set(), {"one", "two"}))
                # A rename changes the build in place, without a new one.
                index["one"][1]["threads"]["t"]["title"] = "renamed"
                index["one"][1]["namesSig"] = (2,)
                self.assertEqual(save(), ({"one"}, {"two"}))
                self.assertEqual(warm_cache.load(home, state)["threads"]["index"], index)
                # The next hub knows what it loaded.
                self.assertEqual(save(), (set(), {"one", "two"}))
                # Another copy of the hub saved meanwhile: all are handed over.
                with mock.patch.object(warm_cache, "_HELD", {"path": "", "token": "", "keys": {}, "recs": {}}):
                    warm_cache.save(home, state, {}, {}, {"index": {"one": build("z")}})
                with self.assertRaises(RuntimeError):
                    warm_cache.save(home, state, {}, {}, {"index": {}, "same": {"one"}})
                self.assertEqual(save(), ({"one", "two"}, set()))
                self.assertEqual(warm_cache.load(home, state)["threads"]["index"], index)

    def test_the_file_of_earlier_code_is_read_once(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            old = warm_cache.old_path(state)
            old.parent.mkdir(parents=True)
            index = {"r": build("a", "b")}
            data = {"format": warm_cache.FORMAT, "codexHome": str(warm_cache._codex_home(home)),
                    "codeVersion": "earlier", "rowsFormat": warm_cache.ROWS_FORMAT,
                    "threadsFormat": warm_cache.THREADS_FORMAT, "sessions": {"300": {"at": 1.0, "rows": []}},
                    "transcripts": warm_cache._encode({"s": home / "s.jsonl"}),
                    "threads": warm_cache._encode({"index": index, "threadSaves": {"r": 2}})}
            old.write_text(json.dumps(data), encoding="utf-8")
            durable.prev_of(old).write_text("{}", encoding="utf-8")
            got = warm_cache.load(home, state)
            self.assertFalse(got.pop("sameCode"))
            self.assertEqual(got, {"sessions": data["sessions"], "transcripts": {"s": home / "s.jsonl"},
                                   "threads": {"index": index, "threadSaves": {"r": 2}}})
            self.assertTrue(old.exists(), "until there is a save in its place")
            warm_cache.save(home, state, got["sessions"], got["transcripts"], got["threads"])
            self.assertFalse(old.exists() or durable.prev_of(old).exists())
            self.assertEqual(warm_cache.load(home, state), {**got, "sameCode": True})

    def test_the_file_of_earlier_code_wins_when_it_is_newer_than_the_database(self):
        """ED-541: back to earlier code for a while, then forward again."""
        def old_file(at, rows, **other):
            old.write_text(json.dumps({
                "format": warm_cache.FORMAT, "codexHome": str(warm_cache._codex_home(home)),
                "codeVersion": "earlier", "rowsFormat": warm_cache.ROWS_FORMAT,
                "threadsFormat": warm_cache.THREADS_FORMAT, "sessions": rows, "transcripts": {},
                "threads": warm_cache._encode({"index": {"r": build("a", "b", "c")}, "threadSaves": {"r": 9}}),
                **other}), encoding="utf-8")
            os.utime(old, ns=(at, at))

        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            old, now = warm_cache.old_path(state), {"300": {"at": 2.0, "rows": [{"id": "now"}]}}
            before = {"300": {"at": 1.0, "rows": [{"id": "before"}]}}
            warm_cache.save(home, state, before, {}, {"index": {"r": build("a")}, "threadSaves": {"r": 1}})
            saved = warm_cache.path(state).stat().st_mtime_ns
            # Left behind by a save that could not remove it: the database is the newer one.
            old_file(saved - 10**9, now)
            self.assertEqual(warm_cache.load(home, state)["sessions"], before)
            # Newer, but not to be read: the database is better than nothing.
            old_file(saved + 10**9, now, format=-1)
            self.assertEqual(warm_cache.load(home, state)["sessions"], before)
            old_file(saved + 10**9, now)
            got = warm_cache.load(home, state)
            self.assertEqual((got["sessions"], got["threads"]),
                             (now, {"index": {"r": build("a", "b", "c")}, "threadSaves": {"r": 9}}))
            # Only its copy from the save before is left (a cut while it was written).
            old.rename(durable.prev_of(old))
            self.assertEqual(warm_cache.load(home, state)["sessions"], now)
            # The next save puts it in the database, and the file goes.
            warm_cache.save(home, state, got["sessions"], got["transcripts"], got["threads"])
            self.assertFalse(old.exists() or durable.prev_of(old).exists())
            self.assertEqual(warm_cache.load(home, state), {**got, "sameCode": True})

    def test_codex_home_override_is_part_of_snapshot(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home = Path(td)
            state = home / ".ensemble"
            with mock.patch.dict("os.environ", {"CODEX_HOME": str(home / "codex-a")}):
                warm_cache.save(home, state, {}, {}, {})
                self.assertIsNotNone(warm_cache.load(home, state))
            with mock.patch.dict("os.environ", {"CODEX_HOME": str(home / "codex-b")}):
                self.assertIsNone(warm_cache.load(home, state))

    def test_save_from_memory_reads_nothing_again(self):
        gen = dashboard._SESS_GEN
        now = time.time()
        old = {300: (now, gen, [{"id": "held"}])}
        thread = {"room-one": ((1,), {"items": ["held"]})}
        with mock.patch.object(dashboard, "_SESS_CACHE", old), \
             mock.patch.object(dashboard, "_SESS_SAVED", {300: (now - 9, [{"id": "old"}]), 500: (now - 5, [{"id": "last hub"}])}), \
             mock.patch.object(dashboard, "_WARM_SAVED_SIG", None), \
             mock.patch.object(dashboard, "_load_sessions_uncached") as sessions, \
             mock.patch.object(dashboard, "_TRANSCRIPT_INDEX", (str(dashboard.PROJ_DIR), 0.0, {"s": Path("s.jsonl")})), \
             mock.patch.object(dashboard.threads, "_INDEX", thread), \
             mock.patch.object(dashboard.threads, "build") as build, \
             mock.patch.object(dashboard, "_restart_log"), \
             mock.patch.object(dashboard.warm_cache, "save", return_value=0) as save:
            self.assertTrue(dashboard.save_restart_caches(why="periodic"))
            # Nothing new since: the periodic save writes nothing.
            self.assertFalse(dashboard.save_restart_caches(why="periodic"))
            # A restart saves anyway.
            self.assertTrue(dashboard.save_restart_caches())
        sessions.assert_not_called()
        build.assert_not_called()
        # A list this hub has not read yet is kept on as the last hub saved it.
        self.assertEqual(save.call_args.args[2], {"300": {"at": now, "rows": [{"id": "held"}]},
                                                  "500": {"at": now - 5, "rows": [{"id": "last hub"}]}})
        self.assertEqual(save.call_args.args[3], {"s": Path("s.jsonl")})
        self.assertEqual(save.call_args.args[4]["index"]["room-one"][1]["items"], ["held"])

    def parts_saved(self, cache, **extra):
        with mock.patch.object(dashboard, "_SESS_CACHE", cache),              mock.patch.object(dashboard, "_SESS_SAVED", {}),              mock.patch.object(dashboard, "_WARM_SAVED_SIG", None),              mock.patch.object(dashboard, "_TRANSCRIPT_INDEX", (str(dashboard.PROJ_DIR), 0.0, {})),              mock.patch.object(dashboard.threads, "_INDEX", {}),              mock.patch.object(dashboard, "_restart_log") as log,              mock.patch.object(dashboard.warm_cache, "save", **{"return_value": 0, **extra}) as save:
            ok = dashboard.save_restart_caches()
        return ok, save, log

    def test_a_list_is_saved_although_something_changed_since(self):
        # ED-523: every request that is not a read bumps the count, so hardly a
        # save held a list. It is only ever shown (tests/test_first_lists.py).
        gen, now = dashboard._SESS_GEN, time.time()
        ok, save, _ = self.parts_saved({300: (now, gen, [{"id": "now"}]),
                                        500: (now, gen - 1, [{"id": "before an archive"}])})
        self.assertTrue(ok)
        self.assertEqual(save.call_args.args[2], {"300": {"at": now, "rows": [{"id": "now"}]},
                                                  "500": {"at": now, "rows": [{"id": "before an archive"}]}})

    def test_only_the_two_lists_of_a_start_are_saved_and_none_an_hour_old(self):
        gen, now = dashboard._SESS_GEN, time.time()
        cache = {n: (now, gen, [{"id": str(n)}]) for n in dashboard.SESSIONS_NS}
        _, save, _ = self.parts_saved(cache)
        self.assertEqual(set(save.call_args.args[2]), {"300", "500"})
        cache[500] = (now - dashboard.SAVED_LIST_OLDEST_S, gen, [{"id": "500"}])
        _, save, _ = self.parts_saved(cache)
        self.assertEqual(set(save.call_args.args[2]), {"300"})

    def test_any_error_in_a_save_is_logged_not_raised(self):
        ok, _, log = self.parts_saved({300: (time.time(), dashboard._SESS_GEN, [{"id": "a"}])},
                                      side_effect=RuntimeError("dictionary changed size during iteration"))
        self.assertFalse(ok)
        self.assertIn("dictionary changed size", log.call_args.args[0])

    def test_the_saver_keeps_going_after_an_error(self):
        rounds = []

        def save(**kw):
            rounds.append(1)
            if len(rounds) == 1:
                raise RuntimeError("boom")
            raise SystemExit      # end the loop for the test

        with mock.patch.object(dashboard, "WARM_SAVE_EVERY_S", 0),              mock.patch.object(dashboard.startup, "is_ready", return_value=True),              mock.patch.object(dashboard, "save_restart_caches", side_effect=save):
            with self.assertRaises(SystemExit):
                dashboard._warm_saver()
        self.assertEqual(len(rounds), 2)

    def test_saved_parts_are_copies(self):
        # The save walks them unlocked while the hub changes the originals.
        build = {"items": ["a"]}
        with mock.patch.object(dashboard.threads, "_INDEX", {"room-one": ((1,), build)}),              mock.patch.object(dashboard, "_SESS_CACHE", {}):
            _, _, cache = dashboard._warm_parts()
        build["items"].append("b")
        self.assertEqual(cache["index"]["room-one"][1]["items"], ["a"])

    def test_a_save_with_no_list_overwrites_the_saved_one(self):
        # PO item 2: no older rows left on disk.
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home = Path(td)
            state = home / ".ensemble"
            with mock.patch.dict("os.environ", {"CODEX_HOME": str(home / "codex")}):
                warm_cache.save(home, state, {"300": [{"id": "archived"}]}, {}, {})
                with mock.patch.object(dashboard, "HOME", home), \
                     mock.patch.object(dashboard, "DASHBOARD_DIR", state):
                    ok, _, _ = self.parts_saved({}, side_effect=warm_cache.save)
                self.assertTrue(ok)
                self.assertEqual(warm_cache.load(home, state)["sessions"], {})

    def test_unchanged_periodic_save_copies_no_thread_builds(self):
        # PO item 4: the copies only for a save that is written.
        gen = dashboard._SESS_GEN
        with mock.patch.object(dashboard, "_SESS_CACHE", {300: (time.time(), gen, [{"id": "a"}])}), \
             mock.patch.object(dashboard, "_SESS_SAVED", {}), \
             mock.patch.object(dashboard, "_WARM_SAVED_SIG", None), \
             mock.patch.object(dashboard.threads, "_INDEX", {"room-one": ((1,), {"items": []})}), \
             mock.patch.object(dashboard, "_restart_log"), \
             mock.patch.object(dashboard.warm_cache, "save", return_value=0), \
             mock.patch.object(dashboard, "_warm_threads", wraps=dashboard._warm_threads) as copies:
            self.assertTrue(dashboard.save_restart_caches(why="periodic"))
            self.assertFalse(dashboard.save_restart_caches(why="periodic"))
            self.assertEqual(copies.call_count, 1)
            dashboard.threads._INDEX["room-one"] = ((2,), {"items": ["new"]})
            self.assertTrue(dashboard.save_restart_caches(why="periodic"))
            self.assertEqual(copies.call_count, 2)

    def test_another_shape_is_refused_part_by_part(self):
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td:
            home, state = Path(td), Path(td) / ".ensemble"
            builds = {"index": {"room-one": ((1,), {"items": []})}, "threadSaves": {"room-one": 3}}
            warm_cache.save(home, state, {"300": [{"id": "one"}]}, {"s": home / "s.jsonl"}, builds)
            with mock.patch.object(warm_cache, "THREADS_FORMAT", warm_cache.THREADS_FORMAT + 1):
                got = warm_cache.load(home, state)
                self.assertEqual(got["threads"], {"index": {}, "threadSaves": {"room-one": 3}})
                self.assertEqual(got["sessions"], {"300": [{"id": "one"}]})
            with mock.patch.object(warm_cache, "ROWS_FORMAT", warm_cache.ROWS_FORMAT + 1):
                got = warm_cache.load(home, state)
                self.assertEqual(got["sessions"], {})
                self.assertEqual(set(got["threads"]["index"]), {"room-one"})
                self.assertEqual(got["transcripts"], {"s": home / "s.jsonl"})

    def start_from(self, code_after, sessions=None):
        """A hub's save, then the next hub's load with ``code_after`` running."""
        import points
        import threads
        idx = {"threads": {}, "sig": (1,)}
        with tempfile.TemporaryDirectory(prefix="ensemble-warm-") as td, \
             mock.patch.object(dashboard, "HOME", Path(td)), \
             mock.patch.object(dashboard, "DASHBOARD_DIR", Path(td) / ".ensemble"), \
             mock.patch.object(dashboard, "_SESS_CACHE", {}), mock.patch.object(dashboard, "_SESS_SAVED", {}), \
             mock.patch.object(dashboard, "_TRANSCRIPT_INDEX", ("", 0.0, {})), \
             mock.patch.object(threads, "_INDEX", {}), mock.patch.object(threads, "SAVES", {}), \
             mock.patch.object(threads, "_SAVED", {}) as marked, \
             mock.patch.object(points, "SAVES", {}), mock.patch.object(dashboard, "_restart_log") as log:
            with mock.patch.object(warm_cache, "_code_version", return_value="before"):
                warm_cache.save(dashboard.HOME, dashboard.DASHBOARD_DIR, sessions or {}, {},
                                {"index": {"room-one": ((1,), idx)}, "threadSaves": {}, "pointSaves": {}})
            with mock.patch.object(warm_cache, "_code_version", return_value=code_after):
                dashboard.load_restart_caches()
            self.assertEqual(marked, {"room-one": True}, "an earlier hub's: its newest messages are added")
            return dict(threads._INDEX), dict(dashboard._SESS_SAVED), log.call_args.args[0]

    def test_a_start_with_new_code_shows_the_saved_threads_and_builds_them_again(self):
        # ED-523: 25 starts in a row, each with a merge, read everything anew.
        index, lists, said = self.start_from("after", {"300": {"at": (at := time.time()), "rows": [{"id": "one"}]}})
        self.assertEqual(lists[300], (at, [{"id": "one"}]))
        sig, idx = index["room-one"]
        self.assertNotEqual(sig, (1,), "never taken for current")
        self.assertEqual(idx["sig"], sig, "a page asks again once the new build is there")
        self.assertIn("1 thread builds; made by earlier code", said)

    def test_a_start_with_the_same_code_takes_a_build_as_current(self):
        index, _lists, said = self.start_from("before")
        self.assertEqual(index["room-one"][0], (1,))
        self.assertNotIn("earlier code", said)

    def test_a_start_takes_no_list_an_hour_old_and_no_other_than_the_two(self):
        now = time.time()
        saved = {"300": {"at": now - dashboard.SAVED_LIST_OLDEST_S, "rows": []}, "500": {"at": now, "rows": []},
                 "200": {"at": now, "rows": []}}
        self.assertEqual(self.start_from("before", saved)[1], {500: (now, [])})

    def test_a_bad_cache_never_stops_the_start(self):
        # PO item 3: a .py locked while the code hash is read, or anything
        # else the load raises, is logged and the hub reads the files.
        with mock.patch.object(warm_cache, "_CODE_VERSION", ""), \
             mock.patch.object(Path, "read_bytes", side_effect=PermissionError("locked")), \
             mock.patch.object(warm_cache.durable, "read_json", return_value={"format": warm_cache.FORMAT,
                               "codexHome": str(warm_cache._codex_home(Path.home()))}):
            self.assertIsNone(warm_cache.load(Path.home(), Path("unused")))
        with mock.patch.object(dashboard.warm_cache, "load", side_effect=RuntimeError("bad cache")), \
             mock.patch.object(dashboard, "_restart_log") as log:
            dashboard.load_restart_caches()
        self.assertIn("bad cache", log.call_args.args[0])

    def test_signature_leaves_out_what_changes_by_itself(self):
        row = {"id": "a", "label": "x", "idleSeconds": 5, "isLive": True, "status": "busy", "pid": 1}

        def sig(at=0, **changed):
            return dashboard._warm_sig({"300": {"at": at, "rows": [{**row, **changed}]}}, {}, {"index": {}})
        self.assertEqual(sig(idleSeconds=300, isLive=False, status="idle", pid=None), sig())
        self.assertNotEqual(sig(label="y"), sig())
        # An unchanged list read again: written each half hour, or its time on
        # the disk would fall an hour behind and the next start refuse it.
        self.assertEqual(sig(at=1700), sig())
        self.assertNotEqual(sig(at=1800), sig())


if __name__ == "__main__":
    unittest.main()

"""#491 (P547 step 6): the database beside the hub's files. Files to database to
files gives the same bytes; every save reaches it; a failure of it stops it and
never a save; the check finds a difference; and the way back works."""
import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import chat_store
import dashboard
import experimental
import po_messages
import state_db
import test_experimental
import test_preflight_read_only
from test_preflight_read_only import ROOT
from test_project_settings import Hub

chatroom = dashboard.chatroom
ROOM = "room-0000000a"


def until(what, secs=10.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return bool(what())


def ledger(*points, indent=1, **more) -> str:
    return json.dumps({"n": len(points), "points": list(points), **more}, indent=indent)


def files_of(state: Path) -> dict:
    return {p: (state / p).read_bytes() for p in state_db.scan(state)}


class Folder(unittest.TestCase):
    """A state folder of its own, and the module switched off again after."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "state"
        self.dir.mkdir()
        self.told = []
        self.addCleanup(state_db.stop)
        for name, value in (("_NEXT_CHECK", 0.0), ("MERGE_S", 0.0)):
            p = mock.patch.object(state_db, name, value)
            p.start()
            self.addCleanup(p.stop)

    def put(self, path: str, text) -> Path:
        p = self.dir / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return p

    def fill(self):
        """A bit of everything, odd files too."""
        line = json.dumps({"id": "m1", "ts": 1.5, "from": "claude", "to": "all", "kind": "chat", "text": "é \U0001f600"},
                          ensure_ascii=False)
        self.put(f"rooms/{ROOM}.json", json.dumps({"id": ROOM, "no": 7, "title": "One", "messageLog": 2,
                                                   "projectId": "p1", "priority": 2, "createdAt": 1.0}))
        self.put(f"rooms/messages/{ROOM}.jsonl", f"{line}\n" * 3)
        self.put("rooms/room-0000000b.json", json.dumps({"id": "room-0000000b", "title": "Old",
                                                         "messages": [{"id": "a", "text": "in the room file"}]}, indent=2))
        self.put("rooms/room-0000000c.json", "{not json")
        self.put("rooms/room-0000000d.json", b"{\"title\": \"\xff\"}")
        self.put("rooms/messages/room-0000000d.jsonl", f"{line}\n{line[:9]}")
        self.put("rooms/messages/room-0000000e.jsonl", b"\xff\n")
        self.put("rooms/messages/room-0000000f.jsonl", "")
        self.put(f"points/{ROOM}.json", ledger({"id": "P1", "n": 1, "state": "open", "text": "a\n }, b"},
                                              {"id": "P2", "n": 2, "state": "closed", "x": {"y": [{}]}}, last=[1]))
        self.put("points/room-0000000b.json", ledger({"id": "P1"}, indent=2))
        self.put("points/room-0000000c.json", ledger({"id": "P1"}, indent=1).replace("\n", "\r\n"))
        self.put("points/room-0000000d.json", ledger({"id": "P1"}, indent=None))
        self.put("points/room-0000000e.json", ledger())
        self.put(f"threads/{ROOM}.json", '{"threads": "\\ud800"}')
        self.put(f"sends/{ROOM}.json", "[]\n")
        self.put("po_messages.json", '{"queue": []}')
        self.put("ask-repeats-since", "1700000000.5")
        self.put("projects.json", json.dumps([{"id": "p1", "name": "One", "path": "/x"}, "odd"], indent=2))
        self.put("boards.json", '{"p1": {}}')
        self.put("closed_projects.json", '{"p2": {"path": "/y"}}')
        self.put("settings.json", "{}")                 # not held
        self.put(f"rooms/{ROOM}.json.tmp", "{}")
        self.put("points/notes.json", "{}")

    def on(self, **kw) -> "state_db.Writer":
        state_db.switch(True, self.dir, self.told.append, **kw)
        self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready or self.status().get("stopped")))
        w = state_db._WRITER
        if w:
            self.assertTrue(w.flush())
        self.told[:] = [t for t in self.told if not t.startswith("All past history")]    # TheImport has it
        return w

    def status(self) -> dict:
        return state_db.read_status(self.dir)

    def db(self) -> Path:
        return self.dir / state_db.DB_NAME

    def sql(self, text: str, *args):
        """A change made behind the hub's back, or a look."""
        c = sqlite3.connect(self.db(), timeout=5)
        try:
            got = c.execute(text, args).fetchall()
            c.commit()
            return got
        finally:
            c.close()

    def check(self) -> dict:
        w = state_db._WRITER
        self.assertTrue(state_db.check_now())
        self.assertTrue(w.flush())
        return self.status()["lastCheck"]


class InOneStep(unittest.TestCase):
    """Rows handed over as one value (ED-535), as they were one by one."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE t(a TEXT, b, c BLOB)")

    def test_odd_values_come_through(self):
        texts = ["", "nul \0 in it", "\U0001f600 \u2028\u2029 \x7f \x01", 'a "quote" \\ and\r\nlines', "[1,2]", "null", None]
        numbers = [0, -1, 2 ** 63 - 1, -2 ** 63, 1798537384809293123, "text", None]
        self.conn.executemany("INSERT INTO t VALUES(?,?,?)",
                              [(a, b, bytes([0, 255, n])) for n, (a, b) in enumerate(zip(texts, numbers))])
        self.assertEqual([(a, b, bytes.fromhex(c)) for a, b, c in state_db.in_one_step(self.conn, "a, b, hex(c)", "FROM t")],
                         self.conn.execute("SELECT a, b, c FROM t").fetchall())

    def test_order_arguments_and_nothing_found(self):
        self.conn.executemany("INSERT INTO t VALUES(?,?,NULL)", [(str(n % 2), (n * 7919) % 3001) for n in range(3000)])
        for order in ("b", "b DESC", "a, b"):
            rest = f"FROM t WHERE a>=? ORDER BY {order}"
            self.assertEqual([tuple(r) for r in state_db.in_one_step(self.conn, "a, b", rest, ("0",))],
                             self.conn.execute(f"SELECT a, b {rest}", ("0",)).fetchall())
        self.assertEqual(state_db.in_one_step(self.conn, "a", "FROM t WHERE a=?", ("none",)), [])

    def test_a_chat_s_rows_come_in_pieces_and_in_order(self):
        """ED-535: a whole chat as one value kept every thread out for 0.12 s."""
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE messages(chat TEXT, seq INTEGER, body TEXT, PRIMARY KEY(chat, seq))")
        odd = ["", '"', "\\", "a\nb\u2028c", "\U0001f600 \u00e9", "\x00after", "\x7f\x01", '{"a": [1, null]}']
        n = state_db.PIECE
        for chat, seqs in {"long": range(2 * n + 7), "edge": range(n), "gaps": [0, 3, n - 1, n, 5 * n + 1, 9 * n],
                           "late": [7 * n + 3]}.items():
            conn.executemany("INSERT INTO messages VALUES(?,?,?)",
                             [(chat, q, f"{odd[q % len(odd)]}{q}{odd[q % 3]}") for q in reversed(list(seqs))])
        for chat in ("long", "edge", "gaps", "late", "none"):
            by_row = [b for b, in conn.execute("SELECT body FROM messages WHERE chat=? ORDER BY seq", (chat,))]
            self.assertEqual(state_db.bodies(conn, "messages", chat), by_row, chat)


class RoundTrip(Folder):
    def test_every_byte_comes_back(self):
        self.fill()
        got = state_db.roundtrip(self.dir)
        self.assertEqual(got["wrong"], [])
        self.assertEqual(got["files"], len(state_db.scan(self.dir)))
        # Only what no row of text can hold is kept as it is.
        self.assertEqual(sorted(got["keptAsBytes"]), [
            "rooms/messages/room-0000000d.jsonl", "rooms/messages/room-0000000e.jsonl", "rooms/room-0000000d.json"])

    def test_what_is_held(self):
        self.fill()
        held = state_db.scan(self.dir)
        for path in ("settings.json", f"rooms/{ROOM}.json.tmp", "points/notes.json"):
            self.assertNotIn(path, held)
        self.assertEqual({state_db.area_of(p)[0] for p in held}, set(state_db.FILES))
        for path in ("rooms/../x.json", "rooms/room-a.b.json", "rooms/room-a/b.json", "x"):
            self.assertIsNone(state_db.area_of(path), path)

    def test_the_rows_can_be_asked(self):
        self.fill()
        self.on()
        self.assertEqual(self.sql("SELECT project, no, title, priority FROM chats WHERE id=?", ROOM), [("p1", 7, "One", 2)])
        self.assertEqual(self.sql("SELECT count(*), min(sender) FROM messages WHERE chat=?", ROOM), [(3, "claude")])
        self.assertEqual(self.sql("SELECT id FROM messages WHERE chat='room-0000000b'"), [("a",)])
        self.assertEqual(self.sql("SELECT id, state FROM points WHERE chat=? ORDER BY seq", ROOM),
                         [("P1", "open"), ("P2", "closed")])
        self.assertEqual(self.sql("SELECT id FROM points WHERE chat='room-0000000d'"), [("P1",)])
        self.assertEqual(self.sql("SELECT id, path FROM projects WHERE seq=0"), [("p1", "/x")])

    def test_a_wrong_byte_is_found(self):
        self.fill()
        real = state_db.Store.content
        with mock.patch.object(state_db.Store, "content", lambda s, p: real(s, p) + b" " * (p == "boards.json")):
            self.assertEqual(state_db.roundtrip(self.dir)["wrong"], ["boards.json: other bytes"])


class EverySaveReachesIt(unittest.TestCase):
    """The hub's own saves, through a running writer."""

    def setUp(self):
        self.dir = Path(chatroom.ROOMS_DIR).parent
        self.addCleanup(self._clear)
        self._clear()
        self.w = state_db.Writer(self.dir)
        p = mock.patch.object(state_db, "_WRITER", self.w)
        p.start()
        self.addCleanup(p.stop)
        self.w.thread.start()
        self.addCleanup(self.w.close)
        self.room = chatroom.create_room("Db", [{"identity": "claude", "agent": "claude"}])
        self.rid = self.room["id"]
        self.addCleanup(chatroom.delete_room, self.rid)
        self.assertTrue(until(lambda: self.w.ready))
        self.same()

    def _clear(self):
        for end in ("", "-wal", "-shm"):
            (self.dir / (state_db.DB_NAME + end)).unlink(missing_ok=True)
        (self.dir / state_db.STATUS_NAME).unlink(missing_ok=True)

    def same(self):
        """The database gives back what the disk holds, with nobody re-reading it."""
        self.assertTrue(self.w.flush())
        self.assertIs(state_db._WRITER, self.w, state_db.read_status(self.dir))
        s = state_db.Store(self.dir / state_db.DB_NAME, read_only=True)
        try:
            self.assertEqual({p: s.content(p) for p in s.held()}, files_of(self.dir))
            self.assertEqual({p: s.columns_differ(p) for p in s.held() if s.columns_differ(p)}, {})
        finally:
            s.close()

    def test_messages_and_room_fields(self):
        for i in range(5):
            chatroom.post_message(self.rid, "user", "claude", f"hello {i}")
        self.same()
        chatroom.patch_room(self.rid, title="Another")
        self.same()
        # An earlier message changed: the log is written again.
        def edit(room):
            room["messages"][1]["text"] = "longer than it was, and changed in place"
        chatroom.change_room(self.rid, edit)
        self.same()

    def test_a_room_file_that_fails_takes_the_log_back(self):
        chatroom.post_message(self.rid, "user", "claude", "one")
        self.w.flush()
        real = chatroom._replace

        def fails(tmp, path):
            if path.name == f"{self.rid}.json":
                raise OSError("disk full")
            return real(tmp, path)
        for text in ("two", "longer than two"):
            with mock.patch.object(chatroom, "_replace", fails), self.assertRaises(OSError):
                chatroom.post_message(self.rid, "user", "claude", text)
            self.same()
        chatroom.post_message(self.rid, "user", "claude", "2!!")
        self.same()

    def test_an_append_cut_off_is_taken_back_here_too(self):
        chatroom.post_message(self.rid, "user", "claude", "one")
        self.w.flush()

        def half(path, _messages):
            with open(path, "a") as f:
                f.write('{"id": "ha')
            state_db.note("chat", self.rid)         # read just then, for another save
            self.w.flush()
            raise OSError("disk full")
        with mock.patch.object(chatroom, "_append_lines", half), self.assertRaises(OSError):
            chatroom.post_message(self.rid, "user", "claude", "two")
        self.same()

    def test_the_records_beside_it(self):
        for area in ("points", "threads", "sends"):
            p = self.dir / area / f"{self.rid}.json"
            self.addCleanup(p.unlink, missing_ok=True)
            for rec in ({"points": [{"id": "P1"}]}, {"points": [{"id": "P1", "state": "open"}, {"id": "P2"}]}):
                chat_store.save(area, self.rid, p, rec, text=json.dumps(rec, indent=1))
                self.same()
            p.unlink()
            chat_store.saved(area, self.rid, None)
            self.same()

    def test_projects_boards_and_the_po_queue(self):
        was = dashboard.load_projects()
        self.addCleanup(dashboard.save_projects, was)
        dashboard.save_projects([*was, {"id": "p-db", "name": "Db", "path": "/x"}])
        self.same()
        with dashboard.digest.board._LOCK:
            dashboard.digest.board._save(dashboard.digest.board._load())
        self.same()
        with po_messages._LOCK:
            po_messages._save(po_messages._load())
        self.same()

    def test_a_deleted_room(self):
        gone = chatroom.create_room("Gone", [{"identity": "claude", "agent": "claude"}])["id"]
        chatroom.post_message(gone, "user", "claude", "x")
        self.same()
        chatroom.delete_room(gone)
        self.same()

    def test_many_at_once(self):
        def post(n):
            for i in range(15):
                chatroom.post_message(self.rid, "user", "claude", f"{n}.{i}")
        ts = [threading.Thread(target=post, args=(n,)) for n in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.same()


class AFailure(Folder):
    def test_it_stops_the_writing_and_never_a_save(self):
        self.fill()
        self.on()
        with mock.patch.object(state_db.Store, "take", side_effect=sqlite3.OperationalError("disk I/O error")):
            state_db.note("boards")
            self.assertTrue(until(lambda: state_db._WRITER is None and self.told))
        self.assertIn("disk I/O error", self.told[0])
        self.assertIn("disk I/O error", self.status()["stopped"]["reason"])
        state_db.note("boards")                 # a save after it: nothing happens
        self.assertEqual(state_db.health(self.dir)["state"], "stopped")
        self.assertFalse(state_db.may_read())
        self.assertFalse(state_db.check_now())
        self.assertEqual(len(self.told), 1)

    def test_note_never_raises(self):
        w = self.on()
        with mock.patch.object(w, "note", side_effect=RuntimeError("no memory")):
            state_db.note("boards")
        self.assertIsNone(state_db._WRITER)
        self.assertTrue(until(lambda: self.told))

    def test_a_note_does_not_wait_for_the_database(self):
        w = self.on()
        held = sqlite3.connect(self.db(), isolation_level=None)
        self.addCleanup(held.close)
        held.execute("BEGIN IMMEDIATE")
        self.put("boards.json", "{}")
        state_db.note("boards")
        until(lambda: w.busy)
        t = time.monotonic()
        for _ in range(100):
            state_db.note("boards")
        self.assertLess(time.monotonic() - t, 0.5)
        held.execute("ROLLBACK")
        self.assertTrue(w.flush())
        self.assertIs(state_db._WRITER, w)

    def test_the_status_says_when_the_po_was_told(self):
        for answer in (True, False):
            with self.subTest(told=answer):
                state_db.switch(True, self.dir, lambda text: self.told.append(text) or answer, by_person=True)
                self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
                n = len(self.told)
                state_db._stopped(state_db._WRITER, "planted")
                self.assertTrue(until(lambda: len(self.told) > n))
                self.assertEqual(until(lambda: self.status()["stopped"].get("told"), 5 if answer else 0.3), answer)

    def test_a_stop_the_disk_cannot_take_is_still_known(self):
        full = OSError(28, "No space left on device")
        for lost in (False, True):
            with self.subTest(lost=lost):
                state_db.switch(True, self.dir, lambda text: self.told.append(text) or True, by_person=True)
                self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
                self.check()                                        # so cleanSince is in the file
                with mock.patch.object(state_db.durable, "write_text", side_effect=full):
                    state_db._stopped(state_db._WRITER, "disk full", lost=lost)
                    self.assertTrue(until(lambda: state_db.health(self.dir)["stopped"].get("told")))
                    got = state_db.health(self.dir)
                    self.assertEqual((got["state"], got["stopped"]["reason"], got["stopped"].get("lost", False)),
                                     ("stopped", "disk full", lost))
                    self.assertFalse(got["mayRead"])
                    self.assertNotIn("cleanSince", got)
                    self.assertIn("No space left", state_db.start_again(self.dir))      # still full: said, still stopped
                    self.assertEqual(state_db.health(self.dir)["state"], "stopped")
                    state_db.switch(True, self.dir)                 # not by a person: stays stopped
                    self.assertIsNone(state_db._WRITER)
                self.assertNotIn("stopped", self.status())
                real, words = state_db.Writer, []
                with mock.patch.object(state_db, "Writer", lambda d, t, right: words.append(right) or real(d, t, right)):
                    self.assertEqual(state_db.start_again(self.dir), "")
                    self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
                self.assertEqual(words, [lost])                     # the person's word is carried
                self.assertFalse(state_db.may_read())               # the old check says nothing now
                self.assertNotIn("stopped", state_db.health(self.dir))
                state_db.stop()
        self.on()
        with mock.patch.object(state_db.durable, "write_text", side_effect=full):
            state_db._stopped(state_db._WRITER, "disk full")
        state_db.switch(False, self.dir)
        self.assertEqual(state_db.health(self.dir)["state"], "off")

    def test_the_mark_goes_on_the_stop_it_was_about(self):
        state_db.update_status(self.dir, stopped={"at": 2.0, "reason": "a later one"})
        state_db._mark_told(self.dir, "stopped", 1.0)
        state_db._mark_told(self.dir, "lastCheck", 1.0)             # none yet
        self.assertEqual(self.status()["stopped"], {"at": 2.0, "reason": "a later one"})

    def test_stopped_lasts_over_a_restart_until_a_person_starts_it(self):
        self.on()
        state_db._stopped(state_db._WRITER, "planted")
        state_db.stop()
        state_db.switch(True, self.dir)
        self.assertIsNone(state_db._WRITER)
        self.assertIsNone(state_db._COPYING)
        self.assertIsNotNone(self.on(by_person=True))
        self.assertNotIn("stopped", self.status())

    def test_start_again_puts_a_damaged_database_aside(self):
        self.fill()
        w = self.on()
        self.assertEqual(state_db.start_again(self.dir), "It is writing already.")
        state_db._stopped(w, "planted")
        w.thread.join(5)
        for end in ("-wal", "-shm"):
            self.db().with_name(self.db().name + end).unlink(missing_ok=True)
        self.db().write_bytes(b"not a database" * 500)
        self.assertEqual(state_db.start_again(self.dir, self.told.append), "")
        self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
        self.assertEqual(len(list(self.dir.glob("*.damaged-*"))), 1)
        self.assertEqual(self.check()["differences"], 0)

    def test_a_newer_database_is_left_alone(self):
        self.on()
        state_db.stop()
        self.sql(f"PRAGMA user_version={len(state_db.MIGRATIONS) + 1}")
        was = self.db().read_bytes()
        self.assertIsNone(self.on())
        self.assertIn("version", self.status()["stopped"]["reason"])
        self.assertIn("version", state_db.start_again(self.dir))
        self.assertEqual(self.db().read_bytes(), was)

    def test_a_file_held_open_is_read_later(self):
        self.on()
        self.put("boards.json", "{}")
        real, n = state_db._read, []

        def busy(p, start=0):
            n.append(p)
            if len(n) < 3:
                raise PermissionError("in use")
            return real(p, start)
        with mock.patch.object(state_db, "_read", busy):
            state_db.note("boards")
            self.assertTrue(state_db._WRITER.flush())
        self.assertEqual(self.sql("SELECT body FROM records WHERE path='boards.json'"), [("{}",)])


class SwitchAndStart(Folder):
    def test_a_full_copy_first_and_once(self):
        self.fill()
        self.put("cache/turns.sqlite3", b"")
        self.on()
        copy = Path(self.status()["copy"]["path"])
        with tarfile.open(copy) as tar:
            names = {m.name for m in tar}
        self.assertLessEqual(set(state_db.scan(self.dir)) | {"settings.json", state_db.TURNS}, names)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.db().stat().st_mode), 0o600)
        state_db.stop()
        self.on()
        self.assertEqual(len(list(copy.parent.iterdir())), 1)

    def test_no_copy_no_writing(self):
        with mock.patch.object(state_db, "full_copy", side_effect=RuntimeError("not enough free space")):
            state_db.switch(True, self.dir, self.told.append)
            self.assertTrue(until(lambda: self.told))
        self.assertIsNone(state_db._WRITER)
        self.assertFalse(self.db().exists())
        self.assertIn("free space", self.status()["stopped"]["reason"])

    def test_the_newest_three_copies_stay(self):
        self.fill()
        others = [self.put(f"backups/{n}", "x") for n in
                  ("before-database-20200101-000000.tar.gz.old", "before-rebuild-20200101-000000.tar.gz", "daily.tar.gz")]
        old = [self.put(f"backups/before-database-2020010{i}-000000.tar.gz", "x") for i in range(1, 6)]
        with mock.patch.object(state_db.tarfile, "open", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                state_db.full_copy(self.dir)
        self.assertTrue(all(p.exists() for p in old))   # none goes before the new one is whole
        state_db.full_copy(self.dir, self.dir / "backups" / "mine.tar.gz")
        self.assertTrue(all(p.exists() for p in old))
        new = state_db.full_copy(self.dir)
        self.assertEqual({*(self.dir / "backups").iterdir()},
                         {new, *old[-2:], *others, self.dir / "backups" / "mine.tar.gz"})

    def test_what_a_stopped_copy_left_is_cleared(self):
        self.fill()
        name = "backups/before-database-20200101-000000.tar.gz"
        left = [self.put(name + end, "x") for end in (".part", ".turns", ".turns-journal")]
        left.append(self.put("backups/before-database-20200102-000000.tar.gz.turns", "x"))
        others = [self.put(f"backups/{n}", "x") for n in ("a.part", "daily.tar.gz.part", "before-database.part", "x.turns")]
        others.append(self.put(name + ".part.d/keep", "x"))
        new = state_db.full_copy(self.dir)
        self.assertEqual([p for p in left if p.exists()], [])
        self.assertTrue(new.exists() and all(p.exists() for p in others))

    @unittest.skipIf(os.name != "posix", "Windows removes no open file")
    def test_a_copy_being_made_is_not_cleared(self):
        self.fill()
        seen = []
        opened = tarfile.open

        def second(*a, **kw):                           # both while it is written and while it is read back
            state_db._clear_left_over(self.dir / "backups")
            seen.append(len(list((self.dir / "backups").glob("*.part"))))
            return opened(*a, **kw)
        with mock.patch.object(state_db.tarfile, "open", second):
            made = state_db.full_copy(self.dir)
        self.assertEqual(seen, [1, 1])
        self.assertTrue(made.exists())

    def test_switched_off_during_the_copy(self):
        go, real = threading.Event(), state_db.full_copy

        def slow(*a):
            go.wait(10)
            return real(*a)
        with mock.patch.object(state_db, "full_copy", slow):
            state_db.switch(True, self.dir)
            self.assertEqual(state_db.health(self.dir)["state"], "copying")
            state_db.switch(False, self.dir)
            go.set()
            for t in threading.enumerate():
                if t.name == "state-database-start":
                    t.join(10)
        self.assertIsNone(state_db._WRITER)
        self.assertFalse(self.db().exists())
        self.assertEqual(state_db.health(self.dir), {"state": "off"})

    def test_a_start_reads_what_changed_meanwhile(self):
        self.fill()
        self.on()
        state_db.stop()
        with open(self.dir / f"rooms/messages/{ROOM}.jsonl", "a") as f:
            f.write('{"id": "late"}\n')
        self.put("boards.json", '{"new": 1}')
        self.put("rooms/room-00000010.json", "{}")
        (self.dir / "po_messages.json").unlink()
        self.on()
        self.assertEqual(self.status()["catchUp"]["files"], 4)
        self.assertEqual(self.check()["differences"], 0)

    def test_the_copy_follows_links_and_takes_the_token(self):
        self.fill()
        self.put("access-token.txt", "secret")
        away = self.dir.parent / "away"
        (self.dir / "points").rename(away)
        os.symlink(away, self.dir / "points")
        os.symlink(self.dir, away / "round")            # a link around itself ends
        with tarfile.open(state_db.full_copy(self.dir)) as tar:
            names = {m.name for m in tar}
        self.assertLessEqual(set(state_db.scan(self.dir)) | {"access-token.txt"}, names)
        self.assertIn(f"points/{ROOM}.json", names)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "file modes")
    def test_a_folder_that_cannot_be_read_fails_the_copy(self):
        self.put("attachments/a.json", "{}")
        (self.dir / "attachments").chmod(0)
        self.addCleanup((self.dir / "attachments").chmod, 0o700)
        with self.assertRaises(PermissionError):
            state_db.full_copy(self.dir)
        self.assertEqual(list((self.dir / "backups").iterdir()), [])

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "file modes")
    def test_a_folder_whose_files_cannot_be_opened_fails_the_copy(self):
        self.put("attachments/a.json", "{}")
        (self.dir / "attachments").chmod(0o400)         # its names can be listed
        self.addCleanup((self.dir / "attachments").chmod, 0o700)
        with self.assertRaises(PermissionError):
            state_db.full_copy(self.dir)

    @unittest.skipIf(os.name != "posix", "links")
    def test_a_link_to_nothing_fails_the_copy(self):
        self.fill()
        for link in ("attachments", "points/a.json"):
            os.symlink(self.dir.parent / "nowhere", self.dir / link)
            with self.assertRaisesRegex(RuntimeError, f"{link} is a link to something"):
                state_db.full_copy(self.dir)
            (self.dir / link).unlink()
        os.symlink(self.dir.parent / "nowhere", self.dir / "logs")      # not in the copy anyway
        state_db.full_copy(self.dir)

    def test_a_held_file_left_out_fails_the_copy(self):
        self.fill()
        with mock.patch.object(state_db, "_copied", lambda d: [d / "projects.json"]):
            with self.assertRaisesRegex(RuntimeError, "not in the archive"):
                state_db.full_copy(self.dir)

    def test_a_new_writer_waits_for_the_one_before(self):
        self.fill()
        w, go, inside = self.on(), threading.Event(), threading.Event()
        self.addCleanup(go.set)
        w.store.damage = lambda: (inside.set(), go.wait(20)) and ""
        state_db.check_now()
        self.assertTrue(inside.wait(5))
        with mock.patch.object(state_db.Writer, "flush", lambda *a: False), \
                mock.patch.object(w.thread, "join", lambda *a: None):
            state_db.switch(False, self.dir)
        state_db.switch(True, self.dir)
        self.assertTrue(until(lambda: state_db._WRITER))
        time.sleep(0.2)
        self.assertTrue(w.thread.is_alive())
        self.assertIsNone(state_db._WRITER.store)
        go.set()
        self.assertTrue(until(lambda: state_db._WRITER.ready))
        self.assertFalse(w.thread.is_alive())

    def test_the_spare_port_hub_writes_nothing(self):
        with mock.patch.dict(os.environ, {"ENSEMBLE_PTY_PREFLIGHT": "1"}):
            state_db.switch(True, self.dir)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_never_on_leaves_no_file(self):
        state_db.switch(False, self.dir)
        state_db.maybe_tick()
        self.assertEqual(list(self.dir.iterdir()), [])


class LostFiles(Folder):
    """The database does not follow files that look lost (review 1)."""

    def lose(self, what):
        self.fill()
        for i in range(4):
            self.put(f"sends/room-000001{i:02d}.json", "[1]")
        self.on()
        state_db.stop()
        want = files_of(self.dir)
        what()
        self.assertIsNone(self.on())
        self.assertTrue(self.status()["stopped"]["lost"])
        self.assertTrue(until(lambda: self.told))
        self.assertIn("rebuild --to", self.told[0])
        state_db.rebuild(self.db(), self.dir.parent / "back")
        self.assertEqual(files_of(self.dir.parent / "back"), want)

    def test_a_folder_gone(self):
        self.lose(lambda: shutil.rmtree(self.dir / "sends"))
        self.assertIsNone(self.on())                    # a restart
        self.assertIsNone(self.on(by_person=True))      # the setting again is no word about the files
        self.assertEqual(state_db.start_again(self.dir), "")
        self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
        self.assertEqual(self.check()["differences"], 0)

    def test_the_word_is_about_one_loss(self):
        self.lose(lambda: shutil.rmtree(self.dir / "sends"))
        self.assertEqual(state_db.start_again(self.dir), "")
        self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
        self.assertIsNone(self.status().get("stopped"))
        want = files_of(self.dir)
        self.put("projects.json", "")
        shutil.rmtree(self.dir / "points")
        real = state_db.compare                         # six files that differ, each looked at six times
        with mock.patch.object(state_db, "compare", lambda *a: real(*a, wait=0)), \
                mock.patch.object(state_db.Writer, "_rest", lambda *a: None):
            state_db.check_now()
            self.assertTrue(until(lambda: self.status().get("stopped")))
        self.assertTrue(self.status()["stopped"]["lost"])
        state_db.rebuild(self.db(), self.dir.parent / "back2")
        self.assertEqual(files_of(self.dir.parent / "back2"), want)

    def test_the_projects_empty(self):
        self.lose(lambda: self.put("projects.json", ""))

    def test_the_projects_an_empty_list(self):
        self.lose(lambda: self.put("projects.json", "[]"))

    def test_the_boards_gone(self):
        self.lose(lambda: (self.dir / "boards.json").unlink())

    def test_a_room_cut(self):
        self.lose(lambda: self.put(f"rooms/{ROOM}.json", '{"id": "ro'))

    def test_a_log_of_zeros(self):
        self.lose(lambda: self.put(f"rooms/messages/{ROOM}.jsonl", b"\0" * 40))

    def test_many_gone(self):
        with mock.patch.object(state_db, "LOST_FILES", 2):
            self.lose(lambda: [(self.dir / f"{d}/{ROOM}.json").unlink() for d in ("points", "threads", "sends")])

    def test_a_deleted_task_is_followed(self):
        self.fill()
        self.on()
        state_db.stop()
        for p in (f"rooms/{ROOM}.json", f"rooms/messages/{ROOM}.jsonl", f"points/{ROOM}.json",
                  f"threads/{ROOM}.json", f"sends/{ROOM}.json"):
            (self.dir / p).unlink()
        self.assertTrue(self.on())
        self.assertEqual(self.check()["differences"], 0)

    def test_the_check_does_not_follow_them_either(self):
        self.fill()
        self.on()
        self.put("projects.json", "")
        state_db.check_now()
        self.assertTrue(until(lambda: self.status().get("stopped")))
        self.assertTrue(self.status()["stopped"]["lost"])
        self.assertEqual(self.status()["lastCheck"]["differences"], 1)


class TheImport(Folder):
    """All past history, once (#492)."""

    def start(self):
        state_db.switch(True, self.dir, self.told.append)
        self.assertTrue(until(lambda: state_db._WRITER or self.status().get("stopped")))

    def finish(self) -> dict:
        self.start()
        self.assertTrue(until(lambda: (self.status().get("import") or {}).get("checked")))
        self.assertTrue(state_db._WRITER.flush())
        return self.status()

    def many(self, n=100):
        for i in range(n):
            self.put(f"rooms/room-{i:08x}.json", json.dumps({"id": f"room-{i:08x}", "title": str(i)}))

    def cut_off(self, batches: int):
        """The hub ends without a word after so many batches."""
        real, done = state_db.Writer._take, []

        def take(w, items):
            if len(done) == batches:
                w.closing = True
                return
            real(w, items)
            done.append(len(items))
        with mock.patch.object(state_db.Writer, "_take", take):
            self.start()
            thread = state_db._WRITER.thread
            thread.join(10)
        state_db.stop()

    def test_it_is_compared_at_once_and_the_po_is_told(self):
        self.fill()
        self.assertFalse(state_db.may_read())
        st = self.finish()
        self.assertEqual((st["import"]["files"], st["import"]["runs"]), (len(state_db.scan(self.dir)), 1))
        self.assertEqual((st["lastCheck"]["differences"], st["lastCheck"]["notCompared"]), (0, 0))
        self.assertTrue(state_db.may_read())
        self.assertEqual(len(self.told), 1)
        self.assertIn(st["copy"]["path"], self.told[0])
        self.assertIn("no differences", self.told[0])
        state_db.stop()
        self.assertEqual(self.finish()["import"], st["import"])     # once
        self.assertEqual(len(self.told), 1)

    def test_it_goes_on_where_it_was_cut_off(self):
        self.many()
        self.cut_off(2)
        self.assertNotIn("finished", self.status()["import"])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM files"), [(40,)])
        copy, taken, real = self.status()["copy"], [], state_db.Store.take

        def take(store, state_dir, path, whole=True):
            taken.append(path)
            return real(store, state_dir, path, whole)
        with mock.patch.object(state_db.Store, "take", take):
            st = self.finish()
        self.assertEqual((len(taken), st["import"]["runs"], st["copy"]), (60, 2, copy))
        self.assertEqual(st["lastCheck"]["same"], 100)
        self.assertIn("100 files", self.told[0])

    def test_how_far_it_is(self):
        self.many()
        self.cut_off(1)
        going, wait = threading.Event(), threading.Event()
        real = state_db.Writer._take

        def take(w, items):
            going.set()
            wait.wait(10)
            real(w, items)
        with mock.patch.object(state_db.Writer, "_take", take):
            self.start()
            self.assertTrue(going.wait(10))
            got = state_db.health(self.dir)
            self.assertEqual((got["state"], got["import"]["done"], got["import"]["files"]), ("filling", 20, 100))
            self.assertFalse(got["mayRead"])
            wait.set()
            self.assertTrue(until(lambda: (self.status()["import"]).get("checked")))

    def test_ended_before_the_comparison_it_is_compared_at_the_next_start(self):
        self.fill()
        with mock.patch.object(state_db.Writer, "_check", lambda w: None):
            self.start()
            self.assertTrue(until(lambda: self.status().get("import", {}).get("finished")))
            state_db.stop()
        self.assertEqual(self.told, [])
        self.assertIn("lastCheck", self.finish())
        self.assertEqual(len(self.told), 1)

    def test_a_difference_keeps_the_hub_on_its_files(self):
        self.fill()
        real = state_db.Writer._import_seconds

        def spoil(w, imp, since):
            w.store.conn.execute("UPDATE records SET body='{}' WHERE path='boards.json'")
            real(w, imp, since)
        with mock.patch.object(state_db.Writer, "_import_seconds", spoil):
            st = self.finish()
        self.assertEqual(st["lastCheck"]["differences"], 1)
        self.assertFalse(state_db.may_read())
        self.assertEqual(len(self.told), 1)
        self.assertIn("1 difference ", self.told[0])
        self.assertIn(st["copy"]["path"], self.told[0])

    def test_no_room_no_import(self):
        self.fill()
        usage = mock.Mock(free=2 ** 30)
        with mock.patch.object(state_db.shutil, "disk_usage", return_value=usage):
            self.start()
            self.assertTrue(until(lambda: self.told))
        self.assertIn("not enough free space to copy the past history in", self.told[0])
        self.assertFalse(self.db().exists())
        self.assertFalse((self.dir / "backups").exists())
        self.assertEqual(state_db.start_again(self.dir, self.told.append), "")
        self.assertTrue(until(lambda: (self.status().get("import") or {}).get("checked")))

    def test_no_import_goes_on_without_its_full_copy(self):
        self.many()
        self.cut_off(1)
        old = Path(self.status()["copy"]["path"])
        old.unlink()
        self.assertTrue(Path(self.finish()["copy"]["path"]).is_file())

    def test_a_hub_already_filled_by_step_6_is_only_compared(self):
        self.fill()
        st = self.finish()
        state_db.stop()
        state_db.update_status(self.dir, **{"import": None})
        taken = []
        with mock.patch.object(state_db.Store, "take", lambda *a: taken.append(a)):
            got = self.finish()
        self.assertEqual((taken, got["copy"], got["import"]["runs"]), ([], st["copy"], 1))
        self.assertEqual(len(self.told), 2)

    def little_room(self):
        return mock.patch.object(state_db.shutil, "disk_usage", return_value=mock.Mock(free=1000))

    def filled_and_gone(self) -> Path:
        self.fill()
        copy = Path(self.finish()["copy"]["path"])
        state_db.stop()
        for end in ("", "-wal", "-shm"):
            Path(f"{self.db()}{end}").unlink(missing_ok=True)
        self.told.clear()
        return copy

    def test_a_filled_hub_needs_no_room_and_no_second_copy(self):
        self.fill()
        copy = Path(self.finish()["copy"]["path"])
        for before in ({}, {"import": None}):       # as it is, and as #491 left it
            with self.subTest(before):
                state_db.stop()
                state_db.update_status(self.dir, **before)
                copy.unlink(missing_ok=True)
                with self.little_room():
                    st = self.finish()
                self.assertNotIn("stopped", st)
                self.assertFalse(copy.exists())
        self.assertNotIn(str(copy), self.told[-1])  # no link to a file that is gone

    def test_a_new_database_is_filled_and_compared_again(self):
        copy = self.filled_and_gone()
        copy.unlink()
        st = self.finish()
        self.assertEqual(st["import"]["runs"], 1)
        self.assertTrue(Path(st["copy"]["path"]).is_file())
        self.assertEqual(len(self.told), 1)
        self.assertIn(st["copy"]["path"], self.told[0])

    def test_a_new_database_needs_room_too(self):
        self.filled_and_gone()
        with self.little_room():
            self.start()
            self.assertTrue(until(lambda: self.told))
        self.assertIn("not enough free space", self.told[0])
        self.assertFalse(self.db().exists())

    def test_a_damaged_database_needs_room_too(self):
        self.fill()
        self.finish()
        state_db.stop()
        self.db().write_bytes(b"not a database" * 999)
        state_db.update_status(self.dir, stopped={"at": 1.0, "reason": "damaged"})
        self.told.clear()
        with self.little_room():
            self.assertEqual(state_db.start_again(self.dir, self.told.append), "")
            self.assertTrue(until(lambda: self.told))
        self.assertIn("not enough free space", self.told[0])
        self.assertFalse(self.db().exists())


class TheCheck(Folder):
    def test_a_file_held_open_is_not_compared(self):
        self.fill()
        self.on()
        real = state_db._read

        def read(p, start=0):
            if p.name == "boards.json":
                raise PermissionError(13, "in use")
            return real(p, start)
        with mock.patch.object(state_db, "_read", read), mock.patch.object(state_db.time, "sleep", lambda s: None):
            got = self.check()
        self.assertEqual((got["differences"], got["notCompared"]), (0, 1))
        self.assertTrue(state_db._WRITER)

    def test_a_chat_back_to_its_old_form_keeps_its_rows(self):
        self.fill()
        w = self.on()
        old = (self.dir / "rooms/room-0000000b.json").read_text()
        log = self.put("rooms/messages/room-0000000b.jsonl", '{"id": "a"}\n')
        self.put("rooms/room-0000000b.json", '{"id": "room-0000000b", "messageLog": 1}')
        state_db.note("chat", "room-0000000b", whole=True)
        w.flush()
        log.unlink()
        self.put("rooms/room-0000000b.json", old)
        state_db.note("chat", "room-0000000b", whole=True)
        w.flush()
        self.assertEqual(self.check()["differences"], 0)

    def test_it_finds_and_mends_what_differs(self):
        self.fill()
        self.on()
        self.assertEqual(self.check()["differences"], 0)
        self.assertTrue(state_db.may_read())
        self.sql("UPDATE records SET body='{}' WHERE path='boards.json'")
        self.sql("UPDATE chats SET title='Wrong' WHERE id=?", ROOM)
        self.sql("DELETE FROM messages WHERE chat=? AND seq=1", ROOM)
        self.put("rooms/room-00000011.json", "{}")                  # a save the store was not told of
        got = self.check()
        self.assertEqual({d["path"] for d in got["shown"]}, {
            "boards.json", f"rooms/{ROOM}.json", f"rooms/messages/{ROOM}.jsonl", "rooms/room-00000011.json"})
        self.assertFalse(state_db.may_read())
        self.assertEqual(len(self.told), 1)
        self.assertIn("4 differences", self.told[0])
        log = (self.dir / state_db.DIFFERENCES_NAME).read_text().splitlines()
        self.assertEqual(len(log), 4)
        self.assertEqual(self.check()["differences"], 0)            # put right from the files
        self.assertTrue(state_db.may_read())

    def test_the_status_line_has_the_chats_and_whether_the_po_has_the_list(self):
        self.fill()
        for answer in (True, False):
            with self.subTest(told=answer):
                state_db.stop()
                state_db.switch(True, self.dir, lambda text: self.told.append(text) or answer)
                self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
                self.assertTrue(state_db._WRITER.flush())
                self.told.clear()
                got = self.check()
                self.assertEqual((got["differences"], got["chats"]), (0, 4))
                self.assertNotIn("told", got)
                self.sql("UPDATE records SET body='{}' WHERE path='boards.json'")
                got = self.check()
                self.assertEqual((got["differences"], got["chats"]), (1, 4))
                self.assertEqual(got.get("told", False), answer)
        self.assertIn(f"[{state_db.DIFFERENCES_NAME}]({self.dir / state_db.DIFFERENCES_NAME})", self.told[0])

    def test_only_chats_compared_are_counted(self):
        self.fill()
        self.on()
        real = state_db.compare
        away = {"rooms/room-0000000b.json", f"rooms/messages/{ROOM}.jsonl", "points/room-0000000c.json"}
        with mock.patch.object(state_db, "compare",
                               lambda s, d, p, *a: ("moving", "") if p in away else real(s, d, p, *a)):
            got = self.check()
        self.assertEqual((got["differences"], got["notCompared"], got["chats"]), (0, 3, 2))

    def test_a_check_from_before_the_start_is_not_told(self):
        """A loss found by the check, then the person's word: the files are followed, the old differences are over."""
        for i in range(8):
            self.put(f"points/room-0000001{i}.json", ledger({"id": "P1"}))
        self.on()
        shutil.rmtree(self.dir / "points")
        with mock.patch.object(state_db.compare, "__defaults__", (lambda: None, 0.0)):      # no wait between its looks
            state_db.check_now()
            self.assertTrue(until(lambda: self.status().get("stopped")))
        self.assertEqual(self.status()["lastCheck"]["differences"], 8)
        self.assertEqual(state_db.health(self.dir)["state"], "stopped")
        self.assertEqual(state_db.start_again(self.dir), "")
        self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
        self.assertNotIn("lastCheck", state_db.health(self.dir))
        self.assertIn("lastCheck", self.status())                   # the night's check goes by it
        self.assertEqual(self.check()["differences"], 0)
        self.assertEqual(state_db.health(self.dir)["lastCheck"]["differences"], 0)
        # Switched off and on again: the same.
        state_db.switch(False, self.dir)
        self.on()
        self.assertNotIn("lastCheck", state_db.health(self.dir))

    def test_checking_from_the_moment_it_is_asked_for(self):
        w = self.on()
        self.assertEqual(state_db.health(self.dir)["state"], "on")
        with mock.patch.object(w, "want_check", True):
            self.assertEqual(state_db.health(self.dir)["state"], "checking")

    def test_once_a_night(self):
        w = self.on()
        asked = []
        with mock.patch.object(state_db, "check_now", lambda: asked.append(1) or True):
            t = self.status()["copy"]["at"]
            night = state_db._next_check(t)
            for now, n in ((t, 0), (night - 1, 0), (night, 1), (night + 60, 1), (state_db._next_check(night), 2)):
                state_db.maybe_tick(now)
                self.assertEqual(len(asked), n, now)
        self.assertIs(state_db._WRITER, w)

    def test_a_damaged_database_stops(self):
        self.on()
        with mock.patch.object(state_db.Store, "damage", lambda s: "page 3 is wrong"):
            state_db.check_now()
            self.assertTrue(until(lambda: self.told))
        self.assertIn("page 3", self.status()["stopped"]["reason"])


class TheWayBack(Folder):
    def setUp(self):
        super().setUp()
        self.put(state_db.TRACE, "")                    # a hub ran here, and ended

    def test_into_an_empty_folder_while_it_is_written(self):
        self.fill()
        self.on()
        out = self.dir.parent / "out"
        self.assertEqual(state_db.rebuild(self.db(), out)["files"], len(state_db.scan(self.dir)))
        self.assertEqual(files_of(out), files_of(self.dir))
        self.assertEqual(state_db.scan(out), state_db.scan(self.dir))       # the times too
        with self.assertRaises(RuntimeError):
            state_db.rebuild(self.db(), out)

    def test_in_place(self):
        self.fill()
        self.on()
        state_db.stop()
        want = files_of(self.dir)
        shutil.rmtree(self.dir / "points")
        hurt = self.put(f"rooms/messages/{ROOM}.jsonl", "gone\n")
        os.utime(hurt, ns=(1, 1))
        got = state_db.rebuild_in_place(self.dir)
        self.assertEqual(files_of(self.dir), want)
        self.assertEqual(got["written"], 6)
        self.assertEqual((Path(got["kept"]) / f"rooms/messages/{ROOM}.jsonl").read_text(), "gone\n")

    def test_in_place_leaves_newer_files_unless_forced(self):
        self.fill()
        self.on()
        state_db.stop()
        want = files_of(self.dir)
        self.put("boards.json", '{"newer": 1}')
        with self.assertRaisesRegex(RuntimeError, "boards.json"):
            state_db.rebuild_in_place(self.dir)
        self.assertEqual((self.dir / "boards.json").read_text(), '{"newer": 1}')
        state_db.rebuild_in_place(self.dir, force=True)
        self.assertEqual(files_of(self.dir), want)
        self.assertEqual(list(self.dir.glob("rebuild-*")), [])

    def test_not_under_a_running_hub(self):
        with mock.patch.object(state_db, "hub_answers", lambda d: True), self.assertRaisesRegex(RuntimeError, "running"):
            state_db.rebuild_in_place(self.dir)

    HOLD = "import sys, state_db; print(state_db.mark_running(sys.argv[1]), flush=True); sys.stdin.read()"

    def test_not_under_a_hub_on_any_port(self):
        self.fill()
        self.on()
        state_db.stop()
        want = files_of(self.dir)
        hurt = self.put("boards.json", "")
        os.utime(hurt, ns=(1, 1))
        hubs = [subprocess.Popen([sys.executable, "-c", self.HOLD, str(self.dir)], cwd=ROOT, text=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(2)]
        try:
            self.assertEqual([h.stdout.readline() for h in hubs], ["True\n"] * 2)
            for h in hubs:                              # until the last one ended, also by a kill
                for said in (False, True):
                    with self.assertRaisesRegex(RuntimeError, "is running"):
                        state_db.rebuild_in_place(self.dir, force=True, hub_stopped=said)
                self.assertEqual(hurt.read_bytes(), b"")
                h.kill()
                h.wait()
        finally:
            for h in hubs:
                h.kill()
                h.communicate()
        state_db.rebuild_in_place(self.dir)
        self.assertEqual(files_of(self.dir), want)

    def test_a_real_hub_leaves_the_trace(self):
        state = self.dir.parent / ".ensemble"
        env = dict(os.environ, HOME=str(self.dir.parent), ENSEMBLE_NO_MOVE_CHECK="1")
        env.pop("ENSEMBLE_PTY_PREFLIGHT", None)
        with test_preflight_read_only.PreflightReadOnly().hub(self.dir.parent, env):
            self.assertFalse((state / "server.port").exists())
            with mock.patch.object(state_db, "hub_answers", lambda d: False), \
                    self.assertRaisesRegex(RuntimeError, "is running"):
                state_db.rebuild_in_place(state)

    def test_no_trace_refuses_until_a_person_says_so(self):
        self.fill()
        self.on()
        state_db.stop()
        (self.dir / state_db.TRACE).unlink()
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "cannot be told"):
                state_db.rebuild_in_place(self.dir)
            state_db.rebuild_in_place(self.dir, hub_stopped=True)       # and its own trace is no hub's
            self.assertFalse((self.dir / state_db.TRACE).exists())

    def test_no_locks_here_refuses(self):
        with mock.patch.object(state_db, "_try_lock", side_effect=OSError("no locks available")):
            with self.assertRaisesRegex(RuntimeError, "no locks available"):
                state_db.rebuild_in_place(self.dir)
            with mock.patch("sys.stdout"):
                self.assertFalse(state_db.mark_running(self.dir))
        self.assertFalse((self.dir / state_db.TRACE).exists())          # so a rebuild is unsure

    def test_a_hub_that_starts_waits_for_the_rebuild(self):
        got = []
        self.addCleanup(lambda: state_db._RUNNING and state_db._RUNNING.close())
        with mock.patch.object(state_db, "_RUNNING", None):
            with state_db._no_hub(self.dir, False):
                t = threading.Thread(target=lambda: got.append(state_db.mark_running(self.dir)))
                t.start()
                time.sleep(0.3)
                self.assertEqual(got, [])
            t.join(10)
            self.assertEqual(got, [True])
            state_db._RUNNING.close()

    def test_only_a_refused_connection_is_no_hub(self):
        with socket.create_server(("127.0.0.1", 0)) as s:       # takes the connection, never answers
            self.put("server.port", str(s.getsockname()[1]))
            with mock.patch.object(state_db, "HUB_ANSWER_S", 0.2):
                self.assertTrue(state_db.hub_answers(self.dir))
        self.assertFalse(state_db.hub_answers(self.dir))

    @unittest.skipIf(os.name != "posix", "file modes")
    def test_what_it_makes_is_its_users_only(self):
        self.fill()
        self.on()
        state_db.stop()
        shutil.rmtree(self.dir / "rooms")
        state_db.rebuild_in_place(self.dir)
        out = self.dir.parent / "a" / "out"
        state_db.rebuild(self.db(), out)
        for p in [out, *out.rglob("*"), self.dir / "rooms", *(self.dir / "rooms").rglob("*")]:
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700 if p.is_dir() else 0o600, p)

    def test_from_a_shell(self):
        self.fill()
        self.on()
        state_db.stop()
        with mock.patch("sys.stdout"):
            self.assertEqual(state_db.main(["--state", str(self.dir), "check"]), 0)
            self.assertEqual(state_db.main(["--state", str(self.dir), "roundtrip"]), 0)
            self.assertEqual(state_db.main(["--state", str(self.dir), "status"]), 0)
            self.put("boards.json", "[]")
            self.assertEqual(state_db.main(["--state", str(self.dir), "check"]), 1)


class TheSetting(Hub):
    """PUT /api/settings, POST /api/database and the health line."""

    req = test_experimental.HubTests.req

    def setUp(self):
        super().setUp()
        self.page, self.allowed = True, True
        self.switched = []

        def switch(on, _dir, _tell, by_person=False):
            self.switched.append((on, by_person))
        for on, name, value in ((dashboard, "SETTINGS_FILE", Path(self.tmp.name) / "state" / "settings.json"),
                                (experimental, "allowed", lambda: self.allowed), (state_db, "switch", switch)):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_off_by_default_and_only_with_experimental(self):
        self.assertIs(dashboard.load_settings()["database"], False)
        st, body = self.req("PUT", "/api/settings", {"database": True})
        self.assertEqual((st, body["message"]), (403, dashboard.DATABASE_REFUSAL))
        self.assertEqual(self.req("PUT", "/api/settings", {"database": True, "experimental": True})[0], 200)
        self.assertEqual(self.switched, [(True, True)])
        self.assertEqual(self.req("PUT", "/api/settings", {"experimental": False})[0], 200)
        self.assertEqual(self.switched[1:], [(False, False)])
        self.assertEqual(self.req("PUT", "/api/settings", {"database": False})[0], 200)     # off is always taken
        self.assertIs(dashboard.load_settings()["database"], False)
        self.allowed = False
        self.assertNotIn("database", dashboard.settings_for_page())

    def test_page_or_po_only(self):
        dashboard.save_settings({"experimental": True})
        self.page = False
        self.assertEqual(self.req("PUT", "/api/settings", {"database": True})[0], 403)
        self.assertEqual(self.switched, [])

    def test_check_and_start(self):
        st, body = self.req("POST", "/api/database", {"do": "check"})
        self.assertEqual((st, body["message"]), (409, "Saving to a database as well is off."))
        dashboard.save_settings({"experimental": True, "database": True})
        self.assertEqual(self.req("POST", "/api/database", {"do": "check"})[0], 409)     # nothing runs
        self.assertEqual(self.req("POST", "/api/database", {"do": "nonsense"})[0], 400)
        self.assertEqual(self.req("POST", "/api/database", [])[0], 400)
        with mock.patch.object(state_db, "check_now", return_value=True):
            st, body = self.req("POST", "/api/database", {"do": "check"})
        self.assertEqual((st, body["ok"]), (200, True))
        with mock.patch.object(state_db, "start_again", return_value="") as start:
            self.assertEqual(self.req("POST", "/api/database", {"do": "start"})[0], 200)
        start.assert_called_once()
        self.page = False
        self.assertEqual(self.req("POST", "/api/database", {"do": "check"})[0], 403)

    def test_the_po_is_told(self):
        po = chatroom.create_room("PO", [{"identity": "po", "agent": "claude", "role": "po"}])["id"]
        self.addCleanup(chatroom.delete_room, po)
        with mock.patch.object(dashboard.issues, "target_project", return_value={"poRoomId": po}), \
                mock.patch.object(dashboard.quiet_reports, "hold") as hold:
            self.assertTrue(dashboard.tell_po_database("planted words"))
        self.assertIn("planted words", chatroom.get_room(po, public=False)["messages"][-1]["text"])
        hold.assert_called_once()
        with mock.patch.object(dashboard.issues, "target_project", return_value=None):
            self.assertFalse(dashboard.tell_po_database("x"))

    def test_the_health_line(self):
        self.assertEqual(self.req("GET", "/api/health")[1]["database"]["state"], "off")


if __name__ == "__main__":
    unittest.main()

"""#494 (P547 step 9): the task and project lists read from the database give
what the files give; side by side logs what differs; the switch is refused
unless everything was found the same; anything wrong goes back to the files."""
import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import importlib
import io
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import dashboard
import db_lists
import experimental
import inbox_facts
import index_reader
import list_facts
import state_db
import test_experimental
from test_project_settings import Hub
from test_state_db import Folder, until

chatroom = dashboard.chatroom
A, B, C, D, E = (f"room-0000000{c}" for c in "12345")


def line(n, text="words", **more) -> str:
    return json.dumps({"id": f"m{n}", "ts": 100.0 + n, "from": "claude", "kind": "chat", "text": text, **more}) + "\n"


class Lists(Folder):
    """A hub's state folder and projects root, with the database on."""

    def setUp(self):
        super().setUp()
        self.root = self.dir.parent / "EnsembleProjects"
        self.root.mkdir()
        self.settings = {"database": True, "experimental": True, "readListsFrom": "files"}
        for on, name, value in ((chatroom, "ROOMS_DIR", self.dir / "rooms"), (dashboard, "DASHBOARD_DIR", self.dir),
                                (dashboard, "PROJECTS_ROOT", self.root),
                                (dashboard, "PROJECTS_FILE", self.dir / "projects.json"),
                                (dashboard, "SETTINGS_FILE", self.dir / "settings.json"),
                                (experimental, "enabled", lambda *a: True),
                                (db_lists, "_FELL", {"at": 0.0, "why": "", "said": 0.0, "count": 0})):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(db_lists.close)
        dashboard._PROJECTS_CACHE.clear()
        self.addCleanup(dashboard._PROJECTS_CACHE.clear)
        self.compare = db_lists.Compare(lambda revs: chatroom.list_rooms(copy_rooms=False, revisions=revs),
                                        lambda db: dashboard._projects_from_database(trusted=False) if db
                                        else dashboard.load_projects(), lambda text: self.po.append(text) or True)
        self.po = []

    def room(self, rid, log=None, **more):
        d = {"id": rid, "no": 1, "title": rid, "mode": "collab", "updatedAt": 5.0, "createdAt": 1.0,
             "participants": [{"identity": "claude", "kind": "agent"}, {"identity": "x", "kind": "agent"}],
             "tokens": {"claude": "sekret"}, **more}
        if log is not None:
            d["messageLog"] = {"count": log.count("\n")}
            self.put(f"rooms/messages/{rid}.jsonl", log)
        return self.put(f"rooms/{rid}.json", json.dumps(d))

    def project(self, folder, **more):
        code = self.dir.parent / "code" / folder
        code.mkdir(parents=True, exist_ok=True)
        home = self.root / folder
        home.mkdir(exist_ok=True)
        p = home / "project.json"
        p.write_text(json.dumps({"id": f"proj-{folder}", "name": folder, "path": str(code), **more}), encoding="utf-8")
        return p

    def trusted(self):
        self.on()
        self.assertEqual(self.check()["differences"], 0)
        self.assertTrue(until(state_db.may_read))

    def saved(self, rid=None, area="chat"):      # what a save does after it
        state_db.note(area, rid) if rid else state_db.note(area)

    def same(self):
        """Both ways give the same rooms, in the same order, with the same revisions and facts."""
        fr, dr = {}, {}
        files = [dict(r) for r in chatroom.list_rooms(copy_rooms=False, revisions=fr)]
        held = db_lists.rooms(dr)
        self.assertEqual(fr, dr)
        self.assertEqual([r["id"] for r in files], [r["id"] for r in held])
        for a, b in zip(files, held):
            facts = a.pop(chatroom.CARD_KEY, None) or dashboard._message_facts(a)
            a.pop("messages", None)
            b = dict(b)
            self.assertEqual(facts, b.pop(chatroom.CARD_KEY), a["id"])
            self.assertEqual(a, b)
        return held


class Rooms(Lists):
    def test_every_kind_of_room(self):
        now = time.time()
        self.room(A, line(1) + line(2, "said", **{"from": "user", "kind": "human"}), updatedAt=now)
        self.room(B, updatedAt=now - 1, messages=[json.loads(line(1)), "odd"])      # the old form
        self.room(C, updatedAt=now - 2)                                             # no message yet
        self.room(D, line(1), updatedAt=now - 3, messages=[json.loads(line(1)), json.loads(line(9, "beside"))])
        self.room(E, "", updatedAt=now - 4)                                         # an empty log
        self.room("room-00000006", line(1), updatedAt=now - 5)
        (self.dir / "rooms/messages/room-00000006.jsonl").unlink()                  # its log is missing
        self.put("rooms/room-00000007.json", "{not json")
        self.put("rooms/room-00000009.json", "\ufeff" + json.dumps({"id": "room-00000009", "title": "BOM", "updatedAt": 1.0}))
        self.trusted()
        held = self.same()
        self.assertEqual([r["id"] for r in held][:5], [A, B, C, D, E])
        self.assertNotIn("sekret", json.dumps(held))

    def test_what_changes_is_read_again_and_nothing_else(self):
        for n, r in enumerate((A, B, C)):
            self.room(r, line(1), updatedAt=9.0 - n)
        self.trusted()
        self.same()
        self.room(A, line(1) + line(2, "newer"), updatedAt=9.5)
        self.saved(A)
        self.room(B, line(1), title="Renamed")
        self.saved(B)
        (self.dir / f"rooms/{C}.json").unlink()
        (self.dir / f"rooms/messages/{C}.jsonl").unlink()
        self.saved(C)
        read = []
        card = db_lists._card
        with mock.patch.object(db_lists, "_card", lambda s, r, *a: read.append(r) or card(s, r, *a)):
            held = {r["id"]: r for r in self.same()}
            self.same()
        self.assertEqual(sorted(read), [A, B])
        self.assertEqual((held[A][chatroom.CARD_KEY]["last"], held[B]["title"]), ("newer", "Renamed"))

    def test_a_change_does_not_step_through_every_row(self):
        """ED-535: Python gives up its lock at each row handed over; beside busy
        threads the read after every write took seconds."""
        for n in range(60):
            self.room(f"room-{n:08x}", line(1), updatedAt=9.0 - n / 100)
        self.trusted()
        self.same()
        conn, rows = db_lists._HELD.store.conn, []
        self.addCleanup(setattr, conn, "row_factory", None)
        conn.row_factory = lambda _, row: rows.append(1) or row
        self.room("room-00000003", line(1) + line(2, "newer"), updatedAt=9.5)
        self.saved("room-00000003")
        self.same()
        self.assertTrue(rows)
        self.assertLess(len(rows), 30)

    def test_an_append_works_the_facts_forward(self):
        self.room(A, line(1))
        self.trusted()
        seen = []
        with mock.patch.object(state_db, "FACTS", (state_db.FACTS[0], lambda s, m: seen.append(m := list(m)) or
                                                   inbox_facts.chat_facts(s, m))):
            with (self.dir / f"rooms/messages/{A}.jsonl").open("a", newline="\n") as f:
                f.write(line(2))
            self.saved(A)
            self.assertTrue(state_db._WRITER.flush())
        self.assertEqual([len(m) for m in seen], [1])
        self.same()

    def test_another_version_works_them_out_again_and_checks(self):
        self.room(A, line(1))
        self.room(E, "", updatedAt=4.0)                 # an empty log has facts too
        self.room(C, updatedAt=3.0, messages=[])        # and so has an old room with neither
        with mock.patch.object(state_db, "FACTS", (0, lambda s, m: {"old": len(list(m))})):
            self.trusted()
            state_db.stop()
        self.sql("DELETE FROM facts WHERE chat IN (?,?)", C, E)
        self.on()
        self.assertTrue(until(lambda: (self.status().get("lastCheck") or {}).get("facts") == state_db.FACTS[0]))
        self.assertEqual(self.status()["lastCheck"]["differences"], 0)
        self.same()

    def test_wrong_facts_are_found_by_the_check(self):
        self.room(A, line(1))
        self.trusted()
        self.sql("UPDATE facts SET state=json_set(state, '$.turns', 9)")
        self.assertEqual(self.check()["differences"], 1)
        self.assertFalse(state_db.may_read())
        with self.assertRaises(db_lists.NotNow):
            db_lists.rooms()
        self.assertEqual(self.check()["differences"], 0)        # mended

    def test_not_now(self):
        self.room(A, line(1))
        with self.assertRaisesRegex(db_lists.NotNow, "not being written"):
            db_lists.rooms()
        self.trusted()
        db_lists.rooms()
        with mock.patch.object(state_db, "reader", return_value=None), self.assertRaises(db_lists.NotNow):
            db_lists.rooms()
        self.sql("DELETE FROM facts")
        db_lists.close()
        with self.assertRaisesRegex(db_lists.NotNow, "is not in the database"):
            db_lists.rooms()
        self.sql("DROP TABLE chats")
        db_lists.close()
        with self.assertRaisesRegex(db_lists.NotNow, "was not read"):
            db_lists.rooms()
        self.assertIsNone(db_lists._HELD)


    def test_the_database_is_let_go_when_the_writing_ends(self):
        """Windows renames no open file: a damaged database could not be put aside."""
        self.room(A, line(1))
        self.trusted()
        db_lists.rooms()
        got = state_db.reader(1)
        self.assertIsNotNone(db_lists._HELD)
        with contextlib.redirect_stdout(io.StringIO()):
            state_db._stopped(state_db._WRITER, "a test")
            self.assertTrue(until(lambda: db_lists._HELD is None))
        with db_lists._LOCK, self.assertRaises(db_lists.NotNow):     # one who asked before it ended
            db_lists._held(got)
        self.assertIsNone(db_lists._HELD)
        db_lists._HELD = held = mock.Mock()             # one still open when the damaged one is put aside
        aside = []
        with mock.patch.object(state_db.Store, "damage", return_value="damaged"), \
                mock.patch.object(state_db, "_put_aside", lambda db: aside.append(db_lists._HELD)):
            self.assertEqual(state_db.start_again(self.dir), "")
        self.assertEqual(aside, [None])
        held.store.close.assert_called_once()
        self.assertTrue(until(state_db.may_read) or self.check()["differences"] == 0)
        db_lists.rooms(trusted=False)
        self.assertIsNotNone(db_lists._HELD)
        state_db.switch(False, self.dir)
        self.assertIsNone(db_lists._HELD)

    def test_a_row_the_check_put_right_is_read_again(self):
        self.room(A, line(1), title="Right")
        code = self.project("One")
        self.trusted()
        db_lists.rooms()
        dashboard._projects_from_database()
        self.sql("UPDATE chats SET head=json_set(head, '$.title', 'WRONG')")
        self.sql("UPDATE project_files SET body=CAST(replace(CAST(body AS TEXT), 'proj-One', 'proj-Bad') AS BLOB)")
        db_lists.close()
        dashboard._PROJECTS_CACHE.clear()
        self.assertEqual(db_lists.rooms()[0]["title"], "WRONG")
        old = time.time() - 60          # settled files: the project list is kept
        for f in (code, self.root):
            os.utime(f, (old, old))
        state_db.note_projects()
        self.assertTrue(state_db._WRITER.flush())       # else it may be put right after the next line
        self.sql("UPDATE project_files SET body=CAST(replace(CAST(body AS TEXT), 'proj-One', 'proj-Bad') AS BLOB)")
        self.assertEqual([p["id"] for p in dashboard._projects_from_database()], ["proj-Bad"])
        self.assertEqual(self.check()["differences"], 2)
        self.assertEqual(self.check()["differences"], 0)
        self.assertTrue(until(state_db.may_read))
        self.assertEqual(db_lists.rooms()[0]["title"], "Right")
        self.assertEqual([p["id"] for p in dashboard._projects_from_database()], ["proj-One"])

    def test_a_row_that_is_not_what_the_hub_wrote(self):
        self.room(A, line(1))
        self.trusted()
        for state in ("{", "[]", "{}"):
            with self.subTest(state=state):
                self.sql("UPDATE facts SET state=?", state)
                db_lists.close()
                with self.assertRaises(db_lists.NotNow):
                    db_lists.rooms()

    def test_a_busy_writer_is_waited_for_once_and_by_all_together(self):
        self.room(A, line(1))
        self.trusted()
        go, busy = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def damage(_store):
            busy.set()
            go.wait(20)
            return ""
        with mock.patch.object(state_db.Store, "damage", damage), mock.patch.object(db_lists, "SETTLE_S", 0.5):
            state_db.check_now()
            self.assertTrue(busy.wait(10))
            self.saved(A)
            took = []

            def ask():
                t = time.monotonic()
                with contextlib.suppress(db_lists.NotNow):
                    db_lists.rooms()
                    return
                took.append(time.monotonic() - t)
            threads = [threading.Thread(target=ask) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(len(took), 6)
            self.assertLess(max(took), 1.2)             # not 0.5 s more for each
            took.clear()
            self.saved(A)
            ask()
            self.assertLess(took[0], 0.2)               # nobody waits for it again
            go.set()
            self.assertTrue(state_db._WRITER.flush(20))
        self.assertEqual(len(db_lists.rooms()), 1)      # and it is read again by itself


class Projects(Lists):
    def both(self):
        a = dashboard.load_projects()
        self.assertEqual(a, dashboard._projects_from_database())
        return a

    def test_the_same_list(self):
        self.project("One")
        self.project("Two", poRoomId=A)
        (self.root / "Broken").mkdir()
        (self.root / "Broken" / "project.json").write_text("{", encoding="utf-8")
        old = self.dir.parent / "old"
        old.mkdir()
        self.put("projects.json", json.dumps([{"id": "p1", "name": "Old", "path": str(old)}, "odd"]))
        self.trusted()
        self.assertEqual(len(self.both()), 3)
        p = self.project("One", name="Renamed")             # by a hand: nobody tells the writer
        self.assertIn("Renamed", [x["name"] for x in self.both()])
        p.unlink()
        self.assertEqual(len(self.both()), 2)
        dashboard.save_closed_projects({"proj-Two": {"path": "/y"}})
        self.assertEqual(len(self.both()), 1)

    def test_a_file_nobody_can_read_is_as_not_there(self):
        self.project("One")
        bad = self.project("Two")
        read = state_db._read

        def held(p, *a):
            if Path(p) == bad:
                raise PermissionError(p)
            return read(p, *a)
        with mock.patch.object(state_db, "_read", held):
            self.trusted()
            self.assertIsNotNone(state_db._WRITER)
            with self.assertRaises(db_lists.NotNow):        # the disk has it: the files answer
                dashboard._projects_from_database()

    def test_a_list_falls_back_to_the_files(self):
        self.project("One")
        self.room(A, line(1))
        with mock.patch.object(dashboard, "lists_from", lambda: "database"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(dashboard.listed_projects()), 1)
            self.assertEqual([r["id"] for r in dashboard._listed_rooms({})], [A])
            self.assertEqual([r["id"] for r in dashboard._rooms_with_messages()], [A])
        self.assertEqual(db_lists._FELL["count"], 3)

    def wrong_and_kept(self):
        """A wrong project in the database, already in the kept list."""
        p = self.project("One")
        self.room(A, line(1))
        self.trusted()
        keep = mock.patch.object(dashboard, "_settled", lambda sig: True)
        keep.start()
        self.addCleanup(keep.stop)
        with contextlib.closing(sqlite3.connect(self.dir / state_db.DB_NAME)) as c, c:
            c.execute("UPDATE project_files SET body=?", (p.read_bytes().replace(b"proj-One", b"proj-Bad"),))
        dashboard._PROJECTS_CACHE.clear()
        self.assertEqual([x["id"] for x in dashboard._projects_from_database()], ["proj-Bad"])
        self.assertIsNotNone(dashboard._PROJECTS_CACHE.get("database"))

    def test_a_kept_list_is_not_given_when_the_check_stopped_the_writing(self):
        self.wrong_and_kept()
        with mock.patch.object(dashboard, "lists_from", lambda: "database"), contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(state_db.Writer, "_refuse_lost", side_effect=state_db.LostFiles("a log is empty")):
                state_db.check_now()
                self.assertTrue(until(lambda: state_db._WRITER is None))
            self.assertEqual([x["id"] for x in dashboard.listed_projects()], ["proj-One"])
        self.assertEqual(db_lists._FELL["count"], 1)

    def test_a_kept_list_is_not_given_before_it_is_put_right(self):
        self.wrong_and_kept()
        seen = []
        refuse = state_db.Writer._refuse_lost

        def between(w, paths):                              # the check is recorded, the repair not made
            seen.append([x["id"] for x in dashboard.listed_projects()])
            return refuse(w, paths)
        with mock.patch.object(dashboard, "lists_from", lambda: "database"), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(state_db.Writer, "_refuse_lost", between):
            before = state_db.repairs()
            state_db.check_now()
            self.assertTrue(until(lambda: state_db.repairs() > before))
        self.assertEqual(seen[-1], ["proj-One"])

    def test_a_repair_is_counted_when_the_files_are_in(self):
        self.room(A, line(1))
        self.trusted()
        with contextlib.closing(sqlite3.connect(self.dir / state_db.DB_NAME)) as c, c:
            c.execute("UPDATE chats SET head=replace(head, 'claude', 'clouds')")
        take, held, counts = state_db.Store.take, [2], []
        before = state_db.repairs()

        def busy(store, *a):                                # another program has the file open
            counts.append(state_db.repairs())
            if held[0]:
                held[0] -= 1
                raise PermissionError("held open")
            return take(store, *a)
        with mock.patch.object(state_db.Store, "take", busy), contextlib.redirect_stdout(io.StringIO()):
            state_db.check_now()
            self.assertTrue(until(lambda: state_db.repairs() > before))
        self.assertEqual(counts, [before] * 3)

    def test_a_save_just_after_the_repair_hides_nothing(self):
        self.room(A, line(1))
        self.trusted()
        with contextlib.closing(sqlite3.connect(self.dir / state_db.DB_NAME)) as c, c:
            c.execute("UPDATE chats SET head=replace(head, 'claude', 'clouds')")
        self.told.clear()
        before, drain, refuse, repairing = state_db.repairs(), state_db.Writer._drain, state_db.Writer._refuse_lost, []

        def begins(w, paths):
            repairing.append(1)
            return refuse(w, paths)

        def then_a_save(w):
            drain(w)
            if repairing:
                repairing.clear()
                self.saved(A)
        with mock.patch.object(state_db.Writer, "_refuse_lost", begins), \
                mock.patch.object(state_db.Writer, "_drain", then_a_save), contextlib.redirect_stdout(io.StringIO()):
            self.check()
        self.assertEqual(state_db.repairs(), before + 1)
        self.assertEqual(len(self.told), 1)

    def test_all_rooms_are_the_same_with_their_messages(self):
        now = time.time()
        self.room(A, line(1) + line(2), updatedAt=now)
        self.room(B, line(1), updatedAt=5.0, workflow="done", status="ended", endedAt=5.0)
        self.trusted()
        files = dashboard._rooms_with_messages()
        with mock.patch.object(dashboard, "lists_from", lambda: "database"):
            held = dashboard._rooms_with_messages()
        self.assertEqual(files, held)
        self.assertEqual(len(held[0]["messages"]), 2)
        held[0]["title"] = "mine to change"
        self.assertNotEqual(chatroom.list_rooms()[0]["title"], "mine to change")


class SideBySide(Lists):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(db_lists.time, "sleep", lambda s: self.between())
        p.start()
        self.addCleanup(p.stop)
        self.between = lambda: None

    def log(self):
        p = self.dir / db_lists.LOG_NAME
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def test_nothing_differs(self):
        self.room(A, line(1))
        self.project("One")
        self.trusted()
        self.assertEqual(self.compare.now(), [])
        self.assertEqual(self.compare.equal.keys(), {A})
        self.assertEqual((self.log(), self.po), ([], []))
        self.assertEqual(self.compare.status(self.dir)["compared"], 2)
        self.compare.now()                              # only what changed, and the projects
        self.assertEqual(self.compare.status(self.dir)["compared"], 3)

    def in_background(self):
        self.compare.next = 0.0
        self.compare.soon()
        self.assertTrue(until(lambda: self.compare.next and not self.compare.lock.locked(), 20))

    def test_a_chat_without_its_facts_does_not_look_clean(self):
        self.room(A, line(1))
        self.trusted()
        self.sql("DELETE FROM facts WHERE chat=?", A)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.in_background()
            self.in_background()
        self.assertEqual(said.getvalue().count("[lists] not compared: what the lists say from the messages"), 1)
        self.assertEqual([(d["what"], d["field"]) for d in self.log()], [("database", "(not read)")])
        side = self.compare.status(self.dir)
        self.assertEqual((side["compared"], side["differences"], len(self.po)), (0, 1, 1))
        with self.assertRaises(db_lists.NotRead):               # a switch says the reason
            self.compare.now()

    def test_a_lock_that_passes_is_no_difference(self):
        self.room(A, line(1))
        self.trusted()
        for text in ("database is locked", "database table is locked"):
            db_lists.close()
            with mock.patch.object(db_lists, "_refresh", side_effect=sqlite3.OperationalError(text)):
                self.in_background()
                with self.assertRaisesRegex(db_lists.NotNow, "busy") as got:
                    self.compare.now()
            self.assertNotIsInstance(got.exception, db_lists.NotRead)
        self.assertEqual((self.log(), self.po), ([], []))
        self.in_background()                                    # and then it is compared
        self.assertEqual((self.compare.equal.keys(), self.log()), ({A}, []))
        with mock.patch.object(db_lists, "_refresh", side_effect=sqlite3.OperationalError("disk I/O error")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.in_background()
        self.assertEqual((len(self.log()), len(self.po)), (1, 1))        # any other error is one

    def test_the_comparisons_the_text_names_are_there(self):
        named = re.findall(r"``(\w+)\.Compare``", db_lists.Compare.__doc__)
        self.assertEqual(set(named), {"db_inbox", "db_chats"})
        for name in named:
            self.assertTrue(issubclass(importlib.import_module(name).Compare, db_lists.Compare), name)

    def test_a_difference_is_logged_once_and_told_once(self):
        self.room(A, line(1))
        self.trusted()
        self.sql("UPDATE chats SET head=json_set(head, '$.title', 'Other', '$.apiToken', 'sekret')")
        found = self.compare.now()
        self.assertEqual((found[0]["room"], found[0]["field"]), (A, "apiToken"))
        self.assertNotIn("sekret", json.dumps(found))
        self.compare.now()
        self.assertEqual((len(self.log()), len(self.po)), (1, 1))
        self.sql("UPDATE chats SET head=json_remove(head, '$.apiToken')")
        db_lists.close()
        self.assertEqual(self.compare.now()[0]["field"], "title")
        self.assertEqual((len(self.log()), len(self.po)), (2, 1))       # the second only counted
        self.assertEqual(self.compare.status(self.dir)["differences"], 2)

    def test_a_save_on_its_way_does_not_lose_a_difference(self):
        self.room(A, line(1))
        self.trusted()
        self.sql("UPDATE chats SET head=json_set(head, '$.title', 'Other')")
        look = self.compare._look

        def then_a_save():
            out = look()
            w = state_db._WRITER
            with w.cond:
                w.told += 1                             # told, and not in yet
            return out
        with mock.patch.object(self.compare, "_look", then_a_save), mock.patch.object(db_lists, "COMPARE_TRIES", 1):
            self.assertEqual(len(self.compare.now()), 1)
        self.assertEqual((len(self.log()), len(self.po)), (1, 1))
        self.assertEqual(self.compare.status(self.dir)["differences"], 1)

    def test_a_choice_made_while_the_po_is_told_stays(self):
        self.room(A, line(1))
        self.trusted()
        db_lists._put_status(self.dir, switched={"at": 1.0, "copy": "x"}, refused={"at": 1.0, "why": "y"})
        self.sql("UPDATE chats SET head=json_set(head, '$.title', 'Other')")

        def tell(text):
            self.po.append(text)
            db_lists.leave(self.dir)                    # the person chooses the files just now
            return True
        self.compare.tell = tell
        self.compare.now()
        self.assertEqual(len(self.po), 1)
        self.assertFalse(db_lists.switched(self.dir))
        self.assertEqual(self.status()["lists"].keys(), {"side"})
        self.assertEqual((self.status()["lists"]["side"]["told"], self.status()["lists"]["side"]["differences"]), (True, 1))

    def test_one_that_could_not_be_logged_is_logged_the_next_time(self):
        self.room(A, line(1))
        self.trusted()
        self.sql("UPDATE chats SET head=json_set(head, '$.title', 'Other')")
        with mock.patch.object(db_lists, "_log", side_effect=OSError("full")), self.assertRaises(OSError):
            self.compare.now()
        self.compare.now()
        self.assertEqual((len(self.log()), len(self.po)), (1, 1))

    def test_one_that_moves_is_left_for_the_next_time(self):
        self.room(A, line(1))
        self.trusted()
        n = [0]

        def between():
            n[0] += 1
            self.room(A, line(1), title="x" * (n[0] + 3))       # nobody told the database
        self.between = between
        between()
        self.assertEqual(self.compare.now(), [])
        self.between = lambda: None
        self.assertEqual(self.compare.now()[0]["field"], "(revision)")

    def test_a_task_on_one_side_only(self):
        self.room(A, line(1))
        self.trusted()
        self.room(B)
        self.assertEqual([(d["room"], d["database"]) for d in self.compare.now()], [(B, "not listed")])

    def test_the_log_keeps_the_newest(self):
        with mock.patch.object(db_lists, "LOG_LINES", 3):
            db_lists._log(self.dir, [{"n": n} for n in range(5)])
            db_lists._log(self.dir, [{"n": 5}])
        self.assertEqual([d["n"] for d in self.log()], [3, 4, 5])

    def test_the_log_as_a_person_reads_it(self):
        self.assertTrue(db_lists.differences_text(self.dir).endswith("\nNone.\n"))
        one = {"at": 1.0, "what": "task", "room": A, "revision": "r", "field": "title", "files": '"é"', "database": '"b"'}
        db_lists._log(self.dir, [one, {**one, "what": "projects", "room": "", "field": ""}])
        with (self.dir / db_lists.LOG_NAME).open("a", encoding="utf-8") as f:
            f.write('{"at": 2')
        text = db_lists.differences_text(self.dir)
        self.assertLess(text.index("project list, all of it"), text.index(f"task {A}, title"))
        self.assertIn('    files:    "é"\n    database: "b"\n', text)
        self.assertEqual(text.count("database: "), 2)

    def test_a_refusal_is_shown_for_a_day(self):
        self.trusted()
        db_lists._put_status(self.dir, refused={"at": time.time(), "why": "No."})
        self.assertEqual(db_lists.health(self.dir, "side", self.compare)["refused"]["why"], "No.")
        db_lists._put_status(self.dir, refused={"at": time.time() - db_lists.REFUSED_S - 1, "why": "No."})
        self.assertNotIn("refused", db_lists.health(self.dir, "side", self.compare))


class Switch(Lists):
    def setUp(self):
        super().setUp()
        self.room(A, line(1))
        self.done = []

    def go(self):
        with contextlib.redirect_stdout(io.StringIO()):
            why = db_lists.switch(self.dir, self.compare, lambda: self.done.append(1))
            self.assertTrue(until(lambda: not db_lists._SWITCHING, 60))
        return why or (db_lists._lists_status(self.dir).get("refused") or {}).get("why", "")

    def test_a_full_copy_the_round_trip_and_side_by_side_first(self):
        self.trusted()
        shutil.rmtree(self.dir / "backups")             # the copy made when the writing began
        self.assertEqual(self.go(), "")
        self.assertEqual(self.done, [1])
        self.assertTrue(db_lists.switched(self.dir))
        self.assertTrue(Path(self.status()["lists"]["switched"]["copy"]).is_file())
        db_lists.leave(self.dir)
        self.assertFalse(db_lists.switched(self.dir))

    def test_refused(self):
        self.assertIn("is off", self.go())
        self.trusted()
        with mock.patch.object(state_db, "FACTS", (99, state_db.FACTS[1])):
            self.assertIn("not compared with the files yet", self.go())
        self.assertTrue(state_db._WRITER.flush())
        self.sql("UPDATE facts SET state='{}'")
        self.check()
        hour = time.localtime(self.status()["lastCheck"]["at"]).tm_hour
        for at, name in ((hour, "nightly"), ((hour + 1) % 24, "last")):
            with mock.patch.object(state_db, "CHECK_HOUR", at):
                self.assertEqual(self.go(), f"The {name} check found 1 difference between the database and the files.")
        self.check()
        with mock.patch.object(db_lists, "_roundtrip", return_value="The round trip gave 1 back changed."):
            self.assertIn("round trip", self.go())
        with mock.patch.object(state_db, "full_copy", side_effect=OSError("disk full")):
            self.assertIn("disk full", self.go())
        with mock.patch.object(self.compare, "now", return_value=[{"field": "title"}]):
            self.assertIn("Side by side found 1 difference (first: title)", self.go())
        self.assertEqual(self.done, [])
        self.assertFalse(db_lists.switched(self.dir))

    def test_refused_while_stopped(self):
        self.trusted()
        with contextlib.redirect_stdout(io.StringIO()):
            state_db._WRITER.store.conn.close()
            self.saved(A)
            self.assertTrue(until(lambda: state_db.health(self.dir)["state"] == "stopped"))
        self.assertIn("stopped", self.go())

    def test_choosing_the_files_meanwhile_drops_it(self):
        self.trusted()
        go, at = threading.Event(), threading.Event()

        def slow(_folder):
            at.set()
            go.wait(10)
            return ""
        with mock.patch.object(db_lists, "_roundtrip", slow):
            self.assertEqual(db_lists.switch(self.dir, self.compare, lambda: self.done.append(1)), "")
            self.assertTrue(at.wait(30))
            self.assertEqual(db_lists.health(self.dir, "side", self.compare)["switching"], "check")
            db_lists.leave(self.dir)
            go.set()
            self.assertTrue(until(lambda: not any(t.name == "lists-switch" for t in threading.enumerate())))
        self.assertEqual(self.done, [])
        self.assertFalse(db_lists.switched(self.dir))

    def test_a_file_that_moves_does_not_fail_the_round_trip(self):
        self.fill()
        rebuild = state_db.rebuild

        def slow(*a, **kw):
            self.room(A, line(1), title="Newer than what was read")
            return rebuild(*a, **kw)
        with mock.patch.object(state_db, "rebuild", slow):
            out = state_db.roundtrip(self.dir)
        self.assertEqual((out["moving"], out["wrong"]), (2, []))        # the room and its log


class TheSetting(Hub):
    """PUT /api/settings and the health line."""

    req = test_experimental.HubTests.req
    setting, key = "readListsFrom", "lists"         # test_db_inbox.py: the Inbox's

    def reads(self):
        return dashboard.READ_SETTINGS[self.setting][0]()

    def setUp(self):
        super().setUp()
        self.page = True
        for on, name, value in ((dashboard, "SETTINGS_FILE", Path(self.tmp.name) / "state" / "settings.json"),
                                (experimental, "allowed", lambda: True),
                                (state_db, "switch", lambda *a, **k: None)):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)

    def put(self, value):
        st, body = self.req("PUT", "/api/settings", {self.setting: value})
        return st, body.get("message", "")

    def test_the_choices(self):
        dashboard.save_settings({"database": False})
        self.assertEqual(self.reads(), "files")
        self.assertEqual(self.put("side"), (409, "Saving to a database as well is off."))
        self.assertEqual(self.put("files")[0], 200)
        dashboard.save_settings({"experimental": True, "database": True})
        self.assertEqual(self.put("nonsense")[0], 400)
        self.assertEqual(self.put("side")[0], 200)
        self.assertEqual(self.reads(), "side")
        with mock.patch.object(db_lists, "switch", return_value="Not now."):
            self.assertEqual(self.put("database"), (409, "Not now."))
        self.assertEqual(self.reads(), "side")
        with mock.patch.object(db_lists, "switch", return_value="") as switch:
            self.assertEqual(self.put("database")[0], 200)
            self.assertEqual(dashboard.load_settings()[self.setting], "side")    # until its checks went well
            switch.call_args[0][2]()
        self.assertEqual(dashboard.load_settings()[self.setting], "database")
        self.assertEqual(self.reads(), "side")            # nothing says the checks were made
        with mock.patch.object(db_lists, "switched", return_value=True):
            self.assertEqual(self.reads(), "database")
        dashboard.save_settings({"database": False})
        self.assertEqual(self.reads(), "files")

    def test_a_request_refused_for_something_else_changes_nothing(self):
        dashboard.save_settings({"experimental": True, "database": True})
        with mock.patch.object(db_lists, "leave") as leave, mock.patch.object(db_lists, "switch", return_value="") as go, \
                mock.patch.object(dashboard, "agent_models_error", return_value="No such model."):
            for value in ("files", "side", "database"):
                self.assertEqual(self.put(value), (400, "No such model."))
            self.assertEqual((leave.called, go.called), (False, False))

    def test_the_writing_switched_off_asks_for_the_checks_again(self):
        folder = dashboard.DASHBOARD_DIR
        dashboard.save_settings({"experimental": True, "database": True, self.setting: "database"})
        db_lists._put_status(folder, self.key, switched={"at": 1.0, "copy": "x"})
        dashboard.switch_database()
        self.assertEqual(self.reads(), "database")
        dashboard.save_settings({"database": False})
        dashboard.switch_database()
        dashboard.save_settings({"database": True})
        self.assertEqual(self.reads(), "side")

    def test_page_or_po_only(self):
        dashboard.save_settings({"experimental": True, "database": True})
        self.page = False
        self.assertEqual(self.put("side")[0], 403)

    def test_the_health_line(self):
        self.assertEqual(self.req("GET", "/api/health")[1]["database"][self.key], {"from": "files"})

    def test_a_check_asked_for_answers_with_the_lists_too(self):
        dashboard.save_settings({"experimental": True, "database": True})
        with mock.patch.object(state_db, "check_now", return_value=True):
            st, body = self.req("POST", "/api/database", {"do": "check"})
        self.assertEqual((st, body["database"][self.key]), (200, {"from": "files"}))


class Later(unittest.TestCase):
    def test_another_answer_is_counted(self):
        with mock.patch.object(index_reader.changes, "note") as note, index_reader.list_reading():
            for key, had in (("same", {"a": 1}), ("other", {"a": 2})):
                self.assertTrue(index_reader.later(("k", key), lambda: {"a": 1}, had, f"session-{key}"))
            self.assertTrue(until(lambda: not index_reader._READING))
        self.assertEqual([c.args for c in note.call_args_list], [("sessions", "session-other")])

    def test_only_while_a_list_is_built_and_once_per_file(self):
        self.assertFalse(index_reader.later(("k", "x"), lambda: None))
        go, ran = threading.Event(), []
        with index_reader.list_reading():
            self.assertTrue(index_reader.later(("k", "a"), lambda: go.wait(10)))
            for _ in range(3):
                self.assertTrue(index_reader.later(("k", "b"), lambda: ran.append(1)))
            self.assertTrue(index_reader.later(("k", "c"), lambda: 1 / 0))
        self.assertFalse(index_reader.later(("k", "x"), lambda: None))
        with contextlib.redirect_stdout(io.StringIO()):
            go.set()
            self.assertTrue(until(lambda: not index_reader._READING))
        self.assertEqual(ran, [1])

    def test_a_file_that_grows_while_it_is_read_is_read_again(self):
        reading, go, size = threading.Event(), threading.Event(), [5]

        def work():
            n = size[0]
            reading.set()
            go.wait(10)
            return n
        with mock.patch.object(index_reader.changes, "note") as note, index_reader.list_reading():
            index_reader.later(("k", "grows"), work, 5, "s")
            self.assertTrue(reading.wait(10))
            size[0] = 10                                    # the last answer, and a list built just then
            index_reader.later(("k", "grows"), work, 5, "s")
            go.set()
            self.assertTrue(until(lambda: not index_reader._READING))
        self.assertEqual([c.args for c in note.call_args_list], [("sessions", "s")])


if __name__ == "__main__":
    unittest.main()

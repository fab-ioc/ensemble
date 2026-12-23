"""#496 (P547 step 11): a chat's messages and threads read from the database
are the files', a page at a time; anything wrong goes back to the files; side
by side logs what differs."""
import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import io
import json
import os
import sqlite3
import threading
import time
import urllib.parse
from unittest import mock

import dashboard
import db_chats
import db_lists
import durable
import points
import state_db
import threads
from tests import test_made_threads as tm
from tests.test_threads import http_get
from test_db_lists import A, B, Lists, TheSetting, line
from test_state_db import until

chatroom = dashboard.chatroom
MANY = 450


def log_of(n: int) -> str:
    """A chat with every kind of row a page picks out."""
    out = []
    for i in range(n):
        more = {}
        if i % 50 == 7:
            more = {"kind": "pomsg", "name": f"PO {i}", "fromProject": "p"}
        elif i % 50 == 9:
            more = {"asks": [{"question": f"Which {i}?", "options": [{"label": "a"}]}]}
        elif i % 50 == 11:
            more = {"kind": "notice", "noticeKind": "restart"}
        elif i % 50 == 13:
            more = {"text": 'he wrote "asks": [] and \U0001f600'}
        out.append(line(i, **{"text": f"words {i}", **more}))
    return "".join(out)


class Chats(Lists):
    """A state folder with the database on, the chats read from it."""

    def setUp(self):
        super().setUp()
        self.addCleanup(db_chats.close)
        db_lists._FELLS.clear()
        self.addCleanup(db_lists._FELLS.clear)
        self.mode = "database"
        self.chats = db_chats.Compare(lambda text: self.po.append(text) or True)
        for on, name, value in ((dashboard, "chats_from", lambda: self.mode), (dashboard, "CHATS_COMPARE", self.chats),
                                (threads, "is_threaded", lambda rid, projects=None: False)):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)

    def fell(self) -> int:
        return db_lists._fell(db_chats.KEY)["count"]

    def page(self, rid=A):
        room, rev, page = dashboard.chat_snapshot(rid)
        self.assertIsInstance(page, db_chats.Messages)
        return page

    def files(self, rid=A) -> list:
        return chatroom.get_room(rid)["messages"]


class Reading(Chats):
    def setUp(self):
        super().setUp()
        self.room(A, log_of(MANY), updatedAt=time.time())
        self.trusted()

    def test_it_is_the_files_list(self):
        page, files = self.page(), self.files()
        self.assertEqual((len(page), list(page), list(reversed(self.page()))), (MANY, files, files[::-1]))
        for cut in (slice(-30, None), slice(0, 10), slice(5, 5), slice(440, 900), slice(None, None, 7), slice(None)):
            self.assertEqual(self.page()[cut], files[cut], cut)
        self.assertEqual((self.page()[0], self.page()[-1]), (files[0], files[-1]))
        with self.assertRaises(IndexError):
            page[MANY]
        self.assertEqual(self.fell(), 0)

    def test_what_is_picked_out(self):
        files = self.files()
        for keep, among, args in ((lambda m: isinstance(m.get("asks"), list), chatroom.ROWS_CARDS, ()),
                                  (lambda m: m.get("kind") == "notice", chatroom.ROWS_NOTICES, ()),
                                  (lambda m: m.get("kind") == "pomsg", chatroom.ROWS_SAID, ()),
                                  (lambda m: m["id"] in ("m3", "m440"), chatroom.ROWS_IDS, ('["m3", "m440"]',))):
            for below in (None, 0, 200):
                want = chatroom.messages_where(files, keep, among, args, below)
                self.assertEqual(chatroom.messages_where(self.page(), keep, among, args, below), want)
                self.assertEqual(bool(want), below != 0)
        for mid, below in (("m0", None), ("m449", None), ("m449", 449), ("nope", None), ("m9", 10)):
            self.assertEqual(chatroom.message_index(self.page(), mid, below), chatroom.message_index(files, mid, below))
        self.assertEqual(chatroom.message_by_id(self.page(), "m13"), files[13])
        self.assertEqual(self.fell(), 0)

    def test_a_page_reads_only_its_rows(self):
        read = []
        rows = db_chats.Messages._rows

        def counted(m, *a, **k):
            got = rows(m, *a, **k)
            read.append(len(got))
            return got
        with mock.patch.object(db_chats.Messages, "_rows", counted):
            page = self.page()
            dashboard.room_window({"messages": page}, 30)
            dashboard.room_older_page(page, "m300", 30, "", "")
        self.assertLessEqual(sum(read), 30 + MANY // 50 + 30)

    def test_the_hubs_rows_of_a_long_page(self):
        """The speed check of #496 found every message since the page's oldest
        entry read and parsed, one step of SQLite each."""
        out = {"items": [{"timestamp": self.files()[20]["ts"]}]}
        want = dashboard.channel_hub_rows(dict(out), {"messages": self.files()})["hubRows"]
        self.assertEqual({m.get("kind") for m in want}, {"pomsg", "notice", "chat"})
        read, steps = [], []
        rows, ask = db_chats.Messages._rows, db_chats.Messages._ask

        def counted(m, *a, **k):
            got = rows(m, *a, **k)
            read.append(len(got))
            return got

        class Rows(list):
            def fetchone(self):
                return self[0]

        def stepped(m, look):
            def through(store):
                class Conn:
                    def execute(self, *a):
                        got = Rows(store.conn.execute(*a))
                        steps.append(len(got))
                        return got
                return look(mock.Mock(conn=Conn()))
            return ask(m, through)
        page = self.page()
        with mock.patch.object(db_chats.Messages, "_rows", counted), \
                mock.patch.object(db_chats.Messages, "_ask", stepped):
            got = dashboard.channel_hub_rows(dict(out), {"messages": page})["hubRows"]
        self.assertEqual(got, want)
        # The rows shown, and the few whose text only quotes the word.
        self.assertLessEqual(sum(read), len(want) + MANY // 50)
        self.assertEqual(steps, [1])
        self.assertEqual(self.fell(), 0)

    def test_the_pages_are_the_files(self):
        def both(ask):
            self.mode = "files"
            files = ask(dashboard.chat_snapshot(A)[2])
            self.mode = "database"
            self.assertEqual(ask(self.page()), files)
            return files
        for n in (0, 30, 1000):
            both(lambda p: dashboard.room_window({"messages": p}, n))
        both(lambda p: dashboard.lite_window({"messages": p}, 100, 3000))
        for before in ("m300", "m0", "nope"):
            both(lambda p: dashboard.room_pm_index(p, before))
            for more in ({}, {"upto": "m20"}, {"upto": "m290"}, {"upto": "nope"}, {"after": "m20"}, {"after": "m400"}):
                both(lambda p: dashboard.room_older_page(p, before, 30, more.get("upto", ""), "r", more.get("after", "")))
        self.assertEqual(self.fell(), 0)

    def without(self, *gone):
        """Those messages are taken back, in the files and the database."""
        log = "".join(s for s in log_of(MANY).splitlines(True) if json.loads(s)["id"] not in gone)
        self.room(A, log, updatedAt=time.time())
        state_db.note("chat", A, whole=True)
        self.assertTrue(state_db._WRITER.flush())

    def test_a_message_taken_back_meanwhile(self):
        old = self.files()
        reads = {"the last ones": lambda p: p[-10:], "the last": lambda p: p[-1], "all": list,
                 "backwards": lambda p: list(reversed(p)), "one": lambda p: p[200],
                 "a place": lambda p: chatroom.message_index(p, "m300"),
                 "the cards": lambda p: chatroom.messages_where(
                     p, lambda m: isinstance(m.get("asks"), list), chatroom.ROWS_CARDS)}
        pages = {name: self.page() for name in reads}
        self.without("m100", *(f"m{i}" for i in range(MANY - 5, MANY)))
        files = self.files()
        with contextlib.redirect_stdout(io.StringIO()):
            for name, read in reads.items():        # what there is now, never an error
                self.assertEqual(read(pages[name]), read(files), name)
                self.assertEqual(len(pages[name]), len(files), name)
        self.assertEqual((self.fell(), len(old)), (len(reads), MANY))

    def test_one_taken_back_while_the_chat_is_gone_through(self):
        for gone in ("m100", "m199", "m249", "m250", "m300"):
            for way in (iter, reversed):
                with self.subTest(gone=gone, way=way.__name__), contextlib.redirect_stdout(io.StringIO()):
                    self.without()
                    page, want = self.page(), [m["id"] for m in way(self.files())]
                    it = way(page)
                    seen = [next(it)["id"] for _ in range(200)]
                    self.without(gone)
                    seen += [m["id"] for m in it]
                    # one already given or read stays; no other is left out or given twice
                    self.assertIn(seen, (want, [m for m in want if m != gone]))

    def test_one_taken_back_between_two_reads(self):
        """The place of a message is another's then: a link, an older page and
        the PO messages above one are read at one moment (review 1)."""
        old = self.files()
        find = db_chats.Messages.index_of
        reads = [lambda p: chatroom.message_by_id(p, "m300"),
                 lambda p: dashboard.room_older_page(p, "m300", 30, "", "r"),
                 lambda p: dashboard.room_older_page(p, "m300", 30, "m20", "r"),
                 lambda p: dashboard.room_older_page(p, "m300", 30, "", "r", "m150"),
                 lambda p: dashboard.room_pm_index(p, "m300")]
        for i, read in enumerate(reads):
            self.without()
            page, cut = self.page(), []

            def found(m, *a):
                at = find(m, *a)
                if not cut:
                    cut.append(1)
                    self.without("m7")
                return at
            with self.subTest(i), mock.patch.object(db_chats.Messages, "index_of", found), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(read(page), read(old))
                self.assertTrue(cut)
                self.assertEqual(chatroom.message_by_id(page, "m301"), old[301])    # after it too

    def test_an_error_inside_a_moment_is_the_callers(self):
        page = self.page()
        with self.assertRaises(ValueError), page.moment():
            raise ValueError("mine")
        self.assertEqual((page[3]["id"], self.fell(), len(db_chats._FREE)), ("m3", 0, 1))

    def test_messages_added_meanwhile_do_not_change_it(self):
        page, files = self.page(), self.files()
        self.room(A, log_of(MANY + 5), updatedAt=time.time())
        self.saved(A)
        self.assertTrue(state_db._WRITER.flush())
        self.assertEqual((page[-10:], len(page)), (files[-10:], MANY))
        self.assertEqual(len(self.page()), MANY + 5)
        self.assertEqual(self.fell(), 0)

    def test_the_database_lost_meanwhile(self):
        page, files = self.page(), self.files()
        with contextlib.redirect_stdout(io.StringIO()):
            state_db.stop()
            self.assertEqual((page[-10:], page.index_of("m3")), (files[-10:], 3))
            self.assertEqual(dashboard.chat_snapshot(A)[2], files)
        self.assertGreater(self.fell(), 0)

    def test_no_connection_stays_open_when_the_writing_ends(self):
        """Windows renames no open file: a damaged database could not be put aside."""
        self.page()
        self.assertEqual(len(db_chats._FREE), 1)
        kept = db_chats._FREE[0][1]
        with contextlib.redirect_stdout(io.StringIO()):
            state_db._stopped(state_db._WRITER, "a test")
            for t in threading.enumerate():         # it empties the list first, then closes them
                if t.name == "state-database-stopped":
                    t.join(20)
        self.assertEqual(db_chats._FREE, [])
        with self.assertRaisesRegex(Exception, "closed"):
            kept.conn.execute("SELECT 1")

    def test_a_moment_is_its_threads_own(self):
        """A build in the background reads the same list: not on the
        connection of the request, which goes back when that is done."""
        page, files, checked, got = self.page(), self.files(), [], []
        check, inside, left = db_chats.Messages._check, threading.Event(), threading.Event()

        def build():
            with page.moment():
                got.append((page._store, page[3:5]))
                inside.set()
                left.wait(20)
                got.append((page._store, page[5:7]))
        with mock.patch.object(db_chats.Messages, "_check", lambda m, st: checked.append(st) or check(m, st)):
            with page.moment():
                mine = page._store
                t = threading.Thread(target=build)
                t.start()
                self.assertTrue(inside.wait(20))
                self.assertIs(page._store, mine)
            self.assertIsNone(page._store)
            left.set()
            t.join(20)
        self.assertEqual([g[1] for g in got], [files[3:5], files[5:7]])
        self.assertIs(got[0][0], got[1][0])
        self.assertIsNot(got[0][0], mine)
        self.assertEqual((checked, self.fell()), ([mine, got[0][0]], 0))

    def test_many_at_once(self):
        files, wrong = self.files(), []

        def read():
            for n in range(20):
                page = self.page()
                if page[n * 20:n * 20 + 9] != files[n * 20:n * 20 + 9]:
                    wrong.append(n)
        ts = [threading.Thread(target=read) for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual((wrong, self.fell()), ([], 0))
        self.assertLessEqual(len(db_chats._FREE), db_chats.KEEP_OPEN)


class Again(Chats):
    """A chat with nothing new is not looked up again (the speed check of
    #496: 19 ms a read against 12); whatever changed is never shown as it was."""

    def setUp(self):
        super().setUp()
        self.room(A, log_of(MANY), updatedAt=time.time())
        self.trusted()
        self.cards()

    def cards(self):
        """What a poll of the chat picks out; the same as the files have."""
        keep = lambda m: isinstance(m.get("asks"), list)       # noqa: E731
        got = chatroom.messages_where(self.page(), keep, chatroom.ROWS_CARDS)
        self.assertEqual(got, [m for m in self.files() if keep(m)])
        return got

    @contextlib.contextmanager
    def asked(self):
        """How often a connection of the database was taken."""
        reading, n = db_chats._reading, []

        def counted(*a, **k):
            n.append(1)
            return reading(*a, **k)
        with mock.patch.object(db_chats, "_reading", counted):
            yield n

    def saved(self, log):
        self.room(A, log, updatedAt=time.time())
        state_db.note("chat", A, whole=True)

    def test_nothing_new_asks_nothing(self):
        with self.asked() as n:
            for _ in range(3):
                self.cards()
        self.assertEqual((n, self.fell()), ([], 0))

    def test_what_changed_is_read_again(self):
        def edited(s):
            return s.replace("Which 409?", "Which 40 9?")

        def same_size(s):
            return s.replace("Which 409?", "Which 904?")
        whole = log_of(MANY)
        self.assertEqual(len(same_size(whole)), len(whole))
        added = line(MANY, asks=[{"question": "New?", "options": [{"label": "a"}]}])
        for name, log in (("edited", edited(whole)), ("edited to the same size", same_size(whole)),
                          ("added", whole + added), ("taken back", "".join(whole.splitlines(True)[:-60])),
                          ("as it was", whole)):
            with self.subTest(name):
                self.saved(log)
                with self.asked() as n:
                    self.cards()        # it compares with the files
                self.assertTrue(n)
        self.assertEqual(self.fell(), 0)

    def test_a_save_still_on_its_way_is_waited_for(self):
        """The database is asked before the wait, and once more after it."""
        self.saved(log_of(MANY) + line(MANY, text="new"))
        self.assertEqual(self.page()[-1]["text"], "new")
        self.assertEqual(self.fell(), 0)

    def test_a_repair_and_a_check_that_found_differences(self):
        with mock.patch.object(state_db, "_REPAIRS", state_db.repairs() + 1), self.asked() as n:
            self.cards()
        self.assertTrue(n)
        with mock.patch.object(state_db, "may_read", lambda: False), contextlib.redirect_stdout(io.StringIO()):
            self.assertIs(type(dashboard.chat_snapshot(A)[2]), list)
        self.assertEqual(self.fell(), 1)

    def test_the_database_let_go_of(self):
        db_chats.close()
        with self.asked() as n:
            self.cards()
        self.assertTrue(n)

    def test_little_is_kept(self):
        for i in range(db_chats.KNOWN_ASKED + 3):
            chatroom.messages_where(self.page(), lambda m: True, "seq=?", (i,))
        chatroom.messages_where(self.page(), lambda m: True, "seq>=?", (0,))
        rows = db_chats._KNOWN[A].rows
        self.assertEqual(len(rows), db_chats.KNOWN_ASKED)
        self.assertLessEqual(max(map(len, rows.values())), db_chats.KNOWN_ROWS)
        with mock.patch.object(db_chats, "KNOWN_MAX", 1):
            self.room(B, line(1), updatedAt=time.time())
            state_db.note("chat", B, whole=True)
            self.assertEqual(len(self.page(B)), 1)
        self.assertEqual(list(db_chats._KNOWN), [B])


class KeptText(Chats):
    """The settings and the database's status are asked for on every read."""

    def test_opened_again_only_when_changed(self):
        p = self.dir / "small.json"
        durable.write_text(p, "one")
        self.assertEqual(durable.read_kept(p), "one")
        p.write_text("two", encoding="utf-8")           # the same size, perhaps the same tick
        self.assertEqual(durable.read_kept(p), "two")
        os.utime(p, (time.time() - 60,) * 2)
        self.assertEqual(durable.read_kept(p), "two")
        with mock.patch.object(type(p), "read_text", side_effect=AssertionError("opened")):
            self.assertEqual(durable.read_kept(p), "two")
        durable.write_text(p, "six")
        self.assertEqual(durable.read_kept(p), "six")
        p.unlink()
        with self.assertRaises(FileNotFoundError):
            durable.read_kept(p)

    def test_a_damaged_status_gives_the_copy_before_it(self):
        p = self.dir / "d" / state_db.STATUS_NAME
        durable.write_text(p, '{"a": 1}')
        durable.write_text(p, "{cut", keep_prev=True)
        self.assertEqual(state_db.read_status(p.parent), {"a": 1})


class NotNow(Chats):
    def shown(self, rid=A):
        with contextlib.redirect_stdout(io.StringIO()):
            return dashboard.chat_snapshot(rid)[2]

    def test_a_damaged_line(self):
        self.room(A, line(1) + "{cut\n" + line(2), updatedAt=time.time())
        self.trusted()
        self.assertEqual([m["id"] for m in self.shown()], ["m1", "m2"])
        self.assertEqual(self.fell(), 1)

    def test_the_old_form_without_a_log(self):
        self.room(A, updatedAt=time.time(), messages=[json.loads(line(1))])
        self.trusted()
        self.assertEqual([m["id"] for m in self.shown()], ["m1"])

    def test_no_message_and_no_room(self):
        self.room(A, "", updatedAt=time.time())
        self.trusted()
        self.assertEqual((list(self.shown()), dashboard.chat_snapshot(B)), ([], (None, "", [])))

    def test_the_log_cannot_be_looked_at(self):
        self.room(A, log_of(20), updatedAt=time.time())
        self.trusted()
        self.assertIsInstance(dashboard.chat_snapshot(A)[2], db_chats.Messages)
        stat = state_db._stat

        def refused(p):
            if p.name.endswith(".jsonl"):
                raise PermissionError("in use")
            return stat(p)
        with mock.patch.object(state_db, "_stat", refused):
            page = dashboard.chat_snapshot(A)[2]
        self.assertEqual((type(page), page), (list, self.files()))

    def test_a_save_the_database_did_not_hear_of(self):
        self.room(A, line(1), updatedAt=time.time())
        self.trusted()
        self.room(A, line(1) + line(2), updatedAt=time.time())
        self.assertEqual([m["id"] for m in self.shown()], ["m1", "m2"])
        self.assertEqual(self.fell(), 1)

    def test_a_finished_tasks_chat_is_not_read_whole(self):
        self.room(A, log_of(300), workflow="done")
        self.trusted()
        chatroom.list_rooms()
        with mock.patch.object(chatroom, "_full_room", side_effect=AssertionError("read whole")):
            room, _rev, page = dashboard.chat_snapshot(A)
            self.assertNotIn(chatroom.CARD_KEY, room)
            self.assertIs(room["messages"], page)
            self.assertEqual((len(page), page[-1]["id"]), (300, "m299"))
        self.mode = "files"
        whole, _rev, files = dashboard.chat_snapshot(A)
        self.assertEqual({**room, "messages": list(page)}, {**whole, "messages": files})


class TheIndexLock(Chats):
    def test_it_is_free_while_a_finished_chat_is_read(self):
        """Every list waits for it: a page of links to finished chats stalled them."""
        self.room(A, log_of(300), workflow="done")
        self.trusted()
        chatroom.list_rooms()
        self.sql("UPDATE messages SET id=NULL WHERE chat=? AND id='m1'", A)     # the database's answer falls back
        read, free = chatroom._read, []

        def reading(rid):
            def look():
                if chatroom._INDEX_LOCK.acquire(timeout=1):
                    chatroom._INDEX_LOCK.release()
                    free.append(True)
                else:
                    free.append(False)
            t = threading.Thread(target=look)
            t.start()
            t.join()
            return read(rid)
        asked = {"link": lambda: self.assertEqual(dashboard.resolve_message_ref(A, "m7")["id"], "m7"),
                 "channel": lambda: self.assertEqual(http_get(f"/api/room/channel?id={A}")[0], 409),
                 "thread": lambda: self.assertEqual(http_get(f"/api/room/thread?id={A}")[0], 409),
                 "side by side": lambda: self.chats._chat(A)}
        for mode in ("files", "side", "database"):
            for name, ask in asked.items():
                self.mode = mode
                chatroom._FULL.clear()
                free.clear()
                with self.subTest(mode=mode, asked=name), mock.patch.object(chatroom, "_read", reading), \
                        mock.patch.object(self.chats, "soon"), \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.suppress(db_lists.NotNow):
                    ask()
                with self.subTest(mode=mode, asked=name):
                    self.assertEqual(free, [True])


class SideBySide(Chats):
    def setUp(self):
        super().setUp()
        self.mode = "side"
        self.room(A, log_of(300), updatedAt=time.time())
        self.room(B, line(1), workflow="done")
        self.trusted()

    def log(self):
        p = self.dir / db_chats.LOG_NAME
        return [json.loads(s) for s in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def test_nothing_differs(self):
        self.assertEqual((self.chats.now(), self.log()), ([], []))
        self.assertEqual(self.status()["chats"]["side"]["compared"], 2)

    def test_a_chat_shown_is_compared(self):
        room, _rev, page = dashboard.chat_snapshot(A)
        self.assertIsInstance(page, list)
        self.assertTrue(until(lambda: A in self.chats.equal))
        self.assertNotIn(B, self.chats.equal)

    def test_a_difference_is_logged_and_told_once(self):
        self.sql("UPDATE messages SET body=replace(body, 'words 250', 'other') WHERE chat=? AND id='m250'", A)
        for _ in range(2):
            found = self.chats.now()
            self.assertEqual([(d["room"], d["field"]) for d in found], [(A, "message m250.text")])
        self.assertEqual((len(self.log()), len(self.po)), (1, 1))
        self.assertIn(f"chat `{A}`", self.po[0])
        text = db_lists.differences_text(self.dir, db_chats.LOG_NAME, "chats")
        self.assertIn(f"chat {A}, message m250.text", text)
        self.assertIn("in the chats", text)

    def test_the_switch_is_its_own(self):
        done = []
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(db_lists.switch(self.dir, self.chats, lambda: done.append(1)), "")
            self.assertTrue(until(lambda: not db_lists._SWITCHING, 30))
        self.assertEqual(done, [1])
        self.assertTrue(db_lists.switched(self.dir, "chats"))
        self.assertFalse(db_lists.switched(self.dir))
        db_lists.leave(self.dir, "chats")
        self.assertFalse(db_lists.switched(self.dir, "chats"))

    def test_chats_wait_while_there_is_nothing_to_compare_with(self):
        self.chats.want.add(A)
        with mock.patch.object(db_lists, "_settled", side_effect=db_lists.NotNow("later")):
            with self.assertRaises(db_lists.NotNow):
                self.chats._once()
        self.assertEqual(self.chats.want, {A})
        self.chats._once()
        self.assertEqual((self.chats.want, A in self.chats.equal), (set(), True))

    def in_background(self):
        self.chats.next = 0.0
        self.chats.soon(A)
        self.assertTrue(until(lambda: self.chats.next and not self.chats.lock.locked(), 20))

    def test_a_database_that_cannot_be_read_does_not_look_clean(self):
        for text, times in (("database is locked", 0), ("disk I/O error", 1)):
            db_chats.close()
            with self.subTest(text), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(state_db, "Store", side_effect=sqlite3.OperationalError(text)):
                self.in_background()
                self.in_background()
                self.assertEqual([(d["what"], d["field"]) for d in self.log()], [("database", "(not read)")] * times)
                self.assertEqual(len(self.po), times)
        self.assertIn(A, self.chats.want)                       # compared when it can be read again
        self.in_background()
        self.assertIn(A, self.chats.equal)

    def test_a_row_that_cannot_be_read_says_so(self):
        self.sql("UPDATE messages SET body='{cut' WHERE chat=? AND id='m250'", A)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(db_lists.NotRead, "was not read"):
            self.chats.now()

    def test_a_chat_that_cannot_be_compared_is_counted(self):
        self.sql("UPDATE messages SET id=NULL WHERE chat=? AND id='m1'", B)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            db_lists.switch(self.dir, self.chats, lambda: None)
            self.assertTrue(until(lambda: not db_lists._SWITCHING, 30))
        self.assertEqual(self.status()["chats"]["switched"]["notCompared"], 1)
        self.assertIn("1 not compared, read from the files", out.getvalue())


class OnThePage(tm.MadeThreads):
    """The threads' own tests with the chats read from the database, and
    each request answered from both."""

    def setUp(self):
        self.mode = "files"
        p = mock.patch.object(dashboard, "chats_from", lambda: self.mode)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(db_chats.close)
        db_lists._FELLS.clear()
        for name, value in (("_NEXT_CHECK", 0.0), ("MERGE_S", 0.0)):
            p = mock.patch.object(state_db, name, value)
            p.start()
            self.addCleanup(p.stop)
        super().setUp()
        self.addCleanup(state_db.stop)      # before the folder goes: it writes there
        folder = dashboard.DASHBOARD_DIR
        with contextlib.redirect_stdout(io.StringIO()):
            state_db.switch(True, folder, lambda text: True)
            self.assertTrue(until(lambda: state_db._WRITER and state_db._WRITER.ready))
            self.assertTrue(until(state_db.may_read, 20))
        self.mode = "database"

    def test_each_request_is_the_same_from_both(self):
        self.make([self.m("Make the chart"), self.m("Re P1"), "c0ffee01"])
        tid = urllib.parse.quote("m:" + self.m("Make the chart"))
        rid, asked = self.rid, []
        urls = [f"/api/room?id={rid}", f"/api/room?id={rid}&n=2", f"/api/room?id={rid}&lite=1&n=2",
                f"/api/room?id={rid}&before=c0ffee01&n=2", f"/api/room/channel?id={rid}&n=50",
                f"/api/room/channel?id={rid}&n=1&upto=c0ffee01", f"/api/room/channel?id={rid}&n=1&threads=1",
                f"/api/room/thread?id={rid}&t={tid}", f"/api/room/thread?id={rid}&t={tid}&n=1&upto=c0ffee01"]

        def answers(mode):
            self.mode = mode
            threads.forget()
            threads.build(rid)
            out = []
            for url in urls:
                status, got = http_get(url)
                self.assertEqual(status, 200, url)
                out.append({k: v for k, v in got.items() if k not in ("statusSig", "progress")})
            return out
        answers("files")
        build = db_chats.thread_records
        with mock.patch.object(db_chats, "thread_records", lambda r: asked.append(r) or build(r)):
            held = answers("database")
        self.assertEqual((asked, db_lists._fell("chats")["count"]), ([rid], 0))
        for url, a, b in zip(urls, answers("files"), held):
            self.assertEqual(a, b, url)
        self.assertEqual([m["id"] for m in held[-1]["hubRows"]], ["c0ffee01"])

    def test_the_messages_since_a_cursor(self):
        _st, first = http_get(f"/api/room?id={self.rid}&n=2")
        chatroom.post_message(self.rid, "claude", "One more", to="user")
        url = f"/api/room?id={self.rid}&n=2&cursor={urllib.parse.quote(first['revision'])}"
        st, got = http_get(url)
        self.assertEqual((st, got.get("delta"), [m["text"] for m in got["messages"]]), (200, True, ["One more"]))
        self.assertEqual(got["total"], first["window"]["total"] + 1)

    def test_a_link_to_a_message(self):
        got = dashboard.resolve_message_ref(self.rid, "c0ffee01")
        self.mode = "files"
        self.assertEqual(got, dashboard.resolve_message_ref(self.rid, "c0ffee01"))
        self.assertEqual(got["text"], "About the chart")

    def test_the_records_are_as_the_files_give_them(self):
        self.make([self.m("Make the chart"), self.m("Re P1")])
        self.assertEqual(dashboard.chat_records(self.rid), (points.load(self.rid), threads.load_side(self.rid)))

    def test_who_closed_a_card_is_in_both(self):
        """#517: the hub's close and its reason come from the database as from the file."""
        points.close_ask(self.rid, "c0ffee01", 0, "Sample is down.", 100.0, hub_why="over")
        points.close_ask(self.rid, "c0ffee01", 1, "Which one?", 101.0)
        held = db_chats.thread_records(self.rid)[0]
        self.assertEqual(held, points.load(self.rid))
        got = held["asks"]["c0ffee01"]
        self.assertEqual([(got[n]["closedBy"], got[n].get("closedWhy")) for n in "01"], [("hub", "over"), ("person", None)])

    def test_a_thread_renamed_while_its_records_are_read(self):
        """The name is applied to the index that build made (review 1)."""
        self.make([self.m("Make the chart"), self.m("Re P1")])
        tid, read = "m:" + self.m("Make the chart"), dashboard.chat_records

        def renamed(rid):
            got = read(rid)
            side = threads.load_side(rid)
            side["names"][tid] = "Named meanwhile"      # threads.rename, in another request
            threads._save_side(rid, side)
            return got
        threads.forget()
        with mock.patch.object(threads, "RECORDS", renamed):
            idx = threads.build(self.rid)
        self.assertEqual(threads._names_now(self.rid, idx)["threads"][tid]["title"], "Named meanwhile")


class TheChatsSetting(TheSetting):
    """The lists' tests of the setting hold for the chats' row too."""

    def put(self, value):
        st, body = self.req("PUT", "/api/settings", {"readChatsFrom": value})
        return st, body.get("message", "")

    def test_the_choices(self):
        dashboard.save_settings({"experimental": True, "database": True})
        self.assertEqual(self.put("nonsense")[0], 400)
        self.assertEqual(self.put("side")[0], 200)
        self.assertEqual((dashboard.chats_from(), dashboard.lists_from()), ("side", "files"))
        with mock.patch.object(db_lists, "switch", return_value="") as switch:
            self.assertEqual(self.put("database")[0], 200)
            self.assertIs(switch.call_args[0][1], dashboard.CHATS_COMPARE)
            switch.call_args[0][2]()
        self.assertEqual(dashboard.chats_from(), "side")            # nothing says the checks were made
        with mock.patch.object(db_lists, "switched", lambda folder, key, status=None: key == "chats"):
            self.assertEqual((dashboard.chats_from(), dashboard.lists_from()), ("database", "files"))

    def test_the_writing_switched_off_asks_for_the_checks_again(self):
        dashboard.save_settings({"experimental": True, "database": True, "readChatsFrom": "database"})
        db_lists._put_status(dashboard.DASHBOARD_DIR, "chats", switched={"at": 1.0, "copy": "x"})
        self.assertEqual(dashboard.chats_from(), "database")
        dashboard.save_settings({"database": False})
        dashboard.switch_database()
        dashboard.save_settings({"database": True})
        self.assertEqual(dashboard.chats_from(), "side")

    def test_the_health_line(self):
        self.assertEqual(self.req("GET", "/api/health")[1]["database"]["chats"], {"from": "files"})


del Lists, TheSetting       # imported, not run again here

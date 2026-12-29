"""#495 (P547 step 10): the Inbox and "needs you" read from the database are
what the files give, for every kind of chat; side by side finds a planted
difference; anything the database cannot answer is answered by the files."""
import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import io
import json
import random
import sqlite3
import threading
import time
import unittest
from unittest import mock

import dashboard
import db_inbox
import db_lists
import state_db
import test_db_lists
from test_db_lists import A, B, C, D, E, Lists
from test_state_db import until

chatroom, points = dashboard.chatroom, dashboard.points
asks, attention, inbox = dashboard.asks, dashboard.attention, dashboard.inbox
PO, OLD = "room-000000a0", "room-000000b0"
NOW = time.time()
ASK = "Which one?\n\nAsk: Which colour?\n- Red\n- Blue"


def msg(n, who="claude", text="words", to="all", **more) -> dict:
    return {"id": f"m{n}", "ts": NOW - 5000 + n, "from": who, "to": to,
            "kind": "human" if who == "user" else "chat", "text": text, **more}


def report(n, kind, text="It is so.", **more) -> dict:
    return msg(n, text=text, kind="report", reportKind=kind, to="user", **more)


def log(*msgs) -> str:
    return "".join(json.dumps(m) + "\n" for m in msgs)


def forget() -> None:
    """All that is kept between two builds: each way works it out by itself."""
    for kept in (attention._SUMMARY_CACHE, attention._COLD_HUMAN, asks._ROOM_CACHE, asks._CARDS, asks._OPEN,
                 asks._REPS, asks._SID_CACHE, asks._SID_CARDS, asks._MULTI, asks._SINCE,
                 points._CACHE, points._LAST_DECISIONS, inbox._COLD_THREADS):
        kept.clear()
    attention._result = (0.0, {})
    asks.forget()
    inbox.forget()


class Inbox(Lists):
    """A hub with an Inbox: a project with its PO, and tasks."""

    def setUp(self):
        super().setUp()
        self.way = "files"
        for on, name, value in ((db_inbox, "mode", lambda: self.way), (db_inbox, "COMPARE", None),
                                (db_inbox, "_PAUSED", {"until": 0.0}), (db_lists, "_FELLS", {}),
                                (dashboard, "SESSION_PROJECTS_FILE", self.dir / "session_projects.json"),
                                (dashboard, "LABELS_FILE", self.dir / "labels.json"),
                                (dashboard, "load_live", lambda: []),
                                (points, "_dir", lambda: self.dir / "points")):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)
        for mod in (attention, asks, points, inbox, dashboard.threads):     # another test file binds its own
            mod.bind(dashboard)
        forget()
        self.addCleanup(forget)
        self.sides = db_inbox.Compare(dashboard._asked_in, lambda text: self.po.append(text) or True)

    def chat(self, rid, *msgs, **more):
        more = {"updatedAt": NOW - 10, "status": "active", "launched": True, **more}
        return self.room(rid, log(*msgs), **more)

    def ledger(self, rid, *pts, **more):
        self.put(f"points/{rid}.json", json.dumps({**points._empty(rid), "next": 99, "points": list(pts), **more}))

    def point(self, n, mid, state="open", **more):
        return {"id": f"P{n}", "n": n, "mid": mid, "text": f"point {n}", "createdAt": NOW - 4000, "state": state,
                "stateAt": NOW - 3000, "answers": [], **more}

    def built(self, way) -> dict:
        self.way = way
        forget()
        out = {}

        def ready():
            nonlocal out
            inbox.forget()
            asks.forget()
            out = inbox.build(debug=True, now=NOW)
            return not out.get("pending")
        self.assertTrue(until(ready, 20))
        self.assertEqual(out["errors"], [])
        # Equal times have no order of their own: the files' is the folder's listing.
        for part, order in (("rows", lambda r: (inbox.KIND_ORDER.get(r["kind"], 9), -r["since"])),
                            ("dropped", lambda d: -float(d.get("since") or 0))):
            self.assertEqual(out[part], sorted(out[part], key=order))
            out[part].sort(key=lambda r: (order(r), json.dumps(r, sort_keys=True)))
        rooms = attention._room_summaries()
        needs = {k: v for k, v in attention.snapshot().items() if k != "generatedAt"}
        needs["items"] = sorted(needs["items"], key=lambda i: json.dumps(i, sort_keys=True))
        return {"inbox": out, "needs": needs, "rooms": sorted(rooms, key=lambda s: s["id"]),
                "cards": {s["id"]: asks.open_cards(s) for s in rooms}}

    def alike(self) -> dict:
        """What both ways give, the database's really read there."""
        files = self.built("files")
        fell, read = db_lists._fell(db_inbox.KEY)["count"], []
        real = db_inbox._read
        with mock.patch.object(db_inbox, "_read", lambda *a, **k: read.append(1) or real(*a, **k)):
            held = self.built("database")
        self.way = "files"
        self.assertTrue(read)
        self.assertEqual(db_lists._fell(db_inbox.KEY)["count"], fell)
        self.assertIsNone(db_lists.first_difference(files, held))
        self.assertEqual(files, held)
        return held["inbox"]

    def world(self):
        """One of every kind."""
        self.project("One", poRoomId=PO)
        self.chat(PO, msg(1, "user", "Do it"), msg(2, text="Re P1: done.\n\n" + ASK), msg(3, text="more"), title="PO")
        self.ledger(PO, self.point(1, "m1", "delivered", answers=[{"mid": "m2", "said": "done", "at": NOW - 4998}]),
                    self.point(2, "m9"))
        self.chat(A, msg(1, "user", "Go"), msg(2, "claude", ASK, "user"), msg(3, "x", "later"))
        self.chat(B, msg(1), report(2, "question", "May I?"), msg(3, "x"))
        self.chat(C, msg(1, "claude", ASK), msg(2, "user", "Blue"), report(3, "completed", "All done."))
        self.chat(D, msg(1), report(2, "blocked", "No way in."), msg(3, "user", "ok"), updatedAt=NOW - 20)
        self.chat(E, msg(1, "claude", ASK, "user"), workflow="done", status="ended", endedAt=5.0, updatedAt=5.0)
        # the old form, and messages in the room file beside the log
        self.room(OLD, updatedAt=NOW - 30, status="active", launched=True,
                  messages=[msg(1, "user", "Go"), msg(2, text=ASK, to="user")])
        self.chat("room-000000b1", msg(1), msg(2, "user"), messages=[msg(2, "user"), msg(7, text=ASK, to="user")])
        # tasks of the project: their asks go to its PO, but for one meant for the person
        self.chat("room-000000b3", msg(1, text=ASK, to="user"), report(2, "blocked"), projectId="proj-One")
        self.chat("room-000000b4", msg(1, text=ASK, to="user", askAudience="user"), projectId="proj-One")
        self.room("room-000000b2", updatedAt=NOW, status="active")


class Same(Inbox):
    def test_every_kind_of_chat(self):
        self.world()
        self.trusted()
        rows = self.alike()["rows"]
        self.assertLessEqual({PO, A, C, OLD, "room-000000b1"}, {r["roomId"] for r in rows})
        self.assertIn("room-000000b4", {r["roomId"] for r in rows})
        self.assertFalse({E, "room-000000b3"} & {r["roomId"] for r in rows})

    def test_what_is_answered_closed_and_written(self):
        self.world()
        self.trusted()
        before = {r["id"] for r in self.alike()["rows"]}
        self.ledger(A, asks={"m2": {"0": {"option": "Red", "at": NOW}}})
        self.saved(A, "points")
        rows = {r["id"] for r in self.alike()["rows"]}
        self.assertLess(rows, before)
        self.chat(A, msg(1, "user", "Go"), msg(2, "claude", ASK, "user"), msg(3, "x", "later"),
                  msg(4, "claude", "And?\n\nAsk: Ship it?\n- Yes\n- No", "user"), updatedAt=NOW - 5)
        self.saved(A)
        self.assertIn((A, "m4"), {(r["roomId"], r["mid"]) for r in self.alike()["rows"]})
        self.ledger(PO, decisionsClearedAt=NOW)
        self.saved(PO, "points")
        self.assertNotIn((PO, "m2"), {(r["roomId"], r["mid"]) for r in self.alike()["rows"]})
        (self.dir / f"rooms/{C}.json").unlink()
        (self.dir / f"rooms/messages/{C}.jsonl").unlink()
        self.saved(C)
        self.assertNotIn(C, {r["roomId"] for r in self.alike()["rows"]})

    def test_long_random_chats(self):
        texts = ["words", ASK, "Re P2: see.\n\nAsk: Ship it?", "Ask (open): What name?", "Should I go on?", ""]
        r = random.Random(495)
        self.project("One", poRoomId=PO)
        for k in range(12):
            msgs = []
            for n in range(120):
                who = r.choice(["claude", "claude", "claude", "x", "ensemble", "user"] if k % 3 else ["claude", "x"])
                if who == "claude" and r.random() < .2:
                    msgs.append(report(n, r.choice(["completed", "question", "blocked", "update", "progress"]), r.choice(texts)))
                else:
                    msgs.append(msg(n, who, r.choice(texts), r.choice(["all", "user", "x"])))
            more = {"projectId": "proj-One"} if k % 4 == 3 else {}
            self.chat(PO if not k else f"room-000000c{k:x}", *msgs, updatedAt=NOW - k, **more)
        self.trusted()
        self.assertGreater(len(self.alike()["rows"]), 5)
        read = db_inbox._read(db_inbox._index)
        self.assertTrue(any(len(e["room"]["messages"]) < e["room"]["messages"].total for e in read))

    def test_a_chat_unchanged_is_not_read_again(self):
        self.world()
        self.trusted()
        self.way = "database"
        db_inbox.room_index()
        read, real = [], db_inbox._messages
        self.chat(A, msg(1, "user", "Go"))
        self.saved(A)
        with mock.patch.object(db_inbox, "_messages", lambda c, rid, *more: read.append(rid) or real(c, rid, *more)):
            db_inbox.room_index()
            db_inbox.room_index()
        self.assertEqual(read, [A])

    def test_a_chat_that_changes_parses_only_what_is_new(self):
        self.world()
        self.trusted()
        self.way = "database"
        db_inbox.room_index()
        first = [msg(1, "user", "Go"), msg(2, "claude", ASK, "user"), msg(3, "x", "one")]

        def texts(*msgs):
            """The chat has these now: what is parsed for it, and what the Inbox reads."""
            self.chat(A, *msgs)
            self.saved(A)
            with mock.patch.object(db_inbox, "state_db", mock.Mock(wraps=state_db)) as theirs:
                room = db_inbox.room(A)
            parsed = sorted(json.loads(c.args[0])["id"] for c in theirs._parsed.call_args_list)
            return parsed, [(m["id"], m["text"]) for m in room["messages"]]

        self.assertEqual(texts(*first), (["m1", "m2", "m3"], [("m1", "Go"), ("m2", ASK), ("m3", "one")]))
        self.assertEqual(texts(*first, msg(4, text="two"))[0], ["m4"])
        # a message written over in its place is read as it is now
        first[1] = msg(2, "claude", ASK.replace("Blue", "Green"), "user")
        got = texts(*first, msg(4, text="two"))
        self.assertEqual(got[0], ["m2"])
        self.assertIn(("m2", first[1]["text"]), got[1])
        self.assertEqual(texts(msg(9, text="new"))[1], [("m9", "new")])

    def test_the_first_task_index_reads_no_chat_whole(self):
        self.world()
        self.trusted()

        def index(way):
            self.way = way
            with mock.patch.dict(dashboard._TASK_INDEX, clear=True), \
                    mock.patch.object(dashboard, "_TASK_INDEX_LIST", [[]]), \
                    mock.patch.object(dashboard, "TASK_INDEX_FRESH_S", 0.0), \
                    mock.patch.object(chatroom, "get_room", wraps=chatroom.get_room) as whole:
                out = sorted(dashboard._task_index(), key=lambda e: e["id"])
            return out, [c.args[0] for c in whole.call_args_list]

        files, read = index("files")
        self.assertEqual(sorted(read), [e["id"] for e in files])
        self.assertGreater(len(files), 5)
        self.assertEqual(index("database"), (files, []))
        # a file the database does not have as it is now is read itself
        head = self.dir / "rooms" / f"{A}.json"
        head.write_text(json.dumps({**json.loads(head.read_text()), "title": "written past the hub"}))
        got, read = index("database")
        self.assertEqual(read, [A])
        self.assertIn("written past the hub", [e["title"] for e in got])

    def test_a_message_taken_back_while_the_chat_is_read(self):
        self.chat(A, msg(1, "user", "Go"), msg(2, text=ASK, to="user"), msg(3, "x", "later"))
        self.trusted()
        self.way = "database"
        real, once = db_inbox._messages, []

        def messages(*a):
            if not once:                        # between the facts and the messages
                once.append(self.chat(A, msg(1, "user", "Go"), msg(3, "x", "later")))
                state_db.note("chat", A, True)
                self.assertIsNotNone(state_db.reader(10))
            return real(*a)
        with mock.patch.object(db_inbox, "_messages", messages):
            self.assertEqual([m["id"] for m in db_inbox.room(A)["messages"]], ["m1", "m2", "m3"])
            self.assertEqual([m["id"] for m in db_inbox.room(A)["messages"]], ["m1", "m3"])

    def test_whether_a_message_is_there_is_asked_of_all_of_them(self):
        self.chat(A, msg(1), msg(2, "user"), msg(3, "user"), messages=[msg(8)])
        self.trusted()
        self.way = "database"
        msgs = db_inbox.room(A)["messages"]
        self.assertNotIn("m1", [m["id"] for m in msgs])
        want = {"m1": True, "m8": True, "m99": False}
        self.assertEqual({m: msgs.holds(m) for m in want}, want)
        with mock.patch.object(db_lists, "_settled", side_effect=db_lists.NotNow("no")):    # then the files say it
            self.assertEqual({m: msgs.holds(m) for m in want}, want)
        self.assertIsNone(db_inbox.room("room-0000dead"))


class Ledgers(Inbox):
    def both(self, rid=A) -> dict:
        self.way = "files"
        points._CACHE.clear()
        files = db_inbox.ledger(rid)
        self.way = "database"
        self.assertEqual(files, db_inbox.ledger(rid))
        self.assertEqual(db_lists._fell(db_inbox.KEY)["count"], 0)
        return files

    def test_an_answer_read_while_it_is_saved_is_not_the_one_before(self):
        # Whoever is woken by any part of the save reads this save, not the one before it, and keeps that.
        self.chat(A, msg(1, "user", "Go"), msg(2, "claude", ASK, "user"))
        self.ledger(A)
        self.trusted()
        self.way = "database"
        forget()
        summary = {"id": A}
        self.assertEqual(len(asks.open_cards(summary)), 1)
        led = points.load(A)
        led["asks"] = {"m2": {"0": {"answer": "Red", "at": NOW}}}
        seen = []

        def look(*_a, **_k):
            t = threading.Thread(target=lambda: seen.append(len(asks.open_cards(summary))))
            t.start()
            t.join(20)
        for on, name in ((dashboard, "invalidate_session_listing"), (dashboard.changes, "note")):
            p = mock.patch.object(on, name, look)
            p.start()
            self.addCleanup(p.stop)
        points._save(A, led)
        self.assertGreater(len(seen), 1)
        self.assertEqual(set(seen), {0})
        self.assertEqual(asks.open_cards(summary), [])

    def test_none_changed_and_removed(self):
        self.chat(A, msg(1))
        self.trusted()
        self.assertEqual(self.both(), {})
        for n in (1, 2):
            self.ledger(A, *[self.point(k, "m1") for k in range(n)])
            self.saved(A, "points")
            self.assertEqual(len(self.both()["points"]), n)
        (self.dir / f"points/{A}.json").unlink()
        self.saved(A, "points")
        self.assertEqual(self.both(), {})

    def test_damaged_the_files_say_it(self):
        self.chat(A, msg(1))
        good = json.dumps({**points._empty(A), "points": [self.point(1, "m1")]})
        self.put(f"points/{A}.json.prev", good)
        self.trusted()
        self.assertEqual(len(self.both()["points"]), 1)         # only the version before it
        self.put(f"points/{A}.json", "{not json")
        self.saved(A, "points")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(self.both()["points"]), 1)

    def test_an_unchanged_one_is_not_read_again(self):
        self.chat(A, msg(1))
        self.ledger(A, self.point(1, "m1"))
        self.trusted()
        self.way = "database"
        first = db_inbox.ledger(A)
        self.chat(B, msg(1))                    # the database is written, this ledger is not
        self.saved(B)
        self.assertIs(db_inbox.ledger(A), first)


class Falls(Inbox):
    def test_the_files_answer_and_it_waits_before_it_asks_again(self):
        self.world()                            # the database is off
        want = self.built("files")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertEqual(self.built("database"), want)
        fell = db_lists._fell(db_inbox.KEY)
        self.assertGreater(fell["count"], 0)
        self.assertEqual(db_lists._fell("lists")["count"], 0)
        with mock.patch.object(db_inbox, "_read", side_effect=AssertionError("asked again")):
            db_inbox._PAUSED["until"] = time.monotonic() + 60
            db_inbox.room_index()
            db_inbox.ledger(PO)
        db_inbox._PAUSED["until"] = 0.0
        self.trusted()
        self.alike()                            # and back by itself

    def test_a_database_that_fails_while_it_is_read(self):
        self.world()
        self.trusted()
        self.way = "database"
        with mock.patch.object(db_inbox, "_messages", side_effect=sqlite3.OperationalError("disk I/O error")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(db_inbox.room_index()), len(chatroom.room_index()))
        self.assertEqual(db_lists._fell(db_inbox.KEY)["count"], 1)

    def test_facts_that_are_not_what_the_hub_wrote(self):
        self.world()
        want = self.built("files")
        self.trusted()
        for state in ("{", "[]", "{}", '{"turns": 1, "inbox": {}}', '{"turns": 1, "inbox": {"n": "x"}}'):
            with self.subTest(state=state), contextlib.redirect_stdout(io.StringIO()):
                self.sql("UPDATE facts SET state=? WHERE chat=?", state, A)
                db_lists.close()
                db_inbox._PAUSED["until"] = 0.0
                n = db_lists._fell(db_inbox.KEY)["count"]
                self.assertEqual(self.built("database"), want)
                self.assertGreater(db_lists._fell(db_inbox.KEY)["count"], n)

    def test_whether_a_message_is_there_waits_without_the_lock(self):
        self.world()
        self.trusted()
        self.way = "database"
        got = db_inbox.room(A)["messages"]
        real, free = db_lists._settled, []

        def settled(trusted):
            t = threading.Thread(target=lambda: free.append(db_lists._LOCK.acquire(timeout=2) and not db_lists._LOCK.release()))
            t.start()
            t.join()
            return real(trusted)
        with mock.patch.object(db_lists, "_settled", settled):
            self.assertTrue(got.holds("m3"))
        self.assertEqual(free, [True])

    def test_what_was_kept_goes_with_the_database(self):
        self.world()
        self.trusted()
        self.way = "database"
        db_inbox.room_index()
        self.assertIsNotNone(db_inbox._KEPT)
        state_db.switch(False, self.dir)
        self.assertIsNone(db_inbox._KEPT)

    def test_a_ledger_the_check_put_right_is_read_again(self):
        self.chat(A, msg(1))
        self.ledger(A, self.point(1, "m1"))
        self.trusted()
        self.way = "database"
        db_inbox.ledger(A)
        db_inbox._KEPT.ledgers[A] = (db_inbox._KEPT.ledgers[A][0], {"points": ["wrong"]})
        self.assertEqual(db_inbox.ledger(A)["points"], ["wrong"])
        self.sql("UPDATE messages SET body=replace(body, 'words', 'swords')")
        self.check()
        self.check()
        self.assertTrue(until(state_db.may_read))
        self.assertEqual(len(db_inbox.ledger(A)["points"][0]["id"]), 2)


class OneLook(Inbox):
    """One build looks at the settings and the status once, and at the rooms every time (ED-536)."""

    def setUp(self):
        super().setUp()
        self.world()
        self.trusted()
        self.way = "database"
        self.modes, self.trust = [], []
        real = state_db.may_read
        for on, name, value in ((db_inbox, "mode", lambda: self.modes.append(1) or self.way),
                                (state_db, "may_read", lambda: self.trust.append(1) or real())):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_once_in_a_build_and_every_time_outside_one(self):
        with db_inbox.one_look():
            db_inbox.room_index()
            for rid in (A, B, C):
                with db_inbox.one_look():       # one inside another is the same one
                    db_inbox.room(rid)
                db_inbox.ledger(rid)
        self.assertEqual((len(self.modes), len(self.trust)), (1, 1))
        db_inbox.room(A)
        db_inbox.room(A)
        self.assertEqual((len(self.modes), len(self.trust)), (3, 3))

    def test_the_lists_are_built_in_one(self):
        seen = []
        for mod, name in ((attention, "_items"), (inbox, "_build_all")):
            with mock.patch.object(mod, name, side_effect=lambda *a: seen.append(db_inbox._LOOK.held) or []):
                attention._result = (0.0, None)
                inbox.forget()
                (attention if mod is attention else inbox).snapshot(*((0,) if mod is attention else ()))
        self.assertEqual(len(seen), 2)
        self.assertNotIn(None, seen)
        self.assertIsNone(db_inbox._LOOK.held)

    def test_a_chat_and_a_ledger_written_during_a_build_are_seen(self):
        self.ledger(A, self.point(1, "m1"))
        self.saved(A)
        with db_inbox.one_look():
            before = db_inbox.room(A)["updatedAt"]
            self.assertEqual(len(db_inbox.ledger(A)["points"]), 1)
            self.chat(A, msg(1, "user", "Go"), updatedAt=NOW + 5)
            self.ledger(A, self.point(1, "m1"), self.point(2, "m2"))
            self.saved(A)
            state_db.note("points")
            self.assertNotEqual(before, NOW + 5)
            self.assertEqual(db_inbox.room(A)["updatedAt"], NOW + 5)
            self.assertEqual(len(db_inbox.ledger(A)["points"]), 2)

    def test_a_database_no_longer_trusted_during_a_build_is_left(self):
        with db_inbox.one_look():
            db_inbox.room(A)
            n = db_lists._fell(db_inbox.KEY)["count"]
            state_db.update_status(self.dir, cleanSince=None)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(db_inbox.room(A)["id"], A)      # from the files
            self.assertEqual(db_lists._fell(db_inbox.KEY)["count"], n + 1)

    def test_another_thread_has_its_own(self):
        with db_inbox.one_look():
            db_inbox.room(A)
            t = threading.Thread(target=lambda: db_inbox.room(A))
            t.start()
            t.join()
        self.assertEqual(len(self.modes), 2)

    def test_an_unchanged_room_costs_one_question(self):
        db_inbox.room(A)
        asked = []
        conn = db_inbox._KEPT.held.store.conn
        conn.set_trace_callback(asked.append)
        try:
            db_inbox.room(A)
        finally:
            conn.set_trace_callback(None)
        self.assertEqual(asked, ["PRAGMA data_version"])

    def test_a_chat_the_lists_read_first(self):
        """The lists share the cards: once they have read a change, the database is as they saw it."""
        db_inbox.room(A)
        self.chat(A, msg(1, "user", "Go"), updatedAt=NOW + 5)
        self.saved(A)
        db_lists.rooms()
        self.assertEqual(db_inbox.room(A)["updatedAt"], NOW + 5)

    def test_a_room_that_is_gone(self):
        self.assertIsNotNone(db_inbox.room(A))
        with db_inbox.one_look():
            db_inbox.room(A)
            (self.dir / f"rooms/{A}.json").unlink()
            self.saved(A)
            self.assertIsNone(db_inbox.room(A))


class SideBySide(Inbox):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(db_lists.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)

    def lines(self):
        p = self.dir / db_inbox.LOG_NAME
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def test_nothing_differs_and_only_what_changed_is_compared(self):
        self.world()
        self.trusted()
        self.assertEqual(self.sides.now(), [])
        n = self.sides.status(self.dir)["compared"]
        self.assertEqual(n, len(chatroom.room_index()))
        self.chat(A, msg(1))
        self.saved(A)
        self.assertEqual(self.sides.now(), [])
        self.assertEqual(self.sides.status(self.dir)["compared"], n + 1)
        self.assertEqual((self.lines(), self.po), ([], []))

    def test_a_difference_is_logged_in_its_own_log_and_told_once(self):
        self.world()
        self.trusted()
        self.sql("UPDATE messages SET body=replace(body, 'Which colour', 'Which size') WHERE chat=?", A)
        self.sql("UPDATE messages SET body=replace(body, 'Which colour', 'Which size') WHERE chat=?", E)    # finished
        self.assertEqual({(d["what"], d["room"]) for d in self.sides.now()}, {("chat", A), ("chat", E)})
        self.sides.now()
        self.assertEqual((len(self.lines()), len(self.po)), (2, 1))
        self.assertIn("Reading the Inbox side by side", self.po[0])
        self.assertFalse((self.dir / db_lists.LOG_NAME).exists())
        self.assertEqual(self.sides.status(self.dir)["differences"], 2)
        self.assertNotIn("lists", self.status())
        text = db_lists.differences_text(self.dir, db_inbox.LOG_NAME, "Inbox")
        self.assertIn(f"chat {A}", text)
        self.assertIn("Which size", text)

    def test_a_database_that_cannot_be_read_does_not_look_clean(self):
        self.world()
        self.trusted()
        self.sql("UPDATE facts SET state='{}' WHERE chat=?", A)
        said = io.StringIO()

        def look():
            self.sides.next = 0.0
            self.sides.soon()
            self.assertTrue(until(lambda: self.sides.next and not self.sides.lock.locked(), 20))
        with contextlib.redirect_stdout(said):
            look()
            look()
        self.assertEqual(said.getvalue().count("[inbox] not compared: the database was not read"), 1)
        self.assertEqual([(d["what"], d["field"]) for d in self.lines()], [("database", "(not read)")])
        side = self.sides.status(self.dir)
        self.assertEqual((side["compared"], side["differences"], len(self.po)), (0, 1, 1))
        self.assertIn("could not compare", self.po[0])
        self.assertIn("database, (not read)", db_lists.differences_text(self.dir, db_inbox.LOG_NAME, "Inbox"))
        with self.assertRaises(db_lists.NotRead):               # a switch says the reason
            self.sides.now()

    def test_nothing_to_compare_with_now_says_nothing(self):
        self.world()                                            # the database is off
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.sides.soon()
            self.assertTrue(until(lambda: self.sides.next and not self.sides.lock.locked(), 20))
        self.assertEqual((said.getvalue(), self.lines(), self.po), ("", [], []))

    def test_a_ledger_that_differs(self):
        self.world()
        self.trusted()
        self.assertEqual(self.sides.now(), [])
        self.sides.equal.clear()
        real = db_inbox._ledger

        def other(k, rid):
            led = real(k, rid)
            return {**led, "asksSettledAt": 7.0} if rid == PO else led
        with mock.patch.object(db_inbox, "_ledger", other):
            self.assertEqual([(d["what"], d["room"], d["field"]) for d in self.sides.now()],
                             [("points of", PO, "asksSettledAt")])

    def test_a_ledger_the_database_lacks(self):
        self.world()
        self.trusted()
        with mock.patch.object(db_inbox, "_ledger", lambda k, rid: None):
            self.assertEqual([(d["what"], d["room"], d["field"], d["database"]) for d in self.sides.now()],
                             [("points of", PO, "(ledger)", "(none)")])
            self.sides.equal.clear()
            self.put(f"points/{PO}.json", "{not json")          # damaged: the files' own way answers
            self.saved(PO, "points")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.sides.now(), [])

    def test_a_chat_on_one_side_only(self):
        self.world()
        self.trusted()
        self.chat("room-000000d1", msg(1))
        self.assertEqual([(d["room"], d["database"]) for d in self.sides.now()], [("room-000000d1", "(none)")])

    def test_the_inbox_asks_for_a_look_only_side_by_side(self):
        self.world()
        self.trusted()
        look = mock.Mock()
        with mock.patch.object(db_inbox, "COMPARE", look):
            for self.way in ("files", "database"):
                db_inbox.room_index()
            look.soon.assert_not_called()
            self.way = "side"
            self.assertEqual(db_inbox.room_index(), chatroom.room_index())
            look.soon.assert_called_once()

    def test_the_switch_is_its_own(self):
        self.world()
        self.trusted()
        done = []
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(db_lists.switch(self.dir, self.sides, lambda: done.append(1)), "")
            self.assertTrue(until(lambda: done and not db_lists._SWITCHING, 60))
        self.assertTrue(db_lists.switched(self.dir, db_inbox.KEY))
        self.assertFalse(db_lists.switched(self.dir))
        db_lists.leave(self.dir, "lists")
        self.assertTrue(db_lists.switched(self.dir, db_inbox.KEY))
        db_lists.leave(self.dir, db_inbox.KEY)
        self.assertFalse(db_lists.switched(self.dir, db_inbox.KEY))


class TheSetting(test_db_lists.TheSetting):
    """The Inbox's own row: the lists' setting tests, for its key."""

    setting, key = "readInboxFrom", db_inbox.KEY

    def test_one_row_changes_nothing_of_the_other(self):
        dashboard.save_settings({"experimental": True, "database": True, "readListsFrom": "side"})
        self.assertEqual(self.put("side")[0], 200)
        self.assertEqual(self.put("files")[0], 200)
        self.assertEqual((dashboard.lists_from(), dashboard.inbox_from()), ("side", "files"))

    def test_two_switches_in_one_request(self):
        dashboard.save_settings({"experimental": True, "database": True, "readListsFrom": "side"})
        with mock.patch.object(db_lists, "switch", side_effect=AssertionError("switched")):
            status, body = self.req("PUT", "/api/settings", {"readListsFrom": "database", "readInboxFrom": "database"})
        self.assertEqual((status, body["error"]), (400, "one_at_a_time"))
        self.assertEqual((dashboard.lists_from(), dashboard.inbox_from()), ("side", "files"))
        # A refused switch leaves what else the request asks for undone too.
        with mock.patch.object(db_lists, "switch", return_value="Not now."), mock.patch.object(db_lists, "leave") as leave:
            self.assertEqual(self.req("PUT", "/api/settings", {"readListsFrom": "files", "readInboxFrom": "database"})[0], 409)
        leave.assert_not_called()
        self.assertEqual((dashboard.lists_from(), dashboard.inbox_from()), ("side", "files"))

    def test_its_log(self):
        db_lists._log(dashboard.DASHBOARD_DIR, [{"at": 1.0, "what": "chat", "room": A, "revision": "r", "field": "plain.po",
                                                 "files": '"a"', "database": '"b"'}], db_inbox.LOG_NAME)
        text = self.call("GET", "/api/database/differences?of=inbox")[2].decode()
        self.assertIn("in the Inbox, newest first", text)
        self.assertIn(f"chat {A}, plain.po", text)
        self.assertNotIn(A, self.call("GET", "/api/database/differences")[2].decode())


if __name__ == "__main__":
    unittest.main()

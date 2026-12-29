"""Chats left in their logs while every read is on the database (#497)."""
import own_home  # noqa: F401  (first: this run gets its own home)
import builtins
import contextlib
import copy
import json
import random
import threading
import unittest
from pathlib import Path
from unittest import mock

import asks
import chat_log
import chatroom
import dashboard
import points
from tests import test_message_log as with_lists
from tests import test_points


class _Lean:
    """The rooms of a hub whose reads are all on the database."""

    def setUp(self):
        for where, name, value in ((chatroom, "LEAN", lambda: True), (chatroom, "_LEAN_WAS", {"on": True})):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        super().setUp()


class SameLog(_Lean, with_lists.MessageLog):
    """What holds for a chat kept as a list holds for one left in its log."""


class SameFailures(_Lean, with_lists.FailedReadsAndWrites):
    pass


class SameOldFormat(_Lean, with_lists.OldFormat):
    pass


class LikeTheList(_Lean, with_lists._Rooms):
    def chat(self, n=60):
        rid = chatroom.create_room("t", [{"agent": "claude"}])["id"]
        for i in range(n):
            chatroom.post_message(rid, "claude" if i % 2 else "user", f"words {i} é \U0001F600 \"report\"")
        msgs = chatroom.get_room(rid, public=False)["messages"]
        self.assertIsInstance(msgs, chat_log.LogMessages)
        plain = [json.loads(x) for x in self.log_lines(rid)]
        self.assertGreaterEqual(len(plain), n)
        return rid, msgs, plain

    def test_every_way_to_read_it(self):
        _rid, msgs, plain = self.chat()
        n = len(plain)
        with mock.patch.object(chat_log, "CHUNK", 700):       # several reads a chat
            self.assertEqual((len(msgs), list(msgs), list(reversed(msgs))), (n, plain, plain[::-1]))
        for s in (slice(None), slice(3, 9), slice(-4, None), slice(None, -50), slice(9, 3), slice(0, 10 ** 9),
                  slice(None, None, 7), slice(None, None, -1)):
            self.assertEqual(list(msgs[s]), plain[s], s)
        for i in (0, 5, n - 1, -1, -n):
            self.assertEqual(msgs[i], plain[i])
        for i in (n, -n - 1):
            self.assertRaises(IndexError, lambda i=i: msgs[i])
        self.assertTrue(msgs == plain and plain == msgs and bool(msgs))
        self.assertFalse(msgs == plain[:-1])
        self.assertIn(plain[7], msgs)
        self.assertEqual(json.loads(json.dumps({"m": msgs}, default=chat_log.plain)), {"m": plain})
        self.assertRaises(TypeError, json.dumps, {1, 2}, default=chat_log.plain)

    def test_an_added_message_is_read_with_the_logs(self):
        _rid, msgs, plain = self.chat(8)
        new = {"id": "new", "kind": "report", "text": "x"}
        for m in (msgs.copy(), copy.copy(msgs), copy.deepcopy(msgs)):
            m.append(new)
            want = plain + [new]
            n = len(plain)
            self.assertEqual((list(m), m[-1], m[n - 1:], list(reversed(m))), (want, new, want[n - 1:], want[::-1]))
            self.assertEqual(chatroom.messages_with(m, "report", lambda x: x.get("kind") == "report"), [new])
            self.assertEqual(chatroom.message_index(m, "new"), n)
            self.assertIsNone(chatroom.message_index(m, "new", below=n))
        self.assertEqual(list(msgs), plain)         # only the copies have it

    def test_any_other_change_is_of_this_holder_only(self):
        _rid, msgs, plain = self.chat(8)
        for change in (lambda x: x.pop(2), lambda x: x.insert(1, {"id": "i"}), lambda x: x.__setitem__(0, {"id": "s"}),
                       lambda x: x.__delitem__(slice(0, 3)), lambda x: x.extend([{"id": "e"}])):
            m, want = msgs.copy(), list(plain)
            change(m)
            change(want)
            self.assertEqual(list(m), want)
            self.assertEqual((len(m), m[0], list(reversed(m))), (len(want), want[0], want[::-1]))
        self.assertEqual(list(msgs), plain)

    def test_what_is_looked_for_is_what_a_list_gives(self):
        rid, _msgs, _plain = self.chat(4)
        for k in range(3):
            chatroom.post_message(rid, "claude", f"r{k}")
            chatroom.post_notice(rid, "hub", f"n{k}", {})
        msgs = chatroom.get_room(rid, public=False)["messages"]
        plain = [json.loads(x) for x in self.log_lines(rid)]
        notices = [m for m in plain if m.get("kind") == "notice"]
        self.assertTrue(notices)
        for _again in range(2):     # where they are is remembered
            got = chatroom.messages_where(msgs, lambda m: m.get("kind") == "notice", chatroom.ROWS_NOTICES)
            self.assertEqual(got, notices)
            for below in (0, 1, len(plain) - 1, len(plain) + 5):
                self.assertEqual(
                    chatroom.messages_where(msgs, lambda m: m.get("kind") == "notice", chatroom.ROWS_NOTICES, (), below),
                    [m for m in plain[:below] if m.get("kind") == "notice"])
        self.assertEqual(list(chatroom.newest_with(msgs, "notice", lambda m: m.get("kind") == "notice")), notices[::-1])
        ids = [plain[1]["id"], plain[-1]["id"], "none"]
        self.assertEqual(chatroom.messages_where(msgs, lambda m: m["id"] in ids, chatroom.ROWS_IDS, (json.dumps(ids),)), [plain[1], plain[-1]])
        self.assertEqual(chatroom.message_by_id(msgs, plain[2]["id"]), plain[2])
        self.assertEqual(chatroom.read_once({"messages": msgs, "id": "x"}), {"messages": plain, "id": "x"})

    def test_only_new_lines_are_looked_at_again(self):
        rid, msgs, _plain = self.chat(30)
        find = lambda m: chatroom.messages_with(m, "senderLabel", lambda x: True)    # noqa: E731
        self.assertEqual(find(msgs), [])
        chatroom.post_message(rid, "claude", "later")
        now = chatroom.get_room(rid, public=False)["messages"]
        read = []
        raw = chat_log._Lines.raw
        with mock.patch.object(chat_log._Lines, "raw", lambda s, a, b: read.append((a, b)) or raw(s, a, b)):
            self.assertEqual(find(now), [])
        self.assertEqual(read, [(len(msgs), len(now))])


class WhileItChanges(_Lean, with_lists._Rooms):
    chat = LikeTheList.chat

    def test_a_chat_read_before_a_post_stays_as_it_was(self):
        rid, msgs, plain = self.chat(5)
        chatroom.post_message(rid, "claude", "later")
        self.assertEqual(list(msgs), plain)
        now = chatroom.get_room(rid, public=False)["messages"]
        self.assertEqual([m["text"] for m in now][-1], "later")
        self.assertIs(now._lines, msgs._lines)      # the lines are not looked for again

    def test_a_chat_read_before_a_message_was_taken_back_stays_as_it_was(self):
        rid, _msgs, _plain = self.chat(5)
        gone = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "oops")["message"]
        msgs = chatroom.get_room(rid, public=False)["messages"]
        plain, it = list(msgs), iter(msgs)
        first = next(it)
        self.assertTrue(chatroom.withdraw_message(rid, gone["id"]))
        self.assertEqual(list(msgs), plain)
        self.assertEqual([first, *it], plain)
        self.assertEqual(msgs[-1]["id"], gone["id"])
        now = chatroom.get_room(rid, public=False)["messages"]
        self.assertNotIn(gone["id"], [m["id"] for m in now])
        self.assertEqual(len(now), len(plain) - 1)

    def test_a_chat_read_before_its_task_was_deleted(self):
        rid, msgs, plain = self.chat(5)
        self.assertTrue(chatroom.delete_room(rid))
        self.assertEqual(list(msgs), plain)

    def test_a_room_file_that_cannot_be_written(self):
        rid, msgs, plain = self.chat(5)
        write = chatroom.durable.write_tmp

        def full(path, *a, **k):
            if str(path).endswith(".json.tmp"):
                raise OSError("disk full")
            return write(path, *a, **k)
        with mock.patch.object(chatroom.durable, "write_tmp", full), self.assertRaises(OSError):
            chatroom.post_message(rid, "claude", "lost")
        self.assertEqual(list(chatroom.get_room(rid, public=False)["messages"]), plain)
        chatroom.post_message(rid, "claude", "again")
        self.assertEqual([m["text"] for m in chatroom.get_room(rid, public=False)["messages"]][-2:],
                         [plain[-1]["text"], "again"])
        self.restart()
        self.assertEqual([m["text"] for m in chatroom.get_room(rid, public=False)["messages"]][-1], "again")

    def test_a_log_another_program_cut_short(self):
        rid, msgs, plain = self.chat(5)
        path = self.path / "messages" / f"{rid}.jsonl"
        path.write_bytes(b"".join(x + b"\n" for x in self.log_lines(rid)[:2]))
        # What is there, never an error, whichever is asked for first (review 1).
        self.assertEqual(msgs[-1], plain[1])
        self.assertEqual((list(msgs), len(msgs), msgs[1:], list(reversed(msgs))), (plain[:2], 2, plain[1:2], plain[1::-1]))
        self.assertRaises(IndexError, lambda: msgs[2])
        self.assertEqual(chatroom.get_room(rid, public=False)["messages"][-1], plain[1])
        chatroom.read_new_for(rid, "claude")
        more = msgs.copy()
        more.append({"id": "new"})
        self.assertEqual((more[-1], more[2], len(more)), ({"id": "new"}, {"id": "new"}, 3))
        self.assertEqual(chatroom.message_index(more, "new"), 2)
        chatroom.post_message(rid, "claude", "after")
        self.assertEqual([m["text"] for m in chatroom.get_room(rid)["messages"]], [plain[0]["text"], plain[1]["text"], "after"])

    def unreadable(self, rid, times=10 ** 9):
        """The log cannot be opened, the first ``times`` that is tried."""
        path, left = str(self.path / "messages" / f"{rid}.jsonl"), [times]

        def failing(real):
            def f(p, *a, **k):
                if str(p) == path and left[0] > 0 and "a" not in str(a[:1]) and "+" not in str(a[:1]):
                    left[0] -= 1
                    raise OSError(24, "Too many open files")
                return real(p, *a, **k)
            return f
        both = contextlib.ExitStack()
        both.enter_context(mock.patch.object(builtins, "open", failing(open)))
        both.enter_context(mock.patch.object(Path, "read_bytes", failing(Path.read_bytes)))
        return both

    def test_a_log_that_cannot_be_read_is_not_an_empty_chat(self):
        rid, msgs, plain = self.chat(8)
        with self.unreadable(rid, 1):
            self.assertEqual(list(msgs), plain)         # tried again
        with self.unreadable(rid):
            for ask in (lambda: list(msgs), lambda: msgs[-1], lambda: msgs.such("x", bool),
                        lambda: chatroom.read_new_for(rid, "claude")):
                self.assertRaises(OSError, ask)
        now = chatroom.get_room(rid, public=False)["messages"]
        self.assertEqual((list(msgs), list(now), len(now)), (plain, plain, len(plain)))
        self.assertTrue(chatroom.read_new_for(rid, "claude"))

    def test_a_log_that_cannot_be_read_is_not_replaced(self):
        rid, _msgs, _plain = self.chat(8)
        gone = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "oops")["message"]
        lines = self.log_lines(rid)
        room = chatroom._load(rid)
        room["messages"].remove(gone)               # read already: only who holds the old one is still to
        with self.unreadable(rid), self.assertRaises(OSError):
            chatroom._write(room, removed=1)
        self.assertEqual(self.log_lines(rid), lines)
        # And with a room file that cannot be written, the log is put back.
        write = chatroom.durable.write_tmp

        def full(path, *a, **k):
            if str(path).endswith(".json.tmp"):
                raise OSError(28, "No space left on device")
            return write(path, *a, **k)
        for fails in (0, 1):
            with mock.patch.object(chatroom.durable, "write_tmp", full), self.unreadable(rid, fails):
                self.assertRaises(OSError, chatroom.withdraw_message, rid, gone["id"])
            self.assertEqual(self.log_lines(rid), lines)
        self.assertTrue(chatroom.withdraw_message(rid, gone["id"]))
        self.assertEqual(self.log_lines(rid), lines[:-1])

    def test_a_log_put_back_while_who_reads_it_cannot(self):
        """A rewrite whose room file is not saved, a reader in between, and a
        log that cannot be read when it is put back (#519)."""
        for first in (True, False):         # the reader's chat is the one the hub holds, or not
            rid, _msgs, _plain = self.chat(3)
            mids = [chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, f"m{i}")["message"]["id"] for i in range(6)]
            plain = [json.loads(x) for x in self.log_lines(rid)]
            write, got, no = chatroom.durable.write_tmp, [], contextlib.ExitStack()

            def full(path, *a, **k):
                if not str(path).endswith(".json.tmp"):
                    return write(path, *a, **k)
                if first:
                    chatroom._INDEX.pop(rid)
                    got.append(chatroom.get_room(rid, public=False)["messages"])
                else:
                    got.append(chat_log.load(chatroom._log_path(rid))[0])
                no.enter_context(self.unreadable(rid))
                raise OSError(28, "No space left on device")
            with no, mock.patch.object(chatroom.durable, "write_tmp", full):
                self.assertRaises(OSError, chatroom.withdraw_message, rid, mids[2])
            self.assertEqual([json.loads(x) for x in self.log_lines(rid)], plain)
            self.assertEqual(len(got[0]), len(plain) - 1)
            for ask in (list, lambda m: m[-1], lambda m: m.since(0.0), lambda m: m.such("x", bool)):
                self.assertRaises(OSError, ask, got[0])         # never other messages in their place
            self.assertEqual(list(chatroom.get_room(rid, public=False)["messages"]), plain)
            self.assertTrue(chatroom.withdraw_message(rid, mids[4]))
            chatroom.post_message(rid, "claude", "after")
            self.assertEqual([json.loads(x)["id"] for x in self.log_lines(rid)][:-1],
                             [m["id"] for m in plain if m["id"] != mids[4]])

    def test_a_log_that_cannot_be_put_back_either(self):
        """The same, and the put back or the cut fails too: once all can be
        read and written again, the chat works again (#519)."""
        for how in ("put back", "cut back"):
            with self.subTest(how):
                rid, _msgs, _plain = self.chat(3)
                mid = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "oops")["message"]["id"]
                chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "last")
                write, move, no, failed = (chatroom.durable.write_tmp, chatroom._replace,
                                           contextlib.ExitStack(), [])

                def denied(*a, **k):
                    failed.append(how)
                    raise PermissionError(13, "Permission denied")

                def full(path, *a, **k):
                    if not str(path).endswith(".json.tmp"):
                        return write(path, *a, **k)
                    chatroom._INDEX.pop(rid)
                    chatroom.get_room(rid, public=False)            # a reader in between
                    no.enter_context(self.unreadable(rid))
                    if how == "put back":
                        no.enter_context(mock.patch.object(chatroom, "_replace", denied))
                    else:
                        no.enter_context(mock.patch.object(chatroom, "open", denied, create=True))
                    raise OSError(28, "No space left on device")
                with no, mock.patch.object(chatroom.durable, "write_tmp", full):
                    if how == "put back":
                        self.assertRaises(OSError, chatroom.withdraw_message, rid, mid)
                    else:
                        self.assertRaises(OSError, chatroom.post_message, rid, "claude", "not saved")
                self.assertTrue(failed)
                self.assertIs(chatroom._replace, move)
                disk = [json.loads(x) for x in self.log_lines(rid)]
                self.assertEqual(list(chatroom.get_room(rid, public=False)["messages"]), disk)
                chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "after")
                self.assertEqual(chatroom.read_new_for(rid, "claude")[-1]["text"], "after")
                self.assertEqual([json.loads(x) for x in self.log_lines(rid)][:-1], disk)

    def test_a_log_cut_back_keeps_who_holds_what_stays(self):
        rid, msgs, plain = self.chat(5)
        path = chatroom._log_path(rid)
        size = path.stat().st_size
        chatroom._append_lines(path, [{"id": "extra", "ts": 1}])
        more = chat_log.load(path)[0]
        with self.unreadable(rid):
            self.assertTrue(chatroom._truncate(path, size))
        self.assertEqual(list(msgs), plain)
        self.assertRaises(OSError, list, more)

    def parsed_under_the_lock(self, do):
        """What ``do`` gives, and how many messages are parsed meanwhile with the chats' lock held."""
        held, loads = [], json.loads

        def count(x, *a, **k):
            if chatroom._LOCK._is_owned():
                held.append(x)
            return loads(x, *a, **k)
        with mock.patch.object(chat_log.json, "loads", count):
            out = do()
        return out, len(held)

    def test_a_chat_is_not_read_whole_under_the_lock(self):
        for restarted in (False, True):
            rid, msgs, plain = self.chat(200)
            del msgs                    # who holds an older reading of the chat has it read for them
            if restarted:
                self.restart()
            got = chatroom.read_new_for(rid, "codex")
            self.assertEqual(got, [m for m in plain if chatroom._visible_to(m, "codex")])
            chatroom.post_message(rid, "claude", "new one")
            if restarted:
                self.restart()
            got, n = self.parsed_under_the_lock(lambda: chatroom.read_new_for(rid, "codex"))
            self.assertEqual([m["text"] for m in got], ["new one"])
            self.assertLess(n, 10)
            oops = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "oops")["message"]["id"]
            chatroom.post_message(rid, "claude", "later")
            lines = self.log_lines(rid)
            done, n = self.parsed_under_the_lock(lambda: chatroom.withdraw_message(rid, oops))
            self.assertTrue(done)
            self.assertLess(n, 10)
            self.assertEqual(self.log_lines(rid), [x for x in lines if json.loads(x)["id"] != oops])
            self.assertEqual([m["text"] for m in chatroom.read_new_for(rid, "codex")], ["later"])
            now = [json.loads(x) for x in self.log_lines(rid)]
            self.assertEqual(list(chatroom.get_room(rid, public=False)["messages"]), now)
            self.restart()
            self.assertEqual(list(chatroom.get_room(rid, public=False)["messages"]), now)

    def test_a_message_posted_while_one_is_taken_back(self):
        rid, msgs, _plain = self.chat(6)
        oops = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "oops")["message"]["id"]
        old = chatroom.get_room(rid, public=False)["messages"]
        whole, real = list(old), chatroom._load
        posted = []

        def load(room_id):
            if not posted:
                posted.append(1)
                chatroom.post_message(rid, "claude", "meanwhile")
            return real(room_id)
        with mock.patch.object(chatroom, "_load", load):
            self.assertTrue(chatroom.withdraw_message(rid, oops))
        self.assertEqual(list(old), whole)
        self.assertEqual([m["text"] for m in chatroom.get_room(rid)["messages"]],
                         [m["text"] for m in whole if m["id"] != oops] + ["meanwhile"])
        self.assertFalse(chatroom.withdraw_message(rid, oops))

    def test_since_is_by_the_time_of_each(self):
        rid, _msgs, _plain = self.chat(3)
        path = chatroom._log_path(rid)
        chatroom._append_lines(path, [{"id": f"t{t}", "ts": t} for t in (50, 70, 40, 60, 1e12, 65)])   # a clock set back
        msgs = chat_log.load(path)[0]
        msgs.append({"id": "tail", "ts": 1e12})
        plain = list(msgs)
        for ts in (0.0, 40, 50, 65, 1e11, 1e13):
            self.assertEqual(msgs.since(ts), [m for m in plain if m["ts"] > ts])
        msgs._lines.freeze()
        self.assertEqual(msgs.since(50), [m for m in plain if m["ts"] > 50])

    def test_a_task_is_deleted_though_its_log_cannot_be_read(self):
        rid, _msgs, _plain = self.chat(3)
        with self.unreadable(rid):
            self.assertTrue(chatroom.delete_room(rid))
        self.assertFalse((self.path / "messages" / f"{rid}.jsonl").exists())

    def test_a_log_replaced_while_it_is_first_read(self):
        rid, _msgs, plain = self.chat(6)
        path = self.path / "messages" / f"{rid}.jsonl"
        real, done = chat_log.scan, []

        def scan(p, raw):
            out = real(p, raw)
            if not done:                    # read, and nobody knows of it yet
                done.append(1)
                self.assertTrue(chatroom.withdraw_message(rid, plain[3]["id"]))
            return out
        plain[3]["from"] = chatroom.HUMAN_IDENTITY
        path.write_bytes(b"".join(json.dumps(m).encode() + b"\n" for m in plain))
        chatroom._INDEX.clear()
        with mock.patch.object(chat_log, "scan", scan):
            got, _bad, _raw = chat_log.load(path)
        self.assertEqual((list(got), len(got)), (plain[:3] + plain[4:], len(plain) - 1))

    def test_a_message_is_taken_out_with_one_read(self):
        _rid, msgs, plain = self.chat(40)
        with mock.patch.object(chat_log._Lines, "raw", autospec=True, side_effect=chat_log._Lines.raw) as raw:
            self.assertEqual(msgs.index(plain[30]), 30)
            msgs.remove(plain[30])
        self.assertLess(raw.call_count, 4)
        self.assertEqual(list(msgs), plain[:30] + plain[31:])

    def test_read_while_it_is_written(self):
        rid, _m, _p = self.chat(3)
        wrong, stop = [], threading.Event()

        def reader():
            while not stop.wait(0.001):       # a pause: the writer needs its turn
                msgs = chatroom.get_room(rid, public=False)["messages"]
                got = [m["id"] for m in msgs]
                if len(got) != len(msgs) or len(set(got)) != len(got) or got != [m["id"] for m in reversed(msgs)][::-1]:
                    wrong.append(got)
        ts = [threading.Thread(target=reader) for _ in range(3)]
        [t.start() for t in ts]
        try:
            mids = []
            for i in range(40):
                mids.append(chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, f"x{i}" * (i % 5 + 1))["message"]["id"])
                if i % 3 == 0:              # the last one, or one from the middle: the lines after it move
                    self.assertTrue(chatroom.withdraw_message(rid, mids.pop(len(mids) // 2 if i % 2 else -1)))
        finally:
            stop.set()
            [t.join() for t in ts]
        self.assertEqual(wrong, [])


class _LookedAt:
    """Every chat read is one somebody looks at."""

    def setUp(self):
        super().setUp()
        self.addCleanup(chat_log.let_go, True)
        chat_log.let_go(True)
        made = chat_log.LogMessages.__init__

        def init(s, lines, n):
            made(s, lines, n)
            s._all = None
            chat_log.viewed(s)
        p = mock.patch.object(chat_log.LogMessages, "__init__", init)
        p.start()
        self.addCleanup(p.stop)


class LikeTheListLookedAt(_LookedAt, LikeTheList):
    pass


class WhileItChangesLookedAt(_LookedAt, WhileItChanges):
    # What is kept is not read again, so these see no fault in the log.
    test_a_log_another_program_cut_short = None
    test_a_log_that_cannot_be_read_is_not_an_empty_chat = None
    test_a_log_that_cannot_be_read_is_not_replaced = None


class LookedAt(_Lean, with_lists._Rooms):
    """The messages read of a chat somebody looks at are kept (viewed)."""
    chat = LikeTheList.chat
    unreadable = WhileItChanges.unreadable

    def setUp(self):
        super().setUp()
        chat_log.let_go(True)
        self.addCleanup(chat_log.let_go, True)
        self.now = 1000.0
        p = mock.patch.object(chat_log.time, "monotonic", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)

    @contextlib.contextmanager
    def reads(self):
        """The (a, b) read from a log."""
        got, raw = [], chat_log._Lines.raw
        with mock.patch.object(chat_log._Lines, "raw", lambda s, a, b: got.append((a, b)) or raw(s, a, b)):
            yield got

    def kept(self):
        return {Path(p).stem for p in chat_log._VIEWED}

    def test_only_a_chat_looked_at_is_kept(self):
        _rid, msgs, plain = self.chat(20)
        for looked_at in (False, True):
            if looked_at:
                chat_log.viewed(msgs)
            self.assertEqual(list(msgs), plain)
            with self.reads() as read:
                self.assertEqual((list(msgs), msgs[-1], msgs[3:7]), (plain, plain[-1], plain[3:7]))
                self.assertEqual(msgs._lines.some([2, 9]), [plain[2], plain[9]])
                self.assertEqual(msgs.picked([plain[4]["id"]], lambda m: m == plain[4]), [(4, plain[4])])
            self.assertEqual(not read, looked_at)

    def test_only_what_is_missing_is_read(self):
        rid, msgs, plain = self.chat(20)
        n = len(plain)
        chat_log.viewed(msgs)
        self.assertEqual((msgs[5:8], msgs[12]), (plain[5:8], plain[12]))
        with self.reads() as read:
            self.assertEqual(msgs[4:13], plain[4:13])       # one read, from the first missing to the last
            self.assertEqual(msgs[6:15], plain[6:15])
            self.assertEqual(msgs._lines.some([1, 5, 14, 17]), [plain[i] for i in (1, 5, 14, 17)])
        self.assertEqual(read, [(4, 12), (13, 15), (1, 18)])
        self.assertEqual(list(msgs), plain)
        chatroom.post_message(rid, "claude", "later")
        now = chatroom.get_room(rid, public=False)["messages"]
        chat_log.viewed(now)
        with self.reads() as read:
            self.assertEqual([m["text"] for m in now][-1], "later")
            self.assertEqual(list(msgs), plain)
        self.assertEqual(read, [(n, n + 1)])

    def test_let_go_after_the_last_look(self):
        rid, msgs, plain = self.chat(5)
        chat_log.viewed(msgs)
        list(msgs)
        self.now += chat_log.KEPT_S - 1
        chat_log.viewed(msgs)
        self.now += chat_log.KEPT_S
        chat_log.let_go()
        self.assertEqual((self.kept(), msgs._lines.kept_bytes > 0), ({rid}, True))
        self.now += 1
        chat_log.let_go()
        self.assertEqual((self.kept(), msgs._lines.kept, msgs._lines.kept_bytes), (set(), None, 0))
        self.assertEqual(list(msgs), plain)
        self.assertIsNone(msgs._lines.kept)
        chat_log.viewed(msgs)
        chat_log.let_go(True)               # the reads are on the files again
        self.assertEqual(self.kept(), set())

    def test_no_more_chats_than_the_limit(self):
        chats = [self.chat(2)[:2] for _ in range(4)]
        with mock.patch.object(chat_log, "KEPT_CHATS", 2):
            for _rid, msgs in chats[:3]:
                chat_log.viewed(msgs)
                self.now += 1
            self.assertEqual(self.kept(), {chats[0][0], chats[1][0]})   # both looked at now: neither makes room
            self.now += chat_log.BUSY_S
            chat_log.viewed(chats[1][1])
            chat_log.viewed(chats[3][1])
            self.assertEqual(self.kept(), {chats[1][0], chats[3][0]})
        self.assertIsNone(chats[0][1]._lines.kept)

    def test_no_more_bytes_than_the_limit(self):
        (one, a, plain_a), (two, b, plain_b) = self.chat(10), self.chat(10)
        size = sum(e - s for s, e in zip(a._lines.starts, a._lines.ends))
        used = lambda: sum(v[0].kept_bytes for v in chat_log._VIEWED.values())      # noqa: E731
        with mock.patch.object(chat_log, "KEPT_BYTES", int(size * 1.5)):
            chat_log.viewed(a)
            list(a)
            self.assertEqual(used(), size)
            chat_log.viewed(b)
            for _again in range(2):
                self.assertEqual(list(b), plain_b)          # no room: read again, and right
            self.assertEqual((used(), self.kept()), (size, {one, two}))
            self.now += chat_log.BUSY_S + 1
            chat_log.viewed(b)
            self.assertEqual((list(b), list(a)), (plain_b, plain_a))
            self.assertEqual(self.kept(), {two})
            self.assertLessEqual(used(), chat_log.KEPT_BYTES)

    def test_a_message_taken_back(self):
        rid, _msgs, _plain = self.chat(6)
        gone = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, "oops")["message"]["id"]
        old = chatroom.get_room(rid, public=False)["messages"]
        chat_log.viewed(old)
        plain = list(old)
        self.assertTrue(chatroom.withdraw_message(rid, gone))
        self.assertEqual((list(old), self.kept(), old._lines.kept), (plain, set(), None))
        now = chatroom.get_room(rid, public=False)["messages"]
        chat_log.viewed(old)                # by one who still holds the old one
        self.assertEqual(self.kept(), set())
        chat_log.viewed(now)
        self.assertEqual((list(now), self.kept()), (plain[:-1], {rid}))

    def test_a_log_cut_short_or_not_read(self):
        rid, msgs, plain = self.chat(6)
        chat_log.viewed(msgs)
        self.assertEqual(msgs[:2], plain[:2])
        with self.unreadable(rid):
            self.assertEqual(msgs[:2], plain[:2])
            self.assertRaises(OSError, lambda: list(msgs))
        self.assertEqual(list(msgs[:4]), plain[:4])
        path = self.path / "messages" / f"{rid}.jsonl"
        path.write_bytes(b"".join(x + b"\n" for x in self.log_lines(rid)[:3]))
        self.assertEqual((msgs[-1], list(msgs), len(msgs), self.kept()), (plain[2], plain[:3], 3, set()))

    def test_kept_let_go_and_replaced_all_at_once(self):
        rid, _msgs, _plain = self.chat(30)
        wrong, stop = [], threading.Event()

        def run(what):
            while not stop.wait(0.001):       # a pause: the writer needs its turn
                try:
                    what()
                except Exception as e:      # noqa: BLE001 — the test names it
                    wrong.append(repr(e))
                    return

        def look():
            msgs = chatroom.get_room(rid, public=False)["messages"]
            chat_log.viewed(msgs)
            got = [m["id"] for m in msgs]
            places = list(range(0, len(msgs), 3))
            some = [m["id"] for m in msgs._lines.some(places)]
            if len(set(got)) != len(msgs) or some != [got[i] for i in places] or [m["id"] for m in msgs[5:20]] != got[5:20]:
                wrong.append(got)
        ts = [threading.Thread(target=run, args=(f,)) for f in (look, look, look, lambda: chat_log.let_go(True))]
        [t.start() for t in ts]
        try:
            for i in range(60):
                mid = chatroom.post_message(rid, chatroom.HUMAN_IDENTITY, f"x{i}")["message"]["id"]
                if i % 2:
                    self.assertTrue(chatroom.withdraw_message(rid, mid))
        finally:
            stop.set()
            [t.join() for t in ts]
        self.assertEqual(wrong, [])

    def test_replaced_while_a_message_is_being_kept(self):
        _rid, msgs, plain = self.chat(5)
        chat_log.viewed(msgs)
        raw = chat_log._Lines.raw

        def replaced(s, a, b):
            out = raw(s, a, b)
            s._freeze(list(plain))          # another thread's, between the read and the keeping
            return out
        with mock.patch.object(chat_log._Lines, "raw", replaced):
            self.assertEqual(msgs[1:3], plain[1:3])
        self.assertEqual((msgs._lines.kept, msgs._lines.kept_bytes, self.kept()), (None, 0, set()))


class OnlyWhatIsNew(_Lean, test_points._World):
    """A chat that grew has only its new messages looked at, and that finds
    what looking at the whole chat finds."""

    def grow(self, rid, rng):
        """One more thing happens in the chat: any of what a team's has."""
        led = points.load(rid)
        ids = [p["id"] for p in led["points"]]
        some = rng.choice([*ids, f"P{len(ids) + 1}"])       # or one not raised yet
        what = rng.randrange(9)
        if what < 2 or not ids:
            out, _ = self.send(rid, rng.choice(["Is it done?", "And this one", f"Re {some}: not yet", "thanks"]))
            chatroom.post_message(rid, "user", out)
        elif what == 2:
            chatroom.post_message(rid, "claude", "words", to=rng.choice(["user", "codex", ""]))
        elif what == 3:
            chatroom.post_message(rid, rng.choice(["claude", "codex"]), f"Re {some}: it is so", to="user")
        elif what == 4:
            chatroom.post_notice(rid, "hub", f"a notice Re {some}: x", {})
        elif what == 5:
            chatroom.post_message(rid, "claude", f"Re {some} (planned #4): later", to="user")
        elif what == 6:
            points.act(rid, some, rng.choice(["ack", "drop", "reopen"]))
        elif what == 7:
            chatroom.post_message(rid, "claude", "Ask (yes/no): is it so?", to="user")
        else:
            chatroom.post_message(rid, "codex", "a verdict", to="claude")

    def test_points_are_those_of_the_whole_chat(self):
        real, looked = points._scan_messages, []

        def both(led, room):
            whole = copy.deepcopy(led)
            msgs = list(chatroom.get_room(room["id"], public=False)["messages"])
            real(whole, {**room, "messages": msgs})
            out = real(led, room)
            self.assertEqual(led["points"], whole["points"])
            looked.append((len(room["messages"]), len(msgs)))
            return out

        with mock.patch.object(points, "_scan_messages", both):
            for seed in range(6):
                rng, rid = random.Random(seed), self.team_room()
                for _ in range(60):
                    self.grow(rid, rng)
                    if rng.random() < 0.8:          # else several at once
                        points.sync(rid, force=True)
        self.assertGreater(len(looked), 100)
        self.assertLess(sum(a for a, _b in looked), sum(b for _a, b in looked) / 2)

    def test_a_save_that_failed_is_made_good(self):
        rid = self.team_room()
        out, _ = self.send(rid, "Is it done?")
        chatroom.post_message(rid, "user", out)
        points.sync(rid, force=True)
        chatroom.post_message(rid, "claude", "Re P1: yes", to="user")
        chatroom.post_notice(rid, "hub", "n", {})
        with mock.patch.object(points, "_save", side_effect=OSError("full")):
            self.assertRaises(OSError, points.sync, rid, True)
        points._CACHE.clear()
        chatroom.post_notice(rid, "hub", "n2", {})
        self.assertEqual(self.state(rid), {"P1": "delivered"})

    def test_a_damaged_ledger_has_the_chat_gone_through_again(self):
        rid = self.team_room()
        out, _ = self.send(rid, "Is it done?")
        chatroom.post_message(rid, "user", out)
        points.sync(rid, force=True)
        chatroom.post_message(rid, "claude", "Re P1: yes", to="user")
        self.assertEqual(self.state(rid), {"P1": "delivered"})
        chatroom.post_notice(rid, "hub", "m", {})               # the answer is now before what a new message has read
        self.assertEqual(self.state(rid), {"P1": "delivered"})
        points._path(rid).write_text("{", encoding="utf-8")     # the version before it has P1 open
        points._CACHE.clear()
        self.assertEqual(points.load(rid)["points"][0]["state"], "open")
        chatroom.post_notice(rid, "hub", "n", {})
        self.assertEqual(self.state(rid), {"P1": "delivered"})

    def test_what_is_done_once_is_done_later_when_the_chat_could_not_be_read(self):
        rid = self.team_room()
        chatroom.post_message(rid, "claude", "hello", to="user")
        chatroom.post_message(rid, "user", "Is it done?")
        with mock.patch.object(points, "_adopt", side_effect=OSError("busy")):
            points.sync(rid, force=True)
        self.assertEqual(self.state(rid), {"P1": "open"})
        led = points.load(rid)
        led.pop("derived")
        points._save(rid, led)
        def half(led, *_a):             # some of it done, then it cannot go on
            led["points"][0]["replyTo"] = "P9"
            raise OSError("busy")
        with mock.patch.object(points, "derive_follow_ups", side_effect=half) as derive:
            points.sync(rid, force=True)
            saves = points.SAVES.get(rid, 0)
            for _ in range(3):
                self.assertNotIn("replyTo", points.sync(rid, force=True)["points"][0])
        self.assertEqual((derive.call_count, points.SAVES.get(rid, 0)), (4, saves))     # tried again, not saved again
        with mock.patch.object(points, "derive_follow_ups", return_value=False) as derive:
            points.sync(rid, force=True)
            points.sync(rid, force=True)
        self.assertEqual(derive.call_count, 1)

    def test_the_read_ahead_leaves_the_chats_poll_no_message_to_look_at(self):
        # ED-523: a chat whose cards were read from the database first had its
        # whole log looked at in the page's first second, all else behind it.
        rid = chatroom.create_room("t", [{"agent": "claude"}])["id"]
        for i in range(30):
            chatroom.post_message(rid, "claude", f"words {i}")
        with mock.patch.object(asks, "cards_ready", return_value=True), \
                mock.patch.object(dashboard, "_annotate_room_liveness"):
            dashboard.warm_room(rid)
        chatroom.post_message(rid, "claude", "one more")
        room, seen = chatroom.get_room(rid, public=False), []
        self.assertIsInstance(room["messages"], chat_log.LogMessages)
        with mock.patch.object(asks, "_is_card", lambda m: bool(seen.append(m["text"]))):
            asks._card_messages(room)
        self.assertEqual(seen, ["one more"])

    def test_cards_are_those_of_the_whole_chat(self):
        rng, rid = random.Random(7), self.team_room()
        for k in range(40):
            self.grow(rid, rng)
            if k % 3:
                continue
            room = chatroom.get_room(rid, public=False)
            got = []
            for r in (room, {**room, "messages": list(room["messages"])}):
                asks._CARDS.pop(rid, None)
                with mock.patch.object(asks, "_room_of", return_value=r):
                    cards, read = asks._room_cards({"id": rid})
                got.append((cards, read.ids))
            self.assertEqual(got[0], got[1])
        self.assertTrue(got[0][0])
        kept, ids = room["messages"].such("cards", asks._is_card)
        self.assertEqual([m["id"] for m in kept], [m["id"] for m in room["messages"] if asks._is_card(m)])
        self.assertEqual(ids, {m["id"] for m in room["messages"]})
        seen = []
        chatroom.post_message(rid, "claude", "one more")
        chatroom.get_room(rid, public=False)["messages"].such("cards", lambda m: seen.append(m["id"]) or asks._is_card(m))
        self.assertLess(len([i for i in seen if i not in {m["id"] for m in kept}]), 3)


class TheSetting(with_lists._Rooms):
    READS = ("readListsFrom", "readInboxFrom", "readChatsFrom")

    def setUp(self):
        super().setUp()
        home = self.path / "hub"
        home.mkdir()
        for where, name, value in ((dashboard, "DASHBOARD_DIR", home), (dashboard, "SETTINGS_FILE", home / "settings.json"),
                                   (dashboard, "_READ_FROM_WAS", {}), (dashboard.experimental, "allowed", lambda: True)):
            p = mock.patch.object(where, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.status = home / dashboard.state_db.STATUS_NAME
        self.status.write_text(json.dumps({k: {"switched": True} for _s, k in dashboard._LEAVE_MEMORY}), encoding="utf-8")

    def settings(self, **fields):
        dashboard.SETTINGS_FILE.write_text(json.dumps(
            {"database": True, "experimental": True, **dict.fromkeys(self.READS, "database"), **fields}), encoding="utf-8")

    def failing(self, *paths, error=OSError(24, "Too many open files")):
        real = dashboard.durable.read_kept

        def read(path):
            if path in paths:
                raise error
            return real(path)
        return mock.patch.object(dashboard.durable, "read_kept", read)

    def test_only_with_all_three_reads_on_the_database(self):
        for off in (*self.READS, None):
            for other in ("side", "files"):
                self.settings(**({off: other} if off else {}))
                self.assertEqual(dashboard.chats_leave_memory(), off is None)
        self.settings(experimental=False)               # the database is for everyone
        self.assertTrue(dashboard.chats_leave_memory())

    def test_the_settings_are_read_once_for_it(self):
        self.settings()
        with mock.patch.object(dashboard, "load_settings", wraps=dashboard.load_settings) as load:
            self.assertTrue(dashboard.chats_leave_memory())
        self.assertEqual(load.call_count, 1)

    def test_settings_that_cannot_be_read_change_nothing(self):
        for error in (OSError(24, "Too many open files"), PermissionError(32, "in use"),
                      UnicodeDecodeError("utf-8", b"x", 0, 1, "cut")):
            for on in (False, True):
                self.settings(**({} if on else dict.fromkeys(self.READS, "files")))
                self.assertEqual(dashboard.chats_leave_memory(), on)
                with mock.patch.object(chatroom, "LEAN", dashboard.chats_leave_memory), \
                        mock.patch.object(chatroom, "_LEAN_WAS", {"on": on}):
                    rid = chatroom.create_room("t", [{"agent": "claude"}])["id"]
                    chatroom.room_index()
                    held = chatroom._INDEX[rid]
                    with self.failing(dashboard.SETTINGS_FILE, error=error):
                        self.assertEqual(dashboard.chats_leave_memory(), on)
                        self.assertEqual(dashboard.chats_from(), "database" if on else "files")
                        chatroom.room_index()
                        self.assertIs(chatroom._INDEX[rid], held)       # nothing was read again
                        chatroom.post_message(rid, "claude", "saved all the same")
                        chatroom._INDEX.clear()
                        self.assertEqual(chatroom.get_room(rid)["messages"][-1]["text"], "saved all the same")

    def test_settings_never_read_yet_are_the_default(self):
        self.settings()
        with self.failing(dashboard.SETTINGS_FILE):
            self.assertFalse(dashboard.chats_leave_memory())
        self.assertTrue(dashboard.chats_leave_memory())

    def test_a_status_that_cannot_be_read_changes_nothing(self):
        self.settings()
        self.assertTrue(dashboard.chats_leave_memory())
        with self.failing(self.status), mock.patch.object(dashboard.durable, "read_json", return_value=None):
            self.assertTrue(dashboard.chats_leave_memory())
        self.status.write_text(json.dumps({"lists": {}}), encoding="utf-8")     # one that says no is believed
        self.assertFalse(dashboard.chats_leave_memory())

    def test_one_failed_read_of_the_status_changes_nothing(self):
        self.settings()
        self.assertEqual(dashboard.chats_from(), "database")
        real, reads = dashboard.state_db.read_status, []

        def first_fails(folder):
            reads.append(folder)
            return {} if len(reads) == 1 else real(folder)
        with mock.patch.object(dashboard.state_db, "read_status", first_fails):
            self.assertEqual(dashboard.chats_from(), "database")
        self.assertEqual(len(reads), 1)             # one decision, one read

    def test_the_last_answer_stays_with_its_own_hub(self):
        self.settings()
        self.assertTrue(dashboard.chats_leave_memory())
        other = self.path / "other"
        other.mkdir()
        with mock.patch.object(dashboard, "DASHBOARD_DIR", other), \
                mock.patch.object(dashboard, "SETTINGS_FILE", other / "settings.json"):
            self.settings()
            with self.failing(dashboard.SETTINGS_FILE):
                self.assertEqual(dashboard.chats_from(), "files")   # never read here
                self.assertFalse(dashboard.chats_leave_memory())
            self.assertEqual(dashboard.chats_from(), "side")        # no status in this folder
        with self.failing(dashboard.SETTINGS_FILE):
            self.assertTrue(dashboard.chats_leave_memory())         # and the first hub keeps its own

    def test_switched_while_the_hub_runs(self):
        rid = chatroom.create_room("t", [{"agent": "claude"}])["id"]
        chatroom.post_message(rid, "claude", "one")
        for on, kind in ((True, chat_log.LogMessages), (False, list)):
            with mock.patch.object(chatroom, "LEAN", lambda on=on: on):
                chatroom.room_index()
                msgs = chatroom.get_room(rid, public=False)["messages"]
                self.assertIs(type(msgs), kind)
                chatroom.post_message(rid, "claude", f"with {on}")
                self.assertIs(type(chatroom.get_room(rid, public=False)["messages"]), kind)
        self.assertEqual([m["text"] for m in chatroom.get_room(rid)["messages"]][-3:], ["one", "with True", "with False"])

    def test_a_card_is_held_once(self):
        rid = chatroom.create_room("t", [{"agent": "claude"}], fields={"spec": "long words"})["id"]
        held = chatroom._INDEX.get(rid) or chatroom.room_index() and chatroom._INDEX[rid]
        room = {k: copy.deepcopy(v) for k, v in held["room"].items() if k != "messages"}
        room["title"] = "newer"
        got = chatroom.held_once(room)
        self.assertEqual(got, room)
        self.assertIs(got["participants"], held["room"]["participants"])


if __name__ == "__main__":
    unittest.main()

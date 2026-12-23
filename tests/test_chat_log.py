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
        yes = lambda m: True        # noqa: E731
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
        self.assertEqual(chatroom.messages_where(msgs, yes, chatroom.ROWS_IDS, (json.dumps(ids),)), [plain[1], plain[-1]])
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
            while not stop.is_set():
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
        with mock.patch.object(points, "derive_follow_ups", side_effect=OSError("busy")):
            points.sync(rid, force=True)
        with mock.patch.object(points, "derive_follow_ups", return_value=False) as derive:
            points.sync(rid, force=True)
            points.sync(rid, force=True)
        self.assertEqual(derive.call_count, 1)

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
    def test_only_with_all_three_reads_on_the_database(self):
        for off in ("lists_from", "inbox_from", "chats_from", None):
            with mock.patch.multiple(dashboard, **{f: (lambda v=("both" if f == off else "database"): v)
                                                  for f in ("lists_from", "inbox_from", "chats_from")}):
                self.assertEqual(dashboard.chats_leave_memory(), off is None)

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

"""Each kind of state that moved out of one process (#498, docs/copies.md): what
one copy of the hub changes, another sees within a second."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from copies_peer import copies_of_hub       # noqa: E402

SETUP = """
import dashboard as d
import chatroom, chat_store, points, threads, sends, po_messages, changes, time
def room(title="t"):
    return chatroom.create_room(title, [{"identity": "claude", "agent": "claude"}])["id"]
"""


class Hubs(unittest.TestCase):
    """Two copies for all the tests of a class: loading the hub takes a while."""
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.home = Path(tmp.name)
        cm = copies_of_hub(cls.home, SETUP)
        cls.a, cls.b = cm.__enter__()
        cls.addClassCleanup(cm.__exit__, None, None, None)


class Chats(Hubs):
    def test_rooms(self):
        rid = self.a("room()")
        self.b.soon(f"(chatroom.get_room({rid!r}) or {{}}).get('title')", "t")
        for i in range(20):         # turn by turn, faster than a file's clock ticks
            one = (self.a, self.b)[i % 2]
            one.run(f"chatroom.post_message({rid!r}, 'user', 'm{i}')")
        want = [f"m{i}" for i in range(20)]
        for one in (self.a, self.b):
            self.assertEqual(one(f"[m['text'] for m in chatroom.get_room({rid!r})['messages'] if m['text'][0] == 'm']"),
                             want)
        self.assertTrue(self.b(f"chatroom.delete_room({rid!r})"))
        self.a.soon(f"chatroom.get_room({rid!r}) is None")
        self.a.soon(f"any(r['id'] == {rid!r} for r in chatroom.room_index())", False)

    def test_messages_from_both_at_once(self):
        rid = self.a("room()")
        for one, w in ((self.a, "a"), (self.b, "b")):
            one.send(f"for i in range(40): chatroom.post_message({rid!r}, 'user', '{w}%d' % i)", "exec")
        self.a.answer(), self.b.answer()
        for one in (self.a, self.b):
            got = one(f"[m['text'] for m in chatroom.get_room({rid!r})['messages']]")
            self.assertEqual(sorted(t for t in got if t[0] in "ab"),
                             sorted(f"{w}{i}" for w in "ab" for i in range(40)))

    def test_the_counter_tells_of_a_save(self):
        self.b.run("at = changes.revision()")
        rid = self.a("room()")
        self.b.soon(f"{{'kind': 'chat', 'id': {rid!r}}} in changes.since(at)['changes']")

    def test_points_and_threads(self):
        rid = self.a("room()")
        self.a.run(f"points.load({rid!r}); threads.load_side({rid!r})")
        for i in range(10):
            one, two = (self.a, self.b) if i % 2 else (self.b, self.a)
            one.run(f"with points._LOCK:\n    led = points.load({rid!r}); led['next'] = {i + 1}; points._save({rid!r}, led)\n"
                    f"with threads._LOCK:\n    s = threads.load_side({rid!r}); s['names']['x'] = 'n{i}'; "
                    f"threads._save_side({rid!r}, s)")
            self.assertEqual(two(f"points.load({rid!r})['next']"), i + 1)
            two.run(f"with threads._LOCK: got = threads.load_side({rid!r})['names']")
            self.assertEqual(two("got")["x"], f"n{i}")
        self.assertGreater(self.a(f"points.SAVES[{rid!r}]"), 5, "what is worked out of the ledger is stale")

    def test_who_types_a_notice(self):
        self.a.run("with threads._LOCK: threads._TYPING.add(('room-1', 'm1'))")
        self.b.run("with threads._LOCK: n = ('room-1', 'm1') in threads._TYPING")
        self.assertTrue(self.b("n"))
        self.a.run("with threads._LOCK: threads._TYPING.clear()")
        self.b.soon("len(threads._TYPING)", 0)

    def test_a_send_queued_in_another_copy_is_not_failed(self):
        rid = self.a("room()")
        self.a.run(f"sends._save({rid!r}, [{{'key': 'k', 'state': 'queued', 'text': 'x', 'at': time.time(), "
                   f"'stateAt': time.time(), 'boot': sends._boot(), 'error': ''}}])")
        self.assertEqual(self.b(f"sends.reconcile({rid!r})[0]['state']"), "queued")
        self.a.run(f"sends._save({rid!r}, [{{**sends._load({rid!r})[0], 'boot': 'gone'}}])")
        self.assertEqual(self.b(f"sends.reconcile({rid!r})[0]['state']"), "failed")


class LeanChats(Hubs):
    """With whole chats out of memory: a list holds places in the log, which another copy may replace."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for one in (cls.a, cls.b):
            one.run("import chat_log\nchatroom.LEAN = lambda: True")

    def test_a_log_another_copy_replaced(self):
        rid = self.a("room()")
        self.a.run(f"for i in range(12): chatroom.post_message({rid!r}, 'user', 'm%d' % i)")
        self.a.run(f"ids = [m['id'] for m in chatroom.get_room({rid!r})['messages'] if m['text'][0] == 'm']")
        texts = "[m['text'] for m in held if m['text'][0] == 'm']"
        want = [f"m{i}" for i in range(12)]
        for gone in (3, 5, 7):          # again and again: a new file may get the number of one before
            self.b.run(f"held = chatroom.get_room({rid!r}, public=False, copy_room=False)['messages']")
            self.assertEqual(self.b("type(held).__name__"), "LogMessages")
            self.assertIsNone(self.b("held._lines.frozen"), "a fresh list was taken for an old one")
            self.assertTrue(self.a(f"chatroom.withdraw_message({rid!r}, ids[{gone}])"))
            want.remove(f"m{gone}")
            self.assertEqual(self.b(texts), want)
            self.b.run(f"now = chatroom.get_room({rid!r}, public=False, copy_room=False)['messages']")
            self.assertEqual(self.b("[m['text'] for m in now if m['text'][0] == 'm']"), want)

    def test_replaced_twice_while_held(self):
        rid = self.a("room()")
        self.a.run(f"for i in range(12): chatroom.post_message({rid!r}, 'user', 'm%d' % i)")
        self.a.run(f"ids = [m['id'] for m in chatroom.get_room({rid!r})['messages'] if m['text'][0] == 'm']")
        self.b.run(f"held = chatroom.get_room({rid!r}, public=False, copy_room=False)['messages']")
        self.assertTrue(self.a(f"chatroom.withdraw_message({rid!r}, ids[2])"))
        self.assertTrue(self.a(f"chatroom.withdraw_message({rid!r}, ids[4])"))
        got = self.b("[m['text'] for m in held if m['text'][0] == 'm']")
        self.assertEqual(got, [f"m{i}" for i in range(12) if i not in (2, 4)])


if __name__ == "__main__":
    unittest.main()

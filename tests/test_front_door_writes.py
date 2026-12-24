"""tools/front_door_writes.py (ED-503): the same writes to today's server and to
the front door leave the same answers and the same saved state."""
import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import front_door_compare  # noqa: E402
import front_door_writes as fw  # noqa: E402
import request_kinds  # noqa: E402

try:
    import front_door_app
except ImportError:
    front_door_app = None


class Recording(unittest.TestCase):
    def test_every_kind_of_write_is_in_it(self):
        self.assertEqual(fw.not_replayed(), set())

    def test_a_write_refused_while_the_hub_types_is_sent_again(self):
        hub = fw.Hub.__new__(fw.Hub)
        hub.names, hub.busy, hub.cookie, hub.port, hub.conn = {}, 0, "", 1, mock.Mock()
        busy = (409, {}, b'{"error": "not_typed", "cause": "busy"}')
        for last in ((200, {}, b'{"ok": true}'), (409, {}, b'{"error": "not_running"}')):
            hub.busy = 0
            with mock.patch.object(fw, "ask", side_effect=[busy, busy, last]):
                answer, _ = hub.send(fw.W("/api/room/command", {"text": "/compact"}))
            self.assertEqual((answer, hub.busy), (last, 2))

    def test_typed_lines_are_compared_but_for_their_order(self):
        one, two = {"hash": "1", "kind": "human", "senderId": "user"}, {"hash": "2", "kind": "human", "senderId": "user"}
        apart = [{"id": "a", "at": 1, **one}, {"id": "b", "at": 2, **two}]
        together = [{"id": "c", "at": 3, "hash": "12", "kind": "human", "parts": [{**two, "chars": 1}, {**one, "chars": 1}]}]
        self.assertEqual(fw.typed_lines(apart), fw.typed_lines(together))
        self.assertNotEqual(fw.typed_lines(apart), fw.typed_lines([*apart, apart[0]]))
        self.assertNotEqual(fw.typed_lines(apart), fw.typed_lines([{**apart[0], "senderId": "x"}, apart[1]]))

    def test_a_round_waits_for_the_lines_that_wait(self):
        hub = fw.Hub.__new__(fw.Hub)
        with tempfile.TemporaryDirectory() as d:
            hub.home = Path(d)
            hub.typed()
            held = hub.home / ".ensemble" / "menu-held.json"
            held.parent.mkdir()
            held.write_text('{"held": []}', encoding="utf-8")
            hub.typed()
            held.write_text('{"held": [{"items": [{}]}]}', encoding="utf-8")
            with self.assertRaises(SystemExit):
                hub.typed(seconds=0.2)

    def test_a_value_left_out_is_only_that_value(self):
        a = {"theme": "dark", "other": 1}
        b = {"theme": "light", "other": 2}
        self.assertEqual(fw.unlike("x/.claude/settings.json", a, b), {".other": [1, 2]})
        self.assertEqual(set(fw.unlike(".ensemble/settings.json", a, b)), {".theme", ".other"})

    def test_open_cards_are_compared_unless_one_side_still_reads_them(self):
        def answer(cards, **more):
            return {"body.points": {"needs": {"decisions": cards, **more}, "n": 1}}
        self.assertTrue(fw.unlike("POST /api/room/ask", answer([1]), answer([])))
        self.assertFalse(fw.unlike("POST /api/room/ask", answer([1]), answer([], pending=True)))

    def test_the_comparison_of_reads_asks_no_write(self):
        with mock.patch.object(front_door_compare, "ask", return_value=(200, {}, b"{}")):
            try:
                asked = front_door_compare.every_kind(1, Path("/none"), ["room-00000001"])
            except (KeyError, IndexError, TypeError, OSError) as e:
                self.fail(f"every_kind: {e!r}")
        writes = {(m, p) for m, p, kind, _ in request_kinds.KINDS if kind == request_kinds.WRITE}
        self.assertFalse({(m, t.split("?")[0]) for m, t, _, _ in asked} & writes)


@unittest.skipIf(front_door_app is None or os.name == "nt", "needs the front door's packages, and git as on a Unix")
class Replay(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix="ens-writes-test-", ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)

    def test_an_id_of_letters_alone_is_an_id(self):
        self.assertEqual(fw.Hub.ID.sub("ID", "room-bceabbab room-12345678 a word"), "room-ID room-ID a word")

    def test_an_upload_left_unfinished_is_seen(self):
        hub = fw.Hub.__new__(fw.Hub)
        hub.home, hub.port, hub.ids = self.dir, 1, {}
        self.assertEqual(hub.state({})["(uploads left unfinished)"], 0)
        (self.dir / "a").mkdir()
        (self.dir / "a" / ".b.x.upload.tmp").write_bytes(b"1")
        self.assertEqual(hub.state({})["(uploads left unfinished)"], 1)

    def test_nothing_differs(self):
        out = self.dir / "result.json"
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "front_door_writes.py"), "--out", str(out)],
                              capture_output=True, encoding="utf-8", timeout=280)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-3000:])
        got = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((got["answersDiffer"], got["stateDiffers"]), ([], []))
        self.assertGreater(got["files"], 40)

    def test_a_planted_difference_is_found_in_the_answer_and_in_the_state(self):
        fill = fw.Hub.fill

        def other(hub, x, as_url=False):
            x = fill(hub, x, as_url)
            return x.replace("<side>", hub.home.parent.name) if isinstance(x, str) else x
        with mock.patch.object(fw.Hub, "fill", other):
            got = fw.replay(self.dir, writes=[
                fw.W("/api/favorite-themes", {"theme": "same", "favorite": True}),
                fw.W("/api/room/say", {"roomId": "<live>", "text": "from <side>"})])
        self.assertEqual([d["write"] for d in got["answersDiffer"]], [1])
        self.assertIn("from today", str(got["answersDiffer"]))
        # (The comparison names a room by its order, "room-id2": the two sides draw their own ids.)
        self.assertRegex(" ".join(d["file"] for d in got["stateDiffers"]), r"\.ensemble/rooms/messages/room-id\d+\.jsonl")
        self.assertNotIn(".ensemble/settings.json", [d["file"] for d in got["stateDiffers"]])


if __name__ == "__main__":
    unittest.main()

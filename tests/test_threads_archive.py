"""Old threads (#319): the Threads list is in order of each thread's latest
message; a thread can be put away (archived: out of the lists and the
channel until a message comes to it) or deleted (gone from the lists and
the channel for good, its transcripts and points kept as they are)."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
from pathlib import Path
from unittest import mock

import dashboard
import chatroom
import points
import prune
import threads
from tests import test_points as tp
from tests.test_threads import http_get


class OldThreads(tp._World):
    def setUp(self):
        super().setUp()
        threads.forget()
        self.addCleanup(threads.forget)
        self.rid = self.solo_room()
        p = mock.patch.object(threads, "is_threaded", lambda rid, projects=None: rid == self.rid)
        p.start()
        self.addCleanup(p.stop)
        t = self.t0
        # Both sent as new threads (#367: only the person starts one).
        one, ids = self.send(self.rid, "Make the chart wider", key="k1", at=t)
        threads.note_send(self.rid, "", "k1", ids, False, one, now=t, new=True)
        self.add("sid-1", tp.turn("user", one, t + 1), tp.turn("assistant", "Re P1: done, it is wider.", t + 2))
        two, ids = self.send(self.rid, "Fix the login page", key="k2", at=t + 100)
        threads.note_send(self.rid, "", "k2", ids, False, two, now=t + 100, new=True)
        self.add("sid-1", tp.turn("user", two, t + 101), tp.turn("assistant", "Re P2: fixed.", t + 102))
        # A later answer in P1: P1 is the thread updated last, though started first.
        self.add("sid-1", tp.turn("assistant", "Re P1: and taller now.", t + 300))
        points.sync(self.rid, force=True)
        threads.build(self.rid)

    def channel(self, **q):
        extra = "".join(f"&{k}={v}" for k, v in q.items())
        status, ch = http_get(f"/api/room/channel?id={self.rid}{extra}")
        self.assertEqual(status, 200, ch)
        return ch

    def rebuild(self):
        threads.forget()            # memory dropped: what is kept is read from disk
        points.sync(self.rid, force=True)
        threads.build(self.rid)

    def test_the_threads_list_is_in_order_of_latest_message(self):
        ch = self.channel(threads=1)
        self.assertEqual([t["id"] for t in ch["threadList"]], ["P1", "P2"])
        self.assertEqual(ch["threadList"][0]["updatedAt"], int(self.t0 + 300))
        self.assertEqual(ch["archivedThreads"], [])
        self.assertEqual(ch["threadCount"], 2)

    def test_archive_hides_restore_brings_back_a_new_message_returns_it(self):
        self.assertEqual(threads.archive(self.rid, ["P2"], now=self.t0 + 500), ["P2"])
        self.rebuild()
        ch = self.channel(threads=1)
        self.assertEqual([t["id"] for t in ch["threadList"]], ["P1"])
        self.assertEqual([t["id"] for t in ch["archivedThreads"]], ["P2"])
        self.assertEqual(ch["threadCount"], 1)
        self.assertNotIn("sid-1:2", [i["mid"] for i in self.channel()["items"]], "its first message left the chat")
        threads.restore(self.rid, ["P2"])
        self.rebuild()
        self.assertEqual([t["id"] for t in self.channel(threads=1)["threadList"]], ["P1", "P2"])
        # Put away again, then a message comes to it: back by itself, on top.
        threads.archive(self.rid, ["P2"], now=self.t0 + 500)
        self.add("sid-1", tp.turn("assistant", "Re P2: one more fix.", self.t0 + 600))
        self.rebuild()
        ch = self.channel(threads=1)
        self.assertEqual([t["id"] for t in ch["threadList"]], ["P2", "P1"])
        self.assertEqual(ch["archivedThreads"], [])

    def test_an_archived_thread_does_not_ring_the_bell(self):
        threads.archive(self.rid, ["P1"], now=self.t0 + 500)
        with mock.patch.dict(threads._INDEX):
            self.rebuild()
            idx = threads.build(self.rid)
            idx["threads"]["P1"]["unread"] = 3       # replies not seen
            self.assertFalse(threads._unread(idx["threads"]["P1"]))

    def test_delete_lasts_and_keeps_transcripts_and_points(self):
        led_file = points._path(self.rid)
        before = led_file.read_bytes()
        turns = [dict(t) for t in self.turns["sid-1"]]
        self.assertEqual(threads.delete(self.rid, None, ["P1"], now=self.t0 + 700), ["P1"])
        self.rebuild()
        ch = self.channel(threads=1)
        self.assertEqual([t["id"] for t in ch["threadList"]], ["P2"])
        self.assertEqual(ch["archivedThreads"], [])
        mids = [i["mid"] for i in self.channel()["items"]]
        self.assertNotIn("sid-1:0", mids)
        self.assertNotIn("sid-1:4", mids)
        self.assertEqual(http_get(f"/api/room/thread?id={self.rid}&t=P1")[0], 404)
        self.assertEqual(led_file.read_bytes(), before, "the points ledger is not touched")
        self.assertEqual(self.turns["sid-1"], turns, "the transcript is not touched")
        self.assertEqual({p["id"] for p in points.load(self.rid)["points"]} >= {"P1", "P2"}, True)
        # A follow-up after the delete starts it again from that message.
        self.add("sid-1", tp.turn("assistant", "Re P1: one last thing.", self.t0 + 800))
        self.rebuild()
        th = http_get(f"/api/room/thread?id={self.rid}&t=P1")[1]
        self.assertEqual([i["mid"] for i in th["items"]], ["sid-1:5"])
        self.assertEqual(th["thread"]["root"], "sid-1:5")

    def card(self, cid, ts, pid):
        room = chatroom.get_room(self.rid, public=False)
        room["messages"].append({"id": cid, "from": "claude", "ts": ts, "text": f"About {pid}",
                                 "asks": [{"question": f"Which way for {pid}?"}], "points": [pid]})
        chatroom.update_room(room)

    def test_a_deleted_threads_cards_go_back_to_the_chat_and_stay_out_of_it_when_it_starts_again(self):
        # #379 PO read: a card in a thread the person deletes was in no place
        # (kept out of the chat, its thread gone), and came back with it.
        self.card("c1", self.t0 + 5, "P1")
        self.rebuild()
        self.assertEqual(self.channel()["cardThreads"].get("c1"), "P1")
        self.assertEqual(threads.build(self.rid)["threads"]["P1"].get("cards"), ["c1"])
        threads.delete(self.rid, None, ["P1"], now=self.t0 + 700)
        self.rebuild()
        self.assertNotIn("c1", self.channel()["cardThreads"], "its card is in the main chat again")
        self.assertNotIn("c1", threads.build(self.rid)["cards"])
        # It starts again: a card from after the delete is in it, the old one is not.
        self.add("sid-1", tp.turn("assistant", "Re P1: one last thing.", self.t0 + 800))
        self.card("c2", self.t0 + 810, "P1")
        self.rebuild()
        idx = threads.build(self.rid)
        self.assertEqual(idx["threads"]["P1"]["root"], "sid-1:5")
        self.assertEqual(idx["threads"]["P1"].get("cards"), ["c2"])
        ch = self.channel()["cardThreads"]
        self.assertEqual(ch.get("c2"), "P1")
        self.assertNotIn("c1", ch)

    def post(self, path, body):
        raw = json.dumps(body).encode()
        h = dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version = path, "POST", "HTTP/1.1"
        h.requestline = f"POST {path} HTTP/1.1"
        h.headers = {"Host": "127.0.0.1", "Content-Type": "application/json", "Content-Length": str(len(raw))}
        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        h.client_address = ("127.0.0.1", 50000)
        h.log_message = lambda *a: None
        h.do_POST()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b" ", 2)[1]), json.loads(payload or b"{}")

    def test_the_threads_endpoint_archives_restores_and_deletes(self):
        status, out = self.post("/api/room/threads", {"roomId": self.rid, "action": "archive", "threads": ["P2"]})
        self.assertEqual((status, out["threads"]), (200, ["P2"]), out)
        self.assertIn("P2", threads.load_side(self.rid)["archived"])
        status, out = self.post("/api/room/threads", {"roomId": self.rid, "action": "restore", "threads": ["P2"]})
        self.assertEqual(out["threads"], ["P2"])
        status, out = self.post("/api/room/threads", {"roomId": self.rid, "action": "delete", "threads": ["P2", "P9"]})
        self.assertEqual(out["threads"], ["P2"], "a thread the chat does not have is not deleted")
        self.assertEqual(self.post("/api/room/threads", {"roomId": self.rid, "action": "burn", "threads": ["P1"]})[0], 400)
        self.assertEqual(self.post("/api/room/threads", {"roomId": self.rid, "action": "archive", "threads": "P1"})[0], 400)
        self.assertEqual(self.post("/api/room/threads", {"roomId": "room-0", "action": "archive", "threads": ["P1"]})[0], 404)

    def test_the_old_topics_endpoint_answers_gone(self):
        # P345: Topics were removed; GET and POST /api/room/topics answer 410
        # with a short JSON body, and nothing is archived.
        side = json.dumps(threads.load_side(self.rid), sort_keys=True)
        status, out = self.post("/api/room/topics", {"roomId": self.rid, "action": "archive", "topics": ["subject:P1"]})
        self.assertEqual((status, out.get("error")), (410, "gone"), out)
        self.assertTrue(out.get("message"))
        status, out = http_get(f"/api/room/topics?id={self.rid}")
        self.assertEqual((status, out.get("error")), (410, "gone"), out)
        self.assertEqual(json.dumps(threads.load_side(self.rid), sort_keys=True), side)

    def test_open_points_are_named(self):
        ch = self.channel(threads=1)
        p1 = next(t for t in ch["threadList"] if t["id"] == "P1")
        open_ = {p["id"] for p in points.load(self.rid)["points"] if p["state"] in points.LIVE}
        self.assertEqual(set(p1["openPoints"]), open_ & {"P1"})

    def test_cleanup_selects_old_threads_and_records_archive_delete_without_touching_memory(self):
        project = {"id": "proj-abcdef99", "name": "PO", "poRoomId": self.rid}
        cutoff = self.t0 + 250
        state = Path(self.temp.name)
        with mock.patch.object(dashboard, "load_projects", return_value=[project]):
            rows = dashboard.old_threads(cutoff)
            self.assertTrue(rows)
            self.assertTrue(all(r["at"] < cutoff for r in rows))
            self.assertTrue(all(r["kind"] == "thread" for r in rows), "threads only (P345)")
            self.assertTrue(all("openPoints" in r for r in rows))
            row = next(r for r in rows if r["id"] == "P2")
            room = chatroom.get_room(self.rid, public=False)
            transcript = [dict(t) for t in self.turns["sid-1"]]
            ledger = points._path(self.rid).read_bytes()
            hub = prune.Hub(
                state_dir=state, claude_dir=state / "claude", codex_dir=state / "codex",
                projects=lambda: [project], rooms=lambda: [room], live_rooms=lambda: set(),
                live_sessions=lambda: set(), room_sessions=lambda r: [], current_sessions=lambda r: set(),
                classify=lambda *a: ("own", ""), slim_room=lambda *a: True,
                forget_checkpoints=lambda *a: 0, checkpoint_counts=lambda *a: {},
                project_home=lambda p: str(state), documents_dir=lambda p: str(state / "Documents"),
                old_threads=dashboard.old_threads, thread_act=dashboard.old_thread_act)
            item = next(i for i in prune._old_threads(hub, cutoff) if i["tid"] == "P2")
            self.assertEqual(item["label"], "PO · Thread: " + row["name"])
            preview = {"days": 0, "groups": [{"id": "threads", "items": [item]}]}
            archived = prune.run(hub, preview, [item["id"]])
            self.assertEqual(archived["done"][0]["action"], "archive")
            self.assertIn("P2", threads.load_side(self.rid)["archived"])
            self.assertEqual(dashboard.old_thread_act({"kind": row["kind"], "room": self.rid, "id": row["id"]}, "delete", cutoff), "updated since, archived or gone")
            self.assertEqual(self.post("/api/room/threads", {"roomId": self.rid, "action": "restore", "threads": ["P2"]})[0], 200)
            threads.forget(); points.sync(self.rid, force=True); threads.build(self.rid)
            item = next(i for i in prune._old_threads(hub, cutoff) if i["tid"] == "P2")
            deleted = prune.run(hub, {"days": 0, "groups": [{"id": "threads", "items": [item]}]},
                                [item["id"]], actions={item["id"]: "delete"})
            self.assertEqual(deleted["done"][0]["action"], "delete")
            self.assertIn("P2", threads.load_side(self.rid)["deleted"])
            self.assertEqual(self.turns["sid-1"], transcript)
            self.assertEqual(points._path(self.rid).read_bytes(), ledger)
            log = (state / "logs" / "prune.log").read_text(encoding="utf-8")
            self.assertIn("archived", log)
            self.assertIn("deleted", log)


if __name__ == "__main__":
    import unittest
    unittest.main()

"""Images pasted or dropped into a chat, kept on the hub for the agent.

* an upload is stored in the room's task folder under attachments/, a pasted
  one named "<date time> screenshot.png", a dropped one by its own name, and a
  second of the same name is "-2", never an overwrite;
* refused before anything is stored: more than 20 MB (before the body is
  read), not a PNG/JPEG/GIF/WebP by its first bytes (whatever the header
  says), no length, an empty body, a body that ends early, a page of another
  site, a chat that is not there;
* served back only by a plain name inside that room's folder: "..", slashes,
  another room's file, a non-image name are refused;
* /api/room/say and /api/room/resume end the message with one
  "[image] <absolute path>" line per image; an image of another chat is copied
  into this one's folder once, however many times the send is retried;
* message_refs keeps those lines last, as they were, when it writes out links.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import attachments  # noqa: E402
import chatroom  # noqa: E402
import dashboard  # noqa: E402
import message_refs  # noqa: E402

PORT = 8798
MB = 1024 * 1024
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


class Body(io.RawIOBase):
    """A large body served lazily; counts what was read of it."""

    def __init__(self, size: int, head: bytes = PNG):
        self.left, self.head, self.read_bytes = size, head, 0

    def readable(self):
        return True

    on_read = None

    def read(self, n=-1):
        if self.on_read:
            self.on_read()
            self.on_read = None
        n = self.left if n is None or n < 0 else min(n, self.left)
        start = self.read_bytes
        self.left -= n
        self.read_bytes += n
        out = self.head[start:start + n]
        return out + b"\x00" * (n - len(out))


class Attachments(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.state = base / "state"
        self.state.mkdir()
        patches = [
            mock.patch.object(dashboard, "DASHBOARD_DIR", self.state),
            mock.patch.object(chatroom, "ROOMS_DIR", base / "rooms"),
            mock.patch.object(dashboard.Handler, "_agent_peer", lambda h: ""),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.task_dir = base / "Motors" / "fix_it"
        self.task_dir.mkdir(parents=True)
        self.rid = self.room("Fix it", self.task_dir)

    def room(self, title, task_dir=None):
        rid = chatroom.create_room(title, [{"identity": "claude", "agent": "claude", "model": "", "role": "engineer"}])["id"]
        if task_dir:
            full = chatroom.get_room(rid, public=False)
            full["taskDir"] = str(task_dir)
            chatroom.update_room(full)
        return rid

    # ---- requests ----

    def call(self, method, path, body=b"", headers=None, page=True, length=True):
        h = dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version = path, method, "HTTP/1.1"
        h.requestline = f"{method} {path} HTTP/1.1"
        size = body.left if isinstance(body, Body) else len(body)
        h.headers = {"Host": f"127.0.0.1:{PORT}", "Content-Type": "application/octet-stream"}
        if length and method == "POST":
            h.headers["Content-Length"] = str(size)
        if page:
            h.headers.update({"Cookie": f"ensemble_ui_{PORT}={dashboard._UI_KEY}", "Origin": f"http://127.0.0.1:{PORT}"})
        h.headers.update(headers or {})
        h.rfile = body if isinstance(body, Body) else io.BytesIO(body)
        h.wfile = io.BytesIO()
        h.client_address = ("127.0.0.1", 50000)
        h.server = SimpleNamespace(server_address=("127.0.0.1", PORT))
        h.log_message = lambda *a: None
        self.handler = h
        (h.do_POST if method == "POST" else h.do_GET)()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        status = int(head.split(b" ", 2)[1])
        heads = dict(l.split(": ", 1) for l in head.decode("latin-1").split("\r\n")[1:] if ": " in l)
        return status, heads, payload

    def upload(self, data, room=None, name=None, **kw):
        q = {"room": self.rid if room is None else room}
        if name is not None:
            q["name"] = name
        status, _h, payload = self.call("POST", f"/api/room/attachment?{urlencode(q)}", data, **kw)
        return status, json.loads(payload)

    def get(self, name, room=None):
        return self.call("GET", f"/api/room/attachment?{urlencode({'room': self.rid if room is None else room, 'name': name})}")

    def json_post(self, path, body):
        status, _h, payload = self.call("POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        return status, json.loads(payload)

    def folder(self):
        return self.task_dir / "attachments"

    # ---- storing ----

    def test_a_pasted_image_is_stored_in_the_task_folder_named_for_the_moment(self):
        status, r = self.upload(PNG)
        self.assertEqual(status, 200, r)
        self.assertRegex(r["name"], r"^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d screenshot\.png$")
        self.assertEqual(Path(r["path"]).parent, self.folder())
        self.assertEqual(Path(r["path"]).read_bytes(), PNG)
        self.assertEqual((r["type"], r["size"], r["room"]), ("image/png", len(PNG), self.rid))
        self.assertEqual(r["url"], dashboard.attachment_url(self.rid, r["name"]))

    def test_a_dropped_image_keeps_its_name_and_a_second_is_numbered(self):
        _s, a = self.upload(JPG, name="diagram.jpeg")
        _s, b = self.upload(JPG, name="diagram.jpeg")
        self.assertEqual((a["name"], b["name"]), ("diagram.jpg", "diagram-2.jpg"))
        self.assertEqual(sorted(os.listdir(self.folder())), ["diagram-2.jpg", "diagram.jpg"])

    def test_a_name_cannot_leave_the_folder(self):
        _s, r = self.upload(PNG, name="..\\..\\evil.png")
        self.assertEqual(Path(r["path"]).parent, self.folder())
        _s, r = self.upload(PNG, name="con.png")
        self.assertEqual(r["name"], "_con.png")

    def test_a_room_without_a_task_folder_keeps_them_in_the_state_dir(self):
        rid = self.room("PO")
        _s, r = self.upload(PNG, room=rid)
        self.assertEqual(Path(r["path"]).parent, self.state / "attachments" / rid)

    def test_over_20_mb_is_refused_before_the_body_is_read(self):
        body = Body(21 * MB)
        replied = []
        body.on_read = lambda: replied.append(b"413" in self.handler.wfile.getvalue()[:20])
        status, r = self.upload(body)
        self.assertEqual((status, r["error"]), (413, "too_large"))
        self.assertIn(replied, ([], [True]), "the body was read before the refusal")
        self.assertFalse(self.folder().exists())

    def test_twenty_mb_exactly_is_stored(self):
        status, r = self.upload(Body(20 * MB))
        self.assertEqual(status, 200, r)
        self.assertEqual(os.path.getsize(r["path"]), 20 * MB)

    def test_a_file_named_like_an_image_that_is_not_one_is_refused(self):
        status, r = self.upload(b"<html><script>alert(1)</script></html>", name="shot.png", headers={"Content-Type": "image/png"})
        self.assertEqual((status, r["error"]), (415, "not_an_image"))
        self.assertIn("shot.png", r["message"])
        self.assertFalse(self.folder().exists() and os.listdir(self.folder()))
        # Unnamed, the same bytes are a file of their own (never an image).
        status, r = self.upload(b"<html><script>alert(1)</script></html>", headers={"Content-Type": "image/png"})
        self.assertEqual(status, 200, r)
        self.assertRegex(r["name"], r"^\d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d file$")
        self.assertEqual((r["image"], r["type"]), (False, "application/octet-stream"))

    def test_no_length_an_empty_body_a_short_body_are_refused(self):
        status, r = self.upload(PNG, length=False)
        self.assertEqual((status, r["error"]), (411, "length_required"))
        status, r = self.upload(b"")
        self.assertEqual((status, r["error"]), (400, "empty"))
        stored = attachments.folder(chatroom.get_room(self.rid, public=False), self.state)
        with self.assertRaises(attachments.Refused) as e:
            attachments.store(chatroom.get_room(self.rid, public=False), self.state, io.BytesIO(PNG).read, len(PNG) + 100)
        self.assertEqual(e.exception.code, "incomplete")
        self.assertEqual(os.listdir(stored), [], "a part of an image was left behind")

    def test_another_site_and_an_unknown_chat_are_refused(self):
        status, r = self.upload(PNG, headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403, r)
        status, r = self.upload(PNG, room="room-nothere")
        self.assertEqual((status, r["error"]), (404, "no_such_room"))

    # ---- serving ----

    def test_a_stored_image_is_served_as_an_image(self):
        _s, r = self.upload(PNG)
        status, heads, data = self.get(r["name"])
        self.assertEqual((status, data), (200, PNG))
        self.assertEqual(heads["Content-Type"], "image/png")
        self.assertEqual(heads["X-Content-Type-Options"], "nosniff")

    def test_only_a_plain_image_name_inside_the_rooms_folder_is_served(self):
        _s, r = self.upload(PNG)
        other = self.room("Other", self.task_dir.parent / "other")
        (self.task_dir.parent / "other").mkdir()
        _s, o = self.upload(PNG, room=other, name="theirs.png")
        (self.folder() / "notes.txt").write_text("secret", encoding="utf-8")
        (self.task_dir / "outside.png").write_bytes(PNG)
        for name in ["../outside.png", "..\\outside.png", "sub/x.png", "../notes.txt", "..", "", " x.png",
                     "../../other/attachments/theirs.png"]:
            status, _h, payload = self.get(name)
            self.assertIn(status, (400, 404), name)
            self.assertNotEqual(payload, PNG, name)
        status, _h, _p = self.get("theirs.png")
        self.assertEqual(status, 404, "another room's image is served through this room")
        status, _h, data = self.get("theirs.png", room=other)
        self.assertEqual((status, data), (200, PNG))

    # ---- sending ----

    def test_say_ends_the_message_with_a_line_per_image(self):
        _s, a = self.upload(PNG)
        _s, b = self.upload(JPG, name="b.jpg")
        status, r = self.json_post("/api/room/say", {"roomId": self.rid, "text": "look at these", "attachments": [a["name"], {"room": self.rid, "name": b["name"]}]})
        self.assertEqual(status, 200, r)
        text = chatroom.get_room(self.rid, public=False)["messages"][-1]["text"]
        # The person's words are a point (points.py): its line comes before the images.
        self.assertEqual(text, f"look at these\n\n[point P1]\n\n[image] {a['path']}\n[image] {b['path']}")

    def test_say_takes_images_without_words_and_refuses_one_not_there(self):
        _s, a = self.upload(PNG)
        status, r = self.json_post("/api/room/say", {"roomId": self.rid, "text": "", "attachments": [a["name"]]})
        self.assertEqual(status, 200, r)
        self.assertEqual(chatroom.get_room(self.rid, public=False)["messages"][-1]["text"], f"[image] {a['path']}")
        n = len(chatroom.get_room(self.rid, public=False)["messages"])
        status, r = self.json_post("/api/room/say", {"roomId": self.rid, "text": "x", "attachments": ["gone.png"]})
        self.assertEqual((status, r["error"]), (404, "no_such_attachment"))
        status, r = self.json_post("/api/room/say", {"roomId": self.rid, "text": "x", "attachments": "a.png"})
        self.assertEqual((status, r["error"]), (400, "bad_attachments"))
        self.assertEqual(len(chatroom.get_room(self.rid, public=False)["messages"]), n, "a refused message was posted")

    def test_resume_carries_the_lines_and_brings_another_chats_image_once(self):
        other = self.room("PO")
        _s, a = self.upload(PNG, room=other)
        got = []
        with mock.patch.object(dashboard.Handler, "_resume_room",
                               # Delivered, as the real one would: an ok that did nothing is refused (sends.py).
                               lambda h, room, text="", to="", key="": got.append(text)
                               or dashboard.sends.mark(room["id"], [key], "delivered") or {"ok": True, "queued": 1}):
            for _ in range(2):          # a lost reply, sent again
                status, r = self.json_post("/api/room/resume", {"roomId": self.rid, "text": "see", "attachments": [{"room": other, "name": a["name"]}]})
                self.assertEqual(status, 200, r)
        copy = self.folder() / a["name"]
        self.assertEqual(got[0], f"see\n\n[point P1]\n\n[image] {copy}")
        self.assertEqual(copy.read_bytes(), PNG)
        self.assertEqual(os.listdir(self.folder()), [a["name"]], "a retried send copied the image again")

    def test_a_claude_transcript_gets_its_image_lines_back(self):
        # What Claude Code writes when "[image] <path>" is typed into it (seen live).
        att = self.folder()
        lines = [
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "text", "text": "[Image #1][Image #2]What do these show?\n[image]\n[image]"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBOR"}}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": f"[Image: source: {att / 'a.png'}]"}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": f"[Image: source: {att / 'b c.png'}]"}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Two screenshots."}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "[Image #3] a picture of my own"}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": "[Image: source: C:\\Pictures\\cat.png]"}]}},
        ]
        t = Path(self.tmp.name) / "t.jsonl"
        t.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        turns = dashboard._claude_text_turns(t)
        self.assertEqual([x["text"] for x in turns], [
            f"What do these show?\n\n[image] {att / 'a.png'}\n[image] {att / 'b c.png'}",
            "Two screenshots.",
            "[Image #3] a picture of my own",
        ])

    def test_a_po_chat_without_a_task_folder_gets_its_image_lines_back(self):
        # A PO room has no task folder: its images live in <state>/attachments/<room id>/.
        po = self.room("PO")
        _s, a = self.upload(PNG, room=po)
        lines = [
            {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "[Image #1]look\n[image]"}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": f"[Image: source: {a['path']}]"}]}},
        ]
        t = Path(self.tmp.name) / "po.jsonl"
        t.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        self.assertEqual([x["text"] for x in dashboard._claude_text_turns(t)], [f"look\n\n[image] {a['path']}"])
        self.assertFalse(attachments.is_attachment_path(self.state / "other" / "room-1" / "x.png", self.state))

    def test_a_retry_while_the_key_is_held_reuses_a_numbered_copy(self):
        other = self.room("PO")
        _s, a = self.upload(PNG, room=other, name="shot.png")
        self.folder().mkdir(parents=True, exist_ok=True)
        (self.folder() / "shot.png").write_bytes(JPG)        # a different image of that name is already here
        room = chatroom.get_room(self.rid, public=False)
        first = dashboard.attachment_paths(room, [{"room": other, "name": a["name"]}])
        again = dashboard.attachment_paths(room, [{"room": other, "name": a["name"]}])
        self.assertEqual(first, again)
        self.assertEqual(Path(first[0]).name, "shot-2.png")
        self.assertEqual(sorted(os.listdir(self.folder())), ["shot-2.png", "shot.png"])

    def test_a_duplicate_send_is_answered_before_its_images_are_looked_for(self):
        other = self.room("PO")
        _s, a = self.upload(PNG, room=other)
        body = {"roomId": self.rid, "text": "see", "key": "k1", "attachments": [{"room": other, "name": a["name"]}]}
        status, r = self.json_post("/api/room/say", body)
        self.assertEqual(status, 200, r)
        os.remove(a["path"])                                   # gone before the lost reply is retried
        status, r = self.json_post("/api/room/say", body)
        self.assertEqual((status, r.get("duplicate")), (200, True), r)

    # ---- the text ----

    def test_an_image_named_inside_a_point_takes_its_place(self):
        # The chat editor writes "[image] <name>" inside the point an image
        # was pasted into; the hub puts the stored path there. Images the
        # text does not name end it, as ever; split_images sees only those.
        text = "## Points (2)\n\n**1.** a\n[image] a.png\n\n[point P1]\n\n**2.** b\n\n[point P2]"
        out = message_refs.with_images(text, ["C:\\t\\attachments\\a.png", "/t/attachments/b.png"], ["a.png", "b.png"])
        self.assertEqual(out, "## Points (2)\n\n**1.** a\n[image] C:\\t\\attachments\\a.png\n\n[point P1]\n\n**2.** b\n\n[point P2]\n\n[image] /t/attachments/b.png")
        self.assertEqual(message_refs.split_images(out)[1], ["/t/attachments/b.png"])
        self.assertEqual(message_refs.all_images(out), ["C:\\t\\attachments\\a.png", "/t/attachments/b.png"])
        # Without the given names the file's own name places it; a name used
        # twice takes the first line; an unrelated text is unchanged.
        self.assertEqual(message_refs.with_images("x\n[image] a.png\n[image] a.png", ["/t/a.png"]), "x\n[image] /t/a.png\n[image] a.png")
        self.assertEqual(message_refs.with_images("x\n[image] other.png", ["/t/a.png"]), "x\n[image] other.png\n\n[image] /t/a.png")
        self.assertEqual(message_refs.with_images("plain", ["/t/a.png"], ["a.png"]), "plain\n\n[image] /t/a.png")

    def test_a_head_image_stays_above_the_first_point(self):
        # The editor names the head's images under the head: the hub's path
        # goes there, not to the end of the message (which is the last point).
        import points
        text = "## Points (2)\n\nIntro\n[image] h.png\n\n**1.** a\n[image] a.png\n\n**2.** b"
        typed = points._deliverable(text, ["P1", "P2"])
        out = message_refs.with_images(typed, ["/t/attachments/h.png", "/t/attachments/a.png"], ["h.png", "a.png"])
        self.assertEqual(out, ("## Points (2)\n\nIntro\n[image] /t/attachments/h.png\n\n"
                               "**1.** a\n[image] /t/attachments/a.png\n\n[point P1]\n\n**2.** b\n\n[point P2]"))
        head, items = message_refs.split_items(out)
        self.assertEqual(head, "## Points (2)\n\nIntro\n[image] /t/attachments/h.png")
        self.assertNotIn("[image]", items[1], "the last point has no image of its own")
        self.assertEqual(message_refs.split_images(out)[1], [], "none ends the message")
        self.assertEqual(message_refs.all_images(out), ["/t/attachments/h.png", "/t/attachments/a.png"])
        # Only the head has one: the same.
        alone = message_refs.with_images("## Points (1)\n\n[image] h.png\n\n**1.** a\n\n[point P1]", ["/t/attachments/h.png"], ["h.png"])
        self.assertEqual(alone, "## Points (1)\n\n[image] /t/attachments/h.png\n\n**1.** a\n\n[point P1]")

    def test_say_places_an_image_inside_its_point(self):
        _s, a = self.upload(PNG)
        _s, b = self.upload(JPG, name="b.jpg")
        body = f"## Points (2)\n\n**1.** first\n[image] {a['name']}\n\n**2.** second\n[image] {b['name']}"
        status, r = self.json_post("/api/room/say", {"roomId": self.rid, "text": body,
                                                     "attachments": [{"room": self.rid, "name": a["name"]}, b["name"]]})
        self.assertEqual(status, 200, r)
        text = chatroom.get_room(self.rid, public=False)["messages"][-1]["text"]
        self.assertEqual(text, f"## Points (2)\n\n**1.** first\n[image] {a['path']}\n\n[point P1]\n\n"
                               f"**2.** second\n[image] {b['path']}\n\n[point P2]")

    def test_a_claude_transcript_gets_a_points_image_back_in_its_point(self):
        att = self.folder()
        typed = f"## Points (2)\n\n**1.** first\n[image]\n\n[point P1]\n\n**2.** second\n\n[point P2]\n\n[image]"
        lines = [
            {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "[Image #1][Image #2]" + typed}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": f"[Image: source: {att / 'a.png'}]"}]}},
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": [{"type": "text", "text": f"[Image: source: {att / 'b.png'}]"}]}},
        ]
        t = Path(self.tmp.name) / "p.jsonl"
        t.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        self.assertEqual([x["text"] for x in dashboard._claude_text_turns(t)], [
            f"## Points (2)\n\n**1.** first\n[image] {att / 'a.png'}\n\n[point P1]\n\n**2.** second\n\n[point P2]\n\n[image] {att / 'b.png'}"])

    def transcript_turns(self, text, sources, one_entry=True):
        """The turns read from a transcript where ``text`` was typed and Claude
        Code logged its images' ``sources``: in one meta entry, a text block
        each (2.1.x, seen 2026-09-26), or an entry each (older)."""
        user = {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]
                + [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBOR"}}] * len(sources)}}
        block = lambda p: {"type": "text", "text": f"[Image: source: {p}]"}
        meta = lambda ps: {"type": "user", "isMeta": True, "message": {"role": "user", "content": [block(p) for p in ps]}}
        lines = [user] + ([meta(sources)] if one_entry else [meta([p]) for p in sources])
        t = Path(self.tmp.name) / "m.jsonl"
        t.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
        return [x["text"] for x in dashboard._claude_text_turns(t)]

    def test_every_points_image_comes_back_in_its_point(self):
        # P47: five points, 3 to 5 with a screenshot each. Claude Code began the
        # turn with a line of placeholders and logged the three sources in one
        # entry: only the first came back, and the line stayed.
        att = self.folder()
        a, b, c = (att / f"2026-09-26 06.4{i}.00 screenshot.png" for i in (3, 4, 7))
        typed = ("[Image #2] [Image #3] [Image #4]\n\n<pasted_content id=\"a6b4\">\n## Points (5)\n**1.** one\n[point P42]\n"
                 "**2.** two\n[point P43]\n**3.** three\n[image]\n[point P44]\n**4.** four\n[image]\n[point P45]\n"
                 "**5.** five\n[image]\n[point P46]\n</pasted_content id=\"a6b4\">\n")
        want = (f"## Points (5)\n**1.** one\n[point P42]\n**2.** two\n[point P43]\n**3.** three\n[image] {a}\n[point P44]\n"
                f"**4.** four\n[image] {b}\n[point P45]\n**5.** five\n[image] {c}\n[point P46]")
        self.assertEqual(self.transcript_turns(typed, [a, b, c]), [want])
        self.assertEqual(self.transcript_turns(typed, [a, b, c], one_entry=False), [want], "an entry each, as before")
        # Two of three points with one; the last point's image is its last line.
        two = "[Image #1][Image #2]## Points (3)\n\n**1.** one\n[image]\n\n[point P1]\n\n**2.** two\n\n[point P2]\n\n**3.** three\n[image]\n\n[point P3]"
        self.assertEqual(self.transcript_turns(two, [a, b]), [
            f"## Points (3)\n\n**1.** one\n[image] {a}\n\n[point P1]\n\n**2.** two\n\n[point P2]\n\n**3.** three\n[image] {b}\n\n[point P3]"])

    def test_one_two_and_three_images_without_points(self):
        att = self.folder()
        ps = [att / "a.png", att / "b.png", att / "c.png"]
        for n in (1, 2, 3):
            typed = "".join(f"[Image #{i + 1}] " for i in range(n)) + "what do these show?\n" + "\n".join(["[image]"] * n)
            lines = "\n".join(f"[image] {p}" for p in ps[:n])
            self.assertEqual(self.transcript_turns(typed, ps[:n]), [f"what do these show?\n\n{lines}"], n)
            self.assertEqual(self.transcript_turns(typed, ps[:n], one_entry=False), [f"what do these show?\n\n{lines}"], n)
        # Images only, no words.
        self.assertEqual(self.transcript_turns("[Image #1][Image #2]\n[image]\n[image]", ps[:2]),
                         [f"[image] {ps[0]}\n[image] {ps[1]}"])

    def test_an_image_from_elsewhere_keeps_its_placeholder_for_the_page(self):
        # Not this chat's: the hub cannot show it; the page drops the placeholder.
        att = self.folder()
        self.assertEqual(self.transcript_turns("[Image #1] [Image #2] mine\n[image]", ["C:\\Pictures\\cat.png", att / "a.png"]),
                         [f"[Image #1] mine\n\n[image] {att / 'a.png'}"])
        # One with its own "[image]" line, in a point before or between this
        # chat's: each of those stays in its own point, the other's line and
        # placeholder stay (the page shows neither).
        own, cat = att / "own.png", "C:\\Pictures\\cat.png"
        two = "[Image #1][Image #2]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n**2.** b\n[image]\n\n[point P2]"
        want = f"[Image #1]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n**2.** b\n[image] {own}\n\n[point P2]"
        self.assertEqual(self.transcript_turns(two, [cat, own]), [want])
        self.assertEqual(self.transcript_turns(two, [cat, own], one_entry=False), [want])
        three = two.replace("[Image #2]", "[Image #2][Image #3]") + "\n\n**3.** c\n[image]"
        self.assertEqual(self.transcript_turns(three.replace("## Points (2)", "## Points (3)"), [att / "a.png", cat, own]), [
            f"[Image #2]## Points (3)\n\n**1.** a\n[image] {att / 'a.png'}\n\n[point P1]\n\n**2.** b\n[image]\n\n[point P2]\n\n**3.** c\n\n[image] {own}"])
        # Trailing images with another's between them keep their order.
        tail = "[Image #1][Image #2][Image #3]look\n[image]\n[image]\n[image]"
        self.assertEqual(self.transcript_turns(tail, [att / "a.png", cat, own]),
                         [f"[Image #2]look\n[image]\n\n[image] {att / 'a.png'}\n[image] {own}"])

    def test_an_image_that_cannot_be_told_to_a_point_goes_below_the_words(self):
        # Review 2: one from elsewhere without a line, one with its line in
        # point 1, this chat's in point 2: two lines for three images, so the
        # hub cannot tell which is this chat's; never another point's.
        att = self.folder()
        own = att / "own.png"
        mixed = ("[Image #1][Image #2][Image #3]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n"
                 "**2.** b\n[image]\n\n[point P2]")
        want = (f"[Image #1][Image #2]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n"
                f"**2.** b\n[image]\n\n[point P2]\n\n[image] {own}")
        for one in (True, False):
            self.assertEqual(self.transcript_turns(mixed, ["C:/Pictures/pasted.png", "C:/Pictures/point.png", own], one), [want], one)
        # A literal "[image]" in a code sample is no image's line: one from
        # elsewhere without a line, this chat's in point 1, code in point 2.
        code = ("[Image #1][Image #2]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n"
                "**2.** b\n```text\n[image]\n```\n\n[point P2]")
        want = (f"[Image #1]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n"
                f"**2.** b\n```text\n[image]\n```\n\n[point P2]\n\n[image] {own}")
        for one in (True, False):
            self.assertEqual(self.transcript_turns(code, ["C:/Pictures/pasted.png", own], one), [want], one)
        # Review 3: a longer fence holds a shorter one, and its "[image]" too.
        long = code.replace("```text\n[image]\n```", "````markdown\n```text\n[image]\n```\n````")
        for one in (True, False):
            self.assertEqual(self.transcript_turns(long, ["C:/Pictures/pasted.png", own], one), [
                want.replace("```text\n[image]\n```", "````markdown\n```text\n[image]\n```\n````")], one)
        # Review 3: once one could not be told, the next is not either, though
        # the counts then match: this chat's two, then one from elsewhere.
        first, second = att / "first.png", att / "second.png"
        seq = ("[Image #1][Image #2][Image #3]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n"
               "**2.** b\n[image]\n\n[point P2]")
        want_seq = (f"[Image #3]## Points (2)\n\n**1.** a\n[image]\n\n[point P1]\n\n"
                    f"**2.** b\n[image]\n\n[point P2]\n\n[image] {first}\n[image] {second}")
        for one in (True, False):
            self.assertEqual(self.transcript_turns(seq, [first, second, "C:/Pictures/pasted.png"], one), [want_seq], one)
        # With every image this chat's, the code line stays and each is in its point.
        a = att / "a.png"
        self.assertEqual(self.transcript_turns(code.replace("[Image #1][Image #2]", "[Image #1]"), [a]), [
            f"## Points (2)\n\n**1.** a\n[image] {a}\n\n[point P1]\n\n**2.** b\n```text\n[image]\n```\n\n[point P2]"])

    def test_a_codex_turn_with_an_image_keeps_its_words(self):
        # What codex logs for an image pasted into it (seen live): the turn began
        # with "<image name=…>" and was dropped as injected context.
        from agents import codex
        content = [{"type": "input_text", "text": "<image name=[Image #1]>"}, {"type": "input_image", "image_url": "data:x"},
                   {"type": "input_text", "text": "</image>"}, {"type": "input_text", "text": "[Image #1] can you see this"}]
        text = codex._text_of(content)
        self.assertEqual(text, "[Image #1] can you see this")
        self.assertFalse(codex._is_synthetic(text))
        self.assertEqual(codex._text_of([{"type": "input_text", "text": "<environment_context>x</environment_context>"}]),
                         "<environment_context>x</environment_context>")

    def test_a_codex_po_keeps_every_image_line_where_it_was_typed(self):
        # Codex takes the typed "[image] <path>" lines as words: the turn it
        # logs is the message as sent, so 1, 2 and 3 images, in points or not,
        # reach the balloon in their places (placement: test_session_editor).
        from agents import codex
        att = self.folder()
        a, b, c = (att / f"{n}.png" for n in "abc")
        sent = [f"look\n\n[image] {a}",
                f"## Points (2)\n\n**1.** one\n[image] {a}\n\n[point P1]\n\n**2.** two\n[image] {b}\n\n[point P2]",
                f"## Points (3)\n\n**1.** one\n\n[point P3]\n\n**2.** two\n[image] {a}\n\n[point P4]\n\n**3.** three\n[image] {b}\n[image] {c}\n\n[point P5]"]
        rollout = Path(self.tmp.name) / "rollout.jsonl"
        rollout.write_text("\n".join(json.dumps({"type": "response_item", "timestamp": "2026-09-26T06:47:00Z", "payload": {
            "type": "message", "id": f"m{i}", "role": "user", "content": [{"type": "input_text", "text": t}]}}) for i, t in enumerate(sent)),
            encoding="utf-8")
        agent = codex.CodexAgent()
        agent.rollouts_for_session = lambda sid: [rollout]
        self.assertEqual([t["text"] for t in agent.read_turns("s")], sent)
        self.assertEqual(message_refs.all_images(sent[2]), [str(a), str(b), str(c)])

    def test_a_codex_commentary_message_is_interim(self):
        # #402 review 1: Codex logs a message written mid-turn with phase
        # "commentary" and the turn's last with "final_answer"; the first is
        # what Claude's transcripts mark interim, so a Codex PO's steps fold.
        from agents import codex
        rows = [("user", None, "merge #395"), ("assistant", "commentary", "Merging #395 now."),
                ("assistant", "commentary", "Checking the hub log."), ("assistant", "final_answer", "I merged #395."),
                ("assistant", None, "An older rollout: no phase.")]
        rollout = Path(self.tmp.name) / "rollout-phase.jsonl"
        rollout.write_text("\n".join(json.dumps({"type": "response_item", "timestamp": "2026-11-19T14:00:00Z", "payload": {
            "type": "message", "id": f"p{i}", "role": r, **({"phase": ph} if ph else {}),
            "content": [{"type": "input_text" if r == "user" else "output_text", "text": t}]}}) for i, (r, ph, t) in enumerate(rows)),
            encoding="utf-8")
        agent = codex.CodexAgent()
        agent.rollouts_for_session = lambda sid: [rollout]
        got = agent.read_turns("s")
        self.assertEqual([t["text"] for t in got], [t for _r, _p, t in rows])
        self.assertEqual([bool(t.get("interim")) for t in got], [False, True, True, False, False])

    def test_with_images_and_split_images(self):
        paths = [r"C:\t\attachments\a.png", "/t/attachments/b c.png"]
        text = message_refs.with_images("hello", paths)
        self.assertEqual(text, "hello\n\n[image] C:\\t\\attachments\\a.png\n[image] /t/attachments/b c.png")
        self.assertEqual(message_refs.split_images(text), ("hello", paths))
        self.assertEqual(message_refs.with_images("", paths[:1]), "[image] C:\\t\\attachments\\a.png")
        self.assertEqual(message_refs.with_images("hello", []), "hello")
        self.assertEqual(message_refs.split_images("[image] x.png\nthen words"), ("[image] x.png\nthen words", []))

    def test_links_are_written_out_and_the_images_stay_last(self):
        text = message_refs.with_images("see [#m1](msg:m1)", ["/t/a.png"])
        lookup = lambda mid: {"id": mid, "from": "codex", "text": "the earlier point", "ts": time.time()}
        out = message_refs.expand_message_refs(text, lookup)
        self.assertTrue(out.endswith("\n[image] /t/a.png"), out)
        self.assertEqual(message_refs.split_images(out)[1], ["/t/a.png"])
        self.assertEqual(message_refs.split_images(message_refs.strip_message_refs(text))[1], ["/t/a.png"])


    # ---- any file (#318) ----

    def test_any_kind_of_file_is_stored_under_its_own_name(self):
        kinds = {"report.pdf": b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj",
                 "data.csv": b"a,b\n1,2\n",
                 "sheet.xlsx": b"PK\x03\x04" + b"\x00" * 40,
                 "letter.docx": b"PK\x03\x04" + b"\x01" * 40,
                 "bundle.zip": b"PK\x03\x04" + b"\x02" * 40,
                 "notes.txt": "hello wörld\n".encode("utf-8"),
                 "Makefile": b"all:\n\techo hi\n"}
        for name, data in kinds.items():
            status, r = self.upload(data, name=name)
            self.assertEqual(status, 200, (name, r))
            self.assertEqual((r["name"], r["size"], r["image"]), (name, len(data), False))
            self.assertEqual(Path(r["path"]), self.folder() / name)
            self.assertEqual(Path(r["path"]).read_bytes(), data)
        self.assertEqual(sorted(os.listdir(self.folder())), sorted(kinds))

    def test_a_file_over_20_mb_is_refused_naming_the_limit(self):
        status, r = self.upload(Body(20 * MB + 1, head=b"%PDF-1.7"), name="big.pdf")
        self.assertEqual((status, r["error"]), (413, "too_large"))
        self.assertIn("at most 20 MB", r["message"])
        self.assertFalse(self.folder().exists())
        status, r = self.upload(Body(20 * MB, head=b"%PDF-1.7"), name="ok.pdf")
        self.assertEqual((status, r["name"]), (200, "ok.pdf"))

    def test_a_files_name_is_made_safe_and_never_taken_twice(self):
        cases = [("../x", "x"), ("..\\..\\evil.pdf", "evil.pdf"), ("C:\\Users\\me\\plan.md", "plan.md"),
                 ("résumé – 2026.docx", "résumé – 2026.docx"), ("日本語.txt", "日本語.txt"),
                 ("a<b>:c|d?.csv", "a_b__c_d_.csv"), ("con.txt", "_con.txt"), (".env", ".env"), (".gitignore", ".gitignore"),
                 ("trailing. ", "trailing"), ("x.not an ext", "x.not an ext")]
        for given, want in cases:
            status, r = self.upload(b"data", name=given)
            self.assertEqual((status, r["name"]), (200, want), given)
            self.assertEqual(Path(r["path"]).parent, self.folder(), given)
        _s, a = self.upload(b"one", name="dup.csv")
        _s, b = self.upload(b"two", name="dup.csv")
        _s, c = self.upload(b"three", name="sub/dup.csv")
        self.assertEqual((a["name"], b["name"], c["name"]), ("dup.csv", "dup-2.csv", "dup-3.csv"))
        self.assertEqual((self.folder() / "dup.csv").read_bytes(), b"one")

    def test_pages_drawings_and_scripts_only_ever_download(self):
        for name, data in [("page.html", b"<script>alert(1)</script>"), ("pic.svg", b"<svg onload='alert(1)'/>"),
                           ("run.js", b"alert(1)"), ("data.csv", b"a,b"), ("sheet.xlsx", b"PK\x03\x04xx")]:
            _s, r = self.upload(data, name=name)
            status, heads, got = self.get(r["name"])
            self.assertEqual((status, got), (200, data), name)
            self.assertTrue(heads["Content-Disposition"].startswith("attachment;"), (name, heads))
            self.assertEqual(heads["X-Content-Type-Options"], "nosniff")
            for active in ("html", "svg", "javascript"):
                self.assertNotIn(active, heads["Content-Type"], name)
            self.assertIn("sandbox", heads.get("Content-Security-Policy", ""), name)
        # An image and a PDF show inline; asked to, they download too.
        _s, r = self.upload(b"%PDF-1.7 x", name="r.pdf")
        _s, heads, _d = self.get(r["name"])
        self.assertEqual((heads["Content-Type"], heads["Content-Disposition"].split(";")[0]), ("application/pdf", "inline"))
        _s, heads, _d = self.call("GET", f"/api/room/attachment?{urlencode({'room': self.rid, 'name': r['name'], 'download': '1'})}")
        self.assertEqual(heads["Content-Disposition"].split(";")[0], "attachment")
        _s, r = self.upload(PNG)
        _s, heads, _d = self.get(r["name"])
        self.assertEqual(heads["Content-Disposition"].split(";")[0], "inline")

    def test_a_files_size_is_told_without_its_bytes(self):
        _s, r = self.upload(b"a,b\n1,2\n", name="data.csv")
        status, heads, payload = self.call("GET", f"/api/room/attachment?{urlencode({'room': self.rid, 'name': r['name'], 'info': '1'})}")
        self.assertEqual(status, 200)
        self.assertIn("application/json", heads["Content-Type"])
        d = json.loads(payload)
        self.assertEqual((d["name"], d["size"]), ("data.csv", 8))
        status, _h, _p = self.call("GET", f"/api/room/attachment?{urlencode({'room': self.rid, 'name': '../x', 'info': '1'})}")
        self.assertEqual(status, 400)

    def test_a_dotfile_keeps_its_dot_and_a_bare_image_extension_is_refused(self):
        status, r = self.upload(b"KEY=1\n", name=".env")
        self.assertEqual((status, r["name"], r["image"]), (200, ".env", False))
        status, _h, payload = self.call("GET", f"/api/room/attachment?{urlencode({'room': self.rid, 'name': '.env', 'info': '1'})}")
        self.assertEqual((status, json.loads(payload)["size"]), (200, 6))
        for bad in ("..", "."):
            status, _h, _p = self.call("GET", f"/api/room/attachment?{urlencode({'room': self.rid, 'name': bad, 'info': '1'})}")
            self.assertEqual(status, 400, bad)
        status, r = self.upload(b"not a picture", name=".png")
        self.assertEqual((status, r["error"]), (415, "not_an_image"))

    def test_files_travel_as_file_lines_and_alone_get_their_point(self):
        _s, a = self.upload(b"%PDF-1.7 x", name="spec.pdf")
        _s, b = self.upload(b"a,b", name="rows.csv")
        _s, c = self.upload(PNG)
        got = []
        with mock.patch.object(dashboard.Handler, "_resume_room",
                               lambda h, room, text="", to="", key="": got.append(text)
                               or dashboard.sends.mark(room["id"], [key], "delivered") or {"ok": True, "queued": 1}):
            status, r = self.json_post("/api/room/resume", {"roomId": self.rid, "text": "", "key": "k1",
                                                            "attachments": [a["name"], b["name"]]})
            self.assertEqual(status, 200, r)
            status, r = self.json_post("/api/room/resume", {"roomId": self.rid, "text": "and these", "key": "k2",
                                                            "attachments": [c["name"], a["name"]]})
            self.assertEqual(status, 200, r)
        self.assertEqual(got[0], f"[file] {a['path']}\n[file] {b['path']}\n\n[point P1]")
        self.assertEqual(got[1], f"and these\n\n[point P2]\n\n[image] {c['path']}\n[file] {a['path']}")
        self.assertEqual(message_refs.split_images(got[1]), ("and these\n\n[point P2]", [c["path"], a["path"]]))

    def test_a_file_named_inside_a_point_takes_its_place(self):
        text = "## Points (2)\n\n**1.** read this\n[file] spec.pdf\n\n**2.** and this\n[image] s.png"
        out = message_refs.with_images(text, ["/t/attachments/spec.pdf", "/t/attachments/s.png"])
        self.assertEqual(out, "## Points (2)\n\n**1.** read this\n[file] /t/attachments/spec.pdf\n\n"
                              "**2.** and this\n[image] /t/attachments/s.png")
        self.assertEqual(message_refs.all_images(out), ["/t/attachments/spec.pdf", "/t/attachments/s.png"])
        self.assertEqual(message_refs.image_line("C:/a/b.JPEG"), "[image] C:/a/b.JPEG")
        self.assertEqual(message_refs.image_line("C:/a/b.pdf"), "[file] C:/a/b.pdf")
        self.assertEqual(message_refs.image_line("C:/a/noext"), "[file] C:/a/noext")


if __name__ == "__main__":
    unittest.main()

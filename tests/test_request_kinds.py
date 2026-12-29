"""request_kinds.py names every request dashboard.py's Handler answers (#502)."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import ast
import unittest
from pathlib import Path

import dashboard
import request_kinds

ROOT = Path(__file__).resolve().parent.parent
# The Handler's methods that look at an address, and whose requests they answer.
ANSWERS = {"do_GET": "GET", "_do_GET": "GET", "_history_get": "GET", "do_POST": "POST", "_do_POST": "POST", "_push_post": "POST",
           "_do_PUT": "PUT", "_do_DELETE": "DELETE"}
# Literals there that are no address of their own.
NOT_KINDS = {("GET", "/session?"), ("POST", "/close"), ("POST", "/close-many"), ("POST", "/auto"),
             ("POST", "/api/files/"), ("POST", "/api/notify/")}


def written() -> set:
    """(method, address) of each address the Handler's dispatch names."""
    tree = ast.parse((ROOT / "dashboard.py").read_text(encoding="utf-8"))
    handler = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Handler")
    out = {("GET", p) for p in dashboard.CAPTURE_GETS | set(dashboard.APPLE_TOUCH_PATHS)}
    out |= {("POST", p) for p in dashboard.CAPTURE_POSTS | {dashboard.ARTIFACT_CHECK_PATH}}
    out |= {("POST", "/api/files/" + op) for op in ("mkdir", "move", "delete")}     # _files_post
    for f in handler.body:
        if isinstance(f, ast.FunctionDef) and f.name in ANSWERS:
            out |= {(ANSWERS[f.name], n.value) for n in ast.walk(f)
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)
                    and n.value.startswith("/") and not any(c.isspace() for c in n.value)}
    return out - NOT_KINDS


class RequestKindsTests(unittest.TestCase):
    def test_every_address_of_the_handler_is_listed(self):
        listed = {(m, p) for m, p, _, _ in request_kinds.KINDS}
        missing = sorted((m, p) for m, p in written() if (m, p) not in listed and not (
            p.endswith("/") and any(n == m and q.startswith(p) for n, q in listed)))
        self.assertEqual(missing, [], "add these to request_kinds.py, then print docs/requests.md again")

    def test_every_listed_address_is_the_handlers(self):
        there = written()
        gone = sorted((m, p) for m, p, _, _ in request_kinds.KINDS if (m, p.rstrip("*")) not in there)
        self.assertEqual(gone, [])

    def test_no_address_is_listed_twice(self):
        listed = [(m, p) for m, p, _, _ in request_kinds.KINDS]
        self.assertEqual(len(listed), len(set(listed)))

    def test_the_document_is_this_list(self):
        self.assertEqual((ROOT / "docs" / "requests.md").read_text(encoding="utf-8"), request_kinds.document(),
                         "python3 request_kinds.py > docs/requests.md")

    def test_the_kind_of_a_request(self):
        read, write, stream = request_kinds.READ, request_kinds.WRITE, request_kinds.STREAM
        for method, path, want in (
                ("GET", "/api/room", read), ("HEAD", "/api/room", read), ("GET", "/static/x/y.js", read),
                ("GET", "/api/session/abc", read), ("POST", "/api/links/check", read), ("GET", "/mcp", read),
                ("DELETE", "/api/session/abc", write), ("POST", "/api/room/say", write),
                ("PUT", "/api/settings", write), ("PUT", "/api/room/say", None), ("POST", "/api/restart/drain", write),
                ("POST", "/api/restart", write), ("POST", "/api/pty/input", write),
                ("GET", "/api/pty/stream", stream), ("GET", "/api/events", stream), ("GET", "/api/nothing", None),
                ("GET", "/api/rooms/x", None), ("OPTIONS", "/api/room", None), ("GET", "", None)):
            self.assertEqual(request_kinds.find(method, path), want, (method, path))

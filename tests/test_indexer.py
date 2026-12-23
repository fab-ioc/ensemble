"""#493 (P547 step 8): the indexer helper (indexer.py) and the hub's side of it
(index_reader.py).

What the hub answers with the index is what it answers without it: for a
transcript in every state (grown, its last line unfinished, replaced, cut,
changed in place) and for the rooms' search. Then the process itself: one per
state folder, started again when it dies, ended with its hub, its file removed
when switched off. All of it in a temporary folder.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import hashlib
import inspect
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chatroom  # noqa: E402
import dashboard  # noqa: E402
import experimental  # noqa: E402
import filefacts  # noqa: E402
import global_search  # noqa: E402
import index_reader  # noqa: E402
import indexer  # noqa: E402
import transcript_facts  # noqa: E402
from agents import codex  # noqa: E402

BASE, PREFIXES = "https://x.example/browse", frozenset({"AB"})


def user(text, **kw):
    return {"type": "user", "timestamp": "2026-12-01T10:00:00Z", "cwd": "/work/one",
            "message": {"role": "user", "content": text}, **kw}


def said(text, rid, n=10, model="claude-sonnet-5-1"):
    return {"type": "assistant", "timestamp": "2026-12-01T10:01:00Z", "requestId": rid,
            "message": {"role": "assistant", "model": model, "content": [{"type": "text", "text": text}],
                        "usage": {"input_tokens": n, "output_tokens": 2 * n, "cache_read_input_tokens": 5}}}


CREATE = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "createJiraIssue"}]}}
CREATED = {"type": "user", "message": {"content": [
    {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": '{"key": "AB-77"}'}]}]}}


def rollout(text):
    return {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                 "content": [{"type": "input_text", "text": text}]}}


def lines(*ds) -> bytes:
    return b"".join(json.dumps(d).encode("utf-8") + b"\n" for d in ds)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = self.dir / "state"
        self.rooms = self.state / "rooms"
        self.proj = self.dir / "projects"
        self.cx = self.dir / "sessions"
        for d in (self.rooms, self.proj / "p", self.cx / "2026" / "12" / "01"):
            d.mkdir(parents=True)
        self.a = self.proj / "p" / "a.jsonl"
        self.r = self.cx / "2026" / "12" / "01" / "rollout-2026-12-01T10-00-00-11111111-2222-3333-4444-555555555555.jsonl"
        self.cfg = {"state": str(self.state), "claude": str(self.proj), "codex": str(self.cx),
                    "jiraBase": BASE, "jiraPrefixes": sorted(PREFIXES)}
        for on, name, value in ((dashboard, "JIRA_BASE", BASE), (dashboard, "JIRA_PREFIXES", PREFIXES),
                                (chatroom, "ROOMS_DIR", self.rooms),
                                (filefacts, "get", lambda *a, **k: None), (filefacts, "put", lambda *a, **k: None),
                                (index_reader, "_HELPER", None)):
            p = mock.patch.object(on, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.clock = 1_790_000_000
        self.addCleanup(index_reader._META.clear)
        self.addCleanup(global_search._ROOM_CACHE.clear)

    def write(self, path: Path, data: bytes, mode="wb") -> None:
        with open(path, mode) as f:
            f.write(data)
        self.clock += 1
        os.utime(path, (self.clock, self.clock))

    def index(self) -> indexer.Indexer:
        """The helper's own work, in this process."""
        ix = indexer.Indexer(self.cfg)
        self.addCleanup(ix.db.close)
        for t in (ix.claude, ix.codex):         # a look at once sees every change
            t.files = lambda fresh_s=0, table=t, files=t.files: files()
        return ix

    def serve(self) -> index_reader._Helper:
        h = index_reader._Helper(self.cfg)
        h.serving, h.left = True, 0
        index_reader._HELPER = h
        self.addCleanup(h.down)
        return h


def forget() -> None:
    for c in (dashboard._CWD_CACHE, dashboard._COST_CACHE, dashboard._SAID_AT, dashboard._FLU_CACHE,
              dashboard._JIRA_USER_CACHE, dashboard._JIRA_CREATED_CACHE, codex._ROLLOUT_CACHE):
        c.clear()


def facts(p: Path):
    forget()
    if p.name.startswith("rollout-"):
        s = codex._parse_rollout(p)
        return s.__dict__ if s else None
    return {"cwd": dashboard.cwd_of(p), "words": dashboard.first_last_user(p),
            "cost": dashboard.compute_session_cost(p), "said": dashboard._SAID_AT.get(p),
            "urls": dashboard.scan_jira_urls_in_user_turns(p),
            "created": dashboard.scan_jira_created_in_transcript(p)}


class Transcripts(Base):
    def same(self, p: Path, indexed: bool | None = None):
        """The hub's facts with the index are those without it. ``indexed``:
        whether the index had a part in them."""
        h, index_reader._HELPER = index_reader._HELPER, None
        plain = facts(p)
        index_reader._HELPER = h
        if indexed is not None:
            self.assertEqual(index_reader.look(p, os.stat(p)) is not None, indexed)
        self.assertEqual(facts(p), plain)
        return plain

    def test_a_transcript_in_every_state(self):
        self.write(self.a, lines({"type": "summary"}, user("first words " + BASE + "/AB-12"), said("ok", "r1"),
                                 said("still r1", "r1"), CREATE))
        ix = self.index()
        ix.round()
        self.serve()
        got = self.same(self.a, True)
        self.assertEqual((got["cwd"], got["urls"], got["words"][2]), ("/work/one", ["AB-12"], 1))
        self.assertEqual(got["cost"]["tokens"]["input"], 10)

        # grown, not looked at yet: a response counted before is not counted
        # again, and a ticket's answer finds the call the helper read
        self.write(self.a, lines(said("again r1", "r1"), said("new", "r2"), CREATED, user("second è")), "ab")
        got = self.same(self.a, True)
        self.assertEqual((got["cost"]["tokens"]["input"], got["created"]), (20, ["AB-77"]))
        ix.round()
        self.same(self.a, True)

        # the last line unfinished: cut, then whole without its newline, then ended
        last = lines(user("third " + BASE + "/AB-13"))
        self.write(self.a, last[:30], "ab")
        ix.round()
        self.assertEqual(self.same(self.a, True)["words"][2], 2)
        self.write(self.a, last[30:-1], "ab")
        self.assertEqual(self.same(self.a, True)["urls"], ["AB-12", "AB-13"])
        ix.round()
        self.same(self.a, True)
        self.write(self.a, b"\n" + b"{broken\n[1]\n\xff\xfe\n", "ab")
        ix.round()
        self.assertEqual(self.same(self.a, True)["words"][2], 3)

    def test_a_file_that_is_another_one_is_read_from_its_start(self):
        self.write(self.a, lines(user("alpha " * 30), said("x", "r1")))
        ix = self.index()
        ix.round()
        self.serve()
        size = self.a.stat().st_size
        for name, data in (("shorter", lines(user("cut"))),
                           ("in place", lines(user("gamma " * 200), said("y", "r9")))):
            with self.subTest(name):
                self.write(self.a, data)                # the same inode
                self.same(self.a, False)
                ix.round()
                self.same(self.a, True)
        new = self.a.with_suffix(".new")
        self.write(new, lines(user("alpha " * 30), said("x", "r1"), user("more")))
        self.assertGreater(new.stat().st_size, size)
        os.replace(new, self.a)
        self.same(self.a, False)
        ix.round()
        self.same(self.a, True)
        self.assertEqual(ix.db.execute("SELECT count(*) FROM files").fetchone()[0], 1)

    def test_changed_at_the_same_size(self):
        """Only the time says so: changed in place far from its end, then
        another file in its place."""
        self.write(self.a, lines(user("alpha one"), user("the end " * 20)))
        ix = self.index()
        ix.round()
        self.serve()
        size = self.a.stat().st_size
        self.assertEqual((self.deep("alpha", self.a), self.deep("gamma", self.a)), ([str(self.a)], []))
        self.write(self.a, lines(user("gamma one"), user("the end " * 20)), "r+b")
        self.assertEqual(self.deep("gamma", self.a), [str(self.a)])
        self.assertEqual(self.same(self.a, False)["words"][0], "gamma one")
        ix.round()
        self.assertEqual(self.same(self.a, True)["words"][0], "gamma one")
        self.assertEqual((self.deep("alpha", self.a), self.deep("gamma", self.a)), ([], [str(self.a)]))

        new = self.a.with_suffix(".new")
        self.write(new, lines(user("delta one"), user("the end " * 20)))
        os.replace(new, self.a)
        self.assertEqual(self.a.stat().st_size, size)
        self.assertEqual(self.deep("delta", self.a), [str(self.a)])
        self.same(self.a, False)
        ix.round()
        self.assertEqual(self.same(self.a, True)["words"][0], "delta one")
        self.assertEqual(self.deep("delta", self.a), [str(self.a)])

    def test_a_rollout(self):
        self.write(self.r, lines({"type": "session_meta", "payload": {
            "id": "s-1", "cwd": "/work/two", "timestamp": "2026-12-01T10:00:00Z"}}, rollout("one")))
        ix = self.index()
        ix.round()
        self.serve()
        self.assertEqual(self.same(self.r, True)["turns"], 1)
        self.write(self.r, lines(rollout("two")), "ab")
        got = self.same(self.r, True)
        self.assertEqual((got["session_id"], got["first"], got["last"], got["turns"]), ("s-1", "one", "two", 2))

    def test_read_on_block_by_block(self):
        self.write(self.a, lines(user("start"), *[said(f"word{i} " * 50, f"r{i}") for i in range(200)],
                                 user("z" * 9000 + " end")))
        with mock.patch.object(indexer, "BLOCK", 4096), mock.patch.object(indexer, "CHUNK", 2000):
            ix = self.index()
            ix.round()
        self.serve()
        self.assertEqual(self.same(self.a, True)["cost"]["tokens"]["input"], 2000)
        self.assertGreater(ix.db.execute("SELECT count(*) FROM chunks").fetchone()[0], 10)
        self.assertEqual(self.deep("word199", self.a), [str(self.a)])

    def test_a_line_the_readers_choke_on_is_left_to_the_hub(self):
        self.write(self.r, lines(["a list"], rollout("one")))
        ix = self.index()
        with redirect_stderr(io.StringIO()):
            ix.round()
        self.serve()
        self.assertIsNone(index_reader.look(self.r, os.stat(self.r)))

    def test_other_jira_settings_are_read_again(self):
        self.write(self.a, lines(user("see https://y.example/browse/CD-5")))
        self.index().round()
        self.serve()
        self.assertEqual(self.same(self.a, True)["urls"], [])
        self.cfg.update(jiraBase="https://y.example/browse", jiraPrefixes=["CD"])
        with mock.patch.object(dashboard, "JIRA_BASE", "https://y.example/browse"), \
                mock.patch.object(dashboard, "JIRA_PREFIXES", frozenset({"CD"})):
            self.assertEqual(self.same(self.a)["urls"], ["CD-5"])       # the old index's are not used
            ix = self.index()
            ix.round()
            self.assertEqual(self.same(self.a, True)["urls"], ["CD-5"])
            facts, = ix.db.execute("SELECT facts FROM files").fetchone()
            self.assertEqual(json.loads(facts)["jk"], indexer.jira_key(*ix.jira))

    def test_a_file_that_is_gone(self):
        self.write(self.a, lines(user("alpha")))
        ix = self.index()
        ix.round()
        os.unlink(self.a)
        ix.claude = indexer.filetable.FileTable(lambda: self.cfg["claude"], 1, lambda n: n.endswith(".jsonl"))
        ix.forget()
        self.assertEqual([ix.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("files", "chunks")],
                         [0, 0])

    def test_one_gone_while_the_helper_was_off(self):
        """Not in ``seen`` at the start: read in part, or with other Jira settings."""
        half = json.dumps(user("beta")).encode()
        for why, text, jira in (("half read", lines(user("alpha")) + half, {}),
                                ("other Jira settings", lines(user("alpha")), {"jiraPrefixes": ["CD"]})):
            with self.subTest(why):
                self.write(self.a, text)
                ix = self.index()
                ix.round()
                self.assertEqual(ix.db.execute("SELECT count(*) FROM files").fetchone()[0], 1)
                os.unlink(self.a)
                self.cfg.update(jira)
                ix = self.index()
                self.assertEqual(ix.seen, {})
                ix.round()
                self.assertEqual([ix.db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                                  for t in ("files", "chunks")], [0, 0])

    # -- the deep search's choice of files

    def deep(self, q, *files) -> list[str]:
        files = files or (self.a, self.r)
        got = index_reader.transcripts([[str(p), "codex" if p == self.r else "claude"] for p in files],
                                       global_search.parse_query(q))
        return [p for p, _ in got]

    def test_the_deep_search_drops_only_what_cannot_match(self):
        self.write(self.a, lines(user("Perché la città? 100% \"quoted\" AND"), said("half \ud83d pair", "r1")))
        self.write(self.r, lines(rollout("nothing here, X" + "Q" * 30_000)))
        ix = self.index()
        ix.round()
        self.serve()
        a, r = str(self.a), str(self.r)
        for q, want in (("PERCHÉ", [a]), ("città zzz", []), ("zzz OR città", [a]), ("ab", [a, r]),
                        ('"la città"', [a]), ('100% "', [a]), ("here", [r]), ("nothing perché", []),
                        ("qqqq", [r]), ("and", [a])):
            with self.subTest(q):
                got = self.deep(q)
                self.assertEqual([p for p in got if p in want], want)       # never one too few
                self.assertLessEqual(set(got), set(want) | {r})     # its long word keeps the rollout in
                groups = global_search.parse_query(q)
                for p, agent in ((a, "claude"), (r, "codex")):
                    if global_search.scan_file(p, agent, groups):
                        self.assertIn(p, got)
        # a phrase that runs into the long word, which is not indexed
        self.assertTrue(global_search.scan_file(r, "codex", global_search.parse_query('"here, xqq"')))
        self.assertEqual(self.deep('"here, xqq"'), [r])
        # one the helper has not read to its end stays, whatever it holds
        self.write(self.a, lines(user("zebra")), "ab")
        self.assertEqual(self.deep('"no such words"', self.a), [a])
        new = self.proj / "p" / "b.jsonl"
        self.write(new, lines(user("x")))
        self.assertEqual(self.deep('"no such words"', new), [str(new)])


class Rooms(Base):
    def room(self, rid, msgs, **kw):
        d = {"id": rid, "no": int(rid[-1], 36), "projectId": "p1", "title": "Title " + rid, "spec": "",
             "updatedAt": 5, "messages": [{"id": f"m{i}", "ts": 100 + i, "from": "user", "to": "claude", "text": t,
                                           **({"kind": "report"} if i % 2 else {})} for i, t in enumerate(msgs)], **kw}
        self.write(self.rooms / f"{rid}.json", json.dumps(d).encode())

    @staticmethod
    def refs(entries):
        return {e["id"]: [f"#{e['no']}", f"ED-{e['no']}"] for e in entries}

    QUERIES = ("brakes", "br", "é", "perché", "the brakes", '"the brakes"', "brakes zebra", "zebra OR squeal",
               "ED-1", "#2 brakes", "nothing", "title", "spec words", 'say "', "İstanbul", "100%", "_")

    def same(self):
        for q in self.QUERIES:
            with self.subTest(q):
                groups = global_search.parse_query(q)
                global_search._ROOM_CACHE.clear()
                plain = global_search.room_entries(self.rooms, lambda d: {"n": d["no"]}, chatroom._read)
                tasks, msgs = global_search.search_rooms(plain, groups, self.refs(plain))
                got = index_reader.search_rooms(self.rooms, groups, lambda d: {"n": d["no"]}, chatroom._read, self.refs)
                self.assertIsNotNone(got)
                self.assertEqual([{k: v for k, v in e.items() if k not in ("msgs", "spec", "specLow")} for e in got[0]],
                                 [{k: v for k, v in e.items() if k not in ("msgs", "spec", "specLow")} for e in plain])
                self.assertEqual(got[1], tasks)
                self.assertEqual(list(got[1]), list(tasks))
                self.assertEqual(len(got[2]), len(msgs))
                top = global_search.ITEMS_MAX
                self.assertEqual(got[2][:top], msgs[:top])

    def test_the_search_is_the_same(self):
        self.room("room-1", ["The brakes squeal", "perché no? é", "100% _ say \"it\"", "İstanbul", "a\0b half \ud83d"])
        self.room("room-2", ["paint"] * 3 + ["the Brakes, a zebra"], spec="Spec words: check the brakes")
        self.room("room-3", [f"brakes {i}" for i in range(80)])
        ix = self.index()
        self.assertEqual(ix.rooms(), 3)
        self.serve()
        self.same()
        # changed since: read by the hub itself
        self.room("room-2", ["paint", "a new zebra with brakes"])
        self.room("room-4", ["the brakes of a new room"])
        os.unlink(self.rooms / "room-1.json")
        self.same()
        # and when the helper has read them, only what is new was written
        self.assertEqual(ix.rooms(), 2)
        self.same()
        self.assertEqual(ix.db.execute("SELECT count(*) FROM msgs WHERE room='room-1'").fetchone()[0], 0)
        top = ix.db.execute("SELECT max(id) FROM msgs").fetchone()[0]
        self.room("room-3", [f"brakes {i}" for i in range(81)])
        ix.rooms()
        self.assertEqual(ix.db.execute("SELECT max(id) FROM msgs").fetchone()[0], top + 1)
        self.same()

    def test_messages_of_one_time(self):
        def room(n, last="brakes"):
            self.room(f"room-{n}", [f"brakes {i}" for i in range(19)] + [last])
            p = self.rooms / f"room-{n}.json"
            d = json.loads(p.read_text())
            for m in d["messages"]:
                m["ts"] = 100
            self.write(p, json.dumps(d).encode())
        for n in (3, 1, 6, 2, 5, 4):
            room(n)
        ix = self.index()
        ix.rooms()
        self.serve()
        self.assertGreater(6 * 20, global_search.ITEMS_MAX)     # the limit cuts through them
        self.same()
        room(2, "brakes changed")
        self.same()
        ix.rooms()
        self.same()

    def test_many_changed_rooms_and_a_broken_one(self):
        self.room("room-1", ["brakes"])
        self.write(self.rooms / "room-9.json", b"{not json")
        ix = self.index()
        ix.rooms()
        self.serve()
        self.same()
        with mock.patch.object(index_reader, "STALE_ROOMS", 0):
            self.room("room-1", ["brakes", "more"])
            self.assertIsNone(index_reader.search_rooms(self.rooms, [["brakes"]], None, chatroom._read, self.refs))


class TheFile(Base):
    def test_another_version_or_a_damaged_file_is_made_again(self):
        self.write(self.a, lines(user("alpha")))
        ix = self.index()
        ix.round()
        ix.db.execute(f"PRAGMA user_version={indexer.VERSION + 1}")
        ix.db.close()
        h = self.serve()
        self.assertRaises(sqlite3.Error, h.connect)
        self.assertIsNone(index_reader.look(self.a, os.stat(self.a)))
        ix = self.index()
        self.assertEqual(ix.seen, {})
        ix.round()
        ix.db.close()
        for p in self.state.glob("cache/index.sqlite3*"):
            p.write_bytes(b"not a database, and longer than a header of one hundred bytes" * 40)
        with redirect_stderr(io.StringIO()):
            ix = self.index()
        ix.round()
        self.assertEqual(len(ix.seen), 1)

    def test_tidy_starts_again_when_most_rows_are_left_over(self):
        ix = self.index()
        with mock.patch.object(indexer, "ORPHANS", 3):
            for i in range(6):
                self.write(self.a, lines(user(f"take {i} " * (9 - i))))
                ix.round()
            ix.tidy()
            self.assertEqual((ix.seen, ix.db.execute("SELECT count(*) FROM files").fetchone()[0]), ({}, 0))
            ix.round()
            ix.tidy()
        self.assertEqual(len(ix.seen), 1)
        self.serve()
        found = index_reader.transcripts([[str(self.a), "claude"]], [["take 5"]])
        self.assertEqual(len(found), 1)
        self.assertEqual(index_reader.transcripts([[str(self.a), "claude"]], [["take 2"]]), [])

    # The words and facts kept were read by this code. When this fails: if what
    # is kept changed, raise indexer.VERSION (every hub reads again, once);
    # then put the new number and digest here.
    KEPT = (2, "8b957fd52ddb9be6")

    def test_a_change_to_what_is_kept_raises_the_version(self):
        src = "".join(inspect.getsource(x) for x in (
            transcript_facts, codex.Rollout, codex._text_of, codex._is_synthetic, global_search._walk,
            global_search._texts_of_line, global_search._room_entry, indexer.ClaudeFacts, indexer.CodexFacts,
            indexer.clean)) + indexer.SCHEMA + repr(sorted(global_search.SKIP_FIELDS))
        got = hashlib.sha256(src.replace("\r\n", "\n").encode()).hexdigest()[:16]
        self.assertEqual((indexer.VERSION, got), self.KEPT)


class TheDeepSearchBefore(Base):
    """A deep search with no file to read still takes the place of the box's
    one before it, and gives way to a newer one."""

    def test_it_ends_and_a_newer_one_stays(self):
        def running(seq):
            p = dashboard._ws_search_start("find:box", seq, [sys.executable, "-c", "import time; time.sleep(60)"])
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            return p
        self.addCleanup(dashboard._WS_SEARCHES.pop, "find:box", None)
        with mock.patch.object(index_reader, "transcripts", lambda files, groups: []), \
                mock.patch.object(dashboard, "_find_files", lambda: []), \
                mock.patch.object(dashboard, "_FIND_DEEP_CACHE", {}):
            old = running(1)
            code, got = dashboard._find_deep("no such words", "box", 2)
            self.assertEqual((code, got["found"]), (200, []))
            self.assertIsNotNone(old.wait(10))
            newer = running(4)
            self.assertEqual(dashboard._find_deep("no such words", "box", 3)[0], 409)
            self.assertIsNone(newer.poll())


class TheProcess(Base):
    def setUp(self):
        super().setUp()
        self.write(self.a, lines(user("alpha words")))
        env = mock.patch.dict(os.environ, {"HOME": str(self.dir), "USERPROFILE": str(self.dir)})
        env.start()
        self.addCleanup(env.stop)
        out = redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        self.addCleanup(index_reader.switch, False, self.cfg)

    def until(self, what, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            got = what()
            if got:
                return got
            time.sleep(0.05)
        self.fail(f"not in {timeout} s: {index_reader.health()}")

    def on(self) -> dict:
        return self.until(lambda: index_reader.health()["state"] == "on" and index_reader.health())

    def test_it_reads_dies_and_is_started_again(self):
        self.assertEqual(index_reader.health(), {"state": "off"})
        self.assertIsNone(index_reader.look(self.a, os.stat(self.a)))
        with mock.patch.object(index_reader, "RETRY_S", (0.1,)):
            index_reader.switch(True, self.cfg)
            pid = self.on()["pid"]
            self.until(lambda: index_reader.look(self.a, os.stat(self.a)))
            self.write(self.a, lines(user("more")), "ab")
            size = self.a.stat().st_size
            self.until(lambda: (index_reader.look(self.a, os.stat(self.a)) or mock.Mock(off=0)).off == size)
            index_reader._HELPER.proc.kill()
            now = self.until(lambda: index_reader.health().get("pid") not in (None, pid) and self.on())
            self.assertEqual(now["starts"], 2)
        db = self.state / "cache" / indexer.DB_NAME
        proc = index_reader._HELPER.proc
        index_reader.end()                      # the hub ends: the helper too, its file kept
        self.assertIsNotNone(proc.poll())
        self.assertTrue(db.exists())
        index_reader.switch(False, self.cfg)    # off: no file, also one an earlier hub left
        self.assertFalse(db.exists())
        self.assertEqual(index_reader.health(), {"state": "off"})

    def test_off_removes_its_file(self):
        index_reader.switch(True, self.cfg)
        self.on()
        index_reader.switch(False, self.cfg)
        self.assertEqual(list(self.state.glob("cache/index.sqlite3*")), [])

    def test_one_per_state_folder(self):
        lock = indexer.take_lock(self.state)
        self.assertIsNone(indexer.take_lock(self.state))
        r = subprocess.run([sys.executable, str(ROOT / "indexer.py")], input=json.dumps(self.cfg).encode() + b"\n",
                           capture_output=True, timeout=60)
        # its input ended too: whichever it saw first, it wrote nothing
        self.assertIn(r.returncode, (0, indexer.LOCKED), r.stderr)
        self.assertFalse((self.state / "cache" / indexer.DB_NAME).exists())
        with mock.patch.object(index_reader, "RETRY_S", (0.1,)):
            index_reader.switch(True, self.cfg)
            self.until(lambda: "another hub's" in index_reader.health().get("lastError", ""))
            self.assertIsNone(index_reader.serving())
            lock.close()
            self.on()

    def test_one_that_says_nothing_is_ended(self):
        with mock.patch.object(index_reader, "SILENT_S", -1), mock.patch.object(index_reader, "RETRY_S", (0.1,)):
            index_reader.switch(True, self.cfg)
            self.until(lambda: index_reader.health()["starts"] >= 2)

    @unittest.skipUnless(hasattr(signal, "SIGSTOP"), "POSIX")
    def test_one_that_hangs_is_killed(self):
        index_reader.switch(True, self.cfg)
        self.on()
        proc = index_reader._HELPER.proc
        self.addCleanup(proc.kill)
        os.kill(proc.pid, signal.SIGSTOP)       # does not even hear that it is to end
        with mock.patch.object(index_reader, "SILENT_S", 0.5), mock.patch.object(index_reader, "END_S", 0.2), \
                mock.patch.object(index_reader, "RETRY_S", (0.1,)):
            self.until(lambda: index_reader.health()["starts"] >= 2)
        self.assertEqual(proc.wait(1), -signal.SIGKILL)

    def test_the_hub_s_setting(self):
        calls = []
        with mock.patch.object(index_reader, "switch", lambda on, cfg: calls.append((on, cfg))), \
                mock.patch.object(experimental, "enabled", lambda: True):
            for st, hub, want in (({"database": True}, False, None), ({"database": True}, True, True),
                                  ({"database": True, "indexer": False}, True, False),
                                  ({"database": False, "indexer": True}, True, False)):
                calls.clear()
                with mock.patch.object(dashboard, "load_settings", lambda st=st: {"indexer": True, **st}), \
                        mock.patch.object(index_reader, "HUB", hub):
                    dashboard.switch_indexer()
                self.assertEqual([c[0] for c in calls], [] if want is None else [want])
        self.assertEqual(set(calls[0][1]), set(self.cfg))


if __name__ == "__main__":
    unittest.main()

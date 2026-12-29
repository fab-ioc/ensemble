"""#487 (P547 step 2): every save of the hub moves one counter, by kind and id;
"since N" lists what changed or says to fetch everything; the waiting form
answers as soon as something does, without a thread per waiter."""
import own_home  # noqa: F401  (first: this run gets its own home)
import ast
import contextlib
import http.client
import io
import json
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import changes
import dashboard as d

ROOT = Path(__file__).resolve().parent.parent
chatroom = d.chatroom


def until(what, secs=5.0):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.01)
    return bool(what())


class Counted(unittest.TestCase):
    def changed(self, act) -> set:
        """The (kind, id) pairs counted while ``act`` ran."""
        n = changes.revision()
        act()
        got = changes.since(n)
        self.assertFalse(got["reset"])
        return {(c["kind"], c["id"]) for c in got["changes"]}


class Ring(Counted):
    def test_since_lists_each_thing_once_oldest_first(self):
        n = changes.revision()
        changes.note("chat", "a")
        changes.note("tasks")
        changes.note("chat", "a")
        got = changes.since(n)
        self.assertEqual(got, {"rev": n + 3, "reset": False,
                               "changes": [{"kind": "tasks", "id": ""}, {"kind": "chat", "id": "a"}]})
        self.assertEqual(changes.since(n + 3)["changes"], [])
        self.assertEqual(changes.since(None), {"rev": n + 3, "reset": False, "changes": []})

    def test_too_old_ahead_or_damaged_says_fetch_everything(self):
        n = changes.revision()
        with mock.patch.object(changes, "RING_MAX", 3):
            for _ in range(4):
                changes.note("tasks")
            self.assertTrue(changes.since(n)["reset"])
            self.assertFalse(changes.since(n + 1)["reset"])
        self.assertTrue(changes.since(changes.revision() + 1)["reset"])
        for raw in ("0", "-4", "x", "9" * 40, "²"):
            self.assertTrue(changes.since(changes.parse_rev(raw))["reset"], raw)
        self.assertIsNone(changes.parse_rev(""))

    def test_every_kind_named_in_the_code_is_one(self):
        # note() only logs an unknown one: the save it follows must not fail.
        for f in ROOT.glob("*.py"):
            for c in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(c, ast.Call) and _notes(c) and isinstance(c.args[0], ast.Constant):
                    self.assertIn(c.args[0].value, changes.KINDS, f"{f.name}:{c.lineno}")

    def test_note_new_counts_only_another_value(self):
        key = object()
        self.assertEqual(self.changed(lambda: changes.note_new("tasks", key, {"a": 1})), {("tasks", "")})
        self.assertEqual(self.changed(lambda: changes.note_new("tasks", key, {"a": 1})), set())
        self.assertEqual(self.changed(lambda: changes.note_new("tasks", key, {"a": 2})), {("tasks", "")})

    def test_an_error_in_the_counting_is_logged_once_and_never_raised(self):
        class NoWords:
            def __str__(self):
                raise RuntimeError("no words")
        bad = (lambda: changes.note("chats"),
               lambda: changes.note("chat", NoWords()),
               lambda: changes.note_new("tasks", object(), {1: "a", "b": 2}),     # keys that do not sort
               lambda: changes.note_new("tasks", NoWords(), 1),
               lambda: changes.note_new("tasks", object(), lambda: {}["gone"]))
        for act in bad:
            out = io.StringIO()
            with mock.patch.object(changes, "_SAID", set()), contextlib.redirect_stdout(out):
                self.assertEqual(self.changed(lambda: [act() for _ in range(3)]), set())
            self.assertEqual(out.getvalue().count("a change was not counted"), 1, out.getvalue())
        self.assertEqual(self.changed(lambda: changes.note("chat", "on")), {("chat", "on")})

    def test_a_save_or_a_poll_outlives_an_error_in_its_count(self):
        def broken(*_a, **_k):
            raise RuntimeError("counting is broken")
        room = chatroom.create_room("Guarded", [{"identity": "claude", "agent": "claude"}])
        self.addCleanup(chatroom.delete_room, room["id"])
        host = d.OneProxyPerPty(mock.Mock(list_sessions=lambda: [{"alive": True}]))    # no id
        self.addCleanup((Path(d.DASHBOARD_DIR) / "boards.json").unlink, missing_ok=True)
        with mock.patch.object(changes, "_SAID", set()), contextlib.redirect_stdout(io.StringIO()) as out:
            d.board._save({"p1": "damaged", "p2": {"lastCheck": 1}})
            self.assertEqual(d.board._load()["p1"], "damaged")
            self.assertEqual(host.list_sessions(), [{"alive": True}])
            self.assertIn("a change was not counted", out.getvalue())
            with mock.patch.object(changes, "KINDS", mock.MagicMock(__contains__=broken)):
                chatroom.post_message(room["id"], "user", "kept all the same")
                d.save_projects(d.load_projects())
        self.assertEqual(chatroom.get_room(room["id"])["messages"][-1]["text"], "kept all the same")

    def test_a_message_outlives_an_error_in_the_comparison(self):
        """What a write changed is worked out after the file is in place: an
        error there is a change of anything, never a failed save."""
        room = chatroom.create_room("Compared", [{"identity": "claude", "agent": "claude"}])
        rid = room["id"]
        self.addCleanup(chatroom.delete_room, rid)
        chatroom.post_message(rid, "user", "first")
        zips = []

        def broken(*a):
            zips.append(a)
            if len(zips) > 1:       # the first is the message log's own, before the save
                raise RuntimeError("cannot compare")
            return zip(*a)
        with mock.patch.object(changes, "_SAID", set()), contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(chatroom, "zip", broken, create=True):
            self.assertEqual(self.changed(lambda: chatroom.post_message(rid, "user", "second")),
                             {("chat", rid), ("inbox", rid)})
        self.assertIn("a change was not counted", out.getvalue())
        self.assertNotIn(rid, chatroom._CHANGES)        # its readers reload the chat whole
        self.assertEqual([m["text"] for m in chatroom.get_room(rid)["messages"]][-2:], ["first", "second"])

    def test_many_writers_lose_nothing(self):
        n = changes.revision()
        ts = [threading.Thread(target=lambda: [changes.note("chat", "r") for _ in range(200)])
              for _ in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(changes.revision(), n + 1600)


class EachKind(Counted):
    """One change of each kind through the hub's own code."""

    def setUp(self):
        self.room = chatroom.create_room("Counted", [{"identity": "claude", "agent": "claude"}])
        self.rid = self.room["id"]
        self.addCleanup(chatroom.delete_room, self.rid)

    def test_a_message_is_the_chat_and_the_inbox_and_not_the_task(self):
        # An agent's first to the user makes the task wait for them: a field of it.
        for who, to, task in (("user", "all", False), ("claude", "user", True), ("claude", "user", False)):
            got = self.changed(lambda: chatroom.post_message(self.rid, who, "hello", to=to))
            self.assertLessEqual({("chat", self.rid), ("inbox", self.rid)}, got)
            self.assertEqual(("tasks", self.rid) in got, task)

    def test_a_read_mark_is_the_chat_alone(self):
        chatroom.post_message(self.rid, "user", "hello")
        got = self.changed(lambda: chatroom.read_new_for(self.rid, "claude"))
        self.assertEqual(got, {("chat", self.rid)})

    def test_a_task_field_is_the_task_and_the_inbox(self):
        for field in ({"title": "Another"}, {"folderMissing": {"path": "/x"}}, {"workflow": "inreview"}):
            got = self.changed(lambda: chatroom.patch_room(self.rid, **field))
            self.assertLessEqual({("tasks", self.rid), ("inbox", self.rid)}, got, field)

    def test_the_inbox_reads_no_field_it_is_not_counted_for(self):
        # updatedAt moves with every write; a message is looked at by itself.
        for f in ("attention.py", "inbox.py", "asks.py"):
            text = (ROOT / f).read_text(encoding="utf-8")
            for field in chatroom._NOT_INBOX_FIELDS - {"messages", "updatedAt"}:
                self.assertNotRegex(text, rf"""(get\(|\[)["']{field}["']""", f"{f} reads {field}")

    def test_a_report_or_a_look_is_the_inbox(self):
        self.assertIn(("inbox", self.rid),
                      self.changed(lambda: chatroom.patch_room(self.rid, lastReport={"kind": "blocked"})))
        got = self.changed(lambda: chatroom.patch_room(self.rid, seenAt=time.time()))
        self.assertIn(("inbox", self.rid), got)
        self.assertNotIn(("tasks", self.rid), got)

    def test_a_new_and_a_deleted_room(self):
        made = []
        got = self.changed(lambda: made.append(chatroom.create_room(
            "New", [{"identity": "claude", "agent": "claude"}])["id"]))
        self.assertLessEqual({("chat", made[0]), ("tasks", made[0]), ("inbox", made[0])}, got)
        got = self.changed(lambda: chatroom.delete_room(made[0]))
        self.assertLessEqual({("chat", made[0]), ("tasks", made[0]), ("inbox", made[0])}, got)

    def test_what_is_typed_and_sent(self):
        self.assertIn(("chat", self.rid), self.changed(
            lambda: d.input_provenance.record(self.rid, "claude", "hi", {"kind": "human"})))
        self.assertLessEqual({("chat", self.rid), ("inbox", self.rid)},
                             self.changed(lambda: d.sends._save(self.rid, [])))

    def test_points_and_threads(self):
        self.assertLessEqual({("points", self.rid), ("inbox", self.rid)},
                             self.changed(lambda: d.points._save(self.rid, {"points": []})))
        self.assertIn(("threads", self.rid),
                      self.changed(lambda: d.threads._save_side(self.rid, {})))

    def test_settings(self):
        self.assertIn(("settings", ""), self.changed(lambda: d.save_settings({"idleAlertMin": 30})))
        self.assertIn(("settings", ""), self.changed(lambda: d.save_favorite_themes(["x"])))
        self.assertIn(("settings", ""), self.changed(lambda: d.notify._save_devices([])))

    def test_projects_and_the_board(self):
        for act in (lambda: d.save_projects(d.load_projects()), lambda: d.save_labels(d.load_labels()),
                    lambda: d.save_archived(d.load_archived()), lambda: d.save_parents(d.load_parents())):
            self.assertIn(("tasks", ""), self.changed(act))

    def test_a_projects_own_record_and_roadmap_name_the_project(self):
        root = tempfile.mkdtemp(prefix="ed487-")
        self.addCleanup(shutil.rmtree, root, True)
        ok, proj, msg = d.register_project(root, "Counted project")
        self.assertTrue(ok, msg)
        self.addCleanup(d.unregister_project, proj["id"])
        self.assertIn(("tasks", proj["id"]),
                      self.changed(lambda: d._set_project_metas(proj["id"], {"kind": "code"})))
        self.assertIn(("tasks", proj["id"]), self.changed(lambda: d.write_roadmap(proj, "x", "")))

    def test_sessions_by_their_hooks_not_each_tool_call(self):
        owner = lambda pty: (self.rid, "claude")            # noqa: E731

        def say(name, **more):
            return self.changed(lambda: d.agent_hooks.record(
                {"room": self.rid, "identity": "claude", "ptyId": "pty-487",
                 "event": {"hook_event_name": name, **more}}, owner))
        self.addCleanup(d.agent_hooks.forget, "pty-487")
        self.assertEqual(say("UserPromptSubmit"), {("sessions", self.rid)})
        self.assertEqual(say("PreToolUse", tool_name="Bash"), set())
        # The first step of a kind is told, the ones after it within seconds not.
        self.assertEqual(say("PostToolUse", tool_name="Bash"), {("sessions", self.rid)})
        self.assertEqual(say("PostToolUse", tool_name="Bash"), set())
        self.assertEqual(say("PostToolUse", tool_name="Edit"), set())
        self.assertEqual(say("Stop"), {("sessions", self.rid)})

    def test_a_terminal_starts_stops_and_dies(self):
        class Host:
            alive = True

            def create(self, *a, **k):
                return mock.Mock(id="p1")

            def kill(self, _id):
                return True

            def list_sessions(self):
                return [{"id": "p1", "alive": self.alive}]
        host = Host()
        hub = d.OneProxyPerPty(host)
        hub.LIST_TTL_S = 0
        with mock.patch.object(d.agent_launch, "guard_spawn"):
            self.assertIn(("sessions", "r1"), self.changed(
                lambda: hub.create(["x"], meta={"room": "r1"})))
        hub.list_sessions()
        self.assertEqual(self.changed(hub.list_sessions), set())
        host.alive = False
        self.assertIn(("sessions", ""), self.changed(hub.list_sessions))
        self.assertIn(("sessions", ""), self.changed(lambda: hub.kill("p1")))
        self.assertIn(("sessions", "r2"), self.changed(
            lambda: d.attention.on_pty_death({"meta": {"room": "r2"}})))

    def test_in_process_terminals_count_too(self):
        with mock.patch.object(d.ptyrun, "create", lambda *a, **k: mock.Mock(meta={"room": "r3"})), \
                mock.patch.object(d.ptyrun, "kill", lambda _id: True):
            d._count_local_ptys()
            self.assertIn(("sessions", "r3"), self.changed(lambda: d.ptyrun.create(["x"])))
            self.assertIn(("sessions", ""), self.changed(lambda: d.ptyrun.kill("p")))

    def test_the_heartbeat_alone_is_no_change(self):
        rec = {"rooms": {"r": {"title": "t", "agents": [], "seen": 1}}}
        d.running_rooms._write(rec)
        rec["rooms"]["r"]["seen"] = 2
        self.assertEqual(self.changed(lambda: d.running_rooms._write(rec)), set())
        rec["rooms"]["r"]["agents"] = [{"identity": "claude", "state": "idle"}]
        self.assertEqual(self.changed(lambda: d.running_rooms._write(rec)), {("sessions", "")})

    def test_a_look_on_a_timer_is_no_change(self):
        for save, kind in ((lambda r: d.board._save({"p1": r}), ("tasks", "")),
                           (lambda r: d.digest._save_baseline("p1", r), ("tasks", "p1"))):
            save({"lastCheck": 1, "seen": "a"})
            self.assertEqual(self.changed(lambda: save({"lastCheck": 2, "seen": "a"})), set())
            self.assertEqual(self.changed(lambda: save({"lastCheck": 3, "seen": "b"})), {kind})

    def test_what_the_inbox_reads_behind_an_answer_counts_when_it_lands(self):
        said = ("inbox", self.rid)
        th = mock.Mock(build=mock.Mock(return_value={"sig": "a"}))
        with mock.patch.dict(d.inbox._COLD_THREADS, clear=True), \
                mock.patch.object(d.inbox, "_same_sig", return_value=False):
            self.assertIn(said, self.changed(lambda: d.inbox._read_threads(th, self.rid)))
            self.assertNotIn(said, self.changed(lambda: d.inbox._read_threads(th, self.rid)))

    def test_a_resume_and_what_it_holds(self):
        chat = {("chat", self.rid)}
        res = d._Resume(self.rid)
        self.assertEqual(self.changed(lambda: d._RESUMES.__setitem__(self.rid, res)), chat)
        self.assertLessEqual(chat, self.changed(lambda: res.fail("no")))
        res.queue[:] = [{"key": "k1"}, {"key": "k2"}]
        self.assertEqual(self.changed(lambda: d._drop_made_po_input(self.rid, "k1", False)), chat)
        self.assertEqual([it["key"] for it in res.queue], ["k2"])
        self.assertEqual(self.changed(lambda: d._RESUMES.pop(self.rid, None)), chat)
        self.assertEqual(self.changed(lambda: d._RESUMES.pop(self.rid, None)), set())
        self.assertIs(type(d._RESUMES), d._Resumes)     # nothing puts a plain dict back

    def test_a_po_switch(self):
        said = {("sessions", self.rid)}
        self.assertEqual(self.changed(lambda: d.rotation._reserve(self.rid, {})), said)
        self.assertEqual(self.changed(lambda: d.rotation._reserve(self.rid, {})), set())
        self.assertEqual(self.changed(lambda: d.rotation._unreserve(self.rid, None)), said)

    def test_when_a_timer_last_looked_is_no_news(self):
        st = {**d.issues._load(), "lastPoll": 1.0, "lastGood": 1.0}
        for f in (d.issues._state_file(), Path(d.DASHBOARD_DIR) / "boards.json"):
            self.addCleanup(f.unlink, missing_ok=True)
        d.issues._save(st)
        self.assertEqual(self.changed(lambda: d.issues._save({**st, "lastPoll": 9.0, "lastGood": 9.0})), set())
        self.assertEqual(self.changed(lambda: d.issues._save({**st, "comments": {"5": 9.0}})), {("inbox", "")})
        d.board._save({"p": {"lastCheck": 1, "a": 1}})
        self.assertEqual(self.changed(lambda: d.board._save({"p": {"lastCheck": 2, "a": 1}})), set())

    def test_a_failed_save_is_not_counted(self):
        with mock.patch.object(d.durable, "write_tmp", side_effect=OSError("full")):
            for act in (lambda: d.save_projects([]), lambda: chatroom.patch_room(self.rid, title="No"),
                        lambda: d.due._save({"x": time.time()})):
                n = changes.revision()
                try:
                    act()
                except OSError:
                    pass
                self.assertEqual(changes.revision(), n)


class KeptAnswers(unittest.TestCase):
    """&rev=N: an answer kept from before change N is worked out again; without
    it a kept answer does, as ever."""

    def setUp(self):
        self.room = chatroom.create_room("Before", [{"identity": "claude", "agent": "claude"}])
        self.rid = self.room["id"]
        self.addCleanup(chatroom.delete_room, self.rid)

    def kept(self, ask, build):
        """``ask()`` answers from ``build`` (a patcher that counts its calls)."""
        with build as built:
            ask()
            n = built.call_count
            ask()
            self.assertEqual(built.call_count, n, "kept")
            rev = changes.note("inbox", self.rid)
            ask()
            self.assertEqual(built.call_count, n, "kept without a revision")
            with changes.at_least(rev):
                ask()
                self.assertEqual(built.call_count, n + 1, "older than the change")
                ask()
                self.assertEqual(built.call_count, n + 1, "as new as the change")
            ask()
            self.assertEqual(built.call_count, n + 1, "kept for the others too")

    def test_the_attention_list(self):
        with mock.patch.object(d.attention, "_result", (0.0, {})), \
                mock.patch.object(d.attention, "_RESULT_TTL", 60):
            self.kept(lambda: d.attention.snapshot(60),
                      mock.patch.object(d.attention, "_items", wraps=d.attention._items))

    def test_the_inbox(self):
        d.inbox.forget()
        with mock.patch.object(d.inbox, "CACHE_S", 60):
            self.kept(d.inbox.snapshot, mock.patch.object(d.inbox, "_build_all", wraps=d.inbox._build_all))

    def test_the_task_list(self):
        with mock.patch.object(d, "_SESS_TTL", 60):
            self.kept(lambda: d.load_sessions(50), mock.patch.object(
                d, "_load_sessions_uncached", wraps=d._load_sessions_uncached))

    def test_the_open_asks(self):
        d.asks.forget()
        self.addCleanup(d.asks.forget)
        room = {"id": self.rid, "launched": True}
        self.kept(lambda: d.asks.open_by_room([room]), mock.patch.object(d.asks, "open_in", return_value=[]))

    def test_an_answer_made_for_no_revision_is_not_taken_for_a_new_one(self):
        # Its parts may have been kept ones: it says nothing about its age.
        with changes.building() as mark:
            self.assertEqual(mark, 0)
        with changes.at_least(1), changes.building() as mark:
            self.assertEqual(mark, changes.revision())
            self.assertEqual(changes.asked(), mark)     # and what it is made of must be as new
        self.assertEqual(changes.asked(), 0)

    def test_a_number_ahead_of_the_hub_asks_for_now(self):
        with changes.at_least(changes.revision() + 10**9):
            self.assertTrue(changes.fresh(changes.revision()))


# Functions that write a file and count nothing, each with the reason. A new
# writer calls changes.note after its write, or is added here.
NOT_COUNTED = {
    "helpers: whoever calls them counts": """
        durable.write_tmp durable.write_text chat_store.save chatroom._append_lines chatroom._keep_original
        chatroom._write_messages chatroom._write input_provenance._replace_records notify._write
        move_check._write_json""",
    "a copy of a room's record, or a place in its folder": """
        dashboard._write_task_json dashboard._export_task_chats dashboard._init_task_folder
        dashboard.append_review_log chatroom._note_gone_sessions""",
    "project files: the kinds are the hub's own state": """
        attachments._claim bringfiles.bring dashboard.files_upload_commit dashboard.files_move
        dashboard.create_cs_session dashboard.Handler._files_upload history.ensure history.restore
        project_docs.apply_migration slack_channel._copy_canvas slack_join.set_up plan_picture._redraw
        tidy._copy tidy._save tidy_hub._ask tidy._take_back tidy.apply
        backup._add_excludes backup.ensure_repo""",
    "counted by the project record it saves next": "dashboard.set_project_icon",
    "counted by the settings saved next": "dashboard._keep_unreadable",
    "caches, and state no page shows": """
        chatroom.save_cards filefacts._append_locked filefacts.flush warm_cache.save link_notes.Notes.save
        name_notes.Notes.save plan_picture._save reader_nudge._save
        dashboard._menu_save icon_gen._run global_search.main slack_reader._write_once""",
    "usage readings (their own process, or their own poll)": """
        pacing._save usage_statusline._lock usage_statusline._publish""",
    "the database beside the files: it reads what was saved and counted": """
        state_db._put state_db._write_status state_db.full_copy state_db.record_check""",
    "the backup's own history: Settings asks for it while it is open": "backup._record",
    "video captures (#510): a recording changes every second, so their panel asks by itself": """
        captures._save captures.piece captures.note_reading captures.page_made capture_jobs._Jobs.alone capture_jobs._Jobs.run
        capture_tools.note capture_tools.fetch capture_tools._held capture_tools._uv capture_tools.make
        capture_worker.main capture_worker.sound capture_worker.write""",
    "logs": """
        agent_launch._refuse app_launch._log app_update.Helper.log db_lists._log index_reader._Helper.run scheduler.main dashboard.RotatingLog.__init__
        dashboard.RotatingLog._rotate dashboard.RotatingLog.write dashboard._update_log
        dashboard._restart_log hub_typing.log move_check.log prune.log restart_guard.Guard.log
        service_hub._append_log service_hub._route_event""",
    "starting, updating and restarting the hub or an agent": """
        app_setup.set_autostart app_update.download app_update._start app_update.Helper.record
        dashboard._keep_token dashboard._write_launch_file dashboard._run_app_update
        dashboard._take_restart_lease dashboard.take_restart_snapshot dashboard.retire_own_snapshot
        dashboard._left_snapshot_host_unknown dashboard.install_agent_skills
        dashboard.Handler._launch_room_agent dashboard.Handler._mcp_wiring
        dashboard.Handler._restore_after_restart legacy_install._copy_settings legacy_install.migrate
        lost_sessions.keep_for_a_year move_check._check_worktree move_check._recreate restart_helper._run""",
}


def _calls(fn, test) -> bool:
    return any(isinstance(n, ast.Call) and test(n) for n in ast.walk(fn))


def _writes(call: ast.Call) -> bool:
    f = call.func
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
    if name in ("write_tmp", "write_text", "write_bytes"):
        return True
    if name == "replace":
        return isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os"
    return name in ("open", "fdopen") and any(
        isinstance(a, ast.Constant) and isinstance(a.value, str) and len(a.value) < 4 and a.value[:1] in tuple("wax")
        for a in [*call.args, *(k.value for k in call.keywords)])


def _notes(call: ast.Call) -> bool:
    f = call.func
    return isinstance(f, ast.Attribute) and f.attr in ("note", "note_new") \
        and isinstance(f.value, ast.Name) and f.value.id == "changes"


class EveryWriterIsAccountedFor(unittest.TestCase):
    def test_it_counts_or_says_why_not(self):
        silent = set()

        def look(body, where):
            for n in body:
                if isinstance(n, ast.ClassDef):
                    look(n.body, f"{where}.{n.name}")
                elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                        and _calls(n, _writes) and not _calls(n, _notes):
                    silent.add(f"{where}.{n.name}")
        for p in ROOT.glob("*.py"):
            look(ast.parse(p.read_text(encoding="utf-8")).body, p.stem)
        listed = {name for names in NOT_COUNTED.values() for name in names.split()}
        self.assertEqual(sorted(silent - listed), [], "writes a file: call changes.note after it, or list it")
        self.assertEqual(sorted(listed - silent), [], "listed, but it writes nothing or counts by now")


class OverHttp(unittest.TestCase):
    def setUp(self):
        self.server = d.HubServer(("127.0.0.1", 0), d.Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path, method="GET"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path)
        r = c.getresponse()
        return r.status, r.read()

    def stream(self, since="", **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", f"/api/events?since={since}", headers=headers)
        r = c.getresponse()
        self.addCleanup(r.close)
        self.assertEqual(r.status, 200)
        self.assertIn("text/event-stream", r.getheader("Content-Type"))
        return r

    @staticmethod
    def event(r) -> dict:
        lines = []
        while (line := r.readline().decode()) not in ("\n", ""):
            lines.append(line)
        if not lines:
            raise EOFError
        assert lines[0].startswith("id: ") and lines[1].startswith("data: "), lines
        return json.loads(lines[1][6:])

    def test_changes(self):
        n = json.loads(self.get("/api/changes")[1])["rev"]
        changes.note("chat", "r9")
        status, body = self.get(f"/api/changes?since={n}")
        self.assertEqual(status, 200)
        self.assertIn({"kind": "chat", "id": "r9"}, json.loads(body)["changes"])
        self.assertTrue(json.loads(self.get("/api/changes?since=1")[1])["reset"])

    def test_a_fetch_that_names_the_revision_reads_the_new_state(self):
        rid = chatroom.create_room("Old name", [{"identity": "claude", "agent": "claude"}])["id"]
        self.addCleanup(chatroom.delete_room, rid)
        with mock.patch.object(d.attention, "_items", wraps=d.attention._items) as items, \
                mock.patch.object(d.inbox, "_build_all", wraps=d.inbox._build_all) as inbox, \
                mock.patch.object(d, "_load_sessions_uncached", wraps=d._load_sessions_uncached) as rows, \
                mock.patch.object(d.attention, "_RESULT_TTL", 60), mock.patch.object(d.inbox, "CACHE_S", 60), \
                mock.patch.object(d, "_SESS_TTL", 60):
            for path, built in (("/api/attention?", items), ("/api/inbox?", inbox),
                                ("/api/sessions?n=50", rows), ("/api/sessions?n=50&since=", rows)):
                self.get(path)
                chatroom.patch_room(rid, title="New name")
                rev, n = changes.revision(), built.call_count
                self.assertEqual(self.get(f"{path}&rev={rev}")[0], 200)
                self.assertGreater(built.call_count, n, path)

    def test_the_stream_answers_at_once_then_as_it_happens(self):
        n = changes.revision()
        changes.note("tasks", "before")
        r = self.stream(n)
        self.assertIn({"kind": "tasks", "id": "before"}, self.event(r)["changes"])
        t = time.monotonic()
        changes.note("chat", "after")
        got = self.event(r)
        self.assertLess(time.monotonic() - t, 1.5)
        self.assertIn({"kind": "chat", "id": "after"}, got["changes"])

    def test_the_browsers_last_event_id_wins_over_since(self):
        n = changes.revision()
        changes.note("chat", "seen")
        changes.note("chat", "missed")
        got = self.event(self.stream(n, **{"Last-Event-ID": str(n + 1)}))
        self.assertIn({"kind": "chat", "id": "missed"}, got["changes"])
        self.assertNotIn({"kind": "chat", "id": "seen"}, got["changes"])

    def test_a_quiet_stream_beats(self):
        with mock.patch.object(changes, "BEAT_S", 0.3):
            r = self.stream()
            first = self.event(r)
            self.assertGreaterEqual(self.event(r)["rev"], first["rev"])

    def test_twenty_waiters_hold_one_thread_and_all_hear(self):
        before = threading.active_count()
        rs = [self.stream() for _ in range(20)]
        [self.event(r) for r in rs]
        self.assertTrue(until(lambda: threading.active_count() <= before + 3),
                        [t.name for t in threading.enumerate()])
        self.assertEqual(changes.stream_count(), 20)
        changes.note("chat", "all")
        for r in rs:
            self.assertIn({"kind": "chat", "id": "all"}, self.event(r)["changes"])

    def test_a_reader_that_left_is_let_go(self):
        r = self.stream()
        self.event(r)
        r.close()
        self.assertTrue(until(lambda: (changes.note("tasks"), changes.stream_count() == 0)[1]))

    def test_a_reader_that_takes_nothing_does_not_hold_the_others(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)
        ours.setblocking(False)
        try:
            while True:
                ours.send(b"x" * 65536)
        except BlockingIOError:
            pass
        self.assertTrue(changes.add_stream(ours, changes.revision()))
        r = self.stream()
        self.event(r)
        changes.note("chat", "through")
        self.assertIn({"kind": "chat", "id": "through"}, self.event(r)["changes"])
        self.assertTrue(until(lambda: changes.stream_count() == 1))

    def test_too_many_are_refused(self):
        with mock.patch.object(changes, "STREAMS_MAX", 0):
            self.assertEqual(self.get("/api/events")[0], 503)

    def test_no_thread_to_be_had_is_a_refusal_and_the_next_one_tries_again(self):
        self.assertTrue(until(lambda: changes._THREAD is None or changes.stream_count() == 0))
        changes.note("tasks")
        self.assertTrue(until(lambda: changes._THREAD is None))
        with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            ours, theirs = socket.socketpair()
            self.addCleanup(ours.close)
            self.addCleanup(theirs.close)
            self.assertFalse(changes.add_stream(ours, changes.revision()))
        self.assertEqual(changes.stream_count(), 0)
        self.event(self.stream())

    def test_a_stopping_server_ends_the_streams(self):
        r = self.stream()
        self.event(r)
        self.server.shutdown()
        with self.assertRaises(EOFError):
            while True:
                self.event(r)
        self.assertEqual(changes.stream_count(), 0)

    def test_head_of_the_stream_is_refused(self):
        self.assertEqual(self.get("/api/events", "HEAD")[0], 405)


if __name__ == "__main__":
    unittest.main()

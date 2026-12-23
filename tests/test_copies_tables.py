"""The tables and locks of the hub's modules between two copies (#498,
docs/copies.md): each table reaches the other copy within a second, and what a
request does in one copy holds in the other."""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from copies_peer import copies_of_hub       # noqa: E402

SETUP = """
import dashboard as d
import chatroom, copies, rotation, sends, provider_retry, notify, progress, threading, time
from collections import deque
class Term:
    '''A terminal of the host: each copy has an object of its own for it.'''
    def __init__(self, id, rid='', ident='claude'):
        self.id, self.meta, self.last_input, self.last_output = id, {'room': rid, 'identity': ident}, 0, 0
        self.screen = 'ready'
    def alive(self): return True
    def tail(self, lines=0): return self.screen
    def last_submit(self): return 0
typed = []
def _typed(sess, text, *a, **k):
    typed.append(text); return True
def tables():
    return {t.name: (lock, t) for lock in copies._LOCKS for t in lock.tables if isinstance(t, copies.Table)}
SAMPLE = {'hub_typing.fails': deque([1.5, 2.5]), 'dashboard.cp_restoring': threading.Event(),
          'dashboard.session_folders': frozenset({'/x'}), 'dashboard.menu_held': [('t', {'kind': 'hub'}, True, None, '')],
          'dashboard.searches': (3, None),
          'dashboard.menu_who': ('r', 'claude'), 'dashboard.last_interrupt': 5.5}
def seen(name):
    lock, t = tables()[name]
    if isinstance(t.data, set):
        return ('k', 'x') in t.data
    if name == 'dashboard.resumes':
        r = t.data.get('k'); return r is not None and r.queue == [{'text': 'x', 'at': 1}]
    want = SAMPLE.get(name, {'n': 1, 'l': ['a']})
    v = t.data.get('k')
    return isinstance(v, threading.Event) if name == 'dashboard.cp_restoring' else (v, type(v)) == (want, type(want))
def fill(name):
    lock, t = tables()[name]
    with lock:
        if isinstance(t.data, set):
            t.data.add(('k', 'x'))
        elif name == 'dashboard.resumes':
            r = d._Resume('k'); r.queue.append({'text': 'x', 'at': 1}); t.data['k'] = r
        else:
            t.data['k'] = SAMPLE.get(name, {'n': 1, 'l': ['a']})
def empty(name):
    lock, t = tables()[name]
    with lock:
        t.data.discard(('k', 'x')) if isinstance(t.data, set) else t.data.pop('k')
def held(by, s):
    def run():
        with by: time.sleep(s)
    threading.Thread(target=run).start(); time.sleep(0.05)
def room():
    return chatroom.create_room('t', [{'identity': 'claude', 'agent': 'claude'}])['id']
"""


class Hubs(unittest.TestCase):
    """Two copies for all the tests of a class: loading the hub takes a while."""
    @classmethod
    def setUpClass(cls):
        cls.a, cls.b = cls.start(cls)

    @staticmethod
    def start(on):
        done = getattr(on, "addClassCleanup", None) if isinstance(on, type) else on.addCleanup
        tmp = tempfile.TemporaryDirectory()
        done(tmp.cleanup)
        cm = copies_of_hub(Path(tmp.name), SETUP)
        peers = cm.__enter__()
        done(cm.__exit__, None, None, None)
        return peers


class Tables(Hubs):
    def test_every_table_reaches_the_other_copy(self):
        names = self.a("sorted(tables())")
        self.assertGreater(len(names), 50)
        self.assertEqual(names, self.b("sorted(tables())"))
        for i, name in enumerate(names):
            one, two = (self.a, self.b) if i % 2 else (self.b, self.a)
            with self.subTest(name):
                one.run(f"fill({name!r})")
                two.soon(f"seen({name!r})")
                self.assertTrue(one(f"seen({name!r})"), "what comes back is what was put in")
                two.run(f"empty({name!r})")
                one.soon(f"seen({name!r})", False)

    def test_every_lock_with_a_table_holds_in_the_other_copy(self):
        names = self.a("sorted({lock.name for lock, _t in tables().values() if not lock.name.startswith('table:')})")
        self.a.run("L = {lock.name: lock for lock, _t in tables().values()}")
        self.b.run("L = {lock.name: lock for lock, _t in tables().values()}")
        for name in names:
            with self.subTest(name):
                self.a.run(f"L[{name!r}].acquire()")
                self.assertFalse(self.b(f"L[{name!r}].acquire(False)"))
                self.a.run(f"L[{name!r}].release()")
                self.assertTrue(self.b(f"L[{name!r}].acquire(timeout=1)"))
                self.b.run(f"L[{name!r}].release()")

    def test_nothing_failed_on_the_way(self):
        for one in (self.a, self.b):
            self.assertEqual(one("sorted(w for w, _t in copies._ERRORS)"), [])


class Requests(Hubs):
    def test_a_stop_reaches_the_copy_that_switches(self):
        self.a.run("flags = {'stopped': False}\nwith rotation.GATE: rotation._ROTATING[('r1', 'claude')] = flags")
        self.assertTrue(self.b("rotation.is_rotating('r1', 'claude')"))
        self.assertTrue(self.b("rotation.hold_wake('r1', 'claude', 'wake up')"))
        self.assertTrue(self.b("rotation.hold_sends('r1', [{'key': 'k1', 'text': 'x'}])"))
        self.assertTrue(self.a("rotation.holds_send('r1', 'k1')"))
        self.b.run("rotation.note_stopped('r1')")
        self.a.soon("flags['stopped']")
        self.a.run("rotation._replay = lambda rid, ident, wakes: typed.extend(wakes)\nrotation._release(('r1', 'claude'))")
        self.assertEqual(self.a("typed[-2:]"), ["wake up", {"sends": [{"key": "k1", "text": "x"}]}])
        self.assertFalse(self.b("rotation.is_rotating('r1', 'claude')"))

    def test_one_switch_at_a_time(self):
        self.assertTrue(self.a("rotation._reserve('r2', {'agent': 'codex'})"))
        self.assertFalse(self.b("rotation._reserve('r2', {'agent': 'codex'})"))
        self.a.run("rotation._unreserve('r2', {'ok': True})")
        self.assertFalse(self.b("rotation.switching('r2')"))
        self.assertTrue(self.b("rotation._LAST_SWITCH['r2']['ok']"))

    def test_one_line_at_a_time_in_a_terminal(self):
        for one in (self.a, self.b):
            one.run("t = Term('p1')")
        self.a.run("token = rotation.reserve_hub_line(t)")
        self.b.run("why = []; no = rotation.reserve_hub_line(t, why)")
        self.assertEqual((self.b("no"), self.b("why")), (None, ["busy"]))
        self.b.run("rotation.release_hub_line(t, 'another')")
        self.b.run("with rotation.GATE: busy = rotation.hub_line_pending(t)")
        self.assertTrue(self.b("busy"))
        self.a.run("rotation.release_hub_line(t, token)")
        self.b.run("token = rotation.reserve_hub_line(t); rotation.release_hub_line(t, token)")
        self.assertTrue(self.b("token"))

    def test_keys_of_one_line_through_two_copies(self):
        for one in (self.a, self.b):
            one.run("t = Term('p2')")
        for i, ch in enumerate("hello"):
            (self.a, self.b)[i % 2].run(f"with rotation.line_marks(t): t.person_line_text += {ch!r}")
        self.b.run("with rotation.line_marks(t): got = t.person_line_text")
        self.assertEqual(self.b("got"), "hello")
        self.assertTrue(self.b("provider_retry._input_pending(t)"))
        self.b.run("with rotation.line_marks(t):\n    t.person_line_text = ''; t.hub_line_rollout_path = d.Path('/x/y')")
        self.a.run("with rotation.line_marks(t): got = (t.person_line_text, t.hub_line_rollout_path == d.Path('/x/y'))")
        self.assertEqual(self.a("got"), ["", True])
        self.a.run("with rotation.line_marks(t): t.hub_line_rollout_path = None")
        self.b.soon("'p2' in rotation._LINES", False)

    def test_a_message_joins_the_resume_of_another_copy(self):
        self.a.run("with d._RESUMES_LOCK: res = d._RESUMES['r3'] = d._Resume('r3'); res.queue.append({'text': 'one', 'at': 1, 'key': 'k1'})")
        self.b.run("with d._RESUMES_LOCK: d._RESUMES['r3'].queue.append({'text': 'two', 'at': 2, 'key': 'k2'})")
        self.a.run("with d._RESUMES_LOCK: got, same = [i['text'] for i in res.queue], d._RESUMES['r3'] is res")
        self.assertEqual((self.a("got"), self.a("same")), (["one", "two"], True))
        self.assertEqual(self.b("d.pending_input('r3')['state']"), "resuming")
        self.a.run("with d._RESUMES_LOCK: res.fail('no')")
        self.assertTrue(self.b("d.key_held('r3', 'k2')"))
        # Retry through the other copy: another resume, and the first copy's object is not it.
        self.b.run("with d._RESUMES_LOCK: d._RESUMES.pop('r3'); d._RESUMES['r3'] = d._Resume('r3')")
        self.a.run("with d._RESUMES_LOCK: same = d._RESUMES['r3'] is res")
        self.assertFalse(self.a("same"))

    def test_a_restore_holds_input_in_the_other_copy(self):
        self.a.run("with rotation.GATE: d._CP_RESTORING['r4'] = threading.Event()")
        self.b.soon("d.checkpoint_restoring('r4')")
        self.b.send("t0 = time.monotonic(); d.checkpoint_wait_restore('r4'); waited = time.monotonic() - t0", "exec")
        self.a.run("time.sleep(0.4)\nwith rotation.GATE: d._CP_RESTORING.pop('r4')")
        self.b.answer()
        self.assertTrue(0.2 < self.b("waited") < 2, self.b("waited"))

    def test_the_list_of_checkpoints_is_read_again(self):
        self.b.run("d._CP_LIST['r5'] = (time.time(), {'turns': []})")
        self.a.run("d._cp_changed('r5')")
        self.b.soon("'r5' in d._CP_LIST", False)

    def test_a_line_held_for_a_menu(self):
        for one in (self.a, self.b):
            one.run("t = Term('p6', 'r6'); d._type_input_now = _typed; d.MENU_POLL_S = 0.05; del typed[:]")
        self.a.run("d.menu_typed('p6')")
        self.assertTrue(self.b("d._menu_hold(t, 'later', None, True, None)"))
        self.assertTrue(self.a("d._menu_hold(t, 'after it', None, True, None)"))
        self.a.run("d.menu_report('p6', False)")
        self.b.soon("typed", ["later", "after it"], within=3)
        self.a.soon("d._MENU_HELD.get('p6') is None and 'p6' not in d._MENU_DRAINS")
        self.assertEqual(self.a("typed"), [], "the copy that held the first line types them all")

    def test_a_send_with_a_key_is_taken_once(self):
        self.a.run("with d._SAY_KEYS_LOCK: d._SAY_KEYS[('r7', 'k')] = time.time()")
        self.b.run("with d._SAY_KEYS_LOCK: seen_it = d._say_key_seen('r7', 'k')")
        self.assertTrue(self.b("seen_it"))

    def test_a_closing_project_and_a_start(self):
        self.a.run("gate = d.closed_launch_gate({'id': 'r8'}); gate.__enter__()")
        self.b.run("with d._CLOSED_LOCK: starting = {r for r, _c in d._LAUNCHING}")
        self.assertTrue(self.b("'r8' in starting"))
        self.a.run("gate.__exit__(None, None, None)")
        self.b.soon("len(d._LAUNCHING)", 0)

    def test_a_restart_asked_through_one_copy_is_known_in_the_other(self):
        self.a.run("with d._LEASE_PURPOSE_LOCK: d._LEASE_PURPOSE['L'] = 'update'")
        self.assertEqual(self.b("d._lease_purpose('L')"), "update")
        self.b.run("d._lease_ended('L')")
        self.assertEqual(self.a("d._lease_purpose('L')"), "")
        self.b.run("d.src_update_stage('checking', 'L')")
        self.assertEqual(self.a("d.update_status()['restart']['stage']"), "checking")

    def test_settings(self):
        for i in range(6):
            one, two = (self.a, self.b) if i % 2 else (self.b, self.a)
            one.run(f"d.save_settings({{'backupIntervalMin': {30 + i}}})")
            two.soon("d.load_settings()['backupIntervalMin']", 30 + i)
        # Two settings saved at once, one in each copy: neither save loses the other.
        self.a.send("for i in range(20): d.save_settings({'backupIntervalMin': 40 + i})", "exec")
        self.b.send("for i in range(20): d.save_settings({'backupRemote': 'n%d' % i})", "exec")
        self.a.answer(), self.b.answer()
        for one in (self.a, self.b):
            one.soon("[d.load_settings()['backupIntervalMin'], d.load_settings()['backupRemote']]", [59, "n19"])


    def test_a_projects_folder_saved_just_before_another_setting(self):
        for i in range(6):
            self.b.run(f"d.save_settings({{'projectsRoot': str(d.HOME / 'root{i}')}})")
            self.a.run(f"d.save_settings({{'backupIntervalMin': {60 + i}}})")
            self.a.soon("d.PROJECTS_ROOT.name", f"root{i}")

    def test_the_small_files_lose_nothing(self):
        for one, name in ((self.a, "a"), (self.b, "b")):
            one.send(f"for i in range(60): d.assign_session_project('{name}%d' % i, 'p'); "
                     f"d.set_chat_scheme('/{name}%d' % i, True)", "exec")
        self.a.answer(), self.b.answer()
        self.assertEqual(self.a("sum(v == 'p' for v in d.load_session_projects().values())"), 120)
        self.assertEqual(self.b("len(d.load_chat_scheme_cwds())"), 120)

    def test_a_file_search_ends_through_the_other_copy(self):
        self.a.run("import sys; child = [sys.executable, '-c', 'import sys; sys.stdin.read()']\n"
                   "p = d._ws_search_start('box', 5, child)")
        self.assertIsNone(self.b("d._ws_search_start('box', 4, ['never'])"), "an older search, late")
        self.assertIsNone(self.a("p.poll()"))
        self.b.run("d.ws_search_cancel('box', 6)")
        self.a.soon("p.ws_cancelled and p.wait(5) != 0")
        self.assertIsNone(self.a("d._ws_search_start('box', 5, child)"))

    def test_a_switch_of_the_database_belongs_to_all_copies(self):
        for one in (self.a, self.b):
            one.run("import db_lists as dl, types, pathlib\n"
                    "of = types.SimpleNamespace(key='tried', now=list, not_compared=lambda: 0)\n"
                    "folder, switched, go, begun = d.DASHBOARD_DIR, [], threading.Event(), []\n"
                    "dl.refusal = lambda f: ''\ndl._roundtrip = lambda f: ''\n"
                    "def full(f):\n    begun.append(1); go.wait(20); return pathlib.Path('/copy')\n"
                    "dl.state_db.full_copy = full\n"
                    "def ask(): return dl.switch(folder, of, lambda: switched.append(1))")
        a, b = self.a, self.b
        a.run("ask()")
        a.soon("begun", [1])
        b.run("ask()")                      # asked twice: one does it
        self.assertEqual(b("dl._SWITCHING['tried']['step']"), "copy")
        b.run("dl.leave(folder, 'tried')")  # the person chose the files meanwhile
        a.run("go.set()")
        a.run("with dl._CHECKS: pass")
        time.sleep(0.3)
        self.assertEqual((a("switched"), b("switched"), b("begun")), ([], [], []))
        self.assertFalse(b("dl.switched(folder, 'tried')"))
        b.run("go.set(); ask()")
        b.soon("switched", [1])
        a.soon("dl.switched(folder, 'tried') and not dl._SWITCHING")

    def test_a_join_request_cancelled_through_the_other_copy(self):
        """Its send is under way in the first copy, which then takes it back in the channel."""
        for one in (self.a, self.b):
            one.run("import slack_join as sj, slack_channel as sc\n"
                    "sc._experimental = lambda: None; sj._project_on = lambda cid: ''")
        self.a.run("posts, go = [], threading.Event()\n"
                   "def _write(ch, text, ts, prefix):\n"
                   "    if not posts: go.wait(10)\n"
                   "    posts.append(sj.control_of(text.split('\\n', 1)[1])[0]); return '1.5', prefix\n"
                   "sj._write = _write\n"
                   "jid = sj.request('#team C0123456789')['id']")
        jid = self.a("jid")
        self.assertEqual(self.b(f"sj.cancel({jid!r}, background=False)")["state"], "removed")
        self.a.run("go.set()")
        self.a.soon("posts", ["join", "cancel"])
        self.b.soon(f"{jid!r} in sj._jload()['joins'] or {jid!r} in sj._REQ_SENDING", False)

    def test_one_cleanup_job_in_all_copies(self):
        a, b = self.a, self.b
        for one in (a, b):
            one.run("ran = []\n"
                    "def work(stop):\n"
                    "    ran.append(1); d.PRUNE_JOB.progress('Deleting', 1, 3)\n"
                    "    while not stop(): time.sleep(0.01)\n"
                    "    ran.append(0)")
        a.run("d.PRUNE_JOB._set(preview={'groups': [{'id': 'g', 'items': [{'id': 'x'}]}], 'at': d.HOME})")
        self.assertEqual(b("d.prune_state()['preview']['groups'][0]['items']"), [{"id": "x"}])
        self.assertEqual(b("d.prune_run_start(['y'])"), [False, "Nothing ticked."])
        self.assertTrue(a("d.PRUNE_JOB.start('run', work)"))
        self.assertFalse(b("d.PRUNE_JOB.start('run', work)"), "two deletions side by side")
        self.assertFalse(b("d.PRUNE_JOB.start('scan', work, replace=True)"))
        b.soon("[d.prune_state()[k] for k in ('running', 'phase', 'done', 'total')]", ["run", "Deleting", 1, 3])
        b.run("d.PRUNE_JOB.cancel()")
        a.soon("ran", [1, 0])
        b.soon("[d.prune_state()[k] for k in ('running', 'stopped')]", ["", True])
        # A new preview replaces the one that runs in the other copy.
        self.assertTrue(a("d.PRUNE_JOB.start('scan', work, replace=True)"))
        self.assertTrue(b("d.PRUNE_JOB.start('scan', work, replace=True)"))
        self.assertEqual(a("ran"), [1, 0, 1, 0])
        self.assertEqual(b("ran"), [1])
        a.run("d.PRUNE_JOB.cancel()")
        b.soon("ran", [1, 0])
        a.soon("d.prune_state()['running']", "")

    def test_one_restart_lease(self):
        """Both see the expired lease; the slower one must not remove the other's new one."""
        for one, wait in ((self.a, 0.1), (self.b, 0.4)):
            one.run("real_age = d._restart_lease_age\n"
                    f"def slow(p):\n    age = real_age(p); time.sleep({wait}); return age\n"
                    "d._restart_lease_age = slow")
        self.a.run("d._restart_lease_path().write_text('{\"id\": \"old\", \"at\": 1}')")
        for one in (self.a, self.b):
            one.send("d._take_restart_lease()[0]", "eval")
        got = [one.answer() for one in (self.a, self.b)]
        self.assertEqual(len([x for x in got if x]), 1, got)
        for one in (self.a, self.b):
            one.run("d._restart_lease_age = real_age")
        self.a.run(f"d._drop_restart_lease({(got[0] or got[1])!r})")

    def test_one_folder_trusted_by_two_launches(self):
        for one, wait in ((self.a, 0.1), (self.b, 0.3)):
            one.run("import os, tomllib, agents.codex as cx, agents.claude as cl\n"
                    "os.environ['CODEX_HOME'] = str(d.HOME / 'cx'); os.environ['CLAUDE_CONFIG_DIR'] = str(d.HOME)\n"
                    "real_states = cx._trust_states\n"
                    f"def slow(*a):\n    got = real_states(*a); time.sleep({wait}); return got\n"
                    "cx._trust_states = slow; launch = cx.CodexAgent().ensure_trusted")
        for one in (self.a, self.b):
            one.send("launch(str(d.HOME / 'work'))", "eval")
        self.assertEqual([one.answer() for one in (self.a, self.b)], [True, True])
        self.a.run("cfg = tomllib.loads((d.HOME / 'cx' / 'config.toml').read_text())")
        self.assertEqual(self.a("len(cfg['projects'])"), 1)
        # Claude's file is written whole: neither copy loses the other's folders.
        for one, name in ((self.a, "a"), (self.b, "b")):
            one.send(f"ok = all([cl.ClaudeAgent().ensure_trusted('/{name}%d' % i) for i in range(60)])", "exec")
        for one in (self.a, self.b):
            one.answer()
            self.assertTrue(one("ok"))
        self.assertEqual(self.a("len(__import__('json').loads((d.HOME / '.claude.json').read_text())['projects'])"), 120)

    def test_a_dry_run_is_applied_through_the_other_copy(self):
        for one in (self.a, self.b):
            one.run("import importlib.util, pathlib\n"
                    "spec = importlib.util.spec_from_file_location('act', pathlib.Path(d.__file__).parent "
                    "/ 'services' / 'slack-router' / 'actions.py')\n"
                    "act = importlib.util.module_from_spec(spec); spec.loader.exec_module(act)\n"
                    "act.migrate.plan = lambda *a, **k: {'rows': 1}; act.migrate.apply = lambda planned: {'done': 1}")
        self.a.run("token = act.preview('/s', [], {'folder': '/old'})['previewToken']")
        token = self.a("token")
        self.assertEqual(self.b(f"act.do_import('/s', [], {{'previewToken': {token!r}}})['done']"), 1)
        self.a.soon(f"{token!r} in act._IMPORT_PREVIEWS", False)

    def test_rooms_coming_back_count_in_every_copy(self):
        self.b.run("go = threading.Event(); h = d.Handler.__new__(d.Handler)\n"
                   "d.Handler._bring_back_rooms_now = lambda *a, **k: go.wait(10)\n"
                   "threading.Thread(target=h._bring_back_rooms, args=([],)).start()")
        self.a.soon("sum(d._ROOMS_RESTORING.values())", 1)
        self.b.run("go.set()")
        self.a.soon("d._ROOMS_RESTORING", {})


class OtherCopy(Hubs):
    """What a copy that does not lead starts for its own requests."""
    def test_notifications_have_one_key(self):
        for one in (self.a, self.b):
            one.run("d._start_other_copy()")
        got = [one("(notify.status()['available'], notify.status()['publicKey'], bool(d.digest._STARTED), "
                   "d.digest._HUB_CODE)") for one in (self.a, self.b)]
        self.assertEqual(got[0], got[1])
        self.assertEqual(got[0][0], bool(got[0][1]))
        self.assertTrue(got[0][2] and got[0][3]["head"])

    def test_a_capture_deleted_in_one_copy_is_not_read_in_the_other(self):
        self.a.run("import sys, capture_jobs as cj\nj = cj._Jobs(d.DASHBOARD_DIR); j.cid = 'cap-1'; ended = []\n"
                   "def read():\n"
                   "    with cj._WORK: cj._READING[copies.me()] = 'cap-1'\n"
                   "    j.run([sys.executable, '-c', 'import sys; sys.stdin.read()'], lambda said: True, {})\n"
                   "    ended.append(time.time())\n"
                   "    with cj._WORK: cj._READING.pop(copies.me())\n"
                   "threading.Thread(target=read, daemon=True).start()")
        self.b.run("import capture_jobs as cj")
        self.b.soon("list(cj._READING.values())", ["cap-1"])
        self.assertEqual(self.a("ended"), [])
        self.b.run("at = time.time()\nwith cj.let_go('cap-1'): inside = time.time()")
        self.assertTrue(self.a("bool(ended)"))
        self.assertLess(self.a("ended[0]"), self.b("inside"), "removed while it was read")
        self.assertLess(self.b("inside - at"), 5)
        self.a.soon("len(cj._AWAY)", 0)


class WhenACopyEnds(Hubs):
    """Each test ends one of its own two copies."""
    def setUp(self):
        self.a, self.b = self.start(self)

    @classmethod
    def setUpClass(cls):
        pass

    def test_what_it_held_is_taken_up(self):
        self.b.run("d._type_input_now = _typed; d.MENU_POLL_S = 0.05; t = Term('p1', 'r1')\n"
                   "d.ptyrun.get = lambda pid: t if pid == 'p1' else None\n"
                   "rotation._replay = lambda rid, ident, wakes: typed.extend(wakes)")
        self.a.run("d.MENU_POLL_S = 60; d.menu_typed('p1'); d._menu_hold(Term('p1', 'r1'), 'held line', None, True, None)\n"
                   "with d._MENU_LOCK: d._MENUS['p1']['lapsing'] = copies.me()\n"
                   "with rotation.GATE: rotation._ROTATING[('r2', 'claude')] = {'stopped': False}\n"
                   "rotation.hold_wake('r2', 'claude', 'held wake')\n"
                   "with d._RESUMES_LOCK: d._RESUMES['r3'] = d._Resume('r3')\n"
                   "with d._COMMANDS_LOCK: d._COMMANDS[('r4', 'k')] = {'reply': None, 'by': copies.me()}; "
                   "d._COMMANDS[('r4', 'done')] = {'reply': {'ok': True}, 'by': copies.me()}\n"
                   "with d._APP_UPDATE_LOCK: d._APP_UPDATE.update(stage='downloading', by=copies.me())")
        self.b.soon("len(d._COMMANDS)", 2)
        self.b.run("d.menu_report('p1', False)")
        self.a.kill()
        self.b.soon("sorted(typed)", ["held line", "held wake"], within=4)
        self.b.soon("list(d._COMMANDS)", [["r4", "done"]])
        self.assertIsNone(self.b("d.pending_input('r3')"))
        self.assertFalse(self.b("rotation.is_rotating('r2', 'claude')"))
        self.b.soon("d._APP_UPDATE['stage']", "failed")
        self.assertEqual(self.b("sorted(w for w, _t in copies._ERRORS)"), [])

    def test_its_cleanup_job_ends_with_it(self):
        self.a.run("d.PRUNE_JOB.start('run', lambda stop: time.sleep(60))")
        self.b.soon("d.prune_state()['running']", "run")
        self.a.kill()
        self.b.soon("d.prune_state()['running']", "", within=3)
        self.assertIn("ended", self.b("d.prune_state()['error']"))
        self.assertTrue(self.b("d.PRUNE_JOB.start('run', lambda stop: None)"))

    def test_lines_of_a_terminal_that_is_gone_wait_for_the_next(self):
        self.a.run("d.MENU_POLL_S = 60; d.menu_typed('p1'); d._menu_hold(Term('p1', 'r1'), 'held line', None, True, None)")
        self.b.run("d._menu_restore = lambda: None")
        self.a.kill()
        self.b.soon("[i[0] for i in d._MENU_RESTORE.get(('r1', 'claude'), {}).get('items', [])]", ["held line"], within=4)


if __name__ == "__main__":
    unittest.main()

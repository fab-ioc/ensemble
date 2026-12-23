"""#489 (P547 step 5): every save of a chat, its points, its threads, its sends,
the PO queue and the cards' mark goes through chat_store. The first half reads
the hub's code and fails for a change that goes round the store; the second
makes each kind of change and sees the store told."""
import own_home  # noqa: F401  (first: this run gets its own home)
import ast
import contextlib
import io
import json
import re
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import changes
import chat_store
import dashboard as d
import prune
from test_allocation import _FakeHandler

ROOT = Path(__file__).resolve().parent.parent
chatroom = d.chatroom

# The records' own modules: they hold the paths and call chat_store.save.
OWNERS = {"points": ("points",), "threads": ("threads",), "sends": ("sends",),
          "po_messages": ("po_messages",), "asks": ("asks",)}
STORE_MODULES = {"points", "threads", "made_threads", "sends", "asks", "po_messages"}

# chatroom's own writers, and the lock and the loader a hand-made save needs.
# update_room writes back a whole copy: it is for tests and tools only.
CHATROOM_ONLY = {"_write", "_write_messages", "_append_lines", "_replace", "_keep_original", "_load",
                 "_note_write", "_LOCK", "update_room"}

# Another module's save, called by name, with the reason.
SAVES_OF_ANOTHER = {
    "asks.realign points._save": "the answers of a card are kept in the points ledger",
    "made_threads.make threads._save_side": "a made thread is part of the threads' record",
    "made_threads.undo threads._save_side": "and so is taking it back",
}

# In chatroom, who may call what puts bytes in a room's files.
IN_CHATROOM = {
    "_write": {"_write_messages", "_replace", "_note_write"},
    "_write_messages": {"_append_lines", "_keep_original", "_replace"},
    "undo": {"_replace"},               # _write_messages': a room file that failed takes the log back
    "_keep_original": {"_replace"},
    "save_cards": {"_replace"},         # cards.json, a cache of what the rooms say
}

FOLDERS = {"points", "threads", "sends", "po_messages.json", "ask-repeats-since"}
# Who names the records' files, besides their owner.
FOLDER_USERS = {"prune"}                # deletes them, and tells the store (_tell_gone)


def _name(n) -> str:
    """The last name of ``a.b.c`` or ``c``."""
    return n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else ""


def _functions(tree):
    """Each function with its dotted name; the module's own lines as ``""``."""
    def walk(body, where):
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield where + n.name, n
            elif isinstance(n, ast.ClassDef):
                yield from walk(n.body, f"{where}{n.name}.")
            elif isinstance(n, (ast.If, ast.Try, ast.With)):
                yield from walk(n.body, where)
    yield from walk(tree.body, "")


def _aliases(tree, module: str) -> set:
    """What ``module`` is called in this file: itself, an import's other name,
    a variable set to it (``cr = _d.chatroom``)."""
    out = {module}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.asname for a in n.names if a.name == module and a.asname}
        elif isinstance(n, ast.Assign):
            pairs = [(t, n.value) for t in n.targets]
            if isinstance(n.value, ast.Tuple):
                pairs = [p for t in n.targets if isinstance(t, ast.Tuple) for p in zip(t.elts, n.value.elts)]
            out |= {t.id for t, v in pairs if isinstance(t, ast.Name) and isinstance(v, ast.Attribute)
                    and v.attr == module}
    return out


def _uses(tree, module: str, names: set) -> list:
    """(line, name) of each use of ``module.<one of names>``, imported or not."""
    known, out = _aliases(tree, module), []
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and n.attr in names and _name(n.value) in known:
            out.append((n.lineno, n.attr))
        elif isinstance(n, ast.ImportFrom) and n.module == module:
            out += [(n.lineno, a.name) for a in n.names if a.name in names]
        elif isinstance(n, ast.Call) and _name(n.func) in ("getattr", "setattr") and len(n.args) > 1 \
                and _name(n.args[0]) in known and isinstance(n.args[1], ast.Constant) and n.args[1].value in names:
            out.append((n.lineno, n.args[1].value))
    return out


def rooms_by_hand(module: str, tree) -> list:
    """Outside chatroom: its writers, its loader, its lock, a whole room written back."""
    return [f"{module}:{line} chatroom.{name}" for line, name in _uses(tree, "chatroom", CHATROOM_ONLY)]


def own_writes(module: str, tree) -> list:
    """In a module that keeps a record: a write, a rename or a delete of its own."""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f, name = n.func, _name(n.func)
        on = _name(f.value) if isinstance(f, ast.Attribute) else ""
        mode = [a.value for a in [*n.args, *(k.value for k in n.keywords)]
                if isinstance(a, ast.Constant) and isinstance(a.value, str) and len(a.value) < 4]
        if name in ("write_text", "write_bytes", "write_tmp", "unlink", "rename") \
                or name in ("open", "fdopen") and any(re.search(r"[wax+]", m) for m in mode) \
                or on == "os" and name in ("replace", "remove", "truncate") \
                or on == "shutil" and name in ("move", "copy", "copy2", "copyfile", "rmtree") \
                or name == "replace" and isinstance(f, ast.Attribute) and on != "os" \
                and len(n.args) == 1 and not n.keywords:        # Path.replace; str.replace takes two
            out.append(f"{module}:{n.lineno} {on + '.' if on else ''}{name}")
    return out


def saves_of_another(module: str, tree) -> list:
    """A call of another module's save (``points._save``)."""
    out = []
    for where, fn in _functions(tree):
        for owner in STORE_MODULES - {module}:
            out += [f"{module}.{where} {owner}.{name}" for _line, name in _uses(fn, owner, {"_save", "_save_side"})]
    return out


def folders_named(module: str, tree) -> list:
    """A path made to a record's file: ``... / "points"``."""
    return [f"{module}:{n.lineno} {n.right.value}" for n in ast.walk(tree)
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
            and isinstance(n.right, ast.Constant) and n.right.value in FOLDERS]


def door_calls(module: str, tree) -> list:
    """chat_store.save called by a module that does not own the area."""
    out = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _name(n.func) == "save" and isinstance(n.func, ast.Attribute) \
                and _name(n.func.value) == "chat_store":
            area = n.args[0].value if n.args and isinstance(n.args[0], ast.Constant) else "?"
            if module not in OWNERS.get(area, ()):
                out.append(f"{module}:{n.lineno} {area}")
    return out


def chatroom_writers(tree) -> list:
    """In chatroom.py: a call that puts bytes in a room's files, from elsewhere than IN_CHATROOM."""
    out = []

    def look(node, where):
        for n in ast.iter_child_nodes(node):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                look(n, n.name)
                continue
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) \
                    and n.func.id in {x for v in IN_CHATROOM.values() for x in v} \
                    and n.func.id not in IN_CHATROOM.get(where, ()):
                out.append(f"chatroom.{where}:{n.lineno} {n.func.id}")
            look(n, where)
    look(tree, "")
    return out


# --- a room changed in memory, outside a change the store is handed -----------

READS = {"get_room", "list_rooms", "participant", "agent_participants", "read_messages"}
SAVERS = {"change_room"}
MUTATORS = {"pop", "update", "setdefault", "clear", "append", "remove", "insert", "extend", "popitem"}
# What the hub calls them when it passes them on. The check's limit: it follows
# names inside one function, so a room passed on under another name is not seen.
PARAMS = {"room", "room_full", "full", "part", "seat", "held", "held_part"}


def _root(n):
    """The variable an expression reaches into: ``p`` of ``p["a"].get("b")[0]``."""
    while True:
        if isinstance(n, (ast.Subscript, ast.Attribute)):
            n = n.value
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("get", "setdefault"):
            n = n.func.value
        elif isinstance(n, ast.BoolOp):
            n = n.values[0]
        else:
            return n


def _from_room(n, held: set) -> bool:
    """Whether the expression is a stored room or a part of one."""
    n = _root(n)
    if isinstance(n, ast.Name):
        return n.id in held
    if isinstance(n, ast.Call):
        if _name(n.func) in READS:
            return True
        if _name(n.func) == "next" and n.args and isinstance(n.args[0], ast.GeneratorExp):
            return _from_room(n.args[0].generators[0].iter, held)
    if isinstance(n, ast.ListComp):             # [p for p in agents if ...]: the same seats
        return isinstance(n.elt, ast.Name) and _from_room(n.generators[0].iter, held)
    if isinstance(n, ast.DictComp):             # {r["id"]: r for r in list_rooms()}
        return isinstance(n.value, ast.Name) and _from_room(n.generators[0].iter, held)
    if isinstance(n, ast.IfExp):
        return _from_room(n.body, held) or _from_room(n.orelse, held)
    return False


def _loops_over_room(n, held: set) -> bool:
    if isinstance(n, ast.Call) and _name(n.func) in ("list", "sorted", "reversed", "enumerate", "zip"):
        return any(_from_room(a, held) for a in n.args)
    return _from_room(n, held)


def _names(t) -> list:
    return [t.id] if isinstance(t, ast.Name) else []


def _pairs(t, v) -> list:
    """What an assignment gives to what: ``a, b = 1, 2`` is two."""
    if isinstance(t, ast.Tuple) and isinstance(v, ast.Tuple) and len(t.elts) == len(v.elts):
        return list(zip(t.elts, v.elts))
    return [(t, v)]


def _loop_names(n: ast.For) -> list:
    """The loop's variable; the last one of ``for i, p in enumerate(...)``."""
    return _names(n.target.elts[-1] if isinstance(n.target, ast.Tuple) else n.target)


def changed_in_memory(module: str, tree) -> set:
    """The functions that change a room, a seat or a message they read, other
    than those handed to chatroom.change_room."""
    out = set()
    handed = {a.id for c in ast.walk(tree) if isinstance(c, ast.Call) and _name(c.func) in SAVERS
              for a in [*c.args[1:2], *(k.value for k in c.keywords)] if isinstance(a, ast.Name)}

    def own(fn):
        """The function's nodes, without the functions in it."""
        todo = list(ast.iter_child_nodes(fn))
        while todo:
            n = todo.pop(0)
            yield n
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                todo[:0] = ast.iter_child_nodes(n)

    def look(fn, where, held):
        held = held | {a.arg for a in [*fn.args.args, *fn.args.kwonlyargs] if a.arg in PARAMS}
        nodes = list(own(fn))
        while True:         # until no name is added: a loop may use what a later line reads
            n0 = len(held)
            for n in nodes:
                if isinstance(n, ast.Assign):
                    held = held | {x for t in n.targets for a, v in _pairs(t, n.value)
                                   if _from_room(v, held) for x in _names(a)}
                elif isinstance(n, ast.NamedExpr) and _from_room(n.value, held):
                    held = held | set(_names(n.target))
                elif isinstance(n, ast.For) and _loops_over_room(n.iter, held):
                    held = held | set(_loop_names(n))
            if len(held) == n0:
                break
        for n in nodes:
            hit = []
            if isinstance(n, (ast.Assign, ast.Delete)):
                hit = [x for t in n.targets for x in (t.elts if isinstance(t, ast.Tuple) else [t])]
            elif isinstance(n, (ast.AugAssign, ast.AnnAssign)):
                hit = [n.target]
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in MUTATORS:
                if _from_room(n.func.value, held):
                    out.add(where)
            if any(isinstance(x, ast.Subscript) and _from_room(x.value, held) for x in hit):
                out.add(where)
        for n in nodes:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name not in handed:
                look(n, f"{where}.{n.name}", held)

    for where, fn in _functions(tree):
        if where not in handed:
            look(fn, f"{module}.{where}", set())
    return out


# Functions that change a room, a seat or a message in memory outside
# chatroom.change_room, each with the reason. A new one hands its change to
# change_room or a patch_ function, or is added here.
IN_MEMORY = {
    "shown, never saved": """
        dashboard._annotate_room_liveness dashboard.chat_snapshot ensemble_tools._seat_shown""",
    "the caller's copy follows what a chatroom call in the same function saves": """
        board._claim dashboard._backfill_codex_session_ids dashboard.assign_task_number
        dashboard.apply_first_launch_allocation dashboard.apply_review_allocation
        dashboard._move_off_seat ensemble_tools._note_po_from_once idle._settle_mark
        pacing.hold pacing.clear_hold pacing.cancel_hold
        seat_folders._mark seat_folders._note seat_folders.clear_mark""",
    "a start works on its own copy for as long as it takes; _save_launch saves its fields": """
        dashboard._save_launch dashboard.Handler._launch_guarded dashboard.Handler._resume_moved_off
        dashboard.Handler._start_room_now dashboard.Handler._start_or_resume_room_now
        dashboard.Handler._do_POST dashboard.Handler._do_POST.spawn dashboard.Handler._do_POST.spawn_all""",
    "the caller's copy of a launch: the line and the mark it posts are saved by themselves": "agent_switch.note_moved",
    "no room: `held` is something else there": """
        agent_hooks._apply agent_hooks._note_todo agent_hooks._note_turn agent_hooks._step_due
        restart_drain._after_end""",
}


class NothingGoesRoundTheStore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trees = {p.stem: ast.parse(p.read_text(encoding="utf-8")) for p in ROOT.glob("*.py")}

    def each(self, look, but=()) -> list:
        return [x for m, t in sorted(self.trees.items()) if m not in but for x in look(m, t)]

    def test_only_chatroom_writes_a_room(self):
        self.assertEqual(self.each(rooms_by_hand, but={"chatroom"}), [], "use chatroom.change_room or a patch_ function")
        self.assertEqual(chatroom_writers(self.trees["chatroom"]), [], "save the room with _write")

    def test_the_records_beside_it_are_written_by_the_store(self):
        got = [x for m in sorted(STORE_MODULES) for x in own_writes(m, self.trees[m])]
        self.assertEqual(got, [], "use chat_store.save")
        self.assertEqual(self.each(door_calls, but={"chat_store"}), [], "each area is saved by its own module")
        self.assertEqual({x.split()[0].partition(":")[0] for x in self.each(folders_named)} - FOLDER_USERS
                         - set(OWNERS), set(), "the records' files are their module's own")

    def test_a_save_of_another_module_is_known(self):
        self.assertEqual(sorted(set(self.each(saves_of_another))), sorted(SAVES_OF_ANOTHER))

    def test_a_room_is_changed_where_it_is_saved(self):
        got = set(self.each(changed_in_memory, but={"chatroom"}))
        listed = {x for names in IN_MEMORY.values() for x in names.split()}
        self.assertEqual(sorted(got - listed), [], "this change is lost: hand it to chatroom.change_room")
        self.assertEqual(sorted(listed - got), [], "listed, but it changes no room by now")

    def test_every_area_has_its_kinds(self):
        self.assertEqual(set(chat_store.KINDS), set(OWNERS))
        self.assertLessEqual({k for v in chat_store.KINDS.values() for k in v}, set(changes.KINDS))


class TheGuardSeesBadCode(unittest.TestCase):
    """Each check, on code that goes round the store."""

    def finds(self, look, *codes, module="planted"):
        for code in codes:
            self.assertTrue(look(module, ast.parse(textwrap.dedent(code))), code)

    def passes(self, look, *codes, module="planted"):
        for code in codes:
            self.assertFalse(look(module, ast.parse(textwrap.dedent(code))), code)

    def test_a_room_written_by_hand(self):
        self.finds(rooms_by_hand, "chatroom._write(room)", "_d.chatroom.update_room(room)",
                   "def f():\n    cr = _d.chatroom\n    with cr._LOCK:\n        pass",
                   "def f():\n    a, cr = 1, _d.chatroom\n    cr._load(1)",
                   "import chatroom as c\nc._write(1)", "from chatroom import _write",
                   "getattr(chatroom, '_write')(room)")
        self.passes(rooms_by_hand, "chatroom.patch_room(1, title='x')", "other._write(room)")
        tree = ast.parse("def post():\n    _replace(a, b)\ndef _write(r):\n    _replace(a, b)")
        self.assertEqual(chatroom_writers(tree), ["chatroom.post:2 _replace"])

    def test_a_record_written_by_hand(self):
        self.finds(own_writes, "p.write_text('x')", "durable.write_tmp(p, 'x')", "open(p, 'w')",
                   "open(p, mode='a')", "p.open('w')", "os.replace(a, b)", "tmp.replace(p)", "p.unlink()",
                   "os.remove(p)", "shutil.move(a, b)", "open(p, 'r+')")
        self.passes(own_writes, "open(p)", "open(p, 'rb')", "s.replace('a', 'b')", "chat_store.save('points', 1, p, {})")
        self.finds(door_calls, "chat_store.save('points', rid, p, {})", "chat_store.save(area, rid, p, {})")
        self.passes(door_calls, "chat_store.save('points', rid, p, {})", module="points")
        self.finds(saves_of_another, "def f():\n    _d.points._save(1, {})", "def f():\n    threads._save_side(1, {})")
        self.finds(folders_named, "p = base / 'points' / 'x.json'", "p = d / 'po_messages.json'")

    def test_a_room_changed_in_memory(self):
        self.finds(changed_in_memory,
                   "def f():\n    room = chatroom.get_room(1)\n    room['title'] = 'x'",
                   "def f(room):\n    room.pop('title')",
                   "def f():\n    for r in chatroom.list_rooms():\n        r['a'] = 1",
                   "def f(room):\n    for i, p in enumerate(room['participants']):\n        p['a'] = 1",
                   "def f(room):\n    p = next((x for x in room.get('participants', []) if x), None)\n    p['a'] = 1",
                   "def f(rid):\n    m = (_d.chatroom.get_room(rid) or {}).get('messages')[-1]\n    m['text'] = 'x'",
                   "def f(room):\n    room['messages'].append({})",
                   "def f(room):\n    del room['x']",
                   "def f(rid):\n    room, x = chatroom.get_room(rid), 1\n    room['a'] = 1",
                   "def f(rid):\n    rooms = {r['id']: r for r in chatroom.list_rooms()}\n    rooms[rid]['a'] = 1",
                   "def f(held):\n    held['messages'].append(1)",
                   "def f(room):\n    def g():\n        room['x'] = 1\n    g()",
                   "def f():\n    p = chatroom.participant(r, 'claude')\n    p['n'] += 1")
        self.passes(changed_in_memory,
                    "def f(rid):\n    def g(room):\n        room['x'] = 1\n    chatroom.change_room(rid, g)",
                    "def f(room):\n    out = {**room}\n    out['x'] = 1",
                    "def f(room):\n    x = room['title']")


class EachChangePassesTheStore(unittest.TestCase):
    """Every kind of change, made by the hub's own functions: the store is told
    of each record whose file changed, as the file then holds it."""

    def setUp(self):
        self.room = chatroom.create_room("Store", [{"identity": "claude", "agent": "claude"},
                                                   {"identity": "claude-2", "agent": "claude", "role": "reviewer"}])
        self.rid = self.room["id"]
        self.addCleanup(chatroom.delete_room, self.rid)
        self.dir = Path(chatroom.ROOMS_DIR).parent
        for f in ("points", "threads", "sends"):
            self.addCleanup((self.dir / f / f"{self.rid}.json").unlink, missing_ok=True)
        self.told = []
        real = chat_store.saved

        def saved(area, room_id, record, kinds=None, then=None):
            self.told.append((area, room_id, json.loads(json.dumps(record))))
            real(area, room_id, record, kinds, then)
        p = mock.patch.object(chat_store, "saved", saved)
        p.start()
        self.addCleanup(p.stop)

    def files(self) -> dict:
        """What each record's file holds now."""
        out = {}
        for area in ("points", "threads", "sends"):
            p = self.dir / area / f"{self.rid}.json"
            out[area] = p.read_text(encoding="utf-8") if p.exists() else None
        room = chatroom._read(self.rid)
        out["chat"] = json.dumps(room, sort_keys=True) if room else None
        return out

    def through(self, act, *areas):
        """``act`` changes these areas' records and no other; each change was
        told, and last as it is on the disk. Returns what ``act`` returned."""
        was, n = self.files(), changes.revision()
        self.told.clear()
        got = act()
        now = self.files()
        moved = {a for a in now if now[a] != was[a]}
        self.assertEqual(moved, set(areas))
        last = {area: rec for area, rid, rec in self.told if rid == self.rid}
        self.assertEqual(set(last), set(areas))
        for a in areas:
            held = json.loads(now[a]) if now[a] else None
            rec = last[a]
            if a == "chat" and rec and held:
                rec, held = ({k: v for k, v in r.items() if k != "messageLog"} for r in (rec, held))
            self.assertEqual(rec, held, a)
        self.assertGreater(changes.revision(), n)
        return got

    def test_a_saved_message_is_not_its_posters_to_change(self):
        rid, cr = self.rid, chatroom
        for name, post in (
                ("message", lambda d: cr.post_message(rid, "claude", "?", to="user", structured_asks=[d])["message"]),
                ("own report", lambda d: cr.record_report(rid, "claude", "question", "?", structured_asks=[d])),
                ("report", lambda d: cr.post_report(rid, "a@x", "claude", "x", {"rotation": d})["message"]),
                ("po message", lambda d: cr.post_po_message(rid, "a@x", "claude", "x", {"from_": d})),
                ("notice", lambda d: cr.post_notice(rid, "hub", "x", {"rotation": d})),
                ("hub card", lambda d: cr.post_hub_card(rid, "hub", "x", [d], {"issueCard": d}))):
            with self.subTest(name):
                given = {"q": "Which?", "options": ["a", "b"]}
                msg = post(given)
                given["late"] = True
                given["options"].append("c")
                msg["late"] = True
                held = list(cr.get_room(rid, public=False)["messages"])
                self.assertEqual(held[-1]["id"], msg["id"])
                self.assertEqual(held, list(cr._read(rid)["messages"]))

    def test_each_change_of_a_room(self):
        rid, cr = self.rid, chatroom
        one = lambda act: self.through(act, "chat")            # noqa: E731
        one(lambda: cr.post_message(rid, "user", "hello"))
        one(lambda: cr.read_new_for(rid, "claude"))
        one(lambda: cr.post_message(rid, "claude", "a reply", to="user"))
        one(lambda: cr.post_report(rid, "claude@x", "claude", "done", {"kind": "completed"}))
        one(lambda: cr.post_po_message(rid, "claude@x", "claude", "a word", {}))
        one(lambda: cr.post_notice(rid, "hub", "a line", {"noticeKind": "folder"}))
        one(lambda: cr.post_hub_card(rid, "hub", "a card", [{"q": "Which?", "options": ["a", "b"]}], {}))
        last = one(lambda: cr.post_message(rid, "user", "never mind"))["message"]
        self.assertTrue(one(lambda: cr.withdraw_message(rid, last["id"])))
        one(lambda: cr.patch_room(rid, title="Another"))
        one(lambda: cr.patch_room_if(rid, lambda r: True, workflow="inreview"))
        one(lambda: cr.change_room(rid, lambda r: r.update(goal="g")))
        one(lambda: cr.patch_participant(rid, "claude", {"sessionId": "s1", "ptyId": "p1"}))
        one(lambda: cr.record_interrupt(rid, "claude", "p1"))
        one(lambda: cr.record_exit(rid, "claude", {"at": 1.0, "ptyId": "p1"}))
        one(lambda: cr.clear_exits(rid))
        one(lambda: cr.mark_conversation_gone(rid, "claude", "s1"))
        one(lambda: cr.record_report(rid, "claude", "blocked", "stuck"))
        one(lambda: cr.record_answer(rid, "claude", time.time()))
        one(lambda: cr.record_seen(rid, time.time()))
        one(lambda: cr.record_dealt(rid))
        one(lambda: cr.set_status(rid, "stopped"))
        one(lambda: cr.set_task_number(rid, "proj-x", 7))
        one(lambda: cr.apply_review_allocation(rid, "claude-2", "claude", "opus", {"chosen": []}))
        one(lambda: cr.set_agents(rid, [{"identity": "claude", "agent": "claude"}]))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(one(lambda: cr.slim_room(rid, {"at": 1.0}, "pruned")))

    def test_a_room_made_and_deleted(self):
        made = chatroom.create_room("New", [{"identity": "claude", "agent": "claude"}], fields={"goal": "g"})
        self.assertEqual([(a, r) for a, r, _ in self.told], [("chat", made["id"])])
        self.assertEqual(self.told[0][2]["goal"], "g")
        self.told.clear()
        chatroom.delete_room(made["id"])
        self.assertEqual(self.told, [("chat", made["id"], None)])

    def test_a_change_that_is_none_writes_nothing(self):
        self.assertIsNone(chatroom.change_room(self.rid, lambda r: False))
        self.assertIsNone(chatroom.change_room("room-00000000", lambda r: r.update(title="x")))
        self.assertEqual(self.told, [])

    def test_each_change_of_the_points(self):
        rid, pt = self.rid, d.points
        one = lambda act: self.through(act, "points")          # noqa: E731
        room = chatroom.get_room(rid, public=False)
        ids = one(lambda: pt.take(room, "Please do the first thing.", key="k1"))[1]
        pid = ids[0]
        one(lambda: pt.answer_by_tool(rid, pid, "it is planned", "claude", plan=True, task="#1"))
        one(lambda: pt.answer_by_tool(rid, pid, "it is live", "claude"))
        one(lambda: pt.act(rid, pid, "ack"))
        one(lambda: pt.act(rid, pid, "reopen"))
        two = one(lambda: pt.take(room, "And the second: a, and b.", key="k2"))[1][0]
        self.assertTrue(one(lambda: pt.split(rid, two, ["a", "b"])))
        three = one(lambda: pt.take(room, "A third.", key="k3"))[1]
        one(lambda: pt.discard(rid, three, key="k3"))
        one(lambda: pt.answer_ask(rid, "m1", 0, {"option": "Yes", "key": "k4"}))
        one(lambda: pt.close_ask(rid, "m2", 0, "Which?"))
        self.assertTrue(one(lambda: pt.unclose_ask(rid, "m2", 0, force=True)))
        one(lambda: pt.close_ask(rid, "m2", 0, "Which?", hub_why="over"))
        one(lambda: pt.close_asks(rid, [("m3", 0, "What?")], "b1"))
        self.assertTrue(one(lambda: pt.reopen_asks(rid, [("m3", 0)], "b1", 60)))
        before = one(lambda: pt.clear_decisions(rid))
        one(lambda: pt.unclear_decisions(rid, before))

    def test_each_change_of_the_threads(self):
        rid, th = self.rid, d.threads
        one = lambda act: self.through(act, "threads")         # noqa: E731
        one(lambda: th.mark_seen(rid, "t1"))
        one(lambda: th.archive(rid, ["t1"]))
        one(lambda: th.restore(rid, ["t1"]))
        one(lambda: th.move_message(rid, "m1", "t1"))
        one(lambda: th.open_outside(rid, "issue:1", "An issue", "someone"))
        one(lambda: th.note_send(rid, "t1", "k1", [], True, "words"))
        one(lambda: th.confirmed(rid, {"k1": "m9"}))
        one(lambda: th.note_send(rid, "t1", "k2", [], False, "other words"))
        one(lambda: th.drop_send(rid, "k2"))

    def test_each_change_of_the_sends(self):
        rid, sn = self.rid, d.sends
        one = lambda act: self.through(act, "sends")           # noqa: E731
        one(lambda: sn.accept(rid, "k1", "hello"))
        one(lambda: sn.mark(rid, ["k1"], "delivered"))
        one(lambda: sn.entered(rid, ["k1"]))
        one(lambda: sn.redelivered(rid, ["k1"], "typed"))
        one(lambda: sn.mark(rid, ["k1"], "confirmed"))
        one(lambda: sn.accept(rid, "k2", "again"))
        one(lambda: sn.drop(rid, ["k2"]))

    def test_the_po_queue_and_the_cards_mark(self):
        f = d.po_messages._state_file()
        self.addCleanup(f.unlink, missing_ok=True)
        state = {"pending": [{"id": "x", "text": "é"}], "wakes": {}}
        self.assertTrue(d.po_messages._save(state))
        self.assertEqual(self.told, [("po_messages", "", state)])
        self.assertEqual(json.loads(f.read_text(encoding="utf-8")), state)
        self.told.clear()
        mark = Path(d.DASHBOARD_DIR) / d.asks.REPEATS_SINCE_NAME
        old = mark.read_bytes() if mark.exists() else None
        self.addCleanup(lambda: mark.write_bytes(old) if old is not None else mark.unlink(missing_ok=True))
        mark.unlink(missing_ok=True)
        since = d.asks.mark_repeats_since()
        self.assertEqual([t[0] for t in self.told], ["asks"])
        self.assertAlmostEqual(float(mark.read_text()), since, 3)

    def test_what_a_cleanup_deletes(self):
        p = self.dir / "sends" / f"{self.rid}.json"
        d.sends.accept(self.rid, "k1", "hello")
        self.told.clear()
        prune._tell_gone("sends", self.rid, str(p))
        self.assertEqual(self.told, [], "still there")
        p.unlink()
        prune._tell_gone("sends", self.rid, str(p))
        self.assertEqual(self.told, [("sends", self.rid, None)])


class ALaunchSavesOnlyWhatItChanged(unittest.TestCase):
    """Others save the room while its agents start (review 1 of #489)."""

    def setUp(self):
        self.h = _FakeHandler()
        self.killed, self.live = [], []
        for name, fake in (("list_sessions", lambda: [{"id": i, "alive": True, "meta": {"room": r}} for i, r in self.live]),
                           ("kill", self.killed.append)):
            p = mock.patch.object(d.ptyrun, name, fake)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(d, "_pty_alive", lambda pid: pid == "runs")
        p.start()
        self.addCleanup(p.stop)

    def room(self, **seat) -> str:
        made = chatroom.create_room("Launch", [{"identity": "claude", "agent": "claude", "role": "engineer"},
                                               {"identity": "idle", "agent": "claude", "model": "opus", "role": "engineer"},
                                               {"identity": "rev", "agent": "claude", "model": "opus", "role": "reviewer"}],
                                    fields={"launched": True, "mode": "collab", "cwd": "/x", "status": "stopped"})
        self.addCleanup(chatroom.delete_room, made["id"])
        for ident in ("claude", "idle"):
            chatroom.patch_participant(made["id"], ident, {"sessionId": f"s-{ident}", "cwd": "/x"})
        chatroom.patch_participant(made["id"], "claude", seat)
        return made["id"]

    def spawning(self, rid, meanwhile):
        """The fake start of an agent, with ``meanwhile()`` done during the first."""
        todo = [meanwhile]

        def spawn(room, part, *_a, **_k):
            if todo:
                todo.pop()()        # before the first terminal is there
            info = _FakeHandler._resume_room_agent_pty(self.h, room, part)
            self.live.append((info["ptyId"], rid))
            return info
        return spawn

    def start(self, rid, meanwhile):
        self.h._resume_room_agent_pty = self.spawning(rid, meanwhile)
        return self.h._start_or_resume_room(chatroom.get_room(rid, public=False))

    def seat(self, rid, ident) -> dict:
        return chatroom.participant(chatroom.get_room(rid, public=False), ident)

    def test_a_seat_changed_meanwhile_stays(self):
        for runs in ({"ptyId": "runs"}, {}):        # beside a running agent, or none
            with self.subTest(runs=runs):
                rid = self.room(**runs)

                def meanwhile():
                    chatroom.patch_participant(rid, "rev", {"agent": "codex", "model": "sonnet"})
                    chatroom.post_message(rid, "user", "meanwhile")
                    chatroom.patch_room(rid, workflow="inreview")
                self.start(rid, meanwhile)
                rev, idle = self.seat(rid, "rev"), self.seat(rid, "idle")
                self.assertEqual((rev["agent"], rev["model"]), ("codex", "sonnet"))
                self.assertGreater(idle["ptyId"], 100)
                room = chatroom.get_room(rid)
                self.assertEqual((room["messages"][-1]["text"], room["workflow"], room["status"]),
                                 ("meanwhile", "inreview", "active"))

    def test_a_started_seat_given_to_another_agent_fails_the_start(self):
        """Reassigned after the start read the seats, before its first terminal (review 2)."""
        for launched in (True, False):
            for other in ({"agent": "codex"}, {"identity": "idle", "agent": "claude", "model": "sonnet"}):
                with self.subTest(launched=launched, other=other):
                    self.killed.clear(), self.live.clear()
                    rid = self.room()
                    chatroom.patch_room(rid, launched=launched)

                    def reassign():
                        line = [{"identity": "claude", "agent": "claude", "role": "engineer"},
                                {"role": "engineer", **other},
                                {"identity": "rev", "agent": "claude", "model": "opus", "role": "reviewer"}]
                        ok, _room, err = d.reassign_task(rid, line)
                        self.assertTrue(ok, err)
                    spawn = self.spawning(rid, reassign)
                    self.h._resume_room_agent_pty = self.h._launch_room_agent_pty = spawn
                    with mock.patch.object(d, "apply_first_launch_allocation"), self.assertRaises(d.StartRoomError):
                        self.h._start_or_resume_room(chatroom.get_room(rid, public=False))
                    self.assertEqual(self.killed, [i for i, _r in self.live])
                    self.assertEqual(len(self.killed), 2)
                    room = chatroom.get_room(rid, public=False)
                    self.assertEqual(bool(room["launched"]), launched)
                    self.assertFalse([p for p in chatroom.agent_participants(room) if p.get("ptyId")])
                    self.assertEqual([(p["agent"], p.get("model") or "") for p in chatroom.agent_participants(room)][1],
                                     (other["agent"], other.get("model", "")))

    def test_a_conversation_marked_gone_meanwhile_stays_so(self):
        rid = self.room(ptyId="runs")
        self.start(rid, lambda: self.assertTrue(chatroom.mark_conversation_gone(rid, "idle", "s-idle")))
        self.assertTrue(self.seat(rid, "idle").get("conversationGone"))

    def test_a_task_deleted_meanwhile_fails_the_start_and_ends_its_terminals(self):
        rid = self.room()
        with self.assertRaises(d.StartRoomError):
            self.start(rid, lambda: chatroom.delete_room(rid))
        self.assertEqual(self.killed, [i for i, _r in self.live])
        self.assertEqual(len(self.killed), 2)
        self.assertIsNone(chatroom.get_room(rid))

    def adopted(self, meanwhile):
        rid = chatroom.create_room("Old", [{"identity": "claude", "agent": "claude"}])["id"]
        self.addCleanup(chatroom.delete_room, rid)
        room = chatroom.get_room(rid, public=False)
        room.update(cwd="/x", mode="solo", adopted=True)

        def spawn():
            part = chatroom.participant(room, "claude")
            part.update(sessionId="s1", cwd="/x")
            part["ptyId"] = self.spawning(rid, lambda: meanwhile(rid))(room, part)["ptyId"]
        d._adopt(room, spawn)
        return rid

    def test_an_adopted_session_is_saved(self):
        rid = self.adopted(lambda _rid: None)
        seat = self.seat(rid, "claude")
        self.assertEqual((seat["sessionId"], seat["cwd"], seat["ptyId"]), ("s1", "/x", self.live[0][0]))
        self.assertTrue(chatroom.get_room(rid)["adopted"])
        self.assertEqual(self.killed, [])

    def test_an_adopt_whose_task_is_deleted_ends_its_terminal(self):
        with self.assertRaises(d.StartRoomError):
            self.adopted(chatroom.delete_room)
        self.assertEqual(self.killed, [i for i, _r in self.live])
        self.assertEqual(len(self.killed), 1)


class TheWrite(unittest.TestCase):
    """chat_store.save by itself."""

    def setUp(self):
        self.p = Path(d.DASHBOARD_DIR) / "store-test" / "r.json"
        self.addCleanup(lambda: [f.unlink() for f in self.p.parent.glob("*")])

    def test_whole_with_its_prev_the_database_then_the_caches_then_the_counter(self):
        order = []
        with mock.patch.object(chat_store.state_db, "note", lambda *a: order.append("database")), \
                mock.patch.object(changes, "note", lambda kind, _room: order.append(kind)):
            chat_store.save("points", "r", self.p, {"a": 1}, keep_prev=True)
            chat_store.save("points", "r", self.p, {"a": "\ud800"}, keep_prev=True,
                            then=lambda text: order.append(json.loads(text)["a"]))
        self.assertEqual(order, ["database", "points", "inbox", "database", "\ud800", "points", "inbox"])
        self.assertEqual(json.loads(self.p.read_text(encoding="utf-8")), {"a": "\ud800"})
        self.assertEqual(json.loads(d.durable.prev_of(self.p).read_text(encoding="utf-8")), {"a": 1})
        self.assertEqual([f.name for f in self.p.parent.glob("*.tmp")], [])

    def test_a_write_that_fails_is_raised_and_not_told(self):
        n = changes.revision()
        with mock.patch.object(d.durable, "write_tmp", side_effect=OSError("full")), self.assertRaises(OSError):
            chat_store.save("points", "r", self.p, {}, then=lambda _t: self.fail("kept"))
        self.assertEqual(changes.revision(), n)

    def test_a_damaged_record_is_kept_under_another_name(self):
        chat_store.save("sends", "r", self.p, {"a": 1})
        chat_store.set_aside(self.p)
        self.assertFalse(self.p.exists())
        self.assertEqual(len(list(self.p.parent.glob("r.json.damaged-*"))), 1)


if __name__ == "__main__":
    unittest.main()

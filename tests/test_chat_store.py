"""#489 (P547 step 5): every save of a chat, its points, its threads, its sends,
the PO queue and the cards' mark goes through chat_store. The first half reads
the hub's code and fails for a change that goes round the store; the second
makes each kind of change and sees the store told."""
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
PARAMS = {"room", "room_full", "part", "seat"}      # what the hub calls them when it passes them on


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
    if isinstance(n, ast.IfExp):
        return _from_room(n.body, held) or _from_room(n.orelse, held)
    return False


def _loops_over_room(n, held: set) -> bool:
    if isinstance(n, ast.Call) and _name(n.func) in ("list", "sorted", "reversed", "enumerate", "zip"):
        return any(_from_room(a, held) for a in n.args)
    return _from_room(n, held)


def _names(t) -> list:
    return [t.id] if isinstance(t, ast.Name) else []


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
                if isinstance(n, ast.Assign) and _from_room(n.value, held):
                    held = held | {x for t in n.targets for x in _names(t)}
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
        dashboard._annotate_room_liveness ensemble_tools._seat_shown""",
    "the caller's copy follows what a chatroom call in the same function saves": """
        board._claim dashboard._backfill_codex_session_ids dashboard.assign_task_number
        dashboard.apply_first_launch_allocation dashboard.apply_review_allocation
        dashboard._move_off_seat ensemble_tools._note_po_from_once idle._settle_mark
        pacing.hold pacing.clear_hold pacing.cancel_hold
        seat_folders._mark seat_folders._note seat_folders.clear_mark""",
    "a start works on its own copy for as long as it takes; _save_launch saves its fields": """
        dashboard._save_launch dashboard.Handler._launch_guarded dashboard.Handler._resume_moved_off
        dashboard.Handler._start_room_now dashboard.Handler._start_or_resume_room_now
        dashboard.Handler._do_POST""",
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

        def saved(area, room_id, record, kinds=None):
            self.told.append((area, room_id, json.loads(json.dumps(record))))
            real(area, room_id, record, kinds)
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

if __name__ == "__main__":
    unittest.main()

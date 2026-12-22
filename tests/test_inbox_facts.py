"""#495 (P547 step 10): the messages the database keeps for the Inbox give
"needs you" and the open asks the answers the whole chat gives."""
import own_home  # noqa: F401  (first: this run gets its own home)
import hashlib
import inspect
import random
import re
import unittest
from pathlib import Path

import asks
import attention
import dashboard
import inbox_facts
import list_facts

chatroom = dashboard.chatroom

# A change of what inbox_facts.py keeps, or of how asks.py finds a question,
# needs another VERSION (the database works its states out again); then put
# the new source's sum here.
KNOWN = {2: "13b606fb8b0ec40d"}

TEXTS = ["", "words", "Ask: Ship it?\n- Yes\n- No", "Ask (yes/no): Go on?", "Done.\n\nAsk: Which one?\n1. A (recommended)\n2. B",
         "> Ask: quoted?\n> - Yes", "```\nAsk: in a fence?\n```", "Ask:", "Re P1: see it.\n\nAsk (open): What name?", None]


def code_sum() -> str:
    """The code alone: comments, docstrings and blank lines may change."""
    whole = Path(asks.__file__).read_text(encoding="utf-8")
    start, end = whole.index("QUESTION_MAX = "), whole.index("def answer_text(")
    text = (Path(inbox_facts.__file__).read_text(encoding="utf-8") + whole[start:end]
            + whole[whole.index("_DECISION = "):whole.index("def safety(")]
            + inspect.getsource(asks.safety) + inspect.getsource(asks.of_message) + inspect.getsource(asks.could_ask))
    text = re.sub(r'"""[\s\S]*?"""', "", text)
    text = re.sub(r"\s+#.*", "", text)
    return hashlib.sha256("".join(text.split()).encode()).hexdigest()[:16]


def msgs(n: int, seed: int) -> list:
    r = random.Random(seed)
    people = r.choice([["user", "claude", "x", "ensemble"], ["claude", "x"], ["user"] + ["claude"] * 12,
                       ["claude"] * 9 + ["x", "ensemble", "x@room-2"], ["claude"]])
    out = []
    for i in range(n):
        kind = r.choice(["chat", "chat", "human", "notice", "report", "report", "pomsg", "progress", None])
        m = {"id": f"m{i}", "ts": 1000.0 + i // 2, "from": r.choice(people), "to": r.choice(["", "all", "user", "user", "x", "User", "x@room-2", None]),
             "kind": kind, "text": r.choice(TEXTS)}
        if kind == "report":
            m["reportKind"] = r.choice(["completed", "completed", "question", "blocked", "update", "progress"])
            if r.random() < .3:
                m["reportTo"] = "room-po"
            if r.random() < .2:
                m["clears"] = True
        if kind == "notice" and r.random() < .5:
            m.update(noticeKind="rotation", rotation={"startedAt": 1.0} if r.random() < .5 else {})
        if r.random() < .2:
            m["askAudience"] = r.choice(["user", "po"])
        if r.random() < .15:
            m["rang"] = r.choice([[], ["x"]])
        elif kind == "notice":
            m["noticeKind"] = r.choice(["command", "commandOutput", "menuClosed", "restart"])
        if r.random() < .1:
            m["asks"] = [{"question": "Built by the hub?", "options": [{"label": "Yes"}, {"label": "No"}]}]
        out.append(m)
    return out


def room(messages: list, seed: int, total: int) -> dict:
    r = random.Random(seed)
    return {"id": "room-1", "status": r.choice(["active", "waiting_human"]), "mode": "collab", "updatedAt": 9.0,
            "specAt": r.choice([0, 0, 1000.0 + total / 2 - r.randint(0, 9)]),
            "participants": [{"identity": "claude", "kind": "agent", "answeredAt": r.choice([0, 0, 1000.0 + total / 2 - r.randint(0, 30)])},
                             {"identity": "x", "kind": "agent", "answeredAt": r.choice([0, 0, 1000.0 + total / 2 - r.randint(0, 30)])}, {"identity": "user", "kind": "human"}],
            "messages": messages}


def short(messages: list) -> list:
    return [messages[i] for i in inbox_facts.wanted(inbox_facts.fold(None, messages))]


class Facts(unittest.TestCase):
    def test_piece_by_piece_is_the_whole(self):
        for seed in range(60):
            all_of = msgs(60, seed)
            r, state, at = random.Random(seed), None, 0
            while at < len(all_of):
                n = r.randint(1, 9)
                state = inbox_facts.chat_facts(state, all_of[at:at + n])
                at += n
            self.assertEqual(state, inbox_facts.chat_facts(None, all_of), seed)
            self.assertEqual({k: v for k, v in state.items() if k != "inbox"}, list_facts.fold(None, all_of))

    def test_a_fold_leaves_the_state_before_it(self):
        a = inbox_facts.fold(None, msgs(9, 1))
        before = repr(a)
        inbox_facts.fold(a, msgs(30, 2))
        self.assertEqual(repr(a), before)

    def test_no_message_and_lines_that_are_none(self):
        self.assertEqual(inbox_facts.chat_facts(None, [])["inbox"]["n"], 0)
        self.assertEqual(inbox_facts.fold(None, ["odd", None, {"from": "user", "text": "x"}])["last"], 2)

    def test_a_long_chat_keeps_few(self):
        long = [{"id": f"m{i}", "ts": 1.0 * i, "from": ("claude", "ensemble", "x@room-2")[i % 3], "to": ("user", "x@room-2")[i % 2],
                 "text": "words"} for i in range(3000)]
        self.assertLess(len(short(long)), 6)

    def test_agents_who_take_turns_keep_few(self):
        for who, to in ((("claude", "x"), ("x", "claude")), (("claude", "x"), ("all", "all")),
                        (("claude", "x", "claude", "y"), ("x", "claude", "user", "claude", "")),
                        (("claude", "x", "y"), ("x@room-2", "all"))):
            sizes = []
            for n in (400, 4000):
                long = [{"id": f"m{i}", "ts": 1.0 * i, "from": who[i % len(who)], "to": to[i % len(to)], "text": "words"}
                        for i in range(n)]
                state = inbox_facts.fold(None, long)
                sizes.append(len(state["tail"]))
            self.assertEqual(sizes[0], sizes[1], (who, to))
            self.assertLess(sizes[1], 20, (who, to))

    def test_the_short_list_gives_the_same_answers(self):
        shorter = asked = opened = checked = 0
        for seed in range(4000):
            whole = msgs(random.Random(seed).choice([3, 40, 90]), seed)
            some = short(whole)
            shorter += len(some) < len(whole)
            a, b = room(whole, seed, len(whole)), room(some, seed, len(whole))
            for po, is_po in (("", False), ("room-po", False), ("", True)):
                want = attention._summarize(a, po, is_po)
                self.assertEqual(want, attention._summarize(b, po, is_po), (seed, po, is_po))
                opened += bool(want["openToHuman"])
                checked += bool(want["reportToCheck"])
            for has_po in (False, True):
                want = asks.message_asks(a, has_po)
                self.assertEqual(want, asks.message_asks(b, has_po), (seed, has_po))
                asked += bool(want)
        # The chats did ask something: the test sees what it is about.
        self.assertGreater(min(shorter, asked, opened, checked), 100, (shorter, asked, opened, checked))

    def test_chats_of_agents_alone_give_the_same_answers(self):
        shorter = 0
        for seed in range(4000):
            r = random.Random(seed)
            n = r.choice([4, 8, 15, 40])
            whole = msgs(n, seed)
            for m in whole:
                m["from"] = r.choice(["claude", "x"] if seed % 2 else ["claude", "x", "y"])
                m["to"] = r.choice(["x", "claude", "x@room-2", "user", "all"])
                if m["kind"] != "report" and r.random() < .8:
                    m["kind"], m["text"] = "chat", "words"
                if r.random() < .05:
                    m["ts"] = r.choice([None, 1000.0])
            some = short(whole)
            shorter += len(some) < n
            a, b = room(whole, seed, n), room(some, seed, n)
            for one in (a, b):
                when = random.Random(seed)
                one["participants"].append({"identity": "y", "kind": "agent"})
                one["specAt"] = when.choice([0, 0, 1000.0 + when.random() * n / 2])
                for p in one["participants"]:
                    p["answeredAt"] = when.choice([0, 1000.0 + when.random() * n / 2])
            for po, is_po in (("", False), ("room-po", False), ("", True)):
                self.assertEqual(attention._summarize(a, po, is_po), attention._summarize(b, po, is_po), (seed, po, is_po))
        self.assertGreater(shorter, 1000)

    def test_another_code_has_another_version(self):
        self.assertEqual(KNOWN.get(inbox_facts.VERSION), code_sum(),
                         "inbox_facts.py, or how asks.py finds a question, changed: raise inbox_facts.VERSION, then write the sum")


if __name__ == "__main__":
    unittest.main()

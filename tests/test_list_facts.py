"""#494 (P547 step 9): what the lists say from a chat's messages, worked
forward by the database's writer and all at once by the files' way."""
import own_home  # noqa: F401  (first: this run gets its own home)
import hashlib
import random
import re
import unittest
from pathlib import Path

import chatroom
import list_facts

# A change of list_facts.py's code needs another VERSION (the database works
# its states out again) and CARDS_VERSION (the finished tasks' cards are made
# again); then put the new source's sum here.
KNOWN = {(1, 2): "7a74e378ca739493"}


def code_sum() -> str:
    """The code alone: comments, docstrings and blank lines may change."""
    text = Path(list_facts.__file__).read_text(encoding="utf-8")
    text = re.sub(r'"""[\s\S]*?"""', "", text)
    text = re.sub(r"\s+#.*", "", text)
    return hashlib.sha256("".join(text.split()).encode()).hexdigest()[:16]


def msgs(n: int, seed: int) -> list:
    r = random.Random(seed)
    out = []
    for i in range(n):
        m = {"id": f"m{i}", "ts": r.choice([1000.0 + i, None, "x", str(1000 + i)]),
             "from": r.choice(["user", "claude", "ensemble"]),
             "kind": r.choice(["chat", "human", "notice", "pomsg", "progress", None]),
             "text": r.choice(["", "  ", "words", "x" * 5000, "line\n" * 1500, "[point P1]\nyes", None, 7])}
        if r.random() < .2:
            m[r.choice(["rotation", "divider", "progress"])] = True
        out.append(r.choice([m, m, m, "odd", None]) if r.random() < .1 else m)
    return out


class Facts(unittest.TestCase):
    def test_piece_by_piece_is_the_whole(self):
        for seed in range(60):
            all_of = msgs(40, seed)
            state, at = None, 0
            r = random.Random(seed)
            while at < len(all_of):
                n = r.randint(1, 9)
                state = list_facts.fold(state, all_of[at:at + n])
                at += n
            self.assertEqual(state, list_facts.fold(None, all_of), seed)

    def test_a_fold_leaves_the_state_before_it(self):
        a = list_facts.fold(None, [{"text": "a", "from": "user", "ts": 1}])
        b = dict(a)
        list_facts.fold(a, [{"text": "b", "from": "claude", "ts": 2}])
        self.assertEqual(a, b)

    def test_another_code_has_another_version(self):
        self.assertEqual(KNOWN.get((list_facts.VERSION, chatroom.CARDS_VERSION)), code_sum(),
                         "list_facts.py changed: raise its VERSION and chatroom.CARDS_VERSION, then write the sum")


if __name__ == "__main__":
    unittest.main()

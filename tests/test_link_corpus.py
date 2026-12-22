"""#450: the corpus tool's regression assertion (tools/link_corpus.py
wrong_file). A link whose written path is a file or folder that is there
opens that very file, in every way an agent writes one; a link that opens
another file, or none, is caught.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import sys
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import dashboard  # noqa: E402
import link_corpus  # noqa: E402
from test_links_open import HomeOutsideTheRoot  # noqa: E402


class AnExistingFileOpensItself(HomeOutsideTheRoot):
    NAMES = ["plain.md", "what?.md", "R&D/plan.md", "plan (1).md", "plan_(1).md", "it's here.md",
             "réunion/café.md", "🎉 party.md", "a \"quoted\" name.md", "My Docs/Screen layout.md"]

    def setUp(self):
        super().setUp()
        p = mock.patch.object(dashboard, "_file_ref_places",
                              lambda room, cwd: ([str(self.home)], [str(self.home)]))
        p.start()
        self.addCleanup(p.stop)
        self.files = []
        for n in self.NAMES:
            f = self.home / "Documents" / n
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("# x\nline 2\n", encoding="utf-8")
            self.files.append(f)
        self.files.append(self.doc)                      # in a "#2 …" folder

    def forms(self, f: Path) -> list[str]:
        s = str(f)
        out = [f"[n]({s})" if " " not in s and "(" not in s else f"[n](<{s}>)",
               f"[n]({quote(s)})", f"[n]({s}:2)" if " " not in s and "(" not in s else f"[n](<{s}:2>)",
               f"`{s}`"]
        if " " not in s:
            out.append(f"Wrote {s} today")
        return out

    def test_every_form_opens_the_file_written(self):
        checked = 0
        for f in self.files:
            for text in self.forms(f):
                with self.subTest(text=text):
                    links = dashboard.link_review(text, "r1")["links"]
                    md = text.startswith("[")
                    if md:
                        self.assertTrue(links, "drawn as a link")
                    self.assertEqual(link_corpus.wrong_file(links), [])
                    # what the page draws: a Markdown link always; a code span or a
                    # bare path cut at a "(", "?" or '"' in the name is plain text (a
                    # known limit), never a link to another file
                    for lk in [x for x in links if md or x["hard"] or x["status"] == "ok"]:
                        self.assertEqual(lk["status"], "ok")
                        self.assertTrue(Path(lk["opens"]).samefile(f))
                    checked += 1
        self.assertGreater(checked, 40)

    def test_a_folder_opens_itself(self):
        d = self.home / "Documents" / "R&D"
        links = dashboard.link_review(f"[d]({d}/)", "r1")["links"]
        self.assertEqual(link_corpus.wrong_file(links), [])
        self.assertTrue(Path(links[0]["opens"]).samefile(d))

    def test_a_link_to_a_file_there_that_opens_another_or_none_is_caught(self):
        f = str(self.files[0])
        other = str(self.files[1])
        self.assertEqual(len(link_corpus.wrong_file([{"path": f, "status": "fixed", "opens": other, "why": "",
                                                       "hard": True}])), 1)
        self.assertEqual(len(link_corpus.wrong_file([{"path": f, "status": "ok", "why": "", "hard": False}])), 1)
        self.assertEqual(link_corpus.wrong_file([{"path": f + ".gone", "status": "broken", "why": ""}]), [])
        import socket
        sock = Path(self.tmp.name) / "s.sock"
        srv = socket.socket(socket.AF_UNIX)
        self.addCleanup(srv.close)
        srv.bind(str(sock))
        self.assertEqual(link_corpus.wrong_file([{"path": str(sock), "status": "unchecked", "why": "",
                                                  "hard": True}]), [], "a socket is no file to open")
        hard = {"path": f, "status": "broken", "why": "x", "hard": True}
        self.assertEqual(len(link_corpus.wrong_file([hard])), 1)


if __name__ == "__main__":
    unittest.main()

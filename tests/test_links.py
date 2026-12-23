"""Links and clickable things in the dashboard pages.

index.html, session.html and fileview.html are used from the hub machine and
from other computers on the tailnet. These checks are cheap and need no hub:

* the link code the three pages share is word for word the same in all three;
* what that code makes of an agent's text never links to a loopback address or
  a file:// URL, which a browser on another computer cannot open, and the hard
  cases (a space in a Windows path, a full stop after a URL, a line number, a
  task id) come out as links that open;
* no markup or script hard-codes a loopback or file:// link;
* every element the stylesheet styles as clickable (cursor: pointer) is wired
  to something in the page's script.

The linkify checks run the shared block in Node and are skipped without it.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import html
import os
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
PAGES = {n: (ROOT / n).read_text(encoding="utf-8") for n in ("index.html", "session.html", "fileview.html")}
SELBAR_STUB = "const SelBar = { mount: () => ({ hide() {}, shown: () => false }) };  // static/selbar.js, which the page loads\n"
BEGIN = "// ---- Links in rendered text: begin shared block"
END = "// ---- Links in rendered text: end shared block"

LOOPBACK_OR_FILE = re.compile(r"^(?:https?://(?:127\.\d+\.\d+\.\d+|localhost|\[::1\])(?:[:/]|$)|file:)", re.I)


def shared_block(src: str) -> str:
    i = src.index(BEGIN)
    j = src.index("\n", src.index(END, i)) + 1
    return src[i:j].replace("\r\n", "\n")


def hrefs(html: str) -> list[str]:
    return [h.replace("&amp;", "&") for h in re.findall(r'href="([^"]*)"', html)]


def viewer_path(href: str) -> tuple[str, str]:
    """The path= and line= of a /fileview link."""
    q = parse_qs(urlparse(href).query)
    return q.get("path", [""])[0], q.get("line", [""])[0]


class SharedBlock(unittest.TestCase):
    def test_the_three_copies_match(self):
        blocks = {n: shared_block(s) for n, s in PAGES.items()}
        self.assertEqual(blocks["session.html"], blocks["index.html"], "session.html's link block drifted")
        self.assertEqual(blocks["fileview.html"], blocks["index.html"], "fileview.html's link block drifted")


NODE = shutil.which("node")

JS = r"""
globalThis.location = new URL(process.argv[1]);
const esc = s => (s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fileHref = (p, line) => '/fileview?path=' + encodeURIComponent(p) + (line ? '&line=' + line : '');
%s
// The hub's machine is "hub" on its tailnet, served at https://hub.example-tailnet.ts.net, as /api/config says (P358).
HUB_ORIGINS = {seen: ['hub.example-tailnet.ts.net:443'], names: ['hub']};
const render = t => {
  if (t.length > 1 && t.startsWith('`') && t.endsWith('`')) return codeSpanHtml(t.slice(1, -1));
  const keep = [];
  return unlinkify(linkify(esc(t), keep), keep);
};
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
console.log(JSON.stringify(Object.fromEntries(cases.map(c => [c, render(c)]))));
"""

CASES = [
    "Open http://127.0.0.1:8765/fileview?path=C%3A%5Cx.md now",
    "the hub is at http://localhost:8765/ today",
    "`http://127.0.0.1:8765/session?id=room-35d21def`",
    "dev server http://127.0.0.1:8797/ is up",
    "`http://127.0.0.1:8797/`",
    "see [plan](file:///D:/work/plan.md)",
    "see file:///D:/work/plan.md",
    "Docs at https://example.com/a/b.",
    "(see https://example.com/x)",
    "Wrote D:\\work\\Ensemble Dashboard\\task\\LINKS-REVIEW.md for you",
    "`dashboard.py:4620`",
    "and index.html:88 too",
    "Task room-35d21def is done",
    "open [the viewer](/fileview?path=C%3A%5Cx.md)",
    "see [below](#setup)",
    "`D:\\work\\Ensemble Dashboard\\task\\`",
    "[the preview](http://127.0.0.1:8797/)",
    # 17-: the review's adversarial cases
    "Wrote D:\\work\\Ensemble Dashboard\\My File.md today",
    "C:\\foo is copied to docs\\readme.md",
    "see D:\\work\\a&b\\x.md",
    "[paren](https://en.wikipedia.org/wiki/Foo_(bar))",
    "x \ue0020\ue003 y",
    "see https://a.example/ then \ue0020\ue003",
    "D:\\work\\New folder\\notes.md is there",
    "Saved to C:\\temp\\a.md and C:\\temp\\b.md",
    "[doc](D:\\work\\Ensemble Dashboard\\a (1).md)",
    # 26-: review 2 — names with little words in them, and prose after a drive
    "D:\\work\\Terms and Conditions.md",
    "C:\\Books\\War of the Worlds.md is here",
    "Meme: C:\\x\\This is Fine.md",
    "C:\\foo please check docs\\readme.md",
    "C:\\x\\my notes.md here",
    "C:\\Foo is copied To the docs\\readme.md",
    "Use C:\\temp for scratch and docs\\b.md for notes",
    # 33-: P64 — a relative path with a space, only where it stands alone.
    "`Documents/Screen layout.md`",
    "`Documents/Screen layout/compare.html`",
    "Documents/Screen layout.md",
    # 36-: review 1 — this project's own "#NNN Title.md" document names, and
    # a command whose last word is a relative path must stay plain code.
    "`Documents/#118 Relative Documents paths with spaces open as links.md`",
    "`py tests/test_links.py`",
    "`git add Documents/x.md`",
    # 39-: P70 - a Markdown link target is percent-encoded like a URL.
    "[Final report](D:/work/Documents/%23114%20Market-data%20manager.md)",
    "[notes](D:/w/a%20b/c.md)",
    "[bad](C:/x/100%zz.md)",
    # 42-: #199's link audit - what is no file name stays text, a GitHub line anchor is the line.
    "[x](src/X.java#L887)",
    "`src/x.java#L10-L20`",
    "ratio 0.45/0.53 now",
    "`0.45/0.53`",
    "`--foo.txt`",
    "`~/.claude/projects/*/<sid>.jsonl`",
    "`merge_check.py index.html`",
    # 49-: #235 - a link to a chat message or card, written with any host, opens it in place.
    "[auto or copilot](http://127.0.0.1:8765/session?room=room-c30a8711&msg=3dca91a0-049b-452c-b2b0-373179c5372c:67&part=ask:1)",
    "see http://localhost:8765/session?room=room-c30a8711&msg=26e81eed-f553-491c-b2ad-f63fe5311680:67 now",
    "[the task message](https://hub.example-tailnet.ts.net/session?room=room-75a3668e&msg=8e267f5e008c)",
    "[relative](/session?room=room-75a3668e&msg=abc:3&part=ask:0)",
    "[no scheme](localhost:8765/session?room=room-75a3668e&msg=abc:3)",
    "[another hub](http://127.0.0.1:8797/session?room=room-75a3668e&msg=abc:3)",
    "`http://127.0.0.1:8765/session?room=room-75a3668e&msg=abc:3`",
    "[a thread](http://127.0.0.1:8765/session?id=room-75a3668e&thread=t-1)",
]


@unittest.skipUnless(NODE, "node is not installed")
class GeneratedLinks(unittest.TestCase):
    def render(self, location: str) -> dict[str, str]:
        prog = JS % shared_block(PAGES["index.html"])
        out = subprocess.run([NODE, "-e", prog, location], input=json.dumps(CASES), capture_output=True,
                             text=True, encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_from_another_computer(self):
        r = self.render("http://hub-host:8765/")
        for text, html in r.items():
            for h in hrefs(html):
                self.assertIsNone(LOOPBACK_OR_FILE.match(h), f"{text!r} links to {h}")
        # A file view at the hub's loopback address is the file's link on this origin, by its name (#296).
        self.assertEqual(hrefs(r[CASES[0]]), ["/fileview?path=C%3A%5Cx.md"])
        self.assertIn(">x.md</a>", r[CASES[0]])
        self.assertEqual(hrefs(r[CASES[1]]), ["http://hub-host:8765/"])
        # A chat's own link, whatever host it names, is its task's link (#235).
        self.assertEqual(hrefs(r[CASES[2]]), ["/?task=room-35d21def"])
        for c in (CASES[3], CASES[4], CASES[16]):          # another port on the hub: said, not linked
            self.assertEqual(hrefs(r[c]), [], c)
            self.assertIn("only on the hub machine", r[c])
        for c in (CASES[5], CASES[6]):
            self.assertEqual(viewer_path(hrefs(r[c])[0])[0], "D:/work/plan.md", c)
        self.assertEqual(hrefs(r[CASES[7]]), ["https://example.com/a/b"])
        self.assertEqual(hrefs(r[CASES[8]]), ["https://example.com/x"])
        self.assertEqual(viewer_path(hrefs(r[CASES[9]])[0])[0],
                         "D:\\work\\Ensemble Dashboard\\task\\LINKS-REVIEW.md")
        self.assertEqual(viewer_path(hrefs(r[CASES[10]])[0]), ("dashboard.py", "4620"))
        self.assertEqual(viewer_path(hrefs(r[CASES[11]])[0]), ("index.html", "88"))
        self.assertEqual(hrefs(r[CASES[12]]), ["/?task=room-35d21def"])
        self.assertIn('data-task="room-35d21def"', r[CASES[12]])
        self.assertEqual(hrefs(r[CASES[13]]), ["/fileview?path=C%3A%5Cx.md"])
        self.assertEqual(hrefs(r[CASES[14]]), ["#setup"])
        self.assertNotIn("_blank", r[CASES[14]], "an in-page anchor must not open a new tab")
        self.assertEqual(viewer_path(hrefs(r[CASES[15]])[0])[0], "D:\\work\\Ensemble Dashboard\\task\\")

    def test_markdown_link_target_is_percent_decoded(self):
        r = self.render("http://hub-host:8765/")
        self.assertEqual(viewer_path(hrefs(r[CASES[39]])[0])[0],
                         "D:/work/Documents/#114 Market-data manager.md")
        self.assertEqual(viewer_path(hrefs(r[CASES[40]])[0])[0], "D:/w/a b/c.md")
        self.assertEqual(viewer_path(hrefs(r[CASES[41]])[0])[0], "C:/x/100%zz.md")

    def test_what_the_link_audit_found(self):
        r = self.render("http://hub-host:8765/")
        self.assertEqual(viewer_path(hrefs(r[CASES[42]])[0]), ("src/X.java", "887"))
        self.assertEqual(viewer_path(hrefs(r[CASES[43]])[0]), ("src/x.java", "10"))
        for c in CASES[44:49]:
            self.assertEqual(hrefs(r[c]), [], c)

    def test_paths_and_markers_in_running_text(self):
        r = self.render("http://hub-host:8765/")
        paths = lambda c: [viewer_path(h)[0] for h in hrefs(r[c])]
        # Spaces in the file name as well as the folders.
        self.assertEqual(paths(CASES[17]), ["D:\\work\\Ensemble Dashboard\\My File.md"])
        self.assertEqual(paths(CASES[23]), ["D:\\work\\New folder\\notes.md"])
        self.assertEqual(paths(CASES[24]), ["C:\\temp\\a.md", "C:\\temp\\b.md"])
        # Names with little words in them, linked whole.
        self.assertEqual(paths(CASES[26]), ["D:\\work\\Terms and Conditions.md"])
        self.assertEqual(paths(CASES[27]), ["C:\\Books\\War of the Worlds.md"])
        self.assertEqual(paths(CASES[28]), ["C:\\x\\This is Fine.md"])
        # A sentence after a drive is not a path, and no piece of it is linked
        # on its own either: "notes.md" or "docs\readme.md" alone would open
        # some other file.
        for c in (CASES[18], CASES[29], CASES[30], CASES[31], CASES[32]):
            self.assertEqual(hrefs(r[c]), [], c)
            self.assertEqual(r[c], c.replace("&", "&amp;"), c)
        # An & in a path, which arrives escaped.
        self.assertEqual(paths(CASES[19]), ["D:\\work\\a&b\\x.md"])
        # Brackets in a markdown target, a URL's and a path's.
        self.assertEqual(hrefs(r[CASES[20]]), ["https://en.wikipedia.org/wiki/Foo_(bar)"])
        self.assertTrue(r[CASES[20]].endswith(">paren</a>"), r[CASES[20]])
        self.assertEqual(paths(CASES[25]), ["D:\\work\\Ensemble Dashboard\\a (1).md"])
        # The text's own marker characters come back as they were, and never
        # stand in for a link.
        self.assertEqual(r[CASES[21]], CASES[21])
        self.assertEqual(hrefs(r[CASES[22]]), ["https://a.example/"])
        self.assertTrue(r[CASES[22]].endswith(" then \ue0020\ue003"), r[CASES[22]])

    def test_code_span_paths_may_have_a_space(self):
        # P64: a code span stands alone, so a relative path there may hold a
        # single space in a folder or file name.
        r = self.render("http://hub-host:8765/")
        self.assertEqual(viewer_path(hrefs(r[CASES[33]])[0])[0], "Documents/Screen layout.md")
        self.assertEqual(viewer_path(hrefs(r[CASES[34]])[0])[0], "Documents/Screen layout/compare.html")
        # #433: running text links the whole spaced relative path as one, as
        # a soft link (plain text until the hub says the file is there).
        paths = [viewer_path(h)[0] for h in hrefs(r[CASES[35]])]
        self.assertEqual(paths, ["Documents/Screen layout.md"])
        self.assertIn('class="file-link file-soft" tabindex="-1"', r[CASES[35]])
        # The forms linked before stay ordinary links.
        self.assertNotIn("file-soft", r[CASES[33]])
        # This project's own "#NNN Title.md" document names link too.
        self.assertEqual(viewer_path(hrefs(r[CASES[36]])[0])[0],
                         "Documents/#118 Relative Documents paths with spaces open as links.md")
        # A command whose last word is a relative path is not swept in as one
        # long, dead file link: the folder before the first separator never
        # has a space, so "py tests", "git add Documents" never start a path.
        for c in (CASES[37], CASES[38]):
            self.assertEqual(hrefs(r[c]), [], c)
            self.assertEqual(r[c], f'<code class="ic">{c[1:-1]}</code>', c)

    def test_message_links_open_in_place(self):
        # #235: one link, never a window of its own or a file view, whatever
        # address the agent wrote it with; Ctrl-click opens it from this origin.
        for loc in ("http://hub-host:8765/", "http://127.0.0.1:8765/", "http://localhost:8765/"):
            r = self.render(loc)
            for c, room, msg, part in [(49, "room-c30a8711", "3dca91a0-049b-452c-b2b0-373179c5372c:67", "ask:1"),
                                       (50, "room-c30a8711", "26e81eed-f553-491c-b2ad-f63fe5311680:67", ""),
                                       (51, "room-75a3668e", "8e267f5e008c", ""),
                                       (52, "room-75a3668e", "abc:3", "ask:0"),
                                       (53, "room-75a3668e", "abc:3", ""),
                                       (55, "room-75a3668e", "abc:3", "")]:
                html = r[CASES[c]]
                want = f"/session?room={room}&amp;msg={msg}" + (f"&amp;part={part}" if part else "")
                self.assertEqual(html.count("<a "), 1, (loc, c, html))
                self.assertIn(f'href="{want}"', html, (loc, c))
                self.assertIn('class="msg-link' + (' card-jump"' if part.startswith("ask:") else '"'), html, (loc, c))
                self.assertIn(f'data-ref-msg="{msg}"', html, (loc, c))
                self.assertNotIn("_blank", html, (loc, c))
                self.assertNotIn("file-link", html, (loc, c))
                self.assertNotIn("fileview", html, (loc, c))
            # A loopback address on another port is another hub's: not taken for this one's.
            self.assertNotIn("msg-link", r[CASES[54]], loc)
            # A thread's link keeps its thread.
            self.assertNotIn("msg-link", r[CASES[56]], loc)
            self.assertNotIn("task-link", r[CASES[56]], loc)
            self.assertIn("thread=t-1", r[CASES[56]], loc)

    def test_on_the_hub_machine(self):
        r = self.render("http://127.0.0.1:8765/")
        self.assertEqual(hrefs(r[CASES[0]]), ["/fileview?path=C%3A%5Cx.md"])
        # Another loopback port does open here, on the machine it runs on.
        self.assertEqual(hrefs(r[CASES[3]]), ["http://127.0.0.1:8797/"])
        for text, html in r.items():
            for h in hrefs(html):
                self.assertFalse(h.lower().startswith("file:"), f"{text!r} links to {h}")


LINEAR_JS = r"""
globalThis.location = new URL('http://hub-host:8765/');
const esc = s => (s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fileHref = (p, line) => '/fileview?path=' + encodeURIComponent(p) + (line ? '&line=' + line : '');
%s
const render = t => { const keep = []; return unlinkify(linkify(esc(t), keep), keep); };
const { shapes, cases } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const ms = {};
for (const [unit, n] of shapes) {
  // Built here: a 50,000-character line would bloat the JSON on stdin.
  const text = unit.repeat(n);
  const t0 = Date.now();
  render(text);
  ms[unit] = Date.now() - t0;
}
console.log(JSON.stringify({ ms, out: Object.fromEntries(cases.map(c => [c, render(c)])) }));
"""

# 50,000 characters of openers that never close. The expression is tried from
# every character, so any part of it that scans on past the next opener makes
# the whole line quadratic: before this test "[" took 0.9 to 1.8 s and "(/"
# 2.5 s, on every render of a chat bubble or a Markdown file.
LINEAR_SHAPES = ["[", "[a", " [", "[a](b ", "(/", "(~/", "_a/", "_/", "*(/", "a_/", "&(/",
                 "(C:\\a", "_\\\\a", " C:\\a b", "x(y/", "._a/", "room-", " http://",
                 # #433: names with spaces, folders.
                 "/A b", " /A b", "/A b/", " a/", " A/", " Documents/#1 A b", " /a/a", "/a", " ~/a",
                 " C:\\a\\", "A b c/", " .a/#1 A B C"]


# #433: what each form a place may be written in renders as: (path, soft)
# for each file link, soft when it reads as text until the hub has the place.
SOFT_CASES = {
    "see Documents/#433 Clickable links.md now": [("Documents/#433 Clickable links.md", True)],
    "/home/sam/Projects/Ensemble Dashboard/Documents/#433 Clickable links.md":
        [("/home/sam/Projects/Ensemble Dashboard/Documents/#433 Clickable links.md", True)],
    "the folder /home/sam/dev.": [("/home/sam/dev", True)],
    "open docs/ next": [("docs/", True)],
    "Documents/Plans is there": [("Documents/Plans is there", True, ["Documents/Plans is", "Documents/Plans"])],
    "and/or 1/2 w/o e.g. 0.45/0.53": [],
    "C:\\Users\\sam\\Projects here": [("C:\\Users\\sam\\Projects here", True, ["C:\\Users\\sam\\Projects"])],
    "~/notes is mine": [("~/notes", True)],
    "/code-review ultra, /api": [],
    "report.docx and data.xlsx": [("report.docx", True), ("data.xlsx", True)],
    "`/home/sam/Projects/Ensemble Dashboard`": [("/home/sam/Projects/Ensemble Dashboard", True)],
    "`#433 Clickable links.md`": [("#433 Clickable links.md", True)],
    "`git add Documents/x.md`": [],
    "`--out.txt`": [],
    # A spaced or bare relative Markdown target is not known to be a file: soft until the hub finds it.
    "[the plan](#433 Clickable links.md)": [("#433 Clickable links.md", True)],
    "[the plan](Documents/#433 Clickable links.md)": [("Documents/#433 Clickable links.md", True)],
    "[the plan](<Documents/#433 Clickable links.md>)": [("Documents/#433 Clickable links.md", True)],
    "[folder](/home/sam/Projects/Ensemble Dashboard/Documents)": [("/home/sam/Projects/Ensemble Dashboard/Documents", True)],
    "[folder](Documents/Plans)": [("Documents/Plans", True)],
    # A link with a capitalised word before it also asks for the longer reading (static/filelinks.js
    # grows the link to the longest one the hub has; none found, it stays as drawn).
    "docs/a.md and Then b.md": [("docs/a.md", False), ("b.md", False, ["Then b.md"])],
    "See docs/a.md": [("docs/a.md", False, ["See docs/a.md"])],
    "see My Folder/notes/ now": [("Folder/notes/", True, ["My Folder/notes/"])],
    "#433 Clickable links.md": [("links.md", False, ["#433 Clickable links.md", "Clickable links.md"])],
    "see Screen layout.png": [("layout.png", False, ["Screen layout.png"])],
    "see /home/me/notes.md": [("/home/me/notes.md", False)],
    "C:\\Work\\#9 Plan.md": [("C:\\Work\\#9 Plan.md", True)],
    "D:\\work\\New folder\\notes.md": [("D:\\work\\New folder\\notes.md", False)],
    "Notes/Q3 Plan Final Draft v2.md": [("Notes/Q3 Plan Final Draft", True, ["Notes/Q3 Plan Final", "Notes/Q3 Plan", "Notes/Q3"]),
                                       ("v2.md", False)],
    # A folder with spaces in its names, in all three path styles, with and without a separator after it.
    "/home/sam/Ensemble Dashboard/Documents/": [("/home/sam/Ensemble Dashboard/Documents/", True)],
    "in /home/sam/Ensemble Dashboard/Documents now": [("/home/sam/Ensemble Dashboard/Documents now", True,
                                                       ["/home/sam/Ensemble Dashboard/Documents"])],
    "Documents/#430 Plans/ is it": [("Documents/#430 Plans/", True)],
    "Documents/#430 Plans are ready.": [("Documents/#430 Plans are ready", True,
                                         ["Documents/#430 Plans are", "Documents/#430 Plans", "Documents/#430"])],
    "C:\\Users\\sam\\My Folder\\ x": [("C:\\Users\\sam\\My Folder\\", True)],
    "C:\\Users\\sam\\My Folder": [("C:\\Users\\sam\\My Folder", True, ["C:\\Users\\sam\\My"])],
    "py tests/test_links.py": [("tests/test_links.py", False)],
}
FILE_A_RE = re.compile(r'<a href="([^"]*)"[^>]*class="file-link( file-soft)?"')
# A soft folder whose last name has spaces carries its shorter readings, longest first
# (static/filelinks.js tries the next one while the hub knows none of the longer).
ALTS_A_RE = re.compile(r'<a href="[^"]*"(?: data-alts="([^"]*)")?[^>]*class="file-link')


@unittest.skipUnless(NODE, "node is not installed")
class SoftLinks(unittest.TestCase):
    def test_each_form_of_a_place(self):
        prog = JS % shared_block(PAGES["index.html"])
        out = subprocess.run([NODE, "-e", prog, "http://hub-host:8765/"], input=json.dumps(list(SOFT_CASES)),
                             capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        for text, want in SOFT_CASES.items():
            alts = [[p for p, *_ in json.loads(html.unescape(a))] if a else [] for a in ALTS_A_RE.findall(r[text])]
            got = [(viewer_path(h.replace("&amp;", "&"))[0], bool(soft), al)
                   for (h, soft), al in zip(FILE_A_RE.findall(r[text]), alts)]
            self.assertEqual(got, [(w + ([],))[:3] for w in want], f"{text!r} -> {r[text]}")
        # A folder's full stop stays the sentence's; an anchor stays an anchor.
        self.assertTrue(r["the folder /home/sam/dev."].endswith("</a>."))
        self.assertTrue(r["the folder /home/sam/dev."].count('tabindex="-1"') == 1)


@unittest.skipUnless(NODE, "node is not installed")
class FlagsAreNoPaths(unittest.TestCase):
    """#456 (PO 2): text that starts with a dash is a flag, never a file name,
    in a code span or bare in running text, in all three pages; a path that
    starts with ./ (or has a dash inside a name) still links."""
    PLAIN = ["`-Dsandbox.archive/-Dsandbox.day`", "`-foo/bar.txt`", "-foo/bar.txt", "see -foo/bar.txt here"]
    LINKED = {"`./foo/bar.txt`": "./foo/bar.txt", "see ./foo/bar.txt here": "./foo/bar.txt",
              "`foo/-bar.txt`": "foo/-bar.txt"}

    def test_a_leading_dash_is_plain_text_in_all_three_pages(self):
        cases = self.PLAIN + list(self.LINKED)
        for name, src in PAGES.items():
            with self.subTest(page=name):
                out = subprocess.run([NODE, "-e", JS % shared_block(src), "http://hub-host:8765/"],
                                     input=json.dumps(cases), capture_output=True, text=True,
                                     encoding="utf-8", timeout=60)
                self.assertEqual(out.returncode, 0, out.stderr)
                r = json.loads(out.stdout)
                for c in self.PLAIN:
                    self.assertEqual(hrefs(r[c]), [], f"{name}: {c!r} -> {r[c]}")
                    self.assertNotIn("file-link", r[c], f"{name}: {c!r}")
                self.assertEqual(r["`-Dsandbox.archive/-Dsandbox.day`"],
                                 '<code class="ic">-Dsandbox.archive/-Dsandbox.day</code>', name)
                for c, want in self.LINKED.items():
                    self.assertEqual([viewer_path(h)[0] for h in hrefs(r[c])], [want], f"{name}: {c!r} -> {r[c]}")


class SoftLinkStyle(unittest.TestCase):
    def test_each_page_styles_a_soft_link_as_text(self):
        # In the page's own <style>: a rule after </html> is never applied.
        for name, src in PAGES.items():
            with self.subTest(page=name):
                css, _ = styles_and_scripts(src)
                self.assertRegex(css, r"a\.file-link\.file-soft:not\(\.file-found\) \{[^}]*pointer-events:none")
                self.assertEqual(src.rstrip()[-7:], "</html>")


@unittest.skipUnless(NODE, "node is not installed")
class LinearLinks(unittest.TestCase):
    def test_a_long_line_of_openers_is_linear_in_all_three_pages(self):
        cases = ["see (/home/me/notes.md) and (docs/a.md)", "b.py_x.md: done", "[a [b](https://example.com/b)"]
        for name, src in PAGES.items():
            with self.subTest(page=name):
                shapes = [[u, 50_000 // len(u)] for u in LINEAR_SHAPES]
                with tempfile.TemporaryDirectory() as tmp:
                    script = Path(tmp) / "linear.cjs"
                    script.write_text(LINEAR_JS % shared_block(src), encoding="utf-8")
                    proc = subprocess.run([NODE, str(script)], input=json.dumps({"shapes": shapes, "cases": cases}),
                                          capture_output=True, text=True, encoding="utf-8", timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                r = json.loads(proc.stdout)
                for unit, ms in r["ms"].items():
                    self.assertLess(ms, 250, f"{name}: a 50,000-character line of {unit!r} took {ms} ms")
                out = r["out"]
                # Where a path can start is narrower, and no piece of a name is linked.
                self.assertEqual([viewer_path(h)[0] for h in hrefs(out[cases[0]])], ["/home/me/notes.md", "docs/a.md"])
                self.assertEqual(hrefs(out[cases[1]]), [], "x.md alone would open another file")
                self.assertEqual(hrefs(out[cases[2]]), ["https://example.com/b"])
                self.assertTrue(out[cases[2]].startswith("[a <a "), out[cases[2]])


class NoHardCodedLoopback(unittest.TestCase):
    PATTERN = re.compile(
        r"""(?:href|src|action)\s*=\s*["'`]\s*(?:https?://(?:127\.0\.0\.1|localhost)|file:)"""
        r"""|window\.open\(\s*["'`](?:https?://(?:127\.0\.0\.1|localhost)|file:)""", re.I)

    def test_pages(self):
        for name, src in PAGES.items():
            m = self.PATTERN.search(src)
            self.assertIsNone(m, f"{name}: hard-coded loopback/file link: {m and m.group(0)}")


# ---- Clickable-looking elements are wired ---------------------------------
NATIVE_TAGS = {"a", "label", "summary", "select", "input", "option", "textarea", "details"}
# Containers whose buttons are wired one by one, by their own classes.
ALLOW = {
    "cmt-composer": "its Cancel/Add buttons are wired by .cmt-cancel and .cmt-add",
    "dp-actions": "its buttons carry the action classes wired in the document click handler",
    "actions": "its buttons carry the action classes wired in the document click handler",
    "offer": "its buttons are handled by the offer's own click listener",
    "pref-btn-row": "its buttons are wired by #pref-consolidate and #pref-split",
    "ibx-scope": "its This project/All buttons are wired by [data-ibx-scope] in the Inbox's click listener (#302)",
}


def styles_and_scripts(src: str) -> tuple[str, str]:
    """The page's CSS and its script: its own inline scripts and the hub's
    /static/*.js files it loads (static/setup-wizard.js wires Run setup again)."""
    css = "\n".join(re.findall(r"<style>([\s\S]*?)</style>", src))
    js = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", src))
    for name in re.findall(r"<script src=\"/static/([\w.-]+\.js)\"", src):
        f = ROOT / "static" / name
        if f.is_file():
            js += "\n" + f.read_text(encoding="utf-8")
    return re.sub(r"/\*[\s\S]*?\*/", "", css), js


def not_pointer_rules(css: str) -> list[set[str]]:
    """The class/id tokens of each rule that takes the pointer away again
    (`.ps-tile.wait { cursor: default }`): an element it matches is not
    clickable, whatever its plainer rule says."""
    out = []
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if re.search(r"cursor\s*:\s*(?:default|auto|not-allowed|wait|progress)", body):
            for one in sel.split(","):
                if ":" in one:          # :disabled, :hover…: a state, not the element itself
                    continue
                tag, toks = compound_tokens(one.strip())
                if toks and not tag:
                    out.append(set(toks))
    return out


def container_children(src: str, toks: list[str], tag: str):
    """The <tag> elements inside each element that carries all of toks
    (`.mk-row button`): (tag, their class, id and data tokens), or None when
    the markup holds no such container with those children."""
    first = toks[0]
    if first[0] == ".":
        opens = re.compile(r"<(\w+)\b[^<>]*\bclass=\"[^\"]*(?<![\w-])" + re.escape(first[1:]) + r"(?![\w-])[^\"]*\"[^<>]*>")
    elif first[0] == "#":
        opens = re.compile(r"<(\w+)\b[^<>]*\bid=\"" + re.escape(first[1:]) + r"\"[^<>]*>")
    else:
        return None
    kids = []
    for m in opens.finditer(src):
        name, depth, i = m.group(1).lower(), 1, m.end()
        for t in re.finditer(rf"<(/?){name}\b[^<>]*>", src[i:]):
            depth += -1 if t.group(1) else 1
            if not depth:
                inner = src[i:i + t.start()]
                break
        else:
            continue
        for k in re.finditer(rf"<{tag}\b([^<>]*)>", inner):
            a = k.group(1)
            cls = re.search(r"\bclass=\"([^\"]*)\"", a)
            kids.append((tag, ({"." + c for c in cls.group(1).split()} if cls else set())
                         | {"#" + x for x in re.findall(r"\bid=\"([\w-]+)\"", a)}
                         | {"[" + d for d in re.findall(r"\b(data-[\w-]+)", a)}))
    return kids or None


def click_listener_bodies(js: str) -> list[tuple[int, int]]:
    """Spans of the bodies of click listeners: `x.addEventListener('click', e => { … })`."""
    spans = []
    for m in re.finditer(r"addEventListener\(\s*['\"]click['\"]\s*,\s*(?:async\s+)?(?:function\s*)?\(?[\w\s,]*\)?\s*(?:=>)?\s*\{", js):
        depth, i = 1, m.end()
        while depth and i < len(js):
            depth += {"{": 1, "}": -1}.get(js[i], 0)
            i += 1
        spans.append((m.end(), i))
    return spans


def pointer_selectors(css: str):
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if re.search(r"cursor\s*:\s*pointer", body):
            for s in sel.split(","):
                s = s.strip()
                if s and not s.startswith("@"):
                    yield s


def compound_tokens(selector: str) -> tuple[str, list[str]]:
    """The tag and class/id tokens of the element a selector styles, or of its
    container when the element itself is a bare tag ("button")."""
    s = re.sub(r"::?[\w-]+(?:\([^)]*\))?", "", selector)
    parts = [p for p in re.split(r"\s*[>+~]\s*|\s+", s) if p]
    if not parts:
        return "", []
    tag = (re.match(r"[a-z]+", parts[-1]) or [""])[0]   # the styled element's own tag
    for p in reversed(parts):
        toks = re.findall(r"[.#][\w-]+", p)
        if toks:
            return tag, toks
    return tag, []


def element_attrs(src: str, tok: str) -> list[tuple[str, set[str]]]:
    """(tag, class and id tokens) of every element in the page's markup that
    carries tok — markup in the HTML and in the script's template strings."""
    name = tok[1:]
    out = []
    if tok[0] == ".":
        pat = re.compile(r"<(\w+)\b([^<>]*?)\bclass=\"([^\"]*)\"([^<>]*)>")
        for m in pat.finditer(src):
            classes = m.group(3).split()
            if name in [re.sub(r"\$\{.*", "", c) for c in classes] or re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", m.group(3)):
                rest = m.group(2) + m.group(4)
                ids = re.findall(r"\bid=\"([\w-]+)\"", rest)
                data = re.findall(r"\b(data-[\w-]+)", rest)   # data-x="…" or bare (data-ph-close, data-ibx-go${…})
                out.append((m.group(1).lower(), {"." + c for c in re.findall(r"[\w-]+", m.group(3))}
                            | {"#" + i for i in ids} | {"[" + d for d in data}))
        for m in re.finditer(rf"(\w+)\.className\s*=\s*['\"`][^'\"`]*(?<![\w-]){re.escape(name)}(?![\w-])", src):
            # Its data attributes set on the spot, as markup's are read above:
            # `m.className = 'ldp-tmenu'; m.setAttribute('data-ldp-tmenu', id)` (#461).
            near, v = src[m.end():m.end() + 400], re.escape(m.group(1))
            # Only while the name still holds that element: up to its next
            # assignment (`x = …`, `let x = …`), not `x == …` or `x.y = …`.
            again = re.search(rf"(?<![\w.$]){v}\s*=(?!=)", near)
            near = near[:again.start()] if again else near
            data = re.findall(rf"\b{v}\.setAttribute\(\s*['\"](data-[\w-]+)['\"]", near)
            data += ["data-" + re.sub(r"[A-Z]", lambda c: "-" + c.group(0).lower(), d)
                     for d in re.findall(rf"\b{v}\.dataset\.(\w+)\s*=(?!=)", near)]
            out.append(("js:" + m.group(1), {tok} | {"[" + d for d in data}))
    else:
        for m in re.finditer(rf"<(\w+)\b[^<>]*\bid=\"{re.escape(name)}\"[^<>]*>", src):
            cls = re.search(r"\bclass=\"([^\"]*)\"", m.group(0))
            out.append((m.group(1).lower(), {tok} | ({"." + c for c in cls.group(1).split()} if cls else set())))
        for m in re.finditer(rf"(\w+)\.id\s*=\s*['\"]{re.escape(name)}['\"]", src):
            out.append(("js:" + m.group(1), {tok}))
    return out


CLICKISH = re.compile(r"closest(?:\?\.)?\(|\.onclick\b|addEventListener\(\s*['\"](?:click|pointerdown|mousedown)['\"]|\.click\(\)")


def closest_alias_calls(js: str) -> list[tuple[int, int]]:
    """Spans of the selector strings passed to a click listener's own short
    name for e.target.closest, inside that listener only:
    `box.addEventListener('click', e => { const at = sel => e.target.closest(sel); ... at('[data-x]') ... })`.
    Another function's alias, or a call outside the listener, is not one."""
    spans = []
    for m in re.finditer(r"addEventListener\(\s*['\"]click['\"]\s*,\s*(?:async\s+)?(?:\(?(\w+)\)?)\s*=>\s*\{", js):
        ev, start = m.group(1), m.end()
        d = re.compile(rf"\s*const\s+(\w+)\s*=\s*\(?(\w+)\)?\s*=>\s*{re.escape(ev)}\.target\.closest(?:\s*&&\s*{re.escape(ev)}\.target\.closest)?\(\s*\2\s*\)\s*;")
        dm = d.match(js, start)
        if not dm:
            continue
        depth, i = 1, start          # the listener's body: to its closing brace
        while depth and i < len(js):
            depth += {"{": 1, "}": -1}.get(js[i], 0)
            i += 1
        for c in re.finditer(rf"\b{re.escape(dm.group(1))}\(\s*(['\"`])[^'\"`\n]*\1", js[dm.end():i]):
            spans.append((dm.end() + c.start(1), dm.end() + c.end()))
    return spans


def wired(js: str, tokens: set[str], tag: str) -> bool:
    """Whether the script handles a click on the element: a selector string
    naming one of its classes (".x"), its id ("#x", getElementById) or a data
    attribute ("[data-x]"), next to a click handler — closest(), onclick or a
    click listener. A selector used only for dragging, or for finding the
    element to patch it, does not count: a board card once had only drag."""
    pats = []
    for t in tokens:
        name = re.escape(t[1:])
        if t[0] == ".":
            pats.append(rf"['\"`][^'\"`\n]*\.{name}(?![\w-])")
        elif t[0] == "[":
            # Only a selector that is the attribute itself ("button[data-rm]",
            # "[data-po]"): in ".srow[data-sid]" it qualifies another element.
            pats.append(rf"['\"` ](?:[a-z]+)?\[{name}[\]=]")
        else:
            pats += [rf"['\"`][^'\"`\n]*#{name}(?![\w-])", rf"getElementById\(\s*['\"]{name}['\"]\s*\)"]
    calls = closest_alias_calls(js)
    # A click listener reads the attribute of the button it found:
    # `const more = b.getAttribute('data-ldp-more')`, `b.hasAttribute('data-ldp-menu')`, `b.dataset.selAct`.
    reads = []
    for t in tokens:
        if t[0] == "[" and t[1:].startswith("data-"):
            camel = re.sub(r"-(\w)", lambda c: c.group(1).upper(), t[6:])
            reads += [rf"(?:get|has)Attribute\(\s*['\"]{re.escape(t[1:])}['\"]\s*\)", rf"\.dataset\.{camel}\b"]
    if reads:
        bodies = click_listener_bodies(js)
        for p in reads:
            if any(any(a <= m.start() < b for a, b in bodies) for m in re.finditer(p, js)):
                return True
    for p in pats:
        for m in re.finditer(p, js):
            if CLICKISH.search(js[max(0, m.start() - 80):m.end() + 120]):
                return True
            # The selector is the argument of a click listener's own alias for
            # e.target.closest: `at('[data-ibx-go]')` (#302).
            if any(a <= m.start() < b for a, b in calls):
                return True
    # const btn = document.getElementById('mode'); ... btn.onclick = ...
    for t in tokens:
        if t[0] != "#":
            continue
        name = re.escape(t[1:])
        for m in re.finditer(rf"\b(\w+)\s*=\s*(?:document\.getElementById\(\s*['\"]{name}['\"]\s*\)|\$\(\s*['\"]#{name}['\"]\s*\))", js):
            var = re.escape(m.group(1))
            if re.search(rf"\b{var}\??\.(?:onclick\s*=|addEventListener\(\s*['\"](?:click|mousedown|pointerdown))",
                         js[m.end():m.end() + 3000]):
                return True
            # The Dock library wires its Install app button (install.js).
            if re.search(rf"mountInstallButton\(\s*{var}\b", js[m.end():m.end() + 3000]):
                return True
        # A helper that finds a button by its id and sets its onclick:
        # `const gb = (id, fn) => { const b = dlg.querySelector('#' + id); if (b) b.onclick = fn; };`
        for h in re.finditer(r"\b(\w+)\s*=\s*\((\w+)\s*,\s*\w+\)\s*=>\s*\{[^\n]*?['\"]#['\"]\s*\+\s*\2\b[^\n]*?\.onclick\s*=", js):
            if re.search(rf"\b{re.escape(h.group(1))}\(\s*['\"]{name}['\"]", js):
                return True
    if tag.startswith("js:"):                   # created in script, wired on the spot
        var = re.escape(tag[3:])
        if re.search(rf"\b{var}\.(?:onclick\s*=|addEventListener\(\s*['\"](?:click|mousedown|pointerdown))", js):
            return True
    return False


def unwired_clickables(page: str, src: str) -> list[str]:
    """The elements of a page that a rule styles for the pointer but no click
    handler finds, one line each."""
    problems = []
    css, js = styles_and_scripts(src)
    unpointer = not_pointer_rules(css)
    for sel in pointer_selectors(css):
        tag, toks = compound_tokens(sel)
        if not toks or tag in NATIVE_TAGS or any(t[1:] in ALLOW for t in toks):
            continue
        # Every rendered element the rule matches — all of the compound's
        # classes — must be wired by one of its own classes, id or data
        # attributes. Never rendered is a dead style: nothing to click.
        # A rule for the buttons inside a container (`.mk-row button`) is met
        # when each of the container's buttons is wired by its own tokens (the
        # container's do not wire a button that has its own; one with none, as
        # `#filter-note button`, is found through its container).
        kids = container_children(src, toks, tag) if tag and not re.search(
            r"[.#\[]", re.split(r"\s*[>+~]\s*|\s+", re.sub(r"::?[\w-]+(?:\([^)]*\))?", "", sel).strip())[-1]) else None
        elems = kids or [(t, s) for t, s in element_attrs(src, toks[0]) if set(toks) <= s | {toks[0]}]
        for etag, etoks in elems:
            if etag in NATIVE_TAGS or wired(js, etoks if kids and etoks else etoks | set(toks), etag):
                continue
            # `.ps-tile.wait { cursor: default }`: a waiting tile is not clickable.
            if any(set(toks) < u <= etoks for u in unpointer):
                continue
            problems.append(f"{page}: `{sel}` looks clickable, but no click handler finds "
                            f"the <{etag}> with {sorted(etoks)}")
            break
    return problems


class ClickableHasHandler(unittest.TestCase):
    def test_a_closest_alias_wires_only_its_own_selectors(self):
        # #312 review 1: the alias counts for the selector it is called with,
        # inside its own click listener; not for an element named near a call.
        # The padding keeps '.lonely' out of the older ±120-char window around
        # a closest( call, so only the alias rule could wire it.
        pad = "// " + "x" * 220 + "\n"
        js = ("box.addEventListener('click', e => {\n"
              "  const at = sel => e.target.closest && e.target.closest(sel);\n"
              "  if (at('[data-go]')) go();\n"
              "});\n" + pad +
              "function paint() { at('[data-x]'); at2('[data-x]'); const s = '.lonely'; }\n" + pad +
              "const at2 = sel => ev.target.closest(sel);\n"
              "other.addEventListener('keydown', e => { const at = sel => e.target.closest(sel);\n" + pad +
              "  at('[data-key]'); });\n")
        self.assertTrue(wired(js, {"[data-go"}, "button"))
        self.assertFalse(wired(js, {".lonely"}, "button"), "a selector near an alias call is not wired by it")
        self.assertFalse(wired(js, {"[data-x"}, "button"), "an alias outside a click listener does not wire")
        self.assertFalse(wired(js, {"[data-key"}, "button"), "a keydown listener's alias is not a click")

    def test_every_pointer_styled_element_is_wired(self):
        problems = [p for page, src in PAGES.items() for p in unwired_clickables(page, src)]
        self.assertEqual(problems, [], "\n".join(problems))

    def test_the_newer_rules_still_find_an_unwired_element(self):
        # #456: the rules added for today's wiring each pass only what they name.
        def page(css, body, js):
            return f"<style>{css}</style>{body}<script>{js}</script>"
        # A container's buttons: each is wired by its own id, not by the container.
        css = ".mk-row button { cursor: pointer; }"
        body = '<div class="mk-row"><button id="mk-a">A</button><button id="mk-b">B</button></div>'
        both = "document.getElementById('mk-a').onclick = a; document.getElementById('mk-b').onclick = b;"
        self.assertEqual(unwired_clickables("p", page(css, body, both)), [])
        one = unwired_clickables("p", page(css, body, "document.getElementById('mk-a').onclick = a;"))
        self.assertEqual(len(one), 1, one)
        self.assertIn("#mk-b", one[0])
        crowd = "document.querySelector('.mk-row').addEventListener('click', k);"
        self.assertEqual(len(unwired_clickables("p", page(css, body, crowd))), 1, "a button with its own id is wired by it, not by its container")
        bare = '<div class="mk-row"><button>A</button></div>'
        self.assertEqual(unwired_clickables("p", page(css, bare, crowd)), [], "a button with no id or class: through its container")
        self.assertEqual(len(unwired_clickables("p", page(css, bare, ""))), 1)
        # A state rule that takes the pointer away covers only that state.
        css = ".tile { cursor: pointer; } .tile.wait { cursor: default; }"
        self.assertEqual(unwired_clickables("p", page(css, '<div class="tile wait">x</div>', "")), [])
        self.assertEqual(len(unwired_clickables("p", page(css, '<div class="tile">x</div>', ""))), 1)
        # A data attribute read inside a click listener wires it; read elsewhere it does not.
        css = ".go { cursor: pointer; }"
        body = '<span class="go" data-go-to="x">x</span>'
        self.assertEqual(unwired_clickables("p", page(css, body,
            "box.addEventListener('click', e => { const b = e.target; if (b.dataset.goTo) go(b); });")), [])
        self.assertEqual(len(unwired_clickables("p", page(css, body,
            "function paint(b) { return b.getAttribute('data-go-to'); }"))), 1)
        # Optional chaining still counts: `x?.addEventListener('click', …)`.
        css = "#save { cursor: pointer; }"
        body = '<span id="save">Save</span>'
        self.assertEqual(unwired_clickables("p", page(css, body,
            "const sv = document.getElementById('save'); sv?.addEventListener('click', save);")), [])
        self.assertEqual(len(unwired_clickables("p", page(css, body,
            "const sv = document.getElementById('save'); sv?.addEventListener('keydown', save);"))), 1)
        # A button built in script carries the data attribute it is given there (#461's row ⋯).
        css = ".mk-menu { cursor: pointer; }"
        built = "const m = document.createElement('button'); m.className = 'mk-menu'; m.setAttribute('data-mk-menu', id);"
        built2 = "const m = document.createElement('button'); m.className = 'mk-menu'; m.dataset.mkMenu = id;"
        click = " box.addEventListener('click', e => { const t = e.target.closest('[data-mk-menu]'); if (t) open(t); });"
        self.assertEqual(unwired_clickables("p", page(css, "", built + click)), [])
        self.assertEqual(unwired_clickables("p", page(css, "", built2 + click)), [])
        self.assertEqual(len(unwired_clickables("p", page(css, "", built))), 1, "the attribute alone wires nothing")
        self.assertEqual(len(unwired_clickables("p", page(css, "", built.replace("m.setAttribute", "n.setAttribute") + click))), 1,
                         "another element's attribute is not this one's")
        moved = ("let m = document.createElement('button'); m.className = 'mk-menu';"
                 " m = document.createElement('button'); m.setAttribute('data-mk-menu', id);")
        self.assertEqual(len(unwired_clickables("p", page(css, "", moved + click))), 1,
                         "after the name is given another element, its attribute is that element's (review 2)")
        moved2 = moved.replace("m.setAttribute('data-mk-menu', id)", "m.dataset.mkMenu = id")
        self.assertEqual(len(unwired_clickables("p", page(css, "", moved2 + click))), 1)
        kept = built.replace("m.setAttribute", "if (m == null) return; m.setAttribute")
        self.assertEqual(unwired_clickables("p", page(css, "", kept + click)), [], "a comparison is no assignment")


class TokenRedirect(unittest.TestCase):
    """A link shared with ?token= is swapped for a cookie by a redirect, which
    must land on the same URL: a file link's path holds \\, spaces, & and #."""

    def test_redirect_keeps_the_query_intact(self):
        from unittest import mock
        import dashboard

        class H:
            _gate = dashboard.Handler._gate
            _presented_token = dashboard.Handler._presented_token
            _cookie = dashboard.Handler._cookie
            _client_ip = dashboard.Handler._client_ip
            _is_local = dashboard.Handler._is_local

            def __init__(self, path):
                self.path, self.command, self.headers = path, "GET", {}
                self.client_address = ("100.100.100.100", 50000)       # a tailnet peer
                self.sent = {}

            def send_response(self, code):
                self.sent["status"] = code

            def send_header(self, k, v):
                self.sent[k] = v

            def end_headers(self):
                pass

        path = "D:\\work\\Ensemble Projects\\a&b #1+2.md"
        from urllib.parse import quote
        h = H("/fileview?path=" + quote(path, safe="") + "&room=room-35d21def&token=T")
        with mock.patch.object(dashboard, "ACCESS_TOKEN", "T"):
            self.assertFalse(h._gate())
        self.assertEqual(h.sent["status"], 303)
        loc = urlparse(h.sent["Location"])
        self.assertEqual(loc.path, "/fileview")
        self.assertEqual(parse_qs(loc.query), {"path": [path], "room": ["room-35d21def"]})


class HomePaths(unittest.TestCase):
    """A chat link to ~/notes/ or ~/notes/a.md opens on the hub: the folder as
    a listing (/api/dir), the file through the raw reader (/api/file)."""

    def test_home_folder_and_file(self):
        import os
        import tempfile
        from unittest import mock
        import dashboard

        with tempfile.TemporaryDirectory() as home:
            notes = Path(home) / "notes"
            notes.mkdir()
            (notes / "a.md").write_text("hi", encoding="utf-8")
            env = {"USERPROFILE": home, "HOME": home}
            allowed = lambda p: os.path.normcase(p).startswith(os.path.normcase(home))
            with mock.patch.dict(os.environ, env), mock.patch.object(dashboard, "workspace_access_ok", allowed):
                status, d = dashboard.list_dir("~/notes/")
                self.assertEqual(status, 200, d)
                self.assertEqual([e["name"] for e in d["entries"]], ["a.md"])
                self.assertEqual(Path(d["path"]), notes)
                self.assertEqual(dashboard.resolve_file_ref("~/notes/a.md"), notes / "a.md")
            self.assertEqual(dashboard.list_dir("~/notes/")[0], 403, "outside the readable folders")


class PoRoomFileBase(unittest.TestCase):
    """P64: a PO's own room is linked to its project by the project's
    poRoomId, not a room.projectId — the same case _task_project already
    handles for a task-id link. _file_ref_bases must fall back the same way,
    so `Documents/x.md` in the PO's balloon opens the project's Documents
    folder in the project home, not the room's code checkout."""

    def test_po_room_falls_back_to_the_project_home(self):
        import dashboard
        from unittest import mock

        room = {"id": "room-po1", "cwd": r"C:\code\Ensemble", "taskDir": "", "sharedCwd": "", "participants": []}
        projects = [{"id": "proj-1", "path": r"C:\code\Ensemble", "home": r"C:\home\Ensemble"}]
        with mock.patch.object(dashboard.chatroom, "get_room", lambda rid, **kw: dict(room) if rid == room["id"] else None), \
             mock.patch.object(dashboard, "load_projects", lambda: projects), \
             mock.patch.object(dashboard, "load_session_projects", lambda: {}),              mock.patch.object(dashboard, "_task_index", lambda: [
                 {"projectId": "proj-1", "taskDir": r"C:\home\Ensemble\t1", "createdAt": 1},
                 {"projectId": "proj-2", "taskDir": r"C:\home\Other\t2", "createdAt": 2}]):
            bases, search = dashboard._file_ref_places(room_id="room-po1", cwd=room["cwd"])
        # the order file_refs documents: the room's folders, the project home, its Documents; not
        # the other tasks' folders (the home holds them), neither tried nor walked
        # Documents is joined with this system's separator (os.path.join)
        self.assertEqual(search, [r"C:\code\Ensemble", r"C:\home\Ensemble", os.path.join(r"C:\home\Ensemble", "Documents")])
        # P261 (d353ba6): the folder holding the projects and the user's home come
        # after them, tried for a path as written but never walked
        self.assertEqual(bases[:len(search)], search)
        self.assertEqual(bases[len(search):], [str(Path(r"C:\home\Ensemble").parent), str(Path.home())])

    def test_resolves_a_documents_path_under_the_project_home(self):
        import tempfile
        import dashboard
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            code = Path(tmp) / "code"
            home = Path(tmp) / "home"
            (home / "Documents").mkdir(parents=True)
            (home / "Documents" / "x.md").write_text("hi", encoding="utf-8")
            code.mkdir()
            room = {"id": "room-po1", "cwd": str(code), "taskDir": "", "sharedCwd": "", "participants": []}
            projects = [{"id": "proj-1", "path": str(code), "home": str(home)}]
            with mock.patch.object(dashboard.chatroom, "get_room", lambda rid, **kw: dict(room) if rid == room["id"] else None), \
                 mock.patch.object(dashboard, "load_projects", lambda: projects), \
                 mock.patch.object(dashboard, "load_session_projects", lambda: {}):
                fp = dashboard.resolve_file_ref("Documents/x.md", room_id="room-po1", cwd=room["cwd"])
            self.assertEqual(fp, home / "Documents" / "x.md")


CHANGES_JS = r"""
const reg = new Map();
class El {
  constructor() { this.dataset = {}; this.isConnected = false; this._q = {}; this._h = ''; }
  set innerHTML(h) { this._h = h; this._q = {}; }
  get innerHTML() { return this._h; }
  addEventListener() {}
  querySelectorAll() { return []; }
  querySelector(s) {
    return this._q[s] || (this._q[s] = { value: '', focus() {}, addEventListener() {},
                                         classList: { add() {}, remove() {}, toggle() {} } });
  }
}
globalThis.document = { getElementById: id => reg.get(id) || null, querySelector: () => null, querySelectorAll: () => [],
                        addEventListener() {}, activeElement: null };
globalThis.window = { addEventListener() {}, matchMedia: () => ({ matches: false }), getSelection: () => null };
globalThis.matchMedia = () => ({ matches: false });
const mem = new Map();
globalThis.localStorage = { get length() { return mem.size; }, key: i => [...mem.keys()][i] ?? null,
  getItem: k => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, String(v)), removeItem: k => mem.delete(k) };
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const toast = () => {}, wireScopeBar = () => {}, writeSlot = () => {}, wsJoin = (a, b) => a + '/' + b, barCrumbs = () => {};
// The page's own lookup reaches popped-out panels too; here there is one document.
const pdById = id => document.getElementById(id);
const PROJECTS = {
  pA: { id: 'pA', sessions: [{ roomId: 'room-aaaaaaa1', isLive: true }, { roomId: 'room-aaaaaaa2', isLive: true }] },
  pB: { id: 'pB', sessions: [{ roomId: 'room-bbbbbbb1', isLive: true }] },
  pC: { id: 'pC', sessions: [{ roomId: 'room-ccccccc1', isLive: true }] },
};
const projectById = id => PROJECTS[id];
const projectTasks = pj => ((pj && pj.sessions) || []);  // no PO here; test_task_search covers it
let PROJECT_TAB = 'changes', SELECTED_PROJECT = 'pA';
// The hub: two repositories in project A's folder; `slow[root]` holds that
// root's answers back, `hold` holds back a send.
const sent = []; let hold = null; const slow = {};
globalThis.fetch = async (url, o) => {
  sent.push(JSON.parse(o.body));
  if (hold) await hold.p;
  return { ok: true, status: 200, json: async () => ({ ok: true }) };
};
// static/hub-resilience.js's sendJson over this fetch (#251).
globalThis.sendJson = async (url, body) => {
  const r = await fetch(url, { method: 'POST', body: JSON.stringify(body || {}) });
  return { ok: r.ok, status: r.status, data: await r.json() };
};
const api = async url => {
  if (url.startsWith('/api/git/roots')) return { roots: [{ path: '/r1', name: 'r1' }, { path: '/r2', name: 'r2' }] };
  const root = decodeURIComponent((url.match(/path=([^&]*)/) || [])[1] || '');
  if (slow[root]) await slow[root];
  if (url.startsWith('/api/git/status')) return { files: [{ path: root === '/r1' ? 'a.py' : 'b.py', status: 'M' }] };
  return { diff: '@@ -1 +1 @@\n+x' + root + '\n' };
};
const tick = () => new Promise(r => setTimeout(r, 0));
const later = () => { let free; const p = new Promise(r => { free = r; }); return [p, free]; };
%s
const out = {};
const put = (rv, note, file) => {
  const q = drRange(drParse('@@ -1 +1 @@\n+x\n'), 1, 1);
  rv.store.put({ cid: rv.store.id(), at: rv.store.now(), root: rv.key.split('|')[1], file: file || 'a.py', rows: q.rows, span: q.span, note, sent: 0 });
};
const unsent = rv => (rv ? rv.store.list.filter(c => !c.sent).map(c => c.note) : null);
(async () => {
  chUseContext('pA', '/repoA');
  const A = CH_RV;
  put(A, 'fix A');
  out.aOptions = A.rooms().map(r => r.id);
  A.to = 'room-aaaaaaa2';
  // Project B's panel: B's own review, empty.
  wireChangesPanel(projectById('pB'));            // no #chp-files in this stub: B's empty context
  out.bKey = CH_RV.key; out.bComments = CH_RV.store.list.length;
  // Back on A: A's comments and its chosen chat.
  chUseContext('pA', '/repoA');
  out.aSame = CH_RV === A; out.aBack = unsent(CH_RV); out.aTo = CH_RV.to;
  await drSubmit(CH_RV);
  out.sentTo = sent.map(s => s.roomId); out.sentHasA = sent[0].text.includes('fix A');
  out.aAfterSend = unsent(A).length;
  // Sent from A, moved to C before the hub answered, commented on C.
  put(A, 'second A');
  let release; hold = { p: new Promise(r => { release = r; }) };
  const sending = drSubmit(A);
  chUseContext('pC', '/repoC'); put(CH_RV, 'fix C', 'c.py');
  release(); await sending; hold = null;
  out.aAfterMove = unsent(A).length;
  out.cAfterMove = unsent(DR_REVIEWS.get('project:pC|/repoC'));

  // Two repositories of project A, through the real panel code.
  SELECTED_PROJECT = 'pA'; CH_ROOT = '';
  const files = new El(); files.id = 'chp-files'; files.isConnected = true;
  files.dataset = { project: 'pA', scope: '/s', root: '' }; reg.set('chp-files', files);
  const diff = new El(); diff.id = 'chp-diff'; diff.isConnected = true; reg.set('chp-diff', diff);
  wireChangesPanel(projectById('pA')); await tick();
  out.r1 = [CH_RV.key, files.dataset.root, files.innerHTML.includes('a.py')];
  // A line of r1's diff taken for a comment, then r2 picked before it is added.
  await chOpenDiff('a.py');
  const v = CH_RV.view;
  v.draft = { a: 1, b: 1, note: 'on r1' };
  files.querySelector('.chp-repo').value = '/r2'; files.querySelector('.chp-repo').onchange();
  out.pickNow = [CH_RV.key, diff.innerHTML.includes('class="drv"'), files.innerHTML.includes('a.py')];
  drSave(v);
  await tick();
  out.r2 = [CH_RV.key, files.dataset.root, files.innerHTML.includes('b.py'), files.innerHTML.includes('a.py')];
  out.r1Batch = unsent(DR_REVIEWS.get('project:pA|/r1'));
  out.r2Batch = unsent(DR_REVIEWS.get('project:pA|/r2'));
  // r1 picked and slow to list its files, then r2: r1's late answer is dropped.
  let freeR1; [slow['/r1'], freeR1] = later();
  chPickRepo('/r1'); await tick(); chPickRepo('/r2'); await tick(); freeR1(); await tick();
  out.outOfOrder = [CH_RV.key, files.dataset.root, files.innerHTML.includes('b.py'), files.innerHTML.includes('a.py')];
  // r2's diff slow to arrive, r1 picked meanwhile: the late diff is dropped.
  let freeR2; [slow['/r2'], freeR2] = later();
  const pend = chOpenDiff('b.py'); chPickRepo('/r1'); await tick(); freeR2(); await pend; await tick();
  out.lateDiff = diff.innerHTML.includes('x/r2');
  delete slow['/r1']; delete slow['/r2'];
  // A send pending on the same review: Submit again sends nothing while it
  // is on its way; since #258 (466c364) it goes right after it, in a message
  // of its own, with the comment added meanwhile.
  const r1 = CH_RV;
  out.r1Key = r1.key;
  put(r1, 'A2');
  const n0 = sent.length; let answer; hold = { p: new Promise(r => { answer = r; }) };
  const first = drSubmit(r1);
  await drSubmit(r1);
  while (sent.length === n0) await tick();      // the first send is on its way
  put(r1, 'C');
  for (let i = 0; i < 5; i++) await tick();
  out.sendsWhilePending = sent.length - n0;
  answer(); await first; hold = null;
  for (let i = 0; i < 50 && (sent.length < n0 + 2 || unsent(r1).length); i++) await tick();
  out.sendsAfter = sent.length - n0;
  out.afterPendingSend = unsent(r1);
  out.sentPending = sent[n0].text.includes('on r1') && sent[n0].text.includes('A2') && !sent[n0].text.includes('\n\nC');
  out.sentAgain = !!sent[n0 + 1] && sent[n0 + 1].text.includes('C') && !sent[n0 + 1].text.includes('A2');
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node is not installed")
class ChangesComments(unittest.TestCase):
    """Review comments on a project's Changes tab stay with their own project
    and repository: switching never sends one project's comments to another's
    chat, and a late answer never takes over the panel."""

    def test_comments_follow_their_project(self):
        src = PAGES["index.html"].replace("\r\n", "\n")
        i = src.index("// ---- Diff review: begin")
        j = src.index("// ---- Roadmap tab", i)
        store = (ROOT / "static" / "comments.js").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "changes.cjs"
            script.write_text(CHANGES_JS.replace("%s", store + SELBAR_STUB + src[i:j], 1), encoding="utf-8")
            out = subprocess.run([NODE, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        self.assertEqual(r["aOptions"], ["room-aaaaaaa1", "room-aaaaaaa2"])
        self.assertEqual((r["bKey"], r["bComments"]), ("project:pB|", 0))
        self.assertTrue(r["aSame"])
        self.assertEqual(r["aBack"], ["fix A"])
        self.assertEqual(r["aTo"], "room-aaaaaaa2", "the chosen chat was lost")
        self.assertEqual(r["sentTo"], ["room-aaaaaaa2"])
        self.assertTrue(r["sentHasA"])
        self.assertEqual(r["aAfterSend"], 0)
        # Repositories of one project.
        self.assertEqual(r["r1"], ["project:pA|/r1", "/r1", True])
        self.assertEqual(r["pickNow"], ["project:pA|/r2", False, False], "r1's diff or files still up after picking r2")
        self.assertEqual(r["r2"], ["project:pA|/r2", "/r2", True, False])
        self.assertEqual(r["r1Batch"], ["on r1"], "a comment on r1's diff belongs to r1")
        self.assertEqual(r["r2Batch"], [])
        self.assertEqual(r["outOfOrder"], ["project:pA|/r2", "/r2", True, False], "a late answer took over the panel")
        self.assertFalse(r["lateDiff"], "a late diff was drawn over another repository")
        # A send pending on the same review.
        self.assertEqual(r["r1Key"], "project:pA|/r1")
        self.assertEqual(r["sendsWhilePending"], 1, "a second send went out while the first was pending")
        self.assertEqual(r["sendsAfter"], 2, "the Submit pressed during the send did not go after it")
        self.assertTrue(r["sentAgain"], "the second message is not the comment added during the send alone")
        self.assertEqual(r["afterPendingSend"], [], "a comment added during the send was left unsent")
        self.assertTrue(r["sentPending"])
        self.assertEqual(r["aAfterMove"], 0, "the comments sent are the ones marked sent")
        self.assertEqual(r["cAfterMove"], ["fix C"], "C's new comment was dropped")


def top_level_function(src: str, name: str) -> str:
    """A top-level function's source: from its declaration to the first
    closing brace at the start of a line."""
    m = re.search(rf"^(?:async )?function {name}\(", src, re.M)
    return src[m.start():src.index("\n}\n", m.start()) + 3]


HUB_ACTION_FUNCTIONS = ("actionState", "actionEnv", "actionsCell", "ideAction", "nothingToOpenText", "openWorkspaceTab", "terminalAction",
                        "openHeadless", "termsAction", "toggleCapturedTerms", "capturedTermsShown", "waitFor",
                        "showCapturedTerminal", "makePoWords", "isPoRoom", "poRoomIds", "currentPoRooms")

HUB_ACTIONS_JS = r"""
globalThis.location = new URL(process.argv[1]);
const log = [];
const pdTabFor = () => false;   // no task opens as a tab of its own here (the dock is not loaded)
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const PLATFORM = { terminalName: 'Windows Terminal', fileManagerName: 'Explorer',
                   features: { focus: true, themes: 'launch-only', send: true } };
const feat = k => !!PLATFORM.features[k];
const T = () => PLATFORM.terminalName, FM = () => PLATFORM.fileManagerName;
const CHAT_SCHEME_ON = {};
const PROJECTS = { projects: [] }, projectOfRoom = () => null;
const CSS = { escape: s => s };
const toast = (msg) => log.push('toast:' + msg);
const tildeify = p => p;
const fvRoomOf = r => r && r.headless && r.roomId ? { room: r.roomId, roomName: r.label || '' } : {};  // index.html's (#297)
let REPOS_REPLY = { repos: [{ path: '/code/x', editor: 'code' }], lookedIn: [{ path: '/code/x', exists: true }] };
const ADOPT_WAIT_MS = 1500;
const closeThemeMenu = () => {};
const closeIjMenu = () => {}, showIjMenu = () => log.push('ij-menu'), openInEditor = async p => log.push('editor:' + p);
const updateRoomsBadge = () => {};
let ALL_ROWS = [], SELECTED_SID = null, ISSUE_TAB = '', ISSUE_TAB_SID = '', NEW_ROOM = null, FRAME = null;
// Refreshes that return the list from before the new task (a poll in flight);
// polls held off (a theme menu open, a hidden tab); a request that never answers.
let STALE_REFRESHES = 0, POLLS_HELD = false, HUNG = false, ADOPT_ID = 'room-0000new1';
const api = async (url) => {
  log.push('api:' + url);
  if (url.startsWith('/api/repos/')) return REPOS_REPLY;
  if (url === '/api/session/adopt') { await new Promise(r => setTimeout(r, 50)); return { room: { id: ADOPT_ID } }; }
  return { result: 'ok' };
};
const refresh = async ({ now = false } = {}) => {
  if (POLLS_HELD && !now) { log.push('refresh:held'); return; }
  if (HUNG) { log.push('refresh:hung'); return new Promise(() => {}); }
  if (STALE_REFRESHES > 0) { STALE_REFRESHES--; log.push('refresh:stale'); return; }
  if (NEW_ROOM && !ALL_ROWS.includes(NEW_ROOM)) ALL_ROWS.push(NEW_ROOM);
};
const openDetail = sid => { SELECTED_SID = sid; log.push('detail:' + sid + ':' + ISSUE_TAB); };
const renderDetail = () => log.push('render:' + ISSUE_TAB);
const pdTask = () => false, pdReveal = () => {}, pdChatUnpanel = () => {};   // the tool strip (#125, #150) is not loaded here
const issueTab = () => ISSUE_TAB;
const wsRoots = ctx => { const r = ALL_ROWS.find(x => x.sessionId === ctx.sid); return r && r.taskDir ? [{ path: r.taskDir }] : []; };
// $ finds the task panel in whichever window holds it (#148): the frame for its chat, a stub for the rest.
const $ = s => (s.includes('iframe.dp-session') ? globalThis.document.querySelector(s) : { dataset: {}, scrollIntoView() {} });
globalThis.window = { open: (u) => log.push('window:' + u) };
globalThis.document = {
  querySelector: s => {
    if (!s.includes('iframe.dp-session')) return { scrollIntoView() {} };
    if (!FRAME) return null;
    return (!s.includes('data-room') || s.includes(FRAME.room)) ? FRAME.ifr : null;
  },
};
// A /session page: its terminals hidden or shown, its agents, whose terminals
// appear once the page has built them. An agent's dot gets its state (dead or
// idle) at once, or with `late` a while after the agents are built, as the
// page's own status poll does; `pty: ''` is an agent with no terminal.
function session(room, { hidden = true, agents = [{ name: 'claude' }, { name: 'codex' }] } = {}) {
  const classes = set => ({ contains: c => set.has(c), add: c => set.add(c), get length() { return 1 + set.size; } });
  const bodySet = new Set(hidden ? ['term-hidden'] : []);
  let built = !hidden;
  const states = [];
  const els = agents.map(a => {
    const set = new Set(a.open ? ['open'] : []);
    const dotSet = new Set();
    const state = () => dotSet.add(a.dead ? 'dead' : 'idle');
    if (a.late) states.push(state); else state();
    const dot = { classList: classes(dotSet), dataset: { pty: a.pty ?? 'pty-' + a.name } };
    const input = { focus: () => log.push('focus:' + a.name) };
    const el = { classList: classes(set), scrollIntoView: () => log.push('scroll:' + a.name) };
    el.querySelector = s => s === '.ah' ? { click: () => { set.add('open'); log.push('open:' + a.name); } }
      : s === '.adot' ? dot
      : s === '.xterm-helper-textarea' ? (set.has('open') && dot.dataset.pty ? input : null) : null;
    return el;
  });
  const build = () => { built = true; setTimeout(() => states.forEach(f => f()), 400); };
  if (built) build();
  const terms = { click: () => { log.push('terms'); bodySet.delete('term-hidden'); setTimeout(build, 150); } };
  const doc = { readyState: 'complete', body: { classList: classes(bodySet) },
                getElementById: id => id === 'terms' ? terms : null,
                querySelectorAll: s => (s === '#agentcol .agent' && built) ? els : [] };
  return { room, ifr: { contentDocument: doc, contentWindow: { postMessage: m => log.push('post:' + m.ensemble) },
                        scrollIntoView: () => log.push('frame-scroll'), focus: () => log.push('frame-focus') } };
}
%s
const btn = (data) => ({ dataset: data, classList: { add() {}, remove() {} } });
const take = () => log.splice(0);
(async () => {
  const out = {};
  const liveLegacy = { sessionId: 's-live', pid: 42, cwd: 'C:\\code\\x', isLive: true };
  const history = { sessionId: 's-hist', cwd: 'C:\\code\\y', agent: 'claude', label: 'old' };
  const liveRoom = { sessionId: 'room-0000aaa1', roomId: 'room-0000aaa1', headless: true, isLive: true,
                     cwd: 'C:\\t\\repo', taskDir: 'C:\\t', status: 'active' };
  const endedRoom = { sessionId: 'room-0000bbb1', roomId: 'room-0000bbb1', headless: true, isLive: false, cwd: 'C:\\u' };
  ALL_ROWS = [liveLegacy, history, liveRoom, endedRoom];
  out.live = actionsCell(liveLegacy, true);
  out.history = actionsCell(history, false);
  out.menu = actionsCell(liveRoom, true);
  out.endedMenu = actionsCell(endedRoom, false);
  out.forkAnywhere = /fork/i.test(out.live + out.history + out.menu);

  // IDE
  await ideAction(btn({ sid: liveRoom.sessionId })); out.ideRoom = [take(), ISSUE_TAB, ISSUE_TAB_SID];
  // Nothing to open: the toast says where it looked (#194), never the board's word.
  out.ideNone = [];
  if (onHubMachine()) for (const looked of [[], [{ path: '/t/repo', exists: false }],
                        [{ path: '/t/repo', exists: false }, { path: '/t', exists: false }, { path: '/code', exists: false }],
                        [{ path: '/shared', exists: true }]]) {
    REPOS_REPLY = { repos: [], lookedIn: looked };
    await ideAction(btn({ sid: liveRoom.sessionId })); out.ideNone.push(take());
  }
  REPOS_REPLY = [{ path: '/code/old', editor: 'code' }];   // the reply before #194: a bare list
  if (onHubMachine()) { await ideAction(btn({ sid: liveRoom.sessionId })); out.ideNone.push(take()); }
  REPOS_REPLY = { repos: [{ path: '/code/x', editor: 'code' }], lookedIn: [] };
  await ideAction(btn({ sid: history.sessionId })); out.ideNoFolder = take();

  // Terminal on a history session
  NEW_ROOM = { sessionId: 'room-0000new1', roomId: 'room-0000new1', headless: true, isLive: true };
  // Pressed twice at once, with polls held off; the list answers from before
  // the adoption twice, and the first agent is a reviewer with no terminal
  // whose dot is coloured only after it is built.
  FRAME = session('room-0000new1', { agents: [{ name: 'codex', pty: '', dead: true, late: true },
                                              { name: 'claude', late: true }] });
  SELECTED_SID = null; ISSUE_TAB = ''; STALE_REFRESHES = 2; POLLS_HELD = true;
  const histBtn = () => btn({ sid: history.sessionId, cwd: history.cwd, agent: 'claude', label: 'old' });
  await Promise.all([terminalAction(histBtn()), terminalAction(histBtn())]);
  out.terminalHistory = take(); out.adoptingLeft = ADOPTING.size; POLLS_HELD = false;

  // The task list never answers: the action gives up in time and opens nothing.
  ADOPT_ID = 'room-0000hung'; HUNG = true;
  const t0 = Date.now();
  await terminalAction(btn({ sid: 's-hist2', cwd: 'C:\\code\\z', agent: 'claude' }));
  out.hung = [take(), Date.now() - t0]; HUNG = false;
  // Pressed again once the list answers: the task already made is shown, no
  // second one is started.
  NEW_ROOM = { sessionId: 'room-0000hung', roomId: 'room-0000hung', headless: true, isLive: true };
  FRAME = session('room-0000hung', { agents: [{ name: 'claude' }] });
  await terminalAction(btn({ sid: 's-hist2', cwd: 'C:\\code\\z', agent: 'claude' }));
  out.retry = take(); out.adoptedLeft = ADOPTED.size;

  // The task panel's Terminal: first press shows it, the next brings it to the front.
  FRAME = session(liveRoom.roomId, { agents: [{ name: 'claude', dead: true }, { name: 'codex' }] });
  SELECTED_SID = liveRoom.sessionId; ISSUE_TAB_SID = liveRoom.sessionId; ISSUE_TAB = 'workspace';
  out.shownBefore = capturedTermsShown();
  await termsAction(); out.firstPress = [take(), ISSUE_TAB];
  out.shownAfter = capturedTermsShown();
  await termsAction(); out.secondPress = take();
  // Which agent: never one with no terminal, even when its status failed
  // (every dot dead) or its empty pane is the one open.
  const pick = async agents => {
    FRAME = session(liveRoom.roomId, { agents });
    SELECTED_SID = ISSUE_TAB_SID = liveRoom.sessionId; ISSUE_TAB = 'activity';
    await showCapturedTerminal(liveRoom.roomId);
    return take();
  };
  out.statusFailed = await pick([{ name: 'codex', pty: '', dead: true }, { name: 'claude', dead: true }]);
  out.openEmptyReviewer = await pick([{ name: 'codex', pty: '', dead: true, open: true }, { name: 'claude' }]);
  out.noPty = await pick([{ name: 'codex', pty: '', dead: true }]);
  // Not running: nothing to show.
  await showCapturedTerminal(endedRoom.roomId); out.ended = [take(), SELECTED_SID];
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


class HubMachineActions(unittest.TestCase):
    """IDE, Terminal and Focus act on the hub machine's own screen. From another
    computer IDE opens the Workspace tab, Terminal the terminal the hub
    captures (pressed again, to the front), and Focus is not offered. Fork is
    gone everywhere."""

    def test_fork_is_gone(self):
        for name, src in PAGES.items():
            self.assertNotIn("fork-btn", src, name)
            self.assertNotIn("/api/fork", src, name)
        self.assertNotIn('"/api/fork"', (ROOT / "dashboard.py").read_text(encoding="utf-8"))

    def test_session_page_still_has_what_terminal_uses(self):
        src = PAGES["session.html"]
        for hook in ('<button id="terms"', "classList.add('term-hidden')", "classList.toggle('term-hidden')",
                     "$('#agentcol')", "div.className = 'agent'", '<div class="ah">',
                     "div.querySelector('.ah').onclick", "div.classList.toggle('open')", "'adot ' + s.cls"):
            self.assertIn(hook, src, f"session.html no longer has {hook!r}, which the dashboard's Terminal uses")

    @unittest.skipUnless(NODE, "node is not installed")
    def test_on_the_hub_and_from_another_computer(self):
        src = PAGES["index.html"].replace("\r\n", "\n")
        defs = [re.search(r"^const LOOPBACK_HOST_RE = .*$", src, re.M).group(0),
                re.search(r"^const onHubMachine = .*$", src, re.M).group(0),
                re.search(r"^const finderLabel = .*$", src, re.M).group(0),
                re.search(r"^const ADOPTING = .*$", src, re.M).group(0),
                re.search(r"^const ADOPTED = .*$", src, re.M).group(0)]
        shared = (ROOT / "static" / "actions.js").read_text(encoding="utf-8")
        filelinks = (ROOT / "static" / "filelinks.js").read_text(encoding="utf-8")
        prog = HUB_ACTIONS_JS % "\n".join([shared, filelinks] + defs + [top_level_function(src, n) for n in HUB_ACTION_FUNCTIONS])

        def run(location):
            # From a file: with the shared script the program is past a command line's length.
            with tempfile.TemporaryDirectory() as tmp:
                script = Path(tmp) / "actions.cjs"
                script.write_text(prog.replace("new URL(process.argv[1])", "new URL(process.argv[2])", 1), encoding="utf-8")
                out = subprocess.run([NODE, str(script), location], capture_output=True, text=True,
                                     encoding="utf-8", timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout)

        hub, mac = run("http://127.0.0.1:8765/"), run("http://hub-host:8765/")
        for r in (hub, mac):
            self.assertFalse(r["forkAnywhere"])
            self.assertNotIn("dp-terms", r["endedMenu"], "a task that is not running has no terminal")

        # On the hub machine nothing changes.
        self.assertIn(' focus-btn" data-act="focus"', hub["live"])
        self.assertIn("in the editor for its language (Settings › Editor)", hub["live"])
        self.assertIn("Open in a real Windows Terminal terminal window", hub["history"])
        self.assertRegex(hub["menu"], r'dp-terms-btn" data-act="terminals"[^>]*><span class="am-lbl">Show terminals<')
        self.assertNotIn("dp-terms-hide", hub["menu"])
        self.assertIn('am-lbl">Open in editor<', hub["menu"])
        self.assertEqual(hub["ideRoom"][0], ["api:/api/repos/room-0000aaa1", "editor:/code/x"])
        none = hub["ideNone"]
        self.assertEqual(none[0][1], "toast:Nothing to open in the editor: no folder is recorded for it.")
        self.assertEqual(none[1][1], "toast:Nothing to open in the editor: looked for its code in /t/repo, "
                                     "which no longer exists.")
        self.assertEqual(none[2][1], "toast:Nothing to open in the editor: looked for its code in /t/repo, /t "
                                     "and /code; none of these folders exists any more.")
        self.assertEqual(none[3][1], "toast:Nothing to open in the editor: looked for its code in /shared and found none.")
        self.assertEqual(none[4], ["api:/api/repos/room-0000aaa1", "editor:/code/old"])
        for msg in none[:4]:
            self.assertNotRegex(msg[1], r"(?i)project|initiative|board")
        self.assertIn("api:/api/open", hub["terminalHistory"])
        self.assertNotIn("api:/api/session/adopt", hub["terminalHistory"])
        self.assertEqual(hub["firstPress"][0], ["post:toggleTerms"])

        # From another computer.
        self.assertNotIn("focus-btn", mac["live"])
        self.assertIn(' ij-btn" data-act="ide"', mac["live"])
        self.assertIn("Workspace tab", mac["live"])
        self.assertIn("headless, and show its terminal", mac["history"])
        self.assertRegex(mac["menu"], r'dp-terms-btn" data-act="terminals" title="[^"]+"><span class="am-lbl">Terminal<')
        self.assertRegex(mac["menu"], r'dp-terms-hide" data-act="terms-hide" title="[^"]+" hidden><span class="am-lbl">Hide terminal<')
        self.assertIn('am-lbl">Show in Workspace<', mac["menu"])
        # IDE: the Workspace tab, no editor; a session with no Workspace folder
        # browses its own folder instead.
        log, tab, tab_sid = mac["ideRoom"]
        self.assertEqual((tab, tab_sid), ("workspace", "room-0000aaa1"))
        self.assertFalse([x for x in log if x.startswith(("api:", "editor:"))], log)
        self.assertEqual(mac["ideNoFolder"], ["window:/fileview?path=C%3A%5Ccode%5Cy"])
        # Terminal on a history session: resumed headless, its terminal shown
        # and focused; no window on the hub.
        t = mac["terminalHistory"]
        self.assertNotIn("api:/api/open", t)
        self.assertEqual([x for x in t if x in ("api:/api/session/adopt", "terms", "open:claude", "focus:claude")],
                         ["api:/api/session/adopt", "terms", "open:claude", "focus:claude"], t)
        self.assertEqual(t.count("api:/api/session/adopt"), 1, "a second press while opening starts no second agent")
        self.assertIn("toast:already opening this session…", t)
        self.assertEqual(mac["adoptingLeft"], 0)
        self.assertEqual(t.count("refresh:stale"), 2, "kept refreshing until the new task was listed")
        self.assertNotIn("refresh:held", t, "a user action refreshes even while polls hold off")
        self.assertNotIn("open:codex", t, "not the reviewer, which has no terminal")
        self.assertFalse([x for x in t if x.startswith("toast:") and "opening" not in x and "headless" not in x], t)
        # The list never answers: given up within the wait, nothing opened.
        log, elapsed = mac["hung"]
        self.assertIn("refresh:hung", log)
        self.assertTrue(any("has not shown it yet" in x for x in log), log)
        self.assertFalse([x for x in log if x.startswith(("detail:", "terms", "open:"))], log)
        self.assertLess(elapsed, 2500)
        # Pressed again: the task already made, not a second adopt.
        retry = mac["retry"]
        self.assertNotIn("api:/api/session/adopt", retry)
        self.assertEqual([x for x in retry if x in ("toast:opened headless", "terms", "open:claude", "focus:claude")],
                         ["toast:opened headless", "terms", "open:claude", "focus:claude"], retry)
        self.assertEqual(mac["adoptedLeft"], 0)
        # Which agent's terminal: one that has a pty, whatever the dots say.
        for case in ("statusFailed", "openEmptyReviewer"):
            self.assertIn("open:claude", mac[case], case)
            self.assertEqual(mac[case][-1], "focus:claude", case)
            self.assertNotIn("open:codex", mac[case], case)
        self.assertIn("toast:No agent in this task has a terminal", mac["noPty"])
        self.assertFalse([x for x in mac["noPty"] if x.startswith(("open:", "focus:"))], mac["noPty"])
        # The task panel's Terminal: shown on the Activity tab, the running
        # agent's terminal opened and focused...
        self.assertFalse(mac["shownBefore"])
        first, tab = mac["firstPress"]
        self.assertEqual(tab, "activity")
        self.assertIn("terms", first)
        self.assertIn("open:codex", first, "the running agent's terminal, not the stopped one's")
        self.assertNotIn("open:claude", first)
        self.assertEqual(first[-1], "focus:codex")
        self.assertTrue(mac["shownAfter"])
        # ...and pressed again, brought to the front: nothing toggled or hidden.
        second = mac["secondPress"]
        self.assertNotIn("terms", second)
        self.assertNotIn("post:toggleTerms", second)
        self.assertEqual([x for x in second if not x.startswith("render:")],
                         ["frame-scroll", "scroll:codex", "frame-focus", "focus:codex"])
        log, selected = mac["ended"]
        self.assertTrue(log and log[0].startswith("toast:This task is not running"), log)
        self.assertEqual(selected, "room-0000aaa1", "an ended task does not take over the panel")

    @unittest.skipUnless(NODE, "node is not installed")
    def test_forced_refresh_gives_up_in_time(self):
        """The real refresh(): a user action's refresh that runs out of time
        lets go of the list, so polling carries on, and waits for a poll that
        never answers only until its own time is up."""
        src = PAGES["index.html"].replace("\r\n", "\n")
        defs = [(ROOT / "static" / "filelinks.js").read_text(encoding="utf-8"),
                re.search(r"^let _refreshInFlight = .*$", src, re.M).group(0), *(top_level_function(src, f) for f in ("refresh", "placeRows", "paintList", "listExtras")),
                *(re.search(rf"^(?:const|let) {v} = .*$", src, re.M).group(0) for v in ("LISTED_ORDER", "listHovered", "_listPaintedAt"))]
        out = subprocess.run([NODE, "-e", REAL_REFRESH_JS % "\n".join(defs)], capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        took, locked, view = r["gaveUp"]
        self.assertLess(took, 1000)
        self.assertFalse(locked, "the list lock is released")
        self.assertEqual(view, "", "running out of time is not shown as an error in the list")
        self.assertEqual(r["resumed"], ["new"], "the next poll still updates the list")
        self.assertLess(r["waitedBehindHung"], 1000)


REAL_REFRESH_JS = r"""
let ALL_ROWS = [], DISPLAYED_ORDER = [], DISPLAYED_WORKFLOW = new Map(), SELECTED_SID = null;
let _projTs = Date.now() + 1e9, PROJECTS = [], _projFailed = false, SELECTED_PROJECT = null;
const selectInteracting = () => false, workflowOf = () => '', renderRows = () => {}, renderDetail = () => {};
const pdSyncTitles = () => {};   // the panels' titles (#154) are not here
const attFillSizes = () => {};   // a balloon's file chips' sizes are not here
const toast = () => {}, esc = s => String(s);
const VIEW = { matches: () => false, innerHTML: '' };
const $ = () => VIEW;
globalThis.document = { hidden: false, getElementById: () => null, body: { classList: { contains: () => false } } };
const pdById = id => document.getElementById(id);   // the panels' lookup refresh() uses on a failed poll
let ANSWER = false;
// The task list: answers only once ANSWER is set; otherwise fails when aborted.
const api = (url, opts) => new Promise((resolve, reject) => {
  if (ANSWER) return resolve([{ sessionId: 'new' }]);
  if (opts && opts.signal) opts.signal.addEventListener('abort', () => reject(opts.signal.reason));
});
// refresh() reads the task list through its feed (the delta-aware list fetch); here the feed is the stub above.
const SESS_FEED = { get: (url, opts) => api(url, opts) };
%s
// Node does not stay up for AbortSignal.timeout's timer alone; a browser tab does.
setInterval(() => {}, 1000);
(async () => {
  const out = {};
  let t0 = Date.now();
  await refresh({ now: true, until: Date.now() + 300 });
  out.gaveUp = [Date.now() - t0, _refreshInFlight, VIEW.innerHTML];
  ANSWER = true; await refresh(); out.resumed = ALL_ROWS.map(r => r.sessionId);
  ANSWER = false; refresh();          // a poll that never answers
  t0 = Date.now();
  await refresh({ now: true, until: Date.now() + 300 });
  out.waitedBehindHung = Date.now() - t0;
  console.log(JSON.stringify(out));
  process.stdout.write('', () => process.exit(0));
})().catch(e => { console.error(e); process.exit(1); });
"""


if __name__ == "__main__":
    unittest.main()

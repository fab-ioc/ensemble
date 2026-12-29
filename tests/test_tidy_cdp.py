"""The screens of a tidy-up (#539) in a real Chrome: prepare, look, change one
line, answer a question, approve, find a document in the archive, restore it
from the file view and from a Workspace tab, empty the archive.

    python3 -m pytest -q tests/test_tidy_cdp.py
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import dashboard  # noqa: E402
import test_tidy_hub  # noqa: E402
import tidy  # noqa: E402
import tidy_hub  # noqa: E402
from test_tidy_read import Model  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tests.live_browser import NODE, Browser  # noqa: E402

DLG = "document.querySelector('.td-dlg')"


@unittest.skipUnless(NODE and chrome_profile.CHROME, "node and Chrome are needed")
class Screens(test_tidy_hub._Hub):
    def setUp(self):
        super().setUp()
        hub = dashboard.HubServer(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=hub.serve_forever, daemon=True).start()
        self.addCleanup(hub.server_close)
        self.addCleanup(hub.shutdown)
        self.url = f"http://127.0.0.1:{hub.server_address[1]}"
        own = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)     # Chrome may still write as it ends
        self.addCleanup(own.cleanup)
        self.b = Browser(own.name)
        self.addCleanup(self.b.quit)
        self.model = Model()
        self.use(self.model)

    def tree(self, size=None):
        t = self.b.tab(self.url + "/", size=size)
        self.b.until(t, "window.ensBooted === true", 40)
        self.b.ev(t, f"SELECTED_PROJECT = {json.dumps(self.pid)}; PROJECT_TAB = 'workspace'; renderRows(); 1")
        self.b.until(t, "!!document.querySelector('.td-in')")
        return t

    def press(self, t, sel):
        self.b.until(t, f"(e => !!e && !e.disabled)(document.querySelector({json.dumps(sel)}))")
        self.b.ev(t, f"document.querySelector({json.dumps(sel)}).click(); 1")

    def says(self, t, words, where=DLG):
        self.b.until(t, f"(({where} || {{}}).innerText || '').includes({json.dumps(words)})")

    def put_away(self):
        self.model.judge["#5 Speed"] = "out | detail"
        for n in ("#1 Inbox.md", "#5 Speed.md", "#6 Old.md"):
            self.doc(n)
        self.model.judge["#6 Old"] = "out | detail"
        self.assertEqual(self.prepared(self.model)["error"], "")
        tidy_hub.approve(self.project, tidy_hub.proposal(self.pid)["digest"])
        return {r["rel"]: r["path"] for r in tidy.archived(str(self.docs))}

    def test_from_the_button_to_undo(self):
        self.doc("#1 Inbox.md")
        self.doc("#5 Speed.md", "\n".join(f"Line {i} says how fast." for i in range(60)))
        t = self.tree()
        self.press(t, ".td-in")
        self.says(t, "2 documents to read")
        self.press(t, ".td-dlg [data-td=prepare]")
        self.says(t, "Nothing has changed yet")
        self.assertTrue((self.docs / "#5 Speed.md").exists())
        # a line made obsolete far down: what was in sight stays there
        rows = "[...document.querySelectorAll('.td-dlg [data-td=obsolete]')]"
        self.press(t, ".td-dlg details summary")            # a subject's lines are folded
        self.b.until(t, f"{rows}.length === 60")
        self.b.ev(t, f"{rows}[40].scrollIntoView({{block: 'center'}}); window.keep = {rows}[38].closest('[data-l]').dataset.l; "
                     "window.topOf = () => document.querySelector(`.td-dlg [data-l=\"${keep}\"]`).getBoundingClientRect().top; window.was = topOf(); "
                     f"{rows}[40].click(); 1")
        self.b.until(t, f"{rows}.length === 59 && !document.querySelector('.td-dlg [data-td=approve]').disabled")
        self.assertLess(abs(self.b.ev(t, "topOf() - was")), 60)
        # the question
        self.press(t, ".td-dlg [data-td=ask]")
        self.b.ev(t, "(x => { x.value = 'This one.'; x.dispatchEvent(new Event('input', {bubbles: true})); })(document.querySelector('.td-answer textarea')); 1")
        self.press(t, ".td-dlg [data-td=send]")
        self.b.until(t, "!document.querySelector('.td-answer') && !/being written/.test(document.querySelector('.td-dlg').innerText)")
        self.assertEqual(tidy_hub.proposal(self.pid)["questions"][0]["answer"], "This one.")
        self.press(t, ".td-dlg [data-td=approve]")
        self.says(t, "Tidied up.")
        self.assertFalse((self.docs / "#5 Speed.md").exists())
        self.press(t, ".td-dlg [data-td=undo]")
        self.says(t, "Everything is back in its place.")
        self.assertTrue((self.docs / "#5 Speed.md").exists())

    def test_the_cost_is_said_before_the_first_press(self):
        for n in range(8):
            self.doc(f"#{n + 1} Long.md", "word " * 92_500)                 # 3.7 million characters
        for size in ((1280, 900), (390, 844)):
            t = self.tree(size)
            self.press(t, ".td-in")
            self.says(t, "about 20 dollars of usage, worked out from the amount to read")
            self.assertTrue(self.b.ev(t, f"!!{DLG}.querySelector('[data-td=prepare]')"))
            self.assertFalse(self.b.ev(t, f"{DLG}.scrollWidth > {DLG}.clientWidth"))
        self.assertEqual(self.model.calls if hasattr(self.model, "calls") else [], [])

    def test_a_long_documentation_opens_at_once(self):
        lines = "".join(f"- Line {n} of the work, as #{n % 900 + 1} left it, with some more words to read and one more\n" for n in range(1, 6001))
        (self.home / "ROADMAP.md").write_text("# Motors\n\n## Decisions in force\n\n" + lines, encoding="utf-8")
        t = self.tree((1280, 900))
        self.b.until(t, "!!taskRefCtx('')")                                 # the projects a number is read in are there
        took = self.b.ev(t, "(async () => { const j = await api('/api/roadmap?project=' + SELECTED_PROJECT); "
                            "const a = performance.now(); mdToHtml(j.text); return performance.now() - a; })()")
        self.assertLess(took, 1500)
        self.press(t, "[data-roadmap]")
        self.b.until(t, "document.querySelectorAll('#rm-panel .rm-doc li').length === 6000")
        self.assertEqual(self.b.ev(t, "getComputedStyle(document.querySelector('#rm-panel .rm-doc > ul')).contentVisibility"), "auto")

    def test_an_undo_that_misses_a_file_says_so(self):
        self.doc("#5 Speed.md")
        self.assertEqual(self.prepared(self.model)["error"], "")
        t = self.tree()
        self.press(t, ".td-note [data-td=open]")
        self.press(t, ".td-dlg [data-td=approve]")
        self.says(t, "Tidied up.")
        kept = tidy.archived(str(self.docs))
        self.assertEqual([r["rel"] for r in kept], ["#5 Speed.md"])
        os.unlink(kept[0]["path"])
        self.press(t, ".td-dlg [data-td=undo]")
        self.says(t, "Undone, but not everything is back in its place.")
        self.says(t, "#5 Speed.md")

    def test_what_was_left_out_or_went_wrong_is_said(self):
        self.doc("#5 Speed.md", "The password: Sonnenschein opens it")
        real = tidy_hub.proposal
        with_none = lambda pid: (lambda p: p and {**p, "unread": ["README.md"], "said": {**p["said"], "P9": {
            **next(iter(p["said"].values())), "text": "Thanks a lot", "label": "P9", "rel": "", "v": "out", "reason": "none", "by": ""}}})(real(pid))
        self.assertEqual(self.prepared(self.model)["error"], "")
        with mock.patch.object(tidy_hub, "proposal", with_none):
            t = self.tree()
            self.press(t, ".td-note [data-td=open]")
            self.says(t, "1 file could not be read this time")
            self.says(t, "1 line may hold a password")
            self.press(t, "#td-t-out")
            self.says(t, "Messages with no lasting decision")
            self.says(t, "Thanks a lot")
        page = lambda last: self.b.ev(t, "(async () => { const g = window.fetch; window.fetch = async (...a) => { const r = await g(...a); if (!/api\\/tidy\\?/.test(String(a[0].url || a[0]))) return r;"
                                         f" const s = await r.json(); return new Response(JSON.stringify({{...s, proposal: null, running: '', last: {{at: Date.now() / 1000 + 5, error: '', ...{json.dumps(last)}}}}}), "
                                         "{status: 200, headers: {'Content-Type': 'application/json'}}); }; WS_VIEWS.forEach(v => tidyDocs.load(v)); return 1; })()")
        page({"kind": "empty", "emptied": {"deleted": 0, "stayed": 0, "problems": ["a.md: Permission denied"]}})
        self.says(t, "Not deleted from the archive: a.md: Permission denied.", "document.querySelector('.td-note')")

    def test_stop_ends_the_run_and_leaves_everything(self):
        self.doc("#5 Speed.md")
        at_work, on = threading.Event(), threading.Event()
        self.addCleanup(on.set)

        def slow(*a):
            at_work.set()
            on.wait(30)
            return self.model(*a)
        self.use(slow)
        t = self.tree()
        self.press(t, ".td-in")
        self.press(t, ".td-dlg [data-td=prepare]")
        self.assertTrue(at_work.wait(20))
        self.press(t, ".td-dlg [data-td=stop]")
        self.assertTrue(tidy_hub.JOB._stop.wait(10))
        on.set()                                # the answer under way comes; no other is asked for
        self.b.until(t, "!document.querySelector('.td-dlg [data-td=stop]')")
        self.assertEqual(len(self.model.calls), 1)
        self.assertIsNone(tidy_hub.proposal(self.pid))
        self.assertTrue((self.docs / "#5 Speed.md").exists())
        self.assertEqual(self.b.ev(t, DLG + ".querySelector('.td-bad').innerText"), "Stopped.")

    def test_restore_in_the_file_view_goes_to_the_document(self):
        paths = self.put_away()
        self.b.close(self.tree())               # the dashboard gives the browser its key
        t = self.b.tab(f"{self.url}/fileview?path={quote(paths['#5 Speed.md'])}")
        self.b.until(t, "document.readyState === 'complete' && !!document.querySelector('#fv-chg button')")
        self.says(t, "In the archive since", "document.querySelector('#fv-chg')")
        self.press(t, "#fv-chg button")
        self.b.until(t, f"new URLSearchParams(location.search).get('path') === {json.dumps(str(self.docs / '#5 Speed.md'))}")
        self.says(t, "Some words.", "document.querySelector('main')")
        self.assertTrue((self.docs / "#5 Speed.md").exists())
        self.b.close(t)
        # in a Workspace tab: the document's tab in place of the archive's
        t = self.tree()
        self.b.ev(t, f"window.V = [...WS_VIEWS.values()][0]; wsOpenTab(V, {json.dumps(paths['#6 Old.md'])}); 1")
        in_tab = "[...document.querySelectorAll('iframe')].map(f => f.contentDocument && f.contentDocument.querySelector('#fv-chg button')).find(x => x)"
        self.b.until(t, f"!!({in_tab})")
        self.b.ev(t, f"({in_tab}).click(); 1")
        self.b.until(t, f"JSON.stringify(V.tabs.map(x => x.path)) === {json.dumps(json.dumps([str(self.docs / '#6 Old.md')], ensure_ascii=False, separators=(',', ':')))}")
        self.assertFalse(self.b.ev(t, "!!V.tabs[0].gone404"))

    def test_the_archive_is_searched_and_emptied_on_a_phone(self):
        self.put_away()
        t = self.tree(size=(390, 844))
        self.press(t, ".td-ah")
        self.b.until(t, "document.querySelectorAll('.td-arch .td-row').length === 3")
        self.b.ev(t, "(x => { x.focus(); x.value = 'speed'; x.dispatchEvent(new Event('input', {bubbles: true})); })(document.querySelector('.td-arch input')); 1")
        self.b.until(t, "document.querySelectorAll('.td-arch .td-row').length === 1")
        self.b.ev(t, "WS_VIEWS.forEach(v => wsPaintTree(v)); 1")
        self.assertTrue(self.b.ev(t, "(x => document.activeElement === x && x.value === 'speed')(document.querySelector('.td-arch input'))"))
        self.press(t, ".td-arch [data-td=empty]")
        self.says(t, "2 entries are deleted", "document.querySelector('.td-dlg.small')")
        self.says(t, "Also delete the document the Roadmap names", "document.querySelector('.td-dlg.small')")
        self.assertLessEqual(self.b.ev(t, "document.documentElement.scrollWidth"), 390)
        self.press(t, ".td-dlg.small [data-x=yes]")
        self.b.until(t, "/Archive\\s*1$/.test(document.querySelector('.td-ah').innerText.trim())")
        self.assertEqual([r["rel"] for r in tidy.archived(str(self.docs))], ["#1 Inbox.md"])


if __name__ == "__main__":
    unittest.main()

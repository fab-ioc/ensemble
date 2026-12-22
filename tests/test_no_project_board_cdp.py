"""A task in no project has no Board (ED-507, P552): not in the computer's
tool strip, not in a phone's tabs. A Board left open closes there and the
conversation has its width (a phone shows Chat); back in a project it is where
it was, open again if it was. Skipped without Node or Chrome."""
from __future__ import annotations

import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

import chatroom
import dashboard
from tests import live_browser, test_tool_strip
from tests.test_middle import CHROME, NODE

HAS = "PD.dock.title('board') != null"
READY = "typeof PD === 'object' && !!PD.dock && document.body.classList.contains('po-dock') && ALL_ROWS.length > 2"


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class NoBoardOutsideAProject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        test_tool_strip.start_hub(cls, "ens-noboard-")
        ok, room, err = dashboard.create_task("Compare three note apps", "Compare them.", "", [{"agent": "claude"}])
        assert ok, err
        chatroom.update_room({**room, "launched": True})
        cls.loose = room["id"]
        cls.srv = getattr(cls, "srv", None) or ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.srv.server_close)
        cls.addClassCleanup(cls.srv.shutdown)
        cls.shots = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.shots.cleanup)
        cls.b = live_browser.Browser(cls.shots.name)
        cls.addClassCleanup(cls.b.quit)

    def open(self, room, size=(1440, 900), before=""):
        t = self.b.tab(f"http://127.0.0.1:{self.srv.server_address[1]}/?task={room}", before=before, size=size)
        self.addCleanup(self.b.close, t)
        self.b.until(t, f"{READY} && (rowBySid(SELECTED_SID) || {{}}).roomId === '{room}'")
        return t

    def go(self, t, room):
        self.b.ev(t, f"openDetail(ALL_ROWS.find(r => r.roomId === '{room}').sessionId)")
        self.b.until(t, f"(rowBySid(SELECTED_SID) || {{}}).roomId === '{room}'")

    def test_a_computer(self):
        t = self.open(self.task)
        self.b.until(t, HAS)
        order = self.b.ev(t, "PD.dock.layout().auto.map(a => a.id)")
        self.assertIn("board", order)
        self.b.ev(t, "PD.dock.openFly('board')")
        self.b.until(t, "localStorage.getItem('cd-tool-open') === 'board'")
        width = "PD.els['po-chat'].getBoundingClientRect().width || pdById('detail-panel').getBoundingClientRect().width"
        narrow = self.b.ev(t, width)
        self.go(t, self.loose)
        self.b.until(t, "!(" + HAS + ") && !PD.dock.flyOpen()")
        self.b.until(t, f"({width}) > {narrow} + 100")
        self.assertFalse(self.b.ev(t, "!!document.querySelector('#po-dock [data-dk-tab=board], #po-dock [data-dk-auto=board]')"))
        self.assertNotIn("board", self.b.ev(t, "[...PD.dock.panels ? [] : [], ...PD_IDS.filter(id => PD.dock.title(id) != null)]"))
        # The page closed it, not the person: it is still the tool to open again.
        self.b.ev(t, "new Promise(r => setTimeout(r, 300))")
        self.assertEqual(self.b.ev(t, "localStorage.getItem('cd-tool-open')"), "board")
        self.go(t, self.task)
        self.b.until(t, HAS + " && PD.dock.flyOpen() === 'board'")
        self.assertEqual(self.b.ev(t, "PD.dock.layout().auto.map(a => a.id)"), order)

    def test_back_in_a_project_a_board_that_was_closed_stays_closed(self):
        t = self.open(self.loose, before="localStorage.removeItem('cd-tool-open')")
        self.assertFalse(self.b.ev(t, HAS))
        self.b.ev(t, "PD.dock.openFly('changes')")
        self.go(t, self.task)
        self.b.until(t, HAS)
        self.assertEqual(self.b.ev(t, "PD.dock.flyOpen()"), "changes")
        self.b.ev(t, "PD.dock.closeFly()")
        self.go(t, self.loose)
        self.b.until(t, "!(" + HAS + ")")
        self.go(t, self.task)
        self.b.until(t, HAS)
        self.assertFalse(self.b.ev(t, "PD.dock.flyOpen()"))

    def test_a_kept_layout_with_the_board_docked(self):
        t = self.open(self.task)
        self.b.until(t, HAS)
        self.b.ev(t, "PD.dock.pin('board'); PD.dock.activate('board')")
        self.b.until(t, "!PD.dock.isAuto('board')")
        self.b.ev(t, "new Promise(r => setTimeout(r, 600))")
        # The page loaded on a task in no project with that layout kept.
        t2 = self.open(self.loose)
        self.b.until(t2, "!(" + HAS + ")")
        self.go(t2, self.task)
        self.b.until(t2, HAS + " && !PD.dock.isAuto('board') && PD.dock.isVisible('board')")
        self.b.ev(t2, "PD.dock.setViewMode('board', 'unpinned'); PD.dock.closeFly()")
        self.b.ev(t2, "new Promise(r => setTimeout(r, 600))")

    def test_a_phone(self):
        tabs = "[...document.querySelectorAll('#po-dock [data-dk-tab]')].map(e => e.dataset.dkTab)"
        t = self.open(self.task, (390, 844))
        self.b.until(t, tabs + ".includes('board')")
        order = self.b.ev(t, tabs)
        self.b.ev(t, "PD.dock.activate('board')")
        self.go(t, self.loose)
        self.b.until(t, "!" + tabs + ".includes('board')")
        self.assertEqual(self.b.ev(t, tabs), [x for x in order if x != "board"])
        self.assertEqual(self.b.ev(t, "PD.dock.frontOf('po-chat')"), "po-chat")
        self.go(t, self.task)
        self.b.until(t, tabs + ".includes('board')")
        self.assertEqual(self.b.ev(t, tabs), order)
        self.assertEqual(self.b.ev(t, "PD.dock.frontOf('po-chat')"), "po-chat")


if __name__ == "__main__":
    unittest.main()

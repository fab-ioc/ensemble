"""The computer's own folder window, and a missing folder made only after
asking (GitHub issue 77).

* folder_picker: which picker a computer has (macOS, Windows, Linux with or
  without a display), the command line each one runs (nothing typed goes
  inside a script), what it said (chosen, cancelled, refused, failed), a
  window left open (timeout), and one window at a time (busy);
* the hub: GET /api/config says ``folderPicker`` only to a page opened on
  this computer; POST /api/folder/pick is for that page only and passes the
  picker's answer on;
* the gate: a code folder typed by hand that is not there is not made by
  /api/projects/new, po-from-session or the projects root in Settings until
  the request says ``makeFolder: true``; a name with no folder still makes
  its home without asking.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import dashboard  # noqa: E402
import folder_picker  # noqa: E402
from test_make_po import Hub, PORT  # noqa: E402


def which(*have):
    return lambda name: f"/usr/bin/{name}" if name in have else None


class WhichPicker(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {}, clear=False)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("ENSEMBLE_FOLDER_PICKER", None)

    def test_macos_and_windows(self):
        self.assertEqual(folder_picker.tool("darwin", which("osascript")), "osascript")
        self.assertEqual(folder_picker.tool("darwin", which()), "")
        self.assertEqual(folder_picker.tool("win32", which("powershell")), "powershell")
        self.assertEqual(folder_picker.tool("win32", which("pwsh")), "powershell")
        self.assertEqual(folder_picker.tool("win32", which()), "")

    def test_linux_needs_a_display_and_a_picker(self):
        shown = {"DISPLAY": ":0"}
        none = lambda: {}  # noqa: E731
        self.assertEqual(folder_picker.tool("linux", which("zenity", "kdialog"), shown, none), "zenity")
        self.assertEqual(folder_picker.tool("linux", which("kdialog"), {"WAYLAND_DISPLAY": "wayland-0"}, none), "kdialog")
        self.assertEqual(folder_picker.tool("linux", which(), shown, none), "")
        self.assertEqual(folder_picker.tool("linux", which("zenity"), {}, none), "", "no display: no Browse")
        # A hub started by systemd has no DISPLAY of its own: the session's is used.
        self.assertEqual(folder_picker.tool("linux", which("zenity"), {}, lambda: {"DISPLAY": ":1"}), "zenity")

    def test_turned_off(self):
        os.environ["ENSEMBLE_FOLDER_PICKER"] = "none"
        self.assertEqual(folder_picker.tool("darwin", which("osascript")), "")

    def test_the_session_display_is_read_once_a_minute(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(returncode=0, stdout="PATH=/bin\nDISPLAY=:0\nXAUTHORITY=/run/x\nWAYLAND_DISPLAY=\n")

        with mock.patch.dict(folder_picker._SESSION_ENV, {"at": 0.0, "env": {}}):
            self.assertEqual(folder_picker._session_env(1000.0, run), {"DISPLAY": ":0", "XAUTHORITY": "/run/x"})
            folder_picker._session_env(1030.0, run)
            self.assertEqual(len(calls), 1)
            folder_picker._session_env(1061.0, run)
            self.assertEqual(len(calls), 2)


class CommandLines(unittest.TestCase):
    TRICK = '/tmp/a" & do shell script "rm -rf ~'

    def test_what_typed_is_an_argument_never_script(self):
        mac = folder_picker.command("osascript", self.TRICK)
        self.assertEqual(mac[:2], ["osascript", "-e"])
        self.assertNotIn(self.TRICK, mac[2])
        self.assertEqual(mac[-1], self.TRICK)
        win = folder_picker.command("powershell", self.TRICK, which=which("powershell"))
        self.assertNotIn(self.TRICK, " ".join(win))
        self.assertEqual(folder_picker.env_for("powershell", self.TRICK)["ENSEMBLE_PICK_START"], self.TRICK)
        self.assertEqual(folder_picker.command("powershell", "", which=which("pwsh"))[0], "pwsh")

    def test_linux(self):
        with tempfile.TemporaryDirectory() as d:
            z = folder_picker.command("zenity", d)
            self.assertEqual(z[:3], ["zenity", "--file-selection", "--directory"])
            self.assertEqual(z[-1], f"--filename={d}{os.sep}", "zenity opens inside a folder that ends in /")
        self.assertEqual(folder_picker.command("kdialog", "/x"), ["kdialog", "--title", folder_picker.TITLE,
                                                                 "--getexistingdirectory", "/x"])
        with self.assertRaises(ValueError):
            folder_picker.command("finder", "/x")


class WhatItSaid(unittest.TestCase):
    def test_chosen(self):
        self.assertEqual(folder_picker.read_result("zenity", 0, "/home/me/code\n", ""), {"state": "chosen", "path": "/home/me/code"})
        self.assertEqual(folder_picker.read_result("osascript", 0, "/Users/me/code/\n", ""), {"state": "chosen", "path": "/Users/me/code"})
        self.assertEqual(folder_picker.read_result("osascript", 0, "/\n", ""), {"state": "chosen", "path": "/"})
        self.assertEqual(folder_picker.read_result("powershell", 0, "C:\\work\\x", ""), {"state": "chosen", "path": "C:\\work\\x"})

    def test_cancelled(self):
        for kind, code, err in (("zenity", 1, ""), ("kdialog", 1, ""), ("powershell", 1, ""),
                                ("osascript", 1, "execution error: User canceled. (-128)")):
            with self.subTest(kind=kind):
                self.assertEqual(folder_picker.read_result(kind, code, "", err), {"state": "cancelled"})

    def test_a_cancel_with_desktop_warnings_is_still_a_cancel(self):
        # zenity 4.2 writes GTK/Adwaita warnings on stderr even when the person
        # just cancels: no red "could not open" line for that.
        warn = ("(zenity:4242): Adwaita-WARNING **: 10:00:00.000: Using GtkSettings:gtk-application-prefer-dark-theme "
                "with libadwaita is unsupported. Please use AdwStyleManager:color-scheme instead.\n"
                "(zenity:4242): Gtk-WARNING **: 10:00:00.001: Theme parser error: gtk.css:1:0: Failed to import\n")
        self.assertEqual(folder_picker.read_result("zenity", 1, "", warn), {"state": "cancelled"})
        self.assertEqual(folder_picker.read_result("kdialog", 1, "", "qt.qpa.wayland: Wayland does not support QWindow::requestActivate()"),
                         {"state": "cancelled"})
        for kind, err in (("zenity", "Gtk-WARNING **: cannot open display: :9"), ("zenity", "Failed to open display"),
                          ("kdialog", "qt.qpa.xcb: could not connect to display :9")):
            with self.subTest(kind=kind, err=err):
                self.assertEqual(folder_picker.read_result(kind, 1, "", err)["state"], "failed")

    def test_failed(self):
        r = folder_picker.read_result("osascript", 1, "", "Not authorized to send Apple events to Finder. (-1743)")
        self.assertEqual(r["state"], "failed")
        self.assertIn("Privacy & Security › Automation", r["error"])
        r = folder_picker.read_result("zenity", 1, "", "Gtk-WARNING: cannot open display: :9")
        self.assertEqual(r, {"state": "failed", "error": "The folder window could not open on this computer's screen."})
        r = folder_picker.read_result("zenity", 255, "", "\nsomething odd\nmore")
        self.assertEqual(r, {"state": "failed", "error": "The folder window could not open: something odd"})


class Pick(unittest.TestCase):
    def test_none_on_this_computer(self):
        r = folder_picker.pick("/x", kind="")
        self.assertEqual(r["state"], "failed")
        self.assertIn("Type the path", r["error"])

    def test_a_chosen_folder_and_the_start(self):
        seen = {}

        def run(cmd, **kw):
            seen.update(cmd=cmd, timeout=kw["timeout"], stdin=kw["stdin"])
            return SimpleNamespace(returncode=0, stdout="/home/me/picked\n", stderr="")

        with tempfile.TemporaryDirectory() as d:
            r = folder_picker.pick(os.path.join(d, "not-yet"), kind="kdialog", run=run, timeout=7)
            self.assertEqual(r, {"state": "chosen", "path": "/home/me/picked"})
            self.assertEqual(seen["cmd"][-1], d, "a start that is not there opens at its parent")
        self.assertEqual((seen["timeout"], seen["stdin"]), (7, subprocess.DEVNULL))
        self.assertFalse(folder_picker.is_open())

    def test_powershell_opens_no_console_window(self):
        seen = []

        def run(cmd, **kw):
            seen.append((cmd[0], kw.get("creationflags")))
            return SimpleNamespace(returncode=1, stdout="", stderr="")

        with mock.patch.object(folder_picker, "_NO_WINDOW", 0x08000000):
            folder_picker.pick("", kind="powershell", run=run)
            folder_picker.pick("", kind="zenity", run=run)
        self.assertEqual([f for _, f in seen], [0x08000000, 0], "CREATE_NO_WINDOW for PowerShell only")
        self.assertEqual(folder_picker._NO_WINDOW if os.name == "nt" else 0, getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def test_left_open_or_not_there(self):
        def late(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])

        r = folder_picker.pick("", kind="kdialog", run=late, timeout=300)
        self.assertEqual(r, {"state": "timeout", "error": "The folder window was closed after 5 minutes without a choice."})
        self.assertEqual(folder_picker._minutes(50), "1 minute")

        def gone(cmd, **kw):
            raise FileNotFoundError(2, "No such file or directory")

        r = folder_picker.pick("", kind="kdialog", run=gone)
        self.assertEqual(r, {"state": "failed", "error": "The folder window could not open: No such file or directory"})
        self.assertFalse(folder_picker.is_open())

    def test_one_window_at_a_time(self):
        opened, release = threading.Event(), threading.Event()

        def run(cmd, **kw):
            opened.set()
            release.wait(5)
            return SimpleNamespace(returncode=1, stdout="", stderr="")

        first = {}
        t = threading.Thread(target=lambda: first.update(folder_picker.pick("", kind="kdialog", run=run)))
        t.start()
        self.assertTrue(opened.wait(5))
        self.assertTrue(folder_picker.is_open())
        second = folder_picker.pick("", kind="kdialog", run=run)
        self.assertEqual(second["state"], "busy")
        self.assertIn("open already", second["error"])
        release.set()
        t.join(5)
        self.assertEqual(first, {"state": "cancelled"})
        self.assertEqual(folder_picker.pick("", kind="kdialog", run=lambda c, **k: SimpleNamespace(
            returncode=1, stdout="", stderr=""))["state"], "cancelled", "free again after the first one closed")


class FolderMissing(unittest.TestCase):
    def test_which_folders_count_as_missing(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a-file").write_text("x")
            self.assertEqual(dashboard.folder_missing(d), "")
            self.assertEqual(dashboard.folder_missing(str(Path(d) / "a-file")), "")
            self.assertEqual(dashboard.folder_missing(str(Path(d) / "new" / "..")), "")
            self.assertEqual(dashboard.folder_missing(f"  {d}/new/x/  "), os.path.normpath(f"{d}/new/x"))
        self.assertEqual(dashboard.folder_missing("relative/x"), "", "register_project refuses it")
        self.assertEqual(dashboard.folder_missing(""), "")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(dashboard, "PROJECTS_ROOT", Path(d)):
            (Path(d) / "there").mkdir()
            self.assertEqual(dashboard.folder_missing("typo"), str(Path(d) / "typo"), "a plain name is in the projects root")
            self.assertEqual(dashboard.folder_missing("there"), "")

    def test_why_it_could_not_be_made(self):
        self.assertEqual(dashboard.folder_make_error("/x", PermissionError(13, "Permission denied")),
                         "/x could not be made: no permission. Choose another folder.")
        self.assertEqual(dashboard.folder_make_error("/x", OSError(30, "Read-only file system")),
                         "/x could not be made: read-only file system. Choose another folder.")


class TheHub(Hub):
    """The endpoints, through the Handler the way test_make_po calls it."""

    def request(self, method, url, body=None, client="127.0.0.1", host=f"127.0.0.1:{PORT}", extra=None):
        raw = json.dumps(body).encode() if body is not None else b""
        h = dashboard.Handler.__new__(dashboard.Handler)
        h.path, h.command, h.request_version = url, method, "HTTP/1.1"
        h.requestline = f"{method} {url} HTTP/1.1"
        h.headers = {"Content-Length": str(len(raw)), "Content-Type": "application/json", "Host": host, **(extra or {})}
        h.rfile, h.wfile = io.BytesIO(raw), io.BytesIO()
        h.client_address = (client, 50000)
        h.server = SimpleNamespace(server_address=("127.0.0.1", PORT))
        h.log_message = lambda *a: None
        getattr(h, f"do_{method}")()
        head, _, payload = h.wfile.getvalue().partition(b"\r\n\r\n")
        return int(head.split(b" ", 2)[1]), json.loads(payload or b"{}")

    # ---- GET /api/config

    def test_the_page_here_is_told_its_picker_a_page_elsewhere_is_not(self):
        with mock.patch.object(folder_picker, "tool", lambda: "zenity"):
            status, cfg = self.request("GET", "/api/config")
            self.assertEqual((status, cfg["folderPicker"]), (200, "zenity"))
            # Through a proxy on this computer (tailscale serve), or from another
            # computer, with the access token: the page is elsewhere.
            with mock.patch.object(dashboard, "ACCESS_TOKEN", "tok-1"):
                for client, extra in (("127.0.0.1", {"X-Forwarded-For": "100.64.0.9"}), ("100.64.0.9", {})):
                    status, cfg = self.request("GET", "/api/config", client=client, extra={"X-Ensemble-Token": "tok-1", **extra})
                    self.assertEqual((status, cfg["folderPicker"]), (200, ""), client)

    # ---- POST /api/folder/pick

    def test_pick_is_for_the_page_on_this_computer(self):
        picked = []
        with mock.patch.object(folder_picker, "pick", lambda start: picked.append(start) or {"state": "chosen", "path": "/p"}):
            with mock.patch.object(dashboard, "ACCESS_TOKEN", "tok-1"), \
                    mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: ""):
                status, out = self.request("POST", "/api/folder/pick", {"start": "/x"}, client="100.64.0.9",
                                           extra={"X-Ensemble-Token": "tok-1"})
            self.assertEqual((status, out.get("error")), (403, "loopback_only"), "another computer, even with the token")
            status, out = self.request("POST", "/api/folder/pick", {"start": "/x"})
            self.assertEqual((status, out.get("error")), (403, "page_only"), "a program here that is not the page")
            self.assertEqual(picked, [])
            with mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: ""):
                self.assertEqual(self.request("POST", "/api/folder/pick", {"start": "/x"}), (200, {"state": "chosen", "path": "/p"}))
                self.request("POST", "/api/folder/pick", {"start": "relative"})
                self.request("POST", "/api/folder/pick", {"start": 7})
                self.request("POST", "/api/folder/pick", {})
        self.assertEqual(picked, ["/x", str(self.root), str(self.root), str(self.root)])

    def test_cancel_and_timeout_pass_through(self):
        with mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: ""):
            for said in ({"state": "cancelled"}, {"state": "timeout", "error": "closed"}, {"state": "busy", "error": "open"}):
                with mock.patch.object(folder_picker, "pick", lambda start, said=said: said):
                    self.assertEqual(self.request("POST", "/api/folder/pick", {"start": "/x"}), (200, said))

    # ---- the gate

    def test_new_project_asks_before_making_a_typed_folder(self):
        code = self.base / "code" / "engine"
        status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": str(code)})
        self.assertEqual((status, out), (409, {"error": "folder_missing", "message": "This folder does not exist. Make it?",
                                               "folder": str(code)}))
        self.assertFalse(code.exists())
        self.assertEqual(dashboard.load_projects(), [])
        for no in (False, "true", 1):
            status, _ = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": str(code), "makeFolder": no})
            self.assertEqual(status, 409, no)
        self.assertFalse(code.exists())
        status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": str(code), "makeFolder": True})
        self.assertEqual(status, 200, out)
        self.assertTrue((code / ".git").is_dir())

    def test_a_folder_that_is_there_and_a_name_alone_need_no_asking(self):
        status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": str(self.work)})
        self.assertEqual(status, 200, out)
        status, out = self.call_url("/api/projects/new", {"name": "Gearbox", "kind": "code", "path": ""})
        self.assertEqual(status, 200, out)
        self.assertTrue((self.root / "Gearbox").is_dir(), "a derived home is made without asking")

    def test_po_from_session_asks_too(self):
        code = self.base / "code" / "engine"
        status, out = self.call({**self.session(), "name": "Engine", "kind": "code", "path": str(code)})
        self.assertEqual((status, out.get("error"), out.get("folder")), (409, "folder_missing", str(code)))
        self.assertFalse(code.exists())
        self.nothing_left()
        status, out = self.call({"fresh": "claude", "name": "Engine", "kind": "code", "path": str(code)})
        self.assertEqual((status, out.get("error")), (409, "folder_missing"))
        self.nothing_left()
        status, out = self.call({**self.session(), "name": "Engine", "kind": "code", "path": str(code), "makeFolder": True})
        self.assertEqual(status, 200, out)
        self.assertTrue(code.is_dir())

    def test_a_plain_name_typed_is_asked_about_too(self):
        # register_project reads a plain name as a folder in the projects root.
        status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": "typo"})
        self.assertEqual((status, out.get("error"), out.get("folder")), (409, "folder_missing", str(self.root / "typo")))
        self.assertFalse((self.root / "typo").exists())
        status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": "typo", "makeFolder": True})
        self.assertEqual(status, 200, out)
        self.assertTrue((self.root / "typo" / ".git").is_dir())

    def test_dots_never_make_a_folder_on_the_way(self):
        # /x/ghost/.. is /x, which is there: no question, and ghost is not made.
        other = self.base / "other"
        other.mkdir()
        status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": f"{other}/ghost/.."})
        self.assertEqual(status, 200, out)
        self.assertFalse((other / "ghost").exists())
        status, out = self.call({**self.session(), "name": "Gearbox", "kind": "code", "path": f"{self.work}/ghost/.."})
        self.assertEqual(status, 200, out)
        self.assertFalse((self.work / "ghost").exists())
        # A missing folder behind the dots is still asked about, by its real name.
        status, out = self.call_url("/api/projects/new", {"name": "Axle", "kind": "code", "path": f"{other}/new/ghost/.."})
        self.assertEqual((status, out.get("folder")), (409, str(other / "new")))
        self.assertFalse((other / "new").exists())

    def test_a_folder_that_cannot_be_made_says_why(self):
        code = self.base / "code" / "engine"
        with mock.patch.object(Path, "mkdir", side_effect=PermissionError(13, "Permission denied")):
            status, out = self.call_url("/api/projects/new", {"name": "Engine", "kind": "code", "path": str(code), "makeFolder": True})
        self.assertEqual(status, 400)
        self.assertEqual(out["error"], f"{code} could not be made: no permission. Choose another folder.")

    def test_settings_projects_root_asks_before_making_it(self):
        new = self.base / "elsewhere" / "Projects"
        with mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: ""):
            status, out = self.request("PUT", "/api/settings", {"projectsRoot": str(new)})
            self.assertEqual((status, out), (409, {"error": "folder_missing", "message": "This folder does not exist. Make it?",
                                                   "folder": str(new)}))
            self.assertFalse(new.exists())
            self.assertNotEqual(dashboard.load_settings().get("projectsRoot"), str(new))
            with mock.patch.object(Path, "mkdir", side_effect=PermissionError(13, "Permission denied")):
                status, out = self.request("PUT", "/api/settings", {"projectsRoot": str(new), "makeFolder": True})
            self.assertEqual((status, out["error"]), (400, "cannot_make_folder"))
            self.assertIn("no permission", out["message"])
            status, out = self.request("PUT", "/api/settings", {"projectsRoot": str(new), "makeFolder": True})
            self.assertEqual(status, 200, out)
            self.assertTrue(new.is_dir())
            self.assertEqual(out["projectsRoot"], str(new))
            self.assertNotIn("makeFolder", out)
            # One that is there saves without asking.
            there = self.base / "there"
            there.mkdir()
            self.assertEqual(self.request("PUT", "/api/settings", {"projectsRoot": str(there)})[0], 200)

    def test_settings_the_root_in_use_is_not_asked_about(self):
        self.root.rmdir()
        with mock.patch.object(dashboard.Handler, "_page_refusal", lambda h: ""):
            status, out = self.request("PUT", "/api/settings", {"projectsRoot": str(self.root)})
        self.assertEqual(status, 200, out)


if __name__ == "__main__":
    unittest.main()


NODE = __import__("shutil").which("node")


@unittest.skipUnless(NODE, "node is not installed")
class ThePage(unittest.TestCase):
    """The page's Browse… (index.html folderBrowse), run in node on the
    answers /api/folder/pick gives: only a folder chosen changes the field; a
    cancel says nothing; a window left open, a busy one or a failure says why
    and leaves the field. With no picker (a page from elsewhere), no Browse…"""

    JS = r"""
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmtAgo = s => Math.round(s / 60) + ' min';
const histErr = e => e.message;
let RUNTIME_CFG = null;
let answer = null; const asked = [];
const api = async (path, opts) => { asked.push([path, JSON.parse(opts.body)]); if (answer instanceof Error) throw answer; return answer; };
%s
const cls = () => { const s = new Set(); return { add: c => s.add(c), remove: c => s.delete(c), contains: c => s.has(c) }; };
async function browse(ans, typed = '/typed/here') {
  answer = ans;
  const events = [];
  const btn = { classList: cls(), setAttribute() {}, removeAttribute() {} };
  const input = { value: typed, isConnected: true, dispatchEvent: e => events.push(e.type), focus() {} };
  const said = [];
  const say = (t, alert) => said.push([t, !!alert]);
  await folderBrowse(btn, input, say);
  return { value: input.value, events, last: said.at(-1), busyAfter: btn.classList.contains('busy') };
}
(async () => {
  const out = {};
  out.on = [folderBrowseOn()];
  RUNTIME_CFG = { folderPicker: '' }; out.on.push(folderBrowseOn());
  RUNTIME_CFG = { folderPicker: 'zenity' }; out.on.push(folderBrowseOn());
  out.chosen = await browse({ state: 'chosen', path: '/home/me/engine' });
  out.cancelled = await browse({ state: 'cancelled' });
  out.timeout = await browse({ state: 'timeout', error: 'The folder window closed after 5 minutes without a choice.' });
  out.busy = await browse({ state: 'busy', error: 'A folder window is open already: choose there or cancel it first.' });
  out.thrown = await browse(new Error('403 loopback_only'));
  out.asked = asked;
  out.missing = [folderMissingIn(new Error('409 {"error":"folder_missing","folder":"/x/y"}')),
                 folderMissingIn(new Error('409 {"error":"other"}')), folderMissingIn(new Error('500 boom'))];
  console.log(JSON.stringify(out));
})();
"""

    @classmethod
    def setUpClass(cls):
        index = (ROOT / "index.html").read_text(encoding="utf-8")

        def block(name):
            i = index.index(f"// ---- {name}: begin")
            return index[i:index.index(f"// ---- {name}: end", i)]
        noun = (ROOT / "static" / "noun.js").read_text(encoding="utf-8")
        src = cls.JS % (noun + block("A past session made a PO") + block("Set up a project"))
        r = subprocess.run([NODE, "-"], input=src, capture_output=True, text=True, encoding="utf-8", timeout=60)
        if r.returncode != 0:
            raise AssertionError(r.stderr[-3000:])
        cls.out = json.loads(r.stdout.strip().splitlines()[-1])

    def test_browse_shows_only_with_a_picker(self):
        self.assertEqual(self.out["on"], [False, False, True])

    def test_a_folder_chosen_fills_the_field_as_if_typed(self):
        self.assertEqual(self.out["chosen"], {"value": "/home/me/engine", "events": ["input"], "last": ["", False],
                                              "busyAfter": False})
        self.assertEqual(self.out["asked"][0], ["/api/folder/pick", {"start": "/typed/here"}])

    def test_a_cancel_leaves_the_field_and_says_nothing(self):
        self.assertEqual(self.out["cancelled"], {"value": "/typed/here", "events": [], "last": ["", False], "busyAfter": False})

    def test_anything_else_leaves_the_field_and_says_why(self):
        for k, words in (("timeout", "closed after 5 minutes"), ("busy", "open already"), ("thrown", "could not open")):
            with self.subTest(k):
                o = self.out[k]
                self.assertEqual((o["value"], o["events"], o["busyAfter"]), ("/typed/here", [], False))
                self.assertTrue(o["last"][1], "in red")
                self.assertIn(words, o["last"][0])

    def test_a_refusal_names_the_missing_folder(self):
        self.assertEqual(self.out["missing"], ["/x/y", "", ""])

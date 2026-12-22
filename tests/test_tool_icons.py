"""The tool icons (#166): Your asks, Changes, Files, Board, Spec and the task
list, each its own drawing and colour (toolIcon, --tool-*).

In headless Chrome over CDP, against the strip test's hub in a thread:

* at 1280, in every theme: every button of the right-hand strip and of the
  left list's strip (the list unpinned) holds its tool's icon, in its tool's
  colour, 3:1 or better on its button at rest and hovered and on the strip;
  the open tool's icon is the button's one colour (--selected-fg), as before;
* at 390 (a phone), in light, dark and fjord: a phone draws no tool icon
  (#311 took Panels ▾ off its bar; its PO screen's tools are tabs, and a tab
  is its name): each tool's tab is there by name, 3:1 or better on its
  ground, and no svg.ti is on screen;
* on a phone, a tool tab hidden (its ⋯ has no Hide there, so the layout
  hides it, as one saved hidden does) comes back from another tab's ⋯, which
  ends with the common tail (#456, PO 6): Show <tool> and Reset layout;
* a popped-out panel's window takes its tool's icon (a tile in the theme's
  colour) for its tab, the app's icon for any other panel;
* tools/make_tool_icons.py switches the style by its one line, and every
  style draws every tool.

Screenshots (the strips and the left strip per theme, the phone's tabs per
theme and its ⋯ with Show) go to $ENSEMBLE_SHOTS when it is set. Skipped without Node or Chrome.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_middle import contrast  # noqa: E402
from tests.test_page_update import CHROME  # noqa: E402
from tests.test_tool_strip import CDP_JS as STRIP_JS, NODE, start_hub  # noqa: E402
from tests import chrome_profile  # noqa: E402
from tools import make_tool_icons  # noqa: E402

INDEX = (ROOT / "index.html").read_text(encoding="utf-8")
TOOLS = ["points", "changes", "workspace", "board", "spec"]   # every drawing and its colour
# The PO screen's strip on a computer: #311 (dfeed89) took Needs you ("points") out of the
# Dock; its drawing and colour are still the renderer's, checked with the others below.
STRIP = ["changes", "workspace", "board", "spec"]
# #389: on the PO's screen the Spec slot is the Roadmap tool, and its button shows the Roadmap's drawing.
SLOT_ICON = {"spec": "roadmap"}
THEMES = ["light", "dark", "dim", "paper", "contrast", "fjord", "intellij-dark"]
SHOT_THEMES = ["light", "dark", "fjord"]

CDP_JS = STRIP_JS[:STRIP_JS.index("async function main()")] + r"""
// A colour as [r, g, b, a]; a translucent ground laid on the one under it.
const READ = `(() => {
  // rgb()/rgba(), or color(srgb r g b / a) from a color-mix() (channels 0..1).
  const rgba = s => { s = String(s); const m = s.match(/[\\d.]+/g) || [0, 0, 0]; const k = s.startsWith('color(') ? 255 : 1;
    return [+m[0] * k, +m[1] * k, +m[2] * k, m[3] === undefined ? 1 : +m[3]]; };
  const over = (top, under) => top[3] >= 1 ? top : [0, 1, 2].map(i => Math.round(top[i] * top[3] + under[i] * (1 - top[3]))).concat(1);
  const ground = e => { const st = []; for (let x = e; x; x = x.parentElement) { const c = rgba(getComputedStyle(x).backgroundColor); if (c[3] > 0) { st.push(c); if (c[3] >= 1) break; } }
    let g = [255, 255, 255, 1]; for (let i = st.length - 1; i >= 0; i--) g = over(st[i], g); return g; };
  const css = c => 'rgb(' + c.slice(0, 3).join(', ') + ')';
  window.__ti = (sel, groundSel) => [...document.querySelectorAll(sel)].map(b => {
    // The drawing on show: the Spec slot holds the Roadmap's and the Spec's (#389), one at a time.
    const svg = [...b.querySelectorAll('svg.ti')].find(s => s.getBoundingClientRect().width > 0) || b.querySelector('svg.ti');
    const g = groundSel ? b.closest(groundSel) : b;
    return { id: b.dataset.dkAuto || b.dataset.pdToggle || (b.hasAttribute('data-pd-list') ? 'list' : ''), cls: svg ? svg.getAttribute('class') : '',
      icon: svg ? css(rgba(getComputedStyle(svg).color)) : '', bg: css(ground(b)), strip: g && g !== b ? css(ground(g.parentElement || g)) : '',
      w: svg ? Math.round(svg.getBoundingClientRect().width) : 0, on: b.classList.contains('on') };
  });
  // The tabs a phone shows: each tab's name, its colour on its ground, any icon in it.
  window.__tabs = () => [...document.querySelectorAll('#po-dock [data-dk-tab]')].filter(b => b.getBoundingClientRect().width > 0).map(b => ({
    id: b.dataset.dkTab, name: (b.firstChild && b.firstChild.nodeType === 3 ? b.firstChild.textContent : b.textContent).trim(),
    svg: !!b.querySelector('svg'), fg: css(rgba(getComputedStyle(b).color)), bg: css(ground(b)), on: b.getAttribute('aria-selected') === 'true' }));
  window.__tok = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  return 0;
})()`;
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const out = { desk: {}, phone: {} };
  const page = async (w, h, mobile) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    await c.send('Runtime.enable', {}, sessionId);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: mobile ? 3 : 1, mobile: !!mobile }, sessionId);
    if (mobile) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, sessionId);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    // A shot of the page, or of one element's box (at 3x, to read the icons).
    const shot = async (name, sel) => { if (!A.shots) return;
      let clip;
      if (sel) { const b = await evalIn(`(() => { const r = document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })()`);
        clip = { x: Math.max(0, b[0] - 4), y: Math.max(0, b[1] - 4), width: b[2] + 8, height: b[3] + 8, scale: 3 }; }
      const r = await c.send('Page.captureScreenshot', clip ? { format: 'png', clip } : { format: 'png' }, sessionId);
      fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
    const click = async (sel) => {
      const [x, y] = await evalIn(`(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) throw new Error('no ' + ${JSON.stringify(sel)}); const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
      for (const type of ['mousePressed', 'mouseReleased']) await c.send('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 }, sessionId);
    };
    const hover = async (sel) => {
      const [x, y] = await evalIn(`(() => { const r = document.querySelector(${JSON.stringify(sel)}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()`);
      await c.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y }, sessionId);
    };
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensBootOpen = false;' }, sessionId);
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: 'window.ensListDocked = true;' }, sessionId);   // the task list docked, as before #306 hid it on a computer
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && PROJECTS.projects.length > 1');
    await until('window.ensBooted === true');
    await evalIn(`(() => { try { ['cd-tool-strip', 'cd-tool-open', 'cd-phone-tabs', 'cd-ws-panels', 'cd-chat-panels', 'cd-list-dock'].forEach(k => localStorage.removeItem(k)); } catch (e) {}
      SELECTED_PROJECT = ${JSON.stringify(A.proj)}; PROJECT_TAB = 'tasks'; renderRows(); return 0; })()`);
    await until('document.body.classList.contains("po-dock") && !!PD.dock');
    await evalIn(READ);
    return { evalIn, until, shot, click, hover, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const theme = async (p, t) => { await p.evalIn(`document.documentElement.dataset.theme = ${JSON.stringify(t)}; 0`); await sleep(200); };
  try {
    // ---- a desktop: both strips
    {
      const p = await page(1280, 800);
      await p.until('!!document.querySelector("#po-dock .dk-strip-right .dk-strip-btn") && !!LD.dock');
      await p.evalIn('LD.dock.unpin("list"); 0');
      await p.until('!!document.querySelector("#list-dock .dk-strip-btn")');
      await p.hover('#po-chat, #po-panel'); await sleep(200);
      for (const t of ${THEMES}) {
        await theme(p, t);
        const right = await p.evalIn('__ti("#po-dock .dk-strip-right .dk-strip-btn", ".dk-strip")');
        const left = await p.evalIn('__ti("#list-dock .dk-strip .dk-strip-btn", ".dk-strip")');
        const tok = await p.evalIn(`Object.fromEntries(['points', 'changes', 'workspace', 'board', 'spec', 'list'].map(id => [id, __tok('--tool-' + id)]))`);
        // Hovered: each button in turn.
        const hov = [];
        for (const id of ${STRIP}) { await p.hover(`#po-dock .dk-strip-btn[data-dk-auto="${id}"]`); await sleep(120);
          hov.push((await p.evalIn(`__ti('#po-dock .dk-strip-btn[data-dk-auto="${id}"]')`))[0]); }
        await p.hover('#list-dock .dk-strip-btn'); await sleep(120);
        hov.push((await p.evalIn('__ti("#list-dock .dk-strip .dk-strip-btn")'))[0]);
        await p.hover('#po-panel'); await sleep(120);
        // Open: the Board.
        await p.click('#po-dock .dk-strip-btn[data-dk-auto="board"]'); await sleep(400);
        const open = (await p.evalIn(`__ti('#po-dock .dk-strip-btn[data-dk-auto="board"]')`))[0];
        open.fg = await p.evalIn(`getComputedStyle(document.querySelector('#po-dock .dk-strip-btn[data-dk-auto="board"]')).color`);
        if (${SHOT_THEMES}.includes(t)) {
          await p.shot(`icons-1280-${t}`);
          await p.shot(`icons-1280-${t}-strip`, '#po-dock .dk-strip-right');
          await p.shot(`icons-1280-${t}-left`, '#list-dock .dk-strip');
        }
        await p.click('#po-dock .dk-strip-btn[data-dk-auto="board"]'); await sleep(300);
        out.desk[t] = { right, left, tok, hov, open };
      }
      await theme(p, 'light');
      out.pop = await p.evalIn(`({ board: pdPopIconHref('board'), list: pdPopIconHref('list'), chat: pdPopIconHref('po-chat'), tile: __tok('--tool-board') })`);
      out.scrollW = await p.evalIn('[document.documentElement.scrollWidth, innerWidth]');
      await p.evalIn('LD.dock.pin("list"); 0');
      await p.close();
    }
    // ---- a phone: its tabs (no Panels menu since #311, no tool icon), and a hidden tool tab's way back (#456)
    {
      const q = await page(390, 844, true);
      await q.until('PD.dock.narrow() && !!document.querySelector(\'#po-dock [data-dk-tab="board"]\')');
      const onScreen = `[...document.querySelectorAll('svg.ti')].filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).length`;
      for (const t of ${SHOT_THEMES}) {
        await theme(q, t);
        out.phone[t] = { tabs: await q.evalIn('__tabs()'), icons: await q.evalIn(onScreen),
          panels: await q.evalIn(`(() => { const b = document.querySelector('.pd-panels'); return !!b && b.getBoundingClientRect().width > 0; })()`),
          scrollW: await q.evalIn('[document.documentElement.scrollWidth, innerWidth]') };
        await q.shot(`icons-390-${t}-tabs`);
      }
      await theme(q, 'light');
      // A tool tab hidden (a phone's ⋯ has no Hide: the layout hides it, as one saved hidden would).
      const tabs = 'PD.dock.narrow() && [...document.querySelectorAll("#po-dock [data-dk-tab]")].filter(b => b.getBoundingClientRect().width > 0).map(b => b.dataset.dkTab)';
      const items = '[...document.querySelectorAll(".dk-menu [role^=menuitem]")].map(b => b.textContent.trim())';
      const ph = out.phoneShow = {};
      // The front tab's ⋯, if it shows (before #456 a phone's ⋯ with nothing in it showed none).
      const openMenu = async () => { if (!(await q.evalIn('!!document.querySelector(\'#po-dock [data-dk-act="menu"]\')'))) return false;
        await q.click('#po-dock [data-dk-act="menu"]'); await q.until('!!document.querySelector(".dk-menu")'); return true; };
      await q.click('#po-dock [data-dk-tab="board"]'); await sleep(300);
      ph.boardMenu = (await openMenu()) ? await q.evalIn(items) : null;
      await q.evalIn('document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })); 0'); await sleep(200);
      await q.evalIn('PD.dock.setVisible("board", false); 0');
      await q.until('!PD.dock.isVisible("board")'); await sleep(300);
      ph.hidden = await q.evalIn(tabs);
      // Another tab's ⋯ (the Changes tab's) ends with Show Board and Reset layout.
      await q.click('#po-dock [data-dk-tab="changes"]'); await sleep(300);
      ph.front = await q.evalIn('PD.dock.frontOf("changes")');
      ph.menu = (await openMenu()) ? await q.evalIn(items) : null;
      if (ph.menu) await q.shot('icons-390-menu-show', '.dk-menu');
      const show = await q.evalIn(`(() => { const b = [...document.querySelectorAll('.dk-menu [role^=menuitem]')].find(b => b.textContent.trim() === 'Show Board');
        if (!b) return null; b.id = 'tt-show'; return true; })()`);
      if (show) {
        await q.click('#tt-show');
        await q.until('PD.dock.isVisible("board")', 5000).catch(() => {}); await sleep(300);
      }
      ph.after = await q.evalIn(tabs);
      ph.boardBack = await q.evalIn('PD.dock.isVisible("board")');
      ph.menuGone = await q.evalIn('!document.querySelector(".dk-menu")');
      ph.scrollW = await q.evalIn('[document.documentElement.scrollWidth, innerWidth]');
      await q.close();
    }
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  out.consoleErrors = c.errors;
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
""".replace("${THEMES}", json.dumps(THEMES)).replace("${SHOT_THEMES}", json.dumps(SHOT_THEMES)).replace("${STRIP}", json.dumps(STRIP))


class TheDrawings(unittest.TestCase):
    """The icons' code (static checks, and the renderer run in Node)."""

    def test_the_strip_and_the_list_take_the_drawings(self):
        self.assertIn("const PD_ICON = Object.fromEntries(PD_TOOLS.map(id => [id, toolIcon(id)]));", INDEX)
        self.assertIn("const LD_ICON = toolIcon('list');", INDEX)
        self.assertIn("${pdMenuIcon(id)}", INDEX)

    def test_every_theme_has_every_tool_colour(self):
        tok = make_tool_icons.theme_tokens()
        for t in THEMES:
            for id_ in TOOLS + ["list"]:
                with self.subTest(theme=t, tool=id_):
                    c = tok[t][f"--tool-{id_}"].strip()
                    self.assertGreaterEqual(make_tool_icons.ratio(c, tok[t]["--surface"]), 3, c)
                    self.assertGreaterEqual(make_tool_icons.ratio(c, tok[t]["--surface-sunken"]), 3, c)
                    self.assertGreaterEqual(make_tool_icons.ratio(tok[t]["--tool-ink"], c), 3, "a tile's drawing on it")

    @unittest.skipUnless(NODE, "needs Node")
    def test_every_style_draws_every_tool(self):
        js = make_tool_icons.page_code() + "\nconsole.log(JSON.stringify(['glyph', 'tile', 'dot'].map(s => "
        js += "['points', 'changes', 'workspace', 'board', 'spec', 'list'].map(id => toolIcon(id, s)))));"
        out = subprocess.run([NODE, "-e", js], capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        for style, icons in zip(("glyph", "tile", "dot"), got):
            for id_, svg in zip(TOOLS + ["list"], icons):
                with self.subTest(style=style, tool=id_):
                    self.assertTrue(svg.startswith(f'<svg class="ti ti-{id_} ti-s-{style}" viewBox="0 0 24 24"'), svg[:80])
                    self.assertIn('aria-hidden="true"', svg)
        # The six drawings differ (no two tools look alike).
        self.assertEqual(len(set(got[0])), 6)

    def test_the_style_switch_rewrites_one_line(self):
        # On a copy: the real page may be served by a live hub, or read by another test meanwhile.
        orig = make_tool_icons.PAGE.read_bytes()
        with tempfile.TemporaryDirectory() as d:
            for crlf in (False, True):
                with self.subTest(crlf=crlf):
                    src = orig.replace(b"\r\n", b"\n")
                    if crlf:
                        src = src.replace(b"\n", b"\r\n")
                    copy = Path(d) / "index.html"
                    copy.write_bytes(src)
                    with mock.patch.object(make_tool_icons, "PAGE", copy), \
                            contextlib.redirect_stdout(io.StringIO()):
                        make_tool_icons.ship("tile")
                    now = copy.read_bytes()
                    self.assertIn(b"const TOOL_ICON_STYLE = 'tile';", now)
                    self.assertEqual(now.count(b"\n"), src.count(b"\n"))
                    self.assertEqual(now.count(b"\r\n"), src.count(b"\r\n"), "its line ends kept")
                    self.assertEqual(len(now) - len(src), len("tile") - len(make_tool_icons.SHIPPED), "one word changed")
        self.assertEqual(make_tool_icons.PAGE.read_bytes(), orig, "the real page untouched")
        self.assertIn(f"const TOOL_ICON_STYLE = '{make_tool_icons.SHIPPED}';", INDEX)


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class TheIcons(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        start_hub(cls, prefix="ens-icons-")
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
        args = {**chrome_profile.node_args(), "tmp": cls.tmp.name, "base": f"http://127.0.0.1:{cls.server.server_address[1]}",
                "proj": cls.proj, "task": cls.task, "shots": shots}
        script = Path(cls.tmp.name) / "icons_cdp.js"
        script.write_text(CDP_JS, encoding="utf-8")
        out = subprocess.run([NODE, str(script), json.dumps(args)], capture_output=True, encoding="utf-8", timeout=400)
        assert out.returncode == 0, out.stderr[-4000:]
        cls.got = json.loads(out.stdout.strip().splitlines()[-1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def test_both_strips_hold_their_icons_in_their_colours(self):
        for t, g in self.got["desk"].items():
            with self.subTest(theme=t):
                self.assertEqual([b["id"] for b in g["right"]], STRIP)
                self.assertEqual([b["id"] for b in g["left"]], ["list"])
                for b in g["right"] + g["left"]:
                    self.assertIn(f"ti ti-{SLOT_ICON.get(b['id'], b['id'])} ti-s-glyph", b["cls"])
                    self.assertGreaterEqual(b["w"], 16, "it reads at strip size")
                    self.assertGreaterEqual(contrast(b["icon"], b["bg"]), 3, (t, b))
                    self.assertGreaterEqual(contrast(b["icon"], b["strip"]), 3, (t, b))
                # Each in its own colour, the token's.
                self.assertEqual(len({b["icon"] for b in g["right"] + g["left"]}), len(STRIP) + 1, g["right"])

    def test_a_hovered_button_keeps_its_icon_legible(self):
        for t, g in self.got["desk"].items():
            for b in g["hov"]:
                with self.subTest(theme=t, tool=b["id"]):
                    self.assertGreaterEqual(contrast(b["icon"], b["bg"]), 3, b)

    def test_the_open_tool_is_one_colour_as_before(self):
        for t, g in self.got["desk"].items():
            with self.subTest(theme=t):
                o = g["open"]
                self.assertTrue(o["on"])
                self.assertEqual(o["icon"], o["fg"], "the button's --selected-fg")
                self.assertGreaterEqual(contrast(o["icon"], o["bg"]), 3, o)

    def test_a_phone_shows_its_tools_as_named_tabs(self):
        # #311: no Panels ▾ on a phone, so no menu of icons; the PO screen's
        # tools are tabs, each its name (no icon), legible in every theme.
        names = {"changes": "Changes", "workspace": "Files", "board": "Board", "spec": "Roadmap"}
        for t, g in self.got["phone"].items():
            with self.subTest(theme=t):
                tabs = {b["id"]: b for b in g["tabs"]}
                for id_, name in names.items():
                    self.assertEqual(tabs[id_]["name"], name, tabs[id_])
                    self.assertFalse(tabs[id_]["svg"], "a phone's tab is its name")
                    self.assertGreaterEqual(contrast(tabs[id_]["fg"], tabs[id_]["bg"]), 3, (t, tabs[id_]))
                self.assertEqual(g["icons"], 0, "no tool icon on a phone's screen")
                self.assertFalse(g["panels"], "no Panels ▾ on a phone (#311)")
                self.assertLessEqual(g["scrollW"][0], g["scrollW"][1])

    def test_a_tool_tab_hidden_on_a_phone_comes_back_from_a_tabs_menu(self):
        # #456 (PO 6): a phone's ⋯ ends with the common tail too.
        ph = self.got["phoneShow"]
        self.assertNotIn("board", ph["hidden"], "the Board's tab is hidden")
        self.assertIn("changes", ph["hidden"])
        self.assertEqual(ph["front"], "changes")
        self.assertIsNotNone(ph["menu"], "the Changes tab has its ⋯")
        self.assertIn("Show Board", ph["menu"], f"the Changes tab's ⋯ offers the hidden Board: {ph['menu']}")
        self.assertIn("Reset layout", ph["menu"])
        self.assertTrue(ph["boardBack"], "Show Board shows it")
        self.assertIn("board", ph["after"], "its tab is back")
        self.assertTrue(ph["menuGone"])
        # The Board's own ⋯ (before it was hidden): no Hide on a phone, the tail at its end.
        self.assertIsNotNone(ph["boardMenu"], "a phone's tool tab has its ⋯")
        self.assertNotIn("Hide", ph["boardMenu"], "a phone's ⋯ hides nothing")
        self.assertIn("Reset layout", ph["boardMenu"])
        self.assertLessEqual(ph["scrollW"][0], ph["scrollW"][1])

    def test_a_popped_out_tool_takes_its_icon(self):
        pop = self.got["pop"]
        self.assertTrue(pop["board"].startswith("data:image/svg+xml,"))
        self.assertIn("ti-board", pop["board"])
        self.assertIn(pop["tile"].replace("#", "%23"), pop["board"], "the theme's colour, baked in")
        self.assertIn("ti-list", pop["list"])
        self.assertTrue(pop["chat"].endswith("/static/icons/favicon.svg"))

    def test_nothing_overflows_and_no_errors(self):
        self.assertLessEqual(self.got["scrollW"][0], self.got["scrollW"][1])
        self.assertEqual(self.got["consoleErrors"], [])


if __name__ == "__main__":
    unittest.main()

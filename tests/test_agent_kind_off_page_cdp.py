"""#445 in a real page: an agent kind switched off in Settings › Coding agents.

In headless Chrome over CDP, against a hub in a thread (the hub, the page and
the Chrome launch are tests/test_appearance_page_cdp.py's), with Claude Code
and Codex both installed and ready:

* each agent has a "Use in this hub" box, checked; the page says what Off does;
* unchecking Codex saves ``agentsOff: ["codex"]`` at once; Codex's box says
  what that means, and Claude's box is checked, cannot be unchecked, and says
  why in place;
* Agent models hides Prefer and the Codex rows and says why; Claude's row stays;
* the plan chip and its tray show Claude only, the tray says why Codex is
  missing, and its footer no longer names both kinds;
* the New task pickers do not offer Codex;
* checking Codex again brings everything back, Prefer as it was set;
* at 390 px the Coding agents page does not scroll sideways.

Skipped without Node or Chrome. With ENSEMBLE_SHOTS set to a folder, pictures
of the three pages with Codex off are left there.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import agent_switch  # noqa: E402
import app_setup  # noqa: E402
import usage  # noqa: E402
from tests import test_appearance_page_cdp as browser  # noqa: E402
from tests.test_top_bar import CDP_JS as TOP_BAR_JS, CHROME, NODE  # noqa: E402

CDP_JS = TOP_BAR_JS[:TOP_BAR_JS.index("// What the bar shows")] + r"""
async function main() {
  const { ch, ws } = await launch();
  const c = new Cdp(ws); await c.open();
  const o = {};
  try {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, sessionId);
    const size = (w, h, mobile) => c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: mobile ? 3 : 1, mobile }, sessionId);
    await size(1280, 800, false);
    const evalIn = async (expr) => { const r = await c.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, sessionId); if (r.exceptionDetails) throw new Error(expr.slice(0, 120) + ' :: ' + JSON.stringify(r.exceptionDetails).slice(0, 600)); return r.result.value; };
    const until = async (expr, ms = 20000) => { const t = Date.now(); while (Date.now() - t < ms) { let v = null; try { v = await evalIn(expr); } catch (e) {} if (v) return v; await sleep(150); } throw new Error('timeout: ' + expr); };
    const shot = async (name) => { if (!A.shots) return; const s = await c.send('Page.captureScreenshot', { format: 'png' }, sessionId); fs.writeFileSync(path.join(A.shots, 'kind-off-' + name + '.png'), Buffer.from(s.data, 'base64')); };
    const AGENTS = `(() => { const sec = document.getElementById('settings-agents');
      const item = k => { const it = sec.querySelector('.agent-item[data-kind="' + k + '"]'); if (!it) return null;
        const box = it.querySelector('input.agent-on'), why = it.querySelector('.agent-on-why');
        return { line: it.querySelector('.agent-row').textContent, box: !!box, checked: !!box && box.checked, disabled: !!box && box.disabled,
                 label: box ? box.closest('label').textContent.trim() : '', why: why && !why.hidden ? why.textContent : '' }; };
      const p = document.querySelector('#settings-panel .sp-dlg');
      return { claude: item('claude'), codex: item('codex'), note: document.getElementById('agents-off-note').textContent,
               scroll: p.scrollWidth, client: p.clientWidth, docScroll: document.documentElement.scrollWidth, vw: innerWidth }; })()`;
    const shown = id => `(() => { const e = document.getElementById('${id}'); return !!e && !e.hidden && getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0; })()`;
    const MODELS = `(openSettings('models'), { prefer: ${shown('pref-prefer-row')}, preferNote: ${shown('pref-prefer-note')},
      preferOff: ${shown('pref-prefer-off')} ? document.getElementById('pref-prefer-off').textContent : '',
      claudeRow: ${shown('pref-model-claude-row')}, codexRow: ${shown('pref-model-codex-row')}, effortRow: ${shown('pref-effort-codex-row')},
      codexNote: ${shown('pref-model-codex-note')}, effortNote: ${shown('pref-effort-codex-note')},
      modelsOff: ${shown('pref-models-off')} ? document.getElementById('pref-models-off').textContent : '',
      preferActive: (document.querySelector('#pref-prefer button.active') || {}).dataset?.val || '' })`;
    const TRAY = `(() => { const t = document.getElementById('usage-tray');
      return { open: !t.hidden, chip: [...document.querySelectorAll('#usage-chip-body .usage-chip-kind')].map(e => e.textContent.trim()), list: document.getElementById('usage-list').textContent,
               foot: document.getElementById('usage-foot').textContent }; })()`;
    await c.send('Page.navigate', { url: A.base + '/' }, sessionId);
    await until('typeof PROJECTS !== "undefined" && !!PROJECTS && !!AGENT_MODELS && !!PREFS', 30000);
    await evalIn(`fetch('/api/settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ preferAgent: 'codex' }) }).then(r => r.json()).then(s => { PREFS = s; renderPrefs(); })`);
    await evalIn(`openSettings('agents'); 0`);
    await until(`document.querySelectorAll('#settings-agents input.agent-on').length === 2`);
    o.before = await evalIn(AGENTS);
    o.modelsBefore = await evalIn(MODELS);
    await evalIn(`refreshUsage()`);
    o.trayBefore = await evalIn(TRAY);
    // Codex off, as a person does it.
    await evalIn(`openSettings('agents'); 0`);
    await evalIn(`document.querySelector('#settings-agents input.agent-on[data-kind="codex"]').click(); 0`);
    await until(`document.querySelector('#settings-agents input.agent-on[data-kind="claude"]')?.disabled`);
    o.saved = await evalIn(`fetch('/api/settings').then(r => r.json()).then(s => s.agentsOff)`);
    o.off = await evalIn(AGENTS);
    await shot('agents');
    await evalIn(`openSettings('models'); 0`);
    o.modelsOff = await evalIn(MODELS);
    await shot('models');
    await evalIn(`closeSettings(false); 0`);
    await evalIn(`refreshUsage()`);
    await until(`!(USAGE.sources || []).some(s => s.source === 'codex') && (USAGE.off || []).includes('codex')`);
    await evalIn(`document.getElementById('usage-chip').click(); 0`);
    await until(`!document.getElementById('usage-tray').hidden`);
    o.trayOff = await evalIn(TRAY);
    await shot('tray');
    await evalIn(`document.getElementById('usage-tray').hidden = true; 0`);
    o.options = await evalIn(`AGENT_OPTIONS.map(x => x.key)`);
    o.optionLabel = await evalIn(`(() => { const d = document.createElement('div'); d.innerHTML = agentSelect('codex'); return d.querySelector('option[value="codex"]').textContent; })()`);
    // At 390 px the page fits.
    await size(390, 844, true);
    await evalIn(`openSettings('agents'); 0`);
    o.phone = await evalIn(AGENTS);
    await size(1280, 800, false);
    // Codex on again: everything is back, Prefer as it was set.
    await evalIn(`document.querySelector('#settings-agents input.agent-on[data-kind="codex"]').click(); 0`);
    await until(`!document.querySelector('#settings-agents input.agent-on[data-kind="claude"]')?.disabled && (PREFS.agentsOff || []).length === 0`);
    await until(`AGENT_OPTIONS.some(x => x.key === 'codex')`);
    o.on = await evalIn(AGENTS);
    o.modelsOn = await evalIn(MODELS);
    await c.send('Target.closeTarget', { targetId });
  } finally {
    try { ch.kill(); } catch (e) {}
  }
  console.log(JSON.stringify(o));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""

def _win(kind, percent):
    return {"kind": kind, "label": "5h" if kind == "five_hour" else "7d", "percent": percent, "trusted": True,
            "rolledOver": False, "resetUnknown": False, "ageSeconds": 1}


def _ready(key):
    a = next(x for x in app_setup.AGENTS if x["key"] == key)
    return {**a, "installed": True, "signedIn": True, "ready": True}


@unittest.skipUnless(NODE and CHROME, "needs Node and Chrome")
class AgentKindOffInSettings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shots = os.environ.get("ENSEMBLE_SHOTS", "")
        script = CDP_JS.replace("A.shots", repr(shots.replace("\\", "/")) if shots else "''")
        sources = {"claude": {"source": "claude", "state": "ok", "error": None,
                              "windows": [_win("five_hour", 32.0), _win("seven_day", 41.0)]},
                   "codex": {"source": "codex", "state": "ok", "error": None,
                             "windows": [_win("five_hour", 18.0), _win("seven_day", 52.0)]}}
        check = app_setup.summary([_ready("claude"), _ready("codex")])
        with mock.patch.object(browser, "CDP_JS", script), \
                mock.patch.object(app_setup, "agents_check", lambda refresh=False, **k: check), \
                mock.patch.object(agent_switch, "installed", lambda kind: True), \
                mock.patch.dict(usage._STATE, {"state": "ready", "checkedAt": 1.0, "sources": sources}):
            browser.AppearancePage.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        browser.AppearancePage.tearDownClass.__func__(cls)

    def test_both_on_each_agent_has_its_switch_checked(self):
        b = self.got["before"]
        for k in ("claude", "codex"):
            self.assertTrue(b[k]["box"] and b[k]["checked"] and not b[k]["disabled"], b[k])
            self.assertEqual(b[k]["label"], "Use in this hub")
            self.assertEqual(b[k]["why"], "")
        self.assertEqual(b["claude"]["line"], "Claude Code is ready.")
        self.assertTrue(b["note"].startswith("Off: the hub starts no agent of that kind"))
        m = self.got["modelsBefore"]
        self.assertTrue(m["prefer"] and m["codexRow"] and m["claudeRow"] and m["effortRow"], m)
        self.assertEqual(m["preferOff"], "")
        self.assertEqual(m["modelsOff"], "")
        self.assertIn("Claude and Codex have separate allowances", self.got["trayBefore"]["foot"])

    def test_codex_off_is_saved_and_claude_stays_on_and_says_why(self):
        self.assertEqual(self.got["saved"], ["codex"])
        off = self.got["off"]
        self.assertFalse(off["codex"]["checked"])
        self.assertFalse(off["codex"]["disabled"])
        self.assertEqual(off["codex"]["why"],
                         "Off: the hub starts no Codex agent and reads no Codex usage. Seats that name Codex "
                         "run on Claude from their next start; one running now finishes its turn.")
        self.assertTrue(off["claude"]["checked"] and off["claude"]["disabled"], off["claude"])
        self.assertEqual(off["claude"]["why"], "Claude Code is the only agent on, so it stays on. "
                                               "Switch Codex on first to switch it off.")

    def test_agent_models_hides_prefer_and_the_codex_rows(self):
        m = self.got["modelsOff"]
        self.assertFalse(m["prefer"] or m["preferNote"])
        self.assertEqual(m["preferOff"], "Codex is off in Coding agents: every seat runs on Claude. "
                                         "Prefer comes back, as it was set, when Codex is on again.")
        self.assertFalse(m["codexRow"] or m["effortRow"] or m["codexNote"] or m["effortNote"], m)
        self.assertTrue(m["claudeRow"])
        self.assertEqual(m["modelsOff"], "No Codex model or Codex reasoning effort rows while Codex is off.")

    def test_the_chip_and_tray_show_claude_only_and_say_why(self):
        t = self.got["trayOff"]
        self.assertTrue(t["open"])
        self.assertIn("No Codex section: it is off in Settings, so its usage is not read.", t["list"])
        self.assertNotIn("Codex and", t["foot"])
        self.assertNotIn("Claude and Codex", t["foot"])
        self.assertEqual([c[:1] for c in t["chip"]], ["C"])
        self.assertEqual([c[:1] for c in self.got["trayBefore"]["chip"]], ["C", "X"])

    def test_the_pickers_do_not_offer_codex(self):
        self.assertEqual(self.got["options"], ["claude"])
        self.assertEqual(self.got["optionLabel"], "codex (off in Settings)")

    def test_on_again_brings_everything_back(self):
        on, m = self.got["on"], self.got["modelsOn"]
        for k in ("claude", "codex"):
            self.assertTrue(on[k]["checked"] and not on[k]["disabled"] and not on[k]["why"], on[k])
        self.assertTrue(m["prefer"] and m["codexRow"] and m["effortRow"], m)
        self.assertEqual(m["preferActive"], "codex")
        self.assertEqual(m["modelsOff"], "")

    def test_the_page_fits_a_phone(self):
        p = self.got["phone"]
        self.assertLessEqual(p["scroll"], p["client"] + 1, p)
        self.assertLessEqual(p["docScroll"], p["vw"] + 1, p)


if __name__ == "__main__":
    unittest.main()

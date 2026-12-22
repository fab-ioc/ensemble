"""The send box stays on screen on an iPhone (#453, P500, P502).

In headless Chrome over CDP, as a touch phone with an iPhone's user agent, at
375x667, 390x844 and 430x932 and the same with Safari's address and tool bars
taken off the height (375x553, 390x664, 430x752), against test_phone_layout's
isolated hub (Motors with a PO and a task):

* the dashboard's PO chat (the PO dock's Chat tab), the dashboard's task panel,
  and /session for the PO chat, a task chat and a thread of the PO chat; the
  PO chat on both also with a mouse and no touch (a narrow window, or headless
  Chrome with only the iPhone's user agent, as the PO first looked at it);
* with no keyboard: the send box (its text field and Send) is fully on screen
  without scrolling the page, the text field takes the width but for the
  buttons beside it (at least half of it) and is
  at least two lines tall, the box's buttons are on one row, nothing is wider
  than the screen;
* with the keyboard as iOS opens it: the page keeps its height (innerHeight),
  the visual viewport is about half of it and, as Safari does to show the
  field it focused, scrolled down (visualViewport.offsetTop) until the field
  is above the keyboard, or not scrolled at all; the text field and Send are
  inside the visual viewport, at its foot (right above the keyboard). The
  earlier phone test (test_iphone_chat_cdp) only shrank the visual viewport
  and never scrolled it, which is why the box could sit under the keyboard on
  a real iPhone while every test passed.

Screenshots go to $ENSEMBLE_SHOTS when it is set (the keyboard ones show only
the visual viewport, with a grey keyboard under it, as the phone shows it).
Skipped without Node or Chrome.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import os
import unittest
from unittest import mock

from tests import test_phone_layout as phone

SIZES = ((375, 667), (375, 553), (390, 844), (390, 664), (430, 932), (430, 752))
# ...Fine: the same page with a mouse (no touch), as a narrow desktop window
# or headless Chrome with only an iPhone's user agent shows it; no keyboard.
PAGES = ('dashPo', 'dashTask', 'sessPo', 'sessTask', 'sessThread', 'dashPoFine', 'sessPoFine')

JS = phone.HEAD + r"""
const UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1';
// A visual viewport the test moves as iOS does with its keyboard: shorter
// (height) and scrolled within the page (offsetTop), the page itself unchanged.
const FAKE_VV = `(() => { if (window.top !== window || !window.visualViewport) return;
  const real = window.visualViewport, fake = new EventTarget();
  window.__vv = { h: null, top: 0 };
  for (const k of ['width', 'offsetLeft', 'pageLeft', 'scale']) Object.defineProperty(fake, k, { get: () => real[k] });
  Object.defineProperty(fake, 'height', { get: () => window.__vv.h == null ? real.height : window.__vv.h });
  Object.defineProperty(fake, 'offsetTop', { get: () => window.__vv.h == null ? real.offsetTop : window.__vv.top });
  Object.defineProperty(fake, 'pageTop', { get: () => (window.__vv.h == null ? real.offsetTop : window.__vv.top) + window.scrollY });
  real.addEventListener('resize', () => fake.dispatchEvent(new Event('resize')));
  real.addEventListener('scroll', () => fake.dispatchEvent(new Event('scroll')));
  Object.defineProperty(window, 'visualViewport', { get: () => fake, configurable: true });
})();`;
// The chat on screen: the top page's frame that holds it, or this page itself (/session).
const CHAT = `(() => {
  if (typeof ALL_ROWS === 'undefined') return { w: window, f: null };
  const f = document.body.classList.contains('detail-open') ? document.querySelector('#detail-panel iframe.dp-session')
    : document.querySelector('#po-panel iframe.po-session:not([hidden])');
  return { w: f && f.contentWindow, f };
})()`;
// Where the box is, in the top page's layout viewport, and the visible part of it.
const GEO = `(() => {
  const { w, f } = ${CHAT}, d = w.document, fb = f ? f.getBoundingClientRect() : { top: 0, left: 0 };
  const r = e => { if (!e) return null; const b = e.getBoundingClientRect(); return { top: Math.round(b.top + fb.top), bottom: Math.round(b.bottom + fb.top),
    left: Math.round(b.left + fb.left), right: Math.round(b.right + fb.left), w: Math.round(b.width), h: Math.round(b.height) }; };
  const vis = e => { const b = e.getBoundingClientRect(), st = e.ownerDocument.defaultView.getComputedStyle(e); return b.width > 0 && b.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'; };
  const ta = d.getElementById('input'), send = d.getElementById('send'), box = d.getElementById('compose');
  const lh = parseFloat(w.getComputedStyle(ta).lineHeight) || parseFloat(w.getComputedStyle(ta).fontSize) * 1.2;
  // The box's own buttons (not the To line's link, not a hidden one).
  // A menu's items (the phone's + menu, Send's menu, Stop's choices) are not the box's row.
  const btns = box ? [...box.querySelectorAll('button, select, label.btn')].filter(e => vis(e)
    && !e.closest('#compose-destination, #compose-target, #compose-size, [hidden], .phone-tools-menu, [role="menu"], #stop-choices')).map(e => r(e)) : [];
  const vv = window.visualViewport;
  return { vw: innerWidth, vh: innerHeight, vvTop: Math.round(vv.offsetTop), vvH: Math.round(vv.height), scrollY: Math.round(scrollY),
    ta: r(ta), send: r(send), box: r(box), lines: Math.round(ta.getBoundingClientRect().height / lh * 10) / 10,
    btnRows: [...new Set(btns.map(b => Math.round((b.top + b.bottom) / 2 / 8)))].length, btns,
    scrollW: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth, d.documentElement.scrollWidth, d.body.scrollWidth),
    focused: d.activeElement === ta, pinned: document.documentElement.classList.contains('vv-kbd') };
})()`;
async function main() {
  const { ch, ws } = await launch(); const c = new Cdp(ws); await c.open();
  const out = {};
  const page = async (w, h, url, touch) => {
    const { targetId } = await c.send('Target.createTarget', { url: 'about:blank' });
    const { sessionId: s } = await c.send('Target.attachToTarget', { targetId, flatten: true });
    await c.send('Page.enable', {}, s);
    await c.send('Network.enable', {}, s);
    await c.send('Network.setUserAgentOverride', { userAgent: UA, platform: 'iPhone' }, s);
    await c.send('Emulation.setDeviceMetricsOverride', { width: w, height: h, deviceScaleFactor: 3, mobile: touch }, s);
    if (touch) await c.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }, s);
    await c.send('Page.addScriptToEvaluateOnNewDocument', { source: "try { localStorage.setItem('cd-switcher-view', 'status'); } catch (e) {}\n" + FAKE_VV }, s);
    const ev = async expression => { const r = await c.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }, s); if (r.exceptionDetails) throw Error(expression.slice(0, 120) + ' ' + JSON.stringify(r.exceptionDetails).slice(0, 800)); return r.result.value; };
    const until = async (ex, ms = 30000) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (await ev(ex)) return; } catch (e) {} await sleep(150); }
      throw Error('timeout ' + ex); };
    const shot = async (name, clip) => { if (!A.shots) return; const r = await c.send('Page.captureScreenshot', { format: 'png', ...(clip ? { clip: { ...clip, scale: 1 } } : {}) }, s);
      fs.writeFileSync(path.join(A.shots, name + '.png'), Buffer.from(r.data, 'base64')); };
    await c.send('Page.navigate', { url: A.base + url }, s);
    return { ev, until, shot, close: () => c.send('Target.closeTarget', { targetId }) };
  };
  const inChat = (p, js) => p.ev(`${CHAT}.w.eval(${JSON.stringify(js)})`);
  const chatReady = p => p.until(`(() => { const x = ${CHAT}; return !!x.w && !!x.w.document.getElementById('input') && x.w.eval('typeof ROOM_OBJ !== "undefined" && !!ROOM_OBJ && !!ROOM_OBJ.participants'); })()`);
  const dashReady = p => p.until('typeof PROJECTS !== "undefined" && !!PROJECTS && ALL_ROWS.some(r => r.roomId === ' + JSON.stringify(A.task) + ')');
  const toList = async (p, row) => {
    if (await p.ev(`PH_PANE === 'list' && !!document.querySelector('${row}')`)) return;
    await p.ev(`document.getElementById('proj-switch').click(); 0`); await sleep(200);
    await p.ev(`document.querySelector('#proj-menu [data-ph-list]').click(); 0`);
    await p.until(`PH_PANE === 'list' && !!document.querySelector('${row}')`);
    await sleep(200);
  };
  const open = {
    dashPo: async p => { await dashReady(p); await toList(p, `#sw-list .sw-row[data-po="${A.proj}"]`);
      await p.ev(`document.querySelector('#sw-list .sw-row[data-po="${A.proj}"]').click(); 0`);
      await p.until(`document.body.classList.contains('po-dock') && !document.body.classList.contains('detail-open') && !!document.querySelector('#po-panel iframe.po-session:not([hidden])')`); },
    dashTask: async p => { await dashReady(p); await toList(p, `#sw-list .sw-row[data-room="${A.task}"]`);
      await p.ev(`document.querySelector('#sw-list .sw-row[data-room="${A.task}"]').click(); 0`);
      await p.until(`document.body.classList.contains('detail-open') && !!document.querySelector('#detail-panel iframe.dp-session')`); },
    sessPo: async () => {}, sessTask: async () => {}, sessThread: async () => {},
  };
  open.dashPoFine = open.dashPo; open.sessPoFine = open.sessPo;
  const urls = { dashPo: '/', dashTask: '/', sessPo: `/session?room=${A.po}`, sessTask: `/session?room=${A.task}`,
    sessThread: `/session?room=${A.po}&thread=${encodeURIComponent(A.thread)}` };
  urls.dashPoFine = urls.dashPo; urls.sessPoFine = urls.sessPo;
  // The keyboard as iOS opens it: focus in the box; the visual viewport half
  // the page's height; scrolled (pan) as far as Safari scrolls it to show the
  // focused field above the keyboard, or not scrolled (still); then the page's
  // own answer to the resize and scroll events, and a look.
  const keyboard = async (p, name, pan) => {
    await inChat(p, `document.getElementById('input').focus(); 0`);
    await sleep(150);
    const before = await p.ev(GEO);
    const vh = before.vh, vvh = Math.round(vh / 2);
    const top = pan ? Math.max(0, Math.min(vh - vvh, before.ta.bottom + 8 - vvh)) : 0;
    await p.ev(`window.__vv.h = ${vvh}; window.__vv.top = ${top}; visualViewport.dispatchEvent(new Event('resize')); visualViewport.dispatchEvent(new Event('scroll')); 0`);
    await sleep(1200);
    const g = await p.ev(GEO);
    // Only what the visual viewport shows; the Python side draws the keyboard under it.
    if (pan) await p.shot(name + '-keyboard', { x: 0, y: g.scrollY + top, width: g.vw, height: vvh });
    await p.ev(`window.__vv.h = null; window.__vv.top = 0; visualViewport.dispatchEvent(new Event('resize')); 0`);
    await inChat(p, `document.getElementById('input').blur(); 0`);
    await sleep(1000);
    return { before, ...g, panned: top };
  };
  // The keyboard goes but iOS leaves the visual viewport short and scrolled
  // (the installed app does): with no field in focus the page is whole again.
  const blurShort = async p => {
    await inChat(p, `document.getElementById('input').focus(); 0`);
    await sleep(150);
    const b = await p.ev(GEO), vvh = Math.round(b.vh / 2), top = Math.max(0, Math.min(b.vh - vvh, b.ta.bottom + 8 - vvh));
    await p.ev(`window.__vv.h = ${vvh}; window.__vv.top = ${top}; visualViewport.dispatchEvent(new Event('resize')); visualViewport.dispatchEvent(new Event('scroll')); 0`);
    await sleep(1200);
    const typing = await p.ev(GEO);
    await inChat(p, `document.getElementById('input').blur(); 0`);
    await sleep(1200);
    const g = await p.ev(GEO);
    await p.ev(`window.__vv.h = null; window.__vv.top = 0; visualViewport.dispatchEvent(new Event('resize')); 0`);
    await sleep(600);
    return { ...g, pinnedWhileTyping: typing.pinned };
  };
  try {
    for (const [w, h] of A.sizes) {
      const k = w + 'x' + h; out[k] = {};
      for (const name of A.pages) {
        const touch = !name.endsWith('Fine'), p = await page(w, h, urls[name], touch);
        try {
          await open[name](p);
          await chatReady(p); await sleep(900);
          const o = out[k][name] = { rest: await p.ev(GEO) };
          await p.shot(`${name}-${k}`);
          if (touch) {
            o.pan = await keyboard(p, `${name}-${k}`, true);
            o.still = await keyboard(p, `${name}-${k}`, false);
            o.blurShort = await blurShort(p);
          }
          o.after = await p.ev(GEO);
        } catch (e) { out[k][name] = { error: String(e && e.stack || e).slice(0, 600) }; }
        await p.close();
      }
    }
  } finally { try { ch.kill(); } catch (e) {} }
  if (A.shots) fs.writeFileSync(path.join(A.shots, 'measurements.json'), JSON.stringify(out, null, 2));
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
"""


@unittest.skipUnless(phone.NODE and phone.CHROME, 'needs Node and Chrome')
class IphoneSendBox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # A thread of the PO chat for /session?thread=, and the sizes and pages to load.
        real = phone.subprocess.run

        def run(cmd, *a, **k):
            import json
            if not (isinstance(cmd, list) and cmd and cmd[0] == phone.NODE):
                return real(cmd, *a, **k)
            args = json.loads(cmd[-1])
            args.update(sizes=SIZES, pages=PAGES, thread=cls.thread)
            return real(cmd[:-1] + [json.dumps(args)], *a, **k)
        real_set_po = phone.dashboard.set_project_po

        def set_po(proj, room):
            got = real_set_po(proj, room)
            msg = phone.chatroom.post_message(room, 'user', 'The send box on a phone, a thread of its own.')
            cls.thread = ((msg or {}).get('message') or {}).get('id', '')
            return got
        with mock.patch.object(phone, 'CDP_JS', JS), mock.patch.object(phone.subprocess, 'run', run), \
                mock.patch.object(phone.dashboard, 'set_project_po', set_po):
            phone.ThePhone.setUpClass.__func__(cls)
        cls.draw_keyboards()

    @classmethod
    def draw_keyboards(cls):
        # Each keyboard shot shows the visual viewport; a grey keyboard goes under it.
        shots = os.environ.get('ENSEMBLE_SHOTS', '')
        if not shots:
            return
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            return
        for size, pages in cls.got.items():
            for name, g in pages.items():
                f = os.path.join(shots, f'{name}-{size}-keyboard.png')
                if 'pan' not in g or not os.path.exists(f):
                    continue
                im = Image.open(f).convert('RGB')
                dpr = im.width / g['pan']['vw']
                kb = round(max(0, g['pan']['vh'] - g['pan']['vvH']) * dpr)
                out = Image.new('RGB', (im.width, im.height + kb), '#9aa0a6')
                out.paste(im, (0, 0))
                try:
                    font = ImageFont.load_default(size=round(16 * dpr))
                except TypeError:
                    font = ImageFont.load_default()
                ImageDraw.Draw(out).text((im.width // 2, im.height + kb // 2), 'keyboard', fill='white', font=font, anchor='mm')
                out.save(f)

    @classmethod
    def tearDownClass(cls):
        phone.ThePhone.tearDownClass.__func__(cls)

    def cases(self):
        return [(w, h, name, self.got[f'{w}x{h}'][name]) for w, h in SIZES for name in PAGES]

    def test_the_box_is_on_screen(self):
        for w, h, name, g in self.cases():
            with self.subTest(size=f'{w}x{h}', page=name):
                self.assertNotIn('error', g, g.get('error'))
                for state in ('rest', 'after'):
                    r = g[state]
                    self.assertEqual(r['scrollY'], 0, (state, r))
                    self.assertGreaterEqual(r['ta']['top'], 0, (state, r))
                    self.assertLessEqual(r['ta']['bottom'], h, (state, r))
                    self.assertGreaterEqual(r['send']['top'], 0, (state, r))
                    self.assertLessEqual(r['send']['bottom'], h, (state, r))
                    self.assertLessEqual(r['send']['right'], w, (state, r))

    def test_the_text_field_is_wide_and_two_lines(self):
        for w, h, name, g in self.cases():
            with self.subTest(size=f'{w}x{h}', page=name):
                self.assertNotIn('error', g, g.get('error'))
                r = g['rest']
                # The words take the box's width but for the buttons beside
                # them (+ and Send by touch; + , the mic and Send with a mouse).
                self.assertGreaterEqual(r['ta']['w'], (.5 if name.endswith('Fine') else .65) * w, r)
                self.assertGreaterEqual(r['lines'], 2, r)
                self.assertEqual(r['btnRows'], 1, r)
                # Beside the words, not a row above them (the To line pushed the
                # words under the buttons with a mouse).
                for btn in r['btns']:
                    self.assertGreaterEqual((btn['top'] + btn['bottom']) / 2, r['ta']['top'], (btn, r))

    def test_nothing_scrolls_sideways(self):
        for w, h, name, g in self.cases():
            with self.subTest(size=f'{w}x{h}', page=name):
                self.assertNotIn('error', g, g.get('error'))
                for state in ('rest', 'after'):
                    self.assertLessEqual(g[state]['scrollW'], w, (state, g[state]))

    def test_the_keyboard_keeps_the_box_above_it(self):
        for w, h, name, g in self.cases():
            with self.subTest(size=f'{w}x{h}', page=name):
                self.assertNotIn('error', g, g.get('error'))
                for mode in ('pan', 'still'):
                    if name.endswith('Fine'):
                        continue
                    k = g[mode]
                    top, bottom = k['vvTop'], k['vvTop'] + k['vvH']
                    for part in ('ta', 'send'):
                        # Inside what is visible, and the box right above the keyboard.
                        self.assertGreaterEqual(k[part]['top'], top - 1, (mode, part, k))
                        self.assertLessEqual(k[part]['bottom'], bottom + 1, (mode, part, k))
                    self.assertGreaterEqual(k['send']['bottom'], bottom - 60, (mode, k))
                    self.assertTrue(k['focused'], (mode, k))

    def test_the_page_is_whole_again_when_the_keyboard_went(self):
        # Blurred while the visual viewport stays short: not pinned, the box
        # back at the foot of the screen.
        for w, h, name, g in self.cases():
            if name.endswith('Fine'):
                continue
            with self.subTest(size=f'{w}x{h}', page=name):
                self.assertNotIn('error', g, g.get('error'))
                r = g['blurShort']
                self.assertFalse(r['focused'], r)
                self.assertFalse(r['pinned'], r)
                self.assertEqual(r['scrollY'], 0, r)
                self.assertLessEqual(r['send']['bottom'], h, r)
                self.assertGreaterEqual(r['send']['bottom'], h - 60, r)


if __name__ == '__main__':
    unittest.main()

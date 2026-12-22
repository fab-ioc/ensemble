"""A pasted image on an iPhone or a Mac (#454), on the page (static/attach.js),
run in Node; skipped without Node:

* attSniff names PNG, JPEG, GIF, WebP, TIFF, BMP, HEIC, HEIF and AVIF by
  their first bytes, and nothing else;
* a paste whose HTML is one data-URL <img> and no text is that picture;
  an <img> with text, two of them or a web address is not;
* attPrepare: an untyped or mistyped PNG gets its type (and an extension when
  its name has none); a HEIC or TIFF is drawn again (a photo as JPEG, a scan
  as PNG) with its name's extension changed; a picture the browser cannot
  read goes as it came; a plain file is untouched;
* attPasteInto: files are taken; an HTML picture is taken; a paste that says
  it holds an image and hands none over reads the clipboard
  (navigator.clipboard.read, image types only); text is left alone;
* attBox.add sends the converted file, and its chip is an image; a chip
  removed while its picture is got ready is never sent;
* words beside a picture (copied cells) paste as ever, a Finder copy's file
  name is not words; an HTML picture with a caption is left to the browser;
* the diff comment box (index.html) takes the same paste and makes its box
  only when a picture is taken.
"""
from __future__ import annotations

import own_home  # noqa: F401  (first: this run gets its own home)
import json
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ATTACH = (ROOT / "static" / "attach.js").read_text(encoding="utf-8").replace("\r\n", "\n")
INDEX = (ROOT / "index.html").read_text(encoding="utf-8").replace("\r\n", "\n")
NODE = shutil.which("node")

JS = r"""
const vm = require('vm');
const { attach, index: INDEX } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = {};
const sent = [];
let canDraw = true;
// A canvas that "draws" anything it is given and saves it as the asked type.
const ctx = {
  console, setTimeout, clearTimeout, File, Blob, Response, Uint8Array, atob, Event, out,
  URL: { createObjectURL: () => 'blob:x', revokeObjectURL() {} },
  fetch: async (url, o) => { sent.push({ name: o.body.name, type: o.body.type, size: o.body.size, head: Array.from(new Uint8Array(await o.body.slice(0, 4).arrayBuffer())) });
                             return { ok: true, status: 200, json: async () => ({ ok: true, name: o.body.name, path: 'p', url: '/u' }) }; },
  Image: class { set src(v) { setTimeout(() => canDraw ? (this.naturalWidth = 8000, this.naturalHeight = 6000, this.onload()) : this.onerror(), 0); } },
  document: { addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
              createElement: () => ({ getContext: () => ({ drawImage() {} }),
                                      toBlob(cb, t) { out.canvas = [this.width, this.height]; cb(new Blob([t === 'image/png' ? new Uint8Array([0x89, 80, 78, 71]) : new Uint8Array([0xff, 0xd8, 0xff, 0])], { type: t })); } }) },
  window: { addEventListener() {} }, navigator: {},
  localStorage: { length: 0, key: () => null, getItem: () => null, setItem() {}, removeItem() {} },
};
vm.createContext(ctx);
vm.runInContext(attach, ctx);
const run = src => vm.runInContext(src, ctx);
const bytes = (...a) => new Uint8Array(a.flatMap(x => typeof x === 'string' ? Array.from(x, c => c.charCodeAt(0)) : [x]));
const PNG = bytes(0x89, 'PNG', 13, 10, 26, 10, 0, 0, 0, 0);
const TIFF = bytes('II', 42, 0, 8, 0, 0, 0);
const HEIC = bytes(0, 0, 0, 24, 'ftypheic', 0, 0, 0, 0);
ctx.B = { PNG, TIFF, HEIC };

(async () => {
  out.sniff = [
    PNG, bytes(0xff, 0xd8, 0xff, 0xe0), bytes('GIF89a'), bytes('RIFF', 0, 0, 0, 0, 'WEBP'), TIFF, bytes('MM', 0, 42), bytes('BM', 0, 0),
    HEIC, bytes(0, 0, 0, 24, 'ftypmif1'), bytes(0, 0, 0, 24, 'ftypavif'), bytes(0, 0, 0, 24, 'ftypisom'), bytes('%PDF-1.7'), bytes(1, 2),
  ].map(b => run('attSniff')(b));

  const html = (h, t) => ({ getData: k => k === 'text/html' ? h : k === 'text/plain' ? (t || '') : '' });
  const png64 = Buffer.from(PNG).toString('base64');
  const one = run('attHtmlImage')(html(`<meta charset=utf-8><img src="data:image/png;base64,${png64}">`));
  out.html = {
    one: one.map(f => [f.name, f.type, f.size]),
    withText: run('attHtmlImage')(html(`<img src="data:image/png;base64,${png64}">`, 'hello')).length,
    two: run('attHtmlImage')(html(`<img src="data:image/png;base64,${png64}"><img src="data:image/png;base64,${png64}">`)).length,
    web: run('attHtmlImage')(html('<img src="https://example.com/a.png">')).length,
    none: run('attHtmlImage')(null).length,
  };

  const prep = async f => { const g = await run('attPrepare')(f); return [g.name, g.type, g === f]; };
  out.prepare = {
    untyped: await prep(new File([PNG], 'image', { type: '' })),
    mistyped: await prep(new File([PNG], 'shot.jpg', { type: 'image/jpeg' })),
    typed: await prep(new File([PNG], 'image.png', { type: 'image/png' })),
    heic: await prep(new File([HEIC], 'IMG_0001.HEIC', { type: 'image/heic' })),
    heicUntyped: await prep(new File([HEIC], 'image', { type: '' })),
    tiff: await prep(new File([TIFF], 'image.tiff', { type: 'image/tiff' })),
    pdf: await prep(new File([bytes('%PDF-1.7')], 'a.pdf', { type: 'application/pdf' })),
    plain: await prep({ name: 'x.png', type: 'image/png' }),
  };
  out.canvasPrep = out.canvas;
  canDraw = false;
  out.prepare.unreadable = await prep(new File([HEIC], 'IMG_0002.HEIC', { type: 'image/heic' }));
  canDraw = true;

  // ---- the paste
  const ev = data => { const e = { clipboardData: data, prevented: false, preventDefault() { e.prevented = true; } }; return e; };
  const added = [];
  const box = { add: (files, pasted) => added.push([files.map(f => [f.name, f.type]), pasted]) };
  const paste = data => { const e = ev(data); const took = run('attPasteInto')(e, box); return [took, e.prevented]; };
  out.paste = {};
  out.paste.filesOnly = paste({ items: [], files: [new File([PNG], 'image.png', { type: 'image/png' })], types: ['Files'] });
  out.paste.html = paste(Object.assign(html(`<img src="data:image/png;base64,${png64}">`), { items: [], types: ['text/html'] }));
  out.paste.text = paste(Object.assign(html('', 'hello'), { items: [{ kind: 'string', type: 'text/plain' }], types: ['text/plain'] }));
  out.paste.saysNoApi = paste(Object.assign(html(''), { items: [], types: ['image/png'] }));
  ctx.navigator.clipboard = { read: async () => [{ types: ['text/plain'], getType: async () => new Blob(['x']) },
                                                  { types: ['image/png'], getType: async () => new Blob([PNG], { type: 'image/png' }) }] };
  out.paste.saysRead = paste(Object.assign(html(''), { items: [], types: ['image/png'] }));
  out.paste.saysWithText = paste(Object.assign(html('', 'words'), { items: [], types: ['image/png', 'text/plain'] }));
  // words beside a picture paste as ever; a file's own name (a Finder copy) is not words
  out.paste.cells = paste(Object.assign(html('', 'a\tb\n1\t2'), { items: [], files: [new File([PNG], 'image.png', { type: 'image/png' })], types: ['Files', 'text/plain'] }));
  out.paste.finder = paste(Object.assign(html('', 'plan.pdf'), { items: [], files: [new File(['%PDF'], 'plan.pdf', { type: 'application/pdf' })], types: ['Files', 'text/plain'] }));
  out.paste.caption = paste(Object.assign(html(`<p>A caption</p><img src="data:image/png;base64,${png64}">`), { items: [], types: ['text/html'] }));
  // a caption in the HTML beside a picture file, or beside a type that names an image: the words paste as ever
  // the plain text only the file's name, the caption only in the HTML: the page puts the caption in (review 3)
  const field = () => ({ tagName: 'TEXTAREA', value: 'Look: ', selectionStart: 6, selectionEnd: 6, inputs: 0, focus() {},
    setRangeText(t, a, b) { this.value = this.value.slice(0, a) + t + this.value.slice(b); }, dispatchEvent() { this.inputs++; } });
  const pasteIn = data => { const e = ev(data); e.target = field(); const took = run('attPasteInto')(e, box); return [took, e.prevented, e.target.value, e.target.inputs]; };
  out.paste.mixed = pasteIn(Object.assign(html(`<p>A caption</p><p>second line</p><img src="x.png">`, 'image.png'), { items: [], files: [new File([PNG], 'image.png', { type: 'image/png' })], types: ['Files', 'text/plain', 'text/html'] }));
  out.paste.captionFileIn = pasteIn(Object.assign(html(`<p>A caption</p><img src="x.png">`), { items: [], files: [new File([PNG], 'image.png', { type: 'image/png' })], types: ['Files', 'text/html'] }));
  out.paste.captionFile = paste(Object.assign(html(`<p>A caption</p><img src="x.png">`), { items: [], files: [new File([PNG], 'image.png', { type: 'image/png' })], types: ['Files', 'text/html'] }));
  out.paste.captionSays = paste(Object.assign(html(`<p>A caption</p><img src="x.png">`), { items: [], types: ['image/png', 'text/html'] }));
  out.paste.nameOnlyHtml = paste(Object.assign(html(`<span>image.png</span>`), { items: [], files: [new File([PNG], 'image.png', { type: 'image/png' })], types: ['Files', 'text/html'] }));
  out.htmlWords = [run('attHtmlWords')('<style>p{}</style><!-- x --><img src=x>&nbsp;'), run('attHtmlWords')('<b>Hi</b>')];
  await new Promise(r => setTimeout(r, 10));
  out.added = added;
  // the diff comment box (index.html): the same paste, its box made only when a picture is taken
  const dcx = INDEX.slice(INDEX.indexOf('  box.onpaste = e => {'), INDEX.indexOf('  const onDcx = '));
  ctx.dcxMade = 0; ctx.dcxAdded = [];
  run(`var dcxBox = {}; var dcxV = { draft: { note: '' } };
       var drAtt = (v, d) => { dcxMade++; return { add: (files, pasted) => dcxAdded.push([files.map(f => f.name), pasted]) }; };
       (function (v, box) {` + dcx + `})(dcxV, dcxBox);`);
  const dcxPaste = data => { const e = ev(data); e.target = { matches: s => s === '.dcx textarea' }; run('dcxBox.onpaste')(e); return e.prevented; };
  out.dcx = { text: dcxPaste(Object.assign(html('', 'hello'), { items: [], types: ['text/plain'] })), madeAfterText: ctx.dcxMade,
              pic: dcxPaste({ items: [], files: [new File([PNG], 'image', { type: '' })], types: ['Files'], getData: () => '' }) };
  out.dcx.made = ctx.dcxMade; out.dcx.added = ctx.dcxAdded;
  ctx.navigator.clipboard = { read: async () => { const e = new Error('no'); e.name = 'NotAllowedError'; throw e; } };
  out.denied = await run('attClipboardImages')().then(() => '', e => e.message);
  ctx.navigator.clipboard = {};
  out.noApi = await run('attClipboardImages')().then(() => '', e => e.message);

  // ---- the box sends the converted picture
  let changes = 0;
  ctx.onChange = () => { changes++; };
  run(`var box = attBox(() => 'room-1', onChange);`);
  run(`box.add([new File([B.HEIC], 'IMG_0003.HEIC', { type: 'image/heic' })], false)`);
  out.chipBefore = run('box.list[0].image');
  await new Promise(r => setTimeout(r, 30));
  out.sentBox = sent;
  out.chipAfter = run('({ image: box.list[0].image, state: box.list[0].state, preview: box.list[0].preview })');
  // a chip removed while its picture is got ready is never sent
  const before = sent.length;
  run(`var box2 = attBox(() => 'room-1', () => {});`);
  run(`box2.add([new File([B.HEIC], 'IMG_0004.HEIC', { type: 'image/heic' })], false); box2.remove(box2.list[0].id)`);
  await new Promise(r => setTimeout(r, 30));
  out.removedSent = sent.length - before;
  process.stdout.write(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node is not installed")
class PasteImagePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        res = subprocess.run([NODE, "-e", JS], input=json.dumps({"attach": ATTACH, "index": INDEX}), capture_output=True,
                             text=True, timeout=60)
        if res.returncode:
            raise AssertionError(res.stderr)
        cls.out = json.loads(res.stdout)

    def test_sniff(self):
        self.assertEqual(self.out["sniff"], [
            "image/png", "image/jpeg", "image/gif", "image/webp", "image/tiff", "image/tiff", "image/bmp",
            "image/heic", "image/heif", "image/avif", "", "", ""])

    def test_a_picture_sent_as_html(self):
        h = self.out["html"]
        self.assertEqual(h["one"], [["image", "image/png", 12]])
        self.assertEqual([h["withText"], h["two"], h["web"], h["none"]], [0, 0, 0, 0])

    def test_prepare(self):
        p = self.out["prepare"]
        self.assertEqual(p["untyped"], ["image.png", "image/png", False])
        self.assertEqual(p["mistyped"], ["shot.png", "image/png", False])
        self.assertEqual(p["typed"], ["image.png", "image/png", True])
        self.assertEqual(p["heic"], ["IMG_0001.jpg", "image/jpeg", False])
        self.assertEqual(p["heicUntyped"], ["image.jpg", "image/jpeg", False])
        self.assertEqual(p["tiff"], ["image.png", "image/png", False])
        self.assertEqual(p["pdf"], ["a.pdf", "application/pdf", True])
        self.assertEqual(p["plain"], ["x.png", "image/png", True])
        self.assertEqual(p["unreadable"], ["IMG_0002.HEIC", "image/heic", True])
        # 8000 x 6000 is 48 Mpx: scaled to about 16 Mpx, the same shape.
        w, h = self.out["canvasPrep"]
        self.assertLessEqual(w * h, 16_000_000)
        self.assertAlmostEqual(w / h, 4 / 3, places=2)

    def test_paste(self):
        p = self.out["paste"]
        self.assertEqual(p["filesOnly"], [True, True])
        self.assertEqual(p["html"], [True, True])
        self.assertEqual(p["text"], [False, False])
        self.assertEqual(p["saysNoApi"], [False, False])
        self.assertEqual(p["saysRead"], [True, True])
        self.assertEqual(p["saysWithText"], [False, False])
        self.assertEqual(self.out["added"], [
            [[["image.png", "image/png"]], True],
            [[["image", "image/png"]], True],
            [[["image.png", "image/png"]], True],
            [[["plan.pdf", "application/pdf"]], True],
            [[["image.png", "image/png"]], True],   # mixed
            [[["image.png", "image/png"]], True],   # captionFileIn
            [[["image.png", "image/png"]], True],   # captionFile
            [[["image.png", "image/png"]], True],   # nameOnlyHtml
            [[["image.png", "image/png"]], True],   # the clipboard read, which comes last
        ])
        # cells: the picture is taken and the words paste; a Finder copy's name is not words
        self.assertEqual(p["cells"], [True, False])
        self.assertEqual(p["finder"], [True, True])
        # a picture with a caption is left to the browser
        self.assertEqual(p["caption"], [False, False])
        # a caption beside a picture file: the file is taken, the page puts the words in; beside a type
        # that names an image: no clipboard read, the words paste; HTML showing only the name is not words
        self.assertEqual(p["captionFile"], [True, True])
        # the plain text only the file's name, the caption only in the HTML: the page puts the caption in
        self.assertEqual(p["mixed"], [True, True, "Look: A caption\nsecond line", 1])
        self.assertEqual(p["captionFileIn"], [True, True, "Look: A caption", 1])
        self.assertEqual(p["captionSays"], [False, False])
        self.assertEqual(p["nameOnlyHtml"], [True, True])
        self.assertEqual(self.out["htmlWords"], ["", "Hi"])

    def test_the_diff_comment_box(self):
        d = self.out["dcx"]
        self.assertEqual([d["text"], d["madeAfterText"]], [False, 0])
        self.assertEqual([d["pic"], d["made"], d["added"]], [True, 1, [[["image"], True]]])

    def test_a_chip_removed_while_got_ready_is_not_sent(self):
        self.assertEqual(self.out["removedSent"], 0)

    def test_clipboard_errors_have_words(self):
        self.assertEqual(self.out["denied"], "reading the clipboard was not allowed")
        self.assertEqual(self.out["noApi"], "this browser cannot read pictures from the clipboard here")

    def test_the_box_sends_the_converted_picture(self):
        self.assertTrue(self.out["chipBefore"])
        self.assertEqual(len(self.out["sentBox"]), 1)
        s = self.out["sentBox"][0]
        self.assertEqual([s["name"], s["type"], s["head"][:3]], ["IMG_0003.jpg", "image/jpeg", [0xff, 0xd8, 0xff]])
        self.assertEqual(self.out["chipAfter"], {"image": True, "state": "ok", "preview": "blob:x"})


if __name__ == "__main__":
    unittest.main()

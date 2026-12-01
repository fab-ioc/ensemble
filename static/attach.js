// ---- Files pasted, dropped or picked into a chat box: begin -----------------
// session.html (the chat box, an ask being written, a comment on a passage)
// and index.html (a comment on a diff's lines, the Files panel) share this. A
// pasted, dropped or picked file is uploaded at once to the hub (POST
// /api/room/attachment, stored in the room's attachments folder) and shows as
// a chip with a remove ×; the message then carries the stored names, and the
// hub ends what it types into the agent with one "[image] <absolute path>"
// line per image and one "[file] <absolute path>" line per other file
// (message_refs.py). A balloon shows images as thumbnails, other files as a
// chip (type, name, size) that opens in the file view or downloads.
// tests/test_attach_page.py runs this file in Node.
const ATT_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
const ATT_MAX = 20 * 1024 * 1024;
const ATT_PREFIX = '[image] ';
const ATT_FILE_PREFIX = '[file] ';
const ATT_IMAGE_EXT = /\.(png|jpe?g|gif|webp)$/i;
// What the file view can show (text, Markdown, code, a PDF, an image, a page
// sandboxed): a click on such a chip opens it there; anything else downloads.
const ATT_VIEW_EXT = /\.(md|markdown|txt|text|log|csv|tsv|json|jsonl|ya?ml|toml|ini|cfg|conf|xml|html?|css|js|mjs|cjs|ts|tsx|jsx|py|rb|go|rs|java|kt|c|h|cc|cpp|hpp|cs|swift|php|sh|bash|ps1|bat|sql|diff|patch|pdf|png|jpe?g|gif|webp|svg|bmp|ico)$/i;

// The files in a paste or a drop (a ClipboardEvent's clipboardData or a
// DragEvent's dataTransfer), as Files; `only` keeps those it accepts.
function attTake(dt, only) {
  if (!dt) return [];
  const out = [];
  for (const it of Array.from(dt.items || [])) {
    if (it && it.kind === 'file' && (!only || only(it))) {
      const f = it.getAsFile && it.getAsFile();
      if (f) out.push(f);
    }
  }
  if (!out.length) for (const f of Array.from(dt.files || [])) if (f && (!only || only(f))) out.push(f);
  return out;
}
// A paste whose text is only a picture (<img src="data:image/...">), as some
// apps put an image on the clipboard: that picture, as a File; else none.
function attHtmlImage(dt) {
  if (!dt || typeof dt.getData !== 'function') return [];
  let html = '', text = '';
  try { html = dt.getData('text/html') || ''; text = dt.getData('text/plain') || ''; } catch (e) { return []; }
  const imgs = html.match(/<img\b[^>]*>/gi) || [];
  if (imgs.length !== 1 || text.trim() || attHtmlWords(html)) return [];
  const m = /\bsrc\s*=\s*["']?data:(image\/[\w.+-]+);base64,([A-Za-z0-9+/=\s]+)/i.exec(imgs[0]);
  if (!m || typeof atob !== 'function') return [];
  try {
    const bin = atob(m[2].replace(/\s+/g, '')), bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return [new File([bytes], 'image', { type: m[1].toLowerCase() })];
  } catch (e) { return []; }
}
// The words an HTML paste shows (tags, scripts, styles and spaces left out;
// a paragraph, a line break, a row or an item starts a new line).
const ATT_ENT = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ', '#39': "'", '#160': ' ', '#xa0': ' ' };
const attHtmlWords = html => String(html || '').replace(/<(script|style|head|title)\b[\s\S]*?<\/\1\s*>/gi, '')
  .replace(/<!--[\s\S]*?-->/g, '').replace(/<br\b[^>]*>|<\/(p|div|li|tr|h[1-6]|blockquote|pre)\s*>/gi, '\n')
  .replace(/<(td|th)\b[^>]*>/gi, ' ').replace(/<[^>]*>/g, '')
  .replace(/&(amp|lt|gt|quot|apos|nbsp|#39|#160|#xa0);/gi, (m, k) => ATT_ENT[k.toLowerCase()])
  .split('\n').map(l => l.replace(/[ \t]+/g, ' ').trim()).filter(Boolean).join('\n');
// Whether some words are more than the files' own names (what a copy in Finder
// or Explorer puts on the clipboard as text).
function attWordsBeyond(text, files) {
  const names = new Set((files || []).map(f => String((f && f.name) || '')));
  const lines = String(text || '').split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  return lines.length > 0 && !lines.every(l => names.has(l) || names.has(l.split(/[\\/]/).pop()));
}
// Whether a paste's plain text is worth keeping beside its files (copied cells,
// a part of a document): the browser then pastes it as ever.
function attPasteText(dt, files) {
  try { return attWordsBeyond((dt && dt.getData && dt.getData('text/plain')) || '', files); } catch (e) { return false; }
}
// The words of a paste's HTML (a caption) when its plain text has none worth
// keeping (empty, or only a file's name): a text box would paste only that
// plain text, so these are put in by the page (attInsertText). '' when none.
function attPasteCaption(dt, files) {
  if (attPasteText(dt, files)) return '';
  let words = '';
  try { words = attHtmlWords(dt && dt.getData && dt.getData('text/html')); } catch (e) { return ''; }
  return attWordsBeyond(words, files) ? words : '';
}
// Puts text into a text box where its caret is, as a paste would (undo keeps it
// where the browser can).
function attInsertText(field, text) {
  if (!field || !text || !/^(TEXTAREA|INPUT)$/.test(field.tagName || '')) return;
  if (field.focus) field.focus();
  let done = false;
  try { done = typeof document !== 'undefined' && typeof document.execCommand === 'function' && document.activeElement === field && document.execCommand('insertText', false, text); } catch (e) {}
  if (done) return;
  field.setRangeText(text, field.selectionStart, field.selectionEnd, 'end');
  field.dispatchEvent(new Event('input', { bubbles: true }));
}
// Whether a paste says it holds an image although no file came with it (a
// browser that lists the kind but hands nothing over): the clipboard can then
// be read instead (attClipboardImages).
const attSaysImage = dt => !!dt && Array.from(dt.types || []).some(t => t === 'Files' || /^image\//i.test(t));

// What the first bytes of a file say it is: a MIME type, or ''.
function attSniff(b) {
  if (!b || b.length < 4) return '';
  const at = (i, s) => s.split('').every((c, k) => b[i + k] === c.charCodeAt(0));
  if (b[0] === 0x89 && at(1, 'PNG')) return 'image/png';
  if (b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return 'image/jpeg';
  if (at(0, 'GIF8')) return 'image/gif';
  if (at(0, 'RIFF') && at(8, 'WEBP')) return 'image/webp';
  if ((at(0, 'II') && b[2] === 42 && b[3] === 0) || (at(0, 'MM') && b[2] === 0 && b[3] === 42)) return 'image/tiff';
  if (at(0, 'BM')) return 'image/bmp';
  if (at(4, 'ftyp')) {
    const brand = String.fromCharCode(b[8], b[9], b[10], b[11]).toLowerCase();
    if (/^(heic|heix|hevc|hevx|heim|heis|hevm|hevs)$/.test(brand)) return 'image/heic';
    if (/^(mif1|msf1|heif)$/.test(brand)) return 'image/heif';
    if (brand === 'avif' || brand === 'avis') return 'image/avif';
  }
  return '';
}
// Kinds of image the hub stores as a plain file and a browser other than
// Safari cannot show: a paste, a drop or a pick of one is drawn again in the
// page as a PNG (a screenshot, a scan) or a JPEG (a photo).
const ATT_REDRAW = /^image\/(heic|heif|tiff|x-tiff|bmp|x-ms-bmp|avif)$/i;
const ATT_PHOTO = /^image\/(heic|heif|avif)$/i;
const attExtOf = type => ({ 'image/png': '.png', 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp' })[type] || '';
// A file's own name with another extension ("IMG_1.HEIC" → "IMG_1.jpg").
const attRenamed = (name, type) => (String(name || 'image').replace(/\.[A-Za-z0-9]{1,5}$/, '') || 'image') + attExtOf(type);
// Whether a name already ends as a `type` should (".jpeg" is a JPEG's too).
const attNameFits = (name, type) => !!name && (attExtOf(type) === '.jpg' ? /\.jpe?g$/i : new RegExp('\\' + attExtOf(type) + '$', 'i')).test(name);
async function attHead(f) {
  const part = f.slice(0, 16);
  const buf = typeof part.arrayBuffer === 'function' ? await part.arrayBuffer() : await new Response(part).arrayBuffer();
  return new Uint8Array(buf);
}
// The picture drawn on a canvas and saved as `type`; at most ~16 million
// pixels (iOS's canvas limit), scaled down past that. Rejects when the
// browser cannot read the picture.
async function attRedraw(f, photo) {
  const url = URL.createObjectURL(f);
  try {
    const img = await new Promise((ok, no) => {
      const i = new Image();
      i.onload = () => ok(i); i.onerror = () => no(new Error('this browser cannot read the picture'));
      i.src = url;
    });
    let w = img.naturalWidth, h = img.naturalHeight;
    if (!w || !h) throw new Error('the picture is empty');
    const k = Math.min(1, Math.sqrt(16e6 / (w * h)));
    w = Math.max(1, Math.floor(w * k)); h = Math.max(1, Math.floor(h * k));
    const c = document.createElement('canvas');
    c.width = w; c.height = h;
    c.getContext('2d').drawImage(img, 0, 0, w, h);
    const blob = t => new Promise(ok => c.toBlob(ok, t, 0.9));
    let b = await blob(photo ? 'image/jpeg' : 'image/png');
    if (b && b.size > ATT_MAX && !photo) b = await blob('image/jpeg');
    if (!b) throw new Error('the picture could not be saved');
    return new File([b], attRenamed(f.name, b.type), { type: b.type });
  } finally { try { URL.revokeObjectURL(url); } catch (e) {} }
}
// A file ready to upload, as the hub and the file view can show it: an image
// whose type is missing or wrong gets the one its bytes say; a HEIC, HEIF,
// AVIF, TIFF or BMP is drawn again as a PNG or a JPEG. Anything else, and an
// image this browser cannot read, is the file as it came.
async function attPrepare(f) {
  if (!f || typeof f.slice !== 'function' || typeof File !== 'function') return f;
  let kind = '';
  try { kind = attSniff(await attHead(f)); } catch (e) { return f; }
  if (ATT_TYPES.includes(kind))
    return kind === f.type ? f : new File([f], attNameFits(f.name, kind) ? f.name : attRenamed(f.name, kind), { type: kind });
  const type = kind || String(f.type || '').toLowerCase();
  if (!ATT_REDRAW.test(type) || typeof document === 'undefined' || typeof Image !== 'function') return f;
  try { return await attRedraw(f, ATT_PHOTO.test(type)); } catch (e) { return f; }
}
// The images on the system clipboard, read with navigator.clipboard.read():
// what a phone's "Paste an image" does, since iOS offers no Paste in a text
// box for a clipboard holding only a picture. Safari asks first with its own
// "Paste" bubble. Call it straight from a tap or a click. Resolves the images
// as Files (none when the clipboard holds no picture); rejects with words to
// show when the browser cannot read it or the person declined.
async function attClipboardImages() {
  const clip = typeof navigator !== 'undefined' && navigator.clipboard;
  if (!clip || typeof clip.read !== 'function') throw new Error('this browser cannot read pictures from the clipboard here');
  let items;
  try { items = await clip.read(); }
  catch (e) { throw new Error(e && e.name === 'NotAllowedError' ? 'reading the clipboard was not allowed' : 'the clipboard could not be read'); }
  const out = [];
  for (const it of items || []) {
    const t = (it.types || []).find(x => /^image\//i.test(x));
    if (!t) continue;
    const b = await it.getType(t);
    const type = (b && b.type) || t;
    out.push(new File([b], 'image' + (attExtOf(type) || '.' + (type.split('/')[1] || 'png')), { type }));
  }
  return out;
}

// Images only (PNG, JPEG, GIF, WebP): the feedback form keeps to those.
const attImages = dt => attTake(dt, x => ATT_TYPES.includes(x.type));
// Every file, of any kind. Text is not a file.
const attFiles = dt => attTake(dt, null);
const attIsImage = f => !!f && (ATT_TYPES.includes(f.type) || (!f.type && ATT_IMAGE_EXT.test(f.name || '')));
// A picture, of a kind shown as is or drawn again (attPrepare): its chip is an image's.
const attLooksImage = f => attIsImage(f) || (!!f && (ATT_REDRAW.test(f.type || '') || /\.(heic|heif|tiff?|bmp|avif)$/i.test(f.name || '')));

// "2026-09-16 14.03.27 screenshot.png": what a pasted image is called.
function attStampName(d, type) {
  d = d || new Date();
  const p = n => String(n).padStart(2, '0');
  const ext = { 'image/jpeg': '.jpg', 'image/gif': '.gif', 'image/webp': '.webp' }[type] || '.png';
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}.${p(d.getMinutes())}.${p(d.getSeconds())} screenshot${ext}`;
}

// A dropped or picked file keeps its name, and so does a pasted file that is
// not an image (a PDF copied in Explorer or Finder). A pasted image (the
// browser calls it image.png, or nothing) is named by the hub.
const attGivenName = (f, pasted) => (!f || !f.name || /^image\.\w+$/i.test(f.name) || (pasted && attIsImage(f))) ? '' : f.name;

const attUrl = (room, name) => '/api/room/attachment?room=' + encodeURIComponent(room) + '&name=' + encodeURIComponent(name);

// "12 KB", "3.4 MB": a file's size for a chip.
function attSize(n) {
  n = Number(n);
  if (!isFinite(n) || n < 0) return '';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return Math.max(1, Math.round(n / 1024)) + ' KB';
  return (n / 1048576).toFixed(n < 10 * 1048576 ? 1 : 0) + ' MB';
}
const attExt = name => { const m = /\.([A-Za-z0-9]{1,5})$/.exec(String(name || '')); return m ? m[1].toUpperCase() : ''; };
// The small tile that says a file's kind: its extension, or a plain mark.
const attIcon = (name, esc) => `<span class="att-ico" aria-hidden="true">${esc(attExt(name).slice(0, 4) || 'FILE')}</span>`;

// Upload one file for a room: resolves {name, path, url, room, size, image},
// rejects with the hub's words.
async function attUpload(room, file, name) {
  if (!room) throw new Error('there is no chat to attach it to yet');
  if (file.size > ATT_MAX) throw new Error(`the file is ${(file.size / 1048576).toFixed(1)} MB; a file can be at most 20 MB`);
  const r = await fetch('/api/room/attachment?room=' + encodeURIComponent(room) + (name ? '&name=' + encodeURIComponent(name) : ''),
    { method: 'POST', headers: { 'Content-Type': file.type || 'application/octet-stream' }, body: file });
  let d = null;
  try { d = await r.json(); } catch (e) {}
  if (!r.ok || !d || !d.ok) throw new Error((d && (d.message || d.error)) || ('error ' + r.status));
  return { name: d.name, path: d.path, url: d.url || attUrl(room, d.name), room,
           size: d.size != null ? d.size : file.size, image: d.image != null ? !!d.image : ATT_IMAGE_EXT.test(d.name || '') };
}

// The line a stored file is named by in a message: "[image] " or "[file] ".
const attLinePrefix = name => ATT_IMAGE_EXT.test(String(name || '')) ? ATT_PREFIX : ATT_FILE_PREFIX;
const ATT_LINE = /^\[(image|file)\] (\S.*)$/;
// A text's "[image] <path>" and "[file] <path>" lines at its end: { words, paths }.
function attSplit(text) {
  const lines = String(text || '').replace(/\r\n/g, '\n').replace(/\s+$/, '').split('\n');
  let n = lines.length;
  while (n && ATT_LINE.test(lines[n - 1])) n--;
  if (n === lines.length) return { words: String(text || ''), paths: [] };
  return { words: lines.slice(0, n).join('\n').replace(/\s+$/, ''), paths: lines.slice(n).map(l => l.match(ATT_LINE)[2].trim()) };
}
const attBase = p => String(p || '').split(/[\\/]/).pop();
// A path where this chat keeps its files (a task folder's attachments, or
// <state>/attachments/<room id>): only those can be shown from the hub.
function attOwn(room, p) {
  const parts = String(p || '').split(/[\\/]/);
  const dir = parts[parts.length - 2] || '', up = parts[parts.length - 3] || '';
  return !!room && (dir === 'attachments' || (dir === room && up === 'attachments'));
}

// The sizes of stored files a balloon shows, asked of the hub once each
// (GET ...&info=1) and written into every chip that waits for one.
const ATT_SIZES = new Map();
function attFillSizes(root) {
  if (!root || !root.querySelectorAll || typeof fetch !== 'function') return;
  for (const el of root.querySelectorAll('[data-att-size]')) {
    const u = el.getAttribute('data-att-size');
    if (!u || el.textContent) continue;
    let p = ATT_SIZES.get(u);
    if (!p) {
      p = fetch(u + '&info=1').then(r => r.ok ? r.json() : null).then(d => (d && d.size != null ? attSize(d.size) : ''), () => '');
      ATT_SIZES.set(u, p);
    }
    p.then(s => { if (s && !el.textContent) el.textContent = s; });
  }
}

// A balloon's files: images as thumbnails that open full size in a new tab;
// any other file as a chip that opens in the file view (viewHref(path), when
// the page gives one and the file view can show it) or else downloads.
function attThumbsHtml(room, paths, esc, viewHref) {
  if (!paths || !paths.length || !room) return '';
  const imgs = paths.filter(p => ATT_IMAGE_EXT.test(attBase(p))), files = paths.filter(p => !ATT_IMAGE_EXT.test(attBase(p)));
  return '<div class="att-thumbs">' + imgs.map(p => {
    const name = attBase(p), u = attUrl(room, name);
    return `<a class="att-thumb" href="${esc(u)}" target="_blank" rel="noopener" title="${esc(name)}"><img src="${esc(u)}" alt="${esc(name)}" loading="lazy"></a>`;
  }).join('') + files.map(p => {
    const name = attBase(p), u = attUrl(room, name);
    const view = viewHref && ATT_VIEW_EXT.test(name);
    const href = view ? viewHref(p) : u + '&download=1';
    return `<a class="att-file" href="${esc(href)}"${view ? ' target="_blank" rel="noopener"' : ` download="${esc(name)}"`} title="${esc((view ? 'Open ' : 'Download ') + name)}">`
      + attIcon(name, esc) + `<span class="att-name">${esc(name)}</span><span class="att-size" data-att-size="${esc(u)}"></span></a>`;
  }).join('') + '</div>';
}

// The files of one box being written: a chip each, uploading, stored or
// refused. room() says where they go; changed() is called whenever the list
// or a chip's state changes (to redraw and to turn Send on or off).
function attBox(room, changed) {
  const list = [];
  let seq = 0;
  const box = {
    list,
    add(files, pasted) {
      for (const f of files || []) {
        const image = attLooksImage(f);
        const it = { id: 'att' + (++seq), label: attGivenName(f, pasted) || (image ? 'screenshot' : (f.name || 'file')), state: 'up', err: '', name: '', url: '', room: '',
                     size: f.size, image };
        it.preview = '';
        if (attIsImage(f)) { try { it.preview = URL.createObjectURL(f); } catch (e) {} }
        list.push(it);
        // A HEIC or TIFF is drawn again as a PNG or JPEG first (attPrepare).
        attPrepare(f).then(g => {
          if (g !== f && attIsImage(g) && list.includes(it)) {
            if (it.preview) { try { URL.revokeObjectURL(it.preview); } catch (e) {} }
            try { it.preview = URL.createObjectURL(g); } catch (e) { it.preview = ''; }
            Object.assign(it, { size: g.size, image: true });
            changed(box);
          }
          // Removed while it was got ready: never sent.
          return list.includes(it) ? attUpload(room(), g, attGivenName(g, pasted)) : null;
        }).then(res => {
          if (res) Object.assign(it, res, { state: 'ok', label: res.name });
        }, e => {
          it.state = 'err'; it.err = (e && e.message) || 'not uploaded';
        }).then(() => { if (list.includes(it)) changed(box); });
      }
      if (files && files.length) changed(box);
    },
    // Files already stored ({room, name}), as a comment being edited has them.
    keep(images) {
      for (const x of images || []) {
        if (!x || !x.room || !x.name) continue;
        list.push({ id: 'att' + (++seq), label: x.name, state: 'ok', err: '', name: x.name, room: x.room, url: attUrl(x.room, x.name), preview: '',
                    image: ATT_IMAGE_EXT.test(x.name) });
      }
    },
    remove(id) {
      const i = list.findIndex(x => x.id === id);
      if (i < 0) return;
      const [it] = list.splice(i, 1);
      if (it.preview) { try { URL.revokeObjectURL(it.preview); } catch (e) {} }
      changed(box);
    },
    clear() { for (const it of list.splice(0)) if (it.preview) { try { URL.revokeObjectURL(it.preview); } catch (e) {} } changed(box); },
    busy: () => list.some(x => x.state === 'up'),
    failed: () => list.filter(x => x.state === 'err'),
    // What a message carries: {room, name} of each stored file.
    stored: () => list.filter(x => x.state === 'ok').map(x => ({ room: x.room, name: x.name })),
    html(esc) {
      if (!list.length) return '';
      return list.map(x => {
        const what = x.image ? 'image' : 'file';
        const shown = x.state === 'up' ? 'Uploading…' : x.state === 'err' ? 'Not uploaded' : x.label;
        const size = !x.image && x.state !== 'err' && x.size != null ? attSize(x.size) : '';
        return `<span class="att-chip${x.state === 'err' ? ' err' : ''}${x.image ? '' : ' file'}" data-att="${esc(x.id)}" title="${esc(x.state === 'err' ? 'Not uploaded: ' + x.err : x.state === 'up' ? 'Uploading ' + x.label + '…' : x.label + (size ? ', ' + size : ''))}">`
          + (x.image ? (x.state !== 'err' && (x.url || x.preview) ? `<img src="${esc(x.url || x.preview)}" alt="">` : '') : attIcon(x.label, esc))
          + `<span class="att-name">${esc(x.image || x.state === 'err' ? shown : x.label)}</span>`
          + (size ? `<span class="att-size">${esc(size)}</span>` : '')
          + `<button type="button" class="att-x" data-att-x="${esc(x.id)}" title="Remove this ${what}" aria-label="Remove ${esc(x.label)}">×</button></span>`;
      }).join('');
    },
  };
  return box;
}

// Paste and drop on a box: files go to it (and nothing else happens); text
// pastes as ever. `zone` takes drops, `field` pastes; either may be the same.
function attWire(field, zone, box) {
  if (field) field.addEventListener('paste', e => attPasteInto(e, box));
  if (zone) {
    zone.addEventListener('dragover', e => {
      const dt = e.dataTransfer;
      if (dt && Array.from(dt.types || []).includes('Files')) { e.preventDefault(); dt.dropEffect = 'copy'; }
    });
    zone.addEventListener('drop', e => {
      const files = attFiles(e.dataTransfer);
      if (!files.length) return;
      e.preventDefault();
      e.stopPropagation();
      box.add(files, false);
    });
  }
}

// A paste on a box: its files (an image typed or not, a HEIC, a TIFF, any
// file), else a picture that came as HTML, go to the box, and the paste goes
// no further unless it also holds plain words (attPasteText; a caption only in its
// HTML is put in by the page, attPasteCaption); a paste that says it holds an image but hands none over, and has no
// words, reads the clipboard instead (Safari asks first); text pastes as ever. True when the
// paste was taken.
function attPasteInto(e, box) {
  const dt = e && e.clipboardData;
  let files = attFiles(dt);
  if (!files.length) files = attHtmlImage(dt);
  // Files and words together (cells copied from a spreadsheet, a part of a
  // document): the files are attached and the words paste as ever.
  // A caption only in the HTML (the plain text empty, or only the file's name):
  // the page puts it in, as the box would paste only that plain text.
  if (files.length) {
    if (!attPasteText(dt, files)) { e.preventDefault(); attInsertText(e.target, attPasteCaption(dt, files)); }
    box.add(files, true);
    return true;
  }
  if (attSaysImage(dt) && !attPasteText(dt, []) && !attPasteCaption(dt, []) && typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.read) {
    e.preventDefault();
    attClipboardImages().then(got => { if (got.length) box.add(got, true); }, () => {});
    return true;
  }
  return false;
}

// A picker for a box: opens the system's file chooser (several files, any
// kind) and adds what is chosen. One hidden input per page is enough.
function attPick(box) {
  if (typeof document === 'undefined' || !document.createElement) return;
  let input = document.getElementById('att-pick-any');
  if (!input) {
    input = document.createElement('input');
    input.type = 'file'; input.multiple = true; input.id = 'att-pick-any'; input.hidden = true;
    input.setAttribute('aria-hidden', 'true'); input.tabIndex = -1;
    document.body.appendChild(input);
  }
  input.onchange = () => {
    const files = Array.from(input.files || []);
    input.value = '';
    if (files.length && input._box) input._box.add(files, false);
  };
  input._box = box;
  input.click();
}
// ---- Files pasted, dropped or picked into a chat box: end -------------------

// File links of the Ensemble pages: the one place a link to a file is made,
// and where the hub is asked whether the files a page links to are there.
// index.html, session.html and fileview.html load it; every /fileview?path=
// link they draw comes from FileLinks.href, so the hub's one resolver
// (file_refs.py: absolute path, the room's folders, the project home, its
// Documents, its code folder, the task folders of the project, then the file
// by its name) answers every one of them the same way.
//
// FileLinks.watch() (once per page) marks every a.file-link the page draws,
// whatever draws it (a balloon, a card, a comment, a file's preview): a
// MutationObserver runs before the browser paints, so a redrawn link that was
// missing is drawn dimmed straight away. FileLinks.scan(root) is the same for
// one subtree, by hand. Each link: what the
// hub said before is painted at once (no flicker on a redraw), what it has
// not been asked yet goes into one batched GET /api/files/check, a single
// request in flight at a time. A path that names nothing is a quiet chip,
// "not written yet", still a link: the file view says what is (not) there. A
// soft link (a page's file-soft: a form linked only since #433) instead reads
// as plain text until the hub says its place is there (file-found).
// FileLinks.recheck(), on the page's own refresh, asks again about the ones
// that were missing (at most every RECHECK_MS), so a file a task writes later
// turns into a normal link by itself. A recheck asks with "tail": false: the
// hub only looks where the path is written and walks no folder for a file by
// its name, so a page left open costs a few stat calls, not a walk of every
// folder each RECHECK_MS. A hub older than /api/files/check
// answers 404: then nothing is marked and every link stays as it was.
//
// A link drawn from a path written bare in running text (data-bare, the
// pages' linkify) shows the file's readable name instead (issue 79 step 4):
// the same request asks for it ("names": true) and the hub answers a folder's
// or a document's heading, title or cleaned name, or null for code, config,
// a checkout or a missing file, which keep the path as written. The path the
// link opens is its title; the words it was drawn with are data-written. A
// link with a line, or with children (a code span), keeps its words, and so
// does a path inside a document the file view shows (data-keep-paths). Names
// are kept for the page's life: a heading edited later shows after a reload.
const FileLinks = (() => {
  // ?path=&line=&room=&roomName=&cwd=&thread=&threadName=, in that order (tests
  // compare hrefs). thread: the PO chat's thread the link is in (#414), where
  // the file view sends its comments.
  function href(path, o) {
    o = o || {};
    const q = (k, v) => (v ? '&' + k + '=' + encodeURIComponent(v) : '');
    return '/fileview?path=' + encodeURIComponent(String(path || '').trim()) + (o.line ? '&line=' + o.line : '')
      + q('room', o.room) + q('roomName', o.roomName) + q('cwd', o.cwd)
      + q('thread', o.thread) + q('threadName', o.threadName);
  }
  const SEP = '\u0001', BATCH = 80, RECHECK_MS = 10000;
  const MISSING_TITLE = 'This file does not exist yet';
  const DRAG_TIP = 'Drag out of Ensemble';
  const state = new Map();   // path SEP room SEP cwd -> true (there) | false (not there) | null (not known: the search was cut short)
  const fixes = new Map();   // the same keys -> the full path the link opens instead (#450)
  const names = new Map();   // the same keys -> the readable name a bare link shows, or null
  const queue = new Map();   // the same keys, waiting for the next request -> true: a first ask
                             // (the hub may search by name), false: a recheck (it does not)
  const asking = new Set();  // keys in the request on its way
  const failed = new Map();  // keys a request did not answer, as queued: asked again by the next recheck
  let busy = false, off = false, lastRecheck = 0;
  function keyOf(a) {
    const h = a.getAttribute('href') || '';
    if (!h.startsWith('/fileview?')) return '';
    const q = new URLSearchParams(h.slice('/fileview?'.length));
    const p = q.get('path') || '';
    return p ? [p, q.get('room') || '', q.get('cwd') || ''].join(SEP) : '';
  }
  // A link whose file is under another path (the hub's "fix", #450): its
  // href names that file, its words stay as written. The new key is known to
  // be there, so it is never asked again.
  function retarget(a, fix) {
    const h = a.getAttribute('href') || '', q = new URLSearchParams(h.slice('/fileview?'.length)), was = keyOf(a);
    a.setAttribute('href', href(fix, { line: q.get('line'), room: q.get('room'), roomName: q.get('roomName'),
      cwd: q.get('cwd'), thread: q.get('thread'), threadName: q.get('threadName') }));
    a.dataset.fixedFrom = q.get('path') || '';
    if (!a.getAttribute('title')) a.title = fix;
    const k = keyOf(a);
    if (k) state.set(k, true);
    // its readable name came with the answer for the path as written
    if (k && !names.has(k)) names.set(k, names.get(was) ?? null);
  }
  // A bare link to a file that is there shows its readable name, once the hub has given one.
  function nameOf(a) {
    if (!a.dataset || !a.dataset.bare || a.children.length || !a.parentNode) return;
    // a document shown in the file view keeps its paths as written: only chat is named
    if (a.closest && a.closest('[data-keep-paths]')) return;
    const h = a.getAttribute('href') || '', q = new URLSearchParams(h.slice('/fileview?'.length));
    if (q.get('line')) return;
    const k = keyOf(a), nm = names.get(k);
    if (state.get(k) !== true || typeof nm !== 'string' || !nm) return;
    if (a.dataset.alts) {
      // settle may still move it to a longer reading: named once every reading is answered
      let alts;
      try { alts = JSON.parse(a.dataset.alts); } catch (e) { alts = []; }
      if (Array.isArray(alts) && alts.some(x => Array.isArray(x) && typeof x[0] === 'string' && x[0] && !state.has(keyAt(a, x[0])))) return;
    }
    if (a.dataset.written == null) a.dataset.written = a.textContent;
    if (a.textContent !== nm) a.textContent = nm;
    // the path it opens, before static/filedrag.js's tip when that is on it already
    const cur = a.getAttribute('title') || '', i = cur.indexOf(DRAG_TIP);
    const tip = i < 0 ? '' : (i >= 3 && cur.slice(i - 3, i) === ' \u00b7 ' ? cur.slice(i - 3) : ' \u00b7 ' + cur.slice(i));
    a.title = (q.get('path') || '') + tip;
  }
  function paint(a, there) {
    // A soft link (#433) is a link once the hub has the place and plain text
    // until then (the pages' CSS): never the "not written yet" chip.
    const fix = there === true ? fixes.get(keyOf(a)) : '';
    if (fix) retarget(a, fix);
    if (a.classList.contains('file-soft')) {
      a.classList.toggle('file-found', there === true);
      if (there === true) a.removeAttribute('tabindex'); else a.setAttribute('tabindex', '-1');
      if (there === true) nameOf(a);
      return;
    }
    const was = a.classList.contains('file-missing');
    if (there === false && !was) {
      a.classList.add('file-missing');
      a.dataset.titleWas = a.getAttribute('title') || '';
      a.title = MISSING_TITLE;
    } else if (there !== false && was) {
      a.classList.remove('file-missing');
      if (a.dataset.titleWas) a.title = a.dataset.titleWas; else a.removeAttribute('title');
      delete a.dataset.titleWas;
    }
    if (there === true) nameOf(a);
  }
  // A link with other readings (data-alts: [path, characters it takes from
  // the text before the link, where it ends in the link's text] each): a
  // folder whose last name has spaces, drawn with the words after it
  // ("Documents/#430 Plans are ready"), and a relative path or a bare name
  // that may start at a word before it ("My Folder/notes/", "#433 Clickable
  // links.md"). All its readings are asked in one go; the longest one the hub
  // has becomes the link, the words around it text. While none is there the
  // link stays as drawn (and a recheck may still find one written later).
  function keyAt(a, path) {
    const k = keyOf(a);
    return k ? [path].concat(k.split(SEP).slice(1)).join(SEP) : '';
  }
  function settle(a) {
    let alts;
    try { alts = JSON.parse(a.dataset.alts); } catch (e) { alts = null; }
    if (!Array.isArray(alts) || !alts.length || a.children.length || !a.parentNode) return;
    // a picture's link sits under its thumbnail, in the page's .path-img
    const wrap = a.parentNode.classList && a.parentNode.classList.contains('path-img') ? a.parentNode : null;
    const text = a.dataset.written != null ? a.dataset.written : (a.textContent || ''), own = keyOf(a);
    const all = alts.filter(x => Array.isArray(x) && typeof x[0] === 'string' && x[0] && x[1] >= 0 && x[2] > 0 && x[2] <= text.length)
      .map(([p, left, end]) => ({ p, left, end, k: keyAt(a, p) })).concat([{ p: null, left: 0, end: text.length, k: own }])
      .sort((x, y) => (y.left + y.end) - (x.left + x.end));
    for (const x of all) if (x.k && !state.has(x.k) && !asking.has(x.k) && !queue.has(x.k)) queue.set(x.k, true);
    for (const x of all) {
      const there = state.get(x.k);
      if (there === undefined) return;          // asked: settled when the answer comes
      if (there === false || there === null) continue;
      if (x.p == null) return;                  // the link as drawn
      const prev = (wrap || a).previousSibling;
      if (x.left && !(prev && prev.nodeType === 3 && prev.data.length >= x.left)) continue;
      const h = a.getAttribute('href') || '', q = new URLSearchParams(h.slice('/fileview?'.length));
      const b = a.cloneNode(false);
      b.setAttribute('href', href(x.p, { line: q.get('line'), room: q.get('room'), roomName: q.get('roomName'),
        cwd: q.get('cwd'), thread: q.get('thread'), threadName: q.get('threadName') }));
      delete b.dataset.alts;
      delete b.dataset.written;
      b.removeAttribute('title');
      b.textContent = (x.left ? prev.data.slice(prev.data.length - x.left) : '') + text.slice(0, x.end);
      if (x.left) prev.data = prev.data.slice(0, prev.data.length - x.left);
      a.parentNode.insertBefore(b, a);
      if (x.end < text.length) {
        const rest = document.createTextNode(text.slice(x.end));
        if (wrap) wrap.parentNode.insertBefore(rest, wrap.nextSibling); else a.parentNode.insertBefore(rest, a);
      }
      a.parentNode.removeChild(a);
      if (wrap) thumbOf(wrap, b);
      paint(b, true);
      return;
    }
  }
  // The thumbnail over a picture's link shows the picture the link now names.
  function thumbOf(wrap, b) {
    const u = (b.getAttribute('href') || '').replace(/^\/fileview\?/, '/api/file?'), name = b.textContent.split(/[\\\/]/).pop();
    let t = wrap.querySelector('a.att-thumb');
    if (!t) {
      t = document.createElement('a');
      t.className = 'att-thumb'; t.target = '_blank'; t.rel = 'noopener';
      const img = document.createElement('img');
      img.loading = 'lazy';
      img.setAttribute('onerror', 'pathThumbGone(this)');
      t.appendChild(img);
      wrap.insertBefore(t, b);
    }
    t.setAttribute('href', u); t.title = name;
    const img = t.querySelector('img');
    if (img) { img.alt = name; img.setAttribute('src', u); }
  }
  function links(root) {
    return root && root.querySelectorAll ? root.querySelectorAll('a.file-link') : [];
  }
  // One link: painted from what the hub said, or queued to be asked. true when queued.
  function mark(a) {
    const k = keyOf(a);
    if (!k) return false;
    if (a.dataset.alts) {
      settle(a);
      if (!a.parentNode) return queue.size > 0;  // settled into another reading
    }
    if (state.has(k)) { paint(a, state.get(k)); return queue.size > 0; }
    if (asking.has(k)) return queue.size > 0;
    queue.set(k, true);
    return true;
  }
  function scan(root) {
    if (off) return;
    for (const a of links(root)) mark(a);
    flush();
  }
  function recheck() {
    if (off || busy) return;
    const now = Date.now();
    if (now - lastRecheck < RECHECK_MS) return;
    lastRecheck = now;
    for (const [k, there] of state) if (there === false && !queue.has(k)) queue.set(k, false);
    for (const [k, tail] of failed) if (!queue.has(k) || tail) queue.set(k, tail);
    failed.clear();
    flush();
  }
  async function flush() {
    if (busy || off || !queue.size || typeof fetch !== 'function') return;
    busy = true;
    // one kind per request: first asks, or rechecks, whichever is first in the queue
    const tail = queue.values().next().value;
    const keys = [...queue].filter(([, t]) => t === tail).slice(0, BATCH).map(([k]) => k);
    keys.forEach(k => { queue.delete(k); asking.add(k); });
    const ctx = [], at = new Map();
    const items = keys.map(k => {
      const [p, room, cwd] = k.split(SEP), c = room + SEP + cwd;
      if (!at.has(c)) at.set(c, ctx.push([room, cwd]) - 1);
      return [p, at.get(c)];
    });
    let again = false;
    try {
      const q = tail ? { ctx, items, names: true } : { ctx, items, tail: false, names: true };
      const r = await fetch('/api/files/check?q=' + encodeURIComponent(JSON.stringify(q)), { cache: 'no-store' });
      if (r.status === 404) { off = true; return; }
      if (!r.ok) { keys.forEach(k => failed.set(k, tail)); return; }
      const got = (await r.json()) || {}, there = got.there || [], fix = got.fix || [];
      const nms = Array.isArray(got.names) ? got.names : [];
      const changed = new Set();
      keys.forEach((k, i) => {
        // null: the hub's search was cut short (#450 review 2): not known missing, left as drawn
        if (typeof there[i] !== 'boolean' && there[i] !== null) return;
        if (there[i] && typeof fix[i] === 'string' && fix[i]) { fixes.set(k, fix[i]); changed.add(k); }
        const nm = there[i] && typeof nms[i] === 'string' ? nms[i] : null;
        if (state.get(k) !== there[i] || (names.get(k) ?? null) !== nm) changed.add(k);
        state.set(k, there[i]);
        names.set(k, nm);
      });
      if (changed.size && typeof document !== 'undefined') {
        for (const a of links(document)) { const k = keyOf(a); if (changed.has(k)) paint(a, state.get(k)); }
        for (const a of document.querySelectorAll('a.file-link[data-alts]')) { settle(a); if (a.parentNode) nameOf(a); }
      }
      again = queue.size > 0;
    } catch (e) {
      keys.forEach(k => failed.set(k, tail));   // the hub is away: asked again by the next recheck
    } finally {
      keys.forEach(k => asking.delete(k));
      busy = false;
    }
    if (again) flush();
  }
  let watching = false;
  function watch() {
    if (watching || typeof MutationObserver !== 'function' || typeof document === 'undefined') return;
    if (!document.body) { document.addEventListener('DOMContentLoaded', watch, { once: true }); return; }
    watching = true;
    new MutationObserver(recs => {
      if (off) return;
      for (const r of recs) for (const n of r.addedNodes) {
        if (n.nodeType !== 1) continue;
        if (n.matches('a.file-link')) mark(n);
        if (n.firstElementChild) for (const a of links(n)) mark(a);
      }
      if (queue.size) flush();
    }).observe(document.body, { childList: true, subtree: true });
    scan(document.body);
  }
  // What the hub said about one link, for a page that draws links itself:
  // true, false, or undefined when it has not been asked yet.
  const known = a => state.get(keyOf(a));
  return { href, watch, scan, recheck, known, MISSING_TITLE, _state: state };
})();

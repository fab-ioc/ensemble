/* The hub's live line (P547 step 3, #488; docs/changes.md).

   The hub says what changed (/api/events), and the page fetches only that.
   This file is both halves:

   - in a page it is window.HubLine. HubLine.list() takes a list's fetch, the
     kinds of change it shows and how often it was asked for before; while the
     line is up it is fetched when one of its kinds changed (never more often
     than before), and while the line is down at the old pace.
   - in a SharedWorker (the same file) it holds the one EventSource for every
     tab of the browser. It lives as long as any tab does, so no tab has to
     take the line over from another. It also works over plain http, where
     navigator.locks does not.

   A browser without SharedWorker (Android's Chrome, Safari before 16) has a
   line for each tab, open only while the tab is shown: a browser allows about
   six connections to one hub. */
(() => {
  const LOST_MS = 25000;                    // the hub says something every 15 s
  const RETRY_MS = 3000, RETRY_MAX_MS = 30000;

  // The one connection. tell(m) hears {up: true, from, rev, reset, changes}
  // for each message (what changed after `from`) and {up: false} when it is
  // lost; it reconnects by itself, from the last revision it read.
  function makeLine(tell) {
    const L = { up: false, rev: 0 };
    let es = null, heard = 0, watch = 0, timer = 0, delay = RETRY_MS;
    function drop() {
      if (es) { es.onmessage = es.onerror = null; es.close(); es = null; }
      clearInterval(watch); clearTimeout(timer);
      watch = timer = 0;
      L.up = false;
    }
    function lost() {
      drop();
      tell({ up: false });
      timer = setTimeout(open, delay);
      delay = Math.min(RETRY_MAX_MS, delay * 2);
    }
    const look = () => { if (es && Date.now() - heard > LOST_MS) lost(); };
    function open() {
      drop();
      heard = Date.now();
      try { es = new EventSource('/api/events' + (L.rev ? '?since=' + L.rev : '')); }
      catch (e) { lost(); return; }
      es.onmessage = ev => {
        let d = null;
        try { d = JSON.parse(ev.data); } catch (e) {}
        if (!d || !d.rev) return;
        heard = Date.now();
        delay = RETRY_MS;
        L.up = true;
        const from = L.rev || d.rev;
        L.rev = d.rev;
        tell({ up: true, from, rev: d.rev, reset: !!d.reset, changes: d.changes || [] });
      };
      es.onerror = lost;
      watch = setInterval(look, 5000);
    }
    // Open it, or look at once whether it still lives (a computer that slept).
    L.open = since => {
      if (!L.rev) L.rev = since || 0;
      look();
      if (!es) { delay = RETRY_MS; open(); }
    };
    L.close = drop;
    return L;
  }

  // ---- The worker's half ----------------------------------------------------
  if (typeof document === 'undefined') {
    const ports = new Set();
    const line = makeLine(m => { for (const p of ports) p.postMessage(m); });
    self.onconnect = ev => {
      const p = ev.ports[0];
      p.onmessage = e => {
        const m = e.data || {};
        if (m.bye) { ports.delete(p); return; }
        ports.add(p);
        if (typeof EventSource === 'undefined') { p.postMessage({ none: true }); return; }
        line.open(m.rev);
        p.postMessage(line.up ? { up: true, from: line.rev, rev: line.rev, reset: false, changes: [] } : { up: false });
      };
    };
    return;
  }

  // ---- The page's half ------------------------------------------------------
  const SRC = document.currentScript && document.currentScript.src;
  const ANSWER_MS = 5000;                   // a worker that says nothing this long is gone
  const QUIET_MS = 40000;                   // nothing heard this long: ask the worker
  const TURN_MS = 3000;                     // a heavy list being read holds up the others this long at most
  const HIDDEN_MS = 60000;                  // a hidden tab's pace, for the lists that ask in one (#485)
  const S = { live: false, rev: 0, via: '' };
  const lists = [], readers = new Set();
  let port = null, own = null, heardAt = 0, askedAt = 0;

  function hear(m) {
    heardAt = Date.now(); askedAt = 0;
    if (m.none) { goOwn(); return; }
    if (!m.up) { S.live = false; pump(); return; }
    // Not the next piece of what this page knows (its first message, a gap,
    // another hub): anything may have changed.
    const all = !S.rev || m.reset || m.from > S.rev || m.rev < S.rev;
    S.live = true;
    S.rev = m.rev;
    if (all || m.changes.length) {
      for (const l of lists) {
        if (all) l.dirty = 2;
        else for (const c of m.changes) {
          if (!l.kinds.includes(c.kind)) continue;
          l.dirty = Math.max(l.dirty, l.slow && l.slow[c.kind] ? 1 : 2);
        }
      }
      for (const f of readers) { try { f({ all, changes: m.changes }); } catch (e) { console.error(e); } }
    }
    pump();
  }

  function goOwn() {
    if (own) return;
    if (port) { try { port.postMessage({ bye: true }); port.close(); } catch (e) {} port = null; }
    S.via = 'tab';
    S.live = false;
    own = makeLine(hear);
    if (!document.hidden && typeof EventSource !== 'undefined') own.open(S.rev);
  }
  // Say hello, or ask whether the worker and its line are still there.
  function ask() {
    if (own) { if (!document.hidden && typeof EventSource !== 'undefined') own.open(S.rev); return; }
    if (!port) return;
    askedAt = askedAt || Date.now();
    port.postMessage({ rev: S.rev });
  }
  function connect() {
    if (typeof SharedWorker === 'undefined' || !SRC) { goOwn(); return; }
    try {
      const w = new SharedWorker(SRC, 'hub-line');
      w.onerror = goOwn;
      port = w.port;
      port.onmessage = ev => hear(ev.data || {});
      S.via = 'worker';
      ask();
    } catch (e) { goOwn(); }
  }

  // A list's turn. dirty: 2 changed, 1 changed in a way that can wait (slow).
  function due(l, now) {
    const age = now - l.at;
    const busy = !!l.busy && !!l.busy();
    if (document.hidden) return !!l.hidden && !!l.hidden() && age >= Math.max(l.every, HIDDEN_MS)
      && (!S.live || l.dirty > 0 || busy);
    if (!S.live) return age >= l.every;
    if (l.dirty === 2) return age >= l.every;
    if (l.dirty === 1) return age >= Math.max(...Object.values(l.slow));
    return age >= (typeof l.check === 'function' ? l.check() : l.check) || (busy && age >= l.every);
  }
  async function run(l) {
    const had = l.dirty;
    l.running = true; l.dirty = 0; l.at = Date.now();
    let ok;
    try { ok = await l.fetch(S.live ? S.rev : 0); } catch (e) { ok = false; }
    l.running = false;
    if (ok === false) l.dirty = Math.max(l.dirty, had || 2);     // not read: still to be read
    else if (S.live) pump();                // the next one's turn
  }
  // One change is news for several lists, and the hub works each out anew: the
  // heavy ones asked for together slow each other down (and the chat's own
  // requests). So while the line is up those are read one after another; one
  // that takes longer than TURN_MS holds up no other. The turn goes to the one
  // read longest ago: in a fixed order a slow first list, due again by the time
  // the next is through, would keep the last ones waiting for as long as it lasts.
  function pump() {
    const now = Date.now();
    const taken = () => S.live && lists.some(l => l.heavy && l.running && now - l.at < TURN_MS);
    for (const l of [...lists].sort((a, b) => a.at - b.at)) if (!l.running && !(l.heavy && taken()) && due(l, now)) run(l);
  }

  window.HubLine = {
    get live() { return S.live; },
    get rev() { return S.rev; },
    get via() { return S.via; },            // 'worker', or 'tab': a line of its own
    /* o.fetch(rev): reads and shows the list; false (or a promise of it) when
         it was not read, and it is then tried again. rev goes along as &rev=.
       o.kinds: the kinds of change it shows.
       o.every: ms between two readings while the line is down, and the least
         between two while it is up.
       o.check: ms (or a function giving them) after which it is read though
         nothing was said, for what the hub does not count.
       o.slow: {kind: ms}: a change of this kind alone can wait that long.
       o.heavy: the hub works long on it: one such list is read at a time.
       o.busy(): true while it must be asked at the old pace all the same.
       o.hidden(): true to be read in a hidden tab too, once a minute. */
    list(o) { const l = { dirty: 0, running: false, at: Date.now(), ...o }; if (S.live) l.dirty = 2; lists.push(l); return l; },
    on(f) { readers.add(f); return () => readers.delete(f); },
  };

  connect();
  setInterval(() => {
    const now = Date.now();
    if (!own && askedAt && now - askedAt > ANSWER_MS) goOwn();
    else if (!own && !askedAt && now - heardAt > QUIET_MS) ask();
    pump();
  }, 500);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { if (own) { own.close(); S.live = false; } return; }
    if (!own) askedAt = 0;                  // a sleep is no silence of the worker's
    ask();
    pump();
  });
  window.addEventListener('hub:online', ask);
  window.addEventListener('pagehide', () => { if (port) port.postMessage({ bye: true }); else if (own) { own.close(); S.live = false; } });
  window.addEventListener('pageshow', ev => { if (ev.persisted) { askedAt = 0; ask(); } });
})();

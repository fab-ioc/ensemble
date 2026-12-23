// The pieces of a recording, from the recorder to the hub (docs/captures.md).
// Each is written to this browser's own store first and leaves it only once the
// hub has it, so a lost connection, a hub restart or a crashed window loses
// nothing that was recorded. One is sent at a time, in order.
//
//   const s = await CaptureSend.open(id, pieceMax, onchange);
//   s.add(blob, seconds)     a piece as the recorder made it, and the length so far
//   s.kick()                 try now, if its time has come (called every second)
//   s.finish(seconds)        no more pieces: send the rest, then finish; resolves
//                            to the finished capture, or null when it is gone
//   s.view()                 {made, sent, waiting, dropped, bytes, bytesSent, state, message, closed, unsafe}
//   CaptureSend.resume()     sends what an earlier window left behind; resolves to a
//                            list of {id, done}, done: a promise of {capture, dropped},
//                            or null: its pieces could not be read just now
//   CaptureSend.held(id)     true while a window of this browser records or sends it
//
// state: 'ok', 'offline' (the hub does not answer), 'refused' (it answers, but
// cannot take a piece now: message says why), 'store' (this browser cannot read
// what it kept), 'gone' (the capture was deleted).
// closed: it was finished from elsewhere, so no piece can be added any more.
// dropped: the pieces that the hub did not take for good. unsafe: the store
// failed, so what waits is only in this window.
(function () {
  'use strict';
  const DB = 'ensemble-captures';
  // What waits is also kept in memory, up to this, so the store is not read
  // back for every piece. Without a store all of it stays in memory.
  const MEMORY = 16 * 1024 * 1024;
  const ASK_S = 60;
  const lockName = id => 'ensemble-capture-' + id;

  // ---- the store: the pieces by [capture, number], and one note per capture ----
  let opened = null;
  function db() {
    return opened || (opened = new Promise((ok, no) => {
      const r = indexedDB.open(DB, 1);
      r.onupgradeneeded = () => {
        r.result.createObjectStore('pieces', { keyPath: ['id', 'n'] });
        r.result.createObjectStore('notes', { keyPath: 'id' });
      };
      r.onsuccess = () => { r.result.onclose = () => { opened = null; }; ok(r.result); };
      r.onerror = () => { opened = null; no(r.error); };
    }));
  }
  async function tx(stores, mode, work) {
    const d = await db();
    return new Promise((ok, no) => {
      const t = d.transaction(stores, mode);
      const r = work(t);
      t.oncomplete = () => ok(r && r.result);
      t.onerror = t.onabort = () => no(t.error || new Error('not stored'));
    });
  }
  const mine = id => IDBKeyRange.bound([id, 0], [id, Infinity]);
  const store = {
    put: (id, n, data, note) => tx(['pieces', 'notes'], 'readwrite', t => {
      t.objectStore('pieces').put({ id, n, data });
      t.objectStore('notes').put(note);
    }),
    note: note => tx(['notes'], 'readwrite', t => { t.objectStore('notes').put(note); }),
    get: (id, n) => tx(['pieces'], 'readonly', t => t.objectStore('pieces').get([id, n])),
    drop: (id, n) => tx(['pieces'], 'readwrite', t => { t.objectStore('pieces').delete([id, n]); }),
    numbers: id => tx(['pieces'], 'readonly', t => t.objectStore('pieces').getAllKeys(mine(id))),
    notes: () => tx(['notes'], 'readonly', t => t.objectStore('notes').getAll()),
    forget: id => tx(['pieces', 'notes'], 'readwrite', t => {
      t.objectStore('pieces').delete(mine(id));
      t.objectStore('notes').delete(id);
    }),
  };

  // ---- one request; {status, body}, status 0 when the hub did not answer ----
  async function ask(url, body, json) {
    for (let again = 0; ; again++) {
      const stop = new AbortController();
      const t = setTimeout(() => stop.abort(), ASK_S * 1000);
      let status = 0, answer = null;
      try {
        const r = await fetch(url, { method: 'POST', signal: stop.signal, body: json ? JSON.stringify(body) : body,
                                     headers: { 'Content-Type': json ? 'application/json' : 'application/octet-stream' } });
        status = r.status;
        answer = await r.json();
      } catch (e) {
        if (status < 400) status = 0;       // cut off in the answer: ask again, a repeat changes nothing
      } finally { clearTimeout(t); }
      // A hub that restarted has a new page key; this page must not reload to get it.
      if (status === 403 && !again && window.pageKeyRefresh) { await window.pageKeyRefresh(); continue; }
      return { status, body: answer || {} };
    }
  }
  const missing = (r, code) => r.status === 404 && r.body.error === (code || 'no_such_capture');

  function sender(id, pieceMax, onchange, queue, note) {
    // queue: [{n, size, data?}], the pieces the hub does not have yet.
    let held = 0, busy = false, wait = 0, notBefore = 0, ending = null;
    const v = { id, made: note.made, sent: note.made - queue.length, waiting: queue.length, dropped: 0, bytes: 0, bytesSent: 0,
                state: 'ok', message: '', closed: false, unsafe: false };
    const tell = () => { v.waiting = queue.length; onchange && onchange(v); };
    function later(state, message) {
      v.state = state;
      v.message = message || '';
      wait = Math.min(10, wait ? wait * 2 : 1);
      notBefore = Date.now() + wait * 1000;
      setTimeout(kick, wait * 1000 + 20);
      tell();
    }
    function gone() {
      v.state = 'gone';
      queue.length = 0;
      store.forget(id).catch(() => {});
      tell();
      if (ending) ending(null);
    }
    async function one(p) {
      if (v.closed) { v.dropped++; return true; }
      let data = p.data;
      if (!data) {
        // An error passes, or not: the piece is there, so it is never skipped for that.
        try { const row = await store.get(id, p.n); data = row && row.data; } catch (e) { later('store'); return false; }
      }
      // Only if this browser's store lost it: the finish then says it is missing.
      if (!data) return true;
      const r = await ask(`/api/captures/piece?id=${encodeURIComponent(id)}&n=${p.n}`, data);
      if (missing(r)) { gone(); return false; }
      if (r.status === 409) {                  // never taken: finished from elsewhere, or another piece has its number
        if (r.body.error === 'finished') v.closed = true;
        v.dropped++;
        return true;                           // it stays in the store until the end is told
      }
      if (r.status !== 200) {
        later(r.status && r.status < 500 || r.status === 507 ? 'refused' : 'offline', r.body.message);
        return false;
      }
      v.sent++;
      v.bytesSent += p.size;
      if (p.stored) store.drop(id, p.n).catch(() => {});
      return true;
    }
    async function end() {
      const body = { id, pieces: note.made, length: note.length, partial: !!note.partial };
      const r = await ask('/api/captures/finish', body, true);
      if (missing(r)) { gone(); return; }
      if (r.status === 409 && r.body.error === 'pieces_missing' && !note.partial) {
        // All that is left here was sent: what is missing is nowhere any more.
        note.partial = true;
        return end();
      }
      // Refused for good (nothing arrived, no beginning, a count that is wrong):
      // the panel still has the capture, with Finish and Delete.
      const over = r.status === 409 || r.status === 400;
      if (r.status !== 200 && !over) {
        later(r.status && r.status < 500 || r.status === 507 ? 'refused' : 'offline', r.body.message);
        return;
      }
      store.forget(id).catch(() => {});
      v.state = 'ok';
      v.message = over ? r.body.message : '';
      tell();
      ending(over ? null : r.body.capture);
      ending = () => {};
      note.over = true;
    }
    async function kick() {
      if (busy || note.over || v.state === 'gone' || Date.now() < notBefore) return;
      busy = true;
      try {
        while (queue.length) {
          const p = queue[0];
          if (!await one(p)) return;
          queue.shift();
          if (p.data) held -= p.size;
          v.state = 'ok';
          v.message = '';
          wait = 0;
          tell();
        }
        if (ending) await end();
      } finally { busy = false; }
      // One that came in just as the loop ended.
      if (queue.length && Date.now() >= notBefore) kick();
    }
    let adding = Promise.resolve();
    function add(blob, seconds) {
      adding = adding.then(async () => {
        let all = null;
        for (let tries = 0; !all && tries < 3; tries++) {
          try { all = await blob.arrayBuffer(); } catch (e) { await new Promise(ok => setTimeout(ok, 100)); }
        }
        // One bad second must not cost the rest: its number is used up, so the finish counts it as lost.
        if (!all) { v.made = ++note.made; note.length = seconds; return; }
        for (let at = 0; at < all.byteLength; at += pieceMax) {
          const data = all.byteLength <= pieceMax ? all : all.slice(at, at + pieceMax);
          const p = { n: note.made, size: data.byteLength, data, stored: false };
          note.made++;
          note.length = seconds;
          if (!v.unsafe) {
            try { await store.put(id, p.n, data, { ...note }); p.stored = true; } catch (e) { v.unsafe = true; }
          }
          // A copy stays in memory only while little waits.
          if (p.stored && held + p.size > MEMORY) p.data = null; else held += p.size;
          v.made = note.made;
          v.bytes += p.size;
          queue.push(p);
        }
        tell();
        kick();
      }).catch(() => {});
      return adding;
    }
    async function finish(seconds) {
      await adding;
      if (seconds != null) note.length = seconds;
      note.ended = true;
      if (v.state === 'gone') return null;
      if (!v.unsafe) store.note({ ...note }).catch(() => {});
      return new Promise(ok => { ending = ok; notBefore = 0; kick(); });
    }
    return { id, add, finish, view: () => v, kick: () => { kick(); },
             now: () => { notBefore = 0; kick(); } };
  }

  // Held for as long as the window lives, so no other one takes its pieces
  // for an earlier window's.
  function hold(id) {
    if (!navigator.locks) return Promise.resolve();
    return new Promise(ok => {
      navigator.locks.request(lockName(id), () => { ok(); return new Promise(() => {}); }).catch(ok);
    });
  }
  async function open(id, pieceMax, onchange) {
    await hold(id);
    return sender(id, pieceMax, onchange, [], { id, made: 0, length: 0 });
  }
  // Every recording an earlier window left unsent. Each is
  // finished with what is here: its window is gone, so no more will come.
  async function resume() {
    if (!navigator.locks || !window.indexedDB) return [];
    const notes = await store.notes();
    const rest = [];
    await Promise.all(notes.map(note => new Promise(ok => {
      navigator.locks.request(lockName(note.id), { ifAvailable: true }, async lock => {
        if (!lock) { ok(); return; }
        let keys;
        try { keys = await store.numbers(note.id); } catch (e) { rest.push({ id: note.id, done: null }); ok(); return; }      // unread is not empty: next time
        const s = sender(note.id, 0, null, keys.map(k => ({ n: k[1], size: 0, stored: true })), note);
        const done = s.finish(null).then(capture => ({ capture, dropped: s.view().dropped }));
        rest.push({ id: note.id, done });
        ok();
        await done;
      }).catch(ok);
    })));
    return rest;
  }
  async function held(id) {
    if (!navigator.locks) return false;
    return (await navigator.locks.query()).held.some(l => l.name === lockName(id));
  }
  window.CaptureSend = { open, resume, held, ask };
})();

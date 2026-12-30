/* Tidy up an initiative (#539): the button, the lines and the archive in the
   Documents tree, and the dialog with the proposal. The hub does the work
   (tidy_hub.py, /api/tidy...); nothing changes before Approve.

   index.html draws the tree and calls window.tidyDocs from there. This file
   uses the page's own api, esc, toast, mdToHtml, fileHref, showConfirmDialog. */
(() => {
  const ST = new Map();          // project id -> what /api/tidy last said
  const ARCH = new Map();        // project id -> the archive as shown {open, q, rows, more, node, key}
  const D = { el: null, pid: '', st: null, p: null, tab: 'doc', open: new Set(), rel: '', one: false, docs: new Map(),
    asking: '', said: '', words: {}, more: new Set(), mine: 0, busy: false, err: '', key: '' };
  let timer = 0;
  const h = s => esc(String(s ?? '')).replace(/'/g, '&#39;');
  const num = n => (n || 0).toLocaleString('en-US');
  const plural = (n, one, many) => `${num(n)} ${n === 1 ? one : many || one + 's'}`;
  const nameOf = pid => (projectById(pid) || {}).name || '';
  const pidOf = v => (wsDocsProject(v) || {}).id || '';
  const day = t => t ? new Date(t * 1000).toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }) : '';
  const btn = (act, words, data, cls) => `<button type="button" class="td-btn${cls ? ' ' + cls : ''}" data-td="${act}"${
    Object.entries(data || {}).map(([k, x]) => ` data-${k}="${h(x)}"`).join('')}>${words}</button>`;

  // ---- the hub ----
  const get = (what, pid, more) => api(`/api/tidy${what}?project=${encodeURIComponent(pid)}${more || ''}`);
  const post = (what, pid, body) => api('/api/tidy/' + what, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ projectId: pid, ...body }) });
  function why(e) {
    const m = /^\d+ (\{.*\})$/s.exec(String((e && e.message) || e));
    if (m) { try { return JSON.parse(m[1]).message || m[1]; } catch (x) { /* not ours */ } }
    return String((e && e.message) || e);
  }
  function took(pid, st) {
    const was = ST.get(pid);
    ST.set(pid, st);
    if (st.running) again();
    if (was && was.running && !st.running) WS_VIEWS.forEach(v => { if (pidOf(v) === pid) wsDocsLoad(v, true); });
    WS_VIEWS.forEach(v => { if (pidOf(v) === pid) wsPaintTree(v); });
    if (D.pid === pid && D.el && D.el.open) seen(st);
  }
  async function load(pid) { took(pid, await get('', pid)); }
  // Each second while something runs that somebody can see.
  function again() {
    if (timer) return;
    timer = setTimeout(async () => {
      timer = 0;
      const on = [...ST].filter(([pid, s]) => s.running && ((D.pid === pid && D.el && D.el.open)
        || [...WS_VIEWS.values()].some(v => pidOf(v) === pid && wsOnScreen(v)))).map(([pid]) => pid);
      for (const pid of on) { try { await load(pid); } catch (e) { again(); } }
    }, 1000);
  }
  async function act(what, pid, body) {
    try { took(pid, await post(what, pid, body)); return true; }
    catch (e) { toast(why(e), 6000, 'err'); return false; }
  }

  // ---- in the Documents tree ----
  const RUNS = { prepare: 'Preparing a tidy-up…', answers: 'Writing an answer into the documentation…',
    approve: 'Putting the documents away…', undo: 'Putting everything back…', empty: 'Emptying the archive…' };
  function button(v) {
    return pidOf(v) ? `<button type="button" class="td-btn td-in" data-td="open">Tidy up…</button>` : '';
  }
  function note(v) {
    const s = ST.get(pidOf(v));
    if (!s) return '';
    const line = (words, acts, bad) => `<div class="td-note${bad ? ' bad' : ''}" role="status"><span>${words}</span>${acts || ''}</div>`;
    const now = Date.now() / 1000;
    if (s.running) return line(RUNS[s.running] || 'Working…', btn('open', 'Show'));
    if (s.last && s.last.error && now - s.last.at < 600) return line(h(s.last.error), btn('open', 'Show'), true);
    const bad = s.last && s.last.emptied && now - s.last.at < 600 ? s.last.emptied.problems : [];
    if (bad.length) return line(`Not deleted from the archive: ${bad.slice(0, 3).map(h).join('; ')}${bad.length > 3 ? `; ${num(bad.length - 3)} more` : ''}.`, '', true);
    if (s.proposal) return line('A tidy-up is ready. Nothing has changed yet.', btn('open', 'Look'));
    if (s.run && !s.run.emptied && now - s.run.at < 86400) return line('<b>Tidied up.</b>', btn('undo', 'Undo'));
    if (s.quiet) return line(`${plural(s.new, 'document')} ${s.run ? 'since the last tidy-up' : 'and no tidy-up yet'}.`,
      btn('later', 'Not now', null, 'quiet'));
    return '';
  }
  const archOf = pid => { if (!ARCH.has(pid)) ARCH.set(pid, { open: false, q: '', rows: null, more: false, node: null, key: '' }); return ARCH.get(pid); };
  function archive(v) {
    const pid = pidOf(v), s = ST.get(pid);
    if (!s || !s.archived) return '';
    const a = archOf(pid);
    return `<div class="wse dir td-ah" data-td="arch" title="What a tidy-up put away. Nothing in it is deleted by itself."><span class="tw">${a.open ? '▾' : '▸'}</span><span class="nm">Archive</span><span class="sz">${num(s.archived)}</span></div>`
      + (a.open ? '<div data-td-arch></div>' : '');
  }
  // The tree's words are drawn anew at each change; the archive's search box is
  // one node that moves into its place, so what is typed and the focus stay.
  function mount(v, tree) {
    const at = tree.querySelector('[data-td-arch]'), pid = pidOf(v);
    if (!at) return;
    const a = archOf(pid), s = ST.get(pid) || {};
    v.tdNode = v.tdNode && v.tdNode.pid === pid ? v.tdNode : null;
    if (!v.tdNode) {
      const n = tree.ownerDocument.createElement('div');
      n.className = 'td-arch';
      n.innerHTML = `<div class="td-bar"><input type="search" aria-label="Search the archive" placeholder="Search the archive">${btn('undo2', 'Undo')}${btn('empty', 'Empty…')}</div><div class="td-rows"></div>`;
      const box = n.querySelector('input');
      box.value = a.q;
      let t = 0;
      box.oninput = () => { a.q = box.value; a.more = false; clearTimeout(t); t = setTimeout(() => rows(pid), 250); };
      n.onclick = e => { const b = e.target.closest('[data-td]'); if (b) press(v, b); e.stopPropagation(); };
      v.tdNode = { pid, n, box };
    }
    const { n } = v.tdNode;
    n.querySelector('[data-td="undo2"]').hidden = !s.run || s.run.emptied;
    at.appendChild(n);
    drawRows(pid);
    if (a.key !== `${s.archived}`) { a.key = `${s.archived}`; rows(pid); }
  }
  // Before the tree is drawn anew: whether the person is typing in the box.
  const typing = v => v.tdNode && v.tdNode.n.ownerDocument.activeElement === v.tdNode.box;
  async function rows(pid) {
    const a = archOf(pid), q = a.q.trim();
    try {
      const got = (await get('/archive', pid, '&q=' + encodeURIComponent(q))).rows;
      if (a.q.trim() !== q) return;
      a.rows = got; a.err = '';
    } catch (e) { a.err = why(e); a.key = ''; }
    drawRows(pid);
  }
  function drawRows(pid) {
    const a = archOf(pid);
    let html;
    if (a.err) html = `<p class="td-why td-bad">The archive could not be read: ${h(a.err)}</p>`;
    else if (!a.rows) html = '<p class="td-why">Loading…</p>';
    else if (!a.rows.length) html = '<p class="td-why">Nothing found.</p>';
    else {
      const some = a.more ? a.rows : a.rows.slice(0, 40);
      html = some.map(r => `<div class="td-row"><span class="n"><button type="button" class="td-open" data-td="file" data-path="${h(r.path)}">${h(r.title)}</button><span class="td-sub">${h(r.reason)}</span></span>${
        r.replaced ? '' : btn('restore', 'Restore', { run: r.run, rel: r.rel })}</div>`).join('')
        + (some.length < a.rows.length ? btn('archmore', `${num(a.rows.length - some.length)} more`, null, 'quiet') : '');
    }
    WS_VIEWS.forEach(v => {
      const box = v.tdNode && v.tdNode.pid === pid && v.tdNode.n.querySelector('.td-rows');
      if (box && box._html !== html) { box._html = html; box.innerHTML = html; }
    });
  }
  async function press(v, b) {
    const pid = pidOf(v), a = archOf(pid), what = b.dataset.td;
    if (what === 'open') open(pid);
    else if (what === 'later') act('later', pid);
    else if (what === 'arch') { a.open = !a.open; wsPaintTree(v); }
    else if (what === 'archmore') { a.more = true; drawRows(pid); }
    else if (what === 'file') wsOpenTab(v, b.dataset.path);
    else if (what === 'restore') {
      b.disabled = true;
      if (await act('restore', pid, { run: b.dataset.run, rel: b.dataset.rel })) { rows(pid); WS_VIEWS.forEach(x => { if (pidOf(x) === pid) wsDocsLoad(x, true); }); }
      else b.disabled = false;
    } else if (what === 'undo') act('undo', pid);
    else if (what === 'undo2') {
      if (await showConfirmDialog({ title: 'Undo the last tidy-up?', confirmLabel: 'Undo',
        message: 'Every document goes back to its place, and the Roadmap gets its earlier words back.' })) act('undo', pid);
    } else if (what === 'empty') emptyOpen(pid);
  }
  // A click in the tree: true when it was for the tidy-up.
  function click(v, e) {
    const b = e.target.closest('[data-td]');
    if (!b) return false;
    press(v, b);
    return true;
  }

  // ---- Empty… ----
  let emptyEl = null;
  function emptyOpen(pid) {
    const { archived: all = 0, sources = 0 } = ST.get(pid) || {}, n = all - sources;
    if (!emptyEl) { emptyEl = document.createElement('dialog'); emptyEl.className = 'td-dlg small'; emptyEl.setAttribute('aria-labelledby', 'td-eh'); }
    const dlg = pdHostHere(emptyEl);
    dlg.innerHTML = `<div class="td-head"><h3 id="td-eh">Delete the archive for good?</h3></div><div class="td-body td-pad">
      <p>${n === 1 ? 'One entry is deleted. It cannot be restored' : `${num(n)} entries are deleted. They cannot be restored`}, and Undo of the last tidy-up is no longer possible.</p>
      ${sources ? `<label class="td-check"><input type="checkbox"><span>Also delete ${sources === 1 ? 'the document the Roadmap names as a source. Its link' : `the ${num(sources)} documents the Roadmap names as a source. Their links`} then no longer open${sources === 1 ? 's' : ''}.</span></label>` : ''}
      <p class="td-why">A backup of your projects, if you keep one, still has its own copy.</p></div>
      <div class="td-acts"><button type="button" class="rm-btn" data-x="no">Cancel</button><button type="button" class="rm-btn danger" data-x="yes">Delete for good</button></div>`;
    dlg.querySelector('[data-x="no"]').onclick = () => dlg.close();
    dlg.querySelector('[data-x="yes"]').onclick = () => { act('empty', pid, { sources: !!dlg.querySelector('input:checked') }); dlg.close(); };
    if (!dlg.open) dlg.showModal();
    dlg.querySelector('[data-x="no"]').focus();
  }

  // ---- the dialog ----
  function open(pid) {
    if (!D.el) {
      D.el = document.createElement('dialog');
      D.el.className = 'td-dlg';
      D.el.setAttribute('aria-labelledby', 'td-h');
      D.el.addEventListener('click', onClick);
      D.el.addEventListener('keydown', onKey);
      D.el.addEventListener('input', e => { if (e.target.matches('.td-answer textarea')) D.words[D.asking] = e.target.value; });
      D.el.addEventListener('toggle', e => {
        const k = e.target.dataset && e.target.dataset.k;
        if (!k) return;
        if (e.target.open === D.open.has(k)) return;
        if (e.target.open) D.open.add(k); else D.open.delete(k);
        if (e.target.open && !e.target.querySelector('ul')) paint();
      }, true);
    }
    if (D.pid !== pid) Object.assign(D, { pid, p: null, tab: 'doc', open: new Set(), rel: '', one: false, docs: new Map(), asking: '', words: {}, more: new Set() });
    Object.assign(D, { st: ST.get(pid) || null, mine: 0, err: '', busy: false });
    const dlg = pdHostHere(D.el);
    D.key = '';
    paint();
    if (!dlg.open) dlg.showModal();
    load(pid).catch(e => { D.err = why(e); paint(); });
  }
  // What the hub said while the dialog is open.
  async function seen(st) {
    const pid = D.pid;
    D.st = st;
    if (st.proposal && (!D.p || D.p.digest !== st.proposal.digest)) {
      try {
        const got = (await get('/proposal', pid)).proposal;
        if (D.pid !== pid) return;
        D.p = got; D.docs.clear(); D.err = '';
        if (D.rel && D.tab === 'out') readDoc(D.rel);
      } catch (e) { D.err = why(e); }
    } else if (!st.proposal) D.p = null;
    paint();
  }
  const partial = p => p.items.filter(i => i.action === 'archive' && i.taken);
  const spent = p => p.items.filter(i => i.action === 'archive' && !i.taken);

  function view() {
    const s = D.st;
    if (!s) return 'load';
    if (s.running && s.running !== 'answers') return 'run';
    if (s.proposal) return D.p ? 'prop' : 'load';
    const l = s.last;
    if (l && l.at > D.mine && D.mine) {
      if (l.error) return 'bad';
      if (l.kind === 'approve' || l.kind === 'undo') return 'done';
      if (l.nothing) return 'nothing';
    } else if (l && l.error && Date.now() / 1000 - l.at < 600) return 'bad';
    return 'start';
  }
  const head = (words, right) => `<div class="td-head"><h3 id="td-h">${words}</h3>${right ? `<span class="w">${right}</span>` : ''}${btn('close', 'Close', null, 'quiet')}</div>`;
  const acts = (said, buttons, bad) => `<div class="td-acts"><span class="l${bad ? ' bad' : ''}" role="status">${said}</span>${buttons}</div>`;
  const big = (a, words, cls, off) => `<button type="button" class="rm-btn${cls ? ' ' + cls : ''}" data-td="${a}"${off ? ' disabled' : ''}>${words}</button>`;

  const PHASE = { looking: 'Looking at the documents', grouping: 'Finding the subjects', reading: 'Reading', deciding: 'Checking what you said and decided',
    judging: 'Checking what is still true', writing: 'Writing the documentation', checking: 'Checking the text against its sources',
    comparing: 'Looking for lines that contradict each other' };
  function runWords(s) {
    if (s.running !== 'prepare') return RUNS[s.running] || 'Working…';
    return (PHASE[s.phase] || 'Working') + (s.total ? `: ${num(s.done)} of ${num(s.total)}` : '') + '…';
  }
  // What a first run costs, said before the first press (tidy_hub.first_cost).
  const costWords = s => !s.cost ? '' : `${s.again ? 'at most ' : ''}about ${plural(s.cost, 'dollar')} of usage, worked out from the amount to read${
    s.again ? ' (what an earlier try read is kept)' : ''}, and `;
  function html(kind) {
    const s = D.st || {}, name = h(nameOf(D.pid));
    const title = head(`Tidy up ${name}`);
    if (kind === 'load') return title + `<div class="td-body td-pad"><p${D.err ? ' class="td-bad" role="alert"' : ''}>${D.err ? h(D.err) : 'Loading…'}</p></div>`;
    if (kind === 'run') return title + `<div class="td-body td-pad"><p class="td-run" role="status">${h(runWords(s))}</p>${
      s.running === 'prepare' ? '<p class="td-why">You can close this. Nothing changes before you approve.</p>' : ''}</div>`
      + acts('', s.running === 'prepare' ? big('stop', 'Stop') : '');
    if (kind === 'bad') return title + `<div class="td-body td-pad"><p class="td-bad" role="alert">${h(s.last.error)}</p>${
      s.last.kind === 'prepare' ? '<p class="td-why">What was read is kept: the next try goes on from there.</p>' : ''}</div>` + acts('', big('prepare', 'Try again', 'primary', s.busy));
    if (kind === 'nothing') return title + '<div class="td-body td-pad"><p>Nothing is new since the last tidy-up.</p></div>' + acts('', big('close', 'Close', 'primary'));
    if (kind === 'done') return title + `<div class="td-body td-pad">${doneHtml(s.last)}</div>`
      + acts('', (s.last.kind === 'approve' && s.run ? big('undo', 'Undo') : '') + big('close', 'Close', 'primary'));
    if (kind === 'prop') return propHtml();
    return title + `<div class="td-body td-pad">
      <p>Ensemble goes through every document and every decision. What is still true goes into one documentation, which becomes the Roadmap. What is obsolete goes to the archive.</p>
      <p>You see all of it first. Nothing happens before you approve, and one Undo puts everything back.</p>
      <p class="td-why">${s.run ? `The last one was on ${day(s.run.at)}. Only what is new since is read: ${plural(s.new, 'document')}.` : `${plural(s.new, 'document')} to read. The first time takes the longest and uses the most of your plan: ${costWords(s)}about half an hour for 500 documents.`}</p></div>`
      + acts(s.busy ? 'Another initiative is being tidied up now.' : '', big('prepare', 'Prepare', 'primary', s.busy));
  }
  function doneHtml(l) {
    const r = l.run || {};
    const list = (words, xs) => xs && xs.length ? `<p>${words}</p><ul>${xs.slice(0, 50).map(x => `<li>${h(x.rel ? `${x.rel}: ${x.why}` : x)}</li>`).join('')}</ul>${xs.length > 50 ? `<p class="td-why">${num(xs.length - 50)} more</p>` : ''}` : '';
    if (l.kind === 'undo') return `<p>${(r.problems || []).length ? 'Undone, but not everything is back in its place.' : 'Everything is back in its place.'}</p>${list('Left as they are:', r.skipped)}${list('To look at:', r.problems)}`;
    return `<p><b>Tidied up.</b> ${plural(r.archived, 'document')} went to the archive${r.written ? ', and the Roadmap has the documentation' : ''}.</p>`
      + list('Left where they are, because they changed meanwhile:', r.skipped) + list('To look at:', r.problems);
  }

  // Markdown of one line, its links starting from the folder that holds Documents.
  function md(text, base) {
    const room = FILE_LINK_ROOM, was = FILE_LINK_BASE;
    FILE_LINK_ROOM = ''; FILE_LINK_BASE = base;
    try { return mdToHtml(String(text).replace(/^([-+*#>]|\d+[.)])(?=\s)/, '\u200b$1')).trim().replace(/^<div class="ln">([\s\S]*)<\/div>$/, (m, x) => x.includes('<div') ? m : x); }
    finally { FILE_LINK_ROOM = room; FILE_LINK_BASE = was; }
  }
  const up = p => p.docs.replace(/[\\/][^\\/]*[\\/]?$/, '');
  function lineHtml(ln, p) {
    const q = p.questions.findIndex(x => x.about === ln.id && x.state !== 'written');
    return `<li data-l="${h(ln.id)}"><div class="td-line"><span>${md(ln.text, up(p))}${ln.why ? ` <span class="td-why">Why: ${md(ln.why, up(p))}</span>` : ''}${
      ln.cites ? ` <span class="td-src">(${md(ln.cites, up(p))})</span>` : ''}</span>${
      q < 0 ? btn('obsolete', 'Obsolete', { id: ln.id }) : ''}</div>${q < 0 ? '' : questionHtml(p.questions[q], q)}</li>`;
  }
  function questionHtml(q, n) {
    if (q.state === 'waits') return '<p class="td-why" role="status">Your answer is being written into the text…</p>';
    const bad = q.state === 'failed' ? '<p class="td-why td-bad">The answer could not be written. Try again.</p>' : '';
    if (D.asking !== String(n)) return `${bad}<div class="td-answer">${btn('ask', 'Answer', { n })}</div>`;
    return `${bad}<div class="td-answer"><textarea aria-label="Your answer" maxlength="2000">${h(D.words[n] ?? q.answer ?? '')}</textarea>${btn('send', 'Send', { n })}${btn('ask', 'Cancel', { n: '' }, 'quiet')}</div>`;
  }
  function docHtml(p) {
    let out = `<p class="td-why">For somebody who knows nothing yet. Read down to Open questions, then only the subject you work in. A full reading is about ${num(Math.round(p.tokens / 100) * 100)} tokens.</p>`;
    for (const part of p.parts) {
      const own = p.lines.filter(l => l.part === part.id), areas = part.id === 'decision' || part.id === 'works';
      const loose = part.id === 'open' ? p.questions.map((q, n) => [q, n]).filter(([q]) => q.state !== 'written' && !p.lines.some(l => l.id === q.about)) : [];
      if (!own.length && !loose.length) continue;
      if (!areas) {
        out += `<h4>${h(part.title)}</h4><ul>${own.map(l => lineHtml(l, p)).join('')}${loose.map(([q, n]) => `<li data-l="q${n}">${md(q.text, up(p))}${questionHtml(q, n)}</li>`).join('')}</ul>`;
        continue;
      }
      const c = p.counts.decisions[0];
      out += `<h4>${part.id === 'decision' ? `Decisions in force: ${plural(c, 'decision')} in ${plural(own.length, 'line')}` : h(part.title)}</h4>`;
      for (const area of [...new Set([...p.areas, ...own.map(l => l.area)])]) {
        const ls = own.filter(l => l.area === area), k = part.id + ':' + area;
        if (ls.length) out += `<details data-k="${h(k)}"${D.open.has(k) ? ' open' : ''}><summary><span class="n">${h(area)}</span><span class="w">${num(ls.length)}</span></summary>${
          D.open.has(k) ? `<ul>${ls.map(l => lineHtml(l, p)).join('')}</ul>` : ''}</details>`;
      }
    }
    return `<div class="td-doc">${out}</div>`;
  }
  const row = (words, sub, right, on, l) => `<div class="td-row${on ? ' on' : ''}"${l ? ` data-l="${h(l)}"` : ''}><span class="n">${words}${sub ? `<span class="td-sub">${sub}</span>` : ''}</span>${right || ''}</div>`;
  function group(k, title, xs, one) {
    if (!xs.length) return '';
    const some = D.more.has(k) ? xs : xs.slice(0, 20);
    return `<div class="td-grp"><div class="td-ghead"><span class="n">${title}</span><span class="w">${num(xs.length)}</span></div>${some.map(one).join('')}${
      some.length < xs.length ? btn('more', `${num(xs.length - some.length)} more`, { k }, 'quiet td-more') : ''}</div>`;
  }
  const by = (x, p) => (x.by ? ` <span class="td-src">(${md(x.by, up(p))})</span>` : '');
  const docName = (i, sub) => row(`<button type="button" class="td-open" data-td="doc" data-rel="${h(i.rel)}"${D.rel === i.rel ? ' aria-current="true"' : ''}>${i.no ? '#' + i.no + ' ' : ''}${h(i.title)}</button>`,
    sub, '', D.rel === i.rel, i.rel);
  function outHtml(p) {
    const left = group('dec', 'Decisions', p.decisions, d => row(`${md(d.text, up(p))}${d.at ? ` (${day(d.at)})` : ''}`,
      `${h(d.why)}${d.note || d.now ? `: ${md(d.note || d.now, up(p))}` : ''}${by(d, p)}`, btn('true', 'Still true', { id: d.id }), false, d.id))
      + group('part', 'Documents, a part is taken over', partial(p), i => docName(i, `${plural(i.taken, 'statement')} ${i.taken === 1 ? 'goes' : 'go'} in, ${num(i.gone)} ${i.gone === 1 ? 'is' : 'are'} obsolete`))
      + group('none', 'Documents, nothing left to take over', spent(p), i => docName(i, h(i.reason) || (i.gone ? plural(i.gone, 'obsolete statement') : '')))
      + group('said', 'Messages with no lasting decision', p.none, d => row(`${md(d.text, up(p))}${d.at ? ` (${day(d.at)})` : ''}`, '', btn('true', 'Still true', { id: d.id }), false, d.id));
    if (!left) return '<div class="td-doc"><p>Nothing is obsolete.</p></div>';
    return `<div class="td-split${D.one ? ' one' : ''}"><div>${left}</div><div>${pickedHtml(p)}</div></div>`;
  }
  function pickedHtml(p) {
    const it = p.items.find(i => i.rel === D.rel);
    if (!it) return '<div class="td-doc"><p class="td-why">Choose a document to see what is taken over and what is obsolete.</p></div>';
    const d = D.docs.get(it.rel), path = p.docs.replace(/[\\/]$/, '') + '/' + it.rel;
    let body = '<p class="td-why">Loading…</p>';
    if (typeof d === 'string') body = `<p class="td-bad">${h(d)}</p>`;
    else if (d) {
      body = (d.in.length ? `<h4>Goes into the documentation</h4><ul>${d.in.map(x => `<li>${md(x.text, up(p))}${x.to ? `<span class="td-sub">to ${h(x.to)}</span>` : ''}</li>`).join('')}</ul>` : '')
        + (d.out.length ? `<h4>Obsolete</h4><ul>${d.out.map(x => `<li><div class="td-line"><span>${md(x.text, up(p))}<span class="td-sub">${h(x.why)}${x.now ? `: ${md(x.now, up(p))}` : ''}${by(x, p)}</span></span>${btn('true', 'Still true', { id: x.id })}</div></li>`).join('')}</ul>` : '')
        || `<p class="td-why">${h(it.reason) || 'Nothing was found in it.'}</p>`;
    }
    return `<div class="td-doc td-picked">${btn('back', 'Back', null, 'td-back')}<div class="td-head" style="padding:0"><h3>${it.no ? '#' + it.no + ' ' : ''}${h(it.title)}</h3><a class="td-src" href="${h(fileHref(path))}" target="_blank" rel="noopener">Open</a>${btn('keep', 'Keep', { rel: it.rel })}</div>${body}</div>`;
  }
  function propHtml() {
    const p = D.p, s = D.st, kept = p.items.filter(i => i.action === 'keep'), left = p.items.filter(i => i.action === 'leave');
    const tabs = [['doc', 'Documentation'], ['out', 'Obsolete'], ['kept', `Kept ${num(kept.length)}`], ['left', `Left alone ${num(left.length)}`]];
    let body;
    if (D.tab === 'doc') body = docHtml(p);
    else if (D.tab === 'out') body = outHtml(p);
    else {
      const xs = D.tab === 'kept' ? kept : left;
      body = xs.length ? group(D.tab, D.tab === 'kept' ? 'Kept as they are' : 'Work that is not finished', xs, i => row(`${i.no ? '#' + i.no + ' ' : ''}${h(i.title)}`, h(i.reason),
        D.tab === 'kept' ? btn('drop', 'Obsolete', { rel: i.rel }) : '', false, i.rel)) : `<div class="td-doc"><p>None.</p></div>`;
    }
    const waits = s.running === 'answers' || p.questions.some(q => q.state === 'waits');
    const open = p.questions.filter(q => q.state !== 'written').length;
    const warn = (k, words, xs) => xs.length ? `<details data-k="${k}"${D.open.has(k) ? ' open' : ''}><summary>${words}</summary><ul>${xs.map(x => `<li>${h(x)}</li>`).join('')}</ul></details>` : '';
    const warns = warn('missing', `${plural(p.missing.length, 'statement')} that still ${p.missing.length === 1 ? 'holds is' : 'hold are'} not in the text`, p.missing)
      + warn('notfound', `${plural(p.notfound.length, 'file or command', 'files or commands')} in the text could not be found`, p.notfound.map(x => typeof x === 'string' ? x : x.name || JSON.stringify(x)))
      + warn('unread', `${plural(p.unread.length, 'file')} could not be read this time and ${p.unread.length === 1 ? 'is' : 'are'} read again at the next tidy-up`, p.unread)
      + warn('masked', `${plural(p.masked.length, 'line')} may hold a password. The word was taken out: look at ${p.masked.length === 1 ? 'it' : 'them'}`, p.masked);
    const say = D.said || (waits ? 'An answer is being written' : 'Nothing has changed yet' + (open ? `. ${plural(open, 'question')} open` : ''));
    return head(`Tidy up ${h(p.title || nameOf(D.pid))}`, day(p.at))
      + `<div class="td-tabs" role="tablist">${tabs.map(([k, w]) => `<button type="button" role="tab" id="td-t-${k}" aria-selected="${k === D.tab}" aria-controls="td-panel" tabindex="${k === D.tab ? 0 : -1}" data-td="tab" data-k="${k}">${w}</button>`).join('')}</div>`
      + `<div class="td-body" id="td-panel" role="tabpanel" aria-labelledby="td-t-${D.tab}" tabindex="0">${body}</div>`
      + (warns ? `<div class="td-warn">${warns}</div>` : '')
      + acts(h(say), big('discard', 'Discard', '', D.busy || waits) + big('approve', 'Approve', 'primary', D.busy || waits), !!D.said);
  }
  const sel = b => `[data-td="${b.dataset.td}"]` + ['id', 'rel', 'n', 'k'].map(k => b.dataset[k] == null ? '' : `[data-${k}="${CSS.escape(b.dataset[k])}"]`).join('');
  // What is in sight, and how far down: the line worked on first. A number of
  // pixels does not find the place again, since the links get their names (and
  // the lines their height) only after the text is drawn.
  function inSight(body, f) {
    const r = body.getBoundingClientRect(), on = f && body.contains(f) && f.closest('[data-l]');
    const all = [...body.querySelectorAll('[data-l]')].map(x => [x, x.getBoundingClientRect()]).filter(([, b]) => b.height && b.bottom > r.top && b.top < r.bottom);
    return all.sort((a, b) => (b[0] === on) - (a[0] === on)).map(([x, b]) => [x.dataset.l, b.top - r.top]);
  }
  function putBack(body, top, seen) {
    body.scrollTop = top;
    for (const [l, y] of seen) {
      const x = body.querySelector(`[data-l="${CSS.escape(l)}"]`);
      if (x) { body.scrollTop += x.getBoundingClientRect().top - body.getBoundingClientRect().top - y; return; }
    }
  }
  function paint() {
    const el = D.el;
    if (!el) return;
    const kind = view(), words = html(kind);
    if (words === D.key) return;
    const run = el.querySelector('.td-run');
    if (kind === 'run' && run && D.kind === 'run:' + D.st.running) {     // only the count moved: Stop is not replaced under the pointer
      D.key = words; run.textContent = runWords(D.st); return;
    }
    const at = `${kind}:${D.tab}:${D.one}`, body = el.querySelector('.td-body'), top = body && D.at === at ? body.scrollTop : 0;
    const f = el.ownerDocument.activeElement, sight = top ? inSight(body, f) : [], had = f && el.contains(f), back = had && f.dataset && f.dataset.td ? sel(f) : '';
    const typed = had && f.matches('textarea') ? [f.selectionStart, f.selectionEnd] : null;
    D.key = words; D.at = at; D.kind = kind + (kind === 'run' ? ':' + D.st.running : '');
    el.classList.toggle('full', kind === 'prop');
    el.classList.toggle('small', kind !== 'prop');
    el.innerHTML = words;
    const now = el.querySelector('.td-body');
    if (now) putBack(now, top, sight);
    if (typed) { const t = el.querySelector('.td-answer textarea'); if (t) { t.focus({ preventScroll: true }); t.setSelectionRange(...typed); } }
    else if (had) (back && el.querySelector(back) || now || el).focus({ preventScroll: true });
    if (window.FileLinks && FileLinks.scan) FileLinks.scan(el);
  }
  async function readDoc(rel) {
    const pid = D.pid;
    let got;
    try { got = await get('/document', pid, '&rel=' + encodeURIComponent(rel)); } catch (e) { got = why(e); }
    if (D.pid !== pid) return;
    D.docs.set(rel, got);
    paint();
  }
  function pick(rel) { D.rel = rel; if (!D.docs.has(rel)) readDoc(rel); }
  async function change(what, body) {
    D.busy = true; D.said = ''; paint();
    try { took(D.pid, await post(what, D.pid, { seen: D.p.digest, ...body })); return true; }
    catch (e) { D.said = why(e); load(D.pid).catch(() => {}); return false; }
    finally { D.busy = false; paint(); }
  }
  async function onClick(e) {
    if (e.target === D.el) {                    // beside it
      const r = D.el.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) D.el.close();
      return;
    }
    const b = e.target.closest('[data-td]');
    if (!b || b.disabled) return;
    const { td, id, rel, n, k } = b.dataset;
    if (td === 'close') D.el.close();
    else if (td === 'prepare') { D.mine = Date.now() / 1000 - 1; b.disabled = true; if (!await act('prepare', D.pid)) b.disabled = false; }
    else if (td === 'stop') { b.disabled = true; act('cancel', D.pid); }
    else if (td === 'undo') { D.mine = Date.now() / 1000 - 1; b.disabled = true; if (!await act('undo', D.pid)) b.disabled = false; }
    else if (td === 'tab') { D.tab = k; D.one = false; if (k === 'out' && !D.rel) { const f = partial(D.p)[0] || spent(D.p)[0]; if (f) pick(f.rel); } paint(); }
    else if (td === 'doc') { pick(rel); D.one = true; paint(); }
    else if (td === 'back') { D.one = false; paint(); }
    else if (td === 'more') { D.more.add(k); paint(); }
    else if (td === 'ask') { D.asking = n; paint(); const t = D.el.querySelector('.td-answer textarea'); if (t) t.focus(); }
    else if (td === 'send') {
      const text = (D.words[n] || '').trim();
      if (!text) { const t = D.el.querySelector('.td-answer textarea'); if (t) t.focus(); return; }
      if (await change('answer', { n: Number(n), text })) { D.asking = ''; delete D.words[n]; paint(); }
    } else if (td === 'obsolete' || td === 'true') change('decide', { id, action: td });
    else if (td === 'keep') { if (await change('decide', { rel, action: 'keep' })) { D.rel = ''; D.one = false; paint(); } }
    else if (td === 'drop') change('decide', { rel, action: 'archive' });
    else if (td === 'discard') {
      if (D.sure !== D.p.digest) { D.sure = D.p.digest; D.said = 'Press Discard again to throw this proposal away.'; paint(); return; }
      change('discard', {});
    } else if (td === 'approve') { D.mine = Date.now() / 1000 - 1; change('approve', {}); }
  }
  function onKey(e) {
    if (!e.target.matches || !e.target.matches('[role="tab"]') || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    const ts = [...D.el.querySelectorAll('[role="tab"]')], i = ts.indexOf(e.target);
    const to = e.key === 'Home' ? 0 : e.key === 'End' ? ts.length - 1 : (i + (e.key === 'ArrowRight' ? 1 : -1) + ts.length) % ts.length;
    e.preventDefault();
    ts[to].click();
    const now = D.el.querySelector('[role="tab"][aria-selected="true"]');
    if (now) now.focus();
  }

  window.tidyDocs = { button, note, archive, mount, typing, click, open,
    load: v => { const pid = pidOf(v); if (pid) load(pid).catch(() => {}); } };
})();

// The Video captures panel and what opens the recorder (index.html, #512;
// docs/captures.md). One look at /api/captures gives this project's captures
// and those in none. The recorder (static/capture.js) is a window of its own:
// it says how it goes on a BroadcastChannel, which is how the panel knows how
// much is sent and that the window is still there.
//
//   Captures.sync()     the panel came on screen, or the project changed
//   Captures.record(id) opens the recorder, for a project or ''
//
// Uses the page's own esc, toast, showConfirmDialog, pdModal, docsMenuPlace and
// FileLinks.
(function () {
  'use strict';
  const WIN = 'ensemble-recorder', LOOK = 'popup,width=380,height=440';
  const HEARD = 10000;                      // the recorder answers each look; silent for this long, it is gone
  const el = () => PD.els.captures;
  let rows = null, tools = null, failed = '', unfolded = false, drawn = null;
  let timer = 0, loading = null, helped = false;
  let resumed = Promise.resolve();
  const resuming = new Map();     // capture id -> a promise: this page sends what the browser still had of it
  let unread = new Set();         // ids whose pieces in this browser could not be read at the last look
  const heard = new Map();                  // id: what its recorder last said
  const marks = new Map();                  // id: how far its transcript was, and when
  const acting = new Set();                 // ids with a write under way

  // ---- words ----
  const mb = b => b < 1e9 ? Math.max(b ? 1 : 0, Math.round(b / 1e6)) + ' MB' : (b / 1e9).toFixed(1) + ' GB';
  const many = (n, one) => n + ' ' + one + (n === 1 ? '' : 's');
  const two = n => String(n).padStart(2, '0');
  const clock = s => (s >= 3600 ? Math.floor(s / 3600) + ':' + two(Math.floor(s / 60) % 60) : Math.floor(s / 60)) + ':' + two(Math.floor(s) % 60);
  function howLong(s) {
    const m = Math.round(s / 60);
    return s < 60 ? Math.round(s) + ' s' : m < 60 ? m + ' min' : Math.floor(m / 60) + ' h ' + m % 60 + ' min';
  }
  function when(ts) {
    const d = new Date(ts * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return 'Today ' + two(d.getHours()) + ':' + two(d.getMinutes());
    return d.getDate() + ' ' + d.toLocaleString('en', { month: 'short' }) + (d.getFullYear() === now.getFullYear() ? '' : ' ' + d.getFullYear());
  }
  const recorder = id => { const h = heard.get(id); return h && Date.now() - h.at < HEARD ? h : null; };

  // ---- how long a transcript still takes: from how it went so far ----
  function mark(c) {
    const r = c.reading;
    if (r.state !== 'working' || r.step !== 'transcript') { marks.delete(c.id); return; }
    const now = Date.now(), at = r.at || 0, m = marks.get(c.id);
    if (!m || at < m.at) marks.set(c.id, { from: at, since: now, at, then: now });
    else if (at > m.at) { m.at = at; m.then = now; }
  }
  function left(id) {
    const m = marks.get(id);
    if (!m || m.at - m.from < .01) return '';
    const min = Math.round((((m.then - m.since) / (m.at - m.from)) * (1 - m.at) - (Date.now() - m.then)) / 60000);
    return min < 1 ? 'Less than a minute left.' : `About ${many(min, 'minute')} left.`;
  }

  // ---- one capture: its label, line, bar and buttons ----
  const btn = (act, words, danger) => [act, words, danger];
  const DEL = btn('delete', 'Delete…', true);
  function toolsRow() {
    const t = tools || {};
    if (t.state === 'installing') {
      return { why: 'Transcription is being installed.', bar: installed(t), acts: [btn('uninstall', 'Stop installing')] };
    }
    if (t.state === 'unsupported') return { why: `${t.reason || 'This machine cannot make transcripts.'} The video is kept.`, acts: [] };
    if (t.state === 'failed') return { why: `Installing transcription stopped: ${t.reason || 'no reason was given.'}`, acts: [btn('install', 'Try again')] };
    return { why: 'Transcription is not installed on this machine. The video is kept.', acts: [btn('install', 'How to install')] };
  }
  // The model is most of the download.
  const installed = t => t.step === 'model' ? .3 + .7 * (t.at || 0) : (t.step === 'libraries' ? .05 + .25 * (t.at || 0) : .05 * (t.at || 0));
  function look(c) {
    const rec = recorder(c.id), r = c.reading;
    if (c.state !== 'done') {
      if (rec && rec.phase === 'sending') {
        return { loz: 'progress', label: 'Uploading', why: `${rec.percent}% sent. Keep the recorder open.`, bar: rec.percent / 100, acts: [DEL] };
      }
      if (c.state === 'finishing') return { loz: 'progress', label: 'Finishing', why: 'The recording is being put together.', acts: [] };
      if (rec || c.state === 'recording') {
        return { loz: 'progress', label: 'Recording', live: rec ? rec.seconds : c.length, acts: rec ? [btn('show', 'Show the recorder')] : [] };
      }
      if (resuming.has(c.id)) return { loz: 'progress', label: 'Uploading', why: 'What this browser still has is being sent. Keep this page open.', acts: [] };
      return { loz: 'warning', label: 'Not finished', why: 'Nothing more arrives. If the recorder is still open somewhere, let it send first. Finish keeps what is here.',
               acts: [btn('finish', 'Finish'), DEL] };
    }
    const lost = c.lost ? `About ${many(c.lost, 'second')} did not arrive.` : '';
    if (c.page.state === 'made') {
      return { loz: 'success', label: 'Page made', why: c.hasVideo ? c.page.reason || '' : '', acts: [btn('open', 'Open page'), DEL] };
    }
    if (r.state === 'done') return withTranscript(c, lost);
    if (r.state === 'failed') return { loz: 'danger', label: 'Failed', why: `The transcript stopped: ${r.reason || 'no reason was given.'}`, acts: [btn('again', 'Try again'), DEL] };
    if (r.state === 'needs_tools') {
      const t = toolsRow();
      return { loz: 'warning', label: 'Transcript not made', ...t, acts: [...t.acts, DEL] };
    }
    if (r.state === 'working') {
      return { loz: 'progress', label: 'Making the transcript', why: left(c.id),
               bar: r.step === 'transcript' ? .1 + .9 * (r.at || 0) : .1 * (r.at || 0), acts: [DEL] };
    }
    if (r.state === 'waiting') return { loz: 'progress', label: 'Making the transcript', why: 'Waits for its turn.', acts: [DEL] };
    return { loz: 'neutral', label: 'No video', why: lost, acts: [DEL] };
  }

  function withTranscript(c, lost) {
    const p = c.page, READ = btn('read', 'Read transcript');
    const v = { loz: 'discovery', label: 'Transcript ready', why: lost, acts: [btn('page', 'Make the page'), READ, DEL] };
    if (p.state === 'asked') {
      return { loz: 'progress', label: 'Making the page', why: `Asked ${asked(p.to)}, ${when(p.at).replace('Today', 'today')}.`,
               acts: [btn('page', 'Ask again'), READ, DEL] };
    }
    if (p.state === 'failed') {
      return { ...v, loz: 'danger', label: 'Page not accepted', why: p.reason + (c.hasVideo ? ' The video is kept.' : '') };
    }
    return p.state === 'gone' ? { ...v, why: `Its page, ${p.name}, is no longer in Documents.` } : v;
  }
  const asked = who => who === 'The PO' ? 'the PO' : who;

  // ---- drawing: only what changed, so a button pressed is still there when it is let go ----
  function put(node, html) {
    if (node._was === html) return;
    node._was = html;
    node.innerHTML = html;
    node.hidden = !html;
  }
  function row(li, c, loose) {
    const v = look(c), busy = acting.has(c.id);
    const [top, meta, why, bar, acts] = li.children;
    put(top, `<b>${esc(c.name)}</b><span class="loz ${v.loz}">${v.label}</span>`);
    put(meta, esc([when(c.created), v.live != null ? clock(v.live) + ' so far' : howLong(c.length), mb(c.size)].join(' · ')));
    put(why, esc(v.why || ''));
    put(bar, v.bar == null ? '' : '<i></i>');
    if (v.bar != null) {
      const pc = Math.round(Math.max(0, Math.min(1, v.bar)) * 100);
      bar.firstChild.style.width = pc + '%';
      bar.setAttribute('aria-valuenow', pc);
      bar.setAttribute('aria-label', `${v.label}: ${c.name}`);
    }
    const all = [...v.acts];
    if (loose) all.splice(all[0] && all[0][0] === 'page' ? 1 : 0, 0, btn('assign', 'Assign to…'));
    put(acts, all.map(([act, words, danger]) => `<button type="button" class="vc-btn${danger ? ' danger' : ''}" data-vc="${act}"`
      + `${act === 'assign' ? ' aria-haspopup="menu"' : act === 'page' ? ' aria-haspopup="dialog"' : ''}${busy ? ' disabled' : ''} aria-label="${esc(words + ': ' + c.name)}">${words}</button>`).join(''));
  }
  function list(ul, of, loose) {
    const had = new Map([...ul.children].map(li => [li.dataset.id, li]));
    of.forEach((c, i) => {
      let li = had.get(c.id);
      if (!li) {
        li = ul.ownerDocument.createElement('li');
        li.className = 'vc-row';
        li.dataset.id = c.id;
        li.innerHTML = '<div class="vc-top"></div><div class="vc-meta"></div><div class="vc-why"></div>'
          + '<div class="vc-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100"></div><div class="vc-acts"></div>';
      }
      had.delete(c.id);
      row(li, c, loose);
      if (ul.children[i] !== li) ul.insertBefore(li, ul.children[i] || null);
    });
    had.forEach(li => li.remove());
    ul.hidden = !of.length;
  }
  const project = () => { const p = crumbProject(crumbTask()); return p && p.id !== UNASSIGNED_ID ? p.id : ''; };
  function draw() {
    const host = el();
    if (!host) return;
    if (!host.firstChild) {
      host.innerHTML = '<div class="vc-sum"></div><div class="vc-note" role="status"></div><ul class="vc-list"></ul>'
        + '<button type="button" class="vc-fold" data-vc="fold" aria-expanded="false" hidden></button><ul class="vc-list" hidden></ul>';
      host.addEventListener('click', click);
    }
    const [sum, note, mine, fold, rest] = host.children;
    const pid = project(), all = rows || [];
    const here = pid ? all.filter(c => c.project === pid) : [], loose = all.filter(c => !c.project);
    drawn = pid;
    const phone = isPhone();
    put(sum, here.length ? esc(many(here.length, 'capture') + ' · ' + (phone ? 'recording needs a computer'
      : mb(here.reduce((n, c) => n + c.size, 0)) + ' on this machine')) : '');
    put(note, failed ? esc(failed) : !rows ? 'Reading the captures…' : here.length ? ''
      : phone ? 'No captures here yet. Recording needs a computer.' : 'No captures here yet. Create › New Video Capture records a browser tab.');
    list(mine, here, false);
    put(fold, loose.length ? `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg><b>Unassigned</b> <span>${loose.length}</span>` : '');
    fold.setAttribute('aria-expanded', String(unfolded));
    list(rest, unfolded ? loose : [], true);
  }

  // ---- reading ----
  function shown() {
    const d = PD.dock;
    if (PD.capturesSync) return false;      // being added it slides out for a moment
    if (!d || !document.body.classList.contains('po-dock') || d.title('captures') == null || !d.isShown('captures')) return false;
    if (d.isAuto('captures') && d.flyOpen() !== 'captures') return false;      // on the strip, not slid out
    return !(document.hidden && el().ownerDocument.hidden);
  }
  async function get(url) {
    let r = await fetch(url, { cache: 'no-store' });
    if (r.status === 403) { await pageKeyRefresh(); r = await fetch(url, { cache: 'no-store' }); }
    const b = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(b.message || 'The hub does not answer.');
    return b;
  }
  const underWay = () => (rows || []).some(c => (c.state !== 'done' && c.state !== 'unfinished') || recorder(c.id)
    || ['waiting', 'working'].includes(c.reading.state) || (c.reading.state === 'needs_tools' && tools && tools.state === 'installing'));
  function load() {
    if (loading) return loading;
    clearTimeout(timer);
    if (air) air.postMessage({ ask: true });
    loading = (async () => {
      try {
        const got = (await get('/api/captures')).captures;
        if (got.some(c => c.reading.state === 'needs_tools')) tools = (await get('/api/captures/tools')).tools;
        rows = got;
        rows.forEach(mark);
        failed = '';
      } catch (e) { failed = 'The captures could not be read just now. Trying again.'; }
      loading = null;
      if ((rows || []).some(c => c.state !== 'done' && !recorder(c.id) && !resuming.has(c.id))) resume().catch(() => {});
      draw();
      again();
    })();
    return loading;
  }
  function again() {
    clearTimeout(timer);
    timer = 0;
    if (shown()) timer = setTimeout(load, failed || underWay() ? 3000 : 30000);
  }
  // After a write: a look that began before it does not count.
  async function fresh() { if (loading) await loading; return load(); }
  function sync() {
    if (!shown()) return;
    if (!helped) { helped = true; resume().catch(() => { helped = false; }); }
    if (drawn !== project() || !rows) draw();
    if (!timer && !loading) load();
  }
  let lib = null;
  const sendLib = () => lib || (lib = new Promise((ok, no) => {
    const s = document.createElement('script');
    s.src = '/static/capture-send.js';
    s.onload = ok;
    s.onerror = () => { lib = null; s.remove(); no(new Error('not loaded')); };
    document.head.appendChild(s);
  }));
  // What a recorder that was closed or crashed left in this browser. Resolves once
  // the sending has begun; `resuming` has a promise for the end of each. Asked at
  // every look while a recording has no recorder: a window can close at any time.
  const resume = () => (resumed = resumed.catch(() => {}).then(resumeNow));       // one after the other
  async function resumeNow() {
    await sendLib();
    const found = await CaptureSend.resume();
    unread = new Set(found.filter(f => !f.done).map(f => f.id));
    for (const { id, done } of found.filter(f => f.done)) {
      resuming.set(id, done.then(({ dropped }) => {
        const c = (rows || []).find(x => x.id === id);
        if (dropped) toast(`${many(dropped, 'second')} came too late${c ? ` for “${c.name}”` : ''}: the recording was already finished.`, 8000, 'err');
      }).catch(() => {}).then(() => { resuming.delete(id); fresh(); }));
    }
    draw();
  }

  // ---- the recorder ----
  const air = window.BroadcastChannel ? new BroadcastChannel('ensemble-capture') : null;
  if (air) air.onmessage = e => {
    const d = e.data;
    if (!d || !d.id) return;
    const was = heard.get(d.id);
    if (d.phase === 'saved') heard.delete(d.id); else heard.set(d.id, { ...d, at: Date.now() });
    if (!shown()) return;
    const known = (rows || []).some(c => c.id === d.id);
    if (!known || (d.phase === 'saved' && was) || (was && was.phase !== d.phase)) load(); else draw();
  };
  function recorderWindow() {
    const w = window.open('', WIN, LOOK);
    let blank = true, busy = false;
    try { blank = !w || w.location.href === 'about:blank'; busy = !blank && !!w.captureBusy && w.captureBusy(); } catch (e) {}
    return { w, blank, busy };
  }
  // Runs in the click itself: a window opened later is blocked.
  function record(pid) {
    const { w, busy } = recorderWindow();
    if (!w) { toast('The browser blocked the recorder. Allow pop-ups for this address, then try again.', 6000, 'err'); return; }
    if (!busy) w.location.href = '/recorder' + (pid ? '?project=' + encodeURIComponent(pid) : '');
    w.focus();
  }
  function show() {
    const { w, blank } = recorderWindow();
    if (w && !blank) { w.focus(); return; }
    if (w) w.close();
    toast('The recorder is open in another window. Look for the one called Recording.', 5000);
  }

  // ---- what a button does ----
  async function write(c, url, body, done) {
    acting.add(c.id);
    draw();
    try {
      const r = await pageWrite(url, body), b = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(b.message || 'The hub refused it.');
      if (done) toast(done, 2500, 'ok');
    } catch (e) { toast(e instanceof TypeError ? 'The hub does not answer. Try again.' : e.message, 6000, 'err'); }
    await fresh();
    acting.delete(c.id);
    draw();
  }
  // All of it, or the video alone: the one question about both.
  function remove(c) {
    const page = c.page.state === 'made', video = c.state === 'done' && c.hasVideo;
    const text = [`“${c.name}”: its ${video || c.state !== 'done' ? 'video, ' : ''}transcript and pictures are deleted from this machine.`
      + (page ? ` The page ${c.page.name} stays in Documents.` : '') + (recorder(c.id) ? ' The recorder is still sending it, and stops.' : '')];
    if (video) {
      text.push(`Or delete the video alone (${mb(c.sizes.video)}). ` + (c.reading.state !== 'done'
        ? 'It has no transcript yet, and none can be made without the video.'
        : page ? 'The transcript stays.' : 'The transcript stays, but no page has been made from it yet.'));
    }
    text.push('This cannot be undone.');
    const dlg = pdModal();
    dlg.innerHTML = `<div class="vc-ask"><h3>Delete this capture?</h3>${text.map(x => `<p>${esc(x)}</p>`).join('')}`
      + '<div class="actions"><button type="button" class="secondary" id="vc-no">Cancel</button>'
      + (video ? '<button type="button" class="secondary" id="vc-video">Delete video only</button>' : '')
      + `<button type="button" class="vc-gone" id="vc-all">${video ? 'Delete all' : 'Delete'}</button></div></div>`;
    dlg.showModal();
    const go = (id, what, done) => {
      const b = dlg.querySelector(id);
      if (b) b.onclick = () => { dlg.close(); if (what) write(c, '/api/captures/delete', { id: c.id, what }, done); };
    };
    go('#vc-no');
    go('#vc-video', 'video', 'Video deleted');
    go('#vc-all', 'all', 'Capture deleted');
    dlg.querySelector('#vc-no').focus();
  }
  // Who makes the page: the PO, or a task that is chosen. A capture in no
  // project gets one here, and moves there.
  function makePage(c) {
    const dlg = pdModal(), loose = !c.project;
    dlg.innerHTML = '<div class="vc-ask"><h3>Make the page</h3>'
      + `<p>A summary, the decisions and actions, the key pictures and the whole transcript, on one page in Documents.${c.hasVideo ? ' Once the page is made and checked, the video is deleted.' : ''}</p>`
      + (loose ? `<div class="im-field"><label for="vc-for">${esc(nounText('Which {project} is it for? The page goes into its Documents, and the capture moves there too.'))}</label>`
        + `<select id="vc-for"><option value="">Choose…</option>${registeredProjects().map(p => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('')}</select></div>` : '')
      + '<div class="im-field" id="vc-who" hidden><label for="vc-to">Who makes it?</label><select id="vc-to"></select></div>'
      + '<p id="vc-none" role="status" hidden></p>'
      + '<div class="actions"><button type="button" class="secondary" id="vc-no">Cancel</button><button type="button" class="vc-main" id="vc-go" disabled>Make the page</button></div></div>';
    const part = id => dlg.querySelector('#vc-' + id), pick = part('for'), who = part('who'), to = part('to'), none = part('none'), go = part('go');
    let pid = c.project;
    const say = text => { none.textContent = text; none.hidden = !text; };
    async function makers() {
      const at = pid;
      go.disabled = who.hidden = true;
      say('');
      if (!at) return;
      let got;
      try { got = await get('/api/captures/makers?project=' + encodeURIComponent(at)); } catch (e) { got = { makers: [], message: e.message }; }
      if (at !== pid || !go.isConnected) return;
      to.innerHTML = got.makers.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('');
      who.hidden = go.disabled = !got.makers.length;
      say(got.message || '');
    }
    if (pick) pick.onchange = () => { pid = pick.value; makers(); };
    part('no').onclick = () => dlg.close();
    go.onclick = () => {
      const name = to.selectedOptions[0].textContent, body = { id: c.id, to: to.value, project: pid };
      dlg.close();
      write(c, '/api/captures/page', body, 'Asked ' + asked(name));
    };
    dlg.showModal();
    (pick || part('no')).focus();
    makers();
  }
  async function install(c) {
    const size = tools && tools.download ? mb(tools.download) : '2 GB';
    const ok = await showConfirmDialog({ title: 'Install transcription?', confirmLabel: 'Install',
      message: `This downloads ${size} to the machine Ensemble runs on, once. Transcripts are then made there: no recording is sent anywhere.\n\nRecordings that wait for a transcript get theirs afterwards.` });
    if (ok) write(c, '/api/captures/tools', { do: 'setup' });
  }
  async function read(c) {
    let t;
    try { t = await get('/api/captures/transcript?id=' + encodeURIComponent(c.id)); } catch (e) { toast(e.message, 5000, 'err'); return; }
    const dlg = pdModal();
    dlg.innerHTML = `<div class="vc-read"><h3>${esc(t.name)}</h3><div class="vc-meta">${esc(when(c.created) + ' · ' + howLong(c.length))}</div>`
      + `<div class="vc-lines" tabindex="0" role="region" aria-label="Transcript">${t.lines.map(l => `<p><span>${clock(l.start)}</span>`
        + `<span><b>${l.who === 'me' ? 'Me' : 'Others'}</b> ${esc(l.text)}</span></p>`).join('') || '<p>Nothing was said in this recording.</p>'}</div>`
      + '<div class="actions"><button type="button" class="secondary" id="vc-close">Close</button></div></div>';
    dlg.showModal();
    dlg.querySelector('#vc-close').onclick = () => dlg.close();
    dlg.querySelector('.vc-lines').focus();
  }
  // First what this browser still has of it: a finished recording takes no more.
  async function finish(c) {
    acting.add(c.id);
    draw();
    let stop = '';
    try {
      await resume();
      if (unread.has(c.id)) throw new Error('unread');
      const sent = resuming.get(c.id);
      if (sent) await sent;
      else if (await CaptureSend.held(c.id)) stop = 'Another window of this browser still has this recording, and sends it itself.';
    } catch (e) { stop = 'This browser could not look for what it still has of the recording. Reload the page and try again.'; }
    if (!stop) { write(c, '/api/captures/finish', { id: c.id, partial: true }); return; }
    toast(stop, 6000, 'err');
    acting.delete(c.id);
    draw();
  }
  let menuOff = null;
  function assign(c, b) {
    if (menuOff) { const same = menuOff.id === c.id; menuOff(); if (same) return; }
    const doc = b.ownerDocument, win = doc.defaultView, m = doc.createElement('div');
    m.className = 'dcm vc-menu';
    m.setAttribute('role', 'menu');
    m.setAttribute('aria-label', 'Assign ' + c.name + ' to');
    m.innerHTML = registeredProjects().map(p => `<button type="button" role="menuitem" class="ov-item dcm-item" data-id="${esc(p.id)}">${esc(p.name)}</button>`).join('')
      || `<div class="dcm-empty">${esc(nounText('There is no {project} yet.'))}</div>`;
    doc.body.appendChild(m);
    const r = b.getBoundingClientRect();
    docsMenuPlace(m, { left: r.left, right: r.left + m.offsetWidth, top: r.top, bottom: r.bottom });
    b.setAttribute('aria-expanded', 'true');
    const away = e => { if (!m.contains(e.target) && !b.contains(e.target)) menuOff(); };
    const off = () => {
      menuOff = null;
      m.remove();
      b.removeAttribute('aria-expanded');
      doc.removeEventListener('pointerdown', away, true);
      doc.removeEventListener('scroll', scrolled, true);
      win.removeEventListener('resize', off);
      win.removeEventListener('blur', off);
    };
    const scrolled = e => { if (!m.contains(e.target)) off(); };
    off.id = c.id;
    menuOff = off;
    doc.addEventListener('pointerdown', away, true);
    doc.addEventListener('scroll', scrolled, true);
    win.addEventListener('resize', off);
    win.addEventListener('blur', off);
    m.onkeydown = e => {
      const all = [...m.querySelectorAll('.dcm-item')], i = all.indexOf(doc.activeElement);
      if (e.key === 'Escape' || e.key === 'Tab') { e.preventDefault(); e.stopPropagation(); off(); b.focus(); }
      else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && all.length) {
        e.preventDefault();
        all[(i + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length].focus();
      }
    };
    m.onclick = e => {
      const it = e.target.closest('.dcm-item');
      if (!it) return;
      off();
      write(c, '/api/captures/change', { id: c.id, project: it.dataset.id }, 'Moved to ' + it.textContent);
    };
    const first = m.querySelector('.dcm-item');
    if (first) first.focus({ preventScroll: true });
  }
  function click(e) {
    const b = e.target.closest('[data-vc]');
    if (!b || b.disabled) return;
    const act = b.dataset.vc;
    if (act === 'fold') { unfolded = !unfolded; draw(); return; }
    const c = (rows || []).find(x => x.id === b.closest('.vc-row').dataset.id);
    if (!c) return;
    if (act === 'show') show();
    else if (act === 'delete') remove(c);
    else if (act === 'assign') assign(c, b);
    else if (act === 'read') read(c);
    else if (act === 'page') makePage(c);
    else if (act === 'open') window.open(FileLinks.href(c.page.path), '_blank', 'noopener');
    else if (act === 'install') install(c);
    else if (act === 'uninstall') write(c, '/api/captures/tools', { do: 'cancel' });
    else if (act === 'again') write(c, '/api/captures/read', { id: c.id });
    // Without a count it finishes with what the hub has.
    else if (act === 'finish') finish(c);
  }

  document.addEventListener('visibilitychange', sync);
  window.addEventListener('cd-noun', () => { if (shown()) draw(); });
  window.Captures = { sync, record };
  sync();
})();

// The recorder: a window of its own that records one browser tab and, if asked,
// the microphone (docs/captures.md). The page is capture.html; the pieces go
// to the hub through capture-send.js. Tab left, microphone right, one file.
(function () {
'use strict';
const $ = id => document.getElementById(id);
const VIDEO = { displaySurface: 'browser', width: { ideal: 1920 }, height: { ideal: 1080 }, frameRate: { ideal: 15 } };
const TAB_SOUND = { echoCancellation: false, noiseSuppression: false, autoGainControl: false, suppressLocalAudioPlayback: false };
const TYPES = ['video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus'];
const BITS = { videoBitsPerSecond: 1500000, audioBitsPerSecond: 128000 };
const PIECE_MS = 1000, LAG = 0.7, MIC = 'cd-capture-mic';
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

let phase = 'ready';            // ready, starting, recording, sending, saved, no
let project = new URLSearchParams(location.search).get('project') || '';
let projects = [];
let cap = null;                 // the capture on the hub
let send = null, rec = null, began = 0, length = 0;
let streams = [], sound = null, muted = false;
let meet = null;                // what Meet's mute button says: muted, on, unknown; null: no Meet call seen
let gated = false;              // the voice is held back until the first look at the picture says whether Meet is muted
let meetSure = null;            // its last sure answer
let here = false;               // the button here was pressed, so Meet no longer decides
const notes = new Map();        // what the notices say: key -> {cls, head, text}

// ---- words ----
const pad = n => String(n).padStart(2, '0');
function clock(s) {
  s = Math.floor(s);
  const h = Math.floor(s / 3600);
  return (h ? h + ':' : '') + pad(Math.floor(s / 60) % 60) + ':' + pad(s % 60);
}
const howLong = s => s < 60 ? Math.round(s) + ' s' : s < 3570 ? Math.round(s / 60) + ' min'
  : Math.floor(Math.round(s / 60) / 60) + ' h ' + Math.round(s / 60) % 60 + ' min';
const mb = b => b < 1e9 ? Math.max(1, Math.round(b / 1e6)) + ' MB' : (b / 1e9).toFixed(1) + ' GB';
const gb = b => (b / 1e9).toFixed(1) + ' GB';
const pieces = n => n === 1 ? '1 piece' : n + ' pieces';
function nameNow() {
  const d = new Date();
  return `Capture of ${d.getDate()} ${MONTHS[d.getMonth()]}, ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// ---- drawing ----
const ORDER = ['stop', 'short', 'link', 'store', 'black', 'mic', 'choose', 'project', 'earlier'];
function noteBox(n) {
  const d = document.createElement('div');
  d.className = 'note ' + n.cls;
  if (n.head) { const b = document.createElement('b'); b.textContent = n.head; d.append(b, ' '); }
  d.append(n.text || '');
  return d;
}
// Only when something changed: a screen reader says every change.
function fill(box, want) {
  if (box.innerHTML !== want.map(d => d.outerHTML).join('')) box.replaceChildren(...want);
}
function note(key, cls, head, text) {
  if (!head && !text) notes.delete(key); else notes.set(key, { cls, head, text });
  fill($('notes'), ORDER.filter(k => notes.has(k)).map(k => noteBox(notes.get(k))));
}
function draw() {
  const on = phase === 'recording', after = phase === 'sending' || phase === 'saved';
  $('v-ready').hidden = !(phase === 'ready' || phase === 'starting');
  $('v-rec').hidden = !on;
  $('v-saved').hidden = !after;
  $('no-btns').hidden = phase !== 'no';
  $('close-row').hidden = phase !== 'saved';
  $('project-row').hidden = phase === 'no';
  $('go').disabled = $('mic').disabled = phase === 'starting';
  const p = projects.find(x => x.id === project);
  document.title = ({ recording: 'Recording', sending: 'Sending', saved: 'Saved' }[phase] || 'New Video Capture')
    + (p && !after ? ' · ' + p.name : '');
  if (after) {
    $('name').textContent = cap.name;
    $('sent').textContent = phase === 'saved' ? 'Sent' : 'Sending';
    $('sent').className = 'loz' + (phase === 'saved' ? ' ok' : '');
    $('size').textContent = phase === 'saved' ? howLong(cap.length || length) + ' · ' + mb(cap.size || send.view().bytes)
      : percent() + '% sent. Keep this window open.';
  }
  drawMute();
}
function drawMute() {
  $('mic-row').hidden = $('mute').hidden = !(sound && sound.mic);
  $('mic-row').classList.toggle('off', muted);
  $('mic-name').textContent = muted ? (meet && !here ? 'Muted in Meet' : 'Muted here') : 'My microphone';
  $('mute').classList.toggle('on', muted);
  $('mute-t').textContent = muted ? 'Unmute' : 'Mute';
  $('mute-bar').setAttribute('visibility', muted ? 'visible' : 'hidden');
  const live = phase === 'recording' && meet;
  $('follow').hidden = !(live && here);
  fill($('meet-note'), live ? [noteBox(meetNote())] : []);
}
function meetNote() {
  if (here) return { cls: '', text: `You ${muted ? '' : 'un'}muted here, so Meet no longer decides.` };
  if (meet === 'unknown') {
    return { cls: 'warn', head: "Cannot see Meet's mute button.",
             text: `Keeping the last answer: ${muted ? '' : 'not '}muted. Use ${muted ? 'Unmute' : 'Mute'} here to be sure.` };
  }
  return { cls: '', text: 'Follows the mute button in Meet.' + (muted ? ' Your voice is not recorded.' : '') };
}
function percent() {
  const v = send.view();
  return v.bytes ? Math.min(100, Math.floor(100 * v.bytesSent / v.bytes)) : 0;
}

// ---- the project ----
function drawProjects() {
  const s = $('project');
  if (project && projects.length && !projects.some(p => p.id === project)) project = '';
  s.replaceChildren(new Option('Unassigned', ''), ...projects.map(p => new Option(p.name, p.id)));
  s.value = project;
}
async function loadProjects() {
  try {
    const r = await fetch('/api/projects', { cache: 'no-store' });
    const all = (await r.json()).projects || [];
    projects = all.filter(p => p.registered).map(p => ({ id: p.id, name: p.name }))
      .sort((a, b) => a.name.localeCompare(b.name));
  } catch (e) { setTimeout(loadProjects, 5000); return; }
  drawProjects();
  draw();
}
async function pickProject() {
  const was = project;
  project = $('project').value;
  draw();
  if (!cap) return;
  const r = await CaptureSend.ask('/api/captures/change', { id: cap.id, project }, true);
  if (r.status === 200) { note('project'); return; }
  project = was;
  $('project').value = was;
  note('project', 'warn', nounText('The {project} was not changed.'), r.body.message || 'The hub does not answer. Try again.');
  draw();
}

// ---- the microphone's switch: as it was left last ----
function micStored() { try { return localStorage.getItem(MIC); } catch (e) { return null; } }
let micOn = micStored() !== '0';
function drawMic(changed) {
  $('mic').setAttribute('aria-checked', String(micOn));
  const was = micStored();
  $('mic-hint').textContent = changed ? (micOn ? 'Records your voice along with the tab' : 'Your voice is not recorded')
    : was === null ? 'On the first time, then as you left it'
    : micOn ? 'On, because it was on last time' : 'Off, because it was off last time';
}

// ---- what stops it before it starts ----
function no(head, text, buttons) {
  phase = 'no';
  note('stop', 'bad', head, text);
  $('no-btns').replaceChildren(...buttons.map(([label, go]) => {
    const b = document.createElement(typeof go === 'string' ? 'a' : 'button');
    b.className = 'btn';
    b.textContent = label;
    if (typeof go === 'string') { b.href = go; b.target = go.startsWith('http') ? '_self' : '_blank'; } else { b.type = 'button'; b.onclick = go; }
    return b;
  }));
  draw();
}
function diskFull(text) {
  no('The disk is nearly full.', text, [['Check again', check], ['See disk space', '/#settings-prune']]);
}
async function check() {
  let room = null;
  try { const r = await fetch('/api/captures/room', { cache: 'no-store' }); if (r.ok) room = await r.json(); } catch (e) {}
  if (!isSecureContext) {
    const at = room && room.https && `https://${room.https}/recorder${project ? '?project=' + encodeURIComponent(project) : ''}`;
    const port = location.port ? ':' + location.port : '';
    no('This address cannot record.', 'Chrome records only on https or on the machine itself. This window was opened on plain http.'
      + (at ? '' : ` Open the dashboard on the hub's own machine, at http://localhost${port}, and record there.`),
       at ? [['Open the https address', at]] : []);
    return;
  }
  const chrome = /Chrome\/\d/.test(navigator.userAgent) && !/Mobile|Android/.test(navigator.userAgent);
  if (!chrome || !navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia || !window.MediaRecorder
      || !TYPES.some(t => MediaRecorder.isTypeSupported(t))) {
    no('This browser cannot record.', 'Open the dashboard in Chrome or Edge on a computer, and record there.', []);
    return;
  }
  if (room && !room.enough) {
    diskFull(`${gb(room.free)} is free where captures are kept, and a start needs ${gb(room.need)}. `
      + 'An hour of video takes about 0.5 GB, and some room must stay free.');
    return;
  }
  note('stop');
  phase = 'ready';
  draw();
}

// ---- recording ----
function level(an, buf) {
  an.getFloatTimeDomainData(buf);
  let top = 0;
  for (const x of buf) top = Math.max(top, Math.abs(x));
  return top ? Math.max(0, Math.min(1, 1 + 20 * Math.log10(top) / 60)) : 0;   // -60 dB to 0 dB
}
function joinSound(tab, mic) {
  const ctx = new AudioContext(), join = ctx.createChannelMerger(2), out = ctx.createMediaStreamDestination();
  const s = { ctx, out, mic: null, gain: null, late: null, buf: new Float32Array(8192) };
  const side = (stream, n, ...via) => {
    const one = ctx.createGain(), an = ctx.createAnalyser();
    one.channelCount = 1;
    one.channelCountMode = 'explicit';
    an.fftSize = 8192;           // 170 ms: no sound falls between two looks (tick, 100 ms)
    ctx.createMediaStreamSource(stream).connect(one);
    one.connect(an);
    let end = one;
    for (const node of via) end = end.connect(node);
    end.connect(join, 0, n);
    return an;
  };
  s.tab = side(new MediaStream(tab), 0);
  if (mic) {
    // The voice reaches the mute LAG seconds late once a Meet call is seen (setMute).
    const late = ctx.createDelay(1), mute = ctx.createGain();
    s.mic = side(mic, 1, late, mute);
    s.gain = mute.gain;
    s.gain.value = 0;           // gated
    s.late = late.delayTime;
  }
  join.connect(out);
  return s;
}
function letGo() {
  for (const s of streams) s.getTracks().forEach(t => t.stop());
  streams = [];
  if (sound) sound.ctx.close().catch(() => {});
}
function back(key, head, text) {
  letGo();
  sound = null;
  phase = 'ready';
  note(key, 'warn', head, text);
  draw();
}
async function start() {
  if (phase !== 'ready') return;
  phase = 'starting';
  note('choose');
  note('mic');
  draw();
  try { localStorage.setItem(MIC, micOn ? '1' : '0'); } catch (e) {}
  // Chrome brings the chosen tab to the front. Not while it still has to ask for
  // the microphone here: that question would be hidden behind the tab.
  const asks = micOn && micAllowed !== 'granted';
  let tab;
  try {
    const more = {};
    if (asks && window.CaptureController && CaptureController.prototype.setFocusBehavior) {
      more.controller = new CaptureController();
      more.controller.setFocusBehavior('no-focus-change');
    }
    tab = await navigator.mediaDevices.getDisplayMedia({ video: VIDEO, audio: TAB_SOUND, selfBrowserSurface: 'exclude',
      systemAudio: 'include', surfaceSwitching: 'exclude', monitorTypeSurfaces: 'exclude', ...more });
  } catch (e) {
    if (e.name === 'NotAllowedError' && !/system/i.test(e.message)) back('choose', 'No tab was chosen.', 'Nothing was recorded.');
    else back('choose', 'Chrome could not share the tab.', 'If your computer asks, allow Chrome to record the screen in its system settings, then try again.');
    return;
  }
  streams.push(tab);
  const picture = tab.getVideoTracks()[0], kind = picture.getSettings().displaySurface;
  if (kind && kind !== 'browser') { back('choose', 'That was not a tab.', 'Choose a tab, not a window or the whole screen.'); return; }
  if (!tab.getAudioTracks().length) {
    back('choose', "The tab's sound was not shared.", 'Choose the tab again and leave "Also share tab audio" on.');
    return;
  }
  let mic = null;
  if (micOn) {
    try { mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } }); }
    catch (e) {
      const none = e.name === 'NotFoundError';
      back('mic', none ? 'No microphone was found.' : 'Chrome may not use the microphone.',
           (none ? 'Connect one' : e.name === 'NotAllowedError' ? 'Allow it beside the address, or in your system settings'
             : 'Another program may hold it. Close that') + ', or switch it off here. Then choose the tab again.');
      return;
    }
    streams.push(mic);
  }
  const type = TYPES.find(t => MediaRecorder.isTypeSupported(t));
  const r = await CaptureSend.ask('/api/captures/start', { name: nameNow(), project, type }, true);
  if (r.status !== 200) {
    if (r.body.error === 'disk_full') { letGo(); diskFull(r.body.message); return; }
    back('choose', 'The recording did not start.', r.body.message || 'The hub does not answer. Try again.');
    return;
  }
  cap = r.body.capture;
  // Changed while the hub was starting it.
  if ($('project').value !== cap.project) pickProject();
  try {
    send = await CaptureSend.open(cap.id, cap.pieceMax, sent);
    sound = joinSound(tab.getAudioTracks(), mic);
    await sound.ctx.resume();
    if (picture.readyState === 'ended') throw new Error('The tab was closed.');
    rec = new MediaRecorder(new MediaStream([picture, ...sound.out.stream.getAudioTracks()]), { mimeType: type, ...BITS });
    rec.ondataavailable = e => { if (e.data.size) { length = now(); send.add(e.data, length); } else send.kick(); tell(); };
    rec.onstop = stopped;
    rec.onerror = () => { note('mic', 'warn', 'The recording ended early.', 'Chrome stopped it. What was recorded is kept.'); };
    picture.addEventListener('ended', stop);
    if (mic) mic.getAudioTracks()[0].addEventListener('ended', () => {
      if (phase === 'recording') note('mic', 'warn', 'The microphone is gone.', 'The tab is still recorded, your voice is not.');
    });
    rec.start(PIECE_MS);
  } catch (e) {
    const id = cap.id;
    cap = null;
    send = null;
    back('choose', 'The recording did not start.', String(e.message || e));
    CaptureSend.ask('/api/captures/delete', { id, what: 'all' }, true);
    return;
  }
  began = performance.now();
  muted = here = false;
  meet = meetSure = null;
  gated = !!mic;
  if (gated) setTimeout(() => { if (gated) setMeet('none'); }, 3000);
  phase = 'recording';
  draw();
  drawProjects();
  watch(picture);
  tick();
}
const now = () => (performance.now() - began) / 1000;
let ticker = 0;
function tick() {
  if (phase !== 'recording') return;
  $('time').textContent = clock(now());
  const put = (el, an) => { el.style.transform = `translateX(${Math.round(100 * level(an, sound.buf)) - 100}%)`; };
  put($('lv-tab'), sound.tab);
  if (sound.mic) { if (muted) $('lv-mic').style.transform = 'translateX(-100%)'; else put($('lv-mic'), sound.mic); }
  clearTimeout(ticker);
  ticker = setTimeout(tick, 100);
}
function watch(picture) {
  try {
    const own = picture.clone();
    streams.push(new MediaStream([own]));
    const frames = new MediaStreamTrackProcessor({ track: own, maxBufferSize: 1 }).readable;
    const w = new Worker('/static/capture-watch.js');
    w.onmessage = e => {
      if (e.data.black && phase === 'recording') {
        note('black', 'warn', 'The picture is black.', 'Copy-protected video cannot be recorded. Its sound may be missing too.');
      } else if (e.data.black === false) note('black');
      if (e.data.meet) setMeet(e.data.meet);
    };
    // It broke: say that Meet cannot be seen, if it was followed.
    w.onerror = () => setMeet(meet ? 'unknown' : 'none');
    w.postMessage({ frames, meet: !!sound.mic }, [frames]);
  } catch (e) { setMeet('none'); }      // only the notice is lost, and Meet is not followed
}
// Meet's button is read up to half a second after it was pressed. So in a call the
// voice waits LAG seconds before the mute: a mute in Meet cuts off what still waits,
// and everything else (a press here, an unmute) counts from its own moment on.
function setMute(on, cut) {
  const t = sound.ctx.currentTime;
  muted = on;
  if (gated) { drawMute(); return; }
  if (cut) {
    sound.gain.cancelScheduledValues(t);
    sound.gain.setValueAtTime(0, t);
  }
  if (!(cut && on)) sound.gain.setValueAtTime(on ? 0 : 1, t + (meet ? LAG : 0));
  drawMute();
}
function setMeet(state) {
  if (phase !== 'recording' || !sound.mic) return;
  if (state === 'none') {       // no call in the picture, so far
    gated = false;
    setMute(muted);
    return;
  }
  gated = false;
  const first = !meet;
  meet = state;
  if (state !== 'unknown') meetSure = state;
  if (first) {                  // from now on the voice waits; what came before is in the file already
    sound.late.setValueAtTime(LAG, sound.ctx.currentTime);
    setMute(here ? muted : state === 'muted', true);
  } else if (!here && (meetSure === 'muted') !== muted) setMute(!muted, !muted);
  else drawMute();
}
function follow() {
  here = false;
  const on = meetSure === 'muted';
  if (on !== muted) setMute(on, on); else drawMute();
}
function stop() {
  if (phase !== 'recording') return;
  length = now();
  phase = 'sending';
  note('black');
  if (rec.state !== 'inactive') rec.stop();
  draw();
  tell();
}
async function stopped() {
  if (phase === 'recording') { length = now(); phase = 'sending'; }
  letGo();
  draw();
  let got = null, why = '';
  try { got = await send.finish(Math.round(length * 10) / 10); }
  catch (e) { why = 'What has arrived is kept: finish it in the Video captures panel.'; }
  if (!got) {
    why = why || send.view().message;
    no(why ? 'The recording could not be finished.' : 'The recording is gone.', why || 'It was deleted while it was being sent.', []);
    tell();
    return;
  }
  cap = got;
  phase = 'saved';
  note('link');
  note('store');
  const lost = send.view().dropped + (cap.lost || 0);
  if (lost) {
    note('short', 'warn', send.view().closed ? CLOSED : 'Part of the recording is missing.',
         `About ${lost === 1 ? '1 second' : lost + ' seconds'} of it ${lost === 1 ? 'is' : 'are'} not in the video.`);
  }
  draw();
  tell();
}
const CLOSED = 'This recording was finished from another window.';
function sent(v) {
  if (v.closed && phase === 'recording') {
    note('short', 'warn', CLOSED, 'Nothing can be added to it, so the recorder stopped. Start a new one to go on.');
    stop();
  }
  if (v.unsafe && phase === 'recording') {
    note('store', 'warn', 'This browser cannot keep a copy.', 'What is not sent yet is lost if this window closes. Keep it open.');
  }
  if (v.state === 'offline') {
    note('link', 'warn', v.waiting ? `Connection lost. ${pieces(v.waiting)} wait${v.waiting === 1 ? 's' : ''} here.` : 'Connection lost.',
         (phase === 'recording' ? 'Recording goes on. They are' : 'The rest is') + ' sent when the hub is back. Keep this window open.');
  } else if (v.state === 'refused') {
    note('link', 'warn', `The hub cannot take the recording now. ${pieces(v.waiting)} wait${v.waiting === 1 ? 's' : ''} here.`,
         (v.message ? v.message + ' ' : '') + 'It is tried again. Keep this window open.');
  } else if (v.state === 'store') {
    note('link', 'warn', `This browser cannot read what it kept. ${pieces(v.waiting)} wait${v.waiting === 1 ? 's' : ''} here.`,
         'It is tried again. Keep this window open.');
  } else if (v.state === 'gone') {
    note('link');
    if (phase === 'recording') stop();
  } else note('link');
  if (phase === 'sending') draw();
}

// ---- the panel hears how it goes (index.html's Video captures) ----
const air = window.BroadcastChannel ? new BroadcastChannel('ensemble-capture') : null;
function tell() {
  if (!air || !cap || phase === 'ready' || phase === 'no') return;
  air.postMessage({ id: cap.id, phase, seconds: Math.floor(phase === 'recording' ? now() : length), percent: send ? percent() : 0 });
}
if (air) air.onmessage = e => { if (e.data && e.data.ask) tell(); };
// The dashboard asks this before it opens the recorder anew.
window.captureBusy = () => ['starting', 'recording', 'sending'].includes(phase);

// ---- the page ----
let micAllowed = '', earlier = 0;
if (navigator.permissions) {
  navigator.permissions.query({ name: 'microphone' }).then(p => {
    micAllowed = p.state;
    p.onchange = () => { micAllowed = p.state; };
  }).catch(() => {});
}
$('project').onchange = pickProject;
$('mic').onclick = () => { micOn = !micOn; drawMic(true); };
$('go').onclick = start;
$('mute').onclick = () => { here = true; setMute(!muted); };
$('follow').onclick = follow;
$('stop').onclick = stop;
$('close').onclick = () => { window.close(); };
addEventListener('beforeunload', e => { if (window.captureBusy() || earlier) e.preventDefault(); });
addEventListener('online', () => send && send.now());
addEventListener('cd-noun', () => { applyNouns(); draw(); });
applyNouns();
drawProjects();
drawMic();
draw();
loadProjects();
check();
CaptureSend.resume().then(async all => {
  const rest = all.filter(r => r.done);
  if (!rest.length) return;
  earlier = rest.length;
  note('earlier', '', 'An earlier recording is still being sent.', 'Keep this window open.');
  const late = (await Promise.all(rest.map(r => r.done))).reduce((n, r) => n + r.dropped, 0);
  earlier = 0;
  if (late) note('earlier', 'warn', 'An earlier recording is shorter than it was.', `It was already finished when its last ${late === 1 ? 'second' : late + ' seconds'} came.`);
  else note('earlier');
}).catch(() => {});
})();

// Reads from a picture of a Google Meet call whether its microphone button is
// crossed out (docs/captures.md). It finds the red leave button low in the
// picture, then the microphone's SHAPE to the left of it, with the camera next
// to it: colours and places change with Meet's look and the window. It says
// unknown rather than guess. Canvases only, so it runs in the worker
// (capture-watch.js) and in a page alike.
//
// The outlines are Google's Material Symbols and Icons, Apache License 2.0
// (https://github.com/google/material-design-icons): each icon plain and filled, in several weights.
'use strict';
const ICONS = {
  mic: [
    'M395-435q-35-35-35-85v-240q0-50 35-85t85-35q50 0 85 35t35 85v240q0 50-35 85t-85 35q-50 0-85-35Zm85-205Zm-40 520v-123q-104-14-172-93t-68-184h80q0 83 58.5 141.5T480-320q83 0 141.5-58.5T680-520h80q0 105-68 184t-172 93v123h-80Zm68.5-371.5Q520-503 520-520v-240q0-17-11.5-28.5T480-800q-17 0-28.5 11.5T440-760v240q0 17 11.5 28.5T480-480q17 0 28.5-11.5Z',
    'M395-435q-35-35-35-85v-240q0-50 35-85t85-35q50 0 85 35t35 85v240q0 50-35 85t-85 35q-50 0-85-35Zm45 315v-123q-104-14-172-93t-68-184h80q0 83 58.5 141.5T480-320q83 0 141.5-58.5T680-520h80q0 105-68 184t-172 93v123h-80Z',
    'M409.04-449.04Q380-478.08 380-520v-240q0-41.92 29.04-70.96Q438.08-860 480-860q41.92 0 70.96 29.04Q580-801.92 580-760v240q0 41.92-29.04 70.96Q521.92-420 480-420q-41.92 0-70.96-29.04ZM480-640Zm-30 510v-131.85q-99-11.31-164.5-84.92Q220-420.39 220-520h60q0 83 58.5 141.5T480-320q83 0 141.5-58.5T680-520h60q0 99.61-65.5 173.23Q609-273.16 510-261.85V-130h-60Zm58.5-361.5Q520-503 520-520v-240q0-17-11.5-28.5T480-800q-17 0-28.5 11.5T440-760v240q0 17 11.5 28.5T480-480q17 0 28.5-11.5Z',
    'M379.74-415.26q-41.22-41.27-41.22-100.22v-236.04q0-58.95 41.28-100.22Q421.09-893 480.07-893q58.97 0 100.19 41.26 41.22 41.27 41.22 100.22v236.04q0 58.95-41.28 100.22Q538.91-374 479.93-374q-58.97 0-100.19-41.26ZM480-633.78ZM431.52-85.52v-125.26q-113.61-15.13-187.26-102.11-73.65-86.98-73.65-202.59h97.52q0 88.09 62.01 149.98 62 61.89 149.97 61.89 87.98 0 149.87-61.97t61.89-149.9h97.52q0 115.74-73.65 202.66-73.65 86.91-187.26 102.04v125.26h-96.96Zm73.87-404.68q10.09-10.2 10.09-25.28v-236.04q0-15.08-10.09-25.28Q495.3-787 480-787t-25.39 10.2q-10.09 10.2-10.09 25.28v236.04q0 15.08 10.09 25.28Q464.7-480 480-480t25.39-10.2Z',
  ],
  mic_off: [
    'm710-362-58-58q14-23 21-48t7-52h80q0 44-13 83.5T710-362ZM480-594Zm112 112-72-72v-206q0-17-11.5-28.5T480-800q-17 0-28.5 11.5T440-760v126l-80-80v-46q0-50 35-85t85-35q50 0 85 35t35 85v240q0 11-2.5 20t-5.5 18ZM440-120v-123q-104-14-172-93t-68-184h80q0 83 57.5 141.5T480-320q34 0 64.5-10.5T600-360l57 57q-29 23-63.5 39T520-243v123h-80Zm352 64L56-792l56-56 736 736-56 56Z',
    'm710-362-58-58q14-23 21-48t7-52h80q0 44-13 83.5T710-362ZM592-482 360-714v-46q0-50 35-85t85-35q50 0 85 35t35 85v240q0 11-2.5 20t-5.5 18ZM440-120v-124q-104-14-172-92.5T200-520h80q0 83 58.5 141.5T480-320q34 0 64.5-10.5T600-360l57 57q-29 23-63.5 38.5T520-244v124h-80Zm352 64L56-792l56-56 736 736-56 56Z',
    'm689.61-392.77-44.15-44.92q9.77-17.23 15.04-38.2 5.27-20.96 5.27-44.11h60q0 37.08-9.54 68.5t-26.62 58.73ZM465.77-618.23Zm95.07 95.46-55.07-55.08V-760q0-17-11.5-28.5t-28.5-11.5q-17 0-28.5 11.5t-11.5 28.5v101.38l-60-60V-760q0-41.92 29.04-70.96Q423.85-860 465.77-860q41.92 0 70.96 29.04 29.04 29.04 29.04 70.96v213.84q0 6.77-1.54 12.31-1.54 5.54-3.39 11.08ZM435.77-130v-131.85q-99-11.31-164.5-84.92-65.5-73.62-65.5-173.23h60q0 83 57.88 141.5Q381.54-320 465.77-320q38.61 0 72.58-13.77 33.96-13.77 60.11-38.15l42.77 42.76q-29 27.24-66 45.16-37 17.92-79.46 22.15V-130h-60Zm358.92 38.61L67.15-818.93l42.16-42.15 727.54 727.54-42.16 42.15Z',
    'm745.05-353.52-71.57-71.57q11.17-20.17 16.48-42.06 5.3-21.89 5.3-48.33h96.96q0 44-11.87 85.48-11.87 41.48-35.3 76.48ZM482.83-616.61Zm135.74 135.74-99.7-100.26v-170.39q0-14.74-10.37-25.11T482.83-787q-15.31 0-25.39 10.37-10.09 10.37-10.09 25.11v99.43L346.43-753v-26.22q7.35-46.61 45.74-80.19Q430.57-893 482.83-893q59.04 0 100.54 41.22 41.5 41.21 41.5 100.26v236.04q0 9.87-1.93 18.87-1.94 9-4.37 15.74ZM434.35-85.52v-125.26q-113.61-15.13-187.26-102.04-73.66-86.92-73.66-202.66h97.53q0 88.09 61.45 149.98 61.46 61.89 150.42 61.89 39.08 0 74.11-13.32 35.02-13.33 62.28-36.85l70 70q-32.39 28.65-72.26 47.76-39.87 19.11-85.66 25.24v125.26h-96.95Zm354.82 25-736-736 61.66-61.65 736 736-61.66 61.65Z',
  ],
  videocam: [
    'M160-160q-33 0-56.5-23.5T80-240v-480q0-33 23.5-56.5T160-800h480q33 0 56.5 23.5T720-720v180l160-160v440L720-420v180q0 33-23.5 56.5T640-160H160Zm0-80h480v-480H160v480Zm0 0v-480 480Z',
    'M160-160q-33 0-56.5-23.5T80-240v-480q0-33 23.5-56.5T160-800h480q33 0 56.5 23.5T720-720v180l160-160v440L720-420v180q0 33-23.5 56.5T640-160H160Z',
    'M181.92-180q-30.3 0-51.3-21-21-21-21-51.31v-455.38q0-30.31 21-51.31 21-21 51.3-21h455.39q30.3 0 51.3 21 21 21 21 51.31v183.08l140.77-140.77v370.76L709.61-435.39v183.08q0 30.31-21 51.31-21 21-51.3 21H181.92Zm0-60h455.39q5.38 0 8.84-3.46 3.47-3.46 3.47-8.85v-455.38q0-5.39-3.47-8.85-3.46-3.46-8.84-3.46H181.92q-5.38 0-8.84 3.46t-3.46 8.85v455.38q0 5.39 3.46 8.85t8.84 3.46Zm-12.3 0v-480 480Z',
    'M166.78-140.78q-44.3 0-75.15-30.85-30.85-30.85-30.85-75.15v-466.44q0-44.3 30.85-75.15 30.85-30.85 75.15-30.85h466.44q44.3 0 75.15 30.85 30.85 30.85 30.85 75.15V-540l160-160v440l-160-160v173.22q0 44.3-30.85 75.15-30.85 30.85-75.15 30.85H166.78Zm0-106h466.44v-466.44H166.78v466.44Zm0 0v-466.44 466.44Z',
  ],
  videocam_off: [
    'M880-260 720-420v67l-80-80v-287H353l-80-80h367q33 0 56.5 23.5T720-720v180l160-160v440ZM822-26 26-822l56-56L878-82l-56 56ZM498-575ZM382-464ZM160-800l80 80h-80v480h480v-80l80 80q0 33-23.5 56.5T640-160H160q-33 0-56.5-23.5T80-240v-480q0-33 23.5-56.5T160-800Z',
    'M880-260 720-420v67L273-800h367q33 0 56.5 23.5T720-720v180l160-160v440ZM822-26 26-822l56-56L878-82l-56 56ZM160-800l560 560q0 33-23.5 56.5T640-160H160q-33 0-56.5-23.5T80-240v-480q0-33 23.5-56.5T160-800Z',
    'M851.54-294.62 710.77-435.39v75.85l-60-60v-288.15q0-5.39-3.46-8.85t-8.85-3.46H350.31l-60-60h348.15q30.31 0 51.31 21 21 21 21 51.31v183.08l140.77-140.77v370.76ZM798.92-73.7 61.39-811.23l42.15-42.15 737.53 737.53-42.15 42.15ZM502.23-568.08Zm-102.15 96.39ZM177.69-779.23 236.92-720h-53.84q-5.39 0-8.85 3.46t-3.46 8.85v455.38q0 5.39 3.46 8.85t8.85 3.46h455.38q5.39 0 8.85-3.46t3.46-8.85v-53.84L710-246.92q-1.92 28-22.35 47.46Q667.23-180 638.46-180H183.08q-30.31 0-51.31-21-21-21-21-51.31v-455.38q0-28.77 19.46-49.19 19.46-20.43 47.46-22.35Z',
    'm899.22-260-160-160v75.48l-106-106v-262.7h-262.7l-106-106h368.7q44.3 0 75.15 30.85 30.85 30.85 30.85 75.15V-540l160-160v440ZM830.48-14.7 14.7-831.61l62.21-62.22L893.83-76.91 830.48-14.7ZM503.09-580.09ZM380.87-462.87ZM151.52-819.22l106 106h-90.74v466.44h466.44v-90.74l104.87 104.87q-4.52 39.22-34.24 65.54-29.72 26.33-70.63 26.33H166.78q-44.3 0-75.15-30.85-30.85-30.85-30.85-75.15v-466.44q0-40.35 26.33-70.35 26.32-30 65.54-34.52l-1.13-1.13Z',
  ],
};
const U = 48;                       // every strip is scaled so that a button is 48 px high
const LOW = 0.7, GAP = 0.05, SMALL = 16, CAM = 0.6;       // how alike the best icon must be, and how far ahead of the other
const cv = (w, h) => new OffscreenCanvas(Math.max(1, w), Math.max(1, h));
const big = cv(1, 1), bigX = big.getContext('2d', {willReadFrequently: true});
const strip = cv(1, 1), stripX = strip.getContext('2d', {willReadFrequently: true});
const cache = new Map();

function templates(h) {             // icons drawn at the size they have in the picture, then scaled alike
  const key = Math.min(U, Math.max(12, Math.round(h / 2) * 2));
  if (cache.has(key)) return cache.get(key);
  const out = [];
  for (const [kind, paths] of Object.entries(ICONS)) for (const p of paths) for (const s of [20, 22, 24, 26, 28]) {
    const n = Math.max(6, Math.round(s * key / U)), a = cv(n, n), ax = a.getContext('2d');
    ax.scale(n / 960, n / 960); ax.translate(0, 960); ax.fill(new Path2D(p));
    const b = cv(s, s), bx = b.getContext('2d', {willReadFrequently: true}); bx.imageSmoothingQuality = 'high'; bx.drawImage(a, 0, 0, s, s);
    const d = bx.getImageData(0, 0, s, s).data, t = new Float32Array(s * s); let m = 0, q = 0;
    for (let i = 0; i < t.length; i++) m += t[i] = d[i * 4 + 3];
    m /= t.length; for (let i = 0; i < t.length; i++) { t[i] -= m; q += t[i] * t[i]; }
    out.push({kind, s, t, q: Math.sqrt(q)});
  }
  cache.set(key, out); return out;
}

function redBlobs(px, W, H, y0) {   // red areas with the size and form of a button
  const g = Math.max(1, Math.floor((y0 + H) / 700)), w = Math.floor(W / g), h = Math.floor(H / g), m = new Uint8Array(w * h), out = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const i = (y * g * W + x * g) * 4, r = px[i], a = px[i + 1], b = px[i + 2];
    if (r > 165 && a < 115 && b < 115 && r - Math.max(a, b) > 80) m[y * w + x] = 1;
  }
  const st = [];
  for (let i = 0; i < m.length; i++) if (m[i] === 1) {
    let x0 = w, x1 = 0, ya = h, yb = 0, n = 0; st.push(i); m[i] = 2;
    while (st.length) {
      const j = st.pop(), x = j % w, y = (j - x) / w; n++;
      if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < ya) ya = y; if (y > yb) yb = y;
      if (x && m[j - 1] === 1) { m[j - 1] = 2; st.push(j - 1); } if (x < w - 1 && m[j + 1] === 1) { m[j + 1] = 2; st.push(j + 1); }
      if (y && m[j - w] === 1) { m[j - w] = 2; st.push(j - w); } if (y < h - 1 && m[j + w] === 1) { m[j + w] = 2; st.push(j + w); }
    }
    const bw = (x1 - x0 + 1) * g, bh = (yb - ya + 1) * g;
    if (bh >= 12 && bh <= Math.max(48, (y0 + H) * .13) && bw / bh > .75 && bw / bh < 2.6 && n * g * g / (bw * bh) > .5) out.push({x: x0 * g, y: ya * g, w: bw, h: bh});
  }
  return out.sort((a, b) => b.x - a.x).slice(0, 8);
}

function lookIn(b, W) {             // the row to the left of one red button: where is a microphone, and which
  const k = U / b.h, pad = 8, wide = Math.min(b.x, b.h * 24), w = Math.round(wide * k), h = U + 2 * pad;
  if (w < 40) return null;
  strip.width = w; strip.height = h; stripX.imageSmoothingQuality = 'high';
  stripX.drawImage(big, b.x - wide, b.y - pad / k, wide, b.h + 2 * pad / k, 0, 0, w, h);
  const d = stripX.getImageData(0, 0, w, h).data, g = new Float32Array(w * h);
  for (let i = 0; i < g.length; i++) g[i] = .3 * d[i * 4] + .59 * d[i * 4 + 1] + .11 * d[i * 4 + 2];
  const I = new Float64Array((w + 1) * (h + 1)), Q = new Float64Array(I.length), W1 = w + 1;
  for (let y = 0; y < h; y++) { let a = 0, q = 0; for (let x = 0; x < w; x++) { const v = g[y * w + x]; a += v; q += v * v; I[(y + 1) * W1 + x + 1] = I[y * W1 + x + 1] + a; Q[(y + 1) * W1 + x + 1] = Q[y * W1 + x + 1] + q; } }
  const sum = (J, x, y, s) => J[(y + s) * W1 + x + s] - J[y * W1 + x + s] - J[(y + s) * W1 + x] + J[y * W1 + x];
  const score = (T, x, y) => {
    const s = T.s; if (x < 0 || y < 0 || x + s > w || y + s > h) return 0;
    const a = sum(I, x, y, s), v = sum(Q, x, y, s) - a * a / (s * s); if (v < s * s * 144) return 0;
    let c = 0; for (let j = 0, i = 0; j < s; j++) { const r = (y + j) * w + x; for (let e = 0; e < s; e++, i++) c += T.t[i] * g[r + e]; }
    return Math.abs(c) / (Math.sqrt(v) * T.q);
  };
  const all = templates(b.h), rough = [];
  for (const T of all) if (T.s === 24) { const y0 = Math.round((h - T.s) / 2); for (let y = y0 - 4; y <= y0 + 4; y += 2) for (let x = 0; x + T.s <= w; x += 2) { const v = score(T, x, y); if (v > .4) rough.push([v, x + 12, y + 12]); } }
  rough.sort((p, q) => q[0] - p[0]);
  const spots = []; for (const r of rough) { if (spots.length === 6) break; if (!spots.some(p => Math.abs(p[1] - r[1]) < 14)) spots.push(r); }
  const mics = [], cams = [];
  for (const [, cx, cy] of spots) {
    const v = {mic: 0, mic_off: 0, videocam: 0, videocam_off: 0}; let at = 0, px = cx;
    for (const T of all) for (let dy = -3; dy <= 3; dy++) for (let dx = -3; dx <= 3; dx++) { const c = score(T, cx - T.s / 2 + dx, cy - T.s / 2 + dy); if (c > v[T.kind]) v[T.kind] = c; if (c > at) { at = c; px = cx + dx; } }
    if (Math.max(v.videocam, v.videocam_off) >= at) { if (at >= CAM) cams.push(px); continue; }   // it is the camera
    mics.push({at, px, on: v.mic, off: v.mic_off, x: b.x - wide + px / k, y: b.y + b.h / 2, h: b.h});
  }
  // Meet has the camera just to the right of the microphone. Without it another round icon could pass as a microphone.
  for (const m of mics) m.cam = cams.some(c => c - m.px > U * .6 && c - m.px < U * 4);
  return mics.sort((a, b) => b.cam - a.cam || b.at - a.at)[0] || null;
}

function readPicture(src, W, H) {   // -> {state: muted | on | unknown, why, ...}
  const y0 = Math.floor(H * .7), h = H - y0;
  if (big.width !== W || big.height !== h) { big.width = W; big.height = h; }
  bigX.drawImage(src, 0, y0, W, h, 0, 0, W, h);
  const blobs = redBlobs(bigX.getImageData(0, 0, W, h).data, W, h, y0), found = blobs.map(b => lookIn(b, W)).filter(f => f && f.at >= .5).sort((a, b) => b.cam - a.cam || b.at - a.at);
  if (!blobs.length) return {state: 'unknown', why: 'no red leave button in view'};
  if (!found.length) return {state: 'unknown', why: 'leave button in view, no microphone beside it', button: blobs[0].h};
  const say = f => f.h < SMALL || !f.cam || f.at < LOW || Math.abs(f.on - f.off) < GAP ? 'unknown' : f.off > f.on ? 'muted' : 'on';
  const f = found[0], state = say(f), r = {state, why: '', on: f.on, off: f.off, button: f.h, spot: {x: f.x, y: f.y, h: f.h}};
  if (state === 'unknown') r.why = f.h < SMALL ? 'buttons too small to read' : !f.cam ? 'no camera button beside the microphone' : f.at < LOW ? 'no clear microphone beside the leave button' : 'crossed and plain look too alike';
  else if (found.some(o => ![state, 'unknown'].includes(say(o)))) { r.state = 'unknown'; r.why = 'two microphones that disagree'; }
  return r;
}

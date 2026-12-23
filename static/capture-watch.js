// Looks at the picture being recorded, off the thread that records and sends
// (docs/captures.md). Gets a stream of the tab's frames, and says
//   {black: true} once the picture has been all black for a while, as copy-protected
//     video is, and {black: false} when it is not any more;
//   {meet: 'muted' | 'on' | 'unknown'} when asked to follow Meet and its microphone
//     button changed. {meet: 'none'} once, when the first looks found no button: until
//     one was read for sure the tab is not known to be a call.
'use strict';
const EVERY = 5000, LOOKS = 3;                   // the black picture
const FAST = 100, SLOW = 1000;                   // ms between two looks for Meet's button: in a call, and before one is seen
const HOLD = { muted: 150, on: 150, unknown: 400 };       // ms a new answer must last before it counts

const small = new OffscreenCanvas(64, 36), smallX = small.getContext('2d', { willReadFrequently: true });
let lookedAt = -Infinity, dark = 0, saidBlack = false;
function lookBlack(frame) {
  if (performance.now() - lookedAt < EVERY) return;
  lookedAt = performance.now();
  smallX.drawImage(frame, 0, 0, 64, 36);
  const d = smallX.getImageData(0, 0, 64, 36).data;
  let top = 0;
  for (let i = 0; i < d.length; i += 4) top = Math.max(top, d[i], d[i + 1], d[i + 2]);
  dark = top < 12 ? dark + 1 : 0;
  const black = dark >= LOOKS;
  if (black !== saidBlack) postMessage({ black });
  saidBlack = black;
}

let newest = null, timer = 0, nextAt = 0;        // the newest frame waits for its turn, older ones are dropped
let meet = null, cand = null, candAt = 0, sure = 0;
function settle() {
  sure = 0;
  meet = !meet && cand === 'unknown' ? 'none' : cand;
  postMessage({ meet });
  cand = null;
}
function lookMeet() {
  timer = 0;
  const f = newest, began = performance.now();
  newest = null;
  let state = 'unknown';
  try { state = readPicture(f, f.displayWidth, f.displayHeight).state; } catch (e) {} finally { f.close(); }
  const at = performance.now();
  if (state === (meet === 'none' ? 'unknown' : meet)) {
    cand = null;
    clearTimeout(sure);
    sure = 0;
  } else {
    if (state !== cand) { cand = state; candAt = began; clearTimeout(sure); sure = 0; }
    // A still page sends no new frame, so the clock confirms the answer, not a second frame.
    const left = HOLD[state] - (at - candAt);
    if (left <= 0) { clearTimeout(sure); settle(); } else if (!sure) sure = setTimeout(settle, left);
  }
  // Never more than half of one processor.
  nextAt = at + Math.max(meet !== 'none' || cand ? FAST : SLOW, at - began);
}
function forMeet(frame) {
  if (newest) newest.close();
  newest = frame;
  if (!timer) timer = setTimeout(lookMeet, Math.max(0, nextAt - performance.now()));
}

onmessage = async e => {
  const frames = e.data.frames.getReader();
  let meets = e.data.meet;
  if (meets) try { importScripts('/static/capture-meet.js'); } catch (x) { meets = false; }     // readPicture
  for (;;) {
    const { done, value } = await frames.read();
    if (done) return;
    try { lookBlack(value); } catch (x) {}
    if (meets) forMeet(value); else value.close();
  }
};

// Looks at the picture being recorded, off the thread that records and sends
// (docs/captures.md). Gets a stream of the tab's frames; says {black: true}
// once the picture has been all black for a while, as copy-protected video is,
// and {black: false} when it is not any more.
'use strict';
const EVERY = 5000, LOOKS = 3;
onmessage = async e => {
  const frames = e.data.frames.getReader();
  const c = new OffscreenCanvas(64, 36), g = c.getContext('2d', { willReadFrequently: true });
  let last = -Infinity, dark = 0, said = false;
  for (;;) {
    const { done, value } = await frames.read();
    if (done) return;
    try {
      if (performance.now() - last < EVERY) continue;
      last = performance.now();
      g.drawImage(value, 0, 0, 64, 36);
      const d = g.getImageData(0, 0, 64, 36).data;
      let top = 0;
      for (let i = 0; i < d.length; i += 4) top = Math.max(top, d[i], d[i + 1], d[i + 2]);
      dark = top < 12 ? dark + 1 : 0;
      const black = dark >= LOOKS;
      if (black !== said) postMessage({ black });
      said = black;
    } finally { value.close(); }
  }
};

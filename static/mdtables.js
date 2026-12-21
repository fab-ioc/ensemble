/* Markdown tables that scroll sideways (ED-477, P537).
 *
 * Each page's Markdown renderer wraps a table in <div class="md-tbl">, which
 * scrolls sideways when the table is wider than its place, so a cell keeps its
 * words whole instead of being squeezed a letter at a time. This marks the
 * wrapper with `more-r` while there is more of the table to its right and
 * `more-l` while there is more to its left; the page's CSS draws a fade (a
 * mask) at that edge. A table that fits gets neither class, so it looks as
 * before.
 *
 * MdTables.watch(doc) once per page: it marks the tables there, every table a
 * render adds later, and keeps the marks right on a scroll or a resize of the
 * table's place or of the table (a ResizeObserver on each wrapper and its
 * table, so a dock panel or a balloon that narrows counts as well as the
 * window). MdTables.mark(el) marks one now.
 */
(function () {
  'use strict';

  function mark(el) {
    const max = el.scrollWidth - el.clientWidth;
    const x = Math.abs(el.scrollLeft);
    const l = max > 1 && x > 1;
    const r = max > 1 && x < max - 1;
    if (el.classList.contains('more-l') !== l) el.classList.toggle('more-l', l);
    if (el.classList.contains('more-r') !== r) el.classList.toggle('more-r', r);
  }

  function each(node, fn) {
    if (!node || node.nodeType !== 1) return;
    if (node.classList.contains('md-tbl')) fn(node);
    const inner = node.getElementsByClassName('md-tbl');
    for (let i = 0; i < inner.length; i++) fn(inner[i]);
  }

  function watch(doc) {
    doc = doc || document;
    if (doc.__mdTables) return;
    doc.__mdTables = true;
    const win = doc.defaultView || window;
    const ro = win.ResizeObserver
      ? new win.ResizeObserver(list => {
        for (const e of list) { const w = e.target.closest('.md-tbl'); if (w) mark(w); }
      })
      : null;
    // The wrapper changes size with its place; the table inside it with its
    // cells (a link that becomes a file's name, a chip): either can change
    // whether there is more to see.
    const kids = el => { const t = el.firstElementChild; return t ? [el, t] : [el]; };
    const add = el => { if (ro) kids(el).forEach(k => ro.observe(k)); else mark(el); };
    const drop = el => { if (ro) kids(el).forEach(k => ro.unobserve(k)); };
    doc.addEventListener('scroll', e => {
      const t = e.target;
      if (t && t.nodeType === 1 && t.classList.contains('md-tbl')) mark(t);
    }, true);
    if (!ro) win.addEventListener('resize', () => each(doc.documentElement, mark));
    new win.MutationObserver(muts => {
      for (const m of muts) {
        for (const n of m.removedNodes) each(n, drop);
        for (const n of m.addedNodes) each(n, add);
      }
    }).observe(doc.documentElement, { childList: true, subtree: true });
    each(doc.documentElement, add);
  }

  window.MdTables = { watch, mark };
})();

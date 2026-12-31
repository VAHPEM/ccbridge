/* What a redraw must not take from the person: the click under way, and the elements that stay.
   A browser makes a click only when the pressed node is still where it was at the release: WebKit makes none when the node
   was replaced, taken out and put back, or got a new `textContent` (its `nodeValue` may change). So a part of the page
   drawn by a timer or by the server's news asks `hold` first; a list whose rows stay the same things is patched (`morph`). */
(function () {
  "use strict";
  const MAX_MS = 2000;                 // a press whose end is never heard holds a part back so long, not longer
  const MORPH_ATTRS = ["class", "role", "title", "href", "type", "data-k", "aria-label", "aria-hidden", "aria-expanded",
    "aria-current", "aria-haspopup", "tabindex", "disabled", "value", "target", "rel"];
  const holders = new WeakMap();       // document -> its `hold`: one press at a time, whoever asks

  /** The document's `hold(boxes, draw)`: true when the main button is down on something in one of `boxes` (an element or
   *  several): `draw` runs right after the press then, once however often it was asked, and the caller returns. The same
   *  function each time: it is the key. It is dropped when none of its boxes is in the document any more.
   *  A press ends with the click it makes (what its handler draws is drawn at once), the release, `pointercancel` (a touch
   *  that scrolls), `dragstart` (a dragged link has no release), `contextmenu`, a move without a button (released where the
   *  page did not hear it), the window's `blur`, a hidden page, and after MAX_MS. */
  function holdOf(env) {
    const doc = env.document;
    if (holders.has(doc)) return holders.get(doc);
    const win = env.window || doc.defaultView || null;
    const waiting = new Map();                       // draw -> boxes
    let at = null, soon = null, limit = null;        // the pressed node; the timers of the release and of MAX_MS

    function end() {
      at = null;
      if (soon !== null) env.clearTimeout(soon);
      if (limit !== null) env.clearTimeout(limit);
      soon = limit = null;
      hear(false);
      const due = [...waiting];
      waiting.clear();
      let bad = null;
      for (const [draw, boxes] of due) {
        if (boxes.every((b) => b.isConnected === false)) continue;
        try { draw(); } catch (e) { bad = bad || e; }           // one part's error leaves the others their news
      }
      if (bad) throw bad;
    }
    /** The click comes in the same turn as the release, after it: what waits is drawn in the next one. */
    function release() { if (soon === null) soon = env.setTimeout(end, 0); }
    function click() { if (at !== null) { at = null; release(); } }
    function moved(ev) { if (ev.buttons === 0) release(); }
    function hidden() { if (doc.hidden) end(); }
    const ENDS = { pointerup: release, mouseup: release, click, pointercancel: release, dragstart: release, contextmenu: release,
      pointermove: moved, visibilitychange: hidden };
    let hears = false;
    function hear(on) {                              // only while a button is down: a pointer that moves costs nothing else
      if (on === hears) return;
      hears = on;
      const does = on ? "addEventListener" : "removeEventListener";
      for (const type of Object.keys(ENDS)) doc[does](type, ENDS[type], true);
      if (win && win[does]) win[does]("blur", end);
    }
    function press(ev) {
      if (ev.button !== 0 || ev.isPrimary === false) return;
      if (soon !== null) { env.clearTimeout(soon); soon = null; }
      at = ev.target;
      if (limit !== null && !waiting.size) { env.clearTimeout(limit); limit = null; }     // what waits already waits no longer
      if (limit === null) limit = env.setTimeout(end, MAX_MS);
      hear(true);
    }
    function hold(boxes, draw) {
      const all = [].concat(boxes).filter(Boolean);
      if (at === null || !all.some((b) => b.contains && b.contains(at))) { waiting.delete(draw); return false; }    // it draws now
      waiting.set(draw, all);
      return true;
    }
    if (doc.addEventListener) for (const type of ["pointerdown", "mousedown"]) doc.addEventListener(type, press, true);
    holders.set(doc, hold);
    return hold;
  }

  /** The handler lives in e._h: the patcher hands a reused element the fresh closure of the latest render (and a
   *  listener when the reused element was built without one, e.g. a pager button that was disabled). */
  function listen(e, type) {
    e._bound = type;
    e.addEventListener(type, (ev) => {
      if (type === "click" && ev && ev.stopPropagation) ev.stopPropagation();
      if (e._h) e._h(type === "change" ? e.value : ev);
    });
  }

  // ---- the DOM patcher: every render builds a fresh tree and patches the document to it, so elements that did not
  // change are kept as they are (focus, text selection, an open <select>, scroll offsets, expanded rows).
  function keyOf(x) {
    if (x.nodeType !== 1) return null;
    if (x._k !== undefined) return x._k;              // a row whose own element has no `data-k`
    const k = x.getAttribute("data-k");
    if (k !== null) return x.tagName + "|" + k;
    const h = x.tagName === "A" ? x.getAttribute("href") : null;
    return h !== null ? "A|" + h : null;
  }
  function sameKind(a, b) { return a.nodeType === b.nodeType && (a.nodeType !== 1 || a.tagName === b.tagName); }
  /** An element whose `_own` is set is somebody else's: the old one stays as it is, whatever the new one (a stand-in) holds. */
  function morph(o, n) {
    if (o._own && n._own) return;
    for (const name of MORPH_ATTRS) {
      const v = n.getAttribute(name);
      if (v === null) { if (o.getAttribute(name) !== null) o.removeAttribute(name); }
      else if (o.getAttribute(name) !== v) o.setAttribute(name, v);
    }
    if (o._h !== n._h) o._h = n._h;
    if (n._bound && !o._bound) listen(o, n._bound);
    const nv = o.tagName === "SELECT" ? n.value : null;   // before morphKids may move n's options into o
    morphKids(o, n);
    if (nv !== null && o.value !== nv) o.value = nv;
  }

  function morphKids(o, n) {
    const olds = Array.from(o.childNodes);
    const news = Array.from(n.childNodes);
    const byKey = new Map();
    for (const c of olds) {
      const k = keyOf(c);
      if (k !== null) { if (!byKey.has(k)) byKey.set(k, []); byKey.get(k).push(c); }
    }
    const used = new Set();
    let cur = 0;
    const plan = news.map((nc) => {
      const k = keyOf(nc);
      if (k !== null) {
        const c = (byKey.get(k) || []).find((x) => !used.has(x));
        if (c) { used.add(c); return c; }
        return null;
      }
      while (cur < olds.length && (used.has(olds[cur]) || keyOf(olds[cur]) !== null)) cur++;
      if (cur < olds.length && sameKind(olds[cur], nc)) { used.add(olds[cur]); return olds[cur++]; }
      return null;
    });
    place(o, news.map((nc, i) => {
      const m = plan[i];
      if (!m) return nc;
      if (m.nodeType !== 3) morph(m, nc); else if (m.nodeValue !== nc.nodeValue) m.nodeValue = nc.nodeValue;
      return m;
    }));
  }
  /** `box` has exactly these children, in this order; one that stands right already is not touched. */
  function place(box, kids) {
    const stay = new Set(kids);
    for (const c of Array.from(box.childNodes)) if (!stay.has(c)) box.removeChild(c);    // first, so a kept one need not move
    kids.forEach((n, i) => { const here = box.childNodes[i] || null; if (here !== n) box.insertBefore(n, here); });
  }
  /** The text of an element that has only text: its one text node stays. */
  function setText(e, t) {
    const n = e.childNodes.length === 1 ? e.childNodes[0] : null;
    if (e.textContent === t) return;
    if (n && n.nodeType === 3 && t !== "") n.nodeValue = t; else e.textContent = t;
  }

  const api = { MAX_MS, MORPH_ATTRS, holdOf, listen, morph, morphKids, place, setText };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else window.ccbRedraw = api;
})();

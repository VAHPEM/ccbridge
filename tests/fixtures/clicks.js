// A mouse for the fake DOM of webboard/harness.js that makes a click only where WebKit makes one: the pressed node, and every
// element around it, stood where it stands from the press to the release. Replaced, taken out and put back (the same element
// too) or given a new `textContent`: no click. Seen in WebKitGTK 2.52 with a real button (tests/tools/click_trial.py).
"use strict";

/** `win`: a clicked link goes to its address there. The page's timers: `t` (harness makeTimers). */
module.exports = function mouse(doc, win, t, settle) {
  const BOUND = 2000;                                      // redraw.js MAX_MS
  let down = null;

  function fire(target, type, more) {
    const ev = Object.assign({ type, target, button: 0, buttons: type.endsWith("down") ? 1 : 0, isPrimary: true, clientX: 0, clientY: 0, stopped: false, defaultPrevented: false,
      stopPropagation() { this.stopped = true; }, preventDefault() { this.defaultPrevented = true; } }, more || {});
    const at = (capture) => { for (const fn of (doc.listeners[type] || []).slice()) if (doc.captures.has(fn) === capture) fn(ev); };
    at(true);
    for (let n = target; n && !ev.stopped; n = n.parentNode) for (const fn of ((n.listeners || {})[type] || []).slice()) fn(ev);
    if (!ev.stopped) at(false);
    return ev;
  }
  /** Is `n` moved or taken out from now on? */
  function watch(n) {
    const w = { moved: false, off() { for (const [x, p] of kept) { delete x.parentNode; x.parentNode = p(); } } }, kept = [];
    for (; n; n = n.parentNode) {
      let p = n.parentNode;
      kept.push([n, () => p]);
      Object.defineProperty(n, "parentNode", { configurable: true, enumerable: true, get: () => p, set(v) { p = v; w.moved = true; } });
    }
    return w;
  }
  const some = async (which) => { for (const [id, x] of [...t.pending]) if (which(x.delay) && t.pending.delete(id)) x.fn(); await settle(); };
  const M = {
    BOUND, fire,
    /** The main button goes down on `e`: on its first text, which is what stands under the pointer. */
    press(e) {
      if (!e) throw new Error("nothing to press");
      let leaf = e;
      while (leaf.childNodes.length) leaf = leaf.childNodes[0];
      const target = leaf.nodeType === 3 ? leaf.parentNode : leaf;
      down = { target, w: watch(leaf) };
      fire(target, "pointerdown");
      fire(target, "mousedown");
    },
    /** It goes up at the same place -> was it a click? */
    async release() {
      const { target, w } = down, ok = !w.moved, to = ok ? target : doc.body;
      down = null;
      w.off();
      fire(to, "pointerup");
      fire(to, "mouseup");
      if (ok) {
        const ev = fire(to, "click");
        let a = to;
        while (a && a.tagName !== "A") a = a.parentNode;
        if (a && !ev.defaultPrevented && a.getAttribute("href")) { win.location.hash = a.getAttribute("href"); win.fire("hashchange"); }
      }
      await M.turn();
      return ok;
    },
    /** The button is up, but the page never hears it. */
    lost() { down.w.off(); down = null; },
    turn: () => some((ms) => !ms),                          // what stands in line for the next turn
    poll: () => some((ms) => ms && ms !== BOUND),           // every poll's time has come
    bound: () => some((ms) => ms === BOUND),
  };
  return M;
};

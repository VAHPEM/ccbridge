/* ccbridge Terminal tab, finger scrolling: a one-finger vertical swipe over a card's terminal becomes `wheel` events on
   xterm's screen, one per row of movement, so xterm's own wheel path does the rest: a mouse report (Claude Code), an
   arrow key (a full-screen program without mouse) or its scrollback (a shell). xterm itself turns no touch into wheel.
   One event serves all three: deltaMode "line" with deltaY -1 / 1 is one report or arrow whatever the row's height, and
   the scrollback moves by `wheelDeltaY` (xterm: 50 px per 120), set to the row's height.
   A tap, a mostly horizontal swipe and two fingers are left to the browser. A swipe is looking, not typing: its reports
   never take the pane's size (`p.wheeling`, term_conn.send), and it ends as no click, so no focus and no iOS keyboard.
   A card that scrolls itself (`data-fixed`: a grid larger than its box) moves first, up to its edge, then the terminal;
   sideways the browser scrolls it (mobile.css `touch-action`).
   A part of the view (`L.parts`, before term_card.js, whose mount / unmount call `A.touchScroll(p)` and its result). */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { str } = L;
  const SLOP = 8;                 // px of movement that make a touch a swipe
  const TICK_MS = 16, SLOW = 0.92, V_MIN = 0.05, V_FLICK = 0.3, V_MAX = 3, HELD_MS = 60;     // the coast after a flick (px / ms)

  L.parts.push(function (A) {
    const { env, win } = A;

    /** A wheel event of one row: a real WheelEvent, or a plain Event with the same fields where the browser cannot
     *  construct one (iOS). */
    function wheelEvent(dir, px, x, y) {
      const f = { deltaX: 0, deltaY: dir, deltaZ: 0, deltaMode: 1, clientX: x, clientY: y,
        ctrlKey: false, shiftKey: false, altKey: false, metaKey: false };
      const opts = { bubbles: true, cancelable: true };
      // xterm compares deltaMode with the global WheelEvent's constants: without that global it would throw
      if (win.WheelEvent === undefined) win.WheelEvent = { DOM_DELTA_PIXEL: 0, DOM_DELTA_LINE: 1, DOM_DELTA_PAGE: 2 };
      const set = (e, k, value) => Object.defineProperty(e, k, { value, configurable: true });
      let ev = null;
      try { ev = new win.WheelEvent("wheel", Object.assign({}, opts, f)); } catch (e) { /* not constructible */ }
      if (!ev || ev.deltaY !== dir || ev.deltaMode !== 1) {
        ev = new win.Event("wheel", opts);
        for (const k of Object.keys(f)) set(ev, k, f[k]);
      }
      set(ev, "wheelDeltaX", 0);
      set(ev, "wheelDeltaY", -dir * (px - 0.01) * 120 / 50);      // xterm rounds the px up: just under the whole number
      return ev;
    }
    /** The finger moved `dy` px (down: > 0, back in history): the card's own scroll first, then whole rows. */
    function scrollBy(p, s, dy) {
      const body = p.body;
      if (body.getAttribute("data-fixed") === "1") {
        const old = body.scrollTop, to = Math.max(0, Math.min(body.scrollHeight - body.clientHeight, old - dy));
        if (to !== old) { body.scrollTop = to; dy -= old - to; }
      }
      const sc = p.term && p.term.touchScreen ? p.term.touchScreen() : null;
      if (!sc || !(sc.row > 0)) return;
      s.rest += dy;
      while (Math.abs(s.rest) >= sc.row) {
        const up = s.rest > 0 ? 1 : -1;                           // 1: one row back in history
        s.rest -= up * sc.row;
        const px = Math.abs(Math.round((s.rows + up) * sc.row) - Math.round(s.rows * sc.row));   // fractions never add up
        s.rows += up;
        p.wheeling = true;
        try { sc.el.dispatchEvent(wheelEvent(-up, px, s.x, s.y)); } finally { p.wheeling = false; }
      }
    }
    /** Is the touch on xterm's scrollbar (dragged by xterm itself)? */
    function onScrollbar(p, n) {
      for (; n && n !== p.body; n = n.parentNode) if (/(^|\s)scrollbar(\s|$)/.test(str(n.className))) return true;
      return false;
    }
    /** Swipes over this card's terminal scroll it; -> a function that ends that (listeners, a coast). */
    function touchScroll(p) {
      const body = p.body, hard = { passive: false };
      let s = null;               // the touch followed: start, last point, px not yet a row, speed
      let timer = null;           // the coast
      let seen = null;            // the event handled last: it reaches us on its target and again on the card

      function stopCoast() {
        const was = timer !== null;
        if (was) { env.clearTimeout(timer); timer = null; }
        return was;
      }
      function listen(node, on) {
        for (const [t, fn] of [["touchmove", move], ["touchend", end], ["touchcancel", drop]]) {
          if (on) node.addEventListener(t, fn, hard); else node.removeEventListener(t, fn, hard);
        }
      }
      function drop() {
        if (s && s.node !== body) listen(s.node, false);
        s = null;
      }
      const keep = (ev) => { if (ev.cancelable !== false) ev.preventDefault(); };
      function start(ev) {
        const stopped = stopCoast();
        drop();
        if (!p.term || ev.touches.length !== 1 || onScrollbar(p, ev.target)) return;
        const a = ev.touches[0];
        s = { node: ev.target || body, x0: a.clientX, y0: a.clientY, x: a.clientX, y: a.clientY, at: ev.timeStamp, v: 0, rest: 0, rows: 0,
          swipe: false, stopped };
        // xterm replaces its rows as it draws: a touch's events still go to the removed row, and no longer reach the card
        if (s.node !== body) listen(s.node, true);
      }
      function move(ev) {
        if (!s || ev === seen) return;
        seen = ev;
        if (ev.touches.length !== 1) { drop(); return; }            // a second finger: the browser's pinch
        const a = ev.touches[0];
        if (!s.swipe) {
          const dx = Math.abs(a.clientX - s.x0), dy = Math.abs(a.clientY - s.y0);
          if (Math.max(dx, dy) < SLOP) return;
          if (dx >= dy) { drop(); return; }
          s.swipe = true;
        }
        keep(ev);                                                  // the page stays where it is
        const dy = a.clientY - s.y, ms = ev.timeStamp - s.at;
        if (ms > 0) { s.v = 0.7 * dy / ms + 0.3 * s.v; s.at = ev.timeStamp; }
        s.x = a.clientX;
        s.y = a.clientY;
        scrollBy(p, s, dy);
      }
      function end(ev) {
        if (!s || ev === seen) return;
        seen = ev;
        const was = s;
        drop();
        if (was.swipe || was.stopped) keep(ev);                    // no click: no focus, no keyboard
        if (was.swipe && Math.abs(was.v) >= V_FLICK && ev.timeStamp - was.at < HELD_MS) {
          was.v = Math.max(-V_MAX, Math.min(V_MAX, was.v));
          coast(was);
        }
      }
      function coast(was) {
        timer = env.setTimeout(() => {
          timer = null;
          if (!p.term || !A.alive(p)) return;
          scrollBy(p, was, was.v * TICK_MS);
          was.v *= SLOW;
          if (Math.abs(was.v) >= V_MIN) coast(was);
        }, TICK_MS);
      }

      body.addEventListener("touchstart", start, { passive: true });
      listen(body, true);         // from the start too: Safari ignores preventDefault of listeners added during a touch
      return function off() {
        stopCoast();
        drop();
        body.removeEventListener("touchstart", start, { passive: true });
        listen(body, false);
      };
    }

    Object.assign(A, { touchScroll });
  });
})();

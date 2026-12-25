/* ccbridge Terminal tab, output in step: while the page's panes print much, their output is joined and drawn together,
   instead of one drawing of the page for every few bytes. WebKit draws the whole window for each, and a key typed
   meanwhile waits for several drawings (measured: docs/desktop-app.md, "Speed"). How long an output is held goes by how
   long a drawing takes here: the pane with the focus shortly, the others longer. For a moment after a key in a pane its output is
   held for one drawing only. Never held: the first output after a key
   in that pane (its echo), a big piece (a replay), what comes within YOUNG ms of a pane's connect or first output (its first screen), and
   anything on a page that prints little. Nothing is dropped
   (but by a reset, which clears the screen anyway), and each pane's order stays, its callbacks included.
   Also a synchronized redraw (mode 2026: Claude Code sends each redraw between its start and its end) is written once its
   end is here: xterm draws nothing while one is open, and with one redraw after the other, cut anywhere by the pipes on
   the way, one nearly always was: a wheel spin in a full-screen program showed a few steps a second. A part of the view (`L.parts`): term_card.mount calls
   `A.pace(p)`, which puts its `write`, `reset`, `fit` and `dispose` before the terminal's own. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const MANY = 10;                // this many outputs of all panes within a second: the page prints much
  const YOUNG = 2000;
  const QUIET = 30, FIRST_MS = 400;                 // ms (firstScreen)
  const BIG = 4096;               // bytes: written at once, with all held before it
  // Held for: drawings, at least ms, at most ms. By kind: without the focus, with it, and within KEY_MS of its last input
  // (the first output after a key is often not its echo, but what the pane was printing)
  const HOLD = [[4, 250, 500], [4, 50, 250], [1, 0, 250]], KEY_MS = 250;

  const OPEN = [27, 91, 63, 50, 48, 50, 54, 104], END = OPEN.slice(0, 7).concat(108);      // ESC [ ? 2026 h / l
  const OPEN_MS = 100, OPEN_MAX = 65536;           // a redraw without its end: written after this long, or this big

  /** The last place of `seq` in the bytes `b`, else -1. */
  function last(b, seq) {
    for (let i = b.lastIndexOf(27); i >= 0; i = i > 0 ? b.lastIndexOf(27, i - 1) : -1) {
      if (seq.every((c, k) => b[i + k] === c)) return i;
    }
    return -1;
  }
  function join(a, b) { const r = new Uint8Array(a.length + b.length); r.set(a); r.set(b, a.length); return r; }

  L.parts.push(function (A) {
    const { env, doc, win } = A;
    const raf = win && win.requestAnimationFrame ? (f) => win.requestAnimationFrame(f) : null;
    const held = new Map();       // the panes with something waiting -> their flush function
    let timer = null, timerAt = 0, near = -Infinity, far = -Infinity;          // when a pane of each kind was written last
    let from = -Infinity, n = 0, was = 0, cost = 0, measuring = false;

    /** One more output -> true while more than MANY came within this second or the one before. */
    function many(now) {
      const gone = now - from;
      if (gone >= 1000 || gone < 0) { was = gone < 2000 && gone >= 0 ? n : 0; n = 0; from = now; }
      return ++n > MANY || was > MANY;
    }
    /** Used now: it has the focus, or took input (a wheel's report needs no focus) within the last second. */
    function focused(p) { if (Math.abs(Date.now() - p.acted) < 1000) return true; const a = doc.activeElement; return !!a && !!p.body && !!p.body.contains && p.body.contains(a); }
    const kind = (p, now) => (Math.abs(now - p.acted) < KEY_MS ? 2 : focused(p) ? 1 : 0);
    const hold = ([times, least, most]) => Math.max(least, Math.min(most, times * cost));
    /** ms until a pane of this kind may be written again; a clock set back: at once. */
    const wait = (k, now) => { const gone = now - (k ? near : far); return gone < 0 ? 0 : Math.max(0, hold(HOLD[k]) - gone); };
    /** Something is being written: how long until the page has drawn it (0.7 of the last ones, 0.3 of this one). */
    function wrote(k, now) {
      if (k) near = now; else far = now;
      if (!raf || measuring || doc.hidden) return;
      measuring = true;
      raf(() => { env.setTimeout(() => { measuring = false; cost = 0.7 * cost + 0.3 * Math.min(1000, Math.max(0, Date.now() - now)); }, 0); });
    }
    function flushDue() {
      timer = null;
      const now = Date.now(), all = Array.from(held), due = HOLD.map((h, k) => !wait(k, now));
      for (const [p, flush] of all) { const k = kind(p, now); if (due[k]) { flush(); wrote(k, now); } }
      arm(now);
    }
    function arm(now) {
      if (!held.size) return;
      let ms = Infinity;
      for (const p of held.keys()) ms = Math.min(ms, wait(kind(p, now), now));
      ms = Math.ceil(ms);
      if (timer !== null) {                       // set for a pane that is due later (one without the focus)?
        if (now + ms >= timerAt) return;
        env.clearTimeout(timer);
      }
      timerAt = now + ms;
      timer = env.setTimeout(flushDue, ms);
    }
    function pace(p) {
      const t = p.term, { write, reset, fit, dispose } = t;
      let q = [], size = 0, asked = false, born = -Infinity;
      p.acted = -Infinity;
      /** What is held, in order: neighbours without a callback as one piece. */
      function flush() {
        held.delete(p);
        const all = q;
        q = [];
        size = 0;
        for (let i = 0; i < all.length;) {
          let j = i, sum = 0;
          while (j < all.length && !all[j][1]) sum += all[j++][0].length;
          if (j - i > 1) {
            const b = new Uint8Array(sum);
            for (let at = 0; i < j; i++) { b.set(all[i][0], at); at += all[i][0].length; }
            write.call(t, b);
          } else { write.call(t, all[i][0], all[i][1]); i++; }
        }
      }
      function paced(b, done) {
        const now = Date.now(), few = b.length > 0 && !many(now), k = kind(p, now);
        const go = few || asked || Math.abs(now - born) < YOUNG || b.length >= BIG || (b.length > 0 && !wait(k, now));
        if (!go && (b.length || q.length)) {
          q.push([b, done]);
          size += b.length;
          held.set(p, flush);
          if (size < BIG * 16) { arm(now); return; }
        } else {
          if (q.length) flush();
          write.call(t, b, done);
        }
        if (b.length) asked = false;
        if (q.length) flush();
        if (b.length) wrote(k, now);
      }
      let rest = null, restTimer = null;          // an open redraw's start so far
      function flushAll() {
        if (restTimer !== null) { env.clearTimeout(restTimer); restTimer = null; }
        const b = rest;
        rest = null;
        if (b) paced(b);
        flush();
      }
      p.wroteAt = null;                           // when it was written last
      t.write = (b, done) => {
        if (b.length) { if (p.wroteAt === null) born = Date.now(); p.wroteAt = Date.now(); }      // a new terminal's first screen
        if (done || !b.length) { if (rest) flushAll(); paced(b, done); return; }
        const more = !!rest;
        if (rest) { b = join(rest, b); rest = null; }
        const at = b.length < OPEN_MAX ? last(b, OPEN) : -1, end = last(b, END);
        const same = more && at === 0 && end < 0;                 // still that redraw: its time runs on
        if (!same && restTimer !== null) { env.clearTimeout(restTimer); restTimer = null; }
        if (at > end) { rest = b.slice(at); b = b.subarray(0, at); if (!same) restTimer = env.setTimeout(flushAll, OPEN_MS); }
        if (b.length) paced(b);
      };
      // What is held belongs to the screen that goes: dropped, its callbacks kept. (Written now, xterm would only queue it
      // and parse it after its reset, onto the new screen.)
      t.reset = () => {
        if (restTimer !== null) env.clearTimeout(restTimer);
        rest = restTimer = null;
        held.delete(p);
        const all = q;
        q = [];
        size = 0;
        for (const [, done] of all) if (done) write.call(t, new Uint8Array(0), done);
        born = Date.now();
        reset.call(t);
      };
      t.fit = () => { flushAll(); return fit.call(t); };         // drawn for the size before
      t.dispose = () => { if (restTimer !== null) env.clearTimeout(restTimer); rest = restTimer = null; held.delete(p); q = []; dispose.call(t); };
      t.onData(() => { asked = true; p.acted = Date.now(); });
      p.flush = flushAll;
    }
    /** Resolves once this pane's replay is on the screen: nothing more came for QUIET ms and the page has drawn it, or
     *  FIRST_MS are over. (Not at the last byte: building the other terminals takes the page some 400 ms, and the frame
     *  with this pane's text would come after them.) */
    function firstScreen(p) {
      if (!raf || !p.term) return Promise.resolve();          // no frames here: nothing to wait for
      const from = Date.now();
      return new Promise((done) => {
        const look = () => {
          const now = Date.now();
          if (p.dead || now - from >= FIRST_MS) done();
          else if (p.wroteAt === null || now - p.wroteAt < QUIET) env.setTimeout(look, 10);
          else {
            env.setTimeout(done, FIRST_MS);                    // a window that is hidden meanwhile draws no frame
            p.term.write(new Uint8Array(0), () => raf(() => env.setTimeout(done, 0)));
          }
        };
        look();
      });
    }
    /** New terminals to their cards' sizes: all measured first, then all set, so the page is laid out once. */
    function sizeAll(ps) {
      const to = ps.map((p) => (p.term && p.term.dims ? p.term.dims() : null));
      ps.forEach((p, i) => { if (to[i] && to[i].cols > 1 && to[i].rows > 1) p.term.resize(to[i].cols, to[i].rows); });
    }
    Object.assign(A, { pace, firstScreen, sizeAll });
  });
})();

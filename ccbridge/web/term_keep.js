/* ccbridge Terminal tab, opening and leaving a repository. Opening: its cards stand there as frames, named and with still
   bars, before the server's list and their terminals are there; then Claude Code 1's text, then the others' (term.js).
   The repositories kept alive: leaving one for another takes its cards out of sight but keeps its
   terminals and sockets (the KEEP last ones), so going back shows them at once instead of building them and replaying each
   pane's buffer again. A kept pane goes on taking its output, in the grid of the PTY's size (term_conn.follow); it never
   sends a size (`kept`, sendSize) and holds none: a PTY has the size that was sent last, by whichever viewer.
   Kept only when nothing is under way in it (a start, an open choice, a reconnect). Dropped: a repository that left the list, the locked tab, leaving the Terminal route.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const KEEP = 2;                          // measured: docs/desktop-app.md, "Speed"
  const FIELDS = ["panes", "grid", "count", "plus", "listed"];      // S's own of an open repository

  const { paneDef } = L;
  const FADE_MS = 300, STEP_MS = 20;       // shell.css's fade: over after 0.27 s; --m-step
  const WAIT_MS = 400;                     // bars over a terminal without output
  const PARK_MS = 3000;                    // a first opening's old output is drawn by then
  const BARS = ["b1", "b2", "b3"];         // their widths: term.css

  L.parts.push(function (A) {
    const { env, S, doc, win, main, el, paneBy, paint, paintGrid, paintName, buildPane, addPane, removePane, apply } = A;
    let kept = [];                         // the last left one at the end

    const atRest = (p) => !!p.term && !p.busy && !p.checking && !p.pending && !p.timer;
    function drop(k) {
      for (const p of k.panes) { p.kept = false; A.dispose(p); }
      if (k.grid.parentNode) k.grid.parentNode.removeChild(k.grid);
    }
    /** The first output for a kept terminal takes its repository out of the layout (term.css, `.fed`): xterm writes its rows
     *  anew at each scroll, also out of sight, and WebKit then paints the window. -> what ends the watching. */
    function watch(k, t) {
      const write = t.write, end = () => { t.write = write; };
      t.write = (b, done) => {
        if (b.length) { end(); if (!k.fed) { k.fed = true; k.grid.className += " fed"; } }
        write.call(t, b, done);
      };
      return end;
    }
    /** Every kept repository, or those `gone` picks by key, for good. */
    function dropKept(gone) {
      const out = kept.filter((k) => !gone || gone(k.key));
      kept = kept.filter((k) => !out.includes(k));
      out.forEach(drop);
    }
    /** The open repository goes for another one: kept when it can be, else closed. Afterwards nothing is open. */
    function leaveRepo() {
      S.panes.forEach(dropBars);                             // left in the middle of its opening: that is over (closeRepo ends its fade)
      if (S.open !== null && S.ready && S.panes.length && S.panes.every(atRest)) {
        const at = doc.activeElement;
        if (at && at !== doc.body && at.blur) at.blur();     // taken off the page with the focus, it would never hear of it
        const k = { key: S.open, font: A.fontSize() };
        for (const f of FIELDS) k[f] = S[f];
        for (const p of k.panes) { p.kept = true; if (p.fitTimer !== null) { env.clearTimeout(p.fitTimer); p.fitTimer = null; } }
        A.closeMenu(false);                                  // while they are the open one's
        A.dropAsk();
        k.nodes = Array.from(main.childNodes).filter((n) => !kept.some((x) => x.grid === n));
        S.panes = [];                                        // closeRepo ends what is in it
        k.grid.className += " away";
        k.grid.inert = true;                                 // no focus, no key, no click gets to a pane that is not seen
        k.unwatch = k.panes.map((p) => watch(k, p.term));
        kept.push(k);
        if (kept.length > KEEP) drop(kept.shift());
      }
      A.closeRepo();
    }
    /** `repo` back on the page if it was kept -> true: its cards as a fresh opening shows them (none maximized, each
     *  terminal at its end and at this screen's size), then the server's list at once: what was closed, started or
     *  restarted meanwhile. A pane whose process or socket ended meanwhile shows what that list says
     *  (term_poll.settleWoke). Going back never starts a pane, Claude Code 1 included: only a first opening does. */
    function wakeRepo(repo) {
      const k = kept.find((x) => x.key === repo.key);
      if (!k) return false;
      kept = kept.filter((x) => x !== k);
      if (k.font !== A.fontSize()) { drop(k); return false; }        // another screen: built anew in its font
      for (const end of k.unwatch) end();
      for (const f of FIELDS) S[f] = k[f];
      S.open = repo.key;
      S.ready = S.woke = true;
      const stay = kept.map((x) => x.grid).concat(k.nodes);  // the one just left goes out of sight where it stands
      for (const n of Array.from(main.childNodes)) if (!stay.includes(n)) main.removeChild(n);
      let at = main.childNodes[0] || null;
      for (const n of k.nodes.slice().reverse()) { if (n.parentNode !== main) main.insertBefore(n, at); at = n; }
      for (const p of S.panes) {
        p.kept = false;
        p.gen = S.gen;
        if (p.hint) p.hint.className = "thint hidden";
        p.flush();
        if (p.term.bottom) p.term.bottom();
        A.paint(p);
        if (p.waitEl) A.paintWait(p);
      }
      A.paintGrid();
      const gen = S.gen;
      onceDrawn(() => { if (gen === S.gen) k.grid.inert = false; });
      for (const p of S.panes) {
        if (p.state !== "running") continue;
        if (!p.ws) A.setMsg(p, "Connection lost; reading its state…"); else if (p.follow) A.takeSize(p);
      }
      parkSoon();
      A.poll();
      return true;
    }
    /** The kept repositories' grids back into the page, laid out but out of sight (term.css, `.away`) and inert, once the
     *  open one's opening is over: going back then costs no layout of six terminals. A first opening takes them off the
     *  page (term.js): each new terminal has the style of every element on the page computed anew. */
    function parkSoon() {
      if (kept.every((k) => k.grid.parentNode === main)) return;
      later(covers, () => { for (const k of kept) if (k.grid.parentNode !== main) main.append(k.grid); }, PARK_MS);
    }
    /** `fn` right after the page has drawn what stands there now; at once where nothing is drawn. */
    function onceDrawn(fn) {
      if (!win.requestAnimationFrame || doc.hidden) fn(); else win.requestAnimationFrame(() => later(covers, fn, 0));
    }
    // ---- a repository's opening: its cards stand there before their terminals do (term.js)
    /** Still bars in a card's body until its terminal comes. */
    function putBars(p) {
      p.bars = el("div", "tbars");
      p.bars.setAttribute("aria-hidden", "true");
      p.bars.append(...BARS.map((c) => el("i", c)));
      p.body.append(p.bars);
    }
    function dropBars(p) {
      if (p.bars && p.bars.parentNode) p.bars.parentNode.removeChild(p.bars);
      p.bars = null;
    }
    /** The card of pane `n` as the poll's marks and names know it: it starts, connects and sends nothing, and all that
     *  acts on the pane is off (`busy`) until the server's list is here. */
    function addFrame(n, word, named, key, gen) {
      const p = buildPane(paneDef(n), key, gen);
      p.state = word === "stopped" ? "stopped" : "running";
      if (named) paintName(p, named);
      if (p.selModel) p.selModel.value = p.selEffort.value = "";     // not known yet: no choice is named
      putBars(p);
      paint(p);
      A.paintWait(p);
      addPane(p);
    }
    /** The server's list onto the frames: the same cards go on, one it lacks goes, one it adds comes -> the cards of `shown`. */
    function framesTo(shown, key, gen) {
      for (const p of S.panes.slice()) if (!shown.some((s) => s.pane === p.def.pane)) removePane(p);
      return shown.map((s) => {
        let p = paneBy(s.pane);
        if (!p) { p = buildPane(paneDef(s.pane), key, gen); putBars(p); addPane(p); }
        p.state = s.state;                                   // busy until its terminal is there (term_poll.settle)
        p.exitCode = s.exit_code;
        if (p.def.kind !== "shell") apply(p, s);
        paint(p);
        return p;
      });
    }
    /** New terminals stay under their bars until their first output (or WAIT_MS): bars, then text, no empty card between.
     *  `first` (Claude Code 1): its text is there at once, never faint, and so is what still fades in around it. The
     *  others fade in in their order: one waits for a running one before it that has nothing to show yet. */
    function cover(ps, first) {
      let left = ps.filter((p) => p.term && p.bars), asked = false, began = null, played = 0;
      const next = () => {
        const now = [];
        asked = false;
        for (const p of left) { if (p.drawn) now.push(p); else if (p.state === "running" && !p.dead) break; }
        left = left.filter((p) => !now.includes(p));
        if (first) { endOpening(); now.forEach(dropBars); return; }
        const t = Date.now(), on = now.filter((p) => p.bars);  // the step goes on from the ones a moment ago
        if (began === null) began = t;
        fadeIn(on, Math.min(played, Math.max(0, Math.ceil(played - (t - began) / STEP_MS))));
        played += on.length;
      };
      // the others' first outputs come one by one within a frame: taken together, so each has its own step
      const soon = () => {
        if (first || !win.requestAnimationFrame || doc.hidden) next();
        else if (!asked) { asked = true; win.requestAnimationFrame(next); }
      };
      for (const p of left) {
        p.bars.className = "tbars over";
        const write = p.term.write;
        p.term.write = (b, done) => {
          if (b.length) { p.term.write = write; if (p.bars) { p.drawn = true; soon(); } }
          return write.call(p.term, b, done);
        };
      }
      if (left.length) later(covers, () => {                 // still silent: its bars go, there is nothing to fade in
        for (const p of left) if (!p.drawn) dropBars(p);
        left = left.filter((p) => p.bars);
        if (left.length) next();
      }, WAIT_MS);
    }
    let fading = [], round = 0;                              // the cards whose terminals fade in; endOpening's count
    const covers = new Set(), fades = new Set();             // the timers under way: none outlives its repository's opening
    function later(set, fn, ms) { const t = env.setTimeout(() => { set.delete(t); fn(); }, ms); set.add(t); }
    function stop(set) { for (const t of set) env.clearTimeout(t); set.clear(); }
    /** `fn` once a fade that begins now is over, counted from the first frame drawn with it. */
    function afterFade(fn) {
      const mine = round, wait = () => { if (mine === round) later(fades, fn, FADE_MS); };
      if (win.requestAnimationFrame) win.requestAnimationFrame(wait); else wait();
    }
    /** The contract's fade, once, over these cards' terminals. `.m-list` steps by the child's place: `from` + i places before it. */
    function fadeIn(ps, from) {
      ps.forEach((p, i) => {
        dropBars(p);
        p.spacers = Array.from({ length: from + i }, () => el("i", "hidden"));
        for (const x of p.spacers) p.body.insertBefore(x, p.body.childNodes[0] || null);
        p.body.className = "tbody m-list";
      });
      fading = fading.concat(ps);
      if (ps.length) afterFade(() => ps.forEach(still));
    }
    function still(p) {
      if (!p.spacers) return;
      for (const x of p.spacers) p.body.removeChild(x);
      p.spacers = null;
      p.body.className = "tbody";
      fading = fading.filter((q) => q !== p);
    }
    /** Every fade is over: a class left on would play again for whatever is put on the page later. */
    function endOpening() { round++; stop(fades); fading.forEach(still); }
    /** The repository is left. */
    function leaveOpening() { stop(covers); endOpening(); }
    Object.assign(A, { addFrame, framesTo, dropBars, cover, parkSoon, endOpening, leaveOpening, leaveRepo, wakeRepo, dropKept });
  });
})();

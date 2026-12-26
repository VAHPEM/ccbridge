/* ccbridge Terminal tab, the repositories kept alive: leaving one for another takes its cards off the page but keeps its
   terminals and sockets (the KEEP last ones), so going back shows them at once instead of building them and replaying each
   pane's buffer again. A kept pane goes on taking its output, in the grid of the PTY's size (term_conn.follow); it never
   sends a size (its card has none, sendSize) and holds none: a PTY has the size that was sent last, by whichever viewer.
   Kept only when nothing is under way in it (a start, an open choice, a reconnect), and never on a phone (its data and
   memory). Dropped: a repository that left the list, the locked tab, leaving the Terminal route.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const KEEP = 2;                          // measured: docs/desktop-app.md, "Speed"
  const FIELDS = ["panes", "grid", "strip", "count", "plus", "listed"];      // S's own of an open repository

  L.parts.push(function (A) {
    const { S, doc, win, main } = A;
    let kept = [];                         // the last left one at the end

    const phone = () => { try { return !!win.matchMedia && win.matchMedia("(max-width: 600px)").matches; } catch (e) { return false; } };
    const atRest = (p) => !!p.term && !p.busy && !p.checking && !p.pending && !p.timer && !p.enterTimer;
    function drop(k) { for (const p of k.panes) { p.kept = false; A.dispose(p); } }
    /** Every kept repository, or those `gone` picks by key, for good. */
    function dropKept(gone) {
      const out = kept.filter((k) => !gone || gone(k.key));
      kept = kept.filter((k) => !out.includes(k));
      out.forEach(drop);
    }
    /** The open repository goes for another one: kept when it can be, else closed. Afterwards nothing is open. */
    function leaveRepo() {
      if (S.open !== null && S.ready && S.panes.length && S.panes.every(atRest) && !phone()) {
        const at = doc.activeElement;
        if (at && at !== doc.body && at.blur) at.blur();     // taken off the page with the focus, it would never hear of it
        const k = { key: S.open, font: A.fontSize() };
        for (const f of FIELDS) k[f] = S[f];
        for (const p of k.panes) { p.kept = true; if (p.fitTimer !== null) { A.env.clearTimeout(p.fitTimer); p.fitTimer = null; } }
        A.closeMenu(false);                                  // while they are the open one's
        A.dropAsk();
        k.nodes = Array.from(main.childNodes);
        S.panes = [];                                        // closeRepo ends what is in it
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
      for (const f of FIELDS) S[f] = k[f];
      S.open = repo.key;
      S.ready = S.woke = true;
      main.replaceChildren(...k.nodes);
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
      for (const p of S.panes) {
        if (p.state !== "running") continue;
        if (!p.ws) A.setMsg(p, "Connection lost; reading its state…"); else if (p.follow) A.takeSize(p);
      }
      A.poll();
      return true;
    }
    Object.assign(A, { leaveRepo, wakeRepo, dropKept });
  });
})();

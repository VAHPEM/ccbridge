/* ccbridge run board, Terminal tab (#/terminal[/<repo key>]): a repo column on the left ("+ New" creates a repository),
   then a split view of up to 4 cards (no tab strip): 1 card fills the area, 2 are side by side, 3 = the first on the
   left and two stacked on the right, 4 = a 2x2 grid. Opening a repo starts Claude Code 1 (pane 1) only; "+" (title
   row) adds panes. The shell's card shows only while its pane runs (or ended by itself with the page open): Stop or x
   removes it. An extra pane's header x closes it after an in-page confirm and the layout shrinks; Maximize works per
   pane; every layout change refits the terminals. Panes 4-6 (left over from the 6-pane era) are never shown nor
   started. Eureka panes (7, `e:<owner>`) have no card here, even while they run: the Eureka tab (eureka_tab.js) shows
   them, with these parts (L.parts) as its card chrome and connection.
   The browser side of Contract A (/api/term/*, one WebSocket per pane). board.js loads this file only on the Terminal
   route and hands it a persistent host element that its DOM patcher never touches. Without xterm.js every pane says so
   and the rest keeps working. Every text from the server goes into the DOM with textContent / setAttribute on fixed
   names. Login (review R1 F1): board.js takes the secret out of the URL fragment (`#/terminal?k=<secret>`, what
   `ccbridge term open` opens) and hands it over (env.loginSecret / login()).
   This file is the entry: opening / closing a repo, show / hide. The rest is in term_*.js (classic scripts sharing `L`,
   window.ccbTermParts), which this file loads itself, so the page needs nothing but term.js: window.ccbTerm is a promise
   (board.js awaits it) that rejects when a part is missing or broken, and board.js shows its "could not be loaded" note.
   Under node (`module` defined) createTerm and the pure logic are exported for tests/test_web_terminal.py. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const PARTS = ["core", "menu", "repos", "conn", "keys", "touch", "card", "poll"];                // the view's parts in order, after "base"
  let L = null;                                                        // term_base.js's shared object, once all registered

  /** env: document, window, fetch, setTimeout, clearTimeout, WebSocket, ResizeObserver, loadAsset(url) -> Promise,
   *  getComputedStyle(elem), onChange() (the repo count changed: the board redraws its tab), go(key) (the board
   *  navigates to #/terminal/<key>: a new repository opens). */
  function createTerm(env) {
    const { renameSeenKey, paneDef, shortPath, normalizePanes, MAX_SHOWN, MAX_CLAUDE, paneState, AUTOSTART,
      AUTO_STOP_HIDDEN, OPEN_CMD, LOCKED, validKey } = L;
    const A = { env };
    for (const part of L.parts) part(A);
    const { S, closeMenu, dropAsk, dispose, renderList, el, button, openMenu, addPane, buildPane, main, paintGrid,
      api, reposVersion, gotWaiting, ensureAdapter, paneBy, mount, setMsg, paint, apply, doStart, attach, view,
      schedulePoll, copyText, loadRepos, getToken, login, host, plansChanged } = A;

    function closeRepo() {
      S.gen++;
      closeMenu(false);
      dropAsk();
      if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
      for (const p of S.panes) dispose(p);
      S.panes = [];
      S.grid = null;
      S.plus = null;
      S.open = null;
      S.max = null;
      S.ready = false;
    }
    function openRepo(repo) {
      closeRepo();
      const seen = renameSeenKey(repo);
      if (seen) { S.renameSeen.add(seen); renderList(); }   // Ve opened it: its failed rename's line goes
      const gen = S.gen;
      S.open = repo.key;
      const grid = el("div", "tgrid");
      S.grid = grid;
      S.plus = button("tplus", "+", "new pane", () => { if (S.menu) closeMenu(true); else openMenu(); });
      S.plus.setAttribute("aria-haspopup", "menu");
      S.plus.setAttribute("aria-expanded", "false");
      const plusBox = el("span", "tplusw");                   // the menu opens under "+", inside this box
      plusBox.append(S.plus);
      S.panes = [];
      addPane(buildPane(paneDef(1), repo.key, gen));
      const title = el("div", "ttitle");
      title.append(el("h1", null, repo.name), el("span", "pill", shortPath(repo.path)), el("span", "sp"), plusBox);
      main.replaceChildren(title, grid);
      paintGrid();
      const panesP = api("GET", "/api/term/panes?repo=" + encodeURIComponent(repo.key))
        .then((j) => { if (gen === S.gen) { reposVersion(j && j.repos_version); gotWaiting(j); } return normalizePanes(j); }, (e) => ({ error: e }));
      Promise.all([ensureAdapter(), panesP]).then(([ad, st]) => {
        if (gen !== S.gen) return;
        if (!st.error) {      // every shown Claude pane (2..3) the server still knows (running or exited) gets its card;
          // panes 4-6 (the 6-pane era) are neither shown nor started; the shell only while it runs
          if (st.some((s) => s.pane === 0 && s.state === "running")) addPane(buildPane(paneDef(0), repo.key, gen));
          for (const s of st) if (s.pane >= 2 && s.pane <= MAX_SHOWN && !paneBy(s.pane)) addPane(buildPane(paneDef(s.pane), repo.key, gen));
          // never the shell: only the 6-pane era's 4..6 (an Eureka pane is not in the list: normalizePanes)
          hiddenPanes(title, repo.key, gen, st.filter((s) => s.pane > MAX_SHOWN && s.pane <= MAX_CLAUDE && s.state === "running").map((s) => s.pane));
        }
        const panes = S.panes.slice();
        for (const p of panes) mount(p, ad);
        S.ready = true;
        paintGrid();
        if (gen === S.gen) focusWanted();
        if (st.error) {
          for (const p of panes) { p.busy = false; setMsg(p, "Could not read the panes: " + String(st.error.message || st.error)); paint(p); }
          return;
        }
        for (const p of panes) {
          const s = paneState(st, p.def.pane);
          p.state = s.state;
          p.exitCode = s.exit_code;
          p.busy = false;
          if (p.def.kind !== "shell") apply(p, s);
          paint(p);
          // pane 1 starts when it does not run; others (0, 2-3) only via "+" or their own Start, and show their last screen
          const go = p.state === "running" ? Promise.resolve(true)
            : AUTOSTART.includes(p.def.pane) ? doStart(p, false) : Promise.resolve(false);
          go.then((ok) => { if (ok) attach(p); else view(p); });
        }
        schedulePoll();
      });
    }
    /** Running panes above MAX_SHOWN (the 6-pane era, or started elsewhere) have no card (review R3 F8): they are
     *  stopped on load (AUTO_STOP_HIDDEN) and a one-line notice says so; a stop that fails leaves a Stop button. */
    function hiddenPanes(title, key, gen, panes) {
      if (!panes.length) return;
      const line = el("span", "thidden", "");
      const say = (t) => { line.textContent = t; };
      const stopAll = async () => {
        let failed = 0;
        for (const n of panes) {
          try { await api("POST", "/api/term/stop", { repo: key, pane: n }); } catch (e) { failed++; }
        }
        if (gen !== S.gen) return;
        if (!failed) { say(panes.length + " hidden pane" + (panes.length > 1 ? "s were" : " was") + " running (Claude Code " +
          panes.join(", ") + "): stopped"); return; }
        say(failed + " hidden pane" + (failed > 1 ? "s" : "") + " running: stop failed ");
        line.append(button("tb", "Stop", "stop the hidden panes", () => { stopAll(); }));
      };
      say(panes.length + " hidden pane" + (panes.length > 1 ? "s" : "") + " running (Claude Code " + panes.join(", ") + ") ");
      title.insertBefore(line, S.plus.parentNode);
      if (AUTO_STOP_HIDDEN) stopAll();
      else line.append(button("tb", "Stop", "stop the hidden panes", () => { stopAll(); }));
    }
    function placeholder(text) {
      closeRepo();
      main.replaceChildren(el("div", "tempty tbig", text));
    }
    function lockedView() {
      closeRepo();
      const box = el("div", "tempty tbig tlocked");
      const open = S.openCmd || OPEN_CMD;
      const cmd = el("code", "tcmd", open);
      const copy = button("tcopy", "Copy", "copy the command", () => copyText(open, copy));
      const row = el("div", "tcmdrow");
      row.append(cmd, copy);
      box.append(el("p", null, LOCKED), row);
      if (S.loginErr) box.append(el("p", "tbad", S.loginErr));
      main.replaceChildren(box);
    }
    /** Make the right side match S.key once the repo list is known. */
    function sync() {
      if (!S.shown) return;
      if (S.locked) { if (!S.loginP) lockedView(); return; }
      if (S.repos === null) { if (S.open === null) placeholder(S.reposErr || "Loading…"); return; }
      const repo = S.key ? S.repos.find((r) => r.key === S.key) : null;
      if (repo) { S.at = { key: repo.key, path: repo.path }; S.gone = 0; if (S.open !== repo.key) openRepo(repo); return; }
      if (S.key) placeholder("Unknown repository: " + S.key);
      else placeholder(S.repos.length ? "Pick a repository on the left: a Claude Code session opens there (+ adds Claude Code or Terminal panes)." : "No repositories.");
      A.pollMarkers();                                   // no open repo: the list's markers have their own read
    }

    /** A deep link's pane (`#/terminal/<key>/<pane>`, a notification's link): shown alone (Maximize) once its card is
     *  there; a pane without a card (not running, not known to the server) changes nothing. */
    function focusWanted() {
      const n = S.want;
      if (n === null || !S.ready) return;
      S.want = null;
      const p = paneBy(n);
      if (!p || !L.cards(S.panes.map((q) => q.def.pane)).includes(n)) return;
      S.max = n;
      paintGrid();
    }
    /** The Terminal route shows `key` (null: none picked), `pane` (0-3 or null) alone. Idempotent: the board calls it
     *  on every render. */
    function show(key, pane) {
      key = validKey(key) ? key : null;
      const want = key && Number.isInteger(pane) && pane >= 0 && pane <= MAX_SHOWN ? pane : null;
      const first = !S.shown;
      S.shown = true;
      if (want !== S.wantSeen) { S.wantSeen = want; S.want = want; }
      if (!first && key === S.key) { focusWanted(); return; }
      S.key = key;
      renderList();
      if (first) { loadRepos(); getToken().catch(() => {}); }   // a 401 here shows the locked note at once
      sync();
    }
    /** Leaving the Terminal route: every socket is closed (the panes keep running on the server). */
    function hide() {
      if (!S.shown) return;
      S.shown = false;
      S.key = null;
      S.want = S.wantSeen = null;
      if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
      closeRepo();
      main.replaceChildren();
    }
    Object.assign(A, { closeRepo, sync, show });
    if (env.loginSecret) login(env.loginSecret);
    return { host, show, hide, login, plansChanged, state: S };
  }

  /** The module, once term_base.js and every part ran; throws when one did not (a script that fails while it runs still
   *  fires "load"). */
  function ready(shared) {
    if (!shared || !shared.LOGIC || shared.parts.length !== PARTS.length) throw new Error("a term_*.js is missing");
    L = shared;
    return Object.assign({ createTerm }, L.LOGIC);
  }
  if (node) {
    for (const f of PARTS) require("./term_" + f + ".js");
    module.exports = ready(require("./term_base.js"));
    return;
  }
  function loadPart(name) {
    return new Promise((resolve, reject) => {
      const e = document.createElement("script"), url = "/web/term_" + name + ".js";
      e.addEventListener("load", () => resolve(), { once: true });
      e.addEventListener("error", () => { if (e.parentNode) e.parentNode.removeChild(e); reject(new Error("missing " + url)); }, { once: true });
      e.async = false;                                                 // fetched together, run in this order
      e.src = url;
      document.head.append(e);
    });
  }
  window.ccbTerm = Promise.all(["base", ...PARTS].map(loadPart)).then(() => ready(window.ccbTermParts));
})();

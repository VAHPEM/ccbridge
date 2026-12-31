/* ccbridge run board, Terminal tab (#/terminal[/<repo key>]): a repo column on the left ("+ New" creates a repository),
   then the repo's panes in a grid that fills the screen (term.css: at most 5 Claude Code and the terminal, 3x2 on a
   large screen, 2x3 on a smaller one). Opening a repo starts Claude Code 1 (pane 1) only, and only
   when the server lists it (a closed one is not); going back to one kept alive (term_keep.js) starts nothing; "+" (title row) adds panes. The shell's card shows only while its
   pane runs (or ended by itself with the page open): Stop or x removes it. A pane's header x closes it after an
   in-page confirm and the layout shrinks (a Claude pane's only while the repo has another one); Maximize works per
   pane; every layout change refits the terminals. A sixth Claude pane (from before the limit was 5) keeps its card and
   runs on until it is closed; it is never started anew. Eureka panes (7, `e:<owner>`) have no card here, even while they run: the Eureka page (eureka.js) shows
   them, with these parts (L.parts) as its card chrome and connection.
   The browser side of Contract A (/api/term/*, one stream per pane). board.js loads this file only on the Terminal
   route and hands it a persistent host element that its DOM patcher never touches. Without xterm.js every pane says so
   and the rest keeps working. Every text from the server goes into the DOM with textContent / setAttribute on fixed
   names.
   This file is the entry: opening / closing a repo, show / hide. The rest is in term_*.js (classic scripts sharing `L`,
   window.ccbTermParts), which this file loads itself, so the page needs nothing but term.js: window.ccbTerm is a promise
   (board.js awaits it) that rejects when a part is missing or broken, and board.js shows its "could not be loaded" note.
   Under node (`module` defined) createTerm and the pure logic are exported for tests/test_web_terminal.py. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const PARTS = ["select", "core", "menu", "accounts", "repos", "top", "conn", "keys", "pace", "card", "poll", "keep"];                // the view's parts in order, after "base"
  const LATE_MS = 400;                                                 // no word of a wait before
  let L = null;                                                        // term_base.js's shared object, once all registered

  /** env: document, window, fetch, setTimeout, clearTimeout, openPane, ResizeObserver, loadAsset(url) -> Promise,
   *  getComputedStyle(elem), onChange() (the repo count changed: the board redraws its tab), go(key) (the board
   *  navigates to #/terminal/<key>: a new repository opens). */
  function createTerm(env) {
    const { renameSeenKey, shortPath, normalizePanes, MAX_SHOWN, LOCKED, validKey } = L;
    const A = { env };
    for (const part of L.parts) part(A);
    const { S, closeMenu, dropAsk, dispose, renderList, el, button, openMenu, main, paintGrid,
      api, reposVersion, gotWaiting, ensureAdapter, paneBy, mount, setListed, settle, schedulePoll, loadRepos, host, plansChanged, openPlansOf } = A;

    function closeRepo() {
      S.gen++;
      A.leaveOpening();                                       // also of one that is kept: nothing plays when it comes back
      if (S.lateTimer !== null) { env.clearTimeout(S.lateTimer); S.lateTimer = null; }
      S.late = false;
      closeMenu(false);
      dropAsk();
      if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
      for (const p of S.panes) dispose(p);
      S.panes = [];
      S.grid = S.count = null;
      S.plus = null;
      S.open = null;
      S.max = null;
      S.ready = S.woke = false;
      S.listed = [];
      S.readErr = "";
      S.retry = null;
    }
    function openRepo(repo) {
      A.leaveRepo();                                          // the one before it stays alive (term_keep.js)
      const seen = renameSeenKey(repo);
      if (seen) { S.renameSeen.add(seen); renderList(); }   // Ve opened it: its failed rename's line goes
      const gen = S.gen;
      if (A.wakeRepo(repo)) { focusWanted(); return; }
      S.open = repo.key;
      const grid = el("div", "tgrid");
      S.grid = grid;
      S.plus = button("tplus", "+", "new pane", () => { if (S.menu) closeMenu(true); else openMenu(); });
      S.plus.setAttribute("aria-haspopup", "menu");
      S.plus.setAttribute("aria-expanded", "false");
      const plusBox = el("span", "tplusw");                   // the menu opens under "+", inside this box
      plusBox.append(S.plus);
      const title = el("div", "ttitle");
      S.count = el("span", "tcount");
      title.append(el("h1", null, repo.name), S.count, plusBox, el("span", "pill", shortPath(repo.path)));
      main.replaceChildren(title, grid);
      paintGrid();
      drawFrames(repo.key, gen);
      readPanes(repo, gen);
    }
    /** In the turn of the click: a frame for each pane the last poll knows of (a closed one has no mark), with its name and
     *  state. Nothing known: an empty area, and "Loading…" once it takes long. */
    function drawFrames(key, gen) {
      const words = S.slots.get(key) || {}, named = A.namesOf(key), nums = L.cards(Object.keys(words).map(Number));
      if (nums.length) { for (const n of nums) A.addFrame(n, words[n], named[n], key, gen); return; }
      S.lateTimer = env.setTimeout(() => { S.lateTimer = null; S.late = true; paintGrid(); }, LATE_MS);
    }
    /** The opened repo's pane list, then its cards' terminals: what the frames became, nothing of them is started before.
     *  A read that fails says so and is tried again by the next poll (term_poll.poll). */
    function readPanes(repo, gen) {
      S.retry = null;
      const panesP = api("GET", "/api/term/panes?repo=" + encodeURIComponent(repo.key))
        .then((j) => { if (gen === S.gen) { reposVersion(j && j.repos_version); gotWaiting(j); } return normalizePanes(j); }, (e) => ({ error: e }));
      Promise.all([ensureAdapter(), panesP]).then(([ad, st]) => {
        if (gen !== S.gen) return;
        if (st.error) {
          if (st.error.status === 404) A.framesTo([], repo.key, gen);     // no such repository: no panes either
          S.readErr = "Could not read the panes: " + String(st.error.message || st.error) + " (trying again)";
          S.retry = () => { if (gen === S.gen) readPanes(repo, gen); };
          paintGrid();
          schedulePoll();
          return;
        }
        setListed(st);
        // every Claude pane the server still knows (running or exited) gets its card, one over the limit too: nothing
        // running is ended by opening the page; the shell only while it runs
        const shown = st.filter((s) => s.pane !== 0 || s.state === "running");
        const panes = A.framesTo(shown, repo.key, gen);
        S.ready = true;
        paintGrid();
        focusWanted();
        connect(panes.map((p, i) => [p, shown[i]]).sort((a, b) => !a[0].def.pane - !b[0].def.pane), ad, gen);
        schedulePoll();
      });
    }
    /** The cards' terminals: Claude Code 1's first, and the others once it shows its screen, all in one go (the shell last):
     *  one layout for all their sizes, and no drawing of the page between one and the next (docs/desktop-app.md, "Speed").
     *  The others then fade in in their order; Claude Code 1's text is there with its first output. */
    async function connect(order, ad, gen) {
      const rest = order.slice(1), go = (some) => {
        const now = some.filter(([p]) => !p.dead);
        const ps = now.map(([p]) => p);
        for (const p of ps) mount(p, ad);
        A.sizeAll(ps);
        A.cover(ps, some[0] === order[0]);
        for (const [p, s] of now) settle(p, s, true);
      };
      go(order.slice(0, 1));
      if (rest.length && order[0][1].state === "running") await A.firstScreen(order[0][0]);
      if (gen !== S.gen) return;                              // left meanwhile
      go(rest);
      A.parkSoon();
    }
    function placeholder(text) {
      closeRepo();
      main.replaceChildren(el("div", "tempty tbig", text));
    }
    function lockedView() {
      closeRepo();
      A.dropKept();
      const box = el("div", "tempty tbig tlocked");
      box.append(el("p", null, "The terminal is locked. " + LOCKED));
      main.replaceChildren(box);
    }
    /** Make the right side match S.key once the repo list is known. */
    function sync() {
      if (!S.shown) return;
      if (S.locked) { lockedView(); return; }
      if (S.repos) A.dropKept((key) => !S.repos.some((r) => r.key === key));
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
    /** The Terminal route shows `key` (null: none picked), `pane` (0-6 or null) alone. Idempotent: the board calls it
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
      if (first) { A.watchMachine(true); A.readMachine(); loadRepos(); A.loadAccounts(true); ensureAdapter(); }
      sync();
    }
    /** Leaving the Terminal route: every socket is closed (the panes keep running on the server). */
    function hide() {
      if (!S.shown) return;
      S.shown = false;
      A.watchMachine(false);
      S.key = null;
      S.want = S.wantSeen = null;
      if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
      closeRepo();
      A.dropKept();
      main.replaceChildren();
    }
    Object.assign(A, { closeRepo, sync, show });
    return { host, show, hide, plansChanged, openPlansOf, state: S };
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
  /** The tab's own sheet, after the board's; without it the cards are plain but work. */
  function loadSheet() {
    return new Promise((resolve) => {
      const e = document.createElement("link");
      for (const t of ["load", "error"]) e.addEventListener(t, () => resolve(), { once: true });
      e.rel = "stylesheet";
      e.href = "/web/term.css";
      document.head.append(e);
    });
  }
  const sheet = loadSheet();
  window.ccbTerm = Promise.all(["base", ...PARTS].map(loadPart)).then(() => sheet).then(() => ready(window.ccbTermParts));
})();

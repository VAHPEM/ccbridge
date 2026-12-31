/* ccbridge run board: one page app for every repo's runs (home, repo history, plan wave graph, task steps), fed by
   the graph server's read-only JSON API (/api/runs-delta.json, /api/run/<id>.json). Plain ES2020, no build step, no
   external resources. Every text from the data goes into the DOM with textContent / setAttribute on fixed attribute
   names: workers may have read hostile samples. Under node (`module` defined) createApp and the pure logic are
   exported for tests/test_web_board.py instead of booting.
   This file is the entry, loaded last: the router of the pages (Home, Plans, Terminal, Eureka, Map, Machine), render(),
   keys, start, boot. The rest is in board_*.js (classic scripts sharing `B`, in index.html's order: base, data, model, ask,
   then the app's parts core, parts, plan, dialog). */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  if (node) {
    for (const f of ["data", "model", "ask", "core", "parts", "plan", "dialog"]) require("./board_" + f + ".js");
  }
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const { parseRoute, runRoute } = B;

  function createApp(env) {
    const A = { env, asks: B.createAsks(env) };         // Ve's questions: one form, one set of drafts for Home and the plans dialog
    for (const part of B.parts) part(A);
    const { doc, win, S, $, el, keyed, onClick, morphKids, setClass, tick, pollSoon, navigate, onDocClick, onPopState,
      startHistory, applyRoute, empty, renderTop, closeDlg, trapTab, openPlanCount, openPlans, planNames, renderDlg } = A;

    // ---- the header's Stop all / Restart all (control.js), read on the board's poll (board_core's tick)
    const C = env.control && typeof env.control.createControl === "function" && $("ctl")
      ? env.control.createControl({ document: doc, fetch: env.fetch, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout, host: $("ctl"), now: env.now }) : null;
    A.controlTick = C ? C.tick : null;

    // ---- the pages. Each has its own files and draws into a host of its own, which the patcher never looks inside.
    // `load()` gives its module; `open(mod)` a view {host, show(route), close()} (`show` mounts the first time, `close`
    // unmounts). `keep`: the view and its host stay for the next visit (Home, Terminal). `state`: "" not loaded, "loading",
    // "ready", "failed" (`error`: why). Whatever throws while a page loads or is put on the screen ends in one place, `fail`
    const LATE_MS = 400;                           // a page whose script is on its way says so only after this
    const feed = { runs: () => S.norm, eureka: () => S.eureka, eurekaAnswer: () => S.cache.get("/api/eureka.json") || null, poll: pollSoon, head: () => $("phead") };
    function needs(mod, fn) { if (!mod || typeof mod[fn] !== "function") throw new Error("its script did not run"); return mod; }
    /** A page of `window.<Name>Page = {mount(el, feed), unmount()}`, which polls by itself (`feed`: the shell's own copy of
     *  runs.json and eureka.json, so a page need not read them again; it hears of new ones by `changed()`. "/" asks its
     *  `search()`): a new host on every visit. */
    function ownView(mod, cls) {
      needs(mod, "mount");
      const host = el("div", "mhost");
      let on = false;
      let seen = null;
      return { host, cls, it: mod,
        show(r) {
          if (!on) {
            on = true;
            seen = r.eureka;
            mod.fed = [S.norm, S.eureka];
            mod.mount(host, feed);
          } else if (r.view === "eureka" && seen !== r.eureka) {   // a followed link is a pushState, which tells the page nothing
            seen = r.eureka;
            if (win.dispatchEvent && win.Event) win.dispatchEvent(new win.Event("hashchange"));
          }
        },
        close() { on = false; if (typeof mod.unmount === "function") mod.unmount(); },
      };
    }
    const PG = {
      home: { title: "Home", wait: "Loading Home…", keep: true,
        load: () => (env.loadHome && !(env.home && PG.home.error === null) ? env.loadHome() : env.home),
        open(mod) {
          needs(mod, "createHome");
          const H = mod.createHome({ document: doc, fetch: env.fetch, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout,
            now: env.now, live: env.live, keep: env.keep, asks: A.asks, approvals: env.approvals, tools: $("tools"), copy: env.copy, accounts: env.accounts, accountsApi: env.accountsApi, runs: () => S.runs, repos: () => S.repos, go: (hash) => navigate(parseRoute(hash), true),
            onTop: (name, sum) => {
              if (S.homeName === name && S.homeSum === sum) return;
              S.homeName = name; S.homeSum = sum; S.dirty = true; render();
            } });
          return { host: H.host, cls: "hpage", it: H, show: () => H.show(), close: () => H.hide() };
        } },
      plans: { title: "Plans", wait: "Loading the plans…", load: env.loadPlans, open: (mod) => ownView(mod, "ppage") },
      terminal: { title: "Terminal", wait: "Loading terminal…", keep: true, load: env.loadTerm,
        open(mod) {
          needs(mod, "createTerm");
          const T = mod.createTerm(Object.assign({}, env.termEnv || {}, { document: doc, window: win, fetch: env.fetch,
            setTimeout: env.setTimeout, clearTimeout: env.clearTimeout, onChange: () => { S.dirty = true; render(); },
            go: (key) => navigate({ view: "terminal", term: key }, true),
            plans: { count: openPlanCount, open: (repo, extra) => openPlans(repo, extra), names: planNames, asks: A.asksOf } }));
          return { host: T.host, cls: "tpage", it: T,
            show(r) {
              T.show(r.term, r.termPane);
              if (T.plansChanged) T.plansChanged();          // the repo rows' plans badges follow the runs
              if (S.askFor !== null) { const key = S.askFor; S.askFor = null; if (T.openPlansOf) T.openPlansOf(key); }    // a notice's click
            },
            close: () => T.hide() };
        } },
      eureka: { title: "Eureka", wait: "Loading Eureka…", load: env.loadEurekaPage,
        open(mod) {
          needs(mod, "mount").onLive = (n) => { if (S.eurekaLive !== n) { S.eurekaLive = n; S.dirty = true; render(); } };
          return ownView(mod, "hpage");
        } },
      map: { title: "Map", wait: "Loading the map…", load: env.loadMap, open: (mod) => ownView(mod, "hpage") },
      machine: { title: "Machine", wait: "Loading the machine page…", load: env.loadMachine, open: (mod) => ownView(mod, "mpage") },
      people: { title: "People", wait: "Loading the people page…", load: env.loadPeople, open: (mod) => ownView(mod, "ppage") },
    };
    for (const [name, p] of Object.entries(PG)) Object.assign(p, { name, mod: null, view: null, on: false, state: "", error: null });
    if (env.home) Object.assign(PG.home, { mod: env.home, state: "ready" });     // its script tag: there at once
    const pageOf = (view) => PG[view === "repo" || view === "plan" || view === "run" ? "plans" : view] || null;
    /** Home / the Terminal as made by their `open`, null before and after a failure. */
    const made = (name) => (PG[name].view ? PG[name].view.it : null);

    /** Take a page off the screen: its timers, listeners and requests end. It may be half built, so it may throw. */
    function close(p) {
      if (!p.on) return;
      p.on = false;
      try { p.view.close(); } catch (e) { /* the next page is drawn whatever this one does */ }
      if (!p.keep) p.view = null;
    }
    /** A page that could not be loaded or put on the screen: what is there of it goes, the sentence says why. */
    function fail(p, e) {
      close(p);
      p.view = null;
      p.state = "failed";
      p.error = String((e && e.message) || e).slice(0, 200);
    }
    /** Every page but the shown one is closed; a failed one loads again on its next visit. */
    function pagesOff(shown) {
      for (const p of Object.values(PG)) {
        if (p === shown) continue;
        close(p);
        if (p.state === "failed") p.state = "";
      }
    }
    function load(p) {
      p.state = "loading";
      p.late = false;
      const t = env.setTimeout(() => { p.late = true; if (p.state === "loading") { S.dirty = true; render(); } }, LATE_MS);
      const got = (mod) => { p.mod = mod; p.state = "ready"; };
      Promise.resolve().then(() => {
        if (!p.load) throw new Error("no script for this page");
        return p.load();
      }).then(got, (e) => fail(p, e)).then(() => { env.clearTimeout(t); S.dirty = true; render(); });
    }
    /** true when the route's page is on the screen (else the caller says it is loading, or why it could not be opened). */
    function showPage(p, page, r) {
      if (!p.state) load(p);
      if (p.state !== "ready") return false;
      try {
        if (!p.view) p.view = p.open(p.mod);
        const v = p.view;
        if (page.childNodes.length !== 1 || page.childNodes[0] !== v.host) { setClass(page, v.cls); page.replaceChildren(v.host); }
        p.on = true;                                    // before `show`: a half-shown page is closed too
        v.show(r);
        return true;
      } catch (e) {
        fail(p, e);
        for (const id of ["phead", "tools"]) { const x = $(id); if (x) x.replaceChildren(); }    // what it put in the header
        return false;
      }
    }
    /** The one sentence of a page that could not be opened, and its button. */
    function failed(p) {
      const note = keyed(empty("The " + p.title + " page could not be opened: " + p.error), "fail:" + p.name);
      const again = el("button", "tb", "Try again");
      again.setAttribute("type", "button");
      note.append(el("br"), onClick(again, () => { p.state = ""; S.dirty = true; render(); }));
      return note;
    }
    A.feedPage = () => {
      for (const p of Object.values(PG)) {
        const mod = p.on ? p.view.it : null;
        if (!mod || !mod.changed || (mod.fed[0] === S.norm && mod.fed[1] === S.eureka)) continue;
        mod.fed = [S.norm, S.eureka];
        mod.changed();
      }
    };

    function render() {
      if (!S.dirty) return;
      S.dirty = false;
      S.shown = A.shownNow();
      const r = S.route;
      if (r.view === "legacy" && S.loaded) {          // #run=<id>: the run's page in the new routes
        const run = S.byId.get(r.id);
        navigate(run ? Object.assign(parseRoute(runRoute(run, r.p))) : parseRoute("#/plans"), false);
        return;
      }
      if (r.view === "terminal" && r.term) S.lastTerm = r.term;
      if (r.view === "eureka") S.lastEureka = r.eureka;
      renderTop();
      const page = $("page");
      const p = pageOf(r.view);
      pagesOff(p);                                     // first: no poll or socket behind the page now shown
      if (p && showPage(p, page, r)) { renderDlg(); return; }
      const next = el("div", p ? "tpage" : "page");
      if (!p) next.append(empty("Loading…"));          // the old `#run=<id>` link, before runs.json came
      else if (p.state === "failed") next.append(failed(p));
      else if (p.late) next.append(keyed(empty(p.wait), "pload:" + p.name));
      setClass(page, next.className);
      morphKids(page, next);
      renderDlg();
    }

    A.asks.changed(() => { S.dirty = true; render(); });    // an answer went out: every count at once

    // ---- wiring
    const OWNKEYS = ["terminal", "eureka"];
    function onKey(e) {
      if (C && C.key(e)) return;                     // the header's Stop / Restart all dialog (control.js) is modal
      const t = e.target;
      const f = $("filter");
      if (S.dlg) {                                   // modal: Esc closes, Tab stays inside, nothing else reaches the page
        if (e.isComposing || e.keyCode === 229) return;                    // the input method's own key: Escape ends the syllable
        if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); closeDlg(true); }
        else if (e.key === "Tab") trapTab(e);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && (e.key === "k" || e.key === "K") && OWNKEYS.indexOf(S.route.view) < 0) {
        e.preventDefault();
        if (String(f.className).indexOf("hidden") >= 0) navigate({ view: "home" }, true);
        f.focus();
        return;
      }
      const H = made("home");
      if (t === f && S.route.view === "home" && H && H.findKey(e)) return;
      if (e.key === "Escape" && t === f) {
        f.value = "";
        navigate(Object.assign({}, S.route, { q: "" }), false);
        f.blur();
        e.preventDefault();
        return;
      }
      const tag = t && t.tagName ? String(t.tagName).toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (OWNKEYS.includes(S.route.view)) return;   // keys there belong to the panes
      if (e.key === "/" && String(f.className).indexOf("hidden") < 0) { e.preventDefault(); f.focus(); return; }
      if (e.key === "/") {
        const p = pageOf(S.route.view);
        if (p && p.on && p.view.it.search && p.view.it.search()) { e.preventDefault(); return; }
      }
    }
    function start() {
      const f = $("filter");
      f.addEventListener("input", () => { const H = made("home"); if (H && S.route.view === "home") H.find(f.value); });   // the only page with the box
      doc.addEventListener("keydown", onKey);
      doc.addEventListener("click", onDocClick);
      startHistory();
      doc.addEventListener("visibilitychange", () => {
        if (doc.hidden) { if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; }
        else pollSoon();
        const H = made("home");
        // shown again through the router: `show` draws Home for the first time after a hidden start, and may throw
        if (H && S.route.view === "home") { if (doc.hidden) H.hide(); else { S.dirty = true; render(); } }
      });
      win.addEventListener("hashchange", applyRoute);
      win.addEventListener("popstate", onPopState);
      applyRoute();
      tick();
    }
    function stop() { S.stopped = true; if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; pagesOff(null); }
    Object.assign(A, { render });
    return { start, stop, tick, render, navigate, applyRoute, onKey, onDocClick, shownNow: A.shownNow, state: S };
  }

  B.createApp = createApp;
  if (node) {
    module.exports = B;
    return;
  }
  // the pages' files, loaded on their first visit (fixed same-origin paths only; a missing one rejects and may be asked again).
  // The one loader and list of the whole board: a page that needs another's file (eureka.js: the terminal) asks `ccbLoadAsset`
  const ASSETS = ["/web/term.js", "/web/vendor/xterm/xterm.js", "/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css", "/web/home_model.js", "/web/home.js",
    "/web/plans.css", "/web/plans.js", "/web/eureka.css", "/web/eureka.js", "/web/map.css", "/web/map.js", "/web/machine.css", "/web/machine.js", "/web/people.css", "/web/people.js",
    "/web/finder.css", "/web/finder.js"];
  const assets = new Map();
  function loadAsset(url) {
    if (!ASSETS.includes(url)) return Promise.reject(new Error("refused asset"));
    if (!assets.has(url)) {
      assets.set(url, new Promise((resolve, reject) => {
        const css = url.endsWith(".css");
        const e = document.createElement(css ? "link" : "script");
        e.addEventListener("load", () => resolve(), { once: true });
        e.addEventListener("error", () => { assets.delete(url); if (e.parentNode) e.parentNode.removeChild(e); reject(new Error("missing " + url)); }, { once: true });
        if (css) { e.rel = "stylesheet"; e.href = url; } else { e.async = false; e.src = url; }
        document.head.append(e);
      }));
    }
    return assets.get(url);
  }
  window.ccbLoadAsset = loadAsset;
  /** A script that loaded but did not leave what it should: the next try fetches and runs it again. */
  function ran(url, mod) { if (!mod) assets.delete(url); return mod; }
  const own = (name, global) => Promise.all([loadAsset("/web/" + name + ".css"), loadAsset("/web/" + name + ".js")])
    .then(() => (global ? ran("/web/" + name + ".js", window[global]) : null));
  own("finder").catch(() => null);                 // Ctrl K on every page: it listens by itself (without it: Home's search)
  const boot = () => createApp({
    document, window, fetch: window.ccbTransport.request, store: window.ccbTransport.store,
    setTimeout: window.setTimeout.bind(window), clearTimeout: window.clearTimeout.bind(window),
    loadTerm: () => loadAsset("/web/term.js").then(() => window.ccbTerm).then((mod) => ran("/web/term.js", mod),
      (e) => { assets.delete("/web/term.js"); throw e; }),        // a part failed: term.js itself loads them again
    loadHome: () => { assets.delete("/web/home_model.js"); assets.delete("/web/home.js");     // only after a failure
      return loadAsset("/web/home_model.js").then(() => loadAsset("/web/home.js")).then(() => window.ccbHome); },
    loadPlans: () => own("plans", "PlansPage"), loadEurekaPage: () => own("eureka", "EurekaPage"),
    loadMap: () => own("map", "MapPage"), loadMachine: () => own("machine", "MachinePage"), loadPeople: () => own("people", "PeoplePage"),
    copy: (t) => (window.navigator.clipboard ? window.navigator.clipboard.writeText(t) : Promise.reject(new Error("no clipboard"))),
    accounts: window.ccbAccounts, accountsApi: window.ccbRepoDialog.makeApi(window.ccbTransport.request), home: window.ccbHome, approvals: window.ccbApprovals, live: window.ccbLive, keep: (() => { try { return window.sessionStorage || null; } catch (e) { return null; } })(), control: window.ccbControl,
    termEnv: { loadAsset, live: window.ccbLive, openPane: window.ccbTransport.openPane, ResizeObserver: window.ResizeObserver,
      getComputedStyle: (e) => window.getComputedStyle(e),
    },
  }).start();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();

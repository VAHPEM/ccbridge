/* ccbridge run board: one page app for every repo's runs (home, repo history, plan wave graph, task steps), fed by
   the graph server's read-only JSON API (/api/runs-delta.json, /api/run/<id>.json). Plain ES2020, no build step, no
   external resources. Every text from the data goes into the DOM with textContent / setAttribute on fixed attribute
   names: workers may have read hostile samples. Under node (`module` defined) createApp and the pure logic are
   exported for tests/test_web_board.py instead of booting.
   This file is the entry, loaded last: Home and Terminal, the pages with files of their own (Plans, Eureka, Map, Machine), render(), keys, start, boot. The rest is in board_*.js
   (classic scripts sharing `B`, in index.html's order: base, data, model, then the app's parts core, parts, repo,
   plan, dialog). */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  if (node) {
    for (const f of ["data", "model", "core", "parts", "repo", "plan", "dialog"]) require("./board_" + f + ".js");
  }
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const { parseRoute, runRoute } = B;

  function createApp(env) {
    const A = { env };
    for (const part of B.parts) part(A);
    const { doc, win, S, $, el, keyed, morphKids, setClass, tick, pollSoon, navigate, onDocClick, onPopState,
      startHistory, applyRoute, toggle, empty, renderTop, renderPlans, renderRepo, renderPlan, renderRun, closeDlg,
      trapTab, openPlanCount, openPlans, renderDlg } = A;

    // ---- the header's Stop all / Restart all (control.js), read on the board's poll (board_core's tick)
    const C = env.control && typeof env.control.createControl === "function" && $("ctl")
      ? env.control.createControl({ document: doc, fetch: env.fetch, host: $("ctl"), now: env.now }) : null;
    A.controlTick = C ? C.tick : null;
    // ---- the header's Devices panel (devices.js): loopback pages only, read on the same poll
    const D = env.devices && typeof env.devices.createDevices === "function" && $("dev")
      ? env.devices.createDevices({ document: doc, fetch: env.fetch, host: $("dev"), now: env.now,
        hostname: win.location && win.location.hostname, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout }) : null;
    A.devicesTick = D ? D.tick : null;

    // ---- #/terminal[/<key>]: term.js (loaded on the first visit) owns T.host; the patcher never looks inside it
    let T = null;
    let Tfail = false;
    let Tloading = false;
    let termSecret = null;               // taken from the URL fragment before term.js is loaded (handed over once)
    function giveSecret(s) { if (T && T.login) T.login(s); else termSecret = s; }
    function loadTerm() {
      if (T || Tfail || Tloading) return;
      if (!env.loadTerm) { Tfail = true; return; }
      Tloading = true;
      Promise.resolve().then(env.loadTerm).then((mod) => {
        if (!mod || typeof mod.createTerm !== "function") throw new Error("no createTerm");
        T = mod.createTerm(Object.assign({}, env.termEnv || {}, { document: doc, window: win, fetch: env.fetch,
          setTimeout: env.setTimeout, clearTimeout: env.clearTimeout, onChange: () => { S.dirty = true; render(); },
          go: (key) => navigate({ view: "terminal", term: key }, true),
          plans: { count: openPlanCount, open: (repo, extra) => openPlans(repo, extra) },
          loginSecret: termSecret }));
        termSecret = null;
      }).catch(() => { Tfail = true; }).then(() => { Tloading = false; S.dirty = true; render(); });
    }
    /** true when the Terminal view is on the page (else the caller renders the loading / failure note). */
    function termPage(page) {
      loadTerm();
      if (!T) return false;
      setClass(page, "tpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== T.host) page.replaceChildren(T.host);
      T.show(S.route.term, S.route.termPane);
      if (T.plansChanged) T.plansChanged();          // the repo rows' plans badges follow the runs
      return true;
    }

    // ---- #/eureka[/<key>]: eureka_tab.js (loaded on the first visit, after term.js: it reuses its parts) owns E.host
    let E = null;
    let Efail = false;
    let Eloading = false;
    function loadEureka() {
      if (E || Efail || Eloading) return;
      if (!env.loadEureka) { Efail = true; return; }
      Eloading = true;
      Promise.resolve().then(env.loadEureka).then((mod) => {
        if (!mod || typeof mod.createEureka !== "function") throw new Error("no createEureka");
        E = mod.createEureka(Object.assign({}, env.termEnv || {}, { document: doc, window: win, fetch: env.fetch,
          setTimeout: env.setTimeout, clearTimeout: env.clearTimeout,
          onLive: (n) => { if (S.eurekaLive !== n) { S.eurekaLive = n; S.dirty = true; render(); } },
          go: (key) => navigate({ view: "eureka", eureka: key }, true) }));
      }).catch(() => { Efail = true; }).then(() => { Eloading = false; S.dirty = true; render(); });
    }
    /** true when the Eureka view is on the page (else the caller renders the loading / failure note). */
    function eurekaPage(page) {
      loadEureka();
      if (!E) return false;
      setClass(page, "tpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== E.host) page.replaceChildren(E.host);
      E.show(S.route.eureka);
      return true;
    }

    // ---- #/: home.js (env.home, its own script tag) owns H.host and its polls; it runs only while Home is shown
    let H = null;
    function homePage(page) {
      if (!H && env.home && typeof env.home.createHome === "function") {
        H = env.home.createHome({ document: doc, fetch: env.fetch, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout,
          now: env.now, live: env.live, tools: $("tools"), copy: env.copy, runs: () => S.runs, repos: () => S.repos, go: (hash) => navigate(parseRoute(hash), true),
          onTop: (name, sum) => {
            if (S.homeName === name && S.homeSum === sum) return;
            S.homeName = name; S.homeSum = sum; S.dirty = true; render();
          } });
      }
      if (!H) return false;
      setClass(page, "hpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== H.host) page.replaceChildren(H.host);
      H.show();
      return true;
    }

    // ---- the pages with files of their own (<name>.js + <name>.css, loaded on the first visit): window.<Name>Page =
    // {mount(el, feed), unmount()} draws into a host of its own and polls by itself. A file that is missing: Plans and Eureka
    // show this file's own page, Map and Machine one sentence
    // (`feed`: the shell's own copy of runs.json and eureka.json, so a page need not read them again; it hears of new ones by
    // `changed()`. "/" asks its `search()`)
    const feed = { runs: () => S.norm, eureka: () => S.eureka, poll: pollSoon, head: () => $("phead") };
    const PG = {};
    for (const [name, load] of [["plans", env.loadPlans], ["eureka", env.loadEurekaPage], ["map", env.loadMap], ["machine", env.loadMachine]])
      PG[name] = { name, load, mod: null, host: null, on: false, seen: null, state: load ? "" : "absent" };
    const pageOf = (view) => PG[view === "repo" || view === "plan" || view === "run" ? "plans" : view] || null;
    /** true: this view is (or is about to be) drawn by its own page, so the board reads and filters nothing for it. */
    A.ownPage = (view) => { const p = pageOf(view); return !!p && p.state !== "absent"; };
    /** true when the view's own page is on the screen. */
    function ownPage(page, r) {
      const p = pageOf(r.view);
      if (!p) return false;
      if (!p.state) {
        p.state = "loading";
        Promise.resolve().then(p.load).then((mod) => {
          if (!mod || typeof mod.mount !== "function") throw new Error("no page");
          p.mod = mod;
          p.state = "ready";
          if (p.name === "eureka") mod.onLive = (n) => { if (S.eurekaLive !== n) { S.eurekaLive = n; S.dirty = true; render(); } };
        }).catch(() => { p.state = "absent"; }).then(() => { S.dirty = true; render(); });
      }
      if (p.state !== "ready") return false;
      if (!p.on) {
        p.on = true;
        p.seen = r.eureka;
        p.host = el("div", "mhost");
        setClass(page, p.name === "machine" ? "mpage" : p.name === "plans" ? "ppage" : "hpage");
        page.replaceChildren(p.host);
        p.fed = [S.norm, S.eureka];
        p.mod.mount(p.host, feed);
      } else if (p.name === "eureka" && p.seen !== r.eureka) {   // a followed link is a pushState, which tells the page nothing
        p.seen = r.eureka;
        if (win.dispatchEvent && win.Event) win.dispatchEvent(new win.Event("hashchange"));
      }
      return true;
    }
    A.feedPage = () => {
      for (const p of Object.values(PG)) {
        if (!p.on || !p.mod.changed || (p.fed[0] === S.norm && p.fed[1] === S.eureka)) continue;
        p.fed = [S.norm, S.eureka];
        p.mod.changed();
      }
    };
    /** Every own page but the shown one is closed. */
    function pagesOff(shown) {
      for (const p of Object.values(PG)) {
        if (!p.on || p === shown) continue;
        p.on = false;
        if (typeof p.mod.unmount === "function") p.mod.unmount();
      }
    }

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
      if (H && r.view !== "home") H.hide();            // before the Terminal branch returns: no poll of Home behind it
      pagesOff(pageOf(r.view));
      if (E && r.view !== "eureka") E.hide();          // the same: its poll and sockets stop with the tab
      if (r.view === "terminal" && termPage(page)) { renderDlg(); return; }
      if (T) T.hide();
      if (ownPage(page, r)) { renderDlg(); return; }
      if (r.view === "eureka" && !A.ownPage("eureka") && eurekaPage(page)) { renderDlg(); return; }
      if (r.view === "home" && homePage(page)) { renderDlg(); return; }
      A.reuseBegin();
      const next = el("div");
      if (r.view !== "map" && r.view !== "machine" && A.ownPage(r.view)) {
        next.className = "tpage";
        next.append(keyed(empty(r.view === "eureka" ? "Loading Eureka…" : "Loading the plans…"), "pload:" + pageOf(r.view).name));
      } else if (r.view === "repo") renderRepo(next);
      else if (r.view === "plan") renderPlan(next);
      else if (r.view === "run") renderRun(next);
      else if (r.view === "legacy") { next.className = "page"; next.append(empty("Loading…")); }
      else if (r.view === "home" || r.view === "map" || r.view === "machine") {
        next.className = "tpage";
        next.append(keyed(empty(r.view === "home" ? "Home could not be loaded (/web/home.js)." : r.view === "map" ? (PG.map.state === "absent" ? "Comes next." : "Loading the map…")
          : PG.machine.state === "absent" ? "The machine page is not here yet." : "Loading the machine page…"), "note:" + r.view));
      } else if (r.view === "eureka") {
        next.className = "tpage";
        next.append(keyed(empty(Efail ? "The Eureka view could not be loaded (/web/eureka_tab.js)." : "Loading Eureka…"), "eload"));
      } else if (r.view === "terminal") {
        next.className = "tpage";
        next.append(keyed(empty(Tfail ? "The terminal view could not be loaded (/web/term.js)." : "Loading terminal…"), "tload"));
      } else renderPlans(next);
      setClass(page, next.className);
      morphKids(page, next);
      A.settle();
      renderDlg();
      if (S.scrollKey) {                             // a deep-linked node, once it is in the document
        const st = Array.from(page.querySelectorAll(".st")).find((x) => x.getAttribute("data-k") === S.scrollKey);
        if (st) { S.scrollKey = null; if (st.scrollIntoView) st.scrollIntoView({ block: "center" }); }
      }
    }

    // ---- wiring
    const OWNKEYS = ["terminal", "eureka"];
    function onKey(e) {
      if (C && C.key(e)) return;                     // the header's Stop / Restart all dialog (control.js) is modal
      const t = e.target;
      const f = $("filter");
      if (S.rdlg) {                                  // the Repositories tab's repo dialog: the same keys as the Terminal tab's
        S.rdlg.key(e);
        return;
      }
      if (S.dlg) {                                   // modal: Esc closes, Tab stays inside, nothing else reaches the page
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
        if (p && p.on && p.mod.search && p.mod.search()) { e.preventDefault(); return; }
      }
      // Enter / Space on a step or evidence row (role=button) toggles it; on a token / alert button it opens the
      // details (the keydown's default, the browser's own click, is prevented: one open, not two)
      if ((e.key === "Enter" || e.key === " ") && t && t.getAttribute &&
          (t.getAttribute("role") === "button" || (tag === "BUTTON" && t.getAttribute("aria-haspopup") === "dialog"))) {
        e.preventDefault();
        t.click();
      }
    }
    function start() {
      const f = $("filter");
      f.addEventListener("input", () => (S.route.view === "home" ? H && H.find(f.value) : navigate(Object.assign({}, S.route, { q: f.value.slice(0, 200), page: 1 }), false)));
      doc.addEventListener("keydown", onKey);
      doc.addEventListener("click", onDocClick);
      startHistory();
      doc.addEventListener("visibilitychange", () => {
        if (doc.hidden) { if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; }
        else pollSoon();
        if (H && S.route.view === "home") { if (doc.hidden) H.hide(); else H.show(); }
      });
      win.addEventListener("hashchange", applyRoute);
      win.addEventListener("popstate", onPopState);
      applyRoute();
      tick();
    }
    function stop() { S.stopped = true; if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; if (H) H.hide(); pagesOff(null); }
    Object.assign(A, { giveSecret, render });
    return { start, stop, tick, render, navigate, applyRoute, onKey, onDocClick, toggle, shownNow: A.shownNow, state: S };
  }

  B.createApp = createApp;
  if (node) {
    module.exports = B;
    return;
  }
  // the pages' files, loaded on their first visit (fixed same-origin paths only; a missing one rejects and may be asked again).
  // The one loader and list of the whole board: a page that needs another's file (eureka.js: the terminal) asks `ccbLoadAsset`
  const ASSETS = ["/web/term.js", "/web/vendor/xterm/xterm.js", "/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css", "/web/eureka_tab.js",
    "/web/plans.css", "/web/plans.js", "/web/eureka.css", "/web/eureka.js", "/web/map.css", "/web/map.js", "/web/machine.css", "/web/machine.js",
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
  const own = (name) => Promise.all([loadAsset("/web/" + name + ".css"), loadAsset("/web/" + name + ".js")]);
  own("finder").catch(() => null);                 // Ctrl K on every page: it listens by itself (without it: Home's search)
  const boot = () => createApp({
    document, window, fetch: window.fetch.bind(window),
    setTimeout: window.setTimeout.bind(window), clearTimeout: window.clearTimeout.bind(window),
    loadTerm: () => loadAsset("/web/term.js").then(() => window.ccbTerm),
    loadEureka: () => loadAsset("/web/term.js").then(() => window.ccbTerm).then(() => loadAsset("/web/eureka_tab.js")).then(() => window.ccbEureka),
    loadPlans: () => own("plans").then(() => window.PlansPage), loadEurekaPage: () => own("eureka").then(() => window.EurekaPage),
    loadMap: () => own("map").then(() => window.MapPage), loadMachine: () => own("machine").then(() => window.MachinePage),
    copy: (t) => (window.navigator.clipboard ? window.navigator.clipboard.writeText(t) : Promise.reject(new Error("no clipboard"))),
    home: window.ccbHome, live: window.ccbLive, control: window.ccbControl, devices: window.ccbDevices,
    termEnv: { loadAsset, live: window.ccbLive, WebSocket: window.WebSocket, ResizeObserver: window.ResizeObserver,
      getComputedStyle: (e) => window.getComputedStyle(e),
    },
  }).start();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();

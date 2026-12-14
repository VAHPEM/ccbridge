/* ccbridge run board: one page app for every repo's runs (home, repo history, plan wave graph, task steps), fed by
   the graph server's read-only JSON API (/api/runs-delta.json, /api/run/<id>.json). Plain ES2020, no build step, no
   external resources. Every text from the data goes into the DOM with textContent / setAttribute on fixed attribute
   names: workers may have read hostile samples. Under node (`module` defined) createApp and the pure logic are
   exported for tests/test_web_board.py instead of booting.
   This file is the entry, loaded last: Terminal, Overview, Eureka and Log pages, render(), keys, start, boot. The rest is in board_*.js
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
      startHistory, applyRoute, toggle, empty, renderTop, renderHome, renderRepo, renderPlan, renderRun, closeDlg,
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
    S.eurekaLive = 0;                    // live Eurekas across repos (the tab's badge), from the Eureka tab's own poll
    S.lastEureka = null;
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

    // ---- #/overview: overview_tab.js (loaded on the first visit, after term.js: it reuses its parts) owns O.host.
    // The feed (GET /api/overview.json, ETag / 304) is read here while the board is open, every OV_MS on the tab and
    // OV_IDLE_MS elsewhere: its `running` is the tab's count (S.overviewRunning, else runs.json's B.runningPlans), its
    // document goes to the tab (a 304 or the same text: nothing redrawn). Only with the tab's loader (index.html's boot).
    const OV_MS = 5000;
    const OV_IDLE_MS = 15000;
    let O = null;
    let Ofail = false;
    let Oloading = false;
    S.overviewRunning = null;
    const OV = { timer: null, busy: false, etag: null, text: null, doc: null, on: false };
    function loadOverview() {
      if (O || Ofail || Oloading) return;
      if (!env.loadOverview) { Ofail = true; return; }
      Oloading = true;
      Promise.resolve().then(env.loadOverview).then((mod) => {
        if (!mod || typeof mod.createOverview !== "function") throw new Error("no createOverview");
        O = mod.createOverview(Object.assign({}, env.termEnv || {}, { document: doc, window: win, fetch: env.fetch,
          setTimeout: env.setTimeout, clearTimeout: env.clearTimeout, now: env.now }));
        if (OV.doc) O.feed(OV.doc);
      }).catch(() => { Ofail = true; }).then(() => { Oloading = false; S.dirty = true; render(); });
    }
    function overviewStop() { if (OV.timer !== null) { env.clearTimeout(OV.timer); OV.timer = null; } }
    function overviewPoll() {
      overviewStop();
      if (!env.loadOverview || S.stopped || doc.hidden || OV.busy) return;
      OV.busy = true;
      env.fetch("/api/overview.json", { headers: OV.etag ? { "If-None-Match": OV.etag } : {}, cache: "no-store",
        credentials: "same-origin", redirect: "error" }).then(async (res) => {
        if (res.status === 304) return;
        if (res.status !== 200) throw new Error("HTTP " + res.status);
        const text = await res.text();
        OV.etag = res.headers && res.headers.get ? res.headers.get("ETag") : null;
        if (text === OV.text) return;
        const j = JSON.parse(text);
        if (!j || typeof j !== "object" || Array.isArray(j)) throw new Error("not a feed");
        OV.text = text;
        OV.doc = j;
        const n = Number.isInteger(j.running) && j.running >= 0 ? j.running : null;
        if (n !== S.overviewRunning) { S.overviewRunning = n; S.dirty = true; }
        if (O) O.feed(j);
      }).catch(() => {}).then(() => {                // an error keeps what the tab and the label had
        OV.busy = false;
        render();
        if (!S.stopped && !doc.hidden) OV.timer = env.setTimeout(overviewPoll, S.route.view === "overview" ? OV_MS : OV_IDLE_MS);
      });
    }
    /** true when the Overview view is on the page (else the caller renders the loading / failure note). */
    function overviewPage(page) {
      loadOverview();
      if (!O) return false;
      setClass(page, "tpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== O.host) page.replaceChildren(O.host);
      O.show();
      return true;
    }

    // ---- #/logs[/<stream>[/<key>]]: logs.js (env.logs, its own script tag) owns L.host, like T.host above
    let L = null;
    function logsPage(page) {
      if (!L && env.logs && typeof env.logs.createLogs === "function") {
        L = env.logs.createLogs({ document: doc, fetch: env.fetch, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout });
      }
      if (!L) return false;
      setClass(page, "tpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== L.host) page.replaceChildren(L.host);
      L.show(S.route.logStream, S.route.logKey);
      return true;
    }

    function render() {
      if (!S.dirty) return;
      S.dirty = false;
      S.shown = A.shownNow();
      const r = S.route;
      if (r.view === "legacy" && S.loaded) {          // #run=<id>: the run's page in the new routes
        const run = S.byId.get(r.id);
        navigate(run ? Object.assign(parseRoute(runRoute(run, r.p))) : parseRoute("#/"), false);
        return;
      }
      if (r.view === "terminal" && r.term) S.lastTerm = r.term;
      if (r.view === "eureka") S.lastEureka = r.eureka;
      if ((r.view === "overview") !== OV.on) {         // entering the tab: the feed read at once, then at its pace
        OV.on = r.view === "overview";
        if (OV.on && !OV.busy) overviewPoll();
      }
      renderTop();
      const page = $("page");
      if (L && r.view !== "logs") L.hide();             // before the Terminal branch returns: no log poll behind it
      if (E && r.view !== "eureka") E.hide();          // the same: its poll and sockets stop with the tab
      if (O && r.view !== "overview") O.hide();        // its pane socket and pane-state poll too (the feed poll stays)
      if (r.view === "terminal" && termPage(page)) { renderDlg(); return; }
      if (T) T.hide();
      if (r.view === "eureka" && eurekaPage(page)) { renderDlg(); return; }
      if (r.view === "overview" && overviewPage(page)) { renderDlg(); return; }
      if (r.view === "logs") S.lastLog = { stream: r.logStream, key: r.logKey };
      if (r.view === "logs" && logsPage(page)) { renderDlg(); return; }
      A.reuseBegin();
      const next = el("div");
      if (r.view === "repo") renderRepo(next);
      else if (r.view === "plan") renderPlan(next);
      else if (r.view === "run") renderRun(next);
      else if (r.view === "legacy") { next.className = "page"; next.append(empty("Loading…")); }
      else if (r.view === "logs") { next.className = "tpage"; next.append(keyed(empty("The log view could not be loaded (/web/logs.js)."), "lload")); }
      else if (r.view === "overview") {
        next.className = "tpage";
        next.append(keyed(empty(Ofail ? "The Overview view could not be loaded (/web/overview_tab.js)." : "Loading Overview…"), "oload"));
      } else if (r.view === "eureka") {
        next.className = "tpage";
        next.append(keyed(empty(Efail ? "The Eureka view could not be loaded (/web/eureka_tab.js)." : "Loading Eureka…"), "eload"));
      } else if (r.view === "terminal") {
        next.className = "tpage";
        next.append(keyed(empty(Tfail ? "The terminal view could not be loaded (/web/term.js)." : "Loading terminal…"), "tload"));
      } else renderHome(next);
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
    function onKey(e) {
      if (C && C.key(e)) return;                     // the header's Stop / Restart all dialog (control.js) is modal
      if (S.navOpen && e.key === "Escape") { if (e.preventDefault) e.preventDefault(); A.setNavOpen(false); return; }   // a phone's tabs menu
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
      if (e.key === "Escape" && t === f) {
        f.value = "";
        navigate(Object.assign({}, S.route, { q: "" }), false);
        f.blur();
        e.preventDefault();
        return;
      }
      const tag = t && t.tagName ? String(t.tagName).toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (S.route.view === "terminal" || S.route.view === "eureka" || S.route.view === "overview" || S.route.view === "logs") return;   // keys there belong to the panes / the Log tab
      if (e.key === "/") { e.preventDefault(); f.focus(); return; }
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
      f.addEventListener("input", () => navigate(Object.assign({}, S.route, { q: f.value.slice(0, 200), page: 1 }), false));
      doc.addEventListener("keydown", onKey);
      doc.addEventListener("click", onDocClick);
      startHistory();
      doc.addEventListener("visibilitychange", () => {
        if (doc.hidden) { if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; overviewStop(); }
        else { pollSoon(); overviewPoll(); }
      });
      win.addEventListener("hashchange", applyRoute);
      win.addEventListener("popstate", onPopState);
      applyRoute();
      tick();
      overviewPoll();
    }
    function stop() { S.stopped = true; if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; overviewStop(); }
    Object.assign(A, { giveSecret, render });
    return { start, stop, tick, render, navigate, applyRoute, onKey, onDocClick, toggle, shownNow: A.shownNow, state: S };
  }

  B.createApp = createApp;
  if (node) {
    module.exports = B;
    return;
  }
  // the Terminal and Eureka tabs' files, loaded on their first visit (fixed same-origin paths only; a missing one rejects)
  const ASSETS = ["/web/term.js", "/web/vendor/xterm/xterm.js", "/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css", "/web/eureka_tab.js",
    "/web/overview_tab.js"];
  const assets = new Map();
  function loadAsset(url) {
    if (!ASSETS.includes(url)) return Promise.reject(new Error("refused asset"));
    if (!assets.has(url)) {
      assets.set(url, new Promise((resolve, reject) => {
        const css = url.endsWith(".css");
        const e = document.createElement(css ? "link" : "script");
        e.addEventListener("load", () => resolve(), { once: true });
        e.addEventListener("error", () => { if (e.parentNode) e.parentNode.removeChild(e); reject(new Error("missing " + url)); }, { once: true });
        if (css) { e.rel = "stylesheet"; e.href = url; } else { e.async = false; e.src = url; }
        document.head.append(e);
      }));
    }
    return assets.get(url);
  }
  const boot = () => createApp({
    document, window, fetch: window.fetch.bind(window),
    setTimeout: window.setTimeout.bind(window), clearTimeout: window.clearTimeout.bind(window),
    loadTerm: () => loadAsset("/web/term.js").then(() => window.ccbTerm),
    loadEureka: () => loadAsset("/web/term.js").then(() => window.ccbTerm).then(() => loadAsset("/web/eureka_tab.js")).then(() => window.ccbEureka),
    loadOverview: () => loadAsset("/web/term.js").then(() => window.ccbTerm).then(() => loadAsset("/web/overview_tab.js")).then(() => window.ccbOverview),
    logs: window.ccbLogs, control: window.ccbControl, devices: window.ccbDevices,
    termEnv: { loadAsset, WebSocket: window.WebSocket, ResizeObserver: window.ResizeObserver,
      getComputedStyle: (e) => window.getComputedStyle(e),
    },
  }).start();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();

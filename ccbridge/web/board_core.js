/* ccbridge run board, the app's state `S`, element builders, the DOM patcher, polling, navigation.
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { MORPH_ATTRS, POLL_MS, LIVE_QUIET, isStr, validRunId, runApi, safeHref, nextDelay, isRunning, normalizeEureka, normalizeRuns, normalizeGraph,
    applyDelta, parseRoute, takeSecret, refRoute, routeHash } = B;

  B.parts.push(function (A) {
    const { env } = A;

    const doc = env.document;
    const win = env.window;
    const now = () => (env.now ? env.now() : Date.now());
    const S = {
      route: parseRoute(""), runs: [], byId: new Map(), repos: [], needs: [], handling: [], slots: { running: null, max: null }, termWaiting: null, termQuiet: null,
      usage: { total_7d: null }, dlg: null, lastTerm: null, homeName: "", homeSum: "", eurekaLive: 0, lastEureka: null,
      eureka: null, eurekaSig: "null",                // null: no endpoint (an older server) or no answer yet
      norm: null, held: null,                               // runs.json as the page holds it: {version, doc}
      quiet: 0, slowAt: -Infinity, slowGap: 0,        // runs polls unchanged in a row; eureka / graphs last asked: when,
                                                      // and the poll intervals since (timers that do not follow the clock)
      memory: null, shown: null, loaded: false, graphs: new Map(), cache: new Map(), open: new Set(),
      errors: 0, timer: null, busy: false, again: false, stopped: false, dirty: true, scrollKey: null,
    };
    const $ = (id) => doc.getElementById(id);

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(parent, ...kids) { for (const k of kids) if (k) parent.append(k); return parent; }
    function anchor(href, cls, text) {
      const a = el("a", cls, text);
      if (safeHref(href)) a.setAttribute("href", href);
      return a;
    }
    function icon(cls) { const i = el("span", "ico " + cls); i.setAttribute("aria-hidden", "true"); return i; }
    function keyed(e, k) { e.setAttribute("data-k", k); return e; }
    /** The handler lives in e._h: the patcher hands a reused element the fresh closure of the latest render (and a
     *  listener when the reused element was built without one, e.g. a pager button that was disabled). */
    function listen(e, type) {
      e._bound = type;
      e.addEventListener(type, (ev) => {
        if (type === "click" && ev && ev.stopPropagation) ev.stopPropagation();
        if (e._h) e._h(type === "change" ? e.value : ev);
      });
    }
    function onClick(e, fn) { e._h = fn; listen(e, "click"); return e; }

    // ---- the DOM patcher: every render builds a fresh tree and patches the document to it, so elements that did not
    // change are kept as they are (focus, text selection, an open <select>, scroll offsets, expanded rows).
    function keyOf(x) {
      if (x.nodeType !== 1) return null;
      if (x._keep) return x._key;
      const k = x.getAttribute("data-k");
      if (k !== null) return x.tagName + "|" + k;
      const h = x.tagName === "A" ? x.getAttribute("href") : null;
      return h !== null ? "A|" + h : null;
    }
    function sameKind(a, b) { return a.nodeType === b.nodeType && (a.nodeType !== 1 || a.tagName === b.tagName); }
    function morph(o, n) {
      for (const name of MORPH_ATTRS) {
        const v = n.getAttribute(name);
        if (v === null) { if (o.getAttribute(name) !== null) o.removeAttribute(name); }
        else if (o.getAttribute(name) !== v) o.setAttribute(name, v);
      }
      if (o._h !== n._h) o._h = n._h;
      if (n._bound && !o._bound) listen(o, n._bound);
      const nv = o.tagName === "SELECT" ? n.value : null;   // before morphKids may move n's options into o
      morphKids(o, n);
      if (nv !== null && o.value !== nv) o.value = nv;
    }

    // ---- reuse: a part of a view built from the same inputs as the element now on the page is not built again. `reuse`
    // hands out a stub (same tag and key, no content) that stands for that element; the patcher keeps the element as it
    // is when the stub meets it, else builds the part after all. Inputs (`deps`) are compared by identity
    // (`normalizeRuns` hands out the same object for what did not change) or value (texts, numbers).
    let reused = new Map();                          // key -> {deps, node}: the parts of the last render
    let reusing = new Map();                         // the same for the render under way
    let stubs = [];                                  // the stubs handed out by the render under way
    function reuseBegin() { reused = reusing; reusing = new Map(); stubs = []; }
    function sameDeps(a, b) { return a.length === b.length && a.every((x, i) => x === b[i]); }
    function reuse(key, deps, build) {
      const was = reused.get(key);
      const entry = { deps, node: null };
      reusing.set(key, entry);
      let e;
      if (was && was.node && sameDeps(was.deps, deps)) {
        e = doc.createElement(was.node.tagName);
        e._key = keyOf(was.node);                      // the stub matches by its element's key (no attribute copied)
        e._keep = was.node;
        e._build = build;
        stubs.push(e);
      } else entry.node = e = build();               // the patcher moves `node` to the element it lands on
      e._entry = entry;
      return e;
    }
    /** A stub that did not meet its element: the part, built now. */
    function built(stub) {
      stub._used = true;
      const e = stub._build();
      e._entry = stub._entry;
      stub._entry.node = e;
      return e;
    }
    /** After a patch: a stub that came onto the page inside a new element (one the patcher inserted whole) is built. */
    function settle() {
      for (let i = 0; i < stubs.length; i++) {        // `built` may hand out more
        const s = stubs[i];
        if (s._used || !s.isConnected) continue;
        const e = built(s);
        s.parentNode.insertBefore(e, s);
        s.parentNode.removeChild(s);
      }
    }
    function morphKids(o, n) {
      const olds = Array.from(o.childNodes);
      const news = Array.from(n.childNodes);
      const byKey = new Map();
      for (const c of olds) {
        const k = keyOf(c);
        if (k !== null) { if (!byKey.has(k)) byKey.set(k, []); byKey.get(k).push(c); }
      }
      const used = new Set();
      let cur = 0;
      const plan = news.map((nc) => {
        const k = keyOf(nc);
        if (k !== null) {
          const c = (byKey.get(k) || []).find((x) => !used.has(x));
          if (c) { used.add(c); return c; }
          return null;
        }
        while (cur < olds.length && (used.has(olds[cur]) || keyOf(olds[cur]) !== null)) cur++;
        if (cur < olds.length && sameKind(olds[cur], nc)) { used.add(olds[cur]); return olds[cur++]; }
        return null;
      });
      for (const c of olds) if (!used.has(c)) o.removeChild(c);       // first, so a kept element never has to move
      news.forEach((nc, i) => {
        const m = plan[i];
        let node = nc;
        if (m) {
          node = m;
          if (m.nodeType === 3) { if (m.nodeValue !== nc.nodeValue) m.nodeValue = nc.nodeValue; }
          else if (nc._keep === m) nc._used = true;                     // a stub on its own element: kept as it is
          else morph(m, nc._keep ? built(nc) : nc);
        } else if (nc._keep) node = built(nc);
        if (nc._entry) nc._entry.node = node;
        const at = o.childNodes[i] || null;
        if (at !== node) o.insertBefore(node, at);
      });
    }
    function setText(e, t) { if (e.textContent !== t) e.textContent = t; }
    function setClass(e, c) { if (e.className !== c) e.className = c; }

    // ---- fetching (same-origin /api/ only, ETag revalidation)
    function send(path, etag) {
      if (!isStr(path) || !path.startsWith("/api/")) throw new Error("refused path");
      return env.fetch(path, { headers: etag ? { "If-None-Match": etag } : {}, cache: "no-store", credentials: "same-origin",
        redirect: "error" });
    }
    /** -> {status: 200|404|413|4xx|"bad", changed, json}; throws on network errors and 5xx / other statuses. */
    async function fetchJSON(path) {
      const prev = S.cache.get(path);
      const res = await send(path, prev && prev.etag);
      if (res.status === 304 && prev) return { status: prev.status, changed: false, json: prev.json };
      // the server answered: 404 (no graph.json yet), 413 (graph.json too large) and other 4xx are states, not outages
      if (res.status !== 200 && !(res.status >= 400 && res.status < 500)) throw new Error("HTTP " + res.status);
      const text = await res.text();
      const etag = res.headers && res.headers.get ? res.headers.get("ETag") : null;
      let status = res.status;
      let json = null;
      if (status === 200) {
        try { json = JSON.parse(text); } catch (e) { status = "bad"; }
      }
      const changed = !prev || prev.status !== status || prev.text !== text;
      if (!changed) { prev.etag = etag || prev.etag; return { status, changed: false, json: prev.json }; }
      S.cache.set(path, { status, etag, text, json });
      return { status, changed: true, json };
    }
    /** What changed in runs.json since the version of `held` (everything without one) -> the JSON text, null: nothing. */
    async function askRuns(held) {
      const res = await send("/api/runs-delta.json" + (held ? "?since=" + encodeURIComponent(held.version) : ""),
        held && '"' + held.version + '"');
      if (res.status === 304 && held) return null;
      if (res.status !== 200) throw new Error("runs-delta.json " + res.status);
      return res.text();
    }
    /** An answer applied to `held` and checked, nothing of the app's state touched: throws before anything changes. */
    function readRuns(held, text) {
      const next = applyDelta(held, JSON.parse(text));
      return { next, n: normalizeRuns(next.doc, S.memory) };
    }
    async function pollRuns() {
      let held = S.held;
      let text = await askRuns(held);
      if (text === null) { S.quiet += 1; return; }
      let got;
      try {
        got = readRuns(held, text);
      } catch (e) {                 // not an answer to what the page holds: drop that, ask for everything at once
        S.held = null;
        if (!held) throw e;         // everything was wrong: an error on every poll until it changes
        got = readRuns(null, await askRuns(null));
      }
      const n = got.n;
      S.quiet = held && got.next.version === held.version ? S.quiet + 1 : 0;
      S.held = got.next;
      S.memory = n.memory;
      S.norm = n;                   // whole, for a page that draws from it (board.js `feed`)
      S.loaded = true;              // what changed, and whether this view shows it: `A.shownNow` after the polls
      if (S.runs !== n.runs) S.byId = new Map(n.runs.map((x) => [x.id, x]));
      S.runs = n.runs;
      S.repos = n.repos;
      S.needs = n.needs;
      S.handling = n.handling;
      S.slots = n.slots;
      S.usage = n.usage;
      S.termWaiting = n.termWaiting;
      S.termQuiet = n.termQuiet;
      if (refRoute(S.route, S.runs, S.byId)) applyRoute();    // a short ref the page could not name before the runs came
    }
    async function pollEureka() {
      const r = await fetchJSON("/api/eureka.json");
      if (!r.changed) return;
      const data = r.status === 200 ? normalizeEureka(r.json) : null;
      const sig = JSON.stringify(data);                // only `generated` may have moved
      if (sig === S.eurekaSig) return;
      S.eurekaSig = sig;
      S.eureka = data;
      S.dirty = true;
    }
    async function pollGraph(id) {
      const path = runApi(id);
      if (!path) return;
      const r = await fetchJSON(path);
      if (!r.changed && S.graphs.has(id)) return;
      if (r.status === 200) S.graphs.set(id, { status: "ok", g: normalizeGraph(r.json) });
      else if (r.status === 404) S.graphs.set(id, { status: "missing", g: null });
      else if (r.status === 413) S.graphs.set(id, { status: "toolarge", g: null });
      else if (r.status === "bad") S.graphs.set(id, { status: "bad", g: null });
      else S.graphs.set(id, { status: "error", code: r.status, g: null });
      S.dirty = true;
    }
    /** Only the run the page shows needs its graph.json; the others' caches are dropped. */
    function graphIds() {
      const v = S.route.view;
      const ids = !(A.ownPage && A.ownPage(v)) && (v === "plan" || v === "run" || v === "legacy") && validRunId(S.route.id) ? [S.route.id] : [];
      const dp = S.dlg && S.dlg.src.kind === "plans" ? S.dlg.src.plan : null;      // the plans dialog's wave board
      if (validRunId(dp) && !ids.includes(dp)) ids.push(dp);
      return ids;
    }
    function prune() {
      const keep = new Set(graphIds());
      for (const id of [...S.graphs.keys()]) if (!keep.has(id)) S.graphs.delete(id);
      for (const path of [...S.cache.keys()]) {
        if (path !== "/api/eureka.json" && ![...keep].some((id) => runApi(id) === path)) S.cache.delete(path);
      }
    }
    async function tick() {
      if (S.timer !== null) env.clearTimeout(S.timer);    // a direct call must not leave the pending poll behind
      S.timer = null;
      if (S.stopped || doc.hidden) return;
      if (S.busy) { S.again = true; return; }
      S.busy = true;
      const began = now();
      let ok = true;
      try {
        await pollRuns();
        if (!doc.hidden) {                                // hidden meanwhile: nothing more is fetched
          // eureka.json and a run's graph keep the 2.5 s pace while runs polls go faster (review F3); a graph the page
          // has not loaded yet (a new view) is asked at once. An Eureka error is no outage of the board: the panel
          // keeps what it had until the next poll
          const slow = Math.max(began - S.slowAt, S.slowGap) >= POLL_MS - 50;
          if (slow) { S.slowAt = began; S.slowGap = 0; }
          const eureka = slow ? pollEureka().catch(() => {}) : null;
          const res = await Promise.allSettled(graphIds().filter((id) => slow || !S.graphs.has(id)).map(pollGraph));
          if (res.some((x) => x.status === "rejected")) ok = false;
          await eureka;
        }
      } catch (e) {
        ok = false;
      } finally {
        S.busy = false;
      }
      S.errors = ok ? 0 : S.errors + 1;
      banner();
      if (A.controlTick) A.controlTick();               // the header's Stop / Restart all: at most once per 5 s (control.js)
      if (A.devicesTick) A.devicesTick();               // the header's Devices panel (devices.js), same rhythm
      if (!S.dirty && S.shown) {                          // else it is rendered anyway
        const shown = A.shownNow();
        S.dirty = shown.length !== S.shown.length || shown.some((x, i) => x !== S.shown[i]);
      }
      A.render();
      // after a success the next poll comes one interval (2.5 s, 1 s while a run runs) after this one began, not after
      // it ended (changes show within one interval); after a failure the full backoff holds, however long it took
      const delay = pace();
      S.slowGap += delay;
      const spent = ok ? Math.min(Math.max(0, now() - began), delay) : 0;
      if (S.again) { S.again = false; schedule(0); } else schedule(delay - spent);
      if (A.feedPage) A.feedPage();                      // last: whatever a page does, the next poll is set
    }
    function schedule(delay) {
      if (S.timer !== null) env.clearTimeout(S.timer);
      S.timer = null;
      if (S.stopped || doc.hidden) return;
      S.timer = env.setTimeout(tick, delay === undefined ? pace() : delay);
    }
    /** A board view polls sooner while a run runs (its job writes every few s; the Terminal page shows no job rows:
        2.5 s) until `LIVE_QUIET` runs polls in a row found nothing new (a "running" no job writes to: back to
        2.5 s until runs.json changes again); a failure's backoff is never shortened. */
    function pace() {
      const v = S.route.view;
      return nextDelay(S.errors, v !== "terminal" && S.quiet < LIVE_QUIET && S.runs.some(isRunning));
    }
    function pollSoon() { if (S.busy) S.again = true; else schedule(0); }
    function banner() {
      const b = $("banner");
      if (!S.errors) { setClass(b, "banner hidden"); setText(b, ""); return; }
      setClass(b, "banner");
      setText(b, "server unreachable, retrying in " + Math.round(nextDelay(S.errors) / 1000) + " s");
    }

    // ---- navigation. Internal links are followed here (pushState): a new page opens at its top. Each history entry
    // carries a key ({k}); the scroll offset of the page being left is kept per key, so back / forward restore it.
    // Selects and the pager use navigate().
    const ys = new Map();
    let entryKey = null;
    let keySeq = 0;
    function newKey() { keySeq++; return Date.now() + "." + keySeq; }
    function keepScroll() { if (entryKey !== null) ys.set(entryKey, Math.round(win.scrollY || 0)); }
    function pushEntry(h) {
      keepScroll();
      entryKey = newKey();
      win.history.pushState({ k: entryKey }, "", h);
    }
    function scrollTop() { if (win.scrollTo) win.scrollTo(0, 0); }
    function navigate(r, push) {
      const h = routeHash(r);
      if (h === routeHash(S.route) && h === win.location.hash) return;
      if (push) pushEntry(h); else win.history.replaceState({ k: entryKey }, "", h);
      applyRoute();
    }
    function follow(h) {
      if (h === win.location.hash) { scrollTop(); return; }
      pushEntry(h);
      applyRoute();
      if (!S.route.p) scrollTop();                // a ?p= deep link scrolls to its node instead
    }
    function onDocClick(e) {
      if (!e || e.defaultPrevented || (e.button || 0) !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      let a = e.target;
      for (let i = 0; a && i < 64 && a.tagName !== "A"; i++) a = a.parentNode;
      if (!a || a.tagName !== "A" || !a.getAttribute) return;
      const h = a.getAttribute("href");
      if (!isStr(h) || !h.startsWith("#/")) return;   // anything else: the browser's own way
      if (e.preventDefault) e.preventDefault();
      follow(h);
    }
    function onPopState(e) {
      keepScroll();                               // the page being left: still on screen while popstate runs
      const st = e && e.state;
      entryKey = st && isStr(st.k) ? st.k : null;
      applyRoute();
      const y = entryKey !== null ? ys.get(entryKey) : undefined;
      if (y !== undefined && win.scrollTo) win.scrollTo(0, y);
    }
    /** At start: this history entry gets its key; the login secret leaves the URL first. */
    function startHistory() {
      if (win.history && "scrollRestoration" in win.history) win.history.scrollRestoration = "manual";
      const hs = win.history ? win.history.state : null;
      entryKey = hs && isStr(hs.k) ? hs.k : newKey();
      grabSecret();
      if (!hs || hs.k !== entryKey) win.history.replaceState({ k: entryKey }, "", win.location.hash || "#/");
    }
    function nodeKey(runId, nodeId) { return "n:" + runId + ":" + nodeId; }
    /** `ccbridge term open`'s secret: out of the address bar and this history entry before anything else. */
    function grabSecret() {
      const ts = takeSecret(win.location.hash);
      if (!ts) return;
      win.history.replaceState({ k: entryKey }, "", ts.hash || "#/");
      A.giveSecret(ts.secret);
    }
    function applyRoute() {
      grabSecret();
      const prev = S.route;
      let r = parseRoute(win.location.hash);
      const byRef = refRoute(r, S.runs, S.byId);          // `#/r/<repo>/plan/P3`: the page of its id, whose URL shows it
      if (byRef) { win.history.replaceState({ k: entryKey }, "", routeHash(byRef)); r = parseRoute(routeHash(byRef)); }
      S.route = r;
      if (S.rdlg && A.pageOfRoute(prev) !== A.pageOfRoute(r)) S.rdlg.done();
      if (S.dlg && S.dlg.from !== A.pageOfRoute(r)) { S.dlg = null; A.dropDlg(); }
      if (r.p && r.id && (r.p !== prev.p || r.id !== prev.id)) {      // a deep link opens the node and its parents
        let id = r.p;
        for (let i = 0; i < 64 && id; i++) { S.open.add(nodeKey(r.id, id)); id = id.includes(".") ? id.slice(0, id.lastIndexOf(".")) : null; }
        S.scrollKey = r.p;
      }
      const f = $("filter");
      if (f.value !== r.q && doc.activeElement !== f) f.value = r.q;
      prune();
      S.dirty = true;
      A.render();
      if (r.id !== prev.id || r.view !== prev.view) pollSoon();
    }
    function toggle(key) {
      if (S.open.has(key)) S.open.delete(key); else S.open.add(key);
      S.dirty = true;
      A.render();
    }

    Object.assign(A, { doc, win, now, S, $, el, add, anchor, icon, keyed, listen, onClick, morphKids, reuse, reuseBegin, settle, setClass, tick,
      pollSoon, navigate, onDocClick, onPopState, startHistory, nodeKey, applyRoute, toggle });
  });
})();

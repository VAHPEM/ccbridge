/* ccbridge run board, Overview tab (#/overview, docs/overview.md "Contract: web tab"): on the left the Overview pane,
   the one Claude Code session Ve types to (pane "ov" of the key GET /api/term/overview names; "Open" posts
   {"op": "open"} while it does not run, once by itself on the first visit), built with the Terminal tab's own parts
   (term_*.js, `L.parts`) run as a second view, like eureka_tab.js: its card chrome (buildPane, kind "eureka": no
   Start / Stop / close, only Restart, asked in the page), its xterm adapter and connection (attach, view, reattach).
   On the right a free column computed by code (0 tokens) from the feed GET /api/overview.json, which board.js reads
   (ETag / 304) and hands over with `feed(doc)`: the running plans' cards (repo, short + title linking to the plan page,
   owner linking to its Terminal pane, steps bar, current step, next, waiting), the paused ones below, greyed with
   their idle reason, then the notable events newest first, the severe ones styled apart. An unchanged feed redraws
   nothing. Every text from the server goes into the DOM with textContent; links are built here from validated keys.
   The pane state is read every PANE_MS while the tab is shown and the page visible; leaving the tab closes the socket
   (the pane keeps running on the server). Every POST carries the login cookie, Origin and X-CCB-Token (the parts'
   api); the page never types into a pane. board.js loads this file after term.js (window.ccbOverview: a promise);
   under node (`module` defined) the module and its pure logic are exported for tests/test_overview_tab.py. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const PANE_MS = 5000;
  const PID = "ov";
  const STATES = ["running", "exited", "stopped"];
  const SEVERE = ["merge_failed", "merge_conflict", "job_failed", "job_lost"];   // = overview_feed.SEVERE
  const RUN_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;                         // = board_base validRunId
  const isStr = (x) => typeof x === "string";
  const str = (x, n) => (isStr(x) ? x.slice(0, n || 400) : "");
  const count = (x) => (Number.isInteger(x) && x >= 0 ? x : 0);
  const num = (x) => (Number.isFinite(x) && x > 0 ? x : null);

  /** One feed card -> the fields the column shows; null when it names no plan. */
  function normalizeCard(c) {
    if (!c || typeof c !== "object" || !isStr(c.plan) || !c.plan) return null;
    const st = c.steps && typeof c.steps === "object" ? c.steps : {};
    const op = c.owner_pane && typeof c.owner_pane === "object" ? c.owner_pane : null;
    const cur = c.current && typeof c.current === "object" && isStr(c.current.id) ? c.current : null;
    return { repo: str(c.repo, 200), repo_key: str(c.repo_key, 200), plan: str(c.plan, 128),
      run: RUN_ID_RE.test(str(c.run, 128)) ? c.run : str(c.plan, 128), short: str(c.short, 40) || str(c.plan, 128),
      title: str(c.title, 300), owner: str(c.owner, 200),
      owner_pane: op && isStr(op.repo_key) && Number.isInteger(op.pane) ? { repo_key: str(op.repo_key, 200), pane: op.pane } : null,
      done: count(st.done), total: count(st.total), current: cur ? { id: str(cur.id, 40), title: str(cur.title, 300) } : null,
      next: str(c.next, 300), waiting: str(c.waiting, 200), active: c.active !== false,
      idle_reason: str(c.idle_reason, 300) };
  }
  /** The feed -> {running, cards (active first, in the feed's order), paused, events (newest first)}. */
  function normalizeFeed(j) {
    const all = (j && Array.isArray(j.cards) ? j.cards : []).slice(0, 500).map(normalizeCard).filter(Boolean);
    const events = (j && Array.isArray(j.events) ? j.events : []).slice(0, 200)
      .filter((e) => e && typeof e === "object" && isStr(e.kind) && isStr(e.text))
      .map((e) => ({ id: str(e.id, 300), ts: num(e.ts), repo: str(e.repo, 200), plan: str(e.plan, 40), kind: str(e.kind, 40),
        severe: e.severity === "severe" || SEVERE.includes(e.kind), text: str(e.text, 200) }))
      .sort((a, b) => (b.ts || 0) - (a.ts || 0));
    const cards = all.filter((c) => c.active);
    return { running: Number.isInteger(j && j.running) && j.running >= 0 ? j.running : cards.length, cards,
      paused: all.filter((c) => !c.active), events };
  }
  /** The plan page of a card: by its runs.json id (`run`: an adopted run's folder name), else its task id. */
  function planHash(c) {
    const id = RUN_ID_RE.test(c.run || "") ? c.run : c.plan;
    return c.repo && !/[\x00-\x1f\x7f]/.test(c.repo) && RUN_ID_RE.test(id)
      ? "#/r/" + encodeURIComponent(c.repo) + "/plan/" + encodeURIComponent(id) : null;
  }
  const two = (n) => (n < 10 ? "0" : "") + n;
  /** "HH:MM" today, else "Mon D HH:MM" (local time; `nowMs` in ms). */
  function fmtTime(ts, nowMs) {
    const d = new Date(ts * 1000);
    const hm = two(d.getHours()) + ":" + two(d.getMinutes());
    if (new Date(nowMs).toDateString() === d.toDateString()) return hm;
    return ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getMonth()] + " " + d.getDate() + " " + hm;
  }
  function headLine(f) {
    return f.running + (f.running === 1 ? " plan runs" : " plans run") + (f.paused.length ? " · " + f.paused.length + " paused" : "");
  }

  function create(L, env) {
    const A = { env };
    for (const part of L.parts) part(A);            // a second Terminal view: its own state, token and sockets
    const { S, el, button, api, ensureAdapter, buildPane, mount, dispose, paint, attach, view, reattach, setMsg, ask, dropAsk,
      alive, doc, main } = A;
    const O = { shown: false, timer: null, busy: false, key: null, state: null, p: null, mounting: false, opened: false,
      sig: null, f: null, renders: 0, err: "" };
    const nowMs = () => (env.now ? env.now() : Date.now());

    const host = el("div", "overview");
    host.setAttribute("data-k", "overview");
    const left = el("section", "ovleft");
    const line = el("span", "ovstate");
    const bOpen = button("tb ovopen hidden", "Open", "open the Overview pane", () => { openPane(); });
    const head = el("div", "ovhead");
    head.append(el("h1", null, "Overview"), line, bOpen);
    const errEl = el("div", "tbad hidden");
    main.className = "tmain ovmain";                // the pane card; the in-page question (ask) goes after it
    left.append(head, errEl, main);
    const free = el("section", "ovfree");
    free.setAttribute("aria-label", "running plans and notable events");
    const fhead = el("div", "ovfhead", "Loading…");
    const cardsEl = el("div", "ovcards");
    const pausedEl = el("div", "ovpaused");
    const evHead = el("h2", "ovh2", "Notable events");
    const evEl = el("ol", "ovevents");
    free.append(fhead, cardsEl, pausedEl, evHead, evEl);
    host.append(left, free);

    // ---- the free column (the feed from board.js)
    function feed(j) {
      const f = normalizeFeed(j);
      const sig = JSON.stringify(f);
      if (sig === O.sig) return;                    // nothing the column shows changed: no redraw
      O.sig = sig;
      O.f = f;
      renderFree();
    }
    function link(href, cls, text) {
      const a = el("a", cls, text);
      if (href) a.setAttribute("href", href);
      return a;
    }
    function cardEl(c) {
      const box = el("div", c.active ? "ovcard" : "ovcard paused");
      box.setAttribute("data-k", "ovcard:" + c.plan);
      const top = el("div", "ovtop");
      top.append(el("span", "ovrepo", c.repo), link(planHash(c), "ovplan", c.short + (c.title ? ": " + c.title : "")));
      box.append(top);
      const who = el("div", "ovowner");
      if (c.owner) {
        who.append(el("span", "ovlab", "Owner: "));
        const k = c.owner_pane && L.validKey(c.owner_pane.repo_key) ? c.owner_pane.repo_key : null;
        who.append(k ? link(L.termHash(k), "ovpane", c.owner) : el("span", null, c.owner));
        box.append(who);
      }
      const bar = el("div", "ovsteps");
      const pr = el("span", "ovbar");               // the fill's width by class, tenths (no inline style: CSP)
      pr.append(el("span", "ovfill p" + (c.total ? Math.round(Math.min(c.done, c.total) / c.total * 10) * 10 : 0)));
      bar.append(pr, el("span", "ovcount", c.total ? c.done + "/" + c.total + " steps" : "no steps yet"));
      box.append(bar);
      const row = (cls, label, text) => { const d = el("div", cls); d.append(el("span", "ovlab", label), el("span", null, text)); return d; };
      if (!c.active) box.append(row("ovidle", "Paused: ", c.idle_reason || "no reason given"));
      if (c.current) box.append(row("ovcur", "Now: ", c.current.id + (c.current.title ? " · " + c.current.title : "")));
      if (c.next) box.append(row("ovnext", "Next: ", c.next));
      if (c.waiting) box.append(row("ovwait", "Waiting: ", c.waiting));
      return box;
    }
    function eventEl(e) {
      const li = el("li", e.severe ? "ovev severe" : "ovev");
      li.setAttribute("data-k", "ovev:" + e.id);
      li.append(el("span", "ovtime", e.ts ? fmtTime(e.ts, nowMs()) : ""), el("span", "ovrepo", e.repo),
        el("span", "ovpl", e.plan), el("span", "ovkind", e.kind), el("span", "ovtext", e.text));
      return li;
    }
    function renderFree() {
      O.renders++;
      const f = O.f;
      if (!f) return;
      fhead.textContent = headLine(f);
      cardsEl.replaceChildren(...(f.cards.length ? f.cards.map(cardEl) : [el("div", "tempty", "No plan runs now.")]));
      pausedEl.replaceChildren(...(f.paused.length ? [el("h2", "ovh2", "Paused")].concat(f.paused.map(cardEl)) : []));
      evEl.replaceChildren(...(f.events.length ? f.events.map(eventEl) : [el("li", "tempty", "Nothing notable in the last day.")]));
    }

    // ---- the pane (left)
    function stopTimer() { if (O.timer !== null) { env.clearTimeout(O.timer); O.timer = null; } }
    function schedule() {
      stopTimer();
      if (!O.shown || doc.hidden || S.locked) return;
      O.timer = env.setTimeout(() => { O.timer = null; poll(); }, PANE_MS);
    }
    function poll() {
      if (!O.shown || doc.hidden || O.busy) return;
      stopTimer();
      O.busy = true;
      api("GET", "/api/term/overview").then((j) => { if (O.shown) { O.err = ""; got(j); } },
        (e) => { if (O.shown) { O.err = S.locked ? "" : "Could not read the Overview pane: " + String(e && e.message || e); renderPane(); } })
        .then(() => { O.busy = false; schedule(); }, () => { O.busy = false; schedule(); });
    }
    function got(j) {
      const key = j && L.validKey(j.key) ? j.key : null;
      O.key = key;
      O.state = key && STATES.includes(j.state) ? j.state : key ? "stopped" : null;
      if (key && O.state !== "running" && !O.opened) { O.opened = true; openPane(); }   // the first visit opens it
      renderPane();
    }
    async function openPane() {
      if (!O.key || (O.p && O.p.busy) || O.state === "running") return;
      O.opened = true;
      setBusy(true);
      try {
        const j = await api("POST", "/api/term/overview", { op: "open" });
        O.state = STATES.includes(j.state) ? j.state : "running";
        O.err = "";
      } catch (e) {
        O.err = S.locked ? "" : "Could not open the Overview pane: " + String(e && e.message || e);
      } finally { setBusy(false); }
      renderPane();
    }
    function setBusy(b) { if (O.p) { O.p.busy = b; paint(O.p); } bOpen.disabled = b; }
    function renderPane() {
      line.textContent = S.locked ? "" : O.key ? (O.state === "running" ? "running" : O.state === "exited" ? "exited" : "not running") : "Loading…";
      if (errEl.textContent !== O.err) errEl.textContent = O.err;
      errEl.className = O.err ? "tbad" : "tbad hidden";
      bOpen.className = "tb ovopen" + (O.key && !S.locked && O.state !== "running" ? "" : " hidden");
      if (S.locked) {
        drop();
        const box = el("div", "tempty tbig tlocked");
        box.append(el("p", null, L.LOCKED), el("code", "tcmd", S.openCmd || L.OPEN_CMD));
        main.replaceChildren(box);
        return;
      }
      if (!O.key) { if (!O.p) main.replaceChildren(el("div", "tempty tbig", "Loading…")); return; }
      if (O.p && O.p.key !== O.key) drop();
      if (!O.p) {
        const p = buildPane({ pane: PID, kind: "eureka", title: "Overview" }, O.key, S.gen);
        p.busy = false;
        p.state = O.state;
        p.card.setAttribute("data-k", "ovpane");
        p.bRules.setAttribute("title", "Stops the Overview pane and starts it again with the same conversation (asks first)");
        O.p = p;
        main.replaceChildren(p.card);
      }
      const p = O.p;
      if (!p.busy) {
        if (O.state === "running" && p.state !== "running") {     // (re)opened: a new socket
          p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p);
          if (p.term) reattach(p);
        } else if (O.state !== p.state && !p.ws) { p.state = O.state; paint(p); if (p.term) view(p); }
      }
      p.card.className = "tcard teureka ovcard-pane s-" + p.state;
      paint(p);
      if (!p.term) mountTerm();
    }
    function mountTerm() {
      if (O.mounting) return;
      O.mounting = true;
      ensureAdapter().then((ad) => {
        O.mounting = false;
        const p = O.p;
        if (!p || !alive(p) || p.term || !O.shown) return;
        p.body.replaceChildren();
        mount(p, ad);
        if (p.state === "running") attach(p); else view(p);
      }, () => { O.mounting = false; });
    }
    function drop() { if (O.p) { dispose(O.p); O.p = null; } }
    /** The card's Restart: an in-page question, then one POST {"op": "restart"}. */
    async function onRestart(p) {
      if (p !== O.p || p.busy || p.checking || (p.state !== "running" && p.state !== "exited")) return;
      p.checking = true;
      paint(p);
      let ok = false;
      try { ok = await ask("Restart the Overview pane now? A turn that runs is cut off; it starts a new conversation.", "Restart"); }
      finally { p.checking = false; if (alive(p)) paint(p); }
      if (!ok || !alive(p) || p.busy) return;
      setBusy(true);
      try {
        const j = await api("POST", "/api/term/overview", { op: "restart" });
        O.state = STATES.includes(j.state) ? j.state : "running";
        if (alive(p)) { p.state = O.state; p.exitCode = null; setMsg(p, ""); }
      } catch (e) {
        if (alive(p)) setMsg(p, "Restart failed: " + String(e && e.message || e));
      } finally { setBusy(false); }
      if (alive(p) && p.term && p.state === "running") reattach(p);
      renderPane();
    }
    /** A dropped socket's reconnect (term_conn): the pane's state read again. */
    async function paneState() {
      const j = await api("GET", "/api/term/overview");
      return { state: STATES.includes(j && j.state) ? j.state : "stopped", exit_code: null };
    }
    Object.assign(A, { onEurekaRestart: onRestart, eurekaState: paneState });

    function show() {
      if (O.shown) return;
      O.shown = true;
      renderFree();
      poll();
    }
    /** Leaving the tab: the pane poll stops and its socket is closed (the pane keeps running on the server). */
    function hide() {
      if (!O.shown) return;
      O.shown = false;
      stopTimer();
      dropAsk();
      drop();
      main.replaceChildren();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", () => { if (doc.hidden) stopTimer(); else if (O.shown) poll(); });
    return { host, show, hide, feed, state: O };
  }

  const LOGIC = { PANE_MS, PID, SEVERE, normalizeFeed, normalizeCard, planHash, fmtTime, headLine };
  if (node) {
    require("./term.js");                           // registers the term_*.js parts
    const L = require("./term_base.js");
    module.exports = Object.assign({ createOverview: (env) => create(L, env) }, LOGIC);
    return;
  }
  window.ccbOverview = Promise.resolve(window.ccbTerm).then(() => {
    const L = window.ccbTermParts;
    if (!L || !L.LOGIC) throw new Error("term.js is missing");
    return Object.assign({ createOverview: (env) => create(L, env) }, LOGIC);
  });
})();

/* ccbridge run board, Eureka tab (#/eureka[/<repo key>], G-13 design "Eureka tab"): one card per Eureka (the shared one,
   pane 7, and every owner's `e:<owner>`), from GET /api/term/eurekas (webterm_eurekas). A repo selector ("all repos"
   by default) and a header `N/6 live · memory ok | memory low: <why>`; a card shows the owner label, its state, the full
   waiting reason while it waits for its open, the current REQ, the queue (the owner's other open REQs, oldest first),
   launched / last turn, Restart (running or exited only; asks first, in the page) and the live terminal below,
   collapsed by default when there are more than 2 cards: one socket per expanded card, closed on collapse and when the
   tab is left. The list is read every POLL_MS while the tab is shown and the page visible, and re-rendered only when
   its version `v` changed; the live count goes to the board's tab badge (env.onLive). No runs.json read.
   The cards are the Terminal tab's own parts (term_*.js, `L.parts`) run as a second view: its card chrome
   (buildPane: kind "eureka"), its xterm adapter and connection (attach, view, restartEureka) with a pid instead of a
   pane number. Like the Terminal page: every POST carries the login cookie, Origin and X-CCB-Token (the parts' api);
   the page never types into a pane (Ve may, as in any pane); no JS dialog. Texts from the server go into the DOM with
   textContent only. board.js loads this file after term.js (window.ccbEureka: a promise, like window.ccbTerm); under
   node (`module` defined) the module and its pure logic are exported for tests/test_web_eureka_tab.py. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const POLL_MS = 3000;
  const COLLAPSE_OVER = 2;                          // more cards than this: terminals collapsed by default
  const STATES = ["running", "exited", "waiting", "stopped"];
  const MARKS = ["working", "queued", "waiting", "asleep"];       // a pane-less row's shown mark (server: req_live)
  // = eureka_ids.OWNER_RE: `<repo-name>/p<1-6>` (any name without "/", "#", control chars) or `app:<name>`
  const PID_RE = /^e:(?:[^\s\/#\x00-\x1f\x7f][^\/#\x00-\x1f\x7f]{0,199}\/p[1-6]|app:[a-z0-9][a-z0-9-]{0,39})$/;
  const isStr = (x) => typeof x === "string";
  const str = (x, n) => (isStr(x) ? x.slice(0, n || 400) : "");
  const num = (x) => (Number.isFinite(x) && x > 0 ? x : null);

  /** The server's answer -> {repo, max, memory: {ok, why}, v, rows}; rows of unknown shape are left out. */
  function normalizeEurekas(j) {
    const rows = [];
    for (const x of (j && Array.isArray(j.eurekas) ? j.eurekas : []).slice(0, 500)) {
      if (!x || !(x.pid === 7 || (isStr(x.pid) && PID_RE.test(x.pid)))) continue;
      const repo = isStr(x.repo) && x.repo ? str(x.repo, 200) : str(j.repo, 200);
      if (!repo) continue;
      const reqs = (Array.isArray(x.reqs) ? x.reqs : []).slice(0, 50).filter((q) => q && isStr(q.id))
        .map((q) => ({ id: str(q.id, 40), state: str(q.state, 40), question: str(q.question, 200), created: str(q.created, 40),
          plan: isStr(q.plan) && q.plan ? str(q.plan, 80) : null }));
      const row = { repo, pid: x.pid, owner: isStr(x.owner) ? str(x.owner, 200) : null,
        label: str(x.label, 120) || (isStr(x.owner) ? str(x.owner, 120) : "shared"),
        name: "", current_label: isStr(x.current_label) && x.current_label ? str(x.current_label, 200) : null,
        state: STATES.includes(x.state) ? x.state : "exited", waiting: isStr(x.waiting) ? str(x.waiting, 1000) : null, asleep: x.asleep === true,
        mark: x.state === "waiting" && MARKS.includes(x.mark) ? x.mark : null,
        running: (Array.isArray(x.running) ? x.running : []).filter(isStr).slice(0, 20).map((n) => str(n, 120)),
        launched: num(x.launched), turn: num(x.turn), reqs, current: isStr(x.current) ? str(x.current, 40) : null };
      row.name = isStr(x.name) && x.name.trim() ? str(x.name, 300) : row.label;   // eureka_names: "Eureka P17: REQ-43: …"
      rows.push(row);
    }
    const m = j && j.memory && typeof j.memory === "object" ? j.memory : {};
    return { repo: isStr(j && j.repo) ? j.repo : null, max: Number.isInteger(j && j.max) && j.max > 0 ? j.max : 6,
      memory: { ok: typeof m.ok === "boolean" ? m.ok : null, why: str(m.why, 400) }, v: isStr(j && j.v) ? j.v : null, rows };
  }
  /** A live Eureka: a pane that exists (running, exited or stopped); "waiting" is an owner with no pane yet. */
  function isLive(row) { return row.state !== "waiting"; }
  /** The header line: `N/6 live · memory ok` or `· memory low: <why>`. */
  function headLine(rows, max, memory) {
    const mem = memory.ok === true ? "memory ok" : memory.ok === false ? "memory low: " + (memory.why || "no reason given")
      : "memory: " + (memory.why || "unknown");
    const counts = MARKS.map((m) => [m, rows.filter((r) => r.mark === m).length]).filter(([, n]) => n > 0).map(([m, n]) => n + " " + m);
    return [rows.filter(isLive).length + "/" + max + " live"].concat(counts, [mem]).join(" · ");
  }
  const two = (n) => (n < 10 ? "0" : "") + n;
  function fmtTime(ts) {
    const d = new Date(ts * 1000);
    return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }
  /** The line of a pane-less card: its mark (server `mark`), what runs, else the wait reason. */
  function waitLine(r) {
    if (r.mark === "working" || r.mark === "queued") {
      return r.mark + ": " + (r.running.length ? r.running.join(", ") : "its worker") + " (Eureka asleep, wakes when it ends)";
    }
    return (r.mark === "asleep" || (r.mark === null && r.asleep) ? "asleep: " : "waiting: ") + (r.waiting || "no reason given");
  }
  function reqLine(q) { return (q.plan ? q.plan + ": " : "") + q.id + " · " + q.state + (q.question ? " · " + q.question : ""); }

  function create(L, env) {
    const A = { env };
    for (const part of L.parts) part(A);            // a second Terminal view: its own state, token and sockets
    const { S, el, button, api, ensureAdapter, buildPane, mount, unmount, dispose, paint, attach, view, reattach,
      restartEureka, setMsg, ask, dropAsk, alive, doc, main, paintName } = A;
    const E = { shown: false, key: null, timer: null, busy: false, v: null, doc: null, cards: new Map(), repos: [],
      live: null, renders: 0, err: "" };
    A.onOpenCmd = () => { if (E.shown) renderAll(); };

    const host = el("div", "eureka");
    host.setAttribute("data-k", "eureka");
    const sel = el("select", "esel");
    sel.setAttribute("aria-label", "repository");
    sel.addEventListener("change", () => { if (env.go) env.go(sel.value || null); });
    const line = el("span", "elive");
    const head = el("div", "ehead");
    head.append(el("h1", null, "Eureka"), sel, line);
    const errEl = el("div", "tbad hidden");
    const list = el("div", "ecards");
    main.className = "tmain elist";
    main.replaceChildren(list);                     // the in-page question (ask) goes after the cards
    host.append(head, errEl, main);

    function stopTimer() { if (E.timer !== null) { env.clearTimeout(E.timer); E.timer = null; } }
    function schedule() {
      stopTimer();
      if (!E.shown || doc.hidden || S.locked) return;
      E.timer = env.setTimeout(() => { E.timer = null; poll(); }, POLL_MS);
    }
    function poll() {
      if (!E.shown || doc.hidden || E.busy) return;
      stopTimer();
      E.busy = true;
      api("GET", "/api/term/eurekas").then((j) => { if (E.shown) { E.err = ""; got(j); } },
        (e) => { if (E.shown) { E.err = S.locked ? "" : "Could not read the Eureka list: " + String(e && e.message || e); renderAll(); } })
        .then(() => { E.busy = false; schedule(); }, () => { E.busy = false; schedule(); });
    }
    function got(j) {
      const d = normalizeEurekas(j);
      const n = d.rows.filter(isLive).length;
      if (n !== E.live) { E.live = n; if (env.onLive) env.onLive(n); }
      if (d.v !== null && d.v === E.v && E.doc) { if (errEl.textContent) renderHead(); return; }   // unchanged: no re-render
      E.v = d.v;
      E.doc = d;
      renderAll();
    }
    function loadRepos() {
      api("GET", "/api/term/repos").then((j) => { E.repos = L.normalizeRepos(j); if (E.shown) renderHead(); }, () => null);
    }
    const repoName = (key) => { const r = E.repos.find((x) => x.key === key); return r ? r.name : key; };
    function shownRows() { return !E.doc ? [] : E.key ? E.doc.rows.filter((r) => r.repo === E.key) : E.doc.rows; }

    function renderHead() {
      const keys = E.repos.map((r) => r.key);
      for (const r of E.doc ? E.doc.rows : []) if (!keys.includes(r.repo)) keys.push(r.repo);
      if (E.key && !keys.includes(E.key)) keys.push(E.key);
      const opts = [["", "all repos"]].concat(keys.map((k) => [k, repoName(k)]));
      if (sel.childNodes.length !== opts.length || opts.some((o, i) => sel.childNodes[i].getAttribute("value") !== o[0] || sel.childNodes[i].textContent !== o[1])) {
        sel.replaceChildren(...opts.map(([v, t]) => { const o = el("option", null, t); o.setAttribute("value", v); return o; }));
      }
      sel.value = E.key || "";
      const t = S.locked ? "" : E.doc ? headLine(shownRows(), E.doc.max, E.doc.memory) : "Loading…";
      if (line.textContent !== t) line.textContent = t;
      line.setAttribute("title", E.key ? "Eurekas of this repository (at most " + (E.doc ? E.doc.max : 6) + ")" : "Eurekas of every repository (the limit is per repository)");
      if (errEl.textContent !== E.err) errEl.textContent = E.err;
      errEl.className = E.err ? "tbad" : "tbad hidden";
    }
    function renderAll() {
      E.renders++;
      renderHead();
      if (S.locked) {
        for (const c of E.cards.values()) dispose(c.p);
        E.cards.clear();
        const box = el("div", "tempty tbig tlocked");
        box.append(el("p", null, L.LOCKED), A.lockedCmd());
        list.replaceChildren(box);
        return;
      }
      const rows = shownRows();
      const keys = new Set(rows.map((r) => r.repo + "|" + r.pid));
      for (const [k, c] of E.cards) if (!keys.has(k)) { dispose(c.p); E.cards.delete(k); }
      const els = rows.map((r) => {
        const k = r.repo + "|" + r.pid;
        let c = E.cards.get(k);
        if (!c) { c = makeCard(k, r); E.cards.set(k, c); }
        update(c, r, rows.length);
        return c.p.card;
      });
      if (!els.length) {
        list.replaceChildren(el("div", "tempty tbig", !E.doc ? "Loading…" : E.key ? "No Eureka in this repository."
          : "No Eureka: one opens when a REQ is filed."));
        return;
      }
      if (list.childNodes.length !== els.length || els.some((e, i) => list.childNodes[i] !== e)) list.replaceChildren(...els);
    }

    function makeCard(k, r) {
      const p = buildPane({ pane: r.pid, kind: "eureka", title: r.name, owner: r.owner }, r.repo, S.gen);
      p.busy = false;
      p.state = r.state;
      p.card.setAttribute("data-k", "eureka:" + k);
      p.word.className = "tst echip";
      const c = { k, p, row: r, user: null, count: 1, mounting: false };
      c.info = el("div", "einfo");
      c.toggle = button("tb etoggle", "Show terminal", "show or hide the terminal of " + r.name, () => {
        c.user = !expanded(c);
        update(c, c.row, c.count);
      });
      p.hd.append(c.toggle);
      p.card.insertBefore(c.info, p.body);
      p.cardOf = c;
      return c;
    }
    const expanded = (c) => (c.user !== null ? c.user : c.count <= COLLAPSE_OVER);
    function update(c, r, count) {
      const p = c.p;
      c.row = r;
      c.count = count;
      if (!p.busy) {
        if (r.state === "running" && p.state !== "running") {     // (re)opened by ccbridge: a new socket
          p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p);
          if (p.term) reattach(p);
        } else if (r.state !== p.state && !p.ws) { p.state = r.state; paint(p); if (p.term) view(p); }
      }
      p.mark = r.mark;                                // the header word and dot of a pane-less card (`stateWord`)
      paint(p);
      paintName(p, { name: r.name });                 // the header (cut on screen) and its hover: the whole name
      c.toggle.setAttribute("aria-label", "show or hide the terminal of " + r.name);
      p.card.className = "tcard teureka ecard s-" + r.state;
      const kids = [];
      if (!E.key) kids.push(el("div", "erepo", repoName(r.repo)));
      if (r.state === "waiting") kids.push(el("div", "ewait", waitLine(r)));
      const cur = r.current ? r.reqs.find((q) => q.id === r.current) || { id: r.current, state: "", question: "" } : null;
      const cl = el("div", "ecur");
      const cv = el("span", "ecv", cur ? r.current_label || reqLine(cur) : "none");   // "P17: REQ-43: <short title>"
      if (cur) cv.setAttribute("title", reqLine(cur));
      cl.append(el("span", "elab", "Current: "), cv);
      kids.push(cl);
      const queue = r.reqs.filter((q) => q.id !== r.current);
      if (queue.length) {
        const ol = el("ol", "equeue");
        for (const q of queue) ol.append(el("li", null, reqLine(q)));
        const qd = el("div", "eq");
        qd.append(el("span", "elab", "Queue (oldest first):"), ol);
        kids.push(qd);
      }
      const when = [r.launched ? "launched " + fmtTime(r.launched) : "", r.turn ? "last turn " + fmtTime(r.turn) : ""].filter(Boolean);
      if (when.length) kids.push(el("div", "ewhen", when.join(" · ")));
      c.info.replaceChildren(...kids);
      const live = isLive(r);
      const open = live && expanded(c);
      c.toggle.textContent = open ? "Hide terminal" : "Show terminal";
      c.toggle.className = "tb etoggle" + (live ? "" : " hidden");
      p.body.className = open ? "tbody" : "tbody hidden";
      if (p.keys) p.keys.className = open ? "tkeys" : "tkeys hidden";      // the phone key bar (term_keys.js) with it
      if (open) { if (!p.term) mountTerm(c); }
      else if (p.term) { unmount(p); p.body.replaceChildren(); }
    }
    function mountTerm(c) {
      if (c.mounting) return;
      c.mounting = true;
      ensureAdapter().then((ad) => {
        c.mounting = false;
        const p = c.p;
        if (!alive(p) || p.term || !E.shown || !isLive(c.row) || !expanded(c)) return;
        p.body.replaceChildren();
        mount(p, ad);
        if (p.state === "running") attach(p); else view(p);
      });
    }
    /** The card's Restart: an in-page question naming what ccbridge sees (its current REQ), then one POST. */
    async function onEurekaRestart(p) {
      const c = p.cardOf;
      if (!c || p.busy || p.checking || (p.state !== "running" && p.state !== "exited")) return;
      const r = c.row;
      const cur = r.current ? r.reqs.find((q) => q.id === r.current) : null;
      const text = "Restart " + r.name + " now? " + (p.state !== "running" ? "It has exited: it starts again with the same conversation."
        : (cur ? "ccbridge sees: working on " + cur.id + " (" + cur.state + "). The restart cuts that off;"
          : "ccbridge sees no REQ in progress; a turn that runs is cut off;") + " the conversation continues.");
      p.checking = true;
      paint(p);
      let ok = false;
      try { ok = await ask(text, "Restart"); } finally { p.checking = false; if (alive(p)) paint(p); }
      if (!ok || !alive(p) || p.busy) return;
      if (await restartEureka(p) && p.term) reattach(p);
    }
    /** A dropped socket's reconnect (term_conn): the card's row read again. */
    async function eurekaState(p) {
      const j = await api("GET", "/api/term/eurekas?repo=" + encodeURIComponent(p.key));
      const r = normalizeEurekas(j).rows.find((x) => x.pid === p.def.pane);
      return { state: !r ? "stopped" : r.state, exit_code: null };
    }
    Object.assign(A, { onEurekaRestart, eurekaState });

    function show(key) {
      key = L.validKey(key) ? key : null;
      const first = !E.shown;
      E.shown = true;
      if (!first && key === E.key) return;
      E.key = key;
      if (first) { loadRepos(); poll(); }
      renderAll();
    }
    /** Leaving the tab: the poll stops, every socket is closed (the Eurekas keep running on the server). */
    function hide() {
      if (!E.shown) return;
      E.shown = false;
      stopTimer();
      dropAsk();
      for (const c of E.cards.values()) dispose(c.p);
      E.cards.clear();
      E.v = null;
      E.doc = null;
      list.replaceChildren();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", () => { if (doc.hidden) stopTimer(); else if (E.shown) poll(); });
    return { host, show, hide, state: E };
  }

  const LOGIC = { POLL_MS, COLLAPSE_OVER, normalizeEurekas, isLive, headLine, fmtTime };
  if (node) {
    require("./term.js");                           // registers the term_*.js parts
    const L = require("./term_base.js");
    module.exports = Object.assign({ createEureka: (env) => create(L, env) }, LOGIC);
    return;
  }
  window.ccbEureka = Promise.resolve(window.ccbTerm).then(() => {
    const L = window.ccbTermParts;
    if (!L || !L.LOGIC) throw new Error("term.js is missing");
    return Object.assign({ createEureka: (env) => create(L, env) }, LOGIC);
  });
})();

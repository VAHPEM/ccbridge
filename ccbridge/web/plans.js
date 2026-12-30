/* ccbridge board, Plans page: window.PlansPage = {mount(el, feed), unmount(), changed(), search()}. The list (#/plans; #/r/<repo>: that repository's plans,
   runs and Eureka records), one plan with its chosen task (#/r/<repo>/plan/<id>, #/r/<repo>/run/<id>) and a task without a plan.
   Reads /api/runs-delta.json, /api/plans.json, /api/plan/<id>.json, /api/task/<id>.json (webplans.py), /api/run/<id>.json and
   /api/eureka.json while it is mounted and visible, at no other time; with the shell's `feed` ({runs(), eureka(), poll()}: its own
   copy of the first and the last, `changed()` when they are new) these two are not read a second time. The address says what is shown: `follow` reads it again
   after a click, a history step and every poll. Words, names and links come from board_base / _data / _model.js.
   Each panel is built again only when what it shows changed (`paint`), and then only what differs is put into it (`patch`): a row
   that says the same stays the same element, so focus, selection and a half-written text stay. What the last KEEP views read is
   remembered while the board's page lives (`last`; never on disk): the next visit draws it in the same turn and asks behind it.
   A first visit draws what the runs say (`sketch`) and still bars for the numbers that are on their way. Every text from the
   data goes in with textContent, every link through safeHref. Styles: plans.css. Under node: `create(env)` for the tests. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  if (node) { require("./board_data.js"); require("./board_model.js"); }
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const R = node ? require("./redraw.js") : window.ccbRedraw;
  const { runName, nodeName, nodeWord, statusWord, words, stripTitle, fmtTokens, fmtWhen, fmtAgo, fmtCtx, fmtInt, fmtPct, liveDur, shortHome,
    routeHash, runRoute, safeHref, planOf, isRunning, problemsOf, childrenOf, nodeLog, nodeDecisions, timelineItems, hasOwn } = B;
  const POLL_MS = 2500, SOON_MS = 300, MAX_WAIT_MS = 30000, ROWS = 20, KEEP = 20, LATE_MS = 400, FADE_MS = 300, EVENTS = 12, DECISIONS = 8, DRAFT_MAX = 2000;
  const RUNS = "/api/runs-delta.json", PLANS = "/api/plans.json", EUREKA = "/api/eureka.json";
  const STATE = { working: "working", review: "in review", merging: "merging", merge: "ready", done: "finished", needs_you: "needs you",
    hold: "on hold", waiting: "waiting", dropped: "stopped" };
  const ORDER = ["done", "merging", "merge", "review", "working", "needs_you", "hold", "waiting", "dropped"];
  const TABS = [["criteria", "Criteria"], ["changes", "Changes"], ["talk", "Worker talk"], ["reviews", "Reviews"], ["timeline", "Timeline"], ["details", "Details"]];
  const SIDE = [["all", "All runs"], ["running", "Running"], ["needs", "Needs you"], ["claude", "Waiting on Claude"], ["noplan", "Without a plan"]];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const two = (n) => (n < 10 ? "0" : "") + n;
  const CLOSED_REQ = ["completed", "failed", "canceled", "rejected"];
  const typed = (s) => s.slice(0, 200).replace(/[\uD800-\uDBFF]$/, "");      // it goes into the address: no half character
  const count = (n, one, many) => n + " " + (n === 1 ? one : many || one + "s");

  // ---- pure helpers
  /** Seconds of work: "39 min", "2 h 5 min". */
  function worked(s) {
    const m = Math.floor(Math.max(0, s || 0) / 60);
    if (!s) return "–";
    return m < 1 ? "<1 min" : m < 60 ? m + " min" : Math.floor(m / 60) + " h" + (m % 60 ? " " + (m % 60) + " min" : "");
  }
  /** "21:20", another day "Dec 23 21:20". `t` in seconds, `now` in ms. */
  function clock(t, now) {
    if (!t) return "";
    const d = new Date(t * 1000), hm = two(d.getHours()) + ":" + two(d.getMinutes());
    return d.toDateString() === new Date(now).toDateString() ? hm : MONTHS[d.getMonth()] + " " + d.getDate() + " " + hm;
  }
  /** A row's state in words: colour never says it alone. */
  function stateWord(t) {
    if (t.state === "done") return t.why === "merged" ? "merged" : "finished";
    if (t.state === "waiting" && t.why) return /^(failed to start|its job was lost)$/.test(t.why) ? t.why : t.why.length <= 28 ? "waits for " + t.why : "waiting";
    return hasOwn(STATE, t.state) ? STATE[t.state] : words(t.state);
  }
  const names = (rows) => {
    const n = rows.map((t) => t.ref).filter(Boolean);
    return n.length < 2 ? n.join("") : n.length <= 5 ? n.slice(0, -1).join(", ") + " and " + n[n.length - 1] : n.slice(0, 4).join(", ") + " and " + (n.length - 4) + " more";
  };
  /** The tiles above a plan: five always, "needs you" and "stopped" when there are any. */
  function stages(rows) {
    const of = (...st) => rows.filter((t) => st.includes(t.state));
    const tile = (key, name, list, some, none) => ({ key, name, n: list.length, what: list.length ? names(list) + some : none });
    const out = [tile("working", "working", of("working"), "", "No worker runs now"),
      tile("review", "in review", of("review"), ", a second Claude reads", "Nothing is being read"),
      tile("merge", "ready to merge", of("merge", "merging"), !of("merging").length ? "" : of("merge").length ? ", " + names(of("merging")) + " merging now" : ", merging now", "Nothing waits for a merge"),
      tile("done", of("done").every((t) => t.why === "merged") ? "merged" : "finished", of("done"), "", "Nothing yet"),
      tile("waiting", "waiting", of("waiting", "hold"), of("hold").length ? ", " + names(of("hold")) + " on hold" : "", "Nothing waits")];
    if (of("needs_you").length) out.unshift(tile("needs_you", "waiting for you", of("needs_you"), "", ""));
    if (of("dropped").length) out.push(tile("dropped", "stopped", of("dropped"), "", ""));
    return out;
  }
  /** A running job that records nothing (`helper_quiet`): "quiet for 34 min"; "" without the mark. */
  const quiet = (t) => (t.quiet ? "quiet for " + t.quiet.min + " min" : "");
  /** What the chosen task is doing, as a sentence or two. */
  function saying(t) {
    const met = t.total ? (t.done === t.total ? "Every criterion is met." : t.done + " of " + t.total + " criteria are met.") : "";
    const open = t.reviews.reduce((a, r) => a + r.items.filter((x) => x.result === "open").length, 0);
    const say = { working: "Its worker is on it. ", review: "A second Claude reads the change (" + t.why + "). ", merging: "It is being merged now. ",
      merge: !t.why ? "The work is done. " : t.why === "its orchestrator" ? "The work is done; its orchestrator merges it next. " : "The work is done, it has " + t.why + ". ",
      done: t.why === "merged" ? "It is merged. " : "It is finished. ", needs_you: t.why ? "It waits for your answer: " + t.why + " " : "It waits for your answer. ",
      hold: "It is on hold until its orchestrator starts it. ", waiting: t.why ? (/^(failed|its job)/.test(t.why) ? "It stands still: " : "It waits for ") + t.why + ". " : "It waits. ",
      dropped: "It was stopped for good. " }[t.state] || "";
    return (say + met + (open ? " " + count(open, "review finding") + " still open." : "")).trim();
  }
  /** The task a plan opens with: what needs a look first. */
  function firstTask(rows) {
    for (const st of ["needs_you", "review", "merging", "working", "merge", "hold", "waiting"]) { const t = rows.find((x) => x.id && x.state === st); if (t) return t; }
    return rows.find((x) => x.id) || rows[0] || null;
  }
  const keyOfRow = (t) => t.id || t.steps[0];

  function create(env) {
    const doc = env.document, win = env.window;
    const now = () => (env.now ? env.now() : Date.now()), hold = R.holdOf(env);
    let S = null, whose = "all";                   // Mine / All of the lists (`whoseSwitch`)
    let last = {};                                 // what the visit before leaves to the next one (`unmount`)
    const STAYS = ["cache", "views", "runOf", "copies", "raw", "joined", "held", "memory", "n", "byId", "open", "more", "drafts", "first"];
    const fresh = (host, feed) => ({ host, feed: feed || null, timer: null, busy: false, again: false, errors: 0, route: null, hash: null, frame: "", panels: new Map(), cache: new Map(), views: new Map(), waits: "", late: false, lateT: null, first: null, held: null, memory: null,
      raw: null, joined: null, copies: new WeakMap(), n: null, runOf: new Map(), byId: new Map(), plans: new Map(), sums: null, eureka: null, open: new Set(), tab: "criteria", pick: null, more: new Map(), text: "", filter: {},
      change: null, drafts: new Map(), said: "", scroll: null, narrow: false, dlg: null, off: [] });

    // ---- elements
    function el(tag, cls, ...kids) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      for (const k of kids.flat()) {
        if (k === null || k === undefined || k === "" || k === false) continue;
        if (typeof k === "object") e.append(k);
        else if (kids.length === 1) e.textContent = String(k);
        else { const s = doc.createElement("span"); s.textContent = String(k); e.append(s); }
      }
      return e;
    }
    function attr(e, o) { for (const k of Object.keys(o)) if (o[k] !== null && o[k] !== undefined) e.setAttribute(k, String(o[k])); return e; }
    const tip = (e, t) => (t ? attr(e, { title: t }) : e);
    const deco = (cls, text) => attr(el("span", cls, text), { "aria-hidden": "true" });
    function link(href, cls, ...kids) { const a = el("a", cls, ...kids); return safeHref(href) ? attr(a, { href, "data-k": href }) : a; }
    function button(cls, text, key, fn, extra) {
      const b = attr(el("button", cls, text), Object.assign({ type: "button", "data-k": key }, extra || {}));
      b.addEventListener("click", (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); if (!b.disabled) fn(b); });
      return b;
    }
    const dot = (st) => deco("pl-dot pl-s-" + (hasOwn(STATE, st) ? st : "waiting"));
    const none = (text) => el("p", "pl-none", text);
    /** "Loading…", but only when the view has waited LATE_MS for it: before that the empty place says enough. */
    function wait() {
      if (S.late) return none("Loading…");
      const me = S;
      if (me.lateT === null) me.lateT = env.setTimeout(() => { me.lateT = null; if (S === me) { me.late = true; render(); } }, LATE_MS);
      return null;
    }
    /** A number that is on its way: a still bar, `w` as wide as what will stand there (plans.css). */
    const gap = (w) => deco("pl-gapbar w" + w);
    const mono = (text, cls) => el("span", "pl-mono" + (cls ? " " + cls : ""), text);
    function bar(done, total) {
      const i = el("i");
      i.style.width = (total ? Math.min(100, 100 * done / total) : 0) + "%";
      const e = deco("pl-bar");
      e.append(i);
      return e;
    }
    /** A button that opens and closes `key`; what it hides is built by the caller while `S.open` has it. */
    const fold = (cls, text, key) => button(cls, (S.open.has(key) ? "▾ " : "▸ ") + text, "f:" + key, () => flip(key), { "aria-expanded": S.open.has(key) });
    function flip(key) { if (S.open.has(key)) S.open.delete(key); else S.open.add(key); render(); }
    /** `rows` cut to what is shown now, with a button for the next ones. */
    function cut(name, rows, first) {
      const n = S.more.get(name) || first;
      const left = rows.length - n;
      return [rows.slice(0, n), left > 0 ? button("pl-more", "Show " + Math.min(left, 50) + " more of " + left, "more:" + name, () => { S.more.set(name, (S.more.get(name) || first) + 50); render(); }) : null];
    }
    function pairs(list) {
      const dl = el("dl", "pl-kv");
      for (const [k, v, t] of list) if (v !== null && v !== undefined && v !== "") dl.append(el("dt", "", k), tip(typeof v === "object" ? el("dd", "", v) : el("dd", "", String(v)), t));
      return dl;
    }
    function tokenPairs(t) {
      if (!t || !t.total) return [];
      const hit = B.cacheHit(t);
      return [["tokens", fmtInt(t.total)], ...B.tokenParts(t).map((p) => ["· " + p.label.toLowerCase(), fmtInt(p.n) + " (" + p.pct + ")"]),
        ["cache reuse", hit === null ? "" : fmtPct(hit)], ["cost at API prices (a subscription is not billed)", t.usd ? "≈ $" + t.usd.toFixed(2) : ""], ["sessions", t.sessions || ""]];
    }

    /** A run's own tokens and cost: live figures while Claude Code's metrics have some, no number while a job works without them. */
    function usedPairs(run) {
      if (run.live) return [["tokens now", B.liveText(run.live, true)], ...tokenPairs(run.tokens)];
      return isRunning(run) && run.kind !== "plan" ? [["tokens", "– (they are counted when the job ends)"]] : tokenPairs(run.tokens);
    }
    /** The same in one cell; `x`: a row of webplans.py ({tokens, live}). */
    const used = (x) => (x.live ? "live " + fmtTokens(x.tokens) : x.tokens ? fmtTokens(x.tokens) : "–");
    const usedBy = (run) => used(run.live ? { live: true, tokens: run.live.total } : isRunning(run) && run.kind !== "plan" ? {} : { tokens: run.tokens && run.tokens.total });
    /** The task's trace in Langfuse, in a tab of its own; null while there is nothing behind it. */
    function traceLink(run) {
      return run && run.trace ? attr(link(run.trace, "pl-trace", "Trace in Langfuse"), { target: "_blank", rel: "noopener noreferrer" }) : null;
    }

    /** One time window's tokens in a line, null (no row) without any. */
    function windowLine(t) {
      if (!t || !t.total) return "";
      const hit = B.cacheHit(t);
      return [fmtTokens(t.total) + " tokens", hit === null ? "" : "cache reuse " + fmtPct(hit), t.sessions ? count(t.sessions, "session") : "", t.usd ? "≈ $" + t.usd.toFixed(2) : ""].filter(Boolean).join(" · ");
    }

    // ---- reading
    async function get(path) {
      const was = S.cache.get(path);
      const res = await env.fetch(path, { headers: was && was.etag ? { "If-None-Match": was.etag } : {}, cache: "no-store", credentials: "same-origin", redirect: "error" });
      if (res.status === 304 && was) { was.at = now(); return was; }
      const said = [200, 403, 404, 413].includes(res.status);      // another status says nothing about what is known: a failure
      if (!said && was && was.status === 200) throw new Error("HTTP " + res.status);
      if (res.status !== 200 && !(res.status >= 400 && res.status < 500)) throw new Error("HTTP " + res.status);
      const text = await res.text();
      let json = null, status = res.status;
      if (status === 200) { try { json = JSON.parse(text); } catch (e) { if (was && was.status === 200) throw e; status = "bad"; } }
      const head = (name) => (res.headers && res.headers.get ? res.headers.get(name) : null);
      return { status, json, at: now(), etag: head("ETag"), kept: !!head("X-Ccbridge-As-Of") };
    }
    /** Read `path` into the cache; what is there keeps its identity while the server says nothing changed. */
    async function read(me, path, make) {
      const r = await get(path);
      const was = me.cache.get(path);
      if (r.pending) me.soon = true;                           // a 304: git is still at work, as when this answer came
      if (S !== me || r === was || (was && r.status !== 200 && r.status === was.status)) return;       // a refusal has no ETag
      if (r.status === 200) learn(me, path, r.json);
      const c = r.status === 200 && r.json && r.json.changes, had = was && was.value && was.value.changes;
      if (c && c.pending) {                                    // git is still at work: the list that is there stays, and the page asks again soon
        me.soon = r.pending = !r.kept;                         // a page kept for an outage: at the usual pace
        if (had && !had.pending && (had.commit || null) === c.commit) r.json.changes = had;
      }
      r.value = r.status === 200 && make ? make(r.json) : r.json;
      me.cache.set(path, r);
      if (r.status === 403) {                                  // closed to this person: nothing else of it is shown again either
        const id = decodeURIComponent(path.slice(path.lastIndexOf("/") + 1, -5));
        for (const p of [planPath(id), taskPath(id), B.runApi(id)]) if (p !== path) me.cache.delete(p);
      }
      if (!was || r.status !== 200) render();                  // a first answer shows at once, not when the slowest is there
    }
    /** What the last KEEP views read stays in memory, everything else goes. */
    function remember(me) {
      const paths = wanted(), key = paths.join(" ");
      me.views.delete(key);
      me.views.set(key, paths);
      while (me.views.size > KEEP) me.views.delete(me.views.keys().next().value);
      const all = new Set([].concat(...me.views.values()));
      for (const p of [...me.cache.keys()]) if (!all.has(p)) me.cache.delete(p);
    }
    /** A plan made with `plan new --run` has a run id that is not the task id its tasks name: these documents tell both. */
    function learn(me, path, json) {
      const plans = path === PLANS ? json.plans : path.startsWith("/api/plan/") ? [json] : path.startsWith("/api/task/") ? [json.plan] : [];
      let more = false;
      for (const p of plans || []) if (p && p.task && p.task !== p.id && me.runOf.get(p.task) !== p.id) { me.runOf.set(p.task, p.id); more = true; }
      if (more && me.raw) join(me, true);
    }
    /** The runs as the page uses them: each names its plan by the plan's run id, so `byId`, filters and counts all find it. */
    function join(me, relearned) {
      /** One copy per run and plan: a run that did not change keeps its object when another one does. */
      const copy = (r, plan, inferred_plan) => {
        const was = me.copies.get(r);
        if (was && was.plan === plan && was.inferred_plan === inferred_plan) return was;
        const c = Object.assign({}, r, { plan, inferred_plan });
        me.copies.set(r, c);
        return c;
      };
      const src = me.raw, ids = new Set(src.runs.map((r) => r.id));
      const to = (id) => (id && !ids.has(id) && ids.has(me.runOf.get(id)) ? me.runOf.get(id) : id);
      const same = (r) => to(r.plan) === r.plan && to(r.inferred_plan) === r.inferred_plan;
      const held = me.joined && me.joined.src === src.runs && !relearned ? me.joined.runs : null;     // same runs: same objects
      const runs = held || (src.runs.every(same) ? src.runs : src.runs.map((r) => (same(r) ? r : copy(r, to(r.plan), to(r.inferred_plan)))));
      me.joined = { src: src.runs, runs };
      me.n = runs === src.runs ? src : Object.assign({}, src, { runs });
      me.byId = new Map(runs.map((x) => [x.id, x]));
    }
    /** The shell's runs, when they are new. */
    function take(me) {
      const n = me.feed.runs();
      if (n && n !== me.raw) { me.raw = n; join(me); }
    }
    async function readRuns(me, whole) {
      if (me.feed) { take(me); return; }
      const held = whole ? null : me.held;
      const res = await env.fetch(RUNS + (held ? "?since=" + encodeURIComponent(held.version) : ""), { headers: held ? { "If-None-Match": '"' + held.version + '"' } : {},
        cache: "no-store", credentials: "same-origin", redirect: "error" });
      if (S !== me || (res.status === 304 && held)) return;
      if (res.status !== 200) throw new Error("HTTP " + res.status);
      const text = await res.text();
      let next, n;
      try { next = B.applyDelta(held, JSON.parse(text)); n = B.normalizeRuns(next.doc, me.memory); } catch (e) { if (!held) throw e; return readRuns(me, true); }
      if (S !== me) return;
      me.held = next; me.memory = n.memory; me.raw = n;
      join(me);
    }
    const doc_ = (path) => (S.feed && path === EUREKA ? S.feed.eureka() : (S.cache.get(path) || {}).value) || null;
    const planPath = (id) => "/api/plan/" + encodeURIComponent(id) + ".json";
    const taskPath = (id) => "/api/task/" + encodeURIComponent(id) + ".json";
    /** What the view needs beside the runs, given what is known by now. */
    function wanted() {
      const v = view();
      if (v.kind === "list") return [PLANS].concat(S.feed ? [] : [EUREKA]);
      const out = [];
      if (v.plan) out.push(planPath(v.plan), B.runApi(v.plan));
      const t = v.kind === "plan" ? chosen(v) : null;
      const id = v.task || (t && t.id);
      if (id) out.push(taskPath(id), B.runApi(id));
      return out;
    }
    async function tick() {
      const me = S;
      if (!me) return;
      if (me.timer !== null) env.clearTimeout(me.timer);
      me.timer = null;
      if (doc.hidden) return;
      if (me.busy) { me.again = true; return; }
      me.busy = true; me.soon = false;
      let ok = true;
      try {
        const first = !me.n;
        await readRuns(me);
        if (first && S === me && me.n) { resolve(); render(); }
        for (let round = 0, done = new Set(); round < 3 && S === me && me.n; round++) {       // a plan's answer names the task to read
          resolve();
          const paths = wanted().filter((p) => p && !done.has(p));
          if (!paths.length) break;
          for (const p of paths) done.add(p);
          const res = await Promise.allSettled(paths.map((p) => read(me, p, p.startsWith("/api/run/") ? B.normalizeGraph : p === EUREKA ? B.normalizeEureka : null)));
          if (res.some((r) => r.status === "rejected")) ok = false;
        }
        if (S === me && me.n) remember(me);
      } catch (e) { ok = false; }
      me.busy = false;
      if (S !== me) return;
      me.errors = ok ? 0 : me.errors + 1;
      follow();
      render();
      if (!doc.hidden && me.timer === null) me.timer = env.setTimeout(tick, me.again ? 0 : me.soon && ok ? SOON_MS : Math.min(MAX_WAIT_MS, POLL_MS * Math.pow(2, me.errors)));
      me.again = false;
    }

    /** The shell has new runs or Eureka records. */
    function changed() {
      if (!S || !S.feed) return;
      const first = !S.n;
      take(S);
      if (first) { tick(); return; }
      resolve();
      render();
    }

    // ---- the address
    function parse(hash) {
      const r = B.parseRoute(hash);
      if (/^#\/plans\b/.test(hash)) Object.assign(r, { view: "list", project: null });
      return r;
    }
    /** Reads the address again; true when it names something else now. */
    function follow() {
      const h = String(win.location.hash || "");
      if (h === S.hash) return false;
      const was = S.route, from = was ? place() : null;
      S.hash = h;
      const r = S.route = parse(h);
      if (from !== place()) { S.change = null; S.said = ""; }        // another task of the same plan: its form stays open
      if (!was || was.id !== r.id) { S.pick = null; if (r.tab !== "timeline" && !S.keepTab) S.tab = "criteria"; }
      S.keepTab = false;
      if (r.tab === "timeline" && r.view === "run") S.tab = "timeline";
      if (r.view === "plan" && (r.tab === "timeline" || r.tab === "checklist")) { S.open.add("record"); S.scroll = "record"; }
      if (r.p && r.id && (!was || was.p !== r.p || was.id !== r.id)) {
        for (let id = r.p, i = 0; id && i < 64; i++) { S.open.add("n:" + r.id + ":" + id); id = id.includes(".") ? id.slice(0, id.lastIndexOf(".")) : null; }
        S.tab = "criteria";
        S.scroll = "n:" + r.id + ":" + r.p;
        if (r.view === "plan") S.pick = r.p;
      }
      if (r.view === "repo" || r.view === "list") { S.filter = { side: r.tab === "needs" ? "needs" : r.side, status: r.status, kind: r.kind, plan: r.plan }; S.text = r.q || ""; }
      else if (r.view !== "run" && r.view !== "plan" && (!was || was.view === "repo")) { S.filter = {}; S.text = ""; }
      resolve();
      return true;
    }
    /** A short name in the address (P3, P3.T2) becomes its id once the runs are known. */
    function resolve() {
      const to = S.n && B.refRoute(S.route, S.n.runs, S.byId);
      if (to) replace(routeHash(to));
    }
    /** The address changes in place: no history step, no jump to the top; the shell's own mark of this entry stays. */
    function replace(h) { win.history.replaceState(win.history.state, "", h); follow(); }
    /** The list's filters and search as they are now, `change` applied, go into the address: Back, a reload and a bookmark keep them. */
    function refilter(change) {
      const project = view().project;
      replace(routeHash(Object.assign({ view: project ? "repo" : "plans", project, tab: "runs", q: S.text }, S.filter, change)));
      render();
    }
    /** "/" (the shell's key): the cursor goes into the list's filter; false when this view has none. */
    function search() {
      const head = S && S.panels.get("lhead");
      const f = S && !S.dlg && view().kind === "list" && head ? find(head.node, "filter") : null;
      if (!f) return false;
      f.focus();
      if (f.select) f.select();
      return true;
    }
    function soon() { env.setTimeout(() => { if (S && follow()) { render(); tick(); } }, 0); }

    /** {kind: "list" (project), "plan" (plan, task: null or the one the address names), "task" (task alone)}. */
    function view() {
      const r = S.route;
      if (r.view === "plan") return { kind: "plan", plan: r.id, task: null };
      if (r.view !== "run") return { kind: "list", project: r.view === "repo" ? r.project : null };
      const run = S.byId.get(r.id), plan = run && S.byId.get(planOf(run));
      return plan ? { kind: "plan", plan: plan.id, task: r.id } : { kind: "task", plan: null, task: r.id };
    }
    /** What the decisions panel belongs to: the plan, else the task alone, else the list. */
    function place() { const v = view(); return v.kind + ":" + (v.plan || v.task || ""); }
    /** The chosen row of a plan: the address's task (a review: the task it read), the clicked step, else the first to look at. */
    function chosen(v) {
      const d = planDoc(v.plan);
      if (!d) return null;
      if (v.task) return d.tasks.find((t) => t.id === v.task) || d.tasks.find((t) => t.reviews.some((x) => x.id === v.task)) || null;
      const picked = S.pick && d.tasks.find((t) => keyOfRow(t) === S.pick || t.steps.includes(S.pick));
      if (picked) return picked;
      if (d.sketch) { const t = firstTask(d.tasks); S.first = t && { plan: v.plan, key: keyOfRow(t), state: null }; return t; }
      // The answer may know better what needs a look first (a review that runs): the panel that is being read stays till its task moves on.
      const f = S.first, held = f && f.plan === v.plan && d.tasks.find((t) => keyOfRow(t) === f.key);
      if (held && (f.state === null || f.state === held.state)) { f.state = held.state; return held; }
      if (f && f.plan === v.plan) S.first = null;
      return firstTask(d.tasks);
    }
    /** The plan's answer; until it came, what the runs say of it. */
    function planDoc(id) {
      const d = doc_(planPath(id)), plan = S.byId.get(id), st = (S.cache.get(planPath(id)) || {}).status;
      if (d || !plan || st) return d;
      if (!S.sketch || S.sketch.of !== S.n || S.sketch.plan !== plan) S.sketch = { of: S.n, plan, d: sketch(plan) };
      return S.sketch.d;
    }
    const BARE = { done: 0, total: null, worked: 0, tokens: 0, live: false, quiet: null, reviews: [], gap: true };
    const STOOD = { failed_to_start: "failed to start", lost: "its job was lost", needs_orchestrator: "its orchestrator" };
    const STANDS = { done: "done", abandoned: "dropped", running: "working", held: "hold", review: "merge" };
    /** One run as a row of a plan. */
    function rowOf(t, steps) {
      const st = t.open && B.needsByRun(S.n.needs).has(t.id) ? "needs_you" : hasOwn(STANDS, t.status) ? STANDS[t.status] : "waiting";
      return Object.assign({}, BARE, { id: t.id, steps, ref: t.ref ? (planOf(t) ? t.ref.slice(t.ref.lastIndexOf(".") + 1) : t.ref) : "", title: t.title, repo: t.project, state: st,
        why: st === "waiting" ? STOOD[t.status] || t.queued_reason || t.after_req || "a free place" : "", done: t.done || 0, total: t.total, model: t.model, model_why: t.modelWhy });
    }
    /** /api/plan/<id>.json as far as runs.json tells it: titles, states, steps, times. `gap`: this row's numbers are not known yet. */
    function sketch(plan) {
      const of = new Map(B.tasksOfPlan(S.n.runs, plan).filter((t) => t.kind !== "review").map((t) => [t.id, t])), at = new Map(), tasks = [];
      const steps = [...new Set(Object.keys(plan.steps).concat(Object.keys(plan.links)))].filter((k) => !k.includes("."));
      for (const k of steps) {
        const tied = [].concat(plan.links[k] || []).map((id) => of.get(id)).filter(Boolean);       // one task as text, or a list
        if (!tied.length) tasks.push(Object.assign({}, BARE, { id: null, steps: [k], ref: plan.steps[k] || k, title: "", repo: plan.project, state: "waiting", why: "" }));
        for (const t of tied) {
          if (at.has(t.id)) at.get(t.id).push(k);
          else { at.set(t.id, [k]); tasks.push(rowOf(t, at.get(t.id))); }
        }
      }
      for (const t of of.values()) if (!at.has(t.id)) tasks.push(rowOf(t, []));
      return { sketch: true, id: plan.id, tasks };
    }
    const graph = (id) => (id ? S.cache.get(B.runApi(id)) || null : null);
    const okGraph = (id) => { const g = graph(id); return g && g.status === 200 ? g.value : null; };

    // ---- drawing: panels kept by name
    function sameDeps(a, b) { return a && a.length === b.length && a.every((x, i) => x === b[i]); }
    /** Fill panel `name` again when one of `deps` (compared by identity) is new; the focus goes back to the same control. */
    function paint(name, deps, build) {
      const p = S.panels.get(name);
      if (!p || sameDeps(p.deps, deps)) return;
      const act = doc.activeElement, key = act && act.getAttribute && within(act, p.node) ? act.getAttribute("data-k") : null;
      const sel = key && act.tagName === "TEXTAREA" ? [act.selectionStart, act.selectionEnd] : null;
      p.deps = deps;
      patch(p.node, [].concat(build()).flat().filter(Boolean));
      if (key === null || within(doc.activeElement, p.node)) return;
      const to = find(p.node, key);
      if (to && to.focus) { to.focus({ preventScroll: true }); if (sel && to.setSelectionRange) to.setSelectionRange(sel[0], sel[1]); }
    }
    const FORM = ["BUTTON", "SELECT", "TEXTAREA", "INPUT"];
    const keyOf = (n) => (n.getAttribute ? n.getAttribute("data-k") : null);
    const css = (n) => (n.style ? [n.style.width, n.style.height].join() : "");
    /** Do two nodes say the same, what stands in their fields included? */
    function same(a, b) {
      if (!a.isEqualNode(b)) return false;
      if (!a.querySelectorAll) return true;
      const of = (n) => (FORM.includes(n.tagName) ? [n] : Array.from(n.querySelectorAll("select, textarea, input"))).map((x) => x.value).join("\n");
      return of(a) === of(b);
    }
    /** `was` made to say what `is` says, or `is` itself where that cannot be done in place (another thing, a control with its handler). */
    function turn(was, is) {
      if (!was) return is;
      if (same(was, is)) return was;
      if (was.nodeType !== 1 || is.nodeType !== 1 || was.tagName !== is.tagName || keyOf(was) !== keyOf(is) || FORM.includes(is.tagName) || css(was) !== css(is)) return is;
      for (const k of was.getAttributeNames()) if (is.getAttribute(k) === null) was.removeAttribute(k);
      for (const k of is.getAttributeNames()) if (k !== "style" && was.getAttribute(k) !== is.getAttribute(k)) was.setAttribute(k, is.getAttribute(k));
      patch(was, Array.from(is.childNodes));
      return was;
    }
    /** Give `box` the children `kids` and touch only what differs: rows are found again by their `data-k`, others by their place. */
    function patch(box, kids) {
      const old = Array.from(box.childNodes), next = kids.slice();
      let a = 0, z = 0;
      while (a < old.length && a < kids.length && same(old[a], kids[a])) { next[a] = old[a]; a++; }
      while (z < old.length - a && z < kids.length - a && same(old[old.length - 1 - z], kids[kids.length - 1 - z])) { next[kids.length - 1 - z] = old[old.length - 1 - z]; z++; }
      const mid = old.slice(a, old.length - z), named = new Map(mid.filter(keyOf).map((n) => [keyOf(n), n])), plain = mid.filter((n) => !keyOf(n));
      for (let i = a; i < kids.length - z; i++) {
        const k = keyOf(kids[i]), was = k ? named.get(k) : plain.shift();
        if (k) named.delete(k);
        next[i] = turn(was, kids[i]);
      }
      const stay = new Set(next);
      for (const n of old) if (!stay.has(n)) box.removeChild(n);
      next.forEach((n, i) => { const here = box.childNodes[i] || null; if (here !== n) box.insertBefore(n, here); });
    }
    function within(n, box) { for (let i = 0; n && i < 200; i++, n = n.parentNode) if (n === box) return true; return false; }
    function find(root, key) { return Array.from(root.querySelectorAll(".pl-k, a, button, input, select, textarea")).find((x) => x.getAttribute("data-k") === key) || null; }
    function panel(name, cls, label, tag) {
      const e = attr(el(tag || "section", cls), { "aria-label": label || null });
      S.panels.set(name, { node: e, deps: null });
      return e;
    }
    /** The head row's place: the shell's header when it offers one (`feed.head`), else the page's own first row. */
    const headSlot = () => (S.feed && S.feed.head ? S.feed.head() : null);
    function headRow(page, name, inShell) {
      const slot = inShell ? headSlot() : null;
      if (!slot) { page.append(panel(name, "pl-head", null, "header")); return; }
      slot.replaceChildren(el("div", "plans", panel(name, "pl-head", null, "div")));
    }
    function frame(key, make) {
      if (S.frame === key) return;
      S.frame = key;
      S.panels = new Map();
      const slot = headSlot();
      if (slot) slot.replaceChildren();
      S.host.replaceChildren(make());
      const v = view(), knew = key === "ref" || S.cache.has(v.kind === "list" ? PLANS : v.plan ? planPath(v.plan) : taskPath(v.task));
      if (!knew) fadeIn();
    }
    /** The one motion (shell.css), for a view that is opened for the first time: once, and gone before a poll could add a row to it. */
    function fadeIn() {
      const nodes = [...S.panels].filter(([name]) => name !== "head" && name !== "lhead").map(([name, p]) => [p.node, name === "open" || name === "tasks" ? "m-list" : "m-in"]);
      for (const [e, cls] of nodes) e.className += " " + cls;
      const timer = env.setTimeout(() => { for (const [e, cls] of nodes) e.className = e.className.split(" ").filter((c) => c !== cls).join(" "); }, FADE_MS);
      S.off.push(() => env.clearTimeout(timer));
    }
    function render() {
      if (!S || hold([S.host, headSlot()], render)) return;
      S.minute = Math.floor(now() / 60000);
      const v = view(), r = S.route, waits = v.kind + ":" + wanted().join(" ");
      if (S.waits !== waits) {
        Object.assign(S, { waits, late: false });
        if (S.lateT !== null) { env.clearTimeout(S.lateT); S.lateT = null; }
      }
      const m = S.n && (r.view === "plan" || r.view === "run") && !S.byId.has(r.id) ? B.refMatches(r, S.n.runs, S.byId) : null;
      const page = () => el("div", "plans");
      if (m && m.length !== 1) {
        frame("ref", () => { const p = page(); p.append(panel("ref", "pl-panel", "Which one")); return p; });
        paint("ref", [r.id, S.n.runs], () => [el("h1", "", m.length ? r.id + " is not unique in " + r.project : "Nothing is named " + r.id + " in " + r.project),
          m.map((x) => link(runRoute(x), "pl-line", runName(x), el("small", "", shortHome(x.repo) + " · " + x.id))), link("#/plans", "pl-line", "All plans")]);
      } else if (v.kind === "list") renderList(v, page);
      else renderPlan(v, page);
      if (S.scroll) {
        const e = find(S.host, S.scroll);
        if (e) { S.scroll = null; if (e.scrollIntoView) e.scrollIntoView({ block: "center" }); }
      }
    }
    const folder = (project) => {
      const n = S.n, x = n ? n.repos.concat((n.usage && n.usage.others) || []).find((y) => y.project === project) : null;
      return x && x.repo ? shortHome(x.repo) : "";
    };
    /** With more than one person: is this plan or task somebody else's? Then nothing here acts on it. */
    const theirs = (run) => !!(S.n && S.n.me && run && run.person && run.person !== S.n.me.id);
    const mayShow = (run) => whose === "all" || !theirs(run);
    /** The server does not answer: since when what stands here stands. */
    function trouble() {
      if (!S.errors) return null;
      const at = wanted().map((p) => S.cache.get(p)).filter((x) => x && x.status === 200 && x.at).map((x) => x.at);
      return el("p", "pl-warn", "The board's server does not answer. " + (at.length ? "This page is old: it shows what was known at " + new Date(Math.min(...at)).toLocaleTimeString() : "What you see may be old") + "; the next try comes by itself.");
    }

    // ---- one plan (or a task alone)
    function renderPlan(v, page) {
      const alone = v.kind === "task";
      frame(v.kind + ":" + (alone ? "" : v.plan), () => {
        const p = page();
        headRow(p, "head", true);
        if (!alone) p.append(panel("stages", "pl-stages", "Path to done"), panel("waves", "pl-panel", "Waves"));
        const body = el("div", "pl-body two" + (alone ? " alone" : "")), left = el("div", "pl-col"), right = el("div", "pl-col");
        if (!alone) left.append(panel("tasks", "pl-panel pl-table", "Tasks"));
        (alone ? left : right).append(panel("task", "pl-panel pl-sel", "Selected task"));
        (alone ? right : left).append(panel("events", "pl-panel", "What happened"));
        right.append(panel("decisions", "pl-panel", "Decided for you"), panel("others", "pl-panel", "Other plans"));
        body.append(left, right);
        p.append(body);
        if (!alone) p.append(panel("record", "pl-panel", "The plan's record"));
        return p;
      });
      const plan = S.byId.get(v.plan) || null, run = v.task ? S.byId.get(v.task) || null : null;
      const d = alone ? null : planDoc(v.plan);
      const row = alone ? null : chosen(v);
      const id = v.task || (row && row.id);
      const t = id ? doc_(taskPath(id)) : null;
      const top = alone ? run : plan;
      const facts = alone ? t : d && !d.sketch ? d : null;
      paint("head", [top, S.errors, S.minute, S.n, S.late, alone && graph(v.task)], () => head(top, S.route.project, alone ? v.task : v.plan));
      if (!alone) {
        const missing = (S.cache.get(planPath(v.plan)) || {}).status;
        const nothing = () => (missing && missing !== 200 ? none("This plan's facts could not be read (" + missing + ").") : wait());
        paint("stages", [d], () => (d ? stages(d.tasks).filter((g) => !d.sketch || g.key !== "dropped").map((g) => stage(g, d.sketch)) : []));
        const pg = graph(v.plan);                               // the waves of the steps come from it
        paint("tasks", [d, pg, missing, S.late, row && keyOfRow(row), S.more.get("tasks")], () => (d ? taskTable(d, row, plan) : nothing()));
        paint("waves", [d, pg, row && keyOfRow(row)], () => (d ? wavesPart(d, row, plan) : []));
        paint("record", [plan, pg, openKeys("record"), openKeys("n:" + v.plan), openKeys("e:" + v.plan), S.n && S.n.needs, S.minute], () => record(plan, v.plan, pg));
      }
      const seen = id && S.byId.get(id), quick = seen && !(S.cache.get(taskPath(id)) || {}).status ? rowOf(seen, []) : null;     // the runs know it, its answer is on its way
      const shown = id && t ? (v.task && row && v.task !== row.id ? t.row : Object.assign({}, row || {}, { gap: false }, t.row, row ? { ref: row.ref || t.row.ref, steps: row.steps } : {})) : row && (!id || row.id === id) ? row : quick;
      const stepOf = row && !alone ? row.steps.join() : "";
      paint("task", [shown && JSON.stringify([shown.id, shown.state, shown.why, shown.gap, shown.done, shown.total]), t, graph(id), stepOf, stepOf && graph(v.plan), S.tab, S.late, openKeys("n:"), openKeys("e:"), openKeys("full"), id && S.byId.get(id),
        S.tab === "details" && S.minute, S.n && S.n.needs, (S.cache.get(taskPath(id || "")) || {}).status],
      () => detail(shown, id, t, v));
      const project = top ? top.project : S.route.project;
      paint("others", [S.n && S.n.runs, S.n && S.n.repos, project, v.plan, S.more.get("others")], () => (S.n ? othersPart(project, v.plan) : []));
      paint("events", [facts, S.late, S.more.get("events"), new Date(now()).toDateString()], () => events(facts));
      paint("decisions", [facts, S.late, top && theirs(top), S.change, S.said, S.more.get("decisions"), openKeys("d:")], () => decisions(facts, top));
    }
    const openKeys = (pre) => [...S.open].filter((k) => k.startsWith(pre)).sort().join("|");

    function head(run, project, id) {
      const p = run ? run.project : project;
      const g = okGraph(id);
      const bits = run ? [(run.kind === "plan" ? "Started " : "Created ") + (fmtWhen(run.created, now()) || "–"), run.kind === "plan" && run.owner ? "run by " + run.owner : "",
        run.open ? "" : statusWord(run) + (run.finished ? " " + fmtWhen(run.finished, now()) : "")].filter(Boolean).join(", ") : "";
      const kids = [link("#/plans", "", "Plans"), deco("pl-sep", "/"), tip(link(routeHash({ view: "repo", project: p, tab: "runs" }), "", p), run && run.repo ? shortHome(run.repo) : folder(p)), deco("pl-sep", "/"),
        tip(el("h1", "", run ? stripTitle(run.title) : g && g.title ? g.title : S.n ? "Not in the records" : wait() ? "Loading…" : ""), id)];
      if (run && run.ref) kids.push(mono(run.ref.replace(".", " · "), "pl-mu"));
      if (bits) kids.push(el("span", "pl-mu", bits));
      if (run && run.orphan) kids.push(tip(el("span", "pl-chip", "no owner"), adoptHint(run)));
      kids.push(el("span", "pl-gap"));
      if (run && run.next) kids.push(tip(el("span", "pl-next", "Next: " + run.next), run.next));
      if (run && run.kind === "plan") {
        kids.push(button("pl-btn", "Decisions", "go:decisions", () => { const e = S.panels.get("decisions").node; e.scrollIntoView({ block: "start" }); attr(e, { tabindex: "-1" }); e.focus(); }));
      }
      return kids.concat(trouble());
    }
    const adoptHint = (r) => "its owner is gone; another orchestrator of this repository takes it over with: ccbridge plan adopt " + r.id + ' --why "..."';
    function stage(g, open) {
      return el("div", "pl-stage", el("div", "", el("b", "", open ? gap(0) : String(g.n)), el("span", "", g.name)), deco("pl-line-" + g.key), open ? el("p", "", gap(8)) : tip(el("p", "", g.what), g.what));
    }
    /** (task) -> the wave its step names in the plan's record (before it came: in the list's answer, when that is kept), else null. */
    function waves(plan) {
      const lay = okGraph(plan ? plan.id : "");
      const row = lay || !plan ? null : ((doc_(PLANS) || {}).plans || []).find((p) => p.id === plan.id);
      const wave = new Map(lay ? problemsOf(lay).map((n) => [n.id, B.parseWave(n.title)]) : Object.entries((row && row.waves) || {}));
      return (t) => { const w = t.steps.map((s) => wave.get(s)).find((x) => x !== null && x !== undefined); return w === undefined ? null : w; };
    }
    /** A link that chooses task `t` of the plan `d` in place. */
    function taskLink(d, t, cls, key, on) {
      const href = t.id ? runRoute(S.byId.get(t.id) || { id: t.id, kind: "task", project: t.repo }) : routeHash({ view: "plan", project: t.repo, id: d.id, p: t.steps[0] });
      const a = attr(link(href, cls + (on ? " on" : "")), { "aria-current": on ? "true" : null, "data-k": key + keyOfRow(t) });
      a.addEventListener("click", (ev) => {
        if (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || (ev.button || 0) !== 0) return;       // a new tab: the browser's own way
        ev.preventDefault();
        pick(t, a.getAttribute("href"));
      });
      return a;
    }
    /** What can run side by side: one column per wave, in order. Nothing for a plan without waves. */
    function wavesPart(d, row, plan) {
      const of = waves(plan), cols = new Map();
      for (const t of d.tasks) { const w = of(t); if (!cols.has(w)) cols.set(w, []); cols.get(w).push(t); }
      const order = [...cols.keys()].filter((w) => w !== null).sort((a, b) => a - b);
      if (!order.length) return [];
      if (cols.has(null)) order.push(null);
      return [el("div", "pl-ph", el("h2", "", "Waves"), el("span", "pl-mu", "one column can run side by side, the next one waits for it")), el("div", "pl-waves", order.map((w) => el("div", "pl-wave",
        el("h3", "", w === null ? "Without a wave" : "Wave " + w), cols.get(w).map((t) => {
          const a = taskLink(d, t, "pl-box", "w:", row === t);
          a.append(el("span", "pl-name", t.ref ? mono(t.ref + " ") : null, el("span", "", t.title || gap(8))), el("small", "", dot(t.state), stateWord(t)));
          return tip(a, t.title + (t.why ? "\n" + t.why : ""));             // one line each: the whole title in the tooltip and in the table
        }))))];
    }
    /** The repository's other plans, one click away. */
    function othersPart(project, id) {
      const list = B.plansOf(S.n.runs, project, S.n.repos).filter((r) => r.id !== id);
      if (!list.length) return [];
      const [rows, more] = cut("others", list, 8);
      return [el("div", "pl-ph", el("h2", "", "Other plans of " + project), el("span", "pl-mu", String(list.length))),
        ...rows.map((r) => tip(link(runRoute(r), "pl-line", runName(r), el("small", "", (r.open ? "open" : words(r.status)) + " · " + count(B.tasksOfPlan(S.n.runs, r).length, "task"))), r.id)), more];
    }
    function taskTable(d, row, plan) {
      const headRow = attr(el("div", "pl-row pl-hrow", ...["No.", "Task", "Repository", "State", "Criteria met", "Worked", "Tokens", "Reviews"].map((x) => el("span", "", x))), { "aria-hidden": "true" });
      const of = waves(plan);
      const [rows, more] = cut("tasks", d.tasks, 60);
      const out = [el("div", "pl-ph", el("h2", "", "Tasks"), el("span", "pl-mu", count(d.tasks.length, "task") + (d.sketch ? "" : " · worked " + worked(d.worked) + " · " + (d.tokens ? fmtTokens(d.tokens) + " tokens · " : "") + count(d.reviews, "review")))), headRow];
      for (const t of rows) {
        const w = of(t), a = taskLink(d, t, "pl-row", "t:", row === t);
        const st = stateWord(t);
        a.append(mono(t.ref || "–", "pl-no"), el("span", "pl-name", t.title || gap(8), w !== null ? el("small", "", "wave " + w) : null, t.model ? tip(el("small", "", t.model), t.model_why) : null), el("span", "pl-repo", t.repo),
          tip(el("span", "pl-state", dot(t.state), el("span", "", st, quiet(t) ? el("small", "pl-quiet", quiet(t)) : null)), t.why),
          el("span", "pl-crit", bar(t.done, t.total), mono(t.total ? t.done + "/" + t.total : "–")), el("span", "pl-num", el("em", "", "worked "), t.gap ? gap(3) : mono(worked(t.worked))),
          el("span", "pl-num", el("em", "", "tokens "), t.gap ? gap(2) : mono(used(t))), el("span", "pl-num", el("em", "", "reviews "), t.gap ? gap(1) : mono(String(t.reviews.length))));
        out.push(a);
      }
      if (!rows.length) out.push(none("No tasks yet."));
      return out.concat(more);
    }
    function pick(t, href) {
      S.keepTab = true;
      if (t.id) replace(href); else { replace(href); S.pick = t.steps[0]; S.scroll = null; }
      render();
      const box = S.panels.get("task");
      if (win.innerWidth <= 1200 && box) box.node.scrollIntoView({ block: "start" });
      tick();
    }

    // ---- the chosen task
    function detail(t, id, d, v) {
      const run = id ? S.byId.get(id) || null : null, g = okGraph(id), gs = graph(id);
      if (!t && !g) {
        const st = id && (S.cache.get(taskPath(id)) || {}).status;
        if (!id && v.kind === "plan") return planDoc(v.plan) ? none("This plan has no tasks yet.") : wait();
        return st && st !== 200 && S.n ? [el("h2", "", "Not in the records"), none("No plan or task has the id " + id + ".")] : wait();
      }
      const title = t ? t.title : g.title;
      const review = !!((run && run.kind === "review") || (d && d.review_of));
      const out = [el("div", "pl-sh", t && t.ref ? mono(t.ref, "pl-no") : null, tip(el("h2", "", title), id), review ? el("span", "pl-chip", "review") : null, traceLink(run))];
      if (run && run.model) out.push(el("p", "pl-mu", "Model: " + run.model + " · " + run.modelWhy));
      if (t) out.push(el("p", "pl-say", dot(t.state), el("b", "", stateWord(t)), " ", saying(t)));
      if (t && quiet(t)) out.push(el("p", "pl-mu", "Nothing recorded: " + quiet(t) + (t.quiet.step ? ", at: " + t.quiet.step : "")));
      if (d && d.review_of && S.byId.get(d.review_of)) out.push(el("p", "pl-mu", "It reads ", link(runRoute(S.byId.get(d.review_of)), "", runName(S.byId.get(d.review_of)))));
      if (!id) return out.concat(stepPart(t, v));
      const open = g ? g.questions.length : 0, n = { criteria: t && t.total !== null ? t.done + "/" + t.total : null, changes: d && d.changes && d.changes.count, talk: d && (d.talk.length + open),
        reviews: t && t.reviews.length };
      const coming = !d && !(S.cache.get(taskPath(id)) || {}).status;
      const tabs = attr(el("div", "pl-tabs"), { role: "tablist", "aria-label": "Views" });
      TABS.forEach(([k, name], i) => {
        const b = button(k === S.tab ? "on" : "", name + (n[k] ? " " + n[k] : ""), "tab:" + k, () => { S.tab = k; render(); }, { role: "tab", "aria-selected": k === S.tab, tabindex: k === S.tab ? 0 : -1 });
        if ((coming && (k === "changes" || k === "talk" || k === "reviews")) || (k === "changes" && d && d.changes && d.changes.pending)) b.append(el("span", "", " ", gap(1)));
        b.addEventListener("keydown", (ev) => {
          const j = ev.key === "ArrowRight" ? i + 1 : ev.key === "ArrowLeft" ? i - 1 : ev.key === "Home" ? 0 : ev.key === "End" ? TABS.length - 1 : null;
          if (j === null) return;
          ev.preventDefault();
          S.tab = TABS[(j + TABS.length) % TABS.length][0];
          render();
          const to = find(S.host, "tab:" + S.tab);
          if (to) to.focus();
        });
        tabs.append(b);
      });
      const body = attr(el("div", "pl-view"), { role: "tabpanel", "aria-label": TABS.find((x) => x[0] === S.tab)[1] });
      if (S.tab === "criteria") body.append(...(g ? criteria(id, run, g, d ? d.from : {}) : !gs && t ? criteriaGap(t.total) : [noGraph(gs)].filter(Boolean)));
      else if (S.tab === "changes") body.append(...(d && !(d.changes && d.changes.pending) ? changes(d.changes) : [wait()].filter(Boolean)));
      else if (S.tab === "talk") body.append(...(d ? talk(d, g, run) : [wait()].filter(Boolean)));
      else if (S.tab === "reviews") body.append(...(t ? reviews(t, run) : [wait()].filter(Boolean)));
      else if (S.tab === "timeline") body.append(...timeline(d, g));
      else body.append(...details(t, run, d, id));
      out.push(tabs, body);
      if (t) {
        const found = t.reviews.reduce((a, r) => a + r.findings, 0), fixed = t.reviews.reduce((a, r) => a + r.fixed, 0);
        const fact = (k, x) => tip(el("div", "", el("span", "", k), el("b", "", x === null ? gap(3) : x)), x);
        out.push(el("div", "pl-facts", fact("Worked", t.gap ? null : worked(t.worked)), fact("Tokens", t.gap ? null : used(t)),
          fact("Review findings", t.gap ? null : !found ? "none" : found === fixed ? fixed + " fixed" : fixed + " of " + found + " fixed"),
          fact(t.state === "done" || t.state === "dropped" ? "Ended" : "Waits for", t.state === "done" || t.state === "dropped" ? (run && run.finished ? fmtWhen(run.finished, now()) : "–") : t.state === "working" ? "its worker" : t.state === "merging" ? "the merge" : t.why || (t.gap ? null : "–"))));
      }
      if (v.kind === "plan" && t && t.steps.length) {
        out.push(fold("pl-fold", t.steps.map((s) => nodeName(S.byId.get(v.plan), s)).join(", ") + " in the plan", "n:step"));
        if (S.open.has("n:step")) out.push(...stepPart(t, v));
      }
      return out;
    }
    /** The plan's own step(s) behind a row: decision marker, warning, note, record. */
    function stepPart(t, v) {
      const g = okGraph(v.plan);
      if (!g) return [wait()];
      const out = [];
      for (const s of t.steps) {
        const n = g.nodes.find((x) => x.id === s);
        if (!n) continue;
        const b = B.decisionBadge(g.decisions, s), w = B.decisionWarn(g.decisions, s);
        out.push(el("p", "", nodeName(S.byId.get(v.plan), s) + ": " + stripTitle(n.title) + " (" + nodeWord(n) + ")"));
        if (b) out.push(el("p", "pl-mu", b.title));
        if (w) out.push(el("p", "pl-warn", w.text + ": " + w.title));
        out.push(...nodeBody(v.plan, g, n, new Set([s])));
      }
      return out;
    }
    function noGraph(gs) {
      const st = gs && gs.status;
      return !st ? wait() : none(st === 404 ? "The criteria appear once its worker has started." : st === 413 ? "Its record is too large to show here." : "Its record could not be read (" + st + "); the next try comes by itself.");
    }
    const mark = (st) => ({ done: ["ok", "✓"], verified: ["ok", "✓"], in_progress: ["run", "●"], pending_verification: ["run", "◐"], dead_end: ["bad", "✕"], blocked: ["bad", "!"], inconclusive: ["bad", "?"],
      abandoned: ["mu", "–"], superseded: ["mu", "–"] }[st] || ["mu", "○"]);
    function nodeRow(runId, g, n, from, seen, depth) {
      const key = "n:" + runId + ":" + n.id, on = S.open.has(key), [cls, sign] = mark(n.status);
      const b = button("pl-node" + (depth ? " sub" : ""), "", key, () => flip(key), { "aria-expanded": on });
      const kind = n.kind && n.kind !== "problem" ? n.kind[0].toUpperCase() + n.kind.slice(1) + ": " : "";
      b.append(deco("pl-m pl-m-" + cls, sign), tip(mono(nodeName(S.byId.get(runId), n.id), "pl-mu"), n.id), el("span", "", kind + stripTitle(n.title)),
        el("span", "pl-from", [n.status === "done" ? (depth ? "done" : "met") : nodeWord(n), from].filter(Boolean).join(" · ")));
      return [b, ...(on ? [el("div", "pl-in", ...nodeBody(runId, g, n, seen))] : [])];
    }
    function nodeBody(runId, g, n, seen) {
      const lines = nodeLog(g, n), out = [];
      const log = (list) => {
        const box = el("div", "pl-log");
        for (const ln of list) {
          if (ln.k !== "evidence") { box.append(el("div", "k-" + ln.k, ln.t)); continue; }
          const key = "e:" + runId + ":" + (ln.ev.id === null ? ln.t : ln.ev.id);
          box.append(fold("k-evidence", ln.t, key));
          if (!S.open.has(key)) continue;
          box.append(el("pre", "", ln.ev.content || "(no content recorded)"));
          if (ln.ev.truncated || ln.ev.ref) box.append(el("div", "", (ln.ev.truncated ? "… cut" + (ln.ev.ref ? "; the full output is at " : "") : "ref: ") + ln.ev.ref));
        }
        return box;
      };
      if (lines.length) out.push(log(lines));
      for (const c of childrenOf(g, n.id)) if (!seen.has(c.id)) { seen.add(c.id); out.push(...nodeRow(runId, g, c, "", seen, 1)); }
      const dec = nodeDecisions(g, n.id, now());
      if (dec.length) out.push(log(dec));
      return out.length ? out : [none("Nothing recorded yet.")];
    }
    /** The criteria before their record came: as many rows as the runs count, each as high as a criterion of one line. */
    function criteriaGap(total) {
      return Array.from({ length: Math.min(total || 3, 12) }, () => el("div", "pl-node pl-wait", gap(1), gap(2), gap(8), gap(2)));
    }
    function criteria(id, run, g, from) {
      const list = problemsOf(g), seen = new Set(list.map((p) => p.id)), out = [];
      const src = { checklist: "spec", orchestrator: "added", worker: "found by its worker", human: "from you" };
      for (const p of list) out.push(...nodeRow(id, g, p, hasOwn(from, p.id) ? from[p.id] : src[p.source] || "", seen, 0));
      return out.length ? out : [none("No criteria yet.")];
    }
    function changes(c) {
      if (!c || c.note) return [none("No list of changes: " + (c ? c.note : "nothing recorded") + ".")];
      const out = [el("p", "pl-mu", count(c.count, "file") + ", " + c.add + " lines added, " + c.del + " removed" + (c.commit ? " in commit " + c.commit.slice(0, 10) : ", not committed yet") + (c.base ? ", against " + c.base : "") + ".")];
      const [rows, more] = cut("files", c.files, 40);
      for (const f of rows) out.push(el("div", "pl-file", el("span", "pl-path", f.path), f.new ? el("span", "pl-mu", "new") : el("span"), mono(f.add === null ? "binary" : "+" + f.add), mono(f.del === null ? "" : "−" + f.del)));
      if (!rows.length) out.push(none("Nothing is changed yet."));
      else if (c.count > c.files.length) out.push(none(c.count - c.files.length + " more files are not listed."));
      return out.concat(more || []);
    }
    function talk(d, g, run) {
      const out = [];
      for (const q of g ? g.questions : []) out.push(el("div", "pl-qa", el("p", "pl-mu", "Open question" + (q.node ? " on " + nodeName(run, q.node) : "") + " (" + words(q.kind) + ")"), el("p", "", q.question)));
      for (const x of d.talk) {
        out.push(el("div", "pl-qa", el("p", "pl-mu", clock(x.at, now()) + (x.node ? " · " + nodeName(run, x.node) : "")), el("p", "", el("b", "", "Worker "), x.q), el("p", "", el("b", "", "Answer "), x.a),
          x.why ? el("p", "pl-mu", "Why: " + x.why) : null));
      }
      return out.length ? out : [none("The worker asked nothing. What it said at each stop is in the timeline's full record.")];
    }
    function reviews(t) {
      const out = [];
      for (const r of [...t.reviews].reverse()) {
        const run = S.byId.get(r.id);
        out.push(el("div", "pl-rv", el("b", "", "Review " + r.n), el("span", "", r.state === "done" ? (r.findings ? count(r.findings, "finding") + ", " + r.fixed + " fixed" : "no findings") : r.state),
          el("span", "pl-mu", [r.at ? clock(r.at, now()) : "", worked(r.worked), r.tokens ? used(r) + " tokens" : ""].filter(Boolean).join(" · ")), run ? link(runRoute(run), "", "its own record") : null));
        for (const x of r.items) {
          out.push(el("div", "pl-find", mono(x.id, "pl-mu"), el("div", "", x.title || "(its text is gone with the review's folder)", el("small", "", [x.severity, x.where, x.criterion ? "criterion " + nodeName(S.byId.get(t.id), x.criterion) : ""].filter(Boolean).join(" · "))),
            el("span", "pl-r-" + (x.result === "fixed" ? "ok" : "mu"), (x.result === "fixed" ? "✓ " : "") + x.result)));
        }
      }
      return out.length ? out : [none("No second Claude has read this change yet.")];
    }
    function fullRecord(g) {
      return timelineItems(g).map((it) => {
        const at = it.ts ? clock(it.ts, now()) : "open", where = it.node ? " " + it.node : "";
        if (it.type === "event") return el("div", "pl-ev", mono(at), el("div", "", el("p", "", it.actor + " " + words(it.op) + where + (it.verdict ? ": " + it.verdict : "")), it.why ? el("p", "pl-mu", it.why) : null));
        if (it.type === "stop") return el("div", "pl-ev", mono(at), el("div", "", el("p", "", "worker stopped" + (it.verdict ? ": " + it.verdict : "")), it.said ? el("p", "pl-mu", "said: " + it.said) : null, it.reply ? el("p", "pl-mu", "reply: " + it.reply) : null));
        return el("div", "pl-ev", mono(at), el("div", "", el("p", "", "open question #" + it.id + " (" + words(it.kind) + ")" + where), el("p", "pl-mu", it.question)));
      });
    }
    function timeline(d, g) {
      const out = d ? d.events.map((e) => eventRow(e, false)) : [wait()].filter(Boolean);
      if (d && !d.events.length) out.push(none("Nothing has happened yet."));
      const n = g ? timelineItems(g).length : 0;
      if (n) { out.push(fold("pl-fold", "Full record, oldest first (" + n + ")", "full")); if (S.open.has("full")) out.push(...fullRecord(g)); }
      return out;
    }
    function details(t, run, d, id) {
      if (!run) return [pairs([["id", id]])];
      const waits = [run.q ? count(run.q, "question") : "", run.v ? run.v + " to verify" : "", run.p ? run.p + " proposed" : ""].filter(Boolean).join(", ");
      const mine = S.n.needs.concat(S.n.handling).filter((n) => n.run === id);
      return [pairs([["status", statusWord(run) + (t && t.why ? " (" + t.why + ")" : "")], ["kind", run.kind], ["criteria", B.progressText(run, "met")], ["open items", waits], ["waits because", run.queued_reason],
        ...mine.map((n) => [n.who === "ve" ? "needs you" : "Claude's to do", n.who === "ve" ? B.needSentence(n, "", run) : B.handlingSentence(n, run), n.text]),
        ["job", run.job ? run.job.state + " " + liveDur(run.job.elapsed_s, run.open) + (run.job.billing ? " · " + run.job.billing : "") : ""], ["jobs so far", d ? d.jobs.length : ""],
        ["context", fmtCtx(run.ctx)], ["created", fmtWhen(run.created, now())], ["updated", fmtAgo(run.updated, now())], ["finished", run.finished ? fmtWhen(run.finished, now()) : ""],
        ["duration", liveDur(run.duration_s, run.open)], ["labels", run.labels.join(", ")], ["Eureka", run.req ? "task of " + run.req : ""], ["run by", d ? d.owner : ""],
        ["branch", d && d.changes ? d.changes.branch : ""], ["repository", shortHome(run.repo)], ["short name", run.ref], ["id", run.id], ...usedPairs(run)])];
    }

    // ---- what happened, what was decided
    function eventRow(e, ref) {
      const run = S.byId.get(e.run);
      return el("div", "pl-ev" + (ref ? " ref" : ""), tip(mono(clock(e.at, now())), fmtWhen(e.at * 1000, now())), ref ? (run && run.kind !== "plan" ? link(runRoute(run), "pl-mono", e.ref || "–") : mono(e.ref)) : null, el("span", "", e.text));
    }
    function events(d) {
      const out = [el("div", "pl-ph", el("h2", "", "What happened"), el("span", "pl-mu", "newest first"))];
      if (!d) return out.concat(wait());
      const [rows, more] = cut("events", d.events, EVENTS);
      return out.concat(rows.length ? rows.map((e) => eventRow(e, true)) : none("Nothing yet."), more);
    }
    function decisions(d, top) {
      const not = theirs(top);
      const out = [el("div", "pl-ph", el("h2", "", not ? "Decided for " + top.person : "Decided for you"), el("span", "pl-mu", not ? "only " + top.person + " changes them" : "change any of them here"))];
      if (!d) return out.concat(wait());
      const [rows, more] = cut("decisions", d.decisions, DECISIONS);
      for (const x of rows) {
        const key = "d:" + x.run + ":" + x.at + ":" + x.kind + ":" + x.text.slice(0, 40), on = S.change === key;
        const extra = x.more || x.why;
        out.push(el("div", "pl-dec", mono(x.ref, "pl-mu"), el("div", "", el("p", "pl-clamp", x.text), extra ? fold("pl-fold", x.kind === "answer" ? "The question and why" : "Why", key) : null,
          S.open.has(key) ? [x.text.length > 160 ? el("p", "", x.text) : null, x.more ? el("p", "pl-mu", x.more) : null, x.why ? el("p", "pl-mu", "Why: " + x.why) : null] : null),
        not ? null : button("pl-link", "Change", "c:" + key, () => { S.change = on ? null : key; S.said = ""; render(); if (!on) { const a = find(S.host, "draft"); if (a) a.focus(); } },
          { "aria-expanded": on, "aria-label": "Change: " + x.text.slice(0, 120) })));
        if (on && !not) out.push(changeForm(x, top, key));
      }
      if (!rows.length) out.push(none(not ? "Nothing was decided here." : "Nothing was decided for you here."));
      return out.concat(more);
    }
    /** The board never writes to a session: it makes the message, Ve pastes it to the plan's orchestrator. */
    function changeForm(x, top, key) {
      const draft = () => S.drafts.get(key) || "";            // kept per decision while the board's page lives
      const a = attr(el("textarea"), { "data-k": "draft", rows: 3, "aria-label": "What should happen instead", placeholder: "What should happen instead" });
      a.value = draft();
      a.addEventListener("input", () => { S.drafts.set(key, a.value.slice(0, DRAFT_MAX)); });
      const plan = () => (top && S.byId.get(top.id)) || top;       // at the click: this form outlives a new title and a new owner
      const text = () => "Please change a decision in “" + (top ? stripTitle(plan().title) : "") + "”" + (x.ref && x.ref !== "Plan" ? " (" + x.ref + ", " + x.run + ")" : " (" + x.run + ")") + ".\nDecided: " + x.text + "\nInstead: " + draft().trim();
      const done = (t) => { if (S) { S.said = t; render(); } };
      const project = top ? top.project : null;
      return attr(el("div", "pl-change", a, el("div", "", button("pl-btn", "Copy the message", "copy", () => {
        if (!draft().trim()) { done("Write first what should happen instead."); return; }
        const msg = text(), to = plan();
        Promise.resolve().then(() => env.copy(msg)).then(() => done("Copied. Paste it to the orchestrator" + (to && to.owner ? " (" + to.owner + ")" : "") + "."), () => done("The browser did not allow copying."));
      }), link(routeHash({ view: "terminal", term: project }), "", "Open the Terminal"), attr(el("span", "pl-mu", S.said), { role: "status" }))), { "data-k": "form:" + key });
    }

    // ---- the plan's own record: its facts, steps and full timeline
    function record(plan, id, gs) {
      const g = gs && gs.status === 200 ? gs.value : null, on = S.open.has("record");
      const out = [fold("pl-fold pl-big", "The plan's record: facts, steps, full timeline", "record")];
      out[0].setAttribute("data-k", "record");
      if (!on) return out;
      if (plan) {
        const tasks = B.tasksOfPlan(S.n.runs, plan), ids = new Set([id].concat(tasks.map((t) => t.id))), needs = S.n.needs.filter((n) => ids.has(n.run));
        out.push(pairs([["status", plan.open ? "in progress" : words(plan.status)], ["steps", plan.total !== null ? (plan.done || 0) + " of " + plan.total + " done" : ""],
          ["tasks", tasks.length + ", " + tasks.filter(isRunning).length + " running"], ["needs you", needs.length ? needs.map((n) => B.needSentence(n, "", S.byId.get(n.run))).join("; ") : "nothing"],
          ["decision warnings", g && g.decisions && g.decisions.count ? String(g.decisions.count) : ""], ["owner", plan.owner || "unknown"], ["next", plan.next || "none set"], ["orphan", plan.orphan ? adoptHint(plan) : ""],
          ["created", fmtWhen(plan.created, now())], ["updated", fmtAgo(plan.updated, now())], ["finished", plan.finished ? fmtWhen(plan.finished, now()) : ""], ["duration", liveDur(plan.duration_s, plan.open)],
          ["repository", shortHome(plan.repo)], ["short name", plan.ref], ["id", plan.id], ...usedPairs(plan)]));
      }
      if (!g) return out.concat(noGraph(gs));
      out.push(el("h3", "", "Steps"));
      const list = problemsOf(g), seen = new Set(list.map((p) => p.id));
      for (const p of list) {
        const b = B.decisionBadge(g.decisions, p.id), w = B.decisionWarn(g.decisions, p.id);
        out.push(...nodeRow(id, g, p, [b ? b.text : "", w ? w.text : ""].filter(Boolean).join(" · "), seen, 0));
      }
      if (!list.length) out.push(none("No steps yet."));
      out.push(el("h3", "", "Full timeline, oldest first"), ...fullRecord(g));
      return out;
    }

    // ---- the list
    function renderList(v, page) {
      frame("list:" + (v.project || ""), () => {
        const p = page();
        const right = el("div", "pl-col"), left = el("div", "pl-col"), top = el("div", "pl-body");
        headRow(p, "lhead", !!v.project);
        left.append(panel("open", "pl-panel pl-table", "Open plans"), panel("ended", "pl-panel pl-table", "Finished plans"));
        right.append(...[panel("needs", "pl-panel", "Needs you"), v.project ? null : panel("queued", "pl-panel", "Queued"), v.project ? null : panel("alerts", "pl-panel", "Token alerts"), v.project ? panel("eureka", "pl-panel", "Eureka") : null, panel("repos", "pl-panel", v.project ? "Repository" : "Repositories")].filter(Boolean));
        top.append(left, right);
        p.append(top, panel("runs", "pl-panel pl-table", "Tasks and reviews"));
        return p;
      });
      const n = S.n, sums = S.cache.get(PLANS);
      paint("lhead", [v.project, S.errors, folder(v.project), S.n && S.n.me, whose], () => listHead(v));
      const f = find(S.panels.get("lhead").node, "filter");
      if (f && typed(f.value) !== S.text) f.value = S.text;           // the address changed (Back, a link)
      if (!n) { paint("open", [null, S.late], wait); return; }
      const q = S.text;
      const plans = (v.project ? B.plansOf(n.runs, v.project, n.repos) : n.runs.filter((r) => r.kind === "plan")).filter((r) => mayShow(r) && B.matchText([r.title, r.id, r.ref, r.project, r.owner], q));
      const by = new Map(((sums && sums.value && sums.value.plans) || []).map((x) => [x.id, x]));
      const deps = [n.runs, sums, q, S.minute, whose];
      const table = (name, title, list, empty) => paint(name, deps.concat(S.more.get(name)), () => planTable(name, title, list, by, empty, n));
      table("open", "Open plans", plans.filter((r) => r.open), q ? "No open plan matches." : "No plan is open.");
      table("ended", "Finished plans", plans.filter((r) => !r.open), q ? "No finished plan matches." : "No plan has finished yet.");
      paint("needs", [n.needs, n.handling, n.runs, S.open.has("handling"), whose], () => needsPart(v.project, n));
      if (v.project) paint("eureka", [doc_(EUREKA), S.open.has("ideas")], () => eurekaPart(v.project, doc_(EUREKA)));
      paint("queued", [n.runs, q, S.minute, S.more.get("queued"), whose], () => queuedPart(n, q));
      paint("alerts", [n.repos, n.usage.others], () => alertsPart(n));
      paint("repos", [n.repos, n.usage.others, n.usage.people, n.runs, S.minute, openKeys("r:"), S.more.get("repos"), q, v.project ? null : doc_(EUREKA)], () => (v.project ? repoPart(v.project, n) : repoTable(n, q)));
      paint("runs", [n.runs, n.needs, n.handling, q, JSON.stringify(S.filter), S.more.get("runs"), S.minute, whose], () => runTable(v, whose === "all" ? n : Object.assign({}, n, { runs: n.runs.filter(mayShow) }), q));
    }
    /** Mine / All: the plans and tasks of the lists. Only with more than one person; kept until the page is loaded again. */
    function whoseSwitch() {
      const one = (k, name) => button("pl-btn" + (whose === k ? " on" : ""), name, "whose:" + k, () => { whose = k; S.more.clear(); render(); }, { "aria-pressed": whose === k });
      return attr(el("span", "pl-whose", one("mine", "Mine"), one("all", "All")), { role: "group", "aria-label": "Whose plans and tasks" });
    }
    function listHead(v) {
      const f = attr(el("input", "pl-find-in"), { type: "search", placeholder: "Filter by name  ( / )", "aria-label": "Filter plans and tasks by name", "data-k": "filter" });
      f.value = S.text;
      f.addEventListener("input", () => { S.text = typed(f.value); S.more.clear(); refilter(); });
      return [v.project ? [link("#/plans", "", "Plans"), deco("pl-sep", "/"), tip(el("h1", "", v.project), folder(v.project))] : el("h1", "", "Plans"), el("span", "pl-gap"), S.n && S.n.me ? whoseSwitch() : null, f, trouble()];
    }
    function strip(sum, open) {
      if (open) return el("span", "pl-strip", deco("pl-cells"), el("small", "", gap(8)));
      const cells = deco("pl-cells");
      if (sum) for (const st of ORDER) for (let i = 0; i < Math.min(sum.counts[st] || 0, 60); i++) cells.append(el("i", "pl-s-" + st));
      const text = sum ? ORDER.filter((st) => sum.counts[st]).map((st) => sum.counts[st] + " " + STATE[st]).join(", ") : "";
      return el("span", "pl-strip", cells, el("small", "", text || "no tasks yet"));
    }
    function planTable(name, title, list, by, empty, n) {
      const out = [el("div", "pl-ph", el("h2", "", title), el("span", "pl-mu", String(list.length)))];
      if (!list.length) return out.concat(none(empty));
      out.push(attr(el("div", "pl-prow pl-hrow", ...["No.", "Plan", "Tasks", "Worked", "Tokens", "Reviews", title === "Open plans" ? "Started" : "Ended"].map((x) => el("span", "", x))), { "aria-hidden": "true" }));
      const [rows, more] = cut(name, list, ROWS), needs = B.needsByRun(n.needs);
      for (const r of rows) {
        const s = by.get(r.id), open = !s && !(S.cache.get(PLANS) || {}).status, asks = (needs.get(r.id) || 0) + B.tasksOfPlan(n.runs, r).reduce((a, t) => a + (needs.get(t.id) || 0), 0);
        const a = tip(link(runRoute(r), "pl-prow"), r.id);
        a.append(mono(r.ref || "–", "pl-no"), el("span", "pl-name", el("span", "", stripTitle(r.title)), asks ? (s && s.goes_on ? el("span", "pl-chip need", "running, " + asks + (asks === 1 ? " question" : " questions")) : el("span", "pl-chip need", asks + (asks === 1 ? " needs you" : " need you"))) : null, r.orphan ? tip(el("span", "pl-chip", "no owner"), adoptHint(r)) : null,
          el("small", "", [r.project, r.total !== null ? (r.done || 0) + " of " + r.total + " steps" : "", r.owner ? "run by " + r.owner : "", r.open && r.next ? "next: " + r.next : "", r.open ? "" : words(r.status)].filter(Boolean).join(" · "))),
        strip(s, open), el("span", "pl-num", el("em", "", "worked "), open ? gap(3) : mono(s ? worked(s.worked) : "–")), el("span", "pl-num", el("em", "", "tokens "), open ? gap(2) : mono(s && s.tokens ? fmtTokens(s.tokens) : "–")),
        el("span", "pl-num", el("em", "", "reviews "), open ? gap(1) : mono(s ? String(s.reviews) : "–")), el("span", "pl-num", mono(fmtWhen(r.open ? r.created : r.finished || r.updated, now()))));
        out.push(a);
      }
      return out.concat(more);
    }
    function needsPart(project, n) {
      const mine = (x) => !project || x.project === project;
      const line = (x, text) => { const r = S.byId.get(x.run); return tip(link(x.ask ? "#/" : r ? runRoute(r, x.node) : routeHash({ view: "run", project: x.project, id: x.run, p: x.node }), "pl-line", text, el("small", "", [r ? runName(r) : x.run, x.project, x.ask ? "answer it on Home" : B.isCliHint(x.text) ? "" : x.text].filter(Boolean).join(" · "))), x.text); };
      const needs = n.needs.filter(mine), rest = n.handling.filter((x) => mine(x) && mayShow(S.byId.get(x.run)));
      const out = [el("div", "pl-ph", el("h2", "", "Needs you"), el("span", "pl-mu", String(needs.length)))];
      out.push(...(needs.length ? needs.map((x) => line(x, B.needSentence(x, "", S.byId.get(x.run)))) : [none("Nothing needs your decision.")]));
      if (rest.length) { out.push(fold("pl-fold", "Claude is handling " + rest.length, "handling")); if (S.open.has("handling")) out.push(...rest.map((x) => line(x, B.handlingSentence(x, S.byId.get(x.run))))); }
      return out;
    }
    /** Tasks that wait for a slot (or what else their reason says). */
    function queuedPart(n, q) {
      const list = n.runs.filter((r) => r.open && r.status === "queued" && mayShow(r) && B.runMatches(r, q));
      if (!list.length) return [];
      const [rows, more] = cut("queued", list, 8);
      return [el("div", "pl-ph", el("h2", "", "Queued"), el("span", "pl-mu", String(list.length))),
        ...rows.map((r) => tip(link(runRoute(r), "pl-line", runName(r, true), el("small", "", (r.queued_reason || "waits for a slot") + " · since " + fmtWhen(r.created, now()))), r.id)), more];
    }
    /** Every token alert as a sentence: a chip's tooltip is easily missed. */
    function alertsPart(n) {
      const rows = n.repos.concat(n.usage.others || []).flatMap((x) => (x.alerts || []).map((a) => link(routeHash({ view: "repo", project: x.project, tab: "runs" }), "pl-line", el("b", "", x.project),
        el("span", "pl-warn", " " + B.ALERT_CHIP[a.kind] + ": " + a.text))));
      return rows.length ? [el("div", "pl-ph", el("h2", "", "Token alerts"), el("span", "pl-mu", String(rows.length))), ...rows] : [];
    }
    function spark(x) {
      const e = attr(el("span", "pl-spark"), { role: "img", title: "runs per day, last 14 days", "aria-label": "runs per day, last 14 days: " + x.activity.join(" ") });
      for (const lv of B.sparkLevels(x.activity)) { const i = el("i"); i.style.height = Math.max(4, lv * 10) + "%"; e.append(i); }
      return e;
    }
    /** One repository, not its name alone: two folders may have the same name, and `patch` keeps a control, with its handler, by its key. */
    const repoKey = (x) => [x.project, x.term_key || "", x.repo || ""].join(":");
    /** What the row's key opens: folder, last run, alerts with their advice, tokens, the audit, the way out of the list. */
    function repoFacts(x) {
      const last = x.last_run && (S.byId.get(x.last_run.id) || x.last_run);
      const out = [pairs([["folder", shortHome(x.repo)], ["runs", x.runs === undefined ? "" : x.runs], ["last run", last ? runName(last) + " (" + statusWord(last) + ")" : ""], ["updated", x.updated ? fmtAgo(x.updated, now()) : ""],
        ["last hour", windowLine(x.tokens_1h)], ["last 24 hours", windowLine(x.tokens_24h)], ["last 7 days", windowLine(x.tokens_7d)],
        ["in the Terminal", x.panes && x.panes.total ? fmtTokens(x.panes.total) + " tokens, " + fmtTokens(x.panes_7d ? x.panes_7d.total : 0) + " in the last 7 days" : ""], ...tokenPairs(x.tokens)])];
      for (const a of x.alerts || []) out.push(el("p", "pl-warn", B.ALERT_CHIP[a.kind] + ": " + a.text), el("p", "pl-mu", B.ALERT_ADVICE[a.kind]));
      if (x.audit) for (const l of B.auditLines(x.audit)) out.push(el("p", "pl-mu", typeof l === "string" ? l : [].concat(l).join(": ")));
      const mode = x.listable === true && x.term_key ? "delete" : x.listable === false ? "forget" : null;
      if (mode === "forget") out.push(el("p", "pl-mu", x.unlisted === "home" ? "This is the home folder, not a repository." : "Its folder is missing."));
      if (mode && env.repoDialog && !(S.n && S.n.me && !S.n.me.admin)) out.push(button("pl-btn", mode === "delete" ? "Delete " + x.project + "…" : "Remove from list…", "rx:" + mode + ":" + repoKey(x), (b) => dialog(x, mode, b)));
      return attr(el("div", "pl-in", ...out), { "data-k": "in:" + repoKey(x) });
    }
    /** The old Repositories page's own dialog (board_repo_dialog.js): it asks, with the Terminal login, before anything moves. */
    function dialog(x, mode, opener) {
      const me = S;
      if (me.asking) return;
      me.asking = true;
      Promise.resolve(env.repoDialog.open({ doc, host: doc.body, cls: "rdlg", mode, repo: { name: x.project, path: x.repo, key: x.term_key }, api: env.repoDialog.makeApi(env.fetch), opener,
        beforeShow: () => { if (me.dlg) me.dlg.done(); }, onShow: (d) => { if (S === me) me.dlg = d; else d.done(); }, onClose: () => { me.dlg = null; }, onDone: () => { if (me.feed) me.feed.poll(); tick(); } }))
        .catch(() => {}).then(() => { me.asking = false; });
    }
    function repoTable(n, q) {
      const every = n.repos.concat(n.usage.others || []), use = n.usage;
      const all = every.filter((x) => B.matchText([x.project, x.repo].concat((x.active_plans || []).map((p) => p.title)), q));
      const asks = new Map();                                             // repository -> its open Eureka questions
      for (const r of (doc_(EUREKA) || { reqs: [] }).reqs) if (!CLOSED_REQ.includes(r.state)) asks.set(r.project, (asks.get(r.project) || 0) + 1);
      const out = [el("div", "pl-ph", el("h2", "", "Repositories"), el("span", "pl-mu", [q ? all.length + " of " + every.length : n.repos.length, use.total_7d ? fmtTokens(use.total_7d.total) + " tokens in 7 days" : "", use.total_1h ? fmtTokens(use.total_1h.total) + " in the last hour" : ""].filter(Boolean).join(" · ")))];
      if (use.api && (use.api.on || use.api.today_jobs)) out.push(el("p", "pl-mu", "API billing " + (use.api.on ? "on" : "off") + ", today " + count(use.api.today_jobs, "job") + ", $" + use.api.today_usd.toFixed(2) + " of $" + use.api.limit + (use.api.on ? ", " + use.api.share + " % of new tasks" : "") + (use.api.rest ? ". " + use.api.rest : "")));
      const spent = (t) => (t ? t.total : 0);
      for (const p of use.people || []) if (spent(p.total_7d)) out.push(el("p", "pl-mu", p.person + ": " + fmtTokens(spent(p.total_7d)) + " tokens in 7 days (" + p.repos.filter((r) => spent(r.total_7d)).map((r) => r.name + " " + fmtTokens(r.total_7d.total)).join(", ") + ")"));
      const [rows, more] = cut("repos", all, 12);
      rows.forEach((x, i) => {
        const key = "r:" + x.project + ":" + (x.term_key || x.repo || i);
        const chips = (x.alerts || []).map((a) => tip(el("span", "pl-chip", B.ALERT_CHIP[a.kind]), a.text));
        if (x.listable === false) chips.push(el("span", "pl-chip", x.unlisted === "home" ? "home folder, not a repository" : "folder missing"));
        const eu = asks.get(x.project) || 0;
        out.push(attr(el("div", "pl-rrow", el("span", "pl-name", link(routeHash({ view: "repo", project: x.project, tab: "runs" }), "", x.project), ...chips, x.needs ? el("span", "pl-chip need", x.needs + (x.needs === 1 ? " needs you" : " need you")) : null,
          el("small", "", [x.running ? x.running + " running" : "idle", x.runs ? count(x.runs, "run") : "", x.tokens_7d ? fmtTokens(x.tokens_7d.total) + " tokens in 7 days" : "", eu ? "Eureka: " + count(eu, "open question") : ""].filter(Boolean).join(" · "))),
        x.activity ? spark(x) : el("span"), fold("pl-fold", "facts", key)), { "data-k": "row:" + repoKey(x) }));
        if (S.open.has(key)) out.push(repoFacts(x));
      });
      if (!all.length) out.push(none(every.length ? "No repository matches." : "No repositories yet."));
      return out.concat(more);
    }
    function repoPart(project, n) {
      const mine = n.repos.concat(n.usage.others || []).filter((x) => x.project === project);
      return [el("div", "pl-ph", el("h2", "", "Repository"))].concat(mine.length ? mine.map(repoFacts) : none("No facts about this repository."));
    }
    function eurekaPart(project, d) {
      const { goals, reqs, ideas } = B.eurekaFor(project, d), out = [el("div", "pl-ph", el("h2", "", "Eureka"), link(routeHash({ view: "eureka", eureka: project }), "", "its page"))];
      const row = (id, text, state, more, t) => tip(el("div", "pl-eu", mono(id, "pl-mu"), el("div", "", text, more), el("span", "pl-mu", state)), t);
      for (const g of goals) out.push(row(g.id, g.title, words(g.state), g.exit ? el("small", "", "ends with " + g.exit) : null));
      for (const q of reqs) {
        out.push(row((q.plan ? q.plan + ": " : "") + q.id, q.title || q.question || q.kind, q.sleep ? B.sleepLabel(q.sleep) : words(q.state),
          el("small", "", ...[[q.kind, q.verdict ? words(q.verdict) : "", B.budgetText(q), q.needs_ack ? "needs ack" : ""].filter(Boolean).join(" · "), ...q.waiting_tasks.map((id) => link(routeHash({ view: "run", project, id }), "", " waiting: " + id))]), q.sleep ? q.sleep.text : q.question));
      }
      const gone = ideas.filter((i) => i.state === "dropped");
      for (const i of ideas) if (i.state !== "dropped" || S.open.has("ideas")) out.push(row(i.id, i.text, words(i.state), i.req ? el("small", "", i.req) : null));
      if (gone.length) out.push(fold("pl-fold", count(gone.length, "dropped idea"), "ideas"));
      if (out.length === 1) out.push(none("No goals, questions or ideas."));
      return out;
    }
    function runTable(v, n, q) {
      const side = v.project ? "all" : "noplan", f = Object.assign({ side, status: "", kind: "", plan: "" }, S.filter);
      const set = (k) => (x) => { S.more.delete("runs"); refilter(Object.assign({ side }, S.filter, { [k]: x })); };        // the filters of now: a control outlives a refresh
      const base = v.project ? n.runs.filter((r) => r.project === v.project) : n.runs;
      const projects = v.project ? [v.project] : [...new Set(n.runs.map((r) => r.project))];
      const seen = new Set();
      for (const p of projects) for (const r of B.repoRuns(n.runs, n.needs, Object.assign(parse("#/"), { view: "repo", project: p }, f, { q }), n.handling)) seen.add(r.id);
      const list = n.runs.filter((r) => seen.has(r.id));
      const select = (label, key, options) => {
        const s = attr(el("select", "pl-select"), { "aria-label": label, "data-k": "s:" + key });
        for (const [val, text] of options) { const o = el("option", "", text); o.setAttribute("value", val); s.append(o); }
        s.value = f[key];
        s.addEventListener("change", () => set(key)(s.value));
        return s;
      };
      const c = B.sideCounts(n.runs, n.needs, v.project, n.handling);
      const plans = v.project ? B.plansOf(base, v.project, n.repos) : base.filter((r) => r.kind === "plan");
      const out = [el("div", "pl-ph", el("h2", "", (SIDE.find((s) => s[0] === f.side) || SIDE[0])[1]), el("span", "pl-mu", count(list.length, "run")), el("span", "pl-gap"),
        select("Which runs", "side", SIDE.map(([k, name]) => [k, name + " (" + c[k] + ")"])), select("Status", "status", [["", "Any status"]].concat([...new Set(base.map((r) => r.status))].sort().map((s) => [s, statusWord({ status: s })]))),
        select("Kind", "kind", [["", "Any kind"]].concat(B.KINDS.map((k) => [k, k]))), select("Plan", "plan", [["", "Any plan"], ["none", "no plan"]].concat(plans.map((p) => [p.id, runName(p, !v.project)]))))];
      const [rows, more] = cut("runs", list, ROWS), needs = B.needsByRun(n.needs), hand = new Map();
      for (const h of n.handling) hand.set(h.run, (hand.get(h.run) || []).concat(h.kind));
      for (const r of rows) {
        const plan = S.byId.get(planOf(r)), k = needs.get(r.id) || 0;
        const a = tip(link(runRoute(r), "pl-rnrow"), r.id);
        a.append(deco("pl-dot pl-i-" + B.runIcon(r).slice(2)), el("span", "pl-name", el("span", "", runName(r, !v.project)), k ? el("span", "pl-chip need", k + (k === 1 ? " needs you" : " need you")) : hand.has(r.id) ? el("span", "pl-chip", B.handlingChip(hand.get(r.id))) : null,
          el("small", "", [r.kind, plan ? "in " + runName(plan) : "", B.progressText(r, r.kind === "plan" ? "steps" : "criteria"), r.queued_reason ? "queued: " + r.queued_reason : "", r.labels.join(", "), r.req ? "Eureka " + r.req : ""].filter(Boolean).join(" · ")), r.model ? tip(el("small", "", r.model), r.modelWhy) : null),
        el("span", "", statusWord(r)), el("span", "pl-num", mono(liveDur(r.duration_s, r.open) || "–")), el("span", "pl-num", el("em", "", "tokens "), mono(usedBy(r))), el("span", "pl-num", mono(fmtWhen(r.created, now()))));
        out.push(a);
      }
      if (!list.length) out.push(none(base.length ? "No run matches." : "No runs yet."));
      return out.concat(more);
    }

    // ---- mount
    function on(target, type, fn) { target.addEventListener(type, fn); S.off.push(() => target.removeEventListener(type, fn)); }
    function mount(host, feed) {
      unmount();
      S = Object.assign(fresh(host, feed), last);
      if (S.feed) take(S);
      on(win, "hashchange", soon);
      on(win, "popstate", soon);
      on(win, "click", soon);                       // the shell follows links with pushState, which tells nobody
      on(doc, "visibilitychange", () => { if (!doc.hidden) tick(); else if (S.timer !== null) { env.clearTimeout(S.timer); S.timer = null; } });
      on(doc, "keydown", (e) => { if (S.dlg) S.dlg.key(e); });
      follow();
      render();
      tick();
    }
    function unmount() {
      if (!S) return;
      if (S.timer !== null) env.clearTimeout(S.timer);
      if (S.lateT !== null) env.clearTimeout(S.lateT);
      last = {};
      for (const k of STAYS) last[k] = S[k];
      if (S.dlg) S.dlg.done();
      for (const f of S.off) f();
      S.host.replaceChildren();
      const slot = headSlot();
      if (slot) slot.replaceChildren();
      S = null;
    }
    return { mount, unmount, changed, search };
  }

  if (node) { module.exports = { create, worked, clock, stateWord, stages, saying, firstTask }; return; }
  let page = null;
  window.PlansPage = {
    mount(el, feed) {
      if (!page) {
        page = create({ document, window, fetch: window.ccbTransport.request, setTimeout: window.setTimeout.bind(window), clearTimeout: window.clearTimeout.bind(window), repoDialog: window.ccbRepoDialog || null,
          copy: (t) => (window.navigator.clipboard ? window.navigator.clipboard.writeText(t) : Promise.reject(new Error("no clipboard"))) });
      }
      page.mount(el, feed);
    },
    unmount() { if (page) page.unmount(); },
    changed() { if (page) page.changed(); },
    search() { return !!page && page.search(); },
  };
})();

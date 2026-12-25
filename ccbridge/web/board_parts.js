/* ccbridge run board, pieces every page shares (rows, boxes, chips, pager, breadcrumb) and the top bar.
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { runIcon, statusWord, runName, planOf, liveDur, fmtWhen, fmtTokens, ALERT_CHIP, progressText, shortHome,
    tasksOfPlan, needsByRun, needSentence, handlingSentence, handlingChip, isCliHint, pageOf, pagerItems, tabTitle,
    routeHash, runRoute, fmtAgo, isRunning, liveText } = B;

  B.parts.push(function (A) {
    const { doc, now, S, $, el, add, anchor, icon, keyed, onClick, morphKids, setClass, navigate } = A;

    // ---- shared pieces
    /** A compact token total as a button: a click (or Enter / Space) opens the token details dialog of `src`
     *  ({kind: "repo"|"run", key}). Inside a row link: the click is the button's own (no navigation). */
    function dlgButton(cls, text, src, k) {
      const b = keyed(el("button", cls, text), k);
      b.setAttribute("type", "button");
      b.setAttribute("aria-haspopup", "dialog");
      b.setAttribute("aria-expanded", S.dlg && S.dlg.btn === k ? "true" : "false");
      return onClick(b, (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); A.openDlg(src, k); });
    }
    function tokSpan(t, cls, suffix, src, k) { return dlgButton("tokb " + cls, fmtTokens(t.total) + suffix, src, k); }
    function alertChip(a, project) {
      return dlgButton("tokb chip warn", ALERT_CHIP[a.kind], { kind: "repo", key: project }, "al:" + project + ":" + a.kind);
    }
    /** The link to a task's trace in Langfuse, in a tab of its own; null while there is nothing behind it. */
    function traceLink(r, cls) {
      if (!r || !r.trace) return null;
      const a = keyed(anchor(r.trace, cls, "Trace in Langfuse"), "trace:" + r.id);
      a.setAttribute("target", "_blank");
      a.setAttribute("rel", "noopener noreferrer");
      return a;
    }
    function needBadge(n) { return n > 0 ? el("span", "need", n + (n === 1 ? " needs you" : " need you")) : null; }
    function labelsOf(r) {
      const box = el("div", "lbls");
      for (const l of r.labels) box.append(el("span", "lbl", l));
      if (r.req) {
        const e = el("span", "lbl", "Eureka");
        e.setAttribute("title", "Eureka task of " + r.req);
        box.append(e);
      }
      return box;
    }
    function meta(r) {
      const m = el("div", "meta");
      add(m, el("span", "when", fmtWhen(r.created, now())), el("span", "dur", liveDur(r.duration_s, r.open)));
      // a running job's tokens count at its end; until then its live figure (metrics on), else "-"; its trace: the dialog
      const run = { kind: "run", key: r.id };
      if (isRunning(r) && r.kind !== "plan" && !r.live) m.append(dlgButton("tokb tok", "-", run, "tk:run:" + r.id));
      else if (r.tokens && r.tokens.sessions > 0) m.append(tokSpan(r.tokens, "tok", "", run, "tk:run:" + r.id));
      if (r.live) m.append(dlgButton("tokb tok", liveText(r.live), run, "tk:live:" + r.id));
      return m;
    }
    function runSub(r) {
      const sub = el("div", "sub");
      const parts = [];
      const plan = planOf(r) ? S.byId.get(planOf(r)) : null;
      if (r.kind === "plan") {
        sub.append(el("span", null, ["Plan", progressText(r, "steps"), tasksOfPlan(S.runs, r).length + " tasks",
          r.owner ? "owner " + r.owner : ""].filter(Boolean).join(" · ")));
        if (r.next) {
          const n = el("span", "next", " · next: " + clip(r.next, NEXT_CLIP));
          n.setAttribute("title", r.next);
          sub.append(n);
        }
        return sub;
      }
      const word = r.kind === "review" ? "Review" : "Task";
      if (plan) {
        add(sub, el("span", null, word + " in "), idTip(el("b", null, runName(plan)), plan));
        parts.push("");
      } else sub.append(el("span", null, word));
      const prog = progressText(r, "problems");
      if (prog) parts.push(prog);
      if (r.queued_reason) parts.push("queued: " + r.queued_reason);
      const rest = parts.filter(Boolean).join(" · ");
      if (rest) sub.append(el("span", null, " · " + rest));
      return sub;
    }
    /** run id -> the kinds of Claude's open items on it */
    function handlingByRun() {
      const m = new Map();
      for (const n of S.handling) m.set(n.run, (m.get(n.run) || []).concat(n.kind));
      return m;
    }
    const NEXT_CLIP = 120;
    /** `s` cut to `n` characters, "…" when cut. */
    function clip(s, n) { return s.length > n ? s.slice(0, n - 1) + "…" : s; }
    /** The "orphan" badge of an orphaned plan (`orch_owner.orphans`) with the adopt hint as text: adopting is an
     *  orchestrator's act, so no button. */
    function orphanChip(r) {
      if (!r.orphan) return null;
      const c = el("span", "chip orphan", "orphan");
      c.setAttribute("title", adoptHint(r));
      return c;
    }
    function adoptHint(r) { return "ccbridge plan adopt " + r.id + ' --why "..."'; }
    /** `e` with the run's full id as its hover text (the short name is what the page shows). */
    function idTip(e, r) { if (r && r.id) e.setAttribute("title", r.id); return e; }
    function runRow(r, nb, hb, mixed) {
      const a = anchor(runRoute(r), "row");
      const mid = el("div", "mid");
      const hk = (hb && hb.get(r.id)) || [];
      const chip = !nb.get(r.id) && hk.length ? el("span", "chip", handlingChip(hk)) : null;
      const wait = r.status === "waiting_req" ? el("span", "chip wait", statusWord(r)) : null;
      const tt = add(el("div", "tt"), idTip(el("span", "tx", runName(r, mixed)), r), needBadge(nb.get(r.id) || 0), wait, chip, orphanChip(r));
      add(mid, tt, runSub(r));
      add(a, icon(runIcon(r)), mid, labelsOf(r), meta(r));
      return a;
    }
    function box(title, extra, ico) {
      const b = el("div", "box");
      const h = el("div", "bh");
      if (ico) h.append(icon(ico));
      if (title) h.append(el("b", null, title));
      if (extra) { h.append(el("span", "sp")); for (const x of extra) if (x) h.append(x); }
      b.append(h);
      return b;
    }
    function empty(text) { return el("div", "empty", text); }
    function sideLink(href, text, n, on, ico) {
      const a = anchor(href, on ? "on" : "");
      if (on) a.setAttribute("aria-current", "page");
      add(a, ico ? icon(ico) : null, el("span", "t", text), el("span", "n", n === null || n === undefined ? "" : String(n)));
      return a;
    }
    function titleRow(ico, text, muted) {
      const t = el("div", "title");
      add(t, ico ? icon(ico) : null, add(el("h1", null, text), muted ? el("span", "mu", " " + muted) : null));
      return t;
    }
    function needsLine(n) {
      const r = S.byId.get(n.run);
      const a = anchor(r ? runRoute(r, n.node) : routeHash({ view: "run", project: n.project, id: n.run, p: n.node }), "row nrow");
      if (n.text) a.setAttribute("title", n.text);
      const mid = el("div", "mid");
      const sub = [n.project];
      if (n.text && !isCliHint(n.text)) sub.push(n.text);
      add(mid, el("div", "tt", needSentence(n, "", r || null)), el("div", "sub", sub.join(" · ")));
      add(a, icon("i-need"), mid);
      return a;
    }
    /** One item of Claude's queue: neutral, a plain sentence and the run's title; a click opens the run. */
    function handlingLine(n) {
      const r = S.byId.get(n.run);
      const a = anchor(r ? runRoute(r, n.node) : routeHash({ view: "run", project: n.project, id: n.run, p: n.node }), "row hrow");
      if (n.text) a.setAttribute("title", n.text);
      add(a, icon("i-todo"), add(el("div", "mid"), el("div", "tt", handlingSentence(n, r || null)),
        el("div", "sub", [r ? runName(r) : n.run, n.project].join(" · "))));
      return a;
    }
    /** `‹ Previous 1 2 3 … 9 Next ›` under a paged list; null for a single page. */
    function pager(r, pg) {
      if (pg.pages <= 1) return null;
      const nav = el("nav", "pager");
      nav.setAttribute("aria-label", "pages");
      const btn = (k, text, page, cls) => {
        const b = keyed(el("button", cls || "pg", text), "pg:" + k);
        b.setAttribute("type", "button");
        if (page === null) b.setAttribute("disabled", "");
        else onClick(b, () => navigate(Object.assign({}, r, { page: page, p: null }), true));
        return b;
      };
      nav.append(btn("prev", "‹ Previous", pg.page > 1 ? pg.page - 1 : null, "pg pn"));
      let gaps = 0;
      for (const it of pagerItems(pg.page, pg.pages)) {
        if (it === "…") { nav.append(keyed(el("span", "gap", "…"), "gap" + (gaps++))); continue; }
        const b = btn(String(it), String(it), it, it === pg.page ? "pg on" : "pg");
        if (it === pg.page) b.setAttribute("aria-current", "page");
        nav.append(b);
      }
      nav.append(btn("next", "Next ›", pg.page < pg.pages ? pg.page + 1 : null, "pg pn"));
      return nav;
    }
    /** A box of run rows, one page of them, the pager under it. */
    function runList(b, list, r, emptyText) {
      const pg = pageOf(list, r.page);
      const nbr = needsByRun(S.needs);
      const hbr = handlingByRun();
      for (const x of pg.rows) b.append(runRow(x, nbr, hbr));
      if (!list.length) b.append(empty(emptyText));
      const frag = el("div", "listw");
      add(frag, b, pager(r, pg));
      return frag;
    }
    /** The main column's tab bar (plan / task pages). */
    function tabBar(items) {
      const nav = el("nav", "subnav");
      for (const [href, label, on, n] of items) {
        const a = anchor(href, on ? "on" : "");
        if (on) a.setAttribute("aria-current", "page");
        add(a, el("span", null, label), n !== null && n !== undefined && n !== "" ? el("span", "c", String(n)) : null);
        nav.append(a);
      }
      return nav;
    }
    /** `repo / plan / task` above a plan or task page's title. */
    function breadcrumb(project, plan, run) {
      const bc = el("nav", "bc");
      bc.setAttribute("aria-label", "breadcrumb");
      bc.append(anchor(routeHash({ view: "repo", project }), null, project));
      if (plan) add(bc, el("span", "s", "/"), idTip(run ? anchor(runRoute(plan), null, runName(plan)) : el("span", "here", runName(plan)), plan));
      if (run) add(bc, el("span", "s", "/"), idTip(el("span", "here", runName(run)), run));
      return bc;
    }

    // ---- top bar
    /** A repo with runs, or one only the Token usage box knows (usage, no runs). */
    function usageRepo(project) { return S.repos.concat(S.usage.others || []).find((y) => y.project === project) || null; }
    /** Pages that read nothing of runs.json but the counts above them. */
    const OWN = ["home", "eureka", "map", "machine"];
    /** The rail: one link per page, in this order; a repo's, plan's and task's pages belong to Plans. */
    const RAIL = [["home", "Home"], ["plans", "Plans"], ["terminal", "Terminal"], ["eureka", "Eureka"], ["map", "Map"], ["machine", "Machine"]];
    function railOf(view) { return RAIL.some((x) => x[0] === view) ? view : "plans"; }
    function renderRail(r) {
      const on = railOf(r.view);
      const nav = el("div");
      // a count beside a label: what needs Ve on Plans, the panes that wait for him on Terminal, live Eurekas on Eureka
      const counts = { plans: S.needs.length, terminal: S.termWaiting > 0 ? S.termWaiting : 0, eureka: S.eurekaLive };
      const words = { plans: "need you", terminal: "wait for you", eureka: "run" };
      const to = { terminal: { view: "terminal", term: S.lastTerm }, eureka: { view: "eureka", eureka: on === "eureka" ? r.eureka : S.lastEureka } };
      for (const [view, label] of RAIL) {
        const a = anchor(routeHash(to[view] || { view }), "rl" + (view === on ? " on" : ""));
        const n = counts[view];
        add(a, add(el("span", "ri ri-" + view)), el("span", null, label), n > 0 ? el("span", "c" + (view === "eureka" ? "" : " need"), String(n)) : null);
        a.childNodes[0].setAttribute("aria-hidden", "true");
        if (n > 0) a.setAttribute("title", n + " " + words[view]);
        if (view === on) a.setAttribute("aria-current", "page");
        nav.append(keyed(a, "tab:" + view));
      }
      morphKids($("nav"), nav);
    }
    function renderTop() {
      const r = S.route;
      const run = r.id ? S.byId.get(r.id) : null;
      const project = run ? run.project : r.project;
      const crumb = el("div");
      if (project) {
        const repo = usageRepo(project);
        const path = repo ? repo.repo : (run ? run.repo : "");
        add(crumb, anchor("#/plans", "s", "Plans"), el("span", "s", "/"), icon("i-repo"),
          anchor(routeHash({ view: "repo", project }), "o b", project), path ? el("span", "pill", shortHome(path)) : null);
      } else {
        add(crumb, el("span", "o b", r.view === "home" ? S.homeName || "ccbridge" : RAIL.find((x) => x[0] === railOf(r.view))[1]),
          r.view === "home" && S.homeSum ? el("span", "s csum", S.homeSum) : null);
      }
      morphKids($("crumb"), crumb);
      renderRail(r);
      const f = $("filter");
      setClass(f, r.view === "home" || ((r.view === "plans" || r.view === "repo") && !A.ownPage(r.view)) ? "filter" : "filter hidden");
      const ph = r.view === "home" ? "Find a plan, task or repository  (Ctrl K)" : "Filter  ( / )";
      if (f.getAttribute("placeholder") !== ph) { f.setAttribute("placeholder", ph); f.setAttribute("aria-label", r.view === "home" ? "Find a plan, task or repository" : "filter"); }
      const t = tabTitle(S.needs, S.termWaiting, S.termQuiet);
      if (doc.title !== t) doc.title = t;
    }

    // ---- what the view on the screen is made from
    /** The runs a repo's pages can show: its own, every task of its plans, the plans any of these belong to. */
    function runsAround(projects) {
      const own = S.runs.filter((r) => projects.includes(r.project));
      const out = new Set(own);
      const plans = new Set();
      for (const r of own) {
        if (r.kind !== "plan") continue;
        plans.add(r.id);
        for (const id of Object.values(r.links)) if (S.byId.has(id)) out.add(S.byId.get(id));
      }
      for (const r of S.runs) if (plans.has(planOf(r))) out.add(r);
      for (const r of Array.from(out)) {
        const plan = S.byId.get(planOf(r));
        if (plan) out.add(plan);
      }
      return out;
    }
    /** Everything from runs.json and the clock that a render of this view reads, as a list to compare item by item with
     *  the one of the last render (`normalizeRuns` hands out the same object for what did not change). A view that reads
     *  more must list it here, else it goes stale (tests: delta_page). A view not told apart here lists whole lists:
     *  rather a render too many. What else a render shows (graph.json, eureka.json, clicks) sets S.dirty itself. */
    function shownNow() {
      const r = S.route;
      const t = now();
      const run = r.id ? S.byId.get(r.id) : null;
      const projects = [r.project, run ? run.project : null].filter(Boolean);
      const out = [S.loaded, S.repos.length, S.needs.length, S.termWaiting, S.termQuiet, new Date(t).toDateString(),
        ...projects.map((p) => (usageRepo(p) || {}).repo),
        ...(r.view === "plans" ? S.repos : run ? [run] : []).map((x) => fmtAgo(x.updated, t))];
      if (OWN.includes(r.view) && !S.dlg) return out;   // no runs.json read (own polls)
      const items = S.needs.concat(S.handling);
      if (r.view === "plans" && !S.dlg) {
        out.push(S.repos, S.needs, S.handling, S.slots, S.usage.others, S.usage.total_7d, S.usage.total_1h, S.usage.api);
        for (const x of S.repos) if (x.last_run) out.push(S.byId.get(x.last_run.id));
        for (const n of items) out.push(S.byId.get(n.run));
        for (const x of S.runs) if (x.open && (isRunning(x) || x.status === "queued")) out.push(x);
        return out;
      }
      if ((r.view === "repo" || r.view === "run" || r.view === "plan") && !S.dlg) {
        const runs = runsAround(projects);
        if (run) runs.add(run);
        const ids = new Set(Array.from(runs, (x) => x.id));
        out.push(...runs, "items");
        for (const x of runs) if (x.kind === "plan") out.push(x.owner, x.next, x.orphan);   // plan rows and page
        for (const n of items) if (projects.includes(n.project) || ids.has(n.run)) out.push(n, S.byId.get(n.run));
        return out;
      }
      out.push(S.runs, S.repos, S.needs, S.handling, S.slots, S.usage.others, S.usage.total_7d, S.usage.total_1h, S.usage.api);
      return out;
    }

    Object.assign(A, { shownNow, idTip, orphanChip, adoptHint, tokSpan, traceLink, alertChip, needBadge, handlingByRun, runRow, box, empty, sideLink, titleRow,
      needsLine, handlingLine, pager, runList, tabBar, breadcrumb, usageRepo, renderTop });
  });
})();

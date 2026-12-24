/* ccbridge run board, the home page (repositories, token usage box) and the repo page (left column, Eureka panel, runs).
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const RD = typeof module !== "undefined" && module.exports ? require("./board_repo_dialog.js") : window.ccbRepoDialog;
  const { open: dialogOpen, makeApi: makeRepoApi } = RD;       // read at load: the page does not come up without the script
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { HOME_ROWS, KINDS, hasOwn, runIcon, words, statusWord, runName, isRunning, planOf, liveDur, fmtAgo,
    fmtTokens, ALERT_CHIP, usageRows, sparkLevels, eurekaFor, budgetText, eurekaCount, tasksOfPlan, matchText,
    repoRuns, sideCounts, pageOf, routeHash, runRoute, plansOf } = B;

  B.parts.push(function (A) {
    const { env } = A;
    const { doc, now, S, $, el, add, anchor, icon, keyed, listen, onClick, navigate, toggle, tokSpan, alertChip, needBadge,
      box, empty, sideLink, titleRow, needsLine, handlingLine, pager, runList, usageRepo, pollSoon, reuse } = A;

    // ---- #/ home
    function sparkOf(x) {
      const spark = el("div", "spark");
      spark.setAttribute("title", "runs per day, last 14 days");
      for (const lv of sparkLevels(x.activity)) spark.append(el("i", "h" + lv));
      return spark;
    }
    /** The row's one control: a trash can for a repo whose folder is listed (the Terminal tab's delete dialog), else a
     *  mark ("folder missing" / "home folder, not a repo") and "Remove from list…". It opens the shared dialog
     *  (board_repo_dialog.js): the Terminal login cookie + X-CCB-Token, no pane, the Terminal tab never opened. */
    function repoControl(x) {
      if (x.listable === true && x.term_key) {
        const b = keyed(el("button", "rdel"), "rdel:" + rowKey(x));
        b.setAttribute("type", "button");
        b.setAttribute("aria-label", "Delete " + x.project + "\u2026");
        b.setAttribute("title", "Delete " + x.project + "\u2026");
        const can = el("span", "tcan");
        can.setAttribute("aria-hidden", "true");
        b.append(can);
        return onClick(b, () => openRepoDialog(x, "delete", b));
      }
      if (x.listable !== false) return null;
      const mark = el("span", "chip warn rmark", x.unlisted === "home" ? "home folder, not a repo" : "folder missing");
      const b = keyed(el("button", "tb rrm", "Remove from list\u2026"), "rrm:" + x.project);
      b.setAttribute("type", "button");
      onClick(b, () => openRepoDialog(x, "forget", b));
      return [mark, b];
    }
    let rapi = null;
    async function openRepoDialog(x, mode, opener) {
      if (S.rbusy) return;
      S.rbusy = true;
      if (!rapi) rapi = makeRepoApi(env.fetch);
      try {
        await dialogOpen({ doc, host: doc.body, cls: "rdlg", mode, repo: { name: x.project, path: x.repo, key: x.term_key }, api: rapi, opener,
          beforeShow: () => { if (S.rdlg) S.rdlg.done(); },
          onShow: (d) => { S.rdlg = d; },
          onClose: (d) => { if (S.rdlg === d) S.rdlg = null; },
          onDone: () => { pollSoon(); } });                  // the row leaves with the next runs.json (its history moved)
      } finally { S.rbusy = false; }
    }
    /** A home row's key: its project; a row without runs (a registered repo, a project's other folder: it may share
     *  its project's name, `webruns.listed_repos`) adds its Terminal key. */
    function rowKey(x) { return x.runs ? x.project : x.project + "@" + (x.term_key || ""); }
    function repoRow(x, t) {
      const row = keyed(el("div", "repo"), "repo:" + rowKey(x));
      const left = el("div");
      const h3 = add(el("h3"), anchor(routeHash({ view: "repo", project: x.project }), null, x.project), needBadge(x.needs));
      for (const k of Object.keys(ALERT_CHIP)) {         // one chip per kind; its dialog lists every alert in full
        const a = x.alerts.find((y) => y.kind === k);
        if (a) h3.append(alertChip(a, x.project));
      }
      const ctl = repoControl(x);
      if (ctl) add(h3, ...[].concat(ctl));
      left.append(h3);
      const plan = x.active_plans[0];
      let line = "";
      if (plan) line = "Plan in progress: " + runName(S.byId.get(plan.id) || plan) + (plan.total !== null ? " · " + (plan.done || 0) + " of " + plan.total + " steps" : "");
      else if (x.last_run) line = "Last run: " + runName(S.byId.get(x.last_run.id) || x.last_run) + " (" + statusWord(S.byId.get(x.last_run.id) || x.last_run) + ")";
      left.append(el("p", null, line));
      const m = el("div", "m");
      const eu = eurekaCount(x.project, S.eureka);
      add(m, x.running ? add(el("span"), icon("i-run"), el("span", null, " " + x.running + " running")) : el("span", null, "idle"),
        el("span", null, x.runs + (x.runs === 1 ? " run" : " runs")),
        x.tokens ? tokSpan(x.tokens, "tok", " tokens", { kind: "repo", key: x.project }, "tk:repo:" + x.project) : null, el("span", null, "updated " + fmtAgo(x.updated, t)),
        eu ? el("span", "eucount", eu) : null);
      left.append(m);
      add(row, left, sparkOf(x));
      return row;
    }
    /** Home's right column: alerts first (one line each, to the repo), then the top 6 repos by 7-day tokens. */
    function usageBox() {
      const tot = S.usage.total_7d ? S.usage.total_7d.total
        : S.repos.reduce((a, x) => a + (x.tokens_7d ? x.tokens_7d.total : 0), 0);
      const hour = S.usage.total_1h;                  // what is being spent now (absent from an older server)
      const b = box("Token usage", [el("span", "small", "Last 7 days · " + fmtTokens(tot)
        + (hour ? " · last hour " + fmtTokens(hour.total) : ""))]);
      const api = S.usage.api;                        // API billing (`ccbridge config api_billing`): today's API jobs and spend
      if (api && (api.on || api.today_jobs)) b.append(el("div", "small", "API billing " + (api.on ? "on" : "off") + " · today "
        + api.today_jobs + " job(s) · $" + api.today_usd.toFixed(2)));
      b.className = "box mt usage";
      const all = S.repos.concat(S.usage.others || []);
      for (const x of all) {
        x.alerts.forEach((a, i) => {                    // a repo may carry two burn alerts (tokens in the burn window and job context)
          const l = keyed(anchor(routeHash({ view: "repo", project: x.project }), "ualert"), "ua:" + x.project + ":" + i);
          add(l, el("b", null, x.project), el("span", null, " " + ALERT_CHIP[a.kind] + ": " + a.text));
          b.append(l);
        });
      }
      const rows = usageRows(all, 6);
      for (const r of rows) {
        const x = usageRepo(r.project);
        const line = keyed(anchor(routeHash({ view: "repo", project: r.project }), "urow"), "ur:" + r.project);
        const bar = add(el("span", "ubar"), el("i", "w" + r.level));
        add(line, el("span", "un", r.project), bar, tokSpan(x.tokens_7d, "uv", "", { kind: "repo", key: r.project }, "tk:u7:" + r.project));
        b.append(line);
      }
      if (!rows.length) b.append(empty("No sessions in the last 7 days."));
      return b;
    }
    function renderPlans(page) {
      page.className = "dash";
      const main = add(el("main"), titleRow(null, "Repositories"));
      const q = S.route.q;
      const repos = S.repos.filter((x) => matchText([x.project, x.repo].concat(x.active_plans.map((p) => p.title)), q));
      if (!S.loaded) main.append(empty("Loading…"));
      else if (!repos.length) main.append(empty(S.repos.length ? "No repository matches the filter." : "No runs yet."));
      const pg = pageOf(repos, S.route.page, HOME_ROWS);   // one list, API order, 8 per page
      // a changed poll builds only the parts whose inputs changed (`reuse`); the button that opened a dialog shows it
      const btn = S.dlg ? S.dlg.btn : null;
      const t = now();
      for (const x of pg.rows) {
        const last = x.last_run ? S.byId.get(x.last_run.id) : null;
        main.append(reuse("home:repo:" + rowKey(x), [x, last, eurekaCount(x.project, S.eureka), fmtAgo(x.updated, t), btn],
          () => repoRow(x, t)));
      }
      const nav = pager(S.route, pg);
      if (nav) main.append(keyed(nav, "home-pager"));
      const aside = el("aside");
      const nb = box("Needs you", [el("span", "need", String(S.needs.length))], "i-need");
      const seen = new Map();                          // two items with one key: the second gets its own
      const itemKey = (pre, n) => {
        const k = pre + [n.run, n.kind, n.node, n.who].join("|");
        const i = seen.get(k) || 0;
        seen.set(k, i + 1);
        return k + "#" + i;
      };
      for (const n of S.needs) nb.append(reuse(itemKey("home:need:", n), [n, S.byId.get(n.run)], () => needsLine(n)));
      if (!S.needs.length) nb.append(empty("Nothing needs your decision."));
      const hb = box("Claude is handling (" + S.handling.length + ")", null, null);
      hb.className = "box mt quiet";
      for (const n of S.handling) hb.append(reuse(itemKey("home:hand:", n), [n, S.byId.get(n.run)], () => handlingLine(n)));
      if (!S.handling.length) hb.append(empty("Nothing waits on Claude."));
      const live = S.runs.filter((r) => r.open && (isRunning(r) || r.status === "queued"))   // not a job that ended
        .sort((a, b) => (isRunning(b) ? 1 : 0) - (isRunning(a) ? 1 : 0));
      const sl = S.slots.max !== null ? (S.slots.running || 0) + " of " + S.slots.max + " slots" : "";
      const rb = box("Running now", [el("span", "small", sl)]);
      rb.className = "box mt";
      for (const r of live) {
        rb.append(reuse("home:live:" + r.id, [r], () => {
          const a = anchor(runRoute(r), "row lrow");
          return add(a, icon(runIcon(r)), add(el("div", "mid"), A.idTip(el("div", "tt", runName(r, true)), r), el("div", "sub", r.project)),
            el("span", "sub", r.job && isRunning(r) ? liveDur(r.job.elapsed_s, true) : statusWord(r)));
        }));
      }
      if (!live.length) rb.append(empty("Nothing runs."));
      add(aside, nb, hb, rb, reuse("home:usage", [S.repos, S.usage.others, S.usage.total_7d, S.usage.total_1h, S.usage.api, btn], usageBox));
      add(page, main, aside);
    }

    // ---- the repo's left column: the same on the repo, plan and task pages; only the highlight moves
    function repoSide(project, r) {
      const c = sideCounts(S.runs, S.needs, project, S.handling);
      const side = el("aside", "side");
      const base = { view: "repo", project, tab: "runs" };
      const on = (s) => r.view === "repo" && ((r.tab === "runs" && r.side === s && !r.plan) || (r.tab === "needs" && s === "needs"));
      const run = r.view === "run" ? S.byId.get(r.id) : null;
      const runPlan = run ? planOf(run) : null;
      add(side, el("h4", null, "Runs"),
        sideLink(routeHash(base), "All runs", c.all, on("all"), "i-play"),
        sideLink(routeHash(Object.assign({}, base, { side: "running" })), "Running", c.running, on("running")),
        sideLink(routeHash(Object.assign({}, base, { side: "needs" })), "Needs you", c.needs, on("needs")),
        sideLink(routeHash(Object.assign({}, base, { side: "claude" })), "Waiting on Claude", c.claude, on("claude")));
      const plans = plansOf(S.runs, project, S.repos);
      if (plans.length) side.append(el("h4", null, "Plans"));
      for (const p of plans) {
        side.append(A.idTip(sideLink(routeHash({ view: "plan", project, id: p.id }), runName(p), tasksOfPlan(S.runs, p).length,
          (r.view === "plan" && r.id === p.id) || (r.view === "repo" && r.plan === p.id) || (!!runPlan && runPlan === p.id), runIcon(p)), p));
      }
      add(side, el("h4", null, "Other"),
        sideLink(routeHash(Object.assign({}, base, { side: "noplan" })), "Tasks without a plan", c.noplan,
          on("noplan") || (!!run && (!runPlan || !S.byId.has(runPlan)))));
      return side;
    }
    function select(label, value, options, onChange) {
      const s = el("select", "sel");
      s.setAttribute("aria-label", label);
      for (const [v, t] of options) {
        const o = el("option", null, t);
        o.setAttribute("value", v);
        s.append(o);
      }
      s.value = value;
      s._h = onChange;
      listen(s, "change");
      return s;
    }
    // ---- Eureka (above the repo page's runs list). Pure: built from its arguments alone, textContent only.
    function eurekaChip(state) {
      const tone = { locked: "ok", completed: "ok", promoted: "ok", working: "run", input_required: "run", failed: "bad", rejected: "bad" };
      return el("span", "chip" + (hasOwn(tone, state) ? " t-" + tone[state] : ""), words(state));
    }
    /** A promoted idea's REQ: the REQ's row is on this panel (no page of its own), so the button scrolls to it. */
    function reqButton(id) {
      const b = el("button", "eureq", id);
      b.setAttribute("type", "button");
      return onClick(b, () => {
        const row = Array.from($("page").querySelectorAll(".req")).find((x) => x.getAttribute("data-k") === "eu:" + id);
        if (row && row.scrollIntoView) row.scrollIntoView({ block: "center" });
      });
    }
    /** Parked and promoted ideas; the dropped ones only when asked for. */
    function ideaRows(project, ideas, reqs) {
      const key = "eu:dropped:" + project;
      const shown = S.open.has(key);
      const out = [keyed(el("div", "euh", "Ideas"), "euh:ideas")];
      for (const i of ideas) {
        if (i.state === "dropped" && !shown) continue;
        const row = keyed(el("div", "eur idea"), "eu:" + i.id);
        const link = i.req && reqs.some((q) => q.id === i.req) ? reqButton(i.req) : (i.req ? el("span", "id", i.req) : null);
        out.push(add(row, el("span", "id", i.id), el("span", "eut", i.text), eurekaChip(i.state), link));
      }
      const dropped = ideas.filter((i) => i.state === "dropped").length;
      if (dropped) {
        const b = keyed(el("button", "eumore", shown ? "hide dropped" : "show " + dropped + " dropped"), key);
        b.setAttribute("type", "button");
        b.setAttribute("aria-expanded", shown ? "true" : "false");
        out.push(onClick(b, () => toggle(key)));
      }
      return out;
    }
    /** `doc`: eureka.json; null when the project has no goal, REQ or idea (or there is no endpoint). */
    function eurekaPanel(project, doc) {
      const { goals, reqs, ideas } = eurekaFor(project, doc);
      if (!goals.length && !reqs.length && !ideas.length) return null;
      const b = keyed(box("Eureka"), "eureka");
      b.className = "box eureka";
      if (goals.length) b.append(keyed(el("div", "euh", "Goals"), "euh:goals"));
      for (const g of goals) {
        const row = keyed(el("div", "eur goal"), "eu:" + g.id);
        add(row, el("span", "id", g.id), el("span", "eut", g.title), eurekaChip(g.state),
          g.exit ? el("span", "chip exit", g.exit) : null);
        b.append(row);
      }
      if (reqs.length) b.append(keyed(el("div", "euh", "REQs"), "euh:reqs"));
      for (const q of reqs) {
        const row = keyed(el("div", "eur req"), "eu:" + q.id);
        if (q.question) row.setAttribute("title", q.question);
        const use = el("span", "euu", budgetText(q));
        let chip = eurekaChip(q.state);
        if (q.sleep) {                       // asleep by design: a neutral chip, its full text on hover
          chip = el("span", "chip" + (q.sleep.live === "working" ? " t-run" : ""), B.sleepLabel(q.sleep));
          chip.setAttribute("title", q.sleep.text);
        }
        add(row, el("span", "id", (q.plan ? q.plan + ": " : "") + q.id), q.title ? el("span", "eut", q.title) : null,
          el("span", "eut", q.kind), chip,
          q.verdict ? el("span", "euv", words(q.verdict)) : null, use);
        if (q.waiting_tasks.length) {
          const w = el("span", "euw", "waiting:");
          for (const id of q.waiting_tasks) w.append(anchor(routeHash({ view: "run", project, id }), null, id));
          row.append(w);
        }
        // the orchestrator's to do, in its quiet colour: never one of Ve's "Needs you"
        if (q.needs_ack) row.append(el("span", "chip ack", "needs ack"));
        b.append(row);
      }
      if (ideas.length) add(b, ...ideaRows(project, ideas, reqs));
      return b;
    }

    function renderRepo(page) {
      const r = S.route;
      page.className = "page";
      const main = el("main");
      if (r.tab === "needs") {
        main.append(titleRow(null, "Needs you"));
        const b = box(null);
        const items = S.needs.filter((n) => n.project === r.project);
        for (const n of items) b.append(needsLine(n));
        if (!items.length) b.append(empty("Nothing needs your decision."));
        main.append(b);
      } else if (r.tab === "plans") {
        main.append(titleRow(null, "Plans"));
        const plans = plansOf(S.runs, r.project, S.repos);
        main.append(runList(box(null), plans, r, "No plans in " + r.project + "."));
      } else {
        const label = { all: "All runs", running: "Running", needs: "Needs you", claude: "Waiting on Claude",
          noplan: "Tasks without a plan" }[r.side];
        main.append(titleRow(null, label));
        const panel = eurekaPanel(r.project, S.eureka);
        if (panel) main.append(panel);
        const mine = S.runs.filter((x) => x.project === r.project);
        const list = repoRuns(S.runs, S.needs, r, S.handling);
        const statuses = [...new Set(mine.map((x) => x.status))].sort();
        const plans = plansOf(mine, r.project, S.repos);
        const set = (k) => (v) => navigate(Object.assign({}, r, { [k]: v, p: null, page: 1 }), true);   // filters: page 1
        const b = box(list.length + (list.length === 1 ? " run" : " runs"), [
          select("Status", r.status, [["", "Status: all"]].concat(statuses.map((s) => [s, statusWord({ status: s })])), set("status")),
          select("Kind", r.kind, [["", "Kind: all"]].concat(KINDS.map((k) => [k, k])), set("kind")),
          select("Plan", r.plan, [["", "Plan: all"], ["none", "no plan"]].concat(plans.map((p) => [p.id, runName(p)])), set("plan")),
        ]);
        main.append(runList(b, list, r, S.loaded ? (mine.length ? "No runs match." : "No runs for " + r.project + ".") : "Loading…"));
      }
      add(page, repoSide(r.project, r), main);
    }

    Object.assign(A, { renderPlans, repoSide, renderRepo });
  });
})();

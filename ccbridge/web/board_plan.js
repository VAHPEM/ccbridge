/* ccbridge run board, the plan page (wave graph, checklist) and the task page (steps with their logs), timelines.
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { PAGE_ROWS, COL_MAX, hasOwn, iconClass, runIcon, words, statusWord, nodeWord, stripTitle, runName, nodeName, isRunning, planOf,
    fmtDur, liveDur, fmtWhen, fmtAgo, fmtCtx, progressText, shortHome, tasksOfPlan, problemsOf, childrenOf,
    planLayout, chunk, unlinkedTasks, needsByRun, pageOf, refMatches, routeHash, runRoute, splitLines, nodeLog, fmtTs,
    nodeDecisions, timelineItems, decisionBadge, decisionWarn } = B;

  B.parts.push(function (A) {
    const { now, S, el, add, anchor, icon, keyed, onClick, nodeKey, toggle, handlingByRun, runRow, box, empty,
      titleRow, pager, runList, tabBar, breadcrumb, repoSide } = A;

    // ---- steps (plan checklist, task problems) with their log panels
    function logBox(lines, run, start) {
      const lg = el("div", "log");
      let i = start;
      for (const ln of lines) {
        i++;
        const row = add(el("div", "ln k-" + ln.k), el("span", "no", String(i)), el("span", "lt", ln.t));
        lg.append(row);
        if (ln.k === "evidence") {
          const key = "e:" + run + ":" + (ln.ev.id === null ? ln.t : ln.ev.id);
          row.className = "ln k-evidence click";
          keyed(row, key);
          row.setAttribute("role", "button");
          row.setAttribute("tabindex", "0");
          row.setAttribute("aria-expanded", S.open.has(key) ? "true" : "false");
          onClick(row, () => toggle(key));
          if (S.open.has(key)) {
            const e = ln.ev;
            const body = e.content ? splitLines("", e.content) : ["(no content recorded)"];
            if (e.truncated) body.push("… truncated" + (e.ref ? ": the full output is at " + e.ref : ""));
            else if (e.ref) body.push("ref: " + e.ref);
            for (const t of body) { i++; lg.append(add(el("div", "ln k-content"), el("span", "no", String(i)), el("span", "lt", t))); }
          }
        }
      }
      return { el: lg, n: i };
    }
    function stepRow(runId, g, n, depth, seen) {
      const wrap = keyed(el("div", "stw"), "w:" + n.id);
      const key = nodeKey(runId, n.id);
      const opened = S.open.has(key);
      const st = el("div", "st" + (depth ? " d" + Math.min(depth, 4) : "") + (S.route.p === n.id ? " cur" : ""));
      st.setAttribute("role", "button");
      st.setAttribute("tabindex", "0");
      st.setAttribute("aria-expanded", opened ? "true" : "false");
      keyed(st, n.id);
      const kind = n.kind === "problem" ? "" : (n.kind ? n.kind[0].toUpperCase() + n.kind.slice(1) + ": " : "");
      const sid = el("span", "id", nodeName(S.byId.get(runId), n.id));     // S<n> / C<n>; the ledger id on hover
      sid.setAttribute("title", n.id);
      add(st, el("span", "chev", opened ? "▾" : "▸"), icon(iconClass(n.status)), sid,
        add(el("span", "stt"), kind ? el("span", "mu", kind) : null, el("span", null, stripTitle(n.title))),
        el("span", "r", nodeWord(n)));
      onClick(st, () => { toggle(key); });
      wrap.append(st);
      if (opened) {
        const a = logBox(nodeLog(g, n), runId, 0);
        if (a.n) wrap.append(a.el);
        const kids = childrenOf(g, n.id).filter((c) => !seen.has(c.id));
        if (kids.length) {
          const sub = el("div", "subs");
          for (const c of kids) { seen.add(c.id); sub.append(stepRow(runId, g, c, depth + 1, seen)); }
          wrap.append(sub);
        }
        const dec = nodeDecisions(g, n.id, now());
        if (dec.length) wrap.append(logBox(dec, runId, a.n).el);
        if (!a.n && !kids.length && !dec.length) wrap.append(logBox([{ k: "note", t: "nothing recorded yet" }], runId, 0).el);
      }
      return wrap;
    }
    function stepsBox(runId, g, header) {
      const b = header;
      b.className = "box steps";
      const probs = problemsOf(g);
      const seen = new Set(probs.map((p) => p.id));
      for (const p of probs) b.append(stepRow(runId, g, p, 0, seen));
      if (!probs.length) b.append(empty("No checklist problems yet."));
      return b;
    }
    function missingNote(r, id, gs) {
      const st = gs ? gs.status : null;
      const b = box(st === "bad" ? "graph.json could not be read" : (st === "toolarge" ? "Graph too large" : "Details"));
      const p = el("div", "note");
      const msg = {
        bad: "graph.json is not valid JSON; retrying.",
        toolarge: "graph too large to show here.",
        missing: "detailed data appears once beacon writes graph.json.",
        error: "graph.json could not be loaded (HTTP " + (gs && gs.code) + "); retrying.",
      };
      p.append(el("span", null, st && hasOwn(msg, st) ? msg[st] : "Loading…"));
      b.append(p);
      if (r) {
        const dl = el("dl", "kv");
        const kv = (k, v) => { if (v !== null && v !== undefined && v !== "") add(dl, el("dt", null, k), el("dd", null, String(v))); };
        kv("status", statusWord(r)); kv("kind", r.kind); kv("progress", progressText(r, r.kind === "plan" ? "steps" : "problems"));
        kv("waiting", [r.q ? r.q + " questions" : "", r.v ? r.v + " to verify" : "", r.p ? r.p + " proposed" : ""].filter(Boolean).join(", "));
        kv("job", r.job ? r.job.state + " " + liveDur(r.job.elapsed_s, r.open) + (r.job.billing ? " · " + r.job.billing : "") : ""); kv("context", fmtCtx(r.ctx));
        kv("queued", r.queued_reason); kv("created", fmtWhen(r.created, now())); kv("updated", fmtAgo(r.updated, now()));
        kv("repo", shortHome(r.repo)); kv("id", r.id);
        b.append(dl);
      }
      return b;
    }

    // ---- timeline (plan and task)
    function renderTimeline(g) {
      const list = el("div", "timeline");
      const items = timelineItems(g);
      for (const it of items) {
        const item = el("div", "tl " + it.type);
        const h = el("div", "tlh");
        if (it.type === "event") {
          add(h, el("b", null, it.actor), el("span", null, " " + words(it.op)), it.node ? el("span", "id", " " + it.node) : null,
            it.verdict ? el("span", "lbl", it.verdict) : null, el("span", "sp"), el("span", "mu", fmtTs(it.ts, now())));
          item.append(h);
          if (it.why) item.append(el("div", "tlb", it.why));
        } else if (it.type === "stop") {
          add(h, el("b", null, "worker"), el("span", null, " stopped"), it.verdict ? el("span", "lbl", it.verdict) : null,
            el("span", "sp"), el("span", "mu", fmtTs(it.ts, now())));
          item.append(h);
          if (it.said) item.append(add(el("div", "tlb"), el("span", "mu", "said: "), el("span", null, it.said)));
          if (it.reply) item.append(add(el("div", "tlb"), el("span", "mu", "reply: "), el("span", null, it.reply)));
        } else {
          add(h, icon("i-need"), el("b", null, " open question #" + it.id), el("span", "mu", " " + it.kind),
            it.node ? el("span", "id", " " + it.node) : null);
          item.append(h, el("div", "tlb", it.question));
        }
        list.append(item);
      }
      if (!items.length) list.append(empty("No decisions recorded yet."));
      const b = box("Timeline", [el("span", "small", items.length + " items")]);
      b.append(list);
      return b;
    }

    // ---- #/r/<project>/plan/<id>
    function taskDur(t) { return isRunning(t) || !t.open ? liveDur(t.duration_s, t.open) : statusWord(t); }
    /** A step's decision line (marker badge, warning), null with neither: text only, the details as tooltips. */
    function decisionLine(dec, pid) {
      const b = decisionBadge(dec, pid), w = decisionWarn(dec, pid);
      if (!b && !w) return null;
      const line = el("span", "jm");
      if (b) { const s = el("span", b.cls, b.text); s.setAttribute("title", b.title); line.append(s); }
      if (w) { const s = el("span", "dw", w.text); s.setAttribute("title", w.title); line.append(s); }
      return line;
    }
    /** A wave step: the linked task's title first, the step text muted under it (and as the tooltip), then its
     *  decision marker and warning (`dec`: the graph's normalised decisions, or null). */
    function stepBox(step, project, dec, plan) {
      const t = step.task;
      const dl = decisionLine(dec, step.pid);
      const label = nodeName(plan, step.pid) + " · " + step.title;      // S<n>; the ids in the tooltip
      const tip = label + " (" + [step.pid, t ? t.id : step.taskId].filter(Boolean).join(", ") + ")";
      if (!step.taskId) {
        const done = step.status === "done";
        const d = keyed(el("div", "job" + (done ? "" : " ghost")), "s:" + step.pid);
        const settled = step.status === "inconclusive";
        add(d, icon(done ? "i-ok" : iconClass(settled || step.status === "in_progress" ? step.status : "todo")),
          add(el("span", "jt"), el("span", "jn", label), dl), el("span", "d", done ? "done" : (settled ? "inconclusive" : "waits")));
        d.setAttribute("title", tip);
        return d;
      }
      const a = anchor(t ? runRoute(t) : routeHash({ view: "run", project: project || S.route.project, id: step.taskId }),
        "job" + (t && isRunning(t) ? " on" : ""));
      add(a, icon(t ? runIcon(t) : "i-todo"),
        add(el("span", "jt"), el("span", "jn", t ? runName(t) : step.taskId), el("span", "js", label), dl),
        el("span", "d", t ? taskDur(t) : "unknown task"));
      a.setAttribute("title", tip);
      return a;
    }
    function waveGraph(plan, g) {
      const lay = planLayout(plan, g, S.runs);
      const dec = g ? g.decisions : null;
      if (lay.grid) {                     // no wave labels: a wrapping grid in plan order, no columns
        const grid = el("div", "graph sgrid");
        for (const s of lay.grid) grid.append(stepBox(s, plan.project, dec, plan));
        return [grid];
      }
      const graph = el("div", "graph");
      lay.cols.forEach((c, i) => {
        if (i) graph.append(el("div", "link"));
        const boxes = c.steps.map((s) => stepBox(s, plan.project, dec, plan)).concat(c.tasks.map(taskBox));
        const col = add(keyed(el("div", "col"), "col:" + c.label), el("h5", null, c.label));
        const subs = keyed(el("div", "wcols"), "wcols");
        chunk(boxes, COL_MAX).forEach((part, k) => {
          const sub = keyed(el("div", "wcol"), "wcol:" + k);
          for (const b of part) sub.append(b);
          subs.append(sub);
        });
        if (!boxes.length) subs.childNodes[0].append(empty("no steps"));
        graph.append(add(col, subs));
      });
      if (!lay.loose.length) return [graph];
      const row = add(keyed(el("div", "nowave"), "nowave"), el("h5", null, "Steps without a wave"));
      const grid = el("div", "sgrid");
      for (const s of lay.loose) grid.append(stepBox(s, plan.project, dec, plan));
      return [graph, add(row, grid)];
    }
    /** A task of the plan as a graph box (the "Tasks" column of a plan without graph.json). */
    function taskBox(t) {
      const a = anchor(runRoute(t), "job" + (isRunning(t) ? " on" : ""));
      add(a, icon(runIcon(t)), add(el("span", "jt"), el("span", "jn", runName(t))), el("span", "d", taskDur(t)));
      a.setAttribute("title", runName(t) + " (" + t.id + ")");
      return a;
    }
    function planTabs(plan, id, project, r, g) {
      const base = { view: "plan", project, id };
      const tasks = plan ? tasksOfPlan(S.runs, plan) : [];
      return tabBar([
        [routeHash(base), "Summary", r.tab === "summary", null],
        [routeHash(Object.assign({}, base, { tab: "tasks" })), "Tasks", r.tab === "tasks", tasks.length],
        [routeHash(Object.assign({}, base, { tab: "checklist" })), "Checklist", r.tab === "checklist",
          plan && plan.total !== null ? (plan.done || 0) + "/" + plan.total : (g ? problemsOf(g).length : null)],
        [routeHash(Object.assign({}, base, { tab: "timeline" })), "Timeline", r.tab === "timeline", g ? timelineItems(g).length : null],
      ]);
    }
    /**
     * A plan's board, shared by the plan page (Summary) and the Terminal tab's plans dialog: the stats row, the wave
     * graph (waveGraph) and the "Not linked to a step" list below it. `r`: the route whose page / pager the list
     * uses (the plan page); null in the dialog: the list's first PAGE_ROWS rows and a link to the plan page.
     */
    function planBoard(plan, g, r) {
      const tasks = tasksOfPlan(S.runs, plan);
      const ids = new Set([plan.id].concat(tasks.map((t) => t.id)));
      const nNeeds = S.needs.filter((n) => ids.has(n.run)).length;
      const b = el("div", "box");
      const sum = el("div", "sum");
      const kv = (k, v) => sum.append(add(el("div"), el("span", null, k), el("b", null, v)));
      kv("Status", plan.open ? "In progress" : words(plan.status));
      kv("Started", fmtWhen(plan.created, now()) || "—");
      kv("Duration", liveDur(plan.duration_s, plan.open) || "—");
      kv("Steps", plan.total !== null ? (plan.done || 0) + " of " + plan.total + " done" : "—");
      kv("Tasks", tasks.length + " · " + tasks.filter(isRunning).length + " running");
      kv("Needs you", nNeeds ? String(nNeeds) : "nothing");
      const nWarn = g && g.decisions ? g.decisions.count : 0;
      if (nWarn) {
        const w = add(el("div", "dsum"), el("span", null, "Decision warnings"), el("b", null, "⚠ " + nWarn));
        w.setAttribute("title", "steps not yet done that look like a decision without a marker, or whose REQ was canceled / failed");
        sum.append(w);
      }
      add(b, sum, ...waveGraph(plan, g));
      const out = [b];
      const loose = g ? unlinkedTasks(plan, S.runs) : [];
      if (!loose.length) return out;                  // below the graph, never a column of it; paged like the run lists
      const u = keyed(box("Not linked to a step", [el("span", "c", String(loose.length))]), "unlinked");
      u.className = "box mt unlinked";
      const pg = r ? pageOf(loose, r.page) : { rows: loose.slice(0, PAGE_ROWS) };
      const nbr = needsByRun(S.needs);
      const hbr = handlingByRun();
      for (const t of pg.rows) u.append(runRow(t, nbr, hbr));
      out.push(u);
      if (r) out.push(pager(r, pg));
      else if (loose.length > PAGE_ROWS) {
        out.push(keyed(anchor(routeHash({ view: "plan", project: plan.project, id: plan.id }), "dmore",
          (loose.length - PAGE_ROWS) + " more on the plan page"), "dmore"));
      }
      return out;
    }
    /** Who holds the plan and what it does next (runs.json `owner`, `next`, `orphan`; read-only: adopting is an
     *  orchestrator's act, so the hint is text, never a button). Every value goes in as text. */
    function ownerBox(plan) {
      const b = keyed(box("Owner and next action", [A.orphanChip(plan)]), "owner");
      b.className = "box mt owner";
      const dl = el("dl", "kv");
      add(dl, el("dt", null, "owner"), el("dd", null, plan.owner || "unknown"));
      add(dl, el("dt", null, "next"), el("dd", "next", plan.next || "none set"));
      if (plan.orphan) {
        add(dl, el("dt", null, "orphan"), el("dd", "adopt", "its owner is gone; another orchestrator of this repo adopts it with: "
          + A.adoptHint(plan)));
      }
      b.append(dl);
      return b;
    }
    /** A route by a short ref no run (or more than one) of the repo has, once runs are loaded: a clear note on the
     *  page (ambiguous: the candidates as links to their id routes), true; else false (the id's page renders). */
    function refPage(page, r) {
      const m = S.loaded && !S.byId.has(r.id) ? refMatches(r, S.runs, S.byId) : null;
      if (!m || m.length === 1) return false;
      const main = el("main");
      main.append(breadcrumb(r.project, null, { title: r.id }));
      main.append(titleRow(null, r.id, m.length ? "ambiguous short name" : "unknown short name"));
      const b = box(m.length ? r.id + " is ambiguous in " + r.project : "Not found");
      const p = el("div", "note");
      p.append(el("span", null, m.length ? "More than one run of " + r.project + " is named " + r.id
        + " (one per folder); which one?" : "No plan or task named " + r.id + " in " + r.project + "."));
      b.append(p);
      for (const x of m) {
        const row = el("div", "note");
        add(row, A.idTip(anchor(runRoute(x), null, runName(x)), x), el("span", "small", " " + shortHome(x.repo) + " · " + x.id));
        b.append(row);
      }
      main.append(b);
      add(page, repoSide(r.project, r), main);
      return true;
    }
    function renderPlan(page) {
      const r = S.route;
      page.className = "page";
      if (refPage(page, r)) return;
      const plan = S.byId.get(r.id) || null;
      const gs = S.graphs.get(r.id);
      const g = gs && gs.status === "ok" ? gs.g : null;
      const project = plan ? plan.project : r.project;
      const main = el("main");
      main.append(breadcrumb(project, plan || { kind: "plan", project, id: r.id, title: g ? g.title : r.id }, null));
      main.append(A.idTip(titleRow(plan ? runIcon(plan) : null, plan ? runName(plan) : (g ? g.title : r.id), "plan"), { id: r.id }));
      main.append(planTabs(plan, r.id, project, r, g));
      if (!plan && !S.loaded) main.append(empty("Loading…"));
      else if (r.tab === "timeline") main.append(g ? renderTimeline(g) : missingNote(plan, r.id, gs));
      else if (r.tab === "checklist") main.append(g ? stepsBox(r.id, g, box("Checklist")) : missingNote(plan, r.id, gs));
      else if (r.tab === "tasks") {
        const tasks = plan ? tasksOfPlan(S.runs, plan) : [];
        main.append(runList(box(tasks.length + (tasks.length === 1 ? " task" : " tasks")), tasks, r, "No tasks for this plan yet."));
      } else if (!plan) {
        main.append(missingNote(null, r.id, gs || (S.loaded ? { status: "missing" } : null)));
        if (g) { const c = stepsBox(r.id, g, box("Checklist")); c.className = "box steps mt"; main.append(c); }
      } else {
        add(main, ...planBoard(plan, g, r), ownerBox(plan));
        if (g) { const c = stepsBox(plan.id, g, box("Checklist")); c.className = "box steps mt"; main.append(c); }
        else { const m = missingNote(plan, r.id, gs); m.className = "box mt"; main.append(m); }
      }
      add(page, repoSide(project, r), main);
    }

    // ---- #/r/<project>/run/<id>
    function renderRun(page) {
      const r = S.route;
      page.className = "page";
      if (refPage(page, r)) return;
      const run = S.byId.get(r.id) || null;
      const gs = S.graphs.get(r.id);
      const g = gs && gs.status === "ok" ? gs.g : null;
      const plan = run && planOf(run) ? S.byId.get(planOf(run)) || null : null;
      const project = run ? run.project : r.project;
      const base = { view: "run", project, id: r.id };
      const main = el("main");
      const title = run ? runName(run) : (g ? g.title : r.id);
      const kind = run && run.kind === "review" ? "review" : "task";
      main.append(breadcrumb(project, plan, run || { title }));
      main.append(A.idTip(add(titleRow(run ? runIcon(run) : null, title, plan ? kind + " in " + runName(plan) : kind), A.traceLink(run, "tracel")), { id: r.id }));
      main.append(tabBar([
        [routeHash(base), "Steps", r.tab === "steps", g ? problemsOf(g).length : null],
        [routeHash(Object.assign({}, base, { tab: "timeline" })), "Timeline", r.tab === "timeline", g ? timelineItems(g).length : null],
      ]));
      if (!g) {
        main.append(S.loaded || gs ? missingNote(run, r.id, gs) : empty("Loading…"));
      } else if (r.tab === "timeline") {
        main.append(renderTimeline(g));
      } else {
        const bits = [];
        if (run) {
          if (isRunning(run) && run.job) bits.push("running for " + liveDur(run.job.elapsed_s, true));
          else if (!run.open) bits.push("took " + fmtDur(run.duration_s));
          else bits.push(statusWord(run) + (run.queued_reason ? ": " + run.queued_reason : ""));
          if (run.ctx !== null) bits.push("context " + fmtCtx(run.ctx));
          bits.push(...run.labels);
        }
        const h = box(null);
        const bh = h.querySelectorAll(".bh")[0];
        add(bh, icon(run ? runIcon(run) : "i-todo"), el("b", "bt", title), el("span", "sp"), el("span", "small", bits.join(" · ")));
        main.append(stepsBox(r.id, g, h));
      }
      add(page, repoSide(project, r), main);
    }

    Object.assign(A, { planBoard, renderPlan, renderRun });
  });
})();

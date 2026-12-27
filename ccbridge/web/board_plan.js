/* ccbridge run board, a plan's wave board: what the Terminal tab's plans dialog shows for one plan (board_dialog.js).
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { PAGE_ROWS, COL_MAX, iconClass, runIcon, words, statusWord, runName, nodeName, isRunning,
    liveDur, fmtWhen, tasksOfPlan, planLayout, chunk, unlinkedTasks, needsByRun, routeHash, runRoute,
    decisionBadge, decisionWarn } = B;

  B.parts.push(function (A) {
    const { now, S, el, add, anchor, icon, keyed, handlingByRun, runRow, box, empty } = A;

    // ---- the board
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
    /** A plan's board: the stats row, the wave graph (waveGraph) and the "Not linked to a step" list below it (its
     *  first PAGE_ROWS rows and a link to the plan page). */
    function planBoard(plan, g) {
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
      // no graph yet: its place stays empty, a word stands there only when it takes long (board_dialog.js `slowGraph`)
      const wait = () => keyed(el("div", "dwait", S.dlg && S.dlg.slowGraph === plan.id ? "Loading the steps…" : ""), "dwait");
      add(b, sum, ...(g === undefined ? [wait()] : waveGraph(plan, g)));
      const out = [b];
      const loose = g ? unlinkedTasks(plan, S.runs) : [];
      if (!loose.length) return out;                  // below the graph, never a column of it
      const u = keyed(box("Not linked to a step", [el("span", "c", String(loose.length))]), "unlinked");
      u.className = "box mt unlinked";
        const nbr = needsByRun(S.needs);
      const hbr = handlingByRun();
      for (const t of loose.slice(0, PAGE_ROWS)) u.append(runRow(t, nbr, hbr));
      out.push(u);
      if (loose.length > PAGE_ROWS) {
        out.push(keyed(anchor(routeHash({ view: "plan", project: plan.project, id: plan.id }), "dmore",
          (loose.length - PAGE_ROWS) + " more on the plan page"), "dmore"));
      }
      return out;
    }

    Object.assign(A, { planBoard });
  });
})();

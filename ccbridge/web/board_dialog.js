/* ccbridge run board, the one dialog: token details of a repo / run, and the Terminal tab's plans list.
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { isStr, isObj, str, runIcon, words, runName, isRunning, liveDur, fmtWhen, fmtTokens, fmtInt, fmtPct,
    cacheHit, tokenParts, liveText, ALERT_CHIP, ALERT_ADVICE, auditLines, termProject, repoPlans, routeHash } = B;

  B.parts.push(function (A) {
    const { doc, now, S, $, el, add, anchor, icon, keyed, onClick, morphKids, pollSoon, usageRepo, planBoard } = A;

    // ---- the token details dialog: one, over a dimmed backdrop, outside #page (the page's patcher never touches it);
    // S.dlg = {src: {kind, key}, btn: the opener's data-k, from: the page it opened on}. Every render patches its
    // content in place (numbers update, focus stays); navigation to another page closes it.
    let D = null;                                   // {bk, panel} while open
    function pageOfRoute(r) { return [r.view, r.project || "", r.id || ""].join("|"); }
    function openDlg(src, btn) {
      S.dlg = { src, btn, from: pageOfRoute(S.route) };
      if (!D) {
        const bk = el("div", "dlgbk");
        const panel = el("div", src.kind === "plans" ? "dlg dplans" : "dlg");
        panel.setAttribute("role", "dialog");
        panel.setAttribute("aria-modal", "true");
        panel.setAttribute("tabindex", "-1");
        bk.addEventListener("click", (ev) => { if (ev && ev.target === bk) closeDlg(true); });
        bk.append(panel);
        doc.body.append(bk);
        D = { bk, panel };
      }
      S.dirty = true;
      A.render();
      const x = (src.kind === "plans" ? Array.from(D.panel.querySelectorAll(".dplan"))[0] : null) || dlgFocusables()[0];
      if (x) x.focus(); else D.panel.focus();
    }
    function dropDlg() { if (D) { if (D.bk.parentNode) D.bk.parentNode.removeChild(D.bk); D = null; } }
    function closeDlg(refocus) {
      if (!S.dlg) return;
      const btn = S.dlg.btn;
      const opener = S.dlg.src.kind === "plans" ? ".tplans" : ".tokb";
      S.dlg = null;
      dropDlg();
      S.dirty = true;
      A.render();
      if (!refocus) return;
      const b = Array.from($("page").querySelectorAll(opener)).find((e) => e.getAttribute("data-k") === btn);
      if (b) b.focus();
    }
    function dlgFocusables() { return D ? Array.from(D.panel.querySelectorAll(".dfoc")) : []; }
    /** Tab / Shift+Tab wrap inside the dialog. */
    function trapTab(e) {
      const f = dlgFocusables();
      const a = doc.activeElement;
      const i = f.indexOf(a);
      let to = null;
      if (i < 0) to = e.shiftKey ? f[f.length - 1] : f[0];
      else if (e.shiftKey && i === 0) to = f[f.length - 1];
      else if (!e.shiftKey && i === f.length - 1) to = f[0];
      if (to || !f.length) { if (e.preventDefault) e.preventDefault(); }
      if (to) to.focus();
    }
    function dlgCounters(t) {
      const box = el("div", "dparts");
      for (const p of tokenParts(t)) {
        const r = keyed(el("div", "dpart"), "dp:" + p.key);
        add(r, el("span", "dl", p.label), el("span", "dn", fmtTokens(p.n)), add(el("span", "ubar"), el("i", "w" + p.level)),
          el("span", "dpc", p.pct));
        r.setAttribute("aria-label", p.label + " " + fmtInt(p.n) + " tokens, " + p.pct);
        box.append(r);
      }
      return box;
    }
    function dlgFacts(t) {
      const hit = cacheHit(t);
      return add(el("div", "dfacts"),
        el("span", null, "Cache hit " + (hit === null ? "—" : fmtPct(hit))),
        el("span", null, t.sessions + (t.sessions === 1 ? " session" : " sessions")),
        el("span", null, "≈ $" + t.usd.toFixed(2) + " at API prices (subscription: not billed)"));
    }
    function dlgWindow(label, t, k) {
      const r = keyed(el("div", "dwin"), k);
      add(r, el("span", "dl", label), el("span", "dn", t ? fmtTokens(t.total) : "0"),
        el("span", "dmu", t ? "cache hit " + (cacheHit(t) === null ? "—" : fmtPct(cacheHit(t))) + " · " + t.sessions +
          (t.sessions === 1 ? " session" : " sessions") + " · ≈ $" + t.usd.toFixed(2) : "no sessions"));
      return r;
    }
    function dlgContent() {
      const src = S.dlg.src;
      if (src.kind === "plans") return focusables(plansContent());
      const out = el("div");
      let title = src.key;
      let sub = "Repository";
      let t = null;
      let x = null;
      let r = null;
      if (src.kind === "run") {
        r = S.byId.get(src.key) || null;
        title = r ? runName(r) : src.key;
        sub = r ? "Run in " + r.project : "Run";
        t = r ? r.tokens : null;
      } else {
        x = usageRepo(src.key);
        t = x ? x.tokens : null;
      }
      const close = el("button", "dclose dfoc", "×");
      close.setAttribute("type", "button");
      close.setAttribute("aria-label", "Close");
      onClick(close, () => closeDlg(true));
      add(out, add(el("div", "dhead"), add(el("div", "dht"), el("div", "dtitle", title), el("div", "dmu", sub)), close));
      D.panel.setAttribute("aria-label", "Token usage: " + title);
      if (r && r.trace) out.append(add(el("div", "dsec"), A.traceLink(r, "dfoc")));
      if (r && r.live) out.append(el("div", "dsec dmu", liveText(r.live, true)));     // Claude Code's own metrics
      else if (r && isRunning(r) && r.kind !== "plan") { out.append(el("div", "dsec dmu", "Tokens: - (they are counted when the job ends)")); return out; }
      if (!t) { out.append(el("div", "dsec dmu", "No token usage recorded.")); return out; }
      add(out, add(el("div", "dtot"), el("span", "dbig", fmtTokens(t.total) + " tokens"),
        el("span", "dmu", fmtInt(t.total) + " in total")), dlgCounters(t), dlgFacts(t));
      if (x) {
        add(out, el("div", "dsh", "Recent"), dlgWindow("Last 7 days", x.tokens_7d, "dw:7d"), dlgWindow("Last 24 hours", x.tokens_24h, "dw:24h"));
        if (x.tokens_1h) out.append(dlgWindow("Last hour", x.tokens_1h, "dw:1h"));      // absent from an older server
        if (x.panes && x.panes.total > 0) {             // interactive sessions, already in the figures above
          out.append(keyed(el("div", "dpanes", "Interactive (Terminal panes and other Claude Code sessions in this repo): "
            + fmtTokens(x.panes.total) + " · "
            + fmtTokens(x.panes_7d ? x.panes_7d.total : 0) + " in the last 7 days"), "dw:panes"));
        }
        if (x.alerts.length) {
          out.append(el("div", "dsh", "Alerts"));
          x.alerts.forEach((a, i) => {
            out.append(add(keyed(el("div", "dalert"), "da:" + i), el("div", "dak", ALERT_CHIP[a.kind]), el("div", "dat", a.text),
              el("div", "dmu", ALERT_ADVICE[a.kind])));
          });
        }
        if (x.audit) {
          out.append(el("div", "dsh", "Token audit"));
          auditLines(x.audit).forEach((line, i) => out.append(keyed(el("div", "daudit", line), "dau:" + i)));
        }
      }
      return out;
    }
    // ---- the Terminal tab's plans dialog (S.dlg.src = {kind: "plans", key: project, name: the repo's name, plan: the
    // plan whose wave board shows, or null: the list}); term.js draws the opener (a repo row's plans button)
    /** Every link and button inside the dialog joins its Tab cycle (trapTab walks `.dfoc`). */
    function focusables(root) {
      for (const e of root.findAll ? root.findAll(() => true) : root.querySelectorAll("*")) {
        if ((e.tagName === "A" || e.tagName === "BUTTON") && !e.className.split(" ").includes("dfoc")) e.className = (e.className + " dfoc").trim();
      }
      return root;
    }
    function closeButton() {
      const close = el("button", "dclose", "×");
      close.setAttribute("type", "button");
      close.setAttribute("aria-label", "Close");
      onClick(close, () => closeDlg(true));
      return close;
    }
    let planCounts = { runs: null, m: new Map() };   // project -> open / running plans, per runs.json answer
    function openPlanCount(repo) {
      const pj = termProject(repo);
      if (!pj || !S.loaded) return 0;
      if (planCounts.runs !== S.runs) {
        const m = new Map();
        for (const r of S.runs) if (r.kind === "plan" && (r.open || isRunning(r))) m.set(r.project, (m.get(r.project) || 0) + 1);
        planCounts = { runs: S.runs, m };
      }
      return planCounts.m.get(pj) || 0;
    }
    /** `extra.labels` (the Terminal's, names.plans_order): [{id, label}]: the rows' "P<n>: title" and their order. */
    function openPlans(repo, extra) {
      const project = termProject(repo);
      if (!project || !isObj(repo) || !isStr(repo.key)) return;
      const labels = extra && Array.isArray(extra.labels) ? new Map(extra.labels.map((x, i) => [x.id, { label: x.label, at: i }])) : null;
      openDlg({ kind: "plans", key: project, name: str(repo.name) || project, plan: null, labels }, "tplans:" + repo.key);
    }
    /** The list <-> one plan's board, in the same dialog; the focus moves to the view's first control. */
    function plansView(id) {
      if (!S.dlg || S.dlg.src.kind !== "plans") return;
      const back = S.dlg.src.plan;
      S.dlg.src = Object.assign({}, S.dlg.src, { plan: id });
      S.dirty = true;
      A.render();
      if (!D) return;
      D.panel.scrollTop = 0;
      const f = id ? Array.from(D.panel.querySelectorAll(".dback"))[0]
        : Array.from(D.panel.querySelectorAll(".dplan")).find((e) => e.getAttribute("data-k") === "pl:" + back);
      if (f) f.focus();
      if (id) pollSoon();                             // its graph.json (graphIds)
    }
    /** A plan's shown title: its "P<n>: title" when the Terminal gave labels, else the board's label (runName). */
    function planName(src, p) { const x = src.labels && src.labels.get(p.id); return x ? x.label : runName(p); }
    function planRow(p) {
      const b = keyed(el("button", "dplan"), "pl:" + p.id);
      const name = planName(S.dlg.src, p);
      b.setAttribute("type", "button");
      b.setAttribute("title", name + " (" + p.id + ")");
      add(b, icon(runIcon(p)), el("span", "dpt", name),
        el("span", "dps", p.total !== null ? (p.done || 0) + " of " + p.total + " steps" : "—"),
        el("span", "dpw", fmtWhen(p.created, now()) || "—"), el("span", "dpd", liveDur(p.duration_s, p.open) || "—"));
      onClick(b, () => plansView(p.id));
      return b;
    }
    function plansContent() {
      const src = S.dlg.src;
      const out = el("div");
      if (src.plan) {
        const plan = S.byId.get(src.plan) || null;
        const title = plan ? planName(src, plan) : src.plan;
        const back = el("button", "dback", "‹ Plans");
        back.setAttribute("type", "button");
        back.setAttribute("aria-label", "Back to the plans of " + src.name);
        onClick(back, () => plansView(null));
        add(out, add(el("div", "dhead"), add(el("div", "dht"), back, el("div", "dtitle", title),
          el("div", "dmu", src.name + " · plan")), closeButton()));
        D.panel.setAttribute("aria-label", src.name + " · " + title);
        if (!plan) { out.append(el("div", "dsec dmu", S.loaded ? "This plan is no longer on the board." : "Loading…")); return out; }
        const gs = S.graphs.get(plan.id);
        if (!gs) { out.append(keyed(el("div", "dsec dmu", "Loading the wave board…"), "dload")); return out; }
        const g = gs.status === "ok" ? gs.g : null;
        if (!g) {
          out.append(keyed(el("div", "dsec dmu", gs.status === "missing" ? "No wave graph yet (beacon writes graph.json): its tasks in one column."
            : "The wave graph could not be shown (" + words(gs.status) + "): its tasks in one column."), "dnog"));
        }
        out.append(add(keyed(el("div", "dboard"), "dboard:" + plan.id), ...planBoard(plan, g, null)));
        return out;
      }
      D.panel.setAttribute("aria-label", src.name + " · Plans");
      add(out, add(el("div", "dhead"), add(el("div", "dht"), el("div", "dtitle", src.name + " · Plans"),
        el("div", "dmu", "Plans in " + src.key)), closeButton()));
      const pl = repoPlans(S.runs, src.key, S.repos);
      if (!S.loaded) { out.append(el("div", "dsec dmu", "Loading…")); return out; }
      if (!pl.open.length && !pl.done.length) { out.append(keyed(el("div", "dsec dempty", "No plans for this repo yet"), "dempty")); return out; }
      const section = (label, list, k) => {
        if (!list.length) return;
        const sec = keyed(el("div", "dpsec"), k);
        add(sec, add(el("div", "dsh"), el("span", null, label), el("span", "c", String(list.length))));
        const at = (p) => { const x = src.labels && src.labels.get(p.id); return x ? x.at : Infinity; };   // unknown ids last, in the board's order
        for (const p of src.labels ? list.slice().sort((a, b) => (at(a) - at(b)) || 0) : list) sec.append(planRow(p));
        out.append(sec);
      };
      section("Running / open", pl.open, "ds:open");
      section("Finished", pl.done, "ds:done");
      if (pl.more) out.append(keyed(anchor(routeHash({ view: "repo", project: src.key, tab: "plans" }), "dmore",
        pl.more + " older finished plans in Repositories"), "dmore"));
      return out;
    }
    function renderDlg() {
      if (!S.dlg || !D) return;
      morphKids(D.panel, dlgContent());
    }

    Object.assign(A, { pageOfRoute, openDlg, dropDlg, closeDlg, trapTab, openPlanCount, openPlans, renderDlg });
  });
})();

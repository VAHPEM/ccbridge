/* ccbridge run board, the plans dialog's rows, boxes and chips, and the top bar.
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { runIcon, statusWord, runName, planOf, liveDur, fmtWhen, fmtTokens, ALERT_CHIP, progressText, shortHome,
    needsByRun, needSentence, handlingSentence, handlingChip, isCliHint, pageOf, tabTitle,
    routeHash, runRoute, fmtAgo, isRunning, liveText } = B;

  B.parts.push(function (A) {
    const { doc, now, S, $, el, add, anchor, icon, keyed, onClick, morphKids, hold, setClass, navigate } = A;

    // ---- shared pieces
    /** A compact token total as a button: a click (or Enter / Space) opens the token details dialog of `src`
     *  ({kind: "run", key}). Inside a row link: the click is the button's own (no navigation). */
    function dlgButton(cls, text, src, k) {
      const b = keyed(el("button", cls, text), k);
      b.setAttribute("type", "button");
      b.setAttribute("aria-haspopup", "dialog");
      b.setAttribute("aria-expanded", S.dlg && S.dlg.btn === k ? "true" : "false");
      return onClick(b, (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); A.openDlg(src, k); });
    }
    function tokSpan(t, cls, suffix, src, k) { return dlgButton("tokb " + cls, fmtTokens(t.total) + suffix, src, k); }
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
      if (r.model) {
        const m = el("span", "lbl", r.model);
        m.setAttribute("title", r.modelWhy);
        box.append(m);
      }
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
      if (isRunning(r) && !r.live) m.append(dlgButton("tokb tok", "-", run, "tk:run:" + r.id));
      else if (r.tokens && r.tokens.sessions > 0) m.append(tokSpan(r.tokens, "tok", "", run, "tk:run:" + r.id));
      if (r.live) m.append(dlgButton("tokb tok", liveText(r.live), run, "tk:live:" + r.id));
      return m;
    }
    function runSub(r) {
      const sub = el("div", "sub");
      const parts = [];
      const plan = planOf(r) ? S.byId.get(planOf(r)) : null;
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
    /** `e` with the run's full id as its hover text (the short name is what the page shows). */
    function idTip(e, r) { if (r && r.id) e.setAttribute("title", r.id); return e; }
    function runRow(r, nb, hb) {
      const a = anchor(runRoute(r), "row");
      const mid = el("div", "mid");
      const hk = (hb && hb.get(r.id)) || [];
      const chip = !nb.get(r.id) && hk.length ? el("span", "chip", handlingChip(hk)) : null;
      const wait = r.status === "waiting_req" ? el("span", "chip wait", statusWord(r)) : null;
      const tt = add(el("div", "tt"), idTip(el("span", "tx", runName(r)), r), needBadge(nb.get(r.id) || 0), wait, chip);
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
    // ---- top bar
    /** A repo with runs, or one only the Token usage box knows (usage, no runs). */
    function usageRepo(project) { return S.repos.concat(S.usage.others || []).find((y) => y.project === project) || null; }
    /** The rail: one link per page, in this order; a repo's, plan's and task's pages belong to Plans. */
    const RAIL = [["home", "Home"], ["plans", "Plans"], ["terminal", "Terminal"], ["eureka", "Eureka"], ["map", "Map"], ["machine", "Machine"], ["people", "People"]];
    function railOf(view) { return RAIL.some((x) => x[0] === view) ? view : "plans"; }
    function renderRail(r) {
      const on = railOf(r.view);
      const nav = el("div");
      // a count beside a label: what needs Ve on Plans, the panes that wait for him on Terminal, live Eurekas on Eureka
      // (and Ve's questions, which no waiting pane holds: a question of the queue has left its pane)
      const panes = S.termWaiting > 0 ? S.termWaiting : 0, asked = A.asks.questions(S.needs).length;
      const counts = { plans: A.asks.unsent(S.needs).length, terminal: panes + asked, eureka: S.eurekaLive };
      const words = { plans: "need you", terminal: "wait for you", eureka: "run" };
      const split = asked ? B.askWords(asked) + (panes ? ", " + panes + (panes === 1 ? " repository" : " repositories") + " with a waiting pane" : "") : "";
      const to = { terminal: { view: "terminal", term: S.lastTerm }, eureka: { view: "eureka", eureka: on === "eureka" ? r.eureka : S.lastEureka } };
      for (const [view, label] of RAIL) {
        if (view === "people" && !(S.me && S.me.people)) continue;              // one person is known, or config `people_page` is off
        const a = anchor(routeHash(to[view] || { view }), "rl" + (view === on ? " on" : ""));
        const n = counts[view];
        add(a, add(el("span", "ri ri-" + view)), el("span", null, label), n > 0 ? el("span", "c" + (view === "eureka" ? "" : " need"), String(n)) : null);
        a.childNodes[0].setAttribute("aria-hidden", "true");
        if (n > 0) a.setAttribute("title", view === "terminal" && split ? split : n + " " + words[view]);
        if (view === on) a.setAttribute("aria-current", "page");
        nav.append(keyed(a, "tab:" + view));
      }
      morphKids($("nav"), nav);
    }
    function renderTop() {
      if (S.me && !S.me.admin && !S.me.controls) setClass($("ctl"), "ctl hidden");       // Stop all, Pause: not without a terminal server of one's own
      const r = S.route;
      if (hold([$("nav"), $("crumb")], renderTop)) return;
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
      setClass(f, r.view === "home" ? "filter" : "filter hidden");     // the other pages bring their own search
      const ph = "Find a plan, task or repository  (Ctrl K)";
      if (r.view === "home" && f.getAttribute("placeholder") !== ph) { f.setAttribute("placeholder", ph); f.setAttribute("aria-label", "Find a plan, task or repository"); }
      const t = tabTitle(A.asks.unsent(S.needs), S.termWaiting, S.termQuiet);
      if (doc.title !== t) doc.title = t;
    }

    // ---- what the view on the screen is made from
    /** Everything from runs.json and the clock that the shell's render of this view reads, as a list to compare item by
     *  item with the one of the last render (`normalizeRuns` hands out the same object for what did not change). A view
     *  that reads more must list it here, else it goes stale (tests: delta_page). The pages draw themselves (`A.feedPage`
     *  hands them new data), so only the Terminal and an open dialog read the whole lists. What else a render shows
     *  (graph.json, clicks) sets S.dirty itself. */
    function shownNow() {
      const r = S.route;
      const run = r.id ? S.byId.get(r.id) : null;
      const out = [S.loaded, S.repos.length, S.needs.length, S.termWaiting, S.termQuiet, S.me, new Date(now()).toDateString(),
        ...[r.project, run ? run.project : null].filter(Boolean).map((p) => (usageRepo(p) || {}).repo)];
      if (r.view !== "terminal" && !S.dlg) return out;
      out.push(S.runs, S.repos, S.needs, S.handling, S.slots, S.usage.others, S.usage.total_7d, S.usage.total_1h, S.usage.api);
      return out;
    }

    Object.assign(A, { shownNow, traceLink, handlingByRun, runRow, box, empty, usageRepo, renderTop });
  });
})();

/* ccbridge run board, the one dialog: token details of a run, and the Terminal tab's plans list.
   A part of the app: `B.parts` in order, each called once with the app's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { isStr, isObj, str, runIcon, words, runName, isRunning, liveDur, fmtWhen, fmtTokens, fmtInt, fmtPct,
    cacheHit, tokenParts, liveText, termProject, plansOf, repoPlans, tasksOfPlan, routeHash } = B;
  const NAME_RE = /^(P\d+): ([\s\S]*)$/;
  const WAIT_MS = 400;                  // before it no waiting text: most answers are quicker
  const AHEAD_MS = 40;                  // the fade's first frame is painted so far on, with rows to read in it
  const GROUND_MS = 50;                 // its drawing holds up the fade, so the upper rows are nearly clear before it
  const LATE_MS = 1000;                 // no frame came: the window is hidden
  const BESIDE = ["pointerdown", "mousedown", "click", "dblclick", "contextmenu", "wheel"];
  const HOME_MS = 3000, HOME_WAIT_MS = 30000;      // home.json for the open dialog's questions: Home's own pace
  const OPENED_MS = 600;                // shell.css's fade is over after 0.27 s; 0.3 s later `.m-list` goes

  B.parts.push(function (A) {
    const { env, doc, now, S, $, el, add, anchor, icon, keyed, onClick, morphKids, hold, pollSoon, planBoard } = A;

    // ---- the token details dialog: one, over a dimmed backdrop, outside #page (the page's patcher never touches it);
    // S.dlg = {src: {kind: "run"|"plans", key}, btn: the opener's data-k, from: the page it opened on}. Every render patches its
    // content in place (numbers update, focus stays); navigation to another page closes it.
    let D = null;                                   // {bk, panel} while open
    function pageOfRoute(r) { return [r.view, r.project || "", r.id || ""].join("|"); }
    function openDlg(src, btn) {
      S.dlg = { src, btn, from: pageOfRoute(S.route), fresh: true };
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
        if (src.kind === "plans") firstFrame(D);
      }
      S.dirty = true;
      A.render();
      const asked = src.kind === "plans" && askedOf(src.repo) > 0;       // then its top is what Ve came for, not the first plan
      const x = asked ? null : (src.kind === "plans" ? Array.from(D.panel.querySelectorAll(".dplan"))[0] : null) || dlgFocusables()[0];
      if (x) x.focus(); else D.panel.focus();
      if (D.bk.className !== "dlgbk" && D.panel.getAnimations) {
        for (const a of D.panel.getAnimations({ subtree: true })) a.currentTime = AHEAD_MS;
      }
    }
    /** The plan list opens in three steps, because painting is what takes the time: the first frame has the panel's upper
     *  part alone (`.first.cut`; the rows below it are still faint to nothing), the next one the whole panel, and
     *  GROUND_MS later comes the ground, for which the whole window is painted again. Until then a click or a wheel
     *  beside the panel is caught here, as the ground does it. When the ground comes between a press and its release, the
     *  browser gives the click to the body: so after a press the listeners stay until the next press or the
     *  dialog's end, but for the body alone: a layer over the dialog (the finder) gets its own clicks. `d.end` ends the
     *  steps: after the last one, after LATE_MS in a window that draws no frames, or (`gone`) with the dialog. */
    function firstFrame(d) {
      const raf = env.window && env.window.requestAnimationFrame;
      if (!raf || doc.hidden) return;
      const beside = (ev) => {
        if (over && ev.type === "pointerdown") { all("removeEventListener"); return; }    // a new press: the early one is past
        if (d.bk.contains(ev.target) || (over && ev.target !== doc.body)) return;
        ev.preventDefault();
        ev.stopPropagation();
        if (ev.type === "pointerdown") pressed = true;
        const r = d.panel.getBoundingClientRect();        // its lower part is not there to be hit in the first frame
        const on = ev.clientX >= r.left && ev.clientX < r.right && ev.clientY >= r.top && ev.clientY < r.bottom;
        if (ev.type === "click" && !on) closeDlg(true);
      };
      const all = (does) => { for (const type of BESIDE) doc[does](type, beside, { capture: true, passive: false }); };
      let over = false, pressed = false;
      d.end = (gone) => {
        over = true;
        env.clearTimeout(late);
        if (gone || !pressed) all("removeEventListener");
        d.bk.className = "dlgbk";
      };
      const late = env.setTimeout(() => d.end(), LATE_MS);
      d.bk.className = "dlgbk first cut";
      all("addEventListener");
      raf.call(env.window, () => raf.call(env.window, () => {
        if (over) return;
        d.bk.className = "dlgbk first";
        env.setTimeout(() => d.end(), GROUND_MS);
      }));
    }
    function dropDlg() {
      if (!D) return;
      if (D.bk.parentNode) D.bk.parentNode.removeChild(D.bk);
      if (D.end) D.end(true);
      askOff();
      D = null;
    }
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
    function dlgFocusables() { return D ? Array.from(D.panel.querySelectorAll(".dfoc")).filter((e) => !e.disabled) : []; }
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
    function dlgContent() {
      const src = S.dlg.src;
      if (src.kind === "plans") return focusables(plansContent());
      const out = el("div");
      const r = S.byId.get(src.key) || null;
      const title = r ? runName(r) : src.key;
      const sub = r ? "Run in " + r.project : "Run";
      const t = r ? r.tokens : null;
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
      return out;
    }
    // ---- the questions of the dialog's repository, above its plans. The rows are home.json's, read as Home reads them (its ETag, 3 s)
    // but only while the dialog is open and runs.json, which every page polls, names a question of this repository
    let signs = { needs: null, sent: 0, m: new Map() };
    function askSigns() {
      if (signs.needs !== S.needs || signs.sent !== A.asks.state.sent.size) signs = { needs: S.needs, sent: A.asks.state.sent.size, m: A.asks.byRepo(S.needs) };
      return signs.m;
    }
    /** {n, since} of a repo's questions for the reader, or null (term_repos.js draws them). */
    function asksOf(repo) { return (isObj(repo) && askSigns().get(repo.key)) || null; }
    const askedOf = (key) => (askSigns().get(key) || { n: 0 }).n;
    const ask = { host: null, rows: null, err: false, etag: null, errors: 0, gen: 0, timer: null, on: false };
    const Q = A.asks.view({ document: doc, cls: "dfoc", holds: (e) => !!ask.host && ask.host.contains(e), paint: () => renderDlg(), place: () => S.dlg, again: () => { if (ask.on) { askPoll(); pollSoon(); } } });
    function askOff() {
      ask.gen++;
      if (ask.timer !== null) env.clearTimeout(ask.timer);
      Object.assign(ask, { host: null, rows: null, err: false, etag: null, errors: 0, timer: null, on: false });
    }
    async function askPoll() {
      const gen = ++ask.gen;
      if (ask.timer !== null) env.clearTimeout(ask.timer);
      ask.timer = null;
      await null;                                      // never inside the drawing that began it
      if (gen !== ask.gen) return;
      if (!doc.hidden) {
        try {
          const r = await env.fetch("/api/home.json", { headers: ask.etag ? { "If-None-Match": ask.etag } : {}, cache: "no-store", credentials: "same-origin", redirect: "error" });
          if (r.status !== 304) {
            if (r.status !== 200) throw new Error("HTTP " + r.status);
            const j = JSON.parse(await r.text());
            if (gen !== ask.gen) return;
            if (!isObj(j) || !Array.isArray(j.needs_you)) throw new Error("no list");
            ask.etag = r.headers && r.headers.get ? r.headers.get("ETag") : null;
            ask.rows = j.needs_you.filter((x) => isObj(x) && isStr(x.id) && x.kind === "decision");
            A.asks.heard(j.needs_you);
          }
          if (gen !== ask.gen) return;
          ask.err = false; ask.errors = 0;
        } catch (e) {
          if (gen !== ask.gen) return;
          ask.err = true; ask.errors += 1; ask.etag = null;
        }
      }
      ask.timer = env.setTimeout(askPoll, Math.min(HOME_WAIT_MS, HOME_MS * Math.pow(2, Math.min(4, ask.errors))));
      renderDlg();
    }
    /** The section, or null: this repository asks nothing (any more). Its element stays the same while it is shown, and is
     *  patched here: the open form's field keeps its text, focus, cursor and scroll. */
    function askSection(src) {
      const rows = Q.left(ask.rows).filter((x) => x.term_key === src.repo), named = askedOf(src.repo);
      const told = !!A.asks.state.said && A.asks.state.from === S.dlg;      // the board refused what was sent in this dialog: it stays to be read
      if (!named && !rows.length && !Q.composing() && !told) { if (ask.on) askOff(); return null; }
      if (!ask.on) { ask.on = true; askPoll(); }
      if (ask.rows && !rows.length && !Q.composing() && !told) return null;           // answered elsewhere, runs.json is a poll behind
      if (!ask.host) { ask.host = keyed(el("div", "dask"), "dask"); ask.host._own = true; }
      if (!Q.composing()) {                                                // a syllable is being typed: all stays where it is
        const open = Q.pick(rows), at = now() / 1000, out = el("div");
        add(out, add(el("div", "dsh"), el("span", null, "Needs you"), rows.length || !ask.rows ? el("span", "c", String(rows.length || named)) : null), told ? Q.said() : null);
        if (!ask.rows) out.append(el("div", "hnone", ask.err ? "The board could not read the questions. It tries again." : "Loading…"));
        for (const x of rows) out.append(keyed(Q.row(x, open, at), "q:" + x.id));
        morphKids(ask.host, out);
      }
      if (!ask.host.parentNode) return ask.host;
      const stay = keyed(el("div", "dask"), "dask");
      stay._own = true;
      return stay;
    }
    // ---- the Terminal tab's plans dialog (S.dlg.src = {kind: "plans", key: project, name: the repo's name, plan: the
    // plan whose wave board shows, or null: the list}; S.dlg.fresh: it was just opened, order: its rows'); term_repos.js draws the opener (a repo row's plans button)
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
    /** `fn(d)` and the dialog drawn again after `ms`, when the dialog of now (`d`) is still the open one. */
    function later(ms, fn) {
      const d = S.dlg;
      env.setTimeout(() => { if (d && S.dlg === d) { fn(d); renderDlg(); } }, ms);
    }
    function labelMap(labels) { return Array.isArray(labels) ? new Map(labels.map((x, i) => [x.id, { label: x.label, at: i }])) : null; }
    /** `extra.labels` ([{id, label}], names.plans_order): the names "P<n>: title" known so far, their order is the list's.
     *  `extra.waiting`: an answer with the names is still out (`planNames` brings it). */
    function openPlans(repo, extra) {
      const project = termProject(repo);
      if (!project || !isObj(repo) || !isStr(repo.key)) return;
      openDlg({ kind: "plans", key: project, repo: repo.key, name: str(repo.name) || project, plan: null,
        labels: labelMap(extra && extra.labels), waiting: !!(extra && extra.waiting) }, "tplans:" + repo.key);
      later(WAIT_MS, (d) => { d.slow = true; });
      later(OPENED_MS, (d) => { d.fresh = false; });
    }
    /** The names are there (`labels`), or will not come (null: the board's titles): the same rows in the same order.
     *  `waiting`: these are an earlier question's, the dialog's own is still out. A closed dialog and another
     *  repository's are left alone. */
    function planNames(repo, labels, waiting) {
      if (!S.dlg || S.dlg.src.kind !== "plans" || !isObj(repo) || S.dlg.src.repo !== repo.key) return;
      S.dlg.src = Object.assign({}, S.dlg.src, { labels: labelMap(labels), waiting: !!waiting });
      renderDlg();
    }
    /** The list <-> one plan's board, in the same dialog; the focus moves to the view's first control. */
    function plansView(id) {
      if (!S.dlg || S.dlg.src.kind !== "plans") return;
      const back = S.dlg.src.plan;
      S.dlg.src = Object.assign({}, S.dlg.src, { plan: id });
      S.dlg.fresh = false;                            // the way back is no opening
      S.dlg.slowGraph = null;
      const visit = S.dlg.visit = (S.dlg.visit || 0) + 1;     // a timer of an earlier visit does nothing
      S.dirty = true;
      A.render();
      if (!D) return;
      D.panel.scrollTop = 0;
      const f = id ? Array.from(D.panel.querySelectorAll(".dback"))[0]
        : Array.from(D.panel.querySelectorAll(".dplan")).find((e) => e.getAttribute("data-k") === "pl:" + back);
      if (f) f.focus();
      if (!id) return;
      pollSoon();                                     // its graph.json (graphIds)
      later(WAIT_MS, (d) => { if (d.visit === visit) d.slowGraph = id; });
    }
    /** A plan's shown title: its "P<n>: title" when the Terminal gave labels, else the board's label (runName). */
    function planName(src, p) { const x = src.labels && src.labels.get(p.id); return x ? x.label : runName(p); }
    /** The name in `e`, number and title as two texts that read "P<n>: title". While the number may still come, `before`
     *  (`e`, or the row around it) gets the still bar in its place; without one the title has the whole width. */
    function putName(e, name, waiting, before) {
      const m = NAME_RE.exec(name);
      if (m) return add(e, el("span", "dpn", m[1]), el("span", "dpx", ": "), el("span", "dpl", m[2]));
      if (waiting) {
        const bar = keyed(el("span", "dph"), "dph");
        bar.setAttribute("aria-hidden", "true");
        before.append(bar);
      } else e.className += " nonum";
      return add(e, el("span", "dpl", name));
    }
    function isOpenPlan(p) { return p.open || isRunning(p); }
    /** [the state mark's class, the state in words] */
    function planState(p) {
      if (!isOpenPlan(p)) return [runIcon(p), words(p.status) || "finished"];
      const tasks = tasksOfPlan(S.runs, p), ids = new Set(tasks.map((t) => t.id).concat(p.id));
      if (S.needs.some((n) => ids.has(n.run))) return ["i-need", "needs you"];
      return isRunning(p) || tasks.some(isRunning) ? ["i-run", "running"] : ["i-todo", "open, nothing runs"];
    }
    function stepBar(p) {
      const level = p.total && p.done ? Math.max(1, Math.min(20, Math.floor(20 * p.done / p.total))) : 0;
      const bar = add(el("span", "ubar dpb" + (p.total ? "" : " off")), el("i", "w" + level));
      bar.setAttribute("aria-hidden", "true");
      return bar;
    }
    function planRow(p) {
      const src = S.dlg.src, name = planName(src, p), state = planState(p);
      const b = keyed(el("button", "dplan" + (isOpenPlan(p) ? "" : " past")), "pl:" + p.id);
      b.setAttribute("type", "button");
      b.setAttribute("title", name + " (" + p.id + ")");
      const mark = icon(state[0]);
      mark.setAttribute("title", state[1]);
      b.append(mark);
      const began = el("span", "dpw", fmtWhen(p.created, now()) || "—"), ran = el("span", "dpd", liveDur(p.duration_s, p.open) || "—");
      began.setAttribute("title", "began");
      ran.setAttribute("title", isOpenPlan(p) ? "open for" : "took");
      const shown = putName(el("span", "dpt"), name, src.waiting, b);
      add(b, shown, stepBar(p), el("span", "dps", p.total !== null ? (p.done || 0) + " of " + p.total + " steps" : "—"),
        began, ran, el("span", "dpx", ", " + state[1]));
      onClick(b, () => plansView(p.id));
      return b;
    }
    /** The order at the opening, kept until the dialog is opened again: the last names' own, unknown ones after them in
     *  the board's order. A plan that comes later stands last. */
    function orderOf(src) {
      const at = (id) => { const x = src.labels && src.labels.get(id); return x ? x.at : Infinity; };
      const ids = plansOf(S.runs, src.key, S.repos).map((p) => p.id).sort((a, b) => (at(a) - at(b)) || 0);
      return new Map(ids.map((id, i) => [id, i]));
    }
    function planContent(src, out) {
      const plan = S.byId.get(src.plan) || null;
      const name = plan ? planName(src, plan) : src.plan;
      const back = el("button", "dback", "‹ Plans");
      back.setAttribute("type", "button");
      back.setAttribute("aria-label", "Back to the plans of " + src.name);
      onClick(back, () => plansView(null));
      const title = el("div", "dtitle");
      putName(title, name, src.waiting && plan, title);
      add(out, add(el("div", "dhead"), add(el("div", "dht"), back, el("div", "dmu", src.name), title), closeButton()));
      D.panel.setAttribute("aria-label", src.name + " · " + name);
      if (!plan) { out.append(el("div", "dsec dmu", S.loaded ? "This plan is no longer on the board." : S.dlg.slow ? "Loading…" : "")); return out; }
      const gs = S.graphs.get(plan.id);
      const g = !gs ? undefined : gs.status === "ok" ? gs.g : null;      // undefined: not there yet, null: there is none
      out.append(add(keyed(el("div", "dboard"), "dboard:" + plan.id), ...planBoard(plan, g)));
      if (g === null) {
        out.append(keyed(el("div", "dsec dmu", gs.status === "missing" ? "No wave graph yet (beacon writes graph.json): its tasks in one column."
          : "The wave graph could not be shown (" + words(gs.status) + "): its tasks in one column."), "dnog"));
      }
      return out;
    }
    function plansContent() {
      const src = S.dlg.src;
      const out = el("div");
      if (src.plan) return planContent(src, out);
      D.panel.setAttribute("aria-label", src.name + " · Plans");
      add(out, add(el("div", "dhead"), add(el("div", "dht"), el("div", "dtitle", src.name + " · Plans")), closeButton()));
      add(out, askSection(src));
      if (!S.loaded) { out.append(keyed(el("div", "dsec dmu", S.dlg.slow ? "Loading…" : ""), "dload")); return out; }
      const pl = repoPlans(S.runs, src.key, S.repos);
      if (!pl.open.length && !pl.done.length) {
        out.append(add(keyed(el("div", "dsec dempty"), "dempty"), el("b", null, "No plans for this repo yet"),
          el("span", null, "Ask Claude Code in this repository for a plan: it is listed here as soon as it exists.")));
        return out;
      }
      if (!S.dlg.order) S.dlg.order = orderOf(src);
      const at = (p) => (S.dlg.order.has(p.id) ? S.dlg.order.get(p.id) : Infinity);
      for (const l of [pl.open, pl.done]) l.sort((a, b) => (at(a) - at(b)) || 0);
      const rows = [pl.open, pl.done].map((l) => l.map((p) => p.id).join()).join("|");
      if (S.dlg.rows === undefined) S.dlg.rows = rows;
      else if (S.dlg.rows !== rows) S.dlg.fresh = false;                 // a row that a poll brings never fades in
      const section = (label, list, k) => {
        if (!list.length) return;
        const sec = keyed(el("div", "dpsec" + (S.dlg.fresh ? " m-list" : "")), k);
        add(sec, add(el("div", "dsh"), el("span", null, label), el("span", "c", String(list.length))));
        for (const p of list) sec.append(planRow(p));
        out.append(sec);
      };
      section("Running / open", pl.open, "ds:open");
      section("Finished", pl.done, "ds:done");
      if (pl.more) out.append(keyed(anchor(routeHash({ view: "repo", project: src.key, tab: "plans" }), "dmore",
        pl.more + " older finished plans in Repositories"), "dmore"));
      return out;
    }
    function renderDlg() {
      if (!S.dlg || !D || hold(D.panel, renderDlg)) return;
      const f = doc.activeElement, had = !f || f === doc.body || D.panel.contains(f);      // the body: "Send" was disabled under it
      morphKids(D.panel, dlgContent());
      if (had && !D.panel.contains(doc.activeElement)) D.panel.focus();      // the control that had it went, as "Send" with its question
    }

    Object.assign(A, { pageOfRoute, openDlg, dropDlg, closeDlg, trapTab, openPlanCount, asksOf, openPlans, planNames, renderDlg });
  });
})();

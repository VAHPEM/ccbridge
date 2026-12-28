/* ccbridge board header: "Stop all", "Restart all" and "Pause" / "Continue" at the top right of every tab (Repositories, Terminal, Log), on
   the tabs' line (index.html's #ctl), fed by GET /api/term/control (`webterm_control`: stopall.status() + the orphan plans). Restart
   carries the count of panes waiting for a restore ("Restart all (3)"), the list on hover (title). Stopped: Stop all disabled,
   "Stopped since HH:MM"; stopping / restarting: both disabled, the state said.
   Read on the board's own poll (board_core's tick calls `tick`, at most once per CONTROL_MS; nothing while the page is hidden: the
   board's tick does not run then): no timer of its own. Each button opens an in-page modal dialog (never window.confirm / alert /
   prompt: they block the Claude in Chrome extension): Cancel has the focus, Esc closes, Tab stays inside. Stop: "Do you want to
   stop all?" with the counts of ?preview=stop, what a safe stop waits for and the detached background work -> "Stop all (safe, up to
   N min)" POST {"action": "stop"} (the server's default mode safe) or "Stop now" POST {"action": "stop", "mode": "now"}. While a safe
   stop waits (status "stopping" with stopping.mode "safe"): the header says "Stopping… mm:ss left" (repainted on every board poll)
   and what still runs (title); Stop all offers only "Stop now", Restart all cancels the stop. Restart: what comes back
   (?preview=restart) and the orphan plans, a checkbox each (checked when suggested) -> POST {"action": "restart", "adopt": [checked
   plan ids]}. Results show in the dialog. The calls go through board_repo_dialog.js's makeApi. Every server text goes in with
   textContent. Under node (`module` defined) the logic is exported for tests/test_web_control.py; in the page it is window.ccbControl. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const R = node ? require("./redraw.js") : window.ccbRedraw;
  const RD = node ? require("./board_repo_dialog.js") : window.ccbRepoDialog;
  const PP = node ? require("./control_people.js") : window.ccbControlPeople;       // without it: no "pause this person"
  const URL = "/api/term/control";
  const CONTROL_MS = 5000;                 // at most one status read per 5 s, on the board's poll (2.5 s; no own timer)
  const SHOW_MAX = 30;                     // lines per list in a dialog
  const isStr = (v) => typeof v === "string";
  const arr = (v) => (Array.isArray(v) ? v.filter((x) => x !== null && x !== undefined) : []);
  const cut = (v, n) => (isStr(v) ? v.slice(0, n) : "");
  const two = (n) => (n < 10 ? "0" : "") + n;

  /** An ISO time -> "HH:MM" (local), "" when unreadable. */
  function hhmm(iso) {
    const t = isStr(iso) ? Date.parse(iso) : NaN;
    if (!isFinite(t)) return "";
    const d = new Date(t);
    return two(d.getHours()) + ":" + two(d.getMinutes());
  }
  /** An ISO time -> "11 Dec HH:MM" ("" when unreadable). */
  function when(iso) {
    const t = isStr(iso) ? Date.parse(iso) : NaN;
    if (!isFinite(t)) return "";
    const d = new Date(t);
    return d.getDate() + " " + ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getMonth()] + " " + hhmm(iso);
  }
  /** A repo path -> its folder name. */
  const repoName = (p) => { const s = cut(p, 400).replace(/\/+$/, ""); return s.slice(s.lastIndexOf("/") + 1) || s || "?"; };
  /** A pane item -> its name: "repo pane N" (Claude Code); an Eureka pane (7, `e:<owner>`): the server's `display`
   *  (eureka_names: "Eureka P17 · REQ-43: …"), else "repo Eureka pane N"; no repo and pane: "" ; else the raw key. */
  function paneName(x) {
    x = x && typeof x === "object" ? x : {};
    const p = x.pane, m = isStr(p) ? /^e:.*\/p(\d+)$/.exec(p) : null, has = isStr(x.repo) && x.repo !== "";
    if ((p === 7 || (isStr(p) && p.startsWith("e:"))) && isStr(x.display) && x.display.trim()) return cut(x.display, 200);
    const num = Number.isInteger(p) ? p : m ? m[1] : null, eu = m !== null || p === 7;
    if (num === null) return isStr(p) && p ? (has ? repoName(x.repo) + " " : "") + cut(p, 80) : has ? repoName(x.repo) : "";
    return (has ? repoName(x.repo) + " " : "") + (eu ? "Eureka pane " : "pane ") + num;
  }
  const plural = (n, one, many) => n + " " + (n === 1 ? one : many);

  /** status()["waiting"] -> ["repo pane N: why"]. */
  function waitingLines(st) {
    return arr(st && st.waiting).filter((x) => typeof x === "object").map((x) => [paneName(x), cut(x.why, 200)].filter(Boolean).join(": "));
  }

  /** A safe stop's status part (status()["stopping"] with mode "safe") or null. */
  const safeOf = (st) => (st && st.state === "stopping" && st.stopping && typeof st.stopping === "object" && st.stopping.mode === "safe" ? st.stopping : null);
  /** Seconds -> "m:ss". */
  const mmss = (s) => Math.floor(s / 60) + ":" + two(s % 60);
  /** A safe stop's seconds left at `nowMs` (its deadline_ts, else left_s as read), null when unknown. */
  function leftS(sf, nowMs) {
    if (typeof sf.deadline_ts === "number" && isFinite(sf.deadline_ts) && typeof nowMs === "number") return Math.max(0, Math.ceil(sf.deadline_ts - nowMs / 1000));
    return Number.isInteger(sf.left_s) ? Math.max(0, sf.left_s) : null;
  }
  /** What a safe stop still waits for -> ["what: why"]. */
  const runningLines = (rows) => arr(rows).filter((x) => typeof x === "object").map((x) => [cut(x.what, 160), cut(x.why, 200)].filter(Boolean).join(": "));

  /** The header's look from the last status read (null: none yet) and its error ("locked": no Terminal login); `nowMs`:
   *  the clock for a safe stop's countdown. */
  function headView(st, err, nowMs) {
    if (!st || typeof st !== "object") {
      const why = err === "locked" ? "The Terminal login is over. " + RD.LOCKED
        : err ? "Stop all / Restart all: " + err : "Reading the state…";
      return { label: "", cls: "ctl", stop: false, restart: false, restartText: "Restart all", stopTitle: why, restartTitle: why,
        pause: false, pauseText: "Pause", pauseTitle: why };
    }
    const state = isStr(st.state) ? st.state : "running";
    const wait = waitingLines(st);
    const view = { label: "", cls: "ctl", stop: true, restart: true, restartText: wait.length ? "Restart all (" + wait.length + ")" : "Restart all",
      stopTitle: "Stop every job, Claude Code and Eureka pane, merge batch, lab VM and detached background work, keeping their work; nothing starts until Restart all",
      restartTitle: wait.length ? "Waiting for a restore:\n" + wait.slice(0, SHOW_MAX).join("\n") + (wait.length > SHOW_MAX ? "\n…" : "")
        : "Start again what Stop all stopped and what did not come back after a boot",
      pause: true, pauseText: "Pause", pauseTitle: "Pause all work: jobs, merge runs and background work stop, panes stay open; Continue brings it back" };
    pauseView(st, view);
    if (state === "stopped") {
      const at = hhmm(st.since);
      Object.assign(view, { label: at ? "Stopped since " + at : "Stopped", cls: "ctl stopped", stop: false,
        stopTitle: "Stopped" + (isStr(st.by) && st.by ? " by " + cut(st.by, 60) : "") + (at ? " since " + at : "") + "; Restart all starts again" });
    } else if (safeOf(st)) {
      const sf = safeOf(st), left = leftS(sf, nowMs), run = runningLines(sf.running);
      const still = run.length ? "Still running:\n" + run.slice(0, SHOW_MAX).join("\n") + (run.length > SHOW_MAX ? "\n…" : "") : "Nothing busy is left";
      Object.assign(view, { label: "Stopping…" + (left === null ? "" : " " + mmss(left) + " left"), cls: "ctl busy",
        stopTitle: "Safe stop under way: each stops at the end of its turn, the rest at the deadline. Stop now cuts the wait.\n" + still,
        restartTitle: "Cancel the safe stop: start again what it stopped; what it has not stopped yet runs on.\n" + still });
    } else if (state === "stopping" || state === "restarting") {
      Object.assign(view, { label: state === "stopping" ? "Stopping…" : "Restarting…", cls: "ctl busy", stop: false, restart: false });
    }
    if (state !== "running") {                         // Stop all / Restart all own these states: Pause waits
      view.pause = false;
      view.pauseTitle = state === "stopped" ? "Stopped by Stop all: Restart all starts again" : "Wait for the stop / restart to end";
    }
    const nr = notrecLines(st);
    if (nr.length) view.stopTitle += "\n" + NOTREC_HELP + "\n" + nr.slice(0, SHOW_MAX).join("\n") + (nr.length > SHOW_MAX ? "\n…" : "");
    if (err) view.label = (view.label ? view.label + " · " : "") + (err === "locked" ? "login needed" : "state not read");
    return view;
  }

  /** What a pause brings back (pause.status().stopped) -> ["job j (task t)", "merge repo", ...]. */
  function pausedLines(p) {
    const s = p && p.stopped && typeof p.stopped === "object" ? p.stopped : {};
    const o = (x) => (x && typeof x === "object" ? x : {});
    return arr(s.jobs).map((j) => "job " + cut(o(j).name || o(j).job, 120) + (cut(o(j).task, 120) ? " (task " + cut(o(j).task, 120) + ")" : ""))
      .concat(arr(s.merge).map((m) => "merge run " + cut(o(m).name || repoName(o(m).repo), 120)))
      .concat(arr(s.bg).map((b) => cut(o(b).name, 160) || "background work"));
  }
  /** The pause part of the header (st.pause; missing: Pause stays, nothing said). A pause by hand wins over a game's hold. */
  function pauseView(st, view) {
    const p = st.pause && typeof st.pause === "object" ? st.pause : null;
    if (!p) { view.pause = false; view.pauseTitle = "Pause is not available on this board"; return; }
    const app = p.app && typeof p.app === "object" ? p.app : null;
    if (p.paused === true) {
      const at = hhmm(p.since), lines = pausedLines(p);
      view.pauseText = "Continue";
      if (!view.label) view.label = at ? "Paused since " + at : "Paused";
      view.cls = "ctl paused";
      view.pauseTitle = "Paused" + (isStr(p.by) && p.by ? " by " + cut(p.by, 60) : "") + (at ? " since " + at : "") + ". Continue brings back:\n" +
        (lines.length ? lines.slice(0, SHOW_MAX).join("\n") + (lines.length > SHOW_MAX ? "\n…" : "") : "nothing was running");
    } else if (app && cut(app.name, 80)) {
      const until = hhmm(app.until);
      if (app.open === true) view.label = "Held: " + cut(app.name, 80) + " is open";
      else if (until) view.label = "Held until " + until;
      if (view.label) { view.cls = "ctl held"; view.pauseTitle += "\n" + (cut(p.held, 300) || "Held while " + cut(app.name, 80) + " is open"); }
    }
  }

  /** {jobs, panes, merge, vms} -> ["2 jobs", "3 Claude Code / Eureka panes", ...] (zero counts left out). */
  function countLines(s, restart) {
    s = s && typeof s === "object" ? s : {};
    const out = [];
    const n = (k) => arr(s[k]).length;
    if (n("jobs")) out.push(plural(n("jobs"), "job", "jobs"));
    if (n("panes")) out.push(plural(n("panes"), "Claude Code / Eureka pane", "Claude Code / Eureka panes"));
    if (n("merge")) out.push(restart ? plural(n("merge"), "merge runner", "merge runners") : plural(n("merge"), "merge batch", "merge batches"));
    if (n("vms")) out.push(plural(n("vms"), "lab VM", "lab VMs"));
    if (n("bg")) out.push(plural(n("bg"), "background job", "background jobs"));
    return out;
  }
  /** The detail lines of a {jobs, panes, merge, vms}: one per item, panes waiting since the boot say so. */
  function itemLines(s, st) {
    s = s && typeof s === "object" ? s : {};
    const at = (x) => (x && typeof x === "object" ? cut(x.repo, 1000) + "#" + String(x.pane) : "");   // by place, not name
    const why = new Map(arr(st && st.waiting).map((x) => [at(x), cut(x.why, 200)]));
    const out = [];
    for (const j of arr(s.jobs)) out.push("job " + cut(j.job, 80) + (cut(j.task, 120) ? " (task " + cut(j.task, 120) + ")" : ""));
    for (const p of arr(s.panes)) { const k = at(p); out.push(paneName(p) + (why.has(k) ? ": did not come back (" + (why.get(k) || "waiting") + ")" : "")); }
    for (const m of arr(s.merge)) out.push(Number.isInteger(m.queued)    // a runner Restart all starts: queue, how much waits
      ? "merge runner " + repoName(m.repo) + (cut(m.queue, 80) ? " (queue " + cut(m.queue, 80) + ", " : " (") + m.queued + " queued)"
      : "merge " + repoName(m.repo) + (cut(m.batch, 80) ? " batch " + cut(m.batch, 80) : ""));
    for (const v of arr(s.vms)) out.push("VM " + cut(String(v), 80));
    for (const b of arr(s.bg)) if (typeof b === "object") out.push(cut(b.what, 200) || (b.label ? "launchd job " + cut(b.label, 120) : "background process " + cut(String(b.pid), 20)));
    return out;
  }
  /** launchd jobs found under a ccbridge path that no pane or job started by the launch log: listed, never stopped. */
  const NOTREC_HELP = "Found, not started by ccbridge by record: not stopped (a launchctl submit made inside a script is not recorded either):";
  function notrecLines(x) {
    return arr(x && x.notrec).filter((b) => typeof b === "object").map((b) => cut(b.what, 200) || "launchd job " + cut(b.label, 120));
  }
  /** An orphan plan's line: title, repo, owner, last seen. */
  function orphanLine(o) {
    const seen = when(o.last_seen);
    return (cut(o.title, 160) || cut(o.plan, 80)) + " · " + repoName(o.repo) + " · owner " + (cut(o.owner, 60) || "none") +
      " · last seen " + (seen || "never");
  }
  const orphansOf = (st) => arr(st && st.orphans).filter((o) => typeof o === "object" && isStr(o.plan) && o.plan);

  /** env: document, fetch, setTimeout, clearTimeout, host (#ctl; null: nothing shown), now() (ms), api (tests; default RD.makeApi(fetch)). */
  function createControl(env) {
    const doc = env.document;
    const api = env.api || RD.makeApi(env.fetch);
    const now = () => (env.now ? env.now() : Date.now());
    const S = { st: null, came: null, err: "", busy: false, at: -Infinity, dlg: null }, hold = R.holdOf(env);
    const el = (tag, cls, text) => {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    };
    const button = (cls, text, fn) => {
      const b = el("button", cls, text);
      b.setAttribute("type", "button");
      b.addEventListener("click", (ev) => { if (ev && ev.stopPropagation) ev.stopPropagation(); if (!b.disabled) fn(b); });
      return b;
    };
    const host = env.host || null;
    const label = el("span", "ctlstate");
    const bPause = button("ctlb", "Pause", (b) => (S.st && S.st.pause && S.st.pause.paused === true ? runContinue(b) : openDialog("pause", b)));
    const bStop = button("ctlb", "Stop all", (b) => openDialog("stop", b));
    const bRestart = button("ctlb", "Restart all", (b) => openDialog("restart", b));
    if (host) host.replaceChildren(label, bPause, bStop, bRestart);

    function paint() {
      if (!host) return;
      const v = headView(S.st, S.err, now());
      if (host.className !== v.cls) host.className = v.cls;
      if (label.textContent !== v.label) label.textContent = v.label;
      if (bRestart.textContent !== v.restartText) bRestart.textContent = v.restartText;
      if (bPause.textContent !== v.pauseText) bPause.textContent = v.pauseText;
      bPause.disabled = !v.pause;
      bPause.setAttribute("title", v.pauseTitle);
      bPause.setAttribute("aria-label", v.pauseText + (v.label ? ". " + v.label : ""));
      bStop.disabled = !v.stop;
      bRestart.disabled = !v.restart;
      bStop.setAttribute("title", v.stopTitle);
      bRestart.setAttribute("title", v.restartTitle);
    }
    const errOf = (e) => (e && e.status === 401 ? "locked" : String(e && e.message || e).slice(0, 200));
    /** One status read, from the board's poll; `force`: now (after an action). */
    function tick(force) {
      if (!host || doc.hidden || S.busy) return Promise.resolve();
      const t = now();
      if (!force && t - S.at < CONTROL_MS) { if (safeOf(S.st)) paint(); return Promise.resolve(); }   // the countdown
      Object.assign(S, { busy: true, at: t });
      return api("GET", URL).then((j) => { S.came = { st: j && typeof j === "object" ? j : null, err: "" }; },
        (e) => { const err = errOf(e); S.came = { st: err === "locked" ? null : S.st, err }; })
        .then(() => { S.busy = false; take(); });
    }
    /** The state too waits for the end of a press: the click does what the button said when it was pressed. */
    function take() {
      if (S.came && !hold(host, take)) { Object.assign(S, S.came, { came: null }); paint(); }
    }

    // ---- the dialog
    function closeDlg() {
      const d = S.dlg;
      if (!d) return;
      S.dlg = null;
      if (d.bk.parentNode) d.bk.parentNode.removeChild(d.bk);
      try { if (d.opener && d.opener.focus) d.opener.focus(); } catch (e) { /* no focus */ }
    }
    /** Keys while a dialog is open (board.js's keydown calls it first): Esc closes, Tab stays inside, the rest of the
     *  page sees no key. -> true when a dialog took it. */
    function key(e) {
      const d = S.dlg;
      if (!d) return false;
      if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); closeDlg(); return true; }
      if (e.key !== "Tab") return true;
      const f = d.checks.map((x) => x.cb).concat([d.no, d.now, d.ok]).filter((x) => x && x.parentNode && !x.disabled);
      const i = f.indexOf(doc.activeElement);
      if (!f.length || i < 0 || (e.shiftKey ? i === 0 : i === f.length - 1)) {
        if (e.preventDefault) e.preventDefault();
        const to = !f.length ? null : e.shiftKey ? f[f.length - 1] : f[0];
        try { if (to) to.focus(); } catch (x) { /* no focus */ }
      }
      return true;
    }
    function list(lines, cls) {
      const ul = el("ul", cls || "ctllist");
      for (const l of lines.slice(0, SHOW_MAX)) { const li = el("li", null, l); li.setAttribute("title", l); ul.append(li); }   // cut on screen: whole on hover
      if (lines.length > SHOW_MAX) ul.append(el("li", "ctlmu", "… " + (lines.length - SHOW_MAX) + " more"));
      return ul;
    }
    function errLines(errs, into) {
      const e = arr(errs).map((x) => cut(String(x), 300));
      if (e.length) into.append(el("p", "ctlerr", e.length === 1 ? "Error:" : "Errors:"), list(e, "ctllist ctlerr"));
    }
    function warnLines(warns, into) {                    // non-fatal (e.g. macOS refused Automation: VMs not looked at)
      const w = arr(warns).map((x) => cut(String(x), 400));
      if (w.length) into.append(el("p", "ctlwarn", w.length === 1 ? "Note:" : "Notes:"), list(w, "ctllist ctlwarn"));
    }
    async function openDialog(kind, opener) {
      if (S.dlg) closeDlg();
      const stop = kind === "stop", pz = kind === "pause";
      const bk = el("div", "dlgbk ctlbk");
      const box = el("div", "dlg ctldlg");
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-modal", "true");
      const title = stop ? "Do you want to stop all?" : pz ? "Pause all work?" : "Restart all?";
      box.setAttribute("aria-label", title);
      const body = el("div", "ctlbody");
      body.append(el("p", "ctlmu", "Reading what it would " + (stop || pz ? "stop" : "start") + "…"));
      const row = el("div", "trow ctlrow");
      const d = { kind, bk, box, opener, body, checks: [] };
      const no = button("tb", "Cancel", () => { if (S.dlg === d) closeDlg(); });
      const safe = stop && safeOf(S.st);                  // a safe stop waits already: only Stop now is left
      const ok = button("tb " + (stop ? "tok ctldanger" : "tok"), pz ? "Pause now" : stop ? (safe ? "Stop now" : "Stop all (safe, up to 5 min)") : "Restart all",
        () => send(d, safe ? "now" : "safe"));
      const nowB = stop && !safe ? button("tb ctldanger", "Stop now", () => send(d, "now")) : null;
      ok.disabled = true;
      if (nowB) nowB.disabled = true;
      Object.assign(d, { no, ok, now: nowB });
      row.append(no);
      if (nowB) row.append(nowB);
      row.append(ok);
      box.append(el("h2", "ctlt", title), body, row);
      bk.append(box);
      S.dlg = d;
      doc.body.append(bk);
      try {
        if (pz) { box.setAttribute("tabindex", "-1"); box.focus(); }   // an Enter before the preview is in must not hit Cancel
        else no.focus();
      } catch (e) { /* no focus */ }
      let j = null;
      try { j = await api("GET", URL + "?preview=" + kind); } catch (e) {
        if (S.dlg !== d) return d;
        body.replaceChildren(el("p", "ctlerr", errOf(e) === "locked"
          ? "The Terminal login is over. " + RD.LOCKED
          : "Could not read what it would " + (stop || pz ? "stop" : "start") + ": " + errOf(e)));
        no.textContent = "Close";
        return d;
      }
      if (S.dlg !== d) return d;
      if (j && typeof j === "object") { S.st = j; S.err = ""; paint(); }
      const pre = j && j.preview && typeof j.preview === "object" ? j.preview : {};
      body.replaceChildren();
      if (pz) fillPause(d, pre); else if (stop) fillStop(d, pre, safeOf(j)); else fillRestart(d, pre, j);
      if (PP) PP.rows(d, j && j.people, { el, button, api, errOf, url: URL, open: () => S.dlg === d });
      const g = typeof pre.grace_min === "number" && isFinite(pre.grace_min) && pre.grace_min >= 0 ? Math.round(pre.grace_min * 10) / 10 : 5;
      if (stop && !safe) ok.textContent = "Stop all (safe, up to " + g + " min)";
      const blocked = pz ? headView(S.st, "", now()) : null;
      if (blocked && !blocked.pause) {                     // stopped meanwhile (another window, CLI): nothing to pause
        d.body.append(el("p", "ctlerr", blocked.pauseTitle));
        return d;
      }
      ok.disabled = false;
      if (nowB) nowB.disabled = false;
      if (pz) { try { ok.focus(); } catch (e) { /* no focus */ } }   // Pause now: click, Enter
      return d;
    }
    /** {jobs, merge, bg} counts -> ["2 jobs", "1 merge run", "3 background jobs"] (zero left out). */
    function pauseCounts(c) {
      c = c && typeof c === "object" ? c : {};
      const n = (k) => (Number.isInteger(c[k]) && c[k] > 0 ? c[k] : 0);
      const out = [];
      if (n("jobs")) out.push(plural(n("jobs"), "job", "jobs"));
      if (n("merge")) out.push(plural(n("merge"), "merge run", "merge runs"));
      if (n("bg")) out.push(plural(n("bg"), "background job", "background jobs"));
      return out;
    }
    function fillPause(d, pre) {
      const c = pauseCounts(pre.counts), k = pre.counts, errs = arr(pre.errors).length > 0;
      const known = k && typeof k === "object" && ["jobs", "merge", "bg"].every((x) => Number.isInteger(k[x]));
      d.body.append(el("p", null, c.length ? "It pauses " + c.join(", ") + ", keeping their work." :
        known && !errs ? "Nothing runs now." : "Could not read what it would pause."),
        el("p", "ctlmu", "Panes stay open. Continue brings everything back."));
      if (cut(pre.note, 300)) d.body.append(el("p", "ctlmu", cut(pre.note, 300)));
      errLines(pre.errors, d.body);
    }
    /** Continue: no question, the result in a dialog the way Restart all shows it. */
    async function runContinue(opener) {
      if (S.dlg) closeDlg();
      const bk = el("div", "dlgbk ctlbk"), box = el("div", "dlg ctldlg"), body = el("div", "ctlbody"), row = el("div", "trow ctlrow");
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-modal", "true");
      box.setAttribute("aria-label", "Continue");
      const d = { kind: "continue", bk, box, opener, body, checks: [], ok: null, now: null };
      d.no = button("tb", "Close", () => { if (S.dlg === d) closeDlg(); });
      body.append(el("p", "ctlmu", "Continuing…"));
      row.append(d.no);
      box.append(el("h2", "ctlt", "Continue"), body, row);
      bk.append(box);
      S.dlg = d;
      doc.body.append(bk);
      try { d.no.focus(); } catch (e) { /* no focus */ }
      let r = null, err = "";
      try { r = await api("POST", URL, { action: "continue" }); } catch (e) { err = errOf(e) === "locked" ? "the Terminal login is over. " + RD.LOCKED : errOf(e); }
      S.at = -Infinity;
      tick(true);
      if (S.dlg !== d) return d;
      const out = el("div", "ctlres");
      if (err) out.append(el("p", "ctlerr", "Continue failed: " + err));
      else {
        r = r || {};
        const st = arr(r.started).map((x) => cut(String(x), 300)), wa = arr(r.waiting).map((x) => cut(String(x), 300));
        out.append(el("p", null, "Started: " + (st.length ? st.length : "nothing") + "."));
        if (st.length) out.append(list(st));
        const ru = arr(r.running).map((x) => cut(String(x), 300));
        if (ru.length) out.append(el("p", "ctlmu", "Running already:"), list(ru, "ctllist ctlmu"));
        if (wa.length) out.append(el("p", "ctlmu", "Waiting:"), list(wa, "ctllist ctlmu"));
        if (cut(r.note, 300)) out.append(el("p", "ctlmu", cut(r.note, 300)));
        errLines(r.errors, out);
      }
      body.replaceChildren(out);
      return d;
    }
    function fillStop(d, pre, sf) {
      if (sf) {                                           // a safe stop waits: what still runs, Stop now cuts it
        const run = runningLines(sf.running);
        d.body.append(el("p", null, "A safe stop is under way" + (sf.deadline ? " (forced at " + hhmm(sf.deadline) + ")" : "") +
          ". Stop now stops what still runs at once (the turn in flight is lost)."));
        if (run.length) d.body.append(el("p", "ctlmu", "Still running:"), list(run));
        return;
      }
      const c = countLines(pre.stopped, false);
      d.body.append(el("p", null, c.length ? "It stops " + c.join(", ") + ", keeping their files and sessions (at most the turn in flight is lost)."
        : "Nothing runs now."), el("p", "ctlmu", "Shell panes keep running. Until Restart all, nothing starts: no job, pane or merge batch."),
        el("p", "ctlmu", "Safe: new starts are locked at once; each job and pane stops at the end of its turn and background work gets time to save; what still runs at the limit is stopped. Stop now: everything at once."));
      const items = itemLines(pre.stopped, null);
      if (items.length) d.body.append(list(items));
      const busy = runningLines(pre.busy);
      if (busy.length) d.body.append(el("p", "ctlmu", "A safe stop waits for:"), list(busy, "ctllist ctlmu"));
      const nr = notrecLines(pre);
      if (nr.length) d.body.append(el("p", "ctlmu", NOTREC_HELP), list(nr, "ctllist ctlmu"));
      errLines(pre.errors, d.body);
      warnLines(pre.warnings, d.body);
    }
    function fillRestart(d, pre, st) {
      const c = countLines(pre.started, true);
      d.body.append(el("p", null, c.length ? "It starts " + c.join(", ") + "." : "Nothing to start again."));
      const items = itemLines(pre.started, st);
      if (items.length) d.body.append(list(items));
      const sk = arr(pre.skipped).filter((x) => typeof x === "object").map((x) => cut(x.what, 160) + ": " + cut(x.why, 200));
      if (sk.length) d.body.append(el("p", "ctlmu", "Not started:"), list(sk, "ctllist ctlmu"));
      errLines(pre.errors, d.body);
      warnLines(pre.warnings, d.body);
      const orph = orphansOf(st);
      if (!orph.length) { d.body.append(el("p", "ctlmu", "No orphan plans.")); return; }
      d.body.append(el("p", null, "Orphan plans (their orchestrator is gone): each checked one is handed to an orchestrator."));
      const ul = el("ul", "ctllist ctlorph");
      for (const o of orph.slice(0, SHOW_MAX)) {
        const cb = el("input", "ctlcb");
        cb.setAttribute("type", "checkbox");
        cb.checked = o.suggest === true;
        cb.addEventListener("click", (ev) => { if (ev && ev.stopPropagation) ev.stopPropagation(); });
        const lab = el("label", "ctlorphl");
        lab.append(cb, el("span", null, orphanLine(o)));
        const li = el("li");
        li.append(lab);
        ul.append(li);
        d.checks.push({ plan: o.plan, title: cut(o.title, 160) || o.plan, cb });
      }
      d.body.append(ul);
    }
    async function send(d, mode) {
      if (S.dlg !== d) return;
      const stop = d.kind === "stop", pz = d.kind === "pause";
      const body = pz ? { action: "pause" } : !stop ? { action: "restart", adopt: d.checks.filter((x) => x.cb.checked).map((x) => x.plan) }
        : mode === "now" ? { action: "stop", mode: "now" } : { action: "stop" };
      d.ok.disabled = true;
      if (d.now) d.now.disabled = true;
      for (const x of d.checks) x.cb.disabled = true;
      d.ok.textContent = pz ? "Pausing…" : stop ? "Stopping…" : "Restarting…";
      try { d.no.focus(); } catch (e) { /* no focus */ }
      let r = null, err = "";
      try { r = await api("POST", URL, body); } catch (e) { err = errOf(e) === "locked" ? "the Terminal login is over. " + RD.LOCKED : errOf(e); }
      S.at = -Infinity;                                   // a read in flight now: the next board poll reads again
      tick(true);
      if (S.dlg !== d) return;
      d.ok.parentNode.removeChild(d.ok);
      if (d.now && d.now.parentNode) d.now.parentNode.removeChild(d.now);
      d.no.textContent = "Close";
      const out = el("div", "ctlres");
      if (err) out.append(el("p", "ctlerr", (pz ? "Pause failed: " : stop ? "Stop all failed: " : "Restart all failed: ") + err));
      else if (pz) showPaused(out, r || {});
      else showResult(out, r || {}, stop, d.checks);
      d.body.replaceChildren(out);
    }
    function showPaused(out, r) {
      const c = pauseCounts(r.counts), errs = arr(r.errors).length > 0;
      if (!r.pause || r.pause.paused !== true) out.append(el("p", "ctlerr", "Not paused" + (c.length ? " (" + c.join(", ") + " stopped)" : "") + "."));
      else out.append(el("p", null, "Paused: " + (c.length ? c.join(", ") : errs ? "nothing could be stopped" : "nothing running") + "."));
      if (cut(r.note, 300)) out.append(el("p", "ctlmu", cut(r.note, 300)));
      errLines(r.errors, out);
    }
    function showResult(out, r, stop, checks) {
      const what = stop ? r.stopped : r.started;
      const c = countLines(what, !stop);
      if (r.cancelled === true) out.append(el("p", null, "The safe stop under way was cancelled: what it had not stopped yet runs on."));
      out.append(el("p", null, (stop ? "Stopped: " : "Started: ") + (c.length ? c.join(", ") : "nothing") + "."));
      const sf = stop && r.stopping && typeof r.stopping === "object" ? r.stopping : null;
      if (sf) {
        const run = runningLines(sf.running);
        out.append(el("p", null, "Stopping: " + plural(run.length, "still runs", "still run") + ", each stopped at the end of its turn" +
          (sf.deadline ? ", the rest at " + hhmm(sf.deadline) : "") + "."));
        if (run.length) out.append(list(run, "ctllist ctlmu"));
      }
      const items = itemLines(what, null);
      if (items.length) out.append(list(items));
      const sk = arr(r.skipped).filter((x) => typeof x === "object").map((x) => cut(x.what, 160) + ": " + cut(x.why, 200));
      if (sk.length) out.append(el("p", "ctlmu", "Not started:"), list(sk, "ctllist ctlmu"));
      errLines(r.errors, out);
      warnLines(r.warnings, out);
      const title = new Map(checks.map((x) => [x.plan, x.title]));
      const hs = arr(r.handoffs).filter((x) => typeof x === "object").map((h) => (title.get(h.plan) || cut(h.plan, 80)) + ": " +
        (h.ok === true ? "handed to " + repoName(h.repo) + (Number.isInteger(h.pane) ? " pane " + h.pane : "") : "not handed") +
        (cut(h.why, 200) ? " (" + cut(h.why, 200) + ")" : ""));
      if (hs.length) out.append(el("p", null, "Orphan plans:"), list(hs));
    }
    paint();
    return { tick, key, paint, open: openDialog, close: closeDlg, state: S, host };
  }

  const mod = { createControl, pausedLines, headView, countLines, itemLines, waitingLines, orphanLine, hhmm, runningLines, notrecLines, NOTREC_HELP, CONTROL_MS, URL };
  if (node) module.exports = mod; else window.ccbControl = mod;
})();

/* ccbridge run board, constants, type checks, ids and links, status words, dates, token numbers. First of the board files (index.html
   lists them in order): it makes the shared object `B` (window.ccbBoard; under node this module's exports). */
(function () {
  "use strict";
  const B = { parts: [] };                     // the shared object: pure logic, and the app's parts in order
  if (typeof module !== "undefined" && module.exports) module.exports = B; else window.ccbBoard = B;

  const RUN_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
  const PROB_ID_RE = /^[A-Za-z0-9.]{1,64}$/;
  const WAVE_RE = /^\s*P\d+\s*:\s*wave\s+(\d+)\s*:/i;
  const STEP_PREFIX_RE = /^\s*P\d+\s*:\s*/i;
  const WAVE_PREFIX_RE = /^\s*wave\s+\d+\s*:\s*/i;
  const HREF_RE = /^#\/[A-Za-z0-9._~%!*'()\/?=&-]*$/;
  // the one address outside the board: a task's trace in Langfuse (`tracetree.annotate`)
  const TRACE_RE = /^https?:\/\/[A-Za-z0-9.:\[\]-]+(\/[A-Za-z0-9._~-]+)*\/traces\/[0-9a-f]{32}$/;
  const POLL_MS = 2500;
  const LIVE_POLL_MS = 1000;     // while a run runs: its changes show within ~1 s of the server's data (~0.5 ms a poll)
  const LIVE_QUIET = 5;          // unchanged runs polls in a row that end the live pace (a stale "running": review F4)
  const REQ_ID_RE = /^REQ-[0-9]{1,9}$/;
  const GOAL_ID_RE = /^G-[0-9]{1,9}$/;
  const IDEA_ID_RE = /^I-[0-9]{1,9}$/;
  const IDEA_STATES = ["parked", "promoted", "dropped"];
  const GOAL_EXITS = ["research", "build"];
  const MAX_BACKOFF_MS = 30000;
  const MAX_RUNS = 5000;
  const PAGE_ROWS = 20;
  const HOME_ROWS = 8;                  // home: repositories per page (key `page`)
  const COL_MAX = 6;           // boxes per wave sub-column: a longer wave wraps into more sub-columns
  const CLI_HINT_RE = /`|\bccbridge\s/;
  // the attributes the DOM patcher (morph) copies from a freshly built element to the one in the document: the same
  // fixed names the builders set (never on*, style, src); href only ever comes from anchor() behind safeHref
  const MORPH_ATTRS = ["class", "role", "title", "href", "type", "data-k", "aria-label", "aria-hidden", "aria-expanded",
    "aria-current", "aria-haspopup", "tabindex", "disabled", "value", "target", "rel"];
  const KINDS = ["plan", "task", "review"];
  const SIDES = ["all", "running", "needs", "claude", "noplan"];
  // NEED kinds; `who` says whose they are: only "ve" items are "Needs you", the rest is Claude's (the orchestrator's) queue
  const NEED_KINDS = { question: "Question", verify: "Verify", proposal: "Proposed problem", finish: "Ready to finish",
    job_ended: "Job ended", decision: "Decision", audit_followup: "Token audit follow-up" };
  // status -> icon class (ccbridge run statuses and beacon node statuses, ~/labhand/beacon/board.py)
  const ICON = {
    done: "ok", verified: "ok", running: "run", in_progress: "run", starting: "run", queued: "queue", new: "queue",
    waiting: "queue", needs_orchestrator: "need", pending_verification: "need", proposed: "need", review: "need",
    failed: "bad", failed_to_start: "bad", dead_end: "bad", lost: "bad", abandoned: "skip", superseded: "skip",
    stopped: "skip", blocked: "skip", todo: "todo", plan: "todo",
    waiting_req: "queue", held: "queue", inconclusive: "inc",       // inconclusive: settled, not done (amber)
  };
  const NODE_WORD = { todo: "todo", in_progress: "in progress", pending_verification: "awaiting verification",
    done: "done", dead_end: "dead end", blocked: "blocked", superseded: "superseded", abandoned: "abandoned",
    proposed: "proposed", inconclusive: "inconclusive" };
  const CLOSED_RUN = new Set(["done", "abandoned"]);

  const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  const isStr = (x) => typeof x === "string";
  const isObj = (x) => x !== null && typeof x === "object" && !Array.isArray(x);
  const str = (x, d) => (isStr(x) ? x : (d === undefined ? "" : d));
  const count = (x) => (typeof x === "number" && Number.isFinite(x) && x >= 0 ? Math.floor(x) : null);
  const num = (x) => (typeof x === "number" && Number.isFinite(x) ? x : null);
  const byPid = (a, b) => a.localeCompare(b, "en", { numeric: true });

  function validRunId(id) { return isStr(id) && RUN_ID_RE.test(id); }
  function validProblemId(id) { return isStr(id) && PROB_ID_RE.test(id); }
  function validProject(p) {
    return isStr(p) && p.length > 0 && p.length <= 128 && p !== "." && p !== ".." && !/[\/\\\u0000-\u001f\u007f]/.test(p);
  }
  function iconClass(status) { return "i-" + (isStr(status) && hasOwn(ICON, status) ? ICON[status] : "todo"); }
  function runIcon(r) {
    if (r.job && /^(running|starting)$/.test(r.job.state)) return "i-run";
    if (r.kind === "plan" && r.open) return "i-run";
    return iconClass(r.status);
  }
  function words(s) { return str(s).replace(/_/g, " "); }
  /** A run's status word: a task waiting for an Eureka REQ names it. */
  function statusWord(r) { return r.status === "waiting_req" ? "chờ " + (r.after_req || "REQ") : words(r.status); }
  /** A node's status word: a done checklist problem is "verified". */
  function nodeWord(n) {
    if (n.kind === "problem" && n.status === "done") return "verified";
    return hasOwn(NODE_WORD, n.status) ? NODE_WORD[n.status] : words(n.status) || "unknown";
  }
  function parseWave(title) {
    if (!isStr(title)) return null;
    const m = WAVE_RE.exec(title);
    return m ? parseInt(m[1], 10) : null;
  }
  /** Titles drop the `P<n>:` and `wave <k>:` prefixes. */
  function stripTitle(t) {
    const s = str(t).replace(STEP_PREFIX_RE, "").replace(WAVE_PREFIX_RE, "");
    return s || str(t);
  }
  /** A run's name as the board shows it: `names.label` from runs.json ("P3 · T2: <title>"; `repo`: a view mixing
   *  repos, "ccbridge P3 · T2: <title>"), never made here; an older server without labels: its title. */
  function runName(r, repo) {
    if (!r) return "";
    const l = repo ? r.label_repo : r.label;
    return isStr(l) && l ? l : stripTitle(r.title) || str(r.id);
  }
  /** A ledger node's short name in run `r` (a plan's step S<n>, a task's checklist problem C<n>: runs.json `steps`),
   *  else its id. */
  function nodeName(r, id) {
    const s = r && r.steps && hasOwn(r.steps, id) ? r.steps[id] : null;
    return isStr(s) && s ? s : str(id);
  }
  function runApi(id) { return validRunId(id) ? "/api/run/" + encodeURIComponent(id) + ".json" : null; }
  /** runs.json's `trace` -> the address, or null. */
  function traceHref(h) { return isStr(h) && TRACE_RE.test(h) ? h : null; }
  function safeHref(h) { return isStr(h) && (HREF_RE.test(h) || TRACE_RE.test(h)); }
  /** The pause before the next poll: the backoff after failures, else LIVE_POLL_MS while a run runs (`live`), else POLL_MS. */
  function nextDelay(errors, live) {
    return errors > 0 ? Math.min(MAX_BACKOFF_MS, POLL_MS * Math.pow(2, errors)) : live ? LIVE_POLL_MS : POLL_MS;
  }
  function timeOf(iso) { const t = Date.parse(str(iso)); return Number.isFinite(t) ? t : 0; }
  function isRunning(r) { return r.status === "running" || !!(r.job && /^(running|starting)$/.test(r.job.state)); }
  function planOf(r) { return r.plan || r.inferred_plan || null; }

  // ---- formatting (local time; `now` in ms)
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const pad2 = (n) => (n < 10 ? "0" : "") + n;
  function fmtDur(s) {
    s = count(s);
    if (s === null) return "";
    if (s < 60) return s + "s";
    if (s < 3600) return Math.floor(s / 60) + "m";
    if (s < 86400) return Math.floor(s / 3600) + "h " + pad2(Math.floor((s % 3600) / 60)) + "m";
    return Math.floor(s / 86400) + "d " + Math.floor((s % 86400) / 3600) + "h";
  }
  /** An open run's duration / elapsed time comes in whole minutes (rounded down): under one is "<1m", not "0s". */
  function liveDur(s, open) { const n = count(s); return open && n !== null && n < 60 ? "<1m" : fmtDur(n); }
  function dayDiff(t, now) {
    const a = new Date(t); const b = new Date(now);
    const da = Date.UTC(a.getFullYear(), a.getMonth(), a.getDate());
    const db = Date.UTC(b.getFullYear(), b.getMonth(), b.getDate());
    return Math.round((db - da) / 86400000);
  }
  /** A point in time: "today 08:48", "yesterday 23:00", "Nov 18" (another year: "Nov 18 2025"). */
  function fmtWhen(iso, now) {
    const t = typeof iso === "number" ? iso : timeOf(iso);
    if (!t) return "";
    const d = new Date(t);
    const hm = pad2(d.getHours()) + ":" + pad2(d.getMinutes());
    const dd = dayDiff(t, now);
    if (dd === 0) return "today " + hm;
    if (dd === 1) return "yesterday " + hm;
    const md = MONTHS[d.getMonth()] + " " + d.getDate();
    return d.getFullYear() === new Date(now).getFullYear() ? md : md + " " + d.getFullYear();
  }
  /** How long ago: "just now", "5 min ago", "3 h ago", "yesterday", "4 days ago", then the date. */
  function fmtAgo(iso, now) {
    const t = timeOf(iso);
    if (!t) return "";
    const s = Math.max(0, Math.floor((now - t) / 1000));
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + " min ago";
    const dd = dayDiff(t, now);
    if (dd === 0) return Math.floor(s / 3600) + " h ago";
    if (dd === 1) return "yesterday";
    if (dd < 7) return dd + " days ago";
    return fmtWhen(t, now);
  }
  function fmtCtx(n) {
    n = count(n);
    if (n === null) return "";
    if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
    if (n >= 1000) return Math.round(n / 1000) + "k";
    return String(n);
  }
  /** Token counts: 1.4B / 404M / 8.2k / 950 (one decimal under 10, none above; 999.96k reads 1.0M). */
  function fmtTokens(n) {
    n = num(n);
    if (n === null) return "";
    const units = [[1e9, "B"], [1e6, "M"], [1e3, "k"]];
    for (let i = 0; i < units.length; i++) {
      const [div, suf] = units[i];
      if (Math.abs(n) < div) continue;
      const v = n / div;
      let t = v.toFixed(1);
      if (Math.abs(Number(t)) >= 10) t = String(Math.round(v));
      if (Math.abs(Number(t)) >= 1000 && i > 0) return fmtTokens(Math.sign(n) * units[i - 1][0]);
      return t + suf;
    }
    const r = Math.round(n);
    return Math.abs(r) >= 1000 ? "1.0k" : String(r);
  }
  const TOKEN_KEYS = ["input", "cache_write", "cache_read", "output"];
  /** runs.json's tokens object -> {input, cache_write, cache_read, output, total, usd, sessions} or null. */
  function normTokens(x) {
    if (!isObj(x)) return null;
    const t = {};
    for (const k of TOKEN_KEYS) t[k] = count(x[k]) || 0;
    const tot = count(x.total);
    t.total = tot !== null ? tot : TOKEN_KEYS.reduce((a, k) => a + t[k], 0);
    t.usd = Math.max(0, num(x.usd) || 0);
    t.sessions = count(x.sessions) || 0;
    return t;
  }
  /** runs.json's `live` (Claude Code's own metrics while a job runs) -> {total, usd, active_s, refused, models} or null. */
  function normLive(x) {
    if (!isObj(x) || count(x.total) === null) return null;
    const models = Object.entries(isObj(x.models) ? x.models : {}).filter(([k, n]) => /^[a-z]{1,12}$/.test(k) && count(n))
      .map(([k, n]) => ({ kind: k, n: count(n) })).sort((a, b) => b.n - a.n);
    return { total: count(x.total), usd: Math.max(0, num(x.usd) || 0), active_s: count(x.active_s) || 0,
      refused: count(x.refused) || 0, models };
  }
  /** The live figures as text: "live 1.2M · $3.40", `full`: with active time, refused edits and models too. */
  function liveText(l, full) {
    const out = ["live " + fmtTokens(l.total), "$" + l.usd.toFixed(2)];
    if (full) {
      out.push("active " + (l.active_s < 60 ? l.active_s + " s" : Math.round(l.active_s / 60) + " min"));
      out.push(l.refused + (l.refused === 1 ? " edit refused" : " edits refused"));
      for (const m of l.models) out.push(m.kind + " " + fmtTokens(m.n));
    }
    return out.join(" · ");
  }
  const TOKEN_LABEL = { input: "Input", cache_write: "Cache write", cache_read: "Cache read", output: "Output" };
  /** 1234567 -> "1,234,567" (the details dialog's exact count under the compact one). */
  function fmtInt(n) {
    n = num(n);
    return n === null ? "" : String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }
  /** A share 0..1 -> "0.4%" / "12%" / "100%" (one decimal under 10). */
  function fmtPct(x) {
    x = num(x);
    if (x === null) return "";
    const v = Math.max(0, Math.min(1, x)) * 100;
    return (v < 10 && v > 0 ? v.toFixed(1).replace(/\.0$/, "") : String(Math.round(v))) + "%";
  }
  /** cache_read / (input + cache_write + cache_read), or null without any input side. */
  function cacheHit(t) {
    if (!t) return null;
    const d = t.input + t.cache_write + t.cache_read;
    return d > 0 ? t.cache_read / d : null;
  }
  /** The details dialog's four counters: [{key, label, n, share, pct, level 0..20}] (share of the total). */
  function tokenParts(t) {
    if (!t) return [];
    const sum = TOKEN_KEYS.reduce((a, k) => a + t[k], 0);
    return TOKEN_KEYS.map((k) => {
      const share = sum > 0 ? t[k] / sum : 0;
      return { key: k, label: TOKEN_LABEL[k], n: t[k], share, pct: fmtPct(share),
        level: t[k] > 0 ? Math.max(1, Math.round(share * 20)) : 0 };
    });
  }
  const ALERT_CHIP = { cache: "low cache reuse", burn: "burning fast" };
  function normAlert(a) {
    if (!isObj(a) || !hasOwn(ALERT_CHIP, a.kind) || !isStr(a.text) || !a.text) return null;
    return { kind: a.kind, level: str(a.level, "warn") || "warn", text: a.text.slice(0, 200), value: num(a.value) };
  }
  /** What to do about an alert, under its text in the details dialog. */
  const ALERT_ADVICE = {
    cache: "Use fewer, longer sessions and avoid idling past the prompt cache lifetime (about 5 minutes), so each "
      + "turn re-reads the cached context instead of writing it again.",
    burn: "Check this repository's running jobs; rotate (end and resume) sessions whose context per turn is large, "
      + "since every turn re-reads that whole context.",
  };
  /** The Token usage box's rows: repos with tokens in the 7 days, largest first, top `n`, each with a bar level
   *  0..20 scaled to the largest. */
  function usageRows(repos, n) {
    const rows = repos.filter((x) => x.tokens_7d && x.tokens_7d.total > 0)
      .map((x) => ({ project: x.project, total: x.tokens_7d.total }))
      .sort((a, b) => b.total - a.total || a.project.localeCompare(b.project)).slice(0, n || 6);
    const max = rows.length ? rows[0].total : 1;
    return rows.map((r) => Object.assign(r, { level: Math.max(1, Math.round((r.total * 20) / max)) }));
  }
  /** 14 activity counts -> bar levels 0..10 (0 only for an empty day). */
  function sparkLevels(act) {
    const max = Math.max(1, ...act);
    return act.map((v) => (v > 0 ? Math.max(1, Math.round((v * 10) / max)) : 0));
  }
  function progressText(r, unit) {
    if (r.total === null) return "";
    return (r.done === null ? 0 : r.done) + " of " + r.total + " " + unit;
  }
  function shortHome(p) { return str(p).replace(/^\/(Users|home)\/[^\/]+\//, "~/"); }

  Object.assign(B, { REQ_ID_RE, GOAL_ID_RE, IDEA_ID_RE, IDEA_STATES, GOAL_EXITS, MAX_RUNS, PAGE_ROWS, HOME_ROWS,
    COL_MAX, CLI_HINT_RE, MORPH_ATTRS, KINDS, SIDES, NEED_KINDS, CLOSED_RUN, hasOwn, isStr, isObj, str, count, num,
    byPid, validRunId, validProblemId, validProject, iconClass, runIcon, words, statusWord, nodeWord, parseWave,
    POLL_MS, LIVE_QUIET, stripTitle, runName, nodeName, runApi, safeHref, traceHref, nextDelay, timeOf, isRunning, planOf, fmtDur, liveDur, fmtWhen, fmtAgo, fmtCtx,
    fmtTokens, normTokens, normLive, liveText, fmtInt, fmtPct, cacheHit, tokenParts, ALERT_CHIP, normAlert, ALERT_ADVICE, usageRows,
    sparkLevels, progressText, shortHome });
})();

/* ccbridge run board: one page app for every repo's runs (home, repo history, plan wave graph, task steps), fed by
   the graph server's read-only JSON API (/api/runs.json, /api/run/<id>.json). Plain ES2020, no build step, no
   external resources. Every text from the data goes into the DOM with textContent / setAttribute on fixed attribute
   names: workers may have read hostile samples. Under node (`module` defined) createApp and the pure logic are
   exported for tests/test_web_board.py instead of booting. */
(function () {
  "use strict";

  // ---------------------------------------------------------------- pure logic (exported for the node tests)
  const RUN_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
  const PROB_ID_RE = /^[A-Za-z0-9.]{1,64}$/;
  const WAVE_RE = /^\s*P\d+\s*:\s*wave\s+(\d+)\s*:/i;
  const STEP_PREFIX_RE = /^\s*P\d+\s*:\s*/i;
  const WAVE_PREFIX_RE = /^\s*wave\s+\d+\s*:\s*/i;
  const HREF_RE = /^#\/[A-Za-z0-9._~%!*'()\/?=&-]*$/;
  const POLL_MS = 2500;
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
    "aria-current", "aria-haspopup", "tabindex", "disabled"];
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
  function runApi(id) { return validRunId(id) ? "/api/run/" + encodeURIComponent(id) + ".json" : null; }
  function safeHref(h) { return isStr(h) && HREF_RE.test(h); }
  function nextDelay(errors) { return errors > 0 ? Math.min(MAX_BACKOFF_MS, POLL_MS * Math.pow(2, errors)) : POLL_MS; }
  function timeOf(iso) { const t = Date.parse(str(iso)); return Number.isFinite(t) ? t : 0; }

  // ---- eureka.json (docs/design/EUREKA.md, Board plan)
  function reqId(x) { return isStr(x) && REQ_ID_RE.test(x) ? x : null; }
  /** eureka.json -> {goals, reqs, ideas}; null for any other shape (the panel is then hidden). `ideas` and a
   *  goal's `exit` may be missing. Idempotent. */
  function normalizeEureka(doc) {
    if (!isObj(doc) || !Array.isArray(doc.goals) || !Array.isArray(doc.reqs)) return null;
    const rows = (list, re) => list.filter((x) => isObj(x) && isStr(x.id) && re.test(x.id) && validProject(x.project));
    const pair = (x) => (isObj(x) ? x : {});
    return {
      goals: rows(doc.goals, GOAL_ID_RE).map((g) => ({ id: g.id, project: g.project, title: str(g.title) || g.id,
        state: str(g.state) || "unknown", exit: GOAL_EXITS.includes(g.exit) ? g.exit : null })),
      reqs: rows(doc.reqs, REQ_ID_RE).map((r) => ({ id: r.id, project: r.project, kind: str(r.kind),
        state: str(r.state) || "unknown", verdict: str(r.verdict) || null, question: str(r.question),
        budget: { sessions: count(pair(r.budget).sessions), usd: num(pair(r.budget).usd) },
        usage: { sessions: count(pair(r.usage).sessions) || 0, usd: num(pair(r.usage).usd) || 0 },
        waiting_tasks: (Array.isArray(r.waiting_tasks) ? r.waiting_tasks : []).filter(validRunId),
        needs_ack: r.needs_ack === true })),
      ideas: rows(Array.isArray(doc.ideas) ? doc.ideas : [], IDEA_ID_RE).filter((i) => IDEA_STATES.includes(i.state))
        .map((i) => ({ id: i.id, project: i.project, text: str(i.text), state: i.state, req: reqId(i.req) })),
    };
  }
  /** One project's goals, REQs and ideas. */
  function eurekaFor(project, doc) {
    const d = normalizeEureka(doc) || { goals: [], reqs: [], ideas: [] };
    const mine = (x) => x.project === project;
    return { goals: d.goals.filter(mine), reqs: d.reqs.filter(mine), ideas: d.ideas.filter(mine) };
  }
  /** `3/6 · $4.10/$20`: sessions and usd used / budget ("?" for a budget the file does not give). */
  function budgetText(r) {
    const b = r.budget;
    const cap = b.usd === null ? "?" : (Number.isInteger(b.usd) ? String(b.usd) : b.usd.toFixed(2));
    return r.usage.sessions + "/" + (b.sessions === null ? "?" : b.sessions) + " · $" + r.usage.usd.toFixed(2) + "/$" + cap;
  }
  /** The home row's count: "Eureka: 1 goal · 2 REQs · 1 idea" (parked ideas only), "" when there is none. */
  function eurekaCount(project, doc) {
    const e = eurekaFor(project, doc);
    const n = (k, word) => (k ? k + " " + word + (k === 1 ? "" : "s") : "");
    const parked = e.ideas.filter((i) => i.state === "parked").length;
    const parts = [n(e.goals.length, "goal"), n(e.reqs.length, "REQ"), n(parked, "idea")].filter(Boolean);
    return parts.length ? "Eureka: " + parts.join(" · ") : "";
  }

  // ---- runs.json (Contract B v2)
  function normalizeRun(r) {
    if (!isObj(r) || !validRunId(r.id)) return null;
    const kind = KINDS.includes(r.kind) ? r.kind : "task";
    const links = {};
    if (kind === "plan" && isObj(r.links)) {
      for (const k of Object.keys(r.links)) if (validProblemId(k) && validRunId(r.links[k])) links[k] = r.links[k];
    }
    const job = isObj(r.job) ? { id: str(r.job.id), state: str(r.job.state), elapsed_s: count(r.job.elapsed_s) } : null;
    const status = str(r.status, "unknown") || "unknown";
    const plan = validRunId(r.plan) ? r.plan : null;
    return {
      id: r.id, kind, title: str(r.title) || r.id, status,
      open: typeof r.open === "boolean" ? r.open : !CLOSED_RUN.has(status),
      project: validProject(r.project) ? r.project : "other", repo: str(r.repo), worktree: r.worktree === true,
      labels: (Array.isArray(r.labels) ? r.labels : []).filter((l) => isStr(l) && l && l.length <= 40).slice(0, 8),
      plan, inferred_plan: !plan && validRunId(r.inferred_plan) ? r.inferred_plan : null, links,
      done: count(r.done), total: count(r.total), q: count(r.q), v: count(r.v), p: count(r.p), job, ctx: count(r.ctx),
      queued_reason: isStr(r.queued_reason) && r.queued_reason ? r.queued_reason : null,
      created: str(r.created), updated: str(r.updated), finished: str(r.finished, null) || null,
      duration_s: count(r.duration_s), tokens: normTokens(r.tokens),
      req: reqId(r.req), after_req: reqId(r.after_req),
    };
  }
  function normalizeRepo(x) {
    if (!isObj(x) || !validProject(x.project)) return null;
    const act = (Array.isArray(x.activity) ? x.activity : []).map((v) => count(v) || 0).slice(-14);
    while (act.length < 14) act.unshift(0);
    const plans = (Array.isArray(x.active_plans) ? x.active_plans : []).filter((p) => isObj(p) && validRunId(p.id))
      .map((p) => ({ id: p.id, title: str(p.title) || p.id, done: count(p.done), total: count(p.total) }));
    const lr = isObj(x.last_run) && validRunId(x.last_run.id)
      ? { id: x.last_run.id, title: str(x.last_run.title) || x.last_run.id, status: str(x.last_run.status) } : null;
    return { project: x.project, repo: str(x.repo), runs: count(x.runs) || 0, running: count(x.running) || 0,
      needs: count(x.needs) || 0, waiting_on_orchestrator: count(x.waiting_on_orchestrator) || 0, updated: str(x.updated), active_plans: plans, last_run: lr, activity: act,
      tokens: normTokens(x.tokens), tokens_7d: normTokens(x.tokens_7d), tokens_24h: normTokens(x.tokens_24h),
      tokens_1h: normTokens(x.tokens_1h),
      panes: normTokens(x.panes), panes_7d: normTokens(x.panes_7d),
      alerts: (Array.isArray(x.alerts) ? x.alerts : []).map(normAlert).filter(Boolean).slice(0, 4),
      audit: normAudit(x.audit) };
  }
  /** A repo's token audit (README "Token audit"; null: never audited): last audit, its signals, cooldown, auto_off. */
  function normAudit(a) {
    if (!isObj(a)) return null;
    const t = (v) => (isStr(v) && v ? v.slice(0, 300) : null);
    return { last: t(a.last_audit), status: t(a.last_status), analysis: t(a.last_analysis),
      signals: (Array.isArray(a.signals) ? a.signals : []).filter((v) => isStr(v) && /^[a-z_]{1,40}$/.test(v)).slice(0, 12),
      cooldown_s: count(a.cooldown_left_s) || 0, auto_off: t(a.auto_off), blocked: t(a.blocked), note: t(a.note),
      ask_ve: count(a.ask_ve) || 0, enabled: a.enabled !== false };
  }
  /** The audit's lines in the repo's token dialog. */
  function auditLines(a) {
    const out = [a.last ? "Last audit " + a.last + (a.status ? " (" + a.status + ")" : "") : "No audit worker yet"];
    if (a.analysis) out.push("Last analysis " + a.analysis);
    out.push("Signals: " + (a.signals.length ? a.signals.join(", ") : "none"));
    if (a.cooldown_s > 0) out.push("Cooldown: " + Math.floor(a.cooldown_s / 3600) + " h " + Math.floor(a.cooldown_s % 3600 / 60) + " min left");
    if (!a.enabled) out.push("Token audits are off (config token_audit)");
    else if (a.auto_off) out.push("Automatic audits OFF: " + a.auto_off);
    else if (a.blocked) out.push("No new audit: " + a.blocked);
    if (a.ask_ve > 0) out.push(a.ask_ve + " item(s) wait for Ve (nothing is installed without his yes)");
    if (a.note) out.push(a.note);
    return out;
  }
  function normalizeNeed(x) {
    if (!isObj(x) || !validRunId(x.run)) return null;
    return { run: x.run, project: validProject(x.project) ? x.project : "other",
      kind: hasOwn(NEED_KINDS, x.kind) ? x.kind : "question", node: validProblemId(x.node) ? x.node : null,
      text: str(x.text) || "needs you", who: x.who === "ve" ? "ve" : "orchestrator" };   // no `who`: never an alarm
  }
  function uniq(list) {
    const seen = new Set();
    return list.filter((r) => r && !seen.has(r.id) && seen.add(r.id));
  }
  /** Repos derived from the runs, for an answer that has none. */
  function deriveRepos(runs) {
    const m = new Map();
    for (const r of runs) {
      let x = m.get(r.project);
      if (!x) {
        x = { project: r.project, repo: r.repo, runs: 0, running: 0, needs: 0, waiting_on_orchestrator: 0, updated: "", active_plans: [],
          last_run: { id: r.id, title: r.title, status: r.status }, activity: new Array(14).fill(0),
          tokens: null, tokens_7d: null, tokens_24h: null, tokens_1h: null, panes: null, panes_7d: null, alerts: [], audit: null };
        m.set(r.project, x);
      }
      x.runs++;
      if (isRunning(r)) x.running++;
      if (timeOf(r.updated) > timeOf(x.updated)) x.updated = r.updated;
      if (r.kind === "plan" && r.open) x.active_plans.push({ id: r.id, title: r.title, done: r.done, total: r.total });
    }
    return [...m.values()].sort((a, b) => timeOf(b.updated) - timeOf(a.updated));
  }
  /** runs.json -> {runs, repos, needs (Ve's), handling (Claude's), slots, generated}; throws on a body that is not the
   *  contract's shape. */
  function normalizeRuns(doc) {
    if (!isObj(doc) || !Array.isArray(doc.runs)) throw new Error("malformed runs.json");
    const runs = uniq(doc.runs.slice(0, MAX_RUNS).map(normalizeRun))
      .sort((a, b) => timeOf(b.created) - timeOf(a.created));
    const seen = new Set();
    const repos = Array.isArray(doc.repos)
      ? doc.repos.map(normalizeRepo).filter((x) => x && !seen.has(x.project) && seen.add(x.project)) : deriveRepos(runs);
    const all = (Array.isArray(doc.needs) ? doc.needs : []).map(normalizeNeed).filter(Boolean);
    const needs = all.filter((n) => n.who === "ve");
    const handling = all.filter((n) => n.who !== "ve");
    const sl = isObj(doc.slots) ? doc.slots : {};
    const u = isObj(doc.usage) ? doc.usage : {};
    return { runs, repos, needs, handling, slots: { running: count(sl.running), max: count(sl.max) },
      generated: num(doc.generated), termWaiting: count(doc.terminal_waiting), usage: { total_7d: normTokens(u.total_7d), total_1h: normTokens(u.total_1h),
        others: (Array.isArray(u.other_repos) ? u.other_repos : []).map(normalizeRepo)    // known repos without runs
          .filter((x) => x && !seen.has(x.project) && seen.add(x.project)) } };
  }
  /** graph.json -> the parts the page shows; tolerant of missing keys. */
  function normalizeGraph(j) {
    const g = isObj(j) ? j : {};
    const nodes = (Array.isArray(g.nodes) ? g.nodes : []).filter((n) => isObj(n) && isStr(n.id) && n.id).map((n) => ({
      id: n.id, kind: str(n.kind), parent: isStr(n.parent) && n.parent && n.parent !== n.id ? n.parent : null,
      title: str(n.title) || n.id, status: str(n.status, "unknown") || "unknown", source: str(n.source),
      rationale: str(n.rationale), reason: str(n.reason), assumption: str(n.assumption), candidate: str(n.candidate),
      remaining: (Array.isArray(n.remaining) ? n.remaining : []).filter(isStr),
      evidence: (Array.isArray(n.evidence) ? n.evidence : []).filter(isObj).map((e) => ({
        id: count(e.id), summary: str(e.summary), ref: str(e.ref), dup: count(e.dup), kind: str(e.kind),
        ts: num(e.ts), content: str(e.content), truncated: e.truncated === true })),
    }));
    const questions = (Array.isArray(g.questions) ? g.questions : []).filter(isObj).map((q) => ({
      id: count(q.id), kind: str(q.kind), node: str(q.node, null) || null, question: str(q.question) }));
    const events = (Array.isArray(g.events) ? g.events : []).filter(isObj).map((e) => ({
      ts: num(e.ts), actor: str(e.actor) || "beacon", op: str(e.op), node: str(e.node, null) || null,
      verdict: str(e.verdict), why: str(e.why) }));
    const stops = (Array.isArray(g.stops) ? g.stops : []).filter(isObj).map((s) => ({
      ts: num(s.ts), said: str(s.said), verdict: str(s.verdict), reply: str(s.reply) }));
    return { title: str(g.title), nodes, questions, events, stops, paused: g.paused === true };
  }

  // ---- relations
  function isRunning(r) { return r.status === "running" || !!(r.job && /^(running|starting)$/.test(r.job.state)); }
  function planOf(r) { return r.plan || r.inferred_plan || null; }
  /** A plan's tasks: linked from a step, or naming it as plan / inferred_plan; newest first. */
  function tasksOfPlan(runs, plan) {
    const linked = new Set(Object.values(plan.links));
    return runs.filter((r) => r.kind !== "plan" && (linked.has(r.id) || planOf(r) === plan.id));
  }
  function problemsOf(g) { return g ? g.nodes.filter((n) => n.kind === "problem" && !n.parent) : []; }
  function childrenOf(g, id) { return g ? g.nodes.filter((n) => n.parent === id && n.id !== id) : []; }
  /**
   * The plan's job graph: one column per wave (from the step titles `P<n>: wave <k>: ...`), steps with no wave in a
   * "No wave" column. Tasks that no step links are not a column: see unlinkedTasks (a section below the graph).
   */
  function waveColumns(plan, g, runs) {
    const byId = new Map(runs.map((r) => [r.id, r]));
    const waves = new Map();
    const noWave = [];
    for (const n of problemsOf(g).slice().sort((a, b) => byPid(a.id, b.id))) {
      const tid = plan.links[n.id] || null;
      const step = { pid: n.id, title: stripTitle(n.title), status: n.status, taskId: tid, task: tid ? byId.get(tid) || null : null };
      const w = parseWave(n.title);
      if (w === null) noWave.push(step);
      else { if (!waves.has(w)) waves.set(w, []); waves.get(w).push(step); }
    }
    const cols = [...waves.keys()].sort((a, b) => a - b).map((w) => ({ label: "Wave " + w, steps: waves.get(w), tasks: [] }));
    if (noWave.length) cols.push({ label: "No wave", steps: noWave, tasks: [] });
    return cols;
  }
  /**
   * How the plan page lays out its steps. No step with a wave label: `grid` holds every step in plan order (a
   * wrapping grid, no columns). With waves: `cols` are the wave columns and `loose` the steps without a wave (a
   * wrapped row "Steps without a wave" below the graph, never a column). No graph: one "Tasks" column of the plan's
   * tasks. Every column is cut into sub-columns of at most COL_MAX boxes when drawn (chunk).
   */
  function planLayout(plan, g, runs) {
    if (!g) return { grid: null, cols: [{ label: "Tasks", steps: [], tasks: tasksOfPlan(runs, plan) }], loose: [] };
    const cols = waveColumns(plan, g, runs);
    const waved = cols.filter((c) => c.label !== "No wave");
    const loose = cols.length > waved.length ? cols[cols.length - 1].steps : [];
    if (!waved.length) return { grid: loose.length ? loose : null, cols: [], loose: [] };
    return { grid: null, cols: waved, loose };
  }
  /** `list` cut into pieces of at most `n` (at least one piece, maybe empty). */
  function chunk(list, n) {
    const out = [];
    for (let i = 0; i < list.length; i += n) out.push(list.slice(i, i + n));
    return out.length ? out : [[]];
  }
  /** Tasks of the plan (by `plan` or `inferred_plan`) that no step of it links: shown below the wave graph. */
  function unlinkedTasks(plan, runs) {
    const linked = new Set(Object.values(plan.links));
    return tasksOfPlan(runs, plan).filter((r) => !linked.has(r.id));
  }
  const DONE_PLANS = 10;                // the plans dialog: finished plans shown (most recent first)
  /** The board's project of a Terminal repo ({key, name, path}): its folder's basename, as runs.json names it. */
  function termProject(repo) {
    const p = str(repo && repo.path).replace(/\/+$/, "");
    const base = p ? p.slice(p.lastIndexOf("/") + 1) : "";
    return validProject(base) ? base : (repo && validProject(repo.name) ? repo.name : (repo && validProject(repo.key) ? repo.key : null));
  }
  /** A repo's plans for the Terminal tab's plans dialog: open / running ones, then the DONE_PLANS most recent
   *  finished ones (`more`: how many finished ones are left out); each list most recent first. */
  function repoPlans(runs, project) {
    const all = runs.filter((r) => r.kind === "plan" && r.project === project)
      .sort((a, b) => timeOf(b.created) - timeOf(a.created));
    const done = all.filter((r) => !r.open && !isRunning(r));
    return { open: all.filter((r) => r.open || isRunning(r)), done: done.slice(0, DONE_PLANS), more: Math.max(0, done.length - DONE_PLANS) };
  }
  function needsByRun(needs) {
    const m = new Map();
    for (const n of needs) m.set(n.run, (m.get(n.run) || 0) + 1);
    return m;
  }
  function matchText(hay, q) {
    const t = str(q).trim().toLowerCase();
    if (!t) return true;
    const h = hay.filter(isStr).join(" ").toLowerCase();
    return t.split(/\s+/).every((w) => h.includes(w));
  }
  function runMatches(r, q) { return matchText([r.title, r.id, r.status, r.kind].concat(r.labels), q); }
  /** One repo's run list after the sidebar choice, the Status / Kind / Plan filters and the text filter. */
  function repoRuns(runs, needs, route, handling) {
    const nb = needsByRun(needs);
    const hb = needsByRun(handling || []);
    return runs.filter((r) => r.project === route.project).filter((r) => {
      if (route.side === "running" && !isRunning(r)) return false;
      if (route.side === "needs" && !nb.get(r.id)) return false;
      if (route.side === "claude" && !hb.get(r.id)) return false;
      if (route.side === "noplan" && (r.kind === "plan" || planOf(r))) return false;
      if (route.status && r.status !== route.status) return false;
      if (route.kind && r.kind !== route.kind) return false;
      if (route.plan === "none" && (r.kind === "plan" || planOf(r))) return false;
      if (route.plan && route.plan !== "none" && planOf(r) !== route.plan && r.id !== route.plan) return false;
      return runMatches(r, route.q);
    });
  }
  function sideCounts(runs, needs, project, handling) {
    const mine = runs.filter((r) => r.project === project);
    const nb = needsByRun(needs);
    const hb = needsByRun(handling || []);
    return { all: mine.length, running: mine.filter(isRunning).length, needs: mine.filter((r) => nb.get(r.id)).length,
      noplan: mine.filter((r) => r.kind !== "plan" && !planOf(r)).length, plans: mine.filter((r) => r.kind === "plan").length,
      needItems: needs.filter((n) => n.project === project).length, claude: mine.filter((r) => hb.get(r.id)).length };
  }
  /** A NEED as a plain sentence from its kind and the run's title; the raw `text` (often a CLI hint) is the tooltip. */
  function needSentence(n, title) {
    const t = stripTitle(title) || n.run;
    const node = n.node ? " " + n.node : "";
    switch (n.kind) {
      case "question": return "Question waiting" + (node ? " on" + node : "") + ": " + t;
      case "verify": return "Verify" + node + ": " + t;
      case "proposal": return "Proposed problem" + node + ": " + t;
      case "finish": return "Ready to finish: " + t;
      case "job_ended": return "Job ended: " + t;
      case "decision": return "Your decision: " + t;
      default: return "Waiting: " + t;
    }
  }
  /** An item of Claude's queue as a quiet plain sentence (the run's title goes on the line under it). */
  function handlingSentence(n) {
    const node = n.node ? " " + n.node : "";
    switch (n.kind) {
      case "finish": return "Ready to merge — Claude is checking it";
      case "question": return "Claude answers a worker question";
      case "verify": return "Claude verifies" + (node || " a candidate");
      case "proposal": return "Proposed problem" + node + " waits for Claude";
      case "job_ended": return "Job ended — Claude decides the next step";
      case "audit_followup": return "Token audit: waiting for this repo's orchestrator";   // `held`: nobody has started it
      default: return "Claude is handling it";
    }
  }
  /** The neutral chip on a run row whose only open items are Claude's. */
  function handlingChip(kinds) {
    const all = (kind) => kinds.length > 0 && kinds.every((k) => k === kind);
    return all("finish") ? "ready to merge" : all("audit_followup") ? "waiting for orchestrator" : "Claude reviewing";
  }
  function isCliHint(text) { return CLI_HINT_RE.test(str(text)); }
  /** One page of a list (pages from 1, clamped) and the pager's entries: numbers and "…" for long ranges. */
  function pageOf(list, page, size) {
    const n = size || PAGE_ROWS;
    const pages = Math.max(1, Math.ceil(list.length / n));
    const cur = Math.min(Math.max(1, page || 1), pages);
    return { rows: list.slice((cur - 1) * n, cur * n), page: cur, pages };
  }
  function pagerItems(cur, pages) {
    if (pages <= 7) return Array.from({ length: pages }, (_, i) => i + 1);
    let a = Math.max(2, cur - 1);
    let b = Math.min(pages - 1, cur + 1);
    if (cur <= 4) { a = 2; b = 5; }
    if (cur >= pages - 3) { a = pages - 4; b = pages - 1; }
    const out = [1];
    if (a > 2) out.push("…");
    for (let i = a; i <= b; i++) out.push(i);
    if (b < pages - 1) out.push("…");
    out.push(pages);
    return out;
  }
  /** The browser tab's title: "(N) ccbridge" for the runs that need Ve, prefixed by "[W waiting]" for the Terminal
   *  repos whose Claude pane waits for his answer (runs.json `terminal_waiting`: current on every tab). */
  function tabTitle(needs, waiting) {
    const t = needs.length > 0 ? "(" + needs.length + ") ccbridge" : "ccbridge";
    return waiting > 0 ? "[" + waiting + " waiting] " + t : t;
  }

  // ---- routes: #/  #/r/<project>[/plans|/needs]  #/r/<project>/plan/<id>[/checklist|/timeline]
  //              #/r/<project>/run/<id>[/timeline]   query: p, status, kind, plan, side, q, page
  //              #/terminal[/<repo key>]  (the Terminal tab: term.js, no query)
  //              #/logs[/<stream>[/<repo key>]]  (the Log tab: logs.js, no query)
  const ROUTE_DEFAULTS = { view: "home", project: null, id: null, tab: "", p: null, status: "", kind: "", plan: "",
    side: "all", q: "", page: 1, term: null, logStream: null, logKey: null };
  const LOG_STREAM_RE = /^(?:claude|mast)$/;
  const LOG_KEY_RE = /^(?:[0-9a-f]{12}|standalone)$/;
  const PLAN_TABS = ["summary", "tasks", "checklist", "timeline"];
  const RUN_TABS = ["steps", "timeline"];
  function safeDecode(s) { try { return decodeURIComponent(s); } catch (e) { return null; } }
  function parseQuery(s) {
    const out = {};
    for (const part of str(s).split("&")) {
      if (!part) continue;
      const i = part.indexOf("=");
      const k = safeDecode(i < 0 ? part : part.slice(0, i));
      const v = safeDecode(i < 0 ? "" : part.slice(i + 1).replace(/\+/g, " "));
      if (k !== null && v !== null && !hasOwn(out, k)) out[k] = v;
    }
    return out;
  }
  function parseRoute(hash) {
    let s = str(hash);
    if (s[0] === "#") s = s.slice(1);
    const r = Object.assign({}, ROUTE_DEFAULTS);
    const qi = s.indexOf("?");
    const path = s.startsWith("/") ? (qi >= 0 ? s.slice(0, qi) : s) : "";
    const q = parseQuery(s.startsWith("/") ? (qi >= 0 ? s.slice(qi + 1) : "") : s);
    if (!s.startsWith("/") && validRunId(q.run)) {            // round 1 deep link #run=<id>&p=<node>
      r.view = "legacy"; r.id = q.run; r.p = validProblemId(q.p) ? q.p : null;
      return r;
    }
    const parts = path.split("/").filter(Boolean).map(safeDecode);
    if (parts[0] === "terminal" && parts.length <= 2) {
      r.view = "terminal";
      r.term = validProject(parts[1]) ? parts[1] : null;
      return r;
    }
    if (parts[0] === "logs" && parts.length <= 3) {
      r.view = "logs";
      r.logStream = LOG_STREAM_RE.test(str(parts[1])) ? parts[1] : null;
      r.logKey = r.logStream && LOG_KEY_RE.test(str(parts[2])) ? parts[2] : null;
      return r;
    }
    if (parts[0] === "r" && validProject(parts[1])) {
      r.view = "repo"; r.project = parts[1]; r.tab = "runs";
      if ((parts[2] === "plans" || parts[2] === "needs") && parts.length === 3) r.tab = parts[2];
      else if ((parts[2] === "plan" || parts[2] === "run") && validRunId(parts[3])) {
        r.view = parts[2]; r.id = parts[3];
        const tabs = parts[2] === "plan" ? PLAN_TABS : RUN_TABS;
        r.tab = tabs.includes(parts[4]) ? parts[4] : tabs[0];
      }
    }
    if (validProblemId(q.p)) r.p = q.p;
    if (/^[a-z_]{1,40}$/.test(str(q.status))) r.status = q.status;
    if (KINDS.includes(q.kind)) r.kind = q.kind;
    if (q.plan === "none" || validRunId(q.plan)) r.plan = q.plan;
    if (SIDES.includes(q.side)) r.side = q.side;
    if (isStr(q.q)) r.q = q.q.slice(0, 200);
    if (/^[1-9][0-9]{0,4}$/.test(str(q.page))) r.page = parseInt(q.page, 10);
    return r;
  }
  /** The Terminal tab's login secret in a hash (`#/terminal?k=<secret>`, what `ccbridge term open` opens) ->
   *  {secret, hash: the same hash without k} (the caller replaces the history entry: the secret leaves the address
   *  bar and the history at once), or null when the hash has no k. */
  function takeSecret(hash) {
    const s = str(hash);
    const qi = s.indexOf("?");
    if (!s.startsWith("#/") || qi < 0) return null;
    const keep = [];
    let secret = null;
    for (const part of s.slice(qi + 1).split("&")) {
      const name = safeDecode(part.split("=")[0]);
      if (name === "k") { if (secret === null) secret = safeDecode(part.slice(2)) || ""; } else if (part) keep.push(part);
    }
    if (secret === null) return null;
    return { secret, hash: s.slice(0, qi) + (keep.length ? "?" + keep.join("&") : "") };
  }
  function routeHash(r) {
    const e = encodeURIComponent;
    if (r.view === "terminal") return "#/terminal" + (validProject(r.term) ? "/" + e(r.term) : "");
    if (r.view === "logs") {
      const st = LOG_STREAM_RE.test(str(r.logStream)) ? r.logStream : "";
      return "#/logs" + (st ? "/" + st + (LOG_KEY_RE.test(str(r.logKey)) ? "/" + r.logKey : "") : "");
    }
    let path = "#/";
    if (r.project && validProject(r.project) && r.view !== "home") {
      path += "r/" + e(r.project);
      if ((r.view === "plan" || r.view === "run") && validRunId(r.id)) {
        path += "/" + r.view + "/" + e(r.id);
        const first = r.view === "plan" ? "summary" : "steps";
        if (r.tab && r.tab !== first && (r.view === "plan" ? PLAN_TABS : RUN_TABS).includes(r.tab)) path += "/" + r.tab;
      } else if (r.tab === "plans" || r.tab === "needs") path += "/" + r.tab;
    }
    const q = [];
    if (validProblemId(r.p)) q.push("p=" + e(r.p));
    if (r.view === "repo") {
      if (/^[a-z_]{1,40}$/.test(str(r.status))) q.push("status=" + e(r.status));
      if (KINDS.includes(r.kind)) q.push("kind=" + e(r.kind));
      if (r.plan === "none" || validRunId(r.plan)) q.push("plan=" + e(r.plan));
      if (SIDES.includes(r.side) && r.side !== "all") q.push("side=" + e(r.side));
    }
    if ((r.view === "repo" || r.view === "home") && isStr(r.q) && r.q) q.push("q=" + e(r.q.slice(0, 200)));
    const paged = r.view === "repo" || r.view === "home" || (r.view === "plan" && (r.tab === "tasks" || r.tab === "summary"));
    if (paged && Number.isInteger(r.page) && r.page > 1 && r.page < 100000) q.push("page=" + r.page);
    return q.length ? path + "?" + q.join("&") : path;
  }
  /** The page of a run: plans have their wave page, tasks and reviews their steps page. */
  function runRoute(r, p) {
    return routeHash({ view: r.kind === "plan" ? "plan" : "run", project: r.project, id: r.id, p: p || null });
  }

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

  // ---- a node's log panel (task page): pure, the renderer numbers the lines
  function splitLines(prefix, text) {
    const ls = str(text).split(/\r?\n/);
    return ls.map((l, i) => (i === 0 ? prefix + l : "  " + l));
  }
  /** -> [{k, t, ev?}]: note, verify result / reason, assumption, candidate, remaining, evidence, open questions. */
  function nodeLog(g, n) {
    const out = [];
    const add = (k, prefix, text) => { if (str(text).trim()) for (const t of splitLines(prefix, text)) out.push({ k, t }); };
    add("note", "note: ", n.rationale);
    add("reason", n.kind === "problem" ? "verify: " : "reason: ", n.reason);
    add("assumption", "assumption: ", n.assumption);
    add("candidate", "candidate: ", n.candidate);
    if (n.remaining.length) add("remaining", "remaining: ", n.remaining.join("; "));
    for (const e of n.evidence) {
      out.push({ k: "evidence", ev: e,
        t: "evidence #" + (e.id === null ? "?" : e.id) + " " + (e.kind || "output") + " " + e.summary +
          (e.dup !== null ? " (same output as #" + e.dup + ")" : "") });
    }
    for (const q of g.questions) if (q.node === n.id) add("question", "question #" + q.id + " (" + q.kind + "): ", q.question);
    return out;
  }
  function fmtTs(ts, now) { return ts === null ? "" : fmtWhen(ts * 1000, now); }
  /** The decisions on one node from graph.json's events: "time actor op verdict — why". */
  function nodeDecisions(g, id, now) {
    return g.events.filter((e) => e.node === id).map((e) => ({ k: "decision",
      t: [fmtTs(e.ts, now), e.actor, e.op, e.verdict].filter(Boolean).join(" ") + (e.why ? " — " + e.why : "") }));
  }
  /** The Timeline tab: events, stops and answered / open questions, in time order (open questions last). */
  function timelineItems(g) {
    const items = [];
    for (const e of g.events) items.push(Object.assign({ type: "event" }, e));
    for (const s of g.stops) items.push(Object.assign({ type: "stop" }, s));
    items.sort((a, b) => (a.ts || 0) - (b.ts || 0));
    for (const q of g.questions) items.push(Object.assign({ type: "question", ts: null }, q));
    return items;
  }

  const LOGIC = {
    validRunId, validProblemId, validProject, iconClass, runIcon, nodeWord, parseWave, stripTitle, runApi,
    safeHref, nextDelay, normalizeRuns, normalizeGraph, planOf, tasksOfPlan, problemsOf, childrenOf, waveColumns, planLayout, chunk, COL_MAX, unlinkedTasks,
    repoRuns, sideCounts, matchText, runMatches, tabTitle, parseRoute, takeSecret, routeHash, runRoute, fmtDur, fmtWhen, fmtAgo,
    fmtCtx, sparkLevels, progressText, shortHome, nodeLog, nodeDecisions, timelineItems, isRunning, needSentence,
    handlingSentence, handlingChip, isCliHint, pageOf, pagerItems, liveDur, PAGE_ROWS, HOME_ROWS,
    normalizeEureka, eurekaFor, budgetText, eurekaCount, statusWord,
    fmtTokens, normTokens, usageRows, termProject, repoPlans, DONE_PLANS, ALERT_CHIP, ALERT_ADVICE, fmtInt, fmtPct, cacheHit, tokenParts,
    normAudit, auditLines,
  };

  // ---------------------------------------------------------------- the app
  function createApp(env) {
    const doc = env.document;
    const win = env.window;
    const now = () => (env.now ? env.now() : Date.now());
    const S = {
      route: parseRoute(""), runs: [], byId: new Map(), repos: [], needs: [], handling: [], slots: { running: null, max: null }, termWaiting: null,
      usage: { total_7d: null }, dlg: null, lastTerm: null, lastLog: { stream: null, key: null },
      eureka: null, eurekaSig: "null",                // null: no endpoint (an older server) or no answer yet
      sig: null, loaded: false, graphs: new Map(), cache: new Map(), open: new Set(),
      errors: 0, timer: null, busy: false, again: false, stopped: false, dirty: true, scrollKey: null,
    };
    const $ = (id) => doc.getElementById(id);

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(parent, ...kids) { for (const k of kids) if (k) parent.append(k); return parent; }
    function anchor(href, cls, text) {
      const a = el("a", cls, text);
      if (safeHref(href)) a.setAttribute("href", href);
      return a;
    }
    function icon(cls) { const i = el("span", "ico " + cls); i.setAttribute("aria-hidden", "true"); return i; }
    function keyed(e, k) { e.setAttribute("data-k", k); return e; }
    /** The handler lives in e._h: the patcher hands a reused element the fresh closure of the latest render (and a
     *  listener when the reused element was built without one, e.g. a pager button that was disabled). */
    function listen(e, type) {
      e._bound = type;
      e.addEventListener(type, (ev) => {
        if (type === "click" && ev && ev.stopPropagation) ev.stopPropagation();
        if (e._h) e._h(type === "change" ? e.value : ev);
      });
    }
    function onClick(e, fn) { e._h = fn; listen(e, "click"); return e; }

    // ---- the DOM patcher: every render builds a fresh tree and patches the document to it, so elements that did not
    // change are kept as they are (focus, text selection, an open <select>, scroll offsets, expanded rows).
    function keyOf(x) {
      if (x.nodeType !== 1) return null;
      const k = x.getAttribute("data-k");
      if (k !== null) return x.tagName + "|" + k;
      const h = x.tagName === "A" ? x.getAttribute("href") : null;
      return h !== null ? "A|" + h : null;
    }
    function sameKind(a, b) { return a.nodeType === b.nodeType && (a.nodeType !== 1 || a.tagName === b.tagName); }
    function morph(o, n) {
      for (const name of MORPH_ATTRS) {
        const v = n.getAttribute(name);
        if (v === null) { if (o.getAttribute(name) !== null) o.removeAttribute(name); }
        else if (o.getAttribute(name) !== v) o.setAttribute(name, v);
      }
      if (o._h !== n._h) o._h = n._h;
      if (n._bound && !o._bound) listen(o, n._bound);
      const nv = o.tagName === "SELECT" ? n.value : null;   // before morphKids may move n's options into o
      morphKids(o, n);
      if (nv !== null && o.value !== nv) o.value = nv;
    }
    function morphKids(o, n) {
      const olds = Array.from(o.childNodes);
      const news = Array.from(n.childNodes);
      const byKey = new Map();
      for (const c of olds) {
        const k = keyOf(c);
        if (k !== null) { if (!byKey.has(k)) byKey.set(k, []); byKey.get(k).push(c); }
      }
      const used = new Set();
      let cur = 0;
      const plan = news.map((nc) => {
        const k = keyOf(nc);
        if (k !== null) {
          const c = (byKey.get(k) || []).find((x) => !used.has(x));
          if (c) { used.add(c); return c; }
          return null;
        }
        while (cur < olds.length && (used.has(olds[cur]) || keyOf(olds[cur]) !== null)) cur++;
        if (cur < olds.length && sameKind(olds[cur], nc)) { used.add(olds[cur]); return olds[cur++]; }
        return null;
      });
      for (const c of olds) if (!used.has(c)) o.removeChild(c);       // first, so a kept element never has to move
      news.forEach((nc, i) => {
        const m = plan[i];
        let node = nc;
        if (m) {
          node = m;
          if (m.nodeType === 3) { if (m.nodeValue !== nc.nodeValue) m.nodeValue = nc.nodeValue; }
          else morph(m, nc);
        }
        const at = o.childNodes[i] || null;
        if (at !== node) o.insertBefore(node, at);
      });
    }
    function setText(e, t) { if (e.textContent !== t) e.textContent = t; }
    function setClass(e, c) { if (e.className !== c) e.className = c; }

    // ---- fetching (same-origin /api/ only, ETag revalidation)
    /** -> {status: 200|404|413|4xx|"bad", changed, json}; throws on network errors and 5xx / other statuses. */
    async function fetchJSON(path) {
      if (!isStr(path) || !path.startsWith("/api/")) throw new Error("refused path");
      const prev = S.cache.get(path);
      const headers = {};
      if (prev && prev.etag) headers["If-None-Match"] = prev.etag;
      const res = await env.fetch(path, { headers, cache: "no-store", credentials: "same-origin", redirect: "error" });
      if (res.status === 304 && prev) return { status: prev.status, changed: false, json: prev.json };
      // the server answered: 404 (no graph.json yet), 413 (graph.json too large) and other 4xx are states, not outages
      if (res.status !== 200 && !(res.status >= 400 && res.status < 500)) throw new Error("HTTP " + res.status);
      const text = await res.text();
      const etag = res.headers && res.headers.get ? res.headers.get("ETag") : null;
      let status = res.status;
      let json = null;
      if (status === 200) {
        try { json = JSON.parse(text); } catch (e) { status = "bad"; }
      }
      const changed = !prev || prev.status !== status || prev.text !== text;
      if (!changed) { prev.etag = etag || prev.etag; return { status, changed: false, json: prev.json }; }
      S.cache.set(path, { status, etag, text, json });
      return { status, changed: true, json };
    }
    async function pollRuns() {
      const r = await fetchJSON("/api/runs.json");
      if (r.status !== 200) throw new Error("runs.json " + r.status);
      if (!r.changed && S.loaded) return;
      let n;
      try {
        n = normalizeRuns(r.json);
      } catch (e) {                       // the wrong shape: an error on every poll until it changes, not only once
        S.cache.delete("/api/runs.json");
        throw e;
      }
      const sig = JSON.stringify([n.runs, n.repos, n.needs, n.handling, n.slots, n.usage, n.termWaiting]);
      S.loaded = true;
      if (sig === S.sig) return;          // only `generated` moved
      S.sig = sig;
      S.runs = n.runs;
      S.byId = new Map(n.runs.map((x) => [x.id, x]));
      S.repos = n.repos;
      S.needs = n.needs;
      S.handling = n.handling;
      S.slots = n.slots;
      S.usage = n.usage;
      S.termWaiting = n.termWaiting;
      S.dirty = true;
    }
    async function pollEureka() {
      const r = await fetchJSON("/api/eureka.json");
      if (!r.changed) return;
      const data = r.status === 200 ? normalizeEureka(r.json) : null;
      const sig = JSON.stringify(data);                // only `generated` may have moved
      if (sig === S.eurekaSig) return;
      S.eurekaSig = sig;
      S.eureka = data;
      S.dirty = true;
    }
    async function pollGraph(id) {
      const path = runApi(id);
      if (!path) return;
      const r = await fetchJSON(path);
      if (!r.changed && S.graphs.has(id)) return;
      if (r.status === 200) S.graphs.set(id, { status: "ok", g: normalizeGraph(r.json) });
      else if (r.status === 404) S.graphs.set(id, { status: "missing", g: null });
      else if (r.status === 413) S.graphs.set(id, { status: "toolarge", g: null });
      else if (r.status === "bad") S.graphs.set(id, { status: "bad", g: null });
      else S.graphs.set(id, { status: "error", code: r.status, g: null });
      S.dirty = true;
    }
    /** Only the run the page shows needs its graph.json; the others' caches are dropped. */
    function graphIds() {
      const v = S.route.view;
      const ids = (v === "plan" || v === "run" || v === "legacy") && validRunId(S.route.id) ? [S.route.id] : [];
      const dp = S.dlg && S.dlg.src.kind === "plans" ? S.dlg.src.plan : null;      // the plans dialog's wave board
      if (validRunId(dp) && !ids.includes(dp)) ids.push(dp);
      return ids;
    }
    function prune() {
      const keep = new Set(graphIds());
      for (const id of [...S.graphs.keys()]) if (!keep.has(id)) S.graphs.delete(id);
      for (const path of [...S.cache.keys()]) {
        if (path !== "/api/runs.json" && path !== "/api/eureka.json" && ![...keep].some((id) => runApi(id) === path)) S.cache.delete(path);
      }
    }
    async function tick() {
      if (S.timer !== null) env.clearTimeout(S.timer);    // a direct call must not leave the pending poll behind
      S.timer = null;
      if (S.stopped || doc.hidden) return;
      if (S.busy) { S.again = true; return; }
      S.busy = true;
      let ok = true;
      try {
        await pollRuns();
        // an Eureka error is no outage of the board: the panel keeps what it had until the next poll
        const eureka = pollEureka().catch(() => {});
        const res = await Promise.allSettled(graphIds().map(pollGraph));
        if (res.some((x) => x.status === "rejected")) ok = false;
        await eureka;
      } catch (e) {
        ok = false;
      } finally {
        S.busy = false;
      }
      S.errors = ok ? 0 : S.errors + 1;
      banner();
      render();
      if (S.again) { S.again = false; schedule(0); } else schedule();
    }
    function schedule(delay) {
      if (S.timer !== null) env.clearTimeout(S.timer);
      S.timer = null;
      if (S.stopped || doc.hidden) return;
      S.timer = env.setTimeout(tick, delay === undefined ? nextDelay(S.errors) : delay);
    }
    function pollSoon() { if (S.busy) S.again = true; else schedule(0); }
    function banner() {
      const b = $("banner");
      if (!S.errors) { setClass(b, "banner hidden"); setText(b, ""); return; }
      setClass(b, "banner");
      setText(b, "server unreachable, retrying in " + Math.round(nextDelay(S.errors) / 1000) + " s");
    }

    // ---- navigation. Internal links are followed here (pushState): a new page opens at its top. Each history entry
    // carries a key ({k}); the scroll offset of the page being left is kept per key, so back / forward restore it.
    // Selects and the pager use navigate().
    const ys = new Map();
    let entryKey = null;
    let keySeq = 0;
    function newKey() { keySeq++; return Date.now() + "." + keySeq; }
    function keepScroll() { if (entryKey !== null) ys.set(entryKey, Math.round(win.scrollY || 0)); }
    function pushEntry(h) {
      keepScroll();
      entryKey = newKey();
      win.history.pushState({ k: entryKey }, "", h);
    }
    function scrollTop() { if (win.scrollTo) win.scrollTo(0, 0); }
    function navigate(r, push) {
      const h = routeHash(r);
      if (h === routeHash(S.route) && h === win.location.hash) return;
      if (push) pushEntry(h); else win.history.replaceState({ k: entryKey }, "", h);
      applyRoute();
    }
    function follow(h) {
      if (h === win.location.hash) { scrollTop(); return; }
      pushEntry(h);
      applyRoute();
      if (!S.route.p) scrollTop();                // a ?p= deep link scrolls to its node instead
    }
    function onDocClick(e) {
      if (!e || e.defaultPrevented || (e.button || 0) !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      let a = e.target;
      for (let i = 0; a && i < 64 && a.tagName !== "A"; i++) a = a.parentNode;
      if (!a || a.tagName !== "A" || !a.getAttribute) return;
      const h = a.getAttribute("href");
      if (!isStr(h) || !h.startsWith("#/")) return;   // anything else: the browser's own way
      if (e.preventDefault) e.preventDefault();
      follow(h);
    }
    function onPopState(e) {
      keepScroll();                               // the page being left: still on screen while popstate runs
      const st = e && e.state;
      entryKey = st && isStr(st.k) ? st.k : null;
      applyRoute();
      const y = entryKey !== null ? ys.get(entryKey) : undefined;
      if (y !== undefined && win.scrollTo) win.scrollTo(0, y);
    }
    function nodeKey(runId, nodeId) { return "n:" + runId + ":" + nodeId; }
    /** `ccbridge term open`'s secret: out of the address bar and this history entry before anything else. */
    function grabSecret() {
      const ts = takeSecret(win.location.hash);
      if (!ts) return;
      win.history.replaceState({ k: entryKey }, "", ts.hash || "#/");
      if (T && T.login) T.login(ts.secret); else termSecret = ts.secret;
    }
    function applyRoute() {
      grabSecret();
      const prev = S.route;
      const r = parseRoute(win.location.hash);
      S.route = r;
      if (S.dlg && S.dlg.from !== pageOfRoute(r)) { S.dlg = null; if (D) { if (D.bk.parentNode) D.bk.parentNode.removeChild(D.bk); D = null; } }
      if (r.p && r.id && (r.p !== prev.p || r.id !== prev.id)) {      // a deep link opens the node and its parents
        let id = r.p;
        for (let i = 0; i < 64 && id; i++) { S.open.add(nodeKey(r.id, id)); id = id.includes(".") ? id.slice(0, id.lastIndexOf(".")) : null; }
        S.scrollKey = r.p;
      }
      const f = $("filter");
      if (f.value !== r.q && doc.activeElement !== f) f.value = r.q;
      prune();
      S.dirty = true;
      render();
      if (r.id !== prev.id || r.view !== prev.view) pollSoon();
    }
    function toggle(key) {
      if (S.open.has(key)) S.open.delete(key); else S.open.add(key);
      S.dirty = true;
      render();
    }

    // ---- shared pieces
    /** A compact token total as a button: a click (or Enter / Space) opens the token details dialog of `src`
     *  ({kind: "repo"|"run", key}). Inside a row link: the click is the button's own (no navigation). */
    function dlgButton(cls, text, src, k) {
      const b = keyed(el("button", cls, text), k);
      b.setAttribute("type", "button");
      b.setAttribute("aria-haspopup", "dialog");
      b.setAttribute("aria-expanded", S.dlg && S.dlg.btn === k ? "true" : "false");
      return onClick(b, (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); openDlg(src, k); });
    }
    function tokSpan(t, cls, suffix, src, k) { return dlgButton("tokb " + cls, fmtTokens(t.total) + suffix, src, k); }
    function alertChip(a, project) {
      return dlgButton("tokb chip warn", ALERT_CHIP[a.kind], { kind: "repo", key: project }, "al:" + project + ":" + a.kind);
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
      if (r.tokens && r.tokens.sessions > 0) m.append(tokSpan(r.tokens, "tok", "", { kind: "run", key: r.id }, "tk:run:" + r.id));
      return m;
    }
    function runSub(r) {
      const sub = el("div", "sub");
      const parts = [];
      const plan = planOf(r) ? S.byId.get(planOf(r)) : null;
      if (r.kind === "plan") {
        sub.append(el("span", null, ["Plan", progressText(r, "steps"), tasksOfPlan(S.runs, r).length + " tasks"].filter(Boolean).join(" · ")));
        return sub;
      }
      const word = r.kind === "review" ? "Review" : "Task";
      if (plan) {
        add(sub, el("span", null, word + " in "), el("b", null, stripTitle(plan.title)));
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
    function runRow(r, nb, hb) {
      const a = anchor(runRoute(r), "row");
      const mid = el("div", "mid");
      const hk = (hb && hb.get(r.id)) || [];
      const chip = !nb.get(r.id) && hk.length ? el("span", "chip", handlingChip(hk)) : null;
      const wait = r.status === "waiting_req" ? el("span", "chip wait", statusWord(r)) : null;
      const tt = add(el("div", "tt"), el("span", "tx", stripTitle(r.title)), needBadge(nb.get(r.id) || 0), wait, chip);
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
      add(mid, el("div", "tt", needSentence(n, r ? r.title : "")), el("div", "sub", sub.join(" · ")));
      add(a, icon("i-need"), mid);
      return a;
    }
    /** One item of Claude's queue: neutral, a plain sentence and the run's title; a click opens the run. */
    function handlingLine(n) {
      const r = S.byId.get(n.run);
      const a = anchor(r ? runRoute(r, n.node) : routeHash({ view: "run", project: n.project, id: n.run, p: n.node }), "row hrow");
      if (n.text) a.setAttribute("title", n.text);
      add(a, icon("i-todo"), add(el("div", "mid"), el("div", "tt", handlingSentence(n)),
        el("div", "sub", [stripTitle(r ? r.title : "") || n.run, n.project].join(" · "))));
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
      if (plan) add(bc, el("span", "s", "/"), run ? anchor(runRoute(plan), null, stripTitle(plan.title)) : el("span", "here", stripTitle(plan.title)));
      if (run) add(bc, el("span", "s", "/"), el("span", "here", stripTitle(run.title)));
      return bc;
    }

    // ---- top bar
    /** A repo with runs, or one only the Token usage box knows (usage, no runs). */
    function usageRepo(project) { return S.repos.concat(S.usage.others || []).find((y) => y.project === project) || null; }
    function renderTop() {
      const r = S.route;
      const run = r.id ? S.byId.get(r.id) : null;
      const project = run ? run.project : r.project;
      const crumb = el("div");
      if (!project) crumb.append(anchor("#/", "o b", "ccbridge"));
      else {
        const repo = usageRepo(project);
        const path = repo ? repo.repo : (run ? run.repo : "");
        add(crumb, anchor("#/", "s", "ccbridge"), el("span", "s", "/"), icon("i-repo"),
          anchor(routeHash({ view: "repo", project }), "o b", project), path ? el("span", "pill", shortHome(path)) : null);
      }
      // one top row on every page (home, repo, plan, task): the repo's own views live in its left column
      const nav = el("div");
      const term = r.view === "terminal";
      const logs = r.view === "logs";
      // the Terminal tab's own repo list, never the Repositories count: no number until term.js has loaded it
      const tc = T ? T.repoCount() : null;
      const repoTab = add(anchor("#/", term || logs ? "" : "on"), icon("i-repo"), el("span", null, "Repositories"), el("span", "c", String(S.repos.length)));
      const termTab = add(anchor(routeHash({ view: "terminal", term: S.lastTerm }), term ? "on" : ""), icon("i-term"),
        el("span", null, "Terminal"), tc === null ? null : el("span", "c", String(tc)));
      const logTab = add(anchor(routeHash(logs ? r : { view: "logs", logStream: S.lastLog.stream, logKey: S.lastLog.key }),
        logs ? "on" : ""), icon("i-log"), el("span", null, "Log"));
      (term ? termTab : logs ? logTab : repoTab).setAttribute("aria-current", "page");
      add(nav, keyed(repoTab, "tab:repos"), keyed(termTab, "tab:term"), keyed(logTab, "tab:logs"));
      morphKids($("crumb"), crumb);
      morphKids($("nav"), nav);
      setClass($("filter"), r.view === "home" || r.view === "repo" ? "filter" : "filter hidden");
      const t = tabTitle(S.needs, S.termWaiting);
      if (doc.title !== t) doc.title = t;
    }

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
      render();
      const x = (src.kind === "plans" ? Array.from(D.panel.querySelectorAll(".dplan"))[0] : null) || dlgFocusables()[0];
      if (x) x.focus(); else D.panel.focus();
    }
    function closeDlg(refocus) {
      if (!S.dlg) return;
      const btn = S.dlg.btn;
      const opener = S.dlg.src.kind === "plans" ? ".tplans" : ".tokb";
      S.dlg = null;
      if (D) { if (D.bk.parentNode) D.bk.parentNode.removeChild(D.bk); D = null; }
      S.dirty = true;
      render();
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
      if (src.kind === "run") {
        const r = S.byId.get(src.key);
        title = r ? stripTitle(r.title) : src.key;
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
    function openPlans(repo) {
      const project = termProject(repo);
      if (!project || !isObj(repo) || !isStr(repo.key)) return;
      openDlg({ kind: "plans", key: project, name: str(repo.name) || project, plan: null }, "tplans:" + repo.key);
    }
    /** The list <-> one plan's board, in the same dialog; the focus moves to the view's first control. */
    function plansView(id) {
      if (!S.dlg || S.dlg.src.kind !== "plans") return;
      const back = S.dlg.src.plan;
      S.dlg.src = Object.assign({}, S.dlg.src, { plan: id });
      S.dirty = true;
      render();
      if (!D) return;
      D.panel.scrollTop = 0;
      const f = id ? Array.from(D.panel.querySelectorAll(".dback"))[0]
        : Array.from(D.panel.querySelectorAll(".dplan")).find((e) => e.getAttribute("data-k") === "pl:" + back);
      if (f) f.focus();
      if (id) pollSoon();                             // its graph.json (graphIds)
    }
    function planRow(p) {
      const b = keyed(el("button", "dplan"), "pl:" + p.id);
      b.setAttribute("type", "button");
      b.setAttribute("title", stripTitle(p.title));
      add(b, icon(runIcon(p)), el("span", "dpt", stripTitle(p.title)),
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
        const title = plan ? stripTitle(plan.title) : src.plan;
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
      const pl = repoPlans(S.runs, src.key);
      if (!S.loaded) { out.append(el("div", "dsec dmu", "Loading…")); return out; }
      if (!pl.open.length && !pl.done.length) { out.append(keyed(el("div", "dsec dempty", "No plans for this repo yet"), "dempty")); return out; }
      const section = (label, list, k) => {
        if (!list.length) return;
        const sec = keyed(el("div", "dpsec"), k);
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
      if (!S.dlg || !D) return;
      morphKids(D.panel, dlgContent());
    }

    // ---- #/ home
    function sparkOf(x) {
      const spark = el("div", "spark");
      spark.setAttribute("title", "runs per day, last 14 days");
      for (const lv of sparkLevels(x.activity)) spark.append(el("i", "h" + lv));
      return spark;
    }
    function repoRow(x) {
      const row = keyed(el("div", "repo"), "repo:" + x.project);
      const left = el("div");
      const h3 = add(el("h3"), anchor(routeHash({ view: "repo", project: x.project }), null, x.project), needBadge(x.needs));
      for (const k of Object.keys(ALERT_CHIP)) {         // one chip per kind; its dialog lists every alert in full
        const a = x.alerts.find((y) => y.kind === k);
        if (a) h3.append(alertChip(a, x.project));
      }
      left.append(h3);
      const plan = x.active_plans[0];
      let line = "";
      if (plan) line = "Plan in progress: " + stripTitle(plan.title) + (plan.total !== null ? " · " + (plan.done || 0) + " of " + plan.total + " steps" : "");
      else if (x.last_run) line = "Last run: " + stripTitle(x.last_run.title) + " (" + statusWord(S.byId.get(x.last_run.id) || x.last_run) + ")";
      left.append(el("p", null, line));
      const m = el("div", "m");
      const eu = eurekaCount(x.project, S.eureka);
      add(m, x.running ? add(el("span"), icon("i-run"), el("span", null, " " + x.running + " running")) : el("span", null, "idle"),
        el("span", null, x.runs + (x.runs === 1 ? " run" : " runs")),
        x.tokens ? tokSpan(x.tokens, "tok", " tokens", { kind: "repo", key: x.project }, "tk:repo:" + x.project) : null, el("span", null, "updated " + fmtAgo(x.updated, now())),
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
    function renderHome(page) {
      page.className = "dash";
      const main = add(el("main"), titleRow(null, "Repositories"));
      const q = S.route.q;
      const repos = S.repos.filter((x) => matchText([x.project, x.repo].concat(x.active_plans.map((p) => p.title)), q));
      if (!S.loaded) main.append(empty("Loading…"));
      else if (!repos.length) main.append(empty(S.repos.length ? "No repository matches the filter." : "No runs yet."));
      const pg = pageOf(repos, S.route.page, HOME_ROWS);   // one list, API order, 8 per page
      for (const x of pg.rows) main.append(repoRow(x));
      const nav = pager(S.route, pg);
      if (nav) main.append(keyed(nav, "home-pager"));
      const aside = el("aside");
      const nb = box("Needs you", [el("span", "need", String(S.needs.length))], "i-need");
      for (const n of S.needs) nb.append(needsLine(n));
      if (!S.needs.length) nb.append(empty("Nothing needs your decision."));
      const hb = box("Claude is handling (" + S.handling.length + ")", null, null);
      hb.className = "box mt quiet";
      for (const n of S.handling) hb.append(handlingLine(n));
      if (!S.handling.length) hb.append(empty("Nothing waits on Claude."));
      const live = S.runs.filter((r) => r.open && (isRunning(r) || r.status === "queued"))   // not a job that ended
        .sort((a, b) => (isRunning(b) ? 1 : 0) - (isRunning(a) ? 1 : 0));
      const sl = S.slots.max !== null ? (S.slots.running || 0) + " of " + S.slots.max + " slots" : "";
      const rb = box("Running now", [el("span", "small", sl)]);
      rb.className = "box mt";
      for (const r of live) {
        const a = anchor(runRoute(r), "row lrow");
        add(a, icon(runIcon(r)), add(el("div", "mid"), el("div", "tt", stripTitle(r.title)), el("div", "sub", r.project)),
          el("span", "sub", r.job && isRunning(r) ? liveDur(r.job.elapsed_s, true) : statusWord(r)));
        rb.append(a);
      }
      if (!live.length) rb.append(empty("Nothing runs."));
      add(aside, nb, hb, rb, usageBox());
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
      const plans = S.runs.filter((x) => x.project === project && x.kind === "plan");
      if (plans.length) side.append(el("h4", null, "Plans"));
      for (const p of plans) {
        side.append(sideLink(routeHash({ view: "plan", project, id: p.id }), stripTitle(p.title), tasksOfPlan(S.runs, p).length,
          (r.view === "plan" && r.id === p.id) || (r.view === "repo" && r.plan === p.id) || (!!runPlan && runPlan === p.id), runIcon(p)));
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
        add(row, el("span", "id", q.id), el("span", "eut", q.kind), eurekaChip(q.state),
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
        const plans = S.runs.filter((x) => x.project === r.project && x.kind === "plan");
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
        const plans = mine.filter((x) => x.kind === "plan");
        const set = (k) => (v) => navigate(Object.assign({}, r, { [k]: v, p: null, page: 1 }), true);   // filters: page 1
        const b = box(list.length + (list.length === 1 ? " run" : " runs"), [
          select("Status", r.status, [["", "Status: all"]].concat(statuses.map((s) => [s, statusWord({ status: s })])), set("status")),
          select("Kind", r.kind, [["", "Kind: all"]].concat(KINDS.map((k) => [k, k])), set("kind")),
          select("Plan", r.plan, [["", "Plan: all"], ["none", "no plan"]].concat(plans.map((p) => [p.id, stripTitle(p.title)])), set("plan")),
        ]);
        main.append(runList(b, list, r, S.loaded ? (mine.length ? "No runs match." : "No runs for " + r.project + ".") : "Loading…"));
      }
      add(page, repoSide(r.project, r), main);
    }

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
      add(st, el("span", "chev", opened ? "▾" : "▸"), icon(iconClass(n.status)), el("span", "id", n.id),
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
        kv("job", r.job ? r.job.state + " " + liveDur(r.job.elapsed_s, r.open) : ""); kv("context", fmtCtx(r.ctx));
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
    /** A wave step: the linked task's title first, the step text muted under it (and as the tooltip). */
    function stepBox(step, project) {
      const t = step.task;
      const label = step.pid + " · " + step.title;
      if (!step.taskId) {
        const done = step.status === "done";
        const d = keyed(el("div", "job" + (done ? "" : " ghost")), "s:" + step.pid);
        const settled = step.status === "inconclusive";
        add(d, icon(done ? "i-ok" : iconClass(settled || step.status === "in_progress" ? step.status : "todo")),
          add(el("span", "jt"), el("span", "jn", label)), el("span", "d", done ? "done" : (settled ? "inconclusive" : "waits")));
        d.setAttribute("title", label);
        return d;
      }
      const a = anchor(t ? runRoute(t) : routeHash({ view: "run", project: project || S.route.project, id: step.taskId }),
        "job" + (t && isRunning(t) ? " on" : ""));
      add(a, icon(t ? runIcon(t) : "i-todo"),
        add(el("span", "jt"), el("span", "jn", t ? stripTitle(t.title) : step.taskId), el("span", "js", label)),
        el("span", "d", t ? taskDur(t) : "unknown task"));
      a.setAttribute("title", label);
      return a;
    }
    function waveGraph(plan, g) {
      const lay = planLayout(plan, g, S.runs);
      if (lay.grid) {                     // no wave labels: a wrapping grid in plan order, no columns
        const grid = el("div", "graph sgrid");
        for (const s of lay.grid) grid.append(stepBox(s, plan.project));
        return [grid];
      }
      const graph = el("div", "graph");
      lay.cols.forEach((c, i) => {
        if (i) graph.append(el("div", "link"));
        const boxes = c.steps.map((s) => stepBox(s, plan.project)).concat(c.tasks.map(taskBox));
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
      for (const s of lay.loose) grid.append(stepBox(s, plan.project));
      return [graph, add(row, grid)];
    }
    /** A task of the plan as a graph box (the "Tasks" column of a plan without graph.json). */
    function taskBox(t) {
      const a = anchor(runRoute(t), "job" + (isRunning(t) ? " on" : ""));
      add(a, icon(runIcon(t)), add(el("span", "jt"), el("span", "jn", stripTitle(t.title))), el("span", "d", taskDur(t)));
      a.setAttribute("title", stripTitle(t.title));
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
    function renderPlan(page) {
      const r = S.route;
      page.className = "page";
      const plan = S.byId.get(r.id) || null;
      const gs = S.graphs.get(r.id);
      const g = gs && gs.status === "ok" ? gs.g : null;
      const project = plan ? plan.project : r.project;
      const main = el("main");
      main.append(breadcrumb(project, plan || { kind: "plan", project, id: r.id, title: g ? g.title : r.id }, null));
      main.append(titleRow(plan ? runIcon(plan) : null, plan ? stripTitle(plan.title) : (g ? g.title : r.id), "plan"));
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
        add(main, ...planBoard(plan, g, r));
        if (g) { const c = stepsBox(plan.id, g, box("Checklist")); c.className = "box steps mt"; main.append(c); }
        else { const m = missingNote(plan, r.id, gs); m.className = "box mt"; main.append(m); }
      }
      add(page, repoSide(project, r), main);
    }

    // ---- #/r/<project>/run/<id>
    function renderRun(page) {
      const r = S.route;
      page.className = "page";
      const run = S.byId.get(r.id) || null;
      const gs = S.graphs.get(r.id);
      const g = gs && gs.status === "ok" ? gs.g : null;
      const plan = run && planOf(run) ? S.byId.get(planOf(run)) || null : null;
      const project = run ? run.project : r.project;
      const base = { view: "run", project, id: r.id };
      const main = el("main");
      const title = run ? stripTitle(run.title) : (g ? g.title : r.id);
      const kind = run && run.kind === "review" ? "review" : "task";
      main.append(breadcrumb(project, plan, run || { title }));
      main.append(titleRow(run ? runIcon(run) : null, title, plan ? kind + " in " + stripTitle(plan.title) : kind));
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

    // ---- #/terminal[/<key>]: term.js (loaded on the first visit) owns T.host; the patcher never looks inside it
    let T = null;
    let Tfail = false;
    let Tloading = false;
    let termSecret = null;               // taken from the URL fragment before term.js is loaded (handed over once)
    function loadTerm() {
      if (T || Tfail || Tloading) return;
      if (!env.loadTerm) { Tfail = true; return; }
      Tloading = true;
      Promise.resolve().then(env.loadTerm).then((mod) => {
        if (!mod || typeof mod.createTerm !== "function") throw new Error("no createTerm");
        T = mod.createTerm(Object.assign({}, env.termEnv || {}, { document: doc, window: win, fetch: env.fetch,
          setTimeout: env.setTimeout, clearTimeout: env.clearTimeout, onChange: () => { S.dirty = true; render(); },
          go: (key) => navigate({ view: "terminal", term: key }, true),
          plans: { count: openPlanCount, open: (repo) => openPlans(repo) },
          loginSecret: termSecret }));
        termSecret = null;
      }).catch(() => { Tfail = true; }).then(() => { Tloading = false; S.dirty = true; render(); });
    }
    /** true when the Terminal view is on the page (else the caller renders the loading / failure note). */
    function termPage(page) {
      loadTerm();
      if (!T) return false;
      setClass(page, "tpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== T.host) page.replaceChildren(T.host);
      T.show(S.route.term);
      if (T.plansChanged) T.plansChanged();          // the repo rows' plans badges follow the runs
      return true;
    }

    // ---- #/logs[/<stream>[/<key>]]: logs.js (env.logs, its own script tag) owns L.host, like T.host above
    let L = null;
    function logsPage(page) {
      if (!L && env.logs && typeof env.logs.createLogs === "function") {
        L = env.logs.createLogs({ document: doc, fetch: env.fetch, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout });
      }
      if (!L) return false;
      setClass(page, "tpage");
      if (page.childNodes.length !== 1 || page.childNodes[0] !== L.host) page.replaceChildren(L.host);
      L.show(S.route.logStream, S.route.logKey);
      return true;
    }

    function render() {
      if (!S.dirty) return;
      S.dirty = false;
      const r = S.route;
      if (r.view === "legacy" && S.loaded) {          // #run=<id>: the run's page in the new routes
        const run = S.byId.get(r.id);
        navigate(run ? Object.assign(parseRoute(runRoute(run, r.p))) : parseRoute("#/"), false);
        return;
      }
      if (r.view === "terminal" && r.term) S.lastTerm = r.term;
      renderTop();
      const page = $("page");
      if (L && r.view !== "logs") L.hide();             // before the Terminal branch returns: no log poll behind it
      if (r.view === "terminal" && termPage(page)) { renderDlg(); return; }
      if (T) T.hide();
      if (r.view === "logs") S.lastLog = { stream: r.logStream, key: r.logKey };
      if (r.view === "logs" && logsPage(page)) { renderDlg(); return; }
      const next = el("div");
      if (r.view === "repo") renderRepo(next);
      else if (r.view === "plan") renderPlan(next);
      else if (r.view === "run") renderRun(next);
      else if (r.view === "legacy") { next.className = "page"; next.append(empty("Loading…")); }
      else if (r.view === "logs") { next.className = "tpage"; next.append(keyed(empty("The log view could not be loaded (/web/logs.js)."), "lload")); }
      else if (r.view === "terminal") {
        next.className = "tpage";
        next.append(keyed(empty(Tfail ? "The terminal view could not be loaded (/web/term.js)." : "Loading terminal…"), "tload"));
      } else renderHome(next);
      setClass(page, next.className);
      morphKids(page, next);
      renderDlg();
      if (S.scrollKey) {                             // a deep-linked node, once it is in the document
        const st = Array.from(page.querySelectorAll(".st")).find((x) => x.getAttribute("data-k") === S.scrollKey);
        if (st) { S.scrollKey = null; if (st.scrollIntoView) st.scrollIntoView({ block: "center" }); }
      }
    }

    // ---- wiring
    function onKey(e) {
      const t = e.target;
      const f = $("filter");
      if (S.dlg) {                                   // modal: Esc closes, Tab stays inside, nothing else reaches the page
        if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); closeDlg(true); }
        else if (e.key === "Tab") trapTab(e);
        return;
      }
      if (e.key === "Escape" && t === f) {
        f.value = "";
        navigate(Object.assign({}, S.route, { q: "" }), false);
        f.blur();
        e.preventDefault();
        return;
      }
      const tag = t && t.tagName ? String(t.tagName).toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.metaKey || e.ctrlKey || e.altKey) return;
      if (S.route.view === "terminal" || S.route.view === "logs") return;   // keys there belong to the panes / the Log tab
      if (e.key === "/") { e.preventDefault(); f.focus(); return; }
      // Enter / Space on a step or evidence row (role=button) toggles it; on a token / alert button it opens the
      // details (the keydown's default, the browser's own click, is prevented: one open, not two)
      if ((e.key === "Enter" || e.key === " ") && t && t.getAttribute &&
          (t.getAttribute("role") === "button" || (tag === "BUTTON" && t.getAttribute("aria-haspopup") === "dialog"))) {
        e.preventDefault();
        t.click();
      }
    }
    function start() {
      const f = $("filter");
      f.addEventListener("input", () => navigate(Object.assign({}, S.route, { q: f.value.slice(0, 200), page: 1 }), false));
      doc.addEventListener("keydown", onKey);
      doc.addEventListener("click", onDocClick);
      if (win.history && "scrollRestoration" in win.history) win.history.scrollRestoration = "manual";
      const hs = win.history ? win.history.state : null;
      entryKey = hs && isStr(hs.k) ? hs.k : newKey();
      grabSecret();
      if (!hs || hs.k !== entryKey) win.history.replaceState({ k: entryKey }, "", win.location.hash || "#/");
      doc.addEventListener("visibilitychange", () => {
        if (doc.hidden) { if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; } else pollSoon();
      });
      win.addEventListener("hashchange", applyRoute);
      win.addEventListener("popstate", onPopState);
      applyRoute();
      tick();
    }
    function stop() { S.stopped = true; if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; }
    return { start, stop, tick, render, navigate, applyRoute, onKey, onDocClick, toggle, state: S };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = Object.assign({ createApp }, LOGIC);
    return;
  }
  // the Terminal tab's files, loaded on its first visit (fixed same-origin paths only; a missing one rejects)
  const ASSETS = ["/web/term.js", "/web/vendor/xterm/xterm.js", "/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css"];
  const assets = new Map();
  function loadAsset(url) {
    if (!ASSETS.includes(url)) return Promise.reject(new Error("refused asset"));
    if (!assets.has(url)) {
      assets.set(url, new Promise((resolve, reject) => {
        const css = url.endsWith(".css");
        const e = document.createElement(css ? "link" : "script");
        e.addEventListener("load", () => resolve(), { once: true });
        e.addEventListener("error", () => { if (e.parentNode) e.parentNode.removeChild(e); reject(new Error("missing " + url)); }, { once: true });
        if (css) { e.rel = "stylesheet"; e.href = url; } else { e.async = false; e.src = url; }
        document.head.append(e);
      }));
    }
    return assets.get(url);
  }
  const boot = () => createApp({
    document, window, fetch: window.fetch.bind(window),
    setTimeout: window.setTimeout.bind(window), clearTimeout: window.clearTimeout.bind(window),
    loadTerm: () => loadAsset("/web/term.js").then(() => window.ccbTerm),
    logs: window.ccbLogs,
    termEnv: { loadAsset, WebSocket: window.WebSocket, ResizeObserver: window.ResizeObserver,
      confirm: (t) => window.confirm(t), getComputedStyle: (e) => window.getComputedStyle(e),
    },
  }).start();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot); else boot();
})();

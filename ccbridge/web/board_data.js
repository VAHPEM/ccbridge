/* ccbridge run board, the server's JSON (runs.json, graph.json, eureka.json) checked and normalised. Pure. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { REQ_ID_RE, GOAL_ID_RE, IDEA_ID_RE, IDEA_STATES, GOAL_EXITS, MAX_RUNS, KINDS, NEED_KINDS, CLOSED_RUN, hasOwn,
    isStr, isObj, str, count, num, validRunId, validProblemId, validProject, timeOf, isRunning, normTokens, normAlert } = B;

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
      generated: num(doc.generated), termWaiting: count(doc.terminal_waiting), termQuiet: count(doc.terminal_quiet), usage: { total_7d: normTokens(u.total_7d), total_1h: normTokens(u.total_1h),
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

  Object.assign(B, { normalizeEureka, eurekaFor, budgetText, eurekaCount, normAudit, auditLines, normalizeRuns,
    normalizeGraph });
})();

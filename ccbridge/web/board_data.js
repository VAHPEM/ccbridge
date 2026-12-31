/* ccbridge run board, the server's JSON (runs.json, graph.json, eureka.json) checked and normalised. Pure. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { REQ_ID_RE, GOAL_ID_RE, IDEA_ID_RE, IDEA_STATES, GOAL_EXITS, MAX_RUNS, KINDS, NEED_KINDS, CLOSED_RUN, hasOwn,
    isStr, isObj, str, count, num, validRunId, validProblemId, validProject, timeOf, isRunning, traceHref, normTokens,
    normLive, normAlert } = B;

  // ---- eureka.json (docs/design/EUREKA.md, Board plan)
  function reqId(x) { return isStr(x) && REQ_ID_RE.test(x) ? x : null; }
  /** eureka.json -> {goals, reqs, ideas}; null for any other shape (the panel is then hidden). `ideas` and a
   *  goal's `exit` may be missing. Idempotent. */
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  /** A REQ's `sleep` -> {until, text} (until: an ISO date string or null), or null for no sleep and for a malformed one
   *  (a non-string text, an `until` that is no date); `live`: working | queued | unsure | null. Idempotent. */
  function normSleep(s) {
    if (!isObj(s) || !isStr(s.text)) return null;
    const live = ["working", "queued", "unsure"].includes(s.live) ? s.live : null;     // req_live: what runs meanwhile
    if (s.until == null) return { until: null, text: s.text, live };
    return isStr(s.until) && Number.isFinite(new Date(s.until).getTime()) ? { until: s.until, text: s.text, live } : null;
  }
  /** "asleep until 19 Dec 06:10" (local time), or "asleep until an event" without `until`. */
  function sleepLabel(sl) {
    if (sl.live === "working") return "worker running";
    if (sl.live === "queued") return "worker queued";
    if (sl.live === "unsure") return "worker not seen";
    if (sl.until == null) return "asleep until an event";
    const t = new Date(sl.until), p2 = (n) => String(n).padStart(2, "0");
    return `asleep until ${t.getDate()} ${MONTHS[t.getMonth()]} ${p2(t.getHours())}:${p2(t.getMinutes())}`;
  }
  function normalizeEureka(doc) {
    if (!isObj(doc) || !Array.isArray(doc.goals) || !Array.isArray(doc.reqs)) return null;
    const rows = (list, re) => list.filter((x) => isObj(x) && isStr(x.id) && re.test(x.id) && validProject(x.project));
    const pair = (x) => (isObj(x) ? x : {});
    return {
      goals: rows(doc.goals, GOAL_ID_RE).map((g) => ({ id: g.id, project: g.project, title: str(g.title) || g.id,
        state: str(g.state) || "unknown", exit: GOAL_EXITS.includes(g.exit) ? g.exit : null })),
      reqs: rows(doc.reqs, REQ_ID_RE).map((r) => ({ id: r.id, project: r.project, kind: str(r.kind),
        title: str(r.title) || null, plan: isStr(r.plan) && r.plan ? str(r.plan) : null,
        state: str(r.state) || "unknown", verdict: str(r.verdict) || null, question: str(r.question),
        budget: { sessions: count(pair(r.budget).sessions), usd: num(pair(r.budget).usd) },
        usage: { sessions: count(pair(r.usage).sessions) || 0, usd: num(pair(r.usage).usd) || 0 },
        waiting_tasks: (Array.isArray(r.waiting_tasks) ? r.waiting_tasks : []).filter(validRunId),
        needs_ack: r.needs_ack === true, sleep: normSleep(r.sleep) })),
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
  // ---- runs.json (Contract B v2)
  function normalizeRun(r) {
    if (!isObj(r) || !validRunId(r.id)) return null;
    const kind = KINDS.includes(r.kind) ? r.kind : "task";
    const links = {};
    if (kind === "plan" && isObj(r.links)) {
      for (const k of Object.keys(r.links)) if (validProblemId(k)) {     // one task as text, several as a list
        const ids = [].concat(r.links[k]).filter(validRunId);
        if (ids.length) links[k] = ids;
      }
    }
    const job = isObj(r.job) ? { id: str(r.job.id), state: str(r.job.state), elapsed_s: count(r.job.elapsed_s), billing: str(r.job.billing) } : null;
    const status = str(r.status, "unknown") || "unknown";
    const plan = validRunId(r.plan) ? r.plan : null;
    return {
      id: r.id, kind, title: str(r.title) || r.id, status,
      open: typeof r.open === "boolean" ? r.open : !CLOSED_RUN.has(status),
      project: validProject(r.project) ? r.project : "other", repo: str(r.repo), worktree: r.worktree === true,
      person: str(r.person),
      labels: (Array.isArray(r.labels) ? r.labels : []).filter((l) => isStr(l) && l && l.length <= 40).slice(0, 8),
      plan, inferred_plan: !plan && validRunId(r.inferred_plan) ? r.inferred_plan : null, links,
      done: count(r.done), total: count(r.total), q: count(r.q), v: count(r.v), p: count(r.p), job, ctx: count(r.ctx),
      queued_reason: isStr(r.queued_reason) && r.queued_reason ? r.queued_reason : null,
      created: str(r.created), updated: str(r.updated), finished: str(r.finished, null) || null,
      duration_s: count(r.duration_s), tokens: normTokens(r.tokens), live: normLive(r.live), trace: traceHref(r.trace),
      req: reqId(r.req), after_req: reqId(r.after_req),
      // which model does the work and why (`model_table.shown`): text of an orchestrator, only ever set as text
      model: str(r.model).slice(0, 64), modelWhy: str(r.model_why).slice(0, 300),
      // a plan's owner, next action (one line, as text) and whether it is orphaned (`webruns.plan_fields`)
      owner: kind === "plan" ? (str(r.owner_shown) || str(r.owner)).slice(0, 80) : "",
      next: kind === "plan" ? str(r.next).replace(/\s+/g, " ").trim().slice(0, 300) : "",
      orphan: kind === "plan" && r.orphan === true,
      // short names (`names`, P49 · T4): ref "P3.T2" (routes accept it), label "P3 · T2: <title>", the same with its
      // repo for views mixing repos, the S<n> / C<n> of its steps; an older server: none (the title, ids)
      ref: shortText(r.ref, 64), label: shortText(r.label, 200), label_repo: shortText(r.label_repo, 240),
      steps: shortNames(r.steps),
    };
  }
  function shortText(v, n) { return isStr(v) && v && v.length <= n ? v : null; }
  function shortNames(m) {
    const out = {};
    if (isObj(m)) for (const k of Object.keys(m).slice(0, 2000)) if (validProblemId(k) && isStr(m[k]) && /^[A-Z][0-9]+(\.[A-Za-z]?[0-9]+)*$/.test(m[k])) out[k] = m[k];
    return out;
  }
  function normalizeRepo(x) {
    if (!isObj(x) || !validProject(x.project)) return null;
    const act = (Array.isArray(x.activity) ? x.activity : []).map((v) => count(v) || 0).slice(-14);
    while (act.length < 14) act.unshift(0);
    const plans = (Array.isArray(x.active_plans) ? x.active_plans : []).filter((p) => isObj(p) && validRunId(p.id))
      .map((p) => ({ id: p.id, title: str(p.title) || p.id, done: count(p.done), total: count(p.total) }));
    const lr = isObj(x.last_run) && validRunId(x.last_run.id)
      ? { id: x.last_run.id, title: str(x.last_run.title) || x.last_run.id, status: str(x.last_run.status) } : null;
    const unlisted = x.listable === false && (x.unlisted === "missing" || x.unlisted === "home") ? x.unlisted : null;
    return { project: x.project, repo: str(x.repo), runs: count(x.runs) || 0,
      listable: typeof x.listable === "boolean" ? x.listable : null, unlisted,     // null: an older server, no control
      term_key: x.listable === true && isStr(x.term_key) && /^[0-9a-f]{12}$/.test(x.term_key) ? x.term_key : null, running: count(x.running) || 0,
      needs: count(x.needs) || 0, waiting_on_orchestrator: count(x.waiting_on_orchestrator) || 0, updated: str(x.updated), active_plans: plans, last_run: lr, activity: act,
      plan_order: (Array.isArray(x.plan_order) ? x.plan_order : []).filter(validRunId),   // `names.plans_order`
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
    const ask = isObj(x) && /^Q[1-9]\d{0,8}$/.test(str(x.ask)) ? x.ask : null;      // a question of the queue may be about no run
    if (!isObj(x) || !(validRunId(x.run) || (ask && x.run === null))) return null;
    const key = x.term_key === undefined ? undefined : validProject(x.term_key) ? x.term_key : null;     // undefined: an older server
    return { run: x.run, ask, key, since: num(x.since), project: validProject(x.project) ? x.project : "other",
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
          tokens: null, tokens_7d: null, tokens_24h: null, tokens_1h: null, panes: null, panes_7d: null, alerts: [], audit: null, plan_order: [] };
        m.set(r.project, x);
      }
      x.runs++;
      if (isRunning(r)) x.running++;
      if (timeOf(r.updated) > timeOf(x.updated)) x.updated = r.updated;
      if (r.kind === "plan" && r.open) x.active_plans.push({ id: r.id, title: r.title, done: r.done, total: r.total });
    }
    return [...m.values()].sort((a, b) => timeOf(b.updated) - timeOf(a.updated));
  }
  /** An answer of /api/runs-delta.json on top of `held` ({version, doc}, or null) -> the new {version, doc}. Runs and
   *  parts that did not change are the same objects as before; `held` is left as it is. Throws when the answer does not
   *  fit it: never half applied. */
  function applyDelta(held, d) {
    if (!isObj(d) || !isStr(d.version) || !d.version) throw new Error("malformed runs-delta.json");
    if (isObj(d.doc)) return { version: d.version, doc: d.doc };
    if (!held || d.since !== held.version || !Array.isArray(d.runs) || !isObj(d.parts) || !Array.isArray(d.gone)) {
      throw new Error("a delta to another version");
    }
    const changed = new Map(d.runs.map((r) => [r.id, r]));
    let used = 0;
    const take = (id, was) => {
      if (!changed.has(id)) return was;
      used++;
      return changed.get(id);
    };
    let runs;
    if (Array.isArray(d.order)) {
      const was = new Map(held.doc.runs.map((r) => [r.id, r]));
      runs = d.order.map((id) => take(id, was.get(id)));
      if (runs.includes(undefined)) throw new Error("a delta without one of its runs");
    } else runs = held.doc.runs.map((r) => take(r.id, r));
    if (used !== d.runs.length) throw new Error("a delta with a run it does not place");
    const doc = Object.assign({}, held.doc, d.parts, { runs });
    for (const k of d.gone) delete doc[k];
    return { version: d.version, doc };
  }
  /** Two parsed JSON values with the same content. */
  function sameJson(a, b) {
    if (a === b) return true;
    if (a === null || b === null || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
    if (Array.isArray(a)) return a.length === b.length && a.every((x, i) => sameJson(x, b[i]));
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every((k) => hasOwn(b, k) && sameJson(a[k], b[k]));
  }
  // What the last `normalizeRuns` made (`memory`), so that the next one hands out the same object for a part whose JSON
  // did not change: "did it change?" is then `===`, for a run as for a whole list.
  function newMemory() { return { items: new Map(), lists: new Map() }; }
  /** `make(raw)`, or what it made for an equal `raw` under this kind and key before. */
  function remember(old, next, kind, key, raw, make) {
    let of = next.items.get(kind);
    if (!of) next.items.set(kind, of = new Map());
    const was = old.items.get(kind);
    const hit = was && was.get(key);
    const entry = hit && sameJson(hit.raw, raw) ? hit : { raw, made: make(raw) };
    of.set(key, entry);
    return entry.made;
  }
  /** `list`, or the list kept under `name` when it holds the same objects in the same order. */
  function rememberList(old, next, name, list) {
    const was = old.lists.get(name);
    const kept = was && was.length === list.length && was.every((x, i) => x === list[i]) ? was : list;
    next.lists.set(name, kept);
    return kept;
  }
  /** runs.json -> {runs, repos, needs (Ve's), handling (Claude's), slots, generated, memory}; throws on a body that is
   *  not the contract's shape. `memory`: the last answer's, or none; it is left as it is. */
  function normalizeRuns(doc, memory) {
    if (!isObj(doc) || !Array.isArray(doc.runs)) throw new Error("malformed runs.json");
    const old = memory || newMemory();
    const next = newMemory();
    const each = (kind, raws, keyOf, make) => (Array.isArray(raws) ? raws : [])
      .map((raw) => remember(old, next, kind, isObj(raw) ? keyOf(raw) : null, raw, make));
    const list = (name, items) => rememberList(old, next, name, items);
    const dated = each("run", doc.runs.slice(0, MAX_RUNS), (r) => r.id, (raw) => {
      const run = normalizeRun(raw);
      return run && { id: run.id, run, at: timeOf(run.created) };
    });
    const runs = list("runs", uniq(dated).sort((a, b) => b.at - a.at).map((x) => x.run));
    const seen = new Set();
    // one row per project; a row without runs (a registered repo, a project's other folder: `webruns.listed_repos`)
    // may share its project's name and is told apart by its Terminal key (plans.js)
    const rowKey = (x) => (count(x.runs) ? x.project : x.project + "@" + str(x.term_key));
    const repoList = (name, raws) => list(name, each(name, raws, rowKey, normalizeRepo)
      .filter((x) => x && !seen.has(rowKey(x)) && seen.add(rowKey(x))));
    const repos = Array.isArray(doc.repos) ? repoList("repos", doc.repos) : remember(old, next, "derived", "", runs, deriveRepos);
    const all = each("need", doc.needs, (n) => [n.run, n.kind, n.node, n.ask].join("|"), normalizeNeed).filter(Boolean);
    const needs = list("needs", all.filter((n) => n.who === "ve"));
    const handling = list("handling", all.filter((n) => n.who !== "ve"));
    const u = isObj(doc.usage) ? doc.usage : {};
    const others = repoList("others", u.other_repos);          // known repos without runs
    const slots = remember(old, next, "slots", "", isObj(doc.slots) ? doc.slots : {}, (sl) => ({ running: count(sl.running), max: count(sl.max) }));
    const totals = remember(old, next, "totals", "", [u.total_7d, u.total_1h, u.api, u.people], (t) => ({ total_7d: normTokens(t[0]), total_1h: normTokens(t[1]), people: normPeople(t[3]),
      api: isObj(t[2]) ? { on: t[2].on === true, today_jobs: count(t[2].today_jobs), today_usd: num(t[2].today_usd) || 0, share: num(t[2].share) || 0, limit: num(t[2].limit) || 0, rest: str(t[2].rest) } : null }));
    // who reads this, only while there is more than one person (`webpeople.mark`): null with one, and then no page shows a difference
    const me = remember(old, next, "me", "", isObj(doc.me) ? doc.me : null, (m) => (m && str(m.id) ? { id: m.id, admin: m.admin === true, controls: m.controls === true, people: m.people !== false } : null));
    return { me, runs, repos, needs, handling, slots, generated: num(doc.generated), termWaiting: count(doc.terminal_waiting),
      termQuiet: count(doc.terminal_quiet), usage: Object.assign({ others }, totals), memory: next };
  }
  /** `usage.people` (only there when several people are known) -> [{person, total_7d, repos: [{name, total_7d}]}]. */
  function normPeople(raws) {
    return (Array.isArray(raws) ? raws : []).filter((p) => isObj(p) && isStr(p.person) && p.person).map((p) => ({ person: p.person, total_7d: normTokens(p.total_7d),
      repos: (Array.isArray(p.repos) ? p.repos : []).filter((r) => isObj(r) && isStr(r.name)).map((r) => ({ name: r.name, total_7d: normTokens(r.total_7d) })) }));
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
    return { title: str(g.title), nodes, questions, events, stops, paused: g.paused === true,
      decisions: normDecisions(g.ccbridge_decisions) };
  }
  /** The plan's decision markers and warnings (webapi.plan_graph: `ccbridge_decisions` on /api/run/<plan>.json), null
   *  without: {steps: {P3: {kind, req, state, verdict, reason}}, warnings: {P5: [{code, text}]}, count}. */
  function normDecisions(d) {
    if (!isObj(d)) return null;
    const steps = new Map(), warnings = new Map();
    for (const [k, e] of Object.entries(isObj(d.steps) ? d.steps : {})) {
      if (validProblemId(k) && isObj(e) && ["req", "no_req", "build"].includes(e.kind)) {
        steps.set(k, { kind: e.kind, req: str(e.req), state: str(e.state), verdict: str(e.verdict), reason: str(e.reason) });
      }
    }
    for (const [k, ws] of Object.entries(isObj(d.warnings) ? d.warnings : {})) {
      const l = validProblemId(k) && Array.isArray(ws) ? ws.filter(isObj).map((w) => ({ code: str(w.code), text: str(w.text) }))
        .filter((w) => w.code) : [];
      if (l.length) warnings.set(k, l);
    }
    let count = 0;
    for (const l of warnings.values()) count += l.length;
    return { steps, warnings, count };
  }

  Object.assign(B, { normalizeEureka, sleepLabel, eurekaFor, budgetText, normAudit, auditLines, applyDelta, normalizeRuns,
    normalizeGraph, normDecisions });
})();

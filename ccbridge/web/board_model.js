/* ccbridge run board, pure logic on normalised data: plans and their waves, needs, filters, pages, routes (hash <-> route), node logs, timeline. */
(function () {
  "use strict";
  const B = typeof module !== "undefined" && module.exports ? require("./board_base.js") : window.ccbBoard;
  const { PAGE_ROWS, CLI_HINT_RE, KINDS, SIDES, hasOwn, isStr, str, byPid, validRunId, validProblemId, validProject,
    parseWave, stripTitle, runName, nodeName, timeOf, isRunning, planOf, fmtWhen, words } = B;

  // ---- relations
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
  /** The plans of `project` in the server's order (repo row `plan_order`, `names.plans_order`: running first, then the
   *  newest P first); plans it does not list (an older server) after them, newest created first. */
  function plansOf(runs, project, repos) {
    const row = (repos || []).find((x) => x.project === project);
    const order = new Map(((row && row.plan_order) || []).map((id, i) => [id, i]));
    const at = (r) => (order.has(r.id) ? order.get(r.id) : order.size);
    return runs.filter((r) => r.kind === "plan" && r.project === project)
      .sort((a, b) => at(a) - at(b) || (at(a) === order.size ? timeOf(b.created) - timeOf(a.created) : 0));
  }
  function repoPlans(runs, project, repos) {
    const all = plansOf(runs, project, repos);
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
  function needSentence(n, title, r) {
    const t = r ? runName(r) : stripTitle(title) || n.run;      // `r`: its run, named as `names` says (runName)
    const node = n.node ? " " + nodeName(r, n.node) : "";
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
  function handlingSentence(n, r) {
    const node = n.node ? " " + nodeName(r, n.node) : "";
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
  /** The browser tab's title: "(N) ccbridge" for the runs that need Ve, prefixed by "[W waiting, Q quiet]" for the
   *  Terminal repos whose Claude pane waits for his answer and the other ones where nothing runs any more (runs.json
   *  `terminal_waiting`, `terminal_quiet`: current on every tab); a count of 0 is left out. */
  function tabTitle(needs, waiting, quiet) {
    const t = needs.length > 0 ? "(" + needs.length + ") ccbridge" : "ccbridge";
    const pre = [waiting > 0 ? waiting + " waiting" : "", quiet > 0 ? quiet + " quiet" : ""].filter(Boolean).join(", ");
    return pre ? "[" + pre + "] " + t : t;
  }

  // ---- routes: #/  #/r/<project>[/plans|/needs]  #/r/<project>/plan/<id>[/checklist|/timeline]
  //              #/r/<project>/run/<id>[/timeline]   query: p, status, kind, plan, side, q, page
  //              #/terminal[/<repo key>[/<pane 0-3>]]  (the Terminal tab: term.js, no query; a pane: shown alone)
  //              #/eureka[/<repo key>]  (the Eureka tab: eureka_tab.js, no query)
  //              #/logs[/<stream>[/<repo key>]]  (the Log tab: logs.js, no query)
  const ROUTE_DEFAULTS = { view: "home", project: null, id: null, tab: "", p: null, status: "", kind: "", plan: "",
    side: "all", q: "", page: 1, term: null, termPane: null, eureka: null, logStream: null, logKey: null };
  const LOG_STREAM_RE = /^(?:claude|mast|orch)$/;
  const TERM_PANE_RE = /^[0-3]$/;                  // the Terminal tab's cards: the shell, Claude Code 1-3
  const LOG_KEY_RE = /^(?:[0-9a-f]{12}|standalone|all|app)$/;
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
    if (parts[0] === "terminal" && (parts.length <= 2 || (parts.length === 3 && TERM_PANE_RE.test(str(parts[2]))))) {
      r.view = "terminal";
      r.term = validProject(parts[1]) ? parts[1] : null;
      r.termPane = r.term && parts.length === 3 ? parseInt(parts[2], 10) : null;   // a notification's deep link (G-16)
      return r;
    }
    if (parts[0] === "overview" && parts.length === 1) { r.view = "overview"; return r; }
    if (parts[0] === "eureka" && parts.length <= 2) {
      r.view = "eureka";
      r.eureka = validProject(parts[1]) ? parts[1] : null;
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
  /** Shaped like a `names` short ref (P3, P3.T2, REQ-38.T1, P3.T1.R1; any case), not a run id. */
  const REF_RE = /^(?:p\d+|req-\d+)(?:\.t\d+(?:\.r\d+)?)?$/i;
  /** The runs of the route's repo whose runs.json `ref` is the route's id when that id is not a run id but is shaped
   *  like a short ref (`#/r/ccbridge/plan/P3`, any case), else null: [] none has it, 2+ it is ambiguous (two folders
   *  of one project are numbered apart, like `names.resolve` says). */
  function refMatches(r, runs, byId) {
    if ((r.view !== "plan" && r.view !== "run") || !isStr(r.id) || !r.project || byId.has(r.id) || !REF_RE.test(r.id)) return null;
    const want = r.id.toLowerCase();
    return runs.filter((x) => x.project === r.project && isStr(x.ref) && x.ref.toLowerCase() === want);
  }
  /** A route naming a run by its short ref (`#/r/ccbridge/plan/P3`, `#/r/ccbridge/run/P3.T2`, any case: runs.json
   *  `ref`) -> the route of that run by its id (a plan: its plan page), else null (an id, no run of the repo has it, or
   *  more than one: the page says so, `refMatches`). */
  function refRoute(r, runs, byId) {
    const m = refMatches(r, runs, byId);
    if (!m || m.length !== 1) return null;
    const run = m[0];
    const view = run.kind === "plan" ? "plan" : "run";
    return Object.assign({}, r, { view, id: run.id, tab: view === r.view ? r.tab : (view === "plan" ? PLAN_TABS : RUN_TABS)[0] });
  }
  function routeHash(r) {
    const e = encodeURIComponent;
    if (r.view === "terminal") return "#/terminal" + (validProject(r.term) ? "/" + e(r.term)
      + (TERM_PANE_RE.test(String(r.termPane)) ? "/" + r.termPane : "") : "");
    if (r.view === "overview") return "#/overview";
    if (r.view === "eureka") return "#/eureka" + (validProject(r.eureka) ? "/" + e(r.eureka) : "");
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

  // ---- decision markers (webapi.plan_graph)
  const WARN_WORDS = { unmarked: "no decision marker", req_canceled: "REQ canceled", req_failed: "REQ failed" };
  /** A step's marker badge: {text, cls, title} (title: the hover text), null without a marker. */
  function decisionBadge(dec, pid) {
    const e = dec && dec.steps.get(pid);
    if (!e) return null;
    if (e.kind === "req") {
      const st = e.verdict || e.state;
      return { text: e.req + (st ? " · " + st : ""), cls: "dm req",
        title: "decided by Eureka " + e.req + (e.state ? ": " + e.state : "") + (e.verdict ? ", verdict " + e.verdict : "") };
    }
    if (e.kind === "no_req") return { text: "no-req", cls: "dm noreq", title: "decided without a REQ: " + (e.reason || "no reason given") };
    return { text: "build", cls: "dm build", title: "not a decision (build step)" };
  }
  /** A step's warnings as {text, title}, null without: the short words shown and the full lines on hover. */
  function decisionWarn(dec, pid) {
    const ws = dec && dec.warnings.get(pid);
    if (!ws) return null;
    return { text: "⚠ " + ws.map((w) => (hasOwn(WARN_WORDS, w.code) ? WARN_WORDS[w.code] : words(w.code))).join(", "),
      title: ws.map((w) => w.text || w.code).join("\n") };
  }

  /** The Overview tab's count from runs.json (the label until the feed answers, docs/overview.md "Contract: web tab"):
   *  open plans whose steps are not all closed (none yet counts, as overview_feed.running), less the orphaned ones
   *  (owner gone) unless a task of theirs runs, as the feed's `active`. The feed's own `running` wins once read. */
  function runningPlans(runs) {
    const busy = new Set();
    for (const r of runs) if (r.kind !== "plan" && isRunning(r) && planOf(r)) busy.add(planOf(r));
    return runs.filter((r) => r.kind === "plan" && r.open && !(r.total > 0 && r.done >= r.total) &&
      (!r.orphan || busy.has(r.id))).length;
  }

  Object.assign(B, { decisionBadge, decisionWarn, tasksOfPlan, problemsOf, childrenOf, waveColumns, planLayout, chunk, unlinkedTasks, DONE_PLANS,
    termProject, plansOf, repoPlans, needsByRun, matchText, runMatches, repoRuns, sideCounts, needSentence, handlingSentence,
    handlingChip, isCliHint, runningPlans, pageOf, pagerItems, tabTitle, parseRoute, takeSecret, refMatches, refRoute, routeHash, runRoute, splitLines,
    nodeLog, fmtTs, nodeDecisions, timelineItems });
})();

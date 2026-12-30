/* ccbridge board, Eureka page: window.EurekaPage = {mount(el, feed), unmount(), onLive}. Left: Eureka's panes with their terminals;
   middle: the questions (in work, answered and to be used, done, parked ideas); right: the chosen question: its rule, what was
   measured, runs and cost, the answer, which step gave it and who must use it.
   Reads while mounted and visible only: GET /api/eureka.json (webeureka: a REQ's `detail`) every ASK_MS and GET
   /api/term/eurekas (webterm_eurekas) every PANES_MS; each half works without the other (the panes need the login).
   The panes are the Terminal tab's own parts (term_*.js, `L.parts`) run as a second view, with a pid (7 or `e:<owner>`) instead
   of a pane number: Restart is the POST {op: restart}, Stop the POST {op: close, if_idle: true}: the server keeps a pane that
   has an open question. The page opens no pane (ccbridge does, under its limit and memory checks) and never types into one.
   What it read last (questions, panes) is kept in memory while the board's page lives: the next visit draws it in the same turn and
   asks behind it; a first visit draws the shell's own copy of eureka.json (`feed.eurekaAnswer()`). A refresh puts in only what differs
   (`refill`). After a 403 or 404 nothing of it is kept.
   The repository is the route's (`#/eureka[/<key>]`). Texts from the server go in with textContent only. Styles: eureka.css.
   Under node (`module` defined) `create(env)` and the pure helpers are exported for tests/test_web_eureka_page.py. */
(function () {
  "use strict";
  const REDRAW = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const node = typeof module !== "undefined" && module.exports;
  const PANES_MS = 3000, ASK_MS = 5000, LATE_MS = 400, FADE_MS = 300;
  const COLLAPSE_OVER = 2;                         // more live panes than this: terminals closed by default
  const DONE_SHOWN = 8, IDEAS_SHOWN = 6;
  const OPEN = ["submitted", "working", "input_required"];
  const ENDED = ["completed", "failed", "canceled", "rejected"];
  const STATES = ["running", "exited", "waiting", "stopped"];
  const MARKS = ["working", "queued", "waiting", "asleep"];       // a pane-less row's mark (server: req_live)
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // = eureka_ids.OWNER_RE: `<repo-name>/p<1-6>` (any name without "/", "#", control characters) or `app:<name>`, another
  // person's with `<person>:` in front
  const PID_RE = /^e:(?:[^\s\/#\x00-\x1f\x7f][^\/#\x00-\x1f\x7f]{0,199}\/p[1-6]|(?:[a-z][a-z0-9]{0,15}:)?app:[a-z0-9][a-z0-9-]{0,39})$/;
  const VERDICTS = { adopt: ["adopt", "adopted"], adopt_conditional: ["adopt with a condition", "adopted with a condition"],
    reject: ["reject", "rejected"], inconclusive: ["unclear", "unclear"] };
  const WAYS = { reading: "Answered by reading alone, no test.", test: "Answered by a test.", both: "Answered by reading and a test." };
  const isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v);
  const isStr = (v) => typeof v === "string";
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const str = (v, n) => (isStr(v) ? v.slice(0, n || 400) : "");
  const list = (v) => (Array.isArray(v) ? v : []);
  const two = (n) => (n < 10 ? "0" : "") + n;

  // ---- pure helpers: the questions
  /** 7.125 -> "7.13", 71 -> "71", 1234.5 -> "1235". */
  function short(v) {
    if (!isNum(v)) return "–";
    const a = Math.abs(v);
    return String(Number(v.toFixed(a >= 100 ? 0 : a >= 10 ? 1 : a >= 0.1 || a === 0 ? 2 : 4)));
  }
  const amount = (v) => (isNum(v) ? short(v) : str(v, 40).replace(/%$/, " %"));
  const money = (v) => "$" + (Number.isInteger(v) ? String(v) : v.toFixed(2));
  const metricName = (m) => str(m, 200).replace(/_/g, " ");
  function day(iso) {
    const d = isStr(iso) ? new Date(iso) : null;
    return d && isFinite(d.getTime()) ? d.getDate() + " " + MONTHS[d.getMonth()] : "";
  }
  function when(ts) {
    const d = new Date(ts * 1000);
    return d.getDate() + " " + MONTHS[d.getMonth()] + " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }
  function words(items, last) {
    return items.length < 2 ? items.join("") : items.slice(0, -1).join(", ") + " " + (last || "and") + " " + items[items.length - 1];
  }
  /** eureka.json made safe: {reqs, ideas}; null for anything else. */
  function normalize(j) {
    if (!isObj(j) || !Array.isArray(j.reqs)) return null;
    const reqs = j.reqs.filter((r) => isObj(r) && /^REQ-\d{1,9}$/.test(r.id) && OPEN.concat(ENDED).includes(r.state)).map((r) => {
      const d = isObj(r.detail) ? r.detail : {}, b = isObj(r.budget) ? r.budget : {}, u = isObj(r.usage) ? r.usage : {};
      return { id: r.id, repo: str(r.repo, 1000), project: str(r.project, 200), kind: str(r.kind), question: str(r.question), title: str(r.title), name: str(r.name, 600),
        plan: str(r.plan, 80), state: r.state, verdict: str(r.verdict, 40), created: str(r.created, 40), updated: str(r.updated, 40), needsAck: r.needs_ack === true,
        ack: isObj(r.ack) ? { task: str(r.ack.task), none: r.ack.none === true } : null, sleep: isObj(r.sleep) ? str(r.sleep.text, 600) || "asleep" : "",
        live: isObj(r.sleep) ? str(r.sleep.live, 20) : "",
        sessions: isNum(u.sessions) ? u.sessions : 0, usd: isNum(u.usd) ? u.usd : 0, capSessions: isNum(b.sessions) ? b.sessions : null,
        capUsd: isNum(b.usd) ? b.usd : null, waiting: list(r.waiting_tasks).filter(isStr),
        decision: str(d.decision, 1000), fallback: str(d.default, 1000), whole: str(d.question, 12000), rule: isObj(d.rule) ? d.rule : null, analysis: isObj(d.analysis) ? d.analysis : null,
        way: Object.prototype.hasOwnProperty.call(WAYS, d.answered_by) ? d.answered_by : "", result: str(d.result, 12000), judgment: str(d.judgment, 12000),
        override: str(d.override, 1000), ask: str(d.ask, 1000), evidence: list(d.evidence).filter(isStr), seen: list(d.seen).filter((x) => isObj(x) && isNum(x.value)), seenOlder: d.seen_older === true,
        users: list(d.users).filter((x) => isObj(x) && isStr(x.id)).map((x) => ({ id: x.id, title: str(x.title) || x.id })) };
    });
    const ideas = list(j.ideas).filter((i) => isObj(i) && isStr(i.id) && isStr(i.text) && ["parked", "promoted", "dropped"].includes(i.state))
      .map((i) => ({ id: i.id, repo: str(i.repo, 1000), project: str(i.project, 200), text: str(i.text), state: i.state, created: str(i.created, 40), req: str(i.req, 40) }));
    return { reqs, ideas };
  }
  /** Its name, as its Eureka pane has it: "P21: REQ-57: title", "P18: ✓ REQ-56: title", "... (asleep)" (server: webeureka._name). */
  const nameOf = (r) => r.name || (r.plan ? r.plan + ": " : "") + r.id + ": " + (r.title || r.question || "untitled");
  const GROUPS = ["In work", "Answered, the factory must use it", "Ended without an answer, still to be acknowledged", "Done"], DONE = 3;
  /** Its place in GROUPS. Every ended question needs the orchestrator's acknowledgement, but only a completed one has an answer to use. */
  const groupOf = (r) => (OPEN.includes(r.state) ? 0 : !r.needsAck ? DONE : r.state === "completed" ? 1 : 2);
  const verdictOf = (r, used) => (Object.prototype.hasOwnProperty.call(VERDICTS, r.verdict) ? VERDICTS[r.verdict][used ? 1 : 0] : "answered");
  /** The word beside a question and its tone (the dot); the word alone says it. */
  function stateOf(r) {
    if (r.state === "input_required") return ["asks the orchestrator", "need"];
    if (r.state === "completed") return [verdictOf(r, !r.needsAck), r.needsAck ? "need" : /^adopt/.test(r.verdict) ? "ok" : "off"];
    if (r.state === "failed") return ["no answer", "bad"];
    if (r.state === "rejected") return ["turned down", "off"];
    if (r.state === "canceled") return ["canceled", "off"];
    if (r.sleep) return r.live === "working" ? ["a test runs", "run"] : r.live === "queued" ? ["a test is queued", "off"] : r.live === "unsure" ? ["worker not seen", "off"] : ["asleep", "off"];
    if (r.state === "submitted") return ["waits", "off"];
    return r.rule ? ["testing", "run"] : ["reading", "run"];
  }
  /** The steps of one question: [name, "done" | "now" | "later" | "none"]; reading alone has no rule and no runs. */
  function stepsOf(r) {
    const ended = !OPEN.includes(r.state), answered = r.state === "completed";
    const names = r.way === "reading" ? ["Question", "Reading", "Answer", "Used"] : r.way === "both" ? ["Question", "Reading", "Rule locked", "Runs", "Answer", "Used"]
      : ["Question", "Rule locked", "Runs", "Answer", "Used"];
    let at;                                        // how many steps are done
    if (answered) at = names.length - (r.needsAck ? 1 : 0);
    else if (r.rule) at = 2;
    else at = r.state === "submitted" ? 0 : 1;
    return names.map((n, i) => [n, i < at ? "done" : ended && !answered ? "none" : i === at ? "now" : "later"]);
  }
  /** The locked rule as sentences. */
  function ruleText(r) {
    const q = r.rule;
    if (!q) {
      return r.way === "reading" ? "None needed: reading was enough, so no test ran."
        : OPEN.includes(r.state) ? "Not locked yet. Eureka writes the rule before the first run; an answer found by reading needs none."
          : "No rule was locked and no test ran.";
    }
    const arms = list(q.arms).filter(isStr), others = arms.filter((a) => a !== q.baseline);
    if (q.method === "judgment") return "A person looks at " + words(arms) + " and chooses.";
    const worse = (d) => (d === "lower" ? "higher" : "lower");
    let t = "Adopt " + words(others, "or") + " if " + metricName(q.metric) + " is at least " + amount(q.min_effect) + " "
      + (q.direction === "lower" ? "lower" : "higher") + " than with " + str(q.baseline);
    const g = list(q.guardrails).filter(isObj).map((x) => metricName(x.metric) + (parseFloat(x.max_regression) === 0 ? " gets no " : " gets at most " + amount(x.max_regression) + " ") + worse(x.direction));
    t += (g.length ? " and " + words(g) : "") + ".";
    const looks = list(q.looks).filter(isNum);
    if (looks.length) t += (looks.length > 1 ? " Looks after " : " One look, after ") + words(looks.map(String)) + " runs per arm.";
    else if (isNum(q.min_runs)) t += " One look, at all runs, with at least " + q.min_runs + " per arm.";
    return t;
  }
  /** The measured arms on one axis: {title, legend, limit 0..100, rows: [{name, n, value, x, lo, w, tip}]}, or null. */
  function chartOf(r) {
    const a = r.analysis, q = r.rule;
    const arms = a && q ? list(a.arms).filter((x) => isObj(x) && isStr(x.name) && isNum(x.mean)) : [];
    if (!arms.length) return null;
    const vals = [];
    for (const x of arms) for (const v of [x.mean, x.lo, x.hi]) if (isNum(v)) vals.push(v);
    if (isNum(a.limit)) vals.push(a.limit);
    const lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), span = (hi - lo) * 1.08 || 1;
    const at = (v) => Math.round((v - lo) / span * 1000) / 10;
    const pct = isNum(q.confidence) ? short(q.confidence * 100) + " %" : "";
    const rows = arms.map((x) => {
      const ranged = isNum(x.lo) && isNum(x.hi);
      const base = x.name === q.baseline;
      return { name: x.name + (base ? ", today" : ""), n: isNum(x.n) ? x.n : 0, value: short(x.mean), x: at(x.mean), lo: ranged ? at(x.lo) : null,
        w: ranged ? Math.round((at(x.hi) - at(x.lo)) * 10) / 10 : null,
        tip: ranged ? short(x.lo) + " to " + short(x.hi) : base ? "the others are measured against it" : "no range yet" };
    });
    const more = q.direction === "higher";
    return { title: metricName(q.metric).replace(/^./, (c) => c.toUpperCase()) + (more ? ", more is better" : ", less is better"), rows, limit: isNum(a.limit) ? at(a.limit) : null,
      legend: "Dot: the average." + (rows.some((x) => x.lo !== null) ? " Bar: the range it can lie in" + (pct ? " (" + pct + ")" : "") + ", against " + str(q.baseline) + "." : "")
        + (isNum(a.limit) ? " Dashed line: the limit in the rule, " + short(a.limit) + "." : "") };
  }
  /** Runs and cost so far: [[label, value]]. */
  function factsOf(r) {
    const out = [], q = r.rule, a = r.analysis;
    if (q && q.method !== "judgment") {
      // a.runs: all runs made; an arm's n stops at the last look
      const n = a && isNum(a.runs) ? a.runs : a ? Math.min(...list(a.arms).filter(isObj).map((x) => (isNum(x.n) ? x.n : 0)), Infinity) : 0;
      const done = isFinite(n) ? n : 0;
      out.push(["Runs per arm", done + (isNum(q.max_runs) ? " of " + q.max_runs : "")]);
      const next = list(q.looks).filter(isNum).find((x) => x > done);
      if (OPEN.includes(r.state) && next !== undefined) out.push(["Next look", "run " + next]);
    }
    out.push(["Sessions", r.sessions + (r.capSessions === null ? "" : " of " + r.capSessions)]);
    out.push(["Cost", money(r.usd) + (r.capUsd === null ? "" : " of " + money(r.capUsd))]);
    if (r.state === "completed" && day(r.updated)) out.push(["Answered", day(r.updated)]);
    return out;
  }
  /** The answer in a result.md, headings and markup left out: a paragraph that says "Answer: ...", else the first one under a heading "Answer ..." / "Decision ...",
      else the first one outside a "Question" part; a paragraph that only repeats the question is passed over. */
  function firstText(md) {
    let part = "", any = "", code = false;
    const found = [], lines = [];
    const flush = () => {
      const t = lines.splice(0).join(" ").replace(/\*\*|`/g, "").replace(/\s+/g, " ").trim();
      if (!t) return;
      any = any || t;
      if (!/^question\b\s*[.:]/i.test(t) && !/\?$/.test(t)) found.push([part, t]);
    };
    for (const l of md.split("\n")) {
      const h = /^\s*#+\s*(.*)$/.exec(l);
      if (/^\s*```/.test(l)) { flush(); code = !code; } else if (code) continue;
      else if (h) { flush(); part = /^(the |question and )?(answer|decision)\b/i.test(h[1]) ? "answer" : /^question\b/i.test(h[1]) ? "question" : ""; }
      else if (!l.trim() || /^\s*(---|\|)/.test(l)) flush();
      else lines.push(l);
    }
    flush();
    const hit = found.find((x) => /^answer\s*[.:]/i.test(x[1])) || found.find((x) => x[0] === "answer") || found.find((x) => x[0] !== "question"), t = hit ? hit[1] : any;
    return t.length > 600 ? t.slice(0, 599) + "…" : t;
  }
  /** {title, text, way, use}: the answer, which step gave it, who must use it. */
  function answerOf(r) {
    const first = firstText(r.result), names = words(r.users.map((u) => u.title));
    const fall = r.fallback ? "If it stays unclear: " + r.fallback : "";
    if (OPEN.includes(r.state)) {
      return { title: r.state === "submitted" ? "In line" : "Not decided yet", way: "", text: fall || "No answer yet.", use: "" };
    }
    const title = r.state === "completed" ? "Answer: " + verdictOf(r, false) : r.state === "failed" ? "No answer" : r.state === "rejected" ? "Turned down" : "Canceled";
    const own = r.users.find((u) => r.ack && u.id === r.ack.task);
    const answered = r.state === "completed";
    const use = r.needsAck ? (answered ? "Must use it: the orchestrator, for a task or with a reason why none is needed." : "There is no answer to use. The orchestrator still has to acknowledge that.")
      : own ? (answered ? "Used by: " : "Acknowledged for: ") + own.title : r.ack && r.ack.none ? "No task was needed for it." : "";
    return { title, text: first || (r.verdict === "inconclusive" && fall) || (r.state === "completed" ? "Eureka left no text." : "It ended without a result."), way: WAYS[r.way] || "",
      use, wait: r.needsAck && names ? names : "" };
  }

  // ---- pure helpers: the panes
  /** The server's answer -> {max, memory: {ok, why}, v, rows}; rows of unknown shape are left out. */
  function normalizePanes(j) {
    const rows = [];
    for (const x of (isObj(j) ? list(j.eurekas) : []).slice(0, 500)) {
      if (!isObj(x) || !(x.pid === 7 || (isStr(x.pid) && PID_RE.test(x.pid)))) continue;
      const repo = str(x.repo, 200) || str(j.repo, 200);
      if (!repo) continue;
      const label = str(x.label, 120) || str(x.owner, 120) || "shared";
      const reqs = list(x.reqs).slice(0, 50).filter((q) => isObj(q) && isStr(q.id)).map((q) => ({ id: str(q.id, 40), state: str(q.state, 40), question: str(q.question, 200), plan: str(q.plan, 80),
        until: isNum(q.asleep_until) && q.asleep_until > 0 ? q.asleep_until : null }));
      rows.push({ repo, pid: x.pid, owner: isStr(x.owner) ? str(x.owner, 200) : null, label, name: str(x.name, 300).trim() || label,
        state: STATES.includes(x.state) ? x.state : "exited", why: str(x.waiting, 1000), asleep: x.asleep === true, mark: x.state === "waiting" && MARKS.includes(x.mark) ? x.mark : null,
        running: list(x.running).filter(isStr).slice(0, 20).map((n) => str(n, 120)), launched: isNum(x.launched) && x.launched > 0 ? x.launched : null,
        turn: isNum(x.turn) && x.turn > 0 ? x.turn : null, reqs, current: str(x.current, 40) || null, currentLabel: str(x.current_label, 200), moves: x.moves === true });
    }
    const m = isObj(j) && isObj(j.memory) ? j.memory : {};
    return { max: isObj(j) && Number.isInteger(j.max) && j.max > 0 ? j.max : 6, memory: { ok: typeof m.ok === "boolean" ? m.ok : null, why: str(m.why) },
      v: isObj(j) && isStr(j.v) ? j.v : null, rows };
  }
  /** A pane that exists (running, exited or stopped); "waiting" is an owner whose Eureka has no pane yet. */
  const isLive = (row) => row.state !== "waiting";
  const reqLine = (q) => (q.plan ? q.plan + ": " : "") + q.id + " · " + q.state.replace(/_/g, " ") + (q.question ? " · " + q.question : "");
  /** The counts above the panes. `one`: of one repository; the limit holds for each repository by itself. */
  function headLine(d, rows, one) {
    const m = d.memory, count = MARKS.map((k) => [k, rows.filter((r) => r.mark === k).length]).filter(([, n]) => n).map(([k, n]) => n + " " + k);
    const live = rows.filter(isLive).length;
    return [one ? live + " of " + d.max + " live" : live + " live, at most " + d.max + " per repository", ...count, m.ok === true ? "memory ok" : m.ok === false ? "memory low: " + (m.why || "no reason given") : "memory: " + (m.why || "unknown")];
  }
  /** A pane whose open questions all sleep: until when at the latest (an event may wake one earlier); "" when one is awake. */
  function sleepLine(r) {
    if (!r.reqs.every((q) => q.until !== null)) return "";
    const first = r.reqs.reduce((a, b) => (b.until < a.until ? b : a)), name = (first.plan ? first.plan + ": " : "") + first.id;
    return (r.reqs.length === 1 ? "Its question sleeps" : "Its " + r.reqs.length + " questions sleep") + ", until " + when(first.until) + " at the latest" + (r.reqs.length === 1 ? ": " : " for the first, ") + name;
  }
  /** {now, next}: what the pane does, and its line of open questions with the times. */
  function paneLines(r) {
    const cur = r.current ? r.reqs.find((q) => q.id === r.current) : null;
    const named = cur && r.currentLabel && r.name.endsWith(r.currentLabel);       // the card's name says it: here the question itself
    let now = named ? (cur.state === "input_required" ? "Asks the orchestrator. Its question: " : "Works on: ") + (cur.question || cur.id)
      : cur ? "Works on " + (r.currentLabel || reqLine(cur)) : r.reqs.length ? sleepLine(r) || "Has not started a question yet" : "No open question";
    if (!isLive(r)) {
      now = r.mark === "working" || r.mark === "queued" ? (r.mark === "working" ? "Asleep while this runs: " : "Asleep, in line to run: ") + (r.running.join(", ") || "its worker")
        : (r.mark === "asleep" || (r.mark === null && r.asleep) ? "Asleep: " : "Opens by itself. It waits: ") + (r.why || "no reason given");
    } else if (r.state !== "running") now = "Not running. " + now;
    const next = r.reqs.filter((q) => q.id !== r.current);
    const times = [r.launched ? "Started " + when(r.launched) : "", r.turn ? "last turn " + when(r.turn) : ""].filter(Boolean).join(", ");
    return { now, tip: cur ? reqLine(cur) : "", next, times: times ? times + "." : "" };
  }

  function create(env) {
    const doc = env.document, win = env.window, hold = REDRAW.holdOf(env);
    const api0 = { onLive: null };
    const E = { on: false, el: null, key: null, L: null, A: null, failed: "", panes: null, panesErr: "", live: null, cards: new Map(), wide: null,
      ask: null, askText: "", askErr: "", etag: null, askAt: null, panesAt: null, seen: null, late: false, tL: null, faded: new Set(), tF: new Set(), picked: null, all: new Set(), tP: null, tA: null, busyP: false, busyA: false, repos: [], gen: 0 };
    let R = null;                                  // the mounted page's elements
    const now = () => (env.now ? env.now() : Date.now());
    const gone = (status) => status === 403 || status === 404;       // closed or deleted: what was known of it is not shown again

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = text;
      return e;
    }
    function add(e, ...kids) { e.append(...kids.filter((k) => k !== null && k !== undefined)); return e; }
    function btn(cls, text, fn) {
      const b = el("button", cls, text);
      b.setAttribute("type", "button");
      b.addEventListener("click", fn);
      return b;
    }
    const at = (e, css) => { if (e.style) Object.assign(e.style, css); return e; };
    const say = (e, text) => { if (e.textContent !== text) e.textContent = text; e.className = "eu-err" + (text ? "" : " hidden"); };

    /** What a failed refresh says besides: since when what stands here stands. */
    const since = (at) => (at === null ? "" : ". This page is old: it shows what was known at " + new Date(at).toLocaleTimeString());
    /** "Loading…", but only after LATE_MS: until then the empty place says enough. */
    const wait = (text) => (E.late ? [el("p", "eu-none", text)] : []);
    /** The one motion (shell.css) for what a person sees here for the first time: once, and gone before a poll could add a row to it. */
    function fade(what, nodes) {
      if (E.faded.has(what)) return;
      E.faded.add(what);
      for (const [e, cls] of nodes) e.className += " " + cls;
      const t = env.setTimeout(() => { E.tF.delete(t); for (const [e, cls] of nodes) e.className = e.className.split(" ").filter((c) => c !== cls).join(" "); }, FADE_MS);
      E.tF.add(t);
    }

    // ---- polls: one timer each, none while unmounted or hidden
    function stopTimers() { for (const k of ["tP", "tA"]) if (E[k] !== null) { env.clearTimeout(E[k]); E[k] = null; } }
    function later(k, fn, ms) {
      if (E[k] !== null) env.clearTimeout(E[k]);
      E[k] = !E.on || doc.hidden ? null : env.setTimeout(() => { E[k] = null; fn(); }, ms);
    }
    function forgetAsk() { E.ask = null; E.askText = ""; E.etag = null; E.askAt = null; }
    /** The shell's own answer of eureka.json, when it is newer to this page: read already, so it is there in this turn. */
    function takeAsk(feed) {
      const a = feed && feed.eurekaAnswer ? feed.eurekaAnswer() : null;
      if (!a || a === E.seen) return;
      E.seen = a;
      if (gone(a.status)) { forgetAsk(); return; }
      const d = a.status === 200 ? normalize(a.json) : null, at = d ? Date.parse(a.json.generated) : NaN;
      if (!d || (E.ask && E.askAt !== null && at <= E.askAt)) return;
      E.ask = d; E.askText = a.text; E.etag = a.etag; E.askAt = at > 0 ? at : null;
    }
    async function pollAsk() {
      if (!E.on || doc.hidden || E.busyA) return;
      E.busyA = true;
      const gen = E.gen;
      try {
        const headers = E.etag ? { "If-None-Match": E.etag } : {};
        const r = await env.fetch("/api/eureka.json", { headers, cache: "no-store", credentials: "same-origin", redirect: "error" });
        if (r.status !== 304) {
          if (gone(r.status) && gen === E.gen) { forgetAsk(); renderHead(); renderAsk(); }
          if (r.status !== 200) throw new Error("the board answered " + r.status);
          const text = await r.text(), d = normalize(JSON.parse(text));
          if (!d) throw new Error("an answer of unknown shape");
          if (gen === E.gen) {
            const changed = text !== E.askText || !E.ask;
            E.etag = r.headers.get("etag"); E.askText = text; E.ask = d; E.askErr = "";
            if (changed) { renderHead(); renderAsk(); }
          }
        }
        if (gen === E.gen) { E.askErr = ""; E.askAt = now(); }
      } catch (e) { if (gen === E.gen) E.askErr = "Could not read the questions: " + String(e && e.message || e) + since(E.ask ? E.askAt : null); }
      E.busyA = false;
      if (!E.on) return;
      say(R.askErr, E.askErr);
      if (gen === E.gen) { if (!E.ask) renderAsk(); later("tA", pollAsk, ASK_MS); } else pollAsk();
    }
    async function pollPanes() {
      if (!E.on || !E.A || doc.hidden || E.busyP) return;
      E.busyP = true;
      const gen = E.gen;
      let d = null;
      try { d = normalizePanes(await E.A.api("GET", "/api/term/eurekas")); if (gen === E.gen) { E.panesErr = ""; E.panesAt = now(); } }
      catch (e) {
        if (gen === E.gen) {
          if (e && gone(e.status)) E.panes = null;
          E.panesErr = E.A.S.locked ? "" : "Could not read the panes: " + String(e && e.message || e) + since(E.panes ? E.panesAt : null);
        }
      }
      E.busyP = false;
      if (!E.on) return;
      if (gen !== E.gen) { pollPanes(); return; }
      if (d) {
        const n = d.rows.filter(isLive).length;
        if (n !== E.live) { E.live = n; if (api0.onLive) api0.onLive(n); }
      }
      say(R.panesErr, E.panesErr);
      if (d && (!E.panes || d.v === null || d.v !== E.panes.v)) { E.panes = d; renderHead(); renderPanes(); } else if (!d) renderPanes();
      if (!E.A.S.locked) later("tP", pollPanes, PANES_MS);
    }
    function onVisible() { if (doc.hidden) stopTimers(); else { pollAsk(); pollPanes(); } }

    // ---- the repository: the route's, or all
    const repoOf = (key) => E.repos.find((r) => r.key === key) || null;
    const repoName = (key) => { const r = repoOf(key); return r ? r.name : key; };
    const paneRows = () => (!E.panes ? [] : E.key ? E.panes.rows.filter((r) => r.repo === E.key) : E.panes.rows);
    function ofRepo(x) {
      if (!E.key) return true;
      const r = repoOf(E.key);
      return r && r.path ? x.repo === r.path : x.project === E.key;
    }
    function routeKey() {
      const m = /^#\/eureka\/([^\/?]+)/.exec(String(win.location.hash || ""));
      try { return m ? decodeURIComponent(m[1]) : null; } catch (e) { return null; }
    }
    function onHash() {
      if (!/^#\/eureka(\/|$)/.test(String(win.location.hash || "")) || routeKey() === E.key) return;
      E.key = routeKey();
      renderHead(); renderPanes(); renderAsk();
    }
    function renderHead() {
      if (hold(R.sel, renderHead)) return;
      const keys = E.repos.map((r) => r.key), paths = new Set(E.repos.map((r) => r.path));
      for (const r of E.panes ? E.panes.rows : []) if (!keys.includes(r.repo)) keys.push(r.repo);
      for (const r of E.ask ? E.ask.reqs.concat(E.ask.ideas) : []) if (r.project && !paths.has(r.repo) && !keys.includes(r.project)) keys.push(r.project);
      if (E.key && !keys.includes(E.key)) keys.push(E.key);
      const opts = [["", "All repositories"]].concat(keys.map((k) => [k, repoName(k)]));
      const now = Array.from(R.sel.childNodes).map((o) => [o.getAttribute("value"), o.textContent]);
      if (JSON.stringify(now) !== JSON.stringify(opts)) {
        R.sel.replaceChildren(...opts.map(([v, t]) => { const o = el("option", null, t); o.setAttribute("value", v); return o; }));
      }
      R.sel.value = E.key || "";
      const parts = E.panes ? headLine(E.panes, paneRows(), !!E.key) : [];
      if (R.live.textContent !== parts.join("")) R.live.replaceChildren(...parts.map((t) => el("span", null, t)));
    }

    // ---- the panes
    function renderPanes() {
      const A = E.A, box = R.cards;
      if (hold(box, renderPanes)) return;
      if (!A) { box.replaceChildren(...(E.failed ? [el("p", "eu-none", E.failed)] : wait("Loading the panes…"))); return; }
      if (A.S.locked) {
        dropCards();
        box.replaceChildren(add(el("div", "eu-card eu-locked"), el("p", null, "The terminal is locked. " + E.L.LOCKED)));
        return;
      }
      const rows = paneRows(), keys = new Set(rows.map((r) => r.repo + "|" + r.pid));
      for (const [k, c] of E.cards) if (!keys.has(k)) { A.dispose(c.p); E.cards.delete(k); if (E.wide === k) E.wide = null; }
      R.root.className = "eu" + (E.wide ? " eu-wide" : "");
      if (!rows.length) {
        if (E.panes) E.faded.add("panes");       // the first answer is what the visit opened: a pane that a poll brings later does not move
        refill(box, !E.panes ? (E.panesErr ? [] : wait("Loading the panes…")) : [el("p", "eu-none", E.key ? "No Eureka in this repository." : "No Eureka runs. One opens by itself when a question arrives.")]);
        return;
      }
      const els = rows.map((r) => {
        const k = r.repo + "|" + r.pid;
        let c = E.cards.get(k);
        if (!c) { c = makeCard(k, r); E.cards.set(k, c); }
        update(c, r, rows.filter(isLive).length);
        return c.p.card;
      });
      if (box.childNodes.length !== els.length || els.some((e, i) => box.childNodes[i] !== e)) box.replaceChildren(...els);
      fade("panes", [[box, "m-list"]]);
    }
    function dropCards() { for (const c of E.cards.values()) E.A.dispose(c.p); E.cards.clear(); E.wide = null; }
    function makeCard(k, r) {
      const p = E.A.buildPane({ pane: r.pid, kind: "eureka", title: r.name, owner: r.owner }, r.repo, E.A.S.gen);
      p.busy = false;
      p.state = r.state;
      p.card.setAttribute("data-k", "eureka:" + k);
      const c = { k, p, row: r, user: null, count: 1, mounting: false, info: el("div", "eu-info"), foot: el("div", "eu-foot") };
      p.cardOf = c;
      c.toggle = btn("eu-b", "Show terminal", () => { c.user = !expanded(c); if (!c.user && E.wide === c.k) E.wide = null; renderPanes(); });
      c.big = btn("eu-b", "Larger", () => { E.wide = E.wide === c.k ? null : c.k; renderPanes(); });
      c.stop = btn("eu-b", "Stop", () => { onStop(p); });
      p.bRules.className = "eu-b";
      c.foot.append(c.toggle, c.big, p.bRules, c.stop);       // the parts keep painting their own button, wherever it stands
      p.card.insertBefore(c.info, p.body);
      p.card.append(c.foot);
      return c;
    }
    const expanded = (c) => (c.user !== null ? c.user : c.count <= COLLAPSE_OVER);
    function update(c, r, count) {
      const A = E.A, p = c.p;
      c.row = r;
      c.count = count;
      if (!p.busy) {
        if (r.state === "running" && p.state !== "running") {     // opened again by ccbridge: a new socket
          p.state = "running"; p.exitCode = null; A.setMsg(p, "");
          if (p.term) A.reattach(p);
        } else if (r.state !== p.state && !p.ws) { p.state = r.state; if (p.term) A.view(p); }
      }
      p.mark = r.mark;
      A.paint(p);
      A.paintName(p, { name: r.name });
      p.card.className = "tcard eu-pane" + (E.wide === c.k ? " eu-big" : "");
      const t = paneLines(r), now = el("div", "eu-now", t.now);
      if (t.tip) now.setAttribute("title", t.tip);
      const kids = [E.key ? null : el("div", "eu-repo", repoName(r.repo)), now];
      if (t.next.length) {
        const ol = el("ol", "eu-next");
        for (const q of t.next) ol.append(el("li", null, reqLine(q)));
        kids.push(add(el("div", "eu-mu"), el("div", null, "Next, oldest first:"), ol));
      }
      if (t.times) kids.push(el("div", "eu-mu", t.times));
      refill(c.info, kids.filter(Boolean));
      const live = isLive(r), open = live && expanded(c);
      c.foot.className = "eu-foot" + (live ? "" : " hidden");
      c.toggle.textContent = open ? "Hide terminal" : "Show terminal";
      c.toggle.setAttribute("aria-label", (open ? "hide" : "show") + " the terminal of " + r.name);
      c.toggle.setAttribute("aria-expanded", open ? "true" : "false");
      c.big.className = "eu-b" + (open ? "" : " hidden");
      c.big.textContent = E.wide === c.k ? "Smaller" : "Larger";
      c.big.setAttribute("aria-label", (E.wide === c.k ? "smaller" : "larger") + " terminal of " + r.name);
      c.stop.setAttribute("aria-label", "stop " + r.name);
      paintStop(c);
      p.body.className = open ? "tbody" : "tbody hidden";
      if (open) { if (!p.term) mountTerm(c); } else if (p.term) { A.unmount(p); p.body.replaceChildren(); }
    }
    function paintStop(c) { E.A.setDisabled(c.stop, c.p.busy || c.p.checking || !isLive(c.row)); }
    function mountTerm(c) {
      if (c.mounting) return;
      c.mounting = true;
      E.A.ensureAdapter().then((ad) => {
        c.mounting = false;
        const p = c.p;
        if (!E.A.alive(p) || p.term || !E.on || !isLive(c.row) || !expanded(c)) return;
        p.body.replaceChildren();
        E.A.mount(p, ad);
        if (p.state === "running") E.A.attach(p); else E.A.view(p);
      });
    }
    /** An in-page question first; true once it is answered with yes and the card is still there and idle. */
    async function sure(p, text, word) {
      p.checking = true;
      E.A.paint(p); paintStop(p.cardOf);
      let ok = false;
      try { ok = await E.A.ask(text, word); } finally { p.checking = false; if (E.A.alive(p)) { E.A.paint(p); paintStop(p.cardOf); } }
      return ok && E.A.alive(p) && !p.busy;
    }
    /** The pane's row read again after a "yes"; null: do not go on (the card says why when it is still there). */
    async function rowNow(p) {
      let row = null, why = "it is gone";
      p.checking = true;
      E.A.paint(p); paintStop(p.cardOf);
      try { row = await readRow(p); } catch (e) { why = "its state could not be read: " + String(e && e.message || e); }
      p.checking = false;
      if (!E.A.alive(p)) return null;
      E.A.setMsg(p, row ? "" : "Not restarted: " + why);
      E.A.paint(p); paintStop(p.cardOf);
      return p.busy ? null : row;
    }
    async function onRestart(p) {
      const c = p.cardOf;
      if (!c || p.busy || p.checking || (p.state !== "running" && p.state !== "exited")) return;
      const textOf = (r) => {
        const cur = r.current ? r.reqs.find((q) => q.id === r.current) : null;
        return "Restart " + r.name + " now? " + (p.state !== "running" ? "It has exited and starts again; " + E.L.talkOf(r) + "."
          : (cur ? "It works on " + cur.id + ". The restart cuts that off;" : "ccbridge sees no question in work; a turn that runs is cut off;") + " " + E.L.talkOf(r) + ".");
      };
      for (let r = c.row; ;) {
        if (!(await sure(p, textOf(r), "Restart"))) return;
        const now = await rowNow(p);                          // its account may have changed since the question was made
        if (!now) return;
        if (r.moves || !now.moves) break;                     // a "yes" to "it continues" is none to a new conversation
        r = now;
      }
      if (await E.A.restartEureka(p) && p.term) E.A.reattach(p);
      if (E.A.alive(p)) paintStop(c);
    }
    async function onStop(p) {
      const c = p.cardOf, A = E.A;
      if (!c || p.busy || p.checking || !isLive(c.row)) return;
      const r = c.row;
      if (!(await sure(p, "Stop " + r.name + " now? Its conversation ends. ccbridge keeps it running while it has an open question.", "Stop"))) return;
      p.busy = true;
      A.paint(p); paintStop(c);
      let note = "";
      try {
        const body = { repo: p.key, op: "close", if_idle: true };
        if (r.owner !== null) body.owner = r.owner;
        const j = await A.api("POST", "/api/term/eureka", body);
        if (j && j.state === "kept") note = "Not stopped: it still has an open question or works on one.";
      } catch (e) { note = "Stop failed: " + String(e && e.message || e); }
      if (!A.alive(p)) return;
      p.busy = false;
      A.setMsg(p, note);
      A.paint(p); paintStop(c);
      pollPanes();
    }
    /** The pane's row as the server has it now, or undefined. */
    async function readRow(p) {
      return normalizePanes(await E.A.api("GET", "/api/term/eurekas?repo=" + encodeURIComponent(p.key))).rows.find((x) => x.pid === p.def.pane);
    }
    /** A dropped socket's reconnect (term_conn). */
    async function eurekaState(p) {
      const r = await readRow(p);
      return { state: r ? r.state : "stopped", exit_code: null };
    }

    // ---- the questions
    /** New children; one that says the same stays the same element (selection, focus, scroll), else the focus goes back on the
     *  same row (`data-k`). Equal elements have equal handlers: each reads its row's id, or what `aria-expanded` says too. */
    function refill(box, kids) {
      const f = doc.activeElement, k = f && f.getAttribute ? f.getAttribute("data-k") : null;
      let inside = false;
      for (let n = f; k && n; n = n.parentNode) if (n === box) inside = true;
      const old = Array.from(box.childNodes), left = new Set(old), same = (o, n) => left.has(o) && o.isEqualNode(n);
      const next = kids.map((n, i) => {
        const was = old[i] && same(old[i], n) ? old[i] : old.find((o) => same(o, n));
        left.delete(was);
        return was || n;
      });
      for (const o of left) box.removeChild(o);
      next.forEach((n, i) => { const here = box.childNodes[i] || null; if (here !== n) box.insertBefore(n, here); });
      const stays = next.some((n) => { for (let x = f; x; x = x.parentNode) if (x === n) return true; return false; });
      if (!inside || (stays && doc.activeElement === f)) return;
      const walk = (n) => (n.getAttribute && n.getAttribute("data-k") === k ? n : Array.from(n.childNodes || []).reduce((a, x) => a || walk(x), null));
      const again = walk(box);
      if (again && again.focus) again.focus();
    }
    function dot(tone) { const d = el("span", "eu-dot eu-" + tone); d.setAttribute("aria-hidden", "true"); return d; }
    /** The name in `e`, its REQ id in the id's type. */
    function named(e, r) {
      const name = nameOf(r), i = name.indexOf(r.id);
      return i < 0 ? add(e, el("span", null, name)) : add(e, el("span", null, name.slice(0, i)), el("span", "eu-id", r.id), el("span", null, name.slice(i + r.id.length)));
    }
    function reqRow(r) {
      const b = btn("eu-q" + (r.id === E.picked ? " on" : ""), null, () => pick(r.id));
      const [word, tone] = stateOf(r);
      b.setAttribute("data-k", "q:" + r.id);
      if (r.id === E.picked) b.setAttribute("aria-current", "true");
      if (r.question && r.question !== r.title) b.setAttribute("title", r.question);
      return add(b, named(el("span", "eu-qt"), r), add(el("span", "eu-st"), dot(tone), el("span", null, word)),
        el("span", "eu-dec", (r.decision ? "Decides: " + r.decision : r.kind) + (E.key || !r.project ? "" : " · " + r.project)),
        el("span", "eu-use", r.sessions + (r.capSessions === null ? "" : " of " + r.capSessions) + " sessions"));
    }
    function more(k, n, shown) {
      const b = btn("eu-more", shown ? "Show fewer" : "Show " + n + " more", () => { if (shown) E.all.delete(k); else E.all.add(k); renderAsk(); });
      b.setAttribute("data-k", "more:" + k);
      b.setAttribute("aria-expanded", shown ? "true" : "false");
      return b;
    }
    function renderAsk() {
      if (hold([R.groups, R.ideas, R.detail], renderAsk)) return;
      const d = E.ask;
      if (!d) { refill(R.groups, E.askErr ? [] : wait("Loading the questions…")); R.ideas.replaceChildren(); renderDetail(null); return; }
      const reqs = d.reqs.filter(ofRepo), groups = GROUPS.map(() => []);
      for (const r of reqs) groups[groupOf(r)].push(r);
      if (!reqs.some((r) => r.id === E.picked)) {
        const busy = groups[0].filter((r) => r.state !== "submitted");
        const first = busy.find((r) => r.analysis) || busy[0] || groups[1][0] || groups[0][0] || groups[2][0] || groups[DONE][0];
        E.picked = first ? first.id : null;
      }
      const kids = [];
      GROUPS.forEach((name, i) => {
        const g = groups[i];
        if (!g.length) return;
        const cut = i === DONE && g.length > DONE_SHOWN, all = E.all.has("done");
        kids.push(el("h3", "eu-gh", name), ...(cut && !all ? g.filter((r, n) => n < DONE_SHOWN || r.id === E.picked) : g).map(reqRow));
        if (cut) kids.push(more("done", g.length - DONE_SHOWN, all));
      });
      if (!kids.length) kids.push(el("p", "eu-none", E.key ? "No question in this repository." : "No question yet. The orchestrator files one when a decision needs an answer."));
      refill(R.groups, kids);
      const ideas = d.ideas.filter(ofRepo), parked = ideas.filter((i) => i.state === "parked"), rest = ideas.filter((i) => i.state !== "parked");
      const line = (i) => add(el("div", "eu-idea"), el("span", "eu-it", i.text), el("span", "eu-mu", i.state === "parked" ? day(i.created) : i.state === "promoted" ? "became " + (i.req || "a question") : "dropped"));
      const all = E.all.has("ideas"), few = parked.slice(0, IDEAS_SHOWN), hidden = ideas.length - few.length;
      refill(R.ideas, [el("h2", null, "Parked ideas"), ...(parked.length ? (all ? parked : few).map(line) : [el("p", "eu-none", "None.")]), ...(all ? rest.map(line) : []),
        ...(hidden ? [more("ideas", hidden, all)] : [])]);
      renderDetail(reqs.find((r) => r.id === E.picked) || null);
      fade("ask", [[R.groups, "m-list"], [R.ideas, "m-in"], [R.detail, "m-in"]]);
    }
    /** The chosen question stands below the list (eureka.css: up to 2000 px). */
    const below = () => !!win.matchMedia && win.matchMedia("(max-width:2000px)").matches;
    function backToList() {
      const row = Array.from(R.groups.childNodes).find((n) => n.getAttribute("data-k") === "q:" + E.picked);
      if (!row || !row.focus) return;
      row.focus();
      if (row.scrollIntoView) row.scrollIntoView({ block: "center" });
    }
    function pick(id) {
      E.picked = id;
      renderAsk();
      if (below() && R.detail.scrollIntoView) { R.detail.focus(); R.detail.scrollIntoView({ block: "start" }); }
    }

    // ---- the chosen question
    function part(title, ...kids) { return add(el("section", "eu-part"), title ? el("h3", null, title) : null, ...kids); }
    function chart(c) {
      const box = part(c.title);
      c.rows.forEach((r, i) => {
        const plot = el("div", "eu-plot eu-c" + (i % 4));
        if (c.limit !== null) plot.append(at(el("i", "eu-lim"), { left: c.limit + "%" }));
        if (r.lo !== null) plot.append(at(el("i", "eu-range"), { left: r.lo + "%", width: r.w + "%" }));
        plot.append(at(el("i", "eu-pt"), { left: r.x + "%" }));
        const row = add(el("div", "eu-arm"), el("span", null, r.name), plot, add(el("span", "eu-v", r.value), el("span", "eu-sr", " (" + r.tip + ", " + r.n + " runs)")));
        row.setAttribute("title", r.tip + ", " + r.n + " runs");
        box.append(row);
      });
      box.append(el("p", "eu-mu", c.legend));
      return box;
    }
    function fold(k, title, ...kids) {
      const open = E.all.has("fold:" + k), body = add(el("div", "eu-fold" + (open ? "" : " hidden")), ...kids);
      const b = btn("eu-more", (open ? "Hide " : "Show ") + title, () => { if (open) E.all.delete("fold:" + k); else E.all.add("fold:" + k); renderAsk(); });
      b.setAttribute("data-k", "fold:" + k);
      b.setAttribute("aria-expanded", open ? "true" : "false");
      return add(el("div"), b, body);
    }
    function renderDetail(r) {
      if (!r) { R.detail.className = "eu-card eu-detail hidden"; R.detail.replaceChildren(); return; }
      R.detail.className = "eu-card eu-detail";
      const a = answerOf(r), c = chartOf(r), steps = el("ol", "eu-steps");
      const WORD = { done: "done", now: "now", later: "later", none: "not reached" };
      for (const [name, st] of stepsOf(r)) {
        steps.append(add(el("li", "eu-s-" + st), el("i"), add(el("span", null, (st === "done" ? "✓ " : st === "now" ? "▸ " : "") + name), el("span", "eu-sr", " (" + WORD[st] + ")"))));
      }
      const facts = el("dl", "eu-facts");
      for (const [k, v] of factsOf(r)) facts.append(add(el("div"), el("dt", null, k), el("dd", null, v)));
      const back = btn("eu-more eu-back", "↑ Back to the questions", backToList);
      back.setAttribute("data-k", "back");
      const q = r.rule, kids = [add(el("div"), back, named(el("h2"), r), r.project ? el("div", "eu-repo", r.project) : null, r.question && r.question !== r.title ? el("p", null, r.question) : null,
        r.decision ? el("p", "eu-mu", "Decides: " + r.decision) : null), steps];
      if (r.ask) kids.push(add(part("It asks the orchestrator", el("p", null, r.ask)), null));
      if (r.sleep) kids.push(el("p", "eu-mu", r.sleep));
      kids.push(part(q ? "Rule, locked before the first run" : "Rule", el("p", null, ruleText(r)),
        q && q.locked_at && day(q.locked_at) ? el("p", "eu-mu", "Locked " + when(Date.parse(q.locked_at) / 1000) + ".") : null));
      if (c) kids.push(chart(c));
      else if (q && q.method !== "judgment") kids.push(part(metricName(q.metric).replace(/^./, (x) => x.toUpperCase()), el("p", "eu-mu", "No runs analysed yet.")));
      kids.push(facts);
      const long = [];
      const text = (title, t) => { if (t) long.push(el("h3", null, title), el("div", "eu-text", t)); };
      const lines = (title, rows) => { if (rows.length) { const ul = el("ul"); for (const x of rows) ul.append(el("li", null, x)); long.push(el("h3", null, title), ul); } };
      if (r.whole.length > r.question.length) text("The whole question", r.whole);
      text("What Eureka wrote", r.result);
      text("What the person who chose was shown", r.judgment);
      lines("What the numbers say", r.analysis ? list(r.analysis.reasons).filter(isStr) : []);
      lines("Explanations it looked at", q ? list(q.hypotheses).filter(isObj).map((h) => (h.kept ? "Tested: " : "Left out: ") + str(h.text) + " (" + str(h.why) + ")") : []);
      text("Why the answer differs from the numbers", r.override);
      lines("Seen since, in real use" + (r.seenOlder ? " (the newest " + r.seen.length + ")" : ""), r.seen.map((s) => metricName(s.metric) + ": " + short(s.value) + (day(s.at) ? ", " + day(s.at) : "")));
      lines("Files kept as evidence", r.evidence);
      if (long.length) kids.push(fold(r.id, "the evidence", ...long));
      const box = add(el("section", "eu-answer"), el("h3", null, a.title), el("p", null, a.text), a.way ? el("p", "eu-way", a.way) : null, a.use ? el("p", "eu-who", a.use) : null,
        a.wait ? el("p", null, "Waits for it: " + a.wait) : null);
      if (OPEN.includes(r.state) && r.users.length) box.append(el("p", "eu-who", "Waits for the answer: " + words(r.users.map((u) => u.title))));
      kids.push(box);
      refill(R.detail, kids);
    }

    // ---- the page
    function build() {
      const root = el("div", "eu"), head = el("header", "eu-head"), sel = el("select", "eu-sel"), live = el("div", "eu-live");
      sel.setAttribute("aria-label", "repository");
      sel.addEventListener("change", () => {
        E.key = sel.value || null;
        win.location.hash = "#/eureka" + (E.key ? "/" + encodeURIComponent(E.key) : "");
        renderHead(); renderPanes(); renderAsk();
      });
      head.append(el("h1", null, "Eureka"), el("span", "eu-sub", "Answers a question by reading or with a test before the factory builds on it."), live, sel);
      const panes = el("section", "eu-panes"), cards = el("div", "eu-cards"), panesErr = el("div", "eu-err hidden");
      panes.setAttribute("aria-label", "Live Eurekas");
      panes.append(panesErr, cards);
      const mid = el("section", "eu-card eu-mid"), groups = el("div"), ideas = el("div", "eu-ideas"), askErr = el("div", "eu-err hidden");
      mid.setAttribute("aria-label", "Questions");
      mid.append(add(el("div", "eu-mh"), el("h2", null, "Questions"), el("span", "eu-mu", "choose one to see its evidence")), askErr, groups, ideas);
      const detail = el("section", "eu-card eu-detail hidden");
      detail.setAttribute("aria-label", "The chosen question");
      detail.setAttribute("tabindex", "-1");
      for (const e of [panesErr, askErr]) e.setAttribute("role", "status");
      root.append(head, add(el("div", "eu-body"), panes, mid, detail));
      return { root, sel, live, panes, panesErr, cards, askErr, groups, ideas, detail };
    }
    function startTerm() {
      if (E.A) return Promise.resolve();
      return Promise.resolve().then(env.loadTerm).then((L) => {
        if (E.A) return;
        const A = { env: Object.assign({}, env.termEnv || {}, { document: doc, window: win, fetch: env.fetch, setTimeout: env.setTimeout, clearTimeout: env.clearTimeout }) };
        for (const f of L.parts) f(A);             // a second Terminal view: its own state and streams
        Object.assign(A, { onEurekaRestart: onRestart, eurekaState, onLocked: () => { if (E.on) renderPanes(); } });
        E.L = L;
        E.A = A;
      }).catch(() => { E.failed = "The panes could not be loaded (/web/term.js)."; });
    }
    function mount(host, feed) {
      if (E.on) unmount();
      E.on = true;
      E.gen++;
      E.key = routeKey();
      R = build();
      host.append(R.root);
      E.el = host;
      doc.addEventListener("visibilitychange", onVisible);
      win.addEventListener("hashchange", onHash);
      E.late = false;
      E.tL = env.setTimeout(() => {
        E.tL = null; E.late = true;
        if (!E.panes) renderPanes();
        if (!E.ask) renderAsk();
      }, LATE_MS);
      takeAsk(feed);
      renderHead(); renderPanes(); renderAsk();
      pollAsk();
      const gen = E.gen;
      startTerm().then(() => {
        if (!E.on || gen !== E.gen) return;
        if (E.A) {
          R.panes.append(E.A.main);                // the in-page question's place (menu's `ask`)
          E.A.main.className = "eu-ask";
          E.A.main.replaceChildren();
          E.A.api("GET", "/api/term/repos").then((j) => { E.repos = E.L.normalizeRepos(j); if (E.on) { renderHead(); renderPanes(); renderAsk(); } }, () => null);
        }
        renderPanes();
        pollPanes();
      });
    }
    /** Off the page: polls stopped, sockets closed (the Eurekas keep running on the server). */
    function unmount() {
      if (!E.on) return;
      E.on = false;
      E.gen++;
      stopTimers();
      if (E.tL !== null) { env.clearTimeout(E.tL); E.tL = null; }
      for (const t of E.tF) env.clearTimeout(t);
      E.tF.clear();
      doc.removeEventListener("visibilitychange", onVisible);
      win.removeEventListener("hashchange", onHash);
      if (E.A) { E.A.dropAsk(); dropCards(); }
      if (R.root.parentNode) R.root.parentNode.removeChild(R.root);
      R = null;
    }
    return Object.assign(api0, { mount, unmount, state: E });
  }

  if (node) {
    module.exports = { create, PANES_MS, ASK_MS, normalize, normalizePanes, groupOf, stateOf, stepsOf, ruleText, chartOf, factsOf, answerOf, firstText, headLine, paneLines, short };
    return;
  }
  const loadAsset = window.ccbLoadAsset;         // the shell's loader (board.js): one list, so no file is loaded twice
  window.EurekaPage = create({ document, window, fetch: window.ccbTransport.request, setTimeout: (f, ms) => window.setTimeout(f, ms), clearTimeout: (t) => window.clearTimeout(t),
    loadTerm: () => loadAsset("/web/term.js").then(() => window.ccbTerm).then(() => {
      if (!window.ccbTermParts || !window.ccbTermParts.LOGIC) throw new Error("term.js is missing");
      return window.ccbTermParts;
    }),
    termEnv: { loadAsset, openPane: window.ccbTransport.openPane, ResizeObserver: window.ResizeObserver, getComputedStyle: (e) => window.getComputedStyle(e) } });
})();

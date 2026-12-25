/* ccbridge Terminal tab, pure logic: constants and limits, `cards()` (which panes have a card), the server's answers
   normalised, token formats, the WebSocket url and frames, the xterm.js adapter (window.Terminal + window.FitAddon).
   First of the Terminal files (term.js, loaded by board.js on the tab's first visit, loads the term_*.js in order): it
   makes the shared object `L` (window.ccbTermParts; under node this module's exports). */
(function () {
  "use strict";
  const L = { parts: [] };                     // the shared object: pure logic, and the view's parts in order
  if (typeof module !== "undefined" && module.exports) module.exports = L; else window.ccbTermParts = L;

  const VENDOR_CSS = "/web/vendor/xterm/xterm.css";
  const VENDOR_JS = ["/web/vendor/xterm/xterm.js", "/web/vendor/xterm/addon-fit.js"];
  const LIMIT = 5;                       // Claude panes a repo may have (termclose.LIMIT; the server refuses a 6th), + 1 terminal
  const MAX_CLAUDE = 6;                  // Claude panes 1..6 the server may report: 6 only from before the limit was 5
  const MAX_SHOWN = MAX_CLAUDE;          // each has its card: an extra one runs on, visible, until Ve closes it
  /** The grid's class for n cards (Terminal included): n1 .. n7 (term.css). */
  function layoutClass(n) { return "n" + Math.max(1, Math.min(MAX_SHOWN + 1, n | 0)); }
  const EUREKA_PANE = 7;                 // the shared Eureka's pid: opened / closed by ccbridge, shown in the Eureka tab only
  function paneDef(n) {
    return n === 0 ? { pane: 0, kind: "shell", title: "Terminal" }
      : n === EUREKA_PANE ? { pane: n, kind: "eureka", title: "Eureka" } : { pane: n, kind: "claude", title: "Claude Code " + n };
  }
  /** The cards shown, in order, for the open panes (numbers or {pane} entries): [0] (the shell) + Claude panes 1..6, each
   *  when open. Eureka panes (7, `e:<owner>`) never get a card here: they live in the Eureka page (eureka.js). */
  function cards(panes) {
    const nums = new Set((Array.isArray(panes) ? panes : []).map((x) => (x && typeof x === "object" ? x.pane : x)));
    const claude = [];
    for (let n = 1; n <= MAX_SHOWN; n++) if (nums.has(n)) claude.push(n);
    return (nums.has(0) ? [0] : []).concat(claude);
  }
  /** Why "+" cannot add a pane of `kind` ("claude" | "shell") to the open panes (numbers), or "" when it can. */
  function plusLimit(kind, nums) {
    if (kind === "claude") return nums.filter((n) => n > 0).length >= LIMIT ? "at most " + LIMIT + " Claude Code panes" : "";
    return nums.includes(0) ? "already open" : "";
  }
  const PLUS_KINDS = [["claude", "Claude Code"], ["shell", "Terminal"]];
  const PLUS_FULL = "Every pane is open (" + LIMIT + " Claude Code and the terminal): close one first";
  const AUTOSTART = [1];                 // opening a repo starts these (when listed and not running); the rest only via "+"
  const PANES = AUTOSTART.map(paneDef);
  const MODELS = ["default", "opus", "sonnet", "haiku", "fable"];
  const EFFORTS = ["default", "low", "medium", "high", "xhigh", "max"];
  const CTX_AMBER = 150000;
  const CTX_RED = 300000;
  const CTX_TIP = "/compact, or New conversation with a short handoff";
  const POLL_MS = 15000;                 // context meters refreshed while a repo is open
  const STATES = ["running", "exited", "stopped"];
  const RETRY_MIN_MS = 500;
  const RETRY_MAX_MS = 15000;
  const MIN_FONT = 8;                    // a following viewer's smallest font (G-16 J); below it the card scrolls
  const FIT_MS = 60;                     // resize storms: at most one fit + resize message per pane per FIT_MS
  const REPOS_RETRY_MS = 5000;
  const GONE_TRIES = 12;                               // list reads after the open repo vanished (a rename in progress)
  const TOKEN_RE = /^[0-9a-f]{64}$/;
  const RENAME_STATES = ["renaming", "failed", "partial"];   // a successful rename shows nothing (rename.log has it)
  const SECRET_RE = /^[0-9a-f]{64}$/;
  const OPEN_CMD = "ccbridge term open";   // fallback; a 401's "open" names the serving checkout's bin/ccbridge
  const LOCKED = "The terminal is locked: only a browser holding the board's secret may use it. In a terminal on " +
    "this computer run the command below; it opens this page with the secret, which this browser then keeps as a " +
    "cookie (30 days, renewed while you use this tab).";
  const NOT_SLASH = "Claude Code's own /restart does not apply ccbridge's rules: use this Restart button";
  const NOT_INSTALLED = "Terminal renderer not installed: xterm.js is missing under /web/vendor/xterm/. " +
    "The pane still runs on the server; Start / Stop work.";
  // xterm theme key -> the board's CSS variable (board.css :root) and a fallback
  const THEME_VARS = [
    ["background", "--bg", "#0d1117"], ["foreground", "--fg", "#e6edf3"], ["cursor", "--ac", "#4493f8"],
    ["cursorAccent", "--bg", "#0d1117"], ["selectionBackground", "--tsel", "#4493f866"],
    ["black", "--bd", "#30363d"], ["red", "--bad", "#f85149"], ["green", "--ok", "#3fb950"],
    ["yellow", "--run", "#d29922"], ["blue", "--ac", "#4493f8"], ["magenta", "--need", "#a371f7"],
    ["cyan", "--tcyan", "#39c5cf"], ["white", "--logfg", "#c9d1d9"], ["brightBlack", "--mu", "#7d8590"],
    ["brightRed", "--bad", "#f85149"], ["brightGreen", "--ok", "#3fb950"], ["brightYellow", "--run", "#d29922"],
    ["brightBlue", "--ac", "#4493f8"], ["brightMagenta", "--needfg", "#d2a8ff"], ["brightCyan", "--tcyan", "#39c5cf"],
    ["brightWhite", "--fg", "#e6edf3"],
  ];
  const COLOR_RE = /^(#[0-9a-fA-F]{3,8}|rgba?\([0-9., %]+\))$/;

  const isStr = (x) => typeof x === "string";
  const str = (x) => (isStr(x) ? x : "");
  function validKey(k) {
    return isStr(k) && k.length > 0 && k.length <= 128 && k !== "." && k !== ".." && !/[\/\\\u0000-\u001f\u007f]/.test(k);
  }
  function termHash(key) { return validKey(key) ? "#/terminal/" + encodeURIComponent(key) : "#/terminal"; }
  function shortPath(p) { return str(p).replace(/^\/(Users|home)\/[^\/]+\//, "~/"); }
  function normalizeRepos(j) {
    const out = [];
    const seen = new Set();
    for (const x of (j && Array.isArray(j.repos) ? j.repos : []).slice(0, 2000)) {
      if (!x || !validKey(x.key) || seen.has(x.key)) continue;
      seen.add(x.key);
      const created = Number.isFinite(x.created_ts) && x.created_ts > 0 ? x.created_ts : null;
      const rn = x.rename && typeof x.rename === "object" && RENAME_STATES.includes(x.rename.state)
        ? { state: x.rename.state, reason: str(x.rename.reason).slice(0, 400), ts: Number.isFinite(x.rename.ts) ? x.rename.ts : 0 } : null;
      out.push({ key: x.key, name: str(x.name).slice(0, 200) || x.key, path: str(x.path).slice(0, 1000), created, rename: rn,
        renamedFrom: str(x.renamed_from).slice(0, 1000) });
    }
    return out;
  }
  /** The sidebar order: repos created from the Terminal tab first, newest first (their `created` time, or the time
   *  this page made them: `made`, key -> ms), then the board's repos in the server's order. */
  function orderRepos(repos, made) {
    const when = (r) => (r.created !== null && r.created !== undefined ? r.created * 1000 : (made && made[r.key]) || null);
    const mine = repos.filter((r) => when(r) !== null);
    const rest = repos.filter((r) => when(r) === null);
    return mine.map((r, i) => [r, i]).sort((a, b) => when(b[0]) - when(a[0]) || a[1] - b[1]).map((x) => x[0]).concat(rest);
  }
  /** A repo's rename status line (N2): [short text, "bad" | "", tooltip (the full reason)], or null. A successful
   *  rename has no line (the server sends none). */
  function renameLine(rn) {
    if (!rn || !RENAME_STATES.includes(rn.state)) return null;
    if (rn.state === "renaming") return ["renaming…", "", "renaming…"];
    const text = rn.state === "partial" ? "rename partly rolled back" : "rename failed";
    return [text, "bad", text + (rn.reason ? ": " + rn.reason : "")];
  }
  /** The panes poll's `waiting` (termwait: which Claude panes wait for Ve's answer) -> Map repo key -> [{pane, kind}]
   *  sorted by pane; anything malformed is dropped. */
  const WAIT_KINDS = { question: "question", asked: "question", elicitation: "input", permission: "permission" };
  function normalizeWaiting(w) {
    const out = new Map();
    if (!w || typeof w !== "object" || Array.isArray(w)) return out;
    for (const key of Object.keys(w)) {
      if (!validKey(key) || !Array.isArray(w[key])) continue;
      const list = w[key].filter((x) => x && Number.isInteger(x.pane) && x.pane >= 0 && x.pane <= 99 && Object.prototype.hasOwnProperty.call(WAIT_KINDS, x.kind))
        .map((x) => Object.assign({ pane: x.pane, kind: x.kind }, x.pane === EUREKA_PANE && isStr(x.label) && x.label.trim()
          ? { label: x.label.slice(0, 300) } : {})).sort((a, b) => a.pane - b.pane);   // the Eureka's name (termpoll)
      if (list.length) out.set(key, list);
    }
    return out;
  }
  /** The marker text of a repo's waiting panes ("waiting for you: pane 1 question, pane 3 permission"; the Eureka by its
   *  name: "Eureka ccbridge · REQ-30: … question"), or "". */
  function waitText(list, names) {                         // names: {pane: {name}} (normalizeNames), when known
    if (!list || !list.length) return "";
    return "waiting for you: " + list.map((x) => (!x.label && names && names[x.pane] ? WAIT_KINDS[x.kind] + " in " + names[x.pane].name
      : (x.label || "pane " + x.pane) + " " + WAIT_KINDS[x.kind])).join(", ");
  }
  /** A signature of the waiting map (a change re-draws the list, the headers and the tab title). */
  function waitSig(m) { return Array.from(m.entries()).map(([k, l]) => k + ":" + l.map((x) => x.pane + x.kind + (x.label || "")).join(",")).join("|"); }
  /** The panes poll's `quiet` (termidle: the repos where nothing has run for 2 minutes) -> Map repo key -> {kind,
   *  tasks, reqs, asks (a question for Ve is open)}; null (not quiet) and anything malformed is dropped. */
  function normalizeQuiet(q) {
    const out = new Map();
    if (!q || typeof q !== "object" || Array.isArray(q)) return out;
    for (const key of Object.keys(q)) {
      const x = q[key];
      if (validKey(key) && x && (x.kind === "done" || x.kind === "waiting")) {
        out.set(key, { kind: x.kind, tasks: count(x.open_tasks) || 0, reqs: count(x.open_reqs) || 0, asks: x.asks === true });
      }
    }
    return out;
  }
  /** A quiet repo's marker text (the macOS notification's words: `termidle.words`), or "". */
  function quietText(x) {
    if (!x) return "";
    if (x.kind === "done") return "done, nothing left running";
    const n = (k, w) => (k ? [k + " open " + w + (k === 1 ? "" : "s")] : []);
    const what = (x.asks ? ["a question is open"] : []).concat(n(x.tasks, "task"), n(x.reqs, "request")).join(", ");
    if (x.asks) return "waiting for you (" + what + ", nothing running)";
    return "nothing runs and the orchestrator has not continued" + (what ? " (" + what + ")" : "") + ": type \"tiếp tục\" in its pane";
  }
  function quietSig(m) { return Array.from(m.entries()).map(([k, x]) => k + ":" + x.kind + x.tasks + "," + x.reqs + x.asks).join("|"); }
  /** The poll's `running` (termidle: what runs per repo, counts only) -> Map repo key -> {a RUN_KINDS key: n}; a repo
   *  with no positive count and anything malformed is dropped. */
  const RUN_KINDS = { turns: ["pane working", "panes working"], background: ["pane in background work", "panes in background work"],
    jobs: ["job", "jobs"], queued: ["queued", "queued"], reqs: ["request", "requests"] };
  function normalizeRunning(m) {
    const out = new Map();
    if (!m || typeof m !== "object" || Array.isArray(m)) return out;
    for (const key of Object.keys(m)) {
      const x = m[key];
      if (!validKey(key) || !x || typeof x !== "object") continue;
      const n = {};
      for (const k of Object.keys(RUN_KINDS)) if (Number.isInteger(x[k]) && x[k] > 0) n[k] = x[k];
      if (Object.keys(n).length) out.set(key, n);
    }
    return out;
  }
  /** A running repo's marker text ("running: pane working, 2 jobs"; only queued tasks: "queued: 3"), or "". */
  function runningText(x) {
    if (!x) return "";
    if (Object.keys(RUN_KINDS).every((k) => k === "queued" || !x[k])) return x.queued ? "queued: " + x.queued : "";
    const parts = Object.keys(RUN_KINDS).filter((k) => x[k]).map((k) => {
      const word = RUN_KINDS[k][x[k] === 1 ? 0 : 1];
      return x[k] === 1 && (k === "turns" || k === "background") ? word : x[k] + " " + word;
    });
    return "running: " + parts.join(", ");
  }
  function runningSig(m) { return Array.from(m.entries()).map(([k, x]) => k + ":" + runningText(x)).join("|"); }
  /** How many panes are open (numbers) against the limits; one over them (from before) says what becomes of it. */
  function countText(nums) {
    const n = nums.filter((x) => x > 0).length, over = n - LIMIT;
    return n + " of " + LIMIT + " Claude Code" + (over > 0 ? " (" + over + " too many: " + (over === 1 ? "it stays until you close it" : "they stay until you close them") + ")" : "")
      + ", " + (nums.includes(0) ? 1 : 0) + " of 1 terminal";
  }
  /** The poll's `slots` (termpoll.slots) -> Map repo key -> {pane number: word}; anything malformed is dropped. */
  const SLOT_WORDS = ["working", "idle", "running", "stopped", "open"];
  function normalizeSlots(m) {
    const out = new Map();
    if (!m || typeof m !== "object" || Array.isArray(m)) return out;
    for (const key of Object.keys(m)) {
      const x = m[key], got = {};
      if (!validKey(key) || !x || typeof x !== "object") continue;
      for (let n = 0; n <= MAX_CLAUDE; n++) if (SLOT_WORDS.includes(x[n])) got[n] = x[n];
      if (Object.keys(got).length) out.set(key, got);
    }
    return out;
  }
  /** A repo row's marks, five Claude slots (and a sixth that exists), then the terminal: [{pane, word}], word: a
   *  SLOT_WORDS one | "needs you" | "" (nothing there). `waits`: the repo's waiting panes. */
  function slotMarks(slots, waits) {
    const s = slots || {}, need = new Set((waits || []).map((w) => w.pane)), out = [];
    for (let n = 1; n <= MAX_CLAUDE; n++) {
      if (n <= LIMIT || s[n] || need.has(n)) out.push({ pane: n, word: need.has(n) ? "needs you" : s[n] || "" });
    }
    return out.concat([{ pane: 0, word: s[0] || "" }]);
  }
  /** The marks in words (their tooltip and what a screen reader says); `names`: as waitText's. */
  function marksText(marks, names) {
    const on = marks.filter((m) => m.word), nm = (n) => (names && names[n] ? " (" + names[n].name + ")" : "");
    return on.length ? on.map((m) => (m.pane ? "pane " + m.pane + nm(m.pane) : "terminal") + " " + m.word).join(", ") : "no pane open";
  }
  /** A pane entry's name (termpoll.pane_name) -> {name, plans} (plans: the full labels behind "P3 + P4"), or null. */
  function nameOf(x) {
    if (!x || !isStr(x.name) || !x.name.trim()) return null;
    return { name: str200(x.name), plans: (Array.isArray(x.plans) ? x.plans : []).filter((l) => isStr(l) && l).slice(0, 8).map(str200) };
  }
  /** The poll's `names` (termpoll.names_of) -> Map repo key -> {pane number: {name, plans}}; malformed: dropped. */
  function normalizeNames(m) {
    const out = new Map();
    if (!m || typeof m !== "object" || Array.isArray(m)) return out;
    for (const key of Object.keys(m)) {
      const got = {};
      if (!validKey(key) || !m[key] || typeof m[key] !== "object") continue;
      for (let n = 1; n <= MAX_CLAUDE; n++) { const x = nameOf(m[key][n]); if (x) got[n] = x; }
      if (Object.keys(got).length) out.set(key, got);
    }
    return out;
  }
  /** A name's hover text: each open plan in full, else the name. */
  function nameTip(x) { return x.plans && x.plans.length ? x.plans.join("\n") : x.name; }
  /** The machine line's figures from /api/machine.json: [{name, text, tip, share (0..100), tone}]; none when the
   *  document says it has none; a figure it does not know is left out. */
  const GB = 1024 * 1024 * 1024;
  function machineFigures(doc) {
    const x = doc && doc.ok === true && doc.now && typeof doc.now === "object" ? doc.now : null;
    if (!x) return [];
    const num = (v) => (Number.isFinite(v) && v >= 0 ? v : null), out = [];
    const mem = (name, used, total, tone) => {
      const u = num(used), t = num(total), g = (b) => (b / GB).toFixed(b / GB >= 100 ? 0 : 1);
      if (u === null) return;
      out.push({ name, text: g(u) + " GB", tip: name + ": " + g(u) + (t ? " of " + g(t) : "") + " GB in use", share: t ? Math.min(100, Math.round(u / t * 100)) : null, tone });
    };
    mem("RAM", x.ram_used, x.ram_total, "c1");
    (Array.isArray(x.gpus) ? x.gpus : []).slice(0, 4).forEach((g, i) => {
      if (!g || typeof g !== "object") return;
      const name = str(g.name).replace(/^NVIDIA\s+/, "").replace(/^GeForce\s+/, "").replace(/^RTX\s+/, "").replace(/\s+Blackwell\b.*$/, "").slice(0, 24);
      mem(name || "GPU " + (i + 1), g.used, g.total, i % 2 ? "c3" : "c2");
    });
    const cpu = num(x.cpu);
    if (cpu !== null) out.push({ name: "CPU", text: Math.round(cpu) + " %", tip: "CPU: " + Math.round(cpu) + " % busy, all threads", share: Math.min(100, Math.round(cpu)), tone: "c4" });
    return out;
  }
  /** The key a failed rename's line is dismissed by (Ve opened that repo): repo + the record's time. */
  function renameSeenKey(r) { return r && r.rename && r.rename.state !== "renaming" ? r.key + "|" + r.rename.ts : null; }
  function filterRepos(repos, q) {
    const s = str(q).trim().toLowerCase();
    if (!s) return repos;
    return repos.filter((r) => [r.name, r.key, r.path].some((t) => t.toLowerCase().includes(s)));
  }
  /** What a running pane was started with: {model, effort} (null = Claude Code's default), or null (unrecorded). */
  function startedWith(x) {
    if (!x || typeof x !== "object") return null;
    return { model: MODELS.includes(x.model) && x.model !== "default" ? x.model : null,
      effort: EFFORTS.includes(x.effort) && x.effort !== "default" ? x.effort : null };
  }
  const count = (x) => (Number.isInteger(x) && x >= 0 ? x : null);
  const str200 = (x) => (typeof x === "string" ? x.slice(0, 200) : null);
  /** The server's `rules` entry (termrestart.marker): {stale, auto, waiting, busy, last: {at, mode, reason}|null}, or null. */
  function rulesOf(x) {
    if (!x || typeof x !== "object") return null;
    const l = x.last && typeof x.last === "object" && typeof x.last.at === "number" ? x.last : null;
    return { stale: x.stale === true, auto: x.auto === true, waiting: str200(x.waiting), busy: str200(x.busy),
      last: l ? { at: l.at, mode: l.mode === "summary" ? "summary" : "resume", reason: str200(l.reason) || "" } : null };
  }
  function blankPane(n) { return { pane: n, state: "stopped", exit_code: null, model: null, effort: null, context_tokens: null, tokens_today: 0 }; }
  /** What restarting a pane with these `rules` / this waiting kind would cut off, as far as ccbridge knows, or "". */
  function restartCuts(rules, waits) {
    const all = (rules && rules.busy) || "";
    const req = /^working on [^;]*/.exec(all);                // the Eureka pane's REQs come first (termrestart.eureka_busy)
    if (req) {
      const rest = restartCuts({ busy: all.slice(req[0].length).replace(/^; /, "") }, waits);
      return req[0] + (rest ? "; " + rest : "");
    }
    if (waits) return "it waits for your answer (" + WAIT_KINDS[waits] + ")";
    const b = all;
    return !b ? "" : b === "waiting for Ve's answer" ? "it waits for your answer"
      : b === "process list unavailable" ? "the process list could not be read, so a command may be running" : b;
  }
  /** The server's pane list -> entries of the listed panes (0..6; never 7: the Eureka tab's), in pane order; pane 1 too
   *  when no Claude pane is listed (a closed pane 1 is not: another one exists then, termclose.listed). */
  function normalizePanes(j) {
    const by = new Map();
    for (const x of (j && Array.isArray(j.panes) ? j.panes : []).slice(0, 64)) {
      if (!x || !Number.isInteger(x.pane) || x.pane < 0 || x.pane > MAX_CLAUDE) continue;
      const e = { pane: x.pane, state: STATES.includes(x.state) ? x.state : "stopped",
        exit_code: Number.isInteger(x.exit_code) ? x.exit_code : null,
        model: MODELS.includes(x.model) && x.model !== "default" ? x.model : null,
        effort: EFFORTS.includes(x.effort) && x.effort !== "default" ? x.effort : null,
        context_tokens: count(x.context_tokens), tokens_today: count(x.tokens_today) || 0 };
      if (x.started !== undefined) e.started = startedWith(x.started);
      e.rules = rulesOf(x.rules);
      if (x.pane > 0) Object.assign(e, nameOf(x), L.noWatchOf(x));  // names.owner_label (the shell keeps "Terminal"), term_poll.js
      by.set(x.pane, e);
    }
    if (!Array.from(by.keys()).some((n) => n > 0)) for (const n of AUTOSTART) by.set(n, blankPane(n));
    return Array.from(by.values()).sort((a, b) => a.pane - b.pane);
  }
  /** The panes answer's `plan_labels` (termpoll.plan_labels, names.plans_order): [{id, label}], at most 200, or null. */
  function planLabels(j) {
    if (!j || !Array.isArray(j.plan_labels)) return null;
    return j.plan_labels.filter((x) => x && isStr(x.id) && x.id && x.id.length <= 128 && isStr(x.label) && x.label)
      .slice(0, 200).map((x) => ({ id: x.id, label: str200(x.label) }));
  }
  /** Pane `n` can be closed: the shell always, a Claude pane while another one is in `nums` (the server decides). */
  function closable(n, nums) { return n === 0 || nums.some((m) => m !== n && m > 0 && m <= MAX_CLAUDE); }
  function paneState(list, n) { return list.find((x) => x.pane === n) || blankPane(n); }
  function fmtTokens(n) {
    if (!Number.isFinite(n) || n < 0) return "";
    if (n < 1000) return String(Math.round(n));
    if (n < 1000000) return Math.round(n / 1000) + "k";
    return (n / 1000000).toFixed(1) + "M";
  }
  function ctxLevel(n) { return n === null || !Number.isFinite(n) ? "" : n >= CTX_RED ? "red" : n >= CTX_AMBER ? "amber" : ""; }
  function retryDelay(n) { return Math.min(RETRY_MAX_MS, RETRY_MIN_MS * Math.pow(2, Math.max(0, n))); }
  function clampSize(n) {
    const v = Math.floor(Number(n));
    return Number.isFinite(v) && v > 0 ? Math.min(1000, Math.max(2, v)) : null;
  }
  /** pane: a pane number, or an Eureka pid `e:<owner>` (the Eureka tab). */
  function wsUrl(loc, key, pane) {
    const proto = loc && loc.protocol === "https:" ? "wss:" : "ws:";
    return proto + "//" + str(loc && loc.host) + "/api/term/ws?repo=" + encodeURIComponent(key) + "&pane=" + encodeURIComponent(String(pane));
  }
  /** A server text frame -> {type: "exit", code} or null (anything else is ignored). */
  function parseServerText(data) {
    let j = null;
    try { j = JSON.parse(data); } catch (e) { return null; }
    if (j && j.type === "exit") return { type: "exit", code: Number.isInteger(j.code) ? j.code : null };
    if (j && (j.type === "size" || j.type === "pty_size")) {   // size: a stopped pane's replay, the size it was
      const cols = clampSize(j.cols), rows = clampSize(j.rows);   // drawn at (termframe); pty_size: the running PTY's
      return cols !== null && rows !== null ? { type: j.type, cols, rows } : null;   // size in force (G-16 J)
    }
    return null;
  }
  /** get(name) -> a CSS variable's value; the xterm theme from the board's variables (fallbacks for bad values). */
  function themeFrom(get) {
    const t = {};
    for (const [k, name, d] of THEME_VARS) {
      const v = str(get(name)).trim();
      t[k] = COLOR_RE.test(v) ? v : d;
    }
    return t;
  }
  function stateWord(p) {
    if (p.state === "exited") return p.exitCode === null ? "exited" : "exited (" + p.exitCode + ")";
    return p.state === "waiting" && p.mark ? p.mark : p.state;     // an Eureka card with no pane: working | queued | asleep
  }
  /** What a person counts as characters: `e` + accents is one, an emoji is one (never UTF-16 units). */
  const SEG = typeof Intl !== "undefined" && Intl.Segmenter ? new Intl.Segmenter(undefined, { granularity: "grapheme" }) : null;
  function chars(s) { return SEG ? Array.from(SEG.segment(s), (x) => x.segment) : s.match(/\P{M}\p{M}*|\p{M}+/gu) || []; }
  /** The keys that turn the text `was` into `now`: a DEL for each character after their common start, then the new end. */
  function textKeys(was, now) {
    const a = chars(was), b = chars(now);
    const n = a.findIndex((c, i) => c !== b[i]), same = n < 0 ? a.length : n;
    return "\x7f".repeat(a.length - same) + b.slice(same).join("");
  }
  /** Text from an input method (keydown 229, compositions, bare `input` events), in place of xterm's own handling: that
   *  re-reads its hidden textarea from a timer, and sends all of it when a word was rewritten, or nothing when a mouse
   *  selection was put there. `sent` is the textarea's text the program has; each change goes out at once as its difference.
   *  Plain keys, paste, mouse stay xterm's; it knows no drop. -> the end. */
  function imeInput(t, elem) {
    const a = t.textarea, view = a && elem.querySelector(".composition-view");
    if (!view) return () => {};
    let sent = "", comp = null, typed = null, timer = 0, was = "", back = false;
    /** The textarea's text. WebKit swaps U+00A0 and spaces in it: which one it is, the event's `text` (put in at `at`) or `sent` says. */
    const val = (text = "", at = a.selectionEnd - text.length) => a.value.replace(/[ \u00a0]/g, (_, i, v) =>
      ((i < at ? sent[i] : text[i - at] || sent[i - v.length + sent.length]) === "\u00a0" ? "\u00a0" : " "));
    const send = (now) => { const d = textKeys(sent, now); sent = now; sent = val(); if (d) t.input(d, true); };
    const settle = () => {                                            // what the last keydown 229 did to the textarea
      if (!timer) return;
      timer = clearTimeout(timer) || 0; if (!comp && a.value !== was) send(val());
      else if (!comp && back && !was) t.input("\x7f", true);         // nothing to delete here, but in the program there is
    };
    const around = () => [val().slice(0, a.selectionStart), val().slice(a.selectionEnd)];
    const rebase = () => { if (val() !== sent) sent = around().join(""); };     // xterm put a selection there / emptied it: not typed
    const place = () => {                                             // where xterm keeps the textarea: at the cursor
      const { left, top, height, lineHeight } = a.style, { fontFamily, fontSize } = t.options; if (comp) Object.assign(view.style, { left, top, height, lineHeight, fontFamily: fontFamily || "", fontSize: fontSize + "px" });
    };
    const show = (text) => { view.textContent = text; view.classList.toggle("active", !!text); place(); };
    /** The composition's text out; the textarea counts only as the browser left it (a selection may have replaced it). */
    const finish = (text) => {
      if (!comp.done) send(comp.seen === null || comp.seen === a.value ? val(text, comp.around[0].length) : comp.around.join(text));
      comp.done = true;
    };
    /** A selection put into the textarea ends a composition with no event; the input method sends that word again. */
    const drop = () => { comp = null; show(""); }, end = (text) => { if (comp) finish(text); drop(); };
    const on = {
      keydown(e) {
        typed = null; settle();
        if (comp && ![16, 17, 18, 20, 229].includes(e.keyCode)) finish(comp.text);     // Enter in a word: the word first
        if (comp || e.keyCode !== 229) return;
        rebase(); [was, back] = [a.value, e.key === "Backspace"];
        timer = setTimeout(settle, 0);
      },
      mousedown: settle,
      beforeinput(e) {
        if (comp && e.inputType === "insertText" && !e.isComposing) drop();
        if (!comp) rebase();
      },
      input(e) {
        e.stopPropagation();
        if (comp) { comp.seen = a.value; return; }
        if (/^insertFromPaste/.test(e.inputType) || (e.data && e.data === typed)) { sent = val(e.data || ""); typed = null; } else send(val(e.data || ""));     // sent by xterm at its paste / keypress
      },
      compositionstart(e) {
        e.stopPropagation(); drop(); on.keydown({}); rebase();
        comp = { around: around(), text: "", seen: null, done: false };
      },
      compositionupdate(e) { e.stopPropagation(); if (comp) show(comp.text = e.data || ""); },
      compositionend(e) { e.stopPropagation(); end(e.data || ""); sent = val(); },
      dragover(e) { if (e.dataTransfer.types.includes("text/plain")) e.preventDefault(); },      // else the browser refuses the drop
      drop(e) {                                                       // dropped text goes the way of a paste, wherever it lands
        const text = e.dataTransfer.getData("text/plain"); if (!text) return;
        e.preventDefault(); settle(); if (comp) finish(comp.text);
        t.paste(text); sent = val(); t.focus();
      },
      blur() { settle(); if (comp) end(comp.text); sent = ""; },      // xterm empties the textarea next
    };
    const run = (e) => { if (e.target === a || /^(mousedown|drag|drop)/.test(e.type)) on[e.type](e); };
    for (const n in on) elem.addEventListener(n, run, true);       // before xterm's own listeners
    t.attachCustomKeyEventHandler((e) => !(e.type === "keydown" && e.keyCode === 229));
    const subs = [t.onRender(place), t.onKey(({ key, domEvent }) => {
      if (domEvent.type === "keypress") { typed = key; return; }
      if (!comp) a.value = key === "\x7f" && val() === sent ? chars(sent).slice(0, -1).join("") : "";     // as the program's line
      sent = val();
    })];
    return () => { clearTimeout(timer); for (const n in on) elem.removeEventListener(n, run, true); for (const s of subs) s.dispose(); };
  }
  /** xterm.js's documented API behind a small interface; null when the library is not loaded. */
  function makeAdapter(win) {
    const T = win && win.Terminal;
    const FA = win && win.FitAddon;
    const Fit = FA && typeof FA.FitAddon === "function" ? FA.FitAddon : (typeof FA === "function" ? FA : null);
    if (typeof T !== "function" || !Fit) return null;
    return {
      create(elem, theme, font, size) {
        const base = size || 13;
        const t = new T({ theme, fontFamily: font || undefined, fontSize: base, cursorBlink: true, scrollback: 5000 });
        const fit = new Fit();
        t.loadAddon(fit);
        t.open(elem);
        const offIme = imeInput(t, elem);
        return {
          write(b, done) { t.write(b, done); },     // done: once xterm parsed it (a resize must wait for that)
          resize(cols, rows) { t.resize(cols, rows); },
          onData(fn) { const d = t.onData(fn); return () => { if (d && d.dispose) d.dispose(); }; },
          fit() { try { fit.fit(); } catch (e) { /* not laid out yet */ } return { cols: t.cols, rows: t.rows }; },
          zoom(k) {                                 // the font at k (<= 1) of its own size, MIN_FONT at least; 1: back
            const n = k >= 1 ? base : Math.max(MIN_FONT, Math.floor(base * k));
            if (t.options.fontSize !== n) t.options.fontSize = n;
          },
          /** A following viewer (G-16 J): the grid at cols x rows in the largest font (its own size .. MIN_FONT) at which
           *  the card shows all of it, measured (the fit addon's proposal); each size tried costs a layout, so few are. */
          fitGrid(cols, rows) {
            t.resize(cols, rows);
            for (let n = base, d; ;) { if (t.options.fontSize !== n) t.options.fontSize = n;
              try { d = fit.proposeDimensions(); } catch (e) { d = null; }       // not laid out yet
              if (!d || n <= MIN_FONT || (d.cols >= cols && d.rows >= rows)) return n;
              n = Math.max(MIN_FONT, Math.min(n - 1, Math.floor(n * Math.min(d.cols / cols, d.rows / rows)) + 1));
            }
          },
          /** Where a swipe's wheel events go (term_touch.js): xterm's screen element and a row's height in px. */
          touchScreen() {
            const s = t.element && t.element.querySelector(".xterm-screen");
            return s && t.rows > 0 ? { el: s, row: s.getBoundingClientRect().height / t.rows } : null;
          },
          dims() { try { return fit.proposeDimensions(); } catch (e) { return null; } }, reset() { t.reset(); },
          bottom() { t.scrollToBottom(); },
          focus() { t.focus(); },
          setTheme(th) { t.options.theme = th; },
          dispose() { offIme(); t.dispose(); },
        };
      },
    };
  }

  const LOGIC = { PANES, AUTOSTART, MAX_CLAUDE, MAX_SHOWN, EUREKA_PANE, cards, layoutClass, plusLimit, restartCuts, countText, normalizeSlots, slotMarks, marksText, machineFigures, NOT_SLASH, MODELS, EFFORTS, CTX_AMBER, CTX_RED, CTX_TIP, NOT_INSTALLED, LOCKED, OPEN_CMD,
    THEME_VARS, paneDef, validKey, termHash, shortPath, normalizeRepos, orderRepos, renameLine, normalizeWaiting, waitText, waitSig, normalizeQuiet, quietText, quietSig, normalizeRunning, runningText, runningSig, filterRepos, normalizePanes, paneState, fmtTokens,
    ctxLevel, retryDelay, clampSize, wsUrl, parseServerText, themeFrom, makeAdapter };

  Object.assign(L, LOGIC, { LOGIC, closable, planLabels, isStr, SECRET_RE, TOKEN_RE, VENDOR_CSS, VENDOR_JS, str, PLUS_KINDS, PLUS_FULL,
    REPOS_RETRY_MS, GONE_TRIES, renameSeenKey, FIT_MS, stateWord, WAIT_KINDS, POLL_MS, LIMIT, normalizeNames, nameTip });
})();

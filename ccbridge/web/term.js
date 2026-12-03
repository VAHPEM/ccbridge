/* ccbridge run board, Terminal tab (#/terminal[/<repo key>]): a repo column on the left ("+ New" creates a repository),
   then a split view of up to 4 cards (no tab strip): 1 card fills the area, 2 are side by side, 3 = the first on the
   left and two stacked on the right, 4 = a 2x2 grid. Opening a repo starts Claude Code 1 (pane 1) only. "+" (title
   row) opens a menu: "Claude Code" starts the next free Claude pane (1-3, MAX_SHOWN), "Terminal" the repo's one plain
   shell (pane 0); an item at its limit is disabled and says why, "+" itself when both are. The shell's card shows only
   while its pane runs (or ended by itself with the page open): Stop or x removes it. An extra pane's header x
   closes it after an in-page confirm and the layout shrinks; Maximize works per pane; every layout change refits the
   terminals. Panes 4-6 (left over from the 6-pane era) are never shown nor started. Pane 7 (EUREKA_PANE) is the repo's Eureka orchestrator, opened and closed by ccbridge: while it is
   listed it has a card titled "Eureka" (no Start / Stop, model selector or close x; the page only attaches to it),
   found by the 15 s poll; `cards()` (pure) gives the cards shown: with 3 Claude panes and Eureka the Terminal card is
   only hidden (its pane keeps running, nothing is POSTed for it) and shows again when pane 7 is gone. Each Claude card has a model / effort
   selector (remembered on the server and applied at the pane's next start; the page never types into a running pane,
   review R2 D01: a slash command plus Enter could answer a permission dialog, so the card shows the command to type,
   `/model <x>` / `/effort <x>`, with a Copy button), a context meter (ctx tokens, amber / red thresholds) and
   "Copy /compact" (the same copy-able hint). A repo whose rename failed / ended shows its status (N2). The browser side of Contract A (/api/term/*, one WebSocket per pane). board.js loads this file only on the Terminal route and hands it a persistent host element that its DOM
   patcher never touches. xterm.js is reached through an adapter (window.Terminal + window.FitAddon, loaded from
   /web/vendor/xterm/); without it every pane says so and the rest keeps working. Every text from the server goes
   into the DOM with textContent / setAttribute on fixed names. The token lives in memory only: never in a URL
   (the WebSocket is authenticated by the login cookie and its Origin), browser storage or a log. Login (review R1
   F1): board.js takes the secret out of the URL fragment (`#/terminal?k=<secret>`, what `ccbridge term open`
   opens) and hands it over (env.loginSecret / login()); it is POSTed once to /api/term/login, whose answer sets
   an HttpOnly cookie, then forgotten. Any 401 {"error": "locked"} puts the tab in its locked state: a short note
   with the command to run instead of panes. Under node (`module` defined) createTerm and the pure logic are exported for
   tests/test_web_terminal.py. */
(function () {
  "use strict";

  // ---------------------------------------------------------------- pure logic (exported for the node tests)
  const VENDOR_CSS = "/web/vendor/xterm/xterm.css";
  const VENDOR_JS = ["/web/vendor/xterm/xterm.js", "/web/vendor/xterm/addon-fit.js"];
  const MAX_CLAUDE = 6;                  // Claude panes 1..6 the server may report per repo
  const AUTO_STOP_HIDDEN = true;         // running panes above MAX_SHOWN are stopped on load (review R3 F8)
  const MAX_SHOWN = 3;                   // Claude panes 1..3 shown (Terminal + 3 = at most 4 cards)
  /** The split layout's grid class for n cards (Terminal included): n1 | n2 | n3 | n4. */
  function layoutClass(n) { return "n" + Math.max(1, Math.min(MAX_SHOWN + 1, n | 0)); }
  const EUREKA_PANE = 7;                 // the repo's Eureka orchestrator: opened / closed by ccbridge, never by the page
  function paneDef(n) {
    return n === 0 ? { pane: 0, kind: "shell", title: "Terminal" }
      : n === EUREKA_PANE ? { pane: n, kind: "eureka", title: "Eureka" } : { pane: n, kind: "claude", title: "Claude Code " + n };
  }
  /** The cards shown, in order, for the open panes (numbers or {pane} entries): [0] (the shell) + Claude panes 1..3 + [7]
   *  (the Eureka pane), each when open, while that is at most 4 cards; with 3 Claude panes and the Eureka pane the shell is
   *  left out ([1, 2, 3, 7]). Leaving it out is page-only: its pane keeps running and returns when pane 7 goes. */
  function cards(panes) {
    const nums = new Set((Array.isArray(panes) ? panes : []).map((x) => (x && typeof x === "object" ? x.pane : x)));
    const claude = [];
    for (let n = 1; n <= MAX_SHOWN; n++) if (nums.has(n)) claude.push(n);
    const out = (nums.has(0) ? [0] : []).concat(claude, nums.has(EUREKA_PANE) ? [EUREKA_PANE] : []);
    return out.length <= MAX_SHOWN + 1 ? out : out.slice(1);
  }
  /** Why "+" cannot add a pane of `kind` ("claude" | "shell") to the open panes (numbers), or "" when it can. */
  function plusLimit(kind, nums) {
    if (kind === "claude") return [1, 2, 3].every((n) => nums.includes(n)) ? "at most " + MAX_SHOWN + " Claude Code panes" : "";
    return nums.includes(0) ? "already open" : cards(nums.concat([0])).includes(0) ? "" : "no room: close a Claude Code pane first";
  }
  const PLUS_KINDS = [["claude", "Claude Code"], ["shell", "Terminal"]];
  const PLUS_FULL = "Every pane is open (Terminal and " + MAX_SHOWN + " Claude Code): close one first";
  const AUTOSTART = [1];                 // opening a repo starts these (when not running); the rest only via "+"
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
  const FIT_MS = 60;                     // resize storms: at most one fit + resize message per pane per FIT_MS
  const REPOS_RETRY_MS = 5000;
  const GONE_TRIES = 12;                               // list reads after the open repo vanished (a rename in progress)
  const TOKEN_RE = /^[0-9a-f]{64}$/;
  const RENAME_STATES = ["renaming", "failed", "partial"];   // a successful rename shows nothing (rename.log has it)
  const SECRET_RE = /^[0-9a-f]{64}$/;
  const OPEN_CMD = "ccbridge term open";
  const LOCKED = "The terminal is locked: only a browser holding the board's secret may use it. In a terminal on " +
    "this Mac run the command below; it opens this page with the secret, which this browser then keeps as a " +
    "cookie (30 days).";
  const NOT_SLASH = "Claude Code's own /restart does not apply ccbridge's rules: use this Restart button";
  const NOT_INSTALLED = "Terminal renderer not installed: xterm.js is missing under /web/vendor/xterm/. " +
    "The pane still runs on the server; Start / Stop work.";
  // xterm theme key -> the board's CSS variable (board.css :root, dark and light) and a fallback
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
        .map((x) => ({ pane: x.pane, kind: x.kind })).sort((a, b) => a.pane - b.pane);
      if (list.length) out.set(key, list);
    }
    return out;
  }
  /** The marker text of a repo's waiting panes ("waiting for you: pane 1 question, pane 3 permission"), or "". */
  function waitText(list) {
    if (!list || !list.length) return "";
    return "waiting for you: " + list.map((x) => "pane " + x.pane + " " + WAIT_KINDS[x.kind]).join(", ");
  }
  /** A signature of the waiting map (a change re-draws the list, the headers and the tab title). */
  function waitSig(m) { return Array.from(m.entries()).map(([k, l]) => k + ":" + l.map((x) => x.pane + x.kind).join(",")).join("|"); }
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
    if (waits) return "it waits for your answer (" + WAIT_KINDS[waits] + ")";
    const b = rules && rules.busy;
    return !b ? "" : b === "waiting for Ve's answer" ? "it waits for your answer"
      : b === "process list unavailable" ? "the process list could not be read, so a command may be running" : b;
  }
  /** The server's pane list -> entries for pane 1 and every other listed pane (0, 2..6, and 7: Eureka), in pane order. */
  function normalizePanes(j) {
    const by = new Map(AUTOSTART.map((n) => [n, blankPane(n)]));
    for (const x of (j && Array.isArray(j.panes) ? j.panes : []).slice(0, 64)) {
      if (!x || !Number.isInteger(x.pane) || x.pane < 0 || (x.pane > MAX_CLAUDE && x.pane !== EUREKA_PANE)) continue;
      const e = { pane: x.pane, state: STATES.includes(x.state) ? x.state : "stopped",
        exit_code: Number.isInteger(x.exit_code) ? x.exit_code : null,
        model: MODELS.includes(x.model) && x.model !== "default" ? x.model : null,
        effort: EFFORTS.includes(x.effort) && x.effort !== "default" ? x.effort : null,
        context_tokens: count(x.context_tokens), tokens_today: count(x.tokens_today) || 0 };
      if (x.started !== undefined) e.started = startedWith(x.started);
      e.rules = rulesOf(x.rules);
      by.set(x.pane, e);
    }
    return Array.from(by.values()).sort((a, b) => a.pane - b.pane);
  }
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
  function wsUrl(loc, key, pane) {
    const proto = loc && loc.protocol === "https:" ? "wss:" : "ws:";
    return proto + "//" + str(loc && loc.host) + "/api/term/ws?repo=" + encodeURIComponent(key) + "&pane=" + pane;
  }
  /** A server text frame -> {type: "exit", code} or null (anything else is ignored). */
  function parseServerText(data) {
    let j = null;
    try { j = JSON.parse(data); } catch (e) { return null; }
    if (j && j.type === "exit") return { type: "exit", code: Number.isInteger(j.code) ? j.code : null };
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
    return p.state;
  }
  /** xterm.js's documented API behind a small interface; null when the library is not loaded. */
  function makeAdapter(win) {
    const T = win && win.Terminal;
    const FA = win && win.FitAddon;
    const Fit = FA && typeof FA.FitAddon === "function" ? FA.FitAddon : (typeof FA === "function" ? FA : null);
    if (typeof T !== "function" || !Fit) return null;
    return {
      create(elem, theme, font) {
        const t = new T({ theme, fontFamily: font || undefined, fontSize: 13, cursorBlink: true, scrollback: 5000 });
        const fit = new Fit();
        t.loadAddon(fit);
        t.open(elem);
        return {
          write(b) { t.write(b); },
          onData(fn) { const d = t.onData(fn); return () => { if (d && d.dispose) d.dispose(); }; },
          fit() { try { fit.fit(); } catch (e) { /* not laid out yet */ } return { cols: t.cols, rows: t.rows }; },
          reset() { t.reset(); },
          focus() { t.focus(); },
          setTheme(th) { t.options.theme = th; },
          dispose() { t.dispose(); },
        };
      },
    };
  }

  const LOGIC = { PANES, AUTOSTART, MAX_CLAUDE, MAX_SHOWN, EUREKA_PANE, cards, layoutClass, plusLimit, restartCuts, NOT_SLASH, MODELS, EFFORTS, CTX_AMBER, CTX_RED, CTX_TIP, NOT_INSTALLED, LOCKED, OPEN_CMD,
    THEME_VARS, paneDef, validKey, termHash, shortPath, normalizeRepos, orderRepos, renameLine, normalizeWaiting, waitText, waitSig, filterRepos, normalizePanes, paneState, fmtTokens,
    ctxLevel, retryDelay, clampSize, wsUrl, parseServerText, themeFrom, makeAdapter };

  // ---------------------------------------------------------------- the Terminal view
  /** env: document, window, fetch, setTimeout, clearTimeout, WebSocket, ResizeObserver, loadAsset(url) -> Promise,
   *  getComputedStyle(elem), onChange() (the repo count changed: the board redraws its tab), go(key) (the board
   *  navigates to #/terminal/<key>: a new repository opens). */
  function createTerm(env) {
    const doc = env.document;
    const win = env.window || {};
    const WS = env.WebSocket || win.WebSocket;
    const RO = env.ResizeObserver || win.ResizeObserver || null;
    const S = { made: {}, repos: null, reposErr: "", reposBusy: false, reposTimer: null, q: "", key: null, open: null, shown: false,
      gen: 0, token: null, tokenP: null, panes: [], max: null, adapterP: null, adapter: undefined,
      locked: false, loginP: null, loginErr: "", grid: null, plus: null, menu: null, dlg: null,
      pollTimer: null, newBusy: false, newErr: "", ready: false, renameSeen: new Set(), reposVer: null, at: null, gone: 0,
      waiting: new Map() };

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function button(cls, text, label, fn) {
      const b = el("button", cls, text);
      b.setAttribute("type", "button");
      if (label) b.setAttribute("aria-label", label);
      b.addEventListener("click", (ev) => { if (ev && ev.stopPropagation) ev.stopPropagation(); if (!b.disabled) fn(); });
      return b;
    }
    function setDisabled(b, off) {
      b.disabled = !!off;
      if (off) b.setAttribute("disabled", ""); else b.removeAttribute("disabled");
    }
    /** The open dialog's keys (review R3 F7), on the document in the capture phase (before a pane's xterm sees them):
     *  Escape cancels, Tab / Shift+Tab stay inside the dialog. Enter is left to the browser: it presses the focused
     *  button. */
    function dlgKey(e) {
      const d = S.dlg;
      if (!d || !d.box.parentNode) { menuKey(e); return; }
      const stop = () => { if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); };
      if (e.key === "Escape") { stop(); d.cancel(); }
      else if (e.key === "Tab") {
        const f = d.box.findAll ? d.box.findAll(focusable) : Array.from(d.box.querySelectorAll("button")).filter(focusable);
        const i = f.indexOf(doc.activeElement);
        let to = null;
        if (i < 0) to = e.shiftKey ? f[f.length - 1] : f[0];
        else if (e.shiftKey && i === 0) to = f[f.length - 1];
        else if (!e.shiftKey && i === f.length - 1) to = f[0];
        if (to || !f.length) stop();
        if (to && to.focus) to.focus();
      }
    }
    function focusable(x) { return x.tagName === "BUTTON" && !x.disabled; }
    /** The open "+" menu's keys: arrows / Home / End move, Enter chooses (Space: the browser's click), Escape closes
     *  it back to "+", Tab closes it and moves on. ArrowDown on "+" opens it. */
    function menuKey(e) {
      const stop = () => { if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); };
      const m = S.menu;
      if (!m) {
        if (e.key === "ArrowDown" && S.plus && doc.activeElement === S.plus && !S.plus.disabled) { stop(); openMenu(); }
        return;
      }
      if (e.key === "Escape") { stop(); closeMenu(true); return; }
      if (e.key === "Tab") { closeMenu(true); return; }       // the browser then moves on from "+"
      const f = m.items.map((x) => x.b).filter(focusable);
      const i = f.indexOf(doc.activeElement);
      if (e.key === "Enter") {
        if (i < 0) return;
        stop();
        if (!e.repeat) f[i].click();                          // a held Enter that opened the menu chooses nothing
        return;
      }
      const to = e.key === "ArrowDown" ? (i + 1) % f.length : e.key === "ArrowUp" ? (i <= 0 ? f.length : i) - 1
        : e.key === "Home" ? 0 : e.key === "End" ? f.length - 1 : null;
      if (to === null) return;
      stop();
      if (f[to]) f[to].focus();
    }
    /** A press outside the open "+" menu closes it (the press itself still does what it does). */
    function menuPress(e) {
      if (!S.menu) return;
      for (let n = e.target; n; n = n.parentNode) if (n === S.menu.wrap) return;
      closeMenu(false);
    }
    if (doc.addEventListener) {
      doc.addEventListener("keydown", dlgKey, true);
      doc.addEventListener("mousedown", menuPress, true);
    }

    // ---- the persistent skeleton
    const host = el("div", "term");
    host.setAttribute("data-k", "term");
    const side = el("aside", "tside");
    const filt = el("input", "tfilter");
    filt.type = "search";
    filt.placeholder = "Filter repositories";
    filt.autocomplete = "off";
    filt.spellcheck = false;
    filt.setAttribute("aria-label", "filter repositories");
    const list = el("nav", "tlist");
    list.setAttribute("aria-label", "repositories");
    const thd = el("div", "thd");
    const bNewRepo = button("tb tnew", "+ New", "new repository", () => { onNewRepo(); });
    bNewRepo.setAttribute("title", "Create a new repository (new-repository) and open it");
    thd.append(el("span", null, "Repositories"), el("span", "sp"), bNewRepo);
    side.append(thd, filt, list);
    const main = el("section", "tmain");
    host.append(side, main);
    filt.addEventListener("input", () => { S.q = String(filt.value).slice(0, 200); renderList(); });

    // ---- server calls (same origin, /api/term/ only)
    function lockedErr() { const e = new Error("locked"); e.status = 401; return e; }
    /** A 401 from the server: no (valid) cookie. Panes give way to the locked note. */
    function setLocked() {
      S.token = null;
      if (S.locked) return;
      S.locked = true;
      if (S.shown) { closeRepo(); sync(); }
    }
    /** The secret from the URL fragment -> POST /api/term/login (the answer sets the cookie); then unlocked. */
    function login(secret) {
      if (!isStr(secret) || !SECRET_RE.test(secret)) {
        S.loginErr = "The link's secret is malformed: run " + OPEN_CMD + " again.";
        if (S.shown && S.locked) sync();
        return Promise.resolve(false);
      }
      const p = env.fetch("/api/term/login", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ secret }), cache: "no-store", credentials: "same-origin", redirect: "error" })
        .then((res) => {
          if (res.status !== 200) throw new Error("HTTP " + res.status);
          S.loginErr = "";
          S.token = null;
          if (S.locked) { S.locked = false; closeRepo(); }
          return true;
        })
        .catch((e) => {
          S.loginErr = "The link's secret was refused (" + String(e && e.message || e).slice(0, 80) + "): it may be " +
            "an old one; run " + OPEN_CMD + " again.";
          return false;
        })
        .then((ok) => { if (S.loginP === p) S.loginP = null; if (S.shown) sync(); return ok; });
      S.loginP = p;
      return p;
    }
    function getToken() {
      if (S.token) return Promise.resolve(S.token);
      if (S.loginP) return S.loginP.then(() => getToken());   // a login in flight: its cookie first
      if (!S.tokenP) {
        S.tokenP = env.fetch("/api/term/token", { cache: "no-store", credentials: "same-origin", redirect: "error" })
          .then(async (res) => {
            if (res.status === 401) { setLocked(); throw lockedErr(); }
            if (res.status !== 200) throw new Error("token refused (HTTP " + res.status + ")");
            const j = JSON.parse(await res.text());
            if (!j || !isStr(j.token) || !TOKEN_RE.test(j.token)) throw new Error("bad token answer");
            S.token = j.token;
            return j.token;
          })
          .finally(() => { S.tokenP = null; });
      }
      return S.tokenP;
    }
    async function api(method, path, body, retried) {
      if (!isStr(path) || !path.startsWith("/api/term/")) throw new Error("refused path");
      const tok = await getToken();
      const opts = { method, headers: { "X-CCB-Token": tok }, cache: "no-store", credentials: "same-origin", redirect: "error" };
      if (body) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
      const res = await env.fetch(path, opts);
      if (res.status === 401) { setLocked(); throw lockedErr(); }
      if (res.status === 403 && !retried) {                // a new server start: a new token, once
        if (S.token === tok) S.token = null;
        return api(method, path, body, true);
      }
      const text = await res.text();
      let j = null;
      try { j = JSON.parse(text); } catch (e) { j = null; }
      if (res.status !== 200) {
        const err = new Error(j && isStr(j.error) ? j.error.slice(0, 200) : "HTTP " + res.status);
        err.status = res.status;
        throw err;
      }
      return j || {};
    }
    function retryRepos() {
      if (!S.shown || doc.hidden) return;
      if (S.reposTimer !== null) env.clearTimeout(S.reposTimer);
      S.reposTimer = env.setTimeout(() => { S.reposTimer = null; if (S.shown && !doc.hidden) loadRepos(); }, REPOS_RETRY_MS);
    }
    async function loadRepos(force) {
      if (S.reposBusy && !force) return;
      S.reposBusy = true;
      if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
      try {
        const res = await env.fetch("/api/term/repos", { cache: "no-store", credentials: "same-origin", redirect: "error" });
        if (res.status !== 200) throw new Error("HTTP " + res.status);
        const before = S.repos ? S.repos.length : null;
        S.repos = orderRepos(normalizeRepos(JSON.parse(await res.text())), S.made);
        S.reposErr = "";
        if (before !== S.repos.length && env.onChange) env.onChange();
        // The open repo left the list: matched by the path it had when it was opened, not by the previous list (one
        // read in the middle of a rename has neither its old entry nor `renamedFrom`), so the list is read again a
        // few times (GONE_TRIES, then nothing more) until the rename is recorded.
        const gone = S.at !== null && S.at.key === S.key && S.at.path && !S.repos.some((r) => r.key === S.key);
        const moved = gone ? S.repos.find((r) => r.renamedFrom === S.at.path) : null;
        if (moved && S.shown) { if (env.go) env.go(moved.key); else show(moved.key); }   // the open repo was renamed
        else if (gone && S.gone < GONE_TRIES) { S.gone++; retryRepos(); }
      } catch (e) {
        S.reposErr = "Repositories could not be loaded (" + String(e && e.message || e).slice(0, 120) + "); retrying.";
        retryRepos();
      } finally {
        S.reposBusy = false;
      }
      if (S.shown) { renderList(); sync(); }
    }
    /** "+ New": POST /api/term/repos/new, then the list again and the new repository opened (panes 0 and 1 start). */
    async function onNewRepo() {
      if (S.newBusy || S.locked) return;
      S.newBusy = true;
      S.newErr = "";
      setDisabled(bNewRepo, true);
      try {
        const j = await api("POST", "/api/term/repos/new", {});
        if (!j || !validKey(j.key)) throw new Error("bad answer");
        S.made[j.key] = env.now ? env.now() : Date.now();
        await loadRepos(true);
        if (env.go) env.go(j.key); else show(j.key);
      } catch (e) {
        if (!(e && e.status === 401)) S.newErr = "New repository failed: " + String(e && e.message || e).slice(0, 200);
      } finally {
        S.newBusy = false;
        setDisabled(bNewRepo, false);
        if (S.shown) renderList();
      }
    }

    /** The sidebar's delete (the trash can on a repo row): POST /api/term/repos/delete {repo} for the preview (dirty,
     *  refusal), then an in-page dialog (never window.confirm) naming the folder and the Trash, warning about
     *  uncommitted changes. One click on Move to Trash sends {repo, confirm: its name} (the server checks it); the
     *  focus starts on Cancel, so a stray Enter deletes nothing. After a delete the repo leaves the list and the view
     *  goes to the next repo (or the empty Terminal tab). */
    async function onDelete(r, opener) {
      if (S.delBusy || S.locked) return;
      S.delBusy = true;
      dropAsk();
      let pre = null, err = "";
      try { pre = await api("POST", "/api/term/repos/delete", { repo: r.key }); } catch (e) {
        if (e && e.status === 401) { S.delBusy = false; return; }
        err = String(e && e.message || e).slice(0, 300);
      }
      S.delBusy = false;
      const name = pre && isStr(pre.name) ? pre.name : r.name;
      const box = el("div", "tconfirm tdeldlg");
      box.setAttribute("role", "alertdialog");
      box.setAttribute("aria-label", "Move " + name + " to the Trash");
      const done = () => { if (S.dlg !== d) return; S.dlg = null; if (box.parentNode) box.parentNode.removeChild(box); };
      const cancel = () => {
        done();
        try { if (opener && opener.isConnected !== false && opener.focus) opener.focus(); } catch (e) { /* no focus */ }
      };
      const d = { box, done, cancel };
      const msg = el("p", "tderr hidden", "");
      const row = el("div", "trow");
      const no = button("tb", pre && !pre.refusal && !err ? "Cancel" : "Close", null, cancel);
      box.append(el("p", "tdt", "Delete \u201c" + name + "\u201d?"));
      if (err || !pre || pre.refusal) {
        box.append(el("p", "tderr", "It cannot be deleted: " + (err || str(pre && pre.refusal).slice(0, 600))));
        row.append(no);
      } else {
        box.append(el("p", null, "The folder " + str(pre.path || r.path) + " goes to the Trash (you can put it back from " +
          "there); its panes stop."));
        if (pre.dirty === true) box.append(el("p", "twarn", "It has uncommitted changes: they go to the Trash with it."));
        const ok = button("tb tok", "Move to Trash", null, async () => {
          setDisabled(ok, true);
          try {
            await api("POST", "/api/term/repos/delete", { repo: r.key, confirm: name });
          } catch (e) {
            msg.textContent = "Delete failed: " + String(e && e.message || e).slice(0, 600);
            msg.className = "tderr";
            setDisabled(ok, false);
            if (S.dlg === d && no.focus) no.focus();           // the disabled button lost the focus
            return;
          }
          done();
          afterDelete(r.key);
        });
        row.append(ok, no);
      }
      box.append(msg, row);
      dropAsk();                                               // one dialog: a confirm opened during the preview closes
      S.dlg = d;
      main.append(box);
      try { if (no.focus) no.focus(); } catch (e) { /* no focus in this DOM */ }
    }
    async function afterDelete(key) {
      const shown = filterRepos(S.repos || [], S.q);
      const i = shown.findIndex((x) => x.key === key);
      const rest = shown.filter((x) => x.key !== key);
      const next = rest.length ? rest[Math.min(Math.max(i, 0), rest.length - 1)] : null;
      if (S.open === key) closeRepo();
      if (S.at && S.at.key === key) S.at = null;       // deleted here, not renamed: nothing to follow
      S.repos = (S.repos || []).filter((x) => x.key !== key);
      delete S.made[key];
      if (env.onChange) env.onChange();     // the reload below sees the filtered count: it would not tell the board
      await loadRepos(true);
      const target = next && S.repos.some((x) => x.key === next.key) ? next.key : (S.repos[0] ? S.repos[0].key : null);
      if (env.go) env.go(target); else show(target);
    }

    // ---- the xterm adapter, loaded once
    function ensureAdapter() {
      if (!S.adapterP) {
        const ready = makeAdapter(win);
        if (ready || !env.loadAsset) S.adapterP = Promise.resolve(ready);
        else {
          if (env.loadAsset) env.loadAsset(VENDOR_CSS).catch(() => null);
          S.adapterP = VENDOR_JS.reduce((p, url) => p.then(() => env.loadAsset(url)), Promise.resolve())
            .then(() => makeAdapter(win), () => makeAdapter(win));
        }
        S.adapterP.then((a) => { S.adapter = a; });
      }
      return S.adapterP;
    }
    function theme() {
      const de = doc.documentElement;
      const gcs = env.getComputedStyle || (win.getComputedStyle ? win.getComputedStyle.bind(win) : null);
      let cs = null;
      try { cs = gcs ? gcs(de) : null; } catch (e) { cs = null; }
      return themeFrom((n) => (cs && cs.getPropertyValue ? cs.getPropertyValue(n) : ""));
    }
    function font() {
      const de = doc.documentElement;
      const gcs = env.getComputedStyle || (win.getComputedStyle ? win.getComputedStyle.bind(win) : null);
      try { return gcs ? str(gcs(de).getPropertyValue("--m")).trim() : ""; } catch (e) { return ""; }
    }
    if (win.matchMedia) {                       // the system switched light / dark: the panes follow the board
      try {
        const mq = win.matchMedia("(prefers-color-scheme: light)");
        if (mq && mq.addEventListener) mq.addEventListener("change", () => {
          const th = theme();
          for (const p of S.panes) if (p.term) p.term.setTheme(th);
        });
      } catch (e) { /* no media queries: the theme stays */ }
    }

    // ---- sidebar
    function renderList() {
      const kids = [];
      if (S.newErr) kids.push(el("div", "tempty terr", S.newErr));
      if (S.repos === null) kids.push(el("div", "tempty", S.reposErr || "Loading…"));
      else {
        if (S.reposErr) kids.push(el("div", "tempty terr", S.reposErr));
        const shown = filterRepos(S.repos, S.q);
        for (const r of shown) {
          const on = r.key === S.key;
          const a = el("a", on ? "trepo on" : "trepo");
          a.setAttribute("href", termHash(r.key));
          a.setAttribute("title", r.path || r.name);
          if (on) a.setAttribute("aria-current", "page");
          a.append(el("span", "tn", r.name), el("span", "tp", shortPath(r.path)));
          const rl = S.renameSeen.has(renameSeenKey(r)) ? null : renameLine(r.rename);
          if (rl) {
            const st = el("span", rl[1] ? "trst " + rl[1] : "trst", rl[0]);
            st.setAttribute("title", rl[2]);
            a.append(st);
          }
          const wt = waitText(S.waiting.get(r.key));
          if (wt) a.append(el("span", "twait", wt));
          const w = el("div", on ? "trepow on" : "trepow");
          const del = button("tdel", "", "Move " + r.name + " to the Trash", () => { onDelete(r, del); });
          del.setAttribute("title", "Move to the Trash\u2026");
          const can = el("span", "tcan");                    // the trash can, drawn by board.css
          can.setAttribute("aria-hidden", "true");
          del.append(can);
          w.append(del, a);                                    // beside the link, not in it: its click never opens the repo
          if (env.plans) w.append(plansButton(r));
          kids.push(w);
        }
        if (!shown.length) kids.push(el("div", "tempty", S.repos.length ? "No repository matches." : "No repositories."));
      }
      const had = doc.activeElement && doc.activeElement.getAttribute ? doc.activeElement.getAttribute("data-k") : null;
      list.replaceChildren(...kids);
      S.plansSig = plansSig();
      if (had && had.startsWith("tplans:")) {             // a badge change re-draws the rows: the focus stays put
        const b = (list.findAll ? list.findAll((e) => e.tagName === "BUTTON") : Array.from(list.querySelectorAll("button")))
          .find((e) => e.getAttribute("data-k") === had);
        if (b && b.focus) b.focus();
      }
    }
    /** A repo row's plans button (right edge): the board's plans dialog for that repo (env.plans, board.js), a
     *  badge with its open / running plans. Beside the link: its click never selects the repo nor starts panes. */
    function plansButton(r) {
      const n = plansCount(r);
      const b = button("tplans", "", "Plans of " + r.name, () => { env.plans.open(r); });
      b.setAttribute("data-k", "tplans:" + r.key);
      b.setAttribute("title", n ? n + (n === 1 ? " open plan" : " open plans") : "Plans");
      b.setAttribute("aria-haspopup", "dialog");
      const ic = el("span", "tpl");                         // the plan icon, drawn by board.css
      ic.setAttribute("aria-hidden", "true");
      b.append(ic);
      if (n) b.append(el("span", "tpc", String(n)));
      return b;
    }
    function plansCount(r) {
      let n = 0;
      try { n = env.plans.count(r); } catch (e) { n = 0; }
      return Number.isInteger(n) && n > 0 ? n : 0;
    }
    function plansSig() { return env.plans && S.repos ? S.repos.map((r) => plansCount(r)).join(",") : ""; }
    /** The board's runs changed: re-draw the rows when a plans badge moved (board.js calls it on every render). */
    function plansChanged() { if (S.shown && env.plans && plansSig() !== S.plansSig) renderList(); }

    // ---- panes: the split view, one card per shown pane (Terminal + Claude 1..3) in pane order
    function alive(p) { return !p.dead && p.gen === S.gen; }
    function claudePanes() { return S.panes.filter((p) => p.def.kind === "claude"); }
    function paneBy(n) { return S.panes.find((p) => p.def.pane === n) || null; }
    function setMsg(p, text) {
      if (p.msg.textContent !== text) p.msg.textContent = text;
      p.msg.className = text ? "tmsg" : "tmsg hidden";
    }
    function paint(p) {
      const run = p.state === "running";
      p.dot.className = "tdot s-" + p.state;
      p.word.textContent = stateWord(p);
      if (p.bStart) { setDisabled(p.bStart, run || p.busy); setDisabled(p.bStop, !run || p.busy); }
      if (p.bNew) setDisabled(p.bNew, p.busy);
      if (p.selModel) { setDisabled(p.selModel, p.busy); setDisabled(p.selEffort, p.busy); }   // no change mid-start
      if (p.bClose) setDisabled(p.bClose, p.busy);
      if (p.bRules) setDisabled(p.bRules, p.busy || p.checking);
      paintStarted(p);
      paintRules(p);
    }
    /** The header's "runs <model>": what the running session was started with, marked when the menu says otherwise. */
    function paintStarted(p) {
      if (!p.runEl) return;
      const s = p.started;
      const show = p.state === "running" && s !== undefined;
      const text = !show ? "" : s === null ? "runs: unknown" : "runs: " + (s.model || "default") + (s.effort ? " · " + s.effort : "");
      const diff = show && s !== null && (s.model !== p.model || s.effort !== p.effort);
      if (p.runEl.textContent !== text) p.runEl.textContent = text;
      p.runEl.className = "trun" + (diff ? " diff" : "") + (show ? "" : " hidden");
      p.runEl.setAttribute("title", !show ? "" : s === null ? "Started before the model was recorded: restart the pane to see it"
        : "Model" + (s.effort ? " and effort" : "") + " this session was started with" + (diff ? "; the menu's choice differs and applies at the next start" : ""));
    }
    function refreshStarted(p) {
      if (p.def.kind !== "claude") return;
      const seq = ++p.startSeq;
      api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key)).then((j) => {
        if (!alive(p) || seq !== p.startSeq) return;
        const s = paneState(normalizePanes(j), p.def.pane);
        p.started = s.started;
        p.rules = s.rules || null;                  // the new session's: a stale marker is gone
        paint(p);
      }, () => null);                               // the next poll reads it
    }
    function paintMeter(p) {
      if (!p.ctxEl) return;
      const lv = ctxLevel(p.ctx);
      const text = p.ctx === null ? "" : "ctx " + fmtTokens(p.ctx);
      const tip = CTX_TIP + (p.today ? " (today: " + fmtTokens(p.today) + " tokens)" : "");
      p.ctxEl.textContent = text;
      p.ctxEl.className = "tctx" + (lv ? " " + lv : "") + (text ? "" : " hidden");
      p.ctxEl.setAttribute("title", tip);
    }
    /** The layout: the cards `cards()` shows (the shell's card is only hidden, its pane untouched), grid class by
     *  their count (n2 / n3 / n4), a maximized pane alone; "+" state; every shown terminal refit. */
    function paintGrid() {
      if (!S.grid) return;
      const shown = cards(S.panes.map((p) => p.def.pane));
      if (S.max !== null && (!paneBy(S.max) || !shown.includes(S.max))) S.max = null;
      S.grid.className = "tgrid " + layoutClass(shown.length) + (S.max === null ? "" : " max");
      for (const p of S.panes) {
        const on = S.max === p.def.pane;
        p.card.className = "tcard" + (p.def.kind === "shell" ? " tterm" : p.def.kind === "eureka" ? " teureka" : "")
          + (on ? " tmax" : "") + (shown.includes(p.def.pane) ? "" : " hidden");
        p.bMax.textContent = on ? "Restore" : "Maximize";
        p.bMax.setAttribute("aria-label", (on ? "restore " : "maximize ") + p.def.title);
      }
      paintPlus();
      for (const p of S.panes) if (shown.includes(p.def.pane)) scheduleFit(p);
    }
    function closeWs(p) {
      const ws = p.ws;
      p.ws = null;
      p.opened = false;
      p.last = null;
      if (ws) { try { ws.close(); } catch (e) { /* already closed */ } }
    }
    function clearTimers(p) {
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      if (p.fitTimer !== null) { env.clearTimeout(p.fitTimer); p.fitTimer = null; }
    }
    function send(p, obj) {
      const ws = p.ws;
      if (ws && p.opened && ws.readyState === 1) { ws.send(JSON.stringify(obj)); return true; }
      return false;
    }
    /** Copy a text to the clipboard (never typed into a pane); the button says "Copied" once it worked. */
    function copyText(text, btn) {
      const cb = env.clipboard || (win.navigator && win.navigator.clipboard) || null;
      if (cb && cb.writeText) Promise.resolve(cb.writeText(text)).then(() => { if (btn) btn.textContent = "Copied"; }, () => {});
    }
    /** The card's hint row: a lead text, then (optional) a command to type yourself with its Copy button. */
    function showHint(p, lead, cmd) {
      if (!p.hint) return;
      const kids = [el("span", null, lead)];
      if (cmd) {
        const copy = button("tcopy", "Copy", "copy " + cmd, () => copyText(cmd, copy));
        kids.push(el("code", "tcmd", cmd), copy);
      }
      p.hint.replaceChildren(...kids);
      p.hint.className = "thint";
    }
    function sendSize(p, force) {
      if (!p.term || !p.ws || !p.opened) return;
      const sz = p.term.fit() || {};
      const cols = clampSize(sz.cols);
      const rows = clampSize(sz.rows);
      if (cols === null || rows === null) return;
      if (!force && p.last && p.last.cols === cols && p.last.rows === rows) return;
      p.last = { cols, rows };
      send(p, { type: "resize", cols, rows });
    }
    function scheduleFit(p) {
      if (p.fitTimer !== null || !alive(p)) return;
      p.fitTimer = env.setTimeout(() => {
        p.fitTimer = null;
        if (!alive(p) || !p.term) return;
        if (p.ws && p.opened) sendSize(p, false); else p.term.fit();
      }, FIT_MS);
    }
    function scheduleReconnect(p) {
      if (!alive(p) || p.timer !== null) return;
      const d = retryDelay(p.retries++);
      setMsg(p, "Connection lost; reconnecting in " + Math.max(1, Math.round(d / 1000)) + " s.");
      p.timer = env.setTimeout(() => { p.timer = null; reconnect(p); }, d);
    }
    /** After a dropped socket: the pane's state again (the board server may have restarted), a start when the
     *  server no longer has it (an exited pane stays exited), then a new socket. */
    async function reconnect(p) {
      if (!alive(p)) return;
      let st;
      try { st = paneState(normalizePanes(await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key))), p.def.pane); }
      catch (e) { if (alive(p)) scheduleReconnect(p); return; }
      if (!alive(p) || p.busy) return;
      if (st.state === "exited") { p.state = "exited"; p.exitCode = st.exit_code; setMsg(p, ""); paint(p); return; }
      if (st.state !== "running" && p.def.kind === "eureka") { p.state = st.state; setMsg(p, ""); paint(p); return; }  // ccbridge's
      if (st.state !== "running" && p.def.kind === "shell") { removePane(p); return; }   // stopped meanwhile: only "+" starts one
      if (st.state !== "running" && !(await doStart(p, false))) { if (alive(p)) scheduleReconnect(p); return; }
      if (alive(p)) { if (st.state === "running") p.started = st.started; p.state = "running"; paint(p); attach(p); }
    }
    function attach(p) {
      if (!alive(p) || !p.term || p.ws || p.state !== "running" || !WS) return;
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      const seq = ++p.seq;
      getToken().then(() => {                       // the socket itself carries no token: cookie + Origin
        if (!alive(p) || p.ws || p.state !== "running" || seq !== p.seq) return;
        let ws;
        try { ws = new WS(wsUrl(win.location, p.key, p.def.pane)); } catch (e) { scheduleReconnect(p); return; }
        ws.binaryType = "arraybuffer";
        p.ws = ws;
        p.opened = false;
        ws.addEventListener("open", () => {
          if (p.ws !== ws) return;
          p.opened = true;
          p.retries = 0;
          // The server replays the pane's buffer (no doubled output), and before it the modes set earlier that are
          // still on (ptymodes: mouse tracking, so the wheel reaches Claude). The page adds no mode of its own: it
          // cannot know what the program turned off while the repo was not open.
          p.term.reset();
          setMsg(p, "");
          sendSize(p, true);
        });
        ws.addEventListener("message", (ev) => {
          if (p.ws !== ws) return;
          const d = ev.data;
          if (isStr(d)) {
            const m = parseServerText(d);
            if (m && m.type === "exit") { p.state = "exited"; p.exitCode = m.code; paint(p); }
            return;
          }
          const b = d instanceof ArrayBuffer ? new Uint8Array(d)
            : ArrayBuffer.isView(d) ? new Uint8Array(d.buffer, d.byteOffset, d.byteLength) : null;
          if (!b) return;
          p.term.write(b);
        });
        ws.addEventListener("close", () => {
          if (p.ws !== ws) return;                  // closed on purpose (stop, close, repo switch, leaving the tab)
          const opened = p.opened;
          p.ws = null;
          p.opened = false;
          p.last = null;
          if (!opened) S.token = null;              // refused handshake (401: cookie gone; 403): ask the server again
          if (alive(p) && p.state === "running") scheduleReconnect(p);
        });
      }, () => { if (alive(p)) scheduleReconnect(p); });
    }
    async function doStart(p, fresh) {
      if (p.def.kind === "eureka") return false;      // opened by ccbridge only (the server answers 403)
      p.busy = true;
      paint(p);
      try {
        await p.saving.catch(() => null);               // a choice still being saved reaches this start
        await api("POST", "/api/term/start", { repo: p.key, pane: p.def.pane, fresh: !!fresh });
        if (!alive(p)) return false;
        p.state = "running";
        p.exitCode = null;
        setMsg(p, "");
        p.started = undefined;
        p.rules = null;
        refreshStarted(p);
        if (p.hint) p.hint.className = "thint hidden";   // the saved model / effort now applies
        return true;
      } catch (e) {
        if (alive(p)) setMsg(p, "Start failed: " + String(e && e.message || e));
        return false;
      } finally {
        if (alive(p)) { p.busy = false; paint(p); }
      }
    }
    async function doStop(p) {
      if (p.def.kind === "eureka") return false;      // closed by ccbridge only
      p.busy = true;
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      closeWs(p);
      paint(p);
      try {
        await api("POST", "/api/term/stop", { repo: p.key, pane: p.def.pane });
        if (!alive(p)) return false;
        p.state = "stopped";
        p.exitCode = null;
        setMsg(p, "");
        return true;
      } catch (e) {
        if (alive(p)) setMsg(p, "Stop failed: " + String(e && e.message || e));
        return false;
      } finally {
        if (alive(p)) {
          p.busy = false;
          paint(p);
          if (p.state === "running") attach(p);     // the stop failed: back to the running pane
        }
      }
    }
    /** A (re)started process: a new socket, so its output starts on a reset screen (the old one, kept open by the
     *  server after an exit, would block attach). */
    function reattach(p) { closeWs(p); attach(p); }
    function onStart(p) {
      if (p.busy || p.state === "running") return;
      doStart(p, false).then((ok) => { if (ok) reattach(p); });
    }
    function onStop(p) {
      if (p.busy || p.state !== "running") return;
      doStop(p).then((ok) => { if (ok && alive(p) && p.def.kind === "shell") removePane(p); });   // a stopped shell has no card
    }
    /** The rules marker's "Restart" (one click): the pane's state is read again, then what Ve would do by hand: stop,
     *  and start resuming the same conversation. Asks first when ccbridge knows of something this would cut off; an
     *  answer counts only for what was asked: the state is read again, and a pane ccbridge restarted is left alone. */
    async function onRulesRestart(p) {
      if (p.busy || p.checking || p.state !== "running") return;
      const seq = p.startSeq;
      const same = () => alive(p) && !p.busy && p.state === "running" && p.startSeq === seq;   // not restarted meanwhile
      for (let agreed = ""; ;) {
        let cuts = "";
        p.checking = true;
        paint(p);
        try {
          const j = await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key));
          if (!alive(p)) return;
          gotWaiting(j);
          const w = (S.waiting.get(p.key) || []).find((x) => x.pane === p.def.pane);
          const s = paneState(normalizePanes(j), p.def.pane);
          if (!same() || s.state !== "running") return;     // ended, or ccbridge is restarting it right now
          if (!s.rules) throw new Error("no rules record");
          if (!s.rules.stale) {                             // ccbridge restarted it since the last read
            p.rules = s.rules;
            p.started = s.started;
            return;
          }
          cuts = restartCuts(s.rules, w && w.kind);
        } catch (e) {
          if (alive(p)) setMsg(p, "Not restarted: its state could not be read: " + String(e && e.message || e));
          return;
        } finally {
          p.checking = false;
          if (alive(p)) paint(p);
        }
        if (!cuts || cuts === agreed) break;
        const answer = ask("Restart " + p.def.title + " now? ccbridge sees: " + cuts + ". The restart cuts that off; the conversation continues.", "Restart");
        S.dlg.owner = p;
        S.dlg.rules = true;                                 // dropped once the marker goes (paintRules)
        if (!(await answer) || !same()) return;
        agreed = cuts;
      }
      if (!(await doStop(p)) || !alive(p) || p.busy) return;
      if (await doStart(p, false)) reattach(p);
    }
    async function onNew(p) {
      if (p.busy) return;
      if (p.state === "running") {
        if (!(await ask("Stop " + p.def.title + " and start a new conversation?", "New conversation")) || !alive(p)) return;
        if (p.busy || !(await doStop(p)) || !alive(p)) return;
      }
      if (await doStart(p, true)) reattach(p);
    }
    function onMax(p) {
      if (!alive(p)) return;
      S.max = S.max === p.def.pane ? null : p.def.pane;
      paintGrid();
      if (p.term) p.term.focus();
    }
    /** The in-page confirm (never window.confirm): one at a time, a newer one or closing the repo answers false. */
    function ask(text, okLabel) {
      dropAsk();
      return new Promise((resolve) => {
        const box = el("div", "tconfirm");
        box.setAttribute("role", "alertdialog");
        box.setAttribute("aria-label", text);
        const done = (v) => { if (S.dlg !== d) return; S.dlg = null; if (box.parentNode) box.parentNode.removeChild(box); resolve(v); };
        const ok = button("tb tok", okLabel, null, () => done(true));
        const no = button("tb", "Cancel", null, () => done(false));
        const row = el("div", "trow");
        row.append(ok, no);
        box.append(el("p", null, text), row);
        const d = { box, done, cancel: () => done(false) };
        S.dlg = d;
        main.append(box);
        try { if (no.focus) no.focus(); } catch (e) { /* no focus in this DOM */ }
      });
    }
    function dropAsk() { if (S.dlg) S.dlg.done(false); }
    function freePane() {
      for (let n = 2; n <= MAX_SHOWN; n++) if (!paneBy(n)) return n;
      return null;
    }
    const openNums = () => S.panes.map((p) => p.def.pane);
    /** "+" and its open menu's items: disabled at the limits (`plusLimit`), with the reason. */
    function paintPlus() {
      if (!S.plus) return;
      const why = PLUS_KINDS.map(([k]) => plusLimit(k, openNums()));
      const full = why.every((w) => w);
      setDisabled(S.plus, !S.ready || full);                  // ready: the panes list was read
      S.plus.setAttribute("title", S.ready && full ? PLUS_FULL : "New pane: Claude Code or Terminal");
      if (!S.menu) return;
      if (full) { closeMenu(false); return; }
      S.menu.items.forEach((x, i) => {
        setDisabled(x.b, !!why[i]);
        x.note.textContent = why[i];
      });
    }
    function openMenu() {
      if (S.menu || !S.plus || S.plus.disabled) return;
      const box = el("div", "tmenu");
      box.setAttribute("role", "menu");
      box.setAttribute("aria-label", "new pane");
      const items = PLUS_KINDS.map(([k, word]) => {
        const b = button("tmi", null, null, () => { closeMenu(false); onPlus(k); });
        b.setAttribute("role", "menuitem");
        b.setAttribute("tabindex", "-1");
        const note = el("span", "tmn", "");
        b.append(el("span", null, word), note);
        return { b, note };
      });
      box.append(...items.map((x) => x.b));
      const wrap = S.plus.parentNode;
      wrap.append(box);
      S.menu = { wrap, box, items };
      S.plus.setAttribute("aria-expanded", "true");
      paintPlus();
      const first = items.find((x) => focusable(x.b));
      if (first) first.b.focus();
    }
    function closeMenu(back) {
      const m = S.menu;
      if (!m) return;
      S.menu = null;
      if (m.box.parentNode) m.box.parentNode.removeChild(m.box);
      if (!S.plus) return;
      S.plus.setAttribute("aria-expanded", "false");
      if (back && S.plus.focus) S.plus.focus();
    }
    /** A choice of the "+" menu: the next free Claude pane, or the shell (pane 0), gets a card (the layout grows), focus
     *  and a start (its number is taken at once, so a double click or a close in flight never hands it out twice). */
    function onPlus(kind) {
      if (plusLimit(kind, openNums())) return;
      const n = kind === "shell" ? 0 : freePane();
      if (n === null || S.open === null || !S.ready) return;   // before the list: a known pane would be mounted twice
      const p = buildPane(paneDef(n), S.open, S.gen);
      if (S.max !== null) S.max = null;          // the new pane is seen at once
      addPane(p);
      ensureAdapter().then((ad) => {
        if (!alive(p)) return;
        mount(p, ad);
        if (p.term) p.term.focus();
        p.busy = false;
        paint(p);
        doStart(p, false).then((ok) => { if (ok) attach(p); });
      });
    }
    async function onClose(p) {
      if (p.busy || !alive(p) || !p.bClose) return;
      const sh = p.def.kind === "shell";
      const lost = [["model", p.model], ["effort", p.effort]].filter((x) => x[1]);       // Close drops them
      const gone = lost.length ? " Its " + lost.map((x) => x[0] + " choice (" + x[1] + ")").join(" and ")
        + (lost.length > 1 ? " are" : " is") + " forgotten." : "";
      const text = sh ? "Close Terminal? Its shell and everything it runs are stopped."
        : "Close " + p.def.title + "? Its session is stopped and the layout shrinks." + gone;
      if (!(sh && p.state !== "running") && (!(await ask(text, "Close")) || !alive(p) || p.busy)) return;   // an ended shell: at once
      p.busy = true;
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      closeWs(p);
      paint(p);
      try {
        await api("POST", "/api/term/close", { repo: p.key, pane: p.def.pane });
      } catch (e) {
        if (!alive(p)) return;
        p.busy = false;
        setMsg(p, "Close failed: " + String(e && e.message || e));
        paint(p);
        if (p.state === "running") attach(p);
        return;
      }
      if (alive(p)) removePane(p);
    }
    /** The menu's model / effort: saved first (so "no" and a stopped pane keep it for the next start); a running pane
     *  is then offered a restart that continues its conversation (stop + start: the server resumes the same session). */
    async function onChoice(p, what) {
      const sel = what === "model" ? p.selModel : p.selEffort;
      const v = sel.value === "default" ? null : sel.value;
      const before = p[what];
      const n = ++p.choices;
      if (S.dlg && S.dlg.owner === p) S.dlg.done(false);    // an open restart question of this pane is outdated
      p[what] = v;
      const body = { repo: p.key, pane: p.def.pane, model: p.model, effort: p.effort };
      const post = () => api("POST", "/api/term/prefs", body);
      p.pending++;
      p.saving = p.saving.then(post, post);           // one at a time: the last choice is the one kept
      try {
        await p.saving;
      } catch (e) {
        if (!alive(p)) return;
        if (p[what] === v) { p[what] = before; sel.value = before || "default"; }
        setMsg(p, "Could not save the " + what + ": " + String(e && e.message || e));
        paintStarted(p);
        return;
      } finally { p.pending--; }
      if (!alive(p) || n !== p.choices) return;
      setMsg(p, "");
      paintStarted(p);
      const word = what === "model" ? "Model" : "Effort";
      if (p.state !== "running") { showHint(p, word + " saved: applies at the next start."); return; }
      const s = p.started;
      if (s && s.model === p.model && s.effort === p.effort) { showHint(p, word + " saved: " + p.def.title + " already runs with it."); return; }
      const kept = () => showHint(p, word + " saved: applies at the next start. To switch now, type in the pane:", "/" + what + " " + (v || "default"));
      if (p.busy) { kept(); return; }
      const parts = [];
      if (s ? s.model !== p.model : what === "model") parts.push(p.model || "the default model");
      if (s ? s.effort !== p.effort : what === "effort") parts.push(p.effort ? "effort " + p.effort : "the default effort");
      if (p.hint) p.hint.className = "thint hidden";
      const asked = p.startSeq;
      const answer = ask("Restart " + p.def.title + " with " + parts.join(" and ") + "? The conversation continues.", "Restart");
      S.dlg.owner = p;
      const ok = await answer;
      if (!alive(p) || n !== p.choices) return;
      if (p.state !== "running") { showHint(p, word + " saved: applies at the next start."); return; }   // it ended meanwhile
      if (!ok || p.busy) { kept(); return; }
      if (p.startSeq !== asked) return;              // started again meanwhile: it already has the choice
      if (!(await doStop(p)) || !alive(p) || p.busy) return;
      if (await doStart(p, false)) reattach(p);
    }
    function onCompact(p) {
      showHint(p, "Type in the pane when it waits for you:", "/compact");
      copyText("/compact", null);
    }
    function choice(cls, label, values, value, fn) {
      const s = el("select", cls);
      s.setAttribute("aria-label", label);
      for (const v of values) {
        const o = el("option", null, v);
        o.setAttribute("value", v);
        s.append(o);
      }
      s.value = value || "default";
      s.addEventListener("change", fn);
      return s;
    }
    function buildPane(def, key, gen) {
      const p = { def, key, gen, state: "stopped", exitCode: null, busy: true, checking: false, rules: null, ws: null, opened: false, retries: 0, seq: 0,
        timer: null, fitTimer: null, term: null, offData: null, ro: null, last: null, dead: false,
        model: null, effort: null, ctx: null, today: 0,
        started: undefined, startSeq: 0, choices: 0, pending: 0, saving: Promise.resolve() };
      p.card = el("div", "tcard");
      p.card.setAttribute("data-k", "pane" + def.pane);
      const hd = el("div", "tch");
      p.dot = el("span", "tdot s-stopped");
      p.dot.setAttribute("aria-hidden", "true");
      p.word = el("span", "tst", "");
      hd.append(p.dot, el("b", "tt", def.title), p.word, el("span", "sp"));
      p.bStart = def.kind === "eureka" ? null : button("tb", "Start", "start " + def.title, () => onStart(p));
      p.bStop = def.kind === "eureka" ? null : button("tb", "Stop", "stop " + def.title, () => onStop(p));
      if (def.kind === "claude") {
        p.selModel = choice("tsel", "model of " + def.title + " (applies at the next start)", MODELS, null, () => { onChoice(p, "model"); });
        p.selEffort = choice("tsel", "effort of " + def.title + " (applies at the next start)", EFFORTS, null, () => { onChoice(p, "effort"); });
        p.selModel.setAttribute("title", "model: applies at the next start");
        p.selEffort.setAttribute("title", "effort: applies at the next start");
        p.ctxEl = el("span", "tctx hidden");
        p.bCompact = button("tb", "Copy /compact", "copy /compact to type into " + def.title + " yourself", () => onCompact(p));
        p.bNew = button("tb", "New conversation", "new conversation in " + def.title, () => { onNew(p); });
        p.runEl = el("span", "trun hidden");
        p.rulesEl = el("span", "tctx amber hidden");   // after the meter: the meter stays the first .tctx
        p.bRules = button("tb", "Restart", "restart " + def.title + " with the current rules", () => { onRulesRestart(p); });
        p.waitEl = el("span", "twait hidden");                 // bRules is in the header only while the pane is stale
        hd.append(p.waitEl, p.runEl, p.selModel, p.selEffort, p.ctxEl, p.rulesEl, p.bCompact, p.bStart, p.bStop, p.bNew);
      } else if (def.kind === "eureka") {        // opened and closed by ccbridge: no Start / Stop / model / close
        p.bStart = p.bStop = p.bNew = null;
        p.ctxEl = el("span", "tctx hidden");
        p.rulesEl = el("span", "tctx amber hidden");   // after the meter: the meter stays the first .tctx
        p.waitEl = el("span", "twait hidden");
        hd.append(p.waitEl, p.ctxEl, p.rulesEl);
      } else {
        hd.append(p.bStart, p.bStop);
        p.bNew = null;
      }
      p.bMax = button("tb", "Maximize", null, () => onMax(p));
      hd.append(p.bMax);
      if (def.pane !== 1 && def.kind !== "eureka") {   // the extra panes close (1 always stays; Eureka: ccbridge)
        p.bClose = button("tx", "×", "close " + def.title, () => { onClose(p); });
        p.bClose.setAttribute("title", "Close " + def.title);
        hd.append(p.bClose);
      }
      p.msg = el("div", "tmsg hidden");
      p.msg.setAttribute("role", "status");
      p.hint = def.kind === "claude" ? el("div", "thint hidden") : null;
      p.body = el("div", "tbody");
      p.card.append(hd, p.msg, ...(p.hint ? [p.hint] : []), p.body);
      paint(p);
      paintMeter(p);
      return p;
    }
    /** A pane into S.panes and its card into the grid, both in pane order; the layout follows the count. */
    function addPane(p) {
      const after = S.panes.find((q) => q.def.pane > p.def.pane) || null;
      S.panes.splice(after ? S.panes.indexOf(after) : S.panes.length, 0, p);
      S.grid.insertBefore(p.card, after ? after.card : null);
      paintGrid();
    }
    function mount(p, ad) {
      if (ad) {
        try { p.term = ad.create(p.body, theme(), font()); } catch (e) { p.term = null; }
      }
      if (p.term) {
        p.offData = p.term.onData((data) => send(p, { type: "input", data: String(data) }));
        if (RO) { p.ro = new RO(() => scheduleFit(p)); p.ro.observe(p.body); }
      } else p.body.append(el("div", "tnone", NOT_INSTALLED));
    }
    function dispose(p) {
      p.dead = true;
      closeWs(p);
      clearTimers(p);
      if (p.ro) { try { p.ro.disconnect(); } catch (e) { /* gone */ } p.ro = null; }
      if (p.offData) { p.offData(); p.offData = null; }
      if (p.term) { try { p.term.dispose(); } catch (e) { /* gone */ } p.term = null; }
    }
    function removePane(p) {
      dispose(p);
      S.panes = S.panes.filter((q) => q !== p);
      if (p.card.parentNode) p.card.parentNode.removeChild(p.card);
      if (S.max === p.def.pane) S.max = null;
      paintGrid();
    }
    /** The server's entry onto a pane; `keep` / `keepRun`: the choice / start changed while it was read (its rules
     *  marker then is the old session's too). */
    function apply(p, s, keep, keepRun) {
      if (!keep) { p.model = s.model; p.effort = s.effort; }
      if (!keepRun) { p.started = s.started; p.rules = s.rules || null; }
      p.ctx = s.context_tokens;
      p.today = s.tokens_today;
      if (p.selModel) { p.selModel.value = p.model || "default"; p.selEffort.value = p.effort || "default"; }
      paintMeter(p);
      paintStarted(p);
      paintRules(p);
      paintWait(p);
    }
    /** The pane header's "waiting for you" marker (termwait, from the panes poll). */
    function paintWait(p) {
      if (!p.waitEl) return;
      const x = (S.waiting.get(S.open) || []).find((w) => w.pane === p.def.pane);
      const text = x ? "waiting for you: " + WAIT_KINDS[x.kind] : "";
      if (p.waitEl.textContent !== text) p.waitEl.textContent = text;
      p.waitEl.className = "twait" + (text ? "" : " hidden");
    }
    /** The panes poll's `waiting` (every repo's panes that wait for Ve): the list and the headers follow it
     *  (no request of its own; the tab title has its count from the board's own poll: runs.json). A server without it (older) leaves the markers as they are. */
    function gotWaiting(j) {
      if (!j || !Object.prototype.hasOwnProperty.call(j, "waiting")) return;
      const m = normalizeWaiting(j.waiting);
      if (waitSig(m) === waitSig(S.waiting)) return;
      S.waiting = m;
      if (S.shown) renderList();
      for (const p of S.panes) paintWait(p);
    }
    /** The rules marker: a stale pane (with its "Restart" button; the Eureka pane has none: ccbridge opens and closes
     *  it), else its last restart for 10 minutes. */
    function paintRules(p) {
      if (!p.rulesEl) return;
      const r = p.state === "running" ? p.rules : null;
      const recent = r && r.last && Date.now() / 1000 - r.last.at < 600 ? r.last : null;
      const text = !r ? "" : r.stale ? (r.auto ? "rules updated: restarts when idle"
        : p.bRules ? "rules updated: Restart to apply (keeps the conversation)" : "rules updated: restart to apply")
        : recent ? "restarted: rules updated" : "";
      const tip = !r ? "" : r.stale ? (r.auto ? "Its rules changed since it started; ccbridge restarts it once its turn has ended and nobody typed for a while" + (r.waiting ? " (now: " + r.waiting + ")" : "")
        : "Started before ccbridge recorded rule fingerprints: it never restarts by itself") + (p.bRules ? ". " + NOT_SLASH : "")
        : recent ? recent.reason + " (" + (recent.mode === "summary" ? "new conversation with a handoff summary" : "same conversation") + ")" : "";
      if (p.rulesEl.textContent !== text) p.rulesEl.textContent = text;
      p.rulesEl.className = "tctx amber" + (text ? "" : " hidden");
      p.rulesEl.setAttribute("title", tip);
      if (!p.bRules) return;
      const show = !!(r && r.stale);
      if (!show && S.dlg && S.dlg.rules && S.dlg.owner === p) S.dlg.done(false);   // its question is about a session that is gone
      if (show) {
        p.bRules.setAttribute("title", (!r.auto || r.busy === null ? "Stops the pane now, even in the middle of a turn (no signal from its hooks: ccbridge cannot see what it does)"
          : "Stops the pane (asks first when a turn runs or it waits for you)") + " and starts it again with the same conversation");
        if (!p.bRules.parentNode) p.rulesEl.parentNode.insertBefore(p.bRules, p.bCompact);
      } else if (p.bRules.parentNode) p.bRules.parentNode.removeChild(p.bRules);
    }
    /** Every POLL_MS while a repo is open: the context meters (and remembered choices) again. */
    function schedulePoll() {
      if (S.pollTimer !== null) env.clearTimeout(S.pollTimer);
      const gen = S.gen;
      if (doc.hidden) { S.pollTimer = null; return; }       // nothing runs while the page is hidden (onVisible)
      S.pollTimer = env.setTimeout(() => {
        S.pollTimer = null;
        if (gen !== S.gen || S.open === null || doc.hidden) return;
        const seen = new Map(S.panes.map((p) => [p, [p.choices, p.startSeq]]));
        api("GET", "/api/term/panes?repo=" + encodeURIComponent(S.open)).then((j) => {
          if (gen !== S.gen) return;
          reposVersion(j && j.repos_version);
          gotWaiting(j);
          const st = normalizePanes(j);
          syncEureka(st, gen);
          for (const p of S.panes) {
            if (p.def.kind === "shell") continue;
            const was = seen.get(p) || [];
            const s = paneState(st, p.def.pane);
            apply(p, s, p.pending > 0 || was[0] !== p.choices, was[1] !== p.startSeq);
            if (p.def.kind === "claude" && s.state === "running" && p.state !== "running" && !p.busy && p.term) {
              p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p); reattach(p);   // restarted by ccbridge
            }
          }
        }, (e) => { if (gen === S.gen && e && e.status === 404) loadRepos(); })   // the open repo went (renamed?)
          .then(() => { if (gen === S.gen) schedulePoll(); });
      }, POLL_MS);
    }
    /** The poll's `repos_version` (the server's fingerprint of the repo registry): the repo list again only when it
     *  changed, so a repo a pane created, renamed or deleted shows within one poll, with no request of its own. */
    function reposVersion(v) {
      if (!isStr(v) || !v) return;
      const was = S.reposVer;
      if (was !== null && was !== v && S.reposBusy) return;   // a read under way may be older: the next poll decides
      S.reposVer = v;
      if (was !== null && was !== v) loadRepos();
    }
    /** The page or the tab is back (visibilitychange / window focus): the repo list once and the poll again; hidden:
     *  the poll and the list's retry stop (nothing runs while hidden). */
    function onVisible() {
      if (doc.hidden) {
        if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
        if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
        return;
      }
      if (!S.shown || S.locked) return;
      loadRepos();
      if (S.open !== null && S.ready && S.pollTimer === null) schedulePoll();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", onVisible);
    if (win.addEventListener) win.addEventListener("focus", onVisible);
    /** The poll's pane list: the Eureka card appears when ccbridge opened pane 7 and goes when it was closed (the
     *  shell's card then shows again: paintGrid). */
    function syncEureka(st, gen) {
      const s = st.find((x) => x.pane === EUREKA_PANE);
      const p = paneBy(EUREKA_PANE);
      if (!s && p) { removePane(p); return; }
      if (!s || p) {
        if (!p || p.busy) return;
        if (s.state === "running" && p.state !== "running") {        // ccbridge started it again: a new socket
          p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p); reattach(p);
        } else if (s.state !== p.state && !p.ws) { p.state = s.state; p.exitCode = s.exit_code; paint(p); }
        return;
      }
      const q = buildPane(paneDef(EUREKA_PANE), S.open, gen);
      q.state = s.state;
      q.exitCode = s.exit_code;
      addPane(q);
      ensureAdapter().then((ad) => {
        if (!alive(q)) return;
        mount(q, ad);
        q.busy = false;
        paint(q);
        if (q.state === "running") attach(q);
      });
    }
    function closeRepo() {
      S.gen++;
      closeMenu(false);
      dropAsk();
      if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
      for (const p of S.panes) dispose(p);
      S.panes = [];
      S.grid = null;
      S.plus = null;
      S.open = null;
      S.max = null;
      S.ready = false;
    }
    function openRepo(repo) {
      closeRepo();
      const seen = renameSeenKey(repo);
      if (seen) { S.renameSeen.add(seen); renderList(); }   // Ve opened it: its failed rename's line goes
      const gen = S.gen;
      S.open = repo.key;
      const grid = el("div", "tgrid");
      S.grid = grid;
      S.plus = button("tplus", "+", "new pane", () => { if (S.menu) closeMenu(true); else openMenu(); });
      S.plus.setAttribute("aria-haspopup", "menu");
      S.plus.setAttribute("aria-expanded", "false");
      const plusBox = el("span", "tplusw");                   // the menu opens under "+", inside this box
      plusBox.append(S.plus);
      S.panes = [];
      addPane(buildPane(paneDef(1), repo.key, gen));
      const title = el("div", "ttitle");
      title.append(el("h1", null, repo.name), el("span", "pill", shortPath(repo.path)), el("span", "sp"), plusBox);
      main.replaceChildren(title, grid);
      paintGrid();
      const panesP = api("GET", "/api/term/panes?repo=" + encodeURIComponent(repo.key))
        .then((j) => { if (gen === S.gen) { reposVersion(j && j.repos_version); gotWaiting(j); } return normalizePanes(j); }, (e) => ({ error: e }));
      Promise.all([ensureAdapter(), panesP]).then(([ad, st]) => {
        if (gen !== S.gen) return;
        if (!st.error) {      // every shown Claude pane (2..3) the server still knows (running or exited) gets its card;
          // panes 4-6 (the 6-pane era) are neither shown nor started; the shell only while it runs
          if (st.some((s) => s.pane === 0 && s.state === "running")) addPane(buildPane(paneDef(0), repo.key, gen));
          for (const s of st) if (s.pane >= 2 && s.pane <= MAX_SHOWN && !paneBy(s.pane)) addPane(buildPane(paneDef(s.pane), repo.key, gen));
          if (st.some((s) => s.pane === EUREKA_PANE)) addPane(buildPane(paneDef(EUREKA_PANE), repo.key, gen));
          // never the shell nor the Eureka pane: only the 6-pane era's 4..6
          hiddenPanes(title, repo.key, gen, st.filter((s) => s.pane > MAX_SHOWN && s.pane <= MAX_CLAUDE && s.state === "running").map((s) => s.pane));
        }
        const panes = S.panes.slice();
        for (const p of panes) mount(p, ad);
        S.ready = true;
        paintGrid();
        if (st.error) {
          for (const p of panes) { p.busy = false; setMsg(p, "Could not read the panes: " + String(st.error.message || st.error)); paint(p); }
          return;
        }
        for (const p of panes) {
          const s = paneState(st, p.def.pane);
          p.state = s.state;
          p.exitCode = s.exit_code;
          p.busy = false;
          if (p.def.kind !== "shell") apply(p, s);
          paint(p);
          // pane 1 starts when it does not run; others (0, 2-3) only via "+" or their own Start
          const go = p.state === "running" ? Promise.resolve(true)
            : AUTOSTART.includes(p.def.pane) ? doStart(p, false) : Promise.resolve(false);
          go.then((ok) => { if (ok) attach(p); });
        }
        schedulePoll();
      });
    }
    /** Running panes above MAX_SHOWN (the 6-pane era, or started elsewhere) have no card (review R3 F8): they are
     *  stopped on load (AUTO_STOP_HIDDEN) and a one-line notice says so; a stop that fails leaves a Stop button. */
    function hiddenPanes(title, key, gen, panes) {
      if (!panes.length) return;
      const line = el("span", "thidden", "");
      const say = (t) => { line.textContent = t; };
      const stopAll = async () => {
        let failed = 0;
        for (const n of panes) {
          try { await api("POST", "/api/term/stop", { repo: key, pane: n }); } catch (e) { failed++; }
        }
        if (gen !== S.gen) return;
        if (!failed) { say(panes.length + " hidden pane" + (panes.length > 1 ? "s were" : " was") + " running (Claude Code " +
          panes.join(", ") + "): stopped"); return; }
        say(failed + " hidden pane" + (failed > 1 ? "s" : "") + " running: stop failed ");
        line.append(button("tb", "Stop", "stop the hidden panes", () => { stopAll(); }));
      };
      say(panes.length + " hidden pane" + (panes.length > 1 ? "s" : "") + " running (Claude Code " + panes.join(", ") + ") ");
      title.insertBefore(line, S.plus.parentNode);
      if (AUTO_STOP_HIDDEN) stopAll();
      else line.append(button("tb", "Stop", "stop the hidden panes", () => { stopAll(); }));
    }
    function placeholder(text) {
      closeRepo();
      main.replaceChildren(el("div", "tempty tbig", text));
    }
    function lockedView() {
      closeRepo();
      const box = el("div", "tempty tbig tlocked");
      const cmd = el("code", "tcmd", OPEN_CMD);
      const copy = button("tcopy", "Copy", "copy the command", () => copyText(OPEN_CMD, copy));
      const row = el("div", "tcmdrow");
      row.append(cmd, copy);
      box.append(el("p", null, LOCKED), row);
      if (S.loginErr) box.append(el("p", "tbad", S.loginErr));
      main.replaceChildren(box);
    }
    /** Make the right side match S.key once the repo list is known. */
    function sync() {
      if (!S.shown) return;
      if (S.locked) { if (!S.loginP) lockedView(); return; }
      if (S.repos === null) { if (S.open === null) placeholder(S.reposErr || "Loading…"); return; }
      const repo = S.key ? S.repos.find((r) => r.key === S.key) : null;
      if (repo) { S.at = { key: repo.key, path: repo.path }; S.gone = 0; if (S.open !== repo.key) openRepo(repo); return; }
      if (S.key) placeholder("Unknown repository: " + S.key);
      else placeholder(S.repos.length ? "Pick a repository on the left: a Claude Code session opens there (+ adds Claude Code or Terminal panes)." : "No repositories.");
    }

    /** The Terminal route shows `key` (null: none picked). Idempotent: the board calls it on every render. */
    function show(key) {
      key = validKey(key) ? key : null;
      const first = !S.shown;
      S.shown = true;
      if (!first && key === S.key) return;
      S.key = key;
      renderList();
      if (first) { loadRepos(); getToken().catch(() => {}); }   // a 401 here shows the locked note at once
      sync();
    }
    /** Leaving the Terminal route: every socket is closed (the panes keep running on the server). */
    function hide() {
      if (!S.shown) return;
      S.shown = false;
      S.key = null;
      if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
      closeRepo();
      main.replaceChildren();
    }
    function repoCount() { return S.repos ? S.repos.length : null; }
    if (env.loginSecret) login(env.loginSecret);
    return { host, show, hide, login, repoCount, plansChanged, state: S };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = Object.assign({ createTerm }, LOGIC);
    return;
  }
  window.ccbTerm = Object.assign({ createTerm }, LOGIC);
})();

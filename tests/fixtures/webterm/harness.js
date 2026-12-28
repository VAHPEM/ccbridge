// Drives board.js + term.js (which requires its term_*.js) under plain node for tests/test_web_terminal.py: the webboard harness's fake DOM /
// history / timers, plus a fake Contract A server (/api/term/*), the app's window (a pane's stream), a fake xterm.js (window.Terminal,
// window.FitAddon) and a fake ResizeObserver. Anything not implemented throws loudly.
"use strict";
const path = require("path");
const W = require(path.join(__dirname, "..", "webboard", "harness.js"));
const term = require(path.join(__dirname, "..", "..", "..", "ccbridge", "web", "term.js"));

// the board's CSS variables (dark), as getComputedStyle would give them (leading space as browsers do)
const VARS = { "--bg": " #0d1117", "--fg": " #e6edf3", "--ac": " #4493f8", "--tsel": " #4493f866", "--bd": " #30363d",
  "--bad": " #f85149", "--ok": " #3fb950", "--run": " #d29922", "--need": " #a371f7", "--tcyan": " #39c5cf",
  "--logfg": " #c9d1d9", "--mu": " #7d8590", "--needfg": " #d2a8ff", "--m": " ui-monospace, Menlo, monospace" };

/** The fake board server's Contract A side. repos: [{key, name, path}]; panes: key -> [{state, exit_code, ...}] by pane
 *  number (0..6; a missing / null entry = a forgotten pane, not listed; 0 and 1 exist at first, stopped; opts.shell: 0 runs). newRepo: the answer of
 *  /api/term/repos/new (null: 501 "termrepos missing"); it is added to the repo list.
 *  reposVersion: the panes poll's repos_version (termpoll); waiting: its `waiting` (termwait: key -> [{pane, kind, at}]); quiet / running: termidle's. login: the window has a login (opts.locked: not yet; every answer is 401). */
function makeTermServer(opts) {
  const ts = { log: [], down: false, repos: opts.repos, panes: {}, fail: {}, hold: false, waiters: [],
    reposVersion: "v1", planLabels: {}, waiting: {}, quiet: {}, running: {}, slots: undefined, names: undefined, login: !opts.locked, newRepo: opts.newRepo || null, del: opts.del || null };
  ts.release = () => { const w = ts.waiters; ts.waiters = []; ts.hold = false; ts.holdPanes = false; ts.holdRepos = false; for (const r of w) r(); };
  for (const r of ts.repos) ts.panes[r.key] = [0, 1].map((n) => ({ state: opts.shell && !n ? "running" : "stopped", exit_code: null }));
  Object.assign(ts.panes, opts.panes || {});
  const answer = (status, body) => ({ status, headers: { get: () => null }, text: async () => JSON.stringify(body) });
  ts.handle = async (p, o) => {
    const method = (o && o.method) || "GET";
    const headers = (o && o.headers) || {};
    const body = o && o.body ? JSON.parse(o.body) : null;
    ts.log.push({ method, path: p, headers, body });
    if (ts.down) throw new TypeError("Failed to fetch");
    const u = new URL("http://x" + p);
    if ((u.pathname === "/api/term/start" && ts.hold) || (u.pathname === "/api/term/panes" && ts.holdPanes)) {
      await new Promise((r) => ts.waiters.push(r));
    }
    if (u.pathname === "/api/term/repos") {
      const repos = ts.repos;                               // ts.holdRepos: the answer is late, its content is not
      if (ts.holdRepos) await new Promise((r) => ts.waiters.push(r));
      return answer(200, { repos });
    }
    if (!ts.login) return answer(401, { error: "locked" });
    if (u.pathname === "/api/term/panes") {
      if (ts.fail[u.pathname]) return answer(500, { error: ts.fail[u.pathname] });
      const key = u.searchParams.get("repo");
      if (!key && u.searchParams.get("markers")) return answer(200, { repos_version: ts.reposVersion, waiting: ts.waiting, quiet: ts.quiet, running: ts.running, slots: ts.slots, names: ts.names });
      if (!ts.panes[key]) return answer(404, { error: "unknown repo", repos_version: ts.reposVersion });
      const out = [];
      ts.panes[key].forEach((x, i) => {
        if (!x) return;
        const e = { pane: i, kind: i ? "claude" : "shell", state: x.state, exit_code: x.exit_code };
        if (i) Object.assign(e, { model: x.model || null, effort: x.effort || null,
          context_tokens: x.context_tokens === undefined ? null : x.context_tokens, tokens_today: x.tokens_today || 0 });
        if (i && x.state === "running" && x.started !== undefined) e.started = x.started;
        if (i && x.rules !== undefined) e.rules = x.rules;                 // termrestart.marker
        if (i && x.no_watch !== undefined) e.no_watch = x.no_watch;        // termwait.no_watch
        if (x.name !== undefined) e.name = x.name;                         // termpoll.pane_name
        if (x.plans !== undefined) e.plans = x.plans;
        out.push(e);
      });
      if (!out.some((e) => e.pane >= 1 && e.pane <= 6)) out.push({ pane: 1, kind: "claude", state: "stopped", exit_code: null, model: null, effort: null, context_tokens: null, tokens_today: 0 });   // termclose.listed
      const doc = { repo: key, panes: out, repos_version: ts.reposVersion, waiting: ts.waiting, quiet: ts.quiet, running: ts.running, slots: ts.slots, names: ts.names };
      if (ts.planLabels[key] !== undefined) doc.plan_labels = ts.planLabels[key];         // termpoll.plan_labels
      return answer(200, doc);
    }
    if (u.pathname === "/api/term/repos/new") {
      if (method !== "POST") return answer(405, { error: "method not allowed" });
      if (!ts.newRepo) return answer(501, { error: "termrepos missing" });
      if (ts.fail[u.pathname]) return answer(400, { error: ts.fail[u.pathname] });
      const r = ts.newRepo;
      if (!ts.repos.some((x) => x.key === r.key)) { ts.repos = ts.repos.concat([r]); ts.panes[r.key] = [0, 1].map(() => ({ state: "stopped", exit_code: null })); }
      return answer(200, r);
    }
    if (u.pathname === "/api/term/repos/delete") {           // opts.del: {dirty, refusal, fail (error text of the delete)}
      const r = ts.repos.find((x) => x.key === (body && body.repo));
      if (!r) return answer(404, { error: "unknown repo" });
      const dl = ts.del || {};
      if (body.confirm === undefined) return answer(200, { preview: true, name: r.name, path: r.path, dirty: dl.dirty === undefined ? false : dl.dirty, refusal: dl.refusal || null, history: dl.history });
      if (dl.fail) return answer(409, { error: dl.fail });
      if (body.confirm !== r.name) return answer(409, { error: "delete refused: type the folder's name" });
      ts.repos = ts.repos.filter((x) => x !== r);
      return answer(200, { name: r.name, path: r.path, trashed_to: "/Users/x/.Trash/" + r.name });
    }
    if (u.pathname === "/api/term/close" || u.pathname === "/api/term/prefs") {
      if (!body || !ts.panes[body.repo]) return answer(404, { error: "unknown repo" });
      if (ts.fail[u.pathname]) return answer(500, { error: ts.fail[u.pathname] });
      if (u.pathname.endsWith("close")) {
        if (!(body.pane >= 0 && body.pane <= 6)) return answer(400, { error: "pane cannot be closed" });
        if (body.pane && !ts.panes[body.repo].some((x, i) => x && i >= 1 && i <= 6 && i !== body.pane)) return answer(400, { error: "the last Claude pane" });
        ts.panes[body.repo][body.pane] = null;
        return answer(200, { pane: body.pane, state: "forgotten" });
      }
      const x = ts.panes[body.repo][body.pane] || (ts.panes[body.repo][body.pane] = { state: "stopped", exit_code: null });
      x.model = body.model; x.effort = body.effort;
      return answer(200, { pane: body.pane, model: body.model, effort: body.effort });
    }
    if (u.pathname === "/api/term/eureka") {                 // webterm_eureka: the page only restarts an open pane 7
      const x = body && ts.panes[body.repo] && ts.panes[body.repo][7];
      if (ts.hold) await new Promise((r) => ts.waiters.push(r));
      if (!x || body.op !== "restart") return answer(409, { error: "the Eureka pane is not open" });
      if (ts.fail[u.pathname]) return answer(409, { error: ts.fail[u.pathname] });
      x.state = "running";
      return answer(200, { pane: 7, state: "running" });
    }
    if (u.pathname === "/api/term/start" || u.pathname === "/api/term/stop") {
      if (!body || !ts.panes[body.repo]) return answer(404, { error: "unknown repo" });
      if (ts.fail[u.pathname]) return answer(500, { error: ts.fail[u.pathname] });
      const list = ts.panes[body.repo];
      const x = list[body.pane] || (list[body.pane] = { state: "stopped", exit_code: null });
      if (u.pathname.endsWith("start")) { if (x.state !== "running") { x.state = "running"; x.fresh = !!body.fresh;
        x.started = { model: x.model || null, effort: x.effort || null }; } }
      else x.state = "stopped";
      return answer(200, { pane: body.pane, state: x.state });
    }
    return answer(404, { error: "no such path" });
  };
  return ts;
}

/** The board's side of the panes' streams, as the app's window hands them on: every stream in WS.all; tests drive open / recv /
 *  bin / drop / refuse. `url` names the pane as the window's request does. */
function makeWS() {
  class FakeWS {
    constructor(url, tell) {
      this.url = url; this.tell = tell; this.readyState = 0; this.sent = []; this.closedByClient = false;
      FakeWS.all.push(this);
    }
    open() { this.readyState = 1; this.tell("o"); }
    recv(text) { this.tell("t", text); }                                          // a text frame
    bin(s) { this.tell("b", Buffer.from(s, "utf8").toString("base64")); }         // a binary frame
    end(code, reason) { this.readyState = 3; this.tell("c", { code, reason }); }
    drop() { this.end(1006, "connection lost"); }
    refuse() { this.end(4401, "locked"); }                                        // no live login
  }
  FakeWS.all = [];
  FakeWS.live = () => FakeWS.all.filter((w) => w.readyState !== 3);
  return FakeWS;
}

/** A fake of the window (`ccbShell`) that has the streams of `WS`; `deliver`: the page's `ccbTransport.deliver`. */
function shellOf(WS, deliver) {
  const open = new Map();
  const post = (text) => {
    const m = JSON.parse(text);
    if (m.op === "open") open.set(m.id, new WS("/api/term/ws?repo=" + encodeURIComponent(m.repo) + "&pane=" + m.pane, (kind, data) => deliver([[m.id, kind, data]])));
    const ws = open.get(m.id);
    if (m.op === "send") ws.sent.push(JSON.parse(m.data));
    if (m.op === "close" && ws.readyState !== 3) { ws.closedByClient = true; ws.readyState = 3; }
  };
  return { post };
}

/** The page's `openPane` (transport.js itself) over that window. */
function openPaneOf(WS) {
  const shell = shellOf(WS, (list) => t.deliver(list));
  const t = require("../../../ccbridge/web/transport.js").create({ shell, random: () => "page", atob, console });
  return t.openPane;
}

/** The vendored xterm.js itself, headless (never opened: no DOM), for tests that need its real screen. */
function realXterm() {
  const g = global, had = "window" in g;
  if (!had) g.window = g;
  try { const m = require(path.join(__dirname, "..", "..", "..", "ccbridge", "web", "vendor", "xterm", "xterm.js")); return m.Terminal || g.Terminal; }
  finally { if (!had) delete g.window; }
}

/** A fake xterm.js: window.Terminal and window.FitAddon (UMD globals), the documented calls only. `real` (boot's
 *  opts.realXterm): each fake also drives a real headless xterm (`screen()`: its visible rows), same size. */
function makeXterm(win, real) {
  const made = [];
  const RealT = real ? realXterm() : null;
  class Terminal {
    constructor(o) { this.o = o; this.options = { theme: o.theme }; this.cols = 80; this.rows = 24; this.out = []; this.resets = 0; this.data = []; this.disposed = false; this.resizes = []; made.push(this);
      this.real = RealT ? new RealT({ cols: 80, rows: 24, scrollback: 5000, allowProposedApi: true }) : null; }
    loadAddon(a) { a.t = this; }
    open(e) { this.keysBefore = (e.listeners.keydown || []).length; this.el = e; e._xterm = this; }
    write(b, done) { if (!(b instanceof Uint8Array)) throw new Error("write expects bytes"); this.out.push(Buffer.from(b).toString("utf8"));
      if (this.real) this.real.write(b, done); else if (done) done(); }
    resize(c, r) { this.cols = c; this.rows = r; this.resizes.push([c, r]); if (this.real) this.real.resize(c, r); }
    screen() { const b = this.real.buffer.active, out = []; for (let i = 0; i < this.rows; i++) { const l = b.getLine(b.viewportY + i); out.push(l ? l.translateToString(true, 0, this.real.cols) : ""); } return out; }
    onData(fn) { this.data.push(fn); return { dispose: () => { this.data = this.data.filter((f) => f !== fn); } }; }
    reset() { this.resets++; this.out = []; if (this.real) this.real.reset(); }
    focus() { this.focused = true; }
    scrollToBottom() { this.bottoms = (this.bottoms || 0) + 1; if (this.real) this.real.scrollToBottom(); }
    dispose() { this.disposed = true; }
    type(s) { for (const fn of this.data) fn(s); }
    text() { return this.out.join(""); }
  }
  class FitAddon { fit() { this.t.fits = (this.t.fits || 0) + 1; const s = this.t.el && this.t.el._size; if (s) { this.t.cols = s[0]; this.t.rows = s[1]; if (this.t.real) this.t.real.resize(s[0], s[1]); } }
    // el._size: what fits at the terminal's own font; a smaller font fits proportionally more (G-16 J fitGrid)
    proposeDimensions() { const s = this.t.el && this.t.el._size; if (!s) return undefined; const k = (this.t.o.fontSize || 13) / (this.t.options.fontSize || this.t.o.fontSize || 13);
      return { cols: Math.floor(s[0] * k), rows: Math.floor(s[1] * k) }; } }
  win.Terminal = Terminal;
  win.FitAddon = { FitAddon };
  return made;
}

function makeRO() {
  class FakeRO {
    constructor(fn) { this.fn = fn; this.els = []; this.off = false; FakeRO.all.push(this); }
    observe(e) { this.els.push(e); }
    disconnect() { this.off = true; this.els = []; }
    trigger() { if (!this.off) this.fn([]); }
  }
  FakeRO.all = [];
  return FakeRO;
}

const REPOS = [
  { key: "ccbridge", name: "ccbridge", path: "/Users/ve/ccbridge" },
  { key: "mast", name: "mast", path: "/Users/ve/work/mast" },
  { key: "labhand", name: "labhand", path: "/opt/labhand" },
];

/** The board app (board.js createApp) with term.js wired in; opts: hash, xterm (default true), repos, panes,
 *  shell (pane 0 runs in every repo: a shell left running), confirm (default true), noTerm (loadTerm rejects), logs (the Log tab's module), runs (runs.json's body), routes (more board API routes). */
async function boot(opts) {
  opts = opts || {};
  const doc = W.makeDoc();
  const win = W.makeWin(opts.hash === undefined ? "#/plans" : opts.hash);
  win.location.host = "app";
  Object.assign(win, opts.win || {});                      // opts.win: more of the browser (visualViewport, matchMedia)
  win.location.protocol = "ccbridge:";
  let ts = null, runs = opts.runs || W.fixture("runs.json");
  const srv = W.makeServer(Object.assign({ "/api/runs.json": { status: 200,
    get body() { return Object.assign({}, runs, { terminal_waiting: ts ? term.normalizeWaiting(ts.waiting).size : 0,
      terminal_quiet: ts ? Array.from(term.normalizeQuiet(ts.quiet).keys()).filter((k) => !term.normalizeWaiting(ts.waiting).has(k)).length : 0 }); },   // webruns
    set body(b) { runs = b; } },
    "/api/run/t1127-085000-plan-run-board.json": { status: 200, body: W.fixture("plan_graph.json") } }, opts.routes || {}));
  ts = makeTermServer({ shell: opts.shell, repos: opts.repos || REPOS, panes: opts.panes, locked: opts.locked, newRepo: opts.newRepo, del: opts.del });
  const fetch = (p, o) => (opts.accounts && p.startsWith("/api/term/accounts") ? opts.accounts(p, o) : p.startsWith("/api/term/") ? ts.handle(p, o) : srv.fetch(p, o));
  const timers = W.makeTimers();
  const WS = makeWS();
  const RO = makeRO();
  const xterms = opts.xterm === false ? [] : null;
  const assets = [];
  const confirms = [];
  const copied = [];
  let made = xterms;
  const loadAsset = async (url) => {
    assets.push(url);
    if (opts.xterm === false) throw new Error("404 " + url);
    if (url.endsWith("addon-fit.js") && !made) made = makeXterm(win, opts.realXterm);
  };
  const app = W.board.createApp({ document: doc, window: win, fetch, setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout, now: () => Date.UTC(2026, 10, 27, 12, 0, 0), logs: opts.logs,
    loadTerm: async () => { if (opts.noTerm) throw new Error("404 /web/term.js"); return term; },
    termEnv: { openPane: openPaneOf(WS), ResizeObserver: RO, loadAsset, clipboard: { writeText: (t) => { copied.push(t); } },
      confirm: (t) => { confirms.push(t); return opts.confirm === undefined ? true : opts.confirm; },
      getComputedStyle: () => ({ getPropertyValue: (n) => VARS[n] || "" }) } });
  app.start();
  await W.settle();
  const $ = (id) => doc.getElementById(id);
  const go = async (hash) => { win.location.hash = hash; win.fire("hashchange"); await W.settle(); };
  const page = () => $("page");
  /** The cards by pane number, the terminal (0) first; on the page it stands last (test_web_term_layout.py). */
  const cardNo = (c) => { const m = /\d+$/.exec(c.getAttribute("data-k") || ""); return m ? Number(m[0]) : 99; };
  // a repository kept alive stays in the page out of sight (term_keep.js): a person does not see it
  const seen = (e) => { for (; e; e = e.parentNode) if (e.hasClass && e.hasClass("away")) return false; return true; };
  const cards = () => page().byClass("tcard").filter(seen).sort((a, b) => cardNo(a) - cardNo(b));
  const btn = (card, label) => card.findAll((e) => e.tagName === "BUTTON" && e.textContent === label)[0];
  const xt = () => made || [];
  const liveX = () => xt().filter((x) => !x.disposed);
  /** A pane's newest terminal, socket and size observer (they are made pane 1 first, the shell last). */
  const inPane = (e, n) => { for (; e; e = e.parentNode) if (e.getAttribute && e.getAttribute("data-k") === "pane" + n) return true; return false; };
  const xOf = (n) => xt().filter((x) => inPane(x.el, n)).pop();
  const wsOf = (n) => WS.all.filter((w) => w.url.endsWith("&pane=" + n)).pop();
  /** Open every socket not yet opened. */
  const openAll = async () => { for (const w of WS.all) if (w.readyState === 0) w.open(); await W.settle(); };
  /** The split view: one entry per shown card [{c (card), k (data-k), title, cls, close (x button or undefined)}]. */
  const split = () => cards().map((c) => ({ c, k: c.getAttribute("data-k"), title: c.byClass("tt")[0].textContent, cls: c.className,
    close: c.byClass("tx")[0] }));
  const layout = () => { const g = page().byClass("tgrid").find(seen); return g ? g.className : null; };
  const plus = () => page().byClass("tplus")[0];
  const menuItems = () => page().byClass("tmi");
  /** "+" and its menu's item (default: Claude Code). */
  const add = (word) => {
    plus().click();
    const b = menuItems().find((x) => x.childNodes[0].textContent === (word || "Claude Code"));
    if (b) b.click();
  };
  const dialog = () => page().byClass("tconfirm")[0] || null;
  /** Answer the in-page confirm (true: its OK button). */
  const answerDialog = async (yes) => {
    const d = dialog();
    if (!d) throw new Error("no confirm on the page");
    d.findAll((e) => e.tagName === "BUTTON")[yes ? 0 : 1].click();
    await W.settle();
  };
  /** The board's dialog (plans / token details), on document.body outside #page; null when closed. */
  const dlg = () => doc.body.byClass("dlg")[0] || null;
  /** A Terminal repo row's plans button. */
  const plansBtn = (key) => page().findAll((e) => e.getAttribute("data-k") === "tplans:" + key)[0] || null;
  const key = async (k, extra) => { const ev = doc.dispatch("keydown", Object.assign({ key: k, target: doc.activeElement || doc.body }, extra || {})); await W.settle(); return ev; };
  return { dlg, plansBtn, key, app, doc, win, srv, ts, timers, WS, RO, assets, confirms, copied, $, go, page, cards, btn, xt, xOf, wsOf, liveX, openAll, split, layout, plus, menuItems, add, dialog, answerDialog,
    settle: W.settle };
}

module.exports = { W, makeTermServer, makeWS, shellOf, openPaneOf, makeXterm, makeRO, boot, term, board: W.board, makeDoc: W.makeDoc, settle: W.settle, VARS, REPOS };

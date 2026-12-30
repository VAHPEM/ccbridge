// A minimal fake DOM, fake server and fake timers for driving board.js's createApp under plain node
// (tests/test_web_board.py). Only what board.js uses is implemented; anything else throws loudly.
"use strict";
const fs = require("fs");
const path = require("path");

const IDS = ["crumb", "phead", "nav", "tools", "ctl", "filter", "banner", "page"];
const ATTR_OK = /^(class|id|role|title|href|type|value|target|rel|data-k|data-fixed|data-act|data-one|max|aria-label|aria-hidden|aria-expanded|aria-current|aria-selected|aria-haspopup|aria-modal|tabindex|disabled|placeholder|autocomplete|autocapitalize|spellcheck|enterkeyhint|aria-pressed|aria-checked|aria-controls|aria-activedescendant|viewBox|preserveAspectRatio|d)$/;

/** Like the browser's NodeList: indexable, length, forEach, iterable; no map / filter. */
class NodeList {
  constructor(a) { a.forEach((x, i) => { this[i] = x; }); this.length = a.length; }
  item(i) { return this[i] || null; }
  forEach(fn) { for (let i = 0; i < this.length; i++) fn(this[i], i, this); }
  *[Symbol.iterator]() { for (let i = 0; i < this.length; i++) yield this[i]; }
}

/** A text node (what textContent = "..." creates in a browser); every change counts in doc.mutations. */
/** Is the node in the document? Only those changes count in doc.mutations (building a detached tree is free). */
function connected(n) { while (n.parentNode) n = n.parentNode; return n === n.doc.body; }

class Text {
  constructor(v, doc) { this.nodeType = 3; this._v = String(v); this.doc = doc; this.parentNode = null; this.childNodes = []; }
  get nodeValue() { return this._v; }
  set nodeValue(v) { this._v = String(v); if (connected(this)) this.doc.mutations++; }
  get textContent() { return this._v; }
  hasClass() { return false; }
  getAttribute() { return null; }
  isEqualNode(o) { return o instanceof Text && this._v === o._v; }
}

class El {
  constructor(tag, doc) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.doc = doc; this.childNodes = []; this.parentNode = null;
    this.attrs = {}; this.listeners = {}; this.scrollTop = 0; this.scrollLeft = 0; this._value = ""; this._open = false;
    this.style = { setProperty(k, v) { this[k] = String(v); } };
  }
  _m() { if (connected(this)) this.doc.mutations++; }
  get value() {
    if (this.tagName !== "SELECT") return this._value;
    const opts = this.childNodes.filter((c) => c.tagName === "OPTION");          // a browser: only an existing option
    const hit = opts.find((o) => o.getAttribute("value") === this._value);
    return hit ? this._value : (opts[0] ? opts[0].getAttribute("value") : "");
  }
  set value(v) { this._value = String(v); this._m(); }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = String(v); this._m(); }
  get id() { return this.attrs.id || ""; }
  hasClass(c) { return this.className.split(/\s+/).includes(c); }
  setAttribute(k, v) {
    if (!ATTR_OK.test(k)) throw new Error("unexpected attribute " + k);
    this.attrs[k] = String(v);
    this._m();
  }
  removeAttribute(k) { if (Object.prototype.hasOwnProperty.call(this.attrs, k)) { delete this.attrs[k]; this._m(); } }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  getAttributeNames() { return Object.keys(this.attrs); }
  isEqualNode(o) {
    const a = Object.keys(this.attrs), css = (e) => JSON.stringify(e.style);
    return o instanceof El && this.tagName === o.tagName && a.length === Object.keys(o.attrs).length && a.every((k) => this.attrs[k] === o.attrs[k])
      && css(this) === css(o) && this.childNodes.length === o.childNodes.length && Array.from(this.childNodes).every((c, i) => c.isEqualNode(o.childNodes[i]));
  }
  get open() { return this._open; }
  set open(v) { const o = !!v; if (o !== this._open) { this._open = o; this.dispatch("toggle"); } }
  _adopt(n) {
    if (!(n instanceof El) && !(n instanceof Text)) throw new Error("insert of a non-node: " + typeof n);
    if (n.parentNode) n.parentNode.removeChild(n);
    n.parentNode = this;
  }
  append(...ns) { for (const n of ns) { this._adopt(n); this.childNodes.push(n); this._m(); } }
  insertBefore(n, ref) {
    if (ref !== null && ref.parentNode !== this) throw new Error("insertBefore: ref is not a child");
    this._adopt(n);
    const i = ref === null ? this.childNodes.length : this.childNodes.indexOf(ref);
    this.childNodes.splice(i, 0, n);
    this._m();
    return n;
  }
  removeChild(n) {
    const i = this.childNodes.indexOf(n);
    if (i < 0) throw new Error("removeChild: not a child");
    this.childNodes.splice(i, 1); n.parentNode = null; this._m();
    return n;
  }
  replaceChildren(...ns) { for (const c of this.childNodes) c.parentNode = null; this.childNodes = []; this._m(); this.append(...ns); }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(""); }
  set textContent(v) {
    for (const c of this.childNodes) c.parentNode = null;
    this.childNodes = []; this._m();
    if (String(v) !== "") this.append(new Text(v, this.doc));
  }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); }
  dispatch(t, ev) {
    ev = Object.assign({ target: this, button: 0, stopPropagation() {}, preventDefault() { this.defaultPrevented = true; } }, ev || {});
    for (const fn of this.listeners[t] || []) fn(ev);
    if (this.doc.listeners[t] && !ev.stopped) for (const fn of this.doc.listeners[t]) fn(ev);   // bubbles to document
    return ev;
  }
  click() { return this.dispatch("click"); }
  focus() { this.doc.activeElement = this; }
  contains(n) { for (; n; n = n.parentNode) if (n === this) return true; return false; }
  getBoundingClientRect() { return { left: 100, top: 0, width: 1000, height: 100 }; }
  blur() { if (this.doc.activeElement === this) this.doc.activeElement = null; }
  scrollIntoView() {
    let n = this; while (n.parentNode) n = n.parentNode;
    if (n !== this.doc.body) throw new Error("scrollIntoView on a detached element");
    this.doc.scrolled.push(this.attrs.id || this.attrs["data-k"] || this.tagName);
  }
  /** Elements only (text nodes are skipped), depth first. */
  *walk() { for (const c of this.childNodes) if (c instanceof El) { yield c; yield* c.walk(); } }
  querySelectorAll(sel) {
    if (!/^\.[\w-]+$/.test(sel)) throw new Error("unsupported selector " + sel);
    return new NodeList([...this.walk()].filter((e) => e.hasClass(sel.slice(1))));
  }
  findAll(pred) { return [...this.walk()].filter(pred); }
  byClass(c) { return this.findAll((e) => e.hasClass(c)); }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.doc.body; }
}

function makeDoc() {
  const doc = { title: "", hidden: false, listeners: {}, scrolled: [], activeElement: null, readyState: "complete", mutations: 0 };
  doc.body = new El("body", doc);
  doc.createElement = (t) => new El(t, doc);
  doc.createElementNS = (ns, t) => new El(t, doc);
  for (const id of IDS) {
    const e = new El(id === "filter" ? "input" : "div", doc);
    e.attrs.id = id;
    doc.body.append(e);
  }
  doc.getElementById = (id) => {
    for (const e of doc.body.walk()) if (e.attrs.id === id) return e;
    return null;
  };
  doc.captures = new Set();                                // the listeners that hear it before the target does (clicks.js)
  doc.addEventListener = (t, fn, o) => { (doc.listeners[t] = doc.listeners[t] || []).push(fn); if (o === true || (o && o.capture)) doc.captures.add(fn); };
  doc.removeEventListener = (t, fn) => { doc.listeners[t] = (doc.listeners[t] || []).filter((f) => f !== fn); };
  doc.dispatch = (t, ev) => {
    ev = Object.assign({ target: doc.body, stopPropagation() {}, preventDefault() { this.defaultPrevented = true; } }, ev || {});
    for (const fn of doc.listeners[t] || []) fn(ev);
    return ev;
  };
  return doc;
}

function makeWin(hash) {
  const win = { listeners: {}, pushes: [], replaces: [], scrollY: 0, scrolls: [] };
  win.scrollTo = (x, y) => { win.scrollY = y; win.scrolls.push(y); };
  win.location = { hash: hash || "", pathname: "/", search: "" };
  const setUrl = (url) => { const i = url.indexOf("#"); win.location.hash = i >= 0 ? url.slice(i) : ""; };
  win.history = {
    state: null, entries: [], index: -1,
    pushState(s, t, url) {
      const h = win.history; h.entries.splice(h.index + 1); h.entries.push({ state: s, url }); h.index++; h.state = s;
      win.pushes.push(url); setUrl(url);
    },
    replaceState(s, t, url) {
      const h = win.history; if (h.index < 0) { h.entries.push({ state: s, url }); h.index = 0; } else h.entries[h.index] = { state: s, url };
      h.state = s; win.replaces.push(url); setUrl(url);
    },
    /** history.back() / forward(): popstate with the entry's state, then hashchange (what Chrome does). */
    go(d) {
      const h = win.history; const i = h.index + d; if (i < 0 || i >= h.entries.length) return;
      h.index = i; const e = h.entries[i]; h.state = e.state; setUrl(e.url);
      for (const fn of win.listeners.popstate || []) fn({ state: e.state });
      for (const fn of win.listeners.hashchange || []) fn({});
    },
  };
  win.addEventListener = (t, fn) => { (win.listeners[t] = win.listeners[t] || []).push(fn); };
  win.fire = (t) => { for (const fn of win.listeners[t] || []) fn({}); };
  win.history.entries.push({ state: null, url: hash || "" }); win.history.index = 0;   // the first history entry
  return win;
}

/** routes: path -> {status, body (object or string), etag, headers (by their exact names)}; mutate freely between ticks. */
function makeServer(routes) {
  const srv = { routes, log: [], down: false, handlers: {} };
  srv.fetch = async (p, opts) => {
    const inm = opts && opts.headers ? opts.headers["If-None-Match"] : undefined;
    srv.log.push({ path: p, inm: inm || null, opts });
    if (srv.down) throw new TypeError("Failed to fetch");
    if (srv.handlers[p.split("?")[0]]) {                            // a route computed from the request (Terminal API)
      const h = await srv.handlers[p.split("?")[0]](opts || {}, p);
      return { status: h.status, headers: { get: () => null }, text: async () => JSON.stringify(h.body) };
    }
    const r = routes[p] || (p.split("?")[0] === DELTA ? delta(p, routes["/api/runs.json"]) : null) ||
      { status: 404, body: { error: "no graph.json yet" } };
    const body = typeof r.body === "string" ? r.body : JSON.stringify(r.body);
    const etag = r.etag || '"' + require("crypto").createHash("sha1").update(body).digest("hex") + '"';
    if (r.status === 200 && inm === etag) return { status: 304, headers: { get: () => etag }, text: async () => "" };
    return { status: r.status, headers: { get: (k) => (k.toLowerCase() === "etag" ? etag : (r.headers || {})[k] || null) }, text: async () => body };
  };
  /** /api/runs-delta.json made from the runs.json route, as ccbridge/webdelta.py answers it (a route of its own for the
   *  path wins). */
  const DELTA = "/api/runs-delta.json";
  const seen = new Map();                                           // version -> the document it names
  function delta(p, full) {
    if (!full) return null;
    if (full.status !== 200) return full;
    const text = typeof full.body === "string" ? full.body : JSON.stringify(full.body);
    const version = require("crypto").createHash("sha1").update(text).digest("hex");
    let doc;
    try { doc = JSON.parse(text); } catch (e) { return full; }
    seen.set(version, doc);
    const since = new URLSearchParams(p.split("?")[1] || "").get("since");
    const old = seen.get(since);
    let body = { version, doc };
    if (old && Array.isArray(old.runs) && Array.isArray(doc.runs)) {
      const j = JSON.stringify;
      const was = new Map(old.runs.map((r) => [r.id, j(r)]));
      const parts = {};
      for (const k of Object.keys(doc)) if (k !== "runs" && j(doc[k]) !== j(old[k])) parts[k] = doc[k];
      body = { version, since, runs: doc.runs.filter((r) => was.get(r.id) !== j(r)), parts,
        gone: Object.keys(old).filter((k) => !(k in doc)) };
      const order = doc.runs.map((r) => r.id);
      if (j(order) !== j(old.runs.map((r) => r.id))) body.order = order;
    }
    return { status: 200, body, etag: '"' + version + '"' };
  }
  return srv;
}

function makeTimers() {
  const t = { pending: new Map(), next: 1, cleared: 0 };
  t.setTimeout = (fn, delay) => {
    if (typeof fn !== "function") throw new Error("string setTimeout");
    const id = t.next++; t.pending.set(id, { fn, delay }); return id;
  };
  t.clearTimeout = (id) => { if (t.pending.delete(id)) t.cleared++; };
  t.delays = () => [...t.pending.values()].map((x) => x.delay);
  /** Run every pending timer once (as if their delay elapsed), then let the promises settle. */
  t.fire = async () => {
    const due = [...t.pending.entries()];
    t.pending.clear();
    for (const [, x] of due) x.fn();
    await settle();
  };
  return t;
}

async function settle() { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); }

const FIX = __dirname;
const fixture = (n) => JSON.parse(fs.readFileSync(path.join(FIX, n), "utf8"));
const board = require(path.join(FIX, "..", "..", "..", "ccbridge", "web", "board.js"));

/** A started app against the fixture server; returns everything a test needs. */
async function boot(opts) {
  opts = opts || {};
  const runs = fixture("runs.json");
  const routes = opts.routes || {
    "/api/runs.json": { status: 200, body: runs },
    "/api/run/t1127-085000-plan-run-board.json": { status: 200, body: fixture("plan_graph.json") },
    "/api/run/t1127-090533-ccbridge-run-board-page.json": { status: 200, body: fixture("task_graph.json") },
  };
  const doc = makeDoc();
  doc.hidden = !!opts.hidden;                          // opened in a background tab
  if (opts.home) { const f = new El("div", doc); f.attrs.id = "found"; doc.body.append(f); }   // the search list
  const win = makeWin(opts.hash === undefined ? "#/plans" : opts.hash);
  const srv = makeServer(routes);
  const timers = makeTimers();
  const NOW = Date.UTC(2026, 10, 27, 12, 0, 0);
  if (opts.setup) opts.setup(srv, runs);
  // `term`: a Terminal page that only keeps what the shell hands it; its "plans" opens the plans dialog (`plansDlg`)
  let termEnv = null;
  const loadTerm = opts.term ? async () => ({ createTerm: (env) => { termEnv = env; return { host: doc.createElement("div"), show() {}, hide() {} }; } })
    : opts.loadTerm;
  const app = board.createApp({ loadTerm, document: doc, window: win, fetch: srv.fetch, setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout, now: opts.now || (() => NOW), control: opts.control, home: opts.home, copy: opts.copy, accounts: opts.accounts, accountsApi: opts.accountsApi, loadPlans: opts.loadPlans, loadMachine: opts.loadMachine });
  app.start();
  await settle();
  const $ = (id) => doc.getElementById(id);
  /** Follow a link or type a hash: what the browser does on an anchor click (hashchange). */
  const go = async (hash) => { win.location.hash = hash; win.fire("hashchange"); await settle(); await timers.fire(); };
  const follow = async (a) => { if (!a) throw new Error("no such link"); await go(a.getAttribute("href")); };
  const links = (root) => (root || doc.body).findAll((e) => e.tagName === "A" && e.getAttribute("href"));
  const linkTo = (text, root) => links(root).find((a) => a.textContent.includes(text));
  /** The Terminal tab's plans dialog of repo `name`; `plan`: then that plan's row (its board). */
  const plansDlg = async (name, plan) => {
    await go("#/terminal"); await settle();
    termEnv.plans.open({ key: name, name });
    await settle();
    const dlg = () => doc.body.byClass("dlg")[0];
    if (plan) {
      dlg().byClass("dplan").find((b) => b.getAttribute("data-k") === "pl:" + plan).click();
      await settle(); await timers.fire();
    }
    return dlg;
  };
  return { plansDlg, board, app, doc, win, srv, timers, routes, runs, $, settle, fixture, go, follow, links, linkTo, NOW };
}

module.exports = { boot, board, fixture, makeDoc, makeWin, makeServer, makeTimers, settle, El, Text };

// The fake DOM of ../webboard/harness.js with what plans.js and finder.js use besides (focus, any attribute), a
// started Plans page (`page`) and a started finder (`finder`), for tests/test_web_plans_page.py and test_web_finder.py.
"use strict";
const path = require("path");
const H = require("../webboard/harness.js");
const WEB = path.join(__dirname, "..", "..", "..", "ccbridge", "web");
const P = H.El.prototype;
P.setAttribute = function (k, v) {
  if (/^on|^(style|srcdoc|formaction)$/i.test(k)) throw new Error("unsafe attribute " + k);
  const trace = k === "href" && /^https?:\/\/[\w.:-]+(\/[\w.-]+)*\/traces\/[0-9a-f]{32}$/.test(String(v));    // the one address outside the board
  if ((k === "href" || k === "src") && !trace && !/^#\//.test(String(v))) throw new Error("unsafe link " + v);
  this.attrs[k] = String(v);
};
P.remove = function () { if (this.parentNode) this.parentNode.removeChild(this); };
P.setSelectionRange = function () {};
P.closest = function (sel) { for (let n = this; n; n = n.parentNode) if (n.hasClass && n.hasClass(sel.slice(1))) return n; return null; };
P.querySelectorAll = function (sel) {
  const parts = sel.split(",").map((s) => s.trim());
  return this.findAll((e) => parts.some((s) => (s[0] === "." ? e.hasClass(s.slice(1)) : e.tagName === s.toUpperCase())));
};
for (const k of ["innerHTML", "outerHTML"]) Object.defineProperty(P, k, { set() { throw new Error(k); } });
P.insertAdjacentHTML = () => { throw new Error("insertAdjacentHTML"); };

function world(hash, routes, opts) {
  const doc = H.makeDoc(), win = H.makeWin(hash), srv = H.makeServer(routes), timers = H.makeTimers(), copied = [];
  doc.removeEventListener = (t, fn) => { doc.listeners[t] = (doc.listeners[t] || []).filter((f) => f !== fn); };
  win.removeEventListener = (t, fn) => { win.listeners[t] = (win.listeners[t] || []).filter((f) => f !== fn); };
  win.innerWidth = 1440;
  const env = Object.assign({ document: doc, window: win, fetch: srv.fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
    now: () => H.NOW || Date.UTC(2026, 10, 27, 12, 0, 0), copy: async (t) => { copied.push(t); }, repoDialog: null }, opts || {});
  const all = (f) => doc.body.findAll(f);
  const byKey = (k) => all((e) => e.getAttribute("data-k") === k)[0];
  const text = (root) => (root || doc.body).textContent;
  /** The text of the panel with this aria-label ("" when it is not there). */
  const panel = (name) => { const e = all((x) => x.getAttribute("aria-label") === name)[0]; return e ? e.textContent : ""; };
  return { doc, win, srv, timers, env, copied, all, byKey, text, panel, settle: H.settle };
}
async function page(hash, routes, opts) {
  const w = world(hash, routes, opts), host = w.doc.createElement("div");
  w.doc.body.append(host);
  w.host = host;
  w.page = require(path.join(WEB, "plans.js")).create(w.env);
  w.page.mount(host);
  await w.settle();
  /** A click as the browser and the shell do it: the control's own, then the window's. */
  w.press = async (e) => { if (!e) throw new Error("nothing to press"); e.click(); w.win.fire("click"); await w.settle(); };
  w.go = async (h) => { w.win.location.hash = h; w.win.fire("hashchange"); await w.settle(); await w.timers.fire(); };
  return w;
}
function finder(routes, opts) {
  const w = world("#/", routes, opts);
  w.finder = require(path.join(WEB, "finder.js")).create(w.env);
  w.doc.addEventListener("keydown", w.finder.onKey);
  w.input = () => w.all((e) => e.getAttribute("role") === "combobox")[0];
  w.rows = () => w.all((e) => e.getAttribute("role") === "option");
  w.type = (t) => { w.input().value = t; w.input().dispatch("input"); };
  w.key = (key, more) => (w.input() || w.doc.body).dispatch("keydown", Object.assign({ key, stopPropagation() { this.stopped = true; } }, more));
  w.chosen = () => { const r = w.rows().filter((e) => e.getAttribute("aria-selected") === "true"); return r.length === 1 ? r[0].getAttribute("href") : r.length; };
  return w;
}
module.exports = { page, finder, world, H };

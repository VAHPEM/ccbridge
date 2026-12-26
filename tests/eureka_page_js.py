# -*- coding: utf-8 -*-
"""Shared JS of test_web_eureka_page.py and test_web_eureka_panes.py: ccbridge/web/eureka.js mounted alone (no board, no shell) on
the web harness's fake DOM, with the Terminal harness's fake WebSocket / xterm and fake answers of its endpoints."""
import json
import os

_WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ccbridge", "web")
PJS = """
  const P = require(%s), L = require(%s), W = H.W;
  const row = (o) => Object.assign({repo: "mast", pid: 7, owner: null, label: "shared", state: "running", waiting: null, launched: 1765447200, turn: null, reqs: [], current: null}, o);
  const q = (id, state, question) => ({id, state, question: question || "q " + id});
  const ROWS = {
    shared: row({reqs: [q("REQ-1", "working", "is B faster than A?")], current: "REQ-1", turn: 1765447500}),
    p2: row({pid: "e:mast/p2", owner: "mast/p2", label: "pane 2", reqs: [q("REQ-2", "submitted"), q("REQ-3", "input_required")], current: "REQ-3"}),
    bob: row({pid: "e:app:bob", owner: "app:bob", label: "app: bob", state: "exited"}),
    carol: row({pid: "e:app:carol", owner: "app:carol", label: "app: carol", state: "waiting", waiting: "memory low", launched: null, reqs: [q("REQ-4", "submitted")]}),
  };
  const req = (n, o, d) => Object.assign({id: "REQ-" + n, repo: "/w/mast", project: "mast", kind: "experiment", question: "question " + n, title: "title " + n, state: "working", verdict: null,
    created: "2026-12-24T10:00:00Z", updated: "2026-12-24T12:00:00Z", budget: {sessions: 6, usd: 20}, usage: {sessions: 2, usd: 7.4}, waiting_tasks: [], ack: null, needs_ack: false, sleep: null, plan: null,
    detail: Object.assign({question: "question " + n, decision: "decision " + n, default: null, rule: null, analysis: null, answered_by: null, result: null, judgment: null, override: null, ask: null, users: [], evidence: [], seen: []}, d)}, o);
  const RULE = {locked_at: "2026-12-24T11:05:00Z", method: "stats", metric: "tokens_per_task", direction: "lower", min_effect: "10%%", guardrails: [{metric: "finished", direction: "higher", max_regression: 0}],
    arms: ["old", "new"], baseline: "old", confidence: 0.95, looks: [8, 16], max_runs: 16, hypotheses: [{text: "h1", kept: true, why: "because"}]};
  const ANALYSIS = {arms: [{name: "old", n: 8, mean: 10, lo: null, hi: null}, {name: "new", n: 8, mean: 7, lo: 6, hi: 8}], limit: 9, runs: 8, final: false, suggested: null, reasons: ["new is lower"]};
  async function boot(rows, ask, o) {
    o = o || {};
    const doc = H.makeDoc(), win = W.makeWin(o.hash || "#/eureka"), timers = W.makeTimers(), WS = H.makeWS();
    doc.off = []; doc.removeEventListener = (k) => { doc.off.push(k); }; win.removeEventListener = (k) => { doc.off.push(k); };
    win.location.host = "127.0.0.1:1"; win.location.protocol = "http:";
    if (o.vv) win.visualViewport = o.vv;
    const t = {doc, win, timers, WS, rows, v: "1", ask: ask || {reqs: [], ideas: []}, etag: '"a"', log: [], locked: !!o.locked, close: "forgotten", fail: null, askStatus: 200, settle: H.settle};
    let made = null;
    const fetch = async (p, opt) => {
      const u = new URL("http://x" + p), h = (opt && opt.headers) || {}, body = opt && opt.body ? JSON.parse(opt.body) : null;
      t.log.push({method: (opt && opt.method) || "GET", path: p, token: h["X-CCB-Token"] || null, body, inm: h["If-None-Match"] || null});
      const answer = (status, b) => ({status, headers: {get: (n) => (n.toLowerCase() === "etag" ? t.etag : null)}, text: async () => JSON.stringify(b)});
      if (u.pathname === "/api/eureka.json") return h["If-None-Match"] === t.etag ? answer(304, null) : answer(t.askStatus, t.ask);
      if (t.locked) return answer(401, Object.assign({error: "locked"}, o.open ? {open: o.open} : {}));
      if (u.pathname === "/api/term/token") return answer(200, {token: H.TOKEN});
      if (h["X-CCB-Token"] !== H.TOKEN) return answer(403, {error: "bad token"});
      if (u.pathname === "/api/term/repos") return answer(200, {repos: [{key: "mast", name: "mast", path: "/w/mast"}, {key: "ccb", name: "ccb", path: "/w/ccb"}]});
      if (u.pathname === "/api/term/eurekas") return answer(200, {max: 6, memory: {ok: true, why: ""}, v: t.v, eurekas: t.rows});
      if (u.pathname === "/api/term/eureka") return t.fail ? answer(409, {error: t.fail}) : answer(200, {pane: 7, state: body.op === "close" ? t.close : "running"});
      return answer(404, {error: "no"});
    };
    t.host = doc.createElement("div"); doc.body.append(t.host);
    t.page = P.create({document: doc, window: win, fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout, loadTerm: async () => { if (o.noTerm) throw new Error("404"); return L; },
      termEnv: {openPane: H.openPaneOf(WS, win), ResizeObserver: H.makeRO(), getComputedStyle: () => ({getPropertyValue: (n) => H.VARS[n] || ""}), loadAsset: async (url) => { if (url.endsWith("addon-fit.js") && !made) made = H.makeXterm(win, o.realXterm); }}});
    t.by = (c) => t.host.byClass(c);
    t.liveX = () => (made || []).filter((x) => !x.disposed);
    t.card = (label) => t.by("tcard").find((c) => txt(c.byClass("tt")[0]) === label);
    t.btn = (e, label) => e.findAll((x) => x.tagName === "BUTTON" && x.textContent === label)[0];
    t.posts = () => t.log.filter((l) => l.method === "POST").map((l) => [l.path, l.body, l.token === H.TOKEN]);
    t.openAll = async () => { for (const w of WS.all) if (w.readyState === 0) w.open(); await H.settle(); };
    t.answer = async (yes) => { t.by("tconfirm")[0].findAll((e) => e.tagName === "BUTTON")[yes ? 0 : 1].click(); await H.settle(); };
    t.page.mount(t.host); await H.settle(); await t.openAll();
    return t;
  }
""" % (json.dumps(os.path.join(_WEB, "eureka.js")), json.dumps(os.path.join(_WEB, "term_base.js")))

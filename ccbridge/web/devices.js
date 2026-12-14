/* ccbridge board header: the Devices panel (G-16 D). A phone that logs in over Tailscale Serve waits as `pending` until
   Ve approves it here, on the Mac's own board (index.html's #dev, on the tabs' line before Stop all). Shown ONLY when the
   page is opened on the loopback board (location.hostname 127.0.0.1 / localhost / [::1]; the API refuses remote
   requests anyway). A badge "N device(s) waiting" shows while any device is pending; clicking it (or "Devices") opens
   the list: pending first, pairing code, state, first seen, user agent, Tailscale login, Approve / Revoke. Revoke asks
   for a second click on the same button ("Click again to revoke") within 5 s; no alert / confirm / prompt.
   GET /api/term/devices is read on the board's own poll (board_core's tick calls `tick`, at most once per DEVICES_MS,
   nothing while the page is hidden): no timer of its own but the 5 s revoke window. POSTs {"op","code"} go through
   board_repo_dialog.js's makeApi (login cookie + X-CCB-Token). Every server text goes in with textContent. Under node
   (`module` defined) the logic is exported for tests/test_web_devices.py; in the page it is window.ccbDevices. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const RD = node ? require("./board_repo_dialog.js") : window.ccbRepoDialog;
  const URL = "/api/term/devices";
  const DEVICES_MS = 5000;                 // at most one read per 5 s
  const ARM_MS = 5000;                     // the second click of Revoke must come within this
  const MAX = 50;
  const isStr = (v) => typeof v === "string";
  const cut = (v, n) => (isStr(v) ? v.slice(0, n) : "");
  const two = (n) => (n < 10 ? "0" : "") + n;
  const LOOPBACK = ["127.0.0.1", "localhost", "[::1]", "::1"];

  const isLoopback = (hostname) => isStr(hostname) && LOOPBACK.includes(hostname.toLowerCase());
  /** GET answer -> [{code, state, first_seen, ua, ts_user}], pending first (then by first_seen). */
  function normalize(j) {
    const list = j && Array.isArray(j.devices) ? j.devices : [];
    const out = list.filter((d) => d && typeof d === "object" && isStr(d.code) && d.code).slice(0, MAX).map((d) => ({
      code: cut(d.code, 20), state: d.state === "approved" ? "approved" : "pending",
      first_seen: typeof d.first_seen === "number" ? d.first_seen : null, ua: cut(d.ua, 200), ts_user: cut(d.ts_user, 200)}));
    const rank = (d) => (d.state === "pending" ? 0 : 1);
    return out.sort((a, b) => rank(a) - rank(b) || (a.first_seen || 0) - (b.first_seen || 0));
  }
  /** Epoch seconds -> "11 Dec 08:30" ("" when unknown). */
  function when(sec) {
    if (typeof sec !== "number" || !isFinite(sec)) return "";
    const d = new Date(sec * 1000);
    return d.getDate() + " " + ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.getMonth()] +
      " " + two(d.getHours()) + ":" + two(d.getMinutes());
  }
  const waitingText = (n) => n + (n === 1 ? " device waiting" : " devices waiting");
  const pendingCount = (list) => list.filter((d) => d.state === "pending").length;

  /** env: document, fetch, host (#dev; null: nothing shown), hostname (location.hostname), now() (ms),
   *  setTimeout / clearTimeout, api (tests; default RD.makeApi(fetch)). */
  function createDevices(env) {
    const doc = env.document;
    const host = env.host || null;
    const enabled = !!host && isLoopback(env.hostname);
    const api = env.api || (enabled ? RD.makeApi(env.fetch) : null);
    const now = () => (env.now ? env.now() : Date.now());
    const S = { list: [], err: "", busy: false, at: -Infinity, open: false, armed: null, timer: null, msg: "" };
    const el = (tag, cls, text) => {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    };
    const button = (cls, text, fn) => {
      const b = el("button", cls, text);
      b.setAttribute("type", "button");
      b.addEventListener("click", (ev) => { if (ev && ev.stopPropagation) ev.stopPropagation(); if (!b.disabled) fn(b); });
      return b;
    };
    const errOf = (e) => (e && e.status === 401 ? "locked" : String(e && e.message || e).slice(0, 200));
    function disarm() {
      if (S.timer !== null && env.clearTimeout) env.clearTimeout(S.timer);
      S.timer = null;
      S.armed = null;
    }
    function row(d) {
      const li = el("li", "devrow" + (d.state === "pending" ? " devpend" : ""));
      const head = el("div", "devhead");
      head.append(el("b", "devcode", d.code), el("span", "devstate", d.state));
      const seen = when(d.first_seen);
      const meta = [seen && "first seen " + seen, d.ua, d.ts_user && "Tailscale: " + d.ts_user].filter(Boolean).join(" · ");
      const acts = el("span", "devacts");
      if (d.state === "pending") acts.append(button("ctlb devok", "Approve", () => act("approve", d.code)));
      const armed = S.armed === d.code;
      acts.append(button("ctlb devrev", armed ? "Click again to revoke" : "Revoke", () => {
        if (S.armed === d.code) { disarm(); act("revoke", d.code); return; }
        disarm();
        S.armed = d.code;
        if (env.setTimeout) S.timer = env.setTimeout(() => { S.timer = null; S.armed = null; paint(); }, ARM_MS);
        paint();
      }));
      head.append(acts);
      li.append(head);
      if (meta) li.append(el("div", "devmeta", meta));
      return li;
    }
    function paint() {
      if (!enabled) { if (host) host.replaceChildren(); return; }
      const n = pendingCount(S.list);
      if (!S.list.length && !S.open) { host.className = "dev"; host.replaceChildren(); return; }
      host.className = n ? "dev devwait" : "dev";
      const toggle = button("ctlb devtoggle", n ? waitingText(n) : "Devices (" + S.list.length + ")", () => { S.open = !S.open; paint(); });
      toggle.setAttribute("aria-expanded", S.open ? "true" : "false");
      const kids = [toggle];
      if (S.open) {
        const panel = el("div", "devpanel");
        panel.append(el("div", "devtitle", "Devices (phones that logged in over Tailscale)"));
        if (S.err) panel.append(el("p", "ctlerr", S.err === "locked" ? "the Terminal login is needed (" + RD.OPEN_CMD + ")" : "not read: " + S.err));
        if (S.msg) panel.append(el("p", "ctlerr", S.msg));
        const ul = el("ul", "devlist");
        for (const d of S.list) ul.append(row(d));
        if (!S.list.length) ul.append(el("li", "devmeta", "No devices."));
        panel.append(ul);
        kids.push(panel);
      }
      host.replaceChildren(...kids);
    }
    /** One list read, from the board's poll; `force`: now (after an action). */
    function tick(force) {
      if (!enabled || doc.hidden || (S.busy && !force)) return Promise.resolve();
      const t = now();
      if (!force && t - S.at < DEVICES_MS) return Promise.resolve();
      S.busy = true;
      S.at = t;
      const seq = S.seq = (S.seq || 0) + 1;
      return api("GET", URL).then((j) => { if (seq === S.seq) { S.list = normalize(j); S.err = ""; } },
        (e) => { if (seq === S.seq) { S.err = errOf(e); if (S.err === "locked") S.list = []; } })
        .then(() => { if (seq === S.seq) { S.busy = false; paint(); } });
    }
    async function act(op, code) {
      S.msg = "";
      try { await api("POST", URL, { op, code }); } catch (e) { S.msg = (op === "approve" ? "Approve" : "Revoke") + " failed: " + errOf(e); }
      S.at = -Infinity;
      await tick(true);
    }
    paint();
    return { tick, paint, state: S, host, enabled };
  }

  const mod = { createDevices, normalize, isLoopback, when, waitingText, DEVICES_MS, ARM_MS, URL };
  if (node) module.exports = mod; else window.ccbDevices = mod;
})();

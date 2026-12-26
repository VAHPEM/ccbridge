/* ccbridge Terminal tab, the view's state `S`, element builders, the persistent skeleton (repo column, main area), login /
   token / API calls (same origin, /api/term/ only), the xterm adapter loaded once, the theme.
   The token lives in memory only: never in a URL (a pane's stream is let in by the login),
   browser storage or a log. The login secret is POSTed once to /api/term/login, whose answer sets an HttpOnly cookie,
   then forgotten. Any 401 {"error": "locked"} puts the tab in its locked state.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { isStr, SECRET_RE, OPEN_CMD, TOKEN_RE, makeAdapter, VENDOR_CSS, VENDOR_JS, themeFrom, str } = L;
  const OPEN_RE = /^[^\x00-\x1f\x7f-\x9f]{1,400} term open$/;   // no control characters; non-ASCII paths pass (shown as text)
  /** A 401 body's text -> its "open" command (the path of the ccbridge serving this board, home as ~), or null. */
  function openCmdOf(text) {
    try { const j = JSON.parse(text); return j && typeof j.open === "string" && OPEN_RE.test(j.open) ? j.open : null; }
    catch (e) { return null; }
  }

  L.parts.push(function (A) {
    const { env } = A;

    const doc = env.document;
    const win = env.window || {};
    const openPane = env.openPane;                  // a pane's stream (transport.js)
    const RO = env.ResizeObserver || win.ResizeObserver || null;
    const S = { made: {}, repos: null, reposErr: "", reposBusy: false, reposTimer: null, q: "", key: null, open: null, shown: false,
      gen: 0, token: null, tokenP: null, panes: [], max: null, adapterP: null, adapter: undefined,
      locked: false, loginP: null, loginErr: "", grid: null, plus: null, menu: null, dlg: null,
      pollTimer: null, pollGen: null, newBusy: false, newErr: "", ready: false, renameSeen: new Set(), reposVer: null, at: null, gone: 0,
      waiting: new Map(), quiet: new Map(), running: new Map(), marksBusy: false, want: null, wantSeen: null,
      listOpen: false, listFor: null, slots: new Map(), names: new Map(), marksSig: "", solo: null, strip: null, count: null, machBusy: false, machGone: false, machDoc: null, machAt: 0, machOff: null, machSig: "",
      listed: [], paneSeq: 0, readErr: "", retry: null, note: null };   // listed: the Claude panes the server has (poll)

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
    const bNewRepo = button("tb tnew", "+ New", "new repository", () => { A.onNewRepo(); });
    bNewRepo.setAttribute("title", "Create a new repository (new-repository) and open it");
    thd.append(el("span", null, "Repositories"), el("span", "sp"), bNewRepo);
    // a phone with a repo open (mobile.css): the column folds to this line, the open repo and a disclosure for the list
    const pick = el("div", "tpick");
    const pickName = el("span", "tpn");
    const pickBtn = button("tb tpickb", "", "all repositories", () => { S.listOpen = !S.listOpen; paintSide(); });
    pickBtn.setAttribute("aria-expanded", "false");
    pick.append(pickName, pickBtn);
    const key = el("div", "tkey");                     // what the rows' marks mean
    for (const [c, w] of [["working", "working"], ["need", "needs you"], ["idle", "idle"], ["stopped", "stopped"], ["", "free"]]) {
      const item = el("span");
      const mark = el("i", "tsl" + (c ? " s-" + c : ""));
      mark.setAttribute("aria-hidden", "true");
      item.append(mark, el("span", null, w));
      key.append(item);
    }
    key.append(el("div", null, "Five Claude Code slots, then one terminal."));
    side.append(pick, thd, filt, list, key);
    /** The column's state classes: `tpicked` (a repo open: folded on a phone), `tlistopen` (unfolded). */
    function paintSide() {
      const r = S.key && S.repos ? S.repos.find((x) => x.key === S.key) : null;
      side.className = "tside" + (S.key ? " tpicked" : "") + (S.key && S.listOpen ? " tlistopen" : "");
      pickName.textContent = r ? r.name : S.key || "";
      pickBtn.textContent = S.listOpen ? "Hide list \u25b4" : "All repos \u25be";
      pickBtn.setAttribute("aria-expanded", S.listOpen ? "true" : "false");
    }
    const main = el("section", "tmain");
    const mach = el("div", "tmach hidden");          // the machine's figures (term_top.js), beside the title
    mach.setAttribute("role", "group");
    mach.setAttribute("aria-label", "this machine");
    host.append(side, main, mach);
    filt.addEventListener("input", () => { S.q = String(filt.value).slice(0, 200); A.renderList(); });

    // ---- server calls (same origin, /api/term/ only)
    function lockedErr() { const e = new Error("locked"); e.status = 401; return e; }
    /** A 401 from the server: no (valid) cookie. Panes give way to the locked note. */
    function setLocked(res) {
      S.token = null;
      if (res) {                                    // the 401 names the command that works in a fresh shell
        res.text().then((t) => {
          const c = openCmdOf(t);
          if (c && c !== S.openCmd) {
            S.openCmd = c;
            if (S.shown && S.locked) A.sync();
            if (S.locked) A.onOpenCmd();   // a second view draws its own locked note
          }
        }).catch(() => {});
      }
      if (S.locked) return;
      S.locked = true;
      if (S.shown) { A.closeRepo(); A.sync(); }
    }
    /** The secret from the URL fragment -> POST /api/term/login (the answer sets the cookie); then unlocked. */
    function login(secret) {
      if (!isStr(secret) || !SECRET_RE.test(secret)) {
        S.loginErr = "The link's secret is malformed: run " + (S.openCmd || OPEN_CMD) + " again.";
        if (S.shown && S.locked) A.sync();
        return Promise.resolve(false);
      }
      const p = env.fetch("/api/term/login", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ secret }), cache: "no-store", credentials: "same-origin", redirect: "error" })
        .then((res) => {
          if (res.status !== 200) throw new Error("HTTP " + res.status);
          S.loginErr = "";
          S.token = null;
          if (S.locked) { S.locked = false; A.closeRepo(); }
          return true;
        })
        .catch((e) => {
          S.loginErr = "The link's secret was refused (" + String(e && e.message || e).slice(0, 80) + "): it may be " +
            "an old one; run " + (S.openCmd || OPEN_CMD) + " again.";
          return false;
        })
        .then((ok) => { if (S.loginP === p) S.loginP = null; if (S.shown) A.sync(); return ok; });
      S.loginP = p;
      return p;
    }
    function getToken() {
      if (S.token) return Promise.resolve(S.token);
      if (S.loginP) return S.loginP.then(() => getToken());   // a login in flight: its cookie first
      if (!S.tokenP) {
        S.tokenP = env.fetch("/api/term/token", { cache: "no-store", credentials: "same-origin", redirect: "error" })
          .then(async (res) => {
            if (res.status === 401) { setLocked(res); throw lockedErr(); }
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
      if (res.status === 401) { setLocked(res); throw lockedErr(); }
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
    // ---- shared by the parts after this one: pane lookups, the clipboard
    function alive(p) { return !p.dead && p.gen === S.gen; }
    function claudePanes() { return S.panes.filter((p) => p.def.kind === "claude"); }
    function paneBy(n) { return S.panes.find((p) => p.def.pane === n) || null; }
    /** Copy a text to the clipboard (never typed into a pane); the button says "Copied" once it worked. */
    function copyText(text, btn) {
      const cb = env.clipboard || (win.navigator && win.navigator.clipboard) || null;
      if (cb && cb.writeText) Promise.resolve(cb.writeText(text)).then(() => { if (btn) btn.textContent = "Copied"; }, () => {});
    }

    /** The locked note's command (the serving checkout's, from the 401) with its Copy button. */
    function lockedCmd() {
      const open = S.openCmd || OPEN_CMD;
      const copy = button("tcopy", "Copy", "copy the command", () => copyText(open, copy));
      const row = el("div", "tcmdrow");
      row.append(el("code", "tcmd", open), copy);
      return row;
    }

    const onOpenCmd = () => {};
    Object.assign(A, { onOpenCmd, S, doc, setDisabled, bNewRepo, api, el, button, main, list, mach, alive, paneBy, copyText, lockedCmd, openPane,
      getToken, win, ensureAdapter, theme, font, RO, login, host, paintSide });
  });
})();

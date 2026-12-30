/* ccbridge Terminal tab, the view's state `S`, element builders, the persistent skeleton (repo column, main area), the
   API calls (same origin, /api/term/ only; the app's window adds the login, the page never has it), the xterm adapter loaded
   once, the theme. Any 401 {"error": "locked"} puts the tab in its locked state.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const R = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const { isStr, makeAdapter, VENDOR_CSS, VENDOR_JS, themeFrom, str } = L;

  L.parts.push(function (A) {
    const { env } = A;

    const doc = env.document;
    const win = env.window || {};
    const hold = R.holdOf(env);                      // a redraw that waits for the end of a press in its part
    const openPane = env.openPane;                  // a pane's stream (transport.js)
    const RO = env.ResizeObserver || win.ResizeObserver || null;
    const S = { made: {}, repos: null, reposErr: "", reposBusy: false, reposTimer: null, q: "", key: null, open: null, shown: false,
      gen: 0, panes: [], max: null, adapterP: null, adapter: undefined,
      locked: false, grid: null, plus: null, menu: null, dlg: null,
      pollTimer: null, pollGen: null, newBusy: false, newErr: "", ready: false, renameSeen: new Set(), reposVer: null, at: null, gone: 0,
      waiting: new Map(), quiet: new Map(), running: new Map(), marksBusy: false, want: null, wantSeen: null,
      slots: new Map(), names: new Map(), marksSig: "", count: null, machBusy: false, machGone: false, machDoc: null, machAt: 0, machOff: null, machSig: "",
      listed: [], paneSeq: 0, readErr: "", retry: null, note: null,   // listed: the Claude panes the server has (poll)
      late: false, lateTimer: null };                          // an opening whose list takes long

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
    const key = el("div", "tkey");                     // what the rows' marks mean
    for (const [c, w] of [["working", "working"], ["need", "needs you"], ["idle", "idle"], ["stopped", "stopped"], ["", "free"]]) {
      const item = el("span");
      const mark = el("i", "tsl" + (c ? " s-" + c : ""));
      mark.setAttribute("aria-hidden", "true");
      item.append(mark, el("span", null, w));
      key.append(item);
    }
    key.append(el("div", null, "Five Claude Code slots, then one terminal."));
    side.append(thd, filt, list, key);
    const main = el("section", "tmain");
    const mach = el("div", "tmach hidden");          // the machine's figures (term_top.js), beside the title
    mach.setAttribute("role", "group");
    mach.setAttribute("aria-label", "this machine");
    host.append(side, main, mach);
    filt.addEventListener("input", () => { S.q = String(filt.value).slice(0, 200); A.renderList(); });

    // ---- server calls (same origin, /api/term/ only)
    function lockedErr() { const e = new Error("locked"); e.status = 401; return e; }
    /** No live login (a 401, a pane refused for it): panes give way to the locked note. */
    function setLocked() {
      if (S.locked) return;
      S.locked = true;
      if (S.shown) { A.closeRepo(); A.sync(); }
      A.onLocked();                                   // a second view draws its own locked note
    }
    async function api(method, path, body) {
      if (!isStr(path) || !path.startsWith("/api/term/")) throw new Error("refused path");
      const opts = { method, headers: {}, cache: "no-store", credentials: "same-origin", redirect: "error" };
      if (body) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
      const res = await env.fetch(path, opts);
      if (res.status === 401) { setLocked(); throw lockedErr(); }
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

    const onLocked = () => {};
    Object.assign(A, { onLocked, setLocked, S, doc, setDisabled, bNewRepo, api, el, button, main, list, mach, alive, paneBy, copyText, openPane,
      win, ensureAdapter, theme, font, RO, host, hold });
  });
})();

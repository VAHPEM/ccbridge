/* ccbridge run board, Terminal tab (#/terminal[/<repo key>]): a repo column on the left, four panes on the right
   (pane 0 a plain terminal, panes 1-3 Claude Code), the browser side of Contract A (/api/term/*, one WebSocket per
   pane). board.js loads this file only on the Terminal route and hands it a persistent host element that its DOM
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
  const PANES = [
    { pane: 0, kind: "shell", title: "Terminal" },
    { pane: 1, kind: "claude", title: "Claude Code 1" },
    { pane: 2, kind: "claude", title: "Claude Code 2" },
    { pane: 3, kind: "claude", title: "Claude Code 3" },
  ];
  const STATES = ["running", "exited", "stopped"];
  const RETRY_MIN_MS = 500;
  const RETRY_MAX_MS = 15000;
  const FIT_MS = 60;                     // resize storms: at most one fit + resize message per pane per FIT_MS
  const REPOS_RETRY_MS = 5000;
  const TOKEN_RE = /^[0-9a-f]{64}$/;
  const SECRET_RE = /^[0-9a-f]{64}$/;
  const OPEN_CMD = "ccbridge term open";
  const LOCKED = "The terminal is locked: only a browser holding the board's secret may use it. In a terminal on " +
    "this Mac run the command below; it opens this page with the secret, which this browser then keeps as a " +
    "cookie (30 days).";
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
      out.push({ key: x.key, name: str(x.name).slice(0, 200) || x.key, path: str(x.path).slice(0, 1000) });
    }
    return out;
  }
  function filterRepos(repos, q) {
    const s = str(q).trim().toLowerCase();
    if (!s) return repos;
    return repos.filter((r) => [r.name, r.key, r.path].some((t) => t.toLowerCase().includes(s)));
  }
  function normalizePanes(j) {
    const out = PANES.map((d) => ({ pane: d.pane, state: "stopped", exit_code: null }));
    for (const x of (j && Array.isArray(j.panes) ? j.panes : [])) {
      if (!x || !Number.isInteger(x.pane) || x.pane < 0 || x.pane > 3) continue;
      out[x.pane] = { pane: x.pane, state: STATES.includes(x.state) ? x.state : "stopped",
        exit_code: Number.isInteger(x.exit_code) ? x.exit_code : null };
    }
    return out;
  }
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

  const LOGIC = { PANES, NOT_INSTALLED, LOCKED, OPEN_CMD, THEME_VARS, validKey, termHash, shortPath, normalizeRepos, filterRepos,
    normalizePanes, retryDelay, clampSize, wsUrl, parseServerText, themeFrom, makeAdapter };

  // ---------------------------------------------------------------- the Terminal view
  /** env: document, window, fetch, setTimeout, clearTimeout, WebSocket, ResizeObserver, loadAsset(url) -> Promise,
   *  confirm(text) -> bool, getComputedStyle(elem), onChange() (the repo count changed: the board redraws its tab). */
  function createTerm(env) {
    const doc = env.document;
    const win = env.window || {};
    const WS = env.WebSocket || win.WebSocket;
    const RO = env.ResizeObserver || win.ResizeObserver || null;
    const S = { repos: null, reposErr: "", reposBusy: false, reposTimer: null, q: "", key: null, open: null, shown: false,
      gen: 0, token: null, tokenP: null, panes: [], max: null, adapterP: null, adapter: undefined,
      locked: false, loginP: null, loginErr: "" };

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
    side.append(el("div", "thd", "Repositories"), filt, list);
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
    async function loadRepos() {
      if (S.reposBusy) return;
      S.reposBusy = true;
      if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
      try {
        const res = await env.fetch("/api/term/repos", { cache: "no-store", credentials: "same-origin", redirect: "error" });
        if (res.status !== 200) throw new Error("HTTP " + res.status);
        const before = S.repos ? S.repos.length : null;
        S.repos = normalizeRepos(JSON.parse(await res.text()));
        S.reposErr = "";
        if (before !== S.repos.length && env.onChange) env.onChange();
      } catch (e) {
        S.reposErr = "Repositories could not be loaded (" + String(e && e.message || e).slice(0, 120) + "); retrying.";
        if (S.shown) S.reposTimer = env.setTimeout(() => { S.reposTimer = null; if (S.shown) loadRepos(); }, REPOS_RETRY_MS);
      } finally {
        S.reposBusy = false;
      }
      if (S.shown) { renderList(); sync(); }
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
          kids.push(a);
        }
        if (!shown.length) kids.push(el("div", "tempty", S.repos.length ? "No repository matches." : "No repositories."));
      }
      list.replaceChildren(...kids);
    }

    // ---- panes
    function alive(p) { return !p.dead && p.gen === S.gen; }
    function setMsg(p, text) {
      if (p.msg.textContent !== text) p.msg.textContent = text;
      p.msg.className = text ? "tmsg" : "tmsg hidden";
    }
    function paint(p) {
      const run = p.state === "running";
      p.dot.className = "tdot s-" + p.state;
      p.word.textContent = stateWord(p);
      setDisabled(p.bStart, run || p.busy);
      setDisabled(p.bStop, !run || p.busy);
      if (p.bNew) setDisabled(p.bNew, p.busy);
    }
    function paintGrid() {
      if (!S.grid) return;
      S.grid.className = S.max === null ? "tgrid" : "tgrid max";
      for (const p of S.panes) {
        const on = S.max === p.def.pane;
        p.card.className = on ? "tcard on" : "tcard";
        p.bMax.textContent = on ? "Restore" : "Maximize";
        p.bMax.setAttribute("aria-label", (on ? "restore " : "maximize ") + p.def.title);
      }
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
      if (ws && p.opened && ws.readyState === 1) ws.send(JSON.stringify(obj));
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
      try { st = normalizePanes(await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key)))[p.def.pane]; }
      catch (e) { if (alive(p)) scheduleReconnect(p); return; }
      if (!alive(p) || p.busy) return;
      if (st.state === "exited") { p.state = "exited"; p.exitCode = st.exit_code; setMsg(p, ""); paint(p); return; }
      if (st.state !== "running" && !(await doStart(p, false))) { if (alive(p)) scheduleReconnect(p); return; }
      if (alive(p)) { p.state = "running"; paint(p); attach(p); }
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
          p.term.reset();                           // the server replays the pane's buffer: no doubled output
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
          if (d instanceof ArrayBuffer) p.term.write(new Uint8Array(d));
          else if (ArrayBuffer.isView(d)) p.term.write(d);
        });
        ws.addEventListener("close", () => {
          if (p.ws !== ws) return;                  // closed on purpose (stop, repo switch, leaving the tab)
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
      p.busy = true;
      paint(p);
      try {
        await api("POST", "/api/term/start", { repo: p.key, pane: p.def.pane, fresh: !!fresh });
        if (!alive(p)) return false;
        p.state = "running";
        p.exitCode = null;
        setMsg(p, "");
        return true;
      } catch (e) {
        if (alive(p)) setMsg(p, "Start failed: " + String(e && e.message || e));
        return false;
      } finally {
        if (alive(p)) { p.busy = false; paint(p); }
      }
    }
    async function doStop(p) {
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
    function onStop(p) { if (!p.busy && p.state === "running") doStop(p); }
    async function onNew(p) {
      if (p.busy) return;
      if (p.state === "running") {
        const ask = env.confirm || (win.confirm ? win.confirm.bind(win) : null);
        if (!ask || !ask("Stop " + p.def.title + " and start a new conversation?")) return;
        if (!(await doStop(p)) || !alive(p)) return;
      }
      if (await doStart(p, true)) reattach(p);
    }
    function onMax(p) {
      S.max = S.max === p.def.pane ? null : p.def.pane;
      paintGrid();
      if (S.max !== null && p.term) p.term.focus();
    }
    function buildPane(def, key, gen) {
      const p = { def, key, gen, state: "stopped", exitCode: null, busy: true, ws: null, opened: false, retries: 0, seq: 0,
        timer: null, fitTimer: null, term: null, offData: null, ro: null, last: null, dead: false };
      p.card = el("div", "tcard");
      p.card.setAttribute("data-k", "pane" + def.pane);
      const hd = el("div", "tch");
      p.dot = el("span", "tdot s-stopped");
      p.dot.setAttribute("aria-hidden", "true");
      p.word = el("span", "tst", "");
      hd.append(p.dot, el("b", "tt", def.title), p.word, el("span", "sp"));
      p.bStart = button("tb", "Start", "start " + def.title, () => onStart(p));
      p.bStop = button("tb", "Stop", "stop " + def.title, () => onStop(p));
      hd.append(p.bStart, p.bStop);
      if (def.kind === "claude") {
        p.bNew = button("tb", "New conversation", "new conversation in " + def.title, () => { onNew(p); });
        hd.append(p.bNew);
      } else p.bNew = null;
      p.bMax = button("tb", "Maximize", "maximize " + def.title, () => onMax(p));
      hd.append(p.bMax);
      p.msg = el("div", "tmsg hidden");
      p.msg.setAttribute("role", "status");
      p.body = el("div", "tbody");
      p.card.append(hd, p.msg, p.body);
      paint(p);
      return p;
    }
    function closeRepo() {
      S.gen++;
      for (const p of S.panes) {
        p.dead = true;
        closeWs(p);
        clearTimers(p);
        if (p.ro) { try { p.ro.disconnect(); } catch (e) { /* gone */ } p.ro = null; }
        if (p.offData) { p.offData(); p.offData = null; }
        if (p.term) { try { p.term.dispose(); } catch (e) { /* gone */ } p.term = null; }
      }
      S.panes = [];
      S.grid = null;
      S.open = null;
      S.max = null;
    }
    function openRepo(repo) {
      closeRepo();
      const gen = S.gen;
      S.open = repo.key;
      const panes = PANES.map((d) => buildPane(d, repo.key, gen));
      S.panes = panes;
      const grid = el("div", "tgrid");
      S.grid = grid;
      for (const p of panes) grid.append(p.card);
      const title = el("div", "ttitle");
      title.append(el("h1", null, repo.name), el("span", "pill", shortPath(repo.path)));
      main.replaceChildren(title, grid);
      paintGrid();
      const panesP = api("GET", "/api/term/panes?repo=" + encodeURIComponent(repo.key)).then(normalizePanes, (e) => ({ error: e }));
      Promise.all([ensureAdapter(), panesP]).then(([ad, st]) => {
        if (gen !== S.gen) return;
        const th = ad ? theme() : null;
        const fnt = ad ? font() : "";
        for (const p of panes) {
          if (ad) {
            try { p.term = ad.create(p.body, th, fnt); } catch (e) { p.term = null; }
          }
          if (p.term) {
            p.offData = p.term.onData((data) => send(p, { type: "input", data: String(data) }));
            if (RO) { p.ro = new RO(() => scheduleFit(p)); p.ro.observe(p.body); }
          } else p.body.append(el("div", "tnone", NOT_INSTALLED));
        }
        if (st.error) {
          for (const p of panes) { p.busy = false; setMsg(p, "Could not read the panes: " + String(st.error.message || st.error)); paint(p); }
          return;
        }
        for (const p of panes) {
          const s = st[p.def.pane];
          p.state = s.state;
          p.exitCode = s.exit_code;
          p.busy = false;
          paint(p);
          // ready at once: every pane that does not run is started, then each gets its socket
          (p.state === "running" ? Promise.resolve(true) : doStart(p, false)).then((ok) => { if (ok) attach(p); });
        }
      });
    }
    function placeholder(text) {
      closeRepo();
      main.replaceChildren(el("div", "tempty tbig", text));
    }
    function lockedView() {
      closeRepo();
      const box = el("div", "tempty tbig tlocked");
      const cmd = el("code", "tcmd", OPEN_CMD);
      const copy = button("tcopy", "Copy", "copy the command", () => {
        const cb = env.clipboard || (win.navigator && win.navigator.clipboard) || null;
        if (cb && cb.writeText) Promise.resolve(cb.writeText(OPEN_CMD)).then(() => { copy.textContent = "Copied"; }, () => {});
      });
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
      if (repo) { if (S.open !== repo.key) openRepo(repo); return; }
      if (S.key) placeholder("Unknown repository: " + S.key);
      else placeholder(S.repos.length ? "Pick a repository on the left: four panes open there, a terminal and three Claude Code sessions." : "No repositories.");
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
    return { host, show, hide, login, repoCount, state: S };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = Object.assign({ createTerm }, LOGIC);
    return;
  }
  window.ccbTerm = Object.assign({ createTerm }, LOGIC);
})();

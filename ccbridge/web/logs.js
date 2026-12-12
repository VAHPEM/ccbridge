/* ccbridge run board, Log tab (#/logs[/<stream>[/<repo key>]]). On top one large button per stream, "Claude ▾" (the
   lines `ccbridge log` writes, orchestrator panes and workers), "Mast ▾" (the Mast audit logs of --mast tasks, and a
   standalone ~/.mast/audit) and "Orchestrators ▾" (every message between orchestrators, read-only: no input or send
   control here; keys "all", "app" and one per repo): hovering or clicking it (or Enter / Space / ArrowDown on it)
   drops down its repos, each with today's line count; a repo is a #/logs/<stream>/<key> link (Enter follows it,
   ArrowUp / ArrowDown move, Escape, an outside click or a choice closes the menu); a stream without repos says "no
   logs yet". The chosen stream's button and the title name the repo.

   Under it the chosen repo's lines, newest first, grouped under a day heading ("Wed 10 Dec", the local date of the
   line's time stamp; Mast's UTC stamps too), PAGE (50) lines per page with a pager ("‹ Previous 1 2 … N Next ›"); the
   server counts a window of at most 20 pages (bounded reads) and gives "pages" and "start" (the window's own cursor:
   pages 2..N read the same files to the same ends, so a line logged meanwhile shifts none of them), and "older" opens the next window
   ("Older ›", "Newest").
   A Claude row: HH:MM, who wrote it (the server's readable "who": "Worker · <task title>", "Orchestrator pane 2",
   "Eureka"; the raw "by" in the title; without "who" whoName's older rule), a "warn" / "error" tag on those rows only
   (plus their colour), a kind tag on non-progress rows (merge / decision / problem / milestone / needs Ve), the
   message on ONE line; a click on the row
   (or Enter on it) shows it whole, again collapses. A Mast row likewise: one summary line, a click shows all fields
   (its content field still behind "expand"). Claude lines over 200 characters (older than the writer's limit) are
   hidden unless asked: "N older long lines hidden" with a toggle (the server filters: long=1). The Claude stream shows
   important lines only by default (progress lines hidden, "N progress lines hidden · Show all"); the header's
   "Show all" / "Important only" button flips it (all=1; not remembered, like the long-lines toggle). Filters level,
   who and text search go to the server too:
   GET /api/term/logs/<stream>/<key>?cursor=&level=&by=&q=&page=&long=&all= (weblogs.py).

   Refresh: once when the tab is shown and when the page becomes visible again, then every POLL_MS (15 s, the
   Terminal tab's cadence) while the tab is shown, the page visible and the newest page (page 1 of the newest window)
   open; nothing while hidden (the timer is cleared), and a Refresh button. Every value from the server is rendered as
   text (textContent): no HTML from data, no inline script (CSP scripts 'self'); links only #/logs routes built from
   validated ids. A message's text and a Mast content field show SHOW_MAX characters, the rest behind "expand".
   Orchestrators: "Who is doing what · N alive" (collapsed; opened: the alive orchestrators' table, "show the M not
   alive"), then one row per conversation an orchestrator wrote in ("show automatic notices": notices=1, the
   notice-only ones too): last activity (a date when not today), participants, subject, count, the newest message an
   orchestrator wrote (first line), "waiting for a reply from"; a click opens the thread under it (?thread=<root id>,
   oldest first, a day divider when the day changes; a message: the sender's fixed label in bold, its plan when it
   sent in grey, "→ recipients", the time, "reply to <label>" only when its parent is not the message above, the
   text; an automatic notice: one small grey "System: ..." line). Every label comes from the server. The address
   keeps the page and the notices toggle (`#/logs/<stream>/<key>?page=N&notices=1`, history.replaceState: no new
   entry; the router reads only the path). A refresh sends the last ETag of each URL (If-None-Match): an
   unchanged answer is a 304 without a body and shows the kept one. */
(function () {
  "use strict";
  const STREAMS = ["claude", "mast", "orch"];
  const STREAM_NAMES = { claude: "Claude", mast: "Mast", orch: "Orchestrators" };
  const KEY_RE = /^(?:[0-9a-f]{12}|standalone|all|app)$/;
  const POLL_MS = 15000;
  const ETAGS_MAX = 32;                 // URLs whose last answer and ETag are kept (getJson)
  const SHOW_MAX = 300;
  const PAGES_MAX = 20;                 // pages one window numbers (logread.WINDOW / PAGE)
  const LEVELS = ["", "info", "warn", "error"];
  const ORCH_LEVELS = ["", "urgent"];
  function levelsOf(stream) { return stream === "orch" ? ORCH_LEVELS : LEVELS; }
  const FILTER_MAX = { by: 120, q: 200 };
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function validStream(s) { return typeof s === "string" && STREAMS.includes(s); }
  function validKey(k) { return typeof k === "string" && KEY_RE.test(k); }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function logsHash(stream, key) {
    if (!validStream(stream)) return "#/logs";
    return "#/logs/" + stream + (validKey(key) ? "/" + key : "");
  }
  /** The page URL: fixed path from validated ids, every query value encoded; f.page (2..PAGES_MAX), f.long, f.all. */
  function pageUrl(stream, key, cursor, f) {
    if (!validStream(stream) || !validKey(key)) return null;
    const q = [];
    const add = (k, v) => { if (v) q.push(k + "=" + encodeURIComponent(v)); };
    add("cursor", str(cursor).slice(0, 400));
    add("level", levelsOf(stream).includes(f && f.level) ? f.level : "");
    add("by", str(f && f.by).slice(0, FILTER_MAX.by));
    add("q", str(f && f.q).slice(0, FILTER_MAX.q));
    const n = f && Number.isInteger(f.page) && f.page > 1 && f.page <= PAGES_MAX ? String(f.page) : "";
    add("page", n);
    add("long", f && f.long === true ? "1" : "");
    add("all", stream === "claude" && f && f.all === true ? "1" : "");
    add("thread", stream === "orch" && f && typeof f.thread === "string" ? f.thread.slice(0, 200) : "");
    add("notices", stream === "orch" && f && f.notices === true && !(f && f.thread) ? "1" : "");
    return "/api/term/logs/" + stream + "/" + key + (q.length ? "?" + q.join("&") : "");
  }
  function shortTime(at) {
    const t = localDate(at);
    if (t) return pad2(t.getHours()) + ":" + pad2(t.getMinutes()) + ":" + pad2(t.getSeconds());
    const m = /T(\d\d:\d\d:\d\d)/.exec(str(at));
    return m ? m[1] : str(at).slice(0, 19);
  }
  /** A stamp with an offset or Z, as a local Date (null: no offset, or it does not parse). */
  function localDate(at) {
    const s = str(at);
    if (!/T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)$/.test(s)) return null;
    const d = new Date(s);
    return isNaN(d.getTime()) ? null : d;
  }
  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  /** HH:MM of a time stamp in local time (Mast stamps are UTC); as written when it has no offset. */
  function hhmm(at) {
    const t = localDate(at);
    if (t) return pad2(t.getHours()) + ":" + pad2(t.getMinutes());
    const m = /T(\d\d:\d\d)/.exec(str(at));
    return m ? m[1] : str(at).slice(0, 16);
  }
  /** "Wed 10 Dec" for a time stamp's local date ("" when it has none). */
  function dayOf(at) {
    const t = localDate(at);
    if (t) return DAYS[t.getDay()] + " " + t.getDate() + " " + MONTHS[t.getMonth()];
    const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(str(at));
    if (!m) return "";
    const y = Number(m[1]), mo = Number(m[2]), d = Number(m[3]);
    if (mo < 1 || mo > 12 || d < 1 || d > 31) return "";
    return DAYS[new Date(Date.UTC(y, mo - 1, d)).getUTCDay()] + " " + d + " " + MONTHS[mo - 1];
  }
  /** Who wrote a line when the server sent no "who" (older server): pane 7 is Eureka, a task id
      (t1210-091749-<slug>[/<job>]) its slug; else as is. */
  function whoName(by) {
    const s = str(by).trim();
    if (/^pane 7$/.test(s)) return "Eureka";
    const t = /^t\d{4}-\d{6}-([a-z0-9][a-z0-9-]*)(?:\/.*)?$/.exec(s);
    return t ? t[1] : s;
  }
  /** A row's who cell: the server's readable "who", else whoName(by). */
  function whoText(r) {
    return r && typeof r.who === "string" && r.who.trim() ? r.who : whoName(r && r.by);
  }
  /** Kind tags (non-progress kinds only; an unknown kind shows none). */
  const KIND_TAGS = { merge: "merge", decision: "decision", problem: "problem", milestone: "milestone",
    "needs-ve": "needs Ve" };
  function kindTag(kind) {
    return typeof kind === "string" && Object.prototype.hasOwnProperty.call(KIND_TAGS, kind) ? KIND_TAGS[kind] : null;
  }
  /** The page kept in the address: `#/logs/<stream>/<key>?page=N` -> N (1 when absent or bad). The router
   *  (board_model.parseRoute) reads only the path of a #/logs hash, so the query is this tab's own. */
  function hashPage(hash) {
    const m = /[?&]page=([1-9][0-9]?)(?:&|$)/.exec(str(hash));
    const n = m ? parseInt(m[1], 10) : 1;
    return n <= PAGES_MAX ? n : 1;
  }
  /** The Orchestrators page's "show automatic notices" kept in the address: `notices=1`. */
  function hashNotices(hash) { return /[?&]notices=1(?:&|$)/.test(str(hash)); }
  /** `hash` with its page set: `?page=N` for N > 1, none for page 1, then `notices=1` when `notices` (other query
   *  parts dropped: the tab has no others). */
  function withPage(hash, n, notices) {
    const h = str(hash);
    const base = h.indexOf("?") >= 0 ? h.slice(0, h.indexOf("?")) : h;
    const q = (Number.isInteger(n) && n > 1 && n <= PAGES_MAX ? ["page=" + n] : []).concat(notices === true ? ["notices=1"] : []);
    return q.length ? base + "?" + q.join("&") : base;
  }
  /** A list row's time: HH:MM today, else "12 Dec 21:07" (local; `now` a Date). */
  function whenText(at, now) {
    const t = localDate(at);
    const n = now instanceof Date ? now : new Date();
    if (!t) return hhmm(at);
    const same = t.getFullYear() === n.getFullYear() && t.getMonth() === n.getMonth() && t.getDate() === n.getDate();
    return (same ? "" : t.getDate() + " " + MONTHS[t.getMonth()] + " ") + pad2(t.getHours()) + ":" + pad2(t.getMinutes());
  }
  /** `‹ Previous 1 2 3 … 9 Next ›` numbers (as board_model.pagerItems). */
  function pagerItems(cur, pages) {
    if (pages <= 7) return Array.from({ length: pages }, (_, i) => i + 1);
    let a = Math.max(2, cur - 1);
    let b = Math.min(pages - 1, cur + 1);
    if (cur <= 4) { a = 2; b = 5; }
    if (cur >= pages - 3) { a = pages - 4; b = pages - 1; }
    const out = [1];
    if (a > 2) out.push("…");
    for (let i = a; i <= b; i++) out.push(i);
    if (b < pages - 1) out.push("…");
    out.push(pages);
    return out;
  }
  const OPEN_CMD = "ccbridge term open";       // fallback; a 401's "open" names the serving checkout's bin/ccbridge
  const OPEN_RE = /^[^\x00-\x1f\x7f-\x9f]{1,400} term open$/;    // as term_base.js: no control characters
  /** The Log tab's lock line for a 401 body: names the command that logs in (its "open", else OPEN_CMD). */
  function lockText(body) {
    const cmd = body && typeof body.open === "string" && OPEN_RE.test(body.open) ? body.open : OPEN_CMD;
    return "Locked: log in on the Terminal tab first (" + cmd + ").";
  }
  const LOGIC = { validStream, validKey, logsHash, pageUrl, shortTime, hhmm, dayOf, whoName, whoText, kindTag, pagerItems, lockText, hashPage, withPage,
    hashNotices, whenText,
    POLL_MS, SHOW_MAX, STREAMS, levelsOf };

  function createLogs(env) {
    const doc = env.document;
    const S = { stream: null, key: null, shown: false, timer: null, seq: 0, index: null, page: null, error: "",
      cursor: null, anchor: null, back: [], pageNo: 1, long: false, all: false, filters: { level: "", by: "", q: "" }, expanded: new Set(),
      fetches: 0, etags: new Map(), menu: null, pinned: false, openThread: null, thread: null,
      notices: false, whoOpen: false, whoAll: false };
    const win = env.window || doc.defaultView || null;      // the address bar: the page number (hashPage / withPage)
    function urlPage() { return win && win.location ? hashPage(win.location.hash) : 1; }
    function urlNotices() { return !!(win && win.location && hashNotices(win.location.hash)); }
    function keepPage() {
      if (!win || !win.location || !win.history || typeof win.history.replaceState !== "function") return;
      const h = str(win.location.hash);
      const base = logsHash(S.stream, S.key);
      if (!S.stream || !S.key || (h !== base && !h.startsWith(base + "?"))) return;   // the router moved on: not its hash
      const want = withPage(h, S.cursor === null ? S.pageNo : 1, S.stream === "orch" && S.notices);
      if (want !== h) win.history.replaceState(win.history.state, "", want);  // no new entry, no hashchange
    }

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(parent, ...kids) { for (const k of kids) if (k) parent.append(k); return parent; }
    function button(text, title, fn, cls) {
      const b = el("button", cls || "btn lgbtn", text);
      b.setAttribute("type", "button");
      if (title) b.setAttribute("title", title);
      b.addEventListener("click", (e) => {
        if (e && e.preventDefault) e.preventDefault();
        if (e && e.stopPropagation) e.stopPropagation();       // a button inside a row never toggles the row
        fn();
      });
      return b;
    }
    function inside(node, box) { for (let n = node; n; n = n.parentNode) if (n === box) return true; return false; }

    // ---- the frame: built once; refreshes replace the menus' items and the line list only
    const host = el("div", "lg");
    const nav = el("div", "lgnav");
    nav.setAttribute("role", "navigation");
    nav.setAttribute("aria-label", "log streams");
    const main = el("div", "lgmain");
    const head = el("div", "bh lghead");
    const title = el("b", "bt", "Log");
    const level = el("select", "sel");
    function levelOptions(stream) {
      level.replaceChildren(...levelsOf(stream).map((l) => {
        const o = el("option", null, l || (stream === "orch" ? "all messages" : "all levels"));
        o.setAttribute("value", l);
        return o;
      }));
      by.placeholder = stream === "orch" ? "from" : "who";
    }
    level.setAttribute("aria-label", "level");
    const by = el("input", "filter lgf");
    by.setAttribute("type", "search");
    by.setAttribute("aria-label", "who");
    by.placeholder = "who";
    const q = el("input", "filter lgf");
    q.setAttribute("type", "search");
    q.setAttribute("aria-label", "search");
    q.placeholder = "search";
    levelOptions(null);
    const refreshBtn = button("Refresh", "refresh now", () => refresh());
    const allBtn = button("Show all", null, () => setAll(!S.all));
    function drawAllBtn() {
      allBtn.textContent = S.all ? "Important only" : "Show all";
      allBtn.setAttribute("title", S.all ? "hide progress lines (show merges, decisions, problems, milestones, "
        + "lines for Ve, warnings and errors)" : "show every line, progress too");
      const on = S.stream === "claude";                    // only the Claude stream has it
      if (on && allBtn.parentNode !== head) head.insertBefore(allBtn, refreshBtn);
      else if (!on && allBtn.parentNode === head) head.removeChild(allBtn);
    }
    function setAll(on) {
      S.all = on === true; S.pageNo = 1; S.cursor = null; S.anchor = null; S.back = [];
      drawAllBtn();
      refresh();
    }
    const status = el("span", "small lgstatus");
    add(head, title, level, by, q, el("span", "sp"), status, refreshBtn);
    drawAllBtn();
    const notice = el("div", "lgnotice");
    const list = el("div", "lglist");
    const foot = el("div", "lgfoot");
    add(main, head, notice, list, foot);
    add(host, nav, main);
    function setFilters() {
      const f = { level: levelsOf(S.stream).includes(level.value) ? level.value : "", by: str(by.value).slice(0, FILTER_MAX.by),
        q: str(q.value).slice(0, FILTER_MAX.q) };
      if (f.level === S.filters.level && f.by === S.filters.by && f.q === S.filters.q) return;
      S.filters = f;
      S.cursor = null; S.anchor = null; S.back = []; S.pageNo = 1;
      refresh();
    }
    level.addEventListener("change", setFilters);
    by.addEventListener("change", setFilters);
    q.addEventListener("change", setFilters);

    // ---- the stream menus on top: one dropdown per stream
    const menus = {};
    for (const id of STREAMS) {
      const dd = el("div", "lgdd");
      const btn = el("button", "lgdbtn", STREAM_NAMES[id] + " ▾");
      btn.setAttribute("type", "button");
      btn.setAttribute("aria-haspopup", "true");
      btn.setAttribute("aria-expanded", "false");
      const box = el("div", "lgmenu");
      box.setAttribute("role", "menu");
      box.setAttribute("aria-label", STREAM_NAMES[id] + " repositories");
      add(dd, btn, box);
      nav.append(dd);
      menus[id] = { dd, btn, box, sig: null };
      btn.addEventListener("click", (e) => {
        if (e && e.preventDefault) e.preventDefault();
        if (S.menu === id && S.pinned) closeMenu();
        else openMenu(id, true);
      });
      btn.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " " || e.key === "ArrowDown") {
          if (e.preventDefault) e.preventDefault();
          openMenu(id, true);
          const first = items(id)[0];
          if (first) first.focus();
        } else if (e.key === "Escape") closeMenu();
      });
      box.addEventListener("keydown", (e) => {
        const its = items(id);
        const at = its.indexOf(doc.activeElement);
        if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); closeMenu(); btn.focus(); }
        else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          if (e.preventDefault) e.preventDefault();
          const down = e.key === "ArrowDown";
          if (its.length) its[at < 0 ? (down ? 0 : its.length - 1) : (at + (down ? 1 : its.length - 1)) % its.length].focus();
        }
      });
      dd.addEventListener("mouseenter", () => openMenu(id, false));
      dd.addEventListener("mouseleave", () => { if (S.menu === id && !S.pinned) closeMenu(); });
    }
    function items(id) { return Array.from(menus[id].box.childNodes).filter((e) => e.tagName === "A"); }
    function openMenu(id, pinned) {
      if (S.menu !== id) S.pinned = false;
      S.menu = id;
      S.pinned = S.pinned || pinned;
      paintMenus();
    }
    function closeMenu() { S.menu = null; S.pinned = false; paintMenus(); }
    function paintMenus() {
      for (const id of STREAMS) {
        const m = menus[id], open = S.menu === id;
        m.dd.className = "lgdd" + (open ? " open" : "") + (id === S.stream ? " on" : "");
        m.btn.setAttribute("aria-expanded", open ? "true" : "false");
        const name = id === S.stream && S.key ? repoName(id, S.key) : "";
        m.btn.textContent = STREAM_NAMES[id] + (name ? " · " + name : "") + " ▾";
      }
    }
    doc.addEventListener("click", (e) => {             // an outside click closes the open menu
      if (S.menu && !inside(e && e.target, menus[S.menu].dd)) closeMenu();
    });
    doc.addEventListener("keydown", (e) => { if (S.menu && e && e.key === "Escape") closeMenu(); });

    function reposOf(id) {
      const streams = S.index && Array.isArray(S.index.streams) ? S.index.streams : [];
      const s = streams.find((x) => x && x.id === id) || { repos: [] };
      return Array.isArray(s.repos) ? s.repos.filter((r) => r && validKey(r.key)) : [];
    }
    function repoName(id, key) {
      const r = reposOf(id).find((x) => x.key === key);
      if (r && str(r.name)) return str(r.name);
      return id === S.stream && S.page && typeof S.page.name === "string" ? S.page.name : "";
    }
    /** The menus' items, rebuilt only when they changed (an open menu keeps its focus across polls). */
    function drawMenus() {
      for (const id of STREAMS) {
        const repos = reposOf(id);
        const sig = JSON.stringify([repos.map((r) => [r.key, str(r.name), r.today, !!r.more]), id === S.stream ? S.key : null]);
        if (sig === menus[id].sig) continue;
        menus[id].sig = sig;
        const out = [];
        if (!repos.length) out.push(el("div", "small lgnone", "no logs yet"));
        for (const r of repos) {
          const a = el("a", id === S.stream && r.key === S.key ? "on" : null);
          a.setAttribute("href", logsHash(id, r.key));
          a.setAttribute("title", str(r.name));
          a.setAttribute("role", "menuitem");
          const n = Number.isFinite(r.today) ? String(r.today) + (r.more ? "+" : "") : "";
          const cnt = el("span", "n", n);
          if (n) cnt.setAttribute("title", "lines today");
          add(a, el("span", "t", str(r.name) || r.key), cnt);
          a.addEventListener("click", () => closeMenu());       // the browser follows the link: #/logs/<stream>/<key>
          out.push(a);
        }
        menus[id].box.replaceChildren(...out);
      }
      paintMenus();
    }

    // ---- data
    /** GET url as JSON. The last 200 answer per URL is kept with its ETag and sent back as If-None-Match: a 304
     *  (nothing changed) gives that same answer again, parsed anew from the kept text. */
    async function getJson(url) {
      S.fetches++;
      const had = S.etags.get(url);
      const opts = { credentials: "same-origin", cache: "no-store" };
      if (had) opts.headers = { "If-None-Match": had.etag };
      const r = await env.fetch(url, opts);
      let text = null;
      if (r.status === 304 && had) {
        S.etags.delete(url); S.etags.set(url, had);         // newest last: the oldest goes first when full
        text = had.text;
      } else {
        text = await r.text();
        const etag = r.status === 200 && r.headers && typeof r.headers.get === "function" ? r.headers.get("ETag") : null;
        S.etags.delete(url);
        if (etag) {
          S.etags.set(url, { etag, text });
          while (S.etags.size > ETAGS_MAX) S.etags.delete(S.etags.keys().next().value);
        }
      }
      let body = null;
      try { body = JSON.parse(text); } catch (e) { body = null; }
      return { status: r.status === 304 && had ? 200 : r.status, body };
    }
    function failText(st, body) {
      if (st === 401) return lockText(body);
      const why = body && typeof body.error === "string" ? body.error : "HTTP " + st;
      return "Could not read the log: " + why.slice(0, 200);
    }
    function filtersNow() { return Object.assign({}, S.filters, { page: S.pageNo, long: S.long, all: S.all, notices: S.notices }); }
    async function refresh() {
      clearTimer();
      if (!S.shown || doc.hidden) return;                  // hidden: read once the page is visible (visibilitychange)
      keepPage();                                          // the address keeps the page shown (filters reset it to 1)
      const seq = ++S.seq;
      // pages 2..N go by the window's own start (page 1's "start"): lines logged meanwhile do not shift them
      const first = S.pageNo === 1;
      const url = pageUrl(S.stream, S.key, !first && S.anchor ? S.anchor : S.cursor, filtersNow());
      status.textContent = "loading…";
      try {
        const turl = S.stream === "orch" && S.openThread ? pageUrl(S.stream, S.key, null, { thread: S.openThread }) : null;
        const [ix, pg, th] = await Promise.all([getJson("/api/term/logs"), url ? getJson(url) : Promise.resolve(null),
          turl ? getJson(turl) : Promise.resolve(null)]);
        if (seq !== S.seq) return;                         // a newer refresh (another repo, filter, page) won
        S.error = "";
        if (ix.status === 200 && ix.body && Array.isArray(ix.body.streams)) S.index = ix.body;
        else S.error = failText(ix.status, ix.body);
        if (pg) {
          if (pg.status === 200 && pg.body && Array.isArray(pg.body.lines)) {
            S.page = pg.body;
            if (first) S.anchor = typeof pg.body.start === "string" && pg.body.start ? pg.body.start : null;
          } else { S.page = null; S.error = failText(pg.status, pg.body); }
        } else S.page = null;
        if (th && th.status === 200 && th.body && th.body.thread && Array.isArray(th.body.thread.messages)) S.thread = th.body.thread;
        else if (th) { S.thread = null; if (th.status === 404) S.openThread = null; }
      } catch (e) {
        if (seq !== S.seq) return;
        S.error = "Could not reach the board server.";
      }
      draw();
      schedule();
    }
    function clearTimer() { if (S.timer !== null) env.clearTimeout(S.timer); S.timer = null; }
    /** The only timer: one pending refresh, while shown, visible and on the newest page. */
    function schedule() {
      clearTimer();
      if (S.shown && !doc.hidden && S.cursor === null && S.pageNo === 1) {
        S.timer = env.setTimeout(() => { S.timer = null; refresh(); }, POLL_MS);
      }
    }
    function goPage(n, cursor) {
      S.pageNo = n;
      if (cursor !== undefined) { S.cursor = cursor; S.anchor = null; }
      S.openThread = null; S.thread = null;                // its row is not on the new page
      refresh();
    }
    function flipThread(id) {
      if (S.openThread === id) { S.openThread = null; S.thread = null; drawList(); return; }
      S.openThread = id; S.thread = null;
      drawList();
      refresh();
    }

    // ---- drawing (text only)
    function kv(k, v) { return el("span", "lgkv", k + "=" + v); }
    /** A row that shows one line and the whole of it on a click (or Enter / Space while focused). */
    function foldable(row, id) {
      const open = S.expanded.has(id);
      row.className += open ? " open" : " one";
      row.setAttribute("tabindex", "0");
      row.setAttribute("aria-expanded", open ? "true" : "false");
      const flip = () => { if (S.expanded.has(id)) S.expanded.delete(id); else S.expanded.add(id); drawList(); };
      row.addEventListener("click", (e) => { if (!(e && e.target && e.target.tagName === "BUTTON")) flip(); });
      row.addEventListener("keydown", (e) => {
        if (e && e.target === row && (e.key === "Enter" || e.key === " ")) { if (e.preventDefault) e.preventDefault(); flip(); }
      });
      return row;
    }
    function lv(r) { return LEVELS.includes(r.level) ? r.level || "info" : "info"; }
    function claudeRow(r) {
      const l = lv(r);
      const row = el("div", "lgrow lgc lv-" + l);
      const t = el("span", "lgt", hhmm(r.at));
      t.setAttribute("title", str(r.at));
      const who = el("span", "lgby", whoText(r));
      who.setAttribute("title", str(r.by));
      add(row, t, who);
      let tags = 0;
      if (l === "warn" || l === "error") { row.append(el("span", "lgtag", l)); tags++; }
      const k = kindTag(r.kind);
      if (k) { row.append(el("span", "lgtag lgkind k-" + r.kind, k)); tags++; }
      if (tags) row.className += " t" + tags;
      row.append(el("span", "lgmsg", str(r.msg)));
      return foldable(row, "c|" + str(r.at) + "|" + str(r.by) + "|" + str(r.msg).slice(0, 200));   // not the index: a poll shifts rows
    }
    function mastRow(r, i) {
      const row = el("div", "lgrow lgm lv-" + lv(r));
      const t = el("span", "lgt", hhmm(r.at));
      t.setAttribute("title", str(r.at));
      const body = el("span", "lgmsg");
      for (const [k, label] of [["where", "where"], ["decision", "decision"], ["sizes", "sizes"],
        ["findings", "findings"], ["session", "session"]]) {
        if (str(r[k])) body.append(kv(label, str(r[k])));
      }
      for (const pair of [].concat(Array.isArray(r.fields) ? r.fields : [], Array.isArray(r.extra) ? r.extra : [])) {
        if (Array.isArray(pair) && pair.length === 2) body.append(kv(str(pair[0]), str(pair[1])));
      }
      const id = [str(r.session), str(r.at), str(r.event), i].join("|");
      if (typeof r.content === "string") {
        const open = S.expanded.has("content|" + id);
        const c = el("span", "lgcontent", open || r.content.length <= SHOW_MAX ? r.content : r.content.slice(0, SHOW_MAX) + "…");
        body.append(kv("content", ""), c);
        if (r.content.length > SHOW_MAX) {
          body.append(button(open ? "collapse" : "expand", "the whole content field", () => {
            if (S.expanded.has("content|" + id)) S.expanded.delete("content|" + id); else S.expanded.add("content|" + id);
            S.expanded.add("m|" + id);                     // the row stays open while its content is shown
            drawList();
          }));
        }
      }
      add(row, t, el("span", "lglv", str(r.event)), body);
      return foldable(row, "m|" + id);
    }
    /** The text of a message, clamped to SHOW_MAX behind "expand" (id: its key in S.expanded). */
    function msgText(body, text, id) {
      const open = S.expanded.has(id);
      body.append(el("span", "lgtext", open || text.length <= SHOW_MAX ? text : text.slice(0, SHOW_MAX) + "…"));
      if (text.length > SHOW_MAX) {
        body.append(button(open ? "collapse" : "expand", "the whole message", () => {
          if (S.expanded.has(id)) S.expanded.delete(id); else S.expanded.add(id);
          drawList();
        }));
      }
    }
    function labelOf(v, raw) { return typeof v === "string" ? v : str(raw); }
    /** One message of a thread, read top to bottom: the sender's label in bold, its plan when it sent in grey,
     *  "→ recipients", the time; "reply to <label>" only when the server says its parent is not the one above; the
     *  text. An automatic notice: one small grey line "System: <text>" (the whole text in its title). */
    function orchRow(r, i) {
      const tos = Array.isArray(r.to_labels) ? r.to_labels : Array.isArray(r.to) ? r.to : [];
      const to = tos.map(str).join(", ") + (r.more_to > 0 ? " +" + Number(r.more_to) : "");
      const text = str(r.text);
      if (r.kind === "system") {
        const row = el("div", "lgrow lgo lgnote");
        const t = el("span", "lgt", hhmm(r.at));
        t.setAttribute("title", str(r.at));
        const line = el("span", "lgnotetext", labelOf(r.from_label, "System") + ": " + text.split("\n").join(" "));
        line.setAttribute("title", text);
        return add(row, t, line);
      }
      const row = el("div", "lgrow lgo" + (r.urgent === true ? " lgurg" : ""));
      const t = el("span", "lgt", hhmm(r.at));
      t.setAttribute("title", str(r.at));
      const body = el("span", "lgmsg");
      const hd = el("span", "lgwho");
      const from = el("b", "lgfrom", labelOf(r.from_label, r.from));
      from.setAttribute("title", str(r.from));
      add(hd, r.urgent === true ? el("span", "lgmark", "URGENT") : null, from,
        typeof r.from_plan === "string" && r.from_plan ? el("span", "lgplan", " " + r.from_plan) : null,
        el("span", "lgarrow", " → "), el("span", "lgto", to));
      body.append(hd);
      if (typeof r.reply_to === "string" && r.reply_to) body.append(el("span", "lgre", "reply to " + r.reply_to));
      msgText(body, text, str(r.id) + "|" + i);
      return add(row, t, body);
    }
    /** A thread's messages, oldest first, a day divider ("Fri 12 Dec") above the first and wherever the day changes. */
    function threadMsgs(box, msgs) {
      let day = null;
      msgs.forEach((m, i) => {
        if (!m || typeof m !== "object") return;
        const d = dayOf(m.at);
        if (d && d !== day) { box.append(el("div", "lgday lgtday", d)); day = d; }
        box.append(orchRow(m, i));
      });
    }
    /** One conversation: last activity (a date when not today), participants, subject, count, the newest message an
     *  orchestrator wrote (first line, cut), who it waits for; a click (Enter / Space) opens the thread under it. */
    function threadRow(r) {
      const open = S.openThread === r.id;
      const sys = !r.preview;
      const row = el("div", "lgrow lgth" + (sys ? " lgsys" : "") + (r.urgent === true ? " lgurg" : "") + (open ? " open" : ""));
      row.setAttribute("tabindex", "0");
      row.setAttribute("role", "button");
      row.setAttribute("aria-expanded", open ? "true" : "false");
      const t = el("span", "lgt", whenText(r.at));
      t.setAttribute("title", str(r.at));
      const body = el("span", "lgmsg");
      const hd = el("span", "lgwho");
      const people = Array.isArray(r.participants) ? r.participants.map(str).join(", ")
        + (r.more_people > 0 ? " +" + Number(r.more_people) : "") : "";
      const n = Number.isInteger(r.count) ? r.count : 1;
      add(hd, sys ? el("span", "lgmark", "notices only") : null, r.urgent === true ? el("span", "lgmark", "URGENT") : null,
        el("span", "lgfrom", people || "System"), el("span", "lgcount", " · " + n + (n === 1 ? " message" : " messages")));
      add(body, hd, el("span", "lgsubj", str(r.subject)));
      const pv = r.preview && typeof r.preview === "object" ? r.preview : null;
      if (pv) {
        const line = str(pv.text);
        body.append(el("span", "lgprev", labelOf(pv.from_label, pv.from) + ": " + (line.length > 120 ? line.slice(0, 119) + "…" : line)));
      }
      if (Array.isArray(r.waiting) && r.waiting.length) {
        body.append(el("span", "lgwait", "waiting for a reply from: " + r.waiting.map(str).join(", ")));
      }
      add(row, t, body);
      const id = str(r.id);
      row.addEventListener("click", () => flipThread(id));
      row.addEventListener("keydown", (e) => {
        if (e && e.target === row && (e.key === "Enter" || e.key === " ")) { if (e.preventDefault) e.preventDefault(); flipThread(id); }
      });
      if (!open) return [row];
      const box = el("div", "lgthread");
      box.setAttribute("aria-label", "conversation");
      const th = S.thread && S.thread.id === r.id ? S.thread : null;
      if (!th) box.append(el("div", "small lgempty", "loading…"));
      else {
        if (th.more > 0) box.append(el("div", "small", Number(th.more) + " older message" + (th.more === 1 ? "" : "s") + " not shown"));
        threadMsgs(box, th.messages);
      }
      return [row, box];
    }
    /** "Who is doing what", collapsed: one summary button "Who is doing what · N alive"; opened, the table of the
     *  alive orchestrators and a toggle "show the M not alive" (state kept across polls, not in the address). */
    function whoBox(rows) {
      const all = rows.filter((w) => w && typeof w === "object");
      const alive = all.filter((w) => w.alive === true);
      const gone = all.length - alive.length;
      const box = el("div", "lgwhobox");
      const sum = button((S.whoOpen ? "▾ " : "▸ ") + "Who is doing what · " + alive.length + " alive",
        S.whoOpen ? "hide the table" : "the orchestrators alive now: repo, plans, status, what they wait for",
        () => { S.whoOpen = !S.whoOpen; drawList(); }, "btn lgbtn lgwhosum");
      sum.setAttribute("aria-expanded", S.whoOpen ? "true" : "false");
      box.append(sum);
      if (!S.whoOpen) return box;
      if (gone > 0) {
        box.append(button(S.whoAll ? "hide the " + gone + " not alive" : "show the " + gone + " not alive", null,
          () => { S.whoAll = !S.whoAll; drawList(); }, "btn lgbtn lgwhoall"));
      }
      box.append(whoTable(S.whoAll ? all : alive));
      return box;
    }
    /** "Who is doing what": one row per orchestrator `ccbridge orch list` shows (names from the server's seam). */
    function whoTable(rows) {
      const tb = el("table", "lgwhotab");
      tb.setAttribute("aria-label", "who is doing what");
      const COLS = [["Orchestrator", "s"], ["Repo", "s"], ["Open plans", "l"], ["Status", "l"], ["Waits for", "l"], ["Last seen", "s"], ["Alive", "s"]];
      const cg = el("colgroup");
      for (const [, k] of COLS) cg.append(el("col", k === "s" ? "lgwho-cs" : "lgwho-cl"));
      tb.append(cg);
      const hr = el("tr");
      for (const [h, k] of COLS) hr.append(el("th", k === "s" ? "lgwho-s" : "lgwho-l", h));
      add(tb, add(el("thead"), hr));
      const bodyEl = el("tbody");
      const short = (t, cls) => el("td", cls ? "lgwho-s " + cls : "lgwho-s", t);
      /** A long cell: the text in a 3-line clamp, the full text in its hover. */
      const long = (t) => {
        const td = el("td", "lgwho-l");
        const d = el("div", "lgwho-clamp", t);
        if (t !== "-") d.setAttribute("title", t);
        td.append(d);
        return td;
      };
      for (const w of rows) {
        if (!w || typeof w !== "object") continue;
        const tr = el("tr", w.alive === true ? "alive" : "gone");
        const list = (v) => (Array.isArray(v) && v.length ? v.map(str).join("; ") : "-");
        const name = short(str(w.name), "lgfrom");
        name.setAttribute("title", str(w.identity));
        add(tr, name, short(str(w.repo) || "-"), long(list(w.plans)), long(str(w.status) || "-"),
          long(list(w.waits)), short(str(w.seen) || "never"), short(w.alive === true ? "alive" : "not alive"));
        bodyEl.append(tr);
      }
      if (!bodyEl.childNodes.length) bodyEl.append(add(el("tr"), el("td", "small", S.whoAll ? "no orchestrator seen in the last 24 h" : "no orchestrator alive now")));
      tb.append(bodyEl);
      const wrap = el("div", "lgwhowrap");
      wrap.append(tb);
      return wrap;
    }
    function drawNotice() {
      const n = S.page && Number.isFinite(S.page.hidden) ? S.page.hidden : 0;
      const kids = [];
      if (S.stream === "claude" && S.key && (n > 0 || S.long)) {
        kids.push(el("span", "small", S.long ? "older long lines shown" : n + " older long line" + (n === 1 ? "" : "s") + " hidden"));
        kids.push(button(S.long ? "hide them" : "show them", "lines over 200 characters (older than the writer's limit)",
          () => { S.long = !S.long; S.pageNo = 1; S.cursor = null; S.anchor = null; S.back = []; refresh(); }));
      }
      const p = S.page && Number.isFinite(S.page.hidden_progress) ? S.page.hidden_progress : 0;
      if (S.stream === "claude" && S.key && !S.all && p > 0) {
        kids.push(el("span", "small", p + " progress line" + (p === 1 ? "" : "s") + " hidden"));
        kids.push(button("Show all", "show every line, progress too", () => setAll(true)));
      }
      if (S.stream === "orch" && S.key) {
        kids.push(el("span", "small", S.notices ? "automatic notices shown" : "conversations an orchestrator wrote in"));
        kids.push(button(S.notices ? "hide automatic notices" : "show automatic notices",
          "conversations holding only automatic notices (heads-ups, reminders)", () => {
            S.notices = !S.notices; S.pageNo = 1; S.cursor = null; S.anchor = null; S.back = [];
            S.openThread = null; S.thread = null; refresh();
          }));
      }
      notice.replaceChildren(...kids);
    }
    function drawList() {
      const rows = [];
      if (S.error) rows.push(el("div", "lgerr", S.error));
      if (!S.stream || !S.key) {
        rows.push(el("div", "small lgempty", "Choose a repository from " + (S.stream ? "the " + STREAM_NAMES[S.stream] + " menu" : "a menu") + " above."));
      } else if (S.page && S.stream === "orch" && S.page.view === "threads") {
        if (Array.isArray(S.page.who)) rows.push(whoBox(S.page.who));
        S.page.lines.forEach((r) => { if (r && typeof r === "object") rows.push(...threadRow(r)); });
        if (!S.page.lines.length) rows.push(el("div", "small lgempty", "No conversations" + (S.pageNo > 1 ? " here." : " yet.")));
      } else if (S.page) {
        let day = null;
        S.page.lines.forEach((r, i) => {
          if (!r || typeof r !== "object") return;
          const d = r.too_long || r.bad ? day : dayOf(r.at);
          if (d && d !== day) { rows.push(el("div", "lgday", d)); day = d; }
          if (r.too_long) rows.push(el("div", "lgrow lgbad", "a line longer than 64 KB (not shown)"));
          else if (r.bad) rows.push(el("div", "lgrow lgbad", "unreadable line: " + str(r.text)));
          else rows.push(S.stream === "mast" ? mastRow(r, i) : S.stream === "orch" ? orchRow(r, i) : claudeRow(r));
        });
        if (!S.page.lines.length) rows.push(el("div", "small lgempty", "No lines" + (S.cursor || S.pageNo > 1 ? " here." : " yet.")));
      }
      list.replaceChildren(...rows);
      drawFoot();
    }
    function drawFoot() {
      const out = [];
      const pages = S.page && Number.isInteger(S.page.pages) ? Math.min(Math.max(S.page.pages, 1), PAGES_MAX) : 1;
      const older = S.page && typeof S.page.older === "string" && S.page.older ? S.page.older : null;
      if (S.cursor !== null) out.push(button("Newest", "back to the newest lines", () => { S.back = []; goPage(1, null); }));
      if (pages > 1 || S.pageNo > 1) {
        const pgr = el("nav", "pager lgpager");
        pgr.setAttribute("aria-label", "pages");
        const pb = (text, n, cls) => {
          const b = button(text, null, () => goPage(n), cls);
          if (n === null) { b.setAttribute("disabled", ""); return b; }
          return b;
        };
        pgr.append(pb("‹ Previous", S.pageNo > 1 ? S.pageNo - 1 : null, "pg pn"));
        for (const it of pagerItems(Math.min(S.pageNo, pages), pages)) {
          if (it === "…") { pgr.append(el("span", "gap", "…")); continue; }
          const b = pb(String(it), it, it === S.pageNo ? "pg on" : "pg");
          if (it === S.pageNo) b.setAttribute("aria-current", "page");
          pgr.append(b);
        }
        pgr.append(pb("Next ›", S.pageNo < pages ? S.pageNo + 1 : null, "pg pn"));
        out.push(pgr);
      }
      if (older) {
        out.push(button("Older ›", "the next " + pages * ((S.page && S.page.per_page) || 50) + " older lines", () => {
          S.back.push(S.cursor); goPage(1, older);
        }));
      }
      foot.replaceChildren(...out);
    }
    function draw() {
      drawMenus();
      drawAllBtn();
      const name = S.stream && S.key ? repoName(S.stream, S.key) : "";
      title.textContent = S.stream ? STREAM_NAMES[S.stream] + (name ? " · " + name : "") : "Log";
      const p = S.page;
      const skipped = p && Number.isFinite(p.skipped) && p.skipped > 0 ? ", " + p.skipped + " unreadable skipped" : "";
      const total = p ? (Number.isFinite(p.total) ? p.total : p.lines.length) : 0;
      const pages = p && Number.isInteger(p.pages) ? p.pages : 1;
      const unit = p && p.view === "threads" ? " conversation" + (total === 1 ? "" : "s") : " lines";
      status.textContent = p ? total + (p.older || p.more === true ? "+" : "") + unit + skipped + (pages > 1 ? ", page " + S.pageNo + " of " + pages : "")
        + (S.cursor ? " (older lines)" : "") : "";
      drawNotice();
      drawList();
    }

    // ---- shown / hidden
    function show(stream, key) {
      const s = validStream(stream) ? stream : null;
      const k = s && validKey(key) ? key : null;
      const changed = s !== S.stream || k !== S.key;
      const wasShown = S.shown;
      S.shown = true;
      if (changed && s !== S.stream) {               // another stream: its own level choices, filters reset
        levelOptions(s); level.value = ""; S.filters = Object.assign({}, S.filters, { level: "" });
      }
      const n = urlPage();                           // the page the address keeps (back / forward, a reload)
      const nt = s === "orch" && urlNotices();       // and the Orchestrators page's "show automatic notices"
      if (changed) {
        S.stream = s; S.key = k; S.cursor = null; S.anchor = null; S.back = []; S.pageNo = n; S.page = null; S.expanded.clear();
        S.openThread = null; S.thread = null; S.menu = null; S.pinned = false; S.notices = nt; draw();
      } else if (S.cursor === null && (n !== S.pageNo || nt !== S.notices)) {
        S.pageNo = n; S.notices = nt; refresh(); return;
      }
      if (changed || !wasShown) refresh();
    }
    function hide() { S.shown = false; S.seq++; clearTimer(); S.menu = null; S.pinned = false; paintMenus(); }
    doc.addEventListener("visibilitychange", () => {
      if (doc.hidden) clearTimer();
      else if (S.shown) refresh();
    });
    draw();
    return { host, show, hide, refresh, state: S };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = Object.assign({ createLogs }, LOGIC);
    return;
  }
  window.ccbLogs = Object.assign({ createLogs }, LOGIC);
})();

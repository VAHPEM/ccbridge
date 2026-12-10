/* ccbridge run board, Log tab (#/logs[/<stream>[/<repo key>]]): three streams on the left, "Claude" (the lines
   `ccbridge log` writes, orchestrator panes and workers), "Mast" (the Mast audit logs of --mast tasks, and a
   standalone ~/.mast/audit) and "Orchestrators" (every message between orchestrators, read-only: no input or send
   control here; keys "all", "app" and one per repo), each with its repos and today's line count; on the right the chosen repo's lines,
   newest first, PAGE lines per page ("Older" / "Newest"), filters level, source / by and text search (the server
   filters: GET /api/term/logs/<stream>/<key>?level=&by=&q=&cursor=, weblogs.py).

   Refresh: once when the tab is shown and when the page becomes visible again, then every POLL_MS (15 s, the
   Terminal tab's cadence) while the tab is shown, the page visible and the newest page open; nothing while hidden
   (the timer is cleared), and a Refresh button. Every value from the server is rendered as text (textContent):
   no HTML from data, no inline script (CSP scripts 'self'); links only #/logs routes built from validated ids.
   A Mast content field and a message's text show SHOW_MAX characters, the rest behind "expand". A message row:
   time, urgent mark, from -> to, a thread mark ("re <parent's sender>: <its first words>"), the text; system
   messages (from ccbridge) styled apart. A refresh sends the last ETag of each
   URL (If-None-Match): an unchanged answer is a 304 without a body and shows the kept one. */
(function () {
  "use strict";
  const STREAMS = ["claude", "mast", "orch"];
  const STREAM_NAMES = { claude: "Claude", mast: "Mast", orch: "Orchestrators" };
  const KEY_RE = /^(?:[0-9a-f]{12}|standalone|all|app)$/;
  const POLL_MS = 15000;
  const ETAGS_MAX = 32;                 // URLs whose last answer and ETag are kept (getJson)
  const SHOW_MAX = 300;
  const LEVELS = ["", "info", "warn", "error"];
  const ORCH_LEVELS = ["", "urgent"];
  function levelsOf(stream) { return stream === "orch" ? ORCH_LEVELS : LEVELS; }
  const FILTER_MAX = { by: 120, q: 200 };

  function validStream(s) { return typeof s === "string" && STREAMS.includes(s); }
  function validKey(k) { return typeof k === "string" && KEY_RE.test(k); }
  function str(v) { return v === null || v === undefined ? "" : String(v); }
  function logsHash(stream, key) {
    if (!validStream(stream)) return "#/logs";
    return "#/logs/" + stream + (validKey(key) ? "/" + key : "");
  }
  /** The page URL: fixed path from validated ids, every query value encoded. */
  function pageUrl(stream, key, cursor, f) {
    if (!validStream(stream) || !validKey(key)) return null;
    const q = [];
    const add = (k, v) => { if (v) q.push(k + "=" + encodeURIComponent(v)); };
    add("cursor", str(cursor).slice(0, 400));
    add("level", levelsOf(stream).includes(f && f.level) ? f.level : "");
    add("by", str(f && f.by).slice(0, FILTER_MAX.by));
    add("q", str(f && f.q).slice(0, FILTER_MAX.q));
    return "/api/term/logs/" + stream + "/" + key + (q.length ? "?" + q.join("&") : "");
  }
  function shortTime(at) {
    const m = /T(\d\d:\d\d:\d\d)/.exec(str(at));
    return m ? m[1] : str(at).slice(0, 19);
  }
  const OPEN_CMD = "ccbridge term open";       // fallback; a 401's "open" names the serving checkout's bin/ccbridge
  const OPEN_RE = /^[^\x00-\x1f\x7f-\x9f]{1,400} term open$/;    // as term_base.js: no control characters
  /** The Log tab's lock line for a 401 body: names the command that logs in (its "open", else OPEN_CMD). */
  function lockText(body) {
    const cmd = body && typeof body.open === "string" && OPEN_RE.test(body.open) ? body.open : OPEN_CMD;
    return "Locked: log in on the Terminal tab first (" + cmd + ").";
  }
  const LOGIC = { validStream, validKey, logsHash, pageUrl, shortTime, lockText, POLL_MS, SHOW_MAX, STREAMS, levelsOf };

  function createLogs(env) {
    const doc = env.document;
    const S = { stream: null, key: null, shown: false, timer: null, seq: 0, index: null, page: null, error: "",
      cursor: null, back: [], filters: { level: "", by: "", q: "" }, expanded: new Set(), fetches: 0, etags: new Map() };

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(parent, ...kids) { for (const k of kids) if (k) parent.append(k); return parent; }
    function button(text, title, fn) {
      const b = el("button", "btn lgbtn", text);
      b.setAttribute("type", "button");
      if (title) b.setAttribute("title", title);
      b.addEventListener("click", (e) => { if (e && e.preventDefault) e.preventDefault(); fn(); });
      return b;
    }

    // ---- the frame: built once; refreshes replace the side list and the line list only
    const host = el("div", "lg");
    const side = el("div", "side lgside");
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
      by.placeholder = stream === "orch" ? "from" : "source / by";
    }
    level.setAttribute("aria-label", "level");
    const by = el("input", "filter lgf");
    by.setAttribute("type", "search");
    by.setAttribute("aria-label", "source or by");
    by.placeholder = "source / by";
    const q = el("input", "filter lgf");
    q.setAttribute("type", "search");
    q.setAttribute("aria-label", "search");
    q.placeholder = "search";
    levelOptions(null);
    const refreshBtn = button("Refresh", "refresh now", () => refresh());
    const status = el("span", "small lgstatus");
    add(head, title, level, by, q, el("span", "sp"), status, refreshBtn);
    const list = el("div", "lglist");
    const foot = el("div", "lgfoot");
    add(main, head, list, foot);
    add(host, side, main);
    function setFilters() {
      const f = { level: levelsOf(S.stream).includes(level.value) ? level.value : "", by: str(by.value).slice(0, FILTER_MAX.by),
        q: str(q.value).slice(0, FILTER_MAX.q) };
      if (f.level === S.filters.level && f.by === S.filters.by && f.q === S.filters.q) return;
      S.filters = f;
      S.cursor = null; S.back = [];
      refresh();
    }
    level.addEventListener("change", setFilters);
    by.addEventListener("change", setFilters);
    q.addEventListener("change", setFilters);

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
    async function refresh() {
      clearTimer();
      if (!S.shown || doc.hidden) return;                  // hidden: read once the page is visible (visibilitychange)
      const seq = ++S.seq;
      const url = pageUrl(S.stream, S.key, S.cursor, S.filters);
      status.textContent = "loading…";
      try {
        const [ix, pg] = await Promise.all([getJson("/api/term/logs"), url ? getJson(url) : Promise.resolve(null)]);
        if (seq !== S.seq) return;                         // a newer refresh (another repo, filter, page) won
        S.error = "";
        if (ix.status === 200 && ix.body && Array.isArray(ix.body.streams)) S.index = ix.body;
        else S.error = failText(ix.status, ix.body);
        if (pg) {
          if (pg.status === 200 && pg.body && Array.isArray(pg.body.lines)) S.page = pg.body;
          else { S.page = null; S.error = failText(pg.status, pg.body); }
        } else S.page = null;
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
      if (S.shown && !doc.hidden && S.cursor === null) S.timer = env.setTimeout(() => { S.timer = null; refresh(); }, POLL_MS);
    }

    // ---- drawing (text only)
    function drawSide() {
      const out = [];
      const streams = S.index && Array.isArray(S.index.streams) ? S.index.streams : [];
      for (const id of STREAMS) {
        const s = streams.find((x) => x && x.id === id) || { repos: [] };
        out.push(el("h4", null, STREAM_NAMES[id]));
        const repos = Array.isArray(s.repos) ? s.repos.filter((r) => r && validKey(r.key)) : [];
        if (!repos.length) out.push(el("div", "small lgnone", "no logs yet"));
        for (const r of repos) {
          const a = el("a", id === S.stream && r.key === S.key ? "on" : null);
          a.setAttribute("href", logsHash(id, r.key));
          a.setAttribute("title", str(r.name));
          const n = Number.isFinite(r.today) ? String(r.today) + (r.more ? "+" : "") : "";
          const cnt = el("span", "n", n);
          if (n) cnt.setAttribute("title", "lines today");
          add(a, el("span", "t", str(r.name) || r.key), cnt);
          out.push(a);
        }
      }
      side.replaceChildren(...out);
    }
    function kv(k, v) { return el("span", "lgkv", k + "=" + v); }
    function claudeRow(r) {
      const row = el("div", "lgrow lgc lv-" + (LEVELS.includes(r.level) ? r.level || "info" : "info"));
      const t = el("span", "lgt", shortTime(r.at));
      t.setAttribute("title", str(r.at));
      add(row, t, el("span", "lglv", str(r.level)), el("span", "lgsrc", str(r.source)), el("span", "lgby", str(r.by)),
        el("span", "lgmsg", str(r.msg)));
      return row;
    }
    function mastRow(r, i) {
      const row = el("div", "lgrow lv-" + (LEVELS.includes(r.level) ? r.level || "info" : "info"));
      const t = el("span", "lgt", shortTime(r.at));
      t.setAttribute("title", str(r.at));
      const body = el("span", "lgmsg");
      for (const [k, label] of [["where", "where"], ["decision", "decision"], ["sizes", "sizes"],
        ["findings", "findings"], ["session", "session"]]) {
        if (str(r[k])) body.append(kv(label, str(r[k])));
      }
      for (const pair of [].concat(Array.isArray(r.fields) ? r.fields : [], Array.isArray(r.extra) ? r.extra : [])) {
        if (Array.isArray(pair) && pair.length === 2) body.append(kv(str(pair[0]), str(pair[1])));
      }
      if (typeof r.content === "string") {
        const id = [str(r.session), str(r.at), str(r.event), i].join("|");
        const open = S.expanded.has(id);
        const c = el("span", "lgcontent", open || r.content.length <= SHOW_MAX ? r.content : r.content.slice(0, SHOW_MAX) + "…");
        body.append(kv("content", ""), c);
        if (r.content.length > SHOW_MAX) {
          body.append(button(open ? "collapse" : "expand", "the whole content field", () => {
            if (S.expanded.has(id)) S.expanded.delete(id); else S.expanded.add(id);
            drawList();
          }));
        }
      }
      add(row, t, el("span", "lglv", str(r.event)), body);
      return row;
    }
    /** One message between orchestrators: every field as text; the text clamped to SHOW_MAX behind "expand". */
    function orchRow(r, i) {
      const sys = r.kind === "system";
      const row = el("div", "lgrow lgo" + (sys ? " lgsys" : "") + (r.urgent === true ? " lgurg" : ""));
      const t = el("span", "lgt", shortTime(r.at));
      t.setAttribute("title", str(r.at));
      const to = Array.isArray(r.to) ? r.to.map(str).join(", ") + (r.more_to > 0 ? " +" + Number(r.more_to) : "") : "";
      const body = el("span", "lgmsg");
      const hd = el("span", "lgwho");
      add(hd, r.urgent === true ? el("span", "lgmark", "URGENT") : null, sys ? el("span", "lgmark", "system") : null,
        el("span", "lgfrom", str(r.from)), el("span", "lgarrow", " → "), el("span", "lgto", to));
      body.append(hd);
      if (typeof r.re === "string" && r.re) {
        const re = el("span", "lgre", "↳ re " + (typeof r.re_text === "string"
          ? str(r.re_from) + ": " + r.re_text : r.re));
        re.setAttribute("title", r.re);
        body.append(re);
      }
      const text = str(r.text);
      const id = str(r.id) + "|" + i;
      const open = S.expanded.has(id);
      body.append(el("span", "lgtext", open || text.length <= SHOW_MAX ? text : text.slice(0, SHOW_MAX) + "…"));
      if (text.length > SHOW_MAX) {
        body.append(button(open ? "collapse" : "expand", "the whole message", () => {
          if (S.expanded.has(id)) S.expanded.delete(id); else S.expanded.add(id);
          drawList();
        }));
      }
      add(row, t, body);
      return row;
    }
    function drawList() {
      const rows = [];
      if (S.error) rows.push(el("div", "lgerr", S.error));
      if (!S.stream || !S.key) rows.push(el("div", "small lgempty", "Choose a repository on the left."));
      else if (S.page) {
        const lines = S.page.lines;
        lines.forEach((r, i) => {
          if (!r || typeof r !== "object") return;
          if (r.too_long) rows.push(el("div", "lgrow lgbad", "a line longer than 64 KB (not shown)"));
          else if (r.bad) rows.push(el("div", "lgrow lgbad", "unreadable line: " + str(r.text)));
          else rows.push(S.stream === "mast" ? mastRow(r, i) : S.stream === "orch" ? orchRow(r, i) : claudeRow(r));
        });
        if (!lines.length) rows.push(el("div", "small lgempty", "No lines" + (S.cursor ? " here." : " yet.")));
      }
      list.replaceChildren(...rows);
      const nav = [];
      if (S.cursor !== null) nav.push(button("Newest", "back to the newest lines", () => { S.cursor = null; S.back = []; refresh(); }));
      if (S.page && typeof S.page.older === "string" && S.page.older) {
        const older = S.page.older;
        nav.push(button("Older", "the next " + (S.page.lines.length || "") + " older lines", () => {
          S.back.push(S.cursor); S.cursor = older; refresh();
        }));
      }
      foot.replaceChildren(...nav);
    }
    function draw() {
      drawSide();
      const name = S.page && typeof S.page.name === "string" ? S.page.name : "";
      title.textContent = S.stream ? STREAM_NAMES[S.stream] + (name ? " · " + name : "") : "Log";
      const skipped = S.page && Number.isFinite(S.page.skipped) && S.page.skipped > 0 ? ", " + S.page.skipped + " unreadable skipped" : "";
      status.textContent = S.page ? S.page.lines.length + " lines" + skipped + (S.cursor ? " (older page)" : "") : "";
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
      if (changed) { S.stream = s; S.key = k; S.cursor = null; S.back = []; S.page = null; S.expanded.clear(); draw(); }
      if (changed || !wasShown) refresh();
    }
    function hide() { S.shown = false; S.seq++; clearTimer(); }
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

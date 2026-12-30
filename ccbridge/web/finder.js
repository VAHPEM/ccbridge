/* ccbridge board, Ctrl K: window.Finder = {open(), close()}. Finds a page, repository, plan, task or review by name, short name
   (P2, "P2 T3", ccbridge P2.T3) or id, by keyboard alone: arrows, Enter, Escape. Reads /api/runs-delta.json when it opens (only
   what changed since the last time) and searches in memory: one pass over the index, at most `SHOWN` rows drawn, so 1,500 tasks
   make no pause. Every text goes in with textContent, every link through safeHref; Enter clicks the row's link, so the shell
   follows it like any other. In a terminal Ctrl K stays the shell's own key. Styles: finder.css.
   Under node: `create(env)`, `indexOf`, `search` for the tests. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  if (node) { require("./board_data.js"); require("./board_model.js"); }
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const R = node ? require("./redraw.js") : window.ccbRedraw;
  const { stripTitle, statusWord, routeHash, runRoute, safeHref } = B;
  const RUNS = "/api/runs-delta.json", SHOWN = 50, QUERY_MAX = 200;
  const PAGES = [["Home", "#/"], ["Plans", "#/plans"], ["Terminal", "#/terminal"], ["Eureka", "#/eureka"], ["Map", "#/map"], ["Machine", "#/machine"]];
  const KIND = { page: 3, repository: 2, plan: 1.5, task: 0.5, review: 0 };

  // ---- pure: the index and the search
  /** Lower case without accents, so "luu tru" finds "Lưu trữ". */
  const plain = (s) => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/gi, "d").toLowerCase();
  function entry(kind, name, href, more) {
    const e = Object.assign({ kind, name, href, ref: "", id: "", project: "", state: "", open: false }, more);
    e.key = kind + ":" + (e.id || href);
    e.low = plain(name);
    e.refLow = e.ref.toLowerCase();
    e.parts = e.refLow ? e.refLow.split(".") : [];
    e.idLow = e.id.toLowerCase();
    e.projectLow = plain(e.project);
    return e;
  }
  /** Everything that can be found; the runs keep the server's order (newest first). */
  function indexOf(n) {
    const out = PAGES.map(([name, href]) => entry("page", name, href)), seen = new Set();
    if (!n) return out;
    for (const r of n.repos.concat((n.usage && n.usage.others) || [])) {
      if (!r.project || seen.has(r.project)) continue;
      seen.add(r.project);
      out.push(entry("repository", r.project, routeHash({ view: "repo", project: r.project, tab: "runs" }), { state: r.running ? r.running + " running" : "" }));
    }
    const byId = new Map(n.runs.map((r) => [r.id, r]));
    for (const r of n.runs) {
      const of = /^Review (\S+)$/.exec(r.title || ""), read = of && byId.get(of[1]);                  // a review is a task that names the one it reads
      const kind = r.kind === "plan" ? "plan" : of || r.kind === "review" || /\.R\d+$/i.test(r.ref || "") ? "review" : "task";
      const state = kind === "plan" && r.status === "plan" ? "open" : statusWord(r);
      out.push(entry(kind, read ? "Review of " + stripTitle(read.title) : stripTitle(r.title) || r.id, runRoute(r), { ref: r.ref || "", id: r.id, project: r.project || "", state, open: !!r.open }));
    }
    return out;
  }
  /** The query as words; a short name written together (P2.T3, p2t3, "P2 · T3") becomes its parts. */
  function tokens(q) {
    return plain(q).replace(/·/g, " ").split(/\s+/).filter(Boolean).flatMap((w) => {
      const m = /^(p\d+|req-\d+)?[.]?(t\d+)?[.]?(r\d+)?$/.exec(w);
      return m ? m.slice(1).filter(Boolean) : [w];
    });
  }
  const isPart = (w) => /^(?:[ptr]\d+|req-\d+)$/.test(w);
  const wordStart = (hay, w) => { for (let i = hay.indexOf(w); i >= 0; i = hay.indexOf(w, i + 1)) if (i === 0 || !/[a-z0-9]/.test(hay[i - 1])) return true; return false; };
  function score(e, words, whole, ref) {
    let s = 0;
    for (const w of words) {
      if (e.parts.includes(w)) s += 10;
      else if (isPart(w)) { if (!wordStart(e.low, w) && e.idLow !== w) return 0; s += 2; }     // P2 is not P21
      else if (wordStart(e.low, w)) s += 6;
      else if (e.low.includes(w)) s += 4;
      else if (e.projectLow.includes(w)) s += 3;
      else if (e.idLow.includes(w)) s += 2;
      else return 0;
    }
    if (ref && e.refLow === ref) s += 30;
    if (e.idLow && e.idLow === whole) s += 100;
    if (e.low === whole) s += 20; else if (e.low.startsWith(whole)) s += 5;
    return s + KIND[e.kind] + (e.open ? 1 : 0);
  }
  /** -> {rows (at most `most`), total}, the best first; nothing typed: the pages, the open plans, what runs, then repositories. */
  function search(index, query, most) {
    const words = tokens(query);
    if (!words.length) {
      const first = (e) => (e.kind === "page" ? 0 : e.kind === "plan" && e.open ? 1 : e.open && e.kind === "task" ? 2 : e.kind === "repository" ? 3 : 9);
      const rows = [0, 1, 2, 3].flatMap((k) => index.filter((e) => first(e) === k));
      return { rows: rows.slice(0, most), total: rows.length };
    }
    const whole = plain(query).trim(), ref = words.filter(isPart).join("."), hits = [];
    index.forEach((e, i) => { const s = score(e, words, whole, ref); if (s) hits.push([s, i, e]); });
    hits.sort((a, b) => b[0] - a[0] || a[1] - b[1]);
    return { rows: hits.slice(0, most).map((h) => h[2]), total: hits.length };
  }

  function create(env) {
    const doc = env.document, hold = R.holdOf(env);
    let held = null, memory = null, index = indexOf(null), known = false;      // kept from one opening to the next
    let F = null, reading = false;

    function el(tag, cls, text) { const e = doc.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; }
    function attr(e, o) { for (const k of Object.keys(o)) e.setAttribute(k, String(o[k])); return e; }

    async function get(whole) {
      const h = whole ? null : held;
      const res = await env.fetch(RUNS + (h ? "?since=" + encodeURIComponent(h.version) : ""), { headers: h ? { "If-None-Match": '"' + h.version + '"' } : {},
        cache: "no-store", credentials: "same-origin", redirect: "error" });
      if (res.status === 304 && h) return;
      if (res.status !== 200) throw new Error("HTTP " + res.status);
      const text = await res.text();
      let next, n;
      try { next = B.applyDelta(h, JSON.parse(text)); n = B.normalizeRuns(next.doc, memory); } catch (e) { if (!h) throw e; return get(true); }
      held = next; memory = n.memory; index = indexOf(n);
    }
    async function read() {
      if (reading) return;
      reading = true;
      let bad = false;
      try { await get(false); known = true; } catch (e) { bad = true; }
      reading = false;
      if (F) { F.bad = bad; news(); }
    }

    function news() { if (F && !hold(F.list, news)) find(true); }
    function find(keep) {
      const was = keep && F.rows[F.at] ? F.rows[F.at].key : null;
      const got = search(index, F.input.value.slice(0, QUERY_MAX), SHOWN);
      F.rows = got.rows;
      F.at = Math.max(0, F.rows.findIndex((e) => e.key === was));
      F.links = F.rows.map(row);
      F.list.replaceChildren(...F.links);
      const n = got.total, more = n - F.rows.length;
      F.say.textContent = F.bad ? "The board's server does not answer; " + (known ? "this may be old." : "only the pages can be found now.") : !known ? "Reading the plans and tasks…"
        : !n ? "Nothing has this name, short name or id." : more > 0 ? "The first " + F.rows.length + " of " + n + ". Type more to narrow it." : n + (n === 1 ? " result" : " results");
      point();
    }
    function row(e, i) {
      const a = attr(el("a", "fi-row"), { id: "fi-" + i, role: "option", tabindex: -1, "aria-selected": false, title: e.id || e.name });
      if (safeHref(e.href)) a.setAttribute("href", e.href);
      const name = el("span", "fi-name");
      name.append(el("span", "", e.name));
      const small = [e.project, e.id].filter(Boolean).join(" · ");
      if (small) name.append(el("small", "", small));
      a.append(el("span", "fi-kind", e.kind), el("span", "fi-ref", e.ref.replace(/\./g, " · ")), name, el("span", "fi-state", e.state));
      a.addEventListener("mousemove", () => { if (F && F.at !== i) { F.at = i; point(true); } });
      a.addEventListener("click", (ev) => { if (!(ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || (ev.button || 0) !== 0)) env.setTimeout(close, 0); });   // after the link is followed
      return a;
    }
    function point(still) {
      F.links.forEach((a, i) => { const on = i === F.at; if ((a.getAttribute("aria-selected") === "true") !== on) a.setAttribute("aria-selected", on); });
      const a = F.links[F.at];
      if (!a) { F.input.removeAttribute("aria-activedescendant"); return; }
      F.input.setAttribute("aria-activedescendant", a.id);
      if (!still && a.scrollIntoView) a.scrollIntoView({ block: "nearest" });
    }
    function key(ev) {
      if (ev.isComposing || ev.keyCode === 229) return;                          // an input method is still writing the word
      const step = ev.key === "ArrowDown" ? 1 : ev.key === "ArrowUp" ? -1 : 0, n = F.rows.length;
      if (step) { if (n) { F.at = (F.at + step + n) % n; point(); } }
      else if (ev.key === "Enter") { const a = F.links[F.at]; if (a) a.click(); }
      else if (ev.key === "Escape") close();
      else if (ev.key !== "Tab") return;                                         // Tab: the field is the only stop
      ev.preventDefault();
      ev.stopPropagation();
    }

    function open() {
      if (F) { F.input.focus(); return; }
      const back = el("div", "fi-back"), box = attr(el("div", "fi"), { role: "dialog", "aria-modal": true, "aria-label": "Find" });
      const input = attr(el("input", "fi-in"), { type: "text", role: "combobox", "aria-expanded": true, "aria-controls": "fi-list", "aria-autocomplete": "list", "aria-label": "Find a plan, task or repository",
        placeholder: "Find a plan, task or repository", autocomplete: "off", autocapitalize: "off", spellcheck: false, enterkeyhint: "go" });
      const list = attr(el("div", "fi-list"), { id: "fi-list", role: "listbox", "aria-label": "Results" });
      const say = attr(el("p", "fi-say"), { role: "status" });
      F = { back, input, list, say, rows: [], links: [], at: 0, bad: false, from: doc.activeElement };
      box.append(input, list, say);
      back.append(box);
      input.addEventListener("input", () => find(false));
      input.addEventListener("keydown", key);
      back.addEventListener("mousedown", (ev) => { if (ev.target === back) { ev.preventDefault(); close(); } else if (ev.target !== input) ev.preventDefault(); });   // the focus stays in the field
      doc.body.append(back);
      find(false);
      input.focus();
      read();
    }
    function close() {
      if (!F) return;
      const { back, from } = F;
      F = null;
      back.remove();
      if (from && from.isConnected && from.focus) from.focus({ preventScroll: true });
    }
    /** Ctrl K (Cmd K) anywhere on the board but in a terminal, where it cuts the line. */
    function onKey(ev) {
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || ev.shiftKey || String(ev.key).toLowerCase() !== "k") return;
      if (!F && ev.ctrlKey && ev.target && ev.target.closest && ev.target.closest(".xterm")) return;
      ev.preventDefault();
      ev.stopPropagation();                                                      // the page's own Ctrl K (its filter) must not take the focus
      if (F) close(); else open();
    }
    return { open, close, onKey };
  }

  if (node) { module.exports = { create, indexOf, search, tokens }; return; }
  const finder = create({ document, fetch: window.ccbTransport.request, setTimeout: window.setTimeout.bind(window),
    clearTimeout: window.clearTimeout.bind(window) });
  document.addEventListener("keydown", finder.onKey, true);           // before every other handler
  window.Finder = { open: finder.open, close: finder.close };
})();

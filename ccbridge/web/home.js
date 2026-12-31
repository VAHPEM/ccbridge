/* Home (#/): machine tiles, plans, machine and work on one time axis, what needs Ve, what ended, what runs. Reads
   /api/home.json (every 3 s) and /api/machine.json?range= (10 s, 30 s for the long ranges) while it is on the page and
   no longer; either may fail without the other. The machine's numbers of the last second come through env.live
   (machine_live.js), laid over machine.json's. The words and numbers come from home_model.js; this file only draws.
   Every text from the data goes in with textContent / setAttribute, every link through B.safeHref. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const R = node ? require("./redraw.js") : window.ccbRedraw;
  const M = node ? require("./home_model.js") : window.ccbHomeModel;
  const { str, num, isObj, fmtTokens, safeHref } = B;
  const HOME_MS = 3000, MACHINE_MS = 10000, MACHINE_SLOW_MS = 30000, MAX_WAIT_MS = 30000;
  const SVG = "http://www.w3.org/2000/svg";
  const REPOS = 6;

  function createHome(env) {
    const doc = env.document;
    const nowS = () => (env.now ? env.now() : Date.now()) / 1000;
    const S = { on: false, range: "2h", home: null, homeText: "", homeErr: "", machine: null, machineErr: "", plan: null, cross: null,
      runs: { home: { timer: null, gen: 0, errors: 0, etag: null }, machine: { timer: null, gen: 0, errors: 0, etag: null } },
      sigs: new Map(), hits: [], hit: -1, copied: null,
      ask: { open: null, drafts: new Map(), forms: new Map(), sent: new Set(), sending: null, said: "", composing: false, at: null, turn: 0, fresh: false, hold: false } };

    const live = env.live || null, mark = live ? live.mark() : null;
    let unwatch = null, returns = 0;

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(p, ...kids) { for (const k of kids) if (k) p.append(k); return p; }
    function attr(e, o) { for (const k of Object.keys(o)) if (o[k] !== null) e.setAttribute(k, o[k]); return e; }
    function link(href, cls) { const a = el(safeHref(href) ? "a" : "span", cls); if (safeHref(href)) a.setAttribute("href", href); return a; }
    function svg(tag, o) { return attr(doc.createElementNS(SVG, tag), o); }
    const pc = (x) => x.toFixed(2) + "%";
    const deco = (cls) => attr(el("span", cls), { "aria-hidden": "true" });

    // ---- the frame: built once; each part is redrawn only when what it shows changed
    const host = el("div", "home"), hold = R.holdOf(env);
    function panel(name, title) {
      const sec = attr(el("section", "hp hp-" + name), { "aria-label": title });
      const note = el("span", "hnote"), body = el("div", "hbody");
      add(sec, add(el("div", "hhead"), el("h2", null, title), note), body);
      return { sec, note, body };
    }
    const tiles = attr(el("section", "htiles"), { "aria-label": "Now" });
    const say = attr(el("div", "hsay hidden"), { role: "status" });
    const P = { plans: panel("plans", "Plans"), lanes: panel("lanes", "Machine and work, one time axis"), needs: panel("needs", "Needs you"),
      done: panel("done", "Just finished"), work: panel("work", "Working now"), merges: panel("merges", "Next merges"), repos: panel("repos", "Repositories") };
    const charts = el("div", "hcharts"), axis = el("div", "hlane haxis"), pick = el("div", "hpick"), tasks = el("div", "htasks");
    add(P.lanes.body, charts, axis, pick, tasks);
    attr(P.lanes.body, { tabindex: "0", role: "group", "aria-label": "Charts and tasks on one time axis. Left and right arrow keys move the marker, Escape ends it." });
    const read = attr(el("span", "hread"), { role: "status" });
    P.lanes.sec.childNodes[0].append(read);
    P.lanes.note.textContent = "Move over a chart: every lane shows the same minute.";
    const side = add(el("aside", "haside"), P.needs.sec, P.done.sec, P.work.sec, P.merges.sec, P.repos.sec), waits = env.approvals ? env.approvals.create(Object.assign({}, env, { changed: () => again("home") })) : null;
    add(host, tiles, say, add(el("div", "hcols"), add(el("div", "hmain"), P.plans.sec, P.lanes.sec), side));

    /** Redraw `box` when `sig` changed; the focus stays on the same item (its data-k), a scrolled list where it was. */
    function part(name, box, sig, build) {
      const t = JSON.stringify(sig);
      if (S.sigs.get(name) === t) return;
      S.sigs.set(name, t);
      const f = doc.activeElement, key = f && f !== box && f.getAttribute && box.contains(f) ? f.getAttribute("data-k") : null;
      const top = box.scrollTop;
      box.replaceChildren(...build().filter(Boolean));
      box.scrollTop = top;
      if (key) { const to = Array.from(box.querySelectorAll(".hk")).find((e) => e.getAttribute("data-k") === key); if (to) to.focus(); }
    }
    const keyed = (e, k) => { e.setAttribute("data-k", k); e.className += " hk"; return e; };
    const none = (t) => el("div", "hnone", t);
    const wait = () => none(S.homeErr || "Loading…");

    function put(e, t, tip) {
      if (e.textContent !== t) e.textContent = t;
      if (tip && e.getAttribute("title") !== t) e.setAttribute("title", t);
    }

    // ---- parts
    function paintTiles(m, now) {
      const ts = M.tiles(m, S.home, now);
      part("tiles", tiles, ts.map((t) => [t.id, t.tone, t.w || 0]), () => ts.map((t) => {
        return add(el("div", "htile"), el("div", "htn"), add(el("div", "htv"), el("b", t.w ? "w" + t.w : null), el("span")), add(deco("hbar"), el("i", "f-" + t.tone)), el("div", "htnote"));
      }));
      ts.forEach((t, i) => {                             // in place: only the figures change, no tile moves
        const [name, v, bar, note] = tiles.childNodes[i].childNodes;
        put(name, t.name, true); put(v.childNodes[0], t.value); put(v.childNodes[1], t.unit); put(note, t.note, true);
        bar.childNodes[0].style.width = pc(t.fill);
      });
      tiles.style.setProperty("--n", String(ts.length));
      // no plans yet: the parts say it themselves (wait); after a good read only this line tells that they are old
      const text = [S.home ? S.homeErr : "", S.machine || S.machineErr ? m.error : ""].filter(Boolean).join(" ");
      if (say.textContent !== text) say.textContent = text;
      say.className = text ? "hsay" : "hsay hidden";
    }
    function cells(p) {
      const words = M.cellWords(p.tasks);
      return add(attr(el("span", "hcells"), { role: "img", "aria-label": words || "no task yet", title: words || "no task yet" }),
        ...p.tasks.map((t) => el("i", "s-" + t.state)));
    }
    function paintPlans(plans, now) {
      const rows = plans.map((p) => [p, M.planWhen(p, now)]);
      part("plans", P.plans.body, [!S.home, S.homeErr && !S.home, rows.map(([p, w]) => [p.id, p.title, M.planSub(p), p.state, p.asks, p.now, w, p.done, p.total, p.tasks.map((t) => t.state)])],
        () => (!S.home ? [wait()] : !plans.length ? [none("No plan is open.")] : rows.map(([p, w]) => keyed(add(link(p.link, "hplan"),
          add(el("span", "hpn"), attr(el("b", null, p.title), { title: p.title }), attr(el("small", null, M.planSub(p)), { title: M.planSub(p) })),
          add(el("span", "hpp"), cells(p), attr(el("span", "hnow", p.now), { title: p.now })),
          el("span", "hnum", p.done + " of " + p.total), el("span", "hwhen", w),
          add(el("span", "hst p-" + p.state), deco("hdot"), el("span", null, M.planWord(p)))), p.id))));
      part("plansnote", P.plans.note, [!S.home, plans.length > 0], () => (plans.length ? legend([["s-done", "done"], ["s-review", "in review"], ["s-merge", "to merge"],
        ["s-working", "working"], ["s-needs_you", "needs you"], ["s-waiting", "waiting"]]) : []));
    }
    function legend(items) { return items.map(([cls, word]) => add(el("span", "hkey"), deco(cls), el("span", null, word))); }

    function paintLanes(m, plans, now) {
      const [t0, t1] = M.span(S.range, now);
      S.axis = { t0, t1, m, lanes: M.lanes(m, live ? (k, max) => live.hold(S.range + k, max) : null) };
      const t = S.axis;
      part("charts", charts, [S.range, Math.round(now / 10), S.machine && S.machine.at, m.ok, m.step, live ? t.lanes.map((l) => [l.max, l.lines.map((x) => x.pts[x.pts.length - 1])]) : 0], () => t.lanes.map((l) => {
        const paths = l.lines.map((x) => M.path(x.pts, t0, t1, l.max, m.step));
        const g = svg("svg", { viewBox: "0 0 1000 100", preserveAspectRatio: "none", role: "img", "aria-label": l.name + ", " + (paths.some((p) => p.line) ? "scale 0 to " + l.max + " " + l.unit : "no data") });
        g.append(svg("path", { d: "M0 0H1000M0 50H1000M0 100H1000", class: "hgrid" }));
        l.lines.forEach((x, i) => {
          if (!paths[i].line) return;
          if (i === 0) g.append(svg("path", { d: paths[i].area, class: "harea k-" + x.tone }));
          g.append(svg("path", { d: paths[i].line, class: "hline k-" + x.tone }));
        });
        const keys = add(el("div", "hln"), el("div", "hlname", l.name),
          ...l.lines.map((x) => add(el("div", "hkey"), deco("hdash f-" + x.tone), el("span", null, x.label))));
        const vals = attr(el("div", "hvals"), { "data-k": l.id });
        for (const x of l.lines) vals.append(el("div", "v-" + x.tone));
        return add(el("div", "hlane hchart"), keys, add(el("div", "hplot"), g, paths.some((p) => p.line) ? el("span", "hmax", l.max + " " + l.unit) : null,
          paths.some((p) => p.line) ? null : el("span", "hempty", "no data"), deco("hcross")), vals);
      }));
      charts.className = t.lanes.some((l) => l.lines.some((x) => x.pts.length)) ? "hcharts" : "hcharts off";
      const tk = M.ticks(t0, t1);
      part("axis", axis, tk.map((x) => [x.text, x.x.toFixed(1)]), () => [el("div"), add(el("div", "hplot"), ...tk.map((x) => {
        const s = el("span", x.x < 3 ? "first" : x.x > 97 ? "last" : null, x.text);
        s.style.left = pc(x.x);
        return s;
      })), el("div")]);
      const p = M.lanePlan(plans, S.plan, t0);
      part("pick", pick, [p && p.id, plans.map((x) => [x.id, x.title, x.short])], () => (!p ? [] : [plans.length > 1 ? picker(plans, p)
        : add(link(p.link, "hpt"), el("span", null, planName(p)))].concat(legend([["k work", "working"], ["k review", "in review"], ["k wait", "waiting"], ["k merged", "merged"]]))));
      const rows = p ? M.startedFirst(p.tasks).map((x) => [x, M.row(x, t0, t1)]) : [];
      part("tasks", tasks, [!S.home, p && p.id, rows.map(([x, r]) => [x.id, x.ref, x.title, x.state, x.why, r])], () => (!S.home ? [wait()] : !p ? [none("No plan is open: its tasks would show here.")]
        : rows.map(([x, r]) => taskRow(x, r))));
      cross();
    }
    const planName = (p) => (p.short ? p.short + ": " : "") + p.title;
    function picker(plans, p) {
      const s = keyed(attr(el("select", "hsel"), { "aria-label": "Plan whose tasks are shown" }), "pick");
      for (const x of plans) add(s, attr(el("option", null, planName(x)), { value: x.id }));
      s.value = p.id;
      s.addEventListener("change", () => { S.plan = s.value; paint(); });
      return s;
    }
    function taskRow(x, r) {
      const plot = el("div", "hplot");
      if (r.width > 0) { const l = deco("hthin"); l.style.left = pc(r.from); l.style.width = pc(r.width); plot.append(l); }
      for (const b of r.bars) {
        const e = attr(el("span", "hb " + b.kind), { title: b.tip });
        e.style.left = pc(b.x); e.style.width = "max(4px, " + pc(b.w) + ")";
        plot.append(e);
      }
      if (r.merged !== null) { const e = attr(el("span", "hmerged"), { title: x.why }); e.style.left = pc(r.merged); plot.append(e); }
      plot.append(deco("hcross"));
      return add(el("div", "hlane htask"), attr(add(keyed(link(x.link, "htl"), "t:" + (x.id || x.ref)), el("b", null, x.ref), el("span", null, x.title)), { title: x.title }),
        plot, attr(el("div", "hstate s-" + x.state, x.why), { title: x.why }));
    }

    // ---- the shared marker: one place (0..1 of the axis), every lane shows it; none: the newest value
    function cross() {
      const a = S.axis;
      if (!a) return;
      const at = S.cross === null ? a.t1 : a.t0 + S.cross * (a.t1 - a.t0);
      host.style.setProperty("--x", pc((S.cross === null ? 1 : S.cross) * 100));
      const text = (S.cross === null ? "now, " : "") + M.clock(at, a.t1);
      if (read.textContent !== text) read.textContent = text;
      Array.from(charts.querySelectorAll(".hvals")).forEach((v) => {
        const l = a.lanes.find((x) => x.id === v.getAttribute("data-k"));
        if (l) l.lines.forEach((x, i) => {
          const n = S.cross === null ? (x.pts.length ? M.at(x.pts, x.pts[x.pts.length - 1][0], a.m.step) : null) : M.at(x.pts, at, a.m.step);
          const tx = n === null ? M.DASH : n.toFixed(l.digits) + " " + l.unit;
          if (v.childNodes[i] && v.childNodes[i].textContent !== tx) v.childNodes[i].textContent = tx;
        });
      });
    }
    function setCross(x) { S.cross = x === null ? null : Math.max(0, Math.min(1, x)); cross(); }
    P.lanes.body.addEventListener("pointermove", (e) => {
      const c = charts.querySelectorAll(".hplot")[0];
      if (!c) return;
      const r = c.getBoundingClientRect(), x = (e.clientX - r.left) / r.width;
      setCross(x >= 0 && x <= 1 ? x : null);
    });
    P.lanes.body.addEventListener("pointerleave", () => setCross(null));
    P.lanes.body.addEventListener("keydown", (e) => {
      if (e.target !== P.lanes.body) return;
      const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (step) setCross((S.cross === null ? 1 : S.cross) + step / 120);
      else if (e.key === "Escape" && S.cross !== null) setCross(null);
      else return;
      e.preventDefault();
    });

    // ---- the right column
    // Ve's questions (`ask`: one of the queue): one is open at a time, first the oldest; only its "Send" sends. What is chosen or
    // half written lies in S.ask.drafts, and the form's own elements are kept, so a redraw takes nothing away.
    const A = S.ask, KEEP = "ccbAskDrafts", HOLD = 1000;      // ms, longer than a double click
    const draft = (id) => A.drafts.get(id) || { choice: [], words: "" };
    function readDrafts() {
      try {
        const d = JSON.parse(env.keep.getItem(KEEP));
        for (const id of Object.keys(d)) A.drafts.set(id, { choice: (Array.isArray(d[id].choice) ? d[id].choice : []).filter((c) => str(c)), words: str(d[id].words) });
      } catch (e) { /* nothing kept, or no store: the drafts live as long as the page */ }
    }
    if (env.keep) readDrafts();
    function setDraft(id, d) {
      if (d && (d.choice.length || d.words)) A.drafts.set(id, d); else A.drafts.delete(id);
      try { if (env.keep) env.keep.setItem(KEEP, JSON.stringify(Object.fromEntries(A.drafts))); } catch (e) { /* as above */ }
    }
    /** The questions as they are now: what was sent is hidden until the board leaves it out itself; drafts of gone ones go. */
    function heard(rows) {
      const ids = new Set(rows.filter((x) => isObj(x.ask)).map((x) => x.id));
      for (const id of A.sent) if (!ids.has(id)) A.sent.delete(id);
      for (const id of Array.from(A.drafts.keys())) if (!ids.has(id)) setDraft(id, null);
      for (const id of Array.from(A.forms.keys())) if (!ids.has(id)) A.forms.delete(id);
    }
    function askForm(x) {
      const q = x.ask, key = JSON.stringify(q), had = A.forms.get(x.id);
      if (had && had.key === key) { had.state(); return had.node; }
      const node = el("div", "hqa"), many = q.multi === true, opts = M.list(q.options).filter((o) => isObj(o) && str(o.label));
      const known = opts.map((o) => o.label), picked = () => draft(x.id).choice.filter((c) => known.includes(c));
      if (many) node.append(el("small", null, "Several may be chosen."));
      const buttons = opts.map((o, i) => {
        const rec = o.recommended === true, name = str(o.shown) || o.label, b = keyed(el("button", "hbtn hopt"), "o" + i + ":" + x.id);
        add(b, el("span", null, name), rec ? el("em", null, "recommended") : null, str(o.description) ? el("small", null, o.description) : null);
        b.setAttribute("type", "button");
        b.addEventListener("click", (ev) => {
          if (A.fresh && ev.detail > 1) return;          // the rest of a double click that opened this question
          const on = picked(), was = on.includes(o.label);
          A.open = x.id;                                 // Ve is at this one: an older question that comes in does not push it away
          setDraft(x.id, { choice: was ? on.filter((c) => c !== o.label) : many ? known.filter((c) => c === o.label || on.includes(c)) : [o.label], words: draft(x.id).words });
          state();
        });
        node.append(b);
        return b;
      });
      const words = keyed(attr(el("textarea"), { rows: "2", maxlength: "8000", "aria-label": "Your own words", placeholder: opts.length ? "Your own words, alone or with an option" : "Your answer" }), "w:" + x.id);
      words.value = draft(x.id).words;
      words.addEventListener("input", () => { A.open = x.id; setDraft(x.id, { choice: picked(), words: words.value }); state(); });
      words.addEventListener("compositionstart", () => { A.composing = true; });
      words.addEventListener("compositionend", () => { A.composing = false; env.setTimeout(paint, 0); });
      words.addEventListener("blur", () => { A.composing = false; });
      const go = keyed(attr(el("button", "hbtn", "Send"), { type: "button" }), "s:" + x.id);
      go.addEventListener("click", (ev) => { if (!(A.fresh && ev.detail > 1)) send(x.id, picked(), words.value); });
      add(node, words, go);
      function state() {
        const on = picked(), busy = A.sending !== null;
        buttons.forEach((b, i) => b.setAttribute("aria-pressed", on.includes(known[i]) ? "true" : "false"));
        go.disabled = busy || A.hold || (!on.length && !words.value.trim());
        put(go, A.sending === x.id ? "Sending…" : "Send");
      }
      state();
      A.forms.set(x.id, { key, node, state });
      return node;
    }
    async function send(id, choice, words) {
      if (A.sending !== null || A.hold || (!choice.length && !words.trim())) return;
      A.sending = id; A.said = ""; paint();
      let said = "The answer did not reach the board. Try again.";
      try {
        const r = await env.fetch("/api/term/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, choice, words }),
          cache: "no-store", credentials: "same-origin", redirect: "error" });
        let j = null;
        try { j = JSON.parse(await r.text()); } catch (e) { /* the status says enough */ }
        const gone = r.status === 409 && isObj(j) && str(j.state) && j.state !== "open";
        said = r.status === 200 ? "" : r.status === 401 ? "This window's login has ended. Reload the window, then send again." : (isObj(j) && str(j.error)) || said;
        if (r.status === 200 || gone) { A.sent.add(id); A.open = null; setDraft(id, null); }
      } catch (e) { /* no answer: the question stays, with what was written */ }
      A.sending = null; A.said = said;
      paint(); again("home");
    }
    function askRow(x, open, ago) {
      const parks = str(x.ask.parks), t = add(el("div", "hmin"), str(x.ask.header) ? el("small", null, x.ask.header) : null, attr(el("div", open ? "hstrong hqt" : "hclamp hstrong", x.title), { title: x.title }),
        el("small", null, [x.why + ago, parks && !open ? "waits for it: " + parks : ""].filter(Boolean).join(" · ")), parks && open ? el("small", "hqt", "Waits for it: " + parks) : null);
      if (open) return add(el("div", "hrow hask hopen"), deco("hdot p-needs_you"), t, askForm(x));
      const b = x.ask.broken ? null : keyed(attr(el("button", "hbtn", "Answer"), { type: "button" }), "a:" + x.id);
      if (b) b.addEventListener("click", () => { A.open = x.id; A.said = ""; turned(x.id, true); paint(); });
      return add(el("div", "hrow hask"), deco("hdot p-needs_you"), t, b && add(el("div", "hacts"), b));
    }
    /** Another question is open now. By itself, maybe under a pointer: its "Send" waits a moment. By Ve (`own`): not. */
    function turned(id, own) {
      if (A.at === id) return;
      const n = A.turn += 1;
      A.at = id; A.fresh = id !== null; A.hold = A.fresh && !own;
      if (A.fresh) env.setTimeout(() => { if (n === A.turn) { A.fresh = A.hold = false; for (const f of A.forms.values()) f.state(); } }, HOLD);
    }
    function paintNeeds(now) {
      if (A.composing) return;                         // a syllable is being typed: its field stays where it is
      const rows = S.home ? M.list(S.home.needs_you).filter((x) => !(isObj(x.ask) && A.sent.has(x.id))) : [];
      const can = rows.filter((x) => isObj(x.ask) && !x.ask.broken), open = can.find((x) => x.id === A.open) || can.find((x) => A.drafts.has(x.id)) || can[0] || null;
      turned(open && open.id);
      const n = rows.filter((x) => x.kind === "decision").length, a = rows.filter((x) => str(x.kind).startsWith("account_")).length, w = rows.length - n - a;
      P.needs.note.textContent = [n ? n + (n === 1 ? " question" : " questions") : "", w ? w + (w === 1 ? " pane" : " panes") : "", a ? a + (a === 1 ? " account" : " accounts") : ""].filter(Boolean).join(", ");
      part("needs", P.needs.body, [!S.home, S.homeErr && !S.home, S.copied, A.said, A.sending, open && open.id, rows, rows.map((x) => (num(x.since) === null ? "" : M.dur(now - x.since)))], () => [A.said ? attr(none(A.said), { role: "status" }) : null].concat(!S.home ? [S.homeErr ? none("The board could not read what waits for you. It tries again.") : wait()] : !rows.length ? [none("Nothing waits for you.")]
        : rows.map((x) => {
          const cmd = str(x.command), ago = num(x.since) === null ? "" : ", " + M.dur(now - x.since) + " ago";
          if (isObj(x.ask)) return askRow(x, x === open, ago);
          const t = add(el("div", "hmin"), attr(el("div", "hclamp hstrong", x.title), { title: x.title }), el("small", null, x.why + ago), cmd || str(x.refused) ? attr(el("code", null, cmd || x.refused), { title: cmd || x.refused }) : null);
          const acts = add(el("div", "hacts"), ...(x.kind === "account_limit" && asker ? M.list(x.accounts) : []).filter((o) => isObj(o) && str(o.name) && o.at_limit !== true).map((o) => useButton(x, o.name)));
          if (cmd) {
            const b = keyed(attr(el("button", "hbtn", S.copied && S.copied.id === x.id ? S.copied.word : "Copy command"), { type: "button" }), "c:" + x.id);
            b.addEventListener("click", () => copy(x.id, cmd)); acts.append(b);
          }
          if (isObj(x.dismiss) && env.accountsApi) acts.append(dismissButton(x));     // a call that Claude Code refused in a pane
          if (safeHref(x.link)) { const a = keyed(link(x.link, "hbtn"), "n:" + x.id); a.textContent = str(x.action) || "Open"; acts.append(a); }
          return add(el("div", "hrow hask"), deco("hdot p-needs_you"), t, acts);
        })));
    }
    /** "Use work" on an account at its limit (accounts.js). Its dialog stands on the body: a poll does not redraw it. */
    const asker = env.accounts ? env.accounts.asker({ doc, api: env.accountsApi, onDone: () => again("home"), buttons: () => P.needs.body.querySelectorAll(".hbtn") }) : null;
    const useButton = (x, name) => asker.on(keyed(attr(el("button", "hbtn", "Use " + name), { type: "button", "aria-haspopup": "dialog" }), "u:" + name + ":" + x.id), name, M.list(x.repositories));
    function dismissButton(x) {
      const b = keyed(attr(el("button", "hbtn", "Dismiss"), { type: "button" }), "d:" + x.id), end = (said) => { A.said = said; b.disabled = false; paint(); again("home"); };
      return b.addEventListener("click", () => { b.disabled = true; env.accountsApi("POST", "/api/term/refused", x.dismiss).then(() => end(""), (e) => end("Not dismissed: " + ((e && e.message) || "no answer") + ".")); }), b;
    }
    function copy(id, cmd) {
      const done = (word) => { S.copied = { id, word }; paint(); env.setTimeout(() => { if (S.copied && S.copied.id === id) { S.copied = null; paint(); } }, 2500);
      };
      Promise.resolve().then(() => env.copy(cmd)).then(() => done("Copied"), () => done("Copy failed"));
    }
    function paintDone(now) {
      const rows = S.home ? M.list(S.home.just_finished) : [];
      P.done.note.textContent = rows.length ? rows.length + " in 24 h" : "";
      P.done.sec.className = "hp hp-done" + (rows.length < 4 ? " few" : "");
      part("done", P.done.body, [!S.home, rows, rows.map((x) => now - x.at < 1800), M.today(now).slice(0, 10)], () => (!S.home ? [wait()] : !rows.length ? [none("Nothing finished in the last 24 hours.")]
        : rows.map((x) => keyed(add(link(x.link, "hrow hfin"), attr(el("span", "hcheck", "✓"), { "aria-hidden": "true" }),
          add(el("span", "hmin"), attr(el("span", "hcut hstrong", (x.short ? x.short + ": " : "") + x.title), { title: x.title }), attr(el("small", "hcut", x.result), { title: x.result })),
          el("span", "hat" + (now - x.at < 1800 ? " new" : ""), (now - x.at < 1800 ? "new, " : "") + M.clock(x.at, now))), "f:" + x.id))));
    }
    function paintWork(now) {
      const rows = S.home ? M.list(S.home.working) : [], sl = S.home && isObj(S.home.slots) ? S.home.slots : {};
      P.work.note.textContent = num(sl.max) ? (num(sl.running) || 0) + " of " + sl.max + " slots" : "";
      P.work.sec.className = "hp hp-work" + (rows.length > 5 ? " many" : "");
      part("work", P.work.body, [!S.home, rows, rows.map((x) => M.dur(now - x.since))], () => (!S.home ? [wait()] : !rows.length ? [none("Nobody works right now.")]
        : rows.map((x) => {
          const queued = x.state === "queued", total = queued ? 0 : Math.min(60, num(x.total) || 0), done = num(x.done) || 0, chk = num(x.check) || 0;
          const words = queued ? "queued: " + (str(x.why) || "waits for a slot") : total ? done + " of " + x.total + (x.total === 1 ? " criterion met" : " criteria met") + (chk ? ", " + chk + " being checked" : "") : x.repo;
          const bar = total ? attr(el("span", "hcells"), { role: "img", "aria-label": words }) : null;
          for (let i = 0; i < total; i++) bar.append(el("i", i < done ? "s-done" : i < done + chk ? "s-review" : "s-waiting"));
          const by = str(x.by) ? " · for " + x.by : "";
          const ref = str(x.short).replace(/ review$/, ""), name = (ref ? ref + ": " : "") + x.title;      // the title says "Review:"
          return keyed(add(link(x.link, "hrow hwk"), add(el("span", "hwt"), deco("hdot p-" + (queued ? "queued" : "running")), attr(el("span", "hcut hstrong", name), { title: name }),
            el("span", "hmono", M.dur(now - x.since))), bar, attr(el("small", "hcut", words + by), { title: words + by })), "w:" + x.id);
        })));
    }
    function paintMerges() {
      const rows = S.home ? M.list(S.home.merges) : [];
      P.merges.note.textContent = rows.length ? String(rows.length) : "";
      part("merges", P.merges.body, [!S.home, rows], () => (!S.home ? [wait()] : !rows.length ? [none("Nothing waits to merge.")]
        : rows.map((x) => keyed(add(link(x.link, "hrow hmg"), el("span", "hmono", x.short), attr(el("span", "hcut", x.title), { title: x.title }), el("small", null, x.why)), "m:" + x.id))));
    }
    function paintRepos() {
      const rows = S.home ? M.list(S.home.repos) : [], top = Math.max(1, ...rows.map((x) => num(x.tokens) || 0));
      P.repos.note.textContent = "tokens, 7 days";
      part("repos", P.repos.body, [!S.home, rows], () => (!S.home ? [wait()] : !rows.length ? [none("No repository yet.")]
        : rows.slice(0, REPOS).map((x) => {
          const bar = add(deco("hbar"), el("i", "f-c7"));
          bar.childNodes[0].style.width = pc((num(x.tokens) || 0) / top * 100);
          return keyed(add(link(x.link, "hrow hrp"), attr(el("span", "hcut hstrong", x.name), { title: x.name }), bar, el("span", "hmono", x.tokens ? fmtTokens(x.tokens) : "0")), "r:" + x.name);
        }).concat(rows.length > REPOS ? [keyed(add(link("#/plans", "hrow"), el("span", null, "All " + rows.length + " repositories")), "r-all")] : [])));
    }

    // ---- the header's part: the clock and the ranges, on the page only while Home is
    const time = el("span", "hclock"), seg = attr(el("div", "hseg"), { role: "group", "aria-label": "Time range" });
    for (const [id, label] of M.RANGES) {
      const b = el("button", null, label);
      attr(b, { type: "button", "data-k": id });
      b.addEventListener("click", () => {
        if (S.range === id) return;
        S.range = id; S.machine = null; S.machineErr = ""; S.runs.machine.etag = null; S.cross = null;
        paint(); again("machine");
      });
      seg.append(b);
    }
    /** The machine's document with the last second's numbers over it. */
    function machineNow() {
      const m = M.machine(S.machine, S.machineErr);
      return live ? live.merge(m) : m;
    }
    const openPlans = () => (S.home ? M.list(S.home.plans).map((p) => Object.assign({}, p, { tasks: M.list(p.tasks) })) : []);
    /** A new reading: only what shows the machine. */
    function paintLive() {
      if (!S.on || hold(host, paintLive)) return;
      if (live.returns() !== returns) {                // the board is back: what failed meanwhile is asked now, not after its wait
        returns = live.returns();
        for (const k of ["home", "machine"]) if (S.runs[k].errors) again(k);
      }
      const now = nowS(), m = machineNow();
      mark.paint(); paintTiles(m, now); paintLanes(m, openPlans(), now);
    }
    function paint() {
      if (!S.on || hold(host, paint)) return;
      const now = nowS(), m = machineNow(), plans = openPlans();
      if (mark) mark.paint();
      if (time.textContent !== M.today(now)) time.textContent = M.today(now);
      seg.childNodes.forEach((b) => { const on = b.getAttribute("data-k") === S.range; b.className = on ? "on" : ""; b.setAttribute("aria-pressed", on ? "true" : "false"); });
      paintTiles(m, now); paintPlans(plans, now); paintLanes(m, plans, now); paintNeeds(now); paintDone(now); paintWork(now); paintMerges(); paintRepos(); if (waits) waits.place(S.home && S.home.approvals === true ? side : null);
      if (S.home && env.onTop) env.onTop(str(S.home.host), M.summary(S.home, now));
    }

    // ---- polls: one request at a time each; a late answer of an earlier range or visit is dropped (gen)
    const JOBS = {
      home: { url: () => "/api/home.json", every: () => HOME_MS,
        got: (j) => { S.home = isObj(j) ? j : S.home; S.homeErr = ""; if (isObj(j)) heard(M.list(j.needs_you)); }, failed: () => { S.homeErr = "The board could not read the plans. It tries again."; } },
      machine: { url: () => "/api/machine.json?range=" + S.range, every: () => (S.range === "30m" || S.range === "2h" ? MACHINE_MS : MACHINE_SLOW_MS),
        got: (j) => { S.machine = j; S.machineErr = ""; },
        failed: (st) => { S.machineErr = st === 404 ? "The machine numbers are not here yet." : "The machine numbers could not be read. The board tries again."; } },
    };
    async function poll(name) {
      const r = S.runs[name], job = JOBS[name], gen = ++r.gen;
      r.timer = null;
      let status = 0;
      try {
        const res = await env.fetch(job.url(), { headers: r.etag ? { "If-None-Match": r.etag } : {}, cache: "no-store", credentials: "same-origin", redirect: "error" });
        status = res.status;
        if (status !== 304) {
          if (status !== 200) throw new Error("HTTP " + status);
          const j = JSON.parse(await res.text());
          if (gen !== r.gen) return;
          r.etag = res.headers.get("ETag");
          job.got(j);
        } else if (gen === r.gen && name === "home") S.homeErr = "";
        if (gen === r.gen) r.errors = 0;
      } catch (e) {
        if (gen !== r.gen) return;
        r.errors += 1; r.etag = null;
        job.failed(status);
      }
      if (gen !== r.gen || !S.on) return;
      try { paint(); } finally {                       // a drawing error never ends the polls
        r.timer = env.setTimeout(() => poll(name), Math.min(MAX_WAIT_MS, job.every() * Math.pow(2, Math.min(4, r.errors))));
      }
    }
    function again(name) { const r = S.runs[name]; if (r.timer !== null) env.clearTimeout(r.timer); r.timer = null; r.gen++; if (S.on) poll(name); }
    function show() {
      if (S.on || doc.hidden) return;                  // a render behind a hidden tab starts no poll; visibilitychange shows it
      S.on = true;
      if (env.tools) env.tools.replaceChildren(...[mark && mark.el, time, seg].filter(Boolean));
      if (live) unwatch = live.watch(paintLive);
      paint();
      again("home"); again("machine");
    }
    function hide() {
      if (!S.on) return;
      S.on = false; if (asker) asker.close(); if (waits) waits.place(null);
      if (unwatch) { unwatch(); unwatch = null; }
      for (const k of ["home", "machine"]) again(k);   // off: only drops the timers and the answers on their way
      if (env.tools) env.tools.replaceChildren();
      closeFind();
    }

    // ---- the search box (the header's filter): a list under it, arrows and Enter
    const found = doc.getElementById("found"), box = doc.getElementById("filter");
    function closeFind() { S.hits = []; S.hit = -1; paintFind(false); }
    function paintFind(open) {
      if (!found) return;
      found.className = open ? "found" : "found hidden";
      if (box) { attr(box, { role: "combobox", "aria-controls": "found", "aria-expanded": open ? "true" : "false" }); if (open && S.hit >= 0) box.setAttribute("aria-activedescendant", "hit" + S.hit); else box.removeAttribute("aria-activedescendant"); }
      found.replaceChildren(...S.hits.map((h, i) => add(attr(link(h.href, i === S.hit ? "on" : ""), { role: "option", id: "hit" + i, tabindex: "-1", "aria-selected": i === S.hit ? "true" : "false" }),
        el("small", null, h.kind), el("span", "hcut", h.text), el("small", null, h.sub))));
      if (open && !S.hits.length) found.append(none("Nothing found."));
    }
    function find(q) {
      S.hits = M.find(q, env.runs(), env.repos());
      S.hit = S.hits.length ? 0 : -1;
      paintFind(!!str(q).trim());
    }
    /** A key in the box: true when it was for the list. */
    function findKey(e) {
      if (e.key === "Escape") { if (box) { box.value = ""; box.blur(); } closeFind(); e.preventDefault(); return true; }
      if (!S.hits.length) return false;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") { S.hit = (S.hit + (e.key === "ArrowDown" ? 1 : S.hits.length - 1)) % S.hits.length; paintFind(true); }
      else if (e.key === "Enter") { const to = S.hits[S.hit].href; if (box) { box.value = ""; box.blur(); } closeFind(); env.go(to); }
      else return false;
      e.preventDefault();
      return true;
    }
    doc.addEventListener("pointerdown", (e) => { if (found && found.className === "found" && !found.contains(e.target) && e.target !== box) closeFind(); });
    if (found) found.addEventListener("click", () => { if (box) box.value = ""; closeFind(); });

    return { host, show, hide, find, findKey, setCross, state: S };
  }

  const api = { createHome };
  if (node) module.exports = api; else window.ccbHome = api;
})();

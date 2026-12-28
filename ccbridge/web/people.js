/* ccbridge board, People page: window.PeoplePage = {mount(el), unmount()}. Reads GET /api/people.json?days=1|7|30 (people_doc.py) every POLL_MS while it is
   mounted and visible, at no other time. One section per person, by name and full width: no two people stand in one table, nothing is sorted by an amount and no
   colour says who used more. The server decides whom the reader sees. What is not known reads "not known" and why. The administrator's window alone (`acts`)
   has worker slots and Pause / Continue: each says what will happen and asks once, then POST /api/term/people (people_act.py). Every text from the server goes in
   with textContent. Styles: people.css. Under node (`module` defined) `create(env)` and the pure helpers are exported for tests/test_people_page.py. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const RD = node ? require("./redraw.js") : window.ccbRedraw;
  const POLL_MS = 10000, SOON_MS = 3000, ACT = "/api/term/people", DAYS = [[1, "24 hours"], [7, "7 days"], [30, "30 days"]];
  const LOCKED = "This window's login has ended. Press F5. If that does not help, close the window and open it again.";
  const str = (v) => (typeof v === "string" ? v : ""), isNum = (v) => typeof v === "number" && isFinite(v);
  const isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v), list = (v) => (Array.isArray(v) ? v.filter(isObj) : []);

  // ---- numbers as text
  const int = (n) => String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  function short(n, units) {
    let i = 0;
    while (i < units.length - 1 && Math.abs(n) >= units[i + 1][0]) i++;
    const v = n / units[i][0];
    return (i === 0 ? int(v) : v.toFixed(v < 10 ? 2 : v < 100 ? 1 : 0)) + units[i][1];
  }
  const tokens = (n) => short(n, [[1, ""], [1e3, "k"], [1e6, "M"], [1e9, "G"]]);
  const bytes = (n) => short(n, [[1, " B"], [1024, " KiB"], [1048576, " MiB"], [1073741824, " GiB"], [1099511627776, " TiB"]]);
  const span = (s) => (s < 90 ? Math.round(s) + " s" : s < 5400 ? Math.round(s / 60) + " min" : s < 172800 ? (s / 3600).toFixed(1) + " h" : (s / 86400).toFixed(1) + " days");
  /** The list price of a row of tokens; a part nobody has a price for is said, never counted as 0. */
  function price(r) {
    if (!isNum(r.usd)) return "price not known";
    return "$" + r.usd.toFixed(2) + (r.unpriced > 0 ? " without " + tokens(r.unpriced) + " tokens that have no list price" : "");
  }
  /** {"v"} or {"v": null, "why"} -> text. */
  const figure = (x, fmt) => (isObj(x) && x.v !== null && x.v !== undefined ? fmt(x.v) : "not known: " + ((isObj(x) && str(x.why)) || "the board did not say why"));
  const cardsText = (cs) => (cs.length ? cs.map((c) => (c.card === null || c.card === undefined ? "a card" : "card " + c.card) + (str(c.name) ? " (" + c.name + ")" : "") + ": " + bytes(c.ram)).join(", ") : "none held");
  const several = (n, one, more) => int(n) + " " + (n === 1 ? one : more);

  function create(env) {
    const doc = env.document;
    const S = { host: null, days: 7, of: null, last: null, error: "", said: null, ask: null, sending: false, timer: null, seq: 0, api: null };
    const root = doc.createElement("div");
    root.className = "ppl";

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function add(p, ...kids) { for (const k of kids) if (k) p.append(k); return p; }
    function key(e, k) { e.setAttribute("data-k", k); return e; }
    function button(text, k, run, off) {
      const b = key(el("button", "ppl-b", text), k);
      b.setAttribute("type", "button");
      if (off) b.className += " off";                     // `sending` is what stops a second click: the patcher does not know `disabled`
      b._h = run;
      RD.listen(b, "click");
      return b;
    }
    function when(at) {
      const d = new Date(at * 1000), two = (n) => String(n).padStart(2, "0");
      return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + two(d.getHours()) + ":" + two(d.getMinutes());
    }
    function table(caption, heads, rows) {
      const t = el("table", "ppl-t"), h = el("tr");
      for (const x of heads) { const c = el("th", null, x); c.setAttribute("scope", "col"); h.append(c); }
      add(t, el("caption", null, caption), add(el("thead"), h));
      const b = el("tbody");
      for (const r of rows) { const tr = el("tr"); r.forEach((x) => tr.append(el("td", null, x))); b.append(tr); }
      return add(el("div", "ppl-tw"), add(t, b));
    }
    function facts(rows) {
      const d = el("dl", "ppl-f");
      for (const [k, v] of rows) add(d, el("dt", null, k), el("dd", v.startsWith("not known") ? "nk" : null, v));
      return d;
    }

    // ---- one person
    function usage(t) {
      const row = (name) => (r) => [str(r[name]), tokens(r.tokens), price(r)];
      const box = el("div", "ppl-p");
      add(box, el("h3", null, "Tokens and list price"), el("p", null, tokens(t.total.tokens) + " tokens, " + price(t.total) + ". " + "Input " + tokens(t.total.input) + ", cache write "
        + tokens(t.total.cache_write) + ", cache read " + tokens(t.total.cache_read) + ", output " + tokens(t.total.output) + "."));
      if (!t.total.tokens) return box;
      return add(box, table("By repository", ["Repository", "Tokens", "List price"], list(t.repos).map(row("name"))),
        table("By model", ["Model", "Tokens", "List price"], list(t.models).map(row("model"))), table("By day", ["Day", "Tokens", "List price"], list(t.days).map(row("day"))));
    }
    function machine(m, days) {
      const box = add(el("div", "ppl-p"), el("h3", null, "This machine"));
      if (!isObj(m.cpu_now)) return add(box, el("p", "nk", "not known: " + (str(m.why) || "the board did not say why")));
      const over = " in " + DAYS.find((d) => d[0] === days)[1], since = (x) => (isNum(x.since) ? " (since " + when(x.since) + ")" : "");
      return add(box, facts([["Processor now", figure(m.cpu_now, (v) => v.toFixed(2) + " cores")], ["Processor time" + over, figure(m.cpu, span) + since(m.cpu)],
        ["Memory now", figure(m.memory_now, bytes)], ["Most memory" + over, figure(m.memory_peak, bytes)],
        ["Read from disk" + over, figure(m.read, bytes) + since(m.read)], ["Written to disk" + over, figure(m.write, bytes) + since(m.write)],
        ["Graphics memory now", figure(m.cards, (v) => cardsText(list(v)))], ["Size of the home", figure(m.home, bytes)], ["Disk limit", figure(m.limit, bytes)]]));
    }
    function limit(p) {
      if (!str(p.limit_command)) return null;
      return add(el("div", "ppl-p"), el("p", null, "The host sets the disk limit, not this page. The command for it:"), add(el("p", "ppl-cmd"), el("code", null, p.limit_command),
        button("Copy", "copy:" + p.id, () => Promise.resolve().then(() => env.copy(p.limit_command)).then(() => tell(p.id, "Copied."), () => tell(p.id, "Copying did not work: select the text.")))));
    }
    function jobs(j, days) {
      return add(el("div", "ppl-p"), el("h3", null, "Jobs"), el("p", null, int(j.ran) + " ran in " + DAYS.find((d) => d[0] === days)[1] + ", " + int(j.failed) + " of them failed. Now "
        + int(j.running) + " running, " + int(j.waiting) + " waiting."));
    }
    function events(p, d) {
      const box = add(el("div", "ppl-p"), el("h3", null, "Sign-ins and administrator grants")), why = d.events && str(d.events.why);
      const words = { "sign-in": "Sign-in", grant: "Administrator rights given", "grant-end": "Administrator rights ended" }, rows = list(p.events);
      if (why) return add(box, el("p", "nk", "not known: " + why));
      return add(box, rows.length ? table("The newest first", ["When", "What", "Details", "From"], rows.map((e) => [when(e.at), words[e.kind] || "", str(e.what), str(e.from)])) : el("p", null, "None in this time."));
    }
    function results(p, d) {
      const box = add(el("div", "ppl-p"), el("h3", null, "Results of the last " + d.result_days + " days")), rows = list(p.results);
      if (!rows.length) return add(box, el("p", null, "No merged change in this time."));
      for (const r of rows) {
        const c = key(el("div", "ppl-r"), "r:" + p.id + ":" + r.repo + ":" + r.goal);
        add(c, el("h4", null, str(r.repo) + " · " + (str(r.goal) ? str(r.goal) + (str(r.title) ? " " + r.title : "") : "no goal")));
        if (r.changes < d.least) { add(box, add(c, el("p", null, several(r.changes, "merged change", "merged changes") + ". Fewer than " + d.least + ": no averages."))); continue; }
        const of = (n) => " (over " + int(n) + " of " + int(r.changes) + ")";
        add(box, add(c, facts([["Merged changes", int(r.changes)], ["List price per change", isNum(r.usd) ? "$" + r.usd.toFixed(2) + of(r.priced) : "not known: no change has a price on record"],
          ["Sent back at least once", int(r.back) + " of " + int(r.changes) + " (" + Math.round(100 * r.back / r.changes) + " %)"],
          ["The administrator stepped in", several(r.asked, "time", "times") + " in all" + (Array.isArray(r.missing) && r.missing.length ? ", without " + r.missing.join(", ") + ", which could not be read" : "")],
          ["From start to merge", isNum(r.seconds) ? span(r.seconds) + ", the median" + of(r.timed) : "not known: no start on record"]])));
      }
      return box;
    }

    // ---- acting: one question, then the request
    function tell(id, text, bad) { S.said = { id, text, bad: !!bad }; draw(); }
    async function send(p, body) {
      if (S.sending) return;
      S.sending = true;
      draw();
      let said = "", bad = false;
      try {
        S.api = S.api || env.makeApi();
        said = str((await S.api("POST", ACT, body)).said) || "Done.";
      } catch (e) {
        bad = true;
        said = e && e.status === 401 ? LOCKED : str(e && e.message) || "The board does not answer.";
      }
      S.sending = false;
      S.ask = null;
      tell(p.id, said, bad);
      load();
    }
    function wants(p, what) { S.ask = { id: p.id, what, had: p.slots, n: p.slots }; S.said = null; draw(); }
    function sure(p) {
      const a = S.ask, box = key(add(el("div", "ppl-ask")), "ask:" + p.id), no = button("Cancel", "no:" + p.id, () => { if (!S.sending) { S.ask = null; draw(); } }, S.sending);
      if (a.what === "slots") {
        const step = (d) => () => { a.n = Math.min(1000, Math.max(0, a.n + d)); draw(); };
        return add(box, el("p", null, "Worker slots of " + p.name + ": how many of their jobs may run at once. Jobs that run now go on; new ones wait until fewer than " + a.n + " run."),
          button("−", "less:" + p.id, step(-1), a.n <= 0), el("b", "ppl-n", a.n), button("+", "more:" + p.id, step(1), a.n >= 1000),
          button("Set " + p.name + " to " + several(a.n, "slot", "slots"), "yes:" + p.id, () => { if (a.n !== a.had) send(p, { action: "slots", person: p.id, slots: a.n, had: a.had }); }, S.sending || a.n === a.had), no);
      }
      const on = a.what === "pause", run = p.jobs ? p.jobs.running : 0;
      return add(box, el("p", null, on ? "Pausing " + p.name + " ends their terminals and lets them do nothing. " + (run ? several(run, "job of theirs that runs goes", "jobs of theirs that run go") + " on to the end. " : "")
        + "Waiting jobs do not start until you let them continue." : p.name + " may work again and their waiting jobs start."),
        button((on ? "Pause " : "Let ") + p.name + (on ? "" : " continue"), "yes:" + p.id, () => send(p, { action: a.what, person: p.id }), S.sending), no);
    }
    function acts(p, d) {
      if (!d.acts || !p.id || p.state === "left") return null;
      if (S.ask && S.ask.id === p.id) return sure(p);
      const box = key(el("div", "ppl-acts"), "acts:" + p.id);
      if (isNum(p.slots)) box.append(button("Change worker slots", "slots:" + p.id, () => wants(p, "slots")));
      if (p.id !== d.me) box.append(p.state === "paused" ? button("Let continue", "go:" + p.id, () => wants(p, "continue")) : button("Pause", "stop:" + p.id, () => wants(p, "pause")));
      return box;
    }
    function person(p, d) {
      const s = key(el("section", "ppl-c"), "p:" + p.id), state = { paused: "paused", left: "has left" }[p.state] || "";
      add(s, add(el("div", "ppl-h"), el("h2", null, p.name), el("span", "ppl-s", [state, isNum(p.slots) ? several(p.slots, "worker slot", "worker slots") : ""].filter(Boolean).join(" · "))), acts(p, d));
      if (S.said && S.said.id === p.id) { const m = el("p", S.said.bad ? "ppl-err" : "ppl-ok", S.said.text); m.setAttribute("role", "status"); s.append(m); }
      add(s, usage(p.tokens));
      for (const n of Array.isArray(p.notes) ? p.notes : []) s.append(el("p", "ppl-note", str(n)));
      if (!p.id) return s;                               // what nobody on record used: tokens alone
      return add(s, isObj(p.jobs) ? jobs(p.jobs, d.days) : null, isObj(p.machine) ? machine(p.machine, d.days) : null, limit(p), events(p, d), results(p, d));
    }

    function draw() {
      if (S.host === null) return;
      const next = el("div"), d = S.last, bar = add(el("div", "ppl-top"), el("h1", null, "People"));
      for (const [n, text] of DAYS) {
        const b = button(text, "days:" + n, () => { if (S.days !== n) { S.days = n; draw(); load(); } });
        b.className += S.days === n ? " on" : "";
        b.setAttribute("aria-label", text + (S.days === n ? ", shown" : ""));
        bar.append(b);
      }
      add(next, key(bar, "top"));
      if (S.error) add(next, key(el("p", "ppl-err", S.error), "err"));
      if (d) {
        add(next, key(el("p", "ppl-note", str(d.measured)), "measured"), str(d.private) ? key(el("p", "ppl-note", d.private), "private") : null);
        if (d.events && d.events.bad > 0) add(next, key(el("p", "ppl-note", several(d.events.bad, "line", "lines") + " of the file of sign-ins and grants could not be read or name nobody here."), "bad"));
        for (const p of list(d.people)) add(next, person(p, d));
      } else if (!S.error) add(next, key(el("p", null, "Loading the numbers…"), "wait"));
      RD.morphKids(root, next);
    }

    function stop() {
      if (S.timer !== null) { env.clearTimeout(S.timer); S.timer = null; }
      S.seq++;                                           // an answer still under way is dropped
    }
    async function load() {
      stop();
      if (S.host === null || doc.hidden) return;
      const mine = S.seq, days = S.days;
      let soon = false;
      try {
        const res = await env.fetch("/api/people.json?days=" + days, { cache: "no-cache", credentials: "same-origin" });
        const j = await res.json();
        if (mine !== S.seq) return;
        if (res.status === 404) { S.last = null; S.error = "There is no People page: one person is known, or it is switched off (people_page)."; } else {
          if (!res.ok || !isObj(j) || !Array.isArray(j.people)) throw new Error(str(j && j.error) || "HTTP " + res.status);
          S.last = j; S.of = days; S.error = "";
          soon = list(j.people).some((p) => isObj(p.machine) && !isObj(p.machine.cpu_now));
        }
      } catch (e) {
        if (mine !== S.seq) return;
        S.error = "The board does not answer (" + (str(e && e.message) || "no reason") + ")." + (S.last ? " These numbers are older." : " Trying again.");
      }
      draw();
      S.timer = env.setTimeout(() => { S.timer = null; load(); }, soon ? SOON_MS : POLL_MS);
    }
    const onVisible = () => { if (doc.hidden) stop(); else load(); };
    function mount(host) {
      unmount();
      S.host = host;
      host.append(root);
      doc.addEventListener("visibilitychange", onVisible);
      draw();
      load();
    }
    function unmount() {
      if (S.host === null) return;
      stop();
      doc.removeEventListener("visibilitychange", onVisible);
      root.remove();
      S.host = S.last = S.ask = S.said = null;
      S.error = "";
    }
    return { mount, unmount };
  }

  if (node) { module.exports = { create, tokens, bytes, span, price, figure, cardsText }; return; }
  window.PeoplePage = create({ document, fetch: window.ccbTransport.request, makeApi: () => window.ccbRepoDialog.makeApi(window.ccbTransport.request),
    copy: (t) => window.navigator.clipboard.writeText(t), setTimeout: (f, ms) => window.setTimeout(f, ms), clearTimeout: (t) => window.clearTimeout(t) });
})();

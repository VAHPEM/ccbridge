/* ccbridge: the Claude accounts on the pages, shared by the Terminal tab (term_accounts.js), "Needs you" (home.js) and the Machine page (machine.js). A classic
   script, window.ccbAccounts. `ask` shows the one question before a change: the server's preview (POST /api/term/accounts {account, repos}: nothing changes),
   then an in-page dialog with the focus on Cancel; its button sends what was shown: the ticked repositories, the account's id and the jobs that were named.
   `list` draws the Machine page's accounts. Every text from the server goes in with textContent. */
(function () {
  "use strict";
  const PATH = "/api/term/accounts";
  const str = (v) => (typeof v === "string" ? v.slice(0, 600) : "");
  const num = (v) => (Number.isInteger(v) && v > 0 ? v : 0);
  const list = (v) => (Array.isArray(v) ? v : []);
  const isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v);
  const many = (n, one, more) => n + " " + (n === 1 ? one : more);
  const LOCKED = "This window's login has ended. Press F5. If that does not help, close the window and open it again.";
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  /** 14:05; on another day than now with its name. */
  function clock(ts, now) {
    const d = new Date(ts * 1000), two = (n) => (n < 10 ? "0" : "") + n;
    return (d.toDateString() === new Date(now * 1000).toDateString() ? "" : DAYS[d.getDay()] + " ") + two(d.getHours()) + ":" + two(d.getMinutes());
  }
  /** An account's state in words. */
  function stateText(a, now) {
    if (a.state === "missing") return "not ready: " + (list(a.missing).map((m) => str(m && m.what)).filter(Boolean).join("; ") || "something is missing");
    if (a.state === "limit") return typeof a.until === "number" ? "at its limit until " + clock(a.until, now) : "at its limit, reset time not known";
    return a.state === "ready" ? "ready" : "ready, limit not known";
  }
  const titles = (rows) => {
    const t = rows.map((x) => str(x && x.title)).filter(Boolean);
    return t.length ? ": " + t.slice(0, 4).join(", ") + (t.length > 4 ? " and " + (t.length - 4) + " more" : "") : "";
  };
  /** What the change means for one repository of the preview, a line each. */
  function facts(r, name) {
    if (str(r.refused)) return ["It cannot use " + name + " now: " + str(r.refused)];
    if (r.from === name) return ["It uses " + name + " already."].concat(moving(r, name));
    const also = list(r.also).map(str).filter(Boolean), run = moving(r, name);
    return [str(r.from) ? "It uses " + str(r.from) + " now." : "Its account is not there any more."]
      .concat(run.length ? run : ["Nothing runs there now."], also.length ? ["Another folder of the same repository changes with it: " + also.join(", ") + "."] : []);
  }
  function moving(r, name) {
    const p = isObj(r.panes) ? r.panes : {}, stand = list(r.waiting), over = stand.filter((x) => isObj(x) && x.ended === true), wait = stand.filter((x) => !over.includes(x)), work = list(r.working), out = [];
    if (num(p.idle)) out.push(many(p.idle, "idle pane goes", "idle panes go") + " over within minutes, with a new conversation.");
    if (num(p.busy)) out.push(many(p.busy, "busy pane goes", "busy panes go") + " over after " + (p.busy === 1 ? "its" : "their") + " turn, with a new conversation.");
    if (num(p.api)) out.push("Eureka is billed to the API: it takes " + name + " at its next start.");
    for (const h of list(r.held).filter(isObj)) out.push(many(num(h.panes), "pane", "panes") + " of " + (str(h.name) || "another folder") + (h.panes === 1 ? " stays on its account: " : " stay on their account: ") + str(h.why) + ".");
    if (work.length) out.push(many(work.length, "working job ends", "working jobs end") + " on the old account" + titles(work) + ".");
    if (wait.length && str(r.stay)) out.push(many(wait.length, "job waits", "jobs wait") + " at the limit and cannot be stopped now (" + str(r.stay) + ")" + titles(wait) + ".");
    else if (wait.length) out.push(many(wait.length, "waiting job is stopped and its task", "waiting jobs are stopped and their tasks") + " continued on " + name + titles(wait) + ".");
    if (over.length && str(r.stay)) out.push(many(over.length, "task", "tasks") + " whose last job ended at the limit cannot go on now (" + str(r.stay) + ")" + titles(over) + ".");
    else if (over.length) out.push(many(over.length, "task that ended at the limit goes", "tasks that ended at the limit go") + " on with " + name + titles(over) + ".");
    return out;
  }
  /** One line per repository of the change's answer. */
  function outcome(r) {
    if (!r.done) return (str(r.name) || "A repository") + ": not changed: " + (str(r.refused) || "no reason given");
    const n = num(r.moved);
    return [str(r.name) + ": changed" + (n ? ", " + many(n, "task continued", "tasks continued") : "")].concat(list(r.notes).map(str).filter(Boolean)).join("; ");
  }

  /** opts: doc, host, api, account (its name), repos (keys), ticks (a box per repository), missing (names that are not on the list), cls, opener,
   *  onDone() after a change, onLocked(), beforeShow() / onShow(d) / onClose(d). -> the dialog {box, done, cancel, key}, or null. */
  async function ask(opts) {
    const { doc, host, api, opener } = opts, name = opts.account;
    const el = (tag, cls, text) => {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    };
    const stops = [];                                          // what Tab goes through
    const button = (text, fn) => {
      const b = el("button", "tb", text);
      b.setAttribute("type", "button");
      b.addEventListener("click", (ev) => { if (ev && ev.stopPropagation) ev.stopPropagation(); if (!b.disabled) fn(); });
      return b;
    };
    const focus = (e) => { try { if (e && e.isConnected !== false && e.focus) e.focus(); } catch (x) { /* no focus */ } };
    let pre = null, err = "";
    try {
      if (opts.repos.length) pre = await api("POST", PATH, { account: name, repos: opts.repos });
      if (pre && (!Array.isArray(pre.repos) || typeof pre.id !== "string")) { pre = null; err = "The answer could not be read."; }
    } catch (e) {
      if (e && e.status === 401 && opts.onLocked) { opts.onLocked(); return null; }
      err = e && e.status === 401 ? LOCKED : str(String(e && e.message || e));
    }
    const rows = pre ? pre.repos.filter(isObj).map((r) => ({ r, tick: null })) : [], sole = !opts.ticks && rows.length === 1 ? rows[0].r : null;
    const title = "Use " + name + (sole ? " for “" + str(sole.name) + "”?" : " for these repositories?");
    const box = el("div", "tconfirm tdeldlg tacctd" + (opts.cls ? " " + opts.cls : ""));
    box.setAttribute("role", "alertdialog");
    box.setAttribute("aria-label", title);
    box.setAttribute("tabindex", "-1");                        // a click on its text keeps the keys here
    const d = { box, sending: false };
    let open = true;
    d.done = () => {
      if (!open) return;
      open = false;
      if (opts.onClose) opts.onClose(d);
      if (box.parentNode) box.parentNode.removeChild(box);
    };
    d.cancel = () => { d.done(); focus(opener); };
    d.key = (e) => {
      if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); d.cancel(); return; }
      if (e.key !== "Tab") return;
      const f = stops.filter((b) => !b.disabled && b.parentNode), i = f.indexOf(doc.activeElement), edge = e.shiftKey ? i <= 0 : i < 0 || i === f.length - 1;
      if (edge && e.preventDefault) e.preventDefault();
      if (edge) focus(e.shiftKey ? f[f.length - 1] : f[0]);
    };
    box.addEventListener("keydown", d.key);
    const body = el("div", "tacctb"), msg = el("p", "tderr hidden", ""), row = el("div", "trow");
    msg.setAttribute("role", "status");
    const may = rows.filter((x) => !str(x.r.refused)), no = button(may.length ? "Cancel" : "Close", d.cancel);
    const chosen = () => may.filter((x) => !x.tick || x.tick.checked);
    const ok = button("Use " + name, send);
    const paint = () => { ok.disabled = d.sending || !chosen().length; };
    box.append(el("p", "tdt", title));
    if (err) body.append(el("p", "tderr", err));
    for (const x of rows) {
      const part = el("div", "tacctr");
      if (opts.ticks) {
        const head = el("label", "tacctn");
        x.tick = el("input");
        x.tick.type = "checkbox";
        x.tick.checked = may.includes(x);
        x.tick.disabled = !x.tick.checked;
        x.tick.addEventListener("change", paint);
        stops.push(x.tick);
        head.append(x.tick, el("span", null, str(x.r.name) || "a repository"));
        part.append(head);
      }
      part.append(...facts(x.r, name).map((t) => el("p", str(x.r.refused) ? "tderr" : null, t)));
      body.append(part);
    }
    for (const n of list(opts.missing)) body.append(el("p", "tderr", n + " is not on the Terminal's list: use the command for it."));
    stops.push(ok, no);
    row.append(...(may.length ? [ok, no] : [no]));
    box.append(body, msg, row);

    async function send() {
      const go = chosen();
      if (d.sending || !go.length) return;
      d.sending = true;
      paint();
      for (const x of may) if (x.tick) x.tick.disabled = true;
      ok.textContent = "Changing…";
      let ans = null, why = "";
      try {
        ans = await api("POST", PATH, { account: name, repos: go.map((x) => x.r.key), confirm: name, id: pre.id,
          jobs: [...new Set([].concat(...go.map((x) => list(x.r.waiting).map((j) => str(j && j.id)).filter(Boolean))))] });
        if (!ans || !Array.isArray(ans.repos)) { ans = null; why = "The answer could not be read. Look at the repository's account before you try again."; }
      } catch (e) { why = e && e.status === 401 ? LOCKED : e && e.status ? str(e.message) : "No answer came. Look at the repository's account before you try again."; }
      d.sending = false;
      if (opts.onDone) opts.onDone();                          // also without an answer: the page reads what is so now
      if (!open) return;
      const said = ans ? ans.repos.filter(isObj) : [];
      if (ans && said.every((r) => r.done && !list(r.notes).length)) { d.cancel(); return; }
      if (ans) body.replaceChildren(...said.map((r) => el("p", r.done ? null : "tderr", outcome(r))));
      else { msg.textContent = why; msg.className = "tderr"; }
      row.replaceChildren(no);                                 // the preview is spent: a new press asks anew
      no.textContent = "Close";
      focus(no);
    }
    paint();
    if (opts.beforeShow) opts.beforeShow();
    if (opts.onShow) opts.onShow(d);
    host.append(box);
    focus(no);
    return d;
  }

  /** "Needs you": from an item's repositories [{name, path}] to the question. Paths are only compared with the server's list, never sent. */
  async function askFor(opts) {
    let keys = [], missing = [];
    try {
      const known = list((await opts.api("GET", PATH)).repos);
      for (const r of list(opts.repositories)) {
        const hit = known.find((k) => isObj(k) && k.path === r.path);
        if (hit) keys.push(hit.key); else missing.push(str(r.name));
      }
    } catch (e) { return ask(Object.assign({}, opts, { api: async () => { throw e; }, repos: ["-"], ticks: true })); }      // the question's own words for it
    return ask(Object.assign({}, opts, { repos: keys, missing, ticks: true }));
  }

  /** The buttons of "Needs you". env: doc, api, onDone, buttons() (those on the page now: a poll draws them anew while the question is open). */
  function asker(env) {
    let shown = null, busy = false, left = 0;
    const close = () => { left++; if (shown) shown.done(); };
    const on = (b, name, repositories) => {
      const again = () => { for (const e of env.buttons()) if (e.getAttribute("data-k") === b.getAttribute("data-k")) e.focus(); };
      b.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        if (shown) shown.done();
        const at = left;
        try {
          await askFor({ doc: env.doc, host: env.doc.body, cls: "rdlg", api: env.api, account: name, repositories, onDone: env.onDone, opener: { focus: again },
            onShow: (d) => { shown = d; }, onClose: () => { shown = null; } });
          if (at !== left) close();                            // the page was left while the question was read
        } finally { busy = false; }
      });
      return b;
    };
    return { on, close };
  }

  const DOT = { ready: "ok", unknown: "unknown", limit: "warn", missing: "down" };
  /** The Machine page's accounts. env: document, now(), copy(text, code, msg), hold (redraw.js). -> {el, update(answer), fail(text)} */
  function table(env) {
    const doc = env.document;
    const el = (tag, cls, text) => { const e = doc.createElement(tag); if (cls) e.className = cls; if (text !== undefined && text !== null) e.textContent = text; return e; };
    const box = el("section", "mach-card mach-svc"), rows = el("div"), note = el("div", "mach-note");
    note.setAttribute("role", "status");
    note.hidden = true;
    box.append(el("h2", null, "Claude accounts"), note, rows);
    let sig = "";
    /** The command, to be copied, at a row's right. */
    function command(text, label) {
      const act = el("div", "mach-act"), msg = el("span", "mach-msg"), code = el("code", null, text), b = el("button", null, "Copy command");
      msg.setAttribute("role", "status");
      b.type = "button";
      b.setAttribute("aria-label", label + ": copy the command");
      b.addEventListener("click", () => env.copy(text, code, msg));
      act.append(msg, code, b);
      return act;
    }
    function line(dot, name, state, words, act) {
      const r = el("div", "mach-s mach-acct");
      if (dot) r.setAttribute("data-state", dot);
      r.append(el(dot ? "i" : "span"), el("b", null, name), el("span", "mach-mu", state), el("span", "mach-mu mach-snote", words), act || el("div", "mach-act"));
      return r;
    }
    function draw(a) {
      const names = list(a.repos).map(str).filter(Boolean), missing = list(a.missing).filter(isObj);
      const head = line(DOT[a.state] || "unknown", str(a.name) + (a.default === true ? " (default)" : ""), a.state === "missing" ? "not ready" : stateText(a, env.now()),
        [str(a.email), names.length ? "used by " + names.join(", ") : "no repository uses it"].filter(Boolean).join(" · "));
      return [head].concat(missing.map((m) => line("", "", "missing", str(m.what), str(m.command) ? command(str(m.command), str(a.name) + ", " + str(m.what)) : null)));
    }
    let last = null;
    const again = () => out.update(last);
    const out = { el: box, fail(text) { note.hidden = !text; note.textContent = text; }, update(d) {
      const why = str(d.why), now = JSON.stringify([list(d.accounts), why]);
      note.hidden = !why;
      note.textContent = why;
      last = d;                                                // first: what waits for a release draws the newest answer
      if (now === sig) return;                                 // the focus and a "Copied." stay
      if (env.hold && env.hold(rows, again)) return;
      sig = now;
      rows.replaceChildren(...[].concat(...list(d.accounts).filter(isObj).map(draw)),
        line("", "Add account", "", "Run it in your own shell, with a name you choose.", command("ccbridge account add NAME", "Add account")));
    } };
    return out;
  }

  const api = { PATH, ask, asker, table, stateText, facts, outcome, clock, LOCKED };
  if (typeof module !== "undefined" && module.exports) module.exports = api; else window.ccbAccounts = api;
})();

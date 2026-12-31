/* ccbridge run board: Ve's questions, one form for Home and for the plans dialog of a repository in the Terminal tab.
   `createAsks(env)`: what is common, once per page: drafts, what was sent, what is being sent, what the board said.
   `asks.view(v)`: one place that shows questions, with form elements of its own (an element stands in one place only).
   Every text from the data goes in with textContent / setAttribute, every link through B.safeHref. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const B = node ? require("./board_base.js") : window.ccbBoard;
  const R = node ? require("./redraw.js") : window.ccbRedraw;
  const model = () => (node ? require("./home_model.js") : window.ccbHomeModel);     // loaded after this file
  const { str, num, isObj, safeHref } = B;
  const KEEP = "ccbAskDrafts", HOLD = 1000;                  // ms, longer than a double click
  const arr = (x) => (Array.isArray(x) ? x : []);

  function createAsks(env) {
    const A = { open: null, drafts: new Map(), sent: new Set(), sending: null, said: "", from: null };      // from: the `place` that `said` answers
    const views = [], heardBy = [];
    const news = () => { for (const f of [...heardBy, ...views.map((v) => v.paint)]) f(); };
    const draft = (id) => A.drafts.get(id) || { choice: [], words: "" };
    if (env.keep) {
      try {
        const d = JSON.parse(env.keep.getItem(KEEP));
        for (const id of Object.keys(d)) A.drafts.set(id, { choice: arr(d[id].choice).filter((c) => str(c)), words: str(d[id].words) });
      } catch (e) { /* nothing kept, or no store: the drafts live as long as the page */ }
    }
    function setDraft(id, d) {
      if (d && (d.choice.length || d.words)) A.drafts.set(id, d); else A.drafts.delete(id);
      try { if (env.keep) env.keep.setItem(KEEP, JSON.stringify(Object.fromEntries(A.drafts))); } catch (e) { /* as above */ }
    }
    /** The questions as home.json has them now: drafts of gone ones go. What was sent stays hidden for good: a question that
     *  has its answer is never open again, and runs.json may still name it when home.json does not. */
    function heard(rows) {
      const ids = new Set(rows.filter((x) => isObj(x) && isObj(x.ask)).map((x) => x.id));
      for (const id of Array.from(A.drafts.keys())) if (!ids.has(id)) setDraft(id, null);
      for (const v of views) for (const id of Array.from(v.forms.keys())) if (!ids.has(id)) v.forms.delete(id);
    }
    async function send(id, choice, words, from) {
      if (A.sending !== null || (!choice.length && !words.trim())) return;
      A.sending = id; A.said = ""; A.from = from; news();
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
      news();
      for (const v of views) v.again();
    }

    /** `v`: {document, paint(): draw this place again, again(): read home.json again, place(): what "Send" is pressed in, cls: a class more for each control, holds(e): does a drawing that
     *  is patched (redraw.js) show the form `e` already? Then a stand-in is given for it}. One question is open at a time, first the oldest; only its "Send" sends. The open form's own elements are kept, so a redraw
     *  takes nothing away. */
    function view(v) {
      let made = 0;
      const doc = v.document, V = { forms: new Map(), composing: false, at: null, turn: 0, fresh: false, hold: false, copied: null };
      function el(tag, cls, text) {
        const e = doc.createElement(tag);
        if (cls) e.className = cls;
        if (text !== undefined && text !== null) e.textContent = String(text);
        return e;
      }
      function add(p, ...kids) { for (const k of kids) if (k) p.append(k); return p; }
      function attr(e, o) { for (const k of Object.keys(o)) e.setAttribute(k, o[k]); return e; }
      const keyed = (e, k) => { e.setAttribute("data-k", k); e.className += " hk" + (v.cls ? " " + v.cls : ""); return e; };
      const button = (cls, text, k, fn) => { const b = keyed(attr(el("button", cls, text), { type: "button" }), k); b._h = fn; R.listen(b, "click"); return b; };
      const dot = () => attr(el("span", "hdot p-needs_you"), { "aria-hidden": "true" });
      const put = (e, t) => { if (e.textContent !== t) e.textContent = t; };

      function form(x) {
        const q = x.ask, key = JSON.stringify(q), had = V.forms.get(x.id);
        if (had && had.key === key) {
          had.state();
          if (!v.holds || !v.holds(had.node)) return had.node;
          const stay = attr(el("div", "hqa"), { "data-k": had.node.getAttribute("data-k") });      // the patcher leaves the real one where it is
          stay._own = true;
          return stay;
        }
        const box = el("div", "hqa"), many = q.multi === true, opts = arr(q.options).filter((o) => isObj(o) && str(o.label));
        const known = opts.map((o) => o.label), picked = () => draft(x.id).choice.filter((c) => known.includes(c));
        box.setAttribute("data-k", "f:" + x.id + ":" + (made += 1));
        box._own = true;                                   // redraw.js leaves what is inside alone
        if (many) box.append(el("small", null, "Several may be chosen."));
        const buttons = opts.map((o, i) => {
          const b = button("hbtn hopt", null, "o" + i + ":" + x.id, (ev) => {
            if (V.fresh && ev && ev.detail > 1) return;    // the rest of a double click that opened this question
            const on = picked(), was = on.includes(o.label);
            A.open = x.id;                                 // Ve is at this one: an older question that comes in does not push it away
            setDraft(x.id, { choice: was ? on.filter((c) => c !== o.label) : many ? known.filter((c) => c === o.label || on.includes(c)) : [o.label], words: draft(x.id).words });
            state();
          });
          add(b, el("span", null, str(o.shown) || o.label), o.recommended === true ? el("em", null, "recommended") : null, str(o.description) ? el("small", null, o.description) : null);
          box.append(b);
          return b;
        });
        const words = keyed(attr(el("textarea"), { rows: "2", maxlength: "8000", "aria-label": "Your own words", placeholder: opts.length ? "Your own words, alone or with an option" : "Your answer" }), "w:" + x.id);
        words.value = draft(x.id).words;
        words.addEventListener("input", () => { A.open = x.id; setDraft(x.id, { choice: picked(), words: words.value }); state(); });
        words.addEventListener("compositionstart", () => { V.composing = true; });
        words.addEventListener("compositionend", () => { V.composing = false; env.setTimeout(v.paint, 0); });
        words.addEventListener("blur", () => { V.composing = false; });
        const go = button("hbtn", "Send", "s:" + x.id, (ev) => { if (!(V.fresh && ev && ev.detail > 1) && !V.hold) send(x.id, picked(), words.value, v.place ? v.place() : null); });
        add(box, words, go);
        function state() {
          const on = picked(), text = draft(x.id).words;
          if (!V.composing && words.value !== text) words.value = text;         // written in the other place
          buttons.forEach((b, i) => b.setAttribute("aria-pressed", on.includes(known[i]) ? "true" : "false"));
          go.disabled = A.sending !== null || V.hold || (!on.length && !words.value.trim());
          put(go, A.sending === x.id ? "Sending…" : "Send");
        }
        state();
        V.forms.set(x.id, { key, node: box, state });
        return box;
      }
      function askRow(x, open, ago) {
        const parks = str(x.ask.parks), t = add(el("div", "hmin"), str(x.ask.header) ? el("small", null, x.ask.header) : null, attr(el("div", open ? "hstrong hqt" : "hclamp hstrong", x.title), { title: x.title }),
          el("small", null, [str(x.why) + ago, parks && !open ? "waits for it: " + parks : ""].filter(Boolean).join(" · ")), parks && open ? el("small", "hqt", "Waits for it: " + parks) : null);
        if (open) return add(el("div", "hrow hask hopen"), dot(), t, form(x));
        const b = x.ask.broken ? null : button("hbtn", "Answer", "a:" + x.id, () => { A.open = x.id; A.said = ""; turned(x.id, true); v.paint(); });
        return add(el("div", "hrow hask"), dot(), t, b && add(el("div", "hacts"), b));
      }
      /** What is no question of the queue: its text, the command to copy, the link. `more`: buttons in front. */
      function plainRow(x, ago, more) {
        const cmd = str(x.command), code = cmd || str(x.refused);     // `refused`: a call that Claude Code refused in a pane, to read only
        const t = add(el("div", "hmin"), attr(el("div", "hclamp hstrong", x.title), { title: x.title }), el("small", null, str(x.why) + ago), code ? attr(el("code", null, code), { title: code }) : null);
        const acts = add(el("div", "hacts"), ...(more || []));
        if (cmd) acts.append(button("hbtn", V.copied && V.copied.id === x.id ? V.copied.word : "Copy command", "c:" + x.id, () => copy(x.id, cmd)));
        if (safeHref(x.link)) {
          const a = keyed(el("a", "hbtn", str(x.action) || "Open"), "n:" + x.id);
          a.setAttribute("href", x.link);
          acts.append(a);
        }
        return add(el("div", "hrow hask"), dot(), t, acts);
      }
      function copy(id, cmd) {
        const done = (word) => {
          V.copied = { id, word };
          v.paint();
          env.setTimeout(() => { if (V.copied && V.copied.id === id) { V.copied = null; v.paint(); } }, 2500);
        };
        Promise.resolve().then(() => env.copy(cmd)).then(() => done("Copied"), () => done("Copy failed"));
      }
      /** Another question is open now. By itself, maybe under a pointer: its "Send" waits a moment. By Ve (`own`): not. */
      function turned(id, own) {
        if (V.at === id) return;
        const n = V.turn += 1;
        V.at = id; V.fresh = id !== null; V.hold = V.fresh && !own;
        if (V.fresh) env.setTimeout(() => { if (n === V.turn) { V.fresh = V.hold = false; for (const f of V.forms.values()) f.state(); } }, HOLD);
      }
      const left = (rows) => arr(rows).filter((x) => isObj(x) && !(isObj(x.ask) && A.sent.has(x.id)));
      const agoOf = (x, now) => (num(x.since) === null ? "" : ", " + model().dur(now - x.since) + " ago");
      /** Of the rows that are `left`, the one whose form is open, or null; the forms show the drafts of now. */
      function pick(rows) {
        const can = rows.filter((x) => isObj(x.ask) && !x.ask.broken), open = can.find((x) => x.id === A.open) || can.find((x) => A.drafts.has(x.id)) || can[0] || null;
        turned(open && open.id);
        for (const f of V.forms.values()) f.state();
        return open;
      }
      const row = (x, open, now, more) => (isObj(x.ask) ? askRow(x, x === open, agoOf(x, now)) : plainRow(x, agoOf(x, now), more));
      const said = () => (A.said ? attr(el("div", "hnone", A.said), { role: "status" }) : null);
      /** What the board said to another button of this place. */
      const say = (text) => { A.said = text; A.from = v.place ? v.place() : null; news(); };
      /** What a drawing depends on besides the rows' own content. */
      const sig = (rows, open, now) => [V.copied, A.said, A.sending, open && open.id, rows.map((x) => agoOf(x, now))];
      views.push({ forms: V.forms, paint: v.paint, again: v.again });
      return { left, pick, row, said, say, sig, composing: () => V.composing };
    }

    /** Ve's questions of runs.json's `needs` whose answer was not sent here. */
    const unsent = (needs) => (A.sent.size ? needs.filter((n) => !n.ask || !A.sent.has(n.ask)) : needs);
    /** Those that say their repository as data; a server without the field gives none. */
    const questions = (needs) => unsent(needs).filter((n) => n.kind === "decision" && n.key !== undefined);
    /** -> Map repository key -> {n, since: the oldest one's}. */
    function byRepo(needs) {
      const m = new Map();
      for (const q of questions(needs)) {
        if (!q.key) continue;
        const x = m.get(q.key), at = q.since === null ? Infinity : q.since;
        if (x) { x.n += 1; x.since = Math.min(x.since, at); } else m.set(q.key, { n: 1, since: at });
      }
      return m;
    }
    return { state: A, view, heard, unsent, questions, byRepo, changed: (fn) => { heardBy.push(fn); } };
  }

  B.createAsks = createAsks;
  if (node) module.exports = { createAsks };
})();

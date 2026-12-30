/* "Waits for your approval" on Home, above "Needs you" (docs/design/STORE.md 3.2, "Approvals, as built"): what it is, whose, its risk files, its review, the whole
   change one click away, "Approve <first digits>" and "Not now". It is there, and asks the board, only while home.json says `approvals`. A click sends the
   whole version of the row that is drawn; the board refuses it when that is not what waits any more. Who is not the administrator reads what waits, and whose.
   Under node (`module` defined) it is exported for tests/test_approvals_page.py; in the page it is window.ccbApprovals. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const URL = "/api/term/approvals", EVERY = 5000, MAX_WAIT = 30000, HOLD = 1000, DIGITS = 12, KEEP = "ccbApprovalsLater";      // ms; HOLD: longer than a double click
  const str = (v) => (typeof v === "string" ? v : ""), isObj = (v) => !!v && typeof v === "object" && !Array.isArray(v), list = (v) => (Array.isArray(v) ? v : []);
  const keyOf = (x) => x.what + " " + x.version, first = (x) => x.version.slice(0, DIGITS);

  /** `env`: document, fetch, setTimeout, clearTimeout, keep (sessionStorage or null), changed() after an approval. */
  function create(env) {
    const doc = env.document;
    const S = { side: null, rows: null, admin: false, error: "", said: "", sending: "", hold: false, drawn: "", seen: "", gen: 0, timer: null, turn: 0, all: false, open: null, later: new Set(), sent: new Set() };
    try { for (const k of list(JSON.parse(env.keep.getItem(KEEP)))) if (str(k)) S.later.add(k); } catch (e) { /* nothing kept */ }

    function el(tag, cls, text) {
      const e = doc.createElement(tag);
      if (cls) e.className = cls;
      if (text !== undefined && text !== null) e.textContent = String(text);
      return e;
    }
    function button(text, tip, run) {
      const b = el("button", "hbtn", text);
      b.setAttribute("type", "button");
      if (tip) b.setAttribute("title", tip);
      b.addEventListener("click", run);
      return b;
    }
    const sec = el("section", "hp hp-approve"), head = el("div", "hhead"), title = el("h2"), note = el("span", "hnote"), body = el("div", "hbody");
    head.append(title, note);
    sec.append(head, body);
    let yes = [];                                        // the "Approve" buttons on the page: [button, key]

    function sync() {
      for (const [b, k] of yes) {
        b.disabled = S.hold || S.sending !== "";
        const t = S.sending === k ? "Approving…" : b.getAttribute("data-t");
        if (b.textContent !== t) b.textContent = t;
      }
    }
    function approveButton(x) {
      const b = button("Approve " + first(x), "Approves " + x.what + " at " + x.version, () => approve(x));
      b.setAttribute("data-t", "Approve " + first(x));
      b.className = "hbtn ap-yes";
      yes.push([b, keyOf(x)]);
      return b;
    }
    function keepLater() { try { env.keep.setItem(KEEP, JSON.stringify(Array.from(S.later))); } catch (e) { /* as long as the page lives */ } }
    function notNow(x) { S.later.add(keyOf(x)); keepLater(); close(); paint(); }

    function row(x) {
      const r = el("div", "ap-row"), files = list(x.files).map(str), more = Number(x.more) || 0, host = x.kind === "host";
      r.append(el("div", "hstrong hqt", (host ? "Host configuration " + str(x.repo) : str(x.task)) + (str(x.title) ? ": " + str(x.title) : "")));
      if (!S.admin) { r.append(el("small", null, "waits for the administrator's approval" + (str(x.whose) ? " · " + str(x.whose) + "'s" : ""))); return r; }
      r.append(el("small", null, [str(x.whose) ? str(x.whose) + "'s" : "", str(x.repo), host ? "applied on the host after your approval" : "merges after your approval"].filter(Boolean).join(" · ")));
      if (files.length) r.append(el("small", "hqt", (host ? "Changed files: " : "Risk files: ") + files.slice(0, 5).join(", ") + (files.length + more > 5 ? " and " + (files.length + more - 5) + " more" : "")));
      if (str(x.review)) r.append(el("small", "hqt", (host ? "" : "Review: ") + str(x.review)));
      if (str(x.version)) r.append(el("code", null, x.version));
      if (str(x.why)) { r.append(el("small", "hqt ap-why", "Cannot be approved now: " + str(x.why))); return r; }
      const acts = el("div", "ap-acts");
      acts.append(button("Show the change", null, () => show(x)), approveButton(x), button("Not now", "Hides it here until it changes; it goes on waiting", () => notNow(x)));
      r.append(acts);
      return r;
    }
    function paint() {
      if (!S.side) return;
      const rows = list(S.rows).filter((x) => isObj(x) && str(x.what) && !S.sent.has(keyOf(x))), put = rows.filter((x) => S.admin && S.later.has(keyOf(x))), now = S.all ? rows : rows.filter((x) => !put.includes(x));
      const sig = JSON.stringify([S.admin, S.error, S.said, S.all, put.length, S.rows === null, now]);
      if (sig === S.drawn) { sync(); return; }
      S.drawn = sig;
      const drawn = JSON.stringify(now);
      if (drawn !== S.seen) {                            // a row came or went, maybe under the pointer: no yes for a moment
        S.seen = drawn; S.hold = true;
        const n = S.turn += 1;
        env.setTimeout(() => { if (n === S.turn) { S.hold = false; sync(); } }, HOLD);
      }
      const word = S.admin ? "Waits for your approval" : "Waits for approval";
      title.textContent = word; sec.setAttribute("aria-label", word);
      note.textContent = rows.length ? String(rows.length) : "";
      yes = yes.filter(([b]) => S.open && S.open.box.contains(b));
      const said = [S.said, S.error].filter(Boolean).map((t) => { const e = el("div", "hnone", t); e.setAttribute("role", "status"); return e; });
      const none = S.rows === null ? "Loading…" : rows.length || S.error ? "" : "Nothing waits.";
      const later = put.length ? button(S.all ? "Hide what you put off" : put.length + " put off: show", null, () => { S.all = !S.all; paint(); }) : null;
      body.replaceChildren(...said, ...now.map(row), ...(none ? [el("div", "hnone", none)] : []), ...(later ? [later] : []));
      sync();
    }

    async function ask(url, opts) {
      const r = await env.fetch(url, Object.assign({ cache: "no-store", credentials: "same-origin", redirect: "error" }, opts || {}));
      let j = null;
      try { j = JSON.parse(await r.text()); } catch (e) { /* the status says enough */ }
      return { status: r.status, doc: isObj(j) ? j : {} };
    }
    const why = (r) => (r.status === 401 ? "This window's login has ended. Reload the window." : str(r.doc.error) || "The board did not answer (" + r.status + ").");
    let errors = 0;
    async function poll() {
      const gen = ++S.gen;
      if (S.timer !== null) env.clearTimeout(S.timer);
      S.timer = null;
      let r = null;
      try { r = await ask(URL); } catch (e) { /* the board is away */ }
      if (gen !== S.gen || !S.side) return;
      if (r && r.status === 200) {
        S.admin = r.doc.admin === true; S.error = str(r.doc.error); errors = 0;
        S.rows = S.error ? [] : list(r.doc.rows);
        const there = new Set(S.rows.filter(isObj).map(keyOf));
        for (const k of S.sent) if (!there.has(k)) S.sent.delete(k);
        if (!S.error) { for (const k of S.later) if (!there.has(k)) S.later.delete(k); keepLater(); }
        if (S.open && !S.error && !there.has(keyOf(S.open.x))) gone();
      } else { errors += 1; S.error = r ? why(r) : "What waits could not be read. The board tries again."; }
      try { paint(); } finally { S.timer = env.setTimeout(poll, Math.min(MAX_WAIT, EVERY * Math.pow(2, Math.min(3, errors)))); }
    }

    async function approve(x) {
      if (S.hold || S.sending) return;
      S.sending = keyOf(x); S.said = ""; sync();
      let said = "The click did not reach the board. Nothing is known to be approved: look again.";
      try {
        const r = await ask(URL, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ what: x.what, version: x.version }) });
        said = r.status === 200 ? "Approved: " + x.what + " at " + first(x) + "." : why(r);
        if (r.status === 200) S.sent.add(keyOf(x));
      } catch (e) { /* as said */ }
      S.sending = ""; S.said = said;
      close(); paint(); poll();
      if (env.changed) env.changed();
    }

    // ---- the whole change, over the page
    function close() {
      if (!S.open) return;
      const o = S.open;
      S.open = null;
      o.back.remove();
      yes = yes.filter(([b]) => !o.box.contains(b));
      if (o.from && o.from.focus) o.from.focus();
    }
    /** The version in the open dialog waits no more: it can be read, not approved. */
    function gone() {
      const o = S.open;
      yes = yes.filter(([b]) => !o.box.contains(b));
      o.acts.replaceChildren(o.shut);
      o.say.textContent = "The list changed: this version does not wait any more.";
    }
    async function show(x) {
      close();
      const back = el("div", "ap-back"), box = el("div", "ap-box"), acts = el("div", "ap-acts"), say = el("p", "ap-say", "Loading the change…"), text = el("pre", "ap-diff");
      const shut = button("Close", null, close);
      box.setAttribute("role", "dialog"); box.setAttribute("aria-modal", "true"); box.setAttribute("aria-label", "The change of " + x.what);
      say.setAttribute("role", "status"); text.setAttribute("tabindex", "0");
      box.append(el("h2", "hqt", x.what + (str(x.title) ? ": " + str(x.title) : "")), el("code", null, x.version), say, text, acts);
      acts.append(shut);
      back.append(box);
      back.addEventListener("click", (ev) => { if (ev.target === back) close(); });
      back.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") { close(); ev.preventDefault(); return; }
        if (ev.key !== "Tab") return;
        const can = [text, ...acts.childNodes].filter((e) => !e.disabled), at = can.indexOf(doc.activeElement);
        can[(at + (ev.shiftKey ? can.length - 1 : 1)) % can.length].focus();
        ev.preventDefault();
      });
      const o = S.open = { x, back, box, acts, say, shut, from: doc.activeElement };
      doc.body.append(back);
      shut.focus();
      let r = null;
      try { r = await ask(URL + "?what=" + encodeURIComponent(x.what) + "&version=" + encodeURIComponent(x.version)); } catch (e) { /* said below */ }
      if (S.open !== o || say.textContent !== "Loading the change…") return;
      if (!r || r.status !== 200 || r.doc.version !== x.version) { say.textContent = r ? why(r) : "The change could not be read. Close this and try again."; return; }
      say.textContent = r.doc.cut === true ? "The change is longer than this window shows: it is cut at the end. `ccbridge approval show " + x.what + " --patch` shows all of it." : "";
      text.replaceChildren(...parts(str(r.doc.patch)));
      acts.append(approveButton(x), button("Not now", null, () => notNow(x)));
      sync();
    }
    /** The change as spans of lines of one kind, each a text. */
    function parts(patch) {
      const out = [];
      let kind = null, buf = [], inHunk = false;
      const flush = () => { if (buf.length) out.push(el("span", kind || null, buf.join("\n") + "\n")); buf = []; };
      for (const ln of patch.split("\n")) {
        if (ln.startsWith("diff --git ")) inHunk = false; else if (ln.startsWith("@@")) inHunk = true;
        const k = !inHunk ? "ap-f" : ln.startsWith("@@") ? "ap-h" : ln[0] === "+" ? "ap-a" : ln[0] === "-" ? "ap-d" : "";
        if (k !== kind) { flush(); kind = k; }
        buf.push(ln);
      }
      flush();
      return out;
    }

    /** `side`: the column the panel belongs in; null: approvals are off or Home is not shown. */
    function place(side) {
      if (side === S.side) return;
      S.side = side;
      if (side) { S.drawn = ""; side.insertBefore(sec, side.childNodes[0] || null); paint(); poll(); return; }
      S.gen += 1;
      if (S.timer !== null) env.clearTimeout(S.timer);
      S.timer = null;
      close(); sec.remove();
    }
    return { place, state: S };
  }

  const api = { create };
  if (node) module.exports = api; else window.ccbApprovals = api;
})();

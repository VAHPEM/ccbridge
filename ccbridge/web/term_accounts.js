/* ccbridge Terminal tab, the Claude account beside a repository's name and its menu (GET /api/term/accounts; the question: accounts.js). Nothing of it
   is drawn with one account.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const node = typeof module !== "undefined" && module.exports;
  const L = node ? require("./term_base.js") : window.ccbTermParts;
  const C = node ? require("./accounts.js") : window.ccbAccounts;
  const { isStr, str } = L;
  const EVERY_MS = 30000;

  L.parts.push(function (A) {
    const { env, S, doc, api, el, button, setDisabled, main } = A;
    const filterBox = { focus: () => {} };                     // its row went: the focus stays where it is
    const nowMs = () => (env.now ? env.now() : Date.now());
    const T = { doc: null, at: null, busy: false, asking: false, again: false };

    const several = () => !!T.doc && T.doc.several === true && Array.isArray(T.doc.repos) && Array.isArray(T.doc.accounts);
    const rowOf = (key) => (several() ? T.doc.repos.find((r) => r && r.key === key) || null : null);

    /** Read again when it is older than EVERY_MS (asked at each poll), or at once (`force`). With an open menu also what each account misses in its repository. */
    async function loadAccounts(force) {
      if (T.busy) { T.again = T.again || !!force; return; }
      if (!S.shown || S.locked || doc.hidden || (!force && T.at !== null && nowMs() - T.at < EVERY_MS)) return;
      const key = S.menu && S.menu.acct;
      T.busy = true;
      T.at = nowMs();
      try {
        const j = await api("GET", C.PATH + (key ? "?repo=" + encodeURIComponent(key) : ""));
        const same = JSON.stringify(j) === JSON.stringify(T.doc);
        T.doc = j;
        if (S.shown && !same) news();
      } catch (e) { /* the names stay as they were read; the next poll asks again */ }
      T.busy = false;
      if (T.again) { T.again = false; loadAccounts(true); }
    }

    function news() {
      if (!S.shown || A.hold(A.list, news)) return;            // the open menu stands in the list
      if (S.menu && S.menu.acct && !rowOf(S.menu.acct)) A.closeMenu(false);
      paintMenu();
      A.renderList();
    }

    /** The button of a repository's row, or null: one account, or a repository that is not in the answer. */
    function accountButton(r) {
      const x = rowOf(r.key);
      if (!x) return null;
      const name = str(x.account), n = Number.isInteger(x.changing) ? x.changing : 0;
      const more = str(x.why) || str(x.held) || (n ? n + (n === 1 ? " pane still changes to it" : " panes still change to it") : "");
      const b = button("tacct" + (name && !str(x.held) ? "" : " terr"), name || "no account", "Claude account of " + r.name + ": " + (name || "none") + (more ? ", " + more : ""), () => toggle(r.key));
      b.setAttribute("title", "Claude account" + (more ? ": " + more : ""));
      b.setAttribute("data-k", "tacct:" + r.key);
      b.setAttribute("aria-haspopup", "menu");
      b.setAttribute("aria-expanded", S.menu && S.menu.acct === r.key ? "true" : "false");
      if (n) b.append(el("span", "tacctc", "changing"));
      return b;
    }
    const buttonOf = (key) => A.list.findAll ? A.list.findAll((e) => e.tagName === "BUTTON" && e.getAttribute("data-k") === "tacct:" + key)[0] || null
      : Array.from(A.list.querySelectorAll("button.tacct")).find((e) => e.getAttribute("data-k") === "tacct:" + key) || null;
    /** The repository whose account button has the focus (ArrowDown opens its menu, as "+" does). */
    function accountFocus() {
      const k = doc.activeElement && doc.activeElement.getAttribute ? doc.activeElement.getAttribute("data-k") : "";
      return isStr(k) && k.startsWith("tacct:") ? k.slice(6) : null;
    }
    function toggle(key) {
      const mine = S.menu && S.menu.acct === key;
      A.closeMenu(!!mine);
      if (!mine) openAccounts(key);
    }
    /** The menu stands in the list, under its row: the list scrolls, and would cut a floating one. */
    function openAccounts(key) {
      if (!rowOf(key)) return;
      A.closeMenu(false);
      const box = el("div", "tmenu tacctm");
      box.setAttribute("role", "menu");
      box.setAttribute("aria-label", "Claude account");
      S.menu = { acct: key, wrap: box, box, items: [], opener: () => buttonOf(key) || filterBox, closed: () => { const b = buttonOf(key); if (b) b.setAttribute("aria-expanded", "false"); } };
      paintMenu();
      A.renderList();
      const f = S.menu.items.find((x) => x.on && !x.b.disabled) || S.menu.items.find((x) => !x.b.disabled);
      if (f) f.b.focus();
      loadAccounts(true);                                 // as it is now, with what each account misses here
    }
    function paintMenu() {
      const m = S.menu, x = m && m.acct ? rowOf(m.acct) : null;
      if (!x) return;
      const names = T.doc.accounts.filter((a) => a && isStr(a.name)), cannot = x.cannot && typeof x.cannot === "object" ? x.cannot : {};
      if (m.items.length !== names.length || m.items.some((it, i) => it.name !== names[i].name)) {
        m.items = names.map((a) => {
          const b = button("tmi", null, null, () => { const on = it.on; A.closeMenu(true); if (!on) choose(m.acct, a.name); }), note = el("span", "tmn", ""), word = el("span", null, a.name);
          const it = { name: a.name, b, note, word, on: false };
          b.setAttribute("role", "menuitemradio");
          b.setAttribute("tabindex", "-1");
          b.setAttribute("data-k", "tacct-m:" + a.name);
          b.append(word, note);
          return it;
        });
        m.box.replaceChildren(...m.items.map((it) => it.b));
      }
      m.items.forEach((it, i) => {
        const a = names[i], why = a.state === "missing" ? C.stateText(a, nowMs() / 1000) : isStr(cannot[a.name]) ? "not ready here: " + cannot[a.name] : "";
        it.on = a.name === x.account;
        it.b.setAttribute("aria-checked", it.on ? "true" : "false");
        it.word.textContent = (it.on ? "✓ " : "") + a.name;
        it.note.textContent = why || C.stateText(a, nowMs() / 1000);
        setDisabled(it.b, !!why && !it.on);
      });
    }
    async function choose(key, name) {
      if (T.asking || S.locked) return;
      T.asking = true;
      try {
        await C.ask({ doc, host: main, api, account: name, repos: [key], opener: { focus: () => { const b = buttonOf(key); if (b) b.focus(); } },
          onLocked: () => {},                                  // api() already put the tab in its locked state
          beforeShow: A.dropAsk, onShow: (d) => { S.dlg = d; }, onClose: (d) => { if (S.dlg === d) S.dlg = null; },
          onDone: () => { loadAccounts(true); } });
      } finally { T.asking = false; }
    }

    Object.assign(A, { loadAccounts, accountButton, accountFocus, openAccounts });
  });
})();

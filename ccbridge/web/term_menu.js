/* ccbridge Terminal tab, the in-page confirm and the "+" menu, with their keys. "Claude Code" starts the next free Claude
   pane (1-5, LIMIT), "Terminal" the repo's one plain shell (pane 0); an item at its limit is disabled and says
   why, "+" itself when both are.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const R = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const { LIMIT, PLUS_KINDS, plusLimit, PLUS_FULL, paneDef } = L;

  L.parts.push(function (A) {
    const { S, doc, el, button, main, paneBy, setDisabled, ensureAdapter, alive } = A;

    /** The open dialog's keys (review R3 F7), on the document in the capture phase (before a pane's xterm sees them):
     *  Escape cancels, Tab / Shift+Tab stay inside the dialog. Enter is left to the browser: it presses the focused
     *  button. */
    function dlgKey(e) {
      const d = S.dlg;
      if (!d || !d.box.parentNode) { menuKey(e); return; }
      const stop = () => { if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); };
      if (e.key === "Escape") { stop(); d.cancel(); }
      else if (e.key === "Tab") {
        const f = d.box.findAll ? d.box.findAll(focusable) : Array.from(d.box.querySelectorAll("button")).filter(focusable);
        const i = f.indexOf(doc.activeElement);
        let to = null;
        if (i < 0) to = e.shiftKey ? f[f.length - 1] : f[0];
        else if (e.shiftKey && i === 0) to = f[f.length - 1];
        else if (!e.shiftKey && i === f.length - 1) to = f[0];
        if (to || !f.length) stop();
        if (to && to.focus) to.focus();
      }
    }
    function focusable(x) { return x.tagName === "BUTTON" && !x.disabled; }
    /** The open "+" menu's keys: arrows / Home / End move, Enter chooses (Space: the browser's click), Escape closes
     *  it back to "+", Tab closes it and moves on. ArrowDown on "+" opens it. */
    function menuKey(e) {
      const stop = () => { if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); };
      const m = S.menu;
      if (!m) {
        if (e.key === "ArrowDown" && S.plus && doc.activeElement === S.plus && !S.plus.disabled) { stop(); openMenu(); }
        else if (e.key === "ArrowDown" && A.accountFocus() !== null) { stop(); A.openAccounts(A.accountFocus()); }
        return;
      }
      if (e.key === "Escape") { stop(); closeMenu(true); return; }
      if (e.key === "Tab") { closeMenu(true); return; }       // the browser then moves on from "+"
      const f = m.items.map((x) => x.b).filter(focusable);
      const i = f.indexOf(doc.activeElement);
      if (e.key === "Enter") {
        if (i < 0) return;
        stop();
        if (!e.repeat) f[i].click();                          // a held Enter that opened the menu chooses nothing
        return;
      }
      const to = e.key === "ArrowDown" ? (i + 1) % f.length : e.key === "ArrowUp" ? (i <= 0 ? f.length : i) - 1
        : e.key === "Home" ? 0 : e.key === "End" ? f.length - 1 : null;
      if (to === null) return;
      stop();
      if (f[to]) f[to].focus();
    }
    /** A press outside the open "+" menu closes it (the press itself still does what it does). */
    function menuPress(e) {
      if (!S.menu) return;
      for (let n = e.target; n; n = n.parentNode) if (n === S.menu.wrap) return;
      closeMenu(false);
    }
    if (doc.addEventListener) {
      doc.addEventListener("keydown", dlgKey, true);
      doc.addEventListener("mousedown", menuPress, true);
    }
    /** The in-page confirm (never window.confirm): one at a time, a newer one or closing the repo answers false; with
     *  `owner` (a pane) also when its card goes. */
    function ask(text, okLabel, owner) {
      dropAsk();
      return new Promise((resolve) => {
        const box = el("div", "tconfirm");
        box.setAttribute("role", "alertdialog");
        box.setAttribute("aria-label", text);
        const done = (v) => { if (S.dlg !== d) return; S.dlg = null; if (box.parentNode) box.parentNode.removeChild(box); resolve(v); };
        const ok = button("tb tok", okLabel, null, () => done(true));
        const no = button("tb", "Cancel", null, () => done(false));
        const row = el("div", "trow");
        row.append(ok, no);
        const line = el("p", null, text);
        box.append(line, row);
        const say = (t) => { if (line.textContent !== t) { line.textContent = t; box.setAttribute("aria-label", t); } };
        const d = { box, done, say, owner, cancel: () => done(false) };     // say: the question's text, changed in place
        S.dlg = d;
        main.append(box);
        try { if (no.focus) no.focus(); } catch (e) { /* no focus in this DOM */ }
      });
    }
    function dropAsk() { if (S.dlg) S.dlg.done(false); }
    function freePane() {
      for (let n = 1; n <= LIMIT; n++) if (!paneBy(n)) return n;
      return null;
    }
    const openNums = () => S.panes.map((p) => p.def.pane);
    /** "+" and its open menu's items: disabled at the limits (`plusLimit`), with the reason. */
    function paintPlus() {
      if (!S.plus) return;
      const why = PLUS_KINDS.map(([k]) => plusLimit(k, openNums()));
      const full = why.every((w) => w);
      setDisabled(S.plus, !S.ready || full);                  // ready: the panes list was read
      S.plus.setAttribute("title", S.ready && full ? PLUS_FULL : "New pane: Claude Code or Terminal");
      if (!S.menu || S.menu.acct) return;                     // the accounts' menu (term_accounts.js)
      if (full) { closeMenu(false); return; }
      S.menu.items.forEach((x, i) => {
        setDisabled(x.b, !!why[i]);
        R.setText(x.note, why[i]);
      });
    }
    function openMenu() {
      if (!S.plus || S.plus.disabled) return;
      if (S.menu && S.menu.acct) closeMenu(false);
      if (S.menu) return;
      const box = el("div", "tmenu");
      box.setAttribute("role", "menu");
      box.setAttribute("aria-label", "new pane");
      const items = PLUS_KINDS.map(([k, word]) => {
        const b = button("tmi", null, null, () => { closeMenu(false); onPlus(k); });
        b.setAttribute("role", "menuitem");
        b.setAttribute("tabindex", "-1");
        const note = el("span", "tmn", "");
        b.append(el("span", null, word), note);
        return { b, note };
      });
      box.append(...items.map((x) => x.b));
      const wrap = S.plus.parentNode;
      wrap.append(box);
      S.menu = { wrap, box, items };
      S.plus.setAttribute("aria-expanded", "true");
      paintPlus();
      const first = items.find((x) => focusable(x.b));
      if (first) first.b.focus();
    }
    function closeMenu(back) {
      const m = S.menu;
      if (!m) return;
      S.menu = null;
      if (m.box.parentNode) m.box.parentNode.removeChild(m.box);
      if (m.acct) {
        m.closed();
        if (back) m.opener().focus();
        return;
      }
      if (!S.plus) return;
      S.plus.setAttribute("aria-expanded", "false");
      if (back && S.plus.focus) S.plus.focus();
    }
    /** A choice of the "+" menu: the next free Claude pane, or the shell (pane 0), gets a card (the layout grows), focus
     *  and a start (its number is taken at once, so a double click or a close in flight never hands it out twice). */
    function onPlus(kind) {
      if (plusLimit(kind, openNums())) return;
      const n = kind === "shell" ? 0 : freePane();
      if (n === null || S.open === null || !S.ready) return;   // before the list: a known pane would be mounted twice
      const p = A.buildPane(paneDef(n), S.open, S.gen);
      if (S.max !== null) S.max = null;          // the new pane is seen at once
      A.addPane(p);
      ensureAdapter().then((ad) => {
        if (!alive(p)) return;
        A.mount(p, ad);
        if (p.term) p.term.focus();
        p.busy = false;
        A.paint(p);
        A.doStart(p, false).then((ok) => { if (ok) A.attach(p); });
      });
    }

    Object.assign(A, { dropAsk, paintPlus, ask, closeMenu, openMenu });
  });
})();

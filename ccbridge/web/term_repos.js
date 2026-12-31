/* ccbridge Terminal tab, the repo column: the list (filter, rename status, waiting badge, plans button), "+ New", delete.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const RD = typeof module !== "undefined" && module.exports ? require("./board_repo_dialog.js") : window.ccbRepoDialog;
  const R = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const { REPOS_RETRY_MS, orderRepos, normalizeRepos, GONE_TRIES, validKey, isStr, str, filterRepos, termHash,
    shortPath, renameSeenKey, renameLine, waitText, quietText, runningText, planLabels } = L;
  const NAMES_MS = 10000;              // a plan's name that has not come by then: its place is given to the title

  L.parts.push(function (A) {
    const { env } = A;
    const { S, doc, hold, setDisabled, bNewRepo, api, dropAsk, el, button, main, list } = A;

    function retryRepos() {
      if (!S.shown || doc.hidden) return;
      if (S.reposTimer !== null) env.clearTimeout(S.reposTimer);
      S.reposTimer = env.setTimeout(() => { S.reposTimer = null; if (S.shown && !doc.hidden) loadRepos(); }, REPOS_RETRY_MS);
    }
    async function loadRepos(force) {
      if (S.reposBusy && !force) return;
      S.reposBusy = true;
      if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
      try {
        const res = await env.fetch("/api/term/repos", { cache: "no-store", credentials: "same-origin", redirect: "error" });
        if (res.status === 503) throw Object.assign(new Error(str(JSON.parse(await res.text()).error)), { down: true });
        if (res.status !== 200) throw new Error("HTTP " + res.status);
        const before = S.repos ? S.repos.length : null;
        S.repos = orderRepos(normalizeRepos(JSON.parse(await res.text())), S.made);
        S.reposErr = "";
        if (before !== S.repos.length && env.onChange) env.onChange();
        // The open repo left the list: matched by the path it had when it was opened, not by the previous list (one
        // read in the middle of a rename has neither its old entry nor `renamedFrom`), so the list is read again a
        // few times (GONE_TRIES, then nothing more) until the rename is recorded.
        const gone = S.at !== null && S.at.key === S.key && S.at.path && !S.repos.some((r) => r.key === S.key);
        const moved = gone ? S.repos.find((r) => r.renamedFrom === S.at.path) : null;
        if (moved && S.shown) { if (env.go) env.go(moved.key); else A.show(moved.key); }   // the open repo was renamed
        else if (gone && S.gone < GONE_TRIES) { S.gone++; retryRepos(); }
      } catch (e) {
        S.reposErr = e && e.down === true && e.message ? e.message.slice(0, 200) : "Repositories could not be loaded (" + String(e && e.message || e).slice(0, 120) + "); retrying.";
        retryRepos();
      } finally {
        S.reposBusy = false;
      }
      if (S.shown) { renderList(); A.sync(); }
      if (!S.reposErr) wantedPlans(true);
    }
    /** "+ New": POST /api/term/repos/new, then the list again and the new repository opened (panes 0 and 1 start). */
    async function onNewRepo() {
      if (S.newBusy || S.locked) return;
      S.newBusy = true;
      S.newErr = "";
      setDisabled(bNewRepo, true);
      try {
        const j = await api("POST", "/api/term/repos/new", {});
        if (!j || !validKey(j.key)) throw new Error("bad answer");
        S.made[j.key] = env.now ? env.now() : Date.now();
        await loadRepos(true);
        if (env.go) env.go(j.key); else A.show(j.key);
      } catch (e) {
        if (!(e && e.status === 401)) S.newErr = "New repository failed: " + String(e && e.message || e).slice(0, 200);
      } finally {
        S.newBusy = false;
        setDisabled(bNewRepo, false);
        if (S.shown) renderList();
      }
    }

    /** The sidebar's delete (the trash can on a repo row): POST /api/term/repos/delete {repo} for the preview (dirty,
     *  refusal), then an in-page dialog (never window.confirm) naming the folder and the Trash, warning about
     *  uncommitted changes. One click on Move to Trash sends {repo, confirm: its name} (the server checks it); the
     *  focus starts on Cancel, so a stray Enter deletes nothing. After a delete the repo leaves the list and the view
     *  goes to the next repo (or the empty Terminal tab). */
    async function onDelete(r, opener) {
      if (S.delBusy || S.locked) return;
      S.delBusy = true;
      dropAsk();
      try {
        await RD.open({ doc, host: main, mode: "delete", repo: r, api, opener,
          onLocked: () => {},                                  // a 401: api() already put the tab in its locked state
          beforeShow: dropAsk,
          onShow: (d) => { S.dlg = d; },
          onClose: (d) => { if (S.dlg === d) S.dlg = null; },
          onDone: () => { afterDelete(r.key); } });
      } finally { S.delBusy = false; }
    }
    async function afterDelete(key) {
      const shown = filterRepos(S.repos || [], S.q);
      const i = shown.findIndex((x) => x.key === key);
      const rest = shown.filter((x) => x.key !== key);
      const next = rest.length ? rest[Math.min(Math.max(i, 0), rest.length - 1)] : null;
      if (S.open === key) A.closeRepo();
      if (S.at && S.at.key === key) S.at = null;       // deleted here, not renamed: nothing to follow
      S.repos = (S.repos || []).filter((x) => x.key !== key);
      delete S.made[key];
      if (env.onChange) env.onChange();     // the reload below sees the filtered count: it would not tell the board
      await loadRepos(true);
      const target = next && S.repos.some((x) => x.key === next.key) ? next.key : (S.repos[0] ? S.repos[0].key : null);
      if (env.go) env.go(target); else A.show(target);
    }

    // ---- sidebar
    let rows = new Map();                                      // repo key -> its row in the list: the same element while it is listed
    /** The repo as the list has it now: a row outlives the answer it was made from. */
    const current = (r) => (S.repos || []).find((x) => x.key === r.key) || r;
    /** A row as it has to look now, made anew; `renderList` patches the one in the list to it. */
    function rowOf(r, twice) {
      const on = r.key === S.key;
      const a = el("a", on ? "trepo on" : "trepo");
      a.setAttribute("href", termHash(r.key));
      a.setAttribute("title", r.path || r.name);
      if (on) a.setAttribute("aria-current", "page");
      a.setAttribute("data-k", "trepo:" + r.key);
      const marks = A.marksOf(r.key), named = A.namesOf(r.key);
      a.append(el("span", "tn", r.name), A.marksEl(marks, named), el("span", twice ? "tp same" : "tp", shortPath(r.path)));
      const rl = S.renameSeen.has(renameSeenKey(r)) ? null : renameLine(r.rename);
      const line = (cls, text, tip) => { const x = el("span", cls, text); x.setAttribute("title", tip); a.append(x); };   // the column may cut it: whole on hover
      if (rl) line(rl[1] ? "trst " + rl[1] : "trst", rl[0], rl[2]);
      const wt = waitText(S.waiting.get(r.key), named);
      const qt = quietText(S.quiet.get(r.key));
      const rt = runningText(S.running.get(r.key));
      const asked = asksOf(r), at = asked ? askedText(asked.n) : "";
      if (at) line("twait tasks", at, at);                       // first: Ve's questions, answered in the plans dialog
      if (wt) line("twait", wt, wt);
      if (rt) line("trunning", rt, rt);
      else if (!wt && qt && !(asked && S.quiet.get(r.key).asks)) line("tquiet " + S.quiet.get(r.key).kind, qt, qt);
      else if (!wt && !rl) {
        const any = marks.some((m) => m.word), up = marks.some((m) => m.word && m.word !== "stopped");
        a.append(el("span", "tidle", !any ? "closed" : up ? "idle" : "stopped"));
      }
      a.append(...A.paneLines(marks, named));
      const w = el("div", "trepow" + (on ? " on" : ""));
      const del = button("tdel", "", "Move " + r.name + " to the Trash", () => { onDelete(current(r), del); });
      del.setAttribute("title", "Move to the Trash\u2026");
      del.setAttribute("data-k", "tdel:" + r.key);
      const can = el("span", "tcan");                    // the trash can, drawn by board.css
      can.setAttribute("aria-hidden", "true");
      del.append(can);
      w.append(del, a);                                    // beside the link, not in it: its click never opens the repo
      const acct = A.accountButton(r);
      if (acct) w.append(acct);
      if (env.plans) w.append(plansButton(r));
      return w;
    }
    const news = () => { if (S.shown) renderList(); };
    // ---- the order: who asks Ve comes first, the oldest question before the others; the rest as the list has them. No row
    // moves under Ve's hand (the pointer over the list, a press in it, the focus in it): the order waits until it left
    let order = null, over = false;                    // the keys as they stand
    const inHand = () => (over && !(list.matches && !list.matches(":hover"))) || !!(doc.activeElement && doc.activeElement !== list && list.contains(doc.activeElement));
    function ordered() {
      const at = new Map(S.repos.map((r, i) => [r.key, i])), asks = new Map(S.repos.map((r) => [r.key, asksOf(r)]));
      if (order && inHand()) {
        const was = new Map(order.map((k, i) => [k, i])), place = (r) => (was.has(r.key) ? was.get(r.key) : order.length + at.get(r.key));
        return S.repos.slice().sort((a, b) => place(a) - place(b));
      }
      const first = S.repos.filter((r) => asks.get(r.key)).sort((a, b) => {
        const x = asks.get(a.key).since, y = asks.get(b.key).since;
        return x === y ? at.get(a.key) - at.get(b.key) : x < y ? -1 : 1;
      });
      return first.concat(S.repos.filter((r) => !asks.get(r.key)));
    }
    /** The hand may have left: the order that waited, and only that, is drawn. */
    function letGo() { if (S.shown && S.repos && order && !inHand() && ordered().map((r) => r.key).join() !== order.join()) renderList(); }
    if (list.addEventListener) {
      for (const type of ["pointerenter", "pointerover"]) list.addEventListener(type, () => { over = true; });
      for (const type of ["pointerleave", "pointercancel"]) list.addEventListener(type, () => { over = false; letGo(); });
      list.addEventListener("focusout", () => { env.setTimeout(letGo, 0); });      // the next element has the focus only then
    }
    /** The list as it has to be now. A row that is there already stays the same element, so its hover, tooltip and focus
     *  stay; during a press in the list all of it waits for the release (redraw.js). */
    function renderList() {
      if (hold(list, news)) return;
      const kids = [], next = new Map();
      if (S.newErr) kids.push(el("div", "tempty terr", S.newErr));
      if (S.repos === null) kids.push(el("div", "tempty", S.reposErr || "Loading…"));
      else {
        if (S.reposErr) kids.push(el("div", "tempty terr", S.reposErr));
        const all = ordered(), shown = filterRepos(all, S.q);
        order = all.map((r) => r.key);
        for (const r of shown) {
          const is = rowOf(r, S.repos.some((x) => x !== r && x.name === r.name)), was = rows.get(r.key);
          if (was) R.morph(was, is);
          next.set(r.key, was || is);
          kids.push(was || is);
          if (S.menu && S.menu.acct === r.key) kids.push(S.menu.box);
        }
        if (!shown.length) kids.push(el("div", "tempty", S.repos.length ? "No repository matches." : "No repositories."));
      }
      if (S.menu && S.menu.acct && !kids.includes(S.menu.box)) A.closeMenu(false);      // its row is filtered out or gone
      const f = doc.activeElement, had = f && f.getAttribute ? f.getAttribute("data-k") : null;
      const top = list.scrollTop;
      R.place(list, kids);
      if (top !== undefined && list.scrollTop !== top) list.scrollTop = top;
      rows = next;
      S.plansSig = plansSig();
      S.marksSig = marksSig();
      if (had && /^t(plans|repo|del|acct|acct-m):/.test(had)) {       // a row that had to move lost the focus: it gets it back
        const b = (list.findAll ? list.findAll((e) => e.tagName === "BUTTON" || e.tagName === "A") : Array.from(list.querySelectorAll("button,a")))
          .find((e) => e.getAttribute("data-k") === had);
        if (b && b.focus && doc.activeElement !== b) b.focus();
      }
    }
    /** A repo row's plans button (right edge): the board's plans dialog for that repo (env.plans, board.js), a
     *  badge with its open / running plans, or, in the "need" colour, with the number of its questions for Ve. Beside the link: its click never selects the repo nor starts panes. */
    function plansButton(r) {
      const n = plansCount(r), asked = asksOf(r), plans = n ? n + (n === 1 ? " open plan" : " open plans") : "";
      const words = asked ? askedText(asked.n) + (plans ? ", " + plans : "") : plans;
      const b = button(asked ? "tplans need" : "tplans", "", asked ? r.name + ": " + words : "Plans of " + r.name, () => { openPlans(current(r)); });
      b.setAttribute("data-k", "tplans:" + r.key);
      b.setAttribute("title", words || "Plans");
      b.setAttribute("aria-haspopup", "dialog");
      const ic = el("span", "tpl");                         // the plan icon, drawn by board.css
      ic.setAttribute("aria-hidden", "true");
      b.append(ic);
      if (asked || n) b.append(el("span", "tpc", String(asked ? asked.n : n)));
      return b;
    }
    const planNamed = new Map();                       // repo key -> {labels, at}: its last names, of which question
    let planAsked = 0, planOut = 0;                    // the newest question; the same while it is out, else 0
    /** The dialog with the repo's plans, at once: with the names of the last answer for it. The names "P<n>: title"
     *  (names.plans_order, the panes read's `plan_labels`) follow; without an answer the names known so far stay. */
    async function openPlans(r) {
      const n = ++planAsked, known = () => (planNamed.get(r.key) || {}).labels || null;
      const over = () => { if (planOut === n) planOut = 0; };
      const give = (labels) => { over(); if (n === planAsked) env.plans.names(r, labels); };
      planOut = n;
      env.plans.open(r, { labels: known(), waiting: true });
      const timer = env.setTimeout(() => give(known()), NAMES_MS);
      try {
        const labels = planLabels(await api("GET", "/api/term/panes?repo=" + encodeURIComponent(r.key)));
        const had = planNamed.get(r.key);
        // [] says that the names could not be read (termpoll.plan_labels): the ones known stay; null: a server without them
        if ((!had || had.at < n) && !(labels && !labels.length)) planNamed.set(r.key, { labels, at: n });
        over();
        env.plans.names(r, known(), planOut > 0);       // also an earlier question's: it names the same repository
      } catch (e) {
        give(known());
      }
      env.clearTimeout(timer);
    }
    function plansCount(r) {
      let n = 0;
      try { n = env.plans.count(r); } catch (e) { n = 0; }
      return Number.isInteger(n) && n > 0 ? n : 0;
    }
    /** {n, since} of the questions for Ve about a repo, or null. */
    function asksOf(r) { return (env.plans && env.plans.asks && env.plans.asks(r)) || null; }
    const askedText = (n) => n + (n === 1 ? " question" : " questions") + " for you";
    let wanted = null;                                 // the repo whose dialog a notice's click asks for
    /** Only its dialog: no repo is selected, so no pane opens. A key that the list does not have: the page as it is. */
    function openPlansOf(key) {
      wanted = validKey(key) ? key : null;
      if (wanted && S.repos && !wantedPlans(false)) loadRepos();        // else the first read of the list, which is on its way
    }
    function wantedPlans(last) {
      const r = wanted && S.shown && env.plans ? (S.repos || []).find((x) => x.key === wanted) : null;
      if (r || last) wanted = null;
      if (r) openPlans(r);
      return !!r;
    }
    function plansSig() {
      return env.plans && S.repos ? S.repos.map((r) => { const q = asksOf(r); return plansCount(r) + (q ? ":" + q.n + ":" + q.since : ""); }).join(",") : "";
    }
    /** The board's runs changed: re-draw the rows when a plans badge moved (board.js calls it on every render). */
    function plansChanged() { if (S.shown && env.plans && plansSig() !== S.plansSig) renderList(); }

    function marksSig() { return S.repos ? JSON.stringify(S.repos.map((r) => [A.marksOf(r.key), A.namesOf(r.key)])) : ""; }
    /** A pane's state changed (here or in the poll): the rows again when a mark moved. */
    function marksChanged() { if (S.shown && S.repos && marksSig() !== S.marksSig) renderList(); }

    Object.assign(A, { onNewRepo, renderList, loadRepos, openPlansOf, plansChanged, marksChanged });
  });
})();

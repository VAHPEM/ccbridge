/* ccbridge Terminal tab, the repo column: the list (filter, rename status, waiting badge, plans button), "+ New", delete.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { REPOS_RETRY_MS, orderRepos, normalizeRepos, GONE_TRIES, validKey, isStr, str, filterRepos, termHash,
    shortPath, renameSeenKey, renameLine, waitText, quietText, runningText } = L;

  L.parts.push(function (A) {
    const { env } = A;
    const { S, doc, setDisabled, bNewRepo, api, dropAsk, el, button, main, list } = A;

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
        S.reposErr = "Repositories could not be loaded (" + String(e && e.message || e).slice(0, 120) + "); retrying.";
        retryRepos();
      } finally {
        S.reposBusy = false;
      }
      if (S.shown) { renderList(); A.sync(); }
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
      let pre = null, err = "";
      try { pre = await api("POST", "/api/term/repos/delete", { repo: r.key }); } catch (e) {
        if (e && e.status === 401) { S.delBusy = false; return; }
        err = String(e && e.message || e).slice(0, 300);
      }
      S.delBusy = false;
      const name = pre && isStr(pre.name) ? pre.name : r.name;
      const box = el("div", "tconfirm tdeldlg");
      box.setAttribute("role", "alertdialog");
      box.setAttribute("aria-label", "Move " + name + " to the Trash");
      const done = () => { if (S.dlg !== d) return; S.dlg = null; if (box.parentNode) box.parentNode.removeChild(box); };
      const cancel = () => {
        done();
        try { if (opener && opener.isConnected !== false && opener.focus) opener.focus(); } catch (e) { /* no focus */ }
      };
      const d = { box, done, cancel };
      const msg = el("p", "tderr hidden", "");
      const row = el("div", "trow");
      const no = button("tb", pre && !pre.refusal && !err ? "Cancel" : "Close", null, cancel);
      box.append(el("p", "tdt", "Delete \u201c" + name + "\u201d?"));
      if (err || !pre || pre.refusal) {
        box.append(el("p", "tderr", "It cannot be deleted: " + (err || str(pre && pre.refusal).slice(0, 600))));
        row.append(no);
      } else {
        box.append(el("p", null, "The folder " + str(pre.path || r.path) + " goes to the Trash (you can put it back from " +
          "there); its panes stop."));
        if (pre.dirty === true) box.append(el("p", "twarn", "It has uncommitted changes: they go to the Trash with it."));
        const ok = button("tb tok", "Move to Trash", null, async () => {
          setDisabled(ok, true);
          try {
            await api("POST", "/api/term/repos/delete", { repo: r.key, confirm: name });
          } catch (e) {
            msg.textContent = "Delete failed: " + String(e && e.message || e).slice(0, 600);
            msg.className = "tderr";
            setDisabled(ok, false);
            if (S.dlg === d && no.focus) no.focus();           // the disabled button lost the focus
            return;
          }
          done();
          afterDelete(r.key);
        });
        row.append(ok, no);
      }
      box.append(msg, row);
      dropAsk();                                               // one dialog: a confirm opened during the preview closes
      S.dlg = d;
      main.append(box);
      try { if (no.focus) no.focus(); } catch (e) { /* no focus in this DOM */ }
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
    function renderList() {
      const kids = [];
      if (S.newErr) kids.push(el("div", "tempty terr", S.newErr));
      if (S.repos === null) kids.push(el("div", "tempty", S.reposErr || "Loading…"));
      else {
        if (S.reposErr) kids.push(el("div", "tempty terr", S.reposErr));
        const shown = filterRepos(S.repos, S.q);
        for (const r of shown) {
          const on = r.key === S.key;
          const a = el("a", on ? "trepo on" : "trepo");
          a.setAttribute("href", termHash(r.key));
          a.setAttribute("title", r.path || r.name);
          if (on) a.setAttribute("aria-current", "page");
          a.append(el("span", "tn", r.name), el("span", "tp", shortPath(r.path)));
          const rl = S.renameSeen.has(renameSeenKey(r)) ? null : renameLine(r.rename);
          if (rl) {
            const st = el("span", rl[1] ? "trst " + rl[1] : "trst", rl[0]);
            st.setAttribute("title", rl[2]);
            a.append(st);
          }
          const wt = waitText(S.waiting.get(r.key));
          const qt = quietText(S.quiet.get(r.key));
          const rt = runningText(S.running.get(r.key));
          if (wt) a.append(el("span", "twait", wt));           // an open question first; what runs shows beside it
          if (rt) {
            const run = el("span", "trunning", rt);
            run.setAttribute("title", rt);                     // the column may cut it
            a.append(run);
          } else if (!wt && qt) {
            const q = el("span", "tquiet " + S.quiet.get(r.key).kind, qt);
            q.setAttribute("title", qt);                       // the column may cut it
            a.append(q);
          }
          const w = el("div", on ? "trepow on" : "trepow");
          const del = button("tdel", "", "Move " + r.name + " to the Trash", () => { onDelete(r, del); });
          del.setAttribute("title", "Move to the Trash\u2026");
          const can = el("span", "tcan");                    // the trash can, drawn by board.css
          can.setAttribute("aria-hidden", "true");
          del.append(can);
          w.append(del, a);                                    // beside the link, not in it: its click never opens the repo
          if (env.plans) w.append(plansButton(r));
          kids.push(w);
        }
        if (!shown.length) kids.push(el("div", "tempty", S.repos.length ? "No repository matches." : "No repositories."));
      }
      const had = doc.activeElement && doc.activeElement.getAttribute ? doc.activeElement.getAttribute("data-k") : null;
      list.replaceChildren(...kids);
      S.plansSig = plansSig();
      if (had && had.startsWith("tplans:")) {             // a badge change re-draws the rows: the focus stays put
        const b = (list.findAll ? list.findAll((e) => e.tagName === "BUTTON") : Array.from(list.querySelectorAll("button")))
          .find((e) => e.getAttribute("data-k") === had);
        if (b && b.focus) b.focus();
      }
    }
    /** A repo row's plans button (right edge): the board's plans dialog for that repo (env.plans, board.js), a
     *  badge with its open / running plans. Beside the link: its click never selects the repo nor starts panes. */
    function plansButton(r) {
      const n = plansCount(r);
      const b = button("tplans", "", "Plans of " + r.name, () => { env.plans.open(r); });
      b.setAttribute("data-k", "tplans:" + r.key);
      b.setAttribute("title", n ? n + (n === 1 ? " open plan" : " open plans") : "Plans");
      b.setAttribute("aria-haspopup", "dialog");
      const ic = el("span", "tpl");                         // the plan icon, drawn by board.css
      ic.setAttribute("aria-hidden", "true");
      b.append(ic);
      if (n) b.append(el("span", "tpc", String(n)));
      return b;
    }
    function plansCount(r) {
      let n = 0;
      try { n = env.plans.count(r); } catch (e) { n = 0; }
      return Number.isInteger(n) && n > 0 ? n : 0;
    }
    function plansSig() { return env.plans && S.repos ? S.repos.map((r) => plansCount(r)).join(",") : ""; }
    /** The board's runs changed: re-draw the rows when a plans badge moved (board.js calls it on every render). */
    function plansChanged() { if (S.shown && env.plans && plansSig() !== S.plansSig) renderList(); }

    Object.assign(A, { onNewRepo, renderList, loadRepos, plansChanged });
  });
})();

/* ccbridge Terminal tab, what the 15 s poll brings: waiting markers, the rules marker and its Restart, the repo list's
   version, the Eureka card (pane 7: opened and closed by ccbridge, the page only attaches to it).
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { paneState, normalizePanes, restartCuts, WAIT_KINDS, normalizeWaiting, waitSig, NOT_SLASH, POLL_MS, isStr,
    EUREKA_PANE, paneDef } = L;

  L.parts.push(function (A) {
    const { env } = A;
    const { alive, paint, api, S, setMsg, ask, doStop, doStart, reattach, renderList, doc, apply, loadRepos, win,
      paneBy, removePane, buildPane, addPane, ensureAdapter, mount, attach } = A;

    /** The rules marker's "Restart" (one click): the pane's state is read again, then what Ve would do by hand: stop,
     *  and start resuming the same conversation. Asks first when ccbridge knows of something this would cut off; an
     *  answer counts only for what was asked: the state is read again, and a pane ccbridge restarted is left alone. */
    async function onRulesRestart(p) {
      if (p.busy || p.checking || p.state !== "running") return;
      const seq = p.startSeq;
      const same = () => alive(p) && !p.busy && p.state === "running" && p.startSeq === seq;   // not restarted meanwhile
      for (let agreed = ""; ;) {
        let cuts = "";
        p.checking = true;
        paint(p);
        try {
          const j = await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key));
          if (!alive(p)) return;
          gotWaiting(j);
          const w = (S.waiting.get(p.key) || []).find((x) => x.pane === p.def.pane);
          const s = paneState(normalizePanes(j), p.def.pane);
          if (!same() || s.state !== "running") return;     // ended, or ccbridge is restarting it right now
          if (!s.rules) throw new Error("no rules record");
          if (!s.rules.stale) {                             // ccbridge restarted it since the last read
            p.rules = s.rules;
            p.started = s.started;
            return;
          }
          cuts = restartCuts(s.rules, w && w.kind);
        } catch (e) {
          if (alive(p)) setMsg(p, "Not restarted: its state could not be read: " + String(e && e.message || e));
          return;
        } finally {
          p.checking = false;
          if (alive(p)) paint(p);
        }
        if (!cuts || cuts === agreed) break;
        const answer = ask("Restart " + p.def.title + " now? ccbridge sees: " + cuts + ". The restart cuts that off; the conversation continues.", "Restart");
        S.dlg.owner = p;
        S.dlg.rules = true;                                 // dropped once the marker goes (paintRules)
        if (!(await answer) || !same()) return;
        agreed = cuts;
      }
      if (!(await doStop(p)) || !alive(p) || p.busy) return;
      if (await doStart(p, false)) reattach(p);
    }
    /** The pane header's "waiting for you" marker (termwait, from the panes poll). */
    function paintWait(p) {
      if (!p.waitEl) return;
      const x = (S.waiting.get(S.open) || []).find((w) => w.pane === p.def.pane);
      const text = x ? "waiting for you: " + WAIT_KINDS[x.kind] : "";
      if (p.waitEl.textContent !== text) p.waitEl.textContent = text;
      p.waitEl.className = "twait" + (text ? "" : " hidden");
    }
    /** The panes poll's `waiting` (every repo's panes that wait for Ve): the list and the headers follow it
     *  (no request of its own; the tab title has its count from the board's own poll: runs.json). A server without it (older) leaves the markers as they are. */
    function gotWaiting(j) {
      if (!j || !Object.prototype.hasOwnProperty.call(j, "waiting")) return;
      const m = normalizeWaiting(j.waiting);
      if (waitSig(m) === waitSig(S.waiting)) return;
      S.waiting = m;
      if (S.shown) renderList();
      for (const p of S.panes) paintWait(p);
    }
    /** The rules marker: a stale pane (with its "Restart" button; the Eureka pane has none: ccbridge opens and closes
     *  it), else its last restart for 10 minutes. */
    function paintRules(p) {
      if (!p.rulesEl) return;
      const r = p.state === "running" ? p.rules : null;
      const recent = r && r.last && Date.now() / 1000 - r.last.at < 600 ? r.last : null;
      const text = !r ? "" : r.stale ? (r.auto ? "rules updated: restarts when idle"
        : p.bRules ? "rules updated: Restart to apply (keeps the conversation)" : "rules updated: restart to apply")
        : recent ? "restarted: rules updated" : "";
      const tip = !r ? "" : r.stale ? (r.auto ? "Its rules changed since it started; ccbridge restarts it once its turn has ended and nobody typed for a while" + (r.waiting ? " (now: " + r.waiting + ")" : "")
        : "Started before ccbridge recorded rule fingerprints: it never restarts by itself") + (p.bRules ? ". " + NOT_SLASH : "")
        : recent ? recent.reason + " (" + (recent.mode === "summary" ? "new conversation with a handoff summary" : "same conversation") + ")" : "";
      if (p.rulesEl.textContent !== text) p.rulesEl.textContent = text;
      p.rulesEl.className = "tctx amber" + (text ? "" : " hidden");
      p.rulesEl.setAttribute("title", tip);
      if (!p.bRules) return;
      const show = !!(r && r.stale);
      if (!show && S.dlg && S.dlg.rules && S.dlg.owner === p) S.dlg.done(false);   // its question is about a session that is gone
      if (show) {
        p.bRules.setAttribute("title", (!r.auto || r.busy === null ? "Stops the pane now, even in the middle of a turn (no signal from its hooks: ccbridge cannot see what it does)"
          : "Stops the pane (asks first when a turn runs or it waits for you)") + " and starts it again with the same conversation");
        if (!p.bRules.parentNode) p.rulesEl.parentNode.insertBefore(p.bRules, p.bCompact);
      } else if (p.bRules.parentNode) p.bRules.parentNode.removeChild(p.bRules);
    }
    /** Every POLL_MS while a repo is open: the context meters (and remembered choices) again. */
    function schedulePoll() {
      if (S.pollTimer !== null) env.clearTimeout(S.pollTimer);
      const gen = S.gen;
      if (doc.hidden) { S.pollTimer = null; return; }       // nothing runs while the page is hidden (onVisible)
      S.pollTimer = env.setTimeout(() => {
        S.pollTimer = null;
        if (gen !== S.gen || S.open === null || doc.hidden) return;
        const seen = new Map(S.panes.map((p) => [p, [p.choices, p.startSeq]]));
        api("GET", "/api/term/panes?repo=" + encodeURIComponent(S.open)).then((j) => {
          if (gen !== S.gen) return;
          reposVersion(j && j.repos_version);
          gotWaiting(j);
          const st = normalizePanes(j);
          syncEureka(st, gen);
          for (const p of S.panes) {
            if (p.def.kind === "shell") continue;
            const was = seen.get(p) || [];
            const s = paneState(st, p.def.pane);
            apply(p, s, p.pending > 0 || was[0] !== p.choices, was[1] !== p.startSeq);
            if (p.def.kind === "claude" && s.state === "running" && p.state !== "running" && !p.busy && p.term) {
              p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p); reattach(p);   // restarted by ccbridge
            }
          }
        }, (e) => { if (gen === S.gen && e && e.status === 404) loadRepos(); })   // the open repo went (renamed?)
          .then(() => { if (gen === S.gen) schedulePoll(); });
      }, POLL_MS);
    }
    /** The poll's `repos_version` (the server's fingerprint of the repo registry): the repo list again only when it
     *  changed, so a repo a pane created, renamed or deleted shows within one poll, with no request of its own. */
    function reposVersion(v) {
      if (!isStr(v) || !v) return;
      const was = S.reposVer;
      if (was !== null && was !== v && S.reposBusy) return;   // a read under way may be older: the next poll decides
      S.reposVer = v;
      if (was !== null && was !== v) loadRepos();
    }
    /** The page or the tab is back (visibilitychange / window focus): the repo list once and the poll again; hidden:
     *  the poll and the list's retry stop (nothing runs while hidden). */
    function onVisible() {
      if (doc.hidden) {
        if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
        if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
        return;
      }
      if (!S.shown || S.locked) return;
      loadRepos();
      if (S.open !== null && S.ready && S.pollTimer === null) schedulePoll();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", onVisible);
    if (win.addEventListener) win.addEventListener("focus", onVisible);
    /** The poll's pane list: the Eureka card appears when ccbridge opened pane 7 and goes when it was closed (the
     *  shell's card then shows again: paintGrid). */
    function syncEureka(st, gen) {
      const s = st.find((x) => x.pane === EUREKA_PANE);
      const p = paneBy(EUREKA_PANE);
      if (!s && p) { removePane(p); return; }
      if (!s || p) {
        if (!p || p.busy) return;
        if (s.state === "running" && p.state !== "running") {        // ccbridge started it again: a new socket
          p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p); reattach(p);
        } else if (s.state !== p.state && !p.ws) { p.state = s.state; p.exitCode = s.exit_code; paint(p); }
        return;
      }
      const q = buildPane(paneDef(EUREKA_PANE), S.open, gen);
      q.state = s.state;
      q.exitCode = s.exit_code;
      addPane(q);
      ensureAdapter().then((ad) => {
        if (!alive(q)) return;
        mount(q, ad);
        q.busy = false;
        paint(q);
        if (q.state === "running") attach(q);
      });
    }

    Object.assign(A, { paintRules, onRulesRestart, paintWait, reposVersion, gotWaiting, schedulePoll });
  });
})();

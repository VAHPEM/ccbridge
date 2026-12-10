/* ccbridge Terminal tab, what the 15 s poll brings: waiting markers, the rules marker and its Restart, the repo list's
   version, the Eureka card (pane 7: opened and closed by ccbridge, the page only attaches to it).
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { paneState, normalizePanes, restartCuts, WAIT_KINDS, normalizeWaiting, waitSig, normalizeQuiet, quietSig, normalizeRunning, runningSig, NOT_SLASH, POLL_MS, isStr,
    EUREKA_PANE, paneDef } = L;

  L.parts.push(function (A) {
    const { env } = A;
    const { alive, paint, api, S, setMsg, ask, doStop, doStart, restartEureka, reattach, renderList, doc, apply, loadRepos, win,
      paneBy, removePane, buildPane, addPane, ensureAdapter, mount, attach, view } = A;

    /** The last restart the page knows of (null: not read yet): another one = another session. */
    const lastAt = (p) => (p.state !== "running" || !p.rules ? null : p.rules.last ? p.rules.last.at : 0);
    const differs = (was, at) => was !== null && at !== null && was !== at;
    /** What a restart of `p` would cut off, from what the page knows now. */
    function cutsOf(p) {
      const w = (S.waiting.get(p.key) || []).find((x) => x.pane === p.def.pane);
      return p.state === "running" ? restartCuts(p.rules, w && w.kind) : "";
    }
    function restartText(p, cuts) {
      return "Restart " + p.def.title + " now? " + (cuts ? "ccbridge sees: " + cuts + ". The restart cuts that off; the conversation continues."
        : p.state === "running" && (!p.rules || p.rules.busy === null) ? "ccbridge cannot see what it does: a turn that runs is cut off; the conversation continues."
          : "ccbridge sees nothing that this would cut off; the conversation continues.")
        + (p.state === "running" ? " Its ccbridge watch, if armed, ends too: the new session is told to arm it again." : "");
    }
    /** The pane's state read again (its `rules`, `started`, the waiting markers). -> true: still the session asked
     *  about (`same`), and one to restart; false: ended, or restarted meanwhile. Throws when it cannot be read. */
    async function reread(p, same) {
      const at = lastAt(p);
      const j = await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key));
      if (!same()) return false;
      gotWaiting(j);
      const s = normalizePanes(j).find((x) => x.pane === p.def.pane);
      if (!s || s.state !== p.state) return false;          // ended, or ccbridge is restarting it right now
      if (p.state === "running" && !s.rules) throw new Error("no rules record");
      p.rules = s.rules;
      p.started = s.started;
      paint(p);
      return p.def.kind === "eureka" ? !differs(at, lastAt(p)) : s.rules.stale;   // else restarted since the last read
    }
    /** A pane's "Restart": the question shows at once, from the state the page has, and no request is waited for; the
     *  state is read again behind it and the question's text follows. An answer counts only for what was asked: the
     *  state is read once more, another reason is asked about again, and a pane ccbridge restarted meanwhile is left
     *  alone. Then what Ve would do by hand: stop, and start resuming the same conversation (the Eureka pane: one
     *  request, the server does both). */
    async function onRulesRestart(p) {
      const eureka = p.def.kind === "eureka";
      if (p.busy || p.checking || (p.state !== "running" && !eureka)) return;
      const seq = p.startSeq, state = p.state;
      const same = () => alive(p) && !p.busy && p.state === state && p.startSeq === seq;       // not restarted meanwhile
      p.checking = true;                                    // one question per pane
      paint(p);
      try {
        for (let first = true; ; first = false) {
          let asked = cutsOf(p);
          const answer = ask(restartText(p, asked), "Restart");
          const d = S.dlg;
          d.owner = p;
          d.rules = true;                                   // dropped once the session it is about is gone (paintRules)
          d.state = state;
          d.at = lastAt(p);
          if (first) {
            reread(p, () => same() && S.dlg === d).then((ok) => {
              if (S.dlg !== d) return;
              if (!ok) { d.done(false); return; }
              asked = cutsOf(p);
              d.say(restartText(p, asked));
            }, () => null);                                 // unreadable now: the read after the answer decides
          }
          if (!(await answer) || !same()) return;
          setMsg(p, "Restarting…");
          let ok = false;
          try { ok = await reread(p, same); } catch (e) {
            if (alive(p)) setMsg(p, "Not restarted: its state could not be read: " + String(e && e.message || e));
            return;
          }
          if (!alive(p)) return;
          if (!ok) { setMsg(p, ""); return; }
          const cuts = cutsOf(p);
          if (!cuts || cuts === asked) break;
          setMsg(p, "");
        }
      } finally {
        p.checking = false;
        if (alive(p)) paint(p);
      }
      if (eureka) { if (await restartEureka(p)) reattach(p); return; }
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
    /** The poll's `waiting` (every repo's panes that wait for Ve), `quiet` (the repos where nothing runs any more) and
     *  `running` (what runs per repo): the list and the headers follow them (the tab title has its counts from the
     *  board's own poll: runs.json). A server without them (older) leaves the markers as they are. */
    function gotWaiting(j) {
      const has = (k) => !!j && Object.prototype.hasOwnProperty.call(j, k);
      const w = has("waiting") ? normalizeWaiting(j.waiting) : S.waiting;
      const q = has("quiet") ? normalizeQuiet(j.quiet) : S.quiet;
      const run = has("running") ? normalizeRunning(j.running) : S.running;
      const asks = waitSig(w) !== waitSig(S.waiting);
      if (!asks && quietSig(q) === quietSig(S.quiet) && runningSig(run) === runningSig(S.running)) return;
      S.waiting = w;
      S.quiet = q;
      S.running = run;
      if (S.shown) renderList();
      if (asks) for (const p of S.panes) paintWait(p);
    }
    /** The rules marker: a stale pane (with its "Restart" button; the Eureka pane's is always there: it has no Stop /
     *  Start), else its last restart for 10 minutes. */
    function paintRules(p) {
      if (!p.rulesEl) return;
      const r = p.state === "running" ? p.rules : null;
      const recent = r && r.last && Date.now() / 1000 - r.last.at < 600 ? r.last : null;
      const text = !r ? "" : r.stale ? (r.auto ? "rules updated: restarts when idle"
        : p.bRules ? "rules updated: Restart to apply (keeps the conversation)" : "rules updated: restart to apply")
        : !recent ? "" : /^rules updated/.test(recent.reason) ? "restarted: rules updated" : "restarted";
      const tip = !r ? "" : r.stale ? (r.auto ? "Its rules changed since it started; ccbridge restarts it once its turn has ended and nobody typed for a while" + (r.waiting ? " (now: " + r.waiting + ")" : "")
        : "Started before ccbridge recorded rule fingerprints: it never restarts by itself") + (p.bRules ? ". " + NOT_SLASH : "")
        : recent ? recent.reason + " (" + (recent.mode === "summary" ? "new conversation with a handoff summary" : "same conversation") + ")" : "";
      if (p.rulesEl.textContent !== text) p.rulesEl.textContent = text;
      p.rulesEl.className = "tctx amber" + (text ? "" : " hidden");
      p.rulesEl.setAttribute("title", tip);
      if (!p.bRules) return;
      const eureka = p.def.kind === "eureka";
      const show = eureka || !!(r && r.stale);
      if (S.dlg && S.dlg.rules && S.dlg.owner === p && (!show || (eureka && (S.dlg.state !== p.state || differs(S.dlg.at, lastAt(p)))))) S.dlg.done(false);   // its question is about a session that is gone
      if (eureka) p.bRules.setAttribute("title", "Stops the Eureka pane and starts it again with the same conversation (asks first)");
      else if (show) {
        p.bRules.setAttribute("title", (!r.auto || r.busy === null ? "Asks first, then stops the pane even in the middle of a turn (no signal from its hooks: ccbridge cannot see what it does)"
          : "Asks first, then stops the pane") + " and starts it again with the same conversation");
        if (!p.bRules.parentNode) p.rulesEl.parentNode.insertBefore(p.bRules, p.bCompact);
      } else if (p.bRules.parentNode) p.bRules.parentNode.removeChild(p.bRules);
    }
    /** Every POLL_MS while the Terminal tab is shown and the page visible: the context meters (and remembered choices)
     *  of the open repo again, without one the repo list's markers. */
    function schedulePoll() {
      if (S.pollTimer !== null) env.clearTimeout(S.pollTimer);
      const gen = S.gen;
      if (doc.hidden) { S.pollTimer = null; return; }       // nothing runs while the page is hidden (onVisible)
      S.pollTimer = env.setTimeout(() => { S.pollTimer = null; if (gen === S.gen) poll(); A.restoreTick(); }, POLL_MS);   // + the restore banner
    }
    /** One read of the open repo's panes, then the next one is scheduled. One at a time per opened repo (`pollGen`). */
    function poll() {
      const gen = S.gen;
      if (S.open === null) { pollMarkers(); return; }
      if (doc.hidden || S.pollGen === gen) return;
      S.pollGen = gen;
      const seen = new Map(S.panes.map((p) => [p, [p.choices, p.startSeq]]));
      const next = () => { if (gen === S.gen) { S.pollGen = null; schedulePoll(); } };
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
        .then(next, (e) => { next(); throw e; });           // an error in applying the answer: the poll goes on, the console has it
    }
    /** No repo open: the repo list's markers alone, then again after POLL_MS (the same timer). One read at a time. */
    function pollMarkers() {
      if (!S.shown || S.locked || S.open !== null || doc.hidden || S.marksBusy) return;
      S.marksBusy = true;
      if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
      const still = () => S.shown && !S.locked && S.open === null;    // an opened repo's own reads are newer
      const next = () => { S.marksBusy = false; if (still()) schedulePoll(); };
      api("GET", "/api/term/panes?markers=1").then((j) => {
        if (!still()) return;
        reposVersion(j && j.repos_version);
        gotWaiting(j);
      }, () => {}).then(next, (e) => { next(); throw e; });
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
    /** The page or the tab is back (visibilitychange / window focus): the repo list once and, when the poll was paused,
     *  a read at once, then every POLL_MS again; hidden: the poll and the list's retry stop (nothing runs while hidden). */
    function onVisible() {
      if (doc.hidden) {
        if (S.pollTimer !== null) { env.clearTimeout(S.pollTimer); S.pollTimer = null; }
        if (S.reposTimer !== null) { env.clearTimeout(S.reposTimer); S.reposTimer = null; }
        return;
      }
      if (!S.shown || S.locked) return;
      loadRepos();
      A.restoreTick(true);
      if (S.open === null) pollMarkers();
      else if (S.ready && S.pollTimer === null) poll();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", onVisible);
    if (win.addEventListener) win.addEventListener("focus", onVisible);
    /** The poll's pane list: the Eureka card appears when ccbridge opened pane 7 and goes when it was closed (the
     *  shell's card then shows again: paintGrid). */
    function syncEureka(st, gen) {
      const s = st.find((x) => x.pane === EUREKA_PANE);
      const p = paneBy(EUREKA_PANE);
      if (!s && p) { if (!p.busy) removePane(p); return; }      // busy: its own Restart (not listed between stop and start)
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
        if (q.state === "running") attach(q); else view(q);
      });
    }

    Object.assign(A, { paintRules, onRulesRestart, paintWait, reposVersion, gotWaiting, schedulePoll, pollMarkers });
  });
})();

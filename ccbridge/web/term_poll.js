/* ccbridge Terminal tab, what the 15 s poll brings: waiting markers, the rules marker and its Restart, the repo list's
   version. Eureka panes have no card in this tab (the Eureka page, eureka.js, polls its own list).
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { paneDef, MAX_SHOWN, MAX_CLAUDE, AUTOSTART, paneState, normalizePanes, restartCuts, WAIT_KINDS, normalizeWaiting, waitSig, normalizeQuiet, quietSig, normalizeRunning, runningSig, normalizeSlots, normalizeNames, NOT_SLASH, POLL_MS, isStr, talkOf } = L;

  /** `no_watch` of a Claude pane's entry `x` (termwait.no_watch) -> {noWatch: {since, tasks} or null}. Here for
   *  normalizePanes, which runs only once every part is loaded: term_base.js is at its length limit. */
  L.noWatchOf = function (x) {
    const w = x.no_watch;
    return { noWatch: w && typeof w === "object" && Number.isFinite(w.since) && w.since > 0
      ? { since: w.since, tasks: (Array.isArray(w.tasks) ? w.tasks : []).filter(isStr).slice(0, 20).map((t) => t.slice(0, 200)) } : null };
  };

  L.parts.push(function (A) {
    const { env } = A;
    const { alive, paint, api, S, setMsg, ask, doStop, doStart, reattach, closeWs, renderList, doc, apply, loadRepos, win, attach, view,
      buildPane, addPane, removePane, mount, paintClose, ensureAdapter, paneBy } = A;

    /** What a restart of `p` would cut off, from what the page knows now. */
    function cutsOf(p) {
      const w = (S.waiting.get(p.key) || []).find((x) => x.pane === p.def.pane);
      return p.state === "running" ? restartCuts(p.rules, w && w.kind) : "";
    }
    function restartText(p, cuts) {
      const talk = talkOf(p.rules) + ".";
      return "Restart " + p.def.title + " now? " + (cuts ? "ccbridge sees: " + cuts + ". The restart cuts that off; " + talk
        : p.state === "running" && (!p.rules || p.rules.busy === null) ? "ccbridge cannot see what it does: a turn that runs is cut off; " + talk
          : "ccbridge sees nothing that this would cut off; " + talk)
        + (p.state === "running" ? " Its ccbridge watch, if armed, ends too: the new session is told to arm it again." : "");
    }
    /** The pane's state read again (its `rules`, `started`, the waiting markers). -> true: still the session asked
     *  about (`same`); false: ended, or restarted meanwhile. Throws when it cannot be read, or has no rules record and
     *  `need` says that one must be there. */
    async function readState(p, same, need) {
      const j = await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key));
      if (!same()) return false;
      gotWaiting(j);
      const s = normalizePanes(j).find((x) => x.pane === p.def.pane);
      if (!s || s.state !== p.state) return false;          // ended, or ccbridge is restarting it right now
      if (need && !s.rules) throw new Error("no rules record");
      p.rules = s.rules;
      p.started = s.started;
      paint(p);
      return true;
    }
    /** `readState` for "Restart": true only while the pane is still one to restart for its rules. */
    async function reread(p, same) {
      return await readState(p, same, true) && p.rules.stale;    // not stale: restarted since the last read
    }
    /** A pane's "Restart": the question shows at once, from the state the page has, and no request is waited for; the
     *  state is read again behind it and the question's text follows. An answer counts only for what was asked: the
     *  state is read once more, another reason is asked about again, and a pane ccbridge restarted meanwhile is left
     *  alone. Then what Ve would do by hand: stop, and start resuming the same conversation (an Eureka card's Restart
     *  is the Eureka page's own: eureka.js). */
    async function onRulesRestart(p) {
      if (p.busy || p.checking || p.state !== "running") return;
      const seq = p.startSeq, state = p.state;
      const same = () => alive(p) && !p.busy && p.state === state && p.startSeq === seq;       // not restarted meanwhile
      p.checking = true;                                    // one question per pane
      paint(p);
      try {
        for (let first = true; ; first = false) {
          const movesNow = () => !!(p.rules && p.rules.moves);
          let asked = cutsOf(p), moves = movesNow();
          const answer = ask(restartText(p, asked), "Restart", p);
          const d = S.dlg;
          d.rules = true;                                   // dropped once the session it is about is gone (paintRules)
          if (first) {
            reread(p, () => same() && S.dlg === d).then((ok) => {
              if (S.dlg !== d) return;
              if (!ok) { d.done(false); return; }
              asked = cutsOf(p);
              moves = movesNow();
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
          if ((!cuts || cuts === asked) && (moves || !movesNow())) break;     // a "yes" to "it continues" is none to a new one
          setMsg(p, "");
        }
      } finally {
        p.checking = false;
        if (alive(p)) paint(p);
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
      A.paintAct(p);
    }
    /** The poll's `waiting` (every repo's panes that wait for Ve), `quiet` (the repos where nothing runs any more) and
     *  `running` (what runs per repo): the list and the headers follow them (the tab title has its counts from the
     *  board's own poll: runs.json). A server without them (older) leaves the markers as they are. */
    function gotWaiting(j) {
      const has = (k) => !!j && Object.prototype.hasOwnProperty.call(j, k);
      const w = has("waiting") ? normalizeWaiting(j.waiting) : S.waiting;
      const q = has("quiet") ? normalizeQuiet(j.quiet) : S.quiet;
      const run = has("running") ? normalizeRunning(j.running) : S.running;
      if (has("names")) S.names = normalizeNames(j.names);
      if (has("slots")) { S.slots = normalizeSlots(j.slots); for (const p of S.panes) A.paintAct(p); }
      const asks = waitSig(w) !== waitSig(S.waiting);
      if (!asks && quietSig(q) === quietSig(S.quiet) && runningSig(run) === runningSig(S.running)) { A.marksChanged(); return; }
      S.waiting = w;
      S.quiet = q;
      S.running = run;
      if (S.shown) renderList();
      if (asks) for (const p of S.panes) paintWait(p);
    }
    /** The rules marker: a stale pane (with its "Restart" button), else its last restart for 10 minutes; then "no watch
     *  armed" (its own task has ended or waits, and nothing wakes the pane). */
    function paintRules(p) {
      if (!p.rulesEl) return;
      const r = p.state === "running" ? p.rules : null;
      const recent = r && r.last && Date.now() / 1000 - r.last.at < 600 ? r.last : null;
      const nw = p.state === "running" && p.noWatch ? p.noWatch : null;
      const acc = r && r.stale && r.auto && /^(changes|stays on its) account/.exec(r.waiting || "");   // termaccount.says
      const own = !r ? "" : acc ? (acc[1] === "changes" ? "changes account when idle" : "account not changed") : r.stale ? (r.auto ? "rules updated: restarts when idle"
        : p.bRules ? "rules updated: Restart to apply (" + (r.moves ? "a new conversation)" : "keeps the conversation)") : "rules updated: restart to apply")
        : !recent ? "" : /^rules updated/.test(recent.reason) ? "restarted: rules updated" : /^account changed/.test(recent.reason) ? "restarted: account changed" : "restarted";
      const text = own + (nw ? (own ? " · " : "") + "no watch armed" : "");
      const why = !r ? "" : acc ? "Its repository's Claude account: it " + r.waiting : r.stale ? (r.auto ? "Its rules changed since it started; ccbridge restarts it once its turn has ended and nobody typed for a while" + (r.waiting ? " (now: " + r.waiting + ")" : "")
        : "Started before ccbridge recorded rule fingerprints: it never restarts by itself") + (p.bRules ? ". " + NOT_SLASH : "")
        : recent ? recent.reason + " (" + (recent.mode === "summary" ? "new conversation with a handoff summary" : recent.mode === "new" ? "new conversation" : "same conversation") + ")" : "";
      const tip = why + (nw ? (why ? "\n" : "") + "No watch armed since " + new Date(nw.since * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
        + ": nothing wakes this pane for its ended or waiting tasks (" + nw.tasks.join(", ") + "). Type to it to go on." : "");
      if (p.rulesEl.textContent !== text) p.rulesEl.textContent = text;
      p.rulesEl.className = "tctx amber" + (text ? "" : " hidden");
      p.rulesEl.setAttribute("title", tip);
      if (!p.bRules) return;
      const show = !!(r && r.stale);
      if (S.dlg && S.dlg.rules && S.dlg.owner === p && !show) S.dlg.done(false);   // its question is about a session that is gone
      if (show) {
        p.bRules.setAttribute("title", (!r.auto || r.busy === null ? "Asks first, then stops the pane even in the middle of a turn (no signal from its hooks: ccbridge cannot see what it does)"
          : "Asks first, then stops the pane") + " and starts it again with " + (acc || r.moves ? "a new conversation on its repository's account" : "the same conversation"));
        if (!p.bRules.parentNode) p.rulesEl.parentNode.insertBefore(p.bRules, p.bCompact);
      } else if (p.bRules.parentNode) p.bRules.parentNode.removeChild(p.bRules);
    }
    /** The Claude panes (1..6) of a normalized list: what the Close buttons go by. */
    function setListed(st) {
      S.listed = st.filter((s) => s.pane > 0 && s.pane <= MAX_CLAUDE).map((s) => s.pane);
      for (const p of S.panes) paintClose(p);
    }
    /** The server's entry onto a mounted card, then its socket or last screen; `first`: the repo was just opened, so
     *  pane 1 starts when it does not run (others only via "+" or their own Start). */
    function settle(p, s, first) {
      p.known = true;
      p.state = s.state;
      p.exitCode = s.exit_code;
      p.busy = false;
      if (p.def.kind !== "shell") apply(p, s);
      paint(p);
      const go = p.state === "running" ? Promise.resolve(true)
        : first && AUTOSTART.includes(p.def.pane) ? doStart(p, false) : Promise.resolve(false);
      return go.then((ok) => (ok ? attach(p) : view(p)));
    }
    /** The first list of a repository kept alive (term_keep.js): each pane that has no running process on
     *  a live socket here gets the server's state, and its socket or last screen. Nothing is ever started by it, Claude
     *  Code 1 included: its Start button does. Not for one started here since that list was asked for (`seen`). */
    function settleWoke(st, seen) {
      for (const p of S.panes.slice()) {
        if ((p.ws && p.state === "running") || p.busy || (seen.get(p) || [])[1] !== p.startSeq) continue;
        const s = st.find((x) => x.pane === p.def.pane);
        if (p.def.kind === "shell" && (!s || s.state !== "running")) { removePane(p); continue; }
        if (!s) continue;
        if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }     // no reconnect: it would start a stopped one
        closeWs(p);                                   // the server leaves it open after an exit
        setMsg(p, "");
        settle(p, s, false);
      }
    }
    /** The poll's list onto the cards: a Claude pane closed elsewhere loses its card, one started elsewhere gets it
     *  (never a start). Not for a list read before a card came or went here (`paneSeq`). */
    function syncPanes(st, paneSeq, seen) {
      if (paneSeq !== S.paneSeq) return;
      setListed(st);
      const woke = S.woke;                          // the first list of a repository kept alive (term_keep.js): its shell too
      S.woke = false;
      for (const p of S.panes.slice()) {
        if (p.def.kind !== "claude") continue;
        if (S.listed.includes(p.def.pane)) p.known = true;
        else if (p.known && !p.busy && (seen.get(p) || [])[1] === p.startSeq) removePane(p);
      }
      if (woke) settleWoke(st, seen);
      for (const s of st) {
        if ((s.pane < 1 && !(woke && s.state === "running")) || s.pane > MAX_SHOWN || paneBy(s.pane)) continue;
        const p = buildPane(paneDef(s.pane), S.open, S.gen);
        addPane(p);
        ensureAdapter().then((ad) => { if (alive(p)) { mount(p, ad); settle(p, s, false); } });
      }
    }
    /** Every POLL_MS (2 s while a kept repository still waits for its first list) while the Terminal tab is shown and the page visible: the context meters (and remembered choices)
     *  of the open repo again, without one the repo list's markers. */
    function schedulePoll() {
      if (S.pollTimer !== null) env.clearTimeout(S.pollTimer);
      const gen = S.gen;
      if (doc.hidden) { S.pollTimer = null; return; }       // nothing runs while the page is hidden (onVisible)
      S.pollTimer = env.setTimeout(() => { S.pollTimer = null; A.readMachine(); A.loadAccounts(); if (gen === S.gen) poll(); }, S.woke ? 2000 : POLL_MS);
    }
    /** One read of the open repo's panes, then the next one is scheduled. One at a time per opened repo (`pollGen`). */
    function poll() {
      const gen = S.gen;
      if (S.open === null) { pollMarkers(); return; }
      if (!S.ready) { if (S.retry) S.retry(); return; }     // its first list could not be read: that again (term.js)
      if (doc.hidden || S.pollGen === gen) return;
      S.pollGen = gen;
      const seen = new Map(S.panes.map((p) => [p, [p.choices, p.startSeq]]));
      const paneSeq = S.paneSeq;
      const next = () => { if (gen === S.gen) { S.pollGen = null; schedulePoll(); } };
      api("GET", "/api/term/panes?repo=" + encodeURIComponent(S.open)).then((j) => {
        if (gen !== S.gen) return;
        reposVersion(j && j.repos_version);
        gotWaiting(j);
        const st = normalizePanes(j);
        syncPanes(st, paneSeq, seen);
        for (const p of S.panes) {
          const was = seen.get(p);
          if (p.def.kind === "shell" || !was) continue;       // !was: its card came meanwhile
          const s = paneState(st, p.def.pane);
          apply(p, s, p.pending > 0 || was[0] !== p.choices, was[1] !== p.startSeq);
          if (p.def.kind === "claude" && s.state === "running" && p.state !== "running" && !p.busy && p.term) {
            p.state = "running"; p.exitCode = null; setMsg(p, ""); paint(p); reattach(p);   // restarted by ccbridge
          }
        }
      }, (e) => { if (gen === S.gen && e && (e.status === 404 || e.status === 503)) loadRepos(); })   // the open repo went (renamed?); 503: the list says that the terminal server is away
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
      }, (e) => { if (still() && e && e.status === 503) loadRepos(); }).then(next, (e) => { next(); throw e; });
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
      A.readMachine();
      loadRepos();
      if (S.open === null) pollMarkers();
      else if (S.pollTimer === null) poll();
    }
    if (doc.addEventListener) doc.addEventListener("visibilitychange", onVisible);
    if (win.addEventListener) win.addEventListener("focus", onVisible);

    Object.assign(A, { setListed, settle, paintRules, readState, onRulesRestart, paintWait, reposVersion, gotWaiting, schedulePoll, poll, pollMarkers });
  });
})();

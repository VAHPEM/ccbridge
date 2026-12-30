/* ccbridge Terminal tab, the pane cards: header and state, layout, buttons, the model / effort selector (remembered on
   the server and applied at the pane's next start; the page never types into a running pane, review R2 D01: a slash
   command plus Enter could answer a permission dialog, so the card shows the command to type, with a Copy button),
   the context meter, "Copy /compact" (the same copy-able hint).
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const R = typeof module !== "undefined" && module.exports ? require("./redraw.js") : window.ccbRedraw;
  const { stateWord, paneState, normalizePanes, ctxLevel, fmtTokens, CTX_TIP, CTX_RED, cards, layoutClass, MODELS, EFFORTS,
    NOT_INSTALLED, isStr, closable, nameTip, spoken, countText } = L;

  L.parts.push(function (A) {
    const { env } = A;
    const { setDisabled, api, alive, S, paneBy, paintPlus, scheduleFit, el, button, copyText, doStart, reattach,
      doStop, ask, closeWs, setMsg, attach, theme, font, send, RO, clearTimers, takeSize } = A;

    function paint(p) {
      const run = p.state === "running";
      p.dot.className = "tdot s-" + stateWord(p).split(" ")[0];
      p.word.textContent = stateWord(p);
      A.paintAct(p);
      if (p.bStart) { setDisabled(p.bStart, run || p.busy); setDisabled(p.bStop, !run || p.busy); }
      if (p.bNew) setDisabled(p.bNew, p.busy);
      if (p.selModel) { setDisabled(p.selModel, p.busy); setDisabled(p.selEffort, p.busy); }   // no change mid-start
      if (p.bClose) setDisabled(p.bClose, p.busy);
      // an Eureka card restarts a running or exited Eureka only (never one waiting for its open, or stopped)
      if (p.bRules) setDisabled(p.bRules, p.busy || p.checking || (p.def.kind === "eureka" && !run && p.state !== "exited"));
      paintStarted(p);
      A.paintRules(p);
    }
    /** The header's "runs <model>": what the running session was started with, marked when the menu says otherwise. */
    function paintStarted(p) {
      if (!p.runEl) return;
      const s = p.started;
      const show = p.state === "running" && s !== undefined;
      const text = !show ? "" : s === null ? "runs: unknown" : "runs: " + (s.model || "default") + (s.effort ? " · " + s.effort : "");
      const diff = show && s !== null && (s.model !== p.model || s.effort !== p.effort);
      if (p.runEl.textContent !== text) p.runEl.textContent = text;
      if (show && s === null) p.runEl.setAttribute("data-act", "unknown"); else p.runEl.removeAttribute("data-act");   // a narrow card keeps it
      p.runEl.className = "trun" + (diff ? " diff" : "") + (show ? "" : " hidden");
      p.runEl.setAttribute("title", !show ? "" : s === null ? "Started before the model was recorded: restart the pane to see it"
        : "Model" + (s.effort ? " and effort" : "") + " this session was started with" + (diff ? "; the menu's choice differs and applies at the next start" : ""));
    }
    function refreshStarted(p) {
      if (p.def.kind !== "claude") return;
      const seq = ++p.startSeq;
      api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key)).then((j) => {
        if (!alive(p) || seq !== p.startSeq) return;
        const s = paneState(normalizePanes(j), p.def.pane);
        p.started = s.started;
        p.rules = s.rules || null; p.noWatch = null;   // the new session's: a stale marker is gone
        paint(p);
      }, () => null);                               // the next poll reads it
    }
    function paintMeter(p) {
      if (!p.ctxEl) return;
      const lv = ctxLevel(p.ctx);
      const text = p.ctx === null ? "" : "ctx " + fmtTokens(p.ctx);
      const tip = CTX_TIP + (p.today ? " (today: " + fmtTokens(p.today) + " tokens)" : "");
      p.ctxEl.textContent = text;
      p.ctxEl.className = "tctx" + (lv ? " " + lv : "") + (text ? "" : " hidden");
      p.ctxEl.setAttribute("title", tip);
      p.ctxBar.setAttribute("value", String(Math.min(CTX_RED, p.ctx || 0)));
      p.ctxBar.className = "tbar" + (lv ? " " + lv : "") + (text ? "" : " hidden");
    }
    /** The header's x, in place only while the pane can be closed: a Claude pane needs another one, a card here or a
     *  pane the server lists (`S.listed`). The server enforces the rule; an Eureka card has none. */
    function paintClose(p) {
      if (!p.bClose) return;
      const on = closable(p.def.pane, S.listed.concat(S.panes.map((q) => q.def.pane)));
      if (on && !p.bClose.parentNode) p.hd.append(p.bClose);
      else if (!on && p.bClose.parentNode) p.hd.removeChild(p.bClose);
    }
    /** No card: why (the list is being read for a while now, could not be, or no shown pane is open). A list that could
     *  not be read says so above the frames too. */
    function paintNote(empty) {
      if (!S.note) S.note = el("div", "tempty");
      const text = S.ready ? "No pane is open: + adds one." : S.readErr || (S.late ? "Loading…" : "");
      const show = text && (empty || (!S.ready && S.readErr));
      S.note.textContent = text;
      if (show && S.note.parentNode !== S.grid) S.grid.append(S.note);
      else if (!show && S.note.parentNode) S.note.parentNode.removeChild(S.note);
    }
    /** The layout: the cards `cards()` shows (the shell's card is only hidden, its pane untouched), grid class by
     *  their count (n2 / n3 / n4), a maximized pane alone; "+" state; every shown terminal refit. */
    function paintGrid() {
      if (!S.grid) return;
      const shown = cards(S.panes.map((p) => p.def.pane));
      if (S.max !== null && (!paneBy(S.max) || !shown.includes(S.max))) S.max = null;
      if (S.max !== null) A.endOpening();                    // else the cards it hides fade in again at Restore
      S.grid.className = "tgrid " + layoutClass(shown.length) + (S.max === null ? "" : " max");
      for (const p of S.panes) {
        const on = S.max === p.def.pane;
        p.card.className = "tcard" + (p.def.kind === "shell" ? " tterm" : p.def.kind === "eureka" ? " teureka" : "")
          + (on ? " tmax" : "") + (shown.includes(p.def.pane) ? "" : " hidden");
        R.setText(p.bMax, on ? "Restore" : "Maximize");
        p.bMax.setAttribute("aria-label", (on ? "restore " : "maximize ") + p.def.title);
        p.bMax.setAttribute("title", on ? "Restore: show every pane" : "Maximize");
      }
      for (const p of S.panes) paintClose(p);
      paintNote(!shown.length);
      paintPlus();
      A.paintTop(shown);
      if (!S.ready && shown.length) S.count.textContent = countText(shown);    // the frames' count: "+" stands where it will
      for (const p of S.panes) if (shown.includes(p.def.pane)) scheduleFit(p);
    }
    /** The card's hint row: a lead text, then (optional) a command to type yourself with its Copy button. */
    function showHint(p, lead, cmd) {
      if (!p.hint) return;
      const kids = [el("span", null, lead)];
      if (cmd) {
        const copy = button("tcopy", "Copy", "copy " + cmd, () => copyText(cmd, copy));
        kids.push(el("code", "tcmd", cmd), copy);
      }
      p.hint.replaceChildren(...kids);
      p.hint.className = "thint";
    }
    function onStart(p) {
      if (p.busy || p.state === "running") return;
      doStart(p, false).then((ok) => { if (ok) reattach(p); });
    }
    function onStop(p) {
      if (p.busy || p.state !== "running") return;
      doStop(p).then((ok) => { if (ok && alive(p) && p.def.kind === "shell") removePane(p); });   // a stopped shell has no card
    }
    async function onNew(p) {
      if (p.busy) return;
      if (p.state === "running") {
        if (!(await ask("Stop " + p.def.title + " and start a new conversation?", "New conversation", p)) || !alive(p)) return;
        if (p.busy || !(await doStop(p)) || !alive(p)) return;
      }
      if (await doStart(p, true)) reattach(p);
    }
    function onMax(p) {
      if (!alive(p)) return;
      A.endOpening();
      S.max = S.max === p.def.pane ? null : p.def.pane;
      paintGrid();
      if (p.term) p.term.focus();
    }
    async function onClose(p) {
      if (p.busy || !alive(p) || !p.bClose || !p.bClose.parentNode) return;
      const sh = p.def.kind === "shell";
      const lost = [["model", p.model], ["effort", p.effort]].filter((x) => x[1]);       // Close drops them
      const gone = lost.length ? " Its " + lost.map((x) => x[0] + " choice (" + x[1] + ")").join(" and ")
        + (lost.length > 1 ? " are" : " is") + " forgotten." : "";
      const text = sh ? "Close Terminal? Its shell and everything it runs are stopped."
        : "Close " + p.def.title + "? Its session is stopped and the layout shrinks." + gone;
      if (!(sh && p.state !== "running") && (!(await ask(text, "Close", p)) || !alive(p) || p.busy)) return;   // an ended shell: at once
      p.busy = true;
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      closeWs(p);
      paint(p);
      try {
        await api("POST", "/api/term/close", { repo: p.key, pane: p.def.pane });
      } catch (e) {
        if (!alive(p)) return;
        p.busy = false;
        setMsg(p, "Close failed: " + String(e && e.message || e));
        paint(p);
        if (p.state === "running") attach(p);
        return;
      }
      if (alive(p)) removePane(p);
    }
    /** The menu's model / effort: saved first (so "no" and a stopped pane keep it for the next start); a running pane
     *  is then offered a restart that continues its conversation (stop + start: the server resumes the same session). */
    async function onChoice(p, what) {
      const sel = what === "model" ? p.selModel : p.selEffort;
      const v = sel.value === "default" ? null : sel.value;
      const before = p[what];
      const n = ++p.choices;
      if (S.dlg && S.dlg.owner === p) S.dlg.done(false);    // an open question of this pane is outdated
      p[what] = v;
      const body = { repo: p.key, pane: p.def.pane, model: p.model, effort: p.effort };
      const post = () => api("POST", "/api/term/prefs", body);
      p.pending++;
      p.saving = p.saving.then(post, post);           // one at a time: the last choice is the one kept
      try {
        await p.saving;
      } catch (e) {
        if (!alive(p)) return;
        if (p[what] === v) { p[what] = before; sel.value = before || "default"; }
        setMsg(p, "Could not save the " + what + ": " + String(e && e.message || e));
        paintStarted(p);
        return;
      } finally { p.pending--; }
      if (!alive(p) || n !== p.choices) return;
      setMsg(p, "");
      paintStarted(p);
      const word = what === "model" ? "Model" : "Effort";
      if (p.state !== "running") { showHint(p, word + " saved: applies at the next start."); return; }
      const s = p.started;
      if (s && s.model === p.model && s.effort === p.effort) { showHint(p, word + " saved: " + p.def.title + " already runs with it."); return; }
      const kept = () => showHint(p, word + " saved: applies at the next start. To switch now, type in the pane:", "/" + what + " " + (v || "default"));
      if (p.busy) { kept(); return; }
      const parts = [];
      if (s ? s.model !== p.model : what === "model") parts.push(p.model || "the default model");
      if (s ? s.effort !== p.effort : what === "effort") parts.push(p.effort ? "effort " + p.effort : "the default effort");
      if (p.hint) p.hint.className = "thint hidden";
      const asked = p.startSeq, runsWithIt = () => !!p.started && p.started.model === p.model && p.started.effort === p.effort;
      const same = () => alive(p) && n === p.choices && !p.busy && p.state === "running" && p.startSeq === asked;
      for (;;) {
        const talk = L.talkOf(p.rules), moves = !!(p.rules && p.rules.moves);
        const ok = await ask("Restart " + p.def.title + " with " + parts.join(" and ") + "? " + talk[0].toUpperCase() + talk.slice(1) + ".", "Restart", p);
        if (!alive(p) || n !== p.choices) return;
        if (p.state !== "running") { showHint(p, word + " saved: applies at the next start."); return; }   // it ended meanwhile
        if (!ok || p.busy) { kept(); return; }
        if (p.startSeq !== asked) return;            // started again meanwhile: it already has the choice
        // The page's state is up to POLL_MS old: read it again, a "yes" to "it continues" is none to a new conversation.
        setMsg(p, "Restarting…");
        let there = false;
        try { there = await A.readState(p, same, !!p.rules); } catch (e) {
          if (alive(p) && n === p.choices) setMsg(p, "Not restarted: its state could not be read: " + String(e && e.message || e));
          return;
        }
        if (!alive(p) || n !== p.choices) return;
        if (!there || !same()) { setMsg(p, ""); showHint(p, word + " saved: applies at the next start."); return; }
        if (runsWithIt()) { setMsg(p, ""); showHint(p, word + " saved: " + p.def.title + " already runs with it."); return; }
        if (moves || !(p.rules && p.rules.moves)) break;
        setMsg(p, "");
      }
      if (!(await doStop(p)) || !alive(p) || p.busy) return;
      if (await doStart(p, false)) reattach(p);
    }
    function onCompact(p) {
      showHint(p, "Type in the pane when it waits for you:", "/compact");
      copyText("/compact", null);
    }
    function choice(cls, label, values, value, fn) {
      const s = el("select", cls);
      s.setAttribute("aria-label", label);
      for (const v of values) {
        const o = el("option", null, v);
        o.setAttribute("value", v);
        s.append(o);
      }
      s.value = value || "default";
      s.addEventListener("change", fn);
      return s;
    }
    /** A header button term.css draws as an icon: its word stays its text and its tooltip. */
    function icon(name, word, label, fn) {
      const b = button("tb tbi ti-" + name, word, label, fn);
      b.setAttribute("title", word);
      return b;
    }
    function buildPane(def, key, gen) {
      const p = { def, key, gen, state: "stopped", exitCode: null, busy: true, known: false, checking: false, rules: null, ws: null, view: null, opened: false, retries: 0, seq: 0,
        timer: null, fitTimer: null, term: null, offData: null, ro: null, last: null, dead: false, follow: null, px: null,
        model: null, effort: null, ctx: null, today: 0,
        started: undefined, startSeq: 0, choices: 0, pending: 0, saving: Promise.resolve() };
      p.card = el("div", "tcard");
      p.card.setAttribute("data-k", "pane" + def.pane);
      const hd = el("div", "tch");
      p.dot = el("span", "tdot s-stopped");
      p.dot.setAttribute("aria-hidden", "true");
      p.word = el("span", "tst", "");
      p.tt = el("b", "tt", def.title);
      p.actEl = def.kind === "claude" ? el("span", "tact hidden") : null;      // working | idle, in place of "running"
      hd.append(p.dot, p.tt, p.word, ...(p.actEl ? [p.actEl] : []), el("span", "sp"));
      p.bStart = def.kind === "eureka" ? null : icon("start", "Start", "start " + def.title, () => onStart(p));
      p.bStop = def.kind === "eureka" ? null : icon("stop", "Stop", "stop " + def.title, () => onStop(p));
      if (def.kind === "claude") {
        p.selModel = choice("tsel", "model of " + def.title + " (applies at the next start)", MODELS, null, () => { onChoice(p, "model"); });
        p.selEffort = choice("tsel", "effort of " + def.title + " (applies at the next start)", EFFORTS, null, () => { onChoice(p, "effort"); });
        p.selModel.setAttribute("title", "model: applies at the next start");
        p.selEffort.setAttribute("title", "effort: applies at the next start");
        p.ctxEl = el("span", "tctx hidden");
        p.ctxBar = el("progress", "tbar hidden");      // the meter's picture; the number beside it says it
        p.ctxBar.setAttribute("max", String(CTX_RED));
        p.ctxBar.setAttribute("aria-hidden", "true");
        p.bCompact = icon("compact", "Copy /compact", "copy /compact to type into " + def.title + " yourself", () => onCompact(p));
        p.bNew = icon("new", "New conversation", "new conversation in " + def.title, () => { onNew(p); });
        p.runEl = el("span", "trun hidden");
        p.rulesEl = el("span", "tctx amber hidden");   // after the meter: the meter stays the first .tctx
        p.bRules = button("tb", "Restart", "restart " + def.title + " with the current rules", () => { A.onRulesRestart(p); });
        p.waitEl = el("span", "twait hidden");                 // bRules is in the header only while the pane is stale
        hd.append(p.waitEl, p.runEl, p.ctxBar, p.ctxEl, p.selModel, p.selEffort, p.rulesEl, p.bCompact, p.bStart, p.bStop, p.bNew);
      } else if (def.kind === "eureka") {        // the Eureka tab's card (def.pane: 7 or `e:<owner>`): opened and closed
        p.bStart = p.bStop = p.bNew = null;      // by ccbridge, no Start / Stop / model / close / Maximize, only Restart
        p.bRules = button("tb", "Restart", "restart " + def.title, () => { A.onEurekaRestart(p); });
        p.bRules.setAttribute("title", "Stops this Eureka and starts it again (asks first)");
        hd.append(p.bRules);
      } else {
        hd.append(p.bStart, p.bStop);
        p.bNew = null;
      }
      // in the header only while this screen follows the size another screen set (term_conn.follow, G-16 J)
      p.bFit = button("tb tfit", "Fit here", null, () => { takeSize(p); });
      p.bFit.setAttribute("title", "Another screen set this terminal's size; resize it to fit this screen");
      if (def.kind !== "eureka") {
        p.bMax = icon("max", "Maximize", null, () => onMax(p));
        hd.append(p.bMax);
      }
      p.hd = hd;
      if (def.kind !== "eureka") {               // put into the header by paintClose (Eureka: ccbridge closes it)
        p.bClose = button("tx", "×", "close " + def.title, () => { onClose(p); });
        p.bClose.setAttribute("title", "Close " + def.title);
      }
      p.msg = el("div", "tmsg hidden");
      p.msg.setAttribute("role", "status");
      p.hint = def.kind === "claude" ? el("div", "thint hidden") : null;
      p.body = el("div", "tbody");
      p.card.append(hd, p.msg, ...(p.hint ? [p.hint] : []), p.body);
      paint(p);
      paintMeter(p);
      return p;
    }
    /** A pane into S.panes (in pane order) and its card into the grid: Claude Code 1, 2, ..., the terminal last. */
    function addPane(p) {
      S.paneSeq++;
      const after = S.panes.find((q) => q.def.pane > p.def.pane) || null;
      S.panes.splice(after ? S.panes.indexOf(after) : S.panes.length, 0, p);
      const next = p.def.pane === 0 ? null : after || paneBy(0);
      S.grid.insertBefore(p.card, next ? next.card : null);
      paintGrid();
    }
    function mount(p, ad) {
      if (ad) {
        p.offHeld = A.holdBack(p);                           // a held Backspace and a stalled pane (term_keys.js); before xterm's listeners
        try { p.term = ad.create(p.body, theme(), font(), A.fontSize()); } catch (e) {
          p.term = null;
          p.offHeld(); p.offHeld = null;                     // the card stays and may try again: one guard at a time
        }
      }
      if (p.term) {
        A.pace(p);
        p.offData = p.term.onData((data) => send(p, { type: "input", data: String(data) }));
        if (RO) { p.ro = new RO(() => scheduleFit(p)); p.ro.observe(p.body); }
        p.body.addEventListener("focusin", () => { if (p.follow) takeSize(p); });   // tapped / clicked into: its size
      } else { A.dropBars(p); p.body.append(el("div", "tnone", NOT_INSTALLED)); }
    }
    /** The terminal off the card (sockets closed, timers stopped, xterm disposed) while the card stays: an Eureka card
     *  collapsed; `mount` puts one back. */
    function unmount(p) {
      closeWs(p);
      clearTimers(p);
      if (p.ro) { try { p.ro.disconnect(); } catch (e) { /* gone */ } p.ro = null; }
      if (p.offData) { p.offData(); p.offData = null; }
      if (p.offHeld) { p.offHeld(); p.offHeld = null; }
      if (p.term) { try { p.term.dispose(); } catch (e) { /* gone */ } p.term = null; }
      if ((p.fixed || p.follow) && p.body) p.body.setAttribute("data-fixed", "");   // a sized replay / a PTY size: ends with its terminal
      if (p.bFit && p.bFit.parentNode) p.bFit.parentNode.removeChild(p.bFit);
      p.shown = p.fixed = p.follow = p.px = null;
      p.retries = 0;
    }
    function dispose(p) {
      p.dead = true;
      unmount(p);
    }
    function removePane(p) {
      dispose(p);
      if (S.dlg && S.dlg.owner === p) S.dlg.done(false);   // its question went with it (closed elsewhere)
      S.paneSeq++;                                    // a list read before this is outdated (term_poll.syncPanes)
      S.panes = S.panes.filter((q) => q !== p);
      S.listed = S.listed.filter((n) => n !== p.def.pane);
      if (p.card.parentNode) p.card.parentNode.removeChild(p.card);
      if (S.max === p.def.pane) S.max = null;
      paintGrid();
    }
    /** The pane's title from the poll ("1 · Board only as the app", "2 · Store +2", "3 · free"; an Eureka's name) onto
     *  its header; the hover lists every open plan. Questions and the buttons' names say "pane 1 · ..." (`def.title`). */
    function paintName(p, s) {
      if (!s.name || p.def.kind === "shell") return;
      p.named = { name: s.name, plans: s.plans || [] };
      const said = p.def.kind === "claude" ? spoken(p.def.pane, s.name) : s.name;
      if (said !== p.def.title) {
        const old = p.def.title;                             // the buttons' labels named the pane: they follow it
        for (const b of [p.bStart, p.bStop, p.selModel, p.selEffort, p.bCompact, p.bNew, p.bRules, p.bFit, p.bMax, p.bClose]) {
          const v = b && b.getAttribute ? b.getAttribute("aria-label") : null;
          if (isStr(v) && v.includes(old)) b.setAttribute("aria-label", v.split(old).join(said));
          const h = b && b.getAttribute ? b.getAttribute("title") : null;
          if (isStr(h) && h.includes(old)) b.setAttribute("title", h.split(old).join(said));
        }
        p.def = Object.assign({}, p.def, { title: said });
      }
      if (p.tt) {
        const more = p.named.plans.length > 1 && / \+\d+$/.exec(s.name);   // "+2" stays in sight when the header cuts the title
        if (more) p.tt.replaceChildren(el("span", "tpre", s.name.slice(0, more.index)), el("span", "tmore", more[0]));
        else p.tt.textContent = s.name;
        p.tt.setAttribute("title", nameTip(p.named));
      }
    }
    /** The server's entry onto a pane; `keep` / `keepRun`: the choice / start changed while it was read (its rules
     *  marker then is the old session's too). */
    function apply(p, s, keep, keepRun) {
      paintName(p, s);
      if (!keep) { p.model = s.model; p.effort = s.effort; }
      if (!keepRun) { p.started = s.started; p.rules = s.rules || null; p.noWatch = s.noWatch || null; }
      p.ctx = s.context_tokens;
      p.today = s.tokens_today;
      if (p.selModel) { p.selModel.value = p.model || "default"; p.selEffort.value = p.effort || "default"; }
      paintMeter(p);
      paintStarted(p);
      A.paintRules(p);
      A.paintWait(p);
    }

    // the Eureka page (eureka.js) replaces this; the Terminal tab has no Eureka card
    const onEurekaRestart = () => {};
    Object.assign(A, { onEurekaRestart, paintName, paint, removePane, refreshStarted, buildPane, addPane, mount, unmount, apply, dispose, paintClose, paintGrid });
  });
})();

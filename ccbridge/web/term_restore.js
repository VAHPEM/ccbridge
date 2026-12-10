/* ccbridge Terminal tab, the banner of this boot's pane restore (termrestore, GET / POST /api/term/restore): after a Mac
   restart it says when the next pane starts (HH:MM), which panes (repo + pane number), why it waits (hold window,
   memory, a test suite, boot loop, held), with "Hold" (while it may still start something) and "Start now" (while held
   or waiting on the hold window / loop / memory guard). Shown only while there is something to say: panes pending,
   starting or held, or panes started in the last RESTORE_RECENT_S. Read on the tab's own poll timer (term_poll's
   schedulePoll, POLL_MS: no loop of its own), every RESTORE_QUIET_TICKS-th tick while it has nothing to say. Every text from
   the server goes in with textContent. A part of the view (`L.parts`, see term_poll.js). */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { isStr } = L;
  const RESTORE_RECENT_S = 300;            // "panes started in the last few minutes"
  const RESTORE_QUIET_TICKS = 4;           // nothing to say: one read every 4th poll tick (POLL_MS each)
  const GO_GUARDS = /^(hold window|boot loop|memory)/;   // the guards `go` lifts (termrestore.go)

  const num = (x) => (typeof x === "number" && isFinite(x) ? x : null);
  const two = (n) => (n < 10 ? "0" : "") + n;
  function hhmm(ts) { const d = new Date(ts * 1000); return two(d.getHours()) + ":" + two(d.getMinutes()); }
  /** The waiting reason without its "; <command> --go starts them" hint (the button is the page's --go). */
  const reason = (s) => (isStr(s) ? s.split("; ")[0].slice(0, 200) : "");
  const paneName = (x) => (isStr(x.repo) ? x.repo.slice(0, 80) : "?") + " pane " + (num(x.pane) === null ? "?" : x.pane);
  const isBusy = (x) => x.state === "pending" || x.state === "starting";

  /** termrestore.status() -> what the banner shows, or null (nothing to say). `busyAt`: when the page last saw a
   *  pending / held pane (epoch s; null: never); `now`: epoch s. -> {when, panes, why, hold, go, busy}. */
  function restoreView(st, now, busyAt) {
    if (!st || typeof st !== "object" || !Array.isArray(st.queue)) return null;
    const q = st.queue.filter((x) => x && typeof x === "object");
    const pend = q.filter(isBusy), heldPanes = q.filter((x) => x.state === "held");
    const held = st.held && typeof st.held === "object" ? st.held : null;
    const waiting = reason(st.waiting);
    const hu = num(st.hold_until);
    if (pend.length || heldPanes.length) {
      const why = held ? reason(held.why) || "held"
        : waiting || (heldPanes.length && !pend.length ? reason(heldPanes[0].why) : "");
      const when = held ? "Held: nothing starts until Start now"
        : !pend.length ? "Held: " + heldPanes.length + " pane" + (heldPanes.length > 1 ? "s wait" : " waits") + " for Start now"
          : /^hold window/.test(waiting) && hu !== null ? "Next start at " + hhmm(hu)
            : waiting ? "Next start when this clears" : "Starting now";
      return { when, panes: pend.concat(heldPanes).map((x) => paneName(x) + (x.state === "held" ? " (held)" : x.state === "starting" ? " (starting)" : "")),
        why, hold: pend.length > 0 && !held, go: !!held || heldPanes.length > 0 || GO_GUARDS.test(waiting), busy: true };
    }
    const since = Math.max(num(busyAt) || 0, hu || 0);
    const started = q.filter((x) => x.state === "started");
    if (!started.length || now - since > RESTORE_RECENT_S) return null;
    const other = q.filter((x) => x.state !== "started" && x.state !== "skipped");
    return { when: "Restored: " + started.length + " pane" + (started.length > 1 ? "s" : "") + " started",
      panes: started.map(paneName).concat(other.map((x) => paneName(x) + " (" + (isStr(x.state) ? x.state.slice(0, 20) : "?") + ")")),
      why: "", hold: false, go: false, busy: false };
  }
  L.restoreView = restoreView;

  L.parts.push(function (A) {
    const { env } = A;
    const { S, doc, el, button, api, setDisabled, host } = A;
    const box = el("div", "trestore");
    box.setAttribute("data-k", "trestore");
    box.setAttribute("role", "status");
    const head = el("div", "trhead");
    const title = el("span", "trtitle", "Pane restore after the restart");
    const when = el("span", "trwhen");
    const bHold = button("tb", "Hold", "hold the pane restore", () => { act("hold"); });
    bHold.setAttribute("title", "Keep the panes stopped until Start now (ccbridge term restore --hold)");
    const bGo = button("tb", "Start now", "start the pane restore now", () => { act("go"); });
    bGo.setAttribute("title", "Start the panes now: ends the hold, the 3-minute wait and the loop and memory guards (ccbridge term restore --go)");
    head.append(title, when, el("span", "sp"), bHold, bGo);
    const panes = el("div", "trpanes");
    const why = el("div", "trwhy");
    const err = el("div", "tbad");
    box.append(head, panes, why, err);
    Object.assign(S, { rs: null, rsBusy: false, rsSkip: 0, rsAt: null, rsErr: "", rsQuiet: false });
    const now = () => (env.now ? env.now() : Date.now()) / 1000;

    function text(e, t) { if (e.textContent !== t) e.textContent = t; }
    function place(e, show) {
      if (show && e.parentNode !== host) host.insertBefore(e, host.childNodes[0]);   // first: above the repo list
      else if (!show && e.parentNode) e.parentNode.removeChild(e);
    }
    /** The banner from the last status read (S.rs): built in place, gone when there is nothing to say. */
    function paintRestore() {
      const t = S.rs && Array.isArray(S.rs.queue) && S.rs.queue.length ? now() : 0;   // no clock read for an empty restore
      const v = restoreView(S.rs, t, S.rsAt);
      S.rsQuiet = !v;
      if (v && v.busy) S.rsAt = t;
      host.className = v ? "term trs" : "term";
      place(box, !!v);
      if (!v) return;
      text(when, v.when);
      text(panes, v.panes.join(", "));
      text(why, v.why ? "Waiting: " + v.why : "");
      text(err, S.rsErr);
      place(bHold, false); place(bGo, false);
      if (v.hold) head.append(bHold);
      if (v.go) head.append(bGo);
      setDisabled(bHold, S.rsBusy); setDisabled(bGo, S.rsBusy);
    }
    function got(j) { S.rs = j && typeof j === "object" ? j : {}; S.rsErr = ""; }
    /** One read of the status, from the tab's poll (`force`: at once, e.g. the tab shown or the page back). */
    function restoreTick(force) {
      if (!S.shown || S.locked || doc.hidden || S.rsBusy) return;
      if (!force && S.rsQuiet && (S.rsSkip = (S.rsSkip + 1) % RESTORE_QUIET_TICKS) !== 0) return;
      S.rsBusy = true;
      api("GET", "/api/term/restore").then(got, () => { S.rs = {}; })     // no restore route, locked, 500: no banner
        .then(() => { S.rsBusy = false; paintRestore(); }).catch((e) => { S.rsBusy = false; throw e; });   // the console has it
    }
    /** Hold / Start now: one POST, the banner then shows the status it answers; an error stays on the banner. */
    function act(action) {
      if (S.rsBusy) return;
      S.rsBusy = true;
      paintRestore();
      api("POST", "/api/term/restore", { action }).then(got, (e) => { S.rsErr = (action === "go" ? "Start now" : "Hold") + " failed: " + String(e && e.message || e).slice(0, 200); })
        .then(() => { S.rsBusy = false; paintRestore(); });
    }
    Object.assign(A, { restoreTick, paintRestore });
  });
})();

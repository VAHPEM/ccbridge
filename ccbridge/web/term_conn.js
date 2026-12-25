/* ccbridge Terminal tab, a pane's connection: its WebSocket (attach, reconnect), size and fit, start and stop.
   A part of the view: `L.parts` in order, each called once with the view's object `A` (env + what the parts before it
   added). What a later part adds is called as `A.name()`. */
(function () {
  "use strict";
  const L = typeof module !== "undefined" && module.exports ? require("./term_base.js") : window.ccbTermParts;
  const { clampSize, FIT_MS, retryDelay, paneState, normalizePanes, wsUrl, isStr, parseServerText } = L;

  L.parts.push(function (A) {
    const { env } = A;
    const { alive, api, WS, getToken, win, S } = A;

    function setMsg(p, text) {
      if (p.msg.textContent !== text) p.msg.textContent = text;
      p.msg.className = text ? "tmsg" : "tmsg hidden";
    }
    function closeWs(p) {
      closeView(p);
      const ws = p.ws;
      p.ws = null;
      p.opened = false;
      p.last = null;
      if (ws) { try { ws.close(); } catch (e) { /* already closed */ } }
    }
    function clearTimers(p) {
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      if (p.fitTimer !== null) { env.clearTimeout(p.fitTimer); p.fitTimer = null; }
      noFollowFit(p);
    }
    function send(p, obj) {
      if (obj.type === "input" && p.follow && !p.wheeling) sendSize(p, true);   // typing here (no swipe, term_touch.js): this screen's size first (G-16 J)
      const ws = p.ws;
      if (ws && p.opened && ws.readyState === 1) { ws.send(JSON.stringify(obj)); return true; }
      return false;
    }
    /** This screen's size to the PTY: on connect (force), when the card resizes, and while following (G-16 J) on
     *  focus, input or "Fit here" (force). A following card sends on its own only when the window's width changed
     *  (window resize, rotation): in the phone layout's auto-height rows its height follows its grid, and the page
     *  scrollbar that growth brings narrows only the card; a phone keyboard changes only the window's height.
     *  A card that is not shown (another maximized, a phone's hidden panes, a closed tab) has no size: it never sends one,
     *  or the terminal's default would resize the pane on every other screen. Shown (ResizeObserver), it sends its own. */
    function sendSize(p, force) {
      if (!p.term || !p.ws || !p.opened || p.fixed) return;          // a sized replay: never reflowed
      if (p.body && (p.body.offsetWidth === 0 || p.body.offsetHeight === 0)) {           // display:none
        if (force) p.last = p.px = null;                             // a connect: its size is sent once the card is shown
        return;
      }
      const px = win ? win.innerWidth : "";                          // the window's width, never the card's
      const was = !!p.follow;
      if (was && !force && p.px === px) { fitFollow(p); return; }    // re-fit, never send
      p.px = px;
      unfollow(p, false);
      const sz = p.term.fit() || {};
      const cols = clampSize(sz.cols);
      const rows = clampSize(sz.rows);
      if (cols === null || rows === null) return;
      if (!force && !was && p.last && p.last.cols === cols && p.last.rows === rows) return;
      p.last = { cols, rows };
      send(p, { type: "resize", cols, rows });
    }
    function scheduleFit(p) {
      if (p.fitTimer !== null || !alive(p)) return;
      p.fitTimer = env.setTimeout(() => {
        p.fitTimer = null;
        if (!alive(p) || !p.term) return;
        if (p.ws && p.opened) sendSize(p, false); else if (!p.fixed) p.term.fit();   // a sized replay: never reflowed
      }, FIT_MS);
    }
    function scheduleReconnect(p) {
      if (!alive(p) || p.timer !== null) return;
      const d = retryDelay(p.retries++);
      setMsg(p, "Connection lost; reconnecting in " + Math.max(1, Math.round(d / 1000)) + " s.");
      p.timer = env.setTimeout(() => { p.timer = null; reconnect(p); }, d);
    }
    /** After a dropped socket: the pane's state again (the board server may have restarted), a start when it does not
     *  run (an exited pane stays exited; one closed elsewhere loses its card, never a start), then a new socket. */
    async function reconnect(p) {
      if (!alive(p)) return;
      let st, gone = false;                          // an Eureka card: its row of the Eureka tab's list (A.eurekaState)
      try {
        if (p.def.kind === "eureka") st = await A.eurekaState(p);
        else {
          const list = normalizePanes(await api("GET", "/api/term/panes?repo=" + encodeURIComponent(p.key)));
          st = paneState(list, p.def.pane);
          gone = p.def.kind === "claude" && !list.some((x) => x.pane === p.def.pane);
        }
      } catch (e) { if (alive(p)) scheduleReconnect(p); return; }
      if (!alive(p) || p.busy) return;
      if (gone) { A.removePane(p); return; }
      if (st.state === "exited") { p.state = "exited"; p.exitCode = st.exit_code; setMsg(p, ""); A.paint(p); return; }
      if (st.state !== "running" && p.def.kind === "eureka") { p.state = st.state; setMsg(p, ""); A.paint(p); return; }  // ccbridge's
      if (st.state !== "running" && p.def.kind === "shell") { A.removePane(p); return; }   // stopped meanwhile: only "+" starts one
      if (st.state !== "running" && !(await doStart(p, false))) { if (alive(p)) scheduleReconnect(p); return; }
      if (alive(p)) { if (st.state === "running") p.started = st.started; p.state = "running"; A.paint(p); attach(p); }
    }
    function bytes(d) {
      return d instanceof ArrayBuffer ? new Uint8Array(d)
        : ArrayBuffer.isView(d) ? new Uint8Array(d.buffer, d.byteOffset, d.byteLength) : null;
    }
    function closeView(p) {
      const ws = p.view;
      p.view = null;
      if (ws) { try { ws.close(); } catch (e) { /* already closed */ } }
    }
    /** G-16 J: the running PTY's size in force ({"type": "pty_size"}: on connect, then after every viewer's resize),
     *  applied once xterm parsed what came before (drawn at the old size). This screen's own size (`p.last`): the
     *  terminal fits the card. Another: it follows: the grid at the PTY's size (never garbled), a smaller font where
     *  that fits it in the card, else the card scrolls (`data-fixed`), and "Fit here" offered. Never sends a size. */
    function follow(p, m, mine) {
      p.term.write(new Uint8Array(0), () => {
        if (!mine() || !p.term) return;
        const own = p.last;
        if (own && own.cols === m.cols && own.rows === m.rows) {
          if (p.follow) p.term.resize(m.cols, m.rows);            // also in a card without a size (hidden, kept): no fit there
          unfollow(p, true);
          return;
        }
        p.follow = { cols: m.cols, rows: m.rows };
        if (p.body) p.body.setAttribute("data-fixed", "1");
        if (p.bFit && p.hd && !p.bFit.parentNode) {               // "Fit here": before Maximize / the close button
          p.bFit.setAttribute("aria-label", "fit " + p.tt.textContent + " to this screen");
          p.hd.insertBefore(p.bFit, p.bMax || p.bClose || null);
        }
        // The grid at once (the bytes after this need it), the font once the sizes stop coming: a replay goes through every
        // size its buffer was drawn at, and one font size more costs a page of terminals about 65 ms (docs/desktop-app.md)
        p.term.resize(m.cols, m.rows);
        noFollowFit(p);
        p.followTimer = env.setTimeout(() => { p.followTimer = null; if (!p.dead) fitFollow(p); }, FIT_MS);
      });
    }
    function noFollowFit(p) { if (p.followTimer) { env.clearTimeout(p.followTimer); p.followTimer = null; } }
    /** The followed grid shown whole: the largest font that fits the card now (its size may have changed since
     *  this screen last sent one), else 8 px and the card scrolls. */
    function fitFollow(p) {
      const m = p.follow;
      if (!m || !p.term || (p.body && p.body.offsetWidth === 0)) return;     // not shown: nothing to measure against
      if (p.term.fitGrid) { p.term.fitGrid(m.cols, m.rows); return; }
      const own = p.last;
      if (p.term.zoom) p.term.zoom(own ? Math.min(1, own.cols / m.cols, own.rows / m.rows) : 1);
      p.term.resize(m.cols, m.rows);
    }
    function unfollow(p, refit) {
      if (!p.follow) return;
      noFollowFit(p);
      p.follow = null;
      if (p.body && !p.fixed) p.body.setAttribute("data-fixed", "");
      if (p.bFit && p.bFit.parentNode) p.bFit.parentNode.removeChild(p.bFit);
      if (p.term && p.term.zoom) p.term.zoom(1);
      if (p.term && refit) p.term.fit();
    }
    /** The terminal back to the card's size after a sized replay (a start, a new view) or following a PTY size. */
    function unfix(p) {
      p.shown = null;
      unfollow(p, false);
      if (!p.fixed) return;
      p.fixed = null;
      if (p.body) p.body.setAttribute("data-fixed", "");
      if (p.term) p.term.fit();
    }
    /** A stopped pane's replay, written at the sizes it was drawn at: from the first {"type": "size"} frame on, every
     *  resize and write waits for xterm to parse what came before (write callbacks), the terminal takes the size (the
     *  card scrolls, `data-fixed`; no fit reflows it until a start). `mine()` false: the rest is dropped. */
    function sizedWriter(p, mine) {
      let queue = null;
      const step = (fn) => { queue = queue.then(() => (mine() ? fn() : null)); };
      return {
        size(m) {
          if (!queue) queue = Promise.resolve();
          step(() => {
            p.fixed = { cols: m.cols, rows: m.rows };
            if (p.body) p.body.setAttribute("data-fixed", "1");   // board.css: the card scrolls
            p.term.resize(m.cols, m.rows);
          });
        },
        write(b) {
          if (queue) step(() => new Promise((done) => p.term.write(b, done)));
          else p.term.write(b);
        },
      };
    }
    /** A stopped pane's last screen: webterm.bridge's not-running branch sends its trimmed replay (input modes off),
     *  then closes. One socket per call (repo opening, a card added by the poll), never reopened and never `p.ws`:
     *  no key, paste, mouse or resize is sent on it, and a start's own socket (attach) closes it and resets.
     *  A text frame {"type": "size"} (termframe.view_parts) comes before the bytes drawn at that size: the terminal
     *  takes that size (the card scrolls; no fit reflows it until a start) once xterm parsed what came before, so
     *  cursor-addressed frames land where the pane drew them. Its exit frame changes nothing: the list says. */
    function view(p) {
      if (!alive(p) || !p.term || p.ws || p.view || p.busy || p.state === "running" || !WS) return;
      let ws;
      try { ws = new WS(wsUrl(win.location, p.key, p.def.pane)); } catch (e) { return; }
      ws.binaryType = "arraybuffer";
      p.view = ws;
      const mine = () => p.shown === ws && !p.ws && p.state !== "running" && !!p.term;
      const out = sizedWriter(p, mine);
      ws.addEventListener("open", () => { if (p.view === ws) { unfix(p); p.term.reset(); p.shown = ws; } });
      ws.addEventListener("message", (ev) => {
        if (p.view !== ws || !mine()) return;
        const d = ev.data;
        if (isStr(d)) { const m = parseServerText(d); if (m && m.type === "size") out.size(m); return; }
        const b = bytes(d);
        if (b) out.write(b);
      });
      ws.addEventListener("close", () => { if (p.view === ws) p.view = null; });
    }
    function attach(p) {
      if (!alive(p) || !p.term || p.ws || p.state !== "running" || !WS) return;
      closeView(p);
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      const seq = ++p.seq;
      return getToken().then(() => {                // the socket itself carries no token: cookie + Origin
        if (!alive(p) || p.ws || p.state !== "running" || seq !== p.seq) return;
        let ws;
        try { ws = new WS(wsUrl(win.location, p.key, p.def.pane)); } catch (e) { scheduleReconnect(p); return; }
        ws.binaryType = "arraybuffer";
        p.ws = ws;
        p.opened = false;
        ws.addEventListener("open", () => {
          if (p.ws !== ws) return;
          p.opened = true;
          p.retries = 0;
          // The server replays the pane's buffer (no doubled output), and before it the modes set earlier that are
          // still on (ptymodes: mouse tracking, so the wheel reaches Claude). The page adds no mode of its own: it
          // cannot know what the program turned off while the repo was not open.
          unfix(p);
          if (p.wroteAt !== null) p.term.reset();             // a new terminal is empty
          p.shown = ws;
          setMsg(p, "");
          sendSize(p, true);
        });
        // A size frame: the host was gone when this socket reached the server (webterm.bridge's stopped branch), so
        // the rest is the stopped replay: written at its recorded size like view(), and no resize is sent on it.
        // Queued steps outlive the socket (its exit and close come before xterm parsed the bytes): owned by p.shown, which
        // the next socket's open (this one's, view()'s) takes over.
        const out = sizedWriter(p, () => p.shown === ws && (!p.ws || p.ws === ws) && !!p.term);
        ws.addEventListener("message", (ev) => {
          if (p.ws !== ws) return;
          const d = ev.data;
          if (isStr(d)) {
            const m = parseServerText(d);
            if (m && m.type === "exit") { p.state = "exited"; p.exitCode = m.code; A.paint(p); }
            else if (m && m.type === "size") out.size(m);
            else if (m && m.type === "pty_size") follow(p, m, () => p.ws === ws && p.shown === ws);
            return;
          }
          const b = bytes(d);
          if (b && p.held) p.held.answered(Date.now());
          if (b) out.write(b);
        });
        ws.addEventListener("close", () => {
          if (p.ws !== ws) return;                  // closed on purpose (stop, close, repo switch, leaving the tab)
          const opened = p.opened;
          p.ws = null;
          p.opened = false;
          p.last = null;
          if (!opened) S.token = null;              // refused handshake (401: cookie gone; 403): ask the server again
          if (alive(p) && p.state === "running") scheduleReconnect(p);
        });
      }, () => { if (alive(p)) scheduleReconnect(p); });
    }
    async function doStart(p, fresh) {
      if (p.def.kind === "eureka") return false;      // opened by ccbridge only (the server answers 403)
      p.busy = true;
      A.paint(p);
      try {
        await p.saving.catch(() => null);               // a choice still being saved reaches this start
        await api("POST", "/api/term/start", { repo: p.key, pane: p.def.pane, fresh: !!fresh });
        if (!alive(p)) return false;
        p.state = "running";
        p.known = true;
        p.exitCode = null;
        setMsg(p, "");
        p.started = undefined;
        p.rules = p.noWatch = null;
        A.refreshStarted(p);
        if (p.hint) p.hint.className = "thint hidden";   // the saved model / effort now applies
        return true;
      } catch (e) {
        if (alive(p)) setMsg(p, "Start failed: " + String(e && e.message || e));
        return false;
      } finally {
        if (alive(p)) { p.busy = false; A.paint(p); }
      }
    }
    async function doStop(p) {
      if (p.def.kind === "eureka") return false;      // closed by ccbridge only
      p.busy = true;
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      closeWs(p);
      A.paint(p);
      try {
        await api("POST", "/api/term/stop", { repo: p.key, pane: p.def.pane });
        if (!alive(p)) return false;
        p.state = "stopped";
        p.exitCode = null;
        setMsg(p, "");
        return true;
      } catch (e) {
        if (alive(p)) setMsg(p, "Stop failed: " + String(e && e.message || e));
        return false;
      } finally {
        if (alive(p)) {
          p.busy = false;
          A.paint(p);
          if (p.state === "running") attach(p);     // the stop failed: back to the running pane
        }
      }
    }
    /** An Eureka card's restart (the Eureka tab): the server stops and starts it (a page never starts it: ccbridge opens
     *  it); `def.owner` names an owner's Eureka (`e:<owner>`), none the shared one (pane 7). The socket stays until the
     *  answer, so a refusal's message is not wiped by a new one opening. */
    async function restartEureka(p) {
      p.busy = true;
      if (p.timer !== null) { env.clearTimeout(p.timer); p.timer = null; }
      A.paint(p);
      let ok = false;
      try {
        const body = { repo: p.key, op: "restart" };
        if (isStr(p.def.owner)) body.owner = p.def.owner;
        const j = await api("POST", "/api/term/eureka", body);
        if (!alive(p)) return false;
        p.state = j.state === "exited" ? "exited" : "running";
        p.exitCode = null;
        setMsg(p, "");
        p.started = undefined;
        p.rules = p.noWatch = null;
        ok = p.state === "running";
      } catch (e) {
        if (alive(p)) setMsg(p, "Restart failed: " + String(e && e.message || e));
      } finally {
        if (alive(p)) {
          p.busy = false;
          A.paint(p);
          if (!ok) attach(p);                       // only when it runs and its socket is gone (reconnect reads its state)
        }
      }
      return ok;
    }
    /** A (re)started process: a new socket, so its output starts on a reset screen (the old one, kept open by the
     *  server after an exit, would block attach). */
    function reattach(p) { closeWs(p); attach(p); }

    // the Eureka page (eureka.js) replaces this with its own row read
    const eurekaState = async () => ({ state: "stopped", exit_code: null });
    const takeSize = (p) => sendSize(p, true);      // "Fit here", focus in a following card (term_card.js)
    Object.assign(A, { eurekaState, scheduleFit, takeSize, reconnect, doStart, restartEureka, reattach, doStop, setMsg, attach, view, closeWs, send, clearTimers });
  });
})();

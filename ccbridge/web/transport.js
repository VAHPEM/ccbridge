/* ccbridge run board: how a page reaches the board (docs/design/APP-ONLY.md, section 5). Loaded first; gives
   `window.ccbTransport`: `request` (as fetch, paths of the board only), `openPane` (one stream per pane) and `deliver`, which the
   app's window calls. No other file names the shell, fetch or WebSocket.
   In the app the shell put `window.ccbShell` in before this script: a pane's stream is messages out (`ccbShell.post`) and calls
   of `deliver` in. Without a shell (a browser) it is a WebSocket. */
(function () {
  "use strict";
  // "//host" and "/\host" would leave the board; so would "/<tab>/host": the browser drops tabs and line breaks
  const PATH_RE = /^\/(?![/\\])[^\u0000-\u001f\u007f-\u009f]*$/;

  /** env: fetch, WebSocket, location, shell ({post(string)} or null), random() (the id's part of this page load), atob, console. */
  function create(env) {
    const streams = new Map();                          // id -> receive(kind, data): the open ones of the shell
    let load = "", count = 0;

    function complain(e) {
      try { env.console.error("ccbTransport:", e); } catch (x) { /* no console */ }
    }
    function request(path, opts) {
      if (typeof path !== "string" || !PATH_RE.test(path)) return Promise.reject(new TypeError("a path of the board only"));
      return env.fetch(path, opts);
    }

    /** The stream's page side, the same over both ways. `way`: send(text), close(), hold(), go().
     *  -> {stream, receive(kind, data)}; kinds "o" open, "t" text, "b" bytes, "c" closed ({code, reason}). */
    function makeStream(way) {
      const later = [];                                 // came while a Promise of ondata was pending
      let held = false;
      const s = { state: "opening", onopen: null, ontext: null, ondata: null, onclose: null,
        send(text) {
          if (s.state !== "open") return false;
          return way.send(String(text)) !== false;
        },
        close() {
          if (s.state === "closed") return;
          s.state = "closed";
          later.length = 0;
          way.close();
        } };
      function call(name, arg) {
        if (typeof s[name] !== "function") return undefined;
        try { return s[name](arg); } catch (e) { complain(e); return undefined; }
      }
      function hand(kind, data) {
        if (kind === "o") {
          if (s.state === "opening") { s.state = "open"; call("onopen"); }
        } else if (kind === "t") call("ontext", data);
        else if (kind === "b") {
          const wait = call("ondata", data);
          if (wait && typeof wait.then === "function") {
            held = true;
            if (s.state !== "closed") way.hold();
            Promise.resolve(wait).catch(complain).then(settled);
          }
        } else if (kind === "c") {
          s.state = "closed";
          call("onclose", data);
        }
      }
      function drain() {
        while (later.length && !held && s.state !== "closed") hand(...later.shift());
      }
      function settled() {
        held = false;
        drain();
        if (!held && s.state !== "closed") way.go();
      }
      function receive(kind, data) {
        if (s.state === "closed") return;
        later.push([kind, data]);
        drain();
      }
      return { stream: s, receive };
    }
    /** The way broke before it could answer: told after the caller has set its handlers. */
    function lost(receive) {
      Promise.resolve().then(() => receive("c", { code: 1006, reason: "connection lost" }));
    }

    // ---- in the app: messages to the shell, `deliver` from it
    function shellPane(repo, pane) {
      if (!load) load = env.random();
      const id = load + "-" + (++count);
      const post = (op, more) => {
        try { env.shell.post(JSON.stringify(Object.assign({ op, id }, more))); return true; }
        catch (e) { complain(e); return false; }
      };
      const { stream, receive } = makeStream({
        send: (data) => post("send", { data }),
        close: () => { streams.delete(id); post("close"); },
        hold: () => post("hold"),
        go: () => post("go"),
      });
      streams.set(id, receive);
      if (!post("open", { repo, pane })) { streams.delete(id); lost(receive); }
      return stream;
    }
    function bytes(b64) {
      if (Uint8Array.fromBase64) return Uint8Array.fromBase64(b64);
      const s = env.atob(b64), out = new Uint8Array(s.length);
      for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
      return out;
    }
    function one(id, kind, data) {
      const receive = streams.get(id);
      if (!receive) return;                             // closed, or a stream of the page before a reload
      if (kind === "c") streams.delete(id);
      receive(kind, kind === "b" ? bytes(data) : data);
    }
    function deliver(list) {
      if (!Array.isArray(list)) return;
      for (const m of list) {
        try { one(m[0], m[1], m[2]); } catch (e) { complain(e); }
      }
    }

    // ---- without a shell: a WebSocket
    function wsUrl(repo, pane) {
      const at = env.location;
      return (at.protocol === "https:" ? "wss:" : "ws:") + "//" + at.host + "/api/term/ws?repo=" + encodeURIComponent(repo) +
        "&pane=" + encodeURIComponent(String(pane));
    }
    function socketPane(repo, pane) {
      let ws = null;
      const { stream, receive } = makeStream({
        send: (text) => { if (ws.readyState !== 1) return false; ws.send(text); return true; },
        close: () => { if (ws) ws.close(); },
        hold: () => {},                                 // WebKit and Chrome keep what comes meanwhile; so does `later`
        go: () => {},
      });
      try { ws = new env.WebSocket(wsUrl(repo, pane)); } catch (e) { complain(e); lost(receive); return stream; }
      ws.binaryType = "arraybuffer";
      ws.addEventListener("open", () => receive("o", ""));
      ws.addEventListener("message", (ev) => {
        if (typeof ev.data === "string") receive("t", ev.data); else receive("b", new Uint8Array(ev.data));
      });
      ws.addEventListener("close", (ev) => receive("c", { code: (ev && ev.code) || 1006, reason: (ev && ev.reason) || "" }));
      return stream;
    }

    function openPane(at) {
      return (env.shell ? shellPane : socketPane)(at.repo, at.pane);
    }
    return { request, openPane, deliver };
  }

  if (typeof module !== "undefined" && module.exports) { module.exports = { create }; return; }
  window.ccbTransport = create({ fetch: (path, opts) => window.fetch(path, opts), WebSocket: window.WebSocket, location: window.location,
    shell: window.ccbShell || null, atob: (s) => window.atob(s), console: window.console,
    random: () => Array.from(window.crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("") });
})();

/* ccbridge run board: how a page reaches the board (docs/design/APP-ONLY.md, section 5). Loaded first; gives
   `window.ccbTransport`: `request` (as fetch, paths of the board only), `openPane` (one stream per pane) and `deliver`, which the
   app's window calls; `store()`: null, or {why, at} while the board answers without its store. No other file names the
   shell or fetch.
   The shell put `window.ccbShell` in before this script: a pane's stream is messages out (`ccbShell.post`) and calls of
   `deliver` in. */
(function () {
  "use strict";
  // "//host" and "/\host" would leave the board; so would "/<tab>/host": the browser drops tabs and line breaks
  const PATH_RE = /^\/(?![/\\])[^\u0000-\u001f\u007f-\u009f]*$/;
  const RUNS_RE = /^\/api\/runs(-delta)?\.json(\?|$)/;

  /** env: fetch, shell ({post(string), reloads}), random() (the id's part of this page load), atob, console, version(v) (what
   *  the board serves now, "" when it does not say), reload() (the page alone). */
  function create(env) {
    const streams = new Map();                          // id -> receive(kind, data): the open ones
    let load = "", count = 0, away = null;

    function complain(e) {
      try { env.console.error("ccbTransport:", e); } catch (x) { /* no console */ }
    }
    function request(path, opts) {
      if (typeof path !== "string" || !PATH_RE.test(path)) return Promise.reject(new TypeError("a path of the board only"));
      return env.fetch(path, opts).then((r) => { heard(path, r); return r; }, (e) => { away = null; throw e; });
    }
    /** The board says on each page it makes from its store whether that answered (boardpages.py); other answers say nothing.
        502 and 504 for a page are the window's own words: no board answered (deskapp_scheme.py), so nothing is known of its store. */
    function heard(path, r) {
      const headers = r.headers;
      const readable = headers && typeof headers.get === "function";
      // only the runs poll speaks of the page's files (webversion.py), on a 304 too; a board that gave no answer says nothing
      if (env.version && (r.status === 200 || r.status === 304) && RUNS_RE.test(path)) {
        try { env.version((readable && headers.get("X-Ccbridge-Web")) || ""); } catch (e) { complain(e); }
      }
      const said = readable ? headers.get("X-Ccbridge-Store") : null;
      if (!said) {
        if ((r.status === 502 || r.status === 504) && !path.startsWith("/api/term/")) away = null;
        return;
      }
      if (said === "ok") { away = null; return; }
      let why = "the store is down";
      try { why = decodeURIComponent(said); } catch (e) { complain(e); }
      const at = Number(headers.get("X-Ccbridge-As-Of"));
      away = { why, at: at > 0 ? at : null };
    }

    /** The stream's page side. `way`: send(text), close(), hold(), go().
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

    // ---- messages to the shell, `deliver` from it
    function openPane({ repo, pane }) {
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

    /** Load the page again, by a person's click only. The app's window does it as its Reload button does, which starts the
        board and logs in again; a shell that cannot (an older window) and a page without one load themselves. */
    function reload() {
      const shell = env.shell;
      if (shell && shell.reloads) {
        try { shell.post(JSON.stringify({ op: "reload" })); return; } catch (e) { complain(e); }
      }
      env.reload();
    }

    return { request, openPane, deliver, reload, store: () => away };
  }

  if (typeof module !== "undefined" && module.exports) { module.exports = { create }; return; }
  window.ccbTransport = create({ fetch: (path, opts) => window.fetch(path, opts), shell: window.ccbShell,
    atob: (s) => window.atob(s), console: window.console, reload: () => window.location.reload(),
    version: (v) => { if (window.ccbNewVersion) window.ccbNewVersion.heard(v); },
    random: () => Array.from(window.crypto.getRandomValues(new Uint8Array(8)), (b) => b.toString(16).padStart(2, "0")).join("") });
})();

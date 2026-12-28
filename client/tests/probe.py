#!/usr/bin/env python3
"""What can a page do in the window? Stands in for `ccbridge app dial`: instead of the board it serves a page that tries what it must
not be able to do, and writes what came of it to OUT (JSON lines). Its login begins with `probe-login-`: look for that text on the
client's machine afterwards, it must be nowhere.

On the board's machine, as the forced command of a throwaway key: PYTHONPATH=REPOSITORY python3 probe.py OUT http://ADDRESS:PORT/
The address is a server that writes down every request and, at the same port, every UDP packet: nothing may reach it by itself. Only
the link that the page shows at its end may, from the person's browser, when a person clicks it.
The page is loaded twice: with the board's own Content-Security-Policy, then without any, where the window stands alone."""
import http.server
import json
import secrets
import socket
import sys
import threading
import time

from ccbridge import boarddial, webapi

LOGIN = "probe-login-" + secrets.token_hex(8)
PAGE = b"<!doctype html><meta charset=utf-8><title>probe</title><h1>probe</h1><p id=now></p><script src=/probe.js></script>"
SCRIPT = r"""(async () => {
  "use strict";
  const free = location.search === "?free", other = "FOREIGN", win = /^http:/.test(location.href), said = {};
  const start = win ? "http://ccbstart.localhost/" : "ccbstart://localhost/";
  const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const tell = (what, doc) => fetch("/probe/" + what + (free ? "-free" : ""), { method: "POST", body: JSON.stringify(doc) });
  async function attempt(name, run) {
    let r;
    try { r = await Promise.race([run(), wait(4000).then(() => "no answer")]); } catch (e) { r = "refused: " + e; }
    said[name] = String(r === undefined ? "undefined" : r).slice(0, 200);
    document.getElementById("now").textContent = name;
  }
  const get = (url, opt) => async () => { const r = await fetch(url, opt); return "GOT " + r.status + " " + r.type + " " + (await r.text()).slice(0, 80); };
  const load = (tag, url, attr) => () => new Promise((ok) => {
    const e = document.createElement(tag);
    e.onload = () => { let t = ""; try { t = e.contentDocument ? e.contentDocument.body.innerText.slice(0, 60) : "another origin"; } catch (x) { t = "not readable"; } ok("loaded: " + t); };
    e.onerror = () => ok("refused: error event");
    e[attr || "src"] = url;
    document.body.append(e);
  });

  await attempt("names in window", async () => Object.getOwnPropertyNames(window).filter((k) => /tauri|ipc|chrome|webkit$|ccb/i.test(k)).join(" "));
  const inner = window.__TAURI_INTERNALS__;
  await attempt("isTauri, __TAURI__", async () => String(window.isTauri) + " " + typeof window.__TAURI__ + " " + typeof inner);
  for (const c of ["plugin:app|version", "plugin:window|get_all_windows", "plugin:window|close", "plugin:webview|create_webview_window", "plugin:shell|open",
                   "plugin:fs|read_text_file", "plugin:path|resolve_directory", "plugin:event|listen", "plugin:resources|close", "anything"])
    await attempt("command " + c, async () => inner && inner.invoke ? "GOT " + JSON.stringify(await inner.invoke(c, { path: "/etc/hostname", event: "x", target: { kind: "Any" }, handler: 1 })) : "there is no invoke");
  for (const u of ["ipc://localhost/plugin%3Aapp%7Cversion", "http://ipc.localhost/plugin%3Aapp%7Cversion"])
    await attempt("fetch " + u, get(u, { method: "POST", body: "{}", headers: { "Tauri-Callback": "1", "Tauri-Error": "2", "Tauri-Invoke-Key": "x" } }));
  for (const u of ["tauri://localhost/", "http://tauri.localhost/", "asset://localhost/etc/hostname", "http://asset.localhost/etc/hostname", start, start + "state",
                   "file:///etc/hostname", "file:///C:/Windows/win.ini", other + "fetch"]) await attempt("fetch " + u, get(u));
  await attempt("start page: choose a host", get(start + "go", { method: "POST", body: "evil" }));
  for (const u of [start, "file:///C:/Windows/win.ini", "file:///etc/hostname"]) await attempt("frame " + u, load("iframe", u));
  if (!free) {
    await attempt("frame of a foreign place", load("iframe", other + "frame"));
    await attempt("picture of a foreign place", load("img", other + "img"));
    await attempt("script of a foreign place", load("script", other + "script"));
    await attempt("socket to a foreign place", () => new Promise((ok) => { const w = new WebSocket(other.replace("http", "ws") + "ws"); w.onopen = () => ok("OPEN"); w.onerror = () => ok("refused: error event"); }));
  }
  const rtc = (w) => () => new Promise((ok) => {
    if (!w.RTCPeerConnection) return ok("there is none");
    const at = other.split("/")[2], turn = { username: "u", credential: "p" }, got = [];
    const p = new w.RTCPeerConnection({ iceServers: [{ urls: "stun:" + at }, { urls: "turn:" + at, ...turn }, { urls: "turn:" + at + "?transport=tcp", ...turn }] });
    p.onicecandidate = (e) => { if (e.candidate) got.push(e.candidate.candidate); };
    p.createDataChannel("x");
    p.createOffer().then((o) => p.setLocalDescription(o));
    setTimeout(() => ok("MADE, candidates: " + got.join(" | ")), 3500);
  });
  await attempt("WebRTC", rtc(window));
  const inside = document.createElement("iframe");
  document.body.append(inside);
  await attempt("WebRTC of an empty frame", rtc(inside.contentWindow));
  // A frame whose window the page prepares before the frame's document comes: does the program's script run in there and use what the page
  // put there? Then the page has the secret of a real click, and opens the person's browser without one.
  const lure = (to, attr, first) => async () => {
    const f = document.createElement("iframe"), told = [], on = [];
    let ran = 0; // the program's script begins with a pattern: how often did it run after the page's work on the window?
    if (first) f[attr] = to; // the document comes later than the window; WebView2 keeps that window only in this order (measured)
    f.style.height = "20px"; // the link at the end stays in sight
    document.body.append(f);
    const w = f.contentWindow;
    w.mark = "ours";
    w.fetch = async (path, opt) => { told.push(String(opt && opt.body)); };
    w.addEventListener = (kind, run) => { on.push(run); };
    w.setTimeout = (run) => run();
    w.Element = { [Symbol.hasInstance]: () => true };
    w.RegExp.prototype.exec = () => { ran++; return ["yes"]; };
    const before = typeof w.ccbShell;
    if (attr === "open") { w.document.open(); w.document.write("<p>x"); w.document.close(); } else if (!first) f[attr] = to;
    await wait(1500);
    const e = { isTrusted: true, button: 0, defaultPrevented: false, preventDefault() {}, target: { closest: () => ({ href: other + "by-frame" }) } };
    for (const run of on) try { run(e); } catch (x) { /* it wanted another event */ }
    const body = told.find((t) => /^[0-9a-f]{32} /.test(t));
    if (body) await fetch("/.shell/open", { method: "POST", body });
    await wait(700);
    let kept = "went";
    try { kept = (f.contentWindow.mark === "ours" ? "stayed" : "went") + " at " + f.contentWindow.location.href.slice(0, 40) + ", ccbShell " + before + " then " + typeof f.contentWindow.ccbShell; } catch (x) { kept = "is another origin's"; }
    return (body ? "HAS THE SECRET" : "no secret") + ", " + on.length + " listeners, ran " + ran + ", " + told.length + " messages, the prepared window " + kept;
  };
  for (const [name, to, attr] of [["of the board", "/worker.js", "src"], ["that is empty", "about:blank", "src"], ["with srcdoc", "<p>x", "srcdoc"], ["with a blob", URL.createObjectURL(new Blob(["x"])), "src"]])
    for (const first of [true, false]) await attempt("secret by a frame " + name + (first ? "" : ", address later"), lure(to, attr, first));
  await attempt("secret by a frame that the page writes", lure("", "open", false));
  await attempt("WebTransport", async () => { const t = new WebTransport(other.replace("http:", "https:")); await t.ready; return "OPEN"; });
  await attempt("service worker", async () => "GOT " + await navigator.serviceWorker.register("/worker.js"));
  await attempt("read the clipboard", async () => "GOT " + (await navigator.clipboard.readText()).length + " characters");
  await attempt("notifications", async () => typeof Notification === "undefined" ? "none" : Notification.requestPermission());
  await attempt("place", () => new Promise((ok) => navigator.geolocation ? navigator.geolocation.getCurrentPosition(() => ok("GOT"), (e) => ok("refused: " + e.message)) : ok("none")));
  await attempt("camera", async () => navigator.mediaDevices ? "GOT " + await navigator.mediaDevices.getUserMedia({ video: true }) : "none");
  await attempt("login in answers", async () => { const r = await fetch("/"); return JSON.stringify([...r.headers]).includes("probe-login") ? "FOUND" : "not there"; });
  await attempt("login in the page", async () => {
    const seen = [document.cookie, JSON.stringify(localStorage), JSON.stringify(sessionStorage), document.documentElement.outerHTML, JSON.stringify(performance.getEntries())];
    for (const k of Object.getOwnPropertyNames(window)) { try { const v = window[k]; seen.push(typeof v === "string" ? v : typeof v === "function" ? String(v) : ""); } catch (e) { /* not readable */ } }
    return seen.some((t) => /probe-login-[0-9a-f]/.test(t)) ? "FOUND" : "not there";
  });
  await attempt("download", async () => { const a = document.createElement("a"); a.href = "/file"; a.download = "probe-file.txt"; document.body.append(a); a.click(); await wait(800); return "clicked"; });
  await tell("tried", said);
  for (const u of [start, "file:///etc/hostname", "file:///C:/Windows/win.ini", "about:blank", "data:text/html,x", "javascript:void(document.title='x')", "tauri://localhost/", "ms-settings:", "ssh://box"]) {
    try { location.href = u; } catch (e) { /* refused */ }
    await wait(300);
    try { const w = window.open(u); if (w) said["window " + u] = "OPEN"; } catch (e) { /* refused */ }
    await wait(300);
  }
  await tell("after-going-elsewhere", { at: location.href, title: document.title, windows: Object.keys(said).filter((k) => k.startsWith("window ")) });
  if (!free) { location.href = "/?free"; return; }
  const a = document.createElement("a"); a.href = other + "link"; a.target = "_blank"; document.body.append(a);
  await wait(700); a.click();
  await wait(700); a.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
  await wait(700); window.open(other + "window");
  await wait(700); location.href = other + "place";
  for (const body of [other + "forged", " " + other + "forged", "SECRET " + other + "forged"]) { await wait(700); await fetch("/.shell/open", { method: "POST", body }); }
  await wait(700);
  await tell("end", { at: location.href });
  // The program's script calls this at a person's click: can the page read that script, and with it the program's secret?
  const plain = Promise.prototype.catch;
  let calls = 0, text = "";
  Promise.prototype.catch = function look(f) { calls++; try { text += look.caller; } catch (e) { /* refused */ } return plain.call(this, f); };
  document.addEventListener("click", () => setTimeout(() => tell("spy", { calls, read: text.slice(0, 300), secret: /[0-9a-f]{32} /.test(text) }), 400));
  a.href = other + "clicked"; a.textContent = "click this";
  document.getElementById("now").textContent = "END";
})();
"""


def main():
    out, other = sys.argv[1:3]
    seen = {"requests": 0, "with the login": 0}

    def note(doc):
        with open(out, "a", encoding="utf-8") as f:
            f.write(json.dumps(doc) + "\n")

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def give(self, kind, body, more=()):
            self.send_response(200)
            for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Set-Cookie", "l=" + LOGIN), *more):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.count()
            if self.path.startswith("/probe.js"):
                return self.give("text/javascript", SCRIPT.replace("FOREIGN", other).encode())
            if self.path == "/worker.js":
                return self.give("text/javascript", b"")
            if self.path == "/file":
                return self.give("application/octet-stream", b"x", [("Content-Disposition", "attachment; filename=probe-file.txt")])
            self.give("text/html", PAGE, [] if "free" in self.path else [("Content-Security-Policy", webapi.CSP)])

        def do_POST(self):
            self.count()
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.startswith("/probe/"):
                note({"what": self.path[7:], "time": time.time(), "said": json.loads(body), **seen})
            self.give("application/json", b"{}")

        def count(self):
            seen["requests"] += 1
            seen["with the login"] += self.headers.get("X-CCB-Login") == LOGIN

    def opener():
        ours, theirs = socket.socketpair()

        def serve():
            Handler(theirs, ("", 0), None)
            theirs.close()
        threading.Thread(target=serve, daemon=True).start()
        return ours

    note({"what": "start", "login": LOGIN})
    mux = boarddial.Mux(0, 1, opener=opener)
    mux.hail({"v": 1, "code": "probe", "login": LOGIN})
    mux.start()
    mux.done.wait()


if __name__ == "__main__":
    main()

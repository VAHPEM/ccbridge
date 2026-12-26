# -*- coding: utf-8 -*-
"""web/transport.js under node (docs/design/APP-ONLY.md, section 5): the page's one way to the board, with the app's shell
(`ccbShell.post` out, `deliver` in) and without it (fetch and a WebSocket)."""
import hashlib
import json
import re
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

import chrome_shell
from ccbridge import machine_local
from chrome_page import CHROME
from term_helpers import ServerBase, sh, wait_until
from test_web_board import NODE, WEB, code_only

PRELUDE = """
const T = require(%s);
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };
const b64 = (s) => Buffer.from(s, "utf8").toString("base64"), text = (b) => Buffer.from(b).toString("utf8");
/** A page with a shell: what it posted, what went to the console. */
function shell(o) {
  const w = { sent: [], errs: [], asked: [] };
  w.t = T.create(Object.assign({ shell: { post: (s) => { if (w.gone) throw new Error("gone"); w.sent.push(JSON.parse(s)); } },
    random: () => "abcdef0123456789", atob: (s) => Buffer.from(s, "base64").toString("latin1"), console: { error: (...a) => w.errs.push(String(a[1])) },
    fetch: async (p, q) => { w.asked.push([p, q]); return "answer"; } }, o || {}));
  w.ops = () => w.sent.map((m) => m.op);
  /** A pane whose calls are written down. */
  w.pane = (pane, more) => {
    const s = w.t.openPane({ repo: "r", pane }), log = [];
    s.onopen = () => log.push("open"); s.ontext = (x) => log.push("t:" + x); s.ondata = (b) => { log.push("b:" + text(b)); };
    s.onclose = (c) => log.push("c:" + c.code + ":" + c.reason);
    Object.assign(s, more || {});
    return { s, log, id: (w.sent[w.sent.length - 1] || {}).id };
  };
  return w;
}
class WS {
  constructor(url) { if (WS.refuse) throw new Error("refused"); this.url = url; this.readyState = 0; this.on = {}; this.sent = []; WS.all.push(this); }
  addEventListener(k, f) { this.on[k] = f; }
  send(x) { this.sent.push(x); }
  close() { this.closed = true; this.readyState = 2; }
}
WS.all = [];
const browser = (loc) => shell({ shell: null, WebSocket: WS, location: loc || { protocol: "http:", host: "127.0.0.1:1" } });
""" % json.dumps(WEB + "/transport.js")


@unittest.skipIf(NODE is None, "node not installed")
class Transport(unittest.TestCase):
    def js(self, body):
        p = subprocess.run([NODE, "-e", PRELUDE + "(async () => {" + body + "})().then((r) => console.log(JSON.stringify(r)),"
                            " (e) => { console.error(e); process.exit(1); });"], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return json.loads(p.stdout)

    # ---- request
    def test_transport_request_takes_paths_of_the_board_only(self):
        out = self.js("""const w = shell(), r = [];
          for (const p of ["https://x/", "//x/a", "/\\\\x", "api", "", null, 7, "/\\t/x/a", "/\\n/x", "/api/a\\r\\nX: y", "/a\\u0000", "/a\\u007f", "/a\\n"]) r.push(await w.t.request(p).then(() => "taken", (e) => e.name));
          return {r, ok: await w.t.request("/api/a?q=\u00e9 x", {method: "POST"}), asked: w.asked};""")
        self.assertEqual(out["r"], ["TypeError"] * 13)
        self.assertEqual((out["ok"], out["asked"]), ("answer", [["/api/a?q=\u00e9 x", {"method": "POST"}]]))

    def test_transport_request_passes_every_status_and_every_error_on(self):
        out = self.js("""const w = shell({fetch: async (p) => { if (p === "/a") { const e = new Error("x"); e.name = "AbortError"; throw e; }
              if (p === "/t") throw new TypeError("gone"); return {status: 502, ok: false}; }});
          const n = (p) => w.t.request(p).then((r) => r.status, (e) => e.name);
          return [await n("/a"), await n("/t"), await n("/x")];""")
        self.assertEqual(out, ["AbortError", "TypeError", 502])

    # ---- a pane with the shell
    def test_transport_store_pages_live_the_boards_word_about_its_store(self):
        """The header of the last page made from the store: down with its sentence and the page's time, until one says ok; other answers say nothing."""
        out = self.js("""const said = (h) => ({headers: {get: (k) => (k in h ? h[k] : null)}}), S = "X-Ccbridge-Store", A = "X-Ccbridge-As-Of", got = [];
          let next; const w = shell({fetch: async () => { if (!next) throw new Error("gone"); return next; }}), ask = async (h) => {
            next = h && said(h); await w.t.request("/api/x").catch(() => null); got.push(w.t.store()); };
          got.push(w.t.store()); await ask({}); await ask({[S]: "ok"});
          await ask({[S]: encodeURIComponent("the store is down (no socket at ü)"), [A]: "1700000000"}); await ask({});
          await ask({[S]: "%zz"}); await ask({[S]: "ok"}); await ask({[S]: "x"}); await ask(null);
          return got;""")
        why = {"why": "the store is down (no socket at ü)", "at": 1700000000}
        self.assertEqual(out, [None, None, None, why, why, {"why": "the store is down", "at": None}, None, {"why": "x", "at": None}, None])

    def test_transport_store_pages_live_a_board_that_is_gone_says_nothing_of_its_store(self):
        """In the app a dead board is no rejected fetch but the window's own 502 or 504: the bar must not go on naming the store."""
        out = self.js("""const S = "X-Ccbridge-Store", got = [], h = (o) => ({get: (k) => (k in o ? o[k] : null)}); let next;
          const w = shell({fetch: async () => next}), ask = async (path, status, o) => {
            next = {status, headers: h(o || {})}; await w.t.request(path); const a = w.t.store(); got.push(a && a.why); };
          for (const gone of [502, 504]) { await ask("/api/runs-delta.json", 200, {[S]: "down"}); await ask("/api/runs-delta.json", gone); }
          await ask("/api/home.json", 503, {[S]: "down"}); await ask("/api/term/machine", 502); await ask("/web/x.js", 404);
          return got;""")
        self.assertEqual(out, ["down", None, "down", None, "down", "down", "down"])

    def test_transport_messages_and_order(self):
        out = self.js("""const w = shell(), p = w.pane("e:bob"), early = p.s.send("x"), st = [p.s.state];
          w.t.deliver([[p.id, "o", ""], [p.id, "t", "size"], [p.id, "b", b64("một")]]); st.push(p.s.state);
          const sent = [p.s.send('{"type":"input","data":"ấ,"}'), p.s.send("2")];
          w.t.deliver([[p.id, "b", b64("two")], [p.id, "t", "exit"], [p.id, "c", {code: 1000, reason: "done"}]]); st.push(p.s.state);
          return {early, st, sent, late: p.s.send("3"), log: p.log, msgs: w.sent, id: /^[a-z0-9]{8,32}-[0-9]{1,9}$/.test(p.id)};""")
        self.assertEqual(out["log"], ["open", "t:size", "b:một", "b:two", "t:exit", "c:1000:done"])
        self.assertEqual((out["early"], out["st"], out["sent"], out["late"]), (False, ["opening", "open", "closed"], [True, True], False))
        ident = out["msgs"][0]["id"]
        self.assertTrue(out["id"], ident)
        self.assertEqual(out["msgs"], [{"op": "open", "id": ident, "repo": "r", "pane": "e:bob"},
                                       {"op": "send", "id": ident, "data": '{"type":"input","data":"ấ,"}'}, {"op": "send", "id": ident, "data": "2"}])

    def test_transport_panes_have_ids_of_their_own(self):
        out = self.js("""const w = shell(), a = w.pane(1), b = w.pane(2);
          w.t.deliver([[b.id, "o", ""], [a.id, "o", ""], [b.id, "b", b64("B")], [a.id, "b", b64("A")]]);
          return {same: a.id === b.id, a: a.log, b: b.log};""")
        self.assertEqual(out, {"same": False, "a": ["open", "b:A"], "b": ["open", "b:B"]})

    def test_transport_close_calls_no_onclose_and_drops_what_comes_later(self):
        out = self.js("""const w = shell(), p = w.pane(1);
          w.t.deliver([[p.id, "o", ""]]); p.s.close(); const st = p.s.state; p.s.close();
          w.t.deliver([[p.id, "b", b64("late")], [p.id, "c", {code: 1000, reason: ""}]]); await settle();
          const q = w.pane(2, {ontext() { q.s.close(); }});
          w.t.deliver([[q.id, "o", ""], [q.id, "t", "x"], [q.id, "b", b64("no")]]);
          return {st, log: p.log, ops: w.ops(), q: q.log};""")
        self.assertEqual(out, {"st": "closed", "log": ["open"], "ops": ["open", "close", "open", "close"], "q": ["open"]})

    def test_transport_hold_and_go(self):
        out = self.js("""const w = shell(); let go; const p = w.pane(1);
          const seen = []; p.s.ondata = (b) => { seen.push(text(b)); return text(b) === "1" ? new Promise((r) => { go = r; }) : undefined; };
          p.s.ontext = (t) => seen.push("t" + t);
          w.t.deliver([[p.id, "o", ""], [p.id, "b", b64("1")], [p.id, "b", b64("2")], [p.id, "t", "3"]]);
          w.t.deliver([[p.id, "b", b64("4")], [p.id, "c", {code: 1001, reason: ""}]]); await settle();
          const held = [seen.slice(), w.ops(), p.s.state]; go(); await settle();
          return {held, seen, ops: w.ops(), log: p.log};""")
        self.assertEqual(out["held"], [["1"], ["open", "hold"], "open"])
        self.assertEqual((out["seen"], out["log"]), (["1", "2", "t3", "4"], ["open", "c:1001:"]))
        self.assertEqual(out["ops"], ["open", "hold"])                    # it ended meanwhile: nothing more to let go

    def test_transport_go_follows_a_hold_also_after_a_rejection(self):
        out = self.js("""const w = shell(), p = w.pane(1); p.s.ondata = () => Promise.reject(new Error("drawing failed"));
          w.t.deliver([[p.id, "o", ""], [p.id, "b", b64("1")]]); await settle();
          return {ops: w.ops(), errs: w.errs.length, state: p.s.state};""")
        self.assertEqual(out, {"ops": ["open", "hold", "go"], "errs": 1, "state": "open"})

    def test_transport_close_while_held_says_nothing_more(self):
        out = self.js("""const w = shell(); let go; const p = w.pane(1, {ondata: () => new Promise((r) => { go = r; })});
          w.t.deliver([[p.id, "o", ""], [p.id, "b", b64("1")], [p.id, "t", "2"]]); p.s.close(); go(); await settle();
          return {ops: w.ops(), log: p.log};""")
        self.assertEqual(out, {"ops": ["open", "hold", "close"], "log": ["open"]})

    def test_transport_every_close_code_once_and_last(self):
        codes = [1000, 1001, 1006, 1008, 1009, 1013, 4401, 4404]
        out = self.js("""const w = shell(), r = [];
          for (const code of %s) { const p = w.pane(1); const c = [p.id, "c", {code, reason: "why"}];
            if (code < 4000) w.t.deliver([[p.id, "o", ""]]); w.t.deliver([c, c, [p.id, "t", "after"]]); r.push([p.log, p.s.state]); }
          return r;""" % codes)
        self.assertEqual(out, [[(["open"] if c < 4000 else []) + ["c:%d:why" % c], "closed"] for c in codes])

    def test_transport_deliver_survives_what_it_does_not_know(self):
        out = self.js("""const w = shell(), p = w.pane(1);
          const r = [w.t.deliver([["zzzzzzzz-1", "b", "AA=="], null, 7, [], [p.id, "?", 1], [p.id, "o", ""], [p.id, "t", "x"]]), w.t.deliver(null), w.t.deliver("x")];
          return {r: r.map((x) => x === undefined), log: p.log};""")
        self.assertEqual(out, {"r": [True] * 3, "log": ["open", "t:x"]})

    def test_transport_a_handler_that_throws_stops_no_other(self):
        out = self.js("""const w = shell(), a = w.pane(1, {ondata() { throw new Error("mine"); }}), b = w.pane(2);
          w.t.deliver([[a.id, "o", ""], [b.id, "o", ""], [a.id, "b", b64("1")], [b.id, "b", b64("2")], [a.id, "t", "3"]]);
          return {a: a.log, b: b.log, errs: w.errs};""")
        self.assertEqual(out, {"a": ["open", "t:3"], "b": ["open", "b:2"], "errs": ["Error: mine"]})

    def test_transport_a_shell_that_is_gone(self):
        out = self.js("""const w = shell(), p = w.pane(1); w.t.deliver([[p.id, "o", ""]]); w.gone = true; const sent = p.s.send("x");
          const q = w.t.openPane({repo: "r", pane: 2}), got = []; q.onclose = (c) => got.push(c.code); await settle();
          return {sent, got, state: q.state};""")
        self.assertEqual(out, {"sent": False, "got": [1006], "state": "closed"})

    def test_transport_bytes_are_whole(self):
        out = self.js("""const w = shell(), all = Uint8Array.from({length: 256}, (_, i) => i); let got;
          const p = w.pane(1, {ondata: (b) => { got = b; }}); w.t.deliver([[p.id, "o", ""], [p.id, "b", Buffer.from(all).toString("base64")]]);
          return got instanceof Uint8Array && Array.from(got).join() === Array.from(all).join();""")
        self.assertTrue(out)

    # ---- without a shell

class OneFile(unittest.TestCase):
    def test_transport_is_the_only_page_file_that_names_the_ways_out(self):
        """The shell, fetch and WebSocket: named in transport.js alone (docs/design/APP-ONLY.md, section 5)."""
        pat = re.compile(r"webkit\s*\.\s*messageHandlers|\bwebkit\b(?!-)|\bccbShell\b|\bWebSocket\b|\bXMLHttpRequest\b|\bEventSource\b"
                         r"|\bsendBeacon\b|(?:window|win|self|globalThis)\s*\.\s*fetch\b|(?<![.\w])fetch\s*\(")
        hits = {p.name for p in Path(WEB).glob("*.js") if pat.search(code_only(p.read_text(encoding="utf-8")))}
        self.assertEqual(hits, {"transport.js"})


def until(js, expression, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if js("Boolean(document.readyState !== 'loading' && (%s))" % expression):
            return True
        time.sleep(0.05)
    return False


# an open stream `s` in the page: what came is in `s.all` (bytes as latin-1) and `s.end`
STREAM = """(() => { const s = ccbTransport.openPane({repo: %s, pane: %d}); window.s%d = s; s.all = []; s.end = null; s.size = 0;
  s.ondata = (b) => { s.all.push(b); s.size += b.length; }; s.onclose = (c) => { s.end = c; };
  s.text = async () => new TextDecoder().decode(await new Blob(s.all).arrayBuffer());
  s.sha = async (n) => { const d = (await new Blob(s.all).arrayBuffer()).slice(0, n);
    return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", d)), (x) => x.toString(16).padStart(2, "0")).join(""); };
  return true; })()"""


@unittest.skipIf(CHROME is None, "Chrome not installed")
class InChrome(ServerBase):
    """The board's pages as the app shows them, in headless Chrome: transport.js, the window's requests and streams, the board's
    socket, a real pane."""
    LINES = 60000
    CMD = staticmethod(sh("stty raw -echo icrnl; read -r x; seq -f 'line %%.0f of the flood' %d; exec cat" % LINES))

    def setUp(self):
        for name, value in (("cards", None), ("next_backup", "03:17")):     # the Machine tab asks no real program
            p = mock.patch.object(machine_local, name, machine_local.Kept(lambda v=value: v, 300))
            p.start()
            self.addCleanup(p.stop)
        super().setUp()
        self.srv.RequestHandlerClass.web_dir = str(WEB)             # the real pages, over the board's own socket
        for n in (1, 2):
            status, got = self.post("/api/term/start", {"repo": self.key, "pane": n})
            self.assertEqual(status, 200, got)

    def page(self, path="/"):
        return chrome_shell.page(self.login, path)

    def test_transport_in_chrome_streams_are_whole_and_a_reload_ends_them(self):
        want = "".join("line %d of the flood\n" % i for i in range(1, self.LINES + 1)).encode()
        with self.page() as (shell, call, js):
            self.assertTrue(until(js, "window.ccbTransport && window.ccbShell"))
            for n in (1, 2):
                js(STREAM % (json.dumps(self.key), n, n))
            self.assertTrue(until(js, "s1.state === 'open' && s2.state === 'open'"))
            js("[s1, s2].map((s) => s.send(JSON.stringify({type: 'input', data: 'go\\n'})))")
            self.assertTrue(until(js, "s1.size >= %d && s2.size >= %d" % (len(want), len(want))), js("[s1.size, s2.size, s1.end]"))
            for n in (1, 2):
                self.assertEqual(js("s%d.sha(%d)" % (n, len(want))), hashlib.sha256(want).hexdigest())
            js("s1.send(JSON.stringify({type: 'input', data: 'Tiếng Việt, được!'}))")
            self.assertTrue(until(js, "s1.size === %d" % (len(want) + len("Tiếng Việt, được!".encode()))))
            self.assertTrue(js("s1.text()").endswith("Tiếng Việt, được!"))
            old = list(shell.panes.streams.values())
            self.assertEqual(len(old), 2)
            call("Page.reload")
            self.assertTrue(until(js, "!window.s1 && window.ccbTransport"))
            self.assertFalse([s for s in shell.panes.streams.values() if s in old])
            self.assertTrue(wait_until(lambda: all(s.sock.fileno() == -1 for s in old)))
            js(STREAM % (json.dumps("nosuchrepo"), 1, 1))
            self.assertTrue(until(js, "s1.end"))
            self.assertEqual(js("s1.end.code"), 4404)
            self.assertEqual(js("ccbErrors"), [])

    def test_transport_in_chrome_the_terminal_types_into_a_pane(self):
        with self.page("/#/terminal/" + self.key) as (shell, call, js):
            self.assertTrue(until(js, "document.querySelectorAll('.xterm').length >= 2"), js("document.body.innerText.slice(0, 500)"))
            # an open pane tells its size; what is typed before that goes nowhere, as with a WebSocket
            self.assertTrue(wait_until(lambda: len([m for m in shell.said if "resize" in m]) >= 2))
            js("document.querySelector('.xterm textarea').focus()")
            call("Input.insertText", text="go")
            call("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r")
            call("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13)
            shown = "[...document.querySelectorAll('.xterm-rows')].some((r) => r.textContent.replace(/\u00a0/g, ' ').includes(%s))"
            self.assertTrue(until(js, shown % json.dumps("line %d of the flood" % self.LINES)),
                            js("[...document.querySelectorAll('.xterm-rows')].map((r) => r.textContent.slice(-300))"))
            call("Input.insertText", text="Được rồi.")
            self.assertTrue(until(js, shown % json.dumps("Được rồi.")))
            self.assertEqual(js("ccbErrors"), [])

    def test_transport_in_chrome_every_tab_loads_through_the_shell(self):
        with self.page() as (shell, _call, js):
            for tab in ("home", "map", "machine", "eureka", "plans", "log"):
                js("location.hash = '#/%s'" % tab)
                self.assertTrue(until(js, "document.querySelector('main, #view, body').innerText.trim().length > 40"), tab)
                time.sleep(0.3)
            self.assertEqual(js("ccbErrors"), [])
            self.assertTrue(js("ccbTransport.request('/api/nothing').then((r) => r.status)") == 404)
            asked = {p.split("?")[0] for _, p in shell.asked}
            self.assertTrue({"/", "/web/transport.js", "/web/map.js", "/web/machine.js", "/web/eureka.js", "/web/plans.js"} <= asked, asked)


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""The run board's Terminal tab (ccbridge/web/term.js + its hooks in board.js / board.css): static sink / theme checks
and node-driven tests of the tab, routes, repo sidebar, pane cards and the Contract A client, against a fake server,
fake WebSocket, fake xterm.js and fake ResizeObserver (tests/fixtures/webterm/harness.js, built on the webboard one)."""
import json
import os
import re
import subprocess
import tempfile
import unittest

from test_web_board import NODE, WEB, code_only, read

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HARNESS = os.path.join(ROOT, "tests", "fixtures", "webterm", "harness.js")


def run_node(body, timeout=60):
    """Run an async JS body with H = the webterm harness and T = term.js; the body returns a JSON-able value."""
    script = ("const H = require(%s); const T = H.term; const B = H.board;\n"
              "const txt = (e) => (e ? e.textContent : null);\n(async () => {\n%s\n})().then("
              "(v) => { process.stdout.write(JSON.stringify(v === undefined ? null : v)); },"
              "(e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });\n") % (json.dumps(HARNESS), body)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(script)
        p = subprocess.run([NODE, path], capture_output=True, text=True, timeout=timeout, cwd=d, env=dict(os.environ, TZ="UTC"))
    if p.returncode != 0:
        raise AssertionError("node failed:\n" + p.stderr[-3000:])
    return json.loads(p.stdout)


def css_vars(css, light):
    """board.css's :root variables, dark or light."""
    blocks = re.findall(r":root\{([^}]*)\}", css)
    out = {}
    for b in blocks[:2] if light else blocks[:1]:
        out.update(dict(re.findall(r"(--[a-z]+):([^;]+);", b)))
    return out


# ---------------------------------------------------------------------------------------------- static checks
class TermStatic(unittest.TestCase):
    def test_fallback_sinks_none_in_term_js(self):
        js = code_only(read("term.js"))
        forbidden = [r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\s*\.\s*write",
                     r"\beval\s*\(", r"\bnew\s+Function\b", r"set(Timeout|Interval)\s*\(\s*[\"'`]", r"\bsetInterval\b",
                     r"\.style\s*[.=\[]", r"\bimport\s*\(", r"\bwindow\.open\b", r"\blocation\s*\.\s*(hash|href|assign|replace)\b",
                     r"\bon[a-z]+\s*=\s*", r"\bhttps?://", r"\bconsole\.", r"\blocalStorage\b", r"\bsessionStorage\b",
                     r"\bdocument\.cookie\b", r"\bpushState\b", r"\breplaceState\b"]
        for pat in forbidden:
            self.assertIsNone(re.search(pat, js), "forbidden in term.js: " + pat)
        for arg in re.findall(r"setAttribute\(\s*([^,]+),", js):
            m = re.fullmatch(r'"([a-z-]+)"', arg.strip())
            self.assertIsNotNone(m, "setAttribute with a non-literal name: " + arg)
            self.assertFalse(m.group(1).startswith("on") or m.group(1) in ("style", "src", "srcdoc"), m.group(1))
        # href only ever a #/terminal/<encoded key> route
        self.assertEqual(re.findall(r'setAttribute\("href",\s*(.+?)\);', js), ["termHash(r.key)"])
        # fetch: /api/term/ only
        self.assertEqual(re.findall(r"\benv\.fetch\(\s*([^,]+),", js), ['"/api/term/login"', '"/api/term/token"', "path", '"/api/term/repos"'])
        self.assertIn('if (!isStr(path) || !path.startsWith("/api/term/")) throw', js)

    def test_fallback_board_loads_only_fixed_assets(self):
        js = code_only(read("board.js"))
        m = re.search(r"const ASSETS = (\[[^\]]*\]);", js)
        self.assertEqual(json.loads(m.group(1)), ["/web/term.js", "/web/vendor/xterm/xterm.js",
                                                  "/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css"])
        self.assertIn('if (!ASSETS.includes(url)) return Promise.reject(new Error("refused asset"));', js)
        self.assertRegex("term.js", r"^[a-z0-9_-]+\.(html|js|css|svg)$")   # servable under /web/<name>
        self.assertEqual(sorted(re.findall(r"\s(?:src|href)\s*=\s*\"([^\"]*)\"", read("index.html"))),
                         ["/web/board.css", "/web/board.js"])           # index.html unchanged: term.js only on demand

    def test_theme_term_css_uses_board_variables(self):
        css = read("board.css")
        part = css[css.index("/* Terminal tab"):]
        rules = re.sub(r"#f78166", "", part)        # the board's own accent underline, as in .nav a.on / .side a.on
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", rules), "terminal styles: board variables only")
        self.assertIn("var(--bg)", part)
        self.assertIn("var(--bd)", part)
        self.assertRegex(part, r"@media \(max-width: 900px\)\{\.term\{grid-template-columns:minmax\(0,1fr\)")
        self.assertIn(".tgrid{grid-template-columns:minmax(0,1fr);grid-template-rows:none", part)
        for v in ("--tsel", "--tcyan"):
            self.assertIn(v, css_vars(css, False))
            self.assertIn(v, css_vars(css, True))

    @unittest.skipIf(NODE is None, "node not installed")
    def test_theme_xterm_colours_from_board_variables(self):
        css = read("board.css")
        for light in (False, True):
            vs = css_vars(css, light)
            out = run_node("const v = %s; return {t: T.themeFrom((n) => v[n]), map: T.THEME_VARS};" % json.dumps(vs))
            for key, var, _ in out["map"]:
                self.assertIn(var, vs, var)
                self.assertEqual(out["t"][key], vs[var].strip(), key)
            self.assertEqual(out["t"]["background"], vs["--bg"])
            self.assertEqual(out["t"]["foreground"], vs["--fg"])
        out = run_node("return T.themeFrom((n) => n === '--bg' ? 'url(x)' : '');")
        self.assertEqual(out["background"], "#0d1117")      # a bad value falls back

    @unittest.skipIf(NODE is None, "node not installed")
    def test_theme_terminals_created_with_board_theme(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          return t.xt().map((x) => [x.o.theme.background, x.o.theme.foreground, x.o.theme.red, x.o.fontFamily]);
        """)
        self.assertEqual(len(out), 4)
        self.assertEqual(out[0], ["#0d1117", "#e6edf3", "#f85149", "ui-monospace, Menlo, monospace"])

    @unittest.skipIf(NODE is None, "node not installed")
    def test_fallback_node_check_syntax(self):
        p = subprocess.run([NODE, "--check", os.path.join(WEB, "term.js")], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)


# ---------------------------------------------------------------------------------------------- the tab and routes
@unittest.skipIf(NODE is None, "node not installed")
class TabRoute(unittest.TestCase):
    def test_tab_next_to_repositories(self):
        out = run_node("""
          const t = await H.boot();
          const tabs = () => t.$("nav").childNodes.map((a) => [txt(a), a.getAttribute("href"), a.className]);
          const home = tabs();
          const termBefore = t.assets.slice();
          await t.go("#/terminal");
          const term = tabs();
          await t.go("#/terminal/mast");
          const picked = tabs();
          await t.go("#/r/ccbridge");
          return {home, termBefore, term, picked, repo: t.$("nav").childNodes.map((a) => txt(a.childNodes[1]))};
        """)
        self.assertEqual(out["home"], [["Repositories7", "#/", "on"], ["Terminal7", "#/terminal", ""]])
        self.assertEqual(out["termBefore"], [])                       # nothing terminal runs on the board routes
        self.assertEqual(out["term"], [["Repositories7", "#/", ""], ["Terminal3", "#/terminal", "on"]])  # /api/term/repos count
        self.assertEqual(out["picked"][1], ["Terminal3", "#/terminal/mast", "on"])   # the tab keeps the last repo
        self.assertEqual(out["repo"], ["Runs", "Plans", "Needs you"])            # repo pages: their own tabs

    def test_route_parse_serialize(self):
        out = run_node("""
          const P = (h) => { const r = B.parseRoute(h); return [r.view, r.term, B.routeHash(r)]; };
          return ["#/terminal", "#/terminal/", "#/terminal/mast", "#/terminal/my%20repo", "#/terminal/..",
                  "#/terminal/a%2Fb", "#/terminal/%E0%A4%A", "#/terminal/a/b", "#/terminal?q=x", "#/", "#/r/mast"].map(P);
        """)
        self.assertEqual(out[0], ["terminal", None, "#/terminal"])
        self.assertEqual(out[1], ["terminal", None, "#/terminal"])
        self.assertEqual(out[2], ["terminal", "mast", "#/terminal/mast"])
        self.assertEqual(out[3], ["terminal", "my repo", "#/terminal/my%20repo"])
        self.assertEqual(out[4], ["terminal", None, "#/terminal"])
        self.assertEqual(out[5], ["terminal", None, "#/terminal"])   # a slash in a key is refused
        self.assertEqual(out[6], ["terminal", None, "#/terminal"])
        self.assertEqual(out[7][0], "home")
        self.assertEqual(out[8], ["terminal", None, "#/terminal"])
        self.assertEqual(out[9], ["home", None, "#/"])
        self.assertEqual(out[10], ["repo", None, "#/r/mast"])

    def test_route_back_forward_reload_keep_selection(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const sel = () => t.page().byClass("trepo").filter((a) => a.hasClass("on")).map(txt);
          const title = () => txt(t.page().byClass("ttitle")[0]);
          const r = {reload: [sel(), title()]};
          // a click on a repo: the board's own link handling (pushState)
          const a = t.page().byClass("trepo").find((x) => x.getAttribute("href") === "#/terminal/labhand");
          t.doc.dispatch("click", {target: a.childNodes[0], button: 0});
          await t.settle();
          r.clicked = [t.win.location.hash, sel(), title()];
          t.win.history.go(-1); await t.settle();
          r.back = [t.win.location.hash, sel(), title()];
          t.win.history.go(1); await t.settle();
          r.fwd = [t.win.location.hash, sel(), title()];
          return r;
        """)
        self.assertEqual(out["reload"], [["mast~/work/mast"], "mast~/work/mast"])
        self.assertEqual(out["clicked"], ["#/terminal/labhand", ["labhand/opt/labhand"], "labhand/opt/labhand"])
        self.assertEqual(out["back"], ["#/terminal/mast", ["mast~/work/mast"], "mast~/work/mast"])
        self.assertEqual(out["fwd"][0], "#/terminal/labhand")

    def test_route_other_board_routes_unchanged(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const live = t.WS.live().length;
          await t.go("#/");
          const home = {cls: t.page().className, term: t.page().byClass("term").length, repos: t.page().byClass("repo").length,
                        live: t.WS.live().length, ro: t.RO.all.every((o) => o.off), disposed: t.xt().every((x) => x.disposed),
                        filter: t.$("filter").className};
          const before = t.ts.log.length;
          await t.timers.fire();           // the board keeps polling; nothing reconnects
          home.after = t.ts.log.slice(before).map((l) => l.path);
          home.ws = t.WS.all.length;
          await t.go("#/r/ccbridge");
          home.repoPage = t.page().className;
          await t.go("#/terminal/mast");   // back again: new sockets (the panes kept running on the server)
          home.again = [t.page().byClass("tcard").length, t.WS.all.length];
          return {live, home};
        """)
        self.assertEqual(out["live"], 4)
        h = out["home"]
        self.assertEqual((h["cls"], h["term"], h["repos"], h["live"], h["ro"], h["disposed"]), ("dash", 0, 7, 0, True, True))
        self.assertEqual(h["filter"], "filter")
        self.assertEqual(h["after"], [])
        self.assertEqual(h["ws"], 4)
        self.assertEqual(h["repoPage"], "page")
        self.assertEqual(h["again"], [4, 8])

    def test_route_terminal_keys_not_taken_by_board_shortcuts(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal"});
          const ev = t.doc.dispatch("keydown", {key: "/", target: t.doc.body});
          return [ev.defaultPrevented || false, t.doc.activeElement === t.$("filter")];
        """)
        self.assertEqual(out, [False, False])


# ---------------------------------------------------------------------------------------------- sidebar
@unittest.skipIf(NODE is None, "node not installed")
class Sidebar(unittest.TestCase):
    def test_sidebar_repos_filter_and_selection(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal"});
          const rows = () => t.page().byClass("trepo").map((a) => [txt(a.byClass("tn")[0]), txt(a.byClass("tp")[0]),
                                                                  a.getAttribute("href"), a.className, a.getAttribute("title")]);
          const all = rows();
          const none = txt(t.page().byClass("tmain")[0]);
          const f = t.page().byClass("tfilter")[0];
          f.value = "WORK"; f.dispatch("input"); const byPath = rows().map((r) => r[0]);
          f.value = "zzz"; f.dispatch("input"); const nomatch = txt(t.page().byClass("tlist")[0]);
          f.value = ""; f.dispatch("input");
          await t.go("#/terminal/nope");
          return {all, none, byPath, nomatch, unknown: txt(t.page().byClass("tmain")[0]), ws: t.WS.all.length,
                  calls: t.ts.log.map((l) => l.path)};
        """)
        self.assertEqual(out["all"], [["ccbridge", "~/ccbridge", "#/terminal/ccbridge", "trepo", "/Users/ve/ccbridge"],
                                      ["mast", "~/work/mast", "#/terminal/mast", "trepo", "/Users/ve/work/mast"],
                                      ["labhand", "/opt/labhand", "#/terminal/labhand", "trepo", "/opt/labhand"]])
        self.assertIn("Pick a repository", out["none"])
        self.assertEqual(out["byPath"], ["mast"])
        self.assertEqual(out["nomatch"], "No repository matches.")
        self.assertEqual(out["unknown"], "Unknown repository: nope")
        self.assertEqual(out["ws"], 0)
        # nothing started without a repo; the token is asked once (a 401 would show the locked note at once)
        self.assertEqual(out["calls"], ["/api/term/repos", "/api/term/token"])

    def test_sidebar_escapes_repo_names(self):
        out = run_node("""
          const evil = '<img src=x onerror="alert(1)">';
          const t = await H.boot({hash: "#/terminal", repos: [{key: "a b?&#x", name: evil, path: "/tmp/" + evil},
                                                              {key: "../x", name: "dotdot", path: "/x"}, {key: 5, name: "num"}]});
          const a = t.page().byClass("trepo");
          const tags = new Set(t.page().findAll(() => true).map((e) => e.tagName));
          return {n: a.length, href: a[0].getAttribute("href"), name: txt(a[0].byClass("tn")[0]), img: tags.has("IMG"),
                  parsed: B.parseRoute(a[0].getAttribute("href")).term};
        """)
        self.assertEqual(out["n"], 1)                          # invalid keys dropped
        self.assertEqual(out["href"], "#/terminal/a%20b%3F%26%23x")
        self.assertEqual(out["name"], '<img src=x onerror="alert(1)">')   # text, never markup
        self.assertFalse(out["img"])
        self.assertEqual(out["parsed"], "a b?&#x")

    def test_sidebar_repos_error_retries(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          t.ts.down = true;
          await t.go("#/terminal");
          const err = txt(t.page().byClass("tlist")[0]);
          t.ts.down = false;
          await t.timers.fire();
          return {err, rows: t.page().byClass("trepo").length};
        """)
        self.assertIn("could not be loaded", out["err"])
        self.assertEqual(out["rows"], 3)


# ---------------------------------------------------------------------------------------------- panes
@unittest.skipIf(NODE is None, "node not installed")
class Panes(unittest.TestCase):
    def test_pane_cards_titles_states_buttons(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [{state: "running", exit_code: null},
            {state: "exited", exit_code: 3}, {state: "stopped", exit_code: null}, {state: "running", exit_code: null}]}});
          const c = t.cards();
          return {titles: c.map((x) => txt(x.byClass("tt")[0])),
                  buttons: c.map((x) => x.findAll((e) => e.tagName === "BUTTON").map(txt)),
                  states: c.map((x) => [x.byClass("tdot")[0].className, txt(x.byClass("tst")[0])]),
                  dis: c.map((x) => [t.btn(x, "Start").getAttribute("disabled") !== null, t.btn(x, "Stop").getAttribute("disabled") !== null]),
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body)};
        """)
        self.assertEqual(out["titles"], ["Terminal", "Claude Code 1", "Claude Code 2", "Claude Code 3"])
        self.assertEqual(out["buttons"][0], ["Start", "Stop", "Maximize"])
        self.assertEqual(out["buttons"][1], ["Start", "Stop", "New conversation", "Maximize"])
        self.assertEqual(out["states"], [["tdot s-running", "running"]] * 4)     # all ready at once
        self.assertEqual(out["dis"], [[True, False]] * 4)
        self.assertEqual(out["starts"], [{"repo": "mast", "pane": 1, "fresh": False}, {"repo": "mast", "pane": 2, "fresh": False}])

    def test_pane_stop_start(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const c = t.cards()[2];
          const ws0 = t.WS.all[2];
          t.btn(c, "Stop").click(); await t.settle();
          const stopped = [txt(c.byClass("tst")[0]), ws0.readyState, t.ts.panes.mast[2].state, t.WS.all.length];
          await t.timers.fire();                      // no reconnect after a stop
          const after = t.WS.all.length;
          t.btn(c, "Start").click(); await t.settle();
          return {stopped, after, started: [txt(c.byClass("tst")[0]), t.WS.all.length, t.WS.all[4].url.includes("pane=2")],
                  last: t.ts.log.filter((l) => l.method === "POST").slice(-2).map((l) => [l.path, l.body])};
        """)
        self.assertEqual(out["stopped"], ["stopped", 3, "stopped", 4])
        self.assertEqual(out["after"], 4)
        self.assertEqual(out["started"], ["running", 5, True])
        self.assertEqual(out["last"], [["/api/term/stop", {"repo": "mast", "pane": 2}],
                                       ["/api/term/start", {"repo": "mast", "pane": 2, "fresh": False}]])

    def test_pane_new_conversation(self):
        out = run_node("""
          const no = await H.boot({hash: "#/terminal/mast", confirm: false});
          no.btn(no.cards()[1], "New conversation").click(); await no.settle();
          const declined = [no.confirms, no.ts.log.filter((l) => l.path === "/api/term/stop").length];
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const x1 = t.xt()[1];
          x1.out.push("old screen");
          t.btn(t.cards()[1], "New conversation").click(); await t.settle();
          const posts = t.ts.log.filter((l) => l.method === "POST").slice(-2).map((l) => [l.path, l.body]);
          await t.openAll();
          // a stopped pane: no confirm, a fresh start
          t.ts.panes.mast[3].state = "running";
          t.btn(t.cards()[3], "Stop").click(); await t.settle();
          const n = t.confirms.length;
          t.btn(t.cards()[3], "New conversation").click(); await t.settle();
          return {declined, confirm: t.confirms[0], posts, cleared: x1.text(), n2: t.confirms.length - n,
                  fresh: t.ts.log.filter((l) => l.path === "/api/term/start").slice(-1)[0].body};
        """)
        self.assertEqual(out["declined"], [["Stop Claude Code 1 and start a new conversation?"], 0])
        self.assertEqual(out["confirm"], "Stop Claude Code 1 and start a new conversation?")
        self.assertEqual(out["posts"], [["/api/term/stop", {"repo": "mast", "pane": 1}],
                                        ["/api/term/start", {"repo": "mast", "pane": 1, "fresh": True}]])
        self.assertEqual(out["cleared"], "")                    # the new socket resets the screen
        self.assertEqual(out["n2"], 0)
        self.assertEqual(out["fresh"], {"repo": "mast", "pane": 3, "fresh": True})

    def test_pane_start_after_exit_opens_new_socket(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const w = t.WS.all[0];
          w.recv('{"type":"exit","code":1}');                    // the server keeps this socket open after the exit
          t.btn(t.cards()[0], "Start").click(); await t.settle();
          const w2 = t.WS.all[4];
          return [t.WS.all.length, w.readyState, w2 && w2.url.includes("pane=0"), txt(t.cards()[0].byClass("tst")[0])];
        """)
        self.assertEqual(out, [5, 3, True, "running"])

    def test_pane_maximize_restore(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const grid = () => t.page().byClass("tgrid")[0].className;
          const c = t.cards();
          t.btn(c[2], "Maximize").click();
          const max = [grid(), c.map((x) => x.className), txt(c[2].findAll((e) => e.tagName === "BUTTON").slice(-1)[0]), t.xt()[2].focused];
          t.btn(c[2], "Restore").click();
          return {max, restored: [grid(), c.map((x) => x.className)]};
        """)
        self.assertEqual(out["max"], ["tgrid max", ["tcard", "tcard", "tcard on", "tcard"], "Restore", True])
        self.assertEqual(out["restored"], ["tgrid", ["tcard"] * 4])

    def test_pane_start_failure_shows_message(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          t.ts.fail["/api/term/start"] = "spawn failed";
          await t.go("#/terminal/mast");
          const c = t.cards()[0];
          return [txt(c.byClass("tmsg")[0]), c.byClass("tmsg")[0].className, txt(c.byClass("tst")[0]), t.WS.all.length,
                  t.btn(c, "Start").getAttribute("disabled")];
        """)
        self.assertEqual(out, ["Start failed: spawn failed", "tmsg", "stopped", 0, None])


# ---------------------------------------------------------------------------------------------- protocol client
@unittest.skipIf(NODE is None, "node not installed")
class Protocol(unittest.TestCase):
    def test_protocol_token_once_header_order(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.go("#/terminal/labhand");
          await t.go("#/terminal/mast");
          const log = t.ts.log;
          return {tokens: log.filter((l) => l.path === "/api/term/token").length,
                  first: log.slice(0, 4).map((l) => l.method + " " + l.path),
                  headers: log.filter((l) => !/token|repos/.test(l.path)).every((l) => l.token === H.TOKEN),
                  ws: t.WS.all[0].url, bin: t.WS.all[0].binaryType, hash: t.win.location.hash,
                  pushes: t.win.pushes.concat(t.win.replaces).some((u) => u.includes(H.TOKEN))};
        """)
        self.assertEqual(out["tokens"], 1)
        self.assertEqual(out["first"], ["GET /api/term/repos", "GET /api/term/token", "GET /api/term/panes?repo=mast",
                                        "POST /api/term/start"])
        self.assertTrue(out["headers"])
        self.assertEqual(out["ws"], "ws://127.0.0.1:8765/api/term/ws?repo=mast&pane=0")   # no token in a URL
        self.assertEqual(out["bin"], "arraybuffer")
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertFalse(out["pushes"])

    def test_protocol_output_exit_input_resize(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const w = t.WS.all[1], x = t.xt()[1];
          w.bin("replay\\r\\n"); w.bin("héllo");
          x.type("ls\\r");
          x.el._size = [120, 40];
          const fits0 = x.fits;
          for (let i = 0; i < 20; i++) t.RO.all[1].trigger();                    // a resize storm
          await t.timers.fire();
          const stormFits = x.fits - fits0;
          t.RO.all[1].trigger(); await t.timers.fire();                           // same size: nothing sent
          w.recv('{"type": "exit", "code": 0}');
          const c = t.cards()[1];
          return {stormFits, text: x.text(), sent: w.sent, state: [c.byClass("tdot")[0].className, txt(c.byClass("tst")[0])],
                  start: t.btn(c, "Start").getAttribute("disabled")};
        """)
        self.assertEqual(out["stormFits"], 1)                  # one fit per storm, not one per observer call
        self.assertEqual(out["text"], "replay\r\nhéllo")
        self.assertEqual(out["sent"], [{"type": "resize", "cols": 80, "rows": 24}, {"type": "input", "data": "ls\r"},
                                       {"type": "resize", "cols": 120, "rows": 40}])
        self.assertEqual(out["state"], ["tdot s-exited", "exited (0)"])
        self.assertIsNone(out["start"])

    def test_protocol_repo_switch_detaches(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const old = t.WS.all.slice(), oldX = t.xt().slice(), oldRO = t.RO.all.slice();
          oldX[0].el._size = [100, 30]; oldRO[0].trigger();      // a fit pending when the repo changes
          await t.go("#/terminal/labhand");
          await t.timers.fire();
          old[2].fire("message", {data: new Uint8Array([65]).buffer});   // a late frame on a closed socket
          return {closed: old.every((w) => w.readyState === 3 && w.closedByClient), disposed: oldX.every((x) => x.disposed),
                  ro: oldRO.every((o) => o.off), newWs: t.WS.all.slice(4).map((w) => w.url.match(/repo=([^&]+)&pane=(\\d)/).slice(1).join(":")),
                  oldSent: old[0].sent.length, live: t.liveX().length, late: oldX[2].text(),
                  stops: t.ts.log.filter((l) => l.path === "/api/term/stop").length};
        """)
        self.assertTrue(out["closed"])
        self.assertTrue(out["disposed"])
        self.assertTrue(out["ro"])
        self.assertEqual(out["newWs"], ["labhand:0", "labhand:1", "labhand:2", "labhand:3"])
        self.assertEqual(out["oldSent"], 1)                     # the pending fit never fired on the old socket
        self.assertEqual(out["live"], 4)
        self.assertEqual(out["late"], "")
        self.assertEqual(out["stops"], 0)                       # processes keep running on the server

    def test_protocol_switch_while_starting(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          t.ts.hold = true;                                       // start answers wait
          await t.go("#/terminal/mast");
          const held = t.ts.waiters.length;
          await t.go("#/terminal/labhand");
          t.ts.release();
          await t.settle();
          t.ts.release();
          await t.settle();
          return {held, ws: t.WS.all.map((w) => w.url.match(/repo=([^&]+)/)[1])};
        """)
        self.assertEqual(out["held"], 4)
        self.assertEqual(out["ws"], ["labhand"] * 4)             # no socket for the repo that was left

    def test_protocol_switch_while_reading_panes(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          t.ts.holdPanes = true;                                  // GET /api/term/panes answers wait
          await t.go("#/terminal/mast");
          await t.go("#/terminal/labhand");
          t.ts.release();
          await t.settle();
          return {starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.repo),
                  xterms: t.xt().length, live: t.liveX().length, cards: t.cards().length};
        """)
        self.assertEqual(out["starts"], ["labhand"] * 4)        # the repo that was left gets nothing started
        self.assertEqual((out["xterms"], out["live"], out["cards"]), (4, 4, 4))

    def test_protocol_403_refetches_token(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          await t.go("#/terminal");                               // token fetched (the locked probe)
          t.ts.token = H.TOKEN2;                                  // ... a new server start in between
          await t.go("#/terminal/mast");
          const n = t.ts.log.filter((l) => l.path === "/api/term/token").length;
          const starts = t.ts.log.filter((l) => l.path === "/api/term/start" && l.token === H.TOKEN2).length;
          return {n, ws: t.WS.all.length, starts, url: t.WS.all[0] && t.WS.all[0].url.includes("token")};
        """)
        self.assertEqual((out["n"], out["ws"], out["starts"], out["url"]), (2, 4, 4, False))
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          t.ts.token = H.TOKEN2;                                  // the server restarted: the old token is refused
          await t.openAll();
          t.btn(t.cards()[0], "Stop").click(); await t.settle();
          const tokens = t.ts.log.filter((l) => l.path === "/api/term/token").length;
          const stop = t.ts.log.filter((l) => l.path === "/api/term/stop").map((l) => l.token);
          return {tokens, stop, state: txt(t.cards()[0].byClass("tst")[0])};
        """)
        self.assertEqual(out["tokens"], 2)
        self.assertEqual(out["stop"], ["ab" * 32, "cd" * 32])
        self.assertEqual(out["state"], "stopped")


# ---------------------------------------------------------------------------------------------- reconnect
@unittest.skipIf(NODE is None, "node not installed")
class Reconnect(unittest.TestCase):
    def test_reconnect_backoff_after_drop(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const x = t.xt()[0];
          t.WS.all[0].bin("before");
          t.ts.down = true;
          t.WS.all[0].drop();                                     // board server restart
          const msg = txt(t.cards()[0].byClass("tmsg")[0]);
          const d = [];
          for (let i = 0; i < 4; i++) { d.push(Math.max(...t.timers.delays().filter((v) => v !== 2500))); await t.timers.fire(); }
          t.ts.down = false;
          for (const k of Object.keys(t.ts.panes.mast)) t.ts.panes.mast[k].state = "stopped";   // the new server lost it
          t.ts.panes.mast[0].state = "stopped";
          await t.timers.fire();
          const ws = t.WS.all.filter((w) => w.url.includes("pane=0"));
          ws[ws.length - 1].open();
          ws[ws.length - 1].bin("replayed");
          return {msg, d, n: ws.length, text: x.text(), restarted: t.ts.panes.mast[0].state,
                  cleared: txt(t.cards()[0].byClass("tmsg")[0]), others: t.WS.all.filter((w) => !w.url.includes("pane=0")).length};
        """)
        self.assertEqual(out["msg"], "Connection lost; reconnecting in 1 s.")
        self.assertEqual(out["d"], [500, 1000, 2000, 4000])
        self.assertEqual(out["n"], 2)
        self.assertEqual(out["text"], "replayed")                # reset on re-attach: the replay is not doubled
        self.assertEqual(out["restarted"], "running")
        self.assertEqual(out["cleared"], "")
        self.assertEqual(out["others"], 3)

    def test_reconnect_refused_handshake_refetches_token(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          t.ts.token = H.TOKEN2;
          t.WS.all[0].drop();                                     // the server went away
          await t.timers.fire();                                  // reconnect: panes (403 -> new token) and a socket
          const w2 = t.WS.all[4];
          const last = t.ts.log.filter((l) => l.path.startsWith("/api/term/panes")).pop();
          return {tok: !w2.url.includes("token") && last.token === H.TOKEN2,
                  tokens: t.ts.log.filter((l) => l.path === "/api/term/token").length};
        """)
        self.assertEqual(out, {"tok": True, "tokens": 2})
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          t.WS.all[0].drop();                                     // never opened: refused (e.g. a stale token)
          await t.timers.fire();
          return t.ts.log.filter((l) => l.path === "/api/term/token").length;
        """)
        self.assertEqual(out, 2)

    def test_reconnect_none_after_exit_or_leaving(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          t.WS.all[1].recv('{"type":"exit","code":null}');
          t.WS.all[1].drop();
          t.ts.panes.mast[1].state = "exited";
          await t.timers.fire();
          const afterExit = [t.WS.all.length, txt(t.cards()[1].byClass("tst")[0])];
          t.WS.all[2].drop();                                     // a drop, then the user leaves before the retry
          await t.go("#/");
          const left = t.timers.delays().filter((v) => v !== 2500 && v !== 0);
          await t.timers.fire(); await t.timers.fire();
          return {afterExit, left, after: t.WS.all.length, pending: t.timers.delays().filter((v) => v !== 2500)};
        """)
        self.assertEqual(out["afterExit"], [4, "exited"])
        self.assertEqual(out["left"], [])                       # leaving clears the pane's retry timer
        self.assertEqual(out["after"], 4)
        self.assertEqual(out["pending"], [])


# ---------------------------------------------------------------------------------------------- fallback
@unittest.skipIf(NODE is None, "node not installed")
class Fallback(unittest.TestCase):
    def test_fallback_without_xterm(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", xterm: false});
          const c = t.cards();
          const r = {msgs: c.map((x) => txt(x.byClass("tnone")[0])), states: c.map((x) => txt(x.byClass("tst")[0])),
                     ws: t.WS.all.length, assets: t.assets};
          t.btn(c[0], "Stop").click(); await t.settle();
          r.stopped = txt(c[0].byClass("tst")[0]);
          await t.go("#/");
          r.home = [t.page().className, t.page().byClass("repo").length];
          return r;
        """)
        self.assertEqual(out["msgs"], [
            "Terminal renderer not installed: xterm.js is missing under /web/vendor/xterm/. "
            "The pane still runs on the server; Start / Stop work."] * 4)
        self.assertEqual(out["states"], ["running"] * 4)
        self.assertEqual(out["ws"], 0)
        self.assertEqual(out["assets"], ["/web/vendor/xterm/xterm.css", "/web/vendor/xterm/xterm.js"])
        self.assertEqual(out["stopped"], "stopped")
        self.assertEqual(out["home"], ["dash", 7])

    def test_fallback_term_module_missing(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", noTerm: true});
          const msg = txt(t.page());
          await t.go("#/r/ccbridge");
          return [msg, t.page().className, t.$("nav").childNodes.map(txt)[0]];
        """)
        self.assertEqual(out, ["The terminal view could not be loaded (/web/term.js).", "page", "Runs63"])

    def test_fallback_adapter_documented_api(self):
        out = run_node("""
          const calls = [];
          class Terminal { constructor(o) { calls.push(["new", Object.keys(o).sort()]); this.cols = 80; this.rows = 24; this.options = {}; }
            loadAddon(a) { calls.push(["loadAddon", a.constructor.name]); } open(e) { calls.push(["open", e.id]); }
            onData(fn) { return {dispose() { calls.push(["dispose data"]); }}; } write() {} reset() {} focus() {}
            dispose() { calls.push(["dispose"]); } }
          class FitAddon { fit() { calls.push(["fit"]); } }
          const none = [T.makeAdapter({}), T.makeAdapter({Terminal}), T.makeAdapter({FitAddon: {FitAddon}})];
          const a = T.makeAdapter({Terminal, FitAddon: {FitAddon}});
          const x = a.create({id: "e"}, {background: "#000"}, "Menlo");
          const off = x.onData(() => {}); const sz = x.fit(); off(); x.setTheme({background: "#fff"}); x.dispose();
          return {none, calls, sz};
        """)
        self.assertEqual(out["none"], [None, None, None])
        self.assertEqual(out["calls"], [["new", ["cursorBlink", "fontFamily", "fontSize", "scrollback", "theme"]],
                                        ["loadAddon", "FitAddon"], ["open", "e"], ["fit"], ["dispose data"], ["dispose"]])
        self.assertEqual(out["sz"], {"cols": 80, "rows": 24})


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------------- login / locked (R1 F1)
@unittest.skipIf(NODE is None, "node not installed")
class LoginLocked(unittest.TestCase):
    def test_login_from_fragment_secret_leaves_url_and_history(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast?k=" + H.SECRET, locked: true});
          await t.settle();
          const urls = t.win.history.entries.map((e) => e.url).concat(t.win.pushes, t.win.replaces.slice(1));
          return {logins: t.ts.logins, hash: t.win.location.hash, leak: urls.some((u) => String(u).includes(H.SECRET)),
                  first: t.win.replaces[0], entries: t.win.history.entries.length,
                  cards: t.cards().length, ws: t.WS.all.map((w) => w.url),
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").length,
                  order: t.ts.log.map((l) => l.path).filter((p) => p !== "/api/term/repos").slice(0, 2)};
        """)
        self.assertEqual(out["logins"], ["5e" * 32])
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertFalse(out["leak"])
        self.assertEqual(out["first"], "#/terminal/mast")       # the very first history write is already clean
        self.assertEqual(out["entries"], 1)                      # replaced, not pushed: no entry keeps the secret
        self.assertEqual(out["order"], ["/api/term/login", "/api/term/token"])   # the cookie before the token
        self.assertEqual((out["cards"], out["starts"]), (4, 4))
        self.assertEqual(out["ws"], ["ws://127.0.0.1:8765/api/term/ws?repo=mast&pane=%d" % i for i in range(4)])

    def test_login_pasted_into_open_tab_unlocks(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", locked: true});
          const before = {cards: t.cards().length, text: txt(t.page().byClass("tmain")[0])};
          await t.go("#/terminal/mast?k=" + H.SECRET);
          await t.settle();
          return {before, hash: t.win.location.hash, cards: t.cards().length, logins: t.ts.logins,
                  locked: t.page().byClass("tlocked").length, ws: t.WS.all.length};
        """)
        self.assertEqual(out["before"]["cards"], 0)
        self.assertIn("ccbridge term open", out["before"]["text"])
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertEqual((out["cards"], out["locked"], out["ws"]), (4, 0, 4))
        self.assertEqual(out["logins"], ["5e" * 32])

    def test_locked_without_cookie_shows_command_not_panes(self):
        out = run_node("""
          const copied = [];
          const t = await H.boot({hash: "#/terminal/mast", locked: true});
          const box = t.page().byClass("tlocked")[0];
          const code = box.byClass("tcmd")[0];
          return {text: txt(box), code: txt(code), cards: t.cards().length, ws: t.WS.all.length,
                  posts: t.ts.log.filter((l) => l.method === "POST").length, repos: t.page().byClass("trepo").length};
        """)
        self.assertEqual(out["code"], "ccbridge term open")
        self.assertIn("locked", out["text"])
        self.assertEqual((out["cards"], out["ws"], out["posts"]), (0, 0, 0))
        self.assertEqual(out["repos"], 3)                        # the repo list stays (public, read-only)

    def test_locked_shown_at_once_without_a_repo(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal", locked: true});
          return {locked: t.page().byClass("tlocked").length};
        """)
        self.assertEqual(out["locked"], 1)

    def test_login_wrong_secret_stays_locked(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast?k=" + "0".repeat(64), locked: true});
          await t.settle();
          return {hash: t.win.location.hash, text: txt(t.page().byClass("tlocked")[0]), cards: t.cards().length,
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").length};
        """)
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertIn("refused", out["text"])
        self.assertIn("ccbridge term open", out["text"])
        self.assertEqual((out["cards"], out["starts"]), (0, 0))

    def test_locked_when_cookie_stops_working(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          t.ts.cookie = false;                                    // `ccbridge term open --rotate`, or expired
          t.btn(t.cards()[0], "Stop").click(); await t.settle();
          return {locked: t.page().byClass("tlocked").length, cards: t.cards().length,
                  live: t.WS.live().length};
        """)
        self.assertEqual((out["locked"], out["cards"], out["live"]), (1, 0, 0))

    def test_login_secret_kept_until_terminal_loads(self):
        out = run_node("""
          const t = await H.boot({hash: "#/?k=" + H.SECRET, locked: true});
          const hash = t.win.location.hash;
          const early = t.ts.logins.length;
          await t.go("#/terminal/mast");
          return {hash, early, logins: t.ts.logins, cards: t.cards().length};
        """)
        self.assertEqual(out["hash"], "#/")
        self.assertEqual(out["early"], 0)
        self.assertEqual(out["logins"], ["5e" * 32])
        self.assertEqual(out["cards"], 4)

    def test_login_take_secret_logic(self):
        out = run_node("""
          const f = B.takeSecret;
          return [f("#/terminal?k=abc"), f("#/terminal/mast?x=1&k=abc&k=zz"), f("#/terminal/mast"), f("#run=a&k=1"),
                  f("#/terminal?k")];
        """)
        self.assertEqual(out, [{"secret": "abc", "hash": "#/terminal"},
                               {"secret": "abc", "hash": "#/terminal/mast?x=1"}, None, None,
                               {"secret": "", "hash": "#/terminal"}])

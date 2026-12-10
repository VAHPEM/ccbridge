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

from test_web_board import BOARD_JS, NODE, TERM_JS, WEB, board_src, code_only, read, term_src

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
        js = code_only(term_src())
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
        js = code_only(board_src())
        m = re.search(r"const ASSETS = (\[[^\]]*\]);", js)
        self.assertEqual(json.loads(m.group(1)), ["/web/term.js", "/web/vendor/xterm/xterm.js",
                                                  "/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css"])
        self.assertIn('if (!ASSETS.includes(url)) return Promise.reject(new Error("refused asset"));', js)
        for name in TERM_JS:
            self.assertRegex(name, r"^[a-z0-9_-]+\.(html|js|css|svg)$")   # servable under /web/<name>
        self.assertEqual(sorted(re.findall(r"\s(?:src|href)\s*=\s*\"([^\"]*)\"", read("index.html"))),
                         sorted(["/web/board.css", "/web/logs.css", "/web/logs.js"] + ["/web/" + n for n in BOARD_JS]))   # term.js only on demand

    def test_theme_term_css_uses_board_variables(self):
        css = read("board.css")
        part = css[css.index("/* Terminal tab"):]
        rules = re.sub(r"#f78166", "", part)        # the board's own accent underline, as in .nav a.on / .side a.on
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", rules), "terminal styles: board variables only")
        self.assertIn("var(--bg)", part)
        self.assertIn("var(--bd)", part)
        self.assertRegex(part, r"@media \(max-width: 900px\)\{\.term\{grid-template-columns:minmax\(0,1fr\)")
        self.assertIn(".tgrid,.tgrid.n3,.tgrid.n4{grid-template-columns:minmax(0,1fr);grid-template-rows:none", part)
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
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          return t.xt().map((x) => [x.o.theme.background, x.o.theme.foreground, x.o.theme.red, x.o.fontFamily]);
        """)
        self.assertEqual(len(out), 2)                         # the Terminal and Claude Code 1
        self.assertEqual(out[0], ["#0d1117", "#e6edf3", "#f85149", "ui-monospace, Menlo, monospace"])

    @unittest.skipIf(NODE is None, "node not installed")
    def test_fallback_node_check_syntax(self):
        for name in TERM_JS:
            p = subprocess.run([NODE, "--check", os.path.join(WEB, name)], capture_output=True, text=True)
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
        self.assertEqual(out["home"], [["Repositories7", "#/", "on"], ["Terminal", "#/terminal", ""], ["Log", "#/logs", ""]])
        self.assertEqual(out["termBefore"], [])                       # nothing terminal runs on the board routes
        self.assertEqual(out["term"], [["Repositories7", "#/", ""], ["Terminal", "#/terminal", "on"], ["Log", "#/logs", ""]])  # no count
        self.assertEqual(out["picked"][1], ["Terminal", "#/terminal/mast", "on"])   # the tab keeps the last repo
        self.assertEqual(out["repo"], ["Repositories", "Terminal", "Log"])              # repo pages keep the global row (FP)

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
          const title = () => { const h = t.page().byClass("ttitle")[0]; return h ? txt(h.findAll((e) => e.tagName === "H1")[0]) + txt(h.byClass("pill")[0]) : null; };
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
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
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
        self.assertEqual(out["live"], 2)
        h = out["home"]
        self.assertEqual((h["cls"], h["term"], h["repos"], h["live"], h["ro"], h["disposed"]), ("dash", 0, 7, 0, True, True))
        self.assertEqual(h["filter"], "filter")
        self.assertEqual(h["after"], [])
        self.assertEqual(h["ws"], 2)
        self.assertEqual(h["repoPage"], "page")
        self.assertEqual(h["again"], [2, 4])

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
        # nothing started without a repo (the list's markers are only read); the token is asked once (a 401 would show
        # the locked note at once)
        self.assertEqual(out["calls"][:2], ["/api/term/repos", "/api/term/token"])
        self.assertEqual(set(out["calls"][2:]), {"/api/term/panes?markers=1", "/api/term/restore"})   # + the restore banner's read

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

    def test_sidebar_new_repo_first_newest_first(self):
        out = run_node("""
          const repos = [{key: "board1", name: "board1", path: "/b/1"},
                         {key: "old", name: "old", path: "/t/old", created_ts: 100},
                         {key: "board2", name: "board2", path: "/b/2"},
                         {key: "newer", name: "newer", path: "/t/newer", created_ts: 200}];
          const t = await H.boot({hash: "#/terminal", repos, newRepo: {key: "fresh", name: "new-repository", path: "/t/new-repository"}});
          const names = () => t.page().byClass("trepo").map((a) => txt(a.byClass("tn")[0]));
          const first = names();
          t.page().byClass("tnew")[0].click(); await t.settle();          // made by this page, no created_ts from the server
          return {first, after: names(),
                  pure: T.orderRepos(T.normalizeRepos({repos: [{key: "a", name: "a"}, {key: "b", name: "b", created_ts: 5}]}), {}).map((r) => r.key)};
        """)
        self.assertEqual(out["first"], ["newer", "old", "board1", "board2"])
        self.assertEqual(out["after"], ["new-repository", "newer", "old", "board1", "board2"])
        self.assertEqual(out["pure"], ["b", "a"])

    def test_sidebar_rename_status_on_repo(self):
        out = run_node("""
          const evil = "<b>x</b>";
          const repos = [{key: "ok1", name: "renamed", path: "/t/renamed", created_ts: 3,
                          rename: {state: "renamed", reason: "", old_path: "/t/new-repository"}},
                         {key: "bad1", name: "foo", path: "/t/foo", rename: {state: "failed", reason: "rename refused: " + evil}},
                         {key: "par1", name: "bar", path: "/t/bar", rename: {state: "partial", reason: "undo failed: x"}},
                         {key: "run1", name: "baz", path: "/t/baz", rename: {state: "renaming"}},
                         {key: "odd1", name: "qux", path: "/t/qux", rename: {state: "<script>"}}];
          const t = await H.boot({hash: "#/terminal", repos});
          const tags = new Set(t.page().findAll(() => true).map((e) => e.tagName));
          return {rows: t.page().byClass("trepo").map((a) => a.byClass("trst").map((e) => [txt(e), e.className])), bold: tags.has("B")};
        """)
        self.assertEqual(out["rows"], [          # a successful rename: no note (tests/test_term_rename_note.py)
            [],
            [["rename failed", "trst bad"]],
            [["rename partly rolled back", "trst bad"]],
            [["renaming…", "trst"]],
            []])
        self.assertFalse(out["bold"])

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
          const t = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [{state: "running", exit_code: null},
            {state: "exited", exit_code: 3}, {state: "stopped", exit_code: null}, {state: "running", exit_code: null}]}});
          const c = t.cards();
          return {titles: c.map((x) => txt(x.byClass("tt")[0])),
                  buttons: c.map((x) => x.findAll((e) => e.tagName === "BUTTON").map(txt)),
                  selects: c.map((x) => x.findAll((e) => e.tagName === "SELECT").length),
                  states: c.map((x) => [x.byClass("tdot")[0].className, txt(x.byClass("tst")[0])]),
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body)};
        """)
        self.assertEqual(out["titles"], ["Terminal", "Claude Code 1", "Claude Code 2", "Claude Code 3"])
        self.assertEqual(out["buttons"][0], ["Start", "Stop", "Maximize", "×"])
        self.assertEqual(out["buttons"][1], ["Copy /compact", "Start", "Stop", "New conversation", "Maximize"])
        self.assertEqual(out["selects"], [0, 2, 2, 2])
        # panes 0 and 1 run (1 was restarted); 2 (stopped) and 3 (running) were left as they were
        self.assertEqual([s[1] for s in out["states"]], ["running", "running", "stopped", "running"])
        self.assertEqual(out["starts"], [{"repo": "mast", "pane": 1, "fresh": False}])

    def test_pane_stop_start(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const c = t.cards()[1];
          const ws0 = t.WS.all[1];
          t.btn(c, "Stop").click(); await t.settle();
          const stopped = [txt(c.byClass("tst")[0]), ws0.readyState, t.ts.panes.mast[1].state, t.WS.all.length];
          await t.timers.fire();                      // no reconnect after a stop
          const after = t.WS.all.length;
          t.btn(c, "Start").click(); await t.settle();
          return {stopped, after, started: [txt(c.byClass("tst")[0]), t.WS.all.length, t.WS.all[2].url.includes("pane=1")],
                  last: t.ts.log.filter((l) => l.method === "POST").slice(-2).map((l) => [l.path, l.body])};
        """)
        self.assertEqual(out["stopped"], ["stopped", 3, "stopped", 2])
        self.assertEqual(out["after"], 2)
        self.assertEqual(out["started"], ["running", 3, True])
        self.assertEqual(out["last"], [["/api/term/stop", {"repo": "mast", "pane": 1}],
                                       ["/api/term/start", {"repo": "mast", "pane": 1, "fresh": False}]])

    def test_pane_new_conversation(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const x1 = t.xt()[1];
          x1.out.push("old screen");
          t.btn(t.cards()[1], "New conversation").click(); await t.settle();
          const asked = txt(t.dialog().findAll((e) => e.tagName === "P")[0]);
          await t.answerDialog(false);                           // Cancel: nothing happens
          const declined = [t.dialog(), t.ts.log.filter((l) => l.path === "/api/term/stop").length];
          t.btn(t.cards()[1], "New conversation").click(); await t.settle();
          await t.answerDialog(true);
          const posts = t.ts.log.filter((l) => l.method === "POST").slice(-2).map((l) => [l.path, l.body]);
          await t.openAll();
          t.btn(t.cards()[1], "Stop").click(); await t.settle();
          t.btn(t.cards()[1], "New conversation").click(); await t.settle();   // a stopped pane: no confirm
          return {asked, declined, posts, cleared: x1.text(), noAsk: t.dialog(), confirms: t.confirms,
                  fresh: t.ts.log.filter((l) => l.path === "/api/term/start").slice(-1)[0].body};
        """)
        self.assertEqual(out["asked"], "Stop Claude Code 1 and start a new conversation?")
        self.assertEqual(out["declined"], [None, 0])
        self.assertEqual(out["posts"], [["/api/term/stop", {"repo": "mast", "pane": 1}],
                                        ["/api/term/start", {"repo": "mast", "pane": 1, "fresh": True}]])
        self.assertEqual(out["cleared"], "")                    # the new socket resets the screen
        self.assertIsNone(out["noAsk"])
        self.assertEqual(out["confirms"], [])                   # never window.confirm
        self.assertEqual(out["fresh"], {"repo": "mast", "pane": 1, "fresh": True})

    def test_pane_start_after_exit_opens_new_socket(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const w = t.WS.all[0];
          w.recv('{"type":"exit","code":1}');                    // the server keeps this socket open after the exit
          t.btn(t.cards()[0], "Start").click(); await t.settle();
          const w2 = t.WS.all[2];
          return [t.WS.all.length, w.readyState, w2 && w2.url.includes("pane=0"), txt(t.cards()[0].byClass("tst")[0])];
        """)
        self.assertEqual(out, [3, 3, True, "running"])

    def test_pane_start_failure_shows_message(self):
        out = run_node("""
          const t = await H.boot({hash: "#/"});
          t.ts.fail["/api/term/start"] = "spawn failed";
          await t.go("#/terminal/mast");
          const c = t.cards()[0];
          return [txt(c.byClass("tmsg")[0]), c.byClass("tmsg")[0].className, txt(c.byClass("tst")[0]), t.WS.all.length,
                  t.btn(c, "Start").getAttribute("disabled")];
        """)
        # the failed start leaves it stopped: one read-only socket for its last screen (stopped_view), nothing more
        self.assertEqual(out, ["Start failed: spawn failed", "tmsg", "stopped", 1, None])


# ---------------------------------------------------------------------------------------------- split layout (FY)
@unittest.skipIf(NODE is None, "node not installed")
class SplitLayout(unittest.TestCase):
    def test_split_layout_two_panes_no_tab_strip(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          const g = t.page().byClass("tgrid")[0];
          const title = t.page().byClass("ttitle")[0];
          return {layout: t.layout(), kids: g.childNodes.map((e) => e.getAttribute("data-k")),
                  split: t.split().map((x) => [x.k, x.title, x.cls, !!x.close]),
                  plus: [txt(t.plus()), t.plus().getAttribute("aria-label"), t.plus().getAttribute("disabled"), t.plus().parentNode.parentNode === title],
                  strip: [t.page().byClass("ttabs").length, t.page().byClass("ttabw").length, t.page().byClass("tcol").length,
                          t.page().findAll((e) => e.getAttribute && e.getAttribute("role") === "tablist").length]};
        """)
        self.assertEqual(out["layout"], "tgrid n2")
        self.assertEqual(out["kids"], ["pane0", "pane1"])                   # Terminal | Claude Code 1 side by side
        self.assertEqual(out["split"], [["pane0", "Terminal", "tcard tterm", True], ["pane1", "Claude Code 1", "tcard", False]])
        self.assertEqual(out["plus"], ["+", "new pane", None, True])
        self.assertEqual(out["strip"], [0, 0, 0, 0])                        # no tab strip any more

    def test_split_layout_plus_grows_to_four_then_disabled(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.add(); await t.settle();
          const three = {layout: t.layout(), split: t.split().map((x) => [x.k, x.cls, !!x.close]),
                         start: t.ts.log.filter((l) => l.path === "/api/term/start").slice(-1)[0].body,
                         ws: t.WS.all.slice(-1)[0].url.slice(-6), focused: t.xt()[2].focused, plus: t.plus().getAttribute("disabled")};
          t.add(); t.add(); await t.settle();          // a double click: one more pane, then the cap
          const four = {layout: t.layout(), split: t.split().map((x) => [x.k, !!x.close]), plus: t.plus().getAttribute("disabled")};
          t.add(); await t.settle();
          return {three, four, after: t.split().length, xterms: t.xt().length,
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.pane)};
        """)
        self.assertEqual(out["three"]["layout"], "tgrid n3")              # Terminal left, Claude 1 / 2 stacked right
        self.assertEqual(out["three"]["split"], [["pane0", "tcard tterm", True], ["pane1", "tcard", False], ["pane2", "tcard", True]])
        self.assertEqual(out["three"]["start"], {"repo": "mast", "pane": 2, "fresh": False})
        self.assertEqual(out["three"]["ws"], "pane=2")
        self.assertTrue(out["three"]["focused"])
        self.assertIsNone(out["three"]["plus"])
        self.assertEqual(out["four"]["layout"], "tgrid n4")               # 2x2
        self.assertEqual(out["four"]["split"], [["pane0", True], ["pane1", False], ["pane2", True], ["pane3", True]])
        self.assertEqual(out["four"]["plus"], "")                         # at most 4 panes (Terminal + 3 Claude)
        self.assertEqual((out["after"], out["xterms"]), (4, 4))
        self.assertEqual(out["starts"], [1, 2, 3])

    def test_split_layout_close_shrinks_and_refills(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.add(); t.add(); await t.settle();          // panes 2, 3: 2x2
          await t.openAll();
          t.split()[2].close.click(); await t.settle();
          const asked = txt(t.dialog().findAll((e) => e.tagName === "P")[0]);
          await t.answerDialog(false);
          const kept = [t.layout(), t.split().length, t.ts.log.filter((l) => l.path === "/api/term/close").length];
          t.split()[2].close.click(); await t.settle();
          await t.answerDialog(true);
          const closed = {layout: t.layout(), cards: t.split().map((x) => x.k), close: t.ts.log.filter((l) => l.path === "/api/term/close").map((l) => l.body),
                          ws2: t.WS.all.filter((w) => w.url.endsWith("pane=2")).map((w) => w.readyState), disposed: t.xt()[2].disposed,
                          plus: t.plus().getAttribute("disabled")};
          t.split()[2].close.click(); await t.settle();                  // now pane 3
          await t.answerDialog(true);
          const two = [t.layout(), t.split().map((x) => x.k)];
          t.add(); await t.settle();
          return {asked, kept, closed, two, refill: [t.layout(), t.split().map((x) => x.k)], confirms: t.confirms};
        """)
        self.assertEqual(out["asked"], "Close Claude Code 2? Its session is stopped and the layout shrinks.")
        self.assertEqual(out["kept"], ["tgrid n4", 4, 0])
        self.assertEqual(out["closed"]["layout"], "tgrid n3")
        self.assertEqual(out["closed"]["cards"], ["pane0", "pane1", "pane3"])
        self.assertEqual(out["closed"]["close"], [{"repo": "mast", "pane": 2}])
        self.assertEqual(out["closed"]["ws2"], [3])
        self.assertTrue(out["closed"]["disposed"])
        self.assertIsNone(out["closed"]["plus"])
        self.assertEqual(out["two"], ["tgrid n2", ["pane0", "pane1"]])
        self.assertEqual(out["refill"], ["tgrid n3", ["pane0", "pane1", "pane2"]])
        self.assertEqual(out["confirms"], [])                              # never window.confirm

    def test_split_layout_close_failure_and_repo_switch(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.add(); await t.settle();
          await t.openAll();
          t.ts.fail["/api/term/close"] = "busy";
          t.split()[2].close.click(); await t.settle();
          await t.answerDialog(true);
          const failed = [t.layout(), txt(t.split()[2].c.byClass("tmsg")[0]), t.WS.all.slice(-1)[0].url.slice(-6), t.WS.all.slice(-1)[0].readyState];
          delete t.ts.fail["/api/term/close"];
          t.split()[2].close.click(); await t.settle();
          await t.go("#/terminal/labhand");                          // switching repos answers the confirm with no
          return {failed, gone: [t.dialog(), t.ts.log.filter((l) => l.path === "/api/term/close").length], layout: t.layout()};
        """)
        self.assertEqual(out["failed"], ["tgrid n3", "Close failed: busy", "pane=2", 0])   # back on its (new) socket
        self.assertEqual(out["gone"], [None, 1])
        self.assertEqual(out["layout"], "tgrid n2")

    def test_split_layout_old_panes_beyond_three_hidden(self):
        out = run_node("""
          const p = (s, c) => ({state: s, exit_code: c === undefined ? null : c});
          const t = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), null, p("exited", 2), p("running"), p("stopped"), p("exited", 1)]}});
          const first = {layout: t.layout(), cards: t.split().map((x) => x.k), plus: t.plus().getAttribute("disabled"),
                         ws: t.WS.all.map((w) => w.url.slice(-6)), starts: t.ts.log.filter((l) => l.path === "/api/term/start").length};
          t.add(); await t.settle();
          return {first, after: [t.layout(), t.split().map((x) => x.k), t.plus().getAttribute("disabled")],
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.pane),
                  ws: t.WS.all.map((w) => w.url.slice(-6))};
        """)
        self.assertEqual(out["first"]["layout"], "tgrid n3")
        self.assertEqual(out["first"]["cards"], ["pane0", "pane1", "pane3"])    # panes 4-6 not shown
        self.assertIsNone(out["first"]["plus"])
        # exited pane 3 not restarted, only its last screen read (stopped_view); 4 not attached
        self.assertEqual(out["first"]["ws"], ["pane=3", "pane=0", "pane=1"])
        self.assertEqual(out["first"]["starts"], 0)
        self.assertEqual(out["after"], ["tgrid n4", ["pane0", "pane1", "pane2", "pane3"], ""])
        self.assertEqual(out["starts"], [2])                                    # never 4, 5 or 6
        self.assertNotIn("pane=4", out["ws"])

    def test_split_layout_hidden_running_panes_stopped_with_notice(self):
        """Review R3 F8: running panes above 3 get no card, are stopped on load and a one-line notice says so."""
        out = run_node("""
          const p = (s) => ({state: s, exit_code: null});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), null, null, p("running"), p("stopped"), p("running")]}});
          await t.settle();
          const line = t.page().byClass("thidden")[0];
          return {cards: t.split().map((x) => x.k), line: txt(line),
                  stops: t.ts.log.filter((l) => l.path === "/api/term/stop").map((l) => l.body.pane),
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.pane),
                  state: [4, 5, 6].map((n) => t.ts.panes.mast[n].state)};
        """)
        self.assertEqual(out["cards"], ["pane0", "pane1"])
        self.assertEqual(out["stops"], [4, 6])                                  # only the running ones
        self.assertEqual(out["state"], ["stopped", "stopped", "stopped"])
        self.assertEqual(out["line"], "2 hidden panes were running (Claude Code 4, 6): stopped")
        self.assertFalse(any(n > 3 for n in out["starts"]))

    def test_split_layout_hidden_pane_stop_failure_offers_stop(self):
        out = run_node("""
          const p = (s) => ({state: s, exit_code: null});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p("running"), p("running"), null, null, p("running")]}});
          t.ts.fail["/api/term/stop"] = "boom";
          t.ts.panes.mast[4].state = "running";                 // stopped by the first visit: running again
          await t.go("#/terminal/ccbridge"); await t.go("#/terminal/mast"); await t.settle();
          const line = () => t.page().byClass("thidden")[0];
          const first = txt(line());
          delete t.ts.fail["/api/term/stop"];
          line().findAll((e) => e.tagName === "BUTTON")[0].click(); await t.settle();
          return {first, after: txt(line()), state: t.ts.panes.mast[4].state};
        """)
        self.assertEqual(out["first"], "1 hidden pane running: stop failed Stop")
        self.assertEqual(out["after"], "1 hidden pane was running (Claude Code 4): stopped")
        self.assertEqual(out["state"], "stopped")

    def test_split_layout_none_hidden_no_notice(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.settle();
          return {n: t.page().byClass("thidden").length, stops: t.ts.log.filter((l) => l.path === "/api/term/stop").length};
        """)
        self.assertEqual(out, {"n": 0, "stops": 0})

    def test_split_layout_maximize_per_pane(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.add(); await t.settle();
          const c = () => t.split().map((x) => x.c);
          t.btn(c()[2], "Maximize").click();
          const big = [t.layout(), t.split().map((x) => x.cls), txt(t.btn(c()[2], "Restore")), t.btn(c()[2], "Restore").getAttribute("aria-label"),
                       t.xt()[2].focused];
          t.btn(c()[2], "Restore").click();
          const back = t.layout();
          t.btn(c()[0], "Maximize").click();
          const term = [t.layout(), t.split()[0].cls, t.xt()[0].focused];
          t.btn(c()[0], "Restore").click();
          t.btn(c()[2], "Maximize").click();
          t.split()[2].close.click(); await t.settle();
          await t.answerDialog(true);                                       // closing the maximized pane restores the grid
          const closed = [t.layout(), t.split().map((x) => x.cls)];
          t.btn(c()[1], "Maximize").click();
          t.add(); await t.settle();                               // "+" shows the new pane: maximize ends
          return {big, back, term, closed, plus: [t.layout(), t.split().map((x) => x.cls)]};
        """)
        self.assertEqual(out["big"], ["tgrid n3 max", ["tcard tterm", "tcard", "tcard tmax"], "Restore", "restore Claude Code 2", True])
        self.assertEqual(out["back"], "tgrid n3")
        self.assertEqual(out["term"], ["tgrid n3 max", "tcard tterm tmax", True])
        self.assertEqual(out["closed"], ["tgrid n2", ["tcard tterm", "tcard"]])
        self.assertEqual(out["plus"], ["tgrid n3", ["tcard tterm", "tcard", "tcard"]])

    def test_split_layout_refits_every_terminal_on_change(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll(); await t.timers.fire();
          const fits = () => t.xt().map((x) => x.fits || 0);
          const grew = (a, b) => a.map((n, i) => b[i] > n);
          const f0 = fits();
          t.add(); await t.settle(); await t.openAll(); await t.timers.fire();
          const f1 = fits();
          t.btn(t.split()[1].c, "Maximize").click(); await t.timers.fire();
          const f2 = fits();
          t.btn(t.split()[1].c, "Restore").click(); await t.timers.fire();
          const f3 = fits();
          t.split()[2].close.click(); await t.settle(); await t.answerDialog(true); await t.timers.fire();
          const f4 = fits();
          return {plus: grew(f0, f1), max: grew(f1, f2), restore: grew(f2, f3), close: grew(f3, f4).slice(0, 2)};
        """)
        self.assertEqual(out["plus"], [True, True])
        self.assertEqual(out["max"], [True, True, True])
        self.assertEqual(out["restore"], [True, True, True])
        self.assertEqual(out["close"], [True, True])

    def test_split_layout_plus_waits_for_pane_list(self):
        """Review fix (kept from the tab era): "+" before GET /api/term/panes answered mounted the new pane twice and
        could hand out a number the server still knows (pane 2, exited)."""
        out = run_node("""
          const p = (s, c) => ({state: s, exit_code: c === undefined ? null : c});
          const t = await H.boot({shell: true, hash: "#/"});
          t.ts.panes.mast = [p("running"), p("running"), p("exited", 3)];
          t.ts.holdPanes = true;
          await t.go("#/terminal/mast");
          const held = [t.plus().getAttribute("disabled"), t.split().length];
          t.add(); await t.settle();
          const during = t.split().map((x) => x.k);
          t.ts.release(); await t.settle();
          const after = {cards: t.split().map((x) => x.k), plus: t.plus().getAttribute("disabled"), xterms: t.xt().length};
          t.add(); await t.settle();
          return {held, during, after, cards: t.split().map((x) => x.k), xterms: t.xt().length, live: t.liveX().length,
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.pane)};
        """)
        self.assertEqual(out["held"], ["", 1])
        self.assertEqual(out["during"], ["pane1"])              # the shell once the list says it runs
        self.assertEqual(out["after"], {"cards": ["pane0", "pane1", "pane2"], "plus": None, "xterms": 3})
        self.assertEqual(out["cards"], ["pane0", "pane1", "pane2", "pane3"])
        self.assertEqual((out["xterms"], out["live"]), (4, 4))
        self.assertEqual(out["starts"], [3])

    def test_split_layout_logic_and_css(self):
        out = run_node("""
          return {cls: [1, 2, 3, 4, 7].map(T.layoutClass), shown: T.MAX_SHOWN};
        """)
        self.assertEqual(out["cls"], ["n1", "n2", "n3", "n4", "n4"])
        self.assertEqual(out["shown"], 3)
        css = read("board.css")
        self.assertIn(".tgrid.n3 .tcard:first-child{grid-row:1 / span 2}", css)      # the first card spans the left column
        self.assertIn(".tgrid.max .tcard{display:none}.tgrid.max .tcard.tmax{display:flex", css)
        for gone in (".ttab", ".tcol"):
            self.assertNotIn(gone, css)
        self.assertNotIn("tablist", code_only(term_src()))


# ---------------------------------------------------------------------------------------------- Claude panes: new repo, model, ctx
@unittest.skipIf(NODE is None, "node not installed")
class ClaudePanes(unittest.TestCase):
    def test_autostart_first_claude_pane_only(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          const starts = t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.pane);
          const ex = await H.boot({shell: true, hash: "#/terminal/mast", panes: {mast: [{state: "exited", exit_code: 1}, {state: "running", exit_code: null},
            {state: "stopped", exit_code: null}]}});
          return {starts, ws: t.WS.all.map((w) => w.url.slice(-6)), cards: t.cards().length,
                  ex: ex.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.pane), exCards: ex.cards().length};
        """)
        self.assertEqual(out["starts"], [1])
        self.assertEqual(out["ws"], ["pane=0", "pane=1"])
        self.assertEqual(out["cards"], 2)
        self.assertEqual(out["ex"], [])                        # an exited shell is neither shown nor started; pane 2 stays stopped
        self.assertEqual(out["exCards"], 2)

    def test_new_repo_button_creates_and_opens(self):
        out = run_node("""
          const nr = {key: "n3wkey", name: "new-repository", path: "/Users/ve/new-repository"};
          const t = await H.boot({hash: "#/terminal", newRepo: nr});
          const hd = t.page().byClass("thd")[0];
          const b = hd.findAll((e) => e.tagName === "BUTTON")[0];
          const label = [txt(b), b.getAttribute("aria-label"), txt(hd.findAll((e) => e.tagName === "SPAN")[0])];
          b.click(); await t.settle();
          const post = t.ts.log.filter((l) => l.path === "/api/term/repos/new").map((l) => [l.method, l.body, l.token === H.TOKEN]);
          return {label, post, hash: t.win.location.hash, on: t.page().byClass("trepo").filter((a) => a.className.includes("on")).map(txt),
                  title: txt(t.page().byClass("ttitle")[0].findAll((e) => e.tagName === "H1")[0]),
                  starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => [l.body.repo, l.body.pane])};
        """)
        self.assertEqual(out["label"], ["+ New", "new repository", "Repositories"])
        self.assertEqual(out["post"], [["POST", {}, True]])
        self.assertEqual(out["hash"], "#/terminal/n3wkey")
        self.assertEqual(out["title"], "new-repository")
        self.assertEqual(out["starts"], [["n3wkey", 1]])
        self.assertEqual(len(out["on"]), 1)

    def test_new_repo_missing_backend_shows_error(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          const b = t.page().byClass("thd")[0].findAll((e) => e.tagName === "BUTTON")[0];
          b.click(); await t.settle();
          return {err: t.page().byClass("terr").map(txt), hash: t.win.location.hash, dis: b.getAttribute("disabled")};
        """)
        self.assertEqual(out["err"], ["New repository failed: termrepos missing"])
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertIsNone(out["dis"])

    def test_pane_model_selector_saves_and_never_types(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [{state: "running", exit_code: null},
            {state: "running", exit_code: null, model: "sonnet", effort: "high"}]}});
          await t.openAll();
          const c = t.cards()[1];
          const [sm, se] = c.findAll((e) => e.tagName === "SELECT");
          const opts = [sm.findAll((e) => e.tagName === "OPTION").map(txt), se.findAll((e) => e.tagName === "OPTION").map(txt)];
          const init = [sm.value, se.value];
          sm.value = "opus"; sm.dispatch("change"); await t.settle();
          const ws = t.WS.all[1];
          const no = async () => { t.btn(t.page(), "Cancel").click(); await t.settle(); };   // keep it for the next start
          await no();
          await t.timers.fire();
          const typed = ws.sent.filter((m) => m.type === "input").map((m) => m.data);
          const hint = c.byClass("thint")[0];
          const hintText = [txt(hint.byClass("tcmd")[0]), hint.className, txt(hint.findAll((e) => e.tagName === "SPAN")[0])];
          hint.findAll((e) => e.tagName === "BUTTON")[0].click(); await t.settle();
          const copiedBtn = txt(hint.findAll((e) => e.tagName === "BUTTON")[0]);
          se.value = "default"; se.dispatch("change"); await t.settle(); await no();
          const effHint = txt(c.byClass("thint")[0].byClass("tcmd")[0]);
          const title = sm.getAttribute("title");
          t.ts.fail["/api/term/prefs"] = "nope";
          sm.value = "haiku"; sm.dispatch("change"); await t.settle();
          return {opts, init, typed, hintText, copied: t.copied, copiedBtn, effHint, title, reverted: sm.value, failMsg: txt(c.byClass("tmsg")[0]),
                  saved: t.ts.log.filter((l) => l.path === "/api/term/prefs").map((l) => l.body), server: [t.ts.panes.mast[1].model, t.ts.panes.mast[1].effort]};
        """)
        self.assertEqual(out["opts"], [["default", "opus", "sonnet", "haiku", "fable"], ["default", "low", "medium", "high", "xhigh", "max"]])
        self.assertEqual(out["init"], ["sonnet", "high"])                   # remembered on the server
        self.assertEqual(out["typed"], [])                                  # never typed into the pane (R2 D01)
        self.assertEqual(out["hintText"], ["/model opus", "thint",
                                           "Model saved: applies at the next start. To switch now, type in the pane:"])
        self.assertEqual((out["copied"], out["copiedBtn"]), (["/model opus"], "Copied"))
        self.assertEqual(out["effHint"], "/effort default")
        self.assertEqual(out["title"], "model: applies at the next start")
        self.assertEqual(out["reverted"], "opus")
        self.assertEqual(out["failMsg"], "Could not save the model: nope")
        self.assertEqual(out["saved"][:2], [{"repo": "mast", "pane": 1, "model": "opus", "effort": "high"},
                                            {"repo": "mast", "pane": 1, "model": "opus", "effort": None}])
        self.assertEqual(out["server"], ["opus", None])

    def test_pane_model_stopped_pane_types_nothing(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.btn(t.cards()[1], "Stop").click(); await t.settle();
          const sm = t.cards()[1].findAll((e) => e.tagName === "SELECT")[0];
          sm.value = "haiku"; sm.dispatch("change"); await t.settle(); await t.timers.fire();
          const hint = t.cards()[1].byClass("thint")[0];
          return {sent: t.WS.all.map((w) => w.sent.filter((m) => m.type === "input").length), saved: t.ts.panes.mast[1].model,
                  hint: [txt(hint), hint.byClass("tcmd").length]};
        """)
        self.assertEqual(out["sent"], [0, 0])
        self.assertEqual(out["hint"], ["Model saved: applies at the next start.", 0])
        self.assertEqual(out["saved"], "haiku")

    def test_context_meter_card_thresholds_and_compact(self):
        out = run_node("""
          const p = (ctx, today) => ({state: "running", exit_code: null, context_tokens: ctx, tokens_today: today});
          const t = await H.boot({hash: "#/terminal/mast", panes: {mast: [p(), p(84123, 1500000), p(150000, 0), p(null, 0)]}});
          await t.openAll();
          const meter = (i) => t.cards()[i].byClass("tctx")[0];
          const tabs = [1, 2, 3].map((i) => [txt(meter(i)), meter(i).className]);
          const tip = meter(1).getAttribute("title");
          const he = t.cards()[1].byClass("tctx")[0];
          const head = [txt(he), he.className];
          t.btn(t.cards()[1], "Copy /compact").click(); await t.settle(); await t.timers.fire();
          const compact = [t.WS.all[1].sent.filter((m) => m.type === "input").map((m) => m.data), t.copied.slice(),
                           txt(t.cards()[1].byClass("thint")[0].byClass("tcmd")[0])];
          t.ts.panes.mast[1].context_tokens = 310000;
          await t.timers.fire();                                  // the poll: meters again
          return {tabs, tip, head, compact, polled: meter(1).className,
                  unit: [T.fmtTokens(999), T.fmtTokens(84499), T.fmtTokens(1250000)], lv: [T.ctxLevel(149999), T.ctxLevel(150000), T.ctxLevel(300000), T.ctxLevel(null)]};
        """)
        self.assertEqual(out["tabs"], [["ctx 84k", "tctx"], ["ctx 150k", "tctx amber"], ["", "tctx hidden"]])
        self.assertEqual(out["tip"], "/compact, or New conversation with a short handoff (today: 1.5M tokens)")
        self.assertEqual(out["head"], ["ctx 84k", "tctx"])
        self.assertEqual(out["compact"], [[], ["/compact"], "/compact"])     # copied and shown, never typed
        self.assertEqual(out["polled"], "tctx red")
        self.assertEqual(out["unit"], ["999", "84k", "1.3M"])
        self.assertEqual(out["lv"], ["", "amber", "red", ""])

    def test_context_meter_poll_stops_on_leave(self):
        out = run_node("""
          const t = await H.boot({hash: "#/terminal/mast"});
          await t.openAll();
          const before = t.timers.delays().filter((v) => v === T.POLL_MS || v === 15000).length;
          await t.go("#/");
          const n = t.ts.log.length;
          await t.timers.fire(); await t.timers.fire();
          return {before, after: t.timers.delays().filter((v) => v === 15000).length,
                  panes: t.ts.log.slice(n).filter((l) => l.path.startsWith("/api/term/panes")).length};
        """)
        self.assertEqual(out["before"], 1)
        self.assertEqual(out["after"], 0)
        self.assertEqual(out["panes"], 0)


# ---------------------------------------------------------------------------------------------- protocol client
@unittest.skipIf(NODE is None, "node not installed")
class Protocol(unittest.TestCase):
    def test_protocol_token_once_header_order(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.go("#/terminal/labhand");
          await t.go("#/terminal/mast");
          const log = t.ts.log;
          return {tokens: log.filter((l) => l.path === "/api/term/token").length,
                  first: log.filter((l) => l.path !== "/api/term/restore").slice(0, 4).map((l) => l.method + " " + l.path),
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
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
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
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const old = t.WS.all.slice(), oldX = t.xt().slice(), oldRO = t.RO.all.slice();
          oldX[0].el._size = [100, 30]; oldRO[0].trigger();      // a fit pending when the repo changes
          await t.go("#/terminal/labhand");
          await t.timers.fire();
          old[1].fire("message", {data: new Uint8Array([65]).buffer});   // a late frame on a closed socket
          return {closed: old.every((w) => w.readyState === 3 && w.closedByClient), disposed: oldX.every((x) => x.disposed),
                  ro: oldRO.every((o) => o.off), newWs: t.WS.all.slice(2).map((w) => w.url.match(/repo=([^&]+)&pane=(\\d)/).slice(1).join(":")),
                  oldSent: old[0].sent.length, live: t.liveX().length, late: oldX[1].text(),
                  stops: t.ts.log.filter((l) => l.path === "/api/term/stop").length};
        """)
        self.assertTrue(out["closed"])
        self.assertTrue(out["disposed"])
        self.assertTrue(out["ro"])
        self.assertEqual(out["newWs"], ["labhand:0", "labhand:1"])
        self.assertEqual(out["oldSent"], 1)                     # the pending fit never fired on the old socket
        self.assertEqual(out["live"], 2)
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
        self.assertEqual(out["held"], 1)
        self.assertEqual(out["ws"], ["labhand"])             # no socket for the repo that was left

    def test_protocol_switch_while_reading_panes(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/"});
          t.ts.holdPanes = true;                                  // GET /api/term/panes answers wait
          await t.go("#/terminal/mast");
          await t.go("#/terminal/labhand");
          t.ts.release();
          await t.settle();
          return {starts: t.ts.log.filter((l) => l.path === "/api/term/start").map((l) => l.body.repo),
                  xterms: t.xt().length, live: t.liveX().length, cards: t.cards().length};
        """)
        self.assertEqual(out["starts"], ["labhand"])        # the repo that was left gets nothing started
        self.assertEqual((out["xterms"], out["live"], out["cards"]), (2, 2, 2))

    def test_protocol_403_refetches_token(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/"});
          await t.go("#/terminal");                               // token fetched (the locked probe)
          t.ts.token = H.TOKEN2;                                  // ... a new server start in between
          await t.go("#/terminal/mast");
          const n = t.ts.log.filter((l) => l.path === "/api/term/token").length;
          const starts = t.ts.log.filter((l) => l.path === "/api/term/start" && l.token === H.TOKEN2).length;
          return {n, ws: t.WS.all.length, starts, url: t.WS.all[0] && t.WS.all[0].url.includes("token")};
        """)
        self.assertEqual((out["n"], out["ws"], out["starts"], out["url"]), (2, 2, 1, False))
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          t.ts.token = H.TOKEN2;                                  // the server restarted: the old token is refused
          await t.openAll();
          t.btn(t.cards()[1], "Stop").click(); await t.settle();
          const tokens = t.ts.log.filter((l) => l.path === "/api/term/token").length;
          const stop = t.ts.log.filter((l) => l.path === "/api/term/stop").map((l) => l.token);
          return {tokens, stop, state: txt(t.cards()[1].byClass("tst")[0])};
        """)
        self.assertEqual(out["tokens"], 2)
        self.assertEqual(out["stop"], ["ab" * 32, "cd" * 32])
        self.assertEqual(out["state"], "stopped")


# ---------------------------------------------------------------------------------------------- reconnect
@unittest.skipIf(NODE is None, "node not installed")
class Reconnect(unittest.TestCase):
    def test_reconnect_backoff_after_drop(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          const x = t.xt()[1];
          t.WS.all[1].bin("before");
          t.ts.down = true;
          t.WS.all[1].drop();                                     // board server restart
          const msg = txt(t.cards()[1].byClass("tmsg")[0]);
          const d = [];
          for (let i = 0; i < 4; i++) { d.push(Math.max(...t.timers.delays().filter((v) => v !== 2500 && v !== 15000))); await t.timers.fire(); }
          t.ts.down = false;
          for (const k of Object.keys(t.ts.panes.mast)) t.ts.panes.mast[k].state = "stopped";   // the new server lost it
          await t.timers.fire();
          const ws = t.WS.all.filter((w) => w.url.includes("pane=1"));
          ws[ws.length - 1].open();
          ws[ws.length - 1].bin("replayed");
          return {msg, d, n: ws.length, text: x.text(), restarted: t.ts.panes.mast[1].state,
                  cleared: txt(t.cards()[1].byClass("tmsg")[0]), others: t.WS.all.filter((w) => !w.url.includes("pane=1")).length};
        """)
        self.assertEqual(out["msg"], "Connection lost; reconnecting in 1 s.")
        self.assertEqual(out["d"], [500, 1000, 2000, 4000])
        self.assertEqual(out["n"], 2)
        self.assertEqual(out["text"], "replayed")                # reset on re-attach: the replay is not doubled
        self.assertEqual(out["restarted"], "running")
        self.assertEqual(out["cleared"], "")
        self.assertEqual(out["others"], 1)

    def test_reconnect_refused_handshake_refetches_token(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.ts.token = H.TOKEN2;
          t.WS.all[0].drop();                                     // the server went away
          await t.timers.fire();                                  // reconnect: panes (403 -> new token) and a socket
          const w2 = t.WS.all[2];
          const last = t.ts.log.filter((l) => l.path.startsWith("/api/term/panes")).pop();
          return {tok: !w2.url.includes("token") && last.token === H.TOKEN2,
                  tokens: t.ts.log.filter((l) => l.path === "/api/term/token").length};
        """)
        self.assertEqual(out, {"tok": True, "tokens": 2})
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          t.WS.all[0].drop();                                     // never opened: refused (e.g. a stale token)
          await t.timers.fire();
          return t.ts.log.filter((l) => l.path === "/api/term/token").length;
        """)
        self.assertEqual(out, 2)

    def test_reconnect_none_after_exit_or_leaving(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast"});
          await t.openAll();
          t.WS.all[1].recv('{"type":"exit","code":null}');
          t.WS.all[1].drop();
          t.ts.panes.mast[1].state = "exited";
          await t.timers.fire();
          const afterExit = [t.WS.all.length, txt(t.cards()[1].byClass("tst")[0])];
          t.WS.all[1].drop();                                     // a drop, then the user leaves before the retry
          await t.go("#/");
          const board = (v) => v === 2500 || v === 1000;          // the board's poll (1 s on home with running runs); a retry here is 500
          const left = t.timers.delays().filter((v) => !board(v) && v !== 0);
          await t.timers.fire(); await t.timers.fire();
          return {afterExit, left, after: t.WS.all.length, pending: t.timers.delays().filter((v) => !board(v))};
        """)
        self.assertEqual(out["afterExit"], [2, "exited"])
        self.assertEqual(out["left"], [])                       # leaving clears the pane's retry timer
        self.assertEqual(out["after"], 2)
        self.assertEqual(out["pending"], [])


# ---------------------------------------------------------------------------------------------- fallback
@unittest.skipIf(NODE is None, "node not installed")
class Fallback(unittest.TestCase):
    def test_fallback_without_xterm(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast", xterm: false});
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
            "The pane still runs on the server; Start / Stop work."] * 2)
        self.assertEqual(out["states"], ["running"] * 2)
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
        self.assertEqual(out, ["The terminal view could not be loaded (/web/term.js).", "page", "Repositories7"])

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
          const t = await H.boot({shell: true, hash: "#/terminal/mast?k=" + H.SECRET, locked: true});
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
        self.assertEqual((out["cards"], out["starts"]), (2, 1))
        self.assertEqual(out["ws"], ["ws://127.0.0.1:8765/api/term/ws?repo=mast&pane=%d" % i for i in range(2)])

    def test_login_pasted_into_open_tab_unlocks(self):
        out = run_node("""
          const t = await H.boot({shell: true, hash: "#/terminal/mast", locked: true});
          const before = {cards: t.cards().length, text: txt(t.page().byClass("tmain")[0])};
          await t.go("#/terminal/mast?k=" + H.SECRET);
          await t.settle();
          return {before, hash: t.win.location.hash, cards: t.cards().length, logins: t.ts.logins,
                  locked: t.page().byClass("tlocked").length, ws: t.WS.all.length};
        """)
        self.assertEqual(out["before"]["cards"], 0)
        self.assertIn("ccbridge term open", out["before"]["text"])
        self.assertEqual(out["hash"], "#/terminal/mast")
        self.assertEqual((out["cards"], out["locked"], out["ws"]), (2, 0, 2))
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
          const t = await H.boot({shell: true, hash: "#/?k=" + H.SECRET, locked: true});
          const hash = t.win.location.hash;
          const early = t.ts.logins.length;
          await t.go("#/terminal/mast");
          return {hash, early, logins: t.ts.logins, cards: t.cards().length};
        """)
        self.assertEqual(out["hash"], "#/")
        self.assertEqual(out["early"], 0)
        self.assertEqual(out["logins"], ["5e" * 32])
        self.assertEqual(out["cards"], 2)

    def test_login_take_secret_logic(self):
        out = run_node("""
          const f = B.takeSecret;
          return [f("#/terminal?k=abc"), f("#/terminal/mast?x=1&k=abc&k=zz"), f("#/terminal/mast"), f("#run=a&k=1"),
                  f("#/terminal?k")];
        """)
        self.assertEqual(out, [{"secret": "abc", "hash": "#/terminal"},
                               {"secret": "abc", "hash": "#/terminal/mast?x=1"}, None, None,
                               {"secret": "", "hash": "#/terminal"}])


# ---------------------------------------------------------------------------------------------- FP: plans dialog
PLAN = "t1127-085000-plan-run-board"
MAST_PLAN = "t1127-084800-plan-publish-mast"
# JS: runs.json with `n` extra finished plans in ccbridge (created one hour apart, the newest first) and long titles
PLANS_JS = """
const runsWith = (n) => {
  const body = JSON.parse(JSON.stringify(H.board.__fixture || require(%s)));
  const base = body.runs.find((r) => r.id === %s);
  for (let i = 0; i < n; i++) {
    const p = JSON.parse(JSON.stringify(base));
    p.id = "t1126-" + String(100000 + i) + "-plan-old-" + i; p.open = false; p.status = "done"; p.links = {};
    p.title = "Old plan " + i + (i === 0 ? " with a very long title ".repeat(8) : "");
    p.created = new Date(Date.UTC(2026, 10, 26, 20 - i, 0, 0)).toISOString(); p.duration_s = 3600 + i * 60; p.done = 3; p.total = 3;
    body.runs.push(p);
  }
  return body;
};
const rowsOf = (d) => d.byClass("dplan").map((b) => [b.getAttribute("data-k"), txt(b.byClass("dpt")[0]), txt(b.byClass("dps")[0]),
  txt(b.byClass("dpw")[0]), txt(b.byClass("dpd")[0]), b.byClass("ico")[0].className]);
""" % (json.dumps(os.path.join(ROOT, "tests", "fixtures", "webboard", "runs.json")), json.dumps(PLAN))


@unittest.skipIf(NODE is None, "node not installed")
class TermPlansList(unittest.TestCase):
    def test_term_plans_list_button_on_each_row(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal"});
          await t.timers.fire();
          const rows = t.page().byClass("trepow");
          const shape = rows.map((w) => w.childNodes.map((c) => c.tagName + "." + c.className.split(" ")[0]));
          const btns = ["ccbridge", "mast", "labhand"].map((k) => { const b = t.plansBtn(k);
            return [b.tagName, b.getAttribute("type"), b.getAttribute("aria-label"), b.byClass("tpc").map(txt), b.byClass("tpl").length]; });
          const before = t.ts.log.length;
          t.plansBtn("ccbridge").click(); await t.settle();
          return {shape, btns, hash: t.win.location.hash, panes: t.ts.log.slice(before).map((l) => l.path), cards: t.cards().length,
                  open: !!t.dlg(), focusIn: t.dlg().findAll((e) => e === t.doc.activeElement).length};
        """)
        self.assertEqual(out["shape"][0], ["BUTTON.tdel", "A.trepo", "BUTTON.tplans"])      # trash left, plans right edge
        self.assertEqual(out["btns"], [["BUTTON", "button", "Plans of ccbridge", ["1"], 1],
                                       ["BUTTON", "button", "Plans of mast", ["1"], 1],
                                       ["BUTTON", "button", "Plans of labhand", [], 1]])     # no badge at 0
        self.assertEqual(out["hash"], "#/terminal")                   # never selects the repo
        self.assertEqual(out["panes"], [])                            # never starts panes
        self.assertEqual(out["cards"], 0)
        self.assertTrue(out["open"])
        self.assertEqual(out["focusIn"], 1)

    def test_term_plans_list_sections_order_and_cap(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal/ccbridge", runs: runsWith(12)});
          await t.timers.fire();
          t.plansBtn("ccbridge").click(); await t.settle();
          const d = t.dlg();
          return {title: txt(d.byClass("dtitle")[0]), label: d.getAttribute("aria-label"), role: d.getAttribute("role"),
                  modal: d.getAttribute("aria-modal"), cls: d.className, secs: d.byClass("dsh").map(txt),
                  open: rowsOf(d.byClass("dpsec")[0]), done: rowsOf(d.byClass("dpsec")[1]),
                  more: [txt(d.byClass("dmore")[0]), d.byClass("dmore")[0].getAttribute("href")]};
        """)
        self.assertEqual(out["title"], "ccbridge · Plans")
        self.assertEqual(out["label"], "ccbridge · Plans")
        self.assertEqual((out["role"], out["modal"]), ("dialog", "true"))
        self.assertEqual(out["cls"], "dlg dplans")
        self.assertEqual(out["secs"], ["Running / open1", "Finished10"])
        self.assertEqual([r[0] for r in out["open"]], ["pl:" + PLAN])
        self.assertEqual(out["open"][0][1:3], ["Run board: one page for a whole run", "2 of 7 steps"])
        self.assertEqual(len(out["done"]), 10)                                  # the 10 most recent finished
        self.assertEqual([r[1][:10] for r in out["done"][:3]], ["Old plan 0", "Old plan 1", "Old plan 2"])   # newest first
        self.assertTrue(out["done"][0][1].startswith("Old plan 0 with a very long title"))
        self.assertEqual(out["done"][1][2:], ["3 of 3 steps", "yesterday 19:00", "1h 01m", "ico i-ok"])
        self.assertEqual(out["more"], ["2 older finished plans in Repositories", "#/r/ccbridge/plans"])

    def test_term_plans_list_empty_and_single(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal"});
          await t.timers.fire();
          t.plansBtn("labhand").click(); await t.settle();
          const empty = [txt(t.dlg().byClass("dtitle")[0]), txt(t.dlg().byClass("dempty")[0]), t.dlg().byClass("dplan").length];
          await t.key("Escape");
          const closed = [t.dlg(), t.doc.activeElement === t.plansBtn("labhand")];
          t.plansBtn("mast").click(); await t.settle();
          return {empty, closed, mast: [t.dlg().byClass("dsh").map(txt), rowsOf(t.dlg()).map((r) => r[1])]};
        """)
        self.assertEqual(out["empty"], ["labhand · Plans", "No plans for this repo yet", 0])
        self.assertEqual(out["closed"], [None, True])               # Escape closes, focus back on the plans button
        self.assertEqual(out["mast"], [["Running / open1"], ["Publish Mast on GitHub"]])

    def test_term_plans_list_keyboard_and_badge_poll(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal", runs: runsWith(2)});
          await t.timers.fire();
          t.plansBtn("ccbridge").click(); await t.settle();
          const foc = t.dlg().byClass("dfoc");
          const first = t.doc.activeElement.getAttribute("data-k");
          foc[foc.length - 1].focus();
          const tab = await t.key("Tab");
          const wrapped = t.doc.activeElement === foc[0];
          await t.key("Tab", {shiftKey: true});
          const back = t.doc.activeElement === foc[foc.length - 1];
          // the poll closes the mast plan: its badge goes, the open dialog keeps its rows (patched in place)
          const row = t.dlg().byClass("dplan")[0];
          const body = runsWith(2);
          body.runs.find((r) => r.id === %s).open = false;
          body.runs.find((r) => r.id === %s).status = "done";
          t.srv.routes["/api/runs.json"].body = body;
          await t.timers.fire();
          const badges = ["ccbridge", "mast"].map((k) => t.plansBtn(k).byClass("tpc").map(txt));
          // the backdrop closes it too
          const bk = t.doc.body.byClass("dlgbk")[0];
          bk.dispatch("click", {target: bk}); await t.settle();
          return {first, prevented: !!tab.defaultPrevented, wrapped, back, same: t.doc.body.byClass("dplan").length === 0 && !!row,
                  badges, closed: t.dlg(), focus: t.doc.activeElement === t.plansBtn("ccbridge")};
        """ % (json.dumps(MAST_PLAN), json.dumps(MAST_PLAN)))
        self.assertEqual(out["first"], "pl:" + PLAN)                # the first plan row has the focus
        self.assertTrue(out["prevented"] and out["wrapped"] and out["back"])   # Tab stays inside
        self.assertEqual(out["badges"], [["1"], []])
        self.assertIsNone(out["closed"])
        self.assertTrue(out["focus"])

    def test_term_plans_list_logic(self):
        out = run_node("""
          const runs = B.normalizeRuns(require(%s)).runs;
          const pl = B.repoPlans(runs, "ccbridge");
          return {proj: [B.termProject({key: "x", name: "x", path: "/Users/ve/work/mast/"}), B.termProject({key: "k", name: "n", path: ""}),
                         B.termProject({key: "k", name: "bad name/", path: ""})],
                  open: pl.open.map((p) => p.id), done: pl.done.length, more: pl.more, none: B.repoPlans(runs, "labhand"), cap: B.DONE_PLANS};
        """ % json.dumps(os.path.join(ROOT, "tests", "fixtures", "webboard", "runs.json")))
        self.assertEqual(out["proj"], ["mast", "n", "k"])
        self.assertEqual(out["open"], [PLAN])
        self.assertEqual((out["done"], out["more"]), (0, 0))
        self.assertEqual(out["none"], {"open": [], "done": [], "more": 0})
        self.assertEqual(out["cap"], 10)


@unittest.skipIf(NODE is None, "node not installed")
class TermPlanWaves(unittest.TestCase):
    def test_term_plan_waves_board_like_plan_page(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/r/ccbridge/plan/" + %s});
          await t.timers.fire();
          const pageBoard = t.page().byClass("box").find((b) => b.byClass("sum").length);
          const plan = {sum: txt(pageBoard.byClass("sum")[0]), graph: txt(pageBoard.byClass("graph")[0]),
                        hrefs: pageBoard.findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href"))};
          await t.go("#/terminal"); await t.timers.fire();
          t.plansBtn("ccbridge").click(); await t.settle();
          t.dlg().byClass("dplan")[0].click(); await t.settle(); await t.timers.fire();
          const d = t.dlg();
          const box = d.byClass("dboard")[0].byClass("box")[0];
          return {plan, back: [txt(d.byClass("dback")[0]), t.doc.activeElement === d.byClass("dback")[0]],
                  title: txt(d.byClass("dtitle")[0]), label: d.getAttribute("aria-label"),
                  sum: txt(box.byClass("sum")[0]), graph: txt(box.byClass("graph")[0]),
                  cols: box.byClass("col").map((c) => txt(c.childNodes[0])), links: box.byClass("link").length,
                  hrefs: box.findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href")),
                  card: [txt(box.byClass("jn")[0]), txt(box.byClass("js")[0]), txt(box.byClass("d")[0])],
                  unlinked: d.byClass("unlinked").map((u) => txt(u.byClass("bh")[0])),
                  fetched: t.srv.log.some((l) => l.path === "/api/run/" + %s + ".json"), hash: t.win.location.hash};
        """ % (json.dumps(PLAN), json.dumps(PLAN)))
        self.assertEqual(out["back"], ["‹ Plans", True])
        self.assertEqual(out["title"], "Run board: one page for a whole run")
        self.assertEqual(out["label"], "ccbridge · Run board: one page for a whole run")
        self.assertEqual(out["sum"], out["plan"]["sum"])                  # the plan page's stats row, same renderer
        self.assertTrue(out["sum"].startswith("StatusIn progressStarted"))
        for k in ("Duration", "Steps2 of 7 done", "Tasks5 · 3 running", "Needs you2"):
            self.assertIn(k, out["sum"])
        self.assertEqual(out["graph"], out["plan"]["graph"])
        self.assertEqual(out["hrefs"], out["plan"]["hrefs"])
        self.assertEqual(out["cols"], ["Wave 1", "Wave 2", "Wave 3"])
        self.assertEqual(out["links"], 2)                                 # the connectors between waves
        self.assertEqual(out["card"], ["ccbridge — the run board API (read-only JSON for the page)",
                                       "P1 · run board API (read-only JSON, ETag, CSP)", "2h 56m"])
        self.assertEqual(out["unlinked"], ["Not linked to a step1"])
        self.assertTrue(out["fetched"])
        self.assertEqual(out["hash"], "#/terminal")

    def test_term_plan_waves_back_card_click_and_poll(self):
        out = run_node(PLANS_JS + """
          const t = await H.boot({hash: "#/terminal/ccbridge"});
          await t.timers.fire();
          t.plansBtn("ccbridge").click(); await t.settle();
          t.dlg().byClass("dplan")[0].click(); await t.settle(); await t.timers.fire();
          const graph = t.dlg().byClass("graph")[0];
          graph.scrollLeft = 420;
          const card = t.dlg().byClass("job")[0];
          // a poll changes a task's duration: patched in place, same nodes, scroll kept
          const body = JSON.parse(JSON.stringify(t.srv.routes["/api/runs.json"].body));
          body.runs.find((r) => r.id === "t1127-090504-ccbridge-run-board-api").duration_s = 99999;
          t.srv.routes["/api/runs.json"].body = body;
          await t.timers.fire();
          const g2 = t.dlg().byClass("graph")[0];
          const poll = [g2 === graph, g2.scrollLeft, t.dlg().byClass("job")[0] === card, txt(t.dlg().byClass("job")[0].byClass("d")[0])];
          // back to the list: the plan row gets the focus
          t.dlg().byClass("dback")[0].click(); await t.settle();
          const back = [t.dlg().byClass("dplan").length, t.doc.activeElement.getAttribute("data-k")];
          t.dlg().byClass("dplan")[0].click(); await t.settle(); await t.timers.fire();
          // a task card opens that task's page in Repositories and closes the dialog
          const a = t.dlg().byClass("job").find((e) => e.tagName === "A");
          const href = a.getAttribute("href");
          a.click(); await t.settle();
          return {poll, back, href, hash: t.win.location.hash, closed: t.dlg(), tab: t.$("nav").childNodes.map((x) => x.className)};
        """)
        self.assertEqual(out["poll"], [True, 420, True, "1d 3h"])
        self.assertEqual(out["back"], [1, "pl:" + PLAN])
        self.assertTrue(out["href"].startswith("#/r/ccbridge/run/"))
        self.assertEqual(out["hash"], out["href"])
        self.assertIsNone(out["closed"])
        self.assertEqual(out["tab"], ["on", "", ""])                         # Repositories selected

    def test_term_plan_waves_many_waves_and_missing_graph(self):
        out = run_node(PLANS_JS + """
          const g = JSON.parse(JSON.stringify(H.board.__g || require(%s)));
          g.nodes.forEach((n, i) => { if (n.kind === "problem" && !n.parent) n.title = n.id + ": wave " + (i + 1) + ": step " + (i + 1); });
          const t = await H.boot({hash: "#/terminal", routes: {["/api/run/" + %s + ".json"]: {status: 200, body: g}}});
          await t.timers.fire();
          t.plansBtn("ccbridge").click(); await t.settle();
          t.dlg().byClass("dplan")[0].click(); await t.settle(); await t.timers.fire();
          const many = [t.dlg().byClass("col").map((c) => txt(c.childNodes[0])), t.dlg().byClass("link").length];
          await t.key("Escape");
          const esc = [t.dlg(), t.doc.activeElement === t.plansBtn("ccbridge")];
          t.plansBtn("mast").click(); await t.settle();
          t.dlg().byClass("dplan")[0].click(); await t.settle(); await t.timers.fire();
          return {many, esc, missing: [txt(t.dlg().byClass("dtitle")[0]), txt(t.dlg().byClass("dsec")[0]),
                                       t.dlg().byClass("col").map((c) => txt(c.childNodes[0])), t.dlg().byClass("sum").length]};
        """ % (json.dumps(os.path.join(ROOT, "tests", "fixtures", "webboard", "plan_graph.json")), json.dumps(PLAN)))
        self.assertEqual(out["many"], [["Wave %d" % i for i in range(1, 8)], 6])   # 7 waves, 6 connectors
        self.assertEqual(out["esc"], [None, True])
        self.assertEqual(out["missing"][0], "Publish Mast on GitHub")
        self.assertEqual(out["missing"][1], "No wave graph yet (beacon writes graph.json): its tasks in one column.")
        self.assertEqual(out["missing"][2:], [["Tasks"], 1])

    def test_term_plan_waves_one_renderer_and_css(self):
        js = code_only(board_src())
        self.assertEqual(js.count('"Not linked to a step"'), 1)            # planBoard: one implementation
        self.assertEqual(js.count('kv("Steps"'), 1)
        self.assertEqual(len(re.findall(r"function waveGraph\(", js)), 1)
        self.assertEqual(len(re.findall(r"(?<!function )planBoard\(plan, g, (r|null)\)", js)), 2)   # the plan page and the dialog
        css = read("board.css")
        self.assertRegex(css, r"\.dlg\.dplans\{[^}]*max-height:86vh;overflow:auto")
        self.assertRegex(css, r"\.graph\{[^}]*overflow-x:auto")                  # many waves scroll sideways
        self.assertRegex(css, r"\.tplans:hover,\.tplans:focus-visible\{color:var\(--ac\)")
        term = code_only(term_src())
        self.assertIn('"Plans of " + r.name', term)


# ---------------------------------------------------------------------------------------------- Restart asks at once
RESTART = """
  const rules = (o) => Object.assign({stale: true, auto: true, waiting: null, busy: "", last: null}, o || {});
  const open = async (r1, r7) => {
    const list = [null, {state: "running", exit_code: null, rules: r1}];
    if (r7) { list.push(null, null, null, null, null, {state: "running", exit_code: null, rules: r7}); }
    const t = await H.boot({hash: "#/terminal/mast", panes: {mast: list}});
    await t.openAll();
    t.card = (k) => t.split().find((x) => x.k === k).c;
    t.b = (k) => t.btn(t.card(k || "pane1"), "Restart");
    t.q = () => (t.dialog() ? txt(t.dialog().findAll((e) => e.tagName === "P")[0]) : null);
    t.msg = (k) => txt(t.card(k).byClass("tmsg")[0]);
    t.from = t.ts.log.length;
    t.posts = () => t.ts.log.slice(t.from).filter((l) => l.method === "POST").map((l) => [l.path, l.body]);
    return t;
  };
"""


@unittest.skipIf(NODE is None, "node not installed")
class RestartAsksAtOnce(unittest.TestCase):
    def test_restart_confirm_immediate_without_any_answer(self):
        out = run_node(RESTART + """
          const r = {};
          for (const [k, o] of [["turn", {busy: "turn running"}], ["idle", {}], ["old", {auto: false, busy: null}]]) {
            const t = await open(rules(o));
            t.ts.holdPanes = true;                              // no request is ever answered
            t.b().click();
            r[k] = t.q();                                       // in the same turn of the event loop
            await t.settle();
            r[k + "2"] = [t.q() === r[k], t.posts().length, t.b().disabled];
            await t.answerDialog(false);
            r[k + "3"] = [t.b().disabled, t.posts().length];
          }
          const e = await open(rules({stale: false}), rules({stale: false, busy: "working on REQ-4; turn running"}));
          e.ts.holdPanes = true; e.b("pane7").click();
          r.eureka = e.q();
          return r;
        """)
        self.assertIn("turn running", out["turn"])
        self.assertIn("nothing that this would cut off", out["idle"])
        for k in ("turn", "idle", "old", "eureka"):              # review round 2 F1: the watch ends with it
            self.assertIn("Its ccbridge watch, if armed, ends too: the new session is told to arm it again.", out[k])
        self.assertIn("cannot see what it does", out["old"])
        for k in ("turn", "idle", "old"):
            self.assertEqual((out[k + "2"], out[k + "3"]), ([True, 0, True], [False, 0]), k)
        self.assertIn("Restart Eureka now? ccbridge sees: working on REQ-4; turn running.", out["eureka"])

    def test_restart_confirm_immediate_text_follows_the_state(self):
        out = run_node(RESTART + """
          const r = {};
          const t = await open(rules());
          t.ts.panes.mast[1].rules = rules({busy: "turn running"});       // began after the page's last poll
          t.b().click();
          r.first = t.q(); const box = t.dialog();
          await t.settle();
          r.after = [t.q(), t.dialog() === box, box.getAttribute("aria-label") === t.q(), t.posts().length];
          await t.answerDialog(true);                                     // what it says now was agreed to: no second question
          r.done = [t.q(), t.posts().map((x) => x[0])];
          const g = await open(rules());                                  // ccbridge restarted it: the question goes by itself
          g.ts.panes.mast[1].rules = rules({stale: false});
          g.b().click(); const had = !!g.q(); await g.settle();
          r.gone = [had, g.q(), g.posts().length];
          return r;
        """)
        self.assertIn("nothing that this would cut off", out["first"])
        self.assertIn("turn running", out["after"][0])
        self.assertEqual(out["after"][1:], [True, True, 0])
        self.assertEqual(out["done"], [None, ["/api/term/stop", "/api/term/start"]])
        self.assertEqual(out["gone"], [True, None, 0])


@unittest.skipIf(NODE is None, "node not installed")
class EurekaRestart(unittest.TestCase):
    def test_eureka_restart_button_one_request_and_a_new_socket(self):
        out = run_node(RESTART + """
          const t = await open(rules({stale: false}), rules({stale: false, busy: "working on REQ-4"}));
          const socks = () => t.WS.all.filter((w) => w.url.endsWith("pane=7")).length;
          const s0 = socks();
          t.b("pane7").click(); t.b("pane7").click(); await t.settle();
          const q = t.q();
          t.ts.hold = true;
          await t.answerDialog(true);
          const p7 = t.ts.panes.mast[7];
          t.ts.panes.mast[7] = null;                            // the poll between the server's stop and its start
          t.b("pane7").click(); await t.timers.fire();
          const during = [!!t.split().find((x) => x.k === "pane7"), t.b("pane7").disabled, t.q()];
          t.ts.panes.mast[7] = p7;
          t.ts.release(); await t.settle(); await t.openAll();
          return {q, during, posts: t.posts(), socks: socks() - s0, live: t.WS.live().filter((w) => w.url.endsWith("pane=7")).length,
                  state: txt(t.card("pane7").byClass("tst")[0]), msg: t.msg("pane7")};
        """)
        self.assertIn("working on REQ-4", out["q"])
        self.assertEqual(out["during"], [True, True, None])
        self.assertEqual(out["posts"], [["/api/term/eureka", {"repo": "mast", "op": "restart"}]])
        self.assertEqual((out["socks"], out["live"], out["state"], out["msg"]), (1, 1, "running", ""))

    def test_eureka_restart_cancel_refusal_and_a_new_session(self):
        out = run_node(RESTART + """
          const r = {};
          const fresh = (o) => rules(Object.assign({stale: false}, o || {}));
          const a = await open(fresh(), fresh());
          a.b("pane7").click(); await a.answerDialog(false);
          r.cancel = a.posts().length;
          a.ts.fail["/api/term/eureka"] = "the checkout holds task t-1's wiring";
          a.b("pane7").click(); await a.answerDialog(true); await a.openAll();
          r.refused = [a.msg("pane7"), txt(a.card("pane7").byClass("tst")[0]), a.WS.live().filter((w) => w.url.endsWith("pane=7")).length, a.b("pane7").disabled];
          // restarted by ccbridge while the question is open: the question goes, nothing is sent
          const b = await open(fresh(), fresh());
          b.b("pane7").click(); await b.settle();
          b.ts.panes.mast[7].rules = fresh({last: {at: 99, mode: "resume", reason: "rules updated (a -> b)"}});
          await b.answerDialog(true);
          r.other = [b.q(), b.posts().length, b.msg("pane7")];
          // an exited Eureka pane (no Start button) can be started again
          const c = await open(fresh(), fresh());
          c.WS.live().find((w) => w.url.endsWith("pane=7")).recv(JSON.stringify({type: "exit", code: 0}));
          c.ts.panes.mast[7].state = "exited"; delete c.ts.panes.mast[7].rules;
          c.b("pane7").click(); await c.settle(); await c.answerDialog(true); await c.openAll();
          r.exited = [c.posts().length, txt(c.card("pane7").byClass("tst")[0]), c.WS.live().filter((w) => w.url.endsWith("pane=7")).length];
          return r;
        """)
        self.assertEqual(out["cancel"], 0)
        self.assertEqual(out["refused"], ["Restart failed: the checkout holds task t-1's wiring", "running", 1, False])
        self.assertEqual(out["other"], [None, 0, ""])
        self.assertEqual(out["exited"], [1, "running", 1])


@unittest.skipIf(NODE is None, "node not installed")
class RepoIdleBadge(unittest.TestCase):
    """A repo gone quiet (termidle): the row's marker from the panes poll's `quiet`, the title's count from runs.json."""
    PRE = """
      const rows = (t) => t.page().byClass("trepo").map((a) => [txt(a.byClass("tn")[0]),
        a.byClass("twait").concat(a.byClass("tquiet")).map((e) => e.className + ": " + txt(e))]);
    """

    def test_repo_idle_badge_rows_and_title_follow_the_poll(self):
        out = run_node(self.PRE + """
          const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
          await t.openAll();
          const look = () => [rows(t), t.doc.title];
          const before = look();
          t.ts.quiet = {ccbridge: {kind: "done", since: 5, open_tasks: 0}, mast: {kind: "waiting", since: 6, open_tasks: 2}, labhand: null};
          await t.timers.fire();
          const quiet = look(), delays = t.timers.delays().filter((d) => ![15000, 2500, 60].includes(d));
          t.ts.waiting = {mast: [{pane: 1, kind: "question", at: 7}]};
          await t.timers.fire();
          const asked = look();
          t.ts.waiting = {};
          t.ts.quiet = {ccbridge: null, mast: {kind: "waiting", since: 6, open_tasks: 1}};
          await t.timers.fire();
          const fewer = look();
          await t.go("#/");
          t.ts.quiet = {};
          await t.timers.fire();
          const home = t.doc.title;
          await t.go("#/terminal/ccbridge");
          await t.openAll();
          return {before, quiet, delays, asked, fewer, home, after: look()};
        """)
        none = [["ccbridge", []], ["mast", []], ["labhand", []]]
        done = ["ccbridge", ["tquiet done: done, nothing left running"]]
        self.assertEqual(out["before"], [none, "(2) ccbridge"])
        self.assertEqual(out["quiet"], [[done, ["mast", ["tquiet waiting: waiting for you: 2 open tasks, nothing running"]],
                                         ["labhand", []]], "[2 quiet] (2) ccbridge"])
        self.assertEqual(out["delays"], [])                              # no new timer
        self.assertEqual(out["asked"], [[done, ["mast", ["twait: waiting for you: pane 1 question"]], ["labhand", []]],
                                        "[1 waiting, 1 quiet] (2) ccbridge"])    # a question: one marker, counted once
        self.assertEqual(out["fewer"], [[["ccbridge", []], ["mast", ["tquiet waiting: waiting for you: 1 open task, nothing running"]],
                                         ["labhand", []]], "[1 quiet] (2) ccbridge"])
        self.assertEqual(out["home"], "(2) ccbridge")                    # the title follows on every tab
        self.assertEqual(out["after"], [none, "(2) ccbridge"])

    def test_repo_idle_badge_tolerates_malformed_and_older_servers(self):
        out = run_node(self.PRE + """
          const m = T.normalizeQuiet({a: {kind: "done", open_tasks: 0}, b: {kind: "waiting", open_tasks: "<b>"}, c: {kind: "bogus"},
                                      d: null, "../x": {kind: "done"}, e: "done", f: []});
          const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
          await t.openAll();
          t.ts.quiet = {mast: {kind: "done", since: 5, open_tasks: 0}};
          await t.timers.fire();
          t.ts.quiet = undefined;                                        // JSON drops the key: an older server
          await t.timers.fire();
          return {m: Array.from(m.entries()), text: T.quietText(m.get("b")), none: T.quietText(undefined),
                  bad: [null, [], "x", 3].map((x) => T.normalizeQuiet(x).size), kept: rows(t)[1],
                  t0: B.tabTitle([], 0, 0), t1: B.tabTitle([], null, null), t2: B.tabTitle([1], 2, 3), t3: B.tabTitle([], 0, 1)};
        """)
        self.assertEqual(out["m"], [["a", {"kind": "done", "tasks": 0}], ["b", {"kind": "waiting", "tasks": 0}]])
        self.assertEqual((out["text"], out["none"], out["bad"]), ("waiting for you: nothing running", "", [0, 0, 0, 0]))
        self.assertEqual(out["kept"], ["mast", ["tquiet done: done, nothing left running"]])
        self.assertEqual([out["t0"], out["t1"], out["t2"], out["t3"]],
                         ["ccbridge", "ccbridge", "[2 waiting, 3 quiet] (1) ccbridge", "[1 quiet] ccbridge"])

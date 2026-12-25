# -*- coding: utf-8 -*-
"""The Terminal tab's script files (ccbridge/web/term_*.js and the entry term.js): small, none in index.html, all served
by the real board server with the right type and CSP; the tab boots from them the way a browser runs them: the page's
classic scripts in one global scope, then board.js loads the entry and the entry its parts. A part that is missing or
broken gives board.js's "could not be loaded" note, never a dead tab."""
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from term_helpers import ServerBase
from test_board_split import listed
from test_term_csp import CHROME
from test_web_board import NODE, TERM_JS, TERM_PARTS, WEB, code_only, read, term_src
from test_web_terminal import run_node
from test_webapi import WebBase

from ccbridge import webapi

MAX_LINES = 500
# what term.js exported before the split: the test hooks keep their names
HOOKS = """createTerm PANES AUTOSTART MAX_CLAUDE MAX_SHOWN EUREKA_PANE cards layoutClass plusLimit restartCuts NOT_SLASH MODELS
EFFORTS CTX_AMBER CTX_RED CTX_TIP NOT_INSTALLED LOCKED OPEN_CMD THEME_VARS paneDef validKey termHash shortPath
normalizeRepos orderRepos renameLine normalizeWaiting waitText waitSig normalizeQuiet quietText quietSig normalizeRunning runningText runningSig countText normalizeSlots slotMarks marksText machineFigures filterRepos normalizePanes paneState fmtTokens
ctxLevel retryDelay clampSize wsUrl parseServerText themeFrom makeAdapter""".split()


class TermSplitFiles(WebBase):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.web)
        shutil.copytree(WEB, self.web)                # the server of WebBase, now on the real page's files

    def test_term_split_files_small_and_loaded_by_the_entry(self):
        self.assertEqual(sorted(TERM_JS), sorted(n for n in os.listdir(WEB) if re.fullmatch(r"term.*\.js", n)))
        self.assertEqual([n for n in listed() if n.startswith("term")], [])       # other pages load nothing of the tab
        js = code_only(read("term.js"))
        parts = json.loads(re.search(r"const PARTS = (\[[^\]]*\]);", js).group(1))
        self.assertEqual(["term_%s.js" % n for n in ["base"] + parts], TERM_PARTS)
        self.assertIn('["base", ...PARTS].map(loadPart)', js)
        self.assertIn('url = "/web/term_" + name + ".js"', js)                    # fixed same-origin paths only
        self.assertEqual(re.findall(r"\.src\s*=\s*([^;]+);", code_only(term_src())), ["url"])
        for name in TERM_JS:
            self.assertLessEqual(len(read(name).splitlines()), MAX_LINES, name)
        self.assertLess(len(read("term.js").splitlines()), 250)

    def test_term_split_files_shared_names_are_published(self):
        """A name a file takes from `L` / `A` at its top is published by a file before it (else it is undefined, silently,
        until a click needs it); one called as `A.name()` is published by some file."""
        def names(pattern, js):
            found = [x for m in re.findall(pattern, js) for x in re.split(r"[,\s]+", m) if x]
            self.assertTrue(all(re.fullmatch(r"[A-Za-z_]\w*", x) for x in found), found)
            return set(found)

        base = code_only(read("term_base.js"))
        logic = names(r"const LOGIC = \{([^}]*)\};", base) | names(r"Object\.assign\(L, LOGIC, \{([^}]*)\}\);", base)
        have, later = {"env"}, set()
        for name in TERM_JS[1:]:
            js = code_only(read(name))
            pure, app = names(r"const \{([^}]*)\} = L;", js), names(r"const \{([^}]*)\} = A;", js)
            self.assertTrue(app or "L.parts.push" in js, name)      # a part may need nothing of either (term_pace)
            self.assertEqual(pure - logic, set(), name)
            self.assertEqual(app - have, set(), name)
            later |= set(re.findall(r"\bA\.(\w+)", js))
            published = names(r"Object\.assign\(A, \{([^}]*)\}\);", js)
            self.assertTrue(published, name)
            have |= published
        self.assertTrue(later)
        self.assertEqual(later - have, set())

    def test_term_split_files_served(self):
        st, h, body = self.req("/")
        self.assertEqual((st, h["content-type"], h["content-security-policy"]),
                         (200, "text/html; charset=utf-8", webapi.CSP))
        srcs = re.findall(r'<script src="([^"]+)"', body.decode())
        for path in srcs + ["/web/" + n for n in TERM_JS]:
            st, h, body = self.req(path)
            self.assertEqual((st, h["content-type"]), (200, "text/javascript; charset=utf-8"), path)
            self.assertEqual(h["content-security-policy"], webapi.CSP, path)
            self.assertEqual(h["x-content-type-options"], "nosniff", path)
            self.assertEqual(body.decode(), read(path[len("/web/"):]), path)


FINDER = ["/web/finder.css", "/web/finder.js"]      # Ctrl K: the board loads it at its start, on every page


@unittest.skipIf(NODE is None, "node not installed")
class TermSplitBoot(unittest.TestCase):
    def boot(self, missing=None, broken=None, route="#/terminal/ccbridge"):
        """Run the page's files at `route`, open a repo's Terminal, then "+" and its "Terminal" item. The server does not
        have the file `missing`; `broken` is cut in the middle (a syntax error: the browser still fires "load")."""
        with tempfile.TemporaryDirectory() as d:
            for n in listed() + TERM_JS:
                if n != missing:
                    shutil.copy(os.path.join(WEB, n), d)
            if broken:
                with open(os.path.join(d, broken), "w", encoding="utf-8") as f:
                    f.write(read(broken)[:len(read(broken)) // 2])
            return run_node("""
              const vm = require("vm"), fs = require("fs"), path = require("path");
              const [dir, names, route] = %s;
              const W = H.W, doc = W.makeDoc(), win = W.makeWin(route), timers = W.makeTimers();
              const srv = W.makeServer({ "/api/runs.json": { status: 200, body: W.fixture("runs.json") } });
              const ts = H.makeTermServer({ repos: H.REPOS }), WS = H.makeWS(), loaded = [], errs = [];
              win.location.host = "127.0.0.1:8765"; win.location.protocol = "http:";
              Object.assign(win, { setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout, WebSocket: WS,
                ResizeObserver: H.makeRO(), confirm: () => { throw new Error("window.confirm"); },
                getComputedStyle: () => ({ getPropertyValue: (n) => H.VARS[n] || "" }),
                fetch: (p, o) => (p.startsWith("/api/term/") ? ts.handle(p, o) : srv.fetch(p, o)) });
              const page = vm.createContext({ window: win, document: doc, Uint8Array, ArrayBuffer });
              const run = (n) => vm.runInContext(fs.readFileSync(path.join(dir, n), "utf8"), page, { filename: n });
              let xt = null;
              doc.head = { append(e) {                      // what a browser does with board.js's <script> / <link>
                const url = e.src || e.href;
                loaded.push(url);
                if (url.endsWith("/addon-fit.js")) xt = H.makeXterm(win);
                Promise.resolve().then(() => {
                  const n = url.slice("/web/".length);
                  if (/^term/.test(n)) {
                    if (!fs.existsSync(path.join(dir, n))) { e.dispatch("error"); return; }
                    try { run(n); } catch (err) { errs.push(n); }                // reported, then "load" all the same
                  }
                  e.dispatch("load");
                });
              } };
              doc.readyState = "interactive";               // deferred scripts run before DOMContentLoaded
              for (const n of names) run(n);
              await H.settle(); await H.settle();
              const before = loaded.slice();
              if (route === "#/") {                         // the Terminal tab clicked later
                win.location.hash = "#/terminal/ccbridge";
                for (const fn of win.listeners.hashchange) fn({});
                await H.settle(); await H.settle();
              }
              const $p = doc.getElementById("page");
              if (!$p.byClass("tcard").length) return { before, errs, page: txt($p) };
              const titles = () => $p.byClass("tcard").map((c) => c.byClass("tt")[0].textContent);
              for (const w of WS.all) w.open();
              WS.all[0].bin("hello pane");
              await H.settle();
              const out = { before, errs, loaded, repos: txt($p.byClass("tlist")[0]), cards: titles(), text: xt[0].text() };
              $p.byClass("tplus")[0].click();
              const items = $p.byClass("tmi");
              out.menu = items.map((b) => b.childNodes[0].textContent);
              items[1].click();
              await H.settle();
              out.after = titles();
              out.hooks = Object.keys(await win.ccbTerm);
              return out;
            """ % json.dumps([d, listed(), route]))

    def test_term_split_boot_repos_card_plus_menu(self):
        self.check(self.boot())

    def test_term_split_boot_later_from_another_page(self):
        """Review F02: the page itself has nothing of the tab (as a page opened before the split); the first visit loads it."""
        out = self.boot(route="#/")
        self.assertEqual(out["before"], FINDER)
        self.check(out)

    def check(self, out):
        self.assertEqual(out["errs"], [])
        n = 2 + len(TERM_PARTS)
        self.assertEqual(out["loaded"][:2], FINDER)
        out["loaded"] = out["loaded"][2:]
        self.assertEqual(out["loaded"][:n], ["/web/" + x for x in ["term.js", "term.css"] + TERM_PARTS])
        self.assertEqual(sorted(out["loaded"][n:]), ["/web/vendor/xterm/addon-fit.js", "/web/vendor/xterm/xterm.css",
                                                     "/web/vendor/xterm/xterm.js"])
        for name in ("ccbridge", "mast", "labhand"):
            self.assertIn(name, out["repos"])
        self.assertEqual(out["cards"], ["Claude Code 1"])
        self.assertEqual(out["text"], "hello pane")
        self.assertEqual(out["menu"], ["Claude Code", "Terminal"])
        self.assertEqual(sorted(out["after"]), ["Claude Code 1", "Terminal"])
        self.assertEqual(sorted(out["hooks"]), sorted(HOOKS))

    def test_term_split_boot_needs_every_file(self):
        """Review F01: without any one of the files, or with one that does not run, the page says so."""
        for name in TERM_JS:
            for how in ("missing", "broken"):
                with self.subTest(name=name, how=how):
                    out = self.boot(**{how: name})
                    self.assertIn("The Terminal page could not be opened: ", out.get("page", ""), out)
                    self.assertNotIn("Loading", out["page"])

    def test_term_split_boot_hooks_keep_their_names(self):
        self.assertEqual(sorted(run_node("return Object.keys(T);")), sorted(HOOKS))


# runs in the real page after its own scripts: opens the repo, then "+"; what it saw goes into #out
PROBE = """(() => {
  const errs = [], q = (s) => [...document.querySelectorAll(s)];
  document.addEventListener("securitypolicyviolation", (e) => errs.push("csp " + e.effectiveDirective));
  window.addEventListener("error", (e) => errs.push(String(e.message || "load error")), true);
  window.addEventListener("unhandledrejection", (e) => errs.push(String(e.reason)));
  const out = { errs };
  const steps = [
    () => { const a = q(".tlist a")[0]; if (!a) return false; out.repos = q(".tlist a").length; a.click(); return true; },
    () => { const p = q(".tplus")[0]; if (!p || p.disabled || !q(".tcard .xterm").length) return false;
      out.cards = q(".tcard .tt").map((e) => e.textContent); p.click(); return true; },
    () => { if (!q(".tmi").length) return false; out.menu = q(".tmi").map((b) => b.childNodes[0].textContent); return true; }];
  let n = 0;
  const go = () => {
    if (steps.length && steps[0]()) steps.shift();
    if (steps.length && n++ < 200) { setTimeout(go, 50); return; }
    const pre = document.createElement("pre");
    pre.id = "out"; pre.textContent = JSON.stringify(out); document.body.append(pre);
  };
  go();
})();
"""


@unittest.skipUnless(os.access(CHROME, os.X_OK), "Google Chrome not installed")
class TermSplitChrome(ServerBase):
    def test_term_split_boot_in_chrome_under_csp(self):
        shutil.rmtree(self.web)
        shutil.copytree(WEB, self.web)
        page = read("index.html")
        (self.web / "index.html").write_text(page.replace("</head>", '<script src="/web/probe.js" defer></script></head>'))
        (self.web / "probe.js").write_text(PROBE)
        prof = tempfile.mkdtemp(prefix="ccbridge-split-chrome-")
        self.addCleanup(shutil.rmtree, prof, True)
        p = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                            f"--user-data-dir={prof}", "--virtual-time-budget=12000", "--dump-dom",
                            f"{self.origin}/#/terminal?k={self.secret}"], capture_output=True, text=True, timeout=90)
        m = re.search(r'<pre id="out">([^<]*)</pre>', p.stdout)
        self.assertIsNotNone(m, p.stderr[-1500:])
        self.assertEqual(json.loads(html.unescape(m.group(1))),
                         {"errs": [], "repos": 1, "cards": ["repo · pane 1"],     # names.owner_label: no plan yet (P49 · T5)
                          "menu": ["Claude Code", "Terminal"]})


if __name__ == "__main__":
    unittest.main()

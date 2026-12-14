# -*- coding: utf-8 -*-
"""The Overview tab's page (ccbridge/web/overview_tab.js, docs/overview.md "Contract: web tab"): the pane on the left
(GET / POST /api/term/overview, pane "ov", opened on the first visit), the free column from the feed board.js reads
(GET /api/overview.json, ETag / 304): active cards, paused ones greyed with their reason, events newest first, severe
ones styled apart, every text as text; a 304 or an unchanged feed keeps the DOM; no inline script (CSP). Node with the
Terminal tab's fake DOM / server / WebSocket / xterm (tests/fixtures/webterm/harness.js); the board's loader for the
tab injected here, /api/term/overview answered by a fake of its own, the feed a route of the fake board server."""
import json
import os
import re
import unittest

from test_web_board import NODE, code_only, read
from test_web_terminal import run_node

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

OJS = """
  const O = require(%s);
  if (!B.createApp.overview) {                    // the board's loader for the tab (index.html's boot gives it)
    const made = B.createApp;
    B.createApp = (env) => made(Object.assign({}, env, {loadOverview: async () => O}));
    B.createApp.overview = true;
  }
  const NOW = Date.UTC(2026, 10, 27, 8, 0, 0) / 1000;   // the harness's clock day (12:00 UTC)
  const card = (o) => Object.assign({repo: "ccbridge", repo_key: "ccbridge", plan: "t1127-085000-plan-run-board", short: "P3",
    title: "Run board", owner: "ccbridge/p2", owner_pane: {repo_key: "ccbridge", pane: 2}, steps: {done: 3, total: 7},
    current: {id: "P4", title: "the page"}, next: "merge T2", waiting: "verify P4", updated: NOW, active: true, idle_reason: ""}, o);
  const ev = (o) => Object.assign({id: "x", ts: NOW, repo: "ccbridge", plan: "P3", kind: "step_closed", severity: "notable", text: "t"}, o);
  const FEED = {schema: "ccbridge.overview/1", generated: NOW, running: 2, kinds: [],
    cards: [card({}), card({repo: "mast", repo_key: "mast", plan: "t1127-090000-mast-plan", short: "P1", title: "<b>bold</b>",
              owner: "app:bob", owner_pane: null, steps: {done: 0, total: 0}, current: null, next: "", waiting: ""}),
            card({repo: "labhand", repo_key: "labhand", plan: "t1127-070000-lab-plan", short: "P2", title: "paused one",
              active: false, idle_reason: "owner gone (no status 40 min), no job"})],
    events: [ev({id: "a", ts: NOW - 600, kind: "merge_done", text: "ccbridge: P3 T2 merged into main"}),
             ev({id: "b", ts: NOW - 60, kind: "merge_conflict", severity: "severe", text: "mast: P1 T1 <script>x</script> conflict"}),
             ev({id: "c", ts: NOW - 3600, kind: "plan_started", text: "labhand: plan P2 started"})]};
  /** The Terminal harness's board, plus /api/term/overview (t.ov.state) and the feed route (t.feed(doc)). */
  async function boot(feed, opts) {
    const routes = {"/api/overview.json": {status: 200, body: feed}};
    const t = await H.boot(Object.assign({hash: "#/", routes}, opts || {}));
    t.ov = {state: "stopped", posts: []};
    const inner = t.ts.handle;
    t.ts.handle = async (p, o) => {
      if (p !== "/api/term/overview") return inner(p, o);
      const method = (o && o.method) || "GET", headers = (o && o.headers) || {}, body = o && o.body ? JSON.parse(o.body) : null;
      t.ts.log.push({method, path: p, token: headers["X-CCB-Token"] || null, body});
      const answer = (status, b) => ({status, headers: {get: () => null}, text: async () => JSON.stringify(b)});
      if (!t.ts.cookie) return answer(401, {error: "locked"});
      if (headers["X-CCB-Token"] !== t.ts.token) return answer(403, {error: "bad token"});
      if (method === "GET") return answer(200, {key: "ovkey", pane: "ov", state: t.ov.state, model: null, watch: false});
      t.ov.posts.push(body);
      if (body.op === "open") t.ov.state = "running";
      return answer(200, {pane: "ov", state: t.ov.state});
    };
    t.feed = (doc) => { t.srv.routes["/api/overview.json"] = {status: 200, body: doc}; };
    t.feeds = () => t.srv.log.filter((l) => l.path === "/api/overview.json");
    t.tabs = () => t.$("nav").childNodes.map((a) => [txt(a), a.getAttribute("href"), a.className]);
    t.col = () => t.page().byClass("ovfree")[0];
    return t;
  }
""" % json.dumps(os.path.join(ROOT, "ccbridge", "web", "overview_tab.js"))


class OverviewTabStatic(unittest.TestCase):
    def test_sinks_none_in_overview_tab_js(self):
        js = code_only(read("overview_tab.js"))
        for pat in [r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\s*\.\s*write", r"\beval\s*\(",
                    r"\bnew\s+Function\b", r"\bsetInterval\b", r"\.style\s*[.=\[]", r"\bimport\s*\(", r"\bon[a-z]+\s*=\s*",
                    r"\bhttps?://", r"\b(alert|confirm|prompt)\s*\(", r"\bfetch\s*\(", r"\blocalStorage\b", r"\bdocument\.cookie\b"]:
            self.assertIsNone(re.search(pat, js), "forbidden in overview_tab.js: " + pat)
        for arg in re.findall(r"setAttribute\(\s*([^,]+),", js):
            self.assertRegex(arg.strip(), r'^"(data-k|aria-label|href|title)"$')
        self.assertEqual(sorted(set(re.findall(r'api\("(GET|POST)", "([^"?]+)', js))),
                         [("GET", "/api/term/overview"), ("POST", "/api/term/overview")])

    def test_csp_index_links_files_no_inline_script(self):
        html = read("index.html")
        self.assertIn('<link rel="stylesheet" href="/web/overview_tab.css">', html)
        for body in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.I | re.S):
            self.assertEqual(body.strip(), "", "inline script body")
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html, re.I))
        css = read("overview_tab.css")
        for pat in (r"@import", r"url\(", r"https?://", r"expression\(", r"#[0-9a-fA-F]{3,8}\b"):
            self.assertIsNone(re.search(pat, css), "overview_tab.css: " + pat)
        board = code_only(read("board.js"))
        self.assertIn('"/web/overview_tab.js"', re.search(r"const ASSETS = (\[[^\]]*\]);", board).group(1))


class OverviewLayout(unittest.TestCase):
    @staticmethod
    def rule(css, sel):
        m = re.search(r"(?:^|\})\s*" + re.escape(sel) + r"\{([^}]*)\}", css, re.M)
        return m.group(1) if m else ""

    def test_overview_layout_fixed_height(self):
        css = read("overview_tab.css")
        grid = self.rule(css, ".overview")
        self.assertIn("height:calc(100vh - 140px)", grid)
        self.assertNotRegex(grid, r"(?<!-)min-height:calc")
        self.assertIn("min-height:0", self.rule(css, ".ovleft"))
        self.assertIn("min-height:0", self.rule(css, ".ovmain .tcard"))
        self.assertNotRegex(css, r"\.ovmain[^{]*\{[^}]*min-height:[1-9]")

    def test_overview_layout_right_column_scrolls(self):
        css = read("overview_tab.css")
        free = self.rule(css, ".ovfree")
        self.assertIn("overflow-y:auto", free)
        self.assertIn("min-height:0", free)

    def test_overview_layout_narrow_screen_typable_pane(self):
        css = read("overview_tab.css")
        m = re.search(r"@media \(max-width:900px\)\{(.*)\}\s*$", css, re.S)
        self.assertTrue(m)
        narrow = m.group(1)
        self.assertRegex(narrow, r"\.overview\{[^}]*height:auto")
        self.assertRegex(narrow, r"\.ovmain\{[^}]*height:\d+px")
        self.assertRegex(narrow, r"\.ovfree\{[^}]*overflow-y:visible")


@unittest.skipIf(NODE is None, "node not installed")
class OverviewTabUI(unittest.TestCase):
    def test_free_column_cards_paused_events_as_text(self):
        out = run_node(OJS + """
          const t = await boot(FEED);
          await t.go("#/overview");
          const col = t.col();
          const cardOf = (c) => ({cls: c.className, top: txt(c.byClass("ovtop")[0]),
            links: c.findAll((e) => e.tagName === "A").map((a) => [txt(a), a.getAttribute("href")]),
            bar: c.byClass("ovfill").map((b) => b.className), count: txt(c.byClass("ovcount")[0]),
            rows: ["ovidle", "ovcur", "ovnext", "ovwait"].map((k) => c.byClass(k).map(txt)[0] || null)});
          return {head: txt(col.byClass("ovfhead")[0]), active: col.byClass("ovcards")[0].byClass("ovcard").map(cardOf),
            paused: col.byClass("ovpaused")[0].byClass("ovcard").map(cardOf),
            events: col.byClass("ovev").map((e) => [e.className, txt(e.byClass("ovtime")[0]), txt(e.byClass("ovkind")[0]), txt(e.byClass("ovtext")[0])]),
            tags: col.findAll((e) => e.tagName === "B" || e.tagName === "SCRIPT").length};
        """)
        self.assertEqual(out["head"], "2 plans run · 1 paused")
        a, b = out["active"]
        self.assertEqual(a["cls"], "ovcard")
        self.assertEqual(a["links"], [["P3: Run board", "#/r/ccbridge/plan/t1127-085000-plan-run-board"],
                                      ["ccbridge/p2", "#/terminal/ccbridge"]])
        self.assertEqual((a["bar"], a["count"]), (["ovfill p40"], "3/7 steps"))
        self.assertEqual(a["rows"], [None, "Now: P4 · the page", "Next: merge T2", "Waiting: verify P4"])
        self.assertEqual(b["links"], [["P1: <b>bold</b>", "#/r/mast/plan/t1127-090000-mast-plan"]])   # app owner: no pane link
        self.assertEqual((b["count"], b["rows"]), ("no steps yet", [None, None, None, None]))
        self.assertEqual(len(out["paused"]), 1)
        p = out["paused"][0]
        self.assertEqual(p["cls"], "ovcard paused")
        self.assertEqual(p["rows"][0], "Paused: owner gone (no status 40 min), no job")
        self.assertEqual(out["events"], [
            ["ovev severe", "07:59", "merge_conflict", "mast: P1 T1 <script>x</script> conflict"],   # newest first
            ["ovev", "07:50", "merge_done", "ccbridge: P3 T2 merged into main"],
            ["ovev", "07:00", "plan_started", "labhand: plan P2 started"]])
        self.assertEqual(out["tags"], 0)                                               # text, never HTML

    def test_304_and_same_feed_keep_the_dom_a_change_redraws(self):
        out = run_node(OJS + """
          const t = await boot(FEED);
          await t.go("#/overview");
          const first = t.col().byClass("ovcard")[0];
          const n0 = t.feeds().length;
          await t.timers.fire(); await t.settle();
          const after304 = [t.feeds().length > n0, t.feeds().slice(-1)[0].inm !== null, t.col().byClass("ovcard")[0] === first];
          t.feed(Object.assign({}, FEED, {generated: NOW + 5}));                   // new text, same column
          await t.timers.fire(); await t.settle();
          const same = t.col().byClass("ovcard")[0] === first;
          t.feed(Object.assign({}, FEED, {running: 3, cards: FEED.cards.concat([card({plan: "t1127-095000-third", short: "P9"})])}));
          await t.timers.fire(); await t.settle();
          return {after304, same, redrawn: t.col().byClass("ovcard")[0] !== first, n: t.col().byClass("ovcards")[0].byClass("ovcard").length,
            tab: t.tabs()[1]};
        """)
        self.assertEqual(out["after304"], [True, True, True])
        self.assertTrue(out["same"])
        self.assertTrue(out["redrawn"])
        self.assertEqual(out["n"], 3)
        self.assertEqual(out["tab"], ["Overview3", "#/overview", "on hot"])

    def test_pane_opened_once_on_first_visit_and_socket_closed_on_leave(self):
        out = run_node(OJS + """
          const t = await boot(FEED);
          await t.go("#/overview");
          await t.openAll();
          const r = {posts: t.ov.posts.slice(), state: txt(t.page().byClass("ovstate")[0]),
            socks: t.WS.live().map((w) => w.url.split("?")[1]), card: t.page().byClass("ovmain")[0].byClass("tcard").length,
            buttons: t.page().byClass("ovmain")[0].findAll((e) => e.tagName === "BUTTON" && !/\\btk/.test(e.className)).map(txt)};
          const live = t.WS.live().slice();
          await t.go("#/terminal");
          r.left = live.every((w) => w.closedByClient);
          t.ov.state = "exited";
          await t.go("#/overview");
          r.again = [t.ov.posts.length, txt(t.page().byClass("ovstate")[0]), t.page().byClass("ovopen")[0].className];
          return r;
        """)
        self.assertEqual(out["posts"], [{"op": "open"}])
        self.assertEqual(out["state"], "running")
        self.assertEqual(out["socks"], ["repo=ovkey&pane=ov"])
        self.assertEqual(out["card"], 1)
        self.assertEqual(out["buttons"], ["Restart"])                              # no Start / Stop / close
        self.assertTrue(out["left"])
        self.assertEqual(out["again"], [1, "exited", "tb ovopen"])                 # opened once; Open offered after

    def test_feed_poll_stops_while_page_hidden(self):
        out = run_node(OJS + """
          const t = await boot(FEED);
          await t.go("#/overview");
          await t.timers.fire(); await t.settle();
          const a = t.feeds().length;
          t.doc.hidden = true; t.doc.dispatch("visibilitychange");
          const timers = t.timers.delays();
          for (let i = 0; i < 4; i++) { await t.timers.fire(); await t.settle(); }
          await t.go("#/r/ccbridge"); await t.go("#/overview");    // a route change while hidden asks nothing either
          const hidden = t.feeds().length - a;
          t.doc.hidden = false; t.doc.dispatch("visibilitychange"); await t.settle();
          return {timers, hidden, back: t.feeds().length - a - hidden};
        """)
        self.assertEqual(out["timers"], [])                                   # no feed (or other) timer while hidden
        self.assertEqual(out["hidden"], 0)
        self.assertEqual(out["back"], 1)                                      # one fetch at once when shown again

    def test_plan_link_reaches_adopted_run(self):
        """An adopted plan run (`plan new --run <root>/<name>`): runs.json knows it by the folder name, the feed's
        `run`; the card links there, and the board's route names that run. No `run` (an older feed): the task id."""
        out = run_node(OJS + """
          const adopted = card({plan: "t1127-085000-adopted", run: "adopted-run"});
          const t = await boot(Object.assign({}, FEED, {cards: [adopted, card({repo: "mast", plan: "t1127-090000-x"}),
            card({repo: "lab", plan: "t1127-090100-y", run: "../bad"})]}));
          await t.go("#/overview");
          const hrefs = t.col().byClass("ovplan").map((a) => a.getAttribute("href"));
          const r = B.parseRoute(hrefs[0]);
          return {hrefs, route: [r.view, r.project, r.id]};
        """)
        self.assertEqual(out["hrefs"], ["#/r/ccbridge/plan/adopted-run", "#/r/mast/plan/t1127-090000-x",
                                        "#/r/lab/plan/t1127-090100-y"])
        self.assertEqual(out["route"], ["plan", "ccbridge", "adopted-run"])


if __name__ == "__main__":
    unittest.main()

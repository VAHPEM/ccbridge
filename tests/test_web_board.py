# -*- coding: utf-8 -*-
"""The run board page (ccbridge/web/): static CSP / sink checks on the three files, and node-driven tests of
board.js's pure logic and of the app itself (fake DOM, fake server, fake timers in tests/fixtures/webboard/harness.js)
against Contract B v2 fixtures (tests/fixtures/webboard/make_fixtures.py writes them)."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "ccbridge", "web")
FIX = os.path.join(ROOT, "tests", "fixtures", "webboard")
HARNESS = os.path.join(FIX, "harness.js")
PLAN = "t1127-085000-plan-run-board"
PAGE = "t1127-090533-ccbridge-run-board-page"
API = "t1127-090504-ccbridge-run-board-api"
BEACON = "t1127-090510-beacon-graph-json"
INFER = "t1127-093000-ccbridge-board-css-polish"
NOPLAN = "t1126-020200-ccbridge-2"
PAGE_URL = "#/r/ccbridge/run/" + PAGE
PLAN_URL = "#/r/ccbridge/plan/" + PLAN


def read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


def node_bin():
    found = shutil.which("node")
    if found:
        return found
    return "/usr/local/bin/node" if os.path.exists("/usr/local/bin/node") else None


NODE = node_bin()
# the board's scripts in load order: index.html lists exactly these
BOARD_JS = ["board_base.js", "board_data.js", "board_model.js", "board_core.js", "board_parts.js", "board_repo_dialog.js", "control.js", "devices.js", "board_repo.js",
            "board_plan.js", "board_dialog.js", "machine_live.js", "home_model.js", "home.js", "board.js"]
# the Terminal tab's parts in load order: board.js loads term.js on the tab's first visit, which loads these
# add-ons among BOARD_JS: listed and small like the board's files, but the board boots without them (board.js uses
# window.ccbControl only when present): control.js is the header's Stop all / Restart all on every tab
ADDON_JS = ["control.js", "devices.js", "machine_live.js", "home_model.js", "home.js"]
TERM_PARTS = ["term_base.js", "term_core.js", "term_menu.js", "term_repos.js", "term_top.js", "term_conn.js", "term_keys.js", "term_touch.js",
              "term_card.js", "term_poll.js"]
TERM_JS = TERM_PARTS + ["term.js"]


def code_only(js):
    """board.js without // and /* */ comments (string contents kept; good enough for these regexes)."""
    js = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", js)


def board_src():
    """The source of all the board's scripts as one text: what the static checks read."""
    return "\n".join(read(n) for n in BOARD_JS)


def term_src():
    """The source of all the Terminal tab's scripts as one text."""
    return "\n".join(read(n) for n in TERM_JS)


def run_node(body, timeout=60, tz="UTC"):
    """Run an async JS body with H = harness and B = board.js (TZ=`tz`); the body returns a JSON-able value."""
    script = ("const H = require(%s); const B = H.board;\n(async () => {\n%s\n})().then("
              "(v) => { process.stdout.write(JSON.stringify(v === undefined ? null : v)); },"
              "(e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });\n") % (json.dumps(HARNESS), body)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "t.js")
        with open(path, "w", encoding="utf-8") as f:
            f.write(script)
        env = dict(os.environ, TZ=tz)
        p = subprocess.run([NODE, path], capture_output=True, text=True, timeout=timeout, cwd=d, env=env)
    if p.returncode != 0:
        raise AssertionError("node failed:\n" + p.stderr[-3000:])
    return json.loads(p.stdout)


# JS helpers shared by the app tests (prepended to their bodies)
JS = """
const txt = (e) => (e ? e.textContent : null);
const cls = (root, c) => root.byClass(c);
const hrefs = (root) => root.findAll((e) => e.tagName === "A" && e.getAttribute("href")).map((a) => a.getAttribute("href"));
"""


def app(body, **kw):
    return run_node(JS + body, **kw)


# ---------------------------------------------------------------------------------------------- static checks
class CspStatic(unittest.TestCase):
    def test_csp_files_exist(self):
        for name in ["index.html", "board.css"] + BOARD_JS:
            self.assertTrue(os.path.isfile(os.path.join(WEB, name)), name)
            self.assertRegex(name, r"^[a-z0-9_-]+\.(html|js|css|svg)$")   # servable under /web/<name>

    def test_sink_none_in_board_js(self):
        js = code_only(board_src())
        forbidden = [r"\binnerHTML\b", r"\bouterHTML\b", r"\binsertAdjacentHTML\b", r"\bdocument\s*\.\s*write",
                     r"\beval\s*\(", r"\bnew\s+Function\b", r"\bFunction\s*\(", r"set(Timeout|Interval)\s*\(\s*[\"'`]",
                     r"\bsetInterval\b", r"\bcreateContextualFragment\b", r"\bDOMParser\b",
                     r"\bsrcdoc\b", r"\bimport\s*\(", r"\bwindow\.open\b", r"\blocation\s*\.\s*(href|assign|replace)\b",
                     r"\blocation\s*=", r"\bon[a-z]+\s*=\s*", r"\bsetAttributeNS\b", r"\bcssText\b"]
        for pat in forbidden:
            self.assertIsNone(re.search(pat, js), "forbidden in board.js: " + pat)
        # Home alone draws: SVG elements by a fixed name, and positions as percentages (never a text of the data)
        rest = code_only(board_src().replace(read("home.js"), ""))
        for pat in (r"\.style\s*[.=\[]", r"\bcreateElementNS\b", r"\bhttps?://"):
            self.assertIsNone(re.search(pat, rest), "forbidden outside home.js: " + pat)
        home = code_only(read("home.js"))
        self.assertEqual(re.findall(r"\bhttps?://[^\"]*", home), ["http://www.w3.org/2000/svg"])
        self.assertEqual(set(re.findall(r"createElementNS\(([^)]*)\)", home)), {"SVG, tag"})
        self.assertLessEqual(set(re.findall(r'\bsvg\(("?\w+"?)', home)), {"tag", '"svg"', '"path"'})
        for m in re.finditer(r"\.style\s*(.{0,40})", home):
            self.assertRegex(m.group(1), r'^\.(?:(?:left|width) = (?:pc\(|"max\(4px, " \+ pc\()|setProperty\("--(?:n|x)", )')

    def test_sink_setattribute_fixed_names(self):
        js = code_only(board_src())
        calls = re.findall(r"setAttribute\(\s*([^,]+),", js)
        self.assertTrue(calls)
        # one exception: the DOM patcher copies attributes by name, the names taken from the literal MORPH_ATTRS list
        self.assertEqual([c for c in calls if c.strip() == "name"], ["name"])
        self.assertIn("for (const name of MORPH_ATTRS) {", js)
        names = json.loads(re.search(r"const MORPH_ATTRS = (\[[^\]]*\]);", js).group(1).replace("\n", ""))
        for n in names:
            self.assertRegex(n, r"^[a-z-]+$")
            self.assertFalse(n.startswith("on") or n in ("style", "srcdoc", "src", "id"), n)
        # and Home's `attr(element, {literal names})`: every name in the literals is a harmless one
        self.assertEqual([c for c in calls if c.strip() == "k"], ["k"])
        self.assertIn("for (const k of Object.keys(o)) if (o[k] !== null) e.setAttribute(k, o[k]);", read("home.js"))
        used = set(re.findall(r'[{,]\s*"?([a-zA-Z-]+)"?: ', " ".join(re.findall(r"(?:attr|svg)\(.*", code_only(read("home.js"))))))
        self.assertIn("aria-label", used)
        self.assertEqual([n for n in used if n.lower().startswith("on") or n in ("style", "src", "srcdoc", "href")], [])
        calls = [c for c in calls if c.strip() not in ("name", "k")]
        for arg in calls:
            m = re.fullmatch(r'"([a-z-]+)"', arg.strip())
            self.assertIsNotNone(m, "setAttribute with a non-literal name: " + arg)
            self.assertFalse(m.group(1).startswith("on") or m.group(1) in ("style", "srcdoc", "src"), m.group(1))
        # href is set in one place of the board and one of Home, behind safeHref (fixed shape: "#/..." routes only)
        self.assertEqual(re.findall(r'setAttribute\("href",\s*([^)]+)\)', js), ["href", "href"])
        self.assertIn('if (safeHref(href)) a.setAttribute("href", href);', code_only(read("home.js")))
        self.assertIn('if (safeHref(href)) a.setAttribute("href", href);', js)

    def test_csp_index_html_no_inline(self):
        html = read("index.html")
        self.assertIsNone(re.search(r"<style", html, re.I))
        self.assertIsNone(re.search(r"\son[a-z]+\s*=", html, re.I))
        self.assertIsNone(re.search(r"\sstyle\s*=", html, re.I))
        scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.I | re.S)
        self.assertEqual(len(scripts), len(BOARD_JS))
        for attrs, body in scripts:
            self.assertEqual(body.strip(), "", "inline script body")
        refs = re.findall(r"\s(?:src|href)\s*=\s*\"([^\"]*)\"", html, re.I)
        self.assertEqual(sorted(refs), sorted(["/web/board.css", "/web/eureka_tab.css", "/web/shell.css", "/web/mobile.css",
                                               "/web/manifest.webmanifest", "/web/apple-touch-icon.png"] + ["/web/" + n for n in BOARD_JS]))
        self.assertIsNone(re.search(r"(https?:)?//[a-z]", html, re.I))
        self.assertIsNone(re.search(r"javascript:", html, re.I))
        self.assertIsNone(re.search(r"<svg|<img", html, re.I))

    def test_csp_css_no_external(self):
        css = read("board.css")
        for pat in (r"@import", r"@font-face", r"url\(", r"https?://", r"expression\("):
            self.assertIsNone(re.search(pat, css, re.I), pat)
        for color in ("#0d1117", "#161b22", "#30363d", "#e6edf3", "#7d8590", "#d29922", "#3fb950", "#a371f7", "#f85149"):
            self.assertIn(color, css, "mockup v3 palette: " + color)

    def test_csp_fetch_only_api(self):
        js = code_only(board_src())
        sites = re.findall(r"\bfetch\s*\(([^,)]*)", js)
        self.assertEqual(sites, ["path", "liveUrl(", "job.url("], "fetchJSON's env.fetch(path, ...), the live numbers and Home's two polls")
        self.assertIn('const URL_ = "/api/machine-live.json";', js)
        self.assertEqual(re.findall(r"\burl: \(\) => ([^,]+),", js), ['"/api/home.json"', '"/api/machine.json?range=" + S.range'])
        self.assertIn('if (!isStr(path) || !path.startsWith("/api/")) throw', js)
        self.assertIn("window.fetch.bind(window)", js)
        for arg in re.findall(r"\bfetchJSON\(([^)]*)\)", js):
            arg = arg.strip()
            if arg == "path" or arg.startswith("path,"):
                continue                       # the definition and pollGraph's path = runApi(id)
            self.assertRegex(arg, r'^"/api/[a-z.]+"$')
        self.assertIn("const path = runApi(id);", js)

    def test_csp_ids_used_exist_in_index(self):
        js = board_src()
        html = read("index.html")
        used = set(re.findall(r'\$\("([a-z-]+)"\)', js))
        self.assertTrue(used)
        for i in used:
            self.assertRegex(html, r'\sid="%s"' % re.escape(i), i)
        with open(HARNESS, encoding="utf-8") as f:
            harness_ids = set(json.loads(re.search(r"const IDS = (\[.*?\]);", f.read(), re.S).group(1).replace("\n", "")))
        self.assertEqual(used, harness_ids)

    def test_csp_fixtures_follow_contract_b_v2(self):
        with open(os.path.join(FIX, "runs.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["schema"], "ccbridge.runs/2")
        self.assertEqual(set(doc), {"schema", "generated", "slots", "repos", "runs", "needs", "usage"})
        run_keys = {"id", "kind", "title", "status", "open", "project", "repo", "worktree", "labels", "plan", "inferred_plan",
                    "links", "done", "total", "q", "v", "p", "job", "ctx", "queued_reason", "created", "updated", "finished",
                    "duration_s", "graph", "data", "tokens"}
        for r in doc["runs"]:
            self.assertEqual(set(r), run_keys, r["id"])
        finished = [r for r in doc["runs"] if not r["open"]]
        self.assertGreaterEqual(len(finished), 60)
        self.assertGreaterEqual(len({r["project"] for r in doc["runs"]}), 3)
        self.assertIn("review", {r["kind"] for r in doc["runs"]})
        self.assertTrue(any(r["inferred_plan"] == PLAN for r in doc["runs"]))
        for x in doc["repos"]:
            self.assertEqual(set(x), {"project", "repo", "runs", "running", "needs", "waiting_on_orchestrator", "updated",
                                      "active_plans", "last_run", "activity", "tokens", "tokens_7d", "tokens_24h",
                                      "alerts"})
            self.assertEqual(len(x["activity"]), 14)
        for n in doc["needs"]:
            self.assertEqual(set(n), {"run", "project", "kind", "node", "text", "who"})
        with open(os.path.join(FIX, "task_graph.json"), encoding="utf-8") as f:
            g = json.load(f)
        self.assertEqual(g["schema"], "beacon.graph/1")
        self.assertTrue(any(e["truncated"] for n in g["nodes"] for e in n["evidence"]))
        self.assertTrue(g["events"] and g["stops"] and g["questions"])


@unittest.skipIf(NODE is None, "node not installed")
class NodeCheck(unittest.TestCase):
    def test_node_check_syntax(self):
        for name in BOARD_JS:
            p = subprocess.run([NODE, "--check", os.path.join(WEB, name)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)


# ---------------------------------------------------------------------------------------------- pure logic
@unittest.skipIf(NODE is None, "node not installed")
class Logic(unittest.TestCase):
    def test_sink_v3_id_validation(self):
        out = run_node("""
          const ids = ["t1127-090533-a.b_c", "a", "A".repeat(128), "A".repeat(129), "../x", ".hidden", "-x", "a/b",
                       "a b", "a%2e", "", null, 5, "javascript:alert(1)", "x\\n"];
          const pids = ["P1", "P1.S2.A3", "p.1", "P-1", "P1/..", "", "P".repeat(64), "P".repeat(65), "<b>"];
          const projs = ["mast", "my repo", "a.b", "", ".", "..", "a/b", "a\\\\b", "x\\u0000", "P".repeat(129)];
          return {runs: ids.map(B.validRunId), probs: pids.map(B.validProblemId), projs: projs.map(B.validProject),
                  api: [B.runApi("t1.x"), B.runApi("../etc"), typeof B.graphHref],
                  href: ["#/r/a%20b/run/t1?p=P1", "/t1/graph.html", "javascript:alert(1)", "#/\\"x", "//evil/x", "/a/b/graph.html",
                         "#/r/x y"].map(B.safeHref),
                  route: B.routeHash({view: "run", project: "my repo", id: "../x"})};
        """)
        self.assertEqual(out["runs"], [True, True, True, False, False, False, False, False, False, False, False,
                                       False, False, False, False])
        self.assertEqual(out["probs"], [True, True, True, False, False, False, True, False, False])
        self.assertEqual(out["projs"], [True, True, True, False, False, False, False, False, False, False])
        self.assertEqual(out["api"], ["/api/run/t1.x.json", None, "undefined"])
        self.assertEqual(out["href"], [True, False, False, False, False, False, False])  # no graph.html links (R3g)
        self.assertEqual(out["route"], "#/r/my%20repo")

    def test_v3_normalize_runs(self):
        out = run_node("""
          const n = B.normalizeRuns(H.fixture("runs.json"));
          const bad = [null, [], {}, {runs: "x"}, "str"].map((d) => { try { B.normalizeRuns(d); return "ok"; } catch (e) { return "threw"; } });
          const minimal = B.normalizeRuns({runs: [{id: "t1", kind: "weird", labels: ["a", 5, "x".repeat(41)], project: "a/b",
                                                   plan: "p1", inferred_plan: "p2"}]});
          const many = B.normalizeRuns({runs: Array.from({length: 5100}, (_, i) => ({id: "t" + i}))}).runs.length;
          const created = n.runs.map((r) => Date.parse(r.created));
          return {ids: n.runs.map((r) => r.id), sorted: created.every((t, i) => i === 0 || created[i - 1] >= t),
                  repos: n.repos.map((x) => x.project), needs: n.needs.map((x) => x.run), slots: n.slots, bad,
                  m: minimal.runs[0], derived: minimal.repos, many,
                  plan: n.runs.find((r) => r.id === %s).links};
        """ % json.dumps(PLAN))
        self.assertNotIn("../etc/passwd", out["ids"])
        self.assertNotIn("javascript:alert(1)", out["ids"])
        self.assertEqual(len(out["ids"]), 116)
        self.assertTrue(out["sorted"])
        self.assertEqual(out["repos"], ["ccbridge", "mast", "labhand", "trafficforge", "wb-tmp", "scratch-probe", "other"])
        self.assertNotIn("../x", out["needs"])
        self.assertEqual(len(out["needs"]), 2)               # Ve's decisions only; Claude's four go to `handling`
        self.assertEqual(out["slots"], {"running": 4, "max": 8})
        self.assertEqual(out["bad"], ["threw"] * 5)
        m = out["m"]
        self.assertEqual((m["kind"], m["status"], m["open"], m["project"], m["labels"], m["plan"], m["inferred_plan"], m["job"]),
                         ("task", "unknown", True, "other", ["a"], "p1", None, None))
        self.assertEqual([x["project"] for x in out["derived"]], ["other"])
        self.assertEqual(out["many"], 5000)
        self.assertEqual(sorted(out["plan"]), ["P1", "P2", "P3", "P4"])

    def test_v3_icons_and_words(self):
        out = run_node("""
          const st = ["done", "running", "in_progress", "queued", "needs_orchestrator", "pending_verification", "proposed",
                      "failed", "dead_end", "abandoned", "superseded", "todo", "plan", "<b>x</b>", null];
          const n = (kind, status) => B.nodeWord({kind, status});
          return {ic: st.map(B.iconClass),
                  words: [n("problem", "done"), n("solution", "done"), n("problem", "pending_verification"),
                          n("approach", "dead_end"), n("problem", "<b>odd_x</b>"), n("problem", "")],
                  runIcon: [B.runIcon({kind: "plan", open: true, status: "plan"}), B.runIcon({kind: "plan", open: false, status: "done"}),
                            B.runIcon({kind: "task", status: "needs_orchestrator", job: {state: "running"}})]};
        """)
        self.assertEqual(out["ic"], ["i-ok", "i-run", "i-run", "i-queue", "i-need", "i-need", "i-need", "i-bad", "i-bad",
                                     "i-skip", "i-skip", "i-todo", "i-todo", "i-todo", "i-todo"])
        self.assertEqual(out["words"], ["verified", "done", "awaiting verification", "dead end", "<b>odd x</b>", "unknown"])
        self.assertEqual(out["runIcon"], ["i-run", "i-ok", "i-run"])

    def test_v3_strip_title_and_wave(self):
        out = run_node("""
          const ts = ["P1: wave 2: do x", "p12 : WAVE 3 : y", "P3: plain", "wave 1: z", "no prefix", "P4:", "", null,
                      "P5: wave two: q"];
          return {strip: ts.map(B.stripTitle), wave: ts.map(B.parseWave)};
        """)
        self.assertEqual(out["strip"], ["do x", "y", "plain", "z", "no prefix", "P4:", "", "", "wave two: q"])
        self.assertEqual(out["wave"], [2, 3, None, None, None, None, None, None, None])

    def test_v3_wave_columns(self):
        out = run_node("""
          const n = B.normalizeRuns(H.fixture("runs.json"));
          const plan = n.runs.find((r) => r.id === %s);
          const g = B.normalizeGraph(H.fixture("plan_graph.json"));
          const cols = B.waveColumns(plan, g, n.runs);
          const g2 = B.normalizeGraph({nodes: [{id: "P1", kind: "problem", title: "no wave here", status: "todo"}]});
          return {labels: cols.map((c) => c.label),
                  steps: cols.map((c) => c.steps.map((s) => [s.pid, s.taskId, s.task ? s.task.status : null])),
                  loose: cols.map((c) => c.tasks.map((t) => t.id)),
                  nowave: B.waveColumns(Object.assign({}, plan, {links: {}}), g2, []).map((c) => c.label),
                  empty: B.waveColumns(plan, B.normalizeGraph(null), n.runs).map((c) => c.label),
                  unlinked: B.unlinkedTasks(plan, n.runs).map((t) => t.id)};
        """ % json.dumps(PLAN))
        self.assertEqual(out["labels"], ["Wave 1", "Wave 2", "Wave 3"])
        self.assertEqual(out["steps"][0], [["P1", API, "running"], ["P2", PAGE, "running"], ["P3", BEACON, "done"]])
        self.assertEqual([s[0] for s in out["steps"][1]], ["P4", "P5"])
        self.assertEqual(out["steps"][1][1], ["P5", None, None])
        self.assertEqual(out["loose"], [[], [], []])
        self.assertEqual(out["nowave"], ["No wave"])
        self.assertEqual(out["empty"], [])
        self.assertEqual(out["unlinked"], [INFER])

    def test_v3_repo_runs_filters(self):
        out = run_node("""
          const n = B.normalizeRuns(H.fixture("runs.json"));
          const R = (q) => B.repoRuns(n.runs, n.needs, B.parseRoute("#/r/ccbridge?" + q)).length;
          const ids = (q) => B.repoRuns(n.runs, n.needs, B.parseRoute("#/r/ccbridge?" + q)).map((r) => r.id);
          return {all: R(""), running: R("side=running"), needs: ids("side=needs"), noplan: R("side=noplan"),
                  done: R("status=done"), review: R("kind=review"), plan: ids("plan=%s"), none: R("plan=none"),
                  q: ids("q=board%%20polish"), qstatus: R("q=queued"), counts: B.sideCounts(n.runs, n.needs, "ccbridge", n.handling),
                  other: B.repoRuns(n.runs, n.needs, B.parseRoute("#/r/nope")).length};
        """ % PLAN)
        self.assertEqual(out["all"], 63)
        self.assertEqual(out["running"], 3)
        self.assertEqual(sorted(out["needs"]), sorted([PAGE, "t1127-101500-review-run-board-api"]))
        self.assertEqual(out["noplan"], 58)
        self.assertEqual(out["none"], 58)
        self.assertGreater(out["done"], 40)
        self.assertGreater(out["review"], 3)
        self.assertEqual(len(out["plan"]), 5)            # the plan itself + its 4 ccbridge tasks (incl. the inferred one)
        self.assertIn(INFER, out["plan"])
        self.assertEqual(out["q"], [INFER])
        self.assertEqual(out["qstatus"], 1)
        self.assertEqual(out["counts"], {"all": 63, "running": 3, "needs": 2, "noplan": 58, "plans": 1, "needItems": 2,
                                         "claude": 2})
        self.assertEqual(out["other"], 0)

    def test_v3_route_parse_serialize(self):
        out = run_node("""
          const P = (h) => { const r = B.parseRoute(h); return [r.view, r.project, r.id, r.tab, r.p, r.status, r.kind, r.plan, r.side, r.q]; };
          const hs = ["", "#", "#/plans", "#/r/mast", "#/r/mast/plans", "#/r/mast/needs", "#/r/mast/plan/t1", "#/r/mast/plan/t1/timeline",
                      "#/r/mast/plan/t1/checklist", "#/r/mast/run/t1", "#/r/mast/run/t1/timeline?p=P1.S2",
                      "#/r/mast?status=done&kind=review&plan=none&side=running&q=a%20b",
                      "#/r/my%20repo/run/t2", "#/r/..%2f/run/t1", "#/r/mast/run/..%2fx", "#/r/mast/run/t1?p=%3Cb%3E&kind=evil&side=x",
                      "#/r/%E0%A4%A", "#run=t1&p=P2", "#run=../x", "#/r/mast/bogus"];
          const rt = ["#/plans", "#/r/mast", "#/r/mast/plans", "#/r/mast/plan/t1/timeline", "#/r/mast/run/t1?p=P1.S2",
                      "#/r/mast?status=done&kind=review&plan=none&side=running&q=a%20b", "#/r/my%20repo/run/t2", "#/plans?q=x", "#/plans?kind=task&side=all&q=x"];
          return {p: hs.map(P), rt: rt.map((h) => B.routeHash(B.parseRoute(h))),
                  run: [B.runRoute({kind: "plan", project: "mast", id: "t1"}), B.runRoute({kind: "review", project: "mast", id: "t2"}, "P3")]};
        """)
        p = out["p"]
        home = ["home", None, None, "", None, "", "", "", "all", ""]
        self.assertEqual(p[0], home)
        self.assertEqual(p[1], home)
        self.assertEqual(p[2], ["plans"] + home[1:8] + ["noplan", ""])       # its list starts with the runs without a plan
        self.assertEqual(p[3][:4], ["repo", "mast", None, "runs"])
        self.assertEqual(p[4][3], "plans")
        self.assertEqual(p[5][3], "needs")
        self.assertEqual(p[6][:4], ["plan", "mast", "t1", "summary"])
        self.assertEqual(p[7][3], "timeline")
        self.assertEqual(p[8][3], "checklist")
        self.assertEqual(p[9][:4], ["run", "mast", "t1", "steps"])
        self.assertEqual(p[10][3:5], ["timeline", "P1.S2"])
        self.assertEqual(p[11][5:], ["done", "review", "none", "running", "a b"])
        self.assertEqual(p[12][:3], ["run", "my repo", "t2"])
        self.assertEqual(p[13][0], "home")                 # "../" project
        self.assertEqual(p[14][:3], ["repo", "mast", None])  # bad run id
        self.assertEqual(p[15][4:9], [None, "", "", "", "all"])
        self.assertEqual(p[16][0], "home")                 # bad percent-encoding
        self.assertEqual(p[17][:5], ["legacy", None, "t1", "", "P2"])
        self.assertEqual(p[18][0], "home")
        self.assertEqual(p[19][:4], ["repo", "mast", None, "runs"])
        self.assertEqual(out["rt"], ["#/plans", "#/r/mast", "#/r/mast/plans", "#/r/mast/plan/t1/timeline", "#/r/mast/run/t1?p=P1.S2",
                                     "#/r/mast?status=done&kind=review&plan=none&side=running&q=a%20b", "#/r/my%20repo/run/t2", "#/plans?q=x", "#/plans?kind=task&side=all&q=x"])
        self.assertEqual(out["run"], ["#/r/mast/plan/t1", "#/r/mast/run/t2?p=P3"])

    def test_v3_formatting(self):
        out = run_node("""
          const now = Date.UTC(2026, 10, 27, 12, 0, 0);
          const iso = (d, h, m) => new Date(Date.UTC(2026, 10, 27 - d, h, m)).toISOString();
          return {dur: [0, 59, 60, 3659, 3661, 86399, 90000, null, -5, "x"].map(B.fmtDur),
                  when: [iso(0, 8, 48), iso(1, 23, 0), iso(9, 1, 2), "2025-03-04T00:00:00Z", "", "junk"].map((x) => B.fmtWhen(x, now)),
                  ago: [iso(0, 11, 59), iso(0, 11, 58), iso(0, 9, 0), iso(1, 9, 0), iso(4, 9, 0), iso(30, 9, 0), ""].map((x) => B.fmtAgo(x, now)),
                  ctx: [0, 999, 1000, 138400, 1250000, null].map(B.fmtCtx),
                  spark: [B.sparkLevels([0, 1, 2, 5, 10, 0, 0, 0, 0, 0, 0, 0, 0, 3]), B.sparkLevels(new Array(14).fill(0))],
                  home: [B.shortHome("/Users/ve/ccbridge"), B.shortHome("/home/x/r"), B.shortHome("/opt/r")],
                  tab: [B.tabTitle([]), B.tabTitle([1, 2, 3])],
                  prog: [B.progressText({done: 2, total: 7}, "steps"), B.progressText({done: null, total: 3}, "problems"),
                         B.progressText({done: 1, total: null}, "steps")]};
        """)
        self.assertEqual(out["dur"], ["0s", "59s", "1m", "1h 00m", "1h 01m", "23h 59m", "1d 1h", "", "", ""])
        self.assertEqual(out["when"], ["today 08:48", "yesterday 23:00", "Nov 18", "Mar 4 2025", "", ""])
        self.assertEqual(out["ago"], ["1 min ago", "2 min ago", "3 h ago", "yesterday", "4 days ago", "Oct 28", ""])
        self.assertEqual(out["ctx"], ["0", "999", "1k", "138k", "1.3M", ""])
        self.assertEqual(out["spark"][0], [0, 1, 2, 5, 10, 0, 0, 0, 0, 0, 0, 0, 0, 3])
        self.assertEqual(out["spark"][1], [0] * 14)
        self.assertEqual(out["home"], ["~/ccbridge", "~/r", "/opt/r"])
        self.assertEqual(out["tab"], ["ccbridge", "(3) ccbridge"])
        self.assertEqual(out["prog"], ["2 of 7 steps", "0 of 3 problems", ""])

    def test_task_details_node_log(self):
        out = run_node("""
          const g = B.normalizeGraph(H.fixture("task_graph.json"));
          const node = (id) => g.nodes.find((n) => n.id === id);
          const now = Date.UTC(2026, 10, 27, 12, 0, 0);
          const lines = (id) => B.nodeLog(g, node(id)).map((l) => [l.k, l.t]);
          const tl = B.timelineItems(g);
          return {p1: lines("P1"), s1: lines("P1.S1"), s2: lines("P1.S2"), p2: lines("P2"),
                  ev: B.nodeLog(g, node("P1")).filter((l) => l.k === "evidence").map((l) => [l.ev.id, l.ev.truncated, l.ev.content.length]),
                  dec: B.nodeDecisions(g, "P1", now).map((l) => l.t),
                  tl: tl.map((x) => [x.type, x.op || x.verdict || x.kind]),
                  sorted: tl.filter((x) => x.ts !== null).every((x, i, a) => i === 0 || a[i - 1].ts <= x.ts),
                  bare: B.normalizeGraph({nodes: [{id: "P1"}, {id: 5}, {id: "X", parent: "X"}], events: [{}], stops: "x"})};
        """)
        p1 = out["p1"]
        self.assertEqual(p1[0], ["note", "note: the four v3 views"])
        self.assertEqual(p1[1], ["reason", "verify: exit 0; its output (last lines):"])
        self.assertEqual(p1[2], ["reason", "  39 passed in 0.99s"])
        self.assertEqual(p1[3], ["candidate", "candidate: Run board page in ccbridge/web/"])
        self.assertEqual(p1[4], ["evidence", "evidence #1 output Page implemented + tests"])
        self.assertEqual(p1[5], ["evidence", "evidence #2 note <img src=x onerror=alert(1)>"])
        self.assertEqual(out["ev"][0][:2], [1, True])
        self.assertGreater(out["ev"][0][2], 1000)
        self.assertIn(["question", "question #4 (approach_choice): fake DOM or jsdom? <b>x</b>"], out["s1"])
        self.assertEqual(out["s2"], [["reason", "reason: no npm allowed"], ["assumption", "assumption: npm may be used"]])
        self.assertIn(["candidate", "candidate: all sinks gone; tests -k csp pass"], out["p2"])
        self.assertEqual(out["dec"], ["today 09:05 orchestrator add_node lead — from spec",
                                      "today 10:30 worker propose_done proposed — Run board page",
                                      "today 10:31 beacon verify accepted — exit 0"])
        self.assertEqual([x[0] for x in out["tl"]], ["event"] * 4 + ["stop"] + ["event"] * 2 + ["question"])
        self.assertTrue(out["sorted"])
        b = out["bare"]
        self.assertEqual([n["id"] for n in b["nodes"]], ["P1", "X"])
        self.assertIsNone(b["nodes"][1]["parent"])           # a self-parent is dropped
        self.assertEqual((b["nodes"][0]["status"], b["nodes"][0]["evidence"], b["stops"]), ("unknown", [], []))
        self.assertEqual(b["events"][0]["actor"], "beacon")


# ---------------------------------------------------------------------------------------------- the app
@unittest.skipIf(NODE is None, "node not installed")
class App(unittest.TestCase):
    def test_v3_home(self):
        out = app("""
          const t = await H.boot();
          const page = t.$("page");
          const repos = cls(page, "repo");
          return {cls: page.className, crumb: txt(t.$("crumb")), nav: txt(t.$("nav")), tab: t.doc.title,
                  names: repos.map((r) => txt(r.findAll((e) => e.tagName === "H3")[0])),
                  line0: txt(repos[0].findAll((e) => e.tagName === "P")[0]), meta0: txt(cls(repos[0], "m")[0]),
                  line2: txt(repos[2].findAll((e) => e.tagName === "P")[0]),
                  bars: cls(repos[0], "spark")[0].childNodes.map((i) => i.className),
                  needs: cls(page, "nrow").map((a) => [txt(cls(a, "tt")[0]), a.getAttribute("href")]),
                  live: cls(page, "lrow").map((a) => txt(a)), slots: txt(page).includes("4 of 8 slots"),
                  hrefs: hrefs(page).slice(0, 3), owner: txt(page).includes("VAHPEM"),
                  paths: t.srv.log.map((l) => l.path)};
        """)
        self.assertEqual(out["cls"], "dash")
        self.assertEqual(out["crumb"], "Plans")
        self.assertEqual(out["nav"], "HomePlans2TerminalEurekaMapMachine")   # the Terminal tab (T3) next to Repositories
        self.assertEqual(out["tab"], "(2) ccbridge")
        self.assertEqual(out["names"], ["ccbridge2 need youburning fast", "mast", "labhandlow cache reuse", "trafficforge",
                                        "wb-tmp", "scratch-probe", "other"])   # API order, one page
        self.assertEqual(out["line0"], "Plan in progress: Run board: one page for a whole run · 2 of 7 steps")
        self.assertEqual(out["meta0"], " 3 running63 runs4.8B tokensupdated 1 min ago")
        self.assertEqual(out["line2"], "Last run: beacon — write graph.json next to graph.html (done)")
        self.assertEqual(len(out["bars"]), 14)
        self.assertTrue(all(re.fullmatch(r"h(10|[0-9])", b) for b in out["bars"]))
        self.assertEqual(len(out["needs"]), 2)
        self.assertEqual(out["needs"][0], ["Your decision: ccbridge — the run board page (one tab for a whole run: "
                                           "plan + all its tasks)", PAGE_URL])
        self.assertEqual(len(out["live"]), 5)               # 4 running jobs + the queued task
        self.assertTrue(out["live"][-1].endswith("queued"))
        self.assertTrue(out["slots"])
        self.assertEqual(out["hrefs"], ["#/r/ccbridge", "#/r/mast", "#/r/labhand"])
        self.assertFalse(out["owner"])
        self.assertEqual(out["paths"], ["/api/runs-delta.json", "/api/eureka.json"])

    def test_v3_running_now_skips_ended_jobs(self):
        out = app("""
          const runs = H.fixture("runs.json");
          const r = runs.runs.find((x) => x.id === %s);
          r.status = "needs_orchestrator"; r.job = {id: "j", state: "exited", elapsed_s: 60};
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body: runs}}});
          return cls(t.$("page"), "lrow").map((a) => a.getAttribute("href"));
        """ % json.dumps(API))
        self.assertEqual(len(out), 4)
        self.assertNotIn("#/r/ccbridge/run/" + API, out)

    def test_v3_repo_history(self):
        out = app("""
          const t = await H.boot();
          await t.follow(t.linkTo("ccbridge", t.$("page")));
          const page = t.$("page");
          const side = cls(page, "side")[0];
          const rows = () => cls(page, "row");
          const first = rows().length;
          const subs = rows().map((r) => txt(cls(r, "sub")[0]));
          const pg = (k) => cls(page, "pg").find((b) => b.getAttribute("data-k") === "pg:" + k);
          const pagerText = txt(cls(page, "pager")[0]);
          const meta0 = txt(cls(rows()[0], "meta")[0]), lbl0 = txt(cls(rows()[0], "lbls")[0]);
          pg("4").click();
          const after = rows().length;
          const lastHash = t.win.location.hash;
          const noMore = pg("next").getAttribute("disabled") !== null;
          const out = {hash: t.win.location.hash, crumb: txt(t.$("crumb")), nav: txt(t.$("nav")),
                       side: side.findAll((e) => e.tagName === "A").map(txt), title: txt(cls(page, "title")[0]),
                       head: txt(cls(page, "bh")[0].childNodes[0]), first, after, noMore, subs: subs.slice(0, 5),
                       meta: meta0, lbl: lbl0, pagerText};
          // the Kind filter: a select change pushes a new hash and filters the list
          const sel = page.findAll((e) => e.tagName === "SELECT");
          sel[1].value = "review"; sel[1].dispatch("change");
          out.kindHash = t.win.location.hash; out.pushes = t.win.pushes.slice(); out.lastHash = lastHash;
          out.reviews = cls(t.$("page"), "row").map((r) => txt(cls(r, "sub")[0]).split(" ")[0]);
          await t.go("#/r/ccbridge/plans");
          out.plans = cls(t.$("page"), "row").map((r) => r.getAttribute("href"));
          await t.go("#/r/ccbridge/needs");
          out.needs = cls(t.$("page"), "nrow").length;
          await t.go("#/r/ccbridge?side=noplan");
          out.noplan = txt(cls(t.$("page"), "bh")[0].childNodes[0]);
          return out;
        """)
        self.assertEqual(out["hash"], "#/r/ccbridge?page=4")
        self.assertEqual(out["crumb"], "Plans/ccbridge~/ccbridge")
        self.assertEqual(out["nav"], "HomePlans2TerminalEurekaMapMachine")
        self.assertEqual(out["side"], ["All runs63", "Running3", "Needs you2", "Waiting on Claude2", "Run board: one page for a whole run5",
                                       "Tasks without a plan58"])
        self.assertEqual(out["title"], "All runs")
        self.assertEqual(out["head"], "63 runs")
        self.assertEqual((out["first"], out["after"], out["noMore"]), (20, 3, True))   # 20 per page, 63 = 3 pages + 3
        self.assertEqual(out["subs"][0], "Review in Run board: one page for a whole run · 1 of 3 problems")
        self.assertEqual(out["subs"][1], "Task in Run board: one page for a whole run · 0 of 2 problems · queued: max_parallel 8 reached")
        self.assertIn("Plan · 2 of 7 steps · 5 tasks", out["subs"])
        self.assertEqual(out["meta"], "today 11:1545m-")               # it runs: its tokens count at its end
        self.assertEqual(out["lbl"], "checkout")
        self.assertEqual(out["pagerText"], "‹ Previous1234Next ›")
        self.assertEqual(out["kindHash"], "#/r/ccbridge?kind=review")
        self.assertEqual(out["lastHash"], "#/r/ccbridge?page=4")
        self.assertEqual(out["pushes"], ["#/r/ccbridge?page=4", "#/r/ccbridge?kind=review"])   # a filter resets the page
        self.assertTrue(out["reviews"] and set(out["reviews"]) == {"Review"})
        self.assertEqual(out["plans"], [PLAN_URL])
        self.assertEqual(out["needs"], 2)
        self.assertEqual(out["noplan"], "58 runs")

    def test_v3_plan_wave_graph(self):
        out = app("""
          const t = await H.boot({hash: %s});
          await t.timers.fire();
          const page = t.$("page");
          const graph = cls(page, "graph")[0];
          const cols = cls(graph, "col");
          return {title: txt(cls(page, "title")[0]), sum: txt(cls(page, "sum")[0]),
                  cols: cols.map((c) => txt(c.childNodes[0])),
                  jobs: cols.map((c) => cls(c, "job").map((j) => [txt(cls(j, "jn")[0]), txt(cls(j, "d")[0]), j.className,
                                                                 j.getAttribute("href"), txt(cls(j, "js")[0]), j.getAttribute("title")])),
                  tabs: cls(page, "subnav")[0].findAll((e) => e.tagName === "A").map((a) => [txt(a), a.getAttribute("href")]),
                  bc: txt(cls(page, "bc")[0]),
                  links: cls(graph, "link").length,
                  checklist: cls(page, "st").map((s) => [txt(cls(s, "id")[0]), txt(cls(s, "stt")[0]), txt(cls(s, "r")[0])]),
                  side: cls(page, "side")[0].findAll((e) => e.tagName === "A").map((a) => [txt(a), a.getAttribute("href")]),
                  other: txt(page).includes("Other tasks"), paths: [...new Set(t.srv.log.map((l) => l.path.split("?")[0]))]};
        """ % json.dumps(PLAN_URL))
        self.assertEqual(out["title"], "Run board: one page for a whole run plan")
        self.assertEqual(out["sum"], "StatusIn progressStartedtoday 09:00Duration3h 00mSteps2 of 7 doneTasks5 · 3 runningNeeds you2")
        self.assertEqual(out["cols"], ["Wave 1", "Wave 2", "Wave 3"])
        self.assertEqual(out["links"], 2)
        w1 = out["jobs"][0]
        # a linked step shows the TASK title, the step text muted under it and as the tooltip (wave_box)
        self.assertEqual(w1[0][:3], ["ccbridge — the run board API (read-only JSON for the page)", "2h 56m", "job on"])
        self.assertEqual(w1[0][3:], ["#/r/ccbridge/run/" + API, "P1 · run board API (read-only JSON, ETag, CSP)",   # the ids on hover
                                     "P1 · run board API (read-only JSON, ETag, CSP) (P1, " + API + ")"])
        self.assertEqual(w1[2][1:5], ["1h 10m", "job", "#/r/labhand/run/" + BEACON, "P3 · beacon writes graph.json"])
        self.assertEqual(out["jobs"][1][1][:4], ["P5 · merge API + page, live check on 8765", "waits", "job ghost", None])
        self.assertEqual(out["jobs"][2][1][:4], ["P7 · Ve approves the screenshots", "done", "job", None])
        self.assertEqual(len(out["checklist"]), 7)
        self.assertEqual(out["checklist"][2], ["P3", "beacon writes graph.json", "verified"])
        self.assertEqual(out["side"][0], ["All runs63", "#/r/ccbridge"])            # the repo's column (fixed_sidebar)
        self.assertIn(["Run board: one page for a whole run5", PLAN_URL], out["side"])
        self.assertEqual(out["tabs"][:4], [["Summary", PLAN_URL], ["Tasks5", PLAN_URL + "/tasks"],
                                           ["Checklist2/7", PLAN_URL + "/checklist"], ["Timeline2", PLAN_URL + "/timeline"]])
        self.assertEqual(len(out["tabs"]), 4)                     # no classic graph link (R3g)
        self.assertEqual(out["bc"], "ccbridge/Run board: one page for a whole run")
        self.assertFalse(out["other"])
        self.assertEqual(out["paths"], ["/api/runs-delta.json", "/api/eureka.json", "/api/run/" + PLAN + ".json"])

    def test_v3_task_steps(self):
        out = app("""
          const t = await H.boot({hash: %s});
          await t.timers.fire();
          const page = t.$("page");
          const steps = cls(page, "st");
          return {title: txt(cls(page, "title")[0]), head: txt(cls(cls(page, "steps")[0], "bh")[0]),
                  steps: steps.map((s) => [txt(cls(s, "chev")[0]), txt(cls(s, "id")[0]), txt(cls(s, "stt")[0]), txt(cls(s, "r")[0]),
                                           s.getAttribute("aria-expanded"), cls(s, "ico")[0].className]),
                  logs: cls(page, "log").length, subnav: txt(cls(page, "subnav")[0]),
                  crumb: txt(t.$("crumb")), filter: t.$("filter").className};
        """ % json.dumps(PAGE_URL))
        self.assertEqual(out["title"], "ccbridge — the run board page (one tab for a whole run: plan + all its tasks) "
                                       "task in Run board: one page for a whole run")
        self.assertTrue(out["head"].endswith("running for 41m · context 138k · worktree"))
        self.assertEqual(out["steps"][0], ["▸", "P1", "the page implements the layout <script>alert(1)</script>", "verified",
                                           "false", "ico i-ok"])
        self.assertEqual(out["steps"][1][1:4], ["P2", "security: no HTML sinks, CSP", "awaiting verification"])
        self.assertEqual(out["steps"][2][2], "CLAUDE.md row")        # "P3: wave 2:" stripped
        self.assertEqual(out["steps"][4][3:], ["<b>odd</b>", "false", "ico i-todo"])
        self.assertEqual(len(out["steps"]), 5)                       # problems only until expanded
        self.assertEqual(out["logs"], 0)
        self.assertEqual(out["subnav"], "Steps5Timeline8")
        self.assertEqual(out["crumb"], "Plans/ccbridge~/ccbridge")
        self.assertEqual(out["filter"], "filter hidden")

    def test_task_details_expand(self):
        out = app("""
          const t = await H.boot({hash: %s});
          await t.timers.fire();
          const page = () => t.$("page");
          const step = (id) => cls(page(), "st").find((s) => s.getAttribute("data-k") === id);
          step("P1").click();
          const wrap = step("P1").parentNode;
          const logs = cls(wrap, "log");
          const lines = (lg) => cls(lg, "ln").map((l) => [txt(cls(l, "no")[0]), txt(cls(l, "lt")[0])]);
          const first = lines(logs[0]);
          const subs = cls(wrap, "st").map((s) => s.getAttribute("data-k"));
          const dec = lines(logs[logs.length - 1]);
          // evidence #1: expand to its content, truncated note at the end
          cls(page(), "k-evidence")[0].click();
          const content = cls(page(), "k-content").map((l) => txt(cls(l, "lt")[0]));
          // the dead end shows its assumption
          step("P1.S2").click();
          const dead = cls(step("P1.S2").parentNode, "log").flatMap((lg) => lines(lg)).map((x) => x[1]);
          // a node without anything recorded
          step("P1.S1").click();
          step("P1.S1.A1").click();
          const bare = lines(cls(step("P1.S1.A1").parentNode, "log")[0]);
          return {first, subs, dec, content: [content.length, content[0], content[content.length - 1]], dead, bare,
                  expanded: step("P1").getAttribute("aria-expanded"), chev: txt(cls(step("P1"), "chev")[0])};
        """ % json.dumps(PAGE_URL))
        f = out["first"]
        self.assertEqual(f[0], ["1", "note: the four v3 views"])
        self.assertEqual(f[1], ["2", "verify: exit 0; its output (last lines):"])
        self.assertEqual(f[3], ["4", "candidate: Run board page in ccbridge/web/"])
        self.assertEqual(f[4], ["5", "evidence #1 output Page implemented + tests"])
        self.assertEqual(out["subs"], ["P1", "P1.S1", "P1.S2"])
        self.assertEqual(out["dec"][0], ["7", "today 09:05 orchestrator add_node lead — from spec"])
        self.assertEqual(len(out["dec"]), 3)
        n, c0, last = out["content"]
        self.assertEqual(n, 41)
        self.assertTrue(c0.startswith("line 1 of the suite output"))
        self.assertEqual(last, "… truncated: the full output is at tests/test_web_board.py")
        self.assertEqual(out["dead"][:2], ["reason: no npm allowed", "assumption: npm may be used"])
        self.assertIn("today 10:40 worker status dead_end — no npm allowed | assumption: npm may be used", out["dead"])
        self.assertEqual(out["bare"], [["1", "nothing recorded yet"]])
        self.assertEqual((out["expanded"], out["chev"]), ("true", "▾"))

    def test_task_details_classes_do_not_collide_with_css(self):
        # a log line of kind "note" once got .note's box padding, a selected step .sel's <select> look
        css = read("board.css")
        standalone = set(re.findall(r"(?:^|[}\s,])\.([a-z][\w-]*)\s*[{,]", css)) - {"ln", "st"}
        out = app("""
          const t = await H.boot({hash: %s + "?p=P1.S1"});
          await t.timers.fire();
          cls(t.$("page"), "k-evidence")[0].click();
          const toks = new Set();
          for (const e of t.$("page").findAll((x) => x.hasClass("ln") || x.hasClass("st"))) for (const c of e.className.split(/\\s+/)) toks.add(c);
          return [...toks];
        """ % json.dumps(PAGE_URL))
        self.assertIn("k-note", out)
        self.assertIn("cur", out)
        self.assertEqual(sorted(set(out) & standalone), [])

    def test_task_details_timeline(self):
        out = app("""
          const t = await H.boot({hash: %s + "/timeline"});
          await t.timers.fire();
          const items = cls(t.$("page"), "tl");
          return {items: items.map((i) => [i.className, txt(cls(i, "tlh")[0]), cls(i, "tlb").map(txt)]),
                  on: cls(t.$("page"), "subnav")[0].findAll((e) => e.className === "on").map(txt)};
        """ % json.dumps(PAGE_URL))
        it = out["items"]
        self.assertEqual(len(it), 8)
        self.assertEqual(it[0], ["tl event", "orchestrator add node P1leadtoday 09:05", ["from spec"]])
        self.assertEqual(it[4][0], "tl stop")
        self.assertEqual(it[4][2], ["said: P1 done, starting P2", "reply: Work P2 next."])
        self.assertIn("continue:workable nodes remain", it[4][1])
        self.assertEqual(it[5][1], "orchestrator answer P3answeredtoday 11:20")
        self.assertEqual(it[7][0], "tl question")
        self.assertEqual(it[7][2], ["fake DOM or jsdom? <b>x</b>"])
        self.assertEqual(out["on"], ["Timeline8"])

    def test_v3_deep_link_scroll(self):
        out = app("""
          const t = await H.boot({hash: %s + "?p=P1.S1.A1"});
          await t.timers.fire();
          const open = cls(t.$("page"), "st").filter((s) => s.getAttribute("aria-expanded") === "true").map((s) => s.getAttribute("data-k"));
          const sel = cls(t.$("page"), "cur").map((s) => s.getAttribute("data-k"));
          await t.timers.fire();
          return {open, sel, scrolled: t.doc.scrolled};
        """ % json.dumps(PAGE_URL))
        self.assertEqual(out["open"], ["P1", "P1.S1", "P1.S1.A1"])
        self.assertEqual(out["sel"], ["P1.S1.A1"])
        self.assertEqual(out["scrolled"], ["P1.S1.A1"])             # once, on an attached element

    def test_v3_missing_graph_fallback(self):
        out = app("""
          const t = await H.boot({hash: "#/r/labhand/run/%s"});
          await t.timers.fire();
          const page = t.$("page");
          const p1 = txt(page);
          await t.go(%s);
          return {p1, hrefs: hrefs(page), plan: txt(t.$("page")).includes("Wave 1")};
        """ % (BEACON, json.dumps("#/r/labhand/run/" + BEACON)))
        self.assertIn("detailed data appears once beacon writes graph.json", out["p1"])
        self.assertIn("statusdone", out["p1"])
        self.assertFalse([h for h in out["hrefs"] if not h.startswith("#/")])   # no graph.html link (R3g)

    def test_v3_malformed_graph(self):
        out = app("""
          const routes = {"/api/runs.json": {status: 200, body: H.fixture("runs.json")},
                          "/api/run/%s.json": {status: 200, body: "{not json"}};
          const t = await H.boot({routes, hash: %s});
          await t.timers.fire();
          return {text: txt(t.$("page")), banner: t.$("banner").className};
        """ % (PAGE, json.dumps(PAGE_URL)))
        self.assertIn("graph.json is not valid JSON", out["text"])
        self.assertEqual(out["banner"], "banner hidden")

    def test_v3_unknown_run_and_project(self):
        out = app("""
          const t = await H.boot({hash: "#/r/nowhere"});
          const a = txt(t.$("page"));
          await t.go("#/r/ccbridge/run/t9999-nope");
          const b = txt(t.$("page"));
          await t.go("#/r/ccbridge/plan/t9999-nope");
          return {a, b, c: txt(t.$("page"))};
        """)
        self.assertIn("No runs for nowhere.", out["a"])
        self.assertIn("detailed data appears once beacon writes graph.json", out["b"])
        self.assertIn("detailed data appears once beacon writes graph.json", out["c"])

    def test_v3_etag_304_skips_render(self):
        out = app("""
          const t = await H.boot({hash: %s});
          await t.timers.fire();
          const before = t.$("page").childNodes[0];
          const n = t.srv.log.length;
          for (let i = 0; i < 3; i++) await t.timers.fire();   // 1 s pace (a run runs): eureka / graph every 2.5 s
          const second = t.srv.log.slice(n);
          const same304 = before === t.$("page").childNodes[0];
          t.routes["/api/runs.json"].body = Object.assign({}, t.runs, {generated: 99});
          await t.timers.fire();
          const sameGen = before === t.$("page").childNodes[0];
          const m0 = t.doc.mutations;
          await t.timers.fire();
          const quiet = t.doc.mutations - m0;
          const r2 = JSON.parse(JSON.stringify(t.runs)); r2.runs.find((x) => x.id === %s).title = "renamed task";
          t.routes["/api/runs.json"].body = r2;
          await t.timers.fire();
          return {inm: second.map((l) => [l.path.split("?")[0], !!l.inm]), same304, sameGen, quiet, kept: before === t.$("page").childNodes[0],
                  renamed: txt(t.$("page")).includes("renamed task"), opts: second[0].opts.cache, pending: t.timers.pending.size};
        """ % (json.dumps(PAGE_URL), json.dumps(PAGE)))
        self.assertEqual(sorted(set(map(tuple, out["inm"]))), [("/api/eureka.json", True), ("/api/run/" + PAGE + ".json", True),
                                                               ("/api/runs-delta.json", True)])
        self.assertTrue(out["same304"])
        self.assertTrue(out["sameGen"])
        self.assertEqual(out["quiet"], 0)        # a 304 poll touches nothing in the document
        self.assertTrue(out["kept"])             # a change patches the page in place (keep_dom)
        self.assertTrue(out["renamed"])
        self.assertEqual(out["opts"], "no-store")
        self.assertEqual(out["pending"], 1)

    def test_v3_expanded_state_survives_update(self):
        out = app("""
          const t = await H.boot({hash: %s});
          await t.timers.fire();
          const step = (id) => cls(t.$("page"), "st").find((s) => s.getAttribute("data-k") === id);
          step("P1").click();
          cls(t.$("page"), "k-evidence")[0].click();
          const g = JSON.parse(JSON.stringify(t.fixture("task_graph.json"))); g.nodes[4].title = "P2: changed";
          t.routes["/api/run/%s.json"].body = g;
          for (let i = 0; i < 3; i++) await t.timers.fire();   // the graph keeps the 2.5 s pace (1 s ticks)
          return {p1: step("P1").getAttribute("aria-expanded"), content: cls(t.$("page"), "k-content").length,
                  p2: txt(cls(step("P2"), "stt")[0]), hash: t.win.location.hash};
        """ % (json.dumps(PAGE_URL), PAGE))
        self.assertEqual(out["p1"], "true")
        self.assertEqual(out["content"], 41)
        self.assertEqual(out["p2"], "changed")
        self.assertEqual(out["hash"], PAGE_URL)

    def test_v3_hidden_pauses_polling(self):
        out = app("""
          const t = await H.boot();
          t.doc.hidden = true; t.doc.dispatch("visibilitychange");
          const pendingHidden = t.timers.pending.size;
          const n = t.srv.log.length;
          await t.app.tick();
          const fetchedHidden = t.srv.log.length - n;
          t.doc.hidden = false; t.doc.dispatch("visibilitychange");
          await t.timers.fire();
          return {pendingHidden, fetchedHidden, resumed: t.srv.log.length > n, pending: t.timers.pending.size};
        """)
        self.assertEqual(out["pendingHidden"], 0)
        self.assertEqual(out["fetchedHidden"], 0)
        self.assertTrue(out["resumed"])
        self.assertEqual(out["pending"], 1)

    def test_v3_error_banner_and_backoff(self):
        out = app("""
          const t = await H.boot();
          t.srv.down = true;
          await t.timers.fire();
          const b1 = [t.$("banner").className, txt(t.$("banner")), t.timers.delays()];
          await t.timers.fire();
          const d2 = t.timers.delays();
          for (let i = 0; i < 6; i++) await t.timers.fire();
          const dmax = t.timers.delays();
          const kept = cls(t.$("page"), "repo").length;
          t.srv.down = false;
          await t.timers.fire();
          return {b1, d2, dmax, kept, after: [t.$("banner").className, t.timers.delays()]};
        """)
        self.assertEqual(out["b1"], ["banner", "server unreachable, retrying in 5 s", [5000]])
        self.assertEqual(out["d2"], [10000])
        self.assertEqual(out["dmax"], [30000])
        self.assertEqual(out["kept"], 7)                      # the last good data stays on screen
        self.assertEqual(out["after"], ["banner hidden", [1000]])      # the fixture has running runs: 1 s

    def test_v3_wrong_shape_runs_keeps_banner(self):
        out = app("""
          const t = await H.boot();
          t.routes["/api/runs.json"].body = {schema: "x", runs: "nope"};
          await t.timers.fire();
          const b1 = t.$("banner").className;
          await t.timers.fire();
          return {b1, b2: t.$("banner").className, kept: cls(t.$("page"), "repo").length};
        """)
        self.assertEqual((out["b1"], out["b2"], out["kept"]), ("banner", "banner", 7))

    def test_v3_hashchange_back_forward(self):
        out = app("""
          const t = await H.boot();
          await t.go("#/r/mast");
          const a = txt(t.$("crumb"));
          await t.go(%s);
          const b = txt(cls(t.$("page"), "title")[0]);
          await t.go("#/plans");                      // "back"
          const c = t.$("page").className;
          t.win.location.hash = "#/r/mast"; t.win.fire("popstate"); await t.settle();
          return {a, b, c, d: txt(t.$("crumb"))};
        """ % json.dumps(PLAN_URL))
        self.assertEqual(out["a"], "Plans/mast~/mast")
        self.assertTrue(out["b"].startswith("Run board: one page"))
        self.assertEqual(out["c"], "dash")
        self.assertEqual(out["d"], "Plans/mast~/mast")

    def test_v3_legacy_hash_redirect(self):
        out = app("""
          const t = await H.boot({hash: "#run=%s&p=P2"});
          await t.timers.fire();
          const a = [t.win.location.hash, t.win.replaces.slice()];
          const u = await H.boot({hash: "#run=t9999-gone"});
          return {a, b: u.win.location.hash};
        """ % PAGE)
        self.assertEqual(out["a"][0], PAGE_URL + "?p=P2")
        # start() keys the first history entry (same URL), then the redirect replaces it
        self.assertEqual(out["a"][1], ["#run=%s&p=P2" % PAGE, PAGE_URL + "?p=P2"])
        self.assertEqual(out["b"], "#/plans")

    def test_v3_filter_keys(self):
        out = app("""
          const t = await H.boot({hash: "#/r/ccbridge"});
          const f = t.$("filter");
          t.doc.dispatch("keydown", {key: "/", target: t.doc.body});
          const focused = t.doc.activeElement === f;
          f.value = "board polish"; f.dispatch("input");
          await t.settle();
          const filtered = [t.win.location.hash, cls(t.$("page"), "row").length];
          t.doc.dispatch("keydown", {key: "Escape", target: f});
          await t.go("#/plans?q=mast");
          const home = cls(t.$("page"), "repo").length;
          return {focused, filtered, cleared: [f.value, cls(t.$("page"), "row").length], home, blurred: t.doc.activeElement !== f};
        """)
        self.assertTrue(out["focused"])
        self.assertEqual(out["filtered"], ["#/r/ccbridge?q=board%20polish", 1])
        self.assertEqual(out["home"], 1)
        self.assertTrue(out["blurred"])

    def test_v3_zero_runs_and_zero_problems(self):
        out = app("""
          const routes = {"/api/runs.json": {status: 200, body: {schema: "ccbridge.runs/2", runs: [], repos: [], needs: []}}};
          const t = await H.boot({routes});
          const home = txt(t.$("page"));
          const r2 = {"/api/runs.json": {status: 200, body: {schema: "ccbridge.runs/2",
                        runs: [{id: "t1", kind: "task", title: "empty", status: "running", project: "p"}]}},
                      "/api/run/t1.json": {status: 200, body: {schema: "beacon.graph/1", nodes: []}}};
          const u = await H.boot({routes: r2, hash: "#/r/p/run/t1"});
          await u.timers.fire();
          return {home, tab: t.doc.title, task: txt(u.$("page")), repos: cls(u.$("page"), "repo").length};
        """)
        self.assertIn("No runs yet.", out["home"])
        self.assertIn("Nothing needs your decision.", out["home"])
        self.assertIn("Nothing runs.", out["home"])
        self.assertEqual(out["tab"], "ccbridge")
        self.assertIn("No checklist problems yet.", out["task"])

    def test_sink_v3_hostile_text_stays_text(self):
        out = app("""
          const t = await H.boot({hash: "#/r/trafficforge"});
          const a = txt(t.$("page"));
          await t.go(%s);
          const step = cls(t.$("page"), "st")[0]; step.click();
          cls(t.$("page"), "k-evidence")[1].click();
          const tags = new Set(t.doc.body.findAll(() => true).map((e) => e.tagName));
          return {a: a.includes("<img src=x onerror=alert(1)> pcap <script>x</script>"),
                  b: txt(t.$("page")).includes("hostile <b>text</b>"), tags: [...tags].sort(),
                  hrefs: t.doc.body.findAll((e) => e.getAttribute("href")).map((e) => e.getAttribute("href"))
                           .filter((h) => !B.safeHref(h))};
        """ % json.dumps(PAGE_URL))
        self.assertTrue(out["a"])
        self.assertTrue(out["b"])
        for bad in ("SCRIPT", "IMG", "IFRAME", "STYLE"):
            self.assertNotIn(bad, out["tags"])
        self.assertEqual(out["hrefs"], [])

    def test_csp_v3_fetch_paths_runtime(self):
        out = app("""
          const t = await H.boot({hash: "#/r/x/run/..%%2f..%%2fetc"});
          await t.timers.fire();
          await t.go(%s);
          await t.go("#/r/ccbridge/plan/" + encodeURIComponent("a b"));
          return t.srv.log.map((l) => [l.path, l.opts.credentials, l.opts.redirect]);
        """ % json.dumps(PLAN_URL))
        for path, cred, redirect in out:
            self.assertRegex(path, r"^/api/(runs-delta\.json(\?since=[0-9a-f]+)?|eureka\.json|run/[A-Za-z0-9][A-Za-z0-9._-]{0,127}\.json)$")
            self.assertEqual((cred, redirect), ("same-origin", "error"))
        self.assertNotIn("etc", " ".join(p for p, _, _ in out))

    def test_v3_no_timer_leak_and_single_inflight(self):
        out = app("""
          const t = await H.boot();
          let maxPending = 0;
          for (let i = 0; i < 5; i++) {
            await t.go(i %% 2 ? "#/r/mast" : %s);
            maxPending = Math.max(maxPending, t.timers.pending.size);
          }
          const p1 = t.app.tick(); const p2 = t.app.tick();
          await Promise.all([p1, p2]); await t.settle();
          const inflight = t.timers.pending.size;
          t.app.stop();
          return {maxPending, inflight, stopped: t.timers.pending.size, graphs: [...t.app.state.graphs.keys()],
                  cache: [...t.app.state.cache.keys()]};
        """ % json.dumps(PLAN_URL))
        self.assertLessEqual(out["maxPending"], 1)
        self.assertLessEqual(out["inflight"], 1)
        self.assertEqual(out["stopped"], 0)
        self.assertEqual(out["graphs"], [PLAN])               # only the shown run's graph is kept
        self.assertEqual(sorted(out["cache"]), ["/api/eureka.json", "/api/run/" + PLAN + ".json"])


def js(body, **subs):
    """A JS body with $NAME placeholders replaced by JSON literals (no % formatting, so JS can use % freely)."""
    for k in sorted(subs, key=len, reverse=True):          # $PLAN_URL before $PLAN
        body = body.replace("$" + k, json.dumps(subs[k]))
    return body


@unittest.skipIf(NODE is None, "node not installed")
class Round3(unittest.TestCase):
    # ---- R3a: plain Needs-you sentences, home repository pages
    def test_plain_needs_sentence_logic(self):
        out = run_node("""
          const n = (kind, node) => ({run: "r1", project: "p", kind, node: node || null, text: "x"});
          return [B.needSentence(n("question"), "P2: wave 1: Fix it"), B.needSentence(n("question", "P1.S1"), "T"),
                  B.needSentence(n("verify", "P3"), "T"), B.needSentence(n("proposal", "P5"), "T"),
                  B.needSentence(n("finish"), "ccbridge run board page"), B.needSentence(n("job_ended"), ""),
                  B.needSentence(n("weird"), "T"),
                  B.isCliHint("run `ccbridge task finish t1`"), B.isCliHint("ccbridge answer t1 3 yes"),
                  B.isCliHint("fake DOM or jsdom?")];
        """)
        self.assertEqual(out, ["Question waiting: Fix it", "Question waiting on P1.S1: T", "Verify P3: T",
                               "Proposed problem P5: T", "Ready to finish: ccbridge run board page", "Job ended: r1",
                               "Waiting: T", True, True, False])

    def test_plain_needs_rendered(self):
        out = app(js("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          body.needs.push({run: $BEACON, project: "labhand", kind: "finish", node: null, who: "ve",
                           text: "all problems settled: `ccbridge task finish " + $BEACON + "`"});
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          const rows = cls(t.$("page"), "nrow");
          const fin = rows.find((a) => txt(cls(a, "tt")[0]).startsWith("Ready to finish"));
          await t.go("#/r/labhand/needs");
          return {fin: [txt(cls(fin, "tt")[0]), txt(cls(fin, "sub")[0]), fin.getAttribute("title")],
                  q: [txt(cls(rows[1], "tt")[0]), txt(cls(rows[1], "sub")[0])],
                  tick: txt(t.$("page")).includes("`"), cli: txt(t.$("page")).includes("ccbridge task"),
                  repoNeeds: cls(t.$("page"), "nrow").map((a) => txt(cls(a, "tt")[0]))};
        """, BEACON=BEACON))
        self.assertEqual(out["fin"], ["Ready to finish: beacon — write graph.json next to graph.html", "labhand",
                                      "all problems settled: `ccbridge task finish %s`" % BEACON])
        self.assertEqual(out["q"][0], "Your decision: Independent review — run board API: Host check, ETag and the 405 path")
        self.assertEqual(out["q"][1], "ccbridge · Delete the old review data outside the repo?")   # plain text stays as context
        self.assertFalse(out["tick"])
        self.assertFalse(out["cli"])
        self.assertEqual(out["repoNeeds"], ["Ready to finish: beacon — write graph.json next to graph.html"])

    # 18 repos: the fixture's 7 plus idle01..idle11 (cloned from wb-tmp) -> pages of 8, 8, 2
    REPOS18 = """
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const tpl = body.repos.find((x) => x.project === "wb-tmp");
          for (let i = 1; i <= 11; i++) {
            const n = "idle" + String(i).padStart(2, "0");
            body.repos.push(Object.assign({}, tpl, {project: n, repo: "/Users/ve/" + n}));
          }
          const boot18 = (hash) => H.boot({hash, routes: {"/api/runs.json": {status: 200, body}}});
          const names = (t) => cls(t.$("page"), "repo").map((r) => r.getAttribute("data-k").slice(5));
          const pagerTxt = (t) => { const p = cls(t.$("page"), "pager")[0]; return p ? txt(p) : null; };
          const cur = (t) => { const b = cls(t.$("page"), "pg").find((b) => b.className === "pg on"); return b ? txt(b) : null; };
          const pgBtn = (t, k) => cls(t.$("page"), "pg").find((b) => b.getAttribute("data-k") === "pg:" + k);
    """
    FIX7 = ["ccbridge", "mast", "labhand", "trafficforge", "wb-tmp", "scratch-probe", "other"]
    IDLE = ["idle%02d" % i for i in range(1, 12)]

    def test_home_repo_pages_logic(self):
        out = run_node("""
          const l = Array.from({length: 18}, (_, i) => i);
          const p = (n) => { const r = B.pageOf(l, n, B.HOME_ROWS); return [r.rows, r.page, r.pages]; };
          const rt = (h) => { const r = B.parseRoute(h); return [r.page, r.op === undefined, B.routeHash(r)]; };
          return {eight: B.HOME_ROWS, p1: p(1), p3: p(3), hi: p(9), lo: p(0), exact: B.pageOf(l.slice(0, 8), 2, 8).pages,
                  home: rt("#/plans?page=3"), homeQ: rt("#/plans?q=x&page=2"), p1h: rt("#/plans?page=1"), op: rt("#/plans?op=3"),
                  opPage: rt("#/plans?op=3&page=2"), split: B.splitRepos === undefined, other: B.OTHER_ROWS === undefined};
        """)
        self.assertEqual(out["eight"], 8)
        self.assertEqual(out["p1"], [list(range(8)), 1, 3])
        self.assertEqual(out["p3"], [[16, 17], 3, 3])
        self.assertEqual(out["hi"], [[16, 17], 3, 3])
        self.assertEqual(out["lo"], [list(range(8)), 1, 3])
        self.assertEqual(out["exact"], 1)
        self.assertEqual(out["home"], [3, True, "#/plans?page=3"])
        self.assertEqual(out["homeQ"], [2, True, "#/plans?q=x&page=2"])
        self.assertEqual(out["p1h"], [1, True, "#/plans"])
        self.assertEqual(out["op"], [1, True, "#/plans"])               # an old `op` is ignored and dropped
        self.assertEqual(out["opPage"], [2, True, "#/plans?page=2"])
        self.assertTrue(out["split"])
        self.assertTrue(out["other"])

    def test_home_repo_pages_pager(self):
        out = app(self.REPOS18 + """
          const t = await boot18("#/plans");
          const page = t.$("page");
          const full = (r) => [r.className, r.findAll((e) => e.tagName === "P").length, cls(r, "m").length, cls(r, "spark").length];
          const res = {p1: [names(t), pagerTxt(t), cur(t), pgBtn(t, "prev").getAttribute("disabled"),
                            cls(page, "repo").map(full).every((f) => JSON.stringify(f) === JSON.stringify(["repo", 1, 1, 1])),
                            txt(page).includes("Other repositories"), cls(page, "grp").length, cls(page, "cmp").length]};
          const n2 = pgBtn(t, "2");
          n2.click(); await t.settle();
          res.p2 = [t.win.location.hash, names(t), cur(t), pgBtn(t, "2") === n2, n2.getAttribute("aria-current")];
          pgBtn(t, "next").click(); await t.settle();
          res.p3 = [t.win.location.hash, names(t), cur(t), pgBtn(t, "next").getAttribute("disabled")];
          t.win.history.go(-1); await t.settle();
          res.back = [t.win.location.hash, cur(t)];
          t.win.history.go(-1); await t.settle();
          res.back2 = [t.win.location.hash, cur(t)];
          t.win.history.go(1); await t.settle();
          res.fwd = [t.win.location.hash, cur(t)];
          await t.go("#/plans?page=99");
          res.clamped = [names(t), cur(t)];
          await t.go("#/plans?op=2");
          res.op = [names(t).length, cur(t), txt(t.$("page")).includes("Other repositories")];
          const t7 = await H.boot();
          res.small = [names(t7), pagerTxt(t7), txt(t7.$("page")).includes("Other repositories")];
          return res;
        """)
        f7, idle = self.FIX7, self.IDLE
        self.assertEqual(out["p1"], [f7 + idle[:1], "‹ Previous123Next ›", "1", "", True, False, 0, 0])
        self.assertEqual(out["p2"], ["#/plans?page=2", idle[1:9], "2", True, "page"])
        self.assertEqual(out["p3"], ["#/plans?page=3", idle[9:], "3", ""])
        self.assertEqual(out["back"], ["#/plans?page=2", "2"])
        self.assertEqual(out["back2"], ["#/plans", "1"])
        self.assertEqual(out["fwd"], ["#/plans?page=2", "2"])
        self.assertEqual(out["clamped"], [idle[9:], "3"])
        self.assertEqual(out["op"], [8, "1", False])                # `op` ignored: page 1
        self.assertEqual(out["small"], [f7, None, False])          # 7 repos: one page, no pager

    def test_home_repo_pages_filter_and_polling(self):
        out = app(self.REPOS18 + """
          const t = await boot18("#/plans?page=2");
          const res = {};
          // a repo page, then back home: the home page is where it was
          const link = t.links(t.$("page")).find((a) => a.getAttribute("href") === "#/r/idle02");
          t.app.onDocClick({target: link, button: 0, preventDefault() {}}); await t.settle(); await t.timers.fire();
          res.repo = t.win.location.hash;
          t.win.history.go(-1); await t.settle();
          res.backHome = [t.win.location.hash, cur(t)];
          // live polling: same nodes, focus kept on the pager button
          const b = pgBtn(t, "2"); b.focus();
          const rows = cls(t.$("page"), "repo");
          await t.timers.fire(); await t.timers.fire();
          res.stable = [pgBtn(t, "2") === b, t.doc.activeElement === b, cls(t.$("page"), "repo").every((r, i) => r === rows[i])];
          // filter: the whole list filtered, paged, back at page 1
          await t.go("#/plans?page=3");
          const f = t.$("filter"); f.value = "idle"; f.dispatch("input"); await t.settle();
          res.filter = [t.win.location.hash, names(t), pagerTxt(t), cur(t)];
          pgBtn(t, "2").click(); await t.settle();
          res.filterP2 = [t.win.location.hash, names(t)];
          f.value = "idle0"; f.dispatch("input"); await t.settle();
          res.refilter = [t.win.location.hash, cur(t), names(t)];
          f.value = "zzz-none"; f.dispatch("input"); await t.settle();
          res.none = [names(t), pagerTxt(t), txt(t.$("page")).includes("No repository matches the filter.")];
          // the list shrinks under page 3: the page clamps to the new last page
          await t.go("#/plans?page=3");
          body.repos = body.repos.filter((x) => !/^idle(0[6-9]|1[01])$/.test(x.project));
          await t.timers.fire();
          res.shrunk = [names(t), cur(t), pagerTxt(t)];
          return res;
        """)
        idle = self.IDLE
        self.assertEqual(out["filter"], ["#/plans?q=idle", idle[:8], "‹ Previous12Next ›", "1"])
        self.assertEqual(out["filterP2"], ["#/plans?q=idle&page=2", idle[8:]])
        self.assertEqual(out["refilter"], ["#/plans?q=idle0", "1", idle[:8]])     # a changed filter: page 1 again
        self.assertEqual(out["none"], [[], None, True])
        self.assertEqual(out["repo"], "#/r/idle02")
        self.assertEqual(out["backHome"], ["#/plans?page=2", "2"])
        self.assertEqual(out["stable"], [True, True, True])
        self.assertEqual(out["shrunk"], [idle[1:5], "2", "‹ Previous12Next ›"])

    # ---- R3b: wave boxes
    def test_wave_box_task_title_two_lines(self):
        out = app(js("""
          const t = await H.boot({hash: $PLAN_URL});
          await t.timers.fire();
          const cols = cls(cls(t.$("page"), "graph")[0], "col");
          const show = (j) => [txt(cls(j, "jn")[0]), txt(cls(j, "js")[0]), j.getAttribute("title")];
          const box = (c, i) => show(cls(cols[c], "job")[i]);
          const mine = cls(cols[0], "job").find((j) => j.getAttribute("href") === $PAGE_URL);
          return {cols: cols.map((c) => txt(c.childNodes[0])), w2: show(mine), ghost: box(1, 1)};
        """, PLAN_URL=PLAN_URL, PAGE_URL=PAGE_URL))
        self.assertEqual(out["cols"], ["Wave 1", "Wave 2", "Wave 3"])
        self.assertEqual(out["w2"][0], "ccbridge — the run board page (one tab for a whole run: plan + all its tasks)")
        self.assertEqual(out["w2"][1] + " (P2, t1127-090533-ccbridge-run-board-page)", out["w2"][2])    # the ids on hover
        self.assertTrue(out["w2"][1].startswith("P2 · "))
        self.assertEqual(out["ghost"][1], None)

    # ---- R3f: tasks not linked to a step, in a section below the graph
    def test_unlinked_section_below_graph(self):
        out = app(js("""
          const t = await H.boot({hash: $PLAN_URL});
          await t.timers.fire();
          const main = t.$("page").findAll((e) => e.tagName === "MAIN")[0];
          const kids = main.childNodes.filter((e) => e.className);
          const graphBox = kids.findIndex((e) => cls(e, "graph").length);
          const sec = kids.findIndex((e) => e.className === "box mt unlinked");
          const u = kids[sec];
          const res = {graphBox, sec, head: txt(cls(u, "bh")[0]),
                       rows: cls(u, "row").map((r) => [r.getAttribute("href"), txt(cls(r, "tx")[0])]),
                       inGraph: cls(cls(t.$("page"), "graph")[0], "job").some((j) => j.getAttribute("href") === $INFER_URL),
                       cols: cls(cls(t.$("page"), "graph")[0], "col").map((c) => txt(c.childNodes[0]))};
          // the plan links every task: no section at all
          t.app.state.runs.find((r) => r.id === $PLAN).links.P9 = $INFER;
          t.app.state.dirty = true; t.app.render();
          res.after = cls(t.$("page"), "unlinked").length;
          return res;
        """, PLAN_URL=PLAN_URL, PLAN=PLAN, INFER=INFER, INFER_URL="#/r/ccbridge/run/" + INFER))
        self.assertGreaterEqual(out["graphBox"], 0)
        self.assertEqual(out["sec"], out["graphBox"] + 1)        # right below the wave graph's box
        self.assertEqual(out["head"], "Not linked to a step1")
        self.assertEqual(out["rows"], [["#/r/ccbridge/run/" + INFER,
                                        "ccbridge — board.css polish for the run board (spacing, focus ring)"]])
        self.assertFalse(out["inGraph"])
        self.assertEqual(out["cols"], ["Wave 1", "Wave 2", "Wave 3"])
        self.assertEqual(out["after"], 0)

    def test_wave_box_css_wraps_and_scrolls(self):
        css = read("board.css")
        rule = lambda sel: re.search(r"(?:^|})" + re.escape(sel) + r"\{([^}]*)\}", css, re.M).group(1)
        self.assertIn("overflow-x:auto", rule(".graph"))               # every column reachable, never cut off
        self.assertIn(".graph::-webkit-scrollbar{height:12px}", css)   # a visible scrollbar (macOS hides overlay ones)
        self.assertIn("flex:0 0 240px", rule(".wcol"))                 # (sub-)columns keep their width instead of shrinking
        jn = rule(".job .jn,.job .js")
        self.assertIn("-webkit-line-clamp:2", jn)
        self.assertIn("white-space:normal", jn)
        self.assertNotIn("nowrap", jn)

    # ---- R3c: the DOM is patched, never rebuilt
    def test_keep_dom_unchanged_render_touches_nothing(self):
        out = app(js("""
          const t = await H.boot();
          const res = {};
          for (const h of ["#/plans", "#/r/ccbridge?side=noplan&page=2", $PLAN_URL, $PAGE_URL + "?p=P1.S1", $PLAN_URL + "/timeline"]) {
            await t.go(h); await t.timers.fire();
            const m0 = t.doc.mutations;
            t.app.state.dirty = true; t.app.render();             // same data: the patcher finds nothing to change
            const body = JSON.parse(JSON.stringify(t.routes["/api/runs.json"].body)); body.generated += 7;
            t.routes["/api/runs.json"] = {status: 200, body};       // a new ETag, only `generated` moved
            await t.timers.fire();
            res[h] = t.doc.mutations - m0;
          }
          return res;
        """, PLAN_URL=PLAN_URL, PAGE_URL=PAGE_URL))
        self.assertEqual(set(out.values()), {0}, out)

    def test_keep_dom_live_fields_keep_focus(self):
        # F1: the API's duration_s / job.elapsed_s move while runs are open; the page patches the texts in place
        out = app(js("""
          const t = await H.boot({hash: $PAGE_URL});
          await t.timers.fire();
          const page = t.$("page");
          const st = cls(page, "st")[1];
          st.click();                                              // expanded
          const st0 = cls(page, "st")[0];
          st0.focus();
          const head = txt(cls(cls(page, "steps")[0], "bh")[0]);
          const body = JSON.parse(JSON.stringify(t.routes["/api/runs.json"].body));
          for (const r of body.runs) if (r.open) { r.duration_s = (r.duration_s || 0) + 120; if (r.job) r.job.elapsed_s += 120; }
          t.routes["/api/runs.json"] = {status: 200, body};
          const m0 = t.doc.mutations;
          await t.timers.fire();
          return {kept: st0.isConnected && st.isConnected && t.doc.activeElement === st0, expanded: st.getAttribute("aria-expanded"),
                  head, head2: txt(cls(cls(page, "steps")[0], "bh")[0]), touched: t.doc.mutations - m0};
        """, PAGE_URL=PAGE_URL))
        self.assertTrue(out["kept"])
        self.assertEqual(out["expanded"], "true")
        self.assertIn("running for 41m", out["head"])
        self.assertIn("running for 43m", out["head2"])           # the changed text is updated in place
        self.assertGreater(out["touched"], 0)
        self.assertLess(out["touched"], 10)                       # one text node, not the page

    def test_keep_dom_keyboard_keeps_focus(self):
        # F3: Enter / Space on a step row, an evidence row or a pager button keeps that element focused
        out = app(js("""
          const t = await H.boot({hash: $PAGE_URL});
          await t.timers.fire();
          const page = t.$("page");
          const key = (e, k) => { e.focus(); t.app.onKey({key: k, target: e, preventDefault() {}}); };
          const st = cls(page, "st")[0];
          key(st, "Enter");
          const ev = cls(page, "k-evidence")[0];
          key(ev, " ");
          const res = {step: [st.isConnected, st.getAttribute("aria-expanded")], ev: [ev.isConnected, ev.getAttribute("aria-expanded")]};
          key(st, "Enter");
          res.collapsed = [st.isConnected, st.getAttribute("aria-expanded"), t.doc.activeElement === st];
          await t.go("#/r/ccbridge");
          const two = cls(t.$("page"), "pg").find((b) => b.getAttribute("data-k") === "pg:2");
          two.focus(); two.click(); await t.settle();
          const next = cls(t.$("page"), "pg").find((b) => b.getAttribute("data-k") === "pg:next");
          res.pager = [two.isConnected, two.className, t.doc.activeElement === two, t.win.location.hash];
          next.focus(); next.click(); next.click(); await t.settle();
          res.next = [next.isConnected, t.win.location.hash, next.getAttribute("disabled")];
          return res;
        """, PAGE_URL=PAGE_URL))
        self.assertEqual(out["step"], [True, "true"])
        self.assertEqual(out["ev"], [True, "true"])
        self.assertEqual(out["collapsed"], [True, "false", True])
        self.assertEqual(out["pager"], [True, "pg on", True, "#/r/ccbridge?page=2"])
        self.assertEqual(out["next"], [True, "#/r/ccbridge?page=4", ""])

    def test_keep_dom_tab_scroll_select(self):
        out = app(js("""
          const t = await H.boot({hash: $PLAN_URL});
          await t.timers.fire();
          const graph = cls(t.$("page"), "graph")[0];
          graph.scrollLeft = 300;
          const body = JSON.parse(JSON.stringify(t.routes["/api/runs.json"].body));
          body.runs.find((r) => r.id === $API).status = "done";
          t.routes["/api/runs.json"] = {status: 200, body};
          await t.timers.fire();
          const res = {graph: [graph.isConnected, graph.scrollLeft]};
          await t.go($PLAN_URL + "/checklist");
          const tab = cls(t.$("page"), "subnav")[0].findAll((a) => a.getAttribute("aria-current") === "page")[0];
          body.runs.find((r) => r.id === $API).status = "failed";
          t.routes["/api/runs.json"] = {status: 200, body: JSON.parse(JSON.stringify(body))};
          await t.timers.fire();
          res.tab = [tab.isConnected, txt(tab), t.win.location.hash.endsWith("/checklist")];
          await t.go("#/r/ccbridge");
          const sel = t.$("page").findAll((e) => e.tagName === "SELECT")[0];
          sel.focus();
          body.runs[0].title = "something else";
          t.routes["/api/runs.json"] = {status: 200, body: JSON.parse(JSON.stringify(body))};
          await t.timers.fire();
          res.select = [sel.isConnected, t.doc.activeElement === sel, txt(t.$("page")).includes("something else")];
          return res;
        """, PLAN_URL=PLAN_URL, API=API))
        self.assertEqual(out["graph"], [True, 300])
        self.assertEqual(out["tab"], [True, "Checklist2/7", True])
        self.assertEqual(out["select"], [True, True, True])

    def test_keep_dom_graph_413(self):
        # F2: 413 is an answer (graph.json too large), not an outage: no banner, no back-off, a fallback with the link
        out = app(js("""
          const t = await H.boot({hash: $PAGE_URL});
          t.routes["/api/run/" + $PAGE + ".json"] = {status: 413, body: {error: "graph.json is larger than 16777216 bytes"}};
          t.app.state.graphs.clear(); t.app.state.cache.delete("/api/run/" + $PAGE + ".json");
          const n = t.srv.log.length;
          for (let i = 0; i < 3; i++) await t.timers.fire();
          const runsPolls = t.srv.log.slice(n).filter((l) => l.path.startsWith("/api/runs-delta.json")).length;
          const res = {banner: [t.$("banner").className, txt(t.$("banner"))], delays: t.timers.delays(), runsPolls,
                       note: txt(cls(t.$("page"), "note")[0]), link: hrefs(t.$("page")).some((h) => !h.startsWith("#/")),
                       kv: cls(t.$("page"), "kv").length};
          t.routes["/api/run/" + $PAGE + ".json"] = {status: 500, body: "boom"};
          t.app.state.graphs.clear(); t.app.state.cache.delete("/api/run/" + $PAGE + ".json");
          await t.timers.fire();
          res.err500 = [t.$("banner").className, t.timers.delays()];
          return res;
        """, PAGE_URL=PAGE_URL, PAGE=PAGE))
        self.assertEqual(out["banner"], ["banner hidden", ""])
        self.assertEqual(out["delays"], [1000])                        # running runs in the fixture
        self.assertEqual(out["runsPolls"], 3)
        self.assertEqual(out["note"], "graph too large to show here.")
        self.assertFalse(out["link"])                             # no classic graph link (R3g)
        self.assertEqual(out["kv"], 1)                            # the run summary from runs.json
        self.assertEqual(out["err500"], ["banner", [5000]])      # a server error still backs off

    def test_keep_dom_scroll_top_on_link(self):
        # F4: following a link opens the new page at its top; back restores the old offset
        out = app("""
          const t = await H.boot();
          t.win.scrollY = 300;
          t.linkTo("ccbridge", t.$("page")).click(); await t.settle(); await t.timers.fire();
          const y0 = t.win.scrollY;
          t.win.scrollY = 1500;
          const row = cls(t.$("page"), "row")[5];
          const href = row.getAttribute("href");
          const ev = row.click(); await t.settle(); await t.timers.fire();
          const res = {prevented: !!ev.defaultPrevented, hash: t.win.location.hash === href, y: t.win.scrollY, y0};
          t.win.scrollY = 40;
          t.win.history.go(-1); await t.settle();
          res.back = [t.win.location.hash, t.win.scrollY];
          t.win.history.go(1); await t.settle();
          res.fwd = [t.win.location.hash === href, t.win.scrollY];
          res.classic = t.links(t.$("page")).every((a) => a.getAttribute("href").startsWith("#/"));   // no graph.html (R3g)
          const n = t.win.pushes.length;
          res.newTab = !t.doc.dispatch("click", {target: t.links(t.$("page"))[0], metaKey: true}).defaultPrevented && t.win.pushes.length === n;
          t.win.history.go(-2); await t.settle();
          res.home = [t.win.location.hash, t.win.scrollY];
          return res;
        """)
        self.assertEqual(out["prevented"], True)
        self.assertTrue(out["hash"])
        self.assertEqual((out["y0"], out["y"]), (0, 0))
        self.assertEqual(out["back"], ["#/r/ccbridge", 1500])
        self.assertEqual(out["fwd"], [True, 40])
        self.assertEqual(out["home"], ["#/plans", 300])
        self.assertTrue(out["classic"])
        self.assertTrue(out["newTab"])

    def test_keep_dom_rebinds_and_select_value(self):
        # review fixes: a reused element built without a listener gets one (the pager's "‹ Previous" was disabled on
        # page 1), and a <select> keeps its value when the patcher moves one of its new options into the document
        out = app(js("""
          const t = await H.boot();
          await t.go("#/r/ccbridge");
          const pg = (k) => cls(t.$("page"), "pg").find((b) => b.getAttribute("data-k") === "pg:" + k);
          const prev = pg("prev");
          const wasDisabled = prev.getAttribute("disabled");
          pg("2").click(); await t.settle();
          const enabled = [prev.isConnected, prev.getAttribute("disabled")];
          prev.click(); await t.settle();
          const back = t.win.location.hash;
          const body = JSON.parse(JSON.stringify(t.routes["/api/runs.json"].body));
          const statuses = [...new Set(body.runs.filter((r) => r.project === "ccbridge").map((r) => r.status))].sort();
          const last = statuses[statuses.length - 1];
          await t.go("#/r/ccbridge?status=" + last);
          const sel = t.$("page").findAll((e) => e.tagName === "SELECT")[0];
          const before = sel.value;
          body.runs.push(Object.assign({}, body.runs.find((r) => r.id === $PAGE), {id: "t1127-110000-new-status", status: "aaa_new"}));
          t.routes["/api/runs.json"] = {status: 200, body};
          await t.timers.fire();
          const loading = await H.boot({hash: "#/r/ccbridge/run/t9999-not-there"});
          const onLoading = cls(loading.$("page"), "side")[0].findAll((e) => e.tagName === "A" && e.className === "on").length;
          return {wasDisabled, enabled, back, last, before, after: [sel.isConnected, sel.value], onLoading};
        """, PAGE=PAGE))
        self.assertEqual(out["wasDisabled"], "")
        self.assertEqual(out["enabled"], [True, None])
        self.assertEqual(out["back"], "#/r/ccbridge")
        self.assertEqual(out["before"], out["last"])
        self.assertEqual(out["after"], [True, out["last"]])
        self.assertEqual(out["onLoading"], 0)                    # an unknown run highlights nothing

    def test_keep_dom_live_duration_logic(self):
        # the API rounds open durations down to whole minutes: an open run under one minute shows "<1m", not "0s"
        out = run_node("""return [B.liveDur(0, true), B.liveDur(59, true), B.liveDur(30, false), B.liveDur(120, true),
                                  B.liveDur(null, true), B.liveDur(3700, true)];""")
        self.assertEqual(out, ["<1m", "<1m", "30s", "2m", "", "1h 01m"])

    # ---- R3d: numbered pages
    def test_pager_items_logic(self):
        out = run_node("""
          const L = Array.from({length: 45}, (_, i) => i);
          return {items: [[1, 1], [2, 3], [1, 9], [4, 9], [5, 9], [6, 9], [9, 9], [3, 7]].map(([c, p]) => B.pagerItems(c, p)),
                  rows: B.PAGE_ROWS, p3: B.pageOf(L, 3), p9: B.pageOf(L, 9).page, p0: B.pageOf(L, 0).page, none: B.pageOf([], 4),
                  route: [B.parseRoute("#/r/x?page=3").page, B.parseRoute("#/r/x?page=0").page, B.parseRoute("#/r/x?page=x").page,
                          B.routeHash(B.parseRoute("#/r/x?side=noplan&page=2")), B.routeHash(B.parseRoute("#/r/x?page=1")),
                          B.routeHash(B.parseRoute("#/r/x/plan/p1/tasks?page=2")), B.routeHash(B.parseRoute("#/r/x/plan/p1?page=2"))]};
        """)
        self.assertEqual(out["items"], [[1], [1, 2, 3], [1, 2, 3, 4, 5, "…", 9], [1, 2, 3, 4, 5, "…", 9],
                                        [1, "…", 4, 5, 6, "…", 9], [1, "…", 5, 6, 7, 8, 9], [1, "…", 5, 6, 7, 8, 9],
                                        [1, 2, 3, 4, 5, 6, 7]])
        self.assertEqual(out["rows"], 20)
        self.assertEqual(out["p3"], {"rows": list(range(40, 45)), "page": 3, "pages": 3})
        self.assertEqual((out["p9"], out["p0"]), (3, 1))
        self.assertEqual(out["none"], {"rows": [], "page": 1, "pages": 1})
        self.assertEqual(out["route"], [3, 1, 1, "#/r/x?side=noplan&page=2", "#/r/x", "#/r/x/plan/p1/tasks?page=2",
                                        "#/r/x/plan/p1?page=2"])   # the summary pages its unlinked tasks (nowave_grid)

    def test_pager_every_list(self):
        out = app(js("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const tpl = body.runs.find((r) => r.id === $PAGE);
          for (let i = 0; i < 22; i++) body.runs.push(Object.assign({}, tpl, {id: "t1120-0000" + String(i).padStart(2, "0") + "-extra", open: false,
                                                       status: "done", job: null, created: "2026-11-20T00:00:00Z", plan: $PLAN}));
          const t = await H.boot({hash: "#/r/ccbridge?page=2", routes: {"/api/runs.json": {status: 200, body}}});
          const page = t.$("page");
          const rows = () => cls(t.$("page"), "row").map((a) => a.getAttribute("href"));
          const pagerTxt = () => { const p = cls(t.$("page"), "pager")[0]; return p ? txt(p) : null; };
          const cur = () => txt(cls(t.$("page"), "pg").find((b) => b.className === "pg on"));
          const res = {deep: [rows().length, pagerTxt(), cur()]};
          const p2 = rows();
          cls(t.$("page"), "pg").find((b) => b.getAttribute("data-k") === "pg:3").click(); await t.settle();
          const p3 = [t.win.location.hash, JSON.stringify(rows()) !== JSON.stringify(p2)];
          t.win.history.go(-1); await t.settle();
          res.back = [t.win.location.hash, JSON.stringify(rows()) === JSON.stringify(p2)].concat(p3);
          await t.go("#/r/ccbridge?side=noplan");
          res.noplan = pagerTxt();
          await t.go("#/r/ccbridge?side=running");
          res.running = pagerTxt();
          await t.go($PLAN_URL + "/tasks");
          res.planTasks = [rows().length, pagerTxt()];
          await t.go($PLAN_URL + "/tasks?page=2");
          res.planTasks2 = rows().length;
          await t.go("#/r/ccbridge?page=99");
          res.clamped = [rows().length, cur()];
          await t.go("#/r/ccbridge?page=3");
          const f = t.$("filter"); f.value = "extra"; f.dispatch("input"); await t.settle();
          res.filter = t.win.location.hash;
          await t.go("#/r/ccbridge/plans");
          res.plans = pagerTxt();
          return res;
        """, PAGE=PAGE, PLAN=PLAN, PLAN_URL=PLAN_URL))
        self.assertEqual(out["deep"], [20, "‹ Previous12345Next ›", "2"])        # 85 runs: 5 pages
        self.assertEqual(out["back"], ["#/r/ccbridge?page=2", True, "#/r/ccbridge?page=3", True])
        self.assertEqual(out["noplan"], "‹ Previous123Next ›")                    # 58 tasks without a plan
        self.assertIsNone(out["running"])                                         # one page: no pager
        self.assertEqual(out["planTasks"], [20, "‹ Previous12Next ›"])            # 5 + 22 tasks of the plan
        self.assertEqual(out["planTasks2"], 7)
        self.assertEqual(out["clamped"], [5, "5"])
        self.assertEqual(out["filter"], "#/r/ccbridge?q=extra")                   # the filter resets to page 1
        self.assertIsNone(out["plans"])

    # ---- R3e: the repo's left column stays
    def test_fixed_sidebar(self):
        out = app(js("""
          const t = await H.boot();
          const side = () => { const s = cls(t.$("page"), "side")[0]; return s.findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href")); };
          const on = () => cls(t.$("page"), "side")[0].findAll((e) => e.tagName === "A" && e.className === "on").map((a) => txt(cls(a, "t")[0]));
          const res = {};
          for (const [k, h] of [["repo", "#/r/ccbridge"], ["plan", $PLAN_URL], ["planTasks", $PLAN_URL + "/tasks"],
                                ["task", $PAGE_URL], ["taskTl", $PAGE_URL + "/timeline"], ["loose", "#/r/ccbridge/run/" + $INFER],
                                ["noplan", "#/r/ccbridge/run/" + $NOPLAN]]) {
            await t.go(h); await t.timers.fire();
            res[k] = {side: side(), on: on(), bc: cls(t.$("page"), "bc").length ? txt(cls(t.$("page"), "bc")[0]) : null,
                      tabs: cls(t.$("page"), "subnav").length ? cls(t.$("page"), "subnav")[0].findAll((e) => e.tagName === "A").map(txt) : null};
          }
          return res;
        """, PLAN_URL=PLAN_URL, PAGE_URL=PAGE_URL, INFER=INFER, NOPLAN=NOPLAN))
        base = out["repo"]["side"]
        for k in ("plan", "planTasks", "task", "taskTl", "loose", "noplan"):
            self.assertEqual(out[k]["side"], base, k)            # the same column everywhere
        self.assertEqual(out["repo"]["on"], ["All runs"])
        self.assertEqual(out["plan"]["on"], ["Run board: one page for a whole run"])
        self.assertEqual(out["planTasks"]["on"], ["Run board: one page for a whole run"])
        self.assertEqual(out["task"]["on"], ["Run board: one page for a whole run"])    # a task highlights its plan
        self.assertEqual(out["loose"]["on"], ["Run board: one page for a whole run"])   # inferred_plan counts too
        self.assertEqual(out["noplan"]["on"], ["Tasks without a plan"])
        self.assertIsNone(out["repo"]["bc"])
        self.assertEqual(out["plan"]["bc"], "ccbridge/Run board: one page for a whole run")
        self.assertEqual(out["task"]["bc"], "ccbridge/Run board: one page for a whole run/ccbridge — the run board page "
                                            "(one tab for a whole run: plan + all its tasks)")
        self.assertEqual(out["plan"]["tabs"], ["Summary", "Tasks5", "Checklist2/7", "Timeline2"])
        self.assertEqual(out["task"]["tabs"], ["Steps5", "Timeline8"])
        self.assertTrue(out["noplan"]["bc"].startswith("ccbridge/"))
        self.assertEqual(out["noplan"]["bc"].count("/"), 1)


class NeedsSplit(unittest.TestCase):
    """"Needs you" is Ve's: only NEED items with who == "ve"; Claude's (the orchestrator's) items sit in a quiet panel."""

    def test_needs_split_normalize(self):
        out = run_node("""
          const doc = {runs: [], needs: [
            {run: "a", project: "p", kind: "decision", who: "ve", text: "push?"},
            {run: "b", project: "p", kind: "finish", who: "orchestrator", text: "x"},
            {run: "c", project: "p", kind: "question", text: "no who"},
            {run: "d", project: "p", kind: "verify", who: "VE", text: "not exactly ve"}]};
          const n = B.normalizeRuns(doc);
          return {needs: n.needs.map((x) => [x.run, x.kind, x.who]), handling: n.handling.map((x) => [x.run, x.who]),
                  tab: B.tabTitle(n.needs)};
        """)
        self.assertEqual(out["needs"], [["a", "decision", "ve"]])
        self.assertEqual(out["handling"], [["b", "orchestrator"], ["c", "orchestrator"], ["d", "orchestrator"]])
        self.assertEqual(out["tab"], "(1) ccbridge")

    def test_needs_split_sentences(self):
        out = run_node("""
          const n = (kind, node) => ({run: "r1", project: "p", kind, node: node || null, text: "x"});
          return [B.handlingSentence(n("finish")), B.handlingSentence(n("question", "P1")), B.handlingSentence(n("verify", "P3")),
                  B.handlingSentence(n("proposal", "P5")), B.handlingSentence(n("job_ended")),
                  B.handlingChip(["finish"]), B.handlingChip(["verify", "finish"]), B.handlingChip(["job_ended"])];
        """)
        self.assertEqual(out, ["Ready to merge — Claude is checking it", "Claude answers a worker question",
                               "Claude verifies P3", "Proposed problem P5 waits for Claude",
                               "Job ended — Claude decides the next step", "ready to merge", "Claude reviewing",
                               "Claude reviewing"])

    def test_needs_split_home_two_panels(self):
        out = app("""
          const t = await H.boot();
          const page = t.$("page");
          const aside = page.findAll((e) => e.tagName === "ASIDE")[0];
          const boxes = cls(aside, "box");
          const quiet = boxes.find((b) => b.hasClass("quiet"));
          return {heads: boxes.map((b) => txt(cls(b, "bh")[0])), tab: t.doc.title,
                  ve: cls(aside, "nrow").map((a) => txt(cls(a, "tt")[0])),
                  orch: cls(quiet, "hrow").map((a) => [txt(cls(a, "tt")[0]), txt(cls(a, "sub")[0]), a.getAttribute("href")]),
                  purple: cls(quiet, "need").length + cls(quiet, "i-need").length + cls(quiet, "nrow").length,
                  quietAfterNeeds: boxes.indexOf(quiet) === 1};
        """)
        self.assertEqual(out["heads"][:2], ["Needs you2", "Claude is handling (4)"])
        self.assertEqual(out["tab"], "(2) ccbridge")
        self.assertTrue(all(v.startswith("Your decision: ") for v in out["ve"]) and len(out["ve"]) == 2)
        self.assertEqual([o[0] for o in out["orch"]], ["Claude answers a worker question", "Claude verifies P2",
                                                       "Proposed problem P4 waits for Claude",
                                                       "Job ended — Claude decides the next step"])
        self.assertTrue(out["orch"][0][1].startswith("ccbridge — the run board page"))     # the run's title
        self.assertEqual(out["orch"][0][2], PAGE_URL + "?p=P1.S1")                         # a click opens the run
        self.assertEqual(out["purple"], 0)
        self.assertTrue(out["quietAfterNeeds"])

    def test_token_audit_followup_label(self):
        """A held follow-up: nobody has started it, so neither its line nor its row says that Claude handles it."""
        out = app(js("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const tpl = body.runs.find((r) => r.id === $PAGE), id = "t1202-215500-token-audit";
          body.runs.unshift(Object.assign({}, tpl, {id, title: "Token audit: apply safe changes", status: "held", job: null, plan: null}));
          body.needs = [{run: id, project: "ccbridge", kind: "audit_followup", node: null, who: "orchestrator", text: "x"}];
          const boot = (hash) => H.boot({hash, routes: {"/api/runs.json": {status: 200, body}}});
          const t = await boot("#/plans");
          const quiet = cls(t.$("page"), "box").find((b) => b.hasClass("quiet"));
          const line = cls(quiet, "hrow").map((a) => txt(cls(a, "tt")[0]));
          const row = cls((await boot("#/r/ccbridge")).$("page"), "row").find((a) => (a.getAttribute("href") || "").includes(id));
          return {line, tab: t.doc.title, chip: cls(row, "chip").map(txt), icon: cls(row, "i-queue").length,
                  mixed: [B.handlingChip(["audit_followup", "verify"]), B.handlingChip([])]};
        """, PAGE=PAGE))
        self.assertEqual(out["line"], ["Token audit: waiting for this repo's orchestrator"])
        self.assertIn("waiting for orchestrator", out["chip"])
        self.assertNotIn("Claude reviewing", out["chip"])
        self.assertEqual((out["tab"], out["icon"]), ("ccbridge", 1))          # never one of Ve's "Needs you"
        self.assertEqual(out["mixed"], ["Claude reviewing", "Claude reviewing"])

    def test_handling_line_layout(self):
        """Live check: handling lines used `.row`'s 4-column grid (text squeezed to a word per line, run line clipped)."""
        css = read("board.css")
        cols = {}
        for sels, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
            m = re.search(r"grid-template-columns:([^;]+)", body)
            for sel in (x.strip() for x in sels.split(",")):
                if m:
                    cols[sel] = m.group(1).strip()
        self.assertEqual(cols.get(".row.hrow"), cols.get(".row.nrow"))
        self.assertEqual(cols.get(".row.hrow"), "20px minmax(0,1fr)")
        out = app("""
          const t = await H.boot();
          const aside = t.$("page").findAll((e) => e.tagName === "ASIDE")[0];
          const els = (e) => e.childNodes.filter((c) => c.nodeType === 1);
          const shape = (a) => els(a).map((c) => c.className + ":" + els(c).map((d) => d.className).join(","));
          const quiet = cls(aside, "box").find((b) => b.hasClass("quiet"));
          return {need: shape(cls(aside, "nrow")[0]), hand: cls(quiet, "hrow").map(shape),
                  subs: cls(quiet, "hrow").map((a) => txt(cls(a, "sub")[0]))};
        """)
        self.assertEqual(out["need"][1], "mid:tt,sub")
        self.assertTrue(out["hand"])
        for h in out["hand"]:
            self.assertEqual(len(h), 2)
            self.assertEqual(h[1], out["need"][1])
        self.assertTrue(all(" · " in s and s.split(" · ")[0] for s in out["subs"]))

    def test_needs_split_only_orchestrator_items(self):
        """Ve's report: two `finish` items for settled runs showed as "Needs you"; they are Claude's."""
        out = app(js("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          body.needs = [{run: $PAGE, project: "ccbridge", kind: "finish", node: null, text: "settled"},
                        {run: $API, project: "ccbridge", kind: "finish", node: null, who: "orchestrator", text: "settled"}];
          body.repos.forEach((x) => { x.needs = 0; });
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          const home = {text: txt(t.$("page")), nrow: cls(t.$("page"), "nrow").length, tab: t.doc.title,
                        orch: cls(t.$("page"), "hrow").map((a) => txt(cls(a, "tt")[0])), badges: cls(t.$("page"), "need").map(txt)};
          await t.go("#/r/ccbridge/needs");
          const tabPage = {text: txt(t.$("page")), nav: txt(t.$("nav"))};
          await t.go("#/r/ccbridge?side=claude");
          const side = cls(t.$("page"), "side")[0].findAll((e) => e.tagName === "A").map(txt);
          const rows = cls(t.$("page"), "row").filter((r) => !r.hasClass("nrow"));
          return {home, tabPage, side, title: txt(cls(t.$("page"), "title")[0]),
                  chips: rows.map((r) => txt(cls(r, "chip")[0])), purple: rows.map((r) => cls(r, "need").length)};
        """, PAGE=PAGE, API=API))
        self.assertEqual(out["home"]["nrow"], 0)
        self.assertIn("Nothing needs your decision.", out["home"]["text"])
        self.assertEqual(out["home"]["tab"], "ccbridge")
        self.assertEqual(out["home"]["orch"], ["Ready to merge — Claude is checking it"] * 2)
        self.assertEqual(out["home"]["badges"], ["0"])                    # the Needs you header count only
        self.assertIn("Nothing needs your decision.", out["tabPage"]["text"])
        self.assertEqual(out["tabPage"]["nav"], "HomePlansTerminalEurekaMapMachine")
        self.assertIn("Needs you0", out["side"])
        self.assertIn("Waiting on Claude2", out["side"])
        self.assertEqual(out["title"], "Waiting on Claude")
        self.assertEqual(out["chips"], ["ready to merge", "ready to merge"])
        self.assertEqual(out["purple"], [0, 0])


# JS: boot the plan page with plan_graph.json changed by `edit(g)` (and runs.json by `editRuns(body)`)
NOWAVE_BOOT = """
const bootWith = async (hash, edit, editRuns) => {
  const g = JSON.parse(JSON.stringify(H.fixture("plan_graph.json")));
  const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
  edit(g); if (editRuns) editRuns(body);
  const t = await H.boot({hash, routes: {"/api/runs.json": {status: 200, body},
                                         ["/api/run/" + $PLAN + ".json"]: {status: 200, body: g}}});
  await t.timers.fire();
  return t;
};
const step = (id, title, status) => ({id, kind: "problem", title, status: status || "todo", parent: null});
const unwave = (g) => { for (const n of g.nodes) if (n.kind === "problem") n.title = n.title.replace(/^(P\\d+:)\\s*wave \\d+:/i, "$1"); };
const card = (j) => [txt(cls(j, "jn")[0]), txt(cls(j, "d")[0]), j.className, j.getAttribute("href")];
"""


@unittest.skipIf(NODE is None, "node not installed")
class NoWaveGrid(unittest.TestCase):
    """A plan without wave labels shows its steps as a wrapping grid in plan order; a wave of more than 6 boxes
    wraps into sub-columns; unlabeled steps of a waved plan go into a "Steps without a wave" row below the graph;
    the "Not linked to a step" section is paged (20 rows) like the run lists."""

    def test_nowave_grid_layout_logic(self):
        out = run_node("""
          const n = B.normalizeRuns(H.fixture("runs.json"));
          const plan = n.runs.find((r) => r.id === %s);
          const nodes = [10, 2, 1, 9, 3].map((i) => ({id: "P" + i, kind: "problem", title: "P" + i + ": step " + i, status: "todo"}));
          const flat = B.planLayout(plan, B.normalizeGraph({nodes}), n.runs);
          const mixed = B.planLayout(plan, B.normalizeGraph(H.fixture("plan_graph.json")), n.runs);
          const g2 = H.fixture("plan_graph.json"); g2.nodes.push({id: "P8", kind: "problem", title: "P8: no label", status: "todo"});
          const loose = B.planLayout(plan, B.normalizeGraph(g2), n.runs);
          return {flat: [flat.grid.map((s) => s.pid), flat.cols.length, flat.loose.length],
                  mixed: [mixed.grid, mixed.cols.map((c) => c.label), mixed.loose.length],
                  loose: [loose.grid, loose.cols.map((c) => c.label), loose.loose.map((s) => s.pid)],
                  none: B.planLayout(plan, null, n.runs).cols.map((c) => c.label),
                  empty: B.planLayout(plan, B.normalizeGraph({nodes: []}), n.runs),
                  chunks: [B.chunk([1, 2, 3, 4, 5, 6, 7, 8], B.COL_MAX), B.chunk([1, 2, 3, 4, 5, 6], 6), B.chunk([], 6)]};
        """ % json.dumps(PLAN))
        self.assertEqual(out["flat"], [["P1", "P2", "P3", "P9", "P10"], 0, 0])        # plan order, numeric
        self.assertEqual(out["mixed"], [None, ["Wave 1", "Wave 2", "Wave 3"], 0])
        self.assertEqual(out["loose"], [None, ["Wave 1", "Wave 2", "Wave 3"], ["P8"]])  # never a "No wave" column
        self.assertEqual(out["none"], ["Tasks"])
        self.assertEqual(out["empty"], {"grid": None, "cols": [], "loose": []})
        self.assertEqual(out["chunks"], [[[1, 2, 3, 4, 5, 6], [7, 8]], [[1, 2, 3, 4, 5, 6]], [[]]])

    def test_nowave_grid_renders_grid_in_plan_order(self):
        out = app(js(NOWAVE_BOOT + """
          const t = await bootWith($PLAN_URL, (g) => {
            unwave(g);
            for (let i = 8; i <= 11; i++) g.nodes.push(step("P" + i, "P" + i + ": extra step " + i));
          });
          const graph = cls(t.$("page"), "graph")[0];
          return {cls: graph.className, cols: cls(graph, "col").length, links: cls(graph, "link").length,
                  nowave: cls(t.$("page"), "nowave").length,
                  ids: cls(graph, "job").map((j) => (txt(cls(j, "js")[0]) || txt(cls(j, "jn")[0])).split(" · ")[0]),
                  cards: cls(graph, "job").map(card)};
        """, PLAN=PLAN, PLAN_URL=PLAN_URL))
        self.assertEqual(out["cls"], "graph sgrid")
        self.assertEqual((out["cols"], out["links"], out["nowave"]), (0, 0, 0))       # no columns at all
        self.assertEqual(out["ids"], ["P%d" % i for i in range(1, 12)])               # P1 ... P11, plan order
        # the same card content as the wave boxes: linked task title + duration, "waits" for an unlinked step
        self.assertEqual(out["cards"][0], ["ccbridge — the run board API (read-only JSON for the page)", "2h 56m",
                                           "job on", "#/r/ccbridge/run/" + API])
        self.assertEqual(out["cards"][4], ["P5 · merge API + page, live check on 8765", "waits", "job ghost", None])
        self.assertEqual(out["cards"][6][:3], ["P7 · Ve approves the screenshots", "done", "job"])

    def test_nowave_grid_wave_wraps_past_six(self):
        out = app(js(NOWAVE_BOOT + """
          const t = await bootWith($PLAN_URL, (g) => {
            for (let i = 8; i <= 12; i++) g.nodes.push(step("P" + i, "P" + i + ": wave 1: more " + i));     // wave 1: 8 boxes
            for (let i = 13; i <= 18; i++) g.nodes.push(step("P" + i, "P" + i + ": wave 3: more " + i));    // wave 3: 2 + 6 = 8 boxes
          });
          const graph = cls(t.$("page"), "graph")[0];
          return {cls: graph.className,
                  cols: cls(graph, "col").map((c) => [txt(c.childNodes[0]), cls(c, "wcol").map((w) => cls(w, "job").length)]),
                  ids: cls(cls(graph, "col")[0], "job").map((j) => (txt(cls(j, "js")[0]) || txt(cls(j, "jn")[0])).split(" · ")[0])};
        """, PLAN=PLAN, PLAN_URL=PLAN_URL))
        self.assertEqual(out["cls"], "graph")
        self.assertEqual(out["cols"], [["Wave 1", [6, 2]], ["Wave 2", [2]], ["Wave 3", [6, 2]]])
        self.assertTrue(all(n <= 6 for _, subs in out["cols"] for n in subs))       # no column taller than 6
        self.assertEqual(out["ids"], ["P1", "P2", "P3", "P8", "P9", "P10", "P11", "P12"])  # top to bottom, then over

    def test_nowave_grid_unlabeled_steps_row(self):
        out = app(js(NOWAVE_BOOT + """
          const t = await bootWith($PLAN_URL, (g) => {
            g.nodes.push(step("P9", "P9: tidy the README"), step("P8", "P8: no label either", "done"));
          });
          const page = t.$("page");
          const graph = cls(page, "graph")[0];
          const row = cls(page, "nowave")[0];
          const box = graph.parentNode;
          return {cols: cls(graph, "col").map((c) => txt(c.childNodes[0])),
                  head: txt(row.childNodes[0]), grid: row.childNodes[1].className,
                  ids: cls(row, "job").map((j) => txt(cls(j, "jn")[0])),
                  below: box.childNodes.indexOf(row) === box.childNodes.indexOf(graph) + 1,
                  inGraph: cls(graph, "job").some((j) => txt(j).includes("tidy the README"))};
        """, PLAN=PLAN, PLAN_URL=PLAN_URL))
        self.assertEqual(out["cols"], ["Wave 1", "Wave 2", "Wave 3"])                 # no "No wave" column
        self.assertEqual(out["head"], "Steps without a wave")
        self.assertEqual(out["grid"], "sgrid")
        self.assertEqual(out["ids"], ["P8 · no label either", "P9 · tidy the README"])
        self.assertTrue(out["below"])
        self.assertFalse(out["inGraph"])

    def test_nowave_grid_unlinked_section_pager(self):
        out = app(js(NOWAVE_BOOT + """
          const extra = (body) => {
            const tpl = body.runs.find((r) => r.id === $INFER);
            for (let i = 0; i < 24; i++) body.runs.push(Object.assign({}, tpl, {id: "t1120-0000" + String(i).padStart(2, "0") + "-loose",
                                                         title: "loose " + i, open: false, status: "done", job: null}));
          };
          const t = await bootWith($PLAN_URL, () => {}, extra);
          const sec = () => cls(t.$("page"), "unlinked")[0];
          const pg = () => { const p = cls(t.$("page"), "pager")[0]; return p ? txt(p) : null; };
          const res = {p1: [cls(sec(), "row").length, txt(cls(sec(), "bh")[0]), pg()]};
          cls(t.$("page"), "pg").find((b) => b.getAttribute("data-k") === "pg:2").click(); await t.settle(); await t.timers.fire();
          res.p2 = [t.win.location.hash, cls(sec(), "row").length, cls(t.$("page"), "graph").length];
          await t.go($PLAN_URL);
          res.back = cls(sec(), "row").length;
          return res;
        """, PLAN=PLAN, PLAN_URL=PLAN_URL, INFER=INFER))
        self.assertEqual(out["p1"], [20, "Not linked to a step25", "‹ Previous12Next ›"])
        self.assertEqual(out["p2"], [PLAN_URL + "?page=2", 5, 1])                     # the graph stays
        self.assertEqual(out["back"], 20)

    def test_nowave_grid_css(self):
        css = read("board.css")
        rule = lambda sel: re.search(r"(?:^|})" + re.escape(sel) + r"\{([^}]*)\}", css, re.M).group(1)
        self.assertIn("grid-template-columns:repeat(auto-fill,minmax(260px,1fr))", rule(".sgrid"))
        self.assertIn("display:grid", rule(".graph.sgrid"))                            # beats .graph's flex
        self.assertIn("flex:0 0 240px", rule(".wcol"))
        self.assertIn("display:flex", rule(".wcols"))


@unittest.skipIf(NODE is None, "node not installed")
class TokenUsage(unittest.TestCase):
    """Round 4: tokens per repo (meta line + tooltip), alert chips, the home page's Token usage box, run row tokens."""

    def test_token_usage_format_logic(self):
        out = run_node("""
          const f = [0, 950, 999.6, 8200, 12345, 404e6, 1.4e9, 9960, 999960, 84e6, 310000, 9.96e9, null, "x"].map(B.fmtTokens);
          const t = B.normTokens({input: 1200, cache_write: 3.4e6, cache_read: 1.2e9, output: 50000, total: 1203451200,
                                  usd: 12.345, sessions: 3});
          const rows = B.usageRows([{project: "a", tokens_7d: {total: 100}}, {project: "b", tokens_7d: {total: 400}},
            {project: "c", tokens_7d: {total: 0}}, {project: "d", tokens_7d: null}, {project: "e", tokens_7d: {total: 1}}], 2);
          const seven = B.usageRows(Array.from({length: 9}, (_, i) => ({project: "p" + i, tokens_7d: {total: i + 1}}))).length;
          return {f, t, parts: B.tokenParts(t).map((p) => [p.label, p.pct, p.level]), hit: B.fmtPct(B.cacheHit(t)),
                  ints: [B.fmtInt(1203451200), B.fmtInt(950), B.fmtInt(null)],
                  pcts: [0, 0.0004, 0.0412, 0.123, 1, 2, null].map(B.fmtPct), nohit: B.cacheHit(B.normTokens({output: 5})),
                  bad: [B.normTokens(null), B.normTokens({input: -5, total: "x"}).total],
                  rows, seven, chips: B.ALERT_CHIP};
        """)
        self.assertEqual(out["f"], ["0", "950", "1.0k", "8.2k", "12k", "404M", "1.4B", "10k", "1.0M", "84M", "310k",
                                    "10B", "", ""])
        self.assertEqual(out["t"]["total"], 1203451200)
        self.assertEqual(out["parts"], [["Input", "0%", 1], ["Cache write", "0.3%", 1], ["Cache read", "100%", 20],
                                        ["Output", "0%", 1]])
        self.assertEqual(out["hit"], "100%")
        self.assertEqual(out["ints"], ["1,203,451,200", "950", ""])
        self.assertEqual(out["pcts"], ["0%", "0%", "4.1%", "12%", "100%", "100%", ""])
        self.assertIsNone(out["nohit"])
        self.assertEqual(out["bad"], [None, 0])
        self.assertEqual(out["rows"], [{"project": "b", "total": 400, "level": 20}, {"project": "a", "total": 100, "level": 5}])
        self.assertEqual(out["seven"], 6)
        self.assertEqual(out["chips"], {"cache": "low cache reuse", "burn": "burning fast"})

    def test_token_usage_repo_row_and_chips(self):
        out = app("""
          const t = await H.boot();
          const repos = cls(t.$("page"), "repo");
          const row = (k) => repos.find((r) => r.getAttribute("data-k") === "repo:" + k);
          const chips = (r) => cls(r, "warn").map((c) => [txt(c), c.getAttribute("title"), c.className]);
          const tok = (r) => { const e = cls(r, "tok")[0]; return e ? [txt(e), e.getAttribute("title")] : null; };
          const h3 = (r) => r.findAll((e) => e.tagName === "H3")[0];
          return {cc: chips(row("ccbridge")), lab: chips(row("labhand")), mast: chips(row("mast")),
                  ccTok: tok(row("ccbridge")), mastTok: tok(row("mast")), wb: tok(row("wb-tmp")),
                  chipInH3: cls(h3(row("labhand")), "warn").length,
                  meta: txt(cls(row("mast"), "m")[0])};
        """)
        self.assertEqual(out["cc"], [["burning fast", None, "tokb chip warn"]])        # Round 5: no tooltip, a button
        self.assertEqual(out["lab"], [["low cache reuse", None, "tokb chip warn"]])
        self.assertEqual(out["mast"], [])
        self.assertEqual(out["chipInH3"], 1)                                   # right after the name
        self.assertEqual(out["mastTok"][0], "1.4B tokens")
        self.assertIsNone(out["mastTok"][1])
        self.assertEqual(out["ccTok"][0], "4.8B tokens")
        self.assertEqual(out["wb"][0], "4.3M tokens")
        self.assertEqual(out["meta"], " 1 running23 runs1.4B tokensupdated 1 min ago")   # after the run count
        css = read("board.css")
        rule = lambda sel: re.search(r"(?:^|})" + re.escape(sel) + r"\{([^}]*)\}", css, re.M).group(1)
        self.assertIn("color:var(--run)", rule(".chip.warn"))                 # amber, the theme's own colour

    def test_token_usage_box(self):
        out = app("""
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          const box = () => cls(t.$("page"), "usage")[0];
          const b = box();
          const heads = cls(t.$("page"), "bh").map((h) => txt(h));
          const res = {order: heads.slice(-2), head: txt(cls(b, "bh")[0]),
                       alerts: cls(b, "ualert").map((a) => [txt(a), a.getAttribute("href"), a.getAttribute("title")]),
                       rows: cls(b, "urow").map((a) => [txt(cls(a, "un")[0]), cls(a, "ubar")[0].childNodes[0].className,
                                                        txt(cls(a, "uv")[0]), a.getAttribute("href")]),
                       tip: cls(b, "uv")[0].getAttribute("title"),
                       inAside: b.parentNode.tagName};
          const row0 = cls(b, "urow")[0];
          await t.timers.fire(); await t.timers.fire();
          res.stable = [box() === b, cls(box(), "urow")[0] === row0];
          body.repos[0].alerts.push({kind: "burn", level: "warn", value: 310000, text: "job context 310k per turn"});
          await t.timers.fire();
          res.two = [cls(box(), "ualert").map((a) => a.getAttribute("data-k")), cls(t.$("page"), "warn").length];
          for (const x of body.repos) { x.tokens_7d = Object.assign({}, x.tokens_7d, {total: 0}); x.alerts = []; }
          body.usage.total_7d.total = 0;
          await t.timers.fire();
          res.empty = [txt(cls(box(), "bh")[0]), txt(cls(box(), "empty")[0]), cls(box(), "urow").length];
          delete body.usage;
          for (const x of body.repos) { delete x.tokens; delete x.tokens_7d; delete x.alerts; }
          await t.timers.fire();
          res.old = [txt(cls(box(), "bh")[0]), txt(cls(box(), "empty")[0]), cls(t.$("page"), "tok").length];
          return res;
        """)
        self.assertEqual(out["order"], ["Running now4 of 8 slots", "Token usageLast 7 days · 4.0B"])
        self.assertEqual(out["inAside"], "ASIDE")
        self.assertEqual(out["alerts"], [
            ["ccbridge burning fast: 84M tokens in 24 h, 4.1x its usual day", "#/r/ccbridge", None],
            ["labhand low cache reuse: cache hit 82% (7 d), below 90%", "#/r/labhand", None]])
        self.assertEqual(out["rows"], [["ccbridge", "w20", "2.4B", "#/r/ccbridge"], ["mast", "w7", "865M", "#/r/mast"],
                                       ["labhand", "w4", "456M", "#/r/labhand"],
                                       ["trafficforge", "w2", "259M", "#/r/trafficforge"],
                                       ["wb-tmp", "w1", "4.3M", "#/r/wb-tmp"]])
        self.assertIsNone(out["tip"])
        self.assertEqual(out["stable"], [True, True])
        self.assertEqual(out["two"], [["ua:ccbridge:0", "ua:ccbridge:1", "ua:labhand:0"], 2])   # one chip per kind
        self.assertEqual(out["empty"], ["Token usageLast 7 days · 0", "No sessions in the last 7 days.", 0])
        self.assertEqual(out["old"], ["Token usageLast 7 days · 0", "No sessions in the last 7 days.", 0])

    def test_token_usage_run_rows(self):
        out = app("""
          const t = await H.boot({hash: "#/r/mast"});
          const rows = cls(t.$("page"), "row").filter((a) => cls(a, "meta").length);
          const toks = rows.map((a) => cls(cls(a, "meta")[0], "tok")[0]).filter(Boolean);
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const r0 = body.runs.find((r) => r.project === "mast");
          return {n: [rows.length, toks.length], first: [txt(toks[0]), toks[0].getAttribute("title")],
                  want: r0.tokens.total};
        """)
        self.assertGreater(out["n"][0], 0)
        self.assertEqual(out["n"][0], out["n"][1])                             # every run row with sessions
        self.assertIsNone(out["first"][1])
        self.assertRegex(out["first"][0], r"^[0-9.]+[kMB]?$")


@unittest.skipIf(NODE is None, "node not installed")
class TokenDetails(unittest.TestCase):
    """Round 5: every token count and alert chip is a button opening one large details dialog (no tooltips)."""
    PRE = """
      const dlgs = (t) => cls(t.doc.body, "dlgbk");
      const panel = (t) => cls(t.doc.body, "dlg")[0];
      const btn = (t, k) => cls(t.$("page"), "tokb").find((b) => b.getAttribute("data-k") === k);
      const texts = (root, c) => cls(root, c).map(txt);
    """

    def test_token_details_open_on_click_content(self):
        out = app(self.PRE + """
          const t = await H.boot();
          const b = btn(t, "tk:repo:ccbridge");
          const shape = [b.tagName, b.getAttribute("type"), b.getAttribute("aria-haspopup"), b.getAttribute("aria-expanded"),
                         txt(b), b.className];
          const ev = b.click();
          await t.settle();
          const p = panel(t);
          const b2 = btn(t, "tk:repo:ccbridge");
          return {shape, prevented: !!ev.defaultPrevented, hash: t.win.location.hash, n: dlgs(t).length,
                  inBody: dlgs(t)[0].parentNode === t.doc.body,
                  role: [p.getAttribute("role"), p.getAttribute("aria-modal"), p.getAttribute("aria-label")],
                  title: texts(p, "dtitle"), big: texts(p, "dbig"), exact: txt(cls(cls(p, "dtot")[0], "dmu")[0]),
                  parts: cls(p, "dpart").map((r) => [txt(cls(r, "dl")[0]), txt(cls(r, "dn")[0]),
                                                     cls(r, "ubar")[0].childNodes[0].className, txt(cls(r, "dpc")[0])]),
                  facts: cls(cls(p, "dfacts")[0], "dfacts")[0] ? null : cls(p, "dfacts")[0].childNodes.map(txt),
                  wins: cls(p, "dwin").map((r) => [txt(cls(r, "dl")[0]), txt(cls(r, "dn")[0]), txt(cls(r, "dmu")[0])]),
                  alerts: cls(p, "dalert").map((a) => [txt(cls(a, "dak")[0]), txt(cls(a, "dat")[0]), txt(cls(a, "dmu")[0])]),
                  expanded: [b2 === b, b.getAttribute("aria-expanded")],
                  focus: t.doc.activeElement && t.doc.activeElement.className};
        """)
        self.assertEqual(out["shape"], ["BUTTON", "button", "dialog", "false", "4.8B tokens", "tokb tok"])
        self.assertTrue(out["prevented"])                                     # inside no link, still no navigation
        self.assertEqual(out["hash"], "#/plans")
        self.assertEqual((out["n"], out["inBody"]), (1, True))
        self.assertEqual(out["role"], ["dialog", "true", "Token usage: ccbridge"])
        self.assertEqual(out["title"], ["ccbridge"])
        self.assertEqual(out["big"], ["4.8B tokens"])
        self.assertRegex(out["exact"], r"^[0-9,]+ in total$")
        self.assertEqual([r[0] for r in out["parts"]], ["Input", "Cache write", "Cache read", "Output"])
        self.assertTrue(all(re.match(r"^[0-9.]+[kMB]?$", r[1]) and re.match(r"^w\d+$", r[2]) and r[3].endswith("%")
                            for r in out["parts"]), out["parts"])
        self.assertTrue(out["facts"][0].startswith("Cache hit ") and out["facts"][0].endswith("%"))
        self.assertRegex(out["facts"][1], r"^\d+ sessions?$")
        self.assertRegex(out["facts"][2], r"^≈ \$[0-9.]+ at API prices \(subscription: not billed\)$")
        self.assertEqual([w[:2] for w in out["wins"]], [["Last 7 days", "2.4B"], ["Last 24 hours", "393M"]])
        self.assertIn("9 sessions", out["wins"][1][2])
        self.assertEqual(out["alerts"][0][:2], ["burning fast", "84M tokens in 24 h, 4.1x its usual day"])
        self.assertIn("rotate", out["alerts"][0][2])
        self.assertEqual(out["expanded"], [True, "true"])
        self.assertEqual(out["focus"], "dclose dfoc")                         # focus moves into the dialog

    def test_token_details_enter_esc_close_backdrop_focus(self):
        out = app(self.PRE + """
          const t = await H.boot();
          const res = {};
          const b = btn(t, "al:labhand:cache");
          b.focus();
          const k = t.doc.dispatch("keydown", {key: "Enter", target: b});
          await t.settle();
          res.enter = [!!k.defaultPrevented, dlgs(t).length, texts(panel(t), "dtitle"), texts(panel(t), "dak"),
                       t.doc.activeElement.className];
          t.doc.dispatch("keydown", {key: "/", target: t.doc.activeElement});           // modal: no filter shortcut
          const tab = t.doc.dispatch("keydown", {key: "Tab", target: t.doc.activeElement});
          res.trap = [t.doc.activeElement.className, !!tab.defaultPrevented];
          t.$("filter").focus();                                                      // focus escaped: Tab brings it back
          t.doc.dispatch("keydown", {key: "Tab", shiftKey: true, target: t.$("filter")});
          res.back = t.doc.activeElement.className;
          t.doc.dispatch("keydown", {key: "Escape", target: t.doc.activeElement});
          await t.settle();
          res.esc = [dlgs(t).length, t.doc.activeElement === btn(t, "al:labhand:cache"), b.getAttribute("aria-expanded")];
          const r = btn(t, "tk:repo:mast");
          r.focus();
          t.doc.dispatch("keydown", {key: " ", target: r});
          await t.settle();
          res.space = texts(panel(t), "dtitle");
          cls(panel(t), "dclose")[0].click();
          await t.settle();
          res.x = [dlgs(t).length, t.doc.activeElement === btn(t, "tk:repo:mast")];
          const u = btn(t, "tk:u7:trafficforge");
          u.click(); await t.settle();
          const bk = dlgs(t)[0];
          bk.dispatch("click", {target: panel(t)});                                  // a click inside the panel
          res.inside = dlgs(t).length;
          bk.dispatch("click", {target: bk});                                        // on the backdrop
          await t.settle();
          res.bk = [dlgs(t).length, t.doc.activeElement === btn(t, "tk:u7:trafficforge")];
          btn(t, "tk:repo:mast").click(); await t.settle();
          const p1 = panel(t);
          btn(t, "tk:repo:labhand").click(); await t.settle();                         // another count replaces it
          res.replace = [dlgs(t).length, panel(t) === p1, texts(panel(t), "dtitle"),
                         btn(t, "tk:repo:mast").getAttribute("aria-expanded"), btn(t, "tk:repo:labhand").getAttribute("aria-expanded")];
          return res;
        """)
        self.assertEqual(out["enter"], [True, 1, ["labhand"], ["low cache reuse"], "dclose dfoc"])
        self.assertEqual(out["trap"], ["dclose dfoc", True])
        self.assertEqual(out["back"], "dclose dfoc")
        self.assertEqual(out["esc"], [0, True, "false"])
        self.assertEqual(out["space"], ["mast"])
        self.assertEqual(out["x"], [0, True])
        self.assertEqual(out["inside"], 1)
        self.assertEqual(out["bk"], [0, True])
        self.assertEqual(out["replace"], [1, True, ["labhand"], "false", "true"])

    def test_token_details_survives_poll_closes_on_navigation(self):
        out = app(self.PRE + """
          const body = JSON.parse(JSON.stringify(H.fixture("runs.json")));
          const t = await H.boot({routes: {"/api/runs.json": {status: 200, body}}});
          btn(t, "tk:repo:mast").click(); await t.settle();
          const p = panel(t), bk = dlgs(t)[0], x = cls(p, "dclose")[0], big = cls(p, "dbig")[0];
          const before = txt(big);
          const m = body.repos.find((r) => r.project === "mast");
          m.tokens = Object.assign({}, m.tokens, {total: 2.5e9});
          const muts = t.doc.mutations;
          await t.timers.fire(); await t.timers.fire();
          const res = {before, after: txt(cls(panel(t), "dbig")[0]),
                       same: [dlgs(t)[0] === bk, panel(t) === p, cls(panel(t), "dclose")[0] === x, cls(panel(t), "dbig")[0] === big],
                       focus: t.doc.activeElement === x, row: txt(btn(t, "tk:repo:mast"))};
          await t.go("#/plans?q=mast");                                                    // same page, filtered
          res.filtered = dlgs(t).length;
          await t.go("#/r/mast");                                                     // another page: closed
          res.nav = dlgs(t).length;
          const rb = cls(t.$("page"), "tokb").find((b) => (b.getAttribute("data-k") || "").startsWith("tk:run:"));
          const rowLink = rb.parentNode.parentNode;
          const ev = rb.click(); await t.settle();
          res.run = [rowLink.tagName, !!ev.defaultPrevented, t.win.location.hash, texts(panel(t), "dtitle").length,
                     txt(cls(cls(panel(t), "dht")[0], "dmu")[0]), cls(panel(t), "dwin").length, cls(panel(t), "dpart").length];
          return res;
        """)
        self.assertEqual(out["before"], "1.4B tokens")
        self.assertEqual(out["after"], "2.5B tokens")                         # updated in place
        self.assertEqual(out["same"], [True, True, True, True])
        self.assertTrue(out["focus"])
        self.assertEqual(out["row"], "2.5B tokens")
        self.assertEqual(out["filtered"], 1)
        self.assertEqual(out["nav"], 0)
        self.assertEqual(out["run"][:4], ["A", True, "#/r/mast", 1])           # the row link does not navigate
        self.assertEqual(out["run"][4:], ["Run in mast", 0, 4])

    def test_token_details_no_title_left(self):
        out = app(self.PRE + """
          const t = await H.boot();
          const bad = (root) => root.findAll((e) => (e.hasClass("tokb") || e.hasClass("ualert") || e.hasClass("tok") ||
            e.hasClass("warn") || e.hasClass("uv")) && e.getAttribute("title") !== null).length;
          const home = [bad(t.$("page")), cls(t.$("page"), "tokb").length];
          await t.go("#/r/ccbridge");
          return {home, repo: [bad(t.$("page")), cls(t.$("page"), "tokb").length],
                  nonButton: cls(t.$("page"), "tok").filter((e) => e.tagName !== "BUTTON").length};
        """)
        self.assertEqual(out["home"][0], 0)
        self.assertGreater(out["home"][1], 5)
        self.assertEqual(out["repo"][0], 0)
        self.assertGreater(out["repo"][1], 0)
        self.assertEqual(out["nonButton"], 0)
        js_src = board_src()
        self.assertNotIn("tokenTip", js_src)
        css = read("board.css")
        self.assertNotIn("cursor:help", css)
        self.assertRegex(css, r"\.tokb:focus-visible\{outline:2px solid")
        self.assertRegex(css, r"\.dlg\{width:520px;max-width:100%")


@unittest.skipIf(NODE is None, "node not installed")
class RepoPageNav(unittest.TestCase):
    """FP: repo pages keep the global Repositories / Terminal row; the repo's own Runs / Plans / Needs you row is
    gone (the left column has those views); the old #/r/<repo>/plans and /needs hashes still render their view."""

    def test_repo_page_nav_global_row_on_every_repo_page(self):
        out = app("""
          const t = await H.boot();
          const nav = () => t.$("nav").childNodes.map((a) => [txt(a), a.getAttribute("href"), a.className,
                                                             a.getAttribute("aria-current")]);
          const res = {home: nav()};
          for (const h of ["#/r/ccbridge", "#/r/ccbridge?side=running", %s, %s + "/tasks", %s, %s + "/timeline"]) {
            await t.go(h); await t.timers.fire();
            res[h] = {nav: nav(), crumb: txt(t.$("crumb")), sub: t.$("nav").findAll((e) => /Needs you|Runs/.test(txt(e) || "")).length};
          }
          return res;
        """ % (json.dumps(PLAN_URL), json.dumps(PLAN_URL), json.dumps(PAGE_URL), json.dumps(PAGE_URL)))
        home = out.pop("home")
        self.assertEqual(home, [["Home", "#/", "rl", None], ["Plans2", "#/plans", "rl on", "page"], ["Terminal", "#/terminal", "rl", None],
                                ["Eureka", "#/eureka", "rl", None], ["Map", "#/map", "rl", None], ["Machine", "#/machine", "rl", None]])
        for h, v in out.items():
            self.assertEqual(v["nav"], home, h)                   # exactly the home page's row, Repositories selected
            self.assertEqual(v["sub"], 0, h)                      # no Runs / Plans / Needs you row
            self.assertTrue(v["crumb"].startswith("Plans/ccbridge"), h)   # the breadcrumb / title line stays

    def test_repo_page_nav_no_sub_row_in_dom_or_code(self):
        out = app("""
          const t = await H.boot({hash: "#/r/ccbridge"});
          await t.timers.fire();
          return {nav: txt(t.$("nav")), side: cls(t.$("page"), "side")[0].findAll((e) => e.tagName === "A").map(txt)};
        """)
        self.assertEqual(out["nav"], "HomePlans2TerminalEurekaMapMachine")
        for item in ("All runs63", "Running3", "Needs you2", "Waiting on Claude2", "Tasks without a plan58"):
            self.assertIn(item, out["side"])                      # the views stay reachable from the left column
        self.assertIn("Run board: one page for a whole run5", out["side"])   # every plan listed (no cap)
        self.assertNotRegex(code_only(board_src()), r'\["plans", "Plans", "i-plan"')

    def test_repo_page_nav_old_routes_still_render(self):
        out = app("""
          const t = await H.boot();
          await t.go("#/r/ccbridge/plans");
          const plans = {title: txt(cls(t.$("page"), "title")[0]), rows: cls(t.$("page"), "row").map((r) => r.getAttribute("href")),
                         nav: txt(t.$("nav")), hash: t.win.location.hash};
          await t.go("#/r/ccbridge/needs");
          const side = cls(t.$("page"), "side")[0];
          const needs = {title: txt(cls(t.$("page"), "title")[0]), nrow: cls(t.$("page"), "nrow").length, nav: txt(t.$("nav")),
                         on: side.findAll((e) => e.tagName === "A" && e.hasClass("on")).map(txt)};
          return {plans, needs, rt: ["#/r/ccbridge/plans", "#/r/ccbridge/needs"].map((h) => B.routeHash(B.parseRoute(h)))};
        """)
        self.assertEqual(out["plans"]["title"], "Plans")
        self.assertEqual(out["plans"]["rows"], [PLAN_URL])
        self.assertEqual(out["plans"]["nav"], "HomePlans2TerminalEurekaMapMachine")
        self.assertEqual(out["needs"]["title"], "Needs you")
        self.assertEqual(out["needs"]["nrow"], 2)
        self.assertEqual(out["needs"]["nav"], "HomePlans2TerminalEurekaMapMachine")
        self.assertEqual(out["needs"]["on"], ["Needs you2"])     # lands on the matching left-column entry
        self.assertEqual(out["rt"], ["#/r/ccbridge/plans", "#/r/ccbridge/needs"])


class TerminalTabNoCount(unittest.TestCase):
    """The top row: a count on the Repositories tab only (= its rows); the Terminal tab never shows a number, before
    or after term.js has loaded its own repo list (the two tabs list the same repos: `webruns.listed_repos`)."""

    def test_terminal_tab_no_count_before_terminal_tab(self):
        out = app("""
          const t = await H.boot({hash: "#/r/ccbridge"});
          await t.timers.fire();
          const nav = () => t.$("nav").childNodes.map(txt);
          const repo = nav();
          await t.go("#/plans");
          const home = nav();
          await t.go(%s);
          return {repo, home, plan: nav()};
        """ % json.dumps(PLAN_URL))
        for page, nav in out.items():
            self.assertEqual(nav, ["Home", "Plans2", "Terminal", "Eureka", "Map", "Machine"], page)

    def test_terminal_tab_no_count_once_terminal_loaded(self):
        out = run_node("""
          const W = require(%s);
          const t = await W.boot({hash: "#/r/ccbridge"});
          const nav = () => t.$("nav").childNodes.map((a) => a.textContent);
          const before = nav();
          await t.go("#/terminal");
          const term = nav();
          await t.go("#/r/ccbridge");
          const repo = nav();
          await t.go("#/plans");
          return {before, term, repo, home: nav()};
        """ % json.dumps(os.path.join(ROOT, "tests", "fixtures", "webterm", "harness.js")))
        for page, nav in out.items():
            self.assertEqual(nav, ["Home", "Plans2", "Terminal", "Eureka", "Map", "Machine"], page)   # /api/term/repos has 3: not shown


@unittest.skipIf(NODE is None, "node not installed")
class Rail(unittest.TestCase):
    """The rail: Home, Plans, Terminal, Eureka, Map, Machine; the pages that went lead to Home."""

    def test_rail_order_keys_and_what_needs_ve(self):
        out = app("""
          const t = await H.boot();
          const rail = () => t.$("nav").childNodes.map((a) => [a.getAttribute("data-k"), a.className, a.getAttribute("title"), a.getAttribute("aria-current")]);
          const plans = rail(); await t.go("#/map");
          return {plans, map: rail(), text: txt(t.$("page"))};
        """)
        self.assertEqual([x[0] for x in out["plans"]], ["tab:home", "tab:plans", "tab:terminal", "tab:eureka", "tab:map", "tab:machine"])
        self.assertEqual(out["plans"][1][1:], ["rl on", "2 need you", "page"])
        self.assertEqual([x[3] for x in out["map"]], [None, None, None, None, "page", None])
        self.assertEqual(out["text"], "Comes next.")

    def test_rail_old_links_lead_home(self):
        out = run_node("""return ["", "#/overview", "#/log", "#/logs", "#/logs/orch/all", "#/logs/claude"].map((h) => {
          const r = B.parseRoute(h); return [r.view, B.routeHash(r)]; });""")
        self.assertEqual(out, [["home", "#/"]] * 6)

    def test_rail_machine_page_mounts_once_and_unmounts(self):
        out = app("""
          const calls = [], make = B.createApp;
          let mod = {mount: (el) => { calls.push("mount " + el.className); }, unmount: () => { calls.push("unmount"); }};
          B.createApp = (env) => make(Object.assign({}, env, {loadMachine: async () => mod}));
          const t = await H.boot({hash: "#/machine"});
          await t.timers.fire(); await t.timers.fire();
          const open = calls.slice(); await t.go("#/plans"); await t.go("#/machine"); const again = calls.slice();
          mod = null;
          const u = await H.boot({hash: "#/machine"});
          B.createApp = make;
          return {open, again, absent: txt(u.$("page"))};
        """)
        self.assertEqual(out["open"], ["mount mhost"])
        self.assertEqual(out["again"], ["mount mhost", "unmount", "mount mhost"])
        self.assertEqual(out["absent"], "The machine page is not here yet.")

    def test_rail_every_page_with_its_own_file_is_mounted_and_closed(self):
        """Plans (its list, a repository, a plan, a run), Eureka and Map: one page at a time, never mounted twice for one view."""
        out = app("""
          const calls = [], make = B.createApp, page = (n) => ({mount: (el) => { calls.push("+" + n); el.append(document_(el, n)); }, unmount: () => { calls.push("-" + n); }});
          const document_ = (el, n) => { const e = el.ownerDocument ? el.ownerDocument.createElement("p") : cur.document.createElement("p"); e.textContent = n + " page"; return e; };
          let cur = null; const eu = page("eureka");
          B.createApp = (env) => { cur = env; return make(Object.assign({}, env, {loadPlans: async () => page("plans"), loadEurekaPage: async () => eu, loadMap: async () => page("map"), loadMachine: async () => page("machine")})); };
          const t = await H.boot({hash: "#/plans"}), seen = [], filter = [];
          B.createApp = make;
          for (const h of ["#/plans", "#/r/alpha", "#/eureka", "#/map", "#/machine", "#/plans", "#/"]) {
            await t.go(h); await t.settle(); await t.timers.fire();
            seen.push(txt(t.$("page")).slice(0, 14)); filter.push(t.$("filter").className);
          }
          await t.go("#/eureka"); await t.settle(); eu.onLive(2);
          return {calls, seen, filter, badge: txt(t.$("nav"))};
        """)
        self.assertEqual(out["calls"], ["+plans", "-plans", "+eureka", "-eureka", "+map", "-map", "+machine", "-machine", "+plans", "-plans", "+eureka"])
        self.assertEqual(out["seen"][:6], ["plans page", "plans page", "eureka page", "map page", "machine page", "plans page"])
        self.assertEqual(out["filter"], ["filter hidden"] * 6 + ["filter"])         # these pages bring their own search
        self.assertIn("2", out["badge"])

    def test_rail_plans_page_is_not_polled_twice(self):
        """The Plans page draws from the shell's copy of runs.json and eureka.json, follows it, and answers "/"."""
        out = app("""
          require(%s); const P = require(%s), make = B.createApp;
          B.createApp = (env) => { env.document.removeEventListener = env.window.removeEventListener = () => {}; env.window.innerWidth = 1440;
            const page = P.create(Object.assign({}, env, {repoDialog: null})); return make(Object.assign({}, env, {loadPlans: async () => page})); };
          const t = await H.boot({hash: "#/r/ccbridge"}); B.createApp = make;
          await t.settle(); await t.timers.fire(); await t.timers.fire();
          const n = (p) => t.srv.log.filter((x) => String(x.path || x.url).startsWith(p)).length, o = {drawn: txt(t.$("page")).includes("Tasks and reviews") || t.doc.body.findAll((e) => e.hasClass("pl-rnrow")).length > 2};
          const key = {key: "/", target: t.doc.body, preventDefault() { o.stopped = true; }}; t.app.onKey(key); o.focus = t.doc.activeElement && t.doc.activeElement.getAttribute("data-k");
          const whole = t.srv.log.map((x) => String(x.path || x.url)).filter((x) => x === "/api/runs-delta.json").length;
          const before = [n("/api/runs-delta.json"), n("/api/eureka.json"), n("/api/plans.json")];
          const next = JSON.parse(JSON.stringify(t.runs)); next.runs.find((r) => r.project === "ccbridge").title = "Renamed just now"; t.srv.routes["/api/runs.json"] = {status: 200, body: next};
          await t.app.tick(); await t.settle(); o.follows = txt(t.$("page")).includes("Renamed just now");
          return Object.assign(o, {whole, one: n("/api/runs-delta.json") - before[0], eureka: n("/api/eureka.json") - before[1], own: before[2] > 0});
        """ % (json.dumps(os.path.join(ROOT, "tests", "fixtures", "webplans", "dom.js")), json.dumps(os.path.join(WEB, "plans.js"))))
        self.assertLessEqual(out.pop("eureka"), 1)
        self.assertEqual(out, {"drawn": True, "stopped": True, "focus": "filter", "follows": True, "whole": 1, "one": 1, "own": True})

    def test_rail_a_missing_page_file_leaves_the_boards_own(self):
        out = app("""
          const make = B.createApp, gone = async () => { throw new Error("missing"); };
          B.createApp = (env) => make(Object.assign({}, env, {loadPlans: gone, loadMap: gone}));
          const t = await H.boot({hash: "#/plans"}); await t.settle();
          B.createApp = make;
          const plans = txt(t.$("page")), own = (await H.boot({hash: "#/plans"})), was = txt(own.$("page"));
          await t.go("#/map"); await t.settle();
          return {same: plans === was && plans.length > 100, filter: own.$("filter").className, map: txt(t.$("page"))};
        """)
        self.assertEqual(out, {"same": True, "filter": "filter", "map": "Comes next."})

    def test_rail_every_page_really_mounts_its_own_script(self):
        """The page as a browser starts it: index.html's scripts, then what they put into <head>, read from the disk. Every
        link of the rail (whatever it lists) must run its own script and be drawn by it, not by a fallback."""
        out = app("""
          require(%s);                                          // the fake DOM with what the pages use besides
          const fs = require("fs"), path = require("path"), vm = require("vm"), WEB = %s;
          const doc = H.makeDoc(), win = H.makeWin("#/"), timers = H.makeTimers(), ran = [], errors = [];
          const srv = H.makeServer({"/api/runs.json": {status: 200, body: H.fixture("runs.json")}});
          for (const o of [doc, win]) o.removeEventListener = (t, fn) => { o.listeners[t] = (o.listeners[t] || []).filter((f) => f !== fn); };
          const found = doc.createElement("div"); found.setAttribute("id", "found"); doc.body.append(found);
          class RO { observe() {} unobserve() {} disconnect() {} }
          Object.assign(win, {document: doc, fetch: srv.fetch, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout, navigator: {},
            AbortController, ResizeObserver: RO, WebSocket: class { close() {} }, innerWidth: 1440, innerHeight: 900, devicePixelRatio: 1,
            getComputedStyle: () => ({getPropertyValue: () => ""}), matchMedia: () => ({matches: false, addEventListener() {}, removeEventListener() {}})});
          const cx = vm.createContext({window: win, document: doc, console, URLSearchParams, URL, AbortController, TextEncoder, TextDecoder});
          const run = (url) => { ran.push(url); vm.runInContext(fs.readFileSync(path.join(WEB, url.replace("/web/", "")), "utf8"), cx, {filename: url}); };
          doc.head = {append(e) {
            const url = e.src || e.href; e.parentNode = {removeChild() {}};
            setImmediate(() => {
              let ok = true;
              try { if (e.src) run(url); else fs.accessSync(path.join(WEB, url.replace("/web/", ""))); } catch (x) { ok = false; errors.push(url + ": " + x); }
              for (const f of e.listeners[ok ? "load" : "error"] || []) f({});
            });
          }};
          process.on("unhandledRejection", (x) => errors.push(String(x && x.stack || x)));
          for (const m of fs.readFileSync(path.join(WEB, "index.html"), "utf8").matchAll(/<script src="([^"]+)" defer>/g)) run(m[1]);
          await H.settle();
          const rail = doc.getElementById("nav").childNodes.map((a) => [a.getAttribute("data-k").slice(4), a.getAttribute("href")]), pages = {};
          for (const [name, href] of rail) {
            win.location.hash = href; win.fire("hashchange");
            for (let i = 0; i < 4; i++) { await H.settle(); await timers.fire(); }
            const page = doc.getElementById("page"), host = page.childNodes[0];
            pages[name] = {n: page.childNodes.length, host: host ? host.className : "", inside: host ? host.findAll(() => true).length : 0, text: txt(page).slice(0, 200)};
          }
          return {pages, ran, errors, finder: typeof win.Finder.open};
        """ % (json.dumps(os.path.join(ROOT, "tests", "fixtures", "webplans", "dom.js")), json.dumps(WEB)))
        self.assertEqual(out["errors"], [])
        self.assertEqual(list(out["pages"]), ["home", "plans", "terminal", "eureka", "map", "machine"])
        script = {"terminal": "term"}
        for name, page in out["pages"].items():
            self.assertIn("/web/%s.js" % script.get(name, name), out["ran"], name)
            self.assertEqual(page["n"], 1, name)
            self.assertIn(page["host"].split()[0], {"home": ["home"], "terminal": ["term"]}.get(name, ["mhost"]), name)
            self.assertGreater(page["inside"], 3, name)
            self.assertNotRegex(page["text"], r"could not be loaded \(/web|Comes next|machine page is not here|^Loading (the (plans|map|machine)|Eureka)", name)
        self.assertNotIn("/web/eureka_tab.js", out["ran"])                     # the fallback stays unread
        self.assertEqual((out["finder"], len(out["ran"])), ("function", len(set(out["ran"]))))      # Ctrl K; no script twice

    def test_rail_the_page_files_are_the_ones_on_disk(self):
        js = read("board.js")
        for name, page in (("plans", "PlansPage"), ("eureka", "EurekaPage"), ("map", "MapPage"), ("machine", "MachinePage"), ("finder", "Finder")):
            self.assertTrue(os.path.isfile(os.path.join(WEB, name + ".css")), name)
            self.assertIn('"/web/%s.css", "/web/%s.js"' % (name, name), js)
            self.assertIn("window." + page + " = ", read(name + ".js"))


if __name__ == "__main__":
    unittest.main()

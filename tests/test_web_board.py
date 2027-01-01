# -*- coding: utf-8 -*-
"""The run board page (ccbridge/web/): static CSP / sink checks on the three files, and node-driven tests of
board.js's pure logic and of the app itself (fake DOM, fake server, fake timers in tests/fixtures/webboard/harness.js)
against Contract B v2 fixtures (tests/fixtures/webboard/make_fixtures.py writes them)."""
import json
import os
import re
import shutil
import subprocess
import unittest

import tmp_owner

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
BOARD_JS = ["transport.js", "board_base.js", "board_data.js", "board_model.js", "board_ask.js", "board_core.js", "board_parts.js", "board_repo_dialog.js", "accounts.js", "control_people.js",
            "control.js",
            "board_plan.js", "board_dialog.js", "machine_live.js", "home_model.js", "home.js", "board.js"]
BOARD_JS.insert(1, "redraw.js")        # before every file that draws
BOARD_JS.insert(1, "newversion.js")    # the "new version" line, right after the way to the board
# the Terminal tab's parts in load order: board.js loads term.js on the tab's first visit, which loads these
# add-ons among BOARD_JS: listed and small like the board's files, but the board boots without them (board.js uses
# window.ccbControl only when present): control.js is the header's Stop all / Restart all on every tab
ADDON_JS = ["newversion.js", "accounts.js", "control_people.js", "control.js", "machine_live.js", "home_model.js", "approvals.js", "home.js"]
BOARD_JS.insert(BOARD_JS.index("home.js"), "approvals.js")
TERM_PARTS = ["term_base.js", "term_select.js", "term_core.js", "term_menu.js", "term_accounts.js", "term_repos.js", "term_top.js", "term_conn.js", "term_keys.js",
              "term_pace.js", "term_card.js", "term_poll.js", "term_keep.js"]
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
    with tmp_owner.TemporaryDirectory() as d:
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


# a Plans page that only counts what the shell tells it (the real one: test_web_plans_page.py)
STUB = """
const stubPlans = () => { const s = {mounts: 0, changes: 0, feed: null, p: null};
  const draw = () => { s.p.textContent = "runs: " + ((s.feed.runs() || {}).runs || []).map((r) => r.title).join("|"); };
  s.mod = {mount: (el, feed) => { s.mounts++; s.feed = feed; s.p = el; draw(); },
    changed: () => { s.changes++; draw(); }, unmount: () => {}};
  s.load = async () => s.mod; return s; };
"""


def app(body, **kw):
    return run_node(JS + STUB + body, **kw)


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
        # and `attr(element, {literal names})` of Home and of the questions' form: every name in the literals is a harmless one
        self.assertEqual([c for c in calls if c.strip() == "k"], ["k", "k"])
        self.assertIn("for (const k of Object.keys(o)) if (o[k] !== null) e.setAttribute(k, o[k]);", read("home.js"))
        self.assertIn("for (const k of Object.keys(o)) e.setAttribute(k, o[k]);", read("board_ask.js"))
        used = set(re.findall(r'[{,]\s*"?([a-zA-Z-]+)"?: ', " ".join(re.findall(r"(?:attr|svg)\(.*", code_only(read("home.js") + read("board_ask.js"))))))
        self.assertIn("aria-label", used)
        self.assertEqual([n for n in used if n.lower().startswith("on") or n in ("style", "src", "srcdoc", "href")], [])
        calls = [c for c in calls if c.strip() not in ("name", "k")]
        for arg in calls:
            m = re.fullmatch(r'"([a-z-]+)"', arg.strip())
            self.assertIsNotNone(m, "setAttribute with a non-literal name: " + arg)
            self.assertFalse(m.group(1).startswith("on") or m.group(1) in ("style", "srcdoc", "src"), m.group(1))
        # href is set in one place each of the questions' form, the board and Home, behind safeHref (fixed shape: "#/..." routes only)
        self.assertEqual(re.findall(r'setAttribute\("href",\s*([^)]+)\)', js), ["x.link", "href", "href"])
        self.assertRegex(read("board_ask.js"), r'if \(safeHref\(x\.link\)\) \{\n[^\n]*\n\s*a\.setAttribute\("href", x\.link\);')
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
        self.assertEqual(sorted(refs), sorted(["/web/board.css", "/web/shell.css"] + ["/web/" + n for n in BOARD_JS]))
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
        self.assertEqual(sites, ["path", "path", '"/api/term/ask"', "path", '"/api/home.json"', "liveUrl(", "url", "job.url("],
                         "transport.js's own, fetchJSON's env.fetch(path, ...), Ve's answer, the open dialog's questions, the live numbers, what waits for an approval and Home's two polls")
        mine = code_only(read("approvals.js"))
        self.assertIn('const URL = "/api/term/approvals"', mine)
        self.assertEqual(re.findall(r"\bask\((?!url)(.{4})", mine), ["URL)", "URL,", "URL "])      # the list, the click, the whole change
        self.assertIn('const URL_ = "/api/machine-live.json";', js)
        self.assertEqual(re.findall(r"\burl: \(\) => ([^,]+),", js), ['"/api/home.json"', '"/api/machine.json?range=" + S.range'])
        self.assertIn('if (!isStr(path) || !path.startsWith("/api/")) throw', js)
        self.assertIn("fetch: window.ccbTransport.request", js)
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


    def test_v3_etag_304_skips_render(self):
        out = app("""
          const st = stubPlans(), t = await H.boot({loadPlans: st.load});
          await t.timers.fire();
          const before = t.$("page").childNodes[0], n = t.srv.log.length;
          for (let i = 0; i < 3; i++) await t.timers.fire();
          const second = t.srv.log.slice(n), same304 = before === t.$("page").childNodes[0], c0 = st.changes;
          t.routes["/api/runs.json"].body = Object.assign({}, t.runs, {generated: 99});
          await t.timers.fire();
          const sameGen = before === t.$("page").childNodes[0];
          const m0 = t.doc.mutations;
          await t.timers.fire();
          const quiet = t.doc.mutations - m0;
          const r2 = JSON.parse(JSON.stringify(t.runs)); r2.runs.find((x) => x.id === %s).title = "renamed task";
          t.routes["/api/runs.json"].body = r2;
          await t.timers.fire();
          return {inm: second.map((l) => [l.path.split("?")[0], !!l.inm]), same304, sameGen, quiet, c0, changes: st.changes,
                  kept: before === t.$("page").childNodes[0], renamed: txt(t.$("page")).includes("renamed task"),
                  opts: second[0].opts.cache, pending: t.timers.pending.size, mounts: st.mounts};
        """ % json.dumps(PAGE))
        self.assertEqual(sorted(set(map(tuple, out["inm"]))), [("/api/eureka.json", True), ("/api/runs-delta.json", True)])
        self.assertTrue(out["same304"])
        self.assertTrue(out["sameGen"])
        self.assertEqual(out["quiet"], 0)        # a 304 poll touches nothing in the document
        self.assertEqual((out["c0"], out["changes"], out["mounts"]), (0, 2, 1))     # the page hears of new data only
        self.assertTrue(out["kept"])
        self.assertTrue(out["renamed"])
        self.assertEqual(out["opts"], "no-store")
        self.assertEqual(out["pending"], 1)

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
          const st = stubPlans(), t = await H.boot({loadPlans: st.load});
          const shown = txt(t.$("page"));
          t.srv.down = true;
          await t.timers.fire();
          const b1 = [t.$("banner").className, txt(t.$("banner")), t.timers.delays()];
          await t.timers.fire();
          const d2 = t.timers.delays();
          for (let i = 0; i < 6; i++) await t.timers.fire();
          const dmax = t.timers.delays();
          const kept = shown.length > 100 && txt(t.$("page")) === shown;
          t.srv.down = false;
          await t.timers.fire();
          return {b1, d2, dmax, kept, after: [t.$("banner").className, t.timers.delays()]};
        """)
        self.assertEqual(out["b1"], ["banner", "server unreachable, retrying in 5 s", [5000]])
        self.assertEqual(out["d2"], [10000])
        self.assertEqual(out["dmax"], [30000])
        self.assertTrue(out["kept"])                            # the last good data stays on screen
        self.assertEqual(out["after"], ["banner hidden", [1000]])      # the fixture has running runs: 1 s

    def test_store_pages_live_red_bar_while_the_store_is_away(self):
        """The board answers with the last page it knows: the bar says why and from when, the page stays, the next good answer takes it away."""
        out = app("""
          const st = stubPlans(), make = B.createApp;
          let away = null;
          B.createApp = (env) => make(Object.assign({}, env, {store: () => away}));
          const t = await H.boot({loadPlans: st.load}), shown = txt(t.$("page")), bar = () => [t.$("banner").className, txt(t.$("banner"))];
          const before = bar();
          away = {why: "the store is down (no socket).", at: 1700000000};
          await t.timers.fire();
          const old = bar(), kept = txt(t.$("page")) === shown && shown.length > 100, pace = t.timers.delays();
          away = {why: "the store is down.", at: null};
          t.srv.down = true;                                    // a page never seen: 503 with the sentence, no backoff
          await t.timers.fire();
          const none = bar(), alone = t.timers.delays();
          away = null;
          t.srv.down = false;
          await t.timers.fire();
          B.createApp = make;
          return {before, old, kept, none, after: bar(), pace: [pace, alone]};
        """)
        self.assertEqual((out["before"][0], out["after"]), ("banner hidden", ["banner hidden", ""]))
        self.assertEqual(out["old"][0], "banner")
        self.assertRegex(out["old"][1], r"^the store is down \(no socket\)\. This page is old: it shows what was known at .*\d.*\.$")
        self.assertEqual(out["none"], ["banner", "the store is down. Nothing is known yet."])
        self.assertTrue(out["kept"])
        self.assertEqual(out["pace"], [[1000], [1000]])         # it asks on every second

    def test_v3_wrong_shape_runs_keeps_banner(self):
        out = app("""
          const st = stubPlans(), t = await H.boot({loadPlans: st.load});
          const shown = txt(t.$("page"));
          t.routes["/api/runs.json"].body = {schema: "x", runs: "nope"};
          await t.timers.fire();
          const b1 = t.$("banner").className;
          await t.timers.fire();
          return {b1, b2: t.$("banner").className, kept: shown.length > 100 && txt(t.$("page")) === shown};
        """)
        self.assertEqual((out["b1"], out["b2"], out["kept"]), ("banner", "banner", True))

    def test_v3_hashchange_back_forward(self):
        out = app("""
          const st = stubPlans(), t = await H.boot({loadPlans: st.load});
          await t.go("#/r/mast");
          const a = txt(t.$("crumb"));
          await t.go(%s);
          const b = [t.app.state.route.view, t.app.state.route.id];
          await t.go("#/plans");                      // "back"
          const c = t.$("page").className;
          t.win.location.hash = "#/r/mast"; t.win.fire("popstate"); await t.settle();
          return {a, b, c, d: txt(t.$("crumb")), mounts: st.mounts};
        """ % json.dumps(PLAN_URL))
        self.assertEqual(out["a"], "Plans/mast~/mast")
        self.assertEqual(out["b"], ["plan", PLAN])
        self.assertEqual((out["c"], out["mounts"]), ("ppage", 1))     # one page for every repo, plan and task route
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
        self.assertEqual(out["graphs"], [])               # only the shown run's graph is kept
        self.assertEqual(sorted(out["cache"]), ["/api/eureka.json"])


def js(body, **subs):
    """A JS body with $NAME placeholders replaced by JSON literals (no % formatting, so JS can use % freely)."""
    for k in sorted(subs, key=len, reverse=True):          # $PLAN_URL before $PLAN
        body = body.replace("$" + k, json.dumps(subs[k]))
    return body


# the Terminal tab's plans dialog on PLAN's board; `edit` changes runs.json first (`body`). A run that no step links has
# a row below the graph: the one place today's board draws a task's row (chips, the token button).
DIALOG = """
  const body = H.fixture("runs.json"), by = (id) => body.runs.find((r) => r.id === id), plan = by("%(plan)s");
  %(edit)s
  const t = await H.boot({term: true, routes: {"/api/runs.json": {status: 200, body},
    "/api/run/%(plan)s.json": {status: 200, body: H.fixture("plan_graph.json")}}});
  const d = await t.plansDlg("ccbridge", "%(plan)s");
  const row = (id) => cls(d(), "row").find((a) => (a.getAttribute("href") || "").endsWith(id));
"""


def plan_dialog(body, edit=""):
    return app(DIALOG % {"plan": PLAN, "edit": edit} + body)


@unittest.skipIf(NODE is None, "node not installed")
class Round3(unittest.TestCase):
    # ---- R3a: plain Needs-you sentences, home repository pages
    def test_keep_dom_scroll_top_on_link(self):
        # F4: following a link opens the new page at its top; back restores the old offset
        out = app("""
          const t = await H.boot();
          const go = async (name) => { const ev = t.linkTo(name, t.$("nav")).click(); await t.settle(); await t.timers.fire();
            return [!!ev.defaultPrevented, t.win.location.hash, t.win.scrollY]; };
          t.win.scrollY = 300;
          const map = await go("Map");
          t.win.scrollY = 1500;
          const res = {map, machine: await go("Machine")};
          t.win.scrollY = 40;
          t.win.history.go(-1); await t.settle();
          res.back = [t.win.location.hash, t.win.scrollY];
          t.win.history.go(1); await t.settle();
          res.fwd = [t.win.location.hash, t.win.scrollY];
          const n = t.win.pushes.length;
          res.newTab = !t.doc.dispatch("click", {target: t.links(t.$("nav"))[0], metaKey: true}).defaultPrevented && t.win.pushes.length === n;
          t.win.history.go(-2); await t.settle();
          res.first = [t.win.location.hash, t.win.scrollY];
          return res;
        """)
        self.assertEqual((out["map"], out["machine"]), ([True, "#/map", 0], [True, "#/machine", 0]))
        self.assertEqual(out["back"], ["#/map", 1500])
        self.assertEqual(out["fwd"], ["#/machine", 40])
        self.assertEqual(out["first"], ["#/plans", 300])
        self.assertTrue(out["newTab"])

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
          const p = (n) => { const r = B.pageOf(l, n, 8); return [r.rows, r.page, r.pages]; };
          const rt = (h) => { const r = B.parseRoute(h); return [r.page, r.op === undefined, B.routeHash(r)]; };
          return {p1: p(1), p3: p(3), hi: p(9), lo: p(0), exact: B.pageOf(l.slice(0, 8), 2, 8).pages,
                  home: rt("#/plans?page=3"), homeQ: rt("#/plans?q=x&page=2"), p1h: rt("#/plans?page=1"), op: rt("#/plans?op=3"),
                  opPage: rt("#/plans?op=3&page=2"), split: B.splitRepos === undefined, other: B.OTHER_ROWS === undefined};
        """)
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


    def test_wave_box_css_wraps_and_scrolls(self):
        css = read("board.css")
        rule = lambda sel: re.search(r"(?:^|})" + re.escape(sel) + r"\{([^}]*)\}", css, re.M).group(1)
        self.assertIn("overflow-x:auto", rule(".graph"))               # every column reachable, never cut off
        self.assertIn(".graph::-webkit-scrollbar{height:12px}", css)   # a visible scrollbar (some systems hide overlay ones)
        self.assertIn("flex:0 0 240px", rule(".wcol"))                 # (sub-)columns keep their width instead of shrinking
        jn = rule(".job .jn,.job .js")
        self.assertIn("-webkit-line-clamp:2", jn)
        self.assertIn("white-space:normal", jn)
        self.assertNotIn("nowrap", jn)

    # ---- R3c: the DOM is patched, never rebuilt
    def test_keep_dom_unchanged_render_touches_nothing(self):
        out = app(js("""
          const st = stubPlans(), t = await H.boot({loadPlans: st.load});
          st.mod.changed = () => {};                              // only the shell's own patching is counted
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


    def test_keep_dom_live_duration_logic(self):
        # the API rounds open durations down to whole minutes: an open run under one minute shows "<1m", not "0s"
        out = run_node("""return [B.liveDur(0, true), B.liveDur(59, true), B.liveDur(30, false), B.liveDur(120, true),
                                  B.liveDur(null, true), B.liveDur(3700, true)];""")
        self.assertEqual(out, ["<1m", "<1m", "30s", "2m", "", "1h 01m"])

    # ---- R3d: numbered pages
    def test_page_of_and_route_pages_logic(self):
        out = run_node("""
          const L = Array.from({length: 45}, (_, i) => i);
          return {rows: B.PAGE_ROWS, p3: B.pageOf(L, 3), p9: B.pageOf(L, 9).page, p0: B.pageOf(L, 0).page, none: B.pageOf([], 4),
                  route: [B.parseRoute("#/r/x?page=3").page, B.parseRoute("#/r/x?page=0").page, B.parseRoute("#/r/x?page=x").page,
                          B.routeHash(B.parseRoute("#/r/x?side=noplan&page=2")), B.routeHash(B.parseRoute("#/r/x?page=1")),
                          B.routeHash(B.parseRoute("#/r/x/plan/p1/tasks?page=2")), B.routeHash(B.parseRoute("#/r/x/plan/p1?page=2"))]};
        """)
        self.assertEqual(out["rows"], 20)
        self.assertEqual(out["p3"], {"rows": list(range(40, 45)), "page": 3, "pages": 3})
        self.assertEqual((out["p9"], out["p0"]), (3, 1))
        self.assertEqual(out["none"], {"rows": [], "page": 1, "pages": 1})
        self.assertEqual(out["route"], [3, 1, 1, "#/r/x?side=noplan&page=2", "#/r/x", "#/r/x/plan/p1/tasks?page=2",
                                        "#/r/x/plan/p1?page=2"])   # the summary pages its unlinked tasks (nowave_grid)


class NeedsSplit(unittest.TestCase):
    """"Needs you" is Ve's: only NEED items with who == "ve"; Claude's (the orchestrator's) items sit in a quiet panel."""

    def test_unlinked_row_chips_in_the_plans_dialog(self):
        """A held follow-up: nobody has started it, so its row does not say that Claude handles it. A task waiting for a
        REQ says which."""
        out = plan_dialog("""
          const chips = (id) => cls(row(id), "chip").map(txt);
          return {held: chips("%s"), waits: chips("%s"), icon: cls(row("%s"), "i-queue").length, tab: t.doc.title};
        """ % (PAGE, API, PAGE), """
          delete plan.links.P1; delete plan.links.P2;
          Object.assign(by("%s"), {status: "held", job: null});
          Object.assign(by("%s"), {status: "waiting_req", after_req: "REQ-3", job: null});
          body.needs = [{run: "%s", project: "ccbridge", kind: "audit_followup", node: null, who: "orchestrator", text: "x"}];
        """ % (PAGE, API, PAGE))
        self.assertEqual(out["held"], ["waiting for orchestrator"])
        self.assertEqual(out["waits"], ["chờ REQ-3"])
        self.assertEqual((out["tab"], out["icon"]), ("ccbridge", 1))          # never one of Ve's "Needs you"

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

    def test_token_details_of_a_run_in_the_plans_dialog(self):
        out = plan_dialog("""
          const b = cls(row("%s"), "tokb")[0];
          const shape = [b.tagName, b.getAttribute("type"), b.getAttribute("aria-haspopup"), txt(b)];
          const hash = t.win.location.hash;
          const ev = b.click(); await t.settle();
          const p = cls(t.doc.body, "dlg")[0];
          const res = {shape, prevented: !!ev.defaultPrevented, stayed: t.win.location.hash === hash, n: cls(t.doc.body, "dlg").length,
            role: [p.getAttribute("role"), p.getAttribute("aria-label")], sub: txt(cls(cls(p, "dht")[0], "dmu")[0]),
            big: txt(cls(p, "dbig")[0]), exact: txt(cls(cls(p, "dtot")[0], "dmu")[0]),
            parts: cls(p, "dpart").map((r) => [txt(cls(r, "dl")[0]), txt(cls(r, "dn")[0]), cls(r, "ubar")[0].childNodes[0].className,
                                               txt(cls(r, "dpc")[0])]),
            facts: cls(p, "dfacts")[0].childNodes.map(txt), focus: t.doc.activeElement.className};
          cls(p, "dclose")[0].click(); await t.settle();
          res.closed = cls(t.doc.body, "dlg").length;
          return res;
        """ % BEACON, "delete plan.links.P3;")
        self.assertEqual(out["shape"][:3], ["BUTTON", "button", "dialog"])
        self.assertRegex(out["shape"][3], r"^[0-9.]+[kMB]?$")
        self.assertEqual((out["prevented"], out["stayed"], out["n"], out["closed"]), (True, True, 1, 0))
        self.assertEqual(out["role"][0], "dialog")
        self.assertTrue(out["role"][1].startswith("Token usage: "), out["role"])
        self.assertEqual(out["sub"], "Run in labhand")
        self.assertEqual(out["big"], out["shape"][3] + " tokens")
        self.assertRegex(out["exact"], r"^[0-9,]+ in total$")
        self.assertEqual([r[0] for r in out["parts"]], ["Input", "Cache write", "Cache read", "Output"])
        self.assertTrue(all(re.match(r"^[0-9.]+[kMB]?$", r[1]) and re.match(r"^w\d+$", r[2]) and r[3].endswith("%")
                            for r in out["parts"]), out["parts"])
        self.assertTrue(out["facts"][0].startswith("Cache hit "), out["facts"])
        self.assertRegex(out["facts"][1], r"^\d+ sessions?$")
        self.assertRegex(out["facts"][2], r"^≈ \$[0-9.]+ at API prices \(subscription: not billed\)$")
        self.assertEqual(out["focus"], "dclose dfoc")                         # focus moves into the dialog

    def test_token_usage_format_logic(self):
        out = run_node("""
          const f = [0, 950, 999.6, 8200, 12345, 404e6, 1.4e9, 9960, 999960, 84e6, 310000, 9.96e9, null, "x"].map(B.fmtTokens);
          const t = B.normTokens({input: 1200, cache_write: 3.4e6, cache_read: 1.2e9, output: 50000, total: 1203451200,
                                  usd: 12.345, sessions: 3});
          return {f, t, parts: B.tokenParts(t).map((p) => [p.label, p.pct, p.level]), hit: B.fmtPct(B.cacheHit(t)),
                  ints: [B.fmtInt(1203451200), B.fmtInt(950), B.fmtInt(null)],
                  pcts: [0, 0.0004, 0.0412, 0.123, 1, 2, null].map(B.fmtPct), nohit: B.cacheHit(B.normTokens({output: 5})),
                  bad: [B.normTokens(null), B.normTokens({input: -5, total: "x"}).total],
                  chips: B.ALERT_CHIP};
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
        self.assertEqual(out["chips"], {"cache": "low cache reuse", "burn": "burning fast"})


@unittest.skipIf(NODE is None, "node not installed")
class RepoPageNav(unittest.TestCase):
    """FP: repo pages keep the global Repositories / Terminal row; the repo's own Runs / Plans / Needs you row is
    gone (the left column has those views); the old #/r/<repo>/plans and /needs hashes still render their view."""

    def test_repo_page_nav_global_row_on_every_repo_page(self):
        out = app("""
          const st = stubPlans(), t = await H.boot({loadPlans: st.load});
          const nav = () => t.$("nav").childNodes.map((a) => [txt(a), a.getAttribute("href"), a.className,
                                                             a.getAttribute("aria-current")]);
          const res = {home: nav()};
          for (const h of ["#/r/ccbridge", "#/r/ccbridge?side=running", "#/r/ccbridge/plans", "#/r/ccbridge/needs", %s, %s + "/tasks", %s, %s + "/timeline"]) {
            await t.go(h); await t.timers.fire();
            res[h] = {nav: nav(), crumb: txt(t.$("crumb"))};
          }
          return res;
        """ % (json.dumps(PLAN_URL), json.dumps(PLAN_URL), json.dumps(PAGE_URL), json.dumps(PAGE_URL)))
        home = out.pop("home")
        self.assertEqual(home, [["Home", "#/", "rl", None], ["Plans2", "#/plans", "rl on", "page"], ["Terminal", "#/terminal", "rl", None],
                                ["Eureka", "#/eureka", "rl", None], ["Map", "#/map", "rl", None], ["Machine", "#/machine", "rl", None]])
        for h, v in out.items():
            self.assertEqual(v["nav"], home, h)                   # exactly the same row, Plans selected
            self.assertTrue(v["crumb"].startswith("Plans/ccbridge"), h)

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
        self.assertIn("The Map page could not be opened", out["text"])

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
        self.assertIn("The Machine page could not be opened", out["absent"])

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
          const cx = vm.createContext({window: win, document: doc, console, URLSearchParams, URL, AbortController, TextEncoder, TextDecoder, queueMicrotask,
            setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout, navigator: {userAgent: "", platform: "", language: "en"}});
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

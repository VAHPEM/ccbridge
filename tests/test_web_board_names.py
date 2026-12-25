# -*- coding: utf-8 -*-
"""The run board shows short names (P49 · T4, board_names_ui): pages render runs.json's `label` / `label_repo` (made by
`names`, never by the page) through the real router and DOM code, steps S<n> and checklist problems C<n> from `steps`,
the full id on hover; routes take a short ref (`#/r/ccbridge/plan/P3`, `.../run/P3.T2`) and show the id's page; a
repo's plans follow its `plan_order`; an older server without names: titles as before. Node, fake DOM and server."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_web_board import NODE, app  # noqa: E402

PLAN = "t1127-085000-plan-run-board"
PAGE = "t1127-090533-ccbridge-run-board-page"
MAST_PLAN = "t1127-084800-plan-publish-mast"

SETUP = """
const clone = (x) => JSON.parse(JSON.stringify(x));
const PLAN = "%s", PAGE = "%s", MAST_PLAN = "%s";
const probs = (f, letter) => Object.fromEntries(H.fixture(f).nodes.filter((n) => n.kind === "problem")
  .map((n) => [n.id, letter + n.id.slice(1)]));
/** The fixture with what `webruns` adds from `names` (test data: the page must show it as given). */
function named() {
  const d = clone(H.fixture("runs.json"));
  const set = (id, ref, label, repo, steps) => Object.assign(d.runs.find((r) => r.id === id),
    {ref, label, label_repo: repo + " " + label, steps: steps || {}});
  set(PLAN, "P3", "P3: Run board plan", "ccbridge", probs("plan_graph.json", "S"));
  set(PAGE, "P3.T2", "P3 · T2: Board page", "ccbridge", probs("task_graph.json", "C"));
  set("t1127-090504-ccbridge-run-board-api", "P3.T1", "P3 · T1: Board API", "ccbridge");
  set("t1127-101500-review-run-board-api", "P3.T1.R1", "P3 · T1 review", "ccbridge");
  set(MAST_PLAN, "P1", "P1: Publish Mast", "mast");
  set("t1127-084810-mast-readme-for-github", "P1.T1", "P1 · T1: Mast README", "mast");
  return d;
}
const boot = (doc, hash) => H.boot({hash, routes: {"/api/runs.json": {status: 200, body: doc},
  ["/api/run/" + PLAN + ".json"]: {status: 200, body: H.fixture("plan_graph.json")},
  ["/api/run/" + PAGE + ".json"]: {status: 200, body: H.fixture("task_graph.json")}}});
const open = async (doc, hash) => { const t = await boot(doc, hash); await t.timers.fire(); return t; };
const shot = (t) => [t.doc.title, ...["crumb", "page"].map((i) => dump(t.$(i)))].join("\\n");
const dump = (e) => (e.nodeType === 3 ? e.nodeValue : "<" + e.tagName + " " + JSON.stringify(e.attrs) + ">" + e.childNodes.map(dump).join("") + "</>");
""" % (PLAN, PAGE, MAST_PLAN)


@unittest.skipUnless(NODE, "node is not installed")
class BoardNamesUi(unittest.TestCase):
    def run_js(self, body):
        return app(SETUP + body, timeout=240)

    def test_board_names_ui_repo_rows_labels_id_on_hover(self):
        out = self.run_js("""
          const t = await open(named(), "#/r/ccbridge");
          const rows = cls(t.$("page"), "tx").map((e) => [txt(e), e.getAttribute("title")]);
          const side = cls(t.$("page"), "side")[0].findAll((e) => e.tagName === "A" && (e.getAttribute("href") || "").includes("/plan/"))
            .map((a) => [txt(a), a.getAttribute("title")]);
          return {rows, side};
        """)
        rows = dict(out["rows"])
        self.assertIn("P3 · T2: Board page", rows)
        self.assertEqual(rows["P3 · T2: Board page"], PAGE)                  # the full id on hover
        self.assertEqual(rows["P3: Run board plan"], PLAN)
        self.assertEqual(rows["P3 · T1 review"], "t1127-101500-review-run-board-api")
        self.assertEqual([b for a, b in out["side"] if a.startswith("P3: Run board plan")], [PLAN])   # the side's plans
        # a run not numbered yet: its title, as before
        self.assertIn("ccbridge — board.css polish for the run board (spacing, focus ring)", rows)

    def test_board_names_ui_plan_page_steps_s_and_task_labels(self):
        out = self.run_js("""
          const t = await open(named(), "#/r/ccbridge/plan/" + PLAN);
          const page = t.$("page");
          const jobs = cls(page, "job").map((j) => [txt(cls(j, "jn")[0]), txt(cls(j, "js")[0]), j.getAttribute("title")]);
          const ids = cls(page, "st").map((s) => [txt(cls(s, "id")[0]), cls(s, "id")[0].getAttribute("title")]);
          return {title: txt(cls(page, "title")[0]), tip: cls(page, "title")[0].getAttribute("title"),
                  bc: txt(cls(page, "bc")[0]), jobs, ids};
        """)
        self.assertEqual(out["title"], "P3: Run board plan plan")
        self.assertEqual(out["tip"], PLAN)
        self.assertEqual(out["bc"], "ccbridge/P3: Run board plan")
        job = [j for j in out["jobs"] if j[0] == "P3 · T2: Board page"]
        self.assertEqual(len(job), 1, out["jobs"])
        self.assertTrue(job[0][1].startswith("S2 · "), job[0])                 # the plan step S<n>, not P<n>
        self.assertTrue(job[0][2].endswith("(P2, " + PAGE + ")"), job[0])     # ids on hover
        self.assertEqual(out["ids"][:3], [["S1", "P1"], ["S2", "P2"], ["S3", "P3"]])

    def test_board_names_ui_task_page_checks_c_and_needs(self):
        out = self.run_js("""
          const t = await open(named(), "#/r/ccbridge/run/" + PAGE);
          const page = t.$("page");
          const ids = cls(page, "st").map((s) => [txt(cls(s, "id")[0]), cls(s, "id")[0].getAttribute("title")]);
          const n = await open(named(), "#/plans");
          return {title: txt(cls(page, "title")[0]), tip: cls(page, "title")[0].getAttribute("title"),
                  bc: txt(cls(page, "bc")[0]), ids, needs: cls(n.$("page"), "hrow").map((a) => txt(cls(a, "tt")[0]) + " | " + txt(cls(a, "sub")[0]))};
        """)
        self.assertEqual(out["title"], "P3 · T2: Board page task in P3: Run board plan")
        self.assertEqual(out["tip"], PAGE)
        self.assertEqual(out["bc"], "ccbridge/P3: Run board plan/P3 · T2: Board page")
        self.assertEqual(out["ids"][:4], [["C1", "P1"], ["C2", "P2"], ["C3", "P3"], ["C4", "P4"]])
        self.assertIn("Claude verifies C2 | P3 · T2: Board page · ccbridge", out["needs"])      # C<n>, the run's label
        self.assertIn("Proposed problem C4 waits for Claude | P3 · T2: Board page · ccbridge", out["needs"])

    def test_board_names_ui_routes_take_short_refs(self):
        out = self.run_js("""
          const res = {};
          for (const [h, id] of [["#/r/ccbridge/plan/P3", PLAN], ["#/r/ccbridge/run/P3.T2", PAGE], ["#/r/ccbridge/run/p3.t2", PAGE],
                                 ["#/r/ccbridge/run/P3", PLAN], ["#/r/mast/plan/P1", MAST_PLAN]]) {
            const t = await open(named(), h);
            const kind = id === PAGE ? "run" : "plan";
            const want = await open(named(), "#/r/" + (id === MAST_PLAN ? "mast" : "ccbridge") + "/" + kind + "/" + id);
            res[h] = {hash: t.win.location.hash, same: shot(t) === shot(want), entries: t.win.history.entries.length};
          }
          // typed into the address bar on an open page (hashchange)
          const t = await open(named(), "#/plans");
          await t.go("#/r/ccbridge/run/P3.T1.R1");
          res.typed = t.win.location.hash;
          const none = await open(named(), "#/r/ccbridge/plan/P9");
          res.unknown = [none.win.location.hash, txt(cls(none.$("page"), "title")[0])];
          return res;
        """)
        self.assertEqual(out["#/r/ccbridge/plan/P3"]["hash"], "#/r/ccbridge/plan/" + PLAN)     # the URL shows the id
        self.assertEqual(out["#/r/ccbridge/run/P3.T2"]["hash"], "#/r/ccbridge/run/" + PAGE)
        self.assertEqual(out["#/r/ccbridge/run/p3.t2"]["hash"], "#/r/ccbridge/run/" + PAGE)
        self.assertEqual(out["#/r/ccbridge/run/P3"]["hash"], "#/r/ccbridge/plan/" + PLAN)      # a plan: its plan page
        self.assertEqual(out["#/r/mast/plan/P1"]["hash"], "#/r/mast/plan/" + MAST_PLAN)        # P1 of that repo
        for h, v in out.items():
            if h.startswith("#"):
                self.assertTrue(v["same"], h)                                                    # the id's page
                self.assertEqual(v["entries"], 1, h)                                             # no new history entry
        self.assertEqual(out["typed"], "#/r/ccbridge/run/t1127-101500-review-run-board-api")
        self.assertEqual(out["unknown"][0], "#/r/ccbridge/plan/P9")                             # nothing named so

    def test_board_names_ui_unknown_or_ambiguous_ref_says_so(self):
        """Review F1: a short ref no run has gets a clear 'not found' note (not an empty plan page titled P9); a ref two
        folders of one project share is not opened silently: the page says it is ambiguous and links both ids."""
        out = self.run_js("""
          const res = {};
          const main = (t) => t.$("page").childNodes[1];
          const none = await open(named(), "#/r/ccbridge/plan/P9");
          res.unknown = {hash: none.win.location.hash, text: txt(main(none))};
          const noneRun = await open(named(), "#/r/ccbridge/run/P3.T9");
          res.unknownRun = txt(main(noneRun));
          const d = named(); const other = clone(d.runs.find((r) => r.id === PLAN));
          other.id = "t1201-000000-plan-other-folder"; other.repo = "/Users/x/other/ccbridge";
          other.label = "P3: Other folder plan"; other.label_repo = "ccbridge P3: Other folder plan";
          d.runs.push(other);
          const amb = await open(d, "#/r/ccbridge/plan/p3");
          res.amb = {hash: amb.win.location.hash, text: txt(main(amb)),
                     links: main(amb).findAll((e) => e.tagName === "A").map((a) => [a.getAttribute("href"), a.getAttribute("title")])};
          const plain = await open(named(), "#/r/ccbridge/plan/not-a-ref-id");       // an id, not ref-shaped: as before
          res.plain = txt(main(plain));
          return res;
        """)
        self.assertEqual(out["unknown"]["hash"], "#/r/ccbridge/plan/P9")
        self.assertIn("No plan or task named P9 in ccbridge.", out["unknown"]["text"])
        self.assertNotIn("graph.json", out["unknown"]["text"])
        self.assertIn("No plan or task named P3.T9 in ccbridge.", out["unknownRun"])
        self.assertEqual(out["amb"]["hash"], "#/r/ccbridge/plan/p3")                    # not redirected to either
        self.assertIn("p3 is ambiguous in ccbridge", out["amb"]["text"])
        self.assertIn("P3: Run board plan", out["amb"]["text"])
        self.assertIn("P3: Other folder plan", out["amb"]["text"])
        self.assertIn("~/other/ccbridge", out["amb"]["text"])
        hrefs = [h for h, _ in out["amb"]["links"]]
        self.assertIn("#/r/ccbridge/plan/" + PLAN, hrefs)
        self.assertIn("#/r/ccbridge/plan/t1201-000000-plan-other-folder", hrefs)
        self.assertIn(["#/r/ccbridge/plan/" + PLAN, PLAN], out["amb"]["links"])       # the id on hover
        self.assertIn("graph.json", out["plain"])
        self.assertNotIn("No plan or task named", out["plain"])

    def test_board_names_ui_plans_follow_plan_order(self):
        out = self.run_js("""
          const d = named();
          const extra = clone(d.runs.find((r) => r.id === PLAN));
          Object.assign(extra, {id: "t1201-000000-plan-newer", title: "Newer plan", ref: "P4", label: "P4: Newer plan",
            label_repo: "ccbridge P4: Newer plan", open: false, status: "done", created: "2026-11-27T11:00:00Z"});
          d.runs.unshift(extra);
          d.repos.find((x) => x.project === "ccbridge").plan_order = [PLAN, "t1201-000000-plan-newer"];
          const t = await open(d, "#/r/ccbridge/plans");
          const old = named();
          old.runs.unshift(Object.assign(clone(extra), {ref: undefined, label: undefined, label_repo: undefined}));
          const u = await open(old, "#/r/ccbridge/plans");                 // an older server: newest created first
          return {order: cls(t.$("page"), "tx").map(txt), old: cls(u.$("page"), "tx").map(txt)};
        """)
        self.assertEqual(out["order"], ["P3: Run board plan", "P4: Newer plan"])
        self.assertEqual(out["old"], ["Newer plan", "P3: Run board plan"])

    def test_board_names_ui_home_mixes_repos_with_repo_prefix(self):
        out = self.run_js("""
          const t = await open(named(), "#/plans");
          const live = cls(t.$("page"), "lrow").map((a) => [txt(cls(a, "tt")[0]), cls(a, "tt")[0].getAttribute("title")]);
          return {live, rows: cls(t.$("page"), "repo").map(txt).join("|")};
        """)
        live = dict(out["live"])
        self.assertEqual(live.get("ccbridge P3 · T2: Board page"), PAGE)
        self.assertEqual(live.get("mast P1 · T1: Mast README"), "t1127-084810-mast-readme-for-github")
        self.assertIn("Plan in progress: P3: Run board plan", out["rows"])

    def test_board_names_ui_older_server_titles_and_ids(self):
        out = self.run_js("""
          const t = await open(H.fixture("runs.json"), "#/r/ccbridge/run/" + PAGE);
          const page = t.$("page");
          return {title: txt(cls(page, "title")[0]), ids: cls(page, "st").slice(0, 2).map((s) => txt(cls(s, "id")[0]))};
        """)
        self.assertEqual(out["title"], "ccbridge — the run board page (one tab for a whole run: plan + all its tasks) task in "
                                        "Run board: one page for a whole run")
        self.assertEqual(out["ids"], ["P1", "P2"])


if __name__ == "__main__":
    unittest.main()

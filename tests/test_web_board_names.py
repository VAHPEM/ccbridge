# -*- coding: utf-8 -*-
"""The run board shows short names (P49 · T4, board_names_ui): pages render runs.json's `label` (made by `names`, never by
the page) through the real DOM code, steps S<n> and checklist problems C<n> from `steps`, the full id on hover; addresses
take a short ref (`#/r/ccbridge/plan/P3`, `.../run/P3.T2`) and show the id's page; a repo's plans follow its
`plan_order`; an older server without names: titles as before. The Terminal tab's plans dialog and the Plans page, on the
fake DOM and server."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_web_board import NODE, app  # noqa: E402
from test_web_finder import plans_page  # noqa: E402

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
""" % (PLAN, PAGE, MAST_PLAN)

# the Terminal tab's plans dialog: its list, then PLAN's board (BEACON is linked to no step there: a row of its own)
DIALOG = SETUP + """
const doc = named();
delete doc.runs.find((r) => r.id === PLAN).links.P3;
const t = await H.boot({term: true, routes: {"/api/runs.json": {status: 200, body: doc},
  ["/api/run/" + PLAN + ".json"]: {status: 200, body: H.fixture("plan_graph.json")}}});
"""

# the Plans page on the named board, with the graphs of PLAN and PAGE
ON_PAGE = """
  Object.assign(runs, named());
  R["/api/run/" + PLAN + ".json"] = {status: 200, body: D.H.fixture("plan_graph.json")};
  R["/api/run/" + PAGE + ".json"] = {status: 200, body: D.H.fixture("task_graph.json")};
"""


def on_page(body, hash_, before=""):
    return plans_page(body, hash_, SETUP.replace("H.fixture", "D.H.fixture") + ON_PAGE + before)


@unittest.skipUnless(NODE, "node is not installed")
class BoardNamesUi(unittest.TestCase):
    def test_board_names_ui_plans_dialog_rows_and_board_labels_id_on_hover(self):
        out = app(DIALOG + """
          const d = await t.plansDlg("ccbridge");
          const list = cls(d(), "dplan").map((b) => [txt(cls(b, "dpt")[0]), b.getAttribute("title")]);
          cls(d(), "dplan")[0].click(); await t.settle(); await t.timers.fire();
          const jobs = cls(d(), "job").map((j) => [txt(cls(j, "jn")[0]), txt(cls(j, "js")[0]), j.getAttribute("title")]);
          const rows = cls(d(), "row").map((r) => [txt(cls(r, "tx")[0]), cls(r, "tx")[0].getAttribute("title")]);
          return {list, jobs, rows};
        """, timeout=240)
        self.assertIn(["P3: Run board plan", "P3: Run board plan (" + PLAN + ")"], out["list"])
        job = [j for j in out["jobs"] if j[0] == "P3 · T2: Board page"]
        self.assertEqual(len(job), 1, out["jobs"])
        self.assertTrue(job[0][1].startswith("S2 · "), job[0])                 # the plan step S<n>, not P<n>
        self.assertTrue(job[0][2].endswith("(P2, " + PAGE + ")"), job[0])     # ids on hover
        # a run not numbered yet: its title, as before
        self.assertIn(["beacon — write graph.json next to graph.html", "t1127-090510-beacon-graph-json"], out["rows"])

    def test_board_names_ui_task_page_checks_c(self):
        out = on_page("""
          const nodes = w.all((e) => e.hasClass("pl-node")).map((b) => b.childNodes[1]);
          return {ids: nodes.map((m) => [txt(m), m.getAttribute("title")]), head: txt(w.all((e) => e.tagName === "HEADER" || e.hasClass("pl-sh"))[0])};
        """, "#/r/ccbridge/run/" + PAGE)
        self.assertEqual(out["ids"][:4], [["C1", "P1"], ["C2", "P2"], ["C3", "P3"], ["C4", "P4"]])

    def test_board_names_ui_routes_take_short_refs(self):
        out = app(SETUP + """
          const boot = async (hash) => { const st = stubPlans(); const t = await H.boot({hash, loadPlans: st.load,
            routes: {"/api/runs.json": {status: 200, body: named()}}}); await t.timers.fire(); return t; };
          const res = {};
          for (const h of ["#/r/ccbridge/plan/P3", "#/r/ccbridge/run/P3.T2", "#/r/ccbridge/run/p3.t2", "#/r/ccbridge/run/P3",
                           "#/r/mast/plan/P1"]) {
            const t = await boot(h);
            res[h] = {hash: t.win.location.hash, entries: t.win.history.entries.length};
          }
          // typed into the address bar on an open page (hashchange)
          const t = await boot("#/plans");
          await t.go("#/r/ccbridge/run/P3.T1.R1");
          res.typed = t.win.location.hash;
          res.unknown = (await boot("#/r/ccbridge/plan/P9")).win.location.hash;
          return res;
        """, timeout=240)
        want = {"#/r/ccbridge/plan/P3": "plan/" + PLAN, "#/r/ccbridge/run/P3.T2": "run/" + PAGE,
                "#/r/ccbridge/run/p3.t2": "run/" + PAGE, "#/r/ccbridge/run/P3": "plan/" + PLAN}        # a plan: its plan page
        for h, path in want.items():
            self.assertEqual(out[h], {"hash": "#/r/ccbridge/" + path, "entries": 1}, h)        # the id, no new entry
        self.assertEqual(out["#/r/mast/plan/P1"]["hash"], "#/r/mast/plan/" + MAST_PLAN)        # P1 of that repo
        self.assertEqual(out["typed"], "#/r/ccbridge/run/t1127-101500-review-run-board-api")
        self.assertEqual(out["unknown"], "#/r/ccbridge/plan/P9")                             # nothing named so

    def test_board_names_ui_unknown_or_ambiguous_ref_says_so(self):
        """Review F1: a short ref no run has gets a clear 'not found' note; a ref two folders of one project share is not
        opened silently: the page says it is not unique and links both ids."""
        said = """return {hash: w.win.location.hash, text: w.panel("Which one"), links: w.all((e) => e.getAttribute("aria-label") === "Which one")[0]
          .findAll((e) => e.tagName === "A").map((a) => a.getAttribute("href"))};"""
        none = on_page(said, "#/r/ccbridge/plan/P9")
        self.assertIn("Nothing is named P9 in ccbridge", none["text"])
        self.assertIn("Nothing is named P3.T9 in ccbridge", on_page(said, "#/r/ccbridge/run/P3.T9")["text"])
        amb = on_page(said, "#/r/ccbridge/plan/p3", """
          const other = JSON.parse(JSON.stringify(runs.runs.find((r) => r.id === PLAN)));
          Object.assign(other, {id: "t1201-000000-plan-other-folder", repo: "/Users/x/other/ccbridge", label: "P3: Other folder plan"});
          runs.runs.push(other);
        """)
        self.assertEqual(amb["hash"], "#/r/ccbridge/plan/p3")                    # not redirected to either
        for part in ("p3 is not unique in ccbridge", "P3: Run board plan", "P3: Other folder plan", "~/other/ccbridge"):
            self.assertIn(part, amb["text"])
        self.assertIn("#/r/ccbridge/plan/" + PLAN, amb["links"])
        self.assertIn("#/r/ccbridge/plan/t1201-000000-plan-other-folder", amb["links"])

    def test_board_names_ui_plans_follow_plan_order(self):
        add = """
          const extra = JSON.parse(JSON.stringify(runs.runs.find((r) => r.id === PLAN)));
          Object.assign(extra, {id: "t1201-000000-plan-newer", title: "Newer plan", ref: "P4", label: "P4: Newer plan",
            label_repo: "ccbridge P4: Newer plan", created: "2026-11-27T11:00:00Z"});
          runs.runs.unshift(extra);
        """
        said = """return w.all((e) => e.hasClass("pl-prow") && e.tagName === "A").map((a) => a.getAttribute("href").split("/").pop());"""
        order = on_page(said, "#/r/ccbridge/plans", add + """
          runs.repos.find((x) => x.project === "ccbridge").plan_order = [PLAN, "t1201-000000-plan-newer"];""")
        self.assertEqual(order, [PLAN, "t1201-000000-plan-newer"])
        old = on_page(said, "#/r/ccbridge/plans", add)             # no `plan_order`: newest created first
        self.assertEqual(old, ["t1201-000000-plan-newer", PLAN])

    def test_board_names_ui_older_server_titles_and_ids(self):
        out = plans_page("""
          return {title: w.panel("Selected task"), ids: w.all((e) => e.hasClass("pl-node")).slice(0, 2).map((b) => txt(b.childNodes[1]))};
        """, "#/r/ccbridge/run/" + PAGE, 'R["/api/run/%s.json"] = {status: 200, body: D.H.fixture("task_graph.json")};' % PAGE)
        self.assertTrue(out["title"].startswith("ccbridge run board pageCriteria"), out["title"])       # no short name
        self.assertEqual(out["ids"], ["P1", "P2"])


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""The home view on a changed poll (board_core.js `reuse`, board_repo.js `renderHome`): only the parts whose inputs changed
are built again, and the page shows exactly what a fresh page on the same document shows (node, fake DOM and server)."""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from test_delta_page import SETUP  # noqa: E402
from test_web_board import NODE, app  # noqa: E402

# made(t, fn): how many elements of each tag the page creates while fn runs; same(t, d): the page equals a fresh one on d
HELPERS = """
async function made(t, fn) {
  const real = t.doc.createElement, tags = {};
  t.doc.createElement = function (tag) { tags[tag] = (tags[tag] || 0) + 1; return real.call(this, tag); };
  try { await fn(); } finally { t.doc.createElement = real; }
  return tags;
}
async function fresh(d, hash) { const t = await boot(clone(d), hash || "#/plans"); await t.timers.fire(); return shot(t); }
async function same(t, d, hash) { return shot(t) === await fresh(d, hash); }
const row = (t, p) => t.$("page").findAll((e) => e.getAttribute("data-k") === "repo:" + p)[0];
"""


@unittest.skipUnless(NODE, "node is not installed")
class HomeRender(unittest.TestCase):
    def run_js(self, body):
        return app(SETUP + HELPERS + body, timeout=240)

    def test_home_render_unchanged_row_kept_changed_row_updated(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(clone(d), "#/plans");
          await t.timers.fire();
          const keep = row(t, "mast"), keepH3 = keep.childNodes[0].childNodes[0];
          const n = clone(d);
          const x = n.repos.find((r) => r.project === "ccbridge");
          x.runs += 5; x.updated = "2026-11-27T11:59:30Z"; x.alerts = [{kind: "burn", text: "burning"}];
          const tags = await made(t, () => poll(t, n));
          return {h3: tags.h3 || 0, kept: row(t, "mast") === keep && keep.childNodes[0].childNodes[0] === keepH3,
            text: row(t, "ccbridge").textContent, same: await same(t, n)};
        """)
        self.assertEqual(out["h3"], 1)            # one repo row built again, not all of them
        self.assertTrue(out["kept"])
        self.assertIn("updated just now", out["text"])
        self.assertTrue(out["same"])

    def test_registry_only_repo_row_renders(self):
        """A registered repo without runs (`webruns.listed_repos`), one named like a project with runs too: rows of
        their own, the Terminal delete control, 0 runs, no last run, the Repositories count = the rows."""
        out = self.run_js("""
          const d = base();
          d.repos = d.repos.slice(0, 5);                     // one page (8 rows) holds them all
          const blank = {runs: 0, running: 0, needs: 0, waiting_on_orchestrator: 0, updated: null, active_plans: [],
                         last_run: null, activity: new Array(14).fill(0), listable: true};
          d.repos.push(Object.assign({}, blank, {project: "rustcloak", repo: "/r/rustcloak", term_key: "aaaaaaaaaaaa"}),
                       Object.assign({}, blank, {project: "mast", repo: "/oss/mast", term_key: "bbbbbbbbbbbb"}));
          const t = await boot(clone(d), "#/plans");
          await t.timers.fire();
          const all = t.$("page").findAll((e) => (e.getAttribute("data-k") || "").startsWith("repo:"))
            .map((e) => [e.getAttribute("data-k"), e.byClass("rdel").length, e.textContent.includes("0 runs")]);
          return {all, nav: t.$("nav").childNodes.map(txt), n: d.repos.length, same: await same(t, d)};
        """)
        self.assertIn(["repo:rustcloak@aaaaaaaaaaaa", 1, True], out["all"])
        self.assertIn(["repo:mast@bbbbbbbbbbbb", 1, True], out["all"])
        self.assertEqual(len([k for k, _, _ in out["all"] if k.startswith("repo:mast")]), 2)
        self.assertEqual(len(out["all"]), out["n"])
        self.assertEqual(out["nav"], ["Home", "Plans2", "Terminal1", "Eureka", "Map", "Machine"])
        self.assertTrue(out["same"])

    def test_home_render_removed_and_added_run_and_repo(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(clone(d), "#/plans");
          await t.timers.fire();
          const res = [];
          const n = clone(d);
          n.repos = n.repos.filter((r) => r.project !== "labhand");                 // a repo gone
          n.repos.push(Object.assign(clone(d.repos[1]), {project: "newrepo", repo: "/r/newrepo"}));   // and one new
          const r = n.runs.find((x) => x.project === "ccbridge" && !x.open);
          n.runs.push(Object.assign(clone(r), {id: "t1-added-run", title: "added run", status: "running", open: true,
            job: {elapsed_s: 125}}));                                               // a new run in "Running now"
          const tags = await made(t, () => poll(t, n));
          res.push(await same(t, n), !!row(t, "newrepo"), !row(t, "labhand"), t.$("page").textContent.includes("added run"));
          const m = clone(n);
          m.runs = m.runs.filter((x) => x.id !== "t1-added-run");                  // the run gone again
          await poll(t, m);
          res.push(await same(t, m), !t.$("page").textContent.includes("added run"));
          return {res, h3: tags.h3 || 0};
        """)
        self.assertEqual(out["res"], [True] * 6)
        self.assertEqual(out["h3"], 1)            # only the new repo's row is built

    def test_home_render_markers_updated(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(clone(d), "#/plans");
          await t.timers.fire();
          const res = [];
          const n = clone(d);
          const x = n.repos.find((r) => r.project === "mast");
          x.running = 2;                                                            // the repo's running marker
          const live = n.runs.find((r) => r.id === "t1-cross-a");
          live.job = {elapsed_s: 3600};                                             // a running run's clock
          await poll(t, n);
          res.push(await same(t, n), row(t, "mast").byClass("i-run").length === 1);
          const m = clone(n);
          m.repos.find((r) => r.project === "mast").running = 0;
          m.runs.find((r) => r.id === "t1-cross-a").status = "done";               // no longer running: marker gone
          await poll(t, m);
          res.push(await same(t, m), row(t, "mast").byClass("i-run").length === 0);
          return res;
        """)
        self.assertEqual(out, [True, True, True, True])

    def test_home_render_needs_and_dialog_and_navigation(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(clone(d), "#/plans");
          await t.timers.fire();
          const res = [];
          const n = clone(d);
          n.needs[0].text = "other text";
          n.needs.push(Object.assign(clone(n.needs[0]), {text: "a twin of the first"}));   // two items with one key
          n.needs.splice(1, 1);
          await poll(t, n);
          res.push(await same(t, n));
          const b = t.$("page").findAll((e) => e.getAttribute("data-k") === "tk:repo:ccbridge")[0];
          b.click();                                                                // a dialog: its button says so
          res.push(b.getAttribute("aria-expanded") === "true");
          await poll(t, n);
          const open = shot(t);
          t.doc.dispatch("keydown", {key: "Escape", target: t.doc.activeElement});   // closed again
          await t.settle();
          res.push(open !== shot(t) && await same(t, n) && b.getAttribute("aria-expanded") === "false");
          await t.go("#/r/ccbridge");                                               // away and back: built again
          await t.go("#/plans");
          res.push(await same(t, n));
          await poll(t, d);
          res.push(await same(t, d));
          return res;
        """)
        self.assertEqual(out, [True] * 5)

    def test_home_render_stub_in_a_new_parent_is_built(self):
        # every repo row kept by `reuse` while its parent is new (the filter's "No repository matches" -> rows again)
        out = self.run_js("""
          const d = base();
          const t = await boot(clone(d), "#/plans");
          await t.timers.fire();
          await t.go("#/plans?q=zzzz-no-such");
          const none = t.$("page").textContent.includes("No repository matches");
          await t.go("#/plans");
          const ok = await same(t, d);
          const empty = t.$("page").findAll((e) => e.getAttribute("data-k") && e.getAttribute("data-k").startsWith("repo:")
            && !e.childNodes.length).length;
          return {none, ok, empty};
        """)
        self.assertTrue(out["none"])
        self.assertTrue(out["ok"])
        self.assertEqual(out["empty"], 0)

    def test_home_render_poll_interval_counts_from_the_poll_start(self):
        # freshness: a poll that took 300 ms leaves 700 ms to the next one (period 1 s with running runs, not 1 s + the poll)
        out = self.run_js("""
          let clock = Date.UTC(2026, 10, 27, 12, 0, 0);
          const doc = H.makeDoc(), win = H.makeWin("#/plans"), timers = H.makeTimers();
          const srv = H.makeServer({"/api/runs.json": {status: 200, body: H.fixture("runs.json")}});
          const fetch = async (p, o) => { clock += 300; return srv.fetch(p, o); };
          const a = B.createApp({document: doc, window: win, fetch, setTimeout: timers.setTimeout,
            clearTimeout: timers.clearTimeout, now: () => clock});
          a.start();
          await H.settle();
          await timers.fire();
          const slow = timers.delays();
          return {slow};
        """)
        self.assertEqual(out["slow"], [700])      # runs only (eureka keeps the 2.5 s pace): 300 ms, 1 s (running runs)

    def test_home_render_backoff_after_slow_failure_is_full(self):
        # a poll failing as slowly as the backoff (a server that accepts and hangs) must not retry back to back:
        # the full backoff holds after a failure, the elapsed time is subtracted only after a success
        out = self.run_js("""
          let clock = Date.UTC(2026, 10, 27, 12, 0, 0), lag = 300;
          const doc = H.makeDoc(), win = H.makeWin("#/plans"), timers = H.makeTimers();
          const srv = H.makeServer({"/api/runs.json": {status: 200, body: H.fixture("runs.json")}});
          const fetch = async (p, o) => { clock += lag; return srv.fetch(p, o); };
          const a = B.createApp({document: doc, window: win, fetch, setTimeout: timers.setTimeout,
            clearTimeout: timers.clearTimeout, now: () => clock});
          a.start();
          await H.settle();
          await timers.fire();
          srv.down = true; lag = 6000;                         // fails after 6 s, longer than the 5 s backoff
          await timers.fire();
          const first = timers.delays();
          await timers.fire();
          const second = timers.delays();
          srv.down = false; lag = 300;                         // recovered: back to the start-timed interval
          await timers.fire();
          return {first, second, back: timers.delays()};
        """)
        self.assertEqual(out["first"], [5000])    # full backoff, not 5000 - 6000 -> 0
        self.assertEqual(out["second"], [10000])
        self.assertEqual(out["back"], [400])

    def test_home_render_reused_rows_keep_delete_and_forget(self):
        # a row kept by `reuse` still opens the shared repo dialog (trash can / "Remove from list…") for its own repo
        out = self.run_js("""
          const d = base();
          const by = (doc, p) => doc.repos.find((r) => r.project === p);
          Object.assign(by(d, "ccbridge"), {listable: true, term_key: "0123456789ab"});
          Object.assign(by(d, "mast"), {listable: false, unlisted: "missing"});
          const t = await boot(clone(d), "#/plans");
          const calls = [];
          t.srv.handlers["/api/term/token"] = async () => ({status: 200, body: {token: "tok1"}});
          t.srv.handlers["/api/term/repos/delete"] = async (o) => { calls.push(["delete", JSON.parse(o.body)]);
            return {status: 200, body: {name: "ccbridge", path: "/Users/ve/ccbridge", dirty: false, refusal: null, history: {tasks: 1, open: 0}}}; };
          t.srv.handlers["/api/term/repos/forget"] = async (o) => { calls.push(["forget", JSON.parse(o.body)]);
            return {status: 200, body: {name: "mast", path: JSON.parse(o.body).path, unlisted: "missing", history: {tasks: 1, open: 0}, refusal: null}}; };
          await t.timers.fire();
          const c0 = row(t, "ccbridge"), m0 = row(t, "mast");
          const n = clone(d);
          const other = n.repos.find((r) => r.project !== "ccbridge" && r.project !== "mast");
          other.runs += 3;
          const tags = await made(t, () => poll(t, n));
          const kept = row(t, "ccbridge") === c0 && row(t, "mast") === m0;
          const dlg = () => t.doc.body.byClass("rdlg")[0] || null;
          const btn = (text) => dlg().findAll((e) => e.tagName === "BUTTON").find((b) => b.textContent === text);
          c0.byClass("rdel")[0].click(); await t.settle();
          const delText = dlg() ? dlg().findAll((e) => e.tagName === "P")[0].textContent : null;
          btn("Cancel").click(); await t.settle();
          const closed = !dlg();
          m0.byClass("rrm")[0].click(); await t.settle();
          const forgetShown = !!dlg() && !!btn("Remove from list");
          return {h3: tags.h3 || 0, kept, delText, closed, forgetShown, calls, same: await same(t, n)};
        """)
        self.assertEqual(out["h3"], 1)            # only the changed repo's row built again
        self.assertTrue(out["kept"])
        self.assertEqual(out["delText"], "Delete “ccbridge”?")
        self.assertTrue(out["closed"])
        self.assertTrue(out["forgetShown"])
        self.assertEqual(out["calls"][0], ["delete", {"repo": "0123456789ab"}])
        self.assertEqual(out["calls"][1][0], "forget")
        self.assertTrue(out["same"])


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""The board page's delta polls (board_core.js, `applyDelta`, `shownNow`), under node with the fake DOM and server."""
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from test_web_board import NODE, app  # noqa: E402

from ccbridge import webcache, webdelta  # noqa: E402

PLAN = "t1127-085000-plan-run-board"
PAGE = "t1127-090533-ccbridge-run-board-page"

# A smaller document with every kind of cross reference: a task of a ccbridge plan in another repo, a task of a mast
# plan in ccbridge, a repo known only by its usage, Claude's items beside Ve's.
SETUP = """
const clone = (x) => JSON.parse(JSON.stringify(x));
const PLAN = "%s", PAGE = "%s";
function base() {
  const d = clone(H.fixture("runs.json"));
  d.runs = d.runs.slice(0, 14);
  const t = d.runs.find((r) => r.id === PAGE);
  d.runs.push(Object.assign(clone(t), {id: "t1-cross-a", title: "cross task in mast", project: "mast", plan: PLAN, status: "running"}),
    Object.assign(clone(t), {id: "t1-cross-b", title: "cross task in ccbridge", project: "ccbridge", plan: "t1127-084800-plan-publish-mast", status: "queued"}));
  d.needs.push({run: "t1-cross-a", project: "mast", kind: "question", node: "P1", who: "orchestrator", text: "cross?"});
  d.usage.total_1h = clone(d.usage.total_7d);
  d.usage.other_repos = [Object.assign(clone(d.repos[0]), {project: "usage-only", runs: 0, last_run: null})];
  d.terminal_waiting = 1; d.terminal_quiet = 1;
  return d;
}
const boot = (doc, hash, extra) => {
  const routes = Object.assign({"/api/runs.json": {status: 200, body: doc},
    ["/api/run/" + PLAN + ".json"]: {status: 200, body: H.fixture("plan_graph.json")},
    ["/api/run/" + PAGE + ".json"]: {status: 200, body: H.fixture("task_graph.json")}}, extra || {});
  return H.boot({hash, routes});
};
const VIEWS = ["#/plans", "#/r/ccbridge", "#/r/mast", "#/r/ccbridge?tab=needs", "#/r/ccbridge?tab=plans", "#/r/ccbridge?side=claude",
  "#/r/ccbridge/run/" + PAGE, "#/r/ccbridge/run/" + PAGE + "/timeline", "#/r/ccbridge/run/t9-gone", "#/r/mast/run/t1-cross-a",
  "#/r/ccbridge/plan/" + PLAN, "#/r/ccbridge/plan/" + PLAN + "/tasks", "#/r/ccbridge/plan/" + PLAN + "/checklist",
  "#/r/mast/plan/t1127-084800-plan-publish-mast", "#/"];
const shot = (t) => [t.doc.title, ...["crumb", "nav", "page"].map((i) => dump(t.$(i))),
  ...t.doc.body.byClass("dlgbk").map(dump)].join("\\n");
const dump = (e) => (e.nodeType === 3 ? e.nodeValue : "<" + e.tagName + " " + JSON.stringify(e.attrs) + ">" + e.childNodes.map(dump).join("") + "</>");
const poll = async (t, doc) => { t.routes["/api/runs.json"] = {status: 200, body: doc}; await t.timers.fire(); };
""" % (PLAN, PAGE)

# Every change one poll can bring, one item at a time: [name, edit(doc)]
CHANGES = """
const bumpTok = (x) => { if (x) for (const k of Object.keys(x)) if (typeof x[k] === "number") x[k] = x[k] * 2 + 1000000; };
function changes(d) {
  const out = [];
  d.runs.forEach((r, i) => {
    out.push(["run " + r.id, (n) => { const x = n.runs[i]; x.title = "new title " + i; x.updated = "2026-11-27T11:59:30Z";
      x.created = "2026-11-26T01:00:00Z"; x.duration_s = (x.duration_s || 0) + 3600; x.done = (x.done || 0) + 1; x.total = (x.total || 0) + 3;
      x.q = 2; x.v = 3; x.p = 1; x.ctx = 5000; x.queued_reason = "held"; x.labels = ["zz"]; x.req = "REQ-3"; bumpTok(x.tokens);
      if (x.job) x.job.elapsed_s += 600; x.repo = "/elsewhere/r"; }]);
    out.push(["status " + r.id, (n) => { const x = n.runs[i]; x.status = x.status === "done" ? "running" : "done"; x.open = !x.open; x.job = null; }]);
    out.push(["gone " + r.id, (n) => { n.runs.splice(i, 1); }]);
  });
  d.repos.forEach((r, i) => {
    out.push(["repo " + r.project, (n) => { const x = n.repos[i]; x.runs += 5; x.running += 1; x.needs += 1; x.updated = "2026-11-27T11:59:30Z";
      x.repo = "/moved/" + i; x.activity = [9, 9, 9]; bumpTok(x.tokens); bumpTok(x.tokens_7d); bumpTok(x.tokens_24h);
      x.alerts = [{kind: "burn", text: "burning " + i}]; if (x.last_run) x.last_run.title = "other last run"; x.active_plans = []; }]);
  });
  d.needs.forEach((x, i) => {
    out.push(["need " + i, (n) => { n.needs[i].text = "other text " + i; n.needs[i].node = "P7"; }]);
    out.push(["need gone " + i, (n) => { n.needs.splice(i, 1); }]);
    out.push(["need who " + i, (n) => { n.needs[i].who = n.needs[i].who === "ve" ? "orchestrator" : "ve"; }]);
  });
  out.push(["slots", (n) => { n.slots = {running: 7, max: 9}; }],
    ["total_7d", (n) => { bumpTok(n.usage.total_7d); }], ["total_1h", (n) => { bumpTok(n.usage.total_1h); }],
    ["other repo", (n) => { bumpTok(n.usage.other_repos[0].tokens_7d); n.usage.other_repos[0].repo = "/m/u"; }],
    ["terminal_waiting", (n) => { n.terminal_waiting = 4; }], ["terminal_quiet", (n) => { n.terminal_quiet = 5; }],
    ["generated", (n) => { n.generated += 1; }]);
  return out;
}
/** After each poll a forced render must find nothing left to change: else `shownNow` misses something the view reads. */
async function sweep(t, d, where, stale, only) {
  let skipped = 0, polls = 0;
  for (const [name, edit] of changes(d)) {
    if (only && !only(name)) continue;
    const n = clone(d); edit(n);
    for (const doc of [n, d]) {                                  // there and back
      const m0 = t.doc.mutations;
      await poll(t, doc);
      polls++; if (t.doc.mutations === m0) skipped++;
      const before = shot(t);
      t.app.state.dirty = true; t.app.render();
      if (shot(t) !== before) stale.push(where + ": " + name);
    }
  }
  return {polls, skipped};
}
"""


@unittest.skipUnless(NODE, "node is not installed")
class DeltaPage(unittest.TestCase):
    def run_js(self, body):
        return app(SETUP + CHANGES + body, timeout=240)

    def test_delta_page_shown_now_names_all_a_view_reads(self):
        out = self.run_js("""
          const stale = [], skipped = {};
          for (const h of VIEWS) {
            const d = base();
            const t = await boot(d, h);
            await t.timers.fire();
            skipped[h] = (await sweep(t, d, h, stale)).skipped;
          }
          return {stale, skipped};
        """)
        self.assertEqual(out["stale"], [])
        for view in ("#/plans", "#/r/ccbridge", "#/r/ccbridge/run/" + PAGE, "#/r/ccbridge/plan/" + PLAN, "#/"):
            self.assertGreater(out["skipped"][view], 0, view)          # and it does save renders

    def test_delta_page_shown_now_with_a_dialog(self):
        out = self.run_js("""
          const stale = [];
          for (const what of ["list", "plan", "tokens"]) {
            const d = base();
            const t = await H.boot({term: true, routes: {"/api/runs.json": {status: 200, body: d},
              ["/api/run/" + PLAN + ".json"]: {status: 200, body: H.fixture("plan_graph.json")}}});
            const dlg = await t.plansDlg("ccbridge", what === "list" ? null : PLAN);
            if (what === "tokens") { dlg().byClass("tokb")[0].click(); await t.settle(); }
            if (!t.app.state.dlg) throw new Error("no dialog " + what);
            await sweep(t, d, "dialog " + what, stale);
          }
          return stale;
        """)
        self.assertEqual(out, [])

    def test_delta_page_content_as_a_full_render(self):
        # a page fed by deltas over many polls reads like one that got the last document whole
        out = self.run_js("""
          const bad = [];
          let deltas = 0;
          for (const h of VIEWS) {
            let d = base();
            const t = await boot(d, h);
            await t.timers.fire();
            const steps = changes(d).filter((x, i) => i % 7 === 0 || /terminal|slots|total/.test(x[0]));
            for (const [, edit] of steps) {
              const n = clone(d);
              try { edit(n); } catch (e) { continue; }             // an item an earlier step removed
              d = n;
              await poll(t, d);
            }
            d = clone(d);
            d.runs.reverse(); d.runs.push(Object.assign(clone(d.runs[0]), {id: "t2-added", title: "added late"}));
            await poll(t, d);
            deltas += t.srv.log.filter((l) => l.path.includes("?since=")).length;
            const u = await boot(clone(d), h);
            await u.timers.fire();
            if (shot(t) !== shot(u)) bad.push(h);
          }
          return {bad, deltas};
        """)
        self.assertEqual(out["bad"], [])
        self.assertGreater(out["deltas"], 100)


    def test_delta_page_asks_for_changes_since_what_it_holds(self):
        out = self.run_js("""
          const t = await boot(base(), "#/plans");
          const first = t.srv.log[0];
          const v = t.app.state.held.version;
          const n = t.srv.log.length;
          const m0 = t.doc.mutations;
          await t.timers.fire();
          const next = t.srv.log[n];
          return {first: [first.path, first.inm], next: [next.path, next.inm], v, quiet: t.doc.mutations - m0,
                  same: t.app.state.held.version === v};
        """)
        self.assertEqual(out["first"], ["/api/runs-delta.json", None])
        self.assertEqual(out["next"], ["/api/runs-delta.json?since=" + out["v"], '"%s"' % out["v"]])
        self.assertEqual((out["quiet"], out["same"]), (0, True))

    def test_delta_page_bad_delta_fetches_everything_at_once(self):
        # whatever is wrong with a delta: nothing of it is shown, everything is fetched in the same poll
        out = self.run_js("""
          const bad = {
            "another version": (v) => ({version: "bb", since: "aa", runs: [], parts: {terminal_waiting: 9}, gone: []}),
            "unknown run in order": (v) => ({version: "bb", since: v, runs: [], parts: {terminal_waiting: 9}, gone: [], order: ["nope"]}),
            "run it cannot place": (v) => ({version: "bb", since: v, runs: [{id: "nope"}], parts: {terminal_waiting: 9}, gone: []}),
            "null run": (v) => ({version: "bb", since: v, runs: [null], parts: {}, gone: []}),
            "no version": (v) => ({since: v, runs: [], parts: {}, gone: []}),
            "no gone": (v) => ({version: "bb", since: v, runs: [], parts: {}}),
            "not json": () => "{half",
          };
          const res = {};
          for (const name of Object.keys(bad)) {
            const d = base();
            const t = await boot(d, "#/plans");
            const v = t.app.state.held.version;
            const next = clone(d); next.runs[0].title = "after the bad delta"; next.needs = [];
            t.routes["/api/runs.json"] = {status: 200, body: next};
            const body = bad[name](v);
            t.routes["/api/runs-delta.json?since=" + v] = {status: 200, body};
            const n = t.srv.log.length;
            await t.timers.fire();
            const paths = t.srv.log.slice(n).map((l) => [l.path.split("?")[0] === "/api/runs-delta.json", l.path.includes("since"), !!l.inm])
              .filter((x) => x[0]).map((x) => x.slice(1));
            const u = await boot(clone(next), "#/plans");
            res[name] = [paths, shot(t) === shot(u), t.$("banner").className, t.app.state.held.version !== "bb"];
          }
          return res;
        """)
        for name, got in out.items():
            self.assertEqual(got, [[[True, True], [False, False]], True, "banner hidden", True], name)

    def test_delta_page_failures_never_show_half(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(d, "#/plans");
          const v = t.app.state.held.version;
          const page = () => dump(t.$("page"));
          const p0 = page();
          const res = {};
          // an error status keeps what the page holds: the next poll asks for the changes since it again
          t.routes["/api/runs-delta.json?since=" + v] = {status: 500, body: {error: "x"}};
          await t.timers.fire();
          res.e500 = [page() === p0, t.app.state.held && t.app.state.held.version === v, t.$("banner").className];
          delete t.routes["/api/runs-delta.json?since=" + v];
          await t.timers.fire();
          res.back = [t.$("banner").className, page() === p0];
          // a bad delta, then everything is bad too: an error, the page unchanged, the next poll asks for everything
          t.routes["/api/runs-delta.json?since=" + v] = {status: 200, body: {version: "bb", since: "aa", runs: [], parts: {}, gone: []}};
          t.routes["/api/runs-delta.json"] = {status: 200, body: {version: "cc", doc: {runs: "nope"}}};
          await t.timers.fire();
          res.both = [page() === p0, t.app.state.held, t.$("banner").className];
          const n = t.srv.log.length;
          await t.timers.fire();
          res.again = [t.srv.log[n].path, t.srv.log[n].inm, page() === p0];
          delete t.routes["/api/runs-delta.json?since=" + v];
          delete t.routes["/api/runs-delta.json"];
          const next = clone(d); next.runs = []; next.repos = []; next.needs = [];
          await poll(t, next);
          const u = await boot(clone(next), "#/plans");
          res.empty = [dump(t.$("page")) === dump(u.$("page")), t.$("banner").className, t.app.state.runs.length];
          await poll(t, d);
          res.full = page() === p0;
          return res;
        """)
        self.assertEqual(out["e500"], [True, True, "banner"])
        self.assertEqual(out["back"], ["banner hidden", True])
        self.assertEqual(out["both"], [True, None, "banner"])
        self.assertEqual(out["again"], ["/api/runs-delta.json", None, True])
        self.assertEqual(out["empty"], [True, "banner hidden", 0])
        self.assertTrue(out["full"])

    def test_delta_page_server_restart(self):
        out = self.run_js("""
          const d = base();
          const t = await boot(d, "#/plans");
          const next = clone(d); next.runs[0].title = "since the restart";
          const v = t.app.state.held.version;
          t.routes["/api/runs-delta.json?since=" + v] = {status: 200, body: {version: "dd", doc: next}};
          await t.timers.fire();
          return [t.app.state.held.version, t.app.state.runs.some((r) => r.title === "since the restart"), t.$("banner").className];
        """)
        self.assertEqual(out, ["dd", True, "banner hidden"])

    def test_delta_page_applies_what_the_server_sends(self):
        # the server's own answers (webdelta), applied by the page's applyDelta, give each document back
        def run(i, **kw):
            return dict({"id": f"t{i}", "title": f"Việc {i} 😀 " + "x" * 100}, **kw)
        docs = [{"schema": "s", "runs": [run(i) for i in range(5)], "usage": {"a": 1}}]
        docs.append(dict(docs[-1], runs=[run(7)] + docs[-1]["runs"]))
        docs.append(dict(docs[-1], runs=docs[-1]["runs"][2:]))
        docs.append(dict(docs[-1], runs=docs[-1]["runs"][::-1]))
        docs.append(dict(docs[-1], runs=[run(0, title='"}  ')] + docs[-1]["runs"][1:], extra=[None, 1.5]))
        docs.append({"schema": "s", "runs": []})
        docs.append(dict(docs[-1], runs=[run(1)]))
        versions, since, answers = webdelta.Versions(), None, []
        for doc in docs:
            full = webcache.Encoded(json.dumps(doc, ensure_ascii=False).encode("utf-8"))
            answers.append(versions.answer(full, since).raw.decode("utf-8"))
            since = full.tag
        out = app("""
          let held = null; const got = [], deltas = [];
          for (const text of %s) {
            const a = JSON.parse(text);
            const was = JSON.stringify(held);
            const next = B.applyDelta(held, a);
            if (JSON.stringify(held) !== was) throw new Error("held changed");
            held = next; got.push(held.doc); deltas.push(!a.doc);
          }
          return {got, deltas};
        """ % json.dumps(answers))
        self.assertEqual(out["got"], docs)
        self.assertGreaterEqual(sum(out["deltas"]), 3, out["deltas"])


    def test_delta_page_shown_now_one_field_at_a_time(self):
        # a change of one field alone: nothing else changing with it can hide a counter that is read but not listed
        out = self.run_js("""
          const other = (v) => typeof v === "number" ? v * 2 + 1000000 : typeof v === "string" ? v + "1" : Array.isArray(v) ?
            (v.length ? [] : [9]) : typeof v === "boolean" ? !v : v && typeof v === "object" ?
            Object.fromEntries(Object.entries(v).map(([k, x]) => [k, other(x)])) : 7;
          const stale = [];
          let polls = 0;
          for (const h of VIEWS) {
            const d = base();
            const t = await boot(d, h);
            await t.timers.fire();
            const lists = [["repos", (n) => n.repos], ["other repos", (n) => n.usage.other_repos]];
            for (const [what, list] of lists) for (let i = 0; i < list(d).length; i++)
              for (const k of Object.keys(list(d)[i]).filter((k) => k !== "project")) {
                const n = clone(d); list(n)[i][k] = other(list(n)[i][k]);
                for (const doc of [n, d]) {
                  await poll(t, doc); polls++;
                  const a = shot(t); t.app.state.dirty = true; t.app.render();
                  if (shot(t) !== a) stale.push(h + ": " + what + " " + list(d)[i].project + "." + k);
                }
              }
          }
          return {stale, polls};
        """)
        self.assertEqual(out["stale"], [])
        self.assertGreater(out["polls"], 1000)


    def test_delta_page_shown_now_follows_the_clock(self):
        # only the clock moves between polls, by a day: the plans dialog's "Started" texts follow it
        out = self.run_js("""
          const stale = [], moved = [];
          for (const what of [null, PLAN]) {
            const clock = {t: Date.UTC(2026, 10, 27, 12)};
            const t = await H.boot({term: true, now: () => clock.t, routes: {"/api/runs.json": {status: 200, body: base()},
              ["/api/run/" + PLAN + ".json"]: {status: 200, body: H.fixture("plan_graph.json")}}});
            await t.plansDlg("ccbridge", what);
            const was = shot(t);
            clock.t += 86400e3; await t.timers.fire();
            const a = shot(t);
            moved.push(a !== was);
            t.app.state.dirty = true; t.app.render();
            if (shot(t) !== a) stale.push(String(what));
          }
          return {stale, moved};
        """)
        self.assertEqual(out["stale"], [])
        self.assertEqual(out["moved"], [True, True])

    def test_delta_page_apply_drops_gone_parts_and_sees_added_keys(self):
        out = self.run_js("""
          const held = {version: "a", doc: {runs: [], x: 1, y: 2}};
          const g = B.applyDelta(held, {version: "b", since: "a", runs: [], parts: {}, gone: ["x"]});
          const r = {id: "t1", title: "t"}, a = B.normalizeRuns({runs: [r]});
          const b = B.normalizeRuns({runs: [Object.assign({}, r, {queued_reason: "held"})]}, a.memory);
          const c = B.normalizeRuns({runs: [r]}, b.memory);          // and a key it loses
          return {parts: Object.keys(g.doc).sort(), added: b.runs[0].queued_reason, lost: c.runs[0].queued_reason || null};
        """)
        self.assertEqual(out, {"parts": ["runs", "y"], "added": "held", "lost": None})

if __name__ == "__main__":
    unittest.main()

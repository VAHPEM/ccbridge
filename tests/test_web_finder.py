# -*- coding: utf-8 -*-
"""Ctrl K (ccbridge/web/finder.js): finds plans, tasks, reviews, repositories and pages by name, short name or id, by keyboard
alone, with 1,500 tasks (node, the fake DOM of tests/fixtures/webplans/dom.js)."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_web_board import NODE, code_only  # noqa: E402

import tmp_owner  # noqa: E402

DOM = str(HERE / "fixtures" / "webplans" / "dom.js")
WEB = HERE.parent / "ccbridge" / "web"


def run_js(body, timeout=60):
    """The body's JSON-able result; D = dom.js, F = finder.js, P = plans.js."""
    js = (f"const D = require({json.dumps(DOM)}), F = require({json.dumps(str(WEB / 'finder.js'))}), "
          f"P = require({json.dumps(str(WEB / 'plans.js'))});\n(async () => {{\n{body}\n}})().then("
          "(v) => process.stdout.write(JSON.stringify(v === undefined ? null : v)),"
          "(e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });\n")
    with tmp_owner.TemporaryDirectory() as d:
        path = os.path.join(d, "t.js")
        Path(path).write_text(js, encoding="utf-8")
        p = subprocess.run([NODE, path], capture_output=True, text=True, timeout=timeout, cwd=d, env=dict(os.environ, TZ="UTC"))
    if p.returncode:
        raise AssertionError("node failed:\n" + p.stderr[-3000:])
    return json.loads(p.stdout)


def plans_page(body, hash_="#/plans", setup=""):
    """A started Plans page on the fixture board: `w` = D.page, `R` its routes, `runs` the runs.json body (`setup` may
    change both before the page starts)."""
    return run_js(f"""
      const runs = D.H.fixture("runs.json"), R = {{"/api/runs.json": {{status: 200, body: runs}}}};
      {setup}
      const w = await D.page({json.dumps(hash_)}, R);
      const cls = (root, name) => root.byClass(name), txt = (e) => (e ? e.textContent : null);
      {body}
    """)


# a run as runs.json has it, and the routes of a board with some
RUNS = """
const run = (id, title, o) => Object.assign({id, kind: "task", title, status: "running", open: true, project: "ccbridge", repo: "/x/ccbridge", worktree: true, labels: [], plan: null,
  inferred_plan: null, links: {}, done: 0, total: 2, q: null, v: null, p: null, job: null, ctx: null, queued_reason: null, created: "2026-11-27T10:00:00Z", updated: "2026-11-27T11:00:00Z",
  finished: null, duration_s: 60, graph: "", data: "", tokens: null, req: null, after_req: null, ref: null, label: null, label_repo: null, steps: {}}, o || {});
const plan = (id, title, o) => run(id, title, Object.assign({kind: "plan", status: "plan"}, o));
const repo = (project) => ({project, repo: "/x/" + project, runs: 1, running: 0, needs: 0, waiting_on_orchestrator: 0, updated: null, active_plans: [], last_run: null, activity: new Array(14).fill(0)});
const board = (runs, repos) => ({"/api/runs.json": {status: 200, body: {schema: "ccbridge.runs/2", generated: 1, slots: {running: 0, max: 3}, repos: (repos || ["ccbridge"]).map(repo), runs, needs: [],
  usage: {}, terminal_waiting: 0, terminal_quiet: 0}}});
const SOME = [
  run("t9", "Review t3", {ref: "P2.T3.R1", status: "done", open: false}), run("t3", "Ctrl K finds things", {ref: "P2.T3"}), run("t4", "The map page", {ref: "P21.T3"}),
  run("t5", "Lưu trữ đám mây", {ref: "P2.T4", project: "mast", repo: "/x/mast"}), plan("p2", "The new board", {ref: "P2"}), plan("p21", "Something else", {ref: "P21", status: "done", open: false})];
"""


@unittest.skipUnless(NODE, "node is not installed")
class FinderSearch(unittest.TestCase):
    def find(self, *queries):
        return run_js(RUNS + """
          const w = D.finder(board(SOME, ["ccbridge", "mast", "labhand"]));
          w.finder.open(); await w.settle();
          return %s.map((q) => { w.type(q); return w.rows().map((r) => r.getAttribute("href")); });""" % json.dumps(queries))

    def test_web_finder_by_short_name(self):
        r = "#/r/ccbridge/run/"
        for got in self.find("P2 T3", "p2.t3", "P2 · T3", "p2t3", "ccbridge P2 T3"):
            self.assertEqual(got, [r + "t3", r + "t9"])                    # the task, then its review; never P21's
        p2, review = self.find("P2", "P2 T3 R1")
        self.assertEqual(p2[0], "#/r/ccbridge/plan/p2")
        self.assertNotIn("#/r/ccbridge/plan/p21", p2)
        self.assertEqual(review, [r + "t9"])

    def test_web_finder_by_name_id_repository_and_page(self):
        name, accent, ident, repo, page, two, none = self.find("finds", "luu tru", "t4", "labhand", "machine", "map page", "nothing like it")
        self.assertEqual(name[0], "#/r/ccbridge/run/t3")
        self.assertEqual(accent, ["#/r/mast/run/t5"])
        self.assertIn("#/r/ccbridge/run/t4", ident)
        self.assertEqual(repo, ["#/r/labhand"])
        self.assertEqual(page, ["#/machine"])
        self.assertEqual(two, ["#/r/ccbridge/run/t4"])
        self.assertEqual(none, [])

    def test_web_finder_nothing_typed_shows_pages_open_plans_running(self):
        got = self.find("")[0]
        self.assertEqual(got[:7], ["#/", "#/plans", "#/terminal", "#/eureka", "#/map", "#/machine", "#/r/ccbridge/plan/p2"])
        self.assertNotIn("#/r/ccbridge/plan/p21", got)                     # finished
        self.assertIn("#/r/labhand", got)


@unittest.skipUnless(NODE, "node is not installed")
class FinderKeys(unittest.TestCase):
    def test_web_finder_keyboard_alone(self):
        out = run_js(RUNS + """
          const w = D.finder(board(SOME)), out = {};
          const from = w.doc.createElement("button"); w.doc.body.append(from); from.focus();
          const ev = w.key("k", {ctrlKey: true}); await w.settle();
          out.open = [!!w.input(), w.doc.activeElement === w.input(), !!ev.defaultPrevented, !!ev.stopped];
          w.type("p2");
          const all = w.rows().map((r) => r.getAttribute("href"));
          out.first = w.chosen() === all[0];
          w.key("ArrowDown"); out.second = w.chosen() === all[1];
          out.active = w.input().getAttribute("aria-activedescendant") === w.rows()[1].id;
          w.key("ArrowUp"); w.key("ArrowUp"); out.wraps = w.chosen() === all[all.length - 1];
          w.key("ArrowDown");
          w.key("Tab"); out.tab = w.doc.activeElement === w.input();
          const hits = []; w.doc.addEventListener("click", (e) => hits.push(e.target.getAttribute("href")));   // the shell follows links here
          w.key("Enter", {isComposing: true}); out.composing = hits.length;
          w.key("Enter"); out.enter = hits; out.stillThere = !!w.input();
          await w.timers.fire(); out.closed = !w.input(); out.focus = w.doc.activeElement === from;
          w.key("k", {metaKey: true}); out.again = !!w.input(); w.key("Escape"); out.escape = !w.input();
          return out;""")
        self.assertEqual(out, {"open": [True, True, True, True], "first": True, "second": True, "active": True, "wraps": True, "tab": True,
                               "composing": 0, "enter": ["#/r/ccbridge/plan/p2"], "stillThere": True, "closed": True, "focus": True, "again": True, "escape": True})

    def test_web_finder_ctrl_k_stays_the_terminals_own(self):
        out = run_js(RUNS + """
          const w = D.finder(board(SOME)), term = w.doc.createElement("div"), area = w.doc.createElement("textarea");
          term.className = "xterm"; term.append(area); w.doc.body.append(term);
          const ev = area.dispatch("keydown", {key: "k", ctrlKey: true});
          return [!!w.input(), !!ev.defaultPrevented];""")
        self.assertEqual(out, [False, False])

    def test_web_finder_server_down_then_back_and_only_changes_read(self):
        out = run_js(RUNS + """
          const w = D.finder(board(SOME)), out = [];
          w.srv.down = true; w.finder.open(); await w.settle();
          out.push(w.rows().length, w.text(w.all((e) => e.getAttribute("role") === "status")[0]));
          w.finder.close(); w.srv.down = false; w.finder.open(); await w.settle();
          out.push(w.rows().length > 6); w.finder.close(); w.finder.open();
          out.push(w.rows().length > 6);                                  // known at once, before the answer
          await w.settle(); out.push(w.srv.log[w.srv.log.length - 1].path.includes("?since="));
          return out;""")
        self.assertEqual(out[0], 6)
        self.assertIn("does not answer", out[1])
        self.assertEqual(out[2:], [True, True, True])

    def test_web_finder_escapes_what_tasks_say(self):
        out = run_js(RUNS + """
          const evil = '<img src=x onerror=alert(1)>';
          const w = D.finder(board([run("t1", evil, {ref: "P1.T1"})])); w.finder.open(); await w.settle(); w.type("img");
          return [w.rows()[0].textContent.includes(evil), w.all((e) => e.tagName === "IMG").length];""")
        self.assertEqual(out, [True, 0])

    def test_web_finder_1500_tasks_without_a_pause(self):
        """Every key press searches 1,500 tasks and draws at most 50 rows, in far less than a frame's worth of notice."""
        out = run_js(RUNS + """
          const many = []; for (let i = 0; i < 1500; i++) many.push(run("t" + i + "-task", "Task number " + i + " of the store and the board", {ref: "P" + (i % 30 + 1) + ".T" + (Math.floor(i / 30) + 1)}));
          const w = D.finder(board(many)); w.finder.open(); await w.settle();
          const times = [], n = [];
          for (const q of ["t", "ta", "task", "task 1", "task 14", "board", "P7 T12", "1499", "zzz"]) { const t = process.hrtime.bigint(); w.type(q); times.push(Number(process.hrtime.bigint() - t) / 1e6); n.push(w.rows().length); }
          return {median: times.sort((a, b) => a - b)[4], n, say: w.text(w.all((e) => e.getAttribute("role") === "status")[0])};""")
        self.assertLess(out["median"], 50)
        self.assertEqual(out["n"], [50, 50, 50, 50, 50, 50, 1, 1, 0])
        self.assertIn("Nothing", out["say"])

    def test_web_finder_no_unsafe_sink(self):
        js = code_only((WEB / "finder.js").read_text(encoding="utf-8"))
        self.assertIsNone(re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|\.style\b", js))


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""What runs per repo (`termidle.running`), the repo row's marker, and the markers while no repo is open. Pane dirs are
files in a temp home (test_termidle); the page runs in the node harness."""
import json
import os
import shutil
import unittest
from unittest import mock

from term_helpers import key_of
from test_term_repos_listing import ListingBase
from test_termidle import IdleBase
from test_web_board import NODE
from test_web_terminal import run_node

from ccbridge import config, eureka_store, jobs, termidle, termpoll, termrestart

ZERO = dict.fromkeys(termidle.COUNTS, 0)


class RunningMarker(IdleBase):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(termidle, "_running", {})
        p.start()
        self.addCleanup(p.stop)

    def row(self, repo=None):
        return {"key": key_of(repo or self.repo), "path": repo or self.repo}

    def running(self, *repos):
        self.step()
        return termidle.running([self.row(r) for r in repos or [None]])

    def is_(self, repo=None, **n):
        self.assertEqual(self.running(repo), {key_of(repo or self.repo): dict(ZERO, **n)})

    def test_running_marker_pane_turn_agents_and_background(self):
        d = self.open()
        self.hook(d, "stop")
        self.assertEqual(self.running(), {})
        self.hook(d, "prompt")
        self.is_(turns=1)
        self.hook(d, "stop")
        self.bg[str(d)] = "background command running"
        self.hook(d, "prompt")
        self.hook(d, "stop")
        self.is_(background=1)
        other = self.open(2)
        self.hook(other, "prompt")
        self.is_(turns=1, background=1)

    def test_running_marker_failed_ps_is_unknown(self):
        d = self.open()
        self.hook(d, "stop")
        self.bg[str(d)] = "process list unavailable"
        self.assertEqual(self.running(), {})

    def test_running_marker_jobs_and_queue_without_a_pane(self):
        self.task("active", job="running")
        self.task("queued")
        self.task("done", job="running")                          # a finished task's job is not looked at
        self.task("active", job="done")
        self.job("running", cwd=os.path.join(self.repo, "sub"))
        with mock.patch.object(jobs, "pid_alive", lambda pid, expect=None, fresh=False: True):
            self.is_(jobs=2, queued=1)

    def test_running_marker_dead_runner_and_dead_starter_do_not_count(self):
        t = self.task("active", job="running")
        j = jobs.Job(config.jobs_dir() / t.data["jobs"][-1])
        j.p("runner.pid").write_text("99999999")
        self.task("active", job="starting")
        reused = self.task("active", job="running")               # its runner's pid is another process now
        jobs.Job(config.jobs_dir() / reused.data["jobs"][-1]).p("runner.pid").write_text(str(os.getpid()))
        self.wall[0] += 3600
        self.assertEqual(self.running(), {})

    def test_running_marker_working_req_only(self):
        reqs = [{"id": "REQ-1", "state": "working", "repo": self.repo},
                {"id": "REQ-2", "state": "waiting", "repo": self.repo}]
        (config.home() / "eureka").mkdir(parents=True, exist_ok=True)
        with mock.patch.object(eureka_store, "all_reqs", lambda **_: reqs):
            self.is_(reqs=1)

    def test_running_marker_stray_file_in_reqs(self):
        reqs = config.home() / "eureka" / "reqs"
        (reqs / "REQ-1").mkdir(parents=True)
        (reqs / "REQ-1" / "req.json").write_text(json.dumps({"id": "REQ-1", "state": "working", "repo": self.repo}))
        (reqs / ".DS_Store").write_bytes(b"x")
        self.task("queued")
        self.is_(queued=1, reqs=1)

    def test_running_marker_unreadable_reqs_keep_jobs_and_are_not_quiet(self):
        other = self.make_repo("other")
        d = self.open()
        self.hook(d, "stop")
        self.task("queued", repo=other)
        (config.home() / "eureka").mkdir(parents=True, exist_ok=True)
        with mock.patch.object(eureka_store, "all_reqs", side_effect=PermissionError("no")), mock.patch("sys.stderr"):
            for _ in range(3):
                self.assertEqual(self.running(other), {key_of(other): dict(ZERO, queued=1)})
                self.wall[0] += termidle.QUIET_FOR
            self.assertEqual(termidle.states(), {key_of(self.repo): None})

    def test_running_marker_open_question_is_no_turn(self):
        d = self.open()
        self.hook(d, "prompt")
        self.hook(d, "askq")
        self.assertEqual(self.running(), {})
        self.hook(d, "substart", {"agent_id": "a1"})              # a subagent beside the question: background, no turn
        self.is_(background=1)

    def test_running_marker_plan_is_no_work(self):
        self.task("queued", mode="plan")
        self.assertEqual(self.running(), {})

    def test_running_marker_liveness_once_with_an_idle_pane(self):
        d = self.open()
        self.hook(d, "stop")
        self.task("active", job="running")
        with mock.patch.object(jobs, "pid_alive", return_value=True) as asked:
            self.is_(jobs=1)
        self.assertEqual(asked.call_count, 1)

    def test_running_marker_renamed_and_deleted_repo(self):
        self.task("queued")
        self.step()
        new = self.repo + "-renamed"
        os.rename(self.repo, new)
        self.assertEqual(termidle.running([self.row(new)]), {key_of(new): dict(ZERO, queued=1)})
        shutil.rmtree(new)
        self.assertEqual(termidle.running([self.row(new), {"key": "x", "path": None}]), {})

    def test_running_marker_broken_task_spares_the_others(self):
        other = self.make_repo("other")
        self.task("active", repo=other).update(jobs=5)
        self.task("queued")
        with mock.patch("sys.stderr"):
            self.assertEqual(list(self.running(self.repo, other)), [key_of(self.repo)])

    def test_running_marker_no_extra_ps_and_in_both_answers(self):
        d = self.open()
        self.hook(d, "prompt")
        self.task("active", job="running")
        with mock.patch.object(jobs, "pid_alive", return_value=True) as asked:
            self.step()
        self.assertEqual(asked.call_count, 1)                     # once per look, whoever needs it
        with mock.patch.object(jobs, "pid_alive", side_effect=AssertionError("ps")), \
                mock.patch.object(termrestart, "_scan", side_effect=AssertionError("ps")):
            rows = [self.row()]
            _, doc = termpoll.markers_answer(rows)
        _, panes = termpoll.panes_answer(key_of(self.repo), lambda k: self.repo, rows)
        self.assertEqual(doc["running"], panes["running"])
        self.assertEqual(doc["running"][key_of(self.repo)]["turns"], 1)
        self.assertNotIn("T", str(doc["running"]))                 # counts only: no title


ROWS = """
  const rows = (t) => t.page().byClass("trepo").map((a) => [txt(a.byClass("tn")[0]),
    a.childNodes.filter((e) => /^t(wait|running|quiet)/.test(e.className || "")).map((e) => e.className + ": " + txt(e))]);
  const marks = (t) => t.ts.log.filter((l) => l.path === "/api/term/panes?markers=1").length;
"""


@unittest.skipIf(NODE is None, "node not installed")
class RunningRow(unittest.TestCase):
    def test_running_row_markers_order_and_signature(self):
        out = run_node(ROWS + """
          const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
          await t.openAll();
          t.ts.running = {ccbridge: {turns: 1, jobs: 2, queued: 0, reqs: 0}, mast: {jobs: 1, queued: 3, background: 2, reqs: 1}};
          t.ts.waiting = {mast: [{pane: 1, kind: "question", at: 7}]};
          t.ts.quiet = {labhand: {kind: "done", since: 5, open_tasks: 0}};
          await t.timers.fire();
          const first = rows(t), node = t.page().byClass("trepo")[0];
          await t.timers.fire();
          const same = t.page().byClass("trepo")[0] === node;
          t.ts.running = {ccbridge: {turns: 1, jobs: 3}};
          t.ts.waiting = {};
          await t.timers.fire();
          const changed = rows(t), redrawn = t.page().byClass("trepo")[0] !== node;
          t.ts.running = undefined;                                  // an older server: the markers stay
          await t.timers.fire();
          const kept = rows(t)[0];
          const bad = T.normalizeRunning({a: {jobs: "<b>", turns: -1}, "../x": {jobs: 1}, b: null, c: 3}).size;
          return {first, same, changed, redrawn, kept, bad, none: T.runningText(undefined)};
        """)
        self.assertEqual(out["first"], [
            ["ccbridge", ["trunning: running: pane working, 2 jobs"]],
            ["mast", ["twait: waiting for you: pane 1 question",
                      "trunning: running: 2 panes in background work, 1 job, 3 queued, 1 request"]],
            ["labhand", ["tquiet done: done, nothing left running"]]])
        self.assertTrue(out["same"])
        self.assertTrue(out["redrawn"])
        self.assertEqual(out["changed"][:2], [["ccbridge", ["trunning: running: pane working, 3 jobs"]], ["mast", []]])
        self.assertEqual(out["kept"], out["changed"][0])
        self.assertEqual((out["bad"], out["none"]), (0, ""))


    def test_running_row_redraws_when_only_running_changes(self):
        out = run_node(ROWS + """
          const t = await H.boot({shell: true, hash: "#/terminal/ccbridge"});
          await t.openAll();
          t.ts.running = {mast: {jobs: 1}};
          await t.timers.fire();
          const one = rows(t)[1][1];
          t.ts.running = {mast: {jobs: 2}};
          await t.timers.fire();
          return [one, rows(t)[1][1]];
        """)
        self.assertEqual(out, [["trunning: running: 1 job"], ["trunning: running: 2 jobs"]])

    def test_running_row_queued_only_reads_queued(self):
        out = run_node("""
          return [{queued: 3}, {queued: 1}, {queued: 3, jobs: 1}, {}].map((x) => T.runningText(x));
        """)
        self.assertEqual(out, ["queued: 3", "queued: 1", "running: 1 job, 3 queued", ""])


@unittest.skipIf(NODE is None, "node not installed")
class UnopenedPage(unittest.TestCase):
    def test_markers_unopened_shown_and_follow_the_poll(self):
        out = run_node(ROWS + """
          const t = await H.boot({hash: "#/terminal"});
          await t.settle();
          const first = marks(t), polls = () => t.timers.delays().filter((d) => d === 15000).length;
          const one = polls();
          t.ts.running = {mast: {jobs: 2}};
          t.ts.waiting = {ccbridge: [{pane: 1, kind: "question", at: 7}]};
          t.ts.quiet = {labhand: {kind: "done", since: 5, open_tasks: 0}};
          await t.timers.fire(); await t.settle();
          const shown = rows(t), two = polls();
          await t.go("#/");
          const n = marks(t);
          await t.timers.fire(); await t.settle();
          const away = marks(t) - n;
          await t.go("#/terminal"); await t.settle();
          const back = [marks(t) > n, polls()];
          await t.go("#/terminal/mast"); await t.openAll();
          const m = marks(t);
          await t.timers.fire(); await t.settle();
          return {first, one, shown, two, away, back, open: [marks(t) - m, polls()]};
        """)
        self.assertGreaterEqual(out["first"], 1)
        self.assertEqual((out["one"], out["two"], out["away"]), (1, 1, 0))
        self.assertEqual(out["shown"], [["ccbridge", ["twait: waiting for you: pane 1 question"]],
                                        ["mast", ["trunning: running: 2 jobs"]],
                                        ["labhand", ["tquiet done: done, nothing left running"]]])
        self.assertEqual(out["back"], [True, 1])
        self.assertEqual(out["open"], [0, 1])

    def test_markers_unopened_hidden_and_locked_ask_nothing(self):
        out = run_node(ROWS + """
          const t = await H.boot({hash: "#/terminal"});
          await t.settle();
          t.doc.hidden = true; t.doc.dispatch("visibilitychange");
          const n = marks(t);
          await t.timers.fire(); await t.settle();
          const hidden = marks(t) - n;
          t.doc.hidden = false; t.doc.dispatch("visibilitychange"); await t.settle();
          const shown = marks(t) > n;
          const l = await H.boot({hash: "#/terminal", locked: true});
          await l.settle();
          const a = marks(l);
          for (let i = 0; i < 3; i++) await l.timers.fire();
          return {hidden, shown, locked: marks(l) - a};
        """)
        self.assertEqual(out, {"hidden": 0, "shown": True, "locked": 0})


class UnopenedServer(ListingBase):
    def test_queued_only_markers_equals_one_selects_the_markers(self):
        ok = {"Cookie": self.cookie, "X-CCB-Token": self.token}
        for q in ("markers=0", "markers=yes", "markers="):
            st, _, body = self.req("/api/term/panes?" + q, headers=ok)
            self.assertEqual(st, 400, q)
            self.assertNotIn(b"running", body)

    def test_markers_unopened_endpoint_auth_and_size(self):
        path = "/api/term/panes?markers=1"
        st, _, body = self.req(path)
        self.assertEqual(st, 401)
        self.assertNotIn(b"running", body)
        ok = {"Cookie": self.cookie, "X-CCB-Token": self.token}
        self.assertEqual(self.req(path, headers=dict(ok, Origin="http://evil.example"))[0], 403)
        self.assertEqual(self.req(path, headers={"Cookie": self.cookie})[0], 403)
        st, _, body = self.req(path, headers=ok)
        self.assertEqual(st, 200)
        self.assertLess(len(body), 10_000)
        for k in (b'"waiting"', b'"quiet"', b'"running"', b'"repos_version"'):
            self.assertIn(k, body)


if __name__ == "__main__":
    unittest.main()

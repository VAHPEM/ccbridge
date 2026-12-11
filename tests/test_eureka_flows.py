# -*- coding: utf-8 -*-
"""The hermetic acceptance scenarios of docs/design/EUREKA.md "Tests plan" (Flow A, Flow B, duplicate REQ, A/A,
budget -> inconclusive) plus: one req_done read by two watch processes -> one implementation task (the second ack
refused, printing the first); a rejected REQ, once acked, releases its waiting task, which then runs; a goal locked
with exit build opens no discovery REQ. The real `eureka_analyze`, the real role gate (the caller's role patched at
`eureka_role._role`: Factory with the whole table, or the Eureka pane of the repo), the fake beacon; only
`orch_reqs._open_pane` is patched. Hermetic: scratch CCBRIDGE_HOME."""
import contextlib
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_eureka_store import BRIEF, BUILD  # noqa: E402
from test_eureka_tasks import RULE, EurekaBase  # noqa: E402
from test_eureka_watch import watch_lines  # noqa: E402

from ccbridge import eureka_role, eureka_store as store, orch_reqs, orchestrator, tasks  # noqa: E402


def runs_text(delta, n=3, n_tasks=4, arms=("base", "new")):
    """runs.jsonl: arm 2 is `delta` seconds faster on every run (0: an A/A comparison)."""
    out = []
    for t in range(n_tasks):
        for r in range(1, n + 1):
            b = 100 + t * 5 + r
            out.append({"arm": arms[0], "task": f"t{t}", "run": r, "metrics": {"wall_s": b, "fail_rate": 0.0}})
            out.append({"arm": arms[1], "task": f"t{t}", "run": r, "metrics": {"wall_s": b - delta, "fail_rate": 0.0}})
    return "".join(json.dumps(x) + "\n" for x in out)


class FlowBase(EurekaBase):
    def setUp(self):
        super().setUp()
        self.real = os.path.realpath(self.repo)
        self.role = ("factory", None, True)
        p = mock.patch.object(eureka_role, "_role", lambda: self.role)
        p.start()
        self.addCleanup(p.stop)

    @contextlib.contextmanager
    def as_eureka(self):
        self.role = ("eureka", self.real, False)
        with mock.patch.object(orchestrator, "eureka_caller", return_value=("eureka", self.real)):
            try:
                yield
            finally:
                self.role = ("factory", None, True)

    def lock_rule(self, rid, rule):
        with self.as_eureka():
            super().lock_rule(rid, rule)

    def refused(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual(code, 2, f"{argv} -> {code}\n{out}\n{err}")
        return err

    def req_task(self, rid):
        """An Eureka `--req` task run to its end on the fake beacon, then finished --no-commit."""
        with self.as_eureka():
            self.new("--req", rid)
            t = self.newest()
            self.wait_ended(t)
            self.refused("task", "finish", t.id)                     # never a commit
            self.ok("task", "finish", t.id, "--no-commit")
        self.assertEqual(t.status(), "done")
        return t

    def factory_task(self, *more):
        self.new(*more)
        return self.newest()


class Flows(FlowBase):
    def test_flow_a_discovery(self):
        self.ok("goal", "new", "--repo", self.repo, "--title", "Onboarding faster")
        self.ok("goal", "note", "G-1", "--q", "Who onboards?", "--a", "new hires, mostly")
        self.ok("goal", "note", "G-1", "--q", "What is slow?", "--a", "setting up the env")
        no_cov = BRIEF[:BRIEF.index("## Coverage")] + BRIEF[BRIEF.index("## Exit"):]
        self.ok("goal", "brief", "G-1", "--file", self.file("brief0.md", no_cov))
        self.assertIn("Coverage", self.refused("goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok",
                                               "--exit", "research"))
        self.ok("goal", "brief", "G-1", "--file", self.file("brief.md", BRIEF))
        self.ok("goal", "lock", "G-1", "--approved-by", "ve", "--words", "ok, go", "--exit", "research")
        self.assertEqual([ln for ln in watch_lines() if "goal_locked" in ln][0][:16], "G-1: goal_locked")
        out = self.ok("req", "new", "--repo", self.repo, "--title", "t", "--kind", "discovery", "--question", "What blocks a new hire?",
                      "--decision", "what to build first", "--goal", "G-1")
        rid = out.split()[0]
        self.assertEqual(self.panes, [self.real])                     # the pane hook
        with self.as_eureka():
            self.refused("req", "ack", rid, "--none", "--why", "Eureka may not ack")
            self.assertTrue(any(f"{rid}: req_new" in ln for ln in watch_lines()))
            self.ok("req", "take", rid)
        t = self.req_task(rid)
        self.assertEqual(store.read_req(rid)["tasks"], [t.id])
        self.refused("req", "result", rid, "--verdict", "adopt", "--file", self.file("r0.md", "spec"))   # Factory
        with self.as_eureka():
            self.ok("req", "result", rid, "--verdict", "adopt", "--file",
                    self.file("result.md", "# Product spec\nA one-command setup.\n"))
        done = [ln for ln in watch_lines() if "req_done" in ln]
        self.assertEqual(len(done), 1)
        self.assertIn(f"{rid}: req_done: completed verdict adopt", done[0])
        impl = self.factory_task()
        self.ok("req", "ack", rid, "--task", impl.id, "--why", "the spec becomes this task")
        err = self.refused("req", "ack", rid, "--none", "--why", "a second ack must be refused")
        self.assertIn(f"already acked", err)
        self.assertIn(f"task {impl.id}", err)
        self.assertEqual([ln for ln in watch_lines() if "req_done" in ln], [])

    def test_flow_b_experiment(self):
        t0 = self.anchor()
        out = self.ok("req", "new", "--repo", self.repo, "--title", "t", "--kind", "experiment", "--question", "Is new faster?",
                      "--decision", "switch the build to new?", "--from-task", t0, "--default", "keep current")
        rid = out.split()[0]
        _c, out, _e = self.new("--after", rid)
        waiting = self.newest()
        self.assertEqual(waiting.status(), "waiting_req")
        with self.as_eureka():
            self.ok("req", "rule", rid, "--file", self.file("rule.json", RULE))
        arms = [self.req_task(rid), self.req_task(rid)]
        self.assertEqual(store.read_req(rid)["tasks"], [a.id for a in arms])
        with self.as_eureka():
            out = self.ok("eureka", "analyze", rid, "--runs", self.file("runs.jsonl", runs_text(30)))
            self.assertIn("adopt", out)
            self.ok("req", "result", rid, "--verdict", "adopt", "--file", self.file("result.md", "new is faster"))
        self.assertEqual(waiting.status(), "waiting_req")
        out = self.tick_out()                       # terminal but not acked: the Factory decides first
        self.assertNotIn(f"released task {waiting.id}", out)
        self.assertEqual(waiting.status(), "waiting_req")
        self.assertEqual(waiting.jobs, [])
        done = [ln for ln in watch_lines() if "req_done" in ln]
        self.assertEqual(len(done), 1)
        self.assertIn("waiting tasks start after `req ack`", done[0])
        self.assertIn("verdict adopt", done[0])
        self.assertIn('default "keep current"', done[0])
        self.assertIn(f"waiting tasks start after `req ack`: {waiting.id}", done[0])
        self.ok("req", "ack", rid, "--task", waiting.id, "--why", "the waiting task implements new")
        self.assertEqual(waiting.status(), "queued")            # the ack released it; tick starts it
        out = self.tick_out()
        self.assertIn(f"started queued task {waiting.id}", out)
        self.assertEqual(len(waiting.jobs), 1)

    def test_duplicate_req(self):
        t0 = self.anchor()
        argv = ["req", "new", "--repo", self.repo, "--title", "t", "--kind", "experiment", "--decision", "d", "--from-task", t0,
                "--default", "keep"]
        rid = self.ok(*argv, "--question", "Is new  faster?").split()[0]
        out = self.ok(*argv, "--question", "is NEW faster? ")
        self.assertTrue(out.startswith(f"existing {rid}"), out)
        self.assertEqual(len(list((store.root() / "reqs").iterdir())), 1)
        self.assertEqual(set(self.panes), {self.real})                 # one pane (the hook is idempotent)
        self.ok("req", "cancel", rid, "--why", "asked the wrong way")
        rid2 = self.ok(*argv, "--question", "Is new faster?").split()[0]
        self.assertNotEqual(rid2, rid)

    def test_aa_never_adopts(self):
        rid = self.experiment()
        self.req_task(rid)
        with self.as_eureka():
            out = self.ok("eureka", "analyze", rid, "--runs", self.file("runs.jsonl", runs_text(0)))
            a = json.loads((store.req_dir(rid) / "analysis.json").read_text())
            self.assertTrue(a["aa"])
            self.assertIn(a["suggested_verdict"], ("inconclusive", "reject"))
            self.refused("req", "result", rid, "--verdict", "adopt", "--file", self.file("r.md", "adopt?"))
            self.ok("req", "result", rid, "--verdict", a["suggested_verdict"], "--file", self.file("r2.md", "A/A"))
        self.assertIsNotNone(out)

    def test_budget_to_inconclusive(self):
        rid = self.experiment(budget_sessions="1")
        _c, _o, _e = self.new("--after", rid)
        waiting = self.newest()
        with self.as_eureka():
            self.new("--req", rid)
            t = self.newest()
            self.wait_ended(t)
            self.assertIn("budget of", self.refused("task", "new", "--repo", self.repo, "--spec", self.spec,
                                                    "--checklist", self.ck, "--req", rid, "--no-window"))
            self.assertIn("exhausted", self.refused("task", "continue", t.id, "--no-window"))
            lines = watch_lines(rounds=3)
            self.ok("task", "finish", t.id, "--no-commit")
        self.assertEqual(len([ln for ln in lines if "req_budget_exhausted" in ln]), 1, lines)
        with self.as_eureka():
            out = self.ok("eureka", "analyze", rid, "--runs", self.file("runs.jsonl", runs_text(30, n=1, n_tasks=1)))
            self.assertIn("inconclusive", out)
            self.ok("req", "result", rid, "--verdict", "inconclusive", "--file", self.file("r.md", "out of budget"))
        out = self.tick_out()
        self.assertNotIn(f"released task {waiting.id}", out)
        done = [ln for ln in watch_lines() if "req_done" in ln]
        self.assertIn('default "keep current"', done[0])
        self.assertIn("--follow-up", done[0])
        self.ok("req", "ack", rid, "--none", "--why", "keep current, the waiting task goes on")
        self.assertEqual(waiting.status(), "queued")

    def test_two_watch_processes_one_implementation_task(self):
        rid = self.experiment()
        with self.as_eureka():
            self.ok("eureka", "analyze", rid, "--runs", self.file("runs.jsonl", runs_text(30)))
            self.ok("req", "result", rid, "--verdict", "adopt", "--file", self.file("r.md", "adopt"))
        seen = [watch_lines(), watch_lines()]                          # two check-ins, both before any ack
        self.assertTrue(all(any("req_done" in ln for ln in w) for w in seen))
        before = {t.id for t in tasks.all_tasks()}
        # check-in 1: one implementation task, acked
        impl = self.factory_task()
        self.ok("req", "ack", rid, "--task", impl.id, "--why", "implements the adopted change")
        # check-in 2 acts on the same req_done: its ack is refused and names the first, so it creates nothing
        err = self.refused("req", "ack", rid, "--task", impl.id, "--why", "second reader of the same event")
        self.assertIn(f"already acked", err)
        self.assertIn(impl.id, err)
        self.assertEqual({t.id for t in tasks.all_tasks()} - before, {impl.id})
        self.assertEqual(store.read_req(rid)["ack"]["task"], impl.id)
        self.assertEqual([ln for ln in watch_lines() if "req_done" in ln], [])

    def test_rejected_req_releases_waiting_task_which_runs(self):
        rid = self.experiment(rule=False)
        self.new("--after", rid)
        waiting = self.newest()
        with self.as_eureka():
            self.ok("req", "reject", rid, "--why", "not answerable with the harness we have")
        self.assertNotIn(f"released task {waiting.id}", self.tick_out())
        self.assertEqual(waiting.status(), "waiting_req")
        self.ok("req", "ack", rid, "--none", "--why", "the waiting task continues on the old approach")
        out = self.tick_out()
        self.assertIn(f"started queued task {waiting.id}", out)
        self.wait_ended(waiting)
        self.assertEqual(waiting.status(), "review")
        self.assertTrue((Path(waiting.data["workdir"]) / "work.txt").exists())

    def test_build_goal_opens_no_discovery_req(self):
        self.ok("goal", "new", "--repo", self.repo, "--title", "Ship the CLI")
        build = BUILD.replace("Fewer stalls.\n", "Setup SHALL take < 5 min.\n")
        self.ok("goal", "brief", "G-1", "--file", self.file("brief.md", build))
        self.ok("goal", "lock", "G-1", "--approved-by", "ve", "--words", "build it", "--exit", "build")
        err = self.refused("req", "new", "--repo", self.repo, "--title", "t", "--kind", "discovery", "--question", "what?",
                           "--decision", "d", "--goal", "G-1")
        self.assertIn("exit build", err)
        self.assertFalse((store.root() / "reqs").is_dir() and list((store.root() / "reqs").iterdir()))
        self.assertEqual(self.panes, [])
        g = [ln for ln in watch_lines() if "goal_locked" in ln]
        self.assertEqual(len(g), 1)
        self.assertIn("plan the Factory tasks directly", g[0])


if __name__ == "__main__":
    unittest.main()

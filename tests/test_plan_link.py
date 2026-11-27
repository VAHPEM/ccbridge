# -*- coding: utf-8 -*-
"""Plan <-> task links: `task new --plan`, `plan link PLAN P<n> TASK` / `--clear`, task.json `plan` / `links`,
refused inside a worker, logged in the plan's decisions.md, shown by `task show`; the board URL printed by
`task new`, `plan new` and `graph`; the run board's runs.json lists a plan's tasks under it."""
import json
import os
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase  # noqa: E402

from ccbridge import tasks, webapi  # noqa: E402


class PlanLinkBase(TaskBase):
    def setUp(self):
        super().setUp()
        self.board = f"http://127.0.0.1:{self.env['CCBRIDGE_GRAPH_PORT']}/#/r/"

    def link(self, kind, rid):
        return f"{self.board}{urllib.parse.quote(self.repo.name, safe='')}/{kind}/{rid}"

    def _made(self, before):
        new = [t for t in tasks.all_tasks() if t.id not in before]
        self.assertEqual(len(new), 1, [t.id for t in new])
        return new[0]

    def plan(self, title="My plan"):
        before = {t.id for t in tasks.all_tasks()}
        ck = self.tmp / f"plan-{title.replace(' ', '-')}.md"
        ck.write_text(f"# {title}\n- [ ] P1 first step\n- [ ] P2 second step\n")
        out = self.cc("plan", "new", "--title", title, "--checklist", str(ck), "--workdir", str(self.repo)).stdout
        return self._made(before), out

    def new_task(self, repo=None, extra_env=None, *more):
        before = {t.id for t in tasks.all_tasks()}
        out = self.cc("task", "new", "--repo", str(repo or self.repo), "--spec", str(self.spec),
                      "--checklist", str(self.ck), *more, extra_env=extra_env).stdout
        return self._made(before), out

    def data(self, tid):
        return json.loads((self.home / "tasks" / tid / "task.json").read_text())


class TestTaskNewPlan(PlanLinkBase):
    def test_plan_link_task_new_plan_stored_and_urls_printed(self):
        p, out = self.plan()
        self.assertIn(f"run board: {self.link('plan', p.id)}", out)
        t, out = self.new_task(None, None, "--plan", p.id)
        self.assertEqual(self.data(t.id)["plan"], p.id)
        self.assertIn(f"run board: {self.link('run', t.id)} (plan {p.id})", out)
        show = self.cc("task", "show", t.id).stdout
        self.assertIn(f"plan {p.id}", show)
        self.assertIn(f"run board: {self.link('run', t.id)}", show)
        g = self.cc("graph", p.id).stdout
        self.assertIn(f"run board: {self.link('plan', p.id)}", g)
        for text in (out, show, g, self.plan()[1]):        # P4: a plain link, no "open it with Claude in Chrome"
            self.assertNotIn("Chrome", text)
            self.assertNotRegex(text, r"(?m)^\s*board ")

    def test_plan_link_task_new_plan_must_be_a_plan(self):
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--plan", "no-such-plan", check=False)
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertEqual(tasks.all_tasks(), [])
        t, _ = self.new_task()
        p = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                    "--plan", t.id, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a plan", p.stderr)
        self.assertEqual(len(tasks.all_tasks()), 1)

    def test_plan_link_race_siblings_get_plan(self):
        p, _ = self.plan()
        out = self.cc("task", "new", "--repo", str(self.repo), "--spec", str(self.spec), "--checklist", str(self.ck),
                      "--race", "2", "--plan", p.id).stdout
        sibs = [t for t in tasks.all_tasks() if t.data.get("race")]
        self.assertEqual(len(sibs), 2)
        for t in sibs:
            self.assertEqual(t.data["plan"], p.id)
            self.assertIn(f"run board: {self.link('run', t.id)}", out)


class TestPlanLink(PlanLinkBase):
    def test_plan_link_sets_links_task_plan_and_decision(self):
        p, _ = self.plan()
        t, _ = self.new_task()
        out = self.cc("plan", "link", p.id, "P1", t.id, "--why", "worker for step 1").stdout
        self.assertIn(f"P1 -> {t.id}", out)
        self.assertEqual(self.data(p.id)["links"], {"P1": t.id})
        self.assertEqual(self.data(t.id)["plan"], p.id)
        dec = (self.home / "tasks" / p.id / "decisions.md").read_text()
        self.assertIn(f"plan link {p.id} P1", dec)
        self.assertIn("worker for step 1", dec)
        self.assertIn(f"P1 -> {t.id}", self.cc("task", "show", p.id).stdout)
        out = self.cc("plan", "link", p.id, "P1", "--clear").stdout
        self.assertIn("no longer linked", out)
        self.assertEqual(self.data(p.id)["links"], {})
        self.assertIn("cleared P1", (self.home / "tasks" / p.id / "decisions.md").read_text())
        self.assertEqual(self.cc("plan", "link", p.id, "P1", "--clear", check=False).returncode, 2)

    def test_plan_link_clear_and_repoint_release_the_task(self):
        """R3 F3: the task losing a step leaves the plan unless another step of it still links the task."""
        p, _ = self.plan("plan one")
        p2, _ = self.plan("plan two")
        t1, _ = self.new_task()
        t2, _ = self.new_task()
        self.cc("plan", "link", p.id, "P1", t1.id)
        self.cc("plan", "link", p.id, "P2", t1.id)
        self.cc("plan", "link", p.id, "P1", "--clear")          # P2 still links t1: kept
        self.assertEqual(self.data(t1.id)["plan"], p.id)
        out = self.cc("plan", "link", p.id, "P2", t2.id).stdout  # re-pointed: t1 has no step left
        self.assertIn(f"replaces {t1.id}; {t1.id} no longer in plan {p.id}", out)
        self.assertNotIn("plan", self.data(t1.id))
        self.assertEqual(self.data(t2.id)["plan"], p.id)
        out = self.cc("plan", "link", p.id, "P2", "--clear").stdout
        self.assertIn(f"{t2.id} no longer in plan {p.id}", out)
        self.assertNotIn("plan", self.data(t2.id))
        dec = (self.home / "tasks" / p.id / "decisions.md").read_text()
        self.assertIn(f"{t1.id} no longer in plan {p.id}", dec)
        self.assertIn(f"{t2.id} no longer in plan {p.id}", dec)
        self.cc("plan", "link", p2.id, "P1", t1.id)               # free to join another plan now
        self.assertEqual(self.data(t1.id)["plan"], p2.id)

    def test_plan_link_task_in_other_plan_refused(self):
        p1, _ = self.plan("plan one")
        p2, _ = self.plan("plan two")
        t, _ = self.new_task(None, None, "--plan", p1.id)
        before = (self.data(p2.id), self.data(t.id))
        r = self.cc("plan", "link", p2.id, "P1", t.id, check=False)
        self.assertEqual(r.returncode, 2)
        self.assertIn(f"already belongs to plan {p1.id}", r.stderr)
        self.assertEqual((self.data(p2.id), self.data(t.id)), before)
        self.cc("plan", "link", p1.id, "P2", t.id)          # its own plan: fine
        self.assertEqual(self.data(p1.id)["links"], {"P2": t.id})

    def test_plan_link_bad_arguments_exit_2(self):
        p, _ = self.plan()
        t, _ = self.new_task()
        for args in ((p.id, "X1", t.id), (p.id, "P0", t.id), (p.id, "P1"), (p.id, "P1", p.id), (t.id, "P1", t.id),
                     ("nope", "P1", t.id), (p.id, "P1", "nope"), (p.id, "P1", t.id, "--clear")):
            r = self.cc("plan", "link", *args, check=False)
            self.assertEqual(r.returncode, 2, (args, r.stderr))
        self.assertNotIn("links", self.data(p.id))
        self.assertNotIn("plan", self.data(t.id))

    def test_plan_link_refused_inside_a_worker(self):
        p, _ = self.plan()
        t, _ = self.new_task()
        for var in ("BEACON_RUN", "CLAUDECODE"):
            r = self.cc("plan", "link", p.id, "P1", t.id, check=False, extra_env={var: "1"})
            self.assertEqual(r.returncode, 2)
            self.assertIn("refused", r.stderr)
            r = self.cc("plan", "link", p.id, "P1", "--clear", check=False, extra_env={var: "1"})
            self.assertEqual(r.returncode, 2)
        self.assertNotIn("links", self.data(p.id))
        self.assertNotIn("plan", self.data(t.id))

    def test_plan_link_runs_json_lists_tasks_under_plan(self):
        p, _ = self.plan()
        a, _ = self.new_task(None, None, "--worktree", "yes")
        b, _ = self.new_task(None, None, "--plan", p.id, "--worktree", "yes")
        other, _ = self.new_task(None, None, "--worktree", "yes")
        self.cc("plan", "link", p.id, "P1", a.id)
        with mock.patch.dict(os.environ, {"CCBRIDGE_HOME": str(self.home)}):
            doc = webapi.runs_doc(self.env.get("CCBRIDGE_BEACON_RUNS") or str(self.tmp / "runs"))
        runs = {r["id"]: r for r in doc["runs"]}
        self.assertEqual(doc["schema"], "ccbridge.runs/2")
        self.assertEqual(runs[p.id]["links"], {"P1": a.id})
        self.assertEqual((runs[a.id]["plan"], runs[b.id]["plan"]), (p.id, p.id))
        self.assertEqual((runs[other.id]["plan"], runs[other.id]["inferred_plan"]), (None, p.id))


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""A plan with steps, and its tasks, for tests/test_plan_steps_*.py: the plan comes from `plan new`; most tasks are dossiers alone, finished by
`end` (what `finish_close` writes), and the tick is `plan_rule.sweep` in this process."""
import json
import os
from unittest import mock

from test_tasks import TaskBase, git

from ccbridge import config, orch_owner, plan_rule, plan_ties, tasks
from ccbridge.orch_base import ledger_op


class World(TaskBase):
    def setUp(self):
        super().setUp()
        env = {k: v for k, v in self.env.items() if k.startswith(("CCBRIDGE_", "FAKE_"))}
        self.patch(mock.patch.dict(os.environ, dict(env, FAKE_VERIFY="run")))
        self.patch(mock.patch.object(orch_owner, "orphaned", return_value=(False, "")))
        for mod in ("plan_rule", "plan_ties", "orch_base", "orch_plans", "orch_problems", "orch_finish"):
            self.patch(mock.patch(f"ccbridge.{mod}.refuse_inside_worker", create=True))
        self.spawned, self.n, self.real_spawn = [], 0, plan_rule._spawn
        self.patch(mock.patch.object(plan_rule, "_spawn", side_effect=lambda p: self.spawned.append(p.id)))

    def patch(self, p):
        p.start()
        self.addCleanup(p.stop)

    @property
    def cfg(self):
        return config.load()

    def plan(self, steps=2, title="My plan"):
        before = {t.id for t in tasks.all_tasks()}
        ck = self.tmp / "plan.md"
        ck.write_text(f"# {title}\n" + "".join(f"- [ ] P{i} step {i}\n" for i in range(1, steps + 1)))
        self.out = self.cc("plan", "new", "--title", title, "--checklist", str(ck), "--workdir", str(self.repo)).stdout
        return self.only_new_task(before)

    def check(self, p, step, cmd):
        """The step gets a `verify:`."""
        ledger_op(self.cfg, p, "set_verify", problem=step, verify=cmd)

    def task(self, p=None, *steps, **more):
        self.n += 1
        t = tasks.new_task(f"work {self.n}", **dict(dict(repo=str(self.repo), mode="beacon", workdir=str(self.repo), worktree=False,
                                                         base_branch="main"), **more))
        t.update(status="running")
        for s in steps:
            plan_ties.link_plan(p.id, s, t.id)
        return t

    def end(self, t, status="done", **more):
        head = git("rev-parse", "HEAD", cwd=self.repo).strip()
        t.update(status=status, **(dict({"commit": head, "merged": True}, **more) if status == "done" else more))
        return t

    def sweep(self, own=False):
        if own:                 # the process for checks
            return [x for t in tasks.all_tasks() if t.data.get("mode") == "plan" for x in plan_rule._plan(self.cfg, t, own=True)]
        return plan_rule.sweep(self.cfg)

    def problems(self, p):
        return {r["id"]: r for r in plan_ties.rows(self.cfg, p)}

    def status(self, p, step):
        got = self.problems(p)[step]["status"]
        with open(os.path.join(p.data["beacon_run"], "graph.json")) as fh:
            shown = {n["id"]: n["status"] for n in json.load(fh)["nodes"]}
        self.assertEqual(shown[step], got, "the board's graph lags")
        return got

    def evidence(self, p):
        return self.ledger(p).get("evidence") or []

    def decisions(self, p):
        return p.read("decisions.md") or ""

    def signals(self, p):
        return [i for i in plan_rule.items(tasks.all_tasks()) if i["id"] == p.id]

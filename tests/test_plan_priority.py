# -*- coding: utf-8 -*-
"""`plan priority PLAN high|normal|low --ve-words "..."`: refused without Ve's words; recorded in the plan's
task.json, its decisions.md (actor orchestrator) and the Log; a task takes its plan's priority when scheduled (no
plan: normal), a review task its implementer's; `board` shows `prio high|low` on rows that are not normal."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_plan_link import PlanLinkBase  # noqa: E402

from ccbridge import resources, tasks  # noqa: E402

WORDS = "Ve: the arbiter plan goes first this week"


class PlanPriorityTest(PlanLinkBase):
    def prio(self, plan, level, *more, check=True):
        return self.cc("plan", "priority", plan.id, level, *more, check=check)

    def test_plan_priority_refused_without_ve_words(self):
        plan, _ = self.plan()
        before = plan.data
        for more in ((), ("--ve-words", "too short"[:7]), ("--ve-words", "   ")):
            p = self.prio(plan, "high", *more, check=False)
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertIn("--ve-words", p.stderr)
        self.assertEqual(tasks.resolve(plan.id).data.get("priority"), None)
        self.assertEqual(tasks.resolve(plan.id).data, before)
        self.assertNotIn("plan priority", plan.read("decisions.md"))
        p = self.prio(plan, "urgent", "--ve-words", WORDS, check=False)
        self.assertEqual(p.returncode, 2)

    def test_plan_priority_recorded_in_dossier_decisions_and_log(self):
        plan, _ = self.plan()
        p = self.prio(plan, "high", "--ve-words", WORDS)
        self.assertIn("priority high (was normal)", p.stdout)
        d = tasks.resolve(plan.id).data
        self.assertEqual((d["priority"], d["priority_ve_words"]), ("high", WORDS))
        self.assertTrue(d["priority_set"])
        dec = plan.read("decisions.md")
        self.assertIn(f"plan priority {plan.id}", dec)
        self.assertIn("actor: orchestrator", dec)
        self.assertIn("priority normal -> high", dec)
        self.assertIn(WORDS, dec)
        logged = "".join(f.read_text() for f in (self.home / "logs").rglob("*") if f.is_file())
        self.assertIn(f"plan {plan.id}: priority normal -> high", logged)
        self.prio(plan, "low", "--ve-words", WORDS)
        self.assertEqual(tasks.resolve(plan.id).data["priority"], "low")
        self.assertIn("priority high -> low", plan.read("decisions.md"))

    def test_plan_priority_refused_for_a_task(self):
        t, _ = self.new_task()
        p = self.cc("plan", "priority", t.id, "high", "--ve-words", WORDS, check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIsNone(tasks.resolve(t.id).data.get("priority"))

    def test_task_and_review_take_the_plans_priority_at_scheduling_time(self):
        plan, _ = self.plan()
        t, _ = self.new_task(None, None, "--plan", plan.id)
        lone, _ = self.new_task(self.tmp / "project")
        self.assertEqual(resources.task_priority(tasks.resolve(t.id).data), "normal")
        self.prio(plan, "high", "--ve-words", WORDS)
        # read when scheduled: the task itself stores nothing
        self.assertNotIn("priority", tasks.resolve(t.id).data)
        self.assertEqual(resources.task_priority(tasks.resolve(t.id).data), "high")
        self.assertEqual(resources.task_priority(tasks.resolve(lone.id).data), "normal")
        review = {"review_of": t.id, "title": "review"}
        self.assertEqual(resources.task_priority(review), "high")
        self.assertEqual(resources.task_priority({"review_of": lone.id}), "normal")
        self.assertEqual(resources.task_priority({"review_of": "../../etc"}), "normal")
        self.assertEqual(resources.task_priority({"plan": "t-gone"}), "normal")
        self.prio(plan, "low", "--ve-words", WORDS)
        self.assertEqual(resources.task_priority(tasks.resolve(t.id).data), "low")
        self.assertEqual(resources.task_priority(review), "low")

    def test_board_shows_prio_only_when_not_normal(self):
        plan, _ = self.plan()
        t, _ = self.new_task(None, None, "--plan", plan.id)
        out = self.cc("board").stdout
        self.assertNotIn("prio ", out)
        self.prio(plan, "low", "--ve-words", WORDS)
        rows = [ln for ln in self.cc("board").stdout.splitlines() if t.id in ln or plan.id in ln]
        self.assertTrue(any(t.id in ln and "prio low" in ln for ln in rows), rows)
        self.assertTrue(any(plan.id in ln and "prio low" in ln for ln in rows), rows)
        self.prio(plan, "high", "--ve-words", WORDS)
        self.assertIn("prio high", self.cc("board").stdout)
        self.assertEqual(json.loads(json.dumps(tasks.resolve(plan.id).data))["priority"], "high")


if __name__ == "__main__":
    unittest.main()

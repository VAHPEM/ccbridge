# -*- coding: utf-8 -*-
"""The tests of a plan's steps once more with config `store` on (docs/design/STORE.md 5)."""
import os
from unittest import mock

import store_both
import test_plan_steps_rule
import test_plan_steps_ties

from ccbridge import config


class TestPlanStepsStoreClose(store_both.StoreOn, test_plan_steps_rule.TestPlanStepsClose):
    def test_plan_step_closes_with_the_store_on(self):
        """The rule's record, the links and the status are the store's; no task.json is on the disk."""
        p = self.plan()
        t = self.end(self.task(p, "P1"))
        self.assertIn("P1 closed", "\n".join(self.sweep()))
        self.assertEqual(self.status(p, "P1"), "done")
        self.assertEqual((p.data["step_rule"]["P1"]["state"], p.data["links"]), ("closed", {"P1": t.id}))
        self.assertFalse((config.tasks_dir() / p.id / "task.json").exists())


class TestPlanStepsStoreNotTooMuch(store_both.StoreOn, test_plan_steps_rule.TestPlanStepsNotTooMuch):
    def setUp(self):
        """The rule's process for a check inherits this process's environment (`plan_rule._spawn`), not `self.env`."""
        super().setUp()
        self.patch(mock.patch.dict(os.environ, store_both.client_env()))


class TestPlanStepsStoreWithoutTask(store_both.StoreOn, test_plan_steps_rule.TestPlanStepsWithoutTask):
    pass


class TestPlanStepsStoreHandOut(store_both.StoreOn, test_plan_steps_ties.TestPlanStepsHandOut):
    pass


class TestPlanStepsStoreSeveral(store_both.StoreOn, test_plan_steps_ties.TestPlanStepsSeveral):
    pass


class TestPlanStepsStoreDone(store_both.StoreOn, test_plan_steps_ties.TestPlanStepsDone):
    pass

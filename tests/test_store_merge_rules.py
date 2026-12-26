# -*- coding: utf-8 -*-
"""Merge by rule with config `store` "on" (docs/design/STORE.md 5, step 6b): the tests of the file code once more, where they touch the queue."""
from unittest import mock

import test_merge_rule
import test_merge_rule_queue
import test_next_back
import test_next_merge
import test_next_shadow
import test_next_step
from store_both import QueueOn
from timing_gate import sitecustomize

# in the detached check: the client is found, the box stays off (`timing_gate.sitecustomize._store_on`)
SITE = f"import os, sys\nsys.path.append(os.environ[{sitecustomize.STORE_ENV!r}])\n" + test_next_merge.SITE + (
    "from ccbridge import box\nbox.on = lambda cfg=None: False\n")


class TestGateOn(QueueOn, test_merge_rule_queue.TestGate): pass
class TestByHandOn(QueueOn, test_merge_rule_queue.TestByHand): pass
class TestWhoseRedOn(QueueOn, test_merge_rule_queue.TestWhoseRed): pass
class TestWorkOn(QueueOn, test_merge_rule.TestWork):
    test_merge_rule_error_is_no = None              # it empties a file that is a row here


class TestRunAgainOn(QueueOn, test_merge_rule.TestRunAgain): pass
class TestIntoTheQueueOn(QueueOn, test_next_merge.TestIntoTheQueue):
    def real(self, t, cmd):
        with mock.patch.object(test_next_merge, "SITE", SITE):
            return super().real(t, cmd)


class TestMarksOn(QueueOn, test_next_merge.TestMarks): pass
class TestSaidOn(QueueOn, test_next_merge.TestSaid): pass
class TestWhoseAndWhichRepositoryOn(QueueOn, test_next_merge.TestWhoseAndWhichRepository): pass
class TestShadowOn(QueueOn, test_next_shadow.TestShadow): pass
class TestAsTodayOn(QueueOn, test_next_shadow.TestAsToday): pass
class TestNoMergeOn(QueueOn, test_next_step.TestNoMerge): pass
class TestOwnChangeOn(QueueOn, test_next_step.TestOwnChange): pass
class TestLimitsOn(QueueOn, test_next_step.TestLimits): pass
class TestSeenOn(QueueOn, test_next_step.TestSeen): pass
class TestBackOn(QueueOn, test_next_back.TestBack): pass
class TestProcessOn(QueueOn, test_next_back.TestProcess):
    def setUp(self):
        p = mock.patch.object(test_next_back, "SITE", SITE)
        p.start()
        self.addCleanup(p.stop)
        super().setUp()


class TestStaysOn(QueueOn, test_next_back.TestStays): pass
class TestWhoseBackOn(QueueOn, test_next_back.TestWhoseAndWhichRepository): pass

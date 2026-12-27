# -*- coding: utf-8 -*-
"""The merge queue's tests of the file code once more with config `store` "on" (docs/design/STORE.md 5, step 6b): its rows in place of its files.
What only the store has: test_store_merge_rows.py, _once.py, _away.py, _read.py; merge by rule: test_store_merge_rules.py.
The rest of these, in a file of its own so that both run side by side: test_store_merge_rows_culprit.py."""
import test_arbiter_mergeq
import test_merge_queue
import test_mergeq_fresh_runner
from store_both import QueueOn


class TestEnqueueAndPassOn(QueueOn, test_merge_queue.TestMQEnqueueAndPass): pass
class TestFailuresOn(QueueOn, test_merge_queue.TestMQFailures): pass
class TestAccuracyOn(QueueOn, test_merge_queue.TestMQAccuracy): pass
class TestReviewFixesOn(QueueOn, test_merge_queue.TestMQReviewFixes): pass
class TestRound2On(QueueOn, test_merge_queue.TestMQRound2): pass
class TestRunnerAndEventsOn(QueueOn, test_merge_queue.TestMQRunnerAndEvents): pass
class TestReenqueueOn(QueueOn, test_merge_queue.MQReenqueue): pass
class TestArbiterOn(QueueOn, test_arbiter_mergeq.TestArbiterMergeQueue): pass
class TestFreshRunnerOn(QueueOn, test_mergeq_fresh_runner.TestMergeqFreshRunner): pass

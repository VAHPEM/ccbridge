# -*- coding: utf-8 -*-
"""The merge queue's tests of the file code once more with config `store` "on" (docs/design/STORE.md 5, step 6b): its rows in place of its files.
What only the store has: test_store_merge_rows.py, _once.py, _away.py, _read.py; merge by rule: test_store_merge_rules.py."""
import test_arbiter_mergeq
import test_merge_queue
import test_mergeq_fresh_runner
import test_mergeq_restore_yield
import test_mergeq_short_culprit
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
class TestShortlistOn(QueueOn, test_mergeq_short_culprit.TestShortlist): pass
class TestCulpritOn(QueueOn, test_mergeq_short_culprit.TestCulprit): pass
class TestDequeueOn(QueueOn, test_mergeq_short_culprit.TestDequeue):
    # the batch begins in the thread of the dequeue, whose refusal would undo it: test_store_merge_rows.py has it with two threads
    test_mergeq_dequeue_refused_when_the_batch_begins_between_look_and_lock = None


class TestRestoreYieldOn(QueueOn, test_mergeq_restore_yield.TestRestoreYield): pass
class TestStoppedOn(QueueOn, test_mergeq_restore_yield.TestStoppedRefusesRestoreWait): pass

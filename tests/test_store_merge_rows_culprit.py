# -*- coding: utf-8 -*-
"""The merge queue's tests of the file code with config `store` "on", the rest: test_store_merge_rows_flows.py says how."""
import test_mergeq_restore_yield
import test_mergeq_short_culprit
from store_both import QueueOn


class TestShortlistOn(QueueOn, test_mergeq_short_culprit.TestShortlist): pass
class TestCulpritOn(QueueOn, test_mergeq_short_culprit.TestCulprit): pass
class TestDequeueOn(QueueOn, test_mergeq_short_culprit.TestDequeue):
    # the batch begins in the thread of the dequeue, whose refusal would undo it: test_store_merge_rows.py has it with two threads
    test_mergeq_dequeue_refused_when_the_batch_begins_between_look_and_lock = None


class TestRestoreYieldOn(QueueOn, test_mergeq_restore_yield.TestRestoreYield): pass
class TestStoppedOn(QueueOn, test_mergeq_restore_yield.TestStoppedRefusesRestoreWait): pass

# -*- coding: utf-8 -*-
"""Merge by rule with config `store` "on" (docs/design/STORE.md 5, step 6b): the tests of the file code once more, where they touch the queue.
The rest, in files of their own so that they run side by side: test_store_merge_rules_next.py, test_store_merge_rules_back.py,
test_store_merge_rules_restart.py."""
import test_merge_rule
import test_merge_rule_queue
import test_next_shadow
import test_next_step
from store_both import QueueOn


class TestGateOn(QueueOn, test_merge_rule_queue.TestGate): pass
class TestByHandOn(QueueOn, test_merge_rule_queue.TestByHand): pass
class TestWhoseRedOn(QueueOn, test_merge_rule_queue.TestWhoseRed): pass
class TestWorkOn(QueueOn, test_merge_rule.TestWork):
    test_merge_rule_error_is_no = None              # it empties a file that is a row here


class TestRunAgainOn(QueueOn, test_merge_rule.TestRunAgain): pass
class TestShadowOn(QueueOn, test_next_shadow.TestShadow): pass
class TestAsTodayOn(QueueOn, test_next_shadow.TestAsToday): pass
class TestNoMergeOn(QueueOn, test_next_step.TestNoMerge): pass
class TestOwnChangeOn(QueueOn, test_next_step.TestOwnChange): pass
class TestLimitsOn(QueueOn, test_next_step.TestLimits): pass
class TestSeenOn(QueueOn, test_next_step.TestSeen): pass

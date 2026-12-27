# -*- coding: utf-8 -*-
"""A clean review merges (test_next_merge.py) with config `store` "on": test_store_merge_rules.py says how."""
from unittest import mock

import test_next_merge
from store_both import QueueOn
from store_merge_site import SITE


class TestIntoTheQueueOn(QueueOn, test_next_merge.TestIntoTheQueue):
    def real(self, t, cmd):
        with mock.patch.object(test_next_merge, "SITE", SITE):
            return super().real(t, cmd)


class TestMarksOn(QueueOn, test_next_merge.TestMarks): pass
class TestSaidOn(QueueOn, test_next_merge.TestSaid): pass
class TestWhoseAndWhichRepositoryOn(QueueOn, test_next_merge.TestWhoseAndWhichRepository): pass

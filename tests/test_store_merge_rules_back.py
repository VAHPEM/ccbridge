# -*- coding: utf-8 -*-
"""The queue sends a task back (test_next_back.py) with config `store` "on": test_store_merge_rules.py says how."""
from unittest import mock

import test_next_back
from store_both import QueueOn
from store_merge_site import SITE


class TestBackOn(QueueOn, test_next_back.TestBack): pass
class TestProcessOn(QueueOn, test_next_back.TestProcess):
    def setUp(self):
        p = mock.patch.object(test_next_back, "SITE", SITE)
        p.start()
        self.addCleanup(p.stop)
        super().setUp()


class TestStaysOn(QueueOn, test_next_back.TestStays): pass
class TestWhoseBackOn(QueueOn, test_next_back.TestWhoseAndWhichRepository): pass

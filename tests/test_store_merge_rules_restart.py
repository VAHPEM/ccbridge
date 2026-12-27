# -*- coding: utf-8 -*-
"""The queue sends a task back once, wherever its process dies (test_next_back.py), with config `store` "on": test_store_merge_rules.py says how."""
import test_next_back
from store_both import QueueOn


class TestBackRestartOn(QueueOn, test_next_back.TestBackRestart): pass

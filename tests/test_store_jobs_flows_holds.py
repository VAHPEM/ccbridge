# -*- coding: utf-8 -*-
"""Config `store` on: the file code's own tests of holds once more, with the jobs in their table (the rest: test_store_jobs_flows.py). Slow."""
import store_both
import test_resources


class TestStoreJobsFlowsHolds(store_both.StoreOn, test_resources.TestResourceLock):
    pass


class TestStoreJobsFlowsFifo(store_both.StoreOn, test_resources.TestResourceFifo):
    pass


class TestStoreJobsFlowsRace(store_both.StoreOn, test_resources.TestResourceRace):
    pass

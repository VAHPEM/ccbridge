# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 5, step 6a): the file code's own tests of beacon jobs, tasks, slots, holds and stops once more, with the
jobs in their table. Slow; the parts of the step by themselves: test_store_jobs_rows.py and its neighbours."""
import store_both
import test_ccbridge
import test_resources
import test_tasks


class TestStoreJobsFlowsBeacon(store_both.StoreOn, test_ccbridge.TestBeacon):
    pass


class TestStoreJobsFlowsTask(store_both.StoreOn, test_tasks.TestTaskFlow):
    pass


class TestStoreJobsFlowsSlots(store_both.StoreOn, test_tasks.TestParallel):
    pass


class TestStoreJobsFlowsLifecycle(store_both.StoreOn, test_tasks.TestLifecycleFixes):
    pass


class TestStoreJobsFlowsHolds(store_both.StoreOn, test_resources.TestResourceLock):
    pass


class TestStoreJobsFlowsFifo(store_both.StoreOn, test_resources.TestResourceFifo):
    pass


class TestStoreJobsFlowsRace(store_both.StoreOn, test_resources.TestResourceRace):
    pass

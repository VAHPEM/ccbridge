# -*- coding: utf-8 -*-
"""The Eureka tests of the file code once more with config `store` "on" (docs/design/STORE.md 5, step 7a): flows A and B, `req cancel`, the
tasks of a REQ, `after`, budget, `watch` and `tick`. What only the store has: test_store_eureka.py; background runs: test_store_eureka_bg.py."""
import test_eureka_cancel
import test_eureka_flows
import test_eureka_tasks
import test_eureka_watch
from store_both import StoreOn


class TestFlowsOn(StoreOn, test_eureka_flows.Flows): pass
class TestCancelOn(StoreOn, test_eureka_cancel.CancelTests): pass
class TestCancelTickOn(StoreOn, test_eureka_cancel.TickTests): pass
class TestAfterOn(StoreOn, test_eureka_tasks.AfterTests): pass
class TestReqTaskOn(StoreOn, test_eureka_tasks.ReqTaskTests): pass
class TestBaseOn(StoreOn, test_eureka_tasks.BaseTests): pass
class TestBudgetOn(StoreOn, test_eureka_tasks.BudgetCounting): pass
class TestRefusalOn(StoreOn, test_eureka_tasks.RefusalChangesNothing): pass
class TestUntakenTaskOn(StoreOn, test_eureka_tasks.Untaken): pass
class TestWorktreeOn(StoreOn, test_eureka_tasks.EurekaPaneForcesWorktree): pass
class TestFactoryEventsOn(StoreOn, test_eureka_watch.FactoryEvents): pass
class TestEurekaEventsOn(StoreOn, test_eureka_watch.EurekaEvents): pass
class TestUntakenBusyOn(StoreOn, test_eureka_watch.UntakenBusy): pass
class TestWiringOn(StoreOn, test_eureka_watch.EurekaPaneWaitsForWiring): pass
class TestReqTaskTickOn(StoreOn, test_eureka_watch.ReqTaskTick): pass
class TestTickOn(StoreOn, test_eureka_watch.TickTests): pass
class TestFilteredOn(StoreOn, test_eureka_watch.FilteredWatch): pass
class TestUntakenOn(StoreOn, test_eureka_watch.Untaken): pass
class TestTickSignalsOn(StoreOn, test_eureka_watch.TickReqSignals): pass

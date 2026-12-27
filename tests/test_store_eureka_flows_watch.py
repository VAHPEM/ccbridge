# -*- coding: utf-8 -*-
"""The Eureka tests of `watch` and `tick` once more with config `store` "on"; the other flows: test_store_eureka_flows.py."""
import test_eureka_watch
from store_both import StoreOn


class TestFactoryEventsOn(StoreOn, test_eureka_watch.FactoryEvents): pass
class TestEurekaEventsOn(StoreOn, test_eureka_watch.EurekaEvents): pass
class TestUntakenBusyOn(StoreOn, test_eureka_watch.UntakenBusy): pass
class TestWiringOn(StoreOn, test_eureka_watch.EurekaPaneWaitsForWiring): pass
class TestReqTaskTickOn(StoreOn, test_eureka_watch.ReqTaskTick): pass
class TestTickOn(StoreOn, test_eureka_watch.TickTests): pass
class TestFilteredOn(StoreOn, test_eureka_watch.FilteredWatch): pass
class TestUntakenOn(StoreOn, test_eureka_watch.Untaken): pass
class TestTickSignalsOn(StoreOn, test_eureka_watch.TickReqSignals): pass

# -*- coding: utf-8 -*-
"""The board's own tests with their files moved into the tables (`store_files.FilesAsRows`; docs/design/STORE.md row 4)."""
import test_boardfacts
import test_mapfacts
import test_webapi
import test_webeureka
from store_files import FilesAsRows


class FactsOn(FilesAsRows, test_boardfacts.Facts):
    pass


class BoardFactsOn(FilesAsRows, test_boardfacts.BoardFacts):
    pass


class RunsOn(FilesAsRows, test_webapi.TestRuns):
    pass


class RunGraphOn(FilesAsRows, test_webapi.TestRunGraph):
    pass


class WebOn(FilesAsRows, test_webapi.TestWeb):
    pass


class EurekaDocOn(FilesAsRows, test_webeureka.TestDoc):
    pass


class EurekaUsageOn(FilesAsRows, test_webeureka.TestUsageCounting):
    pass


class EurekaIdeasOn(FilesAsRows, test_webeureka.TestIdeas):
    pass


class EurekaHttpOn(FilesAsRows, test_webeureka.TestHttp):
    pass


class EurekaSleepOn(FilesAsRows, test_webeureka.TestSleepAsleepLabel):
    pass


class MapCountsOn(FilesAsRows, test_mapfacts.Counts):
    def counts(self, *a, **kw):
        doc, links, roles = super().counts(*a, **kw)
        assert roles["postgresql"]["used"], "the store is on: the Map shows it"
        return doc, links, dict(roles, postgresql=dict(roles["postgresql"], used=False))


class MapModelsOn(FilesAsRows, test_mapfacts.BuilderModels):
    pass


class MapApiOn(FilesAsRows, test_mapfacts.Api):
    pass

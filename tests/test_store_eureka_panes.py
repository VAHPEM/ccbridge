# -*- coding: utf-8 -*-
"""Eureka's commands, panes, rounds of the scheduler, sleep and owners with config `store` "on" (docs/design/STORE.md 5, step 7a): the tests of
the file code once more. Two fixtures `env` there (commands; panes), so two modules: the commands' are in test_store_eureka_commands.py."""
import pytest

import store_both
from test_eureka_sched import *  # noqa: F401,F403 - its tests
from test_eureka_sched import env as files_env  # noqa: F401 - the fixture
from test_eureka_sleep import *  # noqa: F401,F403 - its tests
from test_eureka_sleep import e  # noqa: F401 - the fixture


@pytest.fixture
def env(files_env):  # noqa: F811
    with store_both.setting("store", files_env.home):
        yield files_env
        assert store_both.eureka_files(files_env.home) == []

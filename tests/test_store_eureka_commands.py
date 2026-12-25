# -*- coding: utf-8 -*-
"""`ccbridge goal`, `req`, `idea`, `eureka analyze`, the role gate, owners and titles with config `store` "on" (docs/design/STORE.md 5, step 7a): the
tests of the file code once more."""
import pytest

import store_both
from test_eureka_cli import *  # noqa: F401,F403 - its tests
from test_eureka_cli import env as files_env  # noqa: F401 - the fixture
from test_eureka_owner import *  # noqa: F401,F403
from test_eureka_owner import home  # noqa: F401
from test_eureka_roles import *  # noqa: F401,F403
from test_eureka_roles import owners, world  # noqa: F401


@pytest.fixture
def env(files_env, tmp_path):  # noqa: F811
    with store_both.setting("store", tmp_path / "home"):
        yield files_env
        assert store_both.eureka_files(tmp_path / "home") == []


del test_webeureka_row_has_owner  # noqa: F821 - the board's page reads the tables in step 4

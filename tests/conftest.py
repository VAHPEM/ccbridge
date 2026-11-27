# -*- coding: utf-8 -*-
"""Loaded by pytest before any test module: the suite is hermetic against the variables ccbridge and beacon set for
their children (a verify through the ledger helper, a worker session): `hermetic_env.scrub` removes them from this
process's environment (and every beacon_home from PYTHONPATH / sys.path), so no test and no child a test starts from
`os.environ` sees them. Each test sets what it needs itself (scratch CCBRIDGE_HOME, fake beacon, ...)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermetic_env  # noqa: E402

hermetic_env.scrub(os.environ, sys.path)
from no_real_terminal import _no_real_terminal  # noqa: E402,F401  (osascript / open shims first on PATH; per-test guard)
hermetic_env.AT_START = dict(os.environ), list(sys.path)   # what the tests start from (tests then set their own)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_host_bridges(monkeypatch):
    """The Mac's bridge interfaces (`mast_protect.bridge_nets`) are the host's, not the test's: none by default
    (a test that wants some passes ifconfig text or patches `_ifconfig` itself)."""
    from ccbridge import mast_protect
    monkeypatch.setattr(mast_protect, "_ifconfig", lambda: "")

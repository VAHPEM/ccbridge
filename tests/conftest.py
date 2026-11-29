# -*- coding: utf-8 -*-
"""Loaded by pytest before any test module: the suite is hermetic against the variables ccbridge and beacon set for
their children (a verify through the ledger helper, a worker session): `hermetic_env.scrub` removes them from this
process's environment (and every beacon_home from PYTHONPATH / sys.path), so no test and no child a test starts from
`os.environ` sees them. Each test sets what it needs itself (scratch CCBRIDGE_HOME, fake beacon, ...)."""
import atexit
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hermetic_env  # noqa: E402
import term_guard  # noqa: E402

_INHERITED_HOME = os.environ.get("CCBRIDGE_HOME")
hermetic_env.scrub(os.environ, sys.path)
# never the real ~/.claude: Claude Code's config dir is a temporary one (a test that needs its own sets it)
os.environ["CLAUDE_CONFIG_DIR"] = tempfile.mkdtemp(prefix=hermetic_env.CLAUDE_PREFIX)
atexit.register(shutil.rmtree, os.environ["CLAUDE_CONFIG_DIR"], True)
from no_real_terminal import _no_real_terminal  # noqa: E402,F401  (osascript / open shims first on PATH; per-test guard)
hermetic_env.AT_START = dict(os.environ), list(sys.path)   # what the tests start from (tests then set their own)
term_guard.install(os.environ, _INHERITED_HOME)   # L1: termsess refuses the real ccbridge home(s), children too
_REAL_TERM = term_guard.real_entries()

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_host_bridges(monkeypatch):
    """The Mac's bridge interfaces (`mast_protect.bridge_nets`) are the host's, not the test's: none by default
    (a test that wants some passes ifconfig text or patches `_ifconfig` itself)."""
    from ccbridge import mast_protect
    monkeypatch.setattr(mast_protect, "_ifconfig", lambda: "")


@pytest.fixture(autouse=True)
def _term_real_home_guard():
    """L1: no test leaves a pane host running (each host a test started is stopped, and the test fails), and no test
    adds anything to the real `~/.ccbridge/term/` (the test fails loudly)."""
    from ccbridge import termsess
    with term_guard.Recorder(termsess) as rec:
        yield
    left = rec.leftovers()
    new = term_guard.real_entries() - _REAL_TERM
    if left or new:
        pytest.fail(f"Terminal guard (L1): pane hosts left running {left}; new entries in the real "
                    f"~/.ccbridge/term {sorted(new)}", pytrace=False)

# -*- coding: utf-8 -*-
"""The marker for a test that starts a REQ background run for real, in this system's own sandbox:

    @run_sandbox                       # macOS: sandbox-exec, never skipped; Linux: bubblewrap
    def test_...

On Linux it is skipped only where bubblewrap cannot run (none installed, user namespaces refused, a container), with what
`reqbg_bwrap.probe` said as the reason. A test of the macOS profile itself keeps `mac_only("sandbox-exec")`;
`linux_sandbox` is for one of the bubblewrap limits."""
import sys

import pytest

import tmp_owner


def _why():
    if not sys.platform.startswith("linux"):
        return None
    from ccbridge import reqbg_bwrap
    with tmp_owner.TemporaryDirectory(prefix="ccb-probe-") as home:
        return reqbg_bwrap.probe(home)


WHY = _why()
run_sandbox = pytest.mark.skipif(WHY is not None, reason=f"bubblewrap cannot run here: {WHY}")
linux_sandbox = pytest.mark.skipif(not sys.platform.startswith("linux") or WHY is not None,
                                   reason=f"bubblewrap cannot run here: {WHY or 'not Linux'}")

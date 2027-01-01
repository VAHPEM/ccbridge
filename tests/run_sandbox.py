# -*- coding: utf-8 -*-
"""The marker for a test that starts a REQ background run for real, in this system's own sandbox:

    @run_sandbox                       # bubblewrap
    def test_...

It is skipped only where bubblewrap cannot run (none installed, user namespaces refused, a container), with what
`reqbg_bwrap.probe` said as the reason.
`run_sandbox` is for one of the bubblewrap limits."""

import pytest

import tmp_owner


def _why():
    from ccbridge import reqbg_bwrap
    with tmp_owner.TemporaryDirectory(prefix="ccb-probe-") as home:
        return reqbg_bwrap.probe(home)


WHY = _why()
run_sandbox = pytest.mark.skipif(WHY is not None, reason=f"bubblewrap cannot run here: {WHY}")

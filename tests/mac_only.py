# -*- coding: utf-8 -*-
"""The one marker for a test of a part that exists only on a Mac:

    @mac_only("sandbox-exec")          # a test function, a TestCase method or a whole class
    def test_...

Off macOS the test is skipped, with the Mac part in the reason; on macOS nothing is ever skipped. Only for a test that runs
such a part for real (osascript, sandbox-exec, launchd, the Finder, UTM, Terminal windows) or checks what macOS alone
does. Never for panes, the board server, jobs, locks, git or the merge queue: those must work on Linux, so a failure there
is a finding. A test that fakes the Mac's program needs no skip: `mac_branch` below."""
import sys
from unittest import mock

import pytest


def mac_only(part):
    """The skip mark; `part` names what only a Mac has (required: it is all a reader of the skip list sees)."""
    if not isinstance(part, str) or not part.strip():
        raise TypeError('mac_only needs the Mac part as its reason: @mac_only("sandbox-exec")')
    return pytest.mark.skipif(sys.platform != "darwin", reason=f"Mac only: {part.strip()}")


def mac_branch(*modules):
    """A patch (decorator, or `.start()` in a setUp): the named ccbridge modules take their macOS branch on every system.
    For a test that fakes the Mac's program, so it needs no skip. Every other module still sees the real system."""
    from ccbridge import proctree
    names, real = {m.__name__ for m in modules}, proctree._linux
    return mock.patch.object(proctree, "_linux",
                             lambda: sys._getframe(1).f_globals.get("__name__") not in names and real())

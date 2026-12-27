# -*- coding: utf-8 -*-
"""A pane's program in a real scope (`pane_scope`), made by the user's own systemd. Skips in the box; run after the merge (`tests/OUTSIDE_BOX`).
One sleeping process of the test's own, in a slice of the test's own: no unit or slice of the user is touched."""
import os
import subprocess
import time
from pathlib import Path

import pytest

import box_hides
import private_systemd
from ccbridge import autostart_linux, config, jobunit, pane_scope

WHY = box_hides.why(private_systemd.why_not())
pytestmark = pytest.mark.skipif(bool(WHY), reason=f"no systemd --user here: {WHY}")


def test_a_held_process_gets_its_scope_and_outlives_the_scopes_stop(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    for k, name in (("CCBRIDGE_BUSCTL", "busctl"), ("CCBRIDGE_SYSTEMCTL", "systemctl")):
        monkeypatch.setenv(k, f"/usr/bin/{name}")     # by its path: the bare name is the shim of tests/no_terminal_bin, which refuses
    monkeypatch.setattr(config, "load", lambda: {"front_weight": 1000})
    monkeypatch.setattr(pane_scope, "weighed", lambda: True)       # no unit file of the user is read or written
    monkeypatch.setattr(pane_scope, "SLICE", f"ccbtest{os.getpid()}.slice")
    monkeypatch.setattr(pane_scope, "WAIT_S", 30.0)
    monkeypatch.setattr(pane_scope, "MOVE_S", 30.0)
    p = subprocess.Popen(["sleep", "120"], start_new_session=True)
    try:
        assert pane_scope.put(p.pid) == ""
        at = jobunit.cgroup(p.pid)
        unit = Path(at).name
        assert Path(at).parent.name == pane_scope.SLICE and unit.startswith(f"ccb-pane-{p.pid}-")
        said = autostart_linux.systemctl("show", "-p", "KillMode", "-p", "OOMPolicy", "-p", "ManagedOOMPreference", unit)[1].split()
        assert sorted(said) == ["KillMode=process", "ManagedOOMPreference=avoid", "OOMPolicy=continue"]
        assert autostart_linux.systemctl("stop", unit)[0] == 0
        time.sleep(0.5)
        assert p.poll() is None         # a shutdown's stop ends no pane by itself: the host would write that down as the program's own end
    finally:
        p.kill()
        p.wait()
        autostart_linux.systemctl("stop", pane_scope.SLICE)

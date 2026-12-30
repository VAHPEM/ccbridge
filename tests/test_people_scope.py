# -*- coding: utf-8 -*-
"""The People page's reader of a control group (`people_machine.cgroup`) on a real one: a process with a known load in a unit of its own, under a systemd of the
test's own (`private_systemd`). What the page would say agrees with what the process counted itself. Skipped in the box, run outside it (`tests/OUTSIDE_BOX`)."""
import sys
import time

import pytest

import box_hides
import private_systemd
from ccbridge import people_machine

WHY = box_hides.why(private_systemd.why_not())
pytestmark = pytest.mark.skipif(bool(WHY), reason=WHY)
MIB = 1048576
BURN = f"""import sys, time
held = bytearray(b"x") * (200 * {MIB})
while time.process_time() < 3: pass
with open(sys.argv[1] + ".new", "w") as fh:
    fh.write(f"{{time.process_time()}} " + open("/proc/self/cgroup").read().strip().split("::", 1)[1])
import os
os.rename(sys.argv[1] + ".new", sys.argv[1])
time.sleep(60)"""


def test_a_known_load_agrees_with_the_process_own_count(tmp_path):
    m = private_systemd.Manager(tmp_path)
    try:
        said = tmp_path / "said"
        m.start("ccbtest-load.service", sys.executable, "-c", BURN, said)
        end = time.monotonic() + 60
        while not said.exists() and time.monotonic() < end:
            time.sleep(0.05)
        cpu, _, path = said.read_text().partition(" ")
        assert "ccbtest-load.service" in path
        got = people_machine.cgroup(people_machine.CGROUP + path)
        assert got["cpu"] == pytest.approx(float(cpu), rel=0.02, abs=0.05)       # abs: the interpreter's own start, and what it wrote after it had counted
        rss = 200 * MIB
        assert rss * 0.98 <= got["memory"] <= rss * 1.02 + 16 * MIB              # 16 MiB: the interpreter itself
    finally:
        m.close()

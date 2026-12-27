# -*- coding: utf-8 -*-
"""A test run of the merge queue in a real scope (`suite_scope`): made by the user's own systemd in `ccb.slice`, as the queue makes it. Skips
in the box; run after the merge (`tests/OUTSIDE_BOX`). It makes scopes of its own only, and reads the slices' weights without changing one."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import box_hides
import private_systemd
from box_world import cfg, real_box, world  # noqa: F401  (world: a fixture)
from ccbridge import box, jobunit, mergeq_patch, suite_scope

WHY = box_hides.why(private_systemd.why_not())
pytestmark = pytest.mark.skipif(bool(WHY), reason=f"no systemd --user here: {WHY}")
NEIGHBOURS = ("app.slice", "session.slice", "ccb.slice", "ccb.slice/ccb-jobs.slice")
# says its group and that group's weight, then leaves a child that no walk down from it finds
RUN = r"""import subprocess, sys, time
subprocess.run([sys.executable, "-c", "import subprocess, sys; subprocess.Popen(['sleep', '600'], start_new_session=True)"],
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print("up", flush=True)
time.sleep(float(sys.argv[1]))
"""


@pytest.fixture(params=["off", pytest.param("on", marks=real_box)])
def tree(world, request, monkeypatch):  # noqa: F811
    monkeypatch.setenv("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    for k, name in (("CCBRIDGE_SYSTEMD_RUN", "systemd-run"), ("CCBRIDGE_SYSTEMCTL", "systemctl")):
        monkeypatch.setenv(k, f"/usr/bin/{name}")     # by its path: the bare name is the shim of tests/no_terminal_bin, which refuses
    world.set(box=request.param, suite_weight=300)
    (world.wt / "run.py").write_text(RUN)
    yield world
    suite_scope.end_left(world.wt)


def weights(top):
    out = {}
    for x in NEIGHBOURS:
        f = Path(top, x, "cpu.weight")
        out[x] = f.read_text() if f.exists() else None
    return out


def test_a_real_scope_has_the_weight_and_ends_with_all_in_it(tree, tmp_path):
    out = tmp_path / "out"
    seen = {}
    real = suite_scope.Scope._write

    def write(self):                            # the scope stands, the program has not begun
        real(self)
        at = Path(jobunit.CGROUP + self.rec["group"][0])
        seen.update(at=at, weight=(at / "cpu.weight").read_text().strip(), top=at.parent.parent)
        seen["others"] = weights(seen["top"])
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(suite_scope.Scope, "_write", write)
        ok, _ = mergeq_patch.run_suite(f"{box.PYTHON} run.py 0", str(tree.wt), out, 60)
    assert ok and out.read_text() == "up\n"
    assert seen["weight"] == "300" and seen["at"].parent.name == "ccb.slice"
    end = time.monotonic() + 30
    while seen["at"].exists() and time.monotonic() < end:       # --collect
        time.sleep(0.05)
    assert not seen["at"].exists() and not (tree.wt.parent / suite_scope.REC).exists()
    assert weights(seen["top"])["ccb.slice"] in (seen["others"]["ccb.slice"], None)
    assert {seen["others"][x] for x in NEIGHBOURS} <= {"100\n", None}


def test_a_real_scope_whose_starter_was_killed_is_ended_by_the_next_run(tree, tmp_path):
    out = tmp_path / "out"
    code = ("import sys\nfrom ccbridge import mergeq_patch\n"
            f"mergeq_patch.run_suite(sys.argv[1], sys.argv[2], sys.argv[3], 600)")
    p = subprocess.Popen([sys.executable, "-c", code, f"{box.PYTHON} run.py 600", str(tree.wt), str(out)],
                         env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])))
    end = time.monotonic() + 60
    while not (out.exists() and "up" in out.read_text()) and time.monotonic() < end:
        time.sleep(0.05)
    group = json.loads((tree.wt.parent / suite_scope.REC).read_text())["group"]
    assert len(jobunit.pids({"unit_cgroup": group})) >= 2
    p.kill()
    p.wait()
    if cfg()["box"] == "off":                   # in the box bwrap ends with its starter
        assert jobunit.pids({"unit_cgroup": group})
    ok, _ = mergeq_patch.run_suite(f"{box.PYTHON} run.py 0", str(tree.wt), out, 60)
    assert ok and out.read_text() == "up\n" and not jobunit.pids({"unit_cgroup": group})

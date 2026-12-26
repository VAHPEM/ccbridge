# -*- coding: utf-8 -*-
"""`ccbridge test` through the broker of a job that is a systemd unit of its own (config `job_units`): it is served, and however the unit
ends, no server, container, snapshot or socket stays. A private `systemd --user`, a fake docker."""
import json
import os
import signal
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_hides  # noqa: E402
import private_systemd  # noqa: E402
from box_world import real_box  # noqa: E402
from broker_world import CLIENT, CREATED, only_linux, w, wait_for, write  # noqa: E402,F401

from ccbridge import jobs, jobunit  # noqa: E402

WHY = box_hides.why(private_systemd.why_not())
pytestmark = [only_linux, pytest.mark.skipif(bool(WHY), reason=f"no private systemd --user here: {WHY}")]
BOX = pytest.mark.parametrize("box", ["off", pytest.param("on", marks=real_box)])
WORKER = f"trap 'exit 130' INT\n{CLIENT} > $OUT 2>&1 &\nwait\nsleep 60 &\nwait"


@pytest.fixture
def sd(w, tmp_path, monkeypatch):  # noqa: F811
    m = private_systemd.Manager(tmp_path)
    for k, v in m.env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    write(tmp_path / "loginctl", "#!/bin/sh\necho Linger=yes\n", 0o755)
    monkeypatch.setenv("CCBRIDGE_LOGINCTL", str(tmp_path / "loginctl"))
    yield m
    m.close()


def servers(w):  # noqa: F811
    """The pids of this test's servers and of their children: by the command line and this test's ccbridge home."""
    out = []
    for d in Path("/proc").iterdir():
        try:
            if d.name.isdigit() and b"ccbridge.testenv_server" in (d / "cmdline").read_bytes() \
                    and os.fsencode(f"CCBRIDGE_HOME={w.home}") in (d / "environ").read_bytes().split(b"\0"):
                out.append(int(d.name))
        except OSError:
            pass
    return out


def switch(w, box, units="on"):  # noqa: F811
    write(w.home / "config.json", json.dumps({"test_env": [w.name], "job_units": units, "box": box}))


def start(w, script, box="off", units="on", created=CREATED):  # noqa: F811
    switch(w, box, units)
    job = w.job(f"OUT={w.home}/jobs/{created}/out.txt\n" + script)
    jobs.spawn_runner(job)
    assert bool(job.meta.get("unit")) == (units == "on"), job.p("runner.log").read_text()
    return job


def gone(w, sd):  # noqa: F811
    return w.nothing_left() and servers(w) == [] and sd.jobs() == [] and "ccb-test-" not in sd.ctl("list-units", "--all").stdout


@BOX
def test_broker_units_a_job_is_served(w, sd, box):  # noqa: F811
    w.flag("rc", "7")
    job = start(w, f"{CLIENT} > $OUT 2>&1; echo \"exit $?\" >> $OUT", box)
    wait_for(lambda: job.status() not in jobs.ACTIVE, 60)
    out = job.p("out.txt").read_text()
    assert job.status() == "done" and "tests say hello" in out and out.endswith("exit 7\n"), out
    wait_for(lambda: gone(w, sd))


@BOX
@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("how", ["stop", "unit stopped", "unit killed", "runner killed"],
                         ids=["stop", "unit_stopped", "unit_killed", "runner_killed"])
def test_broker_units_nothing_stays(w, sd, how, late, box):  # noqa: F811
    w.flag("hang")
    if late:
        w.flag("late")
    job = start(w, WORKER, box)
    wait_for((w.fake / "creating").exists if late else w.containers)
    if how == "stop":
        jobs.stop(job)
        assert job.status() == "stopped"
    elif how == "unit stopped":
        sd.ctl("stop", job.meta["unit"])
    elif how == "unit killed":
        Path(jobunit.CGROUP + job.meta["unit_cgroup"][0], "cgroup.kill").write_text("1")
    else:
        os.kill(job.runner_pid, signal.SIGKILL)
    wait_for(lambda: gone(w, sd))


@pytest.mark.parametrize("fails", ["exit 1", "exec sleep 60"], ids=["fails", "hangs"])
def test_broker_units_without_a_scope_the_job_is_served_all_the_same(w, sd, fails):  # noqa: F811
    """systemd-run makes the job's unit, then no scope: it fails, or hangs. The broker runs in the job's unit, and the log says so."""
    write(w.tmp / "systemd-run", f'#!/bin/sh\ncase "$*" in *--scope*) {fails};; esac\nexec /usr/bin/systemd-run "$@"\n', 0o755)
    w.monkeypatch.setenv("CCBRIDGE_SYSTEMD_RUN", str(w.tmp / "systemd-run"))
    job = start(w, f"{CLIENT} > $OUT 2>&1; echo \"exit $?\" >> $OUT")
    wait_for(lambda: job.status() not in jobs.ACTIVE, 60)
    assert job.p("out.txt").read_text().endswith("exit 0\n") and "no scope of its own" in job.p("runner.log").read_text()
    wait_for(lambda: gone(w, sd))

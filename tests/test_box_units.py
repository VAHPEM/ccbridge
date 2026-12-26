# -*- coding: utf-8 -*-
"""The box and a job's own unit switched on together, with the broker of `ccbridge test` (config `box`, `job_units`, `test_env`): the client in
the box reaches the broker outside, and after a normal end, a stop and a hard kill of the runner nothing stays: no unit or scope, server,
container, snapshot, socket, no process in the box, no copy of the login. Also: both switches change while a job runs. A private
`systemd --user`, a real box, a fake docker."""
import json
import os
import signal
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import broker_world  # noqa: E402
import box_hides  # noqa: E402
import private_systemd  # noqa: E402
from box_world import real_box  # noqa: E402
from broker_world import CLIENT, only_linux, w, wait_for, write  # noqa: E402,F401
from test_broker_units import WORKER, gone, sd, start, switch  # noqa: E402,F401

from ccbridge import box_login, jobs  # noqa: E402

WHY = box_hides.why(private_systemd.why_not())
pytestmark = [only_linux, real_box, pytest.mark.skipif(bool(WHY), reason=f"no private systemd --user here: {WHY}")]


def inside(w):  # noqa: F811
    """A shell line for the worker: is the ccbridge home's config hidden, as it is in a box?"""
    return f"[ -e {w.home}/config.json ] && echo outside >> $OUT || echo inside >> $OUT"


def of_the_job(job):
    """The pids of every process with this job's folder or worktree in its command line or working folder: its runner, box and worker."""
    out, marks = [], (str(job.dir), str(job.meta["cwd"]))
    for d in Path("/proc").iterdir():
        try:
            if d.name.isdigit() and int(d.name) != os.getpid():
                seen = os.fsdecode((d / "cmdline").read_bytes()) + "\0" + os.readlink(d / "cwd")
                if any(m in seen for m in marks):
                    out.append(int(d.name))
        except OSError:
            pass
    return out


def nothing_of(w, sd, job):  # noqa: F811
    wait_for(lambda: gone(w, sd) and of_the_job(job) == [])


def test_box_units_normal_end(w, sd):  # noqa: F811
    w.flag("rc", "7")
    job = start(w, f"{CLIENT} > $OUT 2>&1; echo \"exit $?\" >> $OUT; {inside(w)}", "on")
    wait_for(lambda: job.status() not in jobs.ACTIVE, 60)
    out = job.p("out.txt").read_text()
    assert job.status() == "done" and "tests say hello" in out and out.endswith("exit 7\ninside\n"), out
    nothing_of(w, sd, job)


def test_box_units_stop(w, sd):  # noqa: F811
    w.flag("hang")
    job = start(w, f"{inside(w)}\nOUT=$OUT.test\n{WORKER}", "on")
    wait_for(w.containers)
    assert of_the_job(job) and job.p("out.txt").read_text() == "inside\n"
    jobs.stop(job)
    assert job.status() == "stopped"
    nothing_of(w, sd, job)


def test_box_units_runner_killed_hard(w, sd):  # noqa: F811
    w.flag("hang")
    job = start(w, f"{inside(w)}\nOUT=$OUT.test\n{WORKER}", "on")
    wait_for(w.containers)
    assert of_the_job(job) and job.p("out.txt").read_text() == "inside\n"
    os.kill(job.runner_pid, signal.SIGKILL)
    nothing_of(w, sd, job)


@pytest.mark.parametrize("how", ["end", "stop", "runner killed"])
def test_box_units_both_switches_change_while_a_job_runs(w, sd, how):  # noqa: F811
    """A job keeps the box, the unit and the broker it started with; its end and its stop go by its meta, not by the config."""
    w.flag("hang")
    job = start(w, WORKER if how != "end" else f"{CLIENT} > $OUT 2>&1; [ -e {w.home}/config.json ] && echo outside >> $OUT || echo inside >> $OUT", "on")
    wait_for(w.containers)
    switch(w, "off", "off")
    if how == "end":
        (w.fake / "hang").unlink()
        wait_for(lambda: job.status() not in jobs.ACTIVE, 60)
        assert job.p("out.txt").read_text().endswith("inside\n")
    elif how == "stop":
        jobs.stop(job)
        assert job.status() == "stopped"
    else:
        os.kill(job.runner_pid, signal.SIGKILL)
    wait_for(lambda: gone(w, sd))


def test_box_units_a_job_of_the_old_way_is_stopped_after_the_switch(w, sd):  # noqa: F811
    w.flag("hang")
    job = start(w, WORKER, "off", "off")
    wait_for(w.containers)
    switch(w, "on")
    jobs.stop(job)
    assert job.status() == "stopped"
    wait_for(lambda: gone(w, sd))


@pytest.mark.parametrize("how", ["end", "stop", "runner killed"])
def test_box_units_the_logins_copy_goes(w, sd, how, monkeypatch):  # noqa: F811
    """At the end and by a stop at once. A killed runner cannot: the copy (memory, the access token alone) stays until the next job starts."""
    monkeypatch.setattr(broker_world, "CREATED", f"20260101-000000-login{os.getpid()}")       # its folder is the real user's
    write(w.tmp / "u" / ".claude" / ".credentials.json", json.dumps({"claudeAiOauth": {"accessToken": "made-up", "expiresAt": 4e12}}))
    job = start(w, "sleep 60 &\nwait" if how != "end" else f"while [ ! -e {w.repo}/go ]; do sleep 0.1; done", "on",
                created=broker_world.CREATED)
    copy = Path(box_login.memory()) / job.id
    wait_for((copy / ".credentials.json").exists)
    wait_for(lambda: job.child_pid)
    if how == "end":
        write(w.repo / "go", "")
        wait_for(lambda: job.status() not in jobs.ACTIVE, 60)
    elif how == "stop":
        jobs.stop(job)
    else:
        os.kill(job.runner_pid, signal.SIGKILL)
        wait_for(lambda: sd.jobs() == [])
        assert copy.exists()
        box_login.Login("20260101-000000-next")._sweep()
    wait_for(lambda: not copy.exists() and not Path(f"{copy}.lock").exists())

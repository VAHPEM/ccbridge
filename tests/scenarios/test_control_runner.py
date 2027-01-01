# -*- coding: utf-8 -*-
"""Control: jobs whose runner died, and what the machine cannot tell about them (docs/core/spec/control.md, "Recovery")."""
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

NO_BOOT = ["unshare", "--user", "--map-current-user", "--keep-caps", "--mount", "sh", "-c",      # neither the boot's identity nor its time
           'mount -t tmpfs none /proc/sys/kernel/random && mount -t tmpfs none /run && grep -v btime /proc/stat > /run/stat && '
           'mount --bind /run/stat /proc/stat && exec "$@"', "sh"]
AT_ONCE = {"boot_hold_min": 0, "boot_start_spacing_s": 0, "max_parallel": 9}


def begun(w, *titles):
    ids = [w.new(t)[0] for t in titles]
    w.working(*ids)
    return ids


def restarted(w, *ids, orderly=False):
    """The machine restarts; the stand-ins' signs of the time before are gone, so that `working` speaks of the next worker."""
    w.reboot(orderly=orderly)
    for t in ids:
        w._sign(t, ".waiting").unlink(missing_ok=True)


def runner_gone(**config):
    """A job whose runner and worker are killed while the service runs -> (the world, its task)."""
    w = world.World(config=dict(AT_ONCE, **config))
    a, = begun(w, "Alpha")
    w.serve()
    w.cell.kill(w.jobs_of(a)[0]["pid"])
    return w, a


@checks("CTRL-22")
def test_a_job_whose_process_cannot_be_looked_at_is_not_lost():
    with world.World(config=AT_ONCE) as w:
        a, = begun(w, "Alpha")
        for _ in range(3):
            r = w.cc("recover", "--go", before=w.blind(), code=None)
            assert (r.out + r.err).strip(), "nothing shows that it ran"
        assert len(w.jobs_of(a)) == 1 and w.live(), "it was taken for lost"
        assert [p for p in w.processes("ccbridge") if p["pid"] == w.jobs_of(a)[0]["pid"]]


@checks("CTRL-27")
def test_no_second_worker_while_the_first_one_lives():
    with world.World(config=AT_ONCE) as w:
        a, = begun(w, "Alpha")
        runner = w.jobs_of(a)[0]["pid"]
        first = {p["pid"] for p in w.processes(" watch ") if p["pid"] != runner}
        assert first, "the worker is not seen"
        w.cell.kill(runner, signal.SIGKILL)
        for _ in range(4):
            w.cc("recover", "--go", code=None)
            w.tick()
            now = {p["pid"] for p in w.processes(" watch ")}
            assert not (now & first and now - first), "two workers of one job"


@checks("CTRL-28")
def test_without_the_boot_identity_nothing_starts():
    with world.World(config=AT_ONCE) as w:
        a, = begun(w, "Alpha")
        restarted(w, a)
        said = w.cc("recover", "--go", before=NO_BOOT, code=None)
        assert len(w.jobs_of(a)) == 1 and "boot time unknown" in said.out + said.err, said
        w.cc("recover", "--go")
        assert len(w.jobs_of(a)) == 2


@differs("CTRL-49", "control", "no record of a decision")
def test_a_lost_job_gets_a_record_also_when_recovery_is_off():
    w, a = runner_gone(recover_after_boot=False)
    with w:
        try:
            world.until(lambda: (w.tasks()[a].get("recover") or {}).get("result"), "a record", 120 + w.slack())
        except AssertionError:
            raise AssertionError("no record of a decision") from None


@differs("CTRL-26", "control", "goes on in this boot")
def test_a_job_whose_runner_died_goes_on_by_itself():
    w, a = runner_gone()
    with w:
        world.until(lambda: len(w.jobs_of(a)) == 2, "the job goes on in this boot", 60 + w.slack())

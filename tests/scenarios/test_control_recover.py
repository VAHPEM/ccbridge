# -*- coding: utf-8 -*-
"""Control: jobs that a restart of the machine took away (docs/core/spec/control.md, "Recovery")."""
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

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


@checks("CTRL-22", "CTRL-24")
def test_many_passes_that_are_killed_continue_each_lost_job_once():
    with world.World(config=AT_ONCE) as w:
        ids = begun(w, "One", "Two", "Three")
        restarted(w, *ids)
        passes = [w.begin("recover", "--go") for _ in range(10)]
        world.until(lambda: len(w.jobs()) > len(ids) or all(p.done() for p in passes), "the first lost job goes on", every=0.01)
        for p in w.processes("bin/ccbridge", " recover")[::2]:
            w.cell.kill(p["pid"], signal.SIGKILL)
        for p in passes:
            p.result()
        world.until(lambda: w.cc("recover", "--go", code=None) and all(len(w.jobs_of(t)) > 1 for t in ids), "every lost job goes on", 120 + w.slack())
        w.working(*ids)
        for _ in range(3):
            w.cc("recover", "--go", code=None)
        assert [len(w.jobs_of(t)) for t in ids] == [2, 2, 2]
        assert len(w.live()) == 3


@checks("CTRL-23", "CTRL-53", "CTRL-32")
def test_what_a_person_stopped_or_gave_up_is_left_and_the_rest_goes_on():
    with world.World(config=AT_ONCE) as w:
        plain, stopped, gone, asks = begun(w, "Plain", "Stopped", "Given up", "Asks")
        w.cc("stop", w.jobs_of(stopped)[0]["id"])
        w.cc("task", "abandon", gone, "--why", "not wanted", code=None)
        w.cc("task", "ask-ve", asks, "Which of the two?")
        restarted(w, plain, orderly=True)
        said = w.cc("recover", "--go").out
        assert [len(w.jobs_of(t)) for t in (plain, stopped, gone, asks)] == [2, 1, 1, 1], said
        assert plain in said and "1 jobs resumed" in said, said


@checks("CTRL-25")
def test_a_job_that_is_lost_again_and_again_waits_for_a_person():
    with world.World(config=dict(AT_ONCE, recover_max_in_row=1, boot_crash_resume_max=9)) as w:
        a, = begun(w, "Alpha")
        restarted(w, a)
        w.cc("recover", "--go")
        w.working(a)
        assert len(w.jobs_of(a)) == 2
        restarted(w, a)
        for _ in range(2):
            w.cc("recover", "--go")
            assert len(w.jobs_of(a)) == 2, "it was continued once more"
        assert w.tasks()[a]["recover"]["capped"] is True
        assert a in w.cc("board", code=None).out
        w.cc("task", "continue", a)
        assert len(w.jobs_of(a)) == 3


@checks("CTRL-30")
def test_lost_jobs_start_with_their_distance():
    with world.World(config=dict(AT_ONCE, boot_start_spacing_s=8)) as w:
        ids = begun(w, "One", "Two")
        restarted(w, *ids)
        world.until(lambda: w.cc("recover", "--go", code=None) and all(len(w.jobs_of(t)) == 2 for t in ids), "both go on", 120 + w.slack())
        first, second = (r["at"] for r in w.sql("SELECT extract(epoch FROM created)::float8 AS at FROM jobs ORDER BY created DESC LIMIT 2")[::-1])
        assert second - first >= 8


@checks("CTRL-31")
def test_a_job_waits_until_the_check_of_its_hold_passes():
    with world.World() as w:
        ok = world.TOP + "/healthy"
        w.settings(**AT_ONCE, hold_health={"lab": ["/usr/bin/test", "-e", ok]})
        a, _ = w.new("Alpha", "--hold", "lab")
        w.working(a)
        restarted(w, a)
        said = w.cc("recover", "--go").out
        assert len(w.jobs_of(a)) == 1 and "waiting" in said and "lab" in said, said
        w.write(ok, "")
        world.until(lambda: w.cc("recover", "--go") and len(w.jobs_of(a)) == 2, "the job goes on once its hold is healthy", 120 + w.slack())


@differs("CTRL-29", "control", "went on by themselves after the third restart")
def test_after_restarts_close_together_a_person_has_to_say_go():
    with world.World(config=dict(AT_ONCE, boot_min_gap_min=30, boot_crash_resume_max=1, recover_max_in_row=9)) as w:
        w.cc("recover")                                 # this start of the machine is known now
        ids = begun(w, "One", "Two")
        for _ in range(3):
            restarted(w, *ids)
            had = {t: len(w.jobs_of(t)) for t in ids}
            for _ in range(3):
                said = w.cc("recover", code=None).out
            on = [t for t in ids if len(w.jobs_of(t)) > had[t]]
            w.working(*on)
        assert not on, f"{len(on)} went on by themselves after the third restart"
        assert "ccbridge recover --go" in said + w.cc("board", code=None).out, said
        world.until(lambda: w.cc("recover", "--go", code=None) and all(len(w.jobs_of(t)) > had[t] for t in ids), "both go on", 120 + w.slack())


@checks("CTRL-30")
def test_no_lost_job_starts_while_memory_is_short():
    with world.World(config=AT_ONCE) as w:
        a, = begun(w, "Alpha")
        restarted(w, a)
        w.settings(boot_mem_free_min_pct=100, boot_swap_free_min_mb=10 ** 9)
        said = w.cc("recover", code=None).out
        assert len(w.jobs_of(a)) == 1 and "waiting" in said and "memory" in said, said
        w.settings(boot_mem_free_min_pct=0, boot_swap_free_min_mb=0)
        world.until(lambda: w.cc("recover", code=None) and len(w.jobs_of(a)) == 2, "it goes on", 120 + w.slack())

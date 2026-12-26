# -*- coding: utf-8 -*-
"""Config `store` on with config `job_units` on (step 6a): the tests of a job in its own systemd unit once more, with the job in its table: the
row has the unit's real name, a stop ends the unit, a runner that hangs is recorded as stopped by the one who stopped it."""
import json
import os

import pytest

import store_both
import store_cluster
import test_job_units as files
from test_job_units import sd  # noqa: F401  (a fixture)
from test_store_jobs_rows import clean, row  # noqa: F401  (`clean` is a fixture)
from timing_gate import sitecustomize

from ccbridge import box, jobs, orch_base, store

for _n in ("a_job_runs_in_its_own_unit_in_the_slice", "off_starts_the_old_way_and_asks_nobody", "a_taken_name_gets_a_suffix_and_the_other_unit_stays",
           "a_stop_leaves_no_process", "a_runner_that_hangs_is_ended_with_its_unit", "a_killed_runner_leaves_no_process_and_the_job_is_lost_as_ever",
           "a_job_in_a_unit_holds_its_resources_and_its_folder"):
    globals()["test_store_jobs_units_" + _n] = getattr(files, "test_" + _n)
del _n


class World(files.World):
    def set(self, **cfg):
        super().set(**dict({"store": "on"}, **cfg))


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    w = World(tmp_path, monkeypatch)
    w.db = store_both.turn_on(str(w.home))
    monkeypatch.setenv(sitecustomize.STORE_ENV, store_cluster.client())
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([sitecustomize.HERE, str(files.ROOT)]))
    yield w
    w.close()
    store.close()
    w.db.drop()


@files.units
@pytest.mark.parametrize("unit", ["on", "off"])
def test_store_jobs_units_the_row_has_the_real_name_or_none(world, sd, unit):  # noqa: F811
    world.set(job_units=unit)
    job, _ = world.run()
    doc = row(world.db, job)[2]
    assert doc.get("unit") == (sd.jobs()[0] if unit == "on" else None) and bool(sd.jobs()) == (unit == "on")
    world.go()
    assert files.until(lambda: job.status() == "done") and row(world.db, job)[2].get("unit") == doc.get("unit")


@files.units
def test_store_jobs_units_a_start_that_cannot_note_the_unit_is_no_failed_start(world, sd, monkeypatch):  # noqa: F811
    """The store is away for that one write: the unit runs the job, and its runner notes the name."""
    def away(**k):
        raise store.Down("the store is down")
    job = world.new()
    monkeypatch.setattr(job, "update", away)
    assert jobs.spawn_runner(job) == job.runner_pid
    world.working(job)
    assert files.until(lambda: job.meta.get("unit") == sd.jobs()[0]) and job.status() == "running"
    assert json.dumps(row(world.db, job)[2]).count("ccb-job-") >= 1

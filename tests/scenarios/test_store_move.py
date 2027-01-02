# -*- coding: utf-8 -*-
"""Store: a new version of the tables (docs/core/spec/store.md, STORE-35 to STORE-37)."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

# what step 7 of the tables made goes again: the store is as a program of version 6 left it
BACK_TO_6 = "DROP TABLE people_sums; DROP FUNCTION door_sums; DELETE FROM migrations WHERE version = 7"
DUMPS = f'echo "$*" >> {world.TOP}/docker.log; case "$*" in *pg_dump*) echo "the dump of the tables";; esac; exit 0'


def room(script=DUMPS):
    w = world.World(config={"queue_round": "off"})
    storekit.docker(w, script)
    w.sql(BACK_TO_6)
    return w


def version(w):
    return w.sql("SELECT max(version) AS v FROM migrations")[0]["v"]


def dumps(w):
    return [p for p in w.path(world.PG + "/dump").glob("*.dump") if p.stat().st_size]


@checks("STORE-35", "STORE-36")
def test_a_step_that_breaks_in_the_middle_leaves_the_old_version_and_the_same_command_takes_it_later():
    with room() as w:
        p = w.plan("Plan")
        w.sql("CREATE FUNCTION door_sums() RETURNS int LANGUAGE sql AS 'SELECT 1'")             # step 7 makes its table first and this after it
        w.cc("store", "migrate", code=1)
        assert version(w) == 6 and w.sql("SELECT to_regclass('people_sums') IS NULL AS no") == [{"no": True}], "half a step is there"
        w.cc("rename", p, "The old version works")
        assert w.tasks()[p]["title"] == "The old version works"
        w.sql("DROP FUNCTION door_sums()")
        w.cc("store", "migrate")
        assert version(w) == 7 and dumps(w), "no dump was made before the step"
        w.cc("store", "migrate")
        assert version(w) == 7
        w.cc("rename", p, "The new one too")


@checks("STORE-36")
@pytest.mark.parametrize("fault", ["full", "the program fails"])
def test_without_a_dump_no_step_is_done(fault):
    with room(DUMPS if fault == "full" else 'case "$*" in *pg_dump*) echo half; exit 1;; esac; exit 0') as w:
        if fault == "full":
            w.path(world.PG + "/dump").mkdir(exist_ok=True)
            w.path(world.PG + "/dump").chmod(0o500)                                             # nothing can be written there, as on a full disk
        w.cc("store", "migrate", code=1)
        assert version(w) == 6 and not dumps(w)


@checks("STORE-35")
def test_a_store_newer_than_the_program_is_left_alone():
    with room() as w:
        p = w.plan("Plan")
        w.sql("INSERT INTO migrations (version, ccbridge) VALUES (7, 'x'), (99, 'x')")
        w.cc("store", "migrate", code=1)
        r = w.cc("rename", p, "Lost", code=1)
        assert "99" in r.out + r.err, r.err[-300:]
        assert version(w) == 99 and w.tasks()[p]["title"] == "Plan"


@differs("STORE-37", "store", "changed a store of a version it does not know")
def test_a_service_that_holds_a_line_changes_nothing_after_the_version_went_past_it():
    with world.World(config={"queue_round": "off"}) as w:
        t, _ = w.new("Alpha")
        w.working(t)
        job = w.jobs_of(t)[0]["id"]
        w.serve()
        for n in range(3):                                  # the first one may be taken by the service's start, the later ones by the rounds that go on
            storekit.record(w, job, now_text=f"before {n}", now_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()))
            world.until(lambda: not storekit.waiting(w), "the service takes records in, on a line it keeps")
        limit = 5 + w.slack()                               # before the change: no command works after it
        w.sql("INSERT INTO migrations (version, ccbridge) VALUES (99, 'x')")
        storekit.record(w, job, now_text="after", now_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()))
        try:
            world.until(lambda: not storekit.waiting(w), "", limit, tell=False)         # it looks once a second (STORE-28)
        except AssertionError:
            pass
        now = w.sql(f"SELECT now_text FROM jobs WHERE id = '{job}'")[0]["now_text"]
        assert now != "after" and storekit.waiting(w), "the service changed a store of a version it does not know"

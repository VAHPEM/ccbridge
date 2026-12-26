# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 2.2, 3.1; step 6c): a start is the claim, its process comes after the commit, its holds go in the transaction
that ends the job, however it ends; who comes first is the arbiter's word. And `Job.status` never says `lost` of a start that ended by itself."""
import contextlib
import os
import subprocess
import time

import pytest
import store_both
import test_resources
from ccbridge import config, jobfind, jobs, orch_tasks, resources, store, store_holds, store_jobs, store_spool, tasks, watch_round
from test_store_holds_claim import CARDS, held, setup, start
from test_store_tasks_core import on                                            # noqa: F401 - a fixture


@pytest.fixture(autouse=True)
def clean():
    yield
    store_jobs._own.clear()
    store_jobs._docs.clear()


def task(tmp_path, name, *holds, at=None, **more):
    got = resources.parse(holds)
    t = tasks.new_task(name, repo=str(tmp_path), workdir=str(tmp_path / name), mode="beacon", beacon_run=str(tmp_path / f"run-{name}"), holds=list(got),
                       **resources.given(got), **more)
    if at is not None:
        t.update(status="queued", queued_ts=at)
    return t


def begin(t):
    """The start up to the job's row: -> (job, None) or (None, why it was queued)."""
    d = t.data
    with resources.lock():
        return orch_tasks._new_task_job(t, d, d["workdir"], d["beacon_run"], "/x", "/x", config.load())


# --- with real commands and runners --------------------------------------------------------------------------------------
class TestStoreHoldsStart(store_both.StoreOn, test_resources.ResBase):
    def test_store_holds_start_two_share_the_third_waits_and_a_tick_starts_it(self):
        setup({"card0": CARDS["card0"]})
        env = dict(FAKE_BEACON_WAIT_FILE=self.go("a"))
        a, _ = self.task("--hold", "card0=10000", env=env)
        b, _ = self.task("--hold", "card0=14000", env=env)
        c, p = self.task("--hold", "card0=9000", env=env)
        self.assertEqual([t.status() for t in (a, b, c)], ["running", "running", "queued"])
        self.assertIn("waiting for card0", p.stdout)
        self.assertIn("This job holds card0 (10000 MiB)", a.last_job.p("append_prompt.txt").read_text(encoding="utf-8"))
        self.assertEqual({(r["task_id"], r["amount"]) for r in store_holds.rows()}, {(a.id, 10000), (b.id, 14000)})
        self.tick()
        self.assertEqual(c.status(), "queued")
        self.release("a")
        self.wait_job(a)
        self.wait_job(b)
        self.assertEqual(store_holds.rows(), [])
        self.tick()
        self.assertEqual(c.last_job.meta["held"], {"card0": 9000})
        self.assertGreater(c.last_job.meta["waited_ms"], 0)
        self.wait_job(c)
        self.assertEqual(store_holds.rows(), [])


# --- the process comes after the commit -----------------------------------------------------------------------------------
def test_store_holds_start_the_process_comes_after_the_commit(on, tmp_path, monkeypatch):       # noqa: F811
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("/x", "/x"))
    seen = []
    # the first step of a start, before any process: another connection sees the row, claimed, with its holds
    monkeypatch.setattr(orch_tasks, "run_steps", lambda job, *a, **k: seen.append(
        on.admin("SELECT state, claimed IS NOT NULL, runner_pid, (SELECT count(*) FROM holds WHERE job_id = id) FROM jobs")) or [])

    class Started(Exception):
        pass

    def spawn(job):
        seen.append(on.admin("SELECT state, (SELECT count(*) FROM holds WHERE job_id = id) FROM jobs"))
        raise Started
    monkeypatch.setattr(jobs, "spawn_runner", spawn)
    with pytest.raises(Started):
        orch_tasks.start_task(task(tmp_path, "one", "card", "docker"), config.load())
    assert seen == [[("starting", True, None, 2)], [("starting", 2)]]
    assert on.admin("SELECT state FROM jobs") == [("failed",)] and held(on) == []       # a start that failed holds nothing


def test_store_holds_start_a_claim_that_was_overtaken_queues_the_task(on, tmp_path, monkeypatch):       # noqa: F811
    """The look says it is free, the claim says no: no process, no folder, no row, and nobody sees an error."""
    monkeypatch.setattr(jobs, "spawn_runner", lambda job: pytest.fail("a process for a job that was not claimed"))
    a, t = start("a", "docker"), task(tmp_path, "one", "docker")
    monkeypatch.setattr(resources, "blockers", lambda *a, **k: [])
    job, why = begin(t)
    assert job is None and why.startswith("queued: waiting for docker") and t.data["waiting_for"] == ["docker"] and t.status() == "queued"
    assert [j.id for j in jobs.all_jobs()] == [a.id] and len(list(config.jobs_dir().iterdir())) == 1


def test_store_holds_start_without_a_slot_it_waits(on, tmp_path):               # noqa: F811
    on.admin("UPDATE people SET slots = 1 RETURNING 1")
    start("a")
    job, why = begin(t := task(tmp_path, "one", "docker"))
    assert job is None and "no worker slot is free" in why and not t.data["waiting_for"] and held(on) == []


@pytest.mark.parametrize("held_before", [False, True])
def test_store_holds_start_nothing_while_the_server_is_away(on, tmp_path, held_before):         # noqa: F811
    t = task(tmp_path, "one", "docker")
    if held_before:
        start("a", "docker")
    before = held(on)
    with store_both.down(tmp_path / "store-home"):
        for ask in (lambda: begin(t), resources.holders, resources.report, lambda: resources.blockers(t.id, ["docker"])):
            with pytest.raises(store.Down, match="the store"):
                ask()
    assert held(on) == before and t.status() != "queued" and len(on.admin("SELECT 1 FROM jobs")) == held_before


# --- a hold goes with the end ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("how", ["done", "failed", "stopped", "needs_human", "update", "spool", "given up"])
def test_store_holds_start_an_end_gives_back_what_the_job_held(on, how):        # noqa: F811
    j, other = start("a", "card", "docker"), start("b", "kali")
    key = bytes(on.admin("SELECT spool_key FROM jobs WHERE id = %s", (j.id,))[0][0])
    if how == "update":
        j.update(status="failed")
    elif how == "spool":
        store_spool.Spool(j.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": {"status": "done"}})
        assert len(held(on)) == 3 and store_spool.take()["taken"] == 1
    elif how == "given up":
        jobfind.give_up(j, {"status": "failed", "error": "x"})
        assert "card" not in resources.holders()                                # free at once, also before the row says so
        j.status()
    else:
        j.end(how, {"status": how})
    assert held(on) == [("kali", other.id, 1)]
    assert start("c", "card", "docker").meta["held"] == {"card": 1, "docker": 1}


def test_store_holds_start_a_dead_job_gives_way_and_its_late_end_takes_nothing(on):     # noqa: F811
    gone = subprocess.Popen(["true"])
    gone.wait()
    a, b = start("a", "card", "docker"), start("b", "kali")
    key = bytes(on.admin("SELECT spool_key FROM jobs WHERE id = %s", (a.id,))[0][0])
    for j in (a, b):
        j.p("runner.pid").write_text(f"{gone.pid}\n")
        j.update(status="running", created_ts=0)
    assert resources.holders() == {}                                            # and the rows are there still
    c = start("c", "card")
    assert held(on) == [("card", c.id, 1), ("kali", b.id, 1)]                   # only the one in the way was written as lost
    assert dict(on.admin("SELECT id, state FROM jobs")) == {a.id: "lost", b.id: "running", c.id: "starting"}
    store_spool.Spool(a.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": {"status": "done"}})
    assert store_spool.take()["taken"] == 1 and a.status() == "done" and ("card", c.id, 1) in held(on)


def test_store_holds_start_a_look_costs_one_ps_with_more_jobs(on, monkeypatch):        # noqa: F811
    """`ps` is slow on a loaded machine: not two of them for each job that holds something."""
    js, ran, real = [start(f"j{i}", f"r{i}") for i in range(4)], [], jobs._ps_rows
    monkeypatch.setattr(jobs, "_ps_rows", lambda args: ran.append(args) or real(args))
    assert {r: [j.id for j, _ in x] for r, x in resources.holders().items()} == {f"r{i}": [j.id] for i, j in enumerate(js)}
    assert ran == [["-A"]]


def test_store_holds_start_a_dead_job_on_a_member_of_the_group_gives_way(on):   # noqa: F811
    setup({"card0": CARDS["card0"]})
    a = start("a", "card0")
    on.admin("UPDATE jobs SET doc = doc || '{\"starter_pid\": 4194000, \"created_ts\": 0}', version = version + 1 RETURNING 1")
    assert a.status() == "lost" and start("b", "card").meta["held"] == {"card0": 24000}


# --- the order ---------------------------------------------------------------------------------------------------------------
def test_store_holds_start_small_jobs_never_starve_a_big_one(on, tmp_path):     # noqa: F811
    setup({"card0": CARDS["card0"]})
    now = time.time()
    first, second = start("s1", "card0=8000"), start("s2", "card0=8000")
    big = task(tmp_path, "big", "card0=20000", at=now - 300)
    small = task(tmp_path, "small", "card0=4000", at=now - 200)
    for t in (big, small):                                                      # 8000 are free, the small one would fit
        assert begin(t)[0] is None, t.id
    assert resources.kept(small.id) == {"card0": 20000} and resources.kept(big.id) == {}
    assert f"{big.id} queued earlier" in small.data["queued_reason"]
    with pytest.raises(resources.NotNow):                                       # nor does the claim itself give it away
        jobs.new_job("x", "beacon", cwd=small.data["workdir"], task=small.id, holds=["card0"], hold_amounts={"card0": 4000})
    first.end("done", {"status": "done"})
    assert begin(small)[0] is None and begin(big)[0] is None                    # 16000 free: not yet
    second.end("done", {"status": "done"})
    assert begin(small)[0].meta["held"] == {"card0": 4000}                      # all is free: beside the room of the big one
    assert begin(big)[0].meta["held"] == {"card0": 20000}


def test_store_holds_start_what_the_older_one_does_not_need_is_free(on, tmp_path):      # noqa: F811
    setup(CARDS)
    start("s1", "card0=20000"), start("s2", "card1=10000")
    big = task(tmp_path, "big", "card=16000", at=time.time() - 300)
    assert begin(big)[0] is None and resources.kept("nobody") == {"card1": 16000}
    assert begin(task(tmp_path, "one", "card=4000"))[0].meta["held"] == {"card0": 4000}


def test_store_holds_start_a_big_one_keeps_the_card_it_fits_on(on, tmp_path):   # noqa: F811
    """A steady flow of small jobs: one comes, one ends. The card that has more left is too small for the older one."""
    setup({"big": {"capacity": 24000, "unit": "MiB", "group": "card"}, "little": {"capacity": 8000, "unit": "MiB", "group": "card"}}, max_parallel=20)
    live = [start(f"first{i}", "big=4000") for i in range(5)]
    old = task(tmp_path, "old", "card=22000", at=time.time() - 300)
    assert begin(old)[0] is None and resources.kept("nobody") == {"big": 22000}
    for n in range(5):
        j, _ = begin(t := task(tmp_path, f"small{n}", "card=4000"))
        if j is None:
            t.update(status="cancelled")
        else:
            assert j.meta["held"] == {"little": 4000}
            live.append(j)
        assert begin(old)[0] is None
        live.pop(0).end("done", {"status": "done"})
    assert begin(old)[0].meta["held"] == {"big": 22000}


@pytest.mark.parametrize("held_meanwhile", [False, True])
def test_store_holds_start_one_that_can_never_start_keeps_nothing(on, tmp_path, held_meanwhile):       # noqa: F811
    setup({"card0": {"capacity": 24000, "unit": "MiB"}})
    old = task(tmp_path, "old", "card0=20000", "docker", at=time.time() - 300)
    if held_meanwhile:                                                          # then 24000 counts until it is free, and 20000 would fit
        start("s", "card0=1000")
    setup({"card0": {"capacity": 16000, "unit": "MiB"}})
    job, why = begin(old)
    assert job is None and old.status() == "queued" and ("held by" if held_meanwhile else "there is less of it than the job wants") in why
    assert resources.kept("nobody") == {}
    young = begin(task(tmp_path, "young", "card0=4000", "docker"))[0]
    assert young.meta["held"] == {"card0": 4000, "docker": 1}
    late = task(tmp_path, "late", "docker")
    assert begin(late)[0] is None and young.id in late.data["queued_reason"]    # it waits for who has it, not for the old one


# --- `Job.status` ------------------------------------------------------------------------------------------------------------
POINTS = [(jobs, "pid_alive", 0), (jobs, "starter_alive", 0), (jobs, "starter_alive", 1), (store_jobs, "again", 0), (store_jobs, "settle", 0),
          (store_jobs, "settle", 1), (store_jobs, "again", 1)]


@pytest.mark.parametrize("in_round", [False, True])
@pytest.mark.parametrize("by", ["the row", "a file"])
@pytest.mark.parametrize("mod, name, after", POINTS, ids=[f"{'after' if a else 'before'} {n}" for _, n, a in POINTS])
def test_store_holds_start_a_starter_that_ends_between_the_steps_is_never_lost(on, monkeypatch, mod, name, after, by, in_round):       # noqa: F811
    p = subprocess.Popen(["sleep", "300"])                                      # the starter
    try:
        j = jobs.new_job("a", "claude", cwd="/w/a", starter_pid=p.pid, starter_start=jobs.proc_start(p.pid))
        j.update(created_ts=0)
        real, done = getattr(mod, name), []

        def ends():
            if done:
                return
            done.append(1)
            if by == "a file":
                jobfind.give_up(j, {"status": "failed", "error": "x"})
            else:                                                               # another process: nothing of this one's memory knows of it
                on.admin("UPDATE jobs SET state = 'failed', ended = now(), version = version + 1 WHERE id = %s RETURNING 1", (j.id,))
            p.kill()
            p.wait()

        def step(*a, **k):
            if not after:
                ends()
            got = real(*a, **k)
            if after:
                ends()
            return got
        with watch_round.one() if in_round else contextlib.nullcontext():
            assert j.status() == "starting"
            with monkeypatch.context() as m:
                m.setattr(mod, name, step)
                got = jobs.Job(j.dir).status()
            assert done and got in ("starting", "failed"), got
            assert jobs.Job(j.dir).status() == "failed"
    finally:
        p.kill()
        p.wait()


def test_store_holds_start_sixty_seconds_without_a_process_is_a_dead_job(on):   # noqa: F811
    j = jobs.new_job("a", "claude", cwd="/w/a", starter_pid=4194000)
    j.update(created_ts=time.time() - 50)
    assert j.status() == "starting"
    j.update(created_ts=time.time() - 61)
    assert j.status() == "lost"
    j.update(starter_pid=os.getpid(), starter_start=jobs.proc_start(os.getpid()))
    assert j.status() == "starting"                                             # beacon's first steps may take longer

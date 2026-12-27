# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 1.2, 2, 3; step 6a): a job is one row of `jobs` with its events and its person, made, read and changed
through `jobs.Job` as with files; a real job (fake claude) runs the same both ways; writers at the same moment lose nothing. Its end:
test_store_jobs_end.py; a server that is away: test_store_jobs_away.py; whole tasks, slots and holds: test_store_jobs_flows.py."""
import json
import os
import subprocess
import sys
import traceback

import pytest

import store_both
import test_ccbridge
from door_case import name_self
from test_store_tasks_core import events, on, table  # noqa: F401  (`on` is a fixture)

from ccbridge import config, jobfind, jobs, store, store_jobs, store_jobstart, store_spool, tasks

CHILD = ("import sys, time\nfrom ccbridge import config, jobs, orch_base, store, store_jobs\norch_base.refuse_inside_worker = lambda: None\n"
         "j = jobs.Job(config.jobs_dir() / %r)\n")


@pytest.fixture(autouse=True)
def clean():
    yield
    store_jobs._own.clear()
    store_jobs._docs.clear()


def child(db, j, code, *argv):
    """A process with the job's id on its command line, as its runner has it."""
    return subprocess.Popen([sys.executable, "-c", CHILD % j.id + code, *argv, j.id], env=db.env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def runs_here(j):
    """This process is the job's runner, as `spawn_runner` and the runner's first step make it."""
    j.p("runner.pid").write_text(f"{os.getpid()}\n")
    name_self(j)
    assert j.own()
    return store_jobs._own[j.id]


def row(db, j, columns="state, ended IS NOT NULL, doc, result"):
    return db.admin(f"SELECT {columns} FROM jobs WHERE id = %s", (j.id,))[0]


class TestStoreJobsRowsRun(store_both.StoreOn, test_ccbridge.TestRun):
    """Real jobs through the commands, with real runners."""
    # these put a stand-in in place of the job, or a PYTHONPATH without the store's client
    test_child_env_drops_ccbridge_from_pythonpath = test_child_env_strips_session_markers_from_the_runner = None
    test_child_env_strips_session_markers_api_keys = None

    def test_the_row_says_all_of_it(self):
        self.cc_done("run", "--cwd", str(self.project), "--prompt", "# Fix a.py\nmake it work")
        j = jobs.resolve()
        state, over, doc, result, pid, start, key = row(self.db, j, "state, ended IS NOT NULL, doc, result, runner_pid, runner_start, spool_key")
        self.assertEqual((state, over, pid), ("done", True, j.runner_pid))
        self.assertTrue(start and len(key) == 32 and doc["child_pid"] == j.child_pid and result == j.result)
        self.assertEqual([e[2] for e in events(self.db) if e[2].startswith("job")],
                         ["job starting: Fix a.py", "job running: Fix a.py", "job ended: done: Fix a.py"])
        self.assertEqual({e[3] for e in events(self.db)}, {"ve"})
        whole = json.dumps([self.db.admin("SELECT to_jsonb(e)::text FROM events e"), j.meta], default=str)
        self.assertNotIn(bytes(key).hex(), whole + j.p("runner.log").read_text())
        self.assertEqual(list((self.home / "spool").glob("*")) if (self.home / "spool").exists() else [], [])


def test_store_jobs_rows_a_new_job_is_a_row_and_no_file(on, tmp_path):
    t = tasks.new_task("Fix the parser", repo=str(tmp_path))
    j = jobs.new_job("work", "beacon", cwd=str(tmp_path), task=t.id, holds=["card", "docker", "card"])
    assert list(j.dir.iterdir()) == []
    assert table(on, "jobs", "id, task_id, kind, state, wants, host, cwd, person, version, ended") == [
        (j.id, t.id, "beacon", "starting", ["card", "docker"], store.host(), os.path.realpath(tmp_path), "ve", 2, None)]
    assert events(on, t)[-1] == ("state", "orchestrator", "job starting: work", "ve")
    m = j.meta
    assert (m["id"], m["kind"], m["title"], m["status"], m["holds"]) == (j.id, "beacon", "work", "starting", ["card", "docker", "card"])
    assert j.known and not jobs.Job(j.dir.parent / "nobody").known and jobs.Job(j.dir.parent / "nobody").meta == {}
    assert j.result is None and j.child_pid is None and j.stop_asked is False
    t.add_job(j)
    assert [x.id for x in t.jobs] == [j.id] and [x.id for x in jobs.all_jobs()] == [j.id]


def test_store_jobs_rows_update_change_and_what_stays_hidden(on, tmp_path):
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    assert j.update(status="running", a=1, bad="x\0\ud800")["a"] == 1
    j.child_pid = 4242
    assert j.child_pid == 4242 and not {"child_pid", "stop_requested"} & set(j.meta)
    m = j.meta
    m["a"] = 99                                                     # a caller's own object
    assert j.meta["a"] == 1 and "\0" not in j.meta["bad"]
    version = row(on, j, "version")
    assert j.change(lambda m: False)["a"] == 1 and row(on, j, "version") == version
    assert j.change(lambda m: m.update(a=2, deep={"x": [1]}))["deep"] == {"x": [1]}
    j.ask_stop()
    assert j.stop_asked and [e[2] for e in events(on)].count("stop asked for: work") == 1
    j.ask_stop()
    assert [e[2] for e in events(on)].count("stop asked for: work") == 1
    with pytest.raises(store.StoreError, match="no job nobody"):
        jobs.Job(j.dir.parent / "nobody").update(a=1)


def test_store_jobs_rows_an_end_is_recorded_once_and_only_lost_gives_way(on, tmp_path):
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    j.end("failed", {"status": "failed", "error": "why"})
    before = row(on, j)
    assert before[:2] == ("failed", True) and before[3] == {"status": "failed", "error": "why"} and j.meta["ended_ts"]
    j.end("stopped", {"status": "stopped"})
    j.update(status="running", note="late")
    assert row(on, j)[:2] == ("failed", True) and row(on, j)[3] == before[3]
    assert j.meta["note"] == "late" and j.meta["ended_ts"] == before[2]["ended_ts"]
    assert [e[2] for e in events(on)].count("job ended: failed: work") == 1


def test_store_jobs_rows_one_live_job_for_each_tree(on, tmp_path):
    a = jobs.new_job("a", "claude", cwd=str(tmp_path), starter_pid=os.getpid(), starter_start=jobs.proc_start(os.getpid()))
    with pytest.raises(store.StoreError, match="another job runs in"):
        jobs.new_job("b", "claude", cwd=str(tmp_path))
    assert [d.name for d in a.dir.parent.iterdir()] == [a.id]       # the refused one leaves no folder
    a.update(starter_pid=4194000, created_ts=0)                     # its starter died before there was a runner
    assert a.status() == "lost"
    b = jobs.new_job("b", "claude", cwd=str(tmp_path))
    assert row(on, a)[:2] == ("lost", True) and row(on, b)[0] == "starting"
    assert "job lost, its runner is gone: a" in [e[2] for e in events(on)]
    b.end("done", {"status": "done"})
    jobs.new_job("c", "claude", cwd=str(tmp_path))


def test_store_jobs_rows_an_error_never_shows_the_row(on, tmp_path, monkeypatch):
    """PostgreSQL's detail is the whole failing row: neither the key nor argv may reach a traceback, which may end in a log."""
    monkeypatch.setattr(store_spool, "new_key", lambda: b"K" * 32)
    m = {"kind": None, "status": "starting", "cwd": str(tmp_path), "argv": ["claude", "PLANTED"]}
    j = jobs.new_job("a", "claude", cwd=str(tmp_path / "x"))
    j.update(argv=["claude", "PLANTED"])
    runs_here(j)
    calls = [lambda: store_jobstart.create(jobs.Job(config.jobs_dir() / "j-new"), m),
             lambda: store.job_writer(j.id).job(lambda tx, row: {"state": None})]
    for call in calls:
        with pytest.raises(store.StoreError) as e:
            call()
        text = "".join(traceback.format_exception(type(e.value), e.value, e.value.__traceback__))
        assert "refused it" in text and "PLANTED" not in text and "4b4b" not in text, text


def test_store_jobs_rows_a_folder_that_went_away_does_not_free_the_id(on, tmp_path, monkeypatch):
    monkeypatch.setattr(jobs.time, "strftime", lambda *a: "20260101-000000")
    a = jobs.new_job("same", "claude")
    a.dir.rmdir()
    b = jobs.new_job("same", "claude")
    assert b.id != a.id and b.dir.is_dir() and not a.dir.exists() and len(table(on, "jobs")) == 2


def test_store_jobs_rows_the_runner_writes_and_the_others_see_it(on, tmp_path):
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    own = runs_here(j)
    j.update(status="running", runner_pid=os.getpid(), a=1)
    j.child_pid = 77
    on.admin("UPDATE jobs SET doc = doc || '{\"other\": 5}', version = version + 1")             # somebody else's field
    j.update(b=2)
    assert j.meta["other"] == 5 and (j.meta["a"], j.meta["b"], j.child_pid) == (1, 2, 77) and own.away is None
    state, over, doc, _ = row(on, j)
    assert (state, over, doc["a"], doc["b"], doc["child_pid"], doc["other"]) == ("running", False, 1, 2, 77, 5)
    assert "status" not in doc


def test_store_jobs_rows_two_writers_at_once_lose_nothing(on, tmp_path):
    j = jobs.new_job("work", "claude", cwd=str(tmp_path), n=0)
    code = "sys.stdin.readline()\nfor i in range(40):\n    j.change(lambda m: m.update(n=m['n'] + 1))\n    j.update(**{sys.argv[1] + str(i): i})\n"
    ps = [child(on, j, code, name) for name in "xy"]
    runs_here(j)
    for p in ps:
        p.stdin.write("go\n")
        p.stdin.flush()
    for i in range(40):                                             # and the runner beside them
        j.update(**{f"z{i}": i})
    for p in ps:
        assert p.communicate(timeout=60)[1] == "" and p.returncode == 0
    doc = row(on, j)[2]
    assert doc["n"] == 80 and all(doc[f"{w}{i}"] == i for w in "xyz" for i in range(40))
    assert row(on, j, "version")[0] == 3 + 2 * 80 + 40              # new, the claim, the runner's name, each change once


def test_store_jobs_rows_stop_and_a_starting_child_see_each_other(on, tmp_path):
    """`stop` writes its request, then reads the pid; the runner writes the pid, then reads the request: one of them sees the other."""
    for i in range(12):
        j = jobs.new_job(f"work {i}", "claude", cwd=str(tmp_path / str(i)))
        p = child(on, j, "j.p('runner.pid').write_text(str(__import__('os').getpid()))\nfrom ccbridge import store_door_switch\nwith store_door_switch.core_thread(): store_jobs.name_runner(j)\nassert j.own()\nprint('up', flush=True)\n"
                         "sys.stdin.readline()\nj.child_pid = 4194000\nprint(j.stop_asked, flush=True)\n")
        assert p.stdout.readline() == "up\n"
        p.stdin.write("go\n")
        p.stdin.flush()
        j.ask_stop()
        pid = j.child_pid
        out, err = p.communicate(timeout=30)
        assert err == "" and (pid == 4194000 or out == "True\n")


def test_store_jobs_rows_a_runner_nobody_named_starts_nothing(on, tmp_path, monkeypatch):
    from ccbridge import store_jobrun
    monkeypatch.setattr(store_jobrun, "START_WAIT", 0.3)
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    assert not j.own() and "starts nothing" in j.p("runner.log").read_text()
    j.p("runner.pid").write_text(f"{os.getpid()}\n")
    name_self(j)
    jobs.Job(j.dir).end("stopped", {"status": "stopped"})
    assert not j.own() and j.id not in store_jobs._own              # over before it began


def test_store_jobs_rows_a_round_sees_its_own_and_others_writes(on, tmp_path):
    from ccbridge import watch_round
    j = jobs.new_job("work", "claude", cwd=str(tmp_path))
    with watch_round.one():
        assert j.meta["status"] == "starting" and j.meta["title"] == "work"
        j.update(a=1)
        assert j.meta["a"] == 1
        on.admin("UPDATE jobs SET doc = doc || '{\"a\": 7}', version = version + 1")
        store_jobs._forget_look()
        assert j.meta["a"] == 7
    assert config.load()["store"] == "on"


def test_store_jobs_rows_another_machines_job_is_not_judged_by_its_pid(on, tmp_path):
    j = jobs.new_job("work", "claude", cwd=str(tmp_path), holds=["card"])
    j.update(status="running", runner_pid=4194000, host="elsewhere", created_ts=0)
    assert j.status() == "running" and jobs.holds_now(j) == ["card"]         # its row counts for the claim too


def test_store_jobs_rows_an_end_inside_a_round_is_never_lost(on, tmp_path):
    """The runner records its end and exits after a round's look: the round reads `done`, for the job it asks about and for those it asked along."""
    from ccbridge import watch_round

    def one(name):
        j = jobs.new_job(name, "claude", cwd=str(tmp_path / name))
        p = child(on, j, "time.sleep(300)")
        j.p("runner.pid").write_text(f"{p.pid}\n")
        j.update(status="running", runner_pid=p.pid)
        return j, p

    def over(j, p, end=True):
        if end:
            on.admin("UPDATE jobs SET state = 'done', ended = now(), version = version + 1 WHERE id = %s", (j.id,))
        p.kill()
        p.wait()
    a, b, c, d = map(one, "abcd")
    store_jobs.LOOK, was = 60, store_jobs.LOOK          # the look stays the round's, however slow this machine is
    try:
        with watch_round.one():
            assert [x[0].status() for x in (a, b, c, d)] == ["running"] * 4
            over(*a)
            over(*d, end=False)
            assert jobs.Job(a[0].dir).status() == "done" and d[0].status() == "lost"
            over(*b)
            over(*c)
            assert [jobs.Job(x[0].dir).status() for x in (b, c, d)] == ["done", "done", "lost"]
    finally:
        store_jobs.LOOK = was
        for _, p in (a, b, c, d):
            p.kill()
            p.wait()


def test_store_jobs_rows_an_end_another_process_takes_in_is_seen(on, tmp_path, monkeypatch):
    """The end waits in the spool while the round asks about another gone job; somebody takes it in before its own turn."""
    from ccbridge import watch_round
    monkeypatch.setattr(store_jobs, "LOOK", 60)
    a, b = (jobs.new_job(n, "claude", cwd=str(tmp_path / n)) for n in "ab")
    for j in (a, b):
        gone = subprocess.Popen(["true"])
        gone.wait()
        j.p("runner.pid").write_text(f"{gone.pid}\n")
        j.update(status="running", created_ts=0)
    key = bytes(row(on, b, "spool_key")[0])
    with watch_round.one():
        assert b.meta["status"] == "running"
        with monkeypatch.context() as m:
            m.setattr(store_jobs, "_take_in", lambda: False)
            store_spool.Spool(b.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": {"status": "done"}})
            assert a.status() == "lost"
        store_spool.take()                              # another process: this round's look stays as it is
        assert b.status() == "done"


@pytest.mark.parametrize("before, given_up", [("a lost job", False), ("itself", False), ("a lost job", True)])
def test_store_jobs_rows_a_start_that_fails_inside_a_round_is_never_lost(on, tmp_path, monkeypatch, before, given_up):
    """No runner yet: the starter records `failed` and exits after the round asked about a gone job, or about this one. Or it gave the start up
    before and lives on, and another process takes its file in after that."""
    from ccbridge import watch_round
    monkeypatch.setattr(store_jobs, "LOOK", 60)
    gone = subprocess.Popen(["true"])
    gone.wait()
    lost = jobs.new_job("lost", "claude", cwd=str(tmp_path / "lost"))
    lost.p("runner.pid").write_text(f"{gone.pid}\n")
    lost.update(status="running", created_ts=0)
    p = subprocess.Popen(["sleep", "300"])              # the starter
    try:
        j = jobs.new_job("a", "claude", cwd=str(tmp_path / "a"), starter_pid=p.pid, starter_start=jobs.proc_start(p.pid))
        j.update(created_ts=0)
        with watch_round.one():
            assert len(jobs.all_jobs()) == 2            # the round's look
            if given_up:
                jobfind.give_up(j, {"status": "failed", "error": "x"})
            if before == "itself":
                assert j.status() == "starting"
            else:
                assert lost.status() == "lost"
            on.admin("UPDATE jobs SET state = 'failed', ended = now(), version = version + 1 WHERE id = %s", (j.id,))
            if given_up:
                j.p(jobs.GIVEN_UP).unlink()
            else:
                p.kill()
                p.wait()
            assert jobs.Job(j.dir).status() == "failed"
    finally:
        p.kill()
        p.wait()


def test_store_jobs_rows_a_runner_that_dies_after_the_spool_was_listed_is_never_lost(on, tmp_path, monkeypatch):
    """The round asks about `a`; `b`'s runner writes its signed end and dies right after each listing of the spool; another process takes it in."""
    from ccbridge import watch_round
    monkeypatch.setattr(store_jobs, "LOOK", 60)
    gone = subprocess.Popen(["true"])
    gone.wait()
    a, b = (jobs.new_job(n, "claude", cwd=str(tmp_path / n)) for n in "ab")
    p = child(on, b, "time.sleep(300)")
    a.p("runner.pid").write_text(f"{gone.pid}\n")
    b.p("runner.pid").write_text(f"{p.pid}\n")
    for j in (a, b):
        j.update(status="running", created_ts=0)
    key, real, calls = bytes(row(on, b, "spool_key")[0]), store_spool.jobs_waiting, []

    def listing():
        got = real()
        calls.append(1)
        if len(calls) == 2:                             # 1: `settle` of a; 2: `_gone`
            store_spool.Spool(b.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": {"status": "done"}})
            p.kill()
            p.wait()
        return got
    try:
        with watch_round.one():
            assert b.status() == "running"
            with monkeypatch.context() as m:
                m.setattr(store_spool, "jobs_waiting", listing)
                assert a.status() == "lost" and len(calls) == 2
            store_spool.take()                          # another process: this round's look stays as it is
            assert jobs.Job(b.dir).status() == "done"
    finally:
        p.kill()
        p.wait()

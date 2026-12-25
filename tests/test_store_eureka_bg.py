# -*- coding: utf-8 -*-
"""REQ background runs with config `store` "on" (docs/design/STORE.md 1.4, step 7a): the tests of the file code once more, their records in
`bg_runs`; then what only the store has: a process started outside every transaction, a start that dies half way."""
import os
import time

import pytest

import store_both
import store_cluster
from test_stopall import env as files_env  # noqa: F401 - the fixture
from test_req_bg import (bgenv, start, state, wait_for, test_cli_start_prints_log_paths_and_list_reads, test_escape_a_runs_child_is_refused_by_refuse_inside_worker,  # noqa: F401
                         test_escape_daemonized_child_setsid_reparented_still_refused, test_escape_fully_detached_child_refused,
                         test_escape_scrubbed_env_child_still_refused, test_exit_code_recorded_list_shows_ended_and_one_watch_line,
                         test_list_gone_and_could_not_look, test_pause_by_its_eureka_and_ended_not_written_for_a_paused_run,
                         test_pause_kills_the_tree_and_resume_starts_again_from_the_record, test_pause_logged_in_history_log_tab_and_one_watch_line_each,
                         test_pause_resume_stop_refused_for_worker_other_owner_and_other_eureka, test_pause_signals_only_a_pid_whose_start_time_matches,
                         test_refused_by_the_gate_for_another_owners_eureka, test_resume_every_run_skips_a_stopped_one_and_resumes_the_paused,
                         test_resume_or_start_during_pause_never_leaves_untracked_process, test_sandbox_fail_closed_start_and_resume_refused,
                         test_start_detached_own_session_no_launchd_output_readable, test_start_refused_unless_its_own_eureka_and_working,
                         test_start_refuses_a_name_already_running, test_stop_is_final_and_resume_refused,
                         test_stopall_never_lists_a_run_as_an_anonymous_proc, test_stopall_stops_through_the_record_and_restart_all_starts_exactly_one,
                         test_unseen_start_time_never_signals_by_pid_alone)

from timing_gate import sitecustomize

from ccbridge import config, eureka_store as store, jobs, orch_reqbg, reqbg_proc, store_tasks
from ccbridge.orch_base import OrchestratorError


@pytest.fixture
def env(files_env, monkeypatch):  # noqa: F811
    home = config.home()
    with store_both.setting("store", home):
        # the wrapper is a process of its own; the client comes to it on a way the environment of a run does not let through
        more = {sitecustomize.STORE_ENV: store_cluster.client(), "PYTHONPATH": os.pathsep.join([sitecustomize.HERE, str(store_cluster.ROOT)])}
        real = reqbg_proc.spawn
        monkeypatch.setattr(reqbg_proc, "spawn", lambda rid, name, token, argv, cwd, e, *out: real(rid, name, token, argv, cwd, dict(e, **more), *out))
        yield files_env
        assert store_both.eureka_files(home) == []


# --- only the store ----------------------------------------------------------------------------------------------------
def test_store_eureka_bg_no_transaction_is_open_while_a_process_starts_or_is_looked_at(bgenv, monkeypatch):
    seen = []
    for name in ("spawn", "table", "preflight"):
        real = getattr(reqbg_proc, name)
        monkeypatch.setattr(reqbg_proc, name, lambda *a, _real=real, _name=name: (seen.append((_name, store_tasks._now.tx is None)), _real(*a))[1])
    rid = bgenv.req()
    start(bgenv, rid, "r", "sleep 30")
    assert ("spawn", True) in seen and orch_reqbg.control(rid, "pause", "r", why="a test of the store")[0][1] == "paused"
    assert orch_reqbg.control(rid, "resume", "r", why="a test of the store")[0][1].startswith("running (pid ")
    assert orch_reqbg.control(rid, "stop", "r", why="a test of the store")[0][1] == "stopped"
    assert {ok for _n, ok in seen} == {True} and len([n for n, _ in seen if n == "spawn"]) == 2


def test_store_eureka_bg_a_process_that_cannot_be_started_leaves_no_running_record(bgenv, monkeypatch):
    rid = bgenv.req()
    start(bgenv, rid, "old", "sleep 30")
    orch_reqbg.control(rid, "pause", "old", why="a test of the store")
    before = store.read_bg(rid)["old"]

    def broken(*a):
        raise OSError("no more processes")
    monkeypatch.setattr(reqbg_proc, "spawn", broken)
    with pytest.raises(OSError):
        start(bgenv, rid, "new", "sleep 30")
    rec = store.read_bg(rid)["new"]
    assert (rec["state"], rec["exit"], rec["pid"]) == ("ended", 127, None) and "could not be started" in rec["why"]
    assert "not resumed" not in before and _resume_fails(rid) and store.read_bg(rid)["old"] == before


def _resume_fails(rid):
    try:
        out = orch_reqbg.control(rid, "resume", "old", why="a test of the store")
    except OSError:
        return True
    return "not resumed" in out[0][1]


def test_store_eureka_bg_ccbridge_died_between_the_record_and_the_process(bgenv):
    """The record says running, no process ever had its token: the list says gone, and the same name starts again."""
    rid = bgenv.req()
    store.update_bg(rid, lambda runs: runs.update(r={"name": "r", "state": "running", "pid": None, "start": None, "token": "t", "argv": ["/bin/true"], "cwd": "/",
                                                     "out": "/dev/null", "err": "/dev/null", "runs": 1, "seq": 1, "events": [], "started_at": jobs.now_iso()}))
    assert orch_reqbg.state_of(store.read_bg(rid)["r"], reqbg_proc.table()) == "gone"
    store.update_bg(rid, lambda runs: runs["r"].update(started_ts=time.time() - orch_reqbg.STARTING_S - 1))
    assert orch_reqbg.listing(rid)[0]["state"] == "gone"
    start(bgenv, rid, "r", "exit 3")
    assert wait_for(lambda: state(rid, "r") == "ended") and store.read_bg(rid)["r"]["exit"] == 3


def test_store_eureka_bg_a_wrapper_whose_record_is_no_longer_its_own_runs_nothing(bgenv, tmp_path):
    """Stopped (or started again) before the wrapper came to its record: the program never starts."""
    rid, mark = bgenv.req(), bgenv.repo / "ran"
    start(bgenv, rid, "r", "exit 0")
    assert wait_for(lambda: state(rid, "r") == "ended")
    store.update_bg(rid, lambda runs: runs["r"].update(state="stopped"))
    rec = store.read_bg(rid)["r"]
    pid, _ = reqbg_proc.spawn(rid, "r", rec["token"], ["/usr/bin/touch", str(mark)], str(bgenv.repo), {}, rec["out"], rec["err"])
    assert wait_for(lambda: "not this start's any more" in open(rec["err"], encoding="utf-8").read())
    assert store.read_bg(rid)["r"] == rec and not mark.exists() and pid


@pytest.mark.parametrize("state, no", [("running", False), ("pausing", False), ("stopping", False), ("stopped", True), ("paused", True), ("ended", True)])
def test_store_eureka_bg_a_wrapper_gives_up_only_when_its_record_is_final(bgenv, state, no):  # noqa: F811
    """Stopped a moment after its start: who stops it ends the process, as with files; the wrapper does not run away from it."""
    rid = bgenv.req()
    store.update_bg(rid, lambda runs: runs.update(r={"name": "r", "state": state, "token": "t", "pid": None, "start": None}))
    assert bool(reqbg_proc._own_start(rid, "r", "t")) is no and reqbg_proc._own_start(rid, "r", "other")
    assert store.read_bg(rid)["r"]["pid"] == (None if no else os.getpid())


def test_store_eureka_bg_a_run_itself_writes_no_record(bgenv, monkeypatch):
    """The wrapper may write how its run ended; whoever carries a run's mark may not, not even by the wrapper's own door."""
    from ccbridge import orch_base, store_eureka
    rid = bgenv.req()
    monkeypatch.setenv(orch_base.REQBG_VAR, f"{rid}/r")
    with pytest.raises(OrchestratorError, match="refused"):
        store_eureka.as_wrapper()
    with pytest.raises(OrchestratorError):
        store.update_bg(rid, lambda runs: runs.update(r={"state": "running"}))
    assert store.read_bg(rid) == {}


def test_store_eureka_bg_a_start_never_erases_the_wrappers_start_time(bgenv, monkeypatch):
    """`ps` fails for the starter only, and the wrapper writes its record while the starter still tries."""
    rid = bgenv.req()
    real = reqbg_proc.spawn

    def spawn(*a):
        pid, _start = real(*a)
        assert wait_for(lambda: store.read_bg(rid)["r"].get("start"))
        return pid, None
    monkeypatch.setattr(reqbg_proc, "spawn", spawn)
    got = start(bgenv, rid, "r", "sleep 30")
    rec = store.read_bg(rid)["r"]
    assert rec["pid"] == got["pid"] and rec["start"] == reqbg_proc.table()[rec["pid"]][2]
    assert orch_reqbg.listing(rid)[0]["state"] == "running"
    assert orch_reqbg.control(rid, "stop", "r", why="a test of the store") == [("r", "stopped")]


def test_store_eureka_bg_a_run_being_started_is_not_gone(bgenv, monkeypatch):
    """Between the record and its pid no reader calls the run dead: not the list, not what wakes a sleeping Eureka."""
    from ccbridge import eureka_sleep
    rid = bgenv.req()
    start(bgenv, rid, "r", "sleep 30")
    orch_reqbg.control(rid, "pause", "r", why="a test of the store")
    seen, real = [], reqbg_proc.spawn

    def spawn(*a):
        out, sure = eureka_sleep.present(config.load(), store.read_req(rid))
        seen.append((orch_reqbg.listing(rid)[0]["state"], [k for k in out if k.endswith(":gone")], sure))
        return real(*a)
    monkeypatch.setattr(reqbg_proc, "spawn", spawn)
    orch_reqbg.control(rid, "resume", "r", why="a test of the store")
    assert seen == [("could not look", [], False)] and orch_reqbg.listing(rid)[0]["state"] == "running"
    orch_reqbg.control(rid, "stop", "r", why="a test of the store")


@pytest.mark.parametrize("first", ["starter", "wrapper"])
def test_store_eureka_bg_the_event_of_a_resume_has_its_pid(bgenv, first, monkeypatch):
    rid = bgenv.req()
    start(bgenv, rid, "r", "sleep 30")
    orch_reqbg.control(rid, "pause", "r", why="a test of the store")
    real = reqbg_proc.spawn

    def spawn(*a):
        got = real(*a)
        assert first == "starter" or wait_for(lambda: store.read_bg(rid)["r"].get("pid"))
        return got
    monkeypatch.setattr(reqbg_proc, "spawn", spawn)
    orch_reqbg.control(rid, "resume", "r", why="a test of the store")
    rec = store.read_bg(rid)["r"]
    assert [(e["what"], e.get("pid")) for e in rec["events"]] == [("start", None), ("pause", None), ("resume", rec["pid"])] and rec["pid"]
    orch_reqbg.control(rid, "stop", "r", why="a test of the store")

# -*- coding: utf-8 -*-
"""With store=off `ccbridge log` and ccbridge's own writers keep only a line that somebody reads (needs-ve, milestone: the overview
feed). Each other line is dropped, and what it said is still where docs/design/STORE.md 2.1 says: one test per kind of writer.
(store=on, `--done`: tests/test_store_intake.py.)"""
import json
import time

import pytest

from ccbridge import (bootinfo, cli, config, eureka_sched, eureka_store, jobs, logs, mergeq, orch_headsup, orch_plans, orch_reqbg,
                      overview_feed, pause, pause_ollama, recover, stopall, tasks)
from test_stopall import FakeParts, env  # noqa: F401  (the fixture)

REAL_LOG = stopall._log                 # `env` replaces it by a list


@pytest.fixture
def quiet(env, monkeypatch):  # noqa: F811
    """A scratch home where every writer is real; `.dropped` = the lines given to `logs.write`; at the end none is in a file."""
    monkeypatch.setattr(stopall, "_log", REAL_LOG)
    env["dropped"], write = [], logs.write

    def spy(message, *a, **kw):
        got = write(message, *a, **kw)
        env["dropped"].append((message, got))
        return got
    monkeypatch.setattr(logs, "write", spy)
    yield env
    assert env["dropped"] and all(got is None for _, got in env["dropped"]), env["dropped"]
    assert not logs.root().exists()


def test_store_log_quiet_the_kept_kinds_reach_their_reader(env):  # noqa: F811
    repo = str(env["repo"])
    for kind in logs.KINDS:
        assert cli.main(["log", "--repo", repo, "--kind", kind, f"A line of kind {kind}"]) == 0
    assert cli.main(["log", "--repo", repo, "A line of no kind"]) == 0
    [day] = logs.root().glob("*/*.jsonl")
    assert [json.loads(x)["kind"] for x in day.read_text().splitlines()] == ["milestone", "needs-ve"]
    seen = json.dumps(overview_feed.build(time.time(), config.load())["events"])
    assert "A line of kind needs-ve" in seen and "A line of kind milestone" in seen


def test_store_log_quiet_a_plans_line_is_in_its_decisions(quiet):
    p = tasks.new_task("a plan", repo=str(quiet["repo"]), mode="plan", status="active")
    orch_plans.plan_priority(p.id, "high", "Ve: this plan goes first")
    assert "priority normal -> high" in p.read("decisions.md") and tasks.resolve(p.id).data["priority"] == "high"


def test_store_log_quiet_a_merge_line_is_in_the_queues_events_log(quiet):
    mergeq.ff_finished("proj", "b1", {"branch": "main", "head": "0" * 40, "repo": str(quiet["repo"])}, ["t1"])
    assert f"b1: {mergeq.FF_DONE} (t1)" in (mergeq.qdir("proj") / "events.log").read_text()


def test_store_log_quiet_a_background_runs_line_is_in_the_requests_history(quiet):
    with eureka_store.reqs_lock():
        rid = eureka_store.next_id("req")
        eureka_store.create_req({"id": rid, "repo": str(quiet["repo"]), "state": "working", "history": [], "created": jobs.now_iso()})
    orch_reqbg.after(rid, "bench", "pause", "ve", why="the game")
    [h] = eureka_store.read_req(rid)["history"]
    assert (h["bg"], h["run"], h["by"], h["why"]) == ("pause", "bench", "ve", "the game")


def test_store_log_quiet_a_stop_and_a_restart_are_in_the_state_files(quiet, monkeypatch):
    stopall._stop_now(FakeParts(), config.load(), "ve", stopall.read())
    d = stopall.read()
    assert d["stopped"]["jobs"] and any("kali-2" in e for e in d["errors"])
    monkeypatch.setattr(recover, "_notify", lambda cfg, text: None)
    said = recover._record(config.load(), 1_765_000_000, {"t1": {"task": "t1", "lost_job": "j1", "result": "capped"}})
    assert "1 capped" in said[0] and bootinfo.read()["recover"]["jobs"][0]["result"] == "capped"       # also what the pass prints


def test_store_log_quiet_a_pauses_line_is_in_the_pause_file(quiet, monkeypatch):
    monkeypatch.setattr(stopall, "_parts", lambda: FakeParts(found={"jobs": [], "panes": [], "merge": [], "vms": [], "bg": []}))
    monkeypatch.setattr(pause_ollama, "nudge", lambda *a, **kw: None)
    pause.pause("ve")
    d = pause.read()
    assert d["paused"] is True and d["by"] == "ve" and any("Pause by ve" in m for m, _ in quiet["dropped"])


def test_store_log_quiet_a_models_line_is_what_its_process_prints(quiet):
    models, out = {"m:1b": {"n": 1, "since": 0, "asked": {"size": 1 << 30}}}, []
    pause_ollama._settle(config.load(), models, {}, "the game", {}, out)
    assert out == [quiet["dropped"][0][0]] and "Memory freed for the game" in out[0]


def test_store_log_quiet_an_eurekas_wait_is_in_its_state_file(quiet):
    (config.home() / "eureka").mkdir(parents=True)
    rp = str(quiet["repo"])
    eureka_sched._note_waits({(rp, None): ("memory is short", "memory")}, None)
    assert jobs.read_json(config.home() / "eureka" / "sched.json", {}) == {rp + "#": "memory"}


def test_store_log_quiet_a_failed_heads_up_round_is_said_on_stderr(quiet, monkeypatch, capsys):
    def boom(cfg, now):
        raise RuntimeError("no such thread")
    monkeypatch.setattr(orch_headsup, "_locked_round", boom)
    monkeypatch.chdir(quiet["repo"])
    assert orch_headsup.step({"heads_up": True}) == 0
    assert "skipped a round after an error: RuntimeError: no such thread" in capsys.readouterr().err


def test_store_log_quiet_a_restart_without_network_is_said(quiet, monkeypatch):
    told = []
    monkeypatch.setattr(recover, "_net", lambda cfg: False)
    monkeypatch.setattr(recover, "_notify", lambda cfg, text: told.append(text))
    said = recover._pass(config.load(), 1_765_000_000, "boot")          # printed into recover.log
    assert told == [quiet["dropped"][0][0]] and said == [f"recover: {told[0]}"]
    assert "the network is still down" in told[0] and "next tick / watch" in told[0]

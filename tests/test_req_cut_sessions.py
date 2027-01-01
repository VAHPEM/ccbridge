# -*- coding: utf-8 -*-
"""A session ccbridge itself cut off (a pause, Stop all, a machine restart) is no used session of its REQ, its dollars are
(`jobtokens.mark_cut` / `tally`). Keywords: `counted` (what counts), `starts_again` (after a pause, also an entry listed
before the mark existed, and beacon's cap), `status_says_why` (`pause status` / `off`), `same_number` (board, `req show`,
refusal). Hermetic: scratch CCBRIDGE_HOME, fake jobs and runners (test_pause's World, test_recover_pass's env)."""
import json
import os
import time

import pytest

from ccbridge import (bootinfo, cli, config, eureka_store as store, jobs, jobtokens, orch_reqtasks, orchestrator, pause,
                      pause_step, recover, stopall, stopall_parts as sp, webeureka)
from ccbridge.orch_base import OrchestratorError
from test_pause import w  # noqa: F401  (a fixture)
from test_recover_pass import env as renv, lost, task as rtask  # noqa: F401  (a fixture)
from test_stopall import env  # noqa: F401  (a fixture `w` needs)

RID = "REQ-1"
STAMP = [0]


def req(repo, sessions=6, usd=20.0, rid=RID):
    d = store.req_dir(rid)
    d.mkdir(parents=True, exist_ok=True)
    jobs.write_json(d / "req.json", {
        "id": rid, "repo": os.path.realpath(str(repo)), "kind": "discovery", "state": "working", "question": "q?",
        "decision": "d", "base": "abc", "created": jobs.now_iso(), "updated": jobs.now_iso(), "history": [],
        "budget": {"sessions": sessions, "usd": usd}})
    return rid


def session(run, sid, cost=None, at=None, **result):
    """One session file as beacon names them; `cost` None: no result event (cut, or it runs)."""
    STAMP[0] += 1
    d = os.path.join(str(run), "sessions")
    os.makedirs(d, exist_ok=True)
    at = time.time() if at is None else at
    name = time.strftime("%Y%m%d-%H%M%S", time.localtime(at)) + f"-77-{STAMP[0]:03d}.jsonl"
    rows = [{"type": "system", "subtype": "init", "session_id": sid}]
    if cost is not None:
        rows.append(dict({"type": "result", "session_id": sid, "is_error": False, "total_cost_usd": cost}, **result))
    with open(os.path.join(d, name), "w") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))
    return name


def spent(j, **own):
    """result.json as the runner writes it for an interrupted job (measured: cost_usd 0, the dollars in `usage`)."""
    by = {"sid:" + k: v for k, v in own.items()}
    jobs.write_json(j.p("result.json"), {"status": "stopped", "why": "interrupted", "cost_usd": 0, "usage": {
        "input": 5, "usd": sum(own.values()), "sessions": len(own), "usd_by_session": by, "usd_own_by_session": by}})


@pytest.fixture
def q(w, monkeypatch):  # noqa: F811
    """test_pause's World with a REQ and jobs whose stop leaves what the real one does."""
    monkeypatch.setattr(bootinfo, "boot_ts", lambda: time.time() - 86400)
    req(w.repo)
    w.own = {}

    def stop(j):
        w.stops.append(j.id)
        j.p("stop.requested").write_text("now\n")
        spent(j, **w.own.get(j.id, {}))
        j.update(status="stopped", ended_ts=time.time())
    monkeypatch.setattr(jobs, "stop", stop)
    return w


def arm(w, *before):  # noqa: F811
    """A running `--req` task; its run has the ended sessions `before` (their costs) from earlier jobs."""
    t, j = w.task("arm")
    t.update(req=RID)
    run = t.data["beacon_run"]
    for i, c in enumerate(before):
        session(run, f"old{i}", c, at=time.time() - 9000 + i)
    j.update(started_ts=time.time() - 60, beacon_run=run, **{jobtokens.BEFORE_KEY: jobtokens.session_names(run)})
    return t, j


def used():
    """The CLI's numbers, checked against the board's."""
    u = orch_reqtasks.usage(RID)
    row = [r for r in webeureka.eureka_doc("")["reqs"] if r["id"] == RID][0]
    assert row["usage"]["sessions"] == u["sessions"] and row["usage"]["usd"] == pytest.approx(u["usd"])
    return u["sessions"], pytest.approx(u["usd"])


def mark(j):
    return j.meta.get(jobtokens.CUT_KEY)


# --- what is counted ----------------------------------------------------------------------------------------------------
def test_pause_cut_session_not_counted_its_dollars_are(q):
    t, j = arm(q, 2.0)
    name = session(t.data["beacon_run"], "S", None)
    q.own[j.id] = {"S": 0.75}
    assert used() == (2, 2.0)                                              # it runs: a session like any other
    pause.pause("cli")
    assert used() == (1, 2.75)
    assert mark(j)["file"] == name and mark(j)["by"] == "a pause"


def test_stop_all_cut_session_not_counted(q):
    t, j = arm(q, 2.0)
    session(t.data["beacon_run"], "S", None)
    q.own[j.id] = {"S": 0.5}
    stopall._update(lambda d: d.update(state="stopping"))
    got, errors = sp.stop_everything(config.load(), only="jobs")
    assert [x["job"] for x in got["jobs"]] == [j.id] and errors == []
    assert used() == (1, 2.5) and mark(j)["by"] == "Stop all"


def test_two_sessions_of_one_job_only_the_cut_one_is_not_counted(q):
    t, j = arm(q)
    run = t.data["beacon_run"]
    session(run, "A", 1.0, at=time.time() - 50)
    session(run, "B", None)
    q.own[j.id] = {"A": 1.0, "B": 0.25}
    pause.pause("cli")
    assert used() == (1, 1.25)


def test_an_earlier_session_without_result_is_still_counted(q):
    t, j = arm(q)
    run = t.data["beacon_run"]
    session(run, "crashed", None, at=time.time() - 50)
    session(run, "B", None)
    pause.pause("cli")
    assert used()[0] == 1


def test_session_that_still_ended_normally_is_counted(q):
    t, j = arm(q)
    session(t.data["beacon_run"], "A", 1.0)                                # its result came within the stop's grace time
    q.own[j.id] = {"A": 1.0}
    pause.pause("cli")
    assert used() == (1, 1.0) and mark(j) is None


def test_ended_session_stays_counted_when_its_result_is_removed_later(q):
    t, j = arm(q, 1.0)
    path = os.path.join(t.data["beacon_run"], "sessions", session(t.data["beacon_run"], "A", 2.0))
    q.own[j.id] = {"A": 2.0}
    pause.pause("cli")
    assert used() == (2, 3.0)
    with open(path) as f:
        rows = [ln for ln in f if json.loads(ln).get("type") != "result"]
    with open(path, "w") as f:                                             # what a later session of the run can do
        f.writelines(rows)
    assert used()[0] == 2


@pytest.mark.parametrize("end", ["plain stop", "crash", "killed from outside", "limit", "normal"])
def test_other_ends_are_counted_as_before(q, end):
    t, j = arm(q, 1.0)
    run = t.data["beacon_run"]
    if end == "limit":
        session(run, "S", 0.1, is_error=True, api_error_status=429, result="rate_limit")
    else:
        session(run, "S", 0.5 if end == "normal" else None)
    if end == "plain stop":
        jobs.stop(j)
    else:
        j.update(status={"normal": "done", "killed from outside": "stopped"}.get(end, "failed"), ended_ts=time.time())
    was = used()
    assert was[0] == (1 if end == "limit" else 2)
    pause.pause("cli")
    pause.resume("cli")                                                    # it ended before: nothing of the pause's
    if end != "plain stop":
        jobtokens.mark_cut(j, "x")                                         # asked for a job nobody cut: refused
    assert used() == was and mark(j) is None


def test_restart_lost_session_not_counted_also_when_nobody_resumes_it(renv):  # noqa: F811
    renv["boot"] = time.time() - 100
    req(renv["repo"])
    made = []
    for held in (False, True):
        t = rtask(renv, "a", req=RID, beacon_run=str(renv["tmp"] / f"run{held}"))
        if held:
            t.update(needs_ve="which one?")
        j = lost(renv, t, beacon_run=t.data["beacon_run"])
        j.update(**{jobtokens.BEFORE_KEY: []})
        session(t.data["beacon_run"], "A", 1.0, at=renv["boot"] - 300)
        session(t.data["beacon_run"], "B", None, at=renv["boot"] - 200)
        made.append(j)
    assert used() == (4, 2.0)
    recover.run(renv["cfg"], "cli", dry_run=True)
    assert used() == (4, 2.0)                                              # a dry run writes nothing
    recover.run(renv["cfg"], "cli")
    assert used() == (2, 2.0) and [mark(j)["by"] for j in made] == ["a machine restart"] * 2


def by_hand(renv, sessions=6, **cfg):  # noqa: F811
    """A `--req` task whose only session the restart cut; no recovery pass has run."""
    renv["boot"] = time.time() - 100
    renv["cfg"].update(cfg)
    req(renv["repo"], sessions=sessions)
    t = rtask(renv, "a", req=RID, beacon_run=str(renv["tmp"] / "run"))
    j = lost(renv, t, beacon_run=t.data["beacon_run"])
    j.update(**{jobtokens.BEFORE_KEY: []})
    session(t.data["beacon_run"], "S", None, at=renv["boot"] - 200)
    return t, j


@pytest.mark.parametrize("case", ["before the pass", "the pass is off", "interrupted by the shutdown"])
def test_restart_lost_session_not_counted_when_continued_by_hand(renv, case):  # noqa: F811
    t, j = by_hand(renv, sessions=1, recover_after_boot=case != "the pass is off")
    if case == "interrupted by the shutdown":
        spent(j, S=0.5)
        j.update(status="stopped", ended_ts=renv["boot"] - 5)
    if case == "the pass is off":
        recover.run(renv["cfg"], "cli")
    assert used()[0] == 1
    orchestrator.continue_task(t, renv["cfg"], window=False)
    recover.run(renv["cfg"], "cli")                                        # too late: the last job is the new one
    assert len(renv["starts"]) == 1 and used()[0] == 0 and mark(j)["by"] == "a machine restart"


def test_restart_lost_session_not_counted_for_another_new_task(renv):  # noqa: F811
    _t, j = by_hand(renv, sessions=1)
    out = orch_reqtasks.on_create(renv["cfg"], req=RID, repo=str(renv["repo"]))
    assert out["req_id"] == RID and "budget_sessions=1" in out["sets"] and mark(j)


@pytest.mark.parametrize("end", ["plain stop", "crash", "killed long before the boot"])
def test_other_ends_before_a_restart_are_counted_when_continued_by_hand(renv, end):  # noqa: F811
    t, j = by_hand(renv, sessions=1)
    if end == "plain stop":
        j.p("stop.requested").write_text("now\n")
    spent(j, S=0.5)
    if end == "crash":
        jobs.write_json(j.p("result.json"), dict(jobs.read_json(j.p("result.json"), {}), status="failed", why="crash"))
    j.update(status="failed" if end == "crash" else "stopped",
             ended_ts=renv["boot"] - (2000 if end.startswith("killed") else 5))
    with pytest.raises(OrchestratorError, match="exhausted"):
        orchestrator.continue_task(t, renv["cfg"], window=False)
    assert renv["starts"] == [] and used()[0] == 1 and mark(j) is None


def test_lost_without_a_restart_is_counted(renv):  # noqa: F811
    req(renv["repo"])
    t = rtask(renv, "a", req=RID, beacon_run=str(renv["tmp"] / "run"))
    j = lost(renv, t, ago=-600.0, beacon_run=t.data["beacon_run"])         # started after the boot: killed from outside
    j.update(**{jobtokens.BEFORE_KEY: []})
    session(t.data["beacon_run"], "A", None)
    recover.run(renv["cfg"], "cli")
    jobtokens.mark_cut(j, "x")
    assert used()[0] == 1 and mark(j) is None


def test_a_workers_fake_mark_changes_nothing_counted(q):
    t, j = arm(q, 1.0, 1.0)
    run = t.data["beacon_run"]
    name = session(run, "S", None)
    fake = {jobtokens.CUT_KEY: {"file": name, "usd": 0, "by": "a pause", "at": "now"}, "file": name}
    for p in (os.path.join(run, "meta.json"), os.path.join(run, "sessions", "meta.json"),
              os.path.join(run, "sessions", "cut_session.json"), os.path.join(t.data["workdir"], "meta.json")):
        with open(p, "w") as f:
            json.dump(fake, f)
    with open(os.path.join(run, "sessions", name), "a") as f:
        f.write(json.dumps(dict(fake, type="system")) + "\n")
    with open(os.path.join(run, "stop.requested"), "w") as f:
        f.write("now\n")
    j.update(status="failed", ended_ts=time.time())
    assert used() == (3, 2.0)
    jobtokens.mark_cut(j, "x")
    assert used() == (3, 2.0)


def test_a_session_file_a_worker_adds_frees_none_of_the_counted(q):
    t, j = arm(q, 1.0)
    run = t.data["beacon_run"]
    session(run, "S", None)
    session(run, "fake", None, at=time.time() + 2)                         # newer than the real one: frees only itself
    pause.pause("cli")
    assert used()[0] == 2


def test_cut_dollars_counted_once_when_resumed_inside_the_job(q):
    t, j = arm(q)
    run = t.data["beacon_run"]
    session(run, "S", 1.0, at=time.time() - 50)
    session(run, "S", None)                                                # --resume of S, cut
    q.own[j.id] = {"S": 1.4}                                               # the job's own spend on S, both files
    pause.pause("cli")
    assert used() == (1, 1.4)


# --- after the pause ----------------------------------------------------------------------------------------------------
def old_entry(w, t, j, **own):  # noqa: F811
    """The live case of 19 Dec 2026: cut, listed and refused once before this change: no mark on the job."""
    j.p("stop.requested").write_text("2026-12-19T13:00:02+0700\n")
    spent(j, **own)
    j.update(status="stopped", ended_ts=time.time())
    now = w.env["t"][0]
    pause.update(lambda d: d.update(seq=4, owed=False, stopped=dict(d["stopped"], jobs=[{
        "item": {"job": j.id, "task": t.id}, "name": "arm", "n": 4, "starting": None, "next_ts": now + 200,
        "why": f"OrchestratorError: the budget of {RID} is exhausted (sessions 6/6 usd 14.84/20.00)"}])))
    assert mark(j) is None


def test_starts_again_after_a_pause_at_the_last_session(q):
    t, j = arm(q, *[1.0] * 5)
    session(t.data["beacon_run"], "S", None)
    q.own[j.id] = {"S": 0.5}
    assert orch_reqtasks.exhausted(store.read_req(RID))
    pause.pause("cli")
    res = pause.resume("cli")
    assert q.ids() == [t.id] and res["errors"] == [] and res["waiting"] == []


@pytest.mark.parametrize("by", ["pause off", "the automatic retry"])
def test_starts_again_an_entry_listed_before_this_change(q, by):
    t, j = arm(q, *[2.5] * 5)
    session(t.data["beacon_run"], "S", None)
    old_entry(q, t, j, S=0.97)
    if by == "pause off":
        res = pause.resume("cli")
        assert res["errors"] == [] and res["waiting"] == []
    else:
        pause_step.step()
        assert q.ids() == []                                               # not due yet
        q.env["t"][0] += 201
        pause_step.step()
    assert q.ids() == [t.id] and used() == (5, 13.47)
    assert pause.read()["stopped"]["jobs"] == []
    assert "budget_sessions=7" in t.data["sets"]                           # beacon counts 6 files: room for one


def test_starts_again_with_room_in_beacons_own_cap(q):
    t, j = arm(q, *[1.0] * 4)
    session(t.data["beacon_run"], "S", None)
    q.own[j.id] = {"S": 0.5}
    pause.pause("cli")
    # beacon: 5 files so far + the 2 the REQ has left; dollars: 4 reported + (20 - 4.5) left
    assert orch_reqtasks.start_caps(t, t.data) == (7, "19.5")
    pause.resume("cli")
    assert q.ids() == [t.id] and t.data["req_caps"] == {"sessions": 7, "usd": 19.5}
    u, _ = q.task("arm b", job=None)                                       # another arm: what the first may use is held
    u.update(req=RID)
    with pytest.raises(OrchestratorError, match="held by its running tasks"):
        orch_reqtasks.start_caps(u, u.data)
    req(q.repo, sessions=8, usd=30.0)                                      # held: 6 sessions, 20 dollars, not 7 and 19.5
    assert orch_reqtasks.start_caps(u, u.data) == (2, "10")


def test_starts_again_with_the_users_own_cap_kept(q):
    t, j = arm(q, 1.0)
    t.update(req_given={"budget_sessions": "2"})
    session(t.data["beacon_run"], "S", None)
    pause.pause("cli")
    pause.resume("cli")
    assert "budget_sessions=3" in t.data["sets"]                           # 2 for the run + the cut one beacon counts


@pytest.mark.parametrize("left", ["sessions", "dollars"])
def test_starts_again_not_when_really_used_up(q, left):
    t, j = arm(q, *([1.0] * 6 if left == "sessions" else [19.5]))
    session(t.data["beacon_run"], "S", None)
    q.own[j.id] = {"S": 0.5}                                               # dollars: only the cut ones reach 20
    pause.pause("cli")
    res = pause.resume("cli")
    text = "sessions 6/6 usd 6.50/20.00" if left == "sessions" else "sessions 1/6 usd 20.00/20.00"
    assert q.ids() == [] and f"the budget of {RID} is exhausted ({text}): no more job starts for it" in res["errors"][0]


def test_starts_again_each_time_until_the_dollars_are_used(q):
    t, j = arm(q)
    for i in range(6):
        j = t.last_job
        if j.status() == "running":
            run = t.data["beacon_run"]
            j.update(started_ts=time.time(), beacon_run=run, **{jobtokens.BEFORE_KEY: jobtokens.session_names(run)})
            session(run, f"S{i}", None)
            q.own[j.id] = {f"S{i}": 4.0}
        pause.pause("cli")
        pause.resume("cli")
    assert len(q.starts) == 4 and used() == (0, 20.0)                      # 4, 8, 12, 16 dollars; 20: refused


# --- the texts ----------------------------------------------------------------------------------------------------------
def test_status_says_why_and_when(q, capsys):
    t, j = arm(q, *[1.0] * 6)
    session(t.data["beacon_run"], "S", None)
    q.task("fine")
    pause.pause("cli")
    assert cli.main(["pause", "status"]) == 0
    out = capsys.readouterr().out
    assert "starts again: arm" in out and "starts again: fine" in out      # nothing failed yet
    assert cli.main(["pause", "off"]) == 1
    off = capsys.readouterr().out
    assert cli.main(["pause", "status"]) == 0
    status = capsys.readouterr().out
    at = time.strftime("%H:%M", time.localtime(pause.read()["stopped"]["jobs"][0]["next_ts"]))
    want = (f"arm: not started yet: OrchestratorError: the budget of {RID} is exhausted (sessions 6/6 usd 6.00/20.00): "
            f"no more job starts for it; tried again about {at}")
    for text in (off, status):
        assert want in text.splitlines() and "starts again" not in text and "waiting: arm" not in text
    assert off.count("exhausted") == 1 and "started fine" in off
    pause.update(lambda d: d.update(paused=True))                          # a new pause: no time is promised
    cli.main(["pause", "status"])
    assert "; tried again when new work may start" in capsys.readouterr().out


def test_status_says_why_also_for_two_of_one_name_and_one_never_retried(q, capsys):
    now = q.env["t"][0]
    pause.update(lambda d: d["stopped"].update(
        jobs=[{"item": {"job": n}, "name": "same", "why": f"why {n}", "next_ts": now - 600} for n in "ab"],
        bg=[{"item": {"name": "t"}, "name": "train", "why": "cut off", "starting": True, "next_ts": now}],
        merge=[{"item": {"name": "q"}, "name": "q", "why": "no disk", "next_ts": now + 60}]))
    cli.main(["pause", "status"])
    out = capsys.readouterr().out
    hhmm = time.strftime("%H:%M", time.localtime(now))
    assert f"same: not started yet: why a; tried again about {hhmm}" in out and "same: not started yet: why b" in out
    assert "train: not started yet: cut off; not tried again by itself" in out
    assert "merge queue q: not started yet: no disk; tried again about" in out and "starts again" not in out


# --- one number everywhere ----------------------------------------------------------------------------------------------
def test_same_number_on_the_board_req_show_and_the_refusal(q, capsys):
    req(q.repo, sessions=2)
    t, j = arm(q, 1.0, 1.5)
    session(t.data["beacon_run"], "S", None)
    q.own[j.id] = {"S": 0.5}
    pause.pause("cli")
    assert used() == (2, 3.0)
    assert "(sessions 2/2 usd 3.00/20.00)" in orch_reqtasks.start_refusal(t.data)
    assert cli.main(["req", "show", RID]) in (0, None)
    assert "used: sessions 2/2 usd 3.00/20.00" in capsys.readouterr().out
    cli.main(["req", "show", RID, "--json"])
    assert json.loads(capsys.readouterr().out)["usage"] == {"sessions": 2, "usd": 3.0}


def test_same_number_from_both_readers_for_every_kind_of_session(q):
    t, j = arm(q, 1.0)
    run = t.data["beacon_run"]
    session(run, "L", 0.2, is_error=True, result="You've hit your usage limit")
    session(run, "R", 1.0)
    session(run, "R", 1.8)
    last = session(run, "S", None)
    j.update(**{jobtokens.CUT_KEY: {"file": last, "usd": 0.3}})
    assert used() == (3, 3.3)                                              # `used` compares the two
    for bad in ("x", {"file": 3}, {"file": "../x", "usd": 5}, {"file": last, "usd": "nan"}, {"file": last, "usd": -5}):
        j.update(**{jobtokens.CUT_KEY: bad})
        assert used()[1] == 3.0

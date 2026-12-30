# -*- coding: utf-8 -*-
"""A task whose last job ended at its Claude account's usage limit (`accountended`; a weekly limit: beacon does not wait for it): "Needs you", the
state of the accounts, what `account use` and the app let go on, what they leave alone, and the board's words. The world of tests/test_account_limits.py;
the ended jobs are made by tests/fake_beacon's own `usage_limit` end and written down by the real runner."""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_account_limits import ended, one, two, w  # noqa: F401 - fixtures
from test_accounts import tmp_path, wait  # noqa: F401 - tmp_path: the short one
from test_web_accounts import NODE, WEB, facts, page  # noqa: F401 - page: a fixture
from test_web_terminal import run_node

from ccbridge import (accountended, accountlimit, accounts, digest, jobs, orch_auto, orch_board, orch_tasks, orch_trigger, orchestrator, pause, stopall, tasks,
                      termlimit, termsess)

DAY = 86400.0


def over(w, repo, title="Ended", left=3 * DAY, scenario="usage_limit", **kw):  # noqa: F811
    """A task whose job ended by itself; `left`: s to the reset its end names, None: it names none."""
    w.until = None if left is None else time.time() + left
    with w.mp.context() as mp:
        mp.setenv("FAKE_BEACON_SCENARIO", scenario)
        mp.setenv("FAKE_BEACON_UNTIL", str(w.until or 0))
        mp.delenv("FAKE_BEACON_WAIT_FILE")
        t, _ = orch_tasks.create_task(w.cfg, repo, title, "# Work\n", "# Work\n- [ ] P1 write it\n", worktree_mode="yes", window=False, **kw)
        wait(lambda: ended(tasks.resolve(t.id).last_job))
    t = tasks.resolve(t.id)
    if scenario == "usage_limit":
        assert (t.last_job.status(), t.last_job.result["why"], t.status()) == ("ended", "usage_limit", "needs_orchestrator")
        assert json.loads((Path(t.data["beacon_run"]) / "watch.jsonl").read_text().splitlines()[-1])["event"] == "end"
    return t


def log_of(t):
    return Path(t.data["beacon_run"]) / "watch.jsonl"


def rewrite_end(t, **ev):
    """The `end` event with other fields; None: without that one."""
    rows = [json.loads(x) for x in log_of(t).read_text().splitlines()]
    rows[-1] = {k: v for k, v in {**rows[-1], **ev}.items() if v is not None}
    log_of(t).write_text("".join(json.dumps(r) + "\n" for r in rows))


def rewrite_session(t, **result):
    """The `result` of the session right before the end with other fields; None: without that one."""
    rows = [json.loads(x) for x in log_of(t).read_text().splitlines()]
    rows[-2]["result"] = {k: v for k, v in {**rows[-2]["result"], **result}.items() if v is not None}
    log_of(t).write_text("".join(json.dumps(r) + "\n" for r in rows))


def limits(w, now=None):  # noqa: F811
    return accountlimit.limits(w.cfg, now or time.time(), None)


def proof(w, name, at):  # noqa: F811
    termsess.term_dir().mkdir(parents=True, exist_ok=True)
    w.file(panes={}, **({"back": at} if name == "main" else {"accounts": {accounts.ident(name): {"back": at}}}))


def choose(w, repo, name="work"):  # noqa: F811
    """The repository uses `name`, and its tasks were held back then (a pause)."""
    with w.mp.context() as mp:
        mp.setattr(accountlimit, "free", lambda *a, **kw: [])
        w.use(name, repo)


def went_on(t, old, name="work"):
    now = tasks.resolve(t.id)
    return now.last_job.id != old.id and now.status() == "running" and now.last_job.meta["account"] == name


# --- P1: the item and the state ---------------------------------------------------------------------------------------------
def test_shown_item_and_state_until_the_reset(two):  # noqa: F811
    w = two
    over(w, w.b)
    n, = w.items()
    day = time.strftime("%d %b %H:%M", time.localtime(w.until))
    assert (n["kind"], n["account"], n["until"], n["resets"]) == ("account_limit", "main", pytest.approx(w.until), f"resets {day}")
    assert n["repositories"] == [{"name": "beta", "path": os.path.realpath(w.b), "panes": 0, "jobs": 0, "ended": 1}]
    assert "beta: 1 ended job" in n["why"] and n["accounts"] == [{"name": "work", "at_limit": None}] and n["command"] == "ccbridge account use work"
    assert limits(w)["main"] == (True, pytest.approx(w.until)) and limits(w)[accounts.ident("work")] == (None, None)
    later = w.until + 1
    assert w.items(now=later) == [] and limits(w, later)["main"] == (None, None)
    assert orch_board.usage_waits(w.cfg) == [], "a job that ended holds back a start"


def test_shown_a_reset_of_today_has_no_date():
    noon = time.mktime((2026, 12, 30, 12, 0, 0, 0, 0, -1))
    assert accountended.clock(noon + 3600, noon) == "13:00" and accountended.clock(noon + DAY, noon) == time.strftime("%d %b", time.localtime(noon + DAY)) + " 12:00"


def test_shown_a_later_proof_ends_the_evidence(two):  # noqa: F811
    w = two
    over(w, w.b)
    proof(w, "work", time.time())                               # of another account
    assert limits(w)["main"][0] is True and w.items()
    proof(w, "main", time.time() - 3600)                        # from before the end
    assert limits(w)["main"][0] is True and w.items()
    proof(w, "main", time.time())
    assert limits(w)["main"] == (False, None) and w.items() == []


def test_shown_a_later_good_job_ends_the_evidence(two):  # noqa: F811
    """Of another task: no pane and no probe says it."""
    w = two
    end = over(w, w.b).last_job.meta["ended_ts"]
    good = over(w, w.b, "Good", scenario="done").last_job
    was = good.meta
    assert good.status() == "done" and was["account"] == "main"
    work = {"account": "work", "account_id": accounts.ident("work")}
    for no in ({"started_ts": end - 60}, {"status": "failed"}, {"billing": "api"}, {"billing": "local"}, work, {"started_ts": time.time() + 3600}):
        good.update(**{"started_ts": end + 0.1, **no})
        assert limits(w)["main"][0] is True and w.items() and accountlimit.standing(w.b, "work"), no
        good.update(**{k: was.get(k) for k in ("status", "billing", "account", "account_id")})
    good.update(started_ts=end + 0.1)
    assert limits(w)["main"] == (False, None) and w.items() == [] and accountlimit.standing(w.b, "work") == []
    again = over(w, w.b, "Refused again")                       # the limit came back after the good job
    assert limits(w)["main"] == (True, pytest.approx(w.until)) and w.items()[0]["repositories"][0]["ended"] == 1
    assert [t.id for t, _j in accountlimit.standing(w.b, "work")] == [again.id]


def test_shown_a_later_job_that_waits_for_a_check_ends_the_evidence(two):  # noqa: F811
    """It worked to its end (`needs_human`); one that ended for another reason proves nothing."""
    w = two
    end = over(w, w.b).last_job.meta["ended_ts"]
    later = over(w, w.b, "Pending", scenario="pending").last_job
    assert later.status() == "needs_human" and later.meta["account"] == "main"
    later.update(status="ended", started_ts=end + 0.1)
    assert limits(w)["main"][0] is True and w.items()
    later.update(status="needs_human")
    assert limits(w)["main"] == (False, None) and w.items() == [] and accountlimit.standing(w.b, "work") == []


def test_shown_without_a_usable_reset_for_a_day(two):  # noqa: F811
    w = two
    t = over(w, w.b)
    rewrite_session(t, reset_at=None)
    for until in (None, "soon", float("nan"), 1e300, time.time() + 30 * DAY):
        rewrite_end(t, until=until)
        n, = w.items()
        assert (n["until"], n["resets"]) == (None, "reset time not known") and limits(w)["main"] == (True, None), until
        later = time.time() + accountended.UNNAMED_S + 5
        assert w.items(now=later) == [] and limits(w, later)["main"] == (None, None), until


def test_shown_the_reset_of_the_wait_right_before_the_end(two):  # noqa: F811
    w = two
    t = over(w, w.b)
    until, rows = time.time() + 2 * DAY, log_of(t).read_text().splitlines()
    end = log_of(t).read_text().splitlines()[-1]
    log_of(t).write_text("\n".join([*rows[:-1], json.dumps({"event": "wait", "kind": "rate_limit", "until": until, "ts": time.time() - 1}), end]) + "\n")
    assert w.items()[0]["until"] == pytest.approx(until)


def test_shown_the_account_a_task_left_is_still_at_its_limit(two, capsys):  # noqa: F811
    """After the switch the button of the new account's item must not offer the old one as if nothing was known."""
    w = two
    t = over(w, w.b)
    until, old = w.until, t.last_job
    w.switch("work", w.b, capsys)
    assert went_on(t, old) and w.items() == []
    assert limits(w)["main"] == (True, pytest.approx(until))
    w.at_limit(tasks.resolve(t.id))
    n, = w.items()
    assert (n["account"], n["accounts"]) == ("work", [{"name": "main", "at_limit": True}])


# --- the reset where the real beacon writes it: in the session event, not in the end -----------------------------------------
def test_real_end_shows_the_reset_of_the_session(two):  # noqa: F811
    w = two
    with w.mp.context() as mp:
        mp.setenv("FAKE_BEACON_RESET", "resets Dec 31, 10pm (Area/City)")
        t = over(w, w.b)
    end = json.loads(log_of(t).read_text().splitlines()[-1])
    assert end["why"] == "usage_limit" and "until" not in end and "reset" not in end
    n, = w.items()
    assert (n["until"], n["resets"]) == (pytest.approx(w.until), f"resets {accountended.clock(w.until, time.time())}")
    assert limits(w)["main"] == (True, pytest.approx(w.until))
    assert w.items(now=w.until + 1) == [] and w.items(now=time.time() + accountended.UNNAMED_S + 5), "counts until the reset, not for a day"
    want = f"(resets {time.strftime('%H:%M', time.localtime(w.until))} (resets Dec 31, 10pm (Area/City)))"
    assert want in words(w, t) and want in digest.digest_beacon(t.last_job)


@pytest.mark.parametrize("bad", [None, "soon", "1798729200", True, float("nan"), float("inf"), 1e300, 10 ** 400, 0.0, -DAY, 30 * DAY])
def test_real_end_an_unusable_reset_is_not_named(two, bad):  # noqa: F811
    w = two
    t = over(w, w.b)
    if bad in (-DAY, 30 * DAY):                                 # before the end; further away than any limit
        bad += time.time()
    rewrite_session(t, reset_at=bad, reset_text="")
    n, = w.items()
    assert (n["until"], n["resets"]) == (None, "reset time not known")
    assert digest.usage_limit(t.data["beacon_run"], ended=True)["when"] == ""


def test_real_end_only_the_rate_limited_session_right_before_it(two):  # noqa: F811
    w = two
    t = over(w, w.b)
    rows = log_of(t).read_text().splitlines()
    rewrite_session(t, error_kind="api_error")                  # an ordinary error
    assert w.items()[0]["until"] is None and digest.usage_limit(t.data["beacon_run"], ended=True)["when"] == ""
    later = {"event": "session", "n": 2, "result": {"error_kind": "", "reset_at": 0.0}, "ts": time.time()}
    log_of(t).write_text("\n".join([*rows[:-1], json.dumps(later), rows[-1]]) + "\n")      # the reset is an earlier session's
    assert w.items()[0]["until"] is None and digest.usage_limit(t.data["beacon_run"], ended=True)["when"] == ""


@pytest.mark.parametrize("by", ["end", "wait"])
def test_real_end_what_the_end_or_the_wait_names_goes_first(two, by):  # noqa: F811
    w = two
    t = over(w, w.b)
    until = time.time() + 2 * DAY
    if by == "end":
        rewrite_end(t, until=until)
    else:
        rows = log_of(t).read_text().splitlines()
        wait_ev = {"event": "wait", "kind": "rate_limit", "until": until, "ts": time.time()}
        log_of(t).write_text("\n".join([*rows[:-1], json.dumps(wait_ev), rows[-1]]) + "\n")
    assert w.items()[0]["until"] == pytest.approx(until)
    assert digest.usage_limit(t.data["beacon_run"], ended=True)["until"] == pytest.approx(until)


# --- P2: the switch ---------------------------------------------------------------------------------------------------------
def test_goes_on_after_the_switch(w, capsys):  # noqa: F811
    t, stands = over(w, w.a), w.at_limit(w.task(w.a, "Stands"))
    old, waited, before = t.last_job, stands.last_job, t.last_job.meta
    out = w.switch("work", w.a, capsys)
    assert went_on(t, old) and went_on(stands, waited), out
    assert f"job {old.id} ({t.id}) ended at the limit; its task goes on with work: job " in out and f"job {waited.id} ({stands.id}) was stopped" in out
    said = w.shown[-1]
    a, b = said.index("They are stopped and their tasks go on with work:"), said.index("ended at the usage limit of the account they had. Nothing is stopped; "
                                                                                      "the tasks go on with work:")
    assert a < said.index(waited.id) < b < said.index(old.id)
    assert old.meta == before, "the ended job was written to"
    t = tasks.resolve(t.id)
    assert f"job {old.id} ended at the usage limit of the Claude account main: the task goes on with work" in t.read("decisions.md")
    assert orch_trigger.CLAIM not in t.data


def test_goes_on_two_presses_at_the_same_time_start_one_job(w):  # noqa: F811
    """The second press comes while the first one is between its last look and its start."""
    t = over(w, w.a)
    old, real, inside, go, said = t.last_job, orchestrator.continue_task, threading.Event(), threading.Event(), {}
    choose(w, w.a)

    def slow(*a, **kw):
        inside.set()
        assert go.wait(30)
        return real(*a, **kw)
    w.mp.setattr(orchestrator, "continue_task", slow)
    first = threading.Thread(target=lambda: said.update(first=accountlimit.free(w.a, w.cfg, {old.id})))
    first.start()
    assert inside.wait(30), said
    second = accountlimit.free(w.a, w.cfg, {old.id})
    go.set()
    first.join(60)
    assert "is being continued right now" in second[0] and "its task goes on with work" in said["first"][0]
    assert went_on(t, old) and len(tasks.resolve(t.id).jobs) == 2
    assert accountlimit.free(w.a, w.cfg, {old.id}) == []


def test_goes_on_press_beside_a_manual_continue_starts_one_job(w):  # noqa: F811
    press_beside_a_manual_continue(w, over(w, w.a))


@pytest.mark.parametrize("left", ["refused", "old", "automatic"])
def test_goes_on_press_beside_a_second_manual_continue_starts_one_job(w, left):  # noqa: F811
    """The same after a claim that nobody holds: a `task continue` that was refused, one of long ago in a server, the automatic round's settled one."""
    t = over(w, w.a)
    gone = subprocess.Popen(["true"])
    gone.wait()
    claim = {"refused": {"manual": True, "pid": gone.pid, "ts": time.time()},
             "old": {"manual": True, "pid": os.getppid(), "ts": time.time() - orch_trigger.IN_FLIGHT - 5},
             "automatic": {"pid": gone.pid, "ts": time.time(), "result": "refused"}}[left]
    t.update(**{orch_trigger.CLAIM: dict(claim, job=t.last_job.id)})
    press_beside_a_manual_continue(w, t)


def test_goes_on_a_manual_continue_keeps_the_automatic_rounds_one_try(w):  # noqa: F811
    """A manual claim over the round's settled one, also twice, gives the round no second try when its process is gone; over nothing it does."""
    t = over(w, w.a)
    job, gone = t.last_job.id, subprocess.Popen(["true"])
    gone.wait()
    for first, again in (({"job": job, "pid": gone.pid, "ts": time.time(), "result": "refused"}, False), (None, True)):
        t.update(**{orch_trigger.CLAIM: first})
        for _ in range(2):
            orch_trigger.capture(t)
            mine = tasks.resolve(t.id).data[orch_trigger.CLAIM]
            assert mine["manual"] and mine["pid"] == os.getpid() and not orch_trigger.void(mine)
            t.update(**{orch_trigger.CLAIM: dict(mine, pid=gone.pid)})
        assert orch_trigger.void(dict(mine, pid=gone.pid)) is again


def press_beside_a_manual_continue(w, t):  # noqa: F811
    """`task continue` is past its claim and takes the only slot between the press's last look and its count of the jobs."""
    old, cfg, at, go, said, looked = t.last_job, dict(w.cfg, max_parallel=1), threading.Event(), threading.Event(), {}, []
    choose(w, w.a)
    start, active = orch_tasks.start_task, jobs.active_jobs

    def slow(*a, **kw):
        if threading.current_thread() is manual:
            at.set()
            assert go.wait(30)
        return start(*a, **kw)

    def count():
        if threading.current_thread() is not manual and not looked:
            looked.append(1)
            go.set()
            manual.join(30)
        return active()
    manual = threading.Thread(target=lambda: said.update(job=orchestrator.continue_task(tasks.resolve(t.id), cfg, window=False)[0]))
    w.mp.setattr(orch_tasks, "start_task", slow)
    manual.start()
    assert at.wait(30)
    w.mp.setattr(jobs, "active_jobs", count)
    out = accountlimit.free(w.a, cfg, {old.id})
    go.set()
    manual.join(30)
    now = tasks.resolve(t.id)
    assert "is being continued right now" in out[0] and now.last_job.id == said["job"].id and now.status() == "running" and len(now.jobs) == 2, out


def test_goes_on_after_a_manual_continue_that_was_refused(w):  # noqa: F811
    """Its claim stays on the task: it holds while its process is at work, and not for ever when that is a server."""
    t = over(w, w.a)
    old, gone = t.last_job, subprocess.Popen(["true"])
    gone.wait()
    choose(w, w.a)
    for pid, ts, free in ((os.getpid(), time.time(), False), (os.getpid(), time.time() - orch_trigger.IN_FLIGHT - 5, True), (gone.pid, time.time(), True)):
        claim = {"job": old.id, "manual": True, "pid": pid, "ts": ts}
        t.update(**{orch_trigger.CLAIM: claim})
        with accountended.claimed(t, old) as mine:
            assert mine is free, claim
        assert tasks.resolve(t.id).data[orch_trigger.CLAIM] == claim
    accountlimit.free(w.a, w.cfg, {old.id})
    assert went_on(t, old)


def test_goes_on_a_failed_start_can_be_tried_again(w, capsys):  # noqa: F811
    t = over(w, w.a)
    old, real = t.last_job, orchestrator.continue_task

    def fails(*a, **kw):
        raise orchestrator.OrchestratorError("the start was refused")
    w.mp.setattr(orchestrator, "continue_task", fails)
    out = w.switch("work", w.a, capsys)
    now = tasks.resolve(t.id)
    assert now.status() == "needs_orchestrator" and "was stopped" not in out
    for text in (out, now.data["error"]):
        assert "the start was refused" in text and f"ccbridge task continue {t.id}" in text
    w.mp.setattr(orchestrator, "continue_task", real)
    w.switch("work", w.a, capsys)
    assert went_on(t, old)


def test_goes_on_app_preview_and_press(page):  # noqa: F811
    w = page.w  # noqa: F811
    t = over(w, w.a, "Weekly")
    old = t.last_job
    row, = page.preview("work", w.a)["repos"]
    assert row["waiting"] == [{"id": old.id, "title": "Weekly", "ended": True}] and row["stay"] == ""
    assert page.look()["accounts"][0]["state"] == "limit"
    got, = page.press("work", w.a)
    assert (got["done"], got["moved"], got["notes"]) == (True, 1, []) and went_on(t, old)


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_goes_on_app_question_says_it_truthfully():
    waiting = [{"id": "j1", "title": "Waits"}, {"id": "j2", "title": "Weekly", "ended": True}]
    ask = "return require(%s).facts(%s, 'work');"
    out = run_node(ask % (json.dumps(os.path.join(WEB, "accounts.js")), json.dumps(facts(waiting=waiting))))
    assert "1 waiting job is stopped and its task continued on work: Waits." in out
    assert "1 task that ended at the limit goes on with work: Weekly." in out
    out = run_node(ask % (json.dumps(os.path.join(WEB, "accounts.js")), json.dumps(facts(waiting=waiting, stay="Stop all is on"))))
    assert "1 task whose last job ended at the limit cannot go on now (Stop all is on): Weekly." in out


# --- P3: left alone -----------------------------------------------------------------------------------------------------------
GROUPS = {"its_end": ["other_reason", "other_event", "stopped", "past"], "its_state": ["done", "abandoned", "queued"],
          "whose": ["other_person", "api", "other_repo", "new_account"]}


@pytest.mark.parametrize("group", GROUPS)
def test_left_alone(w, capsys, group):  # noqa: F811
    """One more task that ended at the limit goes on by the same command: it did look."""
    left = {}
    if "new_account" in GROUPS[group]:
        w.use("work", w.a)
        left["new_account"] = over(w, w.a, "new_account")
        choose(w, w.a, "main")
    for case in GROUPS[group]:
        if case not in left:
            left[case] = over(w, w.b if case == "other_repo" else w.a, case, scenario="ask" if case == "other_reason" else "usage_limit")
        t = left[case]
        job = t.last_job
        if case == "other_event":
            rewrite_end(t, why="gate_soft_budget")
        elif case == "stopped":                                 # Ve's own stop, whatever beacon wrote before
            job.update(status="stopped")
        elif case in ("done", "abandoned"):
            t.update(status=case)
        elif case == "queued":
            t.update(status="queued", queued_ts=time.time())
        elif case == "other_person":
            t.update(owner="other:app:someone")
        elif case == "api":
            job.update(billing="api")
        elif case == "past":
            rewrite_end(t, until=time.time() - 5, ts=time.time() - 6)
            job.update(started_ts=time.time() - 60)
    goes = over(w, w.a, "Goes on")
    freed = goes.last_job
    out = w.switch("work", w.a, capsys)
    assert went_on(goes, freed), out
    for case, t in left.items():
        assert [j.id for j in tasks.resolve(t.id).jobs] == [t.jobs[0].id] and t.jobs[0].id not in out + w.shown[-1], (case, out)


def test_left_alone_another_end_is_no_evidence(two):  # noqa: F811
    """Also when beacon's file says otherwise: the runner's own record of the end decides."""
    w = two
    t = over(w, w.b)
    assert w.items() and accountlimit.standing(w.b, "work")
    for why in ("gate_soft_budget", "gate_lighthouse_exhausted", "hard_budget", "max_sessions"):
        t.last_job.p("result.json").write_text(json.dumps(dict(t.last_job.result, why=why)))
        assert w.items() == [] and limits(w)["main"] == (None, None) and accountlimit.standing(w.b, "work") == [], why


@pytest.mark.parametrize("by", ["abandoned", "continued"])
def test_left_alone_moved_by_somebody_else_right_before_the_start(w, capsys, by):  # noqa: F811
    """Between Ve's word and the start: looked at once more inside `continue_task`."""
    t, real = over(w, w.a), orchestrator.continue_task
    old = t.last_job

    def late(task, cfg, **kw):
        if by == "abandoned":
            real_apply = kw["apply"]
            return real(task, cfg, **dict(kw, apply=lambda: (tasks.resolve(t.id).update(status="abandoned"), real_apply())))
        real(task, cfg, window=False)
        return real(task, cfg, **kw)
    w.mp.setattr(orchestrator, "continue_task", late)
    out = w.switch("work", w.a, capsys)
    now = tasks.resolve(t.id)
    if by == "abandoned":
        assert "no longer waits: it was left alone" in out and now.last_job.id == old.id and now.status() == "abandoned" and not now.data.get("error")
    else:
        assert "goes on already" in out and len(now.jobs) == 2 and not now.data.get("error")


def test_decision_line_only_when_it_went_on(w):  # noqa: F811
    """What the task's decisions say of the switch is so: nothing of a task that was left alone, the stop of a stopped job in any case."""
    real, over_there = orchestrator.continue_task, {n: over(w, w.a, n) for n in ("goes", "queued", "left", "fails")}
    stopped = w.at_limit(w.task(w.a, "Stands"))
    choose(w, w.a)

    def continue_task(task, cfg, **kw):
        if task.id == over_there["left"].id:
            tasks.resolve(task.id).update(status="abandoned")
            kw["apply"]()
        if task.id in (over_there["fails"].id, stopped.id):
            raise orchestrator.OrchestratorError("the start was refused")
        return real(task, dict(cfg, max_parallel=0) if task.id == over_there["queued"].id else cfg, **kw)
    w.mp.setattr(orchestrator, "continue_task", continue_task)
    out = "\n".join(accountlimit.free(w.a, w.cfg))
    said = {n: tasks.resolve(t.id).read("decisions.md") for n, t in {**over_there, "stopped": stopped}.items()}
    ends = {n: f"job {t.last_job.id} ended at the usage limit of the Claude account main: the task " for n, t in over_there.items()}
    old = over_there["goes"].jobs[0].id
    assert f"job {old} ended at the usage limit of the Claude account main: the task goes on with work" in said["goes"], out
    assert ends["queued"] + "waits in the queue and starts later with work" in said["queued"] and tasks.resolve(over_there["queued"].id).status() == "queued"
    assert "· account " not in said["left"] and "left alone" in out
    assert "goes on with" not in said["fails"] and "but the task did not go on: the start was refused" in said["fails"]
    assert f"job {stopped.jobs[0].id} only waited at the usage limit of the Claude account main: stopped" in said["stopped"]
    assert "goes on with" not in said["stopped"] and "but the task did not go on: the start was refused" in said["stopped"]


def test_left_alone_only_what_ve_has_seen(w, capsys):  # noqa: F811
    t, late = over(w, w.a), []
    old = t.last_job
    out = w.switch("work", w.a, capsys, lambda word, what: late.append(over(w, w.a, "Later")))
    new = late[0].last_job
    assert went_on(t, old) and tasks.resolve(late[0].id).last_job.id == new.id
    assert f"job {new.id} ({late[0].id}) came to its limit meanwhile and was not on the list" in out
    w.switch("work", w.a, capsys)
    assert went_on(late[0], new)


def test_left_alone_held_back_and_the_second_try(w, capsys):  # noqa: F811
    t = over(w, w.a)
    old, login = t.last_job, w.work / ".credentials.json"
    for by in ("pause", "stopall", "account"):
        word = "the Claude account 'work' is not ready" if by == "account" else f"HALTED by {by}"
        with w.mp.context() as mp:
            if by == "pause":
                mp.setattr(pause, "line", lambda cfg: word)
            elif by == "stopall":
                mp.setattr(stopall, "stopped", lambda: True)
                mp.setattr(stopall, "line", lambda expire=False: word)
            else:
                login.unlink()
            out = w.switch("work", w.a, capsys)
        now = tasks.resolve(t.id)
        assert now.last_job.id == old.id and now.status() == "needs_orchestrator", by
        assert f"They stay as they are now ({word}" in w.shown[-1] and "Nothing is stopped" not in w.shown[-1]
        assert f"does not go on: {word}" in out and "Afterwards the same command again frees it" in out
    w.ready(w.work)
    w.switch("work", w.a, capsys)
    assert went_on(t, old)


def test_left_alone_without_ves_act(w):  # noqa: F811
    """The repository uses another account already: no round, look or list starts the task by itself."""
    t = over(w, w.a)
    old, cfg = t.last_job, dict(w.cfg, auto_round={os.path.basename(w.a): True}, auto_round_grace=0)
    choose(w, w.a)
    orch_auto.rounds(cfg, False)
    orchestrator.tick(cfg, window=False)
    assert w.items() and limits(w)["main"][0] is True and accountlimit.offer(cfg, w.a, "work")[0] == {old.id}
    now = tasks.resolve(t.id)
    assert now.last_job.id == old.id and now.status() == "needs_orchestrator"


# --- P4: the board's words ------------------------------------------------------------------------------------------------------
def words(w, t):  # noqa: F811
    return orch_board.attention(orch_board.task_view(w.cfg, tasks.resolve(t.id)))


def test_words_when_it_can_go_on_now(w):  # noqa: F811
    t = over(w, w.a)
    resumes = f"`ccbridge task continue {t.id}` after the reset resumes it"
    assert resumes in words(w, t) and resumes in digest.digest_beacon(t.last_job)
    choose(w, w.a)
    for text in (words(w, t), digest.digest_beacon(t.last_job)):
        assert f"its repository uses work now: `ccbridge task continue {t.id}` lets it go on now with work" in text and "after the reset" not in text
    t.last_job.update(billing="api")
    assert resumes in words(w, t)


def test_words_and_reads_with_one_account(one):  # noqa: F811
    w = one
    t = over(w, w.a)

    def never(*a, **kw):
        raise AssertionError("asked with one account")
    for name in ("_said", "of_tasks", "of_facts", "refused", "last"):
        w.mp.setattr(accountended, name, never)
    when = time.strftime("%H:%M", time.localtime(w.until))
    want = f"ended at the usage limit (resets {when}): `ccbridge task continue {t.id}` after the reset resumes it"
    assert want in words(w, t) and want in digest.digest_beacon(t.last_job)
    assert w.items() == [] and accountlimit.standing(w.a) == [] and limits(w) == {"main": (None, None)}
    assert termlimit.read().get("accounts") is None and not accounts.state_path().exists()

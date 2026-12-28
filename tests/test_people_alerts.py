# -*- coding: utf-8 -*-
"""The four alerts (`people_alerts`): each one notice per occurrence, none without a base to compare with, and nothing is stopped or limited by one."""
import json
import os
import re
import time
from pathlib import Path

import pytest

from ccbridge import boardpeople, boardsock, config, machine_local, orch_ident, people_alerts as pa, people_machine, termnotify, usage_people

M = 1_000_000


def base(tokens=M, days=4, each=4):
    return {1 + d * 24 + h: tokens for d in range(days) for h in range(each)}


def test_a_spike_needs_a_base_and_is_measured_against_ones_own():
    assert [k for k, _ in pa.spikes({"ana": {0: 5 * M, **base()}, "bo": {0: 5 * M, **base(2 * M)}})] == ["spike:ana"]
    assert pa.spikes({"ana": {0: 900 * M}}) == []                                            # no base: silent
    assert pa.spikes({"ana": {0: 900 * M, **base(days=2, each=20)}}) == []                   # two days are none
    assert pa.spikes({"ana": {0: 900 * M, **base(days=3, each=3)}}) == []                    # nine hours neither
    assert pa.spikes({"ana": {0: 1_900_000, **base(1000)}}) == []                            # many times very little
    assert pa.spikes({"ana": {0: 4_900_000, **base()}}) == []
    assert pa.spikes({usage_people.UNKNOWN: {0: 900 * M, **base()}}) == []                                     # nobody on record is nobody's habit
    assert pa.spikes({"ana": base()}) == []


def event(**info):
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": info})


@pytest.mark.parametrize("text, near", (
    (event(status="allowed_warning", utilization=0.8, resetsAt=2e9), (0.8, 2_000_000_000)), (event(status="allowed", utilization=0.93, resetsAt=2e9), (0.93, 2_000_000_000)),
    (event(status="allowed", utilization=0.5), None), (event(status="allowed_warning"), (None, 0)), ("{ rate_limit_info\n[]", None), ("", None),
    (event(status="allowed_warning") + "\n" + event(status="allowed", utilization=0.01), None)))
def test_the_last_word_about_the_plan_limit_counts(text, near):
    assert pa.near_limit(text) == near


def test_limits_once_per_reset(tmp_path):
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "a.jsonl").write_text(event(status="allowed_warning", utilization=0.91, resetsAt=2000) + "\n")
    live = [("ana", "acc", str(tmp_path))] * 2
    assert pa.limits(live, [], 1000) == [("limit:ana:acc:2000", "ana: the Claude plan's usage limit is nearly used up (91 %)")]
    assert pa.limits(live, [], 3000) == []                                                   # that window is over
    assert [t for _, t in pa.limits(live, [("ana", "acc", 2000)], 1000)] == ["ana: the Claude plan's usage limit is used up, a job waits for its reset"]


def card(load, n=0):
    return {"uuid": f"u-{n}", "card": n, "name": "Card", "load": load}


def test_an_idle_card_that_a_job_holds():
    c, held = pa.Cards(), {("u-0", "j1")}
    for t in range(0, 1800, 60):
        assert c.look(held, [card(1.0)], t) == []
    assert [k for k, _ in c.look(held, [card(1.0)], 1800)] == ["card:u-0:j1"]
    assert c.look(held, [card(60.0)], 1860) == [] and c.look(held, [card(1.0)], 1920) == []        # it worked: from the beginning
    c.since = {("u-0", "j1"): 0}
    c.at = 1920
    assert c.look(held, [card(1.0)], 1920 + 201) == []                                       # a late look says nothing about the time between
    c.since, c.at = {("u-0", "j1"): 0}, 5000
    assert c.look(held, None, 5060) == [] and c.look(held, [card(None)], 5120) == [] and c.look(set(), [card(0.0)], 5180) == []


def test_the_card_of_a_process_below_the_jobs_runner():
    me = os.getpid()
    assert pa.held_by([("u-0", me, 5), ("u-1", 1, 5)], {os.getppid(): "j1"}) == {("u-0", "j1")}


def test_a_disk_over_ninety_percent(monkeypatch):
    def full(share):
        class S:
            f_blocks, f_bfree, f_bavail = 1000, 1000 - share, 1000 - share
        return lambda path: S
    monkeypatch.setattr(pa.os, "statvfs", full(900))
    assert pa.disks([("one", "/")]) == []
    monkeypatch.setattr(pa.os, "statvfs", full(901))
    assert pa.disks([("one", "/"), ("the same", "/"), ("none", "/nowhere-at-all")]) == [("disk:one", "one is 90 % full")]


def test_one_notice_per_occurrence():
    new, told = pa.fresh({}, [("a", "A")], 1000)
    assert new == [("a", "A")]
    for t in range(1060, 1060 + 100 * 3600, 3600):                                           # as long as it holds: no second one
        new, told = pa.fresh(told, [("a", "A")], t)
        assert new == []
    assert pa.fresh(told, [("a", "A")], t + pa.QUIET - 1)[0] == [] and pa.fresh(told, [("a", "A")], t + pa.QUIET + 1)[0] == [("a", "A")]


def test_a_limit_is_told_once_until_its_reset():
    hour, reset = 3600, 400000
    key = f"limit:ana:acc:{reset}"
    new, told = pa.fresh({}, [(key, "L"), ("limit:ana:acc:0", "Z"), ("disk:x", "D")], 1000)
    assert len(new) == 3
    for t in (1000 + 8 * hour, 1000 + 16 * hour):                                # a night without a job, and one more: the limit is the same one
        new, told = pa.fresh(told, [], t - hour)
        assert list(told) == [key]
        new, told = pa.fresh(told, [(key, "L")], t)
        assert new == []
    assert pa.fresh(told, [], reset - 1)[1] and pa.fresh(told, [], reset)[1] == {}       # its reset has passed: forgotten
    assert pa.fresh(told, [(f"limit:ana:acc:{reset + 7}", "N")], t)[0]                   # the next one is another
    assert pa.fresh({"limit:ana:acc:0": 1000}, [("limit:ana:acc:0", "Z")], 1001 + pa.QUIET)[0]      # no reset time on record: as every other rule


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    (tmp_path / "home" / "run").mkdir(parents=True)
    (tmp_path / "home" / "jobs").mkdir()
    (tmp_path / "home" / "config.json").write_text(json.dumps({"beacon_runs": str(tmp_path / "runs"), "prometheus_url": ""}))
    orch_ident.forget()
    monkeypatch.setattr(termnotify, "enabled", lambda *k: True)
    yield monkeypatch
    orch_ident.forget()


def test_a_round_posts_once_and_a_restart_does_not_repeat_it(home):
    home.setattr(boardpeople, "several", lambda p: True)
    home.setattr(pa, "disks", lambda paths: [("disk:x", "x is 95 % full")])
    home.setattr(pa, "_tokens", lambda now: {})
    posts, post = [], lambda runner, msg, route: posts.append((msg, route))
    assert pa.Round().round(1000.0, post) == [] and not posts                                # no page has seen a second person
    pa.met()
    assert pa.Round().round(1000.0, post) == ["x is 95 % full"] and pa.Round().round(1060.0, post) == []
    assert posts == [("x is 95 % full", "#/people")]
    config.save({"people_page": False})
    assert pa.Round().round(1000.0 + 10 * pa.QUIET, post) == []


def test_with_one_person_nothing_is_asked(home):
    asked = []
    for mod, name in ((boardpeople, "several"), (pa, "_tokens"), (pa, "_live"), (pa, "disks"), (machine_local.cards, "get"), (people_machine.apps, "get")):
        home.setattr(mod, name, lambda *a, _n=name, **k: asked.append(_n))
    assert pa.Round().round(1000.0) == [] and asked == [] and not (boardsock.run_dir() / "people-alerts.json").exists()


def test_a_rule_that_fails_keeps_the_others(home, capsys):
    home.setattr(boardpeople, "several", lambda p: True)

    def broken(now):
        raise ValueError("x")
    home.setattr(pa, "_tokens", broken)
    home.setattr(pa, "_live", broken)
    home.setattr(pa, "disks", lambda paths: [("disk:x", "full")])
    pa.met()
    r = pa.Round()
    assert r.round(1000.0, lambda *a: None) == ["full"] and r.round(1000.0 + pa.TOKENS_EVERY, lambda *a: None) == []
    assert capsys.readouterr().err.count("people_alerts: tokens") == 1


def test_an_alert_calls_nothing_that_stops():
    text = Path(pa.__file__).read_text()
    assert not re.search(r"stopall|pause_|\bkill\b|store_paused|set_slots|\.stop\(", text)


def test_the_tokens_of_the_hours_come_from_the_sessions(home, tmp_path, monkeypatch):
    from test_usage_person import World, forget
    forget()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    for d in ("home/tasks", "home/jobs"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    w = World.__new__(World)
    w.tmp, w.home, w.runs, w.claude, w.n, w.now = tmp_path, tmp_path / "home", tmp_path / "runs", tmp_path / "claude", 0, time.time()
    w.runs.mkdir()
    r = w.repo("one")
    w.task("t-ana", r, 5 * M, ago=100, owner="ana:app:x")
    for n in range(12):
        w.task(f"t-ana-{n}", r, M, ago=(n % 4) * 86400 + (2 + n) * 3600, owner="ana:app:x")
    hours = pa._tokens(w.now)
    assert hours["ana"][0] == 5 * M and [k for k, _ in pa.spikes(hours)] == ["spike:ana"]
    forget()

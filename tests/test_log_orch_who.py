# -*- coding: utf-8 -*-
"""The Log tab's "who is doing what" table (Orchestrators stream): `orch_aware.who` (the data `orch list` prints,
as dicts, plus what each orchestrator waits for: holds, a job slot, its merge-queue place, open questions),
`logwho.who_table` (names = `stable_label`, plans / waits worded through `task_display`, cached) and its place in the
orch page answer; `ccbridge orch list` prints byte-identical text to before. Hermetic: scratch CCBRIDGE_HOME."""
import json
import os
import time

import pytest

from ccbridge import cli, config, jobs, logorch, logread, logwho, orch_aware, orch_base, orch_ident, proctree, \
    resources, tasks

NOW = 1796950000.0


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    orch_ident.forget()
    logwho.forget()
    logorch._index.clear()
    yield tmp_path
    orch_ident.forget()
    logwho.forget()


class Job:
    def __init__(self, jid, task):
        self.id, self.meta = jid, {"task": task, "status": "running"}


def world(home, monkeypatch):
    """alpha: a plan, a running task, a task queued behind beta's hold, one queued with nothing in the way, one 2nd
    in a merge queue with 2 open questions; beta: a task holding ollama; a pane shop/p2."""
    repo = home / "shop"
    repo.mkdir()
    monkeypatch.setattr(tasks.time, "strftime", lambda fmt, *a: "1211-090000")   # same ids order every run
    orch_ident.set_as("app:alpha")
    T = {"plan": tasks.new_task("the plan", repo=str(repo), mode="plan"),
         "run": tasks.new_task("running task", repo=str(repo)),
         "q": tasks.new_task("queued task", repo=str(repo), holds=["ollama"]),
         "slot": tasks.new_task("slot task", repo=str(repo)),
         "m": tasks.new_task("merging task", repo=str(repo))}
    T["q"].update(status="queued", queued_ts=NOW - 50)
    T["slot"].update(status="queued", queued_ts=NOW - 40)
    run_dir = home / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "graph.json").write_text(json.dumps({"nodes": [], "questions": [
        {"id": 1, "node": "P1", "question": "which?"}, {"id": 2, "node": "P2", "question": "and?"}]}))
    T["m"].update(**{"beacon" + "_run": str(run_dir)})
    orch_ident.set_as("app:beta")
    T["other"] = tasks.new_task("beta's task", repo=str(repo))
    orch_ident.forget()
    monkeypatch.setattr(jobs, "active_jobs", lambda: [Job("j-run", T["run"].id), Job("j-beta", T["other"].id)])
    monkeypatch.setattr(resources, "holders", lambda: {"ollama": [(Job("j-beta", T["other"].id), T["other"].id)]})
    qd = config.home() / "mergeq" / "shop"
    qd.mkdir(parents=True)
    jobs.write_json(qd / "state.json", {"repo": str(repo), "queue": [{"task": "t-someone-else"}, {"task": T["m"].id}],
                                        "running": None})
    config.orch_dir().mkdir(parents=True, exist_ok=True)
    jobs.write_json(config.orch_dir() / "status.json", {
        "app:alpha": {"text": "G-12 wave, needs ollama", "ts": "2026-12-10T09:00:00+07:00", "last_seen": NOW - 30,
                      "repo": None},
        "shop/p2": {"text": "pane work", "ts": "x", "last_seen": NOW - 60, "repo": str(repo)}})
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {"shop/p2": str(repo)})
    return T


GOLDEN = """app:alpha (you): repo shop, alive, seen 30s ago
  status: G-12 wave, needs ollama (2026-12-10T09:00:00+07:00)
  plans: PLAN plan
  tasks: M new, Q queued, RUN new, SLOT queued
  jobs: j-run (RUN)
  holds: -; waits for: ollama
  queued: Q, SLOT
  merge queue: M queued in shop
shop/p2: repo shop, alive, seen 1m ago
  status: pane work (x)
app:beta: repo shop, not alive, never seen
  tasks: OTHER new
  jobs: j-beta (OTHER)
  holds: ollama; waits for: -
"""


def placeholders(text, T):
    for k, t in T.items():
        text = text.replace(t.id, k.upper())
    return text


def test_orchlog_who_orch_list_output_byte_identical(home, monkeypatch, capsys):
    T = world(home, monkeypatch)
    monkeypatch.setattr(orch_aware.time, "time", lambda: NOW)
    assert cli.main(["--as", "app:alpha", "orch", "list"]) == 0
    out = capsys.readouterr().out
    assert placeholders(out, T) == GOLDEN
    assert out == orch_aware.text(orch_aware.gather(NOW), "app:alpha", NOW) + "\n"   # the CLI prints from the dicts
    assert cli.main(["--as", "app:alpha", "orch", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(orch_aware.gather(NOW)))


def test_orchlog_who_dicts_waits(home, monkeypatch):
    T = world(home, monkeypatch)
    rows = {r["identity"]: r for r in orch_aware.who(NOW)}
    assert list(rows) == ["app:alpha", "shop/p2", "app:beta"]
    a = rows["app:alpha"]
    assert a["alive"] is True and a["last_seen"] == NOW - 30 and a["status"] == "G-12 wave, needs ollama"
    assert a["plans"] == [{"id": T["plan"].id, "state": "plan"}]
    assert a["waits"] == [{"task": T["q"].id, "what": "hold", "hold": "ollama"},
                          {"task": T["slot"].id, "what": "slot"},
                          {"task": T["m"].id, "what": "merge", "queue": "shop", "pos": 2},
                          {"task": T["m"].id, "what": "question", "count": 2}]
    assert rows["app:beta"]["waits"] == [] and rows["app:beta"]["alive"] is False
    assert all(isinstance(r, dict) for r in rows.values())


def test_orchlog_who_table_worded_by_the_seam(home, monkeypatch):
    T = world(home, monkeypatch)
    calls = []
    real_t = logwho.task_display
    monkeypatch.setattr(logwho, "task_display", lambda t: calls.append(("t", t)) or real_t(t))
    rows = logwho.who_table(now=NOW)
    a = rows[0]
    assert a["name"] == "app chat · alpha" and a["identity"] == "app:alpha" and a["repo"] == "shop" and a["alive"] is True
    assert a["seen"] == "30s ago" and a["status"] == "G-12 wave, needs ollama"
    assert a["plans"] == [f"{T['plan'].id} · the plan"]
    assert a["waits"] == [f"{T['q'].id} · queued task: waits for the hold ollama",
                          f"{T['slot'].id} · slot task: waits for a job slot",
                          f"{T['m'].id} · merging task: merge queue shop, place 2",
                          f"{T['m'].id} · merging task: 2 open questions"]
    assert ("t", T["plan"].id) in calls and ("t", T["m"].id) in calls
    assert logwho.orch_display("shop/p2") == "shop · pane 2" and logwho.task_display("t-nope") == "t-nope"


def test_orchlog_who_stable_label_names_even_plan_owners(home, monkeypatch):
    T = world(home, monkeypatch)
    tasks.new_task("pane plan", repo=str(home / "shop"), mode="plan", owner="shop/p2")
    real = orch_aware.who
    extra = {"identity": "shop/eureka", "repo": str(home / "shop"), "repos": [], "alive": True, "last_seen": NOW,
             "status": "", "plans": [], "waits": []}
    monkeypatch.setattr(orch_aware, "who", lambda now=None: real(now) + [extra])
    rows = {r["identity"]: r for r in logwho.who_table(now=NOW)}
    assert logwho.orch_display("app:alpha") != "app chat · alpha"            # the plan title would have been used
    assert rows["app:alpha"]["name"] == "app chat · alpha" and rows["app:alpha"]["plans"]
    assert rows["shop/p2"]["name"] == "shop · pane 2" and rows["shop/p2"]["plans"]
    assert rows["shop/eureka"]["name"] == "Eureka · shop"


def test_orchlog_who_cached_and_in_the_api(home, monkeypatch):
    world(home, monkeypatch)
    n = [0]
    real = orch_aware.who
    monkeypatch.setattr(orch_aware, "who", lambda now=None: n.__setitem__(0, n[0] + 1) or real(now))
    a = logwho.who_table()
    assert logwho.who_table() == a and n[0] == 1                     # one gather per WHO_TTL, not per poll
    page = logread.query("orch", "all")
    assert page["who"] == a and n[0] == 1
    assert logread.query("orch", "all", number=2)["who"] == a
    later = time.monotonic() + logwho.WHO_TTL + 1
    monkeypatch.setattr(logwho.time, "monotonic", lambda: later)
    logwho.who_table()
    assert n[0] == 2
    monkeypatch.setattr(orch_aware, "who", lambda now=None: 1 / 0)    # a failed gather: an empty table, never a 500
    logwho.forget()
    assert logread.query("orch", "all")["who"] == [] and os.path.isdir(home)

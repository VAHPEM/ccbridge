# -*- coding: utf-8 -*-
"""Table `routes` (docs/design/STORE.md 2.1; step 5b): each choice of a model for a task is a row before the job starts, written by the trusted
side only; `used` comes when the job runs, the rest when the task ends or the next model is chosen. Store off: nothing of it."""
import json
import os
import subprocess
import sys
import time
from unittest import mock

import pytest

import store_both
import test_small_path
from test_store_tasks_core import on, table, whole  # noqa: F401  (`on` is a fixture)

from ccbridge import config, jobs, localmodel, orch_base, orch_ident, orch_tasks, store_routes, store_tasks, tasks

CHECKLIST = "# x\n- [ ] P1: one\n  verify: true\n- [ ] P2: two\n"


def routes(db, columns):
    return db.admin(f"SELECT {columns} FROM routes ORDER BY task_id, attempt")


def new(asked="", **fields):
    """A task as `create_task` makes it."""
    t = tasks.new_task(fields.pop("title", "Fix it"), draft=True, mode=fields.pop("mode", "beacon"), **fields)
    with t.drafting():
        t.write("checklist.md", CHECKLIST)
        t.save(asked)
    return t


def ran(t, tmp_path=None, model=None, verdicts=(), usd=0.5):
    """A job of `t` that ran for 2 s and spent something; `verdicts`: (problem, verdict) of the run."""
    j = jobs.new_job("j", "beacon", model=model or t.data.get("model"), task=t.id)
    t.add_job(j)
    store_routes.started(t, j, None, status="active")
    j.update(status="done", started_ts=100.0, ended_ts=102.0)
    usage = dict({k: 250 for k in store_routes.jobtokens.FIELDS}, total=1000, usd=usd, sessions=1, ctx=0,
                 usd_by_session={j.id: usd}, usd_own_by_session={})
    jobs.write_json(j.p("result.json"), {"usage": usage})
    if verdicts:
        run = tmp_path / "run"
        run.mkdir(exist_ok=True)
        t.update(beacon_run=str(run))
        (run / "graph.json").write_text(json.dumps({"events": [
            {"op": "verify", "node": n, "verdict": v, "ts": time.time() + 60} for n, v in verdicts]}))
    return j


# --- the choice --------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("asked, fields, by, chosen, why", [
    ("opus", {"model": "opus"}, "orchestrator", "opus", "--model"),
    (None, {"model": "sonnet"}, "rule", "sonnet", "the config's default"),
    ("", {"model": ""}, "rule", "default", "nothing named one: Claude Code's own default"),
    ("sonnet", {"model": "sonnet", "small": {"model_why": "asleep"}}, "rule", "sonnet", "the short path: asleep"),
    ("opus", {"model": "opus", "small": {"model_why": "--model"}}, "orchestrator", "opus", "--model"),
    ("", {"model": "haiku", "ab_all": [{"experiment": "e", "arm": "b", "applied": {"model": "haiku"}}]}, "rule", "haiku", "A/B experiment e: arm b"),
])
def test_store_routes_a_new_task_has_its_row(on, asked, fields, by, chosen, why):
    t = new(asked, holds=["vm"], **fields)
    assert routes(on, "task_id, attempt, chosen, chosen_by, reason, used, ended, person") == [(t.id, 1, chosen, by, why, None, None, "ve")]
    assert routes(on, "doc") == [({"kind": "task", "difficulty": "small" if "small" in fields else None, "problems": 2, "holds": ["vm"], "jobs": 0},)]
    assert table(on, "events", "kind, to_role, model", "kind = 'handover'") == [("handover", "builder", chosen)]
    assert on.admin("SELECT count(DISTINCT tx) FROM events") == [(1,)]                    # one transaction with the task's own event


def test_store_routes_a_person_in_a_shell_of_their_own(on, monkeypatch):
    monkeypatch.setattr(orch_ident, "identity", lambda: orch_ident.UNKNOWN)
    new("opus", model="opus")
    assert routes(on, "chosen_by, reason") == [("ve", "--model")]


def test_store_routes_kinds_and_what_has_none(on):
    a = new(title="a")
    new(title="r", review_of=a.id, task_id="z-review")
    new(title="e", req="REQ-1", task_id="zz-req")
    new(title="p", mode="plan", task_id="zzz-plan")
    assert [r[0]["kind"] for r in routes(on, "doc")] == ["task", "review", "eureka"]


def test_store_routes_task_not_saved_leaves_no_row(on):
    before = whole(on)
    with mock.patch.object(store_tasks, "event", side_effect=OSError("gone")), pytest.raises(OSError):
        new("opus", model="opus")
    assert whole(on) == before and routes(on, "task_id") == []


# --- the next choice -----------------------------------------------------------------------------------------------------
def test_store_routes_another_model_ends_the_attempt(on, tmp_path):
    t = new(model="sonnet")
    ran(t, tmp_path)
    assert routes(on, "used, ended") == [("sonnet", None)]
    localmodel.set_model(t, config.load(), "sonnet")                                        # the same model: no new choice
    assert len(routes(on, "1")) == 1
    localmodel.set_model(t, config.load(), "opus")
    assert t.data["model"] == "opus" and "model=opus" in t.read("decisions.md")
    assert routes(on, "attempt, chosen, chosen_by, reason, used, ended IS NOT NULL, passed, first_try, tokens, cost_usd::float, work_ms") == [
        (1, "sonnet", "rule", "the config's default", "sonnet", True, None, None, 1000, 0.5, 2000),
        (2, "opus", "orchestrator", "task continue --model", None, False, None, None, None, None, None)]
    ran(t, tmp_path, usd=0.25)
    t.update(status="done")
    assert routes(on, "attempt, used, passed, tokens, cost_usd::float, work_ms")[1] == (2, "opus", True, 1000, 0.25, 2000)     # its own jobs only


def test_store_routes_change_of_model_that_fails_changes_nothing(on):
    t = new(model="sonnet")
    before = whole(on), routes(on, "to_jsonb(routes)::text")
    with mock.patch.object(tasks.Task, "log_decision", side_effect=OSError("gone")), pytest.raises(OSError):
        localmodel.set_model(t, config.load(), "opus")
    assert (whole(on), routes(on, "to_jsonb(routes)::text")) == before


def test_store_routes_facts_are_read_before_the_transaction(on, tmp_path):
    """A lost job: its numbers come from its files, its state from `ps`; the task's row is not locked meanwhile."""
    t = new(model="sonnet")
    j = ran(t, tmp_path)
    j.p("result.json").unlink()
    j.update(status="running", ended_ts=None)
    j.p("runner.pid").write_text(str(os.getpid()))
    seen, start, read = [], subprocess.run, store_routes.jobtokens.of_job

    def run(argv, *a, **kw):
        seen.append(("ps", store_tasks._now.tx is not None))
        return start(argv, *a, **kw)

    def of_job(*a):
        seen.append(("files", store_tasks._now.tx is not None))
        return read(*a)
    with mock.patch.object(subprocess, "run", run), mock.patch.object(store_routes.jobtokens, "of_job", of_job):
        localmodel.set_model(t, config.load(), "opus")
    assert set(seen) == {("ps", False), ("files", False)}
    assert t.data["model"] == "opus" and routes(on, "chosen, ended IS NOT NULL") == [("sonnet", True), ("opus", False)]


# --- how it went -----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("state, verdicts, want", [
    ("done", [("P1", "accepted"), ("P2", "accepted")], (True, True, 1)),
    ("done", [("P1", "rejected"), ("P1", "accepted"), ("P2", "accepted")], (True, False, 2)),
    ("done", [], (True, None, None)),                                                       # no graph.json: not known
    ("abandoned", [("P1", "rejected")], (False, False, 1)),
    ("abandoned", [("P1", "accepted")], (None, None, 1)),                                  # given up for another reason
])
def test_store_routes_the_end_of_a_task(on, tmp_path, state, verdicts, want):
    t = new(model="opus")
    ran(t, tmp_path, verdicts=verdicts)
    t.update(status=state)
    assert routes(on, "passed, first_try, rounds") == [want] and routes(on, "ended IS NOT NULL") == [(True,)]
    ended = routes(on, "to_jsonb(routes)::text")
    t.update(status=state)                                                                  # said twice: the row stays as it is
    assert routes(on, "to_jsonb(routes)::text") == ended


def test_store_routes_never_started_counts_as_nothing(on):
    t = new(model="opus")
    t.update(status="abandoned")
    assert routes(on, "used, ended IS NOT NULL, passed, first_try, tokens, work_ms") == [(None, True, None, None, None, None)]


def test_store_routes_unreadable_numbers_never_stop_an_end(on, tmp_path):
    t = new(model="opus")
    ran(t, tmp_path, verdicts=[("P1", "accepted")])
    with mock.patch.object(store_routes.jobtokens, "of_job", side_effect=ValueError("torn")):
        t.update(status="done")
    assert t.data["status"] == "done" and routes(on, "passed, tokens") == [(True, None)]


def test_store_routes_a_worker_writes_none(on, monkeypatch):
    t = new(model="opus")
    before = whole(on), routes(on, "to_jsonb(routes)::text")

    def refuse():
        raise orch_base.OrchestratorError("inside a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", refuse)
    store_tasks._passed.clear()
    j = jobs.new_job("j", "beacon", model="opus", task=t.id)
    for call in (lambda: store_routes.again(t, "sonnet"), lambda: store_routes.started(t, j, None, status="active"),
                 lambda: t.update(status="done"), lambda: new("opus", model="opus", title="b")):
        with pytest.raises(orch_base.OrchestratorError, match="inside a worker"):
            call()
    assert (whole(on), routes(on, "to_jsonb(routes)::text")) == before


def test_store_routes_off_is_files_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    code = ("import sys\nfrom ccbridge import localmodel, config, store_routes, jobs, tasks\nt = tasks.new_task('x', mode='beacon', model='sonnet')\n"
            "localmodel.set_model(t, config.load(), 'opus')\nj = jobs.new_job('j', 'beacon', task=t.id)\n"
            "store_routes.started(t, j, None, status='active')\nt.update(status='done')\nassert t.data['model'] == 'opus' and t.data['status'] == 'done'\n"
            "assert 'model=opus' in t.read('decisions.md')\nassert not {'psycopg2', 'ccbridge.store_tasks'} & set(sys.modules)\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr


# --- the real commands, the fake beacon --------------------------------------------------------------------------------------
class TestStoreRoutesCommands(store_both.StoreOn, test_small_path.SmallBase):
    def routes(self, columns):
        return self.db.admin(f"SELECT {columns} FROM routes ORDER BY attempt")

    def test_row_is_there_before_the_job(self):
        seen = []

        def spawn(job):
            seen.extend(self.routes("chosen, used"))
            raise OSError("no runner today")
        self.cc("config", "worker_model=opus")
        with mock.patch.object(orch_tasks.jobs, "spawn_runner", spawn), self.assertRaises(OSError):
            orch_tasks.create_task(config.load(), str(self.repo), "x", "spec", CHECKLIST, worktree_mode="yes", window=False)
        self.assertEqual(seen, [("opus", None)])
        self.assertEqual(self.routes("chosen_by, reason, used, ended"), [("rule", "the config's default", None, None)])

    def test_short_path_falls_back_and_is_finished(self):
        t = self.ended()
        self.assertEqual(self.routes("chosen, chosen_by, used"), [("local", "rule", "local")])
        self.cc("tick", "--no-window")
        self.settle(t)
        self.assertEqual(self.routes("chosen, chosen_by, reason, used, passed, ended IS NOT NULL"), [
            ("local", "rule", "the short path: the local model server answers", "local", False, True),
            ("sonnet", "rule", "the short path: the local attempt failed", "sonnet", None, False)])
        self.cc("task", "abandon", t.id, "--why", "the test is over")
        self.assertEqual(self.routes("passed, ended IS NOT NULL")[1], (None, True))
        self.assertEqual(tasks.resolve(t.id).status(), "abandoned")

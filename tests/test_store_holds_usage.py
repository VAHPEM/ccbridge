# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 2.1; step 6c): what a job used is one event for each of its sessions and models, written with its end: also when
the job is continued, its end is told twice, or it comes late from the spool. The rows add up to what `jobtokens` measured."""
import json
import os
import time

import pytest
import store_both
import test_job_usage_complete
from ccbridge import config, jobs, jobtokens, store_spool, store_usage, tasks
from test_job_usage_complete import OPUS, T0, init, msg, result, usage
from test_store_holds_start import clean                                        # noqa: F401 - a fixture
from test_store_tasks_core import on                                            # noqa: F401 - a fixture

HAIKU = "claude-haiku-4-5"
COLUMNS = "ref, job_id, task_id, model, tokens_in, tokens_cached, tokens_out, cost_usd::float8, work_ms, wait_ms, from_role, person, plan_id, repo"


def rows(db):
    names = COLUMNS.replace("::float8", "").split(", ")
    return [dict(zip(names, r)) for r in db.admin(f"SELECT {COLUMNS} FROM events WHERE kind = 'usage' ORDER BY id")]


def line(sid, **models):
    """A session's last word: `models` {name: (in, cache write, cache read, out, usd)}, running totals over the session's life."""
    return init(sid) + json.dumps({
        "type": "result", "session_id": sid, "total_cost_usd": sum(c[4] for c in models.values()), "usage": usage(1, 1, 1, 1),
        "modelUsage": {m: {"inputTokens": c[0], "cacheCreationInputTokens": c[1], "cacheReadInputTokens": c[2], "outputTokens": c[3], "costUSD": c[4]}
                       for m, c in models.items()}}) + "\n"


def job(name, text, cwd="/w/a", **more):
    j = jobs.new_job(name, "claude", cwd=cwd, **more)
    j.p("stream.jsonl").write_text(text)
    return j


def end(j, state="done"):
    j.end(state, dict({"status": state}, **jobtokens.stored(j)))


def test_store_holds_usage_one_row_for_each_model_of_a_session(on):             # noqa: F811
    p = tasks.new_task("a plan", mode="plan")
    t = tasks.new_task("work", repo="/w/a", mode="beacon", plan=p.id)
    j = job("work", line("s1", **{OPUS: (10, 100, 5000, 70, 0.5), HAIKU: (3, 0, 0, 2, 0.01)}), task=t.id, waited_ms=1234)
    end(j)
    a, b = rows(on)
    assert (a["ref"], a["model"], a["tokens_in"], a["tokens_cached"], a["tokens_out"], a["cost_usd"]) == (f"usage:{j.id}:s1:{OPUS}", OPUS, 110, 5000, 70, 0.5)
    assert (b["ref"], b["model"], b["tokens_in"], b["tokens_cached"], b["tokens_out"], b["cost_usd"]) == (f"usage:{j.id}:s1:{HAIKU}", HAIKU, 3, 0, 2, 0.01)
    assert a["work_ms"] >= 0 and a["wait_ms"] == 1234 and b["work_ms"] is b["wait_ms"] is None      # the job's own numbers count once
    for r in (a, b):
        assert (r["job_id"], r["task_id"], r["plan_id"], r["from_role"], r["person"]) == (j.id, t.id, p.id, "builder", "ve")
        assert r["repo"] == on.admin("SELECT repo FROM tasks WHERE id = %s", (t.id,))[0][0]


def test_store_holds_usage_an_end_told_twice_adds_nothing(on):                  # noqa: F811
    j = job("work", line("s1", **{OPUS: (10, 0, 0, 7, 0.5)}))
    key = bytes(on.admin("SELECT spool_key FROM jobs")[0][0])
    end(j)
    was = rows(on)
    more = {"status": "done", "usage": {"models": [{"session": "s1", "model": OPUS, "in": 99, "cached": 0, "out": 99, "usd": 9}]}}
    j.end("done", more)
    store_spool.Spool(j.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": more})
    store_spool.take()
    assert len(was) == 1 and rows(on) == was


@pytest.mark.parametrize("lost", [False, True])
def test_store_holds_usage_an_end_from_the_spool_counts_once(on, lost):         # noqa: F811
    j = job("work", line("s1", **{OPUS: (10, 0, 0, 7, 0.5)}), starter_pid=4194000)
    key = bytes(on.admin("SELECT spool_key FROM jobs")[0][0])
    if lost:                                                                    # another job took its tree: what it had used is counted then
        j.update(created_ts=0)
        job("next", "", starter_pid=os.getpid(), starter_start=jobs.proc_start(os.getpid()))
        assert on.admin("SELECT state FROM jobs WHERE id = %s", (j.id,)) == [("lost",)]
    assert len(rows(on)) == lost
    store_spool.Spool(j.id, key).put({"state": "done", "ended": store_spool._now().isoformat(), "result": dict({"status": "done"}, **jobtokens.stored(j))})
    assert store_spool.take()["taken"] == 1 and j.status() == "done"
    assert [(r["job_id"], r["tokens_in"], r["tokens_out"], r["cost_usd"]) for r in rows(on)] == [(j.id, 10, 7, 0.5)]


def test_store_holds_usage_a_continued_session_counts_what_each_job_added(on):  # noqa: F811
    a = job("first", line("s1", **{OPUS: (10, 0, 100, 7, 0.5)}), session_id="s1")
    end(a)
    b = job("second", line("s1", **{OPUS: (15, 0, 160, 9, 0.8), HAIKU: (1, 0, 0, 1, 0.1)}), session_id="s1", parent=a.id, resume=True)
    end(b, "stopped")
    assert [(r["job_id"], r["model"], r["tokens_in"], r["tokens_cached"], r["tokens_out"], r["cost_usd"]) for r in rows(on)] == [
        (a.id, OPUS, 10, 100, 7, 0.5), (b.id, OPUS, 5, 60, 2, 0.3), (b.id, HAIKU, 1, 0, 1, 0.1)]


def test_store_holds_usage_a_reviewers_is_the_reviewers(on):                    # noqa: F811
    t = tasks.new_task("work", mode="beacon")
    r = tasks.new_task("review", mode="beacon", review_of=t.id)
    end(job("review", line("s1", **{OPUS: (1, 0, 0, 1, 0.1)}), task=r.id))
    assert [x["from_role"] for x in rows(on)] == ["reviewer"]


def test_store_holds_usage_a_job_without_one_and_a_broken_one_write_none(on):   # noqa: F811
    end(job("a", ""))
    for bad in (None, "x", {"models": "x"}, {"models": [None, {"session": 1, "model": "m"}, {"session": "s"}]}):
        j = job("b", "")
        j.end("done", {"status": "done", "usage": bad})
        assert j.status() == "done"
    j = job("c", "")
    j.end("done", {"status": "done", "usage": {"models": [{"session": "s", "model": "m" * 900, "in": -1, "cached": True, "out": 1 << 70, "usd": float("nan")}]}})
    got, = rows(on)
    assert (got["tokens_in"], got["tokens_cached"], got["tokens_out"], got["cost_usd"], len(got["model"])) == (None, None, None, None, 200)


def test_store_holds_usage_a_local_model_costs_nothing():
    by = {"sid:s1": {"local": [5, 0, 0, 2, None]}, "file:/x/y.jsonl": {"m": [1, 0, 0, 0, 0.5]}, "sid:s2": {"m": [0, 0, 0, 0, None]}}
    assert [r["usd"] for r in store_usage.split(by, local=True)] == [0.0, 0.0]
    assert [(r["session"], r["usd"]) for r in store_usage.split(by)] == [("s1", None), ("y.jsonl", 0.5)]


class TestStoreHoldsUsage(store_both.StoreOn, test_job_usage_complete.TestJobUsageComplete):
    """The measuring's own tests once more, with the store on: whatever a job's files look like, its rows add up to what is measured for it."""
    test_usage_sessions_task_sum_and_show = None        # writes a result.json by hand

    def setUp(self):
        super().setUp()
        self.db.admin("DROP INDEX jobs_one_per_tree")       # they put several jobs that never end into one tree
        real = jobtokens.measure

        def measure(j, m=None):
            u = real(j, m)
            if u is not None:
                self.assertEqual([sum(r[k] for r in u["models"]) for k in ("in", "cached", "out")],
                                 [u["input"] + u["cache_write"], u["cache_read"], u["output"]])
                self.assertEqual(len({(r["session"], r["model"]) for r in u["models"]}), len(u["models"]))
                own = sum((u.get("usd_own_by_session") or {}).values())
                self.assertAlmostEqual(sum(r["usd"] or 0 for r in u["models"]), own, msg=u["models"])
            return u
        jobtokens.measure = measure
        self.addCleanup(setattr, jobtokens, "measure", real)


for _n in dir(TestStoreHoldsUsage):                 # the step's check finds them by this name
    if _n.startswith("test_") and getattr(TestStoreHoldsUsage, _n) and not _n.startswith("test_store_holds_usage"):
        setattr(TestStoreHoldsUsage, "test_store_holds_usage" + _n[4:], getattr(TestStoreHoldsUsage, _n))
        setattr(TestStoreHoldsUsage, _n, None)


def test_store_holds_usage_store_off_says_what_it_said(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "h"))
    assert not tasks.on() and config.home() == tmp_path / "h"
    j = job("a", init("s1") + msg("m1", usage(10, 0, 0, 1)) + result(0.5, usage(10, 0, 0, 9), mu=(10, 0, 0, 9), sid="s1"), started_ts=T0, created_ts=time.time())
    u = jobtokens.measure(j)
    assert "models" not in u and (u["input"], u["output"], u["usd"]) == (10, 9, 0.5)

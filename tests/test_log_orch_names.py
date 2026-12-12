# -*- coding: utf-8 -*-
"""The Log view's names (task T5 item 1): `logwho.orch_display` is `names.owner_label` and `logwho.task_display` is
`names.label(repo=True)`, so the Orchestrators stream, its threads and the who-is-doing-what table show P/T names;
a task or plan not numbered yet keeps today's text ("<id> · <title>", the id alone without a dossier). Keyword:
orchlog_names. Hermetic: scratch CCBRIDGE_HOME, fake repos (a `.git` folder)."""
import pytest

from ccbridge import logwho, names, names_store, orch_ident, tasks

PANE, APP = "ccbridge/p3", "app:ai-engineering"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    monkeypatch.delenv(orch_ident.ENV, raising=False)
    orch_ident.forget()
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()
    names_store._roots.clear()
    logwho.forget()
    repo = tmp_path / "ccbridge"
    (repo / ".git").mkdir(parents=True)
    yield repo
    orch_ident.forget()
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()


def numbered(repo, title, **data):
    t = tasks.new_task(title, repo=str(repo), **data)
    names_store.allocate(t)
    return t


def test_orchlog_names_orchestrators_shown_by_their_plan(home):
    numbered(home, "older plan", mode="plan", owner=APP)
    plan = numbered(home, "eureka tab", mode="plan", owner=PANE)
    assert names.ref(plan.id) == "P2"
    assert logwho.orch_display(PANE) == "P2: eureka tab" == names.owner_label(PANE)
    assert logwho.orch_display(PANE, repo=True) == "ccbridge P2: eureka tab"
    assert logwho.orch_display(APP) == "P1: older plan"
    assert logwho.orch_display("app:nobody") == names.owner_label("app:nobody") == "app nobody"
    assert logwho.orch_display("other/p5") == "other · pane 5"
    assert logwho.orch_display(None) == ""


def test_orchlog_names_tasks_and_plans_shown_by_label_with_repo(home):
    plan = numbered(home, "names core", mode="plan", owner=APP)
    t = numbered(home, "short names", plan=plan.id, owner=APP)
    assert logwho.task_display(plan.id) == "ccbridge P1: names core"
    assert logwho.task_display(t.id) == "ccbridge P1 · T1: short names" == names.label(t.id, repo=True)


def test_orchlog_names_not_numbered_keeps_todays_text(home):
    t = tasks.new_task("an old task", repo=str(home))              # no number (yet)
    assert names.number_of(t.id) is None
    assert logwho.task_display(t.id) == f"{t.id} · an old task"
    assert logwho.task_display("t1211-000000-gone") == "t1211-000000-gone"
    assert logwho.task_display("not a task id") == "not a task id" and logwho.task_display(None) == ""


def test_orchlog_names_thread_rows_and_who_table_use_them(home):
    from ccbridge import logorch, orch_comm
    plan = numbered(home, "eureka tab", mode="plan", owner=PANE)
    numbered(home, "tab UI", plan=plan.id, owner=PANE)
    orch_comm.post([PANE, APP], "two tasks both change one file", subject="collision", needs_reply=[PANE, APP])
    (row,) = logorch.query(logorch.ALL, notices=True)["lines"]
    assert row["waiting"] == ["ccbridge · pane 3", "app chat · ai-engineering"]


# --- the who-is-doing-what table (keyword orchlog_who_names; Ve 11 Dec 12:43: "ids everywhere") --------------------
@pytest.fixture
def who_world(home, monkeypatch):
    """Pane ccbridge/p3 owns plan P1 "eureka tab" with task T1 queued for the hold ollama (held by app beta's task
    P2 · T1) and T2 queued for a job slot."""
    from ccbridge import jobs, resources

    class Job:
        def __init__(self, jid, task):
            self.id, self.meta = jid, {"task": task, "status": "running"}

    plan = numbered(home, "eureka tab", mode="plan", owner=PANE)
    q = numbered(home, "tab UI", plan=plan.id, owner=PANE, holds=["ollama"])
    s = numbered(home, "tab CSS", plan=plan.id, owner=PANE)
    bplan = numbered(home, "names", mode="plan", owner=APP)
    other = numbered(home, "names core", plan=bplan.id, owner=APP)
    q.update(status="queued", queued_ts=1.0)
    s.update(status="queued", queued_ts=2.0)
    held = Job("j-b", other.id)
    monkeypatch.setattr(jobs, "active_jobs", lambda: [held] * 9)          # every slot taken
    monkeypatch.setattr(resources, "holders", lambda: {"ollama": [(held, other.id)]})
    monkeypatch.setattr(orch_ident, "live_panes", lambda: {PANE: str(home)})
    logwho.forget()
    return {"plan": plan, "q": q, "s": s, "bplan": bplan, "other": other}


def _row(rows, ident):
    return next(r for r in rows if r["identity"] == ident)


def test_orchlog_who_names_orchestrator_column_names_the_pane_or_chat(who_world):
    rows = logwho.who_table()
    assert _row(rows, PANE)["name"] == "ccbridge · pane 3"
    assert _row(rows, APP)["name"] == "app chat · ai-engineering"


def test_orchlog_who_names_open_plans_and_waits_by_label(who_world):
    r = _row(logwho.who_table(), PANE)
    assert r["plans"] == ["ccbridge P1: eureka tab"]
    assert "ccbridge P1 · T1: tab UI: waits for the hold ollama" in r["waits"], r["waits"]
    assert any(w.startswith("ccbridge P1 · T2: tab CSS: waits for") for w in r["waits"]), r["waits"]


def test_orchlog_who_names_no_long_ids_anywhere(who_world):
    import json
    rows = logwho.who_table()
    text = json.dumps([{k: v for k, v in r.items() if k not in ("identity", "last_seen")} for r in rows],
                      ensure_ascii=False)
    for t in who_world.values():
        assert t.id not in text, (t.id, text)

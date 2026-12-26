# -*- coding: utf-8 -*-
"""`ccbridge log --about TASK` (docs/design/STORE.md 2.3, 3.1; step 5b): a line names a plan or a task, with config `store` "off" and "on".
`log --done` closes a line about one only for the person it belongs to when it is closed; one that names neither, for both."""
import json
import os
import pwd
import subprocess

import pytest

import store_both
import store_cluster
from ccbridge import cli, logs, names, orch_base, overview_logs, store, store_door_client, store_plans, store_tasks, tasks


@pytest.fixture(params=store_both.BOTH)
def w(request, tmp_path, monkeypatch):
    if request.param != "files":
        store_cluster.client()
    home, repo, other = (tmp_path / x for x in ("h", "repo", "other"))
    for d in (home, repo, other):
        d.mkdir(mode=0o700)
    for r in (repo, other):
        subprocess.run(["git", "init", "-q", str(r)], check=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(home))
    monkeypatch.chdir(other)
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda *a, **k: None)
    monkeypatch.setattr(logs, "identity", lambda snapshot=None: ("pane 2", None))
    monkeypatch.setattr(logs, "writer", lambda snapshot=None: "pane 2")
    store_tasks._passed.clear()
    with store_both.setting(request.param, str(home)) as db:
        plan = tasks.new_task("The plan", task_id="t-plan", mode="plan", repo=str(repo))
        task = tasks.new_task("The task", task_id="t-task", mode="beacon", repo=str(repo), plan=plan.id)
        for t in (plan, task):
            names.assign(t.id) if hasattr(names, "assign") else None
        yield type("W", (), {"db": db, "home": home, "repo": os.path.realpath(repo), "other": os.path.realpath(other), "plan": plan, "task": task})
    store_tasks._passed.clear()


@pytest.fixture
def on(w):
    if w.db is None:
        pytest.skip("a line is open or closed only in the store")
    return w


def said(w):
    """[(text, repo's folder, task or plan it names)] of all lines, from where they are kept."""
    if w.db:
        return w.db.admin("SELECT e.text, r.path, coalesce(e.task_id, e.plan_id) FROM events e LEFT JOIN repos r ON r.key = e.repo "
                          "WHERE e.kind IN ('needs-ve', 'milestone') ORDER BY e.id")
    out = [json.loads(ln) for p in (w.home / "logs").glob("*/*.jsonl") for ln in p.read_text().splitlines()]
    return [(d["msg"], d["repo"], d.get("about")) for d in sorted(out, key=lambda d: d["at"])]


def log(*argv):
    return cli.main(["log", *argv])


def second(w, me="ve"):
    """A second person; this process runs as `me`."""
    w.db.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', 'x-bo', 2) ON CONFLICT DO NOTHING")
    w.db.admin("UPDATE people SET account = 'x-' || id")
    w.db.admin("UPDATE people SET account = %s WHERE id = %s", (pwd.getpwuid(os.getuid()).pw_name, me))
    store_door_client.drop()                    # a process of another person's has a line of its own to the door


def test_log_names_task_or_plan_or_neither(w, capsys):
    assert log("--kind", "needs-ve", "--about", "t-task", "Plug the backup disk in") == 0
    assert log("--kind", "milestone", "--about", "t-plan", "The parser reads all files") == 0
    assert log("--kind", "needs-ve", "Renew the certificate") == 0
    assert sorted(said(w)) == sorted([("Plug the backup disk in", w.repo, "t-task"), ("The parser reads all files", w.repo, "t-plan"),
                                      ("Renew the certificate", w.other, None)])


def test_log_names_task_with_a_repository_of_its_own_choice(w):
    assert log("--kind", "needs-ve", "--about", "t-task", "--repo", w.other, "Plug the backup disk in") == 0
    assert said(w) == [("Plug the backup disk in", w.other, "t-task")]


def test_log_names_task_whose_folder_is_gone(w):
    w.task.update(repo=w.repo + "-gone")
    assert log("--kind", "needs-ve", "--about", "t-task", "Plug the backup disk in") == 0
    assert said(w) == [("Plug the backup disk in", w.other, "t-task")]


def test_log_names_task_nobody_knows(w, capsys):
    for bad in ("t-nobody", "../x", "", "P99.T9"):
        assert log("--kind", "needs-ve", "--about", bad, "Plug the backup disk in") == 2, bad
        assert "--about" in capsys.readouterr().err
    assert log("--done", "1", "--about", "t-task") == 2
    assert said(w) == []


def test_log_names_task_the_message_still_names_no_id(w, capsys):
    assert log("--kind", "needs-ve", "--about", "t-task", "P3 waits") == 2 and "internal id" in capsys.readouterr().err


def test_log_names_task_a_reader_of_the_files_gets_its_plan(w, monkeypatch):
    log("--kind", "needs-ve", "--about", "t-task", "Plug the backup disk in")
    log("--kind", "needs-ve", "Renew the certificate")
    monkeypatch.setattr("ccbridge.overview_feed.plan_short", lambda tid: {"t-task": "P7"}[tid])
    if not w.db:
        monkeypatch.setattr(overview_logs, "_keys", lambda: [p.name for p in (w.home / "logs").iterdir() if p.is_dir()])
    import time
    got = {e["text"].split(": ", 1)[1]: e["plan"] for e in overview_logs.log_events(time.time() - 60, time.time())}
    assert {k.strip('"“”'): v for k, v in got.items()} == {"Plug the backup disk in": "P7", "Renew the certificate": ""}


# --- who closes it ------------------------------------------------------------------------------------------------------
def ids(w):
    return [r[0] for r in w.db.admin("SELECT id FROM events WHERE kind = 'needs-ve' ORDER BY id")]


def test_log_names_task_in_the_row_as_an_event_of_its_own(on):
    log("--kind", "needs-ve", "--about", "t-task", "one")
    log("--kind", "needs-ve", "--about", "t-plan", "two")
    log("--kind", "needs-ve", "three")
    log("--kind", "milestone", "--about", "t-task", "four")
    assert on.db.admin("SELECT text, task_id, plan_id, person, to_role FROM events WHERE kind IN ('needs-ve', 'milestone') ORDER BY id") == [
        ("one", "t-task", "t-plan", None, "ve"), ("two", "t-plan", "t-plan", None, "ve"), ("three", None, None, "ve", "ve"),
        ("four", "t-task", "t-plan", "ve", None)]


@pytest.mark.parametrize("about", ["t-task", "t-plan"])
def test_log_names_task_only_its_person_closes_the_line(on, about, capsys):
    second(on)
    log("--kind", "needs-ve", "--about", about, "Plug the backup disk in")
    [ident] = ids(on)
    second(on, me="bo")
    assert log("--done", str(ident)) != 0
    assert "only Ve closes it" in capsys.readouterr().err
    assert on.db.admin("SELECT closed_at FROM events WHERE id = %s", (ident,)) == [(None,)]
    second(on, me="ve")
    assert log("--done", str(ident)) == 0


def test_log_names_task_given_away_the_line_goes_along(on):
    second(on)
    log("--kind", "needs-ve", "--about", "t-task", "Plug the backup disk in")
    on.db.admin("UPDATE tasks SET person = 'bo'")                     # what `plan give` does to a plan and its tasks
    [ident] = ids(on)
    assert log("--done", str(ident)) != 0
    second(on, me="bo")
    assert log("--done", str(ident)) == 0


@pytest.mark.parametrize("closer", ["ve", "bo"])
def test_log_names_task_neither_both_may_close(on, closer):
    second(on)
    log("--kind", "needs-ve", "Renew the certificate")
    second(on, me=closer)
    assert log("--done", str(ids(on)[0])) == 0
    assert on.db.admin("SELECT closed_at IS NOT NULL FROM events WHERE kind = 'needs-ve'") == [(True,)]


def test_log_names_task_not_one_that_is_hidden_or_in_anothers_private_repository(on, capsys):
    store_plans.hide(on.task, "forgotten")
    assert log("--kind", "needs-ve", "--about", "t-task", "Plug the backup disk in") == 2
    second(on)
    on.db.admin("UPDATE tasks SET person = 'bo'")
    on.db.admin("UPDATE repos SET person = 'bo'")
    capsys.readouterr()
    assert log("--kind", "needs-ve", "--about", "t-plan", "Plug the backup disk in") == 2
    assert "no plan or task t-plan on your lists" in capsys.readouterr().err
    assert said(on) == []


def test_log_names_task_a_workers_line_is_its_jobs_alone(on, monkeypatch, capsys):
    monkeypatch.setattr(logs, "identity", lambda snapshot=None: ("t-task/j1", "j1"))
    assert log("--about", "t-plan", "reading the parser") == 2 and "its own job" in capsys.readouterr().err
    assert said(on) == [] and not (on.home / "logs" / "inbox").exists()


def test_log_names_task_store_down_says_so(on, monkeypatch, capsys):
    def down(*a, **k):
        raise store.Down("the store is down")
    monkeypatch.setattr(store_tasks, "rows", down)
    assert log("--kind", "needs-ve", "--about", "t-task", "Plug the backup disk in") != 0
    assert "the store is down" in capsys.readouterr().err

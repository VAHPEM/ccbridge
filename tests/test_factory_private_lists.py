# -*- coding: utf-8 -*-
"""Every command that lists or picks something, run as each of two people on one store: what is in the first one's private repository (jobs with and
without a task, a task, a hold, a process left behind, a pane's status line, a merge queue, an approval) is named to its owner alone. The owner's run is
the control: a command that does not show it to them either proves nothing, and is in `QUIET`, not in `SHOWS`."""
import json
import subprocess
import time

import pytest

from ccbridge import boardpages, cli, cli_account, jobfind, jobs, jobstray, orch_comm, orch_ident, repoid, store, store_people, store_repos
from test_factory_private import on  # noqa: F401 - the fixture

NAME = "hidden-diary"
TASK, LIVE = f"t1-{NAME}", f"j4-{NAME}"
SHOWS = ["list", "list -n 9", "status", "status --json", "result", "digest", "tail", "board", "task list", "task list --all", "resources", "orch list",
         "orch list --json", "stray list", "merge status", "approval list", "approval list --json", "repo clones", "task show last", "plan show last",
         "problems last", "questions last", f"names show {TASK}", "status j3-"]
QUIET = ["repo list", "usage", "usage --json", "ask list", "orch inbox --all", "goal list", "req list", "req bg list", "idea list", "account list",
         "plan orphans", "pause status", "person", "share", "factory status", "names backfill --dry-run"]


@pytest.fixture
def two(on, tmp_path):  # noqa: F811
    d = tmp_path / NAME
    d.mkdir()
    key = repoid.meet(str(d))
    orch_comm._update_status(f"ve:{NAME}/p1", text=f"writes the {NAME}", repo=str(d), last_seen=time.time())
    on.admin("UPDATE repos SET person = 've'")
    on.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', '64002', 2)")
    on.admin("UPDATE people SET account = '64001' WHERE id = 've'")         # ids without an account here
    doc = {"id": TASK, "title": NAME, "repo": str(d), "status": "running", "jobs": [LIVE], "owner": "ve:p1"}
    on.admin("INSERT INTO tasks (id, kind, title, state, repo, doc, created, updated, person) VALUES (%s, 'task', %s, 'running', %s, %s, now(), now(), 've')",
             (TASK, NAME, key, json.dumps(doc)))
    live = {i: subprocess.Popen(["bash", "-c", f"exec -a {i} sleep 120"]) for i in (f"j3-{NAME}", LIVE)}
    try:
        _jobs(on, d, key, live)
        on.admin("INSERT INTO resources (name, capacity) VALUES ('card', 1) ON CONFLICT DO NOTHING")
        on.admin("INSERT INTO holds (resource, job_id, amount, at) VALUES ('card', %s, 1, now())", (f"j3-{NAME}",))
        on.admin("INSERT INTO approvals (what, version, person) VALUES (%s, %s, 've')", (f"merge:{TASK}", "a" * 40))
        on.admin("INSERT INTO kv (key, doc, version, updated) VALUES (%s, %s, 1, now())",
                 (f"mergeq/{NAME}", json.dumps({"name": NAME, "repo": str(d), "kept": []})))
        yield d
    finally:
        for p in live.values():
            p.kill()
            p.wait()


def _jobs(on, d, key, live):  # noqa: F811
    pid = live[LIVE].pid
    left = [[pid, jobs._ps_rows(["-A"])[pid][1], NAME]]
    for i, state, task in ((f"j1-{NAME}", "done", None), (f"j2-{NAME}", "failed", None), (f"j3-{NAME}", "running", None), (LIVE, "running", TASK)):
        doc = {"id": i, "kind": "claude", "title": i, "cwd": str(d), "repo_id": key, "status": state, "person": "ve", "account": "work",
               "stray": left, "holds": ["card"], "started_ts": time.time()}
        doc.update({"task": task} if task else {}, **({"runner_pid": live[i].pid} if i in live else {}))
        res = None if i in live else json.dumps({"result": NAME, "error": NAME})
        on.admin("INSERT INTO jobs (id, task_id, kind, state, host, cwd, doc, person, created, claimed, ended, result) VALUES (%s, %s, 'claude', %s, %s, %s, "
                 "%s, 've', now(), now(), CASE WHEN %s <> 'running' THEN now() END, %s)",
                 (i, task, state, store.host(), str(d) + (task or ""), json.dumps(doc), state, res))


def as_(monkeypatch, who):
    uid = {"ve": 64001, "bo": 64002}[who]
    monkeypatch.setattr(store_people, "viewer", lambda: who)
    monkeypatch.setattr(orch_ident, "person", lambda *a: who)
    monkeypatch.setattr(orch_ident, "acts_for", lambda: (uid, who, who))        # what the core knows of a caller of its door
    boardpages.forget()


def said(capsys, words):
    capsys.readouterr()
    try:
        cli.main(words.split())
    except SystemExit:
        pass
    got = capsys.readouterr()
    return (got.out + got.err).replace(f"'{TASK}'", "what was typed")


def test_factory_private_no_command_that_lists_names_it_to_the_other(two, monkeypatch, capsys):
    as_(monkeypatch, "ve")
    assert [c for c in SHOWS if "diary" not in said(capsys, c)] == []           # the control
    as_(monkeypatch, "bo")
    got = {c: said(capsys, c) for c in SHOWS + QUIET}
    assert {c: t for c, t in got.items() if "diary" in t} == {}
    assert not [c for c, t in got.items() if "Traceback" in t]


def test_factory_private_what_picks_a_job_says_no_id_to_the_other(two, monkeypatch):
    as_(monkeypatch, "bo")
    for ref in (None, "last", "j", "j3-"):
        with pytest.raises(LookupError) as e:
            jobfind.resolve(ref)
        assert "diary" not in str(e.value)
    assert jobfind.resolve(LIVE).id == LIVE                                     # order, not secrecy: a whole id
    assert jobstray.leftovers() == [] and cli_account._running("work") == "a job runs on work"
    as_(monkeypatch, "ve")
    assert jobfind.resolve("j3-").id == f"j3-{NAME}" and jobstray.leftovers() and NAME in cli_account._running("work")


def test_factory_private_a_second_clone_is_as_private(two, tmp_path, monkeypatch):
    clone = str(tmp_path / "copy-of-it")
    as_(monkeypatch, "ve")
    store_repos.change(lambda now: next(iter(now.values())).setdefault("clones", []).append({"machine": None, "path": clone}))
    as_(monkeypatch, "bo")
    assert store_repos.closed_to([clone, str(two), "/free"], "bo") == sorted([clone, str(two)])
    as_(monkeypatch, "ve")
    assert store_repos.closed_to([clone, str(two)], "ve") == []

# -*- coding: utf-8 -*-
"""A message stores the sender's open plans at send time (`from_plans`, `orch_comm.append` via
`orch_owner.open_plans_of`). A system notice stores none; a failing lookup never fails the send. Hermetic: scratch
CCBRIDGE_HOME, fake repo (a `.git` folder)."""
import datetime
import json

import pytest

from ccbridge import config, names, names_store, orch_comm, orch_ident, orch_owner, tasks


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "ccb"
    h.mkdir()
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setenv("HOME", str(tmp_path / "userhome"))
    monkeypatch.delenv(orch_ident.ENV, raising=False)
    for reset in (names._dossiers.clear, names_store._roots.clear, orch_ident.forget):
        reset()
    names._cache.update(key=None, ix=None)
    repo = tmp_path / "alpha"
    (repo / ".git").mkdir(parents=True)
    yield h, repo
    names._cache.update(key=None, ix=None)
    names._dossiers.clear()


def plan(repo, title, owner, created, finished=None):
    """A numbered plan owned by `owner`, its task.json's created / finished set (plans write "+0700", no colon)."""
    t = tasks.new_task(title, repo=str(repo), mode="plan", owner=owner)
    names_store.allocate(t)
    p = config.tasks_dir() / t.id / "task.json"
    d = json.loads(p.read_text())
    d["created"] = created.strftime("%Y-%m-%dT%H:%M:%S%z")
    if finished is not None:
        d.update(status="done", finished=finished.strftime("%Y-%m-%dT%H:%M:%S%z"))
    p.write_text(json.dumps(d))
    return t


def ago(**kw):
    return datetime.datetime.now().astimezone().replace(microsecond=0) - datetime.timedelta(**kw)


def fresh():
    names._dossiers.clear()
    names._cache.update(key=None, ix=None)


def stored():
    p = config.orch_dir() / "messages.jsonl"
    return {x["id"]: x for x in (json.loads(s) for s in p.read_text().splitlines() if s.strip())}


def test_from_plans_stored_with_the_senders_open_plans_only(home):
    _h, repo = home
    mine = plan(repo, "Mine", "alpha/p1", ago(hours=2))
    mine2 = plan(repo, "Mine too", "alpha/p1", ago(hours=1))
    plan(repo, "Done", "alpha/p1", ago(days=2), finished=ago(days=1))
    plan(repo, "Theirs", "alpha/p2", ago(hours=2))
    fresh()
    m = orch_comm.append("alpha/p1", ["alpha/p2"], "hello")
    s = orch_comm.post(["alpha/p1"], "a heads-up")
    st = stored()
    assert st[m["id"]]["from_plans"] == sorted([mine.id, mine2.id]) == m["from_plans"]
    assert "from_plans" not in st[s["id"]]
    other = orch_comm.append("alpha/p3", ["alpha/p1"], "no plans here")
    assert stored()[other["id"]]["from_plans"] == []


def test_from_plans_lookup_raising_still_sends_without_the_key(home, monkeypatch):
    def boom(_ident, limit=20):
        raise RuntimeError("dossiers unreadable")
    monkeypatch.setattr(orch_owner, "open_plans_of", boom)
    m = orch_comm.append("alpha/p1", ["alpha/p2"], "sent anyway")
    assert "from_plans" not in m and "from_plans" not in stored()[m["id"]]
    assert stored()[m["id"]]["text"] == "sent anyway"

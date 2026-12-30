# -*- coding: utf-8 -*-
"""A repository that is private to one person and has no task, only a conversation or an entry in the Terminal's list: runs.json does not name it to
anybody else (`webpeople.closed`)."""
import json

import pytest

from ccbridge import cli, jobfind, orch_base, orch_ident, repoid, store, store_people, store_repos, webpeople, webruns, websums


@pytest.fixture
def on(store_db, tmp_path, monkeypatch):
    (tmp_path / "store-home" / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_ident, "identity", lambda: "repo/p1")
    return store_db


def used(n):
    return {w: dict(websums.empty(), input=n, total=n, sessions=1) for w in ("tokens_7d", "tokens_24h")}


def doc(paths):
    rows = [{"project": p.name, "repo": str(p)} for p in paths]
    return {"repos": rows[:2], "usage": {
        "total_7d": dict(websums.empty(), total=30), "other_repos": rows[2:], "by_repo": [{"project": p.name, "total_7d": 10} for p in paths],
        "people": [{"person": "ve", **used(30), "repos": [{"repo": repoid.key(str(p)), "name": p.name, **used(10)} for p in paths]}]}}


def test_factory_private_repository_without_a_task_is_not_named(on, tmp_path):
    free, listed, talked = (tmp_path / n for n in ("free-one", "listed-secret", "talked-secret"))
    for p in (free, listed, talked):
        p.mkdir()
        repoid.meet(str(p))
    on.admin("UPDATE repos SET person = 've' WHERE path LIKE '%%secret'")
    d = doc([free, listed, talked])
    before = json.dumps(d)
    seen = webpeople.closed(d, "bo")
    text = json.dumps(seen)
    assert "secret" not in text and not any(repoid.key(str(p)) in text for p in (listed, talked)) and "free-one" in text
    row = seen["usage"]["people"][0]
    assert [(r["name"], r["repo"] != "", r["tokens_7d"]["total"]) for r in row["repos"]] == [("free-one", True, 10), ("other", False, 20)]
    assert row["tokens_7d"]["total"] == 30 and [r["project"] for r in seen["usage"]["by_repo"]] == ["free-one"]
    assert json.dumps(d) == before and webpeople.closed(d, "ve") == d


def test_factory_private_registry_entry_is_not_in_runs_json(on, tmp_path, monkeypatch):
    p = tmp_path / "listed-secret"
    p.mkdir()
    repoid.meet(str(p))
    on.admin("UPDATE repos SET person = 've'")
    monkeypatch.setattr(webruns, "registry", lambda: [{"path": str(p)}])
    (tmp_path / "runs").mkdir()
    assert "listed-secret" in json.dumps(webruns.runs_doc(str(tmp_path / "runs"), person="ve"))
    assert "listed-secret" not in json.dumps(webruns.runs_doc(str(tmp_path / "runs"), person="bo"))


def test_factory_private_a_store_that_is_away_shows_no_name(on, tmp_path, monkeypatch):
    p = tmp_path / "listed-secret"
    p.mkdir()
    d = doc([p])

    def away(*a):
        raise store.Down("away")
    monkeypatch.setattr(store_repos, "closed_to", away)
    with pytest.raises(store.StoreError):
        webpeople.closed(d, "bo")


def test_factory_private_the_door_tells_nobody_the_others_repositories(on, tmp_path, monkeypatch):
    free, secret = tmp_path / "free-one", tmp_path / "listed-secret"
    for p in (free, secret):
        p.mkdir()
        repoid.meet(str(p))
    on.admin("UPDATE repos SET person = 've' WHERE path LIKE '%%secret'")
    key = repoid.key(str(secret))
    assert key in store_repos.rows()                                # this process itself: all of them
    on.admin("UPDATE people SET account = '64001' WHERE id = 've'")          # ids without an account here: their number is the name
    on.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', '64002', 2)")
    monkeypatch.setattr(orch_ident, "acts_for", lambda: (64002, "bo", "bo"))
    assert "secret" not in json.dumps(store_repos.rows()) and len(store_repos.rows()) == 1
    sent = []
    store_repos.change(lambda now: sent.append(json.dumps(now)))            # what the door sends for a change
    assert "free-one" in sent[0] and "secret" not in sent[0]
    with pytest.raises(store.StoreError, match="somebody else's alone"):
        store_repos.change(lambda now: now.update({key: {"clones": [{"machine": None, "path": "/x"}]}}))
    assert store_repos.closed_to([], "bo") == [] and store_repos.closed_to([key, str(free)], "bo") == [key]
    assert store_repos.closed_to([key], "ve") == [key]              # who asks is the door's word, not the argument's
    monkeypatch.setattr(orch_ident, "acts_for", lambda: (64001, "ve", "ve"))
    assert key in store_repos.rows() and store_repos.closed_to([key], "ve") == []


def test_factory_private_the_core_keeps_a_table_for_each_caller(on, tmp_path, monkeypatch):
    p = tmp_path / "listed-secret"
    p.mkdir()
    key = repoid.meet(str(p))
    on.admin("UPDATE repos SET person = 've'")
    for who, sees in ((None, True), ("bo", False), ("ve", True), ("bo", False), (None, True)):
        monkeypatch.setattr(orch_ident, "acts_for", lambda who=who: who and (1000, who, who))
        assert (key in repoid.table().rows) is sees, who


def test_factory_private_what_the_core_has_a_copy_of_can_not_become_private(tmp_path, monkeypatch):
    """Every account can read the copy: "private" would be a word that is not true."""
    from ccbridge import cli_repo, corehome, mergeq_hand, store_people, termrepos
    monkeypatch.setattr(store_people, "writer", lambda _what: (None, "ve"))
    monkeypatch.setattr(termrepos, "resolve", lambda ref: str(tmp_path))
    monkeypatch.setattr(termrepos, "known", lambda p: True)
    monkeypatch.setattr(corehome, "is_person", lambda: True)
    monkeypatch.setattr(repoid, "meet", lambda p: "0123456789ab")
    monkeypatch.setattr(mergeq_hand, "COPIES", str(tmp_path))
    (tmp_path / "index.json").write_text(json.dumps({"0123456789ab": {"dir": "x.git", "branch": "main"}}))
    with pytest.raises(ValueError, match="cannot be private. Nothing was changed"):
        cli_repo._share("x", True)


def test_factory_private_a_job_of_no_task_is_on_its_persons_list_alone(on, tmp_path, monkeypatch, capsys):
    """The trial found it: `ccbridge list` named the folder, `ccbridge status` without an id its title."""
    free, secret = tmp_path / "free-one", tmp_path / "listed-secret"
    for p in (free, secret):
        p.mkdir()
        repoid.meet(str(p))
    on.admin("UPDATE repos SET person = 've' WHERE path LIKE '%%secret'")
    on.admin("INSERT INTO people (id, name, slots) VALUES ('bo', 'Bo', 2)")
    for i, p, state in (("j1-free", free, "done"), ("j2-over", secret, "done"), ("j3-runs", secret, "running")):
        doc = json.dumps({"kind": "claude", "title": i, "cwd": str(p), "repo_id": repoid.key(str(p)), "status": state})
        on.admin("INSERT INTO jobs (id, kind, state, host, cwd, doc, person, created, ended) VALUES (%s, 'claude', %s, 'h', %s, %s, 've', now(), "
                 "CASE WHEN %s = 'done' THEN now() END)", (i, state, str(p), doc, state))
    for who, ids in (("bo", ["j1-free"]), ("ve", ["j1-free", "j2-over", "j3-runs"])):
        monkeypatch.setattr(store_people, "viewer", lambda who=who: who)
        assert [j.id for j in jobfind.shown()] == ids and jobfind.resolve().id == ids[-1]
        assert cli.main(["list"]) == 0
        out = capsys.readouterr().out
        assert "free-one" in out and ("secret" in out) is (who == "ve")

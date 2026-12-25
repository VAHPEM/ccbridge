# -*- coding: utf-8 -*-
"""ccbridge/store_people.py against the suite's own PostgreSQL: the rules for two people (docs/design/STORE.md 2 and 3.2), and the
commands `ccbridge share`, `repo share` and `repo private`, with the store on and off."""
import contextlib
import json
import os
import pwd
import re
import subprocess
import sys
import threading

import pytest

import store_cluster
from ccbridge import cli, logs, orch_base, orch_ident, store, store_people, termrepos

ME = pwd.getpwuid(os.getuid()).pw_name
TASK = ("INSERT INTO tasks (id, kind, title, state, repo, plan_id, review_of, doc, created, updated, ended, person) VALUES "
        "(%(id)s, %(kind)s, 't', 'active', %(repo)s, %(plan)s, %(of)s, '{}', now(), now(), %(ended)s, %(person)s)")
JOB = ("INSERT INTO jobs (id, task_id, kind, state, host, cwd, wants, doc, created, person) VALUES "
       "(%(id)s, %(task)s, 'beacon', %(state)s, 'h', %(cwd)s, %(wants)s, '{}', now(), %(person)s)")


class Two:
    """Ve and Bo, whose accounts are other names than this process's, so each test says who acts."""

    def __init__(self, db):
        self.db = db
        self.w = store.Writer("ve")
        self.run("UPDATE people SET account = 'x-ve', slots = 2")
        self.run("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', 'x-bo', 2)")

    def run(self, sql, args=None):
        with self.w.transaction() as tx:
            return tx.run(sql, args)

    def all(self, sql, args=None):
        with store.reader() as r:
            return [tuple(x.values()) for x in r.all(sql, args)]

    def do(self, fn, *args):
        with self.w.transaction() as tx:
            return fn(tx, *args)

    def task(self, tid, person="ve", kind="task", repo=None, plan=None, of=None, ended=None):
        self.run(TASK, {"id": tid, "kind": kind, "repo": repo, "plan": plan, "of": of, "ended": ended, "person": person})

    def job(self, jid, task=None, person="ve", state="queued", cwd=None, wants=()):
        self.run(JOB, {"id": jid, "task": task, "state": state, "cwd": cwd, "wants": list(wants), "person": person})

    def repo(self, name, person=None):
        self.run("INSERT INTO repos (key, path, name, person) VALUES (%(k)s, %(p)s, %(n)s, %(who)s)", {"k": "k-" + name, "p": "/" + name, "n": name, "who": person})

    def whose(self, table="tasks"):
        return dict(self.all(f"SELECT id, person FROM {table}"))


@pytest.fixture
def two(store_db):
    return Two(store_db)


def refused(two, match, fn, *args):
    """The refusal leaves the tables as they were."""
    look = lambda: [two.db.admin(f"SELECT to_jsonb(t)::text FROM {t} t ORDER BY 1") for t in ("people", "tasks", "jobs", "repos", "events", "holds")]
    before = look()
    with pytest.raises(store.StoreError, match=match):
        two.do(fn, *args)
    assert look() == before


# --- who ---------------------------------------------------------------------------------------------------------------
def test_store_people_the_only_one_is_meant_without_a_question(store_db):
    with store.reader() as r:
        assert store_people.me(r) == "ve" and [p["id"] for p in store_people.people(r)] == ["ve"]


def test_store_people_with_two_the_account_says_who(two):
    refused(two, f"account {ME} is no active person", store_people.me)
    two.run("UPDATE people SET account = NULL WHERE id = 've'")
    refused(two, "is no active person", store_people.me)            # nobody is guessed
    two.run("UPDATE people SET account = %(a)s WHERE id = 'bo'", {"a": ME})
    assert two.do(store_people.me) == "bo"
    two.run("UPDATE people SET state = 'left', slots = 0 WHERE id = 'bo'")
    two.run("UPDATE people SET account = 'x-ve' WHERE id = 've'")
    refused(two, "is no active person", store_people.me)            # one who left is nobody


# --- own, shared, private ----------------------------------------------------------------------------------------------
def test_store_people_shared_both_see_and_change_only_the_owner_starts(two):
    two.repo("open")
    two.task("t", repo="k-open")
    for who in ("ve", "bo"):
        assert two.do(store_people.sees, who, "k-open") and two.do(store_people.sees, who, "unknown")
        assert two.do(store_people.check_change, who, "t")["person"] == "ve"
    assert two.do(store_people.check_start, "ve", "t")["id"] == "t"
    refused(two, "t is Ve's: a job starts only for a plan of one's own", store_people.check_start, "bo", "t")
    with pytest.raises(LookupError, match="no task or plan zz"):
        two.do(store_people.check_change, "ve", "zz")


@pytest.mark.parametrize("ref", ["k-mine", "/mine"])
def test_store_people_private_is_for_its_person_alone(two, ref):
    two.repo("mine", "ve")
    two.task("t", repo=ref), two.task("free")
    assert two.do(store_people.sees, "ve", ref) and not two.do(store_people.sees, "bo", ref)
    lists = {who: [i for i, in two.all(f"SELECT id FROM tasks t WHERE {store_people.sees_sql('t.repo')} ORDER BY id", {"person": who})]
             for who in ("ve", "bo")}
    assert lists == {"ve": ["free", "t"], "bo": ["free"]}
    assert two.do(store_people.check_start, "ve", "t")
    for check in (store_people.check_change, store_people.check_start):
        refused(two, "t is in a private repository of somebody else", check, "bo", "t")


def test_store_people_nobody_gets_open_work_in_anothers_private_repository(two):
    two.repo("mine", "ve")
    for ref in ("k-mine", "/mine"):
        with pytest.raises(store.StoreError, match=f"repository {ref} is private to ve: share it first"):
            two.task("t", "bo", repo=ref)
    assert two.whose() == {}


# --- the claim ---------------------------------------------------------------------------------------------------------
def test_store_people_a_job_is_claimed_once_by_its_persons_runner(two):
    two.task("t"), two.job("j", "t", wants=["vm"]), two.job("k", "t", wants=["vm"])
    assert not two.do(store_people.claim, "j", "bo")
    assert two.do(store_people.claim, "j", "ve") and not two.do(store_people.claim, "j", "ve")
    assert two.all("SELECT state, claimed IS NOT NULL FROM jobs WHERE id = 'j'") == [("starting", True)]
    assert two.all("SELECT resource, job_id FROM holds") == [("vm", "j")]
    assert not two.do(store_people.claim, "k", "ve")                # its hold is taken


def test_store_people_two_claims_at_once_one_gets_the_job(two):
    two.job("j")
    got, start = [], threading.Barrier(2)

    def go():
        start.wait()
        got.append(two.do(store_people.claim, "j", "ve"))
        store.close()
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts], [t.join(30) for t in ts]
    assert sorted(got) == [False, True]


def test_store_people_one_tree_one_job(two):
    two.job("a", cwd="/w"), two.job("b", cwd="/w")
    assert two.do(store_people.claim, "a", "ve")
    refused(two, "has that row already", store_people.claim, "b", "ve")


def test_store_people_shares_and_idle_slots(two):
    for i in range(5):
        two.job(f"v{i}"), two.job(f"b{i}", person="bo")
    two.run("UPDATE people SET seen = now()")
    take = lambda who, *ids: [i for i in ids if two.do(store_people.claim, i, who)]
    assert take("ve", "v0", "v1", "v2") == ["v0", "v1"]             # Bo's jobs wait: his two slots stay his
    two.run("UPDATE people SET seen = NULL WHERE id = 'bo'")        # his runner is off
    assert take("ve", "v2", "v3", "v4") == ["v2", "v3"]             # four slots there are
    two.run("UPDATE people SET seen = now()")
    assert take("bo", "b0") == []
    two.run("UPDATE jobs SET state = 'done', ended = now() WHERE id = 'v0'")
    assert take("ve", "v4") == [] and take("bo", "b0") == ["b0"]    # the freed one goes to him who has less than his share


def test_store_people_a_claimed_job_stays_with_who_began_it(two):
    two.task("t"), two.job("j", "t")
    assert two.do(store_people.claim, "j", "ve")
    with pytest.raises(store.StoreError, match="job j runs as ve"):
        two.run("UPDATE jobs SET person = 'bo' WHERE id = 'j'")
    two.run("INSERT INTO events (kind, from_role, actor, trust, text, job_id, tokens_out) VALUES ('usage', 'builder', 'x', 'ccbridge', 'u', 'j', 5)")
    assert two.all("SELECT person FROM events") == [("ve",)]


def test_store_people_no_claim_in_anothers_private_repository(two):
    two.repo("r"), two.task("t", repo="k-r"), two.job("j", "t", person="bo")
    two.run("UPDATE repos SET person = 've'")
    assert not two.do(store_people.claim, "j", "bo")
    two.run("UPDATE repos SET person = NULL")
    assert two.do(store_people.claim, "j", "bo")


# --- a plan changes hands ----------------------------------------------------------------------------------------------
@pytest.fixture
def plan(two):
    """Ve's plan p in the shared repository r: task a runs (ja) and has a queued job (qa) and a review ra, b is over, z is no part of it."""
    two.repo("r")
    two.task("p", kind="plan", repo="k-r"), two.task("a", repo="k-r", plan="p"), two.task("b", repo="k-r", plan="p", ended="now")
    two.task("ra", kind="review", repo="k-r", of="a"), two.task("z", repo="k-r")
    two.job("ja", "a", state="running"), two.job("qa", "a"), two.job("qr", "ra"), two.job("qz", "z")
    return two


@pytest.mark.parametrize("by, text", [("ve", "plan given to Bo"), ("bo", "plan taken over from Ve")])
def test_store_people_a_plan_changes_hands(plan, by, text):
    assert plan.do(store_people.give, "p", "bo", by) is True
    assert plan.whose() == {"p": "bo", "a": "bo", "ra": "bo", "b": "ve", "z": "ve"}
    assert plan.whose("jobs") == {"ja": "ve", "qa": "bo", "qr": "bo", "qz": "ve"}        # what runs ends under him who began it
    assert plan.all("SELECT kind, text, plan_id, person FROM events") == [("decision", text, "p", by)]
    assert plan.do(store_people.check_start, "bo", "a")
    refused(plan, "a is Bo's", store_people.check_start, "ve", "a")
    assert plan.do(store_people.give, "p", "bo", "bo") is False and len(plan.all("SELECT 1 AS x FROM events")) == 1


def test_store_people_who_may_not_give_or_get(plan):
    plan.run("INSERT INTO people (id, name, account, slots) VALUES ('cy', 'Cy', 'x-cy', 1), ('al', 'Al', 'x-al', 0)")
    plan.run("UPDATE people SET state = 'left' WHERE id = 'al'")
    refused(plan, "p is Ve's: only its owner gives it away", store_people.give, "p", "cy", "bo")
    refused(plan, "nobody here is al; there is ve, bo, cy", store_people.give, "p", "al", "ve")
    refused(plan, "nobody here is xx", store_people.give, "p", "xx", "ve")
    refused(plan, "a is no plan", store_people.give, "a", "bo", "ve")
    plan.run("UPDATE tasks SET ended = now() WHERE id = 'p'")
    refused(plan, "p is over", store_people.give, "p", "bo", "ve")


@pytest.mark.parametrize("by", ["ve", "bo"])
def test_store_people_a_plan_in_a_private_repository_stays(plan, by):
    plan.do(lambda tx: tx.run("UPDATE repos SET person = 've'"))
    refused(plan, "r is private to Ve, who has to run ccbridge repo share r first", store_people.give, "p", "bo", by)
    with pytest.raises(store.StoreError, match="repository k-r is private to ve: share it first"):      # the database itself says no too
        plan.run(store_people.GIVE, {"plan": "p", "to": "bo"})
    assert set(plan.whose().values()) == {"ve"}


# --- repositories and shares -------------------------------------------------------------------------------------------
def test_store_people_a_repository_goes_private_and_back(two):
    p = "/somewhere/demo"
    assert two.do(store_people.share_repo, p, "ve") is False and two.all("SELECT 1 AS x FROM repos") == []        # unknown is shared
    assert two.do(store_people.private_repo, p, "ve") is True and two.do(store_people.private_repo, p, "ve") is False
    assert two.all("SELECT key, path, name, person FROM repos") == [(logs.repo_key(p), p, "demo", "ve")]
    for fn in (store_people.share_repo, store_people.private_repo):
        refused(two, "demo is private to Ve: only Ve can change that", fn, p, "bo")
    assert two.do(store_people.share_repo, p, "ve") is True and two.do(store_people.share_repo, p, "ve") is False
    assert two.all("SELECT text, person FROM events ORDER BY id") == [("demo: private", "ve"), ("demo: shared", "ve")]


@pytest.mark.parametrize("ref", ["k-r", "/r"])
def test_store_people_not_private_while_another_works_in_it(two, ref):
    two.repo("r"), two.task("t", "bo", repo=ref)
    refused(two, r"Bo has open work in r \(t\)", store_people.private_repo, "/r", "ve")
    with pytest.raises(store.StoreError, match="has open work of somebody else than ve"):               # the database itself says no too
        two.run("UPDATE repos SET person = 've'")
    two.run("UPDATE tasks SET ended = now()")
    assert two.do(store_people.private_repo, "/r", "ve") is True


def test_store_people_first_private_waits_for_new_work(two):
    """A repository the store has not met: whoever comes second waits, and is refused."""
    p, got = "/somewhere/demo", []
    key = logs.repo_key(p)

    def other(fn, *args):
        def go():
            try:
                with store.Writer("x").transaction() as tx:
                    fn(tx, *args)
                got.append("saved")
            except store.StoreError as e:
                got.append(str(e))
            finally:
                store.close()
        t = threading.Thread(target=go)
        t.start()
        t.join(0.7)
        assert t.is_alive() and not got, got                                            # it waits
        return t
    new = lambda tx, tid, repo: tx.run(TASK, {"id": tid, "kind": "task", "repo": repo, "plan": None, "of": None, "ended": None, "person": "bo"})
    with two.w.transaction() as tx:
        new(tx, "t1", key)
        t = other(store_people.private_repo, p, "ve")
    t.join(20)
    assert "has open work of somebody else than ve" in got.pop() and two.all("SELECT 1 AS x FROM repos") == []
    two.run("UPDATE tasks SET ended = now()")
    for tid, repo in (("t2", key), ("t3", p)):
        with two.w.transaction() as tx:
            assert store_people.private_repo(tx, p, "ve") is True
            t = other(new, tid, repo)
        t.join(20)
        assert "is private to ve" in got.pop()
        two.db.admin("DELETE FROM repos")
    assert two.whose() == {"t1": "bo"}


def test_store_people_a_renamed_repository_goes_along(two):
    old, new = "/somewhere/demo", "/somewhere/demo2"
    keys = logs.repo_key(old), logs.repo_key(new)
    rows = lambda: two.all("SELECT key, path, name, person FROM repos ORDER BY path")
    tasks = lambda: dict(two.all("SELECT id, repo FROM tasks"))
    two.task("k", repo=keys[0]), two.task("p", repo=old), two.task("else", repo="k-other"), two.task("over", repo=keys[0], ended="now")
    two.do(store_people.move_repo, old, new, "ve")                                      # no row: its tasks go along all the same
    assert rows() == [] and tasks() == {"k": keys[1], "p": new, "else": "k-other", "over": keys[1]}
    two.do(store_people.move_repo, new, old, "ve")
    two.do(store_people.private_repo, old, "ve")
    refused(two, "demo is private to Ve: only Ve can change that", store_people.move_repo, old, new, "bo")
    two.do(store_people.move_repo, old, new, "ve")
    assert rows() == [(keys[1], new, "demo2", "ve")] and tasks()["k"] == keys[1]
    refused(two, "demo2 is private to Ve", store_people.move_repo, "/somewhere/bos", new, "bo")          # a row whose folder is gone
    two.do(store_people.move_repo, "/somewhere/shared", new, "ve")
    assert rows() == [(keys[1], new, "demo2", None)]                                    # what comes in was shared, and stays so
    two.do(store_people.private_repo, old, "ve")
    two.do(store_people.move_repo, old, new, "ve")
    assert rows() == [(keys[0], old, "demo", None), (keys[1], new, "demo2", "ve")]      # the folder left behind is nobody's
    two.do(store_people.share_repo, new, "ve"), two.task("bos", "bo", repo=keys[1])
    two.db.admin("UPDATE tasks SET ended = now() WHERE person = 've'")
    two.do(store_people.private_repo, old, "ve")
    refused(two, "has open work of somebody else than ve", store_people.move_repo, old, new, "ve")


def test_store_people_slots(two):
    rows = two.do(store_people.set_slots, {"ve": 3, "bo": 5}, "ve")
    assert store_people.slots_text(rows) == "worker slots: ve 3, bo 5 (together 8)"
    two.do(store_people.set_slots, {"bo": 5}, "ve")                                     # as it was: no second event
    assert two.all("SELECT kind, text FROM events") == [("decision", "worker slots: ve 3, bo 5 (together 8)")]
    refused(two, "nobody here is al; there is ve, bo", store_people.set_slots, {"ve": 1, "al": 1}, "ve")
    refused(two, "nothing would ever start", store_people.set_slots, {"ve": 0, "bo": 0}, "ve")


@pytest.mark.parametrize("words", [["ve"], ["ve="], ["=3"], ["ve=-1"], ["ve=1.5"], ["ve=1001"], ["ve=1", "ve=2"], ["ve=²"]])
def test_store_people_slots_are_written_plainly(words):
    with pytest.raises(orch_base.OrchestratorError, match="give each person once, as PERSON=NUMBER"):
        store_people.parse_slots(words)


# --- the commands, store on and off ------------------------------------------------------------------------------------
def prepare(value, tmp_path, monkeypatch):
    home = tmp_path / "store-home"
    (home / "config.json").write_text(json.dumps({"store": value}))
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)                # the suite may run below a worker
    monkeypatch.setattr(orch_ident, "identity", lambda: orch_ident.UNKNOWN)
    demo = tmp_path / "demo"
    demo.mkdir()
    (home / "term").mkdir()
    (home / "term" / "repos.json").write_text(json.dumps({"repos": [{"name": "demo", "path": str(demo)}]}))
    return value


@pytest.fixture(params=["off", "on"])
def setting(request, store_db, tmp_path, monkeypatch):
    return prepare(request.param, tmp_path, monkeypatch)


def run(capsys, *argv):
    code = cli.main(list(argv))
    got = capsys.readouterr()
    return code, got.out, got.err


COMMANDS = [(["share"], "worker slots: ve 24 (together 24)\n"),
            (["share", "ve=10"], "worker slots: ve 10 (together 10)\n"),
            (["repo", "share", "demo"], "demo was already shared: everybody here sees it and works in it\n"),
            (["repo", "private", "demo"], "demo is private to Ve: on nobody else's lists, and nobody else works in it\n"),
            (["repo", "private", "demo"], "demo was already private to Ve: on nobody else's lists, and nobody else works in it\n"),
            (["repo", "share", "demo"], "demo is shared: everybody here sees it and works in it\n")]


def test_store_people_commands(setting, store_db, capsys, monkeypatch):
    tables = lambda: store_db.admin("SELECT (SELECT json_agg(p)::text FROM people p), (SELECT json_agg(r)::text FROM repos r), "
                                    "(SELECT json_agg(e)::text FROM events e)")
    before = tables()
    if setting == "off":
        def no(*a, **kw):
            raise AssertionError("looked at the store")
        for name in ("client", "place", "open_connection"):
            monkeypatch.setattr(store, name, no)
    for argv, line in COMMANDS:
        code, out, err = run(capsys, *argv)
        if setting == "on":
            assert (code, out, err) == (0, line, ""), argv
        else:
            assert (code, out) == (2, "") and err.count("\n") == 1, argv
            assert "the store is off (config store=off)" in err and "nothing was changed" in err, argv
    if setting == "off":
        assert tables() == before
    else:
        assert store_db.admin("SELECT actor, from_role, text FROM events ORDER BY id") == [
            ("ve", "ve", "worker slots: ve 10 (together 10)"), ("ve", "ve", "demo: private"), ("ve", "ve", "demo: shared")]


def test_store_people_a_renamed_repository_stays_private(setting, store_db, capsys, monkeypatch, tmp_path):
    new = str(tmp_path / "demo2")
    if setting == "on":
        assert run(capsys, "repo", "private", "demo")[0] == 0
    code, out, err = run(capsys, "repo", "rename", "demo", "demo2")
    assert (code, err) == (0, "") and out == f"renamed {tmp_path / 'demo'} -> {new}\n" and os.path.isdir(new)
    if setting == "off":
        assert store_db.admin("SELECT 1 AS x FROM repos") == []
        return
    assert store_db.admin("SELECT key, path, name, person FROM repos") == [(logs.repo_key(new), new, "demo2", "ve")]
    with store.reader() as r:
        assert not any(store_people.sees(r, "bo", x) for x in (logs.repo_key(new), new))
    assert "was already private to Ve" in run(capsys, "repo", "private", "demo2")[1]

    def broken(*a):
        raise store.Down("the store is down")
    with monkeypatch.context() as m:                                                    # away after the folder was moved: moved back
        m.setattr(store_people, "move_repo", broken)
        code, out, err = run(capsys, "repo", "rename", "demo2", "demo3")
    assert code == 2 and "rolled back" in err and "the store is down" in err and os.path.isdir(new)
    store_db.admin("UPDATE people SET account = 'x-ve'")               # now somebody else runs the command
    store_db.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', %(me)s, 2)", {"me": ME})
    monkeypatch.setattr("ccbridge.termrename._stop_panes", broken)                      # refused before a pane is stopped
    code, out, err = run(capsys, "repo", "rename", "demo2", "demo3")
    assert code == 2 and "demo2 is private to Ve: only Ve can change that" in err and os.path.isdir(new)


def lose_answer(monkeypatch, error, when, then=None, saved=True):
    """The next transaction of `factory` after which `when()` holds is really saved (or not: `saved`), then
    `error` is raised as if its answer was lost; `then` is what every later one raises."""
    real, lost = store._transaction, []

    @contextlib.contextmanager
    def transaction(role, *a, **kw):
        if lost and then:
            raise then
        with real(role, *a, **kw) as tx:
            yield tx
            if role == "factory" and not lost and not saved:
                lost.append(1)
                raise error
        if role == "factory" and not lost and when():
            lost.append(1)
            raise error
    monkeypatch.setattr(store, "_transaction", transaction)
    return lost


@pytest.mark.parametrize("how", ["back", "interrupt", "not saved", "away"])
def test_store_people_a_rename_whose_commit_answer_is_lost(how, store_db, capsys, monkeypatch, tmp_path):
    old, new = str(tmp_path / "demo"), str(tmp_path / "demo2")
    prepare("on", tmp_path, monkeypatch)
    assert run(capsys, "repo", "private", "demo")[0] == 0
    store_db.admin(TASK, dict(id="t1", kind="task", repo=logs.repo_key(old), plan=None, of=None, ended=None, person="ve"))
    rows = lambda: store_db.admin("SELECT r.key, path, name, r.person, t.repo FROM repos r, tasks t")
    before = rows()
    with monkeypatch.context() as m:
        error = KeyboardInterrupt() if how == "interrupt" else store.Down("it broke while saving")
        lost = lose_answer(m, error, lambda: rows()[0][1] == new, store.Down("still away") if how == "away" else None, how != "not saved")
        code, out, err = run(capsys, "repo", "rename", "demo", "demo2")
    assert lost and os.path.isdir(old) and not os.path.exists(new)
    log = (tmp_path / "store-home" / "term" / "rename.log").read_text()
    if how == "away":                                                                   # nobody can say, so what to do is said
        assert code == 2 and "partially rolled back" in err and f"run ccbridge repo private {old} when" in err and err.strip()[-60:] in log
        assert run(capsys, "repo", "private", "demo")[0] == 0
    else:
        assert rows() == before and code == 2 and "rolled back" in err and "partially" not in err and "FAILED" in log
    with store.reader() as r:
        assert not any(store_people.sees(r, "bo", x) for x in (logs.repo_key(old), old))


def test_store_people_a_rename_refused_after_the_panes_stopped_says_so(store_db, capsys, monkeypatch, tmp_path):
    prepare("on", tmp_path, monkeypatch)

    def stop(*paths):                                                                   # the store goes away while one pane stops
        def away(*a, **kw):
            raise store.Down("the store is down")
        monkeypatch.setattr(store, "_transaction", away)
        return [("k", 1)]
    monkeypatch.setattr("ccbridge.termrename._stop_panes", stop)
    code, out, err = run(capsys, "repo", "rename", "demo", "demo2")
    why = "rename refused after stopping the panes: the store is down; 1 pane(s) were stopped: start them again"
    assert (code, out) == (2, "") and why in err and (tmp_path / "demo").is_dir()
    assert termrepos.rename_status(str(tmp_path / "demo"))["reason"] == why
    log = (tmp_path / "store-home" / "term" / "rename.log").read_text()
    assert "FAILED" in log and why in log


def test_store_people_a_pane_s_detached_rename_too(setting, store_db, capsys, tmp_path):
    """The helper runs outside its pane with the pane's CLAUDECODE, so it looks like a worker; its command was guarded before."""
    if setting == "on":
        assert run(capsys, "repo", "private", "demo")[0] == 0
    r = subprocess.run([sys.executable, "-m", "ccbridge.termrename", "--helper", "0", str(tmp_path / "demo"), "demo2"], cwd=store_cluster.ROOT,
                       env=store_db.env(CLAUDECODE="1", CCBRIDGE_RENAME_GRACE="0"), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and (tmp_path / "demo2").is_dir(), r.stderr
    assert store_db.admin("SELECT name, person FROM repos") == ([("demo2", "ve")] if setting == "on" else [])


def test_store_people_commands_refuse_what_they_do_not_know(setting, store_db, capsys, monkeypatch):
    for argv, why in ((["share", "ve"], "PERSON=NUMBER"), (["repo", "private", "nosuch"], "no repo ccbridge knows is nosuch")):
        code, out, err = run(capsys, *argv)
        assert (code, out) == (2, "") and (why in err or setting == "off"), argv
    if setting == "on":
        assert run(capsys, "share", "bo=1")[0] == 1
        monkeypatch.setattr(orch_ident, "identity", lambda: "demo/p1")                  # a pane acts for him, under its own name
        assert run(capsys, "repo", "private", "demo")[0] == 0
        assert store_db.admin("SELECT actor, from_role, person FROM events") == [("demo/p1", "orchestrator", "ve")]
    assert store_db.admin("SELECT slots FROM people") == [(24,)]


def test_store_people_commands_are_refused_in_a_worker(setting, store_db, capsys, monkeypatch):
    def no():
        raise orch_base.OrchestratorError("refused: a worker")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", no)
    monkeypatch.setattr("ccbridge.orchestrator.refuse_inside_worker", no)
    for argv in (["share"], ["share", "ve=1"], ["repo", "private", "demo"], ["repo", "share", "demo"]):
        assert run(capsys, *argv)[::2] == (2, "ccbridge: refused: a worker\n"), argv


TODAY = [["repo", "list"], ["repo", "list", "--json"], ["task", "list"], ["task", "list", "--all"], ["list"], ["resources"], ["board"], ["tick"],
         ["goal", "list"], ["req", "list"], ["idea", "list"], ["merge", "status"], ["names", "backfill", "--dry-run"], ["orch", "list"],
         ["task", "show", "nosuch"], ["repo", "rename", "nosuch", "x"], ["repo", "forget", "/nosuch"], ["store", "migrate"]]


def test_store_people_one_person_alone_sees_nothing_of_it(store_db, tmp_path, capsys, monkeypatch):
    """Commands of today: the same output with the store on and off, and no word about people."""
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr("ccbridge.orchestrator.refuse_inside_worker", lambda: None)
    monkeypatch.setattr(orch_ident, "identity", lambda: orch_ident.UNKNOWN)
    got = {}
    for value in ("off", "on"):
        (tmp_path / "store-home" / "config.json").write_text(json.dumps({"store": value}))
        got[value] = [(argv, *run(capsys, *argv)) for argv in TODAY]
    strip = lambda rows: [[re.sub(r"\d\d:\d\d(:\d\d)?", "<T>", x) if isinstance(x, str) else x for x in r] for r in rows]
    assert strip(got["on"]) == strip(got["off"])
    for argv, _, out, err in got["on"]:
        said = (out + err).replace(os.getcwd(), "")                                     # the checkout's folder may be named anything
        assert not re.search(r"\b(person|people|private|slots? of|give|shared?)\b", said, re.I), (argv, out, err)

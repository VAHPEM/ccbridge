# -*- coding: utf-8 -*-
"""Short names and repositories with config `store` "on" (docs/design/STORE.md 5, step 5b): the tests of the files once more, then what only the store has:
an event and a person for each number, two processes at once, a rename that was killed before the store followed."""
import os
import subprocess
import sys
import threading
import time
from unittest import mock

import pytest

import door_case
import store_both
import test_names
import test_names_backfill
import test_names_cli
from ccbridge import (box, logs, logwho, names, names_store, orch_base, orch_ident, orch_plans, store, store_names, store_people, store_tasks, tasks,
                      termalias, termrepos, watch_round)


# --- the tests of the files, with the store on ----------------------------------------------------------------------------
class NamesOn:
    """For a class whose setUp makes a home and no `test_ccbridge.Base`."""

    def setUp(self):
        real = test_names.NamesBase.setUp

        def base(test):                             # before a subclass's setUp makes its first plan
            real(test)
            test.db = store_both.turn_on(test.home)
            test.addCleanup(test.db.drop)
            test.addCleanup(store.close)
            for p in (mock.patch.object(orch_base, "refuse_inside_worker"), mock.patch.object(box, "on", lambda cfg=None: False)):
                p.start()
                test.addCleanup(p.stop)
            store_tasks._passed.clear()
            test.addCleanup(store_tasks._passed.clear)
        with mock.patch.object(test_names.NamesBase, "setUp", base):
            super().setUp()

    def tearDown(self):
        left = [n for n in ("names.json", "names.lock") if (self.home / n).exists()]
        super().tearDown()
        self.assertEqual(left, [], "files whose place is a table")


class TestAllocOn(NamesOn, test_names.TestAlloc):
    test_names_alloc_failure_never_raises = None           # breaks the write of names.json; below: test_store_names_no_event_no_number


class TestResolveOn(NamesOn, test_names.TestResolve):
    pass


class TestLabelOn(NamesOn, test_names.TestLabel):
    pass


class TestOwnerOn(NamesOn, test_names.TestOwner):
    pass


class TestOrderOn(NamesOn, test_names.TestOrder):
    pass


class TestNamesCliOn(store_both.StoreOn, test_names_cli.TestNamesCli):
    pass


class TestNamesCmdOn(store_both.StoreOn, test_names_cli.TestNamesCmd):
    pass


# --- only the store -------------------------------------------------------------------------------------------------------
@pytest.fixture
def on(store_db, tmp_path, monkeypatch):
    (tmp_path / "store-home" / "config.json").write_text('{"store": "on"}', encoding="utf-8")
    monkeypatch.setattr(orch_base, "refuse_inside_worker", lambda: None)            # the suite may run below a job's runner
    monkeypatch.setattr(box, "on", lambda cfg=None: False)
    monkeypatch.setattr(orch_ident, "identity", lambda: "repo/p1")
    monkeypatch.delenv("CCBRIDGE_ORCH", raising=False)
    names._cache.update(key=None, ix=None)
    store_tasks._passed.clear()
    yield store_db
    store_tasks._passed.clear()


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "work" / "repo" / ".git").mkdir(parents=True)
    return str(tmp_path / "work" / "repo")


def make(repo, title="a plan", **data):
    t = tasks.new_task(title, repo=repo, **dict({"mode": "plan"}, **data))
    names_store.allocate(t)
    return t


def named(db):
    return db.admin("SELECT item_id, kind, n, parent, title FROM names ORDER BY created, item_id")


def second_person(db, whose_repo=None):
    db.admin("UPDATE people SET account = %s", (store_people.pwd.getpwuid(os.getuid()).pw_name,))
    db.admin("INSERT INTO people (id, name, account, slots) VALUES ('bo', 'Bo', 'nobody-here', 1)")
    if whose_repo:
        db.admin("INSERT INTO repos (key, path, name, person) VALUES (%s, %s, 'theirs', 'bo')", (logs.repo_key(whose_repo), whose_repo))


def test_store_names_a_number_is_a_row_with_its_event_and_person(on, repo):
    p = make(repo)
    t = make(repo, "work", mode="beacon", plan=p.id)
    r = make(repo, "look", mode="beacon", review_of=t.id)
    assert [x[1:] for x in named(on)] == [("plan", 1, None, "a plan"), ("task", 1, p.id, "work"), ("review", 1, t.id, None)]
    got = on.admin("SELECT e.task_id, e.plan_id, e.text, e.person, e.actor, e.from_role FROM events e JOIN names n ON n.item_id = e.task_id "
                   "WHERE e.text LIKE '%%: named %%' ORDER BY e.id")
    who = ("ve", "repo/p1", "orchestrator" if door_case.wanted() else "ccbridge")          # at the door it is said in the person's name
    assert got == [(p.id, p.id, "a plan: named P1", *who), (t.id, p.id, f"work: named T1 of {p.id}", *who), (r.id, None, f"look: named R1 of {t.id}", *who)]
    orch_plans.rename_dossier(p, "a better title")
    assert names.label(p.id) == "P1: a better title" and named(on)[0][4] == "a better title"
    assert on.admin("SELECT person, from_role FROM events WHERE text LIKE '%%short name%%'") == [("ve", "orchestrator")]
    assert not [n for n in os.listdir(store_both.config.home()) if n.startswith("names")]


def test_store_names_no_event_no_number_and_no_gap(on, repo, monkeypatch):
    make(repo)
    p = tasks.new_task("second", repo=repo, mode="plan")
    with monkeypatch.context() as m:
        m.setattr(store_tasks, "event", mock.Mock(side_effect=store.StoreError("no")))
        assert names_store.allocate(p) is False
        with pytest.raises(store.StoreError):
            orch_plans.rename_dossier(p, "other")
    assert len(named(on)) == 1 and p.data["title"] == "second"
    q = make(repo, "third")
    assert names.ref(q.id) == "P2" and names.ref(p.id) == p.id
    assert names_store.allocate(p) and names.ref(p.id) == "P3"
    assert names_store.allocate(p) is False


def test_store_names_the_title_and_its_copy_change_together(on, repo, monkeypatch):
    p = make(repo)
    monkeypatch.setattr(store_names, "retitle", mock.Mock(side_effect=store.StoreError("no")))
    with pytest.raises(store.StoreError):
        orch_plans.rename_dossier(p, "other")
    assert p.data["title"] == "a plan"


def test_store_names_two_processes_never_get_the_same_number(on, repo, tmp_path):
    """Processes, not threads: they start together (a pipe), each makes plans of its own."""
    code = ("import sys\nfrom ccbridge import names_store, orch_base, tasks\norch_base.refuse_inside_worker = lambda: None\n"
            "ts = [tasks.new_task(f'{sys.argv[2]} {i}', task_id=f't1225-{sys.argv[2]}-{i}', repo=sys.argv[1], mode='plan') for i in range(8)]\n"
            "print('ready', flush=True)\nsys.stdin.readline()\nassert all([names_store.allocate(t) for t in ts])\n")
    import store_cluster
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(store_cluster.ROOT), store_cluster.client()]))
    ps = [subprocess.Popen([sys.executable, "-c", code, repo, str(k)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                           env=env, cwd=str(store_cluster.ROOT)) for k in range(4)]
    for p in ps:
        assert p.stdout.readline() == "ready\n", p.stderr.read()
    for p in ps:
        p.stdin.write("go\n")
        p.stdin.flush()
    for p in ps:
        assert p.communicate(timeout=60)[1] == "" and p.returncode == 0
    assert sorted(r[2] for r in named(on)) == list(range(1, 33))


def test_store_names_two_transactions_the_second_waits_for_the_first(on, repo):
    """The one under way holds the lock: another thread's number comes after it, and is not the same."""
    a, b = (tasks.new_task(x, repo=repo, mode="plan") for x in "ab")
    inside, out = threading.Event(), []

    def other():
        inside.wait(10)
        out.append(names_store.allocate(b))
        store.close()
    th = threading.Thread(target=other)
    th.start()
    with store_tasks.transaction():
        assert names_store.allocate(a)
        inside.set()
        time.sleep(0.3)
        assert not out
    th.join(20)
    assert out == [True] and (names.ref(a.id), names.ref(b.id)) == ("P1", "P2")


def test_store_names_server_down_task_stays_unnumbered_backfill_numbers_it(on, repo, monkeypatch):
    p = tasks.new_task("one", repo=repo, mode="plan")
    with monkeypatch.context() as m:
        m.setattr(store_names, "changing", mock.Mock(side_effect=store.Down("away")))
        assert names_store.allocate(p) is False
    q = make(repo, "two")
    before = on.admin("SELECT next FROM counters")
    assert names_store.backfill(dry_run=True) == ([p.id], 1) and on.admin("SELECT next FROM counters") == before
    assert names_store.backfill() == ([p.id], 1) and names_store.backfill() == ([], 2)
    assert (names.ref(q.id), names.ref(p.id)) == ("P1", "P2")


def test_store_names_hidden_and_private_are_on_no_list(on, repo, tmp_path):
    a, b = make(repo, "a", owner="repo/p1", status="active"), make(repo, "b", owner="repo/p1", status="active")
    assert names.plans_order("repo") == [b.id, a.id] and names.owner_label("repo/p1") == "P1 + P2"
    tasks.store_plans().hide(b, "forgotten")
    assert names.plans_order("repo") == [a.id] and names.owner_label("repo/p1") == "P1: a"
    assert names.ref(b.id) == "P2"                                      # its number stays its own
    assert names.ref(make(repo, "c").id) == "P3"
    second_person(on)
    on.admin("UPDATE tasks SET person = 'bo'")
    on.admin("UPDATE repos SET person = 'bo'")
    assert names.plans_order("repo") == [] and names.ref(a.id) == a.id
    with pytest.raises(names.RefError):
        names.resolve("repo:P1")
    assert not names_store.allocate(a, want=("p0",))


def test_store_names_one_question_per_round(on, repo):
    for i in range(5):
        make(repo, str(i), owner="repo/p1", status="active")
    real, asked = store_tasks.rows, []
    with mock.patch.object(store_tasks, "rows", lambda sql, args=None: asked.append(sql) or real(sql, args)):
        with watch_round.one():
            for _ in range(50):
                names.index()
        assert len([x for x in asked if "counters" in x]) == 1


def test_store_names_logwho_reads_the_row(on, repo):
    t = tasks.new_task("Fix it", repo=repo, mode="beacon")
    r = tasks.new_task("Look", repo=repo, mode="beacon", review_of=t.id)
    assert (logwho.who(t.id + "/j1"), logwho.who(r.id)) == ("Worker · Fix it", "Reviewer · Look")
    with mock.patch.object(store_tasks, "data", side_effect=store.Down("away")):
        assert logwho.who(t.id).startswith("Worker · ")


# --- a rename that was killed ------------------------------------------------------------------------------------------
def killed(old, new, **more):
    """The status of a rename whose process is gone: the folder has moved, the store has not followed."""
    ino = os.stat(old).st_ino
    os.rename(old, new)
    p = subprocess.Popen([sys.executable, "-c", ""])
    p.wait()
    termrepos.set_status(old, state="renaming", pid=p.pid, inode=ino, old_path=old, path=new, name=os.path.basename(new), at=time.time(), **more)


def test_store_names_killed_rename_is_followed_once(on, repo):
    p = make(repo)
    on.admin("UPDATE repos SET person = 've'")
    new = os.path.join(os.path.dirname(repo), "better")
    killed(repo, new)
    termalias.follow()
    assert on.admin("SELECT key, path, name, person FROM repos") == [(logs.repo_key(new), new, "better", "ve")]
    assert on.admin("SELECT repo FROM tasks") == [(logs.repo_key(new),)]
    names._cache.update(key=None, ix=None)
    assert names.number_of(p.id)["repo"] == "better"
    os.makedirs(os.path.join(repo, ".git"))                             # another repository, later, at the old path
    q = tasks.new_task("later", repo=repo, mode="plan")
    os.rename(repo, repo + ".gone")
    termalias.follow()
    assert on.admin("SELECT repo FROM tasks WHERE id = %s", (q.id,)) == [(logs.repo_key(repo),)]


def test_store_names_killed_rename_waits_while_the_old_path_is_taken(on, repo):
    make(repo)
    new = os.path.join(os.path.dirname(repo), "better")
    killed(repo, new)
    os.makedirs(repo)
    termalias.follow()
    assert on.admin("SELECT path FROM repos") == [(repo,)]


def test_store_names_the_next_tick_follows(on, repo):
    from ccbridge import store_intake
    make(repo)
    new = os.path.join(os.path.dirname(repo), "better")
    killed(repo, new)
    assert store_intake.tick_lines() == []
    assert on.admin("SELECT path FROM repos") == [(new,)]


def test_store_names_spellings_know_the_stores_repositories(on, repo):
    link = os.path.join(os.path.dirname(repo), "link")
    os.symlink(repo, link)
    on.admin("INSERT INTO repos (key, path, name) VALUES ('k', %s, 'link')", (link,))
    assert link in termalias.spellings(repo, [])

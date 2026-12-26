# -*- coding: utf-8 -*-
"""ccbridge/store.py against the suite's own PostgreSQL: connect, reader, writer, job_writer, `change` (compare-and-set, one retry, a
ref makes it once), the refusals, and that a home never reaches another home's store."""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time

import pytest

import store_cluster
from ccbridge import jobs, orch_base, store

TASK = "INSERT INTO tasks (id, kind, title, state, doc, created, updated) VALUES (%(id)s, 'task', 't', 'open', %(doc)s, now(), now())"
JOB = ("INSERT INTO jobs (id, task_id, kind, state, host, runner_pid, runner_start, doc, created) "
       "VALUES (%(id)s, 'a', 'beacon', 'running', %(host)s, %(pid)s, %(start)s, '{}', now())")


@pytest.fixture
def w(store_db):
    w = store.writer("pane 1")
    with w.transaction() as tx:
        tx.run(TASK, {"id": "a", "doc": {"n": 1, "ü": "é"}})
    return w


def task(tid="a"):
    with store.reader() as r:
        return r.one("SELECT * FROM tasks WHERE id = %(id)s", {"id": tid})


def count(what="events"):
    with store.reader() as r:
        return r.one(f"SELECT count(*) AS n FROM {what}")["n"]


def break_connections(db):
    db.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (db.name,))


def test_store_client_writes_and_reads(w):
    assert task()["doc"] == {"n": 1, "ü": "é"} and task()["version"] == 1
    before = task()["updated"]
    row = w.change("tasks", "a", 1, lambda tx, row: {"state": "done", "doc": dict(row["doc"], n=2)})
    assert (row["version"], row["state"], row["doc"]["n"]) == (2, "done", 2) and row["updated"] > before
    assert task() == row


def test_store_client_reader_cannot_write(w):
    with pytest.raises(store.StoreError):
        with store.reader() as r:
            r.run("UPDATE tasks SET state = 'x'")
    with pytest.raises(store.StoreError):
        with store.reader() as r:
            r.all("SELECT spool_key FROM jobs")
    with pytest.raises(ValueError):
        with store.reader() as r:
            r.event("state", "ccbridge", "x")
    assert task()["state"] == "open"


def test_store_client_an_error_rolls_the_whole_transaction_back(w):
    with pytest.raises(KeyError):
        with w.transaction() as tx:
            tx.run("UPDATE tasks SET state = 'x'")
            tx.event("state", "ccbridge", "x")
            raise KeyError("mine")
    assert task()["state"] == "open" and count() == 0


def test_store_client_a_stale_version_is_a_conflict(w):
    w.change("tasks", "a", 1, lambda tx, row: {"state": "b"})
    ran = []
    with pytest.raises(store.Conflict):
        w.change("tasks", "a", 1, lambda tx, row: ran.append(1) or {"state": "c"})
    assert not ran and task()["state"] == "b"
    assert w.change("tasks", "a", None, lambda tx, row: {"state": "d"})["version"] == 3
    with pytest.raises(LookupError):
        w.change("tasks", "none", None, lambda tx, row: {})
    assert w.change("tasks", "a", 3, lambda tx, row: None)["version"] == 3


def test_store_client_change_refuses_what_it_cannot_set(w):
    for new in ({"version": 9}, {"id": "b"}, {"state = 'x' --": 1}):
        with pytest.raises(ValueError):
            w.change("tasks", "a", 1, lambda tx, row: new)
    with pytest.raises(ValueError):
        w.change("events", 1, None, lambda tx, row: {})
    with pytest.raises(ValueError):                     # a ref without its event would be made twice
        w.change("tasks", "a", 1, lambda tx, row: {"state": "x"}, ref="r")
    assert task()["version"] == 1


def test_store_client_parallel_changes_lose_none(w, store_db):
    def add():
        try:
            me = store.Writer("thread")
            for _ in range(20):
                me.change("tasks", "a", None, lambda tx, row: {"doc": dict(row["doc"], n=row["doc"]["n"] + 1)})
        finally:
            store.close()
    ts = [threading.Thread(target=add) for _ in range(6)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert task()["doc"]["n"] == 121 and task()["version"] == 121


def test_store_client_a_ref_is_made_once(w):
    def go(tx, row):
        tx.event("state", "ccbridge", "one more", task_id="a", ref="x:1")
        return {"doc": dict(row["doc"], n=row["doc"]["n"] + 1)}
    assert w.change("tasks", "a", None, go, ref="x:1")["version"] == 2
    assert w.change("tasks", "a", None, go, ref="x:1")["version"] == 2      # the repeat finds its event
    assert task()["doc"]["n"] == 2 and count() == 1
    with pytest.raises(store.Duplicate) as e:
        with w.transaction() as tx:
            tx.event("state", "ccbridge", "again", ref="x:1")
    assert e.value.rule == "events_ref_key"


@pytest.mark.parametrize("version", [1, None])
@pytest.mark.parametrize("saved", [True, False])
def test_store_client_a_ref_saved_by_a_parallel_caller(w, store_db, version, saved):
    """The second caller waits for the row; it returns what the first one saved, or makes the change when that one gave up."""
    inside, go, out = threading.Event(), threading.Event(), {}

    def change(name):
        def fn(tx, row):
            tx.event("state", "ccbridge", name, task_id="a", ref="spool:1")
            if name == "first":
                inside.set()
                go.wait(10)
                if not saved:
                    raise KeyError("gave up")
            return {"state": name}
        try:
            out[name] = store.Writer(name).change("tasks", "a", version, fn, ref="spool:1")
        except Exception as e:
            out[name] = e
        finally:
            store.close()
    ts = [threading.Thread(target=change, args=(n,)) for n in ("first", "second")]
    ts[0].start()
    assert inside.wait(10)
    ts[1].start()
    end = time.monotonic() + 4
    while not store_db.admin("SELECT 1 FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'", (store_db.name,)):
        assert time.monotonic() < end, out
        time.sleep(0.02)
    go.set()
    [t.join() for t in ts]
    assert out["second"] == task() and task()["version"] == 2 and count() == 1, out
    assert task()["state"] == ("first" if saved else "second")


def test_store_client_a_swallowed_error_is_no_success(w):
    with w.transaction() as tx:
        tx.event("state", "ccbridge", "one", ref="r")
    with pytest.raises(store.StoreError, match="nothing was saved"):
        with w.transaction() as tx:
            tx.run("UPDATE tasks SET state = 'done'")
            with pytest.raises(store.client().Error):
                tx.event("state", "ccbridge", "again", ref="r")
    assert task()["state"] == "open" and count() == 1
    assert w.change("tasks", "a", 1, lambda tx, row: {"state": "b"})["version"] == 2       # the connection is good again


def test_store_client_sweep_survives_a_folder_that_goes(monkeypatch):
    gone = f"{store_cluster.BASE}/ccb-pg-{os.getuid()}-999999999-1"
    monkeypatch.setattr(store_cluster.glob, "glob", lambda *a, **k: [gone])
    store_cluster.sweep()
    assert not os.path.exists(gone)


def test_store_client_a_broken_connection_is_tried_once_more(w, store_db):
    """Only with a version or a ref; without one the caller hears of it."""
    calls = []

    def go(tx, row):
        calls.append(1)
        if len(calls) == 1:
            break_connections(store_db)
        return {"state": f"try {len(calls)}"}
    assert w.change("tasks", "a", 1, go)["state"] == "try 2" and len(calls) == 2
    del calls[:]
    with pytest.raises(store.Down) as e:
        w.change("tasks", "a", None, go)
    assert len(calls) == 1 and task()["version"] == 2 and "docker compose -f" in str(e.value)
    calls[:] = []

    def always(tx, row):
        calls.append(1)
        break_connections(store_db)
        return {"state": "never"}
    with pytest.raises(store.Down):
        w.change("tasks", "a", 2, always)
    assert len(calls) == 2 and task()["version"] == 2


class LostAnswer:
    """A connection whose first commit is done in the server, but its answer never arrives."""
    left = 1

    def __init__(self, conn):
        self._c = conn

    def __getattr__(self, name):
        return getattr(self._c, name)

    def commit(self):
        self._c.commit()
        if LostAnswer.left:
            LostAnswer.left -= 1
            self._c.close()
            raise store.client().OperationalError("server closed the connection unexpectedly")


@pytest.mark.parametrize("ref", [None, "r:1"])
def test_store_client_a_lost_answer_is_not_done_twice(w, monkeypatch, ref):
    LostAnswer.left, calls = 1, []
    real = store._connection
    monkeypatch.setattr(store, "_connection", lambda *a, **k: LostAnswer(real(*a, **k)))

    def go(tx, row):
        calls.append(1)
        tx.event("state", "ccbridge", "x", ref=ref)
        return {"doc": dict(row["doc"], n=row["doc"]["n"] + 1)}
    assert w.change("tasks", "a", 1, go, ref=ref)["doc"]["n"] == 2
    assert len(calls) == 1 and count() == 1 and LostAnswer.left == 0
    LostAnswer.left = 1                                 # a plain transaction is not repeated: the text says look
    with pytest.raises(store.Down, match="while saving"):
        with w.transaction() as tx:
            tx.event("state", "ccbridge", "y")
    assert count() == 2


def test_store_client_a_restarted_server_is_not_noticed_between_transactions(w, store_db):
    break_connections(store_db)
    with w.transaction() as tx:
        tx.event("state", "ccbridge", "x")
    assert count() == 1


def test_store_client_a_held_row_says_so(w, store_db):
    store_db.admin(f"ALTER DATABASE {store_db.name} SET lock_timeout = '100ms'")
    store.close()
    out = []

    def other():
        try:
            store.Writer("x").change("tasks", "a", None, lambda tx, row: {"state": "x"})
        except store.StoreError as e:
            out.append(str(e))
        finally:
            store.close()
    with w.transaction() as tx:
        tx.run("UPDATE tasks SET state = 'held'")
        t = threading.Thread(target=other)
        t.start(), t.join()
    assert "nothing was changed" in out[0] and task()["state"] == "held"


def test_store_client_one_transaction_at_a_time_in_a_thread(w):
    with pytest.raises(RuntimeError, match="already open"):
        with w.transaction():
            with w.transaction():
                pass
    with w.transaction() as tx:                         # a reader inside a writer has a connection of its own
        tx.run("UPDATE tasks SET state = 'x'")
        assert task()["state"] == "open"
    assert task()["state"] == "x"


def test_store_client_a_fork_gets_a_connection_of_its_own(w, store_db):
    code = ("import os, sys\nfrom ccbridge import store\nw = store.Writer('p')\n"
            "def add():\n    w.change('tasks', 'a', None, lambda tx, row: {'doc': dict(row['doc'], n=row['doc']['n'] + 1)})\n"
            "add()\npid = os.fork()\nadd()\nif not pid: sys.exit(0)\n"
            "assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0\nadd()\n")
    p = subprocess.run([sys.executable, "-c", code], env=store_db.env(), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert task()["doc"]["n"] == 5


def test_store_client_events_carry_the_writer(w):
    with w.transaction() as tx:
        tx.event("handover", "orchestrator", "build it", to_role="builder", task_id="a", model="opus")
        for bad in ({"actor": "ve"}, {"text) VALUES (1": 1}):
            with pytest.raises(ValueError):
                tx.event("state", "ccbridge", "x", **bad)
    with store.reader() as r:
        e = r.one("SELECT * FROM events")
    assert (e["actor"], e["trust"], e["to_role"], e["model"]) == ("pane 1", "ccbridge", "builder", "opus")
    with pytest.raises(store.StoreError):               # history: no UPDATE for `factory`
        with w.transaction() as tx:
            tx.run("UPDATE events SET text = 'other'")


# --- a job's runner ----------------------------------------------------------------------------------------------------
def add_job(w, jid="j", pid=None, start=None, host=None):
    with w.transaction() as tx:
        tx.run(JOB, {"id": jid, "host": host or store.host(), "pid": pid or os.getpid(), "start": start or jobs.proc_start(os.getpid())})


def test_store_client_job_writer_writes_its_own_job(w):
    add_job(w)
    j = store.job_writer("j")
    assert j.job(lambda tx, row: {"state": "done", "result": {"ok": True}, "ended": "now"})["result"] == {"ok": True}
    assert j.task(state="review", ledger={"done": 1, "total": 2})["doc"] == {"n": 1, "ü": "é", "ledger": {"done": 1, "total": 2}}
    assert j.event("usage", "builder", "one session", ref="u:1", tokens_in=5) and not j.event("usage", "builder", "again", ref="u:1")
    with store.reader() as r:
        e = r.one("SELECT actor, job_id, task_id FROM events")
    assert e == {"actor": "job j", "job_id": "j", "task_id": "a"}
    for new in ({"runner_pid": 1}, {"task_id": None}, {"spool_key": b"x"}, {"wants": ["vm"]}):
        with pytest.raises(ValueError):
            j.job(lambda tx, row: new)
    with pytest.raises(ValueError):
        j.event("state", "builder", "x", job_id="other")
    assert not hasattr(j, "transaction") and not hasattr(j, "change")


def test_store_client_job_writer_is_for_the_runner_only(w, store_db):
    add_job(w, "other", pid=1)
    add_job(w, "reused", start="Thu Jan  1 00:00:00 1970")
    add_job(w, "far", host="another-host")
    for jid in ("other", "reused", "far", "none"):
        with pytest.raises(store.StoreError, match="not the runner"):
            store.job_writer(jid)
    add_job(w)
    j = store.job_writer("j")                           # a child of the runner (its worker) is another process
    p = subprocess.run([sys.executable, "-c", "from ccbridge import store; store.job_writer('j')"], env=store_db.env(),
                       capture_output=True, text=True, timeout=60)
    assert p.returncode and "not the runner" in p.stderr
    with w.transaction() as tx:                         # recover gave the job to another runner meanwhile
        tx.run("UPDATE jobs SET runner_pid = 1 WHERE id = 'j'")
    with pytest.raises(store.StoreError, match="not the runner"):
        j.job(lambda tx, row: {"state": "done"})


# --- refusals ----------------------------------------------------------------------------------------------------------
def test_store_client_writer_refuses_a_worker(store_db, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_KILL_TAG", "job-of-a-worker")
    with pytest.raises(orch_base.OrchestratorError, match="not for the worker"):
        store.writer("pane 1")


def test_store_client_a_server_that_is_away(store_db):
    at = json.loads(open(os.path.join(store_db.home, "store", "server.json")).read())
    at.update(run="/nonexistent/no-run", stack="/srv/x")
    open(os.path.join(store_db.home, "store", "server.json"), "w").write(json.dumps(at))
    t = time.monotonic()
    with pytest.raises(store.Down) as e:
        with store.reader(wait=0.3):
            pass
    assert 0.3 <= time.monotonic() - t < 5
    assert str(e.value) == (f"the store is down (no socket at {at['run']}/.s.PGSQL.5432). Start it: "
                            "docker compose -f /srv/x/compose.yaml up -d")
    assert isinstance(e.value, orch_base.OperationFailed) and store.WAIT == 5.0         # exit 1


def test_store_client_a_wrong_password_is_no_waiting_and_not_shown(store_db):
    p = os.path.join(store_db.home, "store", "factory_read.pass")
    open(p, "w").write("wrong-one\n")
    with pytest.raises(store.StoreError, match="refused the login of factory_read") as e:
        with store.reader(wait=30):
            pass
    assert not isinstance(e.value, store.Down) and "wrong-one" not in str(e.value)


def test_store_client_password_files_must_be_ours_alone(store_db, tmp_path):
    p = os.path.join(store_db.home, "store", "factory.pass")
    os.chmod(p, 0o640)
    with pytest.raises(store.StoreError, match="chmod 600"):
        store.password("factory")
    real = tmp_path / "elsewhere"
    real.write_text("x")
    os.unlink(p), os.symlink(real, p)
    with pytest.raises(store.StoreError, match="cannot read"):
        store.password("factory")
    os.unlink(p), os.mkfifo(p, 0o600)
    with pytest.raises(store.StoreError, match="plain file"):
        store.password("factory")


def test_store_client_a_home_without_or_with_anothers_store(store_db, tmp_path, monkeypatch):
    copy = tmp_path / "copy"
    subprocess.run(["cp", "-a", store_db.home, str(copy)], check=True)
    monkeypatch.setenv("CCBRIDGE_HOME", str(copy))
    with pytest.raises(store.StoreError, match="a copy never uses"):
        store.place()
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "new"))
    with pytest.raises(store.StoreError, match="ccbridge store setup"):
        store.writer("x").transaction().__enter__()


def test_store_client_missing_client_names_the_command(store_db, tmp_path):
    env = dict(os.environ, CCBRIDGE_HOME=store_db.home, PYTHONPATH=store_cluster.ROOT, HOME=str(tmp_path))
    p = subprocess.run([sys.executable, "-c", "from ccbridge import store\ntry: store.client()\nexcept store.StoreError as e: print(e)"],
                       env=env, capture_output=True, text=True, timeout=60)
    assert "not installed for this Python" in p.stdout and "ccbridge store setup" in p.stdout, p.stderr


SQLITE = ("ledgerio.py",)           # beacon's ledger of a run, a file of its own


def test_store_client_only_store_modules_hold_sql_or_the_client():
    d = os.path.join(store_cluster.ROOT, "ccbridge")
    sql = re.compile(r"\b(SELECT .* FROM|INSERT INTO|UPDATE \w+ SET|DELETE FROM|CREATE (TABLE|ROLE|DATABASE))\b")
    for f in os.listdir(d) + ["macos/" + x for x in os.listdir(os.path.join(d, "macos"))]:
        if f.endswith(".py") and not f.startswith("store"):
            text = open(os.path.join(d, f), encoding="utf-8").read()
            assert not re.search(r"^\s*(import|from) psycopg", text, re.M), f
            if f not in SQLITE:
                assert not sql.search(text), f


def test_store_client_the_suites_server_goes_with_its_run(tmp_path):
    """A run of its own, killed: the keeper removes server and folder. Two processes of one run share one server."""
    code = ("import os, sys, time\nsys.path.insert(0, sys.argv[1])\nimport store_cluster as s\n"
            "me = (int(sys.argv[2]), int(sys.argv[3])) if sys.argv[2:] else (os.getpid(), s._stat(os.getpid())[1])\n"
            "up = s.server(me)\nprint(up['dir'], up['keeper'], up['server'], *me, flush=True)\n"
            "if not sys.argv[2:]: time.sleep(600)\n")
    argv = [sys.executable, "-c", code, os.path.dirname(os.path.abspath(__file__))]
    env = dict(os.environ, PYTHONPATH=store_cluster.ROOT)
    a = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, text=True)
    try:
        d, keeper, pg, pid, start = a.stdout.readline().split()
        same = [subprocess.Popen(argv + [pid, start], env=env, stdout=subprocess.PIPE, text=True) for _ in range(3)]
        assert {p.communicate(timeout=60)[0].split()[2] for p in same} == {pg}
        assert os.path.isdir(d) and str(os.getpid()) not in os.path.basename(d).split("-")
    finally:
        a.send_signal(signal.SIGKILL)
        a.wait()
        a.stdout.close()
    end = time.monotonic() + 20
    while time.monotonic() < end and (os.path.exists(d) or store_cluster._stat(int(pg)) or store_cluster._stat(int(keeper))):
        time.sleep(0.05)
    assert not os.path.exists(d) and not store_cluster._stat(int(pg)) and not store_cluster._stat(int(keeper))

# -*- coding: utf-8 -*-
"""`ccbridge store import` (docs/design/STORE.md 4): running work refuses it and leaves nothing; a kill at every step is finished by the next import, or
undone by `--abort` until the rows are saved."""
import fcntl
import json
import os
import subprocess
import sys
import time

import pytest

import store_cluster
import store_home
from ccbridge import config, jobs, mergeq, orch_ident, procenv, reqbg_proc, store, store_files, store_freeze, store_import, store_quiet, tasks

CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "store_import_child.py")
BEFORE = ("quiet", "list", "copy", "in the copy", "load", "prove", "look again", "commit")
AFTER = ("saved", "switch", "half switched", "done")
MADE = ("store", "resources.lock", "boot.json", "boot.lock", "config.lock")      # locks, and what a look at the processes notes about this start


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "h"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("CCBRIDGE_HOME", str(h))
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    store_cluster.client()
    monkeypatch.setattr(store_quiet, "_watches", store_home.readable_watches(store_quiet._watches))
    orch_ident.forget()
    store_home.small(h, tmp_path)
    db = store_cluster.Database(h)
    yield Home(h, db)
    store.close()
    db.drop()
    orch_ident.forget()


class Home:
    def __init__(self, path, db):
        self.path, self.db = path, db

    def tree(self):
        """Every file but locks and the server's own: (name, content, mode, time)."""
        return {str(p.relative_to(self.path)): (p.read_bytes(), p.stat().st_mode, p.stat().st_mtime_ns)
                for p in self.path.rglob("*") if p.is_file() and p.relative_to(self.path).parts[0] not in MADE}

    def child(self, step, what="import"):
        return subprocess.run([sys.executable, CHILD, step, what], env=self.db.env(), capture_output=True, text=True, timeout=120)

    def rows(self, table):
        return self.db.admin(f"SELECT count(*) FROM {table}")[0][0]

    def copies(self):
        return sorted(p.name for p in self.path.glob("before-store-*"))


def finished(home, was):
    assert store_freeze.marker() is None and store.enabled()
    assert [home.rows(t) for t in ("tasks", "jobs", "texts", "imports")] == [1, 1, 1, 3]
    assert home.rows("events WHERE ref = 'import:home'") == 1
    assert len(home.copies()) == 1
    copy = home.path / home.copies()[0]
    assert (copy / store_files.MANIFEST).exists() and (copy / "tasks" / store_home.T / "spec.md").read_text() == "# Alpha\n"
    now = home.tree()
    assert {k: v for k, v in was.items() if k != "config.json"} == {k: v for k, v in now.items() if k in was and k != "config.json"}
    assert tasks.Task(config.home() / "tasks" / store_home.T).data["title"] == "Alpha"


def refused_now():
    with pytest.raises(store.StoreError, match="has frozen ccbridge's state"):
        jobs.write_json(config.home() / "x.json", {})


@pytest.mark.parametrize("step", BEFORE + AFTER)
def test_a_kill_at_every_step_is_finished_by_the_next_import(home, step):
    was = home.tree()
    p = home.child(step)
    assert p.returncode == -9, p.stdout + p.stderr
    refused_now()
    p = home.child("")
    assert p.returncode == 0, p.stdout + p.stderr
    finished(home, was)


@pytest.mark.parametrize("step", BEFORE)
def test_a_kill_before_the_rows_are_saved_is_undone_by_abort(home, step):
    was = home.tree()
    assert home.child(step).returncode == -9
    p = home.child("", "abort")
    assert p.returncode == 0, p.stdout + p.stderr
    assert home.tree() == was and store_freeze.marker() is None and not store.enabled()
    assert home.copies() == [] and home.rows("tasks") == home.rows("imports") == home.rows("repos") == 0


@pytest.mark.parametrize("step", AFTER)
def test_once_the_rows_are_saved_abort_is_refused(home, step):
    assert home.child(step).returncode == -9
    m = store_freeze.marker()
    p = home.child("", "abort")
    assert p.returncode == 1 and "saved already" in p.stdout
    assert store_freeze.marker()["stage"] == m["stage"] and home.rows("tasks") == 1
    assert home.child("").returncode == 0 and store.enabled()


def test_a_second_kill_leaves_no_second_copy(home):
    was = home.tree()
    for step in ("load", "prove", "in the copy", "saved"):
        assert home.child(step).returncode == -9
        assert len(home.copies()) == 1
    assert home.child("").returncode == 0
    finished(home, was)


def test_abort_without_an_import_and_beside_one_that_lives(home):
    said = []
    assert store_import.abort(said.append) == 0 and "nothing to do" in said[0]
    with store_freeze.hold("ccbridge store import"):
        p = home.child("", "abort")
        assert p.returncode == 1 and "is at work" in p.stdout
        p = home.child("")
        assert p.returncode == 1 and "is at work" in p.stdout
        assert store_freeze.marker() is not None


def test_an_abort_with_the_server_away(home, monkeypatch):
    """Before the first row it needs no server; later nobody can say whether the rows are saved, so the marker stays."""
    assert home.child("copy").returncode == -9
    down = store.Down("no server")
    monkeypatch.setattr(store_import, "imported", lambda source: (_ for _ in ()).throw(down))
    assert store_import.abort(lambda s: None) == 0 and store_freeze.marker() is None
    assert home.child("load").returncode == -9
    with pytest.raises(store.Down):
        store_import.abort(lambda s: None)
    assert store_freeze.marker() is not None and len(home.copies()) == 1


def test_an_error_leaves_nothing_and_a_lost_answer_to_the_commit_leaves_the_marker(home, monkeypatch):
    was = home.tree()
    monkeypatch.setattr(store_import, "_at", lambda s: 1 / 0 if s == "prove" else None)
    with pytest.raises(ZeroDivisionError):
        store_import.run(say=lambda s: None)
    assert home.tree() == was and store_freeze.marker() is None and home.rows("tasks") == 0
    lost = store.Down("it broke while saving")
    lost.begun = True

    def at(step):
        if step == "saved":
            raise lost
    monkeypatch.setattr(store_import, "_at", at)
    with pytest.raises(store.Down):
        store_import.run(say=lambda s: None)
    assert store_freeze.marker() is not None and len(home.copies()) == 1
    monkeypatch.setattr(store_import, "_at", lambda s: None)
    assert store_import.run(say=lambda s: None) == 0
    finished(home, was)


def test_a_restore_point_comes_before_the_first_row(home):
    seen = []
    assert store_import.run(before=lambda: seen.append(home.rows("repos")), say=lambda s: None) == 0
    assert seen == [0]


# --- running work ------------------------------------------------------------------------------------------------------
def sleeper(*words, env=None):
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *words], env=env)


def a_job(home):
    p = sleeper("j9")
    store_home.job(home.path, "j9", "running", runner_pid=p.pid)
    store_home.put(home.path, "jobs/j9/runner.pid", f"{p.pid}\n")
    return p, "job j9"


def a_starting_job(home):
    p = sleeper()
    time.sleep(0.1)
    store_home.job(home.path, "j9", "starting", starter_pid=p.pid, starter_start=jobs.proc_start(p.pid), created_ts=time.time() - 300)
    return p, "is starting"


def a_batch(home):
    store_home.put(home.path, "mergeq/one/state.json", {"repo": "/x", "queue": [], "running": {"id": "b1", "entries": []}, "results": [], "flakes": 0, "seq": 1})
    return None, "merge queue of one"


def a_run(home):
    p = sleeper()
    time.sleep(0.1)
    start = reqbg_proc.table()[p.pid][2]
    store_home.put(home.path, "eureka/reqs/R1/bg.json", {"measure": {"state": "running", "pid": p.pid, "start": start}})
    return p, "background run measure of R1"


def a_watch(home):
    tool = home.path.parent / "ccbridge"
    tool.write_text("import time\ntime.sleep(60)\n")
    p = subprocess.Popen([sys.executable, str(tool), "watch"], env=dict(os.environ))
    time.sleep(0.1)
    return p, "a board watch"


@pytest.mark.parametrize("make", (a_job, a_starting_job, a_batch, a_run, a_watch))
def test_running_work_refuses_the_import_and_nothing_is_left(home, make):
    p, says = make(home)
    try:
        was = home.tree()
        with pytest.raises(store.StoreError, match="nothing was changed") as e:
            store_import.run(say=lambda s: None)
        assert says in str(e.value) and "\n" not in str(e.value) and "stopall" in str(e.value)
        assert home.tree() == was and store_freeze.marker() is None and home.copies() == [] and home.rows("imports") == 0
    finally:
        if p:
            p.kill()
            p.wait()
    if make is not a_batch:                                     # its process is gone: the same record stops nothing
        if make is a_run:
            store_home.put(home.path, "eureka/reqs/R1/req.json", {"id": "R1", "title": "x", "state": "completed", "repo": None})
        assert store_import.run(say=lambda s: None) == 0


def test_tests_outside_the_box_refuse_the_import(home):
    """They go on after the batch and its runner are gone, and write what they found into the queue's state."""
    store_home.put(home.path, "mergeq/alpha/state.json", {"repo": "/x", "queue": [], "running": None, "results": [], "flakes": 0, "seq": 1, "outside": store_home.OUTSIDE})
    with open(store_home.put(home.path, "mergeq/alpha/outside.lock", "")) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        was = home.tree()
        with pytest.raises(store.StoreError, match="tests outside the box of alpha run"):
            store_import.run(say=lambda s: None)
        assert home.tree() == was and store_freeze.marker() is None
    assert store_import.run(say=lambda s: None) == 0
    st = mergeq.read("alpha")
    assert {k: st["outside"][k] for k in store_home.OUTSIDE} == store_home.OUTSIDE


def test_the_overviews_watch_and_a_watch_of_another_home(home):
    lock = store_home.put(home.path, "overview/watch.lock", "")
    with open(lock) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        with pytest.raises(store.StoreError, match="Overview's watch"):
            store_import.run(say=lambda s: None)
    tool = home.path.parent / "ccbridge"
    tool.write_text("import time\ntime.sleep(60)\n")
    p = subprocess.Popen([sys.executable, str(tool), "watch"], env=dict(os.environ, CCBRIDGE_HOME=str(home.path.parent)))
    try:
        assert store_import.run(say=lambda s: None) == 0
    finally:
        p.kill()
        p.wait()


@pytest.mark.parametrize("later, counts", (({7: ("S", "then", "ccbridge watch")}, [7]), ({}, []), ({7: ("Z", "then", "ccbridge watch")}, []),
                                          ({7: ("S", "later", "ccbridge watch")}, [])))
def test_a_watch_that_ends_while_it_is_looked_at_refuses_nothing(monkeypatch, later, counts):
    """Its environment is empty: alive (home unknown) it counts, ended it does not."""
    monkeypatch.setattr(jobs, "_ps_rows", lambda args: {7: ("S", "then", "ccbridge watch")} if args == ["-A"] else later)
    monkeypatch.setattr(procenv, "environ", lambda pid: [])
    assert store_quiet._watches() == counts


def test_a_file_written_past_the_freeze_rolls_all_back(home, monkeypatch):
    """A pane with code from before the freeze."""
    was = home.tree()
    path = home.path / "tasks" / store_home.T / "task.json"

    def at(step):
        if step == "look again":
            path.write_text(json.dumps(dict(json.loads(was[f"tasks/{store_home.T}/task.json"][0]), title="Beta")))
    monkeypatch.setattr(store_import, "_at", at)
    with pytest.raises(store.StoreError, match=f"changed meanwhile.*tasks/{store_home.T}/task.json"):
        store_import.run(say=lambda s: None)
    assert store_freeze.marker() is None and home.rows("tasks") == 0 and home.copies() == [] and "Beta" in path.read_text()


FAR_CHILD = f"""import os, sys
sys.path.insert(0, {os.path.dirname(CHILD)!r})
from ccbridge import orch_ident, store_import, store_quiet
import store_home
orch_ident.worker_above = lambda host_tag=None: False
store_quiet._watches = store_home.readable_watches(store_quiet._watches)
store_import._at = lambda step: os.kill(os.getpid(), 9) if step == sys.argv[2] else None
store_import.run(sys.argv[1])
"""


@pytest.mark.parametrize("step", ["saved", "switch"])
@pytest.mark.parametrize("how", ["import", "import --from", "the folder is there", "abort"])
def test_a_saved_import_whose_folder_is_gone_can_be_ended(home, tmp_path, how, step):
    assert store_import.run(say=lambda s: None) == 0
    far = tmp_path / "far"
    far.mkdir()
    store_home.task(far, "t0901-100000-far", "Far", "/Users/x/p")
    r = subprocess.run([sys.executable, "-c", FAR_CHILD, str(far), step], env=home.db.env(), capture_output=True, text=True, timeout=120)
    assert r.returncode == -9 and store_freeze.marker()["stage"] == step, r.stderr
    if how != "the folder is there":
        far.rename(tmp_path / "unplugged")
    if how == "abort":
        with pytest.raises(store.StoreError, match="`ccbridge store import` again finishes it"):
            store_import.abort(say=lambda s: None)
    said = []
    assert store_import.run(str(far) if how == "import --from" else None, say=said.append) == 0
    assert store_freeze.marker() is None and store.enabled()
    assert ("is not there any more" in said[0]) == (how != "the folder is there")
    assert home.rows("tasks WHERE id = 't0901-100000-far'") == 1
    jobs.write_json(config.home() / "clean_stop.json", {})      # writing goes on


def test_an_unsaved_import_whose_folder_is_gone_is_undone_by_abort(home, tmp_path):
    assert store_import.run(say=lambda s: None) == 0
    copies, far = home.copies(), tmp_path / "far"
    far.mkdir()
    store_home.task(far, "t0901-100000-far", "Far", "/Users/x/p")
    r = subprocess.run([sys.executable, "-c", FAR_CHILD, str(far), "prove"], env=home.db.env(), capture_output=True, text=True, timeout=120)
    assert r.returncode == -9, r.stderr
    far.rename(tmp_path / "unplugged")
    with pytest.raises(store.StoreError, match="--abort"):
        store_import.run(say=lambda s: None)
    assert store_import.abort(say=lambda s: None) == 0
    assert store_freeze.marker() is None and home.copies() == copies and home.rows("tasks") == 1

# -*- coding: utf-8 -*-
"""Config `store` on (docs/design/STORE.md 2.1, 3.1; step 5a): changes of tasks and plans at the same moment lose nothing and do not lock
each other out for ever; a process, a connection or the server that goes away in the middle leaves nothing half done."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading

import pytest

import store_both
import test_plan_link
from test_store_people import lose_answer
from test_store_tasks_core import events, on, table, whole  # noqa: F401  (`on` is a fixture)

from ccbridge import (config, orch_base, orch_plans, orch_tasks, orchestrator, plan_ties, req_plan, store, store_plans, store_tasks, tasks, termasleep, watch_round,
                      worktree)

CHILD = "from ccbridge import orch_base, tasks, config, store_tasks\norch_base.refuse_inside_worker = lambda: None\nt = tasks.Task(config.tasks_dir() / %r)\n"


def child(db, t, code):
    return subprocess.Popen([sys.executable, "-c", CHILD % t.id + code], env=db.env(), stderr=subprocess.PIPE, stdin=subprocess.PIPE, text=True)


def side_by_side(*fns):
    """Each in a thread (a connection of its own). -> what each raised, or None."""
    out = [None] * len(fns)

    def go(i):
        try:
            fns[i]()
        except Exception as e:  # noqa: BLE001 - the test looks at it
            out[i] = e
        finally:
            store.close()
    ts = [threading.Thread(target=go, args=(i,)) for i in range(len(fns))]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert not any(t.is_alive() for t in ts), "they wait for each other for ever"
    return out


# --- the same moment ---------------------------------------------------------------------------------------------------
def test_store_tasks_race_two_processes_on_one_task(on):
    t = tasks.new_task("one", n=0)
    code = ("import sys\nsys.stdin.readline()\nfor _ in range(40):\n    t.update(lambda d: d.update(n=d['n'] + 1))\n    t.append('progress.md', 'x')\n"
            "    t.append('spec.md', 'y')\n")
    ps = [child(on, t, code) for _ in range(2)]
    for p in ps:
        p.stdin.write("go\n")
        p.stdin.flush()
    for p in ps:
        assert p.communicate(timeout=60)[1] == "" and p.returncode == 0
    assert t.data["n"] == 80 and t.read("progress.md").count("x\n") == 80 and t.read("spec.md") == "y\n" * 80
    assert table(on, "tasks", "version") == [(81,)] and len(events(on, t)) == 1 + 3 * 80


def opposite(monkeypatch, wait=3):
    """Plan a's step has t1 and t2, plan b's t2 and t1; clearing it takes both tasks one after the other. Each has its first before either
    asks for its second, when these are two."""
    a, b = (tasks.new_task(x, mode="plan") for x in ("a", "b"))
    t1, t2 = tasks.new_task("t1"), tasks.new_task("t2")
    a.update(links={"P1": [t1.id, t2.id]}, status="active")
    b.update(links={"P1": [t2.id, t1.id]}, status="active")
    t1.update(plan=a.id)
    t2.update(plan=b.id)
    real, meet, mine = store_tasks.lock, threading.Barrier(2, timeout=wait), threading.local()

    def lock(ts):
        ids = {getattr(t, "id", t) for t in ts if t}
        got = real(ts)
        # Only a call naming a task may meet: lock() is also called with nothing, and the empty set is
        # a subset of every set, so an empty call would spend the meeting before either holds a task.
        if ids and ids <= {t1.id, t2.id} and not getattr(mine, "met", False):
            mine.met = True
            with contextlib.suppress(threading.BrokenBarrierError):     # the other one waits for this task: the one order
                meet.wait()
        return got
    monkeypatch.setattr(store_tasks, "lock", lock)
    return a, b, t1, t2


def test_store_tasks_race_two_opposite_links(on, monkeypatch):
    a, b, t1, t2 = opposite(monkeypatch)
    assert side_by_side(lambda: orch_plans.link_plan(a.id, "P1", clear=True), lambda: orch_plans.link_plan(b.id, "P1", clear=True)) == [None, None]
    assert (a.data["links"], b.data["links"]) == ({}, {})
    assert "plan" not in t1.data and "plan" not in t2.data
    assert table(on, "tasks", "id, plan_id", "plan_id IS NOT NULL ORDER BY id") == []
    assert all("plan unlink" in p.read("decisions.md") for p in (a, b))


def test_store_tasks_race_without_the_one_order_they_would_lock_each_other(on, monkeypatch):
    """The check of the check: the same moment, each task locked as it is named. The server ends one of them; that one changed nothing."""
    a, b, t1, t2 = opposite(monkeypatch, wait=60)
    monkeypatch.setattr(plan_ties, "_order", list)
    before = {p.id: (p.data, p.read("decisions.md")) for p in (a, b)}
    got = side_by_side(lambda: orch_plans.link_plan(a.id, "P1", clear=True), lambda: orch_plans.link_plan(b.id, "P1", clear=True))
    lost = [p for p, e in zip((a, b), got) if e is not None]
    assert len(lost) == 1 and isinstance([e for e in got if e][0], store.StoreError)
    assert (lost[0].data, lost[0].read("decisions.md")) == before[lost[0].id]


def test_store_tasks_race_links_priority_and_updates_of_one_plan(on):
    p = tasks.new_task("plan", mode="plan")
    p.update(status="active", n=0)
    ts = [tasks.new_task(f"t{i}") for i in range(6)]

    def links(some):
        for i in some:
            orch_plans.link_plan(p.id, f"P{i + 1}", ts[i].id)

    def count():
        for i in range(10):
            p.update(lambda d: d.update(n=d["n"] + 1))
    words = "please put this plan in front of the others"
    assert side_by_side(lambda: links((0, 1, 2)), lambda: links((3, 4, 5)), count, count,
                        lambda: orch_plans.plan_priority(p.id, "high", words)) == [None] * 5
    d = p.data
    assert d["links"] == {f"P{i + 1}": t.id for i, t in enumerate(ts)} and d["n"] == 20 and d["priority"] == "high"
    assert all(t.data["plan"] == p.id for t in ts)


def test_store_tasks_race_decided_done_and_asked_at_once(on):
    """`log --done` of a question and the next question: the task and its open line always say the same."""
    from ccbridge import store_intake
    t = tasks.new_task("t")
    for i in range(8):
        t.ask_ve(f"question {i}")
        ident = on.admin("SELECT id FROM events WHERE kind = 'needs-ve' AND closed_at IS NULL")[0][0]
        assert side_by_side(lambda: store_intake.done(ident, "ve"), lambda: t.ask_ve(f"next {i}")) == [None, None]
        assert on.admin("SELECT text FROM events WHERE kind = 'needs-ve' AND closed_at IS NULL") == [(t.data["needs_ve"]["question"],)] == [(f"next {i}",)]
        t.ask_ve(clear=True)


def test_store_tasks_race_a_start_in_a_round_sees_a_hold_just_made(on, tmp_path, monkeypatch):
    """`tick` has looked, `task hold` saves, then the start decides: with the hold, as on files."""
    class Stop(Exception):
        pass
    seen = []

    def job(t, d, *a):
        seen.append(d["holds"])
        raise Stop
    monkeypatch.setattr(orch_tasks, "_new_task_job", job)
    monkeypatch.setattr(orch_tasks, "_mast", lambda t: None)
    monkeypatch.setattr(orch_tasks, "beacon_paths", lambda cfg: ("", ""))
    monkeypatch.setattr(orch_tasks.stopall, "refuse", lambda: None)
    monkeypatch.setattr(store_tasks, "LOOK", 60)            # only the order counts, not the time
    t = tasks.new_task("x", repo=str(tmp_path), workdir=str(tmp_path), beacon_run="r", mode="beacon", status="queued", holds=[])
    with watch_round.one():
        assert [x.data["holds"] for x in tasks.all_tasks()] == [[]]
        assert side_by_side(lambda: tasks.Task(t.dir).update(holds=["mac-desktop"])) == [None]
        with pytest.raises(Stop):
            orch_tasks.start_task(t, config.load())
    assert seen == [["mac-desktop"]]


# --- it goes away in the middle ----------------------------------------------------------------------------------------
def test_store_tasks_race_a_killed_process_leaves_nothing(on):
    t = tasks.new_task("one")
    before = whole(on)
    p = child(on, t, "import os, signal\nwith tasks.together([t]):\n    t.update(status='active')\n    t.append('decisions.md', 'x')\n"
                     "    os.kill(os.getpid(), signal.SIGKILL)\n")
    p.communicate(timeout=60)
    assert p.returncode == -signal.SIGKILL
    t.update()                                                                      # its lock is gone as well
    assert whole(on)[1:5] == before[1:5] and t.data["status"] == "new" and len(events(on)) == 1


def cut(db):
    db.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (db.name,))


def test_store_tasks_race_a_connection_that_breaks_in_the_middle(on):
    t = tasks.new_task("one")
    before, undo = whole(on), [lambda: None]
    with pytest.raises(store.Down):
        with tasks.together([t], undo):
            t.update(status="active")
            cut(on)
            t.append("progress.md", "x")
    assert whole(on) == before and undo == []                                       # nothing to put back by hand
    cut(on)
    assert t.data["status"] == "new"                                                # a reader opens a new one by itself


def test_store_tasks_race_no_cache_survives_a_restore(on, tmp_path):
    """The database is put back while this process runs, and work goes on: the same numbers stand for other content."""
    def mark(req):
        return {"P1": {"kind": "req", "req": req, "reason": None, "by": "x", "at": "2026-12-25T10:00:00+0700", "why": ""}}

    def alone(*sql):
        on.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()", (on.name,), db="postgres")
        for s in sql:
            on.admin(s, db="postgres")
    t = tasks.new_task("plan", repo=str(tmp_path), mode="plan", a="old")
    store.close()
    alone(f"CREATE DATABASE {on.name}_bak TEMPLATE {on.name}")
    t.update(a="undone by the restore")
    store_plans.mark(t, mark("REQ-1"))
    assert t.data["a"] == "undone by the restore" and req_plan._earliest([t.id]) == {"REQ-1": t.id}
    was = table(on, "tasks", "version") + table(on, "decisions", "rev")
    alone(f"DROP DATABASE {on.name} WITH (FORCE)", f"ALTER DATABASE {on.name}_bak RENAME TO {on.name}")
    p = child(on, t, f"from ccbridge import store_plans\nt.update(a='after the restore')\nstore_plans.mark(t, {mark('REQ-2')!r})\n")
    assert p.communicate(timeout=60)[1] == ""
    assert table(on, "tasks", "version") + table(on, "decisions", "rev") == was
    assert t.data["a"] == "after the restore" and req_plan._earliest([t.id]) == {"REQ-2": t.id}


@pytest.mark.parametrize("saved", [True, False])
def test_store_tasks_race_the_answer_of_the_commit_is_lost(on, monkeypatch, saved):
    t = tasks.new_task("one", n=0)
    error = store.Down("the connection broke while saving")
    lost = lose_answer(monkeypatch, error, lambda: True, saved=saved)
    if saved:
        t.update(n=1)                                                               # it is there: no error, and not made twice
    else:
        with pytest.raises(store.Down, match="nothing was changed"):
            t.update(n=1)
    assert lost and t.data["n"] == int(saved) and len(events(on, t)) == 1 + int(saved)


def test_store_tasks_race_nobody_can_say_whether_it_was_saved(on, monkeypatch):
    """The caller that would put things back by hand is told so: it keeps what it made."""
    lose_answer(monkeypatch, store.Down("the connection broke while saving"), lambda: True, then=store.Down("the store is down"))
    with pytest.raises(store.Down) as e:
        tasks.new_task("two")
    assert e.value.unsure and [f.name for f in config.tasks_dir().iterdir()] == [r[0] for r in table(on, "tasks", "id")]


class Fails(store_both.StoreOn, test_plan_link.PlanLinkBase):
    def setUp(self):
        super().setUp()
        config.tasks_dir().mkdir(exist_ok=True)

    def left(self):
        """Everything a refused command could leave: folders, runs, worktrees, branches, rows."""
        wt = self.tmp / "wt"
        branches = subprocess.run(["git", "branch", "--list"], cwd=self.repo, capture_output=True, text=True).stdout
        home = sorted(str(f.relative_to(self.home)) for f in self.home.rglob("*") if "store" not in f.parts and f.suffix != ".lock"
                      and f.name not in ("term", "plan-notices.json")            # the board server's own, it runs beside the test
                      and not str(f.relative_to(self.home)).startswith("term/open_work.json"))    # and its sample of each 15 s (`termasleep.sample`)
        runs = os.path.expanduser(config.load()["beacon_runs"])
        return (home, sorted(os.listdir(runs)) if os.path.isdir(runs) else [], sorted(os.listdir(wt)) if wt.is_dir() else [], branches, whole(self.db))

    @contextlib.contextmanager
    def down(self):
        """The server of this home is away: its socket's folder is an empty one."""
        p = self.home / "store" / "server.json"
        was = p.read_text(encoding="utf-8")
        (self.tmp / "nobody").mkdir(exist_ok=True)
        p.write_text(json.dumps(dict(json.loads(was), run=str(self.tmp / "nobody"))), encoding="utf-8")
        try:
            yield
        finally:
            p.write_text(was, encoding="utf-8")


class TestStoreTasksRaceDown(Fails):
    def test_a_server_that_is_down_refuses_and_changes_nothing(self):
        p, _ = self.plan()
        t, _ = self.new_task(None, None, "--plan", p.id, "--step", "P1")
        self.settle(t)
        self.cc("plan", "link", p.id, "P1", t.id)
        ck = self.tmp / "other.md"
        ck.write_text("# Other\n- [ ] P1 a step\n")
        cmds = [("task", "new", "--repo", self.repo, "--spec", self.spec, "--checklist", self.ck, "--worktree", "yes"),
                ("plan", "new", "--title", "Other", "--checklist", ck, "--workdir", self.repo), ("task", "note", t.id, "x"),
                ("task", "ask-ve", t.id, "Push?"), ("plan", "link", p.id, "P1", "--clear"), ("plan", "decide", p.id, "P1", "--build", "--why", "x"),
                ("rename", t.id, "another title"), ("task", "abandon", t.id, "--why", "not needed any more")]
        before = self.left()
        with self.down():
            got = [None] * len(cmds)

            def go(i):
                got[i] = self.cc(*map(str, cmds[i]), check=False)
            ts = [threading.Thread(target=go, args=(i,)) for i in range(len(cmds))]
            [x.start() for x in ts]
            [x.join() for x in ts]
        for c, r in zip(cmds, got):
            self.assertEqual(r.returncode, 1, (c, r.stdout, r.stderr))
            self.assertIn("the store is down", r.stderr, c)
            self.assertNotIn("Traceback", r.stderr, c)
        for now, was in zip(self.left(), before):
            self.assertEqual(now, was)

    def test_the_board_servers_sample_is_nothing_that_a_command_left(self):
        (self.home / "term").mkdir(exist_ok=True)
        before = self.left()
        termasleep.sample(config.load())
        self.assertTrue((self.home / "term" / "open_work.json").exists())
        self.assertEqual(self.left(), before)
        (self.home / "term" / "another.json").write_text("{}")
        self.assertNotEqual(self.left(), before)

    def fails_while_saving(self, make):
        self.assertTrue(os.path.isdir(self.repo))
        before, real = self.left(), store_tasks.save

        def save(t, asked=""):
            self.assertTrue(t.dir.is_dir())
            raise store.Down("the store is down")
        store_tasks.save = save
        try:
            with self.assertRaises(store.Down):
                make()
        finally:
            store_tasks.save = real
        self.assertEqual(self.left(), before)

    def test_it_goes_down_while_a_task_is_made(self):
        cfg = config.load()
        self.fails_while_saving(lambda: orchestrator.create_task(cfg, str(self.repo), "T", "spec", "- [ ] P1 x\n", worktree_mode="yes", start=False))

    def test_it_goes_down_while_a_plan_is_made(self):
        cfg = config.load()
        self.fails_while_saving(lambda: orchestrator.create_plan(cfg, "P", "- [ ] P1 x\n", str(self.repo)))

    def test_a_worktree_that_cannot_be_made_is_a_failed_task(self):
        """As with files: the task is there and says why."""
        real = worktree.create
        worktree.create = lambda *a, **kw: (_ for _ in ()).throw(worktree.GitError("no space"))
        try:
            with self.assertRaises(orch_base.OperationFailed):
                orchestrator.create_task(config.load(), str(self.repo), "T", "spec", "- [ ] P1 x\n", worktree_mode="yes", start=False)
        finally:
            worktree.create = real
        t, = tasks.all_tasks()
        self.assertEqual((t.status(), t.data["error"]), ("failed_to_start", "no space"))

# -*- coding: utf-8 -*-
"""The tests of the file code once more with config `store` "on" (docs/design/STORE.md 5: a step's tests run both ways):

    class TestPlanLinkOn(StoreOn, test_plan_link.TestPlanLink): pass

`StoreOn` goes in front of a class whose `setUp` makes `self.home` and `self.env` (`test_ccbridge.Base`): that home gets a database of its own
(`store_cluster`), every task, plan and review of the test lives in its tables, and a dossier folder that holds one of the files whose place
is a table fails the test."""
import contextlib
import json
import os
import threading
from unittest import mock

import door_case
import store_cluster
import quick_clock
import test_ccbridge
from timing_gate import sitecustomize

from ccbridge import box, config, jobs, mergeq, orch_base, orch_ident, reqbg_proc, store, store_door_client, store_jobs, store_kv, store_people, tasks

GONE = ("task.json", "spec.md", "checklist.md", "decisions.md", "progress.md", "decisions.json", "review_need.json", "task.lock", "decisions.lock")
EUREKA_GONE = ("goal.json", "req.json", "idea.json", "bg.json", "brief.md", "clarifications.md", "rule.json", "analysis.json", "result.json", "result.md",
               "observations.jsonl", "ids.json", "ids.lock", "reqs.lock", "goal.lock", "req.lock", "bg.lock", "idea.lock", "handoffs")


JOB_GONE = ("meta.json", "meta.lock", "result.json", "stop.requested", "child.pid")


def turn_on(home, up=None):
    """Config `store` on in `home`, with a database (`up`: in this server, not the run's). -> `store_cluster.Database`"""
    os.makedirs(home, mode=0o700, exist_ok=True)
    db = store_cluster.Database(home, up=up)
    p = os.path.join(home, "config.json")
    cfg = {}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            cfg = json.load(fh)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(dict(cfg, store="on"), fh)
    return door_case.through(db, home) if door_case.wanted() else db


def client_env():
    """What a process started by a test needs to find the store's client."""
    return {sitecustomize.STORE_ENV: store_cluster.client(), "PYTHONPATH": os.pathsep.join([sitecustomize.HERE, str(store_cluster.ROOT)])}


def board_finds_the_client(test):
    """`test`'s commands get a HOME with the store's client where `ccbridge store setup` puts it: a board has no PYTHONPATH but its own
    code (`boardserver._spawn`), so `client_env` does not reach it."""
    home = test.tmp / "userhome"
    d = home / os.path.relpath(store.client_dir(), os.path.expanduser("~"))
    d.parent.mkdir(parents=True)
    d.symlink_to(store_cluster.client())
    test.env["HOME"] = str(home)


def runs_find_the_client(monkeypatch):
    """The wrapper of a REQ's run is a process of its own, and the environment of a run lets no PYTHONPATH through. Without its client it cannot
    write its record and gives up a moment after its start (right so): a test then sees a run only when it looks before that."""
    real, more = reqbg_proc.spawn, client_env()
    monkeypatch.setattr(reqbg_proc, "spawn", lambda rid, name, token, argv, cwd, e, *out: real(rid, name, token, argv, cwd, dict(e, **more), *out))


def eureka_files(home):
    return sorted(str(p) for p in (home / "eureka").rglob("*") if p.name in EUREKA_GONE)


class StoreOn:
    def setUp(self):
        real = test_ccbridge.Base.setUp

        def base(test):                             # before a subclass's setUp makes its first task
            real(test)
            test.db = turn_on(test.home)
            test.env.update(client_env())
            for p in (mock.patch.object(orch_base, "refuse_inside_worker"),     # this process may be a job's: a suite in the merge queue
                      mock.patch.object(box, "on", lambda cfg=None: False)):
                p.start()
                test.addCleanup(p.stop)
        with mock.patch.object(test_ccbridge.Base, "setUp", base):
            super().setUp()

    def tearDown(self):
        try:
            left = [str(p) for name in GONE for p in (self.home / "tasks").glob("*/" + name)] + eureka_files(self.home)
            left += [str(p) for name in JOB_GONE for p in (self.home / "jobs").glob("*/" + name)]
            self.assertEqual(left, [], "files whose place is a table")
        finally:
            super().tearDown()
            store.close()
            self.db.drop()

    def data(self, tid):
        """In place of a test's own look into task.json."""
        return tasks.Task(config.tasks_dir() / tid).data


QUEUE_GONE = ("state.json", "state.json.lock", "events.log", "suite.json")


class QueueOn:
    """In front of a class of the merge queue's tests (`test_merge_queue.MQBase`): the same with config `store` "on"."""

    def write_cfg(self, **more):
        if not hasattr(self, "db"):                 # the first of `setUp`: the home is there, no task yet
            self.db = turn_on(self.home)
            os.environ.update(client_env())             # a detached runner's; `setUp` puts them back
            self.addCleanup(self.db.drop)
            self.addCleanup(store.close)
            p = mock.patch.object(box, "on", lambda cfg=None: False)
            p.start()
            self.addCleanup(p.stop)
        super().write_cfg(**{"store": "on", **({"door": "on"} if door_case.wanted() else {}), **more})

    def tearDown(self):
        left = [str(p) for name in QUEUE_GONE for p in (self.home / "mergeq").glob("*/" + name)]
        left += [str(p) for name in GONE for p in (self.home / "tasks").glob("*/" + name)]
        super().tearDown()
        self.assertEqual(left, [], "files whose place is a table")

    TABLES = ("merge_batches", "merge_queue", "kv")

    def queue_now(self):
        return {t: self.db.admin(f"SELECT to_jsonb(t)::text FROM {t} t" + (" WHERE key LIKE 'mergeq/%'" if t == "kv" else "")) for t in self.TABLES}

    def left_dead(self, was):
        for t in reversed(self.TABLES):
            self.db.admin(f"DELETE FROM {t}" + (" WHERE key LIKE 'mergeq/%'" if t == "kv" else ""))
        for t in self.TABLES:
            for (row,) in was[t]:
                self.db.admin(f"INSERT INTO {t} SELECT * FROM jsonb_populate_record(NULL::{t}, %s::jsonb)", (row,))
        self.db.admin("UPDATE kv SET doc = jsonb_set(doc, '{runner}', %s::jsonb) WHERE key LIKE 'mergeq/%%'",
                      ('{"pid": 999999, "start": "Thu Jan  1 00:00:00 1970"}',))
        return mergeq.read("proj")


def works_for(db, pid):
    """From now on this process is `pid`'s, by the Linux account in `people` (`ve` and `ana`)."""
    db.admin("INSERT INTO people (id, name, account, slots) VALUES ('ana', 'Ana', 'x-ana', 0) ON CONFLICT DO NOTHING")
    db.admin("UPDATE people SET account = 'x-' || id")
    db.admin("UPDATE people SET account = %s WHERE id = %s", (store_people.pwd.getpwuid(os.getuid()).pw_name, pid))
    store_door_client.drop()                    # a process of another person's has a line of its own to the door
    orch_ident.forget()


# --- pytest's fixtures: `@pytest.fixture(params=BOTH)` ... `with setting(request.param, home):` --------------------------
BOTH = ("files", "store_tasks_plans")           # the second one's name: what `-k` of the step's check looks for


@contextlib.contextmanager
def setting(param, home):
    if param == "files":
        yield None
        return
    db = turn_on(home)
    try:
        with mock.patch.object(box, "on", lambda cfg=None: False):
            yield db
    finally:
        store.close()
        db.drop()


def saved(t):
    """All that is kept of a task or plan, to compare."""
    if not tasks.on():
        return [f.read_bytes() if f.exists() else None for f in (t.p("task.json"), t.p("decisions.md"))]
    return [t.stamp(), t.data, t.read("decisions.md")]


def job_record(jid, doc):
    """A job `jid` whose record says `doc`, made or changed, its times as given: meta.json, or its row."""
    j = jobs.Job(config.jobs_dir() / jid)
    j.dir.mkdir(parents=True, exist_ok=True)
    if not tasks.on():
        jobs.write_json(j.p("meta.json"), doc)
        return j
    if not j.known:
        from ccbridge import store_jobstart
        store_jobstart.create(j, dict({"kind": "beacon", "id": jid}, **dict(doc, status="starting")))
    j.update(**doc)
    return j


def book(t, text):
    """A decisions book that says just `text` (store on: after its title)."""
    if tasks.on():
        t.append("decisions.md", text)
    else:
        t.p("decisions.md").write_text(text, encoding="utf-8")


def doc(path):
    """A single document as it is saved now: the file `path`, or (store on) its row."""
    if not tasks.on():
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return store_kv.read(key_of(path))


def put_doc(path, d):
    """The document says `d` now; None: there is none."""
    if tasks.on():
        store_kv.change(key_of(path), lambda _d: d)
    elif d is None:
        os.unlink(path)
    else:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(d, fh)


def key_of(path):
    folder, name = os.path.split(str(path))
    return "ab." + name[:-5] if os.path.basename(folder) == "ab" else DOCS[name]()


DOCS = {"stray_ack.json": lambda: "stray_ack", "stopall-notrec.json": lambda: "stopall.notrec", "pause.json": lambda: store_kv.mine("pause"),
        "sched_closed.json": lambda: "eureka.sched_closed", "stopall.json": lambda: store_kv.mine("stopall"), "pause-models.json": lambda: "pause.models"}


def whose():
    """What a brake says of the work it found while the store was away: at the door it looks at its own home alone."""
    return "those of this home only" if os.environ.get("STORE_TESTS_DOOR") == "1" else "whose work"


@contextlib.contextmanager
def down(home, db=None, quick=True):
    """The server of this home is away: its socket's folder is an empty one. With `db` other processes lose their connections too. It comes back
    when the block ends and not before, so in this process the store's wait for it (`store.WAIT`) passes at once; a test that
    measures this wait takes `quick=False`, the real clock."""
    p = os.path.join(str(home), "store", "server.json")
    with open(p, encoding="utf-8") as fh:
        was = fh.read()
    empty = os.path.join(str(home), "store", "nobody")
    os.makedirs(empty, exist_ok=True)

    def put(text):
        with open(p + ".new", "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(p + ".new", p)               # whole for a runner that reads it now
        store.close()
        door_case.restarted()
    put(json.dumps(dict(json.loads(was), run=empty)))
    if db is not None:
        db.admin("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()")
    try:
        with quick_clock.on(store) if quick else contextlib.nullcontext():
            yield
    finally:
        put(was)


@contextlib.contextmanager
def answer_lost(home, when, saved):
    """The answer to the first COMMIT for which `when(tx)` is true never comes, and the server is away from then on. `saved`: whether the server
    made that change. -> a list with one entry once it happened."""
    real, hit, away = store.Writer.transaction, [], down(home)

    class Undo(Exception):
        pass

    @contextlib.contextmanager
    def transaction(self, wait=store.WAIT):
        now = False
        try:
            with real(self, wait) as tx:
                yield tx
                now = not hit and bool(when(tx))
                if now and not saved:
                    raise Undo
        except Undo:
            pass
        if now:
            hit.append(1)
            away.__enter__()
            raise store.Down("the connection broke while saving")
    with mock.patch.object(store.Writer, "transaction", transaction):
        try:
            yield hit
        finally:
            if hit:
                away.__exit__(None, None, None)


def side_by_side(*fns):
    """Each in a thread (a connection of its own) -> what each gave; an error of one is raised."""
    out = [None] * len(fns)

    def go(i):
        try:
            out[i] = fns[i]()
        except Exception as e:  # noqa: BLE001 - raised below
            out[i] = e
        finally:
            store.close()
    ts = [threading.Thread(target=go, args=(i,), daemon=True) for i in range(len(fns))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(60)
    assert not any(t.is_alive() for t in ts), "they wait for each other for ever"
    for r in out:
        if isinstance(r, Exception):
            raise r
    return out

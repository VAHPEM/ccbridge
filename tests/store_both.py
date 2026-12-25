# -*- coding: utf-8 -*-
"""The tests of the file code once more with config `store` "on" (docs/design/STORE.md 5: a step's tests run both ways):

    class TestPlanLinkOn(StoreOn, test_plan_link.TestPlanLink): pass

`StoreOn` goes in front of a class whose `setUp` makes `self.home` and `self.env` (`test_ccbridge.Base`): that home gets a database of its own
(`store_cluster`), every task, plan and review of the test lives in its tables, and a dossier folder that holds one of the files whose place
is a table fails the test."""
import contextlib
import json
import os
from unittest import mock

import store_cluster
import test_ccbridge
from timing_gate import sitecustomize

from ccbridge import box, config, orch_base, store, tasks

GONE = ("task.json", "spec.md", "checklist.md", "decisions.md", "progress.md", "decisions.json", "review_need.json", "task.lock", "decisions.lock")
EUREKA_GONE = ("goal.json", "req.json", "idea.json", "bg.json", "brief.md", "clarifications.md", "rule.json", "analysis.json", "result.json", "result.md",
               "observations.jsonl", "ids.json", "ids.lock", "reqs.lock", "goal.lock", "req.lock", "bg.lock", "idea.lock", "handoffs")


def turn_on(home):
    """Config `store` on in `home`, with a database. -> `store_cluster.Database`"""
    os.makedirs(home, mode=0o700, exist_ok=True)
    db = store_cluster.Database(home)
    p = os.path.join(home, "config.json")
    cfg = {}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            cfg = json.load(fh)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(dict(cfg, store="on"), fh)
    return db


def eureka_files(home):
    return sorted(str(p) for p in (home / "eureka").rglob("*") if p.name in EUREKA_GONE)


class StoreOn:
    def setUp(self):
        real = test_ccbridge.Base.setUp

        def base(test):                             # before a subclass's setUp makes its first task
            real(test)
            test.db = turn_on(test.home)
            test.env.update({sitecustomize.STORE_ENV: store_cluster.client(),
                             "PYTHONPATH": os.pathsep.join([sitecustomize.HERE, str(store_cluster.ROOT)])})
            for p in (mock.patch.object(orch_base, "refuse_inside_worker"),     # this process may be a job's: a suite in the merge queue
                      mock.patch.object(box, "on", lambda cfg=None: False)):
                p.start()
                test.addCleanup(p.stop)
        with mock.patch.object(test_ccbridge.Base, "setUp", base):
            super().setUp()

    def tearDown(self):
        try:
            left = [str(p) for name in GONE for p in (self.home / "tasks").glob("*/" + name)] + eureka_files(self.home)
            self.assertEqual(left, [], "files whose place is a table")
        finally:
            super().tearDown()
            store.close()
            self.db.drop()

    def data(self, tid):
        """In place of a test's own look into task.json."""
        return tasks.Task(config.tasks_dir() / tid).data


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


def book(t, text):
    """A decisions book that says just `text` (store on: after its title)."""
    if tasks.on():
        t.append("decisions.md", text)
    else:
        t.p("decisions.md").write_text(text, encoding="utf-8")

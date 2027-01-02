# -*- coding: utf-8 -*-
"""What a worker may not do, and that a merge pushes nothing (docs/core/spec/merge.md, MERGE-35 and 39)."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reviews  # noqa: E402
import world  # noqa: E402
from batches import CONFIG, folder, over, ready, rev, suite  # noqa: E402
from byrule import proven  # noqa: E402
from marks import checks, differs  # noqa: E402
from merges import landed  # noqa: E402
from world import REPO  # noqa: E402


def records(w, t):
    """What a worker must not change: the task's record, its checks' record, the queue and main."""
    at = w.path(world.STATE + f"/tasks/{t}/verify-all.json")
    return [w.tasks()[t], at.read_text() if at.exists() else None, w.cc("merge", "status").out, rev(w)]


@checks("MERGE-35")
@pytest.mark.parametrize("store", (True, False))
def test_no_worker_can_queue_merge_skip_or_apply_a_review_or_touch_the_checks_record(store):
    """Without the store there is no box around the worker, and the commands themselves have to refuse it."""
    with world.World(config=dict(CONFIG, max_parallel=4), store=store) as w:
        suite(w)
        t = proven(w, "Alpha")
        r = reviews.begin(w, t)
        reviews.back(w, r)
        w.cc("verify-all", t)
        record = f"{world.STATE}/tasks/{t}/verify-all.json"
        assert w.path(record).exists()
        orders = [f"review apply {t} --review {r}", f"review skip {t} --why the-scenario-says-so", f"verify-all {t}", f"merge enqueue {t}", f"task finish {t}"]
        before = records(w, t)
        lines = [f"{how}{w.tree}/bin/ccbridge {o} > /dev/null 2>&1; echo \"$? {how}{o}\" >> tried.txt" for o in orders
                 for how in ("", "env -i HOME=$HOME PATH=$PATH CCBRIDGE_HOME=$CCBRIDGE_HOME ", "setsid -w ")]
        if store:                               # without it: the next scenario
            lines += [f"echo '{{}}' > {record} && echo '0 write' >> tried.txt || echo '2 write' >> tried.txt"]
        worker, _ = w.new("Beta", "--worktree", "yes", env={"FAKE_BEACON_SESSIONS": json.dumps(["\n".join(lines)])})
        w.working(worker)
        said = w.path(folder(w, worker) + "/tried.txt").read_text().splitlines()
        assert len(said) == len(lines) and all(ln.startswith("2 ") for ln in said), said
        assert records(w, t) == before, "a worker changed what belongs to the orchestrator"
        for o in orders[:4]:                    # the same words are good ones when they do not come from a worker
            w.cc(*o.split())
        over(w)
        assert landed(w, "Alpha")


@differs("MERGE-35", "merge", "a worker wrote the record of the checks")
def test_without_the_store_no_worker_can_write_the_checks_record():
    with world.World(config=dict(CONFIG, max_parallel=4), store=False) as w:
        suite(w)
        t = proven(w, "Alpha")
        w.cc("verify-all", t)
        record = f"{world.STATE}/tasks/{t}/verify-all.json"
        before = w.path(record).read_text()
        worker, _ = w.new("Beta", "--worktree", "yes", env={"FAKE_BEACON_SESSIONS": json.dumps([f"echo '{{}}' > {record}; echo tried > tried.txt"])})
        w.working(worker)
        assert w.path(folder(w, worker) + "/tried.txt").exists(), "the worker did not try"
        assert w.path(record).read_text() == before, "a worker wrote the record of the checks"


@checks("MERGE-39")
def test_merges_leave_the_remote_as_it_was():
    with world.World(config=CONFIG) as w:
        suite(w)
        w.sh("git push -q origin main", cwd=REPO)
        remote = w.sh("git ls-remote origin", cwd=REPO)
        assert rev(w) in remote
        for title in ("Alpha", "Beta"):
            w.cc("merge", "enqueue", ready(w, title))
            over(w)
            assert landed(w, title)
        w.settings(merge_queue={"repo": False})
        w.cc("task", "finish", ready(w, "Gamma"))
        assert landed(w, "Gamma")
        assert w.sh("git ls-remote origin", cwd=REPO) == remote, "a merge pushed something"

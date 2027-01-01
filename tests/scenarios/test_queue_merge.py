# -*- coding: utf-8 -*-
"""Queue: a start of a task that is just being merged (docs/core/spec/queue.md, QUEUE-52)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402
from merges import CONFIG, landed, merging, suite  # noqa: E402
from world import until  # noqa: E402


def start(w, t):
    """Asks for a start with work to do -> the answer. Refused is exit code 2; the task's folder is there for every job it gives."""
    w.cc("reopen", t, "P1", "--why", "a part of it is missing", code=None)
    r = w.cc("task", "continue", t, code=None)
    assert r.code in (0, 2), f"{r.code}\n{r.out}\n{r.err}"
    return r


def settled(w, t, title):
    """The merge is over: it landed and nothing of the task lives, or it did not and the task has its folder."""
    until(lambda: not w.processes("mergeq") and "0 queued; runner none" in w.cc("merge", "status").out, "the merge is over")
    job, folder = [j for j in w.jobs_of(t) if not j["ended"]], w.path(w.tasks()[t]["workdir"])
    if landed(w, title):
        assert not job, "a landed task has a worker"
    else:
        assert folder.exists(), "the task did not land and has no folder"
    if job:
        assert folder.exists(), "a worker lost its folder"
        w.working(t)
        w.let_go(t)
        w.ended(t)
        assert folder.exists() and w.jobs_of(t)[-1]["state"] == "done", w.jobs_of(t)[-1]
    return job


@checks("QUEUE-52")
def test_a_start_during_a_merge_is_refused_or_the_merge_puts_the_task_back():
    with world.World(config=dict(CONFIG, max_parallel=3)) as w:
        suite(w)

        t, go = merging(w, "During")                    # while the batch is tested
        r = start(w, t)
        go.write_text("0")
        job = settled(w, t, "During")
        assert bool(job) == (r.code == 0) and (job or "batch" in r.err), r
        assert not (job and landed(w, "During"))

        t, go = merging(w, "Red")                       # came back red: it goes on at once
        go.write_text("1")
        until(lambda: "merge_failed" in "".join(ln for ln in w.cc("merge", "status").out.splitlines() if t in ln), "the batch is red")
        assert start(w, t).code == 0
        assert settled(w, t, "Red") and not landed(w, "Red")

        for title, moment in (("Last", lambda: True), ("Landing", lambda: landed(w, "Landing")), ("Landed", lambda: not w.path(tree).exists())):
            t, go = merging(w, title)
            tree = w.tasks()[t]["workdir"]
            go.write_text("0")
            until(moment, f"the moment of {title}")
            r = start(w, t)
            job = settled(w, t, title)
            assert r.code == 0 or not job, "a refused start left a job"

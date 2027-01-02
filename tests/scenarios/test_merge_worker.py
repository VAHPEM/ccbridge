# -*- coding: utf-8 -*-
"""One worker merges into a repository, and one that was replaced writes nothing more (docs/core/spec/merge.md, "Main branch")."""
import os
import signal
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from batches import CONFIG, over, ready, rev, suite, told  # noqa: E402
from marks import checks  # noqa: E402
from merges import Gate, landed, runner  # noqa: E402
from world import REPO, until  # noqa: E402

LOCK = world.STATE + "/mergeq/repo/runner.lock"
SPAN = 'echo "span $(date +%s%N)"; sleep 0.5; echo "span $(date +%s%N)"\n'


def spans_of(output):
    """When the tests of this run began and ended."""
    return [int(ln.split()[1]) for ln in output.read_text().splitlines() if ln.startswith("span ")]


@checks("MERGE-3")
def test_many_start_at_once_and_one_works():
    with world.World(config=dict(CONFIG, merge_batch=1, max_parallel=4)) as w:
        suite(w, **{"tests/test_span.sh": SPAN})
        titles = ["Alpha", "Beta", "Gamma"]
        tasks = [ready(w, x) for x in titles]
        begun = [w.begin("merge", "enqueue", t) for t in tasks[:2]] + [w.begin("task", "finish", tasks[2])] + [w.begin("tick") for _ in range(3)]
        most = 0
        while not all(b.done() for b in begun):
            most = max(most, len({p["pid"] for p in runner(w)}))
        over(w)
        assert most <= 1, f"{most} workers at once"
        for title, t, b in zip(titles, tasks, begun):
            r = b.result()
            if r.code:                      # refused: it says why, has changed nothing, and can come again
                assert r.err.strip() and not landed(w, title), (title, r)
                w.cc("merge", "enqueue", t)
                over(w)
            assert landed(w, title), (title, r, told(w, t))
        spans = sorted(s for s in map(spans_of, w.path(world.STATE + "/mergeq").glob("*/runs/*.out")) if len(s) == 2)
        assert len(spans) >= 3 and all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), f"two test runs at once: {spans}"


@checks("MERGE-5")
def test_a_worker_that_was_replaced_writes_nothing_more():
    with world.World(config=CONFIG) as w:
        suite(w)
        a, b = ready(w, "Alpha"), ready(w, "Beta")
        gate = Gate(w, "Alpha")
        w.cc("merge", "enqueue", a)
        until(gate.runs, "the tests run")
        old, = {p["pid"] for p in runner(w)}
        w.cell.kill(old, signal.SIGSTOP)
        w.path(LOCK).unlink()               # the lock it holds is no longer the repository's
        gate.answer(0)
        w.cc("merge", "enqueue", b)
        until(lambda: landed(w, "Beta") and not runner(w), "another worker lands the work")
        main, said = rev(w), w.cc("merge", "status").out
        w.cell.kill(old, signal.SIGCONT)
        until(lambda: old not in {p["pid"] for p in w.cell.ps()}, "the replaced worker ends")
        assert rev(w) == main, "the replaced worker moved main"
        assert w.cc("merge", "status").out == said, "the replaced worker wrote into the queue"
        assert w.sh("git log --format=%s main -- Alpha.txt", cwd=REPO).count("\n") == 1, "merged twice"


@checks("MERGE-40")
def test_two_clones_with_other_folder_names_share_one_queue():
    with world.World(config=dict(CONFIG, merge_batch=1, max_parallel=4)) as w:
        w.write(REPO + "/suite.sh", SPAN)       # no gates: they lie in one clone's `.git`, and the tests of the other do not see them
        w.sh("git add . && git commit -qm suite && git push -q origin main", cwd=REPO)
        clone = f"{world.TOP}/elsewhere/renamed"
        w.sh(f"mkdir -p $(dirname {clone}) && git clone -q $(git remote get-url origin) {clone}", cwd=REPO)
        w.sh("git config user.name Ve; git config user.email ve@example.invalid", cwd=clone)
        tasks = []
        for title, repo in (("Alpha", REPO), ("Beta", clone)):
            w.cc(*w.words(title, "--worktree", "yes", repo=repo), env={"FAKE_BEACON_FILE": title + ".txt"})
            tasks.append(w.task_id(title))
        w.working(*tasks)
        w.let_go(*tasks)
        w.ended(*tasks)
        queues = w.path(world.STATE + "/mergeq")
        begun, most = [w.begin("merge", "enqueue", t) for t in tasks], 0
        while not (all(b.done() for b in begun) and all(told(w, t) for t in tasks)):
            held = [w.holders(f"{world.STATE}/mergeq/{p.parent.name}/runner.lock") for p in queues.glob("*/runner.lock")]
            most = max(most, len({p["pid"] for h in held for p in h}))
        assert [b.result().code for b in begun] == [0, 0], [b.result() for b in begun]
        over(w)
        mains = [w.sh("git rev-parse main; git ls-tree --name-only main", cwd=repo).split() for repo in (REPO, clone)]
        assert mains[0] == mains[1] and {"Alpha.txt", "Beta.txt"} <= set(mains[0]), f"the clones' main branches: {mains}"
        locks = sorted(p.parent.name for p in queues.glob("*/runner.lock"))
        assert len(locks) == 1, f"a queue for each clone: {locks}"
        assert most == 1, f"{most} workers at once"
        spans = sorted(s for s in map(spans_of, queues.glob("*/runs/*.out")) if len(s) == 2)
        assert len(spans) >= 2 and all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), f"two test runs at once: {spans}"

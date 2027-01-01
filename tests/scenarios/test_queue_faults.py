# -*- coding: utf-8 -*-
"""Queue: a look that changes nothing, a task that cannot start, a worker that asks (docs/core/spec/queue.md, "The queue", "Security")."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


@checks("QUEUE-5")
def test_a_look_with_nothing_to_start_writes_nothing():
    with world.World(config={"max_parallel": 1}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        b, _ = w.queued("Beta")
        for _ in range(3):
            w.tick()

        def kept():
            return w.tasks()[b], w.sql(f"SELECT version, updated FROM tasks WHERE id = '{b}'"), w.sql("SELECT count(*) FROM events")
        before = kept()
        for _ in range(8):
            w.tick()
        assert kept() == before and not w.jobs_of(b)


@checks("QUEUE-6", "QUEUE-7")
def test_a_task_that_cannot_start_leaves_the_queue_and_holds_up_nobody():
    with world.World(config={"max_parallel": 1}) as w:
        w.sh(f"cp -r {world.REPO} {world.TOP}/gone")
        a, _ = w.new("Alpha")
        w.working(a)
        w.cc(*w.words("Beta", repo=world.TOP + "/gone"))
        b = w.task_id("Beta")
        assert not w.jobs_of(b) and w.tasks()[b]["queued"]
        c, _ = w.queued("Gamma")
        w.sh(f"rm -rf {world.TOP}/gone")
        w.let_go(a)
        w.ended(a)
        w.tick()
        assert w.jobs_of(c), "the one behind it did not start in the same pass"
        t = w.tasks()[b]
        made = w.jobs_of(b)                                         # the start broke before or after the job was made
        assert t["status"] == ("active" if made else "failed_to_start"), t
        assert all(j["state"] == "failed" for j in made), made
        w.let_go(c)
        w.ended(c)
        for _ in range(10):
            w.tick()
        assert len(w.jobs_of(b)) == len(made) <= 1 and not [j for j in w.jobs_of(b) if not j["ended"]]
        assert "gone" in w.cc("task", "show", b).out


@differs("QUEUE-13", "queue", "exit code 0, not 2")
def test_a_task_with_only_blocked_problems_gets_no_job():
    with world.World(config={"max_parallel": 1}, env={"FAKE_BEACON_SCENARIO": "blocked"}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        w.let_go(a)
        w.ended(a)
        r = w.cc("task", "continue", a, code=2)
        assert "P1" in r.err and "ccbridge reopen" in r.err, r
        assert len(w.jobs_of(a)) == 1 and not w.tasks()[a].get("queued")


WORDS = ("task continue {a}", "task hold {a} x", "task hold {a} --clear", "plan priority {p} high --ve-words please", "share ve=9", "tick", "pause on", "task abandon {a} --why no",
         "run --cwd {repo} --model sonnet --model-why none --prompt hello")


@checks("QUEUE-47")
def test_a_worker_reads_the_queue_and_changes_nothing():
    with world.World(config={"max_parallel": 1}) as w:
        p = w.plan("Ones")
        said = "out.go.txt"                                         # in the job's own folder; git ignores the name
        lines = [f"{w.tree}/bin/ccbridge {c.format(a='$T', p=p, repo=world.REPO)} >> {said}.err 2>&1; echo $? >> {said}" for c in WORDS]
        script = f"T=$(basename $PWD)\n{w.tree}/bin/ccbridge resources > {said}.seen 2>&1; echo $? > {said}\n" + "\n".join(lines)
        a, _ = w.new("Alpha", env={"FAKE_BEACON_SESSIONS": json.dumps([script])})
        w.working(a)
        here = w.path(w.tasks()[a]["workdir"])
        codes = (here / said).read_text().split()
        assert codes[0] == "0", (here / f"{said}.seen").read_text()
        wrong = {c: n for c, n in zip(WORDS, codes[1:]) if n != "2"}
        assert len(codes) == 1 + len(WORDS) and not wrong, f"{wrong}\n{(here / (said + '.err')).read_text()[-3000:]}"
        assert len(w.jobs()) == 1 and not w.tasks()[a].get("holds") and "ve 9" not in w.cc("share").out

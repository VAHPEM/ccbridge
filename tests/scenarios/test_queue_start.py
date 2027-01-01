# -*- coding: utf-8 -*-
"""Queue: what a start says, and a place in the queue (docs/core/spec/queue.md, "The queue" and "Slots")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


@checks("QUEUE-1", "QUEUE-2")
def test_a_task_that_has_to_wait_keeps_its_place_and_starts_when_the_slot_is_free():
    with world.World(config={"max_parallel": 1}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        b, said = w.new("Beta")
        line = next((ln for ln in said.out.splitlines() if ln.startswith("queued: ")), "")
        assert line, said.out
        first = w.tasks()[b]
        assert first["queued_ts"] and not w.jobs_of(b)
        for _ in range(20):
            assert "queued: " in w.cc("task", "continue", b).out
        assert w.tasks()[b]["queued_ts"] == first["queued_ts"] and not w.jobs_of(b)
        w.let_go(a)
        w.ended(a)
        w.tick()
        w.working(b)
        assert len(w.jobs_of(b)) == 1


@differs("QUEUE-1", "queue", "task show gives another reason")
def test_the_record_gives_the_reason_the_start_gave():
    with world.World(config={"max_parallel": 1}) as w:
        a, _ = w.new("Alpha")
        w.working(a)
        b, said = w.new("Beta")
        reason = next(ln for ln in said.out.splitlines() if ln.startswith("queued: ")).removeprefix("queued: ").split(" (")[0]
        shown = w.cc("task", "show", b).out
        assert reason in shown, f"task show gives another reason than `{reason}`:\n{shown[:900]}"

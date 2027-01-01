# -*- coding: utf-8 -*-
"""Queue: what keeps the waiting in their place, and settings that are refused (docs/core/spec/queue.md, "The queue", "Slots", "Security")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks  # noqa: E402


@checks("QUEUE-12")
def test_a_pause_starts_nobody_and_keeps_the_order():
    with world.World(config={"max_parallel": 1}) as w:
        w.cc("pause", "on")
        ids = [w.queued(title)[0] for title in ("One", "Two", "Three")]
        since = [w.tasks()[t]["queued_ts"] for t in ids]
        for _ in range(3):
            w.tick()
            w.cc("task", "continue", ids[2])
        assert not w.jobs() and [w.tasks()[t]["queued_ts"] for t in ids] == since
        w.let_go(*ids)
        w.cc("pause", "off")

        def over():
            w.tick()
            return len(w.jobs()) == 3 and not w.live()
        world.until(over, "all three have had their job", world.LIMIT * 2)
        assert [j["task"] for j in w.jobs().values()] == ids


@checks("QUEUE-18")
def test_a_lower_limit_stops_nobody_and_starts_nobody():
    with world.World(config={"max_parallel": 3}) as w:
        ids = [w.new(title)[0] for title in ("One", "Two", "Three")]
        w.working(*ids)
        w.settings(max_parallel=2)
        d, _ = w.queued("Four")
        w.tick()
        assert {j["task"] for j in w.live()} == set(ids)
        w.let_go(ids[0])
        w.ended(ids[0])
        w.tick()
        assert not w.jobs_of(d) and len(w.live()) == 2             # two are left: the limit, no free slot
        w.let_go(ids[1])
        w.ended(ids[1])
        w.tick()
        assert w.jobs_of(d)


@checks("QUEUE-19", "QUEUE-51")
def test_slots_of_nobody_and_a_bad_name_of_a_container_are_refused():
    with world.World() as w:
        w.cc("share", "ve=4")
        before = w.cc("share").out
        assert "ve 4" in before
        assert w.cc("share", "ve=0", code=None).code in (1, 2)
        assert w.cc("share").out == before
        w.settings(resources={"card": {"capacity": 24000, "unit": "MB"}}, support_model_keeps={"card": 9000})
        for name, good in (("a-model", True), ("a model", False), ("model;id", False), ("-v", False)):
            w.settings(card_models={"card": {"container": name}})
            r = w.cc("resources", code=None)
            assert (r.code == 0) == good and (good or "card_models" in r.err), (name, r)

# -*- coding: utf-8 -*-
"""Queue: two persons and their slots (docs/core/spec/queue.md, "Slots", "Security")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

SEEN = "UPDATE people SET seen = now()"


def shares(ve, bo, **config):
    """Ve and Bo, each with so many slots of their own."""
    w = world.World(config=dict({"max_parallel": ve + bo}, **config))
    b = w.person("bo", slots=bo)
    w.cc("share", f"ve={ve}")
    return w, b


@checks("QUEUE-10", "QUEUE-16")
def test_a_pass_starts_its_persons_tasks_and_everybody_gets_their_own_slots():
    w, bo = shares(2, 2, queue_round="off")                         # Ve's own program is stopped: it may lend Ve the slot Bo leaves free
    with w:
        w.sql(SEEN)
        theirs = [bo.new(f"Bo{n}")[0] for n in (1, 2)]
        w.working(*theirs)
        ours = [w.new(f"Ve{n}")[0] for n in (1, 2, 3)]
        assert [len(w.jobs_of(t)) for t in ours] == [1, 1, 0]
        more = bo.queued("Bo3")[0]
        w.working(*ours[:2])
        w.let_go(theirs[0])
        w.ended(theirs[0])
        bo.tick()                                                   # the pass of one person: only theirs
        assert len(w.jobs_of(more)) == 1 and not w.jobs_of(ours[2])
        w.let_go(theirs[1])
        w.ended(theirs[1])
        bo.tick()
        assert not w.jobs_of(ours[2]), "a pass for Bo started a task of Ve's"


@checks("QUEUE-17")
def test_an_idle_persons_slots_are_lent():
    w, bo = shares(2, 2)
    with w:
        ids = [w.new(f"Ve{n}")[0] for n in range(1, 5)]
        assert all(w.jobs_of(t) for t in ids) and len(w.live()) == 4


@differs("QUEUE-17", "queue", "went to Ve again")
def test_a_slot_that_was_lent_goes_back_to_its_person():
    w, bo = shares(2, 2)
    with w:
        ids = [w.new(f"Ve{n}")[0] for n in range(1, 5)]
        w.working(*ids)
        w.queued("Ve5")
        theirs = bo.queued("Bo1")[0]
        w.sql(SEEN)
        w.let_go(ids[0])
        w.ended(ids[0])
        w.tick()                                                    # Ve's pass comes first and leaves it
        bo.tick()
        assert w.jobs_of(theirs), "the slot of Bo's went to Ve again"


@checks("QUEUE-49")
def test_another_person_sees_only_that_a_thing_is_taken():
    w, bo = shares(2, 2)
    with w:
        a, _ = w.new("Secretive", "--hold", "press")
        w.sql(f"UPDATE tasks SET hidden_at = now(), hidden_why = 'forgotten' WHERE id = '{a}'")
        w.working(a)                                                # while it only starts, Python's `resources` may leave it out
        seen = bo.cc("resources").out
        assert "work that is not on your lists" in seen, (seen, [(j["state"], j["pid"], j["ended"], j["claimed"]) for j in w.jobs_of(a)])
        assert a not in seen and w.jobs_of(a)[0]["id"] not in seen and "Secretive" not in seen
        said = bo.queued("Waits", "--hold", "press")[1]
        assert "press" in said and a not in said

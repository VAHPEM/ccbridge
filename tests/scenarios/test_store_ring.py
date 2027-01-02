# -*- coding: utf-8 -*-
"""Store: changes that take several records at once never wait for each other in a ring (docs/core/spec/store.md, STORE-7)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks  # noqa: E402


def room(**config):
    return world.World(config={"queue_round": "off", **config})


@checks("STORE-7")
def test_many_different_changes_at_once_never_wait_for_each_other_in_a_ring():
    with room(max_parallel=1) as w:
        ids = storekit.waiting_tasks(w, 4)
        p, q = w.plan("Plan"), w.plan("Other")
        for n in range(5):
            new = w.words(f"Task new {n}", "--plan", p, "--step", "P1")
            mixed = [["rename", p, f"Plan {n}"], ["rename", q, f"Other {n}"], new, ["goal", "new", "--repo", world.REPO, "--title", f"Goal {n}"],
                     ["idea", "park", "--repo", world.REPO, "--text", f"idea {n}"], ["plan", "priority", p, ("high", "low")[n % 2], "--ve-words", f"as it is in round {n}"]]
            for t in ids:
                mixed += [["rename", t, f"Task {t[-5:]} {n}"], ["task", "hold", t, f"thing{n}"], ["task", "note", t, f"note {n}"], ["task", "ask-ve", t, f"this {n}?"]]
            storekit.at_once(w, *mixed)
            w.tick()
        storekit.at_once(w, *[["task", "abandon", t, "--why", "not needed"] for t in ids], ["rename", p, "Plan"])
        assert w.sql("SELECT deadlocks FROM pg_stat_database WHERE datname = 'factory'") == [{"deadlocks": 0}]
        assert "deadlock" not in w.path(world.TOP + "/postgres.log").read_text()


@checks("STORE-7")
def test_changes_that_all_wait_at_one_record_get_through_one_after_the_other():
    """Each round keeps one record from outside until at least 5 changes stand in line at it, then lets them go at the same moment: who had taken its
    rows in another order now has what the next in line wants."""
    with room(max_parallel=1) as w:
        t, other = storekit.waiting_tasks(w, 2)
        p = w.plan("Plan")
        w.cc("plan", "link", p, "P1", t)
        w.cc("plan", "link", p, "P1", other)
        line = "SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
        good = 0
        for n in range(6):
            row = (p, t)[n % 2]
            with storekit.held(w, f"SELECT id FROM tasks WHERE id = '{row}' FOR UPDATE"):
                begun = []
                for _ in range(2):
                    begun += [w.begin("plan", "link", p, "P1", x) for x in (t, other)] + [w.begin("plan", "link", p, "P1", x, "--clear") for x in (t, other)]
                begun += [w.begin("plan", "link", p, "P1", "--clear"), w.begin("task", "note", t, f"note {n}"), w.begin("rename", p, f"Plan {n}"), w.begin("rename", t, f"Name {n}")]
                world.until(lambda: w.sql(line)[0]["n"] >= 5 or all(a.done() for a in begun), "five changes stand in line", every=0.02)
            good += sum(a.result().code == 0 for a in begun)
            for x in (t, other):
                w.cc("plan", "link", p, "P1", x)
        assert w.sql("SELECT deadlocks FROM pg_stat_database WHERE datname = 'factory'") == [{"deadlocks": 0}]
        assert "deadlock" not in w.path(world.TOP + "/postgres.log").read_text()
        assert good >= 18, f"only {good} of 72 changes were made"

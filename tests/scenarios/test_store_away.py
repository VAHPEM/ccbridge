# -*- coding: utf-8 -*-
"""Store: the server is away, slow or full, and comes back: what the person is told, what waits, what is refused (docs/core/spec/store.md,
"Away, frozen, old", "Failure and recovery")."""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

CARD = {"card": {"capacity": 10, "unit": "MB"}}


def waiting_task(w):
    """A task that works and holds the card, and one that waits for it -> the one that waits."""
    t, _ = w.new("Alpha", "--hold", "card=10")
    w.working(t)
    return w.queued("Beta", "--hold", "card=10")[0]


def timed(w, *argv, code=1):
    t0 = time.monotonic()
    r = w.cc(*argv, code=code)
    return r, time.monotonic() - t0


@checks("STORE-30")
def test_a_command_gives_up_after_5_s_while_the_server_is_away_and_changes_nothing():
    with world.World(config={"max_parallel": 2, "resources": CARD, "queue_round": "off"}) as w:
        b = waiting_task(w)
        before, slack = w.tasks()[b], w.slack()
        w.store_away()
        _, took = timed(w, "task", "hold", b, "card=1")
        assert 4 <= took <= 6 + slack, f"gave up after {took:.1f} s"
        w.store_back()
        assert w.tasks()[b] == before


@differs("STORE-30", "store", "does not say that nothing was changed")
def test_the_command_says_that_nothing_was_changed():
    with world.World(config={"queue_round": "off"}) as w:
        t, _ = w.new("Alpha")
        w.store_away()
        r = w.cc("task", "hold", t, "x", code=1)
        assert "nothing was changed" in r.out + r.err, f"it does not say that nothing was changed: {r.err[-300:]}"


@checks("STORE-31")
@pytest.mark.parametrize("spool", ["writable", "no room"])
def test_jobs_that_end_while_the_server_is_away_lose_no_record(spool):
    with world.World(config={"max_parallel": 5, "queue_round": "off"}) as w:
        tasks = [w.new(f"T{n}")[0] for n in range(5)]
        w.working(*tasks)
        signs = [w.path(f"{w.tasks()[t]['workdir']}/{t}.go") for t in tasks]                    # `let_go` would ask the server
        jobs = [w.jobs_of(t)[0]["id"] for t in tasks]
        pids = [w.jobs()[j]["pid"] for j in jobs]
        folder = w.path(world.STATE + "/spool")
        folder.mkdir(mode=0o700, exist_ok=True)
        w.store_away()
        if spool == "no room":
            folder.chmod(0o500)                                                                 # as a full disk: nothing can be written there
        for s in signs:
            s.touch()
        if spool == "no room":
            world.until(lambda: not w.processes("fake_claude"), "the workers have ended")
            assert [p for p in w.cell.ps() if p["pid"] in pids], "a runner gave its record up while it could not write it"
            assert storekit.waiting(w) == []
            folder.chmod(0o700)
        world.until(lambda: {j.rsplit(".", 1)[0] for j in storekit.waiting(w)} and all(any(n.startswith(j + "-") for n in storekit.waiting(w)) for j in jobs),
                    "every job has a record on the disk")
        w.store_back()

        def over():
            w.tick()
            return not w.live() and not storekit.waiting(w)
        world.until(over, "all records are taken in", world.LIMIT + w.slack())
        assert [w.jobs()[j]["state"] for j in jobs] == ["done"] * 5


@checks("STORE-32")
def test_the_pause_is_still_known_and_holds_while_the_server_is_away():
    with world.World(config={"queue_round": "off"}) as w:
        w.cc("pause", "on")
        t, _ = w.queued("Alpha")
        w.store_away()
        r = w.cc("pause", "status")
        assert "is paused" in r.out, r
        w.cc("tick", code=1)
        w.store_back()
        w.tick()
        assert not w.jobs_of(t), "a start passed the brake"


@checks("STORE-6")
def test_a_change_that_finds_its_row_held_gives_up_after_5_s_and_changes_nothing():
    with world.World(config={"max_parallel": 2, "resources": CARD, "queue_round": "off"}) as w:
        b = waiting_task(w)
        before, slack = w.tasks()[b], w.slack()
        with storekit.held(w, f"SELECT 1 FROM tasks WHERE id = '{b}' FOR UPDATE"):
            _, took = timed(w, "task", "hold", b, "card=1")
            assert 4 <= took <= 6 + slack, f"refused after {took:.1f} s"
        assert w.tasks()[b] == before


@checks("STORE-5")
@pytest.mark.parametrize("cut", ["line", "server"])
def test_a_line_lost_at_the_commit_leaves_a_true_answer(cut):
    with world.World(config={"max_parallel": 2, "resources": CARD, "queue_round": "off"}) as w:
        b = waiting_task(w)
        before, slack = w.tasks()[b], w.slack()
        w.sql("CREATE FUNCTION slow_end() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(60); RETURN NULL; END $$; "
              "CREATE CONSTRAINT TRIGGER slow_end AFTER UPDATE ON tasks DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
              f"WHEN (NEW.id = '{b}') EXECUTE FUNCTION slow_end()")
        change = w.begin("task", "hold", b, "card=1")
        at_commit = "SELECT pid FROM pg_stat_activity WHERE wait_event = 'PgSleep' AND query ILIKE 'commit%'"
        world.until(lambda: w.sql(at_commit) or change.done(), "the change is at its commit", every=0.02)
        assert not change.done(), change.result()
        t0 = time.monotonic()
        if cut == "line":
            w.sql(f"SELECT pg_terminate_backend(pid) FROM ({at_commit}) q")
        else:
            w.store_away()
        r = change.result()
        took = time.monotonic() - t0
        if cut == "server":
            w.store_back()
        assert took <= 11 + slack, f"answered after {took:.1f} s"                                 # 5 s to find out, 5 s for a server that is away
        saved = w.tasks()[b] != before
        if "look before you repeat" not in r.out + r.err:
            assert saved == (r.code == 0), (saved, r)


@checks("STORE-31", "STORE-30")
def test_lines_and_open_files_do_not_pile_up_over_losses_of_the_server():
    with world.World() as w:                                                                    # with the service that looks by itself
        t, _ = w.new("Alpha")
        w.working(t)
        w.cc("serve")

        def count():
            long = [p["pid"] for p in w.processes(" -m ccbridge")]
            files = {}
            for pid in long:
                try:
                    files[pid] = len(list(w.path(f"/proc/{pid}/fd").iterdir()))
                except FileNotFoundError:
                    continue
            lines = w.sql("SELECT count(*) AS n FROM pg_stat_activity WHERE datname = 'factory' AND backend_type = 'client backend'")[0]["n"]
            return files, lines

        seen = []
        for _ in range(10):
            w.store_away()
            w.cc("status", code=1)
            w.store_back()
            w.cc("status", code=None)
            seen.append(count())
        early, late = seen[:3], seen[-3:]
        assert early[0][0], "no program of the core runs, so nothing was looked at"
        # the numbers swing by up to 4 with what a program just does; a file left open at each loss rises above that
        grown = {p: [s[0].get(p) for s in seen] for p in early[0][0] if all(p in s[0] for s in early + late)
                 and min(s[0][p] for s in late) > max(s[0][p] for s in early) + 4}
        assert not grown, f"open files grew: {grown}"
        assert min(s[1] for s in late) <= max(s[1] for s in early) + 1, f"lines to the server: {[s[1] for s in seen]}"

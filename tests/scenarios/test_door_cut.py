# -*- coding: utf-8 -*-
"""Door: a line that breaks, a door that is away, and too many at once (docs/core/spec/door.md, "Requests", "Load", "Failure and recovery")."""
import contextlib
import os
import signal
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doorkit  # noqa: E402
import storekit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402


def ended(w):
    t, _ = w.new("Alpha")
    w.working(t)
    w.let_go(t)
    w.ended(t)
    return t


@checks("DOOR-18", "DOOR-13")
@pytest.mark.parametrize("way", ["up", "down"])
def test_a_line_cut_anywhere_leaves_one_change_or_none_and_the_command_says_which(way):
    with doorkit.room() as w:
        t = ended(w)
        with doorkit.relay(w) as seen:
            w.cc("rename", t, "Name")
            sizes = [m["size"] for m in seen() if m["line"] == 1 and m["way"] == way]
        ends = [sum(sizes[:n + 1]) for n in range(len(sizes))]
        changes = f"SELECT count(*) AS n FROM events WHERE kind = 'decision' AND task_id = '{t}'"   # a second rename to the same name shows only here
        assert w.sql(changes)[0]["n"] == 1, "a rename is not one event: nothing can be counted"
        for n, at in enumerate(sorted({1, *ends, *(e - 3 for e in ends[-4:])})):
            was, new, before = w.tasks()[t]["title"], f"Name {n}", w.sql(changes)[0]["n"]
            with doorkit.relay(w, **{way: at}) as seen:
                r = w.cc("rename", t, new, code=None)
                assert [m for m in seen() if "cut" in m], f"nothing was cut at {at}"
            now = w.tasks()[t]["title"]
            assert now == (new if r.code == 0 else was), f"cut {way} at byte {at}: {was} -> {now}, and the command said {r}"
            times = w.sql(changes)[0]["n"] - before
            assert times == (r.code == 0), f"cut {way} at byte {at}: applied {times} times, and the command said {r}"


@checks("DOOR-33")
def test_without_the_door_a_command_changes_nothing_by_itself():
    with doorkit.room() as w:
        t = ended(w)
        pid, = {p["pid"] for p in w.holders(world.STATE + "/run/door.lock")}
        w.cell.kill(pid, signal.SIGKILL)
        world.until(lambda: not w.holders(world.STATE + "/run/door.lock"), "the door has no owner")
        was = w.tasks(), w.sql("SELECT count(*) AS n FROM events")
        r = w.cc("rename", t, "Beta", code=1)
        assert r.err.strip() and (w.tasks(), w.sql("SELECT count(*) AS n FROM events")) == was


@contextlib.contextmanager
def at_its_commit(w, t):
    """A rename of `t` whose transaction waits in its commit, and whose line is cut meanwhile
    -> (what the door said about it so far when asked, the command, the function that lets the commit go on)."""
    w.sql("""CREATE FUNCTION slow() RETURNS trigger LANGUAGE plpgsql SET lock_timeout = 0 AS
             $$ BEGIN IF NEW.title = 'Gamma' THEN PERFORM pg_advisory_xact_lock(424242); END IF; RETURN NULL; END $$;
             CREATE CONSTRAINT TRIGGER slow AFTER UPDATE ON tasks DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION slow()""")
    with contextlib.ExitStack() as holder:
        holder.enter_context(storekit.held(w, "SELECT pg_advisory_xact_lock(424242)"))
        with doorkit.relay(w) as seen:
            run = w.begin("rename", t, "Gamma")
            world.until(lambda: w.sql("SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND query ILIKE 'commit%'"), "the commit waits")
            change = doorkit.saved_ids(seen())[-1]                              # the relay ends here, and every line through it
        ask = [{"say": doorkit.greeting(w)}, {"say": {"saved": change}}]
        yield doorkit.talk(w, *ask)[1]["got"], run, holder.close, lambda: doorkit.talk(w, *ask)[1]["got"]


@checks("DOOR-38")
def test_a_change_at_its_commit_is_called_lost_by_nobody():
    with doorkit.room() as w:
        t = ended(w)
        with at_its_commit(w, t) as (said, run, let_go, ask):
            assert said.get("v") is None, f"the door calls a change lost that is saved a moment later: {said}"
            assert w.tasks()[t]["title"] == "Alpha", "the commit did not wait"
            let_go()
            world.until(lambda: w.tasks()[t]["title"] == "Gamma", "the change is saved")
            r = run.result()                                                    # it waited for the end, or it says that it cannot tell
            assert r.code in (0, 1) and "nothing was changed" not in r.err and (r.code == 0 or r.err.strip()), r
            assert ask()["v"] is True


@differs("DOOR-38", "door", "instead of null")
def test_a_change_at_its_commit_is_not_known_yet():
    with doorkit.room() as w:
        t = ended(w)
        with at_its_commit(w, t) as (said, run, let_go, _):
            let_go()
            run.result()
        assert "v" in said and said["v"] is None, f"an answer instead of null: {said}"


@checks("DOOR-30")
def test_many_slow_requests_of_one_person_leave_places_for_another():
    with doorkit.room() as w:
        doorkit.second(w)
        slack = w.slack()
        go = world.TOP + "/go"
        with doorkit.is_now(w, "bo"):
            other = doorkit.begin(w, {"say": doorkit.greeting(w)}, {"sign": world.TOP + "/open"}, {"until": go}, *[{"say": {"saved": "1"}}, {"hear": 0.1}] * 70)
            world.until(lambda: w.path(world.TOP + "/open").exists(), "the line of the other person is open")
        waiting, most = "SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event_type = 'Lock'", 0
        with storekit.held(w, "LOCK TABLE ideas IN ACCESS EXCLUSIVE MODE"):
            runs = {n: w.begin("idea", "park", "--repo", world.REPO, "--text", f"thought {n}") for n in range(40)}
            world.until(lambda: w.sql(waiting)[0]["n"] >= 12, "the places of one person are taken")
            w.write(go, "")
            while not other.done():
                most = max(most, w.sql(waiting)[0]["n"])
            said = doorkit.answers(other)
        reads = [a for a in said[1:] if "silent" not in a]
        assert len(reads) == 70 and all("v" in a["got"] and a["s"] < 1 + slack for a in reads), [a for a in reads if "v" not in a["got"] or a["s"] >= 1 + slack]
        assert most == 12, f"{most} requests of one person were at work at once"
        codes = {n: r.result().code for n, r in runs.items()}
        kept = [i["title"] for i in w.sql("SELECT title FROM ideas")]
        assert sorted(kept) == sorted(f"thought {n}" for n, c in codes.items() if c == 0) and set(codes.values()) <= {0, 1}, (codes, kept)

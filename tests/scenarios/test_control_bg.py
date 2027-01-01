# -*- coding: utf-8 -*-
"""Control: the background runs of a request, and the panes during a pause (docs/core/spec/control.md, "Background runs", CTRL-16)."""
import os
import shlex
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import merges  # noqa: E402
import panes  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

NOW = {"boot_hold_min": 0, "boot_start_spacing_s": 0}
WHY = ("--why", "the scenario asks for it")
NO_BOX = ["unshare", "--user", "--map-current-user", "--keep-caps", "--mount", "sh", "-c", 'mount --bind /dev/null /usr/bin/bwrap && exec "$@"', "sh"]
GOES_ON = "while :; do sleep 0.2; done"


def begin(w, rid, name, script, **how):
    return panes.order(w, "req", "bg", "start", rid, "--name", name, "--", "/bin/sh", "-c", script, **how)


def begun(w, rid, name, script=GOES_ON):
    code, said = begin(w, rid, name, script)
    assert code == 0, said


def alive(w, mark):
    """The programs of a run whose words have this mark in them, without the boxes around them."""
    shells = {p["pid"]: p["parent"] for p in w.processes(mark) if p["argv"][0] == "/bin/sh"}
    return [pid for pid, parent in shells.items() if parent not in shells]      # a shell that begins a program is two of its name for an instant


@checks("CTRL-51", "CTRL-7")
def test_restart_all_brings_back_the_runs_and_panes_that_stop_all_stopped_and_no_other():
    with panes.panes_world(config=NOW) as w:
        rid = panes.request(w)
        pane = panes.hosts(w)
        for name in "AB":
            begun(w, rid, name, f": mark{name}; {GOES_ON}")
        w.cc("req", "bg", "stop", rid, "--name", "A", *WHY)
        w.cc("stop-all", "--yes", "--now")
        assert not alive(w, "mark") and not panes.hosts(w)
        w.cc("restart-all", code=None)
        world.until(lambda: alive(w, "markB") and panes.hosts(w), "the run and the pane are back", 120 + w.slack())
        assert len(alive(w, "markB")) == 1 and not alive(w, "markA")
        assert panes.runs(w, rid)["A"]["state"].startswith("stopped")
        assert [d for _, d in panes.hosts(w)] == [d for _, d in pane]
        w.cc("stop-all", "--yes", "--now")
        w.cc("req", "bg", "stop", rid, "--name", "B", *WHY)
        w.cc("restart-all", code=None)
        world.until(lambda: panes.hosts(w), "the pane is back", 120 + w.slack())
        assert not alive(w, "mark"), "a run that was stopped by command began again"


@checks("CTRL-12")
def test_a_restart_starts_the_panes_then_the_jobs_then_the_background_runs():
    with panes.panes_world(config=dict(NOW, restart_all_spacing_s=4)) as w:
        rid = panes.request(w)
        begun(w, rid, "B", f": markB; {GOES_ON}")
        a, _ = w.new("Alpha")
        w.working(a)
        w.cc("stop-all", "--yes", "--now")
        assert not w.live() and not alive(w, "markB") and not panes.hosts(w)
        back, came = w.begin("restart-all"), []

        def look():
            for kind, there in (("run", alive(w, "markB")), ("job", w.live()), ("pane", panes.hosts(w))):      # the last first: two in one look come out wrong
                if there and kind not in came:
                    came.append(kind)
            return len(came) == 3
        world.until(look, "all three are back", 120 + w.slack())
        back.result()
        assert came == ["pane", "job", "run"], came


@differs("CTRL-12", "control", "a background run went first")
def test_a_restart_starts_the_merge_queue_before_the_background_runs():
    with panes.panes_world(config=dict(NOW, restart_all_spacing_s=10, **merges.CONFIG)) as w:
        merges.suite(w)
        rid = panes.request(w)
        begun(w, rid, "B", f": markB; {GOES_ON}")
        merges.merging(w, "Alpha")
        w.cc("stop-all", "--yes", "--now")
        assert not alive(w, "markB") and "runner none" in w.cc("merge", "status").out
        back = w.begin("restart-all")
        world.until(lambda: alive(w, "markB"), "the run is back", 120 + w.slack())
        said = w.cc("merge", "status").out              # its batch stays at its tests, so its runner lives on
        assert "runner none" not in said, f"a background run went first\n{said}"
        back.result()


@checks("CTRL-33")
def test_a_run_that_is_paused_as_it_ends_is_paused_or_has_its_exit_code():
    with panes.panes_world(config=NOW) as w:
        rid = panes.request(w)
        go, names = panes.ORDERS + "/go", [f"R{i}" for i in range(12)]
        for i, name in enumerate(names):                # they end one shortly after the other, so that some pause hits the moment
            begun(w, rid, name, f"while [ ! -e {go} ]; do sleep 0.02; done; i=0; while [ $i -lt {i * 1500} ]; do i=$((i+1)); done; exit 7")
        pauses = [w.begin("req", "bg", "pause", rid, "--name", n, *WHY) for n in names]
        world.until(lambda: any(r["state"] != "running" for r in panes.runs(w, rid).values()), "the first is paused", every=0.01)
        w.write(go, "")
        for p in pauses:
            p.result()

        def over():
            now = {n: r["state"] for n, r in panes.runs(w, rid).items()}
            return not {"running", "pausing"} & set(now.values()) and now
        states = world.until(over, "every run has its state")
        assert set(states) == set(names) and set(states.values()) <= {"paused", "ended exit 7"}, states
        assert "paused" in states.values()


@checks("CTRL-34")
def test_nothing_below_a_run_may_change_anything():
    with panes.panes_world(config=NOW) as w:
        rid = panes.request(w)
        me = f"env -i HOME={world.HOME} CCBRIDGE_HOME={world.STATE} PATH={world.HOME}/bin:/usr/bin:/bin {w.tree}/bin/ccbridge"
        new = shlex.join(["task", "new", "--kind", "build", "--repo", world.REPO, "--title", "From below", "--small", "--do", "Change a file.", "--verify", "true"])
        begun(w, rid, "A", f"(setsid sh -c '{me} pause on; echo code $?'; setsid {me} {new}; echo code $?) 2>&1 & wait")
        world.until(lambda: panes.runs(w, rid)["A"]["state"].startswith("ended"), "the run has ended")
        said = w.path(panes.runs(w, rid)["A"]["out"]).read_text()
        assert said.count("code 2") == 2 and said.count("refused") >= 2, said
        assert not w.tasks() and "paused since" not in w.cc("pause", "status", code=None).out


@checks("CTRL-35", "CTRL-36")
def test_a_run_needs_its_box_and_its_own_eureka():
    with panes.panes_world(config=NOW) as w:
        rid = panes.request(w)
        w.sure(NO_BOX, "! test -s /usr/bin/bwrap")
        code, said = begin(w, rid, "A", f": markA; {GOES_ON}", before=NO_BOX)
        assert code and "refused" in said and not alive(w, "markA"), said
        begun(w, rid, "B", f": markB; {GOES_ON}")
        w.cc("req", "bg", "pause", rid, "--name", "B", *WHY)
        r = w.cc("req", "bg", "resume", rid, "--name", "B", *WHY, before=NO_BOX, code=None)
        assert r.code and not alive(w, "markB"), r
        w.cc("req", "bg", "resume", rid, "--name", "B", *WHY)
        one = world.until(lambda: alive(w, "markB"), "it runs again")

        w.cc("req", "bg", "start", rid, "--name", "C", "--", "/bin/sh", "-c", ": markC", code=2)        # not from its Eureka's pane
        w.cc("eureka", "close", "--repo", world.REPO, "--force")
        world.until(lambda: not panes.agents(w), "its pane is closed")
        w.cc("eureka", "open", "--repo", world.REPO, "--owner", "app:other")
        world.until(lambda: panes.agents(w), "another owner's pane is open")
        assert begin(w, rid, "C", ": markC")[0] == 2
        for what in ("pause", "stop", "resume"):
            code, said = panes.order(w, "req", "bg", what, rid, "--name", "B", *WHY)
            assert code == 2, f"{what}: {code} {said}"
        assert alive(w, "markB") == one and "C" not in panes.runs(w, rid)


@checks("CTRL-16")
def test_a_pause_leaves_the_panes_and_the_board_alone():
    with panes.panes_world(config=NOW) as w:
        def living():
            return {p["pid"] for p in w.cell.ps() if p["argv"] and not p["argv"][0].startswith("postgres:")}
        first = living()                                # the board's processes are among them
        w.cc("eureka", "open", "--repo", world.REPO)
        w.cc("eureka", "open", "--repo", world.REPO, "--owner", "app:other")
        world.until(lambda: len(panes.agents(w)) == 2, "two panes are open")
        a, _ = w.new("Alpha")
        w.working(a)

        first &= living()                               # those of them that last

        def there():
            return panes.hosts(w), panes.agents(w), first & living()
        before = there()
        w.cc("pause", "on")
        assert not w.live() and there() == before
        assert panes.shell(w, "echo it takes input") == (0, "it takes input\n")
        w.cc("pause", "off")
        assert there() == before

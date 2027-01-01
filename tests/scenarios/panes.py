# -*- coding: utf-8 -*-
"""A pane of a request's Eureka in a scenario's room: a real pane host with `pane_agent.py` in it, which runs the commands the scenario gives it."""
import json
import shlex

import world

ORDERS = world.REPO + "/.orders"


def panes_world(**how):
    """A world whose panes have the stand-in. Its service (the board) runs; panes are opened through it."""
    tree = str(how.get("tree", world.cell.TREE))
    env = dict({"CCBRIDGE_CLAUDE": tree + "/tests/scenarios/pane_agent.py", "SCENARIO_ORDERS": ORDERS}, **how.pop("env", {}))
    w = world.World(env=env, **how)
    try:
        w.serve()
    except BaseException:
        w.close()
        raise
    return w


def hosts(w):
    """The pane hosts that live, each the parent of a pane's program: [(pid, the folder of the pane)]."""
    ps = {p["pid"]: p for p in w.cell.ps()}
    return sorted((p["parent"], ps[p["parent"]]["argv"][-1]) for p in ps.values() if "/pane_agent.py" in " ".join(p["argv"]) and p["parent"] in ps)


def agents(w):
    return sorted(p["pid"] for p in w.processes("/pane_agent.py"))


def request(w, *more):
    """A request at work -> its id. `ccbridge req new` opens the pane of its Eureka, which takes it."""
    r = w.cc("req", "new", "--repo", world.REPO, "--fast", "--title", "Speed", "--question", "Is it faster?", "--decision", "switch or not", *more)
    rid = r.out.split()[0]
    try:
        world.until(lambda: agents(w), "its pane is open")
    except AssertionError as e:
        raise AssertionError(f"{e}\n{w.cc('req', 'show', rid, code=None).out}") from None
    code, said = order(w, "req", "take", rid)
    assert code == 0, said
    return rid


def order(w, *argv, before=(), limit=world.LIMIT):
    """One `ccbridge` command given from inside the pane -> (its exit code, what it said). With several panes open any of them takes it."""
    return shell(w, shlex.join([*before, w.tree + "/bin/ccbridge", *map(str, argv)]), limit)


def shell(w, script, limit=world.LIMIT):
    w.orders = getattr(w, "orders", 0) + 1
    name = f"{ORDERS}/{w.orders:04}"
    w.write(name + ".new", f"cd {world.REPO}\n{script}\n")
    w.path(name + ".new").rename(w.path(name + ".sh"))
    done = w.path(name + ".sh.done")
    world.until(done.exists, f"the pane ran: {script}", limit)
    code, _, said = done.read_text().partition("\n")
    return int(code), said


def runs(w, rid):
    """The request's background runs by name, as `ccbridge req bg list` tells them."""
    return {r["name"]: r for r in json.loads(w.cc("req", "bg", "list", rid, "--json").out)}

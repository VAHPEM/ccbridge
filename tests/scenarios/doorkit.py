# -*- coding: utf-8 -*-
"""What the door's scenarios need beside the frame (docs/core/spec/door.md, "Frames"): lines to the socket, a relay that cuts one, and other callers.

The room has one Linux account. Who it is for the core says the list of people, so a scenario makes the same account another person's (`is_now`):
the door then sees a second person, one who has left, or nobody, by the kernel's user id as always."""
import contextlib
import json
import os
import pwd

import cell
import world

SOCKET = world.STATE + "/run/door.sock"
PROGRAM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "door_line.py")
ME = pwd.getpwuid(os.getuid()).pw_name


def room(**config):
    """A world whose commands go through the door, with the service that has it."""
    w = world.World(config={"queue_round": "off", "door": "on", **config})
    try:
        w.sql(f"UPDATE people SET account = '{ME}' WHERE id = 've'")
        w.serve()
        opened(w)
    except BaseException:
        w.close()
        raise
    return w


def opened(w, path=SOCKET):
    world.until(lambda: w.path(path).is_socket(), "the door's socket is there")


def second(w, pid="bo"):
    """A second person of the list; nobody in the room has their account."""
    w.sql(f"INSERT INTO people (id, name, account, slots) VALUES ('{pid}', '{pid.title()}', '{pid}', 4)")


def _account(w, pid):
    w.sql(f"UPDATE people SET account = id WHERE account = '{ME}'")                                 # an account of no one in the room
    if pid:
        w.sql(f"UPDATE people SET account = '{ME}' WHERE id = '{pid}'")


@contextlib.contextmanager
def is_now(w, pid):
    """This account is `pid`'s until the block ends, and nobody's with None."""
    _account(w, pid)
    try:
        yield
    finally:
        _account(w, "ve")


def begin(w, *steps, before=(), path=SOCKET, limit=world.LIMIT):
    """`door_line.py talk` beside others; `answers()` reads its end."""
    return w._ask([*before, cell.PYTHON, program(w), "talk", path, json.dumps(steps)], world.TOP, None, limit)


def program(w):
    return PROGRAM.replace(cell.TREE, w.tree, 1)


def answers(begun):
    r = begun.result()
    assert r.code == 0, r
    return [json.loads(x) for x in r.out.splitlines()]


def talk(w, *steps, **how):
    return answers(begin(w, *steps, **how))


def schema(w):
    return w.sql("SELECT max(version) AS v FROM migrations")[0]["v"]


def greeting(w, **more):
    """A greeting that this door takes: version 2, or 1 while the door speaks only that (docs/core/spec/door.md, "Interface")."""
    return {"door": version(w.tree, w), "schema": schema(w), **more}


_versions = {}


def version(tree, w):
    if tree not in _versions:
        said = talk(w, {"say": {"door": 2, "schema": schema(w)}})[0]
        _versions[tree] = 2 if "ok" in said.get("got", {}) else 1
    return _versions[tree]


@contextlib.contextmanager
def relay(w, **plan):
    """Between the commands and the door until the block ends -> a function that gives what has gone through (`door_line.py`)."""
    relay.n += 1
    log = f"{world.TOP}/relay{relay.n}.log"
    w.write(log, "")
    there = w.path(SOCKET).stat().st_ino
    pid = w.spawn([cell.PYTHON, program(w), "relay", SOCKET, log, json.dumps(plan)], f"{world.TOP}/relay{relay.n}.out")
    world.until(lambda: w.path(SOCKET).is_socket() and w.path(SOCKET).stat().st_ino != there, "the relay stands before the door")
    try:
        yield lambda: [json.loads(x) for x in w.path(log).read_text().splitlines()]
    finally:
        w.cell.kill(pid)
        w.path(SOCKET + ".real").rename(w.path(SOCKET))


relay.n = 0


def saved_ids(seen):
    """The change ids that the door named in what went through the relay, in their order."""
    named = [m["message"].get("change_id") or m["message"].get("xid") for m in seen if m["way"] == "down" and m.get("message")]
    return [x for x in named if x]


def said_again(seen, every=False):
    """What the last line of a command, or `every` one of it, said to the door after its greeting, to be said once more as something new."""
    lines = {m["line"] for m in seen if m["line"]}
    again = []
    for n in sorted(lines) if every else [max(lines)]:
        again += [m["message"] for m in seen if m["line"] == n and m["way"] == "up" and m.get("message")][1:]
    return [dict(m, ref=m["ref"] + "-again") if "ref" in m else m for m in again]


def refusals(seen):
    """The texts of the errors that came through the relay."""
    return [m["message"]["error"]["text"] for m in seen if m["way"] == "down" and "error" in (m.get("message") or {})]

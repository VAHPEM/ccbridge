# -*- coding: utf-8 -*-
"""Door: the socket, its one owner, and what a line may send (docs/core/spec/door.md, "The socket", "Greeting", "Load")."""
import os
import signal
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import doorkit  # noqa: E402
import world  # noqa: E402
from marks import checks, differs  # noqa: E402

LOCK = world.STATE + "/run/door.lock"
GIB = 1 << 30


def owner(w):
    """The process that holds the door."""
    pids = {p["pid"] for p in w.holders(LOCK)}
    assert len(pids) == 1, f"{len(pids)} processes hold the door"
    return pids.pop()


def size(w, pid):
    """Bytes of memory that are this process's own."""
    return int(w.sh(f"grep RssAnon /proc/{pid}/status").split()[1]) * 1024


def text(answer):
    return answer["got"]["error"]["text"]


def once_more(w, pid):
    """The same program as this process, in its folder and with its settings, as its unit starts it."""
    argv = next(p["argv"] for p in w.cell.ps() if p["pid"] == pid)
    env = dict(x.split("=", 1) for x in w.path(f"/proc/{pid}/environ").read_bytes().decode().split("\0") if "=" in x)
    return w._ask(argv, w.sh(f"readlink /proc/{pid}/cwd").strip(), env, world.LIMIT)


@checks("DOOR-1", "DOOR-2", "DOOR-3")
def test_one_service_has_the_door_and_the_next_one_takes_it_over_from_a_dead_one():
    with doorkit.room() as w:
        first, socket = owner(w), w.path(doorkit.SOCKET).stat()
        assert socket.st_mode & 0o777 == 0o600 and w.path(doorkit.SOCKET).parent.stat().st_mode & 0o777 == 0o700
        began = time.monotonic()
        again = once_more(w, first).result()
        assert time.monotonic() - began < 2 + w.slack()
        assert again.code == 1 and again.err.strip(), f"the second service: {again}"
        assert owner(w) == first and w.path(doorkit.SOCKET).stat().st_ino == socket.st_ino
        assert doorkit.talk(w, {"say": doorkit.greeting(w)})[0]["got"]["ok"]
        w.cell.kill(first, signal.SIGKILL)
        world.until(lambda: not w.holders(LOCK), "the door has no owner")
        assert w.path(doorkit.SOCKET).is_socket(), "a killed service leaves its socket"
        w.serve()
        began = time.monotonic()
        world.until(lambda: w.holders(LOCK) and w.path(doorkit.SOCKET).stat().st_ino != socket.st_ino, "the door is served again")
        assert time.monotonic() - began < 5 + w.slack()
        assert owner(w) != first and doorkit.talk(w, {"say": doorkit.greeting(w)})[0]["got"]["ok"]


@differs("DOOR-1", "door", "does not say which process")
def test_a_second_service_names_the_process_of_the_first():
    with doorkit.room() as w:
        first = owner(w)
        again = once_more(w, first).result()
        assert str(first) in again.err, f"the second service does not say which process has the door: {again.err}"


def without_the_store(w):
    """The service is started anew after the store was switched off -> what its start said."""
    w.cell.kill(owner(w), signal.SIGTERM)
    world.until(lambda: not w.holders(LOCK), "the service has ended")
    w.settings(store="off")
    return w.cc("serve", code=None)


@checks("DOOR-5")
def test_the_door_opens_only_with_the_store_and_says_why_not():
    with doorkit.room() as w:
        said = without_the_store(w)
        assert not w.holders(LOCK) and "store" in said.out + said.err, said
    with world.World(config={"queue_round": "off", "door": "off"}) as w:
        w.serve()
        w.cc("log", "--kind", "decision", "without a door")                                          # the service and the store work
        assert not w.holders(LOCK) and not w.path(doorkit.SOCKET).exists()


@differs("DOOR-5", "door", "the service does not run without the store")
def test_the_service_runs_without_the_store():
    with doorkit.room() as w:
        said = without_the_store(w)
        assert said.code == 0, f"the service does not run without the store: {said.err}"


@checks("DOOR-4")
def test_a_command_sends_nothing_to_a_socket_of_another_account():
    with world.World(config={"queue_round": "off"}) as w:
        place = world.TOP + "/core-run"
        w.sh(f"mkdir -m 700 {place}")
        w.spawn([doorkit.cell.PYTHON, doorkit.program(w), "listen", place + "/door.sock", world.TOP + "/heard"], world.TOP + "/listen.out")
        doorkit.opened(w, place + "/door.sock")
        w.settings(door="on", core="daemon", core_run=place)                                         # the core is another account than the one that listens
        r = w.cc("log", "--kind", "decision", "a word for the core alone", code=1)
        heard = w.path(world.TOP + "/heard")
        assert r.err.strip() and (not heard.exists() or not heard.read_text().replace("line", "").strip()), "a stranger's socket got bytes"


@differs("DOOR-9", "door", "says nothing about versions")
def test_a_greeting_of_another_version_is_told_who_is_older():
    with doorkit.room() as w:
        g = doorkit.greeting(w)
        new = doorkit.talk(w, {"say": dict(g, door=99)}, {"hear": 5})
        old = doorkit.talk(w, {"say": dict(g, door=0)}, {"hear": 5})
        assert "closed" in new[1] and "closed" in old[1]
        assert "99" in text(new[0]) and text(new[0]) != text(old[0]), f"the refusal says nothing about versions: {text(new[0])}"


@checks("DOOR-9")
def test_a_greeting_of_another_version_is_refused():
    with doorkit.room() as w:
        for other in (0, 99):
            said = doorkit.talk(w, {"say": dict(doorkit.greeting(w), door=other)}, {"hear": 5})
            assert text(said[0]) and "closed" in said[1]


@differs("DOOR-10", "door", "the version before is not served")
def test_a_program_one_version_of_the_tables_behind_is_served():
    with doorkit.room() as w:
        said = doorkit.talk(w, {"say": dict(doorkit.greeting(w), schema=doorkit.schema(w) - 1)})[0]
        assert "ok" in said["got"], f"the version before is not served: {said}"


@checks("DOOR-13", "DOOR-32")
def test_garbage_half_a_message_and_a_length_beyond_reason_cost_one_line_and_nothing_else():
    with doorkit.room() as w:
        g, pid = doorkit.greeting(w), owner(w)
        other = doorkit.begin(w, {"say": g}, {"until": world.TOP + "/go"}, {"say": {"saved": "1"}})  # somebody else's line, open all the while
        before = size(w, pid)
        for raw in ("ffffffff", (65 << 20).to_bytes(4, "big").hex(), "00000004" + b"[[[[".hex(), "00000002" + b"[]".hex()):
            said = doorkit.talk(w, {"say": g}, {"raw": raw}, {"hear": 5}, {"hear": 5})
            assert text(said[1]) and "closed" in said[2], f"{raw}: {said}"
        assert size(w, pid) - before < GIB / 16, "the door took memory for what was only announced"
        began = time.monotonic()
        half = doorkit.talk(w, {"say": g}, {"raw": "00000100" + b'{"command": "task.new"'.hex()}, {"hear": 60}, {"hear": 5})
        assert text(half[1]) and "closed" in half[2]
        assert 9 <= half[1]["s"] and time.monotonic() - began < 10 + 5 + w.slack(), half[1]
        silent = doorkit.talk(w, {"hear": 60})[0]
        assert silent.get("closed", silent.get("s", 0)) < 5 + 2 + w.slack(), f"a line without a greeting: {silent}"
        w.write(world.TOP + "/go", "")
        assert "v" in doorkit.answers(other)[1]["got"] and owner(w) == pid


@checks("DOOR-19")
def test_a_name_that_the_door_does_not_know_is_refused_and_the_line_goes_on():
    with doorkit.room() as w:
        said = doorkit.talk(w, {"say": doorkit.greeting(w)}, {"say": {"command": "task.fly", "args": {}, "ref": "r1"}},
                            {"say": {"read": "task.fly", "args": {}}}, {"say": {"saved": "1"}})
        assert text(said[1]) and text(said[2]) and "v" in said[3]["got"], said


@checks("DOOR-36")
def test_a_line_of_the_panes_is_not_for_a_shell():
    with doorkit.room() as w:
        said = doorkit.talk(w, {"say": doorkit.greeting(w, panes=1)}, {"hear": 5})
        assert "ok" not in said[0]["got"] and text(said[0]) and "closed" in said[1]


@checks("DOOR-31")
@pytest.mark.parametrize("what, limit", [("read", 0.05), ("change", 0.2)])
def test_the_door_answers_at_once(what, limit):
    with doorkit.room() as w:
        if what == "read":
            took = [a["s"] for a in doorkit.talk(w, {"say": doorkit.greeting(w)}, *[{"say": {"saved": "1"}}] * 300)[1:]]
        else:                                                   # what a command with one change takes more than one that only asks for its help
            took = []
            for n in range(20):
                began = time.monotonic()
                w.cc("log", "--kind", "decision", f"line {n}")
                middle = time.monotonic()
                w.cc("log", "--help")
                took.append(middle - began - (time.monotonic() - middle))
        late = sorted(took)[int(len(took) * 0.95) - 1]
        assert late < limit + w.slack(), f"95 of 100 came within {late:.3f} s"

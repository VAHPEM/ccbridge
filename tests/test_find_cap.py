# -*- coding: utf-8 -*-
"""`ccbridge find`: at most four askers at once on one machine, in the box or not. The places are folders of the test's own, never the real ones."""
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from box_world import real_box, world  # noqa: E402,F401  (world: a fixture)
from find_world import NAME, Model, address, ask, command, place, repo, seats, start  # noqa: E402
from test_box_starts import OK, mark, started  # noqa: E402

from ccbridge import cli, cli_find, find  # noqa: E402

Q = "Where is the brake pulled?"
FIFTH = "Where is the wheel stopped?"          # another question, so that the server can tell who asked
HOLD = 200                                    # seconds that those who hold the places may take, not 20: the machine may be slow
RIGHT = "cart.py:4: def pull_brake(wheel):\n"
FULL = "not found: 4 others are asking the local model right now; next: an Explore subagent on Haiku"


def until(what, seconds=60):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "waited in vain"
        time.sleep(0.02)


def end(ps):
    for p in ps:
        p.kill()
        p.communicate()


def test_find_cap_fifth_is_told_at_once(tmp_path):
    r = repo(tmp_path / "r")
    with Model([place()], hang="answer") as m:
        four = [start(tmp_path, m, r, Q, limit=HOLD) for _ in range(4)]
        try:
            until(lambda: len(m.seen) == 4)
            asked = m.gets
            quickest = 99
            for _ in range(3):                                             # it takes 0.4 s; a machine at work may hold up one of them
                code, out, err, took = ask(tmp_path, m, r, FIFTH)
                assert code == 1 and out.startswith(FULL) and out.count("\n") == 1, (out, err)
                quickest = min(quickest, took)
                if quickest < 3:
                    break
            assert quickest < 3 and m.gets == asked and not any(FIFTH in x for x in m.prompts())   # not even whether the server is awake
            assert [p.poll() for p in four] == [None] * 4
        finally:
            end(four)


def test_find_cap_is_free_after_a_killed_asker(tmp_path):
    r = repo(tmp_path / "r")
    with Model([place()], hang="answer") as m:
        four = [start(tmp_path, m, r, Q, limit=HOLD) for _ in range(4)]
        try:
            until(lambda: len(m.seen) == 4)
            four[2].send_signal(signal.SIGKILL)
            four[2].wait(timeout=10)
            m.hang = ""
            assert ask(tmp_path, m, r, Q, limit=HOLD)[:2] == (0, RIGHT)
            m.hang = "answer"
            four.append(start(tmp_path, m, r, Q, limit=HOLD))    # its place is taken again, by one only
            until(lambda: len(m.seen) == 6)
            assert ask(tmp_path, m, r, FIFTH)[1].startswith(FULL) and not any(FIFTH in x for x in m.prompts())
        finally:
            end(four)


@real_box
def test_find_cap_counts_askers_in_the_box(world):  # noqa: F811
    """Three outside and one in the box: a fifth is refused on both sides. The box sees the same folders of the worktree."""
    at = seats(world.wt)
    with Model([place("a.py", 1, "x = 1")], hang="answer") as m:
        world.set(box="on", support_model_url=m.url, support_model_name=NAME)
        env = dict(os.environ, CCBRIDGE_FIND=address(m, world.wt))

        def outside(q="where is x = 1", limit=HOLD):
            return subprocess.Popen([*command(at, limit), q], cwd=str(world.wt), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
        three = [outside() for _ in range(3)]
        try:
            until(lambda: len(m.seen) == 3)
            said = []

            def fifth():
                until(lambda: len(m.seen) == 4)                            # the one in the box asks now
                said.append(outside(FIFTH, None).communicate(timeout=60)[0])
                (world.wt / "go").touch()
            t = threading.Thread(target=fifth)
            t.start()
            one, two = shlex.join([*command(at, HOLD), "where is x = 1"]), shlex.join([*command(at), FIFTH])
            job = started(world, mark(world) + " > where.txt\n" + one + " > first.txt 2> err.txt & first=$!\n"
                          "for i in $(seq 900); do [ -e go ] && break; sleep 0.1; done\n" + two + " > got.txt 2>> err.txt\nkill -9 $first\n" + OK)
            t.join(60)
            assert job.status() == "done", job.p("stderr.log").read_text()
            assert (world.wt / "where.txt").read_text() == "inside\n"
            assert said and said[0].startswith(FULL), said                  # outside, for the one in the box
            assert (world.wt / "got.txt").read_text().startswith(FULL), (world.wt / "err.txt").read_text()
            assert not any(FIFTH in x for x in m.prompts())
        finally:
            end(three)


def test_find_cap_that_cannot_be_told_asks_nobody(tmp_path, monkeypatch, capsys):
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    monkeypatch.setattr(cli_find, "_age", lambda: 0.0)              # not since the start of the test run
    monkeypatch.setattr(find, "_held", [])
    monkeypatch.setattr(find, "SEATS", (str(tmp_path / "none"),) * 4)
    with Model([place()]) as m:
        monkeypatch.setenv(find.VAR, address(m, r))
        assert cli.main(["find", Q]) == 1 and m.seen == [] and m.gets == 0
    out = capsys.readouterr().out
    assert out.startswith("not found: it cannot be told how many others") and "No such file" in out and "Haiku" in out


def test_find_cap_places_are_four_folders_of_this_machine():
    """The real ones, only looked at: four different folders, and no variable or config key names them."""
    code = "import json, os\nfrom ccbridge import find\nprint(json.dumps([[p, os.stat(p).st_dev, os.stat(p).st_ino] for p in find.SEATS]))"
    out = subprocess.run([sys.executable, "-c", code], cwd=str(Path(find.__file__).parents[1]), capture_output=True, text=True, timeout=60).stdout
    real = json.loads(out)
    assert len({(d, i) for _p, d, i in real}) == 4 and all(os.path.isdir(p) and p.startswith("/usr") for p, _d, _i in real)

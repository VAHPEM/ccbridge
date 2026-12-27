# -*- coding: utf-8 -*-
"""`ccbridge find`: the wall clock. A server that is away, asleep or hangs; many callers at once."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from find_world import ROOT, Model, address, ask, place, repo, start  # noqa: E402

from ccbridge import cli, cli_find, find  # noqa: E402

AGE = cli_find._age


@pytest.fixture(autouse=True)
def _young(monkeypatch):
    """The command counts from the start of its process, which is the test run here."""
    monkeypatch.setattr(cli_find, "_age", lambda: 0.0)

Q = "Where is the brake pulled?"


def test_find_dead_server_is_quick(tmp_path, monkeypatch, capsys):
    """Away: nobody listens. Hangs: it takes the request and says nothing. Deaf: not even accepted. Asleep. Another model."""
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    took, real = [], find.awake
    monkeypatch.setattr(find, "awake", lambda *a: (took.append(time.monotonic()), real(*a)))
    for how in ("away", "hangs", "deaf", "asleep", "other"):
        with Model([place()], hang="all" if how == "hangs" else "", asleep=how == "asleep") as m, socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            if how == "deaf":
                s.listen(0)
            url = "http://127.0.0.1:%d" % s.getsockname()[1] if how in ("away", "deaf") else None
            var = address(m, r, url=url)
            monkeypatch.setenv(find.VAR, var if how != "other" else var.replace("Test-30B", "Test-31B"))
            code = cli.main(["find", Q])
            assert code == 1 and time.monotonic() - took[-1] < 3 and m.seen == [], how
        out = capsys.readouterr().out
        assert out.startswith("not found: the local model server") and out.count("\n") == 1 and "Haiku" in out, how
    assert len(took) == 5


def test_find_hanging_server_ends_in_time(tmp_path, monkeypatch, capsys):
    """`drip`: a byte now and then, so no socket timeout ever fires: the alarm ends it."""
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    monkeypatch.setattr(cli_find, "LIMIT_S", 4.0)
    for hang in ("answer", "drip"):
        with Model([place()], hang=hang, quick="") as m:
            monkeypatch.setenv(find.VAR, address(m, r))
            t = time.monotonic()
            code = cli.main(["find", Q])
            assert code == 1 and time.monotonic() - t < 8 and 1 <= len(m.seen) <= 2, hang
        assert capsys.readouterr().out.startswith("not found: "), hang


def test_find_cut_answer_gives_its_places(tmp_path, monkeypatch, capsys):
    """The answer is cut in its second row by the limit, or by a server that goes away: the first row was right."""
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    monkeypatch.setattr(find, "QUICK_S", 1)
    monkeypatch.setattr(cli_find, "LIMIT_S", 5.0)
    for hang in ("cut", "broken"):
        with Model("1:4:def pull_brake(\n1:6:whe", hang=hang) as m:
            monkeypatch.setenv(find.VAR, address(m, r))
            t = time.monotonic()
            assert cli.main(["find", "--stats", Q]) == 0 and time.monotonic() - t < 7 and len(m.seen) == 1, hang
        got = capsys.readouterr()
        assert got.out == "cart.py:4: def pull_brake(wheel):\n" and "tokens_out=9" in got.err, hang


def test_find_cut_answer_without_a_right_quote_is_not_found(tmp_path, monkeypatch, capsys):
    """A wrong quote, one cut too short, a row cut before its quote: nothing of it is printed, by the limit or by a server that goes away."""
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    monkeypatch.setattr(find, "QUICK_S", 1)
    monkeypatch.setattr(cli_find, "LIMIT_S", 4.0)
    for hang in ("cut", "broken"):
        for said in ("1:4:def push_brake(\n1:4:def pul", "1:4"):
            with Model(said, hang=hang) as m:
                monkeypatch.setenv(find.VAR, address(m, r))
                t = time.monotonic()
                assert cli.main(["find", Q]) == 1 and time.monotonic() - t < 6 and len(m.seen) == 1, (hang, said)
            out = capsys.readouterr().out
            assert out.startswith("not found: ") and out.count("\n") == 1 and "def pu" not in out, (hang, said)


def test_find_long_thinking_is_ended(tmp_path, monkeypatch, capsys):
    """It still thinks shortly before the limit: a second request without thinking gives the places, from the thoughts so far."""
    r = repo(tmp_path / "r")
    monkeypatch.chdir(r)
    monkeypatch.setattr(find, "QUICK_S", 2)
    monkeypatch.setattr(cli_find, "LIMIT_S", 6.0)
    with Model([], hang="drip", quick=[place()]) as m:
        monkeypatch.setenv(find.VAR, address(m, r))
        t = time.monotonic()
        assert cli.main(["find", Q]) == 0 and time.monotonic() - t < 7
        first, second = m.seen
    assert capsys.readouterr().out == "cart.py:4: def pull_brake(wheel):\n"
    assert first["stream"] and "stream" not in second and second["continue_final_message"] and second["messages"][-1]["role"] == "assistant"
    assert "hm, the brake" in second["messages"][1]["content"] and second["messages"][1]["content"].startswith(first["messages"][1]["content"])


def test_find_at_most_two_requests(tmp_path, monkeypatch, capsys):
    """Passages for many requests, and a model that never names a right place."""
    many = "\n".join("def brake_%d(wheel):\n    '''brake the wheel %d'''\n    return %d\n" % (i, i, i) for i in range(400))
    r = repo(tmp_path / "r", many__py=many)
    monkeypatch.chdir(r)
    for said in ([], [place(quote="no such line")], "no JSON"):
        with Model(said) as m:
            monkeypatch.setenv(find.VAR, address(m, r))
            assert cli.main(["find", Q]) == 1 and len(m.seen) == 2, said
        assert capsys.readouterr().out.startswith("not found: ")


def test_find_limit_counts_from_the_start_of_the_process():
    assert cli_find.LIMIT_S < 20
    if os.path.exists("/proc/self/stat"):
        a = AGE()
        time.sleep(0.2)
        assert 0 < a < AGE() < a + 30


def test_find_gates_before_the_command_have_the_limit_too(tmp_path):
    """A `ps` that hangs in `cli.main`'s gates, in a process of its own: it leaves by `os._exit`."""
    code = ("import sys, time\nfrom ccbridge import cli, cli_find, eureka_role\ncli_find.LIMIT_S = 1 + cli_find._age()\n"
            "eureka_role.gate = lambda a: time.sleep(60)\nsys.exit(cli.main(['find', 'x']))")
    t = time.monotonic()
    p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=dict(os.environ, CCBRIDGE_HOME=str(tmp_path)), capture_output=True, text=True, timeout=60)
    assert p.returncode == 1 and p.stdout.startswith("not found: no answer within 20 seconds") and time.monotonic() - t < 20, p.stderr


def test_find_an_error_is_not_asked_again(tmp_path):
    r = repo(tmp_path / "r")
    with Model([place()], status=503) as m:
        code, out, _err, _ = ask(tmp_path, m, r, Q)
        assert code == 1 and "HTTP 503" in out and len(m.seen) == 1


def test_find_eight_at_once_get_their_places(tmp_path):
    r = repo(tmp_path / "r")
    with Model([place()], delay=5) as m:
        t = time.monotonic()
        ps = [start(tmp_path, m, r, Q) for _ in range(8)]
        got = [p.communicate(timeout=60) + (p.returncode,) for p in ps]
        took = time.monotonic() - t
        assert [g[::2] for g in got] == [("cart.py:4: def pull_brake(wheel):\n", 0)] * 8, got
        assert took < 20 and len(m.seen) == 8

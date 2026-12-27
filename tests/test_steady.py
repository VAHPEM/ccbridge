# -*- coding: utf-8 -*-
"""tests/steady.py: it finds a test bound to the clock and one bound to the order of the files, a sound test stays green, a
run in which all is skipped is no success, and no load outlives a run, however that ends."""
import os
import signal
import subprocess
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import steady  # noqa: E402
import tmp_owner  # noqa: E402

TOOL = os.path.join(HERE, "steady.py")
SOUND = "def test_sound():\n    assert 1 + 1 == 2\n"
# work of 0.3 s of this CPU's time, and a limit by the wall clock that holds only while nobody else wants the CPU
CLOCK = """import time
def test_clock():
    t0, c0 = time.monotonic(), time.process_time()
    while time.process_time() - c0 < 0.3:
        pass
    assert time.monotonic() - t0 < 0.45, "too slow"
"""
LEAVES = "import os\ndef test_leaves():\n    os.environ['STEADY_LEFT'] = '1'\n"
FINDS = "import os\ndef test_finds():\n    assert 'STEADY_LEFT' not in os.environ, 'left behind'\n"


def files(tmp_path, **texts):
    out = []
    for name, text in texts.items():
        p = tmp_path / f"test_{name}.py"
        p.write_text(text)
        out.append(str(p))
    return out


@pytest.fixture(autouse=True)
def own_tmp(tmp_path, monkeypatch):
    """The tool's folders go below the test's own: a killed run leaves one."""
    (tmp_path / "t").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "t"))


def tool(*args):
    p = subprocess.run([sys.executable, TOOL, *args], capture_output=True, text=True, timeout=600)
    return p.returncode, p.stdout + p.stderr


def children(pid):
    """The load processes whose starter is `pid`: they carry its number as their argument."""
    out = subprocess.run(["ps", "-axww", "-o", "pid=,stat=,command="], capture_output=True, text=True).stdout
    rows = [ln.split(None, 2) for ln in out.splitlines()]
    return [int(r[0]) for r in rows if len(r) == 3 and "Z" not in r[1] and "getppid" in r[2] and r[2].split()[-1] == str(pid)]


def until(what, limit=120):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.05)
    pytest.fail("it never came")


def test_steady_finds_a_clock_bound_test(tmp_path):
    got = files(tmp_path, clock=CLOCK, sound=SOUND)
    rc, out = tool(*got, "--times", "2", "--mode", "side")
    assert rc == 1 and "test_clock" in out.split("NOT STEADY")[1] and "too slow" in out, out
    assert "test_sound" not in out.split("NOT STEADY")[1], out


def test_steady_finds_an_order_bound_test(tmp_path):
    got = files(tmp_path, a_finds=FINDS, b_leaves=LEAVES)       # green in the order given
    rc, out = tool(*got, "--times", "1", "--mode", "order", "--load", "0")
    assert rc == 1 and "in: order 2" in out and "test_finds" in out.split("NOT STEADY")[1], out
    assert tool(*got, "--times", "2", "--mode", "side", "--load", "0")[0] == 0


def test_steady_sound_test_stays_green(tmp_path):
    rc, out = tool(*files(tmp_path, one=SOUND, two=SOUND), "--times", "2")
    assert rc == 0 and "steady: none red in 4 rounds, 8 test runs, 0 skips" in out, out


@pytest.mark.parametrize("text", ["import pytest\n@pytest.mark.skip(reason='no lab')\ndef test_s():\n    pass\n",
                                  "import pytest\npytest.skip('no lab', allow_module_level=True)\n"], ids=["test", "file"])
def test_steady_all_skipped_is_no_success(tmp_path, text):
    rc, out = tool(*files(tmp_path, s=text), "--times", "1", "--load", "0")
    assert rc == 3 and "every test was skipped" in out and "no lab" in out, out


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM])
@pytest.mark.parametrize("mode", ["order", "side"])
def test_steady_killed_run_leaves_no_load(tmp_path, sig, mode):
    ran = tmp_path / "ran"
    text = f"import os, time\ndef test_long():\n    open({str(ran)!r}, 'w').write(str(os.getpid()))\n    time.sleep(600)\n"
    p = subprocess.Popen([sys.executable, TOOL, *files(tmp_path, long=text), "--times", "1", "--load", "3", "--mode", mode],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    inner = None
    try:
        until(lambda: len(children(p.pid)) == 3 and ran.exists() and ran.read_text())
        inner = int(ran.read_text())
        p.send_signal(sig)
        assert p.wait(120) == (-9 if sig == signal.SIGKILL else 130)
        until(lambda: not children(p.pid))
        if sig == signal.SIGTERM:               # a stop ends the tests too; after `kill -9` nobody is left to do that
            with pytest.raises(ProcessLookupError):
                os.kill(inner, 0)
            inner = None
    finally:
        p.kill()
        p.communicate()
        if inner:
            os.kill(inner, signal.SIGKILL)
    left = os.listdir(tmp_path / "t")
    assert [n[:11] for n in left] == (["ccb-steady-"] if sig == signal.SIGKILL else []), left
    if left and tmp_owner.namespace():          # a killed run's folder goes with the next run; without /proc no owner is known dead
        until(lambda: tool(*files(tmp_path, short=SOUND), "--times", "1", "--load", "0", "--mode", "side")[0] == 0 and not os.listdir(tmp_path / "t"))


def test_steady_stopped_run_says_what_was_red(tmp_path):
    ran = tmp_path / "ran"
    long = f"import time\ndef test_long():\n    open({str(ran)!r}, 'w').close()\n    time.sleep(600)\n"
    out = open(tmp_path / "out", "w+")
    p = subprocess.Popen([sys.executable, TOOL, *files(tmp_path, bad="def test_bad():\n    assert not 'known'\n", long=long),
                          "--times", "1", "--load", "0", "--mode", "side"], stdout=out, stderr=out)
    try:
        until(lambda: ran.exists() and "1 red" in (tmp_path / "out").read_text())
        p.send_signal(signal.SIGTERM)
        assert p.wait(120) == 130
    finally:
        p.kill()
        p.wait()
        out.close()
    assert "test_bad" in (tmp_path / "out").read_text().split("NOT STEADY: 1 red in the finished rounds")[1]


@pytest.mark.skipif(not hasattr(os, "sched_getaffinity"), reason="Linux pins processes")
def test_steady_tests_and_load_share_two_cpus(tmp_path):
    seen = tmp_path / "seen"
    text = f"import os\ndef test_seen():\n    open({str(seen)!r}, 'w').write(repr(sorted(os.sched_getaffinity(0))))\n"
    before = os.sched_getaffinity(0)
    rc, out = tool(*files(tmp_path, seen=text), "--times", "1", "--load", "1", "--mode", "side")
    assert rc == 0 and f"on CPUs {seen.read_text()}" in out, out
    assert len(eval(seen.read_text())) == min(2, len(before)) and os.sched_getaffinity(0) == before


def test_steady_orders_begin_as_given_and_reversed():
    import random
    got = steady.orders(["a", "b", "c"], 5, random.Random(1))
    assert got[:2] == [["a", "b", "c"], ["c", "b", "a"]] and len(got) == 5
    assert steady.orders(["a"], 3, random.Random(1)) == [["a"]] * 3

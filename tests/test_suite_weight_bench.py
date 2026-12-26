# -*- coding: utf-8 -*-
"""The bench of config `suite_weight` (`tests/tools/suite_weight_bench.py`): its table, its two loads, and that a load never outlives it. A
stand-in for systemd-run (`scope_stand_in`) and for the board's control group; few busy processes, for a moment."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import scope_stand_in as si
from ccbridge import config, jobunit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "tools"))
import suite_weight_bench as swb  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
GROUP = "/app.slice/ccbridge-board.service"
# the bench's own process, for a test that kills it: `measure` as it is, a run that takes for ever, two busy processes
CODE = """import sys, time
import scope_stand_in, test_suite_weight_bench as t
t.fake_groups(setattr)
swb = t.swb
swb.LOADS = {swb.JOBS: 2, swb.BOARD: 2}
swb.SETTLE_S = 0
swb.Bench.prepare = lambda self: None
def run(self, weight):
    print("running", flush=True)
    time.sleep(600)
swb.Bench.run = run
def all_(self):
    self.measure({"jobs": swb.JOBS, "board": swb.BOARD}[sys.argv[1]], swb.WAYS[1])
swb.Bench.all = all_
sys.exit(swb.main([]))
"""


def fake_groups(put):
    """Stand-in groups. The board's: a process is in it once its number is in the file that stands for `cgroup.procs`."""
    si.install()
    of = jobunit.cgroup

    def cgroup(pid="self"):
        procs = Path(jobunit.CGROUP + GROUP, "cgroup.procs").read_text().split()
        return GROUP if str(pid) in procs else of(pid).replace("/ccb.slice/", "/ccb.slice/ccb-jobs.slice/")
    put(jobunit, "cgroup", cgroup)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    si.installed(monkeypatch, tmp_path / "standin")
    group = Path(jobunit.CGROUP + GROUP)
    group.mkdir(parents=True)
    (group / "cgroup.procs").write_text("")
    ctl = tmp_path / "systemctl"
    ctl.write_text(f"#!/bin/sh\necho {GROUP}\n")
    ctl.chmod(0o755)
    monkeypatch.setenv("CCBRIDGE_SYSTEMCTL", str(ctl))
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    fake_groups(monkeypatch.setattr)
    monkeypatch.setattr(swb, "SETTLE_S", 0)
    monkeypatch.setattr(swb, "LOADS", {swb.JOBS: 2, swb.BOARD: 3})
    monkeypatch.setattr(swb.Bench, "prepare", lambda self: None)
    return tmp_path


def busy():
    """The pids of this test's loads, leaders and busy processes: by the program and this test's folder."""
    mine, out = os.fsencode(f"SCOPE_STAND_IN={os.environ['SCOPE_STAND_IN']}"), set()
    for d in filter(str.isdigit, os.listdir("/proc")):
        try:
            if swb.LOAD.encode() in Path("/proc", d, "cmdline").read_bytes() and mine in Path("/proc", d, "environ").read_bytes().split(b"\0"):
                out.add(int(d))
        except OSError:
            pass
    return out


def gone(seconds=30):
    end = time.monotonic() + seconds
    while busy() and time.monotonic() < end:
        time.sleep(0.05)
    return not busy()


def test_suite_weight_bench_table_has_three_ways_and_two_loads(bench, monkeypatch, capsys):
    """Three times each; the load is there during a run with load and only then, of the right size and in the right group."""
    seconds = {(0, 0): 100.0, (3, 0): 300.0, (3, 1000): 150.0, (4, 0): 200.0, (4, 1000): 120.0}       # by the load's processes, the weight
    seen = []

    def run(self, weight):
        seen.append((len(busy()), weight))
        return {"seconds": seconds[seen[-1]], "ok": True, "red": 0, "ran": True, "no_scope": ""}
    monkeypatch.setattr(swb.Bench, "run", run)
    assert swb.main([]) == 0 and gone(0)
    assert seen == [(0, 0), (3, 0), (3, 1000), (4, 0), (4, 1000)] * 3
    out = capsys.readouterr().out
    assert out.count("load average") == 15
    jobs, board = out[out.index("\n2 busy processes in the jobs' slice"):].split("\n3 busy processes in the board's group")
    for part, today, weight, won in ((jobs, "3.00", "1.50", "75 %"), (board, "2.00", "1.20", "80 %")):
        rows = {w: next(x for x in part.splitlines() if x.startswith(f"  {w} ")) for w in swb.WAYS}
        assert [f"{x} x" in rows[w] for x, w in zip(("1.00", today, weight), swb.WAYS)] == [True] * 3, part
        assert all(r.count("(load ") == 3 for r in rows.values()) and won in part
    units = [c["args"] for c in si.calls(bench / "standin")]
    assert len(units) == 6 and all("--slice=ccb-jobs.slice" in a for a in units)
    assert not (config.home() / "scratch" / "suite-weight-bench").exists()


def test_suite_weight_bench_table_has_three_ways_and_two_loads_of_the_right_size():
    """The numbers the fixture makes small, and files that are there."""
    p = subprocess.run([sys.executable, "-c", "import json, suite_weight_bench as b; print(json.dumps([b.LOADS, b.FILES, b.WAYS]))"], text=True,
                       stdout=subprocess.PIPE, env=dict(os.environ, PYTHONPATH=str(ROOT / "tests" / "tools")), check=True)
    loads, files, ways = json.loads(p.stdout)
    assert loads == {"jobs' slice": 64, "board's group": 32} and len(ways) == 3
    assert 10 <= len(set(files)) <= 20 and all((ROOT / f).is_file() for f in files)


def test_suite_weight_bench_run_starts_in_the_boards_group(bench, monkeypatch):
    """A run with the real `one`, on a small tree: as today without a scope, and with the weight in one of `ccb.slice`."""
    wt = bench / "top" / "wt"
    (wt / "tests").mkdir(parents=True)
    (wt / "tests" / "run_parallel.py").write_text("print('3 passed')\n")
    for a in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", *a], cwd=wt, check=True)
    b = swb.Bench(bench / "top", 300, 1, 60)
    procs = Path(jobunit.CGROUP + GROUP, "cgroup.procs")
    got = b.run(0)
    assert got["ok"] and got["ran"] and not got["no_scope"] and procs.read_text().strip() and not si.calls(bench / "standin")
    procs.write_text("")
    with pytest.raises(swb.BenchError, match="suite_weight 300 not used"):      # `one` reads the real groups: this scope is none there
        b.run(300)
    call, = si.calls(bench / "standin")
    assert {"--slice=ccb.slice", "--property=CPUWeight=300"} <= set(call["args"]) and procs.read_text().strip()


def test_suite_weight_bench_run_ends_without_a_crash(bench):
    """`one` ends by itself while its thread still waits for the end of its input."""
    wt = bench / "top" / "wt"
    (wt / "tests").mkdir(parents=True)
    (wt / "tests" / "run_parallel.py").write_text("print('3 passed')\n")
    (bench / "home" / "config.json").write_text('{"box": "off", "suite_weight": 0}')
    p = subprocess.Popen([sys.executable, swb.__file__, "one", str(bench / "top"), "0", "60"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    try:
        assert json.loads(p.stdout.readline())["ran"]
        assert p.wait(30) == 0 and p.stderr.read() == b""
    finally:
        p.kill()
        p.wait()
        for f in (p.stdin, p.stdout, p.stderr):
            f.close()


def test_suite_weight_bench_run_that_crashes_after_its_line_is_refused(bench, monkeypatch):
    (bench / "top" / "wt").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(bench / "top" / "wt")], check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-q", "--allow-empty", "-m", "x"], cwd=bench / "top" / "wt",
                   check=True)
    fake = bench / "one.py"
    fake.write_text("import os, signal, sys\nprint('{\"ran\": true, \"no_scope\": \"\"}', flush=True)\nsys.stdin.read()\nos.kill(os.getpid(), signal.SIGKILL)\n")
    monkeypatch.setattr(swb, "__file__", str(fake))
    with pytest.raises(swb.BenchError, match="ended by signal 9"):
        swb.Bench(bench / "top", 300, 1, 60).run(0)


@pytest.mark.parametrize("load", ["jobs", "board"])
@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_suite_weight_bench_load_ends_after_a_kill(bench, sig, load):
    p = subprocess.Popen([sys.executable, "-c", CODE, load], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
                         env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "tests")])))
    try:
        assert p.stdout.readline() == b"running\n"
        assert len(busy()) == 3                     # the leader and two
        p.send_signal(sig)
        assert p.wait(30) != 0 and gone()
    finally:
        p.kill()
        p.wait()
        p.stdout.close()


def test_suite_weight_bench_load_ends_after_a_kill_of_its_leader(bench):
    load = swb.Load(swb.BOARD, 2, GROUP)
    with load:
        assert len(busy()) == 3
        load.p.kill()
        assert gone()


@pytest.mark.parametrize("load", [swb.JOBS, swb.BOARD])
@pytest.mark.parametrize("error", [swb.BenchError("no word"), OSError("disk full"), KeyboardInterrupt()])
def test_suite_weight_bench_load_ends_after_an_error(bench, monkeypatch, load, error):
    def run(self, weight):
        assert len(busy()) >= 3
        raise error
    monkeypatch.setattr(swb.Bench, "run", run)
    monkeypatch.setattr(swb.Bench, "all", lambda self: self.measure(load, swb.WAYS[1]))
    if isinstance(error, swb.BenchError):
        assert swb.main([]) == 1
    else:
        with pytest.raises(type(error)):
            swb.main([])
    assert gone(0) and not (config.home() / "scratch" / "suite-weight-bench").exists()


def test_suite_weight_bench_load_ends_after_an_error_of_its_own(bench, monkeypatch):
    """A load in the wrong group is no load: said, and ended."""
    monkeypatch.setattr(jobunit, "cgroup", lambda pid="self": "/ccb.slice/elsewhere.scope")
    for where in (swb.JOBS, swb.BOARD):
        with pytest.raises(swb.BenchError, match="is in /ccb.slice/elsewhere.scope"):
            swb.Load(where, 2, GROUP).__enter__()
        assert gone(0)

# -*- coding: utf-8 -*-
"""`ccbridge test`: the container never outlives its run, and a leftover goes only when its owner is gone. A fake docker; the
container that ends by itself after a SIGKILL of ccbridge is in test_testenv_live.py."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from testenv_world import ENV, World, end, wait_for, write  # noqa: E402

from ccbridge import cli, orchestrator, proctree, testenv  # noqa: E402
from ccbridge.macos import windows  # noqa: E402

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="`ccbridge test` runs on Linux only")


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = World(tmp_path)
    for k, v in world.env().items():
        monkeypatch.setenv(k, v)
    return world


def test_env_gone_after_the_timeout(w):
    write(w.repo / "tests/container/env.json", json.dumps(dict(ENV, timeout=1)))
    w.commit()
    w.flag("hang")
    p = w.run()
    assert p.returncode == 124 and p.out.splitlines()[-1].startswith("ccbridge test: stopped after 1 s"), p.out
    assert w.containers() == [] and w.snapshots() == []


def test_env_gone_with_the_volumes_of_the_image(w):
    """No volume is made: a tmpfs lies on each VOLUME. And `rm` would take one along: a volume has no label of ours."""
    write(w.repo / "tests/container/env.json", json.dumps(dict(ENV, timeout=1)))
    w.commit()
    w.flag("hang")
    w.flag("volumes", '{"/var/lib/db/": {}, "/data": {}, "/tmp": {}}')
    p = w.run()
    (got,) = w.calls("run")
    over = [got[i + 1].split(":") for i, x in enumerate(got) if x == "--tmpfs"]
    assert p.returncode == 124 and [v for v, _ in over] == ["/ccb", "/tmp", "/data", "/var/lib/db"], p.out
    assert all("size=2g" in o and "nosuid" in o for _, o in over)
    assert w.containers() == [] and w.calls("rm") and all(c[:3] == ["rm", "-f", "-v"] for c in w.calls("rm"))


@pytest.mark.parametrize("said", ['{"/data:rw": {}}', '{"/ccb/src": {}}', '{"/": {}}', "", "[1]"])
def test_env_gone_no_run_with_a_volume_that_cannot_be_covered(w, said):
    w.flag("volumes", said)
    p = w.run()
    assert p.returncode == 125 and p.out.splitlines()[-1].startswith("ccbridge test: ") and "Traceback" not in p.out, p.out
    assert w.calls("run") == [] and w.snapshots() == []


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_env_gone_after_a_signal(w, sig):
    w.flag("hang")
    p = w.start()
    try:
        wait_for(w.containers)
        p.send_signal(sig)
        assert p.wait(timeout=30) == 128 + sig
    finally:
        end(p)
    assert w.containers() == [] and w.snapshots() == []


def test_env_gone_also_when_docker_was_still_creating_it(w):
    w.flag("hang")
    w.flag("late")
    p = w.start()
    try:
        wait_for((w.fake / "creating").exists)
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=30) == 143
    finally:
        end(p)
    assert w.containers() == [] and w.snapshots() == []


def test_env_gone_a_signal_during_the_build(w):
    w.flag("build-hangs")
    p = w.start()
    try:
        wait_for((w.fake / "building").exists)
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=30) == 143
    finally:
        end(p)
    assert w.calls("run") == [] and w.snapshots() == []


def test_env_gone_when_the_docker_client_is_killed(w):
    w.flag("hang")
    p = w.start()
    try:
        wait_for(w.containers)
        kids = Path(f"/proc/{p.pid}/task/{p.pid}/children").read_text().split()
        assert len(kids) == 1
        os.kill(int(kids[0]), signal.SIGKILL)
        assert p.wait(timeout=30) == 125
    finally:
        end(p)
    assert w.containers() == []


def test_env_gone_a_third_start_removes_neither_of_two_live_runs_but_a_killed_ones(w):
    """SIGKILL of ccbridge: nothing can clean up then, the next start does."""
    w.flag("hang")
    ps = [w.start(), w.start()]
    try:
        wait_for(lambda: len(w.containers()) == 2)
        two = w.containers()
        assert testenv.sweep() == [] and w.containers() == two and len(w.snapshots()) == 2
        os.kill(ps[0].pid, signal.SIGKILL)
        ps[0].wait()
        third = w.start()
        ps.append(third)
        wait_for(lambda: len(set(w.containers()) - set(two)) == 1)
        left = set(w.containers()) & set(two)
        assert len(left) == 1 and str(ps[1].pid) in left.pop(), "the dead run's went, the live one's stayed"
        assert len(w.snapshots()) == 2
    finally:
        for p in ps:
            end(p)


def container(w, name, **labels):
    (w.fake / "containers" / name).write_text(json.dumps({k.replace("_", "."): v for k, v in labels.items()}))


def dead_owner():
    p = subprocess.Popen(["true"])
    p.wait()
    return f"{p.pid}:1"


def test_env_gone_cleanup_touches_nothing_else(w, monkeypatch, capsys):
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", lambda: None)
    monkeypatch.setattr(windows, "cleanup", lambda dry_run=False: {})
    monkeypatch.setattr(windows, "report_lines", lambda rep, dry: [])
    testenv.state_dir()
    me = f"{os.getpid()}:{testenv.started(os.getpid())}"
    here = proctree.pid_space()                     # "" but in a suite with a private /tmp
    container(w, "dead", ccbridge_test="1", ccbridge_test_owner=dead_owner() + here, ccbridge_test_repo="product")
    container(w, "reused", ccbridge_test="1", ccbridge_test_owner=f"{os.getpid()}:1" + here)      # the pid, another process
    container(w, "live", ccbridge_test="1", ccbridge_test_owner=me + here)
    container(w, "nobody", ccbridge_test="1")                                                # no owner: not ours to judge
    container(w, "byhand", ccbridge_test_image="product")
    container(w, "database", other="1")
    (w.home / "testenv" / f"run-{dead_owner().replace(':', '-')}-abc").mkdir()
    (w.home / "testenv" / f"run-{me.replace(':', '-')}-abc").mkdir()
    (w.home / "testenv" / "run-notes").mkdir()
    everything = w.containers()
    assert cli.cmd_cleanup(cli.build_parser().parse_args(["cleanup", "--dry-run"])) == 0
    assert capsys.readouterr().out.count("would remove") == 3 and w.containers() == everything and len(w.snapshots()) == 3
    assert cli.cmd_cleanup(cli.build_parser().parse_args(["cleanup"])) == 0
    assert w.containers() == ["byhand", "database", "live", "nobody"] and len(w.snapshots()) == 2
    assert {tuple(c[:2]) for c in w.calls("rm")} == {("rm", "-f")} and w.calls("image") == []
    assert all("-v" in c for c in w.calls("rm"))


@pytest.mark.parametrize("here, goes", [("", "own"), ("@7", "seven")])
def test_env_gone_judges_no_owner_of_another_pid_namespace(w, monkeypatch, here, goes):
    """A suite with a private /tmp (tests/suite_tmp.py) sees no pid of the machine: every other run's owner would look gone, and
    its own ones to the machine."""
    for name, space in (("own", ""), ("seven", "@7"), ("eight", "@8")):
        container(w, name, ccbridge_test="1", ccbridge_test_owner=dead_owner() + space)
    monkeypatch.setattr(proctree, "pid_space", lambda: here)
    assert len(testenv.sweep()) == 1 and w.containers() == sorted({"own", "seven", "eight"} - {goes})


@pytest.mark.skipif(not shutil.which("bwrap"), reason="no bwrap")
def test_env_gone_the_pid_namespace_has_a_name_of_its_own_in_bwrap():
    r = subprocess.run(["bwrap", "--dev-bind", "/", "/", "--unshare-pid", "--proc", "/proc", "--die-with-parent", sys.executable, "-c",
                        "from ccbridge import proctree; print(proctree.pid_space())"], cwd=str(Path(__file__).parent.parent),
                       capture_output=True, text=True, timeout=60)
    if r.returncode and "bwrap: " in r.stderr:
        pytest.skip("bwrap cannot run here: " + r.stderr.strip()[:200])
    got = r.stdout.strip()
    assert re.fullmatch("@[0-9]+", got) and got != proctree.pid_space(), r.stdout + r.stderr


def test_env_gone_cleanup_asks_no_docker_where_the_feature_never_ran(w):
    assert testenv.cleanup() == [] and w.calls() == []
    testenv.state_dir()
    w.flag("down")
    assert len(testenv.cleanup()) == 1


def test_env_gone_a_process_that_cannot_be_told_is_not_gone(monkeypatch):
    assert not testenv.gone("") and not testenv.gone("x:y") and not testenv.gone("0:1")
    assert testenv.gone(dead_owner()) and testenv.gone(f"{os.getpid()}:1")
    zombie = subprocess.Popen(["true"])
    os.waitid(os.P_PID, zombie.pid, os.WEXITED | os.WNOWAIT)
    assert testenv.started(zombie.pid) == ""
    zombie.wait()
    monkeypatch.setattr(testenv, "started", lambda pid: None)       # /proc hides it, and it may not be signalled
    assert not testenv.gone("5:5")


def test_testenv_gone_a_second_signal_before_the_removal_does_not_skip_it(monkeypatch):
    """A job's unit is killed: the run gets a SIGTERM because its client is gone and one because the job is, at the same moment."""
    removed, sent, ignore = [], [], testenv._ignore

    class Client:
        stdin = open(os.devnull, "wb")

        def __init__(self, *_a, **_k):
            pass

        def wait(self, timeout=None):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)

    def at_the_worst_moment():
        if not sent:
            sent.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
        ignore()
    monkeypatch.setattr(testenv.subprocess, "Popen", Client)
    monkeypatch.setattr(testenv, "_ignore", at_the_worst_moment)
    monkeypatch.setattr(testenv, "_remove", lambda name, client: removed.append(name) or True)
    old = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        assert testenv.stoppable(testenv._container, [], "box", 9) == 128 + signal.SIGTERM
    finally:
        signal.signal(signal.SIGTERM, old)
    assert removed == ["box"] and sent

# -*- coding: utf-8 -*-
"""The login's copy of one runner while others start, sweep and stop (`box_login.Login`): only its folder and its lock, no box.
The last test runs two real runners of one job. The login is an invented one, `memory()` a folder of the test's own."""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import types

import pytest

from box_world import real_box, world  # noqa: F401  (world: a fixture)
from ccbridge import box, box_job, box_login, jobs, labside

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGIN = json.dumps({"claudeAiOauth": {"accessToken": "made-up", "refreshToken": "made-up-too", "expiresAt": 9e15}})
OWN = "import os, sys, time; from ccbridge import box_login; box_login.memory = lambda: sys.argv[1]; box_login.claude_dir = lambda: sys.argv[2]\n"


@pytest.fixture
def top(tmp_path, monkeypatch):
    memory, conf = tmp_path / "memory", tmp_path / "conf"
    memory.mkdir(mode=0o700)
    conf.mkdir()
    (conf / box_login.NAME).write_text(LOGIN)
    monkeypatch.setattr(box_login, "memory", lambda: str(memory))
    monkeypatch.setattr(box_login, "claude_dir", lambda: str(conf))
    monkeypatch.setattr(box_login, "HELD_S", 0.3, raising=False)
    return memory


def before_locks(monkeypatch, *steps):
    """Run one step before each of the next `flock` calls: what another process may do between a runner's open and its lock."""
    steps = list(steps)

    def flock(fh, how):
        if steps:
            steps.pop(0)()
        return fcntl.flock(fh, how)
    monkeypatch.setattr(box_login, "fcntl", types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB))
    return steps


def stands(top, job="j1"):
    """The copy is there, and a sweep of another runner sees that its runner lives."""
    box_login.Login("other")._sweep()
    return (top / job / box_login.NAME).is_file() and (top / f"{job}.lock").is_file()


def test_box_login_race_a_sweep_between_open_and_lock(top, monkeypatch):
    left = before_locks(monkeypatch, box_login.Login("other")._sweep)
    login = box_login.Login("j1").start()
    assert not left and stands(top)
    login.stop()
    assert os.listdir(top) == []


def test_box_login_race_a_sweeper_with_an_old_file(top, monkeypatch):
    """A sweep has opened a dead runner's lock file; before it locks that, the job's new runner sweeps it away and starts."""
    (top / "j1.lock").touch()
    new = box_login.Login("j1")
    left = before_locks(monkeypatch, new.start)
    box_login.Login("other")._sweep()
    assert not left and stands(top)
    new.stop()


def test_box_login_race_real_processes(top):
    """Many runners start at once; each one's copy and lock are there while it lives, and nothing is left after them."""
    code = OWN + """if 1:
        print("up", flush=True)
        sys.stdin.readline()
        for i in range(60):
            login = box_login.Login(f"{sys.argv[3]}-{i}").start()
            box_login.Login("other")._sweep()
            if not (os.path.isfile(os.path.join(login.folder, box_login.NAME)) and os.path.isfile(login.folder + ".lock")):
                sys.exit("its copy or its lock is gone")
            login.stop()"""
    ps = [subprocess.Popen([sys.executable, "-c", code, str(top), box_login.claude_dir(), str(n)], cwd=ROOT, stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(6)]
    for p in ps:
        p.stdout.readline()
    for p in ps:
        p.stdin.write("\n")
        p.stdin.flush()
    said = [p.communicate(timeout=60)[1] for p in ps]
    assert ([p.returncode for p in ps], said) == ([0] * 6, [""] * 6)
    assert os.listdir(top) == []


def test_box_login_race_a_killed_runners_copy_goes(top):
    code = OWN + "box_login.Login('dead').start(); print('up', flush=True); time.sleep(60)"
    with subprocess.Popen([sys.executable, "-c", code, str(top), box_login.claude_dir()], cwd=ROOT, stdout=subprocess.PIPE, text=True) as p:
        try:
            assert p.stdout.readline() == "up\n" and stands(top, "dead")
        finally:
            p.send_signal(signal.SIGKILL)
    (top / "renew.lock").write_text("1.0")
    login = box_login.Login("j1").start()
    assert sorted(os.listdir(top)) == ["j1", "j1.lock", "renew.lock"]
    login.stop()


def test_box_login_race_a_second_runner_of_the_job(top):
    """It fails with a plain message, and neither that nor its `stop` touches the first one's copy."""
    first, second = box_login.Login("j1").start(), box_login.Login("j1")
    with pytest.raises(OSError, match="another runner of this job lives"):
        second.start()
    second.stop()
    assert stands(top)
    first.stop()
    third = box_login.Login("j1").start()
    first.stop()                                # long over: the folder is the third one's now
    assert stands(top)
    third.stop()


def test_box_login_race_a_second_runner_leaves_the_lab(top, monkeypatch):
    """The refused runner has not touched the first one's lab side: its folder has the job's name too."""
    started = []
    monkeypatch.setattr(labside, "Lab", lambda *a: types.SimpleNamespace(start=started.append, stop=lambda: None))
    monkeypatch.setattr(labside, "with_relay", lambda cmd, *a: cmd)
    monkeypatch.setattr(box, "worker", lambda *a: pytest.fail("a second worker"))
    first = box_login.Login("j1").start()
    with pytest.raises(box.BoxError, match="another runner of this job lives"):
        box_job.start(types.SimpleNamespace(id="j1", meta={"allow_labhand": True}), [], {"cfg": {}}, env={})
    assert started == [] and stands(top)
    first.stop()


def test_box_login_race_a_lock_that_never_stays_is_an_error(top, monkeypatch):
    """Bounded: a file that is taken away before every lock ends in a message, not in a loop."""
    p = top / "j1.lock"
    before_locks(monkeypatch, *[lambda: p.exists() and p.unlink()] * 100000)
    with pytest.raises(OSError, match="does not stay"):
        box_login.Login("j1").start()
    assert not (top / "j1").exists()


@pytest.mark.parametrize("setting", [pytest.param("on", marks=real_box), "off"])
def test_a_second_runner_never_ends_the_first_ones_worker(world, setting):  # noqa: F811
    """Two real runners on one job's folder: the second says why and ends; the first one's worker, meta and result stay its own."""
    world.set(box=setting)
    world.file(world.user / ".claude" / box_login.NAME, LOGIN)
    memory = world.tmp / "memory"
    memory.mkdir(mode=0o700)
    prog = world.file(world.user / "venvs" / "claude", """#!/bin/sh
echo x >> started.txt
n=0; while [ ! -e go ] && [ $n -lt 200 ]; do sleep 0.1; n=$((n+1)); done
echo x >> finished.txt
echo '{"type": "result", "subtype": "success", "is_error": false, "session_id": "s", "result": "ok"}'
""")
    prog.chmod(0o755)
    job = jobs.Job(world.H / "jobs" / "20260101-000000-x")
    world.file(job.p("brief.md"), "hello")
    world.file(job.p("meta.json"), json.dumps({"id": job.id, "kind": "claude", "status": "starting", "cwd": str(world.wt), "session_id": "s",
                                               "repo": str(world.repo), "claude": str(prog), "title": "x"}))
    code = ("import sys; from ccbridge import box_login, runner; box_login.memory = lambda: sys.argv[1]; box_login.HELD_S = 0.3; "
            "sys.exit(runner.main(sys.argv[2]))")

    def runner():
        return subprocess.Popen([sys.executable, "-c", code, str(memory), str(job.dir)], cwd=ROOT, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    ps = [runner()]
    try:
        end = time.monotonic() + 30
        while not ((world.wt / "started.txt").exists() and job.child_pid) and ps[0].poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        before = job.meta
        assert before["runner_pid"] == ps[0].pid and before["status"] == "running"
        ps.append(runner())
        said = ps[1].communicate(timeout=60)[0]
        assert (ps[0].poll(), job.result) == (None, None), "the second runner ended the first one's job"
        assert (ps[1].returncode, said) == (1, f"not started: another runner of the job {job.id} lives\n")
        assert [job.meta[k] for k in ("status", "runner_pid", "started_ts")] == [before[k] for k in ("status", "runner_pid", "started_ts")]
        (world.wt / "go").touch()
        said = ps[0].communicate(timeout=60)[0]
        assert (ps[0].returncode, job.meta["status"]) == (0, "done"), said
        assert [(world.wt / n).read_text() for n in ("started.txt", "finished.txt")] == ["x\n", "x\n"]
        assert os.listdir(memory) == []
    finally:
        for p in ps:
            if p.poll() is None:
                p.terminate()
                p.communicate(timeout=30)

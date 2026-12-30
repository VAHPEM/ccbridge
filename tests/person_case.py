# -*- coding: utf-8 -*-
"""Two people for the tests of `test_store_person_*`: Ve in the test's home and Bo in one of their own, both at the one door of Ve's store.

A second account cannot exist in the suite, so `store_door._peer`, the one function that asks the kernel who calls, answers here by the home of the
process that connects: Bo's processes are Bo. Everything else is real: `Two.child` starts a process of its own for either of them, with stand-ins only
for what a restart of the machine is (`person_child`). In no home of these is a job of anybody who really works here."""
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import door_case
import store_both
import store_cluster
from timing_gate import sitecustomize

from ccbridge import jobbrake, jobs, orch_ident, store_door, tasks

BO = 4_000_000_000                      # no account of this machine has it
HERE = Path(__file__).resolve().parent
DEAD = 4194000                          # a pid nothing runs as
# a stand-in for a job's runner between two children: it ends at a signal, and at the request that a brake without the store leaves in its folder
RUNS = f"""import os, signal, sys, time
signal.signal(signal.SIGINT, signal.SIG_DFL)
print(1, flush=True)
end = time.monotonic() + 300
while time.monotonic() < end and not os.path.exists(os.path.join(sys.argv[2], {jobbrake.ASKED!r})):
    time.sleep(0.05)"""
PASSED = ("PATH", "LANG", "LC_ALL", "TMPDIR")          # all that a child gets of this process's environment


def _home_of(pid):
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            env = fh.read().split(b"\0")
    except OSError:
        return None
    return next((os.fsdecode(e[14:]) for e in env if e.startswith(b"CCBRIDGE_HOME=")), None)


class Two:
    def __init__(self, home, tmp, db):
        self.home, self.tmp, self.db = Path(home), Path(tmp), db
        self.bo_home, self.processes = self.tmp / "bo", []
        (self.bo_home / "run").mkdir(parents=True, mode=0o700)
        os.chmod(self.bo_home, 0o700)
        (self.bo_home / "config.json").write_text(json.dumps({"store": "on", "door": "on"}))
        os.symlink(self.home / "run" / "door.sock", self.bo_home / "run" / "door.sock")

    def path(self, who):
        return self.bo_home if who == "bo" else self.home

    def env(self, who):
        env = {k: os.environ[k] for k in PASSED if k in os.environ}
        env.update(CCBRIDGE_HOME=str(self.path(who)), HOME=str(self.tmp / f"home-{who}"), PYTHONPATH=os.pathsep.join([str(HERE.parent), str(HERE)]))
        os.makedirs(env["HOME"], exist_ok=True)
        env[sitecustomize.STORE_ENV] = store_cluster.client()
        return env

    def child(self, who, what, wait=True, **args):
        """`person_child.WHAT(args)` in a process of `who`'s. -> {"said", "opened"}, or the process (`wait` False; then `answer`)"""
        p = subprocess.Popen([sys.executable, str(HERE / "person_child.py"), what, json.dumps(args)], env=self.env(who), stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
        return self.answer(p) if wait else p

    @staticmethod
    def answer(p, timeout=60):
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise
        assert p.returncode == 0, err[-3000:]
        return json.loads(out.splitlines()[-1])

    @contextlib.contextmanager
    def as_bo(self):
        """This process's own calls are Bo's."""
        with door_case.calls_as(BO):
            orch_ident.forget()
            try:
                yield
            finally:
                orch_ident.forget()

    def job(self, title, boot, ago=600.0, repo=None, **meta):
        """A task of whoever calls, with a job that ran when the machine restarted."""
        repo = Path(repo or self.tmp / title)
        repo.mkdir(exist_ok=True)
        t = tasks.new_task(title, repo=str(repo), workdir=str(repo))
        t.update(status="started")
        j = jobs.new_job("work", "beacon", cwd=str(repo), task=t.id, **meta)
        j.update(status="running", started_ts=boot - ago, runner_pid=DEAD)
        t.add_job(j)
        return t, j

    def running(self, who, title, **meta):
        """A bare job of whoever calls, in the home of `who`, that runs: its runner is a real process of this test, which ends at a signal. -> (job, process)"""
        (self.tmp / title).mkdir(exist_ok=True)
        j = jobs.new_job(title, "shell", cwd=str(self.tmp / title), **meta)
        if who == "bo":
            (self.bo_home / "jobs").mkdir(exist_ok=True)
            j = jobs.Job(shutil.move(j.dir, self.bo_home / "jobs" / j.id))
        p = subprocess.Popen([sys.executable, "-c", RUNS,
                              "_runner", str(j.dir)], stdout=subprocess.PIPE, start_new_session=True)
        self.processes.append(p)
        p.stdout.readline()
        (j.dir / "runner.pid").write_text(f"{p.pid}\n")
        (j.dir / "runner.lock").write_text(f"{p.pid}\t{jobs.proc_start(p.pid)}\n")
        j.update(status="running", started_ts=time.time(), runner_pid=p.pid)
        return j, p

    def end(self):
        for p in self.processes:
            p.kill()
            p.wait()
            p.stdout.close()

    def state(self, j):
        return self.db.admin("SELECT state FROM jobs WHERE id = %s", (j.id,))[0][0]


@contextlib.contextmanager
def two(home, tmp, monkeypatch):
    """The door of `home`, open for Ve and Bo."""
    import pwd
    db = store_both.turn_on(str(home))
    try:
        t = Two(home, tmp, db)
        door_case.second(db)
        real_name, real_peer = pwd.getpwuid, store_door._peer
        monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("P", (), {"pw_name": "bo"}) if uid == BO else real_name(uid))

        def peer(sock):
            pid, uid = real_peer(sock)
            return pid, BO if pid != os.getpid() and _home_of(pid) == str(t.bo_home) else uid
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(store_door, "_peer", peer))
            if not door_case.wanted():
                stack.enter_context(door_case.opened(home))
            try:
                yield t
            finally:
                t.end()
    finally:
        db.drop()


def until(what, seconds=20.0):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "waited in vain"
        time.sleep(0.02)

# -*- coding: utf-8 -*-
"""For the tests of `ccbridge test` inside a job (test_broker_*.py): the scratch product and fake `docker` of testenv_world.py, a broker
whose job is the test itself, and jobs of the real runner with a shell script in Claude Code's place."""
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from ccbridge import jobs, testenv, testenv_broker, testenv_setup, testenv_wire
from testenv_world import ROOT, World, end, wait_for, write

only_linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="`ccbridge test` runs on Linux only")
CLIENT = f"{ROOT}/bin/ccbridge test"
DONE = "\necho '{\"type\": \"result\", \"subtype\": \"success\", \"is_error\": false, \"session_id\": \"s\", \"result\": \"ok\"}'\n"
CREATED = "20260101-000000-x"


class Jobs(World):
    """`broker()` serves this process and its children; `client()` is a child of it."""

    def __init__(self, tmp, monkeypatch, **kw):
        super().__init__(tmp, **kw)
        for k, v in self.env().items():
            monkeypatch.setenv(k, v)
        self.monkeypatch, self.open = monkeypatch, []

    def broker(self, tree=None, root=None, setup=True, **limits):
        for k, v in limits.items():
            self.monkeypatch.setitem(testenv_broker.LIMITS, k, v)
        tree = str(tree or self.repo)
        main = testenv_setup.Setup(str(self.repo), testenv_setup.main_commit(str(self.repo)), "on main") if setup else None
        sock = testenv_broker.new_sock()
        b = testenv_broker.Broker().start(tree, str(self.repo), main, sock, root or os.getpid(),
                                          problem=None if setup else ("no setup there", 2))
        self.open.append(b)
        return b

    def client(self, b, *args, cwd=None, before=(), **kw):
        env = dict(os.environ, **{testenv_wire.VAR: b if isinstance(b, str) else b.sock})
        kw = dict({"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}, **kw)
        return subprocess.Popen([sys.executable, "-m", "ccbridge", "test", *before, "--", *args], env=env, cwd=str(cwd or self.repo),
                                stdin=subprocess.DEVNULL, **kw)

    def asked(self, b, *args, **kw):
        """-> (exit code, output) of one client."""
        p = self.client(b, *args, **kw)
        try:
            out = p.communicate(timeout=100)[0]
        finally:
            end(p)
        return p.returncode, out.decode("utf-8", "replace")

    def sockets(self):
        return sorted(p.name for p in self.home.glob("testsock-*"))

    def nothing_left(self):
        return self.containers() == [] and self.snapshots() == [] and self.sockets() == []

    # --- jobs of the real runner
    def job(self, script, **meta):
        """A job that is not started: its stand-in for Claude Code is a shell script."""
        user = self.tmp / "u"                   # a home of its own; the box shows what is in `venvs` of it
        for k, v in (("HOME", user), ("CLAUDE_CONFIG_DIR", user / ".claude")):
            self.monkeypatch.setenv(k, str(v))
        write(user / "venvs" / "claude", "#!/bin/sh\n" + script + DONE, 0o755)
        d = self.home / "jobs" / CREATED
        d.mkdir(parents=True)
        (d / "brief.md").write_text("hello")
        (d / "meta.json").write_text(json.dumps(dict({
            "id": d.name, "kind": "claude", "status": "starting", "cwd": str(self.repo), "repo": str(self.repo),
            "claude": str(user / "venvs" / "claude"), "session_id": "s", "title": "x"}, **meta)))
        return jobs.Job(d)

    def runner(self, job):
        p = subprocess.Popen([sys.executable, "-m", "ccbridge", "_runner", str(job.dir)], cwd=str(job.dir), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=open(str(job.p("runner.log")), "ab"), start_new_session=True)
        self.open.append(p)
        return p

    def ran(self, script, **meta):
        """The job after its end; `out.txt` in its folder is the script's `$OUT`."""
        job = self.job(f"OUT={self.home}/jobs/{CREATED}/out.txt\n" + script, **meta)
        p = self.runner(job)
        assert p.wait(100) == 0
        assert job.status() == "done", (job.result, job.p("stderr.log").read_text(), job.p("runner.log").read_text())
        job.out = job.p("out.txt").read_text() if job.p("out.txt").exists() else ""
        return job

    def task(self, tid, **data):
        write(self.home / "tasks" / tid / "task.json", json.dumps(dict({"id": tid, "title": tid, "repo": str(self.repo), "jobs": []},
                                                                       **data)))

    def close(self):
        for x in self.open:
            if isinstance(x, subprocess.Popen):
                if x.poll() is None:
                    os.killpg(x.pid, signal.SIGKILL)
                x.wait()
                if x.stderr:
                    x.stderr.close()
            else:
                x.stop()


@pytest.fixture
def w(tmp_path, monkeypatch):
    world = Jobs(tmp_path, monkeypatch)
    yield world
    world.close()


__all__ = ["CLIENT", "Jobs", "Path", "ROOT", "end", "only_linux", "w", "wait_for", "write"]

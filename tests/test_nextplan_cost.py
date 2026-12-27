# -*- coding: utf-8 -*-
"""What the Stop hook's look costs (`termnext._look`): one process list for all panes and jobs, every record read once. Fake hosts
only, no real pane; `orch_owner.pane_hosts` and `orch_board.usage_waits` are the real ones here."""
import collections
import json
import os
import signal
import subprocess
import sys
import time

import pytest
from store_both import BOTH

from ccbridge import config, jobs, orch_board, orch_ident, orch_nextplan, orch_owner, orch_take, ptyhost, tasks, termguard, termnext, termsess, watch_round

REAL_HOSTS, REAL_WAITS = orch_owner.pane_hosts, orch_board.usage_waits
from nextplan_world import ME, w  # noqa: E402,F401 - fixture, after the real ones were kept

HOSTS, RUNNING = 14, 12
files_only = pytest.mark.parametrize("w", [x for x in BOTH if x == "files"], indirect=True)      # what is counted are files


def host(d):
    """A process whose command line is that of the pane host of dir `d`."""
    return subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(120)", "-m", "ccbridge.ptyhost", str(d)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


@pytest.fixture
def panes(w, monkeypatch):  # noqa: F811
    """14 live hosts of 7 repositories; pane 1 of repoA is the free one. -> {pane dir: its process}."""
    monkeypatch.setattr(orch_owner, "pane_hosts", REAL_HOSTS)
    monkeypatch.setattr(orch_board, "usage_waits", REAL_WAITS)
    procs = {}
    try:
        for i in range(HOSTS):
            repo = w.tmp / ("repoA" if i < 2 else f"repo{i // 2}")
            repo.mkdir(exist_ok=True)
            real = os.path.realpath(repo)
            d = termsess.pane_path(termguard.repo_key(real), i % 2 + 1)
            d.mkdir(parents=True)
            procs[d] = host(d)
            (d / "started.json").write_text(json.dumps({"pane": i % 2 + 1, "repo": real}))
        end = time.time() + 20
        for d, p in procs.items():
            while not ((info := ptyhost.proc_info(p.pid)) and info[1].endswith(str(d))) and time.time() < end:     # its exec is done
                time.sleep(0.05)
            (d / "state.json").write_text(json.dumps({"state": "running", "repo": json.loads((d / "started.json").read_text())["repo"],
                                                      "host_pid": p.pid, "host_start": info[0]}))
        yield procs
    finally:
        for p in procs.values():
            p.kill()
            p.wait()


def home(w, n):  # noqa: F811
    """`n` dossiers of all 14 panes, some with a job of their own that "runs"; one orphan. -> the orphan."""
    for i in range(n):
        repo = "repoA" if i % 7 == 0 else f"repo{i % 7}"
        owner = f"{repo}/p{i % 2 + 1 if repo != 'repoA' else 2}"
        t = tasks.new_task(f"task {i}", repo=str(w.tmp / repo), owner=owner, **({"mode": "plan"} if i % 10 == 0 else {}))
        t.update(status="active" if i % 10 == 0 else "done" if i % 3 else "review")
        w.quiet(t, 60)
    return w.plan("orphan", owner="repoA/p5")


@pytest.fixture
def running(w, panes):  # noqa: F811
    """12 tasks of other panes, each with a beacon job whose runner lives. -> [(task, job, its runner's process)]."""
    out = []
    try:
        for i in range(RUNNING):
            repo = f"repo{i % 6 + 1}"
            t = tasks.new_task(f"running {i}", repo=str(w.tmp / repo), owner=f"{repo}/p1", beacon_run=str(w.tmp / "runs" / f"job{i}"))
            j = jobs.new_job(f"running {i}", "beacon", cwd=str(w.tmp / f"tree{i}"), task=t.id)
            t.add_job(j)
            t.update(status="active")
            w.quiet(t, 60)
            p = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(120)", j.id], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            out.append((t, j, p))
            j.p("runner.pid").write_text(f"{p.pid}\n")
            j.update(status="running")
        end = time.time() + 20
        for _t, j, p in out:
            while j.id not in (ptyhost.proc_info(p.pid) or ("", ""))[1] and time.time() < end:       # its exec is done
                time.sleep(0.05)
        yield out
    finally:
        for _t, _j, p in out:
            p.kill()
            p.wait()


@pytest.fixture
def started(monkeypatch):
    """The command of every process started from here on."""
    out, real = [], subprocess.Popen.__init__

    def init(self, args, *a, **kw):
        out.append(args)
        real(self, args, *a, **kw)
    monkeypatch.setattr(subprocess.Popen, "__init__", init)
    return out


LOOKS = {"hook": lambda w, d: termnext._look(str(d)),
         "first": lambda w, d: orch_nextplan.first(w.cfg, ME, w.repo)["id"],
         "dry run": lambda w, d: orch_take.take(w.cfg, dry_run=True)[1].split()[2]}


def test_nextplan_one_look_starts_at_most_three_processes(w, panes, started):  # noqa: F811
    p = home(w, 60)
    d = next(iter(panes))
    del started[:]
    assert termnext._look(str(d)) == p.id
    assert len(started) <= 3, started
    hosts = orch_owner.pane_hosts()                              # and the panes were seen as they are
    assert sum(v is True for v in hosts.values()) == HOSTS


@pytest.mark.parametrize("how", LOOKS)
def test_nextplan_one_look_with_running_jobs_starts_at_most_three_processes(w, panes, running, started, how):  # noqa: F811
    """12 running jobs and 14 live hosts: their liveness comes from one process list, whoever looks."""
    p = home(w, 60)
    d = next(iter(panes))
    del started[:]
    assert LOOKS[how](w, d) == p.id
    assert len(started) <= 3, started
    hosts = orch_owner.pane_hosts()                              # and the panes and jobs were seen as they are
    assert sum(v is True for v in hosts.values()) == HOSTS
    assert [t.status() for t, _j, _p in running] == ["running"] * RUNNING


def test_a_job_that_ends_after_the_list_is_not_alive(w, running):  # noqa: F811
    with watch_round.one():
        assert orch_nextplan.halted(w.cfg) is None
        t, _j, p = running[0]
        assert t.status() == "running"
        os.kill(p.pid, signal.SIGKILL)
        p.wait()
        assert t.status() != "running" and running[1][0].status() == "running"


@files_only
def test_one_look_reads_every_record_once(w, panes, monkeypatch):  # noqa: F811
    home(w, 60)
    seen, real = collections.Counter(), json.load

    def load(fh, *a, **kw):
        seen[getattr(fh, "name", "?")] += 1
        return real(fh, *a, **kw)
    monkeypatch.setattr(watch_round.json, "load", load)
    assert termnext._look(str(next(iter(panes))))
    records = {k: n for k, n in seen.items() if str(k).endswith("task.json")}
    assert len(records) == 61 and set(records.values()) == {1}


def test_a_host_is_its_pid_and_its_start(w, panes):  # noqa: F811
    """A reused pid is not the pane's host, also when the whole look has one process list."""
    d2 = [d for d in panes if json.loads((d / "started.json").read_text()) == {"pane": 2, "repo": w.repo}][0]
    st = json.loads((d2 / "state.json").read_text())
    with watch_round.one():
        assert orch_owner.pane_hosts()["repoA/p2"] is True
    (d2 / "state.json").write_text(json.dumps(dict(st, host_start="Mon Jan 5 01:02:03 2026")))
    with watch_round.one():
        assert orch_owner.pane_hosts()["repoA/p2"] is False
    (d2 / "state.json").write_text(json.dumps(st))
    with watch_round.one():
        assert orch_owner.pane_hosts()["repoA/p2"] is True
        os.kill(panes[d2].pid, signal.SIGKILL)                  # it ends after the process list was taken
        panes[d2].wait()
        assert orch_owner.pane_hosts()["repoA/p2"] is False

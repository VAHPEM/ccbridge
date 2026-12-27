# -*- coding: utf-8 -*-
"""The restart simulation (waves.md W3-T5 steps 1-7, keyword `restart_sim`): two tasks of a plan run on the fake
beacon, a "restart" kills their runners and children (`kill -9`) and moves the boot time past their starts; the
recover pass resumes each exactly once (one job, one `auto: lost-after-restart` entry, `recover.n == 1`), a second
pass does nothing, a job lost again at the next boot is capped (one attention line in `tick`), the orphan threshold
with the current config (`orphan_boot_grace_min` 45, `orphan_app_silence_min` 60), adopt by the same repo, refused
from another repo, and two adopters racing. Fake claude / fake beacon, scratch CCBRIDGE_HOME, no real pane."""
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402

from ccbridge import (bootinfo, config, jobs, jobstop, orch_base, orch_comm, orch_ident, orch_owner,  # noqa: E402
                      orchestrator, recover, tasks)
from ccbridge.cli_watch import event_line  # noqa: E402

M = 60.0
SLEEP = {"FAKE_BEACON_SLEEP": "600"}       # the worker "runs" until it is killed


def kill9(j):
    """The restart: the job's runner and its whole tree, SIGKILL (no end recorded)."""
    end = time.time() + 60
    while time.time() < end and j.meta.get("status") != "running":      # the runner has recorded its start
        time.sleep(0.05)
    assert j.meta.get("status") == "running", j.meta.get("status")
    pid = j.runner_pid or j.meta.get("runner_pid")
    tree = list(jobstop.descendants(pid))
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)      # the runner's own session: runner and child at once
    except (ProcessLookupError, PermissionError):
        pass
    for p in [pid] + tree:
        try:
            os.kill(int(p), signal.SIGKILL)
        except (ProcessLookupError, TypeError, ValueError):
            pass
    end = time.time() + 10
    while time.time() < end and j.status() != "lost":
        time.sleep(0.05)
    assert j.status() == "lost", (j.status(), pid, j.meta, j.p("runner.log").read_text()[-800:]
                                  if j.p("runner.log").exists() else "")


def entries(t):
    return re.findall(r"(?m)^trigger=auto: lost-after-restart; .*$", tasks.resolve(t.id).read("decisions.md"))


class TestRestartSim(TaskBase):
    def setUp(self):
        super().setUp()
        self.cc("config", "boot_hold_min=0", "boot_start_spacing_s=0", "max_parallel=4")
        self.repo2 = self.tmp / "repo2"
        self.repo2.mkdir()
        git("init", "-q", "-b", "main", cwd=self.repo2)
        (self.repo2 / "README.md").write_text("two\n")
        git("add", "-A", cwd=self.repo2)
        git("commit", "-q", "-m", "init", cwd=self.repo2)
        self.p = tasks.new_task("plan P", mode="plan", repo=str(self.repo), workdir=str(self.repo), status="active",
                                owner="app:t")
        self.q = tasks.new_task("plan Q", mode="plan", repo=str(self.repo2), workdir=str(self.repo2),
                                status="active", owner="repo2/p1")
        self.a, self.b = self.started(), self.started()
        self.c = tasks.new_task("task C", repo=str(self.repo2), workdir=str(self.repo2), plan=self.q.id,
                                owner="repo2/p1")       # Q's task: never started
        for t in (self.a, self.b):
            t.update(owner="app:t")
        self.pm = [mock.patch.dict(os.environ, dict(self.env, **SLEEP))]     # resumed jobs sleep too
        for p in self.pm:
            p.start()

    def started(self):
        """A task of plan P started on the fake beacon (its worker sleeps) -> the new task."""
        before = {t.id for t in tasks.all_tasks()}
        self.new_task(None, SLEEP, "--plan", self.p.id)        # a plan without steps asks for none
        return next(t for t in tasks.all_tasks() if t.id not in before)

    def tearDown(self):
        for p in reversed(self.pm):
            p.stop()
        super().tearDown()

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.pm.append(p)

    def wait_running(self, t):
        end = time.time() + 60
        while time.time() < end and tasks.resolve(t.id).status() != "running":
            time.sleep(0.05)
        return tasks.resolve(t.id)

    def test_restart_sim_end_to_end(self):
        a, b = self.wait_running(self.a), self.wait_running(self.b)
        ja, jb = a.last_job, b.last_job
        assert (a.status(), b.status()) == ("running", "running")
        # 2. the restart
        for j in (ja, jb):
            kill9(j)
        t0 = time.time() - 86400
        bootinfo.record_boot(t0, True)
        boot = {"t": max(float(j.meta["started_ts"]) for j in (ja, jb)) + 0.5}
        while time.time() <= boot["t"]:
            time.sleep(0.05)
        self.patch(bootinfo, "boot_ts", lambda: boot["t"])
        self.patch(bootinfo, "net_ok", lambda timeout=5: True)
        self.patch(bootinfo, "loop_guard", lambda cfg: (False, "normal"))
        self.patch(bootinfo, "memory_ok", lambda cfg: (True, "ok"))
        self.patch(orch_owner, "pane_hosts", lambda: {})
        self.patch(orch_base, "_known_pane_hosts", lambda: {})
        self.patch(orch_ident, "worker_above", lambda host_tag=None: False)
        orch_comm._update_status("app:t", last_seen=boot["t"] - 30 * M)
        cfg = config.load()
        # 3. resumed exactly once
        out = recover.run(cfg, "boot")
        assert any("2 jobs resumed" in ln for ln in out), out
        for t, lost in ((a, ja), (b, jb)):
            t = tasks.resolve(t.id)
            assert len(t.data["jobs"]) == 2 and t.last_job.id != lost.id
            assert len(entries(t)) == 1 and f"job={lost.id}" in entries(t)[0]
            assert t.data["recover"]["n"] == 1 and t.data["recover"]["started"] == t.last_job.id
        njobs = len(jobs.all_jobs())
        # 4. a second pass does nothing
        assert recover.run(cfg, "boot") == []
        assert len(jobs.all_jobs()) == njobs and all(len(entries(t)) == 1 for t in (a, b))
        # 5. lost twice: capped; B untouched
        a2 = tasks.resolve(a.id).last_job
        b2 = tasks.resolve(b.id).last_job
        end = time.time() + 30
        while time.time() < end and b2.status() == "starting":
            time.sleep(0.05)
        kill9(a2)
        boot["t"] = max(float(a2.meta["started_ts"]), float(b2.meta.get("started_ts") or 0)) + 0.5
        while time.time() <= boot["t"]:
            time.sleep(0.05)
        recover._last.clear()
        recover.run(cfg, "cli")
        ca = tasks.resolve(a.id).data["recover"]
        assert (ca["job"], ca["n"], ca["capped"]) == (a2.id, 2, True)
        assert tasks.resolve(a.id).last_job.id == a2.id and len(entries(a)) == 1
        assert tasks.resolve(b.id).data["recover"]["started"] == b2.id and b2.status() in jobs.ACTIVE
        recover._last.clear()
        text, items = orchestrator.tick_items(cfg, window=False)
        capped = [i for i in items if i["id"] == f"recover:capped:{a.id}"]
        assert len(capped) == 1 and text.count("lost again after an automatic resume") == 1
        assert event_line(capped[0], capped[0]["signals"][0])
        jobs.stop(b2, grace_int=2, grace_term=2)
        # 6. orphan threshold (current config: grace 45, app silence 60)
        t1 = boot["t"]
        assert cfg["orphan_boot_grace_min"] == 45 and cfg["orphan_app_silence_min"] == 60
        assert self.p.id not in [o["plan"] for o in orch_owner.orphans(cfg, now=t1 + 44 * M)]
        assert self.p.id in [o["plan"] for o in orch_owner.orphans(cfg, now=t1 + 46 * M)]
        shift = time.time() - (t1 + 46 * M)                      # the board's "now": 46 min after that boot
        self.patch(orch_owner, "boot_ts", lambda: t1 + shift)
        orch_comm._update_status("app:t", last_seen=t1 + shift - 30 * M)
        tasks.resolve(self.p.id).update(next={"text": "resume P2 after the restart", "by": "app:t", "ts": t1})
        _text, items = orchestrator.tick_items(cfg, window=False)
        orph = [i for i in items if i["id"] == f"plan:orphan:{self.p.id}"]
        assert len(orph) == 1 and "resume P2 after the restart" in orph[0]["attention"]
        lines = []
        from ccbridge import cli_watch
        cli_watch.watch(cfg, rounds=1, window=False, out=lines.append, sleep=lambda s: None)
        assert any(self.p.id in ln and "resume P2 after the restart" in ln for ln in lines), lines
        # 7. adopt: same repo works; another repo refused (bytes unchanged); two adopters race for Q
        members = [tasks.resolve(x.id) for x in (self.p, a, b)]
        self.patch(orch_ident, "whoami", lambda: ("repo2/p3", str(self.repo2), "pane"))
        before = {str(t.p("task.json")): t.p("task.json").read_bytes() for t in members}
        try:
            orch_owner.adopt(self.p.id, "pane of repo 2 wants the plan of repo 1")
            raise AssertionError("adopt from another repo was not refused")
        except orch_base.OrchestratorError:
            pass
        assert {str(t.p("task.json")): t.p("task.json").read_bytes() for t in members} == before
        self.pm.pop().stop()
        self.patch(orch_ident, "whoami", lambda: ("repo/p2", str(self.repo), "pane"))
        orch_owner.adopt(self.p.id, "pane 1 died at the restart, its plan waits")
        for t in members:
            assert tasks.resolve(t.id).data["owner"] == "repo/p2"
        assert any(f"plan {self.p.id} was adopted by repo/p2" in m["text"] for m in orch_comm.read_all())
        orch_comm._update_status("repo2/p1", last_seen=time.time() - 300 * M)
        self.patch(orch_owner, "boot_ts", lambda: time.time() - 600 * M)
        who = {"T-a": "app:alpha", "T-b": "app:beta"}
        for x in who.values():
            orch_comm._update_status(x, repo=str(self.repo2))
        self.pm.pop().stop()
        self.patch(orch_ident, "whoami", lambda: (who[threading.current_thread().name], None, "as"))
        gate, res = threading.Barrier(2), {}

        def go():
            gate.wait()
            try:
                res[threading.current_thread().name] = ("ok", orch_owner.adopt(self.q.id, "both saw Q orphaned"))
            except orch_base.OrchestratorError as e:
                res[threading.current_thread().name] = ("refused", str(e))
        ths = [threading.Thread(target=go, name=n) for n in who]
        for th in ths:
            th.start()
        for th in ths:
            th.join(30)
        oks = [n for n, (k, _v) in res.items() if k == "ok"]
        assert len(oks) == 1, res
        loser = next(n for n in res if n != oks[0])
        assert f"adopted by {who[oks[0]]}" in res[loser][1]
        assert tasks.resolve(self.q.id).data["owner"] == who[oks[0]]

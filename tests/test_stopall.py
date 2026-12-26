# -*- coding: utf-8 -*-
"""Stop all / Restart all and the stop lock (`stopall`, `stopall_parts`, `cli_stopall`; plan stopall-1211 T1).
Keywords: `stop_all` (what Stop all stops and records), `stopped_refuses` (every start path refuses while stopped),
`restart_all` (what Restart all brings back, the memory guard, --dry-run). Hermetic: scratch CCBRIDGE_HOME, fake
parts / processes / utmctl; no real pane, job, suite or VM."""
import json
import os
import stat
import time
from pathlib import Path

import pytest

import store_both
from ccbridge import (bootinfo, cli, config, jobs, ledgerio, mergeq, mergeq_run, orch_base, orch_board, orch_ident,
                      orch_owner, orch_tasks, orchestrator, proctree, recover, stopall, stopall_parts as sp, tasks,
                      termrecord, termrestart, termrestore, termsess)
from ccbridge.orch_base import OrchestratorError

DEAD = 4194000


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CCBRIDGE_HOME", str(tmp_path / "ccb"))
    for v in ("BEACON_RUN", "BEACON_WATCHDOG", "CLAUDECODE", proctree.TAG_VAR, orch_ident.ENV,
              "CCBRIDGE_MAX_PARALLEL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(orch_base, "_known_pane_hosts", lambda: {})
    monkeypatch.setattr(orch_ident, "worker_above", lambda host_tag=None: False)
    monkeypatch.setattr(orch_owner, "pane_hosts", lambda: {})
    st = {"mem": [(True, "ok")], "sleeps": [], "t": [1_765_000_000.0], "logs": []}

    def mem(cfg):
        return st["mem"][0] if len(st["mem"]) == 1 else st["mem"].pop(0)
    monkeypatch.setattr(bootinfo, "memory_ok", mem)

    def sleep(s):
        st["sleeps"].append(s)
        st["t"][0] += s
    monkeypatch.setattr(stopall, "_sleep", sleep)
    monkeypatch.setattr(stopall, "_now", lambda: st["t"][0])
    monkeypatch.setattr(stopall, "_log", lambda cfg, text, level="info": st["logs"].append(text))

    def no_ledger(cfg, t):
        raise ledgerio.LedgerOpError("no ledger in this test")
    monkeypatch.setattr(orch_tasks, "ledger_state", no_ledger)
    (tmp_path / "repo").mkdir()
    st["tmp"], st["repo"] = tmp_path, tmp_path / "repo"
    return st


class FakeParts:
    """stopall_parts' contract: what runs, how it stops, the restart plan, each start."""

    def __init__(self, found=None, plan=None, results=None):
        self.found = found or {"jobs": [{"job": "j1", "task": "t1"}], "panes": [{"repo": "/r", "pane": 1, "key": "k"}],
                               "merge": [{"repo": "/r", "batch": "b1", "name": "q"}], "vms": ["kali"]}
        self.plan_ = plan
        self.results = results or {}
        self.stops, self.starts, self.seen_state = [], [], []

    def find(self, cfg, only=None):
        return {k: list(v) if not only or k == only else [] for k, v in self.found.items()}, []

    def stop_everything(self, cfg, only=None):
        self.seen_state.append(stopall.read()["state"])
        found, _ = self.find(cfg, only)
        if only:                                         # the second look: nothing new
            return {k: [] for k in found}, []
        self.stops.append(found)
        return {k: [dict(x, mid=False, armed=False) if k == "panes" else x for x in v] for k, v in found.items()}, \
            ["vms: kali-2: forced stop failed"]

    public = staticmethod(sp.public)
    label = staticmethod(sp.label)

    def waiting(self, d):
        return []

    def plan(self, d, cfg):
        if self.plan_ is not None:
            return self.plan_, []
        return ([("vms", {"name": v}) for v in d["stopped"]["vms"]] + [("panes", dict(x)) for x in d["stopped"]["panes"]]
                + [("jobs", dict(j)) for j in d["stopped"]["jobs"]], [])

    def start(self, kind, x, cfg, by, when):
        self.starts.append((kind, sp.public(kind, x), stopall.read()["state"], stopall._now()))
        return self.results.get(sp.label(kind, x), ("started", "ok"))


# --- stop_all -------------------------------------------------------------------------------------------------------
def test_stop_all_locks_first_stops_everything_records(env, monkeypatch):
    p = FakeParts()
    monkeypatch.setattr(stopall, "parts", p)
    res = stopall.stop_all("cli")
    assert p.seen_state == ["stopping", "stopping"]                # the lock before anything stops
    assert res["stopped"] == {"jobs": [{"job": "j1", "task": "t1"}], "panes": [{"repo": "/r", "pane": 1}],
                              "merge": [{"repo": "/r", "batch": "b1"}], "vms": ["kali"], "bg": []}
    assert res["errors"] == ["vms: kali-2: forced stop failed"]   # recorded, the rest stopped all the same
    d = store_both.doc(stopall.path())
    assert d["state"] == "stopped" and d["by"] == "cli"
    assert d["stopped"]["panes"] == [{"repo": "/r", "pane": 1, "key": "k", "mid": False, "armed": False}]
    assert stopall.stopped() and stopall.line().startswith("ccbridge is stopped since ")
    assert "(Stop all by cli); `ccbridge restart-all` resumes" in stopall.line()
    s = stopall.status()
    assert s["state"] == "stopped" and set(s) == {"state", "since", "by", "stopped", "waiting", "notrec"}
    stopall.stop_all("board")                                       # a second Stop all: listed once, since kept
    d2 = stopall.read()
    assert len(d2["stopped"]["jobs"]) == 1 and d2["since"] == d["since"] and d2["by"] == "cli"


def test_stop_all_dry_run_changes_nothing(env, monkeypatch):
    p = FakeParts()
    monkeypatch.setattr(stopall, "parts", p)
    res = stopall.stop_all("cli", dry_run=True)
    assert res["stopped"]["vms"] == ["kali"] and p.stops == [] and not stopall.path().exists()
    assert not stopall.stopped()


def test_stop_all_cli_needs_yes_and_refused_in_worker(env, monkeypatch, capsys):
    p = FakeParts()
    monkeypatch.setattr(stopall, "parts", p)
    assert cli.main(["stop-all"]) == 2 and p.stops == [] and not stopall.stopped()
    assert cli.main(["stop-all", "--yes", "--dry-run"]) in (0, 1) and not stopall.stopped()
    assert "would stop vm: kali" in capsys.readouterr().out

    def worker():
        raise OrchestratorError("refused inside a worker")
    monkeypatch.setattr(orchestrator, "refuse_inside_worker", worker)
    import ccbridge.cli_stopall as cs
    monkeypatch.setattr(cs.orchestrator, "refuse_inside_worker", worker)
    assert cli.main(["stop-all", "--yes"]) == 2 and cli.main(["restart-all"]) == 2
    assert p.stops == [] and not stopall.stopped()


def test_stop_all_jobs_like_ccbridge_stop(env, monkeypatch):
    t = tasks.new_task("impl", repo=str(env["repo"]), workdir=str(env["repo"]))
    j = jobs.new_job("work", "beacon", cwd=str(env["repo"]), task=t.id)
    j.update(status="running", runner_pid=DEAD)
    done = jobs.new_job("old", "beacon", cwd=str(env["repo"].parent))      # one job per working tree
    done.update(status="done")
    monkeypatch.setattr(jobs, "active_jobs", lambda: [jobs.Job(config.jobs_dir() / j.id)])
    monkeypatch.setattr(jobs.Job, "status", lambda self: self.meta.get("status"))
    stops = []
    monkeypatch.setattr(jobs, "stop", lambda job: stops.append(job.id) or job.update(status="stopped"))
    assert sp.live_jobs() == [{"job": j.id, "task": t.id}]
    assert sp.stop_job({"job": j.id, "task": t.id}) == {"job": j.id, "task": t.id} and stops == [j.id]
    assert sp.stop_job({"job": done.id, "task": None}) is None and stops == [j.id]


def _pane(rp, n, key):
    d = termsess.pane_dir(key, n)
    (d / "started.json").write_text(json.dumps({"key": key, "repo": rp, "pane": n}))
    (d / "state.json").write_text(json.dumps({"state": "running", "host_pid": DEAD, "host_start": "x"}))
    return d


def test_stop_all_panes_kept_in_record_shell_keeps_running(env, monkeypatch):
    rp = str(env["repo"])
    key = "k1"
    for n in (0, 1, 7):
        _pane(rp, n, key)
        termrecord._edit(lambda r, n=n: termrecord._put(r, key, rp, n), adds=True)
    monkeypatch.setattr(termsess, "_lives", lambda host, d, until=None: True)
    live = sp.live_panes()
    assert sorted(x["pane"] for x in live) == [1, 7]                # pane 0 (shell) is not Stop all's
    stops = []
    monkeypatch.setattr(termsess, "stop", lambda k, n: stops.append((k, n)) or "stopped")
    monkeypatch.setattr(termrestart, "note_watch", lambda d, n: n == 1)
    before = termrecord.read_record()
    got = [sp.stop_pane(x) for x in live]
    assert sorted(stops) == [(key, 1), (key, 7)]
    assert termrecord.read_record() == before                       # no deliberate removal: all stay recorded
    assert {x["pane"]: x["armed"] for x in got} == {1: True, 7: False}


def test_stop_all_own_pane_stopped_last_after_state_written(env, monkeypatch):
    """`stop-all` typed in an orchestrator's pane: every other pane first, the state written, its own pane last."""
    rp = str(env["repo"])
    for n in (1, 2):
        _pane(rp, n, "k1")
    monkeypatch.setattr(termsess, "_lives", lambda host, d, until=None: True)
    monkeypatch.setattr(sp, "own_pane_dir", lambda: str(termsess.pane_path("k1", 2)))
    for k in ("live_jobs", "live_merge"):
        monkeypatch.setattr(sp, k, lambda: [])
    monkeypatch.setattr(sp, "live_vms", lambda cfg: [])
    monkeypatch.setattr(termrestart, "note_watch", lambda d, n: False)
    order = []
    monkeypatch.setattr(termsess, "stop", lambda k, n: order.append((n, stopall.read()["state"])) or "stopped")
    res = stopall.stop_all("cli")
    assert order == [(1, "stopping"), (2, "stopped")]
    assert sorted(x["pane"] for x in res["stopped"]["panes"]) == [1, 2]
    assert sorted(x["pane"] for x in stopall.read()["stopped"]["panes"]) == [1, 2]
    assert all("own" not in x for x in stopall.read()["stopped"]["panes"])


def test_stop_all_merge_batch_back_to_front_main_unchanged(env, monkeypatch):
    name = "q"
    e1, e2, e3 = ({"task": t, "repo": "/r", "base_branch": "main"} for t in ("t1", "t2", "t3"))
    state = {"queue": [e3], "running": {"id": "b1", "entries": [e1, e2], "since_ts": 0}, "runner": None}
    monkeypatch.setattr(mergeq, "states", lambda everyones=False: [(name, state)])
    monkeypatch.setattr(mergeq, "read", lambda n: state)
    monkeypatch.setattr(mergeq, "update", lambda n, fn: fn(state))
    monkeypatch.setattr(mergeq, "told_since", lambda st, ts: set())
    assert sp.live_merge() == [{"repo": "/r", "batch": "b1", "name": name}]
    assert sp.stop_merge({"repo": "/r", "batch": "b1", "name": name}) is not None
    assert [e["task"] for e in state["queue"]] == ["t1", "t2", "t3"] and state["running"] is None


def test_stop_all_merge_runner_halts_its_suite(env, monkeypatch):
    """Inside the runner: Stop all came while the suite ran -> Halt (`_work` puts the batch back and returns)."""
    calls = []

    def suite(*a):
        calls.append(a)
        stopall._update(lambda d: d.update(state="stopped"))
        return True, []
    with pytest.raises(stopall.Halt):
        stopall.halting(suite, "cmd")
    with pytest.raises(stopall.Halt):
        stopall.halting(suite, "cmd")                                # stopped before: the suite never starts
    assert len(calls) == 1


def test_stop_all_merge_rerun_halts_not_failed(env, monkeypatch):
    """A one-task batch is red; Stop all kills its flake re-run ("alone", then "together"): Halt, never `failed`."""
    from ccbridge import mergeq_patch as mp
    results = []
    monkeypatch.setattr(mp, "build", lambda repo, wt, base, items, ident: ({"t1": "c1"}, {}, "head1"))
    monkeypatch.setattr(mp, "tree_of", lambda wt: "tree1")
    monkeypatch.setattr(mp, "rev", lambda repo, branch: "base1")
    monkeypatch.setattr(mp, "changed_tests", lambda wt, base, head: ["tests/test_x.py"])
    monkeypatch.setattr(mergeq, "update", lambda name, fn: None)
    monkeypatch.setattr(mergeq, "log_event", lambda name, text: None)
    monkeypatch.setattr(mergeq, "suite_command", lambda cfg, repo: "true")
    monkeypatch.setattr(mergeq_run, "_prepare", lambda run, entries: entries)
    monkeypatch.setattr(mergeq_run, "_result", lambda name, e, state, detail, **kw: results.append((e["task"], state)))
    for stop_at in (2, 3):                   # 2: Stop all during the "alone" re-run; 3: during the "together" one
        stopall._update(lambda d: d.update(state="running"))
        calls = []

        def suite(cmd, wt, out, limit, ids=None):
            calls.append(ids)
            if len(calls) == stop_at:
                stopall._update(lambda d: d.update(state="stopped", since_ts=0, by="test"))
                return False, []
            return (False, ["tests/test_x.py::test_a"]) if len(calls) == 1 else (True, [])
        monkeypatch.setattr(mp, "run_suite", suite)
        run = mergeq_run.Run({}, "q", "b1", str(env["repo"]), "main")
        with pytest.raises(stopall.Halt):
            mergeq_run.run_batch(run, [{"task": "t1", "head": "h", "msg": "m", "repo": "/r", "base_branch": "main"}])
        assert len(calls) == stop_at and results == []


RUNNER = r"""
import subprocess, sys
from ccbridge import mergeq, mergeq_patch as mp
board = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"], start_new_session=True,
                         stdout=subprocess.DEVNULL)
wt = mergeq.qdir("q") / "wt"
wt.mkdir(parents=True)
print(board.pid, flush=True)
ok, ids = mp.run_suite(sys.executable + " -c 'import time; time.sleep(300)'", wt, wt.parent / "out", 600)
print(ok, mp.suite_record(wt).exists(), flush=True)
"""


SUITE_WITH_HELPER = ("import subprocess, sys, time; h = subprocess.Popen([sys.executable, '-c', "
                     "'import time; time.sleep(300)'], start_new_session=True); "
                     "open(sys.argv[1], 'w').write(str(h.pid)); time.sleep(300)")


def test_stop_all_merge_kills_suite_descendants(env, monkeypatch, tmp_path):
    """A suite child that started its own session dies with the suite at Stop all; the runner's own
    children (the board server) stay."""
    import shlex
    import subprocess
    import sys
    from ccbridge import mergeq_patch as mp
    src = str(Path(__file__).resolve().parents[1])
    helper_file = tmp_path / "helper.pid"
    cmd = " ".join(shlex.quote(x) for x in (sys.executable, "-c", SUITE_WITH_HELPER, str(helper_file)))
    code = RUNNER.replace('sys.executable + " -c \'import time; time.sleep(300)\'"', repr(cmd))
    assert code != RUNNER
    runner = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                              env=dict(os.environ, PYTHONPATH=src))
    board = int(runner.stdout.readline())
    helper = None
    try:
        for _ in range(200):
            if helper_file.exists() and helper_file.read_text().strip():
                break
            time.sleep(0.05)
        helper = int(helper_file.read_text())
        state = {"running": {"id": "b1", "entries": [{"task": "t1"}]}, "runner": {"pid": runner.pid}, "queue": []}
        monkeypatch.setattr(mergeq, "read", lambda n: state)
        monkeypatch.setattr(mergeq, "runner_alive", lambda st: runner.poll() is None)
        monkeypatch.setattr(sp, "_sleep", time.sleep)
        assert sp.stop_merge({"name": "q", "batch": "b1", "repo": "/r"}) is not None
        assert runner.wait(10) == 0
        for _ in range(100):
            if not jobs.pid_alive(helper):
                break
            time.sleep(0.05)
        assert not jobs.pid_alive(helper) and jobs.pid_alive(board)
    finally:
        for pid in (board, helper):
            try:
                if pid:
                    os.killpg(pid, 9)
            except OSError:
                pass
        if runner.poll() is None:
            runner.kill()


def test_stop_all_merge_kills_only_the_suite(env, monkeypatch):
    """Stop all's merge stop kills the suite `run_suite` recorded, never the runner's other own-group children."""
    import subprocess
    import sys
    from ccbridge import mergeq_patch as mp
    src = str(Path(__file__).resolve().parents[1])
    runner = subprocess.Popen([sys.executable, "-c", RUNNER], stdout=subprocess.PIPE, text=True,
                              env=dict(os.environ, PYTHONPATH=src))
    board = int(runner.stdout.readline())
    rec = mp.suite_record(mergeq.qdir("q") / "wt")
    try:
        for _ in range(100):
            if rec.exists():
                break
            time.sleep(0.05)
        suite = json.loads(rec.read_text())["pid"]
        state = {"running": {"id": "b1", "entries": [{"task": "t1"}]}, "runner": {"pid": runner.pid}, "queue": []}
        monkeypatch.setattr(mergeq, "read", lambda n: state)
        monkeypatch.setattr(mergeq, "runner_alive", lambda st: runner.poll() is None)
        monkeypatch.setattr(sp, "_sleep", time.sleep)
        assert sp.stop_merge({"name": "q", "batch": "b1", "repo": "/r"}) is not None
        assert runner.wait(10) == 0 and runner.stdout.read().split() == ["False", "False"]   # record gone too
        assert jobs.pid_alive(board) and not jobs.pid_alive(suite)
        rec.write_text(json.dumps({"pid": board, "start": "Mon Jan  1 00:00:00 2001"}))     # a stale record
        assert mp.kill_suite(rec.parent / "wt") is False and jobs.pid_alive(board)
    finally:
        for pid in (board,):
            try:
                os.killpg(pid, 9)
            except OSError:
                pass
        if runner.poll() is None:
            runner.kill()


def _utm(tmp, listing):
    log = tmp / "utm.log"
    exe = tmp / "utmctl"
    exe.write_text("#!/bin/sh\n"
                   f"echo \"$@\" >> {log}\n"
                   f"case \"$1\" in list) printf '{listing}';;\n"
                   "status) echo stopped;;\n"
                   "esac\nexit 0\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return str(exe), log


def test_stop_all_vms_clean_shutdown_per_vm_errors(env, monkeypatch):
    listing = "UUID Status Name\\nA started kali\\nB stopped win\\nC started mac vm\\n"
    exe, log = _utm(env["tmp"], listing)
    cfg = {"utmctl": exe}
    assert sp.live_vms(cfg) == ["kali", "mac vm"]
    assert sp.stop_vm("kali", cfg) == "kali"
    assert "stop kali --request" in log.read_text() and "--force" not in log.read_text()
    from ccbridge import stopall_vms                              # the VM part lives there (T4)
    monkeypatch.setattr(stopall_vms, "_utm", lambda cfg, *a: (1, "no") if a[0] == "stop" else (0, "started"))
    monkeypatch.setattr(stopall_vms, "VM_WAIT_S", 0.0)
    with pytest.raises(OSError):
        sp.stop_vm("bad", cfg)
    monkeypatch.setattr(sp, "live_vms", lambda cfg: ["bad", "good"])
    monkeypatch.setattr(sp, "stop_vm", lambda n, cfg: n if n == "good" else (_ for _ in ()).throw(OSError("boom")))
    for k in ("live_jobs", "live_panes", "live_merge"):
        monkeypatch.setattr(sp, k, lambda: [])
    got, errors = sp.stop_everything({})
    assert got["vms"] == ["good"] and errors == ["VM bad: OSError: boom"]


# --- the lock: every start refuses ---------------------------------------------------------------------------------
@pytest.fixture
def stopped(env):
    stopall._update(lambda d: d.update(state="stopped", since_ts=time.time(), by="board"))
    return env


def _says_stopped(text):
    return "ccbridge is stopped since" in str(text) and "restart-all" in str(text)


def test_stopped_refuses_every_job(stopped):
    with pytest.raises(OrchestratorError) as ei:                  # task, plan, review, --req, run / resume, tokaudit
        jobs.new_job("x", "claude", cwd=str(stopped["repo"]))
    assert _says_stopped(ei.value)
    assert not config.jobs_dir().exists() or not any(config.jobs_dir().iterdir())      # no meta written


def test_stopped_refuses_task_new_continue_start(stopped):
    cfg = config.load()
    with pytest.raises(OrchestratorError) as ei:
        orch_tasks.create_task(cfg, str(stopped["repo"]), "t", "spec", "P1: x")
    assert _says_stopped(ei.value) and tasks.all_tasks() == []
    t = tasks.new_task("impl", repo=str(stopped["repo"]), workdir=str(stopped["repo"]))
    t.update(status="stopped")
    for fn in (lambda: orch_tasks.continue_task(t, cfg, note="n"), lambda: orch_tasks.start_task(t, cfg)):
        with pytest.raises(OrchestratorError) as ei:
            fn()
        assert _says_stopped(ei.value)
    assert not t.data.get("pending_note")


def test_stopped_refuses_tick_watch_auto_round_board(stopped, monkeypatch, capsys):
    monkeypatch.setattr(orch_board, "_tick_items", lambda *a, **k: pytest.fail("tick started something"))
    text, items = orch_board.tick_items(config.load())
    assert _says_stopped(text.splitlines()[0])
    assert orchestrator.auto_round(dict(config.load(), auto_round={"continue": True})) == ([], [])
    assert cli.main(["board"]) == 0 and _says_stopped(capsys.readouterr().out.splitlines()[0])


def test_stopped_refuses_watch_shows_one_line(stopped, monkeypatch):
    from ccbridge import cli_watch
    monkeypatch.setattr(orchestrator, "tick_items", lambda cfg, window=True: ("board", []))
    out = []
    rc = cli_watch.watch({}, (), (), interval=0, rounds=3, out=out.append, sleep=lambda s: None)
    assert rc == 0 and len(out) == 1 and _says_stopped(out[0])          # once, not every round


def test_stopped_refuses_merge_runner(stopped, monkeypatch):
    monkeypatch.setattr(mergeq, "read", lambda n: {"queue": [{"task": "t1"}], "running": None})
    monkeypatch.setattr(mergeq, "runner_free", lambda n: True)
    monkeypatch.setattr(mergeq, "spawn", lambda n: pytest.fail("a runner started"))
    out = mergeq.ensure_runner("q")
    assert len(out) == 1 and _says_stopped(out[0])
    monkeypatch.setattr(mergeq, "claim_runner", lambda n: None)
    monkeypatch.setattr(mergeq_run, "take", lambda n, k: pytest.fail("a batch started"))
    assert mergeq_run._work("q") is None


def test_stopped_refuses_pane_starts_not_shells(stopped, monkeypatch):
    for n in (1, 7):
        with pytest.raises(termsess.TermError) as ei:
            termsess.start("k1", str(stopped["repo"]), n)
        assert _says_stopped(ei.value)
    from ccbridge import termrepos

    class Past(Exception):
        pass
    monkeypatch.setattr(termrepos, "renaming", lambda p: (_ for _ in ()).throw(Past()))
    with pytest.raises(Past):                                        # a shell goes past the lock
        termsess.start("k1", str(stopped["repo"]), 0)
    d = termsess.pane_dir("k1", 1)
    assert _says_stopped(termrestart.restart(d, {"key": "k1", "repo": str(stopped["repo"]), "pane": 1}, "resume",
                                             "rules update", None))


def test_stopped_refuses_term_restore_and_recover(stopped, monkeypatch, capsys):
    with pytest.raises(OrchestratorError):
        termrestore.go("cli")
    why, wait, _ = termrestore._gate(config.load(), bootinfo, 1.0, {"panes": {"boot_ts": 1.0}}, time.time(), None, {})
    assert _says_stopped(why)
    out = recover.run(config.load(), "cli")
    assert len(out) == 1 and _says_stopped(out[0]) and recover.run(config.load(), "tick") == []
    assert cli.main(["recover"]) == 2
    assert cli.main(["recover", "--dry-run"]) == 0                  # read-only keeps working


def test_stopped_refuses_eureka_restart(stopped, monkeypatch):
    from ccbridge import eureka_pane
    rp = str(stopped["repo"])
    d = termsess.pane_dir("k1", 7)
    (d / "state.json").write_text(json.dumps({"state": "stopped", "repo": os.path.realpath(rp)}))
    with pytest.raises(eureka_pane.PaneError) as ei:
        eureka_pane.server_restart("k1", rp)
    assert _says_stopped(ei.value)


def test_stopped_refuses_eureka_scheduler(stopped, monkeypatch):
    from ccbridge import eureka_pane, eureka_sched
    rp, opened = os.path.realpath(str(stopped["repo"])), []
    monkeypatch.setattr(eureka_sched, "_reqs", lambda: [{"id": "REQ-1", "repo": rp, "state": "submitted"}])
    monkeypatch.setattr(bootinfo, "memory_ok", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(eureka_pane, "ensure_open", lambda cfg, r, pid=None: opened.append(r) or "running")
    assert eureka_sched.round({}) == []                            # tick / reap: nothing opens or closes
    out = eureka_sched.round({}, rp, owner=None)                   # `req new`'s round: one waiting line
    assert _says_stopped(out[-1]) and "waiting" in out[-1]
    with pytest.raises(OrchestratorError) as ei:                   # `ccbridge eureka open`
        eureka_sched.open_one({}, rp, None)
    assert _says_stopped(ei.value) and opened == []
    stopall._update(lambda d: d.update(state="running"))
    out = eureka_sched.round({}, rp, owner=None)                   # not stopped: the same round opens it
    assert opened == [rp], out


# --- restart_all ----------------------------------------------------------------------------------------------------
def _stop(env, monkeypatch, **kw):
    p = FakeParts(**kw)
    monkeypatch.setattr(stopall, "parts", p)
    stopall.stop_all("cli")
    return p


def test_restart_all_clears_lock_first_one_at_a_time(env, monkeypatch):
    p = _stop(env, monkeypatch)
    res = stopall.restart_all("cli")
    assert [s[0] for s in p.starts] == ["vms", "panes", "jobs"]
    assert {s[2] for s in p.starts} == {"restarting"}               # the lock cleared before the first start
    gaps = [b[3] - a[3] for a, b in zip(p.starts, p.starts[1:])]
    assert all(g >= stopall.SPACING_S for g in gaps)
    assert res["started"]["vms"] == ["kali"] and res["errors"] == [] and res["skipped"] == []
    d = stopall.read()
    assert d["state"] == "running" and not stopall.stopped() and all(d["stopped"][k] == [] for k in ("jobs", "panes", "vms"))


def test_restart_all_stop_all_meanwhile_keeps_restopped(env, monkeypatch):
    """Stop all during Restart all: what the restart started and Stop all stopped again stays recorded (its new
    record: the pane's `mid`), what only the restart started leaves the record, what it never reached stays."""
    p = FakeParts(found={"jobs": [], "panes": [{"repo": "/r", "pane": 1, "key": "k"}], "merge": [],
                         "vms": ["kali", "win", "mac"]})
    monkeypatch.setattr(stopall, "parts", p)
    stopall.stop_all("cli")
    p.found = {"jobs": [], "panes": [{"repo": "/r", "pane": 1, "key": "k"}], "merge": [], "vms": ["kali"]}

    def start(kind, x, cfg, by, when):
        p.starts.append(sp.public(kind, x))
        if sp.public(kind, x) == "win":                 # kali, the pane and win run again; Ve presses Stop all
            monkeypatch.setattr(p, "stop_everything", lambda cfg, only=None: (
                {"jobs": [], "merge": [], "vms": [] if only else ["kali"],
                 "panes": [] if only else [{"repo": "/r", "pane": 1, "key": "k", "mid": True, "armed": False}]}, []))
            stopall.stop_all("board")
        return "started", "ok"
    monkeypatch.setattr(p, "plan", lambda d, cfg: ([("vms", {"name": "kali"}), ("panes", dict(d["stopped"]["panes"][0])),
                                                    ("vms", {"name": "win"}), ("vms", {"name": "mac"})], []))
    monkeypatch.setattr(p, "start", start)
    res = stopall.restart_all("cli")
    assert p.starts == ["kali", {"repo": "/r", "pane": 1}, "win"]
    assert res["skipped"] == [{"what": "VM mac", "why": "Stop all came in while Restart all ran"}]
    d = stopall.read()
    assert d["state"] == "stopped" and sorted(d["stopped"]["vms"]) == ["kali", "mac"]
    assert d["stopped"]["panes"] == [{"repo": "/r", "pane": 1, "key": "k", "mid": True, "armed": False}]
    monkeypatch.setattr(p, "plan", FakeParts.plan.__get__(p))      # the next Restart all brings back all three
    monkeypatch.setattr(p, "start", FakeParts.start.__get__(p))
    p.starts = []
    stopall.restart_all("cli")
    d = stopall.read()
    assert d["state"] == "running" and d["stopped"] == {"jobs": [], "panes": [], "merge": [], "vms": [], "bg": []}
    assert sorted(str(s[1]) for s in p.starts) == ["kali", "mac", str({"repo": "/r", "pane": 1})]


def test_restart_all_memory_guard_waits_then_skips(env, monkeypatch):
    p = _stop(env, monkeypatch)
    env["mem"][:] = [(True, "ok"), (False, "swap low")]               # fine for the first start, then low for good
    res = stopall.restart_all("cli")
    assert [s[0] for s in p.starts] == ["vms"]
    assert [s["what"] for s in res["skipped"]] == ["/r pane 1", "job j1 (task t1)"]
    assert all("memory low: swap low" == s["why"] for s in res["skipped"])
    assert sum(env["sleeps"]) >= stopall.MEM_WAIT_S                   # it waited before it skipped
    d = stopall.read()
    assert d["state"] == "running" and d["stopped"]["vms"] == [] and len(d["stopped"]["jobs"]) == 1


def test_restart_all_failed_start_stays_listed(env, monkeypatch):
    p = _stop(env, monkeypatch, results={"job j1 (task t1)": ("failed", "boom")})
    res = stopall.restart_all("cli")
    assert res["errors"] == ["job j1 (task t1): boom"] and stopall.read()["stopped"]["jobs"][0]["job"] == "j1"
    assert len(p.starts) == 3


def test_restart_all_dry_run_acts_on_nothing(env, monkeypatch, capsys):
    p = _stop(env, monkeypatch)
    before = store_both.doc(stopall.path())
    res = stopall.restart_all("cli", dry_run=True)
    assert res["started"]["vms"] == ["kali"] and p.starts == [] and store_both.doc(stopall.path()) == before
    assert cli.main(["restart-all", "--dry-run"]) == 0 and p.starts == [] and stopall.stopped()
    assert "would start vm: kali" in capsys.readouterr().out


def test_restart_all_task_continue_logged_by_restart_all(env, monkeypatch):
    t = tasks.new_task("impl", repo=str(env["repo"]), workdir=str(env["repo"]))
    j = jobs.new_job("work", "beacon", cwd=str(env["repo"]), task=t.id)
    j.update(status="stopped")
    t.add_job(j)
    t.update(status="stopped")
    started = []

    def start(tt, cfg, window=True):
        nj = jobs.new_job("resumed", "beacon", cwd=str(env["repo"]), task=tt.id)
        tt.add_job(nj)
        started.append(tt.id)
        return nj, ["started"]
    monkeypatch.setattr(orch_tasks, "start_task", start)
    state, why = sp.start_job({"job": j.id, "task": t.id}, config.load(), "cli", "2026-12-11T10:00:00+07:00")
    assert state == "started" and started == [t.id]
    t = tasks.resolve(t.id)
    dec = t.read("decisions.md")
    assert "trigger=Restart all" in dec and f"job={j.id}" in dec
    assert sp.NOTE in json.dumps(t.data) or sp.NOTE in dec
    state, why = sp.start_job({"job": j.id, "task": t.id}, config.load(), "cli", "x")
    assert state == "skipped"                                         # it ran a job since: not twice


def test_restart_all_plan_brings_back_boot_panes_and_lost_jobs(env, monkeypatch):
    d = {"stopped": {"jobs": [{"job": "j1", "task": "t1"}], "panes": [{"repo": "/r", "pane": 1, "key": "k"}],
                     "merge": [], "vms": ["kali"]}}
    monkeypatch.setattr(sp, "merge_plan", lambda d: [])
    monkeypatch.setattr(sp, "waiting", lambda d: [{"repo": "/r", "pane": 2, "key": "k", "why": "not running",
                                                     "boot": True}, {"repo": "/r", "pane": 1, "key": "k",
                                                                     "why": "stopped by Stop all", "boot": False}])
    monkeypatch.setattr(sp, "lost_jobs", lambda: [{"job": "j9", "task": "t9", "_c": {}, "bt": 1.0}])
    plan, errors = sp.plan(d, {})
    assert [(k, sp.label(k, x)) for k, x in plan] == [
        ("vms", "VM kali"), ("panes", "/r pane 1"), ("jobs", "job j1 (task t1)"), ("panes", "/r pane 2"),
        ("jobs", "job j9 (task t9)")] and errors == []
    assert "_c" not in sp.public("jobs", plan[-1][1])


def test_restart_all_pane_first_message(env):
    msg = sp.first_message(1, "2026-12-11T10:00:00+07:00", False, True)
    assert "Stop all" in msg and "2026-12-11T10:00:00+07:00" in msg
    assert sp.first_message(1, "t", False, False) is None
    armed = sp.first_message(1, "t", True, False)
    assert armed and "watch" in armed

# -*- coding: utf-8 -*-
"""Ledger op timeouts: a `propose` (beacon's propose_done runs the verify command inside the helper) gets the
run's verify_timeout + a margin, every other op a short limit; plans get a larger verify_timeout by default;
a timeout or a helper failure says which op, which limit and what to do. Against the fake beacon, with the
limits injected (CCBRIDGE_LEDGER_TIMEOUT / CCBRIDGE_LEDGER_VERIFY_MARGIN) so the tests stay fast."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_hides  # noqa: E402
import plugin_checkouts  # noqa: E402
from test_ccbridge import ROOT, TESTS  # noqa: E402
from test_tasks import TaskBase  # noqa: E402

from ccbridge import ledgerio, tasks  # noqa: E402
from ccbridge.orchestrator import PLAN_SETS, init_steps  # noqa: E402
from timing_gate.sitecustomize import gate, gate_env  # noqa: E402
DETACH = [sys.executable, "-S", os.path.join(os.path.dirname(os.path.abspath(__file__)), "detach.py")]  # P12

FAKE_HOME = str(TESTS / "fake_beacon")
# the stand-in for the old fixed 90 s: every op but propose gets 1 s; propose gets verify_timeout (1 s) + 2 s
FAST = {"CCBRIDGE_LEDGER_TIMEOUT": "1", "CCBRIDGE_LEDGER_VERIFY_MARGIN": "2"}
# a propose that must time out: verify_timeout 1 s + 0.5 s margin = 1.5 s, while every quick op (the config read that
# derives the limit) keeps a generous short limit: under load a 1 s config read timed out, fell back to beacon's 100 s
# default, and the expected timeout never came. Used with the timing gate on the verify child's pid file (2 pids: the
# shell and its `sleep`), so the 1.5 s count from the moment the verify runs, not from a loaded machine's helper start.
SLOW_PROPOSE = {"CCBRIDGE_LEDGER_TIMEOUT": "60", "CCBRIDGE_LEDGER_VERIFY_MARGIN": "0.5"}


class PlanBase(TaskBase):
    def new_plan(self, *more):
        ck = self.tmp / "plan.md"
        ck.write_text("# Plan\n- [ ] P1 run both suites\n")
        before = {t.id for t in tasks.all_tasks()}
        self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo), *more)
        t = self.only_new_task(before)
        nid = self.cc("plan", "add", t.id, "P1", "run the suites").stdout.split()[-1]
        self.cc("plan", "evidence", t.id, nid, "suites ran", "--content", "all passed")
        return t

    def timed_out_propose_env(self, sleep):
        """env for a CLI `plan propose` whose 1.5 s limit expires while the verify child runs."""
        pidfile = self.tmp / f"verify-{time.monotonic_ns()}.pids"
        return dict(SLOW_PROPOSE, FAKE_PROPOSE_SLEEP=str(sleep), FAKE_CHILD_PIDFILE=str(pidfile),
                    **gate_env(pidfile, 2, str(ROOT))), pidfile

    def init_args(self):
        return [json.loads(x) for x in self.beacon_log.read_text().splitlines() if '"init"' in x][-1]


class TestLedgerTimeout(PlanBase):
    def test_ledger_timeout_propose_outlasts_the_short_limit(self):
        """The verify command runs 2 s, past the short limit (1 s, standing in for the old 90 s): it succeeds
        (limit verify_timeout 1 s + a 30 s margin: headroom for a loaded machine's helper start)."""
        t = self.new_plan("--set", "verify_timeout=1")
        p = self.cc("plan", "propose", t.id, "P1", "both suites pass", "--evidence", "1", check=False,
                    extra_env=dict(FAST, CCBRIDGE_LEDGER_VERIFY_MARGIN="30", FAKE_PROPOSE_SLEEP="2",
                                   FAKE_VERIFY="pass"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("P1: done", p.stdout)

    def test_ledger_timeout_other_ops_stay_short(self):
        t = self.new_plan()                  # verify_timeout 600: only propose may take that long
        p = self.cc("plan", "add", t.id, "P1", "slow add", check=False, extra_env=dict(FAST, FAKE_ADD_SLEEP="3"))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("timed out after 1 s", p.stderr)

    def test_ledger_timeout_derived_from_the_runs_verify_timeout(self):
        run = self.tmp / "runs" / "r1"
        sys.path.insert(0, FAKE_HOME)
        try:
            from beacon import ledger as fake_ledger
        finally:
            sys.path.remove(FAKE_HOME)
        fake_ledger.create(str(run), ["x"], {"verify_timeout": "250"})
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in FAST:
                os.environ.pop(k, None)
            self.assertEqual(ledgerio.op_timeout(sys.executable, FAKE_HOME, str(run), "propose"), (310.0, 250.0))
            self.assertEqual(ledgerio.op_timeout(sys.executable, FAKE_HOME, str(run), "add"), (90.0, None))
            fake_ledger.create(str(run), ["x"], {})          # no verify_timeout: beacon's default (100 s)
            to, vt = ledgerio.op_timeout(sys.executable, FAKE_HOME, str(run), "propose")
            self.assertEqual((to, vt), (160.0, 100.0))
            self.assertGreater(to, 90)                       # covers a verify command that runs past the old 90 s
            os.environ.update(FAST)
            self.assertEqual(ledgerio.op_timeout(sys.executable, FAKE_HOME, str(run), "propose"), (102.0, 100.0))
            self.assertEqual(ledgerio.op_timeout(sys.executable, FAKE_HOME, str(run), "verify"), (1.0, None))

    def test_ledger_timeout_explicit_timeout_wins(self):
        t = self.new_plan()
        with self.assertRaises(ledgerio.LedgerOpError) as cm, mock.patch.dict(os.environ, {"FAKE_ADD_SLEEP": "2"}):
            ledgerio.call(sys.executable, FAKE_HOME, t.data["beacon_run"], "add", timeout=0.5, parent="P1",
                          title="slow")
        self.assertIn("timed out after 0.5 s", str(cm.exception))

    def test_ledger_timeout_plan_gets_a_larger_verify_timeout(self):
        t = self.new_plan()
        self.assertIn("verify_timeout=600", self.init_args())
        self.assertEqual(self.ledger(t)["config"]["verify_timeout"], "600")

    def test_ledger_timeout_plan_user_verify_timeout_wins(self):
        t = self.new_plan("--set", "verify_timeout=30")
        args = self.init_args()
        self.assertEqual([a for a in args if a.startswith("verify_timeout=")], ["verify_timeout=30"])
        self.assertEqual(self.ledger(t)["config"]["verify_timeout"], "30")

    def test_ledger_timeout_plan_tasks_keep_beacons_default(self):
        t, _ = self.new_task()
        self.assertFalse([a for a in self.init_args() if a.startswith("verify_timeout=")])
        self.assertNotIn("verify_timeout", self.ledger(t)["config"])
        self.assertEqual(PLAN_SETS, ("verify_timeout=600",))
        cmd = init_steps("py", "run", "ck", "wd", "title", None, [])
        self.assertFalse([c for c in cmd if c.startswith("verify_timeout=")])


class TestLedgerTimeoutMessage(PlanBase):
    def test_ledger_timeout_message_propose_names_the_verify_command(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, _ = self.timed_out_propose_env(4)
        p = self.cc("plan", "propose", t.id, "P1", "both suites pass", "--evidence", "1", check=False, extra_env=env)
        self.assertNotEqual(p.returncode, 0)
        err = p.stderr
        self.assertNotIn("could not run beacon's python", err)
        self.assertNotIn("refused", err)
        for part in ("ledger op 'propose'", "timed out after 1.5 s", "verify_timeout 1 s", "verify command for P1",
                     "still running", "pending_verification", f"ccbridge config {t.id} verify_timeout=",
                     "ccbridge verify"):
            self.assertIn(part, err)
        led = self.ledger(t)       # the killed helper left the ledger readable, P1 pending as real beacon leaves it
        self.assertEqual(led["problems"][0]["status"], "pending_verification")

    def test_ledger_timeout_message_short_op(self):
        t = self.new_plan()
        p = self.cc("plan", "add", t.id, "P1", "slow add", check=False, extra_env=dict(FAST, FAKE_ADD_SLEEP="3"))
        err = p.stderr
        self.assertNotIn("could not run beacon's python", err)
        self.assertIn("ledger op 'add' timed out after 1 s", err)
        self.assertNotIn("verify command", err)
        self.assertIn("look at the ledger", err)

    def test_ledger_timeout_message_beacon_python_missing(self):
        t = self.new_plan()   # the CLI checks beacon_python first; ledgerio's own message for a direct call
        with self.assertRaises(ledgerio.LedgerOpError) as cm:
            ledgerio.call(str(self.tmp / "no-such-python"), FAKE_HOME, t.data["beacon_run"], "add", parent="P1",
                          title="x")
        err = str(cm.exception)
        self.assertIn("ledger op 'add' could not start beacon's python", err)
        self.assertIn("no-such-python", err)
        self.assertIn("ccbridge doctor", err)

    def test_ledger_timeout_message_helper_crash(self):
        t = self.new_plan()
        p = self.cc("plan", "add", t.id, "P1", "x", check=False, extra_env={"FAKE_ADD_CRASH": "1"})
        err = p.stderr
        self.assertIn("ledger op 'add': beacon's helper failed (exit 1)", err)
        self.assertIn("fake helper crash", err)
        self.assertIn("ccbridge doctor", err)

    def test_ledger_timeout_message_unit(self):
        m = ledgerio.timeout_message("propose", {"problem": "P3"}, 160.0, 100.0)
        self.assertIn("ledger op 'propose' timed out after 160 s (the run's verify_timeout 100 s + 60 s margin)", m)
        self.assertIn("verify command for P3 may still have been running", m)
        m = ledgerio.timeout_message("answer", {}, 90.0, None)
        self.assertIn("ledger op 'answer' timed out after 90 s", m)
        self.assertNotIn("verify", m)


def _gone(pid, within=5.0):
    """True once no process has this pid (polled: SIGKILL is delivered asynchronously, launchd reaps orphans)."""
    end = time.time() + within
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:      # the pid was reused by someone else's process: ours is gone
            return True
        time.sleep(0.05)
    return False


def _pids(path):
    return [int(x) for x in Path(path).read_text().split()] if Path(path).exists() else []


class TestLedgerKillGroup(PlanBase):
    """F1: a helper timeout kills the helper's whole process group, beacon's verify child included."""

    def propose_env(self, sleep, **more):
        pidfile = self.tmp / "child.pids"
        env = dict(SLOW_PROPOSE, FAKE_PROPOSE_SLEEP=str(sleep), FAKE_CHILD_PIDFILE=str(pidfile), **more)
        return env, pidfile

    def test_ledger_kill_group_timeout_kills_the_verify_child(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, pidfile = self.propose_env(30)
        t0 = []
        with mock.patch.dict(os.environ, env), self.assertRaises(ledgerio.LedgerOpError) as cm, \
                gate(pidfile, 2, opened=lambda: t0.append(time.time())):
            ledgerio.call(sys.executable, FAKE_HOME, t.data["beacon_run"], "propose", task=t.id, problem="P1",
                          candidate="x", evidence=[1])
        self.assertLess(time.time() - t0[0], 10)        # the 1.5 s limit and the kill, never the verify's 30 s
        self.assertIn("timed out after 1.5 s", str(cm.exception))
        pids = _pids(pidfile)
        self.assertEqual(len(pids), 2, pids)        # the verify shell and its own child `sleep 30`
        for pid in pids:
            self.assertTrue(_gone(pid), f"verify child {pid} still running after the helper timeout")

    def test_ledger_kill_group_cli_propose_leaves_no_child(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, pidfile = self.propose_env(30)
        env.update(gate_env(pidfile, 2, str(ROOT)))
        p = self.cc("plan", "propose", t.id, "P1", "x", "--evidence", "1", check=False, extra_env=env)
        self.assertNotEqual(p.returncode, 0)
        pids = _pids(pidfile)
        self.assertEqual(len(pids), 2, pids)
        for pid in pids:
            self.assertTrue(_gone(pid), f"verify child {pid} survived `ccbridge plan propose`")

    def test_ledger_kill_group_on_interrupt(self):
        """Ctrl-C (or any other exception) while the helper runs: the group is killed too, then re-raised."""
        t = self.new_plan("--set", "verify_timeout=100")
        env, pidfile = self.propose_env(30)
        real = subprocess.Popen.communicate
        calls = []

        def communicate(proc, *a, **kw):
            calls.append(1)
            if len(calls) == 1:              # the wait for the helper: interrupt it once the verify runs
                end = time.time() + 10
                while len(_pids(pidfile)) < 2 and time.time() < end:
                    time.sleep(0.05)
                raise KeyboardInterrupt
            return real(proc, *a, **kw)      # the reap after the kill

        with mock.patch.dict(os.environ, env), mock.patch.object(subprocess.Popen, "communicate", communicate), \
                self.assertRaises(KeyboardInterrupt):
            ledgerio.call(sys.executable, FAKE_HOME, t.data["beacon_run"], "propose", timeout=60, problem="P1",
                          candidate="x", evidence=[1])      # explicit timeout: no config read before it
        pids = _pids(pidfile)
        self.assertEqual(len(pids), 2, pids)
        for pid in pids:
            self.assertTrue(_gone(pid), f"verify child {pid} survived an interrupted propose")

    def slow_python(self, delay):
        """beacon's python on a loaded machine: each helper start takes `delay` s longer."""
        sp = self.tmp / "slow-python"
        sp.write_text(f'#!/bin/sh\nsleep {delay}\nexec "{sys.executable}" "$@"\n')
        sp.chmod(0o755)
        return str(sp)

    def test_load_robust_propose_timeout_slow_helper_start(self):
        # 1.2 s per helper start: the config read alone outlasted the old 1 s short limit (fallback 100 s limit) and
        # the 1.5 s propose limit ran out before the verify child existed
        t = self.new_plan("--set", "verify_timeout=1")
        env, pidfile = self.propose_env(30)
        with mock.patch.dict(os.environ, env), self.assertRaises(ledgerio.LedgerOpError) as cm, gate(pidfile, 2):
            ledgerio.call(self.slow_python(1.2), FAKE_HOME, t.data["beacon_run"], "propose", task=t.id,
                          problem="P1", candidate="x", evidence=[1])
        self.assertIn("timed out after 1.5 s", str(cm.exception))
        pids = _pids(pidfile)
        self.assertEqual(len(pids), 2, pids)
        for pid in pids:
            self.assertTrue(_gone(pid), f"verify child {pid} still running after the helper timeout")

    def test_load_robust_cli_propose_timeout_slow_helper_start(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, _ = self.timed_out_propose_env(5)
        env["CCBRIDGE_BEACON_PYTHON"] = self.slow_python(1.2)
        p = self.cc("plan", "propose", t.id, "P1", "cand", "--evidence", "1", check=False, extra_env=env)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("ledger op 'propose' timed out after 1.5 s", p.stderr)
        prob = self.ledger(t)["problems"][0]
        self.assertEqual((prob["status"], prob["candidate"]), ("pending_verification", "cand"))

    def test_ledger_kill_group_normal_path_unchanged(self):
        """A propose that finishes in time returns beacon's result as before; its verify child has exited."""
        t = self.new_plan("--set", "verify_timeout=5")
        env, pidfile = self.propose_env(0.3, FAKE_VERIFY="pass")
        with mock.patch.dict(os.environ, env):
            r = ledgerio.call(sys.executable, FAKE_HOME, t.data["beacon_run"], "propose", problem="P1",
                              candidate="x", evidence=[1])
            nid = ledgerio.call(sys.executable, FAKE_HOME, t.data["beacon_run"], "add", parent="P1", title="next")
        self.assertEqual(r["status"], "done")
        self.assertEqual(nid, "P1.S2")
        self.assertEqual(self.ledger(t)["problems"][0]["status"], "done")
        for pid in _pids(pidfile):
            self.assertTrue(_gone(pid, within=1))


class TestPlanAdopt(PlanBase):
    """F2: `plan new --run <existing>` applies the user's --set to the run; the plan default only when unset."""

    def make_run(self, config):
        run = self.tmp / "runs" / "adopted"
        sys.path.insert(0, FAKE_HOME)
        try:
            from beacon import ledger as fake_ledger
        finally:
            sys.path.remove(FAKE_HOME)
        fake_ledger.create(str(run), ["x"], config)
        return run

    def adopt(self, run, *more):
        p = self.cc("plan", "new", "--title", "adopted", "--run", str(run), "--workdir", str(self.repo), *more)
        return tasks.resolve(), p.stdout

    def test_plan_adopt_user_set_reaches_the_run(self):
        run = self.make_run({})
        t, out = self.adopt(run, "--set", "verify_timeout=900")
        self.assertEqual(self.ledger(t)["config"]["verify_timeout"], 900)
        self.assertIn("verify_timeout=900 (your --set)", out)
        self.assertNotIn("plan default", out)
        self.assertIn("verify_timeout=900", t.read("decisions.md"))
        self.assertEqual(self.ledger(t)["events"][-1]["actor"], "orchestrator")
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in FAST:
                os.environ.pop(k, None)
            self.assertEqual(ledgerio.op_timeout(sys.executable, FAKE_HOME, str(run), "propose"), (960.0, 900.0))

    def test_plan_adopt_default_only_when_the_run_has_none(self):
        run = self.make_run({})
        t, out = self.adopt(run)
        self.assertEqual(self.ledger(t)["config"]["verify_timeout"], 600)
        self.assertIn("verify_timeout=600 (plan default: the run had none)", out)
        run2 = self.make_run({"verify_timeout": 50})
        t2, out2 = self.adopt(run2)
        self.assertEqual(self.ledger(t2)["config"]["verify_timeout"], 50)
        self.assertIn("run config kept: verify_timeout 50", out2)

    def test_plan_adopt_bad_key_is_refused_by_beacon(self):
        run = self.make_run({})
        p = self.cc("plan", "new", "--title", "adopted", "--run", str(run), "--set", "no_such_key=1", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("unknown config key 'no_such_key'", p.stderr)
        self.assertEqual(tasks.resolve().data["status"], "failed_to_start")


class TestConfigCmd(PlanBase):
    """F4: `ccbridge config <task> [KEY=VALUE ...]` shows / changes a task's or plan's beacon run config."""

    def test_config_cmd_shows_the_runs_config(self):
        t = self.new_plan()
        p = self.cc("config", t.id)
        self.assertIn(f"# beacon run {t.data['beacon_run']} ({t.id})", p.stdout)
        self.assertIn('"verify_timeout": "600"', p.stdout)

    def test_config_cmd_sets_as_orchestrator_and_logs(self):
        t = self.new_plan()
        p = self.cc("config", t.id, "verify_timeout=900", "--why", "the suites take 12 minutes")
        self.assertIn("set verify_timeout=900", p.stdout)
        led = self.ledger(t)
        self.assertEqual(led["config"]["verify_timeout"], 900)
        self.assertEqual(led["events"][-1], {"actor": "orchestrator", "type": "config"})
        dec = t.read("decisions.md")
        self.assertIn("config " + t.id, dec)
        self.assertIn("verify_timeout=900", dec)
        self.assertIn("the suites take 12 minutes", dec)

    def test_config_cmd_shows_beacons_validation_error(self):
        t = self.new_plan()
        p = self.cc("config", t.id, "problem_approval=sometimes", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("problem_approval must be one of", p.stderr)
        p = self.cc("config", t.id, "no_such_key=1", check=False)
        self.assertIn("unknown config key 'no_such_key'", p.stderr)

    def test_config_cmd_works_for_tasks(self):
        t, _ = self.new_task()
        self.cc("config", t.id, "verify_timeout=300")
        self.assertEqual(self.ledger(t)["config"]["verify_timeout"], 300)

    def test_load_robust_config_cmd_while_the_job_writes_the_ledger(self):
        # a loaded machine: `config` lands while the task's (fake) beacon is between its ledger read and its write;
        # like beacon's sqlite transaction, the fake ledger's lock keeps the config (it used to be overwritten)
        hold = self.tmp / "tx-hold"
        t, _ = self.new_task(extra_env={"FAKE_BEACON_TX_HOLD": str(hold)})
        inside = Path(f"{hold}.inside")
        deadline = time.time() + 60
        while not inside.exists() and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(inside.exists(), "the job never reached its ledger write")
        p = subprocess.Popen([*DETACH, sys.executable, "-m", "ccbridge", "config", t.id, "verify_timeout=300"], env=self.env,
                             cwd=str(self.tmp), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            p.wait(timeout=1)                       # a config that does not wait for the writer is done by now
        except subprocess.TimeoutExpired:
            pass
        hold.write_text("go\n")
        out, _ = p.communicate(timeout=120)
        self.assertEqual(p.returncode, 0, out)
        self.cc("wait", t.last_job.id, "--timeout", "120", "--interval", "0.1", check=False)
        led = self.ledger(t)
        self.assertEqual(led["config"].get("verify_timeout"), 300, led["config"])
        self.assertEqual({p["status"] for p in led["problems"]}, {"done"})     # and the job's own write is kept

    def test_config_cmd_ccbridge_file_unchanged(self):
        p = self.cc("config", "max_parallel=7")          # KEY=VALUE first: ccbridge's own file, as before
        self.assertIn("updated", p.stdout)
        self.assertIn('"max_parallel": 7', self.cc("config").stdout)
        p = self.cc("config", "no_such=1", check=False)
        self.assertIn("KEY=VALUE with KEY one of", p.stderr)

    def test_config_cmd_refused_inside_a_worker(self):
        t = self.new_plan()
        p = self.cc("config", t.id, "verify_timeout=5", check=False, extra_env={"BEACON_RUN": "x"})
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(self.ledger(t)["config"]["verify_timeout"], "600")


class TestLedgerTimeoutAdvice(PlanBase):
    """F4: a propose timeout's advice can be followed: `ccbridge config`, pending_verification, `ccbridge verify`."""

    def test_ledger_timeout_advice_names_real_commands(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, _ = self.timed_out_propose_env(5)
        p = self.cc("plan", "propose", t.id, "P1", "both suites pass", "--evidence", "1", check=False, extra_env=env)
        err = p.stderr
        self.assertIn(f"ccbridge config {t.id} verify_timeout=<seconds>", err)
        self.assertIn(f"ccbridge verify {t.id} P1 --accept", err)
        self.assertIn("probably left pending_verification", err)
        self.assertIn("may still have been running", err)
        self.assertNotIn("--set verify_timeout", err)
        self.assertNotIn("locked ledger", err)
        # the advice works: raise the limit with the named command, propose again (beacon allows it while pending)
        self.cc("config", t.id, "verify_timeout=10")
        p = self.cc("plan", "propose", t.id, "P1", "both suites pass", "--evidence", "1", check=False,
                    extra_env=dict(SLOW_PROPOSE, FAKE_PROPOSE_SLEEP="0.2", FAKE_VERIFY="pass"))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("P1: done", p.stdout)

    def test_ledger_timeout_advice_forced_timeout_mentions_the_verify(self):
        t = self.new_plan("--set", "verify_timeout=100")
        with mock.patch.dict(os.environ, {"FAKE_PROPOSE_SLEEP": "5"}), \
                self.assertRaises(ledgerio.LedgerOpError) as cm:
            ledgerio.call(sys.executable, FAKE_HOME, t.data["beacon_run"], "propose", timeout=0.5, task=t.id,
                          problem="P1", candidate="x", evidence=[1])
        m = str(cm.exception)
        self.assertIn("timed out after 0.5 s (a limit set by the caller)", m)
        self.assertIn("may still have been running", m)
        self.assertIn("pending_verification", m)
        self.assertIn(f"ccbridge config {t.id} verify_timeout=", m)
        self.assertNotIn("locked ledger", m)

    def test_ledger_timeout_advice_verify_accepts_the_pending_candidate(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, _ = self.timed_out_propose_env(5)
        self.cc("plan", "propose", t.id, "P1", "x", "--evidence", "1", check=False, extra_env=env)
        self.cc("verify", t.id, "P1", "--accept", "--why", "ran the suites myself: 105 passed")
        self.assertEqual(self.ledger(t)["problems"][0]["status"], "done")


LABHAND = Path(os.path.expanduser(plugin_checkouts.real_siblings().locate("~/labhand")))


class TestLedgerTimeoutPending(PlanBase):
    """F3: beacon records the candidate pending_verification before it runs the verify, so a killed propose leaves
    it pending; the fake follows that order, and one test runs a real propose through ~/labhand's beacon."""

    def test_ledger_timeout_pending_fake_order(self):
        t = self.new_plan("--set", "verify_timeout=1")
        env, _ = self.timed_out_propose_env(5)
        p = self.cc("plan", "propose", t.id, "P1", "cand", "--evidence", "1", check=False, extra_env=env)
        self.assertNotEqual(p.returncode, 0)
        prob = self.ledger(t)["problems"][0]
        self.assertEqual((prob["status"], prob["candidate"]), ("pending_verification", "cand"))

    @unittest.skipUnless((LABHAND / "beacon" / "ledger.py").exists(),
                         box_hides.why(f"needs the real beacon checkout at {LABHAND} (not present on this machine)"))
    def test_ledger_timeout_pending_real_beacon(self):
        run, wd = self.tmp / "realrun", self.tmp / "realwd"
        wd.mkdir()
        pidfile = self.tmp / "real.pids"
        cmd = f'echo $$ >> {pidfile}; sleep 30 & echo $! >> {pidfile}; wait'
        make = ("import json, sys\nfrom beacon.ledger import Ledger\na = json.loads(sys.argv[1])\n"
                "Ledger.create(a['run'], 'real', [{'title': 'slow verify problem', 'verify_cmd': a['cmd']}],"
                " config={}, workdir=a['wd']).close()\n")
        subprocess.run([sys.executable, "-c", make, json.dumps({"run": str(run), "cmd": cmd, "wd": str(wd)})],
                       env=dict(os.environ, PYTHONPATH=str(LABHAND)), check=True, capture_output=True, text=True)
        call = lambda op, **kw: ledgerio.call(sys.executable, str(LABHAND), str(run), op, **kw)  # noqa: E731
        nid = call("add", parent="P1", title="did it")
        nid = nid.get("id") if isinstance(nid, dict) else nid
        eid = call("evidence", node=nid, summary="it ran", content="real output")["id"]
        with mock.patch.dict(os.environ, {"CCBRIDGE_LEDGER_VERIFY_MARGIN": "1"}):
            with self.assertRaises(ledgerio.LedgerOpError) as cm:      # verify_timeout 100 s: forced 2 s limit
                call("propose", timeout=2, task="tX", problem="P1", candidate="cand", evidence=[eid])
        m = str(cm.exception)
        self.assertIn("ledger op 'propose' timed out after 2 s", m)
        self.assertIn("may still have been running", m)
        st = call("state")
        self.assertEqual([p["status"] for p in st["problems"] if p["id"] == "P1"], ["pending_verification"])
        pids = _pids(pidfile)
        self.assertEqual(len(pids), 2, pids)            # beacon's verify shell and its `sleep 30`
        for pid in pids:
            self.assertTrue(_gone(pid), f"real beacon's verify child {pid} survived the helper timeout")


class TestGatePassesPs(unittest.TestCase):
    def test_gate_never_holds_a_big_ps(self):
        """refuse_inside_worker's `ps -A -ww` (~100 KB on a busy Mac) under an armed gate whose event never comes:
        the gate's poll did not read the pipe, so ps blocked on write and every CLI propose cost the gate's 120 s."""
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            ps = os.path.join(d, "ps")
            with open(ps, "w") as f:
                f.write(f"#!{sys.executable}\nimport sys\nsys.stdout.write('x' * 200000)\n")
            os.chmod(ps, 0o755)
            t0 = time.monotonic()
            with gate(os.path.join(d, "never"), 1):
                p = subprocess.run([ps], capture_output=True, text=True, timeout=60)
            self.assertEqual(len(p.stdout), 200000)
            self.assertLess(time.monotonic() - t0, 30)


if __name__ == "__main__":
    unittest.main()

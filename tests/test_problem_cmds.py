# -*- coding: utf-8 -*-
"""`ccbridge problem add` / `ccbridge problem set-verify`: the orchestrator turns a review round's findings into
new problems with verify commands that fail on the current code (a verify that already passes cannot tell done
from not done). Against the fake beacon; the verify pre-check runs for real through /bin/sh."""
import json
import os
import subprocess
import sys
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import box_hides  # noqa: E402
from test_ledger_timeout import LABHAND, PlanBase, _gone  # noqa: E402
from test_tasks import git  # noqa: E402

from ccbridge import ledgerio, tasks  # noqa: E402
from test_ccbridge import ROOT  # noqa: E402
from timing_gate.sitecustomize import gate, gate_env  # noqa: E402

WORKER_VAR = "BEACON_" + "RUN"      # set inside a beacon worker session

RAT = "found by the independent review of round 1"


class ProblemBase(PlanBase):
    def settled_task(self, *more, extra_env=None):
        """A task whose first job has ended (the fake worker writes the ledger while it runs)."""
        t, _ = self.new_task(None, extra_env, *more)
        self.assertIn("all problems settled", self.tick(extra_env=extra_env).stdout)
        return t

    def add(self, t, title, *more, check=False, extra_env=None):
        return self.cc("problem", "add", t.id, title, "--rationale", RAT, *more, check=check, extra_env=extra_env)

    def events(self, t):
        return self.ledger(t)["events"]

    def prob(self, t, pid):
        return next(p for p in self.ledger(t)["problems"] if p["id"] == pid)


class TestProblemAdd(ProblemBase):
    def test_orch_problem_add_task_human_approval_accepts_and_sets_verify(self):
        t = self.settled_task()
        self.assertEqual(self.ledger(t)["config"].get("problem_approval"), "human")
        n = len(self.events(t))
        p = self.add(t, "the parser keeps blank lines", "--verify", "test -f fixed.txt", "--why", "review R1 #2")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("added P2 [todo] (accepted at once: the run has problem_approval=human)", p.stdout)
        self.assertIn("verify: test -f fixed.txt", p.stdout)
        self.assertIn(f"verify checked in {t.data['workdir']}: exit 1", p.stdout)
        self.assertIn("fails on the current code, as it should", p.stdout)
        self.assertIn(f"ccbridge task continue {t.id} --note", p.stdout)
        p2 = self.prob(t, "P2")
        self.assertEqual((p2["status"], p2["verify_cmd"], p2["source"]), ("todo", "test -f fixed.txt", "orchestrator"))
        self.assertEqual(self.events(t)[n:], [{"actor": "orchestrator", "type": "propose_problem"},
                                              {"actor": "orchestrator", "type": "accept_problem"},
                                              {"actor": "orchestrator", "type": "set_verify"}])
        dec = t.read("decisions.md")
        self.assertIn("problem add P2", dec)
        self.assertIn("the parser keeps blank lines", dec)
        self.assertIn("Verify: test -f fixed.txt", dec)
        self.assertIn("Why: review R1 #2", dec)

    def test_orch_problem_add_refuses_a_verify_that_passes(self):
        t = self.settled_task()
        n, dec = len(self.events(t)), t.read("decisions.md")
        p = self.add(t, "the parser keeps blank lines", "--verify", "true", "--why", "review R1 #2")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("this verify already passes on the current code", p.stderr)
        self.assertIn("it cannot tell done from not done; pass --allow-passing if that is intended", p.stderr)
        self.assertIn(f"exit 0 in {t.data['workdir']}", p.stderr)
        self.assertEqual(len(self.ledger(t)["problems"]), 1)          # nothing added
        self.assertEqual(len(self.events(t)), n)
        self.assertEqual(t.read("decisions.md"), dec)

    def test_orch_problem_add_allow_passing(self):
        t = self.settled_task()
        p = self.add(t, "the parser keeps blank lines", "--verify", "true", "--allow-passing", "--why", "a guard")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("exit 0, it already passes on the current code (--allow-passing)", p.stdout)
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], "true")

    def test_orch_problem_add_runs_in_the_worktree_through_the_shell(self):
        (self.repo / "dirty.txt").write_text("Ve's\n")             # a dirty checkout: the task gets a worktree
        t = self.settled_task()
        wd = t.data["workdir"]
        self.assertTrue(t.data["worktree"])
        self.assertNotEqual(os.path.realpath(wd), os.path.realpath(self.repo))
        Path(wd, "marker.txt").write_text("not yet\n")
        out = self.tmp / "pwd.txt"
        # quotes, $(...) and a pipe reach sh unchanged; the candidate variable is set (empty)
        cmd = (f"pwd -P > '{out}'; echo \"cand=[${{BEACON_CANDIDATE-unset}}]\" >> '{out}'; "
               "test \"$(cat marker.txt | tr -d '\\n')\" = 'it works'")
        p = self.add(t, "the marker says it works", "--verify", cmd, "--why", "review R1 #1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(out.read_text().splitlines(), [os.path.realpath(wd), "cand=[]"])
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], cmd)
        Path(wd, "marker.txt").write_text("it works\n")               # now the same command passes
        p = self.cc("problem", "set-verify", t.id, "P2", cmd, "--why", "same", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("already passes", p.stderr)
        self.assertNotIn("dirty.txt", git("status", "--porcelain", cwd=wd))

    def test_orch_problem_add_timeout_counts_as_not_passing_and_kills_the_group(self):
        t = self.settled_task()
        self.cc("config", t.id, "verify_timeout=1", "--why", "test")
        pidfile = self.tmp / "child.pid"
        t0 = time.time()
        p = self.add(t, "the slow suite passes", "--verify", f"sleep 30 & echo $! > '{pidfile}'; wait; false",
                     "--why", "review R1 #3", extra_env=gate_env(pidfile, 1, str(ROOT)))   # 1 s from the child
        self.assertLess(time.time() - t0, 20)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"verify checked in {t.data['workdir']}: did not finish within 1 s", p.stdout)
        self.assertIn("process group was killed", p.stdout)
        self.assertIn(f"ccbridge config {t.id} verify_timeout=", p.stdout)
        self.assertTrue(_gone(int(pidfile.read_text())), "the verify's child survived the timeout")
        self.assertEqual(self.prob(t, "P2")["status"], "todo")

    def test_load_robust_problem_add_timeout_slow_verify_start(self):
        # a loaded machine: the verify's shell needs 1.5 s before it starts its child, past the 1 s verify_timeout
        t = self.settled_task()
        self.cc("config", t.id, "verify_timeout=1", "--why", "test")
        pidfile = self.tmp / "child.pid"
        p = self.add(t, "the slow suite passes", "--verify", f"sleep 1.5; sleep 30 & echo $! > '{pidfile}'; wait; false",
                     "--why", "review R1 #3", extra_env=gate_env(pidfile, 1, str(ROOT)))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("did not finish within 1 s", p.stdout)
        self.assertTrue(_gone(int(pidfile.read_text())), "the verify's child survived the timeout")

    def test_orch_problem_add_plan_auto_approval(self):
        t = self.new_plan("--set", "problem_approval=auto")
        n = len(self.events(t))
        p = self.cc("problem", "add", t.id, "the second suite passes", "--rationale", RAT, "--verify",
                    "test -f suite2.ok", "--why", "plan: a second suite")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("added P2 [todo]: the second suite passes", p.stdout)
        self.assertNotIn("accepted at once", p.stdout)
        self.assertNotIn("task continue", p.stdout)
        self.assertIn(f"verify checked in {self.repo}", p.stdout)        # the plan's workdir
        self.assertEqual(self.events(t)[n:], [{"actor": "orchestrator", "type": "propose_problem"},
                                              {"actor": "orchestrator", "type": "set_verify"}])
        self.assertIn("problem add P2", t.read("decisions.md"))

    def test_orch_problem_add_plan_human_approval(self):
        t = self.new_plan()                                            # plans default to problem_approval=human
        p = self.cc("problem", "add", t.id, "the second suite passes", "--rationale", RAT, "--verify", "false",
                    "--why", "plan: a second suite")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("accepted at once", p.stdout)
        self.assertEqual((self.prob(t, "P2")["status"], self.prob(t, "P2")["verify_cmd"]), ("todo", "false"))

    def test_orch_problem_add_without_verify(self):
        t = self.settled_task()
        p = self.add(t, "the docs name the command", "--why", "review R1 #4")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("verify: (none)", p.stdout)
        self.assertNotIn("set_verify", [e["type"] for e in self.events(t)])
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], None)

    def test_orch_problem_add_partial_failure_beacon_refuses_the_verify(self):
        t = self.settled_task()
        p = self.add(t, "the parser keeps blank lines", "--verify", "test -f 'a b.txt'", "--why", "review",
                     extra_env={"FAKE_SET_VERIFY_REFUSE": "ledger locked"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("P2 was added but set_verify failed: ledger locked", p.stderr)
        self.assertIn("Now: P2 exists (todo, verify (none)).", p.stderr)
        self.assertIn(f"To finish it: ccbridge problem set-verify {t.id} P2 'test -f '\"'\"'a b.txt'\"'\"'' --why",
                      p.stderr)
        self.assertEqual((self.prob(t, "P2")["status"], self.prob(t, "P2")["verify_cmd"]), ("todo", None))
        self.assertIn("FAILED at set_verify: ledger locked", t.read("decisions.md"))
        # the printed command finishes it
        p = self.cc("problem", "set-verify", t.id, "P2", "test -f 'a b.txt'", "--why", "finish")
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], "test -f 'a b.txt'")

    def test_orch_problem_add_partial_failure_helper_dies(self):
        t = self.settled_task()
        p = self.add(t, "the parser keeps blank lines", "--verify", "false", "--why", "review",
                     extra_env={"FAKE_SET_VERIFY_EXIT": "1"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("ledger op 'add_problem': beacon's helper failed", p.stderr)
        self.assertIn("Now: P2 exists (todo, verify (none)).", p.stderr)
        self.assertIn(f"To finish it: ccbridge problem set-verify {t.id} P2 false --why", p.stderr)
        self.assertIn("problem add (partial) P2", t.read("decisions.md"))

    def test_orch_problem_add_refused_inside_a_worker(self):
        t = self.settled_task()
        n = len(self.events(t))
        marker = self.tmp / "ran.txt"
        for var in (WORKER_VAR, "CLAUDECODE"):
            p = self.add(t, "the parser keeps blank lines", "--verify", f"touch '{marker}'; false", "--why", "x",
                         extra_env={var: "1"})
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(f"refused: {var} is set", p.stderr)
        self.assertFalse(marker.exists())                              # the verify never ran
        self.assertEqual(len(self.events(t)), n)

    def test_orch_problem_add_duplicate_and_bad_input_add_nothing(self):
        t = self.settled_task()
        n = len(self.events(t))
        marker = self.tmp / "ran.txt"
        p = self.add(t, "P1  Write work.txt", "--verify", f"touch '{marker}'; false", "--why", "dup")
        self.assertIn("refused: P1 is already that problem", p.stderr)
        p = self.add(t, "short", "--why", "x")
        self.assertIn("at least 8 characters", p.stderr)
        p = self.cc("problem", "add", t.id, "a long enough title", "--rationale", "no", "--why", "x", check=False)
        self.assertIn("--rationale must say why", p.stderr)
        p = self.add(t, "a long enough title", "--verify", "  ", "--why", "x")
        self.assertIn("the verify command is empty", p.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(len(self.events(t)), n)


class TestRealBeacon(ProblemBase):
    """The helper ops against beacon's real Ledger (~/labhand's checkout, read only; the run lives in /tmp)."""

    @unittest.skipUnless((LABHAND / "beacon" / "ledger.py").exists(),
                         box_hides.why(f"needs the real beacon checkout at {LABHAND} (not present on this machine)"))
    def test_orch_problem_add_real_beacon_ops(self):
        for approval in ("human", "auto"):
            run, wd = self.tmp / f"run-{approval}", self.tmp / f"wd-{approval}"
            wd.mkdir()
            make = ("import json, sys\nfrom beacon.ledger import Ledger\na = json.loads(sys.argv[1])\n"
                    "Ledger.create(a['run'], 'real', [{'title': 'the first problem'}],"
                    " config={'problem_approval': a['ap']}, workdir=a['wd']).close()\n")
            subprocess.run([sys.executable, "-c", make, json.dumps({"run": str(run), "wd": str(wd), "ap": approval})],
                           env=dict(os.environ, PYTHONPATH=str(LABHAND)), check=True, capture_output=True, text=True)
            call = lambda op, **kw: ledgerio.call(sys.executable, str(LABHAND), str(run), op, **kw)  # noqa: E731
            r = call("add_problem", title="the parser keeps blank lines", rationale=RAT, verify="test -f x.ok",
                     note="added by the orchestrator: review")
            self.assertEqual((r["id"], r["status"], r["proposed"], r["verify_cmd"], r["failed_step"]),
                             ("P2", "todo", approval == "human", "test -f x.ok", None))
            p2 = next(p for p in call("state")["problems"] if p["id"] == "P2")
            self.assertEqual((p2["status"], p2["verify_cmd"], p2["source"]), ("todo", "test -f x.ok", "orchestrator"))
            self.assertEqual(call("set_verify", problem="P2", verify="test -f y.ok")["id"], "P2")
            self.assertEqual(next(p for p in call("state")["problems"] if p["id"] == "P2")["verify_cmd"], "test -f y.ok")
            with self.assertRaises(ledgerio.LedgerOpError) as cm:          # beacon's own refusal
                call("set_verify", problem="P9", verify="false")
            self.assertIn("P9", str(cm.exception))
            with self.assertRaises(ledgerio.LedgerOpError) as cm:
                call("add_problem", title="the parser keeps blank lines", rationale=RAT, verify="")
            self.assertIn("already that problem", str(cm.exception))


class TestSetVerify(ProblemBase):
    def test_orch_set_verify_replaces_and_logs(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--verify", "test -f one.txt", "--why", "r1", check=True)
        n = len(self.events(t))
        p = self.cc("problem", "set-verify", t.id, "P2", "test -f two.txt", "--why", "r2: the first was too weak")
        self.assertIn(f"verify checked in {t.data['workdir']}: exit 1", p.stdout)
        self.assertIn("P2 verify set (was test -f one.txt)", p.stdout)
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], "test -f two.txt")
        self.assertEqual(self.events(t)[n:], [{"actor": "orchestrator", "type": "set_verify"}])
        dec = t.read("decisions.md")
        self.assertIn("set verify P2", dec)
        self.assertIn("Old verify: test -f one.txt\nNew verify: test -f two.txt", dec)
        self.assertIn("Why: r2: the first was too weak", dec)

    def test_orch_set_verify_refuses_a_passing_verify_unless_allowed(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--why", "r1", check=True)
        n, dec = len(self.events(t)), t.read("decisions.md")
        p = self.cc("problem", "set-verify", t.id, "P2", "true", "--why", "r2", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("this verify already passes on the current code", p.stderr)
        self.assertEqual((len(self.events(t)), t.read("decisions.md")), (n, dec))
        self.assertIsNone(self.prob(t, "P2")["verify_cmd"])
        p = self.cc("problem", "set-verify", t.id, "P2", "true", "--allow-passing", "--why", "a guard")
        self.assertIn("--allow-passing", p.stdout)
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], "true")

    def test_orch_set_verify_unknown_problem(self):
        t = self.settled_task()
        marker = self.tmp / "ran.txt"
        p = self.cc("problem", "set-verify", t.id, "P9", f"touch '{marker}'; false", "--why", "x", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(f"task {t.id} has no problem P9", p.stderr)
        self.assertFalse(marker.exists())                              # refused before the verify ran

    def test_orch_set_verify_beacon_refusal_shown(self):
        t = self.settled_task()
        dec = t.read("decisions.md")
        self.add(t, "the parser keeps blank lines", "--why", "r1", check=True)
        p = self.cc("problem", "set-verify", t.id, "P2", "false", "--why", "x", check=False,
                    extra_env={"FAKE_SET_VERIFY_REFUSE": "only the human can change a verify command"})
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("set_verify refused: only the human can change a verify command", p.stderr)
        self.assertIn("P2's verify is unchanged ((none))", p.stderr)
        self.assertNotIn("set verify", t.read("decisions.md").replace(dec, ""))
        self.assertIsNone(self.prob(t, "P2")["verify_cmd"])

    def test_orch_set_verify_refused_inside_a_worker(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--why", "r1", check=True)
        marker = self.tmp / "ran.txt"
        for var in (WORKER_VAR, "BEACON_WATCHDOG", "CLAUDECODE"):
            p = self.cc("problem", "set-verify", t.id, "P2", f"touch '{marker}'; false", "--why", "x", check=False,
                        extra_env={var: "1"})
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(f"refused: {var} is set", p.stderr)
        self.assertFalse(marker.exists())
        self.assertIsNone(self.prob(t, "P2")["verify_cmd"])

    def test_orch_set_verify_timeout_reported(self):
        t = self.settled_task()
        self.add(t, "the parser keeps blank lines", "--why", "r1", check=True)
        self.cc("config", t.id, "verify_timeout=1", "--why", "test")
        p = self.cc("problem", "set-verify", t.id, "P2", "sleep 30", "--why", "slow")
        self.assertIn("did not finish within 1 s", p.stdout)
        self.assertEqual(self.prob(t, "P2")["verify_cmd"], "sleep 30")

    def test_orch_set_verify_plan(self):
        t = self.new_plan()
        p = self.cc("problem", "set-verify", t.id, "P1", "test -f suites.ok", "--why", "the plan's own check")
        self.assertIn(f"verify checked in {self.repo}", p.stdout)
        self.assertEqual(self.prob(t, "P1")["verify_cmd"], "test -f suites.ok")
        self.assertIn("set verify P1", t.read("decisions.md"))


TESTS = Path(__file__).resolve().parent
ROOT = str(TESTS.parent)
FAKE_HOME = str(TESTS / "fake_beacon")


def _fake_ledger():
    """The fake beacon's ledger module, in-process (to create a run the way an adopted one was made)."""
    sys.path.insert(0, FAKE_HOME)
    try:
        from beacon import ledger
    finally:
        sys.path.pop(0)
    return ledger


def _env_file(path):
    """`env` output -> dict (values without newlines in these tests)."""
    return dict(ln.partition("=")[::2] for ln in Path(path).read_text().splitlines() if "=" in ln)


class TestCheckRound2(ProblemBase):
    """Round 2 (review W13): the pre-check runs where (F1) and with the environment (F2) beacon's verify gets;
    refusals that need no verify run come first (F3, F4); a timeout keeps the output's tail."""

    # --- F1: the directory -------------------------------------------------------------------------------
    def adopt(self, workdir):
        run = self.tmp / "runs" / "adopted"
        _fake_ledger().create(str(run), ["the first problem"], {"problem_approval": "auto"},
                              workdir=str(workdir) if workdir else None)
        before = {t.id for t in tasks.all_tasks()}
        self.cc("plan", "new", "--title", "adopted plan", "--run", str(run))      # cwd = self.tmp, no --workdir
        return self.only_new_task(before), run

    def test_orch_check_dir_adopted_plan_runs_in_the_runs_workdir(self):
        beacon_wd = self.tmp / "beacon-workdir"           # where the run was initialised (beacon init --workdir)
        beacon_wd.mkdir()
        (beacon_wd / "fixed.ok").write_text("x")          # the fix is there: `test -f fixed.ok` passes in beacon_wd
        t, _run = self.adopt(beacon_wd)
        self.assertEqual(os.path.realpath(t.data["workdir"]), os.path.realpath(self.tmp))   # ccbridge's own cwd
        p = self.cc("problem", "add", t.id, "the fix file must exist", "--rationale", RAT, "--verify",
                    "test -f fixed.ok", "--why", "F1", check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(f"this verify already passes on the current code (exit 0 in {beacon_wd}", p.stderr)
        self.assertEqual(len(self.ledger(t)["problems"]), 1)              # nothing added
        out = self.tmp / "pwd.txt"
        p = self.cc("problem", "add", t.id, "the fix file must exist", "--rationale", RAT, "--verify",
                    f"pwd -P > '{out}'; test -f missing.ok", "--why", "F1")
        self.assertIn(f"verify checked in {beacon_wd}: exit 1", p.stdout)
        self.assertEqual(out.read_text().strip(), os.path.realpath(beacon_wd))
        p = self.cc("problem", "set-verify", t.id, "P2", "test -f fixed.ok", "--why", "F1", check=False)
        self.assertIn(f"exit 0 in {beacon_wd}", p.stderr)                  # set-verify asks the run too

    def test_orch_check_dir_run_without_workdir_uses_the_run_dir(self):
        t, run = self.adopt(None)                         # beacon's Ledger.workdir(): the run's own directory
        out = self.tmp / "pwd.txt"
        p = self.cc("problem", "set-verify", t.id, "P1", f"pwd -P > '{out}'; false", "--why", "F1")
        self.assertIn(f"verify checked in {run}: exit 1", p.stdout)
        self.assertEqual(out.read_text().strip(), os.path.realpath(run))

    def test_orch_check_dir_task_equals_its_workdir(self):
        """For a checkout task and a worktree task the run's workdir is the task's directory, as before."""
        for dirty in (False, True):
            with self.subTest(worktree=dirty):
                if dirty:
                    (self.repo / "dirty.txt").write_text("Ve's\n")         # a dirty checkout: a worktree task
                t = self.settled_task()
                self.assertEqual(bool(t.data["worktree"]), dirty)
                wd = t.data["workdir"]
                self.assertEqual(self.ledger(t)["workdir"], wd)              # what beacon init recorded
                out = self.tmp / f"pwd-{dirty}.txt"
                p = self.add(t, f"the check runs in the task dir {dirty}", "--verify", f"pwd -P > '{out}'; false",
                             "--why", "F1")
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertIn(f"verify checked in {wd}: exit 1", p.stdout)
                self.assertEqual(out.read_text().strip(), os.path.realpath(wd))
                self.cc("task", "finish", t.id, "--no-commit", "--force")

    # --- F2: the environment -----------------------------------------------------------------------------
    ENV = {"PYTHONPATH": f"{ROOT}{os.pathsep}/opt/keep", "ANTHROPIC_API_KEY": "sk-demo",
           "ANTHROPIC_AUTH_TOKEN": "tok", "BEACON_API_KEY": "bk-demo", "W12_MARK": "kept"}

    def test_orch_check_env_task_is_the_workers(self):
        """A task's verify runs in beacon's MCP server: the worker's environment (runner.child_env: no ccbridge on
        PYTHONPATH, no API key) + beacon watch's BEACON_RUN / BEACON_WATCHDOG + the MCP config's env block."""
        t = self.settled_task()
        out = self.tmp / "env.txt"
        p = self.add(t, "the environment is beacon's", "--verify", f"env > '{out}'; false", "--why", "F2",
                     extra_env=self.ENV)
        self.assertEqual(p.returncode, 0, p.stderr)
        seen = _env_file(out)
        self.assertEqual(seen["PYTHONPATH"], os.path.abspath(FAKE_HOME))     # the MCP config: PYTHONPATH = beacon_home
        self.assertNotIn(ROOT, seen["PYTHONPATH"].split(os.pathsep))
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
            self.assertNotIn(key, seen)                                      # child_env strips them
        self.assertEqual((seen["BEACON_API_KEY"], seen["BEACON_API_KEY_FILE"]), ("", ""))   # ${..:-} of nothing
        self.assertEqual(seen["BEACON_API_URL"], "https://api.anthropic.com/v1/messages")
        self.assertEqual((seen["BEACON_RUN"], seen["BEACON_WATCHDOG"]), (t.data["beacon_run"], "1"))
        self.assertEqual(seen["BEACON_CANDIDATE"], "")
        self.assertEqual(seen["W12_MARK"], "kept")                           # the rest is inherited
        # the same as the worker's own environment, apart from what beacon watch / the MCP config set
        from ccbridge import runner
        with mock.patch.dict(os.environ, dict(self.env, **self.ENV), clear=True):
            worker = runner.child_env()
        added = {"PYTHONPATH", "BEACON_RUN", "BEACON_WATCHDOG", "BEACON_API_KEY", "BEACON_API_KEY_FILE",
                 "BEACON_API_URL", "BEACON_CANDIDATE", "PWD", "SHLVL", "_", "OLDPWD",
                 "CCBRIDGE_KILL_TAG",   # ledgerio.run_check's own kill tag
                 "CCB_ROOM"}            # its folder on the disk (`demo_room`), as the worker's box has one of its own
        self.assertTrue(seen["CCB_ROOM"])
        self.assertEqual({k: v for k, v in seen.items() if k not in added},
                         {k: v for k, v in worker.items() if k not in added and "\n" not in v})
        p = self.add(t, "the api url is passed on", "--verify", f"env > '{out}'; false", "--why", "F2",
                     extra_env={"BEACON_API_URL": "http://127.0.0.1:9/x"})
        self.assertEqual(_env_file(out)["BEACON_API_URL"], "http://127.0.0.1:9/x")

    def test_orch_check_env_plan_is_the_helpers(self):
        """A plan's verify runs inside ledgerio's helper (`plan propose`): ours with PYTHONPATH = beacon_home."""
        t = self.new_plan()
        out = self.tmp / "env.txt"
        p = self.cc("problem", "add", t.id, "the environment is the helper's", "--rationale", RAT, "--verify",
                    f"env > '{out}'; false", "--why", "F2", extra_env=self.ENV)
        self.assertEqual(p.returncode, 0, p.stderr)
        seen = _env_file(out)
        self.assertEqual(seen["PYTHONPATH"], FAKE_HOME)
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "BEACON_API_KEY"):
            self.assertNotIn(key, seen)                              # the helper drops them: no key for repo code
        self.assertEqual(seen["W12_MARK"], "kept")                   # the rest is inherited
        self.assertEqual(seen["BEACON_CANDIDATE"], "")
        self.assertNotIn("BEACON_WATCHDOG", seen)

    @unittest.skipUnless((LABHAND / "beacon" / "ledger.py").exists(),
                         box_hides.why(f"needs the real beacon checkout at {LABHAND} (not present on this machine)"))
    def test_orch_check_env_plan_matches_real_beacons_verify(self):
        """The real beacon runs a plan's verify (ledgerio propose) and ccbridge runs the pre-check: same command,
        same directory, same environment apart from the candidate."""
        from ccbridge import orchestrator
        run, wd = self.tmp / "run-real", self.tmp / "wd-real"
        wd.mkdir()
        cmd = 'env > "env-${BEACON_CANDIDATE:-check}.txt"; pwd -P >> "env-${BEACON_CANDIDATE:-check}.txt"'
        make = ("import json, sys\nfrom beacon.ledger import Ledger\na = json.loads(sys.argv[1])\n"
                "Ledger.create(a['run'], 'real', [{'title': 'the env problem', 'verify_cmd': a['cmd']}],"
                " config={}, workdir=a['wd']).close()\n")
        subprocess.run([sys.executable, "-c", make, json.dumps({"run": str(run), "cmd": cmd, "wd": str(wd)})],
                       env=dict(os.environ, PYTHONPATH=str(LABHAND)), check=True, capture_output=True, text=True)
        with mock.patch.dict(os.environ, self.ENV):
            call = lambda op, **kw: ledgerio.call(sys.executable, str(LABHAND), str(run), op, **kw)  # noqa: E731
            nid = call("add", parent="P1", title="did it")
            nid = nid.get("id") if isinstance(nid, dict) else nid
            eid = call("evidence", node=nid, summary="it ran", content="real output w12")["id"]
            call("propose", problem="P1", candidate="beacon", evidence=[eid])
            cwd, vt = ledgerio.check_context(sys.executable, str(LABHAND), str(run))
            self.assertEqual(cwd, str(wd))
            plan = mock.Mock(data={"mode": "plan", "beacon_run": str(run)})
            env = orchestrator.check_env({"beacon_home": str(LABHAND), "beacon_python": sys.executable}, plan)
            r = ledgerio.run_check(cmd, cwd, vt, env=env)
        self.assertEqual(r["exit"], 0, r)
        theirs, ours = _env_file(wd / "env-beacon.txt"), _env_file(wd / "env-check.txt")
        self.assertEqual(theirs.pop("BEACON_CANDIDATE"), "beacon")
        self.assertEqual(ours.pop("BEACON_CANDIDATE"), "")
        for env_seen in (theirs, ours):
            env_seen.pop("CCBRIDGE_KILL_TAG", None)                      # each op's own kill tag (ledgerio)
            self.assertTrue(env_seen.pop("CCB_ROOM", ""))                # both have a folder, each run its own (`demo_room`)
        self.assertEqual(ours, theirs)
        self.assertEqual((wd / "env-beacon.txt").read_text().splitlines()[-1],
                         (wd / "env-check.txt").read_text().splitlines()[-1])

    # --- F3, F4, the timeout tail --------------------------------------------------------------------------
    def test_orch_check_refusals_settled_problem_before_the_verify(self):
        t = self.settled_task()                                          # P1 is done
        self.add(t, "the parser keeps blank lines", "--why", "r1", check=True)
        data = self.ledger(t)
        next(p for p in data["problems"] if p["id"] == "P2")["status"] = "abandoned"
        (Path(t.data["beacon_run"]) / "ledger.db").write_text(json.dumps(data))
        marker, dec, n = self.tmp / "ran.txt", t.read("decisions.md"), len(self.events(t))
        for pid, status in (("P1", "done"), ("P2", "abandoned")):
            t0 = time.time()
            p = self.cc("problem", "set-verify", t.id, pid, f"sleep 30; touch '{marker}'; false", "--why", "x",
                        check=False)
            self.assertLess(time.time() - t0, 20)       # a verify run would take its 30 s (or the run's 100 s limit)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn(f"set-verify refused: {pid} is {status}; reopen it first (`ccbridge reopen {t.id} {pid}",
                          p.stderr)
            self.assertIn(f"ccbridge problem add {t.id}", p.stderr)
            self.assertIn("the verify was not run", p.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual((t.read("decisions.md"), len(self.events(t))), (dec, n))

    def test_orch_check_refusals_duplicate_by_beacons_title_rule(self):
        t = self.settled_task()
        title = self.prob(t, "P1")["title"]
        variant = "** " + title.upper().replace(" ", "_") + " !!"      # the same title for beacon's _norm_title
        marker, n = self.tmp / "ran.txt", len(self.events(t))
        p = self.add(t, variant, "--verify", f"touch '{marker}'; false", "--why", "dup")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("refused: P1 is already that problem", p.stderr)
        self.assertFalse(marker.exists())                                 # refused before the verify ran
        self.assertEqual(len(self.events(t)), n)
        # the fake beacon mirrors beacon's rule, so the pre-check and beacon agree
        fl = _fake_ledger()
        run = self.tmp / "runs" / "norm"
        fl.create(str(run), ["Write work.txt"], {"problem_approval": "auto"})
        with self.assertRaises(fl.LedgerError):
            fl.Ledger(str(run)).propose_problem("write-work_txt!", RAT, actor="orchestrator")
        self.assertEqual(fl._norm_title("A b-C.d"), "abcd")

    def test_orch_check_refusals_timeout_keeps_the_output_tail(self):
        t = self.settled_task()
        self.cc("config", t.id, "verify_timeout=1", "--why", "test")
        wrote = self.tmp / "wrote"           # the event: the output is written (then the 1 s count starts)
        p = self.add(t, "the slow suite passes", "--verify",
                     f"for i in $(seq 1 40); do echo line-$i; done; echo progress-42; echo x > '{wrote}'; sleep 30",
                     "--why", "tail", extra_env=gate_env(wrote, 1, str(ROOT)))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("did not finish within 1 s", p.stdout)
        self.assertIn("Its output so far:", p.stdout)
        self.assertIn("| progress-42", p.stdout)
        self.assertIn("| line-40", p.stdout)
        self.assertNotIn("| line-5\n", p.stdout)                           # only the tail
        p = self.cc("problem", "set-verify", t.id, "P2", "sleep 30", "--why", "silent")
        self.assertIn("did not finish within 1 s", p.stdout)
        self.assertIn("It wrote no output.", p.stdout)
        before = self.tmp / "before"
        with gate(before, 1):
            r = ledgerio.run_check(f"echo before; echo x > '{before}'; sleep 30", str(self.tmp), 1)
        self.assertEqual((r["timed_out"], r["tail"]), (True, "before"))


if __name__ == "__main__":
    unittest.main()

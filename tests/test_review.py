# -*- coding: utf-8 -*-
"""Problems proposed by workers and reviewed by the orchestrator (problems / accept / reject, approval by
default, the contract), `task continue --note` reaching the worker, trailer de-duplication on finish, and a
`tick --wait` that a task waiting for `task finish` does not cut short. Against the fake beacon."""
import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_tasks import TaskBase, git  # noqa: E402
from test_ccbridge import ROOT  # noqa: E402
from timing_gate.sitecustomize import slow_env  # noqa: E402

from ccbridge import jobs  # noqa: E402

WORKER_VAR = "BEACON_" + "RUN"      # set inside a beacon worker session


class TestProblemReview(TaskBase):
    """Problems a worker proposes wait for the orchestrator: `problems`, `accept`, `reject`, board, tick."""

    def test_problem_review_list_accept_continue_finish(self):
        env = {"FAKE_BEACON_SCENARIO": "propose"}
        t, _ = self.new_task(extra_env=env)
        p = self.tick(extra_env=env)
        self.assertEqual(p.returncode, 0)
        self.assertIn("1 proposed problem(s) to review (P2)", p.stdout)
        self.assertIn("q0 v0 p1", p.stdout)
        self.assertEqual(self.ledger(t)["problems"][1]["status"], "proposed")
        out = self.cc("problems", t.id).stdout
        self.assertIn("P2 proposed by worker: a second bug in the parser", out)
        self.assertIn("rationale: found while fixing P1", out)
        self.assertIn("proposed problem(s) to review", self.cc("questions", t.id).stdout)
        self.assertIn("P2 proposed by worker", self.cc("problems").stdout)     # all open tasks by default
        c = self.cc("task", "continue", t.id, check=False, extra_env=env)
        self.assertEqual(c.returncode, 2)                             # nothing to work on until it is decided
        self.assertIn("proposed problem(s) P2", c.stderr)
        f = self.cc("task", "finish", t.id, check=False)
        self.assertEqual(f.returncode, 2)
        self.assertIn("P2 proposed", f.stderr)
        self.cc("accept", t.id, "P2", "--why", "spec: the parser is in scope")
        led = self.ledger(t)
        self.assertEqual(led["problems"][1]["status"], "todo")
        self.assertEqual(led["events"][-1], {"actor": "orchestrator", "type": "accept_problem"})
        dec = t.read("decisions.md")
        self.assertIn("accept problem P2", dec)
        self.assertIn("a second bug in the parser", dec)
        self.assertIn("Why: spec: the parser is in scope", dec)
        self.cc("task", "continue", t.id, extra_env=env)
        p = self.tick(extra_env=env)
        self.assertIn("all problems settled", p.stdout)
        self.assertEqual([x["status"] for x in self.ledger(t)["problems"]], ["done", "done"])
        self.cc("task", "finish", t.id)

    def test_problem_review_reject_needs_a_reason(self):
        env = {"FAKE_BEACON_SCENARIO": "propose"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        n_events = len(self.ledger(t)["events"])
        p = self.cc("reject", t.id, "P2", "--why", "no", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("at least 8 characters", p.stderr)
        self.assertEqual(self.ledger(t)["problems"][1]["status"], "proposed")
        self.assertEqual(len(self.ledger(t)["events"]), n_events)     # beacon was never called
        self.assertNotIn("reject problem", t.read("decisions.md"))
        self.cc("reject", t.id, "P2", "--why", "out of scope: the spec covers only P1")
        led = self.ledger(t)
        self.assertEqual(led["problems"][1]["status"], "abandoned")
        self.assertEqual(led["events"][-1], {"actor": "orchestrator", "type": "reject_problem"})
        self.assertIn("reject problem P2", t.read("decisions.md"))
        p = self.cc("accept", t.id, "P2", "--why", "changed my mind", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a proposed problem (it is abandoned)", p.stderr)
        p = self.cc("accept", t.id, "P9", "--why", "no such", check=False)
        self.assertIn("has no problem P9", p.stderr)
        self.assertIn("no proposed problems", self.cc("problems", t.id).stdout)
        self.cc("task", "finish", t.id)                 # P1 done, P2 abandoned: nothing left
        self.assertEqual(t.status(), "done")

    def test_problem_review_without_a_run_fails_cleanly(self):
        ck = self.tmp / "plan.md"
        ck.write_text("# plan\n- [ ] P1 something\n")
        self.cc("plan", "new", "--checklist", str(ck), "--workdir", str(self.repo))
        from ccbridge import tasks
        t = tasks.resolve()
        import shutil
        shutil.rmtree(t.data["beacon_run"])
        p = self.cc("accept", t.id, "P1", "--why", "a reason long enough", check=False)
        self.assertEqual(p.returncode, 2)
        self.assertIn("ledger not readable", p.stderr)
        self.assertNotIn("Traceback", p.stderr)

    def test_problem_review_refused_inside_a_worker(self):
        env = {"FAKE_BEACON_SCENARIO": "propose"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        for cmd in ("accept", "reject"):
            for var in (WORKER_VAR, "CLAUDECODE"):
                p = self.cc(cmd, t.id, "P2", "--why", "a reason long enough", check=False, extra_env={var: "1"})
                self.assertEqual(p.returncode, 2)
                self.assertIn("refused", p.stderr)
        self.assertEqual(self.ledger(t)["problems"][1]["status"], "proposed")

    def propose_env(self):
        """The worker proposes once the test creates `.propose` (after the tick's baseline: an event, not a 3 s
        delay) and works on until the test creates `.go` (the job's end is never what wakes the tick)."""
        self.propose, self.go = self.tmp / "propose-now", self.tmp / "job-may-end"
        return {"FAKE_BEACON_SCENARIO": "propose", "FAKE_BEACON_PROPOSE_FILE": str(self.propose),
                "FAKE_BEACON_WAIT_FILE": str(self.go)}

    def test_problem_review_tick_wakes_on_a_new_proposed_problem(self):
        env = self.propose_env()
        t, _ = self.new_task(extra_env=env)
        p = self.start_tick(extra_env=env)
        self.wait_marks(p, p.baseline)
        self.propose.write_text("now\n")
        rc, out = self.end_tick(p)                       # woke on the proposal, not on the job's end
        self.assertEqual(rc, 0, out)
        self.assertEqual(t.status(), "running")          # the worker keeps working meanwhile
        self.assertIn("proposed problem(s) to review (P2)", out)

    def test_problem_review_wakes_tick_despite_a_task_waiting_for_finish(self):
        a, _ = self.new_task()
        self.tick()
        self.assertEqual(a.status(), "review")
        other = self.tmp / "other"
        other.mkdir()
        env = self.propose_env()
        b, _ = self.new_task(repo=other, extra_env=env)
        p = self.start_tick(extra_env=env)
        self.wait_marks(p, p.baseline)
        self.wait_marks(p, p.rounds, 2)                  # a's waiting for finish did not end the tick
        self.propose.write_text("now\n")
        rc, out = self.end_tick(p)
        self.assertEqual(rc, 0, out)
        self.assertEqual(b.status(), "running")          # it woke on the proposal, b still works
        self.assertIn(f"{b.id}: 1 proposed problem(s)", out)


class TestProblemApproval(TaskBase):
    def _init_args(self):
        return [json.loads(x) for x in self.beacon_log.read_text().splitlines() if '"init"' in x][-1]

    def test_problem_approval_is_human_by_default(self):
        t, _ = self.new_task()
        self.assertIn("problem_approval=human", self._init_args())
        self.assertEqual(self.ledger(t)["config"]["problem_approval"], "human")

    def test_problem_approval_set_by_the_user_wins(self):
        env = {"FAKE_BEACON_SCENARIO": "propose"}
        t, _ = self.new_task(None, env, "--set", "problem_approval=auto")
        init = self._init_args()
        self.assertIn("problem_approval=auto", init)
        self.assertNotIn("problem_approval=human", init)
        self.tick(extra_env=env)
        self.assertEqual([x["status"] for x in self.ledger(t)["problems"]], ["done", "done"])   # open at once

    def test_problem_approval_unit(self):
        from ccbridge.orchestrator import init_steps
        cmd = init_steps("py", "run", "ck", "wd", "title", None, [])
        self.assertIn("problem_approval=human", cmd)
        cmd = init_steps("py", "run", "ck", "wd", "title", None, ["problem_approval=auto"])
        self.assertEqual([c for c in cmd if c.startswith("problem_approval=")], ["problem_approval=auto"])


# the builder pack's sentence (orchestrator_rules/src/60-worker.md)
PROPOSE_RULE = "Propose a problem only for a missing done criterion of this task, never for other work, a follow-up or a duplicate."


class TestContractPropose(unittest.TestCase):
    def test_contract_propose_tells_workers_how_and_that_it_waits(self):
        from ccbridge.contract import beacon_prompt
        text = beacon_prompt("t1", "spec")
        # how to propose, that it waits, and "a sub-step is add_node" are beacon's own wired worker rules
        self.assertIn(PROPOSE_RULE, text)
        self.assertLess(text.index(PROPOSE_RULE), text.index("# Task specification"))


class TestContractProposeSession(TaskBase):
    def test_contract_propose_reaches_the_session(self):
        extra = self.tmp / "extra.txt"
        self.new_task(extra_env={"FAKE_BEACON_EXTRA_LOG": str(extra)})
        self.tick()
        self.assertIn(PROPOSE_RULE, extra.read_text())


class TestContinueNote(TaskBase):
    def test_continue_note_reaches_the_next_session(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec")
        extra = self.tmp / "extra.txt"
        env2 = dict(env, FAKE_BEACON_EXTRA_LOG=str(extra))
        self.cc("task", "continue", t.id, "--note", "Also keep the old name as an alias.", extra_env=env2)
        self.tick(extra_env=env2)
        text = extra.read_text()
        self.assertIn("# Note from the orchestrator for this session\nAlso keep the old name as an alias.", text)
        self.assertIn("# Task specification", text)
        self.assertIn("Also keep the old name as an alias.", t.read("progress.md"))
        self.assertIsNone(t.data.get("pending_note"))            # given once, not to every later session
        append = (self.home / "jobs" / t.data["jobs"][-1] / "append_prompt.txt").read_text()
        self.assertIn("Also keep the old name as an alias.", append)
        first = (self.home / "jobs" / t.data["jobs"][0] / "append_prompt.txt").read_text()
        self.assertNotIn("alias", first)

    def test_continue_note_survives_the_queue(self):
        other = self.tmp / "other"
        other.mkdir()
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec")
        lim = {"CCBRIDGE_MAX_PARALLEL": "1"}
        self.cc("run", "--cwd", str(other), "--prompt", "long SLEEP30", extra_env=lim)
        out = self.cc("task", "continue", t.id, "--note", "Mind the alias.", extra_env=dict(env, **lim)).stdout
        self.assertIn("queued", out)
        self.assertEqual(t.data["pending_note"], "Mind the alias.")
        for j in jobs.active_jobs():
            jobs.stop(j, grace_int=2, grace_term=2)
        extra = self.tmp / "extra.txt"
        self.cc("tick", extra_env=dict(env, FAKE_BEACON_EXTRA_LOG=str(extra)))
        self.tick(extra_env=env)
        self.assertIn("# Note from the orchestrator for this session\nMind the alias.", extra.read_text())
        self.assertIsNone(t.data.get("pending_note"))

    def test_continue_note_once_after_a_refused_start(self):
        env = {"FAKE_BEACON_SCENARIO": "ask"}
        t, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)
        self.cc("answer", t.id, "1", "Ada", "--why", "spec")
        self.cc("run", "--cwd", str(self.repo), "--prompt", "long SLEEP30")    # occupies the task's checkout
        note = "Keep the alias.\n\nSecond paragraph."
        for _ in range(2):                       # the start is refused; the orchestrator retries the same call
            p = self.cc("task", "continue", t.id, "--note", note, check=False, extra_env=env)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("already runs", p.stderr)
        self.assertEqual(t.data["pending_note"], note)
        for j in jobs.active_jobs():
            jobs.stop(j, grace_int=2, grace_term=2)
        extra = self.tmp / "extra.txt"
        env2 = dict(env, FAKE_BEACON_EXTRA_LOG=str(extra))
        self.cc("task", "continue", t.id, "--note", note + "\n", "--no-window", extra_env=env2)
        self.tick(extra_env=env2)
        append = (self.home / "jobs" / t.data["jobs"][-1] / "append_prompt.txt").read_text()
        self.assertEqual(append.count("Keep the alias."), 1)
        self.assertEqual(t.read("progress.md").count("Keep the alias."), 1)
        self.assertIsNone(t.data.get("pending_note"))

    def test_continue_note_absent_without_note(self):
        from ccbridge.contract import NOTE_HEADING, beacon_prompt
        self.assertNotIn(NOTE_HEADING, beacon_prompt("t1", "spec"))
        self.assertNotIn(NOTE_HEADING, beacon_prompt("t1", "spec", note="  \n"))
        self.assertIn(NOTE_HEADING + "\nuse {braces}", beacon_prompt("t1", "spec", note="use {braces}"))


class TestTrailerDedupe(TaskBase):
    def _finish_with(self, *args):
        t, _ = self.new_task()
        self.tick()
        self.cc("task", "finish", t.id, *args)
        return git("log", "-1", "--format=%B", cwd=self.repo)

    def test_trailer_dedupe_message_file_already_has_it(self):
        # setUp configured commit_trailers = [Co-Authored-By: Claude <noreply@anthropic.com>]
        mf = self.tmp / "msg.txt"
        mf.write_text("Make work.txt\n\nBody.\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n")
        log = self._finish_with("--message-file", str(mf), "--trailer",
                                "Co-Authored-By: Claude <noreply@anthropic.com>", "--trailer", "Refs: #12")
        self.assertEqual(log.count("Co-Authored-By: Claude <noreply@anthropic.com>"), 1)
        self.assertEqual(log.count("Refs: #12"), 1)

    def test_trailer_dedupe_message_without_trailer_gets_it_once(self):
        log = self._finish_with("--message", "Make work.txt", "--trailer",
                                "Co-Authored-By: Claude <noreply@anthropic.com>")
        self.assertEqual(log.count("Co-Authored-By: Claude <noreply@anthropic.com>"), 1)

    def test_trailer_dedupe_default_message(self):
        log = self._finish_with("--trailer", "co-authored-by:  Claude <noreply@anthropic.com>")
        self.assertEqual(log.lower().count("co-authored-by:"), 1)

    def test_trailer_dedupe_unit(self):
        from ccbridge.orchestrator import dedupe_trailers
        self.assertEqual(dedupe_trailers(["A: 1", "a:  1", "B: 2", " "], "x\nB: 2\n"), ["A: 1"])
        self.assertEqual(dedupe_trailers(["A: 1"], "see A: 1 below\n"), ["A: 1"])   # a whole line only


    def test_trailer_dedupe_key_value_variants(self):
        from ccbridge.orchestrator import dedupe_trailers
        tr = ["Co-Authored-By: Claude <noreply@anthropic.com>"]
        for line in ("Co-Authored-By:Claude <noreply@anthropic.com>", "co-authored-by :  Claude  <noreply@anthropic.com>",
                     "  CO-AUTHORED-BY:\tClaude <noreply@anthropic.com>  "):
            self.assertEqual(dedupe_trailers(tr, f"Fix\n\n{line}\n"), [], line)
        self.assertEqual(dedupe_trailers(tr, "Fix\n\nCo-Authored-By: Someone Else <x@y>\n"), tr)

    def test_trailer_dedupe_appends_to_the_existing_trailer_block(self):
        import subprocess
        from ccbridge.orchestrator import with_trailers
        tr = ["Co-Authored-By: Claude <noreply@anthropic.com>", "Refs: #12"]

        def parsed(msg):
            return subprocess.run(["git", "interpret-trailers", "--parse"], input=msg, capture_output=True,
                                  text=True, check=True).stdout

        msg = with_trailers("Fix parser\n\nBody.\n\nCo-Authored-By:Claude <noreply@anthropic.com>\n", tr)
        self.assertEqual(msg, "Fix parser\n\nBody.\n\nCo-Authored-By:Claude <noreply@anthropic.com>\nRefs: #12\n")
        self.assertIn("Refs: #12", parsed(msg))
        self.assertIn("Co-Authored-By", parsed(msg))           # the message's own trailer is not orphaned
        msg = with_trailers("Fix parser\n\nSigned-off-by: Ve <v@x>\n  continued\n", tr)
        self.assertTrue(msg.startswith("Fix parser\n\nSigned-off-by: Ve <v@x>\n  continued\nCo-Authored-By"))
        self.assertEqual(with_trailers("Fix parser", tr), "Fix parser\n\n" + "\n".join(tr) + "\n")   # subject only
        self.assertEqual(with_trailers("Fix: parser\n", tr[:1]), "Fix: parser\n\n" + tr[0] + "\n")  # not a block
        msg = with_trailers("Fix parser\n\nThe body: explains.\nMore prose here.\n", tr[:1])
        self.assertTrue(msg.endswith("More prose here.\n\n" + tr[0] + "\n"))
        self.assertEqual(with_trailers("Fix\n\nRefs: #12\n", ["refs:#12"]), "Fix\n\nRefs: #12\n")

    def test_trailer_dedupe_finish_with_a_no_space_trailer_block(self):
        mf = self.tmp / "msg.txt"
        mf.write_text("Make work.txt\n\nBody.\n\nCo-Authored-By:Claude <noreply@anthropic.com>\n")
        log = self._finish_with("--message-file", str(mf), "--trailer", "Refs: #12")
        self.assertEqual(log.lower().count("co-authored-by:"), 1)
        self.assertIn("Co-Authored-By:Claude <noreply@anthropic.com>\nRefs: #12", log)
        parsed = git("log", "-1", "--format=%(trailers)", cwd=self.repo)
        self.assertIn("Refs: #12", parsed)
        self.assertIn("Co-Authored-By", parsed)

class TestTickNotBlocked(TaskBase):
    def test_tick_not_blocked_by_a_task_waiting_for_finish(self):
        self._not_blocked_by_a_task_waiting_for_finish()

    def test_load_robust_tick_slow_start_still_waits_for_b(self):
        # a loaded machine: the tick takes 4.5 s to start, longer than b's old fixed 4 s run
        self._not_blocked_by_a_task_waiting_for_finish(tick_env=slow_env(4.5, str(ROOT)))

    def _not_blocked_by_a_task_waiting_for_finish(self, tick_env=None):
        a, _ = self.new_task()
        self.tick()
        self.assertEqual(a.status(), "review")
        other = self.tmp / "other"
        other.mkdir()
        rc, out = self.tick_waits_for_b(other, b_env={"FAKE_BEACON_FILE": "b.txt"}, tick_env=tick_env)
        self.assertIn(f"{a.id}: all problems settled", out)          # the waiting task is still listed

    def tick_waits_for_b(self, other, b_env, tick_env=None):
        """b runs until released: the tick must still run after its baseline and two rounds (it waited for b instead
        of returning on what was there before at once), then return 0 once b's job ended (not at its 120 s)."""
        go = self.tmp / "b-may-end"
        env = dict(b_env, FAKE_BEACON_WAIT_FILE=str(go))
        b, _ = self.new_task(repo=other, extra_env=env)
        p = self.start_tick(extra_env=dict(env, **(tick_env or {})))
        self.wait_marks(p, p.baseline)
        self.wait_marks(p, p.rounds, 2)
        self.assertIsNone(p.poll())
        go.write_text("go\n")
        start = time.time()
        rc, out = self.end_tick(p)
        self.assertEqual(rc, 0, out)
        self.assertLess(time.time() - start, 100)        # returned when b's job ended, well before --wait 120
        self.assertEqual(b.status(), "review")
        return rc, out

    def test_tick_not_blocked_times_out_with_exit_3(self):
        a, _ = self.new_task()
        self.tick()
        other = self.tmp / "other"
        other.mkdir()
        env = {"FAKE_BEACON_SLEEP": "20"}
        self.new_task(repo=other, extra_env=env)
        start = time.time()
        p = self.tick(wait=2, extra_env=env)
        self.assertEqual(p.returncode, 3)
        self.assertGreater(time.time() - start, 1.5)
        self.assertIn(f"{a.id}: all problems settled", p.stdout)

    def test_tick_not_blocked_wakes_on_a_new_question(self):
        a, _ = self.new_task()
        self.tick()
        other = self.tmp / "other"
        other.mkdir()
        go = self.tmp / "ask-now"            # b asks (and ends) once the tick has its baseline: a new question
        env = {"FAKE_BEACON_SCENARIO": "ask", "FAKE_BEACON_WAIT_FILE": str(go)}
        b, _ = self.new_task(repo=other, extra_env=env)
        p = self.start_tick(extra_env=env)
        self.wait_marks(p, p.baseline)
        go.write_text("go\n")
        rc, out = self.end_tick(p)
        self.assertEqual(rc, 0, out)
        self.assertIn(f"{b.id}: 1 open question", out)

    def test_tick_not_blocked_by_an_old_proposed_problem(self):
        env = {"FAKE_BEACON_SCENARIO": "propose"}
        a, _ = self.new_task(extra_env=env)
        self.tick(extra_env=env)                         # a's proposal P2 stays undecided
        other = self.tmp / "other"
        other.mkdir()
        rc, out = self.tick_waits_for_b(other, b_env={"FAKE_BEACON_FILE": "b.txt"})   # the old proposal: no wake
        self.assertIn(f"{a.id}: 1 proposed problem(s) to review (P2)", out)    # still reported

    def test_tick_not_blocked_reports_a_job_that_ends_during_the_first_round(self):
        # Task A's job ends while the tick's first board is built (B runs on): that is a change during the
        # tick, so the tick returns 0 at once instead of treating A as already waiting (exit 3 at the deadline).
        import types
        from unittest import mock
        from ccbridge import cli, orchestrator
        rounds = {"n": 0}

        def job(task):
            return types.SimpleNamespace(meta={"task": task})

        def active():
            return [job("A"), job("B")] if rounds["n"] == 0 else [job("B")]

        def items(cfg, window=True):
            rounds["n"] += 1
            return "board", [{"id": "A", "status": "review", "attention": "all problems settled: finish A",
                              "waits_for_finish": True, "signals": ["state:review:jA:"]}]

        def board(cfg, include_done=3):        # the snapshot before round 1: A's job is ending right now
            return "board", [{"id": "A", "status": "review", "attention": "x", "waits_for_finish": True,
                              "signals": ["state:review:jA:"]}]

        args = types.SimpleNamespace(wait=120, interval=0.3, no_window=True)     # far away: only the change ends the wait
        with mock.patch.object(orchestrator, "refuse_inside_worker", lambda: None), \
                mock.patch.object(cli.config, "load", lambda: dict(cli.config.DEFAULTS, max_parallel=2)), \
                mock.patch.object(jobs, "active_jobs", active), \
                mock.patch.object(orchestrator, "board_items", board), \
                mock.patch.object(orchestrator, "tick_items", items), \
                mock.patch("builtins.print"):
            start = time.time()
            rc = cli.cmd_tick(args)
        self.assertEqual(rc, 0)
        self.assertLess(time.time() - start, 60)
        self.assertEqual(rounds["n"], 1)

    def test_tick_not_blocked_unit_old_signals_do_not_wake(self):
        import types
        from unittest import mock
        from ccbridge import cli, orchestrator
        old = [{"id": "A", "status": "needs_orchestrator", "attention": "q", "waits_for_finish": False,
                "signals": ["p:P2", "q:1", "state:needs_orchestrator:j1:"]}]
        now = {"v": old}
        rounds = {"n": 0}

        def items(cfg, window=True):
            rounds["n"] += 1
            if rounds["n"] == 3:                 # a new candidate appears on A in round 3
                now["v"] = [dict(old[0], signals=old[0]["signals"] + ["v:P1"])]
            return "board", now["v"]

        args = types.SimpleNamespace(wait=10, interval=0.2, no_window=True)
        with mock.patch.object(orchestrator, "refuse_inside_worker", lambda: None), \
                mock.patch.object(cli.config, "load", lambda: dict(cli.config.DEFAULTS, max_parallel=2)), \
                mock.patch.object(jobs, "active_jobs", lambda: [types.SimpleNamespace(meta={"task": "B"})]), \
                mock.patch.object(orchestrator, "board_items", lambda cfg, include_done=3: ("board", old)), \
                mock.patch.object(orchestrator, "tick_items", items), \
                mock.patch("builtins.print"):
            rc = cli.cmd_tick(args)
        self.assertEqual(rc, 0)
        self.assertEqual(rounds["n"], 3)          # the old proposal / question / ended job did not wake it

    def test_tick_not_blocked_returns_at_once_when_nothing_runs(self):
        self.new_task()
        self.tick()
        start = time.time()
        p = self.tick(wait=120)
        self.assertEqual(p.returncode, 0)
        self.assertLess(time.time() - start, 60)         # at once, not after its --wait 120
        self.assertIn("all problems settled", p.stdout)


class TestNoCommit(TaskBase):
    """`task finish --no-commit` never creates a commit (nor a merge commit) and never discards work."""

    def test_no_commit_worktree_keeps_worktree_and_branch(self):
        (self.repo / ".env").write_text("SECRET=1\n")
        a, _ = self.new_task()
        self.tick()
        b, _ = self.new_task(extra_env={"FAKE_BEACON_FILE": "b.txt"})
        self.tick()
        wt = Path(b.data["workdir"])
        self.assertTrue((wt / "b.txt").exists())
        main_before = git("rev-parse", "main", cwd=self.repo).strip()
        branch_before = git("rev-parse", f"ccbridge/{b.id}", cwd=self.repo).strip()
        (self.repo / "README.md").write_text("Ve is editing\n")       # no merge, so no merge precheck either
        out = self.cc("task", "finish", b.id, "--no-commit").stdout
        self.assertIn("nothing committed or merged", out)
        self.assertIn(f"branch ccbridge/{b.id} kept", out)
        self.assertEqual(b.status(), "done")
        self.assertEqual(git("rev-parse", "main", cwd=self.repo).strip(), main_before)
        self.assertEqual(git("rev-parse", f"ccbridge/{b.id}", cwd=self.repo).strip(), branch_before)
        self.assertTrue((wt / "b.txt").exists())                          # the work is still there
        self.assertIn("b.txt", git("status", "--porcelain", cwd=wt))     # uncommitted
        self.assertFalse((wt / ".env").is_symlink())                      # links gone: cannot be swept in
        self.assertFalse((wt / ".mcp.json").exists())                     # beacon wiring removed
        self.assertFalse((self.repo / "b.txt").exists())
        self.assertEqual((self.repo / "README.md").read_text(), "Ve is editing\n")

    def test_no_commit_checkout_creates_no_commit(self):
        t, _ = self.new_task()
        self.tick()
        before = git("rev-parse", "HEAD", cwd=self.repo).strip()
        self.cc("task", "finish", t.id, "--no-commit")
        self.assertEqual(t.status(), "done")
        self.assertEqual(git("rev-parse", "HEAD", cwd=self.repo).strip(), before)
        self.assertIn("work.txt", git("status", "--porcelain", cwd=self.repo))

    def test_no_commit_clean_worktree_is_removed_with_its_branch(self):
        (self.repo / ".env").write_text("SECRET=1\n")
        a, _ = self.new_task()
        self.tick()
        b, _ = self.new_task(extra_env={"FAKE_BEACON_FILE": ""})       # a read-only task: changes nothing
        self.tick()
        wt = Path(b.data["workdir"])
        self.assertTrue((wt / ".env").is_symlink())
        main_before = git("rev-parse", "main", cwd=self.repo).strip()
        out = self.cc("task", "finish", b.id, "--no-commit").stdout
        self.assertIn("nothing committed or merged", out)
        self.assertIn(f"removed worktree {wt}", out)
        self.assertIn(f"deleted branch ccbridge/{b.id}", out)
        self.assertEqual(b.status(), "done")
        self.assertFalse(wt.exists())
        self.assertEqual(git("branch", "--list", f"ccbridge/{b.id}", cwd=self.repo).strip(), "")
        self.assertNotIn(str(wt), git("worktree", "list", cwd=self.repo))
        self.assertEqual(git("rev-parse", "main", cwd=self.repo).strip(), main_before)
        self.assertTrue((self.repo / ".env").exists())                    # the link's target is untouched

    def test_no_commit_worktree_with_own_commits_is_kept(self):
        a, _ = self.new_task()
        self.tick()
        b, _ = self.new_task(extra_env={"FAKE_BEACON_FILE": "b.txt"})
        self.tick()
        wt = Path(b.data["workdir"])
        git("add", "b.txt", cwd=wt)
        git("-c", "user.name=W", "-c", "user.email=w@x", "commit", "-qm", "worker's own commit", cwd=wt)
        tip = git("rev-parse", "HEAD", cwd=wt).strip()
        main_before = git("rev-parse", "main", cwd=self.repo).strip()
        out = self.cc("task", "finish", b.id, "--no-commit").stdout
        self.assertIn(f"branch ccbridge/{b.id} kept", out)
        self.assertIn("1 commit(s) not in main", out)
        self.assertTrue(wt.exists())
        self.assertEqual(git("rev-parse", f"ccbridge/{b.id}", cwd=self.repo).strip(), tip)
        self.assertEqual(git("rev-parse", "main", cwd=self.repo).strip(), main_before)


class TestReviewDemoEnv(TaskBase):
    """`run_demo` runs a demo in `runner.child_env()`: ccbridge's own checkout off `PYTHONPATH`, so a demo
    setting its own only when none is set still finds its tools and does not import main's `ccbridge`."""

    def test_review_demo_env_without_ccbridges_checkout(self):
        import os
        import tempfile
        from unittest import mock

        from ccbridge import config
        from ccbridge.orch_review import run_demo

        root = str(config.repo_root())
        with tempfile.TemporaryDirectory() as td:
            tree = Path(td) / "tree"
            tree.mkdir()
            demo = Path(td) / "F1_demo.sh"
            demo.write_text(
                f'#!/bin/sh\ncase ":${{PYTHONPATH:-}}:" in *":{root}:"*) exit 1;; esac\n'
                'echo "DEFECT clean"\nexit 0\n')
            demo.chmod(0o755)
            with mock.patch.dict(os.environ, PYTHONPATH=root):
                verdict, said = run_demo(str(demo), str(tree))
        self.assertEqual(verdict, "defect")
        self.assertEqual(said, "DEFECT clean")


if __name__ == "__main__":
    unittest.main()
